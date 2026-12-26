"""Focused PR 8B regression coverage using isolated dispatches and worker jobs."""
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from mimi.ops import agent_job, auto_flow, collector, dashboard, health, manifest, protocol, reset
from test_pr6a_worker_protocol import _entry, _job, _packet
from test_pr7b_live_health import checkpoint, live_cfg  # noqa: F401


@pytest.fixture
def dispatch(request, monkeypatch):
    monkeypatch.setattr(manifest, "VERSION", 1)
    cfg = request.getfixturevalue("live_cfg")
    auto_flow.auto_start(cfg, mode="hybrid", only="ordinary", batches=2, open_browser=False)
    directory, run, sha, state = manifest.load_run(cfg)
    return cfg, directory, run, sha, state


def collect_dispatch(dispatch, **kwargs):
    cfg, directory, run, sha, state = dispatch
    return collector.collect(cfg, auto_flow._load_active_glossary(cfg), directory, run, sha, state,
                             dry_run=False, require_all=False, **kwargs)


def partial_pack(dispatch):
    cfg, directory, run, _, _ = dispatch
    batch, spec = next((b, p) for b in run["batches"] for p in b["packs"]
                       if p["workpack_id"].startswith("guildhouse_") and len(p["entry_ids"]) >= 2)
    _, job, _ = manifest.frozen_batch(directory, batch)
    folder = manifest.agent_jobs_run_dir(cfg, directory, run) / batch["batch_id"] / "results"
    folder.mkdir(exist_ok=True)
    return batch, spec, job, folder


def write_checkpoint(folder, job, spec, eid):
    (folder / protocol.checkpoint_name_for(spec["workpack_id"], eid)).write_bytes(
        protocol.encode({**protocol.checkpoint_binding_for(job, spec, eid),
                         "en": f"Room {spec['entry_ids'].index(eid) + 1}"})
    )


def db_value(cfg, sql, args=()):
    with closing(sqlite3.connect(cfg.workspace_db_path)) as conn:
        return conn.execute(sql, args).fetchone()


def test_partial_converges_and_replays(dispatch):
    cfg, _, run, _, _ = dispatch
    _, spec, job, folder = partial_pack(dispatch)
    pid = spec["workpack_id"]
    key = f"ops_partial_receipt:v1:{run['run_id']}:{pid}"
    full = f"ops_receipt:v1:{run['run_id']}:{pid}"
    write_checkpoint(folder, job, spec, spec["entry_ids"][0])
    code, result, _ = collect_dispatch(dispatch, include_partial=True)
    assert code == 0 and result["partial_ordinary_committed"], result
    assert db_value(cfg, "SELECT status FROM workpacks WHERE workpack_id=?", (pid,)) == ("OPEN",)
    receipt = db_value(cfg, "SELECT value FROM meta WHERE key=?", (key,))
    assert receipt
    code, result, _ = collect_dispatch(dispatch, include_partial=True)
    assert code == 0 and result["partial_ordinary_committed"], result
    assert db_value(cfg, "SELECT value FROM meta WHERE key=?", (key,)) == receipt
    report = health.inspect_dispatch_health(cfg)
    assert report["db"]["ok"] and not report["db"]["drifted_packs"], report["db"]
    for eid in spec["entry_ids"][1:]:
        write_checkpoint(folder, job, spec, eid)
    code, result, _ = collect_dispatch(dispatch)
    assert code == 0 and pid in result["new_packs"], json.dumps(result, default=str)
    assert db_value(cfg, "SELECT value FROM meta WHERE key=?", (full,))
    assert db_value(cfg, "SELECT value FROM meta WHERE key=?", (key,)) is None


@pytest.mark.parametrize("imported", [True, False], ids=["imported", "pending"])
def test_partial_external_target_drift(dispatch, imported):
    cfg, _, run, _, _ = dispatch
    _, spec, job, folder = partial_pack(dispatch)
    pid = spec["workpack_id"]
    write_checkpoint(folder, job, spec, spec["entry_ids"][0])
    code, result, _ = collect_dispatch(dispatch, include_partial=True)
    assert code == 0 and result["partial_ordinary_committed"], result
    raw = db_value(cfg, "SELECT value FROM meta WHERE key=?", (f"ops_partial_receipt:v1:{run['run_id']}:{pid}",))
    states = json.loads(raw[0])["target_states"]
    targets = set(spec["target_ids"])
    target = next(iter(targets & set(states) if imported else targets - set(states)))
    with closing(sqlite3.connect(cfg.workspace_db_path)) as conn:
        if imported:
            conn.execute("UPDATE translations SET en_text='External edit' WHERE entry_id=?", (target,))
        else:
            conn.execute("UPDATE entries SET context_json='{} external' WHERE entry_id=?", (target,))
        conn.commit()
    with pytest.raises(ValueError, match="linked target drift"):
        collect_dispatch(dispatch, include_partial=True)
    report = health.inspect_dispatch_health(cfg)
    assert not report["db"]["ok"] and pid in report["db"]["drifted_packs"], report["db"]
    assert "linked target drift" in str(report["batches"]).lower(), report["batches"]


