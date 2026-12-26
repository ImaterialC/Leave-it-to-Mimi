import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mimi.config import BOSS_DESC_NEWLINE_PROTECTED_FIELDS, NewlineStripConfig, SplitConfig
from mimi.db.readonly_snapshot import inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.global_masterdb import _load_source_table_map
from mimi.extract.readonly import DatabaseSafetyError, inspect_kyouka_provenance
from mimi.extract.text_utils import format_record_key
from mimi.glossary.catalog import GlossaryV4Error
from mimi.glossary.contexts import EXPLICIT_FIELD_CONTEXTS
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.workpack.materialize import MaterializationContext, materialize_v4_unit_names
from mimi.workpack.splitter import split_workpacks


def glossary(root):
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    return ActiveGlossaryV4(root, root, "a" * 64, {}, "", {"entries": []}, resolved_units=units)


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


@pytest.fixture
def optional_case(tmp_path):
    db = tmp_path / "master.db"
    schema = tmp_path / "schema.json"
    field = {"category": "Catalog", "folder": ""}
    schema.write_text(json.dumps({"schema_version": 3, "tables": {
        "optional": {"required": False, "pk_columns": ["id"], "fields": {
            "name": field | {"context_columns": ["subtitle"]}, "subtitle": field,
        }},
    }}), encoding="utf-8")
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(
            "CREATE TABLE optional (id INTEGER PRIMARY KEY, name TEXT, subtitle TEXT);"
            "INSERT INTO optional VALUES (1, '名前一', '副題一'), (2, '名前二', '副題二');"
        )
    with WorkspaceStore(tmp_path / "workspace.db") as store:
        kwargs = dict(store=store, derived_db_path=db, schema_path=schema, glossary=glossary(tmp_path))
        first = extract_derived_db(**kwargs)
        store.conn.execute(
            "INSERT INTO entry_unit_links SELECT entry_id, 42, 'test' FROM entries WHERE source_table='optional'"
        )
        store.conn.commit()
        yield db, store, kwargs, first


def _optional_entry(store, field, record_id):
    return store.conn.execute(
        "SELECT entry_id, presence_status, last_snapshot_id FROM entries "
        "WHERE source_table='optional' AND field_path=? AND record_key=?",
        (field, f"id={record_id}"),
    ).fetchone()


def _has_test_link(store, entry_id):
    return store.conn.execute(
        "SELECT 1 FROM entry_unit_links WHERE entry_id=? AND unit_id=42 AND relation_type='test'", (entry_id,)
    ).fetchone() is not None


def _drop_optional_subtitle(db):
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("ALTER TABLE optional DROP COLUMN subtitle")
        conn.commit()


def test_optional_column_preserves_entries_and_links(optional_case):
    db, store, kwargs, first = optional_case
    _drop_optional_subtitle(db)
    second = extract_derived_db(**kwargs)
    assert second.preserved_optional_fields == {"optional": ["subtitle"]}
    assert second.preserved_optional_tables == []
    assert inspect_latest_workspace_snapshot(store).preserved_optional_fields == (("optional", "subtitle"),)
    for record_id in (1, 2):
        name = _optional_entry(store, "name", record_id)
        subtitle = _optional_entry(store, "subtitle", record_id)
        assert tuple(name)[1:] == ("ACTIVE", second.snapshot_id)
        assert tuple(subtitle)[1:] == ("ACTIVE", first.snapshot_id)
        assert _has_test_link(store, subtitle["entry_id"])


def test_split_skips_preserved_column_but_rejects_stale_survivor(optional_case, tmp_path):
    db, store, kwargs, first = optional_case
    _drop_optional_subtitle(db)
    extract_derived_db(**kwargs)
    options = dict(store=store, workpack_dir=tmp_path / "packs", glossary=kwargs["glossary"],
                   split_config=SplitConfig(), write_prompts=False)
    result = split_workpacks(**options)
    assert any("optional.subtitle" in warning for warning in result.warnings)
    packed = store.conn.execute(
        "SELECT e.field_path FROM workpack_items w JOIN entries e USING(entry_id) WHERE e.source_table='optional'"
    ).fetchall()
    assert [row[0] for row in packed] == ["name", "name"]
    store.conn.execute(
        "UPDATE entries SET last_snapshot_id=? WHERE source_table='optional' AND field_path='name'",
        (first.snapshot_id,),
    )
    store.conn.commit()
    with pytest.raises(GlossaryV4Error) as exc:
        split_workpacks(**options)
    assert exc.value.code == "snapshot_mismatch"


