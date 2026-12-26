# `src/mimi/config.py` — 812L | 33.3 KB | `python_ast` (valid) | Base: `57a675c` | sha256-lf:abd71f98a908
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `logging`, `os`, `re`, `dataclasses`, `functools`, `pathlib`, `typing`, `mimi`
- **Classes (13):**
  - `Lexicon` L45-77 [1]
  - `NewlineStripConfig` L222-247 [1]
  - `GlobalMasterDbConfig` L250-259 [1]
  - `KyoukaSyncConfig` L262-268 [1]
  - `SplitConfig` L271-275 [1]
  - `ValidationConfig` L278-282 [1]
  - `RunnerConfig` L285-289 [1]
  - (+6 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-410.py.txt`](01_L1-410.py.txt) | 1-410 | 14.2 | module: `repo_root`..`_deep_merge` (18) |
| 2 | [`02_L411-812.py.txt`](02_L411-812.py.txt) | 411-812 | 19.1 | module: `load_config` |

## Symbols

### `module`
- `repo_root` 18-20 [1]
- `atom_view` 41-42 [1]
- `_unique_keys` 80-86 [1]
- `_parse_lexicon` 89-128 [1]
- `load_lexicon` 131-138 [1]
- `collapse_rhs_newlines` 208-212 [1]
- `strip_lhs_newlines` 215-219 [1]
- `_resolve_path` 392-398 [1]
- `_deep_merge` 401-408 [1]
- `load_config` 411-812 [2]
  - `_require_int_setting` 471-474 [2]
  - `_require_optional_int_setting` 476-479 [2]
  - `_require_bool_setting` 481-484 [2]

### `class Lexicon` (45-77) [1]
- `lookup` 51-52 [1]
- `scoped` 54-77 [1]

### `class NewlineStripConfig` (222-247) [1]
- `__post_init__` 228-237 [1]
- `should_strip_lhs` 239-242 [1]
- `should_strip_rhs` 244-247 [1]

### `class GlobalMasterDbConfig` (250-259) [1]

### `class KyoukaSyncConfig` (262-268) [1]

### `class SplitConfig` (271-275) [1]

### `class ValidationConfig` (278-282) [1]

### `class RunnerConfig` (285-289) [1]

### `class AgentWaveConfig` (296-304) [1]

### `class WebSegmentConfig` (307-314) [1]

### `class HybridConfig` (317-323) [1]

### `class OpsConfig` (326-337) [1]

### `class GlossaryV4Config` (340-345) [1]

### `class MimiConfig` (348-389) [1]
- prop `tl_text_dir` 373-375 [1]
- prop `tl_config_ini` 377-379 [1]
- prop `resolved_glossary_dir` 381-385 [1]
- prop `resolved_glossary_path` 387-389 [1]
