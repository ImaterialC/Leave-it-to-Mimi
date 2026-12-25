# Leave-it-to-Mimi — Complete System Technical Ledger

> **Status:** Ground-Truth Engineering Ledger  
> **Repository:** `ImaterialC/Leave-it-to-Mimi`  
> **Codebase Baseline:** `main` (PR 0.5–PR 6B complete @ `233ee382` + repo hygiene/CI/docs sync)  
> **External Inputs:**
> - `ImaterialC/Kyouka-Asset-Explorer-Beta` `v1.0.136` (`ADAPTER_SCHEMA_VERSION = 3`, up to 380 MasterDB tables; 345 curated in Mimi)
> - `ImaterialC/PriconneRe-TL` `docs/glossary/` (Glossary v4 multi-file catalog, `v4-safe-external-1`, 9 domain JSON files + `manifest.json`)
> - `ImaterialC/XUAT-for-Priconne` `PriconneBossDescFixup.dll` Rev 4 + `PriconneTLFixup.dll` `1.7.0.0` + `PriconneSkillTLFixup.dll` `1.3.0.0`
> - Verified active pytest suite at PR 6B (`233ee382`): **`199 passed`** (`pytest`, `tests/archive/` excluded via `pyproject.toml`).

---

## 1. Hard Architectural Invariants (Non-Negotiable)

| Invariant | Pinned Value / Rule |
| :--- | :--- |
| **Python Runtime** | Python 3.12, **100% standard library only** (`0` third-party runtime packages). |
| **SQLite Schema Version** | `SCHEMA_VERSION = "2"` (`src/mimi/db/schema.sql`). |
| **Glossary Profile** | Sole supported profile: `v4-safe-external-1` (multi-file `docs/glossary/`). Legacy `v2`/`v3` profiles and monolith shims are retired. |
| **Portable Repo Defaults (`config/default_config.json`)** | `derived_db_path = ""`, `priconne_tl_root = ""`, `glossary_dir = ""`, `glossary_profile = "v4-safe-external-1"`, `ops.pilot_verified_modes = []`, `ops.agent_jobs_dir = null`. Machine-specific paths belong strictly in gitignored `local_config.json`. |
| **BossDesc Newline Preservation** | `BOSS_DESC_NEWLINE_PROTECTED_FIELDS = {"unit_enemy_data.comment", "enemy_comment_override.comment", "skill_data.description"}` — `NewlineStripConfig` rejects stripping these fields fail-closed. |
| **Read-Only External Boundary** | Never mutate `master_cdb_derived.db`, `GlobalMasterData/*`, or `PriconneRe-TL/docs/glossary/`. |
| **Managed Output Exclusivity** | Auto-flow writes **exclusively** inside `PriconneRe-TL/src/BepInEx/Translation/en/Text/0_MasterDB/`. Unmanaged manual `.txt` files outside `0_MasterDB/` are never scanned, seeded, or retired in auto-flow. |
| **Standalone Worker Contract** | `src/mimi/ops/protocol.py` is copied verbatim as standalone `worker.py` / `helper.py` with **zero `mimi.*` imports**. |
| **Windows Launcher Hygiene** | `mimi.bat` and `mimi.ps1` enforce `PYTHONUTF8=1` and Python `-P`; explicit missing `--config <path>` fails hard. |
| **Undo Independence** | `mimi undo` and `mimi undo --recover` work with **zero glossary dependency** using 2-hash write-ahead manifests. |

---

## 2. Verified Module Inventory (`src/mimi/`)

All 75 Python files (+ `schema.sql`) across root and 9 subpackages:

