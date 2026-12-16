# Mimi Technical Ledger: Shipped PriconneRe-TL Plugins & Skill-Text Hooks

- **Status:** Verified from static PE/CLI metadata & CIL disassembly (2026-12-16)
- **Target TL Repo Baseline:** `ImaterialC/PriconneRe-TL` (`master` @ `26676184eadaf5b64bf2014bc892a49a4bf9de56`)
- **Mimi Baseline:** `ImaterialC/Leave-it-to-Mimi` (`main` @ `6c0b129c3f07f633f6b6b31eb71985a5c63cd3cc`)
- **Companion Reference in TL Repo:** `ImaterialC/PriconneRe-TL/src/BepInEx/plugins/README_PLUGINS_RUNTIME.md`
- **Purpose:** Ground-truth reference for future Mimi engineering and AI audits so no agent guesses or re-investigates how `PriconneTLFixup.dll` and `PriconneSkillTLFixup.dll` mutate skill and UI text around Kevga `XUnity.AutoTranslator` (XUAT `5.6.1.0`).

---

## 1. Inspected Binaries

| Assembly | Version / TFM | Size | SHA-256 / Identity |
| :--- | :--- | ---: | :--- |
| `src/BepInEx/plugins/PriconneTLFixup.dll` | `1.7.0.0` / `.NET 6` | 110,592 B | `81935febcf3682ac580504cbf95a96319a1420723c684f626115c1b3b53ff1c6` |
| `src/BepInEx/plugins/PriconneSkillTLFixup.dll` | `1.3.0.0` / `net6.0` | 13,312 B | Plugin GUID `com.github.olegase.priconneskilltlfixup`; refs `XUnity.AutoTranslator.Plugin.Core` `5.6.1.0` |

*Evidence boundary:* All claims marked **VERIFIED (IL)** come directly from PE/CLI metadata (`#~`, `#Strings`, `#US`, `#Blob`) and decoded CIL method bodies. Anything requiring `Assembly-CSharp` inspection or live in-game runtime traces is explicitly marked **UNVERIFIED**.

---

## 2. Combined Runtime Pipeline for Unit Skill Detail Text

When the game displays the unit skill detail popup, the two plugins transform text in sequence before and after XUAT:

1. **Multi-item concatenation (`PriconneTLFixup.dll` — `SkillTextStorePatch.Prefix`, VERIFIED IL):**
   - Hooks `Elements.PartsUnitSkillDetailTextController.Initialize(List<ValueTuple<ePlateType, string>> _detailTextList)`.
   - Checks `Util.IsTranslationEnabled()`, clears static `StoredOriginalTexts`, and walks `_detailTextList` with `counter = 0`, `groupFlag = 0`:
     - Increments `counter` per tuple.
     - If `tuple.Item2 == "\u30b9\u30ad\u30eb\u52b9\u679c"` (exact string match for the skill-effect header), resets `counter = 1` and sets `groupFlag = 1`.
     - If `counter <= 2`, appends `ProcessedItem(Item1, Item2, groupFlag)` to `StoredOriginalTexts` and keeps the tuple in `_detailTextList`.
     - If `counter > 2`, concatenates `tuple.Item2` onto the last cached `ProcessedItem.Text` using `String.Concat` (**zero delimiter**), removes the tuple from `_detailTextList`, and decrements the loop index.
   - Performs **no** `\n`, `\r`, space, or bracket normalization.

2. **Fullwidth space removal & UI rebuild (`PriconneTLFixup.dll` — `SkillPopupPatch.Postfix`, VERIFIED IL):**
   - Hooks `Elements.PartsDialogUnitSkillDetail.display`.
   - Walks `ScrollContent/ScrollView/WrapContent` child plates (`TitleLabel`, `DetailLabel`), consumes `StoredOriginalTexts`, and appends fragments into a `StringBuilder` with **no delimiter**.
   - Removes every `U+3000` ideographic space (`Replace("\u3000", "")`) before appending and when flushing to `UILabel.set_text`.
   - Adjusts popup `UILabel` layout (`overflowMethod = 3`, `UIWidget.pivot = 1`, `fontSize = 17`, transform positions, scroll view/scrollbar enabled). Does **not** insert `\n` or strip LF/CR.

3. **LF-only stripping before XUAT lookup (`PriconneSkillTLFixup.dll` — `SkillTranslationPatch.Prefix`, VERIFIED IL):**
   - Hooks `XUnity.AutoTranslator.Plugin.Core.AutoTranslationPlugin.TranslateOrQueueWebJobImmediate(...)` as a `void` Prefix with by-value `string text`.
   - Execution sequence:
     1. Exit if `String.IsNullOrWhiteSpace(text)` or (`info != null && info.IsCurrentlySettingText`).
     2. Read `text = ComponentExtensions.GetText(ui, info)`; exit if null/empty/whitespace.
     3. Exit if already cached via `TryGetTranslation(new UntranslatedText(text, false, false, true, false, false), false, false, -1, out _)`.
     4. Exit if `text` contains `U+203B` (char `8251`, reference mark) or ASCII `[` (`U+005B`, char `91`).
     5. Exit if `IsEnglish(text)` returns true (accepts only ASCII `A-Z`, `a-z`, `0-9`, and `" .,!?:'\n"`).
     6. Exit if cached via `TryGetTranslation(new UntranslatedText(text, false, false, true, true, true), false, true, -1, out _)`.
     7. Strip LF only: `stripped = text.Replace("\n", "")` (`U+000A` -> `""`, literal `String.Replace`, not regex).
     8. Call `__instance.TranslateOrQueueWebJobImmediate(..., stripped, ..., allowStartTranslationImmediate=false, allowStartTranslationLater=false, ...)` and discard (`pop`) the return value.

