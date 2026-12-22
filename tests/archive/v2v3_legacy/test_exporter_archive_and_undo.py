"""Tests for managed-tree export, opt-in retirement, manifests, and undo."""

from __future__ import annotations

import json

import pytest

from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.xuat.archiver import list_archive_runs, undo_run
from mimi.xuat.codec import parse_xuat_line
from mimi.xuat.exporter import export_translations
from mimi.xuat.indexer import index_priconnere_tl, sync_manual_edits


def _mark_all_skills_and_items_reviewed(store: WorkspaceStore) -> None:
    rows = store.conn.execute(
        "SELECT entry_id, source_sha256, decoded_jp FROM entries "
        "WHERE presence_status='ACTIVE' AND category IN ('Skills', 'Items')"
    ).fetchall()
    for row in rows:
        jp = str(row["decoded_jp"])
        en = "Cosmo Blue" if jp == "\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc" else (
            "Potion" if jp == "\u30dd\u30fc\u30b7\u30e7\u30f3" else f"EN_{row['entry_id'][:8]}"
        )
        store.upsert_translation(
            entry_id=str(row["entry_id"]),
            source_sha256=str(row["source_sha256"]),
            en_text=en,
            status="REVIEWED",
            origin="human",
            commit=True,
        )


def _prepare(synthetic_env):
    cfg, derived_db, tl_root = synthetic_env
    store = WorkspaceStore(cfg.workspace_db_path)
    glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
    extract_derived_db(
        store=store,
        derived_db_path=derived_db,
        schema_path=cfg.extraction_schema_path,
        glossary=glossary,
    )
    _mark_all_skills_and_items_reviewed(store)
    return cfg, tl_root, store


def test_default_export_is_read_only_and_stage_uses_masterdb_layout(synthetic_env) -> None:
    cfg, tl_root, store = _prepare(synthetic_env)
    try:
        original = (cfg.tl_text_dir / "Skills" / "LegacySkills.txt").read_bytes()
        dry = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", dry_run=True,
        )
        assert dry.dry_run and not dry.applied and not dry.staged
        assert not (cfg.staging_dir / "0_MasterDB").exists()
        assert (cfg.tl_text_dir / "Skills" / "LegacySkills.txt").read_bytes() == original

        staged = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", stage=True,
        )
        root = cfg.staging_dir / "0_MasterDB"
        assert staged.staged and not staged.applied
        assert root.is_dir()
        assert (root / "Units").is_dir()
        assert (root / "Z_Shared.txt").is_file()
        assert (cfg.tl_text_dir / "Skills" / "LegacySkills.txt").read_bytes() == original
        assert not (cfg.tl_text_dir / "0_MasterDB").exists()
    finally:
        store.close()


def test_full_apply_manifest_opt_in_retirement_and_lifo_undo(synthetic_env) -> None:
    cfg, tl_root, store = _prepare(synthetic_env)
    try:
        extra_dup = cfg.tl_text_dir / "ExtraDup.txt"
        original_bytes = b"\xef\xbb\xbf" + "\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc=Cosmo Blue\n".encode("utf-8")
        extra_dup.write_bytes(original_bytes)
        conflict_dup = cfg.tl_text_dir / "ConflictDup.txt"
        conflict_dup.write_text("\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc=Different English\n", encoding="utf-8")
        exp = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True, retire_duplicates="identical",
        )
        managed = cfg.tl_text_dir / "0_MasterDB"
        assert exp.applied
        assert (managed / "Z_Shared.txt").is_file()
        assert (managed / "Units").is_dir()
        assert list((managed / "Units").glob("*.txt"))
        assert not (cfg.tl_text_dir / "Skills").joinpath("Kyouka_103601.txt").exists()
        manifest_path = cfg.archive_dir / exp.run_id / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["state"] == "COMMITTED"
        assert manifest["created_managed_files"]
        assert exp.archive_summary is not None
        assert exp.archive_summary.identical_archived > 0
        assert exp.archive_summary.conflicting_skipped > 0
        assert conflict_dup.is_file()

        runs = list_archive_runs(store)
        assert runs and runs[0]["run_id"] == exp.run_id
        exp_all = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True, retire_duplicates="all",
        )
        assert exp_all.archive_summary is not None
        assert exp_all.archive_summary.conflicting_archived > 0
        assert not conflict_dup.exists()
        with pytest.raises(RuntimeError, match="LIFO undo guard"):
            undo_run(store=store, tl_text_dir=cfg.tl_text_dir, run_id=exp.run_id)
        managed_path = cfg.tl_text_dir / "0_MasterDB" / "Z_Shared.txt"
        managed_bytes = managed_path.read_bytes()
        managed_path.write_bytes(managed_bytes + b"// external edit\n")
        with pytest.raises(RuntimeError, match="Destination hash mismatch"):
            undo_run(store=store, tl_text_dir=cfg.tl_text_dir)
        managed_path.write_bytes(managed_bytes)
        undone_all = undo_run(store=store, tl_text_dir=cfg.tl_text_dir)
        assert undone_all["run_id"] == exp_all.run_id
        assert conflict_dup.is_file()
        undone = undo_run(store=store, tl_text_dir=cfg.tl_text_dir)
        assert undone["run_id"] == exp.run_id
        assert not managed.exists()
        assert extra_dup.is_file()
        assert extra_dup.read_bytes() == original_bytes
        statuses = {r[0] for r in store.conn.execute("SELECT DISTINCT status FROM archived_lines")}
        assert "UNDONE" in statuses
    finally:
        store.close()


