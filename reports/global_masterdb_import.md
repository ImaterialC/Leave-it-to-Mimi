# Global MasterDB Import Report

- **Source Tag:** `global_master.db_20230330`
- **Dry Run:** `False`
- **Snapshot ID:** `1`
- **Global EN DB:** `D:\Leave-it-to-Mimi\GlobalMasterData\20230330\redive_en_mask.db`
- **Archive JP Ref DB:** `D:\Leave-it-to-Mimi\GlobalMasterData\20230220\redive_jp_mask10025900_CB36.db`

## Summary

| Metric | Count |
|---|---:|
| PK-matched eligible candidates | 34,464 |
| Imported / updated (PK) | 30,158 |
| Propagated to `key_collapsed_sha` siblings | 28,510 |
| Overrode existing AI/seed/draft rows | 0 |
| Already current (idempotent skip) | 0 |
| Entries normalized by glossary swap | 272 (276 replacement(s)) |
| Kept Global wording after failed swap | 3 |
| Cosmetic JP drift allowed | 202 |
| Skipped: semantic JP-revamp drift | 220 |
| Skipped: confirmed Global quality exclusions | 145 |
| Reverted prior excluded `global_masterdb` rows | 0 |
| Skipped: internal Global shared-key conflict | 117 |
| Skipped: protected APPROVED/human conflict | 3,411 |
| Skipped: v4 reserved/manual-review name constraint | 0 |
| Skipped: technical validation error | 54 |

## Written Entries by Field

