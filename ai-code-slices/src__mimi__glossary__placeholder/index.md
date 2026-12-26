# `src/mimi/glossary/placeholder.py` — 778L | 29.9 KB | `python_ast` (valid) | Base: `6e6a354` | sha256-lf:18204f91b0de
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `GlossaryPlaceholderEngine` [1-2]

## Context
- **Imports:** `__future__`, `re`, `collections`, `dataclasses`, `pathlib`, `typing`, `.catalog`, `.contexts`
- **Classes (4):**
  - `LedgerItem` L69-106 [1]
  - `SubstituteOutput` L109-115 [1]
  - `IntegrityReport` L118-124 [1]
  - `GlossaryPlaceholderEngine` L206-778 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-328.py.txt`](01_L1-328.py.txt) | 1-328 | 12.0 | module: `to_dict`..`_check_katakana_boundary` (18) |
| 2 | [`02_L329-778.py.txt`](02_L329-778.py.txt) | 329-778 | 17.9 | GlossaryPlaceholderEngine: `substitute`..`audit_unmasked_avoid` (3) |

## Symbols

### `module`
- `_find_all_intervals` 127-138 [1]
- `_overlaps_any` 141-145 [1]
- `_build_shadow_view` 148-166 [1]
- `_shadow_exclude_intervals` 169-186 [1]
- `compile_avoid_re` 189-194 [1]
- `avoid_pattern_for_entry` 197-203 [1]

### `class LedgerItem` (69-106) [1]
- `to_dict` 81-92 [1]
- `from_dict` 94-106 [1]

### `class SubstituteOutput` (109-115) [1]

### `class IntegrityReport` (118-124) [1]

### `class GlossaryPlaceholderEngine` (206-778) [1-2]
- `__init__` 209-257 [1]
- `from_dir` 259-261 [1]
- `resolve_canonical` 263-266 [1]
- `derive_tag` 268-279 [1]
- `token_id_for` 281-286 [1]
- `_effective_boundary` 288-293 [1]
- `_allow_honorific_slot` 295-298 [1]
- `_context_allows` 300-302 [1]
- `_is_stuttered` 304-315 [1]
- `_check_katakana_boundary` 317-327 [1]
- `substitute` 329-523 [2]
- `verify_and_restore` 525-725 [2]
  - `_replace` 628-634 [2]
  - `_add_audit_id` 666-669 [2]
- `audit_unmasked_avoid` 727-778 [2]
