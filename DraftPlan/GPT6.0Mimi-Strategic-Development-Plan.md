# Mimi Translation Toolkit — Strategic Development Plan

**Repository:** `ImaterialC/Mimi-Translation-Kit`  
**Target workspace:** `D:\Mimi-Translation-Kit`  
**Runtime baseline:** Python 3.12, Windows 64-bit; CI on Windows and Ubuntu  
**Operating model:** CLI-first, local-first, human-approved, zero paid LLM API spend  
**Document status:** Architecture proposal for pre-implementation review

---

## 1. Executive Summary & Architectural Philosophy

### 1.1 Core thesis

Mimi should be a **small, deterministic localization build system backed by one durable local SQLite state database**. It should not become a second game dataminer, a translation editor, a story-bundle patcher, a web automation framework, or a GitHub-based task tracker.

The architecture should have four sharply separated responsibilities:

1. **Master DB adapter and extraction:** read-only, schema-aware extraction from verified SQLite relations.
2. **State and change management:** immutable snapshots, stable source identities, translation history, review events, and JP-update deltas.
3. **Localization operations:** community XUAT ingestion, codec verification, context-rich AI handoff, deterministic validation, and audit reporting.
4. **Release compilation:** global-key conflict analysis followed by deterministic emission of approved XUAT files.

The system of record is Mimi's local State DB. The `PriconneRe-TL` repository is a publication target, not a queue, tracker, or database. AI agents are external language workers; they do not own status, identity, provenance, or release decisions.

### 1.2 Non-negotiable invariants

| Invariant | Enforcement point |
|---|---|
| Master DB is never modified | Dedicated read-only connection factory; immutable URI; `query_only`; file/sidecar checks; before/after hashes |
| Extraction is relation-driven | Explicit adapter SQL and relation profiles; no numeric-prefix grouping or inferred ownership |
| An entry has a stable source identity | Deterministic ID from `(source_table, record_key, field_path)` |
| A translation applies to an exact JP version and reviewed context | Translation revisions bind to `source_version_id`; review binds to context hash |
| State loss is never silent | SQLite integrity checks, versioned schema, backup/quarantine behavior, explicit recovery |
| AI output is untrusted input | Strict JSON parser, exact batch membership, deterministic text/tag/codec validation |
| XUAT keys are globally unique at runtime | Recursive global key-space audit across all `.txt` files before compilation |
| Only approved, current-source entries compile | Compiler eligibility query and final revalidation |
| No game binaries or copyrighted JP dialogue enter the public Mimi repo | Repository hygiene checks and synthetic CI fixtures |
| No paid API or ToS-violating automation | Manual app/web copy-paste workflow only; no cookies, browser scraping, or unofficial wrappers |

### 1.3 Architectural principles

- **Reuse proven code, but not runtime coupling.** Port small, understood modules from Kyouka and Misora into Mimi-owned packages. Mimi must not import source files by reaching into sibling repositories or require those repositories to be installed.
- **Prefer explicit adapters over heuristics.** A schema profile states which tables, keys, relations, and fields are supported. Unknown schema shape is a hard compatibility failure, not an invitation to guess.
- **Separate stable identity from current source text.** `entry_id` identifies a source location. A separate `source_version_id` identifies the exact JP value and therefore the translation's applicability.
- **Keep source facts immutable.** Snapshots, revisions, imported community lines, review events, and compile manifests are append-only or versioned. Corrections create new records rather than erasing history.
- **Make failures inspectable.** Commands produce machine-readable outcomes, deterministic reports, and actionable error codes. No silent fallback, automatic translation, forced conflict resolution, or destructive cleanup.
- **CLI first; GUI only after the CLI contract is stable.** A future GUI should call the same application services and never become a second implementation of state transitions.

### 1.4 Scope boundaries

**In scope:** character/profile and related metadata, homescreen and guildhouse text, skills, skill effects, RF skill variants and level replacements, story *metadata only*, and approved non-Story Phase C3 text domains such as items, equipment, EX equipment, furniture, caravan, emblems, quests, and missions.

**Out of scope:** Story dialogue/script extraction, `.unity3d` editing, asset patching, repacking, modifying `master.db`, modifying `.cdb` files, and replacing any responsibility of Kyouka or Misora. Mimi consumes a Master DB snapshot produced by the existing dataminer and publishes XUAT text files only.

The implementation should begin from the inventory in this request. Before porting any module, the implementation owner must inspect its actual source, tests, license, and call dependencies. The inventory is not a substitute for a code-level compatibility review.

---

## 2. Proposed Repository Structure, Module Reuse Map & CLI Contract

### 2.1 Proposed repository layout

```text
Mimi-Translation-Kit/
├─ pyproject.toml
├─ README.md
├─ LICENSE
├─ .gitignore
├─ .gitattributes
├─ config/
│  ├─ masterdb_profiles.json       # Verified schema/profile declarations
│  ├─ extraction_fields.json      # Allowlisted translatable fields by category
│  ├─ aliases.json                # Curated Kana/Romaji and costume aliases
│  ├─ glossary.json               # Cygames terms and approved terminology
│  ├─ xuat_policy.json            # Encoding, newline and parser policy
│  └─ review_policy.json          # Reviewer requirements and promotion rules
├─ src/
│  └─ mimi/
│     ├─ __init__.py
│     ├─ __main__.py
│     ├─ cli.py                    # Thin argparse entry point
│     ├─ exit_codes.py
│     ├─ application/
│     │  ├─ commands.py            # Orchestration; no SQL or codec logic
│     │  └─ results.py             # Stable result/error envelope
│     ├─ masterdb/
│     │  ├─ readonly.py            # Sole Master DB connection factory
│     │  ├─ fingerprint.py         # Tables, columns, PKs, schema fingerprint
│     │  ├─ profiles.py             # Explicit schema compatibility profiles
│     │  ├─ adapters/
│     │  │  ├─ base.py
│     │  │  ├─ derived_v1.py
│     │  │  └─ masterdb_v1.py       # Added only after separately verified
│     │  └─ relations/
│     │     ├─ units.py
│     │     ├─ skills.py
│     │     ├─ metadata.py
│     │     └─ phase_c3.py
│     ├─ extraction/
│     │  ├─ registry.py
│     │  ├─ fields.py              # Allowlist and field-path mapping
│     │  ├─ identities.py          # Deterministic entry_id
│     │  ├─ context.py             # Relational context assembly
│     │  └─ corpus.py
│     ├─ state/
│     │  ├─ database.py
│     │  ├─ schema.sql
│     │  ├─ migrations/
│     │  ├─ repositories.py
│     │  ├─ transitions.py
│     │  ├─ integrity.py
│     │  └─ backup.py
│     ├─ delta/
│     │  ├─ snapshots.py
│     │  ├─ compare.py
│     │  └─ reports.py
│     ├─ community/
│     │  ├─ index.py               # Recursive XUAT tree index
│     │  ├─ parser.py
│     │  ├─ importer.py
│     │  ├─ matcher.py
│     │  └─ audit.py
│     ├─ xuat/
│     │  ├─ codec.py               # TextHelper-compatible codec boundary
│     │  ├─ parser.py
│     │  ├─ writer.py
│     │  ├─ tags.py                # NGUI and Unity rich-text parser
│     │  └─ directives.py          # Reject unsupported r:/sr: directives
│     ├─ batches/
│     │  ├─ planner.py
│     │  ├─ pack.py
│     │  ├─ prompt_templates.py
│     │  └─ ingest.py
│     ├─ validation/
│     │  ├─ json_contract.py
│     │  ├─ placeholders.py
│     │  ├─ tags.py
│     │  ├─ xuat_text.py
│     │  ├─ paths.py
│     │  └─ eligibility.py
│     ├─ compiler/
│     │  ├─ candidates.py
│     │  ├─ global_keys.py
│     │  ├─ layout.py
│     │  ├─ compile.py
│     │  └─ manifest.py
│     └─ reports/
│        ├─ coverage.py
│        ├─ audit.py
│        └─ conflicts.py
├─ docs/
│  ├─ architecture.md
│  ├─ cli-contract.md
│  ├─ data-model.md
│  ├─ xuat-codec.md
│  ├─ adr/
│  └─ operations/
├─ tests/
│  ├─ unit/
│  ├─ integration/
│  ├─ fixtures/
│  │  ├─ synthetic_masterdb.py
│  │  ├─ synthetic_xuat/
│  │  └─ expected_reports/
│  └─ hygiene/
├─ scripts/
│  ├─ check_repo_hygiene.py
│  └─ verify_private_fixture.py   # Local-only helper; no fixtures included
└─ .github/
   └─ workflows/
      └─ ci.yml
```

Runtime files should live outside the repository by default:

```text
%LOCALAPPDATA%/Mimi/                    # Windows default
  state/mimi-state.sqlite3
  backups/
  cache/
  batches/<batch_id>/
  reports/<run_id>/
  builds/<compile_id>/
```

Allow `--state-db` and `--work-dir` overrides. Do not put the live State DB, imported copyrighted source strings, downloaded Master DBs, or generated operational batches in Git. Add `.db`, `.sqlite*`, `.cdb`, `.unity3d`, `.sig`, and known private-reference paths to ignore rules; CI must independently scan changed files because `.gitignore` is not a security boundary.

