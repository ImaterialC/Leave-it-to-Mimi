# ADR-0008: Four-Class Global XUAT Key-Space Collision Gate

- **Status:** Proposed (RFC-0001)
- **Context:** XUAT loads all `.txt` files recursively under `src/BepInEx/Translation/en/Text/` into one flat runtime dictionary. Directory structure provides zero runtime key isolation.
- **Decision:** Before emitting any staged file, `mimi compile` aggregates all eligible Mimi entries plus all unmanaged `external_keys` scanned from `PriconneRe-TL` and enforces four collision classes:
  - **Class A (same JP + identical EN across `>=2` entries/units):** Consolidate once under `Shared/`.
  - **Class B (same JP + conflicting EN):** Hard-block (Exit `5`) with Conflict Report; zero `--force` flag permitted.
  - **Class C (distinct raw keys colliding under XUAT 4-form whitespace lookup with conflicting EN):** Hard-block (Exit `5`).
  - **Class D (conflict against unmanaged `PriconneRe-TL` key):** Hard-block (Exit `5`) unless explicitly resolved via recorded override/adoption manifest.
- **Consequences:** Structurally eliminates silent runtime overwrites across characters and unrelated game menus.
