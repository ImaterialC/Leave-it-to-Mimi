# RFC-0001: Mimi Translation Toolkit (`ImaterialC/Leave-it-to-Mimi`) — Master Architecture & ADR Baseline

- **Repository:** `ImaterialC/Leave-it-to-Mimi` (`D:\Leave-it-to-Mimi`)
- **Python Package / CLI:** `mimi` (`py -3.12 -m mimi`)
- **Runtime Baseline:** Python 3.12 stdlib-first (Windows 64-bit workstation; CI on `windows-latest` + `ubuntu-latest`)
- **Budget & Operating Model:** $0 paid LLM API spend; local-first SQLite State DB; human-approved XUAT `.txt` compilation
- **Synthesized From:** Multi-AI planning census in [`DraftPlan/`](../DraftPlan/) (`Neon.md`, `Qwen.md`, `Carbon_mimi_strategic_development_plan.md`, `GPT6.0Mimi-Strategic-Development-Plan.md`) + Independent Red-Team Audits & Upstream Inspection (Rev 2)
- **Status:** Draft PR #1 Updated (All Audit BLOCKER & HIGH Findings Addressed — Ready for Final Verification)

---

## 1. Mission & Hard Ecosystem Boundaries

**Core Thesis:** Mimi is a deterministic localization build system backed by a single local SQLite State DB, where web-based LLMs act strictly as stateless linguistic workers behind schema-validated JSON contracts.

| Repository | Owned Responsibility | Non-Negotiable Boundary |
| :--- | :--- | :--- |
| `ImaterialC/Kyouka-Asset-Explorer-Beta` (v1.0.109, `86e58796`) | Read-only dataminer; decrypts Coneshell V3 `0003.cdb` into `master_cdb_derived.db` + `cdb_master_provenance.json` | Permanently read-only; must cleanly close/checkpoint and atomically publish derived DB before invoking Mimi via CLI subprocess (zero shared Python imports) |
| `ImaterialC/Leave-it-to-Mimi` | Read-only DB extraction, State DB, Delta engine, `PriconneRe-TL` audit/seeding, AI batching, 7-Gate validator, global collision gate, XUAT `.txt` compiler | Never edits `.unity3d` story bundles, never patches `master.db`/`.cdb`, never commits game binaries or copyrighted JP dialogue |
| `ImaterialC/Misora-Editor` (`29dc964`) | Downstream `.unity3d` visual novel story editor | Out of scope for Mimi; upstream reference for atomic encoding/XUAT/NGUI logic only (`core/security.py` is DPAPI secret encryption and is not used) |
| `ImaterialC/PriconneRe-TL` (`404a2271`) | Production community XUAT `.txt` repository (`src/BepInEx/Translation/en/Text/...`, `src/BepInEx/config/AutoTranslatorConfig.ini`) | Receives strictly `APPROVED`, collision-free XUAT `.txt` files via human PRs; never stores State DBs, raw DBs, or work queues |
| `ImaterialC/Kyouka-Reference` | Local private fixtures (`sample/master.db`, `sample/masterdata_master_0003.cdb`) | Local-only verification target; never referenced or uploaded in public CI |

### Verified `PriconneRe-TL` Target Layout (Snapshot `404a2271`)
Inspection of `ImaterialC/PriconneRe-TL` confirms the live XUAT translation root is **`src/BepInEx/Translation/en/Text/`**, accompanied by `src/BepInEx/config/AutoTranslatorConfig.ini` (notably `IgnoreWhitespaceInDialogue=True`, `MinDialogueChars=0`, `CacheWhitespaceDifferences=False`), `src/BepInEx/Translation/en/RedirectedResources/`, and `.gdrive-sync-filter`. Existing `Text/` contains domain directories (`Character/`, `GuildHouse/`, `Home Screen/`, `Item/`, `Ex Equip/`, `Caravan/`, `Enemy/`, `Mission/`, `Story/`, `System/`), top-level UI files, special formatting/directive files (`_01.font.txt`, `_01.resizer.txt`, `_02.resizer.txt`), `en_story_titles.txt`, and stray backup artifacts (`*.txt.bak2`). Mimi's indexer and compiler must mirror the pinned XUAT runtime loader (`TextTranslationCache.GetTranslationFiles()`): scanning recursive `*.txt` **and** `*.zip` archives, excluding `*resizer.txt` and non-`.txt` backup artifacts (`*.txt.bak2`), and handling special directive/font/substitution files per `CODEC_SPEC.md`.

---

## 2. Repository Structure & Module Reuse Map

Runtime state, Master DB copies, AI batch packs, audit reports, and compiled staging trees live inside a single `.gitignore`d runtime directory (`workspace/` in the main worktree, overridable via `--workspace` / `--state-db`) so Git stays copyright-safe and Antigravity feature worktrees never fork the State DB.