| Package | Modules | Responsibility |
| :--- | :--- | :--- |
| **Root** (`src/mimi/`) | `__init__.py`, `__main__.py`, `cli.py`, `config.py`, `progress.py` | CLI dispatch (27 subcommands + `skill` group), layered config loader (`default_config.json` -> `local_config.json` -> env -> overrides), `BOSS_DESC_NEWLINE_PROTECTED_FIELDS` guard, single-threaded stderr progress bars. |
| **`audit/`** | `__init__.py`, `auditor.py`, `boss_coverage.py`, `reporter.py` | DB-write-free corpus quality/Glossary v4 auditor (`auditor.py`), read-only BossDesc Rev 4 / enemy skill / Shadow / legacy regex coverage auditor (`boss_coverage.py`), and JSON/MD report + fix-pack writer (`reporter.py`). |
| **`db/`** | `__init__.py`, `readonly_snapshot.py`, `schema.sql`, `store.py` | SQLite workspace store (`SCHEMA_VERSION = "2"`), read-only immutable snapshot & v4 profile enforcement (`readonly_snapshot.py`), `compute_ordinary_mimi_delta()`, run & workpack tracking. |
| **`extract/`** | `__init__.py`, `extractor.py`, `global_masterdb.py`, `readonly.py`, `relations.py`, `text_utils.py` | Strict read-only SQLite opener (`readonly.py`), 345-table Kyouka v3 extractor with `PRESERVE_LAST_KNOWN`, composite/string PKs & single-char quiz quarantine (`extractor.py`), unit linking (`relations.py`), Global MasterDB `20230330`/`20230220` importer with Quality Filter v8 & column aliasing (`global_masterdb.py`). |
| **`glossary/`** | `__init__.py`, `assignment.py`, `auto_swap.py`, `catalog.py`, `contexts.py`, `placeholder.py`, `staged.py`, `units.py`, `validator.py` | Native Glossary v4 multi-file catalog loader (`catalog.py`), staged LKG cache (`staged.py`), playable unit resolution (`units.py`), 490/490 field-context parity (`contexts.py`), deterministic `[[G_...]]` placeholder masking/restoration (`placeholder.py`, `assignment.py`), host-side conflict-free `auto_swap` classifier (`auto_swap.py`), and tree validator (`validator.py`). |
| **`ops/`** | `__init__.py`, `agent_job.py`, `auto_flow.py`, `capacity.py`, `collector.py`, `dashboard.py`, `github.py`, `manifest.py`, `protocol.py`, `reset.py`, `wizard.py`, `zip_bundle.py` | Unified Click-and-Apply orchestration with bounded per-type Agent job budgets (`auto_flow.py`), snapshot manifest + privacy projection + `AGENTS.md` freezing (`manifest.py`), standalone Worker Protocol (`protocol.py`: `<= 9 KB` JSONL, `_out.txt` block format, `@1.k` clause merge, `clauses_v2` pure-stdlib assembler, `auto_swap`, scoped normalizer, `pending_batch` crash recovery), isolated Agent job publishing + `w01/AGENTS.md` digest verification (`agent_job.py`), ZIP/GitHub/collector/dashboard/wizard/reset adapters. |
| **`runner/`** | `__init__.py`, `backends.py`, `pipeline.py` | Secondary legacy `mimi run` / `mimi finish` orchestration path (superseded for daily ops by `auto_flow.py`). |
| **`skill/`** | `__init__.py`, `assembly.py`, `cli.py`, `collisions.py`, `compiler.py`, `dotnet.py`, `inventory.py`, `metadata.py`, `provenance.py`, `reconstruct.py`, `state.py`, `workflow.py` | Kyouka v3 & 20-slot DB provenance gate (`provenance.py`), playable popup inventory (`inventory.py`), dual-form popup assembly + `clauses_v2` re-exports (`assembly.py`), 34-type duration / 5-type radius / strict AoE range / ordinal clause metadata & constant folding (`metadata.py`), split-fingerprint `jp_text_sha256`/`facts_sha256` state sync + `audit_skill_state` / `reset_bad_skill_groups` (`state.py`), global collision guard (`collisions.py`), standard `r:"^...$"=` compiler (`compiler.py`), single-process PowerShell/.NET verifier (`dotnet.py`), workpack projection/commit (`workflow.py`), `mimi skill` CLI (`cli.py`). |
| **`workpack/`** | `__init__.py`, `binding.py`, `deterministic_rules.py`, `env_builder.py`, `importer.py`, `materialize.py`, `splitter.py`, `validator.py`, `warning_review.py` | Immutable generation-bound packs (`binding.py`), deterministic whole-string literal materializer (`deterministic_rules.py`, `materialize.py`), unit-boundary splitting (`splitter.py`), 7-gate validator (`validator.py`), drift-detecting warning acknowledgement (`warning_review.py`), anti-drift & BossDesc Rev 4 importer (`importer.py`). |
| **`xuat/`** | `__init__.py`, `archiver.py`, `boss_desc.py`, `codec.py`, `exporter.py`, `indexer.py`, `lookup_forms.py`, `ownership.py`, `patterns.py`, `rhs_scanner.py`, `seeder.py`, `simulator.py` | Kevga XUAT `5.6.1.0` codec (`codec.py`), pure idempotent Boss Description Rev 4 formatter (`boss_desc.py`), `SKILL_NUMBER_CAPTURE = r"(\d+)"` & non-skill `template_regex` compiler (`patterns.py`), multi-tier ownership routing (`ownership.py`), `【スキル{0}】` slot expansion & Global-only attribution exporter (`exporter.py`), RHS/tag scanner (`rhs_scanner.py`), load-order simulator (`simulator.py`), write-ahead 2-hash apply & glossary-independent LIFO undo (`archiver.py`). |

