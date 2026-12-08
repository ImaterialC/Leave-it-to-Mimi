"""Fail-closed SQLite State DB manager (ADR-0001, RFC-0001 §3.1, Stage 2 migrations).

Key invariants:
- Rejects directories and non-regular filesystem objects BEFORE header checks or
  quarantine (never moves or renames an ordinary directory).
- Detects orphaned `-wal`/`-shm`/`-journal` sidecars when the main DB is missing,
  quarantining the orphaned set fail-closed rather than creating a fresh DB over it.
- Pre-connect header validation checks SQLite main-file magic and non-empty `-wal`
  header magic before `sqlite3.connect()` so SQLite never unlinks corrupt sidecars.
- Multi-file quarantine is rollback-safe and collision-free: closes all SQLite handles
  first (`WinError 32`), chooses a shared colon-free microsecond UTC token
  (`YYYYMMDDTHHMMSSffffffZ`, `WinError 123`) that collides with none of the targets,
  rolls back any already-moved files if a subsequent rename fails, and always raises
  `CorruptStateDBError` (Exit 6).
- Runs packaged versioned SQL migrations (`0001_init.sql`, `0002_workflow.sql`, ...)
  in lexical order inside `BEGIN IMMEDIATE`, recording applied versions in
  `schema_migrations` and `schema_meta`.
- `open_state_db` opens existing DBs strictly via SQLite URI `?mode=rw`, enforces
  `foreign_keys = ON` and `busy_timeout`, and maps contention to Exit 8.
"""

from __future__ import annotations

import importlib.resources
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import is_reparse_or_symlink, reject_link_components, utc_quarantine_stamp
from mimi.exit_codes import (
    CliUsageError,
    CorruptStateDBError,
    PathSafetyError,
    StateDBBusyError,
    StateDBMissingError,
)

