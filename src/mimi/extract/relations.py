"""Relational unit-ownership and skill-chain graph builder for `derived_v1` (RFC-0001 §3.2)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from mimi.exit_codes import SchemaDriftError

_UNIT_SKILL_COL_PATTERNS = (
    re.compile(r"^union_burst$"),
    re.compile(r"^union_burst_evolution$"),
    re.compile(r"^sp_union_burst$"),
    re.compile(r"^main_skill_\d+$"),
    re.compile(r"^main_skill_evolution_\d+$"),
    re.compile(r"^main_skill_revolution_\d+$"),
    re.compile(r"^sp_skill_\d+$"),
    re.compile(r"^sp_skill_evolution_\d+$"),
    re.compile(r"^ex_skill_\d+$"),
    re.compile(r"^ex_skill_evolution_\d+$"),
)

_SKILL_ACTION_COL_PATTERNS = (
    re.compile(r"^action_\d+$"),
    re.compile(r"^depend_action_\d+$"),
)

DIRECT_UNIT_TABLES = frozenset(
    {
        "unit_data",
        "unit_profile",
        "unit_comments",
        "room_unit_comments",
        "unit_background",
    }
)

# Tuple shape: (base_skill_id, rf_skill_id, unit_id, origin_slot)
RFMetadataTuple = tuple[int, int, int, str]


@dataclass(frozen=True)
class UnitRecord:
    """Minimal canonical unit row persisted into State DB `units`."""

    unit_id: int
    unit_name_jp: str
    folder_slug: str


@dataclass(frozen=True)
class EntryContext:
    """Deterministic routing scope, unit ownership links, RF metadata, and context hash."""

    routing_scope: str
    owner_unit_ids: tuple[int, ...]
    relations: tuple[tuple[int, str], ...]
    rf_metadata: tuple[RFMetadataTuple, ...]
    context_json: str
    context_sha256: str


def _matches_any(name: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pat.match(name) is not None for pat in patterns)


def _list_columns(conn: sqlite3.Connection, table_name: str) -> list[str]:
    rows = conn.execute(f'PRAGMA table_info("{table_name}");').fetchall()
    return [str(r[1]) for r in rows]


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;",
        (table_name,),
    ).fetchone()
    return row is not None


def _to_positive_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


class RelationGraph:
    """In-memory relational ownership graph for a single `derived_v1` Master DB snapshot."""

    def __init__(
        self,
        *,
        units: dict[int, UnitRecord],
        skill_owners: dict[int, set[tuple[int, str]]],
        skill_rf_metadata: dict[int, set[RFMetadataTuple]],
        action_owners: dict[int, set[tuple[int, str]]],
        action_rf_metadata: dict[int, set[RFMetadataTuple]],
    ) -> None:
        self.units = units
        self.skill_owners = skill_owners
        self.skill_rf_metadata = skill_rf_metadata
        self.action_owners = action_owners
        self.action_rf_metadata = action_rf_metadata

    @classmethod
    def from_connection(cls, conn: sqlite3.Connection) -> RelationGraph:
        """Build deterministic unit/skill/action ownership graph from a read-only connection."""
        units: dict[int, UnitRecord] = {}
        unit_cols = set(_list_columns(conn, "unit_data"))
        if "unit_name" in unit_cols:
            unit_rows = conn.execute(
                'SELECT unit_id, unit_name FROM "unit_data" ORDER BY unit_id ASC;'
            ).fetchall()
            for raw_uid, raw_name in unit_rows:
                uid = _to_positive_int(raw_uid)
                if uid is None:
                    continue
                unit_name = str(raw_name) if raw_name is not None else ""
                units[uid] = UnitRecord(
                    unit_id=uid,
                    unit_name_jp=unit_name,
                    folder_slug=f"unit_{uid}",
                )
        else:
            unit_rows = conn.execute(
                'SELECT unit_id FROM "unit_data" ORDER BY unit_id ASC;'
            ).fetchall()
            for (raw_uid,) in unit_rows:
                uid = _to_positive_int(raw_uid)
                if uid is None:
                    continue
                units[uid] = UnitRecord(
                    unit_id=uid,
                    unit_name_jp="",
                    folder_slug=f"unit_{uid}",
                )

        skill_owners: dict[int, set[tuple[int, str]]] = defaultdict(set)
        # Work-queue seeds: (skill_id, unit_id, origin_slot)
        rf_queue: deque[tuple[int, int, str]] = deque()
        visited_propagation: set[tuple[int, int, str]] = set()

        if _table_exists(conn, "unit_skill_data"):
            usd_cols = _list_columns(conn, "unit_skill_data")
            slot_cols = [c for c in usd_cols if _matches_any(c, _UNIT_SKILL_COL_PATTERNS)]
            if "unit_id" in usd_cols and slot_cols:
                select_cols = ", ".join(f'"{c}"' for c in ["unit_id", *slot_cols])
                rows = conn.execute(
                    f'SELECT {select_cols} FROM "unit_skill_data" ORDER BY unit_id ASC;'
                ).fetchall()
                for row in rows:
                    uid = _to_positive_int(row[0])
                    if uid is None or uid not in units:
                        continue
                    for idx, col_name in enumerate(slot_cols, start=1):
                        skill_id = _to_positive_int(row[idx])
                        if skill_id is not None:
                            origin_slot = f"unit_skill:{col_name}"
                            skill_owners[skill_id].add((uid, origin_slot))
                            seed = (skill_id, uid, origin_slot)
                            if seed not in visited_propagation:
                                visited_propagation.add(seed)
                                rf_queue.append(seed)

        skill_rf_metadata: dict[int, set[RFMetadataTuple]] = defaultdict(set)

        # Full closure propagation across optional `unit_skill_data_rf` (fail-closed on schema)
        if _table_exists(conn, "unit_skill_data_rf"):
            rf_cols = set(_list_columns(conn, "unit_skill_data_rf"))
            missing_rf_cols = [c for c in ("skill_id", "rf_skill_id") if c not in rf_cols]
            if missing_rf_cols:
                raise SchemaDriftError(
                    f"Optional table `unit_skill_data_rf` is missing required relationship "
                    f"column(s): {missing_rf_cols}",
                    error_code="SCHEMA_ANCHOR_MISMATCH",
                    detail={
                        "table": "unit_skill_data_rf",
                        "missing_columns": missing_rf_cols,
                    },
                )

            rf_by_src: dict[int, list[int]] = defaultdict(list)
            rf_rows = conn.execute(
                'SELECT skill_id, rf_skill_id FROM "unit_skill_data_rf" '
                "ORDER BY skill_id ASC, rf_skill_id ASC;"
            ).fetchall()
            for raw_src, raw_dst in rf_rows:
                src_sid = _to_positive_int(raw_src)
                dst_sid = _to_positive_int(raw_dst)
                if src_sid is not None and dst_sid is not None and src_sid != dst_sid:
                    rf_by_src[src_sid].append(dst_sid)

            # Complete graph closure via work queue + visited set (handles arbitrary depth & cycles)
            while rf_queue:
                src_sid, uid, origin_slot = rf_queue.popleft()
                for dst_sid in rf_by_src.get(src_sid, ()):
                    skill_owners[dst_sid].add((uid, "unit_skill_rf"))
                    skill_rf_metadata[dst_sid].add((src_sid, dst_sid, uid, origin_slot))
                    next_state = (dst_sid, uid, origin_slot)
                    if next_state not in visited_propagation:
                        visited_propagation.add(next_state)
                        rf_queue.append(next_state)

        action_owners: dict[int, set[tuple[int, str]]] = defaultdict(set)
        action_rf_metadata: dict[int, set[RFMetadataTuple]] = defaultdict(set)
        if _table_exists(conn, "skill_data"):
            sd_cols = _list_columns(conn, "skill_data")
            action_cols = [c for c in sd_cols if _matches_any(c, _SKILL_ACTION_COL_PATTERNS)]
            if "skill_id" in sd_cols and action_cols:
                select_cols = ", ".join(f'"{c}"' for c in ["skill_id", *action_cols])
                rows = conn.execute(
                    f'SELECT {select_cols} FROM "skill_data" ORDER BY skill_id ASC;'
                ).fetchall()
                for row in rows:
                    sid = _to_positive_int(row[0])
                    if sid is None:
                        continue
                    owners = skill_owners.get(sid)
                    rf_meta = skill_rf_metadata.get(sid)
                    if not owners and not rf_meta:
                        continue
                    unique_uids = sorted({uid for uid, _ in owners}) if owners else []
                    for idx, col_name in enumerate(action_cols, start=1):
                        aid = _to_positive_int(row[idx])
                        if aid is not None:
                            rel_type = f"skill_action:{col_name}"
                            for uid in unique_uids:
                                action_owners[aid].add((uid, rel_type))
                            if rf_meta:
                                action_rf_metadata[aid].update(rf_meta)

        return cls(
            units=units,
            skill_owners=dict(skill_owners),
            skill_rf_metadata=dict(skill_rf_metadata),
            action_owners=dict(action_owners),
            action_rf_metadata=dict(action_rf_metadata),
        )

    def sorted_units(self) -> list[UnitRecord]:
        return [self.units[uid] for uid in sorted(self.units)]

    def resolve_context(
        self,
        source_table: str,
        row_data: dict[str, Any],
        *,
        min_ui_char_budget: int | None = None,
    ) -> EntryContext:
        """Compute deterministic routing scope, unit links, RF metadata, and `context_sha256`."""
        relations: set[tuple[int, str]] = set()
        rf_meta: set[RFMetadataTuple] = set()
        routing_scope: str

        if source_table in DIRECT_UNIT_TABLES:
            uid = _to_positive_int(row_data.get("unit_id"))
            if uid is not None and uid in self.units:
                relations.add((uid, source_table))
                routing_scope = "SINGLE_UNIT"
            else:
                routing_scope = "SHARED"
        elif source_table == "skill_data":
            sid = _to_positive_int(row_data.get("skill_id"))
            if sid is not None:
                relations.update(self.skill_owners.get(sid, set()))
                rf_meta.update(self.skill_rf_metadata.get(sid, set()))
            unique_uids = {uid for uid, _ in relations}
            routing_scope = "SINGLE_UNIT" if len(unique_uids) == 1 else "SHARED"
        elif source_table == "skill_action":
            aid = _to_positive_int(row_data.get("action_id"))
            if aid is not None:
                relations.update(self.action_owners.get(aid, set()))
                rf_meta.update(self.action_rf_metadata.get(aid, set()))
            unique_uids = {uid for uid, _ in relations}
            routing_scope = "SINGLE_UNIT" if len(unique_uids) == 1 else "SHARED"
        else:
            routing_scope = "GLOBAL"

        sorted_relations = tuple(sorted(relations))
        sorted_rf_meta = tuple(sorted(rf_meta))
        owner_unit_ids = tuple(sorted({uid for uid, _ in sorted_relations}))
        payload: dict[str, Any] = {
            "category": source_table,
            "min_ui_char_budget": min_ui_char_budget,
            "owner_unit_ids": list(owner_unit_ids),
            "relations": [[uid, rel] for uid, rel in sorted_relations],
            "rf_metadata": [
                {
                    "base_skill_id": base_sid,
                    "origin_slot": slot,
                    "rf_skill_id": rf_sid,
                    "unit_id": uid,
                }
                for base_sid, rf_sid, uid, slot in sorted_rf_meta
            ],
            "routing_scope": routing_scope,
            "source_table": source_table,
        }
        context_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        context_sha256 = hashlib.sha256(context_json.encode("utf-8")).hexdigest()
        return EntryContext(
            routing_scope=routing_scope,
            owner_unit_ids=owner_unit_ids,
            relations=sorted_relations,
            rf_metadata=sorted_rf_meta,
            context_json=context_json,
            context_sha256=context_sha256,
        )
