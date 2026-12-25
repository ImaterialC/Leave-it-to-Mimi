"""Regression coverage for frozen skill receipts and operator recovery."""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.ops import auto_flow, collector, health, manifest, protocol, wizard
from mimi.skill.assembly import assemble_popup_v2
from mimi.skill.workflow import build_skill_workpacks
from test_pr7b_live_health import dispatch as dispatch
from test_pr7b_live_health import live_cfg as live_cfg
from test_worker_protocol_v2 import _fake_skill_group, _write_v2_job


def _write_meta(cfg, key, value):
    with closing(sqlite3.connect(cfg.workspace_db_path)) as conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        conn.commit()


@pytest.fixture
def legacy_receipt(dispatch):
    cfg, directory, run, _ = dispatch
    _, _, _, state = manifest.load_run(cfg)
    worker = run["workers"][0]
    spec = worker["packs"][0]
    pid = spec["workpack_id"]
    ids = ["sk_z", "sk_a"]
    spec.update(pack_type="skill_effects", entry_ids=ids, target_ids=ids)
    raw = protocol.encode(run)
    (directory / "manifest.json").write_bytes(raw)
    sha = protocol.digest(raw)
    pointer = manifest.get_pointer(cfg)
    pointer["manifest_sha256"] = sha
    manifest.pointer(cfg).write_bytes(protocol.encode(pointer))
    receipt = {
        "manifest_sha256": sha,
        "binding_sha256": spec["binding_sha256"],
        "worker_id": worker["worker_id"],
        "targets": sorted(ids),
        "canonical_sha256": "a" * 64,
    }
    key = f"ops_receipt:v1:{run['run_id']}:{pid}"
    _write_meta(cfg, key, json.dumps(receipt))
    return cfg, directory, run, sha, state, pid, key, receipt


def test_legacy_unsorted_receipt_recovers(legacy_receipt, monkeypatch):
    cfg, directory, run, sha, _, pid, _, _ = legacy_receipt
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        _, receipts, ready = collector.inventory(conn, run, sha, {})
    assert pid in receipts and not ready
    report = health.inspect_dispatch_health(cfg, check_github=False)
    assert pid not in report["db"].get("receipt_errors", {})
    assert report["packs"]["received"] == 1
    assert auto_flow._active_dispatch_summary(cfg)["collected_packs"] == 1
    monkeypatch.setattr(auto_flow, "export_translations", Mock(return_value=Mock(to_dict=lambda: {})))
    result = auto_flow.auto_collect_apply(cfg, dispatch_id=run["run_id"])
    assert result["collected"]["exit_code"] == 0
    assert not result["collected"]["errors"]
    assert (directory / "state.json").is_file()


def test_new_skill_pack_sorts_targets_only():
    groups = {
        "sk_z": _fake_skill_group("sk_z", 100101, "敵に{1}ダメージ"),
        "sk_a": _fake_skill_group("sk_a", 100201, "敵に{1}ダメージ"),
    }
    specs, _ = build_skill_workpacks({"groups": groups})
    assert len(specs) == 1
    assert specs[0]["entry_ids"] == ["sk_z", "sk_a"]
    assert specs[0]["target_ids"] == sorted(specs[0]["entry_ids"])


@pytest.mark.parametrize("case", ["corrupt", "metadata", "conflict"])
@pytest.mark.parametrize("delivered", [False, True])
def test_receipt_errors_are_distinct(legacy_receipt, case, delivered):
    cfg, _, run, sha, _, pid, key, receipt = legacy_receipt
    reply = {"translations": [{"id": "sk_z", "en": "Deal damage."}]}
    candidates = {pid: [(b"raw", reply, {"worker_id": run["workers"][0]["worker_id"]})]} if delivered else {}
    if case == "corrupt":
        _write_meta(cfg, key, "{")
        expected = "committed receipt is corrupt"
    elif case == "metadata":
        _write_meta(cfg, key, json.dumps(dict(receipt, binding_sha256="wrong")))
        expected = "committed receipt disagrees with frozen manifest"
    else:
        if not delivered:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                assert pid in collector.inventory(conn, run, sha, {})[1]
            return
        expected = "delivered response conflicts with its committed receipt"
    with open_workspace_readonly(cfg.workspace_db_path) as conn, pytest.raises(ValueError, match=expected):
        collector.inventory(conn, run, sha, candidates)


