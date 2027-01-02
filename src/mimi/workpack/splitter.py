"""Context-aware, snapshot-bound Glossary v4 workpack splitter."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from mimi.config import NewlineStripConfig, SplitConfig
from mimi.db.readonly_snapshot import WorkspaceSnapshotInfo, require_workspace_snapshot_profile
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.text_utils import sanitize_filename, sha256_text
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, GlossaryV4Error
from mimi.glossary.contexts import resolve_entry_context
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.progress import ProgressReporter, get_progress
from mimi.xuat.lookup_forms import effective_ksha
from mimi.xuat.patterns import (
    compute_pattern_known_literal_shas,
    load_pattern_rules,
    preflight_pattern_rules,
)

from .binding import (
    BINDING_SCHEMA_VERSION,
    LinkedTargetBinding,
    WorkpackBindingRecord,
    allocate_generation_id,
    compute_binding_sha256,
    compute_prior_en_sha256,
    current_matcher_version,
    format_workpack_id,
    is_protected_translation,
    save_latest_generation_meta,
    save_workpack_binding,
)
from .materialize import (
    MaterializationContext,
    _intact,
    apply_shared_translations,
    parse_v4_name_entry_meta,
    rejected_generated,
    shared_translations,
)

_BACKTICK_RUN_RE = re.compile(r"`+")
_UNIT_CATEGORY_PRIORITY: dict[str, int] = {
    "Character": 0,
    "Skills": 1,
    "UniqueEquipment": 2,
    "HomeScreen": 3,
    "GuildHouse": 4,
}
_LOW_PRIORITY_CATEGORIES: frozenset[str] = frozenset({"Minigames", "Minigames_Quiz"})


@dataclass(slots=True)
class SplitResult:
    workpacks_created: int
    entries_packed: int
    manifest_path: str
    workpack_ids: list[str] = field(default_factory=list)
    skipped_skill_action_regex: int = 0
    warnings: list[str] = field(default_factory=list)
    generation_id: str = ""
    glossary_profile: str = GLOSSARY_PROFILE_V4
    snapshot_id: int | None = None
    glossary_sha256: str = ""
    skipped_reserved_name_entries: int = 0
    skipped_protected_entries: int = 0
    deferred: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "workpacks_created": self.workpacks_created,
            "entries_packed": self.entries_packed,
            "manifest_path": self.manifest_path,
            "workpack_ids": self.workpack_ids,
            "skipped_skill_action_regex": self.skipped_skill_action_regex,
            "warnings": self.warnings,
            "generation_id": self.generation_id,
            "glossary_profile": self.glossary_profile,
            "snapshot_id": self.snapshot_id,
            "glossary_sha256": self.glossary_sha256,
            "skipped_reserved_name_entries": self.skipped_reserved_name_entries,
            "skipped_protected_entries": self.skipped_protected_entries,
            "deferred": self.deferred,
        }


def _validate_positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _fenced_json_block(obj: Any) -> list[str]:
    raw_json = json.dumps(obj, ensure_ascii=False, indent=2)
    safe_json = raw_json.replace("`", "\\u0060")
    longest_run = max((len(m.group(0)) for m in _BACKTICK_RUN_RE.finditer(safe_json)), default=0)
    fence = "`" * max(3, longest_run + 1)
    return [f"{fence}json", safe_json, fence]


def _extract_prior_validation_errors(row: dict[str, Any]) -> list[str]:
    raw = row.get("prior_validation")
    if not raw:
        return []
    try:
        doc = json.loads(str(raw))
    except ValueError:
        return []
    if not isinstance(doc, dict):
        return []
    out: list[str] = []
    for err in doc.get("errors", ()):
        if isinstance(err, dict) and err.get("message"):
            out.append(str(err["message"]))
    for flg in doc.get("v4_flags", ()):
        if isinstance(flg, str) and flg:
            out.append(flg)
    return out


def _group_sort_key(rgk: str) -> tuple[int, str]:
    parts = rgk.split("|", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return (int(parts[1]), rgk)
    return (0, rgk)


def _scene_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """Order unit_comments / room_unit_comments by (use_type/trigger, time, id) so scene headers hoist."""
    tbl = str(row.get("source_table") or "")
    try:
        ctx = json.loads(str(row.get("context_json") or "{}"))
    except ValueError:
        ctx = {}
    if not isinstance(ctx, dict):
        ctx = {}
    if tbl == "unit_comments":
        return (int(ctx.get("use_type") or 0), int(ctx.get("id") or 0), str(row["entry_id"]))
    if tbl == "room_unit_comments":
        return (
            int(ctx.get("trigger") or 0),
            int(ctx.get("time") or 0),
            int(ctx.get("voice_id") or 0),
            str(row["entry_id"]),
        )
    return (int(row.get("field_order") or 0), str(row["entry_id"]))


def _resolved_dialogue_speaker(
    row: dict[str, Any],
    resolved_units: dict[str, Any],
) -> int | None:
    tbl = str(row.get("source_table") or "")
    fld = str(row.get("field_path") or "")
    if fld != "description" or tbl not in ("unit_comments", "room_unit_comments"):
        return None
    try:
        ctx = json.loads(str(row.get("context_json") or "{}"))
    except ValueError:
        return None
    if not isinstance(ctx, dict):
        return None
    uid = ctx.get("unit_id")
    if type(uid) is not int or uid <= 0:
        return None
    if tbl == "unit_comments":
        tid = ctx.get("target_unit_id")
        if type(tid) is int and tid > 0:
            member = resolved_units.get("comment_members", {}).get(str(uid), {}).get(str(tid))
            if member is not None:
                return int(member)
    info = resolved_units.get("units", {}).get(str(uid), {})
    owner = info.get("owner")
    if owner is None and not info:
        owner = resolved_units.get("comment_sources", {}).get(str(uid))
    return int(owner) if owner is not None else None


def _sanitize_v4_entry_context(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in ctx.items()
        if k not in ("glossary_v4_name", "glossary_v3_name", "voice_summary", "speaker_profile")
    }


def _skill_name_hints(store: WorkspaceStore, rows: list[dict[str, Any]]) -> dict[str, str]:
    """Find the closest translated lower rank once per split, across skill records."""
    upgrades = {
        row["decoded_jp"]
        for row in rows
        if row["source_table"] == "skill_data" and row["field_path"] == "name"
        and re.search(r"[^+]\+{1,2}\Z", row["decoded_jp"])
    }
    if not upgrades:
        return {}

    names = {
        row["decoded_jp"]: row["en"]
        for row in store.conn.execute(
            """
            SELECT e.decoded_jp, MIN(TRIM(t.en_text)) AS en
            FROM entries e JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE' AND e.source_table = 'skill_data' AND e.field_path = 'name'
              AND t.source_sha256 = e.source_sha256
              AND t.status IN ('SEEDED', 'DRAFT', 'REVIEWED', 'APPROVED')
              AND TRIM(t.en_text) != ''
            GROUP BY e.decoded_jp
            HAVING COUNT(DISTINCT TRIM(t.en_text)) = 1
            """
        )
    }
    hints = {}
    for jp in upgrades:
        hint = names.get(jp[:-1]) or names.get(jp.rstrip("+"))
        if hint:
            hints[jp] = hint
    return hints


def _build_linked_binding(
    raw_row: dict[str, Any],
    *,
    glossary_context: str,
    reserved_from_llm_workpack: bool = False,
) -> dict[str, Any]:
    last_sid = raw_row.get("last_snapshot_id")
    return LinkedTargetBinding(
        entry_id=str(raw_row["entry_id"]),
        source_sha256=str(raw_row["source_sha256"]),
        prior_en_sha256=compute_prior_en_sha256(raw_row.get("prior_en")),
        prior_status=str(raw_row.get("tl_status") or "UNTRANSLATED"),
        prior_origin=str(raw_row.get("prior_origin") or ""),
        context_sha256=sha256_text(str(raw_row["context_json"])),
        last_snapshot_id=int(last_sid) if type(last_sid) is int else None,
        glossary_context=glossary_context,
        reserved_from_llm_workpack=reserved_from_llm_workpack,
    ).to_dict()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_write_text(target: Path, content: str) -> None:
    _atomic_write_bytes(target, content.encode("utf-8"))


def _publish_verified(target: Path, content: str) -> None:
    _atomic_write_text(target, content)
    if target.read_bytes() != content.encode("utf-8"):
        raise OSError(f"Workpack artifact verification failed: {target}")


@contextmanager
def _generation_transaction(store: WorkspaceStore, manifest_path: Path):
    """Keep the previous discovery manifest recoverable through SQLite commit."""
    published = None
    try:
        with store.transaction() as conn:
            previous = manifest_path.read_bytes() if manifest_path.exists() else None

            def restore() -> None:
                if previous is None:
                    manifest_path.unlink(missing_ok=True)
                else:
                    _atomic_write_bytes(manifest_path, previous)

            def publish(content: str) -> None:
                nonlocal published
                try:
                    _publish_verified(manifest_path, content)
                except BaseException:
                    # Still holding BEGIN IMMEDIATE, including on bad readback.
                    restore()
                    raise
                published = content.encode("utf-8")

            yield conn, publish
    except BaseException:
        # SQLite has released the writer lock. Preserve any newer publication.
        if published is not None and manifest_path.exists() and manifest_path.read_bytes() == published:
            restore()
        raise


def build_pack_binding_payload(
    snapshot_binding: dict[str, Any],
    *,
    category: str,
    unit_id: int | None,
    owner_scope: str,
    batch_index: int,
    speaker_profile: Any,
    relevant_glossary: list[dict[str, Any]],
    packed_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the canonical payload shared by splitting and dispatch verification."""
    fields = (
        "entry_id",
        "source_table",
        "record_key",
        "field_path",
        "jp",
        "source_sha256",
        "placeholders",
        "tags",
        "context",
        "prior_en",
        "validation_errors",
    )
    return {
        **snapshot_binding,
        "category": category,
        "unit_id": unit_id,
        "owner_scope": owner_scope,
        "batch_index": batch_index,
        "speaker_profile": speaker_profile,
        "relevant_glossary": relevant_glossary,
        "entries": [
            {**{key: entry[key] for key in fields}, "linked_entries": entry["_linked_entries"]}
            for entry in packed_entries
        ],
    }