### 2.2 Reuse map: adapt, isolate, and test

| Source | Reuse in Mimi | Adaptation boundary | Do not do |
|---|---|---|---|
| Kyouka `cdb_master_adapter.py` and `cdb_anchor_map.py` | Anchor/hash checks for verified non-Story tables and `unit_data` | Port the verified table/PK anchors into `masterdb/profiles.py`; keep schema version and expected anchors explicit | Do not treat the anchor list as proof that every future game build is compatible |
| Kyouka `translation_export.py` | `entry_id` and provenance conventions | Freeze the exact canonical tuple encoding and hash algorithm; add compatibility tests | Do not casually change the ID algorithm after State DB data exists |
| Kyouka `master_db_translation.py` | Full-category corpus extraction patterns | Replace broad extraction with a field allowlist and explicit extraction registry | Do not export every string column without review |
| Kyouka `metadata_catalog.py` | `Unit -> Skill -> Action -> RF`, `unit_comments`, `room_unit_comments` traversal | Port relation queries as tested adapter functions with many-to-many results | Do not collapse shared records to a single guessed owner |
| Kyouka `delta_update.py` | Deterministic per-table/per-PK snapshot concepts | Reuse snapshot construction patterns; persist source versions and relation fingerprints in Mimi's state model | Do not equate record snapshots with translation approval state |
| Kyouka `alias_catalog.py`, `aliases.json`, `glossary.py` | Aliases, codenames, glossary seeds | Copy/curate into versioned Mimi JSON config; record provenance and update process | Do not let an alias decide DB ownership or rewrite source strings |
| Kyouka `docs/ledger/MASTER_DB.md` | Schema and provenance reference | Treat as a source document for adapter design; cite its revision in adapter docs | Do not infer unlisted schema behavior |
| Misora `xuat_cleanup.py`, `xuat_index.py` | Recursive index, deduplication, anomaly concepts | Port behind `community/` interfaces and retain path provenance | Do not silently delete duplicate or malformed entries |
| Misora `xunity_sync.py` | Conflict and source-to-XUAT comparison patterns | Port only the conflict-detection behavior needed for audit | Do not let sync logic overwrite production translation files |
| Misora `ngui_tags.py` | NGUI parsing and pair/balance checks | Extend with verified Unity rich-text parsing and strict token preservation | Do not use regex-only tag stripping as a validator |
| Misora `text_encoding.py` | Safe text handling | Port/verify against XUAT `TextHelper.cs` and repository golden files | Do not invent a parallel escape convention |
| Misora `raw_text_snapshot.py` | Change-detection ideas | Align it with immutable `source_versions` and snapshot manifests | Do not maintain a second competing change database |
| Misora `security.py` | Path-safety patterns | Port path containment and safe output rules | Do not trust user-provided output paths or symlinks |

**Porting rule:** copy the smallest useful unit, preserve attribution/license notices, document the upstream path and commit/revision in `docs/adr/` or module headers, remove unnecessary dependencies, and add Mimi-owned tests before integrating it. The target architecture should depend only on Mimi interfaces, not on Kyouka/Misora's package layout.

### 2.3 Extraction and grouping rules

1. `entry_id` is created from the exact stable source locator `(source_table, canonical_record_key, field_path)`. It must not include current JP text, translated text, costume display name, unit grouping, or current table row order.
2. `unit_data` records are treated as distinct unit/form records. Costume variants and special forms must not be collapsed into a single playable-character identity merely because they share a broader character alias.
3. Relational ownership is represented as many-to-many links. A `skill_data`, `skill_action`, or RF-derived record referenced by multiple units is one source entry with multiple `entry_unit_links`, not one duplicate entry per unit.
4. `unit_skill_data_rf` replacement/level relationships are represented explicitly. The adapter must record which level or replacement row supplied the effective text and the relation path used to reach it.
5. An entry linked to exactly one unit can be assigned to `UNIT:<unit_id>`. A shared or unowned entry is assigned once to `SHARED:<category>` for translation batching. Its prompt context lists all related units. Do not duplicate the same `entry_id` into several unit batches.
6. Story extraction is limited to allowlisted metadata fields. Dialogue, scenario scripts, voice text dumps, and Story Editor content are not extracted.
7. Table/field support is explicit. Any missing required table, missing PK, unexpected PK shape, missing relation anchor, or changed required column fails the adapter check before a snapshot can be finalized.

### 2.4 Data flow

```mermaid
flowchart TD
    A[Downloaded Master DB snapshot] --> B[Read-only DB guard]
    B --> C[Schema fingerprint and profile check]
    C --> D[Relation-driven extraction]
    D --> E[Stable entry IDs + context + source hashes]
    E --> F[Snapshot and Delta engine]
    F --> G[(Local State DB)]
    H[PriconneRe-TL XUAT tree] --> I[Recursive index + codec parser]
    I --> J[Community audit and exact-key matching]
    J --> G
    G --> K[Batch planner]
    K --> L[Prompt pack JSON/Markdown]
    L --> M[Gemini translation via official app]
    M --> N[Strict import + deterministic validator]
    N --> O[ChatGPT and Qwen QA via official apps]
    O --> P[Review import + human adjudication]
    P --> G
    G --> Q[Approved candidate selection]
    Q --> R[Global XUAT key-space scan]
    R --> S{No conflicting global keys?}
    S -- No --> T[Conflict report; compilation blocked]
    S -- Yes --> U[Deterministic XUAT compiler]
    U --> V[Staged .txt build + manifest]
    V --> W[Maintainer review and GitHub PR]
```

### 2.5 CLI contract

Expose one stable entry point:

```powershell
py -3.12 -m mimi --help
py -3.12 -m mimi --json <command> ...
```

`mimi.exe`/console-script packaging can be added later; the Python module invocation is sufficient for Kyouka subprocess integration and avoids requiring a machine-wide install in early development.

Recommended command surface:

| Command | Purpose | Important arguments |
|---|---|---|
| `db inspect` | Read-only schema and input-safety check | `--master-db PATH`, `--profile auto\|derived-v1\|master-v1` |
| `extract` | Create a complete source snapshot | `--master-db PATH`, `--state-db PATH`, `--profile ID`, `--snapshot-label LABEL` |
| `delta compare` | Compare two complete snapshots | `--state-db PATH`, `--from SNAPSHOT_ID`, `--to SNAPSHOT_ID` |
| `community import` | Index and seed from existing XUAT tree | `--root PATH`, `--state-db PATH`, `--encoding auto\|utf-8` |
| `community audit` | Audit duplicate keys, malformed lines, tags, and collisions | `--root PATH`, optional `--report-dir PATH` |
| `batch build` | Create immutable translation batches | `--category CATEGORY`, optional `--unit-id ID`, `--max-entries 80` |
| `batch export` | Write prompt pack | `--batch-id ID`, `--out PATH`, `--format json+md` |
| `batch import` | Validate and ingest a returned JSON array | `--batch-id ID`, `--input PATH`, `--agent gemini\|chatgpt\|qwen`, `--role translate\|review` |
| `review status` | Show outstanding reviewer findings | `--batch-id ID` or filters |
| `entry approve` | Human approval of a selected revision | `--entry-id ID`, `--revision-id ID`, explicit `--confirm` |
| `audit` | Run source, state, translation, and global-key checks | `--state-db PATH`, optional `--baseline-root PATH` |
| `compile` | Build approved entries into a staging output tree | `--state-db PATH`, `--out PATH`, `--baseline-root PATH`, `--dry-run` |
| `status` | Summary of snapshots, coverage, review queue, and compile blockers | `--state-db PATH`, optional `--json` |

**Stable subprocess response:** when `--json` is provided, stdout contains exactly one JSON object and no progress text:

```json
{
  "contract_version": 1,
  "ok": true,
  "command": "extract",
  "run_id": "run_...",
  "snapshot_id": "snap_...",
  "counts": {"entries": 0, "new": 0, "changed": 0},
  "warnings": [],
  "errors": []
}
```

Human-readable logs and progress go to stderr. JSON property names and `contract_version` are stable across minor releases. Kyouka should invoke the CLI as a child process, pass explicit input and State DB paths, capture stdout/stderr, enforce a timeout, and consume the result envelope. It must not import Mimi's internal modules or write directly to Mimi's State DB.

**Exit codes:** `0` success; `2` CLI usage/contract error; `3` invalid input or path; `4` unsupported/changed Master DB schema; `5` read-only/sidecar integrity failure; `6` State DB/config corruption or migration failure; `7` global XUAT collision; `8` batch/translation validation failure; `9` incomplete or failed extraction/audit/compile operation. A nonzero exit must never be paired with `ok: true`.

**Kyouka integration example:**

```powershell
py -3.12 -m mimi --json extract `
  --master-db "D:\CDN\master_cdb_derived.db" `
  --state-db "$env:LOCALAPPDATA\Mimi\state\mimi-state.sqlite3" `
  --profile derived-v1
