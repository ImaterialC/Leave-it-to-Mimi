# Leave-it-to-Mimi — Complete System Technical Ledger

> **Status:** Ground-Truth Engineering Ledger  
> **Repository:** `ImaterialC/Leave-it-to-Mimi`  
> **Pinned Codebase Baseline:** `main` @ `8379ff12a29760dab07aa3df077eabd4dc274dd3`  
> **External Inputs Pinned:**
> - `ImaterialC/Kyouka-Asset-Explorer-Beta` `main` @ `4081ece72e758370e8eae8b380acaa377563bdbb` (v1.0.133 — 51 MasterDB tables)
> - `ImaterialC/PriconneRe-TL` `master` `docs/glossary/glossary.json` @ `9148411362259d188983bf0f9f8f3a8ef168495b` (blob `a10b997a`, schema v3 `v3-safe-external-1`)
> - Verified test suite at baseline: **`367 passed`** (`pytest`), `ruff` clean on all touched modules.

---

## 1. Hard Architectural Invariants (Non-Negotiable)

| Invariant | Pinned Value / Rule |
| :--- | :--- |
| **Python Runtime** | Python 3.12, **100% standard library only** (`0` third-party runtime packages). |
| **SQLite Schema Version** | `SCHEMA_VERSION = "2"` (`src/mimi/db/schema.sql`). |
| **Safe Repo Defaults (`config/default_config.json`)** | `glossary_profile = "v2"`, `ops.pilot_verified_modes = []`, `ops.agent_jobs_dir = null`. Local overrides belong strictly in gitignored `local_config.json`. |
| **Read-Only External Boundary** | Never mutate `master_cdb_derived.db`, `GlobalMasterData/*`, or `PriconneRe-TL/docs/glossary/glossary.json`. |
| **Managed Output Exclusivity** | Auto-flow writes **exclusively** inside `PriconneRe-TL/src/BepInEx/Translation/en/Text/0_MasterDB/`. Unmanaged manual `.txt` files outside `0_MasterDB/` are never scanned, seeded, or retired in auto-flow. |
| **Windows Launcher Hygiene** | `mimi.bat` and `mimi.ps1` enforce `PYTHONUTF8=1` and Python `-P` (safe isolated path mode); explicit missing `--config <path>` fails hard (never silent fallback). |
| **Undo Independence** | `mimi undo` and `mimi undo --recover` work with **zero glossary dependency** using 2-hash write-ahead manifests. |
| **Workspace Safety** | Never use `rm -rf` or `mktemp`; preserve all local untracked files (`local_config.json`, `GlobalMasterData/`, etc.). |

---

## 2. Verified Module Inventory (`src/mimi/`)

All 58 Python modules across 9 packages verified at `8379ff1`:

