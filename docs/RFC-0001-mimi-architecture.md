# RFC-0001: Mimi Translation Toolkit (`ImaterialC/Leave-it-to-Mimi`) — Master Architecture & ADR Baseline

- **Repository:** `ImaterialC/Leave-it-to-Mimi` (`D:\Leave-it-to-Mimi`)
- **Python Package / CLI:** `mimi` (`py -3.12 -m mimi`)
- **Runtime Baseline:** Python 3.12 stdlib-first (Windows 64-bit workstation; CI on `windows-latest` + `ubuntu-latest`)
- **Budget & Operating Model:** $0 paid LLM API spend; local-first SQLite State DB; human-approved XUAT `.txt` compilation
- **Synthesized From:** Multi-AI planning census in [`DraftPlan/`](../DraftPlan/) (`Neon.md`, `Qwen.md`, `Carbon_mimi_strategic_development_plan.md`, `GPT6.0Mimi-Strategic-Development-Plan.md`)
- **Status:** Draft PR Open for Independent Critique (GPT Red-Team & Maintainer Sign-Off)

---

## 1. Mission & Hard Ecosystem Boundaries

**Core Thesis:** Mimi is a deterministic localization build system backed by a single local SQLite State DB, where web-based LLMs act strictly as stateless linguistic workers behind schema-validated JSON contracts.

| Repository | Owned Responsibility | Non-Negotiable Boundary |
| :--- | :--- | :--- |
| `ImaterialC/Kyouka-Asset-Explorer-Beta` (v1.0.109, `86e58796`) | Read-only dataminer; decrypts Coneshell V3 `0003.cdb` into `master_cdb_derived.db` + `cdb_master_provenance.json` | Permanently read-only; invokes Mimi via CLI subprocess only (zero shared Python imports) |
| `ImaterialC/Leave-it-to-Mimi` | Read-only DB extraction, State DB, Delta engine, `PriconneRe-TL` audit/seeding, AI batching, 7-Gate validator, global collision gate, XUAT `.txt` compiler | Never edits `.unity3d` story bundles, never patches `master.db`/`.cdb`, never commits game binaries or copyrighted JP dialogue |
| `ImaterialC/Misora-Editor` | Downstream `.unity3d` visual novel story editor | Out of scope for Mimi; upstream reference for XUAT/NGUI/security logic only |
| `ImaterialC/PriconneRe-TL` (`404a2271`) | Production community XUAT `.txt` repository (`src/BepInEx/Translation/en/Text/...`, `src/BepInEx/config/AutoTranslatorConfig.ini`) | Receives strictly `APPROVED`, collision-free XUAT `.txt` files via human PRs; never stores State DBs, raw DBs, or work queues |
| `ImaterialC/Kyouka-Reference` | Local private fixtures (`sample/master.db`, `sample/masterdata_master_0003.cdb`) | Local-only verification target; never referenced or uploaded in public CI |

### Verified `PriconneRe-TL` Target Layout (Snapshot `404a2271`)
Inspection of `ImaterialC/PriconneRe-TL` confirms the live XUAT translation root is **`src/BepInEx/Translation/en/Text/`**, accompanied by `src/BepInEx/config/AutoTranslatorConfig.ini`, `src/BepInEx/Translation/en/RedirectedResources/`, and `.gdrive-sync-filter`. Existing `Text/` already contains domain directories (`Character/`, `GuildHouse/`, `Home Screen/`, `Item/`, `Ex Equip/`, `Caravan/`, `Enemy/`, `Mission/`, `Story/`, `System/`), top-level UI files, font/resizer files (`_01.font.txt`, `_01.resizer.txt`, `_02.resizer.txt`), `en_story_titles.txt`, and stray backup artifacts (`*.txt.bak2`). Mimi's indexer and compiler must explicitly respect this layout and ignore non-`.txt` backup artifacts while scanning all `.txt` files recursively for external key-space collisions.

---

## 2. Repository Structure & Module Reuse Map

