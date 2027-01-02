# `src/mimi/ops/reset.py` — 850L | 34.1 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:ac8bfbc0ed32
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `re`, `shutil`, `sqlite3`, `sys`, `collections`, `dataclasses`, `pathlib`, `typing`, `mimi`, `.`, `.protocol`; 1 deferred
- **Classes (5):**
  - `ResetSafetyError(ValueError)` L45-46 [1]
  - `ResetConfirmationError(RuntimeError)` L49-50 [1]
  - `ResetTarget` L53-67 [1]
  - `ResetPlan` L70-92 [1]
  - `ResetResult` L95-129 [1]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-391.py.txt`](01_L1-391.py.txt) | 1-391 | 14.9 | module: `to_dict`..`_classify_archive_runs` (12) |
| 2 | [`02_L392-850.py.txt`](02_L392-850.py.txt) | 392-850 | 19.2 | module: `plan_reset`..`run_reset_menu` (8) |

## Symbols

### `module`
- `_is_dangerous_root` 132-142 [1]
- `_paths_overlap` 145-148 [1]
- `_protected_never_delete_paths` 151-170 [1]
- `_assert_safe_delete_target` 173-188 [1]
- `_resolve_managed_masterdb_dir` 191-227 [1]
- `_is_verified_mimi_job_run_dir` 230-261 [1]
- `_collect_agent_job_targets` 264-292 [1]
- `_classify_archive_runs` 295-389 [1]
- `plan_reset` 392-554 [2]
  - `_add_target` 420-426 [2]
- `format_reset_plan` 557-593 [2]
- `_format_os_error` 596-603 [2]
- `_delete_target` 606-626 [2]
- `_clear_jobs_in_db` 629-663 [2]
- `_clear_masterdb_baseline_in_db` 666-684 [2]
- `execute_reset` 687-783 [2]
- `run_reset_menu` 786-850 [2]

### `class ResetSafetyError` (45-46) [1]

### `class ResetConfirmationError` (49-50) [1]

### `class ResetTarget` (53-67) [1]
- `to_dict` 61-67 [1]

### `class ResetPlan` (70-92) [1]
- `to_dict` 82-92 [1]

### `class ResetResult` (95-129) [1]
- prop `ok` 109-111 [1]
- `to_dict` 113-129 [1]
