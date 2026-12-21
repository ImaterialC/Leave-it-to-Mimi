# Leave-it-to-Mimi — End-to-End Pipework & Dataflow Architecture

> **Baseline:** `ImaterialC/Leave-it-to-Mimi` `main` @ `8379ff12a29760dab07aa3df077eabd4dc274dd3`  
> **Companion Reference:** [`docs/ledger/SYSTEM_LEDGER.md`](ledger/SYSTEM_LEDGER.md) · [`docs/ledger/PLUGINS_AND_SKILL_HOOKS.md`](ledger/PLUGINS_AND_SKILL_HOOKS.md)

This document traces the exact end-to-end **pipework** (data inputs, state stores, transformation stages, verification gates, wire protocols, and output sinks) of Mimi from read-only game databases to live Kevga `XUnity.AutoTranslator` (XUAT `5.6.1.0`) files.

---

## 1. Macro System Pipework (End-to-End)

```mermaid
flowchart TB
    subgraph RO["Read-Only External Inputs (Never Modified by Mimi)"]
        KDB[("Kyouka master_cdb_derived.db<br/>51 tables · 87 fields · 12 CDB categories")]
        GDB[("Global MasterDB 20230330<br/>redive_en_mask.db")]
        AJDB[("Archive JP DB 20230220<br/>redive_jp_mask10025900_CB36.db")]
        GLOSS[("PriconneRe-TL<br/>docs/glossary/glossary.json (v3)")]
    end

    subgraph SYNC["Stage 1: Auto-Sync & Zero-Token Elimination (mimi auto-sync)"]
        EXT["extract/extractor.py<br/>51-table SQLite extraction + SHA-256 delta"]
        MAT["workpack/materialize.py<br/>Canonical v3 reserved name materialization"]
        GIMP["extract/global_masterdb.py<br/>PK + sibling propagation + JP revamp drift skip"]
        SSYNC["skill/state.py + metadata.py<br/>20-slot popup assembly + verified constant folding"]
    end

    subgraph STATE["Local Workspace State (Disposable / Reconstructible)"]
        MDB[("data/mimi.db<br/>SQLite SCHEMA_VERSION=2<br/>entries · translations · workpacks · runs")]
        SJSON[("data/skill_effects/state.json<br/>Whole-popup skill groups · content_sha256 · status")]
    end

    subgraph DISPATCH["Stage 2: Unified Scheduling & Packing (mimi auto-start)"]
        SPL["workpack/splitter.py + skill/workflow.py<br/>Unit-cohesive delta packs (250–300 entries)"]
        MAN["ops/manifest.py<br/>Snapshot binding + privacy projection + v3 comment voices"]
        JOB["ops/agent_job.py / zip_bundle.py / github.py<br/>Isolated job dir + Turn-0 PROMPT.txt + dashboard HTML"]
    end

    subgraph WORKER["Stage 3: Worker Protocol v2 Loop (External AI / Agent)"]
        BATCH["worker.py batch<br/>Compact JSONL (60 ord / 14 skill · <=12KB · voice-scoped)"]
        LLM["AI Translator<br/>Translates slots 1..N into _out.json"]
        STEP["worker.py step<br/>Fused save + self-audit (glossary avoid / tags / .NET) + next"]
    end

    subgraph APPLY["Stage 4: Collect, Compile & Crash-Safe Apply (mimi auto-collect-apply)"]
        COL["ops/collector.py + workpack/importer.py<br/>7-gate validation + partial-pack recovery"]
        COMP["skill/compiler.py + dotnet.py<br/>r:'^...$'= compilation + single-process .NET Regex check"]
        EXP["xuat/ownership.py + exporter.py + archiver.py<br/>newline_strip + Global-only comments + write-ahead 2-hash apply"]
    end

    subgraph OUT["Managed Game Output (Exclusive Mimi Write Scope)"]
        XOUT["PriconneRe-TL/.../Text/0_MasterDB/<br/>Units/<Unit>.txt · Z_Shared.txt · Caravan/Talent/Abyss/etc."]
        UNDO["data/archive/<run_id>/<br/>Glossary-independent LIFO undo & crash recovery"]
    end

    KDB --> EXT & SSYNC
    GLOSS --> MAT & GIMP & MAN & COL
    GDB --> GIMP
    AJDB --> GIMP

    EXT --> MDB
    MAT --> MDB
    GIMP --> MDB
    SSYNC --> SJSON

    MDB --> SPL
    SJSON --> SPL
    SPL --> MAN --> JOB
    JOB --> BATCH --> LLM --> STEP
    STEP -- "Next window / retry on audit fail" --> BATCH
    STEP -- "Ready for collection" --> COL

    COL --> MDB & SJSON
    MDB & SJSON --> COMP --> EXP
    EXP --> XOUT
    EXP --> UNDO
```

