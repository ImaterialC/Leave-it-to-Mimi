"""Tests for State DB migrations (0001..0003), quarantine, and config guards (ADR-0001)."""

from __future__ import annotations

import importlib.resources
import os
import sqlite3
from pathlib import Path

import pytest

from mimi.config import ensure_within_root, load_json_config, write_atomic_text
from mimi.exit_codes import (
    CliUsageError,
    CorruptConfigError,
    CorruptStateDBError,
    ExitCode,
    PathSafetyError,
    StateDBBusyError,
    StateDBMissingError,
)
from mimi.state.db import LATEST_SCHEMA_VERSION, init_state_db, open_state_db, quarantine_state_db

EXPECTED_STAGE3_TABLES = {
    "schema_meta",
    "schema_migrations",
    "ingest_leases",
    "master_snapshots",
    "snapshot_tables",
    "entries",
    "source_versions",
    "state_events",
    "units",
    "snapshot_entries",
    "revisions",
    "entry_work",
    "entry_unit_links",
    "external_files",
    "external_keys",
    "external_regex_rules",
    "collision_reports",
    "collision_items",
    "seed_runs",
    "batches",
    "batch_items",
    "review_events",
    "global_key_overrides",
    "compile_runs",
    "compile_items",
}


def test_init_and_open_state_db_stage3_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "mimi_state.sqlite3"
    info = init_state_db(db_path)
    assert info["created"] is True
    assert info["journal_mode"] == "wal"
    assert info["foreign_keys"] is True
    assert info["schema_version"] == LATEST_SCHEMA_VERSION
    assert info["migrations_applied"] == ["0001", "0002", "0003", "0004", "0005"]

    conn = open_state_db(db_path, full_integrity_check=True, require_latest_schema=True)
    try:
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        }
        assert tables == EXPECTED_STAGE3_TABLES

        applied = [
            row[0]
            for row in conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version ASC;"
            ).fetchall()
        ]
        assert applied == ["0001", "0002", "0003", "0004", "0005"]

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


def test_entry_unit_links_enforces_snapshot_entries_composite_fk(tmp_path: Path) -> None:
    """PR #6 P2-1: entry_unit_links must reject (snapshot_id, entry_id) absent from snapshot."""
    db_path = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(db_path)

    conn = open_state_db(db_path, require_latest_schema=True)
    try:
        conn.execute(
            "INSERT INTO master_snapshots("
            "snapshot_id, status, db_sha256, schema_fingerprint, adapter_profile, "
            "run_hash, created_at"
            ") VALUES (1, 'COMPLETE', 'a', 'fa', 'derived-v1', 'r1', '2026-12-08T00:00:00Z');"
        )
        conn.execute(
            "INSERT INTO master_snapshots("
            "snapshot_id, status, db_sha256, schema_fingerprint, adapter_profile, "
            "run_hash, created_at"
            ") VALUES (2, 'COMPLETE', 'b', 'fb', 'derived-v1', 'r2', '2026-12-08T00:01:00Z');"
        )
        conn.execute(
            "INSERT INTO units(unit_id, unit_name_jp, unit_name_en, folder_slug) "
            "VALUES (100101, 'UnitA', NULL, 'unit_100101');"
        )
        conn.execute(
            "INSERT INTO entries(entry_id, source_table, record_key, field_path) "
            "VALUES ('e1', 'unit_data', 'unit_id=100101', 'unit_name');"
        )
        conn.execute(
            "INSERT INTO source_versions("
            "source_version_id, entry_id, raw_text, key_text, source_sha256, "
            "placeholder_sig, tag_sig"
            ") VALUES (1, 'e1', 'x', 'x', 'h', '[]', '[]');"
        )
        conn.execute(
            "INSERT INTO snapshot_entries("
            "snapshot_id, entry_id, source_version_id, raw_text, routing_scope, "
            "context_sha256, context_json"
            ") VALUES (2, 'e1', 1, 'x', 'SINGLE_UNIT', 'ctx', '{}');"
        )

        conn.execute(
            "INSERT INTO entry_unit_links(snapshot_id, entry_id, unit_id, relation_type) "
            "VALUES (2, 'e1', 100101, 'unit_data');"
        )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO entry_unit_links(snapshot_id, entry_id, unit_id, relation_type) "
                "VALUES (1, 'e1', 100101, 'unit_data');"
            )
    finally:
        conn.close()


