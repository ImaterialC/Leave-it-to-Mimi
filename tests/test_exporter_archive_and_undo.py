"""Tests for direct DB-category export, X_legacy rename, duplicate archival, and mimi undo."""

from __future__ import annotations

import pytest

from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.xuat.archiver import list_archive_runs, undo_run
from mimi.xuat.exporter import export_translations
from mimi.xuat.indexer import index_priconnere_tl


def _mark_all_skills_and_items_reviewed(store: WorkspaceStore) -> None:
    rows = store.conn.execute(
        "SELECT entry_id, source_sha256, decoded_jp, placeholders_json FROM entries "
        "WHERE presence_status='ACTIVE' AND category IN ('Skills', 'Items')"
    ).fetchall()
    for r in rows:
        jp = str(r["decoded_jp"])
        if jp == "\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc":
            en = "Cosmo Blue"
        elif jp == "\u30dd\u30fc\u30b7\u30e7\u30f3":
            en = "Potion"
        elif "{0}" in jp:
            en = "Deals {0} M.DMG to an enemy."
        else:
            en = f"EN_{r['entry_id'][:8]}"
        store.upsert_translation(
            entry_id=str(r["entry_id"]),
            source_sha256=str(r["source_sha256"]),
            en_text=en,
            status="REVIEWED",
            origin="human",
            commit=True,
        )


def test_direct_export_legacy_rename_archive_and_full_undo(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    text_dir = cfg.tl_text_dir

    # Add an unmanaged folder where ALL lines become duplicates so empty_files archival is also exercised
    all_dup_dir = text_dir / "Items"
    all_dup_dir.mkdir(parents=True, exist_ok=True)
    # Wait: Items/ is also a target folder -> let's put an extra legacy duplicate file outside Items/
    extra_dup = text_dir / "ExtraDup.txt"
    extra_dup.write_text("\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc=Cosmo Blue\n", encoding="utf-8")

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(
            store, priconne_tl_root=tl_root, overrides_path=cfg.glossary_overrides_path
        )
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        _mark_all_skills_and_items_reviewed(store)

        # Dry run must not write into PriconneRe-TL
        dry = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            apply_to_tl=False,
            dry_run=True,
        )
        assert dry.applied is False
        assert ("Skills", "Skills_legacy") in dry.folders_to_rename
        assert not (text_dir / "Skills_legacy").exists()

        # Real apply + archive duplicates (simulating default 'Y' prompt)
        exp = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            apply_to_tl=True,
            archive_duplicates_mode="prompt",
            confirm_archive_fn=lambda _n, _f, _rid: True,
        )
        assert exp.applied is True
        assert ("Skills", "Skills_legacy") in exp.folders_to_rename
        assert (text_dir / "Skills_legacy" / "LegacySkills.txt").is_file()
        assert (text_dir / "Skills" / "Kyouka_#103601.txt").is_file()
        assert (text_dir / "Skills" / "Kyouka(Halloween)_#110701.txt").is_file()
        assert (text_dir / "Skills" / "SkillActions_Regex.txt").is_file()
        assert (text_dir / "Items" / "Items.txt").is_file()

        # Verify SkillActions_Regex.txt contains valid r: rule
        regex_txt = (text_dir / "Skills" / "SkillActions_Regex.txt").read_text(encoding="utf-8")
        assert 'r:"^' in regex_txt and "$1" in regex_txt

        # Verify archive removed duplicate lines from LegacySkills.txt & Common.txt while keeping non-dups & r:
        assert exp.archive_summary is not None
        assert exp.archive_summary.lines_archived >= 3
        assert exp.archive_summary.empty_files_archived == 1  # ExtraDup.txt moved to archive
        assert not extra_dup.exists()

        leg_skills_after = (text_dir / "Skills_legacy" / "LegacySkills.txt").read_text(encoding="utf-8")
        assert "\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc=" not in leg_skills_after
        assert "\u672a\u767b\u9332\u30b9\u30ad\u30eb=Custom Legacy Skill" in leg_skills_after
        assert 'r:"^\u30c0\u30e1\u30fc\u30b8(\\d+)$"=Deals $1 damage' in leg_skills_after

        # Re-run export: Mimi-managed Skills/ must NOT be renamed to Skills_legacy_2!
        exp2 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            apply_to_tl=True,
            archive_duplicates_mode="yes",
        )
        assert exp2.folders_to_rename == []
        assert not (text_dir / "Skills_legacy_2").exists()

        # Undo run 2 then run 1 -> full restoration
        undo2 = undo_run(store=store, tl_text_dir=text_dir)
        assert undo2["run_id"] == exp2.run_id
        undo1 = undo_run(store=store, tl_text_dir=text_dir)
        assert undo1["run_id"] == exp.run_id
        assert extra_dup.is_file()
        assert (text_dir / "Skills" / "LegacySkills.txt").is_file()
        assert not (text_dir / "Skills_legacy").exists()
        assert not (text_dir / "Skills" / "Kyouka_#103601.txt").exists()
        assert "Cosmo Blue" in (text_dir / "Skills" / "LegacySkills.txt").read_text(encoding="utf-8")


def test_selective_undo_and_manual_edit_guard(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    text_dir = cfg.tl_text_dir

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(
            store, priconne_tl_root=tl_root, overrides_path=cfg.glossary_overrides_path
        )
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        _mark_all_skills_and_items_reviewed(store)

        exp = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            apply_to_tl=True,
            archive_duplicates_mode="yes",
        )
        runs = list_archive_runs(store)
        assert len(runs) == 1 and runs[0]["status"] == "ACTIVE"

        # Selective undo for Common.txt only
        sel = undo_run(store=store, tl_text_dir=text_dir, run_id=exp.run_id, target_file="Common.txt")
        assert sel["mode"] == "selective_file"
        assert "\u30dd\u30fc\u30b7\u30e7\u30f3=Potion" in (text_dir / "Common.txt").read_text(encoding="utf-8")

        # Re-run export must respect RESTORED status and skip re-archiving Common.txt!
        exp2 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            apply_to_tl=True,
            archive_duplicates_mode="yes",
        )
        assert exp2.duplicate_candidates_count == 0

        # Manual edit to a Mimi-managed file blocks blind overwrite unless --force
        kyouka_file = text_dir / "Skills" / "Kyouka_#103601.txt"
        kyouka_file.write_text(
            kyouka_file.read_text(encoding="utf-8") + "\n// manual edit\n",
            encoding="utf-8",
        )
        idx = index_priconnere_tl(store=store, tl_text_dir=text_dir)
        assert "Skills/Kyouka_#103601.txt" in idx.modified_managed_files
        with pytest.raises(RuntimeError, match="Manual edits detected"):
            export_translations(
                store=store,
                tl_root=tl_root,
                tl_text_dir=text_dir,
                staging_dir=cfg.staging_dir,
                archive_dir=cfg.archive_dir,
                min_status="REVIEWED",
                apply_to_tl=True,
                force_overwrite_manual=False,
            )
