# Leave-it-to-Mimi — End-to-End Pipework & Dataflow Architecture

> **Baseline:** `ImaterialC/Leave-it-to-Mimi` `main` (PR 0.5–PR 6B complete @ `233ee382` + hygiene/CI/docs sync)  
> **Companion Reference:** [`docs/ledger/SYSTEM_LEDGER.md`](ledger/SYSTEM_LEDGER.md) · [`docs/ledger/PLUGINS_AND_SKILL_HOOKS.md`](ledger/PLUGINS_AND_SKILL_HOOKS.md)

This document traces the exact end-to-end **pipework** (read-only inputs, workspace state stores, zero-token elimination stages, script-owned Skill Effects assembly, lean worker protocol, verification gates, and crash-safe output sinks) from Kyouka's MasterDB to live Kevga `XUnity.AutoTranslator` (XUAT `5.6.1.0`) files.

---

## 1. Macro System Pipework (End-to-End)

```mermaid
flowchart TB
    subgraph RO["Read-Only External Inputs (Never Modified by Mimi)"]
        KDB[("Kyouka master_cdb_derived.db<br/>Up to 380 tables · 345 curated · 490 fields")]
        GDB[("Global MasterDB 20230330<br/>redive_en_mask.db")]
        AJDB[("Archive JP DB 20230220<br/>redive_jp_mask10025900_CB36.db")]
        GLOSS[("PriconneRe-TL<br/>docs/glossary/ (Glossary v4 · 9 domains)")]
    end

    subgraph SYNC["Stage 1: Auto-Sync & Zero-Token Elimination (mimi auto-sync)"]
        EXT["extract/extractor.py<br/>345-table SQLite extraction + Kyouka v3 provenance"]
        MAT["workpack/materialize.py + deterministic_rules.py<br/>v4 unit/Shadow names + 20,700+ O(1) deterministic literals"]
        GIMP["extract/global_masterdb.py<br/>PK + sibling propagation + revamp drift & quality v8 filter"]
        SSYNC["skill/state.py + metadata.py<br/>20-slot popup assembly + constant folding + 0-LLM balance refresh"]
    end

    subgraph STATE["Local Workspace State (Disposable / Reconstructible)"]
        MDB[("data/mimi.db<br/>SQLite SCHEMA_VERSION=2<br/>entries · translations · workpacks · runs")]
        SJSON[("data/skill_effects/state.json<br/>legacy_whole & clause_v1 · jp_text_sha256 / facts_sha256")]
        GV4[("data/glossary_v4/<br/>Staged LKG cache + resolved units")]
    end

    subgraph DISPATCH["Stage 2: Bounded Scheduling & Projection (mimi auto-start)"]
        SPL["workpack/splitter.py + skill/workflow.py<br/>Per-type Agent budgets (1,000-1,200 ord / 180-200 skill)"]
        MAN["ops/manifest.py + glossary/auto_swap.py<br/>Snapshot binding + [[1]] masking + conflict-free swap_avoids"]
        JOB["ops/agent_job.py / zip_bundle.py / github.py<br/>Isolated job dir + PROMPT.txt + protected w01/AGENTS.md"]
    end

    subgraph WORKER["Stage 3: Lean Worker Protocol Loop (External AI / Agent)"]
        BATCH["worker.py batch<br/>Compact JSONL (<=9 KB · tok gender tags · clauses_v2 JP only)"]
        LLM["AI Translator<br/>Translates prose & skill clauses into _out.txt (@batch/@1/@2.1/@end)"]
        STEP["worker.py step _out.txt<br/>auto_swap + scoped normalizer + assemble_popup_v2 + .NET check + auto-unlink"]
    end

    subgraph APPLY["Stage 4: Collect, Format, Compile & Crash-Safe Apply (mimi auto-collect-apply)"]
        COL["ops/collector.py + workpack/importer.py<br/>7-gate validation + BossDesc Rev 4 format + clause_en persistence"]
        COMP["skill/compiler.py + xuat/patterns.py + skill/dotnet.py<br/>r:'^...$'= skills + non-skill template_regex + offline .NET check"]
        EXP["xuat/ownership.py + exporter.py + archiver.py<br/>【スキル{0}】 expansion + newline_strip + write-ahead 2-hash apply"]
    end

    subgraph OUT["Managed Game Output (Exclusive Mimi Write Scope)"]
        XOUT["PriconneRe-TL/.../Text/0_MasterDB/<br/>Units/<Unit>.txt · Z_Shared.txt · Enemies/Equipment/DawnLabyrinth/etc."]
        UNDO["data/archive/<run_id>/<br/>Glossary-independent LIFO undo & crash recovery"]
    end

    KDB --> EXT & SSYNC
    GLOSS --> GV4 --> MAT & GIMP & MAN & COL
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
    STEP -- "Next window / exact-slot retry" --> BATCH
    STEP -- "Ready for collection" --> COL

    COL --> MDB & SJSON
    MDB & SJSON --> COMP --> EXP
    EXP --> XOUT
    EXP --> UNDO
```