| Field | Count |
|---|---:|
| `enemy_parameter.name_jp` | 14,281 |
| `room_unit_comments.description` | 3,615 |
| `album_production_list.title` | 3,224 |
| `album_voice_list.title` | 3,182 |
| `hatsune_stationary_mission_data.description` | 2,739 |
| `tower_enemy_parameter.name` | 1,700 |
| `hatsune_quest.quest_name` | 1,622 |
| `shiori_stationary_mission_data.description` | 1,615 |
| `unit_comments.description` | 1,383 |
| `gacha_data.gacha_name` | 1,360 |
| `labyrinth_enemy_parameter.name` | 1,286 |
| `story_detail.sub_title` | 1,016 |
| `gacha_data.description` | 1,002 |
| `story_detail.title` | 999 |
| `talent_quest_enemy_parameter.name` | 935 |
| `hatsune_description.description` | 896 |
| `stationary_mission_data.description` | 874 |
| `unit_enemy_data.unit_name` | 816 |
| `shiori_quest.quest_name` | 729 |
| `skill_data.name` | 682 |
| `notif_data.comment` | 665 |
| `chara_story_status.unlock_story_name` | 625 |
| `quest_data.quest_name` | 617 |
| `room_item_detail.item_detail` | 568 |
| `item_data.description` | 555 |
| `hatsune_boss.quest_name` | 528 |
| `equipment_data.description` | 521 |
| `equipment_data.equipment_name` | 521 |
| `item_data.item_name` | 473 |
| `unit_enemy_data.comment` | 456 |
| `hatsune_special_mission_data.description` | 407 |
| `room_item.name` | 407 |
| `emblem_mission_data.description` | 386 |
| `abyss_enemy_parameter.name` | 335 |
| `emblem_data.emblem_name` | 332 |
| `odds_name_data.name` | 291 |
| `unit_profile.race` | 271 |
| `unit_profile.voice` | 271 |
| `enemy_m_parts.name` | 269 |
| `unit_profile.favorite` | 264 |
| `unit_profile.catch_copy` | 262 |
| `dear_story_detail.title` | 260 |
| `shiori_boss.quest_name` | 249 |
| `unit_profile.guild` | 234 |
| `hatsune_daily_mission_data.description` | 213 |
| `event_story_detail.sub_title` | 210 |
| `dear_story_detail.sub_title` | 208 |
| `hatsune_quest_area.area_name` | 205 |
| `seven_enemy_parameter.name` | 179 |
| `hatsune_diary_script.diary_text` | 172 |
| `story_data.title` | 154 |
| `unit_background.bg_name` | 153 |
| `invasion_enemy_parameter.name` | 126 |
| `gacha_data.description_2` | 125 |
| `music_content.detail` | 120 |
| `unit_profile.self_text` | 120 |
| `music_content.name` | 113 |
| `music_list.list_name` | 113 |
| `clan_battle_period.period_detail` | 106 |
| `unit_data.comment` | 105 |
| `shiori_quest_area.area_name` | 92 |
| `gift_message.discription` | 88 |
| `quest_area_data.area_display_name` | 86 |
| `quest_area_data.area_name` | 86 |
| `glossary_detail.description` | 81 |
| `unique_equipment_data.equipment_name` | 80 |
| `glossary_detail.title` | 78 |
| `unique_equipment_data.description` | 77 |
| `tips.title` | 72 |
| `tower_story_detail.sub_title` | 66 |
| `tower_story_detail.title` | 66 |
| `hunt_enemy_parameter.name` | 59 |
| `limited_mission_detail.description` | 58 |
| `hatsune_emblem_mission.description` | 55 |
| `navi_comment.description` | 55 |
| `secret_dungeon_enemy_info.enemy_name` | 53 |
| `event_gacha_data.gacha_name` | 52 |
| `srt_top_talk.talk_text` | 45 |
| `zodiac_enemy_parameter.name` | 43 |
| `character_love_rankup_text.serif_2` | 42 |
| `character_love_rankup_text.serif_3` | 42 |
| `character_love_rankup_text.serif_1` | 41 |
| `shiori_description.description` | 41 |
| `login_bonus_message_data.message` | 39 |
| `ailment_data.unknown_3` | 36 |
| `sre_enemy_parameter.name` | 36 |
| `odds_name_data.description` | 33 |
| `stamp.description` | 32 |
| `srt_action.talk_text` | 30 |
| `sfc_group_name.group_name` | 28 |
| `clanprofile_content.name` | 26 |
| `event_story_data.title` | 25 |
| `asm_4_choice_data.choice_1` | 23 |
| `asm_4_choice_data.choice_3` | 23 |
| `content_release_data.dialog` | 23 |
| `login_bonus_data.name` | 22 |
| `sekai_top_data.name` | 22 |
| `asm_4_choice_data.choice_4` | 21 |
| `mirage_enemy_parameter.name` | 21 |
| `asm_4_choice_data.choice_2` | 20 |
| `fke_happening_list.happening_name` | 20 |
| `training_quest_data.quest_name` | 18 |
| `guild.description` | 17 |
| `myprofile_content.name` | 17 |
| `asm_many_answers_data.choice_1` | 16 |
| `asm_many_answers_data.choice_4` | 16 |
| `birthday_login_bonus_data.name` | 16 |
| `campaign_mission_data.description` | 16 |
| `daily_mission_data.description` | 16 |
| `guild.guild_name` | 16 |
| `uek_mission.description` | 16 |
| `asm_many_answers_data.choice_3` | 14 |
| `hatsune_diary_data.sub_title` | 14 |
| `hatsune_map.name` | 14 |
| `omp_story_data.sub_title` | 14 |
| `story_quest_data.quest_name` | 14 |
| `asm_many_answers_data.choice_2` | 13 |
| `labyrinth_enter_guild.guild_name` | 13 |
| `rarity_6_quest_data.quest_name` | 12 |
| `kmk_navi_comment.description` | 11 |
| `nyx_story_data.sub_title` | 11 |
| `nyx_story_data.title` | 11 |
| `tower_story_data.title` | 11 |
| `login_bonus_detail.description` | 10 |
| `nyx_drama_data.sub_title` | 10 |
| `nyx_drama_data.title` | 10 |
| `profile_frame.name` | 10 |
| `sekai_top_data.description` | 10 |
| `bsm_parts.name` | 9 |
| `arcade_story_list.sub_title` | 8 |
| `dear_story_data.title` | 8 |
| `hatsune_quiz.choice_1` | 8 |
| `hatsune_quiz.choice_2` | 8 |
| `hatsune_quiz.choice_3` | 8 |
| `hatsune_quiz.choice_4` | 8 |
| `hatsune_quiz.hint` | 8 |
| `hatsune_quiz.question_title` | 8 |
| `hatsune_quiz.quiz_point_name` | 8 |
| `space_top_data.name` | 8 |
| `sjr_name_later.name` | 7 |
| `dungeon_area.description` | 6 |
| `dungeon_area.dungeon_name` | 6 |
| `dungeon_area_data.description` | 6 |
| `dungeon_area_data.dungeon_name` | 6 |
| `enemy_tag_setting.name` | 6 |
| `gacha_data.pick_up_chara_text` | 6 |
| `hatsune_present.dialog_text` | 6 |
| `hatsune_present.dialog_title` | 6 |
| `season_pack.receive_text` | 6 |
| `sekai_enemy_parameter.name` | 6 |
| `kaiser_quest_data.name` | 5 |
| `arcade_list.title` | 4 |
| `chara_fortune_schedule.name` | 4 |
| `content_map_data.name` | 4 |
| `gacha_data.description_sp` | 3 |
| `nyx_phase_data.phase_title` | 3 |
| `sd_navi_comment.description` | 3 |
| `season_pack.after_text` | 3 |
| `sre_boss_data.name` | 3 |
| `uek_boss.quest_name` | 3 |
| `worldmap.name` | 3 |
| `arcade_list.description` | 2 |
| `fpc_story_data.title` | 2 |
| `hatsune_unlock_unit_condition.description_1` | 2 |
| `hatsune_unlock_unit_condition.description_2` | 2 |
| `hatsune_unlock_unit_condition.top_description` | 2 |
| `acn_enemy_parameter.name` | 1 |
| `dvs_story_data.detail_title` | 1 |
| `fke_reward.mission_detail` | 1 |
| `kmk_reward.mission_detail` | 1 |
| `labyrinth_relic.name` | 1 |
| `obtent_object_list.object_caption` | 1 |
| `pct_reward.mission_detail` | 1 |
| `psy_drama.title` | 1 |
| `room_item_announcement.announcement_text` | 1 |
| `seven_story_data.sub_title` | 1 |
| `sjr_reward.mission_detail` | 1 |
| `space_battle_data.quest_name` | 1 |
| `srt_reward.mission_detail` | 1 |
| `ticket_gacha_data.gacha_name` | 1 |
| `trial_battle_category.category_name` | 1 |

## Semantic JP Drift Skipped (220)

