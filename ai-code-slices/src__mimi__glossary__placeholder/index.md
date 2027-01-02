# `src/mimi/glossary/placeholder.py` — 777L | 29.9 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:8b62d64951e8
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `GlossaryPlaceholderEngine` [1-2]

## Context
- **Imports:** `__future__`, `re`, `collections`, `dataclasses`, `pathlib`, `typing`, `.catalog`, `.contexts`
- **Classes (4):**
  - `LedgerItem` L68-105 [1]
  - `SubstituteOutput` L108-114 [1]
  - `IntegrityReport` L117-123 [1]
  - `GlossaryPlaceholderEngine` L205-777 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-327.py.txt`](01_L1-327.py.txt) | 1-327 | 12.0 | module: `to_dict`..`_check_katakana_boundary` (18) |
| 2 | [`02_L328-777.py.txt`](02_L328-777.py.txt) | 328-777 | 17.9 | GlossaryPlaceholderEngine: `substitute`..`audit_unmasked_avoid` (3) |

## Symbols

### `module`
- `_find_all_intervals` 126-137 [1]
- `_overlaps_any` 140-144 [1]
- `_build_shadow_view` 147-165 [1]
- `_shadow_exclude_intervals` 168-185 [1]
- `compile_avoid_re` 188-193 [1]
- `avoid_pattern_for_entry` 196-202 [1]

### `class LedgerItem` (68-105) [1]
- `to_dict` 80-91 [1]
- `from_dict` 93-105 [1]

### `class SubstituteOutput` (108-114) [1]

### `class IntegrityReport` (117-123) [1]

### `class GlossaryPlaceholderEngine` (205-777) [1-2]
- `__init__` 208-256 [1]
- `from_dir` 258-260 [1]
- `resolve_canonical` 262-265 [1]
- `derive_tag` 267-278 [1]
- `token_id_for` 280-285 [1]
- `_effective_boundary` 287-292 [1]
- `_allow_honorific_slot` 294-297 [1]
- `_context_allows` 299-301 [1]
- `_is_stuttered` 303-314 [1]
- `_check_katakana_boundary` 316-326 [1]
- `substitute` 328-522 [2]
- `verify_and_restore` 524-724 [2]
  - `_replace` 627-633 [2]
  - `_add_audit_id` 665-668 [2]
- `audit_unmasked_avoid` 726-777 [2]
