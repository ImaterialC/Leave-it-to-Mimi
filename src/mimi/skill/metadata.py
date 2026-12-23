"""Skill-action DB metadata extraction and empirically verified constant detection."""

from __future__ import annotations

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


def format_const_number(val: float) -> str:
    if val == int(val):
        return str(int(val))
    return f"{val:g}"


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
    """Extract compact, non-zero DB action facts for any playable skill popup (non-pilot general path)."""
    cast_raw = popup.get("skill_cast_time")
    cast_time = _nonzero_num(cast_raw) if cast_raw is not None and cast_raw > 0 else None

    slot_by_action_id = {
        int(o["action_id"]): int(o["slot_index"])
        for o in popup.get("occurrences", ())
        if int(o.get("action_id") or 0) > 0
    }
    actions = []
    for o in popup.get("occurrences", ()):
        vis = str(o.get("visibility") or "")
        params = o.get("action_params") or {}
        if vis not in ("VISIBLE", "HIDDEN_EMPTY_DESC"):
            continue
        atype = params.get("action_type")
        slot = int(o["slot_index"])
        fact = {"slot": slot, "type": int(atype) if atype is not None else 0}
        if vis == "HIDDEN_EMPTY_DESC":
            fact["hidden"] = True

        dep_id = int(o.get("depend_action_id") or 0)
        if dep_id > 0:
            fact["depend_slot"] = slot_by_action_id.get(dep_id, dep_id)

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
                fact["duration"] = dur
        rad_idx = RADIUS.get(fact["type"])
        if rad_idx is not None:
            rad = _nonzero_num(params.get(f"action_value_{rad_idx}"))
            if rad is not None and rad > 0:
                fact["radius"] = rad

        # Emit local AoE range only (omit full-screen 2160+, single-target reach, and field placement range).
        trange = _nonzero_num(params.get("target_range"))
        tcount = _nonzero_num(params.get("target_count"))
        if (
            trange is not None
            and 0 < trange < _FULL_BATTLEFIELD_RANGE
            and fact["type"] not in RADIUS
            and (tcount is None or tcount > 1)
        ):
            fact["range"] = trange
            tarea = _nonzero_num(params.get("target_area"))
            if tarea is not None and tarea > 0:
                fact["area"] = tarea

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

        if vis == "HIDDEN_EMPTY_DESC" and not any(
            k in fact for k in ("depend_slot", "detail", "duration", "radius", "range", "values")
        ):
            continue
        actions.append(fact)

    return {"cast_time": cast_time, "actions": actions}


def extract_skill_group_metadata(members):
    """Extract agreed non-zero DB metadata across all popups in a canonical lookup group.

    Works across all playable groups without hitting pilot_specs.OWNERS.
    Any field disputed across shared owners (e.g., differing cast times or timers) is omitted
    and recorded in ``omitted_disputed`` so shared rules never hardcode unit-specific numbers.
    """
    if not members:
        return {"cast_time": None, "actions": [], "omitted_disputed": []}

    per_member = [_extract_single_popup_facts(p) for p in members]
    omitted_disputed = set()

    # Cast time: emit only if every owner agrees on the same positive cast time
    cast_vals = [m["cast_time"] for m in per_member]
    distinct_casts = set(cast_vals)
    if len(distinct_casts) == 1:
        agreed_cast = cast_vals[0]
    else:
        agreed_cast = None
        if any(c is not None for c in cast_vals):
            omitted_disputed.add("cast_time")

    # Align actions by slot index; intersect values when shared across >1 popup
    if len(per_member) == 1:
        agreed_actions = per_member[0]["actions"]
    else:
        by_slot_all = [
            {a["slot"]: a for a in m["actions"]}
            for m in per_member
        ]
        common_slots = sorted(set(by_slot_all[0]).intersection(*by_slot_all[1:]))
        agreed_actions = []
        for slot in common_slots:
            entries = [m_map[slot] for m_map in by_slot_all]
            base = {"slot": slot}
            if len({e["type"] for e in entries}) == 1:
                base["type"] = entries[0]["type"]
            if all(e.get("hidden") for e in entries):
                base["hidden"] = True
            for key in ("depend_slot", "detail", "duration", "radius", "range", "area", "values", "const_value"):
                vals = [e.get(key) for e in entries]
                first = vals[0]
                if first is not None and all(v == first for v in vals[1:]):
                    base[key] = first
                elif any(v is not None for v in vals):
                    omitted_disputed.add(f"slot{slot}.{key}")
            agreed_actions.append(base)

    return {
        "cast_time": agreed_cast,
        "actions": agreed_actions,
        "omitted_disputed": sorted(omitted_disputed),
    }