```text
Leave-it-to-Mimi/
├── .github/workflows/ci.yml           # Windows + Ubuntu (Python 3.12): hygiene + ruff + pytest
├── .gitignore                         # Blocks workspace/, *.db, *.db-*, *.sqlite*, *.cdb, *.unity3d, *.sig
├── pyproject.toml                     # Python >=3.12; runtime stdlib-only; dev: pytest, hypothesis, ruff
├── README.md
├── VENDOR.md                          # Provenance for adapted Kyouka/Misora modules (repo, commit, diff)
├── config/
│   ├── adapters_derived_v1.json       # Stage 1: anchor-only table/PK/slot-family spec; Stage 2: per-field allowlist + unescape_db_newlines flag
│   ├── routing_rules.json             # Canonical XUAT output paths & per-field visible UI char budgets
│   ├── aliases.json                   # Stage 2: Kana/Romaji aliases (ASCII \uXXXX escapes)
│   └── glossary.json                  # Stage 2: Cygames codenames, mechanics, magnitude lexicon (ASCII \uXXXX escapes)
├── docs/
│   ├── RFC-0001-mimi-architecture.md
│   ├── CLI_CONTRACT.md                # Stage 1: Subprocess JSON envelope v1 & exit codes (for Kyouka)
│   ├── CODEC_SPEC.md                  # Stage 3: XUAT TextHelper.cs + PriconneRe-TL fork truth table
│   ├── RUNBOOK.md                     # Stage 4: Solo maintainer zero-budget batch loop
│   └── adr/                           # ADR-0001 through ADR-0010
├── schemas/
│   ├── cli_envelope.v1.schema.json    # Stage 1
│   ├── ai_batch_response.v1.schema.json
│   └── batch_manifest.v1.schema.json
├── scripts/
│   ├── check_repo_hygiene.py          # Stage 1: Pre-commit & CI blocker
│   └── verify_private_samples.py      # Stage 2+: Local-only verifier for D:\Kyouka-Reference\sample\ & PriconneRe-TL
├── src/mimi/
│   ├── __init__.py
│   ├── __main__.py                    # `py -3.12 -m mimi`
│   ├── cli.py                         # Argparse CLI + `--json` UTF-8 stdout envelope (including Exit 1 & Exit 2 errors)
│   ├── exit_codes.py                  # Stable contractual exit codes (0..8)
│   ├── config.py                      # Fail-closed config loader, path/reparse guards, atomic UTF-8 writer
│   ├── masterio/
│   │   ├── readonly.py                # Sole Master DB connection factory (ro+immutable, query_only, watchdog)
│   │   ├── schema_probe.py            # Structural table/PK anchor verifier + dynamic column-family slot detector
│   │   └── adapters/
│   │       ├── base.py
│   │       ├── derived_v1.py          # Stage 2: full relational extraction adapter (`master_cdb_derived.db`)
│   │       └── master_v1.py           # Future: added only after separate verification
│   ├── extract/
│   │   ├── entry_id.py                # Stage 1: Byte-identical port of Kyouka `translation_export.py` ID + `_record_key`
│   │   ├── db_text.py                 # Stage 2: Separates `raw_text` vs `key_text` using per-field `unescape_db_newlines`
│   │   ├── relations.py               # Stage 2: Verified SQLite joins: Unit->Profile/Home/Room/Skill->Action->RF
│   │   └── catalog.py                 # Stage 2: Allowlisted Story Metadata & Phase C3 non-Story tables
│   ├── state/
│   │   ├── db.py                      # Stage 1: SQLite WAL SSOT, `busy_timeout`, `quick_check`/`integrity_check`, quarantine
│   │   ├── migrations/
│   │   │   ├── 0001_init.sql          # Stage 1: Foundation tables only
│   │   │   └── 0002_workflow.sql      # Stage 2+: Relational, workflow, batch, external key & compile tables
│   │   ├── transitions.py             # Stage 2: Single transactional state-machine service + `state_events`
│   │   └── export_jsonl.py            # Stage 2: Regenerable plain-text JSONL backup/audit snapshot
│   ├── delta/
│   │   ├── engine.py                  # Stage 2: Two-transaction `PREPARING -> COMPLETE` Delta + mass-removal breaker
│   │   └── reports.py
│   ├── xuat/
│   │   ├── codec.py                   # Stage 3: Fork-pinned `ReadTranslationLineAndDecode` + writer + `//` & `%3D` hard-blocks
│   │   ├── lookup_forms.py            # Stage 3: 4-form XUAT runtime whitespace lookup modeling
│   │   ├── tags.py                    # Stage 3: NGUI (`[RRGGBB]`/`[-]`), Unity rich text, placeholders, `visible_len`
│   │   ├── indexer.py                 # Stage 3: Recursive `.txt`/`.zip` loader parity (excludes `*resizer.txt`, `*.bak2`)
│   │   ├── auditor.py                 # Stage 3: Misora-style anomaly, dual coverage, and safe seeder
│   │   ├── collisions.py              # Stage 3: 4-class global key-space aggregator (Mimi ∪ external_keys)
│   │   └── compiler.py                # Stage 4: Two-phase APPROVED-only staged emitter + parse-back verification
│   └── workflow/
│       ├── glossary_matcher.py        # Stage 4: Substring-filtered glossary & magnitude injection
│       ├── batch_builder.py           # Stage 4: 30-80 entry + ~12k char bounded packs with context & diff hints
│       ├── validator.py               # Stage 4: 7-Gate deterministic validator + surgical micro-repair generator
│       ├── review.py                  # Stage 4: ChatGPT QA / Qwen escalation ingestion & human approval CLI
│       └── clipboard_win.py           # Stage 4: Zero-dependency Win32 `ctypes` UTF-16LE clipboard helper
└── tests/
    ├── fixtures/synthetic_master.py   # Pure-Python synthetic SQLite DB builder (ASCII \uXXXX only)
    ├── golden/codec_vectors.json      # Stage 3: ASCII/\uXXXX XUAT truth-table vectors
    ├── unit/
    └── integration/
