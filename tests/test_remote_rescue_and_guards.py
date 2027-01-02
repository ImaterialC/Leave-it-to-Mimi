"""Regression tests for wire-echo guard, shared-key split skip, and zero-quota conflict rescue."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from mimi.config import SplitConfig, ValidationConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.extract.text_utils import sha256_text
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.ops import rescue
from mimi.workpack.splitter import split_workpacks
from mimi.workpack.validator import (
    _detect_wire_echo_leak,
    _validate_glossary_free_row,
    validate_translation,
)
from mimi.xuat.lookup_forms import compute_four_forms
from test_pr5a_bossdesc_formatter import _insert_entry, _make_glossary, _seed_snapshot, _sha


def _make_v4_glossary(tmp_path: Path) -> ActiveGlossaryV4:
    gl = _make_glossary(tmp_path)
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
        source_dir=gl.source_dir,
        active_dir=gl.active_dir,
        tree_sha256=gl.tree_sha256,
        file_sha256s=gl.file_sha256s,
        upstream_git_rev=gl.upstream_git_rev,
        rule_view_data=gl.rule_view_data,
        resolved_units=units,
    )


def test_validator_rejects_wire_echo_arrays(tmp_path: Path) -> None:
    gl = _make_v4_glossary(tmp_path)
    entry = {
        "entry_id": "e_kyaru",
        "decoded_jp": "キャル",
        "source_sha256": sha256_text("キャル"),
        "source_table": "asm_4_choice_data",
        "field_path": "choice_1",
        "category": "Minigames_Quiz",
        "placeholders_json": "[]",
        "tags_json": "[]",
    }
    assert _detect_wire_echo_leak("キャル", '["tok","Kyaru","F"]') is not None
    assert _detect_wire_echo_leak("キャル", '["rule","Natural English"]') is not None
    assert _detect_wire_echo_leak("キャル", "Kyaru") is None
    # Slice 2A: the blanket jp.startswith("[") exemption is removed; only a verbatim
    # echo inside jp exempts, so a wire array against bracketed JP still flags.
    assert _detect_wire_echo_leak("[テスト]", '["tok","x"]') is not None

    vres = validate_translation(
        entry=entry,
        en_text='["tok","Kyaru","F"]',
        glossary=gl,
        val_config=ValidationConfig(),
    )
    assert not vres.ok
    assert any(e.code == "WIRE_ECHO_LEAK" and e.gate == 4 for e in vres.errors)

    gf_errs = _validate_glossary_free_row(
        entry,
        en_text='["batch","deadbeef"]',
        expected_source_sha=entry["source_sha256"],
    )
    assert any(e.code == "WIRE_ECHO_LEAK" and e.gate == 4 for e in gf_errs)


def test_splitter_packs_untranslated_shared_key_despite_reviewed_sibling(tmp_path: Path) -> None:
    gl = _make_v4_glossary(tmp_path)
    with WorkspaceStore(tmp_path / "data" / "mimi.db") as store:
        _seed_snapshot(store, tree_sha=gl.tree_sha256)
        _insert_entry(store, "e_unit", "unit_data", "unit_name", "キャル", category="Units")
        _insert_entry(
            store,
            "e_quiz",
            "asm_4_choice_data",
            "choice_1",
            "キャル",
            category="Minigames_Quiz",
        )
        _insert_entry(store, "e_new", "item_data", "item_name", "新しいアイテム", category="Items")
        store.upsert_translation(
            entry_id="e_unit",
            source_sha256=_sha("キャル"),
            en_text="Kyaru",
            status="REVIEWED",
            origin="glossary_v4_deterministic",
            origin_ref="snapshot:1",
            allow_overwrite_protected=True,
        )
        store.conn.commit()

        res = split_workpacks(
            store=store,
            workpack_dir=tmp_path / "wp",
            glossary=gl,
            split_config=SplitConfig(),
            exclude_mimi_done=True,
            write_prompts=False,
        )
        # Plan Rev 2 Pillar 3: compatible shared-key siblings reuse the validated REVIEWED donor at 0 tokens.
        assert res.entries_packed == 1
        packed_ids = {
            r["entry_id"]
            for r in store.conn.execute("SELECT entry_id FROM workpack_items").fetchall()
        }
        assert packed_ids == {"e_new"}
        synced = store.conn.execute(
            "SELECT en_text, status, origin FROM translations WHERE entry_id = 'e_quiz'"
        ).fetchone()
        assert tuple(synced) == ("Kyaru", "REVIEWED", "shared_key_sync")


def test_run_rescue_cleans_wire_echo_aligns_conflicts_materializes_and_censuses(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("mimi.workpack.materialize._catalog", lambda snapshot, glossary: [])
    gl = _make_v4_glossary(tmp_path)
    cfg = load_config(project_root=tmp_path)
    cfg = replace(
        cfg,
        workspace_db_path=tmp_path / "data" / "mimi.db",
        reports_dir=tmp_path / "reports",
        staging_dir=tmp_path / "staging",
        archive_dir=tmp_path / "archive",
        workpack_dir=tmp_path / "workspace",
        priconne_tl_root=tmp_path / "tl",
    )
    (cfg.tl_text_dir).mkdir(parents=True, exist_ok=True)

    with WorkspaceStore(cfg.workspace_db_path) as store:
        _seed_snapshot(store, tree_sha=gl.tree_sha256)
        v4_ctx = json.dumps(
            {
                "glossary_v4_name": {
                    "candidate_en": "Kyaru",
                    "reserved_from_llm_workpack": True,
                    "requires_manual_review": False,
                }
            }
        )
        _insert_entry(store, "e_kyaru_v4", "unit_data", "unit_name", "キャル", category="Units")
        store.conn.execute(
            "UPDATE entries SET context_json = ? WHERE entry_id = 'e_kyaru_v4'",
            (v4_ctx,),
        )
        _insert_entry(
            store,
            "e_kyaru_bad",
            "asm_4_choice_data",
            "choice_1",
            "キャル",
            category="Minigames_Quiz",
        )
        _insert_entry(store, "e_guild_gl", "guild", "guild_name", "王宮騎士団", category="Profiles")
        _insert_entry(
            store,
            "e_guild_wk",
            "asm_many_answers_data",
            "choice_4",
            "王宮騎士団",
            category="Minigames_Quiz",
        )
        _insert_entry(store, "e_base", "item_data", "item_name", "プリン", category="Items")
        _insert_entry(store, "e_frag", "item_data", "item_name", "プリン（欠片）", category="Items")
        for idx in range(1, 7):
            jp = f"テスト回数{idx}回達成"
            _insert_entry(
                store,
                f"e_rep_{idx}",
                "stationary_mission_data",
                "description",
                jp,
                category="Missions",
            )
            store.conn.execute(
                "UPDATE entries SET key_collapsed_sha = ? WHERE entry_id = ?",
                (compute_four_forms(jp).trimmed_collapsed_sha, f"e_rep_{idx}"),
            )

        store.upsert_translation(
            entry_id="e_kyaru_v4",
            source_sha256=_sha("キャル"),
            en_text="Kyaru",
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="run1",
        )
        store.upsert_translation(
            entry_id="e_kyaru_bad",
            source_sha256=_sha("キャル"),
            en_text='["tok","Kyaru","F"]',
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="run1",
        )
        store.upsert_translation(
            entry_id="e_guild_gl",
            source_sha256=_sha("王宮騎士団"),
            en_text="Nightmare",
            status="REVIEWED",
            origin="global_masterdb",
            origin_ref="global_master.db_20230330",
        )
        store.upsert_translation(
            entry_id="e_guild_wk",
            source_sha256=_sha("王宮騎士団"),
            en_text="Royal Knights",
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="run1",
        )
        store.upsert_translation(
            entry_id="e_base",
            source_sha256=_sha("プリン"),
            en_text="Pudding",
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="run1",
        )
        store.conn.commit()

    res = rescue.run_rescue(cfg, apply_export=False, dry_run=False)
    assert res["backup_path"] and Path(res["backup_path"]).is_file()
    assert res["wire_echo_cleared"] == 1
    assert res["conflicts_resolved"] == 1
    assert res["unresolvable_conflicts"] == 0
    assert res["materialization"]["literals"]["materialized"] == 1
    assert res["shared_key_propagated"] == 1
    assert res["export"]["dry_run_ok"] is True
    assert res["pending_census"]["repetitive_entries_ge5"] == 6
    assert (cfg.reports_dir / "rescue_conflicts_report.md").is_file()
    assert (cfg.reports_dir / "pending_repetitive_census.md").is_file()

    with WorkspaceStore(cfg.workspace_db_path) as store:
        vals = {
            r["entry_id"]: r["en_text"]
            for r in store.conn.execute("SELECT entry_id, en_text FROM translations").fetchall()
        }
        assert vals["e_kyaru_bad"] == "Kyaru"
        assert vals["e_guild_wk"] == "Nightmare"
        assert vals["e_frag"] == "Pudding (Fragment)"
