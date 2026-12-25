# Leave-it-to-Mimi — Complete Operator & Usage Guide

This guide explains how to configure, run, verify, and recover **Leave-it-to-Mimi** end-to-end on Windows (Python 3.12, stdlib-only runtime, `$0` external LLM API budget, native Glossary v4).

---

## 1. Prerequisites & Local Configuration

- **Python:** Python 3.12+ (`py -3.12 --version`). Runtime uses **0** third-party packages (`pip install -e ".[dev]"` is needed only for running `pytest` / `ruff`).
- **PowerShell / .NET (for Skill Effects & template regex verification):** Windows PowerShell (`powershell.exe`) or PowerShell 7 (`pwsh`).
- **Read-Only External Inputs (never modified by Mimi):**
  1. **Kyouka Derived MasterDB:** `master_cdb_derived.db` (Kyouka `v1.0.136`, up to 380 tables, `ADAPTER_SCHEMA_VERSION = 2` or `3`; must be cleanly closed/checkpointed with no active `-wal`, `-shm`, or `-journal` sidecars).
  2. **PriconneRe-TL Repository:** provides `src/BepInEx/Translation/en/Text/` and the canonical multi-file **Glossary v4** catalog under `docs/glossary/` (`manifest.json` + 9 domain JSON files: `characters.json`, `nicknames.json`, `honorifics.json`, `guilds.json`, `locations.json`, `rules.json`, `terms.json`, `units.json`, `variants.json`). Untouched unless you explicitly run `auto-collect-apply`, `export --apply`, or `undo`.
  3. **Optional Global MasterDB Archives:** e.g. `GlobalMasterData/20230330/redive_en_mask.db` and `GlobalMasterData/20230220/redive_jp_mask10025900_CB36.db` for zero-token pre-EoS import with revamp drift skipping.
- **Writable Workspace (inside Mimi or configured paths):**
  - `data/mimi.db` — Mimi's local SQLite workspace (`SCHEMA_VERSION = "2"`). Never point `--workspace-db` at a source DB or glossary directory (blocked with exit code `3`).
  - `data/skill_effects/state.json` — Whole-popup Skill Effects state (`legacy_whole` & `clause_v1`).
  - `data/glossary_v4/` — Staged Glossary v4 Last-Known-Good (LKG) cache.
  - `data/archive/` — Write-ahead 2-hash manifests & LIFO undo backups (must live strictly outside `priconne_tl_root`).
  - `workspace/` — Frozen workpacks, dispatches, and `worker_dashboard.html`.
  - `out/xuat/` — Staged `0_MasterDB/` output and `stage_manifest.json`.
  - `reports/` — Audit reports, BossDesc coverage reports, Global import reports, and Glossary v4 review queues.

### Recommended `local_config.json`

`config/default_config.json` ships portable defaults with empty machine paths. Create a gitignored `local_config.json` in the repository root with your local paths:

```json
{
  "derived_db_path": "D:/Kyouka-Asset-Explorer-Beta/master_cdb_derived.db",
  "priconne_tl_root": "C:/[Gacha]/PriconneRe-TL",
  "glossary_dir": "",
  "glossary_profile": "v4-safe-external-1",
  "global_masterdb": {
    "en_db_path": "D:/Leave-it-to-Mimi/GlobalMasterData/20230330/redive_en_mask.db",
    "jp_ref_db_path": "D:/Leave-it-to-Mimi/GlobalMasterData/20230220/redive_jp_mask10025900_CB36.db",
    "auto_import_on_sync": true
  },
  "ops": {
    "agent_jobs_dir": "D:/Mimi/jobs"
  }
}
```

- Leaving `"glossary_dir": ""` automatically resolves to `<priconne_tl_root>/docs/glossary`.
- Supported environment variables: `MIMI_DERIVED_DB`, `MIMI_REF_MASTER_DB`, `MIMI_TL_ROOT`, `MIMI_GLOSSARY_DIR`, `MIMI_GLOSSARY_PROFILE`, `MIMI_WORKSPACE_DB`, `MIMI_ARCHIVE_DIR`, `MIMI_WORKPACK_DIR`, `MIMI_STAGING_DIR`, `MIMI_REPORTS_DIR`, `MIMI_GLOBAL_EN_DB`, `MIMI_GLOBAL_JP_REF_DB`, `MIMI_GLOBAL_SOURCE_TAG`, `MIMI_AGENT_JOBS_DIR`, `MIMI_AGENT_CLI_CMD`.
- **Important:** Do **not** use the retired JSON key `glossary_path` or env var `MIMI_GLOSSARY_PATH` — the loader reads `glossary_dir` and `MIMI_GLOSSARY_DIR` (CLI retains `--glossary-path` only as an alias for `--glossary-dir`, pointing to a v4 **directory**, never `glossary.json`).