- `unit_enemy_data.comment` `unit_id=301802`: OLD='【物理】星穹の神殿を守護する射手座の魔星獣。\n万象を射抜く一閃は、紫電煌めく神域の絶技。\n\n・ユニオ' vs LIVE='【物理】星穹の神殿を守護する射手座の魔星獣。\n万象を射抜く一閃は、紫電煌めく神域の絶技。\n\n【特殊効'
- `unit_enemy_data.comment` `unit_id=307404`: OLD='【ＭＯＤＥ１】レムとラムのシャドウを召喚。\n大罪司教の狂気に呑まれた双子の影は、\n魔女教の手となり、' vs LIVE='【ＭＯＤＥ１】レムとラムのシャドウを召喚。\n大罪司教の狂気に呑まれた双子の影は、\n魔女教の手となり、'
- `hatsune_emblem_mission.description` `mission_id=99001041`: OLD='しりとりドラゴンズのワード図鑑コンプリート率100％達成' vs LIVE='しりとりドラゴンズのワード図鑑で505ワード集める'
- `unit_enemy_data.comment` `unit_id=310303`: OLD='【物理】愛の力を求め顕現した、負の魔法生物。\n皆の心の中の愛の力を歪め世界に災いをもたらす。\n\n・ユ' vs LIVE='【物理】愛の力を求め顕現した、負の魔法生物。\n皆の心の中の愛の力を歪め世界に災いをもたらす。\n\n・ユ'
- `unit_enemy_data.unit_name` `unit_id=205802`: OLD='子フォギー後衛' vs LIVE='分身体（赤）'
- `unit_enemy_data.unit_name` `unit_id=205805`: OLD='子フォギー後衛' vs LIVE='分身体（赤）'
- `unit_enemy_data.unit_name` `unit_id=205808`: OLD='子フォギー後衛' vs LIVE='分身体（赤）'
- `unit_enemy_data.unit_name` `unit_id=205811`: OLD='子フォギー後衛' vs LIVE='分身体（赤）'
- `unit_enemy_data.unit_name` `unit_id=205801`: OLD='子フォギー中衛' vs LIVE='分身体（青）'
- `unit_enemy_data.unit_name` `unit_id=205804`: OLD='子フォギー中衛' vs LIVE='分身体（青）'
- `unit_enemy_data.unit_name` `unit_id=205807`: OLD='子フォギー中衛' vs LIVE='分身体（青）'
- `unit_enemy_data.unit_name` `unit_id=205810`: OLD='子フォギー中衛' vs LIVE='分身体（青）'
- `unit_enemy_data.comment` `unit_id=300302`: OLD='【魔法】さらなる力を得た牡羊座の魔星獣。\n鬱々たる眠りの牢獄で冒険者の魂を貪り尽くす。\n\n・敵全体に' vs LIVE='【魔法】さらなる力を得た牡羊座の魔星獣。\n鬱々たる眠りの牢獄で冒険者の魂を貪り尽くす。\n\n【特殊効果'
- `unit_enemy_data.comment` `unit_id=308101`: OLD='【物理】海辺に君臨する巨大な軟体魔獣。\n強靭な触手と鋼鉄の大銛で全てを破壊しつくす。\n\n・敵全体にキ' vs LIVE='【物理】海辺に君臨する巨大な軟体魔獣。\n強靭な触手と鋼鉄の大銛で全てを破壊しつくす。\n\n・敵全体にキ'
- `stationary_mission_data.description` `stationary_mission_id=28006001`: OLD='データ連携、またはアカウント連携を設定しよう' vs LIVE='アカウント連携を設定しよう'
- `unit_background.bg_name` `unit_id=111501`: OLD='ランドソル_繁華街_クリスマス' vs LIVE='ランドソル_繁華街_クリスマス_夜'
- `unit_background.bg_name` `unit_id=111601`: OLD='ランドソル_繁華街_クリスマス' vs LIVE='ランドソル_繁華街_クリスマス_夜'
- `unit_background.bg_name` `unit_id=111701`: OLD='ランドソル_繁華街_クリスマス' vs LIVE='ランドソル_繁華街_クリスマス_夜'
- `unit_enemy_data.comment` `unit_id=300301`: OLD='【魔法】さらなる力を得た牡羊座の魔星獣。\n鬱々たる眠りの牢獄で冒険者の魂を貪り尽くす。\n\n・敵全体に' vs LIVE='【魔法】さらなる力を得た牡羊座の魔星獣。\n鬱々たる眠りの牢獄で冒険者の魂を貪り尽くす。\n\n【特殊効果'
- `unit_enemy_data.comment` `unit_id=310606`: OLD='【MODE２】冒険者の抵抗に怯んだか、両葉と\nその巨躯を晒しつつ佇む。だが、その表情は相も\n変わらず' vs LIVE='【ＭＯＤＥ２】冒険者の抵抗に怯んだか、両葉と\nその巨躯を晒しつつ佇む。だが、その表情は相も\n変わらず'
- `unit_comments.description` `id=1051011`: OLD='キミ、今日が誕生日でしょう？\nはいこれ。私からのプレゼント\n特別に調合した薬なの。効能？\n…飲んでか' vs LIVE='君、今日が誕生日でしょう？\nはいこれ。私からのプレゼント\n特別に調合した薬なの。効能？\n…飲んでから'
- `unit_enemy_data.comment` `unit_id=300202`: OLD='【物理】信仰を失った神殿に遺る、蠍座の魔星獣。\n過去に受けた敬虔な祈りも忘れ、破滅をもたらす。\n\n・' vs LIVE='【物理】信仰を失った神殿に遺る、蠍座の魔星獣。\n過去に受けた敬虔な祈りも忘れ、破滅をもたらす。\n\n【'
- `unit_enemy_data.comment` `unit_id=300204`: OLD='【物理】信仰を失った神殿に遺る、蠍座の魔星獣。\n過去に受けた敬虔な祈りも忘れ、破滅をもたらす。\n\n・' vs LIVE='【物理】信仰を失った神殿に遺る、蠍座の魔星獣。\n過去に受けた敬虔な祈りも忘れ、破滅をもたらす。\n\n【'
- `unit_comments.description` `id=1051010`: OLD='キミといると、不思議だけど…\n鼓動がぐっと早まるの\n…確かめてみる？' vs LIVE='君といると、不思議だけど…\n鼓動がぐっと早まるの\n…確かめてみる？'
- `unit_enemy_data.comment` `unit_id=300401`: OLD='【魔法】邪教の秘術を極めし、山羊座の魔星獣。\n膨大な魔力を自在に操り、全ての自由を剥奪する。\n\n・ユ' vs LIVE='【魔法】邪教の秘術を極めし、山羊座の魔星獣。\n膨大な魔力を自在に操り、全ての自由を剥奪する。\n\n【特'
- `unit_enemy_data.comment` `unit_id=310603`: OLD='【魔法】魔物かはたまた精霊なのか、謎多き巨躯\nのいきもの。如何ともし難いその表情のまま謎の\n花粉を噴' vs LIVE='【物理】魔物かはたまた精霊なのか、謎多き巨躯\nのいきもの。如何ともし難いその表情のまま謎の\n花粉を噴'
- `unit_enemy_data.comment` `unit_id=302000`: OLD='【物理】過酷な環境で進化したプチグリフォン。\n竜巻で獲物を巻き上げ、空で狩りをする。\n\n・前から３キ' vs LIVE='【物理】過酷な環境で進化したプチグリフォン。\n竜巻で獲物を巻き上げ、空で狩りをする。\n\n【特殊効果】'
- `unit_enemy_data.comment` `unit_id=307802`: OLD='【魔法】古より島の天候を見守ってきた守り神。\n友の心を求め憂うあまり、禍禍しき姿に変貌する。\nすべて' vs LIVE='【魔法】古より島の天候を見守ってきた守り神。\n友の心を求め憂うあまり、禍禍しき姿に変貌する。\nすべて'
- `unit_enemy_data.comment` `unit_id=307803`: OLD='【魔法】古より島の天候を見守ってきた守り神。\n友の心を求め憂うあまり、禍禍しき姿に変貌する。\nすべて' vs LIVE='【魔法】古より島の天候を見守ってきた守り神。\n友の心を求め憂うあまり、禍禍しき姿に変貌する。\nすべて'
- `unit_enemy_data.comment` `unit_id=309201`: OLD='【物理】戦空を駆け舞う、天上の戦乙女。\n目にも留まらぬ連射で、敵の進行を射止める。\n\n・ユニオンバー' vs LIVE='【物理】戦空を駆け舞う、天上の戦乙女。\n目にも留まらぬ連射で、敵の進行を射止める。\n\n・バトル開始時'
- `enemy_parameter.name_jp` `enemy_id=220005802`: OLD='シャドウサーヴァントB1' vs LIVE='アタック・レリック'
- `enemy_parameter.name_jp` `enemy_id=220005803`: OLD='シャドウサーヴァントB2' vs LIVE='アタック・レリック'
- `enemy_parameter.name_jp` `enemy_id=220006003`: OLD='シャドウサーヴァントB1' vs LIVE='アタック・レリック'
- `unit_enemy_data.comment` `unit_id=305900`: OLD='【物理】圧倒的な魅力を放つ麗しき極彩色の艶鳥。\nその色香に囚われれば、味方を襲う下僕となる。\n\n・ユ' vs LIVE='【魔法】圧倒的な魅力を放つ麗しき極彩色の艶鳥。\nその色香に囚われれば、味方を襲う下僕となる。\n\n【特'
- `unit_enemy_data.comment` `unit_id=307701`: OLD='【物理】はるか古より迷宮を守護する防衛兵器。すべての罠を超えた最奥で侵入者を静かに待つ。\n\n・敵全体' vs LIVE='【物理】はるか古より迷宮を守護する防衛兵器。すべての罠を超えた最奥で侵入者を静かに待つ。\n\n・敵全体'
- `skill_data.name` `skill_id=1093012`: OLD='オメメチャン出番ですぅ！+' vs LIVE='オメメちゃん出番ですぅ！+'
- `unit_enemy_data.comment` `unit_id=302002`: OLD='【物理】過酷な環境で進化したプチグリフォン。\n竜巻で獲物を巻き上げ、空で狩りをする。\n\n・前から３キ' vs LIVE='【物理】過酷な環境で進化したプチグリフォン。\n竜巻で獲物を巻き上げ、空で狩りをする。\n\n【特殊効果】'
- `unit_enemy_data.comment` `unit_id=310607`: OLD='【MODE３】その変わらぬ表情は、終にも\n変わらず冒険者は、そのいきものの狂気と畏怖に\n慄く。果たし' vs LIVE='【ＭＯＤＥ３】その変わらぬ表情は、終にも\n変わらず冒険者は、そのいきものの狂気と畏怖に\n慄く。果たし'
- `enemy_parameter.name_jp` `enemy_id=220005901`: OLD='シャドウサーヴァントA1' vs LIVE='シールド・レリック'
- `enemy_parameter.name_jp` `enemy_id=220006001`: OLD='シャドウサーヴァントA1' vs LIVE='シールド・レリック'
- `enemy_parameter.name_jp` `enemy_id=220006002`: OLD='シャドウサーヴァントA2' vs LIVE='シールド・レリック'
- `unit_enemy_data.comment` `unit_id=304601`: OLD='【魔法】雷雲を従え、無邪気に暴れるカミナリ娘。\n油断すると、加減知らずの雷撃を見舞われる。\n\n・敵全' vs LIVE='【魔法】雷雲を従え、無邪気に暴れるカミナリ娘。\n油断すると、加減知らずの雷撃を見舞われる。\n\n【特殊'
- `unit_enemy_data.comment` `unit_id=310001`: OLD='【物理】駆走る神と伝承される山の土着神。\n太古より好敵手を求め大地を雄々しく競奔する。\n\n・ユニオン' vs LIVE='【物理】駆走る神と伝承される山の土着神。\n太古より好敵手を求め大地を雄々しく競奔する。\n\n・ユニオン'
- `unit_enemy_data.comment` `unit_id=300203`: OLD='【物理】信仰を失った神殿に遺る、蠍座の魔星獣。\n過去に受けた敬虔な祈りも忘れ、破滅をもたらす。\n\n・' vs LIVE='【物理】信仰を失った神殿に遺る、蠍座の魔星獣。\n過去に受けた敬虔な祈りも忘れ、破滅をもたらす。\n\n【'
- `navi_comment.description` `comment_id=16003`: OLD='クランに加入してみませんか？\nみんなといっしょに冒険した方が、\n楽しいですよ！' vs LIVE='クランに入れるらしいわよ\nせっかくだから入ってみたら？\nけっこう楽しいみたいよ♪'
- `unit_comments.description` `id=1057003`: OLD='私たちの騎空艇が出来たら\nまずはアストライア大陸を\n一周したいな' vs LIVE='私たちの騎空艇ができたら\nまずはアストライア大陸を\n一周したいな'
- `enemy_parameter.name_jp` `enemy_id=220005804`: OLD='シャドウサーヴァントC1' vs LIVE='ヒール・レリック'
- `enemy_parameter.name_jp` `enemy_id=220005805`: OLD='シャドウサーヴァントC2' vs LIVE='ヒール・レリック'
- `enemy_parameter.name_jp` `enemy_id=220005905`: OLD='シャドウサーヴァントC1' vs LIVE='ヒール・レリック'
- `enemy_parameter.name_jp` `enemy_id=220006004`: OLD='シャドウサーヴァントC2' vs LIVE='ヒール・レリック'
- ... (170 more in `global_masterdb_import.json`)