---

## 2. Stage-by-Stage Pipework Detail

### Stage 1 — Auto-Sync, Delta Detection & Zero-Token Elimination
Triggered automatically via `mimi.bat` or `mimi auto-sync` (`src/mimi/ops/auto_flow.py`):

```text
master_cdb_derived.db (RO)
  │
  ├─► [1A] Kyouka v3 Provenance & SHA-256 Check (skill/provenance.py, extract/readonly.py)
  │         • Validates adapter_schema_version (2 or 3) and optional-table preservation status
  │         • Warm cache skips unchanged DB + unchanged schema + unchanged glossary in <1s
  │
  ├─► [1B] Ordinary Text Extraction (extract/extractor.py, extract/relations.py)
  │         • Reads up to 345 tables / 490 fields declared in config/extraction_schema.json (schema_version=3)
  │         • Supports composite and string PKs; quarantines single-char quiz choices (exclude_single_char_jp)
  │         • Table-scoped PRESERVE_LAST_KNOWN protects optional tables omitted on partial DB builds
  │         • Computes source_sha256 per PK:
  │             - New PK            ──► status = UNTRANSLATED
  │             - Unchanged PK      ──► keep existing REVIEWED / APPROVED / GLOBAL
  │             - Changed JP text   ──► downgrade to STALE (preserves prior_en)
  │             - Disappeared PK    ──► presence_status = REMOVED (never hard-deleted)
  │         • Never reads or seeds unmanaged manual PriconneRe-TL files
  │
  ├─► [1C] Canonical v4 Name, Shadow & Deterministic Literal Materialization (workpack/materialize.py, deterministic_rules.py)
  │         • Materializes Glossary v4 unit names + Shadow names (<Unit> Shadow)
  │         • Materializes 20,700+ repetitive whole-string patterns as O(1) REVIEWED literals (0 AI tokens)
  │
  ├─► [1D] Global MasterDB Import (extract/global_masterdb.py) [optional auto_import_on_sync]
  │         • Matches Live JP rows against Global 20230330 by PK + global_column aliases + key_collapsed_sha siblings
  │         • Semantic Revamp Drift Gate compares Live JP vs Archive JP 20230220
  │         • Quality Filter v8 skips confirmed Global defects (12h/UTC times, bald navi popups, crushed ellipses,
  │           question-mark placeholders, exclude_entries) and normalizes JP-gated variants ((Deremas)/(Christmas)/(Ooedo))
  │         • Applies BossDesc Rev 4 formatting (boss_desc.py) and rhs_fields newline_strip atomically by key group
  │
  └─► [1E] Skill Effects State Sync (skill/state.py, skill/metadata.py)
            • Validates 20-slot Kyouka MasterDB provenance + folds verified constant integers upstream
            • Preserves VERIFIED legacy_whole entries untouched (0 double-injection)
            • Auto-refreshes VERIFIED clause_v1 entries when jp_text_sha256 is unchanged and only facts_sha256
              changed (balance patches): re-assembles via assemble_popup_v2 -> recompiles -> .NET verifies -> 0 LLM tokens!
```

**Cold-Reset Continuity:** If `data/mimi.db` or `data/skill_effects/state.json` is deleted while `0_MasterDB/` exists on disk, Mimi bootstraps unchanged progress strictly from verified Mimi-header files inside `0_MasterDB/` (`// mimi:sk=` and `// mimi:tr=` stamps).

---

### Stage 2 — Script-Owned Skill Effects (`clauses_v2`) & Constant-Folding Pipework
Mimi never asks an LLM to write regexes **or** to transcribe datamined cast times, durations, radii, ranges, or bullets:

```text
master_cdb_derived.db (unit_skill_data, skill_data, skill_action, rf_skill_data)
  │
  ├─► [2A] Playable Inventory & Dual-Form Assembly (skill/inventory.py, skill/assembly.py)
  │         • Reads 20 action slots + cycle-checked RF chains (~2,467 READY_FOR_1B popups / 1,385 groups)
  │         • Mirrors PriconneTLFixup.dll & PriconneSkillTLFixup.dll (zero-delimiter concat, U+3000 strip, retry form)
  │
  ├─► [2B] Verified Metadata Extraction & Upstream Constant Folding (skill/metadata.py, skill/state.py)
  │         • Folds verified zero-scale positive integer constants (action_type 10, 16, 38, 72, 96) with slot-precise overlap guard
  │         • Extracts 34 action_type DURATIONs, 5 field RADIUSes, strict AoE target_range (0 < range < 2160, tcount > 1)
  │         • Suppresses at=35 consume actions & >=180s mark sentinels while keeping timed marks & non-35 180s buffs
  │         • Aligns shared-owner visible clauses by ordinal index (0..M-1), fixing shifted hidden slots; fails closed on
  │           missing slots or action_type disagreements into structured disputes
  │         • Computes split fingerprints: jp_text_sha256 (translation identity) vs facts_sha256 (metadata identity)
  │
  ├─► [2C] Pure-Stdlib Deterministic Assembly (ops/protocol.py, re-exported by skill/assembly.py)
  │         • Translator receives clean ordered JP clauses only (ZERO cast/act/desc/omitted_disputed JSON on wire; -49.9% bytes)
  │         • Translator replies per clause (@1.1, @1.2, ...) in neutral third-person English preserving {1}..{K}
  │         • assemble_popup_v2() deterministically prepends Cast time: Xs., formats structural conditional headers (no ►,
  │           no datamine tags), prefixes effect lines with ► , and appends (duration, radius, range) before trailing period
  │           (honoring inspect_jp_duration() to distinguish X秒間 from 毎秒/X秒後/battle-clock conditions)
  │
  └─► [2D] Compilation & Offline .NET Verification (skill/compiler.py, skill/dotnet.py)
            • Emits standard r:"^<escaped JP with (\d+) captures>$"=<unquoted EN with $1..$N>
            • Single-process PowerShell/.NET runner (Base64 UTF-8, sentinel かな►％, 250 ms timeout) verifies exact parity
```

---

### Stage 3 — Bounded Dispatch, Glossary v4 Offload & Lean Worker Protocol
Designed to keep translator cognitive load minimal, avoid 18x context-compaction drift, and eliminate JSON escaping failures:

```text
Delta Queue (mimi.db ordinary pending + skill_effects/state.json PENDING/STALE)
  │
  ├─► [3A] Bounded Per-Type Agent Budgets (ops/auto_flow.py, workpack/splitter.py)
  │         • Default Agent job ceilings: 1,000 soft / 1,200 hard ordinary entries, 180 mixed / 200 skill-only groups,
  │           120,000 JP chars / 2.5 MB packet bytes (override with --unlimited or --max-packs)
  │         • Interleaves unit skill cohorts after each character cohort; explicit --unit dispatches requested units
  │
  ├─► [3B] Glossary v4 Masking, Auto-Swap Projection & Speakers (glossary/, ops/manifest.py)
  │         • Masks unambiguous character/nickname/honorific spans to [[1]], [[2]] with (M)/(F)/(PL)/(IT) legend tags
  │         • Computes host-verified conflict-free swap_avoids (glossary/auto_swap.py) and prunes swapped avoids from wire
  │         • Emits full active speaker profiles (["speakers", ...]) + card/scene/time/sib_en context
  │
  └─► [3C] Isolated Job Dir & Lean Block Protocol (ops/agent_job.py, ops/protocol.py)
            │  Job Dir (e.g. D:\Mimi\jobs\<run_id>\w01\):
            │    ├── AGENTS.md            (Protected, hashed job-local rules; launch via `codex --cd "<job_dir>"`)
            │    ├── PROMPT.txt           (Lean Turn-0 prompt)
            │    ├── worker.py            (Standalone stdlib CLI; zero mimi.* imports)
            │    ├── packs/               (Frozen projected packets + disk-only compile_meta)
            │    ├── results/             (Atomic per-entry checkpoints + clause_en + .worker.counts.json)
            │    └── _out.txt             (Auto-unlinked on successful step; kept on exit 5 for 1-slot edit)
            ▼
       ┌─► Turn 1: `py -3.12 worker.py batch` (Compact JSONL <= 9,000 wire bytes + compaction-proof ["rule", ...])
       │   Worker writes `_out.txt` (`@batch <hex>` / `@1` / `@2.1` / `@hold 3` / `@end`; JSON also supported)
       │   Turn 2+: `py -3.12 worker.py step _out.txt`
       │     • Decodes utf-8-sig, normalizes CRLF/CR -> LF, merges @N.K via assemble_popup_v2 before slot validation
       │     • Applies single-pass JP-gated glossary auto_swap + scoped mechanical normalizer (bg_name, self's, seconds)
       │     • Self-audits slots, exact per-slot token errors, placeholders, tags, JP/dummy/TL-note leaks, .NET skills
       │     • On failure: preserves _out.txt with up to 15 exact-slot diagnostics (zero partial writes)
       │     • On pass: commits atomic checkpoints, auto-unlinks _out.txt, streams NEXT batch + wire_kb advisory
       └───── (continues past mid-job holds until rem=0, then runs `mimi.bat auto-collect-apply --dispatch-id <run>`)
```