> **Important CLI Rule:** Global flags (`--json`, `--config`, `--glossary-profile`, `--glossary-dir`, `--derived-db`, `--ref-master-db`, `--tl-root`, `--workspace-db`) must always be placed **before** the subcommand:
> ```powershell
> .\mimi.bat --json validate-glossary
> ```

---

## 2. Native Glossary v4 (`v4-safe-external-1`)

- **Sole supported profile:** `v4-safe-external-1`. Legacy `v2` and monolithic `v3-safe-external-1` (`glossary.json`) profiles are retired and fail closed with exit code `4`.
- **Staged LKG activation (`src/mimi/glossary/staged.py`):** Mimi validates the multi-file `docs/glossary/` tree, resolves playable units against `master_cdb_derived.db`, and pins the validated tree by content-addressed `tree_sha256` under `data/glossary_v4/`.
- **Workspace snapshot binding:** Each `mimi.db` snapshot records `glossary_v4.tree_sha256` and `resolved_units_sha256`. When `docs/glossary/` updates upstream, re-run `.\mimi.bat auto-sync` (or `extract`) to refresh the snapshot binding cleanly.
- **Migrating a retired v2/v3 workspace:** Run `.\mimi.bat reset --scope db` followed by `.\mimi.bat auto-sync` to build a clean native v4 workspace (existing `0_MasterDB/` files can be bootstrapped automatically on cold reset).

---

## 3. Daily Click-and-Apply Workflow (`mimi.bat`)

Double-clicking `mimi.bat` runs `py -3.12 -P -m mimi launcher` with UTF-8 enabled (`chcp 65001`, `PYTHONUTF8=1`).

### Step 1 — Automatic Startup Sync (`auto-sync`)
```powershell
.\mimi.bat auto-sync
```
- Checks `master_cdb_derived.db` provenance (`ADAPTER_SCHEMA_VERSION = 2/3`) and SHA-256.
- Extracts up to 345/380 curated tables (preserving last-known optional tables on partial DB builds so rows are never falsely marked `REMOVED`).
- Runs zero-token materialization: Glossary v4 unit names, Shadow names, optional Global MasterDB import (`GLOBAL_QUALITY_FILTER_VERSION = 8`), and deterministic literal rules (`deterministic_rules.py`, 20,700+ repetitive entries).
- Syncs `data/skill_effects/state.json`: preserves existing `VERIFIED` `legacy_whole` entries untouched, and automatically re-assembles + `.NET`-verifies `VERIFIED` `clause_v1` entries on metadata-only balance patches with `0` LLM calls.
- Never runs `index-tl` or `seed` and never scans/retires manual files outside `0_MasterDB/`.