```

---

## 3. Data Model, State Machine & Delta Engine

### 3.1 Authoritative Store, Contention & Fail-Closed Quarantine (`ADR-0001`)
* **Storage:** One local SQLite database (`workspace/state/mimi_state.sqlite3`) opened with `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA synchronous = FULL`, and `PRAGMA busy_timeout = 5000` (5-second bounded wait + bounded retry on `BEGIN IMMEDIATE`). If write lock contention persists beyond `busy_timeout`, Mimi exits cleanly with **Exit `8`** (never conflated with Master DB Exit `3` or Corruption Exit `6`).
* **No Silent Creation:** All non-`init` commands open an existing State DB via SQLite URI `?mode=rw` (failing closed if missing instead of silently creating an empty DB on a typo'd `--state-db` path). Only `mimi init` may create a new State DB.
* **Integrity Checks:** Run `PRAGMA quick_check` on normal open; run full `PRAGMA integrity_check` on `mimi init`, post-ingest verification, and `mimi doctor`.
* **Windows-Safe Quarantine Protocol (Exit `6`):**
  1. Stop new writes and **close all open SQLite connections** first (prevents Windows `WinError 32`).
  2. Generate a colon-free microsecond UTC token: `YYYYMMDDTHHMMSSffffffZ` (prevents Windows `WinError 123` and rename collisions).
  3. Atomically rename `mimi_state.sqlite3` **together with any present `-wal`, `-shm`, and `-journal` sidecars** as one recoverable set under `.corrupt.<UTC>.bak` (prevents stale WAL replay onto any future DB at that path).
  4. For **tracked repository configs** (`config/*.json`), fail closed with Exit `6` and copy (never rename in-place) to `workspace/quarantine/` so the Git worktree is never mutated; reserve in-place rename quarantine strictly for `workspace/` files.
* **Disaster-Recovery Exports:** Optional `mimi state export-jsonl` (Stage 2) writes sorted, regenerable plain-text JSONL snapshots under `workspace/exports/`.

### 3.2 Identity & Relational Separation (`ADR-0003`)
1. **Stable Locator (`entry_id`):** Byte-identical port of Kyouka `src/translation_export.py` (`86e58796`):
   ```python
   identity = "|".join((source_table, record_key, field_path))
   entry_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
   ```
   Where `record_key` matches `metadata_catalog.py._record_key` (`pk_col=val` for single PK; `col1=v1, col2=v2` ordered by `PRAGMA table_info` `pk` ordinal for composite PKs). `entry_id` never embeds JP text, translation text, or unit alias.
2. **Immutable Source Version (`source_version_id`) & `source_sha256`:**
   - `raw_text`: Exact verbatim SQLite string as stored in the Master DB.
   - `key_text`: Decoded runtime string received by XUAT, derived using an explicit per-field `unescape_db_newlines` boolean in `config/adapters_derived_v1.json` (never `NFKC`-normalized or `.strip()`ped).
   - **`source_sha256` Definition:** `SHA-256(key_text.encode("utf-8"))`.
   - `source_versions` enforces **`UNIQUE(entry_id, key_text)`** with a **non-unique lookup index** on `(entry_id, source_sha256)` so hash lookup is always paired with exact `key_text` equality. `source_versions.raw_text` captures the first-seen raw representation, while `snapshot_entries.raw_text` preserves every snapshot's verbatim raw representation; raw-only drift with identical `key_text` is logged in `state_events` (`RAW_REPRESENTATION_DRIFT`) without invalidating valid `APPROVED` runtime translations.
3. **Semantic Context Fingerprint (`context_sha256`):** Deterministic SHA-256 strictly over review-relevant semantic context: `(category, sorted_unit_relation_links, rf_replacement_metadata, min_ui_char_budget)`. Volatile display-only fields are never hashed.
4. **Many-to-Many Ownership (`units` + `entry_unit_links`):** `units` stores distinct `unit_data` forms (`unit_id` PK, `base_character_id`, metadata). Shared `skill_data` / `skill_action` rows produce **one** `entry_id` linked to *N* units via `entry_unit_links`; `unit_skill_data_rf` rows record explicit replacement precedence and batch alongside their base skill.

### 3.3 Core Tables & Migration Split
* **Stage 1 Foundation (`0001_init.sql`):**
  - `schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)`
  - `master_snapshots(snapshot_id PK, status CHECK(IN ('PREPARING','COMPLETE','FAILED')), db_sha256, schema_fingerprint, adapter_profile, provenance_json, run_hash, created_at, completed_at)` with **partial unique index**:
    ```sql
    CREATE UNIQUE INDEX uq_snapshots_complete_run_hash
      ON master_snapshots(run_hash) WHERE status = 'COMPLETE';
    ```
  - `snapshot_tables((snapshot_id, table_name) PK, row_count, pk_fingerprint, content_sha256, status)`
  - `entries(entry_id PK, source_table, record_key, field_path, presence CHECK(IN ('ACTIVE','REMOVED','ARCHIVED')), compile_policy CHECK(IN ('AUTO','EXCLUDE','SHARED_FORCE')), exclude_reason, UNIQUE(source_table, record_key, field_path))`
  - `source_versions(source_version_id PK, entry_id FK, raw_text, key_text, source_sha256, placeholder_sig, tag_sig, UNIQUE(entry_id, key_text), UNIQUE(source_version_id, entry_id))` + non-unique `INDEX(entry_id, source_sha256)`
  - `state_events(event_id PK, entity_type, entity_id, from_state, to_state, actor, reason, detail_json, created_at)`
* **Stage 2–4 Extensions (`0002_workflow.sql`+):**
  - `units(unit_id PK, base_character_id, name_jp, alias, ...)`
  - `snapshot_entries((snapshot_id, entry_id) PK, source_version_id, raw_text, delta_kind CHECK(IN ('NEW','UNCHANGED','CHANGED','REMOVED','RESTORED')), category, context_sha256, min_ui_char_budget, FOREIGN KEY(source_version_id, entry_id) REFERENCES source_versions(source_version_id, entry_id))`
  - `entry_unit_links((snapshot_id, entry_id, unit_id, relation_path, relation_role) PK, FOREIGN KEY(unit_id) REFERENCES units(unit_id))`
  - `translation_revisions(revision_id PK, entry_id, source_version_id, translation, origin, agent, validator_verdict CHECK(IN ('PASS','FAIL')), validator_report_json, created_at, UNIQUE(revision_id, entry_id, source_version_id), FOREIGN KEY(source_version_id, entry_id) REFERENCES source_versions(source_version_id, entry_id))`
  - `entry_work((entry_id, source_version_id) PK, status CHECK(IN ('NEW','NEEDS_RETRANSLATION','DRAFTED','FLAGGED','REVIEWED','APPROVED')), selected_revision_id, reviewed_context_sha256, approved_by, approved_at, FOREIGN KEY(source_version_id, entry_id) REFERENCES source_versions(source_version_id, entry_id), FOREIGN KEY(selected_revision_id, entry_id, source_version_id) REFERENCES translation_revisions(revision_id, entry_id, source_version_id))`
  - `review_events`, `batches`, `batch_items`, `external_keys`, `global_key_overrides(jp_xuat_key PK, canonical_en_raw, resolution_mode, external_removal_path, rationale, approved_by, updated_at)`, `audit_findings`
  - `compile_runs(compile_id PK, snapshot_id FK, status CHECK(IN ('OK','BLOCKED','FAILED')), manifest_sha256, created_at)`
  - `compile_items((compile_id, entry_id, source_version_id) PK, revision_id, context_sha256, output_path, key_text, en_text, emitted_en_sha256, FOREIGN KEY(revision_id, entry_id, source_version_id) REFERENCES translation_revisions(revision_id, entry_id, source_version_id))`

### 3.4 Lifecycle State Machine & Derived `COMPILED` View (`ADR-0005`)
```text
  [brand-new entry]  ──► NEW ──────────────────┐
                                               │ (7-Gate validator PASS)
  [CHANGED key_text] ──► NEEDS_RETRANSLATION ──┼──► DRAFTED ◄──► FLAGGED (lint/QA issue / repair)
                                                       │  ▲
                            (ChatGPT/Qwen QA PASS, or  │  │ (context_sha256 changed on patch)
                             clean seed 7-Gate PASS)   ▼  │
                                                    REVIEWED
                                                       │ (human `mimi approve`)
                                                       ▼
                                                    APPROVED ──► [v_compiled = derived SQL view]
```
* **Authoritative Current Snapshot:** All eligibility, coverage, and Delta queries define "current snapshot" strictly as `SELECT * FROM master_snapshots WHERE status = 'COMPLETE' ORDER BY snapshot_id DESC LIMIT 1`.
* **Derived `v_compiled` View:** Joins the latest `OK` `compile_runs` -> `compile_items` against current `COMPLETE` `snapshot_entries` and `entry_work`, requiring ALL of:
  1. `entries.presence = 'ACTIVE'` AND `entries.compile_policy != 'EXCLUDE'`
  2. `entry_work.status = 'APPROVED'`
  3. `entry_work.source_version_id = current_snapshot_entry.source_version_id`
  4. `entry_work.reviewed_context_sha256 = current_snapshot_entry.context_sha256`
  5. `entry_work.selected_revision_id = compile_items.revision_id` (and revision `validator_verdict = 'PASS'`)
  6. `compile_items.entry_id = entry_work.entry_id AND compile_items.source_version_id = entry_work.source_version_id`
  This guarantees re-approving a new revision (`R1 -> R2`) immediately marks `R2` uncompiled until a fresh compile emits `R2`.
* **Presence Lifecycle (`ACTIVE | REMOVED | ARCHIVED`):** Delta updates toggle `ACTIVE <-> REMOVED` (`RESTORED` returns `REMOVED -> ACTIVE`). `ARCHIVED` is strictly a manual maintainer command (`mimi entry archive`) for permanent retirement while keeping TM; `ARCHIVED` entries never auto-resurrect without explicit human unarchive.
* **`SHARED_FORCE` (`compile_policy`):** Strictly a file-routing hint forcing emission to `Shared/<domain>.txt`; it can **never** bypass Class B, C, or D collision blocks.

### 3.5 Fail-Closed Delta Engine & Read-Only Master DB Lock
1. **Master DB Read-Only Preflight & Producer Handshake:**
   - **Producer Contract:** Kyouka (or the user) MUST cleanly close/checkpoint and atomically publish `master_cdb_derived.db` before invoking Mimi (required because SQLite `immutable=1` skips lock/WAL coordination).
   - **Preflight & URI:** Reject symlinks/Windows reparse points along all path components; verify regular file + 16-byte `SQLite format 3\x00` magic; refuse immediately (Exit `3`) if `<db_name>-wal`, `<db_name>-shm`, or `<db_name>-journal` exists. Build URI strictly via `f"{Path(p).resolve(strict=True).as_uri()}?mode=ro&immutable=1"`. Enforce `PRAGMA query_only = ON` and bounded `set_progress_handler`.
   - **Post-Close Immutability Check:** Assert target DB `SHA-256` + `lstat()` size/mtime are identical before and after close, and confirm zero `<db_name>-wal`/`-shm`/`-journal` sidecars were created (do NOT diff full parent directory listings, which false-positive on shared folders like `D:\CDN\`).
2. **Schema & Dynamic Slot Probe:** Verify table/PK anchors against `config/adapters_derived_v1.json` and inspect `PRAGMA table_info` against numbered column families (`^main_skill_\d+$`, `^action_\d+$`, `^depend_action_\d+$`, `^sp_skill_\d+$`) to emit explicit `SCHEMA_DRIFT` warnings or abort (Exit `4`).
3. **Two-Transaction Snapshot Publication & Idempotent Re-Ingest:**
   - If a `COMPLETE` snapshot already exists with the same `run_hash`, return immediately as an idempotent no-op (**Exit `0`, `summary.noop = true`**).
   - On startup, mark any abandoned stale `PREPARING` rows as `FAILED`.
   - **Tx 1:** Insert `master_snapshots(status='PREPARING')` and commit.
   - **Read-Only Extract:** Extract and stage all tables/relations in private memory/staging (never mutating `entries.presence` or `snapshot_entries`). On any error, mark snapshot `FAILED` and exit.
   - **Tx 2 (`BEGIN IMMEDIATE`):** Evaluate mass-removal circuit breaker -> commit `snapshot_tables`, `entries`, `source_versions`, `snapshot_entries`, `entry_unit_links`, presence/status transitions, and flip `master_snapshots.status = 'COMPLETE'` atomically.
4. **Mass-Removal Circuit Breaker:** Compare per-table `removed_count` against `prev_active` (count of `presence = 'ACTIVE'` entries for that table in the latest `COMPLETE` snapshot). Skip when no prior `COMPLETE` snapshot exists or `prev_active < 20`. Abort Tx 2 with **Exit `4`** if `(prev_active >= 20 AND removed_count / prev_active > 0.20)` unless `--allow-mass-removal` is explicitly supplied.
5. **Exact Delta Rules (`NEW | UNCHANGED | CHANGED | REMOVED | RESTORED`):**
   - `UNCHANGED`: Active entry with identical exact `key_text` -> reuse `source_version_id`. If `context_sha256` changed, transition `APPROVED`/`REVIEWED` -> `DRAFTED` (logging `CONTEXT_CHANGED` in `state_events`, keeping `selected_revision_id` as candidate so stale context can never remain compile-eligible).
   - `NEW`: Unseen `entry_id` -> create `ACTIVE` + `NEW`. If an unambiguous identical `key_text` is already `APPROVED` elsewhere, offer `TM_EXACT_MATCH` candidate for review (never silent auto-approval).
   - `CHANGED`: Active entry with different exact `key_text` -> mint new `source_version_id` + `NEEDS_RETRANSLATION` work row; preserve old `key_text` + old `APPROVED` EN as diff hints.
   - `REMOVED`: Active entry absent from `COMPLETE` snapshot -> set `presence = 'REMOVED'`; preserve all revisions and history intact.
   - `RESTORED`: Previously `REMOVED` entry reappears in `COMPLETE` snapshot -> set `presence = 'ACTIVE'`; reuse prior `APPROVED` work row iff both `source_version_id` and `context_sha256` match, otherwise route through `CHANGED` (`NEEDS_RETRANSLATION`) or `CONTEXT_CHANGED` (`DRAFTED`).

---

## 4. XUAT Codec, Global Collision Gate & Misora-Style Audit

### 4.1 Reader-Faithful XUAT Codec Contract (`ADR-0007`)
Mimi separates **reader** (faithful port of fork-pinned `TextHelper.ReadTranslationLineAndDecode` for `indexer.py`/`auditor.py`) from **writer** (single-pass encoder for `compiler.py`), verified in Stage 3 against `PriconneRe-TL`'s shipped `Kevga/XUnity.AutoTranslator` fork + `src/BepInEx/config/AutoTranslatorConfig.ini`:
* **Reader Parity:** Supports `\\`, `\=`, `\n`, `\r`, **`\uXXXX`** (fail-closed on malformed/incomplete `\u`), retains `\` on unknown escapes, decodes legacy `%3D` -> `=` in both key & value, treats unescaped `//` as an inline comment (truncates value if after `=`, invalidates line if before `=`), rejects lines with `>= 2` unescaped `=`, skips empty key/value, splits CR/LF independently, and passes literal tabs through unmodified.
* **Encoding Hygiene:** Read external `PriconneRe-TL` files with **`utf-8-sig`** (strips Windows UTF-8 BOM cleanly without corrupting line 1's key); write compiled staging `.txt` files as UTF-8 (no BOM) + LF.
* **Hard Compile Blocks (Exit `7`):**
  - Literal **`//`** in key or value (`XUAT_DOUBLE_SLASH_UNVERIFIED`) until end-to-end fork round-trip is golden-proven.
  - Literal **`%3D`** in key or value (`XUAT_LEGACY_PERCENT3D_HAZARD`, because upstream writer does not escape `%` while reader decodes `%3D` -> `=`).
  - Decoded keys or AI outputs starting with **`r:`** or **`sr:`** regex directives, or empty translations.
* **Tag & Visible Length Validator (`xuat/tags.py`):** Exact multiset preservation for `{0}`, `{1}`, `%s`, `%d`, `{{A}}`; strict NGUI hex/format grammar (`[RRGGBB]`, `[RRGGBBAA]`, `[-]`, `[b]`/`[/b]`, ignoring literal `[EX]`/`[SP]`); balanced Unity rich-text tags; `visible_len(text)` strips invisible markup before checking `min_ui_char_budget`.

### 4.2 Four-Class Global Key-Space Collision Gate (`ADR-0008`)
* **Loader-Faithful External Discovery (`indexer.py`):** Mirrors `TextTranslationCache.GetTranslationFiles()`: scans recursive `*.txt` **and** inspects `*.zip` translation archives (fail-closed on unreadable `.zip`), excludes `*resizer.txt` (`_01.resizer.txt`, `_02.resizer.txt`) and `*.txt.bak2`, and records special files (`_01.font.txt`, `_Substitutions.txt`, preprocessors, `#set`/`#unset` directives, `//` comments, `r:`/`sr:` splitters) explicitly per `CODEC_SPEC.md`.
* **Exact 4-Form Whitespace Lookup (`lookup_forms.py`):** Computed over decoded `key_text` for the **full union `(Mimi candidates ∪ unmanaged external_keys)`**, matching `UntranslatedText.cs` + `AutoTranslatorConfig.ini` (`IgnoreWhitespaceInDialogue=True`, `MinDialogueChars=0`):
  1. `Original` (exact decoded string)
  2. `ExternallyTrimmed` (leading/trailing .NET whitespace removed)
  3. `InternallyTrimmed` (whitespace surrounding newlines trimmed per fork `TrimPerNewline` strategy)
  4. `FullyTrimmed` (both external and internal trim)
* **Deterministic Evaluation Order:** **`Class B -> Class C (union) -> Class D -> Class A`**:

| Order & Class | Condition | Deterministic Compiler Action |
| :--- | :--- | :--- |
| **1. Class B** | Same exact `key_text` + **conflicting** `en_text` within Mimi candidates | **HARD BLOCK (Exit `5`)** — zero `--force` escape hatch; emit `conflict_report.{md,json}` |
| **2. Class C** | Distinct raw keys across **`Mimi ∪ external_keys`** colliding under any of the 4 whitespace lookup forms with conflicting `en_text` | **HARD BLOCK (Exit `5`)** — prevents silent runtime overwrite |
| **3. Class D** | Candidate exact `key_text` exists in unmanaged `PriconneRe-TL` (`external_keys`) | If identical `en_text`: mark baseline-satisfied (do NOT emit duplicate). If differing `en_text`: **HARD BLOCK (Exit `5`)**; resolving via `global_key_overrides` requires a staged removal instruction for the conflicting unmanaged line + re-audit confirming removal before compile passes |
| **4. Class A** | Same exact `key_text` + identical `en_text` across `>= 2` Mimi entries/units (and not already baseline-satisfied by Class D) | Consolidate to **one** line under `Shared/<domain>.txt` using deterministic **lexicographic-min category tie-break** recorded in manifest |

### 4.3 `PriconneRe-TL` Audit & Safe Seeding (`ADR-0006`)
* **Stage 3 (`mimi index-tl`, `mimi seed-tl`, `mimi check-collisions`, `mimi check-codec`):**
  - `mimi index-tl --tl-root D:\PriconneRe-TL` scans read-only using loader-faithful discovery (`.txt` and `.zip` with streaming byte/member caps, strict CR/LF/CRLF line splitting, `#set`/`#unset` scope tracking, `external_regex_rules` persistence for `r:`/`sr:`, and `%3D` hazard provenance) and emits structured anomaly findings (`DUPLICATE_IDENTICAL`, `DUPLICATE_CONFLICT`, `BAD_ESCAPE`, `REGEX_DIRECTIVE`, `PERCENT3D_HAZARD`, `MALFORMED_LINE`). Empty or non-TL directories fail closed unless `--allow-empty` is supplied.
  - `mimi seed-tl` performs **conservative Stage 3 seeding**: exact `key_text` match against **`UNMANAGED`, unscoped** `external_keys` only, skipping `EXCLUDE`-policy entries, `%3D`-sourced keys, ambiguous duplicates, codec hazards, placeholder/tag mismatches, and Class B/C/D (including `r:`/`sr:`) collision preflight conflicts. Clean candidates land strictly in **`DRAFTED`** (`origin = 'PRICONNERE_SEED'`) and are **never** promoted to `REVIEWED` or `APPROVED`.
* **Stage 4 (`mimi tl audit` & Full 7-Gate Seeding Upgrade):**
  - Extends auditing with dual coverage metrics (**entry coverage** AND **unique-JP-key coverage**) and upgrades seeding to run every candidate through the **full 7-Gate deterministic validator** (`FLAGGED` on failure/anomaly/collision; `REVIEWED` with `validator_verdict = 'PASS'` on clean pass), enabling explicit human bulk promotion via `mimi approve --import-run <id> --clean-only` (with recorded spot-check audit event) without bypassing the `REVIEWED -> APPROVED` invariant.

---

## 5. Zero-Budget Multi-AI Workflow & CLI Contract v1

### 5.1 Solo-Maintainer Batch Loop ($0 Paid API, `ADR-0009`)
1. **Pack (`mimi batch create`):** 30–80 entries AND `<= 12,000` JP chars per `(unit_id, category)` (or `SHARED:<category>`). Injects Character Voice Card, substring-filtered glossary, approved base-unit sibling examples, `min_ui_char_budget`, and `prev_jp` + `prev_en` diff hints for `CHANGED` rows. Supports file upload and zero-mojibake Windows UTF-16LE clipboard (`--clipboard`).
2. **Primary Translation (Gemini Pro Web):** Strict JSON array `[{"entry_id": "...", "translation": "...", "review_note": ""}]`.
3. **7-Gate Deterministic Validator (`mimi batch import`):** (1) Strict JSON (strips at most one outer ```` ```json ```` fence; rejects duplicate keys, extra props, unknown/duplicate IDs, empty translations); (2) exact placeholder multiset + balanced NGUI/Unity tags; (3) codec round-trip + zero `r:`/`sr:`/`//`/`%3D`/control chars; (4) residual CJK/kana & `\uFFFD` hygiene; (5) numeric & magnitude fidelity check; (6) `visible_len <= min_ui_char_budget`; (7) locked glossary term check.
4. **Surgical Micro-Repair:** Passing entries stage cleanly; failed entries trigger a compact `repair_prompt.md` with exact error codes (max 2 retries before `--origin human`).
5. **Tiered QA & Human Approval:** ChatGPT (Primary QA; edits re-pass all 7 gates) -> Qwen (Escalation only on `ISSUE:`, idioms, glossary/Class B disputes) -> Maintainer (`mimi approve`).

### 5.2 CLI & Kyouka Subprocess Contract v1 (`docs/CLI_CONTRACT.md`)
```powershell
py -3.12 -m mimi --json db inspect --master-db "D:\CDN\master_cdb_derived.db"
py -3.12 -m mimi --json ingest --master-db "D:\CDN\master_cdb_derived.db" --provenance "D:\CDN\cdb_master_provenance.json" --state-db "D:\Leave-it-to-Mimi\workspace\state\mimi_state.sqlite3"
```
* **`stdout` (with `--json`):** Single UTF-8 JSON object conforming to `schemas/cli_envelope.v1.schema.json` (`contract_version: 1`, `ok`, `command`, `exit_code`, `summary`, `warnings`, `errors`, `artifacts`). `sys.stdout.reconfigure(encoding="utf-8")` enforced at startup.
* **Guaranteed JSON Error Envelopes:** Custom `ArgumentParser.error()` override AND top-level exception handler ensure that even Exit `1` (internal/OS errors) and Exit `2` (CLI usage errors) emit a valid v1 JSON envelope on `stdout` when `--json` is passed.
* **`stderr`:** Human-readable logs only.
* **Contractual Exit Codes (`src/mimi/exit_codes.py`):**
  - `0`: Success (including idempotent no-op re-ingest: `summary.noop = true`)
  - `1`: Unexpected internal or OS error
  - `2`: CLI usage / argument error or illegal state transition
  - `3`: Master DB read-only / sidecar / reparse / timeout / immutability failure
  - `4`: Schema drift or mass-removal circuit breaker abort
  - `5`: Global XUAT key collision hard-block (Classes B/C/D)
  - `6`: Corrupt State DB or config (fail-closed quarantine)
  - `7`: Deterministic validation gate or XUAT codec hard-block (`//`, `%3D`, malformed `\uXXXX`, `r:`/`sr:`)
  - `8`: State DB lock contention (`SQLITE_BUSY` / `SQLITE_LOCKED` after `busy_timeout`)

### 5.3 Antigravity (AG), Git Worktrees & Multi-AI Critique Loop
* Each stage begins with a GitHub Issue contract and an Antigravity `/plan` targeting a dedicated Git worktree (`D:\worktrees\mimi-stage1`), never mutating `main` directly and keeping `workspace/` exclusively in the main workspace.
* **CI (`windows-latest` + `ubuntu-latest`, Python 3.12):** `scripts/check_repo_hygiene.py` + `ruff check` + `pytest` over pure synthetic ASCII `\uXXXX` fixtures.
* **Critique Routing:** Unbiased code/contract critiques happen on **GitHub Issues and Draft PR comments** (GPT as code/contract critic, Neon for browser research & stage planning); Qwen receives offline text review packs.

---

## 6. Phased Roadmap & 3-Character In-Game Pilot

| Stage | Scope | Exit Criteria (Definition of Done) |
| :--- | :--- | :--- |
| **Stage 1: Foundation & Read-Only Guard** | Repo skeleton (`pyproject.toml`, `.github/workflows/ci.yml`), `scripts/check_repo_hygiene.py`, `docs/CLI_CONTRACT.md`, `schemas/cli_envelope.v1.schema.json`, `config/adapters_derived_v1.json` (anchor-only), `src/mimi/config.py`, `src/mimi/exit_codes.py`, `src/mimi/cli.py` (`init`, `db inspect` + JSON Exit 1/2 handling), `src/mimi/masterio/readonly.py`, `src/mimi/masterio/schema_probe.py`, `src/mimi/extract/entry_id.py`, `src/mimi/state/db.py` + `migrations/0001_init.sql` (foundation tables only) | Green Windows + Ubuntu CI; zero sidecars/mutation & Windows URI `#`/`?`/`%`/space tests proven; corrupt State DB (incl. WAL sidecars + colon-free UTC) & tracked config quarantine tested; `busy_timeout` / Exit 8 contract tested; `entry_id` parity vectors match Kyouka `translation_export.py` byte-for-byte |
| **Stage 2: Relational Extractor, State Transitions & Delta Engine** | `migrations/0002_workflow.sql`, `state/transitions.py`, `state/export_jsonl.py`, `masterio/adapters/derived_v1.py`, `extract/db_text.py` (per-field `unescape_db_newlines`), `extract/relations.py`, `extract/catalog.py`, `delta/engine.py` (two-tx `PREPARING -> COMPLETE`, idempotent no-op, mass-removal breaker) | Table-driven Delta tests (`NEW`/`UNCHANGED`/`CHANGED`/`REMOVED`/`RESTORED` + incomplete snapshot & context-change tests); composite FK integrity tests; local private check on `D:\Kyouka-Reference\sample\` proves full `entry_id` **set equality** against Kyouka export |
| **Stage 3: XUAT Codec, `PriconneRe-TL` Audit & Collision Gate** | Pin `PriconneRe-TL` fork `TextHelper.cs`, `TextTranslationCache.cs`, `UntranslatedText.cs`, `AutoTranslatorConfig.ini` in `docs/CODEC_SPEC.md`; `xuat/codec.py` (reader-faithful + `\uXXXX` + `//`/`%3D` blocks), `lookup_forms.py`, `tags.py`, `indexer.py` (`.txt`/`.zip`, excl. `*resizer.txt`/`*.bak2`), `auditor.py`, `collisions.py` (Class B -> C union -> D -> A) | Golden codec & property round-trip tests pass (incl. UTF-8 BOM, `\uXXXX`, `//`, `%3D`); read-only audit of `D:\PriconneRe-TL` produces clean anomaly + dual coverage report; Class C × D union & Class A tie-break traps proven |
| **Stage 4: Multi-AI Batcher, 7-Gate Validator & Compiler** | `workflow/glossary_matcher.py`, `batch_builder.py`, `validator.py` + surgical micro-repair, `clipboard_win.py`, `review.py`, `xuat/compiler.py` (staged atomic emit + parse-back proof + `v_compiled` revision binding), `docs/RUNBOOK.md` | Mutation tests prove all 7 gates catch bad JSON/IDs/tags/numbers/`r:`; `v_compiled` revision staleness (`R1 -> R2`) tested; byte-stable recompiles proven; Kyouka subprocess contract snapshot test green |
| **Stage 5: Mandatory 3-Character In-Game Pilot & Scale-Out** | Execute full loop on 3 structurally distinct units (1: mature base unit w/ 6-Star + RF skills, 2: costume variant of Unit 1, 3: recent unseeded unit w/ complex NGUI/placeholder skills); verify in-game with XUAT (clean auto-cache); run 2-snapshot patch simulation | In-game check confirms intact NGUI colors, live `{0}` numbers, RF variants, zero menu overwrites, clean XUAT log, clean revert on removal, and clean simulated patch delta; first production PR to `PriconneRe-TL` validated |