DEFAULT_BUSY_TIMEOUT_MS = 5_000
BUSY_TIMEOUT_ENV_VAR = "MIMI_STATE_BUSY_TIMEOUT_MS"
STATE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
FOUNDATION_SCHEMA_VERSION = "0001"
LATEST_SCHEMA_VERSION = "0002"
SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"
WAL_HEADER_LEN = 32
WAL_HEADER_MAGICS = (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83")


def resolve_busy_timeout_ms(explicit_ms: int | None = None) -> int:
    """Resolve SQLite busy timeout (ms), honoring optional MIMI_STATE_BUSY_TIMEOUT_MS."""
    if explicit_ms is not None:
        if explicit_ms <= 0:
            raise ValueError("busy_timeout_ms must be positive.")
        return int(explicit_ms)
    raw_env = os.environ.get(BUSY_TIMEOUT_ENV_VAR)
    if raw_env is None or not raw_env.strip():
        return DEFAULT_BUSY_TIMEOUT_MS
    try:
        parsed = int(raw_env.strip())
    except ValueError as exc:
        raise CliUsageError(
            f"Invalid integer for {BUSY_TIMEOUT_ENV_VAR}: {raw_env!r}",
            error_code="INVALID_BUSY_TIMEOUT",
        ) from exc
    if parsed <= 0:
        raise CliUsageError(
            f"{BUSY_TIMEOUT_ENV_VAR} must be positive, got {parsed}.",
            error_code="INVALID_BUSY_TIMEOUT",
        )
    return parsed


def is_busy_error(exc: sqlite3.Error) -> bool:
    """Return True if *exc* represents SQLite lock contention (BUSY / LOCKED)."""
    code = getattr(exc, "sqlite_errorcode", None)
    if code in (
        getattr(sqlite3, "SQLITE_BUSY", 5),
        getattr(sqlite3, "SQLITE_LOCKED", 6),
    ):
        return True
    msg = str(exc).lower()
    return "database is locked" in msg or "database table is locked" in msg or "busy" in msg


def _safe_close(conn: sqlite3.Connection | None) -> None:
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def list_packaged_migrations() -> list[tuple[str, str]]:
    """Return `(version_id, sql_text)` pairs for all packaged SQL migrations in lexical order."""
    root = importlib.resources.files("mimi.state.migrations")
    sql_entries = sorted(
        (entry for entry in root.iterdir() if entry.name.endswith(".sql")),
        key=lambda item: item.name,
    )
    migrations: list[tuple[str, str]] = []
    for entry in sql_entries:
        version = entry.name.split("_", 1)[0]
        migrations.append((version, entry.read_text(encoding="utf-8")))
    return migrations


def _all_state_paths(db_path: Path) -> list[Path]:
    base = str(db_path)
    return [db_path] + [Path(f"{base}{suffix}") for suffix in STATE_SIDECAR_SUFFIXES]


def _existing_sidecars(db_path: Path) -> list[Path]:
    base = str(db_path)
    found: list[Path] = []
    for suffix in STATE_SIDECAR_SUFFIXES:
        candidate = Path(f"{base}{suffix}")
        if candidate.exists() or candidate.is_symlink():
            found.append(candidate)
    return found


def _assert_regular_if_present(path: Path, *, label: str) -> bool:
    """Return True if *path* exists and is a regular file; reject non-regular objects."""
    if is_reparse_or_symlink(path):
        raise CorruptStateDBError(
            f"{label} is a symlink or reparse point: {path}",
            error_code="REPARSE_OR_SYMLINK_FORBIDDEN",
            detail={"path": str(path)},
        )
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(st.st_mode):
        raise CliUsageError(
            f"{label} path is not a regular file (refusing to overwrite or quarantine): {path}",
            error_code="STATE_DB_NOT_REGULAR_FILE",
            detail={"path": str(path)},
        )
    return True


def _preflight_state_headers(db_path: Path) -> str | None:
    """Validate SQLite main header and non-empty WAL header before calling sqlite3.connect."""
    try:
        db_size = db_path.stat().st_size
        if db_size < len(SQLITE_HEADER_MAGIC):
            return f"State DB is truncated ({db_size} bytes; missing SQLite header)."
        with db_path.open("rb") as handle:
            header = handle.read(len(SQLITE_HEADER_MAGIC))
        if header != SQLITE_HEADER_MAGIC:
            return "State DB does not start with SQLite format 3 header magic."

        wal_path = Path(f"{db_path}-wal")
        if wal_path.exists():
            wal_size = wal_path.stat().st_size
            if wal_size > 0:
                if wal_size < WAL_HEADER_LEN:
                    return f"State DB WAL sidecar is truncated ({wal_size} bytes)."
                with wal_path.open("rb") as wal_handle:
                    wal_magic = wal_handle.read(4)
                if wal_magic not in WAL_HEADER_MAGICS:
                    return "State DB WAL sidecar has invalid WAL header magic."
    except OSError as exc:
        return f"Failed to read State DB headers: {exc}"

    return None


def _select_collision_free_destinations(candidates: list[Path], token: str) -> list[Path]:
    """Choose a single suffix applied to *candidates* that collides with no existing path."""
    suffix = f".corrupt.{token}.bak"
    idx = 0
    while True:
        dests = [c.parent / f"{c.name}{suffix}" for c in candidates]
        if not any(d.exists() or d.is_symlink() for d in dests):
            return dests
        idx += 1
        suffix = f".corrupt.{token}.{idx}.bak"


def quarantine_state_db(db_path: Path, *, stamp: str | None = None) -> list[Path]:
    """Atomically (rollback-safely) quarantine *db_path* and any sidecars as one set.

    Refuses to move directories or symlinks, avoids overwriting any pre-existing
    quarantine destination, rolls back all already-moved files if any rename fails,
    and raises `CorruptStateDBError` (Exit 6) on partial-rename failure.
    """
    existing: list[Path] = []
    for candidate in _all_state_paths(db_path):
        if is_reparse_or_symlink(candidate):
            raise CorruptStateDBError(
                f"Refusing to quarantine symlink/reparse point: {candidate}",
                error_code="STATE_DB_QUARANTINE_UNSAFE_TARGET",
                detail={"path": str(candidate)},
            )
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode):
            raise CorruptStateDBError(
                f"Refusing to quarantine non-regular filesystem object: {candidate}",
                error_code="STATE_DB_QUARANTINE_UNSAFE_TARGET",
                detail={"path": str(candidate)},
            )
        existing.append(candidate)

    if not existing:
        return []

    token = stamp or utc_quarantine_stamp()
    destinations = _select_collision_free_destinations(existing, token)
    moved: list[tuple[Path, Path]] = []

    for src, dest in zip(existing, destinations, strict=True):
        try:
            os.replace(src, dest)
            moved.append((src, dest))
        except OSError as exc:
            rollback_errors: list[str] = []
            for prev_src, prev_dest in reversed(moved):
                try:
                    os.replace(prev_dest, prev_src)
                except OSError as rb_exc:
                    rollback_errors.append(f"{prev_dest.name} -> {prev_src.name}: {rb_exc}")
            raise CorruptStateDBError(
                f"Failed to quarantine State DB set at `{src.name}`; rolled back "
                f"{len(moved)} moved file(s): {exc}",
                error_code="STATE_DB_QUARANTINE_FAILED",
                detail={
                    "path": str(db_path),
                    "failed_file": str(src),
                    "os_error": str(exc),
                    "rolled_back": [str(prev_src) for prev_src, _ in reversed(moved)],
                    "rollback_errors": rollback_errors,
                },
            ) from exc

    return [dest for _, dest in moved]


