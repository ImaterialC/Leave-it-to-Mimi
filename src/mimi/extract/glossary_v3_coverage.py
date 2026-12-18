"""Read-only MasterDB coverage validation for Canonical Glossary v3.

Consumes the validated immutable :class:`~mimi.extract.glossary_v3.GlossarySnapshot`
and isolated :class:`~mimi.extract.glossary_v3_display.GlossaryV3DisplayComposer` over
the strict read-only SQLite opener (``mode=ro&immutable=1``, ``PRAGMA query_only = ON``,
regular-file/header/sidecar checks) and shared graph-playability evidence from
:mod:`mimi.extract.relations`.

This module performs no workspace creation, migration, syncing, file writes, speaker/voice
inference, profile/background override checks, or extraction candidate generation.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from .glossary_v3 import GlossarySnapshot, load_glossary_v3
from .glossary_v3_display import (
    DisplayResolution,
    GlossaryV3DisplayComposer,
    normalize_display_key,
    split_display_name_jp,
)
from .readonly import (
    DatabaseSafetyError,
    load_kyouka_provenance,
    open_readonly_sqlite,
    sha256_file,
)
from .relations import collect_playable_evidence

_REQUIRED_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "unit_data": ("unit_id", "unit_name", "comment"),
    "unit_profile": ("unit_id", "guild"),
}
_OPTIONAL_EVIDENCE_TABLES: dict[str, tuple[str, ...]] = {
    "unit_comments": ("unit_id",),
    "room_unit_comments": ("unit_id",),
    "unit_background": ("unit_id",),
    "unit_skill_data": ("unit_id",),
}
_GUILD_SENTINELS = frozenset({"-", "\uff1f\uff1f\uff1f"})


def _index_active_guilds(
    snapshot: GlossarySnapshot,
) -> tuple[int, dict[str, tuple[int, ...]]]:
    """Index active guild JP primary names and aliases without mutating snapshot state."""
    by_surface: dict[str, list[int]] = {}
    active_count = 0
    for entry_id, entry in snapshot.entries_by_id.items():
        if entry["category"] != "guild" or entry.get("status", "active") != "active":
            continue
        active_count += 1
        surfaces = dict.fromkeys(
            s
            for raw in (entry["jp"], *entry.get("aliases_jp", ()))
            if (s := str(raw).strip())
        )
        for surface in surfaces:
            by_surface.setdefault(surface, []).append(entry_id)
    return active_count, {k: tuple(sorted(v)) for k, v in by_surface.items()}


def _snapshot_provenance(
    snapshot: GlossarySnapshot,
    *,
    glossary_path: Path,
    active_guild_count: int,
) -> dict[str, Any]:
    entries_total = len(snapshot.entries_by_id)
    active_entries = sum(
        1 for entry in snapshot.entries_by_id.values() if entry.get("status", "active") == "active"
    )
    return {
        "profile": snapshot.profile,
        "schema_version": snapshot.schema_version,
        "contract_revision": snapshot.contract_revision,
        "sha256": snapshot.sha256,
        "glossary_path": str(glossary_path),
        "updated_at": str(snapshot.data["meta"]["updated_at"]),
        "entries_total": entries_total,
        "active_entries": active_entries,
        "deprecated_entries": entries_total - active_entries,
        "character_display_keys": len(snapshot.characters_by_jp),
        "variant_display_keys": len(snapshot.variants_by_jp),
        "active_guilds": active_guild_count,
        "unit_overrides": len(snapshot.data.get("unit_overrides", {})),
        "non_playable_units": len(snapshot.data.get("non_playable_units", {})),
        "character_voices": len(snapshot.data.get("character_voices", ())),
    }


def _inspect_schema_evidence(conn: sqlite3.Connection) -> tuple[dict[str, Any], list[str]]:
    existing = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    missing_required = sorted(t for t in _REQUIRED_TABLE_COLUMNS if t not in existing)
    missing_optional = sorted(t for t in _OPTIONAL_EVIDENCE_TABLES if t not in existing)
    present_relevant = sorted(
        t for t in (*_REQUIRED_TABLE_COLUMNS, *_OPTIONAL_EVIDENCE_TABLES) if t in existing
    )

    missing_columns: dict[str, list[str]] = {}
    for table, required_cols in (*_REQUIRED_TABLE_COLUMNS.items(), *_OPTIONAL_EVIDENCE_TABLES.items()):
        if table not in existing:
            continue
        actual_cols = {
            str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        }
        absent = sorted(c for c in required_cols if c not in actual_cols)
        if absent:
            missing_columns[table] = absent

    errors: list[str] = []
    for table in missing_required:
        errors.append(f"Missing required MasterDB table: {table}")
    for table, cols in sorted(missing_columns.items()):
        errors.append(f"Table {table} missing required column(s): {', '.join(cols)}")

    return {
        "present_tables": present_relevant,
        "missing_required_tables": missing_required,
        "missing_optional_tables": missing_optional,
        "missing_columns": missing_columns,
    }, errors


def _format_unit_record(
    *,
    unit_id: int,
    unit_name_jp: str,
    is_playable: bool,
    playability_evidence: tuple[str, ...],
    resolution: DisplayResolution,
) -> dict[str, Any]:
    return {
        "unit_id": unit_id,
        "unit_name_jp": unit_name_jp,
        "is_playable": is_playable,
        "playability_evidence": list(playability_evidence),
        "resolved": resolution.resolved,
        "display_en": resolution.display_en,
        "file_stem": resolution.file_stem,
        "resolution_source": resolution.source,
        "stem_strategy": resolution.stem_strategy,
        "unresolved_reason": resolution.unresolved_reason,
        "base_en": resolution.base_en,
        "variant_en": resolution.variant_en,
        "matched_base_entry_ids": list(resolution.matched_base_entry_ids),
        "matched_variant_entry_ids": list(resolution.matched_variant_entry_ids),
        "display_ref_entry_id": resolution.display_ref_entry_id,
        "display_ref_variant_entry_id": resolution.display_ref_variant_entry_id,
    }


def validate_glossary_v3_against_db(
    *,
    glossary_path: Path,
    derived_db_path: Path,
) -> dict[str, Any]:
    """Validate an explicit v3 glossary snapshot against MasterDB strictly read-only."""
    snapshot = load_glossary_v3(glossary_path)
    composer = GlossaryV3DisplayComposer(snapshot)
    active_guild_count, guilds_by_surface = _index_active_guilds(snapshot)
    snapshot_meta = _snapshot_provenance(
        snapshot,
        glossary_path=glossary_path,
        active_guild_count=active_guild_count,
    )

    try:
        with open_readonly_sqlite(derived_db_path) as conn:
            db_sha256 = sha256_file(derived_db_path)
            game_version, _ = load_kyouka_provenance(derived_db_path)
            source_db_meta = {
                "derived_db_path": str(derived_db_path),
                "db_sha256": db_sha256,
                "game_version": game_version,
                "read_only_mode": "ro_immutable_query_only",
            }
            schema_evidence, schema_errors = _inspect_schema_evidence(conn)
            if schema_errors:
                return _build_report(
                    ok=False,
                    status="schema_incomplete",
                    snapshot=snapshot,
                    snapshot_meta=snapshot_meta,
                    source_db_meta=source_db_meta,
                    schema_evidence=schema_evidence,
                    schema_errors=schema_errors,
                )

            evidence = collect_playable_evidence(conn)

            resolved_playable_units: list[dict[str, Any]] = []
            unresolved_playable_units: list[dict[str, Any]] = []
            non_playable_units: list[dict[str, Any]] = []
            unresolved_non_playable_units: list[dict[str, Any]] = []
            playable_by_source: Counter[str] = Counter()
            non_playable_by_source: Counter[str] = Counter()

            observed_playable_variants: set[str] = set()
            resolved_playable_variants: dict[str, dict[str, Any]] = {}
            missing_playable_variants: set[str] = set()
            non_playable_unresolved_variants: set[str] = set()

            unit_data_total = 0
            unit_data_resolved = 0

            for row in conn.execute(
                "SELECT unit_id, unit_name, comment FROM unit_data ORDER BY unit_id"
            ):
                unit_data_total += 1
                raw_uid = row["unit_id"]
                if raw_uid is None or isinstance(raw_uid, bool):
                    schema_errors.append(f"Invalid unit_data.unit_id value: {raw_uid!r}")
                    continue
                try:
                    uid = int(raw_uid)
                except (TypeError, ValueError):
                    schema_errors.append(f"Non-integer unit_data.unit_id value: {raw_uid!r}")
                    continue
                if uid <= 0:
                    schema_errors.append(f"Non-positive unit_data.unit_id value: {uid}")
                    continue
                uname = str(row["unit_name"] or "").strip()
                has_comment = bool(str(row["comment"] or "").strip())
                ev_sources = evidence.evidence_sources(uid, has_comment=has_comment)
                is_playable = bool(ev_sources)

                resolution = composer.resolve_unit(uname, unit_id=uid)
                if resolution.resolved:
                    unit_data_resolved += 1

                rec = _format_unit_record(
                    unit_id=uid,
                    unit_name_jp=uname,
                    is_playable=is_playable,
                    playability_evidence=ev_sources,
                    resolution=resolution,
                )

                _base_jp, variant_jp, has_parens = split_display_name_jp(uname)
                norm_variant = normalize_display_key(variant_jp) if has_parens else ""

                if is_playable:
                    playable_by_source[resolution.source] += 1
                    if resolution.resolved:
                        resolved_playable_units.append(rec)
                    else:
                        unresolved_playable_units.append(rec)

                    if has_parens and resolution.source not in (
                        "unit_override",
                        "non_playable_unit",
                    ):
                        if norm_variant:
                            observed_playable_variants.add(norm_variant)
                            if resolution.variant_en is not None:
                                resolved_playable_variants[norm_variant] = {
                                    "variant_jp": norm_variant,
                                    "variant_en": resolution.variant_en,
                                    "matched_variant_entry_ids": list(
                                        resolution.matched_variant_entry_ids
                                    ),
                                }
                            else:
                                missing_playable_variants.add(norm_variant)
                else:
                    non_playable_by_source[resolution.source] += 1
                    non_playable_units.append(rec)
                    if not resolution.resolved:
                        unresolved_non_playable_units.append(rec)
                        if has_parens and norm_variant and resolution.variant_en is None:
                            non_playable_unresolved_variants.add(norm_variant)

            observed_guilds: set[str] = set()
            resolved_guilds: list[dict[str, Any]] = []
            missing_guilds: list[str] = []
            conflicting_guilds: list[dict[str, Any]] = []

            for row in conn.execute(
                "SELECT DISTINCT guild FROM unit_profile "
                "WHERE guild IS NOT NULL AND guild != '' ORDER BY guild"
            ):
                guild_jp = str(row["guild"]).strip()
                if not guild_jp or guild_jp in _GUILD_SENTINELS or guild_jp in observed_guilds:
                    continue
                observed_guilds.add(guild_jp)
                entry_ids = guilds_by_surface.get(guild_jp, ())
                if not entry_ids:
                    missing_guilds.append(guild_jp)
                    continue
                spellings = sorted({str(snapshot.entries_by_id[eid]["en"]) for eid in entry_ids})
                if len(spellings) != 1:
                    conflicting_guilds.append(
                        {
                            "guild_jp": guild_jp,
                            "entry_ids": list(entry_ids),
                            "conflicting_en": spellings,
                        }
                    )
                    continue
                resolved_guilds.append(
                    {
                        "guild_jp": guild_jp,
                        "en": spellings[0],
                        "entry_ids": list(entry_ids),
                    }
                )
    except sqlite3.DatabaseError as exc:
        raise DatabaseSafetyError(
            f"Corrupt or unreadable SQLite database {derived_db_path}: {exc}"
        ) from exc

    if unit_data_total == 0:
        schema_errors.append("MasterDB table unit_data contains zero rows")
    elif len(resolved_playable_units) + len(unresolved_playable_units) == 0:
        schema_errors.append(
            "No graph-playable units detected from MasterDB evidence "
            "(unit_profile / dialogue / unit_background / unit_skill_data+comment)"
        )

    if schema_errors:
        status = "schema_incomplete"
        ok = False
    elif (
        unresolved_playable_units
        or missing_playable_variants
        or missing_guilds
        or conflicting_guilds
    ):
        status = "coverage_incomplete"
        ok = False
    else:
        status = "ok"
        ok = True

    return _build_report(
        ok=ok,
        status=status,
        snapshot=snapshot,
        snapshot_meta=snapshot_meta,
        source_db_meta=source_db_meta,
        schema_evidence=schema_evidence,
        schema_errors=schema_errors,
        unit_data_total=unit_data_total,
        unit_data_resolved=unit_data_resolved,
        resolved_playable_units=resolved_playable_units,
        unresolved_playable_units=unresolved_playable_units,
        playable_by_source=dict(sorted(playable_by_source.items())),
        non_playable_units=non_playable_units,
        unresolved_non_playable_units=unresolved_non_playable_units,
        non_playable_by_source=dict(sorted(non_playable_by_source.items())),
        observed_playable_variants_count=len(observed_playable_variants),
        resolved_variants=[
            resolved_playable_variants[k] for k in sorted(resolved_playable_variants)
        ],
        missing_variants=sorted(missing_playable_variants),
        non_playable_unresolved_variants=sorted(non_playable_unresolved_variants),
        observed_guilds_count=len(observed_guilds),
        resolved_guilds=resolved_guilds,
        missing_guilds=sorted(missing_guilds),
        conflicting_guilds=conflicting_guilds,
    )


def _build_report(
    *,
    ok: bool,
    status: str,
    snapshot: GlossarySnapshot,
    snapshot_meta: dict[str, Any],
    source_db_meta: dict[str, Any],
    schema_evidence: dict[str, Any],
    schema_errors: list[str],
    unit_data_total: int = 0,
    unit_data_resolved: int = 0,
    resolved_playable_units: list[dict[str, Any]] | None = None,
    unresolved_playable_units: list[dict[str, Any]] | None = None,
    playable_by_source: dict[str, int] | None = None,
    non_playable_units: list[dict[str, Any]] | None = None,
    unresolved_non_playable_units: list[dict[str, Any]] | None = None,
    non_playable_by_source: dict[str, int] | None = None,
    observed_playable_variants_count: int = 0,
    resolved_variants: list[dict[str, Any]] | None = None,
    missing_variants: list[str] | None = None,
    non_playable_unresolved_variants: list[str] | None = None,
    observed_guilds_count: int = 0,
    resolved_guilds: list[dict[str, Any]] | None = None,
    missing_guilds: list[str] | None = None,
    conflicting_guilds: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    res_play = resolved_playable_units or []
    unres_play = unresolved_playable_units or []
    non_play = non_playable_units or []
    unres_non_play = unresolved_non_playable_units or []
    res_vars = resolved_variants or []
    miss_vars = missing_variants or []
    non_play_vars = non_playable_unresolved_variants or []
    res_guilds = resolved_guilds or []
    miss_guilds = missing_guilds or []
    conf_guilds = conflicting_guilds or []

    playable_total = len(res_play) + len(unres_play)
    non_playable_total = len(non_play)
    non_playable_resolved = non_playable_total - len(unres_non_play)

    return {
        "ok": ok,
        "status": status,
        "scope": "read_only_masterdb_coverage_only",
        "profile": snapshot.profile,
        "schema_version": snapshot.schema_version,
        "contract_revision": snapshot.contract_revision,
        "snapshot": snapshot_meta,
        "source_db": source_db_meta,
        "schema_evidence": schema_evidence,
        "schema_errors": list(schema_errors),
        "counts": {
            "unit_data_total": unit_data_total,
            "unit_data_resolved": unit_data_resolved,
            "unit_data_unresolved": unit_data_total - unit_data_resolved,
            "playable_units_total": playable_total,
            "playable_units_resolved": len(res_play),
            "playable_units_unresolved": len(unres_play),
            "playable_by_source": playable_by_source or {},
            "non_playable_units_total": non_playable_total,
            "non_playable_units_resolved": non_playable_resolved,
            "non_playable_units_unresolved": len(unres_non_play),
            "non_playable_by_source": non_playable_by_source or {},
            "applicable_variants_total": observed_playable_variants_count,
            "applicable_variants_resolved": len(res_vars),
            "applicable_variants_missing": len(miss_vars),
            "guilds_total": observed_guilds_count,
            "guilds_resolved": len(res_guilds),
            "guilds_missing": len(miss_guilds),
            "guilds_conflicting": len(conf_guilds),
        },
        "unresolved_playable_units": unres_play,
        "resolved_playable_units": res_play,
        "non_playable_units": non_play,
        "unresolved_non_playable_units": unres_non_play,
        "missing_variants": miss_vars,
        "resolved_variants": res_vars,
        "non_playable_unresolved_variants": non_play_vars,
        "missing_guilds": miss_guilds,
        "conflicting_guilds": conf_guilds,
        "resolved_guilds": res_guilds,
    }
