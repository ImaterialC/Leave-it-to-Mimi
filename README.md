# Leave-it-to-Mimi

Clean, CLI-first **Python 3.12 (stdlib-only runtime)** localization pipeline for *Princess Connect! Re:Dive* targeting **[ImaterialC/PriconneRe-TL](https://github.com/ImaterialC/PriconneRe-TL)**, powered by Kyouka's `master_cdb_derived.db` (independent of RoboNinon's `master.db`).

## Quickstart

```powershell
# 1. Extract from Kyouka's master_cdb_derived.db, index PriconneRe-TL, seed existing translations,
#    and build parallel Web AI prompt packs + autonomous agent workspace/
.\mimi.bat run --backend prepare

# 2. After pasting Web AI JSON outputs into workspace/responses/, import, validate, export, and audit:
.\mimi.bat finish --apply

# 3. Or run one-click autonomous execution via OpenAI/Gemini-compatible API:
$env:MIMI_API_KEY = "your-key"
.\mimi.bat run --backend api --category Skills --apply

# 4. Audit PriconneRe-TL (read-only) and optionally emit fix workpacks:
.\mimi.bat audit --emit-fix-workpacks

# 5. Undo the latest export/archive run (restores archived lines, empty files, and un-renames *_legacy):
.\mimi.bat undo --latest
```

## Core Commands
- `mimi extract` — Extract Kyouka's `master_cdb_derived.db` into `data/mimi.db` with patch-delta tracking.
- `mimi index-tl` / `mimi sync-edits` / `mimi seed` — 3-state `PriconneRe-TL` indexer (`MANAGED`, `LEGACY_RENAMED`, `UNMANAGED`), manual-edit sync, and conservative 4-form seeder.
- `mimi split` / `mimi env-init` / `mimi import` / `mimi validate` / `mimi approve` — Context-aware batching, self-contained AI workspace, and 7-gate deterministic validation.
- `mimi export [--apply]` — Direct DB-category folder export (`Text/Skills/Kyouka_103601.txt`, `Text/Skills/Kyouka(Halloween)_110701.txt`), `X -> X_legacy` unmanaged folder rename, and archive-first duplicate cleanup into `data/archive/<run_id>/`.
- `mimi undo [--list | --latest | --run-id ID | --file PATH]` — Full or selective undo.
- `mimi audit [--emit-fix-workpacks]` — Read-only syntax, collision, JP-leak, glossary, and DB coverage auditor.

- `mimi validate-glossary [--json]` — Validate the canonical schema v2 glossary at `docs/glossary/glossary.json` against the repository database.
