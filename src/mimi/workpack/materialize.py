"""Deterministic materialization of unambiguous Glossary v4 unit display names."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.db.readonly_snapshot import inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.workpack.binding import is_protected_translation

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
    materialized: int = 0
    already_current: int = 0
    skipped_protected: int = 0
    skipped_worker_owned: int = 0
    deferred_manual_review_keys: int = 0
    deferred_manual_review_entries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "materialized": self.materialized,
            "already_current": self.already_current,
            "skipped_protected": self.skipped_protected,
            "skipped_worker_owned": self.skipped_worker_owned,
            "deferred_manual_review_keys": self.deferred_manual_review_keys,
            "deferred_manual_review_entries": self.deferred_manual_review_entries,
        }


def _resolve_preserved_tables(
    store: WorkspaceStore,
    preserved_optional_tables: set[str] | frozenset[str] | None,
) -> set[str]:
    if preserved_optional_tables is not None:
        return set(preserved_optional_tables)
    try:
        snap = inspect_latest_workspace_snapshot(store)
    except Exception:
        return set()
    return set(snap.preserved_optional_tables) if snap is not None else set()


def materialize_v4_unit_names(
    store: WorkspaceStore,
    *,
    snapshot_id: int,
    preserved_optional_tables: set[str] | frozenset[str] | None = None,
) -> MaterializeResult:
    """Materialize unambiguous Glossary v4 resolved unit names as REVIEWED translations.

    - Only materializes entries with reserved_from_llm_workpack=True and requires_manual_review=False.
    - Defers any key_collapsed_sha group that has an unresolved requires_manual_review sibling
      or conflicting candidate_en values.
    - Never overwrites APPROVED, human-origin, or up-to-date Mimi worker translations.
    - Skips writes for entries belonging to preserved Kyouka-skipped optional tables.
    """
    preserved_set = _resolve_preserved_tables(store, preserved_optional_tables)
    rows = [
        dict(r)
        for r in store.conn.execute(
            """
            SELECT
                e.entry_id, e.source_table, e.source_sha256, e.key_collapsed_sha, e.context_json, e.last_snapshot_id,
                t.en_text, t.status AS tl_status, t.origin AS tl_origin,
                t.source_sha256 AS tl_source_sha256
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
            ORDER BY e.entry_id
            """
        ).fetchall()
    ]

    by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    meta_by_eid: dict[str, V4NameEntryMeta | None] = {}
    for row in rows:
        eid = str(row["entry_id"])
        ksha = str(row["key_collapsed_sha"] or "")
        by_ksha[ksha].append(row)
        meta_by_eid[eid] = parse_v4_name_entry_meta(row)

    res = MaterializeResult(snapshot_id=snapshot_id)
    to_write: list[tuple[str, str, str]] = []
    deferred_keys: set[str] = set()

    for ksha, grp in by_ksha.items():
        has_unresolved_manual_review = False
        manual_eids: list[str] = []
        reserved_candidates: set[str] = set()
        for row in grp:
            if str(row.get("source_table") or "") in preserved_set:
                continue
            eid = str(row["entry_id"])
            meta = meta_by_eid.get(eid)
            if meta is None:
                continue
            if meta.reserved_from_llm_workpack and meta.candidate_en:
                reserved_candidates.add(meta.candidate_en)
            if meta.requires_manual_review:
                manual_eids.append(eid)
                is_approved_current = (
                    str(row.get("tl_status") or "") == "APPROVED"
                    and str(row.get("tl_source_sha256") or "") == str(row["source_sha256"])
                    and bool(str(row.get("en_text") or "").strip())
                )
                if not is_approved_current:
                    has_unresolved_manual_review = True

        if has_unresolved_manual_review:
            if manual_eids:
                deferred_keys.add(ksha)
                res.deferred_manual_review_entries.extend(manual_eids)
            continue

        if len(reserved_candidates) > 1:
            deferred_keys.add(ksha)
            continue

        for row in grp:
            if str(row.get("source_table") or "") in preserved_set:
                continue
            eid = str(row["entry_id"])
            meta = meta_by_eid.get(eid)
            if meta is None or not meta.reserved_from_llm_workpack or meta.requires_manual_review:
                continue
            cand_en = meta.candidate_en
            if not cand_en:
                continue

            cur_status = str(row.get("tl_status") or "")
            cur_origin = str(row.get("tl_origin") or "")
            cur_en = str(row.get("en_text") or "").strip()
            cur_src_sha = str(row.get("tl_source_sha256") or "")
            live_src_sha = str(row["source_sha256"])

            if is_protected_translation(
                cur_status,
                cur_origin,
                source_sha256=cur_src_sha,
                entry_source_sha256=live_src_sha,
            ):
                res.skipped_protected += 1
                continue
            if (
                cur_origin.startswith("worker_")
                and cur_status in ("REVIEWED", "APPROVED")
                and cur_src_sha == live_src_sha
                and cur_en
            ):
                res.skipped_worker_owned += 1
                continue
            if (
                cur_status == "REVIEWED"
                and cur_origin == V4_DETERMINISTIC_ORIGIN
                and cur_src_sha == live_src_sha
                and cur_en == cand_en
            ):
                res.already_current += 1
                continue

            to_write.append((eid, live_src_sha, cand_en))

    res.deferred_manual_review_keys = len(deferred_keys)
    res.deferred_manual_review_entries = sorted(set(res.deferred_manual_review_entries))

    if to_write:
        now = utc_now_iso()
        ref = f"snapshot:{snapshot_id}"
        with store.transaction():
            for eid, src_sha, cand_en in to_write:
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=src_sha,
                    en_text=cand_en,
                    status="REVIEWED",
                    origin=V4_DETERMINISTIC_ORIGIN,
                    origin_ref=ref,
                    validation={"ok": True, "source": V4_DETERMINISTIC_ORIGIN},
                    now_iso=now,
                    allow_overwrite_protected=False,
                )
        res.materialized = len(to_write)

    return res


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


def materialize_v4_shadow_names(
    store: WorkspaceStore,
    *,
    snapshot_id: int,
    preserved_optional_tables: set[str] | frozenset[str] | None = None,
) -> MaterializeResult:
    """Deterministically materialize '<avatar_jp>のシャドウ' enemy names from Glossary v4.

    Handles both plain '<UnitJP>のシャドウ' -> \"<DisplayEN>'s Shadow\" and
    mode variants '<UnitJP>のシャドウ(モードN)' -> \"<DisplayEN>'s Shadow (Mode N)\",
    respecting protected APPROVED/human rows, worker-owned rows, v4 name constraints,
    and preserved Kyouka-skipped optional tables.
    """
    preserved_set = _resolve_preserved_tables(store, preserved_optional_tables)
    rows = [
        dict(r)
        for r in store.conn.execute(
            """
            SELECT
                e.entry_id, e.source_table, e.field_path, e.decoded_jp,
                e.source_sha256, e.key_collapsed_sha, e.context_json, e.last_snapshot_id,
                t.en_text, t.status AS tl_status, t.origin AS tl_origin,
                t.source_sha256 AS tl_source_sha256
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
            ORDER BY e.entry_id
            """
        ).fetchall()
    ]

    # Build unambiguous JP -> EN display mapping strictly from resolved unit_data/profile/background names.
    cand_by_jp: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if row["source_table"] not in ("unit_data", "unit_profile", "unit_background"):
            continue
        if row["field_path"] != "unit_name":
            continue
        meta = parse_v4_name_entry_meta(row)
        if meta is None or not meta.reserved_from_llm_workpack or meta.requires_manual_review or not meta.candidate_en:
            continue
        cand_by_jp[str(row["decoded_jp"]).strip()].add(meta.candidate_en)

    avatar_jp_to_en: dict[str, str] = {
        jp: next(iter(ens)) for jp, ens in cand_by_jp.items() if len(ens) == 1
    }

    res = MaterializeResult(snapshot_id=snapshot_id)
    if not avatar_jp_to_en:
        return res

    by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    meta_by_eid: dict[str, V4NameEntryMeta | None] = {}
    for row in rows:
        eid = str(row["entry_id"])
        ksha = str(row["key_collapsed_sha"] or "")
        by_ksha[ksha].append(row)
        meta_by_eid[eid] = parse_v4_name_entry_meta(row)

    to_write: list[tuple[str, str, str]] = []
    deferred_keys: set[str] = set()

    for ksha, grp in by_ksha.items():
        shadow_rows = [
            r for r in grp if (str(r["source_table"]), str(r["field_path"])) in _SHADOW_NAME_FIELDS
        ]
        if not shadow_rows:
            continue
        shadow_ens = {
            en
            for r in shadow_rows
            if (en := _match_shadow_enemy_en(str(r["decoded_jp"]), avatar_jp_to_en)) is not None
        }
        if len(shadow_ens) != 1:
            continue
        cand_en = next(iter(shadow_ens))

        nc = summarize_v4_key_name_constraints(grp, meta_by_eid)
        if nc.manual_review_entry_ids:
            deferred_keys.add(ksha)
            res.deferred_manual_review_entries.extend(nc.manual_review_entry_ids)
            continue
        if nc.reserved_candidates and (
            len(nc.reserved_candidates) > 1 or nc.reserved_candidates[0] != cand_en
        ):
            deferred_keys.add(ksha)
            continue

        has_divergent_sibling = any(
            (
                is_protected_translation(
                    str(r.get("tl_status") or ""),
                    str(r.get("tl_origin") or ""),
                    source_sha256=str(r.get("tl_source_sha256") or ""),
                    entry_source_sha256=str(r["source_sha256"]),
                )
                or (
                    (str(r["source_table"]), str(r["field_path"])) not in _SHADOW_NAME_FIELDS
                    and str(r.get("tl_status") or "") in ("REVIEWED", "APPROVED")
                    and str(r.get("tl_source_sha256") or "") == str(r["source_sha256"])
                )
            )
            and bool(str(r.get("en_text") or "").strip())
            and str(r.get("en_text") or "").strip() != cand_en
            for r in grp
        )
        if has_divergent_sibling:
            res.skipped_protected += len(shadow_rows)
            continue

        for row in shadow_rows:
            if str(row.get("source_table") or "") in preserved_set:
                continue
            if _match_shadow_enemy_en(str(row["decoded_jp"]), avatar_jp_to_en) != cand_en:
                continue
            eid = str(row["entry_id"])
            cur_status = str(row.get("tl_status") or "")
            cur_origin = str(row.get("tl_origin") or "")
            cur_en = str(row.get("en_text") or "").strip()
            cur_src_sha = str(row.get("tl_source_sha256") or "")
            live_src_sha = str(row["source_sha256"])

            if is_protected_translation(
                cur_status,
                cur_origin,
                source_sha256=cur_src_sha,
                entry_source_sha256=live_src_sha,
            ):
                res.skipped_protected += 1
                continue
            if (
                cur_origin.startswith("worker_")
                and cur_status in ("REVIEWED", "APPROVED")
                and cur_src_sha == live_src_sha
                and cur_en
            ):
                res.skipped_worker_owned += 1
                continue
            if (
                cur_status == "REVIEWED"
                and cur_origin == V4_SHADOW_DETERMINISTIC_ORIGIN
                and cur_src_sha == live_src_sha
                and cur_en == cand_en
            ):
                res.already_current += 1
                continue

            to_write.append((eid, live_src_sha, cand_en))

    res.deferred_manual_review_keys = len(deferred_keys)
    res.deferred_manual_review_entries = sorted(set(res.deferred_manual_review_entries))

    if to_write:
        now = utc_now_iso()
        ref = f"snapshot:{snapshot_id}"
        with store.transaction():
            for eid, src_sha, cand_en in to_write:
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=src_sha,
                    en_text=cand_en,
                    status="REVIEWED",
                    origin=V4_SHADOW_DETERMINISTIC_ORIGIN,
                    origin_ref=ref,
                    validation={"ok": True, "source": V4_SHADOW_DETERMINISTIC_ORIGIN},
                    now_iso=now,
                    allow_overwrite_protected=False,
                )
        res.materialized = len(to_write)

    return res
