# `src/mimi/xuat/archiver.py` — 1464L | 56.3 KB | `python_ast` (valid) | Base: `8fa0537` | sha256-lf:10a139e0d50a
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.codec`, `.indexer`, `.lookup_forms`, `.ownership`; 2 deferred
- **Classes (5):**
  - `InterruptedApplyError(RuntimeError)` L23-34 [1]
  - `PlannedRetirementItem` L37-46 [1]
  - `PlannedRetirement` L49-59 [1]
  - `DuplicateCandidate` L62-73 [1]
  - `ArchiveSummary` L76-103 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-518.py.txt`](01_L1-518.py.txt) | 1-518 | 18.9 | module: `__init__`..`plan_duplicate_retirement` (13) |
| 2 | [`02_L519-951.py.txt`](02_L519-951.py.txt) | 519-951 | 16.0 | module: `write_retirement_backups`..`_execute_undo_actions` (7) |
| 3 | [`03_L952-1464.py.txt`](03_L952-1464.py.txt) | 952-1464 | 21.3 | module: `_apply_undo_db_updates`..`undo_run` (3) |

## Symbols

### `module`
- `assert_archive_outside_tl_root` 106-114 [1]
- `_sha256_bytes` 117-118 [1]
- `_fsync_dir` 121-135 [1]
- `_durable_write_bytes` 138-151 [1]
- `_atomic_write_bytes` 154-162 [1]
- `_atomic_write_json` 165-169 [1]
- `scan_pending_apply_manifests` 175-291 [1]
- `_collect_managed_key_map` 294-318 [1]
- `find_duplicate_lines` 321-409 [1]
- `plan_duplicate_retirement` 412-516 [1]
- `write_retirement_backups` 519-557 [2]
- `execute_planned_retirement` 560-612 [2]
- `archive_duplicates` 615-725 [2]
- `list_archive_runs` 728-732 [2]
- `_prune_empty_managed_dirs` 735-746 [2]
- `_plan_undo_actions` 749-861 [2]
- `_execute_undo_actions` 864-949 [2]
- `_apply_undo_db_updates` 952-1050 [3]
- `recover_interrupted_apply` 1053-1175 [3]
- `undo_run` 1178-1464 [3]

### `class InterruptedApplyError` (23-34) [1]
- `__init__` 26-34 [1]

### `class PlannedRetirementItem` (37-46) [1]

### `class PlannedRetirement` (49-59) [1]
- prop `has_mutations` 57-59 [1]

### `class DuplicateCandidate` (62-73) [1]

### `class ArchiveSummary` (76-103) [1]
- `to_dict` 90-103 [1]