Runtime state, Master DB copies, AI batch packs, audit reports, and compiled staging trees live inside a single `.gitignore`d runtime directory (`workspace/` in the main worktree, overridable via `--workspace` / `--state-db`) so Git stays copyright-safe and Antigravity feature worktrees never fork the State DB.

```text
Leave-it-to-Mimi/
├── .github/workflows/ci.yml           # Windows + Ubuntu (Python 3.12): pytest + hygiene gate
├── .gitignore                         # Blocks workspace/, *.db, *.sqlite*, *.cdb, *.unity3d, *.sig
├── pyproject.toml                     # Python >=3.12; runtime stdlib-only; dev: pytest, hypothesis, ruff
├── README.md
├── VENDOR.md                          # Provenance for adapted Kyouka/Misora modules (repo, commit, diff)
├── config/
│   ├── adapters_derived_v1.json       # Verified table/PK anchors & allowlisted fields
│   ├── routing_rules.json             # Canonical XUAT output paths & per-field visible UI char budgets
│   ├── aliases.json                   # Adapted from Kyouka: Kana/Romaji, character & costume aliases
│   └── glossary.json                  # Cygames codenames, mechanics, magnitude lexicon
├── docs/
│   ├── RFC-0001-mimi-architecture.md
│   ├── CLI_CONTRACT.md                # Subprocess JSON envelope v1 & exit codes (for Kyouka)
│   ├── CODEC_SPEC.md                  # XUAT TextHelper.cs + PriconneRe-TL fork truth table
│   ├── RUNBOOK.md                     # Solo maintainer zero-budget batch loop
│   └── adr/                           # ADR-0001 through ADR-0010
├── schemas/
│   ├── cli_envelope.v1.schema.json
│   ├── ai_batch_response.v1.schema.json
│   └── batch_manifest.v1.schema.json
├── scripts/
│   ├── check_repo_hygiene.py          # Pre-commit & CI blocker: binaries, >1MB files, raw JP literals
│   └── verify_private_samples.py      # Local-only verifier for D:\Kyouka-Reference\sample\ & PriconneRe-TL
├── src/mimi/
│   ├── __init__.py
│   ├── __main__.py                    # `py -3.12 -m mimi`
│   ├── cli.py                         # Argparse CLI + `--json` UTF-8 stdout envelope
│   ├── exit_codes.py                  # Stable contractual exit codes
│   ├── config.py                      # Fail-closed config loader & Misora-ported path guards
│   ├── masterio/
│   │   ├── readonly.py                # Sole Master DB connection factory (ro+immutable, query_only, watchdog)
│   │   ├── schema_probe.py            # SHA-256 anchor verifier + dynamic column-family slot detector
│   │   └── adapters/
│   │       ├── base.py
│   │       ├── derived_v1.py          # Stage 1-2 primary adapter (`master_cdb_derived.db`)
│   │       └── master_v1.py           # Added only after separate verification
│   ├── extract/
│   │   ├── entry_id.py                # Byte-identical port of Kyouka `translation_export.py` ID function
│   │   ├── db_text.py                 # Separates `raw_text` (DB literal) vs `key_text` (runtime string)
│   │   ├── relations.py               # Verified SQLite joins: Unit->Profile/Home/Room/Skill->Action->RF
│   │   └── catalog.py                 # Allowlisted Story Metadata & Phase C3 non-Story tables
│   ├── state/
│   │   ├── db.py                      # SQLite WAL SSOT, `integrity_check`, `.corrupt.<UTC>.bak` quarantine
│   │   ├── migrations/0001_init.sql
│   │   ├── transitions.py             # Single transactional state-machine service + `state_events`
│   │   └── export_jsonl.py            # Regenerable plain-text JSONL backup/audit snapshot
│   ├── delta/
│   │   ├── engine.py                  # `PREPARING -> COMPLETE` snapshot diff + mass-removal circuit breaker
│   │   └── reports.py
│   ├── xuat/
│   │   ├── codec.py                   # Single-pass TextHelper.cs encoder/decoder + `//` & `%3D` guards
│   │   ├── lookup_forms.py            # 4-form XUAT whitespace runtime lookup modeling
│   │   ├── tags.py                    # NGUI (`[RRGGBB]`/`[-]`), Unity rich text, placeholders, `visible_len`
│   │   ├── indexer.py                 # Recursive read-only `PriconneRe-TL` tree scanner
│   │   ├── auditor.py                 # Misora-style anomaly, coverage, and safe seeder
│   │   ├── collisions.py              # 4-class global key-space aggregator & hard-block reporter
│   │   └── compiler.py                # Two-phase APPROVED-only staged emitter + parse-back verification
│   └── workflow/
│       ├── glossary_matcher.py        # Substring-filtered glossary & magnitude injection
│       ├── batch_builder.py           # 30-80 entry + ~12k char bounded packs with context & diff hints
│       ├── validator.py               # 7-Gate deterministic validator + surgical micro-repair generator
│       ├── review.py                  # ChatGPT QA / Qwen escalation ingestion & human approval CLI
│       └── clipboard_win.py           # Zero-dependency Win32 `ctypes` UTF-16LE clipboard helper
└── tests/
    ├── fixtures/synthetic_master.py   # Pure-Python synthetic SQLite DB builder (ASCII \uXXXX only)
    ├── golden/codec_vectors.json      # ASCII/\uXXXX XUAT truth-table vectors
    ├── unit/
    └── integration/
