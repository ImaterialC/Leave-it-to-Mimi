"""Stage 2 unit tests: db_text, relations, catalog, transitions, Delta engine, JSONL."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mimi.delta import engine as delta_engine
from mimi.delta.engine import get_state_status, ingest_master_snapshot
from mimi.exit_codes import (
    CliUsageError,
    CorruptStateDBError,
    ExitCode,
    IllegalStateTransitionError,
    MassRemovalError,
    SchemaDriftError,
    StateDBBusyError,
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
from mimi.extract.relations import RelationGraph
from mimi.masterio.readonly import open_master_readonly
from mimi.state.db import init_state_db, is_busy_error, open_state_db
from mimi.state.transitions import (
    create_revision,
    transition_entry_presence,
    transition_work_state,
)
from tests.fixtures.synthetic_master import build_stage2_derived_db, build_synthetic_derived_db


def test_db_text_normalization_per_field_policy_and_signatures() -> None:
    assert decode_db_text("A\\nB\r\nC\rD", unescape_db_newlines=True) == "A\nB\nC\nD"
    assert decode_db_text("A\\nB\r\nC\rD", unescape_db_newlines=False) == "A\\nB\nC\nD"

    norm_escaped = normalize_db_text(
        "Line1\\n<color=#FF0000>{0}</color> %s",
        unescape_db_newlines=True,
    )
    norm_crlf = normalize_db_text(
        "Line1\r\n<color=#FF0000>{0}</color> %s",
        unescape_db_newlines=True,
    )
    norm_literal = normalize_db_text(
        "Line1\\n<color=#FF0000>{0}</color> %s",
        unescape_db_newlines=False,
    )
    assert norm_escaped.raw_text != norm_crlf.raw_text
    assert norm_escaped.key_text == norm_crlf.key_text
    assert norm_escaped.source_sha256 == norm_crlf.source_sha256
    assert norm_literal.key_text != norm_escaped.key_text
    assert norm_literal.source_sha256 != norm_escaped.source_sha256

    assert json.loads(extract_placeholder_signature("{{A}} and {0} %s")) == [
        "{{A}}",
        "{0}",
        "%s",
    ]
    assert extract_placeholder_signature("{{A}}") != extract_placeholder_signature("{A}")
    assert extract_placeholder_signature("{{A}}") != extract_placeholder_signature("{{A}")

    tag_sample = "[b]Bold[/b] [FF00AA]Red[-] <color=#fff>X</color>"
    assert json.loads(extract_tag_signature(tag_sample)) == [
        "[b]",
        "[/b]",
        "[FF00AA]",
        "[-]",
        "<color=#fff>",
        "</color>",
    ]
    assert extract_tag_signature("[b]Bold[/b]") != extract_tag_signature("Bold[/b]")
    assert extract_tag_signature("[b]Bold[/b]") != extract_tag_signature("[b]Bold")


def test_extract_derived_v1_per_field_newline_policy_and_deep_rf_closure(tmp_path: Path) -> None:
    master = build_stage2_derived_db(
        tmp_path / "m_rf.db",
        raw_newline_style="escaped",
        unit1_name="Unit\\nLiteral",
        item_count=3,
        extra_rf_chain_depth=12,
    )
    bundle = extract_derived_v1(master)
    by_id = {e.entry_id: e for e in bundle.entries}

    name_entry = by_id[compute_entry_id("unit_data", "unit_id=100101", "unit_name")]
    assert name_entry.key_text == "Unit\\nLiteral"

    comment_entry = by_id[compute_entry_id("unit_data", "unit_id=100101", "comment")]
    assert "\n" in comment_entry.key_text
    assert "\\n" not in comment_entry.key_text

    tail_rf = by_id[compute_entry_id("skill_data", "skill_id=2000012", "name")]
    assert tail_rf.context.routing_scope == "SINGLE_UNIT"
    assert tail_rf.context.owner_unit_ids == (100101,)
    assert len(tail_rf.context.rf_metadata) >= 1

    bad_rf = build_synthetic_derived_db(tmp_path / "bad_rf.db", malformed_rf_table=True)
    with open_master_readonly(bad_rf) as handle:
        with pytest.raises(SchemaDriftError):
            RelationGraph.from_connection(handle.connection)


def test_rf_base_skill_retargeting_changes_context_sha256_and_demotes_approval(
    tmp_path: Path,
) -> None:
    """PR #6 P1-5: Changing RF base skill (same owning unit) must demote APPROVED -> DRAFTED."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    m1 = build_stage2_derived_db(tmp_path / "m1.db", rf_base_skill_id=1001001, item_count=3)
    m2 = build_stage2_derived_db(tmp_path / "m2.db", rf_base_skill_id=1001002, item_count=3)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        r1 = ingest_master_snapshot(conn, m1)
        rf_eid = compute_entry_id("skill_data", "skill_id=1001999", "name")
        row1 = conn.execute(
            "SELECT source_version_id, context_sha256 FROM snapshot_entries "
            "WHERE snapshot_id = ? AND entry_id = ?;",
            (r1.snapshot_id, rf_eid),
        ).fetchone()
        assert row1 is not None
        sv1, ctx1 = int(row1[0]), str(row1[1])

        rev1 = create_revision(
            conn,
            entry_id=rf_eid,
            source_version_id=sv1,
            target_text="Skill A+",
            origin="HUMAN",
            validator_verdict="PASS",
            validator_policy_sha256="a" * 64,
        )
        transition_work_state(
            conn,
            entry_id=rf_eid,
            source_version_id=sv1,
            to_state="REVIEWED",
            actor="tester",
            reason="REVIEW",
            selected_revision_id=rev1,
        )
        transition_work_state(
            conn,
            entry_id=rf_eid,
            source_version_id=sv1,
            to_state="APPROVED",
            actor="tester",
            reason="APPROVE",
            expected_context_sha256=ctx1,
            expected_policy_sha256="a" * 64,
            approved_by="tester",
        )

        r2 = ingest_master_snapshot(conn, m2)
        assert r2.context_changed_count >= 1

        row2 = conn.execute(
            "SELECT context_sha256 FROM snapshot_entries WHERE snapshot_id = ? AND entry_id = ?;",
            (r2.snapshot_id, rf_eid),
        ).fetchone()
        assert row2 is not None
        assert str(row2[0]) != ctx1

        work2 = conn.execute(
            "SELECT workflow_state, selected_revision_id, reviewed_context_sha256, "
            "approved_by, approved_at FROM entry_work "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (rf_eid, sv1),
        ).fetchone()
        assert work2 == ("DRAFTED", rev1, None, None, None)

        ev = conn.execute(
            "SELECT from_state, to_state, reason FROM state_events "
            "WHERE entity_id = ? AND reason = 'CONTEXT_CHANGED';",
            (f"{rf_eid}:{sv1}",),
        ).fetchone()
        assert ev == ("APPROVED", "DRAFTED", "CONTEXT_CHANGED")
    finally:
        conn.close()


