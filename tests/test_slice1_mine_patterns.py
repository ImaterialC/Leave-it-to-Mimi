"""Lean regression tests for Slice 1 `mimi mine-patterns` (read-only mining)."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from mimi.config import SplitConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.text_utils import compute_entry_id, format_record_key
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.ops import mining_inventory, pattern_scan
from mimi.ops.mining_inventory import Source, inventory, snapshot
from mimi.workpack.splitter import plan_workpacks, split_workpacks

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "config/extraction_schema.json").read_text(encoding="utf-8"))


def _source(eid, field, jp, **kw):
    return Source(field=field, key=kw.pop("key", "k"), raw=kw.pop("raw", jp), jp=jp, **kw)


def _glossary(root):
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    return ActiveGlossaryV4(root, root, "a" * 64, {}, "", {"schema_version": 3, "entries": []}, resolved_units=units)


def _fixture_db(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        for table, records in rows.items():
            columns = list(records[0])
            pk = SCHEMA["tables"][table]["pk_columns"]
            defs = [f'"{col}" ' + ("TEXT" if isinstance(records[0][col], str) else "INTEGER") for col in columns]
            defs.append("PRIMARY KEY (" + ",".join(pk) + ")")
            conn.execute(f'CREATE TABLE "{table}" ({",".join(defs)})')
            conn.executemany(
                f'INSERT INTO "{table}" VALUES ({",".join("?" for _ in columns)})',
                [tuple(row[col] for col in columns) for row in records],
            )
        conn.commit()


def _fixture_schema(path, selections):
    path.parent.mkdir(parents=True, exist_ok=True)
    tables = {}
    for table, fields in selections.items():
        spec = SCHEMA["tables"][table]
        tables[table] = {**spec, "fields": {field: spec["fields"][field] for field in fields}}
    path.write_text(json.dumps({"schema_version": 3, "tables": tables}), encoding="utf-8")


# --- snapshot(): live WAL support, sidecar refusal, drift check -----------------


def test_snapshot_reads_committed_wal(tmp_path):
    db = tmp_path / "live.db"
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        writer.execute("INSERT INTO t VALUES (1, 'committed')")
        writer.commit()
        assert (tmp_path / "live.db-wal").exists() and (tmp_path / "live.db-shm").exists()
        with snapshot(db) as (conn, before):
            assert before["wal"] is not None
            assert conn.execute("SELECT v FROM t WHERE id=1").fetchone()[0] == "committed"
    finally:
        writer.close()


def test_snapshot_refuses_rollback_journal_and_unmatched_sidecars(tmp_path):
    db = tmp_path / "plain.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.commit()
    (tmp_path / "plain.db-journal").write_bytes(b"rollback")
    with pytest.raises(ValueError, match="rollback journal"):
        with snapshot(db):
            pass
    (tmp_path / "plain.db-journal").unlink()
    (tmp_path / "plain.db-wal").write_bytes(b"wal")
    with pytest.raises(ValueError, match="sidecar"):
        with snapshot(db):
            pass
    (tmp_path / "plain.db-wal").unlink()
    (tmp_path / "plain.db-shm").write_bytes(b"shm")
    with pytest.raises(ValueError, match="sidecar"):
        with snapshot(db):
            pass


def test_snapshot_detects_concurrent_drift(tmp_path, monkeypatch):
    db = tmp_path / "drift.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.commit()
    real = mining_inventory._fingerprint
    calls = []

    def spy(path):
        result = real(path)
        calls.append(result)
        if len(calls) > 1:
            result = dict(result, main="0" * 64)
        return result

    monkeypatch.setattr(mining_inventory, "_fingerprint", spy)
    with pytest.raises(ValueError, match="changed while mining"):
        with snapshot(db):
            pass


# --- inventory(): physical census and malformed TEXT ----------------------------


def test_inventory_physical_census_and_malformed_text(tmp_path):
    db = tmp_path / "master.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "CREATE TABLE item_data (item_id INTEGER PRIMARY KEY, item_name TEXT, "
            "description TEXT, note BLOB)"
        )
        conn.execute("CREATE TABLE support_tbl (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE mystery_tbl (x TEXT)")
        conn.execute(
            "INSERT INTO item_data VALUES (1, 'ポーション', '説明の文です', ?)",
            (b"\xff\xfe binary",),
        )
        conn.execute(
            "INSERT INTO item_data VALUES (2, ?, 'テスト', NULL)",
            (b"\xc3\x28 invalid utf8",),
        )
        conn.execute("INSERT INTO item_data VALUES (3, 'plain ascii', '説明', NULL)")
        conn.execute("INSERT INTO support_tbl VALUES (1)")
        conn.execute("INSERT INTO mystery_tbl VALUES ('謎')")
        conn.commit()

    schema = {"tables": {
        "item_data": {
            "fields": {"item_name": {}, "description": {}, "ghost_field": {}},
            "pk_columns": ["item_id"],
        },
        "support_tbl": {"fields": {}, "pk_columns": ["id"]},
        "missing_tbl": {"fields": {"x": {}}, "pk_columns": ["id"]},
    }}
    matched_eid = compute_entry_id(
        "item_data", format_record_key(["item_id"], [1]), "item_name"
    )
    sources = {matched_eid: _source(matched_eid, "item_data.item_name", "ポーション", key="item_id=1")}
    snap = SimpleNamespace(preserved_optional_fields=[], preserved_optional_tables=[])

    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        result = inventory(conn, schema, snap, sources)

    assert result["physical_tables"] == 3
    assert result["dispositions"] == {"translation": 1, "support": 1, "outside": 1}
    assert result["missing_tables"] == ["missing_tbl"]
    assert result["missing_fields"] == 2  # ghost_field + missing_tbl.x
    cells = result["configured_cells"]
    assert cells["matched"] == 1
    assert cells["raw_only"] == 3  # rows 2,3 item_name + both descriptions... see below
    assert result["undecodable"] >= 1
    item = next(t for t in result["tables"] if t["table"] == "item_data")
    assert item["missing_fields"] == ["ghost_field"]
    name_col = next(c for c in item["columns"] if c["name"] == "item_name")
    assert name_col["profile"]["undecodable"] == 1
    assert name_col["profile"]["filtered"] == 1  # 'plain ascii' fails require_jp policy


# --- pattern_scan(): families, collisions, overlaps, determinism -----------------


def _scan_fixture():
    entries = [
        {"id": 1, "category": "character", "subtype": "short_name",
         "jp": "キョウカ", "en": "Kyouka", "aliases_jp": ["きょうか"]},
        {"id": 2, "category": "term", "subtype": "stat", "jp": "攻撃力", "en": "ATK"},
        {"id": 3, "category": "term", "subtype": "term", "jp": "テスト", "en": "Test A"},
        {"id": 4, "category": "term", "subtype": "term", "jp": "テスト", "en": "Test B"},
    ]
    texts = {
        "e1": "・キョウカの攻撃力+10%",
        "e2": "・きょうかの攻撃力+10%",
        "e3": "・テストを調べる\n・二行目の記述",
    }
    sources = {eid: _source(eid, "unit_enemy_data.comment", jp, key=f"k{i}")
               for i, (eid, jp) in enumerate(texts.items())}
    reps = {eid: [] for eid in texts}
    return sources, reps, entries


def test_scan_alias_shapes_and_shuffled_determinism():
    sources, reps, entries = _scan_fixture()
    first = pattern_scan.scan(sources, reps, entries, frozenset())
    shuffled = dict(reversed(list(sources.items())))
    second = pattern_scan.scan(shuffled, reps, entries, frozenset())
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True
    )
    unit_families = [f for f in first["families"] if "{UNIT:1}" in f["shape"] and "{STAT:1}" in f["shape"]]
    assert unit_families
    family = unit_families[0]
    assert family["support"] == 2  # jp and alias surface share one shape
    assert family["representatives"] == 2
    assert family["residual_chars"] > 0
    kinds = {f["family"] for f in first["families"]}
    assert {"whole", "bullet"} <= kinds


def test_scan_collision_and_pairwise_overlap_accounting():
    sources, reps, entries = _scan_fixture()
    result = pattern_scan.scan(sources, reps, entries, frozenset())
    flagged = [miss for f in result["families"] for miss in f["near_misses"]]
    assert any("collision" in miss[3] for miss in flagged)
    # e1/e2 share identical span families; every overlapping pair is accounted once.
    pair_families = [f for f in result["families"]
                     if f["representatives"] == 2 and f["residual_chars"] > 0]
    assert len(pair_families) >= 2
    overlap_pairs = {(a, b) for a, b, _ in result["overlaps"]}
    expected = {
        tuple(sorted((x["id"], y["id"])))
        for i, x in enumerate(pair_families) for y in pair_families[i + 1:]
        if {s[0] for s in x["positives"]} == {s[0] for s in y["positives"]}
    }
    assert expected and expected <= overlap_pairs
    for f in result["families"]:
        assert f["residual_chars"] <= sum(b - a for a, b, _ in
                                          [(p[1], p[2], 0) for p in f["positives"]]) * max(1, f["representatives"])


def test_scan_preserved_and_raw_only_flags():
    sources, reps, entries = _scan_fixture()
    result = pattern_scan.scan(
        sources, reps, entries, {"unit_enemy_data.comment"}, frozenset()
    )
    reasons = {r for f in result["families"] for r in f["reasons"]}
    assert "raw-only or preserved" in reasons
    assert all(f["representatives"] == 0 for f in result["families"])
    raw = dict(sources)
    raw["e9"] = _source("e9", "unit_enemy_data.comment", "・キョウカの攻撃力+10%", raw_only=True)
    reps["e9"] = []
    flagged = pattern_scan.scan(raw, reps, entries, frozenset())
    assert any("raw-only or preserved" in miss[3]
               for f in flagged["families"] for miss in f["near_misses"])


# --- plan_workpacks()/split_workpacks() parity ----------------------------------


def _plan_parity(tmp_path, rows, **split_kwargs):
    source, schema = tmp_path / "source.db", tmp_path / "schema.json"
    _fixture_db(source, rows)
    selections = {
        t: [c for c in records[0] if c not in set(SCHEMA["tables"][t]["pk_columns"])]
        for t, records in rows.items()
    }
    _fixture_schema(schema, selections)
    g = _glossary(tmp_path)
    store = WorkspaceStore(tmp_path / "mimi.db")
    extract_derived_db(store=store, derived_db_path=source, schema_path=schema, glossary=g)
    plan = plan_workpacks(store=store, glossary=g, split_config=SplitConfig(), **split_kwargs)
    plan_again = plan_workpacks(store=store, glossary=g, split_config=SplitConfig(), **split_kwargs)
    assert json.dumps(plan.batches, ensure_ascii=False, sort_keys=True) == json.dumps(
        plan_again.batches, ensure_ascii=False, sort_keys=True
    )
    result = split_workpacks(
        store=store, workpack_dir=tmp_path / "packs", glossary=g,
        split_config=SplitConfig(), write_prompts=False, **split_kwargs,
    )
    manifest = json.loads((tmp_path / "packs" / "workpacks" / "MANIFEST.json").read_text(encoding="utf-8"))
    assert result.workpacks_created == len(plan.batches) == len(manifest["workpacks"])
    assert result.deferred == plan.deferred
    assert result.skipped_skill_action_regex == plan.skipped_skill_action_regex
    for batch, item in zip(plan.batches, manifest["workpacks"], strict=True):
        wp = json.loads((tmp_path / "packs" / item["json_path"]).read_text(encoding="utf-8"))
        expected_public = [
            {k: v for k, v in e.items() if k != "_linked_entries"} for e in batch["packed_entries"]
        ]
        assert wp["entries"] == expected_public
        links = store.conn.execute(
            "SELECT entry_id, linked_entries_json FROM workpack_items WHERE workpack_id=?",
            (item["workpack_id"],),
        ).fetchall()
        expected_links = {e["entry_id"]: e["_linked_entries"] for e in batch["packed_entries"]}
        assert {r["entry_id"]: json.loads(r["linked_entries_json"]) for r in links} == expected_links
    return store, plan, result


def test_plan_split_parity_linked_keys_and_base_deferral(tmp_path):
    rows = {
        "item_data": [
            {"item_id": 1, "item_name": "ポーション", "description": "ポーション"},
            {"item_id": 2, "item_name": "エリクサー", "description": "HPを回復する"},
        ],
        "bsm_parts": [{"parts_id": 1, "name": "オムレツ"}],
        "bsm_parts_bonus": [{"bonus_id": 1, "description": "オムレツに<1>HP+10%"}],
    }
    store, plan, result = _plan_parity(tmp_path, rows, dispatch_limit=0)
    store.close()
    packed_ids = {e["entry_id"] for b in plan.batches for e in b["packed_entries"]}
    linked = [e for b in plan.batches for e in b["packed_entries"] if len(e["_linked_entries"]) > 1]
    assert linked, "expected at least one linked binding"
    # The bonus derivative defers to the selected bsm_parts.name base exactly once.
    assert plan.deferred == result.deferred == 1
    assert not any("bsm_parts_bonus" in e["source_table"] for e in
                   (x for b in plan.batches for x in b["packed_entries"]))
    assert any("bsm_parts" == e["source_table"] for e in
               (x for b in plan.batches for x in b["packed_entries"]))
    assert packed_ids


def test_plan_split_parity_missing_base_and_capped_selection(tmp_path):
    rows = {"bsm_parts_bonus": [{"bonus_id": 1, "description": "オムレツに<1>HP+10%"}]}
    store, plan, _ = _plan_parity(tmp_path / "a", rows, dispatch_limit=0)
    store.close()
    assert plan.deferred == 0
    assert any(e["source_table"] == "bsm_parts_bonus" for b in plan.batches for e in b["packed_entries"])

    rows2 = {
        "item_data": [
            {"item_id": i, "item_name": f"アイテム{i}", "description": f"説明{i}"}
            for i in range(1, 6)
        ]
    }
    source, schema = tmp_path / "b" / "source.db", tmp_path / "b" / "schema.json"
    _fixture_db(source, rows2)
    _fixture_schema(schema, {"item_data": ["item_name", "description"]})
    g = _glossary(tmp_path / "b")
    store = WorkspaceStore(tmp_path / "b" / "mimi.db")
    extract_derived_db(store=store, derived_db_path=source, schema_path=schema, glossary=g)
    full = plan_workpacks(store=store, glossary=g, split_config=SplitConfig(), dispatch_limit=0)
    capped = plan_workpacks(store=store, glossary=g, split_config=SplitConfig(), limit=1, dispatch_limit=0)
    full_count = sum(len(b["packed_entries"]) for b in full.batches)
    capped_count = sum(len(b["packed_entries"]) for b in capped.batches)
    assert 0 < capped_count < full_count
    capped_split = split_workpacks(
        store=store, workpack_dir=tmp_path / "b" / "packs", glossary=g,
        split_config=SplitConfig(), limit=1, dispatch_limit=0, write_prompts=False,
    )
    assert capped_split.entries_packed == capped_count
    assert capped_split.workpacks_created == len(capped.batches)
    store.close()
