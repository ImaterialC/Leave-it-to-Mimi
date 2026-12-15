"""Tests for master_cdb_derived.db extraction, relation graph, safety, and patch deltas."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from tests.conftest import create_synthetic_derived_db

from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import SchemaDriftError, extract_derived_db
from mimi.extract.glossary_sync import GlossaryBundle, GlossaryEntry, load_and_sync_glossary
from mimi.extract.readonly import DatabaseSafetyError


def test_resolve_unit_name_filename_format() -> None:
    bundle = GlossaryBundle(
        characters={
            "\u30ad\u30e7\u30a6\u30ab": GlossaryEntry(
                kind="character", jp="\u30ad\u30e7\u30a6\u30ab", preferred_en="Kyouka"
            ),
            "\u30a2\u30ad\u30ce\uff08\u30b5\u30de\u30fc\uff09": GlossaryEntry(
                kind="character",
                jp="\u30a2\u30ad\u30ce\uff08\u30b5\u30de\u30fc\uff09",
                preferred_en="Akino (Summer)",
            ),
        },
        variants={"\u30cf\u30ed\u30a6\u30a3\u30f3": "Halloween"},
    )
    assert bundle.resolve_unit_name("\u30ad\u30e7\u30a6\u30ab", "", 103601) == (
        "Kyouka",
        "Kyouka_#103601",
    )
    assert bundle.resolve_unit_name(
        "\u30ad\u30e7\u30a6\u30ab", "\u30cf\u30ed\u30a6\u30a3\u30f3", 110701
    ) == ("Kyouka (Halloween)", "Kyouka(Halloween)_#110701")
    # Explicit full-name entry compacts space before '(' in file_stem
    assert bundle.resolve_unit_name(
        "\u30a2\u30ad\u30ce", "\u30b5\u30de\u30fc", 114801
    ) == ("Akino (Summer)", "Akino(Summer)_#114801")
    # Unknown variant falls back cleanly without duplicating unit_id
    assert bundle.resolve_unit_name(
        "\u30ad\u30e7\u30a6\u30ab", "\u672a\u77e5", 119901
    ) == ("Kyouka (119901)", "Kyouka_#119901")
    # Unknown base unit uses Unit_#ID
    assert bundle.resolve_unit_name("\u672a\u767b\u9332", "", 999901) == ("", "Unit_#999901")


def test_extract_relations_variants_and_deltas(synthetic_env, tmp_path: Path) -> None:
    cfg, derived_db, tl_root = synthetic_env

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(
            store,
            priconne_tl_root=tl_root,
            overrides_path=cfg.glossary_overrides_path,
        )
        res1 = extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        assert res1.tables_processed >= 7
        assert res1.unit_count == 2
        assert res1.new_entries == res1.total_extracted
        assert res1.changed_entries_marked_stale == 0

        # Verify unit variant naming with _#ID suffix
        units = {
            r["unit_id"]: dict(r)
            for r in store.conn.execute("SELECT * FROM units").fetchall()
        }
        assert units[103601]["file_stem"] == "Kyouka_#103601"
        assert units[110701]["file_stem"] == "Kyouka(Halloween)_#110701"

        # Verify RF skill (1036099) inherited Kyouka (103601) ownership
        rf_row = store.conn.execute(
            "SELECT owner_scope, primary_unit_id FROM entries "
            "WHERE source_table='skill_data' AND record_key='skill_id=1036099' AND field_path='name'"
        ).fetchone()
        assert rf_row["owner_scope"] == "SINGLE_UNIT"
        assert rf_row["primary_unit_id"] == 103601

        # Verify skill_action {0} marked as skill_action_regex
        sa_row = store.conn.execute(
            "SELECT export_mode, primary_unit_id FROM entries "
            "WHERE source_table='skill_action' AND record_key='action_id=103600101' AND field_path='description'"
        ).fetchone()
        assert sa_row["export_mode"] == "skill_action_regex"
        assert sa_row["primary_unit_id"] == 103601

        # Verify 01/31/61 comment suffix resolution
        skin_comment = store.conn.execute(
            "SELECT primary_unit_id FROM entries "
            "WHERE source_table='unit_comments' AND record_key='id=2'"
        ).fetchone()
        star6_comment = store.conn.execute(
            "SELECT primary_unit_id FROM entries "
            "WHERE source_table='unit_comments' AND record_key='id=3'"
        ).fetchone()
        assert skin_comment["primary_unit_id"] == 103601
        assert star6_comment["primary_unit_id"] == 103601

        # Mark unit_data.comment for 103601 as APPROVED before simulating patch update
        comment_row = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries "
            "WHERE source_table='unit_data' AND record_key='unit_id=103601' AND field_path='comment'"
        ).fetchone()
        store.upsert_translation(
            entry_id=str(comment_row["entry_id"]),
            source_sha256=str(comment_row["source_sha256"]),
            en_text="Backline mage\nTest",
            status="APPROVED",
            origin="human",
            commit=True,
        )

        # Patch v2: changed unit_data.comment and dropped item_data item_id=2
        create_synthetic_derived_db(derived_db, changed_comment=True, drop_item_2=True)
        res2 = extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        assert res2.changed_entries_marked_stale == 1
        assert res2.removed_entries == 2  # item_id=2 has item_name + description
        assert res2.unchanged_entries == res1.total_extracted - 3

        tl_after = store.conn.execute(
            "SELECT status FROM translations WHERE entry_id = ?", (comment_row["entry_id"],)
        ).fetchone()
        assert tl_after["status"] == "STALE"


def test_sidecar_refusal_and_schema_drift(synthetic_env, tmp_path: Path) -> None:
    cfg, derived_db, tl_root = synthetic_env

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)

        # Active WAL sidecar must be refused unless copy_snapshot=True
        wal_path = Path(f"{derived_db}-wal")
        wal_path.write_bytes(b"")
        with pytest.raises(DatabaseSafetyError):
            extract_derived_db(
                store=store,
                derived_db_path=derived_db,
                schema_path=cfg.extraction_schema_path,
                glossary=glossary,
                copy_snapshot=False,
            )

        res = extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
            copy_snapshot=True,
        )
        assert res.total_extracted > 0
        wal_path.unlink()

        # Missing required table raises SchemaDriftError
        broken_db = create_synthetic_derived_db(tmp_path / "broken.db", omit_required=True)
        with pytest.raises(SchemaDriftError):
            extract_derived_db(
                store=store,
                derived_db_path=broken_db,
                schema_path=cfg.extraction_schema_path,
                glossary=glossary,
            )


def test_optional_ref_master_db_never_imports_english(synthetic_env, tmp_path: Path) -> None:
    cfg, derived_db, tl_root = synthetic_env
    ref_db = tmp_path / "ref_master.db"
    conn = sqlite3.connect(str(ref_db))
    conn.executescript(
        """
        CREATE TABLE unit_skill_data (unit_id INTEGER PRIMARY KEY, main_skill_9 INTEGER);
        CREATE TABLE skill_data (skill_id INTEGER PRIMARY KEY, action_10 INTEGER, name TEXT);
        INSERT INTO unit_skill_data VALUES (103601, 9990001);
        INSERT INTO skill_data VALUES (9990001, 999000101, 'RoboNinon English Should Never Seed');
        """
    )
    conn.commit()
    conn.close()

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
            ref_master_db_path=ref_db,
        )
        # 9990001 now attributed to 103601 via ref_master_db, but translations table remains empty!
        sk = store.conn.execute(
            "SELECT owner_scope, primary_unit_id FROM entries "
            "WHERE source_table='skill_data' AND record_key='skill_id=9990001' AND field_path='name'"
        ).fetchone()
        assert sk["owner_scope"] == "SINGLE_UNIT"
        assert sk["primary_unit_id"] == 103601
        assert store.conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0] == 0
