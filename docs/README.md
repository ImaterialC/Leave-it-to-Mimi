# Leave-it-to-Mimi — Documentation Hub & Complete System Guide

> **Repository:** `ImaterialC/Leave-it-to-Mimi`  
> **Documented Codebase Baseline:** `main` @ `8379ff12a29760dab07aa3df077eabd4dc274dd3`  
> **Runtime:** Python 3.12 · Standard Library Only (`0` third-party runtime dependencies)

**Leave-it-to-Mimi** is an automated, delta-aware localization pipeline for *Princess Connect! Re:Dive* (JP) non-story MasterDB text and whole-popup Skill Effects. It reads Kyouka's derived SQLite MasterDB (`master_cdb_derived.db`), optionally imports verified pre-EoS English translations from the Global MasterDB (`20230330`), applies canonical Glossary v3 constraints and character voices, dispatches compact token-efficient translation batches to AI workers, compiles `.NET`-verified `XUnity.AutoTranslator` (XUAT) rules, and writes a clean, reversible `0_MasterDB/` tree directly into `PriconneRe-TL`.

---

## 1. Documentation Map

| Document | Purpose | Audience |
| :--- | :--- | :--- |
| **[`docs/PIPEWORK.md`](PIPEWORK.md)** | End-to-end architecture & visual dataflow diagrams (Auto-Delta, Global Import, Skill Constant Folding, Worker Protocol v2, XUAT Apply/Undo). | Engineers, AI Agents, Contributors |
| **[`docs/ledger/SYSTEM_LEDGER.md`](ledger/SYSTEM_LEDGER.md)** | Ground-truth technical ledger: exact module inventory (all 9 packages), pinned invariants, 51-table coverage, verified constants, wire protocol limits, and fail-closed contracts. | Lead AI, Reviewers, Maintainers |
| **[`docs/ledger/PLUGINS_AND_SKILL_HOOKS.md`](ledger/PLUGINS_AND_SKILL_HOOKS.md)** | Verified CIL disassembly of `PriconneTLFixup.dll` (`1.7.0.0`) & `PriconneSkillTLFixup.dll` (`1.3.0.0`) plus how Mimi's shipped M-SKILL-01 compiler matches them. | Skill/XUAT Engineers, Auditors |
| **[`docs/USAGE_GUIDE.md`](USAGE_GUIDE.md)** | Detailed operator walkthroughs, CLI reference, exit codes, and recovery procedures. | Daily Operators |

---

## 2. Core Design Philosophy

1. **Zero-Token Elimination Before LLM Calls:** The cheapest AI token is the one never sent. Before dispatching a single line to an LLM, Mimi eliminates redundant work through:
   - **Canonical Global MasterDB import (`20230330`)** paired with same-era archive JP (`20230220`) to skip Cygames balance/revamp drift deterministically (`18,076+` entries filled at `0` AI tokens).
   - **Glossary v3 name materialization** (`1,108+` canonical entity names filled deterministically).
   - **Per-PK delta hashing & deduplication** (`source_sha256` for ordinary text, `group_id` + `group_content_sha256` for Skill Effects) so patch updates (`6★`, new Unique Equipment, skill revamps) re-translate *only* changed or newly added rows.
   - **Upstream verified constant folding** (`action_type` `10, 16, 38, 72, 96`) so fixed DB values stay literal instead of creating false regex collisions.
2. **Strict Separation of Responsibilities (Hard Scope Boundary):**
   - **Kyouka (`ImaterialC/Kyouka-Asset-Explorer-Beta`)** owns decrypting/extracting game CDB tables into read-only `master_cdb_derived.db` (51 tables across 12 CDB categories).
   - **PriconneRe-TL (`ImaterialC/PriconneRe-TL`)** owns canonical `docs/glossary/glossary.json` (v3) and the game translation tree. Mimi **never** modifies `master_cdb_derived.db`, `GlobalMasterData/`, or manual/unmanaged files outside `0_MasterDB/`.
   - **Mimi (`ImaterialC/Leave-it-to-Mimi`)** owns only the `0_MasterDB/` managed output tree and its local workspace state (`data/mimi.db`, `data/skill_effects/state.json`, `workspace/`).
   - **Misora (`ImaterialC/Misora-Editor`)** owns story script translation separately; Mimi never mixes story-file tooling into MasterDB ops.
3. **Unified Click-and-Apply UX (No Manual Ceremony):**
   - Ordinary text and whole-popup Skill Effects are unified in both UX (`mimi.bat`) and output (`0_MasterDB/Units/<Unit>.txt` + `0_MasterDB/Z_Shared.txt`).
   - Manual/legacy translations in `PriconneRe-TL` outside `0_MasterDB/` are intentionally ignored by the auto-flow (`retire_duplicates="none"`); the owner retains full manual control over comparing or archiving legacy files.
