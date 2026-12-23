import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mimi.config import BOSS_DESC_NEWLINE_PROTECTED_FIELDS, NewlineStripConfig, SplitConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.global_masterdb import _load_source_table_map
from mimi.extract.readonly import DatabaseSafetyError, inspect_kyouka_provenance
from mimi.extract.text_utils import format_record_key
from mimi.glossary.catalog import GlossaryV4Error
from mimi.glossary.contexts import EXPLICIT_FIELD_CONTEXTS
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.workpack.materialize import materialize_v4_unit_names
from mimi.workpack.splitter import split_workpacks


def glossary(root):
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    return ActiveGlossaryV4(root, root, "a" * 64, {}, "", {}, resolved_units=units)


def test_provenance_validation(tmp_path):
    db = tmp_path / "master_cdb_derived.db"
    db.write_bytes(b"fixture")
    sidecar = tmp_path / "cdb_master_provenance.json"
    assert not inspect_kyouka_provenance(db).present
    data = {"adapter_schema_version": 3, "derived_db_sha256": hashlib.sha256(b"fixture").hexdigest(),
            "optional_missing_tables": ["enemy_comment_override"], "optional_table_issues": {}}
    sidecar.write_text(json.dumps(data), encoding="utf-8")
    report = inspect_kyouka_provenance(db)
    assert report.hash_verified and report.adapter_schema_version == 3 and report.is_partial
    for bad in ({"derived_db_sha256": "0" * 64}, {"adapter_schema_version": 1},
                {"optional_missing_tables": {}}, {"optional_table_issues": []}):
        sidecar.write_text(json.dumps(data | bad), encoding="utf-8")
        with pytest.raises(DatabaseSafetyError):
            inspect_kyouka_provenance(db)
    sidecar.write_text("{", encoding="utf-8")
    with pytest.raises(DatabaseSafetyError):
        inspect_kyouka_provenance(db)


@pytest.mark.parametrize(("columns", "values", "expected"), [
    (["a", "b"], [12, "abc"], "a=12, b=abc"), (["name"], ["ACTION_START"], "name=ACTION_START"),
])
def test_pk_round_trip(tmp_path, columns, values, expected):
    assert format_record_key(columns, values) == expected
    db = tmp_path / "master.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE fixture (a INTEGER, b TEXT, name TEXT)")
        conn.execute("INSERT INTO fixture VALUES (12, 'abc', 'ACTION_START')")
        specs = {"fixture": {"pk_columns": columns, "fields": {"name": {}}}}
        mapped = _load_source_table_map(conn, {"fixture"}, specs, exclude_set=set())
        assert expected in mapped["fixture"]
    for invalid in (None, True, b"x", "", "a\nb", "a\rb"):
        with pytest.raises(ValueError):
            format_record_key(["id"], [invalid])
    with pytest.raises(ValueError):
        format_record_key([], [])


def test_global_column_aliases():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE enemy_parameter (enemy_id INTEGER, name TEXT)")
        conn.execute("INSERT INTO enemy_parameter VALUES (5, 'Enemy')")
        specs = {"enemy_parameter": {"pk_columns": ["enemy_id"], "fields": {"name_jp": {"global_column": "name"}}}}
        result = _load_source_table_map(conn, {"enemy_parameter"}, specs, exclude_set=set())
        assert result["enemy_parameter"][format_record_key(["enemy_id"], [5])]["name_jp"] == "Enemy"


def test_schema_context_and_newline_contract():
    schema = json.loads((Path(__file__).resolve().parents[1] / "config/extraction_schema.json").read_text(encoding="utf-8"))
    pairs = {(table, field) for table, spec in schema["tables"].items() if not spec.get("relation_only")
             for field in spec.get("fields", {})}
    assert pairs == set(EXPLICIT_FIELD_CONTEXTS)
    for field in BOSS_DESC_NEWLINE_PROTECTED_FIELDS:
        with pytest.raises(ValueError, match="newline"):
            NewlineStripConfig(lhs_fields=(field,))
        with pytest.raises(ValueError, match="newline"):
            NewlineStripConfig(rhs_fields=(field,))


def test_optional_preservation_and_real_deletion(tmp_path):
    db = tmp_path / "master.db"
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({"schema_version": 3, "tables": {
        "fixture": {"required": True, "pk_columns": ["id"], "fields": {"name": {"category": "Catalog", "folder": ""}}},
        "optional": {"required": False, "pk_columns": ["id"], "fields": {"name": {"category": "Catalog", "folder": ""}}},
    }}), encoding="utf-8")
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("CREATE TABLE fixture (id INTEGER PRIMARY KEY, name TEXT);"
                           "CREATE TABLE optional (id INTEGER PRIMARY KEY, name TEXT);"
                           "INSERT INTO fixture VALUES (1, '一'), (2, '二');"
                           "INSERT INTO optional VALUES (3, '三');")
        conn.commit()
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        kwargs = dict(store=store, derived_db_path=db, schema_path=schema, glossary=glossary(tmp_path))
        first = extract_derived_db(**kwargs)
        optional_id = store.conn.execute("SELECT entry_id FROM entries WHERE source_table='optional'").fetchone()[0]
        store.conn.execute("INSERT INTO entry_unit_links VALUES (?, 42, 'test')", (optional_id,))
        store.conn.commit()
        with closing(sqlite3.connect(db)) as conn:
            conn.executescript("DROP TABLE optional; DELETE FROM fixture WHERE id=2;")
        second = extract_derived_db(**kwargs)
        assert second.preserved_optional_tables == ["optional"]
        row = store.conn.execute("SELECT presence_status,last_snapshot_id FROM entries WHERE entry_id=?", (optional_id,)).fetchone()
        assert tuple(row) == ("ACTIVE", first.snapshot_id)
        assert store.conn.execute("SELECT count(*) FROM entry_unit_links WHERE entry_id=?", (optional_id,)).fetchone()[0] == 1
        assert store.conn.execute("SELECT presence_status FROM entries WHERE source_table='fixture' AND record_key='id=2'").fetchone()[0] == "REMOVED"
        materialize_v4_unit_names(store, snapshot_id=second.snapshot_id)
        options = dict(store=store, workpack_dir=tmp_path / "packs", glossary=kwargs["glossary"],
                       split_config=SplitConfig(), write_prompts=False)
        result = split_workpacks(**options)
        assert result.warnings
        store.conn.execute("UPDATE entries SET last_snapshot_id=? WHERE source_table='fixture' AND presence_status='ACTIVE'",
                           (first.snapshot_id,))
        store.conn.commit()
        with pytest.raises(GlossaryV4Error, match="last_snapshot_id"):
            split_workpacks(**options)
