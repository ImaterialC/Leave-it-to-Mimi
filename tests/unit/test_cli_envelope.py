"""Subprocess and CLI contract tests for cli_envelope.v1 (RFC-0001 §5.2)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from mimi.cli import main as cli_main
from mimi.exit_codes import ExitCode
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


def _run_mimi(*args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "mimi", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    payload = json.loads(proc.stdout)
    assert set(payload.keys()) == ENVELOPE_KEYS
    assert payload["contract_version"] == 1
    assert payload["exit_code"] == proc.returncode
    assert payload["ok"] is (proc.returncode == 0)
    return proc.returncode, payload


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
