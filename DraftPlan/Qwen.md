# Mimi (`ImaterialC/Mimi-Translation-Kit`) — Strategic Development Plan

**Role:** Principal Software Architect / Localization Systems Engineer · **Date:** 2026-12-08 · **Status:** Pre-Stage-1, for cross-AI census comparison · **Budget:** $0 metered API spend, stdlib-only core, solo maintainer

---

## 1. Executive Summary & Architectural Philosophy

**Core thesis: Mimi is a deterministic state machine with AI-shaped holes in it — never an AI wrapper with a database bolted on.** Every byte that touches disk, every ID, every diff, every XUAT line is produced by reproducible Python. The only non-deterministic components (Gemini translation, ChatGPT/Qwen review) are quarantined behind file-based contracts and a fail-closed validator. This makes the system debuggable by one person, survives frequent JP patches, and survives model/quota churn without rework.

Five load-bearing principles:

1. **SQLite is truth; files are views.** One authoritative State DB (ACID, indexed, single-file backup). Batch packs, prompt packs, reports, manifests, and XUAT output are *regenerable exports*. Nothing authoritative ever lives in a JSON file a human or AI can half-edit.
2. **Own the row, not the character.** An entry is `(source_table, record_key, field_path)` — the same identity scheme Kyouka already ships. Unit/character association is a many-to-many *link* used only for batching and context. This dissolves the shared-skill, costume-variant, and RF-replacement traps structurally instead of patching them with ID-prefix heuristics.
3. **The XUAT key-space is global and hostile.** Folder layout is cosmetic; the runtime dictionary is flat. The compiler treats key collisions (including XUAT's whitespace-equivalent lookup forms and keys already present in `PriconneRe-TL`) as **hard build failures**, never warnings.
4. **Fail closed, lose nothing.** Corrupt state → quarantine `.corrupt.*.bak` and stop. Disappeared JP text → `REMOVED`, never deleted. Changed JP text → demote status, keep history. Unknown schema → block ingest with a drift report. No silent recovery paths anywhere.
5. **Vendor, don't couple.** Kyouka is frozen at v1.0.109 and Misora is out-of-scope downstream. Copy their proven modules into Mimi with pinned provenance (`VENDOR.md`), never `sys.path`-hack across repos. Mimi runs standalone on any Python 3.12 with zero third-party runtime deps; Kyouka integration is a versioned subprocess contract, not a code dependency.

**Non-goals (locked):** no story-bundle editing (Misora's domain), no `master.db` patching, no story body dialogue, no GUI in v1 (the CLI JSON contract *is* the future GUI seam), no paid APIs, no browser automation, no game assets in git.

---

## 2. Proposed Repository Structure, Module Reuse Map & CLI Contract

### 2.1 Repository layout

```text
Mimi-Translation-Kit/
├── pyproject.toml                  # stdlib-only runtime; console_script "mimi"; dev extras: pytest, hypothesis
├── README.md
├── VENDOR.md                       # per-file provenance: source repo, commit/tag, local diff summary
├── .gitignore                      # var/, *.db, *.cdb, *.unity3d, *.sig, batches/, out/ (defense in depth)
├── .gdrive-sync-filter             # mirror of PriconneRe-TL's existing convention: code-only Drive shares
├── docs/
│   ├── ARCHITECTURE.md
│   ├── CONTRACTS.md                # CLI JSON envelopes, exit codes, Kyouka contract v1, AI response schemas
│   ├── CODEC_SPEC.md               # XUAT truth table (verified against TextHelper.cs + TL plugin fork)
│   ├── STATE_SCHEMA.md             # DDL + migration policy + delta decision table
│   ├── RUNBOOK.md                  # the zero-budget operational loop, step by step
│   └── adr/ADR-0001-*.md …         # one ADR per locked decision in §8
├── src/mimi/
│   ├── __main__.py  cli.py         # argparse subcommands; --json machine mode; stable exit codes
│   ├── masterio/                   # ro_open.py (URI ro+immutable, query_only, progress guard), fingerprint.py
│   ├── extract/                    # entry_id.py (Kyouka-identical), anchors.py, relations.py, db_text.py,
│   │   └── categories/             # declarative registry: one module per category, table/field specs
│   ├── state/                      # db.py, integrity.py, backups.py, migrations/0001_init.sql …
│   ├── delta/                      # engine.py, report.py
│   ├── codec/                      # xuat.py, ngui.py, placeholders.py, lookup_forms.py
│   ├── tmaudit/                    # index.py, ingest.py, anomalies.py, coverage.py
│   ├── batch/                      # builder.py, context.py, packs.py, validator.py
│   ├── review/                     # packs.py, verdicts.py
│   ├── compile/                    # keyspace.py, conflicts.py, writer.py, manifest.py
│   └── util/                       # paths.py (Misora security port), hashing.py, jsonio.py (atomic writes)
├── tests/                          # PUBLIC: synthetic fixtures only
│   ├── fixtures/synthetic/*.sql    # ASCII / \uXXXX-escaped synthetic master schemas + rows
│   ├── golden/codec_vectors.json   # XUAT encode/decode truth-table vectors
│   └── unit/ integration/
├── tools/
│   ├── make_synthetic_fixture.py
│   ├── verify_private_samples.py   # local-only runner against D:\Kyouka-Reference\sample\ (never CI)
│   ├── hygiene_scan.py             # pre-commit + CI: binary/JP-literal leak scanner
│   └── kyouka_hook.py              # thin wrapper: derived.db path → mimi ingest (no Kyouka changes)
└── var/                            # GITIGNORED runtime workspace (single instance, main worktree only)
    ├── mimi.config.json            # workspace paths; fail-closed load
    ├── state/mimi_state.sqlite3
    ├── batches/B-*/                # prompt packs + AI responses (contain JP literals → never committed)
    ├── reports/                    # delta, audit, coverage, conflict reports
    └── out/                        # compile staging → human copies into TL repo for PR
```

**Hygiene invariant:** anything containing real JP dialogue (`var/`, batch packs, responses, staging output) is gitignored *and* caught by `hygiene_scan.py` in pre-commit + CI. Public tests use synthetic fixtures; the only Japanese in committed code is short functional strings as ASCII `\uXXXX` escapes.

### 2.2 Module reuse map

| Mimi module | Source | Strategy |
|---|---|---|
| `extract/entry_id.py` | Kyouka `translation_export.py` | **Port byte-identical algorithm.** Cross-tool `entry_id` parity is a hard test (Stage 2 exit criterion). |
| `extract/anchors.py` | Kyouka `cdb_anchor_map.py` (+ `cdb_master_adapter.py`) | Vendor SHA-256 anchor maps for the 20 verified non-Story tables + `unit_data`; extend registry for Phase C3 tables against `MASTER_DB.md`. |
| `extract/relations.py` | Kyouka `metadata_catalog.py` | Port `Unit → Skill → Action → RF` traversal, `unit_comments`, `room_unit_comments`; add verified costume/variant parent link per the ledger. |
| `extract/categories/*` | Kyouka `master_db_translation.py` | Reference for full-category coverage; re-implement as declarative registry (table, PK serialization, field paths, category, context builder). |
| `delta/engine.py` | Kyouka `delta_update.py` | Adapt `build_master_record_snapshot()` concept, **re-scoped from per-row to per-translatable-field** + `context_hash`. |
| `batch/context.py`, glossary | Kyouka `alias_catalog.py` + `config/aliases.json`, `glossary.py` | Vendor data + transliteration; aliases/glossary are curated romaji/codenames, safe to commit. |
| `codec/xuat.py` | Misora `text_encoding.py` | Port, then **re-verify against XUAT `TextHelper.cs` truth table** (§4.1) — do not trust the port blindly. |
| `codec/ngui.py` | Misora `ngui_tags.py` | Port `[FFBB00]`/`[-]` parse/balance validation; extend to Unity rich-text tags. |
| `tmaudit/index.py`, `anomalies.py` | Misora `xuat_index.py`, `xuat_cleanup.py` | Port recursive tree indexing, dedup/anomaly detection; add global collision classes (§4.3). |
| `compile/keyspace.py` | Misora `xunity_sync.py` | Port conflict-handling concepts; the hard-block gate and Shared consolidation are **built fresh**. |
| `util/paths.py` | Misora `security.py` | Port path-safety guards for TL tree walks and import. |
| `state/*`, `batch/validator.py`, `review/*`, `compile/writer.py`, CLI/contracts | — | **Build fresh.** This is Mimi's actual novel value; nothing upstream does it. |

Vendoring rule: every copied file gets a provenance header (repo, tag/commit, date) and a `VENDOR.md` row. Kyouka is permanently frozen, so drift risk is one-directional (Mimi evolves; upstream never does).

### 2.3 Data flow

```text
 Kyouka v1.0.109 (frozen)                    MIMI (deterministic Python)                         HUMANS + WEB AI
 ────────────────────────    ┌──────────────────────────────────────────────────┐   ─────────────────────────────
 0003.cdb ──decrypt──►       │ masterio (ro+immutable, query_only, progress cap) │
 master_cdb_derived.db ────► │   └► extract (registry + relations + anchors)     │
 cdb_master_provenance.json  │        └► delta engine ──► STATE DB (SQLite) ◄──┐ │
                             │                              │                 │ │
 D:\PriconneRe-TL ─────────► │ tmaudit: index/ingest/seed ──┤ (TM + external   │ │
 (existing .txt tree)        │                              │  key-space)      │ │
                             │ batch builder ──► var/batches/B-*/prompt.md ────┼─┼──► Gemini Pro (web) ──► response.json
                             │ validator ◄──────────────────┼─────────────────┼─┼──── mimi response import
                             │ review pack ─────────────────┼─────────────────┼─┼──► ChatGPT / Qwen (web) ──► verdicts.json
                             │ approvals (human CLI) ───────┘                 │ │
                             │ compile: keyspace gate + conflict hard-block   │ │
                             │   └► var/out/ (XUAT .txt + manifest) ──────────┼─┼──► human PR ──► PriconneRe-TL ──► in-game XUAT
                             └──────────────────────────────────────────────────┘
```

### 2.4 CLI contract (v1)

All commands: human-readable log → stderr; `--json` → single JSON envelope → stdout. Envelope: `{"contract_version": 1, "command": "...", "ok": bool, "result": {...}, "warnings": [], "errors": []}`.

| Command | Purpose |
|---|---|
| `mimi init --workspace D:\Mimi-Translation-Kit` | Create `var/`, config, State DB (refuses to overwrite existing) |
| `mimi ingest --master <path> [--provenance <json>] [--label jp-2026-12]` | Fingerprint → extract → delta → atomic state update |
| `mimi status` / `mimi delta report --from S1 --to S2` | Counts per category/status; diff report (MD + JSON) |
| `mimi tl import --repo D:\PriconneRe-TL [--dry-run]` | Seed TM from community tree with provenance |
| `mimi tl audit [--report-dir …]` | Anomalies, duplicates, coverage, external key-space index |
| `mimi batch create --unit <id> --category <cat> [--max 80]` | Build 30–80-entry pack + context + JSON skeleton |
| `mimi response import --batch B --file resp.json --origin gemini` | Validate + store candidates |
| `mimi review pack --batch B --reviewer chatgpt` / `mimi review import --batch B --file v.json` | QA loop |
| `mimi approve --batch B [--entry …]` / `mimi reject --entry … --reason …` | **Human-only** state promotion |
| `mimi compile --check` / `mimi compile --stage --out var\out` | Collision gate; deterministic XUAT writer + manifest |
| `mimi coverage [--unit …] [--json]` | Real coverage: total / seeded / approved / compiled |
| `mimi doctor` / `mimi backup` | Integrity checks, quarantine, pre-migration backups |

**Exit codes (contractual):** `0` OK · `2` usage/validation failure · `3` compile blocked (conflict) · `4` state/config integrity failure · `5` master IO / schema-drift block · `6` contract version mismatch.

**Kyouka integration:** zero changes inside the frozen Kyouka repo. `tools/kyouka_hook.py` (or a future Kyouka "Send to Mimi" button) invokes:

```text
py -3.12 -m mimi ingest --master <derived.db> --provenance <cdb_master_provenance.json> --json
```

Mimi reads the derived DB **in place, read-only**; writes only to its own `var/`. The result JSON (`snapshot_id`, `run_hash`, delta counts, `state_db` path) is the entire integration surface — versioned in `docs/CONTRACTS.md`, snapshot-tested in CI, no shared venv, no shared imports.

---

## 3. Data Model, State Machine & Delta Engine Design

### 3.1 Store choice: SQLite-only authority (JSONL rejected as truth)

- **Atomicity:** one ingest touches snapshots + entries + revisions + links; it must commit or vanish. JSONL append logs cannot enforce cross-file transactions or uniqueness; rewrite-on-update JSON has partial-write corruption windows — precisely the failure class guardrail #5 forbids.
- **Query power:** collision detection, coverage, and batching are joins/aggregations over ~10⁵ entries. SQLite indexes make them milliseconds; JSONL forces full scans and bespoke index code (maintenance debt).
- **Ops:** single-file backup, `PRAGMA integrity_check`, `user_version` migrations, WAL for the *state* DB (it is ours; the read-only lock applies to *master* inputs only).
- JSON/Markdown exist strictly as **exports** (packs, reports, manifests) with a `schema_version` field; any exported file can be deleted and regenerated.

### 3.2 Schema (migration `0001_init.sql`, condensed DDL)

```sql
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);            -- schema_version, workspace_id
CREATE TABLE master_snapshots (
  snapshot_id INTEGER PRIMARY KEY, label TEXT, file_sha256 TEXT NOT NULL,
  schema_fingerprint TEXT NOT NULL, provenance_json TEXT, truth_version TEXT,
  ingested_utc TEXT NOT NULL, entry_count INTEGER NOT NULL, run_hash TEXT NOT NULL UNIQUE);
CREATE TABLE units (
  unit_id INTEGER PRIMARY KEY, base_unit_id INTEGER,                      -- verified parent link (costume/variant)
  name_jp TEXT NOT NULL, name_romaji TEXT, name_en TEXT, notes TEXT);
CREATE TABLE entries (
  entry_id TEXT PRIMARY KEY,                                              -- Kyouka-identical deterministic id
  source_table TEXT NOT NULL, record_key TEXT NOT NULL, field_path TEXT NOT NULL,
  category TEXT NOT NULL,
  raw_text TEXT NOT NULL,                                                 -- verbatim DB string
  key_text TEXT NOT NULL,                                                 -- decoded runtime string (XUAT key pre-escape)
  source_hash TEXT NOT NULL, context_hash TEXT NOT NULL,
  placeholder_sig TEXT NOT NULL, tag_sig TEXT NOT NULL,
  presence TEXT NOT NULL DEFAULT 'ACTIVE',                                -- ACTIVE | REMOVED | ARCHIVED
  status TEXT NOT NULL DEFAULT 'NEW',                                     -- §3.3
  active_translation_id INTEGER, compile_policy TEXT NOT NULL DEFAULT 'AUTO',  -- AUTO | EXCLUDE | SHARED_FORCE
  exclude_reason TEXT,
  first_seen_snapshot INTEGER NOT NULL, last_seen_snapshot INTEGER NOT NULL,
  UNIQUE(source_table, record_key, field_path));
CREATE INDEX idx_entries_cat ON entries(category, status, presence);
CREATE INDEX idx_entries_key ON entries(key_text);
CREATE TABLE entry_unit_links (
  entry_id TEXT NOT NULL, unit_id INTEGER NOT NULL,
  link_kind TEXT NOT NULL,                                                -- owner | consumer | rf_variant | costume_parent
  PRIMARY KEY (entry_id, unit_id, link_kind));
CREATE TABLE source_revisions (
  revision_id INTEGER PRIMARY KEY, entry_id TEXT NOT NULL, snapshot_id INTEGER NOT NULL,
  old_source_hash TEXT, new_source_hash TEXT NOT NULL, old_raw_text TEXT, new_raw_text TEXT NOT NULL,
  change_kind TEXT NOT NULL, detected_utc TEXT NOT NULL);                 -- NEW|CHANGED|CONTEXT_CHANGED|REMOVED|RESTORED
CREATE TABLE translations (
  translation_id INTEGER PRIMARY KEY, entry_id TEXT NOT NULL, en_text TEXT NOT NULL,
  origin TEXT NOT NULL,                                                   -- community_import|gemini|chatgpt_fix|qwen_fix|human
  origin_ref TEXT, source_hash_at_creation TEXT NOT NULL,                 -- staleness guard
  validator_verdict TEXT NOT NULL, validator_report_json TEXT,
  created_utc TEXT NOT NULL, supersedes INTEGER);
CREATE TABLE reviews (
  review_id INTEGER PRIMARY KEY, translation_id INTEGER NOT NULL,
  reviewer TEXT NOT NULL, verdict TEXT NOT NULL, note TEXT, reviewed_utc TEXT NOT NULL);  -- APPROVE|REVISE|REJECT
CREATE TABLE approvals (
  approval_id INTEGER PRIMARY KEY, entry_id TEXT NOT NULL, translation_id INTEGER NOT NULL,
  approved_by TEXT NOT NULL DEFAULT 'human:imaterialc', approved_utc TEXT NOT NULL, basis_json TEXT);
CREATE TABLE batches (
  batch_id TEXT PRIMARY KEY, unit_id INTEGER, category TEXT NOT NULL, snapshot_id INTEGER NOT NULL,
  pack_sha256 TEXT NOT NULL, glossary_sha256 TEXT NOT NULL, translator_model TEXT,
  created_utc TEXT NOT NULL, state TEXT NOT NULL);                        -- OPEN|RESPONDED|VALIDATED|IN_REVIEW|CLOSED
CREATE TABLE batch_items (
  batch_id TEXT NOT NULL, entry_id TEXT NOT NULL, position INTEGER NOT NULL,
  PRIMARY KEY (batch_id, entry_id));
CREATE TABLE import_runs (
  import_run_id INTEGER PRIMARY KEY, repo_path TEXT NOT NULL, repo_commit TEXT,
  started_utc TEXT NOT NULL, files_scanned INTEGER, lines_parsed INTEGER, report_json TEXT);
CREATE TABLE external_keys (                                              -- current TL tree = external key-space
  key_text TEXT NOT NULL, en_text TEXT NOT NULL, file_path TEXT NOT NULL, line_no INTEGER NOT NULL,
  import_run_id INTEGER NOT NULL, PRIMARY KEY (key_text, file_path, line_no));
CREATE TABLE compile_runs (
  compile_run_id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL, out_dir TEXT NOT NULL,
  manifest_json TEXT NOT NULL, result TEXT NOT NULL, created_utc TEXT NOT NULL);  -- OK|BLOCKED_CONFLICT|BLOCKED_STALE
CREATE TABLE compile_items (
  compile_run_id INTEGER NOT NULL, key_text TEXT NOT NULL, entry_ids_json TEXT NOT NULL,
  en_text TEXT NOT NULL, file_path TEXT NOT NULL, PRIMARY KEY (compile_run_id, key_text));
```

**Identity:** `entry_id` is Kyouka's existing deterministic function of `(source_table, record_key, field_path)` — ported verbatim, with the tuple stored as columns for queryability. Shared `skill_data`/`skill_action` rows yield **one entry** with many `entry_unit_links`; costume variants are separate `unit_data` rows linked to their base via the verified parent relation from `MASTER_DB.md` (never ID-prefix guessing); `unit_skill_data_rf` rows produce entries annotated with "replaces skill X at rarity/level Y" and are batched *with* their base skill.

**`raw_text` vs `key_text`:** Master DB text frequently stores control sequences as *literal* two-character `\n`. XUAT receives real newlines at runtime. `extract/db_text.py` decodes DB-literal sequences into `key_text` (the true runtime string), verified against private samples in Stage 2. All hashing/collision/codec work uses `key_text`; `raw_text` is retained for provenance. Getting this wrong is the single most likely source of "translation exists but never shows in-game" bugs.

### 3.3 Entry lifecycle

```text
                (AI draft imported, validator PASS)        (QA verdict recorded)         (human CLI)
   NEW ────────────────────────────────► DRAFTED ──────────────────────────► REVIEWED ──────────────► APPROVED
    ▲                                       ▲   │ REJECT/REVISE loop            │                        │
    │                                       └───┘ (new candidate row)           │                        │ compile eligibility
    │ JP source changed (any status)                                          ▼                        ▼
    └────────────────────────────────────────────────────────────────── NEEDS_REVIEW            [COMPILED = derived view]
   presence axis (orthogonal): ACTIVE ──► REMOVED ──► (reappears) RESTORED ──► ACTIVE ; ARCHIVED = manual, permanent TM retention
```

Deliberate refinement of the requested `NEW → DRAFTED → REVIEWED → APPROVED → COMPILED`: **`COMPILED` is a derived view, not a stored status.** Approval must survive recompiles, delta runs, and rollbacks; overwriting `APPROVED` with `COMPILED` loses the approval semantics and forces fake transitions on every rebuild. `v_compiled` = `APPROVED ⋈ compile_items(latest OK run)` gives the exact requested lifecycle observable, while `NEEDS_REVIEW` (TM exists but JP changed) is distinguished from `NEW` (no TM). AI verdicts **never** auto-approve; `mimi approve` is an explicit human act recorded in `approvals` with its basis (review IDs + validator run).

**Compile eligibility predicate:** `presence=ACTIVE ∧ status=APPROVED ∧ translations.source_hash_at_creation = entries.source_hash ∧ validator_verdict=PASS ∧ compile_policy≠EXCLUDE`. Stale approvals are auto-excluded with a warning list; `--strict` escalates to a block.

### 3.4 Delta engine — exact decision table

`mimi ingest` = fingerprint (file SHA-256 + schema fingerprint + anchor check) → full deterministic extraction → single `BEGIN IMMEDIATE` transaction applying:

| Condition (vs. state) | presence | status action | revision logged |
|---|---|---|---|
| Tuple unseen | ACTIVE | `NEW` | `NEW` |
| `source_hash` + `context_hash` equal | ACTIVE | unchanged; bump `last_seen` | none (idempotent) |
| `source_hash` differs | ACTIVE | any translated status → `NEEDS_REVIEW`; keep active candidate for reference; recompute `placeholder_sig`/`tag_sig`; block stale compile | `CHANGED` (old+new text kept) |
| only `context_hash` differs (e.g., skill gained a consumer unit) | ACTIVE | status kept; context-refresh flag queued for next review pack | `CONTEXT_CHANGED` |
| tuple absent from new snapshot | REMOVED | status frozen; excluded from batches/compile; **TM intact** | `REMOVED` |
| REMOVED tuple reappears, same `source_hash` as stored candidate | ACTIVE | restore pre-removal status | `RESTORED` |
| REMOVED tuple reappears, different hash | ACTIVE | `NEEDS_REVIEW` path | `CHANGED` |

Determinism guarantees: canonical ordering everywhere, `run_hash` over the extracted set makes re-ingesting the same master a provable no-op, and idempotence is a CI test. Per-snapshot membership is reconstructable from `first_seen`/`last_seen` + revisions (full junction table rejected as O(entries×snapshots) bloat — §8).

---

## 4. XUAT Codec, Global Collision Resolution & Misora-Style Audit Engine

### 4.1 Codec truth table (verified against XUAT `TextHelper.cs`, not assumed)

I verified the actual parser/encoder ([`TextHelper.cs`](https://raw.githubusercontent.com/bbepis/XUnity.AutoTranslator/master/src/XUnity.AutoTranslator.Plugin.Core/Utilities/TextHelper.cs)); several behaviors differ from naive ports and **must** be golden-tested:

| Rule | Verified behavior | Mimi implementation |
|---|---|---|
| Escapes written | `\` → `\\`, `=` → `\=`, LF → `\n`, CR → `\r`, and **`//` → `\/\/`** (pairwise) | Single-pass encoder in this order; backslash first |
| Tab | **Not escaped** by XUAT; writing `\t` would decode to literal `\t` (unknown-escape fallback) | Pass literal tabs through; audit-warn; never emit `\t` |
| Unknown escape `\X` | Decoder keeps `\` + `X` verbatim (lenient) | Mirror for parsing; **audit-flag** as anomaly; never generate |
| `\uXXXX` | Decoder parses 4 hex digits into a codepoint | Literal `\u` in text is safe only because `\` is escaped first (`\\uXXXX`); golden test |
| `%3D` | Legacy decode: `%3D` → `=` at parse time | **Hard-block** keys/values containing literal `%3D` with a report (escape hatch: `%3\u0044`); audit the TL tree for occurrences |
| `=` splitting | First *unescaped* `=` splits; a **second unescaped `=` invalidates the line** | Scanner, not `str.split("=")` |
| `//` | **Inline** comment anywhere: terminates value if key+value parsed, else invalidates line | Escape all `//` pairs; preserve comment lines on TL passthrough |
| Whitespace | Parser does **not** trim; runtime performs 4-form lookup (raw; trimmed; whitespace-around-newlines normalized; both) [[1]] | Keys stored byte-exact; `lookup_forms.py` mirrors the 4 forms for collision detection |
| Directives | Keys starting `r:` = regex translation, `sr:` = splitter regex [[1]] | Rejected in AI output and in compiled keys; detected/ quarantined during TL audit |

Round-trip obligations: `decode(encode(x)) == x` property-tested (hypothesis, dev-only) over the full Unicode BMP minus blocked classes; golden vectors committed as ASCII/`\uXXXX` JSON. Output files: UTF-8 (BOM policy matched to TL repo census), LF, trailing newline, `//` provenance header carrying `snapshot fingerprint + compile_run id` — **no wall-clock timestamps**, so recompiles are byte-stable and PR diffs stay minimal.

**Fork pinning (critical):** PriconneRe-TL ships a fork of BepInEx BE with the **Kevga/XUnity.AutoTranslator** plugin [[21]]. Stage 3 must diff the fork's `TextHelper.cs` and shipped `AutoTranslator.ini` (whitespace/tag/`PersistRichTextMode` behaviors change the *effective runtime key*) against upstream and pin the truth table to the fork. The codec spec documents both.

### 4.2 `PriconneRe-TL` ingestion & seeding

1. `mimi tl import` walks the tree via the Misora-ported indexer + path-safety guards; records repo commit; parses every line with the verified decoder; stores `external_keys` (the **external key-space**) and an `import_runs` report.
2. Each decoded JP key is matched against `entries.key_text` (exact) → seeds a `translations` row with `origin=community_import`, `source_hash_at_creation` = current hash, validator run attached. Match classes: **unique entry**, **shared key** (multiple entries — one candidate linked to all, flagged shared), **orphan** (story/UI text Mimi doesn't extract — retained as external TM, never discarded, reported as out-of-scope coverage).
3. Anomaly detection (Misora `xuat_cleanup` ported + extended): duplicate keys within/across files, conflicting EN for identical JP, `r:`/`sr:` lines, empty values, tag/placeholder imbalance, unknown escapes, `%3D` hazards, suspicious whitespace, inline-comment truncation damage.
4. **Real coverage** report distinguishes: `total ACTIVE`, `community-seeded`, `Mimi-approved`, `compiled`, per unit/category — no vanity metrics. Clean seeds (anomaly-free, exact-match, placeholder/tag-consistent) can be bulk-promoted via `mimi approve --import-run N --clean-only` (human command, sampled spot-check mandated by runbook); everything else enters the normal review loop.

### 4.3 Global collision resolution (the critical trap)

XUAT reads **all** `.txt` files in the translation directory into one dictionary, with `_AutoGeneratedTranslations.txt` at *lowest* priority [[1]]. Folder structure is organizational only; relative priority among manual files is not a contract Mimi will ever rely on. The compiler therefore resolves the **entire key-space, including files Mimi does not own**:

1. Build candidate set: all compile-eligible entries → `(key_text, en_text)`.
2. **Class A — exact-key duplicates, identical EN:** consolidate into one line; if the key serves >1 entry or >1 unit folder (or `SHARED_FORCE`), emit to `Translation/Shared/…`; otherwise to the owning `Translation/Characters/<unit_id>_<Name>/…` file. Deterministic assignment, recorded in `compile_items`.
3. **Class B — exact-key duplicates, conflicting EN:** **hard-block** (`exit 3`) with `conflict_report.{md,json}`: key, every entry_id + table provenance + unit links, each EN, statuses, and resolution options. Honest constraint: plain XUAT text files *cannot* express per-context translations of one identical JP key, and regex directives are forbidden — so the only resolutions are (a) agree on context-neutral EN, (b) `compile_policy=EXCLUDE` one/all variants with a recorded rationale, or (c) escalate to human linguistic judgment. The report makes this decision explicit, never silent.
4. **Class C — XUAT whitespace-equivalence collisions:** keys that are byte-distinct but share a runtime lookup form (§4.1) with conflicting EN → hard-block by default (conservative), because rendering would vary by context.
5. **Class D — external collisions:** candidate key already in `external_keys` with different EN → hard-block unless an explicit `--adopt-external` override manifest records the takeover. This prevents PRs that silently fight existing community lines. Near-duplicates (NFKC-equal, byte-distinct) are warnings, never auto-merged — **keys are never silently normalized**.
6. Only after all classes pass does the writer emit staging output + manifest (file list, SHA-256s, entry counts, source snapshot). A human copies staging into the TL repo and opens the PR; a pre-PR `mimi compile --check` re-runs against a fresh TL index to catch community drift since audit.

### 4.4 Audit/lint reports

`mimi tl audit` and `mimi compile --check` emit: anomaly inventory, duplicate/conflict tables (A–D), coverage matrix, orphan inventory, codec-hazard list (`%3D`, `//`, unknown escapes, directive lines), and a per-file line-count/encoding summary. Reports are Markdown for humans + JSON for tooling, both regenerable.

---

## 5. Zero-Budget Multi-AI & Antigravity Execution Workflow

### 5.1 The operational loop (one batch, end to end)

All AI interaction is **manual copy-paste / file upload through official web UIs** — no keys, no wrappers, no browser automation. Mimi minimizes friction by making every artifact a single self-contained file.

1. **Build:** `mimi batch create --unit <base_id> --category skill --max 80`. Grouping: base character (costumes folded via verified parent link), shared skills batched once under the owning unit with *all* consumers listed in context; RF variants adjacent to their base skill. Size governor: 30–80 entries **and** a JP character budget (~12k chars) so long skill descriptions don't blow web-UI context.
2. **Pack anatomy** (`var/batches/B-…/prompt.md`, one paste):
   - Role + style contract: JP → natural American English, preserve character voice (voice notes from curated aliases), terminology pinned.
   - **Glossary slice** (only terms occurring in this batch) + alias sheet + placeholder/tag legend (`{0}`, `%s`, `{{A}}`, `[FFBB00]…[-]`, `<color=…>` are immutable tokens).
   - Per-entry context blocks: category, unit name(s), skill name ↔ description pairing, mechanics summary from `skill_action` values (so "deal {0} damage" translates with correct semantics), neighboring lines for homescreen/guildhouse flavor.
   - JSON skeleton with every `entry_id` + JP source, and the output contract: *return only a JSON array* `[{"entry_id","translation","review_note"}]`, raw text (real newlines, **not** XUAT escapes — escaping is the compiler's job).
3. **Translate:** paste into **Gemini Pro** web; save the reply verbatim as `response_gemini.json` (file upload of the pack is equally fine). Record model + date in the batch row.
4. **Gate:** `mimi response import --batch B --file response_gemini.json --origin gemini`. The deterministic validator enforces: strict JSON (a single ```` ```json ```` fence is deterministically stripped; any other prose → `E_JSON_PARSE`), exact schema keys, entry_ids ⊆ batch (hallucinated IDs → `E_UNKNOWN_ENTRY`), duplicates rejected, partial responses accepted with missing entries left pending. Per entry: placeholder multiset equality (`E_PLACEHOLDER`), NGUI hex tags verbatim + balanced (`E_NGUI_TAG`), rich-text tags balanced and set-equal (`E_RICH_TAG`), no `r:`/`sr:` (`E_REGEX_DIRECTIVE`), no XUAT-escape leakage/double-encoding (`E_ESCAPE_LEAK`), no raw control chars, non-empty, residual-JP and length-ratio warnings, glossary-term warnings. **FAIL entries never advance state.**
5. **Recover:** validator auto-emits `fixup_pack.md` containing *only* failed entries + machine error codes + corrected instructions → paste back to Gemini (max 2 retries, then human hand-edit via `--origin human`). Warnings ride along to QA, not back to the translator.
6. **QA:** `mimi review pack --batch B --reviewer chatgpt` → side-by-side JP/EN, validator warnings, glossary, mechanics context, reviewer checklist (accuracy, skill-mechanic correctness, lore/voice consistency, tag placement inside translated spans). Paste into **ChatGPT**; import verdicts `[{"entry_id","verdict":"APPROVE|REVISE|REJECT","note","suggested_translation"}]`. Suggested fixes become *new candidate rows* (`origin=chatgpt_fix`) that must re-pass the validator — reviewers can't bypass the gate either.
7. **Escalate to Qwen** only for: ≥2 REVISE loops, terminology disputes, wordplay/honorific edge cases, or validator linguistic warnings. Qwen's independent verdict is recorded identically; disagreements surface in a tie-break report for the human.
8. **Approve:** human runs `mimi approve --batch B` (optionally per-entry). Only then is anything compile-eligible. PRs are publication, never a work queue.

**Quota realism:** one batch ≈ one Gemini session + one ChatGPT session; at 30–80 entries this fits comfortably in free/subscription web quotas with room for fixups. Pace = a few batches/day; the State DB makes stopping mid-stream free of consequence.

### 5.2 Antigravity + worktrees + CI during development

- **AG is the executor, contracts are the spec.** Each stage starts with `/plan` against the locked ADRs + `docs/CONTRACTS.md`; AG implements on a scoped branch (`feat/stage1-masterio`) inside a dedicated worktree (`D:\worktrees\mimi-stage1`), runs tests locally, opens a **Draft PR**. The main worktree stays clean; `var/` exists **only** in the main workspace so no agent ever forks the State DB.
- **Review rotation:** Copilot for mechanical PR review; ChatGPT for architectural red-teaming (feed it the diff + relevant ADR via the code-only Google Drive mirror, honoring the `.gdrive-sync-filter` convention already used in PriconneRe-TL); Qwen for independent diff/plan sanity checks. Reviewer feedback becomes issue checklists, not silent rewrites.
- **CI (GitHub Actions, `windows-latest` + `ubuntu-latest`, Python 3.12):** pytest suite, codec golden vectors, round-trip properties, delta table tests, collision-trap tests, CLI contract snapshot tests, `hygiene_scan.py` on the tree. Path-separator, newline, and file-locking differences are exactly why both OSes run. Merge gate: green CI + human review. AG never touches `D:\PriconneRe-TL`'s working tree; publishing is a human copy-from-staging + PR.

---

## 6. Phased Implementation Roadmap & 3-Character In-Game Pilot

**Test strategy throughout:** public CI uses only synthetic SQLite fixtures (`make_synthetic_fixture.py`) and escaped golden vectors. Real-data verification runs *locally only* via `verify_private_samples.py` against `D:\Kyouka-Reference\sample\` and `D:\PriconneRe-TL`, emitting **sanitized aggregate reports** (counts, hashes, pass/fail) that are safe to commit. Every stage ends with: green dual-OS CI + private verification + a tagged release + updated ADRs.

### Stage 1 — Foundation: read-only IO, State DB, identity
Scope: repo skeleton + CI + hygiene scanner; `masterio` (URI `?mode=ro&immutable=1`, `PRAGMA query_only=ON`, bounded `set_progress_handler` deadline, refusal if `-wal`/`-shm`/`-journal` siblings exist); State DB + migrations + integrity fail-closed (`.corrupt.*.bak`, atomic writes, pre-migration backup); `entry_id` port; registry for pilot categories (profile + skill chain); minimal `ingest` + delta on synthetic fixtures.
**DoD:** ingest idempotence proven by `run_hash`; mutation attempts on master fail; zero sidecar files created (asserted in tests); corrupt-state and corrupt-config tests quarantine correctly; anchor-drift fixture blocks with exit 5; Kyouka `entry_id` parity vectors pass.

### Stage 2 — Extraction breadth + delta hardening
Scope: all 10 categories + non-Story Phase C3 tables (items, equipment, EX equipment, furniture, caravan, emblems, quests, missions — exact table/field specs verified against `docs/ledger/MASTER_DB.md`, never guessed); relations (costume parent links, shared skills, RF replacements); `db_text` decode layer verified against private samples; full delta decision table incl. REMOVED/RESTORED; delta reports.
**DoD:** private-sample parity — Mimi's `entry_id` set equals Kyouka's `master_db_translation` export on overlapping categories (aggregate report committed); every delta row of §3.4 covered by a table-driven test; shared-skill fixture yields one entry with N consumer links; RF fixture batches base+variant together.

### Stage 3 — Codec, TL import, audit, collision gate
Scope: verified XUAT codec + golden vectors + round-trip properties; fork/`AutoTranslator.ini` census of PriconneRe-TL (pin truth table, folder root, BOM/newline conventions, GEMINI.md rules); TL indexer/importer/seeder; anomaly + coverage reports; collision classes A–D incl. external key-space.
**DoD:** full audit of `D:\PriconneRe-TL` produces a reviewed report; the collision-trap test (same JP, two EN, two folders) hard-blocks with a correct Conflict Report; whitespace-equivalence and `%3D`/`//` hazard tests pass; seeding round-trips without loss (re-export of seeded lines is byte-equivalent modulo canonical ordering).

### Stage 4 — Batch/validate/review/approve loop
Scope: pack builder + context injection + glossary slicing; validator with full error-code catalog; fixup packs; QA packs + verdict import; approval CLI; RUNBOOK.
**DoD:** mutation tests prove the validator catches dropped/added placeholders, altered NGUI hex, unbalanced rich tags, injected `r:`/`sr:`, hallucinated/duplicate entry_ids, double-escaped text, prose-wrapped JSON; one real batch per pilot character completes `NEW → APPROVED` with recorded provenance; partial-response and retry paths exercised.

### Stage 5 — Compiler, pilot PR, Kyouka hook
Scope: deterministic writer + Shared consolidation + manifest + staging; `compile --check` freshness gate; `kyouka_hook.py` + contract v1 integration test (fake derived DB fixture); pilot publication.
**DoD:** byte-stable recompiles (same inputs → identical outputs, tested); pilot PR merged containing *only* validated XUAT `.txt` under agreed folders; in-game pilot exit criteria (below) all checked; contract snapshot tests green on both OSes.

### The 3-character pilot (exit criteria before scaling)

**Selection (archetypes, concrete `unit_id`s locked from the ledger at Stage 2):**
1. A **vanilla flagship unit** (e.g., Pecorine base) — dense profile/homescreen/guildhouse text.
2. A **costume/seasonal variant of a character with shared `skill_data`** — proves dedup, parent-link grouping, and Shared consolidation.
3. A unit with **active `unit_skill_data_rf` rows and heavy NGUI/placeholder skill text** — proves RF context and tag/placeholder integrity under live numbers.

**In-game exit checklist (all must pass, two separate game sessions, plus an ALT+R reload check):**
- [ ] Profile, unit comments, homescreen and guildhouse lines render in EN for all three units.
- [ ] Skill descriptions display **live numeric values** in `{0}`/`%s` slots; RF-replaced skills show the correct variant text at the right rarity.
- [ ] NGUI colors render as colors (no literal `[FFBB00]` leakage), `[-]` resets correct, Unity rich tags intact.
- [ ] Shared lines spot-checked on **non-pilot** characters: unchanged or correctly shared, never overwritten with conflicting EN.
- [ ] XUAT log free of parse errors; `_AutoGeneratedTranslations.txt` not required for any pilot string (manual files take priority [[1]]).
- [ ] Removing the pilot files reverts cleanly to JP (no residue); `mimi coverage` matches observed in-game state.
- [ ] A follow-up JP patch simulation (private sample re-ingest) produces a correct delta report with zero TM loss.

Only after this checklist is signed does batch production scale beyond the pilot.

---

## 7. Risk Register, Hidden Traps & Concrete Mitigations

| # | Failure mode | Blast radius | Concrete defense | Detected by |
|---|---|---|---|---|
| R1 | **Global XUAT key collision** — identical JP, conflicting EN across folders silently overwrites at runtime; also whitespace-equivalent keys and pre-existing TL keys | Wrong text on unrelated characters; community trust | Compile hard-block classes A–D (§4.3); Shared consolidation; external key-space index; never rely on file priority | Stage 3 trap tests; pilot spot-checks |
| R2 | **Shared skills / costume variants** translated twice with divergent EN, or grouped by ID-prefix guesswork | Inconsistent skill text across units | Row-level ownership + `entry_unit_links`; verified parent relations only; batch dedup; context lists all consumers | Stage 2 parity + fixtures |
| R3 | **CDB/schema drift** on JP update (renamed/new tables/columns, new anchor hashes) | Silent extraction gaps or crashes | Anchor SHA-256 gate + schema fingerprint; unknown schema → exit 5 drift report; registry updates are explicit human commits, never auto-accept | Stage 1 drift test; every ingest |
| R4 | **Codec double-encoding**: DB-literal `\n` vs real newline; XUAT's `%3D` legacy decode, inline `//` truncation, `\uXXXX` decode, no `\t` escape | Translations exist but never match in-game; corrupted lines | `db_text` decode layer; truth table verified against `TextHelper.cs` + the Kevga fork; golden vectors + round-trip properties; `%3D` hard-block | Stage 3 golden tests; pilot |
| R5 | **AI output corruption**: hallucinated entry_ids, dropped `{0}`/tags, injected `r:`/`sr:`, prose-wrapped or double-escaped JSON | Bad text ships; state poisoned | Fail-closed validator per entry; fixup packs (≤2 retries → human); reviewer fixes re-validated; human-only approval | Stage 4 mutation tests |
| R6 | **State corruption / concurrent writers** (AG worktree + CLI + Kyouka hook racing) | Loss of single source of truth | WAL + `BEGIN IMMEDIATE`; `integrity_check` on open; `.corrupt.*.bak` quarantine + exit 4 (never auto-recreate); atomic tmp+rename writes; pre-migration backups; `var/` only in main workspace | Stage 1 fault-injection tests |
| R7 | **TM loss on patch removal** (entries vanish → translations deleted) | Irreplaceable reviewed work lost | `REMOVED`/`ARCHIVED` presence axis; revisions keep old text; RESTORED rule reactivates matching-hash approvals | Stage 2 delta tests; pilot patch simulation |
| R8 | **Hygiene leak**: binaries or JP dialogue literals into public repo, tests, PRs, or Drive shares | Copyright/ToS exposure | Gitignore `var/`+staging; `hygiene_scan.py` (extension blocklist + JP-ratio scan) in pre-commit **and** CI; code-only `.gdrive-sync-filter`; PRs contain only XUAT `.txt` | Every commit/CI run |
| R9 | **Model/quota drift mid-batch** (Gemini update changes voice; reviewer disagreement loops; quota exhaustion) | Inconsistent terminology; stalled pipeline | Model+date pinned per batch; glossary snapshot hash per pack; Qwen tie-break only on flags; State DB makes pausing free; batches sized to web quotas | Stage 4 runbook drills |
| R10 | **Plugin-fork divergence**: Kevga fork or shipped `AutoTranslator.ini` (whitespace ignoring, rich-text persistence) changes effective runtime keys vs upstream assumptions | Keys compile "correctly" but miss at runtime | Stage 3 census pins fork source + config; lookup-form modeling tested; pilot verifies live before scaling | Stage 3 census; pilot |
| R11 | **`immutable=1` misuse** on a live/WAL-mode file → stale reads (WAL contents ignored) | Extracting outdated text silently | Only open Kyouka-produced static snapshots; refuse `-wal`/`-shm`/`-journal` siblings; verify journal mode; record file SHA-256 | Stage 1 IO tests |

---

## 8. Critical Design Trade-Offs & Decisions to Lock Before Stage 1

| # | Fork in the road | Options | **Recommendation (lock via ADR)** |
|---|---|---|---|
| D1 | Authoritative store | SQLite-only vs SQLite+JSONL hybrid | **SQLite-only truth; JSON/MD strictly regenerable exports.** Hybrid doubles corruption surface for zero benefit at this scale. |
| D2 | `entry_id` scheme | Reuse Kyouka's function verbatim vs new readable IDs | **Reuse verbatim** (cross-tool parity is a testable invariant); readable tuple stored as columns. |
| D3 | Code sharing | Vendor-copy vs cross-repo imports/submodule | **Vendor with `VENDOR.md` provenance**, pinned to Kyouka v1.0.109 / Misora commit. Kyouka is frozen; runtime coupling buys nothing. |
| D4 | `COMPILED` | Stored terminal status vs derived view | **Derived view** over `APPROVED ⋈ compile_items`; add `NEEDS_REVIEW` for changed-source demotion (§3.3). |
| D5 | Demotion policy | Any `source_hash` change demotes vs "semantic-change" heuristic | **Strict: any change demotes to `NEEDS_REVIEW`.** Context-only changes flag, don't demote. Heuristics are unverifiable; strictness is cheap (TM retained). |
| D6 | Community seeds | Bulk-approve clean seeds vs re-review everything | **Bulk-approve anomaly-free exact matches** via explicit human command + sampled spot-check; coverage reports distinguish seeded vs Mimi-approved. |
| D7 | AI response tolerance | Raw-JSON-only vs fenced-block extraction | **Accept exactly one ```` ```json ```` fence, deterministically stripped; everything else fails.** Pragmatic for web UIs without opening a prose-parsing hole. |
| D8 | Compiler scope | Rewrite whole TL tree vs managed folders only | **Managed folders + `Shared/` only; never touch external files; external conflicts block** (Class D). Keeps PRs reviewable and community relations sane. |
| D9 | Key normalization | Exact-byte keys vs NFKC-normalized keys | **Exact-byte keys always; NFKC/whitespace forms used only for audit warnings and Class-C collision detection.** Silent normalization breaks runtime matching. |
| D10 | Test dependencies | Pure `unittest` (zero deps) vs pytest+hypothesis | **pytest + hypothesis as dev-only extras; runtime core stays stdlib-only.** Round-trip property testing is worth two dev deps. |
| D11 | Batch sizing | Fixed count vs count + character budget | **30–80 entries AND ~12k JP-char ceiling**, whichever binds first; one translator model per batch. |
| D12 | Review depth | Always triple-AI vs tiered | **Tiered: Gemini → ChatGPT default; Qwen only on escalation triggers** (§5.1). Protects quotas and solo-maintainer time. |

### Owner sign-off checklist (single owner: **ImaterialC**) — required before any Stage 1 code

- [ ] **D1–D12 ratified**, one ADR per decision committed to `docs/adr/` (this document's recommendations accepted or amended in writing).
- [ ] **Codec census done:** Kevga fork `TextHelper.cs` + shipped `AutoTranslator.ini` diffed against upstream; `CODEC_SPEC.md` truth table (incl. `%3D`, `//`, `\uXXXX`, no-`\t`, whitespace lookups) signed; BOM/newline/folder-root conventions confirmed against `PriconneRe-TL` `GEMINI.md`/`.gitattributes`.
- [ ] **Identity contract confirmed:** Kyouka `entry_id` function pinned by commit hash; `MASTER_DB.md` verified for costume parent link, shared-skill relations, `unit_skill_data_rf` semantics; Phase C3 table list enumerated (no guessed table names enter the registry).
- [ ] **Pilot archetypes chosen** and concrete `unit_id`s resolved from the ledger; in-game verification environment (DMM client + patch) confirmed working.
- [ ] **Hygiene enforced:** `.gitignore` + `hygiene_scan.py` + pre-commit hook + CI check active on the empty skeleton; `.gdrive-sync-filter` adapted; `var/` confirmed untracked.
- [ ] **CI skeleton green** on Windows + Ubuntu, Python 3.12; branch protection + Draft-PR workflow enabled; worktree layout created (`D:\worktrees\mimi-stage1`).
- [ ] **Kyouka contract v1 drafted** in `docs/CONTRACTS.md` (envelope, exit codes, read-only guarantees) and red-teamed by one independent AI reviewer (ChatGPT or Qwen) with findings resolved.
- [ ] **State-safety policy signed:** quarantine naming (`.corrupt.<UTC>.bak`), backup cadence, migration rules, single-`var/` rule for AG worktrees.

**Bottom line:** lock the identity scheme, the codec truth table, and the collision gate *before* writing extraction code — those three contracts are where rework and silent in-game bugs originate. Everything else in this plan is intentionally cheap to change later.