"""Corpus-wide key-level ownership resolver and export conflict hard-fail gate."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.config import (
    GLOSSARY_PROFILE_V4,
    NewlineStripConfig,
    strip_lhs_newlines,
)
from mimi.db.readonly_snapshot import WorkspaceSnapshotInfo, inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore
from mimi.extract.global_masterdb import GLOBAL_MASTERDB_ORIGIN, GLOBAL_SOURCE_TAG_RE
from mimi.extract.relations import UNIT_OWNED_TABLES
from mimi.workpack.materialize import (
    ALL_DETERMINISTIC_ORIGINS,
    V4NameEntryMeta,
    parse_v4_name_entry_meta,
    summarize_v4_key_name_constraints,
)

from .boss_desc import format_boss_description_en, is_boss_description_group
from .lookup_forms import compute_four_forms
from .patterns import (
    ENEMY_LITERAL_ONLY_TABLES,
    PatternPreflightResult,
    PatternRule,
    compute_pattern_known_literal_shas,
    pattern_specificity_key,
    preflight_pattern_rules,
)

MANAGED_ROOT = "0_MasterDB"
SHARED_REL_PATH = f"{MANAGED_ROOT}/Z_Shared.txt"
UNITS_SUBDIR = f"{MANAGED_ROOT}/Units"
VOICE_ACTORS_REL_PATH = f"{MANAGED_ROOT}/VoiceActors.txt"
PROFILES_REL_PATH = f"{MANAGED_ROOT}/Profiles.txt"
LOCATIONS_REL_PATH = f"{MANAGED_ROOT}/Locations.txt"
SKILLS_SHARED_REL_PATH = f"{MANAGED_ROOT}/Skills_Shared.txt"
GUILDHOUSE_SHARED_REL_PATH = f"{MANAGED_ROOT}/GuildHouse_Shared.txt"
ENEMIES_REL_PATH = f"{MANAGED_ROOT}/Enemies.txt"

_FIELD_SECTIONED_PATHS = frozenset(
    {
        VOICE_ACTORS_REL_PATH,
        PROFILES_REL_PATH,
        LOCATIONS_REL_PATH,
        SKILLS_SHARED_REL_PATH,
        GUILDHOUSE_SHARED_REL_PATH,
        SHARED_REL_PATH,
    }
)

_UNIT_NAME_FIELD = ("unit_data", "unit_name")
_UNIT_COMMENT_FIELD = ("unit_data", "comment")
_UNIT_PROFILE_NAME_FIELD = ("unit_profile", "unit_name")
_UNIT_BG_NAME_FIELD = ("unit_background", "unit_name")
_VOICE_FIELD = ("unit_profile", "voice")
_LOCATION_FIELDS = frozenset(
    {
        ("unit_background", "bg_name"),
        ("worldmap", "name"),
        ("content_map_data", "name"),
    }
)
_GUILDHOUSE_FIELD = ("room_unit_comments", "description")
_PROFILE_DEDICATED_FIELDS = frozenset(
    {
        ("unit_profile", "catch_copy"),
        ("unit_profile", "self_text"),
        ("unit_profile", "favorite"),
        ("unit_profile", "guild"),
        ("guild", "guild_name"),
        ("actual_unit_background", "unit_name_jp"),
        ("unit_profile", "race"),
        ("unit_profile", "age"),
        ("unit_profile", "weight"),
        ("unit_profile", "blood_type"),
    }
)
_SKILL_TABLES = frozenset({"skill_data", "skill_action"})
_ENEMY_TABLES = ENEMY_LITERAL_ONLY_TABLES

# Lower rank = higher authority when a single canonical key spans multiple tables/fields.
_FIELD_AUTHORITY_RANK: dict[tuple[str, str], int] = {
    ("unit_data", "unit_name"): 10,
    ("unit_data", "comment"): 12,
    ("unit_profile", "unit_name"): 14,
    ("unit_profile", "voice"): 15,
    ("unit_profile", "catch_copy"): 16,
    ("unit_profile", "self_text"): 17,
    ("unit_profile", "favorite"): 18,
    ("unit_profile", "guild"): 19,
    ("unit_profile", "race"): 20,
    ("unit_profile", "age"): 21,
    ("unit_profile", "weight"): 22,
    ("unit_profile", "blood_type"): 23,
    ("unit_background", "bg_name"): 25,
    ("unit_background", "unit_name"): 26,
    ("unique_equipment_data", "equipment_name"): 30,
    ("unique_equipment_data", "description"): 31,
    ("unit_comments", "description"): 35,
    ("room_unit_comments", "description"): 40,
    ("skill_data", "name"): 50,
    ("skill_data", "description"): 51,
    ("skill_action", "description"): 52,
    ("skill_action", "level_up_disp"): 53,
    ("event_navi_comment", "character_name"): 530,
    ("seven_navi_comment", "character_name"): 531,
    ("caravan_navi_comment", "character_name"): 532,
    ("caravan_buddy", "name"): 535,
    ("navi_comment", "character_name"): 536,
    ("login_bonus_detail", "character_name"): 537,
    ("login_bonus_message_data", "character_name"): 538,
    ("gacha_data", "pick_up_chara_text"): 539,
    ("labyrinth_enter_guild", "guild_name"): 540,
    ("dear_chara", "chara_name"): 550,
    ("sre_announce_data", "character_name"): 551,
    ("mre_navi_comment", "character_name"): 552,
    ("empress_sfc_navi_comment", "character_name"): 553,
    ("sfc_navi_comment", "character_name"): 554,
    ("bsm_chara", "name"): 555,
    ("bsm_navi_comment", "character_name"): 556,
    ("kmk_navi_comment", "character_name"): 557,
    ("nbb_navi_comment", "character_name"): 558,
    ("obtent_navi_comment", "character_name"): 559,
    ("pkb_batter_condition", "name"): 560,
    ("pkb_navi_comment", "character_name"): 561,
    ("ttk_navi_comment", "character_name"): 562,
}
# Gameplay catalogs can repeat core definitions (e.g. items in gacha odds) and
# each other's text (e.g. Labyrinth and Invasion relics). Keep their priorities
# distinct so a catalog-only collision has a single authoritative destination.
_GAMEPLAY_TABLE_AUTHORITY_RANK: dict[str, int] = {
    # StoryTitles (Phase 3: outrank Music/Gacha/MypageFrame echoes of event titles
    # while still yielding to Units, dedicated Profiles/Locations, and core tables)
    "story_data": 172,
    "event_story_data": 173,
    "dear_story_data": 174,
    "tower_story_data": 175,
    "story_fbs_top": 176,
    "story_psa_adv_setting": 177,
    # Locations
    "worldmap": 185,
    "content_map_data": 186,
    # Profiles
    "guild": 187,
    "actual_unit_background": 188,
    "unit_profile_display_override": 189,
    "character_love_rankup_text": 190,
    "clanprofile_content": 191,
    "myprofile_content": 192,
    "profile_frame": 193,
    "custom_mypage_group": 194,
    "custom_mypage": 195,
    "mypage_frame": 196,
    "album_production_list": 197,
    "album_voice_list": 198,
    # Quests
    "training_quest_data": 199,
    "rarity_6_quest_data": 200,
    "cooperation_quest_data": 201,
    "story_quest_data": 202,
    "travel_area_data": 203,
    "travel_quest_data": 204,
    "travel_ex_event_data": 205,
    # Dungeon
    "dungeon_area_data": 206,
    "dungeon_area": 207,
    "secret_dungeon_emblem_mission": 208,
    # ClanBattle
    "clan_battle_period": 209,
    # Colosseum
    "colosseum_mission_data": 210,
    # DawnLabyrinth
    "labyrinth_quest_data_display": 211,
    "labyrinth_ex_quest_data_display": 212,
    "labyrinth_difficulty_effect": 213,
    "labyrinth_enhance_information": 214,
    "labyrinth_enter_guild": 215,
    "labyrinth_event": 216,
    "labyrinth_event_choice": 217,
    "labyrinth_event_effect_reward_empty": 218,
    "labyrinth_relic": 219,
    "labyrinth_relic_mark_effect": 220,
    "labyrinth_summon_unit": 221,
    "labyrinth_mission": 222,
    # Dimension
    "invasion_quest_data": 223,
    "invasion_difficulty_effect": 224,
    "invasion_relic": 225,
    "invasion_relic_mark_effect": 226,
    "invasion_mission_data": 227,
    "mirage_floor_quest_display": 228,
    "mirage_nemesis_area": 229,
    "mirage_nemesis_quest_display": 230,
    "mirage_battle_effect": 231,
    "hunt_schedule": 232,
    "hunt_quest_data": 233,
    "hunt_battle_effect": 234,
    "hunt_mission_data": 235,
    "zodiac_area_setting": 236,
    "zodiac_quest": 237,
    "zodiac_quest_battle_effect": 238,
    "zodiac_mission": 239,
    # Dome
    "dome_battle_effect": 240,
    "dome_quest_challenge_data": 241,
    "dome_mission_data": 242,
    # TrialBattle
    "trial_battle_category": 243,
    "trial_battle_mission_data": 244,
    # Byway
    "byway_quest_data": 245,
    "byway_story_detail": 246,
    # Missions
    "stationary_mission_data": 247,
    "campaign_mission_data": 248,
    "emblem_mission_data": 249,
    "emblem_condition_description": 250,
    "limited_mission_category": 251,
    "limited_mission_group": 252,
    "limited_mission_step": 253,
    "limited_mission_detail": 254,
    "limited_mission_label_setting": 255,
    # BattlePass
    "battlepass_season": 256,
    "battlepass_mission": 257,
    "battlepass_limited_mission": 258,
    "season_pack": 259,
    "season_pack_overwrite": 260,
    # Music
    "music_list": 261,
    "music_content": 262,
    # Gacha
    "gacha_data": 263,
    "ticket_gacha_data": 264,
    "event_gacha_data": 265,
    "prizegacha_sp_detail": 266,
    "odds_name_data": 267,
    # SystemUI
    "content_release_data": 268,
    "item_source_system_data": 269,
    "preset_party_inactive_reason": 270,
    "glossary_detail": 271,
    "stamp": 272,
    "vote_info": 273,
    "shop_item_description": 274,
    "gift_message": 275,
    "serial_group_data": 276,
    "serial_code_data": 277,
    "room_exclusive_condition": 278,
    "login_bonus_data": 279,
    "birthday_login_bonus_data": 280,
    "chara_fortune_schedule": 281,
    "login_bonus_detail": 282,
    "login_bonus_message_data": 283,
    "navi_comment": 284,
    "broadcast_schedule": 285,
    # Caravan
    "caravan_rival": 286,
    "caravan_rival_minigame_list": 287,
    # Events (Phase 3)
    "hatsune_quest_area": 288,
    "hatsune_map": 289,
    "hatsune_quest": 290,
    "hatsune_boss": 291,
    "hatsune_description": 292,
    "hatsune_unlock_unit_condition": 293,
    "hatsune_daily_mission_data": 294,
    "hatsune_stationary_mission_data": 295,
    "hatsune_special_mission_data": 296,
    "hatsune_emblem_mission": 297,
    "hatsune_present": 298,
    "hatsune_diary_data": 299,
    "hatsune_diary_script": 300,
    "hatsune_relay_data": 301,
    "hatsune_quiz": 302,
    "shiori_quest_area": 303,
    "shiori_quest": 304,
    "shiori_boss": 305,
    "shiori_description": 306,
    "shiori_unlock_unit_condition": 307,
    "shiori_stationary_mission_data": 308,
    "seven_event_setting": 309,
    "seven_quest_data": 310,
    "seven_boss_data": 311,
    "seven_contents_condition": 312,
    "seven_tutorial_data": 313,
    "seven_common_mission_data": 314,
    "seven_unique_mission_data": 315,
    "dear_setting": 316,
    "dear_reward": 317,
    "sd_navi_comment": 318,
    # Raids (Phase 3)
    "legion_quest_data": 319,
    "legion_battle_bonus": 320,
    "legion_mission_category_data": 321,
    "legion_mission_data": 322,
    "sre_schedule": 323,
    "sre_boss_data": 324,
    "sre_battle_bonus": 325,
    "sre_mission_category_data": 326,
    "sre_mission_data": 327,
    "sre_tutorial_data": 328,
    "sre_announce_data": 329,
    "mre_setting": 330,
    "mre_quest_data": 331,
    "mre_story_data": 332,
    "mre_mission_data": 333,
    "mre_tutorial_data": 334,
    "mre_navi_comment": 335,
    "kaiser_quest_data": 336,
    "space_top_data": 337,
    "space_battle_data": 338,
    "sekai_top_data": 339,
    "acn_quest_data": 340,
    "acn_mission_data": 341,
    "empress_quest_data": 342,
    "empress_sfc_navi_comment": 343,
    "miroku_boss_data": 344,
    "sfc_schedule": 345,
    "sfc_group_name": 346,
    "sfc_navi_comment": 347,
    # Minigames (Phase 4B: 350..428, strictly above Minigames_Quiz and below Tier-3 >= 500)
    "arcade_list": 350,
    "arcade_description": 351,
    "arcade_story_list": 352,
    "bsm_background": 353,
    "bsm_chara": 354,
    "bsm_default_machines": 355,
    "bsm_mission": 356,
    "bsm_navi_comment": 357,
    "bsm_parts": 358,
    "bsm_parts_bonus": 359,
    "bsm_solo_mode": 360,
    "srt_action": 361,
    "srt_panel": 362,
    "srt_reward": 363,
    "srt_top_talk": 364,
    "apg_attraction_data": 365,
    "cgg_completion_data": 366,
    "cgg_gacha_info": 367,
    "cgg_goods_data": 368,
    "fke_happening_list": 369,
    "fke_reward": 370,
    "kmk_navi_comment": 371,
    "kmk_reward": 372,
    "nbb_emblem": 373,
    "nbb_face_icon_action_data": 374,
    "nbb_navi_comment": 375,
    "nbb_score_reward": 376,
    "nyx_drama_data": 377,
    "nyx_phase_data": 378,
    "nyx_story_data": 379,
    "obtent_deco_list": 380,
    "obtent_navi_comment": 381,
    "obtent_object_list": 382,
    "obtent_tutorial": 383,
    "pct_reward": 384,
    "pkb_batter_condition": 385,
    "pkb_navi_comment": 386,
    "pkb_pitcher_ball_type": 387,
    "pkb_reward": 388,
    "psy_drama": 389,
    "psy_note": 390,
    "psy_reward": 391,
    "sjr_chara": 392,
    "sjr_emblem": 393,
    "sjr_name_former": 394,
    "sjr_name_later": 395,
    "sjr_reward": 396,
    "sjr_ub_data": 397,
    "ttk_navi_comment": 398,
    "ttk_reward": 399,
    "ttk_story": 400,
    "ttk_weapon": 401,
    "uek_boss": 402,
    "uek_mission": 403,
    "abd_story_data": 404,
    "ais_story_data": 405,
    "alces_story": 406,
    "asb_story_data": 407,
    "bmy_story_data": 408,
    "dsb_story_data": 409,
    "dvs_story_data": 410,
    "fpc_story_data": 411,
    "lss_story_data": 412,
    "lsv_story_data": 413,
    "lto_story_data": 414,
    "mhp_story_data": 415,
    "mme_story_data": 416,
    "nyd_story_data": 417,
    "omp_story_data": 418,
    "rag_story_data": 419,
    "ske_story_data": 420,
    "ssp_story_data": 421,
    "svd_story_data": 422,
    "tpr_story_data": 423,
    "won_story_data": 424,
    "wtm_story_data": 425,
    "wts_story_data": 426,
    "xac_story_data": 427,
    "xeh_story_data": 428,
    # Minigames_Quiz (Phase 4B: 430..439, strictly below Minigames and < 500)
    "asm_data": 430,
    "asm_4_choice_data": 431,
    "asm_many_answers_data": 432,
    "asm_reaction_data": 433,
    "asm_memory_gauge": 434,
    "asm_archive_completion_reward": 435,
    "taq_data": 436,
    "taq_genre": 437,
    "taq_rewards": 438,
    "taq_completion_rewards": 439,
    # Secondary references and notifications
    "unlock_unit_condition": 541,
    "gacha_pickup": 542,
    "zodiac_banner": 543,
    "limited_mission_move_view": 544,
    "limited_mission_reminder_unit": 545,
    "room_item_announcement": 546,
    "room_item_get_announcement": 547,
    "event_reminder": 548,
    "notif_data": 549,
    "dear_chara": 550,
}
_TABLE_AUTHORITY_RANK: dict[str, int] = {
    **_GAMEPLAY_TABLE_AUTHORITY_RANK,
    "unit_data": 10,
    "unit_profile": 16,
    "unit_background": 25,
    "unique_equipment_data": 30,
    "unit_comments": 35,
    "room_unit_comments": 40,
    "skill_data": 50,
    "skill_action": 52,
    "unit_enemy_data": 60,
    "enemy_comment_override": 62,
    "enemy_parameter": 64,
    "talent_quest_enemy_parameter": 65,
    "abyss_enemy_parameter": 66,
    "enemy_m_parts": 67,
    "tower_enemy_parameter": 68,
    "seven_enemy_parameter": 69,
    "labyrinth_enemy_parameter": 70,
    "invasion_enemy_parameter": 71,
    "hunt_enemy_parameter": 72,
    "zodiac_enemy_parameter": 73,
    "mirage_enemy_parameter": 74,
    "sre_enemy_parameter": 75,
    "mre_enemy_parameter": 76,
    "acn_enemy_parameter": 77,
    "empress_enemy_parameter": 78,
    "sekai_enemy_parameter": 79,
    "secret_dungeon_enemy_info": 80,
    "enemy_tag_setting": 81,
    "hatsune_boss_extra_effect": 82,
    "seven_boss_extra_effect": 83,
    "environment_skill_detail": 84,
    "labyrinth_skill_action_replace": 85,
    "equipment_data": 90,
    "ex_equipment_category": 91,
    "ex_equipment_data": 92,
    "item_data": 95,
    "spskill_label_data": 96,
    "quest_guide_skill_description": 97,
    "ailment_data": 98,
    "param_type": 99,
    "team_skill_title": 100,
    "talent_skill_title": 101,
    "quest_area_data": 110,
    "quest_data": 111,
    "daily_mission_data": 120,
    "knight_mission_data": 121,
    "room_item": 130,
    "room_item_detail": 131,
    "talent": 140,
    "unit_role_type": 141,
    "unit_role_mastery_slot_data": 142,
    "talent_quest_data": 143,
    "talent_quest_battle_effect": 144,
    "abyss_schedule": 150,
    "abyss_quest_data": 151,
    "abyss_battle_effect": 152,
    "tdf_battle_effect": 153,
    "caravan_dish": 160,
    "caravan_buddy": 161,
    "caravan_buff_disp": 162,
    "caravan_treasure": 163,
    "caravan_event_effect": 164,
    "caravan_rival_bonus": 165,
    "caravan_navi_comment": 166,
    "event_navi_comment": 170,
    "seven_navi_comment": 171,
    "story_detail": 180,
    "event_story_detail": 181,
    "tower_story_detail": 182,
    "seven_story_data": 183,
    "chara_story_status": 184,
    "emblem_data": 500,
    "tips": 510,
    "dear_story_detail": 520,
}


def is_field_sectioned_path(rel_path: str) -> bool:
    """Return True for files sectioned by table.field (Units, dedicated domain files, Z_Shared)."""
    return rel_path.startswith(f"{UNITS_SUBDIR}/") or rel_path in _FIELD_SECTIONED_PATHS


@dataclass(frozen=True, slots=True)
class DriftedEntry:
    entry_id: str
    rel_path: str
    category: str
    unit_id: int | None
    reason: str


@dataclass(slots=True)
class ExportConflict:
    kind: str  # literal | skill_action_regex | protected_human_conflict | v3_reserved_name_conflict | v3_manual_review_name_conflict
    key_preview: str
    distinct_en: list[str]
    entry_ids: list[str]
    tables: list[str]
    resolution_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "key_preview": self.key_preview,
            "distinct_en": self.distinct_en,
            "entry_ids": self.entry_ids,
            "tables": self.tables,
        }
        if self.resolution_hint:
            out["resolution_hint"] = self.resolution_hint
        return out


class ExportConflictError(RuntimeError):
    """Raised when identical 4-form keys or skill_action templates violate export agreement."""

    def __init__(self, conflicts: list[ExportConflict]) -> None:
        self.conflicts = conflicts
        parts: list[str] = []
        for c in conflicts[:5]:
            if len(c.distinct_en) > 1:
                summary = f"[{c.kind}] {c.key_preview!r} -> {len(c.distinct_en)} variants ({c.distinct_en[:2]})"
            else:
                summary = f"[{c.kind}] {c.key_preview!r} ({c.distinct_en[:1]})"
            if c.resolution_hint:
                summary = f"{summary} — {c.resolution_hint}"
            parts.append(summary)
        super().__init__(
            f"Export blocked: {len(conflicts)} divergent translation conflict(s) detected. {'; '.join(parts)}"
        )


@dataclass(slots=True)
class RoutedItem:
    rel_path: str
    category: str
    unit_id: int | None
    kind: str  # literal | skill_action_regex | pattern_rule | template_regex
    source_table: str
    field_path: str
    record_group_key: str
    field_order: int
    decoded_jp: str
    en_text: str
    entry_ids: list[str] = field(default_factory=list)
    pattern_rule: PatternRule | None = None
    source_categories: frozenset[str] = field(default_factory=frozenset)
    source_fields: frozenset[str] = field(default_factory=frozenset)
    is_deterministic_only: bool = False
    global_source_tag: str = ""
    enemy_skill_slots: tuple[str, ...] = ()
    source_sha256: str = ""


@dataclass(slots=True)
class OwnershipPlan:
    items_by_file: dict[str, list[RoutedItem]] = field(default_factory=dict)
    file_meta: dict[str, tuple[str, int | None]] = field(default_factory=dict)
    covered_entry_ids: dict[str, str] = field(default_factory=dict)
    all_active_target_files: set[str] = field(default_factory=set)
    isolated_items: list[dict[str, Any]] = field(default_factory=list)
    auto_repaired: int = 0
    skill_sources: dict[str, str] = field(default_factory=dict)
    ranks: dict[str, int] = field(default_factory=dict)
    effective_keys: dict[str, str] = field(default_factory=dict)
    drifted_entries: list[DriftedEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _group_sort_key(record_group_key: str) -> tuple[str, int, str]:
    """Sort record_group_key numerically when suffix is an integer (e.g. equipment_data|101011)."""
    if "|" in record_group_key:
        prefix, tail = record_group_key.split("|", 1)
        try:
            return (prefix, int(tail), "")
        except ValueError:
            return (prefix, 0, tail)
    return ("", 0, record_group_key)


def _is_standard_roster_unit(unit_id: int) -> bool:
    """Canonical playable roster range (excludes 170xxx/190xxx special & 90xxxx guest IDs)."""
    return 100000 <= unit_id < 170000


def _is_secondary_ref_row(row: dict[str, Any]) -> bool:
    # Tier 3 is shared by whole reference tables and mentions in primary tables.
    return _row_authority_rank(row) >= 500


def _row_authority_rank(row: dict[str, Any]) -> int:
    tbl = str(row["source_table"])
    fld = str(row["field_path"])
    if (tbl, fld) in _FIELD_AUTHORITY_RANK:
        return _FIELD_AUTHORITY_RANK[(tbl, fld)]
    return _TABLE_AUTHORITY_RANK.get(tbl, 200)


def _row_playable_owners(
    row: dict[str, Any],
    playable_units: set[int],
    entry_links: dict[str, set[int]],
) -> set[int]:
    eid = str(row["entry_id"])
    owners = {u for u in entry_links.get(eid, set()) if u in playable_units}
    p_uid = row.get("primary_unit_id")
    if p_uid is not None and int(p_uid) in playable_units:
        owners.add(int(p_uid))
    return owners


def _collect_owners(
    rows: list[dict[str, Any]],
    playable_units: set[int],
    entry_links: dict[str, set[int]],
) -> tuple[set[int], bool]:
    owner_units: set[int] = set()
    has_unowned = False
    for r in rows:
        linked = _row_playable_owners(r, playable_units, entry_links)
        if not linked:
            has_unowned = True
        else:
            owner_units.update(linked)
    return owner_units, has_unowned


def _resolve_canonical_owner(owner_units: set[int]) -> int | None:
    """Return unique playable owner, preferring a unique standard roster unit (100k..169999)."""
    if len(owner_units) == 1:
        return next(iter(owner_units))
    if len(owner_units) > 1:
        std = [u for u in owner_units if _is_standard_roster_unit(u)]
        if len(std) == 1:
            return std[0]
    return None


def _parse_entry_context(row: dict[str, Any]) -> dict[str, Any]:
    raw_ctx = row.get("context_json")
    if not raw_ctx:
        return {}
    try:
        ctx = json.loads(str(raw_ctx)) if isinstance(raw_ctx, str) else raw_ctx
    except (TypeError, ValueError):
        return {}
    return ctx if isinstance(ctx, dict) else {}


def _is_enemy_only_skill_row(row: dict[str, Any]) -> bool:
    if str(row["source_table"]) != "skill_data":
        return False
    return bool(_parse_entry_context(row).get("is_enemy_only_skill"))


def _collect_enemy_skill_slots(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    slots: set[str] = set()
    for r in rows:
        if str(r["source_table"]) != "skill_data":
            continue
        raw_slots = _parse_entry_context(r).get("enemy_skill_slots")
        if isinstance(raw_slots, list):
            for s in raw_slots:
                if isinstance(s, str) and s.strip():
                    slots.add(s.strip())
    return tuple(sorted(slots))


def _row_matches_destination(row: dict[str, Any], rel_path: str) -> bool:
    tf = (str(row["source_table"]), str(row["field_path"]))
    if rel_path == VOICE_ACTORS_REL_PATH:
        return tf == _VOICE_FIELD
    if rel_path == PROFILES_REL_PATH:
        return (
            tf in _PROFILE_DEDICATED_FIELDS
            or tf == _UNIT_BG_NAME_FIELD
            or row.get("category") == "Profiles"
        )
    if rel_path == LOCATIONS_REL_PATH:
        return tf in _LOCATION_FIELDS
    if rel_path == GUILDHOUSE_SHARED_REL_PATH:
        return tf == _GUILDHOUSE_FIELD
    if rel_path == SKILLS_SHARED_REL_PATH:
        return tf[0] in _SKILL_TABLES
    if rel_path == ENEMIES_REL_PATH:
        return tf[0] in _ENEMY_TABLES or (tf[0] == "skill_data" and _is_enemy_only_skill_row(row))
    return True


def _select_authoritative_rep(
    rows: list[dict[str, Any]],
    *,
    playable_units: set[int],
    entry_links: dict[str, set[int]],
    canonical_uid: int | None = None,
    rel_path: str = "",
) -> dict[str, Any]:
    """Select the authoritative representative row deterministically (never alphabetically)."""
    def _sort_key(r: dict[str, Any]) -> tuple[int, int, int, int, int, tuple[str, int, str], str]:
        dest_pref = 0 if (not rel_path or _row_matches_destination(r, rel_path)) else 1
        owners = _row_playable_owners(r, playable_units, entry_links)
        uid_pref = 0 if (canonical_uid is not None and canonical_uid in owners) else 1
        owned_pref = 0 if owners else 1
        rgk = str(r.get("record_group_key") or f"{r['source_table']}|{r['record_key']}")
        return (
            dest_pref,
            _row_authority_rank(r),
            uid_pref,
            owned_pref,
            int(r.get("field_order") or 0),
            _group_sort_key(rgk),
            str(r["entry_id"]),
        )

    return min(rows, key=_sort_key)


def _unit_dest(uid: int, unit_stems: dict[int, str]) -> tuple[str, str, int]:
    return f"{UNITS_SUBDIR}/{unit_stems.get(uid, f'Unit_{uid}')}.txt", "Units", uid


def _determine_key_destination(
    rows: list[dict[str, Any]],
    unit_stems: dict[int, str],
    playable_units: set[int],
    entry_links: dict[str, set[int]],
) -> tuple[str, str, int | None]:
    """Return (rel_path, category, unit_id) using authoritative precedence and dedicated files."""
    tfs = {(str(r["source_table"]), str(r["field_path"])) for r in rows}

    # 1. Canonical playable unit_data.unit_name always lives in Units/<Unit>_<ID>.txt,
    #    outranking minor secondary references and 90xxxx/170xxx/190xxx duplicates when
    #    a unique standard roster unit (100000 <= unit_id < 170000) exists.
    if _UNIT_NAME_FIELD in tfs:
        ud_rows = [r for r in rows if (str(r["source_table"]), str(r["field_path"])) == _UNIT_NAME_FIELD]
        ud_owners, _ud_unowned = _collect_owners(ud_rows, playable_units, entry_links)
        canon_uid = _resolve_canonical_owner(ud_owners)
        if canon_uid is not None:
            return _unit_dest(canon_uid, unit_stems)

    # 2. Dedicated field files (higher authority than secondary references & generic catalogs).
    if _VOICE_FIELD in tfs:
        return VOICE_ACTORS_REL_PATH, "VoiceActors", None
    if tfs & _PROFILE_DEDICATED_FIELDS:
        return PROFILES_REL_PATH, "Profiles", None
    if tfs & _LOCATION_FIELDS:
        return LOCATIONS_REL_PATH, "Locations", None

    # Reuse an existing primary destination, including genuinely shared core
    # keys. Otherwise the strongest catalog definition wins. Only narrow the
    # routing scope here. Conflict checks still see every member of the key.
    if len(rows) > 1 and any(table in _GAMEPLAY_TABLE_AUTHORITY_RANK for table, _ in tfs):
        core_rows = [r for r in rows if r["source_table"] not in _GAMEPLAY_TABLE_AUTHORITY_RANK]
        if any(not _is_secondary_ref_row(r) for r in core_rows):
            rows = core_rows
        else:
            rows = [min(rows, key=_row_authority_rank)]

    # 3. GuildHouse comments (Option G2): single-unit stays in Units/, shared/unowned -> GuildHouse_Shared.txt.
    if _GUILDHOUSE_FIELD in tfs:
        ruc_rows = [r for r in rows if (str(r["source_table"]), str(r["field_path"])) == _GUILDHOUSE_FIELD]
        other_primary = [
            r
            for r in rows
            if (str(r["source_table"]), str(r["field_path"])) != _GUILDHOUSE_FIELD
            and not _is_secondary_ref_row(r)
        ]
        if not other_primary:
            ruc_owners, has_unowned_ruc = _collect_owners(ruc_rows, playable_units, entry_links)
            if len(ruc_owners) == 1 and not has_unowned_ruc:
                return _unit_dest(next(iter(ruc_owners)), unit_stems)
            return GUILDHOUSE_SHARED_REL_PATH, "GuildHouse_Shared", None
        return SHARED_REL_PATH, "Shared", None

    # 4. Remaining tables, ignoring Tier-3 secondary references when deciding domain ownership.
    primary_rows = [r for r in rows if not _is_secondary_ref_row(r)]
    scope_rows = primary_rows if primary_rows else rows
    scope_tables = {str(r["source_table"]) for r in scope_rows}
    scope_tfs = {(str(r["source_table"]), str(r["field_path"])) for r in scope_rows}

    if scope_tables <= UNIT_OWNED_TABLES:
        owner_units, has_unowned = _collect_owners(scope_rows, playable_units, entry_links)
        if len(owner_units) == 1 and not has_unowned:
            return _unit_dest(next(iter(owner_units)), unit_stems)
        # Disambiguate guest/special duplicates on unit_data.comment via standard roster range.
        if scope_tfs == {_UNIT_COMMENT_FIELD}:
            canon_uid = _resolve_canonical_owner(owner_units)
            if canon_uid is not None:
                return _unit_dest(canon_uid, unit_stems)
        # Single-unit fallback for unit_profile.unit_name / unit_background.unit_name (e.g., typo variants).
        if scope_tfs <= {_UNIT_PROFILE_NAME_FIELD, _UNIT_BG_NAME_FIELD}:
            canon_uid = _resolve_canonical_owner(owner_units)
            if canon_uid is not None and not has_unowned:
                return _unit_dest(canon_uid, unit_stems)
            if _UNIT_BG_NAME_FIELD in scope_tfs and _UNIT_NAME_FIELD not in scope_tfs:
                return PROFILES_REL_PATH, "Profiles", None
        # Enemy-only skill_data rows route to Enemies.txt (PriconneBossDescFixup Rev 4 contract);
        # shared playable or mixed playable+enemy skills stay in Skills_Shared.txt.
        if scope_tables <= _SKILL_TABLES:
            if scope_tables == {"skill_data"} and all(_is_enemy_only_skill_row(r) for r in scope_rows):
                return ENEMIES_REL_PATH, "Enemies", None
            return SKILLS_SHARED_REL_PATH, "Skills_Shared", None
        return SHARED_REL_PATH, "Shared", None

    # Cross-table collision involving a unit-owned primary table and another primary catalog -> Z_Shared.txt.
    if scope_tables & UNIT_OWNED_TABLES:
        return SHARED_REL_PATH, "Shared", None

    # Non-unit catalog keys: single primary category -> 0_MasterDB/<Category>.txt, cross-category -> Z_Shared.txt.
    stems = {str(r["file_stem_hint"] or r["category"]).strip() for r in scope_rows}
    cats = {str(r["category"]) for r in scope_rows}
    if len(stems) == 1 and len(cats) == 1:
        stem = next(iter(stems))
        cat = next(iter(cats))
        return f"{MANAGED_ROOT}/{stem}.txt", cat, None
    return SHARED_REL_PATH, "Shared", None


def resolve_corpus_ownership(
    *,
    store: WorkspaceStore,
    allowed_statuses: list[str],
    pattern_rules: list[PatternRule] | None = None,
    verify_dotnet: bool = False,
    include_skill_action_regex: bool = False,
    include_skill_action_literals: bool = False,
    newline_strip: NewlineStripConfig | None = None,
    snapshot_info: WorkspaceSnapshotInfo | None = None,
    defer_manual_review_names: bool = False,
    populated_skill_units: set[int] | None = None,
    isolate_defects: bool = False,
    candidate_error=None,
) -> OwnershipPlan:
    """Compute corpus-wide key-level routing over ALL active DB entries + hard-fail conflict gate."""
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    active_snap = snapshot_info if snapshot_info is not None else inspect_latest_workspace_snapshot(store)
    is_v4 = active_snap is not None and active_snap.profile == GLOSSARY_PROFILE_V4

    unit_stems: dict[int, str] = {}
    playable_units: set[int] = set()
    for r in store.conn.execute("SELECT unit_id, file_stem FROM units").fetchall():
        uid = int(r["unit_id"])
        unit_stems[uid] = str(r["file_stem"])
    # Determine playable units from active SINGLE_UNIT entries + units table
    for r in store.conn.execute(
        "SELECT DISTINCT primary_unit_id FROM entries WHERE presence_status = 'ACTIVE' AND owner_scope = 'SINGLE_UNIT' AND primary_unit_id IS NOT NULL"
    ).fetchall():
        playable_units.add(int(r["primary_unit_id"]))

    entry_links: dict[str, set[int]] = defaultdict(set)
    for r in store.conn.execute("SELECT entry_id, unit_id FROM entry_unit_links").fetchall():
        entry_links[str(r["entry_id"])].add(int(r["unit_id"]))

    # Load ALL active entries (with optional translation) so key sharing is ALWAYS computed corpus-wide
    sa_lit_filter = (
        ""
        if include_skill_action_literals
        else "AND NOT (e.source_table = 'skill_action' AND e.field_path IN ('description', 'level_up_disp') AND e.export_mode != 'skill_action_regex')"
    )
    all_rows = [
        dict(r)
        for r in store.conn.execute(
            f"""
            SELECT
                e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
                e.folder_name, e.file_stem_hint, e.export_mode, e.owner_scope,
                e.primary_unit_id, e.decoded_jp, e.record_group_key, e.field_order,
                e.key_collapsed_sha, e.source_sha256, e.context_json, e.last_snapshot_id,
                t.validation_json, t.en_text, t.status AS tl_status, t.source_sha256 AS tl_source_sha256,
                t.origin AS tl_origin, t.origin_ref AS tl_origin_ref
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
              {sa_lit_filter}
            ORDER BY e.source_table, e.record_group_key, e.field_order, e.entry_id
            """
        ).fetchall()
    ]

    v4_meta_by_eid: dict[str, V4NameEntryMeta | None] = {}
    if is_v4:
        for r in all_rows:
            v4_meta_by_eid[str(r["entry_id"])] = parse_v4_name_entry_meta(r)

    allowed_set = set(allowed_statuses)
    approved_only_mode = allowed_set == {"APPROVED"}

    def _is_drifted(row: dict[str, Any]) -> bool:
        return str(row.get("tl_source_sha256") or "") != str(row["source_sha256"])

    def _effective_lhs_jp(row: dict[str, Any]) -> str:
        jp = str(row["decoded_jp"])
        if nl_cfg.should_strip_lhs(str(row["source_table"]), str(row["field_path"])):
            return strip_lhs_newlines(jp)
        return jp

    def _effective_ksha(row: dict[str, Any]) -> str:
        jp = str(row["decoded_jp"])
        if nl_cfg.should_strip_lhs(str(row["source_table"]), str(row["field_path"])):
            stripped = strip_lhs_newlines(jp)
            if stripped != jp:
                return compute_four_forms(stripped).trimmed_collapsed_sha
        return str(row["key_collapsed_sha"]) or compute_four_forms(jp).trimmed_collapsed_sha

    # Known translated literal shas (non-drifted eligible DB translations + indexed unmanaged corpus)
    known_literal_shas = compute_pattern_known_literal_shas(
        store.conn,
        allowed_statuses=allowed_statuses,
        newline_strip=nl_cfg,
    )

    from mimi.ops.isolation import effective_key_rank

    plan = OwnershipPlan()
    paths = {}
    rejected = set()

    def omit(ids, path, code, detail, preview=""):
        plan.isolated_items.append(dict(
            entry_ids=ids, rel_path=path, reason_code=code, reason_detail=detail,
            key_preview=preview, effective_ksha=plan.effective_keys.get(ids[0], ""),
        ))

    def partition(rows, path, boss=False):
        if not isolate_defects:
            return rows
        valid = []
        for row in rows:
            eid = row["entry_id"]
            paths[eid] = path
            error = candidate_error(path, row, None) if candidate_error else None
            if error or plan.ranks[eid] == 6:
                rejected.add(eid)
                omit([eid], path, *(error or ("UNVERIFIED", "Requires independent promotion")))
                continue
            valid.append(row)
        if not valid:
            return []
        best = min(plan.ranks[r["entry_id"]] for r in valid)
        winners = [r for r in valid if plan.ranks[r["entry_id"]] == best]
        def normalized(row):
            en = row["en_text"].strip()
            return format_boss_description_en(en) if boss else en
        values = {normalized(r) for r in winners}
        if len(values) > 1:
            return valid
        losers = [r["entry_id"] for r in valid if normalized(r) not in values]
        if losers:
            omit(losers, path, "CONFLICT_UNRESOLVABLE", "Higher precedence translation retained")
            plan.auto_repaired += 1
        return winners

    if isolate_defects:
        for row in all_rows:
            eid = row["entry_id"]
            plan.effective_keys[eid] = _effective_ksha(row)
            plan.ranks[eid] = effective_key_rank(row)
        rules = []
        for rule in pattern_rules or []:
            error = candidate_error(SHARED_REL_PATH, None, rule) if candidate_error else None
            if error:
                omit([rule.rule_id], SHARED_REL_PATH, *error)
            else:
                rules.append(rule)
        pattern_rules = rules

    pf: PatternPreflightResult = preflight_pattern_rules(
        store=store,
        rules=pattern_rules or [],
        known_literal_shas=known_literal_shas,
        verify_dotnet=verify_dotnet,
    )

    plan.covered_entry_ids = dict(pf.covered_entry_ids)
    plan.warnings.extend(pf.warnings)

    # Build FULL active literal groups BEFORE pattern-rule or status filtering so siblings remain visible
    all_literal_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    template_regex_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    regex_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped_sa_total = 0
    skipped_sa_eligible = 0

    for r in all_rows:
        if r["export_mode"] == "skill_action_regex":
            if str(r["entry_id"]) in pf.covered_entry_ids:
                continue
            if not include_skill_action_regex:
                skipped_sa_total += 1
                if r["tl_status"] in allowed_set and str(r["en_text"] or "").strip():
                    skipped_sa_eligible += 1
                continue
            regex_groups[str(r["decoded_jp"])].append(r)
        elif r["export_mode"] == "template_regex":
            template_regex_groups[str(r["decoded_jp"])].append(r)
        else:
            ksha = _effective_ksha(r)
            all_literal_groups[ksha].append(r)

    if not include_skill_action_regex and skipped_sa_total > 0:
        plan.warnings.append(
            f"Skipped {skipped_sa_total} skill_action_regex entry/entries "
            f"({skipped_sa_eligible} eligible at current min_status): "
            "skill_action regex export is disabled by default until multi-action "
            "_detailTextList assembly parity is verified; pass --include-skill-action-regex "
            "to opt in (see docs/ledger/PLUGINS_AND_SKILL_HOOKS.md)."
        )

    conflicts: list[ExportConflict] = []
    items_by_file: dict[str, list[RoutedItem]] = defaultdict(list)
    file_meta: dict[str, tuple[str, int | None]] = {}

    # Emit active curated pattern rules into Z_Shared.txt
    if pf.active_rules:
        plan.all_active_target_files.add(SHARED_REL_PATH)
        file_meta[SHARED_REL_PATH] = ("Shared", None)
        for rule in pf.active_rules:
            items_by_file[SHARED_REL_PATH].append(
                RoutedItem(
                    rel_path=SHARED_REL_PATH,
                    category="Shared",
                    unit_id=None,
                    kind="pattern_rule",
                    source_table=",".join(rule.target_tables),
                    field_path=rule.rule_id,
                    record_group_key=f"pattern|{rule.rule_id}",
                    field_order=999999,
                    decoded_jp=rule.pattern,
                    en_text=rule.replacement,
                    entry_ids=[eid for eid, rid in pf.covered_entry_ids.items() if rid == rule.rule_id],
                    pattern_rule=rule,
                )
            )

    def _is_protected_human(row: dict[str, Any]) -> bool:
        if row["entry_id"] in rejected:
            return False
        en_val = str(row.get("en_text") or "").strip()
        if not en_val or _is_drifted(row):
            return False
        st = str(row.get("tl_status") or "")
        if st == "APPROVED":
            return True
        if str(row.get("tl_origin") or "") == "human":
            if st == "REVIEWED":
                return True
            if st == "DRAFT" and not approved_only_mode:
                return True
        return False

    # Resolve literal groups against FULL active membership
    for _ksha, full_grp in all_literal_groups.items():
        uncovered_grp = [r for r in full_grp if str(r["entry_id"]) not in pf.covered_entry_ids]
        if not uncovered_grp:
            continue
        rel_path, cat, uid = _determine_key_destination(uncovered_grp, unit_stems, playable_units, entry_links)
        plan.all_active_target_files.add(rel_path)

        eligible: list[dict[str, Any]] = []
        for r in uncovered_grp:
            if r["tl_status"] not in allowed_set or not str(r["en_text"] or "").strip():
                continue
            if _is_drifted(r):
                plan.drifted_entries.append(
                    DriftedEntry(
                        entry_id=str(r["entry_id"]),
                        rel_path=rel_path,
                        category=cat,
                        unit_id=uid,
                        reason="Translation source_sha256 differs from active entry source_sha256",
                    )
                )
                continue
            eligible.append(r)

        if not eligible:
            continue

        is_boss_grp = is_boss_description_group(full_grp, newline_strip=nl_cfg)
        eligible = partition(eligible, rel_path, is_boss_grp)
        if not eligible:
            continue
        if is_boss_grp:
            distinct_ens = sorted(
                {format_boss_description_en(str(r["en_text"]).strip()) for r in eligible}
            )
        else:
            distinct_ens = sorted({str(r["en_text"]).strip() for r in eligible})
        if len(distinct_ens) > 1:
            conflicts.append(
                ExportConflict(
                    kind="literal",
                    key_preview=str(eligible[0]["decoded_jp"])[:80],
                    distinct_en=distinct_ens,
                    entry_ids=[str(r["entry_id"]) for r in eligible],
                    tables=sorted({f"{r['source_table']}.{r['field_path']}" for r in eligible}),
                    resolution_hint="Align all eligible translations for this shared key to a single EN value.",
                )
            )
            continue

        chosen_en = distinct_ens[0]
        full_tables = sorted({f"{r['source_table']}.{r['field_path']}" for r in full_grp})
        key_preview = str(eligible[0]["decoded_jp"])[:80]

        # Protected human divergence check across full_grp (incl. pattern-covered rows)
        divergent_protected = [
            r
            for r in full_grp
            if _is_protected_human(r)
            and (
                format_boss_description_en(str(r["en_text"]).strip())
                if is_boss_grp
                else str(r["en_text"]).strip()
            )
            != chosen_en
        ]
        if divergent_protected:
            prot_vals = sorted({str(r["en_text"]).strip() for r in divergent_protected})
            conflicts.append(
                ExportConflict(
                    kind="protected_human_conflict",
                    key_preview=key_preview,
                    distinct_en=sorted({chosen_en, *prot_vals}),
                    entry_ids=sorted({str(r["entry_id"]) for r in (*eligible, *divergent_protected)}),
                    tables=full_tables,
                    resolution_hint="Reconcile sibling translation with protected APPROVED/human row(s).",
                )
            )
            continue

        # v4 deterministic-name & manual-review constraints across full_grp
        if is_v4:
            nc = summarize_v4_key_name_constraints(full_grp, v4_meta_by_eid)
            if nc.reserved_candidates and (
                len(nc.reserved_candidates) > 1 or nc.reserved_candidates[0] != chosen_en
            ):
                hint = (
                    f"Align shared key translation to reserved candidate_en {nc.reserved_candidates[0]!r}."
                    if len(nc.reserved_candidates) == 1
                    else f"Conflicting reserved candidate_en values: {list(nc.reserved_candidates)}."
                )
                conflicts.append(
                    ExportConflict(
                        kind="v4_reserved_name_conflict",
                        key_preview=key_preview,
                        distinct_en=sorted({chosen_en, *nc.reserved_candidates}),
                        entry_ids=sorted({str(r["entry_id"]) for r in eligible} | set(nc.reserved_entry_ids)),
                        tables=full_tables,
                        resolution_hint=hint,
                    )
                )
                continue

            if nc.manual_review_entry_ids:
                by_eid = {str(r["entry_id"]): r for r in full_grp}
                unresolved_rev_ids = [
                    eid
                    for eid in nc.manual_review_entry_ids
                    if not (
                        eid in by_eid
                        and by_eid[eid]["tl_status"] == "APPROVED"
                        and not _is_drifted(by_eid[eid])
                        and str(by_eid[eid]["en_text"] or "").strip() == chosen_en
                    )
                ]
                if unresolved_rev_ids:
                    if defer_manual_review_names:
                        plan.warnings.append(
                            f"Deferred manual-review name key {key_preview!r} ({len(unresolved_rev_ids)} entry/entries)"
                        )
                        continue
                    sample_ids = ", ".join(unresolved_rev_ids[:5])
                    conflicts.append(
                        ExportConflict(
                            kind="v4_manual_review_name_conflict",
                            key_preview=key_preview,
                            distinct_en=[chosen_en],
                            entry_ids=sorted({str(r["entry_id"]) for r in eligible} | set(unresolved_rev_ids)),
                            tables=full_tables,
                            resolution_hint=f"Review and approve manual-review entry_id(s): {sample_ids} with matching EN {chosen_en!r}.",
                        )
                    )
                    continue

        rep = _select_authoritative_rep(
            uncovered_grp,
            playable_units=playable_units,
            entry_links=entry_links,
            canonical_uid=uid,
            rel_path=rel_path,
        )
        global_tag = ""
        if all(str(r.get("tl_origin") or "") == GLOBAL_MASTERDB_ORIGIN for r in eligible):
            tags = {
                str(r.get("tl_origin_ref") or "").split(":", 1)[0].strip()
                for r in eligible
            }
            if len(tags) == 1:
                candidate_tag = next(iter(tags))
                if GLOBAL_SOURCE_TAG_RE.fullmatch(candidate_tag):
                    global_tag = candidate_tag
        file_meta[rel_path] = (cat, uid)
        items_by_file[rel_path].append(
            RoutedItem(
                rel_path=rel_path,
                category=cat,
                unit_id=uid,
                kind="literal",
                source_table=str(rep["source_table"]),
                field_path=str(rep["field_path"]),
                record_group_key=str(rep["record_group_key"] or f"{rep['source_table']}|{rep['record_key']}"),
                field_order=int(rep["field_order"] or 0),
                decoded_jp=_effective_lhs_jp(rep),
                en_text=chosen_en,
                entry_ids=[str(r["entry_id"]) for r in eligible],
                source_categories=frozenset(str(r["category"]) for r in eligible),
                source_fields=frozenset(f"{r['source_table']}.{r['field_path']}" for r in eligible),
                is_deterministic_only=all(
                    str(r.get("tl_origin") or "") in ALL_DETERMINISTIC_ORIGINS for r in eligible
                ),
                global_source_tag=global_tag,
                enemy_skill_slots=(
                    _collect_enemy_skill_slots(uncovered_grp)
                    if str(rep["source_table"]) == "skill_data"
                    and all(_is_enemy_only_skill_row(r) for r in uncovered_grp if str(r["source_table"]) == "skill_data")
                    else ()
                ),
            )
        )

    # Resolve non-skill template_regex groups (runtime {0}/{1}/... templates)
    for tpl_jp, full_grp in template_regex_groups.items():
        uncovered_grp = [r for r in full_grp if str(r["entry_id"]) not in pf.covered_entry_ids]
        if not uncovered_grp:
            continue
        rel_path, cat, uid = _determine_key_destination(uncovered_grp, unit_stems, playable_units, entry_links)
        if rel_path == ENEMIES_REL_PATH:
            raise ValueError(
                f"template_regex is forbidden on literal-only {ENEMIES_REL_PATH}: {tpl_jp[:60]!r}"
            )
        plan.all_active_target_files.add(rel_path)

        eligible = []
        for r in uncovered_grp:
            if r["tl_status"] not in allowed_set or not str(r["en_text"] or "").strip():
                continue
            if _is_drifted(r):
                plan.drifted_entries.append(
                    DriftedEntry(
                        entry_id=str(r["entry_id"]),
                        rel_path=rel_path,
                        category=cat,
                        unit_id=uid,
                        reason="Translation source_sha256 differs from active entry source_sha256",
                    )
                )
                continue
            eligible.append(r)

        eligible = partition(eligible, rel_path)
        if not eligible:
            continue
        distinct_ens = sorted({str(r["en_text"]).strip() for r in eligible})
        if len(distinct_ens) > 1:
            conflicts.append(
                ExportConflict(
                    kind="template_regex",
                    key_preview=tpl_jp[:80],
                    distinct_en=distinct_ens,
                    entry_ids=[str(r["entry_id"]) for r in eligible],
                    tables=sorted({f"{r['source_table']}.{r['field_path']}" for r in eligible}),
                    resolution_hint="Align all eligible translations for this shared template_regex key to a single EN value.",
                )
            )
            continue

        chosen_en = distinct_ens[0]
        divergent_protected = [
            r for r in full_grp if _is_protected_human(r) and str(r["en_text"]).strip() != chosen_en
        ]
        if divergent_protected:
            prot_vals = sorted({str(r["en_text"]).strip() for r in divergent_protected})
            conflicts.append(
                ExportConflict(
                    kind="protected_human_conflict",
                    key_preview=tpl_jp[:80],
                    distinct_en=sorted({chosen_en, *prot_vals}),
                    entry_ids=sorted({str(r["entry_id"]) for r in (*eligible, *divergent_protected)}),
                    tables=sorted({f"{r['source_table']}.{r['field_path']}" for r in full_grp}),
                    resolution_hint="Reconcile sibling translation with protected APPROVED/human row(s).",
                )
            )
            continue

        rep = _select_authoritative_rep(
            uncovered_grp,
            playable_units=playable_units,
            entry_links=entry_links,
            canonical_uid=uid,
            rel_path=rel_path,
        )
        global_tag = ""
        if all(str(r.get("tl_origin") or "") == GLOBAL_MASTERDB_ORIGIN for r in eligible):
            tags = {
                str(r.get("tl_origin_ref") or "").split(":", 1)[0].strip()
                for r in eligible
            }
            if len(tags) == 1:
                candidate_tag = next(iter(tags))
                if GLOBAL_SOURCE_TAG_RE.fullmatch(candidate_tag):
                    global_tag = candidate_tag
        file_meta[rel_path] = (cat, uid)
        items_by_file[rel_path].append(
            RoutedItem(
                rel_path=rel_path,
                category=cat,
                unit_id=uid,
                kind="template_regex",
                source_table=str(rep["source_table"]),
                field_path=str(rep["field_path"]),
                record_group_key=str(rep["record_group_key"] or f"{rep['source_table']}|{rep['record_key']}"),
                field_order=int(rep["field_order"] or 0),
                decoded_jp=tpl_jp,
                en_text=chosen_en,
                entry_ids=[str(r["entry_id"]) for r in eligible],
                source_categories=frozenset(str(r["category"]) for r in eligible),
                source_fields=frozenset(f"{r['source_table']}.{r['field_path']}" for r in eligible),
                is_deterministic_only=all(
                    str(r.get("tl_origin") or "") in ALL_DETERMINISTIC_ORIGINS for r in eligible
                ),
                global_source_tag=global_tag,
                source_sha256=str(rep["source_sha256"]),
            )
        )

    # Resolve skill_action regex template groups
    for tpl_jp, grp in regex_groups.items():
        rel_path, cat, uid = _determine_key_destination(grp, unit_stems, playable_units, entry_links)
        plan.all_active_target_files.add(rel_path)

        eligible = []
        for r in grp:
            if r["tl_status"] not in allowed_set or not str(r["en_text"] or "").strip():
                continue
            if _is_drifted(r):
                plan.drifted_entries.append(
                    DriftedEntry(
                        entry_id=str(r["entry_id"]),
                        rel_path=rel_path,
                        category=cat,
                        unit_id=uid,
                        reason="Translation source_sha256 differs from active entry source_sha256",
                    )
                )
                continue
            eligible.append(r)

        eligible = partition(eligible, rel_path)
        if not eligible:
            continue
        distinct_ens = sorted({str(r["en_text"]).strip() for r in eligible})
        if len(distinct_ens) > 1:
            conflicts.append(
                ExportConflict(
                    kind="skill_action_regex",
                    key_preview=tpl_jp[:80],
                    distinct_en=distinct_ens,
                    entry_ids=[str(r["entry_id"]) for r in eligible],
                    tables=sorted({f"{r['source_table']}.{r['field_path']}" for r in eligible}),
                )
            )
            continue

        rep = _select_authoritative_rep(
            grp,
            playable_units=playable_units,
            entry_links=entry_links,
            canonical_uid=uid,
            rel_path=rel_path,
        )
        file_meta[rel_path] = (cat, uid)
        items_by_file[rel_path].append(
            RoutedItem(
                rel_path=rel_path,
                category=cat,
                unit_id=uid,
                kind="skill_action_regex",
                source_table=str(rep["source_table"]),
                field_path=str(rep["field_path"]),
                record_group_key=str(rep["record_group_key"] or f"{rep['source_table']}|{rep['record_key']}"),
                field_order=int(rep["field_order"] or 0),
                decoded_jp=tpl_jp,
                en_text=distinct_ens[0],
                entry_ids=[str(r["entry_id"]) for r in eligible],
                source_categories=frozenset(str(r["category"]) for r in eligible),
                is_deterministic_only=all(
                    str(r.get("tl_origin") or "") in ALL_DETERMINISTIC_ORIGINS for r in eligible
                ),
            )
        )

    if isolate_defects:
        for conflict in conflicts:
            omit(conflict.entry_ids, next((paths[e] for e in conflict.entry_ids if e in paths), ""),
                 "CONFLICT_UNRESOLVABLE", conflict.kind, conflict.key_preview)
        for drift in plan.drifted_entries:
            omit([drift.entry_id], drift.rel_path, "SOURCE_DRIFT", drift.reason)
        plan.drifted_entries.clear()
    elif conflicts:
        raise ExportConflictError(conflicts)

    # Canonical playable units permanently retain their own Units/<Unit>_<ID>.txt file
    # (sparse-unit folding into Z_Shared.txt is intentionally disabled).
    _ = populated_skill_units

    # Deterministic per-file ordering guaranteeing zero repeated '// --- ... ---' headers:
    # - Field-sectioned files (Units/, VoiceActors, Profiles, Locations, Skills_Shared,
    #   GuildHouse_Shared, Z_Shared): group strictly by (kind, table_order, field_order,
    #   source_table, field_path) before record_group_key; regexes specific->general
    #   (first-match-wins XUAT order).
    # - Table-sectioned catalogs: group literals strictly by (table_order, source_table)
    #   before record_group_key so each table header appears once while keeping sibling
    #   fields paired per record; template_regex items group by (source_table, field_path)
    #   ordered specific->general.
    _kind_rank = {
        "literal": 0,
        "pattern_rule": 1,
        "template_regex": 2,
        "skill_action_regex": 3,
    }
    for rel_path, items in items_by_file.items():
        if is_field_sectioned_path(rel_path):
            items.sort(
                key=lambda x: (
                    _kind_rank.get(x.kind, 9),
                    0 if x.kind == "pattern_rule" else (x.field_order // 1000),
                    0 if x.kind == "pattern_rule" else x.field_order,
                    "" if x.kind == "pattern_rule" else x.source_table,
                    "" if x.kind == "pattern_rule" else x.field_path,
                    pattern_specificity_key(x.decoded_jp)
                    if x.kind != "literal"
                    else (0, 0, 0, ""),
                    _group_sort_key(x.record_group_key),
                    x.decoded_jp,
                )
            )
        else:
            items.sort(
                key=lambda x: (
                    _kind_rank.get(x.kind, 9),
                    0 if x.kind == "pattern_rule" else (x.field_order // 1000),
                    "" if x.kind == "pattern_rule" else x.source_table,
                    x.field_path if x.kind in ("template_regex", "skill_action_regex") else "",
                    pattern_specificity_key(x.decoded_jp)
                    if x.kind != "literal"
                    else (0, 0, 0, ""),
                    _group_sort_key(x.record_group_key),
                    x.field_order,
                    x.decoded_jp,
                )
            )

    plan.items_by_file = dict(items_by_file)
    plan.file_meta = file_meta
    return plan