| Package | Modules | Responsibility |
| :--- | :--- | :--- |
| **Root** (`src/mimi/`) | `__init__.py`, `__main__.py`, `cli.py`, `config.py`, `progress.py` | CLI dispatch, layered config loader (`default_config.json` + `local_config.json` + CLI flags), single-threaded stderr progress bars (`--json`-safe, no daemon spinner threads). |
| **`db/`** | `schema.sql`, `store.py` | SQLite workspace store (`SCHEMA_VERSION = "2"`), entry/translation lifecycle, `compute_ordinary_mimi_delta()`, run & workpack tracking. |
| **`extract/`** | `extractor.py`, `global_masterdb.py`, `glossary_sync.py`, `glossary_v3.py`, `glossary_v3_candidates.py`, `glossary_v3_coverage.py`, `glossary_v3_display.py`, `glossary_v3_matcher.py`, `readonly.py`, `relations.py`, `text_utils.py` | Strict read-only SQLite access (`readonly.py`), 51-table extraction & unit linking (`extractor.py`, `relations.py`), Global MasterDB `20230330`/`20230220` importer (`global_masterdb.py`), Glossary v3 strict schema/profile validator, display composer, occurrence matcher, and naming candidate reports. |
| **`skill/`** | `assembly.py`, `cli.py`, `collisions.py`, `compiler.py`, `dotnet.py`, `inventory.py`, `metadata.py`, `provenance.py`, `reconstruct.py`, `state.py`, `workflow.py` | 20-slot DB provenance gate (`provenance.py`), playable skill popup inventory (`inventory.py`), dual-form popup assembly (`assembly.py`), reviewed metadata + verified constant folding (`metadata.py`), upstream grouping & state persistence (`state.py`), global collision & overlap guard (`collisions.py`), standard `^...$` / `(\d+)` regex compiler + placeholder rewriter (`compiler.py`), single-process PowerShell/.NET verifier (`dotnet.py`), workpack projection/commit (`workflow.py`), `skill verify-refs` CLI (`cli.py`). *(`pilot.py` and `pilot_specs.py` retired at `40fc226e`.)* |
| **`workpack/`** | `binding.py`, `env_builder.py`, `importer.py`, `materialize.py`, `splitter.py`, `v3_batching.py`, `validator.py`, `warning_review.py` | Immutable generation-bound packs (`binding.py`, 64-hex `binding_sha256`), unit-boundary `soft_entry_limit` splitting (`splitter.py`, `v3_batching.py`), canonical v3 reserved-name materialization (`materialize.py`), 7-gate validator + Gate 5 `AvoidRule` enforcement (`validator.py`), drift-detecting warning acknowledgement (`warning_review.py`), anti-drift & `ProtectedTranslationError` importer (`importer.py`). |
| **`ops/`** | `agent_job.py`, `auto_flow.py`, `capacity.py`, `collector.py`, `dashboard.py`, `github.py`, `manifest.py`, `protocol.py`, `wizard.py`, `zip_bundle.py` | Unified Click-and-Apply orchestration (`auto_flow.py`), snapshot manifest verification + privacy projection + canonical v3 `character_voices` resolution (`manifest.py`), Worker Protocol v2 `batch`/`step` JSONL wire engine + built-in self-audit + `pending_batch` crash recovery (`protocol.py`), isolated Agent job setup (`agent_job.py`), ZIP & GitHub dispatch adapters (`zip_bundle.py`, `github.py`), partial-recovery collector (`collector.py`), local HTML dashboard (`dashboard.py`), interactive wizard (`wizard.py`). |
| **`xuat/`** | `archiver.py`, `codec.py`, `exporter.py`, `indexer.py`, `lookup_forms.py`, `ownership.py`, `patterns.py`, `rhs_scanner.py`, `seeder.py`, `simulator.py` | Kevga XUAT `5.6.1.0` codec (`codec.py`, tab escaping, `newline_strip`), `SKILL_NUMBER_CAPTURE = r"(\d+)"` (`patterns.py`), combined `Units/<Unit>.txt` + `Z_Shared.txt` + catalog ownership (`ownership.py`, `exporter.py`), Global-only `// (global_master.db_20230330)` attribution, shared RHS/tag-nesting guardrail scanner (`rhs_scanner.py`), load-order simulator (`simulator.py`), write-ahead 2-hash apply & glossary-independent LIFO undo (`archiver.py`). |
| **`audit/`** | `auditor.py`, `reporter.py` | DB-write-free corpus auditing for tags, tokens, TL notes, and Glossary v3 violations. |
| **`runner/`** | `backends.py`, `pipeline.py` | Legacy secondary `mimi run` / `mimi finish` orchestration path (kept intact in Mimi; superseded for daily ops by `auto_flow.py`). |

---

## 3. MasterDB Extraction Coverage Ledger (51 Tables / 87 Fields)

Shipped in `8f27b3d7` matching Kyouka v1.0.133 (`4081ece7`). Live smoke verified **`94,735` extracted entries** (`0` warnings, `EXPLICIT_FIELD_CONTEXTS` 100% parity):

