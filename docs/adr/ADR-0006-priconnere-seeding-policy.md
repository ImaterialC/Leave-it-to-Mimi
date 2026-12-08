# ADR-0006: Safe `PriconneRe-TL` Seeding with Full 7-Gate Validation

- **Status:** Updated (Rev 2 — Audit F1 State-Machine & 7-Gate Alignment)
- **Context:** `ImaterialC/PriconneRe-TL` contains thousands of community-translated XUAT lines under `src/BepInEx/Translation/en/Text/`. Re-translating every clean legacy line from scratch stalls solo maintenance, but bypassing the 7-Gate validator or the `REVIEWED -> APPROVED` state transition would smuggle legacy CJK leakage, numeric errors, or UI budget overflows into production.
- **Decision:** Decode external keys via fork-pinned `ReadTranslationLineAndDecode` and run every matched community translation through the **full 7-Gate deterministic validator** plus global collision checks:
  - Entries with anomalies, collisions, or any validator failure seed as `FLAGGED`.
  - Clean, collision-free entries passing all 7 gates seed as `REVIEWED` (`origin = 'PRICONNERE_SEED'`, `validator_verdict = 'PASS'`).
  - Maintainer may bulk-promote only `REVIEWED` clean seeds to `APPROVED` via explicit human command `mimi approve --import-run <id> --clean-only`, recording a sampled spot-check audit event in `state_events`.
- **Consequences:** Preserves community translation momentum while maintaining a single unbroken invariant: every `APPROVED` entry passed all 7 deterministic gates and reached `APPROVED` strictly from `REVIEWED` via explicit human authorization.
