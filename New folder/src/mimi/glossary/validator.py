"""Pure-stdlib Glossary v4 semantic and safe-external validator (CONTRACT.md §6)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .catalog import GlossaryV4Error, rule_view

IDENTITY_FIELDS: frozenset[str] = frozenset(
    {
        "gender",
        "pronoun",
        "number",
        "gender_status",
        "self_ref_style",
        "members",
        "db_ref",
        "voice_id",
    }
)
ALLOWED_CATEGORIES: frozenset[str] = frozenset({"character", "nickname", "guild", "term", "variant"})
ALLOWED_STATUS: frozenset[str] = frozenset({"active", "deprecated"})
ALLOWED_SURFACE_ROLES: frozenset[str] = frozenset({"alias", "nickname"})
ALLOWED_GENDERS: frozenset[str] = frozenset({"F", "M", "U", "N"})
ALLOWED_PRONOUNS: frozenset[str] = frozenset({"she", "he", "they", "it"})
ALLOWED_NUMBERS: frozenset[str] = frozenset({"singular", "plural"})
ALLOWED_GENDER_STATUS: frozenset[str] = frozenset({"verified", "unverified"})
ALLOWED_SELF_REF: frozenset[str] = frozenset({"first_person", "third_person_name", "mixed"})
ALLOWED_MODES: frozenset[str] = frozenset({"auto", "context_gated", "scoped", "prompt_only"})
ALLOWED_CONTEXTS: frozenset[str] = frozenset({"all", "dialogue", "ui", "unit_name", "profile"})
ALLOWED_BOUNDARIES: frozenset[str] = frozenset({"katakana_word", "none"})
ALLOWED_ENFORCE: frozenset[str] = frozenset({"error", "warning", "advisory", "none"})
ALLOWED_TAGS: tuple[str, ...] = ("F", "M", "PL", "IT", "U")
FORBIDDEN_TOOL_KEYS: frozenset[str] = frozenset({"files_glob", "file_glob", "repo_path", "repo_paths"})

SUPPORTED_PLACEHOLDER: dict[str, str] = {
    "template": "[[G_{tag}_{id}]]",
    "slotted_template": "[[G_{tag}_{id}:{slot}]]",
    "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
    "leak_regex": r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])",
}
SUPPORTED_RULE_ID = "TL_NOTE_LEAK"
SUPPORTED_RULE_PATTERN = r"\bTL\s*Note\s*:"

_EXPECTED_HONORIFIC_SLOTS: dict[str, str] = {
    "san": "-san",
    "kun": "-kun",
    "chan": "-chan",
    "sama": "-sama",
    "senpai": "-senpai",
    "sensei": "-sensei",
    "dono": "-dono",
    "han": "-han",
    "tan": "-tan",
    "cchi": "-cchi",
}


def normalize_jp_key(value: str) -> str:
    """Normalize JP character/variant keys across full-width/ASCII ampersands and spacing."""
    value = value.replace("＆", "&")
    value = re.sub(r"\s+", " ", value).strip()
    return re.sub(r"\s*&\s*", "&", value)


def _scan_forbidden_keys(obj: Any, path: str, errors: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FORBIDDEN_TOOL_KEYS:
                errors.append(f"{path}.{k}: forbidden repo-specific key in tool-agnostic glossary")
            _scan_forbidden_keys(v, f"{path}.{k}", errors)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_forbidden_keys(item, f"{path}[{idx}]", errors)


def validate_supported_rule_declarations(data: Any) -> list[str]:
    """Check fixed placeholder & guardrail declarations without compiling candidate regexes."""
    if not isinstance(data, dict):
        return ["Supported rule declarations require a glossary object."]
    errors: list[str] = []
    meta = data.get("meta")
    ph = meta.get("placeholder") if isinstance(meta, dict) else None
    if not isinstance(ph, dict):
        errors.append("Unsupported meta.placeholder declaration.")
    else:
        for key, expected in SUPPORTED_PLACEHOLDER.items():
            if ph.get(key) != expected:
                errors.append(f"Unsupported meta.placeholder.{key}: expected fixed declaration.")
        tags = ph.get("tags")
        if not isinstance(tags, list) or tuple(tags) != ALLOWED_TAGS:
            errors.append("Unsupported meta.placeholder.tags: expected exact ['F', 'M', 'PL', 'IT', 'U'].")

    guardrails = data.get("guardrails")
    patterns = guardrails.get("forbidden_rhs_patterns") if isinstance(guardrails, dict) else None
    if not isinstance(patterns, list) or len(patterns) != 1 or not isinstance(patterns[0], dict):
        errors.append("Unsupported guardrails.forbidden_rhs_patterns: expected exactly the fixed TL_NOTE_LEAK rule.")
    else:
        rule = patterns[0]
        if (
            rule.get("id") != SUPPORTED_RULE_ID
            or rule.get("pattern") != SUPPORTED_RULE_PATTERN
            or type(rule.get("reason")) is not str
            or not rule["reason"].strip()
        ):
            errors.append("Unsupported guardrails.forbidden_rhs_patterns: expected exact TL_NOTE_LEAK rule.")

    hon = data.get("honorifics")
    if not isinstance(hon, dict) or not isinstance(hon.get("suffixes"), list):
        errors.append("Missing or invalid honorifics.suffixes.")
    else:
        seen_slots: dict[str, str] = {}
        for item in hon["suffixes"]:
            if not isinstance(item, dict):
                errors.append("Malformed honorific suffix record.")
                continue
            slot = item.get("slot")
            en = item.get("en")
            jps = item.get("jp")
            if (
                type(slot) is not str
                or slot not in _EXPECTED_HONORIFIC_SLOTS
                or en != _EXPECTED_HONORIFIC_SLOTS[slot]
                or not isinstance(jps, list)
                or not jps
                or any(type(s) is not str or not s for s in jps)
            ):
                errors.append(f"Unsupported honorific slot declaration: {slot!r}")
                continue
            if slot in seen_slots:
                errors.append(f"Duplicate honorific slot: {slot!r}")
            seen_slots[slot] = en
        if set(seen_slots) != set(_EXPECTED_HONORIFIC_SLOTS):
            errors.append("Honorific slots must match the exact 10 locked v4 slots.")
    return errors


def _contexts_overlap(ctxs_a: list[str], ctxs_b: list[str]) -> bool:
    sa, sb = set(ctxs_a), set(ctxs_b)
    return "all" in sa or "all" in sb or bool(sa & sb)


def validate_candidate_conflicts(data: Any) -> list[str]:
    """Detect potentially simultaneous equal-priority maskable surface conflicts (CONTRACT.md §3)."""
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return ["Candidate conflict check requires entries list."]
    errors: list[str] = []
    by_key: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for entry in data["entries"]:
        if not isinstance(entry, dict) or entry.get("status", "active") != "active":
            continue
        cat = entry.get("category")
        mode = entry.get("mode", "prompt_only")
        if cat not in ("character", "nickname") or mode not in ("auto", "context_gated"):
            continue
        prio = 0 if cat == "nickname" else 1
        surfaces = [entry.get("jp", ""), *(entry.get("aliases_jp") or ())]
        for surf in dict.fromkeys(s for s in surfaces if isinstance(s, str) and s):
            by_key.setdefault((surf, prio), []).append(entry)

    for (surf, _prio), group in sorted(by_key.items()):
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                ctxs_a = a.get("contexts", ["all"])
                ctxs_b = b.get("contexts", ["all"])
                if _contexts_overlap(ctxs_a, ctxs_b):
                    errors.append(
                        f"Conflicting equal-priority maskable surface {surf!r}: "
                        f"entries #{a.get('id')} and #{b.get('id')} overlap in contexts."
                    )
    return errors


def validate_display_conflicts(data: dict[str, Any]) -> list[str]:
    """Reject conflicting display values for the same normalized JP character or variant key."""
    errors: list[str] = []
    char_seen: dict[str, tuple[str, int]] = {}
    var_seen: dict[str, tuple[str, int]] = {}
    for entry in data.get("entries", []):
        if not isinstance(entry, dict) or entry.get("status", "active") != "active":
            continue
        cat = entry.get("category")
        if cat not in ("character", "variant"):
            continue
        target = char_seen if cat == "character" else var_seen
        en = entry.get("en", "")
        eid = entry.get("id")
        for surf in (entry.get("jp", ""), *(entry.get("aliases_jp") or ())):
            if not isinstance(surf, str) or not surf:
                continue
            norm = normalize_jp_key(surf)
            prev = target.get(norm)
            if prev is not None and prev[0] != en:
                errors.append(
                    f"Conflicting {cat} display for normalized key {norm!r}: "
                    f"#{prev[1]} ({prev[0]!r}) vs #{eid} ({en!r})."
                )
            else:
                target.setdefault(norm, (en, eid))
    return errors


def validate_tree(root: Path) -> tuple[dict[str, Any], list[str], list[str]]:
    """Validate a native v4 glossary directory completely using stdlib only."""
    data = rule_view(root)
    errors: list[str] = []
    warnings: list[str] = []

    _scan_forbidden_keys(data, "<root>", errors)
    errors.extend(validate_supported_rule_declarations(data))

    entries = data.get("entries", [])
    by_id: dict[int, dict[str, Any]] = {}
    for entry in entries:
        eid = entry.get("id")
        if type(eid) is not int or eid <= 0:
            errors.append(f"Invalid entry ID: {eid!r}")
            continue
        if eid in by_id:
            errors.append(f"Duplicate entry ID: {eid}")
            continue
        by_id[eid] = entry

    voices_by_id: dict[str, dict[str, Any]] = {}
    for voice in data.get("character_voices", []):
        vid = voice.get("voice_id")
        if type(vid) is not str or not vid:
            errors.append("Voice record missing non-empty voice_id.")
            continue
        if vid in voices_by_id:
            errors.append(f"Duplicate voice_id: {vid!r}")
            continue
        voices_by_id[vid] = voice

    for eid, entry in by_id.items():
        cat = entry.get("category")
        if cat not in ALLOWED_CATEGORIES:
            errors.append(f"Entry #{eid}: invalid category {cat!r}")
        status = entry.get("status", "active")
        if status not in ALLOWED_STATUS:
            errors.append(f"Entry #{eid}: invalid status {status!r}")
        if type(entry.get("jp")) is not str or not entry["jp"]:
            errors.append(f"Entry #{eid}: missing non-empty jp")
        if type(entry.get("en")) is not str or not entry["en"]:
            errors.append(f"Entry #{eid}: missing non-empty en")
        mode = entry.get("mode", "prompt_only")
        if mode not in ALLOWED_MODES:
            errors.append(f"Entry #{eid}: invalid mode {mode!r}")
        enforce = entry.get("enforce", "advisory")
        if enforce not in ALLOWED_ENFORCE:
            errors.append(f"Entry #{eid}: invalid enforce {enforce!r}")
        if "contexts" in entry:
            ctxs = entry["contexts"]
            if not isinstance(ctxs, list) or not ctxs or any(c not in ALLOWED_CONTEXTS for c in ctxs):
                errors.append(f"Entry #{eid}: invalid contexts {ctxs!r}")
        if "boundary_override" in entry and entry["boundary_override"] not in ALLOWED_BOUNDARIES:
            errors.append(f"Entry #{eid}: invalid boundary_override {entry['boundary_override']!r}")

        # Alias vs canonical identity rules
        if "entity_id" in entry:
            target_id = entry["entity_id"]
            if type(target_id) is not int or target_id not in by_id:
                errors.append(f"Entry #{eid}: entity_id {target_id!r} does not exist")
            else:
                target = by_id[target_id]
                if "entity_id" in target:
                    errors.append(f"Entry #{eid}: entity_id {target_id} points to another alias")
                if status == "active" and target.get("status", "active") != "active":
                    errors.append(f"Entry #{eid}: active alias points to deprecated entity #{target_id}")
            bad_id_fields = IDENTITY_FIELDS & entry.keys()
            if bad_id_fields:
                errors.append(f"Entry #{eid}: alias carries identity fields {sorted(bad_id_fields)}")
            if "surface_role" in entry and entry["surface_role"] not in ALLOWED_SURFACE_ROLES:
                errors.append(f"Entry #{eid}: invalid surface_role {entry['surface_role']!r}")
        else:
            if "gender" in entry and entry["gender"] not in ALLOWED_GENDERS:
                errors.append(f"Entry #{eid}: invalid gender {entry['gender']!r}")
            if "pronoun" in entry and entry["pronoun"] not in ALLOWED_PRONOUNS:
                errors.append(f"Entry #{eid}: invalid pronoun {entry['pronoun']!r}")
            if "number" in entry and entry["number"] not in ALLOWED_NUMBERS:
                errors.append(f"Entry #{eid}: invalid number {entry['number']!r}")
            if "gender_status" in entry and entry["gender_status"] not in ALLOWED_GENDER_STATUS:
                errors.append(f"Entry #{eid}: invalid gender_status {entry['gender_status']!r}")
            if "self_ref_style" in entry and entry["self_ref_style"] not in ALLOWED_SELF_REF:
                errors.append(f"Entry #{eid}: invalid self_ref_style {entry['self_ref_style']!r}")
            if status == "active" and mode == "auto" and entry.get("gender_status") == "unverified":
                errors.append(f"Entry #{eid}: unverified gender_status forbidden in mode='auto'")
            if "members" in entry:
                members = entry["members"]
                if not isinstance(members, list) or not members:
                    errors.append(f"Entry #{eid}: invalid members list")
                else:
                    for mid in members:
                        if type(mid) is not int or mid not in by_id:
                            errors.append(f"Entry #{eid}: unknown member #{mid!r}")
                        elif status == "active" and by_id[mid].get("status", "active") != "active":
                            errors.append(f"Entry #{eid}: active group points to deprecated member #{mid}")
            if "voice_id" in entry:
                vid = entry["voice_id"]
                if vid not in voices_by_id or voices_by_id[vid].get("entity_id") != eid:
                    errors.append(f"Entry #{eid}: non-reciprocal voice_id {vid!r}")

        # Acyclic replaced_by chain ending at active entry
        if "replaced_by" in entry:
            seen_chain = {eid}
            cur_id = entry["replaced_by"]
            while True:
                if type(cur_id) is not int or cur_id not in by_id:
                    errors.append(f"Entry #{eid}: replaced_by target {cur_id!r} does not exist")
                    break
                if cur_id in seen_chain:
                    errors.append(f"Entry #{eid}: cyclic replaced_by chain")
                    break
                seen_chain.add(cur_id)
                nxt = by_id[cur_id]
                if nxt.get("status", "active") == "active":
                    break
                if "replaced_by" not in nxt:
                    errors.append(f"Entry #{eid}: replaced_by chain ends at deprecated #{cur_id}")
                    break
                cur_id = nxt["replaced_by"]

    errors.extend(validate_candidate_conflicts(data))
    errors.extend(validate_display_conflicts(data))
    return data, errors, warnings


def require_valid_tree(root: Path) -> dict[str, Any]:
    """Validate a native v4 glossary tree and raise GlossaryV4Error on any failure."""
    data, errors, _warnings = validate_tree(root)
    if errors:
        summary = "; ".join(errors[:5])
        if len(errors) > 5:
            summary += f" (+{len(errors) - 5} more)"
        raise GlossaryV4Error(f"Glossary v4 validation failed: {summary}", code="validation_failed")
    return data