```

---

## 3. Data Model, State Machine & Delta Engine

### 3.1 Authoritative Store (`ADR-0001`)
One local **SQLite database** (`workspace/state/mimi_state.sqlite3`, `WAL` mode, `PRAGMA foreign_keys = ON`, `synchronous = FULL`) is the sole source of truth. Optional `mimi state export-jsonl` produces sorted, regenerable plain-text backups. On open, Mimi runs `PRAGMA integrity_check`; any unreadable or corrupt State DB or config JSON is quarantined to `<name>.corrupt.<UTC>.bak` and Mimi exits fail-closed (Exit `6`) without auto-recreating an empty DB.

### 3.2 Identity & Relational Separation (`ADR-0003`)
1. **Stable Locator (`entry_id`):** Deterministic hash/key of `(source_table, canonical_record_key, field_path)` matching Kyouka `src/translation_export.py` byte-for-byte. Never embeds JP text, translation text, or unit alias.
2. **Immutable Source Version (`source_version_id`):** Captures `(entry_id, raw_text, key_text, source_sha256, placeholder_sig, tag_sig)`.
   - `raw_text`: Exact verbatim SQLite string (e.g., literal `\n` if stored as two chars in DB).
   - `key_text`: Decoded runtime string received by XUAT (never `NFKC`-normalized or `.strip()`ped).
   - Hash lookups always perform a second exact-string equality check.
3. **Semantic Context Fingerprint (`context_sha256`):** Hashes category, relational unit links, RF replacement level/parent skill, and UI budget metadata.
4. **Many-to-Many Ownership (`entry_unit_links`):** `unit_data` rows remain distinct unit/costume forms (linked to base character only via verified DB parent relation, never numeric ID prefix guessing). Shared `skill_data` / `skill_action` rows produce **one** `entry_id` linked to *N* units; `unit_skill_data_rf` rows record explicit replacement precedence and batch alongside their base skill.

### 3.3 Core Tables (Logical Contract)
* `schema_meta`
* `master_snapshots` (`snapshot_id` PK, `status`: `PREPARING | COMPLETE | FAILED`, `db_sha256`, `schema_fingerprint`, `adapter_profile`, `provenance_json`, `run_hash` UNIQUE)
* `snapshot_tables` (`(snapshot_id, table_name)` PK, `row_count`, `pk_fingerprint`, `content_sha256`, `status`)
* `entries` (`entry_id` PK, `source_table`, `record_key`, `field_path`, `presence`: `ACTIVE | REMOVED | ARCHIVED`, `compile_policy`: `AUTO | EXCLUDE | SHARED_FORCE`, `exclude_reason`)
* `source_versions` (`source_version_id` PK, `entry_id` FK, `raw_text`, `key_text`, `source_sha256`, `placeholder_sig`, `tag_sig`, `UNIQUE(entry_id, source_sha256)`)
* `snapshot_entries` (`(snapshot_id, entry_id)` PK, `source_version_id` FK, `delta_kind`, `category`, `context_sha256`, `min_ui_char_budget`)
* `entry_unit_links` (`(snapshot_id, entry_id, unit_id, relation_path, relation_role)` PK)
* `entry_work` (`(entry_id, source_version_id)` PK, `status`: `NEW | DRAFTED | REVIEWED | APPROVED | NEEDS_RETRANSLATION | FLAGGED`, `selected_revision_id`, `reviewed_context_sha256`, `approved_by`, `approved_at`)
* `translation_revisions` (append-only candidates bound to `(entry_id, source_version_id)`, `origin`: `AI_GEMINI | AI_CHATGPT_FIX | AI_QWEN_FIX | PRICONNERE_SEED | TM_EXACT_MATCH | MANUAL`, `validator_verdict`, `validator_report_json`)
* `review_events`, `state_events` (immutable audit trail; all state transitions executed via a single `BEGIN IMMEDIATE` service)
* `batches`, `batch_items` (pinned `source_version_id` + `context_sha256`)
* `external_keys` (indexed unmanaged `PriconneRe-TL` key-space), `global_key_overrides`, `compile_runs`, `compile_items`, `audit_findings`

### 3.4 Lifecycle State Machine & Derived `COMPILED` View (`ADR-0005`)
```text
NEW ──(validator PASS)──► DRAFTED ──(QA PASS)──► REVIEWED ──(human `mimi approve`)──► APPROVED
 ▲                           ▲  │                                                        │
 │                           └──┴──(QA ISSUE / FLAGGED -> micro-repair / fix)            │
 │                                                                                       ▼
 └──(JP source changed on patch -> new source_version_id; prior EN kept as hint)── [v_compiled = derived view]
