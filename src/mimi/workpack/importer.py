"""Response importer for JSON and Markdown Web AI / Agent translation outputs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.config import ValidationConfig
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.glossary_sync import GlossaryBundle

from .validator import validate_translation

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


@dataclass(slots=True)
class ImportResult:
    files_processed: int
    entries_imported: int
    entries_passed: int
    entries_flagged: int
    entries_skipped_unknown: int
    parse_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_processed": self.files_processed,
            "entries_imported": self.entries_imported,
            "entries_passed": self.entries_passed,
            "entries_flagged": self.entries_flagged,
            "entries_skipped_unknown": self.entries_skipped_unknown,
            "parse_errors": self.parse_errors,
        }


def extract_json_payload(raw_text: str) -> dict[str, Any] | list[Any]:
    """Parse raw JSON or extract the JSON payload from a Web AI Markdown response."""
    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("Empty response file")
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    blocks = _FENCED_JSON_RE.findall(stripped)
    for block in reversed(blocks):
        try:
            return json.loads(block.strip())
        except json.JSONDecodeError:
            continue

    # Last-resort outer object/array slice
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = stripped.find(open_ch)
        end = stripped.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(stripped[start : end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("Could not locate a valid JSON object/array in response")


def _normalize_response_items(
    payload: dict[str, Any] | list[Any],
    default_workpack_id: str,
) -> tuple[str, list[tuple[str, str]]]:
    wp_id = default_workpack_id
    items: list[Any]
    if isinstance(payload, dict):
        wp_id = str(payload.get("workpack_id") or default_workpack_id)
        if isinstance(payload.get("translations"), list):
            items = payload["translations"]
        elif isinstance(payload.get("entries"), list):
            items = payload["entries"]
        else:
            # Support {entry_id: en_text} mapping shorthand
            return wp_id, [(str(k), str(v)) for k, v in payload.items() if k != "workpack_id"]
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError("Unsupported JSON payload root type")

    pairs: list[tuple[str, str]] = []
    for obj in items:
        if not isinstance(obj, dict):
            continue
        eid = str(obj.get("entry_id") or "").strip()
        en = str(obj.get("en") if obj.get("en") is not None else obj.get("translation", ""))
        if eid:
            pairs.append((eid, en))
    return wp_id, pairs


def import_responses(
    *,
    store: WorkspaceStore,
    responses_dir: Path,
    glossary: GlossaryBundle,
    val_config: ValidationConfig,
    origin: str = "web_ai",
    promote_clean: bool = False,
) -> ImportResult:
    """Import all .json and .md response files from responses_dir and run 7-Gate validation."""
    if not responses_dir.is_dir():
        return ImportResult(0, 0, 0, 0, 0, [f"Responses directory not found: {responses_dir}"])

    files = sorted(
        p for p in responses_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".json", ".md")
    )
    if not files:
        return ImportResult(0, 0, 0, 0, 0, [])

    now = utc_now_iso()
    files_processed = 0
    entries_imported = 0
    entries_passed = 0
    entries_flagged = 0
    entries_skipped_unknown = 0
    parse_errors: list[str] = []

    with store.transaction() as conn:
        for resp_file in files:
            try:
                payload = extract_json_payload(resp_file.read_text(encoding="utf-8-sig"))
                wp_id, pairs = _normalize_response_items(payload, resp_file.stem)
            except Exception as exc:
                parse_errors.append(f"{resp_file.name}: {exc}")
                continue

            files_processed += 1
            wp_items_meta: dict[str, tuple[str, list[dict[str, str]]]] = {}
            for r in conn.execute(
                "SELECT entry_id, source_sha256, linked_entries_json FROM workpack_items WHERE workpack_id = ?",
                (wp_id,),
            ).fetchall():
                linked: list[dict[str, str]] = []
                raw_linked = str(r["linked_entries_json"] or "[]")
                try:
                    parsed_linked = json.loads(raw_linked)
                    if isinstance(parsed_linked, list):
                        linked = [x for x in parsed_linked if isinstance(x, dict) and x.get("entry_id")]
                except json.JSONDecodeError:
                    linked = []
                wp_items_meta[str(r["entry_id"])] = (str(r["source_sha256"]), linked)

            all_clean = True
            for eid, en_text in pairs:
                row = conn.execute("SELECT * FROM entries WHERE entry_id = ?", (eid,)).fetchone()
                if row is None:
                    entries_skipped_unknown += 1
                    continue
                entry_dict = dict(row)
                item_meta = wp_items_meta.get(eid)
                expected_sha = item_meta[0] if item_meta else None
                linked_targets = item_meta[1] if item_meta else []
                if not linked_targets:
                    linked_targets = [{"entry_id": eid, "source_sha256": expected_sha or str(entry_dict["source_sha256"])}]

                # Propagate validated translation across all deduplicated linked entry_ids with per-entry drift checks
                seen_targets: set[str] = set()
                for tgt in linked_targets:
                    t_eid = str(tgt.get("entry_id") or "")
                    if not t_eid or t_eid in seen_targets:
                        continue
                    seen_targets.add(t_eid)
                    t_row = entry_dict if t_eid == eid else conn.execute(
                        "SELECT * FROM entries WHERE entry_id = ?", (t_eid,)
                    ).fetchone()
                    if t_row is None:
                        continue
                    t_dict = dict(t_row)
                    t_expected_sha = str(tgt.get("source_sha256") or "") or None
                    vres = validate_translation(
                        entry=t_dict,
                        en_text=en_text,
                        glossary=glossary,
                        val_config=val_config,
                        store=store,
                        expected_source_sha=t_expected_sha,
                    )
                    if vres.ok:
                        status = "REVIEWED" if promote_clean else "DRAFT"
                        entries_passed += 1
                    else:
                        status = "FLAGGED"
                        entries_flagged += 1
                        all_clean = False

                    store.upsert_translation(
                        entry_id=t_eid,
                        source_sha256=str(t_dict["source_sha256"]),
                        en_text=en_text.strip(),
                        status=status,
                        origin=origin,
                        origin_ref=resp_file.name,
                        validation=vres.to_dict(),
                        now_iso=now,
                    )
                    entries_imported += 1

            wp_status = "VALIDATED" if all_clean and pairs else "IMPORTED"
            conn.execute(
                "UPDATE workpacks SET status = ?, imported_at = ? WHERE workpack_id = ?",
                (wp_status, now, wp_id),
            )

    return ImportResult(
        files_processed=files_processed,
        entries_imported=entries_imported,
        entries_passed=entries_passed,
        entries_flagged=entries_flagged,
        entries_skipped_unknown=entries_skipped_unknown,
        parse_errors=parse_errors,
    )
