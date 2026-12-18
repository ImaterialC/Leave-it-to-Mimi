"""Standalone bounded reader for Canonical Glossary v3, contract revision 1."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn

PROFILE = "v3-safe-external-1"
CONTRACT_REVISION = 1

_MAX_BYTES = 4 * 1024 * 1024
_MAX_DEPTH = 24
_MAX_NODES = 150_000
_MAX_INTEGER_DIGITS = 10
_MAX_STRING = 8_192
_MAX_KEY = 128
_MAX_ENTRIES = 5_000
_MAX_VOICES = 1_000
_MAX_UNIT_RECORDS = 4_096
_MAX_LIST = 256
_MAX_ALIASES = 32
_MAX_EXCLUSIONS = 64
_MAX_AVOIDS = 64
_MAX_LITERAL = 256
_MAX_SURFACES = 16_384
_MAX_SLOT_FORMS = 32
_MAX_SUFFIXES = 128
_MAX_WORK = 2_000_000

_TOKEN_DECLARATIONS = MappingProxyType({
    "template": "[[G_{tag}_{id}]]",
    "slotted_template": "[[G_{tag}_{id}:{slot}]]",
    "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
    "leak_regex": (
        r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
        r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
    ),
})
_TAGS = frozenset({"F", "M", "PL", "IT", "U"})
_TL_NOTE_PATTERN = r"\bTL\s*Note\s*:"
_SLOTS = frozenset("san kun chan sama senpai sensei dono han tan cchi".split())
_CONTEXTS = ("dialogue", "ui", "unit_name", "profile", "all")
_ID_BANDS = {
    "character": ("character", 1000, 1999),
    "nickname": ("nickname_or_title", 2000, 2999),
    "guild": ("guild", 3000, 3999),
    "term": ("term_or_location", 4000, 4999),
    "variant": ("variant", 5000, 5999),
}
_IDENTITY_FIELDS = frozenset(
    "gender pronoun number gender_status self_ref_style members db_ref voice_id".split()
)
_TOOL_KEYS = frozenset({"files_glob", "file_glob", "repo_path", "repo_paths"})

Record = Mapping[str, Any]


class GlossaryV3Error(ValueError):
    """Bounded diagnostic with a stable category and location."""

    def __init__(self, code: str, location: str, detail: str) -> None:
        self.code = code
        self.location = location
        super().__init__(f"{code} at {location}: {detail}")


@dataclass(frozen=True, slots=True)
class GlossarySnapshot:
    sha256: str
    data: Record
    entries_by_id: Mapping[int, Record]
    characters_by_jp: Mapping[str, tuple[int, ...]]
    variants_by_jp: Mapping[str, tuple[int, ...]]
    schema_version: int = 3
    contract_revision: int = CONTRACT_REVISION
    profile: str = PROFILE


def _fail(code: str, path: str, detail: str) -> NoReturn:
    raise GlossaryV3Error(code, path, detail)


def _depth_check(text: str) -> None:
    """Bound container nesting before handing untrusted text to the decoder."""
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_DEPTH:
                _fail("limit", "$", "JSON depth")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                _fail("invalid_json", "$", "unexpected closing delimiter")


def _parse_int(text: str) -> int:
    if len(text.removeprefix("-")) > _MAX_INTEGER_DIGITS:
        _fail("limit", "$", "integer digits")
    return int(text)


def _reject_number(_: str) -> NoReturn:
    _fail("invalid_number", "$", "only JSON integers are supported")


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("duplicate_key", "$", f"duplicate object key {ascii(key[:64])}")
        result[key] = value
    return result


def _check_tree(value: Any) -> None:
    """Count JSON values and keys, and bound strings before shape checks."""
    pending = [value]
    count = 0
    while pending:
        item = pending.pop()
        count += 1
        if count > _MAX_NODES:
            _fail("limit", "$", "JSON nodes")
        if isinstance(item, dict):
            count += len(item)
            if count > _MAX_NODES:
                _fail("limit", "$", "JSON nodes")
            for key in item:
                _check_string_size(key, _MAX_KEY, "object key")
                if key in _TOOL_KEYS:
                    _fail("unsupported_field", "$", f"tool-specific key {key}")
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            _check_string_size(item, _MAX_STRING, "string")


def _check_string_size(value: str, maximum: int, kind: str) -> None:
    if len(value) > maximum:
        _fail("limit", "$", kind)
    if re.search(r"[\ud800-\udfff]", value):
        _fail("invalid_unicode", "$", "unpaired surrogate")


def _shape(
    value: Any, path: str, required: str, optional: str = ""
) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail("shape", path, "expected object")
    keys = set(required.split())
    if missing := keys - value.keys():
        _fail("shape", path, f"missing field {min(missing)}")
    if extra := value.keys() - keys - set(optional.split()):
        _fail("unsupported_field", path, f"unknown field {ascii(min(extra))}")
    return value


def _string(
    value: Any, path: str, *, empty: bool = False, maximum: int | None = None
) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        _fail("shape", path, "expected string" if empty else "expected nonblank string")
    if maximum is not None and len(value) > maximum:
        _fail("limit", path, "literal length")
    return value


def _integer(value: Any, path: str, low: int = 1, high: int | None = None) -> int:
    if type(value) is not int or value < low or (high is not None and value > high):
        _fail("shape", path, "expected integer in range")
    return value


def _choice(value: Any, path: str, choices: str | tuple[str, ...]) -> str:
    options = choices.split() if isinstance(choices, str) else choices
    if not isinstance(value, str) or value not in options:
        _fail("shape", path, "unsupported enum value")
    return value


def _array(
    value: Any,
    path: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
    check: Callable[[Any, str], Any] | None = None,
    unique: bool = False,
) -> list[Any]:
    if not isinstance(value, list) or len(value) < minimum:
        _fail("shape", path, f"expected array with at least {minimum} items")
    if len(value) > (_MAX_LIST if maximum is None else maximum):
        _fail("limit", path, "array items")
    if check is not None:
        for index, item in enumerate(value):
            check(item, f"{path}[{index}]")
    if unique and len(set(value)) != len(value):
        _fail("shape", path, "array items must be unique")
    return value


def _literal(value: Any, path: str) -> str:
    return _string(value, path, maximum=_MAX_LITERAL)


def _unit_id(value: Any, path: str) -> int:
    return _integer(value, path, 100_000, 999_999)


def _voice_id(value: Any, path: str) -> None:
    if not re.fullmatch(r"[a-z0-9_]+", _string(value, path)):
        _fail("shape", path, "invalid voice ID")


def _validate_meta(value: Any) -> None:
    path = "$.meta"
    meta = _shape(value, path, "role updated_at policy id_ranges placeholder")
    _string(meta["role"], f"{path}.role")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", _string(meta["updated_at"], f"{path}.updated_at")):
        _fail("shape", f"{path}.updated_at", "expected YYYY-MM-DD")
    policy = meta["policy"]
    if not isinstance(policy, dict):
        _fail("shape", f"{path}.policy", "expected object")
    for key, prose in policy.items():
        _string(prose, f"{path}.policy[{ascii(key)}]", empty=True)

    ranges = _shape(meta["id_ranges"], f"{path}.id_ranges", " ".join(b[0] for b in _ID_BANDS.values()))
    for key, low, high in _ID_BANDS.values():
        bounds = ranges[key]
        if bounds != [low, high] or any(type(bound) is not int for bound in bounds):
            _fail("unsupported_id_range", f"{path}.id_ranges.{key}", "expected supported ID band")

    path = "$.meta.placeholder"
    placeholder = _shape(meta["placeholder"], path, "template slotted_template regex leak_regex tags")
    for key, expected in _TOKEN_DECLARATIONS.items():
        if placeholder[key] != expected:
            _fail("fixed_placeholder", f"{path}.{key}", "unsupported placeholder declaration")
    tags = placeholder["tags"]
    if (
        not isinstance(tags, list)
        or len(tags) != len(_TAGS)
        or any(type(tag) is not str for tag in tags)
        or set(tags) != _TAGS
    ):
        _fail("fixed_placeholder", f"{path}.tags", "expected the five supported unique tags")


def _validate_guardrails(value: Any) -> None:
    path = "$.guardrails"
    guardrails = _shape(value, path, "protected_contexts", "forbidden_rhs_patterns")
    rules = guardrails.get("forbidden_rhs_patterns", [])
    rule_path = f"{path}.forbidden_rhs_patterns"
    if not isinstance(rules, list):
        _fail("shape", rule_path, "expected array")
    if not rules:
        _fail("missing_rule", rule_path, "expected TL_NOTE_LEAK")
    if len(rules) > 1:
        if sum(isinstance(rule, dict) and rule.get("id") == "TL_NOTE_LEAK" for rule in rules) > 1:
            _fail("duplicate_rule", rule_path, "duplicate TL_NOTE_LEAK")
        _fail("unknown_rule", rule_path, "expected exactly one TL_NOTE_LEAK")
    rule = _shape(rules[0], f"{rule_path}[0]", "id pattern reason")
    if rule["id"] != "TL_NOTE_LEAK":
        _fail("unknown_rule", rule_path, "expected TL_NOTE_LEAK")
    if rule["pattern"] != _TL_NOTE_PATTERN:
        _fail("changed_rule", rule_path, "unsupported TL_NOTE_LEAK pattern")
    _string(rule["reason"], f"{rule_path}[0].reason")
    _array(guardrails["protected_contexts"], f"{path}.protected_contexts", check=_string)


def _validate_honorifics(value: Any) -> None:
    path = "$.honorifics"
    honorifics = _shape(value, path, "policy suffixes suffix_lexeme_excludes standalone_or_kinship")
    _string(honorifics["policy"], f"{path}.policy")
    for key in ("suffix_lexeme_excludes", "standalone_or_kinship"):
        _array(honorifics[key], f"{path}.{key}", unique=True, check=_literal)
    slots: set[str] = set()
    suffixes: set[str] = set()
    for index, item in enumerate(_array(honorifics["suffixes"], f"{path}.suffixes", minimum=1)):
        slot_path = f"{path}.suffixes[{index}]"
        slot = _shape(item, slot_path, "slot jp en")
        name = _string(slot["slot"], f"{slot_path}.slot")
        if name not in _SLOTS or name in slots or slot["en"] != f"-{name}":
            _fail("honorific_slot", slot_path, "unknown, duplicate or changed suffix slot")
        slots.add(name)
        forms = _array(
            slot["jp"], f"{slot_path}.jp", minimum=1, maximum=_MAX_SLOT_FORMS,
            check=_literal, unique=True,
        )
        if suffixes.intersection(forms):
            _fail("honorific_slot", slot_path, "duplicate JP suffix across slots")
        suffixes.update(forms)
        if len(suffixes) > _MAX_SUFFIXES:
            _fail("limit", slot_path, "total suffixes")
    if slots != _SLOTS:
        _fail("honorific_slot", path, "missing supported suffix slot")


def _validate_entry(item: Any, path: str) -> None:
    entry = _shape(
        item, path, "id category jp en",
        "status replaced_by subtype aliases_jp plural_en entity_id surface_role "
        "gender pronoun number gender_status self_ref_style members db_ref voice_id "
        "mode contexts boundary_override allow_honorific_slot jp_exclude enforce avoid "
        "speaker_hint target_hint provenance notes",
    )
    category = _choice(entry["category"], f"{path}.category", tuple(_ID_BANDS))
    _, low, high = _ID_BANDS[category]
    _integer(entry["id"], f"{path}.id", low, high)
    for key in ("jp", "en", "plural_en"):
        if key in entry:
            _literal(entry[key], f"{path}.{key}")
    for key in ("subtype", "speaker_hint", "target_hint", "provenance", "notes"):
        if key in entry:
            _string(entry[key], f"{path}.{key}")
    for key in ("entity_id", "replaced_by"):
        if key in entry:
            _integer(entry[key], f"{path}.{key}")
    for key, maximum in (
        ("aliases_jp", _MAX_ALIASES), ("jp_exclude", _MAX_EXCLUSIONS), ("avoid", _MAX_AVOIDS)
    ):
        if key in entry:
            _array(entry[key], f"{path}.{key}", maximum=maximum, check=_literal, unique=True)
    for key, choices in (
        ("status", "active deprecated"),
        ("surface_role", "alias nickname"),
        ("gender", "F M U N"),
        ("pronoun", "she he they it"),
        ("number", "singular plural"),
        ("gender_status", "verified unverified"),
        ("self_ref_style", "first_person third_person_name mixed"),
        ("mode", "auto context_gated scoped prompt_only"),
        ("boundary_override", "katakana_word none"),
        ("enforce", "error warning advisory none"),
    ):
        if key in entry:
            _choice(entry[key], f"{path}.{key}", choices)
    if "contexts" in entry:
        _array(
            entry["contexts"], f"{path}.contexts", minimum=1, unique=True,
            check=lambda value, location: _choice(value, location, _CONTEXTS),
        )
    if "allow_honorific_slot" in entry and type(entry["allow_honorific_slot"]) is not bool:
        _fail("shape", f"{path}.allow_honorific_slot", "expected boolean")
    if "voice_id" in entry:
        _voice_id(entry["voice_id"], f"{path}.voice_id")
    if "members" in entry:
        _array(entry["members"], f"{path}.members", minimum=2, unique=True, check=_integer)
    if "db_ref" in entry:
        ref_path = f"{path}.db_ref"
        ref = _shape(entry["db_ref"], ref_path, "", "base_unit_id unit_ids")
        if "base_unit_id" in ref:
            _unit_id(ref["base_unit_id"], f"{ref_path}.base_unit_id")
        if "unit_ids" in ref:
            _array(ref["unit_ids"], f"{ref_path}.unit_ids", minimum=1, unique=True, check=_unit_id)
    mode = entry.get("mode", "prompt_only")
    if mode == "scoped" and category != "variant":
        _fail("shape", f"{path}.mode", "scoped requires variant category")
    if "entity_id" in entry:
        if "surface_role" not in entry or _IDENTITY_FIELDS.intersection(entry):
            _fail("alias_identity", path, "linked entries require a role and inherit identity")
    elif "surface_role" in entry:
        _fail("alias_identity", path, "surface_role requires entity_id")
    elif category == "character" or (category == "nickname" and mode in {"auto", "context_gated"}):
        if not {"gender", "pronoun", "gender_status"} <= entry.keys():
            _fail("shape", path, "missing required canonical identity fields")


def _validate_voices(value: Any) -> dict[str, Record]:
    result: dict[str, Record] = {}
    path = "$.character_voices"
    for index, item in enumerate(_array(value, path, maximum=_MAX_VOICES)):
        location = f"{path}[{index}]"
        voice = _shape(
            item, location,
            "voice_id entity_id first_person_jp calls_yuuki speech_markers_jp tone tl_guidance",
            "exclude_unit_ids",
        )
        key = voice["voice_id"]
        _voice_id(key, f"{location}.voice_id")
        if key in result:
            _fail("duplicate_voice", location, "duplicate voice ID")
        _integer(voice["entity_id"], f"{location}.entity_id")
        for field in ("first_person_jp", "speech_markers_jp"):
            _array(voice[field], f"{location}.{field}", check=_literal)
        _string(voice["calls_yuuki"], f"{location}.calls_yuuki", empty=True)
        for field in ("tone", "tl_guidance"):
            _string(voice[field], f"{location}.{field}")
        if "exclude_unit_ids" in voice:
            _array(voice["exclude_unit_ids"], f"{location}.exclude_unit_ids", check=_unit_id, unique=True)
        result[key] = voice
    return result


def _active(entry: Record) -> bool:
    return entry.get("status", "active") == "active"


@dataclass(slots=True)
class _WorkBudget:
    used: int = 0

    def charge(self, amount: int = 1) -> None:
        self.used += amount
        if self.used > _MAX_WORK:
            _fail("limit", "$", "semantic work")


def _canonical_ref(
    entries: Mapping[int, Record], key: int, path: str, *,
    active: bool = True, category: str | None = None,
) -> Record:
    target = entries.get(key)
    if target is None:
        _fail("missing_reference", path, f"unknown entry ID {key}")
    if "entity_id" in target or (category is not None and target["category"] != category):
        _fail("reference_kind", path, f"incorrect reference target {key}")
    if active and not _active(target):
        _fail("deprecated_reference", path, f"entry {key} is deprecated")
    return target


def _validate_successors(entries: Mapping[int, Record], work: _WorkBudget) -> None:
    verified: set[int] = set()
    for key, entry in entries.items():
        work.charge()
        if "replaced_by" not in entry or key in verified:
            continue
        seen: set[int] = set()
        current = key
        while current not in verified:
            work.charge()
            if current in seen:
                _fail("replacement_cycle", f"entries[{key}].replaced_by", f"cycle at {current}")
            target = entries.get(current)
            if target is None:
                _fail("missing_reference", f"entries[{key}].replaced_by", f"unknown entry ID {current}")
            if _active(target):
                if "replaced_by" in target:
                    _fail("replacement_status", f"entries[{current}].replaced_by", "expected deprecated entry")
                break
            if "replaced_by" not in target:
                _fail("replacement_terminal", f"entries[{key}].replaced_by", "chain must end at an active entry")
            seen.add(current)
            current = target["replaced_by"]
        verified.update(seen)


def _validate_links(
    entries: Mapping[int, Record], voices: Mapping[str, Record], work: _WorkBudget
) -> None:
    for key, entry in entries.items():
        path = f"entries[{key}]"
        members = entry.get("members", ())
        work.charge(4 + len(members))
        canon = entry
        if "entity_id" in entry:
            if entry["entity_id"] == key:
                _fail("alias_identity", path, "alias cannot refer to itself")
            canon = _canonical_ref(entries, entry["entity_id"], f"{path}.entity_id", active=_active(entry))
        for member in members:
            _canonical_ref(entries, member, f"{path}.members", active=_active(entry))
        if _active(entry) and entry.get("mode") == "auto" and canon.get("gender_status") != "verified":
            _fail("unverified_auto", path, "auto mode requires verified canonical identity metadata")
        if "voice_id" in entry:
            voice = voices.get(entry["voice_id"])
            if voice is None or voice["entity_id"] != key:
                _fail("voice_reciprocity", f"{path}.voice_id", "missing reciprocal voice")
    for key, voice in voices.items():
        work.charge(2)
        path = f"character_voices[{key}]"
        target = _canonical_ref(entries, voice["entity_id"], f"{path}.entity_id")
        if target.get("voice_id") != key:
            _fail("voice_reciprocity", path, "missing reciprocal entry")


def _validate_unit_map(
    raw: Any, path: str, entries: Mapping[int, Record], work: _WorkBudget, *, override: bool
) -> None:
    if not isinstance(raw, dict):
        _fail("shape", path, "expected object")
    if len(raw) > _MAX_UNIT_RECORDS:
        _fail("limit", path, "unit records")
    for key, item in raw.items():
        work.charge(5)
        location = f"{path}[{ascii(key)}]"
        if not re.fullmatch(r"[1-9][0-9]{5}", key):
            _fail("shape", location, "expected six-digit ASCII unit ID")
        record = (
            _shape(item, location, "entry_id display_en", "variant_entry_id base_en variant_en notes")
            if override else _shape(item, location, "display_en", "entry_id notes")
        )
        _literal(record["display_en"], f"{location}.display_en")
        if "notes" in record:
            _string(record["notes"], f"{location}.notes", empty=True)
        for field, spelling, category in (
            ("entry_id", "base_en", "character" if override else None),
            ("variant_entry_id", "variant_en", "variant"),
        ):
            if spelling in record:
                _literal(record[spelling], f"{location}.{spelling}")
            if field in record:
                ref_path = f"{location}.{field}"
                target = _canonical_ref(entries, _integer(record[field], ref_path), ref_path, category=category)
                if spelling in record and record[spelling] != target["en"]:
                    _fail("display_reference", f"{location}.{spelling}", "must agree with referenced English")


def _normalize_display_key(value: str) -> str:
    return re.sub(r"\s*&\s*", "&", " ".join(value.replace("＆", "&").split()))


def _index_displays(
    entries: Mapping[int, Record], work: _WorkBudget
) -> tuple[Mapping[str, tuple[int, ...]], Mapping[str, tuple[int, ...]]]:
    characters: dict[str, list[int]] = {}
    variants: dict[str, list[int]] = {}
    candidates: dict[tuple[str, bool], int] = {}
    auto_contexts: dict[str, int] = {}
    surface_count = 0
    all_contexts = (1 << len(_CONTEXTS)) - 1
    for key, entry in entries.items():
        work.charge()
        if not _active(entry):
            continue
        category = entry["category"]
        display = characters if category == "character" else variants if category == "variant" else None
        mode = entry.get("mode", "prompt_only")
        contexts = entry.get("contexts", ("all",))
        mask = all_contexts if "all" in contexts else sum(1 << _CONTEXTS.index(ctx) for ctx in contexts)
        seen_display: set[str] = set()
        for surface in dict.fromkeys((entry["jp"], *entry.get("aliases_jp", ()))):
            surface_count += 1
            if surface_count > _MAX_SURFACES:
                _fail("limit", "$.entries", "indexed surfaces")
            work.charge(10)
            if mode == "auto":
                if auto_contexts.get(surface, 0) & mask:
                    _fail("candidate_conflict", f"entries[{key}]", "overlapping auto surfaces")
                auto_contexts[surface] = auto_contexts.get(surface, 0) | mask
            if category in {"character", "nickname"} and mode in {"auto", "context_gated"}:
                candidate = (surface, category == "nickname")
                if candidates.get(candidate, 0) & mask:
                    _fail("candidate_conflict", f"entries[{key}]", "overlapping equal-priority surfaces")
                candidates[candidate] = candidates.get(candidate, 0) | mask
            if display is None:
                continue
            normalized = _normalize_display_key(surface)
            if normalized in seen_display:
                continue
            seen_display.add(normalized)
            ids = display.setdefault(normalized, [])
            if ids and entries[ids[0]]["en"] != entry["en"]:
                _fail("display_conflict", f"entries[{key}]", "conflicting normalized display")
            ids.append(key)
    return (
        MappingProxyType({surface: tuple(sorted(ids)) for surface, ids in characters.items()}),
        MappingProxyType({surface: tuple(sorted(ids)) for surface, ids in variants.items()}),
    )


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _snapshot(raw: Any, sha256: str) -> GlossarySnapshot:
    data = _shape(
        raw, "$", "schema_version meta entries unit_overrides honorifics character_voices guardrails",
        "$schema non_playable_units",
    )
    if type(data["schema_version"]) is not int or data["schema_version"] != 3:
        _fail("unsupported_schema", "$.schema_version", "expected integer 3")
    if "$schema" in data:
        _string(data["$schema"], "$.$schema", empty=True)
    _validate_meta(data["meta"])
    _validate_guardrails(data["guardrails"])
    _validate_honorifics(data["honorifics"])
    entries: dict[int, Record] = {}
    for index, item in enumerate(_array(data["entries"], "$.entries", minimum=1, maximum=_MAX_ENTRIES)):
        location = f"$.entries[{index}]"
        _validate_entry(item, location)
        key = item["id"]
        if key in entries:
            _fail("duplicate_entry", location, f"duplicate entry ID {key}")
        entries[key] = item
    voices = _validate_voices(data["character_voices"])
    work = _WorkBudget()
    _validate_links(entries, voices, work)
    _validate_successors(entries, work)
    _validate_unit_map(data["unit_overrides"], "$.unit_overrides", entries, work, override=True)
    _validate_unit_map(data.get("non_playable_units", {}), "$.non_playable_units", entries, work, override=False)
    characters, variants = _index_displays(entries, work)
    frozen = _freeze(data)
    return GlossarySnapshot(
        sha256, frozen, MappingProxyType({entry["id"]: entry for entry in frozen["entries"]}),
        characters, variants,
    )


def load_glossary_v3(path: str | Path) -> GlossarySnapshot:
    """Load an explicitly selected local file without activating or caching it."""
    path = Path(path)
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            _fail("file_type", "$", "expected a regular file")
        with path.open("rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                _fail("file_type", "$", "expected a regular file")
            raw = stream.read(_MAX_BYTES + 1)
    except OSError as exc:
        raise GlossaryV3Error("file_read", "$", "unable to read glossary file") from exc
    if len(raw) > _MAX_BYTES:
        _fail("limit", "$", "file bytes")
    try:
        source = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise GlossaryV3Error("invalid_utf8", "$", f"invalid bytes at offset {exc.start}") from exc
    _depth_check(source)
    try:
        data = json.loads(
            source, object_pairs_hook=_object_pairs, parse_int=_parse_int,
            parse_float=_reject_number, parse_constant=_reject_number,
        )
    except json.JSONDecodeError as exc:
        raise GlossaryV3Error("invalid_json", "$", f"invalid JSON at offset {exc.pos}") from exc
    _check_tree(data)
    return _snapshot(data, hashlib.sha256(raw).hexdigest())
