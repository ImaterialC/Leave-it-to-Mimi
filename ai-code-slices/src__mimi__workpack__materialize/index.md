# `src/mimi/workpack/materialize.py` — 658L | 29.6 KB | `python_ast` (valid) | Base: `0305701` | sha256-lf:dc62d1cef05b
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `logging`, `re`, `collections`, `dataclasses`, `typing`, `mimi`; 2 deferred
- **Classes (5):**
  - `V4NameEntryMeta` L52-58 [1]
  - `V4KeyNameConstraints` L89-93 [1]
  - `MaterializeResult` L120-144 [1]
  - `MaterializationContext` L263-425 [2]
  - `Decision` L428-433 [2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-262.py.txt`](01_L1-262.py.txt) | 1-262 | 10.3 | module: `parse_v4_name_entry_meta`..`_intact` (10) |
| 2 | [`02_L263-658.py.txt`](02_L263-658.py.txt) | 263-658 | 19.3 | module: `__init__`..`materialize_literals` (15) |

## Symbols

### `module`
- `parse_v4_name_entry_meta` 61-86 [1]
- `summarize_v4_key_name_constraints` 96-117 [1]
- `_resolve_preserved_guards` 147-168 [1]
- `_match_shadow_enemy_en` 171-186 [1]
- `_current` 195-196 [1]
- `_accepted` 199-200 [1]
- `literal_error` 209-232 [1]
- `_catalog` 235-247 [1]
- `_intact` 257-260 [1]
- `_check` 436-460 [2]
- `_proofs` 463-490 [2]
- `_apply` 493-561 [2]
- `materialize_v4_unit_names` 564-577 [2]
- `_shadow_candidates` 580-601 [2]
- `materialize_v4_shadow_names` 604-610 [2]
- `_finite_candidates` 613-629 [2]
- `rejected_generated` 632-648 [2]
- `materialize_literals` 651-658 [2]

### `class V4NameEntryMeta` (52-58) [1]

### `class V4KeyNameConstraints` (89-93) [1]

### `class MaterializeResult` (120-144) [1]
- `to_dict` 132-144 [1]

### `class MaterializationContext` (263-425) [2]
- `__init__` 266-363 [2]
- `is_preserved` 365-366 [2]
- `protected` 368-374 [2]
- `siblings` 376-379 [2]
- `trusted` 381-397 [2]
- `base` 399-425 [2]

### `class Decision` (428-433) [2]
