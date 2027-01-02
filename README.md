## AI Code Audit — Start Here (ai-code-slices/00_MAP.md)
**STOP before reading large source files or scanning the full tree.** Pre-built symbol jump-maps and byte-exact slices for this repository are indexed in [`ai-code-slices/00_MAP.md`](ai-code-slices/00_MAP.md).

- **Step 1:** Open [`ai-code-slices/00_MAP.md`](ai-code-slices/00_MAP.md) first for the file inventory, split monolith folders, and unsplit symbol index.
- **Chat / MCP / Bounded-fetch AI:** Follow `00_MAP.md` → `<folder>/index.md` → read ONLY the targeted `.txt` slices (2 hops max; do not fetch monoliths whole).
- **Shell / Local-clone AI:** Use `<folder>/index.md` and the unsplit symbol index as your symbol-to-`Orig Lines` jump table, then read exact line ranges from canonical files (skip `.txt` mirrors and exclude `ai-code-slices/` from grep).
- **Audit rules:** Always cite **original repository line numbers** (`Orig Lines`), never slice-local line `1`. Canonical source files are authoritative; inspect `docs/` and `tests/` directly when relevant.

# Leave-it-to-Mimi

Python 3.12, stdlib-only localization pipeline for *Princess Connect! Re:Dive* targeting `ImaterialC/PriconneRe-TL`. Mimi reads Kyouka's derived SQLite MasterDB (`master_cdb_derived.db`, up to 345/380 curated tables) strictly read-only, uses native **Glossary v4** (`v4-safe-external-1`), eliminates repetitive work at `0` AI tokens via deterministic literal materialization and optional Global MasterDB import, dispatches lean AI worker jobs, assembles `clauses_v2` whole-popup Skill Effects in Python with offline `.NET` verification, and writes a reversible `Text/0_MasterDB/` tree.

> **Documentation Hub:** See [`docs/README.md`](docs/README.md) for the full documentation map, [`docs/USAGE_GUIDE.md`](docs/USAGE_GUIDE.md) for step-by-step operator instructions, [`docs/PIPEWORK.md`](docs/PIPEWORK.md) for end-to-end architecture diagrams, and [`docs/ledger/SYSTEM_LEDGER.md`](docs/ledger/SYSTEM_LEDGER.md) for pinned technical invariants.

## Quickstart (Windows Click-and-Apply Workflow)