| Kyouka 12 CDB Category | Coverage | Tables in `config/extraction_schema.json` | Output Routing (`0_MasterDB/`) |
| :--- | :--- | :--- | :--- |
| **1. Homescreen** | Full | `unit_comments` | `Units/<Unit>.txt` (or `Z_Shared.txt`) |
| **2. Guildhouse** | Full | `room_unit_comments` | `Units/<Unit>.txt` (or `Z_Shared.txt`) |
| **3. Skill** | Full | `skill_data`, `skill_action` (+ whole-popup `skill_effects`) | `Units/<Unit>.txt` + `Z_Shared.txt` (`skill_action.description` never exported as standalone literal) |
| **4. Monster** | Full | `unit_enemy_data`, `enemy_comment_override` | `Enemies.txt` |
| **5. Item** | Full | `item_data` | `Items.txt` |
| **6. Equipment** | Full | `equipment_data`, `unique_equipment_data` | `Equipment.txt` / `Units/<Unit>.txt` |
| **7. EX Equip** | Full | `ex_equipment_data`, `ex_equipment_category` (`category_name`) | `EXEquipment.txt` |
| **8. Furniture** | Full | `room_item`, `room_item_detail` | `Furniture.txt` |
| **9. Profile / UI** | Full | `unit_profile`, `emblem_data`, `tips`, `quest_data`, `quest_area_data`, `daily_mission_data` | `Units/<Unit>.txt`, `Emblems.txt`, `Tips.txt`, `Quests.txt`, `Missions.txt` |
| **10. Caravan (7 tables)** | Full | `caravan_dish`, `caravan_navi_comment`, `caravan_buddy`, `caravan_buff_disp`, `caravan_treasure`, `caravan_event_effect`, `caravan_rival_bonus` | `Caravan.txt` (`caravan_buddy` keeps catalog routing with `entry_unit_links` populated; `caravan_buddy.name` excluded from Global override) |
| **11. Talent / Knight (7 tables)** | Full | `talent`, `unit_role_type`, `unit_role_mastery_slot_data`, `talent_quest_data`, `talent_quest_battle_effect`, `knight_mission_data`, `talent_quest_enemy_parameter` | `Talent.txt` & `Enemies.txt` |
| **12. Abyss / Deep (5 tables)** | Full | `abyss_schedule`, `abyss_quest_data`, `abyss_battle_effect`, `tdf_battle_effect`, `abyss_enemy_parameter` | `Abyss.txt` & `Enemies.txt` |
| **+10 Extra Core/Story/Navi Tables** | Full | `unit_data`, `unit_background`, `story_detail`, `event_story_detail`, `seven_story_data`, `dear_story_detail`, `tower_story_detail`, `chara_story_status`, `event_navi_comment`, `seven_navi_comment` | `Units/<Unit>.txt`, `Stories.txt`, `Z_Shared.txt` |

---

## 4. Canonical Global MasterDB Import Ledger (`046058ea`)

| Aspect | Verified Contract |
| :--- | :--- |
| **Source DBs (Read-Only)** | Global EN: `GlobalMasterData/20230330/redive_en_mask.db` · Same-era Archive JP: `GlobalMasterData/20230220/redive_jp_mask10025900_CB36.db` |
| **CLI & Auto-Sync Hook** | `mimi import-global` (supports `--dry-run`) and optional `global_masterdb.auto_import_on_sync: true` in `local_config.json`. |
| **Semantic Revamp Drift Skip** | Any row whose Live JP differs from Archive JP `20230220` is deterministically skipped (`184` revamped rows skipped in live verification) so post-2023 Cygames revamps/`6★`/UE changes stay `STALE` for AI translation. |
| **Default Exclusions** | Character names (`unit_data`, `unit_profile`, `unit_background`, `*_navi_comment`, `caravan_buddy.name`), `skill_data.description`, `skill_action.*`, and `event_story_detail.title` (opt-in flag available). |
| **Glossary Conflict Policy** | Lean import-then-swap with Global fallback (`glossary_policy="autofix_names"` default, normalizing Crunchyroll spellings such as `Karyl` -> `Kyaru`, `Kyoka` -> `Kyouka`, `Kuka` -> `Kuuka`, while skipping `My Lord`/`Big Bro` lines for AI). |
| **XUAT Attribution Rule** | Full-line `// (global_master.db_20230330)` ONLY for Global entries (ordered after non-Global entries inside mixed sections for unambiguous boundaries). **Zero** `// (mimi)`, `// (human)`, or `// (glossary_v3)` comments; **zero** inline `//`. |
| **Live Dry-Run Evidence** | `14,731` PK hits + `3,345` sibling propagations (`18,076` entries), `validate_xunity.py` PASS. |