def test_delta_never_auto_resurrects_manually_archived_entry(tmp_path: Path) -> None:
    """PR #6 P1-3: ARCHIVED entries must stay ARCHIVED when re-observed in Master DB."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)
    m2 = build_stage2_derived_db(tmp_path / "m2.db", item_count=4)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        ingest_master_snapshot(conn, m1)
        archived_eid = compute_entry_id("item_data", "item_id=1", "item_name")

        transition_entry_presence(
            conn,
            entry_id=archived_eid,
            to_presence="ARCHIVED",
            actor="human",
            reason="MANUAL_RETIRE",
        )

        r2 = ingest_master_snapshot(conn, m2)
        assert r2.archived_preserved_count == 1
        assert r2.restored_count == 0

        pres = conn.execute(
            "SELECT presence FROM entries WHERE entry_id = ?;",
            (archived_eid,),
        ).fetchone()
        assert pres == ("ARCHIVED",)

        resurrect_events = conn.execute(
            "SELECT COUNT(*) FROM state_events "
            "WHERE entity_id = ? AND from_state = 'ARCHIVED' AND to_state = 'ACTIVE';",
            (archived_eid,),
        ).fetchone()
        assert resurrect_events == (0,)
    finally:
        conn.close()


def test_delta_observes_preparing_row_before_extraction_and_marks_failed_on_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #6 P2-5: PREPARING row and active lease MUST exist before extract_derived_v1 starts."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    bad_master = build_synthetic_derived_db(tmp_path / "drift.db", drop_table="skill_data")
    good_master = build_stage2_derived_db(tmp_path / "good.db", item_count=3)

    real_extract = extract_derived_v1
    observed_before_extract: list[tuple[int, str, str]] = []

    def _observing_extract(path, **kwargs):
        observer = open_state_db(state_db, require_latest_schema=True)
        try:
            prep_rows = observer.execute(
                "SELECT snapshot_id, status FROM master_snapshots WHERE status = 'PREPARING';"
            ).fetchall()
            lease_rows = observer.execute(
                "SELECT owner_token, snapshot_id FROM ingest_leases WHERE lease_id = 1;"
            ).fetchall()
            assert len(prep_rows) == 1
            assert len(lease_rows) == 1
            assert int(lease_rows[0][1]) == int(prep_rows[0][0])
            observed_before_extract.append(
                (int(prep_rows[0][0]), str(prep_rows[0][1]), str(lease_rows[0][0]))
            )
        finally:
            observer.close()
        return real_extract(path, **kwargs)

    monkeypatch.setattr("mimi.delta.engine.extract_derived_v1", _observing_extract)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        with pytest.raises(SchemaDriftError):
            ingest_master_snapshot(conn, bad_master, owner_token="owner-drift")

        assert observed_before_extract == [(1, "PREPARING", "owner-drift")]
        failed = conn.execute(
            "SELECT status FROM master_snapshots WHERE snapshot_id = 1;"
        ).fetchone()
        assert failed == ("FAILED",)
        assert conn.execute("SELECT COUNT(*) FROM ingest_leases;").fetchone() == (0,)

        r_ok = ingest_master_snapshot(conn, good_master, owner_token="owner-ok")
        assert observed_before_extract[-1] == (r_ok.snapshot_id, "PREPARING", "owner-ok")
        assert r_ok.noop is False
        assert conn.execute("SELECT COUNT(*) FROM ingest_leases;").fetchone() == (0,)
    finally:
        conn.close()


def test_delta_concurrent_lease_protection_and_expired_lease_takeover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #6 P1-4: Live lease blocks concurrent ingest; expired takeover blocks zombie Tx 2."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)
    m2 = build_stage2_derived_db(tmp_path / "m2.db", item_count=4)

    conn1 = open_state_db(state_db, busy_timeout_ms=100, require_latest_schema=True)
    conn2 = open_state_db(state_db, busy_timeout_ms=100, require_latest_schema=True)
    try:
        real_extract = extract_derived_v1

        observed_conn2_busy = False

        def _hook_live_collision(path, **kwargs):
            nonlocal observed_conn2_busy
            if Path(path) == m1 and not observed_conn2_busy:
                with pytest.raises(StateDBBusyError) as exc_info:
                    ingest_master_snapshot(conn2, m2, owner_token="owner-2")
                assert exc_info.value.exit_code == ExitCode.STATE_DB_BUSY
                assert exc_info.value.error_code == "INGEST_LEASE_BUSY"
                observed_conn2_busy = True
            return real_extract(path, **kwargs)

        monkeypatch.setattr("mimi.delta.engine.extract_derived_v1", _hook_live_collision)
        r1 = ingest_master_snapshot(conn1, m1, owner_token="owner-1")
        assert observed_conn2_busy is True
        assert r1.noop is False

        zombie_triggered = False

        def _hook_expired_takeover(path, **kwargs):
            nonlocal zombie_triggered
            if Path(path) == m2 and not zombie_triggered:
                zombie_triggered = True
                conn2.execute(
                    "UPDATE ingest_leases SET expires_at = '2020-01-01T00:00:00Z' "
                    "WHERE lease_id = 1;"
                )
                r2_winner = ingest_master_snapshot(conn2, m2, owner_token="owner-winner")
                assert r2_winner.noop is False
            return real_extract(path, **kwargs)

        monkeypatch.setattr("mimi.delta.engine.extract_derived_v1", _hook_expired_takeover)
        with pytest.raises(StateDBBusyError) as zombie_exc:
            ingest_master_snapshot(conn1, m2, owner_token="owner-zombie")
        assert zombie_exc.value.error_code == "INGEST_LEASE_LOST"

        statuses = conn1.execute(
            "SELECT status FROM master_snapshots ORDER BY snapshot_id ASC;"
        ).fetchall()
        assert [s[0] for s in statuses] == ["COMPLETE", "FAILED", "COMPLETE"]
    finally:
        conn1.close()
        conn2.close()


def _assert_competing_writer_is_locked(competing_conn: sqlite3.Connection) -> None:
    """Prove another connection holds SQLite's BEGIN IMMEDIATE write lock right now."""
    competing_conn.execute("PRAGMA busy_timeout = 0;")
    with pytest.raises(sqlite3.OperationalError) as exc_info:
        competing_conn.execute("BEGIN IMMEDIATE;")
    assert is_busy_error(exc_info.value)
    assert competing_conn.in_transaction is False


