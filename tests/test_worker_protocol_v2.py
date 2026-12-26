"""Lean unit and integration tests for Mimi Worker Protocol v2 (batch/step, sizing, scheduling)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mimi.config import load_config
from mimi.ops import agent_job, auto_flow, protocol
from mimi.skill.state import STATE_SCHEMA_VERSION
from mimi.skill.workflow import AGENT_SKILL_PACK_SIZE, SKILL_PACK_DEFAULT_SIZE, build_skill_workpacks


def _write_v2_job(
    job_dir: Path,
    packets: list[dict[str, Any]],
    *,
    rules_text: str | None = None,
    unit_ids_by_pid: dict[str, int | None] | None = None,
) -> Path:
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "packs").mkdir(exist_ok=True)
    worker_py = job_dir / "worker.py"
    worker_py.write_bytes(Path(protocol.__file__).read_bytes())
    rules_bytes = (rules_text if rules_text is not None else protocol.MIXED_AGENT_RULES).encode("utf-8")
    (job_dir / "README_WORKER.md").write_bytes(rules_bytes)
    specs: list[dict[str, Any]] = []
    for pkt in packets:
        pid = pkt["workpack_id"]
        ptype = protocol.packet_type(pkt)
        id_key = protocol.id_field_for(ptype)
        raw = protocol.encode(pkt)
        rel = f"packs/{pid}.workpack.json"
        (job_dir / rel).write_bytes(raw)
        spec: dict[str, Any] = {
            "workpack_id": pid,
            "binding_sha256": pkt["binding_sha256"],
            "category": pkt.get("category", "General"),
            "entry_ids": [e[id_key] for e in pkt["entries"]],
            "jp_chars": sum(len(e.get("jp_popup", e.get("jp", ""))) for e in pkt["entries"]),
            "bytes": len(raw),
            "packet_sha256": protocol.digest(raw),
            "input_path": rel,
            "output_path": f"responses/{pid}.response.json",
        }
        if ptype != "ordinary":
            spec["pack_type"] = ptype
        if unit_ids_by_pid and pid in unit_ids_by_pid and unit_ids_by_pid[pid] is not None:
            spec["unit_id"] = unit_ids_by_pid[pid]
        specs.append(spec)
    assignment = {
        "version": protocol.VERSION,
        "run_id": "v2_test_run",
        "worker_id": "w01",
        "assignment_id": "a_v2",
        "profile": "v2",
        "rules_path": "README_WORKER.md",
        "rules_sha256": protocol.digest(rules_bytes),
        "return": {"version": protocol.VERSION, "run_id": "v2_test_run", "worker_id": "w01", "assignment_id": "a_v2"},
        "packs": specs,
    }
    (job_dir / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))
    return worker_py


def _ord_packet(
    pid: str,
    entries: list[dict[str, Any]],
    *,
    category: str = "HomeScreen",
    glossary: list[dict[str, Any]] | None = None,
    speaker: dict[str, Any] | None = None,
    rhs_strip_fields: list[str] | None = None,
) -> dict[str, Any]:
    pkt: dict[str, Any] = {
        "workpack_id": pid,
        "binding_sha256": protocol.digest(pid.encode("utf-8")),
        "category": category,
        "glossary": glossary or [],
        "entries": entries,
    }
    if speaker is not None:
        pkt["speaker_guidance"] = speaker
    if rhs_strip_fields is not None:
        pkt["rhs_newline_strip_fields"] = rhs_strip_fields
    return pkt


def _ord_entry(
    eid: str,
    jp: str,
    *,
    field_path: str = "description",
    source_table: str = "unit_comments",
    placeholders: list[str] | None = None,
    tags: list[str] | None = None,
    strip_rhs_newlines: bool = False,
    context_only: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    e: dict[str, Any] = {
        "entry_id": eid,
        "jp": jp,
        "field_path": field_path,
        "source_table": source_table,
        "placeholders": placeholders or [],
        "tags": tags or [],
    }
    if strip_rhs_newlines:
        e["strip_rhs_newlines"] = True
    if context_only:
        e["context_only"] = context_only
    return e


def _run_worker(worker: Path, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(worker), *args],
        cwd=str(worker.parent),
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _fake_skill_group(gid: str, uid: int, jp_popup: str, *, shared_with: list[int] | None = None) -> dict[str, Any]:
    owners = [uid, *(shared_with or [])]
    return {
        "group_id": gid,
        "status": "PENDING",
        "removed": False,
        "primary_unit_id": uid,
        "owner_units": owners,
        "unit_names": {str(u): f"Unit_{u}" for u in owners},
        "skill_ids": [uid * 10 + 1],
        "slot_name": "main_skill_1",
        "jp_popup": jp_popup,
        "skill_name_jp": "テストスキル",
        "skill_desc_jp": "テスト説明。",
        "cast_time": 1.0,
        "placeholders": ["{1}"],
        "capture_count": 1,
        "actions": [{"slot": 1, "type": 1, "duration": 12, "jp": jp_popup}],
        "group_content_sha256": protocol.digest(gid.encode("utf-8")),
        "compile_patterns": [{"form": "base", "literals": ["敵単体に", "ダメージ"], "groups": [1]}],
    }


def test_agent_preset_and_safety_defaults() -> None:
    cfg = load_config()
    raw = json.loads((cfg.project_root / "config" / "default_config.json").read_text(encoding="utf-8"))
    assert raw["ops"]["agent_preset"] == "standard"
    assert raw["glossary_profile"] == "v4-safe-external-1"
    assert raw["ops"]["pilot_verified_modes"] == []
    assert raw["ops"]["agent_jobs_dir"] is None
    assert raw["ops"]["github_preset"] == "standard"
    assert raw["ops"]["zip_preset"] == "bulk-zip"
    assert SKILL_PACK_DEFAULT_SIZE == 8
    assert AGENT_SKILL_PACK_SIZE == 12


def test_windowing_unit_isolation_hoisting_escaping_and_glossary_dedup(tmp_path: Path) -> None:
    # Two packs of unit 100101 (should merge in one window), followed by unit 100201 (must NOT merge)
    p1 = _ord_packet(
        "character_Hiyori_100101_p01_g0001_aaaaaaaaaaaa",
        [
            _ord_entry("e" * 63 + "1", "春咲\nひより\u2028「おはよう」\\test", field_path="unit_name", context_only=[{"field_path": "comment", "jp": "元気がいっぱい"}]),
            _ord_entry("e" * 63 + "2", "元気がいっぱい", field_path="comment", strip_rhs_newlines=True),
        ],
        category="Character",
        glossary=[{"jp": "騎士くん", "en": "Kishi-kun", "avoid": ["Knight-kun"], "enforce": True}],
    )
    p2 = _ord_packet(
        "homescreen_Hiyori_100101_p01_g0001_bbbbbbbbbbbb",
        [
            _ord_entry("e" * 63 + "3", "おはよう！"),
            _ord_entry("e" * 63 + "4", "こんにちは！"),
        ],
        category="HomeScreen",
        glossary=[
            {"jp": "騎士くん", "en": "Kishi-kun", "avoid": ["Sir Knight"], "enforce": True},
            {"jp": "ヒヨリ", "en": "Hiyori", "avoid": []},
        ],
    )
    p3 = _ord_packet(
        "homescreen_Yui_100201_p01_g0001_cccccccccccc",
        [_ord_entry("e" * 63 + "5", "よろしくお願いします。")],
        category="HomeScreen",
    )
    worker = _write_v2_job(tmp_path / "job", [p1, p2, p3])

    proc = _run_worker(worker, "batch")
    assert proc.returncode == 0, proc.stderr
    assert "\u2028" not in proc.stdout
    rows = [json.loads(line) for line in proc.stdout.splitlines()]
    assert rows[0][0] == "batch"
    assert rows[0][2] == "ordinary"
    assert rows[0][3] == 5  # multi-unit cohesive packing: p1 (2) + p2 (2) + p3 (1) <= 4 speakers
    token = rows[0][1]
    assert len(token) == 8

    # Glossary deduplicated and avoids merged
    g_rows = [r for r in rows if r[0] == "glossary"]
    assert len(g_rows) == 1
    terms = {t[0]: t for t in g_rows[0][1:]}
    assert set(terms["騎士くん"][2]) == {"Knight-kun", "Sir Knight"}
    assert "ヒヨリ" in terms

    # Intra-window context_only suppressed for e1 because e2 is in the same window
    item1 = next(r for r in rows if isinstance(r[0], int) and r[0] == 1)
    assert len(item1) == 2 or "ctx" not in item1[2]

    # Section-level field/table hoisting on p2 (no per-entry metadata dicts)
    item3 = next(r for r in rows if isinstance(r[0], int) and r[0] == 3)
    item4 = next(r for r in rows if isinstance(r[0], int) and r[0] == 4)
    assert len(item3) == 2 and len(item4) == 2
    secs = [r for r in rows if r[0] == "sec"]
    assert [s[1] for s in secs] == ["char", "home/desc", "home/desc"]
    assert secs[1][2]["field"] == "description" and secs[1][2]["table"] == "unit_comments"

    # Reject non-canonical slot key, overlap, missing slot, stale token, duplicate JSON keys (all zero-write)
    bad_payloads = [
        '{"batch":"00000000","t":{"1":"a","2":"b","3":"c","4":"d","5":"e"}}',
        f'{{"batch":"{token}","t":{{"01":"a","2":"b","3":"c","4":"d","5":"e"}}}}',
        f'{{"batch":"{token}","t":{{"1":"a","2":"b","3":"c","5":"e"}},"hold":{{"3":"dup","4":"x"}}}}',
        f'{{"batch":"{token}","t":{{"1":"a","2":"b","3":"c"}}}}',
        f'{{"batch":"{token}","t":{{"1":"a","1":"dup","2":"b","3":"c","4":"d","5":"e"}}}}',
    ]
    for idx, body in enumerate(bad_payloads):
        f = tmp_path / "job" / f"_bad_{idx}.json"
        f.write_text(body, encoding="utf-8")
        r = _run_worker(worker, "step", str(f))
        assert r.returncode == 5, f"Case {idx} should fail: {r.stdout}"
        f.unlink()
    assert not (tmp_path / "job" / "results").exists()

    # Valid step commits window 1 (all 5 entries packed cohesively) -> Needs clarification
    good1 = tmp_path / "job" / "_out.json"
    good1.write_text(
        json.dumps({
            "batch": token,
            "t": {
                "1": "Harusaki\nHiyori \"Morning\" \\test",
                "2": "Full of energy",
                "3": "Good morning!",
                "5": "Nice to meet you.",
            },
            "hold": {"4": "Check tone"},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    res1 = _run_worker(worker, "step", "_out.json")
    assert res1.returncode == 0, res1.stderr
    lines1 = [json.loads(line) for line in res1.stdout.splitlines()]
    assert lines1[0] == ["ok", {"confirmed": 5, "valid": 4, "isolated": 0, "held": 1, "already_saved": 0}]
    assert lines1[1][0] == "status" and lines1[1][1] == "Needs clarification"

    # Idempotent replay of FINAL batch succeeds without rewriting; conflicting replay fails
    good1.write_text(
        json.dumps({
            "batch": token,
            "t": {"1": "Harusaki\nHiyori \"Morning\" \\test", "2": "Full of energy",
                  "3": "Good morning!", "5": "Nice to meet you."},
            "hold": {"4": "Check tone"},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    replay1 = _run_worker(worker, "step", "_out.json")
    assert replay1.returncode == 0, replay1.stderr
    assert json.loads(replay1.stdout.splitlines()[0]) == [
        "ok", {"confirmed": 5, "valid": 4, "isolated": 0, "held": 1, "already_saved": 5}]

    conflict1 = tmp_path / "job" / "_conflict.json"
    conflict1.write_text(
        json.dumps({
            "batch": token,
            "t": {"1": "DIFFERENT", "2": "Full of energy", "3": "Good morning!", "5": "Nice to meet you."},
            "hold": {"4": "Check tone"},
        }),
        encoding="utf-8",
    )
    assert _run_worker(worker, "step", str(conflict1)).returncode == 5
    conflict1.unlink()

    # Reopen hold (delete one checkpoint file) -> cache invalidates and reopened entry re-enters batch
    held_name = protocol.checkpoint_name_for(p2["workpack_id"], "e" * 63 + "4")
    (tmp_path / "job" / "results" / held_name).unlink()
    after_reopen = _run_worker(worker, "batch", "--json")
    assert after_reopen.returncode == 0, after_reopen.stderr
    ao = json.loads(after_reopen.stdout)
    assert ao["status"] == "Pending" and ao["count"] == 1 and ao["held"] == 0


def test_speaker_isolation_and_window_collapse_guard(tmp_path: Path) -> None:
    # Different speaker_guidance must split windows
    p1 = _ord_packet(
        "guildhouse_Hiyori_100101_p01_g0001_111111111111",
        [
            _ord_entry("a" * 63 + "1", "今日はいい天気だね！"),
            _ord_entry("a" * 63 + "2", "みんなで遊びに行こうよ！"),
            _ord_entry("a" * 63 + "3", "おいしいご飯を食べよう！"),
        ],
        speaker={"name": "Hiyori", "calls_yuuki": "Kishi-kun"},
    )
    p2 = _ord_packet(
        "guildhouse_Hiyori_100101_p02_g0001_222222222222",
        [_ord_entry("a" * 63 + "4", "別のスピーカーです。")],
        speaker={"name": "Alt", "calls_yuuki": "You"},
    )
    worker = _write_v2_job(tmp_path / "job", [p1, p2])
    out = json.loads(_run_worker(worker, "batch", "--json").stdout)
    assert out["count"] == 4  # multi-unit cohesive packing: p1 (3) + p2 (1) <= 4 speakers

    bad = tmp_path / "job" / "_out.json"
    bad.write_text(
        json.dumps({"batch": out["batch"], "t": {"1": "Exact same line.", "2": "Exact same line.", "3": "Exact same line.", "4": "Another line."}}),
        encoding="utf-8",
    )
    proc = _run_worker(worker, "step", "_out.json")
    assert proc.returncode == 0, proc.stderr
    ok_row = json.loads(proc.stdout.splitlines()[0])
    assert ok_row == ["ok", {"confirmed": 4, "valid": 1, "isolated": 3, "held": 0, "already_saved": 0}]
    for slot in (1, 2, 3):
        assert f"#{slot}: Suspected duplicate collapse" in proc.stderr


@pytest.mark.parametrize("voiced_first", [True, False])
def test_comment_voice_marker_is_scoped_across_mixed_pack_order(tmp_path: Path, voiced_first: bool) -> None:
    voice = {"name": "Maho", "calls_yuuki": "Ouji-han", "tone": "Kansai-ben",
             "tl_guidance": "Keep Kansai dialect."}
    voiced = _ord_packet("voiced", [_ord_entry("v" * 64, "ほんまやで")])
    voiced["speakers"] = {"1009": voice}
    voiced["entries"][0]["spk"] = "1009"
    voiced["entries"][0]["voice"] = True
    neutral = _ord_packet("neutral", [_ord_entry("n" * 64, "スキル説明")], category="Skills")
    packets = [voiced, neutral] if voiced_first else [neutral, voiced]
    worker = _write_v2_job(tmp_path / str(voiced_first), packets)
    result = _run_worker(worker, "batch")
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    speakers_rows = [row[1] for row in rows if row[0] == "speakers"]
    assert speakers_rows == [{"1009": voice}]
    sections = [row for row in rows if row[0] == "sec"]
    assert sum(row[2].get("spk") == "1009" for row in sections) == 1
    assert len(result.stdout.encode("utf-8")) <= 12_000


def test_comment_voice_long_guidance_respects_window_byte_boundary(tmp_path: Path) -> None:
    guidance = {"name": "Maho", "calls_yuuki": "Ouji-han", "tone": "Kansai-ben",
                "tl_guidance": "x" * 8000}
    packet = _ord_packet("long_voice", [_ord_entry("l" * 64, "ほんまやで")])
    packet["speakers"] = {"1009": guidance}
    packet["entries"][0]["spk"] = "1009"
    packet["entries"][0]["voice"] = True
    worker = _write_v2_job(tmp_path / "job", [packet])
    result = _run_worker(worker, "batch")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.encode("utf-8")) <= 12_000
    assert json.loads(next(line for line in result.stdout.splitlines()
                           if json.loads(line)[0] == "speakers"))[1] == {"1009": guidance}


def test_worker_step_rejects_error_glossary_avoid(tmp_path: Path) -> None:
    glossary = [{"jp": "騎士くん", "en": "Kishi-kun", "avoid": ["Knight-kun"], "enforce": "error"}]
    packet = _ord_packet("glossary", [_ord_entry("e" * 64, "騎士くん")], glossary=glossary)
    worker = _write_v2_job(tmp_path / "job", [packet])
    batch = json.loads(_run_worker(worker, "batch", "--json").stdout)
    response = tmp_path / "job" / "answer.json"
    response.write_text(json.dumps({"batch": batch["batch"], "t": {"1": "Knight-kun"}}), encoding="utf-8")
    failed = _run_worker(worker, "step", "answer.json")
    assert failed.returncode == 0, failed.stderr
    ok_row = json.loads(failed.stdout.splitlines()[0])
    assert ok_row[1]["isolated"] == 1 and ok_row[1]["valid"] == 0
    assert "#1: Avoid term 'Knight-kun' used (prefer 'Kishi-kun')" in failed.stderr


def test_sliced_window_filters_glossary_from_excluded_entries(tmp_path: Path) -> None:
    entries = [_ord_entry(f"e{i:063d}", f"JP term{i}") for i in range(protocol.WINDOW_ORD_MAX_ENTRIES + 1)]
    glossary = [
        {"jp": "term0", "en": "First"},
        {"jp": f"term{protocol.WINDOW_ORD_MAX_ENTRIES}", "en": "Tail"},
    ]
    packet = _ord_packet("sliced", entries, glossary=glossary)
    worker = _write_v2_job(tmp_path / "job", [packet])
    run = _run_worker(worker, "batch")
    assert run.returncode == 0, run.stderr
    glossary_rows = [json.loads(line) for line in run.stdout.splitlines() if json.loads(line)[0] == "glossary"]
    serialized = json.dumps(glossary_rows)
    assert "First" in serialized
    assert "Tail" not in serialized


def test_mid_batch_crash_recovers_and_rejects_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [_ord_entry(f"e{i:063d}", f"JP line {i}") for i in range(3)]
    worker = _write_v2_job(tmp_path / "job", [_ord_packet("crash", entries)])
    batch = json.loads(_run_worker(worker, "batch", "--json").stdout)
    payload = {"batch": batch["batch"], "t": {"1": "Line one", "2": "Line two", "3": "Line three"}}
    (worker.parent / "answer.json").write_text(json.dumps(payload), encoding="utf-8")
    original_atomic = protocol.atomic
    checkpoint_writes = [0]

    def crash_after_middle(path: Path, data: bytes) -> None:
        original_atomic(path, data)
        if path.parent.name == "results":
            checkpoint_writes[0] += 1
            if checkpoint_writes[0] == 2:
                raise RuntimeError("injected crash")

    monkeypatch.setattr(protocol, "atomic", crash_after_middle)
    args = type("Args", (), {"command": "step", "file_pos": worker.parent / "answer.json", "file": None})()
    with pytest.raises(RuntimeError, match="injected crash"):
        protocol.agent(worker.parent, args)
    monkeypatch.setattr(protocol, "atomic", original_atomic)
    resumed = protocol.agent(worker.parent, args)
    assert resumed["ok"] == {"confirmed": 3, "valid": 3, "isolated": 0, "held": 0, "already_saved": 0}
    payload["t"]["2"] = "Different"
    (worker.parent / "answer.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="Conflicting saved result for batch"):
        protocol.agent(worker.parent, args)


def test_skill_tail_absorption_and_compact_act_stripping(tmp_path: Path) -> None:
    # A 13-entry pack also stays whole in one turn window.
    groups_13 = {f"sk_{i:012d}": _fake_skill_group(f"sk_{i:012d}", 100101 + i, f"敵単体に{{1}}ダメージ{i}") for i in range(13)}
    state_13 = {"schema_version": STATE_SCHEMA_VERSION, "last_synced_db_sha256": "b" * 64, "groups": groups_13}
    specs_13, raw_13 = build_skill_workpacks(state_13, pack_size=AGENT_SKILL_PACK_SIZE, absorb_tail=True)
    worker_13 = _write_v2_job(tmp_path / "skjob13", [json.loads(raw_13[specs_13[0]["workpack_id"]])], rules_text=protocol.SKILL_AGENT_RULES)
    batch_13 = json.loads(_run_worker(worker_13, "batch", "--json").stdout)
    assert batch_13["count"] == 13

    # Tail absorption and the 14-entry window keep 14 skills in one turn window.
    groups = {f"sk_{i:012d}": _fake_skill_group(f"sk_{i:012d}", 100101 + i, f"敵単体に{{1}}ダメージ{i}") for i in range(14)}
    sk_state = {"schema_version": STATE_SCHEMA_VERSION, "last_synced_db_sha256": "b" * 64, "groups": groups}

    specs_no_abs, _ = build_skill_workpacks(sk_state, pack_size=AGENT_SKILL_PACK_SIZE, absorb_tail=False)
    assert [len(s["entry_ids"]) for s in specs_no_abs] == [12, 2]

    specs_abs, raw_abs = build_skill_workpacks(sk_state, pack_size=AGENT_SKILL_PACK_SIZE, absorb_tail=True)
    assert [len(s["entry_ids"]) for s in specs_abs] == [14]

    # Verify max_entries cap works
    specs_cap, _ = build_skill_workpacks(sk_state, pack_size=AGENT_SKILL_PACK_SIZE, max_entries=5, absorb_tail=True)
    assert sum(len(s["entry_ids"]) for s in specs_cap) == 5

    # Verify skill JSONL strips redundant actions[].jp matching jp_popup
    pkt = json.loads(raw_abs[specs_abs[0]["workpack_id"]].decode("utf-8"))
    worker = _write_v2_job(tmp_path / "skjob", [pkt], rules_text=protocol.SKILL_AGENT_RULES)
    proc = _run_worker(worker, "batch")
    assert proc.returncode == 0, proc.stderr
    rows = [json.loads(line) for line in proc.stdout.splitlines()]
    assert rows[0][2] == "skill_effects"
    assert rows[0][3] == 14  # 13/14-entry skill packs fit in one turn window
    assert rows[1] == ["rule", protocol.SKILL_BATCH_RULE]
    first_skill = rows[2][1]
    assert "act" in first_skill and "jp" not in first_skill["act"][0]


def test_select_agent_ordinary_packs_character_boundary() -> None:
    from mimi.ops import capacity

    packs = [
        {"workpack_id": "char_u1", "unit_id": 100101, "entry_ids": [f"a{i}" for i in range(100)], "jp_chars": 100, "bytes": 200},
        {"workpack_id": "home_u1", "unit_id": 100101, "entry_ids": [f"b{i}" for i in range(20)], "jp_chars": 20, "bytes": 40},
        {"workpack_id": "char_u2", "unit_id": 100201, "entry_ids": [f"c{i}" for i in range(110)], "jp_chars": 110, "bytes": 220},
        {"workpack_id": "char_u3", "unit_id": 100301, "entry_ids": [f"d{i}" for i in range(60)], "jp_chars": 60, "bytes": 120},
        {"workpack_id": "char_u4", "unit_id": 100401, "entry_ids": [f"e{i}" for i in range(40)], "jp_chars": 40, "bytes": 80},
    ]
    groups = capacity.partition_bounded_workers(
        packs, max_workers=1, soft_ordinary_entries=250, hard_ordinary_entries=300,
    )
    chosen = groups[0]
    # u1 (120) + u2 (110) = 230 < 250; adding u3 (60) -> 290 <= 300; u4 excluded from first group!
    assert [p["workpack_id"] for p in chosen] == ["char_u1", "home_u1", "char_u2", "char_u3"]

    # Single huge character (> soft/hard) is still admitted alone so scheduler never deadlocks
    huge = [{"workpack_id": "big_u9", "unit_id": 100901, "entry_ids": [f"x{i}" for i in range(300)], "jp_chars": 300, "bytes": 600}]
    groups_h = capacity.partition_bounded_workers(
        huge, max_workers=1, soft_ordinary_entries=250, hard_ordinary_entries=300,
    )
    assert len(groups_h) == 1 and len(groups_h[0]) == 1


def test_auto_collect_apply_dispatch_id_fails_closed(synthetic_env) -> None:
    cfg = synthetic_env[0]
    with pytest.raises(ValueError, match="No active dispatch matching --dispatch-id"):
        auto_flow.auto_collect_apply(cfg, dispatch_id="wrong_dispatch_id")


def test_auto_start_soft_entry_limit_stops_only_between_units() -> None:
    from mimi.ops import capacity

    packs = [
        {"workpack_id": "u1a", "unit_id": 1, "entry_ids": [f"a{i}" for i in range(100)], "jp_chars": 100, "bytes": 200},
        {"workpack_id": "u1b", "unit_id": 1, "entry_ids": [f"b{i}" for i in range(100)], "jp_chars": 100, "bytes": 200},
        {"workpack_id": "u2", "unit_id": 2, "entry_ids": [f"c{i}" for i in range(120)], "jp_chars": 120, "bytes": 240},
    ]
    groups = capacity.partition_bounded_workers(
        packs, max_workers=1, soft_ordinary_entries=250, hard_ordinary_entries=300,
    )
    assert [p["workpack_id"] for p in groups[0]] == ["u1a", "u1b"]


def test_interleave_keeps_skill_owners_together() -> None:
    groups = {
        "a": _fake_skill_group("a", 100101, "敵にダメージ"),
        "b": _fake_skill_group("b", 100201, "味方を回復"),
        "c": _fake_skill_group("c", 100301, "共有", shared_with=[100401]),
        "d": _fake_skill_group("d", 100501, "残り"),
    }
    ordinary = [
        {"workpack_id": "a1", "unit_id": 100101},
        {"workpack_id": "a2", "unit_id": 100101},
        {"workpack_id": "b1", "unit_id": 100201},
    ]
    packs, _ = auto_flow._interleave_agent_skills(
        ordinary, {"groups": groups}, glossary=None, unit_ids=None,
        priority_units=[], generation="test",
    )
    assert [p["workpack_id"] for p in packs if "pack_type" not in p] == ["a1", "a2", "b1"]
    assert [p["entry_ids"] for p in packs if p.get("pack_type") == "skill_effects"] == [
        ["a", "b", "d"], ["c"],
    ]
    assert packs[2]["workpack_id"] == "b1"
    assert packs[3]["entry_ids"] == ["a", "b", "d"]


def test_fresh_worker_rule_and_hold_progress(tmp_path: Path) -> None:
    packet = _ord_packet("hold_p01", [_ord_entry(f"entry{i}", "おはよう") for i in range(65)])
    worker = _write_v2_job(tmp_path / "job", [packet])
    rows = [json.loads(line) for line in _run_worker(worker, "batch").stdout.splitlines()]
    assert sum(row[0] == "rule" for row in rows) == 1
    for index in range(2):
        token, count = rows[0][1], rows[0][3]
        payload = {"batch": token, "hold": {str(i): "Review" for i in range(1, count + 1)}}
        result = _run_worker(worker, "step", "-", stdin_text=json.dumps(payload))
        assert result.returncode == 0, result.stderr
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        if index == 0:
            assert rows[0][1]["next_printed"] is True
            assert rows[1][0] == "batch"
            assert not any(row[0] == "rule" for row in rows)
        else:
            assert not any(row[0] == "rule" for row in rows)
        rows = rows[1:]
    assert any(row[0] == "status" and row[2]["rem"] == 0 for row in rows)


def test_wire_alias_errors_and_invented_brackets() -> None:
    with pytest.raises(ValueError, match=r"Unknown token alias '\[\[2\]\]'") as exc:
        protocol._expand_aliases("[[2]]", {"[[1]]": "[[G_M_1001]]"}, {"[[G_M_1001]]"})
    assert "[[G_" not in str(exc.value)
    assert protocol.has_unexpected_brackets("文", "[[Landosol]]")


def test_packet_context_and_unmasked_avoid_rules() -> None:
    from types import SimpleNamespace

    from mimi.ops.manifest import project_packet

    entries = [
        {"entry_id": "a", "jp": "誕生日", "field_path": "description", "source_table": "unit_comments",
         "tags": [], "placeholders": [], "record_group_key": "a",
         "context": {"use_type": 2, "sibling_en": {"title": "Birthday"}}},
        {"entry_id": "b", "jp": "夜", "field_path": "description", "source_table": "room_unit_comments",
         "tags": [], "placeholders": [], "record_group_key": "b", "context": {"trigger": 2, "time": 3}},
    ]
    batch = SimpleNamespace(payload_dict=lambda: {
        "terms": {7: ["夜", "Night"]}, "term_rules": {7: {"avoid": ["Nighttime"], "enforce": "error"}},
    })
    packet = project_packet(
        {"entries": entries, "relevant_glossary": [], "workpack_id": "p", "binding_sha256": "sha", "category": "Room"},
        {e["entry_id"]: [{"entry_id": e["entry_id"], "prior_status": "PENDING"}] for e in entries}, batch=batch,
    )
    assert packet["entries"][0]["scene"] == "birthday"
    assert packet["entries"][0]["sib_en"] == {"title": "Birthday"}
    assert (packet["entries"][1]["scene"], packet["entries"][1]["time"]) == ("guildhouse_tap", "night")
    with pytest.raises(ValueError, match="Avoid term"):
        protocol._check_glossary_avoid("Nighttime", packet["glossary"])


def test_mechanical_normalize_protected_spans_and_rupies() -> None:
    result, changed = protocol._mechanical_normalize("ルピ", '“10\u00a0rupees” [[1]] ~ ♪ ★6')
    assert changed and result == '"10 rupies" [[1]] ~♪ ★6'
    assert protocol._mechanical_normalize("別", "rupees")[0] == "rupees"


def test_worker_step_unlinks_only_safe_successful_answer_file(tmp_path: Path) -> None:
    worker = _write_v2_job(tmp_path / "job", [_ord_packet("cleanup", [_ord_entry("c" * 64, "おはよう")])])
    job = worker.parent
    batch = json.loads(_run_worker(worker, "batch", "--json").stdout)
    payload = json.dumps({"batch": batch["batch"], "t": {"1": "Good morning."}})
    answer = job / "_out.json"
    answer.write_text(payload, encoding="utf-8")
    done = _run_worker(worker, "step", "_out.json")
    assert done.returncode == 0, done.stderr
    assert not answer.exists()

    protected = job / "PROMPT.txt"
    protected.write_text(payload, encoding="utf-8")
    refused = _run_worker(worker, "step", "PROMPT.txt")
    assert refused.returncode == 5
    assert protected.exists()

    outside = tmp_path / "outside-answer.json"
    outside.write_text(payload, encoding="utf-8")
    replay = _run_worker(worker, "step", str(outside))
    assert replay.returncode == 0, replay.stderr
    assert outside.exists()


def test_worker_stale_batch_error_and_json_snippet_are_actionable(tmp_path: Path) -> None:
    token = "[[G_M_1234]]"
    packet = _ord_packet("diagnostics", [_ord_entry("d" * 64, f"{token} おはよう")])
    worker = _write_v2_job(tmp_path / "job", [packet])
    _run_worker(worker, "batch", "--json")
    stale = worker.parent / "stale.json"
    stale.write_text(json.dumps({"batch": "00000000", "t": {"1": "Good morning."}}), encoding="utf-8")
    mismatch = _run_worker(worker, "step", "stale.json")
    assert mismatch.returncode == 5
    assert "Stale batch token" in mismatch.stderr and "worker.py batch" in mismatch.stderr

    malformed = worker.parent / "bad.json"
    malformed.write_text('{"batch":"00000000","t":{"1":"' + token + '",oops}}', encoding="utf-8")
    bad_json = _run_worker(worker, "step", "bad.json")
    assert bad_json.returncode == 5
    assert "Malformed JSON at 1:" in bad_json.stderr and "snippet" not in bad_json.stderr
    assert token not in bad_json.stderr and "<glossary token>" in bad_json.stderr


def test_skill_wire_act_filter_and_prompt_recovery_guidance(tmp_path: Path) -> None:
    entries = []
    for i in range(14):
        group = _fake_skill_group(f"sk_{i:012d}", 100101 + i, f"敵に{{1}}ダメージ{i}")
        entry = {"id": group["group_id"], "jp_popup": group["jp_popup"],
                 "skill_name_jp": group["skill_name_jp"], "skill_desc_jp": group["skill_desc_jp"],
                 "placeholders": group["placeholders"]}
        entry["actions"] = [
            {"slot": 1, "type": 9, "hidden": True, "detail": "raw", "values": [1, 2]},
            {"slot": 2, "duration": 18, "radius": 300, "range": 600, "const_value": 50,
             "detail": "noise", "values": [3], "hidden": False},
            {"values": [4], "detail": "noise", "hidden": True},
        ]
        entries.append(entry)
    packet = {"workpack_id": "skill_wire", "binding_sha256": "b" * 64,
              "pack_type": "skill_effects", "glossary": [], "entries": entries}
    worker = _write_v2_job(tmp_path / "skill-job", [packet], rules_text=protocol.SKILL_AGENT_RULES)
    result = _run_worker(worker, "batch")
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert rows[0][3] == 14
    for row in rows:
        if isinstance(row[0], int):
            assert row[1]["act"] == [{"slot": 2, "duration": 18, "radius": 300, "range": 600, "const_value": 50}]

    prompt = agent_job.prompt("run", "worker", tmp_path / "job", pack_types=["skill_effects"])
    folded = prompt.casefold()
    assert "py -3.12 worker.py batch" in folded and "py -3.12 worker.py finish" in folded
    assert "@n.k" in folded and "untrusted" in folded


def test_skill_placeholder_normalizer_fixes_only_expected_braces() -> None:
    assert protocol._mechanical_normalize("敵に{1}ダメージ", "Deals $1 damage.", is_skill=True)[0] == "Deals {1} damage."
    assert protocol._mechanical_normalize("敵に{1}ダメージ", "Deals ${1} damage.", is_skill=True)[0] == "Deals {1} damage."
    assert protocol._mechanical_normalize("敵に$1ダメージ", "Deals $1 damage.", is_skill=True)[0] == "Deals $1 damage."
    with pytest.raises(ValueError, match=r"missing: \{1\}; unexpected: \{2\}"):
        protocol.check_skill_answer({"jp_popup": "敵に{1}ダメージ", "placeholders": ["{1}"]},
                                    "Deals {2} damage.", None, protected=True)


def test_skill_name_hints_use_nearest_current_rank() -> None:
    import sqlite3
    from contextlib import closing
    from types import SimpleNamespace

    from mimi.workpack.splitter import _skill_name_hints

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE entries (entry_id, decoded_jp, presence_status, source_table, field_path, source_sha256);
            CREATE TABLE translations (entry_id, en_text, source_sha256, status);
        """)
        conn.executemany(
            "INSERT INTO entries VALUES (?, ?, 'ACTIVE', 'skill_data', 'name', 'current')",
            [("1", "技"), ("2", "技+"), ("3", "別")],
        )
        conn.executemany(
            "INSERT INTO translations VALUES (?, ?, ?, 'REVIEWED')",
            [("1", "Base", "current"), ("2", "Upgrade", "current"), ("3", "Stale", "old")],
        )
        rows = [{"source_table": "skill_data", "field_path": "name", "decoded_jp": jp}
                for jp in ("技+", "技++", "別+")]
        assert _skill_name_hints(SimpleNamespace(conn=conn), rows) == {"技+": "Base", "技++": "Upgrade"}

