# `src/mimi/config.py` — 690L | 28.2 KB | `python_ast` (valid) | Base: `6e6a354` | sha256-lf:c2affdc1648a
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `os`, `re`, `dataclasses`, `pathlib`, `typing`, `mimi`
- **Classes (12):**
  - `NewlineStripConfig` L100-125 [1]
  - `GlobalMasterDbConfig` L128-137 [1]
  - `KyoukaSyncConfig` L140-146 [1]
  - `SplitConfig` L149-153 [1]
  - `ValidationConfig` L156-160 [1]
  - `RunnerConfig` L163-167 [1]
  - `AgentWaveConfig` L174-182 [1]
  - (+5 more)

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-288.py.txt`](01_L1-288.py.txt) | 1-288 | 9.1 | module: `repo_root`..`_deep_merge` (12) |
| 2 | [`02_L289-690.py.txt`](02_L289-690.py.txt) | 289-690 | 19.1 | module: `load_config` |

## Symbols

### `module`
- `repo_root` 15-17 [1]
- `collapse_rhs_newlines` 86-90 [1]
- `strip_lhs_newlines` 93-97 [1]
- `_resolve_path` 270-276 [1]
- `_deep_merge` 279-286 [1]
- `load_config` 289-690 [2]
  - `_require_int_setting` 349-352 [2]
  - `_require_optional_int_setting` 354-357 [2]
  - `_require_bool_setting` 359-362 [2]

### `class NewlineStripConfig` (100-125) [1]
- `__post_init__` 106-115 [1]
- `should_strip_lhs` 117-120 [1]
- `should_strip_rhs` 122-125 [1]

### `class GlobalMasterDbConfig` (128-137) [1]

### `class KyoukaSyncConfig` (140-146) [1]

### `class SplitConfig` (149-153) [1]

### `class ValidationConfig` (156-160) [1]

### `class RunnerConfig` (163-167) [1]

### `class AgentWaveConfig` (174-182) [1]

### `class WebSegmentConfig` (185-192) [1]

### `class HybridConfig` (195-201) [1]

### `class OpsConfig` (204-215) [1]

### `class GlossaryV4Config` (218-223) [1]

### `class MimiConfig` (226-267) [1]
- prop `tl_text_dir` 251-253 [1]
- prop `tl_config_ini` 255-257 [1]
- prop `resolved_glossary_dir` 259-263 [1]
- prop `resolved_glossary_path` 265-267 [1]
