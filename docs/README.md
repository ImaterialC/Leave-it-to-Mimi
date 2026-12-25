# Leave-it-to-Mimi — Documentation Hub & Complete System Guide

> **Repository:** `ImaterialC/Leave-it-to-Mimi`  
> **Codebase Baseline:** `main` (PR 0.5–PR 6B complete @ `233ee382` + repo hygiene/CI/docs sync)  
> **Runtime:** Python 3.12 · Standard Library Only (`0` third-party runtime dependencies)  
> **Glossary Profile:** Native Glossary v4 only (`v4-safe-external-1`)

**Leave-it-to-Mimi** is an automated, delta-aware localization pipeline for *Princess Connect! Re:Dive* (JP) non-story MasterDB text (345/380 curated Kyouka tables / 490 fields) and whole-popup Skill Effects. It reads Kyouka's derived SQLite MasterDB (`master_cdb_derived.db`), applies native Glossary v4 staged validation and masking, eliminates repetitive work at `0` AI tokens via deterministic literal materialization and optional Global MasterDB import (`20230330` + `20230220` drift guard), dispatches bounded AI worker jobs using lean `_out.txt` block replies and `clauses_v2` script-assembled Skill Effects, verifies compiled regex rules offline against `.NET`, and writes a clean, reversible `0_MasterDB/` tree into `PriconneRe-TL`.

---

## 1. Documentation Map

| Document | Purpose | Audience |
| :--- | :--- | :--- |
| **[`README.md`](../README.md)** | Repository overview, quickstart, Glossary v4 rules, and clone/dev recipes. | All Users, Contributors |
| **[`docs/USAGE_GUIDE.md`](USAGE_GUIDE.md)** | Step-by-step operator walkthroughs, `local_config.json` setup, complete CLI reference (27 commands + `skill`), exit codes, and recovery procedures. | Daily Operators |
| **[`docs/PIPEWORK.md`](PIPEWORK.md)** | End-to-end architecture & dataflow diagrams (345-table Auto-Delta, Deterministic Materializer, Global Import v8, `clauses_v2` Skill Assembly, Lean Worker Protocol, XUAT Apply/Undo). | Engineers, AI Agents, Auditors |
| **[`docs/ledger/SYSTEM_LEDGER.md`](ledger/SYSTEM_LEDGER.md)** | Ground-truth technical ledger: exact module inventory (all 10 packages), pinned invariants, 345-table coverage, BossDesc Rev 4 & `clauses_v2` specs, and fail-closed contracts. | Maintainers, Reviewers, Lead AI |
| **[`docs/ledger/PLUGINS_AND_SKILL_HOOKS.md`](ledger/PLUGINS_AND_SKILL_HOOKS.md)** | Verified CIL disassembly of `PriconneTLFixup.dll` (`1.7.0.0`) & `PriconneSkillTLFixup.dll` (`1.3.0.0`), `PriconneBossDescFixup.dll` Rev 4 alignment, and Mimi's shipped `clauses_v2` compiler. | Skill/XUAT Engineers, Auditors |

---

## 2. Core Design Philosophy

1. **Zero-Token Elimination Before LLM Calls:** Before dispatching a single line to an AI worker, Mimi eliminates redundant work deterministically:
   - **Glossary v4 unit & Shadow name materialization** (`materialize_v4_unit_names`, `materialize_v4_shadow_names`).
   - **Deterministic whole-string literal materialization** (`src/mimi/workpack/deterministic_rules.py` — 20,700+ repetitive entries across Memory Shards, Equipment Fragments/Blueprints, Story/Event titles, Missions, Role Mastery, Shadow battle effects, Raid damage, and Minigame rewards written as `O(1)` literals instead of runtime regex bloat).
   - **Canonical Global MasterDB import (`20230330`)** paired with same-era archive JP (`20230220`) to skip post-2023 Cygames balance/revamp drift and confirmed Global defects (`GLOBAL_QUALITY_FILTER_VERSION = 8`).
   - **Per-PK delta hashing & split skill fingerprints** (`source_sha256` for ordinary text; `jp_text_sha256` + `facts_sha256` for `clause_v1` Skill Effects) so metadata-only balance patches refresh `Cast time:` / durations / radii / ranges with **`0` AI tokens**.
2. **Script Owns Mechanics, Translator Owns Prose & Voice:**
   - Python owns `[[1]]`/`[[2]]` Glossary v4 masking & honorific restoration, conflict-free `auto_swap.py` post-swaps, `bg_name` / punctuation / skill-field mechanical normalizations, Boss Description Rev 4 formatting (`boss_desc.py`), and 100% of `skill_effects` metadata injection (`Cast time:`, `► `, headings, `(duration, radius, range)`).
   - Translators focus strictly on natural Fan-TL English and character voice (`["speakers", ...]`, `["tok", ...]` gender/number tags, `card`/`scene`/`time`, `sib_en`).
3. **Strict Scope Boundaries:**
   - **Kyouka (`ImaterialC/Kyouka-Asset-Explorer-Beta`)** decrypts/extracts game CDB tables into read-only `master_cdb_derived.db` (up to 380 tables, `ADAPTER_SCHEMA_VERSION = 3`).
   - **PriconneRe-TL (`ImaterialC/PriconneRe-TL`)** owns canonical `docs/glossary/` (Glossary v4 multi-file catalog) and the translation tree. Mimi never modifies `master_cdb_derived.db`, `GlobalMasterData/`, `docs/glossary/`, or manual files outside `0_MasterDB/`.
   - **Mimi (`ImaterialC/Leave-it-to-Mimi`)** owns only `0_MasterDB/` and local workspace state (`data/`, `workspace/`, `out/xuat/`, `reports/`).
   - **Misora (`ImaterialC/Misora-Editor`)** owns story script translation separately.
