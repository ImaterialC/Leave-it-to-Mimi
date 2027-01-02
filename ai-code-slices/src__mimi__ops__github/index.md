# `src/mimi/ops/github.py` — 869L | 37.8 KB | `python_ast` (valid) | Base: `8fa0537` | sha256-lf:225ce9a5f75e
> Cite original lines (`orig_line = slice_start + local_line - 1`). Cross-slice: `Board` [1-2]

## Context
- **Imports:** `ctypes`, `os`, `re`, `subprocess`, `base64`, `copy`, `hashlib`, `urllib`, `.protocol`
- **Classes (3):**
  - `BoardError(ValueError)` L36-39 [1]
  - `NoRedirect(HTTPRedirectHandler)` L42-44 [1]
  - `Board` L131-671 [1-2]

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-429.py.txt`](01_L1-429.py.txt) | 1-429 | 18.5 | module: `__init__`..`pages` (20) |
| 2 | [`02_L430-869.py.txt`](02_L430-869.py.txt) | 430-869 | 19.3 | Board: `delivery_pr`..`prompt` (13) |

## Symbols

### `module`
- `_windows_credential` 47-73 [1]
  - cls `Credential` 51-59 [1]
- `_auth_output` 76-92 [1]
- `credential` 95-122 [1]
- `git_id` 125-128 [1]
- `exceeds_shard_limit` 674-680 [2]
- `plan_shards` 683-744 [2]
- `_resolve_shard_plan` 747-774 [2]
- `is_published` 777-787 [2]
- `worker_shard_info` 790-810 [2]
- `git_blob_sha` 813-815 [2]
- `public_inputs` 818-825 [2]
- `verify_inputs` 828-842 [2]
- `prompt` 845-869 [2]

### `class BoardError` (36-39) [1]
- `__init__` 37-39 [1]

### `class NoRedirect` (42-44) [1]
- `redirect_request` 43-44 [1]

### `class Board` (131-671) [1-2]
- `__init__` 132-134 [1]
- `request` 136-158 [1]
- `identity` 160-171 [1]
- `head` 173-174 [1]
- `commit_tree` 176-177 [1]
- `tree` 179-187 [1]
- `blob` 189-198 [1]
- `path` 200-208 [1]
- `walk` 210-221 [1]
- `verify` 223-250 [1]
- `_publish_root` 252-329 [1]
- `publish` 331-412 [1]
  - `remember_shard` 383-391 [1]
- `ancestor` 414-418 [1]
- `pages` 420-428 [1]
- `delivery_pr` 430-450 [2]
- `landed_pr` 452-486 [2]
- `_observe_root` 488-579 [2]
- `observe` 581-671 [2]

## Warnings
- Potential secret-like literals detected (1 pattern matches). Output duplicates source content; review before sharing or committing.
