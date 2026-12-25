"""Relational ownership graph builder over master_cdb_derived.db."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.glossary.units import parts as split_v4_unit_parts

from .text_utils import sanitize_filename

_SKILL_COL_RE = re.compile(
    r"^(?:union_burst|union_burst_evolution|sp_union_burst|"
    r"(?:main|ex|sp)_skill_(?:\d+|(?:evolution|revolution)_\d+))$"
)
_ACTION_COL_RE = re.compile(r"^(?:depend_)?action_\d+$")

# Tables whose rows are owned by a playable unit at DB-extraction time (sets owner_scope and
# primary_unit_id for unit-first workpack splitting and speaker voice attribution).
# Export file destinations are decided independently in mimi.xuat.ownership.
UNIT_OWNED_TABLES = frozenset(
    {
        "unit_data",
        "unit_profile",
        "unit_background",
        "unique_equipment_data",
        "unit_comments",
        "room_unit_comments",
        "skill_data",
        "skill_action",
    }
)
# Backward-compatible alias for callers still importing the legacy name.
UNIT_CONSOLIDATED_TABLES = UNIT_OWNED_TABLES


@dataclass(slots=True)
class UnitRecord:
    unit_id: int
    unit_name_jp: str
    base_name_jp: str
    variant_jp: str
    unit_name_en: str
    file_stem: str
    kana: str = ""
    guild_jp: str = ""
    is_playable: bool = True
    owner_entity_id: int | None = None
    display_issue: str | None = None


@dataclass(slots=True)
class RelationGraph:
    units: dict[int, UnitRecord] = field(default_factory=dict)
    playable_unit_ids: set[int] = field(default_factory=set)
    skill_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    skill_slots: dict[int, list[str]] = field(default_factory=lambda: defaultdict(list))
    action_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    action_skills: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    story_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    enemy_unit_ids: set[int] = field(default_factory=set)
    # Strictly separated from playable skill_owners so Units/*.txt consolidation is unaffected.
    enemy_skill_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    enemy_skill_slots: dict[int, list[str]] = field(default_factory=lambda: defaultdict(list))

    def resolve_unit_id(
        self,
        raw_unit_id: int | None,
        *,
        allow_suffix_02: bool = False,
        playable_only: bool = True,
    ) -> tuple[int | None, str]:
        """Resolve direct unit_id or skin/star6 suffix to unit_data.unit_id.

        Suffix 02 resolution is strictly opt-in (scoped to room_unit_comments only).
        """
        if raw_unit_id is None or raw_unit_id <= 0:
            return None, ""
        target_pool = self.playable_unit_ids if playable_only else self.units
        if raw_unit_id in target_pool:
            return raw_unit_id, "direct"
        suffix = raw_unit_id % 100
        allowed_suffixes = (2, 31, 32, 61) if allow_suffix_02 else (31, 32, 61)
        if suffix in allowed_suffixes:
            base = (raw_unit_id // 100) * 100 + 1
            if base in target_pool:
                if suffix == 61:
                    rel = "star6_61_resolved"
                elif suffix == 2:
                    rel = "room_02_resolved"
                else:
                    rel = "skin_31_resolved"
                return base, rel
        return None, ""

    def resolve_unique_equipment_unit(self, equipment_id: int | None) -> tuple[int | None, str]:
        """Map unique_equipment_data.equipment_id (13XXXX) deterministically to playable unit_id."""
        if equipment_id is None or equipment_id < 130000:
            return None, ""
        cand_uid = ((equipment_id - 130000) // 10 + 1000) * 100 + 1
        if cand_uid in self.playable_unit_ids:
            return cand_uid, "unique_equipment_owner"
        return None, ""

    def resolve_entry_owners(
        self,
        table: str,
        row: dict[str, Any],
    ) -> tuple[list[tuple[int, str]], str]:
        """Return ([(unit_id, relation_type), ...], owner_scope) for a table row.

        Story title tables and feature navi comments stay catalog-scoped ('GLOBAL')
        while still recording unit links for context.
        """
        links: list[tuple[int, str]] = []
        if table in ("unit_data", "unit_profile", "unit_background"):
            uid, rel = self.resolve_unit_id(_as_int(row.get("unit_id")), playable_only=True)
            if uid is not None:
                links.append((uid, rel))
        elif table == "unit_comments":
            uid, rel = self.resolve_unit_id(_as_int(row.get("unit_id")), playable_only=True)
            if uid is not None:
                links.append((uid, rel))
        elif table == "room_unit_comments":
            uid, rel = self.resolve_unit_id(
                _as_int(row.get("unit_id")),
                allow_suffix_02=True,
                playable_only=True,
            )
            if uid is not None:
                links.append((uid, rel))
        elif table == "unique_equipment_data":
            uid, rel = self.resolve_unique_equipment_unit(_as_int(row.get("equipment_id")))
            if uid is not None:
                links.append((uid, rel))
        elif table == "skill_data":
            sid = _as_int(row.get("skill_id"))
            if sid is not None:
                for uid in sorted(self.skill_owners.get(sid, ())):
                    if uid in self.playable_unit_ids:
                        links.append((uid, "skill_owner"))
        elif table == "skill_action":
            aid = _as_int(row.get("action_id"))
            if aid is not None:
                for uid in sorted(self.action_owners.get(aid, ())):
                    if uid in self.playable_unit_ids:
                        links.append((uid, "action_owner"))
        elif table == "chara_story_status":
            cid = _as_int(row.get("chara_id_1"))
            if cid is not None and cid > 0:
                uid, rel = self.resolve_unit_id(cid * 100 + 1, playable_only=True)
                if uid is not None:
                    links.append((uid, f"chara_story_{rel}"))
            return links, "GLOBAL"
        elif table == "story_detail":
            sid = _as_int(row.get("story_id"))
            if sid is not None:
                for uid in sorted(self.story_owners.get(sid, ())):
                    links.append((uid, "story_owner"))
            return links, "GLOBAL"
        elif table in ("caravan_navi_comment", "event_navi_comment", "seven_navi_comment"):
            cid = _as_int(row.get("character_id"))
            uid, rel = self.resolve_unit_id(cid, playable_only=True)
            if uid is not None:
                links.append((uid, f"navi_{rel}"))
            return links, "GLOBAL"
        elif table == "caravan_buddy":
            uid, rel = self.resolve_unit_id(_as_int(row.get("unit_id")), playable_only=True)
            if uid is not None:
                links.append((uid, f"buddy_{rel}"))
            return links, "GLOBAL"

        unique_units = sorted({u for u, _ in links})
        if table in UNIT_OWNED_TABLES:
            if len(unique_units) == 1:
                return links, "SINGLE_UNIT"
            return links, "SHARED"
        return links, "GLOBAL"


def _as_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]


@dataclass(slots=True)
class PlayableEvidence:
    """Shared DB evidence sets used to determine graph-playable units."""

    profile_unit_ids: set[int] = field(default_factory=set)
    dialogue_unit_ids: set[int] = field(default_factory=set)
    skill_table_unit_ids: set[int] = field(default_factory=set)
    guild_by_unit: dict[int, str] = field(default_factory=dict)

    def evidence_sources(self, unit_id: int, *, has_comment: bool) -> tuple[str, ...]:
        """Return ordered graph-playability evidence tags for ``unit_id``."""
        sources: list[str] = []
        if unit_id in self.profile_unit_ids:
            sources.append("unit_profile")
        if unit_id in self.dialogue_unit_ids:
            sources.append("dialogue_or_background")
        if unit_id in self.skill_table_unit_ids and has_comment:
            sources.append("unit_skill_data_with_comment")
        return tuple(sources)

    def is_playable(self, unit_id: int, *, has_comment: bool) -> bool:
        """Return True iff DB graph evidence marks ``unit_id`` as playable."""
        return (
            unit_id in self.profile_unit_ids
            or unit_id in self.dialogue_unit_ids
            or (unit_id in self.skill_table_unit_ids and has_comment)
        )


def collect_playable_evidence(conn: sqlite3.Connection) -> PlayableEvidence:
    """Collect shared DB table evidence for playable units (profile, dialogue/background, skill)."""
    evidence = PlayableEvidence()
    if _table_exists(conn, "unit_profile"):
        for r in conn.execute("SELECT unit_id, guild FROM unit_profile"):
            uid = _as_int(r["unit_id"])
            if uid is not None:
                evidence.profile_unit_ids.add(uid)
                if r["guild"]:
                    evidence.guild_by_unit[uid] = str(r["guild"])

    for tbl in ("unit_comments", "room_unit_comments", "unit_background"):
        if _table_exists(conn, tbl):
            for r in conn.execute(f'SELECT DISTINCT unit_id FROM "{tbl}"'):
                uid = _as_int(r["unit_id"])
                if uid is not None and uid > 0:
                    evidence.dialogue_unit_ids.add(uid)
                    if uid % 100 in (2, 31, 32, 61):
                        evidence.dialogue_unit_ids.add((uid // 100) * 100 + 1)

    if _table_exists(conn, "unit_skill_data"):
        for r in conn.execute("SELECT DISTINCT unit_id FROM unit_skill_data"):
            uid = _as_int(r["unit_id"])
            if uid is not None and uid > 0:
                evidence.skill_table_unit_ids.add(uid)

    return evidence


def build_relation_graph(
    conn: sqlite3.Connection,
    glossary: ActiveGlossaryV4 | ResolvedUnitsSnapshot,
    *,
    ref_master_conn: sqlite3.Connection | None = None,
) -> RelationGraph:
    """Build deterministic unit, skill, RF, action, and story ownership graph from v4 units snapshot."""
    if isinstance(glossary, ActiveGlossaryV4):
        if glossary.resolved_units is None:
            raise ValueError("ActiveGlossaryV4.resolved_units is required to build relation graph")
        resolved = glossary.resolved_units
    elif isinstance(glossary, ResolvedUnitsSnapshot):
        resolved = glossary
    else:
        raise TypeError(
            f"glossary must be ActiveGlossaryV4 or ResolvedUnitsSnapshot, got {type(glossary).__name__}"
        )

    graph = RelationGraph()
    evidence = collect_playable_evidence(conn)
    guild_by_unit = evidence.guild_by_unit

    used_stems: dict[str, int] = {}
    if _table_exists(conn, "unit_data"):
        cols = set(_table_columns(conn, "unit_data"))
        kana_expr = "kana" if "kana" in cols else "'' AS kana"
        comment_expr = "comment" if "comment" in cols else "'' AS comment"
        for r in conn.execute(
            f"SELECT unit_id, unit_name, {kana_expr}, {comment_expr} FROM unit_data ORDER BY unit_id"
        ):
            uid = int(r["unit_id"])
            if uid <= 0:
                raise ValueError(f"Non-positive unit_data.unit_id: {uid}")
            raw_jp = str(r["unit_name"] or "").strip()
            has_comment = bool(str(r["comment"] or "").strip())
            is_playable = evidence.is_playable(uid, has_comment=has_comment)
            base_jp, variant_jp = split_v4_unit_parts(raw_jp)
            base_str = base_jp or raw_jp
            var_str = variant_jp or ""

            uinfo = resolved.units.get(str(uid), {})
            en_name = str(uinfo.get("display") or "").strip()
            owner_eid = uinfo.get("owner")
            display_issue = uinfo.get("display_issue")
            raw_stem = f"{en_name}_{uid}" if en_name else f"Unit_{uid}"
            stem = sanitize_filename(raw_stem, fallback=f"Unit_{uid}")
            stem_key = stem.casefold()
            if stem_key in used_stems:
                base_candidate = stem if stem.endswith(f"_{uid}") else f"{stem}_{uid}"
                candidate = base_candidate
                dup_idx = 2
                while candidate.casefold() in used_stems:
                    candidate = f"{base_candidate}_{dup_idx}"
                    dup_idx += 1
                stem = candidate
            used_stems[stem.casefold()] = uid

            graph.units[uid] = UnitRecord(
                unit_id=uid,
                unit_name_jp=raw_jp,
                base_name_jp=base_str,
                variant_jp=var_str,
                unit_name_en=en_name,
                file_stem=stem,
                kana=str(r["kana"] or ""),
                guild_jp=guild_by_unit.get(uid, ""),
                is_playable=is_playable,
                owner_entity_id=int(owner_eid) if owner_eid is not None else None,
                display_issue=str(display_issue) if display_issue else None,
            )
            if is_playable:
                graph.playable_unit_ids.add(uid)

    if _table_exists(conn, "unit_enemy_data"):
        for r in conn.execute("SELECT unit_id FROM unit_enemy_data"):
            uid = _as_int(r["unit_id"])
            if uid is not None:
                graph.enemy_unit_ids.add(uid)

    # 2. Skill ownership from unit_skill_data (+ optional ref_master_conn for extra slots)
    def _ingest_unit_skill_table(src_conn: sqlite3.Connection) -> None:
        if not _table_exists(src_conn, "unit_skill_data"):
            return
        cols = _table_columns(src_conn, "unit_skill_data")
        skill_cols = [c for c in cols if _SKILL_COL_RE.match(c)]
        if not skill_cols:
            return
        select_sql = ", ".join(f'"{c}"' for c in ["unit_id", *skill_cols])
        for r in src_conn.execute(f"SELECT {select_sql} FROM unit_skill_data"):
            uid = _as_int(r["unit_id"])
            if uid is None:
                continue
            if uid in graph.playable_unit_ids:
                for col in skill_cols:
                    sid = _as_int(r[col])
                    if sid is not None and sid > 0:
                        graph.skill_owners[sid].add(uid)
                        if col not in graph.skill_slots[sid]:
                            graph.skill_slots[sid].append(col)
            elif uid in graph.enemy_unit_ids:
                for col in skill_cols:
                    sid = _as_int(r[col])
                    if sid is not None and sid > 0:
                        graph.enemy_skill_owners[sid].add(uid)
                        if col not in graph.enemy_skill_slots[sid]:
                            graph.enemy_skill_slots[sid].append(col)

    _ingest_unit_skill_table(conn)
    if ref_master_conn is not None:
        _ingest_unit_skill_table(ref_master_conn)

    # 3. RF skill propagation (cycle-safe)
    if _table_exists(conn, "unit_skill_data_rf"):
        rf_edges: dict[int, list[int]] = defaultdict(list)
        for r in conn.execute("SELECT skill_id, rf_skill_id FROM unit_skill_data_rf"):
            src = _as_int(r["skill_id"])
            dst = _as_int(r["rf_skill_id"])
            if src is not None and dst is not None and src > 0 and dst > 0:
                rf_edges[src].append(dst)
        queue = list(graph.skill_owners.keys())
        visited_pairs: set[tuple[int, int]] = set()
        while queue:
            sid = queue.pop()
            owners = list(graph.skill_owners.get(sid, ()))
            for dst in rf_edges.get(sid, ()):
                changed = False
                for uid in owners:
                    if (dst, uid) not in visited_pairs:
                        visited_pairs.add((dst, uid))
                        if uid not in graph.skill_owners[dst]:
                            graph.skill_owners[dst].add(uid)
                            changed = True
                if changed:
                    queue.append(dst)

    # 4. Action ownership from skill_data (+ optional ref_master_conn for action_6..20)
    def _ingest_skill_actions(src_conn: sqlite3.Connection) -> None:
        if not _table_exists(src_conn, "skill_data"):
            return
        cols = _table_columns(src_conn, "skill_data")
        action_cols = [c for c in cols if _ACTION_COL_RE.match(c)]
        if not action_cols:
            return
        select_sql = ", ".join(f'"{c}"' for c in ["skill_id", *action_cols])
        for r in src_conn.execute(f"SELECT {select_sql} FROM skill_data"):
            sid = _as_int(r["skill_id"])
            if sid is None:
                continue
            owners = graph.skill_owners.get(sid)
            if not owners:
                continue
            for col in action_cols:
                aid = _as_int(r[col])
                if aid is not None and aid > 0:
                    graph.action_owners[aid].update(owners)
                    graph.action_skills[aid].add(sid)

    _ingest_skill_actions(conn)
    if ref_master_conn is not None:
        _ingest_skill_actions(ref_master_conn)

    # 5. Story ownership from chara_story_status (for context links)
    if _table_exists(conn, "chara_story_status"):
        for r in conn.execute("SELECT story_id, chara_id_1 FROM chara_story_status"):
            sid = _as_int(r["story_id"])
            cid = _as_int(r["chara_id_1"])
            if sid is not None and cid is not None and cid > 0:
                uid, _ = graph.resolve_unit_id(cid * 100 + 1, playable_only=True)
                if uid is not None:
                    graph.story_owners[sid].add(uid)

    return graph
