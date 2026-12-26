"""PR 7B live health, loopback security, and lifecycle contracts."""

import ast
import http.client
import json
import socket
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from mimi import cli
from mimi.db.store import SCHEMA_VERSION, WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.ops import auto_flow, health, manifest, protocol


@pytest.fixture
def live_cfg(synthetic_env, tmp_path, monkeypatch):
    cfg, derived, _ = synthetic_env
    cfg = replace(
        cfg,
        glossary_dir=tmp_path / "glossary",
        glossary_v4=replace(cfg.glossary_v4, cache_dir=tmp_path / "cache"),
        global_masterdb=replace(cfg.global_masterdb, auto_import_on_sync=False),
        ops=replace(
            cfg.ops,
            agent_jobs_dir=tmp_path / "jobs",
            agent_wave=replace(cfg.ops.agent_wave, soft_ordinary_entries=4, hard_ordinary_entries=10),
            hybrid=replace(
                cfg.ops.hybrid,
                lanes=("agent", "zip"),
                web_segment=replace(cfg.ops.hybrid.web_segment, soft_ordinary_entries=1, max_packs=1),
            ),
        ),
    )
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    glossary = ActiveGlossaryV4(tmp_path, tmp_path, "a" * 64, {}, "", {"schema_version": 3, "entries": []}, resolved_units=units)
    monkeypatch.setattr(auto_flow, "_load_active_glossary", lambda _: glossary)
    monkeypatch.setattr(auto_flow.wizard, "open_dashboard", lambda *args, **kwargs: {"opened": False})
    monkeypatch.setattr(auto_flow.github, "Board", Mock(side_effect=AssertionError("Unexpected GitHub access")))
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extract_derived_db(
            store=store, derived_db_path=derived, schema_path=cfg.extraction_schema_path,
            glossary=glossary, reports_dir=cfg.reports_dir,
        )
    return cfg


@pytest.fixture
def dispatch(live_cfg, monkeypatch):
    monkeypatch.setattr(manifest, "VERSION", 1)
    result = auto_flow.auto_start(live_cfg, mode="hybrid", batches=2, open_browser=False)
    assert result["packs"] > 0
    directory, run, _, state = manifest.load_run(live_cfg)
    return live_cfg, directory, run, state


def checkpoint(cfg, directory, run, batch_id, *, corrupt=False):
    batch = next(b for b in run["batches"] if b["batch_id"] == batch_id)
    _, job, _ = manifest.frozen_batch(directory, batch)
    spec = batch["packs"][0]
    eid = spec["entry_ids"][0]
    folder = manifest.agent_jobs_run_dir(cfg, directory, run) / batch_id / "results"
    folder.mkdir(exist_ok=True)
    path = folder / protocol.checkpoint_name_for(spec["workpack_id"], eid)
    path.write_bytes(b"{" if corrupt else protocol.encode({
        **protocol.checkpoint_binding_for(job, spec, eid), "en": "A valid answer.",
    }))
    return path


