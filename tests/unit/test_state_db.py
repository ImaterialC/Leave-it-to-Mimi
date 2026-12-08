"""Tests for State DB foundation, Windows-safe quarantine, and config guards (ADR-0001)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mimi.config import ensure_within_root, load_json_config, write_atomic_text
from mimi.exit_codes import (
    CorruptConfigError,
    CorruptStateDBError,
    ExitCode,
    PathSafetyError,
    StateDBBusyError,
    StateDBMissingError,
)
from mimi.state.db import init_state_db, open_state_db

EXPECTED_FOUNDATION_TABLES = {
    "schema_meta",
    "master_snapshots",
    "snapshot_tables",
    "entries",
    "source_versions",
    "state_events",
}


def test_init_and_open_state_db_foundation_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "mimi_state.sqlite3"
    info = init_state_db(db_path)
    assert info["created"] is True
    assert info["journal_mode"] == "wal"
    assert info["foreign_keys"] is True
    assert info["schema_version"] == "0001"

    conn = open_state_db(db_path, full_integrity_check=True)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        }
        assert tables == EXPECTED_FOUNDATION_TABLES

        # Partial unique index allows FAILED/PREPARING retries with same run_hash
        # while enforcing uniqueness once COMPLETE.
        conn.execute(
            "INSERT INTO master_snapshots"
            "(status, db_sha256, schema_fingerprint, adapter_profile, run_hash, created_at) "
            "VALUES ('FAILED', 'a', 'b', 'derived-v1', 'run_1', '2026-12-08T00:00:00Z');"
        )
        conn.execute(
            "INSERT INTO master_snapshots"
            "(status, db_sha256, schema_fingerprint, adapter_profile, run_hash, created_at) "
            "VALUES ('COMPLETE', 'a', 'b', 'derived-v1', 'run_1', '2026-12-08T00:00:01Z');"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO master_snapshots"
                "(status, db_sha256, schema_fingerprint, adapter_profile, run_hash, created_at) "
                "VALUES ('COMPLETE', 'a', 'b', 'derived-v1', 'run_1', '2026-12-08T00:00:02Z');"
            )
    finally:
        conn.close()


def test_open_state_db_fails_closed_when_missing(tmp_path: Path) -> None:
    missing = tmp_path / "state" / "does_not_exist.sqlite3"
    with pytest.raises(StateDBMissingError) as exc_info:
        open_state_db(missing)

    assert exc_info.value.exit_code == ExitCode.CLI_USAGE_ERROR
    assert not missing.exists()


def test_corrupt_state_db_quarantines_main_and_wal_sidecars_colon_free(tmp_path: Path) -> None:
    db_path = tmp_path / "mimi_state.sqlite3"
    db_path.write_bytes(b"corrupted non-sqlite payload")
    wal_path = Path(f"{db_path}-wal")
    shm_path = Path(f"{db_path}-shm")
    wal_path.write_bytes(b"stale wal bytes")
    shm_path.write_bytes(b"stale shm bytes")

    with pytest.raises(CorruptStateDBError) as exc_info:
        open_state_db(db_path)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert not db_path.exists()
    assert not wal_path.exists()
    assert not shm_path.exists()

    quarantined = [Path(p) for p in exc_info.value.detail["quarantined_files"]]
    assert len(quarantined) == 3
    for q_path in quarantined:
        assert q_path.exists()
        assert ":" not in q_path.name
        assert ".corrupt." in q_path.name
        assert q_path.name.endswith(".bak")


def test_valid_db_with_corrupt_wal_sidecar_quarantines_full_set(tmp_path: Path) -> None:
    db_path = tmp_path / "mimi_state.sqlite3"
    init_state_db(db_path)
    wal_path = Path(f"{db_path}-wal")
    shm_path = Path(f"{db_path}-shm")
    wal_path.write_bytes(b"BAD_WAL_HEADER" + b"\x00" * 40)
    shm_path.write_bytes(b"stale shm")

    with pytest.raises(CorruptStateDBError) as exc_info:
        open_state_db(db_path)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert not db_path.exists()
    assert not wal_path.exists()
    assert not shm_path.exists()
    assert len(exc_info.value.detail["quarantined_files"]) == 3


def test_corrupt_btree_after_valid_header_closes_handle_and_quarantines(tmp_path: Path) -> None:
    db_path = tmp_path / "mimi_state.sqlite3"
    init_state_db(db_path)
    raw = bytearray(db_path.read_bytes())
    # Corrupt B-tree page payload while preserving the 16-byte SQLite magic header
    raw[100:256] = b"\xff" * 156
    db_path.write_bytes(bytes(raw))

    with pytest.raises(CorruptStateDBError) as exc_info:
        open_state_db(db_path)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert not db_path.exists()
    quarantined = [Path(p) for p in exc_info.value.detail["quarantined_files"]]
    assert len(quarantined) >= 1
    assert all(p.exists() and ":" not in p.name for p in quarantined)


def test_state_db_busy_raises_exit_8_without_quarantine(tmp_path: Path) -> None:
    db_path = tmp_path / "mimi_state.sqlite3"
    init_state_db(db_path)

    locker = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        locker.execute("BEGIN IMMEDIATE;")
        with pytest.raises(StateDBBusyError) as exc_info:
            init_state_db(db_path, busy_timeout_ms=50)
        assert exc_info.value.exit_code == ExitCode.STATE_DB_BUSY
        assert db_path.exists()
    finally:
        locker.execute("ROLLBACK;")
        locker.close()


def test_corrupt_tracked_config_copies_without_mutating_source(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text("{broken json", encoding="utf-8")
    q_dir = tmp_path / "workspace" / "quarantine"

    with pytest.raises(CorruptConfigError) as exc_info:
        load_json_config(cfg, quarantine_dir=q_dir, in_place_quarantine=False)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    # Tracked config remains untouched in-place; copy lives in quarantine dir
    assert cfg.exists()
    quarantined = Path(exc_info.value.detail["quarantined_path"])
    assert quarantined.exists()
    assert quarantined.parent == q_dir
    assert ":" not in quarantined.name


def test_atomic_write_and_path_containment(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "out.txt"
    write_atomic_text(target, "line1\nline2\n")
    assert target.read_text(encoding="utf-8") == "line1\nline2\n"

    assert ensure_within_root(target, tmp_path) == target.resolve()
    with pytest.raises(PathSafetyError):
        ensure_within_root(tmp_path.parent / "escape.txt", tmp_path)
