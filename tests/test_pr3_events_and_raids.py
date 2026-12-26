import json
from pathlib import Path

from mimi.config import DEFAULT_GLOBAL_EXCLUDE_FIELDS, ValidationConfig
from mimi.extract.global_masterdb import (
    GLOBAL_QUALITY_FILTER_VERSION,
    check_global_quality_exclusion,
)
from mimi.glossary.contexts import EXPLICIT_FIELD_CONTEXTS
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.workpack.validator import validate_translation
from mimi.xuat.exporter import _assert_unique_section_headers
from mimi.xuat.ownership import _determine_key_destination

ROOT = Path(__file__).resolve().parents[1]


def _row(table, field, category, *, owner=None):
    return {
        "source_table": table,
        "field_path": field,
        "primary_unit_id": owner,
        "entry_id": f"{table}.{field}",
        "record_key": "1",
        "category": category,
        "file_stem_hint": category,
    }


def _route(*rows):
    return _determine_key_destination(list(rows), {100101: "Pecorine"}, {100101}, {})[0]


def test_phase_three_schema_context_parity_and_exclusions():
    schema = json.loads((ROOT / "config/extraction_schema.json").read_text(encoding="utf-8"))
    fields = {
        (table, field)
        for table, spec in schema["tables"].items()
        if not spec.get("relation_only")
        for field in spec["fields"]
    }
    bytecode = {
        "alces_drama_script", "apg_drama_script", "asb_drama_script",
        "birthday_login_bonus_drama_script", "bsm_drama_script", "cgg_drama",
        "dsb_drama_script", "fpc_drama_script", "lsv_drama_script", "mhp_drama_script",
        "nbb_drama_script", "nop_drama_script", "nyx_drama_script", "obtent_drama_script",
        "omp_drama", "pkb_drama", "psy_drama_script", "rag_drama_script",
        "sjr_drama_script", "svd_drama_script", "taq_drama_script", "travel_top_event_drama",
        "ttk_drama", "uek_drama", "wac_birthday_drama_script", "wac_drama_script",
    }
    permanent = {
        "voice_group", "voice_group_chara", "skip_monster_data", "taq_kanji_list",
        "taq_necessary_word", "taq_incorrect_word", "equipment_enhance_rate",
        "unique_equipment_enhance_rate", "ysn_story_data",
    }
    assert schema["schema_version"] == 3
    assert len(bytecode) == 26 and len(permanent) == 9
    assert (bytecode | permanent).isdisjoint(schema["tables"])
    assert fields == set(EXPLICIT_FIELD_CONTEXTS)
    assert ("shiori_boss", "wave_bgm_que_id_1") not in fields


def test_phase_three_composite_primary_keys():
    schema = json.loads((ROOT / "config/extraction_schema.json").read_text(encoding="utf-8"))
    expected = {
        "dear_chara": ["chara_index", "event_id"],
        "seven_common_mission_data": ["mission_group_id", "mission_id"],
        "seven_contents_condition": ["contents_type", "event_id"],
        "sre_boss_data": ["sre_boss_id", "sre_id"],
    }
    assert {table: schema["tables"][table]["pk_columns"] for table in expected} == expected
    assert all("record_group_column" not in schema["tables"][table] for table in expected)
    assert "dear_chara.chara_name" in DEFAULT_GLOBAL_EXCLUDE_FIELDS


def test_phase_three_ownership_precedence():
    assert _route(
        _row("unit_data", "unit_name", "Units", owner=100101),
        _row("dear_chara", "chara_name", "Events"),
    ) == "0_MasterDB/Units/Pecorine.txt"
    assert _route(
        _row("unit_enemy_data", "name", "Enemies"),
        _row("sre_boss_data", "boss_name", "Raids"),
    ) == "0_MasterDB/Enemies.txt"
    assert _route(
        _row("event_story_data", "title", "StoryTitles"),
        _row("music_list", "name", "Music"),
    ) == "0_MasterDB/StoryTitles.txt"
    assert _route(
        _row("hatsune_daily_mission_data", "mission_name", "Events"),
        _row("limited_mission_detail", "mission_name", "Missions"),
    ) == "0_MasterDB/Missions.txt"


def test_non_dialogue_event_field_uses_ui_length_warning():
    glossary = ActiveGlossaryV4(ROOT, ROOT, "a" * 64, {}, "", {"schema_version": 3, "entries": []})
    entry = {
        "entry_id": "e1",
        "source_table": "hatsune_description",
        "field_path": "description",
        "category": "Events",
        "decoded_jp": "説明",
        "source_sha256": "abc",
        "placeholders_json": "[]",
        "tags_json": "[]",
    }
    result = validate_translation(
        entry=entry,
        en_text="A" * 100,
        glossary=glossary,
        val_config=ValidationConfig(max_ui_label_chars=10, max_dialogue_line_chars=8),
    )
    codes = {warning.code for warning in result.warnings}
    assert "LONG_SINGLE_LINE" in codes
    assert "LINE_TOO_LONG" not in codes


def test_phase_three_global_quality_guards_and_header_check():
    assert GLOBAL_QUALITY_FILTER_VERSION >= 6
    assert check_global_quality_exclusion("sd_navi_comment", "description", "一\n二", "one two") == (
        "missing_popup_newlines"
    )
    assert check_global_quality_exclusion("sekai_top_data", "description", "一", "11:59 p.m. (UTC)") == (
        "american_time_or_timezone"
    )
    assert check_global_quality_exclusion("hatsune_relay_data", "sub_title", "日本語", "日本語") is None
    _assert_unique_section_headers("0_MasterDB/Events.txt", ["// --- hatsune_data ---", "a=b"])