```
* **`COMPILED` is a derived SQL view (`v_compiled`)** joining `APPROVED` current-source entries against `compile_items` of the latest `OK` compile run—so recompiles and rollbacks never overwrite `APPROVED` state.
* **Compile Eligibility Invariant:** `presence = 'ACTIVE'` AND `status = 'APPROVED'` AND `translation_revisions.source_version_id == current snapshot source_version_id` AND `reviewed_context_sha256 == current context_sha256` AND `compile_policy != 'EXCLUDE'`.

### 3.5 Fail-Closed Delta Engine
1. **Read-Only Preflight:** Refuse open if `-wal`, `-shm`, or `-journal` sidecars exist next to input Master DB. Open strictly via URI `file:<encoded_path>?mode=ro&immutable=1`, `PRAGMA query_only = ON`, bounded `set_progress_handler`, and verify identical file SHA-256 + directory listing before/after extraction.
2. **Schema & Dynamic Slot Probe:** Verify table/PK anchors against `adapters_derived_v1.json` and inspect `PRAGMA table_info` against numbered column families (`^main_skill_\d+$`, `^action_\d+$`, `^sp_skill_\d+$`) to emit explicit `SCHEMA_DRIFT` warnings or fail before snapshot finalization.
3. **Atomic Snapshot Completion:** Snapshots start `PREPARING` and transition to `COMPLETE` only if all required tables and relations succeed. Incomplete runs never mark entries `REMOVED`.
4. **Mass-Removal Circuit Breaker:** If any table loses `> 20%` of its active entries in a single ingest, abort transaction (Exit `4`) unless `--allow-mass-removal` is explicitly supplied.
5. **Diff Rules:**
   - `UNCHANGED`: Same `entry_id` and exact `key_text` -> preserve status. If `context_sha256` changed materially, flag for re-review without discarding translation.
   - `NEW`: Absent previously -> create `NEW` row. If an unambiguous identical `key_text` is already `APPROVED` in State DB (or `ARCHIVED` TM), offer it as `TM_EXACT_MATCH` candidate (never silently auto-approved across unrelated entries without check).
   - `CHANGED`: Same `entry_id`, different `key_text` -> create new `source_version_id` + `NEEDS_RETRANSLATION` work row; preserve old `raw_text` + old `APPROVED` EN as inline diff hints for the next batch.
   - `REMOVED`: Absent in `COMPLETE` snapshot -> set `presence = 'REMOVED'`; retain all translations and history intact so returning seasonal/event entries restore cleanly.

---

## 4. XUAT Codec, Global Collision Gate & Misora-Style Audit

### 4.1 XUAT Codec Contract (`ADR-0007`)
Mimi implements a single-pass scanner/encoder (never chained `.replace()`), verified in Stage 3 against both upstream `TextHelper.cs` AND `PriconneRe-TL`'s shipped `Kevga/XUnity.AutoTranslator` fork + `src/BepInEx/config/AutoTranslatorConfig.ini`:
* **Reserved Escapes:** `\` -> `\\`, `=` -> `\=`, LF -> `\n`, CR -> `\r`. Literal tabs pass through unmodified (never emit `\t`).
* **`//` Asymmetry Guard (CRITICAL):** Upstream `TextHelper.cs` writes `//` as `\/\/`, while its reader's unknown-escape branch retains backslashes before `/`. Until end-to-end runtime behavior in the `PriconneRe-TL` fork is golden-verified, any key/value containing `//` is hard-blocked (`XUAT_DOUBLE_SLASH_UNVERIFIED`) rather than silently mangled.
* **`%3D` Legacy Guard:** Block or explicitly flag literal `%3D` in keys/values (decoded as `=` by legacy XUAT reader).
* **Directive Prohibition:** Strictly reject `r:` and `sr:` regex directives in AI output and compiled literal outputs; quarantine pre-existing regex lines during `PriconneRe-TL` audits without modifying them.
* **Tag & Visible Length Validator (`xuat/tags.py`):**
  - Exact multiset preservation for `{0}`, `{1}`, `%s`, `%d`, `{{A}}`.
  - Strict NGUI hex/format grammar (`[RRGGBB]`, `[RRGGBBAA]`, `[-]`, `[b]`/`[/b]`, etc.) so literal `[EX]`/`[SP]` are never misflagged.
  - Balanced Unity rich-text tags (`<color=...>...</color>`, `<b>...</b>`).
  - `visible_len(text)` strips invisible markup before checking `min_ui_char_budget`.

