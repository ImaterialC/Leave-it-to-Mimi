"""Regression contracts for the final minigame capture."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mimi.config import DEFAULT_GLOBAL_EXCLUDE_FIELDS, SplitConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.global_masterdb import (
    GLOBAL_QUALITY_FILTER_VERSION,
    check_global_quality_exclusion,
    import_global_masterdb,
)
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.workpack.splitter import split_workpacks
from mimi.xuat.codec import parse_xuat_line
from mimi.xuat.exporter import build_export_plans
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import _determine_key_destination
from mimi.xuat.patterns import load_pattern_rules, preflight_pattern_rules

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "config/extraction_schema.json").read_text(encoding="utf-8"))
NAMES = {
    ("bsm_chara", "name"), ("bsm_navi_comment", "character_name"),
    ("kmk_navi_comment", "character_name"), ("nbb_navi_comment", "character_name"),
    ("obtent_navi_comment", "character_name"), ("pkb_batter_condition", "name"),
    ("pkb_navi_comment", "character_name"), ("ttk_navi_comment", "character_name"),
}


def glossary(root):
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    return ActiveGlossaryV4(root, root, "a" * 64, {}, "", {"schema_version": 3}, resolved_units=units)


def fixture_db(path, rows):
    with closing(sqlite3.connect(path)) as conn:
        for table, records in rows.items():
            columns = list(records[0])
            pk = SCHEMA["tables"][table]["pk_columns"]
            defs = [f'"{col}" ' + ("TEXT" if isinstance(records[0][col], str) else "INTEGER") for col in columns]
            defs.append("PRIMARY KEY (" + ",".join(pk) + ")")
            conn.execute(f'CREATE TABLE "{table}" ({",".join(defs)})')
            conn.executemany(
                f'INSERT INTO "{table}" VALUES ({",".join("?" for _ in columns)})',
                [tuple(row[col] for col in columns) for row in records],
            )
        conn.commit()


def fixture_schema(path, selections):
    tables = {}
    for table, fields in selections.items():
        spec = SCHEMA["tables"][table]
        tables[table] = {**spec, "fields": {field: spec["fields"][field] for field in fields}}
    path.write_text(json.dumps({"schema_version": 3, "tables": tables}), encoding="utf-8")


def test_final_capture_accounting_and_fields():
    tables = SCHEMA["tables"]
    assert len(tables) == 345
    assert sum(bool(spec.get("relation_only")) for spec in tables.values()) == 3
    for category, count in (("Minigames", 79), ("Minigames_Quiz", 10)):
        selected = [spec for spec in tables.values()
                    if any(f["category"] == category for f in spec.get("fields", {}).values())]
        assert len(selected) == count
        assert all(spec["required"] is False for spec in selected)
    assert set(tables["srt_panel"]["fields"]) == {"detail_text"}
    assert set(tables["taq_data"]["fields"]) == {"detail", "detail_2"}
    for table in ("asm_4_choice_data", "asm_many_answers_data"):
        assert all(f["exclude_single_char_jp"] for f in tables[table]["fields"].values())
    for table, pk in (("asm_memory_gauge", ["trigger_score", "gauge_id"]),
                      ("nbb_score_reward", ["id", "nbb_chara_type"]),
                      ("pkb_pitcher_ball_type", ["pitcher_id", "ball_type"])):
        assert tables[table]["pk_columns"] == pk and "record_group_column" not in tables[table]


def test_single_character_choices_quarantined(tmp_path):
    rows = {
        table: [{"asm_id": 1, "choice_1": "鯛", "choice_2": "あ", "choice_3": "正解", "choice_4": "答え"}]
        for table in ("asm_4_choice_data", "asm_many_answers_data")
    }
    source, schema = tmp_path / "source.db", tmp_path / "schema.json"
    fixture_db(source, rows)
    fixture_schema(schema, {t: list(r[0])[1:] for t, r in rows.items()})
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        result = extract_derived_db(store=store, derived_db_path=source, schema_path=schema,
                                    glossary=glossary(tmp_path), reports_dir=tmp_path / "reports")
        assert result.total_extracted == 4 and result.quarantined_non_jp == 4
        report = json.loads((tmp_path / "reports/quarantined_non_jp.json").read_text(encoding="utf-8"))
        assert {item["reason"] for item in report["items"]} == {"single_char_quiz_choice"}
        assert {r[0] for r in store.conn.execute("SELECT decoded_jp FROM entries")} == {"正解", "答え"}


def test_template_extract_import_split_export(tmp_path):
    jp = {
        "srt_action": [{"action_name": "START", "talk_text": "攻撃{0}を開始"},
                       {"action_name": "END", "talk_text": "終了します"}],
        "cgg_gacha_info": [{"gacha_type": 1, "gacha_intro": "{0}回引きます"}],
        "arcade_list": [{"arcade_id": 1, "clan_chat_title": "ゲーム{0}開催"}],
    }
    en = {
        "srt_action": [{"action_name": "START", "talk_text": "Start attack {0}"},
                       {"action_name": "END", "talk_text": "Finish"}],
        "cgg_gacha_info": [{"gacha_type": 1, "gacha_intro": "Draw {0} times"}],
        "arcade_list": [{"arcade_id": 1, "clan_chat_title": "Game {0} starts"}],
    }
    source, global_db, schema = tmp_path / "jp.db", tmp_path / "en.db", tmp_path / "schema.json"
    fixture_db(source, jp)
    fixture_db(global_db, en)
    fixture_schema(schema, {"srt_action": ["talk_text"], "cgg_gacha_info": ["gacha_intro"],
                            "arcade_list": ["clan_chat_title"]})
    g = glossary(tmp_path)
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        extract_derived_db(store=store, derived_db_path=source, schema_path=schema, glossary=g)
        split_workpacks(store=store, workpack_dir=tmp_path / "packs", glossary=g,
                        split_config=SplitConfig(), write_prompts=False)
        imported = import_global_masterdb(store=store, en_db_path=global_db, jp_ref_db_path=source,
                                         schema_path=schema, glossary=g)
        assert imported.imported_pk == 4
        assert store.conn.execute(
            "SELECT record_key FROM entries WHERE source_table='srt_action' AND record_key LIKE '%START%'"
        ).fetchone()[0] == "action_name=START"
        plans, skipped, _, _ = build_export_plans(store=store, extraction_schema_path=schema)
        assert skipped == 0
        lines = [parse_xuat_line(line, i) for plan in plans for i, line in enumerate(plan.lines, 1)
                 if line and not line.startswith("//")]
        assert sorted(line.regex_kind or "literal" for line in lines) == ["literal", "r", "r", "sr"]
        for sample, kind in (("攻撃12を開始", "r"), ("12回引きます", "r"), ("ゲームABC開催", "sr")):
            assert any(line.regex_kind == kind and re.search(line.decoded_key, sample)
                       for line in lines if line.regex_kind)


def test_global_quality_and_rules():
    assert GLOBAL_QUALITY_FILTER_VERSION == 7
    assert {f"{t}.{f}" for t, f in NAMES} | {"srt_panel.detail_text"} <= set(DEFAULT_GLOBAL_EXCLUDE_FIELDS)
    for table, field in (("arcade_list", "description"), ("bsm_navi_comment", "description"),
                         ("kmk_navi_comment", "description"), ("nbb_navi_comment", "description"),
                         ("pkb_navi_comment", "description"), ("ttk_navi_comment", "description"),
                         ("srt_action", "talk_text"), ("asm_reaction_data", "message")):
        assert check_global_quality_exclusion(table, field, "一\n二", "one two") == "missing_popup_newlines"
    raw = json.loads((ROOT / "config/pattern_rules.json").read_text(encoding="utf-8"))["rules"]
    rules = {r.rule_id: r for r in load_pattern_rules(ROOT / "config/pattern_rules.json")}
    assert len(raw) == len(rules) == 53 and all(r.get("enabled", True) for r in raw)
    for name, token in (("bsm_parts_bonus_hp", "<1>"), ("bsm_parts_bonus_atk", "<0>")):
        rule = rules[name]
        assert rule.kind == "sr" and rule.requires_group1_dict and token in rule.replacement
    for name, sample in (("minigame_archive_unlock", "アーカイブを20%（{}問）解放しよう"),
                         ("bsm_mission_bp_total", "バトルポイントを累計{}pt獲得しよう")):
        assert not rules[name].compiled.fullmatch(sample.format(1))
        assert rules[name].compiled.fullmatch(sample.format(2))
        assert rules[name].compiled.fullmatch(sample.format(10))


def test_bsm_bonus_rules_require_literal_name_dictionary(tmp_path):
    rows = {"bsm_parts_bonus": [
        {"bonus_id": i, "description": f"{name}に<{icon}>{stat}+{amount}%"}
        for i, (name, icon, stat, amount) in enumerate(
            ((name, icon, stat, amount)
             for name in ("オムレツ", "プリン")
             for icon, stat in ((1, "HP"), (0, "攻撃力"))
             for amount in (10, 20)), start=1
        )
    ]}
    source, schema = tmp_path / "source.db", tmp_path / "schema.json"
    fixture_db(source, rows)
    fixture_schema(schema, {"bsm_parts_bonus": ["description"]})
    rules = [r for r in load_pattern_rules(ROOT / "config/pattern_rules.json")
             if r.rule_id in {"bsm_parts_bonus_hp", "bsm_parts_bonus_atk"}]
    known = {compute_four_forms(name).trimmed_collapsed_sha for name in ("オムレツ", "プリン")}
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        extract_derived_db(store=store, derived_db_path=source, schema_path=schema, glossary=glossary(tmp_path))
        missing = preflight_pattern_rules(store=store, rules=rules, known_literal_shas=set())
        assert not missing.active_rules and not missing.disabled_rules
        result = preflight_pattern_rules(store=store, rules=rules, known_literal_shas=known)
        assert len(result.active_rules) == 2 and not result.disabled_rules
        assert len(result.covered_entry_ids) == 8


def test_ownership_precedence():
    def row(table, field, category, owner=None):
        return dict(source_table=table, field_path=field, category=category, file_stem_hint=category,
                    primary_unit_id=owner, entry_id=table, record_key="1")

    def route(*rows):
        return _determine_key_destination(list(rows), {100101: "Pecorine"}, {100101}, {})[0]

    assert route(row("unit_enemy_data", "name", "Enemies"), row("uek_boss", "name", "Minigames")) == "0_MasterDB/Enemies.txt"
    assert route(row("bsm_parts", "name", "Minigames"), row("taq_data", "detail", "Minigames_Quiz")) == "0_MasterDB/Minigames.txt"
    assert route(row("unit_data", "unit_name", "Units", 100101), row("bsm_chara", "name", "Minigames")) == "0_MasterDB/Units/Pecorine.txt"


@pytest.mark.parametrize("unit_first", [True, False])
def test_minigames_tail_and_explicit_category(tmp_path, unit_first):
    rows = {"item_data": [{"item_id": 1, "item_name": "道具名称"}],
            "srt_panel": [{"reading_id": 1, "detail_text": "パネル説明"}],
            "taq_data": [{"taq_no": 1, "detail": "問題説明"}]}
    source, schema = tmp_path / "source.db", tmp_path / "schema.json"
    fixture_db(source, rows)
    fixture_schema(schema, {"item_data": ["item_name"], "srt_panel": ["detail_text"], "taq_data": ["detail"]})
    g = glossary(tmp_path)
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        extract_derived_db(store=store, derived_db_path=source, schema_path=schema, glossary=g)
        options = dict(store=store, glossary=g, split_config=SplitConfig(), write_prompts=False, unit_first=unit_first)
        result = split_workpacks(**options, workpack_dir=tmp_path / "all")
        packs = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))["workpacks"]
        assert [p["category"] for p in packs] == ["Items", "Minigames", "Minigames_Quiz"]
        for cat in ("Minigames", "Minigames_Quiz"):
            result = split_workpacks(**options, workpack_dir=tmp_path / cat, categories=[cat])
            packs = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))["workpacks"]
            assert [p["category"] for p in packs] == [cat]