---

## 2. Stage-by-Stage Pipework Detail

### Stage 1 — Auto-Sync, Delta Detection & Zero-Token Elimination
Triggered automatically when launching `mimi.bat` or running `mimi auto-sync` (`src/mimi/ops/auto_flow.py`):

```text
master_cdb_derived.db (RO)
  │
  ├─► [1A] SHA-256 fingerprint check (warm cache skips unchanged DB in <1s)
  │
  ├─► [1B] Ordinary Text Extraction (src/mimi/extract/extractor.py)
  │         • Reads all 51 tables / 87 fields defined in config/extraction_schema.json
  │         • Links primary_unit_id & entry_unit_links (src/mimi/extract/relations.py)
  │         • Computes source_sha256 per Primary Key:
  │             - New PK            ──► status = UNTRANSLATED
  │             - Unchanged PK      ──► keep existing REVIEWED / APPROVED / GLOBAL
  │             - Changed JP text   ──► downgrade to STALE (preserves prior_en)
  │             - Disappeared PK    ──► presence_status = REMOVED (never hard-deleted)
  │         • Ignores unmanaged manual PriconneRe-TL files (zero seed / zero legacy scan)
  │
  ├─► [1C] Canonical v3 Name Materialization (src/mimi/workpack/materialize.py)
  │         • Fills unambiguous canonical character/entity names directly from glossary.json v3
  │         • Defers manual-review names cleanly without blocking export
  │
  ├─► [1D] Global MasterDB Import (src/mimi/extract/global_masterdb.py) [optional auto_import_on_sync]
  │         • Matches Live JP rows against Global 20230330 (redive_en_mask.db) by PK + sibling key_collapsed_sha
  │         • Semantic Revamp Drift Gate: compares Live JP vs Archive JP 20230220
  │             - Live JP != Archive JP ──► SKIP Global (row stays STALE/UNTRANSLATED for AI)
  │             - Live JP == Archive JP ──► ACCEPT Global (origin = global_masterdb)
  │         • Hard exclusions: character names (unit_data/unit_profile/unit_background/*_navi_comment/caravan_buddy.name),
  │           skill_data.description, skill_action.*, event_story_detail.title (default)
  │         • Lean import-then-swap for Crunchyroll spellings (e.g. Karyl -> Kyaru) with Global fallback
  │         • Applies newline_strip.rhs_fields normalization at import time
  │
  └─► [1E] Skill Effects State Sync (src/mimi/skill/state.py)
            • Validates 20-slot Kyouka MasterDB provenance (skill/provenance.py)
            • Rebuilds all playable unit skill popups & folds verified constants upstream (Stage 3 below)
            • Upgrades existing VERIFIED groups deterministically when safe (1-to-1 + .NET verified),
              otherwise downgrades changed skills to STALE with prior_en and marks vanished groups removed=True
```

**Cold-Reset Continuity:** If `data/mimi.db` or `data/skill_effects/state.json` is deleted while `0_MasterDB/` already exists on disk, Mimi can bootstrap unchanged progress strictly from `0_MasterDB/` (`// mimi:sk` stamps and managed headers)—never from unmanaged manual files outside `0_MasterDB/`.

---