---

## 3. MasterDB Extraction Coverage Ledger (345/380 Tables · 490 Fields)

Declared in `config/extraction_schema.json` (`schema_version = 3`) with 100% parity in `src/mimi/glossary/contexts.py` (`EXPLICIT_FIELD_CONTEXTS`):

| Phase / Domain | Curated Tables | Output Routing (`0_MasterDB/`) | Notes |
| :--- | ---: | :--- | :--- |
| **Base + 12 Kyouka Core CDB Categories** | 51 | `Units/<Unit>.txt`, `Z_Shared.txt`, `Caravan.txt`, `Talent.txt`, `Abyss.txt`, `Enemies.txt`, `Equipment.txt`, `EXEquipment.txt`, `Items.txt`, `Furniture.txt`, `Quests.txt`, `Missions.txt`, `Emblems.txt`, `Tips.txt`, `StoryTitles.txt` | Includes playable units, profiles, homescreen/guildhouse dialogue, skills, equipment, items, caravan, talent/knight, abyss/deep. |
| **Phase 1 — Enemies, Bosses & Combat (PR 1)** | +26 | `Enemies.txt`, `Skills.txt` | 18 enemy name/parameter tables, boss extra effects, enemy-only `skill_data` -> `Enemies.txt`, `【スキル{0}】` -> `１..４` literal expansion, `audit-boss-coverage`. |
| **Phase 2A–2C — Live Gameplay Domains (PR 2)** | +112 | `DawnLabyrinth.txt`, `Dimension.txt`, `Dome.txt`, `TrialBattle.txt`, `Byway.txt`, `Dungeon.txt`, `ClanBattle.txt`, `Colosseum.txt`, `Quests.txt`, `Missions.txt`, `BattlePass.txt`, `Gacha.txt`, `Locations.txt`, `Profiles.txt`, `Music.txt`, `SystemUI.txt` | Excludes `music_list.kana`; composite PK support (e.g. `clan_battle_period`); deterministic gameplay collision precedence. |
| **Phase 3 — Story Groups, Events & Raids (PR 3)** | +67 | `StoryTitles.txt`, `Events.txt`, `Raids.txt` | Covers `hatsune_*`, `shiori_*`, `seven_*`, `dear_*`, `legion_*`, `sre_*`, `mre_*`, `kaiser_*`, `space_*`, `sekai_*`, `acn_*`, `empress_*`, `miroku_*`, `sfc_*`. |
| **Phase 4B — Minigames & Quiz Catalogs (PR 4B)** | +89 | `Minigames.txt` (79), `Minigames_Quiz.txt` (10) | Strictly excludes 26 bytecode drama scripts, 9 permanent exclusions (`ysn_story_data`, etc.), `srt_panel.reading`, `taq_data.{word,chunk,assist_detail}`; quarantines 1-char quiz choices (`single_char_quiz_choice`). |
| **Total Curated** | **345 / 380** | **490 fields** | Remaining 35 tables in Kyouka 380 are intentionally excluded bytecode/non-translatable tables. |

