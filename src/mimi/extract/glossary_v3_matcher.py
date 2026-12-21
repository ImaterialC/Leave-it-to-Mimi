"""Unmasked per-occurrence Glossary v3 terminology matcher (Contract Revision 1).

Operates strictly over a validated immutable :class:`~mimi.extract.glossary_v3.GlossarySnapshot`
for the explicit ``v3-safe-external-1`` profile. Produces deterministic unmasked terminology
guidance, observed honorific forms, stutter skips, ``context_gated`` abstentions, runtime
conflict diagnostics, and per-entry :class:`AvoidRule` records for RT-06 Gate 5 enforcement.

Key invariants:
- Pure stdlib-only: zero disk I/O, zero DB reads, zero mutation, zero network access.
- Zero placeholder masking or text rewriting; zero ``character_voices`` or speaker inference.
- Fixed local Contract Revision 1 predicate regexes only (zero external regex compilation).
- Finite input, candidate, match, and work bounds failing closed with
  :class:`~mimi.extract.glossary_v3.GlossaryV3Error` (never silently truncating).
- Scoped variants and deprecated entries are strictly excluded from matching.
- Absent explicit positive occurrence authority (``authorized_entity_ids``),
  ``context_gated`` entries abstain with explicit diagnostics while unrelated unambiguous
  ``auto`` and ``prompt_only`` entries remain matched.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from .glossary_v3 import GlossarySnapshot, GlossaryV3Error, Record

ALLOWED_GLOSSARY_CONTEXTS: tuple[str, ...] = (
    "all",
    "dialogue",
    "ui",
    "unit_name",
    "profile",
)
GlossaryContext = Literal["all", "dialogue", "ui", "unit_name", "profile"]
MatchTier = Literal["auto", "context_gated", "prompt_only"]
EnforceLevel = Literal["error", "warning", "advisory", "none"]

# Finite safety bounds (Contract §6: fail closed with GlossaryV3Error("limit", ...), never truncate)
MAX_INPUT_CHARS = 32_768
MAX_OCCURRENCE_CANDIDATES = 4_096
MAX_OCCURRENCE_MATCHES = 1_024
MAX_MATCH_WORK = 250_000

RAW_PLACEHOLDER_SENTINEL = "[[G_"
_UNPAIRED_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

# Fixed Contract Revision 1 predicate regexes (zero external regex compilation)
PURE_KATAKANA_RE = re.compile(r"^[ァ-ヶー・＝=＆&]+$")
KATAKANA_CHAR_RE = re.compile(r"[ァ-ヶー]")
TRAILING_ELONGATION_RE = re.compile(
    r"^([ーッっ]+)(?=$|[\s。、！？!?…「」『』（）()♪☆♡～〜・,.:;\"'\\])"
)
ELONGATED_HONORIFIC_RE = re.compile(
    r"^(?:さ[ー～〜]+ん|く[ー～〜]+ん|ちゃ[ー～〜]+ん|さま[ー～〜]+|"
    r"せんぱ[ー～〜]+い|せんせ[ー～〜]+い|きゅ[ー～〜]+ん|は[ー～〜]+ん|"
    r"た[ー～〜]+ん|っち[ー～〜]+)"
)
PROTECTED_SPAN_RE = re.compile(
    r"<(?:color|size|b|i|rub|/color|/size|/b|/i|/rub)(?:[^<>]*)?>"
    r"|\[(?:[0-9A-Fa-f]{6,8}(?:[,-][0-9A-Fa-f]{6,8})?|-)\]"
    r"|\[rub:[^\]\r\n]*\]|\[/rub\]"
    r"|\[/?size(?:=[^\]\r\n]*)?\]"
    r"|\[url=[^\]\r\n]*\]|\[/url\]"
    r"|\[/\]"
    r"|\[/?(?:b|i|u|s|sub|sup|c)\]"
    r"|\{[A-Za-z0-9_]+\}"
    r"|%[sd]"
    r"|\\n|\r\n|\r|\n|%3D",
    re.IGNORECASE,
)
REGEX_LINE_EXTRA_PROTECTED_RE = re.compile(r"\([^)]*\)|\[[^\]]*\]|\\.")
KATAKANA_STUTTER_RE = re.compile(r"([ァ-ヶ]{1,2})[ーッっ]?([、・… \t\u3000]+)$")
KISHI_STUTTER_RE = re.compile(r"(?:^|[\s「『（(。！？!?…　]|\\n)き[、・…]+$")

_ENFORCE_RANK: Mapping[str, int] = MappingProxyType(
    {"none": 0, "advisory": 1, "warning": 2, "error": 3}
)
_TIER_ORDER: tuple[MatchTier, ...] = ("auto", "context_gated", "prompt_only")

# Explicit deterministic map covering 100% of the 87 non-relation_only (source_table, field_path)
# pairs declared in config/extraction_schema.json (10 unit_name + 13 profile + 5 dialogue + 59 ui).
EXPLICIT_FIELD_CONTEXTS: Mapping[tuple[str, str], GlossaryContext] = MappingProxyType(
    {
        # unit_name (10)
        ("unit_data", "unit_name"): "unit_name",
        ("unit_profile", "unit_name"): "unit_name",
        ("unit_background", "unit_name"): "unit_name",
        ("unit_enemy_data", "unit_name"): "unit_name",
        ("talent_quest_enemy_parameter", "name"): "unit_name",
        ("abyss_enemy_parameter", "name"): "unit_name",
        ("event_navi_comment", "character_name"): "unit_name",
        ("seven_navi_comment", "character_name"): "unit_name",
        ("caravan_navi_comment", "character_name"): "unit_name",
        ("caravan_buddy", "name"): "unit_name",
        # profile (13)
        ("unit_data", "comment"): "profile",
        ("unit_profile", "catch_copy"): "profile",
        ("unit_profile", "self_text"): "profile",
        ("unit_profile", "favorite"): "profile",
        ("unit_profile", "guild"): "profile",
        ("unit_profile", "race"): "profile",
        ("unit_profile", "voice"): "profile",
        ("unit_profile", "age"): "profile",
        ("unit_profile", "weight"): "profile",
        ("unit_profile", "blood_type"): "profile",
        ("unit_background", "bg_name"): "profile",
        ("unit_enemy_data", "comment"): "profile",
        ("enemy_comment_override", "comment"): "profile",
        # dialogue (5)
        ("unit_comments", "description"): "dialogue",
        ("room_unit_comments", "description"): "dialogue",
        ("event_navi_comment", "description"): "dialogue",
        ("seven_navi_comment", "description"): "dialogue",
        ("caravan_navi_comment", "description"): "dialogue",
        # ui (59)
        ("skill_data", "name"): "ui",
        ("skill_data", "description"): "ui",
        ("skill_action", "description"): "ui",
        ("skill_action", "level_up_disp"): "ui",
        ("unique_equipment_data", "equipment_name"): "ui",
        ("unique_equipment_data", "description"): "ui",
        ("equipment_data", "equipment_name"): "ui",
        ("equipment_data", "description"): "ui",
        ("ex_equipment_category", "category_name"): "ui",
        ("ex_equipment_data", "name"): "ui",
        ("ex_equipment_data", "description"): "ui",
        ("item_data", "item_name"): "ui",
        ("item_data", "description"): "ui",
        ("emblem_data", "emblem_name"): "ui",
        ("quest_area_data", "area_name"): "ui",
        ("quest_area_data", "area_display_name"): "ui",
        ("quest_data", "quest_name"): "ui",
        ("daily_mission_data", "description"): "ui",
        ("room_item", "name"): "ui",
        ("room_item_detail", "item_detail"): "ui",
        ("caravan_dish", "name"): "ui",
        ("caravan_dish", "new_line_name"): "ui",
        ("caravan_dish", "description"): "ui",
        ("caravan_dish", "effect_description"): "ui",
        ("caravan_dish", "sub_effect_description"): "ui",
        ("caravan_buddy", "description"): "ui",
        ("caravan_buddy", "effect_description1"): "ui",
        ("caravan_buddy", "effect_description2"): "ui",
        ("caravan_buff_disp", "description"): "ui",
        ("caravan_treasure", "name"): "ui",
        ("caravan_treasure", "new_line_name"): "ui",
        ("caravan_treasure", "description"): "ui",
        ("caravan_event_effect", "description"): "ui",
        ("caravan_rival_bonus", "label_text"): "ui",
        ("talent", "talent_name"): "ui",
        ("unit_role_type", "unit_role_name"): "ui",
        ("unit_role_mastery_slot_data", "name"): "ui",
        ("talent_quest_data", "quest_name"): "ui",
        ("talent_quest_battle_effect", "effect_name"): "ui",
        ("talent_quest_battle_effect", "description"): "ui",
        ("knight_mission_data", "description"): "ui",
        ("abyss_schedule", "title"): "ui",
        ("abyss_quest_data", "quest_name"): "ui",
        ("abyss_battle_effect", "effect_name"): "ui",
        ("abyss_battle_effect", "description"): "ui",
        ("tdf_battle_effect", "effect_name"): "ui",
        ("tdf_battle_effect", "description"): "ui",
        ("chara_story_status", "unlock_story_name"): "ui",
        ("story_detail", "title"): "ui",
        ("story_detail", "sub_title"): "ui",
        ("event_story_detail", "title"): "ui",
        ("event_story_detail", "sub_title"): "ui",
        ("dear_story_detail", "title"): "ui",
        ("dear_story_detail", "sub_title"): "ui",
        ("tower_story_detail", "title"): "ui",
        ("tower_story_detail", "sub_title"): "ui",
        ("seven_story_data", "title"): "ui",
        ("seven_story_data", "sub_title"): "ui",
        ("tips", "title"): "ui",
    }
)


def resolve_v3_entry_context(
    source_table: str,
    field_path: str,
    category: str = "",
) -> GlossaryContext:
    """Map a MasterDB ``(source_table, field_path, category)`` to one specific v3 context.

    Never returns ``"all"``. Checks :data:`EXPLICIT_FIELD_CONTEXTS` first; category-based
    fallback applies only to synthetic or future tables not yet declared in the explicit map.
    """
    explicit = EXPLICIT_FIELD_CONTEXTS.get((source_table, field_path))
    if explicit is not None:
        return explicit
    if category in {"Character", "Enemies", "Events", "Caravan"} and field_path in {
        "unit_name",
        "character_name",
    }:
        return "unit_name"
    if category == "Character" or (category == "Enemies" and field_path == "comment"):
        return "profile"
    if category in {"HomeScreen", "GuildHouse"} or (
        category in {"Events", "Caravan"} and field_path == "description"
    ):
        return "dialogue"
    return "ui"


@dataclass(frozen=True, slots=True)
class ObservedHonorificForm:
    matched_jp: str
    rendered_en: str
    slot: str
    slot_en: str


@dataclass(frozen=True, slots=True)
class OccurrenceSpanMatch:
    """Single accepted Tier A unmasked occurrence match (no placeholder tokens)."""

    start: int
    end: int
    consume_end: int
    surface_jp: str
    matched_jp: str
    resolved_term_id: int
    source_entry_id: int
    entity_id: int
    category: str
    mode: Literal["auto", "context_gated"]
    en: str
    slot: str | None = None
    slot_en: str | None = None
    trailing_elongation: str | None = None

    @property
    def rendered_en(self) -> str:
        return f"{self.en}{self.slot_en}" if self.slot_en else self.en


@dataclass(frozen=True, slots=True)
class StutterSkip:
    snippet: str
    surface_jp: str
    source_entry_id: int
    resolved_term_id: int
    entity_id: int
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class AbstentionRecord:
    source_entry_id: int
    entity_id: int
    category: str
    surface_jp: str
    start: int
    end: int
    reason: Literal["context_gated_no_authority"] = "context_gated_no_authority"


@dataclass(frozen=True, slots=True)
class ConflictRecord:
    start: int
    end: int
    surface_jp: str
    source_entry_ids: tuple[int, ...]
    reason: Literal["equal_priority_conflict"] = "equal_priority_conflict"


@dataclass(frozen=True, slots=True)
class AvoidRule:
    """Exact per-entry avoid rule for Gate 5 enforcement (zero cross-entry severity escalation)."""

    entry_id: int
    jp: str
    en: str
    plural_en: str
    enforce: EnforceLevel
    avoid: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatchedTerm:
    """Deduplicated per-occurrence unmasked guidance & RT-06 audit metadata.

    NOTE: ``avoid`` and ``enforce`` are prompt-guidance summary fields ONLY.
    RT-06 Gate 5 MUST evaluate per-entry ``avoid_rules`` (or ``snapshot.entries_by_id[eid]``
    for each ``eid in audit_entry_ids``) independently to avoid severity cross-escalation
    and to preserve per-entry ``en``/``plural_en`` case-sensitivity (CONTRACT.md §5).
    """

    term_id: int
    source_entry_ids: tuple[int, ...]
    audit_entry_ids: tuple[int, ...]
    entity_id: int
    category: str
    jp: str
    en: str
    plural_en: str = ""
    avoid: tuple[str, ...] = ()
    enforce: EnforceLevel = "advisory"
    avoid_rules: tuple[AvoidRule, ...] = ()
    notes: str = ""
    match_tiers: tuple[MatchTier, ...] = ()
    matched_surfaces: tuple[str, ...] = ()
    observed_forms: tuple[ObservedHonorificForm, ...] = ()
    has_stutter_skip: bool = False


@dataclass(frozen=True, slots=True)
class OccurrenceMatchResult:
    context: GlossaryContext
    is_regex_line: bool
    matched_terms: tuple[MatchedTerm, ...]
    span_matches: tuple[OccurrenceSpanMatch, ...]
    stutter_skips: tuple[StutterSkip, ...]
    abstentions: tuple[AbstentionRecord, ...]
    conflicts: tuple[ConflictRecord, ...]

    @property
    def term_ids(self) -> frozenset[int]:
        return frozenset(t.term_id for t in self.matched_terms)


@dataclass(slots=True)
class _WorkBudget:
    limit: int = field(default_factory=lambda: MAX_MATCH_WORK)
    used: int = 0

    def charge(self, amount: int = 1) -> None:
        self.used += amount
        if self.used > self.limit:
            raise GlossaryV3Error("limit", "matcher", f"match work exceeded {self.limit}")


@dataclass(frozen=True, slots=True)
class _IndexedEntry:
    entry: Record
    entry_id: int
    entity_id: int
    resolved_term_id: int
    category: str
    mode: MatchTier
    contexts: tuple[str, ...]
    surfaces: tuple[str, ...]
    jp_exclude: tuple[str, ...]
    is_nick_rank: int
    allow_honorific_slot: bool


@dataclass(frozen=True, slots=True)
class _TierACandidate:
    start: int
    end: int
    surface: str
    indexed: _IndexedEntry
    elongation: str | None


@dataclass(slots=True)
class _TermAccumulator:
    source_entry_ids: set[int] = field(default_factory=set)
    match_tiers: set[MatchTier] = field(default_factory=set)
    matched_surfaces: list[str] = field(default_factory=list)
    observed_forms: list[ObservedHonorificForm] = field(default_factory=list)
    has_stutter_skip: bool = False


def _find_all_intervals(text: str, needle: str, work: _WorkBudget) -> list[tuple[int, int]]:
    if not needle:
        return []
    out: list[tuple[int, int]] = []
    pos = 0
    needle_len = len(needle)
    while True:
        work.charge()
        idx = text.find(needle, pos)
        if idx == -1:
            break
        out.append((idx, idx + needle_len))
        pos = idx + 1
    return out


def _overlaps_any(start: int, end: int, intervals: Sequence[tuple[int, int]]) -> bool:
    for a, b in intervals:
        if start < b and a < end:
            return True
    return False


def _build_shadow_view(raw_text: str, work: _WorkBudget) -> tuple[str, list[int]]:
    """Strip literal ``\\n`` and real newlines while mapping shadow indices to raw indices."""
    n = len(raw_text)
    work.charge(n)
    chars: list[str] = []
    raw_indices: list[int] = []
    i = 0
    while i < n:
        ch = raw_text[i]
        if ch == "\\" and i + 1 < n and raw_text[i + 1] == "n":
            i += 2
            continue
        if ch == "\r" and i + 1 < n and raw_text[i + 1] == "\n":
            i += 2
            continue
        if ch in ("\r", "\n"):
            i += 1
            continue
        chars.append(ch)
        raw_indices.append(i)
        i += 1
    return "".join(chars), raw_indices


def _shadow_exclude_intervals(
    raw_text: str,
    shadow_text: str,
    shadow_to_raw: list[int],
    excludes: Sequence[str],
    work: _WorkBudget,
) -> list[tuple[int, int]]:
    """Compute raw ``[start, end)`` exclusion intervals from raw and newline-unwrapped shadow text."""
    intervals: list[tuple[int, int]] = []
    for ex in excludes:
        if not ex:
            continue
        work.charge()
        if ex in raw_text:
            intervals.extend(_find_all_intervals(raw_text, ex, work))
        if ex in shadow_text:
            for s_start, s_end in _find_all_intervals(shadow_text, ex, work):
                r_start = shadow_to_raw[s_start]
                r_end = shadow_to_raw[s_end - 1] + 1
                intervals.append((r_start, r_end))
    return intervals


def _is_stuttered(jp_text: str, start: int, surface: str) -> bool:
    """Apply Contract Revision 1 targeted katakana and ``き、騎士`` stutter checks."""
    if surface.startswith("騎士") and start >= 2:
        prefix = jp_text[max(0, start - 8) : start]
        if KISHI_STUTTER_RE.search(prefix):
            return True
    if start < 2 or not PURE_KATAKANA_RE.match(surface):
        return False
    prefix_window = jp_text[max(0, start - 6) : start]
    match = KATAKANA_STUTTER_RE.search(prefix_window)
    if not match:
        return False
    return surface.startswith(match.group(1))


def _check_katakana_boundary(jp_text: str, start: int, end: int) -> tuple[bool, str | None]:
    if start > 0 and KATAKANA_CHAR_RE.match(jp_text[start - 1]):
        return False, None
    if end < len(jp_text) and KATAKANA_CHAR_RE.match(jp_text[end]):
        match = TRAILING_ELONGATION_RE.match(jp_text[end:])
        if match:
            return True, match.group(1)
        return False, None
    return True, None


def _effective_boundary(entry: Record, surface: str) -> str:
    if "boundary_override" in entry:
        return str(entry["boundary_override"])
    if PURE_KATAKANA_RE.match(surface):
        return "katakana_word"
    return "none"


def _context_allows(contexts: tuple[str, ...], context: str) -> bool:
    return "all" in contexts or context in contexts


def _enforce_level(entry: Record) -> EnforceLevel:
    raw = str(entry.get("enforce", "advisory"))
    if raw in _ENFORCE_RANK:
        return raw  # type: ignore[return-value]
    return "advisory"


def _strictest_enforce(levels: Sequence[EnforceLevel]) -> EnforceLevel:
    if not levels:
        return "advisory"
    return max(levels, key=lambda lv: _ENFORCE_RANK[lv])


class GlossaryV3Matcher:
    """Immutable, order-independent unmasked terminology matcher bound to a v3 snapshot."""

    def __init__(self, snapshot: GlossarySnapshot) -> None:
        if not isinstance(snapshot, GlossarySnapshot):
            raise TypeError(f"snapshot must be a GlossarySnapshot, got {type(snapshot).__name__}")
        self.snapshot = snapshot

        hon = snapshot.data["honorifics"]
        suffixes: list[tuple[str, str, str]] = []
        for item in hon["suffixes"]:
            slot = str(item["slot"])
            en_suf = str(item["en"])
            for sjp in item["jp"]:
                suffixes.append((str(sjp), slot, en_suf))
        suffixes.sort(key=lambda pair: (-len(pair[0]), pair[0]))
        self._suffixes: tuple[tuple[str, str, str], ...] = tuple(suffixes)
        self._suffix_lexeme_excludes: tuple[str, ...] = tuple(
            str(x) for x in hon.get("suffix_lexeme_excludes", ())
        )

        competitive: list[_IndexedEntry] = []
        prompt_only: list[_IndexedEntry] = []

        for eid, entry in sorted(snapshot.entries_by_id.items()):
            if entry.get("status", "active") != "active":
                continue
            category = str(entry["category"])
            raw_mode = str(entry.get("mode", "prompt_only"))
            if category == "variant" or raw_mode == "scoped":
                continue

            surfaces = tuple(
                s for s in dict.fromkeys((str(entry["jp"]), *(str(a) for a in entry.get("aliases_jp", ())))) if s
            )
            if not surfaces:
                continue

            indexed = _IndexedEntry(
                entry=entry,
                entry_id=int(eid),
                entity_id=int(entry.get("entity_id", eid)),
                resolved_term_id=self.resolved_term_id_for(entry),
                category=category,
                mode=raw_mode,  # type: ignore[arg-type]
                contexts=tuple(str(c) for c in entry.get("contexts", ("all",))),
                surfaces=surfaces,
                jp_exclude=tuple(str(x) for x in entry.get("jp_exclude", ())),
                is_nick_rank=0 if category == "nickname" else 1,
                allow_honorific_slot=self._allow_honorific_slot(entry),
            )
            if category in {"character", "nickname"} and raw_mode in {"auto", "context_gated"}:
                competitive.append(indexed)
            elif category in {"character", "nickname", "guild", "term"} and raw_mode == "prompt_only":
                prompt_only.append(indexed)

        self._competitive_entries: tuple[_IndexedEntry, ...] = tuple(competitive)
        self._prompt_only_entries: tuple[_IndexedEntry, ...] = tuple(prompt_only)

    def _resolve_canonical(self, entry: Record) -> Record:
        if "entity_id" in entry:
            return self.snapshot.entries_by_id[int(entry["entity_id"])]
        return entry

    def resolved_term_id_for(self, entry: Record) -> int:
        """Return canonical ID for same-EN aliases; otherwise the entry's own ID."""
        if entry.get("surface_role") == "alias" and "entity_id" in entry:
            canon = self._resolve_canonical(entry)
            if entry["en"] == canon["en"]:
                return int(canon["id"])
        return int(entry["id"])

    def _allow_honorific_slot(self, entry: Record) -> bool:
        """Determine honorific-slot eligibility, inheriting ``number`` from canonical entry."""
        if "allow_honorific_slot" in entry:
            return bool(entry["allow_honorific_slot"])
        canon = self._resolve_canonical(entry)
        return entry["category"] == "character" and canon.get("number", "singular") == "singular"

    def _accumulate(
        self,
        acc_map: dict[int, _TermAccumulator],
        indexed: _IndexedEntry,
        *,
        surface: str,
        observed_form: ObservedHonorificForm | None = None,
        stuttered: bool = False,
    ) -> None:
        acc = acc_map.get(indexed.resolved_term_id)
        if acc is None:
            acc = _TermAccumulator()
            acc_map[indexed.resolved_term_id] = acc
        acc.source_entry_ids.add(indexed.entry_id)
        acc.match_tiers.add(indexed.mode)
        if surface not in acc.matched_surfaces:
            acc.matched_surfaces.append(surface)
        if observed_form is not None and observed_form not in acc.observed_forms:
            acc.observed_forms.append(observed_form)
        if stuttered:
            acc.has_stutter_skip = True

    def _build_matched_terms(self, acc_map: dict[int, _TermAccumulator]) -> tuple[MatchedTerm, ...]:
        if len(acc_map) > MAX_OCCURRENCE_MATCHES:
            raise GlossaryV3Error(
                "limit", "matcher", f"matched terms exceeded {MAX_OCCURRENCE_MATCHES}"
            )
        results: list[MatchedTerm] = []
        for term_id in sorted(acc_map.keys()):
            acc = acc_map[term_id]
            source_ids = tuple(sorted(acc.source_entry_ids))
            audit_ids = tuple(sorted(acc.source_entry_ids | {term_id}))
            term_entry = self.snapshot.entries_by_id[term_id]
            entity_id = int(term_entry.get("entity_id", term_id))

            avoid_rules_list: list[AvoidRule] = []
            summary_avoid: list[str] = []
            seen_summary_avoid: set[str] = set()
            enforce_levels: list[EnforceLevel] = []

            for eid in audit_ids:
                ae = self.snapshot.entries_by_id[eid]
                enf = _enforce_level(ae)
                enforce_levels.append(enf)
                raw_avoid = tuple(str(x) for x in ae.get("avoid", ()))
                if raw_avoid:
                    avoid_rules_list.append(
                        AvoidRule(
                            entry_id=eid,
                            jp=str(ae["jp"]),
                            en=str(ae["en"]),
                            plural_en=str(ae.get("plural_en", "")),
                            enforce=enf,
                            avoid=raw_avoid,
                        )
                    )
                    if enf != "none":
                        for bad in raw_avoid:
                            if bad not in seen_summary_avoid:
                                seen_summary_avoid.add(bad)
                                summary_avoid.append(bad)

            notes = str(term_entry.get("notes", ""))
            if not notes:
                for sid in source_ids:
                    src_notes = str(self.snapshot.entries_by_id[sid].get("notes", ""))
                    if src_notes:
                        notes = src_notes
                        break

            ordered_tiers = tuple(t for t in _TIER_ORDER if t in acc.match_tiers)
            results.append(
                MatchedTerm(
                    term_id=term_id,
                    source_entry_ids=source_ids,
                    audit_entry_ids=audit_ids,
                    entity_id=entity_id,
                    category=str(term_entry["category"]),
                    jp=str(term_entry["jp"]),
                    en=str(term_entry["en"]),
                    plural_en=str(term_entry.get("plural_en", "")),
                    avoid=tuple(summary_avoid),
                    enforce=_strictest_enforce(enforce_levels),
                    avoid_rules=tuple(avoid_rules_list),
                    notes=notes,
                    match_tiers=ordered_tiers,
                    matched_surfaces=tuple(acc.matched_surfaces),
                    observed_forms=tuple(acc.observed_forms),
                    has_stutter_skip=acc.has_stutter_skip,
                )
            )
        return tuple(results)

    def match_occurrence(
        self,
        jp_text: str,
        *,
        context: GlossaryContext = "dialogue",
        authorized_entity_ids: Collection[int] | None = None,
        is_regex_line: bool = False,
    ) -> OccurrenceMatchResult:
        """Match one unmasked JP occurrence under Contract Revision 1 predicates."""
        if not isinstance(jp_text, str):
            raise TypeError(f"jp_text must be a str, got {type(jp_text).__name__}")
        if type(is_regex_line) is not bool:
            raise TypeError(f"is_regex_line must be a bool, got {type(is_regex_line).__name__}")
        if not isinstance(context, str) or context not in ALLOWED_GLOSSARY_CONTEXTS:
            raise ValueError(
                f"Invalid context {context!r}; expected one of {ALLOWED_GLOSSARY_CONTEXTS}"
            )
        if len(jp_text) > MAX_INPUT_CHARS:
            raise GlossaryV3Error("limit", "source", f"input length exceeded {MAX_INPUT_CHARS}")
        if _UNPAIRED_SURROGATE_RE.search(jp_text):
            raise GlossaryV3Error("invalid_unicode", "source", "unpaired surrogate in input text")
        if RAW_PLACEHOLDER_SENTINEL.lower() in jp_text.lower():
            raise GlossaryV3Error(
                "placeholder_sentinel",
                "source",
                f"raw JP input contains forbidden placeholder sentinel {RAW_PLACEHOLDER_SENTINEL!r}",
            )

        auth_set: frozenset[int] = frozenset()
        if authorized_entity_ids is not None:
            validated_ids: list[int] = []
            for item in authorized_entity_ids:
                if type(item) is not int:
                    raise TypeError(
                        f"authorized_entity_ids must contain int values only, got {type(item).__name__}"
                    )
                validated_ids.append(item)
            auth_set = frozenset(validated_ids)

        work = _WorkBudget()
        protected: list[tuple[int, int]] = [
            (m.start(), m.end()) for m in PROTECTED_SPAN_RE.finditer(jp_text)
        ]
        if is_regex_line:
            for m in REGEX_LINE_EXTRA_PROTECTED_RE.finditer(jp_text):
                protected.append((m.start(), m.end()))
        work.charge(len(protected))

        shadow_text, shadow_to_raw = _build_shadow_view(jp_text, work)

        # Step A: Collect Tier A candidates, isolating unauthorized context_gated candidates.
        active_candidates: list[_TierACandidate] = []
        gated_abstain_candidates: list[_TierACandidate] = []
        total_candidates = 0

        for indexed in self._competitive_entries:
            work.charge()
            if not _context_allows(indexed.contexts, context):
                continue
            present_surfaces = [s for s in indexed.surfaces if s in jp_text]
            if not present_surfaces:
                continue
            is_unauthorized_gated = (
                indexed.mode == "context_gated" and indexed.entity_id not in auth_set
            )
            excl_intervals = (
                _shadow_exclude_intervals(
                    jp_text, shadow_text, shadow_to_raw, indexed.jp_exclude, work
                )
                if indexed.jp_exclude
                else []
            )
            for surface in present_surfaces:
                boundary = _effective_boundary(indexed.entry, surface)
                for start, end in _find_all_intervals(jp_text, surface, work):
                    if _overlaps_any(start, end, protected):
                        continue
                    if excl_intervals and _overlaps_any(start, end, excl_intervals):
                        continue
                    elong: str | None = None
                    if boundary == "katakana_word":
                        ok, elong = _check_katakana_boundary(jp_text, start, end)
                        if not ok:
                            continue
                    total_candidates += 1
                    if total_candidates > MAX_OCCURRENCE_CANDIDATES:
                        raise GlossaryV3Error(
                            "limit",
                            "matcher",
                            f"occurrence candidates exceeded {MAX_OCCURRENCE_CANDIDATES}",
                        )
                    cand = _TierACandidate(
                        start=start,
                        end=end,
                        surface=surface,
                        indexed=indexed,
                        elongation=elong,
                    )
                    if is_unauthorized_gated:
                        gated_abstain_candidates.append(cand)
                    else:
                        active_candidates.append(cand)

        # Step B: Order-independent overlap ranking & safe runtime conflict withholding.
        buckets: dict[tuple[int, int, int], list[_TierACandidate]] = {}
        for cand in active_candidates:
            key = (cand.start, cand.end, cand.indexed.is_nick_rank)
            buckets.setdefault(key, []).append(cand)

        sorted_bucket_keys = sorted(
            buckets.keys(),
            key=lambda b: (-(b[1] - b[0]), b[2], b[0]),
        )

        winning: list[_TierACandidate] = []
        conflicts: list[ConflictRecord] = []
        occupied: list[tuple[int, int, int, int]] = []  # (start, end, length, is_nick_rank)
        occupied_spans: list[tuple[int, int]] = []

        for bkey in sorted_bucket_keys:
            b_start, b_end, b_nick_rank = bkey
            if _overlaps_any(b_start, b_end, occupied_spans):
                continue
            bucket = buckets[bkey]
            distinct_ids = tuple(sorted({c.indexed.entry_id for c in bucket}))
            if len(distinct_ids) > 1:
                conflicts.append(
                    ConflictRecord(
                        start=b_start,
                        end=b_end,
                        surface_jp=jp_text[b_start:b_end],
                        source_entry_ids=distinct_ids,
                    )
                )
            else:
                winning.append(bucket[0])
            occupied.append((b_start, b_end, b_end - b_start, b_nick_rank))
            occupied_spans.append((b_start, b_end))

        winning.sort(key=lambda c: c.start)
        conflicts.sort(key=lambda c: (c.start, c.end))

        # Step C: Filter unauthorized context_gated abstentions using exact Step B priority tie-break.
        abstention_keys: set[tuple[int, int, int]] = set()
        abstentions: list[AbstentionRecord] = []
        for cand in gated_abstain_candidates:
            g_priority = (cand.end - cand.start, -cand.indexed.is_nick_rank, -cand.start)
            shadowed = False
            for occ_start, occ_end, occ_len, occ_nick_rank in occupied:
                if cand.start < occ_end and occ_start < cand.end:
                    if (occ_len, -occ_nick_rank, -occ_start) >= g_priority:
                        shadowed = True
                        break
            if shadowed:
                continue
            akey = (cand.start, cand.end, cand.indexed.entry_id)
            if akey in abstention_keys:
                continue
            abstention_keys.add(akey)
            abstentions.append(
                AbstentionRecord(
                    source_entry_id=cand.indexed.entry_id,
                    entity_id=cand.indexed.entity_id,
                    category=cand.indexed.category,
                    surface_jp=cand.surface,
                    start=cand.start,
                    end=cand.end,
                )
            )
        abstentions.sort(key=lambda a: (a.start, a.end, a.source_entry_id))

        # Step D: Winner-only stutter guard & honorific-slot observation (with conflict-span guard).
        conflict_spans: list[tuple[int, int]] = [(c.start, c.end) for c in conflicts]
        acc_map: dict[int, _TermAccumulator] = {}
        stutter_skips: list[StutterSkip] = []
        accepted: list[_TierACandidate] = []

        for cand in winning:
            if _is_stuttered(jp_text, cand.start, cand.surface):
                snippet = jp_text[max(0, cand.start - 6) : min(len(jp_text), cand.end + 4)]
                stutter_skips.append(
                    StutterSkip(
                        snippet=snippet,
                        surface_jp=cand.surface,
                        source_entry_id=cand.indexed.entry_id,
                        resolved_term_id=cand.indexed.resolved_term_id,
                        entity_id=cand.indexed.entity_id,
                        start=cand.start,
                        end=cand.end,
                    )
                )
                self._accumulate(
                    acc_map,
                    cand.indexed,
                    surface=cand.surface,
                    stuttered=True,
                )
            else:
                accepted.append(cand)

        span_matches: list[OccurrenceSpanMatch] = []
        text_len = len(jp_text)
        for idx, cand in enumerate(accepted):
            next_start = accepted[idx + 1].start if idx + 1 < len(accepted) else text_len
            slot: str | None = None
            slot_en: str | None = None
            consume_end = cand.end

            if cand.indexed.allow_honorific_slot and cand.elongation is None and cand.end < next_start:
                tail = jp_text[cand.end : next_start]
                if not ELONGATED_HONORIFIC_RE.match(tail):
                    blocked = any(tail.startswith(lex) for lex in self._suffix_lexeme_excludes)
                    if not blocked:
                        for suf_jp, suf_slot, suf_en in self._suffixes:
                            suf_end = cand.end + len(suf_jp)
                            if (
                                tail.startswith(suf_jp)
                                and not _overlaps_any(cand.end, suf_end, protected)
                                and not _overlaps_any(cand.end, suf_end, conflict_spans)
                            ):
                                slot = suf_slot
                                slot_en = suf_en
                                consume_end = suf_end
                                break

            en_val = str(self.snapshot.entries_by_id[cand.indexed.resolved_term_id]["en"])
            matched_jp = jp_text[cand.start : consume_end]
            observed = (
                ObservedHonorificForm(
                    matched_jp=matched_jp,
                    rendered_en=f"{en_val}{slot_en}",
                    slot=slot,
                    slot_en=slot_en,
                )
                if slot is not None and slot_en is not None
                else None
            )
            span_matches.append(
                OccurrenceSpanMatch(
                    start=cand.start,
                    end=cand.end,
                    consume_end=consume_end,
                    surface_jp=cand.surface,
                    matched_jp=matched_jp,
                    resolved_term_id=cand.indexed.resolved_term_id,
                    source_entry_id=cand.indexed.entry_id,
                    entity_id=cand.indexed.entity_id,
                    category=cand.indexed.category,
                    mode=cand.indexed.mode,  # type: ignore[arg-type]
                    en=en_val,
                    slot=slot,
                    slot_en=slot_en,
                    trailing_elongation=cand.elongation,
                )
            )
            self._accumulate(
                acc_map,
                cand.indexed,
                surface=cand.surface,
                observed_form=observed,
            )

        # Step E: Tier B (prompt_only) unmasked guidance matching.
        for indexed in self._prompt_only_entries:
            work.charge()
            if not _context_allows(indexed.contexts, context):
                continue
            present_surfaces = [s for s in indexed.surfaces if s in jp_text]
            if not present_surfaces:
                continue
            excl_intervals = (
                _shadow_exclude_intervals(
                    jp_text, shadow_text, shadow_to_raw, indexed.jp_exclude, work
                )
                if indexed.jp_exclude
                else []
            )
            for surface in present_surfaces:
                boundary = _effective_boundary(indexed.entry, surface)
                matched = False
                for start, end in _find_all_intervals(jp_text, surface, work):
                    if _overlaps_any(start, end, protected):
                        continue
                    if excl_intervals and _overlaps_any(start, end, excl_intervals):
                        continue
                    if boundary == "katakana_word":
                        ok, _ = _check_katakana_boundary(jp_text, start, end)
                        if not ok:
                            continue
                    matched = True
                    break
                if matched:
                    self._accumulate(acc_map, indexed, surface=surface)

        # Step F: Deterministic MatchedTerm finalization with per-entry AvoidRule isolation.
        matched_terms = self._build_matched_terms(acc_map)
        return OccurrenceMatchResult(
            context=context,
            is_regex_line=is_regex_line,
            matched_terms=matched_terms,
            span_matches=tuple(span_matches),
            stutter_skips=tuple(stutter_skips),
            abstentions=tuple(abstentions),
            conflicts=tuple(conflicts),
        )


def match_glossary_v3_occurrence(
    snapshot: GlossarySnapshot,
    jp_text: str,
    *,
    context: GlossaryContext = "dialogue",
    authorized_entity_ids: Collection[int] | None = None,
    is_regex_line: bool = False,
) -> OccurrenceMatchResult:
    """Convenience wrapper executing :class:`GlossaryV3Matcher` for a single occurrence."""
    return GlossaryV3Matcher(snapshot).match_occurrence(
        jp_text,
        context=context,
        authorized_entity_ids=authorized_entity_ids,
        is_regex_line=is_regex_line,
    )
