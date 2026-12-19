# Leave-it-to-Mimi

Python 3.12, stdlib-only localization tooling for *Princess Connect! Re:Dive*. Mimi reads Kyouka's `master_cdb_derived.db` and treats PriconneRe-TL as a read-only corpus unless a full-tree export is explicitly applied.

## Zero budget workflow

```powershell
# Extract, index, seed existing translations, and prepare Web AI workpacks.
py -3.12 -m mimi run --backend prepare

# Translate with a local agent command, when configured.
py -3.12 -m mimi run --backend agent-cli --agent-cmd 'agent --input {workpack} --output {response}'

# Import Web AI responses, validate, and stage clean translations.
py -3.12 -m mimi finish

# Inspect the simulated effective translation map.
py -3.12 -m mimi effective-map --staged
```

The workflow uses Web AI tabs or an agent CLI supplied by the user. Mimi has no paid API backend.

## XUAT output and safety

Exports use `Text/0_MasterDB/` as the managed root:

- `Text/0_MasterDB/Z_Shared.txt` contains shared keys.
- `Text/0_MasterDB/Units/` contains playable unit-owned keys.
- `Text/0_MasterDB/<Category>.txt` contains category catalog keys.

Use `mimi export --dry-run` for a zero-write preview. `mimi export --stage` writes only to `out/xuat/0_MasterDB/`. `mimi export --apply` writes the complete managed tree into PriconneRe-TL and rejects partial `--category` or `--unit` filters. Duplicate retirement is strictly opt-in: `--retire-duplicates identical` retires identical translations, while `--retire-duplicates all` also retires conflicting translations. The default is `none`.

`skill_action` regex splitting and export are disabled by default because shipped plugins concatenate multiple actions before translation; single-row templates may not match that runtime behavior. After reviewing `docs/ledger/PLUGINS_AND_SKILL_HOOKS.md`, opt in with `--include-skill-action-regex` on `split`, `export`, `effective-map`, `run`, or `finish`.

`mimi effective-map --staged` simulates Kevga XUAT 5.2 file precedence and reports effective translation changes and blocked duplicate regexes.

## Commands

- `extract`, `index-tl`, `sync-edits`, and `seed` maintain the local workspace database.
- `split`, `env-init`, `import`, `validate`, and `approve` manage translation workpacks.
- `export`, `effective-map`, and `undo` stage, simulate, apply, or reverse managed exports.
- `audit` performs a read-only corpus audit; `validate-glossary` performs strictly read-only glossary and MasterDB coverage validation without creating or modifying `mimi.db`.

## Glossary profile selection and read-only validation

Mimi defaults to the trusted schema-v2 glossary profile (`v2`). Canonical Glossary v3 is opt-in only via the explicit `v3-safe-external-1` profile; Mimi never auto-switches by `schema_version` and never falls back to `v2` or an empty bundle on missing, malformed, or mismatched glossary files.

Selector precedence (lowest to highest):

1. `config/default_config.json` (`"glossary_profile": "v2"`, `"glossary_path": ""`)
2. `local_config.json` and `--config <path>`
3. Environment variables: `MIMI_GLOSSARY_PROFILE`, `MIMI_GLOSSARY_PATH`
4. Global CLI flags (before the subcommand): `--glossary-profile <profile>`, `--glossary-path <path>`

Read-only validation invocation (no workspace creation, migration, sync, or file writes):

```powershell
# Default / explicit v2 validation
py -3.12 -m mimi --json --glossary-profile v2 validate-glossary

# Explicit v3-safe-external-1 read-only MasterDB coverage validation
py -3.12 -m mimi --json --glossary-profile v3-safe-external-1 --glossary-path <path-to-v3-glossary.json> --derived-db <path-to-master_cdb_derived.db> validate-glossary
```

The explicit `v3-safe-external-1` profile supports all 17 commands. These include `validate-glossary`, `extract`, `split`, `env-init`, `import`, `validate`, `approve`, `audit`, `status`, `index-tl`, `seed`, `sync-edits`, `export`, `effective-map`, `run`, `finish`, and `undo`. The default remains `v2`. The seven corpus and pipeline commands use the selected profile. Snapshot-bound commands require a matching workspace snapshot and glossary digest before opening the workspace. `run` can prepare a fresh workspace.

Shared XUAT keys must agree across active entries. Export checks reserved deterministic names, manual-review naming constraints, protected translations, and source drift before routing a key. Resolve the reported conflicts before exporting. Warning acknowledgements remain owner-only through `approve --ack-warnings` with `--entry-id` and `--ack-reason`. External response files cannot acknowledge warnings. Acknowledgements are bound to a drift-detecting fingerprint.

Use `export --stage` to inspect the staged files and `stage_manifest.json`, and `effective-map --staged` to simulate the staged changes, including managed deletions. `export --apply` records recovery information. `undo --recover` rolls back an interrupted apply independently of the current glossary profile. Ordinary undo also remains available through `undo --list` and `undo --latest --force`.

Use `py -3.12 -m mimi --help` for options. Global flags such as `--json`, `--glossary-profile`, `--glossary-path`, and `--workspace-db` go before the subcommand.