---

## 4. Zero-Token Materialization & Global MasterDB Ledger

| Subsystem | Verified Contract |
| :--- | :--- |
| **Deterministic Literal Materializer (PR 5B)** | `src/mimi/workpack/deterministic_rules.py` + `materialize.py` materialize 20,700+ repetitive rows (Memory Shards, Equipment Fragments/Blueprints, Shadow names & `tdf_battle_effect` Shadow effects, Story/Event/Album titles, Missions, BSM parts bonus, Role Mastery, Raid damage, Gacha banners) as `O(1)` `REVIEWED` literals. `config/pattern_rules.json` ships clean with `"rules": []`. |
| **Non-Skill `template_regex` (PR 4A/4B)** | 12 runtime `{0}`/`{1}` placeholder fields compile to specificity-ordered `r:`/`sr:` rules stamped with `// mimi:tr=` and verified offline via `.NET` PowerShell Base64 transport. |
| **Boss Description Rev 4 Formatter (PR 5A)** | `src/mimi/xuat/boss_desc.py` (`format_boss_description_en`, `is_boss_description_group`) runs group-atomically across import, Global import, and cold bootstrap; `unit_enemy_data.comment`, `enemy_comment_override.comment`, and `skill_data.description` are protected from `newline_strip`. |
| **Global MasterDB Importer (`GLOBAL_QUALITY_FILTER_VERSION = 8`)** | Imports pre-EoS `20230330` EN with `20230220` Archive JP semantic drift skipping, column aliasing (`enemy_parameter.name_jp -> name`, `ailment_data.unknown_3 -> ailment_name`), confirmed quality exclusions (12h/UTC times, bald navi popups, crushed ellipses, `?` placeholders, `exclude_entries`), JP-gated variant normalization (`(Deremas)`, `(Christmas)`, `(Ooedo)`), and Global-only `// (global_master.db_20230330)` attribution. |

---

## 5. Skill Effects (`clauses_v2`) & Constant-Folding Ledger (PR 6B)

| Parameter / Rule | Verified Behavior |
| :--- | :--- |
| **Versions** | `STATE_SCHEMA_VERSION = 1`, `CONSTANT_FOLDING_VERSION = 1`, `SKILL_METADATA_VERSION = 3`, `SKILL_ASSEMBLY_VERSION = 1`. |
| **XUAT Regex Syntax** | Standard `r:"^...$"=` anchors, unquoted RHS, integer captures `SKILL_NUMBER_CAPTURE = r"(\d+)"`, `$1..$N` backreferences, offline `.NET` `Regex.Match` + `Match.Result` verified (`dotnet.py`, Base64 UTF-8, sentinel `かな►％`, 250 ms timeout). |
| **Upstream Constant Folding** | Folds verified positive integer constants (`action_type` `10, 16, 38, 72, 96`) before collision grouping with a slot-precise overlap guard. |
| **Metadata Coverage (`metadata.py`)** | `DURATION` (34 `action_type`s), `RADIUS` (5 field types), strict AoE `target_range` (`0 < trange < 2160`, `atype not in RADIUS`, `tcount > 1`; no `target_area` enum leak); suppresses `at=35` consume & `>= 180s` mark sentinels; safe `depend_slot` chain routing with cycle & type-compatibility guards; ordinal visible clause alignment (`0..M-1`) across shared owners. |
| **Script-Owned Assembly (`clauses_v2`)** | Pure-stdlib engine in `ops/protocol.py` (re-exported in `skill/assembly.py`): prepends `Cast time: Xs.`, classifies structural conditional headers (13 `action_type`s), prefixes effects with `► `, and injects `(duration, radius, range)` before trailing period while honoring `inspect_jp_duration()` (`X秒間` vs `毎秒`/`X秒後`/battle clock). Wire drops `cast`, `act`, `desc`, and `omitted_disputed` (`-49.9%` wire bytes across 1,385 live groups). |
| **Split Fingerprints & Legacy Compat** | `assembly_mode`: `"legacy_whole"` passes through untouched (zero double `Cast time:`/tags); `"clause_v1"` splits `jp_text_sha256` vs `facts_sha256` so metadata-only balance patches re-assemble + `.NET`-verify at `0` LLM calls. |
| **Corruption Audit CLI** | `mimi skill audit [--reset-bad]` classifies `CONFIRMED_BAD` (`div10_duration`, `enum_leak`), `SUSPECTED`, `UNVERIFIABLE`, `CLEAN`; `--reset-bad` backs up `state.json` and idempotently resets ONLY `CONFIRMED_BAD` to `STALE`. |

