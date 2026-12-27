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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

SQLITE_HEADER = b"SQLite format 3\x00"
SUPPORTED_ADAPTER_SCHEMA_VERSIONS: tuple[int, ...] = (2, 3)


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


def _validate_source(db_path: Path, copy_snapshot: bool) -> None:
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


@contextmanager
def _snapshot_file(db_path: Path, copy_snapshot: bool) -> Iterator[Path]:
    _validate_source(db_path, copy_snapshot)
    with tempfile.TemporaryDirectory(prefix="mimi_snap_") as directory:
        target = Path(directory) / db_path.name
        shutil.copyfile(db_path, target)
        _validate_source(db_path, copy_snapshot)
        yield target


@contextmanager
def pinned_sqlite(db_path: Path, *, copy_snapshot: bool = False) -> Iterator[tuple[sqlite3.Connection, str]]:
    """Hash and query one private image. Retain the caller's sidecar policy."""
    with _snapshot_file(db_path, copy_snapshot) as target, _open_immutable(target) as conn:
        yield conn, sha256_file(target)


@contextmanager
def open_readonly_sqlite(
    db_path: Path,
    *,
    copy_snapshot: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Open a game SQLite DB strictly read-only with immutable mode."""
    if copy_snapshot:
        with _snapshot_file(db_path, True) as target, _open_immutable(target) as conn:
            yield conn
    else:
        with _open_immutable(db_path) as conn:
            yield conn


@contextmanager
def _open_immutable(db_path: Path) -> Iterator[sqlite3.Connection]:
    _validate_source(db_path, False)
    conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA trusted_schema = OFF;")
        yield conn
    finally:
        conn.close()


@dataclass(slots=True)
class KyoukaProvenanceReport:
    """Validated summary of adjacent Kyouka cdb_master_provenance.json (v2/v3)."""

    provenance_path: str
    present: bool
    adapter_schema_version: int | None = None
    adapter_contract_sha256: str = ""
    derived_db_sha256: str = ""
    hash_verified: bool = False
    truth_version: str = ""
    application_version: str = ""
    provider: str = ""
    table_count: int | None = None
    resolved_tables_count: int = 0
    optional_missing_tables: list[str] = field(default_factory=list)
    optional_table_issues: dict[str, dict[str, str]] = field(default_factory=dict)
    skipped_optional_tables: dict[str, dict[str, str]] = field(default_factory=dict)
    is_partial: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "truth_version": self.truth_version,
            "application_version": self.application_version,
            "provider": self.provider,
            "adapter_schema_version": self.adapter_schema_version,
            "adapter_contract_sha256": self.adapter_contract_sha256,
            "derived_db_sha256": self.derived_db_sha256,
            "hash_verified": self.hash_verified,
            "table_count": self.table_count,
            "resolved_table_count": self.resolved_tables_count,
            "optional_missing_tables": list(self.optional_missing_tables),
            "optional_table_issues": dict(self.optional_table_issues),
            "partial_build": self.is_partial,
        }


def _normalize_optional_issue(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict):
        return {
            "stage": str(raw.get("stage") or "unknown"),
            "reason": str(raw.get("reason") or "optional_skipped"),
        }
    return {
        "stage": "unknown",
        "reason": str(raw or "optional_skipped"),
    }


def inspect_kyouka_provenance(
    db_path: Path,
    *,
    actual_sha256: str | None = None,
) -> KyoukaProvenanceReport:
    """Inspect and validate Kyouka cdb_master_provenance.json (v2/v3).

    - Fails closed (DatabaseSafetyError) if the provenance sidecar exists and is corrupt,
      has an unsupported adapter_schema_version (< 2), malformed optional-table metadata,
      or disagrees with the on-disk derived DB SHA-256.
    - Uses permissive warning fallback ONLY when cdb_master_provenance.json is absent
      (synthetic fixtures or legacy snapshots).
    """
    bundle = load_full_kyouka_provenance(db_path)
    prov_path: Path = bundle["provenance_path"]
    prov = bundle["provenance"]
    meta = bundle["meta"]
    warnings: list[str] = []

    if bundle["provenance_error"]:
        raise DatabaseSafetyError(f"Invalid Kyouka provenance sidecar: {bundle['provenance_error']}")

    if prov is None:
        warnings.append(
            f"Kyouka provenance sidecar absent ({prov_path.name}); using permissive fallback."
        )
        return KyoukaProvenanceReport(
            provenance_path=str(prov_path),
            present=False,
            warnings=warnings,
        )

    actual_sha = (actual_sha256 or sha256_file(db_path)).strip().lower()
    prov_sha = str(prov.get("derived_db_sha256") or "").strip().lower()
    if not prov_sha or prov_sha != actual_sha:
        raise DatabaseSafetyError(
            f"Derived DB SHA-256 mismatch against {prov_path.name}: "
            f"on-disk={actual_sha}, provenance={prov_sha or '<missing>'}."
        )

    raw_ver = prov.get("adapter_schema_version")
    adapter_ver: int | None = None
    if raw_ver is not None:
        if isinstance(raw_ver, bool) or not isinstance(raw_ver, int):
            raise DatabaseSafetyError(
                f"Invalid adapter_schema_version in {prov_path.name}: {raw_ver!r}"
            )
        adapter_ver = int(raw_ver)
        if adapter_ver < min(SUPPORTED_ADAPTER_SCHEMA_VERSIONS):
            raise DatabaseSafetyError(
                f"Unsupported Kyouka adapter_schema_version={adapter_ver} in {prov_path.name}; "
                f"expected one of {SUPPORTED_ADAPTER_SCHEMA_VERSIONS}."
            )
        if adapter_ver > max(SUPPORTED_ADAPTER_SCHEMA_VERSIONS):
            warnings.append(
                f"Kyouka adapter_schema_version={adapter_ver} is newer than tested versions "
                f"{SUPPORTED_ADAPTER_SCHEMA_VERSIONS}; proceeding cautiously."
            )

    raw_missing = prov.get("optional_missing_tables", [])
    if not isinstance(raw_missing, list) or not all(isinstance(x, str) for x in raw_missing):
        raise DatabaseSafetyError(
            f"Invalid optional_missing_tables in {prov_path.name}: expected list of table names."
        )
    opt_missing = sorted({x.strip() for x in raw_missing if x.strip()})

    raw_issues = prov.get("optional_table_issues", {})
    if not isinstance(raw_issues, dict):
        raise DatabaseSafetyError(
            f"Invalid optional_table_issues in {prov_path.name}: expected JSON object."
        )
    opt_issues: dict[str, dict[str, str]] = {
        str(k).strip(): _normalize_optional_issue(v)
        for k, v in sorted(raw_issues.items())
        if str(k).strip()
    }

    skipped: dict[str, dict[str, str]] = {
        tbl: {"stage": "anchor_resolution", "reason": "optional_missing"}
        for tbl in opt_missing
    }
    skipped.update(opt_issues)

    resolved_tables = prov.get("resolved_tables")
    resolved_count = len(resolved_tables) if isinstance(resolved_tables, dict) else 0
    raw_tcount = prov.get("table_count")
    table_count = int(raw_tcount) if isinstance(raw_tcount, int) and not isinstance(raw_tcount, bool) else None

    if bundle["meta_error"]:
        warnings.append(f"Advisory metadata sidecar error: {bundle['meta_error']}")
    elif isinstance(meta, dict) and "sha256" in meta:
        meta_sha = str(meta.get("sha256") or "").strip().lower()
        if meta_sha and meta_sha != actual_sha:
            raise DatabaseSafetyError(
                f"Advisory {bundle['meta_path'].name} sha256 ({meta_sha}) disagrees with "
                f"on-disk {db_path.name} ({actual_sha})."
            )

    return KyoukaProvenanceReport(
        provenance_path=str(prov_path),
        present=True,
        adapter_schema_version=adapter_ver,
        adapter_contract_sha256=str(prov.get("adapter_contract_sha256") or "").strip(),
        derived_db_sha256=prov_sha,
        hash_verified=True,
        truth_version=str(prov.get("truth_version") or "").strip(),
        application_version=str(prov.get("application_version") or "").strip(),
        provider=str(prov.get("provider") or "").strip(),
        table_count=table_count,
        resolved_tables_count=resolved_count,
        optional_missing_tables=opt_missing,
        optional_table_issues=opt_issues,
        skipped_optional_tables=skipped,
        is_partial=bool(skipped),
        warnings=warnings,
    )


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
            if isinstance(prov, dict):
                raw_missing = prov.get("optional_missing_tables")
                raw_issues = prov.get("optional_table_issues")
                opt_missing = (
                    sorted(str(x) for x in raw_missing if isinstance(x, str))
                    if isinstance(raw_missing, list)
                    else []
                )
                opt_issues = dict(raw_issues) if isinstance(raw_issues, dict) else {}
                provenance["cdb_provenance_summary"] = {
                    "truth_version": prov.get("truth_version", ""),
                    "application_version": prov.get("application_version", ""),
                    "provider": prov.get("provider", ""),
                    "adapter_schema_version": prov.get("adapter_schema_version"),
                    "adapter_contract_sha256": prov.get("adapter_contract_sha256", ""),
                    "derived_db_sha256": prov.get("derived_db_sha256", ""),
                    "resolved_table_count": len(prov.get("resolved_tables", {})),
                    "optional_missing_tables": opt_missing,
                    "optional_table_issues": opt_issues,
                    "partial_build": bool(opt_missing or opt_issues),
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