def _build_rw_uri(db_path: Path) -> str:
    resolved = db_path.resolve(strict=True)
    return f"{resolved.as_uri()}?mode=rw"


def _verify_integrity(conn: sqlite3.Connection, *, full: bool) -> None:
    pragma = "PRAGMA integrity_check;" if full else "PRAGMA quick_check;"
    rows = conn.execute(pragma).fetchall()
    if rows != [("ok",)]:
        raise sqlite3.DatabaseError(f"{pragma} failed: {rows}")


def _configure_connection(conn: sqlite3.Connection, *, busy_timeout_ms: int) -> None:
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
    conn.execute("PRAGMA foreign_keys = ON;")


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;",
        (table_name,),
    ).fetchone()
    return row is not None


def _apply_migrations_in_tx(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
) -> tuple[str, list[str]]:
    """Apply all pending packaged SQL migrations inside an active write transaction."""
    migrations = list_packaged_migrations()
    if not migrations:
        raise sqlite3.DatabaseError("No packaged SQL migrations found.")

    applied: set[str] = set()
    if _table_exists(conn, "schema_migrations"):
        applied = {
            str(r[0]) for r in conn.execute("SELECT version FROM schema_migrations;").fetchall()
        }
    elif _table_exists(conn, "schema_meta"):
        ver_row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version';"
        ).fetchone()
        if ver_row is not None and str(ver_row[0]) == FOUNDATION_SCHEMA_VERSION:
            applied.add(FOUNDATION_SCHEMA_VERSION)

    newly_applied: list[str] = []
    latest_version = migrations[-1][0]

    for version, sql_text in migrations:
        if version in applied:
            continue
        for statement in _split_sql_statements(sql_text):
            conn.execute(statement)
        newly_applied.append(version)
        applied.add(version)

    # Ensure schema_migrations accurately records every applied version (including upgraded 0001).
    if _table_exists(conn, "schema_migrations"):
        for version in sorted(applied):
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?);",
                (version, now_utc),
            )

    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value;",
        (latest_version,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('initialized_at_utc', ?);",
        (now_utc,),
    )
    return latest_version, newly_applied