### Stage 2 — Whole-Popup Skill Effects & Upstream Constant-Folding Pipework
Mimi never asks an LLM to write regexes. All regex synthesis, constant folding, collision separation, and `.NET` matching happen deterministically in Python + PowerShell/.NET:

```text
master_cdb_derived.db (unit_skill_data, skill_data, skill_action, rf_skill_data)
  │
  ├─► [2A] Provenance & Playable Inventory (skill/provenance.py, skill/inventory.py)
  │         • Verifies 20 action slots (action_1..20) + optional RF chains (cycle-checked)
  │         • Builds playable skill popups (2,452 READY_FOR_1B popups)
  │
  ├─► [2B] Dual-Form Popup Assembly (skill/assembly.py)
  │         • Mirrors verified CIL behavior of PriconneTLFixup.dll & PriconneSkillTLFixup.dll:
  │             - Joins multi-action clauses with zero delimiter (String.Concat)
  │             - Strips U+3000 fullwidth spaces
  │             - Tracks both initial lookup form and LF-stripped retry form
  │
  ├─► [2C] Metadata Extraction & Upstream Constant Folding (skill/metadata.py, skill/state.py)
  │         • Extracts cast_time, duration, radius, range, target, and action parameters
  │         • Folds empirically verified non-scaling {0} constants into literal integers BEFORE grouping:
  │             - action_type 10 (v3 == 0 -> v2)
  │             - action_type 16, 38, 72, 96 (v2 == 0 -> v1)
  │             - Guard: positive integers only (_verified_positive_int); excludes decimals (e.g. Miyako 30.1)
  │         • Slot-Precise Overlap Guard:
  │             - Unfolds a constant slot back to dynamic {0} ONLY if another popup shares the same
  │               skeleton with a dynamic value at that exact slot
  │         • Result: splits false shared collisions back into individual Units/<Unit>.txt so each
  │           character preserves its own datamined cast_time / duration / radius
  │
  ├─► [2D] Global Collision Indexing & Union-Find Grouping (skill/collisions.py, skill/state.py)
  │         • Groups identical normalized templates into single-unit (Units/<Unit>.txt) vs
  │           multi-unit shared (Z_Shared.txt) groups (1,372 active groups, 0 corpus-wide overlaps)
  │         • Computes group_content_sha256 covering JP template + datamined metadata
  │
  └─► [2E] Compilation & Offline .NET Verification (skill/compiler.py, skill/dotnet.py)
            • Translators work on flat placeholders {1}, {2}, ... with full DB metadata provided
            • Compiler emits standard XUAT rules:
                r:"^<escaped JP with (\d+) captures>$"=<unquoted EN with $1..$N>
            • Single-process PowerShell/.NET runner (Base64 UTF-8, sentinel かな►％, 250ms timeout)
              verifies Regex.Match + Match.Result parity on synthetic concrete inputs before acceptance
```

---

### Stage 3 — Unified Scheduling, Privacy Projection & Worker Protocol v2 Pipework
Designed to minimize both **wire tokens** (JSONL + flat map) and **multi-turn overhead** (Turn-0 self-contained prompt + fused `step`):

