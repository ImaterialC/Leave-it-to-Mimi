# `src/mimi/xuat/exporter.py` — 1339L | 53.0 KB | `python_ast` (valid) | Base: `9819c5d` | sha256-lf:f7ff1e102699
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `os`, `re`, `shutil`, `threading`, `collections`, `dataclasses`, `datetime`, `pathlib`, `typing`, `mimi`, `.archiver`, `.boss_desc`, `.codec`, `.lookup_forms`, `.ownership`, `.patterns`, `.rhs_scanner`; 2 deferred
- **Classes (4):**
  - `ExportValidationViolation` L102-115 [1]
  - `ExportValidationError(RuntimeError)` L118-126 [1]
  - `ExportFilePlan` L139-148 [1]
  - `ExportResult` L151-186 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-215.py.txt`](01_L1-215.py.txt) | 1-215 | 6.6 | module: `expand_enemy_skill_slot_placeholders`..`_build_skill_action_regex` (7) |
| 2 | [`02_L216-810.py.txt`](02_L216-810.py.txt) | 216-810 | 25.1 | module: `build_export_plans` |
| 3 | [`03_L811-1339.py.txt`](03_L811-1339.py.txt) | 811-1339 | 21.2 | module: `_extract_projected_key_map`..`export_translations` (3) |

## Symbols

### `module`
- `expand_enemy_skill_slot_placeholders` 66-99 [1]
- `_make_run_id` 193-199 [1]
- `_assert_unique_section_headers` 202-208 [1]
- `_build_skill_action_regex` 211-213 [1]
- `build_export_plans` 216-808 [2]
  - `_check_item_validation_json` 328-388 [2]
  - `_check_output_guards` 390-427 [2]
  - `_flush_literal_section` 450-492 [2]
- `_extract_projected_key_map` 811-819 [3]
- `compute_managed_orphans` 822-850 [3]
- `export_translations` 853-1339 [3]

### `class ExportValidationViolation` (102-115) [1]
- `to_dict` 109-115 [1]

### `class ExportValidationError` (118-126) [1]
- `__init__` 121-126 [1]

### `class ExportFilePlan` (139-148) [1]

### `class ExportResult` (151-186) [1]
- `to_dict` 169-186 [1]
