# ADR-0007: XUAT Codec Parity, Directive Ban, and `//` Asymmetry Guard

- **Status:** Proposed (RFC-0001)
- **Context:** XUnity.AutoTranslator's `TextHelper.cs` has non-obvious escaping semantics (`\` -> `\\`, `=` -> `\=`, LF -> `\n`, CR -> `\r`, no `\t` escape, legacy `%3D` decode, and asymmetric `//` -> `\/\/` writer vs unknown-escape reader behavior), and `PriconneRe-TL` ships a forked plugin with `src/BepInEx/config/AutoTranslatorConfig.ini`.
- **Decision:** Implement a single-pass codec verified against both upstream `TextHelper.cs` and `PriconneRe-TL`'s exact fork/config in Stage 3. Forbid AI and compiled literal outputs from emitting `r:` or `sr:` regex directives. Hard-block any entry containing `//` (`XUAT_DOUBLE_SLASH_UNVERIFIED`) until end-to-end fork round-trip behavior is golden-proven.
- **Consequences:** Prevents silent truncation, key split bugs (e.g., unescaped `=` inside `<color=#FFBB00>`), and unverified `//` corruption in-game.
