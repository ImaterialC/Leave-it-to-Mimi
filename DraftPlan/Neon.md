# Strategic Development Plan: Mimi Translation Toolkit (`Mimi-Translation-Kit`)

## 1. Executive Summary & Architectural Philosophy

### Core Thesis
Treat *Princess Connect! Re:Dive* (JP) localization as a **deterministic compiler pipeline backed by a relational state database**, where LLMs function strictly as stateless, replaceable text-transformation engines over a schema-validated JSON contract.

Frequent JP Master DB updates, shared skill/action graphs, and XUnity.AutoTranslator's (XUAT) flat global dictionary create failure modes that ad-hoc spreadsheets, raw `.txt` editing, or PR-as-queue workflows cannot survive at scale. By splitting the pipeline into a **relational authoring domain** (Mimi's local State DB) and a **flat runtime projection** (compiled XUAT `.txt` trees for `PriconneRe-TL`), a solo maintainer can ship high-consistency translations at $0 API spend with low operational friction.

### Four Engineering Pillars
1. **Compiler-Grade Determinism:** All DB reads, relational grouping, `entry_id` derivation, Delta classification, tag/placeholder validation, collision checks, and XUAT compilation run in pure Python 3.12 standard library (`sqlite3`, `json`, `hashlib`, `pathlib`, `re`, `dataclasses`, `argparse`), keeping runtime dependencies near zero and CI identical across Windows and Ubuntu.
2. **Relational Source of Truth vs. Flat Runtime Output:** Master DB rows are linked by verified SQLite foreign/relational keys (`unit_data`, `unit_skill_data`, `skill_data`, `skill_action`, `unit_skill_data_rf`, etc.), whereas XUAT merges every `.txt` file recursively into one global `JP → EN` dictionary at game launch. Mimi models the relational truth internally and resolves global key collisions deterministically at compile time.
3. **Zero-Budget, Low-Friction AI Transport:** Rather than building brittle or ToS-violating browser automation, Mimi generates self-contained, token-bounded batch packets (30–80 entries) with injected character voice, filtered glossary entries, and sibling translations. Web UI responses (Gemini Pro, ChatGPT, Qwen) pass through a strict deterministic validator gate that emits surgical repair packets for only the entries that fail.
4. **Fail-Closed & Non-Destructive Defaults:** Master DB snapshots are opened strictly read-only (`?mode=ro&immutable=1`), state/config writes use atomic temp-file replacement, corrupt files are quarantined as `.corrupt.<UTC>.bak`, and patch-removed strings are marked `REMOVED` rather than deleted so translation memory is preserved.

### Ecosystem Boundary Contract

| Repository | Responsibility | Hard Boundary |
| :--- | :--- | :--- |
| `Kyouka-Asset-Explorer-Beta` | Read-only dataminer; decrypts Coneshell V3 `0003.cdb` into `master_cdb_derived.db` + provenance JSON | Permanently read-only; invokes Mimi via CLI subprocess only |
| `Mimi-Translation-Kit` | Extraction, State DB, Delta engine, `PriconneRe-TL` auditing, AI batching, validation, collision resolution, XUAT compilation | Never edits `.unity3d` story bundles, never patches `master.db`, never commits JP dialogue or binary assets |
| `Misora-Editor` | Downstream `.unity3d` visual novel story editor | Out of scope for Mimi; source of proven XUAT/NGUI reference logic only |
| `PriconneRe-TL` | Production community XUAT `.txt` repository | Receives strictly `APPROVED`, collision-free XUAT `.txt` PRs; never stores State DBs or `.cdb`/`.db` files |
| `Kyouka-Reference` | Private local fixtures (`sample/master.db`, `sample/masterdata_master_0003.cdb`) | Local-only verification target; never mirrored or referenced in public CI |

---

## 2. Proposed Repository Structure, Module Reuse Map & CLI Contract

### Repository Layout (`D:\Mimi-Translation-Kit`)
Runtime state, Master DB snapshots, AI batch packets, and compiled staging trees live under `workspace/` (strictly `.gitignore`d) so the Git repository stays clean, lightweight, and copyright-safe.

```text
Mimi-Translation-Kit/
├── .github/
│   └── workflows/
│       └── ci.yml                      # Windows + Ubuntu matrix (Python 3.12), pytest + hygiene gate
├── pyproject.toml                      # Zero-heavy-dep stdlib-first package config + CLI entrypoint
├── .gitignore                          # Blocks workspace/, *.db, *.cdb, *.unity3d, *.sig, staging/
├── README.md
├── docs/
│   ├── ARCHITECTURE.md                 # Relational graph, collision rules, State DB contract
│   ├── CLI_CONTRACT.md                 # Subcommands, JSON envelopes, exit codes (for Kyouka)
│   └── WORKFLOW_ZERO_BUDGET.md         # Operator SOP for Gemini Pro / ChatGPT / Qwen loop
├── schemas/
│   ├── ai_batch_response.schema.json   # Strict JSON array contract for AI output
│   ├── batch_manifest.schema.json      # Exported batch provenance + signatures
│   └── cli_envelope.schema.json        # Machine-readable stdout envelope for Kyouka subprocess
├── scripts/
│   ├── check_repo_hygiene.py           # Pre-commit & CI gate: blocks binaries & raw JP literals
│   └── sync_drive_backup.py            # Exports sanitized repo snapshot to My Drive > GitHub-Backup
├── src/
│   └── mimi/
│       ├── __init__.py
│       ├── __main__.py                 # Enables `py -3.12 -m mimi`
│       ├── cli.py                      # Argparse dispatcher + JSON envelope & exit code handler
│       ├── config.py                   # Fail-closed config loader + path safety guardrails
│       ├── db/
│       │   ├── readonly.py             # Mandatory ?mode=ro&immutable=1 + query_only + progress handler
│       │   ├── anchors.py              # SHA-256 table anchor verification & schema drift detector
│       │   ├── extractor.py            # Relational traversal (Unit->Skill->Action->RF + Phase C3)
│       │   └── state_store.py          # SQLite State DB schema, migrations, atomic transactions
│       ├── domain/
│       │   ├── models.py               # Dataclasses: SourceEntry, Relation, Translation, Conflict
│       │   ├── delta.py                # Snapshot diffing (UNCHANGED/NEW/CHANGED/REMOVED) + mass-drop guard
│       │   ├── aliases.py              # Kana->Romaji + curated character/costume alias resolution
│       │   └── glossary.py             # Cygames codenames + PriconneRe-TL terminology filtering
│       ├── xuat/
│       │   ├── codec.py                # Exact XUAT TextHelper.cs escape/unescape + round-trip check
│       │   ├── tags.py                 # NGUI ([FFBB00]/[-]), Unity rich-text, placeholder signature parser
│       │   ├── indexer.py              # Recursive PriconneRe-TL .txt reader & key index
│       │   ├── auditor.py              # Lint, anomaly detection, orphan detection, coverage metrics
│       │   ├── collisions.py           # Global key-space aggregator, Shared/ router, hard-block reporter
│       │   └── compiler.py             # Two-phase APPROVED-only XUAT .txt emitter
│       └── workflow/
│           ├── packer.py               # 30-80 entry (unit_id, category) batch packer + prompt generator
│           ├── validator.py            # Deterministic JSON/ID/tag/placeholder/numeric/regex gate
│           └── importer.py             # Draft/Review ingestion + surgical repair-packet generator
└── tests/
    ├── conftest.py                     # Synthetic SQLite Master DB builder (ASCII \uXXXX escapes only)
    ├── unit/
    │   ├── test_readonly_lock.py
    │   ├── test_xuat_codec.py
    │   ├── test_tags_and_placeholders.py
    │   ├── test_delta_engine.py
    │   ├── test_validator_gate.py
    │   ├── test_global_collisions.py
    │   └── test_fail_closed_recovery.py
    ├── integration/
    │   ├── test_end_to_end_pipeline.py
    │   └── test_cli_subprocess_contract.py
    └── local_real_db/                  # Opt-in only via MIMI_REAL_DB_PATH (skipped on GitHub CI)
        └── test_real_master_and_tl.py
```