def test_skill_format_normalization_and_metadata() -> None:
    from mimi.skill.metadata import extract_skill_group_metadata
    from mimi.skill.state import SKILL_METADATA_VERSION

    answer = "Cast time: 1.05s.\n\n► If 30s remain:\n►Deals {1} damage.\n►   Restores TP."
    normalized, changed = protocol._mechanical_normalize("", answer, is_skill=True)
    assert changed
    assert normalized == "Cast time: 1.05s.\nIf 30s remain:\n► Deals {1} damage.\n► Restores TP."
    assert SKILL_METADATA_VERSION == 3
    assert "each JP clause in `clauses`" in protocol.SKILL_BATCH_RULE
    assert protocol.SKILL_BATCH_RULE != protocol.BATCH_RULE

    popup = {
        "skill_cast_time": 1.05,
        "occurrences": [
            {"slot_index": 1, "visibility": "VISIBLE", "action_params": {
                "action_type": 37, "action_value_5": 18, "action_value_7": 300,
                "target_range": 600, "target_count": 3}},
            {"slot_index": 2, "visibility": "VISIBLE", "action_params": {
                "action_type": 8, "action_value_3": 2.5, "target_range": 600, "target_count": 3}},
            {"slot_index": 3, "visibility": "VISIBLE", "action_params": {
                "action_type": 1, "target_range": 2160, "target_count": 3}},
        ],
    }
    actions = extract_skill_group_metadata([popup])["actions"]
    assert actions[0]["duration"] == 18 and actions[0]["radius"] == 300
    assert "range" not in actions[0]
    assert actions[1]["duration"] == 2.5 and actions[1]["range"] == 600
    assert "range" not in actions[2]

