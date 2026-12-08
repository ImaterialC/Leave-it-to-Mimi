"""Tests for src/mimi/masterio/schema_probe.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from mimi.exit_codes import ExitCode, SchemaDriftError
from mimi.masterio.readonly import open_master_readonly
from mimi.masterio.schema_probe import load_profile_spec, probe_derived_schema
from tests.fixtures.synthetic_master import build_synthetic_derived_db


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
        extra_unit_skill_col="main_skill_3",
    )
    spec = load_profile_spec()

    with open_master_readonly(db_path) as handle:
        report = probe_derived_schema(handle.connection, spec)

    warn_cols = {w.detail["column"] for w in report.warnings if w.code == "SCHEMA_DRIFT_NEW_SLOT"}
    assert warn_cols == {"action_11", "main_skill_3"}
    assert "action_11" in report.dynamic_slots_detected["skill_data"]
    assert "main_skill_3" in report.dynamic_slots_detected["unit_skill_data"]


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
