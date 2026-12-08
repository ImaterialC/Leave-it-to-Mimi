# Strategic Development Plan: Mimi Translation Toolkit (`Mimi-Translation-Kit`)

> [!IMPORTANT]
> **Planning Phase Document (Pre-Code Freeze):** No production code or repository files have been written yet. Review the architectural trade-offs and open sign-off questions in **Section 8** before authorizing Stage 1 implementation.

---

## 1. Executive Summary & Architectural Philosophy

### Core Architectural Thesis
Localization pipelines for live-service Japanese RPGs rarely fail during initial extraction—they fail six months later during routine patch maintenance when schema additions, silent runtime string collisions, broken color tags, and copy-paste fatigue overwhelm a solo maintainer.

**Mimi (`Mimi-Translation-Kit`)** is designed around four foundational engineering principles that eliminate those failure modes by construction:

1. **Two-Layer Identity Separation (DB Occurrences vs. Canonical XUAT Translation Units):**
   *Princess Connect! Re:Dive* stores ~100,000+ translatable field occurrences across dozens of relational tables, yet **XUnity.AutoTranslator (XUAT)** collapses every `.txt` file at runtime into a **single flat global dictionary keyed by exact Japanese string**. Mimi separates *where text lives in SQLite* (`source_occurrences`: `table + primary_key + column`) from *how text is translated and looked up at runtime* (`translation_units`: normalized SHA-256 of the exact XUAT Japanese key). This makes conflicting duplicate translations across files structurally impossible, deduplicates repetitive skill/mission phrasing so it is translated once, and preserves granular relational context per character.
2. **Deterministic Python Core, Zero-Trust AI Boundary:**
   Python 3.12 (stdlib-first, zero fragile web scrapers) owns 100% of SQLite relational traversal, schema anchor verification, ID generation, Delta diffing, XUAT escaping, tag/placeholder invariance checks, collision resolution, and file compilation. Web-based LLMs (Gemini Pro, ChatGPT, Qwen) act strictly as **stateless linguistic transforms** operating over compact, cryptographically bound JSON batch manifests (`30–80` items). Every AI response passes through a **7-Gate Deterministic Validator** before entering state; invalid items trigger automated 2–5 item micro-repair prompts rather than whole-batch rollbacks.
3. **Fail-Closed Read/Write Boundaries:**
   Upstream Master DB snapshots (`master_cdb_derived.db` / `master.db`) are opened via immutable read-only SQLite URIs with `PRAGMA query_only = ON`, bounded progress-handler timeouts, and pre/post file-fingerprint assertions. Internal state (`mimi_state.sqlite3`) uses ACID transactions with automatic pre-migration backups and append-only audit history; `REMOVED` game strings are retained indefinitely in archived translation memory (`active_ref_count = 0`) so returning seasonal events or Caravan rotations auto-restore with zero re-translation.
4. **Low-Friction Solo Operations at \$0 API Cost:**
   Maintaining patch parity across weekly/bi-weekly Cygames updates must take **minutes, not weekends**. Mimi automates clipboard staging (UTF-16LE Windows native clipboard without mojibake), dynamic substring-matched glossary injection (keeping prompt tokens lean), character-level diff hints for `CHANGED` skills, and deterministic canonical `.txt` routing so `PriconneRe-TL` Pull Requests contain clean, minimal diffs.

---

## 2. Proposed Repository Structure & Module Architecture

### Concrete Repository Layout
Designed as a modern `src/`-layout Python 3.12 package (`pyproject.toml`, strict typing via `mypy`/`pyright`, `ruff`, `pytest`), strictly separating public open-source code and synthetic fixtures from git-ignored local game data and state:

```text
Mimi-Translation-Kit/
├── pyproject.toml                     # Python >=3.12, minimal deps (pydantic/typer/rich optional; core stdlib sqlite3)
├── README.md
├── .gitignore                         # Strictly blocks *.db, *.cdb, *.sqlite3, workspace/, local_data/
├── configs/
│   ├── schema_anchors.toml            # Expected Master DB table/column specs & slot regexes (adapted from Kyouka)
│   ├── routing_rules.toml             # Canonical XUAT output path templates & UI length budgets per table.column
│   └── style_guide.md                 # Frozen Priconne American-English localization rules & magnitude lexicon
├── glossaries/                        # Versioned, public-safe terminology & romaji alias catalogs
│   ├── character_aliases.json         # unit_id / chara_id -> canonical EN name, kana, romaji, speech persona notes
│   ├── cygames_terms.json             # Buffs, debuffs, mechanics, guild names, landmarks
│   └── skill_magnitudes.json          # Deterministic mapping: 小->Small, 中->Moderate, 大->Large, 特大->Massive
├── src/
│   └── mimi/
│       ├── __init__.py
│       ├── cli.py                     # CLI entrypoint (`mimi ...`) + `--format json` Kyouka contract
│       ├── exit_codes.py              # Deterministic process exit codes (0, 2, 10, 11, 12, 20, 30)
│       ├── config.py                  # Fail-closed TOML/JSON config loader & workspace path resolver
│       ├── db/
│       │   ├── master_reader.py       # Immutable RO SQLite connection, query_only, timeout guard, sidecar check
│       │   ├── schema_probe.py        # PRAGMA table_info inspector, SHA-256 table anchor check, drift detector
│       │   └── state_store.py         # ACID State SQLite manager, migrations, pre-flight backup, JSONL snapshots
│       ├── extract/
│       │   ├── graph_resolver.py      # Relational traversal: Unit->Profile/Comments/Room/Skill->Action/RF
│       │   ├── story_meta.py          # Story titles, subtitles, summaries (non-bundle metadata)
│       │   └── catalog_tables.py      # Phase C3 tables: items, equip, UE1/UE2, EX equip, furniture, caravan, emblems, quests, missions
│       ├── delta/
│       │   └── engine.py              # Snapshot diffing (NEW, UNCHANGED, CHANGED, REMOVED) & fuzzy prev-version linker
│       ├── xuat/
│       │   ├── codec.py               # Exact XUAT C#-parity encoder/decoder (=, \, \n, \r, //) + round-trip prover
│       │   ├── token_guard.py         # Placeholder ({0}, %s, {{A}}), NGUI ([FFBB00], [-]), Unity (<color>) AST/multiset validator
│       │   ├── audit_importer.py      # PriconneRe-TL tree scanner, legacy regex quarantine, collision/anomaly auditor
│       │   └── compiler.py            # Canonical single-home file router & deterministic sorted XUAT .txt writer
│       ├── workflow/
│       │   ├── glossary_matcher.py    # Fast Aho-Corasick / trie substring matcher for batch-scoped glossary injection
│       │   ├── batch_builder.py       # 30-80 item batch grouping, prompt pack generator (Gemini / ChatGPT / Qwen)
│       │   ├── validator.py           # 7-Gate Deterministic Response Validator + micro-repair prompt generator
│       │   └── clipboard_win.py       # Zero-mojibake Windows UTF-16LE clipboard & watchfolder helper
│       └── security/
│           └── repo_guard.py          # Pre-commit / CI guard blocking binary assets, DBs, and raw JP dumps
├── tests/
│   ├── fixtures/
│   │   ├── synthetic_master.py        # Builds synthetic in-memory/temp Master DB matching exact Priconne relations
│   │   └── synthetic_xuat_tree.py     # Builds synthetic PriconneRe-TL folder trees with edge-case escapes & collisions
│   ├── test_ro_guardrails.py
│   ├── test_relational_graph.py
│   ├── test_delta_engine.py
│   ├── test_xuat_codec_and_collisions.py
│   └── test_batch_validator.py
└── workspace/                         # GIT-IGNORED local runtime directory
    ├── state/
    │   ├── mimi_state.sqlite3         # Single source of truth State DB
    │   ├── backups/                   # Automatic timestamped backups before ingest/sync
    │   └── exports/                   # Deterministic JSONL state snapshots for disaster recovery & audit
    ├── batches/                       # Active & archived AI prompt/response packs
    └── build_out/                     # Staging output tree mirroring PriconneRe-TL/Translation/...
```

