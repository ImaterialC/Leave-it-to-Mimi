"""Context-aware workpack splitter generating dual JSON + Web AI Markdown prompt packs."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.config import SplitConfig
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.glossary_sync import GlossaryBundle
from mimi.extract.text_utils import sanitize_filename


@dataclass(slots=True)
class SplitResult:
    workpacks_created: int
    entries_packed: int
    manifest_path: str
    workpack_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workpacks_created": self.workpacks_created,
            "entries_packed": self.entries_packed,
            "manifest_path": self.manifest_path,
            "workpack_ids": self.workpack_ids,
        }


def _render_prompt_md(
    *,
    workpack: dict[str, Any],
    glossary: GlossaryBundle,
) -> str:
    wp_id = workpack["workpack_id"]
    cat = workpack["category"]
    speaker = workpack.get("speaker_profile")
    entries = workpack["entries"]

    matched_terms_raw = workpack.get("relevant_glossary")
    if matched_terms_raw is None:
        jp_texts = [e["jp"] for e in entries]
        matched_terms_raw = [
            {
                "kind": t.kind,
                "jp": t.jp,
                "preferred_en": t.preferred_en,
                "avoid": t.avoid,
                "enforce": t.enforce,
                "notes": t.notes,
            }
            for t in glossary.match_relevant_terms(jp_texts)
        ]

    lines: list[str] = [
        f"# Translation Workpack: `{wp_id}`",
        "",
        f"- **Category:** `{cat}` | **Entries:** {len(entries)}",
        f"- **Scope:** `{workpack['owner_scope']}`",
        "",
        "## Instructions",
        "1. Translate every entry from Japanese (`jp`) into natural Fan-TL English (`en`) for *Princess Connect! Re:Dive*.",
        "2. **Preserve Japanese honorifics** (`-san`, `-kun`, `-chan`, `-sama`, `-senpai`, `Onii-chan`, `Onee-chan`, `Aruji-sama`, `Kishi-kun`).",
        "3. **Preserve all placeholders & rich-text tags verbatim** (`{0}`, `{1}`, `%s`, `%d`, `{playername}`, `<color=...>...</color>`, `[FF0000]...[-]`).",
        "4. Use `\\n` for explicit line breaks inside dialogue (recommended <= 65 chars/line, <= 3 lines). Never insert `TL Note:` comments.",
        "5. Output **ONLY** a single JSON code block matching the schema at the bottom — keep every `entry_id` exact and do not omit any entry.",
        "",
    ]

    if speaker:
        lines.extend(
            [
                "## Character Voice Profile",
                f"- **Character:** {speaker['name']} ({speaker['jp_name']})",
                f"- **Calls Yuuki:** {speaker.get('calls_yuuki') or 'Standard'}",
                f"- **Tone:** {speaker.get('tone', '')}",
                f"- **Guidance:** {speaker.get('tl_guidance', '')}",
                "",
            ]
        )
    elif workpack["owner_scope"] != "SINGLE_UNIT":
        lines.extend(
            [
                "## Shared / Global Scope Notice",
                "- These entries are **not** restricted to a single playable character. Keep tone neutral and accurate; do **not** invent character-specific verbal tics.",
                "",
            ]
        )

    if matched_terms_raw:
        lines.append("## Relevant Glossary Terms (Mandatory)")
        for term in matched_terms_raw[:60]:
            avoid_list = term.get("avoid") or []
            avoid_str = f" (AVOID: {', '.join(avoid_list)})" if avoid_list else ""
            lines.append(f"- `{term['jp']}` -> **{term['preferred_en']}**{avoid_str}")
        lines.append("")

    compact_entries = []
    for e in entries:
        item: dict[str, Any] = {
            "entry_id": e["entry_id"],
            "field": f"{e['source_table']}.{e['field_path']}",
            "jp": e["jp"],
        }
        if e.get("placeholders"):
            item["placeholders"] = e["placeholders"]
        if e.get("tags"):
            item["tags"] = e["tags"]
        if e.get("context"):
            item["context"] = e["context"]
        if e.get("prior_en"):
            item["prior_en"] = e["prior_en"]
        if e.get("validation_errors"):
            item["fix_errors"] = e["validation_errors"]
        compact_entries.append(item)

    lines.extend(
        [
            "## Entries to Translate",
            "```json",
            json.dumps(compact_entries, ensure_ascii=False, indent=2),
            "```",
            "",
            "## Required Output Format",
            "Return **only** valid JSON in this exact structure (save to `workspace/responses/"
            + f"{wp_id}.json` or paste directly into a `.md` file there):",
            "```json",
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "translations": [
                        {"entry_id": entries[0]["entry_id"], "en": "<English translation>"}
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def split_workpacks(
    *,
    store: WorkspaceStore,
    workpack_dir: Path,
    glossary: GlossaryBundle,
    split_config: SplitConfig,
    statuses: list[str] | None = None,
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    limit: int | None = None,
) -> SplitResult:
    """Split target DB entries into coherent JSON workpacks and Web AI .prompt.md files."""
    target_statuses = [s.upper() for s in (statuses or ["UNTRANSLATED", "STALE", "FLAGGED"])]
    st_ph = ",".join("?" for _ in target_statuses)

    sql = f"""
        SELECT
            e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
            e.owner_scope, e.primary_unit_id, e.decoded_jp, e.source_sha256,
            e.placeholders_json, e.tags_json, e.context_json,
            COALESCE(t.status, 'UNTRANSLATED') AS tl_status,
            t.en_text AS prior_en,
            t.validation_json AS prior_validation
        FROM entries e
        LEFT JOIN translations t ON t.entry_id = e.entry_id
        WHERE e.presence_status = 'ACTIVE'
          AND COALESCE(t.status, 'UNTRANSLATED') IN ({st_ph})
    """
    params: list[Any] = list(target_statuses)
    if categories:
        cat_ph = ",".join("?" for _ in categories)
        sql += f" AND e.category IN ({cat_ph})"
        params.extend(categories)
    if unit_ids:
        uid_ph = ",".join("?" for _ in unit_ids)
        sql += f" AND e.primary_unit_id IN ({uid_ph})"
        params.extend(unit_ids)
    sql += " ORDER BY e.category, e.primary_unit_id, e.source_table, e.field_path, e.entry_id"
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"

    rows = [dict(r) for r in store.conn.execute(sql, params).fetchall()]
    unit_rows = {
        int(r["unit_id"]): dict(r)
        for r in store.conn.execute("SELECT * FROM units").fetchall()
    }

    # Group coherently by (category, primary_unit_id or source_table)
    groups: dict[tuple[str, int | None, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        uid = int(r["primary_unit_id"]) if r["primary_unit_id"] is not None else None
        grp_label = (
            unit_rows[uid]["file_stem"]
            if uid is not None and uid in unit_rows
            else str(r["source_table"])
        )
        groups[(str(r["category"]), uid, grp_label)].append(r)

    wp_root = workpack_dir / "workpacks"
    wp_root.mkdir(parents=True, exist_ok=True)
    (workpack_dir / "responses").mkdir(parents=True, exist_ok=True)

    now = utc_now_iso()
    manifest_items: list[dict[str, Any]] = []
    wp_ids: list[str] = []
    total_packed = 0

    with store.transaction() as conn:
        for (cat, uid, grp_label), items in sorted(groups.items(), key=lambda x: (x[0][0], x[0][2])):
            # Chunk by max_entries_per_batch and max_jp_chars_per_batch
            chunks: list[list[dict[str, Any]]] = []
            cur_chunk: list[dict[str, Any]] = []
            cur_chars = 0
            for item in items:
                jp_len = len(str(item["decoded_jp"]))
                if cur_chunk and (
                    len(cur_chunk) >= split_config.max_entries_per_batch
                    or cur_chars + jp_len > split_config.max_jp_chars_per_batch
                ):
                    chunks.append(cur_chunk)
                    cur_chunk = []
                    cur_chars = 0
                cur_chunk.append(item)
                cur_chars += jp_len
            if cur_chunk:
                chunks.append(cur_chunk)

            cat_dir = wp_root / sanitize_filename(cat, "General")
            cat_dir.mkdir(parents=True, exist_ok=True)
            safe_label = sanitize_filename(grp_label, "batch").replace(" ", "_")

            speaker_profile: dict[str, Any] | None = None
            if uid is not None and uid in unit_rows:
                base_jp = str(unit_rows[uid]["base_name_jp"])
                voice = glossary.resolve_voice(base_jp, uid)
                if voice is not None:
                    speaker_profile = {
                        "name": voice.name,
                        "jp_name": voice.jp_name,
                        "calls_yuuki": voice.calls_yuuki,
                        "tone": voice.tone,
                        "tl_guidance": voice.tl_guidance,
                    }

            for batch_idx, chunk in enumerate(chunks, start=1):
                if uid is not None and not safe_label.endswith(f"_{uid}"):
                    wp_id = f"{cat.lower()}_{safe_label}_{uid}_p{batch_idx:02d}"
                else:
                    wp_id = f"{cat.lower()}_{safe_label}_p{batch_idx:02d}"
                wp_id = sanitize_filename(wp_id, f"wp_{batch_idx:02d}")

                packed_entries: list[dict[str, Any]] = []
                for item in chunk:
                    val_errs: list[str] = []
                    if item.get("tl_status") == "FLAGGED" and item.get("prior_validation"):
                        try:
                            vdata = json.loads(str(item["prior_validation"]))
                            val_errs = [str(e.get("message", "")) for e in vdata.get("errors", [])]
                        except json.JSONDecodeError:
                            pass
                    packed_entries.append(
                        {
                            "entry_id": str(item["entry_id"]),
                            "source_table": str(item["source_table"]),
                            "record_key": str(item["record_key"]),
                            "field_path": str(item["field_path"]),
                            "jp": str(item["decoded_jp"]),
                            "source_sha256": str(item["source_sha256"]),
                            "placeholders": json.loads(str(item["placeholders_json"])),
                            "tags": json.loads(str(item["tags_json"])),
                            "context": json.loads(str(item["context_json"])),
                            "prior_en": str(item["prior_en"] or ""),
                            "validation_errors": val_errs,
                            "en": "",
                        }
                    )

                relevant_glossary = [
                    {
                        "kind": term.kind,
                        "jp": term.jp,
                        "preferred_en": term.preferred_en,
                        "avoid": term.avoid,
                        "enforce": term.enforce,
                        "notes": term.notes,
                    }
                    for term in glossary.match_relevant_terms([e["jp"] for e in packed_entries])[:60]
                ]

                workpack_obj = {
                    "schema_version": 1,
                    "workpack_id": wp_id,
                    "category": cat,
                    "unit_id": uid,
                    "owner_scope": "SINGLE_UNIT" if uid is not None else str(chunk[0]["owner_scope"]),
                    "speaker_profile": speaker_profile,
                    "relevant_glossary": relevant_glossary,
                    "created_at": now,
                    "entries": packed_entries,
                }

                json_path = cat_dir / f"{wp_id}.workpack.json"
                prompt_path = cat_dir / f"{wp_id}.prompt.md"
                json_path.write_text(
                    json.dumps(workpack_obj, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                prompt_path.write_text(
                    _render_prompt_md(workpack=workpack_obj, glossary=glossary), encoding="utf-8"
                )

                conn.execute(
                    """
                    INSERT INTO workpacks(
                        workpack_id, category, unit_id, batch_index,
                        json_path, prompt_path, entry_count, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                    ON CONFLICT(workpack_id) DO UPDATE SET
                        json_path = excluded.json_path,
                        prompt_path = excluded.prompt_path,
                        entry_count = excluded.entry_count,
                        status = 'OPEN',
                        created_at = excluded.created_at
                    """,
                    (wp_id, cat, uid, batch_idx, str(json_path), str(prompt_path), len(chunk), now),
                )
                conn.execute("DELETE FROM workpack_items WHERE workpack_id = ?", (wp_id,))
                conn.executemany(
                    "INSERT INTO workpack_items(workpack_id, entry_id, source_sha256) VALUES (?, ?, ?)",
                    [(wp_id, e["entry_id"], e["source_sha256"]) for e in packed_entries],
                )

                manifest_items.append(
                    {
                        "workpack_id": wp_id,
                        "category": cat,
                        "unit_id": uid,
                        "entry_count": len(chunk),
                        "json_path": json_path.relative_to(workpack_dir).as_posix(),
                        "prompt_path": prompt_path.relative_to(workpack_dir).as_posix(),
                        "response_path": f"responses/{wp_id}.json",
                        "status": "OPEN",
                    }
                )
                wp_ids.append(wp_id)
                total_packed += len(chunk)

    manifest_path = wp_root / "MANIFEST.json"
    manifest_path.write_text(
        json.dumps(
            {
                "generated_at": now,
                "statuses_included": target_statuses,
                "workpack_count": len(manifest_items),
                "total_entries": total_packed,
                "workpacks": manifest_items,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return SplitResult(
        workpacks_created=len(manifest_items),
        entries_packed=total_packed,
        manifest_path=str(manifest_path),
        workpack_ids=wp_ids,
    )
