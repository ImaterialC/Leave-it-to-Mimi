# `src/mimi/extract/global_masterdb.py` — 1103L | 44.1 KB | `python_ast` (valid) | Base: `8fa0537` | sha256-lf:b798f2359e9f
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `re`, `sqlite3`, `unicodedata`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.readonly`, `.text_utils`
- **Classes:** `GlobalImportResult` L128-181 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-508.py.txt`](01_L1-508.py.txt) | 1-508 | 19.5 | module: `check_global_quality_exclusion`..`is_global_import_current` (14) |
| 2 | [`02_L509-1103.py.txt`](02_L509-1103.py.txt) | 509-1103 | 24.6 | module: `_write_import_reports`..`import_global_masterdb` (2) |

## Symbols

### `module`
- `check_global_quality_exclusion` 102-125 [1]
- `derive_global_source_tag` 184-200 [1]
- `_norm_cosmetic` 203-206 [1]
- `classify_jp_drift` 209-215 [1]
- `_compile_v3_swap_pattern` 218-224 [1]
- `validate_global_translation` 227-297 [1]
- `_normalize_global_en` 300-314 [1]
- `apply_best_effort_glossary_swap` 317-393 [1]
- `_existing_tables` 396-400 [1]
- `_table_columns` 403-404 [1]
- `_load_source_table_map` 407-446 [1]
- `compute_global_import_fingerprint` 449-487 [1]
- `is_global_import_current` 490-506 [1]
- `_write_import_reports` 509-615 [2]
  - `_append_section` 574-581 [2]
- `import_global_masterdb` 618-1103 [2]
  - `_mark_stale_if_global` 717-722 [2]

### `class GlobalImportResult` (128-181) [1]
- `to_dict` 155-181 [1]
