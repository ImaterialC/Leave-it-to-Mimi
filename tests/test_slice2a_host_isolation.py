"""Slice 2A host-only fixtures. The distributed worker stays on protocol v1."""

import json
import os
from hashlib import sha256

import pytest

from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.db.store import SCHEMA_VERSION, WorkspaceStore
from mimi.ops import agent_job, auto_flow, collector, health, manifest, protocol
from mimi.ops.isolation import isolated_entries, ledger_available, record_isolation_case
from mimi.workpack.validator import _detect_wire_echo_leak, detect_wire_echo_leak
from mimi.xuat import archiver, exporter
from test_pr7b_live_health import live_cfg  # noqa: F401


def test_legacy_install_replay_and_rollback(tmp_path):
    path = tmp_path / "legacy.db"
    with WorkspaceStore(path) as store, store.transaction() as conn:
        conn.execute("DROP TABLE isolation_ledger")
        conn.execute("DELETE FROM meta WHERE key='isolation_ledger_schema_version'")
    with open_workspace_readonly(path) as conn:
        assert not ledger_available(conn)
        assert not isolated_entries(conn)
    for _ in range(2):
        with WorkspaceStore(path) as store:
            assert SCHEMA_VERSION == "2"
            assert store.get_meta("isolation_ledger_schema_version") == "1"
            case = dict(dispatch_id="d", workpack_id="p", target_id="e", source_sha256="a" * 64,
                        submission_sha256="b" * 64, reason_code="WIRE_ECHO")
            with pytest.raises(ValueError, match="Conflicting isolation"):
                with store.transaction() as conn:
                    first = record_isolation_case(conn, **case)
                    assert record_isolation_case(conn, **case) == first
                    record_isolation_case(conn, **case, prior_attempt="different")
            assert store.conn.execute("SELECT count(*) FROM isolation_ledger").fetchone()[0] == 0


def test_wire_arrays_and_exact_exemptions():
    assert _detect_wire_echo_leak is detect_wire_echo_leak
    for word in "batch rule speakers tok glossary section sec status partial ok err end item".split():
        line = f'["{word}","x"]'
        for wrapped in (line, f"intro\n```json{line}```", f"“{line}”", line[:-2]):
            assert detect_wire_echo_leak("[FF0000]source", wrapped)
        assert not detect_wire_echo_leak("literal " + line, line)
    for value in ('[1,"x"]', '[2,{"jp":', '[1,"'):
        assert detect_wire_echo_leak("[b]source", value)
    for value in ("[1]", "[1, 2]", "[Poison]", "[Stage 1]", "[FF0000]", "[b]"):
        assert not detect_wire_echo_leak("source", value)


def evidence():
    return dict(code="WIRE_ECHO", reason="echo", prior_attempt='["ok"]',
                prior_attempt_sha256=sha256(b'["ok"]').hexdigest(), truncated=False)


@pytest.mark.parametrize("mode", ["agent", "hybrid"])
def test_v2_isolated_collection_and_health(request, monkeypatch, mode):
    cfg = request.getfixturevalue("live_cfg")
    monkeypatch.setattr(manifest, "VERSION", 2)
    auto_flow.auto_start(cfg, mode=mode, only="ordinary", open_browser=False)
    directory, run, sha, state = manifest.load_run(cfg)
    hybrid = mode == "hybrid"
    worker = run["batches" if hybrid else "workers"][0]
    frozen = manifest.frozen_batch if hybrid else manifest.frozen_worker
    source, job, packets = frozen(directory, worker)
    jobs = manifest.agent_jobs_run_dir(cfg, directory, run)
    folder = jobs / job["worker_id"]
    with pytest.raises(ValueError, match="version"):
        protocol.load_job(folder)
    spec = job["packs"][0]
    pid = spec["workpack_id"]
    for eid in spec["entry_ids"]:
        dest = folder / "results" / protocol.checkpoint_name_for(pid, eid)
        bound = protocol.checkpoint_binding_for(job, spec, eid)
        protocol.atomic(dest, protocol.encode(dict(bound, isolated=evidence())))
    assignments = [(source, job, packets)]

    def observe():
        return agent_job.observe(directory, assignments, jobs_dir=jobs, is_hybrid_batches=hybrid)

    protocol.atomic(dest, protocol.encode(dict(bound, hold="check")))
    assert pid not in observe()[0]
    protocol.atomic(dest, protocol.encode(dict(bound, isolated=evidence(), assignment_id="wrong")))
    with pytest.raises(ValueError, match="binding"):
        observe()
    protocol.atomic(dest, protocol.encode(dict(bound, isolated=evidence())))
    candidates, summary = observe()
    assert summary[job["worker_id"]]["isolated"] == len(spec["entry_ids"])
    assert candidates[pid][0][1]["translations"] == []
    key = manifest.receipt_key(run["run_id"], pid, version=2)
    for attempt in range(2):
        code, result, receipts = collector.collect(
            cfg, auto_flow._load_active_glossary(cfg), directory, run, sha, state,
            dry_run=False, require_all=False,
        )
        assert code == 0, result.get("errors")
        assert result["new_packs"] == ([pid] if not attempt else [])
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            receipt = json.loads(conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0])
            assert set(receipt["targets"].values()) == {"ISOLATED"}
            counts, _ = collector.review(conn, receipts)
        report = health.inspect_dispatch_health(cfg, deep=True)
        assert report["review"]["isolated"] == counts["isolated"] == len(receipt["targets"])
        assert report["open_isolations"] == counts["isolated"]



