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
from tests.fixtures.synthetic_master import build_stage2_derived_db, build_synthetic_derived_db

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
    assert init_env["summary"]["schema_version"] == "0005"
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


def test_cli_json_stage2_ingest_noop_status_export_and_mass_removal(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "init")
    assert rc == ExitCode.OK

    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=25)
    rc, ing1 = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "ingest",
        "--master-db",
        str(m1),
    )
    assert rc == ExitCode.OK
    assert ing1["command"] == "ingest"
    assert ing1["summary"]["noop"] is False
    assert ing1["summary"]["counts"]["new"] == ing1["summary"]["total_extracted"]

    rc, ing_noop = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "ingest",
        "--master-db",
        str(m1),
    )
    assert rc == ExitCode.OK
    assert ing_noop["summary"]["noop"] is True

    rc, st_env = _run_mimi("--json", "--workspace", str(ws), "status")
    assert rc == ExitCode.OK
    assert st_env["command"] == "status"
    assert st_env["summary"]["snapshots_by_status"]["COMPLETE"] == 1
    assert st_env["summary"]["entries_by_presence"]["ACTIVE"] == ing1["summary"]["total_extracted"]

    jsonl_out = ws / "reports" / "snap.jsonl"
    rc, exp_env = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "export-jsonl",
        "--output",
        str(jsonl_out),
    )
    assert rc == ExitCode.OK
    assert exp_env["command"] == "export-jsonl"
    assert exp_env["summary"]["record_count"] == ing1["summary"]["total_extracted"]
    assert jsonl_out.is_file()

    m2_drop = build_stage2_derived_db(tmp_path / "m2_drop.db", item_count=19)
    rc, drop_blocked = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "ingest",
        "--master-db",
        str(m2_drop),
    )
    assert rc == ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    assert drop_blocked["errors"][0]["code"] == "MASS_REMOVAL_BREAKER_TRIPPED"

    rc, drop_ok = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "ingest",
        "--master-db",
        str(m2_drop),
        "--allow-mass-removal",
    )
    assert rc == ExitCode.OK
    assert drop_ok["summary"]["counts"]["removed"] == 12


def test_cli_json_stage3_index_seed_and_check_collisions(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "init")
    assert rc == ExitCode.OK

    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "ingest", "--master-db", str(m1))
    assert rc == ExitCode.OK

    tl_root = tmp_path / "tl_repo"
    text_dir = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    text_dir.mkdir(parents=True)
    item1_key = "\u30a2\u30a4\u30c6\u30e01"
    (text_dir / "items.txt").write_text(f"{item1_key}=Item One\n", encoding="utf-8")

    rc, idx_env = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "index-tl",
        "--tl-root",
        str(tl_root),
    )
    assert rc == ExitCode.OK
    assert idx_env["command"] == "index-tl"
    assert idx_env["summary"]["keys_indexed"] == 1

    rc, seed_env = _run_mimi("--json", "--workspace", str(ws), "seed-tl")
    assert rc == ExitCode.OK
    assert seed_env["command"] == "seed-tl"
    assert seed_env["summary"]["seeded_drafted"] == 1

    # Clean collision check (baseline-satisfied by identical unmanaged external key)
    rc, col_ok = _run_mimi("--json", "--workspace", str(ws), "check-collisions")
    assert rc == ExitCode.OK
    assert col_ok["command"] == "check-collisions"
    assert col_ok["summary"]["blocking_count"] == 0
    assert col_ok["summary"]["baseline_satisfied_count"] == 1

    # Introduce Class D conflict in external TL and re-index -> check-collisions returns Exit 5
    (text_dir / "items.txt").write_text(f"{item1_key}=Changed External\n", encoding="utf-8")
    rc, _ = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "index-tl",
        "--tl-root",
        str(tl_root),
    )
    assert rc == ExitCode.OK

    rc, col_blocked = _run_mimi("--json", "--workspace", str(ws), "check-collisions")
    assert rc == ExitCode.GLOBAL_COLLISION_BLOCKED
    assert col_blocked["errors"][0]["code"] == "GLOBAL_COLLISION_BLOCKED"
    assert col_blocked["errors"][0]["detail"]["class_d_count"] == 1

    # Stage 3 check-codec passes on clean drafted entries (Exit 0)
    rc, codec_ok = _run_mimi("--json", "--workspace", str(ws), "check-codec")
    assert rc == ExitCode.OK
    assert codec_ok["command"] == "check-codec"
    assert codec_ok["summary"]["checked_count"] == 1
    assert codec_ok["summary"]["violation_count"] == 0

    # Empty TL directory fails closed without wiping existing external index (P1-3)
    empty_dir = tmp_path / "empty_tl"
    empty_dir.mkdir()
    rc, empty_err = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "index-tl",
        "--tl-root",
        str(empty_dir),
    )
    assert rc == ExitCode.CLI_USAGE_ERROR
    assert empty_err["errors"][0]["code"] == "TL_ROOT_EMPTY"
    rc, still_blocked = _run_mimi("--json", "--workspace", str(ws), "check-collisions")
    assert rc == ExitCode.GLOBAL_COLLISION_BLOCKED

    # Explicit --allow-empty clears the external index cleanly
    rc, cleared = _run_mimi(
        "--json",
        "--workspace",
        str(ws),
        "index-tl",
        "--tl-root",
        str(empty_dir),
        "--allow-empty",
    )
    assert rc == ExitCode.OK
    assert cleared["summary"]["keys_indexed"] == 0

    # Inject a codec-hazardous draft revision ('//') -> check-codec fails closed with Exit 7 (P2-6)
    state_db = ws / "state" / "mimi_state.sqlite3"
    conn = sqlite3.connect(str(state_db))
    try:
        conn.execute(
            "UPDATE revisions SET target_text = 'Bad // Inline Comment' "
            "WHERE origin = 'PRICONNERE_SEED';"
        )
        conn.commit()
    finally:
        conn.close()

    rc, codec_blocked = _run_mimi("--json", "--workspace", str(ws), "check-codec")
    assert rc == ExitCode.VALIDATION_OR_CODEC_BLOCKED
    assert codec_blocked["command"] == "check-codec"
    assert codec_blocked["errors"][0]["code"] == "XUAT_CODEC_VALIDATION_BLOCKED"
    assert codec_blocked["errors"][0]["detail"]["violation_count"] == 1
    assert (
        codec_blocked["errors"][0]["detail"]["violations"][0]["code"]
        == "XUAT_DOUBLE_SLASH_UNVERIFIED"
    )


