"""Regression tests for PR 9: unbounded single-agent, full-backlog hybrid/zip, fast publish/health, scalable dashboard."""

from __future__ import annotations

import json
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from mimi.config import AgentWaveConfig, HybridConfig, WebSegmentConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.ops import auto_flow, capacity, collector, dashboard, health, manifest, protocol, wizard


def _mk_pack(
    idx: int,
    *,
    unit_id: int | None = None,
    entries: int = 100,
    jp_chars: int = 500,
    nbytes: int = 2000,
    pack_type: str = "ordinary",
) -> dict[str, Any]:
    return {
        "workpack_id": f"wp_{idx:04d}",
        "unit_id": unit_id,
        "pack_type": pack_type,
        "entry_ids": [f"e_{idx}_{i}" for i in range(entries)],
        "jp_chars": jp_chars,
        "bytes": nbytes,
    }


@pytest.fixture
def pr9_cfg(synthetic_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg, derived, _ = synthetic_env
    cfg = replace(
        cfg,
        glossary_dir=tmp_path / "glossary",
        glossary_v4=replace(cfg.glossary_v4, cache_dir=tmp_path / "cache"),
        global_masterdb=replace(cfg.global_masterdb, auto_import_on_sync=False),
        ops=replace(
            cfg.ops,
            agent_jobs_dir=tmp_path / "jobs",
            agent_wave=replace(
                cfg.ops.agent_wave,
                workers_per_wave=None,
                soft_ordinary_entries=2,
                hard_ordinary_entries=4,
                max_jp_chars=None,
                max_packet_bytes=None,
            ),
            hybrid=replace(
                cfg.ops.hybrid,
                lanes=("agent", "zip"),
                batches_per_wave=None,
                web_segment=replace(
                    cfg.ops.hybrid.web_segment,
                    soft_ordinary_entries=1,
                    hard_ordinary_entries=2,
                    max_packs=1,
                ),
                auto_open_dashboard=False,
            ),
        ),
    )
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    glossary = ActiveGlossaryV4(tmp_path, tmp_path, "a" * 64, {}, "", {"schema_version": 3, "entries": []}, resolved_units=units)
    monkeypatch.setattr(auto_flow, "_load_active_glossary", lambda _: glossary)
    monkeypatch.setattr(auto_flow.wizard, "open_dashboard", lambda *args, **kwargs: {"browser_opened": False})
    monkeypatch.setattr(auto_flow.github, "Board", Mock(side_effect=AssertionError("Unexpected GitHub access")))
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extract_derived_db(
            store=store,
            derived_db_path=derived,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
            reports_dir=cfg.reports_dir,
        )
    return cfg


def test_pr9_config_defaults_and_backward_compat(tmp_path: Path) -> None:
    cfg = load_config(project_root=tmp_path)
    assert cfg.ops.agent_wave.workers_per_wave is None
    assert cfg.ops.agent_wave.soft_ordinary_entries == 2000
    assert cfg.ops.agent_wave.hard_ordinary_entries == 2400
    assert cfg.ops.agent_wave.max_skill_groups == 300
    assert cfg.ops.agent_wave.skill_only_max_groups == 320
    assert cfg.ops.agent_wave.max_jp_chars is None
    assert cfg.ops.agent_wave.max_packet_bytes is None
    assert cfg.ops.hybrid.batches_per_wave is None
    assert cfg.ops.hybrid.web_segment.max_jp_chars == 60_000
    assert cfg.ops.hybrid.web_segment.max_packet_bytes is None
    assert cfg.ops.hybrid.web_segment.max_packs == 40

    custom = load_config(
        project_root=tmp_path,
        overrides={
            "ops": {
                "agent_wave": {"workers_per_wave": 3, "max_jp_chars": 120_000, "max_packet_bytes": 2_500_000},
                "hybrid": {"batches_per_wave": 4, "web_segment": {"max_jp_chars": None, "max_packet_bytes": 750_000}},
            }
        },
    )
    assert custom.ops.agent_wave.workers_per_wave == 3
    assert custom.ops.agent_wave.max_jp_chars == 120_000
    assert custom.ops.agent_wave.max_packet_bytes == 2_500_000
    assert custom.ops.hybrid.batches_per_wave == 4
    assert custom.ops.hybrid.web_segment.max_jp_chars is None
    assert custom.ops.hybrid.web_segment.max_packet_bytes == 750_000

    for bad in (True, 0, -5, "4"):
        with pytest.raises(ValueError, match="workers_per_wave"):
            load_config(project_root=tmp_path, overrides={"ops": {"agent_wave": {"workers_per_wave": bad}}})
        with pytest.raises(ValueError, match="batches_per_wave"):
            load_config(project_root=tmp_path, overrides={"ops": {"hybrid": {"batches_per_wave": bad}}})


def test_partition_nested_hybrid_none_is_truly_unlimited_and_even_workers() -> None:
    packs = [_mk_pack(i, unit_id=100000 + i, entries=100) for i in range(1, 13)]
    agent_cfg = AgentWaveConfig(soft_ordinary_entries=200, hard_ordinary_entries=250)
    hybrid_cfg = HybridConfig(
        batches_per_wave=2,
        web_segment=WebSegmentConfig(soft_ordinary_entries=100, hard_ordinary_entries=150, max_jp_chars=None),
    )

    all_batches = capacity.partition_nested_hybrid(
        packs, agent_cfg=agent_cfg, hybrid_cfg=hybrid_cfg, max_batches=None,
    )
    assert len(all_batches) == 6
    assert sum(len(b["packs"]) for b in all_batches) == len(packs)

    capped = capacity.partition_nested_hybrid(
        packs, agent_cfg=agent_cfg, hybrid_cfg=hybrid_cfg, max_batches=2,
    )
    assert len(capped) == 2

    even = capacity.partition_even_workers(packs, 3)
    assert len(even) == 3
    assert [p["workpack_id"] for g in even for p in g] == [p["workpack_id"] for p in packs]


def test_github_board_limit_helper_uses_shard_ceiling() -> None:
    assert not auto_flow._exceeds_github_board_limit(1500, 144)
    assert auto_flow._exceeds_github_board_limit(1501, 10)
    assert auto_flow._exceeds_github_board_limit(1500, 1500)
    assert auto_flow._exceeds_github_board_limit(1500, 1500)


def test_protocol_io_fixes_and_stdlib_boundary(tmp_path: Path) -> None:
    assert not any(
        line.lstrip().startswith(("import mimi", "from mimi"))
        for line in Path(protocol.__file__).read_text(encoding="utf-8").splitlines()
    )
    target = tmp_path / "bulk.json"
    payload = protocol.encode({"ok": True, "text": "こんにちは"})
    protocol.atomic(target, payload, sync=False)
    assert protocol.read(target) == payload
    assert protocol.decode(payload) == {"ok": True, "text": "こんにちは"}

    with pytest.raises((UnicodeEncodeError, ValueError)):
        protocol.decode(b'{"bad":"\\ud800"}')

    with pytest.raises(ValueError, match="Unsafe or oversized"):
        protocol.read(target, limit=4)


def test_auto_start_agent_unbounded_and_mid_run_collect_keeps_open(pr9_cfg) -> None:
    cfg = pr9_cfg
    with pytest.raises(ValueError, match="--unlimited"):
        auto_flow.auto_start(cfg, mode="agent", unlimited=True, workers=2, open_browser=False)
    with pytest.raises(ValueError, match="--unlimited"):
        auto_flow.auto_start(cfg, mode="hybrid", unlimited=True, batches=2, open_browser=False)

    res = auto_flow.auto_start(cfg, mode="agent", open_browser=False)
    assert res["worker_count"] == 1
    assert res["packs"] >= 2
    directory, run, _sha, state = manifest.load_run(cfg)
    assert len(run["workers"]) == 1
    assert run["workers"][0]["worker_id"] == "w01"
    assert state["status"] == "PUBLISHED"

    # Complete ONLY the first pack in w01/results/ and run mid-run auto_collect_apply.
    jobs_dir = manifest.agent_jobs_run_dir(cfg, directory, run) / "w01"
    job_doc = protocol.decode(protocol.read(jobs_dir / "ASSIGNMENT.json", protocol.MAX_TOTAL))
    first_spec = job_doc["packs"][0]
    first_pkt = protocol.decode(protocol.read(jobs_dir / first_spec["input_path"]))
    res_dir = jobs_dir / "results"
    res_dir.mkdir(exist_ok=True)
    for entry in first_pkt["entries"]:
        eid = entry["entry_id"]
        bound = protocol.checkpoint_binding_for(job_doc, first_spec, eid)
        ckpt = {**bound, "en": f"Translated line {eid}."}
        protocol.atomic(res_dir / protocol.checkpoint_name_for(first_spec["workpack_id"], eid), protocol.encode(ckpt))

    col = auto_flow.auto_collect_apply(cfg)
    assert col["collected"]["new_packs"] == [first_spec["workpack_id"]]
    assert col["collected"]["dispatch_closed"] is False
    assert manifest.get_pointer(cfg).get("active") is True
    _, _, _, state_after = manifest.load_run(cfg)
    assert state_after["status"] == "PARTIAL"

    fin = auto_flow.auto_collect_apply(cfg, finalize_partial=True)
    assert fin["collected"]["dispatch_closed"] is True
    assert manifest.get_pointer(cfg).get("active") is False


def test_auto_start_hybrid_full_backlog_scoped_collect_and_health_caches(
    pr9_cfg, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = pr9_cfg
    res = auto_flow.auto_start(cfg, mode="hybrid", open_browser=False)
    assert len(res["batches"]) >= 2
    assert len(res["segments"]) >= len(res["batches"])
    directory, run, sha, state = manifest.load_run(cfg)

    seen_batches: list[str] = []
    seen_workers: list[str] = []
    orig_fb = collector.frozen_batch
    orig_fw = collector.frozen_worker

    def spy_fb(d, batch):
        seen_batches.append(batch["batch_id"])
        return orig_fb(d, batch)

    def spy_fw(d, worker):
        seen_workers.append(worker["worker_id"])
        return orig_fw(d, worker)

    monkeypatch.setattr(collector, "frozen_batch", spy_fb)
    monkeypatch.setattr(collector, "frozen_worker", spy_fw)
    glossary = auto_flow._load_active_glossary(cfg)
    collector.collect(
        cfg, glossary, directory, run, sha, state,
        dry_run=True, require_all=False,
        worker_ids=["b01"], lanes=["agent"],
    )
    assert seen_batches == ["b01"]
    assert seen_workers == []

    rep1 = health.inspect_dispatch_health(cfg, check_github=False)
    rep2 = health.inspect_dispatch_health(cfg, check_github=False)
    assert rep1["overall"] == "healthy"
    assert rep2["overall"] == "healthy"

    b01_rules = manifest.agent_jobs_run_dir(cfg, directory, run) / "b01" / "WORKER_RULES.md"
    orig_rules = b01_rules.read_bytes()
    b01_rules.write_bytes(orig_rules + b"\ntampered")
    rep_bad = health.inspect_dispatch_health(cfg, check_github=False)
    assert rep_bad["overall"] == "error"
    assert rep_bad["batches"]["b01"]["health"] == "error"
    b01_rules.write_bytes(orig_rules)

    with health.DashboardHealthServer(cfg) as srv:
        req = urllib.request.Request(
            f"{srv.url}api/health?deep=1",
            headers={"X-Mimi-Token": srv.token},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body["overall"] == "healthy"


def test_auto_start_zip_full_backlog_and_hybrid_github_lane_stays_enabled(
    pr9_cfg, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = pr9_cfg
    zres = auto_flow.auto_start(cfg, mode="zip", open_browser=False)
    assert zres["worker_count"] >= 2
    assert len(zres["zip_files"]) == zres["worker_count"]

    wizard.release(cfg)

    board_path = manifest.root(cfg) / "dispatch" / "board.json"
    board_path.parent.mkdir(parents=True, exist_ok=True)
    board_path.write_text(
        json.dumps({"repo_id": 12345, "marker_sha256": "a" * 64, "readme_sha256": "b" * 64}),
        encoding="utf-8",
    )
    class ReachableBoard:
        def __init__(self, _credential_name):
            pass

        def verify(self, pinned=None):
            return pinned, "head", "tree", {}

        def publish(self, _run, _workers, *_args, **_kwargs):
            return "f" * 40

    monkeypatch.setattr(auto_flow.github, "Board", ReachableBoard)
    hres = auto_flow.auto_start(cfg, mode="hybrid", lanes=["agent", "zip", "github"], open_browser=False)
    assert hres["lanes"] == ["agent", "zip", "github"]
    assert hres["publication_sha"] == "f" * 40
    assert not any("GitHub lane skipped" in w for w in hres["warnings"])
    dashboard_path = Path(hres["dashboard"])
    rendered = dashboard_path.read_text(encoding="utf-8")
    assert "Copy Local Agent Prompt (Codex PC)" in rendered
    assert "Copy Web AI ZIP Prompt" in rendered
    assert "Copy Web AI GitHub MCP Prompt" in rendered
    report = health.inspect_dispatch_health(cfg, check_github=False)
    assert report["overall"] == "healthy"

    wizard.release(cfg)
    strict_cfg = replace(cfg, ops=replace(cfg.ops, hybrid=replace(cfg.ops.hybrid, require_github_board=True)))
    monkeypatch.setattr(auto_flow.github, "Board", Mock(side_effect=auto_flow.github.BoardError("offline")))
    with pytest.raises(ValueError, match="offline"):
        auto_flow.auto_start(strict_cfg, mode="hybrid", lanes=["agent", "zip", "github"], open_browser=False)


def test_dashboard_scalable_ux_and_live_prompt_hiding() -> None:
    view = {
        "run": "r1",
        "mode": "hybrid",
        "profile": "v4-safe-external-1",
        "state": "PUBLISHED",
        "lanes": ["agent", "zip"],
        "checked": "2026-12-26T00:00:00+00:00",
        "elapsedMs": 120,
        "received": 0,
        "total": 7,
        "review": {"drafts": 0, "soft_flags": 0, "hard_flags": 0, "approved": 0},
        "batches": [
            {
                "id": f"b{i:02}",
                "workerIds": [f"w{i:02}"],
                "scopeLabel": "Ordinary Text",
                "packCount": 1,
                "entries": 10,
                "jp": 100,
                "bytes": 500,
                "received": 0,
                "health": "healthy",
                "overlap": False,
                "issues": [],
                "status": "PUBLISHED",
                "prompt": f"Prompt {i}",
                "path": f"D:/Mimi/jobs/r1/b{i:02}",
            }
            for i in range(1, 8)
        ],
        "workers": [
            {
                "id": f"w{i:02}",
                "batchId": f"b{i:02}",
                "segmentIndex": 1,
                "segmentTotal": 1,
                "scopeLabel": "Ordinary Text",
                "packs": [{"id": f"p{i}", "category": "Enemies"}],
                "entries": 10,
                "jp": 100,
                "bytes": 500,
                "targets": 10,
                "received": 0,
                "held": [],
                "status": "PUBLISHED",
                "pr": None,
                "health": "healthy",
                "overlap": False,
                "issues": [],
                "githubEnabled": False,
                "agentPrompt": f"Seg {i}",
            }
            for i in range(1, 8)
        ],
        "board": None,
        "stale": False,
        "globalIssues": [],
        "healthSummary": {"healthy": 7, "running": 0, "attention": 0, "error": 0, "collected": 0},
    }
    html = dashboard.render_html(view, live_config={"live": True, "apiUrl": "/api/health", "token": "t"}).decode("utf-8")
    assert 'searchInput.id="search-filter"' in html
    assert "collapseByDefault=view.batches.length>6" in html
    assert "btn-toggle-segments" in html
    assert "ref.promptNodes" in html
    assert "deep=1" in html