### 4.2 Four-Class Global Key-Space Collision Gate (`ADR-0008`)
Because XUAT merges all `.txt` files recursively under `src/BepInEx/Translation/en/Text/` into one flat dictionary at runtime, `mimi compile` aggregates **all** eligible Mimi entries PLUS all unmanaged `external_keys` from `D:\PriconneRe-TL` before writing a single byte:

| Collision Class | Condition | Deterministic Compiler Action |
| :--- | :--- | :--- |
| **Class A** | Same exact `key_text` + identical `en_text` across `>= 2` entries/units | Consolidate to **one** line under managed `Shared/<domain>.txt`; record all source `entry_id`s in manifest |
| **Class B** | Same exact `key_text` + **conflicting** `en_text` | **HARD BLOCK (Exit `5`)** — zero `--force` flag permitted; emit `conflict_report.{md,json}` for human resolution |
| **Class C** | Distinct raw keys colliding under XUAT's 4-form whitespace lookup with conflicting `en_text` | **HARD BLOCK (Exit `5`)** — prevents silent runtime overwrite |
| **Class D** | Candidate `key_text` exists in unmanaged `PriconneRe-TL` files with different `en_text` | **HARD BLOCK (Exit `5`)** unless explicitly resolved via recorded override/adoption manifest; if identical EN, treat as baseline-satisfied without duplicating |

Output writes atomically to a fresh staging directory (`workspace/out/<compile_id>/`), parses back every emitted file to prove codec equivalence, writes a deterministic manifest (no wall-clock timestamps inside `.txt` headers), and leaves production `D:\PriconneRe-TL` untouched until human copy + GitHub PR.

