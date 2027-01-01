"""Game database extractor and patch-delta engine."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.validator import normalize_jp_key
from mimi.progress import ProgressReporter, get_progress
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.patterns import TEMPLATE_REGEX_BLOCKED_TABLES

from .readonly import inspect_kyouka_provenance, load_kyouka_provenance, open_readonly_sqlite, pinned_sqlite
from .relations import _as_int, build_relation_graph
from .text_utils import (
    compute_entry_id,
    decode_db_text,
    extract_placeholders,
    extract_rich_tags,
    format_record_key,
    is_extractable_text,
    is_translatable_field_value,
    sha256_text,
)


class SchemaDriftError(RuntimeError):
    """Raised when required tables or PK/text columns are missing from the source DB."""


@dataclass(slots=True)
class ExtractResult:
    snapshot_id: int
    game_version: str
    db_sha256: str
    tables_processed: int
    total_extracted: int
    new_entries: int
    unchanged_entries: int
    changed_entries_marked_stale: int
    removed_entries: int
    unit_count: int
    quarantined_non_jp: int = 0
    quarantine_report_path: str = ""
    warnings: list[str] = field(default_factory=list)
    glossary_profile: str = GLOSSARY_PROFILE_V4
    glossary_sha256: str = ""
    resolved_units_sha256: str = ""
    naming_report_json_path: str = ""
    naming_report_md_path: str = ""
    naming_summary: dict[str, Any] | None = None
    preserved_optional_tables: list[str] = field(default_factory=list)
    preserved_optional_fields: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "snapshot_id": self.snapshot_id,
            "game_version": self.game_version,
            "db_sha256": self.db_sha256,
            "tables_processed": self.tables_processed,
            "total_extracted": self.total_extracted,
            "new_entries": self.new_entries,
            "unchanged_entries": self.unchanged_entries,
            "changed_entries_marked_stale": self.changed_entries_marked_stale,
            "removed_entries": self.removed_entries,
            "unit_count": self.unit_count,
            "quarantined_non_jp": self.quarantined_non_jp,
            "quarantine_report_path": self.quarantine_report_path,
            "warnings": self.warnings,
            "preserved_optional_tables": list(self.preserved_optional_tables),
            "preserved_optional_fields": {
                tbl: list(flds) for tbl, flds in self.preserved_optional_fields.items()
            },
            "glossary_profile": self.glossary_profile,
            "glossary_sha256": self.glossary_sha256,
            "resolved_units_sha256": self.resolved_units_sha256,
        }
        if self.naming_summary is not None:
            payload["naming_report_json_path"] = self.naming_report_json_path
            payload["naming_report_md_path"] = self.naming_report_md_path
            payload["naming_summary"] = self.naming_summary
        return payload


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _write_quarantine_report(
    reports_dir: Path,
    quarantined: list[dict[str, Any]],
) -> str:
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / "quarantined_non_jp.json"
    md_path = reports_dir / "quarantined_non_jp.md"

    by_field: dict[str, dict[str, Any]] = {}
    for item in quarantined:
        key = f"{item['table']}.{item['field']} ({item['reason']})"
        bucket = by_field.setdefault(key, {"count": 0, "samples": []})
        bucket["count"] += 1
        if len(bucket["samples"]) < 8 and item["value"] not in bucket["samples"]:
            bucket["samples"].append(item["value"])

    payload = {
        "total_quarantined": len(quarantined),
        "summary_by_field_reason": by_field,
        "items": quarantined,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Quarantined Non-JP / Non-Translatable Field Values",
        "",
        f"- **Total Quarantined:** {len(quarantined):,}",
        "",
        "| Field (Reason) | Count | Sample Values |",
        "|---|---:|---|",
    ]
    for label, info in sorted(by_field.items(), key=lambda x: (-x[1]["count"], x[0])):
        samples = ", ".join(repr(s) for s in info["samples"][:5]).replace("|", "\\|")
        lines.append(f"| `{label}` | {info['count']:,} | `{samples}` |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(md_path)


def extract_derived_db(
    *,
    store: WorkspaceStore,
    derived_db_path: Path,
    schema_path: Path,
    glossary: ActiveGlossaryV4,
    ref_master_db_path: Path | None = None,
    reports_dir: Path | None = None,
    copy_snapshot: bool = False,
    glossary_path: Path | None = None,
    progress: ProgressReporter | None = None,
) -> ExtractResult:
    """Extract all configured text fields from master_cdb_derived.db and apply delta to mimi.db."""
    if not isinstance(glossary, ActiveGlossaryV4):
        raise TypeError(f"glossary must be ActiveGlossaryV4, got {type(glossary).__name__}")
    if glossary.resolved_units is None:
        raise ValueError("ActiveGlossaryV4.resolved_units is required for extract_derived_db")
    active_profile = GLOSSARY_PROFILE_V4
    resolved_snap = glossary.resolved_units

    schema_bytes = schema_path.read_bytes()
    schema = json.loads(schema_bytes.decode("utf-8"))
    schema_ver = schema.get("schema_version")
    if schema_ver not in (2, 3):
        raise SchemaDriftError(
            f"Unsupported extraction_schema.json schema_version={schema_ver!r}; expected 2 or 3."
        )
    table_specs: dict[str, Any] = schema.get("tables", {})
    preserved_optional_tables: set[str] = set()
    preserved_optional_fields: set[tuple[str, str]] = set()

    ref_ctx = (
        open_readonly_sqlite(ref_master_db_path, copy_snapshot=True)
        if ref_master_db_path is not None and ref_master_db_path.is_file()
        else None
    )

    prog = get_progress(progress)
    with pinned_sqlite(derived_db_path, copy_snapshot=copy_snapshot) as (src_conn, db_sha):
        prov_report = inspect_kyouka_provenance(derived_db_path, actual_sha256=db_sha)
        game_version, provenance = load_kyouka_provenance(derived_db_path)
        if prov_report.present:
            provenance["cdb_provenance_summary"] = prov_report.to_summary_dict()
            if not game_version:
                game_version = prov_report.truth_version
        warnings: list[str] = list(prov_report.warnings)
        ref_conn = ref_ctx.__enter__() if ref_ctx is not None else None
        try:
            present_tables = _existing_tables(src_conn)
            for tbl_name, spec in table_specs.items():
                if tbl_name not in present_tables:
                    if spec.get("required"):
                        raise SchemaDriftError(f"Required table missing in derived DB: {tbl_name}")
                    preserved_optional_tables.add(tbl_name)
                    skip_info = prov_report.skipped_optional_tables.get(tbl_name)
                    if skip_info is not None:
                        warnings.append(
                            f"Preserved prior ACTIVE entries for Kyouka-skipped optional table "
                            f"'{tbl_name}' (stage={skip_info['stage']}, reason={skip_info['reason']})"
                        )
                    else:
                        warnings.append(
                            f"Optional table absent from derived DB: {tbl_name} (prior entries preserved)"
                        )

            with prog.stage("Building unit relation graph"):
                graph = build_relation_graph(src_conn, glossary, ref_master_conn=ref_conn)

            extracted_rows: list[dict[str, Any]] = []
            extracted_links: list[tuple[str, int, str]] = []
            quarantined: list[dict[str, Any]] = []
            tables_processed = 0

            extractable_tables = [
                (tbl_name, spec)
                for tbl_name, spec in table_specs.items()
                if tbl_name in present_tables and not spec.get("relation_only") and spec.get("fields")
            ]

            with prog.bar("Extracting MasterDB", len(extractable_tables), unit="tables") as bar:
                for tbl_name, spec in extractable_tables:
                    bar.update(1)
                    fields_spec: dict[str, Any] = spec.get("fields", {})
                    cols = _table_columns(src_conn, tbl_name)
                    pk_cols: list[str] = list(spec["pk_columns"])
                    missing_pks = [c for c in pk_cols if c not in cols]
                    if missing_pks:
                        raise SchemaDriftError(f"Table {tbl_name} missing PK columns: {missing_pks}")

                    active_fields: dict[str, Any] = {}
                    missing_optional_fields: list[str] = []
                    needed_cols: set[str] = set(pk_cols)
                    if spec.get("owner_column") and spec["owner_column"] in cols:
                        needed_cols.add(spec["owner_column"])
                    rg_col = spec.get("record_group_column")
                    if rg_col and rg_col in cols:
                        needed_cols.add(str(rg_col))
                    for field_name, fspec in fields_spec.items():
                        if field_name not in cols:
                            if spec.get("required"):
                                raise SchemaDriftError(
                                    f"Required column missing: {tbl_name}.{field_name}"
                                )
                            missing_optional_fields.append(field_name)
                            warnings.append(
                                f"Optional column absent: {tbl_name}.{field_name} (prior entries preserved)"
                            )
                            continue
                        active_fields[field_name] = fspec
                        needed_cols.add(field_name)
                        for ctx_col in fspec.get("context_columns", []):
                            if ctx_col in cols:
                                needed_cols.add(ctx_col)

                    if not active_fields:
                        if not spec.get("required"):
                            preserved_optional_tables.add(tbl_name)
                        continue
                    for field_name in missing_optional_fields:
                        preserved_optional_fields.add((tbl_name, field_name))
                    tables_processed += 1
                    select_list = ", ".join(f'"{c}"' for c in sorted(needed_cols))
                    order_by = ", ".join(f'"{c}"' for c in pk_cols)
                    cursor = src_conn.execute(f'SELECT {select_list} FROM "{tbl_name}" ORDER BY {order_by}')

                    for db_row in cursor:
                        row_dict = dict(db_row)
                        pk_vals = [row_dict[c] for c in pk_cols]
                        record_key = format_record_key(pk_cols, pk_vals)
                        rg_prefix = str(spec.get("record_group_prefix") or tbl_name)
                        if rg_col and rg_col in row_dict and row_dict[rg_col] is not None:
                            record_group_key = f"{rg_prefix}|{row_dict[rg_col]}"
                        else:
                            record_group_key = f"{rg_prefix}|{record_key}"
                        links, owner_scope = graph.resolve_entry_owners(tbl_name, row_dict)
                        primary_unit_id = links[0][0] if owner_scope == "SINGLE_UNIT" and links else None
                        table_order = int(spec.get("table_order", 100))

                        for field_name, fspec in active_fields.items():
                            raw_val = row_dict.get(field_name)
                            if not is_extractable_text(raw_val):
                                continue
                            decoded = decode_db_text(
                                raw_val,
                                decode_literal_newline=bool(fspec.get("decode_literal_newline", False)),
                            )
                            non_jp_policy = str(fspec.get("non_jp_policy", "require_jp_or_fullwidth"))
                            keep_val, q_reason = is_translatable_field_value(
                                decoded,
                                policy=non_jp_policy,
                                table=tbl_name,
                                field=field_name,
                            )
                            if not keep_val:
                                quarantined.append(
                                    {
                                        "table": tbl_name,
                                        "record_key": record_key,
                                        "field": field_name,
                                        "reason": q_reason,
                                        "value": decoded,
                                    }
                                )
                                continue
                            if bool(fspec.get("exclude_single_char_jp", False)) and len(decoded.strip()) <= 1:
                                quarantined.append(
                                    {
                                        "table": tbl_name,
                                        "record_key": record_key,
                                        "field": field_name,
                                        "reason": "single_char_quiz_choice",
                                        "value": decoded,
                                    }
                                )
                                continue
                            entry_id = compute_entry_id(tbl_name, record_key, field_name)
                            source_sha = sha256_text(decoded)
                            key_collapsed_sha = compute_four_forms(decoded).trimmed_collapsed_sha
                            placeholders = extract_placeholders(decoded)
                            tags = extract_rich_tags(decoded)
                            field_order = table_order * 1000 + int(fspec.get("field_order", 10))

                            ctx: dict[str, Any] = {}
                            for ctx_col in fspec.get("context_columns", []):
                                val = row_dict.get(ctx_col)
                                if val is not None and val != "":
                                    ctx[ctx_col] = val
                            if primary_unit_id is not None and primary_unit_id in graph.units:
                                u = graph.units[primary_unit_id]
                                ctx["unit_name_jp"] = u.unit_name_jp
                                if u.unit_name_en:
                                    ctx["unit_name_en"] = u.unit_name_en
                            if tbl_name == "skill_data":
                                sid = _as_int(row_dict.get("skill_id"))
                                if sid is not None:
                                    if sid in graph.skill_slots:
                                        ctx["skill_slots"] = graph.skill_slots[sid]
                                    if sid in graph.enemy_skill_slots and sid not in graph.skill_owners:
                                        ctx["enemy_skill_slots"] = sorted(graph.enemy_skill_slots[sid])
                                        ctx["enemy_unit_ids"] = sorted(graph.enemy_skill_owners[sid])[:20]
                                        ctx["is_enemy_only_skill"] = True
                            elif tbl_name == "skill_action":
                                aid = _as_int(row_dict.get("action_id"))
                                if aid is not None and aid in graph.action_skills:
                                    ctx["skill_ids"] = sorted(graph.action_skills[aid])

                            export_mode = str(fspec.get("export_mode", "literal"))
                            if export_mode == "skill_action_regex" and not placeholders:
                                export_mode = "literal"
                            elif export_mode == "template_regex":
                                if tbl_name in TEMPLATE_REGEX_BLOCKED_TABLES:
                                    raise SchemaDriftError(
                                        f"Forbidden export_mode='template_regex' on protected table {tbl_name}.{field_name}"
                                    )
                                if not any(
                                    len(p) >= 3 and p[0] == "{" and p[-1] == "}" and p[1:-1].isdigit()
                                    for p in placeholders
                                ):
                                    export_mode = "literal"

                            raw_uid = (
                                _as_int(row_dict.get("unit_id"))
                                if tbl_name in ("unit_data", "unit_profile", "unit_background")
                                else None
                            )
                            extracted_rows.append(
                                {
                                    "entry_id": entry_id,
                                    "source_table": tbl_name,
                                    "record_key": record_key,
                                    "field_path": field_name,
                                    "category": str(fspec["category"]),
                                    "folder_name": str(fspec["folder"]),
                                    "file_stem_hint": str(fspec.get("file_stem", "")),
                                    "export_mode": export_mode,
                                    "owner_scope": owner_scope,
                                    "primary_unit_id": primary_unit_id,
                                    "raw_jp": raw_val,
                                    "decoded_jp": decoded,
                                    "source_sha256": source_sha,
                                    "placeholders_json": json.dumps(placeholders, ensure_ascii=False),
                                    "tags_json": json.dumps(tags, ensure_ascii=False),
                                    "_ctx": ctx,
                                    "_raw_unit_id": raw_uid,
                                    "record_group_key": record_group_key,
                                    "field_order": field_order,
                                    "key_collapsed_sha": key_collapsed_sha,
                                }
                            )
                            for uid, rel in links:
                                extracted_links.append((entry_id, uid, rel))
        finally:
            if ref_ctx is not None:
                ref_ctx.__exit__(None, None, None)

    snapshot_provenance = dict(provenance)
    resolved_units_map = resolved_snap.units
    unit_name_tables = frozenset({"unit_data", "unit_profile", "unit_background"})
    reserved_total = 0
    manual_review_total = 0

    for row in extracted_rows:
        ctx = row.pop("_ctx")
        raw_uid = row.pop("_raw_unit_id", None)
        if row["source_table"] in unit_name_tables and row["field_path"] == "unit_name" and raw_uid is not None:
            uinfo = resolved_units_map.get(str(raw_uid))
            if uinfo is not None:
                avatar_jp = str(uinfo.get("jp") or "").strip()
                if not avatar_jp and raw_uid in graph.units:
                    avatar_jp = graph.units[raw_uid].unit_name_jp
                row_jp_matches_avatar = bool(avatar_jp) and (
                    normalize_jp_key(str(row["decoded_jp"])) == normalize_jp_key(avatar_jp)
                )
                if row_jp_matches_avatar:
                    disp = str(uinfo.get("display") or "").strip()
                    issue = uinfo.get("display_issue")
                    if disp and not issue:
                        ctx["glossary_v4_name"] = {
                            "candidate_en": disp,
                            "reserved_from_llm_workpack": True,
                            "requires_manual_review": False,
                            "owner": uinfo.get("owner"),
                            "reason": str(uinfo.get("reason") or ""),
                        }
                        reserved_total += 1
                    else:
                        ctx["glossary_v4_name"] = {
                            "candidate_en": "",
                            "reserved_from_llm_workpack": False,
                            "requires_manual_review": True,
                            "owner": uinfo.get("owner"),
                            "display_issue": str(issue or "unresolved"),
                        }
                        manual_review_total += 1
        row["context_json"] = json.dumps(ctx, ensure_ascii=False)

    naming_summary = {
        "reserved_from_llm_workpack_total": reserved_total,
        "requires_manual_review_total": manual_review_total,
        "unknown_suffixes_count": len(resolved_snap.unknown_suffixes),
        "unresolved_sources_count": len(resolved_snap.unresolved_sources),
        "unresolved_dialogue_count": len(resolved_snap.unresolved_dialogue),
        "unresolved_targets_count": len(resolved_snap.unresolved_targets),
        "missing_guidance_count": len(resolved_snap.missing_guidance),
    }
    snapshot_provenance["glossary_v4"] = {
        "profile": active_profile,
        "schema_version": SCHEMA_VERSION_V4,
        "contract_revision": CONTRACT_REVISION_V4,
        "tree_sha256": glossary.tree_sha256,
        "upstream_git_rev": glossary.upstream_git_rev,
        "resolved_units_sha256": resolved_snap.snapshot_sha256,
        "glossary_dir": str(glossary_path or glossary.source_dir),
        "counts": {
            "units": len(resolved_snap.units),
            "comment_sources": len(resolved_snap.comment_sources),
            "comment_members": len(resolved_snap.comment_members),
            "unknown_suffixes": len(resolved_snap.unknown_suffixes),
            "unresolved_sources": len(resolved_snap.unresolved_sources),
        },
    }
    snapshot_provenance["extraction_schema_sha256"] = hashlib.sha256(schema_bytes).hexdigest()
    snapshot_provenance["naming_candidates"] = naming_summary
    preserved_sorted = sorted(preserved_optional_tables)
    preserved_fields_grouped: dict[str, list[str]] = {}
    for tbl_name, field_name in sorted(preserved_optional_fields):
        preserved_fields_grouped.setdefault(tbl_name, []).append(field_name)
    snapshot_provenance["kyouka_optional_guard"] = {
        "adapter_schema_version": prov_report.adapter_schema_version,
        "provenance_present": prov_report.present,
        "is_partial": prov_report.is_partial,
        "skipped_optional_tables": dict(prov_report.skipped_optional_tables),
        "preserved_optional_tables": preserved_sorted,
        "preserved_optional_fields": preserved_fields_grouped,
    }

    now = utc_now_iso()
    new_entries = 0
    unchanged_entries = 0
    changed_stale = 0
    removed_entries = 0

    with prog.stage("Committing workspace DB"), store.transaction() as conn:
        cur = conn.execute(
            "INSERT INTO snapshots(provider, game_version, db_path, db_sha256, provenance_json, entry_count, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                str(schema.get("provider", "kyouka_derived")),
                game_version,
                str(derived_db_path),
                db_sha,
                json.dumps(snapshot_provenance, ensure_ascii=False),
                len(extracted_rows),
                now,
            ),
        )
        snapshot_id = int(cur.lastrowid)

        # Upsert units
        conn.executemany(
            """
            INSERT INTO units(unit_id, unit_name_jp, base_name_jp, variant_jp, unit_name_en, file_stem, kana, guild_jp, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(unit_id) DO UPDATE SET
                unit_name_jp = excluded.unit_name_jp,
                base_name_jp = excluded.base_name_jp,
                variant_jp = excluded.variant_jp,
                unit_name_en = excluded.unit_name_en,
                file_stem = excluded.file_stem,
                kana = excluded.kana,
                guild_jp = excluded.guild_jp,
                updated_at = excluded.updated_at
            """,
            [
                (
                    u.unit_id,
                    u.unit_name_jp,
                    u.base_name_jp,
                    u.variant_jp,
                    u.unit_name_en,
                    u.file_stem,
                    u.kana,
                    u.guild_jp,
                    now,
                )
                for u in graph.units.values()
            ],
        )

        # Load prior entry hashes for delta classification (incl. source_table/field_path for optional-skip preservation)
        prior_map: dict[str, tuple[str, str, str, str]] = {
            str(r["entry_id"]): (
                str(r["source_table"]),
                str(r["field_path"]),
                str(r["source_sha256"]),
                str(r["presence_status"]),
            )
            for r in conn.execute(
                "SELECT entry_id, source_table, field_path, source_sha256, presence_status FROM entries"
            ).fetchall()
        }
        prior_tl_status: dict[str, tuple[str, str]] = {
            str(r["entry_id"]): (str(r["source_sha256"]), str(r["status"]))
            for r in conn.execute("SELECT entry_id, source_sha256, status FROM translations").fetchall()
        }

        seen_ids: set[str] = set()
        stale_to_mark: list[tuple[str, str]] = []

        for row in extracted_rows:
            eid = row["entry_id"]
            seen_ids.add(eid)
            prev = prior_map.get(eid)
            if prev is None:
                new_entries += 1
            elif prev[2] == row["source_sha256"]:
                unchanged_entries += 1
            else:
                tl_info = prior_tl_status.get(eid)
                if tl_info and tl_info[1] not in ("UNTRANSLATED", "STALE"):
                    stale_to_mark.append((now, eid))
                    changed_stale += 1

        # entries is updated in place. Keep the last known spelling before it is lost.
        conn.execute("""CREATE TABLE IF NOT EXISTS manual_key_history(
            entry_id TEXT NOT NULL, source_sha256 TEXT NOT NULL, decoded_jp TEXT NOT NULL,
            PRIMARY KEY(entry_id, source_sha256, decoded_jp))""")
        conn.execute("""INSERT OR IGNORE INTO manual_key_history
            SELECT entry_id, source_sha256, decoded_jp FROM entries WHERE entry_id IN (
                SELECT entry_id FROM translations WHERE origin='human' OR status='APPROVED'
                UNION SELECT entry_id FROM translation_history WHERE origin='human' OR status='APPROVED'
            )""")
        conn.executemany(
            """
            INSERT INTO entries(
                entry_id, source_table, record_key, field_path, category, folder_name, file_stem_hint,
                export_mode, owner_scope, primary_unit_id, raw_jp, decoded_jp, source_sha256,
                placeholders_json, tags_json, context_json, presence_status, first_snapshot_id, last_snapshot_id,
                record_group_key, field_order, key_collapsed_sha
            ) VALUES (
                :entry_id, :source_table, :record_key, :field_path, :category, :folder_name, :file_stem_hint,
                :export_mode, :owner_scope, :primary_unit_id, :raw_jp, :decoded_jp, :source_sha256,
                :placeholders_json, :tags_json, :context_json, 'ACTIVE', :snapshot_id, :snapshot_id,
                :record_group_key, :field_order, :key_collapsed_sha
            )
            ON CONFLICT(entry_id) DO UPDATE SET
                category = excluded.category,
                folder_name = excluded.folder_name,
                file_stem_hint = excluded.file_stem_hint,
                export_mode = excluded.export_mode,
                owner_scope = excluded.owner_scope,
                primary_unit_id = excluded.primary_unit_id,
                raw_jp = excluded.raw_jp,
                decoded_jp = excluded.decoded_jp,
                source_sha256 = excluded.source_sha256,
                placeholders_json = excluded.placeholders_json,
                tags_json = excluded.tags_json,
                context_json = excluded.context_json,
                presence_status = 'ACTIVE',
                last_snapshot_id = excluded.last_snapshot_id,
                record_group_key = excluded.record_group_key,
                field_order = excluded.field_order,
                key_collapsed_sha = excluded.key_collapsed_sha
            """,
            [{**r, "snapshot_id": snapshot_id} for r in extracted_rows],
        )

        if stale_to_mark:
            conn.executemany(
                """INSERT INTO translation_history
                   (entry_id,source_sha256,en_text,status,origin,origin_ref,created_at)
                   SELECT entry_id,source_sha256,en_text,status,origin,origin_ref,?
                   FROM translations WHERE entry_id=? AND status='APPROVED'""",
                stale_to_mark,
            )
            conn.executemany(
                "UPDATE translations SET status = 'STALE', updated_at = ? WHERE entry_id = ?",
                stale_to_mark,
            )

        # Mark entries absent from this snapshot as REMOVED, NEVER mass-removing
        # entries from optional tables/columns skipped by Kyouka or absent in an older build.
        removed_ids = [
            (eid,)
            for eid, (src_tbl, fld_path, _sha, status) in prior_map.items()
            if eid not in seen_ids
            and status == "ACTIVE"
            and src_tbl not in preserved_optional_tables
            and (src_tbl, fld_path) not in preserved_optional_fields
        ]
        if removed_ids:
            conn.executemany(
                "UPDATE entries SET presence_status = 'REMOVED' WHERE entry_id = ?",
                removed_ids,
            )
            removed_entries = len(removed_ids)

        # Refresh entry_unit_links while keeping links for preserved optional tables/columns intact
        if not preserved_sorted and not preserved_fields_grouped:
            conn.execute("DELETE FROM entry_unit_links")
        else:
            clauses: list[str] = []
            sql_params: list[Any] = []
            if preserved_sorted:
                ph = ",".join("?" for _ in preserved_sorted)
                clauses.append(f"source_table IN ({ph})")
                sql_params.extend(preserved_sorted)
            for tbl_name, field_names in preserved_fields_grouped.items():
                fph = ",".join("?" for _ in field_names)
                clauses.append(f"(source_table = ? AND field_path IN ({fph}))")
                sql_params.append(tbl_name)
                sql_params.extend(field_names)
            where_preserved = " OR ".join(clauses)
            conn.execute(
                f"DELETE FROM entry_unit_links WHERE entry_id NOT IN "
                f"(SELECT entry_id FROM entries WHERE presence_status = 'ACTIVE' AND ({where_preserved}))",
                sql_params,
            )
        if extracted_links:
            conn.executemany(
                "INSERT OR IGNORE INTO entry_unit_links(entry_id, unit_id, relation_type) VALUES (?, ?, ?)",
                extracted_links,
            )

    quarantine_report_path = ""
    if reports_dir is not None and quarantined:
        quarantine_report_path = _write_quarantine_report(reports_dir, quarantined)

    naming_report_json_path = ""
    naming_report_md_path = ""
    if reports_dir is not None:
        j_p = reports_dir / "glossary_v4" / "units_resolve_report.json"
        m_p = reports_dir / "glossary_v4" / "units_resolve_report.md"
        if j_p.is_file():
            naming_report_json_path = str(j_p)
        if m_p.is_file():
            naming_report_md_path = str(m_p)

    return ExtractResult(
        snapshot_id=snapshot_id,
        game_version=game_version,
        db_sha256=db_sha,
        tables_processed=tables_processed,
        total_extracted=len(extracted_rows),
        new_entries=new_entries,
        unchanged_entries=unchanged_entries,
        changed_entries_marked_stale=changed_stale,
        removed_entries=removed_entries,
        unit_count=len(graph.units),
        quarantined_non_jp=len(quarantined),
        quarantine_report_path=quarantine_report_path,
        warnings=warnings,
        glossary_profile=active_profile,
        glossary_sha256=glossary.tree_sha256,
        resolved_units_sha256=resolved_snap.snapshot_sha256,
        naming_report_json_path=naming_report_json_path,
        naming_report_md_path=naming_report_md_path,
        naming_summary=naming_summary,
        preserved_optional_tables=preserved_sorted,
        preserved_optional_fields=preserved_fields_grouped,
    )
