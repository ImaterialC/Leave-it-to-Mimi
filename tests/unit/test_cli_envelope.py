"""Subprocess and CLI contract tests for cli_envelope.v1 (RFC-0001 §5.2)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from mimi import __version__
from mimi.cli import main as cli_main
from mimi.exit_codes import ExitCode
from mimi.state.db import BUSY_TIMEOUT_ENV_VAR, init_state_db
from tests.fixtures.synthetic_master import build_synthetic_derived_db

ENVELOPE_KEYS = {
    "contract_version",
    "ok",
    "command",
    "exit_code",
    "summary",
    "warnings",
    "errors",
    "artifacts",
}


def _run_mimi(*args: str, extra_env: dict[str, str] | None = None) -> tuple[int, dict]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-m", "mimi", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    payload = json.loads(proc.stdout)
    assert set(payload.keys()) == ENVELOPE_KEYS
    assert payload["contract_version"] == 1
    assert payload["exit_code"] == proc.returncode
    assert payload["ok"] is (proc.returncode == 0)
    return proc.returncode, payload


def test_cli_json_help_and_version_emit_valid_envelopes() -> None:
    rc, ver_env = _run_mimi("--json", "--version")
    assert rc == ExitCode.OK
    assert ver_env["command"] == "version"
    assert ver_env["summary"]["version"] == __version__

    rc, help_env = _run_mimi("--json", "--help")
    assert rc == ExitCode.OK
    assert "usage:" in help_env["summary"]["help"].lower()

    rc, sub_help_env = _run_mimi("--json", "db", "inspect", "--help")
    assert rc == ExitCode.OK
    assert sub_help_env["command"] == "db inspect"
    assert "--master-db" in sub_help_env["summary"]["help"]


def test_cli_json_init_and_db_inspect_success(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    rc, init_env = _run_mimi("--json", "--workspace", str(ws), "init")
    assert rc == ExitCode.OK
    assert init_env["command"] == "init"
    assert init_env["summary"]["journal_mode"] == "wal"
    assert Path(init_env["artifacts"]["state_db"]).is_file()

    master_db = build_synthetic_derived_db(tmp_path / "master_cdb_derived.db")
    rc, inspect_env = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "db",
        "inspect",
        "--master-db",
        str(master_db),
        "--quick-check",
    )
    assert rc == ExitCode.OK
    assert inspect_env["command"] == "db inspect"
    assert inspect_env["summary"]["profile_id"] == "derived-v1"
    assert len(inspect_env["summary"]["master_db_sha256"]) == 64


def test_cli_json_argument_error_emits_envelope_exit_2() -> None:
    rc, env = _run_mimi("--json", "db", "inspect")
    assert rc == ExitCode.CLI_USAGE_ERROR
    assert env["ok"] is False
    assert env["errors"][0]["code"] == "CLI_ARGUMENT_ERROR"


def test_cli_json_sidecar_and_schema_drift_exit_codes(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    db_wal = build_synthetic_derived_db(tmp_path / "with_wal.db")
    Path(f"{db_wal}-wal").write_bytes(b"wal")
    rc, env = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "db",
        "inspect",
        "--master-db",
        str(db_wal),
    )
    assert rc == ExitCode.MASTER_DB_ERROR
    assert env["errors"][0]["code"] == "MASTER_DB_SIDECAR_PRESENT"

    db_drift = build_synthetic_derived_db(tmp_path / "drift.db", drop_table="unit_data")
    rc, env = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "db",
        "inspect",
        "--master-db",
        str(db_drift),
    )
    assert rc == ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    assert env["errors"][0]["code"] == "SCHEMA_ANCHOR_MISMATCH"


def test_cli_json_corrupt_profile_config_exit_6(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    bad_cfg = tmp_path / "bad_profile.json"
    bad_cfg.write_text("{not valid json", encoding="utf-8")
    db = build_synthetic_derived_db(tmp_path / "ok.db")

    rc, env = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "db",
        "inspect",
        "--master-db",
        str(db),
        "--profile-config",
        str(bad_cfg),
    )
    assert rc == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert env["errors"][0]["code"] == "CORRUPT_CONFIG_JSON"


def test_cli_json_state_db_corrupt_exit_6_and_busy_exit_8_subprocess(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    corrupt_db = tmp_path / "corrupt_state.sqlite3"
    corrupt_db.write_bytes(b"not a sqlite file")

    rc, env6 = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "--state-db",
        str(corrupt_db),
        "init",
    )
    assert rc == ExitCode.CORRUPT_STATE_OR_CONFIG
    assert env6["errors"][0]["code"] == "CORRUPT_STATE_DB"

    valid_db = tmp_path / "locked_state.sqlite3"
    init_state_db(valid_db)
    locker = sqlite3.connect(str(valid_db), isolation_level=None)
    try:
        locker.execute("BEGIN IMMEDIATE;")
        rc, env8 = _run_mimi(
            "--json",
            "--workspace",
            str(ws),
            "--state-db",
            str(valid_db),
            "init",
            extra_env={BUSY_TIMEOUT_ENV_VAR: "50"},
        )
        assert rc == ExitCode.STATE_DB_BUSY
        assert env8["errors"][0]["code"] == "STATE_DB_BUSY"
    finally:
        locker.execute("ROLLBACK;")
        locker.close()


def test_cli_init_rejects_workspace_link_before_creating_subdirs(tmp_path: Path) -> None:
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    link_ws = tmp_path / "linked_ws"
    outside_state = tmp_path / "outside_state.sqlite3"

    if os.name == "nt":
        mk = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_ws), str(real_target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if mk.returncode != 0:
            pytest.skip(f"Could not create Windows junction: {mk.stderr}")
    else:
        link_ws.symlink_to(real_target, target_is_directory=True)

    rc, env = _run_mimi(
        "--json",
        "--workspace",
        str(link_ws),
        "--state-db",
        str(outside_state),
        "init",
    )
    assert rc == ExitCode.MASTER_DB_ERROR
    assert env["errors"][0]["code"] == "REPARSE_OR_SYMLINK_FORBIDDEN"
    # Zero subdirectories created through the junction/symlink, and no State DB created
    assert list(real_target.iterdir()) == []
    assert not outside_state.exists()


def test_cli_json_unexpected_exception_emits_exit_1(monkeypatch, capsys) -> None:
    def _boom(_args):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr("mimi.cli._cmd_init", _boom)
    rc = cli_main(["--json", "init"])
    assert rc == ExitCode.INTERNAL_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["exit_code"] == 1
    assert payload["ok"] is False
    assert payload["errors"][0]["code"] == "INTERNAL_ERROR"
