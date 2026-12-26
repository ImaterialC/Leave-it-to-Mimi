# `src/mimi/xuat/exporter.py` — 1558L | 65.2 KB | `python_ast` (valid) | Base: `57a675c` | sha256-lf:63e1eb00c9c9
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `build_export_plans` [1-2]

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `re`, `shutil`, `threading`, `collections`, `dataclasses`, `datetime`, `pathlib`, `typing`, `mimi`, `.archiver`, `.boss_desc`, `.codec`, `.lookup_forms`, `.ownership`, `.patterns`, `.rhs_scanner`; 5 deferred
- **Classes (4):**
  - `ExportValidationViolation` L99-112 [1]
  - `ExportValidationError(RuntimeError)` L115-123 [1]
  - `ExportFilePlan` L136-145 [1]
  - `ExportResult` L148-196 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-496.py.txt`](01_L1-496.py.txt) | 1-496 | 19.0 | module: `expand_enemy_skill_slot_placeholders`..`build_export_plans` (8) |
| 2 | [`02_L497-993.py.txt`](02_L497-993.py.txt) | 497-993 | 22.4 | def build_export_plans: `_extract_projected_key_map`..`compute_managed_orphans` (2) |
| 3 | [`03_L994-1558.py.txt`](03_L994-1558.py.txt) | 994-1558 | 23.8 | module: `export_translations` |

## Symbols

### `module`
- `expand_enemy_skill_slot_placeholders` 67-96 [1]
- `_make_run_id` 203-209 [1]
- `_assert_unique_section_headers` 212-218 [1]
- `_build_skill_action_regex` 221-223 [1]
- `build_export_plans` 226-949 [1-2]
  - `_check_item_validation_json` 285-345 [1]
  - `_check_output_guards` 347-384 [1]
  - `candidate_error` 388-412 [1]
  - `_flush_literal_section` 499-541 [2]
- `_extract_projected_key_map` 952-960 [2]
- `compute_managed_orphans` 963-991 [2]
- `export_translations` 994-1558 [3]
  - `persist` 1075-1088 [3]
  - `stopped` 1094-1098 [3]

### `class ExportValidationViolation` (99-112) [1]
- `to_dict` 106-112 [1]

### `class ExportValidationError` (115-123) [1]
- `__init__` 118-123 [1]

### `class ExportFilePlan` (136-145) [1]

### `class ExportResult` (148-196) [1]
- `to_dict` 172-196 [1]
