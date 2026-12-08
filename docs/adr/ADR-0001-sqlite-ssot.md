# ADR-0001: Single Local SQLite State DB as Canonical Source of Truth

- **Status:** Proposed (RFC-0001)
- **Context:** Mimi manages 50,000–150,000+ translatable Master DB entries, many-to-many unit/skill links, translation history, review events, and global XUAT collision queries on a Windows 64-bit workstation.
- **Decision:** Use a single local SQLite database (`workspace/state/mimi_state.sqlite3`, WAL mode, `PRAGMA foreign_keys = ON`, `synchronous = FULL`) as the sole authoritative State DB. Provide an optional `mimi state export-jsonl` command strictly for regenerable plain-text backups and human inspection.
- **Fail-Closed Rule:** Run `PRAGMA integrity_check` on open. If the State DB or config JSON is unreadable or corrupt, quarantine it to `<name>.corrupt.<UTC>.bak` and exit with code `6` without auto-initializing a fresh DB.
- **Consequences:** Guarantees ACID patch ingests, instant indexed collision queries, zero runtime dependencies, and keeps copyrighted JP text strictly outside Git (`workspace/` is gitignored).
