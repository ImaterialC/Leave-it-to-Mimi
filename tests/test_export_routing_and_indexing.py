"""Contracts for the 0_MasterDB routing and section layout."""
import hashlib
import json
from pathlib import Path

import pytest

from mimi.config import SplitConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.extract.relations import UNIT_OWNED_TABLES
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.skill.state import bootstrap_from_managed_tree
from mimi.workpack.splitter import split_workpacks
from mimi.xuat.exporter import _assert_unique_section_headers, export_translations
from mimi.xuat.indexer import sync_manual_edits
from mimi.xuat.ownership import (
    _determine_key_destination,
    _select_authoritative_rep,
    is_field_sectioned_path,
)


def row(table, field, uid=None, eid=None):
    return dict(source_table=table, field_path=field, primary_unit_id=uid,
                entry_id=eid or f"{table}.{field}.{uid}", record_key=str(uid),
                category="Catalog", file_stem_hint="Catalog")


def route(rows, units=()):
    return _determine_key_destination(rows, {u: f"Unit_{u}" for u in units}, set(units), {})[0]


@pytest.mark.parametrize("special", [900103, 170101, 906601, 190801])
def test_playable_name_precedes_secondary_and_special(special):
    rows = [row("emblem_data", "name"), row("unit_data", "unit_name", special),
            row("unit_data", "unit_name", 100101)]
    assert route(rows, (100101, special)) == "0_MasterDB/Units/Unit_100101.txt"


def test_promoted_sparse_unit_keeps_its_name():
    assert route([row("tips", "name"), row("unit_data", "unit_name", 123456)],
                 (123456,)) == "0_MasterDB/Units/Unit_123456.txt"


@pytest.mark.parametrize(("table", "field", "expected"), [
    ("unit_profile", "voice", "VoiceActors"),
    ("unit_profile", "guild", "Profiles"),
    ("unit_background", "bg_name", "Locations"),
])
def test_dedicated_fields_precede_secondary(table, field, expected):
    assert route([row("tips", "name"), row(table, field)]) == f"0_MasterDB/{expected}.txt"


def test_nonplayable_name_uses_profile_header():
    name = row("unit_data", "unit_name")
    race = row("unit_profile", "race")
    assert route([name, race]) == "0_MasterDB/Profiles.txt"
    assert _select_authoritative_rep([name, race], playable_units=set(), entry_links={},
                                    rel_path="0_MasterDB/Profiles.txt") == race


def test_guildhouse_and_skills_keep_unit_ownership():
    units = (100101, 100102)
    a = row("room_unit_comments", "description", units[0])
    b = row("room_unit_comments", "description", units[1])
    assert route([a], units) == "0_MasterDB/Units/Unit_100101.txt"
    assert route([a, b], units) == "0_MasterDB/GuildHouse_Shared.txt"
    assert route([row("skill_data", "description")], units) == "0_MasterDB/Skills_Shared.txt"
    assert {"room_unit_comments", "skill_data", "skill_action"} <= UNIT_OWNED_TABLES
    assert a["primary_unit_id"] == units[0]


@pytest.mark.parametrize("path", ["Furniture.txt", "Z_Shared.txt", "Units/Unit_100101.txt",
                                  "Profiles.txt", "VoiceActors.txt", "Locations.txt",
                                  "Skills_Shared.txt", "GuildHouse_Shared.txt"])
def test_section_header_contract(path):
    header = "// --- example ---"
    _assert_unique_section_headers(path, [header, "a=b"])
    with pytest.raises(RuntimeError, match="Duplicate section header"):
        _assert_unique_section_headers(path, [header, "a=b", header])
    assert is_field_sectioned_path(f"0_MasterDB/{path}") == (path != "Furniture.txt")
