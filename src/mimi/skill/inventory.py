"""Playable skill-popup inventory, ordered action-occurrence extraction, collisions, and census."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.extract.relations import _as_int, collect_playable_evidence
from mimi.progress import ProgressReporter, get_progress

from .assembly import (
    assemble_skill_popup,
    decode_skill_action_text,
    detect_text_hazards,
    scan_braced_tokens,
)
from .provenance import SkillDbProvenance, validate_skill_derived_db

# Explicit deterministic unit_skill_data slot ordering (never PRAGMA table_info lexicographic order)
# Each tuple: (column_name, slot_kind, is_evolution, is_revolution)
CANONICAL_UNIT_SKILL_SLOTS: tuple[tuple[str, str, bool, bool], ...] = (
    ("union_burst", "ub", False, False),
    ("union_burst_evolution", "ub", True, False),
    ("sp_union_burst", "sp", False, False),
    *((f"main_skill_{i}", "main", False, False) for i in range(1, 11)),
    ("main_skill_evolution_1", "main", True, False),
    ("main_skill_evolution_2", "main", True, False),
    ("main_skill_revolution_1", "main", False, True),
    ("sp_skill_1", "sp", False, False),
    ("sp_skill_2", "sp", False, False),
    ("sp_skill_3", "sp", False, False),
    ("sp_skill_evolution_1", "sp", True, False),
    ("sp_skill_revolution_1", "sp", False, True),
    ("ex_skill_1", "ex", False, False),
    ("ex_skill_evolution_1", "ex", True, False),
)

_ACTION_PARAM_COLS: tuple[str, ...] = (
    "action_type",
    "class_id",
    "action_detail_1",
    "action_detail_2",
    "action_detail_3",
    *(f"action_value_{i}" for i in range(1, 8)),
    "target_assignment",
    "target_area",
    "target_range",
    "target_type",
    "target_number",
    "target_count",
)


@dataclass(slots=True)
class SkillInventoryResult:
    provenance: SkillDbProvenance
    popups: list[dict[str, Any]] = field(default_factory=list)
    collision_groups_by_form: dict[str, dict[str, Any]] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    census: dict[str, Any] = field(default_factory=dict)

    def to_manifest(self) -> dict[str, Any]:
        return {
            **self.provenance.manifest_stamp(),
            "provenance": self.provenance.to_dict(),
            "census": self.census,
            "diagnostics": self.diagnostics,
            "collision_groups_by_form": self.collision_groups_by_form,
            "popups": self.popups,
        }


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_optional_unit_en_names(glossary_path: Path | None) -> dict[str, str]:
    """Best-effort, read-only JP->EN unit name lookup without locking to v2/v3 profiles."""
    if glossary_path is None or not glossary_path.is_file():
        return {}
    try:
        data = json.loads(glossary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    # v3 glossary entries list
    entries = data.get("entries")
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            jp = str(item.get("jp") or "").strip()
            en = str(item.get("en") or item.get("preferred_en") or "").strip()
            if jp and en and jp not in out:
                out[jp] = en
    # v2 glossary characters mapping / list
    chars = data.get("characters")
    if isinstance(chars, dict):
        for jp, val in chars.items():
            if isinstance(val, str) and val.strip():
                out.setdefault(str(jp).strip(), val.strip())
            elif isinstance(val, dict):
                en = str(val.get("en") or val.get("preferred_en") or "").strip()
                if en:
                    out.setdefault(str(jp).strip(), en)
    elif isinstance(chars, list):
        for item in chars:
            if not isinstance(item, dict):
                continue
            jp = str(item.get("jp") or "").strip()
            en = str(item.get("en") or item.get("preferred_en") or "").strip()
            if jp and en:
                out.setdefault(jp, en)
    return out


def _extract_action_params(sa_row: dict[str, Any]) -> dict[str, Any]:
    return {col: sa_row.get(col) for col in _ACTION_PARAM_COLS}


def _build_collision_index(
    popups: list[dict[str, Any]],
    *,
    form: str,
) -> dict[str, Any]:
    """Compute corpus-wide collision groups for either 'initial' or 'retry' lookup form."""
    sha_key = f"{form}_lookup_sha256"
    tpl_key = f"{form}_lookup_template"
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for p in popups:
        if p["assembly_status"] == "EMPTY_NO_VISIBLE_ACTIONS":
            continue
        sha = p[sha_key]
        if not sha:
            continue
        buckets[str(sha)].append(p)

    shared_groups: list[dict[str, Any]] = []
    for sha, members in buckets.items():
        unique_sids = sorted({int(m["skill_id"]) for m in members})
        unique_uids = sorted({int(m["unit_id"]) for m in members})
        slot_kinds = sorted({str(m["slot_kind"]) for m in members})
        cast_times = sorted(
            {
                float(m["skill_cast_time"])
                for m in members
                if m["skill_cast_time"] is not None
            }
        )
        layouts = {tuple(m["capture_layout_signature"]) for m in members}
        action_type_seqs = sorted(
            {
                tuple(
                    int(o["action_params"]["action_type"])
                    for o in m["occurrences"]
                    if o["visibility"] == "VISIBLE" and o["action_params"] is not None
                )
                for m in members
            }
        )
        param_fingerprints = {
            _canonical_sha256(
                {
                    "skill_cast_time": m["skill_cast_time"],
                    "skill_area_width": m["skill_area_width"],
                    "visible_params": [
                        o["action_params"]
                        for o in m["occurrences"]
                        if o["visibility"] == "VISIBLE"
                    ],
                }
            )
            for m in members
        }
        summary = {
            "lookup_sha256": sha,
            "group_size": len(members),
            "is_shared": len(members) > 1,
            "unique_skill_ids": unique_sids,
            "unique_unit_ids": unique_uids,
            "slot_kinds": slot_kinds,
            "cast_times_distinct": cast_times,
            "action_types_distinct": [list(seq) for seq in action_type_seqs],
            "action_params_identical": len(param_fingerprints) <= 1,
            "capture_layouts_consistent": len(layouts) <= 1,
        }
        for m in members:
            m["collision_summary"][form] = dict(summary)
        if len(members) > 1:
            shared_groups.append(
                {
                    **summary,
                    "lookup_template": members[0][tpl_key],
                    "popup_ids": [m["popup_id"] for m in members],
                }
            )

    shared_groups.sort(key=lambda g: (-int(g["group_size"]), str(g["lookup_sha256"])))
    cast_divergent = sum(1 for g in shared_groups if len(g["cast_times_distinct"]) > 1)
    param_divergent = sum(1 for g in shared_groups if not g["action_params_identical"])
    return {
        "unique_lookup_count": len(buckets),
        "shared_group_count": len(shared_groups),
        "cast_time_divergent_groups": cast_divergent,
        "param_divergent_groups": param_divergent,
        "shared_groups": shared_groups,
    }


def _scan_full_table_hazards(
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """Scan all rows (playable + non-playable) of skill_action and skill_data for character hazards."""
    out: dict[str, Any] = {}
    queries: tuple[tuple[str, str], ...] = (
        ("skill_action.description", "SELECT action_id AS rid, description AS txt FROM skill_action"),
        ("skill_action.level_up_disp", "SELECT action_id AS rid, level_up_disp AS txt FROM skill_action"),
        ("skill_data.description", "SELECT skill_id AS rid, description AS txt FROM skill_data"),
    )
    for label, sql in queries:
        counts: Counter[str] = Counter()
        samples: dict[str, list[dict[str, Any]]] = defaultdict(list)
        nonempty = 0
        for row in conn.execute(sql):
            raw = row["txt"]
            if not isinstance(raw, str) or not raw:
                continue
            nonempty += 1
            if "\\n" in raw:
                counts["has_literal_backslash_n"] += 1
            dec = decode_skill_action_text(raw)
            hazards = detect_text_hazards(dec)
            nums, _unsup = scan_braced_tokens(dec)
            if any(t["placeholder_key"] != "0" for t in nums):
                counts["has_nonzero_placeholder"] += 1
                if len(samples["has_nonzero_placeholder"]) < 3:
                    samples["has_nonzero_placeholder"].append({"id": int(row["rid"]), "preview": raw[:80]})
            for k, hit in hazards.items():
                if hit:
                    counts[k] += 1
                    if k in (
                        "has_u203b",
                        "has_ascii_lbracket",
                        "has_cr",
                        "has_lf",
                        "has_u3000",
                        "has_unsupported_brace",
                    ) and len(samples[k]) < 3:
                        samples[k].append({"id": int(row["rid"]), "preview": raw[:80]})
        out[label] = {
            "nonempty_rows": nonempty,
            "hazard_counts": dict(sorted(counts.items())),
            "samples": dict(sorted(samples.items())),
        }
    return out


def _build_corpus_census(
    conn: sqlite3.Connection,
    *,
    playable_unit_count: int,
    slot_usage: Counter[str],
    rf_rows: list[dict[str, Any]],
    popups: list[dict[str, Any]],
    diagnostics: dict[str, Any],
    collision_groups_by_form: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Build compact playable + full-table corpus census."""
    unique_playable_skills = {int(p["skill_id"]) for p in popups}
    direct_count = sum(1 for p in popups if not p["is_rf"])
    rf_popup_count = sum(1 for p in popups if p["is_rf"])
    status_counts = Counter(str(p["assembly_status"]) for p in popups)
    slot_kind_counts = Counter(str(p["slot_kind"]) for p in popups)

    max_slot_dist: Counter[int] = Counter()
    placeholder_idx_counts: Counter[str] = Counter()
    playable_hazards: Counter[str] = Counter()
    cross_action_repeat_skills = 0
    same_action_repeat_occurrences = 0
    action_nonempty_desc = 0
    action_empty_desc = 0
    action_with_level_up_disp = 0
    depend_nonzero_slots = 0
    static_1_5_actions: set[int] = set()
    static_6_20_actions: set[int] = set()
    seen_skill_ids_for_action_stats: set[int] = set()

    for p in popups:
        sid = int(p["skill_id"])
        hazards = p["lookup_hazards"]
        for hk, hit in hazards.items():
            if hit:
                playable_hazards[hk] += 1
        if p["retry_excluded"]:
            playable_hazards["retry_excluded_popups"] += 1
        if p["has_lf_divergence"]:
            playable_hazards["lf_divergent_popups"] += 1

        if sid in seen_skill_ids_for_action_stats:
            continue
        seen_skill_ids_for_action_stats.add(sid)

        action_slots = [int(o["slot_index"]) for o in p["occurrences"] if int(o["action_id"]) > 0]
        if action_slots:
            max_slot_dist[max(action_slots)] += 1

        skill_pkey_occ_counts: Counter[str] = Counter()
        for occ in p["occurrences"]:
            if int(occ["depend_action_id"]) > 0:
                depend_nonzero_slots += 1
            if occ["level_up_disp_raw"]:
                action_with_level_up_disp += 1
            if occ["visibility"] == "VISIBLE":
                action_nonempty_desc += 1
                toks = occ["local_tokens"]
                if not toks:
                    if int(occ["slot_index"]) <= 5:
                        static_1_5_actions.add(int(occ["action_id"]))
                    else:
                        static_6_20_actions.add(int(occ["action_id"]))
                else:
                    local_c = Counter(str(t["placeholder_key"]) for t in toks)
                    for pk, cnt in local_c.items():
                        placeholder_idx_counts[pk] += cnt
                        skill_pkey_occ_counts[pk] += 1
                    if any(cnt > 1 for cnt in local_c.values()):
                        same_action_repeat_occurrences += 1
            elif occ["visibility"] == "HIDDEN_EMPTY_DESC":
                action_empty_desc += 1

        if any(cnt > 1 for cnt in skill_pkey_occ_counts.values()):
            cross_action_repeat_skills += 1

    rf_min_lv_dist = Counter(int(r["min_lv"]) for r in rf_rows if r["min_lv"] is not None)
    rf_max_lv_dist = Counter(int(r["max_lv"]) for r in rf_rows if r["max_lv"] is not None)
    rf_src_counts = Counter(int(r["skill_id"]) for r in rf_rows)
    rf_chains = sum(1 for r in rf_rows if int(r["rf_skill_id"]) in rf_src_counts)

    return {
        "playable": {
            "playable_unit_count": playable_unit_count,
            "popup_record_count": len(popups),
            "direct_popup_count": direct_count,
            "rf_popup_count": rf_popup_count,
            "unique_playable_skill_ids": len(unique_playable_skills),
            "assembly_status_counts": dict(sorted(status_counts.items())),
            "slot_kind_counts": dict(sorted(slot_kind_counts.items())),
            "slot_usage_counts": dict(sorted(slot_usage.items())),
            "max_action_slot_used_dist": {str(k): v for k, v in sorted(max_slot_dist.items())},
            "skills_using_slots_6_to_20": sum(v for k, v in max_slot_dist.items() if k > 5),
            "action_nonempty_desc_count": action_nonempty_desc,
            "action_empty_desc_count": action_empty_desc,
            "action_with_level_up_disp_count": action_with_level_up_disp,
            "depend_nonzero_slots": depend_nonzero_slots,
            "static_action_ids_slots_1_to_5": len(static_1_5_actions),
            "static_action_ids_new_in_slots_6_to_20": len(static_6_20_actions - static_1_5_actions),
            "placeholder_index_counts": dict(sorted(placeholder_idx_counts.items())),
            "same_action_repeat_placeholder_occurrences": same_action_repeat_occurrences,
            "skills_with_cross_action_repeated_placeholder": cross_action_repeat_skills,
            "hazard_counts": dict(sorted(playable_hazards.items())),
            "rf_table_stats": {
                "total_rows": len(rf_rows),
                "min_lv_dist": {str(k): v for k, v in sorted(rf_min_lv_dist.items())},
                "max_lv_dist": {str(k): v for k, v in sorted(rf_max_lv_dist.items())},
                "multi_interval_base_skills": sum(1 for c in rf_src_counts.values() if c > 1),
                "chained_rf_rows": rf_chains,
            },
            "diagnostics_counts": {k: len(v) for k, v in diagnostics.items()},
            "collisions": {
                form: {
                    "unique_lookup_count": info["unique_lookup_count"],
                    "shared_group_count": info["shared_group_count"],
                    "cast_time_divergent_groups": info["cast_time_divergent_groups"],
                    "param_divergent_groups": info["param_divergent_groups"],
                }
                for form, info in collision_groups_by_form.items()
            },
        },
        "full_tables": _scan_full_table_hazards(conn),
    }