def test_delta_tx2_revalidates_duplicate_baseline_and_rowcount_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #6 P1-4: Directly verify Tx 2 write-lock duplicate/baseline rechecks & rowcount guard."""
    real_extract = extract_derived_v1
    real_verify_lease = delta_engine._verify_active_lease_and_preparing
    real_load_baseline = delta_engine._load_latest_complete_baseline

    # 1. Duplicate run_hash committed between Tx 1 and Tx 2 -> Tx 2 holds immediate write lock
    #    during revalidation (competing BEGIN IMMEDIATE fails BUSY) and returns noop=True.
    db_dup = tmp_path / "dup" / "mimi_state.sqlite3"
    init_state_db(db_dup)
    m1 = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)

    conn1 = open_state_db(db_dup, require_latest_schema=True)
    conn2 = open_state_db(db_dup, require_latest_schema=True)
    try:
        concurrent_id: int | None = None
        dup_lock_proven = False

        def _spy_verify_for_dup(conn: sqlite3.Connection, **kwargs):
            nonlocal dup_lock_proven
            _assert_competing_writer_is_locked(conn2)
            dup_lock_proven = True
            return real_verify_lease(conn, **kwargs)

        def _extract_then_insert_concurrent_complete(path, **kwargs):
            nonlocal concurrent_id
            bundle = real_extract(path, **kwargs)
            cur = conn2.execute(
                "INSERT INTO master_snapshots("
                "status, db_sha256, schema_fingerprint, adapter_profile, "
                "run_hash, created_at, completed_at"
                ") VALUES ('COMPLETE', ?, ?, ?, ?, '2026-12-08T00:00:00Z', "
                "'2026-12-08T00:00:01Z');",
                (
                    bundle.master_db_sha256,
                    bundle.schema_fingerprint,
                    bundle.profile_id,
                    bundle.run_hash,
                ),
            )
            concurrent_id = int(cur.lastrowid)
            return bundle

        monkeypatch.setattr(
            "mimi.delta.engine._verify_active_lease_and_preparing",
            _spy_verify_for_dup,
        )
        monkeypatch.setattr(
            "mimi.delta.engine.extract_derived_v1",
            _extract_then_insert_concurrent_complete,
        )
        r_dup = ingest_master_snapshot(conn1, m1, owner_token="owner-dup")
        assert dup_lock_proven is True
        assert r_dup.noop is True
        assert r_dup.snapshot_id == concurrent_id
        assert conn1.execute("SELECT COUNT(*) FROM ingest_leases;").fetchone() == (0,)
        assert conn1.execute(
            "SELECT COUNT(*) FROM master_snapshots WHERE status = 'PREPARING';"
        ).fetchone() == (0,)
        # Write lock was genuinely released after Tx 2 committed
        conn2.execute("BEGIN IMMEDIATE;")
        conn2.execute("ROLLBACK;")
    finally:
        conn1.close()
        conn2.close()

    # 2. Baseline loaded strictly under Tx 2's BEGIN IMMEDIATE write lock (competing writer
    #    blocked before any Tx 2 writes execute) and sees a mid-flight COMPLETE baseline.
    monkeypatch.undo()
    db_base = tmp_path / "base" / "mimi_state.sqlite3"
    init_state_db(db_base)
    m2_drop = build_stage2_derived_db(
        tmp_path / "m2_drop.db",
        drop_unit2_comment=True,
        item_count=3,
    )
    conn_b1 = open_state_db(db_base, require_latest_schema=True)
    conn_b2 = open_state_db(db_base, require_latest_schema=True)
    try:
        baseline_lock_proven = False
        injected_baseline_id: int | None = None

        def _spy_baseline(conn: sqlite3.Connection):
            nonlocal baseline_lock_proven
            assert conn.in_transaction is True
            _assert_competing_writer_is_locked(conn_b2)
            baseline_lock_proven = True
            return real_load_baseline(conn)

        def _extract_then_inject_complete_baseline(path, **kwargs):
            nonlocal injected_baseline_id
            bundle = real_extract(path, **kwargs)
            eid = compute_entry_id("unit_comments", "id=1002001", "description")
            conn_b2.execute("BEGIN IMMEDIATE;")
            cur = conn_b2.execute(
                "INSERT INTO master_snapshots("
                "status, db_sha256, schema_fingerprint, adapter_profile, "
                "run_hash, created_at, completed_at"
                ") VALUES ('COMPLETE', 'prev', 'prev', 'derived-v1', 'prev_run', "
                "'2026-12-08T00:00:00Z', '2026-12-08T00:00:01Z');"
            )
            injected_baseline_id = int(cur.lastrowid)
            conn_b2.execute(
                "INSERT INTO entries(entry_id, source_table, record_key, field_path, presence) "
                "VALUES (?, 'unit_comments', 'id=1002001', 'description', 'ACTIVE');",
                (eid,),
            )
            sv_cur = conn_b2.execute(
                "INSERT INTO source_versions("
                "entry_id, raw_text, key_text, source_sha256, placeholder_sig, tag_sig"
                ") VALUES (?, 'c', 'c', 'h', '[]', '[]');",
                (eid,),
            )
            conn_b2.execute(
                "INSERT INTO snapshot_entries("
                "snapshot_id, entry_id, source_version_id, raw_text, "
                "routing_scope, context_sha256, context_json"
                ") VALUES (?, ?, ?, 'c', 'SINGLE_UNIT', 'ctx', '{}');",
                (injected_baseline_id, eid, int(sv_cur.lastrowid)),
            )
            conn_b2.execute("COMMIT;")
            return bundle

        monkeypatch.setattr("mimi.delta.engine._load_latest_complete_baseline", _spy_baseline)
        monkeypatch.setattr(
            "mimi.delta.engine.extract_derived_v1",
            _extract_then_inject_complete_baseline,
        )
        r_base = ingest_master_snapshot(conn_b1, m2_drop, owner_token="owner-base")
        assert baseline_lock_proven is True
        assert r_base.baseline_snapshot_id == injected_baseline_id
        assert r_base.removed_count == 1
        # Write lock was genuinely released after Tx 2 committed
        conn_b2.execute("BEGIN IMMEDIATE;")
        conn_b2.execute("ROLLBACK;")
    finally:
        conn_b1.close()
        conn_b2.close()

    # 3. Final publication `UPDATE ... WHERE status = 'PREPARING'` rowcount == 1 guard
    monkeypatch.undo()
    db_rc = tmp_path / "rowcount" / "mimi_state.sqlite3"
    init_state_db(db_rc)
    conn_r1 = open_state_db(db_rc, require_latest_schema=True)
    conn_r2 = open_state_db(db_rc, require_latest_schema=True)
    try:

        def _extract_and_flip_status_externally(path, **kwargs):
            bundle = real_extract(path, **kwargs)
            conn_r2.execute(
                "UPDATE master_snapshots SET status = 'FAILED' WHERE status = 'PREPARING';"
            )
            return bundle

        # Bypass pre-check so execution reaches the final UPDATE ... WHERE status = 'PREPARING'
        monkeypatch.setattr(
            "mimi.delta.engine._verify_active_lease_and_preparing",
            lambda *_a, **_kw: None,
        )
        monkeypatch.setattr(
            "mimi.delta.engine.extract_derived_v1",
            _extract_and_flip_status_externally,
        )

        with pytest.raises(StateDBBusyError) as rc_exc:
            ingest_master_snapshot(conn_r1, m1, owner_token="owner-rc")

        assert rc_exc.value.error_code == "INGEST_LEASE_LOST"
        assert "expected status='PREPARING'" in str(rc_exc.value)
        assert conn_r1.execute("SELECT COUNT(*) FROM snapshot_entries;").fetchone() == (0,)
        assert conn_r1.execute(
            "SELECT status FROM master_snapshots WHERE snapshot_id = 1;"
        ).fetchone() == ("FAILED",)
    finally:
        conn_r1.close()
        conn_r2.close()


