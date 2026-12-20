# Leave-it-to-Mimi — Complete Operator & Usage Guide

This guide explains how to configure, run, verify, and recover **Leave-it-to-Mimi** end-to-end on Windows (Python 3.12, stdlib-only runtime, `$0` external LLM API budget).

---

## 1. Prerequisites & Paths

- **Python:** Python 3.12+ (`py -3.12 --version`). No third-party runtime packages are required (`pip install` is only needed if you run `pytest` / `ruff` for development).
- **Read-Only Inputs:**
  1. **Kyouka Derived MasterDB:** e.g. `D:\Kyouka-Asset-Explorer-Beta\master_cdb_derived.db` (must be cleanly closed/checkpointed with no active `-wal`, `-shm`, or `-journal` sidecars; Mimi opens it strictly read-only).
  2. **PriconneRe-TL Repository:** e.g. `C:\[Gacha]\PriconneRe-TL` (contains `src\BepInEx\Translation\en\Text\`, `docs\glossary\glossary.json`, and `.agent\rules\`). Untouched unless you explicitly run `export --apply` or `undo`.
- **Writable Workspace (inside Mimi or a separate folder):**
  - `data/mimi.db` — Mimi's local SQLite workspace (never point `--workspace-db` at `master_cdb_derived.db` or `glossary.json`; Mimi blocks source aliasing with exit code `3`).
  - `data/archive/` — write-ahead manifests & undo backups (must live strictly outside `priconne_tl_root`).
  - `workspace/` — generated workpacks, prompts, and AI `responses/`.
  - `out/xuat/` — staged `0_MasterDB/` output and `stage_manifest.json`.
  - `reports/` — naming candidate reports, quarantined non-JP reports, and audit reports.

### Recommended Local Configuration (`local_config.json`)

Instead of repeating global flags on every command, create `local_config.json` in the repository root (already gitignored):

```json
{
  "derived_db_path": "D:/Kyouka-Asset-Explorer-Beta/master_cdb_derived.db",
  "priconne_tl_root": "C:/[Gacha]/PriconneRe-TL",
  "glossary_profile": "v3-safe-external-1",
  "glossary_path": "C:/[Gacha]/PriconneRe-TL/docs/glossary/glossary.json",
  "workspace_db_path": "data/mimi.db",
  "archive_dir": "data/archive",
  "workpack_dir": "workspace",
  "staging_dir": "out/xuat",
  "reports_dir": "reports"
}
```

You can also override settings with environment variables (`MIMI_DERIVED_DB`, `MIMI_TL_ROOT`, `MIMI_GLOSSARY_PROFILE`, `MIMI_GLOSSARY_PATH`, `MIMI_WORKSPACE_DB`, `MIMI_ARCHIVE_DIR`, `MIMI_WORKPACK_DIR`, `MIMI_STAGING_DIR`, `MIMI_REPORTS_DIR`) or CLI global flags.

> **Important CLI Rule:** Global flags (`--json`, `--config`, `--glossary-profile`, `--glossary-path`, `--derived-db`, `--tl-root`, `--workspace-db`) must always be placed **before** the subcommand:
> ```powershell
> py -3.12 -m mimi --json --glossary-profile v3-safe-external-1 extract
> ```

---

## 2. Glossary Profiles (`v3-safe-external-1` vs. `v2`)

- **`v3-safe-external-1` (Current `PriconneRe-TL` Schema v3):** Explicit opt-in. Uses `docs/glossary/glossary.json` (`schema_version: 3`, Contract Revision 1) strictly read-only without mutating `glossary_terms`, omits full glossary & character voice files from external AI workspaces, enforces per-entry `AvoidRule` tiers (`error` / `warning` / `advisory`), and protects reserved deterministic character/unit names across shared XUAT keys.
- **`v2` (Default):** Preserved for historical schema-2 glossaries. Never auto-switches to `v3` (passing a schema-3 glossary under default `v2` fails closed with exit `4`).
- **Workspace Isolation:** A `mimi.db` workspace is bound to the profile (and under `v3`, the exact `glossary.sha256`) of its latest `extract`. Mixing profiles on the same `mimi.db` fails closed with exit `4` and zero byte mutation. Run a fresh `extract` (or use a separate `--workspace-db`) when switching profiles or updating `glossary.json`.

---

## 3. Step-by-Step End-to-End Workflow (`v3-safe-external-1`)

Assuming `local_config.json` is configured with `"glossary_profile": "v3-safe-external-1"` (otherwise pass `--glossary-profile v3-safe-external-1 --glossary-path <path>` before each subcommand):

### Step 1 — Verify Glossary & MasterDB Coverage (Read-Only)
```powershell
py -3.12 -m mimi --json validate-glossary
```
Confirms `glossary.json` schema integrity and MasterDB playable unit / variant / guild coverage without creating or modifying `data/mimi.db`.

### Step 2 — Extract MasterDB, Index Corpus, Seed Existing Translations & Prepare Workpacks

**Option A — One-command preparation (`run --backend prepare`):**
```powershell
py -3.12 -m mimi run --backend prepare --category Items --limit 40
```
Runs `extract` -> `index-tl` -> `seed` -> `split` -> `env-init` in one step.

**Option B — Explicit step-by-step control:**
```powershell
py -3.12 -m mimi extract
py -3.12 -m mimi index-tl
py -3.12 -m mimi seed
py -3.12 -m mimi env-init
py -3.12 -m mimi split --category Character --limit 20
```
- `extract` writes naming candidate & shared-key exposure reports to `reports/v3_naming_candidates.{json,md}` (never auto-inserts translations).
- `seed` conservatively seeds clean, unambiguous translations from unmanaged `PriconneRe-TL` files while skipping conflicts, RHS/tag hazards, reserved-name mismatches, manual-review names, and Gate 5 `enforce="error"` violations.
- `split` generates immutable generation-bound packs (`g0001`, `g0002`, ...) under `workspace/workpacks/` with 64-hex `binding_sha256` digests and zero reserved-name leaks.

### Step 3 — Translate Workpacks (Web AI Tabs or Local Agent CLI)

1. Open `workspace/workpacks/MANIFEST.json` to see `OPEN` workpacks.
2. For each workpack, upload/paste its `.prompt.md` into a Web AI chat tab (or configure `--backend agent-cli`).
   - Each `.prompt.md` already embeds 100% of its batch-matched `relevant_glossary` (no full glossary upload needed).
3. Save each AI response to `workspace/responses/<workpack_id>.json` (or `.md` containing a single fenced `json` block). Every `v3` response **must** include exact `workpack_id`, exact 64-hex `binding_sha256`, and `translations`:
   ```json
   {
     "workpack_id": "items_items_p01_g0001_abcdef123456",
     "binding_sha256": "<exact 64-hex binding_sha256 from the workpack>",
     "translations": [
       {"entry_id": "<exact entry_id>", "en": "<English translation>"}
     ]
   }
   ```
   *(Move processed files out of `workspace/responses/` before starting a later generation.)*

### Step 4 — Import, Validate & Approve Translations

```powershell
# Import latest generation with strict anti-drift & 7-Gate validation
py -3.12 -m mimi import --promote-clean --latest-generation

# Re-run 7-Gate validation on existing DB translations (optional)
py -3.12 -m mimi validate

# Promote clean REVIEWED entries to APPROVED
py -3.12 -m mimi approve
```

- **Handling `FLAGGED` entries (hard errors):** Mint fresh repair packs (`py -3.12 -m mimi split --status FLAGGED`), translate the new generation, and import again. Never edit an already-`VALIDATED` response file in place.
- **Handling `enforce="warning"` soft flags (owner-only):** Under `v3`, entries hitting a `warning`-tier avoid rule hold at `DRAFT` even with `--promote-clean` (external AI responses can never auto-acknowledge warnings). After reviewing the flagged entries, the owner explicitly acknowledges and approves them:
  ```powershell
  py -3.12 -m mimi approve --include-draft --entry-id <entry_id> --ack-warnings --ack-reason "Verified intentional spelling"
  ```
  Acknowledgements are stored in `meta['warning_ack:<entry_id>']` with a drift-detecting fingerprint (any edit to JP, EN, glossary, or context automatically reopens the warning).

*(Shortcut: If all responses in the latest generation are complete and clean with zero warnings/flags, `py -3.12 -m mimi finish` runs `import` -> `export --stage` -> `audit` automatically.)*

### Step 5 — Preview, Stage & Simulate Load Precedence (Zero Writes to `PriconneRe-TL`)

```powershell
# 1. Zero-write preview (check files_planned, orphans_pruned, duplicate counts)
py -3.12 -m mimi --json export --dry-run

# 2. Write staged tree to out/xuat/0_MasterDB/ + out/xuat/stage_manifest.json
py -3.12 -m mimi --json export --stage

# 3. Simulate Kevga XUAT 5.2 load order against PriconneRe-TL (DB-write-free)
py -3.12 -m mimi --json effective-map --staged
```
Inspect `effective_keys_before/after`, `newly_translated_keys`, `removed_keys`, `effective_value_changes`, `still_shadowed_by_unmanaged`, `managed_regexes_blocked_count`, and `unsupported_coverage` (`.zip` archives and `#set`-scoped entries).

### Step 6 — Apply to `PriconneRe-TL/Text/0_MasterDB/`

```powershell
# Safe default: writes full Text/0_MasterDB/ tree, leaves all unmanaged files untouched
py -3.12 -m mimi --json export --apply
```
- Partial `--category` / `--unit` filters are intentionally rejected on `--apply` so the managed tree is always complete and consistent.
- **Opt-in duplicate retirement** (only after reviewing conflicting duplicate lines from `--dry-run`):
  - `--retire-duplicates identical` — archives & removes only exact-match duplicate lines from unmanaged files.
  - `--retire-duplicates all` — also retires conflicting duplicate lines (review conflicts first!).
- **Shared-key conflict gate:** If an eligible translation diverges from a reserved deterministic name, an unresolved manual-review name, or a protected `APPROVED`/human sibling, export fails closed (`exit 5`, `EXPORT_CONFLICT`) with a concrete `resolution_hint`.

### Step 7 — Sync Manual Edits from `0_MasterDB/` Back to `mimi.db`

If you manually edit lines inside `Text/0_MasterDB/*.txt` on disk:
```powershell
py -3.12 -m mimi sync-edits
```
- Runs 7-Gate validation, blocks empty RHS, unknown added keys, conflicting duplicate keys, regex edits, and deleted lines instead of silently advancing `file_sha256`.
- If a manual edit hits a `v3` `enforce="warning"` rule, re-run with `--ack-warnings` (owner-only).

### Step 8 — Read-Only Corpus Audit

```powershell
py -3.12 -m mimi --json audit
```
Scans `PriconneRe-TL/Text/` read-only without mutating `data/mimi.db` (works even without a workspace DB under `v3`), writing `reports/audit_report.{json,md}`. Pass `--emit-fix-workpacks` to generate fix batches for severe defects.

### Step 9 — Undo & Crash Recovery (100% Glossary-Independent)

All `undo` commands work even if `glossary.json` is missing, modified, or under a different profile:

```powershell
# List active runs AND any pending interrupted apply manifests
py -3.12 -m mimi --json undo --list

# Undo the latest committed export/retirement run (LIFO + hash-verified)
py -3.12 -m mimi undo --latest

# Selectively restore a single unmanaged file from a retirement run
py -3.12 -m mimi undo --run-id <run_id> --file Common.txt

# Preview deterministic 2-hash rollback for an interrupted --apply (exit 5 INTERRUPTED_APPLY)
py -3.12 -m mimi --json undo --recover --dry-run

# Execute deterministic crash recovery
py -3.12 -m mimi --json undo --recover
```
If external edits occurred on disk after a crash, `undo --recover` refuses to guess and lists drifted paths (inspect them before passing `--force`).

---

## 4. Command Reference & Exit Codes

### 17 Subcommands

| Command | Purpose | Writes `mimi.db`? | Writes `PriconneRe-TL`? |
| --- | --- | --- | --- |
| `validate-glossary` | Validate glossary schema & read-only MasterDB coverage | No | No |
| `extract` | Extract `master_cdb_derived.db` + patch delta + v3 naming reports | Yes | No |
| `index-tl` | Index `PriconneRe-TL/Text/` (3-state ownership) | Yes | No |
| `seed` | Conservatively seed `UNTRANSLATED` entries from unmanaged corpus | Yes | No |
| `sync-edits` | Sync 7-Gate validated manual edits from `0_MasterDB/` to DB | Yes | No |
| `split` | Generate snapshot-bound JSON + `.prompt.md` workpacks | Yes | No |
| `env-init` | Build `workspace/` rules, guides, and `SNAPSHOT_META.json` | No (v3) | No |
| `import` | Import Web AI / Agent JSON responses with anti-drift preflight | Yes | No |
| `validate` | Re-run 7-Gate validation on existing DB translations | Yes | No |
| `approve` | Validate & promote `REVIEWED` (or `DRAFT`) entries to `APPROVED` | Yes | No |
| `export` | Preview (`--dry-run`), stage (`--stage`), or apply (`--apply`) | `--apply` only | `--apply` only |
| `effective-map` | Simulate Kevga XUAT 5.2 load order (`--staged` or live) | No (`--staged`) | No |
| `undo` | List, revert (`--latest`/`--run-id`/`--file`), or recover (`--recover`) | Yes (except `--list`/`--dry-run`) | Yes (except `--list`/`--dry-run`) |
| `audit` | Read-only corpus quality, tag, RHS, and glossary audit | No (v3) | No |
| `status` | Show workspace snapshot, translation, and archive summary | No | No |
| `run` | Orchestrate `extract -> index-tl -> seed -> split -> env-init` (`--backend prepare\|agent-cli`) | Yes | Only with `--apply` |
| `finish` | Orchestrate `import -> export -> audit` for latest generation | Yes | Only with `--apply` |

### Exit Codes

- `0` — Success.
- `1` — Unexpected runtime error (JSON payload includes `error` and `message`).
- `2` — CLI usage / argument validation error.
- `3` — `DATABASE_SAFETY_ERROR` (source DB alias collision, active WAL/journal sidecars on source DB, or schema drift).
- `4` — `GLOSSARY_PROFILE_ERROR` / `GLOSSARY_SCHEMA_ERROR` / `GLOSSARY_V3_ERROR` (wrong profile, digest mismatch, absent v3 snapshot, or invalid glossary).
- `5` — Quality/safety block (`EXPORT_CONFLICT`, `EXPORT_VALIDATION_ERROR`, `WARNING_ACK_ERROR`, `INTERRUPTED_APPLY`, blocked `sync-edits`, flagged `validate`/`approve`, or incomplete `import`).

---

## 5. Unified Click-and-Apply Launcher (`mimi.bat`)

Double-clicking `mimi.bat` launches `py -3.12 -m mimi launcher` (with `chcp 65001` and `PYTHONUTF8=1`). All manual subcommands remain available via `mimi.bat <cmd> ...` or `py -3.12 -m mimi <cmd> ...`.

### 3-Action Operator Loop
1. **Automatic Sync on Startup:** Checks `master_cdb_derived.db` version/SHA-256 (with single-threaded stderr progress bars), syncs both ordinary entries and skill-effect popups (`data/skill_effects/state.json`), materializes clean `v3` deterministic names, and computes the exact remaining **Mimi-generated only** delta (never runs `index-tl` or `seed`, never scans/retires unmanaged files outside `0_MasterDB/`, and treats any pre-existing `SEEDED` rows as unprocessed).
   - If `data/mimi.db` or `data/skill_effects/state.json` was cold-reset while `0_MasterDB/` already exists, Mimi bootstraps unchanged progress strictly from verified Mimi-header files inside `0_MasterDB/` (using `// mimi:sk=<group_id>:<sha16>` stamps to detect balance-patch drift on skill rules).
2. **Option `1` — Start / Resume Translation:** Choose Worker Mode only (`1. Agent` / `2. ZIP` / `3. GitHub`). Mimi packs the next lean slice of homogeneous typed packs (`ordinary` and/or `skill_effects`), renders and **auto-opens `worker_dashboard.html`** with a prominent **Copy Prompt** button (and copies single-worker Agent prompts to the Windows clipboard).
   - Workers operate under a strict `MODE: TRANSLATION ONLY` fence. Agent job folders enforce script hygiene (`check_job_hygiene()` blocks stray `.py`/`.ps1`/`.bat`/etc. scripts).
   - Built-in self-audit runs inside `worker.py save-pack` and `check_bundle.py` (IDs, placeholders, tags, `TL Note:`/`XU003`, glossary hard `avoid`, JP/dummy/collapse leaks, and `.NET` skill regex verification).
3. **Option `2` — Collect & Apply to Game:** Validates & auto-promotes clean outputs (with zero-drift partial Agent recovery that auto-closes partial runs so unfinished/held items return cleanly to the delta), compiles ordinary `jp=en` literals + `// mimi:sk=...` stamped `r:"^...$"=` skill rules into the same per-character file (`0_MasterDB/Units/<Unit>.txt`) and `0_MasterDB/Z_Shared.txt`, and writes exclusively to `0_MasterDB/` (`retire_duplicates="none"`, `skip_unmanaged_scan=True`).
4. **Option `3` — Undo Last Apply:** Glossary-independent LIFO rollback using `data/archive/<run_id>/`.

### Scriptable Auto-Flow CLI Commands
- `mimi auto-sync [--copy-snapshot]` — Sync MasterDB delta & print/emit JSON status.
- `mimi auto-start --mode <agent|zip|github> [--only ordinary|skill] [--category ...] [--unit ...] [--max-packs N] [--no-open]` — Dispatch next lean batch.
- `mimi auto-collect-apply` — Collect (with partial recovery), auto-promote, and apply to `0_MasterDB/`.
- `mimi materialize-names` — Materialize clean `v3` reserved deterministic names as `REVIEWED`.

---

## 6. Manual Multi-Mode Dispatch & Collection (M-OPS-01)

For manual/advanced control, Mimi still supports the draft-only `dispatch` / `collect` subcommands under the same frozen workpacks, strict local importer, and local-only HTML dashboard (`worker_dashboard.html`). **Keep `ops.pilot_verified_modes` empty (`[]`) in `config/default_config.json`.** Raw `mimi collect` defaults to `promote_clean=False` (clean rows land as `DRAFT` awaiting human review; pass `--promote-clean` explicitly to opt in).

### Mode workflows
Use `--category`, `--unit`, and `--limit` with `--reuse` (or `--prepare` / `--repair`) to dispatch small batches instead of an entire generation. Use `--allow-unverified` for a draft-only trial on a real workspace without marking it `synthetic_workspace`; reserve `--synthetic` strictly for isolated throwaway synthetic workspaces.

1. **ZIP round trip (`--mode zip`):**
   ```powershell
   py -3.12 -m mimi dispatch --mode zip --reuse --allow-unverified --category Character --limit 2
   ```
   Hand out `workspace/dispatch/<run_id>/out/worker_XX.zip`. Workers pack verified returns using the bundled `check_bundle.py responses responses --out <return.zip>`. Place return ZIPs in `workspace/inbox/` and run `py -3.12 -m mimi collect`. Consumed archives move out of `inbox/` only after receipt commit.
2. **Agent job (`--mode agent`):**
   ```powershell
   py -3.12 -m mimi dispatch --mode agent --reuse --allow-unverified --category Character --limit 2
   ```
   Dispatches directly into a streamlined single-folder worker slot (`w01`), optionally isolated under `ops.agent_jobs_dir` (e.g., `D:/Mimi/jobs/<run_id>/w01/`).
   - **PROMPT.txt & Clipboard:** Automatically writes exact full paths, quoted `py -3.12 "<job_dir>/worker.py" next-pack` / `save-pack` commands, and copies the concise prompt to clipboard with `AGENT_RULES` aligned to the pack-batch protocol.
   - **Autonomous Loop & Batch Submissions:** Interactive `D -> 3` defaults `Max packs` to `2` (override with a number or `all`). Workers fetch lean packs via `next-pack` and submit UTF-8 JSON arrays via `save-pack --file <tmp.json>` (or stdin), with strict anti-dummy/JP-leak/collapse validation and actionable `entry_id` errors. Complete packs are collected independently while held packs remain pending; reopen holds via `py -3.12 -m mimi dispatch --reopen-hold <id>`.
   - **Recovering From a Bad Agent Run:** Do **not** run `mimi collect`. Close the dispatch with `py -3.12 -m mimi dispatch --close <run_id> --yes`, then remove the bad job folder and prepare a fresh dispatch.
3. **Private GitHub worker board (`--mode github`):**
   Enroll the private `ImaterialC/Mimi` board once with `py -3.12 -m mimi dispatch --setup-board`. Workers open PRs to `main` (never push directly); a single correction PR per assignment uses `worker/<run>/<worker>-correction`. The dashboard's optional read-only refresh keeps the token strictly in tab memory.

### Review & approval
- Inspect source, English, linked representative groups, and validation details locally with `py -3.12 -m mimi dispatch --review` (or `D` → `V`).
- Close an active dispatch with `py -3.12 -m mimi dispatch --close <run_id>` (or `D` → `X`); only pending abandoned pack IDs are skipped, leaving all other open packs in the same generation reusable.
- Approve exact checked pilot IDs with `py -3.12 -m mimi approve --entry-id <id> --include-draft`, then run `dispatch --status` to refresh counts without replaying imports.
- Synthetic pilot workspaces (`--synthetic`) block legacy staging/export (`export --stage` / `--apply`).

---

## 7. Development & Verification Hygiene

When running local lint/tests on Windows:
```powershell
Remove-Item Env:RUFF_NO_CACHE -ErrorAction SilentlyContinue
$env:PYTHONDONTWRITEBYTECODE="1"
$env:PYTEST_ADDOPTS="-p no:cacheprovider"
$env:MIMI_REPORTS_DIR="$env:TEMP\mimi_test_reports"

py -3.12 -m ruff check --no-cache src tests
py -3.12 -m pytest -q -ra --tb=short
```
- Never set `RUFF_NO_CACHE=1` in the environment (pass `--no-cache` on the command line instead).
- Always isolate `MIMI_REPORTS_DIR` during tests so local `reports/` files stay clean.