def init_state_db(
    db_path: str | Path,
    *,
    busy_timeout_ms: int | None = None,
) -> dict[str, Any]:
    """Initialize or migrate Mimi State DB with all packaged migrations."""
    timeout_ms = resolve_busy_timeout_ms(busy_timeout_ms)
    try:
        safe_path = reject_link_components(Path(db_path))
    except PathSafetyError as exc:
        raise CorruptStateDBError(
            str(exc),
            error_code=exc.error_code,
            detail=exc.detail,
        ) from exc

    existed = _assert_regular_if_present(safe_path, label="State DB")
    sidecars = _existing_sidecars(safe_path)
    for sc in sidecars:
        _assert_regular_if_present(sc, label=f"State DB sidecar ({sc.name})")

    if not existed and sidecars:
        quarantined = quarantine_state_db(safe_path)
        raise CorruptStateDBError(
            f"Orphaned SQLite sidecar(s) found without main State DB; quarantined "
            f"{len(quarantined)} file(s): {[p.name for p in sidecars]}",
            error_code="ORPHANED_STATE_SIDECARS",
            detail={
                "path": str(safe_path),
                "orphaned_sidecars": [str(p) for p in sidecars],
                "quarantined_files": [str(p) for p in quarantined],
            },
        )

    safe_path.parent.mkdir(parents=True, exist_ok=True)

    if existed:
        header_err = _preflight_state_headers(safe_path)
        if header_err is not None:
            quarantined = quarantine_state_db(safe_path)
            raise CorruptStateDBError(
                f"Corrupt State DB quarantined before open: {header_err}",
                detail={
                    "path": str(safe_path),
                    "quarantined_files": [str(p) for p in quarantined],
                },
            )

    conn: sqlite3.Connection | None = None
    newly_applied: list[str] = []
    try:
        conn = sqlite3.connect(
            str(safe_path),
            timeout=timeout_ms / 1000.0,
            isolation_level=None,
        )
        _configure_connection(conn, busy_timeout_ms=timeout_ms)
        if existed:
            _verify_integrity(conn, full=True)

        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")

        now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        conn.execute("BEGIN IMMEDIATE;")
        try:
            latest_version, newly_applied = _apply_migrations_in_tx(conn, now_utc=now_utc)
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise

        _verify_integrity(conn, full=True)
        jm_row = conn.execute("PRAGMA journal_mode;").fetchone()
        fk_row = conn.execute("PRAGMA foreign_keys;").fetchone()
        ver_row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version';"
        ).fetchone()
    except sqlite3.OperationalError as exc:
        _safe_close(conn)
        conn = None
        if is_busy_error(exc):
            raise StateDBBusyError(
                f"State DB locked during init after {timeout_ms}ms: {exc}",
                detail={"path": str(safe_path), "busy_timeout_ms": timeout_ms},
            ) from exc
        quarantined = quarantine_state_db(safe_path)
        raise CorruptStateDBError(
            f"State DB initialization failed and was quarantined: {exc}",
            detail={
                "path": str(safe_path),
                "quarantined_files": [str(p) for p in quarantined],
            },
        ) from exc
    except sqlite3.DatabaseError as exc:
        _safe_close(conn)
        conn = None
        quarantined = quarantine_state_db(safe_path)
        raise CorruptStateDBError(
            f"Corrupt State DB quarantined: {exc}",
            detail={
                "path": str(safe_path),
                "quarantined_files": [str(p) for p in quarantined],
            },
        ) from exc
    finally:
        _safe_close(conn)

    return {
        "state_db": str(safe_path),
        "created": not existed,
        "schema_version": str(ver_row[0]) if ver_row else latest_version,
        "migrations_applied": newly_applied,
        "journal_mode": str(jm_row[0]).lower() if jm_row else "wal",
        "foreign_keys": bool(fk_row and int(fk_row[0]) == 1),
    }


