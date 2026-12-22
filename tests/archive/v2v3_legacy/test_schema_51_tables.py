"""Regression tests for the 51-table Kyouka v1.0.133 MasterDB schema expansion."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from tests.conftest import create_synthetic_derived_db

from mimi.config import DEFAULT_GLOBAL_EXCLUDE_FIELDS, ValidationConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.global_masterdb import import_global_masterdb
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.extract.glossary_v3_matcher import EXPLICIT_FIELD_CONTEXTS, resolve_v3_entry_context
from mimi.workpack.validator import validate_translation
from mimi.xuat.exporter import build_export_plans


def _add_17_new_tables(db_path: Path) -> None:
    """Populate all 17 newly exposed Kyouka v1.0.133 optional tables in a synthetic DB."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE talent (talent_id INTEGER PRIMARY KEY, talent_name TEXT);
            CREATE TABLE unit_role_type (unit_role_id INTEGER PRIMARY KEY, unit_role_name TEXT);
            CREATE TABLE unit_role_mastery_slot_data (
                slot_level INTEGER,
                mastery_id INTEGER,
                name TEXT,
                PRIMARY KEY (slot_level, mastery_id)
            );
            CREATE TABLE talent_quest_data (quest_id INTEGER PRIMARY KEY, quest_name TEXT);
            CREATE TABLE talent_quest_battle_effect (
                id INTEGER PRIMARY KEY,
                effect_name TEXT,
                description TEXT
            );
            CREATE TABLE knight_mission_data (mission_id INTEGER PRIMARY KEY, description TEXT);
            CREATE TABLE talent_quest_enemy_parameter (enemy_id INTEGER PRIMARY KEY, name TEXT);

            CREATE TABLE abyss_schedule (abyss_id INTEGER PRIMARY KEY, title TEXT);
            CREATE TABLE abyss_quest_data (quest_id INTEGER PRIMARY KEY, quest_name TEXT);
            CREATE TABLE abyss_battle_effect (
                id INTEGER PRIMARY KEY,
                effect_name TEXT,
                description TEXT
            );
            CREATE TABLE tdf_battle_effect (
                id INTEGER PRIMARY KEY,
                effect_name TEXT,
                description TEXT
            );
            CREATE TABLE abyss_enemy_parameter (enemy_id INTEGER PRIMARY KEY, name TEXT);

            CREATE TABLE caravan_buddy (
                buddy_id INTEGER PRIMARY KEY,
                unit_id INTEGER,
                name TEXT,
                description TEXT,
                effect_description1 TEXT,
                effect_description2 TEXT
            );
            CREATE TABLE caravan_buff_disp (id INTEGER PRIMARY KEY, description TEXT);
            CREATE TABLE caravan_treasure (
                id INTEGER PRIMARY KEY,
                name TEXT,
                new_line_name TEXT,
                description TEXT
            );
            CREATE TABLE caravan_event_effect (event_id INTEGER PRIMARY KEY, description TEXT);
            CREATE TABLE caravan_rival_bonus (id INTEGER PRIMARY KEY, label_text TEXT);
            """
        )
        # Talent / Knight (7)
        conn.execute("INSERT INTO talent VALUES (1, ?)", ("\u706b",))
        conn.execute("INSERT INTO unit_role_type VALUES (1, ?)", ("\u30a2\u30bf\u30c3\u30ab\u30fc",))
        conn.executemany(
            "INSERT INTO unit_role_mastery_slot_data VALUES (?, ?, ?)",
            [
                (1, 10101, "\u3010\u30a2\u30bf\u30c3\u30ab\u30fc\u3011\u653b\u6483\u529b\u30a2\u30c3\u30d7Lv1"),
                (2, 10101, "\u3010\u30a2\u30bf\u30c3\u30ab\u30fc\u3011\u653b\u6483\u529b\u30a2\u30c3\u30d7Lv2"),
            ],
        )
        conn.execute("INSERT INTO talent_quest_data VALUES (81001001, ?)", ("\u7d05\u7114\u306e\u6df1\u57df1-1",))
        conn.execute(
            "INSERT INTO talent_quest_battle_effect VALUES (1001, ?, ?)",
            ("\u5171\u901a\u52b9\u679c", "\u30c6\u30b9\u30c8\\n\u52b9\u679c\u8aac\u660e"),
        )
        conn.execute(
            "INSERT INTO knight_mission_data VALUES (1001, ?)",
            ("\u30d7\u30ea\u30f3\u30bb\u30b9\u30ca\u30a4\u30c8RANK5\u3092\u9054\u6210\u3057\u3088\u3046",),
        )
        conn.execute("INSERT INTO talent_quest_enemy_parameter VALUES (810100100, ?)", ("\u30bf\u30fc\u30c8\u30eb\u30bf\u30a4\u30e9\u30f3\u30c8",))

        # Abyss / Deep (5)
        conn.execute("INSERT INTO abyss_schedule VALUES (92407, ?)", ("\u6731\u706b\u306e\u6df1\u6df5",))
        conn.execute("INSERT INTO abyss_quest_data VALUES (92407010, ?)", ("\u524d\u54e8\u30af\u30a8\u30b9\u30c8",))
        conn.execute(
            "INSERT INTO abyss_battle_effect VALUES (1, ?, ?)",
            ("\u5171\u901a\u52b9\u679c", "\u6df1\u6df5\\n\u52b9\u679c\u8aac\u660e"),
        )
        conn.execute(
            "INSERT INTO tdf_battle_effect VALUES (1, ?, ?)",
            ("\u30b7\u30e3\u30c9\u30a6\u8ffd\u52a0", "\u30b7\u30e3\u30c9\u30a6\\n\u8ffd\u52a0\u52b9\u679c"),
        )
        conn.execute("INSERT INTO abyss_enemy_parameter VALUES (924010101, ?)", ("\u30d6\u30eb\u30fc\u30b4\u30fc\u30ec\u30e0",))

        # Caravan (5)
        conn.executemany(
            "INSERT INTO caravan_buddy VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    1001,
                    103601,
                    "\u30ad\u30e7\u30a6\u30ab",
                    "\u30c0\u30a4\u30b9\u3092{0}\u56de\\n\u632f\u308a\u306a\u304a\u305b\u308b",
                    "\u3042\u3068{0}\u56de\\n\u4f7f\u3048\u308b({1})",
                    "\u30de\u30a4\u30eb\u3092{0}\\n\u5165\u624b",
                ),
                (
                    1002,
                    999999,  # non-existent unit_id must not error
                    "\u30b2\u30b9\u30c8",
                    "\u6599\u7406\u30921\u3064\u5165\u624b\u3059\u308b",
                    "",
                    "",
                ),
            ],
        )
        conn.execute("INSERT INTO caravan_buff_disp VALUES (1, ?)", ("\u30c0\u30a4\u30b9\u304c\\n2\u500b\u306b\u5897\u3048\u308b",))
        conn.execute(
            "INSERT INTO caravan_treasure VALUES (53001, ?, ?, ?)",
            (
                "\u5e73\u51e1\u306a\u672a\u9451\u5b9a\u30c8\u30ec\u30b8\u30e3\u30fc",
                "\u5e73\u51e1\u306a\\n\u672a\u9451\u5b9a\u30c8\u30ec\u30b8\u30e3\u30fc",
                "\u8b0e\u306e\\n\u304a\u5b9d",
            ),
        )
        conn.execute("INSERT INTO caravan_event_effect VALUES (1, ?)", ("\u6599\u7406\u5165\u624b\u30a4\u30d9\u30f3\u30c8",))
        conn.executemany(
            "INSERT INTO caravan_rival_bonus VALUES (?, ?)",
            [
                (1, ""),
                (2, "\u30ef\u30ab\u30ca\u306e\u65bd\u3057"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def test_extract_route_and_validate_51_tables(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    create_synthetic_derived_db(derived_db)
    _add_17_new_tables(derived_db)

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        res = extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        assert res.total_extracted > 0

        # Composite PK & record_group_key for unit_role_mastery_slot_data
        m_rows = store.conn.execute(
            "SELECT record_key, record_group_key FROM entries "
            "WHERE source_table='unit_role_mastery_slot_data' ORDER BY record_key"
        ).fetchall()
        assert [(r["record_key"], r["record_group_key"]) for r in m_rows] == [
            ("slot_level=1, mastery_id=10101", "unit_role_mastery_slot_data|10101"),
            ("slot_level=2, mastery_id=10101", "unit_role_mastery_slot_data|10101"),
        ]

        # Literal \n decoding and placeholders on caravan_buddy
        buddy_desc = store.conn.execute(
            "SELECT decoded_jp, placeholders_json, owner_scope, entry_id FROM entries "
            "WHERE source_table='caravan_buddy' AND record_key='buddy_id=1001' AND field_path='description'"
        ).fetchone()
        assert "\n" in buddy_desc["decoded_jp"]
        assert "\\n" not in buddy_desc["decoded_jp"]
        assert json.loads(buddy_desc["placeholders_json"]) == ["{0}"]
        assert buddy_desc["owner_scope"] == "GLOBAL"

        buddy_eff1 = store.conn.execute(
            "SELECT decoded_jp, placeholders_json FROM entries "
            "WHERE source_table='caravan_buddy' AND record_key='buddy_id=1001' AND field_path='effect_description1'"
        ).fetchone()
        assert "\n" in buddy_eff1["decoded_jp"]
        assert json.loads(buddy_eff1["placeholders_json"]) == ["{0}", "{1}"]

        # caravan_buddy unit links: valid unit_id links buddy_direct; unknown unit_id has no link
        links_1001 = store.conn.execute(
            "SELECT unit_id, relation_type FROM entry_unit_links WHERE entry_id = ?",
            (buddy_desc["entry_id"],),
        ).fetchall()
        assert [(r["unit_id"], r["relation_type"]) for r in links_1001] == [(103601, "buddy_direct")]

        buddy_1002 = store.conn.execute(
            "SELECT entry_id FROM entries WHERE source_table='caravan_buddy' AND record_key='buddy_id=1002'"
        ).fetchall()
        assert buddy_1002
        for r in buddy_1002:
            assert (
                store.conn.execute(
                    "SELECT COUNT(*) FROM entry_unit_links WHERE entry_id = ?", (r["entry_id"],)
                ).fetchone()[0]
                == 0
            )

        # caravan_rival_bonus skips empty label_text
        rb_rows = store.conn.execute(
            "SELECT record_key, decoded_jp FROM entries WHERE source_table='caravan_rival_bonus'"
        ).fetchall()
        assert len(rb_rows) == 1
        assert rb_rows[0]["record_key"] == "id=2"

        # Seed REVIEWED translations on representative entries across all new tables to verify routing
        target_tables = {
            "talent": "Fire",
            "unit_role_type": "Attacker",
            "unit_role_mastery_slot_data": "[Attacker] ATK Up Lv1",
            "talent_quest_data": "Red Flame Depths 1-1",
            "talent_quest_battle_effect": "Shared Effect",
            "knight_mission_data": "Reach Princess Knight Rank 5",
            "talent_quest_enemy_parameter": "Turtle Tyrant",
            "abyss_schedule": "Crimson Abyss",
            "abyss_quest_data": "Vanguard Quest",
            "abyss_battle_effect": "Shared Effect",
            "tdf_battle_effect": "Add Shadow",
            "abyss_enemy_parameter": "Blue Golem",
            "caravan_buddy": "Reroll dice {0} time(s)\nnow",
            "caravan_buff_disp": "Dice becomes\n2",
            "caravan_treasure": "Common Unappraised Treasure",
            "caravan_event_effect": "Cooking Event",
            "caravan_rival_bonus": "Wakana's Gift",
        }
        for tbl, en_val in target_tables.items():
            rows = store.conn.execute(
                "SELECT entry_id, source_sha256, field_path, decoded_jp FROM entries WHERE source_table = ?",
                (tbl,),
            ).fetchall()
            for r in rows:
                if tbl == "caravan_buddy" and r["field_path"] != "description":
                    continue
                if tbl == "caravan_buddy" and "{0}" not in r["decoded_jp"]:
                    continue
                if tbl in ("talent_quest_battle_effect", "abyss_battle_effect", "tdf_battle_effect") and r["field_path"] != "effect_name":
                    continue
                if tbl == "caravan_treasure" and r["field_path"] != "name":
                    continue
                store.upsert_translation(
                    entry_id=str(r["entry_id"]),
                    source_sha256=str(r["source_sha256"]),
                    en_text=en_val,
                    status="REVIEWED",
                    origin="human",
                    commit=False,
                )
        store.conn.commit()

        plans, _skipped, _warnings, _ownership = build_export_plans(
            store=store,
            min_status="REVIEWED",
        )
        paths = {p.rel_path for p in plans}
        assert "0_MasterDB/Talent.txt" in paths
        assert "0_MasterDB/Abyss.txt" in paths
        assert "0_MasterDB/Caravan.txt" in paths
        assert "0_MasterDB/Enemies.txt" in paths
        assert "0_MasterDB/Z_Shared.txt" in paths

        shared_plan = next(p for p in plans if p.rel_path == "0_MasterDB/Z_Shared.txt")
        assert "=Shared Effect" in shared_plan.content

        # Gate 6: non-dialogue Caravan tables skip 65-char dialogue warnings; navi comments keep them
        val_cfg = ValidationConfig()
        long_4_lines = "\n".join(["A" * 70] * 4)
        res_buddy = validate_translation(
            entry={
                "entry_id": "b1",
                "source_table": "caravan_buddy",
                "field_path": "description",
                "category": "Caravan",
                "decoded_jp": "\u30c0\u30a4\u30b9\u3092\u632f\u308b",
                "source_sha256": "s1",
                "placeholders_json": "[]",
                "tags_json": "[]",
            },
            en_text=long_4_lines,
            glossary=glossary,
            val_config=val_cfg,
        )
        assert not ({w.code for w in res_buddy.warnings} & {"TOO_MANY_LINES", "LINE_TOO_LONG"})

        res_navi = validate_translation(
            entry={
                "entry_id": "n1",
                "source_table": "caravan_navi_comment",
                "field_path": "description",
                "category": "Caravan",
                "decoded_jp": "\u3053\u3093\u306b\u3061\u306f",
                "source_sha256": "s2",
                "placeholders_json": "[]",
                "tags_json": "[]",
            },
            en_text=long_4_lines,
            glossary=glossary,
            val_config=val_cfg,
        )
        assert {w.code for w in res_navi.warnings} >= {"TOO_MANY_LINES", "LINE_TOO_LONG"}


def test_global_exclude_blocks_caravan_buddy_name_and_skips_absent_tables(synthetic_env, tmp_path: Path) -> None:
    assert "caravan_buddy.name" in DEFAULT_GLOBAL_EXCLUDE_FIELDS
    assert EXPLICIT_FIELD_CONTEXTS[("caravan_buddy", "name")] == "unit_name"
    assert resolve_v3_entry_context("caravan_buddy", "name", "Caravan") == "unit_name"
    assert resolve_v3_entry_context("caravan_buddy", "description", "Caravan") == "ui"

    cfg, derived_db, tl_root = synthetic_env
    create_synthetic_derived_db(derived_db)
    _add_17_new_tables(derived_db)

    # Global EN DB contains ONLY caravan_buddy (missing the other 16 new tables)
    en_db = tmp_path / "global_en.db"
    conn = sqlite3.connect(str(en_db))
    try:
        conn.execute(
            "CREATE TABLE caravan_buddy ("
            "buddy_id INTEGER PRIMARY KEY, unit_id INTEGER, name TEXT, "
            "description TEXT, effect_description1 TEXT, effect_description2 TEXT)"
        )
        conn.execute(
            "INSERT INTO caravan_buddy VALUES (1001, 103601, 'KarylBad', "
            "'Reroll dice {0} time(s)', 'Left: {0} ({1})', 'Gain {0} miles')"
        )
        conn.commit()
    finally:
        conn.close()

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        res = import_global_masterdb(
            store=store,
            en_db_path=en_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
            source_tag="global_master.db_20230330",
        )
        assert "caravan_buddy.name" not in res.by_field
        assert res.by_field.get("caravan_buddy.description") == 1
        assert res.by_field.get("caravan_buddy.effect_description1") == 1
        assert res.by_field.get("caravan_buddy.effect_description2") == 1