def return_zip(cfg, directory, run, wid="w01", translation="A valid answer."):
    worker = next(w for w in run["workers"] if w["worker_id"] == wid)
    _, job, packets = manifest.frozen_worker(directory, worker)
    inbox = manifest.root(cfg) / "inbox"
    inbox.mkdir(exist_ok=True)
    path = inbox / f"{wid}.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("RETURN.json", protocol.encode(job["return"]))
        for packet in packets:
            reply = {
                "workpack_id": packet["workpack_id"], "binding_sha256": packet["binding_sha256"],
                "translations": [{"entry_id": e["entry_id"], "en": translation} for e in packet["entries"]],
            }
            archive.writestr(protocol.response_name(packet), protocol.encode(reply))
    return path


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def request(server, method="GET", path="/api/health", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
    try:
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


@pytest.fixture
def server(live_cfg):
    with health.DashboardHealthServer(live_cfg) as instance:
        yield instance


def test_a1_idle(live_cfg):
    report = health.inspect_dispatch_health(live_cfg)
    assert report["active"] is False and report["run_id"] is None
    assert report["overall"] == "idle" and report["global_issues"] == []


def test_a2_healthy_readonly(dispatch):
    cfg, directory, run, _ = dispatch
    paths = [cfg.workspace_db_path, directory / "state.json", directory / "manifest.json"]
    before = [fingerprint(p) for p in paths]
    jobs = manifest.agent_jobs_run_dir(cfg, directory, run)
    assert not list(jobs.rglob(".worker.lock"))
    report = health.inspect_dispatch_health(cfg)
    assert report["overall"] == "healthy", report
    assert set(report["batches"]) == {"b01", "b02"}
    assert set(report["workers"]) == {"w01", "w02", "w03", "w04", "w05"}
    assert report["elapsed_ms"] < 500
    assert [fingerprint(p) for p in paths] == before
    assert not list(jobs.rglob(".worker.lock"))


def test_a3_tampered_manifest(dispatch):
    cfg, directory, _, _ = dispatch
    path = directory / "manifest.json"
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(data)
    report = health.inspect_dispatch_health(cfg)
    assert report["overall"] == "error" and report["global_issues"]


def test_a4_sibling_checks_continue(dispatch):
    cfg, directory, run, _ = dispatch
    jobs = manifest.agent_jobs_run_dir(cfg, directory, run)
    for name in ("evil.py", "helper.ps1"):
        (jobs / "b02" / name).write_text("bad", encoding="utf-8")
    path = jobs / "b01" / run["batches"][0]["packs"][0]["input_path"]
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(data)
    report = health.inspect_dispatch_health(cfg)
    assert report["batches"]["b02"]["health"] == "error"
    errors = str(report["batches"]["b02"]["hygiene_errors"])
    assert "evil.py" in errors and "helper.ps1" in errors
    assert report["batches"]["b01"]["integrity_errors"]


def test_a5_running_lock_and_mtime(dispatch):
    cfg, directory, run, _ = dispatch
    jobs = manifest.agent_jobs_run_dir(cfg, directory, run)
    checkpoint(cfg, directory, run, "b02")
    ready, release = threading.Event(), threading.Event()

    def hold_lock():
        with protocol.lock(jobs / "b01" / ".worker.lock"):
            ready.set()
            release.wait(5)

    thread = threading.Thread(target=hold_lock)
    thread.start()
    try:
        assert ready.wait(5)
        report = health.inspect_dispatch_health(cfg)
        assert report["batches"]["b01"]["lock_active"] is True
        assert report["batches"]["b01"]["running"] is True
        assert report["batches"]["b01"]["health"] == "running"
        assert report["batches"]["b02"]["lock_active"] is False
        assert report["batches"]["b02"]["running"] is True
        assert report["batches"]["b02"]["health"] == "running"
        assert report["batches"]["b02"]["pending"] > 0
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()


def test_a6_corrupt_and_valid_checkpoints(dispatch):
    cfg, directory, run, _ = dispatch
    checkpoint(cfg, directory, run, "b01")
    checkpoint(cfg, directory, run, "b02", corrupt=True)
    report = health.inspect_dispatch_health(cfg)
    assert report["batches"]["b01"]["complete_packs"] >= 0
    assert report["batches"]["b01"]["saved"] > 0
    assert report["batches"]["b02"]["health"] == "error"
    assert "Corrupt checkpoint" in str(report["batches"]["b02"]["issues"])


def test_a7_inbox_isolation(dispatch):
    cfg, directory, run, _ = dispatch
    path = return_zip(cfg, directory, run)
    bad = path.parent / run["run_id"] / "broken.zip"
    bad.parent.mkdir()
    bad.write_bytes(b"not a zip")
    report = health.inspect_dispatch_health(cfg)
    assert report["inbox"]["valid_archives"] == 1, report["inbox"]
    assert len(report["inbox"]["broken_archives"]) == 1
    assert report["overall"] == "error"


def test_a8_overlap_and_conflict(dispatch):
    cfg, directory, run, _ = dispatch
    path = checkpoint(cfg, directory, run, "b01")
    archive = return_zip(cfg, directory, run, translation="A different answer.")
    report = health.inspect_dispatch_health(cfg)
    assert report["workers"]["w01"]["overlap"] is True, report["workers"]
    assert report["workers"]["w01"]["health"] == "attention"
    batch = run["batches"][0]
    _, job, _ = manifest.frozen_batch(directory, batch)
    for spec in batch["packs"]:
        if spec["segment_id"] != "w01":
            continue
        for eid in spec["entry_ids"]:
            p = path.parent / protocol.checkpoint_name_for(spec["workpack_id"], eid)
            p.write_bytes(protocol.encode({**protocol.checkpoint_binding_for(job, spec, eid), "en": "A valid answer."}))
    assert archive.exists()
    report = health.inspect_dispatch_health(cfg)
    assert report["workers"]["w01"]["health"] == "error"
    assert "conflict" in str(report["workers"]["w01"]["issues"]).lower()


def test_a9_database_drift(dispatch):
    cfg, _, run, _ = dispatch
    spec = run["batches"][0]["packs"][0]
    pid, wid = spec["workpack_id"], spec["segment_id"]
    with closing(sqlite3.connect(cfg.workspace_db_path)) as conn:
        conn.execute("UPDATE workpacks SET status='IMPORTED' WHERE workpack_id=?", (pid,))
        conn.commit()
    report = health.inspect_dispatch_health(cfg)
    assert report["db"]["ok"] is False
    assert pid in report["db"]["drifted_packs"]
    assert report["workers"][wid]["health"] == "error"
    assert report["batches"]["b01"]["health"] == "error"


def test_a10_opt_in_github(dispatch, monkeypatch):
    cfg, directory, _, state = dispatch
    state["published_lanes"].append("github")
    state["publication_sha"] = "a" * 40
    (directory / "state.json").write_bytes(protocol.encode(state))
    board = Mock()
    board.return_value.observe.return_value = ({}, {"w01": {"pr": 123}})
    monkeypatch.setattr(auto_flow.github, "Board", board)
    assert health.inspect_dispatch_health(cfg)["github_checked"] is False
    board.assert_not_called()
    report = health.inspect_dispatch_health(cfg, check_github=True)
    assert report["github_checked"] is True and report["workers"]["w01"]["pr"] == 123
    board.return_value.observe.side_effect = auto_flow.github.BoardError("offline")
    report = health.inspect_dispatch_health(cfg, check_github=True)
    assert "offline" in report["github_error"] and report["workers"]


def test_a11_received_state(dispatch):
    cfg, directory, run, state = dispatch
    manifest_sha = manifest.digest((directory / "manifest.json").read_bytes())
    with closing(sqlite3.connect(cfg.workspace_db_path)) as conn:
        for worker in run["workers"]:
            for spec in worker["packs"]:
                key = f"ops_receipt:v1:{run['run_id']}:{spec['workpack_id']}"
                rec = {
                    "version": 1,
                    "manifest_sha256": manifest_sha,
                    "binding_sha256": spec["binding_sha256"],
                    "linked_sha256": spec["linked_sha256"],
                    "raw_sha256": "0" * 64,
                    "canonical_sha256": "1" * 64,
                    "worker_id": worker["worker_id"],
                    "mode": "agent",
                    "targets": spec["target_ids"],
                }
                conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (key, protocol.encode(rec).decode("utf-8")))
        conn.commit()
    state["status"] = "RECEIVED"
    (directory / "state.json").write_bytes(protocol.encode(state))
    pointer = manifest.get_pointer(cfg)
    pointer["active"] = False
    manifest.pointer(cfg).write_bytes(protocol.encode(pointer))
    report = health.inspect_dispatch_health(cfg)
    assert report["active"] is False and report["status"] == "RECEIVED"
    assert report["overall"] == "collected", report
    assert report["db"]["ok"] and not report["db"]["snapshot_drift"]


