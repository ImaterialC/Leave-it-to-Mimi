"""Synthetic batch eligibility, newline safety, bounds, and retry tests."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from mimi.exit_codes import CliUsageError, WorkflowValidationError
from mimi.state.transitions import create_revision
from mimi.workflow.batch_builder import (
    create_batches,
    finish_batch_artifacts,
    import_batch,
)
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


def test_unencodable_keys_are_skipped_without_aborting_sibling_batches(tmp_path: Path):
    conn = make_workflow_db(
        tmp_path,
        [
            {"entry_id": "r-prefix", "key": "r:rule"},
            {"entry_id": "double-slash", "key": "a//b"},
            {"entry_id": "encoded-equals", "key": "a%3Db"},
            {"entry_id": "valid", "key": "safe key"},
        ],
    )
    try:
        summary, warnings = _create(conn, tmp_path / "workspace")
        assert [item["entry_count"] for item in summary["batches_created"]] == [1]
        assert [item["code"] for item in warnings] == ["UNENCODABLE_KEY_SKIPPED"] * 3
        assert all(set(item) == {"code", "message", "detail"} for item in warnings)
        assert {item["detail"]["entry_id"] for item in warnings} == {
            "r-prefix",
            "double-slash",
            "encoded-equals",
        }
    finally:
        conn.close()


def test_batch_create_lock_contention_is_exit8_with_v1_json(
    tmp_path: Path, capsys, monkeypatch
):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "safe"}])
    conn.close()
    state_path = tmp_path / "state.sqlite3"
    locker = sqlite3.connect(state_path, timeout=0.01, isolation_level=None)
    try:
        locker.execute("BEGIN IMMEDIATE")
        monkeypatch.setenv("MIMI_STATE_BUSY_TIMEOUT_MS", "10")
        from mimi.cli import main

        code = main(
            [
                "--json",
                "--workspace",
                str(tmp_path / "workspace"),
                "--state-db",
                str(state_path),
                "batch",
                "create",
            ]
        )
        envelope = json.loads(capsys.readouterr().out)
        assert code == 8
        assert envelope["contract_version"] == 1
        assert envelope["exit_code"] == 8
        assert envelope["errors"][0]["code"] == "STATE_DB_BUSY"
    finally:
        locker.rollback()
        locker.close()


def test_status_regeneration_omits_repair_prompt_for_human_failure(tmp_path: Path, capsys):
    conn = make_workflow_db(tmp_path, [{"entry_id": "human", "key": "safe"}])
    workspace = tmp_path / "workspace"
    try:
        created, _ = _create(conn, workspace)
        batch_id = created["batches_created"][0]["batch_id"]
        revision = create_revision(
            conn,
            entry_id="human",
            source_version_id=1,
            target_text="failed human translation",
            origin="HUMAN",
            agent_role="HUMAN",
            validator_verdict="FAIL",
        )
        conn.execute(
            "UPDATE batches SET status='REPAIR_NEEDED' WHERE batch_id=?", (batch_id,)
        )
        conn.execute(
            "UPDATE batch_items SET status='FAILED',revision_id=? WHERE batch_id=?",
            (revision, batch_id),
        )
        conn.commit()
        conn.close()

        from mimi.cli import main

        code = main(
            [
                "--json",
                "--workspace",
                str(workspace),
                "--state-db",
                str(tmp_path / "state.sqlite3"),
                "batch",
                "status",
                "--batch-id",
                str(batch_id),
                "--regenerate-artifacts",
            ]
        )
        envelope = json.loads(capsys.readouterr().out)
        assert code == 0
        assert envelope["ok"] is True
        assert not (workspace / "batches" / str(batch_id) / "repair_prompt.md").exists()
    finally:
        if conn:
            conn.close()


def test_status_regeneration_uses_shared_skill_budget_renderer(tmp_path: Path, capsys, monkeypatch):
    conn = make_workflow_db(
        tmp_path,
        [
            {
                "entry_id": "skill",
                "key": "A skill",
                "source_table": "skill_data",
                "routing_scope": "SINGLE_UNIT",
            }
        ],
    )
    conn.execute(
        "INSERT INTO units(unit_id,unit_name_jp,unit_name_en,folder_slug) "
        "VALUES(1,'test','test','test')"
    )
    conn.execute(
        "INSERT INTO entry_unit_links(snapshot_id,entry_id,unit_id,relation_type) "
        "VALUES(1,'skill',1,'PRIMARY')"
    )
    workspace = tmp_path / "workspace"
    config_dir = tmp_path / "workflow-config"
    config_dir.mkdir()
    for name in ("routing_rules.json", "glossary.json", "aliases.json"):
        shutil.copyfile(Path(__file__).parents[2] / "config" / name, config_dir / name)
    try:
        config = load_workflow_configs(config_dir)
        aliases_path = config_dir / "aliases.json"
        aliases = json.loads(aliases_path.read_text(encoding="utf-8"))
        aliases["voice_cards"] = [
            {"category": "SKILL", "unit_id": 1, "text": "Configured skill voice."}
        ]
        aliases_path.write_text(json.dumps(aliases), encoding="ascii")
        config = load_workflow_configs(config_dir)
        conn.execute("BEGIN IMMEDIATE")
        created, _, staged = create_batches(
            conn,
            workspace=workspace,
            snapshot_id=None,
            config=config,
        )
        conn.commit()
        finish_batch_artifacts(staged)
        batch_id = created["batches_created"][0]["batch_id"]
        prompt_path = workspace / "batches" / str(batch_id) / "prompt_translate_gemini.md"
        assert "UI budget: 180" in prompt_path.read_text(encoding="utf-8")
        assert "Configured skill voice." in prompt_path.read_text(encoding="utf-8")
        prompt_path.unlink()

        from mimi.cli import main
        from mimi.workflow import batch_builder

        args = [
            "--json",
            "--workspace",
            str(workspace),
            "--state-db",
            str(tmp_path / "state.sqlite3"),
            "--config-dir",
            str(config_dir),
            "batch",
            "status",
            "--batch-id",
            str(batch_id),
            "--regenerate-artifacts",
        ]
        real_replace = batch_builder.os.replace
        calls = 0

        def fail_first_replace(source, destination):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("injected replace failure")
            real_replace(source, destination)

        with monkeypatch.context() as patcher:
            patcher.setattr(batch_builder.os, "replace", fail_first_replace)
            result = main(args)
            failed = json.loads(capsys.readouterr().out)
        assert result == 0
        assert failed["warnings"][0]["code"] == "BATCH_ARTIFACT_REPLACE_FAILED"
        assert not prompt_path.exists()

        result = main(args)
        envelope = json.loads(capsys.readouterr().out)
        assert result == 0
        assert envelope["warnings"] == []
        regenerated = prompt_path.read_text(encoding="utf-8")
        assert "UI budget: 180" in regenerated
        assert "Configured skill voice." in regenerated
        assert envelope["summary"]["batches"][0]["prompt_sha256"] == created[
            "batches_created"
        ][0]["prompt_sha256"]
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


@pytest.mark.parametrize(
    ("status", "retry_count", "expected_state"),
    [
        ("OPEN", 0, "UNTRANSLATED"),
        ("REPAIR_NEEDED", 1, "UNTRANSLATED"),
        ("REPAIR_NEEDED", 2, "FLAGGED"),
    ],
)
def test_human_failed_import_state_by_retry_count(
    tmp_path: Path, status: str, retry_count: int, expected_state: str
):
    conn = make_workflow_db(
        tmp_path,
        [{"entry_id": "e1", "key": "3", "source_table": "skill_data"}],
    )
    try:
        summary, _ = _create(conn, tmp_path / "workspace")
        batch_id = summary["batches_created"][0]["batch_id"]
        fail_revision = create_revision(
            conn,
            entry_id="e1",
            source_version_id=1,
            target_text="4",
            origin="AI_DRAFT",
            validator_verdict="FAIL",
        )
        conn.execute(
            "UPDATE batches SET status=?,retry_count=? WHERE batch_id=?",
            (status, retry_count, batch_id),
        )
        conn.execute(
            "UPDATE batch_items SET status=?,revision_id=? WHERE batch_id=?",
            ("PENDING" if status == "OPEN" else "FAILED", fail_revision, batch_id),
        )
        conn.commit()
        with pytest.raises(WorkflowValidationError) as failure:
            import_batch(
                conn,
                batch_id=batch_id,
                payload='[{"entry_id":"e1","translation":"4"}]',
                origin="human",
                retry=False,
                config=load_workflow_configs(),
                workspace=tmp_path / "workspace",
            )
        assert "repair_prompt" not in failure.value.artifacts
        row = conn.execute(
            "SELECT workflow_state,selected_revision_id FROM entry_work WHERE entry_id='e1'"
        ).fetchone()
        assert row[0] == expected_state
        if expected_state == "FLAGGED":
            assert row[1] != fail_revision
            assert conn.execute(
                "SELECT validator_verdict FROM revisions WHERE revision_id=?", (row[1],)
            ).fetchone()[0] == "FAIL"
    finally:
        conn.close()


def test_superseded_import_auto_cancels_with_state_event(tmp_path: Path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    try:
        summary, _ = _create(conn, tmp_path / "workspace")
        batch_id = summary["batches_created"][0]["batch_id"]
        conn.execute(
            "INSERT INTO master_snapshots(snapshot_id,status,db_sha256,schema_fingerprint,"
            "adapter_profile,run_hash,created_at) VALUES(2,'COMPLETE','db2','schema',"
            "'derived-v1','run2','2026-12-12T01:00:00Z')"
        )
        conn.commit()
        with pytest.raises(CliUsageError, match="superseded"):
            import_batch(
                conn,
                batch_id=batch_id,
                payload='[{"entry_id":"e1","translation":"plain"}]',
                origin="ai",
                retry=False,
                config=load_workflow_configs(),
                workspace=tmp_path / "workspace",
            )
        assert conn.execute(
            "SELECT status FROM batches WHERE batch_id=?", (batch_id,)
        ).fetchone()[0] == "CANCELLED"
        assert conn.execute(
            "SELECT reason FROM state_events WHERE entity_type='batch' AND entity_id=?",
            (str(batch_id),),
        ).fetchone()[0] == "BATCH_SNAPSHOT_SUPERSEDED"
    finally:
        conn.close()


def test_batch_cancel_cli_audits_and_skips_remaining_items(tmp_path: Path, capsys):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "plain"}])
    workspace = tmp_path / "workspace"
    try:
        summary, _ = _create(conn, workspace)
        batch_id = summary["batches_created"][0]["batch_id"]
        conn.close()
        from mimi.cli import main

        result = main(
            [
                "--json",
                "--workspace",
                str(workspace),
                "--state-db",
                str(tmp_path / "state.sqlite3"),
                "batch",
                "cancel",
                "--batch-id",
                str(batch_id),
                "--reason",
                "retire test batch",
            ]
        )
        envelope = json.loads(capsys.readouterr().out)
        assert result == 0
        assert envelope["command"] == "batch cancel"
        assert envelope["summary"]["status"] == "CANCELLED"
        import sqlite3

        check = sqlite3.connect(tmp_path / "state.sqlite3")
        try:
            assert check.execute(
                "SELECT status FROM batch_items WHERE batch_id=?", (batch_id,)
            ).fetchone()[0] == "SKIPPED"
            assert check.execute(
                "SELECT reason FROM state_events WHERE entity_type='batch' AND entity_id=?",
                (str(batch_id),),
            ).fetchone()[0] == "retire test batch"
        finally:
            check.close()
    finally:
        if conn:
            conn.close()
