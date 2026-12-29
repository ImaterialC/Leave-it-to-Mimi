"""Host-side conflict-free Glossary v4 auto-swap eligibility classifier.

Computes provably safe ``swap_avoids`` specs for unmasked glossary entries so the
standalone worker protocol can deterministically fix unambiguous proper-noun
misspellings in a single non-cascading pass without touching Glossary v4 schemas,
dialogue voice/kinship terms, or common English words.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .placeholder import avoid_pattern_for_entry

_EXCLUDED_SUBTYPES: frozenset[str] = frozenset({"protagonist_nickname", "kinship"})
_EXCLUDED_CATEGORIES: frozenset[str] = frozenset({"variant"})

# Common English words or short ambiguous tokens that must never be auto-swapped
# even when listed in a glossary entry's avoid list.
_COMMON_ENGLISH_AVOID_BLOCKLIST: frozenset[str] = frozenset(
    {
        "ames",
        "automaton",
        "big bro",
        "big brother",
        "bro",
        "brother",
        "cal",
        "canon",
        "carbuncle",
        "clear",
        "demon clan",
        "elf forest",
        "kuka",
        "lily",
        "lino",
        "lisa",
        "lord knight",
        "luka",
        "mister",
        "my lord",
        "nana",
        "navi",
        "pack",
        "phantom cat",
        "pops",
        "ray",
        "rima",
        "risa",
        "sir",
        "tear",
        "uncle",
        "uni",
        "wurm",
        "yuki",
    }
)

_PLURAL_AVOID_HINTS: frozenset[str] = frozenset({"people", "tornadoes"})


@dataclass(frozen=True, slots=True)
class AutoSwapIndex:
    """Precomputed cross-entry collision index over active Glossary v4 entries."""

    en_owners_by_cf: dict[str, set[int]]
    avoid_targets_by_cf: dict[str, set[str]]

    @classmethod
    def from_entries(cls, entries: Sequence[Mapping[str, Any]]) -> AutoSwapIndex:
        en_owners: dict[str, set[int]] = {}
        avoid_targets: dict[str, set[str]] = {}
        for item in entries:
            if item.get("status", "active") != "active":
                continue
            eid = int(item.get("id", -1))
            en_val = str(item.get("en") or "").strip()
            if en_val:
                en_owners.setdefault(en_val.casefold(), set()).add(eid)
            plural_val = str(item.get("plural_en") or "").strip()
            if plural_val:
                en_owners.setdefault(plural_val.casefold(), set()).add(eid)
            for bad in item.get("avoid") or ():
                bad_s = str(bad).strip()
                if bad_s and en_val:
                    avoid_targets.setdefault(bad_s.casefold(), set()).add(en_val)
        return cls(en_owners_by_cf=en_owners, avoid_targets_by_cf=avoid_targets)


def compute_safe_swap_avoids(
    entry: Mapping[str, Any],
    index_or_entries: AutoSwapIndex | Sequence[Mapping[str, Any]],
    *,
    include_warning_proper_nouns: bool = True,
) -> list[dict[str, Any]]:
    """Return conflict-free auto-swap specs ``[{"bad": ..., "case_sensitive": bool}, ...]``.

    Guarantees:
    - Never swaps ``protagonist_nickname``, ``kinship``, or ``variant`` entries.
    - Never swaps entries with ``plural_en`` or plural-to-singular mismatches.
    - Never swaps short (< 4 chars), common English words, canonical EN collisions
      with another active entry, or avoids shared across distinct EN targets.
    - Preserves Glossary v4 case-sensitivity when an avoid differs from ``en`` only by case.
    """
    enforce = entry.get("enforce", "advisory")
    allowed_enforce = enforce in (True, "error") or (
        include_warning_proper_nouns and enforce == "warning"
    )
    if not allowed_enforce:
        return []
    if str(entry.get("category") or "") in _EXCLUDED_CATEGORIES:
        return []
    if str(entry.get("subtype") or "") in _EXCLUDED_SUBTYPES:
        return []
    if entry.get("plural_en"):
        return []

    en_val = str(entry.get("en") or "").strip()
    if not en_val:
        return []

    idx = (
        index_or_entries
        if isinstance(index_or_entries, AutoSwapIndex)
        else AutoSwapIndex.from_entries(index_or_entries)
    )
    eid = int(entry.get("id", -1))
    en_cf = en_val.casefold()
    en_looks_plural = en_cf.endswith("s") and not en_cf.endswith("'s")

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, bool]] = set()
    for raw_bad in entry.get("avoid") or ():
        bad = str(raw_bad).strip()
        if len(bad) < 4:
            continue
        bad_cf = bad.casefold()
        if bad_cf in _COMMON_ENGLISH_AVOID_BLOCKLIST:
            continue
        if not en_looks_plural and any(tok in _PLURAL_AVOID_HINTS for tok in bad_cf.split()):
            continue

        # Block if another active glossary entry owns bad_cf as its canonical EN or plural EN.
        owners = idx.en_owners_by_cf.get(bad_cf, set())
        if owners and (bad_cf != en_cf or any(owner_id != eid for owner_id in owners)):
            continue
        if bad == en_val:
            continue

        # Block if bad_cf maps to multiple distinct canonical EN strings across the glossary.
        targets = idx.avoid_targets_by_cf.get(bad_cf, set())
        if len(targets) > 1:
            continue

        pat = avoid_pattern_for_entry(bad, dict(entry))
        case_sensitive = not bool(pat.flags & re.IGNORECASE)
        key = (bad if case_sensitive else bad_cf, case_sensitive)
        if key in seen:
            continue
        seen.add(key)
        out.append({"bad": bad, "case_sensitive": case_sensitive})
    return out
