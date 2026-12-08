# ADR-0003: Stable `entry_id`, Immutable `source_version_id`, `context_sha256`, and `raw_text`/`key_text` Split

- **Status:** Proposed (RFC-0001)
- **Context:** Master DB text changes across patches, shared skills link to multiple units, and SQLite often stores control sequences (e.g., `\n`) literally whereas XUAT matches decoded runtime strings.
- **Decision:**
  1. Port Kyouka's `src/translation_export.py` `entry_id` algorithm byte-for-byte from `(source_table, canonical_record_key, field_path)`.
  2. Bind translation revisions to `(entry_id, source_version_id)` where `source_version_id` captures immutable `(raw_text, key_text, source_sha256, placeholder_sig, tag_sig)`. Never `NFKC`-normalize or `.strip()` `key_text`.
  3. Track semantic relation/budget changes via `context_sha256`; material context changes reopen review without discarding candidate text.
  4. Represent unit/costume/shared-skill ownership strictly via many-to-many `entry_unit_links` from verified SQLite relations (never numeric ID prefix guessing).
- **Consequences:** Eliminates silent stale-translation survival on game patches, prevents shared-skill duplication across character batches, and prevents DB-literal vs runtime-newline matching failures.
