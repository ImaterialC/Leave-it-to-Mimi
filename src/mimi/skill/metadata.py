"""Reviewed annotations. Field numbers have meaning only within pinned contexts."""
from .pilot_specs import CLAUSES, OWNERS

REVISION = "10071810.1"
DURATION = {10: 4, 83: 3, 36: 5, 38: 3}
RADIUS = {36: 7, 38: 5}
SHARED = (1137001, 1137003)


def observe(row, field, eligible):
    if field not in row:
        return "absent"
    value = row[field]
    if value is None:
        return "null"
    if not eligible or value < 0:
        return "unsupported"
    return "zero" if value == 0 else "emit"


def review(p, sid, columns):
    # The content pin covers detail, class, target, dependency and scaling
    # fields for every occurrence, including invisible actions.
    if p["assembly_status"] != "READY_FOR_1B" or OWNERS.get(p["popup_id"]) != p["content_sha256"]:
        raise ValueError("UNREVIEWED_CONTEXT")
    rows = [o for o in p["occurrences"] if o["visibility"] == "VISIBLE"]
    bindings = CLAUSES[sid]
    evidence, annotations, clauses = [], {}, []

    def record(o, tag, field, eligible, reason):
        params = o["action_params"] if o else p
        key = (o["slot_index"], tag) if o else tag
        status = observe(params, field, eligible) if not o or field in columns else "absent"
        raw = params.get(field)
        suffix = "s" if tag in ("cast", "duration") else ""
        if status == "emit":
            annotations[key] = raw
        evidence.append(dict(
            skill=p["skill_id"], occurrence=o["occurrence_id"] if o else None,
            action=o["action_id"] if o else None, tag=tag, field=field, raw=raw,
            unit=suffix or "distance", conversion="identity", decision=status,
            text=f"{raw:g}{suffix}" if status == "emit" else None, basis=reason,
        ))

    record(None, "cast", "skill_cast_time", True,
           "proposed addition" if sid in (1419002, 1419003) else "skill_data")
    for o, (slot, action, kind, clause) in zip(rows, bindings, strict=True):
        a = o["action_params"]
        if sid in SHARED:
            slot = o["slot_index"]
        if slot != o["slot_index"] or kind != a["action_type"]:
            raise ValueError("ACTION_ORDER")
        if sid in SHARED:
            # Details 1 and 2 both describe one magic hit here. The two
            # 1143 dependencies do not establish a targeting priority.
            if (a["class_id"], a["target_assignment"], a["target_count"]) != (1, 1, 1):
                raise ValueError("TARGET_CONFLICT")
            if a["action_detail_1"] not in (1, 2):
                raise ValueError("DAMAGE_CONFLICT")
        elif action != o["action_id"] or sid != p["skill_id"]:
            raise ValueError("ACTION_CONFLICT")
        clauses.append((slot, clause))
        for tag, mapping in (("duration", DURATION), ("radius", RADIUS)):
            if kind in mapping:
                field = f"action_value_{mapping[kind]}"
                record(o, tag, field, True, f"type {kind}, pinned parameters")
            else:
                evidence.append(dict(occurrence=o["occurrence_id"], action=o["action_id"],
                                     tag=tag, decision="omit", basis="no reviewed field for this type"))
        ranged = sid == 1410002 and slot in (8, 9, 10)
        record(o, "range", "target_range", ranged,
               "GoldenShip area" if ranged else "no confirmed targeting distance")
    if sid == 1411002:
        if any(annotations.get((s, "radius")) != 300 for s in (3, 4, 5)):
            raise ValueError("FIELD_RADIUS")
        for row in evidence:
            if row["tag"] == "radius" and row["decision"] == "emit":
                row["basis"] += ", one shared field radius on slot 3"
    return clauses, annotations, evidence
