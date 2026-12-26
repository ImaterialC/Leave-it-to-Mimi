"""Read-only workspace snapshot inspection & v4 profile enforcement (zero WAL/DDL writes)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mimi.glossary.catalog import (
    CONTRACT_REVISION_V4,
    GLOSSARY_PROFILE_V4,
    SCHEMA_VERSION_V4,
)

_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")


class GlossaryProfileError(ValueError):
    """Raised when an unsupported glossary profile or legacy v2/v3 workspace snapshot is encountered."""


def validate_glossary_profile(profile: Any) -> str:
    """Validate that profile is the sole supported native v4 profile (zero v2/v3 fallback)."""
    if type(profile) is not str or profile != GLOSSARY_PROFILE_V4:
        raise GlossaryProfileError(
            f"Unsupported glossary_profile={profile!r} (only {GLOSSARY_PROFILE_V4!r} is supported; "
            "legacy v2/v3 monolith shims are retired)"
        )
    return profile


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshotInfo:
    snapshot_id: int
    db_sha256: str
    game_version: str
    profile: str
    glossary_sha256: str
    resolved_units_sha256: str
    contract_revision: int
    schema_version: int
    created_at: str
    preserved_optional_tables: tuple[str, ...] = ()
    preserved_optional_fields: tuple[tuple[str, str], ...] = ()


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _parse_snapshot_row(snap: Mapping[str, Any]) -> WorkspaceSnapshotInfo:
    snap_dict = dict(snap)
    sid = snap_dict.get("snapshot_id")
    try:
        prov = json.loads(snap_dict["provenance_json"], object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError, KeyError) as exc:
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={sid}) has unreadable provenance_json"
        ) from exc
    if not isinstance(prov, dict):
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={sid}) has non-object provenance_json"
        )
    v4_meta = prov.get("glossary_v4")
    if not isinstance(v4_meta, dict):
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={sid}) was created under a legacy v2/v3 profile. "
            "Run `mimi reset --scope db` followed by `mimi auto-sync` for a clean native Glossary v4 workspace."
        )
    snap_profile = validate_glossary_profile(v4_meta.get("profile"))
    tree_sha = v4_meta.get("tree_sha256")
    res_sha = v4_meta.get("resolved_units_sha256", "")
    crev = v4_meta.get("contract_revision")
    sver = v4_meta.get("schema_version")
    if (
        type(tree_sha) is not str
        or _SHA256_HEX_RE.fullmatch(tree_sha) is None
        or type(res_sha) is not str
        or (res_sha and _SHA256_HEX_RE.fullmatch(res_sha) is None)
        or type(crev) is not int
        or crev != CONTRACT_REVISION_V4
        or type(sver) is not int
        or sver != SCHEMA_VERSION_V4
    ):
        raise GlossaryProfileError(
            f"Workspace latest v4 snapshot (snapshot_id={sid}) has malformed glossary_v4 provenance"
        )
    opt_guard = prov.get("kyouka_optional_guard")
    raw_preserved = (
        opt_guard.get("preserved_optional_tables", ())
        if isinstance(opt_guard, dict)
        else ()
    )
    preserved_tables = (
        tuple(sorted({str(t).strip() for t in raw_preserved if isinstance(t, str) and t.strip()}))
        if isinstance(raw_preserved, (list, tuple))
        else ()
    )
    raw_preserved_fields = (
        opt_guard.get("preserved_optional_fields", {})
        if isinstance(opt_guard, dict)
        else {}
    )
    preserved_field_pairs: set[tuple[str, str]] = set()
    if isinstance(raw_preserved_fields, dict):
        for tbl, flds in raw_preserved_fields.items():
            if not isinstance(tbl, str) or not tbl.strip() or not isinstance(flds, (list, tuple)):
                continue
            tbl_clean = tbl.strip()
            for fld in flds:
                if isinstance(fld, str) and fld.strip():
                    preserved_field_pairs.add((tbl_clean, fld.strip()))
    preserved_fields = tuple(sorted(preserved_field_pairs))
    return WorkspaceSnapshotInfo(
        snapshot_id=int(snap_dict["snapshot_id"]),
        db_sha256=str(snap_dict["db_sha256"]),
        game_version=str(snap_dict.get("game_version") or ""),
        profile=snap_profile,
        glossary_sha256=tree_sha,
        resolved_units_sha256=res_sha,
        contract_revision=crev,
        schema_version=sver,
        created_at=str(snap_dict["created_at"]),
        preserved_optional_tables=preserved_tables,
        preserved_optional_fields=preserved_fields,
    )


@contextmanager
def open_workspace_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open an existing workspace SQLite database strictly read-only (zero WAL/DDL/writes)."""
    has_active_sidecar = any(
        Path(f"{db_path}{suffix}").exists() and Path(f"{db_path}{suffix}").stat().st_size > 0
        for suffix in ("-wal", "-journal")
    )
    posix = Path(db_path).resolve().as_posix()
    encoded = quote(posix, safe="/:")
    uri = f"file:{encoded}?mode=ro" if has_active_sidecar else f"file:{encoded}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise GlossaryProfileError(f"Failed to inspect workspace database read-only ({db_path}): {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA trusted_schema = OFF;")
        from mimi.ops.isolation import ledger_available

        ledger_available(conn)
        yield conn
    finally:
        conn.close()


def inspect_workspace_snapshot_readonly(db_path: Path) -> WorkspaceSnapshotInfo | None:
    if not Path(db_path).is_file():
        return None
    try:
        with open_workspace_readonly(db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshots'"
            ).fetchone()
            if has_table is None:
                return None
            row = conn.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
            if row is None:
                return None
            return _parse_snapshot_row(dict(row))
    except sqlite3.Error as exc:
        raise GlossaryProfileError(f"Workspace database {db_path} has unreadable snapshots table: {exc}") from exc


def inspect_latest_workspace_snapshot(store: Any) -> WorkspaceSnapshotInfo | None:
    snap = store.latest_snapshot()
    return _parse_snapshot_row(snap) if snap is not None else None


def _validate_snapshot_info(
    info: WorkspaceSnapshotInfo | None,
    *,
    expected_profile: str = GLOSSARY_PROFILE_V4,
    operation: str,
    expected_glossary_sha256: str | None = None,
    require_snapshot: bool = False,
) -> WorkspaceSnapshotInfo | None:
    validated = validate_glossary_profile(expected_profile)
    if info is None:
        if require_snapshot:
            raise GlossaryProfileError(
                f"Operation {operation!r} requires an extracted Glossary v4 workspace snapshot "
                "(run `mimi auto-sync` first)"
            )
        return None
    if info.profile != validated:
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={info.snapshot_id}) has profile {info.profile!r}; "
            f"operation {operation!r} requires {validated!r}"
        )
    if expected_glossary_sha256 is not None and info.glossary_sha256 != expected_glossary_sha256:
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={info.snapshot_id}) is bound to glossary "
            f"sha256={info.glossary_sha256!r}, but loaded glossary has sha256={expected_glossary_sha256!r} "
            f"(re-run `mimi auto-sync` before {operation!r})"
        )
    return info


def require_workspace_snapshot_profile_readonly(
    db_path: Path,
    *,
    expected_profile: str = GLOSSARY_PROFILE_V4,
    operation: str,
    expected_glossary_sha256: str | None = None,
    require_snapshot: bool = False,
) -> WorkspaceSnapshotInfo | None:
    info = inspect_workspace_snapshot_readonly(db_path)
    return _validate_snapshot_info(
        info,
        expected_profile=expected_profile,
        operation=operation,
        expected_glossary_sha256=expected_glossary_sha256,
        require_snapshot=require_snapshot,
    )


def require_workspace_snapshot_profile(
    store: Any,
    *,
    expected_profile: str = GLOSSARY_PROFILE_V4,
    operation: str,
    expected_glossary_sha256: str | None = None,
    require_snapshot: bool = False,
) -> WorkspaceSnapshotInfo | None:
    info = inspect_latest_workspace_snapshot(store)
    return _validate_snapshot_info(
        info,
        expected_profile=expected_profile,
        operation=operation,
        expected_glossary_sha256=expected_glossary_sha256,
        require_snapshot=require_snapshot,
    )
