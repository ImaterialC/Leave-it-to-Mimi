# `src/mimi/xuat/archiver.py` — 1390L | 53.6 KB | `python_ast` (valid) | Base: `b734a22` | sha256-lf:2232e44fdc05
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.codec`, `.indexer`, `.lookup_forms`, `.ownership`
- **Classes (5):**
  - `InterruptedApplyError(RuntimeError)` L23-34 [1]
  - `PlannedRetirementItem` L37-46 [1]
  - `PlannedRetirement` L49-59 [1]
  - `DuplicateCandidate` L62-73 [1]
  - `ArchiveSummary` L76-103 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-482.py.txt`](01_L1-482.py.txt) | 1-482 | 18.0 | module: `__init__`..`plan_duplicate_retirement` (11) |
| 2 | [`02_L483-907.py.txt`](02_L483-907.py.txt) | 483-907 | 15.5 | module: `write_retirement_backups`..`_execute_undo_actions` (7) |
| 3 | [`03_L908-1390.py.txt`](03_L908-1390.py.txt) | 908-1390 | 20.1 | module: `_apply_undo_db_updates`..`undo_run` (3) |

## Symbols

### `module`
- `assert_archive_outside_tl_root` 106-114 [1]
- `_sha256_bytes` 117-118 [1]
- `_atomic_write_bytes` 121-129 [1]
- `_atomic_write_json` 132-133 [1]
- `scan_pending_apply_manifests` 139-255 [1]
- `_collect_managed_key_map` 258-282 [1]
- `find_duplicate_lines` 285-373 [1]
- `plan_duplicate_retirement` 376-480 [1]
- `write_retirement_backups` 483-521 [2]
- `execute_planned_retirement` 524-576 [2]
- `archive_duplicates` 579-689 [2]
- `list_archive_runs` 692-696 [2]
- `_prune_empty_managed_dirs` 699-710 [2]
- `_plan_undo_actions` 713-817 [2]
- `_execute_undo_actions` 820-905 [2]
- `_apply_undo_db_updates` 908-1006 [3]
- `recover_interrupted_apply` 1009-1120 [3]
- `undo_run` 1123-1390 [3]

### `class InterruptedApplyError` (23-34) [1]
- `__init__` 26-34 [1]

### `class PlannedRetirementItem` (37-46) [1]

### `class PlannedRetirement` (49-59) [1]
- prop `has_mutations` 57-59 [1]

### `class DuplicateCandidate` (62-73) [1]

### `class ArchiveSummary` (76-103) [1]
- `to_dict` 90-103 [1]