### Module Reuse Map (Port/Adapt vs. Build Fresh)
Mimi should **adapt and vendor thin, well-tested slices** rather than importing `Kyouka` or `Misora` at runtime. This keeps Mimi 100% standalone, avoids brittle cross-repo path coupling on Windows/Ubuntu CI, and preserves exact `entry_id` parity.

| Target Mimi Module | Source Origin | Strategy | Concrete Adaptation Notes |
| :--- | :--- | :--- | :--- |
| `db/anchors.py` | `Kyouka`: `src/cdb_master_adapter.py`, `src/cdb_anchor_map.py` | **Adapt** | Port SHA-256 anchor maps for the 20 verified non-Story tables + `unit_data`; add schema-drift abort hooks |
| `db/extractor.py` | `Kyouka`: `src/translation_export.py`, `src/master_db_translation.py`, `src/metadata_catalog.py` | **Adapt** | Preserve deterministic `entry_id` generation from `(source_table, record_key, field_path)` and exact `Unit → Skill → Action → RF`, `unit_comments`, `room_unit_comments` SQL joins |
| `domain/delta.py` | `Kyouka`: `src/delta_update.py` + `Misora`: `core/raw_text_snapshot.py` | **Adapt + Extend** | Reuse deterministic per-table/per-PK hashing; add State DB lifecycle transitions and mass-removal circuit breaker |
| `domain/aliases.py` & `glossary.py` | `Kyouka`: `src/alias_catalog.py`, `config/aliases.json`, `src/glossary.py` | **Port + Sync** | Mirror curated character/costume aliases and Cygames codenames; support loading supplemental `PriconneRe-TL` terminology |
| `xuat/codec.py` & `xuat/tags.py` | `Misora`: `core/text_encoding.py`, `core/ngui_tags.py` | **Adapt + Harden** | Align strictly with XUAT `TextHelper.cs` character-level escaping, Unity rich-text tags, `{0}`/`%s`/`{{A}}` placeholders, and `r:`/`sr:` rejection |
| `xuat/indexer.py` & `xuat/auditor.py` | `Misora`: `core/xuat_index.py`, `core/xuat_cleanup.py`, `core/xunity_sync.py` | **Adapt** | Port fast recursive `.txt` indexing and anomaly detection; add read-only `PriconneRe-TL` audit reporting and safe State DB seeding |
| `config.py` | `Misora`: `core/security.py` | **Port** | Reuse path traversal checks, canonical path containment, and atomic file replacement helpers |
| `db/readonly.py`, `db/state_store.py`, `xuat/collisions.py`, `xuat/compiler.py`, `workflow/*`, `cli.py` | N/A | **Build Fresh** | Core Mimi innovations: immutable DB lock, SQLite state machine, two-phase global collision compiler, zero-budget batching/repair loop, and Kyouka subprocess API |

### End-to-End Data Flow Diagram

```mermaid
flowchart TD
    A["Read-Only Master DB<br/>(master_cdb_derived.db / master.db)"] -->|"URI ?mode=ro&immutable=1<br/>PRAGMA query_only=ON"| B["Anchor Verifier &<br/>Relational Extractor"]
    C["PriconneRe-TL Repo<br/>(Existing XUAT .txt Tree)"] -->|"Read-Only Recursive Scan"| D["Misora-Style<br/>Auditor & Seeder"]

    B --> E["Delta Engine<br/>(UNCHANGED / NEW / CHANGED / REMOVED)"]
    E --> F[("Mimi Local State DB<br/>(SQLite WAL - SSOT)")]
    D -->|"Seed Clean Keys +<br/>Log Anomalies"| F

    F --> G["Batch Packer<br/>(30-80 entries per unit_id, category +<br/>Voice, Glossary, Sibling Context)"]
    G --> H["Gemini Pro (Web)<br/>Primary JP -> EN Draft"]
    H -->|"Strict JSON Array"| I{"Deterministic<br/>Validator Gate"}
    I -->|"Fail (Tag/ID/JSON/Regex)"| J["Surgical Repair Packet<br/>(Failed Entries Only)"]
    J --> H
    I -->|"Pass -> DRAFTED"| K["ChatGPT (Web)<br/>Primary QA & Mechanics Review"]
    K -->|"Reviewed JSON"| L{"Escalation Needed?"}
    L -->|"Hard Idiom / Conflict"| M["Qwen (Web)<br/>Secondary Adjudication"]
    M --> N["Human Sign-Off -> APPROVED"]
    L -->|"Clean"| N
    N --> F

    F -->|"Strict APPROVED Active Only"| O["Two-Phase XUAT Compiler &<br/>Global Collision Resolver"]
    C -.->|"Cross-Repo Key Scan"| O
    O -->|"Conflicting EN for Same JP"| P["HARD BLOCK (Exit 5)<br/>Conflict Report + Resolve CLI"]
    O -->|"Zero Conflicts + Round-Trip Verified"| Q["Validated XUAT .txt Output<br/>(Characters/ + Shared/ + Master/)"]
    Q --> R["Clean GitHub PR -> PriconneRe-TL"]
```

