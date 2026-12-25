"""Focused regression coverage for canonical glossary v2 behavior."""

from __future__ import annotations

import json
import sqlite3

from mimi.db.store import WorkspaceStore
from mimi.extract.glossary_sync import (
    GlossaryEntry,
    load_and_sync_glossary,
    load_glossary_bundle,
    normalize_variant_jp,
)
from mimi.extract.text_utils import compile_term_pattern
from mimi.workpack.validator import validate_translation


def test_jp_exclude_and_forbidden_term_patterns() -> None:
    quria = GlossaryEntry(kind="character", jp="\u30af\u30ea\u30a2", preferred_en="Quria",
                          jp_exclude=["\u30af\u30a8\u30b9\u30c8\u30af\u30ea\u30a2"], avoid=["Clear"])
    assert not quria.matches_jp("\u30af\u30a8\u30b9\u30c8\u30af\u30ea\u30a2")
    assert quria.matches_jp("\u30af\u30ea\u30a2")
    assert compile_term_pattern("Karyl").search("Karyl's")
    assert compile_term_pattern("Kyoka").search("Kyoka's")
    assert compile_term_pattern("Vikara").search("Vikara's")
    assert compile_term_pattern("Rima").search("Rima's")
    assert not compile_term_pattern("Dragon's Nest").search("Dragon's Nesting")
    assert not compile_term_pattern("Do-S-san").search("Do-S-sandy")
    assert not compile_term_pattern("Ho-oh").search("Ho-ohs")


def test_enforce_routes_gate_five_findings(synthetic_env) -> None:
    cfg, _, tl_root = synthetic_env
    data = json.loads((tl_root / "docs" / "glossary" / "glossary.json").read_text(encoding="utf-8"))
    data["characters"]["exceptions"][0]["enforce"] = "error"
    data["characters"]["exceptions"][0]["avoid"] = ["Karyl"]
    data["characters"]["exceptions"].append({"jp": "\u30af\u30a6\u30ab", "en": "Kuuka", "avoid": ["Kuka"], "enforce": "warning"})
    data["characters"]["exceptions"].append({"jp": "\u30ea\u30de", "en": "Rima", "avoid": ["RimaBad"], "enforce": "advisory"})
    path = tl_root / "docs" / "glossary" / "glossary.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        entry = {"entry_id": "x", "category": "HomeScreen", "decoded_jp": "\u30ad\u30e3\u30eb\u30af\u30a6\u30ab\u30ea\u30de", "source_sha256": "a", "placeholders_json": "[]", "tags_json": "[]"}
        result = validate_translation(entry=entry, en_text="Karyl Kuka RimaBad", glossary=glossary, val_config=cfg.validation)
        assert any(f.gate == 5 and f.severity == "ERROR" for f in result.errors)
        assert any(f.gate == 5 for f in result.warnings)
        assert not any("RimaBad" in f.message for f in result.errors + result.warnings)


def test_variants_stems_overrides_and_voice_exclusion(tmp_path) -> None:
    path = tmp_path / "glossary.json"
    path.write_text(json.dumps({"schema_version": 2, "characters": {
        "exceptions": [{"jp": "\u30de\u30db", "en": "Maho"}],
        "unit_overrides": {"139301": {"display_en": "GuP Maho", "base_en": "GuP Maho"}, "555": {"display_en": "Name (Caf\u00e9)", "base_en": "Name", "variant_en": "Caf\u00e9"}},
        }, "variants": {"\u30a2\u30ad\u30ce\uff06\u30b5\u30ec\u30f3": "Duo A", "\u30cf\u30c4\u30cd&\u30b7\u30aa\u30ea": "Duo B"},
        "character_voices": [{"name": "Maho", "jp_name": "\u30de\u30db", "exclude_unit_ids": [139301], "tone": "Priconne voice"}] }), encoding="utf-8")
    bundle = load_glossary_bundle(glossary_path=path)
    assert normalize_variant_jp("\u30a2\u30ad\u30ce\uff06\u30b5\u30ec\u30f3") == normalize_variant_jp("\u30a2\u30ad\u30ce&\u30b5\u30ec\u30f3")
    assert normalize_variant_jp("\u30cf\u30c4\u30cd&\u30b7\u30aa\u30ea") == normalize_variant_jp("\u30cf\u30c4\u30cd\uff06\u30b7\u30aa\u30ea")
    assert bundle.resolve_voice("\u30de\u30db", 101001) is not None
    assert bundle.resolve_voice("\u30de\u30db", 139301) is None
    assert bundle.resolve_unit_name("\u30de\u30db", "", 139301) == ("GuP Maho", "GuP Maho_139301")
    assert bundle.resolve_unit_name("", "", 555) == ("Name (Caf\u00e9)", "Name(Cafe)_555")


