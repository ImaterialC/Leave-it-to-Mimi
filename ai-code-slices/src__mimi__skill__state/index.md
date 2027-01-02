# `src/mimi/skill/state.py` — 1826L | 79.7 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:6e5ffae76aea
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `os`, `re`, `collections`, `datetime`, `pathlib`, `typing`, `mimi`, `.`, `.assembly`, `.compiler`, `.inventory`, `.metadata`, `.provenance`; 3 deferred

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-627.py.txt`](01_L1-627.py.txt) | 1-627 | 25.8 | module: `_canonical_sha256`..`_group_ready_popups` (9) |
| 2 | [`02_L628-1160.py.txt`](02_L628-1160.py.txt) | 628-1160 | 24.4 | module: `recompute_skill_summary`..`sync_skill_state` (3) |
| 3 | [`03_L1161-1617.py.txt`](03_L1161-1617.py.txt) | 1161-1617 | 21.7 | module: `bootstrap_from_managed_tree` |
| 4 | [`04_L1618-1826.py.txt`](04_L1618-1826.py.txt) | 1618-1826 | 7.8 | module: `audit_skill_state`..`reset_bad_skill_groups` (2) |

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
- `fold_verified_constants_for_ready_popups` 233-400 [1]
- `_group_ready_popups` 403-625 [1]
- `recompute_skill_summary` 628-646 [2]
- `_refresh_cached_skill_patterns` 649-675 [2]
- `sync_skill_state` 678-1158 [2]
  - `_find_revamp_prior_en` 749-780 [2]
    - `_pick_best` 753-765 [2]
- `bootstrap_from_managed_tree` 1161-1615 [3]
- `audit_skill_state` 1640-1778 [4]
- `reset_bad_skill_groups` 1781-1826 [4]

## Warnings
- Part 1 keeps a complete structural span at 627 lines (27 above the 600-line target; within the 10% semantic allowance). Byte and token limits remain enforced.
