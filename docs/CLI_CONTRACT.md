# Mimi CLI & Kyouka Subprocess Contract (v1)

## Invocation Pattern
`Kyouka-Asset-Explorer-Beta` invokes Mimi as a standalone Python 3.12 child process with zero shared Python imports (`ADR-0002`):

```powershell
py -3.12 -m mimi --json init --workspace "D:\Leave-it-to-Mimi\workspace"
py -3.12 -m mimi --json db inspect --master-db "D:\Kyouka-Asset-Explorer-Beta\master_cdb_derived.db"
py -3.12 -m mimi --json ingest --master-db "D:\Kyouka-Asset-Explorer-Beta\master_cdb_derived.db"
py -3.12 -m mimi --json status --workspace "D:\Leave-it-to-Mimi\workspace"
py -3.12 -m mimi --json export-jsonl --output "D:\Leave-it-to-Mimi\workspace\reports\snapshot.jsonl"
py -3.12 -m mimi --json index-tl --tl-root "D:\PriconneRe-TL"
py -3.12 -m mimi --json seed-tl --workspace "D:\Leave-it-to-Mimi\workspace"
py -3.12 -m mimi --json check-collisions --workspace "D:\Leave-it-to-Mimi\workspace"
py -3.12 -m mimi --json check-codec --workspace "D:\Leave-it-to-Mimi\workspace"
```

## Subcommands (Stages 1–3)
- `mimi init [--workspace <dir>] [--state-db <path>]` — Initialize or migrate State DB (`0001 -> 0002 -> 0003`) and workspace directories.
- `mimi db inspect --master-db <path> [--profile derived-v1] [--quick-check]` — Read-only structural verification and dynamic slot inspection.
- `mimi ingest --master-db <path> [--profile derived-v1] [--allow-mass-removal] [--quick-check]` — Lease-coordinated, two-transaction `PREPARING -> COMPLETE` extraction and Delta publication.
- `mimi export-jsonl --output <path> [--snapshot-id <id>]` — Deterministic atomic UTF-8 JSONL export from a `COMPLETE` snapshot (refuses overwriting open State DB or SQLite sidecars).
- `mimi status` — Report schema version, snapshot counts, entry presence counts, and current workflow counts.
- `mimi index-tl --tl-root <dir> [--allow-empty]` — Read-only recursive scan of `PriconneRe-TL` `.txt`/`.zip` files (ignoring `*resizer.txt`, `*.bak*`, and dotfiles) with streaming size/member caps, strict CR/LF/CRLF line splitting, `#set`/`#unset` scope tracking, `%3D` provenance, and `r:`/`sr:` rule persistence in State DB. Fails closed on empty/non-TL roots unless `--allow-empty` is supplied.
- `mimi seed-tl [--snapshot-id <id>] [--dry-run]` — Conservatively seed clean exact-matched **`UNMANAGED`, unscoped** `PriconneRe-TL` translations as `PRICONNERE_SEED` in **`DRAFTED` state only** (never `REVIEWED` or `APPROVED`), skipping `EXCLUDE`-policy entries, `%3D`-sourced keys, codec hazards, tag/placeholder mismatches, and Class B/C/D (including `r:`/`sr:`) collision preflight conflicts (`ADR-0006`).
- `mimi check-collisions [--snapshot-id <id>]` — Run the 4-class global collision gate (`B -> C -> D -> A`) over active translated candidates (`DRAFTED`/`REVIEWED`/`APPROVED`) and unmanaged external keys + `r:`/`sr:` rules, persist `collision_reports`/`collision_items`, and exit `0` (clean/Class A only) or `5` (Class B/C/D blocked).
- `mimi check-codec [--snapshot-id <id>]` — Validate active translated candidates (`DRAFTED`/`REVIEWED`/`APPROVED`) against ADR-0007 XUAT codec round-trip safety and placeholder/tag parity, exiting `0` (clean) or `7` (`VALIDATION_OR_CODEC_BLOCKED`).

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
| `5` | `GLOBAL_COLLISION_BLOCKED` | Global XUAT key-space collision hard-block (Classes B/C/D, including unmanaged `r:`/`sr:` overrides) |
| `6` | `CORRUPT_STATE_OR_CONFIG` | Corrupt or unreadable State DB / orphaned sidecars / config detected and quarantined fail-closed |
| `7` | `VALIDATION_OR_CODEC_BLOCKED` | Deterministic validation gate or XUAT codec hard-block (`//`, `%3D`, malformed `\uXXXX`, `r:`/`sr:` keys, tag/placeholder mismatch) |
| `8` | `STATE_DB_BUSY` | State DB lock contention (`SQLITE_BUSY` / `SQLITE_LOCKED`) persisting past `busy_timeout` |
