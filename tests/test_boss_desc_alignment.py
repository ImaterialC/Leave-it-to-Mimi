import hashlib
import json

import pytest

from mimi.audit.boss_coverage import audit_boss_coverage, write_boss_coverage_reports
from mimi.db.store import WorkspaceStore
from mimi.workpack.materialize import materialize_v4_shadow_names
from mimi.xuat.exporter import _assert_unique_section_headers, expand_enemy_skill_slot_placeholders
from mimi.xuat.ownership import _determine_key_destination


def test_enemy_skill_routing_and_expansion():
    row = dict(source_table="skill_data", field_path="description", entry_id="s",
               context_json=json.dumps({"is_enemy_only_skill": True, "enemy_skill_slots": ["main_skill_1"]}))
    assert _determine_key_destination([row], {}, set(), {})[0] == "0_MasterDB/Enemies.txt"
    row["context_json"] = "{}"
    assert _determine_key_destination([row], {}, set(), {})[0] == "0_MasterDB/Skills_Shared.txt"
    jp, en = "【スキル{0}】説明", "[Skill {0}] Description"
    expanded, warnings = expand_enemy_skill_slot_placeholders(jp, en, [f"main_skill_{i}" for i in range(1, 5)])
    assert not warnings
    assert expanded == [(f"【スキル{n}】説明", f"[Skill {i}] Description")
                        for i, n in enumerate("１２３４", 1)]
    for slots, translation in (([], en), (["main_skill_1"], "missing")):
        result, warnings = expand_enemy_skill_slot_placeholders(jp, translation, slots)
        assert result == [(jp, translation)] and warnings
    with pytest.raises(RuntimeError, match="Duplicate section header"):
        _assert_unique_section_headers("Enemies.txt", ["// --- x ---", "// --- x ---"])


def test_shadow_materialization_and_protection(tmp_path):
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        store.conn.execute(
            "INSERT INTO snapshots(provider,db_path,db_sha256,created_at) VALUES ('test','test','test','now')"
        )
        def insert(eid, table, field, jp, key, context="{}"):
            source_sha = hashlib.sha256(jp.encode()).hexdigest()
            store.conn.execute(
                """INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
                file_stem_hint,raw_jp,decoded_jp,source_sha256,key_collapsed_sha,context_json,
                first_snapshot_id,last_snapshot_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,1)""",
                (eid, table, eid, field, "Enemies", "", "Enemies", jp, jp, source_sha, key, context),
            )

        meta = json.dumps({"glossary_v4_name": {"candidate_en": "Pecorine",
                                               "reserved_from_llm_workpack": True}})
        insert("base", "unit_data", "unit_name", "ペコリーヌ", "base", meta)
        insert("plain", "unit_enemy_data", "unit_name", "ペコリーヌのシャドウ", "plain")
        insert("mode", "enemy_parameter", "name_jp", "ペコリーヌのシャドウ(モード２)", "mode")
        insert("protected", "tower_enemy_parameter", "name", "ペコリーヌのシャドウ", "protected")
        store.upsert_translation(
            entry_id="protected",
            source_sha256=hashlib.sha256("ペコリーヌのシャドウ".encode()).hexdigest(),
            en_text="Manual", status="APPROVED", origin="human", origin_ref="",
            validation={}, now_iso="now")
        store.conn.commit()
        result = materialize_v4_shadow_names(store, snapshot_id=1)
        assert result.materialized == 2 and result.skipped_protected >= 1
        rows = dict(store.conn.execute("SELECT entry_id,en_text FROM translations"))
        assert rows["plain"] == "Pecorine's Shadow"
        assert rows["mode"] == "Pecorine's Shadow (Mode 2)"
        assert rows["protected"] == "Manual"
        assert materialize_v4_shadow_names(store, snapshot_id=1).materialized == 0


def test_boss_coverage_reports_and_limit(tmp_path):
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        report = audit_boss_coverage(ro_conn=store.conn, tl_text_dir=tmp_path)
        assert report["workspace_db_loaded"]
        assert report["max_chars_per_translation"] == 2000
        json_path, md_path = write_boss_coverage_reports(report, tmp_path / "reports")
        assert json.loads(json_path.read_text(encoding="utf-8")) == report
        assert "Boss Description" in md_path.read_text(encoding="utf-8")