def test_cold_bootstrap_sync_and_orphan_pruning(tmp_path):
    cfg = load_config(overrides={"priconne_tl_root": str(tmp_path / "tl"),
                                 "workspace_db_path": str(tmp_path / "db"),
                                 "archive_dir": str(tmp_path / "archive")})
    store = WorkspaceStore(tmp_path / "db")
    sha = lambda text: hashlib.sha256(text.encode()).hexdigest()  # noqa: E731
    tree_sha = "a" * 64
    meta = {"glossary_v4": {"profile": GLOSSARY_PROFILE_V4, "tree_sha256": tree_sha,
                            "contract_revision": CONTRACT_REVISION_V4, "schema_version": SCHEMA_VERSION_V4}}
    glossary = ActiveGlossaryV4(tmp_path, tmp_path, tree_sha, {}, "", {"schema_version": 3, "entries": []})
    try:
        store.conn.execute(
            "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at) VALUES (?,?,?,?,?)",
            ("test", "test", "test", json.dumps(meta), "now"),
        )
        jp = "試験用"
        store.conn.execute(
            """INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
            file_stem_hint,raw_jp,decoded_jp,source_sha256,first_snapshot_id,last_snapshot_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,1,1)""",
            ("e1", "unit_profile", "1", "voice", "Profiles", "", "Profiles", jp, jp, sha(jp)),
        )
        store.conn.execute("UPDATE entries SET owner_scope='SINGLE_UNIT', primary_unit_id=100101 WHERE entry_id='e1'")
        store.conn.commit()
        units = ResolvedUnitsSnapshot.from_cache_dict({
            "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
            "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
        })
        split_glossary = ActiveGlossaryV4(tmp_path, tmp_path, tree_sha, {}, "", {"entries": []}, resolved_units=units)
        split = split_workpacks(store=store, workpack_dir=tmp_path / "packs", glossary=split_glossary,
                                split_config=SplitConfig(), unit_first=True, write_prompts=False)
        manifest = json.loads(Path(split.manifest_path).read_text(encoding="utf-8"))
        pack = json.loads((tmp_path / "packs" / manifest["workpacks"][0]["json_path"]).read_text(encoding="utf-8"))
        assert (pack["owner_scope"], pack["unit_id"]) == ("SINGLE_UNIT", 100101)
        store.upsert_translation(entry_id="e1", source_sha256=sha(jp), en_text="A simple line.",
                                 status="REVIEWED", origin="test", origin_ref="", validation={}, now_iso="now")
        old = cfg.tl_text_dir / "0_MasterDB" / "Old.txt"
        old.parent.mkdir(parents=True)
        old.write_text("// [mimi:managed] category=Old\n", encoding="utf-8")
        store.conn.execute(
            "INSERT INTO managed_files(rel_path,category,file_sha256,last_run_id,updated_at) VALUES (?,?,?,?,?)",
            ("0_MasterDB/Old.txt", "Old", hashlib.sha256(old.read_bytes()).hexdigest(), "old", "now"),
        )
        store.conn.commit()
        result = export_translations(store=store, tl_root=cfg.priconne_tl_root, tl_text_dir=cfg.tl_text_dir,
                                     staging_dir=tmp_path / "stage", archive_dir=cfg.archive_dir,
                                     apply_to_tl=True, skip_unmanaged_scan=True)
        assert result.orphans_pruned == 1 and not old.exists()
        store.conn.execute("DELETE FROM translations")
        store.conn.execute("DELETE FROM managed_files")
        store.conn.commit()
        counts = bootstrap_from_managed_tree(cfg=cfg, store=store, glossary=glossary, skill_state={"groups": {}})
        assert counts["ordinary_restored"] == 1
        profile = cfg.tl_text_dir / "0_MasterDB" / "VoiceActors.txt"
        profile.write_text(profile.read_text(encoding="utf-8").replace("A simple line.", "A simple line today."),
                           encoding="utf-8")
        synced = sync_manual_edits(store=store, tl_text_dir=cfg.tl_text_dir, glossary=glossary)
        assert synced["files_synced"] == 1
        assert store.conn.execute("SELECT en_text FROM translations WHERE entry_id='e1'").fetchone()[0] == "A simple line today."
    finally:
        store.close()
