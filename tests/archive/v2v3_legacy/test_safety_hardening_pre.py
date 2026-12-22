"""Offline regression tests for M-GCV3-02-PRE core pipeline safety hardening.

Covers the 7 standalone safety fixes triaged from the 2026-12-19 sandbox review.
Uses synthetic temporary fixtures only; compatible with both Windows and Linux.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from mimi.cli import main
from mimi.config import repo_root
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import (
    GlossaryProfileError,
    load_and_sync_glossary,
    require_v2_workspace_snapshot,
)
from mimi.extract.readonly import (
    DatabaseSafetyError,
    assert_workspace_not_aliasing_sources,
    open_readonly_sqlite,
)
from mimi.workpack.splitter import split_workpacks
from mimi.xuat.archiver import DuplicateCandidate, archive_duplicates, find_duplicate_lines, undo_run
from mimi.xuat.codec import verify_dotnet_regex
from mimi.xuat.exporter import export_translations


@pytest.fixture
def sample(synthetic_env):
    cfg, db, root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=root)
        extract_derived_db(
            store=store,
            derived_db_path=db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        wp = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
        ).workpack_ids[0]
        item = store.conn.execute(
            "SELECT * FROM workpack_items WHERE workpack_id = ?", (wp,)
        ).fetchone()
        yield cfg, store, glossary, item


def _approve(sample, text: str = "Human") -> None:
    _, store, _, item = sample
    store.upsert_translation(
        entry_id=item["entry_id"],
        source_sha256=item["source_sha256"],
        en_text=text,
        origin="human",
        status="APPROVED",
        commit=True,
    )


def _apply_tree(sample, *, force: bool = False, retire_duplicates: str = "none"):
    cfg, store, _, _ = sample
    return export_translations(
        store=store,
        tl_root=cfg.priconne_tl_root,
        tl_text_dir=cfg.tl_text_dir,
        staging_dir=cfg.staging_dir,
        archive_dir=cfg.archive_dir,
        apply_to_tl=True,
        force_overwrite_manual=force,
        retire_duplicates=retire_duplicates,
    )


# ---------------------------------------------------------------------------
# Item 1: Workspace / source alias guard
# ---------------------------------------------------------------------------


def test_workspace_source_hardlink_alias_rejected(tmp_path: Path, capsys) -> None:
    src = tmp_path / "source.db"
    alias = tmp_path / "alias.db"
    conn = sqlite3.connect(src)
    try:
        conn.execute("CREATE TABLE original(id INTEGER)")
        conn.commit()
    finally:
        conn.close()
    try:
        os.link(src, alias)
    except OSError as exc:
        pytest.skip(f"Hard links unsupported on this filesystem: {exc}")

    before = src.read_bytes()
    rc = main(["--json", "--derived-db", str(src), "--workspace-db", str(alias), "status"])
    assert rc == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "DATABASE_SAFETY_ERROR"
    assert src.read_bytes() == before


def test_workspace_alias_guard_covers_all_configured_inputs(tmp_path: Path, capsys) -> None:
    derived = tmp_path / "derived.db"
    ref_db = tmp_path / "ref.db"
    glossary = tmp_path / "glossary.json"
    for p, content in (
        (derived, b"derived"),
        (ref_db, b"ref"),
        (glossary, b"{}"),
    ):
        p.write_bytes(content)

    # Canonical traversal collision
    sub = tmp_path / "sub"
    sub.mkdir()
    for target in (derived, ref_db, glossary):
        via_parent = sub / ".." / target.name
        with pytest.raises(DatabaseSafetyError):
            assert_workspace_not_aliasing_sources(via_parent, (derived, ref_db, glossary))

    # CLI rejects ref DB and glossary aliases before WorkspaceStore creation
    for flag, target in (("--ref-master-db", ref_db), ("--glossary-path", glossary)):
        before = target.read_bytes()
        rc = main(
            [
                "--json",
                "--derived-db",
                str(derived),
                flag,
                str(target),
                "--workspace-db",
                str(target),
                "status",
            ]
        )
        assert rc == 3
        payload = json.loads(capsys.readouterr().out)
        assert payload["error"] == "DATABASE_SAFETY_ERROR"
        assert target.read_bytes() == before


# ---------------------------------------------------------------------------
# Item 2: Read-only WAL snapshot safety
# ---------------------------------------------------------------------------


def test_open_readonly_refuses_active_nonempty_wal(tmp_path: Path) -> None:
    src = tmp_path / "wal.db"
    conn = sqlite3.connect(src)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE sample(id INTEGER)")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("INSERT INTO sample VALUES (1)")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 1
        wal_path = Path(f"{src}-wal")
        assert wal_path.exists() and wal_path.stat().st_size > 0
        with pytest.raises(DatabaseSafetyError):
            with open_readonly_sqlite(src, copy_snapshot=True):
                pytest.fail("Non-empty WAL must be refused in copy_snapshot mode")
    finally:
        conn.close()


def test_open_readonly_refuses_journal_and_shm_but_allows_empty_wal(tmp_path: Path) -> None:
    src = tmp_path / "clean.db"
    conn = sqlite3.connect(src)
    try:
        conn.execute("CREATE TABLE sample(id INTEGER)")
        conn.commit()
    finally:
        conn.close()

    # Empty 0-byte regular WAL remains permitted for legacy test compatibility
    wal = Path(f"{src}-wal")
    wal.write_bytes(b"")
    with open_readonly_sqlite(src, copy_snapshot=True) as snap:
        assert snap.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 0

    # Any -shm or -journal sidecar is refused
    shm = Path(f"{src}-shm")
    shm.write_bytes(b"")
    with pytest.raises(DatabaseSafetyError):
        with open_readonly_sqlite(src, copy_snapshot=True):
            pass
    shm.unlink()
    wal.unlink()

    journal = Path(f"{src}-journal")
    journal.write_bytes(b"active")
    with pytest.raises(DatabaseSafetyError):
        with open_readonly_sqlite(src, copy_snapshot=True):
            pass
    journal.unlink()


# ---------------------------------------------------------------------------
# Item 3: Fail-closed malformed provenance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_prov",
    [
        "{",
        "",
        "[]",
        "null",
        "42",
        '{"glossary": "v2"}',
        '{"glossary": {"profile": 123}}',
        '{"glossary": {}}',
    ],
)
def test_broken_or_malformed_provenance_fails_closed(sample, raw_prov: str) -> None:
    store = sample[1]
    store.conn.execute("UPDATE snapshots SET provenance_json = ?", (raw_prov,))
    with pytest.raises(GlossaryProfileError):
        require_v2_workspace_snapshot(store, operation="export")


@pytest.mark.parametrize("legacy_prov", ["{}", '{"meta": {"version": "1.0"}}'])
def test_valid_prior_provenance_without_glossary_treated_as_v2(sample, legacy_prov: str) -> None:
    store = sample[1]
    store.conn.execute("UPDATE snapshots SET provenance_json = ?", (legacy_prov,))
    require_v2_workspace_snapshot(store, operation="export")


# ---------------------------------------------------------------------------
# Item 4: Apply untracked & dirty-orphan protection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("orphan", [True, False])
def test_apply_refuses_dirty_orphan_or_untracked_destination(sample, orphan: bool) -> None:
    cfg, store, _, _ = sample
    _approve(sample)
    target = cfg.tl_text_dir / "0_MasterDB" / "Items.txt"
    if orphan:
        _apply_tree(sample)
        assert target.is_file()
        store.conn.execute("UPDATE translations SET status = 'FLAGGED'")
        store.conn.commit()
    target.parent.mkdir(parents=True, exist_ok=True)
    sentinel = b"manual=unique\n"
    target.write_bytes(sentinel)

    with pytest.raises(RuntimeError):
        _apply_tree(sample, force=False)
    assert target.exists() and target.read_bytes() == sentinel


def test_apply_preflight_blocks_before_mutating_other_files(sample) -> None:
    cfg, store, _, item = sample
    _approve(sample)
    # Also approve a Character entry so two destination files are planned
    char_row = store.conn.execute(
        "SELECT entry_id, source_sha256 FROM entries WHERE category = 'Character' LIMIT 1"
    ).fetchone()
    assert char_row is not None
    store.upsert_translation(
        entry_id=char_row["entry_id"],
        source_sha256=char_row["source_sha256"],
        en_text="CharHuman",
        origin="human",
        status="APPROVED",
        commit=True,
    )
    items_path = cfg.tl_text_dir / "0_MasterDB" / "Items.txt"
    items_path.parent.mkdir(parents=True, exist_ok=True)
    items_path.write_bytes(b"manual=keep\n")

    with pytest.raises(RuntimeError):
        _apply_tree(sample, force=False)

    # Items.txt untouched and no other managed file created under 0_MasterDB/
    assert items_path.read_bytes() == b"manual=keep\n"
    created_files = [
        p for p in (cfg.tl_text_dir / "0_MasterDB").rglob("*.txt") if p != items_path
    ]
    assert created_files == []


# ---------------------------------------------------------------------------
# Item 5: Undo safety
# ---------------------------------------------------------------------------


def test_undo_preserves_recreated_orphan_and_stays_active(sample) -> None:
    cfg, store, _, _ = sample
    _approve(sample)
    _apply_tree(sample)
    p = cfg.tl_text_dir / "0_MasterDB" / "Items.txt"
    store.conn.execute("UPDATE translations SET status = 'FLAGGED'")
    store.conn.commit()
    assert _apply_tree(sample).orphans_pruned == 1
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"new=work\n")

    with pytest.raises(RuntimeError):
        undo_run(store=store, tl_text_dir=cfg.tl_text_dir)
    assert p.read_bytes() == b"new=work\n"
    assert store.conn.execute("SELECT status FROM archive_runs").fetchone()[0] == "ACTIVE"


def test_undo_blocks_missing_or_tampered_backup(sample) -> None:
    cfg, store, _, _ = sample
    _approve(sample)
    _apply_tree(sample)
    store.conn.execute("UPDATE translations SET en_text = 'Second'")
    store.conn.commit()
    exp = _apply_tree(sample)
    backup = cfg.archive_dir / exp.run_id / "prev_managed" / "0_MasterDB" / "Items.txt"

    # Tampered hash
    orig = backup.read_bytes()
    backup.write_bytes(orig + b"tampered")
    with pytest.raises(RuntimeError):
        undo_run(store=store, tl_text_dir=cfg.tl_text_dir)
    assert (
        store.conn.execute("SELECT status FROM archive_runs WHERE run_id = ?", (exp.run_id,)).fetchone()[0]
        == "ACTIVE"
    )

    # Missing backup
    backup.unlink()
    with pytest.raises(RuntimeError):
        undo_run(store=store, tl_text_dir=cfg.tl_text_dir)
    assert (
        store.conn.execute("SELECT status FROM archive_runs WHERE run_id = ?", (exp.run_id,)).fetchone()[0]
        == "ACTIVE"
    )


def test_undo_blocks_wrong_text_root(sample, tmp_path: Path) -> None:
    cfg, store, _, _ = sample
    _approve(sample)
    _apply_tree(sample)
    other = tmp_path / "other" / "Text"
    other_file = other / "0_MasterDB" / "Items.txt"
    other_file.parent.mkdir(parents=True)
    other_file.write_bytes((cfg.tl_text_dir / "0_MasterDB" / "Items.txt").read_bytes())

    with pytest.raises(RuntimeError):
        undo_run(store=store, tl_text_dir=other)
    assert other_file.exists()


def test_undo_blocks_non_committed_manifest(sample) -> None:
    cfg, store, _, _ = sample
    _approve(sample)
    exp = _apply_tree(sample)
    manifest_path = cfg.archive_dir / exp.run_id / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["state"] = "IN_PROGRESS"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(RuntimeError):
        undo_run(store=store, tl_text_dir=cfg.tl_text_dir)


# ---------------------------------------------------------------------------
# Item 6: Non-UTF-8 safe duplicate retirement
# ---------------------------------------------------------------------------


def test_non_utf8_retirement_skipped_with_warning_and_bytes_preserved(sample) -> None:
    cfg, store, _, item = sample
    _approve(sample)
    key = store.conn.execute(
        "SELECT decoded_jp FROM entries WHERE entry_id = ?", (item["entry_id"],)
    ).fetchone()[0]
    p = cfg.tl_text_dir / "Keep.txt"
    initial = (key + "=Human\r\n").encode("utf-8") + b"Other=\x80\r\n"
    p.write_bytes(initial)

    res = _apply_tree(sample, retire_duplicates="identical")
    assert p.read_bytes() == initial
    assert any("Keep.txt" in w and "UTF-8" in w for w in res.warnings)


def test_find_duplicate_lines_strict_utf8_modes(sample) -> None:
    cfg, store, _, item = sample
    key = store.conn.execute(
        "SELECT decoded_jp FROM entries WHERE entry_id = ?", (item["entry_id"],)
    ).fetchone()[0]
    p = cfg.tl_text_dir / "InvalidBytes.txt"
    p.write_bytes(b"Other=\x80\r\n")

    skipped: list[str] = []
    cands, _ = find_duplicate_lines(
        store=store,
        tl_text_dir=cfg.tl_text_dir,
        managed_keys={"dummy": ("0_MasterDB/Items.txt", key)},
        skipped_invalid=skipped,
    )
    assert cands == []
    assert "InvalidBytes.txt" in skipped

    with pytest.raises(UnicodeDecodeError):
        find_duplicate_lines(
            store=store,
            tl_text_dir=cfg.tl_text_dir,
            managed_keys={"dummy": ("0_MasterDB/Items.txt", key)},
            skipped_invalid=None,
        )


def test_archive_duplicates_skips_non_utf8_without_rewriting(sample) -> None:
    cfg, store, _, _ = sample
    p = cfg.tl_text_dir / "LateCorrupt.txt"
    initial = b"Bad=\x80\r\n"
    p.write_bytes(initial)
    cand = DuplicateCandidate(
        rel_path="LateCorrupt.txt",
        line_no=1,
        raw_line="Bad=x\r\n",
        raw_line_sha256="0" * 64,
        decoded_key="Bad",
        form_collapsed_sha="1" * 64,
        en_value="x",
        superseded_by_rel_path="0_MasterDB/Items.txt",
        managed_en_value="x",
        is_identical=True,
    )
    summary = archive_duplicates(
        store=store,
        tl_root=cfg.priconne_tl_root,
        tl_text_dir=cfg.tl_text_dir,
        archive_root=cfg.archive_dir,
        run_id="run_test_non_utf8",
        candidates=[cand],
        retire_mode="identical",
    )
    assert p.read_bytes() == initial
    assert summary.files_modified == 0
    assert any("LateCorrupt.txt" in w for w in summary.warnings)


# ---------------------------------------------------------------------------
# Item 7: Portability (default_config.json & verify_dotnet_regex)
# ---------------------------------------------------------------------------


def test_default_config_uses_forward_slash_relative_paths() -> None:
    cfg_path = repo_root() / "config" / "default_config.json"
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    for key in (
        "workspace_db_path",
        "archive_dir",
        "workpack_dir",
        "staging_dir",
        "reports_dir",
        "extraction_schema_path",
        "pattern_rules_path",
    ):
        assert "\\" not in data[key], f"{key} must use forward slashes: {data[key]!r}"


def test_verify_dotnet_regex_reports_missing_powershell(monkeypatch: pytest.MonkeyPatch) -> None:
    assert verify_dotnet_regex("^abc$", use_powershell=False) == (True, "")

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    ok, err = verify_dotnet_regex("^abc$", use_powershell=True)
    assert ok is False
    assert "unavailable" in err.lower() and "powershell" in err.lower()

    def _raise_missing(*_args, **_kwargs):
        raise FileNotFoundError("powershell not found")

    monkeypatch.setattr(shutil, "which", lambda _name: "powershell")
    monkeypatch.setattr(subprocess, "run", _raise_missing)
    ok2, err2 = verify_dotnet_regex("^abc$", use_powershell=True)
    assert ok2 is False
    assert "unavailable" in err2.lower()
