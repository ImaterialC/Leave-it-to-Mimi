"""Pack and assignment budgets for dispatch."""

from dataclasses import dataclass

from mimi.config import SplitConfig


@dataclass(frozen=True, slots=True)
class Capacity:
    split: SplitConfig
    entries: int
    jp_chars: int
    packs: int


PRESETS = {
    "precision": Capacity(SplitConfig(25, 2500, 60), 50, 4500, 4),
    "standard": Capacity(SplitConfig(50, 4500, 60), 100, 9000, 5),
    "bulk-zip": Capacity(SplitConfig(80, 6000, 60), 320, 24000, 12),
}


def required_ceiling(packs):
    if not packs:
        return 0, 0
    return (
        max(len(pack["entry_ids"]) for pack in packs),
        max(pack["jp_chars"] for pack in packs),
    )


def agent_capacity(base, packs, *, entries=None, jp_chars=None, packs_limit=None):
    """Build capacity for agent mode: single job folder unless explicitly split."""
    total_entries = sum(len(pack["entry_ids"]) for pack in packs)
    total_chars = sum(pack["jp_chars"] for pack in packs)
    return Capacity(
        split=base.split,
        entries=entries or max(base.entries, total_entries, 1),
        jp_chars=jp_chars or max(base.jp_chars, total_chars, 1),
        packs=packs_limit or max(base.packs, len(packs), 1),
    )


def assign(packs, capacity):
    groups = []
    current = []
    entries = chars = 0
    for pack in packs:
        n, c = len(pack["entry_ids"]), pack["jp_chars"]
        if n > capacity.entries or c > capacity.jp_chars:
            raise ValueError(
                f"{pack['workpack_id']} requires a ceiling of at least {n} entries "
                f"and {c} JP characters. Increase capacity or prepare a smaller split."
            )
        if current and (
            entries + n > capacity.entries or chars + c > capacity.jp_chars
            or len(current) == capacity.packs
        ):
            groups.append(current)
            current = []
            entries = chars = 0
        current.append(pack)
        entries += n
        chars += c
    if current:
        groups.append(current)
    return groups