### 4.3 `PriconneRe-TL` Audit & Safe Seeding (`ADR-0006`)
* `mimi tl audit --tl-root D:\PriconneRe-TL` scans read-only (ignoring non-`.txt` backup files such as `*.bak2`) and reports: `DUPLICATE_IDENTICAL`, `DUPLICATE_CONFLICT`, `BAD_ESCAPE`, `TAG_OR_PLACEHOLDER_MISMATCH`, `REGEX_DIRECTIVE`, `UNMATCHED_EXTERNAL` (logged as `INFO`, preserved as external key-space), and dual coverage metrics (**entry coverage** AND **unique-JP-key coverage**).
* `mimi tl seed --tl-root D:\PriconneRe-TL` matches exact decoded keys only. Anomalous/conflicting entries seed as `FLAGGED`. Clean, anomaly-free, collision-free matches seed as `DRAFTED` (`origin = 'PRICONNERE_SEED'`) and may be bulk-promoted via explicit human command `mimi approve --import-run <id> --clean-only` after a sampled spot-check.

---

## 5. Zero-Budget Multi-AI Workflow & Antigravity Execution

### 5.1 Solo-Maintainer Batch Loop ($0 Paid API, `ADR-0009`)
1. **Pack (`mimi batch create`):** 30–80 entries AND `<= 12,000` JP chars per `(unit_id, category)` (or `SHARED:<category>` for multi-owner skills). Auto-injects Character Voice Card (`aliases.json`), substring-filtered glossary, approved base-unit sibling examples (for costume variants), `min_ui_char_budget`, and `prev_jp` + `prev_en` diff hints for `CHANGED` rows. Supports both file upload (`prompt_translate_gemini.md`) and zero-mojibake Windows UTF-16LE clipboard (`--clipboard`).
2. **Primary Translation (Gemini Pro Web):** Returns strict JSON array:
   ```json
   [{"entry_id": "...", "translation": "...", "review_note": ""}]
   ```