### End-to-End Architecture & Data Flow

```mermaid
flowchart TD
    subgraph Upstream["Read-Only Inputs"]
        KDB["Kyouka Master DB (master_cdb_derived.db)"]
        PRTL["Existing PriconneRe-TL (.txt Tree)"]
        GLOSS["Versioned Glossaries & Style Guide"]
    end

    subgraph Core["Mimi Deterministic Python Core"]
        ROR["MasterReader (mode=ro&immutable=1)"]
        REL["Relational Graph & C3 Extractor"]
        AUD["XUAT Audit & Seed Importer"]
        DELTA["Delta Engine (NEW / CHANGED / UNCHANGED / REMOVED)"]
        STATE[("State DB (mimi_state.sqlite3) + JSONL Backup")]
        BATCH["Scoped Batch & Prompt Builder (30-80 items)"]
        VAL["7-Gate Deterministic Validator & Micro-Repair"]
        COMP["Canonical Router & Collision-Free XUAT Compiler"]
    end

    subgraph HIL["Zero-Budget Multi-AI Loop (Web UIs)"]
        GEM["1. Gemini Pro (Primary EN Draft)"]
        GPT["2. ChatGPT (Linguistic & Tone QA)"]
        QWEN["3. Qwen (Dispute / Edge-Case Tie-Breaker)"]
    end

    subgraph Output["Production Target"]
        OUT["Validated XUAT .txt Tree (GitHub PR -> PriconneRe-TL)"]
    end

    KDB --> ROR --> REL --> DELTA --> STATE
    PRTL --> AUD --> STATE
    GLOSS --> BATCH
    STATE --> BATCH
    BATCH -->|"01_translate.md"| GEM
    GEM -->|"JSON Array"| VAL
    VAL -->|"02_qa.md"| GPT
    GPT -->|"QA Verdicts JSON"| VAL
    VAL -->|"03_tiebreak.md (Disputes Only)"| QWEN
    QWEN -->|"Tie-Break JSON"| VAL
    VAL -->|"All 7 Gates Pass -> APPROVED"| STATE
    STATE -->|"Strictly APPROVED Units"| COMP --> OUT
```

### Proposed Module Summary (`[NEW]` Components)

- #### `[NEW]` `src/mimi/db/master_reader.py` & `schema_probe.py`
  Enforces immutable read-only SQLite URI construction (properly percent-encoding Windows drive paths and spaces), sets `PRAGMA query_only = ON`, attaches a `set_progress_handler` watchdog (aborting runaway queries exceeding step budget), verifies zero `-wal`/`-shm`/`-journal` sidecars before and after execution, and computes SHA-256 schema anchors per table against `configs/schema_anchors.toml`.
- #### `[NEW]` `src/mimi/extract/graph_resolver.py`, `story_meta.py`, & `catalog_tables.py`
  Performs strict foreign-key traversal (`unit_data` -> `unit_profile`, `unit_comments`, `room_unit_comments`, `unit_skill_data` -> `unit_skill_data_rf` -> `skill_data` -> `skill_action`, plus `chara_identity` / `story_data` / `story_detail` and Phase C3 non-story tables). Never slices numeric ID prefixes to guess ownership; builds an explicit ownership graph tracking multi-owner shared skills/actions.
- #### `[NEW]` `src/mimi/db/state_store.py` & `src/mimi/delta/engine.py`
  Manages the normalized two-layer State DB (`snapshots`, `source_occurrences`, `translation_units`, `unit_revisions`, `legacy_regex_quarantine`, `batches`, `batch_items`), pre-mutation atomic backups, deterministic JSONL export/restore, and patch-over-patch Delta computation.
- #### `[NEW]` `src/mimi/xuat/codec.py`, `token_guard.py`, `audit_importer.py`, & `compiler.py`
  Implements exact XUAT escape/unescape parity, placeholder/NGUI/Unity rich-text signature validation, `PriconneRe-TL` audit ingestion with conflict classification, and single-home canonical `.txt` emission.
- #### `[NEW]` `src/mimi/workflow/batch_builder.py`, `glossary_matcher.py`, `validator.py`, & `clipboard_win.py`
  Generates context-enriched 30–80 entry Markdown+JSON prompt packs, runs the 7-Gate Deterministic Validator, emits micro-repair prompts for partial failures, and handles UTF-16LE Windows clipboard I/O.

---

### CLI Contract & Kyouka Subprocess Integration Interface

Mimi is 100% standalone via `python -m mimi` (or installed console script `mimi`), while providing a strict machine-consumable contract for **Kyouka-Asset-Explorer-Beta**:

#### Core CLI Commands
```powershell
# 1. Sync a new read-only Master DB snapshot and compute Delta report
mimi sync --master-db "D:\Kyouka\out\master_cdb_derived.db" --snapshot-tag "2026-12-08_jp_v10402" [--format json] [--non-interactive]

# 2. Audit & optionally seed translation memory from local PriconneRe-TL checkout
mimi audit-tl --tl-root "D:\Repos\PriconneRe-TL" [--import-clean] [--report-out "workspace/reports/audit.json"]

# 3. Inspect coverage & Delta status by character, domain, or table
mimi status [--unit 105801] [--domain skills|profile|c3|story_meta] [--delta NEW,CHANGED] [--format json]

# 4. Generate 30-80 item translation / QA / repair batch packs
mimi batch export --unit 105801 [--size 60] [--clipboard]
mimi batch export --delta NEW,CHANGED --domain c3 [--size 60]
mimi batch ingest --batch-id BATCH-20261208-001 [--from-clipboard | --file resp.json]
mimi batch approve --batch-id BATCH-20261208-001 [--reviewer human]

# 5. Compile strictly APPROVED entries into PriconneRe-TL directory tree
mimi compile --out-dir "workspace/build_out" [--target-repo "D:\Repos\PriconneRe-TL"] [--dry-run] [--verify-roundtrip]
```