```text
Delta Queue (mimi.db ordinary pending + skill_effects/state.json PENDING/STALE)
  │
  ├─► [3A] Unit-Cohesive Scheduling (ops/auto_flow.py, workpack/splitter.py, skill/workflow.py)
  │         • Automatic session target: ~250–300 entries (~3–5 characters) with unit-boundary soft_entry_limit
  │         • Combines a character's ordinary packs AND skill_effects packs inside the same unified dispatch
  │         • Explicit --unit <id1,id2,...> overrides default scheduling cleanly
  │         • Pack-level bindings: 64-hex binding_sha256 + immutable generation (g0001, g0002, ...)
  │
  ├─► [3B] Manifest Verification & Canonical v3 Comment Voices (ops/manifest.py)
  │         • Re-verifies snapshot binding, DB SHA-256, glossary SHA-256, and zero target drift
  │         • Privacy projection strips private DB internals & sibling English from worker packets
  │         • Agent-mode canonical v3 character_voices resolution (fail-closed):
  │             - Active only when mode == "agent", profile == "v3-safe-external-1",
  │               and resolved_glossary_path == <priconne_tl_root>/docs/glossary/glossary.json
  │             - Unique owner check across db_ref.base_unit_id + db_ref.unit_ids (dual claims -> disabled)
  │             - Reciprocal voice_id <-> entity_id + exclude_unit_ids checked on BOTH
  │               primary_unit_id AND raw context_json.unit_id (owners.get(raw) == entry["id"])
  │             - Marks ONLY unit_comments.description & room_unit_comments.description as voice=true
  │
  └─► [3C] Isolated Job Directory & Worker Protocol v2 Loop (ops/agent_job.py, ops/protocol.py)
            │
            │  Job Dir (e.g. D:\Mimi\jobs\<run_id>\w01\):
            │    ├── PROMPT.txt           (Self-contained Turn-0 instructions; zero README read needed)
            │    ├── worker.py            (Standalone stdlib worker CLI; --dispatch-id guarded)
            │    ├── packets/             (Frozen projected packets)
            │    ├── results/             (Per-pack/entry checkpoints + .worker.counts.json)
            │    └── _out.json            (Worker writes numbered answers here)
            │
            ▼
       ┌─► Turn 1: `py -3.12 worker.py batch`
       │     Emits Compact JSON Lines (<= 12,000 UTF-8 bytes):
       │       ["batch", "<token>", "<type>", <count>, <counts_summary>]
       │       ["speaker", {"name":..., "calls_yuuki":..., "tone":..., "tl_guidance":...}]  (only if voice=true rows exist)
       │       ["glossary", [...]]  (sliced to active entries in this window)
       │       ["section", "<unit/cat>", {"table":..., "field":..., "strip_nl":..., "voice":...}]
       │       [1, "<JP text>", {<only non-default overrides>}]
       │       ...
       │     Window caps:
       │       • Ordinary:      <= 60 entries, <= 3,500 JP chars, <= 12 KB wire bytes
       │       • Skill Effects: <= 14 entries (absorbs tail <= 2 in 1 window), <= 12 KB wire bytes
       │
       │   Worker writes `_out.json`:
       │       {"batch": "<token>", "t": {"1": "<EN>", "2": "<EN>"}, "hold": {"3": "<reason>"}}
       │
       │   Turn 2+: `py -3.12 worker.py step _out.json` (Fused Save + Audit + Next Window)
       │     1. Job hygiene check: rejects stray .py/.ps1/.bat scripts in job root
       │     2. Crash-idempotent pending_batch tracking in .worker.counts.json
       │     3. Built-in self-audit:
       │          • Slot completeness, placeholder parity, tag nesting, JP/dummy/TL-note leaks
       │          • Glossary v3 enforce="error" avoid rules (active on both ordinary & skill turns)
       │          • Duplicate collapse guard & newline_strip alignment
       │          • Live .NET Regex.Match / Match.Result check for skill_effects turns
       │     4. On audit failure ──► rejects with exact slot errors (no partial corruption; worker fixes `_out.json`)
       │     5. On audit pass    ──► saves checkpoints atomically and immediately streams the NEXT batch JSONL
       └───── (loops until "Ready for collection", then Agent runs `mimi.bat auto-collect-apply`)
```

---

### Stage 4 — Collection, Combined XUAT Export & Crash-Safe Undo Pipework
Triggered via `mimi.bat` Option 2 or `mimi auto-collect-apply` (`src/mimi/ops/collector.py`, `src/mimi/xuat/exporter.py`, `src/mimi/xuat/archiver.py`):