def test_cli_check_codec_exit_7_emits_error_envelope_for_active_invalid_candidate(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "init")
    assert rc == ExitCode.OK
    master = build_stage2_derived_db(tmp_path / "master.db", item_count=1)
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "ingest", "--master-db", str(master))
    assert rc == ExitCode.OK

    tl_root = tmp_path / "tl"
    tl_root.mkdir()
    (tl_root / "items.txt").write_text("\u30a2\u30a4\u30c6\u30e01=Item One\n", encoding="utf-8")
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "index-tl", "--tl-root", str(tl_root))
    assert rc == ExitCode.OK
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "seed-tl")
    assert rc == ExitCode.OK

    state_db = ws / "state" / "mimi_state.sqlite3"
    with sqlite3.connect(state_db) as conn:
        conn.execute(
            "UPDATE revisions SET target_text = 'Bad // inline' WHERE origin = 'PRICONNERE_SEED';"
        )

    proc = subprocess.run(
        [sys.executable, "-m", "mimi", "--json", "--workspace", str(ws), "check-codec"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    envelope = json.loads(proc.stdout)
    assert set(envelope) == ENVELOPE_KEYS
    assert envelope["contract_version"] == 1
    assert envelope["command"] == "check-codec"
    assert proc.returncode == ExitCode.VALIDATION_OR_CODEC_BLOCKED
    assert envelope["exit_code"] == proc.returncode
    assert envelope["ok"] is False
    assert envelope["errors"][0]["code"] == "XUAT_CODEC_VALIDATION_BLOCKED"


def test_external_pathological_regex_fails_closed_with_bounded_cli_runtime(
    tmp_path: Path,
) -> None:
    candidate = f"{'a' * 36}!"

    def prepare_workspace(name: str) -> tuple[Path, Path, Path]:
        ws = tmp_path / name
        rc, _ = _run_mimi("--json", "--workspace", str(ws), "init")
        assert rc == ExitCode.OK
        master = build_stage2_derived_db(tmp_path / f"{name}.db", item_count=1)
        with sqlite3.connect(master) as conn:
            conn.execute("UPDATE item_data SET item_name = ? WHERE item_id = 1;", (candidate,))
        rc, _ = _run_mimi("--json", "--workspace", str(ws), "ingest", "--master-db", str(master))
        assert rc == ExitCode.OK
        return ws, master, tmp_path / f"{name}_tl"

    def run_bounded_cli(ws: Path, command: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "mimi", "--json", "--workspace", str(ws), command],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=12,
        )
        envelope = json.loads(proc.stdout)
        assert set(envelope) == ENVELOPE_KEYS
        assert envelope["contract_version"] == 1
        assert envelope["command"] == command
        assert envelope["exit_code"] == proc.returncode
        return envelope

    # The seed preflight must terminate and refuse to seed when regex execution times out.
    seed_ws, _seed_master, seed_tl = prepare_workspace("seed_ws")
    seed_tl.mkdir()
    (seed_tl / "items.txt").write_text(
        f"{candidate}=Safe Translation\nr:^(a+)+$=Regex Translation\n", encoding="utf-8"
    )
    rc, _ = _run_mimi("--json", "--workspace", str(seed_ws), "index-tl", "--tl-root", str(seed_tl))
    assert rc == ExitCode.OK
    seed_env = run_bounded_cli(seed_ws, "seed-tl")
    assert seed_env["exit_code"] == ExitCode.OK
    assert seed_env["summary"]["seeded_drafted"] == 0
    assert any(
        warning["detail"].get("conflict_kind") == "UNVERIFIABLE_EXTERNAL_REGEX"
        for warning in seed_env["warnings"]
    )

    # A previously active candidate must make collision checking return Class D BLOCK.
    collision_ws, _collision_master, collision_tl = prepare_workspace("collision_ws")
    collision_tl.mkdir()
    collision_file = collision_tl / "items.txt"
    collision_file.write_text(f"{candidate}=Safe Translation\n", encoding="utf-8")
    rc, _ = _run_mimi(
        "--json", "--workspace", str(collision_ws), "index-tl", "--tl-root", str(collision_tl)
    )
    assert rc == ExitCode.OK
    rc, _ = _run_mimi("--json", "--workspace", str(collision_ws), "seed-tl")
    assert rc == ExitCode.OK
    collision_file.write_text(
        f"{candidate}=Safe Translation\nr:^(a+)+$=Regex Translation\n", encoding="utf-8"
    )
    rc, _ = _run_mimi(
        "--json", "--workspace", str(collision_ws), "index-tl", "--tl-root", str(collision_tl)
    )
    assert rc == ExitCode.OK
    collision_env = run_bounded_cli(collision_ws, "check-collisions")
    assert collision_env["exit_code"] == ExitCode.GLOBAL_COLLISION_BLOCKED
    assert collision_env["errors"][0]["code"] == "GLOBAL_COLLISION_BLOCKED"
    assert collision_env["errors"][0]["detail"]["class_d_count"] >= 1


def test_cli_export_jsonl_refuses_state_db_and_sidecar_overwrite(tmp_path: Path) -> None:
    """PR #6 P1-1: Subprocess CLI rejects State DB + sidecar targets and leaves DB untouched."""
    ws = tmp_path / "ws"
    rc, init_env = _run_mimi("--json", "--workspace", str(ws), "init")
    assert rc == ExitCode.OK
    state_db = Path(init_env["artifacts"]["state_db"])

    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)
    rc, _ = _run_mimi("--json", "--workspace", str(ws), "ingest", "--master-db", str(m1))
    assert rc == ExitCode.OK

    original_bytes = state_db.read_bytes()
    forbidden_targets = [
        str(state_db),
        f"{state_db}-wal",
        f"{state_db}-shm",
        f"{state_db}-journal",
    ]
    if os.name == "nt":
        forbidden_targets.append(str(state_db).upper())

    for target in forbidden_targets:
        rc, err_env = _run_mimi(
            "--json",
            "--workspace",
            str(ws),
            "--state-db",
            str(state_db),
            "export-jsonl",
            "--output",
            target,
        )
        assert rc == ExitCode.CLI_USAGE_ERROR
        assert err_env["errors"][0]["code"] == "EXPORT_OVERWRITES_STATE_DB"

    assert state_db.read_bytes() == original_bytes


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


