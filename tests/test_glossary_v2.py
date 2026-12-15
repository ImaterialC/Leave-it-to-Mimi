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
    conn.executescript("CREATE TABLE glossary_terms (kind TEXT, jp TEXT, preferred_en TEXT, avoid_json TEXT, notes TEXT, source_ref TEXT, PRIMARY KEY(kind,jp)); INSERT INTO glossary_terms VALUES ('character','Kyaru','Kyaru','[]','keep','fixture');")
    conn.commit()
    conn.close()
    with WorkspaceStore(db) as store:
        row = store.conn.execute("SELECT preferred_en, notes, enforce, jp_exclude_json FROM glossary_terms WHERE jp='Kyaru'").fetchone()
        assert tuple(row) == ("Kyaru", "keep", "advisory", "[]")
