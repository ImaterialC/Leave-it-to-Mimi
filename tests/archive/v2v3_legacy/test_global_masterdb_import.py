"""Tests for the lean Global MasterDB canonical import, swap+fallback, and XUAT attribution pipeline."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mimi import cli as mimi_cli
from mimi.config import NewlineStripConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.extract.global_masterdb import (
    GLOBAL_IMPORT_META_KEY,
    GLOBAL_MASTERDB_ORIGIN,
    apply_best_effort_glossary_swap,
    classify_jp_drift,
    compute_global_import_fingerprint,
    derive_global_source_tag,
    import_global_masterdb,
    is_global_import_current,
    validate_global_translation,
)
from mimi.extract.glossary_sync import GlossaryBundle, GlossaryEntry
from mimi.ops.auto_flow import auto_sync
from mimi.ops.manifest import _protected_paths
from mimi.skill.state import bootstrap_from_managed_tree
from mimi.xuat.archiver import undo_run
from mimi.xuat.codec import parse_xuat_line
from mimi.xuat.exporter import export_translations
from mimi.xuat.indexer import index_priconnere_tl, sync_manual_edits
from mimi.xuat.simulator import simulate_xuat_load


def _make_bundle(*entries: GlossaryEntry) -> GlossaryBundle:
    chars: dict[str, GlossaryEntry] = {}
    terms: dict[str, GlossaryEntry] = {}
    for e in entries:
        if e.kind == "character":
            chars[e.jp] = e
        else:
            terms[e.jp] = e
    return GlossaryBundle(
        characters=chars,
        terms=terms,
        variants={},
        voices_by_jp={},
        forbidden_rhs_patterns=[],
        source_path="synthetic_glossary.json",
    )


def _create_global_sqlite(path: Path, tables: dict[str, tuple[list[str], list[tuple]]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    try:
        for tname, (cols, rows) in tables.items():
            col_defs = ", ".join(cols)
            conn.execute(f"CREATE TABLE {tname} ({col_defs})")
            if rows:
                ph = ", ".join("?" for _ in cols)
                conn.executemany(f"INSERT INTO {tname} VALUES ({ph})", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def _setup_workspace(tmp_path: Path) -> tuple[WorkspaceStore, Path, Path, Path, Path]:
    ws_db = tmp_path / "data" / "mimi.db"
    tl_root = tmp_path / "PriconneRe-TL"
    tl_text = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    tl_text.mkdir(parents=True, exist_ok=True)
    archive_dir = tmp_path / "data" / "archive"
    staging_dir = tmp_path / "out" / "xuat"
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    store = WorkspaceStore(ws_db)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO snapshots(provider, game_version, db_path, db_sha256, provenance_json, entry_count, created_at) "
            "VALUES ('kyouka_derived', '1.0', 'derived.db', 'abc', ?, 0, '2026-01-01T00:00:00Z')",
            (json.dumps({"glossary": {"profile": "v2"}}),),
        )
        conn.execute(
            "INSERT INTO units(unit_id, unit_name_jp, base_name_jp, variant_jp, unit_name_en, file_stem, kana, guild_jp, updated_at) "
            "VALUES (100101, 'ヒヨリ', 'ヒヨリ', '', 'Hiyori', 'Hiyori_100101', 'ひより', 'G', '2026-01-01T00:00:00Z')"
        )
    return store, tl_root, tl_text, archive_dir, staging_dir


def _add_entry(
    store: WorkspaceStore,
    *,
    entry_id: str,
    table: str,
    record_key: str,
    field_path: str,
    category: str,
    decoded_jp: str,
    unit_id: int | None = None,
    export_mode: str = "literal",
    placeholders: list[str] | None = None,
    tags: list[str] | None = None,
    field_order: int = 10,
) -> str:
    from mimi.extract.text_utils import sha256_text
    from mimi.xuat.lookup_forms import compute_four_forms

    sha = sha256_text(decoded_jp)
    ksha = compute_four_forms(decoded_jp).trimmed_collapsed_sha
    owner_scope = "SINGLE_UNIT" if unit_id is not None else "GLOBAL"
    with store.transaction() as conn:
        conn.execute(
            """
            INSERT INTO entries(
                entry_id, source_table, record_key, field_path, category, folder_name,
                file_stem_hint, export_mode, owner_scope, primary_unit_id, raw_jp, decoded_jp,
                source_sha256, placeholders_json, tags_json, context_json, presence_status,
                first_snapshot_id, last_snapshot_id, record_group_key, field_order, key_collapsed_sha
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', 'ACTIVE', 1, 1, ?, ?, ?)
            """,
            (
                entry_id, table, record_key, field_path, category, category,
                category if unit_id is None else "",
                export_mode, owner_scope, unit_id, decoded_jp, decoded_jp,
                sha, json.dumps(placeholders or []), json.dumps(tags or []),
                f"{table}|{record_key}", field_order, ksha,
            ),
        )
    return sha


def test_derive_tag_and_drift_classification(tmp_path: Path) -> None:
    p = tmp_path / "20230330" / "redive_en_mask.db"
    assert derive_global_source_tag(p) == "global_master.db_20230330"
    assert derive_global_source_tag(p, "global_master.db_custom_1") == "global_master.db_custom_1"
    with pytest.raises(ValueError):
        derive_global_source_tag(p, "bad tag // inline")

    assert classify_jp_drift("BB団", "BB団") == "EXACT"
    assert classify_jp_drift("BB団……", "ＢＢ団…") == "COSMETIC"
    assert classify_jp_drift("旧スキル", "新スキル") == "SEMANTIC"


def test_protected_paths_include_global_dbs(tmp_path: Path) -> None:
    en_db = tmp_path / "20230330" / "en.db"
    jp_db = tmp_path / "20230220" / "jp.db"
    cfg = load_config(
        overrides={
            "global_masterdb": {
                "en_db_path": str(en_db),
                "jp_ref_db_path": str(jp_db),
            }
        }
    )
    prot = _protected_paths(cfg)
    assert en_db in prot
    assert jp_db in prot


def test_best_effort_glossary_swap_longest_first_and_fallback() -> None:
    glossary = _make_bundle(
        GlossaryEntry(kind="character", jp="キャル", preferred_en="Kyaru", avoid=["Karyl"], enforce="error"),
        GlossaryEntry(kind="term", jp="ぷうきち", preferred_en="Puukichi", avoid=["Pukichi"], enforce="error"),
        GlossaryEntry(kind="term", jp="主さま", preferred_en="Aruji-sama", avoid=["My Lord"], enforce="warning"),
    )
    entry = {
        "source_table": "unit_comments",
        "field_path": "description",
        "category": "HomeScreen",
        "decoded_jp": "キャルとぷうきちと主さま",
        "source_sha256": "x",
        "placeholders_json": "[]",
        "tags_json": "[]",
    }
    swapped, applied, fell_back = apply_best_effort_glossary_swap(
        entry["decoded_jp"],
        "Karyl and Pukichi, my lord!",
        entry=entry,
        glossary=glossary,
    )
    assert not fell_back
    assert swapped == "Kyaru and Puukichi, my lord!"
    assert {(s["from"], s["to"]) for s in applied} == {("Karyl", "Kyaru"), ("Pukichi", "Puukichi")}

    # If a glossary swap introduces a JP_LEAK, fall back to original Global text cleanly.
    bad_glossary = _make_bundle(
        GlossaryEntry(kind="term", jp="キャル", preferred_en="キャル", avoid=["Karyl"], enforce="error"),
    )
    kept, applied_bad, fell_back_bad = apply_best_effort_glossary_swap(
        "キャル",
        "Karyl",
        entry=entry,
        glossary=bad_glossary,
    )
    assert fell_back_bad is True
    assert kept == "Karyl"
    assert applied_bad == []


def test_import_overrides_exclusions_drift_conflicts_and_idempotency(tmp_path: Path) -> None:
    store, _tl_root, _tl_text, _arch, _stage = _setup_workspace(tmp_path)
    schema_path = Path(__file__).resolve().parents[1] / "config" / "extraction_schema.json"
    glossary = _make_bundle(
        GlossaryEntry(kind="character", jp="キャル", preferred_en="Kyaru", avoid=["Karyl"], enforce="error"),
        GlossaryEntry(kind="term", jp="主さま", preferred_en="Aruji-sama", avoid=["My Lord"], enforce="warning"),
    )

    try:
        # 1. Eligible PK override over worker_agent + glossary swap
        sha_cmt = _add_entry(
            store, entry_id="e_cmt", table="unit_data", record_key="unit_id=100101",
            field_path="comment", category="Character", decoded_jp="キャルの紹介文", unit_id=100101,
        )
        store.upsert_translation(
            entry_id="e_cmt", source_sha256=sha_cmt, en_text="AI old comment",
            status="REVIEWED", origin="worker_agent", origin_ref="wp1", commit=True,
        )
        # 2. Excluded character name (never imported)
        _add_entry(
            store, entry_id="e_name", table="unit_data", record_key="unit_id=100101",
            field_path="unit_name", category="Character", decoded_jp="ヒヨリ", unit_id=100101,
        )
        # 3. Excluded skill_data.description & skill_action.description
        _add_entry(
            store, entry_id="e_sdesc", table="skill_data", record_key="skill_id=1001001",
            field_path="description", category="Skills", decoded_jp="敵にダメージ", unit_id=100101,
        )
        _add_entry(
            store, entry_id="e_sact", table="skill_action", record_key="action_id=100100101",
            field_path="description", category="Skills", decoded_jp="敵に{0}ダメージ",
            unit_id=100101, export_mode="skill_action_regex", placeholders=["{0}"],
        )
        # 4. Excluded event_story_detail.title by default
        _add_entry(
            store, entry_id="e_evtitle", table="event_story_detail", record_key="story_id=5001001",
            field_path="title", category="StoryTitles", decoded_jp="イベント 第1話",
        )
        # 5. Semantic JP drift vs archive JP (skipped)
        _add_entry(
            store, entry_id="e_drift", table="item_data", record_key="item_id=1",
            field_path="description", category="Items", decoded_jp="新アイテム説明",
        )
        # 6. Cosmetic JP drift (allowed)
        _add_entry(
            store, entry_id="e_cos", table="item_data", record_key="item_id=2",
            field_path="description", category="Items", decoded_jp="ＢＢ団の証…",
        )
        # 7. Internal Global shared-key conflict (skipped atomically)
        _add_entry(
            store, entry_id="e_conf1", table="item_data", record_key="item_id=10",
            field_path="item_name", category="Items", decoded_jp="重複キー",
        )
        _add_entry(
            store, entry_id="e_conf2", table="item_data", record_key="item_id=11",
            field_path="item_name", category="Items", decoded_jp="重複キー",
        )
        # 8. Protected human translation (preserved)
        sha_prot = _add_entry(
            store, entry_id="e_prot", table="item_data", record_key="item_id=20",
            field_path="item_name", category="Items", decoded_jp="保護アイテム",
        )
        store.upsert_translation(
            entry_id="e_prot", source_sha256=sha_prot, en_text="Human Item Name",
            status="APPROVED", origin="human", origin_ref="manual", commit=True,
        )
        # 9. Global voice M・A・O normalization + sibling propagation
        _add_entry(
            store, entry_id="e_voice1", table="unit_profile", record_key="unit_id=100101",
            field_path="voice", category="Character", decoded_jp="マオ", unit_id=100101,
        )
        _add_entry(
            store, entry_id="e_voice2", table="unit_profile", record_key="unit_id=100102",
            field_path="voice", category="Character", decoded_jp="マオ", unit_id=100101,
        )
        # 10. Honorific soft-warning fallback kept as Global text
        _add_entry(
            store, entry_id="e_hon", table="room_unit_comments",
            record_key="unit_id=100101, trigger=1, voice_id=1, time=0",
            field_path="description", category="GuildHouse", decoded_jp="主さま、\nごはん", unit_id=100101,
        )

        en_db = _create_global_sqlite(
            tmp_path / "20230330" / "redive_en_mask.db",
            {
                "unit_data": (["unit_id INTEGER", "unit_name TEXT", "comment TEXT"], [
                    (100101, "GlobalHiyori", "Intro for Karyl.\nSecond line."),
                ]),
                "unit_profile": (["unit_id INTEGER", "voice TEXT"], [
                    (100101, "M\u30fbA\u30fbO"),
                ]),
                "skill_data": (["skill_id INTEGER", "description TEXT"], [
                    (1001001, "Should never import"),
                ]),
                "skill_action": (["action_id INTEGER", "description TEXT"], [
                    (100100101, "Deals {0} dmg"),
                ]),
                "event_story_detail": (["story_id INTEGER", "title TEXT"], [
                    (5001001, "Episode 1"),
                ]),
                "item_data": (["item_id INTEGER", "item_name TEXT", "description TEXT"], [
                    (1, "A", "Old Global Desc"),
                    (2, "B", "BB Brigade Emblem..."),
                    (10, "Conflict A", ""),
                    (11, "Conflict B", ""),
                    (20, "Global Override Attempt", ""),
                ]),
                "room_unit_comments": (
                    ["unit_id INTEGER", "trigger INTEGER", "voice_id INTEGER", "time INTEGER", "description TEXT"],
                    [(100101, 1, 1, 0, "My Lord,\nMeal time!")],
                ),
            },
        )
        jp_ref = _create_global_sqlite(
            tmp_path / "20230220" / "redive_jp_mask.db",
            {
                "item_data": (["item_id INTEGER", "item_name TEXT", "description TEXT"], [
                    (1, "A", "旧アイテム説明"),
                    (2, "B", "BB団の証……"),
                ]),
            },
        )

        # Dry-run writes zero rows
        dry = import_global_masterdb(
            store=store, en_db_path=en_db, jp_ref_db_path=jp_ref,
            schema_path=schema_path, glossary=glossary,
            newline_strip=NewlineStripConfig(), dry_run=True,
        )
        assert dry.source_tag == "global_master.db_20230330"
        assert dry.imported_pk == 4  # e_cmt, e_cos, e_voice1, e_hon
        assert dry.propagated_siblings == 1  # e_voice2
        assert store.conn.execute("SELECT en_text FROM translations WHERE entry_id='e_cmt'").fetchone()["en_text"] == "AI old comment"

        # Real import
        res = import_global_masterdb(
            store=store, en_db_path=en_db, jp_ref_db_path=jp_ref,
            schema_path=schema_path, glossary=glossary,
            newline_strip=NewlineStripConfig(), reports_dir=tmp_path / "reports",
        )
        assert res.imported_pk == 4
        assert res.propagated_siblings == 1
        assert res.overridden_existing == 1
        assert res.swapped_entries == 1
        assert res.cosmetic_drift_allowed == 1
        assert res.skipped_semantic_drift == 1
        assert res.skipped_shared_key_conflict == 1
        assert res.skipped_protected == 1
        assert res.skipped_technical_error == 0
        assert Path(res.report_md_path).is_file()

        # Verify DB state & newline collapse & M・A・O normalization & swap
        r_cmt = store.conn.execute("SELECT en_text, status, origin, origin_ref FROM translations WHERE entry_id='e_cmt'").fetchone()
        assert r_cmt["en_text"] == "Intro for Kyaru. Second line."
        assert r_cmt["status"] == "REVIEWED"
        assert r_cmt["origin"] == GLOBAL_MASTERDB_ORIGIN
        assert r_cmt["origin_ref"].startswith("global_master.db_20230330:")

        hist = store.conn.execute("SELECT en_text, origin FROM translation_history WHERE entry_id='e_cmt'").fetchall()
        assert len(hist) == 1 and hist[0]["en_text"] == "AI old comment" and hist[0]["origin"] == "worker_agent"

        assert store.conn.execute("SELECT en_text FROM translations WHERE entry_id='e_voice1'").fetchone()["en_text"] == "M.A.O"
        assert store.conn.execute("SELECT en_text FROM translations WHERE entry_id='e_voice2'").fetchone()["en_text"] == "M.A.O"
        assert store.conn.execute("SELECT en_text FROM translations WHERE entry_id='e_hon'").fetchone()["en_text"] == "My Lord, Meal time!"
        assert store.conn.execute("SELECT en_text FROM translations WHERE entry_id='e_prot'").fetchone()["en_text"] == "Human Item Name"
        for excluded_id in ("e_name", "e_sdesc", "e_sact", "e_evtitle", "e_drift", "e_conf1", "e_conf2"):
            assert store.conn.execute("SELECT 1 FROM translations WHERE entry_id=?", (excluded_id,)).fetchone() is None

        # Idempotent 2nd run: zero writes, zero extra history
        res2 = import_global_masterdb(
            store=store, en_db_path=en_db, jp_ref_db_path=jp_ref,
            schema_path=schema_path, glossary=glossary,
            newline_strip=NewlineStripConfig(),
        )
        assert res2.imported_pk == 0 and res2.propagated_siblings == 0 and res2.already_current == 5
        assert store.conn.execute("SELECT COUNT(*) FROM translation_history WHERE entry_id='e_cmt'").fetchone()[0] == 1

        # auto_sync fingerprint check
        fp = compute_global_import_fingerprint(
            en_db_path=en_db, jp_ref_db_path=jp_ref, source_tag="global_master.db_20230330",
            snapshot_id=1, glossary=glossary, exclude_fields=(), propagate_shared_keys=True,
            skip_semantic_drift=True, newline_strip=NewlineStripConfig(),
        )
        assert is_global_import_current(store.conn, fp) is False  # different exclude_fields
        saved_fp = json.loads(
            store.conn.execute("SELECT value FROM meta WHERE key=?", (GLOBAL_IMPORT_META_KEY,)).fetchone()["value"]
        )["fingerprint"]
        assert is_global_import_current(store.conn, saved_fp) is True
    finally:
        store.close()


def test_exporter_global_only_comments_bootstrap_sync_edits_and_undo(tmp_path: Path) -> None:
    store, tl_root, tl_text, archive_dir, staging_dir = _setup_workspace(tmp_path)
    glossary = _make_bundle(
        GlossaryEntry(kind="term", jp="主さま", preferred_en="Aruji-sama", avoid=["My Lord"], enforce="warning"),
    )

    try:
        # Mixed section: room_unit_comments.description (1 Global + 1 AI)
        sha_g = _add_entry(
            store, entry_id="g1", table="room_unit_comments",
            record_key="unit_id=100101, trigger=1, voice_id=1, time=0",
            field_path="description", category="GuildHouse", decoded_jp="主さま、朝ですよ", unit_id=100101,
        )
        sha_ai = _add_entry(
            store, entry_id="ai1", table="room_unit_comments",
            record_key="unit_id=100101, trigger=2, voice_id=2, time=0",
            field_path="description", category="GuildHouse", decoded_jp="新しい台詞", unit_id=100101,
        )
        # Pure non-Global section: unit_data.comment
        sha_u = _add_entry(
            store, entry_id="u1", table="unit_data", record_key="unit_id=100101",
            field_path="comment", category="Character", decoded_jp="キャラ紹介", unit_id=100101,
        )
        store.upsert_translation(
            entry_id="g1", source_sha256=sha_g, en_text="Good morning, My Lord!",
            status="REVIEWED", origin=GLOBAL_MASTERDB_ORIGIN,
            origin_ref="global_master.db_20230330:room_unit_comments:unit_id=100101:description", commit=True,
        )
        store.upsert_translation(
            entry_id="ai1", source_sha256=sha_ai, en_text="New AI line",
            status="REVIEWED", origin="worker_agent", origin_ref="wp1", commit=True,
        )
        store.upsert_translation(
            entry_id="u1", source_sha256=sha_u, en_text="Pure AI description",
            status="REVIEWED", origin="worker_agent", origin_ref="wp1", commit=True,
        )

        # Export --apply
        exp = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=tl_text,
            staging_dir=staging_dir, archive_dir=archive_dir,
            apply_to_tl=True, min_status="REVIEWED", skip_unmanaged_scan=True,
        )
        assert exp.applied and exp.entries_exported == 3

        unit_file = tl_text / "0_MasterDB" / "Units" / "Hiyori_100101.txt"
        content = unit_file.read_text(encoding="utf-8")
        lines = content.splitlines()

        # Zero forbidden attribution tags & zero inline // comments
        assert "// (mimi)" not in content
        assert "// (human)" not in content
        assert "// (glossary_v3)" not in content
        for ln in lines:
            if not ln.lstrip().startswith("//"):
                assert " // " not in ln

        # Pure non-Global section has NO Global comment before its entry
        idx_u_hdr = lines.index("// --- unit_data.comment ---")
        idx_u_ent = lines.index("キャラ紹介=Pure AI description")
        assert idx_u_ent == idx_u_hdr + 1

        # Mixed section emits non-Global entry BEFORE // (global_master.db_20230330)
        idx_ai = lines.index("新しい台詞=New AI line")
        idx_gtag = lines.index("// (global_master.db_20230330)")
        idx_g = lines.index("主さま、朝ですよ=Good morning, My Lord!")
        assert idx_ai < idx_gtag < idx_g

        # Kevga simulator parses cleanly
        sim = simulate_xuat_load(tl_text)
        assert len(sim.exact_map) == 3

        # Cold-reset bootstrap restores Global line with origin='global_masterdb' even with warning wording!
        store2_path = tmp_path / "data" / "mimi_cold.db"
        store2 = WorkspaceStore(store2_path)
        try:
            with store2.transaction() as conn:
                conn.execute(
                    "INSERT INTO snapshots(provider, game_version, db_path, db_sha256, provenance_json, entry_count, created_at) "
                    "VALUES ('kyouka_derived', '1.0', 'derived.db', 'abc', ?, 0, '2026-01-01T00:00:00Z')",
                    (json.dumps({"glossary": {"profile": "v2"}}),),
                )
            _add_entry(
                store2, entry_id="g1", table="room_unit_comments",
                record_key="unit_id=100101, trigger=1, voice_id=1, time=0",
                field_path="description", category="GuildHouse", decoded_jp="主さま、朝ですよ", unit_id=100101,
            )
            _add_entry(
                store2, entry_id="ai1", table="room_unit_comments",
                record_key="unit_id=100101, trigger=2, voice_id=2, time=0",
                field_path="description", category="GuildHouse", decoded_jp="新しい台詞", unit_id=100101,
            )
            _add_entry(
                store2, entry_id="u1", table="unit_data", record_key="unit_id=100101",
                field_path="comment", category="Character", decoded_jp="キャラ紹介", unit_id=100101,
            )
            cfg = load_config(
                overrides={
                    "priconne_tl_root": str(tl_root),
                    "workspace_db_path": str(store2_path),
                    "archive_dir": str(archive_dir),
                }
            )
            bcounts = bootstrap_from_managed_tree(
                cfg=cfg, store=store2, glossary=glossary,
                skill_state={"groups": {}}, bootstrap_ordinary=True, bootstrap_skills=False,
            )
            assert bcounts["ordinary_restored"] == 3
            g1_row = store2.conn.execute("SELECT origin, origin_ref, status FROM translations WHERE entry_id='g1'").fetchone()
            assert g1_row["origin"] == GLOBAL_MASTERDB_ORIGIN
            assert g1_row["origin_ref"].startswith("global_master.db_20230330:bootstrap:")
            assert g1_row["status"] == "REVIEWED"
            ai1_row = store2.conn.execute("SELECT origin FROM translations WHERE entry_id='ai1'").fetchone()
            assert ai1_row["origin"] == "mimi_managed_bootstrap"
        finally:
            store2.close()

        # sync-edits round-trip: edit AI line, leave Global line untouched
        index_priconnere_tl(store=store, tl_text_dir=tl_text)
        unit_file.write_text(
            content.replace("New AI line", "Human edited line"),
            encoding="utf-8",
        )
        sres = sync_manual_edits(store=store, tl_text_dir=tl_text, glossary=glossary, archive_dir=archive_dir)
        assert sres["files_synced"] == 1
        assert sres["entries_updated"] == 1
        assert store.conn.execute("SELECT origin, status FROM translations WHERE entry_id='g1'").fetchone()["origin"] == GLOBAL_MASTERDB_ORIGIN
        assert store.conn.execute("SELECT origin, status FROM translations WHERE entry_id='ai1'").fetchone()["origin"] == "human"

        # Undo rolls back cleanly (re-run with force=True after manual edit on disk, or restore original first)
        u_res = undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive_dir, force=True)
        assert u_res["run_id"] == exp.run_id
    finally:
        store.close()


def test_cli_validate_preserves_global_fallback_and_flags_tech_error(tmp_path: Path) -> None:
    store, tl_root, _tl_text, archive_dir, staging_dir = _setup_workspace(tmp_path)
    glossary_path = tmp_path / "glossary.json"
    glossary_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "terms": [
                    {
                        "jp": "主さま",
                        "en": "Aruji-sama",
                        "avoid": ["My Lord"],
                        "enforce": "warning",
                        "category": "nickname",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    try:
        sha_g = _add_entry(
            store, entry_id="g_ok", table="unit_comments", record_key="id=1",
            field_path="description", category="HomeScreen", decoded_jp="主さま！", unit_id=100101,
        )
        store.upsert_translation(
            entry_id="g_ok", source_sha256=sha_g, en_text="My Lord!",
            status="REVIEWED", origin=GLOBAL_MASTERDB_ORIGIN,
            origin_ref="global_master.db_20230330:unit_comments:id=1:description", commit=True,
        )
        sha_bad = _add_entry(
            store, entry_id="g_bad", table="unit_comments", record_key="id=2",
            field_path="description", category="HomeScreen", decoded_jp="攻撃{0}", unit_id=100101,
            placeholders=["{0}"],
        )
        store.upsert_translation(
            entry_id="g_bad", source_sha256=sha_bad, en_text="Attack without placeholder",
            status="REVIEWED", origin=GLOBAL_MASTERDB_ORIGIN,
            origin_ref="global_master.db_20230330:unit_comments:id=2:description", commit=True,
        )
    finally:
        store.close()

    rc = mimi_cli.main(
        [
            "--tl-root", str(tl_root),
            "--glossary-path", str(glossary_path),
            "--glossary-profile", "v2",
            "--workspace-db", str(tmp_path / "data" / "mimi.db"),
            "validate", "--status", "REVIEWED",
        ]
    )
    assert rc == 5  # g_bad flagged

    with WorkspaceStore(tmp_path / "data" / "mimi.db") as st:
        r_ok = st.conn.execute("SELECT status, validation_json FROM translations WHERE entry_id='g_ok'").fetchone()
        assert r_ok["status"] == "REVIEWED"
        assert "warning_review" not in r_ok["validation_json"]
        r_bad = st.conn.execute("SELECT status, validation_json FROM translations WHERE entry_id='g_bad'").fetchone()
        assert r_bad["status"] == "FLAGGED"
        assert "PLACEHOLDER_MISMATCH" in r_bad["validation_json"]