def test_stage4_status_counts_and_nested_usage_labels_are_additive(tmp_path: Path) -> None:
    workspace = tmp_path / "stage4_status"
    rc, initialized = _run_mimi(
        "--json", "--workspace", str(workspace), "init"
    )
    assert rc == ExitCode.OK
    assert initialized["summary"]["schema_version"] == "0005"

    rc, status = _run_mimi("--json", "--workspace", str(workspace), "status")
    assert rc == ExitCode.OK
    assert "schema_version" in status["summary"]
    assert "snapshots_by_status" in status["summary"]
    assert status["summary"]["stage4"]["compiled_rows"] == 0
    assert status["summary"]["stage4"]["batches_open"] == 0

    rc, error = _run_mimi(
        "--json",
        "--workspace",
        str(workspace),
        "batch",
        "import",
        "--batch-id",
        "1",
    )
    assert rc == ExitCode.CLI_USAGE_ERROR
    assert error["command"] == "batch import"


def test_approve_batch_id_zero_is_not_treated_as_missing(tmp_path: Path) -> None:
    workspace = tmp_path / "approve_zero"
    rc, _ = _run_mimi("--json", "--workspace", str(workspace), "init")
    assert rc == ExitCode.OK
    rc, error = _run_mimi(
        "--json",
        "--workspace",
        str(workspace),
        "approve",
        "--batch-id",
        "0",
    )
    assert rc == ExitCode.CLI_USAGE_ERROR
    assert error["command"] == "approve"
