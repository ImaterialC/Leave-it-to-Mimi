# Mimi CLI & Kyouka Subprocess Contract (v1)

## Invocation Pattern
`Kyouka-Asset-Explorer-Beta` invokes Mimi as a standalone Python 3.12 child process with zero shared Python imports (`ADR-0002`):

```powershell
py -3.12 -m mimi --json init --workspace "D:\Leave-it-to-Mimi\workspace"
py -3.12 -m mimi --json db inspect --master-db "D:\CDN\master_cdb_derived.db"
py -3.12 -m mimi --json ingest --master-db "D:\CDN\master_cdb_derived.db"
py -3.12 -m mimi --json export-jsonl --output "D:\Leave-it-to-Mimi\workspace\reports\snapshot.jsonl"
py -3.12 -m mimi --json status
```

## Producer Handshake (Master DB Read-Only Safety)
Because Mimi opens Master DB inputs strictly via SQLite URI `?mode=ro&immutable=1` (`PRAGMA query_only = ON`), upstream producers (including Kyouka) MUST:
1. Cleanly close and checkpoint any SQLite connection writing `master_cdb_derived.db`.
2. Publish the finalized file atomically (write temp file -> close -> rename) with zero `-wal`, `-shm`, or `-journal` sidecars present.
3. Never mutate the input file while Mimi is running.
4. Provide `unit_data` in `derived-v1` snapshots (Mimi intentionally marks `unit_data` required—stricter than Kyouka's `optional=True` anchor—because RFC-0001 §3.2 relational unit ownership depends on it).

## Stream Discipline
- **`stdout` (with `--json`):** Emits **exclusively** one UTF-8 JSON object conforming to `schemas/cli_envelope.v1.schema.json`. Startup enforces `sys.stdout.reconfigure(encoding="utf-8")`.
- **Guaranteed JSON Envelopes (Including `--help`, `--version`, Exit `1`, Exit `2`):**
  - `--json --help` / `--json <subcommand> --help` emits a valid `ok: true`, `exit_code: 0` envelope with `summary.help`.
  - `--json --version` emits a valid `ok: true`, `exit_code: 0` envelope with `summary.version`.
  - Argument/usage errors (Exit `2`) and unexpected internal/OS errors (Exit `1`) always emit a valid v1 JSON error envelope on `stdout` whenever `--json` is passed.
- **`stderr`:** Human-readable progress and diagnostic logs only (never mixed into `stdout`).

## Envelope Schema (`contract_version = 1`)
```json
{
  "contract_version": 1,
  "ok": true,
  "command": "ingest",
  "exit_code": 0,
  "summary": {},
  "warnings": [],
  "errors": [],
  "artifacts": {}
}
```
A non-zero `exit_code` MUST NEVER be paired with `"ok": true`.

## Contractual Exit Codes (`src/mimi/exit_codes.py`)

| Code | Constant | Meaning |
| :-: | :--- | :--- |
| `0` | `OK` | Success (including `--help`, `--version`, and idempotent no-op re-ingest with `summary.noop = true`) |
| `1` | `INTERNAL_ERROR` | Unexpected internal or OS error |
| `2` | `CLI_USAGE_ERROR` | Invalid CLI arguments, non-regular State DB path (e.g. directory), missing State DB on non-`init`, outdated schema version, or illegal state transition |
| `3` | `MASTER_DB_ERROR` | Master DB read-only, sidecar, reparse/symlink, timeout, SQLite error, or immutability violation |
| `4` | `SCHEMA_DRIFT_OR_MASS_REMOVAL` | Blocking Master DB schema anchor mismatch or mass-removal circuit breaker abort |
| `5` | `GLOBAL_COLLISION_BLOCKED` | Global XUAT key-space collision hard-block (Classes B/C/D) |
| `6` | `CORRUPT_STATE_OR_CONFIG` | Corrupt or unreadable State DB / orphaned sidecars / config detected and quarantined fail-closed |
| `7` | `VALIDATION_OR_CODEC_BLOCKED` | Deterministic validation gate or XUAT codec hard-block (`//`, `%3D`, malformed `\uXXXX`, `r:`/`sr:`) |
| `8` | `STATE_DB_BUSY` | State DB lock contention (`SQLITE_BUSY` / `SQLITE_LOCKED`) persisting past `busy_timeout` |