def _render_v4_prompt_md(workpack: dict[str, Any]) -> str:
    wp_id = workpack["workpack_id"]
    binding_sha = workpack["binding_sha256"]
    cat = workpack["category"]
    entries = workpack["entries"]
    lines: list[str] = [
        f"# Glossary v4 Workpack: `{wp_id}`",
        "",
        f"- **Profile:** `{GLOSSARY_PROFILE_V4}` (Contract Rev {CONTRACT_REVISION_V4})",
        f"- **Binding SHA-256:** `{binding_sha}`",
        f"- **Category:** `{cat}` | **Entries:** {len(entries)}",
        "",
        "## Rules",
        "1. Translate Japanese into natural Fan-TL English for *Princess Connect! Re:Dive*.",
        "2. Preserve all placeholders, rich-text tags, honorifics, and meaningful line breaks.",
        "3. Return one UTF-8 JSON object with exact `workpack_id`, `binding_sha256`, and `translations`.",
        "",
        "## Entries",
        *_fenced_json_block(
            [
                {
                    "entry_id": e["entry_id"],
                    "field": f"{e['source_table']}.{e['field_path']}",
                    "jp": e["jp"],
                }
                for e in entries
            ]
        ),
        "",
    ]
    return "\n".join(lines)


def _defer_derivatives(
    batches: list[dict[str, Any]], eligible_rows: list[dict[str, Any]], owners: MaterializationContext | None = None,
) -> int:
    from .deterministic_rules import match_literal

    # Only selected, direct bases can unlock a derivative. A deduplicated
    # representative may carry the required field in a linked binding.
    by_id = {str(row["entry_id"]): row for row in eligible_rows}
    direct = defaultdict(set)
    dependencies = {}
    for batch in batches:
        for item in batch["packed_entries"]:
            eid = item["entry_id"]
            jp = item["jp"].strip()
            field = f"{item['source_table']}.{item['field_path']}"
            if owners is not None:
                # Only defer a fresh whole group. A failed base, retry, excluded owner
                # or different field dependency goes through ordinary translation.
                linked = {link["entry_id"] for link in item["_linked_entries"]}
                row = owners.by_id[eid]
                if (row["export_key"] in owners.expanded or any(
                    peer["entry_id"] not in linked or peer["tl_status"] is not None
                    or peer["decoded_jp"].strip() != jp or owners.meta[peer["entry_id"]]
                    for peer in owners.siblings(row)
                )):
                    continue
            rule = match_literal(field, jp, lexicon=owners.lexicon if owners else None)
            if rule is None:
                direct[jp, None].add(eid)
                direct[jp, field].add(eid)
                if field == "quest_area_data.area_name":
                    direct[jp, item["record_key"]].add(eid)
                for link in item["_linked_entries"]:
                    row = by_id[link["entry_id"]]
                    if row["decoded_jp"].strip() != jp:
                        continue
                    source = f"{row['source_table']}.{row['field_path']}"
                    if source == "bsm_parts.name":
                        direct[jp, source].add(eid)
                    elif source == "quest_area_data.area_name":
                        direct[jp, row["record_key"]].add(eid)
            elif rule.base and not rule.unit:
                if owners and any(
                    (peer["source_table"], peer["field_path"]) != (item["source_table"], item["field_path"])
                    or (item["source_table"] == "quest_data" and peer["record_key"] != item["record_key"])
                    for peer in owners.siblings(owners.by_id[eid])
                ):
                    continue
                if item["source_table"] == "quest_data":
                    key = re.fullmatch(r"quest_id=([0-9]+)", item["record_key"])
                    stage = re.fullmatch(r"(.+) ([0-9]+)-[0-9]+", jp)
                    if key and stage:
                        dependencies[eid] = (f"{stage[2]}.{rule.base}", f"area_id={int(key[1]) // 1000}")
                else:
                    scope = "bsm_parts.name" if item["source_table"] == "bsm_parts_bonus" else None
                    dependencies[eid] = (rule.base, scope)
    deferred = {eid for eid, key in dependencies.items() if len(direct[key]) == 1}
    for batch in batches:
        batch["packed_entries"] = [e for e in batch["packed_entries"] if e["entry_id"] not in deferred]
    batches[:] = [b for b in batches if b["packed_entries"]]
    return len(deferred)