def test_skill_clause_digest_parity(legacy_receipt, tmp_path, monkeypatch):
    cfg, _, run, sha, _, pid, key, receipt = legacy_receipt
    packet = {
        "workpack_id": pid,
        "binding_sha256": "b" * 64,
        "pack_type": "skill_effects",
        "glossary": [],
        "entries": [{"id": "sk_z", "jp_popup": "敵に{1}ダメージ。", "placeholders": ["{1}"]}],
        "compile_meta": {
            "sk_z": {
                "assembly_mode": "clause_v1",
                "cast_time": None,
                "capture_count": 1,
                "clauses": [{"kind": "effect", "jp": "敵に{1}ダメージ", "placeholders": ["{1}"]}],
            }
        },
    }
    clauses = ["Deal {1} damage to an enemy."]
    en = assemble_popup_v2(None, packet["compile_meta"]["sk_z"]["clauses"], clauses)
    base = {"workpack_id": pid, "binding_sha256": "b" * 64}
    raw = protocol.encode(dict(base, translations=[{"id": "sk_z", "clause_en": clauses}]))
    assembled = dict(base, translations=[{"id": "sk_z", "en": en, "clause_en": clauses}])
    checked = protocol.check_response(raw, packet)
    assert protocol.response_digest(checked) == protocol.response_digest(assembled)
    worker = _write_v2_job(tmp_path / "job", [packet], rules_text=protocol.SKILL_AGENT_RULES)
    responses = worker.parent / "responses"
    responses.mkdir()
    (responses / f"{pid}.response.json").write_bytes(raw)
    archive = tmp_path / "return.zip"
    protocol.build_return(worker.parent, responses, archive)
    with ZipFile(archive) as zipped:
        returned = protocol.decode(zipped.read(protocol.response_name(packet)))
    assert protocol.response_digest(returned) == protocol.response_digest(assembled)
    _write_meta(cfg, key, json.dumps(dict(receipt, canonical_sha256=protocol.response_digest(assembled))))
    candidate = {pid: [(raw, checked, {"worker_id": run["workers"][0]["worker_id"]})]}
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        assert pid in collector.inventory(conn, run, sha, candidate)[1]
    original = health._inspect_inbox_readonly

    def inspect_inbox(*args, **kwargs):
        result = original(*args, **kwargs)
        result["zip_digests"][pid] = [protocol.response_digest(checked)]
        return result

    monkeypatch.setattr(health, "_inspect_inbox_readonly", inspect_inbox)
    report = health.inspect_dispatch_health(cfg, check_github=False)
    assert "conflict" not in str(report["workers"][run["workers"][0]["worker_id"]]["issues"]).lower()


def test_corrupt_receipt_does_not_lock_menu_or_close(legacy_receipt):
    cfg, directory, run, sha, state, _, key, _ = legacy_receipt
    _write_meta(cfg, key, "{")
    assert "error" in auto_flow._active_dispatch_summary(cfg)
    assert auto_flow.auto_status(cfg)["diagnostics"]
    assert wizard._inspect_active(cfg)["error"]
    args = SimpleNamespace(
        review=False,
        open=False,
        close=run["run_id"],
        yes=True,
        setup_board=False,
        status=False,
        resume=None,
        reopen_hold=False,
    )
    code, snapshot = wizard.snapshot(cfg, directory, run, sha, state, args)
    assert code == 0 and snapshot["diagnostics"]
    code, result = wizard.dispatch(cfg, None, args)
    assert code == 0 and result["status"] == "CLOSED" and result["diagnostics"]
    assert not manifest.get_pointer(cfg)["active"]