4. **Post-XUAT `SetText` cleanup (`PriconneTLFixup.dll` — `TranslationPreprocessorPatch.Prefix`, VERIFIED IL):**
   - Hooks `AutoTranslationPlugin.SetText(ref string text, string originalText)`.
   - Repairs malformed bracket/paren color tags (regexes `[\[\(]([0-9A-Fa-fsS]{6,10})[\]\)]` and `[\[\(]([0-9A-Fa-f,sS\s]{13,20})[\]\)]`, Levenshtein thresholds `3` and `5`), replaces `"[- ]"` -> `"[-]"`, `"[--]"` -> `"[-]"`, strips `U+2047` and `"unk>"`, and calls `text.Trim()`.
   - Does **not** strip internal `\n` or inject line breaks into translated English; all `\n` formatting in English skill output comes from XUAT `.txt` translations.

---

## 3. Other Hooks (Do Not Confuse with Unit Skill Descriptions)

| Plugin | Patch Class | Target | Actual Role |
| :--- | :--- | :--- | :--- |
| `PriconneTLFixup.dll` | `SkillDescriptionPatch` | `Elements.PartsMonsterDetailTextController.Initialize` | **Monster-detail** text (not unit skills); joins list items with `"\n"` into a single-item list. |
| `PriconneTLFixup.dll` | `MonsterDetailOverflowPatch` | `Elements.PartsMonsterDetailTextPlate.SetText` | Monster-detail label overflow/layout only. |
| `PriconneTLFixup.dll` | `SkillBubblePatch` | `Elements.LifeGaugeController.IndicateSkillName` | Battle skill-name bubble only; width `Length * 14 + 48`, truncates names > 43 chars (`40 + 3`) to 40 chars + `"..."`. |
| `PriconneTLFixup.dll` | `TextMeshWordWrapPatch` | `UnityEngine.TextMesh.text` setter | Generic `TextMesh` wrap (`TextSize.FitToWidth(1.7)`, `fontSize 24 -> 19` when len >= 30); no IL link to unit skill `UILabel`s. |
| `PriconneTLFixup.dll` | `TLDisablePatch` / `XUATInstancePatch` | `AutoTranslationPlugin.SetText` / `Initialize` | Toggle gate (`TranslationToggle == 0`) and instance/log capture; no text mutation. |
| `PriconneSkillTLFixup.dll` | `PlayerNamePatch` / `PlayerNamePatch2` | `Elements.LoadTask.ParseLoadIndexImpl` / `AutoTranslationPlugin.LoadTranslations` | Replaces `{playername}` in XUAT `_translations` and `_reverseTranslations`. |
| `PriconneSkillTLFixup.dll` | `SetTextNullCheckPatch` | `TextTranslationInfo.ResizeUI` | Skips `ResizeUI` if `ui` is null or not a `UnityEngine.Component`. |

---

## 4. Explicitly Ruled-Out Myths (VERIFIED IL)

Neither `PriconneTLFixup.dll` nor `PriconneSkillTLFixup.dll` performs any of the following on unit skill text:
- Stripping `\r` (CR); for `\r\n`, only `\n` is removed by `PriconneSkillTLFixup.dll`.
- Stripping fullwidth brackets (`U+3010`/`U+3011`) or rich-text tags.
- Injecting automatic `\n` line breaks into translated English skill text.
- Reading `master_cdb_derived.db`, `skill_data`, `skill_action`, or `level_up_disp` directly.

*(Note: `PriconneTLFixup.dll` also contains unused `Util.ReplaceNewLineWithString`, `StoryPages.GetPageText` (`"\\n"` -> `"\n"`), and `TitleTextPatch` (`"\n"` -> `" "`); none target unit skill details.)*

---

## 5. Implications & Guardrails for Mimi (`Leave-it-to-Mimi`)

1. **All literal exports + curated `pattern_rules.json` are safe:** `Text/0_MasterDB/` literal tables (unit profiles, homescreen, guildhouse, `skill_data.name`, `skill_data.description`, unique/normal/EX equipment, items, furniture, quests, missions, emblems, tips, story titles, enemies, events, caravan) are unaffected by the multi-action skill popup concatenation.
2. **Do NOT roll out `build_skill_action_regex()` (`src/mimi/xuat/patterns.py`) broadly yet:**
   - Current `build_skill_action_regex()` emits one `r:"^...$"` rule per single `skill_action` row and does not strip `\n` or `U+3000`.
   - Because `PriconneTLFixup.dll` concatenates multiple detail items with no delimiter (`String.Concat`), strips `U+3000`, and `PriconneSkillTLFixup.dll` strips `\n`, single-action anchored regexes will fail to match multi-action unit skills in the skill detail popup.
   - Keep existing hand-authored multi-action skill regexes in unmanaged `PriconneRe-TL/src/BepInEx/Translation/en/Text/Character/*.txt` untouched (`--retire-duplicates none`).
3. **Remaining UNVERIFIED gaps before redesigning `skill_action` regex emission:**
   - **CDB-to-UI assembly (`Assembly-CSharp`):** Exact mapping from `skill_data` / `skill_action` (`description` vs `level_up_disp`, action ordering, conditional lines, and `U+30B9..` header boundaries) into `_detailTextList`.
   - **Harmony re-entry semantics:** `SkillTranslationPatch.Prefix` is `void` with by-value `text` and calls the patched `TranslateOrQueueWebJobImmediate` recursively without an explicit re-entry guard in IL; runtime trace is required to confirm whether XUAT evaluates only the LF-stripped string or both original and stripped strings.