---

## 5. Whole-Popup Skill Effects & Constant-Folding Ledger (`57cbaf01`, `40fc226e`)

| Parameter / Rule | Verified Behavior |
| :--- | :--- |
| **XUAT Regex Syntax** | Standard `r:"^...$"=` anchors, unquoted RHS, integer captures `SKILL_NUMBER_CAPTURE = r"(\d+)"`, backreferences `$1`, `$2`, ... (`${1}` only if immediately followed by ASCII digit `0-9`). |
| **Verified Folded `action_type`s** | `10` (`v3 == 0 -> v2`), `16` (`v2 == 0 -> v1`), `38` (`v2 == 0 -> v1`), `72` (`v2 == 0 -> v1`), `96` (`v2 == 0 -> v1`) — gated by `_verified_positive_int()` (`0` mismatches vs. `PriconneRe-TL`). |
| **Explicitly Excluded from Folding** | Non-integer values (e.g., Miyako `30.1` evasion), `action_type == 90` EX+ secondary bonus, `action_type == 1` ATK-scaling, `action_type == 102` (insufficient empirical rows). |
| **Slot-Precise Overlap Guard** | Runs inside `fold_verified_constants_for_ready_popups()` upstream of `collisions.index()`/union-find; unfolds a constant slot back to dynamic `{0}` only when another popup shares the same skeleton with a dynamic value at that slot. |
| **Corpus Impact (2,452 popups)** | `1,372` active groups (`1,293` single-unit, `79` multi-unit shared), `711` popups folded (`1,146 / 1,201` constant occurrences), **`0` corpus-wide regex overlaps**. |
| **`.NET` Verification** | Single-process PowerShell/.NET (`src/mimi/skill/dotnet.py`), Base64 UTF-8 `-EncodedCommand`, sentinel `かな►％`, 250 ms regex timeout, `Regex.Match` + `Match.Result` exact parity. |
| **Reference Parity Command** | `mimi --json skill verify-refs` (12/12 post-revamp references + Akari PASS). *(Legacy `skill verify-pilot` retired at `40fc226e`.)* |

---

## 6. Worker Protocol v2 & Agent Comment Voices Ledger (`f0c7418e`, `40fc226e`, `8379ff12`)