def test_apply_rejects_partial_filters_and_archive_inside_target(synthetic_env) -> None:
    cfg, tl_root, store = _prepare(synthetic_env)
    try:
        with pytest.raises(ValueError, match="Partial --category / --unit"):
            export_translations(
                store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
                staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
                apply_to_tl=True, categories=["Skills"],
            )
        with pytest.raises(ValueError, match="outside"):
            export_translations(
                store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
                staging_dir=cfg.staging_dir,
                archive_dir=tl_root / "data" / "archive", apply_to_tl=True,
            )
    finally:
        store.close()


def test_apply_distinguishes_missing_from_modified_managed_files(synthetic_env) -> None:
    cfg, tl_root, store = _prepare(synthetic_env)
    try:
        first = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True,
        )
        managed_root = cfg.tl_text_dir / "0_MasterDB"
        managed = next(path for path in managed_root.rglob("*.txt") if path.is_file())
        managed.unlink()
        with pytest.raises(RuntimeError, match=r"Missing Mimi-managed file\(s\) on disk"):
            export_translations(
                store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
                staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
                min_status="REVIEWED", apply_to_tl=True,
            )
        repaired = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True, reconcile_missing=True,
        )
        assert first.applied and repaired.applied and managed.is_file()

        managed.write_bytes(managed.read_bytes() + b"// local edit\n")
        with pytest.raises(RuntimeError, match=r"Manual edits detected in Mimi-managed file\(s\)"):
            export_translations(
                store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
                staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
                min_status="REVIEWED", apply_to_tl=True, reconcile_missing=True,
            )
    finally:
        store.close()


def test_min_status_orphan_pruning_and_sync_edits_blocks_regex_and_deletion(synthetic_env) -> None:
    cfg, tl_root, store = _prepare(synthetic_env)
    try:
        export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True, include_skill_action_regex=True,
        )
        managed_files = store.conn.execute("SELECT rel_path FROM managed_files").fetchall()
        assert managed_files
        # A stricter threshold preserves a previously exported file as an orphan.
        store.conn.execute("UPDATE translations SET status='SEEDED'")
        store.conn.commit()
        strict = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="APPROVED", apply_to_tl=True, include_skill_action_regex=True,
        )
        assert strict.orphans_pruned == 0
        assert any("Preserved" in warning for warning in strict.warnings)
        # Returning to the prior threshold makes those stale managed files safe to prune.
        pruned = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True, include_skill_action_regex=True,
        )
        assert pruned.orphans_pruned == len(managed_files)

        # Recreate managed content, index its baseline, then verify regex edits and deletion block sync.
        store.conn.execute("UPDATE translations SET status='REVIEWED'")
        store.conn.commit()
        export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True, include_skill_action_regex=True,
        )
        index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)
        unit_file = next(
            path for path in (cfg.tl_text_dir / "0_MasterDB" / "Units").glob("*.txt")
            if any(line.startswith(("r:", "sr:")) for line in path.read_text(encoding="utf-8").splitlines())
        )
        content = unit_file.read_text(encoding="utf-8")
        regex_line = next(line for line in content.splitlines() if line.startswith(("r:", "sr:")))
        literal_line = next(
            line for line_no, line in enumerate(content.splitlines(), start=1)
            if parse_xuat_line(line, line_no).kind == "entry"
        )
        edited = content.replace(regex_line, regex_line.replace("$", "X", 1)).replace(literal_line + "\n", "", 1)
        unit_file.write_text(edited, encoding="utf-8")
        blocked = sync_manual_edits(store=store, tl_text_dir=cfg.tl_text_dir)
        assert blocked["files_blocked"] >= 1
        reasons = " ".join(blocked["blocked_reasons"])
        assert "manual regex edit/addition/deletion" in reasons
        assert "managed literal line(s) deleted" in reasons
    finally:
        store.close()
