"""Fail-closed SQLite State DB manager (ADR-0001, RFC-0001 §3.1).

Key invariants:
- `init_state_db` creates or verifies `mimi_state.sqlite3` with WAL, foreign_keys=ON,
  synchronous=FULL, busy_timeout=5000, runs packaged migrations, and verifies
  `PRAGMA integrity_check`.
- `open_state_db` opens existing DBs strictly via SQLite URI `?mode=rw` (failing closed
  if missing rather than silently creating a blank DB), enforces foreign_keys=ON and
  busy_timeout=5000, and runs `PRAGMA quick_check`.
- Pre-connect header validation verifies SQLite main-file magic and any non-empty
  `-wal` header magic BEFORE invoking `sqlite3.connect()`, preventing SQLite from
  silently unlinking or overwriting corrupt `-wal`/`-shm` sidecars before quarantine.
- On lock contention (`SQLITE_BUSY` / `SQLITE_LOCKED`), raises `StateDBBusyError` (Exit 8).
- On corruption, closes all open SQLite handles first (avoids Windows WinError 32),
  generates a colon-free microsecond UTC token (`YYYYMMDDTHHMMSSffffffZ`, avoids
  WinError 123), and renames the main DB together with any `-wal`/`-shm`/`-journal`
  sidecars as one recoverable set under `.corrupt.<UTC>.bak` before raising
  `CorruptStateDBError` (Exit 6).
"""

from __future__ import annotations

import importlib.resources
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import reject_link_components, utc_quarantine_stamp
from mimi.exit_codes import (
    CorruptStateDBError,
    PathSafetyError,
    StateDBBusyError,
    StateDBMissingError,
)

DEFAULT_BUSY_TIMEOUT_MS = 5_000
STATE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
FOUNDATION_SCHEMA_VERSION = "0001"
SQLITE_HEADER_MAGIC = b"SQLite format 3\x00"
WAL_HEADER_LEN = 32
WAL_HEADER_MAGICS = (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83")


def _is_busy_error(exc: sqlite3.Error) -> bool:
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


def _load_migration_sql(filename: str) -> str:
    resource = importlib.resources.files("mimi.state.migrations").joinpath(filename)
    return resource.read_text(encoding="utf-8")


def _preflight_state_headers(db_path: Path) -> str | None:
    """Validate SQLite main header and non-empty WAL header before calling sqlite3.connect.

    Returns an error reason string if corruption is detected, or None if headers look valid.
    Checking headers before opening prevents SQLite from silently deleting corrupt `-wal`/`-shm`
    sidecars during open/close cleanup.
    """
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


def quarantine_state_db(db_path: Path, *, stamp: str | None = None) -> list[Path]:
    """Rename *db_path* and any present -wal/-shm/-journal sidecars as one set."""
    token = stamp or utc_quarantine_stamp()
    quarantined: list[Path] = []
    base = str(db_path)
    candidates = [db_path] + [Path(f"{base}{suffix}") for suffix in STATE_SIDECAR_SUFFIXES]
    for candidate in candidates:
        if candidate.exists():
            dest = candidate.parent / f"{candidate.name}.corrupt.{token}.bak"
            os.replace(candidate, dest)
            quarantined.append(dest)
    return quarantined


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


def init_state_db(
    db_path: str | Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> dict[str, Any]:
    """Initialize (or verify existing) Mimi State DB with Stage 1 foundation schema."""
    try:
        safe_path = reject_link_components(Path(db_path))
    except PathSafetyError as exc:
        raise CorruptStateDBError(
            str(exc),
            error_code=exc.error_code,
            detail=exc.detail,
        ) from exc

    safe_path.parent.mkdir(parents=True, exist_ok=True)
    existed = safe_path.exists()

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
    try:
        conn = sqlite3.connect(
            str(safe_path),
            timeout=busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        _configure_connection(conn, busy_timeout_ms=busy_timeout_ms)
        if existed:
            _verify_integrity(conn, full=True)

        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")

        migration_sql = _load_migration_sql("0001_init.sql")
        now_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        conn.execute("BEGIN IMMEDIATE;")
        try:
            for statement in _split_sql_statements(migration_sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value;",
                (FOUNDATION_SCHEMA_VERSION,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('initialized_at_utc', ?);",
                (now_utc,),
            )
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
        if _is_busy_error(exc):
            raise StateDBBusyError(
                f"State DB locked during init after {busy_timeout_ms}ms: {exc}",
                detail={"path": str(safe_path), "busy_timeout_ms": busy_timeout_ms},
            ) from exc
        quarantined = quarantine_state_db(safe_path) if safe_path.exists() else []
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
        quarantined = quarantine_state_db(safe_path) if safe_path.exists() else []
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
        "schema_version": str(ver_row[0]) if ver_row else FOUNDATION_SCHEMA_VERSION,
        "journal_mode": str(jm_row[0]).lower() if jm_row else "wal",
        "foreign_keys": bool(fk_row and int(fk_row[0]) == 1),
    }


def open_state_db(
    db_path: str | Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    full_integrity_check: bool = False,
) -> sqlite3.Connection:
    """Open an existing State DB strictly via `?mode=rw` with fail-closed quarantine."""
    try:
        safe_path = reject_link_components(Path(db_path))
    except PathSafetyError as exc:
        raise CorruptStateDBError(
            str(exc),
            error_code=exc.error_code,
            detail=exc.detail,
        ) from exc

    if not safe_path.is_file():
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
            timeout=busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        _configure_connection(conn, busy_timeout_ms=busy_timeout_ms)
        _verify_integrity(conn, full=full_integrity_check)
        ver_row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version';"
        ).fetchone()
        if ver_row is None:
            raise sqlite3.DatabaseError("schema_meta missing schema_version row.")
        return conn
    except sqlite3.OperationalError as exc:
        _safe_close(conn)
        if _is_busy_error(exc):
            raise StateDBBusyError(
                f"State DB locked after {busy_timeout_ms}ms: {exc}",
                detail={"path": str(safe_path), "busy_timeout_ms": busy_timeout_ms},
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
