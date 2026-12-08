"""Sole read-only SQLite connection factory for Master DB inputs (RFC-0001 §3.5).

Adapted provenance (VENDOR.md):
- Link/reparse and read-only SQLite URI hardening adapted from
  Kyouka-Asset-Explorer-Beta `src/coneshell_v3.py` & `src/cdb_anchor_map.py` (@ 86e58796).
"""

from __future__ import annotations

import hashlib
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from mimi.config import reject_link_components
from mimi.exit_codes import MasterReadOnlyError, PathSafetyError

SQLITE_MAGIC = b"SQLite format 3\x00"
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
DEFAULT_MAX_DB_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_MAX_PROGRESS_TICKS = 2_000_000


@dataclass(frozen=True)
class MasterDBHandle:
    """Active read-only Master DB connection and pre-open file fingerprint."""

    connection: sqlite3.Connection
    path: Path
    uri: str
    sha256: str
    size_bytes: int
    mtime_ns: int


def find_sqlite_sidecars(db_path: Path) -> list[Path]:
    """Return any existing SQLite sidecars (-wal, -shm, -journal) for *db_path*."""
    base = str(db_path)
    found: list[Path] = []
    for suffix in SIDECAR_SUFFIXES:
        candidate = Path(f"{base}{suffix}")
        if candidate.exists() or candidate.is_symlink():
            found.append(candidate)
    return found


