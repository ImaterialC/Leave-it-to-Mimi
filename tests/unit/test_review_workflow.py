"""Review/approval/state lifecycle tests using synthetic State DB rows."""

from __future__ import annotations

import json

import pytest

from mimi.exit_codes import CliUsageError, IllegalStateTransitionError, WorkflowValidationError
from mimi.state.transitions import create_revision
from mimi.workflow.batch_builder import create_batches, finish_batch_artifacts
from mimi.workflow.glossary_matcher import load_workflow_configs, validator_policy_sha256
from mimi.workflow.review import (
    _parse_review,
    approve_batch,
    approve_entry,
    approve_seed_run,
    archive_entry,
    review_import,
)
from tests.unit.workflow_fixtures import make_workflow_db


def _make_imported_batch(conn, tmp_path, *, state="REVIEWED", policy=None):
    configs = load_workflow_configs()
    conn.execute("BEGIN IMMEDIATE")
    created, _warnings, staged = create_batches(
        conn,
        workspace=tmp_path / "workspace",
        snapshot_id=None,
        config=configs,
    )
    conn.commit()
    finish_batch_artifacts(staged)
    batch_id = created["batches_created"][0]["batch_id"]
    revision = create_revision(
        conn,
        entry_id="e1",
        source_version_id=1,
        target_text="translated",
        origin="AI_DRAFT",
        validator_verdict="PASS",
        validator_policy_sha256=policy or validator_policy_sha256(configs),
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state=?,selected_revision_id=?,"
        "reviewed_context_sha256='ctx1' WHERE entry_id='e1'",
        (state, revision),
    )
    conn.execute(
        "UPDATE batch_items SET status='PASSED',revision_id=? WHERE batch_id=?",
        (revision, batch_id),
    )
    conn.execute("UPDATE batches SET status='IMPORTED' WHERE batch_id=?", (batch_id,))
    conn.commit()
    return batch_id, revision, configs


def _make_seed_run(conn, *, created_at="2026-12-12T00:00:00Z"):
    cursor = conn.execute(
        "INSERT INTO seed_runs(snapshot_id,tl_fingerprint_sha256,mode,created_at,summary_json) "
        "VALUES(1,?,'APPLY',?,'{}')",
        ("f" * 64, created_at),
    )
    return int(cursor.lastrowid)


def test_review_note_requires_string_and_approve_decision_is_forbidden():
    with pytest.raises(WorkflowValidationError):
        _parse_review('[{"entry_id":"e","decision":"PASS","note":5}]')
    with pytest.raises(CliUsageError):
        _parse_review('[{"entry_id":"e","decision":"APPROVE"}]')


def test_review_pass_reuses_current_valid_revision_and_records_event(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    configs = load_workflow_configs()
    policy = validator_policy_sha256(configs)
    revision = create_revision(
        conn,
        entry_id="e1",
        source_version_id=1,
        target_text="simple",
        origin="AI_DRAFT",
        validator_verdict="PASS",
        validator_policy_sha256=policy,
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='DRAFTED',selected_revision_id=? WHERE entry_id='e1'",
        (revision,),
    )
    conn.commit()
    summary, _ = review_import(
        conn, payload='[{"entry_id":"e1","decision":"PASS"}]', role="chatgpt", configs=configs
    )
    assert summary["results"][0]["revision_id"] == revision
    assert conn.execute(
        "SELECT workflow_state,reviewed_context_sha256 FROM entry_work WHERE entry_id='e1'"
    ).fetchone() == ("REVIEWED", "ctx1")
    assert (
        conn.execute("SELECT COUNT(*) FROM review_events WHERE decision='PASS'").fetchone()[0] == 1
    )


def test_review_failure_anchors_fail_revision_and_flags(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "3"}])
    revision = create_revision(
        conn, entry_id="e1", source_version_id=1, target_text="3", origin="AI_DRAFT"
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='DRAFTED',selected_revision_id=? WHERE entry_id='e1'",
        (revision,),
    )
    conn.commit()
    with pytest.raises(WorkflowValidationError):
        review_import(
            conn,
            payload='[{"entry_id":"e1","decision":"FIX","translation":"3 \\u3042"}]',
            role="human",
            configs=load_workflow_configs(),
        )
    row = conn.execute(
        "SELECT ew.workflow_state,ew.selected_revision_id,r.validator_verdict FROM entry_work ew "
        "JOIN revisions r ON r.revision_id=ew.selected_revision_id WHERE ew.entry_id='e1'"
    ).fetchone()
    assert row[0] == "FLAGGED" and row[2] == "FAIL"


