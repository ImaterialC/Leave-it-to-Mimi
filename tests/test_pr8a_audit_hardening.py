"""Regression coverage for PR 8A's import, glossary and skill guards."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing, nullcontext
from types import SimpleNamespace

import pytest

from mimi.db.store import WorkspaceStore
from mimi.extract.global_masterdb import import_global_masterdb
from mimi.glossary.catalog import GlossaryV4Error
from mimi.glossary.staged import load_active_glossary, stage_and_activate_glossary
from mimi.glossary.units import _open_readonly_db, load_or_build_resolved_snapshot
from mimi.ops import protocol
from mimi.skill import compiler, metadata, state, workflow
from test_glossary_v4_core import make_minimal_v4_glossary
from test_pr5a_bossdesc_formatter import _insert_entry, _make_glossary, _seed_snapshot, _sha
from test_skill_constant_folding import _make_inv, _make_popup


def test_glossary_cache_tampering_and_wal(tmp_path):
    root = make_minimal_v4_glossary(tmp_path)
    db = tmp_path / "derived.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(
            "CREATE TABLE unit_data(unit_id INTEGER PRIMARY KEY, unit_name TEXT, kana TEXT);"
            "CREATE TABLE unit_profile(unit_id INTEGER PRIMARY KEY, voice TEXT);"
            "CREATE TABLE unit_comments(id INTEGER PRIMARY KEY, description TEXT, target_unit_id INTEGER,"
            " unit_id INTEGER, use_type INTEGER, voice_id INTEGER);"
            "CREATE TABLE room_unit_comments(unit_id INTEGER, trigger INTEGER, voice_id INTEGER,"
            " time INTEGER, description TEXT, face_id INTEGER, id INTEGER);"
            "CREATE TABLE unit_skill_data(unit_id INTEGER PRIMARY KEY, union_burst INTEGER, main_skill_1 INTEGER);"
            "CREATE TABLE skill_data(skill_id INTEGER PRIMARY KEY, description TEXT, name TEXT);"
        )
        conn.execute("INSERT INTO unit_data VALUES (103601, 'キョウカ', 'きょうか')")
        conn.commit()
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    kwargs = dict(cache_dir=tmp_path / "cache", glossary_sha256="a" * 64, db_sha256=digest)
    original = load_or_build_resolved_snapshot(db, root, **kwargs)
    cache = next(kwargs["cache_dir"].glob("resolved_units_*.json"))
    for field in original.to_raw_dict():
        payload = original.to_cache_dict()
        value = payload[field]
        if isinstance(value, dict):
            value = {**value, "tampered": 123}
        else:
            value = [*value, 123 if field == "missing_guidance" else "tampered"]
        payload[field] = value
        cache.write_text(json.dumps(payload), encoding="utf-8")
        rebuilt = load_or_build_resolved_snapshot(db, root, **kwargs)
        assert rebuilt.to_raw_dict() == original.to_raw_dict(), field
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        conn.execute("CREATE TABLE pending_write(x)")
        conn.commit()
        for operation in (lambda: _open_readonly_db(db), lambda: load_or_build_resolved_snapshot(db, root, **kwargs)):
            with pytest.raises(GlossaryV4Error) as exc:
                operation()
            assert exc.value.code == "active_sidecars"


def test_glossary_revision_repair_and_pins(tmp_path, monkeypatch):
    from mimi.glossary import staged

    monkeypatch.setattr(staged, "detect_git_revision", lambda _: "a" * 40)
    root = make_minimal_v4_glossary(tmp_path)
    cache = tmp_path / "cache"
    active = stage_and_activate_glossary(root, cache_dir=cache)
    (active.active_dir / "characters.json").write_text("{}", encoding="utf-8")
    repaired = stage_and_activate_glossary(root, cache_dir=cache)
    assert repaired.tree_sha256 == active.tree_sha256
    assert load_active_glossary(source_dir=root, cache_dir=cache, allow_stage=False).tree_sha256 == active.tree_sha256
    for allow_stage in (True, False):
        with pytest.raises(GlossaryV4Error) as exc:
            load_active_glossary(source_dir=root, cache_dir=cache, allow_stage=allow_stage, pinned_revision="wrong")
        assert exc.value.code == "pinned_revision_mismatch"


@pytest.mark.parametrize("case", ["drift", "quality", "popup", "ellipsis", "excluded"])
def test_global_shared_key_rejections_and_stale_cleanup(tmp_path, case):
    jp = "攻撃\n開始" if case == "popup" else "攻撃…………" if case == "ellipsis" else "攻撃開始"
    clean_jp = "攻撃開始" if case == "ellipsis" else jp
    en_db = tmp_path / "en.db"
    ref_db = tmp_path / "ref.db"
    schema = tmp_path / "schema.json"
    tables = {"plain": ["text"], "srt_action": ["talk_text"]}
    schema.write_text(json.dumps({"tables": {
        table: {"pk_columns": ["id"], "fields": {field: {} for field in fields}}
        for table, fields in tables.items()
    }}), encoding="utf-8")
    for path, values in (
        (en_db, ("Attack starts", "???" if case == "quality" else "Old attack" if case == "drift" else None)),
        (ref_db, (clean_jp, "別の意味" if case == "drift" else jp)),
    ):
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE plain(id INTEGER PRIMARY KEY, text TEXT)")
            conn.execute("CREATE TABLE srt_action(id INTEGER PRIMARY KEY, talk_text TEXT)")
            conn.execute("INSERT INTO plain VALUES (1, ?)", (values[0],))
            conn.execute("INSERT INTO srt_action VALUES (2, ?)", (values[1],))
            conn.commit()
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        _seed_snapshot(store)
        _insert_entry(store, "clean", "plain", "text", clean_jp, record_key="id=1", ksha="a" * 64)
        for eid in ("stale", "approved", "human"):
            _insert_entry(store, eid, "srt_action", "talk_text", jp,
                          record_key="id=2", ksha="a" * 64)
            store.upsert_translation(
                entry_id=eid, source_sha256=_sha(jp), en_text="Old text",
                status="APPROVED" if eid == "approved" else "REVIEWED",
                origin="worker_agent" if eid == "human" else "global_masterdb",
                origin_ref="old", validation={}, now_iso="now",
            )
        store.conn.commit()
        result = import_global_masterdb(
            store=store, en_db_path=en_db, jp_ref_db_path=ref_db, schema_path=schema,
            glossary=_make_glossary(tmp_path), propagate_shared_keys=True, skip_semantic_drift=True,
            exclude_fields=("srt_action.talk_text",) if case == "excluded" else (),
        )
        rows = {r["entry_id"]: (r["status"], r["origin"], r["en_text"])
                for r in store.conn.execute("SELECT * FROM translations")}
        assert rows["approved"] == ("APPROVED", "global_masterdb", "Old text")
        assert rows["human"] == ("REVIEWED", "worker_agent", "Old text")
        assert "stale" not in rows
        if case in ("drift", "quality", "excluded"):
            assert result.reverted_stale_global == 1


@pytest.mark.parametrize("jp,area,atype,parent,expected", [
    ("敵単体の防御力を{0}ダウン", 1, 10, "single", False),
    ("敵単体の被クリダメを{0}％アップ", 1, 10, "single", False),
    ("味方全体の物理防御力を{0}アップ", 3, 10, None, False),
    ("味方全体の魔法防御力を{0}アップ", 3, 10, None, False),
    ("自分を攻撃した敵にネバネバを１つ付与する", 1, 35, None, False),
    ("範囲内の敵にダメージ", 1, 1, None, True),
    ("効果を付与する", 1, 10, "header", True),
])
def test_range_semantics(jp, area, atype, parent, expected):
    occurrences = []
    if parent:
        occurrences.append({"slot_index": 1, "action_id": 1, "visibility": "VISIBLE",
                            "decoded_description": "条件の場合" if parent == "header" else "敵単体にダメージ",
                            "action_params": {"action_type": 23 if parent == "header" else 0, "target_count": 1}})
    occurrences.append({"slot_index": 2, "action_id": 2, "depend_action_id": 1 if parent else 0,
                        "visibility": "VISIBLE", "decoded_description": jp,
                        "action_params": {"action_type": atype, "target_area": area,
                                          "target_count": 99, "target_range": 480}})
    facts = metadata._extract_single_popup_facts({"occurrences": occurrences})
    assert ("range" in facts["actions"][-1]) is expected


def test_number_format_and_protocol_metrics():
    for value in (123456.5, 1000000.5):
        assert metadata.format_const_number(value) == str(value)
        assert protocol.format_skill_number(value) == str(value)
    for header, expected in (("When is this?", "When is this:"), ("Do not move!", "Do not move:"),
                             ("If low...", "If low...:")):
        assert protocol.assemble_popup_v2(None, [{"kind": "header"}], [header]) == expected
    assert protocol._insert_metric_tags("Hits (18s).", "(18s, 300 radius)") == "Hits (18s, 300 radius)."
    assert protocol._insert_metric_tags("Hits (18s) then stops.", "(18s)") == "Hits (18s) then stops (18s)."
    assert protocol.inspect_jp_duration("{0}秒間、20秒間", 18)["status"] == "contradiction"


@pytest.mark.parametrize("token", ["$$5", "$$1", "$ USD", "$${1}"])
def test_escaped_dollars(token):
    assert not protocol.RAW_DOTNET_CAPTURE_RE.search(token)
    assert compiler.en_to_dotnet_replacement("Gain " + token, 1 if token == "$${1}" else 0)


@pytest.mark.parametrize("token", ["$1", "${1}", "$5", "$$$1"])
def test_raw_dollars_rejected(token):
    assert protocol.RAW_DOTNET_CAPTURE_RE.search(token)
    with pytest.raises(ValueError, match="raw"):
        compiler.en_to_dotnet_replacement("Gain " + token, 0)


def test_placeholder_multiplicity():
    assert compiler.en_to_dotnet_replacement("Hit {1} and {1}", 1, expected_counts=Counter({1: 2}))
    with pytest.raises(ValueError, match="Duplicate"):
        compiler.en_to_dotnet_replacement("Hit {1} and {1}", 1)
    with pytest.raises(ValueError, match="duplicate"):
        protocol.check_skill_answer({"jp_popup": "敵に{1}ダメージ"}, "Hit {1} and {1}.",
                                    {"capture_count": 1}, protected=True)
    slots = [(None, {"compile_meta": {"g": {"assembly_mode": "clause_v1",
                                           "clauses": [{"jp": "敵に{1}ダメージ", "placeholders": ["{1}"]}]}}}, {}, "g")]
    _, _, errors = protocol._merge_skill_clause_replies({}, {"1": ["Hit {1} and {1}."]}, {}, slots,
                                                        "skill_effects", is_block_format=False)
    assert any("duplicate" in error for error in errors)


def test_skill_audit_and_reset(tmp_path):
    def group(en):
        return {"status": "VERIFIED", "en_text": en, "actions": [{"duration": 18, "range": 480}],
                "assembly_version": 3, "reassembly_pending": True, "reassembly_error": "old"}
    skill_state = {"groups": {"interval": group("Hits every 1.8s."), "delay": group("Hits after 1.8s."),
                              "enum": group("Hits (2 range)."), "area": group("Hits within the area."),
                              "nearby": group("Hits nearby.")}}
    report = state.audit_skill_state(skill_state)
    assert {r["group_id"] for r in report["confirmed_bad"]} == {"enum"}
    assert {r["group_id"] for r in report["suspected"]} == {"area", "nearby"}
    result = state.reset_bad_skill_groups(tmp_path / "state.json", skill_state)
    assert result["reset_group_ids"] == ["enum"]
    bad = skill_state["groups"]["enum"]
    assert bad["assembly_version"] == 0 and "reassembly_pending" not in bad and "reassembly_error" not in bad


@pytest.mark.parametrize("verified", [True, False])
def test_exact_cross_group_collision(verified):
    pattern = [{"form": "initial", "literals": ["敵に", "ダメージ"], "groups": [1]}]
    groups = {gid: {"status": "VERIFIED" if verified and gid == "a" else "PENDING",
                    "compile_patterns": pattern} for gid in ("a", "b")}
    candidates = {"b": []} if verified else {"a": [], "b": []}
    errors = workflow._check_global_skill_collisions({"groups": groups}, candidates)
    assert set(errors) == set(candidates)


def test_lf_divergent_member_initial_pattern():
    spec = [dict(slot_index=1, action_id=1, description="敵に{0}ダメージ", action_type=1, v1=10.0, v3=1.0)]
    a = _make_popup(unit_id=100101, unit_name="A", skill_id=1001001, slot_name="main", cast_time=0, occs_spec=spec)
    b = _make_popup(unit_id=100201, unit_name="B", skill_id=1002001, slot_name="main", cast_time=0,
                    occs_spec=spec)
    # Force a distinct initial layout while preserving the shared retry lookup.
    b["initial_lookup_template"] += "\n"
    b["initial_lookup_sha256"] = hashlib.sha256(b["initial_lookup_template"].encode()).hexdigest()
    b["retry_lookup_template"] = a["initial_lookup_template"]
    b["retry_lookup_sha256"] = a["initial_lookup_sha256"]
    b["retry_excluded"] = False
    groups = state._group_ready_popups(_make_inv([a, b]))
    assert len(groups) == 1
    assert any(p["form"].startswith("member_initial") for p in groups[0]["compile_patterns"])


@pytest.mark.parametrize("force", [False, True])
def test_balance_patch_recovers_after_dotnet_outage(tmp_path, monkeypatch, force):
    db = tmp_path / "source.db"
    db.write_bytes(b"isolated source")
    path = tmp_path / "state.json"
    gid = "sk_balance_patch"
    pattern = [{"form": "base", "literals": ["敵に", "ダメージ"], "groups": [1]}]
    old = {
        "group_id": gid, "status": "VERIFIED", "origin": "smoke", "en_text": "► Deal {1} damage.",
        "assembly_mode": "clause_v1", "assembly_version": state.SKILL_ASSEMBLY_VERSION,
        "clause_en": ["Deal {1} damage."], "capture_count": 1, "compile_patterns": pattern,
        "jp_text_sha256": "same-jp", "facts_sha256": "old-facts", "group_content_sha256": "old-content",
        "compiled_rules": [],
    }
    path.write_text(json.dumps({
        "schema_version": state.STATE_SCHEMA_VERSION,
        "constant_folding_version": state.CONSTANT_FOLDING_VERSION,
        "metadata_version": state.SKILL_METADATA_VERSION,
        "assembly_version": state.SKILL_ASSEMBLY_VERSION,
        "last_synced_db_sha256": state.sha256_file(db), "groups": {gid: old},
    }), encoding="utf-8")
    fresh = {
        "group_id": gid, "jp_text_sha256": "same-jp", "facts_sha256": "new-facts",
        "group_content_sha256": "new-content", "cast_time": None,
        "clauses": [{"kind": "effect", "jp": "敵に{1}ダメージ", "duration": 18, "placeholders": ["{1}"]}],
        "capture_count": 1, "compile_patterns": pattern,
    }
    cfg = SimpleNamespace(derived_db_path=db, ref_master_db_path=None, resolved_glossary_dir=tmp_path / "missing")
    inventory = SimpleNamespace(provenance=SimpleNamespace(truth_version="t"), census={
        "playable": {"playable_unit_count": 1, "assembly_status_counts": {}},
    })
    monkeypatch.setattr(state, "skill_state_path", lambda _: path)
    monkeypatch.setattr(state, "open_readonly_sqlite", lambda *_a, **_k: nullcontext(None))
    monkeypatch.setattr(state, "build_skill_inventory", lambda *_a, **_k: inventory)
    monkeypatch.setattr(state, "_group_ready_popups", lambda _: [fresh])
    monkeypatch.setattr(state, "_refresh_cached_skill_patterns", lambda _: False)
    monkeypatch.setattr(state, "recompute_skill_summary", lambda _: None)
    monkeypatch.setattr(workflow, "_check_global_skill_collisions", lambda *_a, **_k: {})
    original = state.dotnet.run_batch

    def unavailable(*_a, **_k):
        raise RuntimeError("NO_DOTNET_HOST")

    monkeypatch.setattr(state.dotnet, "run_batch", unavailable)
    result, _ = state.sync_skill_state(cfg, force=True)
    stale = result["groups"][gid]
    assert (stale["status"], stale["assembly_mode"], stale["clause_en"], stale["reassembly_pending"]) == (
        "STALE", "clause_v1", ["Deal {1} damage."], True,
    )
    calls = []
    monkeypatch.setattr(state.dotnet, "run_batch", lambda cases, **kw: calls.append(cases) or original(cases, **kw))
    result, _ = state.sync_skill_state(cfg, force=force)
    recovered = result["groups"][gid]
    assert len(calls) == 1 and recovered["status"] == "VERIFIED"
    assert recovered["en_text"] == "► Deal {1} damage (18s)."
    assert recovered["clause_en"] == ["Deal {1} damage."] and "reassembly_pending" not in recovered
