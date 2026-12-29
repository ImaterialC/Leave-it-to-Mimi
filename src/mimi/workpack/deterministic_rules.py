"""Field-scoped whole-string rewrites for extracted literals only."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from mimi.config import Lexicon, load_lexicon

RULE_VERSION = "literal:v2"
RULE_DIGEST = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class Literal:
    family: str
    text: str
    base: str = ""
    unit: bool = False
    units: tuple[str, ...] = ()

    chain: str = ""
    atom: bool = False

    @property
    def rule_class(self) -> int:
        return 4 if self.units else 3 if self.atom else 2 if self.base else 1

    def resolve(self, names: dict[str, str], bases: dict[str, str]) -> str | None:
        if self.chain:
            parsed = _shadow_effect(self.chain, names)
            return parsed.resolve(names, bases) if parsed else None
        if self.units:
            if not all(names.get(name) for name in self.units):
                return None
            return self.text.format(*(names[name] for name in self.units))
        if not self.base:
            return self.text
        value = (names if self.unit else bases).get(self.base)
        return self.text.replace("@", value) if value and self.text.count("@") == 1 else None


# The first capture of a base/unit rule is a lookup key, never copied to English.
_RULES = defaultdict(list)


def _rule(family, fields, pattern, text, source=""):
    for field in fields.split():
        _RULES[field].append((family, re.compile(pattern, re.ASCII), text, source))


_rule("chara_story_episode", "chara_story_status.unlock_story_name",
      r"(.+)のエピソード第([0-9]+)話", "@'s Episode {1}", "unit")
_rule("tower_story_episode", "tower_story_detail.title",
      r"ルナの塔 第([0-9]+)章 第([0-9]+)話", "Tower of Luna Ch. {0} Ep. {1}")
_rule("tower_story_opening", "tower_story_detail.title",
      r"ルナの塔 第([0-9]+)章 オープニング", "Tower of Luna Ch. {0} Opening")
_rule("quest_stage_area_num", "hatsune_quest.quest_name shiori_quest.quest_name quest_data.quest_name",
      r"(.+) ([0-9]+)-([0-9]+)", "@ {1}-{2}", "base")
_rule("mission_main_quest_clear", "stationary_mission_data.description limited_mission_detail.description",
      r"メインクエスト([0-9]+)-([0-9]+) \((NORMAL|HARD|VERY HARD)\)をクリアしよう",
      "Clear Main Quest {0}-{1} ({2})")
_rule("mission_clear_rank_stars", "stationary_mission_data.description",
      r"クリアランクの☆を([2-9]|[1-9][0-9]+)個集めよう", "Gather {0} clear rank stars")
_rule("talent_deep_fire", "talent_quest_data.quest_name",
      r"紅焔の深域([0-9]+)-([0-9]+)", "Crimson Flame Depths {0}-{1}")
_rule("talent_deep_water", "talent_quest_data.quest_name",
      r"蒼波の深域([0-9]+)-([0-9]+)", "Azure Wave Depths {0}-{1}")
_rule("talent_deep_wind", "talent_quest_data.quest_name",
      r"翠嵐の深域([0-9]+)-([0-9]+)", "Jade Storm Depths {0}-{1}")
_rule("talent_deep_light", "talent_quest_data.quest_name",
      r"珀天の深域([0-9]+)-([0-9]+)", "Amber Sky Depths {0}-{1}")
_rule("talent_deep_dark", "talent_quest_data.quest_name",
      r"紫冥の深域([0-9]+)-([0-9]+)", "Violet Abyss Depths {0}-{1}")
_rule("mission_sp_boss_hp", "hatsune_special_mission_data.description",
      r"スペシャルバトルのボスのHPを([0-9]+)まで減らそう", "Reduce the Special Battle boss's HP to {0}")
_rule("mission_sp_boss_hp_en", "hatsune_special_mission_data.description",
      r"SPECIALのボスのHPを([0-9]+)まで減らそう", "Reduce the SPECIAL boss's HP to {0}")
_rule("story_part_ch_ep", "story_detail.title",
      r"第([0-9]+)部 第([0-9]+)章 第([0-9]+)話", "Part {0} Chapter {1} Episode {2}")
_rule("story_ch_ep", "story_detail.title",
      r"第([0-9]+)章 第([0-9]+)話", "Chapter {0} Episode {1}")
_rule("story_part_ch_interlude", "story_detail.title",
      r"第([0-9]+)部 第([0-9]+)章 幕間", "Part {0} Chapter {1} Interlude")
_rule("story_date_num", "story_detail.sub_title",
      r"([0-9]+)月([0-9]+)日のストーリー([0-9]+)", "{0}/{1} Story {2}")
_rule("story_date_plain", "story_detail.sub_title",
      r"([0-9]+)月([0-9]+)日のストーリー", "{0}/{1} Story")
_rule("story_anniv_ordinal", "story_detail.title",
      r"([0-9]+)(st|nd|rd|th) Anniversary 第([0-9]+)話", "{0}{1} Anniversary Episode {2}")
_rule("story_anniv_half", "story_detail.title",
      r"([0-9]+\.[0-9]+) Year Anniversary 第([0-9]+)話", "{0} Year Anniversary Episode {1}")
_rule("story_elysion_ep", "story_detail.title",
      r"終炎のエリュシオン 第([0-9]+)話", "Elysion of the Final Flame Episode {0}")
_rule("story_dungeon_ep", "story_detail.title",
      r"ダンジョン 第([0-9]+)話", "Dungeon Episode {0}")
_rule("mission_luna_floor", "stationary_mission_data.description",
      r"ルナの塔([0-9]+)階をクリアしよう", "Clear Floor {0} of the Tower of Luna")
_rule("mission_luna_floor_ex", "stationary_mission_data.description",
      r"ルナの塔([0-9]+)階EXクエストをクリアしよう", "Clear Floor {0}'s EX Quest in the Tower of Luna")
_rule("mission_pk_nodes", "knight_mission_data.description",
      r"ノードを([2-9]|[1-9][0-9]+)個強化完了しよう", "Finish enhancing {0} nodes")
_rule("mission_pk_elem_fire", "knight_mission_data.description",
      r"火属性の属性レベルを([0-9]+)まで上げよう", "Raise Fire Attribute Level to {0}")
_rule("mission_pk_elem_water", "knight_mission_data.description",
      r"水属性の属性レベルを([0-9]+)まで上げよう", "Raise Water Attribute Level to {0}")
_rule("mission_pk_elem_wind", "knight_mission_data.description",
      r"風属性の属性レベルを([0-9]+)まで上げよう", "Raise Wind Attribute Level to {0}")
_rule("mission_pk_elem_light", "knight_mission_data.description",
      r"光属性の属性レベルを([0-9]+)まで上げよう", "Raise Light Attribute Level to {0}")
_rule("mission_pk_elem_dark", "knight_mission_data.description",
      r"闇属性の属性レベルを([0-9]+)まで上げよう", "Raise Dark Attribute Level to {0}")
_rule("mission_pk_rank", "knight_mission_data.description",
      r"プリンセスナイトRANK([0-9]+)を達成しよう", "Reach Princess Knight Rank {0}")
_rule("mission_chara_rank", "stationary_mission_data.description",
      r"([2-9]|[1-9][0-9]+)キャラをRANK([0-9]+)にしよう", "Raise {0} characters to Rank {1}")
_rule("mission_chara_recruit", "stationary_mission_data.description",
      r"([2-9]|[1-9][0-9]+)キャラ獲得しよう", "Recruit a total of {0} characters")
_rule("mission_player_lv",
      "campaign_mission_data.description emblem_mission_data.description stationary_mission_data.description",
      r"プレイヤーLvを([0-9]+)にしよう", "Reach Player Level {0}")
_rule("content_release_main_normal", "content_release_data.dialog limited_mission_move_view.notification",
      r"メインクエスト([0-9]+)-([0-9]+)（NORMAL）クリアで解放", "To unlock, clear Main Quest {0}-{1} (NORMAL)")
_rule("mission_main_story_part_ch", "limited_mission_detail.description",
      r"メインストーリー第([0-9]+)部第([0-9]+)章をすべて閲覧しよう",
      "Read all of Main Story Part {0} Chapter {1}")
_rule("mission_main_story_ch", "limited_mission_detail.description",
      r"メインストーリー第([0-9]+)章をすべて閲覧しよう", "Read all of Main Story Chapter {0}")
_rule("mission_stars_total", "dome_mission_data.description hunt_mission_data.description",
      r"★を累計([2-9]|[1-9][0-9]+)個獲得しよう", "Collect a total of {0} ★")
_rule("mission_coop_players", "stationary_mission_data.description",
      r"([2-9]|[1-9][0-9]+)人のプレイヤーと共闘をクリアしよう", "Clear a Co-op Quest with {0} players")
_rule("training_mana_lv", "training_quest_data.quest_name",
      r"マナクエストLv([0-9]+)", "Mana Quest Lv. {0}")
_rule("training_exp_lv", "training_quest_data.quest_name",
      r"経験値クエストLv([0-9]+)", "EXP Quest Lv. {0}")
_rule("mission_event_quest_normal",
      "hatsune_stationary_mission_data.description shiori_stationary_mission_data.description",
      r"イベントクエスト([0-9]+)-([0-9]+) (?:\(NORMAL\)|（NORMAL）)をクリアしよう",
      "Clear Event Quest {0}-{1} (NORMAL)")
_rule("mission_event_quest_normal_part1",
      "hatsune_stationary_mission_data.description shiori_stationary_mission_data.description",
      r"イベントクエスト([0-9]+)-([0-9]+) (?:\(NORMAL\)|（NORMAL）)前編をクリアしよう",
      "Clear Event Quest {0}-{1} (NORMAL) Part 1")
_rule("mission_event_quest_normal_part2",
      "hatsune_stationary_mission_data.description shiori_stationary_mission_data.description",
      r"イベントクエスト([0-9]+)-([0-9]+) (?:\(NORMAL\)|（NORMAL）)後編をクリアしよう",
      "Clear Event Quest {0}-{1} (NORMAL) Part 2")
_rule("mission_seven_quest_normal", "seven_common_mission_data.description",
      r"イベントクエスト N-([0-9]+)をクリアしよう", "Clear Event Quest N-{0}")
_rule("mission_seven_quest_normal_part1", "seven_common_mission_data.description",
      r"イベント前編クエスト N-([0-9]+)をクリアしよう", "Clear Event Part 1 Quest N-{0}")
_rule("mission_seven_quest_normal_part2", "seven_common_mission_data.description",
      r"イベント後編クエスト N-([0-9]+)をクリアしよう", "Clear Event Part 2 Quest N-{0}")
_rule("bsm_parts_bonus_hp", "bsm_parts_bonus.description",
      r"(.+)に<1>HP\+([0-9]+)%", "@: <1>HP +{1}%", "base")
_rule("bsm_parts_bonus_atk", "bsm_parts_bonus.description",
      r"(.+)に<0>攻撃力\+([0-9]+)%", "@: <0>ATK +{1}%", "base")
_rule("minigame_total_score_pt",
      "asm_memory_gauge.completion_detail nbb_score_reward.detail taq_rewards.mission_detail",
      r"累計スコアを([0-9]+)pt 獲得しよう", "Earn a total score of {0} pt")
_rule("minigame_total_score_plain",
      "sjr_reward.mission_detail ttk_reward.mission_detail srt_reward.mission_detail "
      "pkb_reward.mission_detail kmk_reward.mission_detail",
      r"スコアを累計で([0-9]+)獲得しよう", "Achieve a total score of {0}")
_rule("minigame_archive_unlock",
      "asm_archive_completion_reward.completion_detail taq_completion_rewards.mission_detail",
      r"アーカイブを([0-9]+)%（([2-9]|[1-9][0-9]+)問）解放しよう",
      "Unlock {0}% of the Archive ({1} questions)")
_rule("bsm_mission_bp_total", "bsm_mission.description",
      r"バトルポイントを累計([2-9]|[1-9][0-9]+)pt獲得しよう", "Earn a total of {0} Battle Points")

_item = "item_data.item_name"
_desc = "item_data.description"
_equipment = "equipment_data.equipment_name"
_rule("fragment", _equipment + " " + _item, r"(.+)（欠片）", "@ (Fragment)", "base")
_rule("blueprint", _equipment, r"(.+)の設計図", "@ Blueprint", "base")
_rule("fragment_desc", "equipment_data.description", r"「(.+)」の\n?欠片。", "@ Fragment.", "base")
_rule("blueprint_desc", "equipment_data.description", r"「(.+)」の\n?設計図。", "@ Blueprint.", "base")
_rule("recipe", _desc, r"料理のレシピ。「([^「」]+)」がマイルショップに並ぶようになる。",
      "A recipe that makes @ available in the Rupie Shop.", "base")
_rule("memory_ticket", _item, r"(.+)のメモリーピース交換チケット", "@ Memory Shard Exchange Ticket", "unit")
_rule("memory", _item, r"(.+)のメモリーピース", "@ Memory Shard", "unit")
_rule("pure_memory", _item, r"(.+)のピュアメモリーピース", "@ Pure Memory Shard", "unit")
_rule("ring", _item, r"(.+)専用リング", "@'s Ring", "unit")
_rule("sphere", _item, r"(.+)専用スフィア / Lv([0-9]+)", "@ Growsphere / Lv. {1}", "unit")
_rule("memory_desc", _desc, r"(.+)の記憶の欠片が封印されたアイテム。一定数集めると、キャラの秘められた力を解き放つ。",
      "Contains a fragment of @'s memories. Collect enough to unlock the character's hidden power.", "unit")
_rule("pure_memory_desc", _desc,
      r"(.+)の純真なる記憶の断片が封印されたアイテム。一定数集めると、キャラの最奥に秘められた真の力を解き放つ。",
      "Contains a fragment of @'s pure memories. Collect enough to unlock the character's true power.",
      "unit")
_rule("ring_desc", _desc,
      r"(.+)の力の極限を超えて引き上げるとされる指輪。装備するとプレイヤーLvを超えてキャラLv限界突破が可能。",
      "A ring that lets @ surpass their limits. Equip it to raise the character level cap above your "
      "player level.", "unit")
_rule("sphere_desc", _desc,
      r"(.+)専用のグロウスフィア。キャラのステータスをLv([0-9]+)/RANK([0-9]+)まで強化できる。",
      "A Growsphere exclusively for @. Enhances stats up to Lv. {1} and Rank {2}.", "unit")
_rule("birthday", "birthday_login_bonus_data.name", r"(.+)「バースデーストーリー」", "@'s Birthday Story", "unit")
_rule("plush", "room_item.name", r"プリぐるみ（(.+)）", "Pri-gurumi (@)", "unit")
_rule("ascension", "rarity_6_quest_data.quest_name", r"(.+)の解放クエスト", "@'s Ascension Quest", "unit")
_rule("intimacy", "dear_story_detail.title", r"(.+)との信頼度エピソード", "@'s Intimacy Story", "unit")
_rule("album_bond", "album_production_list.title", r"絆ランク演出([0-9]+)", "Bond Rank Scene {0}")
_rule("album_unlock", "album_production_list.title", r"解放演出([0-9]+)", "Unlock Scene {0}")
_rule("album_star", "album_production_list.title", r"★([0-9]+)才能開花演出", "{0}★ Ascension Scene")
_rule("episode", "story_detail.title event_story_detail.title seven_story_data.title tower_story_detail.title",
      r"([\s\S]+) 第([0-9]+)話", "@ Episode {1}", "base")
_rule("story_opening", "event_story_detail.title seven_story_data.title",
      r"([\s\S]+) オープニング", "@ Opening", "base")
_rule("story_ending", "event_story_detail.title seven_story_data.title",
      r"([\s\S]+) エンディング", "@ Ending", "base")
_rule("first_dream", "nyd_story_data.title", r"(.+)の初夢", "@'s First Dream of the Year", "unit")
for _table, _jp, _en in (
    ("asb", r"(\d+)番目のメッセージ", "Message {0}"),
    ("lsv", r"みゅ～ちゃんすくすく日記その(\d+)", "Myu's Growth Diary {0}"),
    ("svd", r"絵日記その(\d+)", "Picture Diary {0}"),
    ("ske", r"絆ダイアリーその(\d+)", "Bond Diary {0}"),
    ("bmy", r"？？？の美しさ　その(\d+)", "The Beauty of ???, Part {0}"),
    ("mme", r"オクトーの追想　その(\d+)", "Octo's Recollections, Part {0}"),
):
    _rule(_table + "_story", _table + "_story_data.title", _jp, _en)

_unit_missions = "emblem_mission_data.description limited_mission_detail.description"
_rule("unit_recruit", _unit_missions, r"(.+)を仲間にしよう", "Recruit @", "unit")
_rule("unit_stars", _unit_missions, r"(.+)を★([0-9]+)にしよう", "Raise @ to {1}★", "unit")
_rule("unit_level", _unit_missions, r"(.+)をLv([0-9]+)にしよう", "Raise @ to Lv. {1}", "unit")
_rule("unit_rank", _unit_missions, r"([^0-9]+)をRANK([0-9]+)にしよう", "Raise @ to Rank {1}", "unit")
_rule("unit_bond", _unit_missions, r"(.+)の絆ランクを([0-9]+)にしよう", "Raise @'s Bond Rank to {1}", "unit")
_event = "hatsune_stationary_mission_data.description shiori_stationary_mission_data.description"
_rule("event_hard", _event, r"イベントクエスト([0-9]+)-([0-9]+) (?:（HARD）|\(HARD\))をクリアしよう",
      "Clear Event Quest {0}-{1} (HARD)")
_rule("event_reset", _event, r"討伐証交換の報酬ラインナップを([0-9]+)回リセットしよう",
      "Reset the Victory Medal reward lineup {0} times")
_rule("boss_emblem", "emblem_data.emblem_name", r"(.+?)(VERY HARD|HARD|NORMAL|EASY|SPECIAL)討伐！",
      "@ ({1}) Defeated!", "base")
for _jp, _en in (
    ("全難易度共通", "any difficulty"), ("NORMAL、HARD共通", "NORMAL or HARD"),
    ("EXを除く", "excluding EX"), ("EX・EX＋を除く", "excluding EX and EX+"),
    ("VERY HARD限定", "VERY HARD only"), ("NORMAL限定", "NORMAL only"), ("HARD限定", "HARD only"),
):
    _rule("boss_kills", _event, r"(.+)を([0-9]+)体倒そう *(?:（" + _jp + r"）|\(" + _jp + r"\))",
          "Defeat @ {1} times (" + _en + ")", "base")
_rule("boss_hp", "hatsune_special_mission_data.description", r"(.+)のHPを([0-9]+)まで減らそう",
      "Reduce @'s HP to {1}", "base")
_stationary = "stationary_mission_data.description"
_rule("sanctum", _stationary, r"聖跡調査クエストLv([0-9]+)をクリアしよう", "Clear Sanctum Survey Lv. {0}")
_rule("temple", _stationary, r"神殿調査クエストLv([0-9]+)をクリアしよう", "Clear Temple Trek Lv. {0}")
_rule("dungeon", _stationary, r"ダンジョン「([^「」]+)」を制覇しよう", "Conquer the @ dungeon", "base")
for _jp, _en in (("バトル", "Battle"), ("プリンセス", "Princess")):
    _rule("arena", _stationary + " emblem_mission_data.description",
          _jp + r"アリーナで([0-9]+)(?:回勝利|勝)しよう", "Win {0} battles in the " + _en + " Arena")
for _family, _pattern, _text, _source in _RULES["talent_quest_data.quest_name"]:
    _rule("deep_clear", _stationary, _pattern.pattern + "をクリアしよう", "Clear " + _text)
for _jp, _en in (("以上", " or higher"), ("", "")):
    _rule("labyrinth_guild", "labyrinth_mission.description", r"【([^】]+)】難易度(\d+)" + _jp + r"で(\d+)回クリアしよう",
          "[@] Clear Difficulty {1}" + _en + " {2} times", "base")

_tdf_name = "tdf_battle_effect.effect_name"
_rule("tdf_add_shadow", _tdf_name, r"シャドウ([0-9０-９]+)体追加", "Add {0} Shadows")
_rule("tdf_add_monster", _tdf_name, r"モンスター([0-9０-９]+)体追加", "Add {0} Monsters")
_rule("tdf_shadow_star", _tdf_name, r"シャドウ★([0-9０-９]+)化", "Shadow {0}★")
_rule("tdf_shadow_boost", _tdf_name, r"シャドウ強化", "Shadow Strengthening")

_rule("mastery_slot", "unit_role_mastery_slot_data.name", r"【(.+)】(.+)Lv(\d+)", "[{0}] {1} Lv. {2}", "role")
_rule("mastery_item", _item, r"【(.+)】(.+)マスタリーLv(\d+)", "[{0}] {1} Mastery Lv. {2}", "role")
_rule("mastery_desc", _desc, r"(.+)ロールのマスタリー強化用素材。(.+)の強化に使用できる。",
      "Material for enhancing {1} in {0} Mastery.", "role")
_rule("mastery_mission", "knight_mission_data.description", r"(.+)のマスタリー(\d+)ヵ所をレベル(\d+)以上にしよう",
      "Raise {1} {0} Mastery slots to Lv. {2} or higher", "role")
_rule("mastery_all", _item, r"オールマスタリーLv(\d+)", "All Mastery Lv. {0}")
_gacha = "gacha_data.description gacha_data.description_sp"
for _jp, _en in (("限定", "Limited"), ("新キャラ", "New")):
    _rule("gacha", _gacha, _jp + r"「([^「」]+)」登場！\n?期間中出現率UP！",
          _en + " character @ is here! Increased draw rates for a limited time!", "unit")
    _rule("gacha", _gacha, _jp + r"「([^「」]+)」登場！", _en + " character @ is here!", "unit")
_rule("gacha_rate", _gacha, r"★(\d+)キャラ出現率(\d+)倍\n限定「([^「」]+)」出現率UP！",
      "{1}x draw rate for {0}★ characters!\nIncreased rates for limited character @!", "banner")

_rule("guild_sign", "labyrinth_summon_unit.name", r"【([^】]+)】のセレクトサイン", "[@] Select Sign", "base")
_rule("role_sign", "labyrinth_summon_unit.name", r"(.+)ロールのセレクトサイン", "{0} Select Sign", "role")

_RAID = {"sre_mission_data.description", "legion_mission_data.description", "mre_mission_data.description"}
TARGET_FIELDS = frozenset(_RULES) | _RAID | {"tdf_battle_effect.description"}
_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


_SHADOW = "のシャドウ"
_ACTION = re.compile(r"([^\n。]+)のシャドウ(が追加される|が★[6６]にな\n?る|に専用装備([12１２]?)が追加される)")


def _subjects(text: str, names: dict[str, str] | None) -> tuple[str, ...] | None:
    # A suffix can be shared or repeated on every name. Never discard empty tokens.
    repeated = _SHADOW in text
    if re.search(r"^[、と]|[、と]$|[、と]{2}|[\r\n\t]", text):
        return None
    ends = [i for i, ch in enumerate(text) if ch in "、と"] + [len(text)]

    @cache
    def parse(start, remaining):
        if not remaining:
            return ()
        results = []
        for end in reversed(ends):
            if end <= start:
                continue
            part = text[start:end]
            if repeated and end != len(text):
                if not part.endswith(_SHADOW):
                    continue
                part = part.removesuffix(_SHADOW)
            if not part or part != part.strip() or _SHADOW in part or "、" in part:
                continue
            if names is None:
                if "と" in part:
                    continue
            elif not names.get(part):
                continue
            tails = ((),) if end == len(text) else parse(end + 1, remaining - 1)
            for tail in tails:
                results.append((part, *tail))
                if len(results) == 2:
                    return tuple(results)
        return tuple(results)

    parses = parse(0, 6)
    return parses[0] if len(parses) == 1 else None


def _shadow_effect(jp: str, names: dict[str, str] | None = None) -> Literal | None:
    if len(jp) > 2048 or "\r" in jp:
        return None
    sentences = []
    units = []
    for index, sentence in enumerate(jp.removesuffix("。").split("。")):
        lf = index and sentence.startswith("\n")
        match = _ACTION.fullmatch(sentence[1:] if lf else sentence)
        if not match or len(match[1]) > 256:
            return None
        group = _subjects(match[1], names)
        if not group:
            return None
        slots = ["{" + str(len(units) + i) + "}" for i in range(len(group))]
        units.extend(group)
        who = ", ".join(slots[:-1]) + " and " + slots[-1] if len(slots) > 1 else slots[0]
        noun = "Shadow" if len(group) == 1 else "Shadows"
        if match[3] is not None:
            number = (" " + match[3].translate(_DIGITS)) if match[3] else ""
            line = f"Give Unique Equipment{number} to the {noun} of {who}."
        elif "★" in match[2]:
            line = f"Raise the {noun} of {who} to 6★."
        else:
            line = f"Add the {noun} of {who}."
        sentences.append(("\n" if lf else " " if index else "") + line)
    return Literal("shadow_effect", "".join(sentences), units=tuple(units), chain=jp if names is None else "")


# Count slot and its two permitted noun forms, never an English post-pass.
_COUNTS = {
    "event_reset": (0, "time", "times"), "boss_kills": (1, "time", "times"),
    "arena": (0, "battle", "battles"), "labyrinth_guild": (2, "time", "times"),
    "mastery_mission": (1, "slot", "slots"), "tdf_add_shadow": (0, "Shadow", "Shadows"),
    "tdf_add_monster": (0, "Monster", "Monsters"),
}


def match_literal(field: str, jp: str, *, names: dict[str, str] | None = None,
                  lexicon: Lexicon | None = None) -> Literal | None:
    jp = jp.strip()
    if field == "tdf_battle_effect.description":
        return _shadow_effect(jp, names)
    if field not in TARGET_FIELDS:
        return None
    view = jp.translate(_DIGITS)
    if field in _RAID:
        hit = re.fullmatch(r"(.+)に(累積|累計|1度のバトルで)(?:([0-9]{1,12})億)?(?:([0-9]{1,12})万)?ダメージ与えよう", view)
        if hit and (hit[3] or hit[4]):
            if hit[3] and hit[4] and int(hit[4]) >= 10_000:
                return None
            amount = int(hit[3] or 0) * 100_000_000 + int(hit[4] or 0) * 10_000
            when = "in one battle" if "バトル" in hit[2] else "in total"
            return Literal("raid_damage", f"Deal {amount:,} damage to @ {when}", jp[:hit.end(1)])
    for family, pattern, template, source in _RULES.get(field, ()):
        match = pattern.fullmatch(view)
        if not match:
            continue
        args = list(match.groups())
        base = ""
        if source in ("unit", "base", "banner"):
            start, end = match.span(len(args) if source == "banner" else 1)
            base = jp[start:end]
            if not base or base.strip() != base:
                return None
        if source == "role":
            lexicon = lexicon or load_lexicon()
            kinds = ("role", "effect") if family in ("mastery_item", "mastery_desc", "mastery_slot") else ("role",)
            for i, kind in enumerate(kinds):
                value = lexicon.lookup(field, kind, args[i])
                if not isinstance(value, str) or args[i].strip() != args[i]:
                    return None
                args[i] = value
        if family.startswith("story_date"):
            month, day = (int(x.lstrip("0")[:3] or 0) for x in args[:2])
            if not 1 <= month <= 12 or not 1 <= day <= (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]:
                return None
        if family == "story_anniv_ordinal":
            n = int(args[0][-2:])
            suffix = "th" if 11 <= n <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
            if args[1] != suffix:
                return None
        if family in _COUNTS:
            slot, singular, plural = _COUNTS[family]
            if args[slot].lstrip("0") == "1":
                template = template.replace(" " + plural, " " + singular, 1)
        return Literal(family, template.format(*args), base, source in ("unit", "banner"), atom=source == "role")
    return None
