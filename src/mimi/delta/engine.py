"""Two-transaction `PREPARING -> COMPLETE` Delta engine (RFC-0001 §3.3-§3.5, ADR-0003).

Invariants enforced:
- Single-active-ingest lease (`ingest_leases`) acquired in Tx 1 BEFORE Master DB extraction
  so extraction failures leave an explicit `FAILED` attempt record and live concurrent
  ingests are never swept or corrupted.
- Startup sweep marks ONLY demonstrably abandoned `PREPARING` snapshots (no active
  unexpired lease) as `FAILED`.
- Duplicate `run_hash` detection, latest `COMPLETE` baseline load, mass-removal circuit
  breaker evaluation, and `UPDATE master_snapshots ... WHERE status = 'PREPARING'`
  all execute atomically inside Tx 2's `BEGIN IMMEDIATE` write lock.
- Manually `ARCHIVED` entries are NEVER automatically resurrected to `ACTIVE` by ingestion.
- `UNCHANGED` is defined by exact `key_text` equality (`source_version_id`); raw SQLite
  representation changes log `RAW_REPRESENTATION_DRIFT` while preserving approvals.
- `CONTEXT_CHANGED` demotes `APPROVED`/`REVIEWED -> DRAFTED` whenever owner/scope or RF
  replacement metadata changes.
- Post-ingest verification executes both `PRAGMA integrity_check` and
  `PRAGMA foreign_key_check`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mimi.exit_codes import (
    CorruptStateDBError,
    MassRemovalError,
    StateDBBusyError,
)
from mimi.extract.catalog import ExtractedEntry, ExtractionBundle, extract_derived_v1
from mimi.state.db import is_busy_error
from mimi.state.transitions import (
    record_state_event,
    transition_entry_presence,
    transition_work_state,
    utc_now_iso,
)

MASS_REMOVAL_MIN_PREV_ACTIVE = 20
MASS_REMOVAL_RATIO_THRESHOLD = 0.20
DEFAULT_LEASE_TTL_SECONDS = 300


@dataclass(frozen=True)
class DeltaIngestReport:
    """Structured summary returned by `ingest_master_snapshot`."""

    snapshot_id: int
    baseline_snapshot_id: int | None
    noop: bool
    abandoned_swept: int
    master_db_sha256: str
    schema_fingerprint: str
    run_hash: str
    profile_id: str
    total_extracted: int
    new_count: int
    unchanged_count: int
    raw_drift_count: int
    context_changed_count: int
    modified_count: int
    removed_count: int
    restored_count: int
    archived_preserved_count: int
    warnings: list[dict[str, Any]]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "baseline_snapshot_id": self.baseline_snapshot_id,
            "noop": self.noop,
            "abandoned_swept": self.abandoned_swept,
            "master_db_sha256": self.master_db_sha256,
            "schema_fingerprint": self.schema_fingerprint,
            "run_hash": self.run_hash,
            "profile_id": self.profile_id,
            "total_extracted": self.total_extracted,
            "counts": {
                "new": self.new_count,
                "unchanged": self.unchanged_count,
                "raw_representation_drift": self.raw_drift_count,
                "context_changed": self.context_changed_count,
                "modified": self.modified_count,
                "removed": self.removed_count,
                "restored": self.restored_count,
                "archived_preserved": self.archived_preserved_count,
            },
        }


@dataclass(frozen=True)
class _BaselineEntry:
    entry_id: str
    source_table: str
    source_version_id: int
    raw_text: str
    key_text: str
    context_sha256: str
    presence: str


def _utc_plus_seconds_iso(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def sweep_abandoned_preparing_snapshots(
    conn: sqlite3.Connection,
    *,
    now_utc: str | None = None,
) -> list[int]:
    """Mark demonstrably abandoned `PREPARING` snapshots (no active lease) as `FAILED`."""
    ts = now_utc or utc_now_iso()
    stale_ids = [
        int(row[0])
        for row in conn.execute(
            "SELECT snapshot_id FROM master_snapshots "
            "WHERE status = 'PREPARING' "
            "  AND snapshot_id NOT IN ("
            "      SELECT snapshot_id FROM ingest_leases WHERE expires_at > ?"
            "  ) "
            "ORDER BY snapshot_id ASC;",
            (ts,),
        ).fetchall()
    ]
    for sid in stale_ids:
        cur = conn.execute(
            "UPDATE master_snapshots SET status = 'FAILED', completed_at = ? "
            "WHERE snapshot_id = ? AND status = 'PREPARING';",
            (ts, sid),
        )
        if cur.rowcount == 1:
            record_state_event(
                conn,
                entity_type="master_snapshot",
                entity_id=str(sid),
                from_state="PREPARING",
                to_state="FAILED",
                actor="delta",
                reason="ABANDONED_PREPARING_SWEEP",
                created_at=ts,
            )
    return stale_ids


def _rollback_quietly(conn: sqlite3.Connection) -> None:
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
    except sqlite3.Error:
        pass


def _abort_preparing_snapshot(
    conn: sqlite3.Connection,
    *,
    snapshot_id: int,
    owner_token: str,
    reason: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """Mark an owned `PREPARING` snapshot `FAILED` and release its lease if still owned."""
    ts = utc_now_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        cur = conn.execute(
            "UPDATE master_snapshots SET status = 'FAILED', completed_at = ? "
            "WHERE snapshot_id = ? AND status = 'PREPARING';",
            (ts, snapshot_id),
        )
        conn.execute(
            "DELETE FROM ingest_leases WHERE lease_id = 1 AND owner_token = ?;",
            (owner_token,),
        )
        if cur.rowcount == 1:
            record_state_event(
                conn,
                entity_type="master_snapshot",
                entity_id=str(snapshot_id),
                from_state="PREPARING",
                to_state="FAILED",
                actor="delta",
                reason=reason,
                detail=detail,
                created_at=ts,
            )
        conn.execute("COMMIT;")
    except Exception:
        _rollback_quietly(conn)
        raise


def _load_latest_complete_baseline(
    conn: sqlite3.Connection,
) -> tuple[int | None, dict[str, _BaselineEntry]]:
    row = conn.execute(
        "SELECT snapshot_id FROM master_snapshots "
        "WHERE status = 'COMPLETE' ORDER BY snapshot_id DESC LIMIT 1;"
    ).fetchone()
    if row is None:
        return None, {}

    baseline_id = int(row[0])
    rows = conn.execute(
        """
        SELECT
            se.entry_id,
            e.source_table,
            se.source_version_id,
            se.raw_text,
            sv.key_text,
            se.context_sha256,
            e.presence
        FROM snapshot_entries AS se
        JOIN entries AS e
            ON e.entry_id = se.entry_id
        JOIN source_versions AS sv
            ON sv.source_version_id = se.source_version_id
           AND sv.entry_id = se.entry_id
        WHERE se.snapshot_id = ?;
        """,
        (baseline_id,),
    ).fetchall()

    baseline: dict[str, _BaselineEntry] = {}
    for item in rows:
        entry = _BaselineEntry(
            entry_id=str(item[0]),
            source_table=str(item[1]),
            source_version_id=int(item[2]),
            raw_text=str(item[3]),
            key_text=str(item[4]),
            context_sha256=str(item[5]),
            presence=str(item[6]),
        )
        baseline[entry.entry_id] = entry
    return baseline_id, baseline


def _check_mass_removal_breaker(
    baseline: dict[str, _BaselineEntry],
    extracted_ids: set[str],
) -> list[dict[str, Any]]:
    """Evaluate per-table mass-removal ratios against ACTIVE entries in the baseline."""
    active_by_table: dict[str, int] = defaultdict(int)
    removed_by_table: dict[str, int] = defaultdict(int)

    for entry in baseline.values():
        if entry.presence != "ACTIVE":
            continue
        active_by_table[entry.source_table] += 1
        if entry.entry_id not in extracted_ids:
            removed_by_table[entry.source_table] += 1

    tripped: list[dict[str, Any]] = []
    for table_name in sorted(active_by_table):
        prev_active = active_by_table[table_name]
        removed = removed_by_table.get(table_name, 0)
        if prev_active >= MASS_REMOVAL_MIN_PREV_ACTIVE:
            ratio = removed / prev_active
            if ratio > MASS_REMOVAL_RATIO_THRESHOLD:
                tripped.append(
                    {
                        "table": table_name,
                        "prev_active": prev_active,
                        "removed_count": removed,
                        "ratio": round(ratio, 6),
                        "threshold": MASS_REMOVAL_RATIO_THRESHOLD,
                    }
                )
    return tripped


def _ensure_source_version(
    conn: sqlite3.Connection,
    entry: ExtractedEntry,
) -> int:
    conn.execute(
        """
        INSERT OR IGNORE INTO source_versions(
            entry_id, raw_text, key_text, source_sha256, placeholder_sig, tag_sig
        ) VALUES (?, ?, ?, ?, ?, ?);
        """,
        (
            entry.entry_id,
            entry.raw_text,
            entry.key_text,
            entry.source_sha256,
            entry.placeholder_sig,
            entry.tag_sig,
        ),
    )
    row = conn.execute(
        "SELECT source_version_id FROM source_versions WHERE entry_id = ? AND key_text = ?;",
        (entry.entry_id, entry.key_text),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"Failed to resolve source_version_id for {entry.entry_id}.")
    return int(row[0])


def _handle_context_change_on_existing_work(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    source_version_id: int,
    new_context_sha256: str,
    old_context_sha256: str,
    snapshot_id: int,
    now_utc: str,
) -> None:
    work_row = conn.execute(
        "SELECT workflow_state, context_sha256 FROM entry_work "
        "WHERE entry_id = ? AND source_version_id = ?;",
        (entry_id, source_version_id),
    ).fetchone()
    if work_row is None:
        conn.execute(
            "INSERT INTO entry_work("
            "entry_id, source_version_id, workflow_state, selected_revision_id, "
            "context_sha256, updated_at"
            ") VALUES (?, ?, 'UNTRANSLATED', NULL, ?, ?);",
            (entry_id, source_version_id, new_context_sha256, now_utc),
        )
        return

    state = str(work_row[0])
    detail = {
        "snapshot_id": snapshot_id,
        "old_context_sha256": old_context_sha256,
        "new_context_sha256": new_context_sha256,
    }
    if state in ("APPROVED", "REVIEWED"):
        transition_work_state(
            conn,
            entry_id=entry_id,
            source_version_id=source_version_id,
            to_state="DRAFTED",
            actor="delta",
            reason="CONTEXT_CHANGED",
            keep_selected_revision=True,
            context_sha256=new_context_sha256,
            detail=detail,
            now_utc=now_utc,
        )
    else:
        conn.execute(
            "UPDATE entry_work SET context_sha256 = ?, reviewed_context_sha256 = NULL, "
            "approved_by = NULL, approved_at = NULL, updated_at = ? "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (new_context_sha256, now_utc, entry_id, source_version_id),
        )
        record_state_event(
            conn,
            entity_type="entry_work",
            entity_id=f"{entry_id}:{source_version_id}",
            from_state=state,
            to_state=state,
            actor="delta",
            reason="CONTEXT_CHANGED",
            detail=detail,
            created_at=now_utc,
        )


def _acquire_preparing_lease(
    conn: sqlite3.Connection,
    *,
    master_db_path: Path,
    owner_token: str,
    lease_ttl_seconds: int,
) -> tuple[int, int]:
    """Tx 1: Acquire singleton ingest lease, sweep abandoned PREPARING rows, insert PREPARING."""
    if lease_ttl_seconds <= 0:
        raise ValueError("lease_ttl_seconds must be positive.")

    now_tx1 = utc_now_iso()
    expires_at = _utc_plus_seconds_iso(lease_ttl_seconds)

    try:
        conn.execute("BEGIN IMMEDIATE;")
        lease_row = conn.execute(
            "SELECT owner_token, snapshot_id, expires_at FROM ingest_leases WHERE lease_id = 1;"
        ).fetchone()
        if lease_row is not None:
            active_owner = str(lease_row[0])
            active_sid = int(lease_row[1])
            active_expires = str(lease_row[2])
            if active_expires > now_tx1:
                conn.execute("ROLLBACK;")
                raise StateDBBusyError(
                    f"Another ingest is already active (snapshot_id={active_sid}, "
                    f"owner={active_owner}, expires_at={active_expires}).",
                    error_code="INGEST_LEASE_BUSY",
                    detail={
                        "active_owner": active_owner,
                        "active_snapshot_id": active_sid,
                        "expires_at": active_expires,
                    },
                )
            # Expired lease: clear it so its abandoned PREPARING snapshot can be swept.
            conn.execute("DELETE FROM ingest_leases WHERE lease_id = 1;")

        abandoned = sweep_abandoned_preparing_snapshots(conn, now_utc=now_tx1)

        provisional_run_hash = f"preparing:{owner_token}"
        provisional_prov = json.dumps(
            {
                "master_db_path": str(master_db_path),
                "owner_token": owner_token,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        cur = conn.execute(
            "INSERT INTO master_snapshots("
            "status, db_sha256, schema_fingerprint, adapter_profile, "
            "provenance_json, run_hash, created_at"
            ") VALUES ('PREPARING', '', '', 'pending', ?, ?, ?);",
            (provisional_prov, provisional_run_hash, now_tx1),
        )
        if cur.lastrowid is None:
            raise RuntimeError("Failed to obtain snapshot_id for PREPARING snapshot.")
        snapshot_id = int(cur.lastrowid)

        conn.execute(
            "INSERT INTO ingest_leases("
            "lease_id, owner_token, snapshot_id, acquired_at, expires_at"
            ") VALUES (1, ?, ?, ?, ?);",
            (owner_token, snapshot_id, now_tx1, expires_at),
        )
        record_state_event(
            conn,
            entity_type="master_snapshot",
            entity_id=str(snapshot_id),
            from_state=None,
            to_state="PREPARING",
            actor="delta",
            reason="INGEST_STARTED",
            detail={"owner_token": owner_token, "master_db_path": str(master_db_path)},
            created_at=now_tx1,
        )
        conn.execute("COMMIT;")
        return snapshot_id, len(abandoned)
    except StateDBBusyError:
        _rollback_quietly(conn)
        raise
    except sqlite3.OperationalError as exc:
        _rollback_quietly(conn)
        if is_busy_error(exc):
            raise StateDBBusyError(
                f"State DB locked during ingest Tx 1: {exc}",
                detail={"phase": "tx1_preparing"},
            ) from exc
        raise
    except Exception:
        _rollback_quietly(conn)
        raise


def ingest_master_snapshot(
    state_conn: sqlite3.Connection,
    master_db_path: str | Path,
    *,
    profile_config_path: Path | None = None,
    quarantine_dir: Path | None = None,
    allow_mass_removal: bool = False,
    run_quick_check: bool = False,
    lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    owner_token: str | None = None,
) -> DeltaIngestReport:
    """Acquire lease + PREPARING attempt, extract Master DB read-only, and publish atomically."""
    resolved_owner = owner_token or f"pid:{os.getpid()}:{uuid.uuid4().hex}"
    snapshot_id, abandoned_swept = _acquire_preparing_lease(
        state_conn,
        master_db_path=Path(master_db_path),
        owner_token=resolved_owner,
        lease_ttl_seconds=lease_ttl_seconds,
    )

    try:
        bundle = extract_derived_v1(
            master_db_path,
            profile_config_path=profile_config_path,
            quarantine_dir=quarantine_dir,
            run_quick_check=run_quick_check,
        )
    except BaseException as exc:
        try:
            _abort_preparing_snapshot(
                state_conn,
                snapshot_id=snapshot_id,
                owner_token=resolved_owner,
                reason="EXTRACTION_FAILED",
                detail={"error": f"{type(exc).__name__}: {exc}"},
            )
        except sqlite3.Error:
            pass
        raise

    return _publish_extraction_bundle_tx2(
        state_conn,
        bundle,
        snapshot_id=snapshot_id,
        owner_token=resolved_owner,
        abandoned_swept=abandoned_swept,
        allow_mass_removal=allow_mass_removal,
    )


def _verify_active_lease_and_preparing(
    conn: sqlite3.Connection,
    *,
    snapshot_id: int,
    owner_token: str,
) -> None:
    lease_row = conn.execute(
        "SELECT owner_token, snapshot_id FROM ingest_leases WHERE lease_id = 1;"
    ).fetchone()
    if lease_row is None or str(lease_row[0]) != owner_token or int(lease_row[1]) != snapshot_id:
        raise StateDBBusyError(
            f"Ingest lease for snapshot {snapshot_id} (owner={owner_token}) was lost before Tx 2.",
            error_code="INGEST_LEASE_LOST",
            detail={"snapshot_id": snapshot_id, "owner_token": owner_token},
        )

    snap_row = conn.execute(
        "SELECT status FROM master_snapshots WHERE snapshot_id = ?;",
        (snapshot_id,),
    ).fetchone()
    if snap_row is None or str(snap_row[0]) != "PREPARING":
        actual = str(snap_row[0]) if snap_row is not None else "MISSING"
        raise StateDBBusyError(
            f"Snapshot {snapshot_id} is no longer PREPARING (actual={actual}); aborting Tx 2.",
            error_code="INGEST_LEASE_LOST",
            detail={"snapshot_id": snapshot_id, "actual_status": actual},
        )


def _publish_extraction_bundle_tx2(
    conn: sqlite3.Connection,
    bundle: ExtractionBundle,
    *,
    snapshot_id: int,
    owner_token: str,
    abandoned_swept: int,
    allow_mass_removal: bool,
) -> DeltaIngestReport:
    warnings_dicts = [w.to_dict() for w in bundle.warnings]
    now_tx2 = utc_now_iso()
    provenance_json = json.dumps(
        {
            "master_db_path": bundle.master_db_path,
            "master_db_size_bytes": bundle.master_db_size_bytes,
            "owner_token": owner_token,
            "table_count": len(bundle.tables),
            "entry_count": len(bundle.entries),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )

    baseline_id: int | None = None
    new_count = 0
    unchanged_count = 0
    raw_drift_count = 0
    context_changed_count = 0
    modified_count = 0
    removed_count = 0
    restored_count = 0
    archived_preserved_count = 0

    try:
        conn.execute("BEGIN IMMEDIATE;")

        # 1. Verify we still own the ingest lease and our snapshot is still PREPARING.
        _verify_active_lease_and_preparing(
            conn,
            snapshot_id=snapshot_id,
            owner_token=owner_token,
        )

        # 2. Recheck duplicate COMPLETE run_hash strictly under the Tx 2 write lock.
        existing = conn.execute(
            "SELECT snapshot_id FROM master_snapshots "
            "WHERE run_hash = ? AND status = 'COMPLETE' LIMIT 1;",
            (bundle.run_hash,),
        ).fetchone()
        if existing is not None:
            existing_id = int(existing[0])
            conn.execute(
                "DELETE FROM ingest_leases WHERE lease_id = 1 AND owner_token = ?;",
                (owner_token,),
            )
            conn.execute(
                "DELETE FROM master_snapshots WHERE snapshot_id = ? AND status = 'PREPARING';",
                (snapshot_id,),
            )
            record_state_event(
                conn,
                entity_type="master_snapshot",
                entity_id=str(existing_id),
                from_state="COMPLETE",
                to_state="COMPLETE",
                actor="delta",
                reason="INGEST_IDEMPOTENT_NOOP",
                detail={"run_hash": bundle.run_hash, "discarded_preparing_id": snapshot_id},
                created_at=now_tx2,
            )
            conn.execute("COMMIT;")
            return DeltaIngestReport(
                snapshot_id=existing_id,
                baseline_snapshot_id=existing_id,
                noop=True,
                abandoned_swept=abandoned_swept,
                master_db_sha256=bundle.master_db_sha256,
                schema_fingerprint=bundle.schema_fingerprint,
                run_hash=bundle.run_hash,
                profile_id=bundle.profile_id,
                total_extracted=len(bundle.entries),
                new_count=0,
                unchanged_count=len(bundle.entries),
                raw_drift_count=0,
                context_changed_count=0,
                modified_count=0,
                removed_count=0,
                restored_count=0,
                archived_preserved_count=0,
                warnings=warnings_dicts,
            )

        # 3. Load latest COMPLETE baseline & evaluate mass-removal breaker inside Tx 2 lock.
        baseline_id, baseline = _load_latest_complete_baseline(conn)
        extracted_ids = {entry.entry_id for entry in bundle.entries}

        if baseline_id is not None and not allow_mass_removal:
            tripped = _check_mass_removal_breaker(baseline, extracted_ids)
            if tripped:
                conn.execute(
                    "UPDATE master_snapshots "
                    "SET status = 'FAILED', db_sha256 = ?, schema_fingerprint = ?, "
                    "    adapter_profile = ?, provenance_json = ?, run_hash = ?, "
                    "    completed_at = ? "
                    "WHERE snapshot_id = ? AND status = 'PREPARING';",
                    (
                        bundle.master_db_sha256,
                        bundle.schema_fingerprint,
                        bundle.profile_id,
                        provenance_json,
                        bundle.run_hash,
                        now_tx2,
                        snapshot_id,
                    ),
                )
                conn.execute(
                    "DELETE FROM ingest_leases WHERE lease_id = 1 AND owner_token = ?;",
                    (owner_token,),
                )
                record_state_event(
                    conn,
                    entity_type="master_snapshot",
                    entity_id=str(snapshot_id),
                    from_state="PREPARING",
                    to_state="FAILED",
                    actor="delta",
                    reason="MASS_REMOVAL_BREAKER_TRIPPED",
                    detail={"baseline_snapshot_id": baseline_id, "tripped_tables": tripped},
                    created_at=now_tx2,
                )
                conn.execute("COMMIT;")
                raise MassRemovalError(
                    f"Mass-removal circuit breaker tripped on {len(tripped)} table(s); "
                    f"snapshot {snapshot_id} marked FAILED with zero removals committed "
                    f"(pass --allow-mass-removal to override).",
                    detail={
                        "snapshot_id": snapshot_id,
                        "baseline_snapshot_id": baseline_id,
                        "tripped_tables": tripped,
                    },
                )

        # 4. Publish units, snapshot_tables, entries, versions, links, work rows & COMPLETE.
        for unit in bundle.units:
            conn.execute(
                "INSERT INTO units(unit_id, unit_name_jp, unit_name_en, folder_slug) "
                "VALUES (?, ?, NULL, ?) "
                "ON CONFLICT(unit_id) DO UPDATE SET "
                "unit_name_jp = excluded.unit_name_jp, "
                "folder_slug = excluded.folder_slug;",
                (unit.unit_id, unit.unit_name_jp, unit.folder_slug),
            )

        for tbl in bundle.tables:
            conn.execute(
                "INSERT INTO snapshot_tables("
                "snapshot_id, table_name, row_count, pk_fingerprint, content_sha256, status"
                ") VALUES (?, ?, ?, ?, ?, ?);",
                (
                    snapshot_id,
                    tbl.table_name,
                    tbl.row_count,
                    tbl.pk_fingerprint,
                    tbl.content_sha256,
                    tbl.status,
                ),
            )

        existing_presence: dict[str, str] = {
            str(r[0]): str(r[1])
            for r in conn.execute("SELECT entry_id, presence FROM entries;").fetchall()
        }

        for entry in bundle.entries:
            prior_presence = existing_presence.get(entry.entry_id)
            if prior_presence is None:
                conn.execute(
                    "INSERT INTO entries("
                    "entry_id, source_table, record_key, field_path, presence, compile_policy"
                    ") VALUES (?, ?, ?, ?, 'ACTIVE', 'AUTO');",
                    (entry.entry_id, entry.source_table, entry.record_key, entry.field_path),
                )
                existing_presence[entry.entry_id] = "ACTIVE"

            sv_id = _ensure_source_version(conn, entry)

            conn.execute(
                "INSERT INTO snapshot_entries("
                "snapshot_id, entry_id, source_version_id, raw_text, "
                "routing_scope, context_sha256, context_json"
                ") VALUES (?, ?, ?, ?, ?, ?, ?);",
                (
                    snapshot_id,
                    entry.entry_id,
                    sv_id,
                    entry.raw_text,
                    entry.context.routing_scope,
                    entry.context.context_sha256,
                    entry.context.context_json,
                ),
            )

            for uid, rel_type in entry.context.relations:
                conn.execute(
                    "INSERT OR IGNORE INTO entry_unit_links("
                    "snapshot_id, entry_id, unit_id, relation_type"
                    ") VALUES (?, ?, ?, ?);",
                    (snapshot_id, entry.entry_id, uid, rel_type),
                )

            base_entry = baseline.get(entry.entry_id)

            if prior_presence is None:
                conn.execute(
                    "INSERT INTO entry_work("
                    "entry_id, source_version_id, workflow_state, selected_revision_id, "
                    "context_sha256, updated_at"
                    ") VALUES (?, ?, 'UNTRANSLATED', NULL, ?, ?);",
                    (entry.entry_id, sv_id, entry.context.context_sha256, now_tx2),
                )
                record_state_event(
                    conn,
                    entity_type="entry",
                    entity_id=entry.entry_id,
                    from_state=None,
                    to_state="ACTIVE",
                    actor="delta",
                    reason="NEW_ENTRY",
                    detail={"snapshot_id": snapshot_id, "source_version_id": sv_id},
                    created_at=now_tx2,
                )
                new_count += 1
                continue

            if prior_presence == "ARCHIVED":
                # RFC-0001 §3.4: Manually ARCHIVED entries must NEVER auto-resurrect to ACTIVE.
                existing_work = conn.execute(
                    "SELECT workflow_state, context_sha256 FROM entry_work "
                    "WHERE entry_id = ? AND source_version_id = ?;",
                    (entry.entry_id, sv_id),
                ).fetchone()
                if existing_work is None:
                    conn.execute(
                        "INSERT INTO entry_work("
                        "entry_id, source_version_id, workflow_state, selected_revision_id, "
                        "context_sha256, updated_at"
                        ") VALUES (?, ?, 'UNTRANSLATED', NULL, ?, ?);",
                        (entry.entry_id, sv_id, entry.context.context_sha256, now_tx2),
                    )
                archived_preserved_count += 1
                continue

            if prior_presence == "REMOVED":
                transition_entry_presence(
                    conn,
                    entry_id=entry.entry_id,
                    to_presence="ACTIVE",
                    actor="delta",
                    reason="RESTORED",
                    detail={"snapshot_id": snapshot_id, "source_version_id": sv_id},
                    now_utc=now_tx2,
                )
                existing_presence[entry.entry_id] = "ACTIVE"
                existing_work = conn.execute(
                    "SELECT workflow_state, context_sha256 FROM entry_work "
                    "WHERE entry_id = ? AND source_version_id = ?;",
                    (entry.entry_id, sv_id),
                ).fetchone()
                if existing_work is None:
                    conn.execute(
                        "INSERT INTO entry_work("
                        "entry_id, source_version_id, workflow_state, selected_revision_id, "
                        "context_sha256, updated_at"
                        ") VALUES (?, ?, 'NEEDS_RETRANSLATION', NULL, ?, ?);",
                        (entry.entry_id, sv_id, entry.context.context_sha256, now_tx2),
                    )
                elif str(existing_work[1]) != entry.context.context_sha256:
                    _handle_context_change_on_existing_work(
                        conn,
                        entry_id=entry.entry_id,
                        source_version_id=sv_id,
                        new_context_sha256=entry.context.context_sha256,
                        old_context_sha256=str(existing_work[1]),
                        snapshot_id=snapshot_id,
                        now_utc=now_tx2,
                    )
                restored_count += 1
                continue

            # Existing ACTIVE entry
            if base_entry is not None and base_entry.source_version_id == sv_id:
                if entry.raw_text != base_entry.raw_text:
                    raw_drift_count += 1
                    record_state_event(
                        conn,
                        entity_type="entry",
                        entity_id=entry.entry_id,
                        from_state="ACTIVE",
                        to_state="ACTIVE",
                        actor="delta",
                        reason="RAW_REPRESENTATION_DRIFT",
                        detail={
                            "snapshot_id": snapshot_id,
                            "source_version_id": sv_id,
                        },
                        created_at=now_tx2,
                    )

                if entry.context.context_sha256 != base_entry.context_sha256:
                    _handle_context_change_on_existing_work(
                        conn,
                        entry_id=entry.entry_id,
                        source_version_id=sv_id,
                        new_context_sha256=entry.context.context_sha256,
                        old_context_sha256=base_entry.context_sha256,
                        snapshot_id=snapshot_id,
                        now_utc=now_tx2,
                    )
                    context_changed_count += 1
                else:
                    unchanged_count += 1
            else:
                existing_work = conn.execute(
                    "SELECT workflow_state, context_sha256 FROM entry_work "
                    "WHERE entry_id = ? AND source_version_id = ?;",
                    (entry.entry_id, sv_id),
                ).fetchone()
                if existing_work is None:
                    conn.execute(
                        "INSERT INTO entry_work("
                        "entry_id, source_version_id, workflow_state, selected_revision_id, "
                        "context_sha256, updated_at"
                        ") VALUES (?, ?, 'NEEDS_RETRANSLATION', NULL, ?, ?);",
                        (entry.entry_id, sv_id, entry.context.context_sha256, now_tx2),
                    )
                    record_state_event(
                        conn,
                        entity_type="entry_work",
                        entity_id=f"{entry.entry_id}:{sv_id}",
                        from_state=None,
                        to_state="NEEDS_RETRANSLATION",
                        actor="delta",
                        reason="MODIFIED",
                        detail={
                            "snapshot_id": snapshot_id,
                            "previous_source_version_id": (
                                base_entry.source_version_id if base_entry else None
                            ),
                            "new_source_version_id": sv_id,
                        },
                        created_at=now_tx2,
                    )
                else:
                    if str(existing_work[1]) != entry.context.context_sha256:
                        _handle_context_change_on_existing_work(
                            conn,
                            entry_id=entry.entry_id,
                            source_version_id=sv_id,
                            new_context_sha256=entry.context.context_sha256,
                            old_context_sha256=str(existing_work[1]),
                            snapshot_id=snapshot_id,
                            now_utc=now_tx2,
                        )
                    else:
                        record_state_event(
                            conn,
                            entity_type="entry_work",
                            entity_id=f"{entry.entry_id}:{sv_id}",
                            from_state=str(existing_work[0]),
                            to_state=str(existing_work[0]),
                            actor="delta",
                            reason="REVERTED_TO_PRIOR_SOURCE_VERSION",
                            detail={"snapshot_id": snapshot_id, "source_version_id": sv_id},
                            created_at=now_tx2,
                        )
                modified_count += 1

        # Mark ACTIVE baseline entries missing from this snapshot as REMOVED
        for base_id_key in sorted(baseline):
            base_item = baseline[base_id_key]
            if base_item.presence != "ACTIVE":
                continue
            if base_id_key not in extracted_ids:
                transition_entry_presence(
                    conn,
                    entry_id=base_id_key,
                    to_presence="REMOVED",
                    actor="delta",
                    reason="MISSING_IN_SNAPSHOT",
                    detail={"snapshot_id": snapshot_id, "source_table": base_item.source_table},
                    now_utc=now_tx2,
                )
                removed_count += 1

        pub_cur = conn.execute(
            "UPDATE master_snapshots "
            "SET status = 'COMPLETE', db_sha256 = ?, schema_fingerprint = ?, "
            "    adapter_profile = ?, provenance_json = ?, run_hash = ?, completed_at = ? "
            "WHERE snapshot_id = ? AND status = 'PREPARING';",
            (
                bundle.master_db_sha256,
                bundle.schema_fingerprint,
                bundle.profile_id,
                provenance_json,
                bundle.run_hash,
                now_tx2,
                snapshot_id,
            ),
        )
        if pub_cur.rowcount != 1:
            raise StateDBBusyError(
                f"Failed to publish snapshot {snapshot_id}: expected status='PREPARING'.",
                error_code="INGEST_LEASE_LOST",
                detail={"snapshot_id": snapshot_id},
            )

        conn.execute(
            "DELETE FROM ingest_leases WHERE lease_id = 1 AND owner_token = ?;",
            (owner_token,),
        )
        record_state_event(
            conn,
            entity_type="master_snapshot",
            entity_id=str(snapshot_id),
            from_state="PREPARING",
            to_state="COMPLETE",
            actor="delta",
            reason="INGEST_PUBLISHED",
            detail={
                "baseline_snapshot_id": baseline_id,
                "new": new_count,
                "unchanged": unchanged_count,
                "raw_drift": raw_drift_count,
                "context_changed": context_changed_count,
                "modified": modified_count,
                "removed": removed_count,
                "restored": restored_count,
                "archived_preserved": archived_preserved_count,
            },
            created_at=now_tx2,
        )
        conn.execute("COMMIT;")
    except MassRemovalError:
        raise
    except StateDBBusyError:
        _rollback_quietly(conn)
        raise
    except sqlite3.OperationalError as exc:
        _rollback_quietly(conn)
        if is_busy_error(exc):
            try:
                _abort_preparing_snapshot(
                    conn,
                    snapshot_id=snapshot_id,
                    owner_token=owner_token,
                    reason="STATE_DB_BUSY_TX2",
                )
            except sqlite3.Error:
                pass
            raise StateDBBusyError(
                f"State DB locked during ingest Tx 2: {exc}",
                detail={"snapshot_id": snapshot_id, "phase": "tx2_publish"},
            ) from exc
        try:
            _abort_preparing_snapshot(
                conn,
                snapshot_id=snapshot_id,
                owner_token=owner_token,
                reason="INGEST_TX2_FAILED",
                detail={"error": str(exc)},
            )
        except sqlite3.Error:
            pass
        raise
    except Exception as exc:
        _rollback_quietly(conn)
        try:
            _abort_preparing_snapshot(
                conn,
                snapshot_id=snapshot_id,
                owner_token=owner_token,
                reason="INGEST_TX2_FAILED",
                detail={"error": f"{type(exc).__name__}: {exc}"},
            )
        except sqlite3.Error:
            pass
        raise

    # Post-ingest full integrity and foreign-key verification per ADR-0001
    ic_rows = conn.execute("PRAGMA integrity_check;").fetchall()
    if ic_rows != [("ok",)]:
        raise CorruptStateDBError(
            f"State DB failed post-ingest PRAGMA integrity_check: {ic_rows}",
            error_code="POST_INGEST_INTEGRITY_FAILED",
            detail={"snapshot_id": snapshot_id, "result": [str(r[0]) for r in ic_rows]},
        )
    fk_rows = conn.execute("PRAGMA foreign_key_check;").fetchall()
    if fk_rows:
        raise CorruptStateDBError(
            f"State DB failed post-ingest PRAGMA foreign_key_check: {fk_rows[:5]}",
            error_code="POST_INGEST_FK_FAILED",
            detail={"snapshot_id": snapshot_id, "violations": len(fk_rows)},
        )

    return DeltaIngestReport(
        snapshot_id=snapshot_id,
        baseline_snapshot_id=baseline_id,
        noop=False,
        abandoned_swept=abandoned_swept,
        master_db_sha256=bundle.master_db_sha256,
        schema_fingerprint=bundle.schema_fingerprint,
        run_hash=bundle.run_hash,
        profile_id=bundle.profile_id,
        total_extracted=len(bundle.entries),
        new_count=new_count,
        unchanged_count=unchanged_count,
        raw_drift_count=raw_drift_count,
        context_changed_count=context_changed_count,
        modified_count=modified_count,
        removed_count=removed_count,
        restored_count=restored_count,
        archived_preserved_count=archived_preserved_count,
        warnings=warnings_dicts,
    )


def get_state_status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return a deterministic status summary of snapshots, presence, and workflow counts."""
    ver_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version';").fetchone()
    schema_version = str(ver_row[0]) if ver_row else "unknown"

    snap_counts: dict[str, int] = {"COMPLETE": 0, "PREPARING": 0, "FAILED": 0}
    for status, cnt in conn.execute(
        "SELECT status, COUNT(*) FROM master_snapshots GROUP BY status;"
    ).fetchall():
        snap_counts[str(status)] = int(cnt)

    latest_row = conn.execute(
        "SELECT snapshot_id, db_sha256, schema_fingerprint, adapter_profile, "
        "run_hash, completed_at "
        "FROM master_snapshots WHERE status = 'COMPLETE' "
        "ORDER BY snapshot_id DESC LIMIT 1;"
    ).fetchone()
    latest_complete: dict[str, Any] | None = None
    if latest_row is not None:
        latest_complete = {
            "snapshot_id": int(latest_row[0]),
            "db_sha256": str(latest_row[1]),
            "schema_fingerprint": str(latest_row[2]),
            "adapter_profile": str(latest_row[3]),
            "run_hash": str(latest_row[4]),
            "completed_at": str(latest_row[5]) if latest_row[5] is not None else None,
        }

    presence_counts: dict[str, int] = {"ACTIVE": 0, "REMOVED": 0, "ARCHIVED": 0}
    for pres, cnt in conn.execute(
        "SELECT presence, COUNT(*) FROM entries GROUP BY presence;"
    ).fetchall():
        presence_counts[str(pres)] = int(cnt)

    work_counts: dict[str, int] = {
        "UNTRANSLATED": 0,
        "DRAFTED": 0,
        "REVIEWED": 0,
        "APPROVED": 0,
        "NEEDS_RETRANSLATION": 0,
        "FLAGGED": 0,
    }
    if latest_complete is not None:
        for state, cnt in conn.execute(
            """
            SELECT ew.workflow_state, COUNT(*)
            FROM snapshot_entries AS se
            JOIN entry_work AS ew
              ON ew.entry_id = se.entry_id
             AND ew.source_version_id = se.source_version_id
            WHERE se.snapshot_id = ?
            GROUP BY ew.workflow_state;
            """,
            (latest_complete["snapshot_id"],),
        ).fetchall():
            work_counts[str(state)] = int(cnt)

    unit_count_row = conn.execute("SELECT COUNT(*) FROM units;").fetchone()
    event_count_row = conn.execute("SELECT COUNT(*) FROM state_events;").fetchone()

    return {
        "schema_version": schema_version,
        "latest_complete_snapshot": latest_complete,
        "snapshots_by_status": snap_counts,
        "entries_by_presence": presence_counts,
        "current_snapshot_work_by_state": work_counts,
        "units_count": int(unit_count_row[0]) if unit_count_row else 0,
        "state_events_count": int(event_count_row[0]) if event_count_row else 0,
    }
