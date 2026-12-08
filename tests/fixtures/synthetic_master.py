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
            "id INTEGER NOT NULL, "
            "unit_id INTEGER NOT NULL, "
            "time INTEGER NOT NULL, "
            "trigger INTEGER NOT NULL, "
            "description TEXT NOT NULL, "
            "PRIMARY KEY (id, unit_id, time, trigger)"
            ");"
        ),
        "unit_skill_data": (
            "CREATE TABLE unit_skill_data ("
            "unit_id INTEGER PRIMARY KEY, "
            "union_burst INTEGER NOT NULL, "
            "main_skill_1 INTEGER NOT NULL, "
            "main_skill_2 INTEGER NOT NULL, "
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
            "id INTEGER NOT NULL, "
            "lv INTEGER NOT NULL, "
            "description TEXT NOT NULL, "
            "PRIMARY KEY (id, lv)"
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
                "INSERT INTO room_unit_comments(id, unit_id, time, trigger, description) "
                "VALUES (?, ?, ?, ?, ?);",
                (51, 100201, 1, 1, "\u304a\u306f\u3088\u3046"),
            )
        conn.commit()
    finally:
        conn.close()

    return db_path
