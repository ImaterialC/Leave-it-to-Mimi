"""Read-only `derived_v1` Master DB catalog extractor (RFC-0001 §3.2, §3.5)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mimi.extract.db_text import is_extractable_text, normalize_db_text
from mimi.extract.entry_id import compute_entry_id, format_record_key
from mimi.extract.relations import EntryContext, RelationGraph, UnitRecord
from mimi.masterio.readonly import open_master_readonly
from mimi.masterio.schema_probe import DriftWarning, load_profile_spec, probe_derived_schema

EXTRACTOR_VERSION = "derived-v1-stage2"

DERIVED_V1_TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "unit_data": ("unit_name", "comment"),
    "unit_profile": (
        "unit_name",
        "age",
        "height",
        "weight",
        "birth_month",
        "birth_day",
        "blood_type",
        "favorite",
        "voice",
        "catch_copy",
        "self_text",
        "guild",
        "race",
    ),
    "unit_comments": ("description",),
    "room_unit_comments": ("description",),
    "skill_data": ("name", "description"),
    "skill_action": ("description", "level_up_disp"),
    "caravan_dish": (
        "name",
        "new_line_name",
        "description",
        "effect_description",
        "sub_effect_description",
    ),
    "caravan_navi_comment": ("character_name", "description"),
    "chara_story_status": ("unlock_story_name",),
    "daily_mission_data": ("description",),
    "dear_story_detail": ("title", "sub_title"),
    "emblem_data": ("emblem_name",),
    "enemy_comment_override": ("comment",),
    "equipment_data": ("equipment_name", "description"),
    "event_navi_comment": ("character_name", "description"),
    "event_story_detail": ("title", "sub_title"),
    "ex_equipment_category": ("category_base", "category_name", "outline"),
    "ex_equipment_data": ("name", "description"),
    "item_data": ("item_name", "description"),
    "quest_area_data": ("area_name", "area_display_name"),
    "quest_data": ("quest_name",),
    "room_item": ("name",),
    "room_item_detail": ("item_detail",),
    "seven_navi_comment": ("character_name", "description"),
    "seven_story_data": ("title", "sub_title"),
    "story_detail": ("title", "sub_title"),
    "tips": ("title",),
    "tower_story_detail": ("title", "sub_title"),
    "unique_equipment_data": ("equipment_name", "description"),
    "unit_background": ("bg_name", "unit_name"),
    "unit_enemy_data": ("unit_name", "comment"),
}


@dataclass(frozen=True)
class ExtractedEntry:
    """Single deterministic translatable entry extracted from a Master DB snapshot."""

    entry_id: str
    source_table: str
    record_key: str
    field_path: str
    raw_text: str
    key_text: str
    source_sha256: str
    placeholder_sig: str
    tag_sig: str
    context: EntryContext


@dataclass(frozen=True)
class TableExtractionSummary:
    """Per-table extraction digest persisted into `snapshot_tables`."""

    table_name: str
    row_count: int
    entry_count: int
    pk_fingerprint: str
    content_sha256: str
    status: str


@dataclass(frozen=True)
class ExtractionBundle:
    """Complete read-only extraction result for one Master DB snapshot."""

    master_db_path: str
    master_db_sha256: str
    master_db_size_bytes: int
    profile_id: str
    schema_fingerprint: str
    run_hash: str
    units: list[UnitRecord]
    tables: list[TableExtractionSummary]
    entries: list[ExtractedEntry]
    warnings: list[DriftWarning]


def _declared_pk_columns(conn: sqlite3.Connection, table_name: str) -> tuple[list[str], list[str]]:
    rows = conn.execute(f'PRAGMA table_info("{table_name}");').fetchall()
    all_cols = [str(r[1]) for r in rows]
    pk_cols = [(int(r[5]), str(r[1])) for r in rows if int(r[5]) > 0]
    pk_cols.sort(key=lambda item: item[0])
    return all_cols, [name for _, name in pk_cols]


def _resolve_field_policies(
    profile_spec: dict[str, Any],
    table_name: str,
) -> list[tuple[str, bool]]:
    """Return `(field_name, unescape_db_newlines)` pairs from profile_spec or defaults."""
    table_spec: dict[str, Any] = {}
    for section in ("required_tables", "optional_tables"):
        sec_map = profile_spec.get(section, {})
        if isinstance(sec_map, dict) and table_name in sec_map:
            table_spec = dict(sec_map[table_name])
            break

    configured = table_spec.get("text_fields")
    if isinstance(configured, dict) and configured:
        policies: list[tuple[str, bool]] = []
        for field_name, cfg in configured.items():
            unescape = True
            if isinstance(cfg, dict) and "unescape_db_newlines" in cfg:
                unescape = bool(cfg["unescape_db_newlines"])
            policies.append((str(field_name), unescape))
        return policies

    return [(col, True) for col in DERIVED_V1_TEXT_FIELDS.get(table_name, ())]


def _extract_table(
    conn: sqlite3.Connection,
    *,
    table_name: str,
    field_policies: list[tuple[str, bool]],
    graph: RelationGraph,
) -> tuple[TableExtractionSummary, list[ExtractedEntry]]:
    all_cols, pk_cols = _declared_pk_columns(conn, table_name)
    all_col_set = set(all_cols)
    active_policies = [(col, unescape) for col, unescape in field_policies if col in all_col_set]
    text_fields = [col for col, _ in active_policies]

    needed_cols: list[str] = []
    for col in [*pk_cols, "unit_id", "skill_id", "action_id", *text_fields]:
        if col in all_col_set and col not in needed_cols:
            needed_cols.append(col)

    col_sql = ", ".join(f'"{c}"' for c in needed_cols)
    order_sql = ", ".join(f'"{c}" ASC' for c in pk_cols)
    query = f'SELECT {col_sql} FROM "{table_name}" ORDER BY {order_sql};'

    pk_hasher = hashlib.sha256()
    content_hasher = hashlib.sha256()
    entries: list[ExtractedEntry] = []
    row_count = 0

    for row in conn.execute(query):
        row_count += 1
        row_dict: dict[str, Any] = dict(zip(needed_cols, row, strict=True))
        pk_pairs = [(pk_col, row_dict[pk_col]) for pk_col in pk_cols]
        record_key = format_record_key(pk_pairs)
        pk_hasher.update(record_key.encode("utf-8"))
        pk_hasher.update(b"\n")

        context = graph.resolve_context(table_name, row_dict)
        for field_path, unescape_newlines in active_policies:
            raw_val = row_dict.get(field_path)
            if not is_extractable_text(raw_val):
                continue
            normalized = normalize_db_text(
                str(raw_val),
                unescape_db_newlines=unescape_newlines,
            )
            entry_id = compute_entry_id(table_name, record_key, field_path)
            entry = ExtractedEntry(
                entry_id=entry_id,
                source_table=table_name,
                record_key=record_key,
                field_path=field_path,
                raw_text=normalized.raw_text,
                key_text=normalized.key_text,
                source_sha256=normalized.source_sha256,
                placeholder_sig=normalized.placeholder_sig,
                tag_sig=normalized.tag_sig,
                context=context,
            )
            entries.append(entry)
            digest_line = json.dumps(
                [
                    entry.entry_id,
                    entry.source_sha256,
                    entry.raw_text,
                    entry.context.context_sha256,
                ],
                separators=(",", ":"),
                ensure_ascii=True,
            )
            content_hasher.update(digest_line.encode("utf-8"))
            content_hasher.update(b"\n")

    summary = TableExtractionSummary(
        table_name=table_name,
        row_count=row_count,
        entry_count=len(entries),
        pk_fingerprint=pk_hasher.hexdigest(),
        content_sha256=content_hasher.hexdigest(),
        status="EXTRACTED",
    )
    return summary, entries


def extract_derived_v1(
    master_db_path: str | Path,
    *,
    profile_config_path: Path | None = None,
    quarantine_dir: Path | None = None,
    run_quick_check: bool = False,
) -> ExtractionBundle:
    """Verify schema anchors and extract all `derived_v1` entries strictly read-only."""
    profile_spec = load_profile_spec(profile_config_path, quarantine_dir=quarantine_dir)

    with open_master_readonly(master_db_path, run_quick_check=run_quick_check) as handle:
        probe = probe_derived_schema(handle.connection, profile_spec)
        graph = RelationGraph.from_connection(handle.connection)

        present_tables = set(probe.required_tables_verified) | set(probe.optional_tables_present)
        candidate_tables = set(DERIVED_V1_TEXT_FIELDS)
        for sec in ("required_tables", "optional_tables"):
            sec_map = profile_spec.get(sec, {})
            if isinstance(sec_map, dict):
                for tbl_name, tbl_cfg in sec_map.items():
                    if isinstance(tbl_cfg, dict) and tbl_cfg.get("text_fields"):
                        candidate_tables.add(str(tbl_name))

        ordered_tables = sorted(t for t in candidate_tables if t in present_tables)

        table_summaries: list[TableExtractionSummary] = []
        all_entries: list[ExtractedEntry] = []

        for table_name in ordered_tables:
            field_policies = _resolve_field_policies(profile_spec, table_name)
            if not field_policies:
                continue
            summary, table_entries = _extract_table(
                handle.connection,
                table_name=table_name,
                field_policies=field_policies,
                graph=graph,
            )
            table_summaries.append(summary)
            all_entries.extend(table_entries)

        policy_digest = hashlib.sha256(
            json.dumps(
                profile_spec, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            ).encode("utf-8")
        ).hexdigest()
        run_hash_input = "|".join(
            (
                EXTRACTOR_VERSION,
                probe.profile_id,
                handle.sha256,
                probe.schema_fingerprint,
                policy_digest,
            )
        )
        run_hash = hashlib.sha256(run_hash_input.encode("utf-8")).hexdigest()

        return ExtractionBundle(
            master_db_path=str(handle.path),
            master_db_sha256=handle.sha256,
            master_db_size_bytes=handle.size_bytes,
            profile_id=probe.profile_id,
            schema_fingerprint=probe.schema_fingerprint,
            run_hash=run_hash,
            units=graph.sorted_units(),
            tables=table_summaries,
            entries=all_entries,
            warnings=list(probe.warnings),
        )
