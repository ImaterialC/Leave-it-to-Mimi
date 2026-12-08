# ADR-0001: Single Local SQLite State DB as Canonical Source of Truth

- **Status:** Updated (Rev 2 — Audit F9 / Windows WAL & Contention Fixes)
- **Context:** Mimi manages 50,000–150,000+ translatable Master DB entries, many-to-many unit/skill links, translation history, review events, and global XUAT collision queries on a Windows 64-bit workstation where Kyouka subprocesses and CLI commands may contend briefly on writes.
- **Decision:**
  1. Use a single local SQLite database (`workspace/state/mimi_state.sqlite3`) configured with `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA synchronous = FULL`, and `PRAGMA busy_timeout = 5000`.
  2. All non-`init` commands MUST open an existing State DB via SQLite URI `?mode=rw` so a typo'd `--state-db` path fails closed rather than creating a blank database. Only `mimi init` may create a new State DB.
  3. Run `PRAGMA quick_check` on normal open and full `PRAGMA integrity_check` on `init`, post-ingest, and `doctor`.
  4. Provide `mimi state export-jsonl` (Stage 2) strictly for regenerable plain-text backups.
- **Fail-Closed Quarantine & Contention Rules:**
  - **Corruption (Exit `6`):** Stop new writes, **close all open SQLite handles first** (prevents Windows `WinError 32`), generate a colon-free microsecond UTC token (`YYYYMMDDTHHMMSSffffffZ`, prevents `WinError 123`), and quarantine `mimi_state.sqlite3` together with any present `-wal`, `-shm`, and `-journal` sidecars as one set under `.corrupt.<UTC>.bak` so stale WAL frames can never replay onto a replacement DB.
  - **Tracked Config Corruption (Exit `6`):** Never rename tracked `config/*.json` in-place (which mutates the Git worktree); copy the corrupt file into `workspace/quarantine/` and exit `6`.
  - **Write Lock Contention (Exit `8`):** If `SQLITE_BUSY` / `SQLITE_LOCKED` persists past `busy_timeout`, exit with dedicated code `8` (never conflated with Master DB Exit `3` or Corruption Exit `6`).
- **Consequences:** Guarantees ACID patch ingests, safe Windows crash recovery without WAL resurrection, clean concurrency diagnostics, and zero copyrighted JP text in Git.