### CLI & `Kyouka-Asset-Explorer-Beta` Subprocess Contract

#### Primary CLI Subcommands
* `mimi init --workspace <dir>`: Initialize `state.db`, config, and `.gitignore`-safe workspace directories.
* `mimi ingest-db --db <master_cdb_derived.db> [--provenance <json>] [--allow-mass-removal]`: Verify anchors, extract relational entries, execute Delta diff, and record snapshot.
* `mimi audit-tl --tl-root <D:\PriconneRe-TL> [--report <path>]`: Read-only audit of existing XUAT tree (duplicates, tag/escape errors, orphans, coverage).
* `mimi seed-tl --tl-root <D:\PriconneRe-TL> [--mode clean-only]`: Seed State DB translation memory from validated `PriconneRe-TL` entries.
* `mimi status [--unit-id <id>] [--category <cat>]`: Coverage and lifecycle breakdown by unit, category, and state.
* `mimi batch export --unit-id <id> --category <cat> [--max-entries 60]`: Emit prompt pack + manifest under `workspace/batches/<batch_id>/`.
* `mimi batch import --batch-id <id> --stage <draft|review|escalation> --input <file.json>`: Run deterministic validator gate; update State DB or emit surgical `repair_prompt.md`.
* `mimi review approve --batch-id <id>` (or `--entry-id <id>`): Promote validated `REVIEWED` entries to `APPROVED`.
* `mimi conflicts list` / `mimi conflicts resolve --jp-hash <hash> --canonical-en "<text>" --rationale "<why>"`: Inspect and resolve global JP key collisions.
* `mimi compile --out <dir> [--tl-root <D:\PriconneRe-TL>]`: Compile strictly `APPROVED` active entries into validated XUAT `.txt` files; cross-check against `PriconneRe-TL`; hard-block on collisions.

#### Subprocess Integration Contract for `Kyouka-Asset-Explorer-Beta`
Kyouka invokes Mimi as an isolated child process:
```bash
py -3.12 -m mimi ingest-db --db "D:\CDN\master_cdb_derived.db" --state-db "D:\Mimi-Translation-Kit\workspace\state.db" --json-output
```

* **`stdout` (Strictly Machine-Readable when `--json-output` is set):** Single UTF-8 JSON envelope conforming to `schemas/cli_envelope.schema.json`:
  ```json
  {
    "schema_version": "1.0",
    "mimi_version": "0.1.0",
    "command": "ingest-db",
    "status": "ok",
    "exit_code": 0,
    "summary": {
      "snapshot_id": 14,
      "unchanged": 42180,
      "new": 312,
      "changed": 19,
      "removed": 4
    },
    "warnings": [],
    "artifacts": {
      "delta_report": "D:\\Mimi-Translation-Kit\\workspace\\reports\\delta_14.json"
    }
  }
  ```
* **`stderr`:** Human-readable structured progress logs only (never mixed into `stdout`).
* **Deterministic Exit Codes:**
  * `0`: Success
  * `2`: Invalid CLI arguments or configuration error
  * `3`: Master DB read-only open failure, progress timeout, or CDB schema-anchor drift abort
  * `4`: Deterministic validation gate failure (AI JSON / tag / placeholder / directive error)
  * `5`: Global XUAT key-space collision hard block
  * `6`: Corrupt State DB or config detected (quarantined to `.corrupt.<UTC>.bak`, fail-closed)

---

## 3. Data Model, State Machine & Delta Engine Design

### Storage Choice: SQLite (`state.db`) as SSOT + Optional JSONL Exports
**Choice:** Use a single local **SQLite database** (`workspace/state.db`, WAL mode, `PRAGMA foreign_keys = ON`) as the authoritative State DB, paired with an optional `mimi export-jsonl` snapshot command for human inspection or offline backup.

**Why SQLite beats JSONL-as-primary here:**
1. **Indexed Relational & Global-Key Queries:** Detecting global collisions (`GROUP BY jp_xuat_key HAVING COUNT(DISTINCT en_xuat_val) > 1`) and resolving many-to-many `unit_id ↔ skill_id ↔ action_id` relations across 50,000–150,000+ strings takes milliseconds in SQLite versus full-file scans and custom join code in JSONL.
2. **ACID Atomicity on Windows:** Patch ingests touch tens of thousands of rows; SQLite transactions roll back cleanly on mid-run crashes or power loss instead of leaving truncated JSONL files.
3. **Zero Added Dependencies:** Built directly into Python 3.12 (`sqlite3`), matching the read-only Master DB stack.
4. **Never Committed to Git:** Since Mimi's State DB contains copyrighted JP Master DB strings and never belongs in Git, JSONL's primary advantage (line-level Git diffs) does not apply.

### Core SQLite Schema (`state.db`)

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    db_sha256 TEXT NOT NULL,
    source_path TEXT NOT NULL,
    cdb_provenance_json TEXT,
    ingested_at TEXT NOT NULL
);

CREATE TABLE source_entries (
    entry_id TEXT PRIMARY KEY,              -- Deterministic hash/key of (source_table, record_key, field_path)
    source_table TEXT NOT NULL,
    record_key TEXT NOT NULL,
    field_path TEXT NOT NULL,
    category TEXT NOT NULL,                 -- profile, home, guildhouse, skill, skill_effect, rf_skill, story_meta, item, etc.
    jp_raw TEXT NOT NULL,
    jp_xuat_key TEXT NOT NULL,              -- Pre-encoded XUAT lookup key for O(1) collision grouping
    jp_sha256 TEXT NOT NULL,
    placeholder_sig TEXT NOT NULL,          -- Canonical JSON signature of {0}, %s, {{A}}
    tag_sig TEXT NOT NULL,                  -- Canonical JSON signature of NGUI & Unity tags
    presence_state TEXT NOT NULL CHECK (presence_state IN ('ACTIVE', 'REMOVED')),
    first_seen_snapshot INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
    last_seen_snapshot INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
    prev_jp_raw TEXT                        -- Populated on CHANGED to give AI exact source diff context
);

CREATE INDEX idx_source_jp_xuat_key ON source_entries(jp_xuat_key);
CREATE INDEX idx_source_category_presence ON source_entries(category, presence_state);

-- Many-to-many relation table prevents duplicating shared skills/actions across units
CREATE TABLE entry_relations (
    entry_id TEXT NOT NULL REFERENCES source_entries(entry_id),
    entity_type TEXT NOT NULL,              -- unit, skill, action, rf_skill, equipment, quest, etc.
    entity_id TEXT NOT NULL,
    unit_id INTEGER,                        -- Nullable for non-unit Phase C3 tables
    relation_path TEXT NOT NULL,            -- e.g., unit_data->unit_skill_data->skill_data->skill_action
    sort_order INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (entry_id, entity_type, entity_id, relation_path)
);