### A. Wire Protocol & Sizing Limits
| Setting | Value | Notes |
| :--- | :--- | :--- |
| **Input Format (`worker.py batch`)** | Compact JSON Lines (JSONL) | Section-grouped (`["section", ...]`), defaults hoisted once per section. |
| **Output Format (`_out.json` -> `worker.py step`)** | Flat Numbered Map | `{"batch": "<token>", "t": {"1": "EN", ...}, "hold": {"k": "reason"}}`. |
| **Ordinary Window Caps** | `60` entries · `3,500` JP chars · `12,000` UTF-8 bytes | Strictly unit-aligned (`soft_entry_limit` in `splitter.py`). |
| **Skill Window Caps** | `WINDOW_SKILL_MAX_ENTRIES = 14` · `12,000` UTF-8 bytes | Absorbs `<= 2` tail skills into a single window + single `.NET` call. |
| **Turn-0 Prompt** | Self-contained `PROMPT.txt` | Eliminates Turn-0 `README_WORKER.md` read (~500–700 tokens saved per job). |
| **Crash Idempotency** | `pending_batch` in `.worker.counts.json` | Parsed independently of `names_sha`/`total` cache check so mid-batch crashes resume cleanly. |
| **Built-in Self-Audit** | Enforced inside `worker.py step` | Checks slot parity, placeholders, tags, JP/TL-note/dummy leaks, Glossary v3 `enforce="error"` avoid terms, duplicate collapse, job root script hygiene, and `.NET` skill regex match. |
| **Empirical Replay Gain (710 entries)** | Turns `-63.6%` (`55 -> 20`) · Input `-61.7%` · Output `-49.9%` | `710/710` checkpoint parity verified. |

### B. Canonical v3 `character_voices` Contract (`8379ff12`)
- **Activation Gate:** Enabled **strictly** for `mode == "agent"` under `glossary_profile == "v3-safe-external-1"` when `resolved_glossary_path` resolves to canonical `<priconne_tl_root>/docs/glossary/glossary.json`.
- **Fail-Closed Ownership (`manifest._comment_voices` & `_matches_comment`):**
  1. Collects active character entries (`category == "character"`, no `"entity_id"` alias redirect) across `db_ref.base_unit_id` and `db_ref.unit_ids`. Any `unit_id` claimed by `>= 2` entries (even if one is unvoiced) is poisoned to `None`.
  2. Verifies reciprocal `entry["voice_id"]` <-> `voice["entity_id"] == eid` and checks `exclude_unit_ids`.
  3. Scopes strictly to `source_table in ("unit_comments", "room_unit_comments")`, `field_path == "description"`, `owner_scope == "SINGLE_UNIT"`, and verifies **both** `primary_unit_id == uid` and `owners.get(raw_context_unit_id) == entry["id"]` (with `raw_context_unit_id not in exclude_unit_ids`).
- **Wire Emission (`protocol.py`):** Emits at most one `["speaker", {"name", "calls_yuuki", "tone", "tl_guidance"}]` line per turn (verbatim guidance, respects `12,000`-byte window boundary), scoped strictly to sections/rows marked `voice=true`. Verified live: Priconne Maho (`101001`) receives Kyoto-ben/`Ouji-han` on HomeScreen/GuildHouse while GuP Maho (`139301`) receives zero hints.

---

## 7. Key Configuration Blocks (`config/default_config.json` / `local_config.json`)

```json
{
  "newline_strip": {
    "enabled": true,
    "lhs_fields": [],
    "rhs_fields": [
      "unit_data.comment",
      "room_unit_comments.description"
    ]
  },
  "global_masterdb": {
    "enabled": false,
    "auto_import_on_sync": false,
    "glossary_policy": "autofix_names",
    "exclude_event_story_titles": true
  }
}
```
- `newline_strip.lhs_fields` strips `\n` directly (`""`) on JP keys; `rhs_fields` collapses `\n` to single spaces so game word-wrap never renders doubled line breaks. Both sides toggle independently.

---

## 8. Known Pre-Existing Non-Blocking Caveats (Baseline `8379ff1`)

- `src/mimi/xuat/exporter.py` has 10 pre-existing `ruff` `B023` notices and `tests/test_global_masterdb_import.py` has 3 `F401` notices (non-blocking).
- Commit `cf538e5c` committed 6 large `.rar` archives (~380 MB) on `main`; leave untouched unless explicitly requested by the owner.
- Upstream `PriconneRe-TL/docs/glossary/glossary.json` currently lists `base_unit_id` for characters; seasonal variants receive `character_voices` automatically as soon as their variant IDs are listed in `db_ref.unit_ids` upstream (ordinary/skill translation itself is unaffected).
