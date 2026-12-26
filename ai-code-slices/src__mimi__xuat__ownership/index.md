# `src/mimi/xuat/ownership.py` — 1425L | 54.3 KB | `python_ast` (valid) | Base: `08a8cd9` | sha256-lf:a86093aff02c
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `collections`, `dataclasses`, `typing`, `mimi`, `.boss_desc`, `.lookup_forms`, `.patterns`
- **Classes (5):**
  - `DriftedEntry` L516-522 [2]
  - `ExportConflict` L525-544 [2]
  - `ExportConflictError(RuntimeError)` L547-563 [2]
  - `RoutedItem` L566-585 [2]
  - `OwnershipPlan` L588-595 [2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-431.py.txt`](01_L1-431.py.txt) | 1-431 | 13.5 | module |
| 2 | [`02_L432-846.py.txt`](02_L432-846.py.txt) | 432-846 | 15.7 | module: `is_field_sectioned_path`..`_determine_key_destination` (17) |
| 3 | [`03_L847-1425.py.txt`](03_L847-1425.py.txt) | 847-1425 | 25.1 | module: `resolve_corpus_ownership` |

## Symbols

### `module`
- `is_field_sectioned_path` 511-513 [2]
- `_group_sort_key` 598-606 [2]
- `_is_standard_roster_unit` 609-611 [2]
- `_is_secondary_ref_row` 614-616 [2]
- `_row_authority_rank` 619-624 [2]
- `_row_playable_owners` 627-637 [2]
- `_collect_owners` 640-653 [2]
- `_resolve_canonical_owner` 656-664 [2]
- `_parse_entry_context` 667-675 [2]
- `_is_enemy_only_skill_row` 678-681 [2]
- `_collect_enemy_skill_slots` 684-694 [2]
- `_row_matches_destination` 697-715 [2]
- `_select_authoritative_rep` 718-743 [2]
  - `_sort_key` 727-741 [2]
- `_unit_dest` 746-747 [2]
- `_determine_key_destination` 750-844 [2]
- `resolve_corpus_ownership` 847-1425 [3]
  - `_is_drifted` 914-915 [3]
  - `_effective_lhs_jp` 917-921 [3]
  - `_effective_ksha` 923-929 [3]
  - `_is_protected_human` 1008-1020 [3]

### `class DriftedEntry` (516-522) [2]

### `class ExportConflict` (525-544) [2]
- `to_dict` 534-544 [2]

### `class ExportConflictError` (547-563) [2]
- `__init__` 550-563 [2]

### `class RoutedItem` (566-585) [2]

### `class OwnershipPlan` (588-595) [2]