```text
Worker results/ checkpoints
  │
  ├─► [4A] Collect & Import (ops/collector.py, workpack/importer.py, skill/workflow.py)
  │         • Re-verifies binding digests & 7-gate quality rules (validator.py, rhs_scanner.py)
  │         • Supports partial-pack recovery (valid packs committed; failed/held items remain pending)
  │         • Commits ordinary translations into data/mimi.db & skill answers into data/skill_effects/state.json
  │         • Hard collection failure exits non-zero (exit 5) without proceeding to export
  │
  ├─► [4B] Ownership Routing & Deduplication (xuat/ownership.py, xuat/exporter.py)
  │         • Single-unit ordinary + single-unit Skill Effects ──► 0_MasterDB/Units/<Unit>_<unit_id>.txt
  │         • Multi-unit / cross-table shared text + shared Skill Effects ──► 0_MasterDB/Z_Shared.txt
  │         • System / catalog tables ──► 0_MasterDB/<Category>.txt
  │           (Caravan.txt incl. caravan_buddy, Talent.txt, Abyss.txt, Enemies.txt, Equipment.txt,
  │            Items.txt, Furniture.txt, Quests.txt, Missions.txt, Emblems.txt, Tips.txt, Stories.txt, etc.)
  │         • Suppresses sparse name-only unit files (units with only materialized names do not spawn empty files)
  │
  ├─► [4C] Formatting, newline_strip & Global-Only Attribution (xuat/codec.py, xuat/exporter.py)
  │         • Escapes raw tabs (\t) and control characters safely (zero stray left indentation)
  │         • Applies config newline_strip independently:
  │             - lhs_fields (default []): strips \n from JP key
  │             - rhs_fields (default [unit_data.comment, room_unit_comments.description]):
  │               collapses \n to spaces for clean game word-wrap
  │         • Global-only attribution comments:
  │             - Orders non-Global entries first in each section, followed by one full-line
  │               `// (global_master.db_20230330)` header before Global entries
  │             - Zero `// (mimi)`, `// (human)`, or `// (glossary_v3)` tags; zero inline `//`
  │         • Emits `// mimi:sk=<group_id>:<digest>` stamps above compiled skill regexes for cold bootstrap
  │
  └─► [4D] Write-Ahead Apply, Drift Guard & LIFO Undo (xuat/archiver.py)
            • Pre-apply drift guard distinguishes missing vs. manually modified files in 0_MasterDB/
              (use `--reconcile-missing` when managed files were deleted on disk)
            • Writes 2-hash write-ahead manifest to data/archive/<run_id>/ BEFORE mutating 0_MasterDB/
            • Never touches files outside 0_MasterDB/ (retire_duplicates="none" in auto-flow)
            • Crash recovery: `mimi undo --recover` (deterministic 2-hash rollback, exit 5 recovery)
            • Rollback: `mimi undo --latest` (100% glossary-independent LIFO restore)
```

---

## 3. Live-Service Patch Delta Pipework (Future-Proofing)

When Cygames ships a game update (`6★` ascension, new Unique Equipment, new unit, or skill balance revamp):

| Game Update Event | Ordinary DB (`data/mimi.db`) | Global Importer (`20230330` + `20230220`) | Skill Effects (`state.json`) | AI Token Cost |
| :--- | :--- | :--- | :--- | :--- |
| **Unchanged old character** | `source_sha256` matches -> skipped | Preserved as `global_masterdb` | `group_id` + `group_content_sha256` match -> skipped | **0 tokens** |
| **Brand new character / table row** | Inserted as `UNTRANSLATED` | Not in `20230330` -> skipped | New `group_id` inserted as `PENDING` | **Only new rows** |
| **Revamped old text (e.g., `unit_data.comment` or boss mechanic)** | `source_sha256` changed -> `STALE` (+ `prior_en`) | Live JP != Archive JP `20230220` -> **drift-skipped** (never overwritten with stale 2023 EN) | — | **Only changed rows** |
| **Skill balance patch (metadata only, e.g., duration/cast time)** | — | Excluded from Global | Same `group_id`, new `group_content_sha256` -> `STALE` (+ `prior_en`) | **Only changed skill** |
| **Skill revamp (JP wording or folded constant changed)** | — | Excluded from Global | Old `group_id` marked `removed=True` (pruned from `.txt`); new `group_id` enters as `STALE` (+ `prior_en`) | **Only revamped skill** |
