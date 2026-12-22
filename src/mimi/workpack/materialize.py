"""Deterministic materialization of unambiguous Glossary v4 unit display names."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.workpack.binding import is_protected_translation

V4_DETERMINISTIC_ORIGIN = "glossary_v4_deterministic"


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


def materialize_v4_unit_names(
    store: WorkspaceStore,
    *,
    snapshot_id: int,
) -> MaterializeResult:
    """Materialize unambiguous Glossary v4 resolved unit names as REVIEWED translations.

    - Only materializes entries with reserved_from_llm_workpack=True and requires_manual_review=False.
    - Defers any key_collapsed_sha group that has an unresolved requires_manual_review sibling
      or conflicting candidate_en values.
    - Never overwrites APPROVED, human-origin, or up-to-date Mimi worker translations.
    """
    rows = [
        dict(r)
        for r in store.conn.execute(
            """
            SELECT
                e.entry_id, e.source_sha256, e.key_collapsed_sha, e.context_json, e.last_snapshot_id,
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
