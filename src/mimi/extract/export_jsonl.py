"""Deterministic Kyouka-compatible JSONL snapshot exporter (RFC-0001 §3.2, Stage 2)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

from mimi.config import reject_link_components, write_atomic_text
from mimi.exit_codes import CliUsageError
from mimi.state.db import STATE_SIDECAR_SUFFIXES


def _normalize_path_key(path: Path) -> set[str]:
    """Return normalized case-folded path strings (abspath and resolved) for comparison."""
    keys: set[str] = set()
    abs_str = os.path.abspath(os.fspath(path))
    keys.add(os.path.normcase(abs_str))
    try:
        resolved_str = os.fspath(path.resolve(strict=False))
        keys.add(os.path.normcase(resolved_str))
    except OSError:
        pass
    return keys


def _collect_protected_state_db_keys(
    conn: sqlite3.Connection,
    protected_db_path: Path | None,
) -> set[str]:
    db_paths: list[Path] = []
    if protected_db_path is not None:
        db_paths.append(Path(protected_db_path))

    for _seq, _name, raw_file in conn.execute("PRAGMA database_list;").fetchall():
        if raw_file:
            db_paths.append(Path(str(raw_file)))

    protected_keys: set[str] = set()
    for base_path in db_paths:
        protected_keys.update(_normalize_path_key(base_path))
        base_str = os.fspath(base_path)
        for suffix in STATE_SIDECAR_SUFFIXES:
            protected_keys.update(_normalize_path_key(Path(f"{base_str}{suffix}")))
    return protected_keys


def ensure_safe_export_destination(
    conn: sqlite3.Connection,
    output_path: Path,
    *,
    protected_db_path: Path | None = None,
) -> Path:
    """Reject export destinations that target an open State DB, its sidecars, or a directory."""
    safe_out = reject_link_components(output_path)

    if safe_out.exists():
        st = safe_out.lstat()
        if not stat.S_ISREG(st.st_mode):
            raise CliUsageError(
                f"Export output path is not a regular file: {safe_out}",
                error_code="EXPORT_NOT_REGULAR_FILE",
                detail={"output_path": str(safe_out)},
            )

    protected_keys = _collect_protected_state_db_keys(conn, protected_db_path)
    out_keys = _normalize_path_key(safe_out)
    if out_keys & protected_keys:
        raise CliUsageError(
            f"Refusing to overwrite State DB or SQLite sidecar with JSONL export: {safe_out}",
            error_code="EXPORT_OVERWRITES_STATE_DB",
            detail={"output_path": str(safe_out)},
        )
    return safe_out


def _resolve_complete_snapshot_id(
    conn: sqlite3.Connection,
    snapshot_id: int | None,
) -> int:
    if snapshot_id is not None:
        row = conn.execute(
            "SELECT snapshot_id, status FROM master_snapshots WHERE snapshot_id = ?;",
            (snapshot_id,),
        ).fetchone()
        if row is None:
            raise CliUsageError(
                f"Snapshot {snapshot_id} does not exist.",
                error_code="SNAPSHOT_NOT_FOUND",
                detail={"snapshot_id": snapshot_id},
            )
        if str(row[1]) != "COMPLETE":
            raise CliUsageError(
                f"Snapshot {snapshot_id} has status `{row[1]}`; only COMPLETE snapshots "
                "may be exported.",
                error_code="SNAPSHOT_NOT_COMPLETE",
                detail={"snapshot_id": snapshot_id, "status": str(row[1])},
            )
        return int(row[0])

    row = conn.execute(
        "SELECT snapshot_id FROM master_snapshots "
        "WHERE status = 'COMPLETE' ORDER BY snapshot_id DESC LIMIT 1;"
    ).fetchone()
    if row is None:
        raise CliUsageError(
            "No COMPLETE snapshot exists in State DB (run `mimi ingest` first).",
            error_code="NO_COMPLETE_SNAPSHOT",
        )
    return int(row[0])


def export_snapshot_jsonl(
    conn: sqlite3.Connection,
    output_path: str | Path,
    *,
    snapshot_id: int | None = None,
    protected_db_path: Path | None = None,
) -> dict[str, Any]:
    """Export all entries from a COMPLETE snapshot into an atomically written UTF-8 JSONL file."""
    safe_out = ensure_safe_export_destination(
        conn,
        Path(output_path),
        protected_db_path=protected_db_path,
    )
    target_snapshot_id = _resolve_complete_snapshot_id(conn, snapshot_id)

    rows = conn.execute(
        """
        SELECT
            e.entry_id,
            e.source_table,
            e.record_key,
            e.field_path,
            se.raw_text,
            sv.key_text,
            sv.source_sha256,
            sv.placeholder_sig,
            sv.tag_sig,
            e.presence,
            e.compile_policy,
            se.routing_scope,
            se.context_sha256,
            se.context_json,
            ew.workflow_state,
            ew.selected_revision_id,
            r.target_text
        FROM snapshot_entries AS se
        JOIN entries AS e
            ON e.entry_id = se.entry_id
        JOIN source_versions AS sv
            ON sv.source_version_id = se.source_version_id
           AND sv.entry_id = se.entry_id
        LEFT JOIN entry_work AS ew
            ON ew.entry_id = se.entry_id
           AND ew.source_version_id = se.source_version_id
        LEFT JOIN revisions AS r
            ON r.revision_id = ew.selected_revision_id
           AND r.entry_id = ew.entry_id
           AND r.source_version_id = ew.source_version_id
        WHERE se.snapshot_id = ?
        ORDER BY e.source_table ASC, e.record_key ASC, e.field_path ASC;
        """,
        (target_snapshot_id,),
    ).fetchall()

    lines: list[str] = []
    for row in rows:
        record = {
            "snapshot_id": target_snapshot_id,
            "entry_id": row[0],
            "source_table": row[1],
            "record_key": row[2],
            "field_path": row[3],
            "raw_text": row[4],
            "key_text": row[5],
            "source_sha256": row[6],
            "placeholder_sig": json.loads(row[7]),
            "tag_sig": json.loads(row[8]),
            "presence": row[9],
            "compile_policy": row[10],
            "routing_scope": row[11],
            "context_sha256": row[12],
            "context": json.loads(row[13]),
            "workflow_state": row[14],
            "selected_revision_id": row[15],
            "target_text": row[16],
        }
        lines.append(json.dumps(record, sort_keys=True, ensure_ascii=False))

    content = ("\n".join(lines) + "\n") if lines else ""
    write_atomic_text(safe_out, content, encoding="utf-8", newline="\n")

    return {
        "snapshot_id": target_snapshot_id,
        "record_count": len(lines),
        "output_path": str(safe_out.resolve()),
    }