def test_delta_post_ingest_detects_foreign_key_violation(tmp_path: Path) -> None:
    """PR #6 P2-1: Post-ingest PRAGMA foreign_key_check catches pre-existing FK corruption."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)

    raw = sqlite3.connect(str(state_db))
    try:
        raw.execute("PRAGMA foreign_keys = OFF;")
        raw.execute(
            "INSERT INTO entry_unit_links(snapshot_id, entry_id, unit_id, relation_type) "
            "VALUES (999, 'missing', 999999, 'unit_data');"
        )
        raw.commit()
    finally:
        raw.close()

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        with pytest.raises(CorruptStateDBError) as exc_info:
            ingest_master_snapshot(conn, master)
        assert exc_info.value.exit_code == ExitCode.CORRUPT_STATE_OR_CONFIG
        assert exc_info.value.error_code == "POST_INGEST_FK_FAILED"
    finally:
        conn.close()


def test_delta_ingest_idempotent_noop_and_preparing_sweep(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=5)

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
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

        crashed_status = conn.execute(
            "SELECT status FROM master_snapshots WHERE run_hash = 'crashed';"
        ).fetchone()
        assert crashed_status == ("FAILED",)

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
                validator_verdict="PASS",
                validator_policy_sha256="a" * 64,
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
                expected_context_sha256=str(
                    conn.execute(
                        "SELECT context_sha256 FROM snapshot_entries "
                        "WHERE snapshot_id=? AND entry_id=?",
                        (r1.snapshot_id, eid),
                    ).fetchone()[0]
                ),
                expected_policy_sha256="a" * 64,
                approved_by="tester",
            )
            return sv_id, rev_id

        comment_sv1, comment_rev1 = _approve(comment_eid, "Hello\nNice to meet you")
        skill_sv1, skill_rev1 = _approve(skill_eid, "Skill A")

        m2 = build_stage2_derived_db(
            tmp_path / "m2.db",
            raw_newline_style="lf",
            share_unit1_skill=True,
            drop_unit2_comment=True,
            item_count=5,
        )
        r2 = ingest_master_snapshot(conn, m2)
        assert r2.raw_drift_count == 1
        assert r2.context_changed_count >= 2
        assert r2.removed_count == 1

        c_work = conn.execute(
            "SELECT workflow_state, selected_revision_id FROM entry_work "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (comment_eid, comment_sv1),
        ).fetchone()
        assert c_work == ("APPROVED", comment_rev1)

        s_work = conn.execute(
            "SELECT workflow_state, selected_revision_id FROM entry_work "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (skill_eid, skill_sv1),
        ).fetchone()
        assert s_work == ("DRAFTED", skill_rev1)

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

        removed_rows = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE presence = 'REMOVED';"
        ).fetchone()
        assert removed_rows == (0,)
        failed_snaps = conn.execute(
            "SELECT COUNT(*) FROM master_snapshots WHERE status = 'FAILED';"
        ).fetchone()
        assert failed_snaps == (1,)

        r2 = ingest_master_snapshot(conn, m2_drop, allow_mass_removal=True)
        assert r2.removed_count == 12
        removed_after = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE presence = 'REMOVED';"
        ).fetchone()
        assert removed_after == (12,)
    finally:
        conn.close()


def test_state_transitions_enforce_review_gate_and_atomic_audit_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #6 P1-2 & P2-6: Block DRAFTED -> APPROVED; rollback standalone and nested SAVEPOINT."""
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

        rev1 = create_revision(
            conn,
            entry_id=eid1,
            source_version_id=sv1,
            target_text="Item 1",
            origin="AI_DRAFT",
            validator_verdict="PASS",
            validator_policy_sha256="a" * 64,
        )
        transition_work_state(
            conn,
            entry_id=eid1,
            source_version_id=sv1,
            to_state="DRAFTED",
            actor="ai",
            reason="DRAFT",
            selected_revision_id=rev1,
        )

        # P1-2: Direct DRAFTED -> APPROVED MUST fail (mandatory REVIEWED gate)
        with pytest.raises(IllegalStateTransitionError) as exc_bypass:
            transition_work_state(
                conn,
                entry_id=eid1,
                source_version_id=sv1,
                to_state="APPROVED",
                actor="tester",
                reason="BYPASS_REVIEW",
                selected_revision_id=rev1,
            )
        assert exc_bypass.value.exit_code == ExitCode.CLI_USAGE_ERROR

        # P2-6 (standalone): Audit failure rolls back workflow UPDATE
        def _boom_audit(*args, **kwargs):
            raise RuntimeError("simulated audit write failure")

        monkeypatch.setattr("mimi.state.transitions.record_state_event", _boom_audit)
        with pytest.raises(RuntimeError, match="simulated audit write failure"):
            transition_work_state(
                conn,
                entry_id=eid1,
                source_version_id=sv1,
                to_state="REVIEWED",
                actor="reviewer",
                reason="REVIEW",
                selected_revision_id=rev1,
            )
        assert conn.execute(
            "SELECT workflow_state FROM entry_work WHERE entry_id = ? AND source_version_id = ?;",
            (eid1, sv1),
        ).fetchone() == ("DRAFTED",)

        # P2-6 (nested SAVEPOINT): Audit failure inside caller's outer tx rolls back ONLY
        # the nested transition while preserving the caller's outer transaction writes.
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("INSERT INTO schema_meta(key, value) VALUES ('outer_tx_marker', 'preserved');")
        with pytest.raises(RuntimeError, match="simulated audit write failure"):
            transition_work_state(
                conn,
                entry_id=eid1,
                source_version_id=sv1,
                to_state="REVIEWED",
                actor="reviewer",
                reason="NESTED_REVIEW",
                selected_revision_id=rev1,
            )
        with pytest.raises(RuntimeError, match="simulated audit write failure"):
            transition_entry_presence(
                conn,
                entry_id=eid1,
                to_presence="ARCHIVED",
                actor="human",
                reason="NESTED_ARCHIVE",
            )
        assert conn.in_transaction is True
        conn.execute("COMMIT;")
        monkeypatch.undo()

        assert conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'outer_tx_marker';"
        ).fetchone() == ("preserved",)
        assert conn.execute(
            "SELECT workflow_state FROM entry_work WHERE entry_id = ? AND source_version_id = ?;",
            (eid1, sv1),
        ).fetchone() == ("DRAFTED",)
        assert conn.execute(
            "SELECT presence FROM entries WHERE entry_id = ?;", (eid1,)
        ).fetchone() == ("ACTIVE",)

        # Legitimate sequence DRAFTED -> REVIEWED -> APPROVED succeeds
        transition_work_state(
            conn,
            entry_id=eid1,
            source_version_id=sv1,
            to_state="REVIEWED",
            actor="reviewer",
            reason="REVIEW",
            selected_revision_id=rev1,
        )
        transition_work_state(
            conn,
            entry_id=eid1,
            source_version_id=sv1,
            to_state="APPROVED",
            actor="human",
            reason="APPROVE",
            expected_context_sha256=str(
                conn.execute(
                    "SELECT context_sha256 FROM snapshot_entries "
                    "WHERE snapshot_id=? AND entry_id=?",
                    (r1.snapshot_id, eid1),
                ).fetchone()[0]
            ),
            expected_policy_sha256="a" * 64,
            approved_by="human",
        )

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
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE entry_work SET selected_revision_id = ? "
                "WHERE entry_id = ? AND source_version_id = ?;",
                (rev_on_eid2, eid1, sv1),
            )
    finally:
        conn.close()


def test_export_jsonl_writes_deterministic_records_and_protects_state_db(tmp_path: Path) -> None:
    """PR #6 P1-1: Export API must refuse overwriting open State DB and its SQLite sidecars."""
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

        for forbidden in (
            state_db,
            Path(f"{state_db}-wal"),
            Path(f"{state_db}-shm"),
            Path(f"{state_db}-journal"),
        ):
            with pytest.raises(CliUsageError) as exc_info:
                export_snapshot_jsonl(conn, forbidden)
            assert exc_info.value.exit_code == ExitCode.CLI_USAGE_ERROR
            assert exc_info.value.error_code == "EXPORT_OVERWRITES_STATE_DB"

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
