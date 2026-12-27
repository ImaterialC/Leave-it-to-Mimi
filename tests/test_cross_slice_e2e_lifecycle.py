"""Cross-slice release lifecycle using only synthetic files under ``tmp_path``."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

from mimi.db.store import SCHEMA_VERSION, WorkspaceStore
from mimi.ops import auto_flow, manifest, mine_patterns, reset, retry_isolated
from mimi.skill import state as skill_state
from mimi.xuat.archiver import undo_run


def _run_worker(worker: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["py", "-3.12", "-I", str(worker), *args],
        cwd=worker.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _worker_pass(worker: Path, *, echo_first: bool, minimum_count: int = 1) -> None:
    batch = _run_worker(worker, "batch", "--json")
    assert batch.returncode == 0, batch.stderr
    view = json.loads(batch.stdout)
    assert view["count"] >= minimum_count
    first_jp = next((row[1] for row in view["lines"] if isinstance(row[0], int) and isinstance(row[1], str)), None)
    assert first_jp is not None, view
    answers = {str(i): f"Synthetic translation {i}." for i in range(1, view["count"] + 1)}
    if echo_first:
        answers["1"] = first_jp
    out = worker.parent / "_out.json"
    out.write_text(json.dumps({"batch": view["batch"], "t": answers}, ensure_ascii=False), encoding="utf-8")
    stepped = _run_worker(worker, "step", "_out.json")
    assert stepped.returncode == 0, stepped.stderr


def test_cross_slice_e2e_lifecycle(synthetic_env, tmp_path: Path) -> None:
    cfg, _derived, _tl_root = synthetic_env
    assert SCHEMA_VERSION == "2"
    cfg = replace(cfg, ops=replace(cfg.ops, agent_jobs_dir=tmp_path / "jobs"))
    outside = tmp_path / "keep.txt"
    outside.write_text("keep", encoding="utf-8")

    skill_state.save_skill_state(
        skill_state.skill_state_path(cfg),
        {
            "schema_version": skill_state.STATE_SCHEMA_VERSION,
            "last_synced_db_sha256": skill_state.sha256_file(cfg.derived_db_path),
            "constant_folding_version": skill_state.CONSTANT_FOLDING_VERSION,
            "metadata_version": skill_state.SKILL_METADATA_VERSION,
            "assembly_version": skill_state.SKILL_ASSEMBLY_VERSION,
            "groups": {"synthetic-empty": {"removed": True}},
            "summary": {},
        },
    )

    synced = auto_flow.auto_sync(cfg, check_kyouka=False)
    assert synced["db_sha256"]
    with sqlite3.connect(cfg.workspace_db_path) as conn:
        before_mine = hashlib.sha256(conn.serialize()).hexdigest()
    mined = mine_patterns.mine_patterns(cfg, limit=1)
    with sqlite3.connect(cfg.workspace_db_path) as conn:
        assert hashlib.sha256(conn.serialize()).hexdigest() == before_mine
    assert mined["input_sha256"]

    started = auto_flow.auto_start(
        cfg, mode="agent", max_packs=1, open_browser=False,
    )
    assert started.get("dispatch_id"), started
    assert started["dispatch_id"] == manifest.get_pointer(cfg).get("run_id")
    run_dir, run, _run_sha, _state = manifest.load_run(cfg)
    worker = manifest.agent_jobs_run_dir(cfg, run_dir, run) / "w01" / "worker.py"
    original = worker.read_bytes()
    _worker_pass(worker, echo_first=True, minimum_count=3)
    partial = auto_flow.auto_collect_apply(cfg, dispatch_id=started["dispatch_id"], finalize_partial=True)
    assert partial["collected"]["dispatch_closed"]
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT count(*) FROM isolation_ledger WHERE state='OPEN'").fetchone()[0] == 1
        receipt = store.conn.execute("SELECT count(*) FROM meta WHERE key LIKE 'ops_receipt:v2:%'").fetchone()[0]
        assert receipt >= 1
    exported = list((cfg.tl_text_dir / "0_MasterDB").rglob("*.txt"))
    assert exported
    before_retry_export = {path: path.read_bytes() for path in exported}

    retried = retry_isolated.retry_isolated(cfg, mode="agent", max_packs=1,
                                            open_browser=False)
    assert retried["job_created"]
    run_dir, run, _run_sha, _state = manifest.load_run(cfg)
    retry_worker = manifest.agent_jobs_run_dir(cfg, run_dir, run) / "w01" / "worker.py"
    _worker_pass(retry_worker, echo_first=False)
    completed = auto_flow.auto_collect_apply(cfg, dispatch_id=run["run_id"], finalize_partial=True)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT count(*) FROM isolation_ledger WHERE state='OPEN'").fetchone()[0] == 0
        assert store.conn.execute("SELECT count(*) FROM isolation_ledger WHERE state='RESOLVED'").fetchone()[0] == 1
    assert any("Synthetic translation" in p.read_text(encoding="utf-8") for p in exported)

    with WorkspaceStore(cfg.workspace_db_path) as store:
        undone = undo_run(
            store=store,
            tl_text_dir=cfg.tl_text_dir,
            archive_dir=cfg.archive_dir,
            run_id=completed["applied"]["run_id"],
            force=True,
        )
    assert undone["restored_files"] + undone["reverted_managed_files"] >= 1
    assert {path: path.read_bytes() for path in exported} == before_retry_export
    assert worker.read_bytes() == original
    pending = auto_flow.auto_start(cfg, mode="agent", max_packs=1, open_browser=False)
    assert pending.get("dispatch_id"), pending
    with WorkspaceStore(cfg.workspace_db_path) as store:
        open_workpacks = [
            row[0] for row in store.conn.execute("SELECT workpack_id FROM workpacks WHERE status='OPEN'")
        ]
    assert open_workpacks
    reset_result = reset.execute_reset(cfg, "jobs", interactive=False)
    assert not reset_result.errors
    assert reset_result.db_cleared["workpack_bindings"] >= len(open_workpacks)
    assert outside.read_text(encoding="utf-8") == "keep"
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert all(
            store.conn.execute("SELECT 1 FROM meta WHERE key=?", (f"workpack_binding:{pid}",)).fetchone() is None
            for pid in open_workpacks
        )
