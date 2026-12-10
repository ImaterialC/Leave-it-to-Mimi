# ADR-0006: Safe `PriconneRe-TL` Seeding Policy (Stage 3 Conservative vs. Stage 4 7-Gate)

- **Status:** Updated (Rev 3 — Stage 3 Conservative `DRAFTED`-Only Seeding vs. Stage 4 7-Gate Alignment)
- **Context:** `ImaterialC/PriconneRe-TL` contains thousands of community-translated XUAT lines under `src/BepInEx/Translation/en/Text/`. Re-translating every clean legacy line from scratch stalls solo maintenance, but bypassing the 7-Gate validator or the `REVIEWED -> APPROVED` state transition would smuggle legacy CJK leakage, numeric errors, or UI budget overflows into production. Stage 3 delivers the XUAT codec, indexer, and collision gate before Stage 4's full 7-Gate deterministic validator exists.
- **Decision:** Separate seeding strictly by pipeline stage while preserving one unbroken invariant — **no seeder may ever promote any entry directly to `APPROVED`**:
  1. **Stage 3 (`mimi seed-tl` — Conservative Pre-7-Gate Seeding):**
     - Decodes external keys via upstream-faithful `ReadTranslationLineAndDecode` (`decode_xuat_segment`) and matches exact `key_text` against **`UNMANAGED`, unscoped (`scope_json IS NULL`)** `external_keys` only.
     - Skips `EXCLUDE`-policy entries, `%3D`-sourced entries (`has_percent3d_hazard = 1`), ambiguous exact duplicates, ADR-0007 codec hazards, placeholder/tag mismatches, and any Class B/C/D (including `r:`/`sr:` regex/splitter) collision preflight conflict with structured warnings.
     - Stages clean candidates **strictly as `DRAFTED`** (`origin = 'PRICONNERE_SEED'`), never promoting to `REVIEWED` or `APPROVED`.
  2. **Stage 4 (`mimi tl seed` / Full 7-Gate Upgrade):**
     - Runs every matched community translation through the **full 7-Gate deterministic validator** (including CJK/kana residual hygiene, numeric/magnitude fidelity, UI char budget, and locked glossary checks) plus global collision checks:
       - Entries with anomalies, collisions, or any validator failure seed as `FLAGGED`.
       - Clean, collision-free entries passing all 7 gates seed as `REVIEWED` (`origin = 'PRICONNERE_SEED'`, `validator_verdict = 'PASS'`).
     - Maintainer may bulk-promote only `REVIEWED` clean seeds to `APPROVED` via explicit human command `mimi approve --import-run <id> --clean-only`, recording a sampled spot-check audit event in `state_events`.
- **Consequences:** Stage 3 safely harvests unambiguous, collision-free community baselines into `DRAFTED` without faking 7-Gate verification, while Stage 4 upgrades verified seeds into `REVIEWED`/`FLAGGED` and preserves the unbroken invariant that every `APPROVED` entry passed all 7 deterministic gates and reached `APPROVED` strictly from `REVIEWED` via explicit human authorization.
