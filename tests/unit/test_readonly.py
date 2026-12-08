"""Tests for src/mimi/masterio/readonly.py (RFC-0001 §3.5)."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from mimi.exit_codes import ExitCode, MasterReadOnlyError, SchemaDriftError
from mimi.masterio.readonly import (
    compute_file_sha256,
    find_sqlite_sidecars,
    open_master_readonly,
)
from tests.fixtures.synthetic_master import build_synthetic_derived_db


def test_readonly_open_blocks_writes_and_preserves_hash(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "master_cdb_derived.db")
    pre_sha = compute_file_sha256(db_path)

    with open_master_readonly(db_path, run_quick_check=True) as handle:
        assert handle.sha256 == pre_sha
        assert "?mode=ro&immutable=1" in handle.uri
        row = handle.connection.execute("SELECT COUNT(*) FROM unit_data;").fetchone()
        assert row == (1,)

        with pytest.raises(sqlite3.OperationalError):
            handle.connection.execute("CREATE TABLE illegal_write(x INTEGER);")

    assert compute_file_sha256(db_path) == pre_sha
    assert find_sqlite_sidecars(db_path) == []


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_readonly_refuses_when_sidecars_exist(tmp_path: Path, suffix: str) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "master.db")
    sidecar = Path(f"{db_path}{suffix}")
    sidecar.write_bytes(b"sidecar")

    with pytest.raises(MasterReadOnlyError) as exc_info:
        with open_master_readonly(db_path):
            pass

    assert exc_info.value.exit_code == ExitCode.MASTER_DB_ERROR
    assert exc_info.value.error_code == "MASTER_DB_SIDECAR_PRESENT"


def test_readonly_handles_special_uri_characters(tmp_path: Path) -> None:
    dir_name = "dir #1 %20 \u30c6\u30b9\u30c8"
    if os.name != "nt":
        dir_name += " ?query"
    db_path = build_synthetic_derived_db(tmp_path / dir_name / "derived #1.db")

    with open_master_readonly(db_path) as handle:
        assert handle.connection.execute("SELECT COUNT(*) FROM skill_data;").fetchone() == (1,)


@pytest.mark.parametrize("budget", [1, 50, 999, 1_000, 1_001, 1_500])
def test_readonly_progress_handler_enforces_exact_instruction_budget(
    tmp_path: Path,
    budget: int,
) -> None:
    db_path = build_synthetic_derived_db(tmp_path / f"master_{budget}.db")

    with pytest.raises(MasterReadOnlyError) as exc_info:
        with open_master_readonly(db_path, max_progress_ticks=budget) as handle:
            handle.connection.execute(
                "WITH RECURSIVE cnt(x) AS ("
                "SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 100000"
                ") SELECT SUM(x) FROM cnt;"
            ).fetchall()

    assert exc_info.value.exit_code == ExitCode.MASTER_DB_ERROR
    assert exc_info.value.error_code == "MASTER_DB_TIMEOUT"


def test_readonly_progress_handler_resizes_final_step_for_non_multiple_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #4 P2-6: 1,001 ticks must shrink final step to 1 tick instead of overshooting to 2,000."""
    db_path = build_synthetic_derived_db(tmp_path / "master_1001.db")
    recorded_steps: list[int] = []
    real_connect = sqlite3.connect

    class _TrackingConnection(sqlite3.Connection):
        def set_progress_handler(self, handler, n):
            if handler is not None:
                recorded_steps.append(int(n))
            return super().set_progress_handler(handler, n)

    def _connect_tracking(*args, **kwargs):
        kwargs["factory"] = _TrackingConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _connect_tracking)

    with pytest.raises(MasterReadOnlyError) as exc_info:
        with open_master_readonly(db_path, max_progress_ticks=1_001) as handle:
            handle.connection.execute(
                "WITH RECURSIVE cnt(x) AS ("
                "SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 100000"
                ") SELECT SUM(x) FROM cnt;"
            ).fetchall()

    assert exc_info.value.error_code == "MASTER_DB_TIMEOUT"
    assert recorded_steps == [1_000, 1]