---

### Stage 4 — Collection, Combined XUAT Export & Crash-Safe Undo Pipework
Triggered via `mimi.bat` Option 2 or `mimi auto-collect-apply`:

1. **Collect & Persist (`ops/collector.py`, `workpack/importer.py`, `skill/workflow.py`):** Verifies frozen input digests (including `AGENTS.md`), runs 7-Gate validation + group-atomic BossDesc Rev 4 formatting (`format_boss_description_en()`), persists ordinary rows into `mimi.db` and verified `(en_text, clause_en, assembly_mode="clause_v1")` into `state.json`, then runs a post-collect `materialize_literals()` sweep.
2. **Ownership & Compilation (`xuat/ownership.py`, `xuat/patterns.py`, `xuat/exporter.py`):**
   - Routes unit-owned literals + skill rules into `0_MasterDB/Units/<Unit>_<id>.txt`, shared items into `0_MasterDB/Z_Shared.txt`, and domain tables into dedicated `<Category>.txt` files (including enemy-only `skill_data` -> `Enemies.txt`).
   - Expands enemy `【スキル{0}】` -> `１..４` as `O(1)` literals (`BOSS_DESC_NEWLINE_PROTECTED_FIELDS` protected from `newline_strip`).
   - Compiles non-skill `{0}`/`{1}` runtime templates into specificity-ordered `r:`/`sr:` rules stamped with `// mimi:tr=`.
   - Emits full-line `// (global_master.db_20230330)` headers ONLY for Global entries (ordered after non-Global entries).
3. **Write-Ahead Apply & LIFO Undo (`xuat/archiver.py`):** Pre-apply drift guard distinguishes missing vs. manually edited managed files (`--reconcile-missing` recreates missing files while still blocking overwrite of manual edits), writes 2-hash manifest to `data/archive/<run_id>/`, and supports glossary-independent `mimi undo --latest` / `mimi undo --recover`.

---

## 3. Live-Service Patch Delta Pipework

| Game Update Event | Ordinary DB (`data/mimi.db`) | Global Importer (`20230330` + `20230220`) | Skill Effects (`state.json`) | AI Token Cost |
| :--- | :--- | :--- | :--- | :--- |
| **Unchanged row/character** | `source_sha256` matches -> skipped | Preserved as `global_masterdb` | `group_id` + hash match -> skipped | **0 tokens** |
| **New repetitive row (Shard/Blueprint/Mission/Shadow/etc.)** | Materialized deterministically by `deterministic_rules.py` | Skipped where materialized/excluded | — | **0 tokens** |
| **Brand new character / unique text** | Inserted as `UNTRANSLATED` | Not in `20230330` -> skipped | New `group_id` enters as `PENDING` (`clauses_v2`) | **Only new rows** |
| **Revamped old ordinary text** | `source_sha256` changed -> `STALE` (+ `prior_en`) | Live JP != Archive JP `20230220` -> **drift-skipped** | — | **Only changed rows** |
| **Skill balance patch (cast time / duration / radius / range only)** | — | Excluded from Global | `clause_v1`: `jp_text_sha256` unchanged -> auto re-assembled & `.NET` verified (`VERIFIED`)! *(Legacy `legacy_whole` -> `STALE`.)* | **0 tokens** (`clause_v1`) |
| **Skill revamp (JP wording or folded constant changed)** | — | Excluded from Global | Old `group_id` marked `removed=True`; new `group_id` enters as `STALE` (+ sanitized `prior_en`) | **Only revamped skill** |
