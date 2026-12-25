"""Contract tests for PR 6B skill clause assembly and worker persistence."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from mimi.ops import protocol
from mimi.skill import metadata, state, workflow


def _occ(slot, at=8, jp="効果", **params):
    return {
        "slot_index": slot,
        "action_id": slot,
        "visibility": "VISIBLE",
        "decoded_description": jp,
        "action_params": {"action_type": at, **params},
    }


def _facts(*occurrences):
    return metadata._extract_single_popup_facts({"occurrences": list(occurrences)})


def test_dependency_attribution_and_hidden_guards():
    visible = _occ(1, 8, "ダメージ", action_value_3=7)
    external = _occ(2, 8, "", action_value_3=18)
    external["visibility"] = "HIDDEN_EMPTY_DESC"
    external["depend_action_id"] = 900
    duplicate_a, duplicate_b = _occ(3), _occ(3)
    duplicate_a["visibility"] = duplicate_b["visibility"] = "HIDDEN_EMPTY_DESC"
    duplicate_a["depend_action_id"] = duplicate_b["depend_action_id"] = 3
    duplicate_a["action_params"] = {"action_type": 8, "action_value_3": 18}
    duplicate_b["action_params"] = {"action_type": 8, "action_value_3": 18}
    f = _facts(visible, external, duplicate_a, duplicate_b)
    assert f["diagnostics"]["external_dep_dropped"] == 1
    assert f["diagnostics"]["duplicate_action_id_dep_dropped"] == 2
    assert all("depend_slot" not in a for a in f["actions"])

    hidden = _occ(2, 8, "", action_value_3=18)
    hidden["visibility"] = "HIDDEN_EMPTY_DESC"
    hidden["depend_action_id"] = 1
    hidden["action_params"] = {"action_type": 37, "action_value_5": 18}
    f = _facts(_occ(1, 8, "ダメージ"), hidden)
    assert f["diagnostics"]["hidden_type_mismatch_dropped"] == 1
    assert "duration" not in f["actions"][0]

    h1 = _occ(1, 8, "", action_value_3=18)
    h2 = _occ(2, 8, "", action_value_3=18)
    for h, dep in ((h1, 2), (h2, 1)):
        h["visibility"] = "HIDDEN_EMPTY_DESC"
        h["depend_action_id"] = dep
    f = _facts(h1, h2, _occ(3, 8, "同種", action_value_3=2))
    assert f["diagnostics"]["hidden_cycle_guard"] >= 1

    hidden = _occ(2, 8, "", action_value_3=18)
    hidden["visibility"] = "HIDDEN_EMPTY_DESC"
    hidden["depend_action_id"] = 1
    f = _facts(_occ(1, 8, "効果"), hidden)
    assert f["actions"][0]["duration"] == 18
    assert f["diagnostics"]["hidden_routed"] == 1


@pytest.mark.parametrize("jp,params,expected", [
    ("消費する", {"action_value_3": 18}, None),
    ("効果", {"action_value_3": 18, "action_value_4": -1}, None),
    ("効果", {"action_value_3": 180}, None),
    ("効果", {"action_value_3": 18}, 18),
    ("効果", {"action_value_3": 180}, None),
])
def test_type_35_consumption_and_long_duration(jp, params, expected):
    f = _facts(_occ(1, 35, jp, **params))
    assert f["actions"][0].get("duration") == expected


def test_strict_range_and_slot_union_disputes_and_ordinal_alignment():
    one = _facts(_occ(1, 8, "単体", target_range=600, target_count=1))
    many = _facts(_occ(1, 8, "複数", target_range=600, target_count=2, target_area=3))
    none = _facts(_occ(1, 8, "なし", target_range=600))
    assert "range" not in one["actions"][0]
    assert many["actions"][0]["range"] == 600
    assert "range" not in none["actions"][0]

    missing = metadata.extract_skill_group_metadata([
        {"occurrences": [_occ(1, 8, "A"), _occ(3, 8, "C")]},
        {"occurrences": [_occ(1, 8, "A"), _occ(2, 9, "B"), _occ(3, 8, "C")]},
    ])
    assert "slot2.missing" in missing["omitted_disputed"]
    mismatched = metadata.extract_skill_group_metadata([
        {"occurrences": [_occ(1, 8, "A", action_value_3=18)]},
        {"occurrences": [_occ(1, 37, "A", action_value_5=20)]},
    ])
    assert "slot1.type" in mismatched["omitted_disputed"]
    assert any(d.get("reason") == "action_type_mismatch" for d in mismatched["disputes"])

    shifted = metadata.extract_skill_group_metadata([
        {"occurrences": [_occ(1, 8, "A"), _occ(2, 9, "B")]},
        {"occurrences": [_occ(7, 8, "A"), _occ(8, 9, "B")]},
    ])
    assert [c["idx"] for c in shifted["clauses"]] == [0, 1]


@pytest.mark.parametrize("value,want", [(18, "18"), (18.0, "18"), (18.5, "18.5"), (1.05, "1.05")])
def test_format_skill_number(value, want):
    assert protocol.format_skill_number(value) == want


def test_clause_classification_and_duration_inspection():
    for at in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
        assert protocol.classify_skill_clause_kind("以下の効果が発動する", at) == "header"
    assert protocol.classify_skill_clause_kind("場合", 28) == "header"
    assert protocol.classify_skill_clause_kind("場合、攻撃する", 28) == "effect"
    assert protocol.classify_skill_clause_kind("以上の効果", 1) == "effect"
    for text in ("毎秒回復", "18秒後に発動", "残り時間30秒未満"):
        assert protocol.inspect_jp_duration(text, 18)["status"] == "none"
    assert protocol.inspect_jp_duration("18秒間", 18)["status"] == "matched"
    assert protocol.inspect_jp_duration("{0}秒間", 18)["status"] == "dynamic"
    assert protocol.inspect_jp_duration("20秒間", 18)["status"] == "contradiction"


def test_assembly_tag_order_punctuation_headers_and_idempotency():
    meta = [{"kind": "effect", "jp": "効果", "duration": 18, "radius": 300, "range": 600}]
    result = protocol.assemble_popup_v2(1.05, meta, ["Deal damage."])
    assert result == "Cast time: 1.05s.\n► Deal damage (18s, 300 radius, 600 range)."
    assert protocol.assemble_popup_v2(1.05, meta, ["Deal damage (18s, 300 radius, 600 range)."] ) == result
    assert protocol.assemble_popup_v2(None, [{"kind": "header", "jp": "条件"}], ["When active."]) == "When active:"
    assert protocol.assemble_popup_v2(None, [{"kind": "effect", "jp": "20秒間", "duration": 18}], ["Damage."]) == "► Damage."
    assert protocol.sanitize_prior_en("Cast time: 1s.\n► Heal (18s, 300 radius) for 2s.") == "Heal."


def test_clauses_v2_projection_is_lean():
    item, _ = workflow.project_skill_item({
        "group_id": "g", "owner_units": [1], "unit_names": {"1": "Unit"}, "jp_popup": "JP",
        "group_content_sha256": "abc",
        "clauses": [{"kind": "header", "jp": "Header"}, {"kind": "effect", "jp": "Effect"}],
        "actions": [{"duration": 18}], "cast_time": 1, "omitted_disputed": [2],
    })
    assert item["clauses"] == ["Header", "Effect"] and item["hdr"] == [1]
    assert not ({"cast", "act", "desc", "omitted_disputed", "actions", "cast_time"} & item.keys())


def test_standalone_protocol_has_no_mimi_imports(tmp_path):
    target = tmp_path / "protocol.py"
    shutil.copyfile(protocol.__file__, target)
    proc = subprocess.run([
        sys.executable,
        "-I",
        "-c",
        f"import sys; sys.path.insert(0, {str(tmp_path)!r}); import protocol; print(protocol.format_skill_number(18.0))",
    ], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "18"


def test_clause_reply_markers_holds_flat_rejection_and_placeholders():
    block = "@batch deadbeef\n@1.1\nDeal {1}.\n@1.2\nHeal.\n@hold 2\nNeeds review\n@end\n"
    parsed = protocol._parse_block_payload(block)
    assert parsed["c"] == {"1": {"1": "Deal {1}.", "2": "Heal."}}
    assert parsed["hold"] == {"2": "Needs review"}
    with pytest.raises(ValueError, match="Cannot mix"):
        protocol._parse_block_payload("@batch deadbeef\n@1\nWhole\n@1.1\nPart\n@end\n")
    with pytest.raises(ValueError, match="Clause-level"):
        protocol._parse_block_payload("@batch deadbeef\n@hold 1.2\nreason\n@end\n")

    eid = "skill-1"
    packet = {
        "compile_meta": {eid: {"assembly_mode": "clause_v1", "cast_time": None, "clauses": [
            {"jp": "敵に{1}ダメージ", "kind": "effect", "placeholders": ["{1}"]},
            {"jp": "回復", "kind": "effect", "placeholders": []},
        ]}},
        "glossary": [],
    }
    slots = [({}, packet, {"jp_popup": "敵に{1}ダメージ。回復"}, eid)]
    merged, clause_en, errors = protocol._merge_skill_clause_replies(
        {}, {"1": {"1": "Deal {1} damage.", "2": "Heal."}}, {}, slots, "skill_effects", is_block_format=True,
    )
    assert not errors and clause_en[1] == ["Deal {1} damage.", "Heal."]
    assert merged["1"].startswith("► Deal {1} damage.")
    _merged, _answers, errors = protocol._merge_skill_clause_replies(
        {}, {"1": {"1": "Deal damage.", "2": "Heal."}}, {}, slots, "skill_effects", is_block_format=True,
    )
    assert any("Clause placeholders mismatch" in err for err in errors)
    with pytest.raises(ValueError, match="Cannot mix"):
        protocol._merge_skill_clause_replies(
            {"1": "Whole popup."}, {"1": {"1": "A", "2": "B"}}, {}, slots, "skill_effects", is_block_format=True,
        )


def test_live_worker_clause_persistence_and_commit(tmp_path):
    from mimi.ops import agent_job, collector

    gid = "sk_live_clause_01"
    packet = {
        "workpack_id": "wp_live_clause", "binding_sha256": "b" * 64,
        "pack_type": "skill_effects", "glossary": [],
        "entries": [{
            "id": gid, "jp_popup": "敵に{1}ダメージ。回復する。", "placeholders": ["{1}"],
            "clauses": ["敵に{1}ダメージ", "回復する"], "hdr": [],
        }],
    }
    packet["entries"].append({
        "id": "sk_live_clause_02", "jp_popup": "味方を回復する。", "placeholders": [],
        "clauses": ["味方を回復する"], "hdr": [],
    })
    packet["compile_meta"] = {
        gid: {"assembly_mode": "clause_v1", "cast_time": None, "capture_count": 1, "clauses": [
            {"kind": "effect", "jp": "敵に{1}ダメージ", "placeholders": ["{1}"]},
            {"kind": "effect", "jp": "回復する", "placeholders": []},
        ]},
        "sk_live_clause_02": {"assembly_mode": "clause_v1", "cast_time": None, "capture_count": 0, "clauses": [
            {"kind": "effect", "jp": "味方を回復する", "placeholders": []},
        ]},
    }
    source = tmp_path / "source"
    (source / "packs").mkdir(parents=True)
    worker_bytes = Path(protocol.__file__).read_bytes()
    (source / "helper.py").write_bytes(worker_bytes)
    (source / "worker.py").write_bytes(worker_bytes)
    rules = protocol.SKILL_AGENT_RULES.encode("utf-8")
    (source / "README_WORKER.md").write_bytes(rules)
    raw_packet = protocol.encode(packet)
    (source / "packs" / "wp_live_clause.workpack.json").write_bytes(raw_packet)
    assignment = {
        "version": protocol.VERSION, "run_id": "run_live", "worker_id": "w01",
        "assignment_id": "a_live", "profile": "v2", "rules_path": "README_WORKER.md",
        "rules_sha256": protocol.digest(rules),
        "return": {"version": protocol.VERSION, "run_id": "run_live", "worker_id": "w01", "assignment_id": "a_live"},
        "packs": [{"workpack_id": packet["workpack_id"], "binding_sha256": packet["binding_sha256"],
                    "category": "Skill", "entry_ids": [gid, "sk_live_clause_02"], "jp_chars": 30, "bytes": len(raw_packet),
                    "packet_sha256": protocol.digest(raw_packet), "input_path": "packs/wp_live_clause.workpack.json",
                    "output_path": "responses/wp_live_clause.response.json", "pack_type": "skill_effects"}],
    }
    (source / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))
    job = json.loads((source / "ASSIGNMENT.json").read_text(encoding="utf-8"))
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    delivery = [(source, job, [packet])]
    agent_job.publish(tmp_path, delivery, jobs_dir=jobs, project_root=tmp_path)
    worker = jobs / "w01" / "worker.py"
    batch = subprocess.run([sys.executable, str(worker), "batch", "--json"], cwd=worker.parent,
                           capture_output=True, text=True, encoding="utf-8")
    assert batch.returncode == 0, batch.stderr
    batch_info = json.loads(batch.stdout)
    out = worker.parent / "_out.txt"
    out.write_text(f"@batch {batch_info['batch']}\n@1.1\nDeal {{1}} damage.\n@1.2\nRestore HP.\n@hold 2\nNeeds review\n@end\n", encoding="utf-8")
    stepped = subprocess.run([sys.executable, str(worker), "step", "_out.txt"], cwd=worker.parent,
                             capture_output=True, text=True, encoding="utf-8")
    assert stepped.returncode == 0, stepped.stderr
    assert not out.exists()
    saved = next(json.loads(path.read_text(encoding="utf-8")) for path in (worker.parent / "results").glob("*.json")
                 if json.loads(path.read_text(encoding="utf-8")).get("entry_id") == gid)
    assert saved["clause_en"] == ["Deal {1} damage.", "Restore HP."]

    candidates, summary, partials = agent_job.observe(tmp_path, delivery, jobs_dir=jobs, include_partial=True)
    reply = partials[packet["workpack_id"]]["reply"]
    assert reply["translations"][0]["clause_en"] == saved["clause_en"]
    collected, _progress, _archives, _ignored, _diagnostics, collected_partials = collector.observe(
        SimpleNamespace(), tmp_path, {"run_id": "run_live", "mode": "agent"}, {"status": "ACTIVE", "published": True},
        delivery, include_partial=True,
    )
    assert collected_partials[packet["workpack_id"]]["reply"] == reply
    skill_state = {"groups": {gid: {
        "group_id": gid, "status": "PENDING", "removed": False, "jp_popup": packet["entries"][0]["jp_popup"],
        "cast_time": None, "capture_count": 1, "clauses": packet["compile_meta"][gid]["clauses"],
        "compile_patterns": [{"form": "base", "literals": ["敵に", "ダメージ"], "groups": [1]}],
    }}}
    answer = reply["translations"][0]
    import mimi.skill.workflow as skill_workflow
    state_path = tmp_path / "state.json"
    result = skill_workflow.commit_skill_answers(
        state_path=state_path, skill_state=skill_state, answers={gid: answer["en"]},
        clause_answers={gid: answer["clause_en"]},
    )
    assert result["verified"] == [gid] and summary["w01"]["held"], result
    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["groups"][gid]["clause_en"] == answer["clause_en"]


def test_clause_balance_patch_refresh_reassembles_and_fails_closed(tmp_path, monkeypatch):
    db = tmp_path / "source.db"
    db.write_bytes(b"isolated source")
    state_file = tmp_path / "state.json"
    gid = "sk_balance_patch"
    old = {
        "group_id": gid, "status": "VERIFIED", "origin": "smoke", "en_text": "► Deal {1} damage.",
        "assembly_mode": "clause_v1", "assembly_version": state.SKILL_ASSEMBLY_VERSION,
        "clause_en": ["Deal {1} damage."], "capture_count": 1,
        "compile_patterns": [{"form": "base", "literals": ["敵に", "ダメージ"], "groups": [1]}],
        "jp_text_sha256": "same-jp", "facts_sha256": "old-facts", "group_content_sha256": "old-content",
        "compiled_rules": [],
    }
    state_file.write_text(json.dumps({
        "schema_version": state.STATE_SCHEMA_VERSION,
        "constant_folding_version": state.CONSTANT_FOLDING_VERSION,
        "metadata_version": state.SKILL_METADATA_VERSION,
        "assembly_version": state.SKILL_ASSEMBLY_VERSION,
        "last_synced_db_sha256": state.sha256_file(db),
        "groups": {gid: old},
    }), encoding="utf-8")
    fresh = {
        "group_id": gid, "jp_text_sha256": "same-jp", "facts_sha256": "new-facts",
        "group_content_sha256": "new-content", "cast_time": None,
        "clauses": [{"kind": "effect", "jp": "敵に{1}ダメージ", "duration": 18, "placeholders": ["{1}"]}],
        "capture_count": 1,
        "compile_patterns": [{"form": "base", "literals": ["敵に", "ダメージ"], "groups": [1]}],
    }
    cfg = SimpleNamespace(derived_db_path=db, ref_master_db_path=None, resolved_glossary_dir=tmp_path / "missing")
    inventory = SimpleNamespace(provenance=SimpleNamespace(truth_version="t"), census={
        "playable": {"playable_unit_count": 1, "assembly_status_counts": {}},
    })
    calls = []
    monkeypatch.setattr(state, "skill_state_path", lambda _: state_file)
    monkeypatch.setattr(state, "open_readonly_sqlite", lambda *_a, **_k: nullcontext(None))
    monkeypatch.setattr(state, "build_skill_inventory", lambda *_a, **_k: inventory)
    monkeypatch.setattr(state, "_group_ready_popups", lambda _: [fresh])
    monkeypatch.setattr(state, "_refresh_cached_skill_patterns", lambda _: False)
    monkeypatch.setattr(state, "recompute_skill_summary", lambda _: None)
    monkeypatch.setattr(workflow, "_check_global_skill_collisions", lambda *_a, **_k: [])
    def _compile(_group, en):
        text = "sample"
        return {"compiled_rules": [en], "cases": [{
            "id": gid, "python_ok": True, "groups": [], "text": text, "expected": text,
        }]}
    original_run_batch = state.dotnet.run_batch
    monkeypatch.setattr(state.dotnet, "run_batch", lambda cases, **kw: (
        calls.append(cases) or original_run_batch(cases, **kw)
    ))
    result, changed = state.sync_skill_state(cfg, force=True)
    assert changed and len(calls) == 1
    assert result["groups"][gid]["status"] == "VERIFIED"
    assert result["groups"][gid]["en_text"] == "► Deal {1} damage (18s)."
    assert result["groups"][gid]["clause_en"] == ["Deal {1} damage."]

    fresh["facts_sha256"] = "third-facts"
    monkeypatch.setattr(workflow, "compile_group_en_from_state_record", lambda *_a: (_ for _ in ()).throw(ValueError("bad")))
    result, _changed = state.sync_skill_state(cfg, force=True)
    assert result["groups"][gid]["status"] == "STALE"
