# ADR-0008: Four-Class Global XUAT Key-Space Collision Gate

- **Status:** Updated (Rev 2 — Loader Parity, Class C × D Union & Evaluation Order Fixes)
- **Context:** XUAT loads translations recursively under `src/BepInEx/Translation/en/Text/` into one flat runtime dictionary. Verified `TextTranslationCache.GetTranslationFiles()` loads both `*.txt` and `*.zip` archives, excludes `*resizer.txt` (and non-`.txt` backup files like `*.txt.bak2`), and performs a 4-form whitespace runtime lookup (`UntranslatedText.cs`, affected by `AutoTranslatorConfig.ini`: `IgnoreWhitespaceInDialogue=True`, `MinDialogueChars=0`).
- **Decision:**
  1. **Loader-Faithful External Discovery:** Scan recursive `*.txt` AND inspect `*.zip` archives (fail-closed if unreadable), excluding `*resizer.txt` and `*.txt.bak2`, and tracking special files (`_01.font.txt`, `_Substitutions.txt`, `#set`/`#unset` directives, `r:`/`sr:` splitters) explicitly.
  2. **4-Form Whitespace Lookup over Full Union:** Compute all 4 decoded runtime forms (`Original`, `ExternallyTrimmed`, `InternallyTrimmed`, `FullyTrimmed`) across **`Mimi candidates ∪ unmanaged external_keys`**.
  3. **Deterministic Evaluation Order (`B -> C -> D -> A`):**
     - **Class B:** Same exact `key_text` + conflicting `en_text` within Mimi -> **HARD BLOCK (Exit `5`)**, zero `--force`.
     - **Class C:** Distinct keys across **`Mimi ∪ external_keys`** colliding under any of the 4 whitespace forms with conflicting `en_text` -> **HARD BLOCK (Exit `5`)**.
     - **Class D:** Candidate exact `key_text` in unmanaged `external_keys` -> if identical EN, treat as baseline-satisfied (do not duplicate); if differing EN, **HARD BLOCK (Exit `5`)**. Resolving via `global_key_overrides` requires a staged external-line removal instruction + re-audit confirming removal before compile passes.
     - **Class A:** Identical `(key_text, en_text)` across `>= 2` Mimi entries/units (not already baseline-satisfied) -> consolidate once under `Shared/<domain>.txt` using deterministic **lexicographic-min category tie-break** recorded in manifest.
- **Consequences:** Closes the Class C × Class D whitespace blind spot, matches the actual XUAT loader, prevents duplicate emissions against baseline files, and guarantees byte-stable output routing.
