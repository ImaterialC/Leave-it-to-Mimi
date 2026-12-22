"""Tests for 3-state PriconneRe-TL indexing, manual-edit sync, and 4-form seeding."""

from __future__ import annotations

from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.xuat.codec import format_mimi_header
from mimi.xuat.indexer import index_priconnere_tl, sync_manual_edits
from mimi.xuat.seeder import seed_from_corpus


def test_indexer_3state_and_seeder(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    text_dir = cfg.tl_text_dir

    # Add a managed file + an ordinary unmanaged folder + conflicting and %3D keys
    managed_dir = text_dir / "Tips"
    managed_dir.mkdir(parents=True, exist_ok=True)
    managed_file = managed_dir / "Tips.txt"
    managed_file.write_text(
        format_mimi_header(category="Tips", tables=["tips"]) + "\n\u30d2\u30f3\u30c8=Hint\n",
        encoding="utf-8",
    )
    old_dir = text_dir / "Old"
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "items.txt").write_text("\u30dd\u30fc\u30b7\u30e7\u30f3=Potion\n", encoding="utf-8")

    # Scoped entry + conflicting value + %3D hazard entry
    (text_dir / "ScopedAndBad.txt").write_text(
        "#set scene 1\n"
        "\u30de\u30ca\u30b9\u30c8\u30fc\u30f3=Scoped Stone\n"
        "#unset scene 1\n"
        "\u5f37\u5316\u77f3=Stone A\n"
        "\u5f37\u5316\u77f3=Stone B\n"
        "\u56de\u5fa9\u30a2\u30a4\u30c6\u30e0=Heal%3DItem\n",
        encoding="utf-8",
    )

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        idx = index_priconnere_tl(
            store=store,
            tl_text_dir=text_dir,
            tl_config_ini=cfg.tl_config_ini,
        )
        assert idx.managed_files == 1
        assert idx.legacy_renamed_files == 0
        assert idx.unmanaged_files == 4  # LegacySkills.txt, Common.txt, ScopedAndBad.txt, Old/items.txt
        assert idx.config_settings.get("ignore_whitespace_in_dialogue") is True

        seed = seed_from_corpus(store)
        # Should seed: skill_data 1036001 name ("Cosmo Blue"), item 1 name ("Potion"),
        # skill_action 999000101 ("Slightly boosts all allies' ATK.")
        assert seed.seeded_count == 4
        assert seed.skipped_conflict == 1  # \u5f37\u5316\u77f3 conflict
        assert seed.skipped_hazard == 0  # Proper %3D escapes are seedable.
        seeded_equals = store.conn.execute(
            "SELECT t.en_text FROM translations t JOIN entries e USING(entry_id) "
            "WHERE e.source_table='item_data' AND e.field_path='description'"
        ).fetchone()
        assert seeded_equals["en_text"] == "Heal=Item"


def test_curated_story_title_file_wins_over_conflicting_corpus_values(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    title = "\u30ad\u30e7\u30a6\u30ab \u7b2c1\u8a71"
    (cfg.tl_text_dir / "en_story_titles.txt").write_text(f"{title}=Curated Title\n", encoding="utf-8")
    (cfg.tl_text_dir / "OtherTitles.txt").write_text(f"{title}=Conflicting Title\n", encoding="utf-8")
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(store=store, derived_db_path=derived_db, schema_path=cfg.extraction_schema_path, glossary=glossary)
        index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)
        seed_from_corpus(store)
        row = store.conn.execute(
            "SELECT t.en_text FROM translations t JOIN entries e USING(entry_id) "
            "WHERE e.source_table='story_detail' AND e.field_path='title'"
        ).fetchone()
        assert row["en_text"] == "Curated Title"


def test_manual_edit_detection_and_sync_edits(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    text_dir = cfg.tl_text_dir

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )

        # Register a Mimi-managed file on disk and in managed_files
        rel = "0_MasterDB/Units/Kyouka_103601.txt"
        target = text_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        initial = (
            format_mimi_header(category="Skills", tables=["skill_data"], unit_id=103601)
            + "\n\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc=Cosmo Blue\n"
        )
        target.write_text(initial, encoding="utf-8")
        import hashlib

        init_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        store.conn.execute(
            "INSERT INTO managed_files(rel_path, category, unit_id, file_sha256, entry_count, last_run_id, updated_at) "
            "VALUES (?, 'Skills', 103601, ?, 1, 'r1', '2026-01-01T00:00:00Z')",
            (rel, init_sha),
        )
        store.conn.commit()

        # Simulate human polishing the Mimi file directly
        edited = initial.replace("Cosmo Blue", "Cosmo Blue (Polished)")
        target.write_text(edited, encoding="utf-8")

        idx = index_priconnere_tl(store=store, tl_text_dir=text_dir)
        assert rel in idx.modified_managed_files

        sync_res = sync_manual_edits(store=store, tl_text_dir=text_dir)
        assert sync_res["files_synced"] == 1
        assert sync_res["entries_updated"] == 1

        tl = store.conn.execute(
            """
            SELECT t.en_text, t.status, t.origin
            FROM translations t
            JOIN entries e ON e.entry_id = t.entry_id
            WHERE e.source_table='skill_data' AND e.record_key='skill_id=1036001' AND e.field_path='name'
            """
        ).fetchone()
        assert tl["en_text"] == "Cosmo Blue (Polished)"
        assert tl["status"] == "APPROVED"
        assert tl["origin"] == "human"
