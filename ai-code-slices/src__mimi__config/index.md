# `src/mimi/config.py` — 817L | 33.7 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:103c7d5e31de
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `hashlib`, `json`, `logging`, `os`, `re`, `dataclasses`, `functools`, `pathlib`, `typing`, `mimi`
- **Classes (13):**
  - `Lexicon` L45-85 [1]
  - `NewlineStripConfig` L232-257 [1]
  - `GlobalMasterDbConfig` L260-269 [1]
  - `KyoukaSyncConfig` L272-278 [1]
  - `SplitConfig` L281-285 [1]
  - `ValidationConfig` L288-292 [1]
  - `RunnerConfig` L295-299 [1]
  - (+6 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-409.py.txt`](01_L1-409.py.txt) | 1-409 | 14.5 | module: `repo_root`..`_resolve_path` (17) |
| 2 | [`02_L410-817.py.txt`](02_L410-817.py.txt) | 410-817 | 19.2 | module: `_deep_merge`..`load_config` (2) |

## Symbols

### `module`
- `repo_root` 18-20 [1]
- `atom_view` 41-42 [1]
- `_unique_keys` 88-94 [1]
- `_parse_lexicon` 97-136 [1]
- `load_lexicon` 139-148 [1]
- `collapse_rhs_newlines` 218-222 [1]
- `strip_lhs_newlines` 225-229 [1]
- `_resolve_path` 401-407 [1]
- `_deep_merge` 410-417 [2]
- `load_config` 420-817 [2]
  - `_require_int_setting` 480-483 [2]
  - `_require_optional_int_setting` 485-488 [2]
  - `_require_bool_setting` 490-493 [2]

### `class Lexicon` (45-85) [1]
- `lookup` 51-52 [1]
- `scoped` 54-85 [1]

### `class NewlineStripConfig` (232-257) [1]
- `__post_init__` 238-247 [1]
- `should_strip_lhs` 249-252 [1]
- `should_strip_rhs` 254-257 [1]

### `class GlobalMasterDbConfig` (260-269) [1]

### `class KyoukaSyncConfig` (272-278) [1]

### `class SplitConfig` (281-285) [1]

### `class ValidationConfig` (288-292) [1]

### `class RunnerConfig` (295-299) [1]

### `class AgentWaveConfig` (306-314) [1]

### `class WebSegmentConfig` (317-324) [1]

### `class HybridConfig` (327-333) [1]

### `class OpsConfig` (336-347) [1]

### `class GlossaryV4Config` (350-354) [1]

### `class MimiConfig` (357-398) [1]
- prop `tl_text_dir` 382-384 [1]
- prop `tl_config_ini` 386-388 [1]
- prop `resolved_glossary_dir` 390-394 [1]
- prop `resolved_glossary_path` 396-398 [1]