def test_reset_removes_partial_receipts(dispatch):
    cfg, _, run, _, _ = dispatch
    with closing(sqlite3.connect(cfg.workspace_db_path)) as conn:
        conn.executemany("INSERT INTO meta(key,value) VALUES (?,?)",
                         [(f"ops_partial_receipt:v1:{run['run_id']}:p1", "{}"),
                          (f"ops_receipt:v1:{run['run_id']}:p2", "{}")])
        conn.commit()
    cleared = reset._clear_jobs_in_db(cfg.workspace_db_path)
    assert cleared["ops_receipts"] == 2
    assert db_value(cfg, "SELECT count(*) FROM meta WHERE key LIKE 'ops%receipt:v1:%'") == (0,)


@pytest.mark.parametrize("lookalike", ["İllya", "ıllya"])
def test_unicode_swap(lookalike):
    term = {"jp": "名前", "en": "Correct", "swap_avoids": [{"bad": "Illya"}]}
    assert protocol._apply_glossary_auto_swap("名前", lookalike, [term]) == lookalike


@pytest.mark.parametrize("span", ["[url=Gio]Open[/url]", "[rub:Gio]Body[/rub]",
                                  "<rub=Gio>Body</rub>", "[size=Gio]text[/size]",
                                  "<size=Gio>text</size>", "[/]"])
def test_swap_preserves_markup(span):
    term = {"jp": "名前", "en": "Gio Gehenna", "swap_avoids": [{"bad": "Gio"}]}
    assert protocol._apply_glossary_auto_swap("名前", f"Gio {span}", [term]) == f"Gio Gehenna {span}"


@pytest.mark.parametrize("error", [ValueError("bad normalization"), KeyError("bad normalization")])
def test_step_attributes_normalization_errors(tmp_path, monkeypatch, error):
    worker = _job(tmp_path / "job", _packet("p1", [_entry("e1", "こんにちは")]))
    batch = subprocess.run([sys.executable, str(worker), "batch"], capture_output=True, text=True, encoding="utf-8", check=True)
    token = json.loads(batch.stdout.splitlines()[0])[1]
    root = worker.parent
    job = protocol._load_assignment(root)
    results, saved, items, first, count, seg, packs, collected = protocol._scan_agent_index(root, job)
    payload = root / "reply.json"
    payload.write_bytes(protocol.encode({"batch": token, "t": {"1": "Good morning"}}))
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(protocol, "_mechanical_normalize", fail)
    with pytest.raises(ValueError, match=r"item #1 \(e1\): Normalization error"):
        protocol._step_agent(root, job, results, saved, items, first, count, file_arg=payload,
                             segment=seg, active_packs=packs, collected_count=collected)


def test_dashboard_sentinel_values():
    view = {"globalIssues": ["LIVE_CONFIG", "SNAPSHOT", "Inbox ZIP error: LIVE_CONFIG.zip: invalid archive"]}
    live = {"token": "SNAPSHOT", "live": True}
    html = dashboard.render_html(view, live_config=live).decode()
    for ident, expected in [("snapshot", view), ("mimi-live", live)]:
        match = re.search(r'<script id="' + ident + r'"[^>]*>(.*?)</script>', html, re.S)
        assert match and json.loads(match.group(1)) == expected


@pytest.mark.parametrize("kind", ["corrupt", "array", "version", "duplicate", "nonstring", "outside"])
def test_collected_marker_fail_closed(dispatch, kind):
    cfg, directory, run, _, _ = dispatch
    batch = run["batches"][0]
    root = manifest.agent_jobs_run_dir(cfg, directory, run)
    folder = root / batch["batch_id"]
    valid = {p["workpack_id"] for p in batch["packs"]}
    pid = next(iter(valid))
    raw = {
        "corrupt": b"{", "array": b"[]",
        "version": protocol.encode({"version": 2, "collected_pack_ids": [pid]}),
        "duplicate": protocol.encode({"version": 1, "collected_pack_ids": [pid, pid]}),
        "nonstring": protocol.encode({"version": 1, "collected_pack_ids": [1]}),
        "outside": protocol.encode({"version": 1, "collected_pack_ids": ["outside"]}),
    }[kind]
    marker = folder / protocol.COLLECTED_PACKS_FILE
    marker.write_bytes(raw)
    with pytest.raises(ValueError):
        protocol.read_collected_pack_ids(folder, valid_pack_ids=valid)
    with pytest.raises(ValueError):
        agent_job.observe(directory, collector.batch_assignments(directory, run),
                          jobs_dir=root, is_hybrid_batches=True)
    with pytest.raises(ValueError):
        agent_job.sync_collected_packs(root, [batch["batch_id"]], {pid},
                                      valid_pack_ids_by_target={batch["batch_id"]: valid})
    ids, issue = health._inspect_collected_file(folder, valid_pack_ids=valid)
    assert not ids and issue
    assert marker.read_bytes() == raw


