"""Pure-Python synthetic Master DB fixture builder (ASCII \\uXXXX escapes only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def build_synthetic_derived_db(
    db_path: Path,
    *,
    include_optional: bool = True,
    extra_skill_action_col: str | None = None,
    extra_unit_skill_col: str | None = None,
    drop_table: str | None = None,
    wrong_pk_table: str | None = None,
    malformed_rf_table: bool = False,
) -> Path:
    """Create a closed, journal-free synthetic `master_cdb_derived.db` fixture."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    unit_skill_extra = (
        f", {extra_unit_skill_col} INTEGER DEFAULT 0" if extra_unit_skill_col else ""
    )
    skill_data_extra = (
        f", {extra_skill_action_col} INTEGER DEFAULT 0" if extra_skill_action_col else ""
    )

    tables: dict[str, str] = {
        "unit_data": (
            "CREATE TABLE unit_data ("
            "unit_id INTEGER PRIMARY KEY, "
            "unit_name TEXT NOT NULL, "
            "comment TEXT NOT NULL"
            ");"
        ),
        "unit_profile": (
            "CREATE TABLE unit_profile ("
            "unit_id INTEGER PRIMARY KEY, "
            "age TEXT NOT NULL, "
            "self_text TEXT NOT NULL"
            ");"
        ),
        "unit_comments": (
            "CREATE TABLE unit_comments ("
            "id INTEGER PRIMARY KEY, "
            "unit_id INTEGER NOT NULL, "
            "description TEXT NOT NULL"
            ");"
        ),
        "room_unit_comments": (
            "CREATE TABLE room_unit_comments ("
            "unit_id INTEGER NOT NULL, "
            "trigger INTEGER NOT NULL, "
            "voice_id INTEGER NOT NULL, "
            "time INTEGER NOT NULL, "
            "description TEXT NOT NULL, "
            "face_id INTEGER NOT NULL DEFAULT 0, "
            "id INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (unit_id, trigger, voice_id, time)"
            ");"
        ),
        "unit_skill_data": (
            "CREATE TABLE unit_skill_data ("
            "unit_id INTEGER PRIMARY KEY, "
            "union_burst INTEGER NOT NULL, "
            "main_skill_1 INTEGER NOT NULL, "
            "main_skill_2 INTEGER NOT NULL, "
            "main_skill_3 INTEGER NOT NULL DEFAULT 0, "
            "main_skill_4 INTEGER NOT NULL DEFAULT 0, "
            "main_skill_revolution_1 INTEGER NOT NULL DEFAULT 0, "
            "ex_skill_1 INTEGER NOT NULL"
            f"{unit_skill_extra}"
            ");"
        ),
        "skill_data": (
            "CREATE TABLE skill_data ("
            "skill_id INTEGER PRIMARY KEY, "
            "name TEXT NOT NULL, "
            "description TEXT NOT NULL, "
            "action_1 INTEGER NOT NULL, "
            "action_2 INTEGER NOT NULL"
            f"{skill_data_extra}"
            ");"
        ),
        "skill_action": (
            "CREATE TABLE skill_action ("
            "action_id INTEGER PRIMARY KEY, "
            "description TEXT NOT NULL"
            ");"
        ),
    }

    if include_optional:
        if malformed_rf_table:
            tables["unit_skill_data_rf"] = (
                "CREATE TABLE unit_skill_data_rf ("
                "id INTEGER PRIMARY KEY, "
                "renamed_col INTEGER NOT NULL"
                ");"
            )
        else:
            tables["unit_skill_data_rf"] = (
                "CREATE TABLE unit_skill_data_rf ("
                "id INTEGER PRIMARY KEY, "
                "skill_id INTEGER NOT NULL, "
                "rf_skill_id INTEGER NOT NULL"
                ");"
            )
        tables["item_data"] = (
            "CREATE TABLE item_data ("
            "item_id INTEGER PRIMARY KEY, "
            "item_name TEXT NOT NULL, "
            "description TEXT NOT NULL"
            ");"
        )
        tables["room_item_detail"] = (
            "CREATE TABLE room_item_detail ("
            "room_item_id INTEGER NOT NULL, "
            "level INTEGER NOT NULL, "
            "item_detail TEXT NOT NULL, "
            "PRIMARY KEY (room_item_id, level)"
            ");"
        )

    if wrong_pk_table and wrong_pk_table in tables:
        tables[wrong_pk_table] = (
            f"CREATE TABLE {wrong_pk_table} ("
            "wrong_id INTEGER PRIMARY KEY, "
            "description TEXT NOT NULL"
            ");"
        )

    if drop_table and drop_table in tables:
        del tables[drop_table]

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = DELETE;")
        for ddl in tables.values():
            conn.execute(ddl)

        if "unit_data" in tables and wrong_pk_table != "unit_data":
            conn.execute(
                "INSERT INTO unit_data(unit_id, unit_name, comment) VALUES (?, ?, ?);",
                (
                    100101,
                    "\u30c6\u30b9\u30c8\u30e6\u30cb\u30c3\u30c8",
                    "\u3053\u3093\u306b\u3061\u306f",
                ),
            )
        if "skill_data" in tables and wrong_pk_table != "skill_data":
            conn.execute(
                "INSERT INTO skill_data(skill_id, name, description, action_1, action_2) "
                "VALUES (?, ?, ?, ?, ?);",
                (
                    1001001,
                    "\u30c6\u30b9\u30c8\u30b9\u30ad\u30eb",
                    "\u30c6\u30b9\u30c8",
                    100100101,
                    0,
                ),
            )
        if "room_unit_comments" in tables and wrong_pk_table != "room_unit_comments":
            conn.execute(
                "INSERT INTO room_unit_comments("
                "unit_id, trigger, voice_id, time, description, face_id, id"
                ") VALUES (?, ?, ?, ?, ?, ?, ?);",
                (100201, 1, 10, 1, "\u304a\u306f\u3088\u3046", 0, 51),
            )
        conn.commit()
    finally:
        conn.close()

    return db_path


