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
    ),
    "unit_comments": ("description",),
    "room_unit_comments": ("description",),
    "skill_data": ("name", "description"),
    "skill_action": ("description",),
    "story_detail": ("title", "sub_title"),
    "item_data": ("item_name", "description"),
    "equipment_data": ("equipment_name", "description"),
    "unique_equipment_data": ("equipment_name", "description"),
    "ex_equipment_data": ("name", "description"),
    "room_item": ("name", "description"),
    "room_item_detail": ("description",),
    "caravan_dish": ("name", "description"),
    "emblem_data": ("emblem_name", "description"),
    "tips": ("title", "message"),
    "quest_data": ("quest_name",),
    "quest_area_data": ("area_name",),
    "daily_mission_data": ("description",),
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


def _extract_table(
    conn: sqlite3.Connection,
    *,
    table_name: str,
    candidate_fields: tuple[str, ...],
    graph: RelationGraph,
) -> tuple[TableExtractionSummary, list[ExtractedEntry]]:
    all_cols, pk_cols = _declared_pk_columns(conn, table_name)
    all_col_set = set(all_cols)
    text_fields = [col for col in candidate_fields if col in all_col_set]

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
        for field_path in text_fields:
            raw_val = row_dict.get(field_path)
            if not is_extractable_text(raw_val):
                continue
            normalized = normalize_db_text(str(raw_val))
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
        ordered_tables = sorted(t for t in DERIVED_V1_TEXT_FIELDS if t in present_tables)

        table_summaries: list[TableExtractionSummary] = []
        all_entries: list[ExtractedEntry] = []

        for table_name in ordered_tables:
            summary, table_entries = _extract_table(
                handle.connection,
                table_name=table_name,
                candidate_fields=DERIVED_V1_TEXT_FIELDS[table_name],
                graph=graph,
            )
            table_summaries.append(summary)
            all_entries.extend(table_entries)

        run_hash_input = "|".join(
            (
                EXTRACTOR_VERSION,
                probe.profile_id,
                handle.sha256,
                probe.schema_fingerprint,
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
