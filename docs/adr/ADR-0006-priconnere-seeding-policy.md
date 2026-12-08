# ADR-0006: Safe `PriconneRe-TL` Seeding with Explicit Clean-Only Promotion

- **Status:** Proposed (RFC-0001)
- **Context:** `ImaterialC/PriconneRe-TL` already contains thousands of community-translated XUAT lines under `src/BepInEx/Translation/en/Text/`. Re-reviewing every clean legacy line from scratch would stall solo maintenance, while blind auto-approval would propagate existing tag/collision bugs.
- **Decision:** Seed exact decoded matches into `translation_revisions` (`origin = 'PRICONNERE_SEED'`). Quarantine anomalous, broken-tag, or conflicting lines as `FLAGGED`. Allow clean, anomaly-free, collision-free seeds to be bulk-promoted via an explicit human CLI command (`mimi approve --import-run <id> --clean-only`) accompanied by a sampled spot-check.
- **Consequences:** Preserves community translation momentum immediately without sacrificing deterministic hygiene or human release authority.