def build_stage2_derived_db(
    db_path: Path,
    *,
    raw_newline_style: str = "escaped",
    share_unit1_skill: bool = False,
    modify_unit1_comment: bool = False,
    drop_unit2_comment: bool = False,
    item_count: int = 25,
    rf_base_skill_id: int = 1001001,
    unit1_name: str = "\u30e6\u30cb\u30c3\u30c8A",
    extra_rf_chain_depth: int = 0,
) -> Path:
    """Create a rich Stage 2 synthetic Master DB for relational + delta tests.

    Uses pure ASCII \\uXXXX escapes only.
    - Units: 100101 (Unit A), 100201 (Unit B).
    - Skills:
      - 1001001: Unit A `union_burst` (or also shared with Unit B when `share_unit1_skill=True`).
      - 1001002: Unit A `ex_skill_1` (lets tests retarget RF base skill within same Unit A).
      - 1001003: Unit A `main_skill_revolution_1` (verifies revolution slot ownership).
      - 1001999: RF upgrade of `rf_base_skill_id` via `unit_skill_data_rf`.
      - 9000001: shared skill owned by both Unit A and Unit B.
      - 9000002: unowned skill (`SHARED`).
    - Actions:
      - 100100101: linked from skill 1001001 (`action_1`).
      - 900000101: linked from shared skill 9000001 (`depend_action_1`).
    - Global items: `item_count` rows in `item_data` (`item_id` 1..`item_count`).
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    nl = "\\n" if raw_newline_style == "escaped" else "\n"
    unit1_comment = (
        f"\u65b0\u3057\u3044\u30b3\u30e1\u30f3\u30c8{nl}v2"
        if modify_unit1_comment
        else f"\u3053\u3093\u306b\u3061\u306f{nl}\u3088\u308d\u3057\u304f"
    )
    unit2_main_skill_2 = 1001001 if share_unit1_skill else 0

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.executescript(
            """
            CREATE TABLE unit_data (
                unit_id INTEGER PRIMARY KEY,
                unit_name TEXT NOT NULL,
                comment TEXT NOT NULL
            );
            CREATE TABLE unit_profile (
                unit_id INTEGER PRIMARY KEY,
                age TEXT NOT NULL,
                self_text TEXT NOT NULL
            );
            CREATE TABLE unit_comments (
                id INTEGER PRIMARY KEY,
                unit_id INTEGER NOT NULL,
                description TEXT NOT NULL
            );
            CREATE TABLE room_unit_comments (
                unit_id INTEGER NOT NULL,
                trigger INTEGER NOT NULL,
                voice_id INTEGER NOT NULL,
                time INTEGER NOT NULL,
                description TEXT NOT NULL,
                face_id INTEGER NOT NULL DEFAULT 0,
                id INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (unit_id, trigger, voice_id, time)
            );
            CREATE TABLE unit_skill_data (
                unit_id INTEGER PRIMARY KEY,
                union_burst INTEGER NOT NULL,
                main_skill_1 INTEGER NOT NULL,
                main_skill_2 INTEGER NOT NULL,
                main_skill_revolution_1 INTEGER NOT NULL DEFAULT 0,
                ex_skill_1 INTEGER NOT NULL
            );
            CREATE TABLE unit_skill_data_rf (
                id INTEGER PRIMARY KEY,
                skill_id INTEGER NOT NULL,
                rf_skill_id INTEGER NOT NULL
            );
            CREATE TABLE skill_data (
                skill_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                action_1 INTEGER NOT NULL,
                depend_action_1 INTEGER NOT NULL
            );
            CREATE TABLE skill_action (
                action_id INTEGER PRIMARY KEY,
                description TEXT NOT NULL
            );
            CREATE TABLE item_data (
                item_id INTEGER PRIMARY KEY,
                item_name TEXT NOT NULL,
                description TEXT NOT NULL
            );
            CREATE TABLE room_item_detail (
                room_item_id INTEGER NOT NULL,
                level INTEGER NOT NULL,
                item_detail TEXT NOT NULL,
                PRIMARY KEY (room_item_id, level)
            );
            """
        )

        conn.executemany(
            "INSERT INTO unit_data(unit_id, unit_name, comment) VALUES (?, ?, ?);",
            [
                (100101, unit1_name, unit1_comment),
                (100201, "\u30e6\u30cb\u30c3\u30c8B", "\u304a\u306f\u3088\u3046"),
            ],
        )
        conn.executemany(
            "INSERT INTO unit_profile(unit_id, age, self_text) VALUES (?, ?, ?);",
            [
                (100101, "17", "\u30d7\u30ed\u30d5\u30a3\u30fc\u30ebA"),
                (100201, "15", "\u30d7\u30ed\u30d5\u30a3\u30fc\u30ebB"),
            ],
        )
        comments = [(1001001, 100101, "\u30b3\u30e1\u30f3\u30c8A")]
        if not drop_unit2_comment:
            comments.append((1002001, 100201, "\u30b3\u30e1\u30f3\u30c8B"))
        conn.executemany(
            "INSERT INTO unit_comments(id, unit_id, description) VALUES (?, ?, ?);",
            comments,
        )
        conn.execute(
            "INSERT INTO room_unit_comments("
            "unit_id, trigger, voice_id, time, description, face_id, id"
            ") VALUES (?, ?, ?, ?, ?, ?, ?);",
            (100201, 1, 10, 1, "\u30ae\u30eb\u30c9\u30cf\u30a6\u30b9", 0, 51),
        )
        conn.execute(
            "INSERT INTO room_item_detail(room_item_id, level, item_detail) VALUES (?, ?, ?);",
            (10001, 1, "\u30eb\u30fc\u30e0\u8a73\u7d30"),
        )
        conn.executemany(
            "INSERT INTO unit_skill_data("
            "unit_id, union_burst, main_skill_1, main_skill_2, "
            "main_skill_revolution_1, ex_skill_1"
            ") VALUES (?, ?, ?, ?, ?, ?);",
            [
                (100101, 1001001, 9000001, 0, 1001003, 1001002),
                (100201, 0, 9000001, unit2_main_skill_2, 0, 0),
            ],
        )
        rf_rows: list[tuple[int, int, int]] = [(1, rf_base_skill_id, 1001999)]
        skill_rows: list[tuple[int, str, str, int, int]] = [
            (
                1001001,
                "\u30b9\u30ad\u30ebA",
                "<color=#FF0000>{0}</color>\u30c0\u30e1\u30fc\u30b8",
                100100101,
                0,
            ),
            (
                1001002,
                "\u30b9\u30ad\u30ebA-EX",
                "\u653b\u6483\u529b\u30a2\u30c3\u30d7",
                0,
                0,
            ),
            (
                1001003,
                "\u30b9\u30ad\u30ebA-REV",
                "\u9769\u547d\u30b9\u30ad\u30eb",
                0,
                0,
            ),
            (
                1001999,
                "\u30b9\u30ad\u30ebA+",
                "\u5f37\u5316{0}\u30c0\u30e1\u30fc\u30b8",
                0,
                0,
            ),
            (
                9000001,
                "\u5171\u6709\u30b9\u30ad\u30eb",
                "\u5171\u6709\u52b9\u679c",
                0,
                900000101,
            ),
            (
                9000002,
                "\u672a\u5272\u5f53\u30b9\u30ad\u30eb",
                "\u5358\u4f53\u52b9\u679c",
                0,
                0,
            ),
        ]

        if extra_rf_chain_depth > 0:
            prev_sid = 1001999
            rf_id = 2
            for hop in range(1, extra_rf_chain_depth + 1):
                next_sid = 2000000 + hop
                rf_rows.append((rf_id, prev_sid, next_sid))
                rf_id += 1
                skill_rows.append(
                    (next_sid, f"RFChain{hop}", f"RFChainDesc{hop}", 0, 0)
                )
                prev_sid = next_sid
            rf_rows.append((rf_id, prev_sid, 1001999))

        conn.executemany(
            "INSERT INTO unit_skill_data_rf(id, skill_id, rf_skill_id) VALUES (?, ?, ?);",
            rf_rows,
        )
        conn.executemany(
            "INSERT INTO skill_data(skill_id, name, description, action_1, depend_action_1) "
            "VALUES (?, ?, ?, ?, ?);",
            skill_rows,
        )
        conn.executemany(
            "INSERT INTO skill_action(action_id, description) VALUES (?, ?);",
            [
                (100100101, "\u30a2\u30af\u30b7\u30e7\u30f3A"),
                (900000101, "\u5171\u6709\u30a2\u30af\u30b7\u30e7\u30f3"),
            ],
        )
        conn.executemany(
            "INSERT INTO item_data(item_id, item_name, description) VALUES (?, ?, ?);",
            [
                (idx, f"\u30a2\u30a4\u30c6\u30e0{idx}", f"\u8aac\u660e{idx}")
                for idx in range(1, item_count + 1)
            ],
        )
        conn.commit()
    finally:
        conn.close()

    return db_path