#### Kyouka Subprocess Contract Specification
When Kyouka downloads and materializes a new `master_cdb_derived.db`, it invokes Mimi via `subprocess.run`:

```python
# Upstream Kyouka invocation pattern (Windows Python 3.12)
cmd = [
    mimi_python_exe, "-m", "mimi", "sync",
    "--master-db", str(derived_db_path),
    "--snapshot-tag", coneshell_version_hash,
    "--state-dir", str(mimi_workspace_dir),
    "--format", "json",
    "--non-interactive",
]
```

- **Stream Discipline:** `stdout` emits **exclusively** one valid UTF-8 JSON document conforming to `mimi.sync_report.v1`. All progress bars/logs are suppressed or routed strictly to `stderr`. `sys.stdout.reconfigure(encoding="utf-8")` is enforced at startup so Windows `cp1252`/`cp932` codepages never raise `UnicodeEncodeError`.
- **Precondition Handshake:** Kyouka must finish closing and atomically renaming `master_cdb_derived.db` before spawning Mimi (required for SQLite `immutable=1` page safety).
- **JSON Output Payload (`mimi.sync_report.v1`):**
  ```json
  {
    "contract_version": "1.0",
    "status": "ok",
    "snapshot_tag": "2026-12-08_jp_v10402",
    "master_db_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "schema_drift_warnings": [],
    "occurrence_counts": {
      "total_active": 94812,
      "NEW": 142,
      "CHANGED": 19,
      "UNCHANGED": 94651,
      "REMOVED": 8
    },
    "translation_unit_counts": {
      "approved": 41205,
      "pending_translation": 98,
      "pending_qa": 14
    },
    "recommended_batches": 3
  }
  ```
- **Deterministic Exit Codes:**
  - `0`: Command succeeded cleanly.
  - `2`: Invalid CLI flags or missing config.
  - `10`: Master DB unreadable, failed read-only check, or sidecar/lock violation.
  - `11`: Blocking schema anchor mismatch (required primary key or foreign key column missing).
  - `20`: Validation or XUAT collision gate failure (during `ingest` / `compile`).
  - `30`: State DB integrity check failure (fail-closed lock engaged).

---

## 3. Data Model, State Machine & Delta Engine Design

### Architecture Choice: SQLite Primary + Deterministic JSONL Audit Snapshots

| Criterion | Pure JSONL Files | Pure SQLite Only | **Recommended: SQLite Primary + JSONL Snapshots** |
| :--- | :--- | :--- | :--- |
| **ACID Crash Safety** | Weak (partial file writes risk corruption) | Strong (`WAL` + atomic transactions) | **Strong** (`WAL` + pre-sync file backup) |
| **Relational Joins & Aggregations** | Slow in-memory full scans across 100k rows | Sub-50ms indexed SQL queries | **Sub-50ms indexed SQL queries** |
| **Global XUAT Collision Enforcement** | Manual dict rebuild on every operation | Enforced by `PRIMARY KEY (jp_xuat_key_sha256)` | **Enforced by SQLite PK constraint** |
| **Human Diffability & Disaster Recovery** | Native text diffs | Binary file (opaque to text diff) | **Best of both:** `mimi state export-jsonl` writes sorted, canonical line-per-unit `.jsonl` after every `sync` / `approve` |

> [!TIP]
> **Why SQLite Primary Wins:** Separating 100,000+ Master DB field occurrences from ~50,000 deduplicated XUAT strings requires many-to-one foreign-key joins, reference counting (`active_ref_count`), and multi-owner routing queries (`GROUP BY jp_key_sha256 HAVING COUNT(DISTINCT chara_id) > 1`). SQLite handles this natively with ACID constraints in `<100ms`, while periodic canonical JSONL exports provide plain-text recoverability without binary lock-in.

### Core State DB Schema (`mimi_state.sqlite3`)

```mermaid
erDiagram
    SNAPSHOTS ||--o{ SOURCE_OCCURRENCES : "captures"
    TRANSLATION_UNITS ||--o{ SOURCE_OCCURRENCES : "deduplicates via jp_key_sha256"
    TRANSLATION_UNITS ||--o{ UNIT_REVISIONS : "audit history"
    BATCHES ||--o{ BATCH_ITEMS : "packages 30-80 units"
    TRANSLATION_UNITS ||--o{ BATCH_ITEMS : "assigned to"

    SNAPSHOTS {
        int snapshot_id PK
        text snapshot_tag UK
        text master_db_sha256
        text ingested_at_utc
    }
    TRANSLATION_UNITS {
        text jp_key_sha256 PK "SHA-256 of exact jp_xuat_key"
        text jp_raw "Exact Master DB JP string"
        text jp_xuat_key "Escaped XUAT LHS key"
        text lifecycle_state "UNTRANSLATED..APPROVED..CONFLICT_HOLD"
        text approved_en_raw "Unescaped approved EN text"
        text approved_xuat_val "Escaped XUAT RHS value"
        text token_signature_json "Ordered tags & placeholders"
        int min_ui_char_budget "Tightest max_len across occurrences"
        int active_ref_count "0 when all occurrences REMOVED"
        text canonical_out_relpath "Single deterministic .txt target"
    }
    SOURCE_OCCURRENCES {
        text entry_id PK "source_table:record_pk:field_path"
        text source_table
        text record_pk
        text field_path
        text jp_key_sha256 FK
        text prev_jp_key_sha256 "Populated when delta_state=CHANGED"
        text owner_scope "CHARACTER | SHARED_SKILL | C3_CATALOG | STORY_META"
        int chara_id "Nullable canonical character ID"
        int unit_id "Nullable specific unit variant ID"
        text delta_state "NEW | UNCHANGED | CHANGED | REMOVED"
        int last_seen_snapshot_id FK
    }
    UNIT_REVISIONS {
        int revision_id PK
        text jp_key_sha256 FK
        text prev_state
        text new_state
        text candidate_en
        text actor "seed_import | gemini_pro | chatgpt_qa | qwen_tb | human"
        text notes
        text created_at_utc
    }
    BATCHES {
        text batch_id PK
        text scope_label
        text stage "TRANSLATE | QA | TIEBREAK | COMPLETED"
        text created_at_utc
    }
    BATCH_ITEMS {
        text batch_id PK,FK
        text short_uid PK "8-char batch-bound token e.g. u_8f3a1c"
        text jp_key_sha256 FK
        text prev_approved_en_hint "Diff hint if CHANGED"
        text draft_en
        text qa_verdict
        text validation_errors_json
    }
```