def test_sync_failure_is_cleanup_pending(dispatch, monkeypatch):
    cfg, directory, run, _, _ = dispatch
    batch = run["batches"][0]
    checkpoint(cfg, directory, run, batch["batch_id"])
    _, job, _ = manifest.frozen_batch(directory, batch)
    spec = next(p for p in batch["packs"] if p["entry_ids"][0] ==
                protocol.decode(next((manifest.agent_jobs_run_dir(cfg, directory, run) /
                                      batch["batch_id"] / "results").glob("*.json")).read_bytes())["entry_id"])
    folder = manifest.agent_jobs_run_dir(cfg, directory, run) / batch["batch_id"] / "results"
    for eid in spec["entry_ids"]:
        write_checkpoint(folder, job, spec, eid)
    def fail(*args, **kwargs):
        raise OSError("bookkeeping unavailable")
    monkeypatch.setattr(agent_job, "sync_collected_packs", fail)
    code, result, _ = collect_dispatch(dispatch)
    assert code == 5 and "bookkeeping unavailable" in str(result["cleanup_pending"]), result


def test_segment_replay_and_counts(tmp_path):
    packet = _packet("p1", [_entry("e1", "こんにちは"), _entry("e2", "またね")])
    worker = _job(tmp_path / "job", packet)
    root = worker.parent
    assignment = protocol.decode((root / "ASSIGNMENT.json").read_bytes())
    assignment["packs"][0]["segment_id"] = "w01"
    sibling = dict(assignment["packs"][0], workpack_id="p2", segment_id="w02",
                   entry_ids=["e1"], input_path="packs/p2.workpack.json")
    second = _packet("p2", [_entry("e1", "別の文")])
    raw = protocol.encode(second)
    (root / sibling["input_path"]).write_bytes(raw)
    sibling["packet_sha256"] = protocol.digest(raw)
    assignment["packs"].append(sibling)
    (root / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))
    batch = subprocess.run([sys.executable, str(worker), "batch", "--segment", "w01"],
                           capture_output=True, text=True, encoding="utf-8", check=True)
    token = json.loads(batch.stdout.splitlines()[0])[1]
    payload = root / "reply.json"
    payload.write_bytes(protocol.encode({"batch": token, "t": {"1": "Good morning", "2": "See you"}}))
    def step():
        return subprocess.run([sys.executable, str(worker), "step", "--segment", "w01", "--json",
                               "--file", str(payload)], capture_output=True, text=True, encoding="utf-8")
    original = payload.read_bytes()
    first = step()
    assert first.returncode == 0, first.stderr
    payload.write_bytes(original)
    cache = root / ".worker.counts.w01.json"
    (root / protocol.COLLECTED_PACKS_FILE).write_bytes(
        protocol.encode({"version": 1, "collected_pack_ids": ["p1"]}))
    sibling_folder = root / "results"
    sibling_folder.mkdir(exist_ok=True)
    (sibling_folder / protocol.checkpoint_name_for("p2", "e1")).write_bytes(b"{}")
    replay = step()
    assert replay.returncode == 0, replay.stderr
    assert json.loads(replay.stdout)["ok"]["already_saved"] == 2
    reconciled = cache.read_bytes()
    (sibling_folder / protocol.checkpoint_name_for("p2", "e1")).write_bytes(b"changed sibling")
    payload.write_bytes(original)
    replay = step()
    assert replay.returncode == 0, replay.stderr
    assert cache.read_bytes() == reconciled


@pytest.mark.parametrize("command", ["save", "save-pack"])
def test_segment_save_uses_segment_cache(tmp_path, command):
    worker = _job(tmp_path / "job", _packet("p1", [_entry("e1", "こんにちは")]))
    root = worker.parent
    assignment = protocol.decode((root / "ASSIGNMENT.json").read_bytes())
    assignment["packs"][0]["segment_id"] = "w01"
    (root / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))
    payload = root / "reply.json"
    item = {"entry_id": "e1", "en": "Good morning"}
    payload.write_bytes(protocol.encode([item] if command == "save-pack" else item))
    subprocess.run([sys.executable, str(worker), "batch", "--segment", "w01"],
                   capture_output=True, check=True)
    global_cache = root / ".worker.counts.json"
    global_cache.write_bytes(b"untouched")
    proc = subprocess.run([sys.executable, str(worker), command, "--segment", "w01", "--file", str(payload)],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    assert (root / ".worker.counts.w01.json").is_file()
    assert global_cache.read_bytes() == b"untouched"


def test_hybrid_observe_optional_batch_filter(dispatch, monkeypatch):
    cfg, directory, run, _, state = dispatch
    monkeypatch.setattr(collector, "expand_worker_filter", lambda *args: ({"w01"}, None))
    collector.observe(cfg, directory, run, state, collector.assignments(directory, run), worker_ids=["w01"])


