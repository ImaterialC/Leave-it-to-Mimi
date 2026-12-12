"""Tiered review ingestion, human approval, and archive lifecycle services."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import UTC, datetime
from typing import Any

from mimi.exit_codes import CliUsageError, WorkflowValidationError
from mimi.state.db import begin_immediate
from mimi.state.transitions import (
    create_revision,
    record_state_event,
    transition_entry_presence,
    transition_work_state,
)
from mimi.workflow.glossary_matcher import validator_policy_sha256
from mimi.workflow.validator import (
    _FENCE,
    _reject_constant,
    _reject_pairs,
    _walk_json_strings,
    validate_candidate,
)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_review(payload: str | bytes) -> list[dict[str, Any]]:
    try:
        raw = payload if isinstance(payload, bytes) else payload.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise WorkflowValidationError(
            "Review input contains a lone surrogate.", error_code="GATE_1_FAILED"
        ) from exc
    if len(raw) > 8 * 1024 * 1024:
        raise WorkflowValidationError(
            "Review payload exceeds 8 MiB.", error_code="PAYLOAD_TOO_LARGE"
        )
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkflowValidationError(
            "Review input is not valid UTF-8.", error_code="GATE_1_FAILED"
        ) from exc
    raw_errors = [
        char for char in text if 0x80 <= ord(char) <= 0x9F or unicodedata.category(char) == "Cf"
    ]
    if raw_errors:
        raise WorkflowValidationError(
            "Review input contains forbidden controls or format characters.",
            error_code="GATE_1_FAILED",
        )
    if text.lstrip().startswith("```"):
        fenced = _FENCE.fullmatch(text)
        if fenced is None:
            raise WorkflowValidationError(
                "Review payload fence is invalid.", error_code="GATE_1_FAILED"
            )
        text = fenced.group(1)
    try:
        data = json.loads(text, object_pairs_hook=_reject_pairs, parse_constant=_reject_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        raise WorkflowValidationError(
            "Review input is not strict JSON.", error_code="GATE_1_FAILED"
        ) from exc
    string_errors: list[str] = []
    _walk_json_strings(data, errors=string_errors)
    if string_errors:
        raise WorkflowValidationError(
            "Review input contains unsafe strings.", error_code="GATE_1_FAILED"
        )
    if not isinstance(data, list):
        raise WorkflowValidationError("Review root must be an array.", error_code="GATE_1_FAILED")
    seen: set[str] = set()
    for row in data:
        if not isinstance(row, dict) or set(row) - {"entry_id", "decision", "translation", "note"}:
            raise WorkflowValidationError(
                "Invalid review object properties.", error_code="GATE_1_FAILED"
            )
        if set(row) & {"translation"} and row.get("decision") != "FIX":
            raise CliUsageError(
                "translation is permitted only for FIX decisions.",
                error_code="REVIEW_TRANSLATION_FORBIDDEN",
            )
        if row.get("decision") == "FIX" and (
            not isinstance(row.get("translation"), str) or not row["translation"].strip()
        ):
            raise CliUsageError(
                "FIX requires a nonblank translation.", error_code="REVIEW_FIX_TRANSLATION_REQUIRED"
            )
        if "note" in row and not isinstance(row["note"], str):
            raise WorkflowValidationError("Review note must be text.", error_code="GATE_1_FAILED")
        eid = row.get("entry_id")
        if not isinstance(eid, str) or not eid.strip() or eid in seen:
            raise WorkflowValidationError(
                "Review entry IDs must be unique nonblank strings.", error_code="GATE_1_FAILED"
            )
        if row.get("decision") not in {"PASS", "FIX", "ESCALATE", "FLAG"}:
            raise CliUsageError(
                "Unsupported review decision.", error_code="REVIEW_DECISION_INVALID"
            )
        seen.add(eid)
    return data


def _current_entry(conn: sqlite3.Connection, entry_id: str) -> sqlite3.Row | tuple[Any, ...] | None:
    return conn.execute(
        (
            "SELECT se.snapshot_id,se.source_version_id,se.context_sha256"
            ",se.routing_scope,\n                  sv.key_text,e.source_ta"
            "ble,e.field_path,e.presence,e.compile_policy,\n              "
            "    ew.workflow_state,ew.selected_revision_id,ew.reviewed_co"
            "ntext_sha256\n           FROM master_snapshots ms JOIN snapsh"
            "ot_entries se ON se.snapshot_id=ms.snapshot_id\n           JO"
            "IN entries e ON e.entry_id=se.entry_id\n           JOIN sourc"
            "e_versions sv ON sv.source_version_id=se.source_version_id A"
            "ND sv.entry_id=se.entry_id\n           JOIN entry_work ew ON "
            "ew.entry_id=se.entry_id AND ew.source_version_id=se.source_v"
            "ersion_id\n           WHERE ms.status='COMPLETE' AND ms.snaps"
            "hot_id=(SELECT MAX(snapshot_id) FROM master_snapshots WHERE "
            "status='COMPLETE')\n             AND se.entry_id=? LIMIT 1;"
        ),
        (entry_id,),
    ).fetchone()


def review_import(
    conn: sqlite3.Connection,
    *,
    payload: str | bytes,
    role: str,
    configs: dict[str, dict[str, Any]],
    batch_id: int | None = None,
    waiver_gates: set[str] | None = None,
    waiver_reason: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    items = _parse_review(payload)
    role_key = role.upper()
    if role_key not in {"CHATGPT", "QWEN", "HUMAN"}:
        raise CliUsageError("Unknown review role.", error_code="REVIEW_ROLE_INVALID")
    if waiver_gates and (
        role_key != "HUMAN"
        or not waiver_reason
        or not waiver_reason.strip()
        or not waiver_gates <= {"G5", "G6", "G7"}
    ):
        raise CliUsageError(
            "Only human reviewers may waive G5-G7 with a nonblank reason.",
            error_code="VALIDATION_WAIVER_INVALID",
        )
    current_hash = validator_policy_sha256(configs)
    role_db = {"CHATGPT": "CHATGPT_QA", "QWEN": "QWEN_ESCALATION", "HUMAN": "HUMAN"}[role_key]
    origin = "HUMAN" if role_key == "HUMAN" else "AI_DRAFT"
    any_failed = False
    warnings: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    begin_immediate(conn, "review import")
    try:
        batch = None
        if batch_id is not None:
            batch = conn.execute(
                "SELECT snapshot_id,status FROM batches WHERE batch_id=?", (batch_id,)
            ).fetchone()
            latest = conn.execute(
                "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='COMPLETE'"
            ).fetchone()[0]
            if (
                batch is None
                or batch[1] not in ("IMPORTED", "REPAIR_NEEDED")
                or int(batch[0]) != int(latest or 0)
            ):
                raise CliUsageError("Batch is not reviewable.", error_code="BATCH_NOT_REVIEWABLE")
        for item in items:
            eid = item["entry_id"]
            row = _current_entry(conn, eid)
            if row is None or row[7] != "ACTIVE" or row[8] == "EXCLUDE":
                raise CliUsageError(
                    "Entry is not active in the current snapshot.",
                    error_code="REVIEW_ENTRY_NOT_CURRENT",
                )
            if row[9] in ("UNTRANSLATED", "NEEDS_RETRANSLATION", "APPROVED") or row[10] is None:
                raise CliUsageError(
                    "Entry is not in a reviewable state.", error_code="REVIEW_STATE_INVALID"
                )
            if batch_id is not None:
                pin = conn.execute(
                    "SELECT source_version_id,context_sha256,status FROM batch_items "
                    "WHERE batch_id=? AND entry_id=?",
                    (batch_id, eid),
                ).fetchone()
                if (
                    pin is None
                    or pin[2] not in {"PASSED", "FAILED"}
                    or int(pin[0]) != int(row[1])
                    or pin[1] != row[2]
                ):
                    raise CliUsageError(
                        "Review item does not match current batch pin.",
                        error_code="BATCH_PIN_STALE",
                    )
            selected = conn.execute(
                (
                    "SELECT target_text,origin,validator_verdict,validator_policy"
                    "_sha256 FROM revisions WHERE revision_id=? AND entry_id=? AN"
                    "D source_version_id=?"
                ),
                (row[10], eid, row[1]),
            ).fetchone()
            if selected is None:
                raise CliUsageError(
                    "Selected revision is missing.", error_code="REVIEW_REVISION_MISSING"
                )
            decision = item["decision"]
            candidate_text = item.get("translation", selected[0])
            outcome = (
                validate_candidate(
                    entry_id=eid,
                    source_key_text=str(row[4]),
                    translation=str(candidate_text),
                    source_table=str(row[5]),
                    field_path=str(row[6]),
                    routing_scope=str(row[3]),
                    configs=configs,
                    waiver_gates=waiver_gates if role_key == "HUMAN" else set(),
                )
                if decision in ("PASS", "FIX")
                else None
            )
            if decision in ("ESCALATE", "FLAG"):
                transition_work_state(
                    conn,
                    entry_id=eid,
                    source_version_id=int(row[1]),
                    to_state="FLAGGED",
                    actor=role_key.lower(),
                    reason=f"REVIEW_{decision}",
                    selected_revision_id=int(row[10]),
                    context_sha256=str(row[2]),
                    detail={"note": item.get("note", "")},
                )
                revision_id = int(row[10])
                conn.execute(
                    (
                        "INSERT INTO review_events(entry_id,source_version_id,revisio"
                        "n_id,reviewer_role,decision,note,created_at) VALUES(?,?,?,?,"
                        "?,?,?)"
                    ),
                    (eid, row[1], revision_id, role_db, decision, item.get("note"), _now()),
                )
                if batch_id is not None:
                    conn.execute(
                        "UPDATE batch_items SET status='FAILED' WHERE batch_id=? AND entry_id=?",
                        (batch_id, eid),
                    )
                    conn.execute(
                        "UPDATE batches SET status='REPAIR_NEEDED',updated_at=? "
                        "WHERE batch_id=? AND status='IMPORTED'",
                        (_now(), batch_id),
                    )
                results.append({"entry_id": eid, "decision": decision})
                continue

            if outcome is None:
                continue
            passed = outcome.ok
            any_failed = any_failed or not passed
            new_revision = (
                decision == "FIX"
                or not passed
                or selected[2] != "PASS"
                or selected[3] != current_hash
                or bool(outcome.report.get("waived"))
            )
            revision_id = int(row[10])
            if new_revision:
                revision_id = create_revision(
                    conn,
                    entry_id=eid,
                    source_version_id=int(row[1]),
                    target_text=str(candidate_text),
                    origin=origin if decision == "FIX" else str(selected[1]),
                    validator_verdict="PASS" if passed else "FAIL",
                    validator_report_json=json.dumps(
                        outcome.report, sort_keys=True, separators=(",", ":"), ensure_ascii=True
                    ),
                    validator_policy_sha256=current_hash,
                    agent_role=role_db,
                    notes=waiver_reason if outcome.report.get("waived") else item.get("note"),
                )
            elif selected[2] != "PASS":
                # Defensive branch: invalid legacy verdicts are never reused.
                passed = False
                any_failed = True
            target_state = "REVIEWED" if passed else "FLAGGED"
            transition_work_state(
                conn,
                entry_id=eid,
                source_version_id=int(row[1]),
                to_state=target_state,
                actor=role_key.lower(),
                reason=f"REVIEW_{decision}",
                selected_revision_id=revision_id,
                context_sha256=str(row[2]),
                detail={
                    "review_id": None,
                    "gate_errors": outcome.errors,
                    "waiver_reason": waiver_reason if outcome.report.get("waived") else None,
                    "waived_gates": outcome.report.get("waived", []),
                },
            )
            event_decision = decision if passed or decision == "FIX" else "FLAG"
            conn.execute(
                (
                    "INSERT INTO review_events(entry_id,source_version_id,revisio"
                    "n_id,reviewer_role,decision,note,created_at) VALUES(?,?,?,?,"
                    "?,?,?)"
                ),
                (
                    eid,
                    row[1],
                    revision_id,
                    role_db,
                    event_decision,
                    waiver_reason if outcome.report.get("waived") else item.get("note"),
                    _now(),
                ),
            )
            if batch_id is not None:
                status = "PASSED" if passed else "FAILED"
                conn.execute(
                    (
                        "UPDATE batch_items SET status=?,revision_id=?,validation_rep"
                        "ort_json=? WHERE batch_id=? AND entry_id=?"
                    ),
                    (
                        status,
                        revision_id,
                        json.dumps(
                            outcome.report, sort_keys=True, separators=(",", ":"), ensure_ascii=True
                        ),
                        batch_id,
                        eid,
                    ),
                )
                if not passed:
                    conn.execute(
                        "UPDATE batches SET status='REPAIR_NEEDED',updated_at=? WHERE batch_id=?",
                        (_now(), batch_id),
                    )
            results.append(
                {"entry_id": eid, "decision": decision, "ok": passed, "revision_id": revision_id}
            )
            warnings.extend(
                {"code": code, "message": code, "detail": {"entry_id": eid}}
                for code in outcome.warnings
            )
        if batch_id is not None:
            pending = conn.execute(
                "SELECT COUNT(*) FROM batch_items WHERE batch_id=? "
                "AND status IN ('PENDING','FAILED')",
                (batch_id,),
            ).fetchone()[0]
            if pending == 0:
                conn.execute(
                    "UPDATE batches SET status='IMPORTED',updated_at=? "
                    "WHERE batch_id=? AND status='REPAIR_NEEDED'",
                    (_now(), batch_id),
                )
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    summary = {
        "reviewed_count": len(results),
        "results": results,
        "failed_count": sum(not r.get("ok", True) for r in results),
    }
    if any_failed:
        raise WorkflowValidationError(
            "One or more review items failed deterministic validation.",
            error_code="REVIEW_VALIDATION_FAILED",
            summary=summary,
            warnings=warnings,
        )
    return summary, warnings


def approve_entry(
    conn: sqlite3.Connection,
    entry_id: str,
    source_version_id: int,
    *,
    approved_by: str,
    policy_hash: str,
) -> None:
    row = conn.execute(
        "SELECT se.context_sha256,ew.workflow_state,ew.selected_revision_id,"
        "e.presence,e.compile_policy "
        "FROM snapshot_entries se JOIN master_snapshots ms "
        "ON ms.snapshot_id=se.snapshot_id "
        "JOIN entry_work ew ON ew.entry_id=se.entry_id "
        "AND ew.source_version_id=se.source_version_id "
        "JOIN entries e ON e.entry_id=se.entry_id WHERE ms.status='COMPLETE' "
        "AND ms.snapshot_id=(SELECT MAX(snapshot_id) FROM master_snapshots "
        "WHERE status='COMPLETE') AND se.entry_id=? AND se.source_version_id=?",
        (entry_id, source_version_id),
    ).fetchone()
    if row is None or row[3] != "ACTIVE" or row[4] == "EXCLUDE":
        raise CliUsageError(
            "Entry is not approvable in current snapshot.", error_code="APPROVAL_ENTRY_NOT_CURRENT"
        )
    transition_work_state(
        conn,
        entry_id=entry_id,
        source_version_id=source_version_id,
        to_state="APPROVED",
        actor=approved_by,
        reason="HUMAN_APPROVAL",
        expected_context_sha256=str(row[0]),
        expected_policy_sha256=policy_hash,
        approved_by=approved_by,
        approved_at=_now(),
    )
    conn.execute(
        "INSERT INTO review_events(entry_id,source_version_id,revision_id,"
        "reviewer_role,decision,note,created_at) "
        "VALUES(?,?,?,'HUMAN','APPROVE',NULL,?)",
        (entry_id, source_version_id, row[2], _now()),
    )


def approve_batch(
    conn: sqlite3.Connection, batch_id: int, *, approved_by: str, policy_hash: str
) -> dict[str, Any]:
    batch = conn.execute(
        "SELECT snapshot_id,status FROM batches WHERE batch_id=?", (batch_id,)
    ).fetchone()
    latest = conn.execute(
        "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='COMPLETE'"
    ).fetchone()[0]
    if batch is None or batch[1] != "IMPORTED" or int(batch[0]) != int(latest or 0):
        raise CliUsageError("Batch is not approvable.", error_code="BATCH_NOT_APPROVABLE")
    items = conn.execute(
        "SELECT entry_id,source_version_id,context_sha256,status,revision_id "
        "FROM batch_items WHERE batch_id=? ORDER BY item_order",
        (batch_id,),
    ).fetchall()
    if any(item[3] in {"PENDING", "FAILED"} for item in items):
        raise CliUsageError("Batch has unresolved items.", error_code="BATCH_ITEMS_UNRESOLVED")
    approved: list[str] = []
    skipped = 0
    warnings: list[dict[str, Any]] = []
    for item in items:
        eid, sv, pin_ctx, status, revision_id = item
        if status == "SKIPPED":
            skipped += 1
            continue
        current = _current_entry(conn, str(eid))
        if current is None or current[7] != "ACTIVE" or current[8] == "EXCLUDE":
            conn.execute(
                "UPDATE batch_items SET status='SKIPPED' WHERE batch_id=? AND entry_id=?",
                (batch_id, eid),
            )
            skipped += 1
            warnings.append(
                {
                    "code": "BATCH_APPROVAL_ITEM_SKIPPED",
                    "message": "Batch item became ineligible and was skipped.",
                    "detail": {"entry_id": eid},
                }
            )
            continue
        if int(current[1]) != int(sv) or current[2] != pin_ctx:
            raise WorkflowValidationError(
                "Batch item is stale or its selected revision changed.",
                error_code="BATCH_APPROVAL_STALE",
                detail={"entry_id": eid},
            )
        if current[9] != "REVIEWED":
            from mimi.exit_codes import IllegalStateTransitionError

            raise IllegalStateTransitionError(
                "Batch item is not in REVIEWED state.", detail={"entry_id": eid}
            )
        if current[10] != revision_id:
            raise WorkflowValidationError(
                "Batch item selected revision does not match its pin.",
                error_code="BATCH_APPROVAL_STALE",
                detail={"entry_id": eid},
            )
        approve_entry(conn, str(eid), int(sv), approved_by=approved_by, policy_hash=policy_hash)
        approved.append(str(eid))
    if approved:
        conn.execute(
            "UPDATE batches SET status='COMPLETED',updated_at=? WHERE batch_id=?",
            (_now(), batch_id),
        )
    return {
        "batch_id": batch_id,
        "approved_count": len(approved),
        "skipped_count": skipped,
        "warnings": warnings,
    }


def approve_seed_run(
    conn: sqlite3.Connection,
    seed_run_id: int,
    *,
    approved_by: str,
    policy_hash: str,
    spot_check_note: str,
) -> dict[str, Any]:
    if not spot_check_note.strip():
        raise CliUsageError(
            "A nonblank spot-check note is required.", error_code="SPOT_CHECK_NOTE_REQUIRED"
        )
    exists = conn.execute("SELECT 1 FROM seed_runs WHERE seed_run_id=?", (seed_run_id,)).fetchone()
    if exists is None:
        raise CliUsageError("Seed run does not exist.", error_code="SEED_RUN_NOT_FOUND")
    total_revisions = int(
        conn.execute(
            "SELECT COUNT(*) FROM revisions WHERE seed_run_id=?", (seed_run_id,)
        ).fetchone()[0]
    )
    state_counts = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            """SELECT ew.workflow_state,COUNT(*) FROM entry_work ew
               JOIN revisions r ON r.revision_id=ew.selected_revision_id
               WHERE r.seed_run_id=? GROUP BY ew.workflow_state""",
            (seed_run_id,),
        ).fetchall()
    }
    flagged_count = state_counts.get("FLAGGED", 0)
    already_approved_count = state_counts.get("APPROVED", 0)
    rows = conn.execute(
        (
            "SELECT ew.entry_id,ew.source_version_id FROM entry_work ew\n "
            "          JOIN revisions r ON r.revision_id=ew.selected_revi"
            "sion_id\n           JOIN entries e ON e.entry_id=ew.entry_id\n"
            "           JOIN snapshot_entries se ON se.entry_id=ew.entry_"
            "id AND se.source_version_id=ew.source_version_id\n           "
            "JOIN master_snapshots ms ON ms.snapshot_id=se.snapshot_id AN"
            "D ms.status='COMPLETE'\n           WHERE r.seed_run_id=? AND "
            "r.origin='PRICONNERE_SEED' AND r.validator_verdict='PASS'\n  "
            "           AND r.validator_policy_sha256=?\n             AND "
            "ew.workflow_state='REVIEWED' AND ew.reviewed_context_sha256="
            "se.context_sha256\n             AND e.presence='ACTIVE' AND e"
            ".compile_policy!='EXCLUDE'\n             AND ms.snapshot_id=("
            "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='"
            "COMPLETE')\n           ORDER BY ew.entry_id"
        ),
        (seed_run_id, policy_hash),
    ).fetchall()
    approved = 0
    skipped = max(0, total_revisions - len(rows) - flagged_count - already_approved_count)
    for eid, sv in rows:
        try:
            approve_entry(conn, str(eid), int(sv), approved_by=approved_by, policy_hash=policy_hash)
            approved += 1
        except WorkflowValidationError:
            skipped += 1
        except CliUsageError:
            skipped += 1
    record_state_event(
        conn,
        entity_type="seed_run",
        entity_id=str(seed_run_id),
        from_state="REVIEWED",
        to_state="APPROVED",
        actor=approved_by,
        reason="MANDATORY_SPOT_CHECK",
        detail={"note": spot_check_note, "approved_count": approved, "skipped_count": skipped},
    )
    return {
        "seed_run_id": seed_run_id,
        "approved_count": approved,
        "flagged_count": flagged_count,
        "already_approved_count": already_approved_count,
        "skipped_count": skipped,
    }


def archive_entry(
    conn: sqlite3.Connection, entry_id: str, *, reason: str, unarchive: bool = False
) -> dict[str, Any]:
    if not reason.strip():
        raise CliUsageError("A nonblank reason is required.", error_code="ENTRY_REASON_REQUIRED")
    begin_immediate(conn, "entry archive")
    try:
        if not unarchive:
            transition_entry_presence(
                conn, entry_id=entry_id, to_presence="ARCHIVED", actor="maintainer", reason=reason
            )
            conn.execute("COMMIT;")
            return {"entry_id": entry_id, "presence": "ARCHIVED"}
        current = conn.execute(
            "SELECT se.source_version_id,se.context_sha256,ms.snapshot_id,e.presence "
            "FROM master_snapshots ms "
            "JOIN snapshot_entries se ON se.snapshot_id=ms.snapshot_id "
            "JOIN entries e ON e.entry_id=se.entry_id "
            "WHERE ms.status='COMPLETE' "
            "AND ms.snapshot_id=(SELECT MAX(snapshot_id) FROM master_snapshots "
            "WHERE status='COMPLETE') AND se.entry_id=?",
            (entry_id,),
        ).fetchone()
        if current is None:
            raise CliUsageError(
                "Entry is absent from the current complete snapshot.",
                error_code="ENTRY_ABSENT_IN_CURRENT_SNAPSHOT",
            )
        if current[3] != "ARCHIVED":
            raise CliUsageError(
                "Only ARCHIVED entries may be unarchived.",
                error_code="ENTRY_NOT_ARCHIVED",
            )
        sv, ctx = int(current[0]), str(current[1])
        transition_entry_presence(
            conn, entry_id=entry_id, to_presence="ACTIVE", actor="maintainer", reason=reason
        )
        work = conn.execute(
            (
                "SELECT workflow_state,context_sha256,reviewed_context_sha256"
                " FROM entry_work WHERE entry_id=? AND source_version_id=?"
            ),
            (entry_id, sv),
        ).fetchone()
        if work is None:
            conn.execute(
                (
                    "INSERT INTO entry_work(entry_id,source_version_id,workflow_s"
                    "tate,selected_revision_id,context_sha256,updated_at) VALUES("
                    "?,?,'UNTRANSLATED',NULL,?,?)"
                ),
                (entry_id, sv, ctx, _now()),
            )
        elif work[0] in ("REVIEWED", "APPROVED") and (
            work[1] != ctx or work[2] is None or work[2] != ctx
        ):
            transition_work_state(
                conn,
                entry_id=entry_id,
                source_version_id=sv,
                to_state="DRAFTED",
                actor="maintainer",
                reason="UNARCHIVE_CONTEXT_DRIFT",
                context_sha256=ctx,
                keep_selected_revision=True,
            )
            resulting_state = "DRAFTED"
        elif work[0] in ("REVIEWED", "APPROVED"):
            conn.execute(
                "UPDATE entry_work SET context_sha256=?,updated_at=? "
                "WHERE entry_id=? AND source_version_id=?",
                (ctx, _now(), entry_id, sv),
            )
            resulting_state = str(work[0])
        else:
            conn.execute(
                (
                    "UPDATE entry_work SET context_sha256=?,reviewed_context_sha2"
                    "56=NULL,approved_by=NULL,approved_at=NULL,updated_at=? WHERE"
                    " entry_id=? AND source_version_id=?"
                ),
                (ctx, _now(), entry_id, sv),
            )
            resulting_state = str(work[0])
            if work[1] != ctx:
                record_state_event(
                    conn,
                    entity_type="entry_work",
                    entity_id=f"{entry_id}:{sv}",
                    from_state=str(work[0]),
                    to_state=str(work[0]),
                    actor="maintainer",
                    reason="UNARCHIVE_CONTEXT_RECONCILED",
                    detail={"context_sha256": ctx},
                )
        conn.execute("COMMIT;")
        return {
            "entry_id": entry_id,
            "presence": "ACTIVE",
            "workflow_state": resulting_state if work else "UNTRANSLATED",
        }
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
