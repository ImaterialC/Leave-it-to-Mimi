"""Focused regression coverage for sharded GitHub publication contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from mimi.ops import github, zip_bundle


def _worker(worker_id: str, pack_count: int, root: Path | None = None):
    folder = root or Path(".")
    return folder, {"worker_id": worker_id, "packs": [{"workpack_id": f"{worker_id}-{i}"} for i in range(pack_count)]}, {}


def test_plan_shards_preserves_legacy_root_and_splits_pack_and_walk_limits() -> None:
    one = [_worker("w01", 1500)]
    assert github.plan_shards(one) == [(None, one)]

    workers = [
        _worker(f"w{i:03}", 14 if i <= 122 else 13)
        for i in range(1, 173)
    ]
    batches = [{"worker_ids": [f"w{i:03}" for i in range(start, min(start + 8, 173))]}
               for start in range(1, 173, 8)]
    assert len(batches) == 22
    plan = github.plan_shards(workers, batches=batches)
    assert [sid for sid, _ in plan] == ["g01", "g02"]
    assert sum(len(job["packs"]) for _, group in plan for _, job, _ in group) == 2358
    for _, group in plan:
        packs = sum(len(job["packs"]) for _, job, _ in group)
        assert packs <= 1500
        assert 1 + len(group) + packs <= 3000
        assert 1 + len(group) + 2 * packs <= 4000

    segment_heavy = [_worker(f"w{i:04}", 1) for i in range(1500)]
    segment_plan = github.plan_shards(segment_heavy)
    assert len(segment_plan) == 2
    assert all(not github.exceeds_shard_limit(sum(len(job["packs"]) for _, job, _ in group), len(group))
               for _, group in segment_plan)

    with pytest.raises(github.BoardError, match="exceeding the per-shard"):
        github.plan_shards([_worker("w01", 1501)])


def test_prompt_paths_and_git_blob_verification_fail_closed() -> None:
    body = github.prompt("run-1", "w17", "c" * 40, 12, shard_id="g02")
    assert body.startswith("@GitHub MCP Server\n")
    assert "runs/run-1/g02/WORKER_RULES.md" in body
    assert "runs/run-1/g02/responses/w17/<pack>.response.json" in body
    zip_prompt = zip_bundle.prompt("run-1", "w17", "w17.zip", has_github_lane=True,
                                   publication_sha="c" * 40, github_root="runs/run-1/g02")
    assert "runs/run-1/g02/responses/w17/<pack>.response.json" in zip_prompt
    assert "c" * 40 in zip_prompt

    raw = b"frozen input"
    row = {"mode": "100644", "type": "blob", "size": len(raw), "sha": github.git_blob_sha(raw)}

    class Board:
        def __init__(self, tree):
            self.tree = tree

        def walk(self, _row):
            return self.tree

    assert github.verify_inputs(Board({"packs/p1.json": row}), {"type": "tree", "mode": "040000"},
                                {"packs/p1.json": raw}, allow_responses=False)
    for bad in ({**row, "sha": "0" * 40}, {**row, "size": len(raw) + 1},
                {**row, "mode": "100755"}, {**row, "type": "tree"}):
        with pytest.raises(github.BoardError, match="differ from frozen bytes"):
            github.verify_inputs(Board({"packs/p1.json": bad}), {"type": "tree", "mode": "040000"},
                                 {"packs/p1.json": raw}, allow_responses=False)
    with pytest.raises(github.BoardError, match="Unexpected board run paths"):
        github.verify_inputs(Board({"unexpected": row}), {"type": "tree", "mode": "040000"},
                             {}, allow_responses=False)


def test_dashboard_segment_labels_are_explicit() -> None:
    from mimi.ops import dashboard

    html = dashboard.render_html({"run": "r1", "mode": "hybrid", "batches": [], "workers": [],
                                  "lanes": ["agent", "zip", "github"]}).decode("utf-8")
    assert "Copy Local Agent Prompt (Codex PC)" in html
    assert "Copy Web AI ZIP Prompt" in html
    assert "Copy Web AI GitHub MCP Prompt" in html


def test_board_publish_resumes_landed_shard_and_remembered_attempt() -> None:
    workers = [_worker("w01", 1200), _worker("w02", 1158)]
    manifest = {"run_id": "run-1", "batches": [{"worker_ids": ["w01"]}, {"worker_ids": ["w02"]}]}
    board = object.__new__(github.Board)
    landed = {}
    calls = []
    state = {}
    attempts = []
    failed_g02 = False

    def save_shards(shards, worker_map):
        state["github_shards"] = shards
        state["worker_github_shards"] = worker_map

    def remember(commit):
        if commit not in attempts:
            attempts.append(commit)

    def fake_publish_root(_manifest, _run, shard_workers, *, root_parts, attempts, remember, **_kwargs):
        sid = root_parts[-1]
        calls.append(sid)
        if sid in landed:
            return landed[sid]
        nonlocal failed_g02
        if sid == "g02" and not failed_g02:
            failed_g02 = True
            raise github.BoardError("injected mid-shard failure")
        commit = "1" * 40 if sid == "g01" else "2" * 40
        landed[sid] = commit
        remember(commit)
        return commit

    board._publish_root = fake_publish_root
    with pytest.raises(github.BoardError, match="mid-shard"):
        board.publish(manifest, workers, attempts, remember, on_shard_update=save_shards)
    assert state["github_shards"]["g01"]["publication_sha"] == "1" * 40
    assert state["github_shards"]["g01"]["publication_attempts"] == ["1" * 40]
    assert attempts == ["1" * 40]

    calls.clear()
    final = board.publish(manifest, workers, attempts, remember,
                          shard_state=state["github_shards"], on_shard_update=save_shards)
    assert final == "2" * 40
    assert calls == ["g01", "g02"]
    assert state["github_shards"]["g01"]["publication_sha"] == "1" * 40
    assert state["github_shards"]["g02"]["publication_sha"] == "2" * 40
    assert github.is_published({"github_shards": state["github_shards"]})
    assert github.worker_shard_info("run-1", "w02", state) == ("g02", "runs/run-1/g02", "2" * 40)


def test_board_publish_recovers_when_remember_precedes_shard_sha_save() -> None:
    workers = [_worker("w01", 1500), _worker("w02", 1)]
    manifest = {"run_id": "run-2", "batches": [{"worker_ids": ["w01"]}, {"worker_ids": ["w02"]}]}
    board = object.__new__(github.Board)
    state = {}
    attempts = []
    calls = []
    crashed = False

    def save_shards(shards, worker_map):
        state["github_shards"] = shards
        state["worker_github_shards"] = worker_map

    def remember(commit):
        if commit not in attempts:
            attempts.append(commit)

    def fake_publish_root(_manifest, _run, shard_workers, *, root_parts, attempts, remember, **_kwargs):
        nonlocal crashed
        sid = root_parts[-1]
        calls.append(sid)
        if sid == "g01":
            if not crashed:
                crashed = True
                remember("3" * 40)
                raise github.BoardError("simulated crash after remember")
            assert "3" * 40 in attempts
            return "3" * 40
        return "4" * 40

    board._publish_root = fake_publish_root
    with pytest.raises(github.BoardError, match="after remember"):
        board.publish(manifest, workers, attempts, remember, on_shard_update=save_shards)
    assert state["github_shards"]["g01"]["publication_sha"] is None
    assert state["github_shards"]["g01"]["publication_attempts"] == ["3" * 40]

    final = board.publish(manifest, workers, attempts, remember,
                          shard_state=state["github_shards"], on_shard_update=save_shards)
    assert final == "4" * 40
    assert state["github_shards"]["g01"]["publication_sha"] == "3" * 40