## Confirmed Global Quality Exclusions Skipped (145)

- `login_bonus_message_data.message` `id=25` [missing_popup_newlines]: EN='You seem more reliable now than you did back then. ...So, ho'
- `login_bonus_message_data.message` `id=39` [missing_popup_newlines]: EN='I want to work hard and make up up for it all, though. So it'
- `login_bonus_message_data.message` `id=69` [missing_popup_newlines]: EN="When I'm with you, time moves so fast it loses all meaning. "
- `login_bonus_message_data.message` `id=37` [missing_popup_newlines]: EN="But you know what? It's all because said time's been so much"
- `login_bonus_message_data.message` `id=89` [missing_popup_newlines]: EN='it would be to stay by your side for many years to come. I h'
- `sd_navi_comment.description` `comment_id=1004001` [missing_popup_newlines]: EN='Tap the left and right of the screen to defeat the incoming '
- `login_bonus_message_data.message` `id=34` [missing_popup_newlines]: EN="We've been great friends for a pretty long time now! But our"
- `login_bonus_message_data.message` `id=87` [missing_popup_newlines]: EN="I'm sure I'll be able to say the same next year, and every y"
- `sd_navi_comment.description` `comment_id=1005001` [missing_popup_newlines]: EN='In this minigame, your task is to link panels using their fi'
- `login_bonus_message_data.message` `id=18` [missing_popup_newlines]: EN='How was your fortune today? Whatever your result, I hope you'
- `login_bonus_message_data.message` `id=27` [missing_popup_newlines]: EN="I had so much fun all the times we played together! You'll k"
- `login_bonus_message_data.message` `id=74` [missing_popup_newlines]: EN="A whole year's passed since we first met, but I'm still as u"
- `event_navi_comment.description` `comment_id=10038001` [missing_popup_newlines]: EN='Completing missions will earn you nifty rewards! Good luck!'
- `event_navi_comment.description` `comment_id=10039001` [missing_popup_newlines]: EN='Completing missions will earn you nifty rewards! Good luck!'
- `event_navi_comment.description` `comment_id=20001101` [missing_popup_newlines]: EN='Completing missions will earn you nifty rewards! Good luck!'
- `event_navi_comment.description` `comment_id=20002101` [missing_popup_newlines]: EN='Completing missions will earn you nifty rewards! Good luck!'
- `login_bonus_message_data.message` `id=23` [missing_popup_newlines]: EN='I hope we can spend the next year together, too...'
- `event_navi_comment.description` `comment_id=10038005` [missing_popup_newlines]: EN="That's it for the event! Those Victory Medals are proof of y"
- `event_navi_comment.description` `comment_id=10039005` [missing_popup_newlines]: EN='Great work during the event! Your efforts are always appreci'
- `event_navi_comment.description` `comment_id=20001105` [missing_popup_newlines]: EN="That's it for the event! Those Victory Medals are proof of y"
- `event_navi_comment.description` `comment_id=20002105` [missing_popup_newlines]: EN="That's it for the event! Those Victory Medals are proof of y"
- `login_bonus_message_data.message` `id=78` [missing_popup_newlines]: EN='Wow, a whole year since we found each other again. After all'
- `event_navi_comment.description` `comment_id=10038003` [missing_popup_newlines]: EN="Don't forget to collect your mission rewards!"
- `event_navi_comment.description` `comment_id=10039003` [missing_popup_newlines]: EN="Don't forget to collect your mission rewards!"
- `event_navi_comment.description` `comment_id=20001103` [missing_popup_newlines]: EN="Don't forget to collect your mission rewards!"
- `event_navi_comment.description` `comment_id=20002103` [missing_popup_newlines]: EN="Don't forget to collect your mission rewards!"
- `event_navi_comment.description` `comment_id=10038007` [missing_popup_newlines]: EN='A kind reminder from the Guild Association! Victory Medals c'
- `event_navi_comment.description` `comment_id=10039007` [missing_popup_newlines]: EN='Welcome back! You can exchange Victory Medals for rewards he'
- `event_navi_comment.description` `comment_id=10038004` [missing_popup_newlines]: EN="You've got rewards waiting to be collected!"
- `event_navi_comment.description` `comment_id=10039004` [missing_popup_newlines]: EN="You've got rewards waiting to be collected!"
- `event_navi_comment.description` `comment_id=20001104` [missing_popup_newlines]: EN="You've got rewards waiting to be collected!"
- `event_navi_comment.description` `comment_id=20002104` [missing_popup_newlines]: EN="You've got rewards waiting to be collected!"
- `login_bonus_message_data.message` `id=118` [missing_popup_newlines]: EN="Did you enjoy this year's fortune slips? I'm praying from th"
- `sd_navi_comment.description` `comment_id=1002001` [missing_popup_newlines]: EN='Tap the screen in time with the moving heart! Are you ready '
- `login_bonus_message_data.message` `id=28` [missing_popup_newlines]: EN="You've been falling into my traps for a whole year, huh?"
- `login_bonus_message_data.message` `id=45` [missing_popup_newlines]: EN='Whoever said that times flies truly hit the nail on the head'
- `arcade_list.description` `arcade_id=1003` [missing_popup_newlines]: EN='Defeat as many Majimun as you can in this fast-paced action '
- `login_bonus_message_data.message` `id=29` [missing_popup_newlines]: EN="We've got a good thing going, so it'd be a shame to stop now"
- `login_bonus_message_data.message` `id=42` [missing_popup_newlines]: EN="I can't believe it's been a year since I took you under my w"
- `login_bonus_message_data.message` `id=43` [missing_popup_newlines]: EN="that I want to teach you! I won't hold anything back, so try"
- `login_bonus_message_data.message` `id=81` [missing_popup_newlines]: EN="It'd be really nice if we could... If we could share even mo"
- `login_bonus_message_data.message` `id=91` [missing_popup_newlines]: EN="I'll stick around for a while longer, so I hope you're grate"
- `login_bonus_message_data.message` `id=58` [missing_popup_newlines]: EN='A year has gone by since we met. But according to this readi'
- `login_bonus_message_data.message` `id=79` [missing_popup_newlines]: EN="this year felt like something out of a dream! You won't leav"
- `daily_mission_data.description` `daily_mission_id=18001001` [american_time_or_timezone]: EN='Login to the game between 2:00 a.m. and 0:59 p.m. UTC.'
- `daily_mission_data.description` `daily_mission_id=18001003` [american_time_or_timezone]: EN='Login to the game between 2:00 a.m. and 0:59 p.m. UTC.'
- `daily_mission_data.description` `daily_mission_id=18001005` [american_time_or_timezone]: EN='Login to the game between 2:00 a.m. and 0:59 p.m. UTC.'
- `daily_mission_data.description` `daily_mission_id=18001007` [american_time_or_timezone]: EN='Login to the game between 2:00 a.m. and 0:59 p.m. UTC.'
- `daily_mission_data.description` `daily_mission_id=18001009` [american_time_or_timezone]: EN='Login to the game between 2:00 a.m. and 0:59 p.m. UTC.'
- `daily_mission_data.description` `daily_mission_id=18001011` [american_time_or_timezone]: EN='Login to the game between 2:00 a.m. and 0:59 p.m. UTC.'
- ... (95 more in `global_masterdb_import.json`)

