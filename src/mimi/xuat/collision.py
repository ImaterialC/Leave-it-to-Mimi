"""Global 4-form whitespace XUAT collision gate (RFC-0001 §4.2, ADR-0008).

Deterministic evaluation order:
1. Class B (BLOCK, Exit 5): Same exact `key_text` across active Mimi entries with conflicting
   target translations.
2. Class C (BLOCK, Exit 5): Distinct exact keys across `Mimi candidates U unmanaged external_keys`
   that collapse under XUAT's 4 whitespace forms (`trimmed`, `ws_collapsed`,
   `trimmed_ws_collapsed`) with conflicting target translations, grouped canonically by the
   coarsest `trimmed_ws_collapsed` equivalence class with all triggering `matched_forms`.
3. Class D (BLOCK, Exit 5): Active Mimi candidate whose exact `key_text` collides with an
   unmanaged `external_keys` entry carrying a conflicting translation (identical external
   translation marks the key baseline-satisfied without blocking).
4. Class A (INFO, non-blocking): Same exact `key_text` + identical target translation across
   >= 2 active Mimi entries (not already baseline-satisfied by Class D), consolidated with
   lexicographic-min `source_table` tie-break.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from mimi.exit_codes import CliUsageError, GlobalCollisionError, StateDBBusyError
from mimi.state.db import is_busy_error
from mimi.state.transitions import record_state_event, utc_now_iso
from mimi.xuat.lookup_forms import WhitespaceForms, compute_whitespace_forms


@dataclass(frozen=True)
class CollisionFinding:
    """Single collision finding persisted into `collision_items`."""

    collision_class: str  # A | B | C | D
    severity: str  # INFO | BLOCK
    normalized_form: str
    detail: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "collision_class": self.collision_class,
            "severity": self.severity,
            "normalized_form": self.normalized_form,
            "detail": dict(self.detail),
        }


@dataclass(frozen=True)
class CollisionGateReport:
    """Persisted result of one global collision gate run."""

    report_id: int
    snapshot_id: int
    class_a_count: int
    class_b_count: int
    class_c_count: int
    class_d_count: int
    blocking_count: int
    baseline_satisfied_count: int
    findings: list[CollisionFinding]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "snapshot_id": self.snapshot_id,
            "class_a_count": self.class_a_count,
            "class_b_count": self.class_b_count,
            "class_c_count": self.class_c_count,
            "class_d_count": self.class_d_count,
            "blocking_count": self.blocking_count,
            "baseline_satisfied_count": self.baseline_satisfied_count,
        }


@dataclass(frozen=True)
class _MimiCandidate:
    entry_id: str
    source_table: str
    record_key: str
    field_path: str
    workflow_state: str
    key_text: str
    target_text: str
    forms: WhitespaceForms


@dataclass(frozen=True)
class _ExternalCandidate:
    rel_path: str
    line_no: int
    key_text: str
    target_text: str
    forms: WhitespaceForms


def _resolve_complete_snapshot(conn: sqlite3.Connection, snapshot_id: int | None) -> int:
    if snapshot_id is not None:
        row = conn.execute(
            "SELECT snapshot_id, status FROM master_snapshots WHERE snapshot_id = ?;",
            (snapshot_id,),
        ).fetchone()
        if row is None:
            raise CliUsageError(
                f"Snapshot {snapshot_id} does not exist.",
                error_code="SNAPSHOT_NOT_FOUND",
                detail={"snapshot_id": snapshot_id},
            )
        if str(row[1]) != "COMPLETE":
            raise CliUsageError(
                f"Snapshot {snapshot_id} has status `{row[1]}`; only COMPLETE snapshots "
                "may be checked for collisions.",
                error_code="SNAPSHOT_NOT_COMPLETE",
                detail={"snapshot_id": snapshot_id, "status": str(row[1])},
            )
        return int(row[0])

    row = conn.execute(
        "SELECT snapshot_id FROM master_snapshots "
        "WHERE status = 'COMPLETE' ORDER BY snapshot_id DESC LIMIT 1;"
    ).fetchone()
    if row is None:
        raise CliUsageError(
            "No COMPLETE snapshot exists in State DB (run `mimi ingest` first).",
            error_code="NO_COMPLETE_SNAPSHOT",
        )
    return int(row[0])


def _load_active_mimi_candidates(
    conn: sqlite3.Connection,
    snapshot_id: int,
) -> list[_MimiCandidate]:
    rows = conn.execute(
        """
        SELECT
            e.entry_id,
            e.source_table,
            e.record_key,
            e.field_path,
            ew.workflow_state,
            sv.key_text,
            r.target_text
        FROM snapshot_entries AS se
        JOIN entries AS e
            ON e.entry_id = se.entry_id
        JOIN source_versions AS sv
            ON sv.source_version_id = se.source_version_id
           AND sv.entry_id = se.entry_id
        JOIN entry_work AS ew
            ON ew.entry_id = se.entry_id
           AND ew.source_version_id = se.source_version_id
        JOIN revisions AS r
            ON r.revision_id = ew.selected_revision_id
           AND r.entry_id = ew.entry_id
           AND r.source_version_id = ew.source_version_id
        WHERE se.snapshot_id = ?
          AND e.presence = 'ACTIVE'
          AND e.compile_policy != 'EXCLUDE'
        ORDER BY e.source_table ASC, e.record_key ASC, e.field_path ASC;
        """,
        (snapshot_id,),
    ).fetchall()
    candidates: list[_MimiCandidate] = []
    for row in rows:
        ktext = str(row[5])
        candidates.append(
            _MimiCandidate(
                entry_id=str(row[0]),
                source_table=str(row[1]),
                record_key=str(row[2]),
                field_path=str(row[3]),
                workflow_state=str(row[4]),
                key_text=ktext,
                target_text=str(row[6]),
                forms=compute_whitespace_forms(ktext),
            )
        )
    return candidates


def _load_unmanaged_external_candidates(conn: sqlite3.Connection) -> list[_ExternalCandidate]:
    rows = conn.execute(
        """
        SELECT
            ef.rel_path,
            ek.line_no,
            ek.decoded_key,
            ek.decoded_value,
            ek.form_exact,
            ek.form_trimmed,
            ek.form_ws_collapsed,
            ek.form_trimmed_ws_collapsed
        FROM external_keys AS ek
        JOIN external_files AS ef
            ON ef.file_id = ek.file_id
        WHERE ek.managed_status = 'UNMANAGED'
        ORDER BY ef.rel_path ASC, ek.line_no ASC;
        """
    ).fetchall()
    out: list[_ExternalCandidate] = []
    for row in rows:
        out.append(
            _ExternalCandidate(
                rel_path=str(row[0]),
                line_no=int(row[1]),
                key_text=str(row[2]),
                target_text=str(row[3]),
                forms=WhitespaceForms(
                    exact=str(row[4]),
                    trimmed=str(row[5]),
                    ws_collapsed=str(row[6]),
                    trimmed_ws_collapsed=str(row[7]),
                ),
            )
        )
    return out


def _detect_matched_ws_forms(
    m_group: list[_MimiCandidate],
    e_group: list[_ExternalCandidate],
) -> list[str]:
    """Return every whitespace normalization form exhibiting a Class C conflict in this cluster."""
    matched: list[str] = []
    for form_kind in ("trimmed", "ws_collapsed", "trimmed_ws_collapsed"):
        sub_exact: dict[str, set[str]] = defaultdict(set)
        sub_targets: dict[str, set[str]] = defaultdict(set)
        sub_has_mimi: set[str] = set()
        for m in m_group:
            fk = getattr(m.forms, form_kind)
            sub_exact[fk].add(m.forms.exact)
            sub_targets[fk].add(m.target_text)
            sub_has_mimi.add(fk)
        for e in e_group:
            fk = getattr(e.forms, form_kind)
            sub_exact[fk].add(e.forms.exact)
            sub_targets[fk].add(e.target_text)
        if any(
            len(sub_exact[fk]) >= 2 and len(sub_targets[fk]) >= 2 for fk in sub_has_mimi
        ):
            matched.append(form_kind)
    return matched


def run_global_collision_gate(
    conn: sqlite3.Connection,
    *,
    snapshot_id: int | None = None,
    raise_on_block: bool = True,
) -> CollisionGateReport:
    """Evaluate global 4-class XUAT collisions (B -> C -> D -> A) and persist the report."""
    target_sid = _resolve_complete_snapshot(conn, snapshot_id)
    mimi_items = _load_active_mimi_candidates(conn, target_sid)
    ext_items = _load_unmanaged_external_candidates(conn)

    findings: list[CollisionFinding] = []
    class_b_count = 0
    class_c_count = 0
    class_d_count = 0
    class_a_count = 0
    baseline_satisfied_count = 0

    mimi_by_exact: dict[str, list[_MimiCandidate]] = defaultdict(list)
    for item in mimi_items:
        mimi_by_exact[item.forms.exact].append(item)

    ext_by_exact: dict[str, list[_ExternalCandidate]] = defaultdict(list)
    for ext in ext_items:
        ext_by_exact[ext.forms.exact].append(ext)

    # 1. Class B: Same exact key across active Mimi entries with conflicting translations
    class_b_exact_keys: set[str] = set()
    for exact_key in sorted(mimi_by_exact):
        group = mimi_by_exact[exact_key]
        distinct_targets = sorted({item.target_text for item in group})
        if len(distinct_targets) > 1:
            class_b_exact_keys.add(exact_key)
            class_b_count += 1
            key_sha = hashlib.sha256(exact_key.encode("utf-8")).hexdigest()
            findings.append(
                CollisionFinding(
                    collision_class="B",
                    severity="BLOCK",
                    normalized_form=f"exact:{key_sha}",
                    detail={
                        "form_kind": "exact",
                        "key_sha256": key_sha,
                        "entry_ids": [item.entry_id for item in group],
                        "distinct_targets": distinct_targets,
                    },
                )
            )

    # 2. Class C: Distinct exact keys across (Mimi U unmanaged external) colliding under
    #    trimmed / ws_collapsed / trimmed_ws_collapsed with conflicting target translations.
    #    Grouped canonically by `trimmed_ws_collapsed` so one equivalence class emits one finding.
    mimi_by_norm: dict[str, list[_MimiCandidate]] = defaultdict(list)
    ext_by_norm: dict[str, list[_ExternalCandidate]] = defaultdict(list)
    for item in mimi_items:
        mimi_by_norm[item.forms.trimmed_ws_collapsed].append(item)
    for ext in ext_items:
        ext_by_norm[ext.forms.trimmed_ws_collapsed].append(ext)

    for norm_key in sorted(mimi_by_norm):
        m_group = mimi_by_norm[norm_key]
        e_group = ext_by_norm.get(norm_key, [])
        distinct_exact_keys = sorted(
            {m.forms.exact for m in m_group} | {e.forms.exact for e in e_group}
        )
        if len(distinct_exact_keys) < 2:
            continue
        distinct_targets = sorted(
            {m.target_text for m in m_group} | {e.target_text for e in e_group}
        )
        if len(distinct_targets) <= 1:
            continue

        matched_forms = _detect_matched_ws_forms(m_group, e_group)
        class_c_count += 1
        norm_sha = hashlib.sha256(norm_key.encode("utf-8")).hexdigest()
        findings.append(
            CollisionFinding(
                collision_class="C",
                severity="BLOCK",
                normalized_form=f"trimmed_ws_collapsed:{norm_sha}",
                detail={
                    "matched_forms": matched_forms,
                    "normalized_sha256": norm_sha,
                    "distinct_exact_key_count": len(distinct_exact_keys),
                    "mimi_entry_ids": [m.entry_id for m in m_group],
                    "external_refs": [
                        {"rel_path": e.rel_path, "line_no": e.line_no} for e in e_group
                    ],
                    "distinct_targets": distinct_targets,
                },
            )
        )

    # 3. Class D: Exact-key conflict against unmanaged PriconneRe-TL external keys
    baseline_satisfied_keys: set[str] = set()
    for exact_key in sorted(mimi_by_exact):
        ext_group = ext_by_exact.get(exact_key)
        if not ext_group:
            continue
        m_group = mimi_by_exact[exact_key]
        mimi_targets = sorted({m.target_text for m in m_group})
        ext_targets = sorted({e.target_text for e in ext_group})
        if len(mimi_targets) == 1 and len(ext_targets) == 1 and mimi_targets[0] == ext_targets[0]:
            baseline_satisfied_keys.add(exact_key)
            baseline_satisfied_count += 1
            continue

        class_d_count += 1
        key_sha = hashlib.sha256(exact_key.encode("utf-8")).hexdigest()
        findings.append(
            CollisionFinding(
                collision_class="D",
                severity="BLOCK",
                normalized_form=f"external_exact:{key_sha}",
                detail={
                    "key_sha256": key_sha,
                    "mimi_entry_ids": [m.entry_id for m in m_group],
                    "mimi_targets": mimi_targets,
                    "external_targets": ext_targets,
                    "external_refs": [
                        {"rel_path": e.rel_path, "line_no": e.line_no} for e in ext_group
                    ],
                },
            )
        )

    # 4. Class A (INFO): Same exact key + identical translation across >= 2 active Mimi entries
    #    (excluding baseline-satisfied Class D keys and Class B conflicts).
    for exact_key in sorted(mimi_by_exact):
        if exact_key in class_b_exact_keys or exact_key in baseline_satisfied_keys:
            continue
        group = mimi_by_exact[exact_key]
        if len(group) < 2:
            continue
        distinct_targets = {m.target_text for m in group}
        if len(distinct_targets) != 1:
            continue
        class_a_count += 1
        canonical_domain = min(m.source_table for m in group)
        key_sha = hashlib.sha256(exact_key.encode("utf-8")).hexdigest()
        findings.append(
            CollisionFinding(
                collision_class="A",
                severity="INFO",
                normalized_form=f"exact:{key_sha}",
                detail={
                    "key_sha256": key_sha,
                    "entry_ids": [m.entry_id for m in group],
                    "canonical_shared_domain": canonical_domain,
                    "target_text": next(iter(distinct_targets)),
                },
            )
        )

    blocking_count = class_b_count + class_c_count + class_d_count
    now_utc = utc_now_iso()
    report_payload = {
        "snapshot_id": target_sid,
        "class_a_count": class_a_count,
        "class_b_count": class_b_count,
        "class_c_count": class_c_count,
        "class_d_count": class_d_count,
        "blocking_count": blocking_count,
        "baseline_satisfied_count": baseline_satisfied_count,
        "findings": [f.to_dict() for f in findings],
    }
    report_json = json.dumps(report_payload, sort_keys=True, separators=(",", ":"))

    try:
        conn.execute("BEGIN IMMEDIATE;")
        cur = conn.execute(
            "INSERT INTO collision_reports("
            "snapshot_id, created_at, class_a_count, class_b_count, "
            "class_c_count, class_d_count, blocking_count, report_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
            (
                target_sid,
                now_utc,
                class_a_count,
                class_b_count,
                class_c_count,
                class_d_count,
                blocking_count,
                report_json,
            ),
        )
        if cur.lastrowid is None:
            raise RuntimeError("Failed to obtain report_id from INSERT INTO collision_reports.")
        report_id = int(cur.lastrowid)

        if findings:
            conn.executemany(
                "INSERT INTO collision_items("
                "report_id, collision_class, severity, normalized_form, detail_json"
                ") VALUES (?, ?, ?, ?, ?);",
                [
                    (
                        report_id,
                        f.collision_class,
                        f.severity,
                        f.normalized_form,
                        json.dumps(f.detail, sort_keys=True, separators=(",", ":")),
                    )
                    for f in findings
                ],
            )

        record_state_event(
            conn,
            entity_type="collision_report",
            entity_id=str(report_id),
            from_state=None,
            to_state="BLOCKED" if blocking_count > 0 else "CLEAN",
            actor="collision_gate",
            reason="GLOBAL_COLLISION_CHECK",
            detail={
                "snapshot_id": target_sid,
                "class_a": class_a_count,
                "class_b": class_b_count,
                "class_c": class_c_count,
                "class_d": class_d_count,
                "blocking_count": blocking_count,
            },
            created_at=now_utc,
        )
        conn.execute("COMMIT;")
    except sqlite3.OperationalError as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        if is_busy_error(exc):
            raise StateDBBusyError(f"State DB locked during check-collisions: {exc}") from exc
        raise
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise

    report = CollisionGateReport(
        report_id=report_id,
        snapshot_id=target_sid,
        class_a_count=class_a_count,
        class_b_count=class_b_count,
        class_c_count=class_c_count,
        class_d_count=class_d_count,
        blocking_count=blocking_count,
        baseline_satisfied_count=baseline_satisfied_count,
        findings=findings,
    )

    if raise_on_block and blocking_count > 0:
        blocking_preview = [f.to_dict() for f in findings if f.severity == "BLOCK"][:20]
        raise GlobalCollisionError(
            f"Global XUAT collision gate BLOCKED snapshot {target_sid}: "
            f"{blocking_count} blocker(s) "
            f"(Class B={class_b_count}, Class C={class_c_count}, Class D={class_d_count}).",
            detail={
                **report.to_summary_dict(),
                "blocking_items": blocking_preview,
            },
        )

    return report