3. **7-Gate Deterministic Validator (`mimi batch import`):**
   - **Gate 1:** Strict JSON (strips at most one outer ```` ```json ```` fence; rejects duplicate keys, extra properties, unknown/duplicate `entry_id`s).
   - **Gate 2:** Exact placeholder multiset + balanced NGUI/Unity tags.
   - **Gate 3:** XUAT codec round-trip + zero `r:`/`sr:` directives + zero raw control chars.
   - **Gate 4:** Residual CJK/kana leakage & `\uFFFD` hygiene check.
   - **Gate 5:** Numeric & magnitude fidelity warning/guard for skill descriptions.
   - **Gate 6:** `visible_len(translation) <= min_ui_char_budget` check.
   - **Gate 7:** Locked glossary term check (warning/configurable block).
4. **Surgical Micro-Repair:** If 3 of 60 entries fail validation, Mimi stages the 57 passing entries and emits `repair_prompt.md` containing **only the 3 failed entries + exact error codes** (max 2 retries, then manual `--origin human`).
5. **Tiered QA & Human Approval:**
   - **ChatGPT (Primary QA):** Reviews JP fidelity, skill mechanics, lore, and natural American English; any suggested edit re-passes all 7 gates as a new revision (`AI_CHATGPT_FIX`).
   - **Qwen (Targeted Escalation Only):** Invoked only for entries flagged with `ISSUE:` notes, idioms/wordplay disputes, glossary conflicts, or Class B collision rewording.
   - **Maintainer (`mimi approve`):** Sole authority to promote `REVIEWED -> APPROVED`.

### 5.2 CLI & Kyouka Subprocess Contract v1
```powershell
py -3.12 -m mimi --json ingest --master-db "D:\CDN\master_cdb_derived.db" --provenance "D:\CDN\cdb_master_provenance.json" --state-db "D:\Leave-it-to-Mimi\workspace\state\mimi_state.sqlite3"
```
* **`stdout` (with `--json`):** Single UTF-8 JSON envelope (`contract_version: 1`, `ok`, `command`, `exit_code`, `summary`, `warnings`, `errors`, `artifacts`). `sys.stdout.reconfigure(encoding="utf-8")` enforced at startup.
* **`stderr`:** Human-readable logs only.
* **Contractual Exit Codes:** `0` OK · `2` CLI/usage error · `3` Master DB read-only/sidecar/timeout failure · `4` Schema drift or mass-removal circuit breaker · `5` Global XUAT key collision hard-block · `6` Corrupt State DB/config (fail-closed quarantine) · `7` Validation gate failure.

### 5.3 Antigravity (AG), Git Worktrees & Multi-AI Critique Loop
* Each stage starts with a GitHub Issue contract and an Antigravity `/plan` scoped to 1–3 modules on a feature branch inside an isolated Git worktree (`D:\worktrees\mimi-stage1`), never mutating `main` directly and never duplicating `workspace/`.
* **CI (`windows-latest` + `ubuntu-latest`, Python 3.12):** `pytest` over pure synthetic ASCII `\uXXXX` fixtures + `scripts/check_repo_hygiene.py`.
* **Critique Routing:** Code & architecture critiques happen directly on **GitHub Issues and Draft PR comments** (with **GPT** as unbiased code/contract critic and **Neon** assisting browser/research & planning); **Qwen** receives offline text review packs when needed.

---

## 6. Phased Roadmap & 3-Character In-Game Pilot

| Stage | Scope | Exit Criteria (Definition of Done) |
| :--- | :--- | :--- |
| **Stage 1: Foundation & Read-Only Guard** | Repo skeleton, CI + `check_repo_hygiene.py`, `masterio/readonly.py` (preflight sidecar block + `ro&immutable=1` + `query_only` + watchdog), `schema_probe.py`, `entry_id.py` (Kyouka parity), `state/db.py` (WAL + `.corrupt.*.bak`), CLI envelope v1 (`init`, `db inspect`) | Green Windows + Ubuntu CI; zero sidecars/mutation proven; corrupt DB quarantine tested; `entry_id` parity vectors match Kyouka `src/translation_export.py` byte-for-byte |
| **Stage 2: Relational Extractor & Delta Engine** | `derived_v1` adapter (`ADR-0004`) for Profile, Homescreen, Guildhouse, Skills, Skill Effects, RF Variants, Story Metadata, and allowlisted Phase C3 tables; `db_text.py` (`raw_text` vs `key_text`); `PREPARING -> COMPLETE` Delta + mass-removal breaker | Table-driven Delta tests (`NEW`/`UNCHANGED`/`CHANGED`/`REMOVED`/`RESTORED` + incomplete snapshot guard); shared-skill & RF fixtures verified; local private check on `D:\Kyouka-Reference\sample\` matches Kyouka export counts |
| **Stage 3: XUAT Codec, `PriconneRe-TL` Audit & Collision Gate** | Pin `PriconneRe-TL` fork `TextHelper.cs` + `AutoTranslatorConfig.ini`; `codec.py`, `lookup_forms.py`, `tags.py`, `indexer.py`, `auditor.py`, `collisions.py` (Classes A–D) | Golden codec & property round-trip tests pass; `//` blocker & `%3D` hazard tested; read-only audit of `D:\PriconneRe-TL` produces clean anomaly + dual coverage report; Class A–D collision traps proven |
| **Stage 4: Multi-AI Batcher, 7-Gate Validator & Compiler** | `glossary_matcher.py`, `batch_builder.py`, `validator.py` + surgical micro-repair, `clipboard_win.py`, `review.py`, `compiler.py` (staged atomic emit + parse-back proof) | Mutation tests prove all 7 gates catch bad JSON/IDs/tags/numbers/`r:`; partial-failure micro-repair tested; byte-stable recompiles proven; Kyouka subprocess contract snapshot test green |
| **Stage 5: Mandatory 3-Character In-Game Pilot & Scale-Out** | Execute full loop on 3 structurally distinct units (1: mature base unit w/ 6-Star + RF skills, 2: costume variant of Unit 1, 3: recent unseeded unit w/ complex NGUI/placeholder skills); verify in-game with XUAT; run 2-snapshot patch simulation | In-game check confirms intact NGUI colors, live `{0}` numbers, RF variants, zero menu overwrites, clean XUAT log, clean revert on removal, and clean simulated patch delta; first production PR to `PriconneRe-TL` validated |