def test_readonly_progress_handler_allows_default_2m_budget(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "master_2m.db")
    with open_master_readonly(db_path, max_progress_ticks=2_000_000) as handle:
        assert handle.connection.execute("SELECT COUNT(*) FROM unit_data;").fetchone() == (1,)


def test_readonly_verifies_immutability_on_schema_drift_and_runtime_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "master.db")
    verify_calls = 0
    real_verify = __import__(
        "mimi.masterio.readonly", fromlist=["_verify_post_close_immutability"]
    )._verify_post_close_immutability

    def _counting_verify(*args, **kwargs):
        nonlocal verify_calls
        verify_calls += 1
        return real_verify(*args, **kwargs)

    monkeypatch.setattr("mimi.masterio.readonly._verify_post_close_immutability", _counting_verify)

    with pytest.raises(SchemaDriftError):
        with open_master_readonly(db_path):
            raise SchemaDriftError("simulated drift")
    assert verify_calls == 1

    with pytest.raises(MasterReadOnlyError) as sql_exc:
        with open_master_readonly(db_path) as handle:
            handle.connection.execute("SELECT * FROM nonexistent_table_xyz;")
    assert sql_exc.value.exit_code == ExitCode.MASTER_DB_ERROR
    assert sql_exc.value.error_code == "MASTER_DB_SQLITE_ERROR"
    assert verify_calls == 2

    with pytest.raises(RuntimeError, match="unrelated"):
        with open_master_readonly(db_path):
            raise RuntimeError("unrelated consumer failure")
    assert verify_calls == 3


def test_readonly_detects_mutation_even_when_consumer_raises(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "mutated.db")
    sidecar = Path(f"{db_path}-wal")

    with pytest.raises(MasterReadOnlyError) as exc_info:
        with open_master_readonly(db_path):
            sidecar.write_bytes(b"unexpected wal")
            raise SchemaDriftError("consumer error masked by immutability violation")

    assert exc_info.value.exit_code == ExitCode.MASTER_DB_ERROR
    assert exc_info.value.error_code == "MASTER_DB_SIDECAR_CREATED"
    assert isinstance(exc_info.value.__cause__, SchemaDriftError)


def test_readonly_rejects_invalid_magic_and_missing_file(tmp_path: Path) -> None:
    bad_file = tmp_path / "not_sqlite.db"
    bad_file.write_bytes(b"NOT_A_SQLITE_FILE_AT_ALL")

    with pytest.raises(MasterReadOnlyError) as exc_info:
        with open_master_readonly(bad_file):
            pass
    assert exc_info.value.error_code == "MASTER_DB_INVALID_MAGIC"

    with pytest.raises(MasterReadOnlyError) as missing_exc:
        with open_master_readonly(tmp_path / "does_not_exist.db"):
            pass
    assert missing_exc.value.error_code == "MASTER_DB_NOT_FOUND"


def test_readonly_rejects_symlink(tmp_path: Path) -> None:
    real_db = build_synthetic_derived_db(tmp_path / "real.db")
    link_db = tmp_path / "link.db"
    try:
        link_db.symlink_to(real_db)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this Windows host.")

    with pytest.raises(MasterReadOnlyError) as exc_info:
        with open_master_readonly(link_db):
            pass
    assert exc_info.value.error_code == "REPARSE_OR_SYMLINK_FORBIDDEN"


def test_readonly_ignores_unrelated_sibling_files_in_shared_folder(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "master_cdb_derived.db")
    with open_master_readonly(db_path) as handle:
        (tmp_path / "unrelated_download.tmp").write_text("ok", encoding="utf-8")
        assert handle.connection.execute("SELECT 1;").fetchone() == (1,)
