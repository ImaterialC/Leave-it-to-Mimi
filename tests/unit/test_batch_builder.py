"""Synthetic batch eligibility, newline safety, bounds, and retry tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from mimi.exit_codes import WorkflowValidationError
from mimi.state.transitions import create_revision
from mimi.workflow.batch_builder import create_batches, finish_batch_artifacts, import_batch
from mimi.workflow.glossary_matcher import load_workflow_configs
from tests.unit.workflow_fixtures import make_workflow_db


def _create(conn, workspace: Path, max_batches=None):
    conn.execute("BEGIN IMMEDIATE")
    summary, warnings, staged = create_batches(
        conn,
        workspace=workspace,
        snapshot_id=None,
        config=load_workflow_configs(),
        max_batches=max_batches,
    )
    conn.commit()
    finish_batch_artifacts(staged)
    return summary, warnings


def test_multiline_master_entries_are_packable_and_warning_shapes_are_v1(tmp_path: Path):
    conn = make_workflow_db(tmp_path, [{"key": "line one\nline two\tend"}])
    try:
        summary, warnings = _create(conn, tmp_path / "workspace")
        assert summary["batches_created"][0]["entry_count"] == 1
        assert "line one\nline two\tend" in (
            tmp_path / "workspace" / "batches" / "1" / "prompt_translate_gemini.md"
        ).read_text(encoding="utf-8")
        assert all(set(item) == {"code", "message", "detail"} for item in warnings)
    finally:
        conn.close()


def test_size_cap_splits_budget_bound_scopes_and_oversized_entry_warns(tmp_path: Path):
    conn = make_workflow_db(
        tmp_path,
        [{"entry_id": f"e{i:03}", "key": "x" * 600} for i in range(100)]
        + [{"entry_id": "too-large", "key": "z" * 12001}],
    )
    try:
        summary, warnings = _create(conn, tmp_path / "workspace")
        assert [batch["entry_count"] for batch in summary["batches_created"]] == [20] * 5
        oversized = [
            warning for warning in warnings if warning["code"] == "OVERSIZED_ENTRY_MANUAL_REQUIRED"
        ]
        assert len(oversized) == 1
        assert oversized[0]["detail"]["source_codepoints"] == 12001
    finally:
        conn.close()


def test_imported_passed_entries_are_not_rebatched_but_skipped_items_are(tmp_path: Path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "A"}])
    try:
        summary, _ = _create(conn, tmp_path / "workspace")
        batch_id = summary["batches_created"][0]["batch_id"]
        revision = create_revision(
            conn, entry_id="e1", source_version_id=1, target_text="A", origin="AI_DRAFT"
        )
        conn.execute(
            "UPDATE entry_work SET selected_revision_id=? "
            "WHERE entry_id='e1' AND source_version_id=1",
            (revision,),
        )
        conn.execute(
            "UPDATE batch_items SET status='PASSED',revision_id=? "
            "WHERE batch_id=? AND entry_id='e1'",
            (revision, batch_id),
        )
        conn.execute("UPDATE batches SET status='IMPORTED' WHERE batch_id=?", (batch_id,))
        conn.commit()
        no_new, _ = _create(conn, tmp_path / "workspace")
        assert no_new["batches_created"] == []
        conn.execute("UPDATE batches SET status='OPEN' WHERE batch_id=?", (batch_id,))
        conn.execute("UPDATE batch_items SET status='SKIPPED' WHERE batch_id=?", (batch_id,))
        conn.commit()
        repacked, _ = _create(conn, tmp_path / "workspace")
        assert len(repacked["batches_created"]) == 1
    finally:
        conn.close()


def test_retry_preconditions_are_fail_closed_and_human_resolution_is_not_capped(tmp_path: Path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "A"}])
    try:
        summary, _ = _create(conn, tmp_path / "workspace")
        batch_id = summary["batches_created"][0]["batch_id"]
        failed_revision = create_revision(
            conn,
            entry_id="e1",
            source_version_id=1,
            target_text="A",
            origin="AI_DRAFT",
            validator_verdict="FAIL",
        )
        conn.execute(
            "UPDATE batches SET status='REPAIR_NEEDED',retry_count=2 WHERE batch_id=?", (batch_id,)
        )
        conn.execute(
            "UPDATE batch_items SET status='FAILED',revision_id=? WHERE batch_id=?",
            (failed_revision, batch_id),
        )
        conn.commit()
        with pytest.raises(WorkflowValidationError):
            import_batch(
                conn,
                batch_id=batch_id,
                payload='[{"entry_id":"e1","translation":"A"}]',
                origin="ai",
                retry=False,
                config=load_workflow_configs(),
                workspace=tmp_path / "workspace",
            )
        conn.execute("UPDATE batches SET retry_count=1 WHERE batch_id=?", (batch_id,))
        conn.commit()
        with pytest.raises(WorkflowValidationError) as failure:
            import_batch(
                conn,
                batch_id=batch_id,
                payload='[{"entry_id":"e1","translation":"3 \\u3042"}]',
                origin="ai",
                retry=True,
                config=load_workflow_configs(),
                workspace=tmp_path / "workspace",
            )
        assert failure.value.summary["retry_count"] == 2
        assert failure.value.summary["failed"]
        assert "repair_prompt" not in failure.value.artifacts
        assert any(
            item["code"] == "HUMAN_RESOLUTION_REQUIRED" for item in failure.value.warnings
        )
        human_result, _, human_staged = import_batch(
            conn,
            batch_id=batch_id,
            payload='[{"entry_id":"e1","translation":"A"}]',
            origin="human",
            retry=False,
            config=load_workflow_configs(),
            workspace=tmp_path / "workspace",
        )
        assert human_result["status"] == "IMPORTED"
        assert not human_staged
        assert (
            conn.execute(
                "SELECT retry_count FROM batches WHERE batch_id=?", (batch_id,)
            ).fetchone()[0]
            == 2
        )
    finally:
        conn.close()