def open_state_db(
    db_path: str | Path,
    *,
    busy_timeout_ms: int | None = None,
    full_integrity_check: bool = False,
    require_latest_schema: bool = False,
) -> sqlite3.Connection:
    """Open an existing State DB strictly via `?mode=rw` with fail-closed quarantine."""
    timeout_ms = resolve_busy_timeout_ms(busy_timeout_ms)
    try:
        safe_path = reject_link_components(Path(db_path))
    except PathSafetyError as exc:
        raise CorruptStateDBError(
            str(exc),
            error_code=exc.error_code,
            detail=exc.detail,
        ) from exc

    existed = _assert_regular_if_present(safe_path, label="State DB")
    sidecars = _existing_sidecars(safe_path)
    for sc in sidecars:
        _assert_regular_if_present(sc, label=f"State DB sidecar ({sc.name})")

    if not existed:
        if sidecars:
            quarantined = quarantine_state_db(safe_path)
            raise CorruptStateDBError(
                f"Orphaned SQLite sidecar(s) found without main State DB; quarantined "
                f"{len(quarantined)} file(s): {[p.name for p in sidecars]}",
                error_code="ORPHANED_STATE_SIDECARS",
                detail={
                    "path": str(safe_path),
                    "orphaned_sidecars": [str(p) for p in sidecars],
                    "quarantined_files": [str(p) for p in quarantined],
                },
            )
        raise StateDBMissingError(
            f"State DB does not exist (run `mimi init` first): {safe_path}",
            detail={"path": str(safe_path)},
        )

    header_err = _preflight_state_headers(safe_path)
    if header_err is not None:
        quarantined = quarantine_state_db(safe_path)
        raise CorruptStateDBError(
            f"Corrupt State DB quarantined before open: {header_err}",
            detail={
                "path": str(safe_path),
                "quarantined_files": [str(p) for p in quarantined],
            },
        )

    uri = _build_rw_uri(safe_path)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            uri,
            uri=True,
            timeout=timeout_ms / 1000.0,
            isolation_level=None,
        )
        _configure_connection(conn, busy_timeout_ms=timeout_ms)
        _verify_integrity(conn, full=full_integrity_check)
        ver_row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version';"
        ).fetchone()
        if ver_row is None:
            raise sqlite3.DatabaseError("schema_meta missing schema_version row.")
        current_ver = str(ver_row[0])
        if require_latest_schema and current_ver != LATEST_SCHEMA_VERSION:
            _safe_close(conn)
            raise CliUsageError(
                f"State DB schema version is `{current_ver}`, expected `{LATEST_SCHEMA_VERSION}` "
                f"(run `mimi init` to migrate): {safe_path}",
                error_code="STATE_DB_MIGRATION_REQUIRED",
                detail={
                    "path": str(safe_path),
                    "current_version": current_ver,
                    "required_version": LATEST_SCHEMA_VERSION,
                },
            )
        return conn
    except CliUsageError:
        raise
    except sqlite3.OperationalError as exc:
        _safe_close(conn)
        if is_busy_error(exc):
            raise StateDBBusyError(
                f"State DB locked after {timeout_ms}ms: {exc}",
                detail={"path": str(safe_path), "busy_timeout_ms": timeout_ms},
            ) from exc
        quarantined = quarantine_state_db(safe_path)
        raise CorruptStateDBError(
            f"Corrupt or unreadable State DB quarantined: {exc}",
            detail={
                "path": str(safe_path),
                "quarantined_files": [str(p) for p in quarantined],
            },
        ) from exc
    except sqlite3.DatabaseError as exc:
        _safe_close(conn)
        quarantined = quarantine_state_db(safe_path)
        raise CorruptStateDBError(
            f"Corrupt State DB quarantined: {exc}",
            detail={
                "path": str(safe_path),
                "quarantined_files": [str(p) for p in quarantined],
            },
        ) from exc


def _split_sql_statements(sql: str) -> list[str]:
    """Split a migration script into complete executable SQL statements."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buffer.append(line)
        joined = "\n".join(buffer)
        if sqlite3.complete_statement(joined):
            statements.append(joined)
            buffer.clear()
    if buffer:
        tail = "\n".join(buffer).strip()
        if tail:
            statements.append(tail)
    return statements
