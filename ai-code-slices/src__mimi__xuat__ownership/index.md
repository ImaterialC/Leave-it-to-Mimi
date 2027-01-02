# `src/mimi/xuat/ownership.py` — 1489L | 57.2 KB | `python_ast` (valid) | Base: `8fa0537` | sha256-lf:c4423041ebb1
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `collections`, `dataclasses`, `typing`, `mimi`, `.boss_desc`, `.lookup_forms`, `.patterns`; 1 deferred
- **Classes (5):**
  - `DriftedEntry` L516-522 [2]
  - `ExportConflict` L525-544 [2]
  - `ExportConflictError(RuntimeError)` L547-563 [2]
  - `RoutedItem` L566-586 [2]
  - `OwnershipPlan` L589-601 [2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-431.py.txt`](01_L1-431.py.txt) | 1-431 | 13.6 | module |
| 2 | [`02_L432-848.py.txt`](02_L432-848.py.txt) | 432-848 | 16.1 | module: `is_field_sectioned_path`..`_determine_key_destination` (16) |
| 3 | [`03_L849-1489.py.txt`](03_L849-1489.py.txt) | 849-1489 | 27.5 | module: `resolve_corpus_ownership` |

## Symbols

### `module`
- `is_field_sectioned_path` 511-513 [2]
- `_group_sort_key` 604-612 [2]
- `_is_standard_roster_unit` 615-617 [2]
- `_is_secondary_ref_row` 620-622 [2]
- `_row_authority_rank` 625-630 [2]
- `_row_playable_owners` 633-643 [2]
- `_collect_owners` 646-659 [2]
- `_resolve_canonical_owner` 662-670 [2]
- `_is_enemy_only_skill_row` 673-676 [2]
- `_collect_enemy_skill_slots` 679-692 [2]
- `_row_matches_destination` 695-713 [2]
- `_select_authoritative_rep` 716-741 [2]
  - `_sort_key` 725-739 [2]
- `_unit_dest` 744-745 [2]
- `_determine_key_destination` 748-846 [2]
- `resolve_corpus_ownership` 849-1489 [3]
  - `_is_drifted` 920-921 [3]
  - `omit` 938-942 [3]
  - `partition` 944-971 [3]
    - `normalized` 961-963 [3]
  - `_is_protected_human` 1056-1070 [3]

### `class DriftedEntry` (516-522) [2]

### `class ExportConflict` (525-544) [2]
- `to_dict` 534-544 [2]

### `class ExportConflictError` (547-563) [2]
- `__init__` 550-563 [2]

### `class RoutedItem` (566-586) [2]

### `class OwnershipPlan` (589-601) [2]

## Warnings
- Part 3 keeps a complete structural span at 641 lines (41 above the 600-line target; within the 10% semantic allowance). Byte and token limits remain enforced.