```

The CLI should return a snapshot ID and counts. Kyouka remains responsible for downloading/decrypting/deriving the Master DB; Mimi only reads the resulting SQLite snapshot.

---

## 3. Data Model, State Machine & Delta Engine Design

### 3.1 State storage decision: SQLite canonical, JSON interchange only

Use **one local SQLite database as the only durable source of truth**. Do not use a JSONL/SQLite hybrid as a shared state system.

Reasons:

- Entries, source versions, revisions, batch membership, review events, and snapshots have relational constraints and need atomic transitions.
- Unique constraints prevent duplicate IDs, duplicate review votes, and inconsistent current revision pointers.
- Transactions make extraction finalization, batch import, approval, and compile-state updates all-or-nothing.
- Indexed exact-key queries are required for real coverage and global-key collision analysis.
- SQLite is in Python's standard library and is adequate for a single-maintainer local workflow.

JSON is still useful for **portable, disposable artifacts**: batch prompt packs, returned AI responses, config files, audit reports, compile manifests, and CLI envelopes. Those artifacts are imported into or generated from SQLite; they are not a second authoritative ledger.

Suggested State DB settings: `foreign_keys=ON`, `journal_mode=WAL`, `synchronous=FULL`, a bounded busy timeout, and explicit transactions. WAL is acceptable for Mimi's own State DB; the zero-sidecar rule applies to Master DB inputs. Checkpoint/backup policy must be documented and tested before copying a live State DB.

### 3.2 Logical schema

The following is the minimum logical model. Column names may be refined during Stage 1, but these entities and relationships should be locked before implementing workflows.

| Table | Key fields and constraints | Purpose |
|---|---|---|
| `schema_meta` | `key TEXT PRIMARY KEY`, `value TEXT NOT NULL` | Schema version, application version, migration state |
| `master_snapshots` | `snapshot_id PK`, `db_sha256`, `source_kind`, `schema_fingerprint`, `adapter_profile`, `created_at`, `status`, `parent_snapshot_id FK` | One imported Master DB snapshot; only `COMPLETE` snapshots are eligible for delta comparison |
| `snapshot_tables` | `(snapshot_id, table_name) PK`, `row_count`, `pk_fingerprint`, `content_sha256`, `status` | Proves each required table was scanned successfully |
| `entries` | `entry_id PK`, `source_table`, `record_key`, `field_path`, `first_seen_at` | Stable source locator independent of its current JP value |
| `source_versions` | `source_version_id PK`, `entry_id FK`, `source_sha256`, `source_text`, `created_at`, `UNIQUE(entry_id, source_sha256)` | Immutable JP value versions; exact original source text is retained |
| `snapshot_entries` | `(snapshot_id, entry_id) PK`, `source_version_id FK`, `delta_kind`, `category`, `context_json`, `context_sha256`, `relation_sha256`, `present` | Membership, current text version, context, and delta classification per snapshot |
| `entry_unit_links` | `(snapshot_id, entry_id, unit_id, relation_path, relation_role) PK` | Many-to-many unit association, including shared skills/effects/RF provenance |
| `entry_work` | `(entry_id, source_version_id) PK`, `state`, `selected_revision_id`, `reviewed_context_sha256`, `approved_by`, `approved_at`, `last_updated_at` | Work lifecycle for a specific JP version |
| `translation_revisions` | `revision_id PK`, `entry_id`, `source_version_id`, `target_locale`, `translation`, `origin`, `agent`, `import_ref`, `created_at`, `validator_version`, `validation_json` | Append-only human, community, or AI translation candidates |
| `review_events` | `review_id PK`, `revision_id FK`, `batch_id`, `reviewer`, `role`, `verdict`, `review_note`, `proposed_translation`, `created_at` | Immutable independent QA results and reviewer provenance |
| `state_events` | `event_id PK`, `entry_id`, `source_version_id`, `from_state`, `to_state`, `actor`, `reason`, `created_at` | Audit trail for every lifecycle transition |
| `batches` | `batch_id PK`, `scope_key`, `category`, `snapshot_id`, `prompt_version`, `manifest_sha256`, `status`, `created_at` | Immutable AI handoff unit |
| `batch_items` | `(batch_id, ordinal) PK`, `entry_id`, `source_version_id`, `context_sha256`, `UNIQUE(batch_id, entry_id)` | Exact batch membership and ordering |
| `community_imports` | `import_id PK`, `root_fingerprint`, `repo_revision`, `encoding_policy`, `started_at`, `completed_at`, `status` | Provenance for each community scan |
| `community_lines` | `line_id PK`, `import_id FK`, `relative_path`, `line_number`, `source_text`, `target_text`, `parse_status`, `anomaly_json` | Raw decoded XUAT records with path/line provenance |
| `community_matches` | `(line_id, entry_id, source_version_id) PK`, `match_kind`, `match_status`, `notes` | Exact-key or advisory matches to Mimi entries |
| `audit_runs` | `audit_id PK`, `scope`, `root_fingerprint`, `started_at`, `completed_at`, `status` | Reproducible audit execution record |
| `audit_findings` | `finding_id PK`, `audit_id FK`, `severity`, `code`, `object_ref`, `detail_json`, `resolved_at`, `resolution_note` | Durable lint, collision, and data-integrity findings |
| `compile_runs` | `compile_id PK`, `snapshot_id`, `baseline_fingerprint`, `output_fingerprint`, `status`, `created_at`, `manifest_sha256` | Immutable record of a build attempt |
| `compile_files` | `(compile_id, relative_path) PK`, `sha256`, `entry_count` | Exact generated output manifest |
| `compile_members` | `(compile_id, entry_id, source_version_id) PK`, `revision_id`, `xuat_key_sha256`, `relative_path` | Proves which approved revision was emitted |

Use foreign keys and `CHECK` constraints for enums, locale, verdict values, and uniqueness. Store structured JSON only as validated text columns; do not depend on SQLite JSON extensions for core operation. Index `entry_id`, `source_sha256`, exact `source_text` lookups via a hash-plus-exact-string check, `state`, `batch_id`, and `xuat_key_sha256`.

**Important versioning detail:** `source_sha256` is a lookup aid, not proof of equality by itself. Whenever a hash match is used, compare the exact stored JP string as a second check. Keep the source string exactly as extracted; do not normalize Unicode, whitespace, punctuation, or line endings in the identity layer.

### 3.3 Entry identity and version binding

- `entry_id = SHA-256(canonical_encode(source_table, canonical_record_key, field_path))`, using the exact encoding and tuple convention frozen from Kyouka's `translation_export.py`.
- `source_version_id` refers to one exact source value for that `entry_id` and is immutable.
- `context_sha256` fingerprints the translation-relevant context: category, relation path, unit/form associations, skill/level metadata, and approved glossary/alias context version. Do not hash volatile UI-only display data into this fingerprint.
- A translation revision references both `entry_id` and `source_version_id`. It cannot be silently reused for a different JP value.
- A review is valid only for the revision and context fingerprint that the reviewer saw. Context changes require review when the changed relation can change meaning, even when the JP string is byte-for-byte unchanged.

This model prevents two common defects: a stale approved translation surviving a JP source change, and a shared skill text being translated as though it belonged exclusively to whichever unit happened to be encountered first.

### 3.4 Lifecycle state machine

Core states:

```text
NEW -> DRAFTED -> REVIEWED -> APPROVED -> COMPILED
```

Additional archival behavior:

```text
NEW | DRAFTED | REVIEWED | APPROVED | COMPILED -> ARCHIVED
```

Definitions and gates:

| State | Meaning | Promotion requirement |
|---|---|---|
| `NEW` | Source version discovered; no active translation candidate | A candidate is imported or created for this exact source version |
| `DRAFTED` | One or more translation candidates exist | Deterministic validation passes; a revision is selected for review |
| `REVIEWED` | Required independent QA reviews have completed with no unresolved issue; review context hash matches current context | Explicit maintainer approval of a selected revision |
| `APPROVED` | Human-approved revision for the exact JP version and reviewed context | Compiler revalidates all gates and global XUAT key space |
| `COMPILED` | The approved revision was emitted in at least one successful compile run | A later source version receives its own work row; a new candidate/revision does not inherit this state |
| `ARCHIVED` | Source record disappeared or was retired; history and translation memory remain | Reappearance creates/reuses a source version with an explicit reactivation/review decision |

Rules:

- Community translations seed `DRAFTED` candidates at most; they never become `APPROVED` merely because they are already in the production repository.
- An AI translator's output becomes `DRAFTED` only after strict JSON and deterministic content validation pass.
- `REVIEWED` is not an AI vote count alone: the configured review policy must pass, all issue findings must be resolved, and the reviewed context must match the current snapshot context.
- `APPROVED` is a human action recorded with actor and timestamp. A language model cannot approve.
- `COMPILED` is set only after staged files and manifest are fully written, verified, and committed as a successful local compile run. A failed compile must not partially update entry states.
- A changed source value gets a new `source_version_id` and a new `NEW` work row. The prior revision remains attached to the prior version and may be consulted as translation memory, but is not automatically current.
- A material context change invalidates the review/approval gate for that current entry version. Keep the candidate, but send it back to `DRAFTED` for re-review.
- A removed source record is archived, not deleted. It is excluded from new compilation, but all revisions and approvals remain queryable.

Implement transitions in one application service using `BEGIN IMMEDIATE`, checking the expected prior state and writing `state_events` in the same transaction. Do not allow callers to update state columns directly.

### 3.5 Delta engine behavior

Every extraction is first recorded as a `PREPARING` snapshot. It becomes `COMPLETE` only when all required tables, relations, and text-field scans finish successfully and their counts/digests are committed. Delta comparison is permitted only between complete snapshots produced by compatible adapter profiles.

Comparison key: stable `entry_id`.

| Previous snapshot | Current snapshot | Delta result | Action |
|---|---|---|---|
| Absent | Present | `NEW` | Create registry/source version/work row; initialize `NEW` |
| Present, same exact JP text | Present, same exact JP text | `UNCHANGED` | Reuse source version; update snapshot membership and context links |
| Present, JP text differs | Present, JP text differs | `CHANGED` | Create source version and `NEW` work row; preserve old work/revisions |
| Present | Absent from a complete compatible extraction | `REMOVED` | Mark old snapshot membership as absent and work as `ARCHIVED`; retain all history |

Additional rules:

- **Do not emit removals from an incomplete extraction.** Missing table, unsupported column, query timeout, schema mismatch, or partial traversal aborts snapshot finalization. No old entry is archived because of an extraction failure.
- **Relation-only changes are separately reported.** If JP text is unchanged but unit links, skill-level mapping, or semantic context changes, the text delta remains `UNCHANGED` while `relation_sha256`/`context_sha256` changes. Entries whose meaning or ownership may have changed require re-review.
- **Removed then reappeared:** keep the historical `ARCHIVED` work row. Reappearance is recorded in the new snapshot and requires an explicit reactivation rule; it must not silently overwrite the prior archive record.
- **Source moved to a different table/key:** because the locator changed, it is a `REMOVED` old entry plus `NEW` new entry. Any cross-ID migration is an explicit, audited maintainer mapping—not a fuzzy automatic merge.
- **Snapshot identity:** include Master DB SHA-256, source kind, schema fingerprint, adapter/profile ID, and extraction version. Do not assume a human-provided game version string uniquely identifies a DB.
- **Delta reports:** include counts and entry-level detail for all four required statuses, plus relation/context changes, schema coverage, and skipped/unsupported fields.

### 3.6 Coverage definitions

Publish separate metrics; never report one ambiguous “coverage” percentage.

1. **Entry coverage:** current extracted entry versions with a non-empty selected translation candidate / current extracted entry versions.
2. **Reviewed coverage:** current entries in `REVIEWED`, `APPROVED`, or `COMPILED` / current extracted entries.
3. **Approved coverage:** current entries in `APPROVED` or `COMPILED` / current extracted entries.
4. **Compile coverage:** current entries actually emitted or already present identically in the baseline / current extracted entries.
5. **Global-key coverage:** distinct exact JP keys with a resolved EN value / distinct current exact JP keys. Report conflicts and unassigned duplicate groups separately.

Report both entry-level and unique-JP-key-level counts. A repeated source string can represent several source locations but only one global XUAT dictionary key.

---

## 4. XUAT Codec, Global Collision Resolution & Misora-Style Audit Engine

### 4.1 Community repository ingestion

Treat `D:\PriconneRe-TL` as an external read-only input during import/audit. Mimi must not modify it while scanning.

Import sequence:

1. Resolve and canonicalize the root path; reject a missing root, unsafe symlink traversal, or path escaping the configured root.
2. Recursively enumerate `.txt` files in deterministic case-insensitive path order, while retaining their exact relative paths and case.
3. Record a root fingerprint and, where available, the checked-out repository commit. Do not require Git metadata for indexing.
4. Decode files according to the target repository's verified encoding convention. Record BOM, newline style, and decode errors. Do not guess through lossy replacement characters.
5. Parse each entry using the verified XUAT parser/codec. Retain relative path, line number, raw line, decoded JP key, decoded EN value, and parse warnings.
6. Detect malformed lines, repeated identical pairs, duplicate JP keys with distinct EN values, empty keys/values, suspicious directives, and tag/placeholder anomalies.
7. Match community JP keys to Mimi's current and historical source values by **exact decoded string**. Hash first for indexing, then compare exact strings.
8. Seed matching candidate translations as community-origin revisions in `DRAFTED`; attach import provenance. Report unmatched entries and ambiguous source matches without silently selecting a semantic owner.

Fuzzy/normalized matches may be shown as suggestions only. They must not seed an approved translation or silently rewrite a source key. Exact matching is the safe default because runtime XUAT lookup is based on the actual key string.

### 4.2 Round-trip codec policy

The codec must be treated as a compatibility boundary with XUnity.AutoTranslator, not as ad hoc string formatting. Port/adapt Misora's text-encoding logic where appropriate, and compare behavior against the actual `TextHelper.cs` implementation and representative files from the target XUAT tree before claiming parity. A useful pinned upstream reference for the implementation review is [`TextHelper.cs` at commit `bf294dcb991dbad8b6ca69165be2ffc5f32483d2](https://github.com/bbepis/XUnity.AutoTranslator/blob/bf294dcb991dbad8b6ca69165be2ffc5f32483d2/src/XUnity.AutoTranslator.Plugin.Core/Utilities/TextHelper.cs); verify the exact revision bundled/used by the target game workflow before Stage 3 is signed off.

That reference's writer (`Encode` / `EscapeNewlines`) applies these transformations:

- `=` becomes `\=`;
- literal backslash becomes `\\`;
- LF becomes `\n` and CR becomes `\r`;
- a consecutive `//` pair is written as `\/\/` (four output characters: backslash, slash, backslash, slash), not as two bare slashes;
- other characters, including ordinary Unicode, are written as themselves.

The corresponding reader also accepts `\uXXXX` escapes and legacy `%3D` as a backwards-compatible equals sign, although the writer above does not emit those forms. The reader treats an unescaped `//` as an inline-comment delimiter: before the key/value separator it rejects the line; after the separator it truncates the remainder as a comment. It splits on the first unescaped `=` and preserves unknown backslash escapes as a backslash plus the following character.

**Important `//` edge case:** in the pinned implementation, the writer emits `\/\/`, while the reader's unknown-escape branch preserves each backslash before `/`. Therefore a naïve `ReadTranslationLineAndDecode(Encode(text))` identity assumption is not justified for strings containing `//`. Mimi must reproduce the target runtime's actual behavior in a golden test and determine whether another layer in the target deployment removes that escape marker. Until the end-to-end lookup behavior is proven lossless for a key/value containing `//`, emit a blocker (`XUAT_DOUBLE_SLASH_UNVERIFIED`) and do not compile that entry. Do not “fix” this by inventing a different slash encoding or by silently dropping the backslash.

The compatibility test corpus must explicitly cover:

- `=` and backslash escaping, independently and in combination;
- LF and CR escaping, including CRLF file input;
- `//` in the beginning, middle, and end of both key and value, plus the exact behavior of a trailing inline comment;
- the reader's `\uXXXX` and `%3D` compatibility paths;
- leading/trailing spaces, blank values, empty keys, Unicode, supplementary characters, and mixed CRLF/LF input;
- literal escape-looking text such as the two characters `\n`, which must not be confused with an actual newline;
- keys and values containing several reserved characters in combination.

Codec implementation rules:

- Use a single scanner/state machine or a faithful port of the reference helper; do not use a chain of unordered global replacements that can double-escape backslashes or escape generated escape sequences.
- Implement writer and reader behavior as distinct, explicitly tested operations. Do not assume every writer escape has a symmetric inverse in the reader.
- Preserve input text exactly at the internal source layer. Escaping happens only at the XUAT serialization boundary.
- Write a deterministic encoding and newline convention matching the target repository's established practice; do not assume UTF-8 BOM or a newline style without checking its existing files.

Required properties:

```text
reader(writer(text)) == text       # for the proven reversible character set
parse(serialize(key, value)) == (key, value)  # same qualification; // is a dedicated blocker test
serialize(parse(line)) == canonical_serialize(line)
```

The final property is canonical equivalence, not necessarily byte-for-byte reproduction of arbitrary legacy formatting. Golden files should assert exact expected bytes and exact target-runtime parse behavior. If the `//` case is not reversible in the target runtime, the safe behavior is to block those entries rather than claim universal round-trip support.

### 4.3 Placeholder and markup integrity

The deterministic validator must compare protected syntax in source and target before approval and again before compile.

**Protected placeholders:** `{0}`, `{1}`, `%s`, `%d`, `{{A}}`, and any additional placeholder forms discovered in the game text. Use a tokenizer that preserves each exact token and count. For tokens whose order is semantically significant, require the same order; otherwise permit reordering only when the token class is explicitly declared reorderable. Default: exact multiset and order.

**NGUI tags:** preserve color openers such as `[FFBB00]` and reset/close markers such as `[-]`. Validate pairing and nesting; do not treat every bracket expression as a color tag without a grammar.

**Unity rich text:** parse and validate supported tags such as `<color=...>`, `</color>`, `<b>`, `</b>`, `<i>`, `</i>`, and any verified game-used tags. Enforce balanced nesting and preserve attributes exactly where required. Unknown markup is a warning or block according to the tag allowlist; do not strip it.

**Directive rejection:** reject AI output that introduces XUAT regex directives (`r:` or `sr:`) in a directive position, especially at the beginning of a decoded key or serialized entry. Also flag suspicious directive-like prefixes in returned translation values for human inspection. The compiler must not create regex-based translation rules; Mimi supports literal keys only unless a separate, explicit future design is approved.

The validator should emit stable finding codes such as `PLACEHOLDER_MISSING`, `PLACEHOLDER_EXTRA`, `NGUI_UNBALANCED`, `UNITY_TAG_MISMATCH`, `XUAT_DIRECTIVE_FORBIDDEN`, `XUAT_CODEC_ROUNDTRIP_FAILED`, and `UNTRANSLATED_IDENTICAL`.

### 4.4 Global XUAT key-space collision trap

This is a release-blocking property, not a folder-layout concern.

XUAT recursively loads `.txt` files into one runtime dictionary. Therefore, the compiler must build one global mapping across:

- every existing `.txt` file in the `PriconneRe-TL` baseline tree;
- every candidate output `.txt` file;
- every file in the staged output directory.

For each exact decoded JP key, collect all EN values, file paths, line numbers, Mimi entry IDs, and approval provenance.

Resolution policy:

| Global key group | Compiler action |
|---|---|
| Same JP key + same exact EN value in several entries | Emit one canonical mapping only; consolidate under `Translation/Shared/<category-or-domain>/...` and record all source entry IDs in the manifest |
| Same JP key + different EN values | Hard-block the entire compile; write a conflict report; require maintainer adjudication |
| Existing baseline JP key already maps to same EN value | Treat as already satisfied; avoid adding another redundant mapping; record baseline satisfaction in the manifest/report |
| Existing baseline key conflicts with proposed EN value | Hard-block; do not overwrite or “prefer newest” automatically |
| Same visible text but different Unicode code-point sequences | Treat as distinct runtime keys; emit a normalization advisory only; never normalize the key automatically |
| Same source key exists in separate character/category folders | Still a global collision group; folder separation does not make it safe |

**Conflict report minimum fields:** exact JP key (internal/local report only), a safe display or escaped representation, all conflicting EN values, source entry IDs, unit/category relations, source table/record/field provenance, baseline and staged paths, revisions, reviewer/approver, and a suggested manual resolution path.

No compiler option should allow `--force` to select one EN translation from a conflicting group. A maintainer must resolve the translation data itself, create a single approved EN value, and rerun the full global audit.

### 4.5 Output layout and safe publication

Use folders for human review and PR navigation only:

```text
Translation/
├─ Characters/
│  └─ <unit_id>_<safe_alias>/
│     ├─ Profile.txt
│     ├─ Homescreen.txt
│     ├─ Guildhouse.txt
│     └─ Skills.txt
├─ Shared/
│  ├─ Skills/
│  ├─ Items/
│  └─ General/
└─ PhaseC3/
   ├─ Equipment/
   ├─ Furniture/
   ├─ Quests/
   └─ Missions/
```

A generated entry is routed to a unit folder only when it has one unambiguous unit owner and its JP key is globally unique to that output. Shared/multi-owner keys are emitted once under `Shared/`. A collision report may recommend a shared location, but it must not choose a translation value.

Compiler safety:

- Default to `--dry-run`; actual output goes to a new staging directory under Mimi's work directory.
- Write all files to a temporary build tree, verify hashes and parse them back, write the manifest, then atomically publish the completed directory.
- Never delete or overwrite arbitrary pre-existing files. Only clean files listed in a previous Mimi manifest and only under an explicitly selected Mimi-owned staging directory.
- Never write into the live `PriconneRe-TL` tree as part of a normal compile. The maintainer copies/branches the validated `.txt` result into a production worktree and reviews the Git diff.
- The compiler rechecks current source version, state, reviewer policy, approval, placeholder/tag validity, codec round-trip, and global key-space immediately before writing.

### 4.6 Misora-style audit reports

Provide separate audit commands/reports so a single failure does not hide unrelated findings:

1. **Community import report:** files scanned, entries parsed, decoding failures, malformed lines, duplicate pairs, duplicate JP keys, conflicting EN values, unmatched keys, and exact-match seed counts.
2. **Translation lint report:** empty translations, identical JP/EN, whitespace-only output, unexpected control characters, placeholder mismatch, NGUI/Unity tag mismatch, suspicious regex/directive prefix, newline anomalies, and repeated EN output for unrelated JP sources.
3. **Global key report:** every JP key with more than one mapping across the recursive tree, separated into identical duplicate pairs and true conflicts.
4. **State integrity report:** snapshot completeness, orphan revisions, broken foreign keys, missing source versions, stale context approvals, invalid transitions, and backup status.
5. **Coverage report:** entry-based and unique-key-based metrics defined in Section 3.6, grouped by category, unit/form, source table, and lifecycle state.

Each finding has a stable code, severity (`INFO`, `WARN`, `ERROR`, `BLOCKER`), a provenance reference, and an explicit resolution state. Reports are deterministic for the same input tree and State DB.

---

## 5. Zero-Budget Multi-AI & Antigravity Execution Workflow

### 5.1 Division of labor

| Participant | Responsibility | Prohibited responsibility |
|---|---|---|
| Mimi deterministic code | Extraction, IDs, deltas, state, batching, JSON validation, syntax/tag checks, collision detection, escaping, compilation | Judging translation nuance autonomously |
| Gemini Pro | Primary JP-to-natural-American-English translation, preserving voice and context | Approving entries or changing source IDs/status |
| ChatGPT | Primary independent QA: accuracy, grammar, character voice, mechanics, lore, consistency | Editing State DB or declaring a batch compiled |
| Qwen | Secondary independent QA and terminology/linguistic edge-case cross-check | Bypassing deterministic checks or silently replacing approved text |
| Maintainer | Adjudicate disagreements, approve revisions, trigger compile, review PR | Treating AI consensus as a substitute for release validation |
| Antigravity | Local implementation execution, tests, refactoring, code review support | Translation/QA through unofficial API or ToS-violating browser automation |

All AI interaction uses official web/app interfaces and available subscription/free quotas. Mimi must not store login cookies, scrape authenticated browser sessions, call undocumented endpoints, or automate app UI. If a quota is exhausted, the batch remains pending; the system does not fall back to a paid API.

### 5.2 Batch planning

Default batch target: **30–80 entries per `(unit_id, category)`**, with deterministic exceptions:

- Prefer a target of about 50 entries; hard maximum 80 entries.
- Do not pad small categories to reach 30. A bucket with fewer than 30 entries remains one smaller batch.
- Split larger buckets deterministically by stable `entry_id` or documented source order into chunks no larger than 80.
- Also enforce a configurable serialized-payload byte/character budget so a few unusually long strings cannot create an oversized prompt. Entry-count ceiling is never exceeded.
- Shared entries are assigned once to `SHARED:<category>` and include all related units in context; they are not repeated in each unit's batch.
- Record the exact snapshot, source hashes, context hashes, glossary version, alias version, prompt version, and ordered membership in `batches`/`batch_items`.

This makes a batch reproducible. If the Master DB updates after a pack is exported, Mimi can detect whether the batch still refers to current source/context versions before importing a response.

### 5.3 Prompt-pack contents

Each batch export creates a folder containing:

```text
batches/<batch_id>/
├─ batch.json          # Machine-readable source entries and immutable manifest
├─ translate.prompt.md # Human-readable Gemini instructions and compact context
├─ review.prompt.md    # ChatGPT/Qwen review instructions
├─ response.template.json
└─ manifest.sha256
```

Each entry should include only useful context:

- `entry_id`, `source_table`, `record_key`, `field_path`, category, and unit/form ID;
- exact JP source text and protected-token inventory;
- relational context (e.g. skill/action/RF level links, linked forms, home/guildhouse field meaning);
- relevant character alias/voice context and a small filtered glossary excerpt;
- existing community translation candidate and provenance, when available;
- explicit instructions to preserve placeholders, NGUI tags, Unity tags, punctuation intent, and XUAT syntax.

Do not include whole Master DB table dumps or an unfiltered glossary in every prompt. Context should be targeted and versioned. Do not include unrelated Story dialogue or private reference data.

### 5.4 Strict response contract

The only accepted payload is a JSON array of exact objects:

```json
[
  {
    "entry_id": "<exact Mimi entry ID>",
    "translation": "<translation or reviewer-proposed revision>",
    "review_note": "<empty for translator; PASS or ISSUE: ... for reviewer>"
  }
]
```

Rules:

- No Markdown fences, commentary, leading/trailing prose, or extra object properties.
- Every requested `entry_id` appears exactly once; no unknown IDs and no duplicates.
- `translation` and `review_note` are strings. No `null`, numbers, nested objects, NaN, or trailing commas.
- Reject duplicate JSON object keys during parsing.
- The response set must match batch membership exactly. Partial imports are rejected by default; the agent can be asked to regenerate the missing/invalid response.
- Translator response: `review_note` should be empty. Its candidate becomes a revision only after deterministic validation.
- Reviewer response: if accepted, `translation` must be identical to the candidate and `review_note` must be `PASS`. If not accepted, `review_note` begins `ISSUE:` and `translation` contains the proposed correction. A reviewer never writes directly over the translation candidate.
- Preserve the raw response file and its hash for audit. Parsing and validation are all-or-nothing for the batch; no partial state mutation on error.

Use a strict parser with duplicate-key detection, UTF-8 decoding errors treated as failures, exact schema checks, exact membership checks, and deterministic text validation. If import fails, report the specific entry IDs and finding codes; leave the original batch open and State DB unchanged.

### 5.5 Operational loop

1. Run extraction and delta against the latest Master DB. Inspect schema and delta reports before generating work.
2. Run community import/audit on the current `PriconneRe-TL` checkout when updating translation memory.
3. Build immutable batches by category and unit/form. Review the prompt pack locally before sending it to Gemini.
4. Paste the batch prompt/content into Gemini Pro through its official interface. Save the returned JSON array as a local response file.
5. Run `batch import --agent gemini --role translate`. Mimi validates IDs, JSON, placeholders, tags, directives, control characters, and source/context freshness. Valid outputs become `DRAFTED` revisions.
6. Export the candidate set to ChatGPT for independent QA, using the review prompt and the same exact source/context/glossary. Import the result as a review event.
7. Repeat with Qwen as the second reviewer. Reviewers work independently where practical; do not show one reviewer's conclusion to the other before independent review.
8. Any `ISSUE`, proposed correction, reviewer disagreement, tag concern, lore ambiguity, or context mismatch remains unresolved until the maintainer adjudicates it. Importing review JSON never approves the entry.
9. After required review passes, use Mimi's approval view/report to compare source, selected EN, community memory, reviewer notes, and unresolved findings. The maintainer explicitly approves the selected revision.
10. Compile only approved current revisions; inspect the global conflict report and generated diff. Publish a Draft PR containing only validated `.txt` files.

**Quota fallback:** keep work in `DRAFTED` or pending-review state. Smaller batches can be used for constrained app interfaces, but never weaken validation or invent a paid API fallback.

### 5.6 Antigravity, Git worktrees, and CI workflow

Use Antigravity as a scoped local coding executor, not as an unbounded autonomous developer.

- Each stage begins with a reviewed `/plan` describing files in scope, public interfaces, acceptance tests, forbidden changes, and explicit non-goals.
- Create one feature branch/worktree per bounded feature or stage, e.g. `feature/stage-1-readonly-adapter`; keep the primary worktree clean for integration.
- Give Antigravity one coherent task at a time. Ask it to add tests before implementation when a codec, state transition, DB safety, or delta rule is involved.
- Require it to report changed files, tests run, test results, and any unverified assumptions. Review diffs manually; no blanket acceptance of generated code.
- Do not let multiple agents edit the same State DB schema, transition service, codec, or compiler module concurrently. Those are high-coupling files.
- Use GitHub Draft PRs for code review only. They are not translation queues.
- Run CI on Python 3.12 for `windows-latest` and `ubuntu-latest`. CI uses synthetic fixtures only and needs no secrets, game files, or paid APIs.
- CI gates: unit/integration tests; lint/type checks if adopted; repository hygiene scan; deterministic fixture output; no binary asset extensions; no leaked private paths; no non-ASCII JP dialogue literals in synthetic fixture source files (use ASCII `\\uXXXX` escapes).
- Keep private `Kyouka-Reference/sample/` validation as a manually triggered/local-only test. Record sanitized results (schema fingerprint, row counts, pass/fail) but never upload the database, CDB, binary, or extracted copyrighted dialogue as a CI artifact.

---

## 6. Phased Implementation Roadmap & 3-Character In-Game Pilot

Implementation advances only when the stage's automated tests and exit criteria pass. Do not build the full pipeline in one Antigravity task.

### Stage 1 — Repository foundation and read-only Master DB contract

**Scope**

- Create the Python package, CLI skeleton, stable JSON result envelope, exit codes, config loading, path safety, and repository hygiene checks.
- Port/freeze Kyouka's entry ID algorithm and verified table anchors after code/license inspection.
- Implement the sole Master DB connection factory with immutable read-only URI, `PRAGMA query_only = ON`, bounded progress handler, and no-write verification.
- Implement schema fingerprinting and explicit `derived-v1` profile validation. Add `master-v1` only after separately testing that input shape.
- Implement synthetic fixture generator with relation tables and declared PKs.

**Definition of Done**

- `db inspect` works against synthetic supported and unsupported schemas on Windows and Ubuntu.
- Input opens only through `file:...?...mode=ro&immutable=1`; `query_only` is verified on every connection.
- A bounded `set_progress_handler` interrupts pathological queries and returns a controlled error.
- Tests prove that query attempts to write fail; input SHA-256/size/mtime and sidecar inventory are unchanged before and after inspect/extraction tests.
- Missing required table/PK/column/relation anchor fails closed with a useful compatibility report.
- `entry_id` test vectors match the frozen Kyouka algorithm exactly.
- Repo hygiene CI blocks committed binary asset extensions and test fixtures containing literal JP dialogue.

**Exit criteria:** Stage 1 is complete only when the connection factory and ID contract are stable and both OS CI jobs pass. No production extraction command is allowed to bypass this guard.

### Stage 2 — Relation-driven extraction, State DB, snapshots, and Delta

**Scope**

- Implement explicit adapters for `unit_data`, Profile, Homescreen, Guildhouse, Skills, Skill Effects, RF Skill Variants, Story metadata, and the initial non-Story Phase C3 allowlist.
- Implement relational traversal and many-to-many unit links, including costume/special forms, shared skill/action records, and RF level replacements.
- Add State DB schema/migrations, integrity checks, append-only source versions, snapshot finalization, entry work rows, transition events, and delta reports.
- Add coverage reporting by source table/category/unit and distinct global key.

**Definition of Done**

- Synthetic fixtures prove exact grouping and provenance through every supported relation path.
- A shared skill/action source entry is created once and linked to multiple units; no guessed owner or duplicate translation work item is created.
- Costume variants remain distinct `unit_data` unit/form records.
- RF replacement tests prove the correct level/replacement row and provenance are selected.
- Snapshot tests cover `NEW`, `UNCHANGED`, `CHANGED`, and `REMOVED`, including a failed/incomplete scan that must not mark anything `REMOVED`.
- Relation-only changes produce a context/relation finding without falsely claiming JP text changed.
- State DB integrity, rollback, migration, and corruption-detection tests pass. A corrupt DB is preserved/quarantined and never replaced with an empty DB.
- Private Kyouka fixtures are used locally to verify table anchors, row counts, relation joins, and non-mutation; no private files or dialogue are committed.

**Exit criteria:** two snapshots can be compared reliably, current source versions are traceable, and all required extraction domains have explicit verified adapters or are clearly marked unsupported. No AI workflow begins until extraction/delta behavior is trustworthy.

### Stage 3 — XUAT codec, community ingestion, and audit engine

**Scope**

- Port/adapt Misora XUAT index, cleanup/audit, tag parsing, text encoding, and path-safety modules.
- Verify the `TextHelper.cs` codec contract using a pinned reference and representative target-repository files.
- Implement recursive community import, exact decoded-key matcher, translation-memory candidate seeding, tag/placeholder checks, anomaly reports, and global-key indexing.

**Definition of Done**

- Golden round-trip tests cover `=`, backslash, newline, carriage return, `//`, Unicode, literal escape sequences, CRLF/LF, and malformed lines.
- Import scans the entire test tree deterministically and preserves path/line provenance.
- Exact source-key matches seed `DRAFTED` candidates only; fuzzy matches remain advisory.
- Duplicate identical JP/EN pairs and conflicting EN values are separately reported.
- NGUI and Unity rich-text checks identify missing, extra, malformed, and unbalanced tags.
- `r:`/`sr:` directive injection is rejected under the defined literal-key policy.
- Community audit does not modify `PriconneRe-TL` files.

**Exit criteria:** codec golden tests pass on Windows and Ubuntu; audit results are deterministic; a maintainer can explain every seed candidate's origin. No compiler is released before this stage passes.

### Stage 4 — Batch workflow, strict JSON validation, and review gates

**Scope**

- Implement category/unit/shared batch planning with 30–80 target sizing and payload cap.
- Export immutable prompt packs and response templates.
- Implement strict JSON ingestion, deterministic placeholder/tag validation, stale-batch detection, translation revisions, review events, reviewer policy, and explicit human approval transitions.
- Generate review queues and unresolved-issue reports.

**Definition of Done**

- Batch membership is stable for the same snapshot/config; each entry occurs once in a batch plan.
- Batch manifest pins snapshot, source/context hashes, prompt version, glossary/alias versions, and ordered entry IDs.
- Tests reject malformed JSON, Markdown fences, extra properties, duplicate JSON keys, unknown IDs, duplicate IDs, missing IDs, non-string fields, stale source versions, and changed context.
- Placeholder/tag/directive validation rejects unsafe outputs before State DB mutation.
- Reviewer PASS/ISSUE responses are stored independently; disagreement does not automatically overwrite the candidate.
- Only explicit maintainer approval can produce `APPROVED`; no model output or community import can do so.
- Batch import is all-or-nothing and idempotent for the same response hash.

**Exit criteria:** a complete manual Gemini → ChatGPT → Qwen → maintainer approval loop works with synthetic entries and has an auditable record of every transition. No XUAT release compilation is permitted until Stage 5.

### Stage 5 — Global-key compiler, Kyouka subprocess integration, and in-game pilot

**Scope**

- Implement compile eligibility, global recursive key-space collision resolution, deterministic folder layout, staged XUAT emission, parse-back verification, compile manifests, and conflict reports.
- Finalize Kyouka subprocess contract and Windows process handling.
- Run the three-character pilot with private local data and a controlled in-game test environment.
- Add operator docs and release checklist.

**Definition of Done**

- Compiler includes only current-source `APPROVED` candidates with matching reviewed context and passing validators.
- A true global conflict blocks compilation with a report that identifies every mapping and provenance.
- Identical JP+EN duplicates consolidate to one emitted key under `Shared/`; baseline-identical mappings are not redundantly emitted.
- Staged files parse back to the same key/value pairs; output hashes match the manifest; failed compile leaves prior output/state untouched.
- Kyouka invokes Mimi as a subprocess and receives a stable JSON envelope; no direct package import or DB mutation is needed.
- The pilot passes all criteria below; only then may the extraction/category scope be expanded.

**Exit criteria:** pilot passed, two Master DB snapshots have been delta-tested, the production-target global collision audit is clean for the release scope, and the PR contains only approved XUAT `.txt` output plus any explicitly accepted text-only metadata. No DB, CDB, unity bundle, signature, state DB, prompt pack, or raw dialogue enters `PriconneRe-TL`.

### 6.1 Three-character pilot design

Choose the three pilot unit/form records by **relationship coverage**, not by arbitrary popularity:

1. **Pilot A — baseline form:** a normal `unit_data` record with Profile, Homescreen, and/or Guildhouse text.
2. **Pilot B — distinct costume/special form:** a second `unit_data` form, ideally of the same broader character as A, proving that variants remain separate source contexts and output scopes.
3. **Pilot C — relational edge case:** a unit whose skill/action data is shared with another unit or has RF level replacement/variant paths, proving that the adapter and shared-key workflow do not duplicate ownership.

The selected IDs are chosen only after inspecting the private DB relation graph. The plan deliberately does not invent game unit IDs or assume which characters expose a particular relation.

**Pilot corpus:** limit the first release to the selected units' supported profile/home/guildhouse/skill/skill-effect/RF text plus a small, explicit slice of non-Story Phase C3 entries. Include Story metadata only where an allowlisted metadata field is involved; do not include Story dialogue.

**Pilot acceptance checklist**

- [ ] All extracted records have stable `entry_id`, source table/PK/field provenance, and a traceable relational path.
- [ ] A and B remain distinct unit/form identities; a shared skill/action row is one translation item with multiple unit links.
- [ ] Every extracted entry is either deliberately excluded with a report reason or has a current work status.
- [ ] Existing XUAT translations seed candidates with exact source matches and import provenance.
- [ ] Every AI response passes strict JSON, source/context freshness, placeholder, NGUI, Unity, and codec checks.
- [ ] ChatGPT and Qwen review findings are reconciled; maintainer approval is explicit.
- [ ] The global baseline + staged key scan has zero unresolved conflicting JP-to-EN mappings.
- [ ] Compiled `.txt` files load in the intended XUAT test environment without malformed lines, key overwrite, placeholder damage, or formatting loss.
- [ ] In-game spot checks confirm correct character/form placement, skill meaning/mechanics, voice/tone, and visible tag/color behavior.
- [ ] A second Master DB snapshot produces correct `UNCHANGED`, `NEW`, `CHANGED`, and `REMOVED` behavior in a controlled fixture/update comparison; removed entries retain history.
- [ ] A clean Git diff shows only intended release text files. No source DB, private data, binaries, or Mimi internal state is present.

**Scale gate:** do not scale beyond the pilot until all checklist items pass, the private integration results are recorded, and the maintainer signs off on the adapter profiles and global collision report. After the pilot, add new categories in bounded increments rather than enabling every possible string column.

### 6.2 CI versus private verification

| Test class | CI (Windows + Ubuntu) | Private local verification |
|---|---|---|
| SQLite connection mode, query-only, progress handler | Synthetic DB | Real Master DB non-mutation check |
| Schema/PK/profile validation | Synthetic schemas and drift fixtures | Kyouka derived DB and, separately, `master.db` if supported |
| Relation grouping and RF replacement | Synthetic relation graphs | Verify actual relation graph and counts |
| State, delta, migration, corruption | Synthetic State DBs | Backup and integrity checks on local State DB copy |
| XUAT codec, parser, tags | Synthetic keys/values with ASCII escapes | Golden files from actual target XUAT tree |
| Community indexing and collisions | Synthetic nested `.txt` trees | Full local `PriconneRe-TL` audit |
| In-game behavior | Not available to CI | Controlled local game/XUAT test |
| Repository hygiene | Full CI enforcement | Manual review before push/PR |

Private tests must emit sanitized summaries, not copyrighted source text. Test fixture source files in the public repository should encode sample Japanese-like strings using ASCII `\\uXXXX` escapes or generated code points.

---

## 7. Risk Register, Hidden Traps & Concrete Mitigations

| Risk / failure mode | Why it is dangerous | Concrete mitigation and release gate |
|---|---|---|
| **1. Master DB schema drift** | A column or PK change can silently shift extraction or produce incomplete snapshots and false removals | Fingerprint required tables, columns, PKs, and relation anchors; explicit versioned profiles; fail before snapshot finalization; test both supported DB shapes separately |
| **2. Incorrect unit grouping by numeric ID/prefix** | Costume variants, special forms, and shared skill records can be assigned to the wrong character or duplicated | Derive associations only from verified relations; retain `unit_data` form identity; many-to-many link table; synthetic tests for shared and variant cases |
| **3. Shared skill/action/RF records duplicated per unit** | Duplicate translation work creates competing translations for one global Japanese key | One source entry per source locator; multiple `entry_unit_links`; assign multi-owner records to one `SHARED` batch scope; include all owners as context |
| **4. `unit_skill_data_rf` precedence misunderstood** | Wrong level/replacement text may be translated or an obsolete variant may be compiled | Encode actual join and precedence in adapter profile; preserve relation path and level metadata; private fixture verification and synthetic replacement cases; reject unresolved ambiguity |
| **5. `immutable=1` misunderstood or sidecar present** | An immutable connection can ignore concurrent journal activity; a changing input could yield a misleading snapshot | Require preflight absence of `-wal`/`-shm`; reject active/ambiguous sidecars; use immutable read-only URI and query-only; bounded progress handler; compare file metadata/hash before/after; document that the input must be a closed stable snapshot |
| **6. XUAT escaping order or `//` behavior wrong** | Keys can be truncated, parsed as comments, split on `=`, or altered on round-trip | Port the reference codec; pin its revision; golden byte-level tests for every reserved character and combinations; parse-back every staged file; do not approximate comment handling |
| **7. Placeholder or rich-text tag corruption by AI** | Runtime formatting breaks, code substitutions fail, or game UI displays malformed text | Token inventory and count/order checks; NGUI and Unity parser; validator runs at import, review, and compile; any unknown token/tag blocks until reviewed |
| **8. Global JP key collision across folders** | XUAT silently overwrites one English value with another despite separate directories | Build one recursive key index for baseline + staging; same pair consolidates to one `Shared` output; conflicting values hard-block compile; no force/last-write-wins option |
| **9. Community translation is stale or semantically ambiguous** | Old, context-specific, or conflicting community values can seed the wrong form/skill | Exact string match only for automatic seeding; keep source path/line/repo revision; seed as `DRAFTED`, never approved; ambiguous multi-entry mappings require review; fuzzy match is advisory |
| **10. LLM returns malformed JSON, changed IDs, or hallucinated markup** | Batch corruption, wrong-entry mapping, and unsafe XUAT output | Strict JSON parser with duplicate-key detection; exact expected-ID set; all-or-nothing import; deterministic placeholder/tag/codec checks; preserve raw response and reject invalid batches |
| **11. State DB or config corruption gets overwritten** | Translation memory and approval history can be permanently lost | Integrity check on open; explicit schema migrations; atomic config writes; on parse/corruption failure preserve `.corrupt.<timestamp>.bak` and stop; require explicit recovery; never silently initialize a fresh ledger at an existing path |
| **12. Incomplete extraction marked as removals** | Query timeout or unsupported schema can archive valid translations | Snapshot `PREPARING` until every required table and relation query passes; compare only complete snapshots; failed run records diagnostics but cannot alter removal state |
| **13. Approved text survives a changed JP source/context** | The old translation may be inaccurate or refer to a different skill level/form | Revision binds to `source_version_id`; approval binds to `context_sha256`; changed source makes a new `NEW` work row; material context change reopens review |
| **14. Output path traversal or accidental repository overwrite** | Generated files could escape the staging root or overwrite hand-maintained XUAT files | Canonical path containment checks; reject unsafe symlinks; compile only into a Mimi-owned new staging directory; no direct write into production tree; only clean manifest-owned files |
| **15. Private game data leaks into public repo/CI** | Copyrighted or sensitive game data becomes part of public Git history/artifacts | Synthetic CI fixtures only; ASCII `\\uXXXX` escapes; extension and content hygiene checks; private test outputs sanitized; scan PR diff and Actions artifacts |
| **16. Free AI quotas become an operational bottleneck** | The translation queue stalls or someone is tempted to use prohibited API automation | Persist work locally; keep batches small/configurable; resumable batch states; quota exhaustion leaves work pending; no API key requirement or browser scraping |
| **17. Reuse modules drift from their upstream repositories** | A copied helper can become incompatible or lose important fixes | Record upstream path/revision/license; add port tests; keep the fork isolated; periodically compare only when a concrete bug or compatibility need exists |
| **18. “Coverage” is overstated by duplicate JP keys** | Entry counts and runtime dictionary key counts can diverge materially | Publish entry coverage and unique-key coverage separately; report duplicate groups, conflicts, archived entries, and baseline-satisfied keys explicitly |

The release blockers with highest severity are: read-only input safety, complete snapshot guarantees, shared-record grouping, codec parity, placeholder/tag validation, global key collision detection, and State DB fail-closed behavior. These should receive tests before expanding extraction breadth.

---

## 8. Critical Design Trade-Offs & Decisions to Lock Before Stage 1

### 8.1 Recommended decisions

| Decision fork | Recommendation | Reason / consequence |
|---|---|---|
| Canonical state: SQLite vs JSONL/JSON | **SQLite canonical; JSON only for interchange/config/reporting** | Transactional state, indexes, foreign keys, append-only history, and standard-library support |
| Directly depend on Kyouka/Misora packages vs port modules | **Port small modules into Mimi with attribution and tests** | Independent deployment and stable CLI; avoids sibling-repo path coupling and version lockstep |
| Entry ID include text vs source locator | **Source locator only: table + canonical PK + field path** | Text changes become versions/deltas rather than new unrelated identities; compatible with Kyouka export semantics |
| Group by IDs/prefix vs relations | **Verified SQLite relations only** | Correct costume/form, shared-skill, and RF semantics |
| Duplicate entry per unit vs one shared identity | **One entry plus many-to-many unit links; one Shared batch for multi-owner text** | Prevents duplicate translation candidates and global key ambiguity |
| Snapshot deletion vs archive | **Archive; never delete translation memory** | Preserves review and translation history across JP removals/reintroductions |
| Reuse approved translation after source change | **No automatic carry-forward** | Translation revision is tied to exact JP source version; old revision is only memory/suggestion |
| Reuse after relation-context change | **Require re-review when semantic context fingerprint changes** | Same text can mean something different in a new skill/form relation |
| AI batch size | **Target 30–80, default near 50, hard max 80 plus payload cap** | Balances context with copy-paste friction; small groups remain small |
| AI reviewers | **Gemini translator; ChatGPT + Qwen independent QA; human approval** | Separation of language work and release authority; quotas can pause but not bypass gates |
| Reviewer quota fallback | **No approval promotion until configured review policy passes** | Prevents process drift when one free quota is unavailable |
| Codec strategy | **Faithful port of verified TextHelper-compatible behavior with golden tests** | Avoids locally invented escaping rules and runtime parser mismatch |
| Regex directives | **Reject `r:`/`sr:` literal-rule injection** | Mimi's supported output is literal key/value mapping only |
| Collision policy | **Global exact-key audit; identical pair consolidated, conflicting EN hard-blocks** | Folder structure does not partition the runtime dictionary |
| Unicode normalization | **Do not normalize source keys for matching or compilation** | Runtime key equality must remain exact; normalization can change the lookup key |
| Compiler write location | **New staging directory outside production repo** | Prevents accidental overwrite; enables deterministic diff and review |
| Output to production repo | **Maintainer-controlled copy/branch and Draft PR** | Mimi generates release artifacts but does not mutate the translation repository automatically |
| Master DB support | **Implement `derived-v1` first; add `master-v1` as a separate verified adapter** | Kyouka's derived DB has known anchors and provenance; separate adapters reduce schema guesswork |
| Runtime dependencies | **Python standard library only in core; test tools may be dev dependencies** | Zero-cost, simple Windows deployment, fewer supply-chain and install issues |
| Future GUI | **Defer until CLI and subprocess contract are stable** | Avoids duplicate business logic and premature UI maintenance |

### 8.2 Exact sign-off checklist before Stage 1 code

The Stage 1 owner should not begin production implementation until the maintainer has explicitly accepted each item below. Record the answers as short ADRs in `docs/adr/`.

**Repository and reuse**

- [ ] Confirm target repository name, default branch, license, Python packaging convention, and branch/worktree naming.
- [ ] Inspect actual Kyouka module source, tests, and license/attribution requirements for every module proposed for reuse.
- [ ] Inspect actual Misora module source, tests, and license/attribution requirements for every module proposed for reuse.
- [ ] Freeze the `entry_id` canonical encoding/hash test vectors from Kyouka `translation_export.py`.
- [ ] Confirm whether Kyouka will call Mimi by `py -3.12 -m mimi` and agree on JSON contract version and exit codes.

**Master DB and extraction**

- [ ] Approve `derived-v1` as the first supported adapter and define the acceptance evidence required before adding `master-v1`.
- [ ] Confirm the exact verified table/PK anchor list and required relation edges for unit, profile, home, guildhouse, skill, action, RF, Story metadata, and Phase C3 domains.
- [ ] Approve the extraction field allowlist and explicitly exclude Story dialogue/scripts and non-text binary content.
- [ ] Confirm the shared-entry policy: one source identity, many-to-many unit links, `SHARED:<category>` batch scope for multiple owners.
- [ ] Approve the Master DB preflight rule: closed stable snapshot, no `-wal`/`-shm`, immutable read-only URI, query-only, progress handler, and before/after integrity checks.

**State and Delta**

- [ ] Approve SQLite as the sole canonical State DB and JSON as interchange only.
- [ ] Approve stable source locator identity and separate source-version/context hashes.
- [ ] Approve `NEW -> DRAFTED -> REVIEWED -> APPROVED -> COMPILED` plus non-destructive `ARCHIVED` handling.
- [ ] Approve that source changes never inherit approval automatically and material relation/context changes trigger re-review.
- [ ] Approve fail-closed corruption behavior, `.corrupt.<timestamp>.bak` preservation, migration policy, and manual recovery ownership.

**XUAT and localization quality**

- [ ] Identify and pin the exact `TextHelper.cs` reference revision and representative target XUAT golden files.
- [ ] Confirm exact `//` behavior, output encoding/BOM, newline convention, and parser rules from the real target repository.
- [ ] Approve the protected placeholder grammar and NGUI/Unity tag allowlist.
- [ ] Approve a literal-key-only policy that rejects unsupported `r:`/`sr:` directives.
- [ ] Approve global conflict behavior: identical JP+EN consolidates; conflicting EN blocks all compilation until adjudicated.
- [ ] Confirm which existing community translations may seed Mimi and that imported content always remains a candidate until independently reviewed.

**AI workflow and release authority**

- [ ] Approve the exact JSON response schema and all-or-nothing batch import behavior.
- [ ] Approve target batch sizing and payload cap.
- [ ] Confirm Gemini Pro as translator, ChatGPT and Qwen as reviewers, and what happens when a reviewer quota is unavailable.
- [ ] Confirm that only the maintainer can transition an entry to `APPROVED` and trigger production compilation.
- [ ] Confirm manual official app/web interaction only; no paid APIs, cookies, reverse-engineered wrappers, or automated browser submissions.

**Pilot, CI, and repository hygiene**

- [ ] Name the private local owner of Kyouka-Reference fixture access and in-game pilot verification.
- [ ] Approve the three pilot unit/form records after relation inspection: baseline form, distinct costume/special form, and shared-skill/RF edge case.
- [ ] Confirm `PriconneRe-TL` remains read-only during import and that Mimi writes only to an isolated staging directory.
- [ ] Approve Windows + Ubuntu Python 3.12 CI with synthetic fixtures only.
- [ ] Approve binary/copyright hygiene gates and explicitly prohibit committing Master DBs, CDBs, Unity bundles, signatures, raw JP dialogue, State DBs, or private test outputs.
- [ ] Confirm the exact Stage 5 in-game/XUAT acceptance environment and the person responsible for final pass/fail.

### 8.3 Stage 1 go/no-go rule

**Go** only when the repository/reuse licenses, derived DB schema profile, entry ID vectors, read-only contract, State DB strategy, and test-hygiene rules are signed off.

**No-go** if the exact XUAT codec reference or relation behavior is being guessed, if the `master.db`/derived DB provenance is unclear, or if the project expects to begin with broad “extract all strings” logic. Those decisions are cheaper to settle before State DB data and translation batches exist.

---

**Recommended first implementation unit:** Stage 1 read-only connection factory + schema fingerprint + frozen `entry_id` test vectors. This is the foundation that every later module relies on, and it is small enough to validate before any translation data is written.
