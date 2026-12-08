# ADR-0004: Ship `derived_v1` Master DB Adapter Before `master_v1`

- **Status:** Proposed (RFC-0001)
- **Context:** Kyouka v1.0.109 produces `master_cdb_derived.db` (real SQLite tables + declared primary keys + `cdb_master_provenance.json`), whereas legacy `master.db` files can differ in table/view shape.
- **Decision:** Implement and verify `derived_v1` first in Stages 1–2 with strict SHA-256 table/PK anchor checks and dynamic numbered-column slot detection (`^main_skill_\d+$`, `^action_\d+$`). Add `master_v1` only later as a separately verified adapter profile.
- **Consequences:** Eliminates schema guesswork during foundation work and ensures fast, deterministic dual-OS CI.
