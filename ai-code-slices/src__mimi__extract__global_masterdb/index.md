# `src/mimi/extract/global_masterdb.py` — 1069L | 42.9 KB | `python_ast` (valid) | Base: `b734a22` | sha256-lf:20cee3f52569
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `re`, `sqlite3`, `unicodedata`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.readonly`, `.text_utils`
- **Classes:** `GlobalImportResult` L127-180 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-498.py.txt`](01_L1-498.py.txt) | 1-498 | 19.1 | module: `check_global_quality_exclusion`..`is_global_import_current` (14) |
| 2 | [`02_L499-1069.py.txt`](02_L499-1069.py.txt) | 499-1069 | 23.8 | module: `_write_import_reports`..`import_global_masterdb` (2) |

## Symbols

### `module`
- `check_global_quality_exclusion` 101-124 [1]
- `derive_global_source_tag` 183-199 [1]
- `_norm_cosmetic` 202-205 [1]
- `classify_jp_drift` 208-214 [1]
- `_compile_v3_swap_pattern` 217-223 [1]
- `validate_global_translation` 226-296 [1]
- `_normalize_global_en` 299-313 [1]
- `apply_best_effort_glossary_swap` 316-392 [1]
- `_existing_tables` 395-399 [1]
- `_table_columns` 402-403 [1]
- `_load_source_table_map` 406-445 [1]
- `compute_global_import_fingerprint` 448-477 [1]
- `is_global_import_current` 480-496 [1]
- `_write_import_reports` 499-605 [2]
  - `_append_section` 564-571 [2]
- `import_global_masterdb` 608-1069 [2]
  - `_mark_stale_if_global` 703-708 [2]

### `class GlobalImportResult` (127-180) [1]
- `to_dict` 154-180 [1]