4. **Fail-Closed Safety & Deterministic Recovery:**
   - Every export apply uses a write-ahead 2-hash manifest with glossary-independent LIFO `undo` and `undo --recover`.
   - Every Skill Effect translation is compiled into standard `r:"^...$"=` rules (integer `(\d+)` captures, `$1..$N` backreferences) and verified offline against real `.NET` `Regex.Match` / `Match.Result`.
   - Every Agent comment voice injection is fail-closed against canonical v3 `db_ref` ownership (`base_unit_id` / `unit_ids`), reciprocal `voice_id`/`entity_id`, and `exclude_unit_ids` so homonyms (e.g., Priconne Maho `101001` vs. GuP Maho `139301`) never leak across identities.

---

## 3. Daily Operator Workflow (`mimi.bat`)

### Interactive Launcher (3 Actions)
Double-click `mimi.bat` (or run `.\mimi.bat` in PowerShell):
1. **Startup Auto-Delta (`auto-sync`):** Checks `master_cdb_derived.db` SHA-256. On change, automatically extracts all 51 tables, materializes v3 canonical names, imports unchanged Global MasterDB rows (when `global_masterdb.auto_import_on_sync: true`), and syncs Skill Effects state with verified constant folding.
2. **Option 1 — Start / Resume Dispatch (`auto-start`):** Choose Worker Mode (`Agent`, `ZIP`, or `GitHub`). Packs the next unified delta slice (ordinary + Skill Effects grouped by unit), generates a self-contained Turn-0 `PROMPT.txt`, and opens `worker_dashboard.html`.
3. **Option 2 — Collect & Apply (`auto-collect-apply`):** Collects validated worker checkpoints (with partial-pack recovery), compiles Skill Effects via `.NET`, and writes `0_MasterDB/` atomically with backup. *(In Agent mode, the worker runs `auto-collect-apply` automatically when finishing cleanly with 0 holds.)*
4. **Option 3 — Undo (`undo --latest`):** Cleanly reverts the last managed apply in LIFO order.

### Direct CLI Examples (Targeted Character Run)
```powershell
# 1. Refresh workspace delta (51 tables + v3 names + Global MasterDB + Skill Effects)
.\mimi.bat auto-sync

# 2. Dispatch specific characters by numeric 6-digit unit_id
.\mimi.bat auto-start --mode agent --unit 106601,101001,131001,139301,135901 --max-packs 30

# 3. Collect completed checkpoints and apply to 0_MasterDB/
.\mimi.bat auto-collect-apply

# 4. Reconcile if managed 0_MasterDB/ files were deleted on disk
.\mimi.bat auto-collect-apply --reconcile-missing
```

---

## 4. Repository Structure Overview

```text
Leave-it-to-Mimi/
├── mimi.bat / mimi.ps1          # UTF-8 + Python -P isolated Windows entrypoints
├── config/
│   ├── default_config.json      # Safe repo defaults (v2 profile, pilot_verified_modes=[], agent_jobs_dir=null)
│   ├── extraction_schema.json   # Declarative 51-table / 87-field MasterDB extraction schema
│   └── pattern_rules.json       # Curated non-skill XUAT pattern templates
├── docs/
│   ├── README.md                # This hub
│   ├── PIPEWORK.md              # End-to-end pipeline diagrams & dataflow specification
│   ├── USAGE_GUIDE.md           # Operator manual & CLI reference
│   └── ledger/
│       ├── SYSTEM_LEDGER.md     # Complete pinned technical ledger & module inventory
│       └── PLUGINS_AND_SKILL_HOOKS.md  # Verified CIL plugin disassembly + M-SKILL-01 mapping
├── src/mimi/
│   ├── cli.py, config.py, progress.py  # CLI router, strict config loader, stderr progress bars
│   ├── db/                      # SQLite workspace schema (SCHEMA_VERSION="2") & delta queries
│   ├── extract/                 # Read-only MasterDB extractor, Global MasterDB importer, Glossary v3 engine
│   ├── skill/                   # Whole-popup inventory, assembly, constant folding, collisions, .NET verifier
│   ├── workpack/                # Immutable snapshot-bound packs, splitter, 7-gate validator, importer
│   ├── ops/                     # Unified auto-flow, Worker Protocol v2 (batch/step), Agent/ZIP/GitHub ops
│   ├── xuat/                    # Ownership routing, XUAT codec, newline_strip, exporter, write-ahead undo
│   ├── audit/                   # Read-only corpus & RHS guardrail auditor
│   └── runner/                  # Legacy secondary pipeline (run / finish)
└── tests/                       # Automated pytest suite (367 passed at baseline 8379ff1)
```
