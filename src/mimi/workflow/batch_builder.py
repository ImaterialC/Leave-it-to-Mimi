"""Deterministic, snapshot-pinned Stage 4 batch packing."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import reject_link_components
from mimi.exit_codes import CliUsageError, WorkflowValidationError, XuatCodecError
from mimi.state.db import begin_immediate
from mimi.state.transitions import create_revision, transition_work_state
from mimi.workflow.glossary_matcher import filtered_glossary, routing_for
from mimi.workflow.validator import parse_json_payload, validate_candidate
from mimi.xuat.codec import encode_xuat_segment


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def _write_after_commit(path: Path, content: str) -> tuple[Path, Path]:
    safe_path = reject_link_components(path)
    safe_path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(
        prefix=f".{safe_path.name}.", suffix=".tmp", dir=str(safe_path.parent)
    )
    tmp = Path(raw_tmp)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    return tmp, safe_path


def _replace_staged(staged: list[tuple[Path, Path]]) -> None:
    for tmp, path in staged:
        os.replace(tmp, path)


def _prior_translation(
    conn: Any, entry_id: str, current_sv: int, current_snapshot: int
) -> tuple[str, str] | None:
    rows = conn.execute(
        (
            "\n        SELECT se.source_version_id, sv.key_text, ew.workfl"
            "ow_state, ew.selected_revision_id,\n               COALESCE(("
            "SELECT MAX(ev.event_id) FROM state_events AS ev\n            "
            "             WHERE ev.entity_type='entry_work'\n             "
            "              AND ev.entity_id = ew.entry_id || ':' || ew.so"
            "urce_version_id), 0) AS event_id,\n               r.revision_"
            "id, r.target_text\n        FROM snapshot_entries AS se\n      "
            "  JOIN master_snapshots AS ms ON ms.snapshot_id = se.snapsho"
            "t_id AND ms.status='COMPLETE'\n        JOIN source_versions A"
            "S sv ON sv.source_version_id=se.source_version_id AND sv.ent"
            "ry_id=se.entry_id\n        JOIN entry_work AS ew ON ew.entry_"
            "id=se.entry_id AND ew.source_version_id=se.source_version_id"
            "\n        LEFT JOIN revisions AS r ON r.revision_id=ew.select"
            "ed_revision_id\n          AND r.entry_id=ew.entry_id AND r.so"
            "urce_version_id=ew.source_version_id\n        WHERE se.entry_"
            "id=? AND se.source_version_id != ? AND se.snapshot_id < ?\n  "
            "        AND ew.workflow_state IN ('APPROVED','REVIEWED','DRA"
            "FTED')\n          AND ew.selected_revision_id IS NOT NULL\n   "
            "     ORDER BY se.snapshot_id DESC,\n          CASE ew.workflo"
            "w_state WHEN 'APPROVED' THEN 3 WHEN 'REVIEWED' THEN 2 ELSE 1"
            " END DESC,\n          event_id DESC, r.revision_id DESC\n     "
            "   LIMIT 1;\n        "
        ),
        (entry_id, current_sv, current_snapshot),
    ).fetchone()
    return (str(rows[1]), str(rows[6])) if rows is not None and rows[6] is not None else None


def render_batch_artifacts(
    conn: Any,
    *,
    batch_id: int,
    snapshot_id: int,
    scope_key: str,
    unit_id: int | None,
    category: str,
    items: list[dict[str, Any]],
    config: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], str, str]:
    """Render a stable manifest and prompt from pinned batch rows and current configs."""
    rules = config["routing_rules"]
    glossary = config["glossary"]
    aliases = config["aliases"]
    manifest_items: list[dict[str, Any]] = []
    source_texts: list[str] = []
    normalized_items: list[dict[str, Any]] = []
    for order, item in enumerate(items):
        manifest_items.append(
            {
                "entry_id": str(item["entry_id"]),
                "source_version_id": int(item["source_version_id"]),
                "context_sha256": str(item["context_sha256"]),
                "item_order": order,
            }
        )
        key_text = str(item["key_text"])
        source_texts.append(key_text)
        route = routing_for(
            rules,
            str(item.get("source_table", "")),
            str(item.get("field_path", "")),
            str(item.get("routing_scope", "GLOBAL")),
        )
        normalized_items.append(
            {
                **item,
                "key_text": key_text,
                "min_ui_char_budget": int(route.get("min_ui_char_budget", 120)),
            }
        )
    manifest = {
        "batch_id": batch_id,
        "snapshot_id": snapshot_id,
        "scope_key": scope_key,
        "items": manifest_items,
    }
    voice_card = None
    for card in aliases.get("voice_cards", []):
        if card.get("category") == category and (
            card.get("unit_id") == unit_id
        ):
            voice_card = str(card.get("text", ""))
            break
    prompt_lines = [
        "Translate each entry. Return only a JSON array.",
        "",
        f"Scope: {scope_key}",
    ]
    if voice_card:
        prompt_lines.extend(["", f"Voice card: {voice_card}"])
    prompt_lines.extend(["", "Glossary:"])
    prompt_lines.extend(
        f"- {term.get('source_jp', '')} => {term.get('target_en', '')}"
        for term in filtered_glossary(source_texts, glossary)
    )
    sibling_examples: list[tuple[str, str]] = []
    if unit_id is not None:
        for mapping in aliases.get("sibling_mappings", []):
            if int(mapping.get("unit_id", -1)) != unit_id:
                continue
            base_unit_id = int(mapping.get("base_unit_id", -1))
            example_rows = conn.execute(
                "SELECT sv.key_text,r.target_text FROM entry_unit_links link "
                "JOIN snapshot_entries se ON se.snapshot_id=link.snapshot_id "
                "AND se.entry_id=link.entry_id "
                "JOIN source_versions sv ON sv.entry_id=se.entry_id "
                "AND sv.source_version_id=se.source_version_id "
                "JOIN entry_work ew ON ew.entry_id=se.entry_id "
                "AND ew.source_version_id=se.source_version_id "
                "JOIN revisions r ON r.revision_id=ew.selected_revision_id "
                "AND r.entry_id=ew.entry_id AND r.source_version_id=ew.source_version_id "
                "WHERE link.snapshot_id=? AND link.unit_id=? "
                "AND ew.workflow_state='APPROVED' AND r.validator_verdict='PASS' "
                "ORDER BY se.entry_id LIMIT 3",
                (snapshot_id, base_unit_id),
            ).fetchall()
            sibling_examples.extend((str(row[0]), str(row[1])) for row in example_rows)
    if sibling_examples:
        prompt_lines.extend(["", "Base-unit sibling examples:"])
        prompt_lines.extend(f"- {key} => {target}" for key, target in sibling_examples)
    prompt_lines.extend(["", "Entries:"])
    for item in normalized_items:
        prompt_lines.append(f"[{item['entry_id']}] {item['key_text']}")
        prompt_lines.append(f"UI budget: {item['min_ui_char_budget']}")
        prior = item.get("prior")
        if prior:
            prev_key, prev_en = prior
            prompt_lines.append(f"CHANGED: previous key={prev_key}; previous en={prev_en}")
    return manifest, "\n".join(prompt_lines) + "\n", hashlib.sha256(
        ("\n".join(prompt_lines) + "\n").encode("utf-8")
    ).hexdigest()


def render_repair_prompt(failures: list[dict[str, Any]]) -> str:
    """Format failed-entry diagnostics identically for imports and artifact recovery."""
    lines = ["Repair only these failed entries and return the exact JSON response shape.", ""]
    lines.extend(
        f"[{item['entry_id']}] " + "; ".join(str(error) for error in item.get("errors", []))
        for item in failures
    )
    return "\n".join(lines) + "\n"


def create_batches(
    conn: Any,
    *,
    workspace: Path,
    snapshot_id: int | None,
    config: dict[str, dict[str, Any]],
    unit_id_filter: int | None = None,
    category_filter: str | None = None,
    max_batches: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[Path, Path]]]:
    current = conn.execute(
        "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='COMPLETE';"
    ).fetchone()[0]
    if current is None:
        raise CliUsageError("No COMPLETE snapshot is available.", error_code="NO_COMPLETE_SNAPSHOT")
    current = int(current)
    if snapshot_id is not None and snapshot_id != current:
        raise CliUsageError(
            "Batch create accepts only the current COMPLETE snapshot.",
            error_code="SNAPSHOT_NOT_CURRENT",
        )
    rules = config["routing_rules"]
    active = {
        (str(row[0]), int(row[1]))
        for row in conn.execute(
            (
                "SELECT DISTINCT bi.entry_id, bi.source_version_id\n          "
                "     FROM batches b JOIN batch_items bi ON bi.batch_id=b.bat"
                "ch_id\n               LEFT JOIN entry_work ew ON ew.entry_id="
                "bi.entry_id AND ew.source_version_id=bi.source_version_id\n  "
                "             WHERE b.snapshot_id=? AND (\n                 (b"
                ".status IN ('OPEN','REPAIR_NEEDED') AND bi.status IN ('PENDI"
                "NG','PASSED','FAILED'))\n                 OR (b.status='IMPOR"
                "TED' AND bi.status='PASSED' AND ew.selected_revision_id=bi.r"
                "evision_id)\n               );"
            ),
            (current,),
        ).fetchall()
    }
    rows = conn.execute(
        (
            "SELECT se.entry_id,se.source_version_id,se.context_sha256,se"
            ".routing_scope,\n                  sv.key_text,e.source_table"
            ",e.field_path,e.presence,e.compile_policy,ew.workflow_state\n"
            "           FROM snapshot_entries se\n           JOIN entries "
            "e ON e.entry_id=se.entry_id\n           JOIN source_versions "
            "sv ON sv.source_version_id=se.source_version_id AND sv.entry"
            "_id=se.entry_id\n           JOIN entry_work ew ON ew.entry_id"
            "=se.entry_id AND ew.source_version_id=se.source_version_id\n "
            "          WHERE se.snapshot_id=? AND e.presence='ACTIVE' AND"
            " e.compile_policy!='EXCLUDE'\n             AND ew.workflow_st"
            "ate IN ('UNTRANSLATED','NEEDS_RETRANSLATION','DRAFTED','FLAG"
            "GED')\n           ORDER BY e.entry_id;"
        ),
        (current,),
    ).fetchall()
    units: dict[str, list[int]] = defaultdict(list)
    for _sid, eid, uid in conn.execute(
        (
            "SELECT DISTINCT snapshot_id, entry_id, unit_id FROM entry_un"
            "it_links WHERE snapshot_id=? ORDER BY unit_id;"
        ),
        (current,),
    ).fetchall():
        units[str(eid)].append(int(uid))

    groups: dict[tuple[str, int | None, str], list[dict[str, Any]]] = defaultdict(list)
    warnings: list[dict[str, Any]] = []
    for row in rows:
        eid, sv, ctx, scope, key, table, field, presence, policy, state = row
        eid, sv = str(eid), int(sv)
        if (eid, sv) in active:
            continue
        key = str(key)
        unsafe_key = any(
            (unicodedata_category_control(ch) and ch not in "\n\t") or ch in "\r\u2028\u2029"
            for ch in key
        )
        try:
            encode_xuat_segment(key, field_name="key")
        except (XuatCodecError, ValueError, UnicodeError):
            unsafe_key = True
        if unsafe_key:
            warnings.append(
                {
                    "code": "UNENCODABLE_KEY_SKIPPED",
                    "message": "Entry key cannot be safely encoded for XUAT.",
                    "detail": {"entry_id": eid},
                }
            )
            continue
        route = routing_for(rules, str(table), str(field), str(scope))
        category = str(route.get("category", rules.get("default_category", "GENERAL")))
        if category_filter and category != category_filter:
            continue
        routing_scope = str(scope)
        entry_units = sorted(set(units.get(eid, [])))
        if routing_scope == "SINGLE_UNIT" and len(entry_units) == 1:
            uid: int | None = entry_units[0]
            scope_key = f"UNIT:{uid}:{category}"
        elif routing_scope == "GLOBAL":
            uid, scope_key = None, f"GLOBAL:{category}"
        else:
            uid, scope_key = None, f"SHARED:{category}"
        if unit_id_filter is not None and uid != unit_id_filter:
            continue
        prior = _prior_translation(conn, eid, sv, current)
        groups[(scope_key, uid, category)].append(
            {
                "entry_id": eid,
                "source_version_id": sv,
                "context_sha256": str(ctx),
                "key_text": key,
                "source_table": str(table),
                "field_path": str(field),
                "routing_scope": routing_scope,
                "category": category,
                "min_ui_char_budget": int(route.get("min_ui_char_budget", 120)),
                "prior": prior,
            }
        )

    scope_keys = sorted(
        groups,
        key=lambda item: (
            (0, item[1], item[2])
            if item[1] is not None
            else (1 if item[0].startswith("SHARED:") else 2, 0, item[2])
        ),
    )
    packs: list[tuple[tuple[str, int | None, str], list[dict[str, Any]]]] = []
    for group_key in scope_keys:
        items = sorted(groups[group_key], key=lambda item: item["entry_id"])
        chunks: list[list[dict[str, Any]]] = []
        current_chunk: list[dict[str, Any]] = []
        chars = 0
        for item in items:
            length = len(item["key_text"])
            if length > 12000:
                warnings.append(
                    {
                        "code": "OVERSIZED_ENTRY_MANUAL_REQUIRED",
                        "message": (
                            "Entry exceeds the batch source length limit and needs manual handling."
                        ),
                        "detail": {
                            "entry_id": item["entry_id"],
                            "source_codepoints": length,
                        },
                    }
                )
                continue
            if current_chunk and (len(current_chunk) >= 80 or chars + length > 12000):
                chunks.append(current_chunk)
                current_chunk, chars = [], 0
            current_chunk.append(item)
            chars += length
        if current_chunk:
            chunks.append(current_chunk)
        for chunk in chunks:
            packs.append((group_key, chunk))
    if max_batches is not None:
        if max_batches < 1:
            raise CliUsageError(
                "--max-batches must be at least 1.", error_code="INVALID_MAX_BATCHES"
            )
        packs = packs[:max_batches]

    root = reject_link_components(workspace / "batches")
    staged: list[tuple[Path, Path]] = []
    created: list[dict[str, Any]] = []
    for (scope_key, uid, category), items in packs:
        inserted = conn.execute(
            "INSERT INTO batches(snapshot_id,scope_key,unit_id,category,status,"
            "prompt_sha256,manifest_path,retry_count,created_at,updated_at) "
            "VALUES(?,?,?,?, 'OPEN', ?, ?, 0, strftime('%Y-%m-%dT%H:%M:%SZ','now'), "
            "strftime('%Y-%m-%dT%H:%M:%SZ','now'));",
            (current, scope_key, uid, category, "pending", "pending"),
        )
        batch_id = int(inserted.lastrowid)
        manifest, prompt, digest = render_batch_artifacts(
            conn,
            batch_id=batch_id,
            snapshot_id=current,
            scope_key=scope_key,
            unit_id=uid,
            category=category,
            items=items,
            config=config,
        )
        manifest_path = root / str(batch_id) / "batch_manifest.json"
        prompt_path = root / str(batch_id) / "prompt_translate_gemini.md"
        conn.execute(
            "UPDATE batches SET prompt_sha256=?,manifest_path=? WHERE batch_id=?",
            (digest, str(manifest_path), batch_id),
        )
        for order, item in enumerate(items):
            conn.execute(
                (
                    "INSERT INTO batch_items(batch_id,entry_id,source_version_id,"
                    "context_sha256,item_order,status) VALUES(?,?,?,?,?,'PENDING'"
                    ")"
                ),
                (
                    batch_id,
                    item["entry_id"],
                    item["source_version_id"],
                    item["context_sha256"],
                    order,
                ),
            )
        staged.append(_write_after_commit(manifest_path, _canonical_json(manifest) + "\n"))
        staged.append(_write_after_commit(prompt_path, prompt))
        created.append(
            {
                "batch_id": batch_id,
                "scope_key": scope_key,
                "entry_count": len(items),
                "prompt_sha256": digest,
            }
        )
    # Caller commits the surrounding BEGIN IMMEDIATE before atomic replacement.
    summary = {
        "snapshot_id": current,
        "batches_created": created,
        "oversized_skipped": sum(w["code"] == "OVERSIZED_ENTRY_MANUAL_REQUIRED" for w in warnings),
    }
    return summary, warnings, staged


def finish_batch_artifacts(staged: list[tuple[Path, Path]]) -> None:
    """Replace staged artifacts only after the caller commits the database transaction."""
    try:
        _replace_staged(staged)
    finally:
        for tmp, _path in staged:
            tmp.unlink(missing_ok=True)


def import_batch(
    conn: sqlite3.Connection,
    *,
    batch_id: int,
    payload: str | bytes,
    origin: str,
    retry: bool,
    config: dict[str, dict[str, Any]],
    workspace: Path,
    waiver_gates: set[str] | None = None,
    waiver_reason: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Validate and atomically import a complete batch or its failed subset."""
    origin = origin.lower()
    if origin not in {"ai", "human"}:
        raise CliUsageError("origin must be ai or human", error_code="BATCH_ORIGIN_INVALID")
    waiver_gates = waiver_gates or set()
    if waiver_gates and (
        origin != "human"
        or not waiver_reason
        or not waiver_reason.strip()
        or not waiver_gates <= {"G5", "G6", "G7"}
    ):
        raise CliUsageError(
            "Only human imports may waive G5-G7 with a nonblank reason.",
            error_code="VALIDATION_WAIVER_INVALID",
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    warnings: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    passed: list[dict[str, Any]] = []
    staged: list[tuple[Path, Path]] = []
    begin_immediate(conn, "batch import")
    try:
        batch = conn.execute(
            "SELECT snapshot_id,status,retry_count FROM batches WHERE batch_id=?", (batch_id,)
        ).fetchone()
        latest = conn.execute(
            "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='COMPLETE'"
        ).fetchone()[0]
        if batch is None or batch[1] not in {"OPEN", "REPAIR_NEEDED"}:
            raise CliUsageError("Batch is not importable.", error_code="BATCH_NOT_IMPORTABLE")
        if int(batch[0]) != int(latest or 0):
            conn.execute(
                "UPDATE batches SET status='CANCELLED',updated_at=? WHERE batch_id=?",
                (now, batch_id),
            )
            conn.execute(
                "UPDATE batch_items SET status='SKIPPED' WHERE batch_id=? "
                "AND status IN ('PENDING','FAILED')",
                (batch_id,),
            )
            from mimi.state.transitions import record_state_event

            record_state_event(
                conn,
                entity_type="batch",
                entity_id=str(batch_id),
                from_state=str(batch[1]),
                to_state="CANCELLED",
                actor="system",
                reason="BATCH_SNAPSHOT_SUPERSEDED",
            )
            conn.execute("COMMIT")
            raise CliUsageError(
                "Batch snapshot was superseded and has been cancelled.",
                error_code="BATCH_SNAPSHOT_SUPERSEDED",
            )
        if retry and batch[1] != "REPAIR_NEEDED":
            raise CliUsageError(
                "--retry requires a REPAIR_NEEDED batch.", error_code="RETRY_FLAG_INVALID"
            )
        if origin == "ai" and batch[1] == "REPAIR_NEEDED":
            if int(batch[2]) >= 2:
                raise WorkflowValidationError(
                    "AI repair retry cap reached; resolve remaining items as human.",
                    error_code="RETRY_CAP_EXCEEDED",
                )
            if not retry:
                raise CliUsageError(
                    "AI repair import requires --retry.", error_code="RETRY_FLAG_REQUIRED"
                )
        rows = conn.execute(
            (
                "SELECT bi.entry_id,bi.source_version_id,bi.context_sha256,bi"
                ".status,\n                      se.context_sha256,sv.key_text"
                ",e.source_table,e.field_path,se.routing_scope,\n             "
                "         e.presence,e.compile_policy,ew.workflow_state\n     "
                "          FROM batch_items bi JOIN batches b ON b.batch_id=b"
                "i.batch_id\n               JOIN snapshot_entries se ON se.sna"
                "pshot_id=b.snapshot_id AND se.entry_id=bi.entry_id\n         "
                "        AND se.source_version_id=bi.source_version_id\n      "
                "         JOIN source_versions sv ON sv.entry_id=bi.entry_id "
                "AND sv.source_version_id=bi.source_version_id\n              "
                " JOIN entries e ON e.entry_id=bi.entry_id\n               LEF"
                "T JOIN entry_work ew ON ew.entry_id=bi.entry_id AND ew.sourc"
                "e_version_id=bi.source_version_id\n               WHERE bi.ba"
                "tch_id=? ORDER BY bi.item_order"
            ),
            (batch_id,),
        ).fetchall()
        eligible = [r for r in rows if r[3] in ({"PENDING"} if batch[1] == "OPEN" else {"FAILED"})]
        if batch[1] == "OPEN" and origin == "human":
            eligible = [r for r in rows if r[3] == "PENDING"]
        expected = {str(r[0]) for r in eligible}
        items = parse_json_payload(payload, expected_ids=expected)
        by_id = {str(item["entry_id"]): item for item in items}
        for r in eligible:
            (
                eid,
                sv,
                pin_ctx,
                item_status,
                current_ctx,
                key,
                table,
                field,
                scope,
                presence,
                policy,
                state,
            ) = r
            if pin_ctx != current_ctx:
                raise WorkflowValidationError("Batch pin is stale.", error_code="BATCH_PIN_STALE")
            if presence != "ACTIVE" or policy == "EXCLUDE" or state in {"REVIEWED", "APPROVED"}:
                conn.execute(
                    "UPDATE batch_items SET status='SKIPPED' WHERE batch_id=? AND entry_id=?",
                    (batch_id, eid),
                )
                warnings.append(
                    {
                        "code": "BATCH_ITEM_BECAME_INELIGIBLE",
                        "message": "Entry skipped after out-of-band state change.",
                        "detail": {"entry_id": eid},
                    }
                )
                continue
            item = by_id[str(eid)]
            outcome = validate_candidate(
                entry_id=str(eid),
                source_key_text=str(key),
                translation=item["translation"],
                source_table=str(table),
                field_path=str(field),
                routing_scope=str(scope),
                configs=config,
                waiver_gates=waiver_gates if origin == "human" else set(),
            )
            report = json.dumps(
                outcome.report,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
            revision = create_revision(
                conn,
                entry_id=str(eid),
                source_version_id=int(sv),
                target_text=item["translation"],
                origin="HUMAN" if origin == "human" else "AI_DRAFT",
                validator_verdict="PASS" if outcome.ok else "FAIL",
                validator_report_json=report,
                validator_policy_sha256=outcome.report["validator_policy_sha256"],
                agent_role="HUMAN" if origin == "human" else "GEMINI",
            )
            if outcome.ok:
                conn.execute(
                    (
                        "UPDATE batch_items SET status='PASSED',revision_id=?,validat"
                        "ion_report_json=? WHERE batch_id=? AND entry_id=?"
                    ),
                    (revision, report, batch_id, eid),
                )
                transition_work_state(
                    conn,
                    entry_id=str(eid),
                    source_version_id=int(sv),
                    to_state="DRAFTED",
                    actor=origin,
                    reason="BATCH_IMPORT_PASS",
                    selected_revision_id=revision,
                    context_sha256=str(current_ctx),
                    detail={
                        "waiver_reason": waiver_reason if outcome.report.get("waived") else None
                    },
                )
                if origin == "human" and outcome.report.get("waived"):
                    conn.execute(
                        "INSERT INTO review_events(entry_id,source_version_id,revision_id,"
                        "reviewer_role,decision,note,created_at) "
                        "VALUES(?,?,?,'HUMAN','PASS',?,?)",
                        (eid, sv, revision, waiver_reason, now),
                    )
                passed.append({"entry_id": eid, "revision_id": revision})
            else:
                conn.execute(
                    (
                        "UPDATE batch_items SET status='FAILED',revision_id=?,validat"
                        "ion_report_json=? WHERE batch_id=? AND entry_id=?"
                    ),
                    (revision, report, batch_id, eid),
                )
                if (origin == "ai" and int(batch[2]) == 1) or (
                    origin == "human" and batch[1] == "REPAIR_NEEDED" and int(batch[2]) == 2
                ):
                    transition_work_state(
                        conn,
                        entry_id=str(eid),
                        source_version_id=int(sv),
                        to_state="FLAGGED",
                        actor=origin,
                        reason="BATCH_RETRY_CAP_EXHAUSTED",
                        selected_revision_id=revision,
                        context_sha256=str(current_ctx),
                    )
                failed.append({"entry_id": eid, "revision_id": revision, "errors": outcome.errors})
        retry_count = int(batch[2]) + (1 if origin == "ai" and batch[1] == "REPAIR_NEEDED" else 0)
        pending = int(
            conn.execute(
                "SELECT COUNT(*) FROM batch_items WHERE batch_id=? "
                "AND status IN ('PENDING','FAILED')",
                (batch_id,),
            ).fetchone()[0]
        )
        status = "IMPORTED" if pending == 0 else "REPAIR_NEEDED"
        conn.execute(
            "UPDATE batches SET status=?,retry_count=?,updated_at=? WHERE batch_id=?",
            (status, retry_count, now, batch_id),
        )
        artifacts: dict[str, Any] = {}
        if failed and origin == "ai" and retry_count < 2:
            artifact_dir = reject_link_components(workspace / "batches" / str(batch_id))
            repair_path = artifact_dir / "repair_prompt.md"
            staged.append(_write_after_commit(repair_path, render_repair_prompt(failed)))
            artifacts["repair_prompt"] = str(repair_path)
        elif failed:
            warnings.append(
                {
                    "code": "HUMAN_RESOLUTION_REQUIRED",
                    "message": (
                        "Failed items require manual human resolution; "
                        "no AI repair prompt was created."
                    ),
                    "detail": {"batch_id": batch_id, "origin": origin},
                }
            )
        conn.execute("COMMIT")
        try:
            finish_batch_artifacts(staged)
        except OSError as exc:
            warnings.append(
                {
                    "code": "BATCH_ARTIFACT_REPLACE_FAILED",
                    "message": (
                        "Batch database updates committed; regenerate artifacts "
                        "with batch status."
                    ),
                    "detail": {"error": str(exc)},
                }
            )
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        raise
    summary = {
        "batch_id": batch_id,
        "status": status,
        "retry_count": retry_count,
        "passed": passed,
        "failed": failed,
        "pending_or_failed": pending,
    }
    if failed:
        raise WorkflowValidationError(
            "Some batch items failed deterministic validation.",
            error_code="BATCH_PARTIAL_VALIDATION_FAILED",
            summary=summary,
            warnings=warnings,
            artifacts=artifacts,
        )
    return summary, warnings, artifacts


def unicodedata_category_control(char: str) -> bool:
    import unicodedata

    return unicodedata.category(char) in {"Cc", "Cs", "Cf"}
