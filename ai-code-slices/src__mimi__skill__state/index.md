# `src/mimi/skill/state.py` — 1831L | 79.9 KB | `python_ast` (valid) | Base: `adaef4a` | sha256-lf:ac52b879d4ab
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `re`, `collections`, `datetime`, `pathlib`, `typing`, `mimi`, `.`, `.assembly`, `.compiler`, `.inventory`, `.metadata`, `.provenance`; 3 deferred

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-632.py.txt`](01_L1-632.py.txt) | 1-632 | 26.1 | module: `_canonical_sha256`..`_group_ready_popups` (9) |
| 2 | [`02_L633-1165.py.txt`](02_L633-1165.py.txt) | 633-1165 | 24.4 | module: `recompute_skill_summary`..`sync_skill_state` (3) |
| 3 | [`03_L1166-1622.py.txt`](03_L1166-1622.py.txt) | 1166-1622 | 21.7 | module: `bootstrap_from_managed_tree` |
| 4 | [`04_L1623-1831.py.txt`](04_L1623-1831.py.txt) | 1623-1831 | 7.8 | module: `audit_skill_state`..`reset_bad_skill_groups` (2) |

## Symbols

### `module`
- `_canonical_sha256` 59-61 [1]
- `skill_state_path` 64-65 [1]
- `load_skill_state` 68-79 [1]
- `save_skill_state` 82-83 [1]
- `_cluster_popups` 86-114 [1]
  - `find` 91-95 [1]
  - `union` 97-103 [1]
- `_tokenize_skeleton_runs` 117-169 [1]
- `_materialize_folded_popup` 172-230 [1]
- `fold_verified_constants_for_ready_popups` 233-405 [1]
- `_group_ready_popups` 408-630 [1]
- `recompute_skill_summary` 633-651 [2]
- `_refresh_cached_skill_patterns` 654-680 [2]
- `sync_skill_state` 683-1163 [2]
  - `_find_revamp_prior_en` 754-785 [2]
    - `_pick_best` 758-770 [2]
- `bootstrap_from_managed_tree` 1166-1620 [3]
- `audit_skill_state` 1645-1783 [4]
- `reset_bad_skill_groups` 1786-1831 [4]

## Warnings
- Part 1 keeps a complete structural span at 632 lines (32 above the 600-line target; within the 10% semantic allowance). Byte and token limits remain enforced.