def test_materialization_respects_field_guards_and_positional_context(optional_case):
    db, store, kwargs, _ = optional_case
    schema = kwargs["schema_path"]
    spec = json.loads(schema.read_text(encoding="utf-8"))
    field = {"category": "Catalog", "folder": ""}
    for table, column in (("unit_data", "unit_name"), ("unit_profile", "unit_name"),
                          ("quest_area_data", "area_name")):
        pk = "unit_id" if table in ("unit_data", "unit_profile") else "id"
        spec["tables"][table] = {"required": False, "pk_columns": [pk], "fields": {column: field}}
    schema.write_text(json.dumps(spec), encoding="utf-8")
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript(
            "CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY, unit_name TEXT);"
            "CREATE TABLE unit_profile (unit_id INTEGER PRIMARY KEY, unit_name TEXT, guild TEXT);"
            "CREATE TABLE quest_area_data (id INTEGER PRIMARY KEY, area_name TEXT);"
            "INSERT INTO unit_data VALUES (1, '保護名前');"
            "INSERT INTO unit_profile VALUES (2, '有効名前', '');"
            "INSERT INTO quest_area_data VALUES (3, '保護地域');"
        )
    second = extract_derived_db(**kwargs)
    meta = json.dumps({"glossary_v4_name": {"candidate_en": "Alice", "reserved_from_llm_workpack": True}})
    store.conn.execute(
        "UPDATE entries SET context_json=? WHERE source_table IN ('unit_data', 'unit_profile')", (meta,)
    )
    store.conn.commit()
    fields = {("unit_data", "unit_name"), ("quest_area_data", "area_name")}
    ctx = MaterializationContext(store, set(), NewlineStripConfig(), fields,
                                 glossary=kwargs["glossary"])
    assert "unit_data.unit_name" not in ctx.by_field
    assert "unit_profile.unit_name" in ctx.by_field
    assert "保護名前" not in ctx.by_jp and "有効名前" in ctx.by_jp
    assert "保護名前" not in ctx.avatars and ctx.avatars["有効名前"] == "Alice"
    assert not ctx.areas
    guarded = next(row for row in ctx.by_id.values() if row["source_table"] == "unit_data")
    assert ctx.protected(guarded)
    materialize_v4_unit_names(store, snapshot_id=second.snapshot_id, ctx=ctx)
    statuses = dict(store.conn.execute(
        "SELECT e.source_table, t.status FROM entries e LEFT JOIN translations t USING(entry_id) "
        "WHERE e.source_table IN ('unit_data', 'unit_profile')"
    ))
    assert statuses == {"unit_data": None, "unit_profile": "REVIEWED"}


def test_optional_column_real_deletion_and_restoration(optional_case):
    db, store, kwargs, first = optional_case
    _drop_optional_subtitle(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM optional WHERE id=2")
        conn.commit()
    second = extract_derived_db(**kwargs)
    name = _optional_entry(store, "name", 2)
    subtitle = _optional_entry(store, "subtitle", 2)
    assert tuple(name)[1] == "REMOVED"
    assert not _has_test_link(store, name["entry_id"])
    assert tuple(subtitle)[1:] == ("ACTIVE", first.snapshot_id)
    assert _has_test_link(store, subtitle["entry_id"])
    assert second.preserved_optional_fields == {"optional": ["subtitle"]}
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("ALTER TABLE optional ADD COLUMN subtitle TEXT")
        conn.execute("UPDATE optional SET subtitle='副題一'")
        conn.commit()
    third = extract_derived_db(**kwargs)
    assert third.preserved_optional_fields == {}
    assert tuple(_optional_entry(store, "subtitle", 2))[1] == "REMOVED"
    assert not _has_test_link(store, subtitle["entry_id"])


def test_zero_surviving_fields_and_legacy_snapshot(optional_case):
    db, store, kwargs, _ = optional_case
    _drop_optional_subtitle(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("ALTER TABLE optional DROP COLUMN name")
        conn.commit()
    second = extract_derived_db(**kwargs)
    assert second.preserved_optional_tables == ["optional"]
    assert second.preserved_optional_fields == {}
    snap = store.latest_snapshot()
    provenance = json.loads(snap["provenance_json"])
    del provenance["kyouka_optional_guard"]["preserved_optional_fields"]
    store.conn.execute("UPDATE snapshots SET provenance_json=? WHERE snapshot_id=?",
                       (json.dumps(provenance), second.snapshot_id))
    store.conn.commit()
    info = inspect_latest_workspace_snapshot(store)
    assert info.preserved_optional_tables == ("optional",)
    assert info.preserved_optional_fields == ()


def test_missing_optional_context_column_does_not_block_survivor(optional_case):
    db, store, kwargs, _ = optional_case
    _drop_optional_subtitle(db)
    second = extract_derived_db(**kwargs)
    name = _optional_entry(store, "name", 1)
    assert tuple(name)[1:] == ("ACTIVE", second.snapshot_id)
    context = json.loads(store.conn.execute(
        "SELECT context_json FROM entries WHERE entry_id=?", (name["entry_id"],)
    ).fetchone()[0])
    assert "subtitle" not in context