def build_skill_inventory(
    conn: sqlite3.Connection,
    db_path: Path,
    *,
    ref_master_db_path: Path | None = None,
    glossary_path: Path | None = None,
    progress: ProgressReporter | None = None,
) -> SkillInventoryResult:
    """Validate derived DB provenance and build deterministic playable skill-popup inventory & census."""
    prog = get_progress(progress)
    with prog.stage("Validating MasterDB skill schema"):
        provenance = validate_skill_derived_db(
            conn,
            db_path,
            ref_master_db_path=ref_master_db_path,
        )

    # 1. Exact playable gating matching relations.py (PlayableEvidence.is_playable with has_comment)
    evidence = collect_playable_evidence(conn)
    en_names = _load_optional_unit_en_names(glossary_path)
    playable_units: dict[int, dict[str, Any]] = {}
    ud_cols = {str(r[1]) for r in conn.execute('PRAGMA table_info("unit_data")').fetchall()}
    comment_expr = "comment" if "comment" in ud_cols else "'' AS comment"
    for r in conn.execute(
        f"SELECT unit_id, unit_name, {comment_expr} FROM unit_data ORDER BY unit_id"
    ):
        uid = int(r["unit_id"])
        has_comment = bool(str(r["comment"] or "").strip())
        if not evidence.is_playable(uid, has_comment=has_comment):
            continue
        name_jp = str(r["unit_name"] or "").strip()
        playable_units[uid] = {
            "unit_id": uid,
            "unit_name_jp": name_jp,
            "unit_name_en": en_names.get(name_jp, ""),
        }

    # 2. Load RF upgrade edges (ordered by id for determinism)
    rf_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT id, skill_id, rf_skill_id, min_lv, max_lv FROM unit_skill_data_rf ORDER BY id"
        ).fetchall()
    ]
    rf_by_skill: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for rf in rf_rows:
        src = _as_int(rf["skill_id"])
        dst = _as_int(rf["rf_skill_id"])
        if src is not None and dst is not None and src > 0 and dst > 0:
            rf_by_skill[src].append(
                {
                    "rf_row_id": int(rf["id"]),
                    "from_skill_id": src,
                    "to_skill_id": dst,
                    "min_lv": _as_int(rf["min_lv"]),
                    "max_lv": _as_int(rf["max_lv"]),
                }
            )

    # 3. Walk unit_skill_data in deterministic unit_id + canonical slot order, coalescing RF paths per target skill
    slot_meta_by_name = {
        name: (kind, is_evo, is_rev) for name, kind, is_evo, is_rev in CANONICAL_UNIT_SKILL_SLOTS
    }
    select_usd_cols = ", ".join(
        f'"{c}"' for c in ("unit_id", *(name for name, _, _, _ in CANONICAL_UNIT_SKILL_SLOTS))
    )

    slot_usage: Counter[str] = Counter()
    owner_entries: list[dict[str, Any]] = []
    skill_to_owners: dict[int, list[dict[str, Any]]] = defaultdict(list)
    rf_cycles: list[dict[str, Any]] = []

    for r in conn.execute(f"SELECT {select_usd_cols} FROM unit_skill_data ORDER BY unit_id"):
        uid = _as_int(r["unit_id"])
        if uid is None or uid not in playable_units:
            continue
        for slot_name, slot_kind, is_evo, is_rev in CANONICAL_UNIT_SKILL_SLOTS:
            base_sid = _as_int(r[slot_name])
            if base_sid is None or base_sid <= 0:
                continue
            slot_usage[slot_name] += 1
            entry_direct = {
                "unit_id": uid,
                "slot_name": slot_name,
                "slot_kind": slot_kind,
                "is_evolution": is_evo,
                "is_revolution": is_rev,
                "is_rf": False,
                "skill_id": base_sid,
                "rf_paths": [],
            }
            owner_entries.append(entry_direct)
            skill_to_owners[base_sid].append({"unit_id": uid, "slot_name": slot_name, "is_rf": False})

            # BFS RF upgrades with per-chain cycle protection; coalesce multiple intervals targeting same skill_id
            rf_targets: dict[int, list[list[dict[str, Any]]]] = defaultdict(list)
            queue: deque[tuple[int, list[dict[str, Any]], frozenset[int]]] = deque(
                [(base_sid, [], frozenset({base_sid}))]
            )
            while queue:
                cur_sid, chain, visited = queue.popleft()
                for edge in rf_by_skill.get(cur_sid, ()):
                    dst = int(edge["to_skill_id"])
                    if dst in visited:
                        rf_cycles.append(
                            {
                                "unit_id": uid,
                                "slot_name": slot_name,
                                "base_skill_id": base_sid,
                                "from_skill_id": cur_sid,
                                "to_skill_id": dst,
                                "rf_row_id": edge["rf_row_id"],
                            }
                        )
                        continue
                    new_chain = [*chain, edge]
                    rf_targets[dst].append(new_chain)
                    queue.append((dst, new_chain, visited | {dst}))

            for rf_sid in sorted(rf_targets):
                chains = sorted(
                    rf_targets[rf_sid],
                    key=lambda ch: tuple((int(e["rf_row_id"]), int(e["min_lv"] or 0)) for e in ch),
                )
                sk_kind, sk_evo, sk_rev = slot_meta_by_name[slot_name]
                owner_entries.append(
                    {
                        "unit_id": uid,
                        "slot_name": slot_name,
                        "slot_kind": sk_kind,
                        "is_evolution": sk_evo,
                        "is_revolution": sk_rev,
                        "is_rf": True,
                        "skill_id": rf_sid,
                        "rf_paths": chains,
                    }
                )
                skill_to_owners[rf_sid].append(
                    {"unit_id": uid, "slot_name": slot_name, "is_rf": True}
                )

    # 4. Cache only referenced skill_data and skill_action rows (read-only)
    needed_sids = sorted({int(e["skill_id"]) for e in owner_entries})
    sd_cache: dict[int, dict[str, Any]] = {}
    if needed_sids:
        sd_select = ", ".join(
            f'"{c}"'
            for c in (
                "skill_id",
                "name",
                "description",
                "skill_type",
                "skill_cast_time",
                "skill_area_width",
                *(f"action_{i}" for i in range(1, 21)),
                *(f"depend_action_{i}" for i in range(1, 21)),
            )
        )
        for r in conn.execute(f"SELECT {sd_select} FROM skill_data"):
            sid = int(r["skill_id"])
            if sid in skill_to_owners:
                sd_cache[sid] = dict(r)

    needed_aids: set[int] = set()
    for sd in sd_cache.values():
        for i in range(1, 21):
            a = _as_int(sd.get(f"action_{i}"))
            if a is not None and a > 0:
                needed_aids.add(a)

    sa_cache: dict[int, dict[str, Any]] = {}
    if needed_aids:
        sa_select = ", ".join(
            f'"{c}"' for c in ("action_id", "description", "level_up_disp", *_ACTION_PARAM_COLS)
        )
        for r in conn.execute(f"SELECT {sa_select} FROM skill_action"):
            aid = int(r["action_id"])
            if aid in needed_aids:
                sa_cache[aid] = dict(r)

    # 5. Assemble ordered occurrences and popup records
    missing_skill_data_ids: set[int] = set()
    missing_skill_action_ids: set[int] = set()
    duplicate_action_slot_skills: dict[int, list[int]] = {}
    gap_action_slot_skills: dict[int, list[int]] = {}
    depend_only_slots: dict[tuple[int, int, int], dict[str, Any]] = {}
    external_depend_refs: dict[tuple[int, int, int], dict[str, Any]] = {}
    held_popups: list[dict[str, Any]] = []
    popups: list[dict[str, Any]] = []

    bar = prog.bar("Scanning skill popups", len(owner_entries), unit="popups")
    bar.__enter__()
    _bar_exc: tuple[Any, Any, Any] = (None, None, None)
    try:
      for entry in owner_entries:
        bar.update(1)
        uid = int(entry["unit_id"])
        uinfo = playable_units[uid]
        slot_name = str(entry["slot_name"])
        sid = int(entry["skill_id"])
        display_variant = "default"
        owner_path_id = f"u{uid}:{slot_name}:s{sid}"
        popup_id = f"{owner_path_id}:{display_variant}"

        sd = sd_cache.get(sid)
        if sd is None:
            missing_skill_data_ids.add(sid)
            popup_rec = {
                "popup_id": popup_id,
                "owner_path_id": owner_path_id,
                "display_variant": display_variant,
                "unit_id": uid,
                "unit_name_jp": uinfo["unit_name_jp"],
                "unit_name_en": uinfo["unit_name_en"],
                "slot_name": slot_name,
                "slot_kind": entry["slot_kind"],
                "is_evolution": entry["is_evolution"],
                "is_revolution": entry["is_revolution"],
                "is_rf": entry["is_rf"],
                "rf_paths": entry["rf_paths"],
                "skill_id": sid,
                "skill_name_jp": "",
                "skill_desc_jp": "",
                "skill_type": None,
                "skill_cast_time": None,
                "skill_area_width": None,
                "content_sha256": _canonical_sha256({"missing_skill_id": sid}),
                "assembly_status": "HELD",
                "hold_reasons": ["missing_skill_data_row"],
                "plate_count_after_fold": 0,
                "initial_lookup_template": "",
                "initial_lookup_sha256": "",
                "retry_excluded": False,
                "retry_exclusion_reasons": [],
                "retry_lookup_template": "",
                "retry_lookup_sha256": "",
                "has_lf_divergence": False,
                "predicted_lookup_form": "retry",
                "predicted_lookup_template": "",
                "predicted_lookup_sha256": "",
                "lookup_hazards": {},
                "captures": [],
                "capture_layout_signature": [],
                "unsupported_braces": [],
                "occurrences": [],
                "collision_summary": {"initial": None, "retry": None},
            }
            popups.append(popup_rec)
            held_popups.append({"popup_id": popup_id, "skill_id": sid, "hold_reasons": ["missing_skill_data_row"]})
            continue

        # Strict numeric slot order 1..20 (immune to physical column order or action_10 < action_2)
        action_ids_in_slots = [int(_as_int(sd.get(f"action_{i}")) or 0) for i in range(1, 21)]
        dep_ids_in_slots = [int(_as_int(sd.get(f"depend_action_{i}")) or 0) for i in range(1, 21)]
        nonzero_slot_indices = [i for i, aid in enumerate(action_ids_in_slots, 1) if aid > 0]
        nonzero_aids = [aid for aid in action_ids_in_slots if aid > 0]
        aid_set = set(nonzero_aids)

        if nonzero_slot_indices and nonzero_slot_indices != list(range(1, len(nonzero_slot_indices) + 1)):
            gap_action_slot_skills[sid] = nonzero_slot_indices
        if len(nonzero_aids) != len(aid_set):
            duplicate_action_slot_skills[sid] = nonzero_aids

        occurrences: list[dict[str, Any]] = []
        for slot_index in range(1, 21):
            aid = action_ids_in_slots[slot_index - 1]
            dep_id = dep_ids_in_slots[slot_index - 1]
            if aid <= 0 and dep_id <= 0:
                continue

            occurrence_id = f"{owner_path_id}:slot{slot_index}"
            dep_in_skill: bool | None = (dep_id in aid_set) if dep_id > 0 else None
            if dep_id > 0 and aid <= 0:
                depend_only_slots[(sid, slot_index, dep_id)] = {
                    "skill_id": sid,
                    "slot_index": slot_index,
                    "depend_action_id": dep_id,
                }
            if dep_id > 0 and dep_id not in aid_set:
                external_depend_refs[(sid, slot_index, dep_id)] = {
                    "skill_id": sid,
                    "slot_index": slot_index,
                    "action_id": aid,
                    "depend_action_id": dep_id,
                }

            if aid <= 0:
                occurrences.append(
                    {
                        "occurrence_id": occurrence_id,
                        "slot_index": slot_index,
                        "action_id": 0,
                        "depend_action_id": dep_id,
                        "depend_target_in_skill": dep_in_skill,
                        "visibility": "HIDDEN_DEPEND_ONLY",
                        "visibility_reason": "action_id_is_zero_depend_link_only",
                        "raw_description": "",
                        "decoded_description": "",
                        "normalized_initial_fragment": "",
                        "normalized_retry_fragment": None,
                        "level_up_disp_raw": "",
                        "action_params": None,
                        "local_tokens": [],
                        "unsupported_braces": [],
                        "rich_tags": [],
                        "initial_span": None,
                        "retry_span": None,
                    }
                )
                continue

            sa = sa_cache.get(aid)
            if sa is None:
                missing_skill_action_ids.add(aid)
                occurrences.append(
                    {
                        "occurrence_id": occurrence_id,
                        "slot_index": slot_index,
                        "action_id": aid,
                        "depend_action_id": dep_id,
                        "depend_target_in_skill": dep_in_skill,
                        "visibility": "UNRESOLVED_MISSING_ACTION",
                        "visibility_reason": "missing_skill_action_row",
                        "raw_description": "",
                        "decoded_description": "",
                        "normalized_initial_fragment": "",
                        "normalized_retry_fragment": None,
                        "level_up_disp_raw": "",
                        "action_params": None,
                        "local_tokens": [],
                        "unsupported_braces": [],
                        "rich_tags": [],
                        "initial_span": None,
                        "retry_span": None,
                    }
                )
                continue

            raw_desc = str(sa.get("description") or "")
            decoded_desc = decode_skill_action_text(raw_desc)
            level_up_raw = str(sa.get("level_up_disp") or "")
            params = _extract_action_params(sa)

            if decoded_desc.strip():
                vis = "VISIBLE"
                vis_reason = "non_empty_action_description"
            else:
                vis = "HIDDEN_EMPTY_DESC"
                vis_reason = "empty_action_description"

            occurrences.append(
                {
                    "occurrence_id": occurrence_id,
                    "slot_index": slot_index,
                    "action_id": aid,
                    "depend_action_id": dep_id,
                    "depend_target_in_skill": dep_in_skill,
                    "visibility": vis,
                    "visibility_reason": vis_reason,
                    "raw_description": raw_desc,
                    "decoded_description": decoded_desc,
                    "normalized_initial_fragment": "",
                    "normalized_retry_fragment": None,
                    "level_up_disp_raw": level_up_raw,
                    "action_params": params,
                    "local_tokens": [],
                    "unsupported_braces": [],
                    "rich_tags": [],
                    "initial_span": None,
                    "retry_span": None,
                }
            )

        assembled = assemble_skill_popup(occurrences)
        lookup_info = assembled["lookup"]

        # Content hash includes numeric skill/action metadata so balance patches invalidate stale TL
        content_sha = _canonical_sha256(
            {
                "skill_id": sid,
                "skill_type": sd.get("skill_type"),
                "skill_cast_time": sd.get("skill_cast_time"),
                "skill_area_width": sd.get("skill_area_width"),
                "occurrences": [
                    {
                        "slot_index": o["slot_index"],
                        "action_id": o["action_id"],
                        "depend_action_id": o["depend_action_id"],
                        "raw_description": o["raw_description"],
                        "level_up_disp_raw": o["level_up_disp_raw"],
                        "action_params": o["action_params"],
                    }
                    for o in occurrences
                ],
            }
        )

        popup_rec = {
            "popup_id": popup_id,
            "owner_path_id": owner_path_id,
            "display_variant": display_variant,
            "unit_id": uid,
            "unit_name_jp": uinfo["unit_name_jp"],
            "unit_name_en": uinfo["unit_name_en"],
            "slot_name": slot_name,
            "slot_kind": entry["slot_kind"],
            "is_evolution": entry["is_evolution"],
            "is_revolution": entry["is_revolution"],
            "is_rf": entry["is_rf"],
            "rf_paths": entry["rf_paths"],
            "skill_id": sid,
            "skill_name_jp": str(sd.get("name") or ""),
            "skill_desc_jp": str(sd.get("description") or ""),
            "skill_type": sd.get("skill_type"),
            "skill_cast_time": sd.get("skill_cast_time"),
            "skill_area_width": sd.get("skill_area_width"),
            "content_sha256": content_sha,
            "assembly_status": assembled["assembly_status"],
            "hold_reasons": assembled["hold_reasons"],
            "plate_count_after_fold": assembled["plate_count_after_fold"],
            "initial_lookup_template": lookup_info["initial_lookup_template"],
            "initial_lookup_sha256": lookup_info["initial_lookup_sha256"],
            "retry_excluded": lookup_info["retry_excluded"],
            "retry_exclusion_reasons": lookup_info["retry_exclusion_reasons"],
            "retry_lookup_template": lookup_info["retry_lookup_template"],
            "retry_lookup_sha256": lookup_info["retry_lookup_sha256"],
            "has_lf_divergence": lookup_info["has_lf_divergence"],
            "predicted_lookup_form": lookup_info["predicted_lookup_form"],
            "predicted_lookup_template": lookup_info["predicted_lookup_template"],
            "predicted_lookup_sha256": lookup_info["predicted_lookup_sha256"],
            "lookup_hazards": lookup_info["lookup_hazards"],
            "captures": assembled["captures"],
            "capture_layout_signature": assembled["capture_layout_signature"],
            "unsupported_braces": assembled["unsupported_braces"],
            "occurrences": occurrences,
            "collision_summary": {"initial": None, "retry": None},
        }
        popups.append(popup_rec)
        if assembled["assembly_status"] == "HELD":
            held_popups.append(
                {
                    "popup_id": popup_id,
                    "skill_id": sid,
                    "hold_reasons": assembled["hold_reasons"],
                }
            )
    except BaseException as _exc:
        _bar_exc = (type(_exc), _exc, _exc.__traceback__)
        raise
    finally:
        bar.__exit__(*_bar_exc)

    # 6. Dual-form global collision index (computed across ALL playable popups regardless of preview filter)
    collision_groups_by_form = {
        "initial": _build_collision_index(popups, form="initial"),
        "retry": _build_collision_index(popups, form="retry"),
    }

    multi_owner_skill_ids = [
        {"skill_id": sid, "owners": owners}
        for sid, owners in sorted(skill_to_owners.items())
        if len(owners) > 1
    ]
    diagnostics = {
        "missing_skill_data_ids": sorted(missing_skill_data_ids),
        "missing_skill_action_ids": sorted(missing_skill_action_ids),
        "rf_cycles": rf_cycles,
        "duplicate_action_slot_skills": [
            {"skill_id": sid, "action_ids": aids}
            for sid, aids in sorted(duplicate_action_slot_skills.items())
        ],
        "gap_action_slot_skills": [
            {"skill_id": sid, "populated_slots": slots}
            for sid, slots in sorted(gap_action_slot_skills.items())
        ],
        "depend_only_slots": [v for _, v in sorted(depend_only_slots.items())],
        "external_depend_refs": [v for _, v in sorted(external_depend_refs.items())],
        "multi_owner_skill_ids": multi_owner_skill_ids,
        "held_popups": held_popups,
    }

    census = _build_corpus_census(
        conn,
        playable_unit_count=len(playable_units),
        slot_usage=slot_usage,
        rf_rows=rf_rows,
        popups=popups,
        diagnostics=diagnostics,
        collision_groups_by_form=collision_groups_by_form,
    )

    return SkillInventoryResult(
        provenance=provenance,
        popups=popups,
        collision_groups_by_form=collision_groups_by_form,
        diagnostics=diagnostics,
        census=census,
    )
