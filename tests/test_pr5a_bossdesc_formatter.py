"""Tests for PR 5A: pure Boss Description formatter (Rev 4) and conflict-free boundary wiring."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from mimi.config import (
    DEFAULT_LHS_NEWLINE_STRIP_FIELDS,
    DEFAULT_RHS_NEWLINE_STRIP_FIELDS,
    NewlineStripConfig,
    SplitConfig,
    ValidationConfig,
    load_config,
)
from mimi.db.store import WorkspaceStore
from mimi.extract.global_masterdb import (
    GLOBAL_QUALITY_FILTER_VERSION,
    import_global_masterdb,
)
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.skill.state import bootstrap_from_managed_tree
from mimi.workpack.importer import import_responses
from mimi.workpack.splitter import split_workpacks
from mimi.xuat.boss_desc import (
    format_boss_description_en,
    format_boss_description_for_group,
    is_boss_description_entry,
    is_boss_description_group,
)
from mimi.xuat.exporter import (
    build_export_plans,
    expand_enemy_skill_slot_placeholders,
    export_translations,
)
from mimi.xuat.indexer import sync_manual_edits
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import ENEMIES_REL_PATH, resolve_corpus_ownership


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_glossary(tmp_path: Path, tree_sha: str = "a" * 64) -> ActiveGlossaryV4:
    units = ResolvedUnitsSnapshot.from_cache_dict(
        {
            "units": {},
            "comment_sources": {},
            "comment_members": {},
            "unknown_suffixes": {},
            "unresolved_sources": [],
            "unresolved_dialogue": [],
            "unresolved_targets": [],
            "missing_guidance": [],
        }
    )
    return ActiveGlossaryV4(
        tmp_path,
        tmp_path,
        tree_sha,
        {},
        "",
        {"schema_version": 3, "entries": []},
        resolved_units=units,
    )


def _clean_load_config(tmp_path: Path):
    return load_config(
        overrides={
            "priconne_tl_root": str(tmp_path / "tl"),
            "workspace_db_path": str(tmp_path / "mimi.db"),
            "archive_dir": str(tmp_path / "archive"),
            "newline_strip": {
                "enabled": True,
                "lhs_fields": list(DEFAULT_LHS_NEWLINE_STRIP_FIELDS),
                "rhs_fields": list(DEFAULT_RHS_NEWLINE_STRIP_FIELDS),
            },
        }
    )


def _seed_snapshot(store: WorkspaceStore, tree_sha: str = "a" * 64) -> None:
    meta = {
        "glossary_v4": {
            "profile": GLOSSARY_PROFILE_V4,
            "tree_sha256": tree_sha,
            "contract_revision": CONTRACT_REVISION_V4,
            "schema_version": SCHEMA_VERSION_V4,
        }
    }
    store.conn.execute(
        "INSERT INTO snapshots(provider, db_path, db_sha256, provenance_json, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("test", "test.db", "b" * 64, json.dumps(meta), "now"),
    )


def _insert_entry(
    store: WorkspaceStore,
    eid: str,
    table: str,
    field: str,
    jp: str,
    *,
    record_key: str | None = None,
    category: str = "Enemies",
    file_stem: str = "Enemies",
    context_json: str = "{}",
    ksha: str | None = None,
) -> str:
    rk = record_key if record_key is not None else eid
    collapsed = ksha or compute_four_forms(jp).trimmed_collapsed_sha
    store.conn.execute(
        """
        INSERT INTO entries(
            entry_id, source_table, record_key, field_path, category, folder_name,
            file_stem_hint, raw_jp, decoded_jp, source_sha256, key_collapsed_sha,
            context_json, first_snapshot_id, last_snapshot_id
        ) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, 1, 1)
        """,
        (eid, table, rk, field, category, file_stem, jp, jp, _sha(jp), collapsed, context_json),
    )
    return collapsed


def test_is_boss_description_entry_and_group():
    assert is_boss_description_entry({"source_table": "unit_enemy_data", "field_path": "comment"})
    assert is_boss_description_entry({"source_table": "enemy_comment_override", "field_path": "comment"})
    assert is_boss_description_entry(
        {
            "source_table": "skill_data",
            "field_path": "description",
            "context_json": json.dumps({"is_enemy_only_skill": True}),
        }
    )
    assert not is_boss_description_entry(
        {"source_table": "skill_data", "field_path": "description", "context_json": "{}"}
    )
    assert not is_boss_description_entry(
        {
            "source_table": "skill_data",
            "field_path": "description",
            "context_json": json.dumps({"is_enemy_only_skill": False}),
        }
    )
    assert not is_boss_description_entry({"source_table": "unit_enemy_data", "field_path": "unit_name"})

    enemy_row = {"source_table": "unit_enemy_data", "field_path": "comment", "context_json": "{}"}
    name_row = {"source_table": "unit_enemy_data", "field_path": "unit_name", "context_json": "{}"}
    assert is_boss_description_group([enemy_row])
    assert not is_boss_description_group([])
    assert not is_boss_description_group([enemy_row, name_row])

    # Non-boss mixed RHS-strip group stays untouched.
    rhs_strip_row = {"source_table": "unit_comments", "field_path": "description", "context_json": "{}"}
    assert not is_boss_description_group([enemy_row, rhs_strip_row], newline_strip=NewlineStripConfig())
    raw = "【Skill 1】\n- Hits foes."
    assert format_boss_description_for_group([enemy_row, name_row], raw) == raw


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Wrapped negative continuation must NOT become a bullet
        (
            "Deals damage to all enemies and\n- 50% TP reduction.",
            "Deals damage to all enemies and - 50% TP reduction.",
        ),
        # Negative number token directly after header must NOT become a bullet
        ("[Skill 1]\n-50% DEF to closest enemy.", "[Skill 1]\n-50% DEF to closest enemy."),
        # Legitimate bullet starting with "- 50%" inside a section IS unified
        ("[Skill 1]\n- 50% DEF reduction to closest enemy.", "[Skill 1]\n► 50% DEF reduction to closest enemy."),
        # Missing-space hyphen bullet (Global unit_id=300500 style)
        (
            "[Physical] A warrior.\n\n-Deals medium damage\nto one foe.\n\n-Blinds foes.",
            "[Physical] A warrior.\n\n► Deals medium damage to one foe.\n► Blinds foes.",
        ),
        # Lone hyphen placeholder preserved
        ("-", "-"),
        # Global bullet directly after period-ended sentence
        ("An attack.\n- Deals fire damage.\n- Inflicts Burn.", "An attack.\n► Deals fire damage.\n► Inflicts Burn."),
        # Fullwidth ％ -> % placeholder fabrication triggers fail-open parity guard
        ("Reduces SP％down by 50％.", "Reduces SP％down by 50％."),
        # Soft-wrapped header + following bullet converges in 1 pass
        (
            "[Physical] Lore sentence.\n\n[Triggers at 30s\nRemaining]\n- Deals fire damage.",
            "[Physical] Lore sentence.\n\n[Triggers at 30s Remaining]\n► Deals fire damage.",
        ),
        # Nested bracket header
        (
            "[Physical] Lore.\n[Triggers at 30% HP [Below]]\n・Deals damage.",
            "[Physical] Lore.\n\n[Triggers at 30% HP [Below]]\n► Deals damage.",
        ),
        # Colorized header
        (
            "[Physical] Lore.\n[FF0000][On Death][-]\n\n• Explodes.",
            "[Physical] Lore.\n\n[FF0000][On Death][-]\n► Explodes.",
        ),
        # Standalone NGUI tag lines must not be swallowed by prose unwrap
        ("[FF0000]\nDeals fire damage.\n[-]", "[FF0000]\nDeals fire damage.\n[-]"),
        # NGUI [url=...] line is a tag-only line, not a header
        ("[url=https://example.com]\nInfo line.", "[url=https://example.com]\nInfo line."),
        # Line-1 role tag stays inline with opening lore
        (
            "【Physical】\nAn evolved Petit Gryphon.\n\n【Special Effects】\n\n・Ignores Flight\n\n【Skill １】\n・Deals physical damage",
            "[Physical] An evolved Petit Gryphon.\n\n[Special Effects]\n► Ignores Flight\n\n[Skill 1]\n► Deals physical damage",
        ),
        # Consecutive headers: header-before \n\n wins over header-after \n
        ("[Header 1]\n\n\n[Header 2]\n\n► Effect.", "[Header 1]\n\n[Header 2]\n► Effect."),
        # Unity tag preservation and dual-color NGUI gradient
        (
            "[Physical] <color=#FFBB00>Fiery</color> beast.\n\n[Skill 1]\n・Deals [FF0000,00FF00]massive[-] damage.",
            "[Physical] <color=#FFBB00>Fiery</color> beast.\n\n[Skill 1]\n► Deals [FF0000,00FF00]massive[-] damage.",
        ),
        # Fullwidth slash comment-prefix hazard triggers fail-open
        ("Safe line\n／／not a comment", "Safe line\n／／not a comment"),
    ],
)
def test_format_boss_description_edge_cases_and_idempotence(raw: str, expected: str):
    out1 = format_boss_description_en(raw)
    assert out1 == expected
    assert format_boss_description_en(out1) == out1


def test_slot_expansion_after_format():
    fmt_skill = format_boss_description_en("【Skill {0}】\n\n・Deals physical damage.")
    assert fmt_skill == "[Skill {0}]\n► Deals physical damage."
    pairs, warns = expand_enemy_skill_slot_placeholders(
        "【スキル{0}】\n・前から敵１体に物理ダメージ",
        fmt_skill,
        ["main_skill_1", "main_skill_2"],
    )
    assert not warns
    assert pairs == [
        ("【スキル１】\n・前から敵１体に物理ダメージ", "[Skill 1]\n► Deals physical damage."),
        ("【スキル２】\n・前から敵１体に物理ダメージ", "[Skill 2]\n► Deals physical damage."),
    ]


def test_ownership_legacy_and_protected_sibling_no_conflict(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        jp = "【物理】ボス説明"
        _insert_entry(store, "e1", "unit_enemy_data", "comment", jp, record_key="1")
        _insert_entry(store, "e2", "enemy_comment_override", "comment", jp, record_key="2")
        # Legacy protected human row with hyphen bullet + new formatted worker row
        store.upsert_translation(
            entry_id="e1",
            source_sha256=_sha(jp),
            en_text="[Physical] Boss.\n\n- Hits all foes.",
            status="APPROVED",
            origin="human",
            origin_ref="manual",
            validation={},
            now_iso="now",
        )
        store.upsert_translation(
            entry_id="e2",
            source_sha256=_sha(jp),
            en_text="[Physical] Boss.\n\n► Hits all foes.",
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="pack",
            validation={},
            now_iso="now",
        )
        store.conn.commit()

        plan = resolve_corpus_ownership(store=store, allowed_statuses=["REVIEWED", "APPROVED"])
        assert ENEMIES_REL_PATH in plan.items_by_file

        plans, _skipped, _warns, _own = build_export_plans(store=store, min_status="REVIEWED")
        enemies_plan = next(p for p in plans if p.rel_path == ENEMIES_REL_PATH)
        assert "► Hits all foes." in enemies_plan.content
        assert "- Hits all foes." not in enemies_plan.content


def test_playable_skill_description_untouched_on_export(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        jp_play = "目の前の敵に物理ダメージ"
        raw_en = "Deals damage.\n- Secondary line."
        _insert_entry(
            store,
            "play1",
            "skill_data",
            "description",
            jp_play,
            category="Skills",
            file_stem="Skills_Shared",
            context_json="{}",
        )
        store.upsert_translation(
            entry_id="play1",
            source_sha256=_sha(jp_play),
            en_text=raw_en,
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="pack",
            validation={},
            now_iso="now",
        )
        store.conn.commit()

        plans, _s, _w, _o = build_export_plans(store=store, min_status="REVIEWED")
        shared = next(p for p in plans if p.rel_path == "0_MasterDB/Skills_Shared.txt")
        assert "- Secondary line." in shared.content
        assert "► Secondary line." not in shared.content


def test_sync_manual_edits_zero_false_promotion_for_boss_desc(tmp_path: Path):
    cfg = _clean_load_config(tmp_path)
    glossary = _make_glossary(tmp_path)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        _seed_snapshot(store)
        jp = "【物理】ボス"
        _insert_entry(store, "b1", "unit_enemy_data", "comment", jp, record_key="1")
        # Legacy unformatted DB text
        store.upsert_translation(
            entry_id="b1",
            source_sha256=_sha(jp),
            en_text="[Physical] Boss.\n\n- Hits all foes.",
            status="REVIEWED",
            origin="global_masterdb",
            origin_ref="global_master.db_20230330",
            validation={},
            now_iso="now",
        )
        store.conn.commit()

        # Export writes canonical formatted '► Hits all foes.' to Enemies.txt
        export_translations(
            store=store,
            tl_root=cfg.priconne_tl_root,
            tl_text_dir=cfg.tl_text_dir,
            staging_dir=tmp_path / "stage",
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            apply_to_tl=True,
            skip_unmanaged_scan=True,
        )
        # Touch managed file sha so sync_manual_edits actually inspects lines (simulates editing another row)
        store.conn.execute("UPDATE managed_files SET file_sha256 = 'stale'")
        store.conn.commit()

        res = sync_manual_edits(
            store=store,
            tl_text_dir=cfg.tl_text_dir,
            glossary=glossary,
            val_config=ValidationConfig(),
        )
        assert res["files_blocked"] == 0
        assert res["entries_updated"] == 0
        row = store.conn.execute(
            "SELECT status, origin FROM translations WHERE entry_id = 'b1'"
        ).fetchone()
        assert (row["status"], row["origin"]) == ("REVIEWED", "global_masterdb")


def test_global_masterdb_v8_format_and_zero_churn(tmp_path: Path):
    assert GLOBAL_QUALITY_FILTER_VERSION == 8
    en_db = tmp_path / "redive_en_mask.db"
    schema_path = tmp_path / "schema.json"
    schema = {
        "tables": {
            "unit_enemy_data": {
                "pk_columns": ["unit_id"],
                "fields": {
                    "comment": {
                        "category": "Enemies",
                        "decode_literal_newline": True,
                    }
                },
            }
        }
    }
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    with sqlite3.connect(en_db) as gconn:
        gconn.execute("CREATE TABLE unit_enemy_data(unit_id INTEGER PRIMARY KEY, comment TEXT)")
        gconn.execute(
            "INSERT INTO unit_enemy_data VALUES (206700, ?)",
            ("A peculiar monster.\n\n- Hits foes.\n- Boosts ATK.",),
        )
        gconn.commit()

    glossary = _make_glossary(tmp_path)
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        jp = "ヒヨリの姿をした特殊な魔物"
        _insert_entry(store, "u1", "unit_enemy_data", "comment", jp, record_key="unit_id=206700")
        store.conn.commit()

        r1 = import_global_masterdb(
            store=store,
            en_db_path=en_db,
            schema_path=schema_path,
            glossary=glossary,
            source_tag="global_master.db_20230330",
        )
        assert r1.imported_pk == 1
        en_val = store.conn.execute(
            "SELECT en_text FROM translations WHERE entry_id = 'u1'"
        ).fetchone()[0]
        assert en_val == "A peculiar monster.\n\n► Hits foes.\n► Boosts ATK."

        r2 = import_global_masterdb(
            store=store,
            en_db_path=en_db,
            schema_path=schema_path,
            glossary=glossary,
            source_tag="global_master.db_20230330",
        )
        assert r2.imported_pk == 0
        assert r2.already_current == 1


def test_importer_group_atomic_skips_mixed_key(tmp_path: Path):
    glossary = _make_glossary(tmp_path)
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        jp_mixed = "カオリのシャドウ"
        ksha = compute_four_forms(jp_mixed).trimmed_collapsed_sha
        _insert_entry(store, "c1", "unit_enemy_data", "comment", jp_mixed, record_key="1", ksha=ksha)
        _insert_entry(store, "n1", "unit_enemy_data", "unit_name", jp_mixed, record_key="1", ksha=ksha)
        store.conn.commit()

        # Split only comment entry; importer must check DB-wide siblings and skip formatting!
        split = split_workpacks(
            store=store,
            workpack_dir=tmp_path / "packs",
            glossary=glossary,
            split_config=SplitConfig(),
            write_prompts=False,
        )
        manifest = json.loads(Path(split.manifest_path).read_text(encoding="utf-8"))
        wp_meta = manifest["workpacks"][0]
        wp = json.loads((tmp_path / "packs" / wp_meta["json_path"]).read_text(encoding="utf-8"))
        resp_dir = tmp_path / "resp"
        resp_dir.mkdir()
        resp = {
            "workpack_id": wp["workpack_id"],
            "binding_sha256": wp["binding_sha256"],
            "translations": [{"entry_id": wp["entries"][0]["entry_id"], "en": "- Kaori's Shadow"}],
        }
        (resp_dir / f"{wp['workpack_id']}.response.json").write_text(
            json.dumps(resp), encoding="utf-8"
        )
        imp = import_responses(
            store=store,
            responses_dir=resp_dir,
            glossary=glossary,
            val_config=ValidationConfig(),
            promote_clean=True,
        )
        assert imp.entries_imported == 2
        ens = {
            r["entry_id"]: r["en_text"]
            for r in store.conn.execute("SELECT entry_id, en_text FROM translations")
        }
        assert ens["c1"] == "- Kaori's Shadow"
        assert ens["n1"] == "- Kaori's Shadow"


def test_bootstrap_normalizes_legacy_boss_desc(tmp_path: Path):
    cfg = _clean_load_config(tmp_path)
    glossary = _make_glossary(tmp_path)
    enemies_file = cfg.tl_text_dir / "0_MasterDB" / "Enemies.txt"
    enemies_file.parent.mkdir(parents=True, exist_ok=True)
    enemies_file.write_text(
        "// [mimi:managed] category=Enemies tables=unit_enemy_data\n"
        "// --- unit_enemy_data.comment ---\n"
        "【物理】テストボス=- Test boss.\\n\\n- Hits foes.\n",
        encoding="utf-8",
    )
    with WorkspaceStore(cfg.workspace_db_path) as store:
        _seed_snapshot(store)
        _insert_entry(store, "b1", "unit_enemy_data", "comment", "【物理】テストボス", record_key="1")
        store.conn.commit()
        counts = bootstrap_from_managed_tree(
            cfg=cfg,
            store=store,
            glossary=glossary,
            skill_state={"groups": {}, "summary": {}},
            bootstrap_ordinary=True,
            bootstrap_skills=False,
        )
        assert counts["ordinary_restored"] == 1
        en_val = store.conn.execute(
            "SELECT en_text FROM translations WHERE entry_id = 'b1'"
        ).fetchone()[0]
        assert en_val == "► Test boss.\n► Hits foes."
