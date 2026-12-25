# Mimi Technical Ledger: Shipped PriconneRe-TL Plugins & Skill-Text Hooks

- **Status:** IL Disassembly Verified (2026-12-16); Section 5 Mimi Implementation Status Refreshed (2026-12-25 — PR 5A BossDesc Rev 4 + PR 6B `clauses_v2`)
- **Target TL Repo Reference:** `ImaterialC/PriconneRe-TL` (`src/BepInEx/plugins/README_PLUGINS_RUNTIME.md`)
- **BossDesc Plugin Reference:** `ImaterialC/XUAT-for-Priconne` (`PriconneBossDescFixup.dll` Rev 4)
- **Companion References:**
  - [`docs/ledger/SYSTEM_LEDGER.md`](SYSTEM_LEDGER.md)
  - [`docs/PIPEWORK.md`](../PIPEWORK.md)
- **Purpose:** Ground-truth reference for Mimi engineering and audits so no agent guesses or re-investigates how `PriconneTLFixup.dll`, `PriconneSkillTLFixup.dll`, and `PriconneBossDescFixup.dll` interact with Kevga `XUnity.AutoTranslator` (XUAT `5.6.1.0`).

---

## 1. Inspected Shipped Binaries (PE / Assembly Metadata)

| Plugin | Assembly Version | Target Runtime | Core Dependencies |
| --- | --- | --- | --- |
| `PriconneTLFixup.dll` | `1.7.0.0` | `.NET Framework 4.7.2` (`netstandard2.0` / BepInEx 5) | `0Harmony`, `BepInEx`, `UnityEngine.CoreModule`, `Assembly-CSharp` (via reflection/Harmony) |
| `PriconneSkillTLFixup.dll` | `1.3.0.0` | `.NET Framework 4.7.2` (`netstandard2.0` / BepInEx 5) | `0Harmony`, `BepInEx`, `XUnity.AutoTranslator.Plugin.Core` (`5.6.1.0`) |

---

## 2. `PriconneTLFixup.dll` (`1.7.0.0`) — Verified Hook Behavior

1. **Multi-action skill detail concatenation (critical for `skill_action`):**
   - Patches `PartsSkillDetailItem` / `SkillTextStorePatch` where the game populates `_detailTextList` (multi-action skill effect popups).
   - Concatenates the visible action descriptions with **zero delimiter** (`string.Concat`) and strips full-width ideographic spaces (`U+3000`, `　`).
   - Feeds the concatenated whole-popup string into XUAT rather than translating individual `skill_action` rows separately.
2. **Word-wrapping / UI layout fixups:**
   - Adjusts Unity/NGUI text label overflow and wrapping behavior across character/UI screens so English strings wrap cleanly without overflowing boxes.

---

## 3. `PriconneSkillTLFixup.dll` (`1.3.0.0`) — Verified Hook Behavior

1. **`SkillTranslationPatch.Prefix` around XUAT translation lookup:**
   - Intercepts skill detail text lookup around `TranslateOrQueueWebJobImmediate` in `XUnity.AutoTranslator.Plugin.Core` (`5.6.1.0`).
   - If the initial lookup does not hit a translation, retries with embedded newlines (`\n`) stripped so rules authored on single-line or multi-line popup forms can match consistently.
   - Emits translated popup output directly back to the skill detail UI.

---

## 4. `PriconneBossDescFixup.dll` (Rev 4) — Monster & Boss Description Behavior

- Uses synchronous two-layer **literal `O(1)` lookup** (no regex/token flags required) for Monster Details / Boss Descriptions (`unit_enemy_data.comment`, `enemy_comment_override.comment`, and enemy-only `skill_data.description` with `【スキル１】..【スキル４】` slot headers).
- Requires embedded `\n` / `\n\n` breaks in boss description text to be preserved intact so the plugin's Rev 4 layout pass formats headings and skill blocks cleanly.

---

## 5. Shipped Mimi Implementation & XUAT Load-Order Guardrails

Mimi's shipped pipeline aligns directly with all three plugin contracts above (replacing legacy single-action `skill_action_regex`, which remains disabled by default):

1. **Whole-Popup Assembly & Script-Owned `clauses_v2` (`src/mimi/skill/assembly.py`, `metadata.py`, `ops/protocol.py`):**
   - Reads 20-slot `unit_skill_data` / `skill_data` / `skill_action` / `rf_skill_data` from `master_cdb_derived.db`, concatenates visible action clauses with zero delimiter, strips `U+3000`, and tracks both initial and LF-stripped retry lookup forms.
   - Verified 12/12 exact parity against post-revamp `PriconneRe-TL` reference files (`KururuX.txt`, `DaringTact.txt`, `AlmondEye.txt`, `GoldenShip.txt`) + Akari (Angel) via `mimi --json skill verify-refs`.
   - Under **PR 6B (`clauses_v2`)**, translators translate clean ordered JP clauses only; Python deterministically assembles `Cast time: Xs.`, conditional headers, `► ` bullets, and `(duration, radius, range)` tags (`SKILL_METADATA_VERSION = 3`, `SKILL_ASSEMBLY_VERSION = 1`). Split fingerprints (`jp_text_sha256` vs `facts_sha256`) allow metadata-only balance patches to re-assemble and `.NET`-verify `clause_v1` entries with `0` LLM calls while preserving `legacy_whole` `VERIFIED` entries untouched.
2. **Upstream Constant Folding & Standard XUAT Rules (`src/mimi/skill/state.py`, `compiler.py`, `dotnet.py`, `xuat/patterns.py`):**
   - Verified positive-integer zero-scale constants (`action_type` `10, 16, 38, 72, 96`) are folded into literal numbers *before* collision grouping (with a slot-precise overlap guard) so distinct characters keep their own `Units/<Unit>.txt` files and datamined cast times/durations/radii.
   - Emits standard `r:"^...$"=` rules with `(\d+)` integer captures and unquoted `$1..$N` RHS, verified offline by `.NET` `Regex.Match` / `Match.Result`.
   - Standalone `skill_action.description` literal export remains disabled by default (`include_skill_action_literals: false`).
3. **Boss Description Rev 4 Literal Alignment (`src/mimi/xuat/boss_desc.py`, `exporter.py`, `audit/boss_coverage.py`):**
   - Routes enemy-only `skill_data` to `0_MasterDB/Enemies.txt`, expands `【スキル{0}】` -> `【スキル１】..【スキル４】` as `O(1)` literals, protects `BOSS_DESC_NEWLINE_PROTECTED_FIELDS` from `newline_strip`, and applies pure idempotent `format_boss_description_en()` group-atomically across import, Global import, and cold bootstrap.
4. **Kevga XUAT Load-Order Caveat (`0_MasterDB/` vs. Legacy Unmanaged Folders):**
   - Kevga XUAT loads `.txt` files in **descending case-insensitive ordinal order** (`Z -> A -> 9 -> 0`).
   - For literal `JP=EN` lines, XUAT uses *last-write-wins* (`0_MasterDB/` overrides `Character/` and `Enemy/`).
   - For regex `r:"^...$"=` rules, XUAT uses ***first-seen-wins***: if an older manual regex for the same skill exists in `Character/<Unit>.txt`, it intercepts the lookup before `0_MasterDB/Units/<Unit>.txt` unless manually archived/removed by the owner.
5. **All 345 Curated MasterDB Tables Are Safe:**
   - All non-skill literal exports (including 20,700+ deterministically materialized `O(1)` literals in `deterministic_rules.py`) and the 12 non-skill `template_regex` fields are unaffected by `SkillTextStorePatch` concatenation and ship cleanly inside `0_MasterDB/`.