CREATE INDEX idx_relations_unit ON entry_relations(unit_id, entity_type);

CREATE TABLE translations (
    entry_id TEXT PRIMARY KEY REFERENCES source_entries(entry_id),
    status TEXT NOT NULL CHECK (status IN (
        'NEW', 'DRAFTED', 'REVIEWED', 'APPROVED', 'COMPILED',
        'NEEDS_RETRANSLATION', 'FLAGGED'
    )),
    en_raw TEXT,
    en_xuat_val TEXT,
    source_origin TEXT NOT NULL CHECK (source_origin IN (
        'UNTRANSLATED', 'AI_BATCH', 'PRICONNERE_SEED', 'TM_EXACT_MATCH', 'MANUAL'
    )),
    translator_agent TEXT,                  -- e.g., gemini-pro-web
    reviewer_agent TEXT,                    -- e.g., chatgpt-web, qwen-web, human
    review_note TEXT DEFAULT '',
    based_on_jp_sha256 TEXT,                -- Must match source_entries.jp_sha256 before APPROVED/COMPILED
    updated_at TEXT NOT NULL
);

CREATE TABLE translation_history (
    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL REFERENCES source_entries(entry_id),
    prev_status TEXT,
    new_status TEXT NOT NULL,
    prev_en_raw TEXT,
    new_en_raw TEXT,
    actor TEXT NOT NULL,
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE global_key_overrides (
    jp_xuat_key TEXT PRIMARY KEY,
    canonical_en_raw TEXT NOT NULL,
    canonical_en_xuat_val TEXT NOT NULL,
    resolution_mode TEXT NOT NULL CHECK (resolution_mode IN ('CONSOLIDATE_SHARED', 'MANUAL_CANONICAL')),
    rationale TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE batches (
    batch_id TEXT PRIMARY KEY,
    unit_id INTEGER,
    category TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    entry_count INTEGER NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('EXPORTED', 'DRAFT_IMPORTED', 'REVIEW_IMPORTED', 'CLOSED')),
    created_at TEXT NOT NULL
);

CREATE TABLE batch_items (
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    entry_id TEXT NOT NULL REFERENCES source_entries(entry_id),
    jp_sha256_at_export TEXT NOT NULL,
    PRIMARY KEY (batch_id, entry_id)
);

CREATE TABLE xuat_audit_findings (
    finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_run_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    line_number INTEGER,
    severity TEXT NOT NULL CHECK (severity IN ('ERROR', 'WARNING', 'INFO')),
    code TEXT NOT NULL,                     -- DUPLICATE_CONFLICT, TAG_MISMATCH, BAD_ESCAPE, REGEX_DIRECTIVE, ORPHAN
    jp_xuat_key TEXT,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

### Entry Lifecycle State Machine

```text
                       ┌──────────────────┐
                       │       NEW        │
                       └────────┬─────────┘
                                │ AI draft passes validator gate
                                │ (or TM_EXACT_MATCH suggestion)
                                ▼
  ┌──────────┐  QA fail /  ┌─────────┐  ChatGPT / Qwen QA pass  ┌──────────┐
  │ FLAGGED  │◄────────────┤ DRAFTED ├─────────────────────────►│ REVIEWED │
  └────┬─────┘  lint err   └────▲────┘                          └────┬─────┘
       │ Repair / manual fix    │                                    │ Maintainer sign-off
       └────────────────────────┘                                    ▼
                                                               ┌──────────┐
  ┌─────────────────────┐   JP source text changed on patch    │ APPROVED │
  │ NEEDS_RETRANSLATION │◄─────────────────────────────────────┴────┬─────┘
  └──────────┬──────────┘  (preserves old EN in history)            │ Compiler passes
             │ Re-batched with prev_jp + prev_en                    │ collision + codec gates
             └─────────────────────────► DRAFTED                    ▼
                                                               ┌──────────┐
                                                               │ COMPILED │
                                                               └──────────┘
```

**Orthogonal Presence Axis (`presence_state`):** `ACTIVE` ↔ `REMOVED`.
* Entries removed in a patch keep their translation record and `translation_history` intact, are excluded from compilation, and can cleanly resurrect to `ACTIVE` if Cygames restores a seasonal/event record later.
* **Compile Gate Invariant:** Only rows where `presence_state = 'ACTIVE'`, `status IN ('APPROVED', 'COMPILED')`, and `based_on_jp_sha256 == source_entries.jp_sha256` may enter the compiler.

### Delta Engine Behavior on JP Game Updates

1. **Pre-Flight Anchor & Sanity Gate:** Verify SHA-256 table anchors (adapted from Kyouka's `cdb_anchor_map.py`). If an expected table is missing or drops by more than a configurable circuit-breaker threshold (default: 20% of active rows in any single table), **abort transaction (Exit 3)** unless `--allow-mass-removal` is explicitly supplied. This prevents a malformed CDB export from mass-archiving valid translations.
2. **Diff Classification (per `entry_id`):**
   * **`UNCHANGED`:** `entry_id` exists and `new_jp_sha256 == current_jp_sha256` → bump `last_seen_snapshot`; if previously `REMOVED`, restore `presence_state = 'ACTIVE'`.
   * **`NEW`:** `entry_id` not in `source_entries` → insert as `ACTIVE` + `NEW`. Query existing `APPROVED`/`COMPILED` rows by `jp_sha256`: if an exact unambiguous match exists, pre-populate a `DRAFTED` candidate (`source_origin = 'TM_EXACT_MATCH'`) for fast-track review rather than silent auto-approval.
   * **`CHANGED`:** `entry_id` exists and `new_jp_sha256 != current_jp_sha256` → archive old translation into `translation_history`, store old `jp_raw` into `prev_jp_raw`, update `jp_raw`/`jp_xuat_key`/`jp_sha256`/signatures, and transition `APPROVED`/`COMPILED`/`REVIEWED` → `NEEDS_RETRANSLATION`.
   * **`REMOVED`:** `entry_id` was `ACTIVE` in prior snapshot but absent in new snapshot → set `presence_state = 'REMOVED'`; preserve all translation rows and history untouched.

---

## 4. XUAT Codec, Global Collision Resolution & Misora-Style Audit Engine

### XUAT `TextHelper.cs` Exact Codec & Tag Integrity
Naive chained `.replace()` calls corrupt strings containing literal backslashes followed by `n` or `=`. Mimi's `xuat/codec.py` implements a **single-pass character state machine** mirroring XUAT's `TextHelper.Encode` / `TextHelper.Decode`:

| Raw Character / Sequence | Encoded XUAT Form | Notes |
| :--- | :--- | :--- |
| `\` | `\\` | Escaped first in single pass |
| `=` | `\=` | Prevents splitting key/value prematurely |
| `\n` (LF) | `\n` (two chars) | Raw newlines never emitted inside entries |
| `\r` (CR) | `\r` (two chars) | Normalized/preserved explicitly to match game strings |
| `//` | `\/\/` (or codec-matched escape) | Prevents XUAT line-comment truncation |
| Leading/trailing spaces | Verified verbatim | Preserve full-width `\u3000` only when structurally required |

* **Round-Trip Proof:** Every encoded line must satisfy `decode(encode(raw)) == raw` and `split_kv(f"{encode(jp)}={encode(en)}") == (jp, en)`.
* **Tag & Placeholder Signature Verification (`xuat/tags.py`):**
  * **Placeholders:** Extract ordered/multiset tokens matching `\{[0-9]+(?::[^}]+)?\}`, `\{\{[A-Za-z0-9_]+\}\}`, and `%[sdif]`. Translation must preserve the exact multiset of placeholders (order may change for English grammar, e.g., `{1}` before `{0}`, unless flagged as positional-strict).
  * **NGUI Tags:** Strictly match NGUI syntax (`[RRGGBB]`, `[RRGGBBAA]`, `[-]`, `[b]`, `[/b]`, `[i]`, `[/i]`, `[u]`, `[/u]`, `[s]`, `[/s]`, `[sub]`, `[sup]`) so literal game brackets like `[EX]` or `[SP]` are never misclassified as color codes. Verify open/close balance (`[FFBB00]` ↔ `[-]`).
  * **Unity Rich Text:** Verify balanced `<color=...>...</color>`, `<b>...</b>`, `<size=...>...</size>`.
  * **Directive Hard Block:** Immediately reject any key or value starting with `r:` or `sr:` (unauthorized XUAT regex directives) or containing unescaped `=`.

### Global Key-Space Collision Resolution Strategy
Because XUAT merges all `.txt` files recursively into **one flat global dictionary**, folder boundaries (`Translation/Characters/100101_Hiyori/...`) do not scope keys at runtime. Mimi's compiler runs in **two deterministic phases**:

1. **Phase 1 — Global Key Aggregation:**
   * Collect all active `APPROVED`/`COMPILED` entries from `state.db`, plus scan all **unmanaged `.txt` files** currently in `D:\PriconneRe-TL` (e.g., UI strings, story menus) if `--tl-root` is provided.
   * Group every entry by exact `jp_xuat_key`.
2. **Phase 2 — Classification & Routing:**
   * **Unique Key (1 entry, no external collision):** Emit to its primary relational file (e.g., `Translation/Characters/<unit_id>_<Alias>/Skills.txt`, `Profile.txt`, `Home.txt`, `Guildhouse.txt`, or `Translation/Master/<Category>.txt`).
   * **Identical Multi-Use Key (2+ entries, identical `en_xuat_val`):** Consolidate automatically into a single entry under `Translation/Shared/` (e.g., `Shared/Shared_Skills.txt`, `Shared/Shared_Common.txt`) so the key exists **once** across the entire repo.
   * **Conflicting Multi-Use Key (2+ entries, differing `en_xuat_val` — OR conflict against an existing unmanaged `PriconneRe-TL` key):**
     * Check `global_key_overrides`. If an explicit approved override exists (`CONSOLIDATE_SHARED` or `MANUAL_CANONICAL`), emit the single canonical value to `Shared/` (or respect the unmanaged file if deferred).
     * Otherwise, **HARD BLOCK compilation (Exit 5)** — write zero partial output files and emit `workspace/reports/conflict_report.md` and `.json` listing every conflicting `entry_id`, `(unit_id, category)`, `jp_raw`, and competing `en_raw` values.
     * The maintainer resolves the conflict either by editing one/both translations into a context-neutral phrasing or recording a canonical override via `mimi conflicts resolve`.

### Misora-Style `PriconneRe-TL` Audit & Seeding Engine
Running `mimi audit-tl --tl-root D:\PriconneRe-TL` performs a non-destructive scan respecting `PriconneRe-TL`'s existing folder layout and `GEMINI.md` conventions:

* **Anomaly Classes Detected:**
  1. `DUPLICATE_IDENTICAL`: Same `jp_xuat_key` + same `en_xuat_val` repeated across files (maintenance bloat).
  2. `DUPLICATE_CONFLICT`: Same `jp_xuat_key` with conflicting `en_xuat_val` across files (live silent-overwrite bug in production).
  3. `BAD_ESCAPE`: Unescaped `=`, trailing lone `\`, raw control chars, or malformed `//` handling.
  4. `TAG_OR_PLACEHOLDER_MISMATCH`: Missing/broken NGUI `[FFBB00]`/`[-]`, broken Unity tags, dropped `{0}`/`%s`.
  5. `REGEX_DIRECTIVE`: `r:` or `sr:` entries isolated for human review (never auto-seeded into exact-match State DB).
  6. `UNMATCHED_IN_MASTER_DB`: Keys not present in current Master DB. Logged as `INFO` (never blindly flagged for deletion, since they often belong to Unity UI prefabs, Story scripts, or legacy events).
* **Safe Seeding (`mimi seed-tl`):**
  * Matches clean, conflict-free `PriconneRe-TL` keys against `source_entries.jp_xuat_key`.
  * Clean entries passing all deterministic validators seed as `APPROVED` (with `source_origin = 'PRICONNERE_SEED'`); entries with any lint warning or duplicate conflict seed as `FLAGGED` with the audit finding attached so legacy defects are fixed rather than propagated.
  * Computes exact real coverage: `% translated` and `% clean approved` per `(unit_id, category)` and per Phase C3 table.

---

## 5. Zero-Budget Multi-AI & Antigravity Execution Workflow

### Operational Loop: Moving 30–80 Entry Batches Across Gemini Pro, ChatGPT, and Qwen

To minimize copy-paste friction and avoid web UI output truncation, every batch is capped by both **entry count (30–80)** and **character budget (~8,000–12,000 source chars)**, grouped strictly by `(unit_id, category)` (or logical Phase C3 sub-group, e.g., Equipment IDs grouped by tier/type).

#### Step 1: Export Context-Rich Batch Packet (`mimi batch export`)
Mimi creates `workspace/batches/<batch_id>/` containing:
* `batch_manifest.json`: Exact ordered list of `entry_id`s, `jp_sha256`, and placeholder/tag signatures.
* `prompt_translate_gemini.md`: Ready to upload as a file attachment or paste into **Gemini Pro**:
  * **Character Voice Card:** Unit name/alias (`aliases.json`), guild, speech register notes, and already-approved `Profile` bio lines if present.
  * **Filtered Glossary:** Only the glossary terms and Cygames skill terms that actually match substrings in this batch (prevents prompt bloat).
  * **Sibling Few-Shot Context:** Up to 5–10 already-approved entries from the same character's base form (when translating a Summer/Princess costume variant) or adjacent skills for consistent naming.
  * **Delta Context:** For `NEEDS_RETRANSLATION` items, includes `prev_jp` and `prev_en` so Gemini adjusts only the changed clause.
  * **Strict Output Contract:**
    ```json
    [
      {"entry_id": "skill_data:1001001:description", "translation": "...", "review_note": ""}
    ]
    ```

#### Step 2: Primary Translation & Deterministic Validator Gate (Gemini Pro → Mimi)
1. Upload/paste `prompt_translate_gemini.md` to **Gemini Pro**; save the JSON array response to `draft_gemini.json`.
2. Run `mimi batch import --batch-id <id> --stage draft --input draft_gemini.json`.
3. **Deterministic Validator Checks (all automated):**
   * Valid JSON array, exact schema keys (`entry_id`, `translation`, `review_note`).
   * **Exact `entry_id` set parity:** zero missing IDs, zero duplicates, zero hallucinated IDs.
   * Non-empty translations; no unauthorized `r:`/`sr:` directives.
   * Exact placeholder multiset (`{0}`, `%s`, `{{A}}`) and NGUI/Unity tag signature match.
   * **Numeric Mechanics Check (Warning/Soft-Gate for Skill Effects):** Flags if numbers/percentages in `jp_raw` (e.g., `30%`, `12秒`) vanish or change in `translation`.
   * **Untranslated Kana/Kanji Leakage Check:** Flags residual Hiragana/Katakana/Kanji (excluding allowlisted symbols like `★`, `♪`, `…`).
   * **XUAT Codec Round-Trip Check:** Verifies clean encode/decode.
4. **Surgical Error Recovery:** If 3 of 60 entries fail validation, Mimi does **not** discard the 57 valid drafts or force a full re-run. It saves a partial staging result and emits `repair_prompt.md` containing **only the 3 failed entries + exact validator error messages**. Fixing and re-importing merges cleanly and transitions the batch to `DRAFTED`.

#### Step 3: Primary QA Review (ChatGPT)
1. Run `mimi batch export-qa --batch-id <id>` to emit `prompt_qa_chatgpt.md`.
2. Includes `entry_id`, `jp_raw`, `draft_en`, linked `skill_action` numeric/mechanics context (when category is skills), and any soft warnings from the validator.
3. Upload/paste into **ChatGPT** with instructions to verify JP fidelity, skill mechanics accuracy, lore/glossary alignment, and natural American English tone, returning the same strict JSON array format (populating `review_note` wherever a fix or uncertainty exists).
4. Import via `mimi batch import --batch-id <id> --stage review --input qa_chatgpt.json` (re-runs the full deterministic validator gate).

#### Step 4: Targeted Escalation (Qwen) & Human Approval
* Do not waste solo maintainer time running every routine line through a third AI. Instead, run `mimi batch export-escalations --batch-id <id>` to extract **only** entries where:
  * ChatGPT added a non-empty `review_note` or flagged a nuance/idiom, OR
  * A global key collision requires a context-neutral phrasing, OR
  * Skill wording conflicts with `PriconneRe-TL` precedent.
* Feed that compact escalation pack (typically 2–10 entries) to **Qwen** for independent linguistic adjudication, import the result, inspect the compact human diff, and run `mimi review approve --batch-id <id>`.

### Engineering Execution: Google Antigravity (AG) + Git Worktrees + CI
1. **Plan-Before-Code Loop:** Draft a scoped `/plan` in Antigravity for one sub-task (e.g., `xuat/codec.py` + tests). Cross-review the plan briefly with ChatGPT/Qwen if it touches schema or collision logic.
2. **Isolated Git Worktrees:** Keep `main` clean at all times by running AG inside dedicated feature worktrees:
   ```bash
   git worktree add D:\Mimi-wt-stage1 -b feat/stage1-codec-and-state
   ```
3. **Local Test Gate:** AG runs `py -3.12 -m pytest` and `py -3.12 scripts/check_repo_hygiene.py` inside the worktree before opening a Draft PR.
4. **GitHub Actions CI (Windows + Ubuntu):** Every Draft PR runs:
   * `pytest` on `windows-latest` and `ubuntu-latest` (Python 3.12) against synthetic fixtures.
   * `scripts/check_repo_hygiene.py` (hard-fails on `.db`/`.cdb`/`.unity3d`/`.sig`, files greater than 1 MB, or raw Japanese Unicode blocks in committed code/tests).
5. **Fallback Mirror:** Run `py -3.12 scripts/sync_drive_backup.py` after each milestone merge to push a clean, workspace-free mirror to `My Drive > GitHub-Backup` for AI reviewers without GitHub access.

---

## 6. Phased Implementation Roadmap & 3-Character In-Game Pilot

### Dual-Tier Test Strategy
* **Tier 1 — Public CI (`tests/unit/`, `tests/integration/`):** Uses pure-Python synthetic SQLite builders generating miniature Master DBs in `tmp_path` using ASCII `\uXXXX` Unicode escapes. Zero copyrighted JP dialogue, zero binary DBs committed. Runs on every PR on Windows and Ubuntu.
* **Tier 2 — Local Private Verification (`tests/local_real_db/`):** Opt-in via `MIMI_REAL_DB_PATH=D:\Kyouka-Reference\sample\master.db` and `MIMI_TL_ROOT=D:\PriconneRe-TL`. Never runs on GitHub CI; validates real CDB table anchors, shared skill fan-out, audit performance, and real-world tag quirks.

### Incremental Stages (Stage 1 through Stage 5)

| Stage | Scope & Key Modules | Automated Verification | Definition of Done (Exit Criteria) |
| :--- | :--- | :--- | :--- |
| **Stage 1: Core Guardrails, State DB & XUAT Codec** | `db/readonly.py`, `db/state_store.py`, `xuat/codec.py`, `xuat/tags.py`, `config.py`, `scripts/check_repo_hygiene.py`, CI workflow | Unit tests proving zero `-wal`/`-shm` creation on read-only open, write-attempt rejection, progress handler abort, round-trip codec fuzzing, NGUI/Unity/placeholder/regex validation, corrupt-file `.corrupt.*.bak` recovery | Green CI on Windows + Ubuntu; hygiene script blocks test binary & JP literal; `mimi init` creates valid WAL `state.db` |
| **Stage 2: Relational Extractor, Delta Engine & `PriconneRe-TL` Auditor** | `db/anchors.py`, `db/extractor.py`, `domain/delta.py`, `domain/aliases.py`, `domain/glossary.py`, `xuat/indexer.py`, `xuat/auditor.py` | Synthetic relational DB tests (shared skills, RF replacements, Phase C3 tables), Delta tests (`UNCHANGED`/`NEW`/`CHANGED`/`REMOVED` + mass-removal abort), local Tier-2 run on `Kyouka-Reference/sample/` and `PriconneRe-TL` | Exact `entry_id` parity with Kyouka verified; real `PriconneRe-TL` audit report & baseline coverage metrics generated with zero mutations to input repos |
| **Stage 3: Zero-Budget Batcher, Validator Gate & Multi-AI Loop** | `workflow/packer.py`, `workflow/validator.py`, `workflow/importer.py`, `mimi batch`/`review` CLI commands | End-to-end synthetic batch export → malformed JSON / broken tag / dropped ID → surgical `repair_prompt.md` → clean re-import → QA review → `APPROVED` transition tests | One full synthetic character category completes `NEW → DRAFTED → REVIEWED → APPROVED` cleanly via CLI with repair-loop verified |
| **Stage 4: Collision Resolver, XUAT Compiler, Kyouka CLI Contract & 3-Char Pilot** | `xuat/collisions.py`, `xuat/compiler.py`, `cli.py` `--json-output` envelope + exit codes, **3-Character In-Game Pilot** | Collision unit tests (identical consolidation to `Shared/`, conflicting hard-block Exit 5, cross-repo `PriconneRe-TL` collision check), subprocess contract test from Kyouka-style caller, live in-game verification | All 3-Character Pilot Go/No-Go criteria passed (below); first clean Draft PR to `PriconneRe-TL` validated |
| **Stage 5: Phase C3 Scale-Out, Patch-Day Delta Drill & GUI-Ready API** | Batch templates for all 20 verified non-Story Phase C3 tables (items, equipment, EX equip, furniture, caravan, emblems, quests, missions), two-snapshot patch drill, clean internal service facade | Synthetic Phase C3 extraction/compile tests; local Tier-2 delta drill comparing two real Master DB snapshots; documentation complete | End-to-end patch update delta cleanly isolates only `NEW`/`CHANGED` strings without disturbing `COMPILED` entries; Phase C3 sample batch compiles cleanly |

### 3-Character In-Game Pilot Design & Exit Criteria
Choose **three structurally distinct characters** to expose real localization edge cases early rather than testing three trivial units:
1. **Mature Base Unit (with 6-Star & RF Skills):** Exercises `unit_skill_data_rf` level replacements, dense `unit_comments`/`room_unit_comments`, shared buff actions, and heavy overlap with existing `PriconneRe-TL` strings.
2. **Costume / Alt Variant of Character #1:** Exercises `unit_data` variant separation (proving Mimi groups by relational `unit_id`, never naive ID prefix guessing), `aliases.json` naming, sibling few-shot context injection, and cross-unit shared lines.
3. **Recent / Unseeded Unit with Complex Skill Tags:** Exercises cold-start `NEW` batching, NGUI `[FFBB00]`/`[-]` color tags, numeric placeholders, and multi-line UI wrapping inside skill panels.

**Hard Pilot Exit Criteria (Go/No-Go Gate Before Scaling):**
* **Zero Collisions:** Compiler passes with exit code `0` against both Mimi's own output and the full existing `D:\PriconneRe-TL` tree.
* **Codec & Tag Fidelity:** 100% of compiled lines pass `decode(encode(s)) == s` and zero validator warnings remain.
* **In-Game Verification (JP Client + XUAT):** All 3 characters checked in-game across Profile, Homescreen, Guildhouse, Skill tooltips, and RF variants — confirming intact NGUI color rendering, zero raw `{0}`/`\n`/`\=` artifacts, readable line wrapping, and zero accidental overrides of unrelated game menus.
* **Simulated Patch Resilience:** Running `ingest-db` against a modified copy of the snapshot (1 edited skill text, 1 added comment, 1 removed row) accurately yields `CHANGED`, `NEW`, and `REMOVED` without deleting translation memory.
* **PR Cleanliness:** Generated diff against `PriconneRe-TL` touches only intended character/shared `.txt` files with clean UTF-8 LF formatting and zero stray metadata files.

---

## 7. Risk Register, Hidden Traps & Concrete Mitigations

| # | Failure Mode / Hidden Trap | Impact | Concrete Engineering Mitigation |
| :--- | :--- | :--- | :--- |
| **1** | **XUAT Global Key-Space Silent Overwrites (including Cross-Repo Shadowing)** | Identical JP phrases (e.g., short buffs, `"完了"`, generic skill effects) silently overwrite each other at runtime depending on filesystem load order, corrupting unrelated menus or characters. | Two-phase global compiler aggregates all active `APPROVED` keys AND scans unmanaged `PriconneRe-TL` `.txt` files; consolidates identical JP+EN into `Shared/`; **hard-blocks (Exit 5)** with a Conflict Report on any conflicting EN value until resolved via `global_key_overrides` or rewording. |
| **2** | **Shared `skill_data` / `skill_action` & `unit_skill_data_rf` Duplication** | Grouping naively by unit duplicates shared skills across multiple character batches, causing different AI sessions to translate the same `skill_id` two different ways. | Normalize `source_entries` strictly by `(source_table, record_key, field_path)` and link units via `entry_relations`. Once an `entry_id` is in an active batch or `APPROVED`, subsequent character batches reference it as read-only context instead of re-translating it. |
| **3** | **CDB Schema Drift or Truncated Snapshot Causing Mass False `REMOVED`** | A Cygames schema change or botched CDB decode returning 0 rows for a table could archive thousands of active translations and wipe compiled output. | Port Kyouka's SHA-256 table anchor verification (`db/anchors.py`) + enforce a **mass-removal circuit breaker** (default: abort transaction if greater than 20% of a table's active rows disappear unless `--allow-mass-removal` is passed). |
| **4** | **Accidental Mutation or Sidecar Creation on Read-Only Master DBs** | Opening `master.db` normally in SQLite can create `-wal`/`-shm` files or modify header bytes, breaking Kyouka provenance hashes. | Centralize all Master DB access in `db/readonly.py` enforcing URI `file:<path>?mode=ro&immutable=1`, `PRAGMA query_only = ON`, and `set_progress_handler`. CI unit test asserts exact directory listing and file SHA-256 before and after open. |
| **5** | **XUAT Codec & NGUI Tag Edge Cases (`//`, `=`, `[EX]` vs `[FFBB00]`)** | Naive regex/replace corrupts literal `=` in math/flavor text, treats literal `[EX]` as a broken NGUI tag, or lets `//` truncate a translation mid-sentence. | Single-pass `TextHelper.cs`-faithful encoder/decoder with mandatory round-trip check; strict hex/tag allowlist for NGUI parsing (`[RRGGBB]`/`[RRGGBBAA]`/`[-]`); property-based tests covering tricky escapes and mixed brackets. |
| **6** | **AI Output Truncation, Hallucinated IDs, Dropped Numbers, or `r:` Regexes** | Web UIs occasionally drop the last 5 items of an 80-line batch, alter a `30%` buff to `20%`, hallucinate an `entry_id`, or emit `r:` regex hacks. | Cap batches by both entry count (30–80) and character ceiling; deterministic validator enforces 100% `entry_id` set parity, bans `r:`/`sr:`, checks numeric literal parity in skill descriptions, and generates surgical repair packets for failed rows only. |
| **7** | **State DB / Config Corruption on Crash or Windows File Lock** | Mid-write interruption corrupts JSON configs or SQLite state, risking silent loss of weeks of reviewed translations. | SQLite WAL + `PRAGMA integrity_check` on startup; atomic write-to-temp + `os.replace` for all JSON files; any unreadable/corrupt file is quarantined to `.corrupt.<UTC>.bak` and Mimi exits fail-closed (Exit 6) without overwriting. |
| **8** | **Copyrighted JP Dialogue or Game Binary Leakage to Public GitHub** | Committing real JP lines in unit tests or accidentally staging `state.db`/`master.db` violates repo hygiene and copyright boundaries. | Strict `.gitignore` + `scripts/check_repo_hygiene.py` enforced locally and in GitHub Actions CI, blocking `.db`/`.cdb`/`.unity3d`/`.sig` files and raw Japanese Unicode characters in `src/` and `tests/` (forcing ASCII `\uXXXX` synthetic fixtures). |

---

## 8. Critical Design Trade-Offs & Decisions to Lock Before Stage 1

| # | Decision Fork | Options Considered | Recommendation & Rationale |
| :--- | :--- | :--- | :--- |
| **1** | **`entry_id` Format Parity** | **(A)** Match Kyouka's deterministic `(source_table, record_key, field_path)` format verbatim vs. **(B)** Invent a new Mimi-specific UUID/hash | **Lock (A) + `entry_id_version = "v1"` metadata.** Preserves direct 1:1 traceability between Kyouka exports, provenance logs, and Mimi's State DB with zero mapping glue. |
| **2** | **State DB Persistence Model** | **(A)** Pure SQLite (`state.db`) vs. **(B)** JSONL files in Git vs. **(C)** SQLite primary + optional JSONL export | **Lock (C).** SQLite gives ACID transactions, relational joins, and instant global collision queries; optional JSONL export provides human-readable backups without polluting Git with JP text. |
| **3** | **Initial Status for Seeded `PriconneRe-TL` Entries** | **(A)** Import all as `APPROVED` vs. **(B)** Import all as `REVIEWED` vs. **(C)** Clean entries as `APPROVED` (`PRICONNERE_SEED`), anomalous/conflicting entries as `FLAGGED` | **Lock (C).** Avoids forcing the maintainer to manually re-approve thousands of already-valid community lines while strictly quarantining legacy tag/escape/collision bugs before recompilation. |
| **4** | **Cross-Unit Shared Key Placement** | **(A)** Dedicated `Translation/Shared/` folder vs. **(B)** Keep key in first alphabetical character file vs. **(C)** Duplicate across character files | **Lock (A).** Option (C) invites silent runtime drift; Option (B) creates confusing cross-character PR diffs. Consolidating identical multi-use keys into `Translation/Shared/` keeps every PR cleanly scoped. *(Verify exact folder naming against `PriconneRe-TL/GEMINI.md` in Stage 2.)* |
| **5** | **Code Reuse from `Kyouka` & `Misora`** | **(A)** Local editable path / Git submodule dependency vs. **(B)** Clean adapted port inside `src/mimi/` | **Lock (B).** Guarantees 100% standalone operation, clean Windows + Ubuntu CI without private cross-repo checkouts, and isolation from upstream refactors. Tag ported modules with upstream commit/version comments. |
| **6** | **AI Batch Transport Format** | **(A)** Clipboard-only raw text vs. **(B)** File-upload `.md`/`.json` packs vs. **(C)** Hybrid (`.md` prompt + `.json` file import, optional clipboard flag) | **Lock (C).** Generating a clean `prompt_*.md` file lets you either drag-and-drop into Gemini Pro / ChatGPT / Qwen or copy-paste, while accepting a saved `.json` file on import prevents terminal escaping issues on Windows. |

### Pre-Stage 1 Owner Sign-Off Checklist
Lock these 5 concrete inputs before creating the Stage 1 Antigravity `/plan` and worktree:
- [ ] **Confirm `PriconneRe-TL` Target Directory Layout & Header Conventions:** Verify exact relative paths (e.g., `Translation/Characters/<unit_id>_<Alias>/`, `Translation/Shared/`, `Translation/Master/`) and whether `PriconneRe-TL/GEMINI.md` allows or forbids `//` provenance comments in compiled `.txt` files.
- [ ] **Confirm Exact `entry_id` Formula from `Kyouka/src/translation_export.py`:** Pin the exact separator/normalization/hashing function so Stage 1 schema and Stage 2 extractor match Kyouka byte-for-byte.
- [ ] **Confirm Unmanaged `PriconneRe-TL` Scope:** Identify which folders in `PriconneRe-TL` Mimi will **own/compile** versus which folders are **read-only collision-check zones** (e.g., UI prefabs, Story scripts, manual regex files).
- [ ] **Select the 3 Pilot Characters:** Name the exact 3 `unit_id`s (1 mature 6-star/RF unit, 1 costume variant of that unit, 1 recent/unseeded complex-skill unit) for the Stage 4 pilot.
- [ ] **Approve Exit Codes & Subprocess Envelope Schema:** Confirm the JSON envelope and exit codes (`0, 2, 3, 4, 5, 6`) match what `Kyouka-Asset-Explorer-Beta` expects when calling Mimi.