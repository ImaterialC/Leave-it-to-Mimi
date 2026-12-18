"""Isolated deterministic display composer and routing-stem helpers for Glossary v3.

Operates purely over a validated immutable :class:`~mimi.extract.glossary_v3.GlossarySnapshot`
for the approved ``v3-safe-external-1`` (contract revision 1) subset.

Key invariants:
- Authoritative unit precedence: ``unit_overrides`` > ``non_playable_units`` >
  normalized active character/alias (+ optional variant) > unresolved.
- Lexical-only lookup (``resolve_lexical_display`` / ``GlossaryV3DisplayComposer.resolve_lexical``)
  never consults ``unit_overrides`` or ``non_playable_units`` so profile/background text
  cannot inherit a ``unit_data`` display merely from unit ownership.
- Unknown base or variant stays explicitly unresolved (``display_en=None``);
  ``Unit_<id>`` is a routing stem only and never an English translation.
- Equal-EN multi-ID display keys yield the agreed spelling while preserving all
  matching active IDs without selecting a canonical identity by ordering.
- Display references (``entry_id`` / ``variant_entry_id``) never establish speaker,
  voice, or dialogue identity.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .glossary_v3 import GlossarySnapshot, GlossaryV3Error
from .text_utils import ascii_fold, sanitize_filename

ResolutionSource = Literal[
    "unit_override",
    "non_playable_unit",
    "character",
    "character_variant",
    "unresolved",
]
UnresolvedReason = Literal[
    "empty_input",
    "unknown_base",
    "unknown_variant",
    "unknown_base_and_variant",
]
StemStrategy = Literal["components", "display_compact", "unit_id_fallback"]

# Matches "Base(Variant)" or fullwidth "Base（Variant）", including empty parens
# so malformed/blank parenthetical tags stay unresolved instead of silently
# falling back to base-only display.
_DISPLAY_VARIANT_RE = re.compile(r"^(?P<base>.+?)[(\uff08](?P<variant>[^)\uff09]*)[)\uff09]\s*$")
# Matches the same Windows-invalid filename characters that sanitize_filename replaces with '_'.
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Matches innermost ASCII parenthetical groups after ascii_fold.
_PAREN_GROUP_RE = re.compile(r"\(([^()]*)\)")


@dataclass(frozen=True, slots=True)
class DisplayResolution:
    """Immutable deterministic display and routing-stem resolution result."""

    display_en: str | None
    file_stem: str | None
    source: ResolutionSource
    unresolved_reason: UnresolvedReason | None = None
    base_en: str | None = None
    variant_en: str | None = None
    matched_base_entry_ids: tuple[int, ...] = ()
    matched_variant_entry_ids: tuple[int, ...] = ()
    display_ref_entry_id: int | None = None
    display_ref_variant_entry_id: int | None = None
    stem_strategy: StemStrategy | None = None

    @property
    def resolved(self) -> bool:
        """Return True iff an English display spelling resolved."""
        return self.display_en is not None

    @property
    def has_multi_id_base(self) -> bool:
        """Return True when multiple active character entries share the normalized base key."""
        return len(self.matched_base_entry_ids) > 1

    @property
    def has_multi_id_variant(self) -> bool:
        """Return True when multiple active variant entries share the normalized variant key."""
        return len(self.matched_variant_entry_ids) > 1


def normalize_display_key(value: str) -> str:
    """Normalize fullwidth ampersands and whitespace identically to the v3 loader."""
    return re.sub(r"\s*&\s*", "&", " ".join(value.replace("\uff06", "&").split()))


def split_display_name_jp(unit_name_jp: str) -> tuple[str, str, bool]:
    """Split ``Base（Variant）`` or ``Base(Variant)`` into ``(base, variant, has_parens)``."""
    stripped = unit_name_jp.strip()
    if not stripped:
        return "", "", False
    match = _DISPLAY_VARIANT_RE.match(stripped)
    if match is None:
        return stripped, "", False
    return match.group("base").strip(), match.group("variant").strip(), True


def _validate_snapshot(snapshot: GlossarySnapshot) -> None:
    if not isinstance(snapshot, GlossarySnapshot):
        raise TypeError(f"snapshot must be a GlossarySnapshot, got {type(snapshot).__name__}")


def _validate_unit_id(unit_id: int) -> int:
    if type(unit_id) is not int:
        raise TypeError(f"unit_id must be an int, got {type(unit_id).__name__}")
    if unit_id <= 0:
        raise ValueError(f"unit_id must be positive, got {unit_id}")
    return unit_id


def _validate_text(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a str, got {type(value).__name__}")
    return value


def _has_usable_filename_content(folded: str) -> bool:
    """Return True iff folded ASCII text has valid filename content beyond replacement chars."""
    remaining = _INVALID_FILENAME_CHARS_RE.sub("", folded)
    return bool(remaining.strip().rstrip(". "))


def _strip_unusable_parentheticals(folded: str) -> str:
    """Drop parenthetical groups whose folded inner text has no usable filename content."""
    current = folded
    while True:
        updated, count = _PAREN_GROUP_RE.subn(
            lambda m: m.group(0) if _has_usable_filename_content(m.group(1)) else " ",
            current,
        )
        if count == 0 or updated == current:
            return current
        current = updated


def _ascii_component_for_stem(value: str) -> str:
    # Remove hashes after folding so fullwidth hashes are excluded as well.
    folded = _strip_unusable_parentheticals(ascii_fold(value).replace("#", ""))
    folded = re.sub(r"\s+", " ", folded).strip().rstrip(". ")
    if not folded or not _has_usable_filename_content(folded):
        return ""
    if not sanitize_filename(folded, fallback=""):
        return ""
    return folded


def _compact_display_for_stem(display_en: str) -> str:
    folded = _strip_unusable_parentheticals(ascii_fold(display_en).replace("#", ""))
    folded = re.sub(r"\s+", " ", folded).strip()
    folded = re.sub(r"\s*\(\s*", "(", folded)
    folded = re.sub(r"\s*\)", ")", folded)
    folded = re.sub(r"\s+", " ", folded).strip().rstrip(". ")
    if not folded or not _has_usable_filename_content(folded):
        return ""
    if not sanitize_filename(folded, fallback=""):
        return ""
    return folded


def build_unit_file_stem(
    unit_id: int,
    *,
    display_en: str | None = None,
    base_en: str | None = None,
    variant_en: str | None = None,
) -> tuple[str, StemStrategy]:
    """Build a deterministic ASCII-folded, ``#``-free Windows-safe routing stem.

    Routing rules:
    1. Complete components (``base_en`` + ``variant_en``): ``Name(Variant)_<id>``
       (``stem_strategy="components"``); when the folded variant has no usable
       filename content while the base does, falls back to ``Name_<id>`` without
       artificial parentheses or replacement characters.
    2. Base-only component (``base_en`` without ``variant_en``, matching ``display_en``
       when provided): ``Name_<id>`` (``stem_strategy="components"``).
    3. Incomplete custom override components or exact NPC label (``display_en`` only,
       or custom ``display_en`` differing from ``base_en``): ASCII-fold ``display_en``,
       remove hashes, strip empty/unusable folded parenthetical groups, compact parenthetical
       spacing (``Name (Variant)`` -> ``Name(Variant)``), sanitize filename
       characters, and append ``_<id>`` (``stem_strategy="display_compact"``).
    4. Unresolved display or labels with no usable ASCII-foldable filename characters:
       ``Unit_<id>`` (``stem_strategy="unit_id_fallback"``).
    """
    uid = _validate_unit_id(unit_id)
    fallback = f"Unit_{uid}"

    if base_en and variant_en:
        stem_base = _ascii_component_for_stem(base_en)
        stem_var = _ascii_component_for_stem(variant_en)
        if stem_base and stem_var:
            return sanitize_filename(f"{stem_base}({stem_var})_{uid}", fallback=fallback), "components"
        if (
            stem_base
            and not stem_var
            and (display_en is None or display_en == f"{base_en} ({variant_en})")
        ):
            return sanitize_filename(f"{stem_base}_{uid}", fallback=fallback), "components"

    if base_en and not variant_en and (display_en is None or display_en == base_en):
        stem_base = _ascii_component_for_stem(base_en)
        if stem_base:
            return sanitize_filename(f"{stem_base}_{uid}", fallback=fallback), "components"

    if display_en:
        compact = _compact_display_for_stem(display_en)
        if compact:
            return sanitize_filename(f"{compact}_{uid}", fallback=fallback), "display_compact"

    return fallback, "unit_id_fallback"


def _lookup_display_index(
    snapshot: GlossarySnapshot,
    index: Mapping[str, tuple[int, ...]],
    normalized_key: str,
) -> tuple[str | None, tuple[int, ...]]:
    if not normalized_key:
        return None, ()
    raw_ids = index.get(normalized_key, ())
    if not raw_ids:
        return None, ()
    active_ids = tuple(
        sorted(
            entry_id
            for entry_id in raw_ids
            if (entry := snapshot.entries_by_id.get(entry_id)) is not None
            and entry.get("status", "active") == "active"
        )
    )
    if not active_ids:
        return None, ()
    spellings = {snapshot.entries_by_id[entry_id]["en"] for entry_id in active_ids}
    if len(spellings) != 1:
        raise GlossaryV3Error(
            "display_conflict",
            f"display[{normalized_key!r}]",
            "conflicting English spellings for normalized display key",
        )
    return next(iter(spellings)), active_ids


def _resolve_lexical_parts(
    snapshot: GlossarySnapshot,
    base_jp: str,
    variant_jp: str,
    *,
    has_variant: bool,
) -> DisplayResolution:
    norm_base = normalize_display_key(base_jp)
    norm_variant = normalize_display_key(variant_jp) if has_variant else ""

    if not norm_base and not has_variant:
        return DisplayResolution(
            display_en=None,
            file_stem=None,
            source="unresolved",
            unresolved_reason="empty_input",
        )

    base_en, base_ids = _lookup_display_index(snapshot, snapshot.characters_by_jp, norm_base)

    if not has_variant:
        if base_en is None:
            return DisplayResolution(
                display_en=None,
                file_stem=None,
                source="unresolved",
                unresolved_reason="unknown_base",
            )
        return DisplayResolution(
            display_en=base_en,
            file_stem=None,
            source="character",
            base_en=base_en,
            matched_base_entry_ids=base_ids,
        )

    variant_en, variant_ids = _lookup_display_index(snapshot, snapshot.variants_by_jp, norm_variant)

    if base_en is None and variant_en is None:
        return DisplayResolution(
            display_en=None,
            file_stem=None,
            source="unresolved",
            unresolved_reason="unknown_base_and_variant",
        )
    if base_en is None:
        return DisplayResolution(
            display_en=None,
            file_stem=None,
            source="unresolved",
            unresolved_reason="unknown_base",
            variant_en=variant_en,
            matched_variant_entry_ids=variant_ids,
        )
    if variant_en is None:
        return DisplayResolution(
            display_en=None,
            file_stem=None,
            source="unresolved",
            unresolved_reason="unknown_variant",
            base_en=base_en,
            matched_base_entry_ids=base_ids,
        )
    return DisplayResolution(
        display_en=f"{base_en} ({variant_en})",
        file_stem=None,
        source="character_variant",
        base_en=base_en,
        variant_en=variant_en,
        matched_base_entry_ids=base_ids,
        matched_variant_entry_ids=variant_ids,
    )


def resolve_lexical_display(snapshot: GlossarySnapshot, name_jp: str) -> DisplayResolution:
    """Resolve JP display text purely from active character/alias and variant entries.

    Never inspects ``unit_overrides`` or ``non_playable_units`` and never assigns a
    unit routing stem. Suitable for lexical display checks (e.g. profile/background text)
    that must remain independent of ``unit_data`` ID overrides.
    """
    _validate_snapshot(snapshot)
    _validate_text(name_jp, "name_jp")
    base_jp, variant_jp, has_variant = split_display_name_jp(name_jp)
    return _resolve_lexical_parts(snapshot, base_jp, variant_jp, has_variant=has_variant)


def _resolve_id_override_or_npc(
    snapshot: GlossarySnapshot,
    unit_id: int,
) -> DisplayResolution | None:
    uid_key = str(unit_id)

    overrides = snapshot.data.get("unit_overrides", {})
    override = overrides.get(uid_key)
    if override is not None:
        display_en = str(override["display_en"])
        base_en = str(override["base_en"]) if "base_en" in override else None
        variant_en = str(override["variant_en"]) if "variant_en" in override else None
        ref_entry_id = int(override["entry_id"])
        ref_variant_id = int(override["variant_entry_id"]) if "variant_entry_id" in override else None
        file_stem, stem_strategy = build_unit_file_stem(
            unit_id,
            display_en=display_en,
            base_en=base_en,
            variant_en=variant_en,
        )
        return DisplayResolution(
            display_en=display_en,
            file_stem=file_stem,
            source="unit_override",
            base_en=base_en,
            variant_en=variant_en,
            display_ref_entry_id=ref_entry_id,
            display_ref_variant_entry_id=ref_variant_id,
            stem_strategy=stem_strategy,
        )

    non_playable = snapshot.data.get("non_playable_units", {})
    npc = non_playable.get(uid_key)
    if npc is not None:
        display_en = str(npc["display_en"])
        ref_entry_id = int(npc["entry_id"]) if "entry_id" in npc else None
        file_stem, stem_strategy = build_unit_file_stem(unit_id, display_en=display_en)
        return DisplayResolution(
            display_en=display_en,
            file_stem=file_stem,
            source="non_playable_unit",
            display_ref_entry_id=ref_entry_id,
            stem_strategy=stem_strategy,
        )

    return None


def _attach_unit_stem(resolution: DisplayResolution, unit_id: int | None) -> DisplayResolution:
    if unit_id is None:
        return resolution
    if not resolution.resolved:
        return DisplayResolution(
            display_en=None,
            file_stem=f"Unit_{unit_id}",
            source=resolution.source,
            unresolved_reason=resolution.unresolved_reason,
            base_en=resolution.base_en,
            variant_en=resolution.variant_en,
            matched_base_entry_ids=resolution.matched_base_entry_ids,
            matched_variant_entry_ids=resolution.matched_variant_entry_ids,
            display_ref_entry_id=resolution.display_ref_entry_id,
            display_ref_variant_entry_id=resolution.display_ref_variant_entry_id,
            stem_strategy="unit_id_fallback",
        )
    file_stem, stem_strategy = build_unit_file_stem(
        unit_id,
        display_en=resolution.display_en,
        base_en=resolution.base_en,
        variant_en=resolution.variant_en,
    )
    return DisplayResolution(
        display_en=resolution.display_en,
        file_stem=file_stem,
        source=resolution.source,
        unresolved_reason=None,
        base_en=resolution.base_en,
        variant_en=resolution.variant_en,
        matched_base_entry_ids=resolution.matched_base_entry_ids,
        matched_variant_entry_ids=resolution.matched_variant_entry_ids,
        display_ref_entry_id=resolution.display_ref_entry_id,
        display_ref_variant_entry_id=resolution.display_ref_variant_entry_id,
        stem_strategy=stem_strategy,
    )


def resolve_unit_display(
    snapshot: GlossarySnapshot,
    unit_name_jp: str,
    *,
    unit_id: int | None = None,
) -> DisplayResolution:
    """Resolve an authoritative unit display name and optional routing stem.

    Precedence when ``unit_id`` is provided:
    1. Exact ``unit_overrides`` record (preserves exact ``display_en`` without inventing
       missing optional component fields).
    2. Exact ``non_playable_units`` record (preserves exact ``display_en`` without
       appending any variant suffix).
    3. Normalized active character/alias and optional variant composition.
    4. Explicitly unresolved (``display_en=None``; ``file_stem=f"Unit_{unit_id}"``).
    """
    _validate_snapshot(snapshot)
    _validate_text(unit_name_jp, "unit_name_jp")
    validated_uid = _validate_unit_id(unit_id) if unit_id is not None else None
    if validated_uid is not None:
        direct = _resolve_id_override_or_npc(snapshot, validated_uid)
        if direct is not None:
            return direct
    lexical = resolve_lexical_display(snapshot, unit_name_jp)
    return _attach_unit_stem(lexical, validated_uid)


def resolve_unit_parts_display(
    snapshot: GlossarySnapshot,
    base_jp: str,
    variant_jp: str = "",
    *,
    unit_id: int | None = None,
) -> DisplayResolution:
    """Resolve an authoritative unit display name from pre-split ``(base_jp, variant_jp)``."""
    _validate_snapshot(snapshot)
    _validate_text(base_jp, "base_jp")
    _validate_text(variant_jp, "variant_jp")
    validated_uid = _validate_unit_id(unit_id) if unit_id is not None else None
    if validated_uid is not None:
        direct = _resolve_id_override_or_npc(snapshot, validated_uid)
        if direct is not None:
            return direct
    lexical = _resolve_lexical_parts(
        snapshot,
        base_jp,
        variant_jp,
        has_variant=bool(variant_jp.strip()),
    )
    return _attach_unit_stem(lexical, validated_uid)


@dataclass(frozen=True, slots=True)
class GlossaryV3DisplayComposer:
    """Immutable facade binding deterministic display operations to a v3 snapshot."""

    snapshot: GlossarySnapshot

    def __post_init__(self) -> None:
        _validate_snapshot(self.snapshot)

    def resolve_unit(self, unit_name_jp: str, *, unit_id: int | None = None) -> DisplayResolution:
        """Resolve an authoritative unit name using ID override/NPC precedence then lexical lookup."""
        return resolve_unit_display(self.snapshot, unit_name_jp, unit_id=unit_id)

    def resolve_unit_parts(
        self,
        base_jp: str,
        variant_jp: str = "",
        *,
        unit_id: int | None = None,
    ) -> DisplayResolution:
        """Resolve an authoritative unit name from pre-split base and variant JP strings."""
        return resolve_unit_parts_display(self.snapshot, base_jp, variant_jp, unit_id=unit_id)

    def resolve_lexical(self, name_jp: str) -> DisplayResolution:
        """Resolve JP display text lexically without consulting unit-ID overrides or NPC labels."""
        return resolve_lexical_display(self.snapshot, name_jp)
