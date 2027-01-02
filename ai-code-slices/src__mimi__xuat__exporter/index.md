# `src/mimi/xuat/exporter.py` — 1687L | 72.3 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:d7681608c7f9
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `build_export_plans` [1-2]

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `re`, `shutil`, `threading`, `collections`, `dataclasses`, `datetime`, `pathlib`, `typing`, `mimi`, `.archiver`, `.boss_desc`, `.codec`, `.lookup_forms`, `.ownership`, `.patterns`, `.rhs_scanner`; 6 deferred
- **Classes (4):**
  - `ExportValidationViolation` L124-137 [1]
  - `ExportValidationError(RuntimeError)` L140-148 [1]
  - `ExportFilePlan` L161-170 [1]
  - `ExportResult` L173-223 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-525.py.txt`](01_L1-525.py.txt) | 1-525 | 20.3 | module: `_strip_display_order`..`build_export_plans` (9) |
| 2 | [`02_L526-1056.py.txt`](02_L526-1056.py.txt) | 526-1056 | 24.1 | def build_export_plans: `_human_revisions`..`compute_managed_orphans` (3) |
| 3 | [`03_L1057-1687.py.txt`](03_L1057-1687.py.txt) | 1057-1687 | 27.8 | module: `export_translations` |

## Symbols

### `module`
- `_strip_display_order` 69-72 [1]
- `expand_enemy_skill_slot_placeholders` 75-121 [1]
  - `spellings` 99-101 [1]
- `_make_run_id` 230-236 [1]
- `_assert_unique_section_headers` 239-245 [1]
- `_build_skill_action_regex` 248-250 [1]
- `build_export_plans` 253-986 [1-2]
  - `_check_item_validation_json` 312-372 [1]
  - `_check_output_guards` 374-411 [1]
  - `candidate_error` 415-439 [1]
  - `_flush_literal_section` 526-568 [2]
- `_human_revisions` 989-1010 [2]
- `_extract_projected_key_map` 1013-1021 [2]
- `compute_managed_orphans` 1024-1054 [2]
- `export_translations` 1057-1687 [3]
  - `persist` 1139-1152 [3]
  - `stopped` 1158-1163 [3]
  - `verify_destination` 1431-1435 [3]

### `class ExportValidationViolation` (124-137) [1]
- `to_dict` 131-137 [1]

### `class ExportValidationError` (140-148) [1]
- `__init__` 143-148 [1]

### `class ExportFilePlan` (161-170) [1]

### `class ExportResult` (173-223) [1]
- `to_dict` 198-223 [1]

## Warnings
- Part 3 keeps a complete structural span at 631 lines (31 above the 600-line target; within the 10% semantic allowance). Byte and token limits remain enforced.
