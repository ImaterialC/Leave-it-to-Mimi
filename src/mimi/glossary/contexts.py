"""Explicit Glossary v4 field contexts covering 100% of extraction_schema.json."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

GlossaryContext = Literal["all", "dialogue", "ui", "unit_name", "profile"]

ALLOWED_CONTEXTS: tuple[GlossaryContext, ...] = (
    "all",
    "dialogue",
    "ui",
    "unit_name",
    "profile",
)

# Explicit deterministic map covering all 87 non-relation_only (source_table, field_path)
# pairs declared in config/extraction_schema.json (10 unit_name + 13 profile + 5 dialogue + 59 ui).
EXPLICIT_FIELD_CONTEXTS: Mapping[tuple[str, str], GlossaryContext] = MappingProxyType(
    {
        # unit_name (10)
        ("unit_data", "unit_name"): "unit_name",
        ("unit_profile", "unit_name"): "unit_name",
        ("unit_background", "unit_name"): "unit_name",
        ("unit_enemy_data", "unit_name"): "unit_name",
        ("talent_quest_enemy_parameter", "name"): "unit_name",
        ("abyss_enemy_parameter", "name"): "unit_name",
        ("event_navi_comment", "character_name"): "unit_name",
        ("seven_navi_comment", "character_name"): "unit_name",
        ("caravan_navi_comment", "character_name"): "unit_name",
        ("caravan_buddy", "name"): "unit_name",
        # profile (13)
        ("unit_data", "comment"): "profile",
        ("unit_profile", "catch_copy"): "profile",
        ("unit_profile", "self_text"): "profile",
        ("unit_profile", "favorite"): "profile",
        ("unit_profile", "guild"): "profile",
        ("unit_profile", "race"): "profile",
        ("unit_profile", "voice"): "profile",
        ("unit_profile", "age"): "profile",
        ("unit_profile", "weight"): "profile",
        ("unit_profile", "blood_type"): "profile",
        ("unit_background", "bg_name"): "profile",
        ("unit_enemy_data", "comment"): "profile",
        ("enemy_comment_override", "comment"): "profile",
        # dialogue (5)
        ("unit_comments", "description"): "dialogue",
        ("room_unit_comments", "description"): "dialogue",
        ("event_navi_comment", "description"): "dialogue",
        ("seven_navi_comment", "description"): "dialogue",
        ("caravan_navi_comment", "description"): "dialogue",
        # ui (59)
        ("skill_data", "name"): "ui",
        ("skill_data", "description"): "ui",
        ("skill_action", "description"): "ui",
        ("skill_action", "level_up_disp"): "ui",
        ("unique_equipment_data", "equipment_name"): "ui",
        ("unique_equipment_data", "description"): "ui",
        ("equipment_data", "equipment_name"): "ui",
        ("equipment_data", "description"): "ui",
        ("ex_equipment_category", "category_name"): "ui",
        ("ex_equipment_data", "name"): "ui",
        ("ex_equipment_data", "description"): "ui",
        ("item_data", "item_name"): "ui",
        ("item_data", "description"): "ui",
        ("emblem_data", "emblem_name"): "ui",
        ("quest_area_data", "area_name"): "ui",
        ("quest_area_data", "area_display_name"): "ui",
        ("quest_data", "quest_name"): "ui",
        ("daily_mission_data", "description"): "ui",
        ("room_item", "name"): "ui",
        ("room_item_detail", "item_detail"): "ui",
        ("caravan_dish", "name"): "ui",
        ("caravan_dish", "new_line_name"): "ui",
        ("caravan_dish", "description"): "ui",
        ("caravan_dish", "effect_description"): "ui",
        ("caravan_dish", "sub_effect_description"): "ui",
        ("caravan_buddy", "description"): "ui",
        ("caravan_buddy", "effect_description1"): "ui",
        ("caravan_buddy", "effect_description2"): "ui",
        ("caravan_buff_disp", "description"): "ui",
        ("caravan_treasure", "name"): "ui",
        ("caravan_treasure", "new_line_name"): "ui",
        ("caravan_treasure", "description"): "ui",
        ("caravan_event_effect", "description"): "ui",
        ("caravan_rival_bonus", "label_text"): "ui",
        ("talent", "talent_name"): "ui",
        ("unit_role_type", "unit_role_name"): "ui",
        ("unit_role_mastery_slot_data", "name"): "ui",
        ("talent_quest_data", "quest_name"): "ui",
        ("talent_quest_battle_effect", "effect_name"): "ui",
        ("talent_quest_battle_effect", "description"): "ui",
        ("knight_mission_data", "description"): "ui",
        ("abyss_schedule", "title"): "ui",
        ("abyss_quest_data", "quest_name"): "ui",
        ("abyss_battle_effect", "effect_name"): "ui",
        ("abyss_battle_effect", "description"): "ui",
        ("tdf_battle_effect", "effect_name"): "ui",
        ("tdf_battle_effect", "description"): "ui",
        ("chara_story_status", "unlock_story_name"): "ui",
        ("story_detail", "title"): "ui",
        ("story_detail", "sub_title"): "ui",
        ("event_story_detail", "title"): "ui",
        ("event_story_detail", "sub_title"): "ui",
        ("dear_story_detail", "title"): "ui",
        ("dear_story_detail", "sub_title"): "ui",
        ("tower_story_detail", "title"): "ui",
        ("tower_story_detail", "sub_title"): "ui",
        ("seven_story_data", "title"): "ui",
        ("seven_story_data", "sub_title"): "ui",
        ("tips", "title"): "ui",
    }
)

# Standalone literal character-name fields eligible for surgical Assignment.fix_name().
# Never includes prose fields (description, comment, self_text, title, etc.).
LITERAL_NAME_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("unit_data", "unit_name"),
        ("unit_profile", "unit_name"),
        ("unit_background", "unit_name"),
        ("event_navi_comment", "character_name"),
        ("seven_navi_comment", "character_name"),
        ("caravan_navi_comment", "character_name"),
        ("caravan_buddy", "name"),
    }
)

_FALLBACK_CATEGORY_CONTEXTS: Mapping[str, GlossaryContext] = MappingProxyType(
    {
        "HomeScreen": "dialogue",
        "GuildHouse": "dialogue",
        "Character": "profile",
        "Skills": "ui",
        "UniqueEquipment": "ui",
        "Equipment": "ui",
        "EXEquipment": "ui",
        "Items": "ui",
        "Furniture": "ui",
        "Enemies": "ui",
        "Quests": "ui",
        "Missions": "ui",
        "Emblems": "ui",
        "Tips": "ui",
        "Stories": "ui",
        "StoryTitles": "ui",
        "Events": "dialogue",
        "Caravan": "ui",
        "Talent": "ui",
        "Abyss": "ui",
    }
)


def resolve_entry_context(
    source_table: str,
    field_path: str,
    category: str = "",
) -> GlossaryContext:
    """Resolve deterministic Glossary v4 context for an extracted MasterDB field."""
    key = (source_table.strip(), field_path.strip())
    if key in EXPLICIT_FIELD_CONTEXTS:
        return EXPLICIT_FIELD_CONTEXTS[key]
    if category in _FALLBACK_CATEGORY_CONTEXTS:
        return _FALLBACK_CATEGORY_CONTEXTS[category]
    return "ui"


def is_literal_name_field(source_table: str, field_path: str) -> bool:
    """Return True iff (source_table, field_path) is a standalone literal character-name field."""
    return (source_table.strip(), field_path.strip()) in LITERAL_NAME_FIELDS