### Step 2 — Start / Resume Dispatch (`auto-start`)
```powershell
# Default bounded Agent job (1,000-1,200 ordinary entries, 180-200 skill groups, <= 120k JP chars / 2.5 MB)
.\mimi.bat auto-start --mode agent

# Targeted characters or category
.\mimi.bat auto-start --mode agent --unit 106601,101001,131001
.\mimi.bat auto-start --mode agent --category Enemies --max-packs 10

# Opt-in full-queue Agent dispatch (disables default per-type job budgets)
.\mimi.bat auto-start --mode agent --unlimited
```
- Publishes an isolated job folder (e.g. `D:\Mimi\jobs\<run_id>\w01\`) containing `PROMPT.txt`, a hashed protected `AGENTS.md`, standalone `worker.py`, `ASSIGNMENT.json`, `README_WORKER.md`, and `packs/`.
- Launch Codex directly inside the job folder (`codex --cd "<job_dir>"`) so Codex discovers `w01/AGENTS.md` at session start, and paste `PROMPT.txt`.

### Step 3 — Autonomous Worker Loop (`worker.py` + `_out.txt`)
1. Worker runs `py -3.12 worker.py batch` **once** (compact JSON Lines, `<= 9,000` wire bytes per turn).
   - Ordinary rows carry `[[1]]`/`[[2]]` masked glossary aliases (with `(M)`/`(F)`/`(PL)`/`(IT)` gender/number hints in `["tok", ...]`), speaker voice profiles (`["speakers", ...]`), and `card`/`scene`/`time`/`sib_en` context.
   - `skill_effects` rows (`clauses_v2`) send clean ordered visible JP clauses (`clauses` + optional `hdr`) with **zero** `cast`/`act`/`desc`/`omitted_disputed` JSON on the wire.
2. Worker writes `_out.txt` (native file-write/edit tool recommended over PowerShell here-strings) using block format:
   ```text
   @batch <8-hex>
   @1
   Natural English translation with "double quotes" and real newlines.
   @2.1
   Deals {1} P.DMG to the frontmost enemy.
   @2.2
   Reduces that enemy's P.DEF by {2}.
   @hold 3
   Ambiguous referent
   @end
   ```
   *(Escape any translation line starting with `@` as `@@`. JSON `_out.json` also remains accepted.)*
3. Worker runs `py -3.12 worker.py step _out.txt`:
   - Runs built-in self-audit, conflict-free `auto_swap` glossary post-swaps, scoped mechanical normalization, `clauses_v2` popup assembly (`Cast time:`, `► `, headings, `(duration, radius, range)`), and offline `.NET` regex verification.
   - On exit `0`: saves checkpoints atomically (including `clause_en` for skills), auto-unlinks `_out.txt`, and immediately prints the next batch.
   - On exit `5`: preserves `_out.txt` with exact per-slot diagnostics (including exact expected token aliases for that slot) so the worker edits only the failing block and retries.

### Step 4 — Collect & Apply to Game (`auto-collect-apply`)
```powershell
.\mimi.bat auto-collect-apply

# Optional: fail closed unless active dispatch ID matches, or recreate deleted managed files
.\mimi.bat auto-collect-apply --dispatch-id <run_id> --reconcile-missing
```
- Verifies all immutable job input digests (including `w01/AGENTS.md`), collects completed and partial Agent checkpoints, commits ordinary translations into `data/mimi.db` and `clause_en` + `en_text` into `data/skill_effects/state.json`.
- Runs a post-collect deterministic literal pass so newly translated base names immediately materialize dependent literals.
- Exports ordinary literals, BossDesc Rev 4 formatted enemy/boss blocks, non-skill `template_regex` rules, and compiled `r:"^...$"=` skill rules exclusively into `PriconneRe-TL/src/BepInEx/Translation/en/Text/0_MasterDB/` with a write-ahead 2-hash backup manifest.

### Step 5 — Skill Corruption Audit & Undo Recovery
```powershell
# Read-only audit of VERIFIED skill_effects for historical div10 / enum leaks
.\mimi.bat skill audit

# Back up state.json and reset ONLY CONFIRMED_BAD groups to STALE (idempotent)
.\mimi.bat skill audit --reset-bad

# List active archive runs and interrupted apply manifests (100% glossary-independent)
.\mimi.bat --json undo --list

# Revert the latest committed apply in LIFO order
.\mimi.bat undo --latest

# Recover from an interrupted --apply (exit 5 INTERRUPTED_APPLY)
.\mimi.bat --json undo --recover --dry-run
.\mimi.bat --json undo --recover
```

---

## 4. Manual & Advanced Workflows

- **Preview, stage, and simulate XUAT load precedence without mutating `PriconneRe-TL`:**
  ```powershell
  .\mimi.bat --json export --dry-run
  .\mimi.bat --json export --stage
  .\mimi.bat --json effective-map --staged
  ```
- **Sync manual edits made inside `0_MasterDB/*.txt` back to `data/mimi.db`:**
  ```powershell
  .\mimi.bat sync-edits
  # Owner-only warning acknowledgement when a manual edit triggers an enforce="warning" rule:
  .\mimi.bat sync-edits --ack-warnings --ack-reason "Verified intentional spelling"
  ```
- **Read-only corpus & BossDesc coverage audits:**
  ```powershell
  .\mimi.bat --json audit
  .\mimi.bat --json audit-boss-coverage
  ```
- **Manual draft-only multi-mode dispatch (`dispatch` / `collect`):**
  - Supports `--mode agent`, `--mode zip`, and `--mode github` with frozen workpacks and `worker_dashboard.html`.
  - Raw `mimi collect` defaults to `promote_clean=False` (clean rows land as `DRAFT` for review; pass `--promote-clean` explicitly to promote).
  - Reopen a held Agent entry with `.\mimi.bat dispatch --reopen-hold <entry_id>`.
- **Workspace reset (`reset`):**
  ```powershell
  .\mimi.bat reset --scope db          # Wipe mimi.db only (safe cold-reset before v4 auto-sync)
  .\mimi.bat reset --scope workspace   # Wipe generated workpacks/dispatches
  ```

---

## 5. Complete CLI Reference & Exit Codes

### 27 Top-Level Subcommands + `skill` Group

| Command | Purpose | Writes `mimi.db`? | Writes `PriconneRe-TL`? |
| --- | --- | --- | --- |
| `launcher` | Interactive 3-action `mimi.bat` auto-sync & Click-and-Apply menu | Yes | Via Option 2/3 |
| `auto-sync` | Sync MasterDB delta (ordinary + skills + v4 names/literals + optional Global) | Yes | No |
| `auto-start` | Pack bounded unified delta slice and publish Agent/ZIP/GitHub job | Yes | No |
| `auto-collect-apply` | Collect verified worker outputs (with partial recovery) & apply `0_MasterDB/` | Yes | Yes |
| `materialize-names` | Materialize v4 unit names, Shadow names & deterministic literals as `REVIEWED` | Yes | No |
| `validate-glossary` | Read-only Glossary v4 tree validation & MasterDB unit resolution check | No | No |
| `extract` | Extract `master_cdb_derived.db` (up to 345 tables) into `data/mimi.db` | Yes | No |
| `index-tl` | Index `PriconneRe-TL/Text/` (3-state ownership awareness) | Yes | No |
| `sync-edits` | Sync 7-Gate validated manual edits from `0_MasterDB/` back to `mimi.db` | Yes | No |
| `seed` | Conservatively seed `UNTRANSLATED` entries from unmanaged corpus | Yes | No |
| `import-global` | Import Global MasterDB EN rows (`--dry-run` supported, drift-skipped) | Unless `--dry-run` | No |
| `status` | Show workspace snapshot, translation, regex coverage & archive summary | No | No |
| `split` | Generate snapshot-bound JSON + `.prompt.md` workpacks | Yes | No |
| `env-init` | Build `workspace/` rules & `SNAPSHOT_META.json` (DB-write-free) | No | No |
| `import` | Import workpack responses from `workspace/responses/` with 7-Gate checks | Yes | No |
| `validate` | Re-run 7-Gate / technical validation on existing DB translations | Yes | No |
| `approve` | Validate & promote `REVIEWED` (or `DRAFT`) entries to `APPROVED` | Yes | No |
| `dispatch` | Manual multi-mode dispatch, progress status, review, hold reopen & close | Yes (on dispatch/close) | No |
| `collect` | Manual worker response collection (defaults to `DRAFT` unless `--promote-clean`) | Yes | No |
| `export` | Preview (`--dry-run`), stage (`--stage`), or apply (`--apply`) `0_MasterDB/` | `--apply` only | `--apply` only |
| `effective-map` | Simulate Kevga XUAT load order (`--staged` is DB-write-free) | No (`--staged`) | No |
| `undo` | List (`--list`), revert (`--latest`/`--run-id`/`--file`), or recover (`--recover`) | Unless `--list`/`--dry-run` | Unless `--list`/`--dry-run` |
| `audit` | Read-only corpus quality, tag, RHS, and Glossary v4 audit (DB-write-free) | No | No |
| `audit-boss-coverage` | Read-only BossDesc Rev 4, enemy skill, Shadow & legacy regex audit | No | No |
| `reset` | Safe scoped reset of local workspace state (never touches external repos/DBs) | Per `--scope` | No |
| `run` | Secondary legacy pipeline (`extract -> index-tl -> seed -> split -> env-init`) | Yes | Only with `--apply` |
| `finish` | Secondary legacy pipeline (`import -> export -> audit`) | Yes | Only with `--apply` |
| `skill <subcmd>` | Skill Effects tools: `inventory`, `preview`, `verify-refs`, `audit [--reset-bad]` | No (`state.json` only on `--reset-bad`) | No |

### Exit Codes

- `0` — Success.
- `1` — Unexpected runtime error (JSON payload includes `error` and `message`).
- `2` — CLI usage / argument validation error.
- `3` — `DATABASE_SAFETY_ERROR` (source DB alias collision, active WAL/journal sidecars on source DB, or Kyouka provenance/skill safety violation).
- `4` — `GLOSSARY_PROFILE_ERROR` / `GLOSSARY_V4_ERROR` / `SCHEMA_DRIFT` (unsupported profile, v4 catalog error, digest mismatch, or absent v4 snapshot).
- `5` — Quality/safety block (`OPS_BLOCKED`, `EXPORT_CONFLICT`, `EXPORT_VALIDATION_ERROR`, `WARNING_ACK_ERROR`, `INTERRUPTED_APPLY`, blocked `sync-edits`, flagged `validate`/`approve`, incomplete `import`, or `skill verify-refs` mismatch).

---

## 6. Development & Verification Hygiene

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTEST_ADDOPTS = "-p no:cacheprovider"

py -3.12 -m pytest -q --tb=short
py -3.12 -m ruff check --no-cache tests src/mimi/cli.py src/mimi/config.py src/mimi/glossary src/mimi/ops src/mimi/skill src/mimi/workpack
```

- `pyproject.toml` excludes `tests/archive/` automatically so bare `pytest` runs only the active v4 test suite.
- Never commit personal paths in `config/default_config.json`; keep machine-specific overrides in gitignored `local_config.json`.
- Never place `unit_enemy_data.comment`, `enemy_comment_override.comment`, or `skill_data.description` inside `newline_strip` (`BOSS_DESC_NEWLINE_PROTECTED_FIELDS` enforces this fail-closed).