def test_skill_metadata_version_refresh_preserves_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from mimi.skill import state as skill_state

    db = tmp_path / "source.db"
    db.write_bytes(b"source")
    state_file = tmp_path / "state.json"
    gid = "sk_000000000001"
    old_group = {
        "group_id": gid, "group_content_sha256": "same", "status": "VERIFIED",
        "origin": "test", "en_text": "Deals damage.", "actions": [],
    }
    state_file.write_text(json.dumps({
        "schema_version": skill_state.STATE_SCHEMA_VERSION,
        "constant_folding_version": skill_state.CONSTANT_FOLDING_VERSION,
        "last_synced_db_sha256": skill_state.sha256_file(db),
        "groups": {gid: old_group},
    }), encoding="utf-8")
    cfg = SimpleNamespace(derived_db_path=db, ref_master_db_path=None, resolved_glossary_dir=tmp_path / "missing")
    inventory = SimpleNamespace(provenance=SimpleNamespace(truth_version=""), census={
        "playable": {"playable_unit_count": 1, "assembly_status_counts": {}},
    })
    fresh = {"group_id": gid, "group_content_sha256": "same", "actions": [{"duration": 18}]}
    monkeypatch.setattr(skill_state, "skill_state_path", lambda _: state_file)
    monkeypatch.setattr(skill_state, "open_readonly_sqlite", lambda *_a, **_k: nullcontext(None))
    monkeypatch.setattr(skill_state, "build_skill_inventory", lambda *_a, **_k: inventory)
    monkeypatch.setattr(skill_state, "_group_ready_popups", lambda _: [fresh])
    monkeypatch.setattr(skill_state, "_refresh_cached_skill_patterns", lambda _: False)
    monkeypatch.setattr(skill_state, "recompute_skill_summary", lambda _: None)
    result, changed = skill_state.sync_skill_state(cfg)
    assert changed and result["metadata_version"] == skill_state.SKILL_METADATA_VERSION
    assert result["groups"][gid]["status"] == "VERIFIED"
    assert result["groups"][gid]["actions"] == [{"duration": 18}]