def test_full_integrity_check_detects_foreign_key_violation(tmp_path: Path) -> None:
    """PR #6 P2-1: Deliberate FK corruption passes B-tree integrity_check but fails fk_check."""
    db_path = tmp_path / "state" / "fk_corrupt.sqlite3"
    init_state_db(db_path)

    raw_conn = sqlite3.connect(str(db_path))
    try:
        raw_conn.execute("PRAGMA foreign_keys = OFF;")
        raw_conn.execute(
            "INSERT INTO entry_unit_links(snapshot_id, entry_id, unit_id, relation_type) "
            "VALUES (999, 'missing_entry', 999999, 'unit_data');"
        )
        raw_conn.commit()
        assert raw_conn.execute("PRAGMA integrity_check;").fetchall() == [("ok",)]
        assert len(raw_conn.execute("PRAGMA foreign_key_check;").fetchall()) > 0
    finally:
        raw_conn.close()

    with pytest.raises(CorruptStateDBError) as exc_info:
        open_state_db(db_path, full_integrity_check=True)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert "foreign_key_check" in str(exc_info.value)
    assert not db_path.exists()
    assert len(exc_info.value.detail["quarantined_files"]) >= 1


def test_upgrade_stage1_0001_and_stage2_0002_db_to_stage3_0004(tmp_path: Path) -> None:
    mig_pkg = importlib.resources.files("mimi.state.migrations")
    sql_0001 = mig_pkg.joinpath("0001_init.sql").read_text(encoding="utf-8")
    sql_0002 = mig_pkg.joinpath("0002_workflow.sql").read_text(encoding="utf-8")

    # 1. Upgrade 0001 -> 0002 -> 0003 -> 0004
    db_0001 = tmp_path / "state" / "legacy_0001.sqlite3"
    db_0001.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_0001))
    try:
        conn.executescript(sql_0001)
        conn.execute("INSERT INTO schema_meta(key, value) VALUES ('schema_version', '0001');")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(CliUsageError) as outdated_exc:
        open_state_db(db_0001, require_latest_schema=True)
    assert outdated_exc.value.exit_code == ExitCode.CLI_USAGE_ERROR
    assert outdated_exc.value.error_code == "STATE_DB_MIGRATION_REQUIRED"

    upgraded1 = init_state_db(db_0001)
    assert upgraded1["created"] is False
    assert upgraded1["schema_version"] == "0005"
    assert upgraded1["migrations_applied"] == ["0002", "0003", "0004", "0005"]

    conn_check = open_state_db(db_0001, full_integrity_check=True, require_latest_schema=True)
    try:
        assert conn_check.execute("PRAGMA foreign_key_check;").fetchall() == []
        applied = [
            r[0]
            for r in conn_check.execute(
                "SELECT version FROM schema_migrations ORDER BY version ASC;"
            ).fetchall()
        ]
        assert applied == ["0001", "0002", "0003", "0004", "0005"]
    finally:
        conn_check.close()

    # 3. Upgrade a database already at 0003 with the new additive migration only.
    db_0003 = tmp_path / "state" / "legacy_0003.sqlite3"
    conn3 = sqlite3.connect(str(db_0003))
    try:
        for version, migration in (("0001", sql_0001), ("0002", sql_0002)):
            conn3.executescript(migration)
            if version == "0001":
                conn3.execute(
                    "CREATE TABLE schema_migrations("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL);"
                )
            conn3.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?);",
                (version, "2026-12-08T00:00:00Z"),
            )
        sql_0003 = mig_pkg.joinpath("0003_xuat_collision.sql").read_text(encoding="utf-8")
        conn3.executescript(sql_0003)
        conn3.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES ('0003', ?);",
            ("2026-12-08T00:00:00Z",),
        )
        conn3.execute("INSERT INTO schema_meta(key, value) VALUES ('schema_version', '0003');")
        conn3.commit()
    finally:
        conn3.close()

    upgraded3 = init_state_db(db_0003)
    assert upgraded3["schema_version"] == "0005"
    assert upgraded3["migrations_applied"] == ["0004", "0005"]
    conn_check3 = open_state_db(db_0003, full_integrity_check=True, require_latest_schema=True)
    try:
        assert conn_check3.execute("PRAGMA foreign_key_check;").fetchall() == []
        columns = {
            row[1] for row in conn_check3.execute("PRAGMA table_info(external_keys);").fetchall()
        }
        assert "has_encoding_hazard" in columns
    finally:
        conn_check3.close()

    # 2. Upgrade 0002 -> 0003 -> 0004
    db_0002 = tmp_path / "state" / "legacy_0002.sqlite3"
    conn2 = sqlite3.connect(str(db_0002))
    try:
        conn2.executescript(sql_0001)
        conn2.executescript(sql_0002)
        conn2.execute(
            "INSERT INTO schema_migrations(version, applied_at) "
            "VALUES ('0001', '2026-12-08T00:00:00Z'), ('0002', '2026-12-08T00:00:00Z');"
        )
        conn2.execute("INSERT INTO schema_meta(key, value) VALUES ('schema_version', '0002');")
        conn2.commit()
    finally:
        conn2.close()

    with pytest.raises(CliUsageError) as outdated2:
        open_state_db(db_0002, require_latest_schema=True)
    assert outdated2.value.error_code == "STATE_DB_MIGRATION_REQUIRED"

    upgraded2 = init_state_db(db_0002)
    assert upgraded2["schema_version"] == "0005"
    assert upgraded2["migrations_applied"] == ["0003", "0004", "0005"]

    # Verify composite UNIQUE(root_kind, rel_path) and ON DELETE CASCADE on external_regex_rules
    conn_u2 = open_state_db(db_0002, full_integrity_check=True, require_latest_schema=True)
    try:
        assert conn_u2.execute("PRAGMA foreign_key_check;").fetchall() == []
        conn_u2.execute(
            "INSERT INTO external_files(root_kind, rel_path, file_sha256, line_count, indexed_at) "
            "VALUES ('root_a', 'shared.txt', 'aaa', 1, '2026-12-10T00:00:00Z'), "
            "('root_b', 'shared.txt', 'bbb', 1, '2026-12-10T00:00:00Z');"
        )
        fid = int(
            conn_u2.execute(
                "SELECT file_id FROM external_files WHERE root_kind = 'root_a';"
            ).fetchone()[0]
        )
        conn_u2.execute(
            "INSERT INTO external_regex_rules("
            "file_id, line_no, rule_kind, raw_key, decoded_key, decoded_value, managed_status"
            ") VALUES (?, 1, 'REGEX', 'r:^a$', 'r:^a$', 'b', 'UNMANAGED');",
            (fid,),
        )
        conn_u2.execute("DELETE FROM external_files WHERE file_id = ?;", (fid,))
        assert conn_u2.execute("SELECT COUNT(*) FROM external_regex_rules;").fetchone() == (0,)
        assert conn_u2.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn_u2.close()


