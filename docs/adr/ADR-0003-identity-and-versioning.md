# ADR-0003: Stable `entry_id`, Immutable `source_version_id`, `context_sha256`, and `raw_text`/`key_text` Split

- **Status:** Updated (Rev 2 — Audit F2 / Composite FK / Context Demotion Fixes)
- **Context:** Master DB text changes across patches, shared skills link to multiple units, and SQLite often stores control sequences (e.g., `\n`) literally whereas XUAT matches decoded runtime strings.
- **Decision:**
  1. Port Kyouka `src/translation_export.py` (`86e58796`) `entry_id` byte-for-byte: `sha256("|".join((source_table, record_key, field_path)).encode("utf-8")).hexdigest()`, with `record_key` matching `metadata_catalog.py._record_key` (including composite PK ordinal ordering).
  2. Derive `key_text` from `raw_text` using an explicit per-field `unescape_db_newlines` boolean in `config/adapters_derived_v1.json`. Never `NFKC`-normalize or `.strip()` `key_text`.
  3. Define `source_sha256 = SHA-256(key_text.encode("utf-8"))`. Enforce `UNIQUE(entry_id, key_text)` on `source_versions` with a non-unique lookup index on `(entry_id, source_sha256)`. Record per-snapshot verbatim `raw_text` on `snapshot_entries.raw_text`; raw-only drift with identical `key_text` logs `RAW_REPRESENTATION_DRIFT` without invalidating approved runtime translations.
  4. Enforce composite uniqueness & foreign keys on `(source_version_id, entry_id)` and `(revision_id, entry_id, source_version_id)` so `entry_work.selected_revision_id` can never point across entries or source versions.
  5. Define `context_sha256` strictly over review-relevant semantic context `(category, sorted_unit_relation_links, rf_replacement_metadata, min_ui_char_budget)`. Any change in `context_sha256` on an `UNCHANGED` key explicitly demotes `APPROVED`/`REVIEWED` -> `DRAFTED` (logging `CONTEXT_CHANGED`, keeping candidate text) so stale context can never remain compile-eligible.
- **Consequences:** Eliminates stale-translation survival, cross-version FK bugs, raw-vs-runtime newline divergence, and shared-skill duplication.
