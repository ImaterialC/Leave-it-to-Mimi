# `src/mimi/ops/reset.py` — 875L | 34.8 KB | `python_ast` (valid) | Base: `57a675c` | sha256-lf:0286576cdeb6
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `re`, `shutil`, `sqlite3`, `sys`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.`, `.protocol`; 1 deferred
- **Classes (5):**
  - `ResetSafetyError(ValueError)` L45-46 [1]
  - `ResetConfirmationError(RuntimeError)` L49-50 [1]
  - `ResetTarget` L53-66 [1]
  - `ResetPlan` L69-91 [1]
  - `ResetResult` L94-128 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-417.py.txt`](01_L1-417.py.txt) | 1-417 | 15.6 | module: `to_dict`..`_classify_archive_runs` (13) |
| 2 | [`02_L418-875.py.txt`](02_L418-875.py.txt) | 418-875 | 19.1 | module: `plan_reset`..`run_reset_menu` (8) |

## Symbols

### `module`
- `_is_dangerous_root` 131-141 [1]
- `_paths_overlap` 144-147 [1]
- `_protected_never_delete_paths` 150-169 [1]
- `_assert_safe_delete_target` 172-187 [1]
- `_resolve_managed_masterdb_dir` 190-226 [1]
- `_discover_dispatch_records` 229-253 [1]
- `_is_verified_mimi_job_run_dir` 256-274 [1]
- `_collect_agent_job_targets` 277-318 [1]
- `_classify_archive_runs` 321-415 [1]
- `plan_reset` 418-581 [2]
  - `_add_target` 446-452 [2]
- `format_reset_plan` 584-620 [2]
- `_format_os_error` 623-630 [2]
- `_delete_target` 633-651 [2]
- `_clear_jobs_in_db` 654-688 [2]
- `_clear_masterdb_baseline_in_db` 691-709 [2]
- `execute_reset` 712-808 [2]
- `run_reset_menu` 811-875 [2]

### `class ResetSafetyError` (45-46) [1]

### `class ResetConfirmationError` (49-50) [1]

### `class ResetTarget` (53-66) [1]
- `to_dict` 60-66 [1]

### `class ResetPlan` (69-91) [1]
- `to_dict` 81-91 [1]

### `class ResetResult` (94-128) [1]
- prop `ok` 108-110 [1]
- `to_dict` 112-128 [1]
