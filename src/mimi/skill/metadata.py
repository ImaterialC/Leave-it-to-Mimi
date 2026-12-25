"""Skill-action DB metadata extraction and empirically verified constant detection."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import math

from .assembly import classify_skill_clause_kind, inspect_jp_duration

# Empirically verified action_type -> action_value_<N> duration (seconds) mapping
# cross-checked against master_cdb_derived.db and PriconneRe-TL/Text/Character/*.txt.
DURATION: dict[int, int] = {
    6: 3,    # barrier (physical/magic nullify/absorb)
    8: 3,    # speed up/down, stun, bind, freeze, paralyze, sleep, petrify
    9: 3,    # DoT (poison, burn, curse, venom, hex)
    10: 4,   # stat buff / debuff
    11: 1,   # charm / confuse
    12: 1,   # blind
    13: 1,   # silence
    20: 1,   # taunt
    21: 1,   # invulnerability / physical or magic evasion
    35: 3,   # mark / seal / stack state
    36: 5,   # damage field
    37: 5,   # heal field
    38: 3,   # aura buff / debuff field
    48: 5,   # HP / TP over-time regen
    50: 4,   # channeling aura
    59: 2,   # heal down
    61: 1,   # fear / panic
    71: 6,   # exemption death / revive on KO
    72: 3,   # damage cut / damage reduction
    79: 3,   # action-triggered DoT field
    82: 1,   # debuff / ailment immunity
    83: 3,   # additive action speed
    95: 1,   # stealth
    96: 3,   # TP regen field
    99: 3,   # action speed field
    100: 3,  # immobilize immunity
    106: 3,  # cover / guard status
    116: 1,  # obsession
    123: 3,  # damage reduction state
    124: 3,  # ally barrier cover
    129: 2,  # delayed-conversion ailment (Phantom Pain / Kegare)
    130: 1,  # harmony
    132: 4,  # damage boost
    134: 3,  # follow-up attack state
}

# Empirically verified field action_type -> action_value_<N> radius mapping.
RADIUS: dict[int, int] = {
    36: 7,   # damage field
    37: 7,   # heal field
    38: 5,   # aura buff / debuff field
    96: 5,   # TP regen field
    99: 5,   # action speed field
}

_FULL_BATTLEFIELD_RANGE = 2160
_AOE_UNLIMITED_TARGET_COUNT = 99
_LOCAL_AOE_TARGET_AREAS = frozenset({1, 2})  # 1=front AoE, 2=omnidirectional AoE; 3=full battlefield


def format_const_number(val: float) -> str:
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"Invalid non-finite constant value: {val!r}")
    if fval.is_integer():
        return str(int(fval))
    text = format(Decimal(str(fval)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _verified_positive_int(val) -> str | None:
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    if fval <= 0.0 or not fval.is_integer():
        return None
    return format_const_number(fval)


def infer_verified_constant_value(occ) -> tuple[str, str] | None:
    """Detect empirically verified non-scaling integer {0} DB constant values.

    Returns (formatted_value, basis) or None. Shared by reconstruct.py, metadata.py,
    and state.py upstream constant folding. Only covers action_types whose zero-scaling
    {0} formula is empirically verified against MasterDB and PriconneRe-TL:
    - action_type 10 (buff/debuff): v2 + v3 * lv -> v2 when v3 == 0
    - action_type 16 (TP change): v1 + v2 * lv -> v1 when v2 == 0
    - action_type 38 (aura field): v1 + v2 * lv -> v1 when v2 == 0
    - action_type 72 (damage cut %): v1 + v2 * lv -> v1 when v2 == 0
    - action_type 96 (TP regen field): v1 + v2 * lv -> v1 when v2 == 0
    Non-integer values (e.g. Miyako's 30.1 evasion) are intentionally excluded.
    """
    params = occ.get("action_params")
    if not isinstance(params, dict):
        return None
    at = params.get("action_type")
    v1 = params.get("action_value_1")
    v2 = params.get("action_value_2")
    v3 = params.get("action_value_3")
    if at == 10 and v3 == 0.0:
        formatted = _verified_positive_int(v2)
        if formatted is not None:
            return formatted, "type10_buff_zero_scale_v2"
    elif at == 16 and v2 == 0.0:
        formatted = _verified_positive_int(v1)
        if formatted is not None:
            return formatted, "type16_tp_zero_scale_v1"
    elif at == 38 and v2 == 0.0:
        formatted = _verified_positive_int(v1)
        if formatted is not None:
            return formatted, "type38_aura_field_zero_scale_v1"
    elif at == 72 and v2 == 0.0:
        formatted = _verified_positive_int(v1)
        if formatted is not None:
            return formatted, "type72_dmg_cut_zero_scale_v1"
    elif at == 96 and v2 == 0.0:
        formatted = _verified_positive_int(v1)
        if formatted is not None:
            return formatted, "type96_tp_field_zero_scale_v1"
    return None


def _nonzero_num(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value == 0:
            return None
        return int(value) if float(value).is_integer() else round(float(value), 4)
    return None


def _extract_single_popup_facts(popup):
    """Extract compact, verified non-zero DB action facts for any playable skill popup."""
    cast_raw = popup.get("skill_cast_time")
    cast_time = _nonzero_num(cast_raw) if cast_raw is not None and cast_raw > 0 else None

    occurrences = list(popup.get("occurrences") or ())
    aid_to_slots: dict[int, list[int]] = defaultdict(list)
    for o in occurrences:
        aid = int(o.get("action_id") or 0)
        if aid > 0:
            aid_to_slots[aid].append(int(o["slot_index"]))

    diagnostics = {
        "external_dep_dropped": 0,
        "duplicate_action_id_dep_dropped": 0,
        "hidden_routed": 0,
        "hidden_cycle_guard": 0,
        "hidden_type_mismatch_dropped": 0,
        "hidden_unattributable_dropped": 0,
    }

    actions_by_slot: dict[int, dict] = {}
    actions: list[dict] = []
    visible_clauses: list[dict] = []

    for o in occurrences:
        vis = str(o.get("visibility") or "")
        params = o.get("action_params") or {}
        if vis not in ("VISIBLE", "HIDDEN_EMPTY_DESC"):
            continue
        atype = params.get("action_type")
        slot = int(o["slot_index"])
        decoded_jp = str(o.get("decoded_description") or "")
        fact: dict = {"slot": slot, "type": int(atype) if atype is not None else 0}
        if vis == "HIDDEN_EMPTY_DESC":
            fact["hidden"] = True

        dep_id = int(o.get("depend_action_id") or 0)
        if dep_id > 0:
            dep_slots = aid_to_slots.get(dep_id)
            if not dep_slots:
                diagnostics["external_dep_dropped"] += 1
            elif len(dep_slots) > 1:
                diagnostics["duplicate_action_id_dep_dropped"] += 1
            else:
                fact["depend_slot"] = dep_slots[0]

        details = [
            _nonzero_num(params.get(f"action_detail_{i}"))
            for i in (1, 2, 3)
        ]
        clean_details = [d for d in details if d is not None]
        if clean_details:
            fact["detail"] = clean_details

        dur_idx = DURATION.get(fact["type"])
        if dur_idx is not None:
            dur = _nonzero_num(params.get(f"action_value_{dur_idx}"))
            if dur is not None and dur > 0:
                suppress_at35 = False
                if fact["type"] == 35:
                    v4 = params.get("action_value_4")
                    is_consume = (
                        isinstance(v4, (int, float)) and not isinstance(v4, bool) and float(v4) < 0
                    ) or ("消費" in decoded_jp)
                    if is_consume or float(dur) >= 180.0:
                        suppress_at35 = True
                if not suppress_at35:
                    fact["duration"] = dur

        rad_idx = RADIUS.get(fact["type"])
        if rad_idx is not None:
            rad = _nonzero_num(params.get(f"action_value_{rad_idx}"))
            if rad is not None and rad > 0:
                fact["radius"] = rad

        # Emit local AoE range strictly for verified multi-target AoE.
        # In Priconne MasterDB, target_count=99 means "all targets in range" (unlimited AoE),
        # target_area 1=front AoE, 2=around/both-sides AoE, 3=entire battlefield (not local AoE).
        # Never emit target_area enum as a spatial metric, and never tag explicit single-target
        # ("単体"), full-field ("全体"), or non-AoE reactive mark (type 35) actions as local range.
        trange = _nonzero_num(params.get("target_range"))
        tcount = _nonzero_num(params.get("target_count"))
        tarea_raw = params.get("target_area")
        tarea = (
            int(tarea_raw)
            if isinstance(tarea_raw, (int, float))
            and not isinstance(tarea_raw, bool)
            and float(tarea_raw).is_integer()
            else None
        )
        has_explicit_aoe_jp = "範囲" in decoded_jp
        is_explicit_non_aoe_jp = (
            vis == "VISIBLE"
            and not has_explicit_aoe_jp
            and (
                "単体" in decoded_jp
                or "全体" in decoded_jp
                or fact["type"] == 35
            )
        )
        area_ok = (
            tarea is None
            or tcount != _AOE_UNLIMITED_TARGET_COUNT
            or tarea in _LOCAL_AOE_TARGET_AREAS
        )
        if (
            trange is not None
            and 0 < trange < _FULL_BATTLEFIELD_RANGE
            and fact["type"] not in RADIUS
            and tcount is not None
            and tcount > 1
            and area_ok
            and not is_explicit_non_aoe_jp
        ):
            fact["range"] = trange

        # Non-zero action_value_1..7 excluding already-labeled duration/radius slots
        used_val_idxs = {idx for idx in (dur_idx, rad_idx) if idx is not None}
        values = {}
        for i in range(1, 8):
            if i in used_val_idxs:
                continue
            v = _nonzero_num(params.get(f"action_value_{i}"))
            if v is not None:
                values[f"v{i}"] = v
        if values:
            fact["values"] = values

        if vis == "VISIBLE" and o.get("local_tokens"):
            const_hit = infer_verified_constant_value(o)
            if const_hit is not None:
                fact["const_value"] = const_hit[0]

        fact["_target_count"] = tcount
        actions_by_slot[slot] = fact
        if vis == "VISIBLE":
            kind = classify_skill_clause_kind(decoded_jp, fact["type"])
            fact["_kind"] = kind
            fact["_decoded_jp"] = decoded_jp
            actions.append(fact)
            visible_clauses.append(fact)
        else:
            if any(k in fact for k in ("depend_slot", "detail", "duration", "radius", "range", "values")):
                actions.append(fact)

    # Suppress inherited boilerplate AoE range on visible follow-up actions whose depend_slot
    # targets a visible non-header single-target parent (e.g. u107901 UB debuff slots 2/4/6/8
    # and u140101 slot 9), while keeping genuine AoE skills whose parent is a hidden center-picker
    # or a conditional header.
    for vc in visible_clauses:
        if "range" not in vc:
            continue
        dep_slot = vc.get("depend_slot")
        if dep_slot is None:
            continue
        parent = actions_by_slot.get(dep_slot)
        if (
            parent is not None
            and not parent.get("hidden")
            and parent.get("_kind") != "header"
            and parent.get("_target_count") is not None
            and parent["_target_count"] <= 1
            and "範囲" not in str(vc.get("_decoded_jp") or "")
        ):
            vc.pop("range", None)

    # Route HIDDEN_EMPTY_DESC metrics ONLY via verified unique, cycle-free depend_slot chains
    # to a VISIBLE non-header slot with identical metric-compatible action_type lacking that metric.
    for fact in actions:
        if not fact.get("hidden"):
            continue
        metrics = [k for k in ("duration", "radius", "range") if k in fact]
        if not metrics:
            continue
        cur_slot = fact.get("depend_slot")
        if cur_slot is None:
            diagnostics["hidden_unattributable_dropped"] += 1
            continue
        visited = {fact["slot"]}
        target = None
        while cur_slot is not None:
            if cur_slot in visited:
                diagnostics["hidden_cycle_guard"] += 1
                target = None
                break
            visited.add(cur_slot)
            cand = actions_by_slot.get(cur_slot)
            if cand is None:
                target = None
                break
            if not cand.get("hidden"):
                target = cand
                break
            cur_slot = cand.get("depend_slot")

        if target is None:
            diagnostics["hidden_unattributable_dropped"] += 1
            continue
        if target.get("_kind") == "header" or target["type"] != fact["type"]:
            diagnostics["hidden_type_mismatch_dropped"] += 1
            continue
        target_jp = str(target.get("_decoded_jp") or "")
        routed_any = False
        for k in metrics:
            if k == "range" and "範囲" not in target_jp and (
                "単体" in target_jp or "全体" in target_jp or target["type"] == 35
            ):
                continue
            if k not in target:
                target[k] = fact[k]
                routed_any = True
        if routed_any:
            diagnostics["hidden_routed"] += 1

    # Strip internal scratch keys from all action records while keeping clean visible_clauses copies
    for fact in actions_by_slot.values():
        fact.pop("_target_count", None)
    clean_visible: list[dict] = []
    for idx, vc in enumerate(visible_clauses):
        jp_text = str(vc.pop("_decoded_jp", ""))
        kind = str(vc.pop("_kind", "effect"))
        c_rec: dict = {
            "idx": idx,
            "slot": vc["slot"],
            "type": vc["type"],
            "kind": kind,
            "decoded_jp": jp_text,
        }
        for k in ("duration", "radius", "range", "const_value"):
            if k in vc:
                c_rec[k] = vc[k]
        clean_visible.append(c_rec)

    return {
        "cast_time": cast_time,
        "actions": actions,
        "visible_clauses": clean_visible,
        "diagnostics": diagnostics,
    }


def extract_skill_group_metadata(members):
    """Extract agreed non-zero DB metadata across all popups in a canonical lookup group.

    Returns both slot-aligned ``actions`` (with silent-loss & action_type dispute fixes)
    and ordinal visible-aligned ``clauses`` (canonical source for clauses_v2 assembly),
    plus ``omitted_disputed``, structured ``disputes``, and ``diagnostics``.
    """
    if not members:
        return {
            "cast_time": None,
            "actions": [],
            "clauses": [],
            "omitted_disputed": [],
            "disputes": [],
            "diagnostics": {},
        }

    per_member = [_extract_single_popup_facts(p) for p in members]
    omitted_disputed: set[str] = set()
    disputes: list[dict] = []

    agg_diag: dict[str, int] = defaultdict(int)
    for m in per_member:
        for dk, dv in (m.get("diagnostics") or {}).items():
            agg_diag[dk] += int(dv)

    # Cast time: emit only if every owner agrees on the same positive cast time
    cast_vals = [m["cast_time"] for m in per_member]
    distinct_casts = set(cast_vals)
    if len(distinct_casts) == 1:
        agreed_cast = cast_vals[0]
    else:
        agreed_cast = None
        if any(c is not None for c in cast_vals):
            omitted_disputed.add("cast_time")
            disputes.append({"scope": "group", "field": "cast_time", "values": sorted({c for c in cast_vals if c is not None})})

    # 1. Slot-aligned actions (backward-compatible, with silent-loss & action_type-mismatch fixes)
    if len(per_member) == 1:
        agreed_actions = per_member[0]["actions"]
    else:
        by_slot_all = [{a["slot"]: a for a in m["actions"]} for m in per_member]
        all_slots = sorted(set().union(*by_slot_all))
        agreed_actions = []
        for slot in all_slots:
            entries = [m_map.get(slot) for m_map in by_slot_all]
            if any(e is None for e in entries):
                omitted_disputed.add(f"slot{slot}.missing")
                disputes.append({"scope": "slot", "slot": slot, "field": "missing"})
                continue
            base: dict = {"slot": slot}
            types = {e["type"] for e in entries}
            type_agreed = len(types) == 1
            if type_agreed:
                base["type"] = entries[0]["type"]
            else:
                omitted_disputed.add(f"slot{slot}.type")
                disputes.append({"scope": "slot", "slot": slot, "field": "type", "values": sorted(types)})
            if all(e.get("hidden") for e in entries):
                base["hidden"] = True

            # Suppress metric agreement when action_type disagrees across shared owners
            keys_to_check = (
                ("depend_slot", "detail", "duration", "radius", "range", "values", "const_value")
                if type_agreed
                else ("depend_slot",)
            )
            for key in keys_to_check:
                vals = [e.get(key) for e in entries]
                first = vals[0]
                if first is not None and all(v == first for v in vals[1:]):
                    base[key] = first
                elif any(v is not None for v in vals):
                    omitted_disputed.add(f"slot{slot}.{key}")
                    disputes.append({"scope": "slot", "slot": slot, "field": key})
            if not type_agreed:
                for key in ("duration", "radius", "range", "const_value"):
                    if any(e.get(key) is not None for e in entries):
                        omitted_disputed.add(f"slot{slot}.{key}")
                        disputes.append({"scope": "slot", "slot": slot, "field": key, "reason": "action_type_mismatch"})
            agreed_actions.append(base)

    # 2. Ordinal visible-aligned clauses (0..M-1) — eliminates raw slot-shift breakage across shared groups
    vis_lists = [m["visible_clauses"] for m in per_member]
    vis_counts = {len(v) for v in vis_lists}
    agreed_clauses: list[dict] = []
    if len(vis_counts) == 1:
        m_len = next(iter(vis_counts))
        for idx in range(m_len):
            entries = [v[idx] for v in vis_lists]
            rep_c = entries[0]
            rep_jp = str(rep_c.get("decoded_jp") or "")
            types = {e["type"] for e in entries}
            type_agreed = len(types) == 1
            agreed_type = rep_c["type"] if type_agreed else None
            kind = classify_skill_clause_kind(rep_jp, agreed_type)
            c_disputed: list[str] = []

            c_out: dict = {
                "idx": idx,
                "slot": rep_c["slot"],
                "kind": kind,
            }
            if type_agreed:
                c_out["type"] = agreed_type
            else:
                c_disputed.append("type")
                omitted_disputed.add(f"clause{idx + 1}.type")
                disputes.append({"scope": "clause", "clause": idx + 1, "field": "type", "values": sorted(types)})

            for key in ("duration", "radius", "range", "const_value"):
                vals = [e.get(key) for e in entries]
                if not type_agreed:
                    if any(v is not None for v in vals):
                        c_disputed.append(key)
                        omitted_disputed.add(f"clause{idx + 1}.{key}")
                        disputes.append(
                            {"scope": "clause", "clause": idx + 1, "field": key, "reason": "action_type_mismatch"}
                        )
                    continue
                first = vals[0]
                if first is not None and all(v == first for v in vals[1:]):
                    c_out[key] = first
                elif any(v is not None for v in vals):
                    c_disputed.append(key)
                    omitted_disputed.add(f"clause{idx + 1}.{key}")
                    disputes.append({"scope": "clause", "clause": idx + 1, "field": key})

            dur_check = inspect_jp_duration(rep_jp, c_out.get("duration"))
            c_out["jp_dur_status"] = dur_check["status"]
            if dur_check["status"] == "contradiction":
                c_disputed.append("jp_duration_contradiction")
                omitted_disputed.add(f"clause{idx + 1}.jp_duration_contradiction")
                disputes.append(
                    {
                        "scope": "clause",
                        "clause": idx + 1,
                        "field": "duration",
                        "reason": "jp_duration_contradiction",
                        "jp_seconds": dur_check["jp_seconds"],
                        "db_seconds": dur_check["db_seconds"],
                    }
                )
            if c_disputed:
                c_out["disputed"] = sorted(set(c_disputed))
            agreed_clauses.append(c_out)
    else:
        omitted_disputed.add("clauses.count_mismatch")
        disputes.append({"scope": "group", "field": "clauses.count_mismatch", "counts": sorted(vis_counts)})
        for idx, rep_c in enumerate(vis_lists[0]):
            rep_jp = str(rep_c.get("decoded_jp") or "")
            agreed_clauses.append(
                {
                    "idx": idx,
                    "slot": rep_c["slot"],
                    "kind": classify_skill_clause_kind(rep_jp, None),
                    "jp_dur_status": "none",
                    "disputed": ["count_mismatch"],
                }
            )

    return {
        "cast_time": agreed_cast,
        "actions": agreed_actions,
        "clauses": agreed_clauses,
        "omitted_disputed": sorted(omitted_disputed),
        "disputes": disputes,
        "diagnostics": dict(agg_diag),
    }