## Shared-Key Conflicts Skipped (117)

- JP='バルーンバード': ['Balloon Bird', 'Tanukid']
- JP='トレント': ["Shinobu's Shadow", 'Treant']
- JP='メインクエスト4-6（NORMAL）クリアで解放': ['To unlock,\nclear Main Quest\n4-6 (NORMAL)', 'To unlock, clear Main Quest 4-6 (NORMAL)']
- JP='ユイのシャドウ': ['Drill Mole', "Yui's Shadow"]
- JP='メインクエスト8-15（NORMAL）クリアで解放': ['To unlock,\nclear Main Quest\n8-15 (NORMAL)', 'To unlock, clear Main Quest 8-15 (NORMAL)']
- JP='グラスリザード': ['Grass Lizard', 'Treant']
- JP='フレアゼラチナ': ['Cursed Statue', 'Fire Gellatina', "Rin's Shadow"]
- JP='ルカのシャドウ': ['Lunapod', "Ruka's Shadow"]
- JP='キラービー': ['Killer B', 'Killer Bee']
- JP='【物理】金属を喰らい、武具を操る謎の魔物。\n増殖融合し超大な怪物となり、平和を脅かす。\n・敵全体にキ': ['[Physical] A mysterious breed of monster that feeds on metal and manipulates weapons and armor. Many individual specimens fused together to form this titanic beast that threatens the peace.\n► Deals large physical damage to all enemies based on their maximum HP, and lowers their physical attack and defense by a large amount.\n► Deals large physical damage to enemies in range.', "[Physical] A mysterious breed of monster that feeds on metal and manipulates weapons and armor. Many individual specimens fused together to form this titanic beast that threatens the peace.\n► Deals large physical damage to all enemies based on their maximum HP, and lowers their physical attack and defense by a large amount.\n► Deals large physical damage to enemies in range.\n► Reduces the TP of the 3 enemies with the highest remaining HP percentage, and boosts own physical attack by a large amount.\n► When Living Mail's own HP falls below 40%, its attacks become even more intense."]
- JP='今日の運勢は姫吉！\u3000やること全てが最高潮！\u3000やばいですね☆\u3000ラッキーアイテムはおにぎり！\u3000お腹一杯で': ["Today's fortune is: Princess Luck! How crazy is that?! ☆ Eat an onigiri, and your life (and belly) will be filled with happiness!", "Today's fortune is: Princess Luck! Wow—how crazy is that?! ☆ Munch on an onigiri to fill your life (and belly) with happiness!"]
- JP='ミソギのメモリーピース': ["Misogi's Memory Shard", 'Random Equipment Box']
- JP='カース・オラム': ['Cursed Olam', 'Sealidon', "Tomo's Shadow"]
- JP='スペシャルバトルのボスのHPを500000まで減らそう': ["Reduce the Special Battle boss's HP to 500,000", "Reduce the Special Battle boss's HP to 500000"]
- JP='ショーグン道中記\u3000白翼のサムライ': ['Shogun Chronicles: The Whitewing Samurai', 'Shogun Chronicles:The White-Winged Samurai']
- JP='今日の運勢は中吉！\u3000旅行運がぐんぐんと上昇中♪\u3000\u3000\u3000\u3000\u3000\u3000\u3000もしかしたら、あの「マホマホ王国」にだっ': ["Today's fortune is: Good Luck! It's a good day to go traveling! Who knows, you may find your way to the Maho-Maho Kingdom!", "Today's fortune is: Good Luck! It's a good day to go traveling! You might even find your way to the elusive Maho-Maho Kingdom!"]
- JP='エルダークラウド': ['Elder Cloud', 'Hermit Knight', 'Mine Lizard']
- JP='[3C404E]イベントを進めて、ボスに挑戦！\nボスNORMALを討伐すると、\n限定キャラ解放！！[': ['[3C404E]Play the event and take on the boss!\nDefeat it enough times\nto unlock an exclusive character![-]', '[3C404E]Play the event and take on the boss!\nDefeat it on NORMAL difficulty\nto unlock an exclusive character![-]']
- JP='ちぇるーんちぇるーんちぇるーんちぇるーんちぇるーん': ['Cheru⁓n cheru⁓n cheru⁓n cheru⁓n cheru⁓n', 'cheru⁓n cheru⁓n cheru⁓n cheru⁓n cheru⁓n', 'cheru⁓n cheru⁓n cheru⁓n cheru⁓n cheru⁓n...']
- JP='アイスチック': ['Ice Chick', "Yuki's Shadow"]
- JP='【物理】数多の探検家を飲み込んだ幻島の巨鯨。欲望、幻想に憑りつかれた愚者を無慈悲に葬る。\n\n・敵全体': ['[Physical] A gigantic whale that has entrapped countless unwitting explorers atop its back. Those foolish enough to indulge their illusory desires will meet an untimely end.\n\n► Deals large physical damage to all enemies based on their maximum HP.\n► Deals moderate magic damage to all enemies and boosts own physical and magical defense by a monumental amount.', '[Physical] A gigantic whale that has entrapped countless unwitting explorers atop its back. Those foolish enough to indulge their illusory desires will meet an untimely end.\n\n► Deals large physical damage to all enemies based on their maximum HP.\n► Deals moderate magical damage to all enemies and boosts own physical and magical defense by a monumental amount.']
- JP='アヤネのシャドウ': ["Ayane's Shadow", "Eriko's Shadow"]
- JP='討伐証交換の報酬ラインナップを4回リセットしよう': ['Reset the Victory Medal Exchange lineup 1 time', 'Reset the Victory Medal Exchange lineup 4 time', 'Reset the Victory Medal Exchange lineup 4 times']
- JP='オーク': ['Orc', 'Squirrel Gunner']
- JP='スペシャルバトルのボスのHPを5000000まで減らそう': ["Reduce the Special Battle boss's HP to 5,000,000", "Reduce the Special Battle boss's HP to 5000000"]
- JP='海中の背景': ['Undersea Background', 'Underwater Scenery']
- JP='ミソギのシャドウ': ['Ice Chick', "Misogi's Shadow"]
- JP='カスミのシャドウ': ['Elder Cloud', "Kasumi's Shadow"]
- JP='？？？': ['???', '？？？']
- JP='ランドスネーク': ['Grass Lizard', 'Land Snake']
- JP='【物理】数多の探検家を飲み込んだ幻島の巨鯨。欲望、幻想に憑りつかれた愚者を無慈悲に葬る。\n\n・敵全体': ["[Physical] A gigantic whale that has entrapped countless unwitting explorers atop its back. Those foolish enough to indulge their illusory desires will meet an untimely end.\n\n► Deals large physical damage to all enemies based on their maximum HP.\n► Deals moderate magic damage to all enemies and boosts own physical and magical defense by a monumental amount.\n► Deals large magic damage to enemies in range and knocks them back a long way.\n► When the Island Whale's own HP falls below 40%, its attacks become even more intense.", "[Physical] A gigantic whale that has entrapped countless unwitting explorers atop its back. Those foolish enough to indulge their illusory desires will meet an untimely end.\n\n► Deals large physical damage to all enemies based on their maximum HP.\n► Deals moderate magical damage to all enemies and boosts own physical and magical defense by a monumental amount.\n► Deals large magical damage to enemies in range and knocks them back a long way.\n► When the Island Whale's own HP falls below 40%, its attacks become even more intense."]
- JP='[3C404E]ボスNORMAL討伐で解放！': ['[3C404E]Defeat the boss (NORMAL) to unlock!', '[3C404E]Unlock by defeating the boss on any difficulty!\n[FFBB00,CE4F00]{0}[-] more times to go![-]']
- JP='参拝客で慌ただしくなるも、困っているみんなで\n助け合ってもらいつつ、仕事をこなしていく一同。\nそこに': ['Though the crew find themselves incredibly busy due to all\nthe visitors, they get by with the help of those around them.\nA corporeal wish in search of its parents appears,\nbut is successfully purified when Hiyori acts as\na surrogate mother for it.', 'Though the crew find themselves incredibly busy due to all the\nvisitors, they get by with the help of those around then. A\ncorporeal wish in search of its parents appears, but is\nsuccessfully purified when Hiyori acts as a surrogate mother for it.']
- JP='水瓶': ['Battlefield Event', 'Flask']
- JP='メインクエスト\n2-12（NORMAL）\nクリアで解放': ['To unlock,\nclear Main Quest\n2-12 (NORMAL)', 'To unlock, clear Main Quest 2-12 (NORMAL)']
- JP='ワッパダヌキ': ["Matsuri's Shadow", 'Tanukid']
- JP='コボルト': ['Kobold', "Yui's Shadow"]
- JP='ワイズワンド': ['Fire Gellatina', 'Wisewand']
- JP='スペシャルバトルのボスのHPを1000000まで減らそう': ["Reduce the Special Battle boss's HP to 1,000,000", "Reduce the Special Battle boss's HP to 1000000"]
- JP='グレー': ['Gray', 'Grey']
- JP='聖テレサ女学院': ["St. Theresa's Academy", 'to the members']
- JP='クランバトル開始！キャラを育成して\nモンスターを討伐しよう！': ['The Clan Battle has begun! Raise your roster\nof characters to defeat monsters!', 'クランバトル開始！キャラを育成して\nモンスターを討伐しよう！']
- JP='マグマウパルパ': ['Magma Salamander', 'Orc']
- JP='ゲートキーパー': ['Cursed Statue', 'Gatekeeper']
- JP='イオのシャドウ': ["Io's Shadow", 'Wisewand']
- JP='リンのシャドウ': ['Magma Fish', "Rin's Shadow"]
- JP='ミツキのシャドウ': ["Mitsuki's Shadow", 'Wandering Crow']
- JP='ユキのシャドウ': ['Ice Mole', "Yuki's Shadow"]
- JP='ミサキのシャドウ': ["Kyoka's Shadow", "Misaki's Shadow"]
- JP='キョウカのシャドウ': ['Gatekeeper', "Kyoka's Shadow"]
- ... (67 more in `global_masterdb_import.json`)

## Technical Errors Skipped (54)

- `hatsune_relay_data.sub_title` `relay_story_id=4002002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1001003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3002002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2003001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2003002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1001001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4002003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3002001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1004002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `music_content.detail` `music_id=125`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2002002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2002001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3001005`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3002003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3001006`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4004001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4001001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3001004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2001001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `music_content.detail` `music_id=101`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3002004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3001001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4003001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4004003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `music_content.detail` `music_id=100`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `music_content.detail` `music_id=1`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1002004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1004003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2004001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1004001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1002002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1002003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1004004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1003003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `music_content.detail` `music_id=103`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2004002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4003002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3001002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1003004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4004002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1003001`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3002005`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3001003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=2001002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4001003`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=4004004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1001004`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=3002006`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `music_content.detail` `music_id=113`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- `hatsune_relay_data.sub_title` `relay_story_id=1003002`: JP_LEAK: Japanese kana/kanji characters remain in English translation
- ... (4 more in `global_masterdb_import.json`)
