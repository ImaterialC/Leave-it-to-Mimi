"""Materialize validated, field-scoped translations against one active snapshot."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.config import NewlineStripConfig, collapse_rhs_newlines, strip_lhs_newlines
from mimi.db.readonly_snapshot import inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.workpack.deterministic_rules import TARGET_FIELDS, match_literal
from mimi.workpack.warning_review import delete_warning_ack
from mimi.xuat.lookup_forms import compute_four_forms

V4_DETERMINISTIC_ORIGIN = "glossary_v4_deterministic"
V4_SHADOW_DETERMINISTIC_ORIGIN = "glossary_v4_shadow_deterministic"

_FULLWIDTH_TO_ASCII_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_SHADOW_PLAIN_RE = re.compile(r"^(.+)のシャドウ$")
_SHADOW_MODE_RE = re.compile(r"^(.+)のシャドウ[（(]モード([0-9０-９]+)[）)]$")

_SHADOW_NAME_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("unit_enemy_data", "unit_name"),
        ("enemy_parameter", "name_jp"),
        ("tower_enemy_parameter", "name"),
        ("talent_quest_enemy_parameter", "name"),
        ("abyss_enemy_parameter", "name"),
        ("labyrinth_enemy_parameter", "name"),
        ("seven_enemy_parameter", "name"),
        ("invasion_enemy_parameter", "name"),
        ("hunt_enemy_parameter", "name"),
        ("zodiac_enemy_parameter", "name"),
        ("mirage_enemy_parameter", "name"),
        ("sre_enemy_parameter", "name"),
        ("mre_enemy_parameter", "name"),
        ("acn_enemy_parameter", "name"),
        ("empress_enemy_parameter", "name"),
        ("sekai_enemy_parameter", "name"),
        ("secret_dungeon_enemy_info", "enemy_name"),
    }
)


@dataclass(frozen=True, slots=True)
class V4NameEntryMeta:
    candidate_en: str
    reserved_from_llm_workpack: bool
    requires_manual_review: bool
    owner: int | None = None
    display_issue: str = ""


def parse_v4_name_entry_meta(row: dict[str, Any]) -> V4NameEntryMeta | None:
    """Parse context_json['glossary_v4_name'] if present."""
    raw_ctx = row.get("context_json")
    if not raw_ctx:
        return None
    try:
        ctx = json.loads(str(raw_ctx)) if isinstance(raw_ctx, str) else raw_ctx
    except (TypeError, ValueError):
        return None
    if not isinstance(ctx, dict) or "glossary_v4_name" not in ctx:
        return None
    meta = ctx["glossary_v4_name"]
    if not isinstance(meta, dict):
        return None
    return V4NameEntryMeta(
        candidate_en=str(meta.get("candidate_en") or "").strip(),
        reserved_from_llm_workpack=bool(meta.get("reserved_from_llm_workpack", False)),
        requires_manual_review=bool(meta.get("requires_manual_review", False)),
        owner=int(meta["owner"]) if meta.get("owner") is not None else None,
        display_issue=str(meta.get("display_issue") or ""),
    )


@dataclass(frozen=True, slots=True)
class V4KeyNameConstraints:
    reserved_candidates: tuple[str, ...]
    reserved_entry_ids: tuple[str, ...]
    manual_review_entry_ids: tuple[str, ...]


def summarize_v4_key_name_constraints(
    group_rows: list[dict[str, Any]],
    meta_by_eid: dict[str, V4NameEntryMeta | None],
) -> V4KeyNameConstraints:
    reserved_cands: set[str] = set()
    reserved_eids: list[str] = []
    manual_eids: list[str] = []
    for row in group_rows:
        eid = str(row["entry_id"])
        meta = meta_by_eid.get(eid)
        if meta is None:
            continue
        if meta.reserved_from_llm_workpack and meta.candidate_en:
            reserved_cands.add(meta.candidate_en)
            reserved_eids.append(eid)
        if meta.requires_manual_review:
            manual_eids.append(eid)
    return V4KeyNameConstraints(
        reserved_candidates=tuple(sorted(reserved_cands)),
        reserved_entry_ids=tuple(sorted(reserved_eids)),
        manual_review_entry_ids=tuple(sorted(manual_eids)),
    )


@dataclass(slots=True)
class MaterializeResult:
    snapshot_id: int
    families: dict[str, dict[str, int]] = field(default_factory=dict)
    materialized: int = 0
    already_current: int = 0
    skipped_protected: int = 0
    skipped_worker_owned: int = 0
    deferred_manual_review_keys: int = 0
    deferred_manual_review_entries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "families": self.families,
            "waiting_for_base": sum(c["waiting_for_base"] for c in self.families.values()),
            "materialized": self.materialized,
            "already_current": self.already_current,
            "skipped_protected": self.skipped_protected,
            "skipped_worker_owned": self.skipped_worker_owned,
            "deferred_manual_review_keys": self.deferred_manual_review_keys,
            "deferred_manual_review_entries": self.deferred_manual_review_entries,
        }


def _resolve_preserved_guards(
    store: WorkspaceStore,
    preserved_optional_tables: set[str] | frozenset[str] | None,
    preserved_optional_fields: set[tuple[str, str]] | frozenset[tuple[str, str]] | None,
) -> tuple[set[str], set[tuple[str, str]]]:
    if preserved_optional_tables is not None and preserved_optional_fields is not None:
        return set(preserved_optional_tables), set(preserved_optional_fields)
    try:
        snap = inspect_latest_workspace_snapshot(store)
    except Exception:
        snap = None
    tables = (
        set(preserved_optional_tables)
        if preserved_optional_tables is not None
        else (set(snap.preserved_optional_tables) if snap is not None else set())
    )
    fields = (
        set(preserved_optional_fields)
        if preserved_optional_fields is not None
        else (set(snap.preserved_optional_fields) if snap is not None else set())
    )
    return tables, fields


def _match_shadow_enemy_en(decoded_jp: str, avatar_jp_to_en: dict[str, str]) -> str | None:
    text = decoded_jp.strip()
    m_mode = _SHADOW_MODE_RE.match(text)
    if m_mode:
        base_en = avatar_jp_to_en.get(m_mode.group(1).strip())
        if not base_en:
            return None
        mode_num = m_mode.group(2).translate(_FULLWIDTH_TO_ASCII_DIGITS)
        return f"{base_en}'s Shadow (Mode {mode_num})"
    m_plain = _SHADOW_PLAIN_RE.match(text)
    if m_plain:
        base_en = avatar_jp_to_en.get(m_plain.group(1).strip())
        if not base_en:
            return None
        return f"{base_en}'s Shadow"
    return None


V4_AUTHORITATIVE_ORIGINS = frozenset({V4_DETERMINISTIC_ORIGIN, V4_SHADOW_DETERMINISTIC_ORIGIN})
MIMI_DETERMINISTIC_LITERAL_ORIGIN = "mimi_deterministic_literal"
ALL_DETERMINISTIC_ORIGINS = V4_AUTHORITATIVE_ORIGINS | {MIMI_DETERMINISTIC_LITERAL_ORIGIN}
Row = dict[str, Any]


def _current(row: Row) -> bool:
    return row["tl_source_sha256"] == row["source_sha256"]


def _accepted(row: Row) -> bool:
    return _current(row) and row["tl_status"] in ("REVIEWED", "APPROVED") and bool(row["en_text"])


class MaterializationContext:
    """One active-row scan. All passes share row objects, including Global clears."""

    def __init__(
        self,
        store: WorkspaceStore,
        preserved_optional_tables=None,
        newline_strip=None,
        preserved_optional_fields=None,
    ):
        self.preserved, self.preserved_fields = _resolve_preserved_guards(
            store, preserved_optional_tables, preserved_optional_fields
        )
        self.nl = newline_strip or NewlineStripConfig()
        self.by_id: dict[str, Row] = {}
        self.by_ksha = defaultdict(list)
        self.by_export = defaultdict(list)
        self.by_jp = defaultdict(list)
        self.by_field = defaultdict(list)
        self.meta = {}
        self._trusted: dict[str, bool] = {}
        candidates = defaultdict(set)
        self.areas = {}
        for raw in store.conn.execute("""
            SELECT e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
                   e.decoded_jp, e.source_sha256, e.key_collapsed_sha, e.context_json,
                   e.last_snapshot_id, e.placeholders_json, e.tags_json, e.export_mode,
                   t.en_text, t.status AS tl_status, t.origin AS tl_origin,
                   t.origin_ref AS tl_origin_ref, t.source_sha256 AS tl_source_sha256
            FROM entries e LEFT JOIN translations t USING(entry_id)
            WHERE e.presence_status = 'ACTIVE'
            ORDER BY e.source_table, e.field_path, e.record_key, e.entry_id
        """):
            row = dict(raw)
            eid, table, field = row["entry_id"], row["source_table"], row["field_path"]
            jp = row["decoded_jp"]
            key = row["key_collapsed_sha"] or compute_four_forms(jp).trimmed_collapsed_sha
            row["key_collapsed_sha"] = key
            lhs = strip_lhs_newlines(jp) if self.nl.should_strip_lhs(table, field) else jp
            row["export_key"] = key if lhs == jp else compute_four_forms(lhs).trimmed_collapsed_sha
            self.by_id[eid] = row
            self.by_ksha[key].append(row)
            self.by_export[row["export_key"]].append(row)
            meta = parse_v4_name_entry_meta(row)
            self.meta[eid] = meta
            if row["export_mode"] != "literal" or self.is_preserved(table, field):
                continue
            self.by_field[f"{table}.{field}"].append(row)
            self.by_jp[jp.strip()].append(row)
            if table == "quest_area_data" and field == "area_name":
                self.areas[row["record_key"]] = row
            if (field == "unit_name" and table in ("unit_data", "unit_profile", "unit_background")
                    and meta and meta.reserved_from_llm_workpack and not meta.requires_manual_review
                    and meta.candidate_en):
                candidates[jp.strip()].add(meta.candidate_en)
        self.avatars = {jp: next(iter(values)) for jp, values in candidates.items() if len(values) == 1}

    def is_preserved(self, table: str, field_name: str) -> bool:
        return table in self.preserved or (table, field_name) in self.preserved_fields

    def protected(self, row: Row) -> bool:
        origin = row["tl_origin"] or ""
        return (
            self.is_preserved(row["source_table"], row["field_path"])
            or row["tl_status"] == "APPROVED" or origin == "human"
            or (_current(row) and (origin.startswith("worker_") or origin in V4_AUTHORITATIVE_ORIGINS))
        )

    def siblings(self, row: Row):
        yield from self.by_ksha[row["key_collapsed_sha"]]
        for other in self.by_export[row["export_key"]]:
            if other["key_collapsed_sha"] != row["key_collapsed_sha"]:
                yield other

    def trusted(self, row: Row) -> bool:
        from mimi.extract.global_masterdb import validate_global_translation

        if not _accepted(row) or row["tl_origin"] in ("seed", "", None, MIMI_DETERMINISTIC_LITERAL_ORIGIN):
            return False
        eid = row["entry_id"]
        if eid not in self._trusted:
            self._trusted[eid] = "//" not in row["en_text"] and validate_global_translation(row, row["en_text"])[0]
        return self._trusted[eid]

    def base(self, jp: str, target: Row) -> str | None:
        values = set()
        for row in self.by_jp.get(jp, ()):
            if target["source_table"] == "bsm_parts_bonus" and (
                row["source_table"], row["field_path"]
            ) != ("bsm_parts", "name"):
                continue
            if self.trusted(row):
                values.add(row["en_text"].strip())
        if target["source_table"] == "quest_data":
            key = re.fullmatch(r"quest_id=(\d+)", target["record_key"])
            stage = re.fullmatch(r"(.+) ([0-9]+)-[0-9]+", target["decoded_jp"])
            if not key or not stage:
                return None
            area = self.areas.get(f"area_id={int(key[1]) // 1000}")
            prefix = stage[2] + "."
            if not area or area["decoded_jp"] != prefix + jp:
                return None
            if self.trusted(area):
                if not area["en_text"].startswith(prefix):
                    return None
                values.add(area["en_text"][len(prefix):].strip())
        return next(iter(values)) if len(values) == 1 else None


def _apply(store, snapshot_id, ctx, origin, candidates):
    from mimi.extract.global_masterdb import validate_global_translation

    result = MaterializeResult(snapshot_id)
    groups = defaultdict(list)
    proposed = defaultdict(set)
    for row, family, en in candidates:
        counts = result.families.setdefault(family, dict.fromkeys((
            "matched", "materialized", "already_current", "waiting_for_base",
            "skipped_existing_or_protected", "skipped_conflict", "invalid", "stale",
        ), 0))
        counts["matched"] += 1
        if en and ctx.nl.should_strip_rhs(row["source_table"], row["field_path"]):
            en = collapse_rhs_newlines(en)
        if en:
            proposed[row["export_key"]].add(en)
        groups[row["key_collapsed_sha"]].append((row, counts, en))

    now = utc_now_iso()
    finite = origin == MIMI_DETERMINISTIC_LITERAL_ORIGIN
    with store.transaction() as conn:
        for key, items in groups.items():
            group = ctx.by_ksha[key]
            nc = summarize_v4_key_name_constraints(group, ctx.meta)
            unresolved = [eid for eid in nc.manual_review_entry_ids
                          if not (_accepted(ctx.by_id[eid]) and ctx.by_id[eid]["tl_status"] == "APPROVED")]
            if unresolved or len(nc.reserved_candidates) > 1:
                result.deferred_manual_review_keys += 1
                result.deferred_manual_review_entries.extend(unresolved)
            values = {en for _, _, en in items if en}
            values.update(nc.reserved_candidates)
            replacing = {r["entry_id"] for r, _, en in items if en and r["tl_origin"] == origin
                         and not ctx.protected(r)}
            conflict = bool(unresolved or len(values) > 1)
            for row, _, en in items:
                if not en:
                    continue
                if len(proposed[row["export_key"]]) > 1:
                    conflict = True
                for other in ctx.siblings(row):
                    if other["entry_id"] in replacing:
                        continue
                    if (_accepted(other) or ctx.protected(other)) and other["en_text"] and other["en_text"] != en:
                        # v4 can supersede Global on its own target, never on an unrelated sibling.
                        if other is row and not finite and not ctx.protected(row):
                            continue
                        conflict = True
            for row, counts, en in items:
                eid = row["entry_id"]
                own = row["tl_origin"] == origin
                ref = "literal:v1" if finite else f"snapshot:{snapshot_id}"
                if own and _accepted(row) and row["en_text"] == en and (not finite or row["tl_origin_ref"] == ref):
                    counts["already_current"] += 1
                    result.already_current += 1
                    continue
                if (ctx.protected(row)
                        or (finite and not own and (_accepted(row) or row["tl_status"] == "FLAGGED"
                            or (_current(row) and row["tl_origin"] == "global_masterdb")))):
                    counts["skipped_existing_or_protected"] += 1
                    if (row["tl_origin"] or "").startswith("worker_"):
                        result.skipped_worker_owned += 1
                    else:
                        result.skipped_protected += 1
                    continue
                if conflict:
                    counts["skipped_conflict"] += 1
                    continue
                if not en:
                    counts["waiting_for_base"] += 1
                elif "//" in en or not validate_global_translation(row, en)[0]:
                    counts["invalid"] += 1
                    en = None
                if not en:
                    if not (finite and own and row["tl_status"] == "REVIEWED"):
                        continue
                    counts["stale"] += 1
                    status = "STALE"
                    en = row["en_text"]
                else:
                    status = "REVIEWED"
                    result.materialized += 1
                    counts["materialized"] += 1
                delete_warning_ack(conn, eid)
                store.upsert_translation(
                    entry_id=eid, source_sha256=row["source_sha256"], en_text=en, status=status,
                    origin=origin, origin_ref=ref, validation={"ok": status == "REVIEWED", "source": origin},
                    now_iso=now, commit=False,
                )
                row.update(tl_status=status, tl_origin=origin, tl_origin_ref=ref,
                           tl_source_sha256=row["source_sha256"], en_text=en)
    result.deferred_manual_review_entries.sort()
    return result


def materialize_v4_unit_names(
    store, *, snapshot_id, preserved_optional_tables=None, preserved_optional_fields=None, ctx=None
):
    ctx = ctx or MaterializationContext(
        store, preserved_optional_tables, preserved_optional_fields=preserved_optional_fields
    )
    candidates = (
        (ctx.by_id[eid], "unit_name", meta.candidate_en if not meta.requires_manual_review else None)
        for eid, meta in ctx.meta.items()
        if meta and (meta.reserved_from_llm_workpack or meta.requires_manual_review)
        and not ctx.is_preserved(ctx.by_id[eid]["source_table"], ctx.by_id[eid]["field_path"])
        and ctx.by_id[eid]["export_mode"] == "literal"
    )
    return _apply(store, snapshot_id, ctx, V4_DETERMINISTIC_ORIGIN, candidates)


def _shadow_candidates(ctx):
    for table, field_name in sorted(_SHADOW_NAME_FIELDS | {("unit_enemy_data", "comment"), ("emblem_data", "emblem_name")}):
        for row in ctx.by_field[f"{table}.{field_name}"]:
            jp = row["decoded_jp"].strip()
            family = "shadow_name"
            en = _match_shadow_enemy_en(jp, ctx.avatars)
            if field_name == "comment":
                family = "shadow_comment"
                if jp.endswith("の姿をした特殊な魔物"):
                    name = ctx.avatars.get(jp.removesuffix("の姿をした特殊な魔物"))
                    en = f"A peculiar monster bearing a striking resemblance to {name}." if name else None
                elif not jp.endswith("のシャドウ"):
                    continue
            elif field_name == "emblem_name":
                if not jp.endswith("の絆"):
                    continue
                family = "bond_emblem"
                name = ctx.avatars.get(jp.removesuffix("の絆"))
                en = f"{name} Fan" if name else None
            elif not (_SHADOW_PLAIN_RE.fullmatch(jp) or _SHADOW_MODE_RE.fullmatch(jp)):
                continue
            yield row, family, en


def materialize_v4_shadow_names(
    store, *, snapshot_id, preserved_optional_tables=None, preserved_optional_fields=None, ctx=None
):
    ctx = ctx or MaterializationContext(
        store, preserved_optional_tables, preserved_optional_fields=preserved_optional_fields
    )
    return _apply(store, snapshot_id, ctx, V4_SHADOW_DETERMINISTIC_ORIGIN, _shadow_candidates(ctx))


def _finite_candidates(ctx):
    for field_name in sorted(TARGET_FIELDS):
        for row in ctx.by_field[field_name]:
            rule = match_literal(field_name, row["decoded_jp"].strip())
            if rule:
                bases = {}
                if rule.base and not rule.unit:
                    base = ctx.base(rule.base, row)
                    if base:
                        bases[rule.base] = base
                yield row, rule.family, rule.resolve(ctx.avatars, bases)


def materialize_literals(
    store, *, snapshot_id, ctx=None, preserved_optional_tables=None, preserved_optional_fields=None
):
    ctx = ctx or MaterializationContext(
        store, preserved_optional_tables, preserved_optional_fields=preserved_optional_fields
    )
    ctx._trusted.clear()
    return _apply(store, snapshot_id, ctx, MIMI_DETERMINISTIC_LITERAL_ORIGIN, _finite_candidates(ctx))