### Entry Lifecycle State Machine (`translation_units.lifecycle_state`)

```mermaid
stateDiagram-v2
    [*] --> UNTRANSLATED : New JP string extracted from Master DB
    [*] --> SEEDED_UNVERIFIED : Imported from PriconneRe-TL (passes codec + tags)
    [*] --> CONFLICT_HOLD : PriconneRe-TL has >=2 conflicting EN values for same JP key

    SEEDED_UNVERIFIED --> APPROVED : Passes deterministic lint + human/batch sign-off
    CONFLICT_HOLD --> UNTRANSLATED : Discard legacy conflict
    CONFLICT_HOLD --> APPROVED : Canonical EN winner selected & validated

    UNTRANSLATED --> IN_BATCH : Exported in 30-80 item batch pack
    IN_BATCH --> DRAFT_VALIDATED : Gemini JSON passes all 7 deterministic gates
    IN_BATCH --> NEEDS_REPAIR : Partial failure -> 2-5 item micro-repair prompt
    NEEDS_REPAIR --> DRAFT_VALIDATED : Repair response passes 7 gates

    DRAFT_VALIDATED --> QA_PASSED : ChatGPT QA verdict = PASS (or EDIT passing 7 gates)
    DRAFT_VALIDATED --> ESCALATED : ChatGPT QA verdict = ESCALATE / ambiguity
    ESCALATED --> QA_PASSED : Qwen tie-break + 7 gates pass

    QA_PASSED --> APPROVED : Human batch sign-off (mimi batch approve)
    APPROVED --> ARCHIVED_MEMORY : All source_occurrences become REMOVED (active_ref_count = 0)
    ARCHIVED_MEMORY --> APPROVED : Identical JP string re-appears in future game patch!
```

### Exact Delta Diffing Behavior Across Game Updates

When `mimi sync --master-db <new_db>` runs against snapshot $S_{n}$ (comparing against prior snapshot $S_{n-1}$):

1. **Relational Extraction Pass:** Extracts every active `(entry_id, jp_raw, owner_scope, chara_id, unit_id, ui_budget)` tuple from $S_n$, where `entry_id = f"{source_table}:{record_pk}:{field_path}"` (e.g., `skill_data:1058001:description` or `unit_comments:105801003:description`).
2. **Occurrence-Level Classification (`source_occurrences.delta_state`):**
   - **`UNCHANGED`**: `entry_id` existed in $S_{n-1}$ (active) and `curr.jp_key_sha256 == prev.jp_key_sha256`. Zero translation action required.
   - **`NEW`**: `entry_id` was never seen before (or was previously `REMOVED` and re-added).
     - *Translation Memory Fast-Path:* Mimi checks if `curr.jp_key_sha256` **already exists** in `translation_units`! If an identical JP string is already `APPROVED` (e.g., standard mission text or returning Caravan dish, or `ARCHIVED_MEMORY` reactivated), `active_ref_count` increments and **zero re-translation is needed** (unless the new occurrence tightens `min_ui_char_budget` below `len(approved_en_raw)`, which flags `BUDGET_REVIEW`).
   - **`CHANGED`**: `entry_id` existed in $S_{n-1}$, **and** `curr.jp_key_sha256 != prev.jp_key_sha256` (e.g., Cygames buffed a skill description after 6-Star or Unique Equipment rebalance).
     - Mimi records `prev_jp_key_sha256` on the occurrence.
     - Decrements `active_ref_count` on the old `translation_unit` (if `0`, transitions old unit to `ARCHIVED_MEMORY`—**never deleted**).
     - Creates/links the new `translation_unit` for the updated JP string and attaches **`prev_jp` + `prev_approved_en` + inline character diff** into the next translation batch prompt so Gemini Pro modifies only the changed clause while preserving established skill phrasing!
   - **`REMOVED`**: `entry_id` was active in $S_{n-1}$ but absent in $S_n$.
     - Occurrence marked `delta_state = 'REMOVED'`.
     - Associated `translation_unit.active_ref_count` decremented. When `active_ref_count == 0`, the unit transitions to `ARCHIVED_MEMORY` and is omitted from active `.txt` compilation (keeping `PriconneRe-TL` clean) while remaining 100% intact in `mimi_state.sqlite3` for instant revival.

---

## 4. XUAT Codec, Global Collision Resolution & Audit Engine

### Exact XUAT Escaping & Codec Specification (`src/mimi/xuat/codec.py`)

XUnity.AutoTranslator parses `.txt` files line-by-line into a single runtime `Dictionary<string, string>` using specific escape semantics that trip up naive `line.split("=", 1)` scripts:

1. **First Unescaped `=` Rule (The `<color=#FFBB00>` Trap):**
   - In XUAT, `=` is the key-value separator **unless escaped as `\=`**.
   - If a Japanese string contains `<color=#FFBB00>物理攻撃力</color>` or `Lv=10` and `=` is written raw on the left-hand side (LHS), XUAT splits the key at `<color`!
   - **Mimi Codec Rule:**
     - **Encode LHS (`jp_raw -> jp_xuat_key`):** Escape `\` -> `\\`, `\n` -> `\n` (two literal chars), `\r` -> `\r`, `=` -> `\=`. If the key starts with `//`, escape or guard per XUAT literal key rules; **never `.strip()` leading/trailing spaces or `\u3000`**.
     - **Encode RHS (`en_raw -> en_xuat_val`):** Escape `\` -> `\\`, `\n` -> `\n`, `\r` -> `\r` (and `\=` where required by XUAT's `TextHelper.Decode` round-trip rules).
     - **Decode (exact port of XUAT `TextHelper` state machine):** Scan character-by-character tracking backslash parity to find the first unescaped `=`, then unescape `\\`, `\n`, `\r`, `\=`, `\t`.
     - **Mandatory Round-Trip Theorem:** Before any line is written to disk, `compiler.py` asserts:
       `decode_xuat_line(encode_xuat_pair(jp_raw, en_raw)) == (jp_raw, en_raw)`
       Any mismatch aborts compilation fail-closed (`Exit Code 20`).
2. **Directive & Regex Quarantine:**
   - Lines beginning with `r:`, `sr:`, `$`, or `[Section]` headers are XUAT engine directives, not literal translations.
   - `validator.py` rejects any AI translation or constructed line whose encoded LHS starts with `r:` or `sr:` or contains unescaped raw `\r`/`\n`.

### Deterministic Prevention of the XUAT Global Key-Space Collision Trap

> [!CAUTION]
> **Why Folder Organization Does Not Isolate Keys in XUAT:** Organizing files into `Translation/Characters/105801_Pecorine/skills.txt` and `Translation/Characters/105901_Kokkoro/skills.txt` is purely for human git maintainers. At game boot, XUAT loads every `.txt` recursively into **one flat hash map**. Last-loaded file wins silently (dependent on OS filesystem enumeration order!).

Mimi eliminates this trap deterministically across three layers:

1. **Database Primary Key Uniqueness:** `translation_units` is keyed by `jp_key_sha256 = SHA256(jp_xuat_key)`. It is **impossible** for `mimi_state.sqlite3` to store two different `approved_en_raw` values for the same Japanese string.
2. **Single-Home Canonical File Router (`compiler.py`):** Even identical `JP=EN` pairs duplicated across multiple `.txt` files create maintenance drift if a human later edits one file in `PriconneRe-TL`. Mimi emits each `APPROVED` `translation_unit` to **exactly one canonical `.txt` file**, chosen deterministically by inspecting its active `source_occurrences`:
   - **Rule A (Single Unit):** All active occurrences belong to one `unit_id` -> `Translation/Characters/<unit_id>_<UnitSlug>/<category>.txt` (e.g., `105801_Pecorine/skills.txt`).
   - **Rule B (Multi-Variant Same Character):** Active occurrences span multiple costume variants (`unit_id`s) of the **same `chara_id`** -> `Translation/Characters/<base_unit_id>_<CharaSlug>/shared_chara.txt` (or lowest `unit_id` per config).
   - **Rule C (Cross-Character / Shared System):** Active occurrences span `>=2` distinct `chara_id`s, or span both character tables and C3 tables -> **auto-promoted** to `Translation/Shared/<domain>.txt` (e.g., `Translation/Shared/skills_common.txt`, `Translation/Shared/ui_and_items.txt`).
   - Within every `.txt` file, lines are sorted deterministically by `(first_occurrence_table_order, record_pk_numeric, field_order, jp_key_sha256)` so git diffs in `PriconneRe-TL` only touch lines that actually changed.
3. **Homograph & Cross-Context Length Budget Resolver:**
   - When one short Japanese string (e.g., `"通常"`, `"なし"`, or an emblem name matching a story subtitle) appears in multiple UI surfaces with different character budgets (e.g., Emblem plate `max=24` chars vs Story title `max=60` chars), `translation_units.min_ui_char_budget` automatically takes `MIN(ui_budget)` across all active occurrences and injects **all active UI contexts** into the AI batch prompt so the chosen English string fits every screen where XUAT will substitute it.

### `PriconneRe-TL` Audit & Seed Ingestion Engine (`mimi audit-tl`)

Running `mimi audit-tl --tl-root <path>` recursively scans existing `PriconneRe-TL` `.txt` trees (adapting `Misora-Editor`'s recursive indexer & NGUI parser) and categorizes every line into four buckets without mutating `PriconneRe-TL`:

1. **`CLEAN_MATCH` (Auto-Seedable):** Valid XUAT syntax, exact match to an active or known Master DB `jp_xuat_key`, single consistent EN translation across the entire repo, passes `token_guard` (balanced `[FFBB00]`/`[-]`, matching `{0}` placeholders, zero stray JP chars). Imported as `SEEDED_UNVERIFIED` (or `APPROVED` if `--trust-clean` flag is explicitly authorized by owner).
2. **`GLOBAL_COLLISION` (`CONFLICT_HOLD`):** Same `jp_xuat_key` appears in 2+ files in `PriconneRe-TL`:
   - *Sub-case 2a (Redundant Duplicate):* Identical EN value in all files -> deduplicated automatically into single canonical target; audit report lists redundant source files for cleanup PR.
   - *Sub-case 2b (True Conflict):* Different EN values across files (e.g., File A has `"Physical ATK Up"` and File B has `"Boosts Phys. ATK"`) -> inserted as `CONFLICT_HOLD` with all candidate EN variants preserved in `unit_revisions` for deterministic tie-break batching.
3. **`SYNTAX_OR_TAG_ANOMALY` (Quarantined):** Unescaped `=` inside `<color=#...>`, unbalanced NGUI `[FFBB00]` missing `[-]`, dropped `{0}` placeholder, trailing UTF-8 mojibake, or untranslated Kanji leftovers. Emitted into `audit_anomalies.json` + Markdown report with file path and line number.
4. **`UNMATCHED_OR_LEGACY_REGEX` (External/Preserved):** Lines matching `r:`/`sr:` directives or UI strings outside Master DB (e.g., `.unity3d` story lines owned by `Misora-Editor` or hardcoded client DLL strings). Recorded in `legacy_unmatched_index` so `mimi compile` **never deletes or clobbers non-Master-DB files** in `PriconneRe-TL`, AND checks new Master DB compilations against `legacy_unmatched_index` to prevent cross-domain key collisions!

---

## 5. Zero-Budget Human-in-the-Loop Multi-AI Workflow

### Operational Goal: `<90 Seconds` of Human Effort per 60-Entry Batch at \$0 API Cost

To eliminate copy-paste friction and token bloat across web UIs (**Gemini Pro**, **ChatGPT**, **Qwen**), Mimi drives a structured **3-Stage Prompt Pack Pipeline** using short batch-local tokens (`uid: "u_01"`..`"u_60"`) cryptographically mapped to `jp_key_sha256` inside `batch_manifest.json`.

```mermaid
sequenceDiagram
    actor Maintainer
    participant Mimi as Mimi CLI (Clipboard + 7-Gate Validator)
    participant Gemini as Gemini Pro Web (Primary Translator)
    participant ChatGPT as ChatGPT Web (QA Reviewer)
    participant Qwen as Qwen Web (Edge-Case Tie-Breaker)

    Maintainer->>Mimi: mimi batch export --unit 105801 --clipboard
    Mimi-->>Maintainer: Copies 01_translate_gemini.md (UTF-16LE clipboard)
    Maintainer->>Gemini: Paste prompt -> Copy JSON array output
    Maintainer->>Mimi: mimi batch ingest --from-clipboard
    alt 1-4 items fail deterministic tag/length gates
        Mimi-->>Maintainer: Stages 56 valid items + copies 4-item 01b_repair.md
        Maintainer->>Gemini: Paste micro-repair -> Copy fixed 4 items
        Maintainer->>Mimi: mimi batch ingest --from-clipboard
    end
    Mimi-->>Maintainer: All 60 pass 7 gates! Auto-copies 02_qa_chatgpt.md
    Maintainer->>ChatGPT: Paste QA pack -> Copy QA verdicts JSON
    Maintainer->>Mimi: mimi batch ingest --from-clipboard
    opt 1-5 items marked ESCALATE (archaic speech / pun / dispute)
        Mimi-->>Maintainer: Auto-copies 5-item 03_tiebreak_qwen.md
        Maintainer->>Qwen: Paste tie-break pack -> Copy resolution JSON
        Maintainer->>Mimi: mimi batch ingest --from-clipboard
    end
    Maintainer->>Mimi: mimi batch approve --batch-id BATCH-20261208-001
    Mimi-->>Maintainer: Marks 60 units APPROVED + updates JSONL snapshot
```

