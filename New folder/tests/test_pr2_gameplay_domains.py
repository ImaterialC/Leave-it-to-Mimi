import json
from pathlib import Path

import pytest

from mimi.config import DEFAULT_GLOBAL_EXCLUDE_FIELDS
from mimi.extract.global_masterdb import (
    GLOBAL_QUALITY_FILTER_VERSION,
    check_global_quality_exclusion,
)
from mimi.glossary.contexts import EXPLICIT_FIELD_CONTEXTS, resolve_entry_context
from mimi.xuat.exporter import _assert_unique_section_headers
from mimi.xuat.ownership import (
    _determine_key_destination,
    is_field_sectioned_path,
)

ROOT = Path(__file__).resolve().parents[1]


def row(table, field, category, *, owner=None, stem=None):
    return {
        "source_table": table,
        "field_path": field,
        "primary_unit_id": owner,
        "entry_id": f"{table}.{field}",
        "record_key": "1",
        "category": category,
        "file_stem_hint": stem or category,
    }


def route(*rows):
    return _determine_key_destination(list(rows), {}, set(), {})[0]


def test_schema_context_parity_and_phase_two_scope():
    schema = json.loads((ROOT / "config/extraction_schema.json").read_text(encoding="utf-8"))
    fields = {
        (table, field)
        for table, spec in schema["tables"].items()
        if not spec.get("relation_only")
        for field in spec["fields"]
    }
    assert fields == set(EXPLICIT_FIELD_CONTEXTS)
    additions = {"labyrinth_relic_mark_effect", "clan_battle_period", "guild"}
    assert all(schema["tables"][table]["required"] is False for table in additions)
    assert "music_list.kana" not in {f"{table}.{field}" for table, field in fields}
    assert schema["schema_version"] == 3
    assert {table for table, spec in schema["tables"].items() if spec["required"]} == {
        "unit_data", "unit_profile", "unit_comments", "room_unit_comments",
        "unit_skill_data", "skill_data", "skill_action",
    }
    assert resolve_entry_context("labyrinth_event_choice", "unit_comment") == "dialogue"
    assert resolve_entry_context("dome_battle_effect", "effect_name") == "ui"


def test_composite_pk_schema_and_global_name_exclusions():
    schema = json.loads((ROOT / "config/extraction_schema.json").read_text(encoding="utf-8"))
    assert schema["tables"]["labyrinth_relic_mark_effect"]["pk_columns"] == [
        "relic_mark_id", "trigger_count"
    ]
    assert schema["tables"]["clan_battle_period"]["pk_columns"] == ["period", "clan_battle_id"]
    assert "actual_unit_background.unit_name_jp" in DEFAULT_GLOBAL_EXCLUDE_FIELDS
    assert "unlock_unit_condition.unit_name" in DEFAULT_GLOBAL_EXCLUDE_FIELDS
    assert "gacha_pickup.name" in DEFAULT_GLOBAL_EXCLUDE_FIELDS
    assert GLOBAL_QUALITY_FILTER_VERSION >= 5


@pytest.mark.parametrize(
    ("table", "field", "category", "expected"),
    [
        ("worldmap", "name", "Locations", "0_MasterDB/Locations.txt"),
        ("content_map_data", "name", "Locations", "0_MasterDB/Locations.txt"),
        ("guild", "guild_name", "Profiles", "0_MasterDB/Profiles.txt"),
        ("actual_unit_background", "unit_name_jp", "Profiles", "0_MasterDB/Profiles.txt"),
        ("unit_profile_display_override", "unknown_3", "Profiles", "0_MasterDB/Profiles.txt"),
    ],
)
def test_dedicated_location_and_profile_routes(table, field, category, expected):
    assert route(row(table, field, category)) == expected
    assert is_field_sectioned_path(expected)


def test_catalog_collisions_choose_deterministic_domain_and_keep_core_owner():
    lab = row("labyrinth_relic", "name", "DawnLabyrinth", stem="DawnLabyrinth")
    invasion = row("invasion_relic", "name", "Dimension", stem="Dimension")
    assert route(lab, invasion) == "0_MasterDB/DawnLabyrinth.txt"
    core_item = row("item_data", "item_name", "Items", stem="Items")
    odds = row("odds_name_data", "name", "Gacha", stem="Gacha")
    assert route(core_item, odds) == "0_MasterDB/Items.txt"


def test_global_popup_newline_filter_and_header_guard():
    assert check_global_quality_exclusion(
        "login_bonus_detail", "description", "one\ntwo", "one two"
    ) == "missing_popup_newlines"
    with pytest.raises(RuntimeError, match="Duplicate section header"):
        _assert_unique_section_headers(
            "0_MasterDB/Profiles.txt", ["// --- guild.guild_name ---", "x=y", "// --- guild.guild_name ---"]
        )
