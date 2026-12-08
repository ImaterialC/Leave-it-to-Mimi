"""Stage 2 unit tests: db_text, relations, catalog, state transitions, Delta engine, JSONL."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mimi.delta.engine import get_state_status, ingest_master_snapshot
from mimi.exit_codes import (
    CliUsageError,
    ExitCode,
    IllegalStateTransitionError,
    MassRemovalError,
)
from mimi.extract.catalog import extract_derived_v1
from mimi.extract.db_text import (
    decode_db_text,
    extract_placeholder_signature,
    extract_tag_signature,
    normalize_db_text,
)
from mimi.extract.entry_id import compute_entry_id
from mimi.extract.export_jsonl import export_snapshot_jsonl
from mimi.state.db import init_state_db, open_state_db
from mimi.state.transitions import (
    create_revision,
    transition_entry_presence,
    transition_work_state,
)
from tests.fixtures.synthetic_master import build_stage2_derived_db


def test_db_text_normalization_and_signatures() -> None:
    norm_escaped = normalize_db_text("Line1\\n<color=#FF0000>{0}</color> %s")
    norm_crlf = normalize_db_text("Line1\r\n<color=#FF0000>{0}</color> %s")

    assert decode_db_text("A\\nB\r\nC\rD") == "A\nB\nC\nD"
    assert norm_escaped.raw_text != norm_crlf.raw_text
    assert norm_escaped.key_text == norm_crlf.key_text
    assert norm_escaped.source_sha256 == norm_crlf.source_sha256
    assert json.loads(extract_placeholder_signature(norm_escaped.key_text)) == ["{0}", "%s"]
    assert json.loads(extract_tag_signature(norm_escaped.key_text)) == [
        "<color=#FF0000>",
        "</color>",
    ]


def test_extract_derived_v1_relational_graph_and_scopes(tmp_path: Path) -> None:
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)
    bundle = extract_derived_v1(master)

    assert len(bundle.units) == 2
    by_id = {e.entry_id: e for e in bundle.entries}

    # Unit A single-unit skill, RF skill override, and chained action
    skill_a = by_id[compute_entry_id("skill_data", "skill_id=1001001", "name")]
    assert skill_a.context.routing_scope == "SINGLE_UNIT"
    assert skill_a.context.owner_unit_ids == (100101,)

    skill_rf = by_id[compute_entry_id("skill_data", "skill_id=1001999", "name")]
    assert skill_rf.context.routing_scope == "SINGLE_UNIT"
    assert skill_rf.context.owner_unit_ids == (100101,)

    action_a = by_id[compute_entry_id("skill_action", "action_id=100100101", "description")]
    assert action_a.context.routing_scope == "SINGLE_UNIT"
    assert action_a.context.owner_unit_ids == (100101,)

    # Shared multi-unit skill + depend_action_1
    shared_skill = by_id[compute_entry_id("skill_data", "skill_id=9000001", "name")]
    assert shared_skill.context.routing_scope == "SHARED"
    assert shared_skill.context.owner_unit_ids == (100101, 100201)

    shared_action = by_id[compute_entry_id("skill_action", "action_id=900000101", "description")]
    assert shared_action.context.routing_scope == "SHARED"
    assert shared_action.context.owner_unit_ids == (100101, 100201)

    # Unowned skill -> SHARED; item_data -> GLOBAL
    unowned_skill = by_id[compute_entry_id("skill_data", "skill_id=9000002", "name")]
    assert unowned_skill.context.routing_scope == "SHARED"
    assert unowned_skill.context.owner_unit_ids == ()

    item_1 = by_id[compute_entry_id("item_data", "item_id=1", "item_name")]
    assert item_1.context.routing_scope == "GLOBAL"
    assert item_1.context.owner_unit_ids == ()


def test_delta_ingest_idempotent_noop_and_preparing_sweep(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=5)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        # Simulate a crashed PREPARING snapshot left behind
        conn.execute(
            "INSERT INTO master_snapshots("
            "status, db_sha256, schema_fingerprint, adapter_profile, run_hash, created_at"
            ") VALUES ('PREPARING', 'dead', 'dead', 'derived-v1', 'crashed', "
            "'2026-12-08T00:00:00Z');"
        )

        r1 = ingest_master_snapshot(conn, master)
        assert r1.noop is False
        assert r1.abandoned_swept == 1
        assert r1.baseline_snapshot_id is None
        assert r1.new_count == r1.total_extracted
        assert r1.removed_count == 0

        # Crashed PREPARING row must now be FAILED
        crashed_status = conn.execute(
            "SELECT status FROM master_snapshots WHERE run_hash = 'crashed';"
        ).fetchone()
        assert crashed_status == ("FAILED",)

        # Re-ingesting exact same Master DB is an idempotent no-op
        r2 = ingest_master_snapshot(conn, master)
        assert r2.noop is True
        assert r2.snapshot_id == r1.snapshot_id
        assert r2.new_count == 0

        status = get_state_status(conn)
        assert status["snapshots_by_status"]["COMPLETE"] == 1
        assert status["snapshots_by_status"]["FAILED"] == 1
        assert status["entries_by_presence"]["ACTIVE"] == r1.total_extracted
    finally:
        conn.close()


def test_delta_raw_drift_context_demotion_modified_removed_restored(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    m1 = build_stage2_derived_db(tmp_path / "m1.db", raw_newline_style="escaped", item_count=5)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        r1 = ingest_master_snapshot(conn, m1)
        assert r1.snapshot_id > 0

        # Approve unit1 comment AND unit1 skill name so we can verify raw-drift vs context-change
        comment_eid = compute_entry_id("unit_data", "unit_id=100101", "comment")
        skill_eid = compute_entry_id("skill_data", "skill_id=1001001", "name")

        def _approve(eid: str, text: str) -> tuple[int, int]:
            sv_id = int(
                conn.execute(
                    "SELECT source_version_id FROM snapshot_entries "
                    "WHERE snapshot_id = ? AND entry_id = ?;",
                    (r1.snapshot_id, eid),
                ).fetchone()[0]
            )
            rev_id = create_revision(
                conn,
                entry_id=eid,
                source_version_id=sv_id,
                target_text=text,
                origin="HUMAN",
                confidence=1.0,
            )
            transition_work_state(
                conn,
                entry_id=eid,
                source_version_id=sv_id,
                to_state="REVIEWED",
                actor="tester",
                reason="SEED",
                selected_revision_id=rev_id,
            )
            transition_work_state(
                conn,
                entry_id=eid,
                source_version_id=sv_id,
                to_state="APPROVED",
                actor="tester",
                reason="APPROVE",
            )
            return sv_id, rev_id

        comment_sv1, comment_rev1 = _approve(comment_eid, "Hello\nNice to meet you")
        skill_sv1, skill_rev1 = _approve(skill_eid, "Skill A")

        # Snapshot 2:
        # - unit1 comment switches '\\n' -> '\n' (RAW_REPRESENTATION_DRIFT only -> stays APPROVED)
        # - skill 1001001 becomes shared with Unit B (CONTEXT_CHANGED -> demotes APPROVED->DRAFTED)
        # - unit2 comment dropped (REMOVED; prev_active=2 < 20 so breaker does not trip)
        m2 = build_stage2_derived_db(
            tmp_path / "m2.db",
            raw_newline_style="lf",
            share_unit1_skill=True,
            drop_unit2_comment=True,
            item_count=5,
        )
        r2 = ingest_master_snapshot(conn, m2)
        assert r2.raw_drift_count == 1
        assert r2.context_changed_count >= 2  # skill 1001001 name/desc + RF skill + action
        assert r2.removed_count == 1

        # Raw drift preserved APPROVED state and revision
        c_work = conn.execute(
            "SELECT workflow_state, selected_revision_id FROM entry_work "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (comment_eid, comment_sv1),
        ).fetchone()
        assert c_work == ("APPROVED", comment_rev1)
        drift_event = conn.execute(
            "SELECT COUNT(*) FROM state_events "
            "WHERE entity_id = ? AND reason = 'RAW_REPRESENTATION_DRIFT';",
            (comment_eid,),
        ).fetchone()
        assert drift_event == (1,)

        # Context change demoted APPROVED -> DRAFTED while preserving revision link
        s_work = conn.execute(
            "SELECT workflow_state, selected_revision_id FROM entry_work "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (skill_eid, skill_sv1),
        ).fetchone()
        assert s_work == ("DRAFTED", skill_rev1)

        # Snapshot 3:
        # - unit1 comment key_text modified -> MODIFIED (new source_version in NEEDS_RETRANSLATION)
        # - unit2 comment returns -> RESTORED
        m3 = build_stage2_derived_db(
            tmp_path / "m3.db",
            raw_newline_style="lf",
            share_unit1_skill=True,
            modify_unit1_comment=True,
            drop_unit2_comment=False,
            item_count=5,
        )
        r3 = ingest_master_snapshot(conn, m3)
        assert r3.modified_count == 1
        assert r3.restored_count == 1

        new_comment_sv = int(
            conn.execute(
                "SELECT source_version_id FROM snapshot_entries "
                "WHERE snapshot_id = ? AND entry_id = ?;",
                (r3.snapshot_id, comment_eid),
            ).fetchone()[0]
        )
        assert new_comment_sv != comment_sv1
        new_work = conn.execute(
            "SELECT workflow_state FROM entry_work WHERE entry_id = ? AND source_version_id = ?;",
            (comment_eid, new_comment_sv),
        ).fetchone()
        assert new_work == ("NEEDS_RETRANSLATION",)

        u2_comment_eid = compute_entry_id("unit_comments", "id=1002001", "description")
        u2_pres = conn.execute(
            "SELECT presence FROM entries WHERE entry_id = ?;",
            (u2_comment_eid,),
        ).fetchone()
        assert u2_pres == ("ACTIVE",)
    finally:
        conn.close()


def test_delta_mass_removal_circuit_breaker_aborts_and_allows_override(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    # 25 items -> 50 item_data entries (name + description); removing 6 items = 12/50 = 24% > 20%
    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=25)
    m2_drop = build_stage2_derived_db(tmp_path / "m2_drop.db", item_count=19)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        r1 = ingest_master_snapshot(conn, m1)
        assert r1.new_count > 50

        with pytest.raises(MassRemovalError) as exc_info:
            ingest_master_snapshot(conn, m2_drop, allow_mass_removal=False)

        assert exc_info.value.exit_code == ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
        tripped = exc_info.value.detail["tripped_tables"]
        assert len(tripped) == 1
        assert tripped[0]["table"] == "item_data"
        assert tripped[0]["prev_active"] == 50
        assert tripped[0]["removed_count"] == 12

        # Zero REMOVED mutations committed; failed snapshot recorded cleanly
        removed_rows = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE presence = 'REMOVED';"
        ).fetchone()
        assert removed_rows == (0,)
        failed_snaps = conn.execute(
            "SELECT COUNT(*) FROM master_snapshots WHERE status = 'FAILED';"
        ).fetchone()
        assert failed_snaps == (1,)

        # Explicit override succeeds and commits the 12 removals
        r2 = ingest_master_snapshot(conn, m2_drop, allow_mass_removal=True)
        assert r2.removed_count == 12
        removed_after = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE presence = 'REMOVED';"
        ).fetchone()
        assert removed_after == (12,)
    finally:
        conn.close()


def test_state_transitions_reject_illegal_moves_and_cross_entry_revisions(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=2)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        r1 = ingest_master_snapshot(conn, master)
        eid1 = compute_entry_id("item_data", "item_id=1", "item_name")
        eid2 = compute_entry_id("item_data", "item_id=2", "item_name")
        sv1 = int(
            conn.execute(
                "SELECT source_version_id FROM snapshot_entries "
                "WHERE snapshot_id = ? AND entry_id = ?;",
                (r1.snapshot_id, eid1),
            ).fetchone()[0]
        )
        sv2 = int(
            conn.execute(
                "SELECT source_version_id FROM snapshot_entries "
                "WHERE snapshot_id = ? AND entry_id = ?;",
                (r1.snapshot_id, eid2),
            ).fetchone()[0]
        )

        # Illegal direct UNTRANSLATED -> APPROVED
        with pytest.raises(IllegalStateTransitionError) as exc1:
            transition_work_state(
                conn,
                entry_id=eid1,
                source_version_id=sv1,
                to_state="APPROVED",
                actor="tester",
                reason="BAD",
            )
        assert exc1.value.exit_code == ExitCode.CLI_USAGE_ERROR

        # REVIEWED without selected_revision_id rejected
        with pytest.raises(IllegalStateTransitionError):
            transition_work_state(
                conn,
                entry_id=eid1,
                source_version_id=sv1,
                to_state="REVIEWED",
                actor="tester",
                reason="NO_REV",
            )

        # Cross-entry revision rejected both by transition guard and composite FK
        rev_on_eid2 = create_revision(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            target_text="Item 2",
            origin="HUMAN",
        )
        with pytest.raises(IllegalStateTransitionError):
            transition_work_state(
                conn,
                entry_id=eid1,
                source_version_id=sv1,
                to_state="REVIEWED",
                actor="tester",
                reason="WRONG_REV",
                selected_revision_id=rev_on_eid2,
            )

        # Direct SQLite composite FK check also blocks cross-entry revision binding
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE entry_work SET selected_revision_id = ? "
                "WHERE entry_id = ? AND source_version_id = ?;",
                (rev_on_eid2, eid1, sv1),
            )

        # Presence lifecycle ACTIVE -> ARCHIVED -> ACTIVE valid; ACTIVE -> ACTIVE invalid
        transition_entry_presence(
            conn,
            entry_id=eid1,
            to_presence="ARCHIVED",
            actor="tester",
            reason="ARCHIVE",
        )
        with pytest.raises(IllegalStateTransitionError):
            transition_entry_presence(
                conn,
                entry_id=eid1,
                to_presence="REMOVED",
                actor="tester",
                reason="ILLEGAL_FROM_ARCHIVED",
            )
    finally:
        conn.close()


def test_export_jsonl_writes_deterministic_records_and_rejects_empty_db(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    out_file = tmp_path / "out" / "snapshot.jsonl"

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        with pytest.raises(CliUsageError) as no_snap:
            export_snapshot_jsonl(conn, out_file)
        assert no_snap.value.error_code == "NO_COMPLETE_SNAPSHOT"

        master = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)
        r1 = ingest_master_snapshot(conn, master)

        summary = export_snapshot_jsonl(conn, out_file)
        assert summary["snapshot_id"] == r1.snapshot_id
        assert summary["record_count"] == r1.total_extracted
        lines = out_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == r1.total_extracted
        first = json.loads(lines[0])
        assert {"entry_id", "source_table", "record_key", "field_path", "key_text"}.issubset(
            first.keys()
        )
    finally:
        conn.close()
