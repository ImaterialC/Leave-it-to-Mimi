# Upstream Module Reuse & Provenance Ledger

Mimi runs 100% standalone with zero cross-repo Python imports (`ADR-0002`). Any logic adapted or ported from sibling repositories (`ImaterialC/Kyouka-Asset-Explorer-Beta` or `ImaterialC/Misora-Editor`) MUST be recorded here with its exact upstream repository, pinned commit/tag, license, and local adaptation notes.

| Mimi Target Path | Upstream Repo | Upstream Path | Pinned Ref / Commit | Adaptation Summary |
| :--- | :--- | :--- | :--- | :--- |
| `src/mimi/extract/entry_id.py` | `ImaterialC/Kyouka-Asset-Explorer-Beta` | `src/translation_export.py` | `86e58796` (v1.0.109) | *Planned (Stage 1)* — Byte-identical deterministic `entry_id` parity |
| `src/mimi/masterio/schema_probe.py` | `ImaterialC/Kyouka-Asset-Explorer-Beta` | `src/cdb_anchor_map.py`, `src/cdb_master_adapter.py` | `86e58796` (v1.0.109) | *Planned (Stage 1)* — SHA-256 table/PK anchors + dynamic column-family slot probe |
| `src/mimi/extract/relations.py` | `ImaterialC/Kyouka-Asset-Explorer-Beta` | `src/metadata_catalog.py`, `src/master_db_translation.py` | `86e58796` (v1.0.109) | *Planned (Stage 2)* — Relational `Unit -> Skill -> Action -> RF`, homescreen, guildhouse traversal |
| `src/mimi/delta/engine.py` | `ImaterialC/Kyouka-Asset-Explorer-Beta` | `src/delta_update.py` | `86e58796` (v1.0.109) | *Planned (Stage 2)* — Deterministic per-field snapshot hashing extended with State DB lifecycle & circuit breaker |
| `config/aliases.json`, `config/glossary.json` | `ImaterialC/Kyouka-Asset-Explorer-Beta` | `src/alias_catalog.py`, `config/aliases.json`, `src/glossary.py` | `86e58796` (v1.0.109) | *Planned (Stage 2)* — Curated Kana/Romaji aliases & Cygames developer codenames |
| `src/mimi/config.py` | `ImaterialC/Misora-Editor` | `core/security.py` | *Pin on Stage 1 inspection* | *Planned (Stage 1)* — Path traversal containment & atomic write guards |
| `src/mimi/xuat/codec.py`, `src/mimi/xuat/tags.py` | `ImaterialC/Misora-Editor` | `core/text_encoding.py`, `core/ngui_tags.py` | *Pin on Stage 3 inspection* | *Planned (Stage 3)* — Re-verified against `TextHelper.cs` & `PriconneRe-TL` fork |
| `src/mimi/xuat/indexer.py`, `src/mimi/xuat/auditor.py` | `ImaterialC/Misora-Editor` | `core/xuat_index.py`, `core/xuat_cleanup.py`, `core/xunity_sync.py` | *Pin on Stage 3 inspection* | *Planned (Stage 3)* — Recursive XUAT tree scan, deduplication, and anomaly checks |