---

## 6. Lean Worker Protocol & Compaction-Control Ledger (PR 6A + PR 6B)

| Setting | Value | Notes |
| :--- | :--- | :--- |
| **Input Wire (`worker.py batch`)** | Compact JSONL (`<= 9,000` UTF-8 bytes) | Lowered from 12 KB to avoid ~10 KB terminal truncation; `["rule", ...]` line is the compaction-proof backbone. |
| **Reply Format (`worker.py step`)** | Non-JSON block `_out.txt` (`@batch` / `@N` / `@N.K` / `@hold N` / `@end`) | `utf-8-sig` BOM-tolerant, CRLF->LF, `@@` leading-`@` escape, auto-unlinked on exit `0`, preserved on exit `5`. JSON `_out.json` remains supported. |
| **Window Caps** | Ordinary: `60` entries / `3,500` JP chars; Skill: `14` entries / `2,500` JP chars | Both capped at `WINDOW_MAX_WIRE_BYTES = 9,000`. Cumulative `wire_bytes >= 200,000` emits non-blocking `wire_kb` advisory. |
| **Default Dispatch Budgets (PR 9)** | `agent`: 1 unbounded job `w01` (100% backlog); `hybrid`: `batches_per_wave = null`, parent batch `2,000` soft / `2,400` hard ordinary, `300` mixed / `320` skill-only (`max_jp_chars = null`, `max_packet_bytes = null`), Web segment `250`/`320` ord, `45` skills, `60,000` JP chars, `40` packs | Eliminates wave truncation and double-capping; `worker.py` enforces per-turn `WINDOW_MAX_WIRE_BYTES = 7,500`; GitHub's `1,800`-pack / `4,000`-file ceiling is decoupled from Agent/ZIP. |
| **Job-Local `w01/AGENTS.md`** | Frozen in `out/w01/AGENTS.md`, hashed in `manifest.json` & `observe()` | Protected in `_PROTECTED_JOB_FILES`; recreated on `--reconcile-missing` if deleted, fails closed if tampered. Launch with `codex --cd "<job_dir>"`. |
| **Glossary Offload** | `[[1]]`/`[[2]]` masking + `(M)/(F)/(PL)/(IT)` legend tags + `glossary/auto_swap.py` | Single-pass entry-JP-gated `avoid -> en` post-swap outside protected spans with rollback guard; skips `protagonist_nickname`, `kinship`, `variant`, common English words, and canonical collisions. |
| **Error Diagnostics** | Exact per-slot expected token aliases + `errors[:15]` + `expected: {1}, ...` | Prevents spurious mid-job holds and eliminates stale-batch/malformed-JSON guessing. |
