"""Safe read-only SQLite opener and Kyouka provenance loader."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

SQLITE_HEADER = b"SQLite format 3\x00"


class DatabaseSafetyError(RuntimeError):
    """Raised when a source SQLite database fails read-only safety checks."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def assert_workspace_not_aliasing_sources(
    workspace_db_path: Path,
    source_paths: Sequence[Path | None],
) -> None:
    """Reject canonical-path or same-file collisions between workspace DB and input files."""
    ws_resolved = workspace_db_path.resolve()
    ws_exists = workspace_db_path.exists()
    for source in source_paths:
        if source is None:
            continue
        src_resolved = source.resolve()
        if ws_resolved == src_resolved or (
            ws_exists and source.exists() and os.path.samefile(workspace_db_path, source)
        ):
            raise DatabaseSafetyError(
                f"Workspace database {workspace_db_path} aliases configured input file {source}."
            )


def detect_sidecars(db_path: Path) -> list[Path]:
    found: list[Path] = []
    for suffix in ("-wal", "-shm", "-journal"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.exists():
            found.append(candidate)
    return found


def validate_sqlite_file(db_path: Path, *, allow_sidecars: bool = False) -> None:
    if not db_path.exists():
        raise DatabaseSafetyError(f"Source database does not exist: {db_path}")
    if db_path.is_symlink() or not db_path.is_file():
        raise DatabaseSafetyError(f"Source database must be a regular file: {db_path}")
    with db_path.open("rb") as f:
        header = f.read(16)
    if header != SQLITE_HEADER:
        raise DatabaseSafetyError(f"Invalid SQLite header in {db_path}")
    if not allow_sidecars:
        sidecars = detect_sidecars(db_path)
        if sidecars:
            names = ", ".join(p.name for p in sidecars)
            raise DatabaseSafetyError(
                f"Active SQLite sidecars detected next to {db_path.name} ({names}). "
                f"Use a clean, checkpointed Kyouka snapshot."
            )


def _sqlite_ro_uri(path: Path) -> str:
    posix = path.resolve().as_posix()
    encoded = quote(posix, safe="/:")
    return f"file:{encoded}?mode=ro&immutable=1"


@contextmanager
def open_readonly_sqlite(
    db_path: Path,
    *,
    copy_snapshot: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Open a game SQLite DB strictly read-only with immutable mode."""
    validate_sqlite_file(db_path, allow_sidecars=copy_snapshot)
    if copy_snapshot:
        for sidecar in detect_sidecars(db_path):
            # A zero-length regular WAL file contains no frames (kept for legacy compatibility).
            # Refuse non-empty -wal, any -journal/-shm, symlinks, or non-regular sidecars.
            if (
                sidecar.is_symlink()
                or not sidecar.is_file()
                or not sidecar.name.endswith("-wal")
                or sidecar.stat().st_size > 0
            ):
                raise DatabaseSafetyError(
                    f"Active SQLite sidecar detected next to {db_path.name} ({sidecar.name}). "
                    f"Use a closed, checkpointed snapshot without active sidecars."
                )
    tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    target = db_path
    try:
        if copy_snapshot:
            tmp_dir = tempfile.TemporaryDirectory(prefix="mimi_snap_")
            target = Path(tmp_dir.name) / db_path.name
            shutil.copy2(db_path, target)
        conn = sqlite3.connect(_sqlite_ro_uri(target), uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA trusted_schema = OFF;")
        try:
            yield conn
        finally:
            conn.close()
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()


def load_kyouka_provenance(db_path: Path) -> tuple[str, dict[str, Any]]:
    """Read adjacent Kyouka .meta.json and cdb_master_provenance.json if present."""
    provenance: dict[str, Any] = {}
    game_version = ""
    meta_path = Path(f"{db_path}.meta.json")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            provenance["meta"] = meta
            game_version = str(meta.get("version", ""))
        except (OSError, json.JSONDecodeError):
            pass
    prov_path = db_path.parent / "cdb_master_provenance.json"
    if prov_path.is_file():
        try:
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
            provenance["cdb_provenance_summary"] = {
                "truth_version": prov.get("truth_version", ""),
                "application_version": prov.get("application_version", ""),
                "provider": prov.get("provider", ""),
                "derived_db_sha256": prov.get("derived_db_sha256", ""),
                "resolved_table_count": len(prov.get("resolved_tables", {})),
            }
            if not game_version:
                game_version = str(prov.get("truth_version", ""))
        except (OSError, json.JSONDecodeError):
            pass
    return game_version, provenance


def load_full_kyouka_provenance(db_path: Path) -> dict[str, Any]:
    """Read full adjacent cdb_master_provenance.json and optional .meta.json with parse diagnostics."""
    prov_path = db_path.parent / "cdb_master_provenance.json"
    meta_path = Path(f"{db_path}.meta.json")
    result: dict[str, Any] = {
        "provenance_path": prov_path,
        "provenance": None,
        "provenance_error": "",
        "meta_path": meta_path,
        "meta": None,
        "meta_error": "",
    }
    if prov_path.is_file():
        try:
            parsed = json.loads(prov_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                result["provenance"] = parsed
            else:
                result["provenance_error"] = f"Expected JSON object in {prov_path.name}"
        except (OSError, json.JSONDecodeError) as exc:
            result["provenance_error"] = f"Failed to read {prov_path.name}: {exc}"
    if meta_path.is_file():
        try:
            parsed_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(parsed_meta, dict):
                result["meta"] = parsed_meta
            else:
                result["meta_error"] = f"Expected JSON object in {meta_path.name}"
        except (OSError, json.JSONDecodeError) as exc:
            result["meta_error"] = f"Failed to read {meta_path.name}: {exc}"
    return result