4. **Fail-Closed Safety & Deterministic Recovery:**
   - Every apply uses a write-ahead 2-hash manifest with glossary-independent LIFO `undo` and `undo --recover`.
   - Every compiled `skill_effects` and `template_regex` rule is verified offline against real `.NET` `Regex.Match` / `Match.Result`.
   - Protected Agent job inputs (including job-local `w01/AGENTS.md`) are SHA-256 verified on `observe()`.

---

## 3. Daily Operator Workflow (`mimi.bat`)

Double-click `mimi.bat` (or run `.\mimi.bat` in PowerShell):
1. **Startup Auto-Delta (`auto-sync`):** Checks `master_cdb_derived.db` provenance and SHA-256, extracts all configured tables present in the DB, materializes v4 names/shadows/literals, runs optional fingerprint-cached Global MasterDB import, and syncs Skill Effects state (`clauses_v2` + `legacy_whole` passthrough).
2. **Option 1 — Start / Resume Dispatch (`auto-start`):** Choose Worker Mode (`Agent`, `GitHub`, `ZIP`, or `Hybrid`). `agent` mode creates one unbounded autonomous job (`w01` = 100% of remaining backlog), writes `PROMPT.txt` + protected `w01/AGENTS.md` + standalone `worker.py`, copies the prompt to clipboard, and opens the live dashboard. `hybrid` and `zip` partition 100% of remaining backlog into parallel batches (`b01..bM`) and Web segments (`w01..wN`) in one dashboard (opt-in `--batches N` / `--workers N` / `--max-packs N` for smaller slices).
3. **Option 2 — Collect & Apply (`auto-collect-apply`):** Collects verified worker checkpoints (with partial-pack recovery), re-runs deterministic literal materialization for newly unlocked base names, compiles `0_MasterDB/` atomically with backup, and writes directly to `PriconneRe-TL`.
4. **Option 3 — Undo (`undo --latest`):** Cleanly reverts the last managed apply in LIFO order.

```powershell
# Targeted character dispatch by numeric 6-digit unit_id
.\mimi.bat auto-sync
.\mimi.bat auto-start --mode agent --unit 106601,101001,131001,139301,135901
.\mimi.bat auto-collect-apply
```

---

## 4. Repository Structure Overview

```text
Leave-it-to-Mimi/
├── mimi.bat / mimi.ps1          # UTF-8 + Python -P isolated Windows entrypoints
├── pyproject.toml               # Python >=3.12 metadata, pytest (auto-ignores tests/archive) & ruff config
├── .github/workflows/
│   ├── ci.yml                   # Windows Python 3.12 CI (compileall, default_config check, pytest, ruff)
│   └── riri-ai-slices.yml       # AI code-slices mirror publisher (ignores docs, backups, tests/archive)
├── config/
│   ├── default_config.json      # Portable repo defaults (v4-safe-external-1, empty machine paths)
│   ├── extraction_schema.json   # Declarative 345-table / 490-field MasterDB schema (schema_version=3)
│   └── pattern_rules.json       # Curated non-skill pattern rules (ships empty; literals materialized in Python)
├── docs/
│   ├── README.md                # This hub
│   ├── PIPEWORK.md              # End-to-end pipeline diagrams & dataflow specification
│   ├── USAGE_GUIDE.md           # Operator manual, local_config.json setup & complete CLI reference
│   └── ledger/
│       ├── SYSTEM_LEDGER.md     # Complete pinned technical ledger & module inventory
│       └── PLUGINS_AND_SKILL_HOOKS.md  # Verified CIL plugin disassembly + BossDesc Rev 4 + clauses_v2 mapping
├── src/mimi/
│   ├── cli.py, config.py, progress.py  # CLI router, strict config loader, stderr progress bars
│   ├── audit/                   # Read-only corpus auditor, BossDesc coverage auditor & reporter
│   ├── db/                      # SQLite workspace schema (SCHEMA_VERSION="2"), store & read-only snapshot checks
│   ├── extract/                 # Read-only Kyouka v3 extractor, Global MasterDB v8 importer & unit relations
│   ├── glossary/                # Native Glossary v4 catalog, staged LKG cache, placeholder masking & auto_swap
│   ├── ops/                     # Unified auto-flow, lean Worker Protocol (_out.txt / @1.k), Agent/ZIP/GitHub ops, reset
│   ├── runner/                  # Secondary legacy pipeline (run / finish)
│   ├── skill/                   # Whole-popup inventory, clauses_v2 assembly, constant folding, metadata, .NET verifier & audit
│   ├── workpack/                # Snapshot-bound packs, deterministic_rules materializer, splitter, 7-gate validator & importer
│   └── xuat/                    # XUAT codec, BossDesc Rev 4 formatter, ownership routing, template_regex, exporter & write-ahead undo
└── tests/                       # Active v4 pytest suite (199 passed at 233ee382); tests/archive/ excluded by default
```
