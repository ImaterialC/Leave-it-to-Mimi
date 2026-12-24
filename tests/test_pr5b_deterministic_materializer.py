"""Contracts for field-scoped deterministic literals and ownership protection."""

import hashlib
import json
from contextlib import closing

import pytest

from mimi.db.store import WorkspaceStore
from mimi.workpack.deterministic_rules import match_literal
from mimi.workpack.materialize import (
    MIMI_DETERMINISTIC_LITERAL_ORIGIN,
    V4_DETERMINISTIC_ORIGIN,
    V4_SHADOW_DETERMINISTIC_ORIGIN,
    MaterializationContext,
    materialize_literals,
)
from mimi.workpack.splitter import _defer_derivatives


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _entry(store, eid, table, field, jp, record_key=None, context=None):
    store.conn.execute(
        """INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
        file_stem_hint,raw_jp,decoded_jp,source_sha256,first_snapshot_id,last_snapshot_id,
        export_mode,context_json) VALUES (?,?,?,?,?,?,?,?,?,?,1,1,'literal',?)""",
        (eid, table, record_key or eid, field, "Items", "", "Items", jp, jp, _sha(jp),
         json.dumps(context or {})),
    )


def _translation(store, eid, jp, en, origin, status="REVIEWED", source_sha=None):
    store.upsert_translation(
        entry_id=eid, source_sha256=source_sha or _sha(jp), en_text=en, status=status,
        origin=origin, origin_ref="source", validation={}, now_iso="now",
    )


@pytest.fixture
def store(tmp_path):
    with closing(WorkspaceStore(tmp_path / "materializer.db")) as db:
        db.conn.execute(
            "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at) "
            "VALUES ('test','test','test','{}','now')"
        )
        db.conn.commit()
        yield db


def test_registry_is_empty_and_literal_rules_are_field_scoped():
    from pathlib import Path

    rules = json.loads((Path(__file__).parents[1] / "config/pattern_rules.json").read_text(encoding="utf-8"))
    assert rules == {"schema_version": 1, "rules": []}
    assert match_literal("item_data.item_name", "プリン（欠片）").text == "@ (Fragment)"
    assert match_literal("unit_data.unit_name", "プリン（欠片）") is None
    assert match_literal("bsm_parts_bonus.description", "プリンに<1>HP+10%").base == "プリン"
    assert match_literal("bsm_parts_bonus.name", "プリンに<1>HP+10%") is None
    assert match_literal("hatsune_quest.quest_name", "ジュノー平野 1-1").base == "ジュノー平野"
    assert match_literal("story_detail.title", "第1章 第2話").text == "Chapter 1 Episode 2"


def test_materializer_resolves_only_unique_trusted_base(store):
    _entry(store, "base-good", "item_data", "item_name", "プリン")
    _translation(store, "base-good", "プリン", "Pudding", "global_masterdb")
    _entry(store, "derived-good", "item_data", "item_name", "プリン（欠片）")

    _entry(store, "base-ambiguous-a", "item_data", "item_name", "ケーキ")
    _translation(store, "base-ambiguous-a", "ケーキ", "Cake", "global_masterdb")
    _entry(store, "base-ambiguous-b", "unit_profile", "unit_name", "ケーキ")
    _translation(store, "base-ambiguous-b", "ケーキ", "The Cake", "global_masterdb")
    _entry(store, "derived-ambiguous", "item_data", "item_name", "ケーキ（欠片）")

    _entry(store, "base-not-trusted", "item_data", "item_name", "タルト")
    _translation(store, "base-not-trusted", "タルト", "Tart", "seed")
    _entry(store, "derived-not-trusted", "item_data", "item_name", "タルト（欠片）")

    store.conn.commit()
    result = materialize_literals(store, snapshot_id=1)
    assert result.materialized == 1
    assert result.to_dict()["waiting_for_base"] == 2
    rows = {r["entry_id"]: r for r in store.conn.execute(
        "SELECT e.entry_id,t.en_text,t.status,t.origin FROM entries e LEFT JOIN translations t USING(entry_id)"
    )}
    assert (rows["derived-good"]["en_text"], rows["derived-good"]["origin"]) == (
        "Pudding (Fragment)", MIMI_DETERMINISTIC_LITERAL_ORIGIN,
    )
    assert rows["derived-ambiguous"]["en_text"] is None
    assert rows["derived-not-trusted"]["en_text"] is None


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        ("human", "REVIEWED"),
        ("worker_openai", "DRAFT"),
        (V4_DETERMINISTIC_ORIGIN, "REVIEWED"),
        (V4_SHADOW_DETERMINISTIC_ORIGIN, "REVIEWED"),
        ("reviewer", "APPROVED"),
    ],
)
def test_materializer_never_overwrites_protected_owner(store, origin, status):
    base = "プリン"
    jp = "プリン（欠片）"
    _entry(store, "base", "item_data", "item_name", base)
    _translation(store, "base", base, "Pudding", "global_masterdb")
    _entry(store, "derived", "item_data", "item_name", jp)
    _translation(store, "derived", jp, "Protected wording", origin, status)

    store.conn.commit()
    result = materialize_literals(store, snapshot_id=1)
    row = store.conn.execute("SELECT en_text,status,origin FROM translations WHERE entry_id='derived'").fetchone()
    assert row["en_text"] == "Protected wording"
    assert row["status"] == status and row["origin"] == origin
    assert result.materialized == 0