### Anatomy of a Batch Prompt Pack (`01_translate_gemini.md`)

1. **System & Output Contract Header (~350 tokens):** Instructs the model to translate Japanese *Princess Connect! Re:Dive* Master DB strings into natural, punchy American English, preserve every tag/placeholder byte-for-byte, forbid `r:`/`sr:` directives, respect `max_chars`, and output **strictly a single JSON array** (`[{"uid": "...", "en": "..."}]`).
2. **Relational Character & Group Context (~250 tokens):** When batching a character (`unit_id = 105801`), Mimi auto-injects the character's `unit_profile` summary (Name, Guild, Age, Race, Voice/Speech Persona note from `character_aliases.json`, e.g., *"Pecorine: energetic, royal foodie, uses catchphrase 'How crazy is that?!' for 'ヤバイですね☆'"*), plus already-approved base skills so costume variants stay consistent.
3. **Dynamic Aho-Corasick Scoped Glossary (~200–500 tokens):** Instead of pasting 3,000 glossary rows, `glossary_matcher.py` scans the 60 Japanese items and injects **only** the 15–40 glossary terms, skill names, and buff formulas that actually appear as substrings in that batch.
4. **Compact Input Items Array (`30–80` items):**
   ```json
   [
     {
       "uid": "u_01",
       "ctx": "UB Desc | Pecorine (105801) | max_chars: 120",
       "must_keep": ["[FFBB00]", "[-]"],
       "jp": "目の前の敵１体に特大の物理ダメージを与え、さらに自分の物理防御力と魔法防御力を特大アップさせる。"
     },
     {
       "uid": "u_02",
       "ctx": "Skill 1 Desc (CHANGED in patch) | max_chars: 110",
       "prev_jp": "自分の物理攻撃力を中アップさせる。",
       "prev_en": "Moderately boosts own Physical ATK.",
       "jp": "自分の物理攻撃力を大アップさせ、さらにＴＰを小回復する。"
     }
   ]
   ```

### The 7-Gate Deterministic Validator (`src/mimi/workflow/validator.py`)