def compute_file_sha256(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest of *path* in bounded memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_readonly_uri(db_path: Path) -> str:
    """Build a Windows-safe immutable read-only SQLite URI via Path.as_uri()."""
    resolved = db_path.resolve(strict=True)
    return f"{resolved.as_uri()}?mode=ro&immutable=1"


def _map_sqlite_error(
    exc: sqlite3.Error,
    *,
    resolved: Path,
    max_progress_ticks: int,
) -> MasterReadOnlyError:
    if isinstance(exc, sqlite3.OperationalError) and "interrupted" in str(exc).lower():
        return MasterReadOnlyError(
            f"Master DB query exceeded progress budget ({max_progress_ticks} ticks).",
            error_code="MASTER_DB_TIMEOUT",
            detail={"path": str(resolved), "max_progress_ticks": max_progress_ticks},
        )
    return MasterReadOnlyError(
        f"Master DB SQLite error: {exc}",
        error_code="MASTER_DB_SQLITE_ERROR",
        detail={"path": str(resolved)},
    )


def _validate_master_file_preflight(db_path: Path, *, max_db_bytes: int) -> tuple[Path, int, int]:
    try:
        abs_path = reject_link_components(db_path)
    except PathSafetyError as exc:
        raise MasterReadOnlyError(
            str(exc),
            error_code=exc.error_code,
            detail=exc.detail,
        ) from exc

    if not abs_path.exists():
        raise MasterReadOnlyError(
            f"Master DB file does not exist: {abs_path}",
            error_code="MASTER_DB_NOT_FOUND",
            detail={"path": str(abs_path)},
        )

    st = abs_path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise MasterReadOnlyError(
            f"Master DB path is not a regular file: {abs_path}",
            error_code="MASTER_DB_NOT_REGULAR_FILE",
            detail={"path": str(abs_path)},
        )

    if st.st_size < len(SQLITE_MAGIC) or st.st_size > max_db_bytes:
        raise MasterReadOnlyError(
            f"Master DB size {st.st_size} bytes is outside allowed bounds "
            f"[{len(SQLITE_MAGIC)}, {max_db_bytes}].",
            error_code="MASTER_DB_INVALID_SIZE",
            detail={"path": str(abs_path), "size_bytes": st.st_size},
        )

    with abs_path.open("rb") as handle:
        header = handle.read(len(SQLITE_MAGIC))
    if header != SQLITE_MAGIC:
        raise MasterReadOnlyError(
            f"File does not have SQLite format 3 header magic: {abs_path}",
            error_code="MASTER_DB_INVALID_MAGIC",
            detail={"path": str(abs_path)},
        )

    resolved = abs_path.resolve(strict=True)
    sidecars = find_sqlite_sidecars(resolved)
    if sidecars:
        raise MasterReadOnlyError(
            f"Refusing immutable open while SQLite sidecars exist next to {resolved.name}: "
            f"{[s.name for s in sidecars]}",
            error_code="MASTER_DB_SIDECAR_PRESENT",
            detail={"path": str(resolved), "sidecars": [str(s) for s in sidecars]},
        )

    return resolved, st.st_size, st.st_mtime_ns


def _verify_post_close_immutability(
    resolved: Path,
    *,
    pre_sha256: str,
    pre_size: int,
    pre_mtime_ns: int,
) -> None:
    post_sidecars = find_sqlite_sidecars(resolved)
    if post_sidecars:
        raise MasterReadOnlyError(
            f"SQLite sidecars appeared after read-only access: {[s.name for s in post_sidecars]}",
            error_code="MASTER_DB_SIDECAR_CREATED",
            detail={"path": str(resolved), "sidecars": [str(s) for s in post_sidecars]},
        )

    try:
        post_stat = resolved.lstat()
        post_sha256 = compute_file_sha256(resolved)
    except OSError as exc:
        raise MasterReadOnlyError(
            f"Master DB became inaccessible after read-only session: {exc}",
            error_code="MASTER_DB_MUTATED",
            detail={"path": str(resolved), "pre_sha256": pre_sha256},
        ) from exc

    if (
        post_sha256 != pre_sha256
        or post_stat.st_size != pre_size
        or post_stat.st_mtime_ns != pre_mtime_ns
    ):
        raise MasterReadOnlyError(
            "Master DB file changed during read-only session (immutability violation).",
            error_code="MASTER_DB_MUTATED",
            detail={
                "path": str(resolved),
                "pre_sha256": pre_sha256,
                "post_sha256": post_sha256,
                "pre_size": pre_size,
                "post_size": post_stat.st_size,
            },
        )


@contextmanager
def open_master_readonly(
    db_path: str | Path,
    *,
    max_db_bytes: int = DEFAULT_MAX_DB_BYTES,
    max_progress_ticks: int = DEFAULT_MAX_PROGRESS_TICKS,
    run_quick_check: bool = False,
) -> Iterator[MasterDBHandle]:
    """Open a Master DB strictly read-only/immutable and verify zero mutation on ALL exits."""
    if max_progress_ticks <= 0:
        raise ValueError("max_progress_ticks must be positive.")

    resolved, pre_size, pre_mtime_ns = _validate_master_file_preflight(
        Path(db_path),
        max_db_bytes=max_db_bytes,
    )
    pre_sha256 = compute_file_sha256(resolved)
    uri = build_readonly_uri(resolved)

    conn: sqlite3.Connection | None = None
    current_step = min(1_000, max_progress_ticks)
    ticks_consumed = 0

    def _bounded_progress() -> int:
        nonlocal ticks_consumed, current_step
        ticks_consumed += current_step
        remaining = max_progress_ticks - ticks_consumed
        if remaining <= 0:
            return 1
        if remaining < current_step and conn is not None:
            current_step = remaining
            conn.set_progress_handler(_bounded_progress, current_step)
        return 0

    pending_exc: BaseException | None = None
    try:
        try:
            conn = sqlite3.connect(uri, uri=True, check_same_thread=True)
            conn.set_progress_handler(_bounded_progress, current_step)
            conn.execute("PRAGMA query_only = ON;")
            q_row = conn.execute("PRAGMA query_only;").fetchone()
            if q_row is None or int(q_row[0]) != 1:
                raise MasterReadOnlyError(
                    "SQLite connection failed to enforce PRAGMA query_only = ON.",
                    error_code="MASTER_DB_QUERY_ONLY_FAILED",
                    detail={"path": str(resolved)},
                )
            if run_quick_check:
                qc_rows = conn.execute("PRAGMA quick_check(2);").fetchall()
                if qc_rows != [("ok",)]:
                    raise MasterReadOnlyError(
                        f"Master DB failed PRAGMA quick_check: {qc_rows}",
                        error_code="MASTER_DB_QUICK_CHECK_FAILED",
                        detail={"path": str(resolved), "result": [r[0] for r in qc_rows]},
                    )
        except sqlite3.Error as exc:
            raise _map_sqlite_error(
                exc,
                resolved=resolved,
                max_progress_ticks=max_progress_ticks,
            ) from exc

        try:
            yield MasterDBHandle(
                connection=conn,
                path=resolved,
                uri=uri,
                sha256=pre_sha256,
                size_bytes=pre_size,
                mtime_ns=pre_mtime_ns,
            )
        except sqlite3.Error as exc:
            mapped = _map_sqlite_error(
                exc,
                resolved=resolved,
                max_progress_ticks=max_progress_ticks,
            )
            mapped.__cause__ = exc
            pending_exc = mapped
        except BaseException as exc:
            pending_exc = exc
    except BaseException as exc:
        pending_exc = exc
    finally:
        if conn is not None:
            try:
                conn.set_progress_handler(None, 0)
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass

        # Unconditionally run post-close immutability verification even on exceptional exits.
        try:
            _verify_post_close_immutability(
                resolved,
                pre_sha256=pre_sha256,
                pre_size=pre_size,
                pre_mtime_ns=pre_mtime_ns,
            )
        except BaseException as verify_exc:
            if pending_exc is not None:
                raise verify_exc from pending_exc
            raise

    if pending_exc is not None:
        raise pending_exc