def test_b1_bind(server):
    assert server.host == "127.0.0.1" and server.port > 0
    assert server._httpd.allow_reuse_address is False


def test_b2_headers_and_static(server, live_cfg, dispatch):
    auto_flow.auto_status(live_cfg, open_browser=False)
    static = (manifest.root(live_cfg) / "worker_dashboard.html").read_text(encoding="utf-8")
    assert '"live":false' in static and server.token not in static
    status, headers, body = request(server, path="/", headers={"Host": f"127.0.0.1:{server.port}"})
    assert status == 200
    assert "connect-src 'self'" in headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["X-Frame-Options"] == "DENY"
    assert "Access-Control-Allow-Origin" not in headers
    assert b'<script id="mimi-live" type="application/json">' in body and server.token.encode() in body


@pytest.mark.parametrize("token", [None, "wrong"])
def test_b3_token_required(server, token):
    status, _, body = request(server, headers={} if token is None else {"X-Mimi-Token": token})
    assert status == 401 and isinstance(json.loads(body), dict)


@pytest.mark.parametrize("host", ["evil.com", "localhost"])
def test_b4_host_required(server, host):
    status, _, body = request(server, headers={"Host": f"{host}:{server.port}", "X-Mimi-Token": server.token})
    assert status == 403 and isinstance(json.loads(body), dict)


