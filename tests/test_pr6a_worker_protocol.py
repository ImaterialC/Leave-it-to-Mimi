"""PR 6A regression coverage for worker protocol and skill-state audit."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mimi.glossary.auto_swap import compute_safe_swap_avoids
from mimi.ops import agent_job, auto_flow, protocol
from mimi.skill.state import audit_skill_state, reset_bad_skill_groups


def _entry(eid: str, jp: str, **extra: Any) -> dict[str, Any]:
    return {"entry_id": eid, "jp": jp, "field_path": "description", "source_table": "unit_comments",
            "placeholders": [], "tags": [], **extra}

def _packet(pid: str, entries: list[dict[str, Any]], glossary: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"workpack_id": pid, "binding_sha256": protocol.digest(pid.encode()), "category": "General",
            "glossary": glossary or [], "entries": entries}

def _job(root: Path, packet: dict[str, Any]) -> Path:
    root.mkdir(parents=True)
    (root / "packs").mkdir()
    worker = root / "worker.py"
    worker.write_bytes(Path(protocol.__file__).read_bytes())
    raw = protocol.encode(packet)
    rel = f"packs/{packet['workpack_id']}.workpack.json"
    (root / rel).write_bytes(raw)
    rules = protocol.MIXED_AGENT_RULES.encode()
    (root / "README_WORKER.md").write_bytes(rules)
    spec = {"workpack_id": packet["workpack_id"], "binding_sha256": packet["binding_sha256"],
            "category": packet["category"], "entry_ids": [e["entry_id"] for e in packet["entries"]],
            "jp_chars": sum(len(e["jp"]) for e in packet["entries"]), "bytes": len(raw),
            "packet_sha256": protocol.digest(raw), "input_path": rel,
            "output_path": f"responses/{packet['workpack_id']}.response.json"}
    assignment = {"version": 1, "run_id": "pr6a", "worker_id": "w01", "assignment_id": "a1",
                  "profile": "v2", "rules_path": "README_WORKER.md", "rules_sha256": protocol.digest(rules),
                  "return": {"version": 1, "run_id": "pr6a", "worker_id": "w01", "assignment_id": "a1"},
                  "packs": [spec]}
    (root / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))
    return worker

def _run(worker: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(worker), *args], cwd=worker.parent, capture_output=True,
                          text=True, encoding="utf-8")

def test_glossary_auto_swap_classifier_and_wire_projection() -> None:
    base = {"id": 1, "status": "active", "category": "proper_noun", "enforce": "error",
            "en": "Gio Gehenna", "avoid": ["Gio", "Clear", "Tear", "Canon", "Yuuki", "Knight-san", "Gio-Gehenna"]}
    collisions = [{"id": 2, "status": "active", "en": "Yuuki", "avoid": []},
                  {"id": 3, "status": "active", "en": "Other", "avoid": ["shared"]},
                  {"id": 4, "status": "active", "en": "Another", "avoid": ["shared", "Knight-san"]}]
    safe = compute_safe_swap_avoids(base, [base, *collisions])
    assert safe == [{"bad": "Gio-Gehenna", "case_sensitive": False}]
    warning = {"id": 10, "category": "proper_noun", "enforce": "warning", "en": "Alces Atelier",
               "avoid": ["Alces"]}
    assert compute_safe_swap_avoids(warning, [warning]) == [{"bad": "Alces", "case_sensitive": True}]
    for blocked in (
        {**base, "subtype": "protagonist_nickname"},
        {**base, "subtype": "kinship"},
        {**base, "category": "variant"},
        {**base, "plural_en": "Gios"},
        {**base, "avoid": ["abc"]},
    ):
        assert compute_safe_swap_avoids(blocked, [blocked]) == []
    case_only = {**base, "en": "YUUKI", "avoid": ["Yuuki"]}
    assert compute_safe_swap_avoids(case_only, [case_only]) == [{"bad": "Yuuki", "case_sensitive": True}]
    term = {"jp": "ジオ", "en": "Gio Gehenna", "matched_surfaces": ["ジオ"],
            "swap_avoids": [{"bad": "Gio"}]}
    assert protocol._apply_glossary_auto_swap("ジオ", "Gio says hi", [term]) == "Gio Gehenna says hi"
    assert protocol._apply_glossary_auto_swap("別人", "Gio says hi", [term]) == "Gio says hi"
    assert protocol._apply_glossary_auto_swap("ジオ", "Gio [[1]] {1} <color=#fff>", [term]) == "Gio Gehenna [[1]] {1} <color=#fff>"
    cascading = [term, {"jp": "ジオ", "en": "Gio", "swap_avoids": [{"bad": "Gio Gehenna"}]}]
    assert protocol._apply_glossary_auto_swap("ジオ", "Gio", cascading) == "Gio Gehenna"
    sensitive = {"jp": "ユウキ", "en": "Yuuki", "swap_avoids": [{"bad": "Yuki", "case_sensitive": True}]}
    assert protocol._apply_glossary_auto_swap("ユウキ", "Yuki yuki", [sensitive]) == "Yuuki yuki"
    assert protocol._apply_glossary_auto_swap("ユウキ", "Yuki", [{**sensitive, "en": "ユウキ"}]) == "Yuki"
    gated = [{"jp": "ジオ", "en": "Gio Gehenna", "matched_surfaces": ["ジオ"], "swap_avoids": [{"bad": "Gio"}]}]
    assert protocol._apply_glossary_auto_swap("別人", "Gio", gated) == "Gio"
    assert protocol._apply_glossary_auto_swap(
        "ジオ", "Gio", [{**term, "subtype": "protagonist_nickname"}], context="dialogue"
    ) == "Gio"
    assert protocol._apply_glossary_auto_swap(
        "ジオ", "Gio", [{**term, "subtype": "kinship"}], context="dialogue"
    ) == "Gio"
    assert protocol._compact_glossary_tuple({"jp": "ジオ", "en": "Gio Gehenna", "avoid": ["Gio", "bad"],
                                              "swap_avoids": [{"bad": "Gio"}]})[2] == ["bad"]

def test_scoped_mechanical_normalizer_and_sibling_card_dedup() -> None:
    norm = protocol._mechanical_normalize
    assert norm("朝_昼", "Morning_Day", field_path="bg_name")[0] == "Morning - Day"
    assert norm("朝", "Morning_Day", field_path="description")[0] == "Morning_Day"
    assert norm("能力", "Boosts self's P.ATK; Self's DEF", is_skill=True)[0] == "Boosts own P.ATK; Own DEF"
    assert norm("能力", "within 180 range of self's P.ATK", is_skill=True)[0] == "within 180 range of self's P.ATK"
    assert norm("台詞", "Boosts self's P.ATK")[0] == "Boosts self's P.ATK"
    assert norm("能力", "Lasts 2 seconds; cast 1.5 secs", is_skill=True)[0] == "Lasts 2s; cast 1.5s"
    assert norm("能力", "Cast time: 1.2s\n\n► Deals damage", is_skill=True)[0] == "Cast time: 1.2s.\n► Deals damage"
    assert norm("能力", "[[3]]・∞・Glitter＋２５％ <color=#fff>・")[0] == "[[3]]·∞·Glitter+25% <color=#fff>·"
    row = protocol._compact_ordinary_row(
        1, {"entry_id": "x", "jp": "jp", "sib_en": {"100101": "A", "100102": "B"}},
        {"card": "A"}, [], []
    )
    assert "sib_en" not in row

def test_block_reply_fail_closed_and_bom_json(tmp_path: Path) -> None:
    packet = _packet("p1", [_entry("e1", "こんにちは", strip_rhs_newlines=True), _entry("e2", "またね")])
    worker = _job(tmp_path / "job", packet)
    batch = _run(worker, "batch")
    assert batch.returncode == 0, batch.stderr
    token = json.loads(batch.stdout.splitlines()[0])[1]
    out = tmp_path / "job" / "_out.txt"
    out.write_bytes(("\ufeff@batch " + token + "\r\n@1\r\nFirst line\r\n\r\nSecond line\r\n@@literal\r\n@hold 2\r\nNeed review\r\n@end\r\n").encode("utf-8"))
    step = _run(worker, "step", "_out.txt")
    assert step.returncode == 0, step.stderr
    assert not out.exists()
    saved = tmp_path / "job" / "results" / protocol.checkpoint_name_for("p1", "e1")
    assert saved.is_file()
    record = json.loads(saved.read_text(encoding="utf-8"))
    assert "First line\n\nSecond line\n@literal" in record["en"]
    invalid = [f"@batch {token}\n@1\na\n@1\nb\n@end", f"@batch {token}\n@1\na\n@end\nstray",
               f"@batch {token}\n@1\na\n@single\n@end"]
    for payload in invalid:
        with pytest.raises(ValueError):
            protocol._parse_block_payload(payload)
    json_job = tmp_path / "json-job"
    json_worker = _job(json_job, _packet("pj", [_entry("ej", "おはよう")]))
    json_batch = _run(json_worker, "batch")
    json_token = json.loads(json_batch.stdout.splitlines()[0])[1]
    json_out = json_job / "_out.json"
    json_out.write_bytes(("\ufeff" + json.dumps({"batch": json_token, "t": {"1": "Good morning"}}, ensure_ascii=False)).encode())
    json_step = _run(json_worker, "step", "_out.json")
    assert json_step.returncode == 0, json_step.stderr

def test_token_diagnostics_gender_tags_and_wire_advisory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="expected ONLY"):
        protocol._check_v4_tokens({"jp": "[[G_M_1001]]"}, "[[G_F_1002]]")
    with pytest.raises(ValueError, match="source has NO tokens"):
        protocol._expand_aliases("[[1]]", {"[[1]]": "[[G_M_1001]]"}, {"[[G_M_1002]]"}, jp="[[G_M_1002]]")
    sections = [(None, {"tokens": {}}, [{"jp": "[[G_M_1001]] [[G_F_1002]] [[G_PL_1003]] [[G_IT_1004]] [[G_U_1005]]"}])]
    _, _, legend = protocol._build_window_aliases(sections, "ordinary")
    assert all(tag in str(legend) for tag in ("(M)", "(F)", "(PL)", "(IT)"))
    assert "(U)" not in str(legend)
    with pytest.raises(ValueError, match=r"expected: \{1\}"):
        protocol.check_skill_answer({"jp_popup": "攻撃"}, "Deals damage.", {"capture_count": 1}, protected=True)
    assert protocol.AGENT_WIRE_ADVISORY_BYTES == 200_000

def test_protected_agents_and_bounded_jobs(tmp_path: Path) -> None:
    source = tmp_path / "source"
    worker = _job(source, _packet("p1", [_entry("e1", "こんにちは")]))
    (source / "helper.py").write_bytes(worker.read_bytes())
    agents = agent_job.agents_md("r1", "w01", job_dir=tmp_path / "jobs" / "w01").encode()
    (source / "AGENTS.md").write_bytes(agents)
    packed = _packet("p1", [_entry("e1", "こんにちは")])
    raw_packet = (source / "packs/p1.workpack.json").read_bytes()
    job = {"version": 1, "run_id": "r1", "worker_id": "w01", "assignment_id": "a1",
           "rules_path": "README_WORKER.md",
           "rules_sha256": protocol.digest((source / "README_WORKER.md").read_bytes()),
           "packs": [{"workpack_id": "p1", "binding_sha256": packed["binding_sha256"],
                      "entry_ids": ["e1"], "input_path": "packs/p1.workpack.json",
                      "packet_sha256": protocol.digest(raw_packet)}]}
    assignment = [(source, job, [_packet("p1", [_entry("e1", "こんにちは")])])]
    jobs = tmp_path / "jobs"
    agent_job.publish(tmp_path, assignment, jobs_dir=jobs)
    target = jobs / "w01" / "AGENTS.md"
    assert target.is_file() and protocol.digest(target.read_bytes()) == protocol.digest(agents)
    target.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        agent_job.observe(tmp_path, assignment, jobs_dir=jobs)
    agent_job.observe(tmp_path, assignment, jobs_dir=jobs, reconcile_missing=True)
    assert target.is_file()
    target.write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError):
        agent_job.observe(tmp_path, assignment, jobs_dir=jobs, reconcile_missing=True)
    packs = [
        {"workpack_id": "p1", "unit_id": 1, "entry_ids": ["e1"], "jp_chars": 6, "bytes": 10},
        {"workpack_id": "p2", "unit_id": 2, "entry_ids": ["e2"], "jp_chars": 2, "bytes": 2},
    ]
    from mimi.ops import capacity
    assert len(capacity.partition_bounded_workers(packs, max_workers=1, max_jp_chars=3)[0]) == 1
    state = {"groups": {str(i): {"status": "PENDING", "owner_units": [i], "primary_unit_id": i, "skill_ids": [i]} for i in range(4)}}
    assert len(auto_flow._select_bounded_skill_state(state, unit_ids=None, chosen_ord_units=[], priority_units=[], max_groups=2)["groups"]) == 2

def test_skill_state_audit_and_reset_idempotency(tmp_path: Path) -> None:
    def group(text: str, actions: list[dict[str, Any]]) -> dict[str, Any]:
        return {"status": "VERIFIED", "en_text": text, "actions": actions}
    state = {"groups": {
        "enum": group("Deals damage in (AoE 2).", [{"duration": 18}]),
        "div10": group("Deals damage for 1.8s. Cast time: 1.0s.", [{"duration": 18}]),
        "sus": group("Lasts for a time", [{"duration": 18}]),
        "unknown": group("Deals damage.", []),
        "clean": group("Deals damage for 18s and 180s.", [{"duration": 18}, {"duration": 180}]),
    }}
    audit = audit_skill_state(state)
    assert audit["counts"]["CONFIRMED_BAD"] == 2
    assert audit["counts"]["SUSPECTED"] == 1
    assert audit["counts"]["UNVERIFIABLE"] == 1
    assert audit["counts"]["CLEAN"] == 1
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    reset = reset_bad_skill_groups(path, state)
    assert reset["reset_count"] == 2 and Path(reset["backup_path"]).is_file()
    for gid in ("enum", "div10"):
        assert state["groups"][gid]["status"] == "STALE"
    second = reset_bad_skill_groups(path, state)
    assert second["reset_count"] == 0 and second["backup_path"] is None