def test_upgrade_exact_0004_to_0005_is_additive_and_fk_clean(tmp_path: Path) -> None:
    migrations = importlib.resources.files("mimi.state.migrations")
    path = tmp_path / "exact_0004.sqlite3"
    conn = sqlite3.connect(path)
    try:
        for version in ("0001", "0002", "0003", "0004"):
            sql_path = next(p for p in migrations.iterdir() if p.name.startswith(version))
            conn.executescript(sql_path.read_text(encoding="utf-8"))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations("
            "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO schema_migrations(version,applied_at) VALUES(?,?)",
            [(version, "2026-12-11T00:00:00Z") for version in ("0001", "0002", "0003", "0004")],
        )
        conn.execute("INSERT INTO schema_meta(key,value) VALUES('schema_version','0004')")
        conn.commit()
    finally:
        conn.close()

    result = init_state_db(path)
    assert result["schema_version"] == "0005"
    assert result["migrations_applied"] == ["0005"]
    checked = open_state_db(path, full_integrity_check=True, require_latest_schema=True)
    try:
        assert checked.execute("PRAGMA foreign_key_check").fetchall() == []
        assert checked.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone() == ("0005",)
    finally:
        checked.close()


def test_v_compiled_requires_all_current_approval_pins_and_latest_ok_compile(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "state" / "vcompiled.sqlite3"
    init_state_db(db_path)
    conn = open_state_db(db_path, require_latest_schema=True)
    try:
        conn.execute(
            "INSERT INTO master_snapshots(snapshot_id,status,db_sha256,sc"
            "hema_fingerprint,adapter_profile,run_hash,created_at) VALUES"
            "(1,'COMPLETE','a','s','derived-v1','r','now')"
        )
        conn.execute(
            "INSERT INTO entries(entry_id,source_table,record_key,field_path) "
            "VALUES('e','tips','k','text')"
        )
        conn.execute(
            "INSERT INTO source_versions(source_version_id,entry_id,raw_t"
            "ext,key_text,source_sha256,placeholder_sig,tag_sig) VALUES(1"
            ",'e','k','k','h','[]','[]')"
        )
        conn.execute(
            "INSERT INTO snapshot_entries(snapshot_id,entry_id,source_ver"
            "sion_id,raw_text,routing_scope,context_sha256,context_json) "
            "VALUES(1,'e',1,'k','GLOBAL','ctx','{}')"
        )
        conn.execute(
            "INSERT INTO revisions(entry_id,source_version_id,target_text"
            ",origin,created_at,validator_verdict,validator_policy_sha256"
            ") VALUES('e',1,'en','HUMAN','now','PASS','policy')"
        )
        revision = conn.execute("SELECT revision_id FROM revisions").fetchone()[0]
        conn.execute(
            (
                "INSERT INTO entry_work(entry_id,source_version_id,workflow_s"
                "tate,selected_revision_id,context_sha256,reviewed_context_sh"
                "a256,approved_by,approved_at,updated_at) VALUES('e',1,'APPRO"
                "VED',?,'ctx','ctx','maintainer','now','now')"
            ),
            (revision,),
        )
        conn.execute(
            "INSERT INTO compile_runs(compile_id,snapshot_id,status,manif"
            "est_sha256,output_dir,summary_json,created_at) "
            "VALUES(1,1,'OK','m','out','{}','now')"
        )
        conn.execute(
            (
                "INSERT INTO compile_items(compile_id,entry_id,source_version"
                "_id,revision_id,context_sha256,output_path,key_text,en_text,"
                "emitted_en_sha256) VALUES(1,'e',1,?,'ctx','f','k','en','hash"
                "')"
            ),
            (revision,),
        )
        assert conn.execute("SELECT COUNT(*) FROM v_compiled").fetchone()[0] == 1
        conn.execute(
            "INSERT INTO compile_runs(compile_id,snapshot_id,status,summary_json,created_at) "
            "VALUES(2,1,'BLOCKED','{}','later')"
        )
        assert conn.execute("SELECT COUNT(*) FROM v_compiled").fetchone()[0] == 1
        conn.execute(
            "INSERT INTO revisions(entry_id,source_version_id,target_text"
            ",origin,created_at,validator_verdict,validator_policy_sha256"
            ") VALUES('e',1,'new','HUMAN','later','PASS','policy')"
        )
        new_revision = conn.execute("SELECT MAX(revision_id) FROM revisions").fetchone()[0]
        conn.execute(
            "UPDATE entry_work SET selected_revision_id=? WHERE entry_id='e'", (new_revision,)
        )
        assert conn.execute("SELECT COUNT(*) FROM v_compiled").fetchone()[0] == 0
        conn.execute(
            "UPDATE entry_work SET selected_revision_id=?,reviewed_context_sha256='stale'",
            (revision,),
        )
        assert conn.execute("SELECT COUNT(*) FROM v_compiled").fetchone()[0] == 0
    finally:
        conn.close()


def test_migration_0005_rejects_invalid_enums_and_retry_bounds(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "checks.sqlite3"
    init_state_db(db_path)
    conn = open_state_db(db_path, require_latest_schema=True)
    try:
        conn.execute(
            "INSERT INTO master_snapshots(snapshot_id,status,db_sha256,sc"
            "hema_fingerprint,adapter_profile,run_hash,created_at) VALUES"
            "(1,'COMPLETE','a','s','derived-v1','r','now')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO batches(snapshot_id,scope_key,category,status,pr"
                "ompt_sha256,manifest_path,retry_count,created_at,updated_at)"
                " VALUES(1,'GLOBAL','GENERAL','INVALID','h','p',0,'now','now'"
                ")"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO compile_runs(snapshot_id,status,created_at) VALUES(1,'OK','now')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO seed_runs(snapshot_id,tl_fingerprint_sha256,mode"
                ",created_at,summary_json) VALUES(1,'h','DRY_RUN','now','{}')"
            )
    finally:
        conn.close()


def test_open_state_db_fails_closed_when_missing(tmp_path: Path) -> None:
    missing = tmp_path / "state" / "does_not_exist.sqlite3"
    with pytest.raises(StateDBMissingError) as exc_info:
        open_state_db(missing)

    assert exc_info.value.exit_code == ExitCode.CLI_USAGE_ERROR
    assert not missing.exists()


@pytest.mark.parametrize(
    ("sidecar_name", "payload"),
    [
        ("-wal", b"\x37\x7f\x06\x82" + b"\x00" * 60),
        ("-wal", b"BAD_WAL_HEADER" + b"\x00" * 40),
        ("-shm", b"orphaned shm bytes"),
        ("-journal", b"orphaned journal bytes"),
    ],
)
def test_init_preserves_and_quarantines_orphaned_sidecars_when_main_missing(
    tmp_path: Path,
    sidecar_name: str,
    payload: bytes,
) -> None:
    db_path = tmp_path / "state" / "mimi_state.sqlite3"
    db_path.parent.mkdir(parents=True)
    orphan = Path(f"{db_path}{sidecar_name}")
    orphan.write_bytes(payload)

    with pytest.raises(CorruptStateDBError) as exc_info:
        init_state_db(db_path)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert exc_info.value.error_code == "ORPHANED_STATE_SIDECARS"
    assert not db_path.exists()
    assert not orphan.exists()

    quarantined = [Path(p) for p in exc_info.value.detail["quarantined_files"]]
    assert len(quarantined) == 1
    assert quarantined[0].exists()
    assert quarantined[0].read_bytes() == payload


def test_init_and_open_reject_directory_without_quarantining_it(tmp_path: Path) -> None:
    ordinary_dir = tmp_path / "state"
    ordinary_dir.mkdir()
    sentinel = ordinary_dir / "keep_me.txt"
    sentinel.write_text("precious user data", encoding="utf-8")

    with pytest.raises(CliUsageError) as init_exc:
        init_state_db(ordinary_dir)
    assert init_exc.value.exit_code == ExitCode.CLI_USAGE_ERROR
    assert init_exc.value.error_code == "STATE_DB_NOT_REGULAR_FILE"

    with pytest.raises(CliUsageError) as open_exc:
        open_state_db(ordinary_dir)
    assert open_exc.value.exit_code == ExitCode.CLI_USAGE_ERROR
    assert open_exc.value.error_code == "STATE_DB_NOT_REGULAR_FILE"

    assert ordinary_dir.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "precious user data"
    assert list(tmp_path.glob("*.corrupt.*.bak")) == []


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


def test_quarantine_rolls_back_on_second_rename_failure_and_raises_exit_6(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "mimi_state.sqlite3"
    wal_path = Path(f"{db_path}-wal")
    db_path.write_bytes(b"main bytes")
    wal_path.write_bytes(b"wal bytes")

    real_replace = os.replace
    call_count = 0

    def _fail_second_replace(src, dst):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise PermissionError("simulated WinError 32 on WAL sidecar")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _fail_second_replace)

    with pytest.raises(CorruptStateDBError) as exc_info:
        quarantine_state_db(db_path, stamp="20261209T010203000000Z")

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert exc_info.value.error_code == "STATE_DB_QUARANTINE_FAILED"
    assert db_path.exists()
    assert db_path.read_bytes() == b"main bytes"
    assert wal_path.exists()
    assert wal_path.read_bytes() == b"wal bytes"
    assert list(tmp_path.glob("*.corrupt.*.bak")) == []


def test_quarantine_never_overwrites_existing_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "mimi_state.sqlite3"
    db_path.write_bytes(b"new corrupt bytes")
    stamp = "20261209T010203000000Z"
    existing_bak = tmp_path / f"mimi_state.sqlite3.corrupt.{stamp}.bak"
    existing_bak.write_bytes(b"prior preserved backup")

    quarantined = quarantine_state_db(db_path, stamp=stamp)
    assert len(quarantined) == 1
    assert existing_bak.read_bytes() == b"prior preserved backup"
    assert quarantined[0] != existing_bak
    assert quarantined[0].read_bytes() == b"new corrupt bytes"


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


def test_corrupt_and_unreadable_config_return_exit_6(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text("{broken json", encoding="utf-8")
    q_dir = tmp_path / "workspace" / "quarantine"

    with pytest.raises(CorruptConfigError) as exc_info:
        load_json_config(cfg, quarantine_dir=q_dir, in_place_quarantine=False)

    assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert cfg.exists()
    quarantined = Path(exc_info.value.detail["quarantined_path"])
    assert quarantined.exists()
    assert quarantined.parent == q_dir
    assert ":" not in quarantined.name

    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text('{"ok": true}', encoding="utf-8")
    real_read_text = Path.read_text

    def _deny_read(self: Path, *args, **kwargs):
        if self == unreadable:
            raise PermissionError("simulated permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _deny_read)
    with pytest.raises(CorruptConfigError) as read_exc:
        load_json_config(unreadable, quarantine_dir=q_dir, in_place_quarantine=False)
    assert read_exc.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert read_exc.value.error_code == "CONFIG_READ_ERROR"

    def _deny_link_walk(_path: Path):
        raise PermissionError("simulated early path inspection denial")

    monkeypatch.setattr("mimi.config.reject_link_components", _deny_link_walk)
    with pytest.raises(CorruptConfigError) as early_exc:
        load_json_config(unreadable, quarantine_dir=q_dir, in_place_quarantine=False)
    assert early_exc.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert early_exc.value.error_code == "CONFIG_READ_ERROR"


def test_atomic_write_and_path_containment(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "out.txt"
    write_atomic_text(target, "line1\nline2\n")
    assert target.read_text(encoding="utf-8") == "line1\nline2\n"

    assert ensure_within_root(target, tmp_path) == target.resolve()
    with pytest.raises(PathSafetyError):
        ensure_within_root(tmp_path.parent / "escape.txt", tmp_path)
