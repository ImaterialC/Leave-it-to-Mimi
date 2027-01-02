# `src/mimi/xuat/exporter.py` — 1650L | 70.2 KB | `python_ast` (valid) | Base: `8fa0537` | sha256-lf:7df9cb0c7098
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `build_export_plans` [1-2]

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `re`, `shutil`, `threading`, `collections`, `dataclasses`, `datetime`, `pathlib`, `typing`, `mimi`, `.archiver`, `.boss_desc`, `.codec`, `.lookup_forms`, `.ownership`, `.patterns`, `.rhs_scanner`; 6 deferred
- **Classes (4):**
  - `ExportValidationViolation` L124-137 [1]
  - `ExportValidationError(RuntimeError)` L140-148 [1]
  - `ExportFilePlan` L161-170 [1]
  - `ExportResult` L173-221 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-523.py.txt`](01_L1-523.py.txt) | 1-523 | 20.2 | module: `_strip_display_order`..`build_export_plans` (9) |
| 2 | [`02_L524-1054.py.txt`](02_L524-1054.py.txt) | 524-1054 | 24.1 | def build_export_plans: `_human_revisions`..`compute_managed_orphans` (3) |
| 3 | [`03_L1055-1650.py.txt`](03_L1055-1650.py.txt) | 1055-1650 | 25.9 | module: `export_translations` |

## Symbols

### `module`
- `_strip_display_order` 69-72 [1]
- `expand_enemy_skill_slot_placeholders` 75-121 [1]
  - `spellings` 99-101 [1]
- `_make_run_id` 228-234 [1]
- `_assert_unique_section_headers` 237-243 [1]
- `_build_skill_action_regex` 246-248 [1]
- `build_export_plans` 251-984 [1-2]
  - `_check_item_validation_json` 310-370 [1]
  - `_check_output_guards` 372-409 [1]
  - `candidate_error` 413-437 [1]
  - `_flush_literal_section` 524-566 [2]
- `_human_revisions` 987-1008 [2]
- `_extract_projected_key_map` 1011-1019 [2]
- `compute_managed_orphans` 1022-1052 [2]
- `export_translations` 1055-1650 [3]
  - `persist` 1136-1149 [3]
  - `stopped` 1155-1159 [3]

### `class ExportValidationViolation` (124-137) [1]
- `to_dict` 131-137 [1]

### `class ExportValidationError` (140-148) [1]
- `__init__` 143-148 [1]

### `class ExportFilePlan` (161-170) [1]

### `class ExportResult` (173-221) [1]
- `to_dict` 197-221 [1]
