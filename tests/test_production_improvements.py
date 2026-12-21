"""Lean regression tests for the 4 production improvements."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from mimi.config import (
    NewlineStripConfig,
    collapse_rhs_newlines,
    load_config,
    strip_lhs_newlines,
)
from mimi.db.store import (
    ProtectedTranslationError,
    WorkspaceStore,
    compute_ordinary_mimi_delta,
)
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.ops import manifest, protocol
from mimi.skill.metadata import extract_skill_group_metadata
from mimi.skill.state import (
    STATE_SCHEMA_VERSION,
    bootstrap_from_managed_tree,
    save_skill_state,
    sync_skill_state,
)
from mimi.workpack.binding import is_protected_translation
from mimi.workpack.importer import import_responses
from mimi.workpack.splitter import split_workpacks
from mimi.workpack.validator import validate_translation
from mimi.xuat.codec import format_mimi_header
from mimi.xuat.exporter import build_export_plans, export_translations
from mimi.xuat.patterns import SKILL_NUMBER_CAPTURE


def test_newline_strip_config_helpers_and_exporters(synthetic_env) -> None:
    cfg, db_path, tl_root = synthetic_env
    assert cfg.newline_strip.enabled is True
    assert cfg.newline_strip.lhs_fields == ()
    assert cfg.newline_strip.rhs_fields == ("unit_data.comment", "room_unit_comments.description")

    assert collapse_rhs_newlines("Line 1 \n  Line 2\r\n\r\nLine 3") == "Line 1 Line 2 Line 3"
    assert strip_lhs_newlines("行1\n行2\r\n行3") == "行1行2行3"

    # Toggle off via overrides
    off_cfg = load_config(
        project_root=cfg.project_root,
        overrides={"newline_strip": {"enabled": False}},
    )
    assert off_cfg.newline_strip.should_strip_rhs("unit_data", "comment") is False

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        # Translate unit_data.comment with embedded newlines
        row = store.conn.execute(
            "SELECT entry_id, source_sha256, decoded_jp FROM entries "
            "WHERE source_table='unit_data' AND field_path='comment' AND presence_status='ACTIVE' LIMIT 1"
        ).fetchone()
        assert row is not None
        store.upsert_translation(
            entry_id=str(row["entry_id"]),
            source_sha256=str(row["source_sha256"]),
            en_text="First line\nSecond line\nThird line",
            status="REVIEWED",
            origin="worker_agent",
            commit=True,
        )

        # Enabled: RHS collapsed to single spaces
        plans_on, _, _, _ = build_export_plans(
            store=store,
            min_status="REVIEWED",
            newline_strip=cfg.newline_strip,
        )
        combined_on = "\n".join(p.content for p in plans_on)
        assert "=First line Second line Third line" in combined_on

        # Disabled: RHS preserves \n
        plans_off, _, _, _ = build_export_plans(
            store=store,
            min_status="REVIEWED",
            newline_strip=NewlineStripConfig(enabled=False),
        )
        combined_off = "\n".join(p.content for p in plans_off)
        assert r"=First line\nSecond line\nThird line" in combined_off

        # Gate 6 exempts rhs_fields from LONG_SINGLE_LINE / LINE_TOO_LONG / TOO_MANY_LINES
        long_entry = {
            "entry_id": "e_rhs",
            "source_table": "room_unit_comments",
            "field_path": "description",
            "category": "GuildHouse",
            "decoded_jp": "行1\n行2",
            "source_sha256": "abc",
            "placeholders_json": "[]",
            "tags_json": "[]",
        }
        res_exempt = validate_translation(
            entry=long_entry,
            en_text="A" * 70 + "\nB\nC\nD",
            glossary=glossary,
            val_config=cfg.validation,
            newline_strip=cfg.newline_strip,
        )
        assert res_exempt.ok is True
        assert not ({w.code for w in res_exempt.warnings} & {"TOO_MANY_LINES", "LINE_TOO_LONG"})

        # worker.py protocol.check_answer also exempts rhs_fields
        pkt_entry = {
            "entry_id": "e_rhs",
            "source_table": "unit_data",
            "field_path": "comment",
            "strip_rhs_newlines": True,
            "jp": "単一行テスト",
            "placeholders": [],
            "tags": [],
        }
        protocol.check_answer(pkt_entry, "Line A\nLine B", protected=True, adaptive_newlines=True)
        non_exempt = {**pkt_entry, "field_path": "other", "strip_rhs_newlines": False}
        with pytest.raises(ValueError, match="Line break not allowed"):
            protocol.check_answer(non_exempt, "Line A\nLine B", protected=True, adaptive_newlines=True)


def test_lhs_strip_dedup_and_bootstrap_lookup(synthetic_env) -> None:
    cfg, db_path, tl_root = synthetic_env
    cfg.newline_strip = NewlineStripConfig(
        enabled=True,
        lhs_fields=("unit_data.comment",),
        rhs_fields=("unit_data.comment",),
    )
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        row = store.conn.execute(
            "SELECT entry_id, source_sha256, decoded_jp, primary_unit_id FROM entries "
            "WHERE source_table='unit_data' AND field_path='comment' AND presence_status='ACTIVE' LIMIT 1"
        ).fetchone()
        assert row is not None
        eid = str(row["entry_id"])
        # Inject \n\n into decoded_jp to verify LHS stripping (single \n already collapses in 4-form)
        new_jp = "前半テキスト\n\n後半テキスト"
        store.conn.execute("UPDATE entries SET decoded_jp = ? WHERE entry_id = ?", (new_jp, eid))
        store.conn.commit()

        # Bootstrap from a 0_MasterDB file written with LHS-stripped key
        managed_file = cfg.tl_text_dir / "0_MasterDB" / "Units" / "StripUnit.txt"
        managed_file.parent.mkdir(parents=True, exist_ok=True)
        managed_file.write_text(
            "\n".join(
                [
                    format_mimi_header(category="Units", tables=["unit_data"], unit_id=int(row["primary_unit_id"])),
                    "前半テキスト後半テキスト=Restored stripped LHS",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        counts = bootstrap_from_managed_tree(
            cfg=cfg,
            store=store,
            glossary=glossary,
            skill_state={"groups": {}, "summary": {}},
            bootstrap_ordinary=True,
            bootstrap_skills=False,
        )
        assert counts["ordinary_restored"] >= 1
        tl = store.conn.execute("SELECT en_text, status FROM translations WHERE entry_id = ?", (eid,)).fetchone()
        assert tl["en_text"] == "Restored stripped LHS"
        assert tl["status"] == "REVIEWED"

        # Export emits LHS without newline
        plans, _, _, _ = build_export_plans(
            store=store,
            min_status="REVIEWED",
            newline_strip=cfg.newline_strip,
        )
        combined = "\n".join(p.content for p in plans)
        assert "前半テキスト後半テキスト=Restored stripped LHS" in combined


def test_include_skill_action_literals_switch(synthetic_env) -> None:
    cfg, db_path, tl_root = synthetic_env
    assert cfg.include_skill_action_literals is False

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        sa_lit = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries "
            "WHERE source_table='skill_action' AND field_path='description' "
            "AND export_mode='literal' AND presence_status='ACTIVE' LIMIT 1"
        ).fetchone()
        assert sa_lit is not None
        store.upsert_translation(
            entry_id=str(sa_lit["entry_id"]),
            source_sha256=str(sa_lit["source_sha256"]),
            en_text="Slightly boosts all allies ATK.",
            status="REVIEWED",
            origin="worker_agent",
            commit=True,
        )

        # Delta excludes standalone skill_action literal by default
        d_false = compute_ordinary_mimi_delta(store.conn, include_skill_action_literals=False)
        d_true = compute_ordinary_mimi_delta(store.conn, include_skill_action_literals=True)
        assert d_true["total_ordinary"] == d_false["total_ordinary"] + 1
        assert d_true["done_by_mimi"] == d_false["done_by_mimi"] + 1

        # Export with False omits both entry and section header
        exp_false = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            min_status="REVIEWED",
            stage=True,
            include_skill_action_literals=False,
        )
        assert exp_false.staged is True
        staged_text_false = "\n".join(
            p.read_text(encoding="utf-8") for p in (cfg.staging_dir / "0_MasterDB").rglob("*.txt")
        )
        assert "skill_action.description" not in staged_text_false
        assert "Slightly boosts all allies ATK." not in staged_text_false

        # Export with True restores it
        plans_true, _, _, _ = build_export_plans(
            store=store,
            min_status="REVIEWED",
            include_skill_action_literals=True,
        )
        combined_true = "\n".join(p.content for p in plans_true)
        assert "// --- skill_action.description ---" in combined_true
        assert "Slightly boosts all allies ATK." in combined_true

        # Splitter respects the switch too
        sp_false = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Skills"],
            include_skill_action_literals=False,
        )
        sp_true = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Skills"],
            include_skill_action_literals=True,
        )
        # Entry is already REVIEWED so reset to UNTRANSLATED to verify splitter inclusion
        store.conn.execute("DELETE FROM translations WHERE entry_id = ?", (str(sa_lit["entry_id"]),))
        store.conn.commit()
        sp_false = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Skills"],
            include_skill_action_literals=False,
        )
        sp_true = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Skills"],
            include_skill_action_literals=True,
        )
        assert sp_true.entries_packed == sp_false.entries_packed + 1


def test_drifted_human_stale_requeued_and_history_preserved(synthetic_env) -> None:
    cfg, db_path, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        items = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE category='Items' AND presence_status='ACTIVE' LIMIT 2"
        ).fetchall()
        drifted_eid, drifted_new_sha = str(items[0]["entry_id"]), str(items[0]["source_sha256"])
        prot_eid, prot_sha = str(items[1]["entry_id"]), str(items[1]["source_sha256"])

        # Seed drifted STALE human row (old sha != live sha) and non-drifted APPROVED human row
        store.upsert_translation(
            entry_id=drifted_eid,
            source_sha256="old_sha_0000000000",
            en_text="Old Human Item",
            status="STALE",
            origin="human",
            commit=True,
        )
        store.upsert_translation(
            entry_id=prot_eid,
            source_sha256=prot_sha,
            en_text="Protected Human Item",
            status="APPROVED",
            origin="human",
            commit=True,
        )

        assert is_protected_translation("STALE", "human", source_sha256="old", entry_source_sha256="new") is False
        assert is_protected_translation("APPROVED", "human", source_sha256=prot_sha, entry_source_sha256=prot_sha) is True

        # Non-drifted APPROVED/human still raises ProtectedTranslationError
        with pytest.raises(ProtectedTranslationError):
            store.upsert_translation(
                entry_id=prot_eid,
                source_sha256=prot_sha,
                en_text="Overwrite attempt",
                status="REVIEWED",
                origin="worker_agent",
                commit=True,
            )

        # Drifted STALE human row enters split_workpacks and surfaces repair hint in project_packet
        sp = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
            statuses=["STALE"],
        )
        assert sp.entries_packed == 1
        wp_id = sp.workpack_ids[0]
        wp_doc = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp_id}.workpack.json").read_text(encoding="utf-8")
        )
        assert wp_doc["entries"][0]["entry_id"] == drifted_eid
        assert wp_doc["entries"][0]["prior_en"] == "Old Human Item"

        linked = {
            drifted_eid: [
                {"entry_id": drifted_eid, "prior_status": "STALE", "prior_origin": "human", "prior_en_sha256": "x"}
            ]
        }
        pkt = manifest.project_packet(wp_doc, linked, include_speaker=False)
        assert pkt["entries"][0]["repair"]["prior_english_hint"] == "Old Human Item"

        # Import new worker translation cleanly and archive old human text to translation_history
        resp_dir = cfg.workpack_dir / "responses"
        resp_dir.mkdir(parents=True, exist_ok=True)
        (resp_dir / f"{wp_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "binding_sha256": wp_doc["binding_sha256"],
                    "translations": [{"entry_id": drifted_eid, "en": "Updated Item"}],
                }
            ),
            encoding="utf-8",
        )
        imp = import_responses(
            store=store,
            responses_dir=resp_dir,
            glossary=glossary,
            val_config=cfg.validation,
            origin="worker_agent",
            promote_clean=True,
        )
        assert imp.entries_imported == 1
        assert imp.entries_flagged == 0
        live_row = store.conn.execute(
            "SELECT source_sha256, en_text, status, origin FROM translations WHERE entry_id = ?",
            (drifted_eid,),
        ).fetchone()
        assert (live_row["source_sha256"], live_row["en_text"], live_row["status"], live_row["origin"]) == (
            drifted_new_sha,
            "Updated Item",
            "REVIEWED",
            "worker_agent",
        )
        hist = store.conn.execute(
            "SELECT en_text, status, origin FROM translation_history WHERE entry_id = ?",
            (drifted_eid,),
        ).fetchall()
        assert any(h["en_text"] == "Old Human Item" and h["origin"] == "human" for h in hist)


def test_skill_revamp_prior_en_inheritance_and_polish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Decimal capture + SKILL_GUIDE formatting checks
    assert SKILL_NUMBER_CAPTURE == r"(\d+(?:\.\d+)?)"
    assert re.fullmatch(SKILL_NUMBER_CAPTURE, "42")
    assert re.fullmatch(SKILL_NUMBER_CAPTURE, "12.5")
    assert "Cast time: 1.05s.\\nIf" in protocol.SKILL_GUIDE
    for abbr in ("P.DMG", "M.DMG", "P.ATK", "M.ATK", "P.DEF", "M.DEF", "P.CRIT", "M.CRIT"):
        assert abbr in protocol.SKILL_GUIDE

    # 2. const_value hint & shared-group disagreement omission
    m1 = {
        "skill_cast_time": 1.0,
        "occurrences": [
            {
                "slot_index": 1,
                "action_id": 100,
                "visibility": "VISIBLE",
                "level_up_disp_raw": "",
                "local_tokens": ["0"],
                "action_params": {"action_type": 16, "action_value_1": 100.0, "action_value_2": 0.0},
            }
        ],
    }
    m2_same = {
        "skill_cast_time": 1.0,
        "occurrences": [
            {
                "slot_index": 1,
                "action_id": 101,
                "visibility": "VISIBLE",
                "level_up_disp_raw": "",
                "local_tokens": ["0"],
                "action_params": {"action_type": 16, "action_value_1": 100.0, "action_value_2": 0.0},
            }
        ],
    }
    m2_diff = {
        "skill_cast_time": 1.0,
        "occurrences": [
            {
                "slot_index": 1,
                "action_id": 102,
                "visibility": "VISIBLE",
                "level_up_disp_raw": "",
                "local_tokens": ["0"],
                "action_params": {"action_type": 16, "action_value_1": 200.0, "action_value_2": 0.0},
            }
        ],
    }
    assert extract_skill_group_metadata([m1, m2_same])["actions"][0]["const_value"] == "100"
    disputed = extract_skill_group_metadata([m1, m2_diff])
    assert "const_value" not in disputed["actions"][0]
    assert "slot1.const_value" in disputed["omitted_disputed"]

    # 3. sync_skill_state() revamp matching inherits prior_en and marks STALE
    import mimi.skill.state as sk_state_mod

    db_file = tmp_path / "derived.db"
    db_file.write_bytes(b"fake-db")
    out_dir = tmp_path / "skill_effects"
    out_dir.mkdir()
    state_file = out_dir / "state.json"

    old_group = {
        "group_id": "sk_0000000000aa",
        "group_content_sha256": "1" * 64,
        "owner_units": [141301],
        "unit_names": {"141301": "Daring Tact"},
        "skill_ids": [1413001],
        "popup_ids": ["u141301:union_burst:s1413001:default"],
        "primary_unit_id": 141301,
        "status": "VERIFIED",
        "en_text": "►Deals {1} P.DMG.",
        "prior_en": "",
        "compiled_rules": ['r:"^old$"=old'],
        "origin": "worker_agent",
        "removed": False,
    }
    save_skill_state(
        state_file,
        {
            "schema_version": STATE_SCHEMA_VERSION,
            "last_synced_db_sha256": "old_db_sha",
            "truth_version": "100",
            "summary": {"unique_groups": 1, "done_by_mimi": 1, "pending": 0, "stale": 0, "held": 0},
            "groups": {old_group["group_id"]: old_group},
        },
    )

    new_group = {
        "group_id": "sk_0000000000bb",
        "initial_lookup_template": "新テキスト{0}",
        "initial_lookup_sha256": "a" * 64,
        "retry_lookup_template": "",
        "retry_lookup_sha256": "",
        "retry_excluded": False,
        "group_content_sha256": "2" * 64,
        "owner_units": [141301],
        "unit_names": {"141301": "Daring Tact"},
        "skill_ids": [1413001],
        "popup_ids": ["u141301:union_burst:s1413001:default"],
        "primary_unit_id": 141301,
        "slot_name": "union_burst",
        "skill_name_jp": "",
        "skill_desc_jp": "",
        "jp_popup": "新テキスト{1}",
        "placeholders": ["{1}"],
        "capture_count": 1,
        "cast_time": 1.0,
        "actions": [],
        "omitted_disputed": [],
        "compile_patterns": [],
    }

    class _FakeProv:
        truth_version = "101"

    class _FakeInv:
        provenance = _FakeProv()
        census: dict[str, Any] = {
            "playable": {"playable_unit_count": 1, "assembly_status_counts": {"READY_FOR_1B": 1}}
        }

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    cfg = load_config(project_root=Path(__file__).resolve().parents[1])
    cfg.derived_db_path = db_file

    monkeypatch.setattr(sk_state_mod, "skill_state_path", lambda _cfg: state_file)
    monkeypatch.setattr(sk_state_mod, "open_readonly_sqlite", lambda *_a, **_k: _FakeConn())
    monkeypatch.setattr(sk_state_mod, "build_skill_inventory", lambda *_a, **_k: _FakeInv())
    monkeypatch.setattr(sk_state_mod, "_group_ready_popups", lambda _inv: [new_group])

    updated_state, changed = sync_skill_state(cfg, force=True)
    assert changed is True
    assert updated_state["groups"]["sk_0000000000aa"]["removed"] is True
    revamped = updated_state["groups"]["sk_0000000000bb"]
    assert revamped["status"] == "STALE"
    assert revamped["prior_en"] == "►Deals {1} P.DMG."
    assert revamped["en_text"] == ""
    assert revamped["compiled_rules"] == []
