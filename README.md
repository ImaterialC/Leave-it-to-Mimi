# Leave-it-to-Mimi

Python 3.12, stdlib-only localization tooling for *Princess Connect! Re:Dive*. Mimi reads Kyouka's `master_cdb_derived.db` strictly read-only and treats `PriconneRe-TL` as a read-only corpus unless a full-tree export is explicitly applied.

> **Full Step-by-Step Operator Guide:** See [`docs/USAGE_GUIDE.md`](docs/USAGE_GUIDE.md) for complete setup, end-to-end `v3-safe-external-1` and `v2` workflows, command reference, exit codes, and crash-recovery procedures.

## Canonical Worker Protocol v2 Workflow

On Windows, use the repository launcher so commands run with UTF-8 enabled and Python's unsafe current-directory import path disabled. Keep project paths in `local_config.json` or pass an explicit `--config` file.

```powershell
# Synchronize the local workspace with the current MasterDB and translation corpus.
.\mimi.bat auto-sync

# Build and publish a self-contained Worker Protocol v2 job.
.\mimi.bat auto-start --mode agent

# After workers return their files, collect and apply verified translations.
.\mimi.bat auto-collect-apply

# Check skill references and compiled output.
.\mimi.bat skill verify-refs
```

`auto-start` creates self-contained `PROMPT.txt` instructions and `worker.py` jobs. Workers use `py -3.12 worker.py batch` to request one bounded turn window and `py -3.12 worker.py step _out.json` to validate and checkpoint the response. Resume by repeating the current batch token after interruption; identical submissions are idempotent and conflicting submissions are rejected. `auto-collect-apply` reports collection failures and leaves export unapplied when strict parsing fails. Missing managed files can be recreated explicitly with `--reconcile-missing`; modified managed files remain protected.

The older `run` and `finish` commands remain available as secondary orchestration paths. They are useful for legacy Web AI and local `--backend agent-cli` workflows. Mimi has no paid API backend (`$0` external LLM API budget).

## XUAT Output and Safety

Exports use `Text/0_MasterDB/` as the managed root:

- `Text/0_MasterDB/Z_Shared.txt` contains shared keys.
- `Text/0_MasterDB/Units/` contains playable unit-owned keys.
- `Text/0_MasterDB/<Category>.txt` contains category catalog keys.

Use `mimi export --dry-run` for a zero-write preview. `mimi export --stage` writes only to `out/xuat/0_MasterDB/` (plus `out/xuat/stage_manifest.json`). `mimi export --apply` writes the complete managed tree into `PriconneRe-TL` and rejects partial `--category` or `--unit` filters. Duplicate retirement is strictly opt-in: `--retire-duplicates identical` retires identical translations, while `--retire-duplicates all` also retires conflicting translations. The default is `none`.

`skill_action` regex splitting and export are disabled by default because shipped plugins concatenate multiple actions before translation; single-row templates may not match that runtime behavior. After reviewing [`docs/ledger/PLUGINS_AND_SKILL_HOOKS.md`](docs/ledger/PLUGINS_AND_SKILL_HOOKS.md), opt in with `--include-skill-action-regex` on `split`, `export`, `effective-map`, `run`, or `finish`.

`mimi effective-map --staged` simulates Kevga XUAT 5.2 file precedence (including staged managed deletions) and reports effective translation changes, shadowing, blocked duplicate regexes, and unsimulated coverage (`.zip` archives and `#set`-scoped lines).

## Glossary Profiles (`v2` Default vs. `v3-safe-external-1`)

The default glossary profile remains `v2` (schema v2). To use canonical schema v3 (`docs/glossary/glossary.json`, `schema_version: 3`), opt in explicitly via `--glossary-profile v3-safe-external-1` (or `MIMI_GLOSSARY_PROFILE=v3-safe-external-1` / `"glossary_profile": "v3-safe-external-1"` in `local_config.json`). Mimi never auto-switches schemas.

- **All 17 commands support `v3-safe-external-1`:** `validate-glossary`, `extract`, `index-tl`, `seed`, `sync-edits`, `split`, `env-init`, `import`, `validate`, `approve`, `export`, `effective-map`, `undo` (incl. `--recover`), `audit`, `status`, `run`, and `finish`.
- **Snapshot & digest binding:** Snapshot-bound `v3` commands verify workspace profile and exact `glossary.sha256` read-only before opening `mimi.db`. `run` can initialize or refresh a `v3` workspace.
- **Shared-key & naming safety:** Shared XUAT keys must agree across active entries. Export checks reserved deterministic names, manual-review naming constraints, protected `APPROVED`/human translations, and source drift before routing a key.
- **Owner-only warning acknowledgement:** External AI response files can never auto-acknowledge `enforce="warning"` soft flags. Owners acknowledge warnings explicitly via `approve --ack-warnings` or `sync-edits --ack-warnings` (bound to a drift-detecting fingerprint).
- **Crash-recoverable apply & glossary-independent undo:** `export --apply` writes a unified write-ahead manifest before mutating `Text/`. Interrupted applies are rolled back deterministically via `mimi undo --recover [--dry-run] [--force]`. Ordinary `undo --list` / `undo --latest` / `undo --run-id` / `undo --file` and `undo --recover` work independently of current glossary state or profile.

## Commands

- `extract`, `index-tl`, `sync-edits`, and `seed` maintain the local workspace database (`data/mimi.db`).
- `split`, `env-init`, `import`, `validate`, and `approve` manage snapshot-bound translation workpacks and 7-gate quality checks.
- `export`, `effective-map`, and `undo` preview, stage, simulate, apply, recover, or reverse managed exports.
- `audit` performs a read-only corpus audit; `validate-glossary` checks glossary schema and MasterDB coverage; `status` shows workspace summary; `run` and `finish` orchestrate end-to-end flows.

Use `py -3.12 -m mimi --help` for options. Global flags such as `--json`, `--config`, `--glossary-profile`, `--glossary-path`, `--derived-db`, `--tl-root`, and `--workspace-db` must appear **before** the subcommand.
