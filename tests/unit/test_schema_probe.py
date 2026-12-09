"""Tests for src/mimi/masterio/schema_probe.py and packaged wheel profile loading."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mimi.exit_codes import ExitCode, SchemaDriftError
from mimi.masterio.readonly import open_master_readonly
from mimi.masterio.schema_probe import load_profile_spec, probe_derived_schema
from tests.fixtures.synthetic_master import build_synthetic_derived_db


def test_packaged_profile_matches_repo_config() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    repo_cfg = json.loads(
        (repo_root / "config" / "adapters_derived_v1.json").read_text(encoding="utf-8")
    )
    packaged = load_profile_spec(None)
    assert packaged == repo_cfg


def test_schema_probe_passes_healthy_derived_v1(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "derived.db")
    spec = load_profile_spec()

    with open_master_readonly(db_path) as handle:
        report = probe_derived_schema(handle.connection, spec)

    assert report.profile_id == "derived-v1"
    assert len(report.schema_fingerprint) == 64
    assert "room_unit_comments" in report.required_tables_verified
    assert "unit_skill_data_rf" in report.optional_tables_present
    assert report.warnings == []


def test_schema_probe_warns_on_new_dynamic_slots(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(
        tmp_path / "derived_slots.db",
        extra_skill_action_col="action_11",
        extra_unit_skill_col="main_skill_5",
    )
    spec = load_profile_spec()

    with open_master_readonly(db_path) as handle:
        report = probe_derived_schema(handle.connection, spec)

    warn_cols = {w.detail["column"] for w in report.warnings if w.code == "SCHEMA_DRIFT_NEW_SLOT"}
    assert warn_cols == {"action_11", "main_skill_5"}
    assert "action_11" in report.dynamic_slots_detected["skill_data"]
    assert "main_skill_5" in report.dynamic_slots_detected["unit_skill_data"]


def test_schema_probe_blocks_missing_required_table(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "missing_table.db", drop_table="skill_data")
    spec = load_profile_spec()

    with open_master_readonly(db_path) as handle:
        with pytest.raises(SchemaDriftError) as exc_info:
            probe_derived_schema(handle.connection, spec)

    assert exc_info.value.exit_code == ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    assert "skill_data" in exc_info.value.detail["missing_required_tables"]


def test_schema_probe_blocks_primary_key_mismatch(tmp_path: Path) -> None:
    db_path = build_synthetic_derived_db(tmp_path / "wrong_pk.db", wrong_pk_table="unit_data")
    spec = load_profile_spec()

    with open_master_readonly(db_path) as handle:
        with pytest.raises(SchemaDriftError) as exc_info:
            probe_derived_schema(handle.connection, spec)

    assert exc_info.value.exit_code == ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    mismatches = exc_info.value.detail["pk_mismatches"]
    assert len(mismatches) == 1
    assert mismatches[0]["table"] == "unit_data"


def test_schema_probe_blocks_malformed_optional_rf_columns(tmp_path: Path) -> None:
    """PR #6 P2-4: unit_skill_data_rf missing skill_id/rf_skill_id must fail closed."""
    db_path = build_synthetic_derived_db(tmp_path / "bad_rf.db", malformed_rf_table=True)
    spec = load_profile_spec()

    with open_master_readonly(db_path) as handle:
        with pytest.raises(SchemaDriftError) as exc_info:
            probe_derived_schema(handle.connection, spec)

    assert exc_info.value.exit_code == ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    missing = exc_info.value.detail["missing_required_columns"]
    assert len(missing) == 1
    assert missing[0]["table"] == "unit_skill_data_rf"
    assert missing[0]["missing_columns"] == ["skill_id", "rf_skill_id"]


def test_non_editable_wheel_install_locates_default_profile(tmp_path: Path) -> None:
    """Install a non-editable wheel into an isolated target dir and invoke mimi db inspect."""
    repo_root = Path(__file__).resolve().parents[2]
    site_dir = tmp_path / "isolated_site"
    site_dir.mkdir()

    install_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--target",
            str(site_dir),
            str(repo_root),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stderr

    db_path = build_synthetic_derived_db(tmp_path / "wheel_test.db")
    ws = tmp_path / "wheel_ws"

    env = os.environ.copy()
    env["PYTHONPATH"] = str(site_dir)

    origin_proc = subprocess.run(
        [sys.executable, "-c", "import mimi; print(mimi.__file__)"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert Path(origin_proc.stdout.strip()).resolve().is_relative_to(site_dir.resolve())

    cli_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "mimi",
            "--json",
            "--workspace",
            str(ws),
            "db",
            "inspect",
            "--master-db",
            str(db_path),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cli_proc.returncode == ExitCode.OK, cli_proc.stdout + cli_proc.stderr
    payload = json.loads(cli_proc.stdout)
    assert payload["ok"] is True
    assert payload["summary"]["profile_id"] == "derived-v1"