def test_numbered_quest_area_requires_exact_area_key_and_prefix(store):
    _entry(store, "area", "quest_area_data", "area_name", "1.ジュノー平野", record_key="area_id=11001")
    _translation(store, "area", "1.ジュノー平野", "1.Juno Plains", "global_masterdb")
    _entry(store, "quest", "quest_data", "quest_name", "ジュノー平野 1-1", record_key="quest_id=11001001")
    store.conn.commit()
    ctx = MaterializationContext(store)
    assert ctx.base("ジュノー平野", ctx.by_id["quest"]) == "Juno Plains"
    ctx.by_id["quest"]["record_key"] = "quest_id=12001001"
    assert ctx.base("ジュノー平野", ctx.by_id["quest"]) is None


def test_quest_stage_rule_requires_field_and_exact_numbered_form():
    assert match_literal("quest_data.quest_name", "ジュノー平野 1-1").base == "ジュノー平野"
    assert match_literal("item_data.item_name", "ジュノー平野 1-1") is None
    assert match_literal("quest_data.quest_name", "ジュノー平野") is None


def test_dispatch_defers_only_when_direct_base_is_in_selected_batch():
    direct_area = {
        "entry_id": "area", "source_table": "quest_area_data", "field_path": "area_name",
        "record_key": "area_id=11001", "jp": "1.ジュノー平野", "_linked_entries": [],
    }
    quest = {
        "entry_id": "quest", "source_table": "quest_data", "field_path": "quest_name",
        "record_key": "quest_id=11001001", "jp": "ジュノー平野 1-1", "_linked_entries": [],
    }
    batches = [{"packed_entries": [direct_area, quest]}]
    assert _defer_derivatives(batches, [direct_area, quest]) == 1
    assert [item["entry_id"] for item in batches[0]["packed_entries"]] == ["area"]

    bsm_link = {
        "entry_id": "bsm-base", "source_table": "bsm_parts", "field_path": "name",
        "record_key": "id=1", "decoded_jp": "オムレツ",
    }
    representative = {
        "entry_id": "rep", "source_table": "unit_profile", "field_path": "unit_name",
        "record_key": "unit_id=1", "jp": "オムレツ", "_linked_entries": [{"entry_id": "bsm-base"}],
    }
    bonus = {
        "entry_id": "bonus", "source_table": "bsm_parts_bonus", "field_path": "description",
        "record_key": "bonus_id=1", "jp": "オムレツに<1>HP+10%", "_linked_entries": [],
    }
    batches = [{"packed_entries": [representative, bonus]}]
    assert _defer_derivatives(batches, [bsm_link]) == 1
    assert [item["entry_id"] for item in batches[0]["packed_entries"]] == ["rep"]


def test_dispatch_keeps_derivative_when_base_is_outside_selection():
    bonus = {
        "entry_id": "bonus", "source_table": "bsm_parts_bonus", "field_path": "description",
        "record_key": "bonus_id=1", "jp": "オムレツに<1>HP+10%", "_linked_entries": [],
    }
    batches = [{"packed_entries": [bonus]}]
    assert _defer_derivatives(batches, [bonus]) == 0
    assert [item["entry_id"] for item in batches[0]["packed_entries"]] == ["bonus"]