@dataclass(slots=True)
class WorkpackPlan:
    batches: list[dict[str, Any]]
    snapshot: WorkspaceSnapshotInfo
    statuses: list[str]
    warnings: list[str]
    skipped_skill_action_regex: int
    skipped_reserved_name_entries: int
    skipped_protected_entries: int
    deferred: int
    matcher_version: str
    shared_updates: dict
    data_version: int


def plan_workpacks(
    *,
    store: WorkspaceStore,
    glossary: ActiveGlossaryV4,
    split_config: SplitConfig,
    newline_strip: NewlineStripConfig | None = None,
    statuses: list[str] | None = None,
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    limit: int | None = None,
    pattern_rules_path: Path | None = None,
    include_skill_action_regex: bool = False,
    include_skill_action_literals: bool = False,
    fail_on_v2_term_overflow: bool = False,
    exclude_mimi_done: bool = False,
    unit_first: bool = False,
    priority_unit_ids: Sequence[int] | None = None,
    soft_entry_limit: int | None = None,
    dispatch_limit: int | None = None,
    entry_ids: Sequence[str] | None = None,
    include_isolated: bool = False,
) -> WorkpackPlan:
    """Select, group and defer entries without allocating a generation or writing packs."""
    if not isinstance(glossary, ActiveGlossaryV4):
        raise TypeError(f"glossary must be ActiveGlossaryV4, got {type(glossary).__name__}")
    if glossary.resolved_units is None:
        raise GlossaryV4Error("ActiveGlossaryV4.resolved_units is required for split_workpacks")

    _validate_positive_int(split_config.max_entries_per_batch, "split_config.max_entries_per_batch")
    _validate_positive_int(split_config.max_jp_chars_per_batch, "split_config.max_jp_chars_per_batch")
    _validate_positive_int(split_config.max_terms_per_batch, "split_config.max_terms_per_batch")
    if limit is not None:
        _validate_positive_int(limit, "limit")
    if soft_entry_limit is not None:
        _validate_positive_int(soft_entry_limit, "soft_entry_limit")

    snap_info = require_workspace_snapshot_profile(
        store,
        expected_profile=GLOSSARY_PROFILE_V4,
        operation="split_workpacks",
        expected_glossary_sha256=glossary.tree_sha256,
        require_snapshot=True,
    )
    assert snap_info is not None
    resolved_raw = glossary.resolved_units.to_raw_dict()

    target_statuses = [s.upper() for s in (statuses or ["UNTRANSLATED", "STALE", "FLAGGED"])]
    nl = newline_strip or NewlineStripConfig()
    owners = MaterializationContext(store, newline_strip=nl, glossary=glossary)
    rejected = rejected_generated(owners)
    retry = {eid for eid in rejected if _intact(owners.by_id[eid])}
    query_statuses = list(target_statuses)
    if retry and "STALE" in target_statuses and "REVIEWED" not in target_statuses:
        query_statuses.append("REVIEWED")
    st_ph = ",".join("?" for _ in query_statuses)
    sa_lit_filter = (
        ""
        if include_skill_action_literals
        else (
            "AND NOT (e.source_table = 'skill_action' "
            "AND e.field_path IN ('description', 'level_up_disp') "
            "AND e.export_mode != 'skill_action_regex')"
        )
    )
    sql = f"""
        SELECT
            e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
            e.export_mode, e.owner_scope, e.primary_unit_id, e.decoded_jp, e.source_sha256,
            e.placeholders_json, e.tags_json, e.context_json,
            e.record_group_key, e.field_order, e.key_collapsed_sha,
            e.last_snapshot_id,
            COALESCE(t.status, 'UNTRANSLATED') AS tl_status,
            t.en_text AS prior_en,
            COALESCE(t.origin, '') AS prior_origin,
            COALESCE(t.source_sha256, '') AS prior_source_sha256,
            t.validation_json AS prior_validation
        FROM entries e
        LEFT JOIN translations t ON t.entry_id = e.entry_id
        WHERE e.presence_status = 'ACTIVE'
          AND COALESCE(t.status, 'UNTRANSLATED') IN ({st_ph})
          {sa_lit_filter}
    """
    params: list[Any] = list(query_statuses)
    if categories:
        cat_ph = ",".join("?" for _ in categories)
        sql += f" AND e.category IN ({cat_ph})"
        params.extend(categories)
    if unit_ids:
        uid_ph = ",".join("?" for _ in unit_ids)
        sql += f" AND e.primary_unit_id IN ({uid_ph})"
        params.extend(unit_ids)
    sql += " ORDER BY e.category, e.primary_unit_id, e.record_group_key, e.field_order, e.entry_id"

    rows = [dict(r) for r in store.conn.execute(sql, params)
            if r["tl_status"] in target_statuses or r["entry_id"] in retry]
    from mimi.ops.isolation import isolated_entries

    excluded = set() if include_isolated else isolated_entries(store.conn)
    selected = set(entry_ids) if entry_ids is not None else None
    rows = [r for r in rows if r["entry_id"] not in excluded
            and (selected is None or r["entry_id"] in selected)]
    preserved_optional = set(snap_info.preserved_optional_tables)
    preserved_optional_fields = set(snap_info.preserved_optional_fields)
    skipped_preserved_entries = 0
    fresh_rows: list[dict[str, Any]] = []
    for r in rows:
        src_tbl = str(r["source_table"])
        fld_path = str(r["field_path"])
        if src_tbl in preserved_optional or (src_tbl, fld_path) in preserved_optional_fields:
            skipped_preserved_entries += 1
            continue
        last_sid = r.get("last_snapshot_id")
        if type(last_sid) is not int or last_sid != snap_info.snapshot_id:
            raise GlossaryV4Error(
                f"entry[{r['entry_id']}].last_snapshot_id={last_sid!r} "
                f"!= active snapshot_id={snap_info.snapshot_id}",
                code="snapshot_mismatch",
            )
        fresh_rows.append(r)
    rows = fresh_rows

    warnings: list[str] = []
    if rejected:
        warnings.append(f"Unverified deterministic translations: {len(rejected)}. "
                        f"{len(retry)} unchanged machine outputs eligible for stale retry.")
    if skipped_preserved_entries > 0:
        if preserved_optional and preserved_optional_fields:
            preserved_desc = (
                "optional table(s)/column(s): "
                + ", ".join(
                    [
                        *sorted(preserved_optional),
                        *(f"{tbl}.{fld}" for tbl, fld in sorted(preserved_optional_fields)),
                    ]
                )
            )
        elif preserved_optional_fields:
            preserved_desc = (
                "optional column(s): "
                + ", ".join(f"{tbl}.{fld}" for tbl, fld in sorted(preserved_optional_fields))
            )
        else:
            preserved_desc = f"optional table(s): {', '.join(sorted(preserved_optional))}"
        warnings.append(
            f"Skipped {skipped_preserved_entries} entry/entries from preserved Kyouka-skipped "
            f"{preserved_desc}."
        )
    eligible_rows: list[dict[str, Any]] = []
    skipped_protected_entries = 0
    skipped_reserved_name_entries = 0
    for r in rows:
        tl_st = str(r.get("tl_status") or "")
        tl_or = str(r.get("prior_origin") or "")
        prior_src_sha = str(r.get("prior_source_sha256") or "")
        live_src_sha = str(r["source_sha256"])
        if tl_st == "APPROVED" or tl_or in ("human", "mimi_repair") or is_protected_translation(
            tl_st,
            tl_or,
            source_sha256=prior_src_sha,
            entry_source_sha256=live_src_sha,
        ):
            skipped_protected_entries += 1
            continue
        if (
            exclude_mimi_done
            and r["entry_id"] not in retry
            and tl_st in ("REVIEWED", "APPROVED")
            and tl_or not in ("seed", "")
            and prior_src_sha == live_src_sha
            and bool(str(r.get("prior_en") or "").strip())
        ):
            continue
        v4_name_meta = parse_v4_name_entry_meta(r)
        if v4_name_meta is not None and v4_name_meta.reserved_from_llm_workpack:
            skipped_reserved_name_entries += 1
            continue
        eligible_rows.append(r)

    if skipped_protected_entries > 0:
        warnings.append(f"Skipped {skipped_protected_entries} protected (APPROVED/human) entry/entries.")

    updates = {} if include_isolated else dict(shared_translations(
        store, owners, glossary, (r["entry_id"] for r in eligible_rows), excluded | rejected,
    ))
    if updates:
        eligible_rows = [r for r in eligible_rows if r["entry_id"] not in updates]
        warnings.append(f"Reusing {len(updates)} validated shared translations.")
    covered_ids: set[str] = set()
    rules = load_pattern_rules(pattern_rules_path)
    if rules:
        known_shas = compute_pattern_known_literal_shas(
            store.conn,
            allowed_statuses=("REVIEWED", "APPROVED"), newline_strip=nl,
        )
        pf = preflight_pattern_rules(store=store, rules=rules, known_literal_shas=known_shas, newline_strip=nl)
        warnings.extend(pf.warnings)
        covered_ids = set(pf.covered_entry_ids.keys())

    unit_rows = {int(r["unit_id"]): dict(r) for r in store.conn.execute("SELECT * FROM units").fetchall()}

    # Speaker-safe deduplication: detect any ksha spanning >= 2 distinct resolved speakers.
    speakers_by_ksha: dict[str, set[int]] = defaultdict(set)
    for r in eligible_rows:
        if str(r["entry_id"]) in covered_ids:
            continue
        ksha = effective_ksha(r, nl)
        spk = _resolved_dialogue_speaker(r, resolved_raw)
        if spk is not None:
            speakers_by_ksha[ksha].add(spk)

    skipped_skill_action_regex = 0
    dedup_map: dict[tuple[str, str], dict[str, Any]] = {}
    dedup_rows: list[dict[str, Any]] = []
    for r in eligible_rows:
        if str(r["entry_id"]) in covered_ids:
            continue
        exp_mode = str(r.get("export_mode", "literal"))
        is_sa_rx = exp_mode == "skill_action_regex"
        if is_sa_rx:
            if not include_skill_action_regex:
                skipped_skill_action_regex += 1
                continue
            canon = ("skill_action_regex", str(r["decoded_jp"]))
        elif exp_mode == "template_regex":
            canon = (exp_mode, str(r["decoded_jp"]))
        else:
            ksha = effective_ksha(r, nl)
            canon = ("literal", ksha)
        gctx = resolve_entry_context(str(r["source_table"]), str(r["field_path"]), str(r["category"]))
        link_obj = _build_linked_binding(r, glossary_context=gctx, reserved_from_llm_workpack=False)
        if canon in dedup_map:
            dedup_map[canon]["_linked_entries"].append(link_obj)
        else:
            r["_linked_entries"] = [link_obj]
            r["_multi_speaker_shared"] = len(speakers_by_ksha.get(canon[1], ())) > 1
            dedup_map[canon] = r
            dedup_rows.append(r)

    if not include_skill_action_regex and skipped_skill_action_regex > 0:
        warnings.append(
            f"Skipped {skipped_skill_action_regex} skill_action_regex entry/entries (disabled by default)."
        )

    skill_hints = _skill_name_hints(store, dedup_rows)
    rg_keys = {str(r["record_group_key"]) for r in dedup_rows if r.get("record_group_key")}
    sibling_en_by_group: dict[str, dict[str, str]] = defaultdict(dict)
    if rg_keys:
        for r in store.conn.execute(
            """
            SELECT e.record_group_key, e.field_path, t.en_text
            FROM entries e
            JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
              AND t.status IN ('SEEDED', 'DRAFT', 'REVIEWED', 'APPROVED')
              AND e.record_group_key != ''
            """
        ).fetchall():
            rgk = str(r["record_group_key"])
            if rgk in rg_keys and str(r["en_text"]).strip():
                sibling_en_by_group[rgk][str(r["field_path"])] = str(r["en_text"]).strip()

    bundles_by_group: dict[tuple[str, int | None, str], dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for r in dedup_rows:
        uid = int(r["primary_unit_id"]) if r["primary_unit_id"] is not None else None
        grp_label = unit_rows[uid]["file_stem"] if uid is not None and uid in unit_rows else str(r["category"])
        rgk = str(r.get("record_group_key") or f"{r['source_table']}|{r['record_key']}")
        bundles_by_group[(str(r["category"]), uid, grp_label)][rgk].append(r)

    prio_units = set(priority_unit_ids or ())

    def _group_bucket_sort_key(grp_key: tuple[str, int | None, str]) -> tuple[Any, ...]:
        cat, uid, grp_label = grp_key
        low_prio = 1 if cat in _LOW_PRIORITY_CATEGORIES else 0
        if not unit_first:
            return (low_prio, cat, grp_label)
        if uid is not None:
            return (
                0,
                0 if uid in prio_units else 1,
                uid,
                _UNIT_CATEGORY_PRIORITY.get(cat, 50),
                cat,
                grp_label,
            )
        return (2 if low_prio else 1, 0, 0, 0, cat, grp_label)

    all_groups: list[tuple[tuple[str, int | None, str], list[list[dict[str, Any]]]]] = []
    for grp_key in sorted(bundles_by_group.keys(), key=_group_bucket_sort_key):
        rg_dict = bundles_by_group[grp_key]
        sorted_bundles = [
            sorted(rg_dict[rgk], key=_scene_sort_key)
            for rgk in sorted(rg_dict.keys(), key=_group_sort_key)
        ]
        if sorted_bundles:
            # For unit_comments / room_unit_comments, order bundles by scene cue for clean hoisting.
            if grp_key[0] in ("HomeScreen", "GuildHouse"):
                sorted_bundles.sort(key=lambda b: _scene_sort_key(b[0]))
            all_groups.append((grp_key, sorted_bundles))

    ordered_groups: list[tuple[tuple[str, int | None, str], list[list[dict[str, Any]]]]] = []
    if soft_entry_limit is not None and unit_first:
        blocks: list[
            tuple[
                int | None,
                list[tuple[tuple[str, int | None, str], list[list[dict[str, Any]]]]],
                int,
            ]
        ] = []
        for grp_key, sorted_bundles in all_groups:
            uid = grp_key[1]
            grp_total = sum(len(b) for b in sorted_bundles)
            if uid is not None and blocks and blocks[-1][0] == uid:
                prev_uid, prev_list, prev_tot = blocks[-1]
                blocks[-1] = (prev_uid, [*prev_list, (grp_key, sorted_bundles)], prev_tot + grp_total)
            else:
                blocks.append((uid, [(grp_key, sorted_bundles)], grp_total))
        picked = 0
        for uid, block_groups, block_total in blocks:
            if uid is not None:
                if picked == 0:
                    if limit is None or block_total <= limit:
                        ordered_groups.extend(block_groups)
                        picked += block_total
                    else:
                        rem = limit
                        for grp_key, sorted_bundles in block_groups:
                            chosen_b: list[list[dict[str, Any]]] = []
                            for bundle in sorted_bundles:
                                if rem <= 0:
                                    break
                                if len(bundle) > rem and (chosen_b or ordered_groups):
                                    rem = 0
                                    break
                                rem -= len(bundle)
                                picked += len(bundle)
                                chosen_b.append(bundle)
                            if chosen_b:
                                ordered_groups.append((grp_key, chosen_b))
                            if rem <= 0:
                                break
                        break
                elif picked >= soft_entry_limit:
                    break
                elif limit is None or picked + block_total <= limit:
                    ordered_groups.extend(block_groups)
                    picked += block_total
                else:
                    break
            else:
                stopped = False
                for grp_key, sorted_bundles in block_groups:
                    chosen_b = []
                    for bundle in sorted_bundles:
                        if picked > 0 and picked >= soft_entry_limit:
                            stopped = True
                            break
                        if limit is not None and picked + len(bundle) > limit and (chosen_b or ordered_groups):
                            stopped = True
                            break
                        chosen_b.append(bundle)
                        picked += len(bundle)
                    if chosen_b:
                        ordered_groups.append((grp_key, chosen_b))
                    if stopped:
                        break
                if stopped:
                    break
    else:
        remaining: int | None = limit
        for grp_key, sorted_bundles in all_groups:
            chosen_b = []
            for bundle in sorted_bundles:
                if remaining is not None:
                    if remaining <= 0:
                        break
                    if len(bundle) > remaining and (chosen_b or ordered_groups):
                        remaining = 0
                        break
                    remaining -= len(bundle)
                chosen_b.append(bundle)
            if chosen_b:
                ordered_groups.append((grp_key, chosen_b))
            if remaining is not None and remaining <= 0:
                break

    planned_batches: list[dict[str, Any]] = []
    for (cat, uid, grp_label), bundles in ordered_groups:
        chunks: list[list[dict[str, Any]]] = []
        cur_chunk: list[dict[str, Any]] = []
        cur_chars = 0
        for bundle in bundles:
            b_len = len(bundle)
            b_chars = sum(len(str(it["decoded_jp"])) for it in bundle)
            if cur_chunk and (
                len(cur_chunk) + b_len > split_config.max_entries_per_batch
                or cur_chars + b_chars > split_config.max_jp_chars_per_batch
            ):
                chunks.append(cur_chunk)
                cur_chunk = []
                cur_chars = 0
            cur_chunk.extend(bundle)
            cur_chars += b_chars
        if cur_chunk:
            chunks.append(cur_chunk)

        for batch_idx, chunk in enumerate(chunks, start=1):
            packed_entries: list[dict[str, Any]] = []
            for item in chunk:
                raw_ctx = json.loads(str(item["context_json"]))
                ctx = _sanitize_v4_entry_context(raw_ctx if isinstance(raw_ctx, dict) else {})
                if item.get("_multi_speaker_shared"):
                    ctx["_multi_speaker_shared"] = True
                if item["source_table"] == "skill_data" and item["field_path"] == "name":
                    hint = skill_hints.get(item["decoded_jp"])
                    if hint:
                        ctx["base_en"] = hint
                rgk = str(item.get("record_group_key") or "")
                sib_map = sibling_en_by_group.get(rgk)
                if sib_map:
                    other_sibs = {k: v for k, v in sib_map.items() if k != str(item["field_path"])}
                    if other_sibs:
                        ctx["sibling_en"] = other_sibs
                packed_entries.append(
                    {
                        "entry_id": str(item["entry_id"]),
                        "source_table": str(item["source_table"]),
                        "record_key": str(item["record_key"]),
                        "record_group_key": rgk,
                        "field_path": str(item["field_path"]),
                        "jp": str(item["decoded_jp"]),
                        "source_sha256": str(item["source_sha256"]),
                        "linked_entry_count": len(item.get("_linked_entries", [])),
                        "placeholders": json.loads(str(item["placeholders_json"])),
                        "tags": json.loads(str(item["tags_json"])),
                        "context": ctx,
                        "prior_en": str(item["prior_en"] or ""),
                        "validation_errors": _extract_prior_validation_errors(item),
                        "en": "",
                        "_linked_entries": item.get("_linked_entries", []),
                    }
                )
            planned_batches.append(
                {
                    "category": cat,
                    "unit_id": uid,
                    "grp_label": grp_label,
                    "batch_index": batch_idx,
                    "owner_scope": "SINGLE_UNIT" if uid is not None else str(chunk[0]["owner_scope"]),
                    "speaker_profile": None,
                    "relevant_glossary": [],
                    "packed_entries": packed_entries,
                }
            )

    deferred = 0
    if dispatch_limit is not None:
        if dispatch_limit > 0:
            planned_batches = planned_batches[:dispatch_limit]
        if not include_isolated:
            deferred = _defer_derivatives(planned_batches, eligible_rows, owners)

    return WorkpackPlan(
        shared_updates=updates,
        data_version=owners.data_version,
        batches=planned_batches,
        snapshot=snap_info,
        matcher_version=current_matcher_version(owners.lexicon.digest),
        statuses=target_statuses,
        warnings=warnings,
        skipped_skill_action_regex=skipped_skill_action_regex,
        skipped_reserved_name_entries=skipped_reserved_name_entries,
        skipped_protected_entries=skipped_protected_entries,
        deferred=deferred,
    )


def split_workpacks(
    *,
    store: WorkspaceStore,
    workpack_dir: Path,
    glossary: ActiveGlossaryV4,
    split_config: SplitConfig,
    newline_strip: NewlineStripConfig | None = None,
    statuses: list[str] | None = None,
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    limit: int | None = None,
    pattern_rules_path: Path | None = None,
    clean_stale: bool = False,
    include_skill_action_regex: bool = False,
    include_skill_action_literals: bool = False,
    parent_workpack_ids: Sequence[str] | None = None,
    fail_on_v2_term_overflow: bool = False,
    exclude_mimi_done: bool = False,
    unit_first: bool = False,
    priority_unit_ids: Sequence[int] | None = None,
    soft_entry_limit: int | None = None,
    dispatch_limit: int | None = None,
    entry_ids: Sequence[str] | None = None,
    include_isolated: bool = False,
    write_prompts: bool = True,
    progress: ProgressReporter | None = None,
) -> SplitResult:
    """Split target DB entries into immutable, v4-snapshot-bound workpacks."""
    plan = plan_workpacks(
        store=store,
        glossary=glossary,
        split_config=split_config,
        newline_strip=newline_strip,
        statuses=statuses,
        categories=categories,
        unit_ids=unit_ids,
        limit=limit,
        pattern_rules_path=pattern_rules_path,
        include_skill_action_regex=include_skill_action_regex,
        include_skill_action_literals=include_skill_action_literals,
        fail_on_v2_term_overflow=fail_on_v2_term_overflow,
        exclude_mimi_done=exclude_mimi_done,
        unit_first=unit_first,
        priority_unit_ids=priority_unit_ids,
        soft_entry_limit=soft_entry_limit,
        dispatch_limit=dispatch_limit,
        entry_ids=entry_ids,
        include_isolated=include_isolated,
    )
    planned_batches = plan.batches
    snap_info = plan.snapshot
    target_statuses = plan.statuses
    warnings = plan.warnings
    skipped_skill_action_regex = plan.skipped_skill_action_regex
    skipped_reserved_name_entries = plan.skipped_reserved_name_entries
    skipped_protected_entries = plan.skipped_protected_entries
    deferred = plan.deferred
    active_profile = GLOSSARY_PROFILE_V4
    contract_revision = CONTRACT_REVISION_V4
    matcher_version = plan.matcher_version
    if matcher_version != current_matcher_version():
        raise ValueError("Deterministic dependencies changed during planning")
    active_glossary_sha256 = glossary.tree_sha256
    resolved_units_sha256 = glossary.resolved_units.snapshot_sha256

    wp_root = workpack_dir / "workpacks"
    generations_dir = wp_root / "generations"
    now = utc_now_iso()
    snap_id = snap_info.snapshot_id
    snap_db_sha = snap_info.db_sha256
    parents_tuple = tuple(str(p) for p in (parent_workpack_ids or ()) if str(p))

    manifest_items: list[dict[str, Any]] = []
    wp_ids: list[str] = []
    files_to_write: list[tuple[Path, str]] = []
    total_packed = 0

    prog = get_progress(progress)
    manifest_path = wp_root / "MANIFEST.json"
    with (
        _generation_transaction(store, manifest_path) as (conn, publish),
        prog.bar("Building ordinary packs", len(planned_batches), unit="packs") as bar,
    ):
        apply_shared_translations(store, plan.shared_updates, plan.data_version)
        generation_id = allocate_generation_id(conn)

        for batch in planned_batches:
            bar.update(1)
            cat = batch["category"]
            uid = batch["unit_id"]
            grp_label = batch["grp_label"]
            batch_idx = batch["batch_index"]
            owner_scope = batch["owner_scope"]
            speaker_profile = batch["speaker_profile"]
            relevant_glossary = batch["relevant_glossary"]
            packed_entries = batch["packed_entries"]

            snapshot_binding = {
                "binding_schema_version": BINDING_SCHEMA_VERSION,
                "profile": active_profile,
                "contract_revision": contract_revision,
                "snapshot_id": snap_id,
                "db_sha256": snap_db_sha,
                "glossary_sha256": active_glossary_sha256,
                "resolved_units_sha256": resolved_units_sha256,
                "matcher_version": matcher_version,
                "include_skill_action_regex": include_skill_action_regex,
            }
            binding_payload = build_pack_binding_payload(
                snapshot_binding,
                category=cat,
                unit_id=uid,
                owner_scope=owner_scope,
                batch_index=batch_idx,
                speaker_profile=speaker_profile,
                relevant_glossary=relevant_glossary,
                packed_entries=packed_entries,
            )
            binding_sha256 = compute_binding_sha256(binding_payload)
            wp_id = format_workpack_id(
                cat,
                grp_label,
                uid,
                batch_index=batch_idx,
                generation_id=generation_id,
                binding_sha256=binding_sha256,
            )

            cat_dir = wp_root / sanitize_filename(cat, "General")
            json_path = cat_dir / f"{wp_id}.workpack.json"
            prompt_path = cat_dir / f"{wp_id}.prompt.md"

            public_entries = [{k: v for k, v in e.items() if k != "_linked_entries"} for e in packed_entries]
            workpack_obj = {
                "schema_version": 4,
                "workpack_id": wp_id,
                "generation_id": generation_id,
                "binding_sha256": binding_sha256,
                "snapshot_binding": snapshot_binding,
                "parent_workpack_ids": list(parents_tuple),
                "category": cat,
                "unit_id": uid,
                "owner_scope": owner_scope,
                "speaker_profile": speaker_profile,
                "relevant_glossary": relevant_glossary,
                "created_at": now,
                "entries": public_entries,
            }
            json_text = json.dumps(workpack_obj, ensure_ascii=False, indent=2)
            prompt_text: str | None = _render_v4_prompt_md(workpack_obj) if write_prompts else None
            prompt_sha256 = sha256_text(prompt_text) if prompt_text is not None else sha256_text("")

            linked_total = sum(len(e["_linked_entries"]) for e in packed_entries)
            binding_record = WorkpackBindingRecord(
                binding_schema_version=BINDING_SCHEMA_VERSION,
                workpack_id=wp_id,
                generation_id=generation_id,
                binding_sha256=binding_sha256,
                prompt_sha256=prompt_sha256,
                profile=active_profile,
                contract_revision=contract_revision,
                snapshot_id=snap_id,
                db_sha256=snap_db_sha,
                glossary_sha256=active_glossary_sha256,
                resolved_units_sha256=resolved_units_sha256,
                matcher_version=matcher_version,
                include_skill_action_regex=include_skill_action_regex,
                category=cat,
                unit_id=uid,
                owner_scope=owner_scope,
                batch_index=batch_idx,
                representative_entry_ids=tuple(e["entry_id"] for e in packed_entries),
                linked_entry_count=linked_total,
                parent_workpack_ids=parents_tuple,
                created_at=now,
            )

            conn.execute(
                """
                INSERT INTO workpacks(
                    workpack_id, category, unit_id, batch_index,
                    json_path, prompt_path, entry_count, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (wp_id, cat, uid, batch_idx, str(json_path), str(prompt_path), len(packed_entries), now),
            )
            conn.executemany(
                "INSERT INTO workpack_items(workpack_id, entry_id, source_sha256, linked_entries_json) "
                "VALUES (?, ?, ?, ?)",
                [
                    (
                        wp_id,
                        e["entry_id"],
                        e["source_sha256"],
                        json.dumps(e["_linked_entries"], ensure_ascii=False),
                    )
                    for e in packed_entries
                ],
            )
            save_workpack_binding(conn, binding_record)

            files_to_write.append((json_path, json_text))
            if prompt_text is not None:
                files_to_write.append((prompt_path, prompt_text))
            manifest_items.append(
                {
                    "workpack_id": wp_id,
                    "generation_id": generation_id,
                    "binding_sha256": binding_sha256,
                    "category": cat,
                    "unit_id": uid,
                    "entry_count": len(packed_entries),
                    "json_path": json_path.relative_to(workpack_dir).as_posix(),
                    "prompt_path": prompt_path.relative_to(workpack_dir).as_posix(),
                    "response_path": f"responses/{wp_id}.json",
                    "status": "OPEN",
                }
            )
            wp_ids.append(wp_id)
            total_packed += len(packed_entries)

        wp_root.mkdir(parents=True, exist_ok=True)
        generations_dir.mkdir(parents=True, exist_ok=True)
        (workpack_dir / "responses").mkdir(parents=True, exist_ok=True)

        current_paths: set[Path] = set()
        for target_path, content in files_to_write:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            _publish_verified(target_path, content)
            current_paths.add(target_path.resolve())

        manifest_payload = {
            "generated_at": now,
            "generation_id": generation_id,
            "glossary_profile": active_profile,
            "snapshot_id": snap_id,
            "glossary_sha256": active_glossary_sha256,
            "resolved_units_sha256": resolved_units_sha256,
            "parent_workpack_ids": list(parents_tuple),
            "statuses_included": target_statuses,
            "include_skill_action_regex": include_skill_action_regex,
            "skipped_skill_action_regex": skipped_skill_action_regex,
            "skipped_reserved_name_entries": skipped_reserved_name_entries,
            "skipped_protected_entries": skipped_protected_entries,
            "warnings": warnings,
            "workpack_count": len(manifest_items),
            "total_entries": total_packed,
            "workpacks": manifest_items,
        }
        manifest_text = json.dumps(manifest_payload, ensure_ascii=False, indent=2)
        _publish_verified(generations_dir / f"MANIFEST_{generation_id}.json", manifest_text)
        publish(manifest_text)
        save_latest_generation_meta(
            conn,
            {
                "generation_id": generation_id,
                "profile": active_profile,
                "snapshot_id": snap_id,
                "glossary_sha256": active_glossary_sha256,
                "resolved_units_sha256": resolved_units_sha256,
                "workpack_ids": wp_ids,
                "generated_at": now,
            },
        )

    if clean_stale:
        for r in store.conn.execute("SELECT json_path, prompt_path FROM workpacks WHERE status = 'VALIDATED'").fetchall():
            for p_str in (r["json_path"], r["prompt_path"]):
                p = Path(str(p_str))
                if p.is_file() and p.resolve() not in current_paths:
                    p.unlink(missing_ok=True)

    return SplitResult(
        workpacks_created=len(manifest_items),
        entries_packed=total_packed,
        manifest_path=str(manifest_path),
        workpack_ids=wp_ids,
        skipped_skill_action_regex=skipped_skill_action_regex,
        warnings=warnings,
        generation_id=generation_id,
        glossary_profile=active_profile,
        snapshot_id=snap_id,
        glossary_sha256=active_glossary_sha256,
        skipped_reserved_name_entries=skipped_reserved_name_entries,
        skipped_protected_entries=skipped_protected_entries,
        deferred=deferred,
    )