def test_v1_database_schema_migrates_without_losing_terms(tmp_path) -> None:
    db = tmp_path / "mimi.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta VALUES ('schema_version', '1');
        CREATE TABLE snapshots (snapshot_id INTEGER PRIMARY KEY, provider TEXT NOT NULL, game_version TEXT NOT NULL DEFAULT '', db_path TEXT NOT NULL, db_sha256 TEXT NOT NULL, provenance_json TEXT NOT NULL DEFAULT '{}', entry_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
        INSERT INTO snapshots(snapshot_id, provider, db_path, db_sha256, created_at) VALUES (1, 'fixture', 'db', 'sha', 'now');
        CREATE TABLE entries (
            entry_id TEXT PRIMARY KEY, source_table TEXT NOT NULL, record_key TEXT NOT NULL,
            field_path TEXT NOT NULL, category TEXT NOT NULL, folder_name TEXT NOT NULL,
            file_stem_hint TEXT NOT NULL DEFAULT '', export_mode TEXT NOT NULL DEFAULT 'literal',
            owner_scope TEXT NOT NULL DEFAULT 'GLOBAL', primary_unit_id INTEGER,
            raw_jp TEXT NOT NULL, decoded_jp TEXT NOT NULL, source_sha256 TEXT NOT NULL,
            placeholders_json TEXT NOT NULL DEFAULT '[]', tags_json TEXT NOT NULL DEFAULT '[]',
            context_json TEXT NOT NULL DEFAULT '{}', presence_status TEXT NOT NULL DEFAULT 'ACTIVE',
            first_snapshot_id INTEGER NOT NULL, last_snapshot_id INTEGER NOT NULL
        );
        INSERT INTO entries(entry_id, source_table, record_key, field_path, category, folder_name, raw_jp, decoded_jp, source_sha256, first_snapshot_id, last_snapshot_id)
        VALUES ('e1', 'unit_data', 'unit_id=103601', 'comment', 'Units', 'Units', 'JP', ' A\\nB ', 'sha1', 1, 1);
        CREATE TABLE glossary_terms (kind TEXT, jp TEXT, preferred_en TEXT, avoid_json TEXT, notes TEXT, source_ref TEXT, PRIMARY KEY(kind,jp));
        INSERT INTO glossary_terms VALUES ('character','Kyaru','Kyaru','[]','keep','fixture');
        CREATE TABLE workpacks (workpack_id TEXT PRIMARY KEY);
        CREATE TABLE workpack_items (workpack_id TEXT, entry_id TEXT, source_sha256 TEXT, PRIMARY KEY(workpack_id, entry_id));
        INSERT INTO workpack_items VALUES ('w1', 'e1', 'sha1');
        CREATE TABLE managed_files (rel_path TEXT PRIMARY KEY, category TEXT NOT NULL, unit_id INTEGER, file_sha256 TEXT NOT NULL, entry_count INTEGER NOT NULL DEFAULT 0, last_run_id TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO managed_files VALUES ('0_MasterDB/Units/Kyouka.txt', 'Units', 103601, 'file-sha', 1, 'r1', 'now');
        CREATE TABLE archive_runs (run_id TEXT PRIMARY KEY, action TEXT NOT NULL, tl_root TEXT NOT NULL, archive_path TEXT NOT NULL, status TEXT NOT NULL, folders_renamed INTEGER NOT NULL DEFAULT 0, files_written INTEGER NOT NULL DEFAULT 0, lines_archived INTEGER NOT NULL DEFAULT 0, empty_files_archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, undone_at TEXT NOT NULL DEFAULT '');
        INSERT INTO archive_runs(run_id, action, tl_root, archive_path, status, created_at) VALUES ('r1', 'archive', 'tl', 'archive', 'ACTIVE', 'now');
        CREATE TABLE archived_lines (id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, original_rel_path TEXT NOT NULL, original_line_no INTEGER NOT NULL, raw_line TEXT NOT NULL, raw_line_sha256 TEXT NOT NULL, decoded_key TEXT NOT NULL, form_collapsed_sha TEXT NOT NULL, en_value TEXT NOT NULL, superseded_by_rel_path TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('ARCHIVED','RESTORED')));
        INSERT INTO archived_lines VALUES (1, 'r1', 'Common.txt', 2, 'key=value', 'line-sha', 'key', 'form-sha', 'value', '0_MasterDB/Z_Shared.txt', 'ARCHIVED');
        """
    )
    conn.commit()
    conn.close()
    with WorkspaceStore(db) as store:
        row = store.conn.execute("SELECT preferred_en, notes, enforce, jp_exclude_json FROM glossary_terms WHERE jp='Kyaru'").fetchone()
        assert tuple(row) == ("Kyaru", "keep", "advisory", "[]")
        entry = store.conn.execute("SELECT record_group_key, field_order, key_collapsed_sha, pattern_rule_id FROM entries WHERE entry_id='e1'").fetchone()
        assert tuple(entry)[:2] == ("unit_data|unit_id=103601", 0)
        assert len(entry["key_collapsed_sha"]) == 64 and entry["pattern_rule_id"] == ""
        assert store.conn.execute("SELECT linked_entries_json FROM workpack_items WHERE workpack_id='w1'").fetchone()[0] == "[]"
        assert store.conn.execute("SELECT min_status FROM managed_files WHERE rel_path LIKE '0_MasterDB/%'").fetchone()[0] == "REVIEWED"
        sql = store.conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='archived_lines'").fetchone()[0]
        assert all(status in sql for status in ("'ARCHIVED'", "'RESTORED'", "'UNDONE'"))
        assert store.conn.execute("SELECT raw_line FROM archived_lines WHERE id=1").fetchone()[0] == "key=value"
        names = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"idx_entries_collapsed_sha", "idx_entries_group"} <= names