@pytest.fixture
def corpus(request):
    cfg = request.getfixturevalue("live_cfg")
    with WorkspaceStore(cfg.workspace_db_path) as store:
        with store.transaction() as conn:
            for i, field in enumerate(("voice", "voice", "guild")):
                jp = f"試験用{i}"
                digest = sha256(jp.encode()).hexdigest()
                conn.execute("""
                    INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
                        file_stem_hint,raw_jp,decoded_jp,source_sha256,first_snapshot_id,last_snapshot_id)
                    VALUES (?, 'unit_profile', ?, ?, 'Profiles', '', 'Profiles', ?, ?, ?, 1, 1)
                """, (f"e{i}", str(i), field, jp, jp, digest))
                store.upsert_translation(entry_id=f"e{i}", source_sha256=digest, en_text=f"Sample {i}",
                                         status="REVIEWED", origin="worker_test", origin_ref="",
                                         validation={}, now_iso="before")

        def apply(**kwargs):
            return exporter.export_translations(
                store=store, tl_root=cfg.priconne_tl_root, tl_text_dir=cfg.tl_text_dir,
                staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir, apply_to_tl=True,
                isolate_defects=True, skip_unmanaged_scan=True, **kwargs,
            )

        yield cfg, store, apply


def test_all_isolated_before_orphans(corpus, monkeypatch):
    cfg, store, apply = corpus
    with store.transaction() as conn:
        conn.execute("UPDATE translations SET en_text=?", ('["ok"]',))
    monkeypatch.setattr(exporter, "compute_managed_orphans", lambda **kw: pytest.fail("orphan scan"))
    result = apply()
    assert result.outcome == "all_isolated" and not result.applied
    assert result.to_dict()["isolated_targets"] == 3
    assert not store.conn.execute("SELECT 1 FROM archive_runs").fetchone()


@pytest.mark.parametrize("missing", [False, True])
def test_partial_export_and_exact_undo(corpus, monkeypatch, missing):
    cfg, store, apply = corpus

    def rows():
        return list(map(tuple, store.conn.execute("SELECT * FROM managed_files ORDER BY rel_path")))

    assert apply().applied
    before = rows()
    assert len(before) == 2
    voice = cfg.tl_text_dir / "0_MasterDB/VoiceActors.txt"
    other, = [cfg.tl_text_dir / r[0] for r in before if cfg.tl_text_dir / r[0] != voice]
    with store.transaction() as conn:
        conn.execute("UPDATE translations SET en_text=? WHERE entry_id IN ('e0','e2')", ('["ok"]',))
        conn.execute("UPDATE translations SET status='APPROVED' WHERE entry_id='e1'")
    assert apply(min_status="APPROVED").outcome == "blocked"
    original = other.read_bytes()
    other.write_bytes(b"manual")
    assert apply().outcome == "blocked"
    other.write_bytes(original)
    if missing:
        other.unlink()
        assert apply().outcome == "blocked"
    prior = voice.read_bytes()
    events = []
    durable, flush, sync = exporter._durable_write_bytes, exporter._atomic_write_json, os.fsync

    def backup(path, data):
        offset = len(events)
        durable(path, data)
        assert "sync" in events[offset:]
        events.append(path.name)

    def write(path, data):
        events.append(data["state"])
        flush(path, data)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", lambda fd: events.append("sync") or sync(fd))
        m.setattr(exporter, "_durable_write_bytes", backup)
        m.setattr(exporter, "_atomic_write_json", write)
        result = apply(reconcile_missing=missing)
    assert result.applied and result.outcome == "partial_success"
    assert b"Sample 1" in voice.read_bytes() and b"Sample 0" not in voice.read_bytes()
    assert len(rows()) == 1 and not other.exists()
    for path in ([voice] if missing else [voice, other]):
        assert events.index(path.name) < events.index("IN_PROGRESS")
    undo = dict(store=store, tl_text_dir=cfg.tl_text_dir, archive_dir=cfg.archive_dir, run_id=result.run_id)
    if missing:
        doc = json.loads((cfg.archive_dir / result.run_id / "manifest.json").read_bytes())
        assert doc["removed_managed_files"][0]["prev_existed"] is False
        other.write_bytes(b"reappeared")
        with pytest.raises(RuntimeError):
            archiver.undo_run(**undo)
        assert other.read_bytes() == b"reappeared"
        other.unlink()
    archiver.undo_run(**undo)
    assert rows() == before and voice.read_bytes() == prior
    assert not other.exists() if missing else other.read_bytes() == original