1. Create a gitignored `local_config.json` in the repository root pointing to your local `master_cdb_derived.db`, `PriconneRe-TL` checkout (which provides `docs/glossary/`), and optional `ops.agent_jobs_dir` / `global_masterdb` paths (see [`docs/USAGE_GUIDE.md`](docs/USAGE_GUIDE.md#1-prerequisites--local-configuration)).
2. Double-click `mimi.bat`. Use **1** to start a job and **2** to collect and apply. **R** reviews drafts that already have English. **5** rechecks isolated entries and **6** opens guided audits and repairs.

If **2** pauses, it lists the affected game files and why each one is blocked. A fully received job releases its reservation even when delivery pauses. Use **S** to import eligible edited files, **M** for missing files, or **F** to back up and replace the listed files when offered. Press **Enter** to keep the files as they are. **3** restores the latest applied files. Sync imports and draft approvals are saved separately in Mimi's database.

The same workflow is available through scriptable commands.

```powershell
# 1. Sync MasterDB delta (345 tables + v4 names/shadows/literals + optional Global + Skill Effects)
.\mimi.bat auto-sync

# 2. Dispatch a bounded Agent job (generates PROMPT.txt, protected w01/AGENTS.md, standalone worker.py)
.\mimi.bat auto-start --mode agent

# 3. Collect verified worker checkpoints, run deterministic literal pass, and apply to 0_MasterDB/
.\mimi.bat auto-collect-apply

# 4. Inspect or clean historically corrupted VERIFIED skill entries / verify skill references
.\mimi.bat skill audit
.\mimi.bat skill verify-refs
```

`mimi.bat` and `mimi.ps1` enforce `PYTHONUTF8=1` and Python `-P` (isolated path mode). Mimi has no paid API backend (`$0` external LLM API budget).

### Worker Loop (`worker.py` + `_out.txt` Block Format)

`auto-start --mode agent` publishes an isolated job folder containing `PROMPT.txt`, a hashed read-only `AGENTS.md`, `worker.py` (standalone stdlib script), and frozen packets. Workers fetch one bounded turn window (`<= 9,000` wire bytes) via `py -3.12 worker.py batch` and submit replies via `py -3.12 worker.py step _out.txt` using the non-JSON block format (JSON `_out.json` remains supported for compatibility):

```text
@batch <8-hex>
@1
Natural English translation with "quotes" and real newlines.
@2.1
First visible clause of a skill_effects popup.
@2.2
Second visible clause of the same skill_effects popup.
@hold 3
Short reason for ambiguous entry
@end
```

- For `skill_effects` (`clauses_v2`), Python owns `Cast time: Xs.`, `► ` bullets, conditional headings, and datamined `(duration, radius, range)` tags — workers translate clean JP clauses only, and metadata-only balance patches refresh with `0` AI calls.
- `worker.py step` runs built-in self-audit, deterministic glossary `auto_swap`, scoped mechanical normalization, and offline `.NET` skill regex verification, saves checkpoints atomically, auto-unlinks `_out.txt` on success, and immediately prints the next batch.

## Glossary v4 (`v4-safe-external-1` Only)

Mimi supports **only** native Glossary v4 (`v4-safe-external-1`) from the multi-file catalog directory (`docs/glossary/` containing `manifest.json` + 9 domain JSON files in `PriconneRe-TL`). Legacy v2 and monolithic v3 (`glossary.json`) profiles are retired and rejected fail-closed with exit code `4`.

Configuration precedence (lowest to highest):

1. `config/default_config.json` (portable defaults; `"glossary_profile": "v4-safe-external-1"`, `"glossary_dir": ""`)
2. `local_config.json` (gitignored machine-specific paths) and `--config <path>`
3. Environment variables: `MIMI_GLOSSARY_PROFILE`, `MIMI_GLOSSARY_DIR`, `MIMI_DERIVED_DB`, `MIMI_TL_ROOT`, `MIMI_WORKSPACE_DB`, etc.
4. Global CLI flags (placed **before** the subcommand): `--glossary-profile`, `--glossary-dir` (alias `--glossary-path`), `--derived-db`, `--tl-root`, `--workspace-db`

```powershell
# Read-only Glossary v4 + MasterDB unit resolution check (zero DB writes)
.\mimi.bat --json validate-glossary
```

## XUAT Output and Safety

- **Managed root:** Exports write exclusively to `PriconneRe-TL/src/BepInEx/Translation/en/Text/0_MasterDB/`:
  - `0_MasterDB/Units/<Unit>_<unit_id>.txt` — unit-owned ordinary literals + compiled `r:"^...$"=` skill rules
  - `0_MasterDB/Z_Shared.txt` — shared multi-unit literals and shared skill rules
  - `0_MasterDB/<Category>.txt` — domain catalogs (`Enemies.txt`, `Equipment.txt`, `Items.txt`, `Caravan.txt`, `Talent.txt`, `Abyss.txt`, `DawnLabyrinth.txt`, `Dimension.txt`, `Events.txt`, `Raids.txt`, `Minigames.txt`, etc.)
- **Boss Description Rev 4 alignment:** `unit_enemy_data.comment`, `enemy_comment_override.comment`, and `skill_data.description` are protected from `newline_strip`, exported as `O(1)` literals with `【スキル{0}】` slot expansion and `format_boss_description_en()` formatting.
- **Deterministic zero-token materialization:** Repetitive MasterDB families (Memory Shards, Equipment Fragments/Blueprints, Shadow names/effects, Story/Event titles, Missions, Role Mastery, Raid damage, etc.) are materialized as `O(1)` literal entries in `src/mimi/workpack/deterministic_rules.py` instead of runtime `r:`/`sr:` pattern bloat (`config/pattern_rules.json` ships with `"rules": []`). Only true runtime `{0}`/`{1}` placeholder templates compile to `template_regex`.
- **Crash-safe apply & glossary-independent undo:** Every `export --apply` and `auto-collect-apply` writes a 2-hash write-ahead manifest under `data/archive/<run_id>/`. `mimi undo --latest` and `mimi undo --recover` restore state without requiring a glossary or active profile. Use `--reconcile-missing` to recreate deleted managed files while still refusing to overwrite manually edited files.

## Command Surface Overview

Run `.\mimi.bat --help` for full options. Global flags (`--json`, `--config`, `--glossary-dir`, `--derived-db`, `--tl-root`, `--workspace-db`) must appear **before** the subcommand.

- **Daily Click-and-Apply:** `launcher`, `auto-sync`, `auto-start`, `auto-collect-apply`, `materialize-names`
- **Skill Effects (`mimi skill ...`):** `skill inventory`, `skill preview`, `skill verify-refs`, `skill audit [--reset-bad]`
- **Manual Workspace & Workpacks:** `validate-glossary`, `extract`, `index-tl`, `sync-edits`, `seed`, `import-global`, `status`, `split`, `env-init`, `import`, `validate`, `approve`, `dispatch`, `collect`, `reset`
- **Export, Simulation, Audit & Recovery:** `export`, `effective-map`, `undo`, `audit`, `audit-boss-coverage`
- **Secondary Legacy Orchestration:** `run`, `finish`

## Development & Bounded Clones

Because `GlobalMasterData/` stores large archival binaries, contributors and CI environments can clone the code tree cleanly (~1.2 MB) with sparse checkout:

```bash
git clone --filter=blob:none --sparse <repo-url>
cd Leave-it-to-Mimi
git sparse-checkout set --no-cone '/*' '!GlobalMasterData/'
```

Run the active test suite and linter (archived v2/v3 legacy tests under `tests/archive/` are excluded automatically via `pyproject.toml`):

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
py -3.12 -m pytest -q
py -3.12 -m ruff check --no-cache tests src/mimi/cli.py src/mimi/config.py src/mimi/glossary src/mimi/ops src/mimi/skill src/mimi/workpack
```
