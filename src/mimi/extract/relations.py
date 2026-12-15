"""Relational ownership graph builder over master_cdb_derived.db."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .glossary_sync import GlossaryBundle
from .text_utils import sanitize_filename, split_unit_variant_jp

_SKILL_COL_RE = re.compile(
    r"^(?:union_burst|union_burst_evolution|sp_union_burst|"
    r"(?:main|ex|sp)_skill_(?:\d+|(?:evolution|revolution)_\d+))$"
)
_ACTION_COL_RE = re.compile(r"^(?:depend_)?action_\d+$")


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


@dataclass(slots=True)
class RelationGraph:
    units: dict[int, UnitRecord] = field(default_factory=dict)
    skill_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    skill_slots: dict[int, list[str]] = field(default_factory=lambda: defaultdict(list))
    action_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    action_skills: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    story_owners: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    enemy_unit_ids: set[int] = field(default_factory=set)

    def resolve_unit_id(self, raw_unit_id: int | None) -> tuple[int | None, str]:
        """Resolve direct unit_id or 01/31/61 skin/star6 suffix to playable unit_data.unit_id."""
        if raw_unit_id is None or raw_unit_id <= 0:
            return None, ""
        if raw_unit_id in self.units:
            return raw_unit_id, "direct"
        suffix = raw_unit_id % 100
        if suffix in (31, 32, 61):
            base = (raw_unit_id // 100) * 100 + 1
            if base in self.units:
                rel = "star6_61_resolved" if suffix == 61 else "skin_31_resolved"
                return base, rel
        return None, ""

    def resolve_entry_owners(
        self,
        table: str,
        row: dict[str, Any],
    ) -> tuple[list[tuple[int, str]], str]:
        """Return ([(unit_id, relation_type), ...], owner_scope) for a table row."""
        links: list[tuple[int, str]] = []
        if table in ("unit_data", "unit_profile", "unit_background"):
            uid, rel = self.resolve_unit_id(_as_int(row.get("unit_id")))
            if uid is not None:
                links.append((uid, rel))
        elif table in ("unit_comments", "room_unit_comments"):
            uid, rel = self.resolve_unit_id(_as_int(row.get("unit_id")))
            if uid is not None:
                links.append((uid, rel))
        elif table == "skill_data":
            sid = _as_int(row.get("skill_id"))
            if sid is not None:
                for uid in sorted(self.skill_owners.get(sid, ())):
                    links.append((uid, "skill_owner"))
        elif table == "skill_action":
            aid = _as_int(row.get("action_id"))
            if aid is not None:
                for uid in sorted(self.action_owners.get(aid, ())):
                    links.append((uid, "action_owner"))
        elif table == "chara_story_status":
            cid = _as_int(row.get("chara_id_1"))
            if cid is not None and cid > 0:
                uid, rel = self.resolve_unit_id(cid * 100 + 1)
                if uid is not None:
                    links.append((uid, f"chara_story_{rel}"))
        elif table == "story_detail":
            sid = _as_int(row.get("story_id"))
            if sid is not None:
                for uid in sorted(self.story_owners.get(sid, ())):
                    links.append((uid, "story_owner"))
        elif table in ("caravan_navi_comment", "event_navi_comment", "seven_navi_comment"):
            cid = _as_int(row.get("character_id"))
            uid, rel = self.resolve_unit_id(cid)
            if uid is not None:
                links.append((uid, f"navi_{rel}"))

        unit_tables = {"unit_data", "unit_profile", "unit_background", "unit_comments", "room_unit_comments"}
        unique_units = sorted({u for u, _ in links})
        if len(unique_units) == 1:
            return links, "SINGLE_UNIT"
        if len(unique_units) > 1 or table in unit_tables:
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


def build_relation_graph(
    conn: sqlite3.Connection,
    glossary: GlossaryBundle,
    *,
    ref_master_conn: sqlite3.Connection | None = None,
) -> RelationGraph:
    """Build deterministic unit, skill, RF, action, and story ownership graph."""
    graph = RelationGraph()

    # 1. Load playable units from unit_data + unit_profile
    guild_by_unit: dict[int, str] = {}
    if _table_exists(conn, "unit_profile"):
        for r in conn.execute("SELECT unit_id, guild FROM unit_profile"):
            uid = _as_int(r["unit_id"])
            if uid is not None and r["guild"]:
                guild_by_unit[uid] = str(r["guild"])

    used_stems: dict[str, int] = {}
    if _table_exists(conn, "unit_data"):
        cols = set(_table_columns(conn, "unit_data"))
        kana_expr = "kana" if "kana" in cols else "'' AS kana"
        for r in conn.execute(
            f"SELECT unit_id, unit_name, {kana_expr} FROM unit_data ORDER BY unit_id"
        ):
            uid = int(r["unit_id"])
            raw_jp = str(r["unit_name"] or "").strip()
            base_jp, variant_jp = split_unit_variant_jp(raw_jp)
            en_name, raw_stem = glossary.resolve_unit_name(base_jp, variant_jp, uid)
            stem = sanitize_filename(raw_stem, fallback=f"Unit_#{uid}")
            stem_key = stem.casefold()
            if stem_key in used_stems:
                stem = f"{stem}_{uid}"
            else:
                used_stems[stem_key] = uid
            graph.units[uid] = UnitRecord(
                unit_id=uid,
                unit_name_jp=raw_jp,
                base_name_jp=base_jp,
                variant_jp=variant_jp,
                unit_name_en=en_name,
                file_stem=stem,
                kana=str(r["kana"] or ""),
                guild_jp=guild_by_unit.get(uid, ""),
            )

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
            if uid is None or uid not in graph.units:
                continue
            for col in skill_cols:
                sid = _as_int(r[col])
                if sid is not None and sid > 0:
                    graph.skill_owners[sid].add(uid)
                    if col not in graph.skill_slots[sid]:
                        graph.skill_slots[sid].append(col)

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

    # 5. Story ownership from chara_story_status
    if _table_exists(conn, "chara_story_status"):
        for r in conn.execute("SELECT story_id, chara_id_1 FROM chara_story_status"):
            sid = _as_int(r["story_id"])
            cid = _as_int(r["chara_id_1"])
            if sid is not None and cid is not None and cid > 0:
                uid, _ = graph.resolve_unit_id(cid * 100 + 1)
                if uid is not None:
                    graph.story_owners[sid].add(uid)

    return graph