def test_b5_cross_site(server):
    status, _, body = request(server, headers={"X-Mimi-Token": server.token, "Sec-Fetch-Site": "cross-site"})
    assert status == 403 and isinstance(json.loads(body), dict)


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
@pytest.mark.parametrize("path", ["/", "/api/health"])
def test_b6_get_only(server, method, path):
    status, headers, _ = request(server, method, path)
    assert status == 405 and headers["Allow"] == "GET"


def test_b7_authenticated(server, live_cfg):
    status, _, body = request(server, headers={"Host": f"127.0.0.1:{server.port}",
        "Sec-Fetch-Site": "same-origin", "X-Mimi-Token": server.token})
    report = json.loads(body)
    assert status == 200 and report["schema_version"] == 1
    assert {"elapsed_ms", "batches", "workers", "db", "inbox", "summary"} <= report.keys()
    assert report["overall"] == health.inspect_dispatch_health(live_cfg)["overall"]


def test_b8_shutdown(server):
    port = server.port
    start = time.perf_counter()
    server.stop()
    server.stop()
    assert time.perf_counter() - start < 1
    assert server.is_running is False
    with pytest.raises(OSError), socket.create_connection(("127.0.0.1", port), timeout=1):
        pass


def test_c1_cli_json(live_cfg, tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: live_cfg)
    before = fingerprint(live_cfg.workspace_db_path)
    assert cli.main(["--config", str(config), "--json", "dashboard"]) == 0
    assert json.loads(capsys.readouterr().out)["overall"] == "idle"
    assert fingerprint(live_cfg.workspace_db_path) == before


def test_c2_cli_serve_interrupt(live_cfg, tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    instance = health.DashboardHealthServer(live_cfg)
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: live_cfg)
    monkeypatch.setattr(cli, "DashboardHealthServer", lambda *args, **kwargs: instance)
    monkeypatch.setattr(cli.time, "sleep", Mock(side_effect=KeyboardInterrupt))
    assert cli.main(["--config", str(config), "dashboard", "--serve"]) == 0
    assert not instance.is_running
    assert instance.token not in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["0", EOFError, KeyboardInterrupt])
def test_c3_launcher_lifecycle(live_cfg, monkeypatch, capsys, answer):
    server = Mock()
    server.start.return_value = "http://127.0.0.1:12345/"
    monkeypatch.setattr(health, "DashboardHealthServer", Mock(return_value=server))
    info = {"pending_interrupted_runs": [], "game_version": "test", "db_short_sha": "abc",
            "ordinary": {"pending": 0}, "skills": {}, "total_done_by_mimi": 0,
            "total_pending": 0, "active_dispatch": None}
    monkeypatch.setattr(auto_flow, "auto_sync", Mock(return_value=info))
    monkeypatch.setattr(auto_flow, "auto_start", Mock())
    monkeypatch.setattr("builtins.input", Mock(side_effect=answer) if isinstance(answer, type) else Mock(return_value=answer))
    assert auto_flow.run_launcher(live_cfg) == 0
    server.start.assert_called_once()
    server.stop.assert_called_once()
    assert "http://127.0.0.1:" in capsys.readouterr().out


def test_c4_static_invariants():
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "src/mimi/ops/protocol.py").read_text(encoding="utf-8"))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or "")
    assert not any(name == "mimi" or name.startswith("mimi.") for name in imports)
    config = json.loads((root / "config/default_config.json").read_text(encoding="utf-8"))
    assert config["derived_db_path"] == config["priconne_tl_root"] == ""
    assert SCHEMA_VERSION == "2"