def test_approve_requires_reviewed_state_and_current_context(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    configs = load_workflow_configs()
    revision = create_revision(
        conn,
        entry_id="e1",
        source_version_id=1,
        target_text="simple",
        origin="AI_DRAFT",
        validator_verdict="PASS",
        validator_policy_sha256=validator_policy_sha256(configs),
    )
    conn.execute("UPDATE entry_work SET selected_revision_id=? WHERE entry_id='e1'", (revision,))
    conn.commit()
    with pytest.raises(IllegalStateTransitionError):
        approve_entry(
            conn, "e1", 1, approved_by="maintainer", policy_hash=validator_policy_sha256(configs)
        )
    conn.execute(
        "UPDATE entry_work SET workflow_state='REVIEWED',reviewed_context_sha256='ctx1' "
        "WHERE entry_id='e1'"
    )
    conn.commit()
    approve_entry(
        conn, "e1", 1, approved_by="maintainer", policy_hash=validator_policy_sha256(configs)
    )
    assert conn.execute(
        "SELECT workflow_state,approved_by FROM entry_work WHERE entry_id='e1'"
    ).fetchone() == ("APPROVED", "maintainer")


def test_unarchive_rejects_removed_and_demotes_stale_review(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain", "presence": "REMOVED"}])
    with pytest.raises(CliUsageError):
        archive_entry(conn, "e1", reason="restore", unarchive=True)
    conn.execute("UPDATE entries SET presence='ARCHIVED' WHERE entry_id='e1'")
    revision = create_revision(
        conn,
        entry_id="e1",
        source_version_id=1,
        target_text="simple",
        origin="AI_DRAFT",
        validator_verdict="PASS",
        validator_policy_sha256=validator_policy_sha256(load_workflow_configs()),
    )
    conn.execute(
        (
            "UPDATE entry_work SET workflow_state='REVIEWED',selected_rev"
            "ision_id=?,reviewed_context_sha256=NULL WHERE entry_id='e1'"
        ),
        (revision,),
    )
    conn.commit()
    result = archive_entry(conn, "e1", reason="restore", unarchive=True)
    assert result["workflow_state"] == "DRAFTED"
    assert (
        conn.execute("SELECT presence FROM entries WHERE entry_id='e1'").fetchone()[0] == "ACTIVE"
    )


@pytest.mark.parametrize(
    ("key", "target", "expected_batch", "expected_verdict"),
    [
        ("plain", "translated", "IMPORTED", "PASS"),
        ("3", "4", "REPAIR_NEEDED", "FAIL"),
    ],
)
def test_review_pass_batch_binding_and_failure_repair_transition(
    tmp_path, key, target, expected_batch, expected_verdict
):
    table = "skill_data" if key == "3" else "tips"
    conn = make_workflow_db(
        tmp_path, [{"entry_id": "e1", "key": key, "source_table": table}]
    )
    configs = load_workflow_configs()
    try:
        conn.execute("BEGIN IMMEDIATE")
        created, _warnings, staged = create_batches(
            conn,
            workspace=tmp_path / "workspace",
            snapshot_id=None,
            config=configs,
        )
        conn.commit()
        finish_batch_artifacts(staged)
        batch_id = created["batches_created"][0]["batch_id"]
        revision = create_revision(
            conn,
            entry_id="e1",
            source_version_id=1,
            target_text=target,
            origin="AI_DRAFT",
            validator_verdict="PASS",
            validator_policy_sha256="stale-policy",
        )
        conn.execute(
            "UPDATE entry_work SET workflow_state='DRAFTED',selected_revision_id=? "
            "WHERE entry_id='e1'",
            (revision,),
        )
        conn.execute(
            "UPDATE batch_items SET status='PASSED',revision_id=? WHERE batch_id=?",
            (revision, batch_id),
        )
        conn.execute("UPDATE batches SET status='IMPORTED' WHERE batch_id=?", (batch_id,))
        conn.commit()
        payload = '[{"entry_id":"e1","decision":"PASS"}]'
        if expected_verdict == "PASS":
            result, _warnings = review_import(
                conn, payload=payload, role="chatgpt", configs=configs, batch_id=batch_id
            )
            assert result["results"][0]["revision_id"] != revision
        else:
            with pytest.raises(WorkflowValidationError):
                review_import(
                    conn, payload=payload, role="chatgpt", configs=configs, batch_id=batch_id
                )
        status, item_status, selected = conn.execute(
            "SELECT b.status,bi.status,ew.selected_revision_id FROM batches b "
            "JOIN batch_items bi ON bi.batch_id=b.batch_id "
            "JOIN entry_work ew ON ew.entry_id=bi.entry_id WHERE b.batch_id=?",
            (batch_id,),
        ).fetchone()
        assert status == expected_batch
        assert item_status == ("PASSED" if expected_verdict == "PASS" else "FAILED")
        assert conn.execute(
            "SELECT validator_verdict FROM revisions WHERE revision_id=?", (selected,)
        ).fetchone()[0] == expected_verdict
    finally:
        conn.close()


def test_review_fix_batch_pass_updates_revision_and_completes_repair(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    configs = load_workflow_configs()
    conn.execute("BEGIN IMMEDIATE")
    created, _warnings, staged = create_batches(
        conn,
        workspace=tmp_path / "workspace",
        snapshot_id=None,
        config=configs,
    )
    conn.commit()
    finish_batch_artifacts(staged)
    batch_id = created["batches_created"][0]["batch_id"]
    failed_revision = create_revision(
        conn,
        entry_id="e1",
        source_version_id=1,
        target_text="old",
        origin="AI_DRAFT",
        validator_verdict="FAIL",
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='FLAGGED',selected_revision_id=? "
        "WHERE entry_id='e1'",
        (failed_revision,),
    )
    conn.execute(
        "UPDATE batch_items SET status='FAILED',revision_id=? WHERE batch_id=?",
        (failed_revision, batch_id),
    )
    conn.execute(
        "UPDATE batches SET status='REPAIR_NEEDED' WHERE batch_id=?", (batch_id,)
    )
    conn.commit()
    result, _warnings = review_import(
        conn,
        payload='[{"entry_id":"e1","decision":"FIX","translation":"translated"}]',
        role="human",
        configs=configs,
        batch_id=batch_id,
    )
    revision_id = result["results"][0]["revision_id"]
    assert conn.execute(
        "SELECT status,revision_id FROM batch_items WHERE batch_id=?", (batch_id,)
    ).fetchone() == ("PASSED", revision_id)
    assert conn.execute("SELECT status FROM batches WHERE batch_id=?", (batch_id,)).fetchone()[
        0
    ] == "IMPORTED"
    assert conn.execute(
        "SELECT validator_verdict FROM revisions WHERE revision_id=?", (revision_id,)
    ).fetchone()[0] == "PASS"
    conn.close()


@pytest.mark.parametrize("decision", ["ESCALATE", "FLAG"])
def test_escalate_and_flag_are_successful_review_decisions(tmp_path, decision):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    revision = create_revision(
        conn, entry_id="e1", source_version_id=1, target_text="plain", origin="AI_DRAFT"
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='DRAFTED',selected_revision_id=? "
        "WHERE entry_id='e1'",
        (revision,),
    )
    conn.commit()
    summary, _warnings = review_import(
        conn,
        payload=json.dumps([{"entry_id": "e1", "decision": decision, "note": "check"}]),
        role="qwen",
        configs=load_workflow_configs(),
    )
    assert summary["results"][0]["decision"] == decision
    assert conn.execute(
        "SELECT workflow_state FROM entry_work WHERE entry_id='e1'"
    ).fetchone()[0] == "FLAGGED"
    assert conn.execute(
        "SELECT decision FROM review_events WHERE entry_id='e1'"
    ).fetchone()[0] == decision
    conn.close()


def test_human_review_waiver_is_audited_on_revision_review_and_state(tmp_path):
    conn = make_workflow_db(
        tmp_path, [{"entry_id": "e1", "key": "3", "source_table": "skill_data"}]
    )
    revision = create_revision(
        conn, entry_id="e1", source_version_id=1, target_text="4", origin="AI_DRAFT"
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='DRAFTED',selected_revision_id=? "
        "WHERE entry_id='e1'",
        (revision,),
    )
    conn.commit()
    summary, _warnings = review_import(
        conn,
        payload='[{"entry_id":"e1","decision":"FIX","translation":"4"}]',
        role="human",
        configs=load_workflow_configs(),
        waiver_gates={"G5"},
        waiver_reason="human checked the numeric exception",
    )
    new_revision = summary["results"][0]["revision_id"]
    verdict, report = conn.execute(
        "SELECT validator_verdict,validator_report_json FROM revisions WHERE revision_id=?",
        (new_revision,),
    ).fetchone()
    assert verdict == "PASS"
    assert "G5_NUMERIC_OR_UNIT_MISMATCH" in json.loads(report)["waived"]
    assert conn.execute(
        "SELECT reviewer_role,decision,note FROM review_events WHERE revision_id=?",
        (new_revision,),
    ).fetchone() == ("HUMAN", "FIX", "human checked the numeric exception")
    event = conn.execute(
        "SELECT detail_json FROM state_events WHERE entity_type='entry_work' "
        "AND entity_id='e1:1' ORDER BY event_id DESC LIMIT 1"
    ).fetchone()
    assert json.loads(event[0])["waiver_reason"] == "human checked the numeric exception"
    conn.close()


def test_approve_batch_skipped_item_warning_is_top_level_cli_envelope(tmp_path, capsys):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    batch_id, _revision, _configs = _make_imported_batch(conn, tmp_path)
    conn.execute("UPDATE entries SET presence='ARCHIVED' WHERE entry_id='e1'")
    conn.commit()
    conn.close()
    from mimi.cli import main

    result = main(
        [
            "--json",
            "--workspace",
            str(tmp_path / "workspace"),
            "--state-db",
            str(tmp_path / "state.sqlite3"),
            "approve",
            "--batch-id",
            str(batch_id),
        ]
    )
    envelope = json.loads(capsys.readouterr().out)
    assert result == 0
    assert envelope["warnings"][0]["code"] == "BATCH_APPROVAL_ITEM_SKIPPED"
    assert "warnings" not in envelope["summary"]


@pytest.mark.parametrize(
    ("state", "policy", "error_type"),
    [("DRAFTED", None, IllegalStateTransitionError),
     ("REVIEWED", "stale-policy", WorkflowValidationError)],
)
def test_approve_batch_distinguishes_illegal_state_from_stale_policy(
    tmp_path, state, policy, error_type
):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    batch_id, _revision, configs = _make_imported_batch(
        conn, tmp_path, state=state, policy=policy
    )
    with pytest.raises(error_type):
        approve_batch(
            conn,
            batch_id,
            approved_by="maintainer",
            policy_hash=validator_policy_sha256(configs),
        )
    conn.close()


def test_unarchive_reconciles_nonreview_context_and_records_event(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    conn.execute(
        "UPDATE entries SET presence='ARCHIVED' WHERE entry_id='e1'"
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='DRAFTED',context_sha256='stale' "
        "WHERE entry_id='e1'"
    )
    conn.commit()
    result = archive_entry(conn, "e1", reason="restore source", unarchive=True)
    assert result["workflow_state"] == "DRAFTED"
    assert conn.execute(
        "SELECT context_sha256 FROM entry_work WHERE entry_id='e1'"
    ).fetchone()[0] == "ctx1"
    assert conn.execute(
        "SELECT reason FROM state_events WHERE entity_type='entry_work' "
        "AND entity_id='e1:1' ORDER BY event_id DESC LIMIT 1"
    ).fetchone()[0] == "UNARCHIVE_CONTEXT_RECONCILED"
    conn.close()


def test_approve_seed_run_counts_and_skips_stale_policy_rows(tmp_path):
    conn = make_workflow_db(
        tmp_path,
        [
            {"entry_id": "current", "key": "one"},
            {"entry_id": "stale", "key": "two"},
            {"entry_id": "flagged", "key": "three"},
            {"entry_id": "approved", "key": "four"},
        ],
    )
    configs = load_workflow_configs()
    policy = validator_policy_sha256(configs)
    run_id = _make_seed_run(conn)
    for eid, state, row_policy in (
        ("current", "REVIEWED", policy),
        ("stale", "REVIEWED", "stale-policy"),
        ("flagged", "FLAGGED", policy),
        ("approved", "APPROVED", policy),
    ):
        revision = create_revision(
            conn,
            entry_id=eid,
            source_version_id=int({"current": 1, "stale": 2, "flagged": 3, "approved": 4}[eid]),
            target_text="translation",
            origin="PRICONNERE_SEED",
            validator_verdict="PASS",
            validator_policy_sha256=row_policy,
            agent_role="SEEDER",
            seed_run_id=run_id,
        )
        conn.execute(
            "UPDATE entry_work SET workflow_state=?,selected_revision_id=?,"
            "reviewed_context_sha256=?,approved_by=?,approved_at=? WHERE entry_id=?",
            (
                state,
                revision,
                f"ctx{ {'current': 1, 'stale': 2, 'flagged': 3, 'approved': 4}[eid] }"
                if state in {"REVIEWED", "APPROVED"}
                else None,
                "maintainer" if state == "APPROVED" else None,
                "2026-12-12T00:00:00Z" if state == "APPROVED" else None,
                eid,
            ),
        )
    conn.commit()
    summary = approve_seed_run(
        conn,
        run_id,
        approved_by="maintainer",
        policy_hash=policy,
        spot_check_note="spot checked one seed",
    )
    assert summary == {
        "seed_run_id": run_id,
        "approved_count": 1,
        "flagged_count": 1,
        "already_approved_count": 1,
        "skipped_count": 1,
    }
    states = {
        row[0]: row[1]
        for row in conn.execute("SELECT entry_id,workflow_state FROM entry_work")
    }
    assert states == {
        "current": "APPROVED",
        "stale": "REVIEWED",
        "flagged": "FLAGGED",
        "approved": "APPROVED",
    }
    assert conn.execute(
        "SELECT COUNT(*) FROM review_events WHERE decision='APPROVE' AND entry_id='current'"
    ).fetchone()[0] == 1
    audit = conn.execute(
        "SELECT reason,detail_json FROM state_events WHERE entity_type='seed_run' "
        "AND entity_id=?",
        (str(run_id),),
    ).fetchone()
    assert audit[0] == "MANDATORY_SPOT_CHECK"
    assert json.loads(audit[1])["approved_count"] == 1


def test_approve_seed_run_unknown_id_and_zero_eligible_noop(tmp_path):
    conn = make_workflow_db(tmp_path, [])
    configs = load_workflow_configs()
    policy = validator_policy_sha256(configs)
    with pytest.raises(CliUsageError) as missing:
        approve_seed_run(
            conn,
            999,
            approved_by="maintainer",
            policy_hash=policy,
            spot_check_note="checked",
        )
    assert missing.value.error_code == "SEED_RUN_NOT_FOUND"
    run_id = _make_seed_run(conn)
    summary = approve_seed_run(
        conn,
        run_id,
        approved_by="maintainer",
        policy_hash=policy,
        spot_check_note="checked empty run",
    )
    assert summary == {
        "seed_run_id": run_id,
        "approved_count": 0,
        "flagged_count": 0,
        "already_approved_count": 0,
        "skipped_count": 0,
    }
    assert conn.execute(
        "SELECT reason FROM state_events WHERE entity_type='seed_run' AND entity_id=?",
        (str(run_id),),
    ).fetchone()[0] == "MANDATORY_SPOT_CHECK"
    conn.close()
