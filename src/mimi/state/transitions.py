"""Strict atomic workflow and presence state-machine transitions (RFC-0001 §3.3, ADR-0006)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from mimi.exit_codes import (
    IllegalStateTransitionError,
    StateDBBusyError,
    WorkflowValidationError,
)
from mimi.state.db import is_busy_error

WORKFLOW_STATES = frozenset(
    {
        "UNTRANSLATED",
        "DRAFTED",
        "REVIEWED",
        "APPROVED",
        "NEEDS_RETRANSLATION",
        "FLAGGED",
    }
)

PRESENCE_STATES = frozenset({"ACTIVE", "REMOVED", "ARCHIVED"})

# Per ADR-0006 & RFC-0001 §3.3: APPROVED is strictly reachable from REVIEWED only.
ALLOWED_WORKFLOW_TRANSITIONS: dict[str, frozenset[str]] = {
    "UNTRANSLATED": frozenset({"DRAFTED", "REVIEWED", "FLAGGED"}),
    "DRAFTED": frozenset({"DRAFTED", "REVIEWED", "FLAGGED", "NEEDS_RETRANSLATION"}),
    "REVIEWED": frozenset({"REVIEWED", "APPROVED", "DRAFTED", "FLAGGED", "NEEDS_RETRANSLATION"}),
    "APPROVED": frozenset({"DRAFTED", "REVIEWED", "FLAGGED", "NEEDS_RETRANSLATION"}),
    "NEEDS_RETRANSLATION": frozenset({"DRAFTED", "REVIEWED", "FLAGGED"}),
    "FLAGGED": frozenset({"FLAGGED", "DRAFTED", "REVIEWED", "UNTRANSLATED", "NEEDS_RETRANSLATION"}),
}

ALLOWED_PRESENCE_TRANSITIONS: dict[str, frozenset[str]] = {
    "ACTIVE": frozenset({"REMOVED", "ARCHIVED"}),
    "REMOVED": frozenset({"ACTIVE", "ARCHIVED"}),
    "ARCHIVED": frozenset({"ACTIVE"}),
}


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _atomic_transition_tx(conn: sqlite3.Connection) -> Iterator[None]:
    """Guarantee state read, validation, update, and audit insert execute atomically.

    Uses a SQLite SAVEPOINT when nested inside an active caller transaction, or
    BEGIN IMMEDIATE when invoked standalone on an autocommit connection.
    """
    nested = conn.in_transaction
    sp_name = "mimi_state_transition"
    try:
        if nested:
            conn.execute(f"SAVEPOINT {sp_name};")
        else:
            conn.execute("BEGIN IMMEDIATE;")
    except sqlite3.OperationalError as exc:
        if is_busy_error(exc):
            raise StateDBBusyError(
                f"State DB locked during state transition: {exc}",
            ) from exc
        raise

    try:
        yield
        if nested:
            conn.execute(f"RELEASE SAVEPOINT {sp_name};")
        else:
            conn.execute("COMMIT;")
    except Exception:
        try:
            if nested:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
                conn.execute(f"RELEASE SAVEPOINT {sp_name};")
            elif conn.in_transaction:
                conn.execute("ROLLBACK;")
        except sqlite3.Error:
            pass
        raise


def record_state_event(
    conn: sqlite3.Connection,
    *,
    entity_type: str,
    entity_id: str,
    from_state: str | None,
    to_state: str,
    actor: str,
    reason: str,
    detail: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> None:
    """Append an immutable audit event row to `state_events`."""
    ts = created_at or utc_now_iso()
    detail_json = (
        json.dumps(detail, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        if detail is not None
        else None
    )
    conn.execute(
        "INSERT INTO state_events("
        "entity_type, entity_id, from_state, to_state, actor, reason, detail_json, created_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
        (entity_type, entity_id, from_state, to_state, actor, reason, detail_json, ts),
    )


def create_revision(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    source_version_id: int,
    target_text: str,
    origin: str,
    confidence: float | None = None,
    notes: str | None = None,
    validator_verdict: str | None = None,
    validator_report_json: str | None = None,
    validator_policy_sha256: str | None = None,
    agent_role: str | None = None,
    seed_run_id: int | None = None,
    created_at: str | None = None,
) -> int:
    """Insert a translation revision bound to `(entry_id, source_version_id)`."""
    ts = created_at or utc_now_iso()
    with _atomic_transition_tx(conn):
        cursor = conn.execute(
            "INSERT INTO revisions("
            "entry_id, source_version_id, target_text, origin, confidence, notes, created_at, "
            "validator_verdict, validator_report_json, validator_policy_sha256, "
            "agent_role, seed_run_id"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
            (
                entry_id,
                source_version_id,
                target_text,
                origin,
                confidence,
                notes,
                ts,
                validator_verdict,
                validator_report_json,
                validator_policy_sha256,
                agent_role,
                seed_run_id,
            ),
        )
        if cursor.lastrowid is None:
            raise RuntimeError("Failed to obtain revision_id from INSERT INTO revisions.")
        return int(cursor.lastrowid)


def transition_work_state(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    source_version_id: int,
    to_state: str,
    actor: str,
    reason: str,
    selected_revision_id: int | None = None,
    keep_selected_revision: bool = True,
    context_sha256: str | None = None,
    expected_context_sha256: str | None = None,
    expected_policy_sha256: str | None = None,
    approved_by: str | None = None,
    approved_at: str | None = None,
    detail: dict[str, Any] | None = None,
    now_utc: str | None = None,
) -> tuple[str, str]:
    """Atomically validate and apply a legal `entry_work` workflow transition with audit event."""
    if to_state not in WORKFLOW_STATES:
        raise IllegalStateTransitionError(
            f"Unknown target workflow_state: {to_state!r}",
            detail={"entry_id": entry_id, "to_state": to_state},
        )

    with _atomic_transition_tx(conn):
        row = conn.execute(
            "SELECT workflow_state, selected_revision_id, context_sha256, "
            "reviewed_context_sha256, approved_by, approved_at "
            "FROM entry_work WHERE entry_id = ? AND source_version_id = ?;",
            (entry_id, source_version_id),
        ).fetchone()
        if row is None:
            raise IllegalStateTransitionError(
                f"entry_work row not found for ({entry_id}, {source_version_id}).",
                detail={"entry_id": entry_id, "source_version_id": source_version_id},
            )

        from_state = str(row[0])
        current_rev_id = row[1]
        current_ctx = str(row[2])
        reviewed_ctx = row[3]

        allowed = ALLOWED_WORKFLOW_TRANSITIONS.get(from_state, frozenset())
        if to_state not in allowed:
            raise IllegalStateTransitionError(
                f"Illegal workflow transition {from_state} -> {to_state} for "
                f"({entry_id}, sv={source_version_id}).",
                detail={
                    "entry_id": entry_id,
                    "source_version_id": source_version_id,
                    "from_state": from_state,
                    "to_state": to_state,
                },
            )

        if to_state == "UNTRANSLATED":
            if selected_revision_id is not None:
                raise IllegalStateTransitionError(
                    "Transition to UNTRANSLATED cannot retain or set a selected_revision_id.",
                    detail={
                        "entry_id": entry_id,
                        "source_version_id": source_version_id,
                        "to_state": to_state,
                        "selected_revision_id": selected_revision_id,
                    },
                )
            next_rev_id = None
        else:
            next_rev_id = (
                selected_revision_id
                if selected_revision_id is not None
                else (current_rev_id if keep_selected_revision else None)
            )
        if to_state in ("REVIEWED", "APPROVED") and next_rev_id is None:
            raise IllegalStateTransitionError(
                f"Transition to {to_state} requires a non-null selected_revision_id.",
                detail={
                    "entry_id": entry_id,
                    "source_version_id": source_version_id,
                    "to_state": to_state,
                },
            )

        if next_rev_id is not None:
            rev_row = conn.execute(
                "SELECT validator_verdict, validator_policy_sha256 FROM revisions "
                "WHERE revision_id = ? AND entry_id = ? AND source_version_id = ?;",
                (next_rev_id, entry_id, source_version_id),
            ).fetchone()
            if rev_row is None:
                raise IllegalStateTransitionError(
                    f"Revision {next_rev_id} does not belong to "
                    f"({entry_id}, sv={source_version_id}).",
                    detail={
                        "entry_id": entry_id,
                        "source_version_id": source_version_id,
                        "selected_revision_id": next_rev_id,
                    },
                )

        ts = now_utc or utc_now_iso()
        next_ctx = context_sha256 if context_sha256 is not None else current_ctx
        approved_at_value = approved_at or ts
        if to_state == "REVIEWED":
            current_row = conn.execute(
                "SELECT se.context_sha256 FROM snapshot_entries AS se "
                "JOIN master_snapshots AS ms ON ms.snapshot_id = se.snapshot_id "
                "WHERE se.entry_id = ? AND se.source_version_id = ? AND ms.status = 'COMPLETE' "
                "AND ms.snapshot_id = (SELECT MAX(snapshot_id) FROM master_snapshots "
                "WHERE status='COMPLETE') "
                "LIMIT 1;",
                (entry_id, source_version_id),
            ).fetchone()
            if current_row is None:
                raise WorkflowValidationError(
                    "No current COMPLETE snapshot context exists for review.",
                    error_code="REVIEW_CONTEXT_STALE",
                    detail={"entry_id": entry_id, "source_version_id": source_version_id},
                )
            next_ctx = str(current_row[0])
            if context_sha256 is not None and next_ctx != context_sha256:
                raise WorkflowValidationError(
                    "Review context is stale.",
                    error_code="REVIEW_CONTEXT_STALE",
                    detail={"entry_id": entry_id, "source_version_id": source_version_id},
                )
            verdict = conn.execute(
                "SELECT validator_verdict FROM revisions WHERE revision_id = ? "
                "AND entry_id = ? AND source_version_id = ?;",
                (next_rev_id, entry_id, source_version_id),
            ).fetchone()
            if verdict is None or verdict[0] != "PASS":
                raise WorkflowValidationError(
                    "A passing validator revision is required to enter REVIEWED.",
                    error_code="REVISION_NOT_VALIDATED",
                    detail={"entry_id": entry_id, "revision_id": next_rev_id},
                )
            conn.execute(
                "UPDATE entry_work SET workflow_state = ?, selected_revision_id = ?, "
                "context_sha256 = ?, reviewed_context_sha256 = ?, approved_by = NULL, "
                "approved_at = NULL, updated_at = ? WHERE entry_id = ? AND source_version_id = ?;",
                (to_state, next_rev_id, next_ctx, next_ctx, ts, entry_id, source_version_id),
            )
        elif to_state == "APPROVED":
            if from_state != "REVIEWED":
                raise IllegalStateTransitionError(
                    f"Illegal workflow transition {from_state} -> APPROVED for {entry_id}.",
                    detail={"entry_id": entry_id, "from_state": from_state},
                )
            if not approved_by or not approved_by.strip() or not expected_context_sha256:
                raise IllegalStateTransitionError(
                    "Approval requires a nonblank approver and expected current context.",
                    error_code="APPROVAL_METADATA_REQUIRED",
                    detail={"entry_id": entry_id},
                )
            if reviewed_ctx != expected_context_sha256 or current_ctx != expected_context_sha256:
                raise WorkflowValidationError(
                    "Reviewed context is stale.",
                    error_code="REVIEW_CONTEXT_STALE",
                    detail={"entry_id": entry_id, "source_version_id": source_version_id},
                )
            verdict = conn.execute(
                "SELECT validator_verdict, validator_policy_sha256 FROM revisions "
                "WHERE revision_id = ? AND entry_id = ? AND source_version_id = ?;",
                (next_rev_id, entry_id, source_version_id),
            ).fetchone()
            if (
                verdict is None
                or verdict[0] != "PASS"
                or not expected_policy_sha256
                or verdict[1] != expected_policy_sha256
            ):
                raise WorkflowValidationError(
                    "Revision verdict or validator policy is stale.",
                    error_code="VALIDATOR_POLICY_STALE",
                    detail={"entry_id": entry_id, "revision_id": next_rev_id},
                )
            conn.execute(
                "UPDATE entry_work SET workflow_state = ?, selected_revision_id = ?, "
                "approved_by = ?, approved_at = ?, updated_at = ? "
                "WHERE entry_id = ? AND source_version_id = ?;",
                (
                    to_state,
                    next_rev_id,
                    approved_by.strip(),
                    approved_at_value,
                    ts,
                    entry_id,
                    source_version_id,
                ),
            )
        else:
            if to_state == "UNTRANSLATED":
                next_rev_id = None
            conn.execute(
                "UPDATE entry_work SET workflow_state = ?, selected_revision_id = ?, "
                "context_sha256 = ?, reviewed_context_sha256 = NULL, approved_by = NULL, "
                "approved_at = NULL, updated_at = ? WHERE entry_id = ? AND source_version_id = ?;",
                (to_state, next_rev_id, next_ctx, ts, entry_id, source_version_id),
            )

        event_detail: dict[str, Any] = dict(detail) if detail is not None else {}
        event_detail["source_version_id"] = source_version_id
        if next_rev_id is not None:
            event_detail["selected_revision_id"] = next_rev_id

        record_state_event(
            conn,
            entity_type="entry_work",
            entity_id=f"{entry_id}:{source_version_id}",
            from_state=from_state,
            to_state=to_state,
            actor=actor,
            reason=reason,
            detail=event_detail,
            created_at=ts,
        )
        return from_state, to_state


def transition_entry_presence(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    to_presence: str,
    actor: str,
    reason: str,
    detail: dict[str, Any] | None = None,
    now_utc: str | None = None,
) -> tuple[str, str]:
    """Atomically validate and apply a legal `entries.presence` transition with audit event."""
    if to_presence not in PRESENCE_STATES:
        raise IllegalStateTransitionError(
            f"Unknown target presence: {to_presence!r}",
            detail={"entry_id": entry_id, "to_presence": to_presence},
        )

    with _atomic_transition_tx(conn):
        row = conn.execute(
            "SELECT presence FROM entries WHERE entry_id = ?;",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise IllegalStateTransitionError(
                f"Entry not found: {entry_id}",
                detail={"entry_id": entry_id},
            )

        from_presence = str(row[0])
        allowed = ALLOWED_PRESENCE_TRANSITIONS.get(from_presence, frozenset())
        if to_presence not in allowed:
            raise IllegalStateTransitionError(
                f"Illegal presence transition {from_presence} -> {to_presence} for {entry_id}.",
                detail={
                    "entry_id": entry_id,
                    "from_presence": from_presence,
                    "to_presence": to_presence,
                },
            )

        ts = now_utc or utc_now_iso()
        conn.execute(
            "UPDATE entries SET presence = ? WHERE entry_id = ?;",
            (to_presence, entry_id),
        )
        record_state_event(
            conn,
            entity_type="entry",
            entity_id=entry_id,
            from_state=from_presence,
            to_state=to_presence,
            actor=actor,
            reason=reason,
            detail=detail,
            created_at=ts,
        )
        return from_presence, to_presence
