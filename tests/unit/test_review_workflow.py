"""Review/approval/state lifecycle tests using synthetic State DB rows."""

from __future__ import annotations

import pytest

from mimi.exit_codes import CliUsageError, IllegalStateTransitionError, WorkflowValidationError
from mimi.state.transitions import create_revision
from mimi.workflow.glossary_matcher import load_workflow_configs, validator_policy_sha256
from mimi.workflow.review import _parse_review, approve_entry, archive_entry, review_import
from tests.unit.workflow_fixtures import make_workflow_db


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
