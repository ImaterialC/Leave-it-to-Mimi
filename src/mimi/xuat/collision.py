"""Global 4-form whitespace XUAT collision gate & Stage 3 codec gate (RFC-0001 §4.2, ADR-0008).

Deterministic evaluation order:
1. Class B (BLOCK, Exit 5): Same exact `key_text` across active translated Mimi entries
   (`DRAFTED`, `REVIEWED`, `APPROVED`) with conflicting target translations.
2. Class C (BLOCK, Exit 5): Distinct exact keys across `Mimi candidates U unmanaged external_keys`
   that collapse under XUAT's upstream 4 whitespace forms (`trimmed`, `ws_collapsed`,
   `trimmed_ws_collapsed`) with conflicting target translations, grouped canonically by the
   coarsest `trimmed_ws_collapsed` equivalence class with all triggering `matched_forms`.
3. Class D (BLOCK, Exit 5):
   - Active Mimi candidate whose exact `key_text` collides with an unmanaged `external_keys`
     entry carrying a conflicting translation (identical unscoped external translation marks
     the key baseline-satisfied without blocking; scoped external entries never satisfy global
     baseline).
   - Unmanaged `external_regex_rules` (`r:` / `sr:`) matching any active Mimi candidate's
     4 whitespace forms, or unverifiable (`.NET`-only / malformed) external regex rules
     failing closed whenever active Mimi candidates exist.
4. Class A (INFO, non-blocking): Same exact `key_text` + identical target translation across
   >= 2 active Mimi entries (not already baseline-satisfied by Class D), consolidated with
   lexicographic-min `source_table` tie-break.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any

from mimi.exit_codes import GlobalCollisionError, StateDBBusyError, XuatCodecError
from mimi.state.db import is_busy_error
from mimi.state.transitions import record_state_event, utc_now_iso
from mimi.xuat.codec import encode_xuat_line
from mimi.xuat.indexer import resolve_complete_snapshot
from mimi.xuat.lookup_forms import WhitespaceForms, compute_whitespace_forms
from mimi.xuat.regex_rules import (
    CompiledExternalRegex,
    compile_external_regex_rule,
    evaluate_external_regexes_detailed,
    parse_scope_json,
)
from mimi.xuat.tags import validate_tags_and_placeholders

# Only active translated states participate in collision & codec gates (excludes
# UNTRANSLATED, NEEDS_RETRANSLATION, and FLAGGED even if a stale revision pointer exists).
COLLISION_CANDIDATE_STATES = ("DRAFTED", "REVIEWED", "APPROVED")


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
    regex_unverifiable_count: int = 0
    regex_timeout_count: int = 0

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
            "regex_unverifiable_count": self.regex_unverifiable_count,
            "regex_timeout_count": self.regex_timeout_count,
        }


@dataclass(frozen=True)
class CodecGateReport:
    """Structured result of Stage 3 XUAT codec & tag/placeholder validation over active drafts."""

    snapshot_id: int
    checked_count: int
    violation_count: int
    violations: list[dict[str, Any]]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "checked_count": self.checked_count,
            "violation_count": self.violation_count,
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
    scope_json: str | None
    has_encoding_hazard: bool
    forms: WhitespaceForms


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
          AND ew.workflow_state IN ('DRAFTED', 'REVIEWED', 'APPROVED')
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
            ek.scope_json,
            ek.form_exact,
            ek.form_trimmed,
            ek.form_ws_collapsed,
            ek.form_trimmed_ws_collapsed,
            ek.has_encoding_hazard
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
                scope_json=str(row[4]) if row[4] is not None else None,
                has_encoding_hazard=bool(row[9]),
                forms=WhitespaceForms(
                    exact=str(row[5]),
                    trimmed=str(row[6]),
                    ws_collapsed=str(row[7]),
                    trimmed_ws_collapsed=str(row[8]),
                ),
            )
        )
    return out


def _load_unmanaged_regex_rules(conn: sqlite3.Connection) -> list[CompiledExternalRegex]:
    rows = conn.execute(
        """
        SELECT
            er.rule_id,
            ef.rel_path,
            er.line_no,
            er.rule_kind,
            er.decoded_key,
            er.decoded_value,
            er.scope_json,
            er.has_encoding_hazard
        FROM external_regex_rules AS er
        JOIN external_files AS ef
            ON ef.file_id = er.file_id
        WHERE er.managed_status = 'UNMANAGED'
        ORDER BY ef.rel_path ASC, er.line_no ASC, er.rule_id ASC;
        """
    ).fetchall()
    return [
        compile_external_regex_rule(
            rule_id=int(row[0]),
            rel_path=str(row[1]),
            line_no=int(row[2]),
            rule_kind=str(row[3]),
            decoded_key=str(row[4]),
            decoded_value=str(row[5]),
            scope_json=str(row[6]) if row[6] is not None else None,
            has_encoding_hazard=bool(row[7]),
        )
        for row in rows
    ]


def _format_external_ref(ext: _ExternalCandidate) -> dict[str, Any]:
    ref: dict[str, Any] = {"rel_path": ext.rel_path, "line_no": ext.line_no}
    scope = parse_scope_json(ext.scope_json)
    if scope is not None:
        ref["scope"] = scope
    return ref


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
    target_sid = resolve_complete_snapshot(
        conn,
        snapshot_id,
        action_label="checked for collisions",
    )
    mimi_items = _load_active_mimi_candidates(conn, target_sid)
    ext_items = _load_unmanaged_external_candidates(conn)
    ext_regex_rules = _load_unmanaged_regex_rules(conn)

    regex_matches: dict[int, list[list[str]]] = {}
    regex_unverifiable: dict[int, str] = {}
    regex_timeout_count = 0
    if mimi_items and ext_regex_rules:
        regex_result = evaluate_external_regexes_detailed(
            ext_regex_rules, [item.forms for item in mimi_items]
        )
        regex_matches = regex_result.matches
        regex_unverifiable = regex_result.unverifiable
        regex_timeout_count = regex_result.timed_out_count
        if regex_unverifiable:
            ext_regex_rules = [
                replace(rule, verifiable=False, compile_error=regex_unverifiable[rule.rule_id])
                if rule.rule_id in regex_unverifiable
                else rule
                for rule in ext_regex_rules
            ]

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
                    "external_refs": [_format_external_ref(e) for e in e_group],
                    "distinct_targets": distinct_targets,
                },
            )
        )

    # 3a. Class D (literal): Exact-key conflict against unmanaged PriconneRe-TL external keys
    baseline_satisfied_keys: set[str] = set()
    for exact_key in sorted(mimi_by_exact):
        ext_group = ext_by_exact.get(exact_key)
        if not ext_group:
            continue
        m_group = mimi_by_exact[exact_key]
        mimi_targets = sorted({m.target_text for m in m_group})
        ext_targets = sorted({e.target_text for e in ext_group})
        targets_match = (
            len(mimi_targets) == 1 and len(ext_targets) == 1 and mimi_targets[0] == ext_targets[0]
        )
        if targets_match:
            # Only unscoped global external entries satisfy Mimi's global baseline
            if any(e.scope_json is None and not e.has_encoding_hazard for e in ext_group):
                baseline_satisfied_keys.add(exact_key)
                baseline_satisfied_count += 1
                continue
            if not any(e.has_encoding_hazard for e in ext_group):
                continue

        class_d_count += 1
        key_sha = hashlib.sha256(exact_key.encode("utf-8")).hexdigest()
        findings.append(
            CollisionFinding(
                collision_class="D",
                severity="BLOCK",
                normalized_form=f"external_exact:{key_sha}",
                detail={
                    "conflict_kind": (
                        "LITERAL_ENCODING_HAZARD" if targets_match else "LITERAL_EXACT"
                    ),
                    "key_sha256": key_sha,
                    "mimi_entry_ids": [m.entry_id for m in m_group],
                    "mimi_targets": mimi_targets,
                    "external_targets": ext_targets,
                    "external_refs": [_format_external_ref(e) for e in ext_group],
                },
            )
        )

    # 3b. Class D (regex/splitter): Unmanaged `r:`/`sr:` overrides (fail-closed if unverifiable)
    if mimi_items and ext_regex_rules:
        for rule in ext_regex_rules:
            scope_dict = parse_scope_json(rule.scope_json)
            if not rule.verifiable:
                class_d_count += 1
                detail: dict[str, Any] = {
                    "conflict_kind": "UNVERIFIABLE_EXTERNAL_REGEX",
                    "rule_id": rule.rule_id,
                    "rule_kind": rule.rule_kind,
                    "rel_path": rule.rel_path,
                    "line_no": rule.line_no,
                    "pattern": rule.pattern,
                    "compile_error": rule.compile_error,
                    "mimi_candidate_count": len(mimi_items),
                }
                if scope_dict is not None:
                    detail["scope"] = scope_dict
                findings.append(
                    CollisionFinding(
                        collision_class="D",
                        severity="BLOCK",
                        normalized_form=f"external_regex_unverifiable:{rule.rule_id}",
                        detail=detail,
                    )
                )
                continue

            matched_eids: list[str] = []
            matched_form_names: set[str] = set()
            rule_matches = regex_matches.get(rule.rule_id, {})
            for item_index, hits in rule_matches.items():
                item = mimi_items[item_index]
                if hits:
                    matched_eids.append(item.entry_id)
                    matched_form_names.update(hits)

            if matched_eids:
                class_d_count += 1
                conflict_kind = (
                    "SPLITTER_REGEX_OVERRIDE"
                    if rule.rule_kind == "SPLITTER_REGEX"
                    else "REGEX_OVERRIDE"
                )
                rx_detail: dict[str, Any] = {
                    "conflict_kind": conflict_kind,
                    "rule_id": rule.rule_id,
                    "rule_kind": rule.rule_kind,
                    "rel_path": rule.rel_path,
                    "line_no": rule.line_no,
                    "pattern": rule.pattern,
                    "matched_forms": sorted(matched_form_names),
                    "mimi_entry_ids": matched_eids,
                }
                if scope_dict is not None:
                    rx_detail["scope"] = scope_dict
                findings.append(
                    CollisionFinding(
                        collision_class="D",
                        severity="BLOCK",
                        normalized_form=f"external_regex:{rule.rule_id}",
                        detail=rx_detail,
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
        "regex_unverifiable_count": sum(not rule.verifiable for rule in ext_regex_rules),
        "regex_timeout_count": regex_timeout_count,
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
        regex_unverifiable_count=sum(not rule.verifiable for rule in ext_regex_rules),
        regex_timeout_count=regex_timeout_count,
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


def run_codec_validation_gate(
    conn: sqlite3.Connection,
    *,
    snapshot_id: int | None = None,
    raise_on_block: bool = True,
) -> CodecGateReport:
    """Validate all active translated Mimi candidates against XUAT codec & tag/placeholder rules.

    Raises `XuatCodecError` (Exit 7, `VALIDATION_OR_CODEC_BLOCKED`) when any active candidate
    fails `encode_xuat_line()` round-trip safety or `validate_tags_and_placeholders()`.
    """
    target_sid = resolve_complete_snapshot(
        conn,
        snapshot_id,
        action_label="validated",
    )
    mimi_items = _load_active_mimi_candidates(conn, target_sid)
    violations: list[dict[str, Any]] = []

    for item in mimi_items:
        try:
            encode_xuat_line(item.key_text, item.target_text)
        except XuatCodecError as exc:
            violations.append(
                {
                    "entry_id": item.entry_id,
                    "kind": "CODEC",
                    "code": exc.error_code,
                    "message": str(exc),
                    "detail": dict(exc.detail),
                }
            )

        tag_result = validate_tags_and_placeholders(item.key_text, item.target_text)
        if not tag_result.ok:
            violations.append(
                {
                    "entry_id": item.entry_id,
                    "kind": "TAG_OR_PLACEHOLDER",
                    "code": "TAG_OR_PLACEHOLDER_MISMATCH",
                    "message": ", ".join(tag_result.errors),
                    "detail": {"errors": list(tag_result.errors)},
                }
            )

    report = CodecGateReport(
        snapshot_id=target_sid,
        checked_count=len(mimi_items),
        violation_count=len(violations),
        violations=violations,
    )

    if raise_on_block and violations:
        raise XuatCodecError(
            f"XUAT codec/tag validation BLOCKED snapshot {target_sid}: "
            f"{len(violations)} violation(s) across {len(mimi_items)} active candidate(s).",
            error_code="XUAT_CODEC_VALIDATION_BLOCKED",
            detail={
                **report.to_summary_dict(),
                "violations": violations[:20],
            },
        )

    return report
