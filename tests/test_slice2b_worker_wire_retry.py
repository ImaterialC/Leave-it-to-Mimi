"""Slice 2B regression: worker v2 wire cleanup (#7), pending_batch crash/replay,
validator split, and Stage 3 retry-isolated selection/lifecycle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mimi.db.store import WorkspaceStore
from mimi.ops import auto_flow, manifest, protocol, retry_isolated
from mimi.ops.isolation import record_isolation_case
from mimi.skill.state import STATE_SCHEMA_VERSION, save_skill_state, skill_state_path
from test_pr7b_live_health import live_cfg  # noqa: F401
from test_slice2a_host_export import _cfg, _entry, _sha, _store, _tl
from test_worker_protocol_v2 import (
    _ord_entry,
    _ord_packet,
    _run_worker,
    _write_v2_job,
)


def _eid(i: int) -> str:
    return f"e{i:063d}"


def _args(command: str, root: Path, file: Path | None = None):
    return type("Args", (), {
        "command": command, "file_pos": file, "file": None, "segment": None,
    })()


def _batch_json(worker: Path) -> dict:
    return json.loads(_run_worker(worker, "batch", "--json").stdout)


def _payload(worker: Path, token: str, answers: dict[str, str], **extra) -> Path:
    body = {"batch": token, "t": answers, **extra}
    path = worker.parent / "_out.json"
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return path


def _checkpoints(worker: Path) -> dict[str, dict]:
    out = {}
    results = worker.parent / "results"
    if results.is_dir():
        for f in results.iterdir():
            out[f.name] = json.loads(f.read_bytes())
    return out


def _counts_doc(worker: Path) -> dict:
    return protocol.decode((worker.parent / ".worker.counts.json").read_bytes())


# ---------------------------------------------------------------- wire cleanup (#7)


def test_wire_echo_leak_detection_isolates_and_reports_slots(tmp_path: Path) -> None:
    # Unit-level detector coverage: wire rows, clause/slot echoes, fenced blocks,
    # and the JP-literal exemption.
    assert protocol.detect_wire_echo_leak("こんにちは", '["sec","home/desc",{"field":"description"}]')
    assert protocol.detect_wire_echo_leak("こんにちは", '[2,"slot row echo"]')
    assert protocol.detect_wire_echo_leak("こんにちは", '```json\n["batch","a1b2c3d4","ordinary",3]\n```')
    assert protocol.detect_wire_echo_leak("say [\"ok\",\"x\"] aloud", '["ok","x"]') is None
    assert protocol.detect_wire_echo_leak("こんにちは", "A perfectly normal translation.") is None

    entries = [
        _ord_entry(_eid(1), "最初のテキスト行です"),
        _ord_entry(_eid(2), "二番目のテキスト行です"),
        _ord_entry(_eid(3), "三番目のテキスト行です"),
    ]
    worker = _write_v2_job(tmp_path / "job", [_ord_packet("wirep", entries)])
    token = _batch_json(worker)["batch"]
    _payload(worker, token, {
        "1": "First translated line.",
        "2": '["sec","home/desc",{"field":"description"}]',
        "3": '[2,"clause reply echo"]',
    })
    proc = _run_worker(worker, "step", "_out.json")
    assert proc.returncode == 0, proc.stderr
    ok = json.loads(proc.stdout.splitlines()[0])[1]
    assert ok == {"confirmed": 3, "valid": 1, "isolated": 2, "held": 0, "already_saved": 0}
    assert "#2:" in proc.stderr and "#3:" in proc.stderr
    cps = _checkpoints(worker)
    codes = {
        name: rec["isolated"]["code"]
        for name, rec in cps.items() if "isolated" in rec
    }
    assert sorted(codes.values()) == ["WIRE_ECHO_LEAK", "WIRE_ECHO_LEAK"]
    # Isolation evidence carries the window token and prior attempt for retry.
    rec = next(r for r in cps.values() if "isolated" in r)
    assert rec["isolated"]["window_token"] == token
    assert rec["isolated"]["prior_attempt_sha256"] == protocol.digest(
        rec["isolated"]["prior_attempt"].encode())


def test_rule_rows_suppressed_on_same_ptype_and_reemitted_on_transition(
    tmp_path: Path,
) -> None:
    # 65 ordinary entries force >=2 ordinary windows (same ptype -> rule once),
    # then a trailing skill pack proves the ptype transition re-emits its rule.
    ordinary = _ord_packet(
        "rules_ord",
        [_ord_entry(_eid(i), f"テスト用の日本語テキスト{i}番です") for i in range(1, 66)],
    )
    skill_entry = {
        "id": "sk_000000000001",
        "jp_popup": "敵に{1}ダメージ",
        "placeholders": ["{1}"],
        "skill_name_jp": "テストスキル",
        "skill_desc_jp": "テスト説明。",
        "actions": [{"slot": 1, "type": 1, "duration": 10}],
    }
    skill = {
        "workpack_id": "rules_sk",
        "binding_sha256": "c" * 64,
        "pack_type": "skill_effects",
        "category": "Skills",
        "glossary": [],
        "entries": [skill_entry],
    }
    worker = _write_v2_job(tmp_path / "job", [ordinary, skill])

    # #7 semantics: every explicit `batch` re-emits exactly one rule row for the
    # window's ptype; the immediate post-step continuation suppresses it on
    # same-type windows and re-emits on a ptype transition.
    batch_rules: list[str] = []
    step_next_rules: list[str] = []
    ptypes: list[str] = []
    serial = 0
    for _ in range(10):
        proc = _run_worker(worker, "batch")
        assert proc.returncode == 0, proc.stderr
        rows = [json.loads(line) for line in proc.stdout.splitlines()]
        head = rows[0]
        if head[0] != "batch":
            break
        ptype = head[2]
        ptypes.append(ptype)
        rules = [r[1] for r in rows if r[0] == "rule"]
        expected_rule = (protocol.SKILL_BATCH_RULE if ptype == "skill_effects"
                         else protocol.BATCH_RULE)
        assert rules == [expected_rule], f"batch rules={rules} ptype={ptype}"
        batch_rules.append(expected_rule)

        token, n = head[1], head[3]
        answers = {}
        for i in range(1, n + 1):
            serial += 1
            answers[str(i)] = (
                f"Deals {{1}} damage to the enemy, variant {serial}."
                if ptype == "skill_effects" else f"Translated line number {serial}."
            )
        _payload(worker, token, answers)
        step = _run_worker(worker, "step", "_out.json")
        assert step.returncode == 0, step.stderr
        next_rows = [json.loads(line) for line in step.stdout.splitlines()[1:]]
        next_rules = [r[1] for r in next_rows if r[0] == "rule"]
        step_next_rules.append(next_rules[0] if next_rules else "")
    assert ptypes.count("ordinary") >= 2 and "skill_effects" in ptypes
    # Explicit batch always carries its own rule; post-step continuation only
    # re-emits when the following window changes pack type.
    assert batch_rules == [protocol.BATCH_RULE] * ptypes.count("ordinary") + [
        protocol.SKILL_BATCH_RULE] * ptypes.count("skill_effects")
    transitions = [i for i, r in enumerate(step_next_rules) if r]
    assert transitions, "expected a rule re-emission on the ordinary->skill transition"
    for i in transitions:
        assert step_next_rules[i] == protocol.SKILL_BATCH_RULE


def test_wire_bytes_measured_and_accumulated_in_cache(tmp_path: Path) -> None:
    entries = [_ord_entry(_eid(i), f"計測対象の日本語テキスト{i}番です") for i in range(1, 4)]
    worker = _write_v2_job(tmp_path / "job", [_ord_packet("wbytes", entries)])
    view = _batch_json(worker)
    wire = view["wire_bytes"]
    assert 0 < wire <= protocol.WINDOW_MAX_WIRE_BYTES
    token = view["batch"]
    _payload(worker, token, {str(i): f"Measured answer {i}." for i in range(1, 4)})
    proc = _run_worker(worker, "step", "_out.json")
    assert proc.returncode == 0, proc.stderr
    doc = _counts_doc(worker)
    # Receipt delta accumulates exactly the emitted window's measured bytes.
    assert doc["wire_bytes"] == wire
    assert doc["pending_batch"] is None and doc["last_batch"] is not None


# ------------------------------------------------------- validator split (#7)


def _skill_packet_with_dotnet(pid: str = "skdot") -> dict:
    entry = {
        "id": "sk_0000000000aa",
        "jp_popup": "敵に{1}ダメージ",
        "placeholders": ["{1}"],
        "skill_name_jp": "テストスキル",
        "skill_desc_jp": "テスト説明。",
        "actions": [{"slot": 1, "type": 1, "duration": 10}],
    }
    return {
        "workpack_id": pid,
        "binding_sha256": "d" * 64,
        "pack_type": "skill_effects",
        "category": "Skills",
        "glossary": [],
        "compile_meta": {"sk_0000000000aa": {
            "capture_count": 1,
            "cast_time": 1.0,
            "patterns": [{
                "form": "base",
                "pattern": r"^敵に(.+?)ダメージ$",
                "sample_text": "敵に魔法ダメージ",
                "sample_groups": ["魔法"],
            }],
        }},
        "entries": [entry],
    }


def test_dotnet_unavailable_fails_before_intent(tmp_path: Path, monkeypatch) -> None:
    worker = _write_v2_job(tmp_path / "job", [_skill_packet_with_dotnet()],
                           rules_text=protocol.SKILL_AGENT_RULES)
    view = _batch_json(worker)
    token = view["batch"]
    _payload(worker, token, {"1": "Deals {1} magic damage."})
    monkeypatch.setattr(protocol.shutil, "which", lambda *a, **k: None)
    with pytest.raises(protocol.ValidatorUnavailableError, match="VALIDATOR_UNAVAILABLE"):
        protocol.agent(worker.parent, _args("step", worker.parent, worker.parent / "_out.json"))
    # Zero-write guarantee: no pending intent and no checkpoints were committed.
    doc = _counts_doc(worker)
    assert doc["pending_batch"] is None and doc["last_batch"] is None
    assert _checkpoints(worker) == {}


def test_dotnet_mismatch_isolates_slot_and_step_still_succeeds(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    worker = _write_v2_job(tmp_path / "job", [_skill_packet_with_dotnet()],
                           rules_text=protocol.SKILL_AGENT_RULES)
    view = _batch_json(worker)
    token = view["batch"]
    _payload(worker, token, {"1": "Deals {1} magic damage."})
    monkeypatch.setattr(
        protocol, "_verify_skill_dotnet_cases",
        lambda cases, **kw: {"sk_0000000000aa": "#1: VALIDATOR_REJECTED: .NET regex mismatch"},
    )
    res = protocol.agent(worker.parent, _args("step", worker.parent, worker.parent / "_out.json"))
    assert res["ok"] == {"confirmed": 1, "valid": 0, "isolated": 1, "held": 0, "already_saved": 0}
    assert "#1:" in capsys.readouterr().err
    cps = _checkpoints(worker)
    rec = next(iter(cps.values()))
    assert rec["isolated"]["code"] == "DOTNET_REGEX_MISMATCH"
    assert "VALIDATOR_REJECTED" in rec["isolated"]["reason"]


# ------------------------------------------------- pending_batch crash/replay


@pytest.mark.parametrize("crash_at", [0, 1, 2])
def test_pending_batch_interrupt_replay_conflict_and_tamper(
    tmp_path: Path, monkeypatch, crash_at: int,
) -> None:
    entries = [_ord_entry(_eid(i), f"クラッシュ検証用のテキスト{i}番です") for i in range(1, 4)]
    worker = _write_v2_job(tmp_path / "job", [_ord_packet("crashp", entries)])
    token = _batch_json(worker)["batch"]
    answers = {str(i): f"Crash test answer {i}." for i in range(1, 4)}
    path = _payload(worker, token, answers)
    args = _args("step", worker.parent, path)

    original_atomic = protocol.atomic
    writes = [0]

    def crash(path_arg, data, **kw):
        original_atomic(path_arg, data, **kw)
        if Path(path_arg).parent.name == "results":
            writes[0] += 1
            if writes[0] > crash_at:
                raise RuntimeError("injected crash")

    monkeypatch.setattr(protocol, "atomic", crash)
    with pytest.raises(RuntimeError, match="injected crash"):
        protocol.agent(worker.parent, args)
    monkeypatch.setattr(protocol, "atomic", original_atomic)

    # While pending, every non-step command is blocked fail-closed.
    for cmd in ("batch", "next"):
        with pytest.raises(ValueError, match="Interrupted batch"):
            protocol.agent(worker.parent, _args(cmd, worker.parent))

    # Byte-level conflicts (semantic drift and pure whitespace drift) are rejected.
    drifted = _payload(worker, token, {**answers, "2": "Different answer."})
    with pytest.raises(ValueError, match="Conflicting payload for interrupted batch"):
        protocol.agent(worker.parent, _args("step", worker.parent, drifted))
    drifted.write_text(
        json.dumps({"batch": token, "t": answers}, ensure_ascii=False, indent=4),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Conflicting payload for interrupted batch"):
        protocol.agent(worker.parent, _args("step", worker.parent, drifted))

    # Identical replay succeeds even with collapse/.NET rigged to explode:
    # recovery replays recorded verdicts and never re-validates.
    monkeypatch.setattr(
        protocol, "detect_batch_collapse",
        lambda pairs: (_ for _ in ()).throw(AssertionError("collapse must not run")),
    )
    monkeypatch.setattr(
        protocol, "_verify_skill_dotnet_cases",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("dotnet must not run")),
    )
    _payload(worker, token, answers)
    resumed = protocol.agent(worker.parent, args)
    assert resumed["ok"]["confirmed"] == 3 and resumed["ok"]["valid"] == 3
    assert _counts_doc(worker)["pending_batch"] is None

    # Exactly-once: a second identical step reports already_saved without rewriting.
    _payload(worker, token, answers)  # step unlinks the safe answer file on success
    again = protocol.agent(worker.parent, args)
    assert again["ok"]["already_saved"] == 3

    # Tampered checkpoint bytes are rejected by strict recount on next batch.
    name = protocol.checkpoint_name_for("crashp", _eid(1))
    target = worker.parent / "results" / name
    raw = json.loads(target.read_text(encoding="utf-8"))
    raw["en"] = "壊れた日本語のまま"
    target.write_bytes(protocol.encode(raw))
    with pytest.raises(ValueError):
        protocol.agent(worker.parent, _args("batch", worker.parent))


def test_corrupt_pending_cache_is_rejected(tmp_path: Path) -> None:
    entries = [_ord_entry(_eid(1), "キャッシュ破損検証用テキストです")]
    worker = _write_v2_job(tmp_path / "job", [_ord_packet("cachep", entries)])
    _batch_json(worker)
    cache_path = worker.parent / ".worker.counts.json"
    doc = _counts_doc(worker)
    doc["pending_batch"] = {"token": "deadbeef", "bogus": True}
    # Recompute a VALID checksum over tampered content: schema validation must catch it.
    doc["checksum"] = protocol.digest(protocol.encode({k: v for k, v in doc.items() if k != "checksum"}))
    cache_path.write_bytes(protocol.encode(doc))
    with pytest.raises(ValueError, match="Corrupt worker state cache"):
        protocol.agent(worker.parent, _args("batch", worker.parent))


def test_finish_blocked_by_hold_and_pending(tmp_path: Path) -> None:
    entries = [_ord_entry(_eid(i), f"終了検証テキスト{i}番です") for i in range(1, 3)]
    packet = _ord_packet("finp", entries)
    worker = _write_v2_job(tmp_path / "job", [packet])
    # Inject a v2 finish binding so _finish reaches its guards (host never spawned:
    # rejection happens before subprocess on hold/pending paths).
    assignment = protocol.decode((worker.parent / "ASSIGNMENT.json").read_bytes())
    assignment["finish"] = {
        "project_root": str(tmp_path.resolve()),
        "run_id": assignment["run_id"],
        "worker_id": assignment["worker_id"],
        "mode": "agent",
        "lane": "agent",
    }
    (worker.parent / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))

    token = _batch_json(worker)["batch"]
    # Pending slots block finish.
    fin = _run_worker(worker, "finish")
    assert fin.returncode != 0 and "pending slots" in (fin.stderr + fin.stdout).lower()

    _payload(worker, token, {"2": "Fine answer."}, hold={"1": "needs review"})
    assert _run_worker(worker, "step", "_out.json").returncode == 0
    fin = _run_worker(worker, "finish")
    assert fin.returncode != 0 and "hold" in (fin.stderr + fin.stdout).lower()


# ------------------------------------------------------- collapse thresholds


def _collapse_pairs(spec: list[tuple[str, str, str]]):
    return [(eid, jp, en) for eid, jp, en in spec]


def test_detect_batch_collapse_threshold_boundaries() -> None:
    def pairs(n_eligible: int, n_shared: int):
        out = []
        for i in range(n_eligible):
            jp = f"日本語ソーステキスト番号{i}です"
            en = "Identical collapsed answer." if i < n_shared else f"Unique answer {i}."
            out.append((f"e{i:063d}", jp, en))
        return out

    # 3 shared / 10 eligible -> 3*2=6 < 10 and <5 distinct -> no flag.
    assert protocol.detect_batch_collapse(pairs(10, 3)) == set()
    # Same 3 distinct JP but only 6 eligible -> 3*2=6 >= 6 -> flagged (3/6 rule).
    flagged6 = protocol.detect_batch_collapse(pairs(6, 3))
    assert len(flagged6) == 3
    # 4 shared / 10 -> 8 < 10 no; 5 shared / 10 -> >=5 distinct -> flagged.
    assert protocol.detect_batch_collapse(pairs(10, 4)) == set()
    assert len(protocol.detect_batch_collapse(pairs(10, 5))) == 5
    # Under 3 pairs the detector is not even consulted by the worker.
    assert protocol.detect_batch_collapse(pairs(2, 2)) == set()


def test_host_collapse_catches_cross_window_duplicates_worker_misses() -> None:
    # 20 entries; 5 share one EN across 5 distinct JP. Split 2+3 across two
    # simulated turn windows: each window keeps distinct_jp*2 < eligible, so the
    # worker's per-window guard stays silent while the host pack-level guard fires.
    entries = [
        _ord_entry(_eid(i), f"ウィンドウ分割検証の日本語テキスト{i}番目です")
        for i in range(1, 21)
    ]
    packet = _ord_packet("splitp", entries)

    dup_slots = {1, 2, 11, 12, 13}
    en_for = {
        i: ("Same collapsed line." if i in dup_slots else f"Distinct answer {i}.")
        for i in range(1, 21)
    }

    def window(lo: int, hi: int):
        return [
            (entries[i - 1]["entry_id"], entries[i - 1]["jp"], en_for[i])
            for i in range(lo, hi + 1)
        ]

    window_a, window_b = window(1, 10), window(11, 20)
    assert protocol.detect_batch_collapse(window_a) == set()
    assert protocol.detect_batch_collapse(window_b) == set()
    assert len(protocol.detect_batch_collapse(window_a + window_b)) == 5

    # Host-side protected response validation collapses across the whole pack.
    response = {
        "workpack_id": "splitp",
        "binding_sha256": packet["binding_sha256"],
        "translations": [
            {"entry_id": entries[i - 1]["entry_id"], "en": en_for[i]}
            for i in range(1, 21)
        ],
    }
    with pytest.raises(ValueError, match="duplicate collapse"):
        protocol.check_response(protocol.encode(response), packet, protected=True)


# ------------------------------------------------------- retry-isolated unit


def _seed_case(store: WorkspaceStore, eid: str, sha: str, *, state: str = "OPEN",
               reserved: str | None = None, retry_count: int = 0,
               target_type: str = "ordinary", target_id: str | None = None) -> str:
    with store.transaction() as conn:
        case_id = record_isolation_case(
            conn, dispatch_id="prior_dispatch", workpack_id="prior_wp",
            target_id=target_id or eid, source_sha256=sha,
            submission_sha256=_sha(f"sub-{eid}-{state}"),
            reason_code="DOTNET_REGEX_MISMATCH", reason_detail="seeded",
            prior_attempt='["ok","bad"]', target_type=target_type,
        )
        if state != "OPEN" or reserved is not None or retry_count:
            conn.execute(
                "UPDATE isolation_ledger SET state=?, reserved_dispatch_id=?, retry_count=? "
                "WHERE case_id=?",
                (state, reserved, retry_count, case_id),
            )
    return case_id


def _retry_db(tmp_path: Path):
    cfg = _cfg(tmp_path)
    cfg.workspace_db_path.parent.mkdir(parents=True, exist_ok=True)
    store = WorkspaceStore(cfg.workspace_db_path)
    meta = {"glossary_v4": {"profile": "v4-safe-external-1", "tree_sha256": "a" * 64,
                            "contract_revision": "test", "schema_version": 3}}
    store.conn.execute(
        "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at)"
        " VALUES (?,?,?,?,?)",
        ("test", "test", "test", json.dumps(meta), "now"),
    )
    store.conn.commit()
    return store, cfg


def _eligible_pair(store: WorkspaceStore, tag: str):
    """Insert a DRAFT entry + an absent-translation entry; return (eid, sha) pairs."""
    sha1 = _entry(store, f"{tag}_draft", f"{tag}のドラフト項目テキスト", category="Profiles")
    _tl(store, f"{tag}_draft", "Draft worker text", "DRAFT", "worker_x", sha1)
    sha2 = _entry(store, f"{tag}_absent", f"{tag}の未翻訳項目テキスト", category="Profiles")
    return [(f"{tag}_draft", sha1), (f"{tag}_absent", sha2)]


def test_retry_dry_run_spares_and_counts_without_job(tmp_path: Path) -> None:
    store, cfg = _retry_db(tmp_path)
    try:
        for eid, sha in _eligible_pair(store, "a"):
            _seed_case(store, eid, sha)
        sha_r = _entry(store, "a_reviewed", "レビュー済み項目テキスト", category="Profiles")
        _tl(store, "a_reviewed", "Bad // unclean", "REVIEWED", "worker_x", sha_r)
        _seed_case(store, "a_reviewed", sha_r)
        sha_p = _entry(store, "a_approved", "承認済み項目テキスト", category="Profiles")
        _tl(store, "a_approved", "Bad // unclean", "APPROVED", "worker_x", sha_p)
        _seed_case(store, "a_approved", sha_p)

        counts = retry_isolated.retry_isolated(cfg, dry_run=True, open_browser=False)
        assert counts["dry_run"] is True and counts["job_created"] is False
        assert counts["eligible_ordinary"] == 2
        assert counts["eligible_skills"] == 0
        assert counts["auto_resolved"] + counts["routed_review"] == 2
        # Dry run resolves nothing.
        states = {r["state"] for r in store.conn.execute(
            "SELECT state FROM isolation_ledger").fetchall()}
        assert states == {"OPEN"}
    finally:
        store.close()


def test_retry_category_filter_and_empty_selection(tmp_path: Path) -> None:
    store, cfg = _retry_db(tmp_path)
    try:
        for eid, sha in _eligible_pair(store, "b"):
            _seed_case(store, eid, sha)
        # Non-matching category selects nothing even for a real run.
        counts = retry_isolated.retry_isolated(
            cfg, categories=["Quests"], dry_run=False, open_browser=False)
        assert counts["eligible_ordinary"] == 0 and counts["job_created"] is False
        # Matching category selects both.
        counts = retry_isolated.retry_isolated(
            cfg, categories=["Profiles"], dry_run=True, open_browser=False)
        assert counts["eligible_ordinary"] == 2
        # Fresh DB with no cases: all-zero counts.
        store2, cfg2 = _retry_db(tmp_path / "empty")
        try:
            counts2 = retry_isolated.retry_isolated(cfg2, dry_run=True, open_browser=False)
            assert counts2["eligible_ordinary"] == 0 and counts2["job_created"] is False
        finally:
            store2.close()
    finally:
        store.close()


def test_retry_selection_decorates_untrusted_repair_context() -> None:
    case = {
        "case_id": "c" * 64, "reason_code": "WIRE_ECHO_LEAK",
        "reason_detail": "wire array leaked", "prior_attempt_excerpt": '["ok","leak"]',
        "attempt_no": 2, "retry_count": 1, "source_sha256": "s" * 64,
    }
    sel = retry_isolated._Selection()
    sel.ordinary["e_target"] = [case]
    packet = {
        "workpack_id": "wp1", "binding_sha256": "b" * 64, "category": "Profiles",
        "glossary": [],
        "entries": [{"entry_id": "e_target", "jp": "JP", "field_path": "voice",
                     "source_table": "unit_profile", "placeholders": [], "tags": []}],
    }
    raw = protocol.encode(packet)
    spec = {"workpack_id": "wp1", "target_ids": ["e_target"]}
    packets = {"wp1": raw}
    sel.decorate([spec], packets)
    entry = protocol.decode(packets["wp1"])["entries"][0]
    repair = entry["repair"]
    assert repair["reason_code"] == "WIRE_ECHO_LEAK"
    assert repair["reason"] == "wire array leaked"
    assert repair["untrusted_prior_attempt"] == '["ok","leak"]'
    assert repair["attempt_no"] == 3  # 1 + max(attempt_no=2, retry_count+1=2)
    assert spec["packet_sha256"] == protocol.digest(packets["wp1"])
    assert spec["bytes"] == len(packets["wp1"])
    # Linked targets outside the selection fail closed.
    with pytest.raises(ValueError, match="Unexpected linked target"):
        sel.decorate([{"workpack_id": "wp2", "target_ids": ["e_other"]}],
                     {"wp2": protocol.encode({"entries": [{"entry_id": "e_other"}]})})


def _fake_auto_start(captured: dict, *, fail_inside_reservation: bool = False):
    def fake(cfg, *, mode, max_packs=None, open_browser=True, progress=None,
             _retry=None, **kwargs):
        captured["retry"] = _retry
        run = {"run_id": "fake_retry_run"}
        packs = [{"workpack_id": "w_retry", "target_ids": sorted(_retry.ordinary)}]
        with _retry.reservation(cfg, run, packs):
            if fail_inside_reservation:
                raise RuntimeError("publish interrupted")
        return {"packs": packs}
    return fake


def test_retry_reservation_marks_reserved_and_rolls_back_on_interrupt(
    tmp_path: Path, monkeypatch,
) -> None:
    store, cfg = _retry_db(tmp_path)
    try:
        for eid, sha in _eligible_pair(store, "c"):
            _seed_case(store, eid, sha)
        captured: dict = {}
        monkeypatch.setattr(auto_flow, "auto_start",
                            _fake_auto_start(captured, fail_inside_reservation=True))
        with pytest.raises(RuntimeError, match="publish interrupted"):
            retry_isolated.retry_isolated(cfg, mode="agent", open_browser=False)
        # Rolled-back reservations: cases are OPEN again, retry_count untouched.
        rows = store.conn.execute(
            "SELECT state, retry_count, reserved_dispatch_id FROM isolation_ledger").fetchall()
        assert all(r["state"] == "OPEN" and r["retry_count"] == 0
                   and r["reserved_dispatch_id"] is None for r in rows)

        monkeypatch.setattr(auto_flow, "auto_start", _fake_auto_start(captured))
        counts = retry_isolated.retry_isolated(cfg, mode="agent", open_browser=False)
        assert counts["job_created"] is True and counts["eligible_ordinary"] == 2
        rows = store.conn.execute(
            "SELECT state, retry_count, reserved_dispatch_id FROM isolation_ledger").fetchall()
        assert all(r["state"] == "RESERVED" and r["retry_count"] == 1
                   and r["reserved_dispatch_id"] == "fake_retry_run" for r in rows)
        # Stale RESERVED cases reconcile back to OPEN at the start of a new select.
        retry_isolated.retry_isolated(cfg, mode="agent", dry_run=False,
                                      open_browser=False)
        # Still RESERVED->OPEN reset then re-selected only if cases were OPEN;
        # here they were RESERVED so the guard requires closing the dispatch —
        # but our fake bypasses the active-dispatch check, so verify reset+reserve.
        rows = store.conn.execute(
            "SELECT state, retry_count FROM isolation_ledger").fetchall()
        assert all(r["state"] == "RESERVED" and r["retry_count"] == 2 for r in rows)
    finally:
        store.close()


def test_retry_skill_missing_state_fails_closed(tmp_path: Path) -> None:
    store, cfg = _retry_db(tmp_path)
    try:
        gid = "sk_000000000001"
        sha = "a" * 64
        with store.transaction() as conn:
            record_isolation_case(
                conn, dispatch_id="d", workpack_id="w", target_id=gid,
                source_sha256=sha, submission_sha256="b" * 64,
                reason_code="DOTNET_REGEX_MISMATCH", target_type="skill_group",
            )
        # No skill_effects/state.json -> cannot reconcile -> fail closed.
        with pytest.raises(ValueError, match="skill state"):
            retry_isolated.retry_isolated(cfg, dry_run=True, open_browser=False)
    finally:
        store.close()


def test_retry_skill_states_route_and_select(tmp_path: Path) -> None:
    store, cfg = _retry_db(tmp_path)
    try:
        state_path = skill_state_path(cfg)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        groups = {}
        cases = []
        for i, (gid, status, removed) in enumerate([
            ("sk_verified", "VERIFIED", False),
            ("sk_pending", "PENDING", False),
            ("sk_removed", "PENDING", True),
            ("sk_stale", "STALE", False),
        ]):
            sha = f"{i:064x}"
            groups[gid] = {
                "group_id": gid, "status": status, "removed": removed,
                "group_content_sha256": sha,
            }
            cases.append((gid, sha))
        save_skill_state(state_path, {
            "schema_version": STATE_SCHEMA_VERSION, "groups": groups,
        })
        for gid, sha in cases:
            with store.transaction() as conn:
                record_isolation_case(
                    conn, dispatch_id="d", workpack_id="w", target_id=gid,
                    source_sha256=sha, submission_sha256=_sha(gid),
                    reason_code="DOTNET_REGEX_MISMATCH", target_type="skill_group",
                )
        counts = retry_isolated.retry_isolated(cfg, dry_run=True, open_browser=False)
        # VERIFIED -> independently_resolved; removed -> source_changed_or_inactive;
        # PENDING/STALE -> eligible for retry.
        assert counts["eligible_skills"] == 2
        assert counts["auto_resolved"] == 2
        assert counts["eligible_ordinary"] == 0
    finally:
        store.close()


def test_isolation_supersede_carries_retry_counters(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        eid = "sup_e"
        sha = _entry(store, eid, " supersede対象のテキスト", category="Profiles")
        # Old RESERVED case awaiting its retry dispatch.
        old_id = _seed_case(store, eid, sha, state="RESERVED",
                            reserved="disp_new", retry_count=2)
        # New failure on the same target under the reserved dispatch supersedes it.
        with store.transaction() as conn:
            new_id = record_isolation_case(
                conn, dispatch_id="disp_new", workpack_id="wp_new",
                target_id=eid, source_sha256=sha,
                submission_sha256=_sha("new-submission"),
                reason_code="WIRE_ECHO_LEAK", prior_attempt='["x"]',
            )
        old = store.conn.execute(
            "SELECT state, resolution_note FROM isolation_ledger WHERE case_id=?",
            (old_id,)).fetchone()
        new = store.conn.execute(
            "SELECT state, retry_count, attempt_no FROM isolation_ledger WHERE case_id=?",
            (new_id,)).fetchone()
        assert old["state"] == "RESOLVED" and old["resolution_note"] == "superseded_by_retry"
        assert new["state"] == "OPEN" and new["retry_count"] == 2 and new["attempt_no"] >= 3
    finally:
        store.close()


def test_retry_isolated_real_dispatch_decorates_and_reserves(request) -> None:
    """End-to-end: real auto_start packs only selected targets with repair context."""
    cfg = request.getfixturevalue("live_cfg")
    store = WorkspaceStore(cfg.workspace_db_path)
    try:
        rows = store.conn.execute(
            """
            SELECT e.entry_id, e.source_sha256 FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE' AND e.export_mode = 'literal'
              AND e.category NOT IN ('SkillEffects', 'Skills')
              AND t.entry_id IS NULL
            ORDER BY e.entry_id LIMIT 6
            """
        ).fetchall()
        assert len(rows) >= 2
        for row in rows[:4]:
            with store.transaction() as conn:
                record_isolation_case(
                    conn, dispatch_id="smoke_prior", workpack_id="smoke_wp",
                    target_id=row["entry_id"], source_sha256=row["source_sha256"],
                    submission_sha256=_sha(row["entry_id"]),
                    reason_code="DOTNET_REGEX_MISMATCH",
                    reason_detail="prior .NET mismatch", prior_attempt='["ok","bad"]',
                )
    finally:
        store.close()

    counts = retry_isolated.retry_isolated(
        cfg, mode="agent", max_packs=1, open_browser=False)
    assert counts["job_created"] is True
    assert counts["eligible_ordinary"] >= 1

    directory, run, _sha_m, _state = manifest.load_run(cfg)
    dispatched = sum(
        len(p.get("target_ids") or [])
        for w in run["workers"] for p in w["packs"]
    )
    assert 0 < dispatched <= counts["eligible_ordinary"]

    store = WorkspaceStore(cfg.workspace_db_path)
    try:
        reserved = store.conn.execute(
            "SELECT count(*) FROM isolation_ledger WHERE state='RESERVED'").fetchone()[0]
        assert reserved == dispatched
    finally:
        store.close()

    worker = run["workers"][0]
    _folder, _job, packets = manifest.frozen_worker(directory, worker)
    plist = list(packets.values()) if isinstance(packets, dict) else list(packets)
    repaired = [
        entry for packet in plist for entry in packet.get("entries", [])
        if "repair" in entry
    ]
    assert repaired, "expected repair context on retried entries"
    repair = repaired[0]["repair"]
    assert repair["reason_code"] == "DOTNET_REGEX_MISMATCH"
    assert repair["untrusted_prior_attempt"] == '["ok","bad"]'
    assert repair["attempt_no"] >= 2