Every JSON response from Gemini, ChatGPT (`EDIT` items), or Qwen is parsed (stripping Markdown ` ```json ` fences automatically) and checked against 7 deterministic gates:

1. **Gate 1 — Manifest & Schema Integrity:** Valid JSON list; `uid` set matches expected active items (`no missing`, `no hallucinated uids`, `en` is non-empty string).
2. **Gate 2 — Placeholder & Rich-Text Tag Parity (`token_guard.py`):** Exact multiset and balanced nesting check for `{0}`, `%s`, `%d`, `{{A}}`, NGUI hex tags (`[FFBB00]` paired with `[-]`), and Unity `<color=...>`/`</color>`, `<b>`/`</b>`.
3. **Gate 3 — XUAT Codec & Directive Safety:** Rejects leading `r:`/`sr:`, unescaped control chars (`\x00-\x08`, `\x0b-\x1f`), and proves lossless `encode -> decode` round-trip.
4. **Gate 4 — Residual CJK & Encoding Hygiene:** Rejects leftover Hiragana (`\u3040-\u309F`), Katakana (`\u30A0-\u30FF`), CJK Unified Ideographs (`\u4E00-\u9FFF`), full-width ASCII (`Ａ-Ｚ`, `０-９` normalized or flagged), and `\uFFFD` replacement characters.
5. **Gate 5 — Numeric & Magnitude Fidelity (Skill/Mission Guard):** Extracts Arabic and Kanji numerals/percentages (`15%`, `3秒`, `１体`) from `jp` and verifies corresponding numeric presence in `en` (catching classic LLM hallucinations like translating `３秒` as `5 seconds` or `特大` as `Moderately`).
6. **Gate 6 — Tightest UI Character Budget:** Checks visible character length (**excluding** invisible NGUI `[FFBB00]`/`[-]` and `<color>` markup tags!) against `translation_units.min_ui_char_budget`.
7. **Gate 7 — Mandatory Glossary Lock Check:** If a batch item triggered a `LOCKED` glossary term (e.g., `"ユニオンバースト"` -> `"Union Burst"`, `"ＴＰ"` -> `"TP"`), verifies case-sensitive/insensitive substring presence unless waived by human override.

---

## 6. Phased Implementation Roadmap & Pilot Strategy

Development follows 6 incremental, strictly gated stages. No stage begins until the preceding stage meets its **Definition of Done (DoD)** and passes automated synthetic tests.

| Stage | Scope & Deliverables | Definition of Done & Exit Criteria |
| :--- | :--- | :--- |
| **Stage 1: Read-Only Foundation, Schema Probe & Relational Graph MVP** | Project skeleton (`pyproject.toml`, `repo_guard.py`), `MasterReader` (`?mode=ro&immutable=1`, `query_only`, sidecar check), `SchemaProbe`, relational traversal for Characters (`unit_data`, `unit_profile`, `unit_comments`, `room_unit_comments`, `unit_skill_data`, `unit_skill_data_rf`, `skill_data`, `skill_action`). | 1. Synthetic `pytest` suite passes 100%.<br>2. Private smoke run on real local `master_cdb_derived.db` extracts full relational graph in `<3s` with **zero** `-wal`/`-shm` creation and unchanged DB hash.<br>3. Multi-owner shared skills and RF skill variants accurately linked without ID prefix guessing. |
| **Stage 2: Two-Layer State DB, Delta Engine & Kyouka CLI Contract** | `StateStore` (`mimi_state.sqlite3` + automatic pre-sync backups + canonical `.jsonl` snapshot export), `DeltaEngine` (`NEW`, `UNCHANGED`, `CHANGED`, `REMOVED`), `mimi sync --format json --non-interactive` subprocess contract. | 1. Diffing synthetic Snapshot $S_1 \to S_2$ accurately classifies all 4 Delta states and retains `REMOVED` items in `ARCHIVED_MEMORY`.<br>2. Reactivating a `REMOVED` string in $S_3$ restores `APPROVED` state automatically.<br>3. Kyouka subprocess test harness verifies `stdout` JSON schema and all exit codes (`0`, `10`, `11`, `30`). |
| **Stage 3: XUAT Codec, Global Collision Guard & `PriconneRe-TL` Audit** | `codec.py` (exact `=`/`\`/`\n` parity + `<color=#...>` LHS escaping), `token_guard.py`, `audit_importer.py` (`mimi audit-tl`), canonical single-home file router, `compiler.py` (`--dry-run` & `--verify-roundtrip`). | 1. 100% round-trip pass on corpus of tricky XUAT strings (`=`, `<color=#FFBB00>`, `[FFBB00][-]`, `\\n`, leading spaces).<br>2. Full read-only audit of local `PriconneRe-TL` produces coverage + collision + broken-tag report in `<10s` without modifying a single target file. |
| **Stage 4: Multi-AI Batch Engine & 3-Character In-Game Pilot** | `glossary_matcher.py`, `batch_builder.py`, `validator.py` (7-Gate + micro-repair), `clipboard_win.py`. Execute **3-Character End-to-End In-Game Pilot** across diverse edge cases (see Pilot Matrix below). | 1. Complete Gemini -> ChatGPT -> Qwen -> `APPROVED` -> `mimi compile` loop for 3 pilot characters.<br>2. Load compiled `.txt` files into live JP game client with XUnity.AutoTranslator: verify zero missing lines, zero orange color-bleed, zero UI text overflow, and zero global key overwrites. |
| **Stage 5: Full Catalog Expansion (Story Metadata + Phase C3 Tables)** | `story_meta.py` (`story_data`, `story_detail`, event/tower titles) + `catalog_tables.py` (`item_data`, `equipment_data`, `unique_equipment_data_1/2`, `ex_equipment_data`, `room_item`, `caravan_*`, `emblem_data`, `quest_data`, `*_mission_data`), seed clean `PriconneRe-TL` memory, resolve `CONFLICT_HOLD` queue. | 1. Full Master DB coverage across all target tables.<br>2. Clean `git diff` generation against `PriconneRe-TL` checkout preserving non-Master-DB `.unity3d` / regex files untouched.<br>3. First production PR ready for `PriconneRe-TL`. |
| **Stage 6: Continuous Patch Operations & Optional Thin GUI** | Patch-day one-command workflow (`mimi patch-run`), Kyouka direct trigger integration, and optional lightweight local GUI wrapper (e.g., local FastAPI/HTMX or PySide6 viewer reading `StateStore` API—zero business logic in UI). | 1. Simulated game update processed end-to-end (sync -> delta batch -> AI loop -> compile) in `<15 minutes`.<br>2. Zero architectural coupling between CLI core and optional UI. |

### Stage 4 In-Game 3-Character Pilot Selection Strategy
Rather than picking three simple Launch units, the Stage 4 Pilot must deliberately stress-test every relational and linguistic edge case:
1. **Unit 1 — Classic Base + 6-Star + UE1/UE2 Unit (e.g., Pecorine or Kyaru base form):** Tests standard `unit_skill_data`, `union_burst_evolution`, `main_skill_evolution_1..2`, cut-ins, homescreen & guildhouse lines, and existing `PriconneRe-TL` seed merge.
2. **Unit 2 — Modern Complex Unit with `unit_skill_data_rf` / SP Skills / Mode-Switch (e.g., a recent Princess Fest / Alter / dual-unit character):** Tests `sp_skill_1..5`, level-gated RF skill replacements (`unit_skill_data_rf`), long multi-clause skill descriptions (`>250` JP chars) with `[FFBB00]` tags, and UI text-box wrapping in-game.
3. **Unit 3 — Costume Variant Sharing Generic Actions + Archaic/Quirky Speech Persona (e.g., a seasonal alt of Yuni, Shinobu, or Chika):** Tests costume-to-base character glossary consistency, shared `skill_action` routing to `Translation/Shared/`, and ChatGPT/Qwen QA escalation on distinct character voice.

### Verification Commands (Planned Test Harness)
```powershell
# Run full synthetic offline test suite (zero real game DB required; safe for GitHub Actions CI)
pytest -q --tb=short

# Verify repository asset/copyright guard before any git commit
python -m mimi repo-guard --check-staged

# Run non-destructive local verification against real Kyouka DB + PriconneRe-TL
python -m mimi sync --master-db "D:\Kyouka\master_cdb_derived.db" --snapshot-tag "local_verify" --format json
python -m mimi audit-tl --tl-root "D:\Repos\PriconneRe-TL" --report-out "workspace/reports/prtl_audit.json"
python -m mimi compile --out-dir "workspace/build_out" --verify-roundtrip --dry-run
```

---

## 7. Risk Register, Hidden Traps & Mitigation Plan

| # | Specific Failure Mode / Hidden Trap | Concrete Impact | Upfront Architectural Mitigation in Mimi |
| :- | :--- | :--- | :--- |
| **R1** | **Unescaped `=` Inside Rich-Text Tags (`<color=#FFBB00>`) on XUAT LHS** | XUAT splits the Japanese key at `<color`, corrupting the dictionary entry so the string fails to translate in-game. | `codec.py` escapes every `=` in LHS keys as `\=` and runs a mandatory C#-parity `decode(encode(k, v)) == (k, v)` assertion before writing any `.txt` line. |
| **R2** | **Visible Length vs. Markup Length Miscalculation** | Counting `[FFBB00]` (8 chars) + `[-]` (3 chars) toward UI character budgets rejects valid translations; conversely, ignoring line-wraps overflows Priconne's fixed skill/emblem plates. | `token_guard.py` computes `visible_len(text)` after stripping NGUI (`[HEX]`, `[-]`) and Unity (`<color...>`) markup tags, and enforces per-table `max_visible_chars` and `max_lines`. |
| **R3** | **Full-Width Alphanumerics & Whitespace Normalization (`１`, `％`, `　`, `ＴＰ`)** | Cygames mixes full-width (`１体`, `ＴＰ`, `\u3000`) and half-width (`1体`, `TP`, `\x20`) in JP strings. If Mimi normalizes JP keys via `NFKC`, XUAT misses every full-width string at runtime! | **Strict Raw-Key Law:** `jp_raw` and `jp_xuat_key` are NEVER `NFKC`-normalized or `.strip()`ped. `NFKC` is used *only* transiently inside `glossary_matcher.py` and `validator.py` (while `en_raw` enforces clean half-width ASCII). |
| **R4** | **SQLite `immutable=1` Torn Reads During Concurrent Kyouka Write** | If Kyouka invokes Mimi while still flushing `master_cdb_derived.db`, `immutable=1` disables SQLite lock checks and reads torn B-tree pages (`DatabaseError: malformed`). | Kyouka contract mandates atomic temp-file write + rename prior to spawn; `MasterReader` checks file modification settle time, verifies SQLite 100-byte header magic, and runs fast read-only `PRAGMA quick_check(1)` on open. |
| **R5** | **Windows Console `cp1252` / `cp932` & Clipboard Mojibake** | Piping Japanese text on Windows PowerShell 5.1 or `clip.exe` with default ANSI encoding silently corrupts rare Kanji/symbols (`☆`, `♪`, `♡`, `～`) into `?`. | Startup forces UTF-8 `stdout`/`stderr`; `clipboard_win.py` encodes clipboard payloads strictly as **UTF-16LE** (`CF_UNICODETEXT` via Win32 `ctypes`—zero third-party DLLs required!). |
| **R6** | **Runtime String Interpolation vs. Master DB Templates** | Certain Master DB fields use templates (`{0}を{1}個獲得` or dynamic skill value formulas calculated by client C# code from `action_value_1..7` rather than static `skill_data.description`). | Mimi separates static runtime strings (literal XUAT `.txt`) from parameterized client-assembled templates; `catalog_tables.py` flags dynamic `{0}` fields so we verify in Stage 4 Pilot whether Priconne substitutes `{0}` *before* or *after* XUAT's text hook fires. |
| **R7** | **Clobbering Non-Master-DB Translations in `PriconneRe-TL`** | `PriconneRe-TL` also contains UI DLL strings, `.unity3d` story translations (from `Misora-Editor`), and curated `r:`/`sr:` regex rules for dynamic numbers. Naive folder wipe during `compile` would destroy them. | **Managed-Manifest Ownership:** `mimi compile` only writes inside Mimi-owned target files (or updates tracked sections) declared in `mimi_compiled_manifest.json`, never touches `Misora-Editor` story directories or regex files, and checks `legacy_unmatched_index` for collisions before emitting. |
| **R8** | **Silent Schema Additions in Cygames Updates (New Skill/Action Slots)** | Cygames adds `action_11` or `ex_skill_evolution_6` or `unique_equipment_data_3`; hardcoded SQL `SELECT action_1..action_7` silently drops new skill effects without error. | `SchemaProbe` dynamically inspects `PRAGMA table_info` against regex column families (`^main_skill_\d+$`, `^action_\d+$`) to auto-include new numbered slots and emits an explicit `SCHEMA_DRIFT_WARNING` in `sync_report.v1` whenever unexpected columns or tables appear. |

---

## 8. Critical Design Trade-Offs & Questions to Lock Before Coding

> [!WARNING]
> **Owner Sign-Off Required Before Stage 1:** Please review the 5 architectural decisions below. Each presents two viable engineering paths along with a concrete Principal Architect recommendation. Once you confirm (or adjust) these choices, we can freeze the spec and begin Stage 1 coding cleanly.

### Decision 1: Existing `PriconneRe-TL` Folder Layout Compatibility vs. Clean Canonical Layout
- **Option A (Strict Drop-In Mirror):** Map Mimi's output paths to match `PriconneRe-TL`'s current exact directory/filename conventions, even where legacy folder names are inconsistent, only deduplicating cross-file collisions into a new `Translation/Shared/` folder.
- **Option B (Clean Canonical Tree Migration):** Compile into a strictly normalized tree (`Translation/Characters/<unit_id>_<RomajiName>/{profile,skills,comments}.txt` + `Translation/Shared/<domain>.txt`) and retire superseded legacy Master-DB files in a coordinated PR.
- **Recommendation:** **Hybrid (Config-Driven `routing_rules.toml` defaulting to Option A paths where clean, + `Translation/Shared/` for multi-owner collisions)**—minimizes git churn for `PriconneRe-TL` reviewers while still eliminating runtime collisions. *Question: Do you maintain/control `PriconneRe-TL` merges directly, or do external maintainers enforce an existing folder layout?*

### Decision 2: Trust Level for Existing `PriconneRe-TL` Translations During Seed Import
- **Option A (Trust-Clean Fast Seed):** Existing `PriconneRe-TL` entries that have zero global collisions and pass all deterministic tag/codec/placeholder gates are imported directly as `APPROVED` (`source = legacy_prtl`), reserving AI batches strictly for `UNTRANSLATED`, `CHANGED`, `CONFLICT_HOLD`, and `ANOMALY` entries.
- **Option B (Strict Re-QA Everything):** Import all legacy entries as `SEEDED_UNVERIFIED` and withhold them from `mimi compile` until run through ChatGPT QA batches.
- **Recommendation:** **Option A (`APPROVED` with `origin = 'legacy_prtl'` tag)** so Mimi achieves immediate drop-in parity without regression, while allowing targeted `mimi batch export --origin legacy_prtl --unit <id>` re-polishing over time.

### Decision 3: Local Sibling Repo Path Discovery (Kyouka & Misora Reference Logic)
- **Context:** Section 2 notes existing patterns in `Kyouka-Asset-Explorer-Beta` (read-only) and `Misora-Editor`.
- **Question to Lock:** On your workstation, should we inspect local read-only checkouts of `Kyouka-Asset-Explorer-Beta`, `Misora-Editor`, and `PriconneRe-TL` (if present on `D:\`) during Stage 1/3 to align exact table anchor names, Cygames glossary formats, and `PriconneRe-TL` folder paths—while keeping Mimi 100% standalone with zero runtime imports from them? *(If yes, please share their local paths when approving Stage 1.)*

### Decision 4: Python Dependency Policy (`Stdlib-Only Core` vs. `Pydantic + Typer + Rich`)
- **Option A (Ultra-Lean Stdlib Core):** Core engine (`db`, `extract`, `delta`, `xuat`, `validator`, `clipboard_win`) uses **100% Python 3.12 standard library** (`sqlite3`, `dataclasses`, `tomllib`, `json`, `hashlib`, `argparse`, `ctypes`), with `pytest`/`ruff`/`mypy` as dev-only dependencies. Zero broken wheels or supply-chain churn on Windows.
- **Option B (Modern CLI Stack):** Add runtime dependencies `pydantic>=2.0`, `typer`, and `rich` for declarative model validation and colored terminal tables.
- **Recommendation:** **Option A (100% Python 3.12 Stdlib for runtime core; dev-only `pytest`/`ruff`/`mypy`)**, optionally supporting `rich` as an optional UI extra (`pip install .[pretty]`). Python 3.12 already includes `tomllib`, `sqlite3`, `dataclasses`, and Win32 `ctypes` out of the box—meaning Kyouka can invoke Mimi in *any* bare Python 3.12 venv with zero dependency conflicts.

### Decision 5: Handling Dynamic Numeric Placeholders vs. XUAT `sr:`/`r:` Rules in Master DB Skills
- **Context:** In *Priconne*, static skill flavor blurbs (`skill_data.description`) are fixed strings (`100% literal XUAT match`), whereas detailed combat effect lines (`skill_action` / `UI` computed stats like `"物理ダメージ（12450）"`) inject level-dependent numbers at runtime.
- **Recommendation:** Mimi compiles `100% literal` keys for all static Master DB fields, and for fields verified during Stage 1/4 to inject runtime-computed numbers, **never lets AI write regexes**—instead, either excludes purely client-computed template strings if `PriconneRe-TL` already handles them via curated static `sr:` templates, or compiles deterministic **Python-templated** parameter patterns only if needed after Stage 4 in-game Pilot verification. *Confirm: Should Stage 1–4 strictly forbid all regex output and emit literal `.txt` entries only?*
