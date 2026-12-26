# `src/mimi/extract/global_masterdb.py` — 1089L | 43.4 KB | `python_ast` (valid) | Base: `9819c5d` | sha256-lf:b54213f0f4aa
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `re`, `sqlite3`, `unicodedata`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.readonly`, `.text_utils`
- **Classes:** `GlobalImportResult` L127-180 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-501.py.txt`](01_L1-501.py.txt) | 1-501 | 19.3 | module: `check_global_quality_exclusion`..`is_global_import_current` (14) |
| 2 | [`02_L502-1089.py.txt`](02_L502-1089.py.txt) | 502-1089 | 24.2 | module: `_write_import_reports`..`import_global_masterdb` (2) |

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
- `compute_global_import_fingerprint` 448-480 [1]
- `is_global_import_current` 483-499 [1]
- `_write_import_reports` 502-608 [2]
  - `_append_section` 567-574 [2]
- `import_global_masterdb` 611-1089 [2]
  - `_mark_stale_if_global` 707-712 [2]

### `class GlobalImportResult` (127-180) [1]
- `to_dict` 154-180 [1]
