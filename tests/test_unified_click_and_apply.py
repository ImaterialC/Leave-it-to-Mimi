"""Focused offline tests for the Unified Click-and-Apply architecture (Rev 2)."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mimi.db.store import WorkspaceStore, compute_ordinary_mimi_delta, utc_now_iso
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.ops import agent_job, protocol
from mimi.progress import ProgressBar, ProgressReporter
from mimi.skill.compiler import (
    build_skill_prompt_text,
    compile_skill_en_to_rules,
    dotnet_replacement_to_en,
    en_to_dotnet_replacement,
)
from mimi.skill.metadata import extract_skill_group_metadata
from mimi.skill.state import (
    STATE_SCHEMA_VERSION,
    bootstrap_from_managed_tree,
    save_skill_state,
)
from mimi.skill.workflow import (
    build_skill_workpacks,
    commit_skill_answers,
    compile_group_en_from_state_record,
)
from mimi.workpack.materialize import materialize_v3_reserved_names
from mimi.xuat.archiver import undo_run
from mimi.xuat.codec import format_mimi_header
from mimi.xuat.exporter import export_translations


def _make_fake_skill_state_group(
    *,
    group_id: str = "sk_001122334455",
    owner_units: list[int] | None = None,
    jp_popup: str = "敵に{0}の物理ダメージ。",
    sha: str | None = None,
    status: str = "PENDING",
    en_text: str = "",
    compiled_rules: list[str] | None = None,
) -> dict[str, Any]:
    owners = owner_units if owner_units is not None else [100101]
    content_sha = sha or ("a" * 64)
    # Single {0} placeholder at index 2..5
    prefix, suffix = jp_popup.split("{0}", 1)
    from mimi.skill.compiler import Shape

    layout = Shape((prefix, suffix), (1,), (1,))
    return {
        "group_id": group_id,
        "initial_lookup_template": jp_popup,
        "initial_lookup_sha256": hashlib.sha256(jp_popup.encode("utf-8")).hexdigest(),
        "retry_lookup_template": "",
        "retry_lookup_sha256": "",
        "retry_excluded": False,
        "group_content_sha256": content_sha,
        "owner_units": owners,
        "unit_names": {str(u): f"Unit{u}" for u in owners},
        "skill_ids": [owners[0] * 10 + 1],
        "popup_ids": [f"u{owners[0]}:main_skill_1:s{owners[0] * 10 + 1}:default"],
        "primary_unit_id": owners[0],
        "slot_name": "main_skill_1",
        "skill_name_jp": "テストスキル",
        "skill_desc_jp": "敵にダメージを与える。",
        "jp_popup": f"{prefix}{{1}}{suffix}",
        "placeholders": ["{1}"],
        "capture_count": 1,
        "cast_time": 1.0,
        "actions": [{"slot": 1, "type": 1, "jp": f"{prefix}{{1}}{suffix}"}],
        "omitted_disputed": [],
        "compile_patterns": [
            {
                "form": "initial",
                "pattern": layout.pattern(),
                "literals": list(layout.literals),
                "groups": list(layout.groups),
            }
        ],
        "status": status,
        "en_text": en_text,
        "prior_en": "",
        "compiled_rules": compiled_rules or [],
        "origin": "worker_agent" if status == "VERIFIED" else "",
        "truth_version": "10071810",
        "derived_db_sha256": "b" * 64,
        "hold_reason": "",
        "updated_at": utc_now_iso(),
        "removed": False,
    }


def test_progress_bar_and_stage_ascii_fallback_and_stderr_only(capsys: pytest.CaptureFixture[str]) -> None:
    class _Cp1252Stream(io.StringIO):
        encoding = "cp1252"

    buf = _Cp1252Stream()
    with ProgressBar("Sync", 4, unit="tbl", enabled=True, stream=buf, min_interval=0.0) as bar:
        bar.update(2)
        bar.update(2)
    out = buf.getvalue()
    assert "#" in out
    assert "█" not in out
    assert "Done (4/4 tbl" in out

    rep = ProgressReporter(enabled=True, stream=buf)
    with rep.stage("Check"):
        pass
    assert "[Check]... done (" in buf.getvalue()
    assert capsys.readouterr().out == ""


def test_ordinary_mimi_delta_ignores_seeded_and_unmanaged(synthetic_env) -> None:
    cfg, db_path, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        rows = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE presence_status = 'ACTIVE' AND export_mode != 'skill_action_regex' LIMIT 3"
        ).fetchall()
        assert len(rows) == 3

        # Mark 1 SEEDED, 1 REVIEWED from worker_agent, 1 DRAFT
        now = utc_now_iso()
        store.upsert_translation(
            entry_id=str(rows[0]["entry_id"]),
            source_sha256=str(rows[0]["source_sha256"]),
            en_text="Seeded line",
            status="SEEDED",
            origin="seed",
            now_iso=now,
        )
        store.upsert_translation(
            entry_id=str(rows[1]["entry_id"]),
            source_sha256=str(rows[1]["source_sha256"]),
            en_text="Mimi done line",
            status="REVIEWED",
            origin="worker_agent",
            now_iso=now,
        )
        store.upsert_translation(
            entry_id=str(rows[2]["entry_id"]),
            source_sha256=str(rows[2]["source_sha256"]),
            en_text="Draft line",
            status="DRAFT",
            origin="worker_agent",
            now_iso=now,
        )
        store.conn.commit()

        delta = compute_ordinary_mimi_delta(store.conn, is_v3=False)
        assert delta["done_by_mimi"] == 1
        assert delta["seeded_ignored"] == 1
        assert delta["drafts"] == 1
        assert delta["pending"] == delta["total_ordinary"] - 1


def test_materialize_v3_reserved_names_defers_manual_review_siblings(synthetic_env) -> None:
    cfg, db_path, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        ext = extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        rows = store.conn.execute(
            "SELECT entry_id, key_collapsed_sha FROM entries WHERE presence_status = 'ACTIVE' LIMIT 2"
        ).fetchall()
        clean_eid = str(rows[0]["entry_id"])
        rev_eid = str(rows[1]["entry_id"])
        with store.transaction() as conn:
            conn.execute(
                "UPDATE entries SET context_json = ? WHERE entry_id = ?",
                (
                    json.dumps(
                        {
                            "glossary_v3_name": {
                                "deterministic_name_field": True,
                                "reserved_from_llm_workpack": True,
                                "requires_manual_review": False,
                                "resolved": True,
                                "candidate_en": "Pecorine",
                                "review_discrepancies": [],
                            }
                        }
                    ),
                    clean_eid,
                ),
            )
            conn.execute(
                "UPDATE entries SET context_json = ? WHERE entry_id = ?",
                (
                    json.dumps(
                        {
                            "glossary_v3_name": {
                                "deterministic_name_field": True,
                                "reserved_from_llm_workpack": False,
                                "requires_manual_review": True,
                                "resolved": False,
                                "candidate_en": None,
                                "review_discrepancies": [],
                            }
                        }
                    ),
                    rev_eid,
                ),
            )
        mat = materialize_v3_reserved_names(store, snapshot_id=ext.snapshot_id)
        assert mat.materialized == 1
        assert mat.deferred_manual_review_keys == 1
        row = store.conn.execute(
            "SELECT status, origin, en_text FROM translations WHERE entry_id = ?",
            (clean_eid,),
        ).fetchone()
        assert row["status"] == "REVIEWED"
        assert row["origin"] == "glossary_v3_deterministic"
        assert row["en_text"] == "Pecorine"


def test_skill_metadata_and_flat_compiler_round_trip() -> None:
    # Shared group with conflicting cast_time must omit cast_time and record it as disputed
    m1 = {
        "skill_cast_time": 1.0,
        "occurrences": [
            {
                "slot_index": 1,
                "action_id": 10,
                "depend_action_id": 0,
                "visibility": "VISIBLE",
                "action_params": {"action_type": 10, "action_value_4": 12.0, "action_value_1": 100.0},
            }
        ],
    }
    m2 = {
        "skill_cast_time": 1.5,
        "occurrences": [
            {
                "slot_index": 1,
                "action_id": 11,
                "depend_action_id": 0,
                "visibility": "VISIBLE",
                "action_params": {"action_type": 10, "action_value_4": 12.0, "action_value_1": 200.0},
            }
        ],
    }
    facts = extract_skill_group_metadata([m1, m2])
    assert facts["cast_time"] is None
    assert "cast_time" in facts["omitted_disputed"]
    assert facts["actions"][0]["duration"] == 12

    # Flat placeholder validation & dollar escaping round-trip
    rep = en_to_dotnet_replacement("Price: $ USD, deals {1} dmg ({1}0 max)", 1)
    assert rep == "Price: $$ USD, deals $1 dmg (${1}0 max)"
    assert dotnet_replacement_to_en(rep) == "Price: $ USD, deals {1} dmg ({1}0 max)"

    with pytest.raises(ValueError, match="raw \\$1"):
        en_to_dotnet_replacement("Deals $1 dmg", 1)
    with pytest.raises(ValueError, match="Missing dynamic"):
        en_to_dotnet_replacement("Deals dmg", 2)
    with pytest.raises(ValueError, match="Japanese characters"):
        en_to_dotnet_replacement("Deals {1} ダメージ", 1)

    popup = {
        "initial_lookup_template": "敵に{0}ダメージ",
        "retry_lookup_template": "敵に{0}ダメージ",
        "retry_excluded": False,
        "captures": [
            {
                "capture_index": 1,
                "occurrence_id": "u1:s1:slot1",
                "slot_index": 1,
                "placeholder_key": "0",
                "supported": True,
                "is_backref": False,
                "initial_span": [2, 5],
                "retry_span": [2, 5],
            }
        ],
    }
    prompt_jp, phs = build_skill_prompt_text(popup)
    assert prompt_jp == "敵に{1}ダメージ"
    assert phs == ["{1}"]
    compiled = compile_skill_en_to_rules(popup, "Deal {1} damage.", group_id="sk_test")
    assert compiled["capture_count"] == 1
    assert len(compiled["compiled_rules"]) == 1
    assert all(c["python_ok"] for c in compiled["cases"])


def test_combined_export_character_filter_skip_unmanaged_and_undo(synthetic_env, tmp_path: Path) -> None:
    cfg, db_path, tl_root = synthetic_env
    # Place an unmanaged manual file that must NEVER be touched
    unmanaged = cfg.tl_text_dir / "Character" / "ManualUntouched.txt"
    unmanaged.parent.mkdir(parents=True, exist_ok=True)
    unmanaged.write_text("手動=Manual\n", encoding="utf-8")

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        # Pick one playable unit from units table for a skill-only file test
        unit_row = store.conn.execute("SELECT unit_id, file_stem FROM units ORDER BY unit_id LIMIT 1").fetchone()
        uid = int(unit_row["unit_id"])
        stem = str(unit_row["file_stem"])

        # Prepare one single-unit skill and one shared skill
        g_single = _make_fake_skill_state_group(group_id="sk_aaaaaaaaaaaa", owner_units=[uid], jp_popup="単体{0}ダメージ")
        c_single = compile_group_en_from_state_record(g_single, "►Deal {1} single damage.")
        g_single.update(status="VERIFIED", en_text="►Deal {1} single damage.", compiled_rules=c_single["compiled_rules"], origin="worker_agent")

        g_shared = _make_fake_skill_state_group(group_id="sk_bbbbbbbbbbbb", owner_units=[uid, uid + 1], jp_popup="全体{0}ダメージ")
        c_shared = compile_group_en_from_state_record(g_shared, "►Deal {1} shared damage.")
        g_shared.update(status="VERIFIED", en_text="►Deal {1} shared damage.", compiled_rules=c_shared["compiled_rules"], origin="worker_agent")

        sk_path = tmp_path / "state.json"
        save_skill_state(
            sk_path,
            {
                "schema_version": STATE_SCHEMA_VERSION,
                "last_synced_db_sha256": "b" * 64,
                "truth_version": "10071810",
                "summary": {"unique_groups": 2, "done_by_mimi": 2, "pending": 0, "stale": 0, "held": 0},
                "groups": {g_single["group_id"]: g_single, g_shared["group_id"]: g_shared},
            },
        )

        # Export combined 0_MasterDB/ with skip_unmanaged_scan=True
        exp = export_translations(
            store=store,
            tl_root=cfg.priconne_tl_root,
            tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            pattern_rules_path=cfg.pattern_rules_path,
            min_status="REVIEWED",
            apply_to_tl=True,
            retire_duplicates="none",
            skill_state_path=sk_path,
            skip_unmanaged_scan=True,
        )
        assert exp.applied is True
        unit_file = cfg.tl_text_dir / "0_MasterDB" / "Units" / f"{stem}.txt"
        shared_file = cfg.tl_text_dir / "0_MasterDB" / "Z_Shared.txt"
        assert unit_file.is_file()
        assert shared_file.is_file()
        assert f"// mimi:sk=sk_aaaaaaaaaaaa:{'a' * 16}" in unit_file.read_text(encoding="utf-8")
        assert f"// mimi:sk=sk_bbbbbbbbbbbb:{'a' * 16}" in shared_file.read_text(encoding="utf-8")
        assert unmanaged.read_text(encoding="utf-8") == "手動=Manual\n"

        # Undo restores cleanly
        undo_run(store=store, tl_text_dir=cfg.tl_text_dir, run_id=None, archive_dir=cfg.archive_dir)
        assert not unit_file.exists()
        assert not shared_file.exists()


def test_cold_reset_bootstrap_from_0_masterdb_only(synthetic_env, tmp_path: Path) -> None:
    cfg, db_path, tl_root = synthetic_env
    # Unmanaged file outside 0_MasterDB/ must be ignored completely
    unmanaged = cfg.tl_text_dir / "Other.txt"
    unmanaged.parent.mkdir(parents=True, exist_ok=True)
    unmanaged.write_text("外部キー=External EN\n", encoding="utf-8")

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        entry_row = store.conn.execute(
            "SELECT entry_id, decoded_jp FROM entries WHERE presence_status = 'ACTIVE' AND export_mode = 'literal' AND placeholders_json = '[]' AND tags_json = '[]' LIMIT 1"
        ).fetchone()
        jp_text = str(entry_row["decoded_jp"]).replace("\n", "\\n")

        g_match = _make_fake_skill_state_group(group_id="sk_111111111111", owner_units=[100101], jp_popup="一致{0}ダメージ", sha="1" * 64)
        g_stale = _make_fake_skill_state_group(group_id="sk_222222222222", owner_units=[100101], jp_popup="古い{0}ダメージ", sha="2" * 64)
        r_match = compile_group_en_from_state_record(g_match, "►Matched {1}.")["compiled_rules"][0]
        r_stale = compile_group_en_from_state_record(g_stale, "►Old {1}.")["compiled_rules"][0]

        managed_file = cfg.tl_text_dir / "0_MasterDB" / "Units" / "TestUnit.txt"
        managed_file.parent.mkdir(parents=True, exist_ok=True)
        managed_file.write_text(
            "\n".join(
                [
                    format_mimi_header(category="Units", tables=["unit_data", "skill_effects"], unit_id=100101),
                    f"{jp_text}=Restored Hello",
                    "// --- Skill Effects (Whole-Popup Regex) ---",
                    f"// mimi:sk=sk_111111111111:{'1' * 16}",
                    r_match,
                    f"// mimi:sk=sk_222222222222:{'9' * 16}",
                    r_stale,
                    "",
                ]
            ),
            encoding="utf-8",
        )

        sk_state: dict[str, Any] = {
            "schema_version": STATE_SCHEMA_VERSION,
            "last_synced_db_sha256": "b" * 64,
            "truth_version": "10071810",
            "summary": {"unique_groups": 2, "done_by_mimi": 0, "pending": 2, "stale": 0, "held": 0},
            "groups": {g_match["group_id"]: g_match, g_stale["group_id"]: g_stale},
        }
        counts = bootstrap_from_managed_tree(
            cfg=cfg,
            store=store,
            glossary=glossary,
            skill_state=sk_state,
            bootstrap_ordinary=True,
            bootstrap_skills=True,
        )
        assert counts["ordinary_restored"] >= 1
        assert counts["skills_verified"] == 1
        assert counts["skills_stale"] == 1
        assert sk_state["groups"]["sk_111111111111"]["status"] == "VERIFIED"
        assert sk_state["groups"]["sk_222222222222"]["status"] == "STALE"
        assert sk_state["groups"]["sk_222222222222"]["prior_en"] == "►Old {1}."


def test_job_hygiene_and_skill_next_pack_strips_compile_meta(tmp_path: Path) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    (job_dir / "worker.py").write_bytes(Path(protocol.__file__).read_bytes())
    (job_dir / "_out.json").write_text("[]", encoding="utf-8")
    protocol.check_job_hygiene(job_dir)  # Allowed

    stray = job_dir / "auto_loop.py"
    stray.write_text("print('bad')", encoding="utf-8")
    with pytest.raises(ValueError, match="Forbidden script file"):
        protocol.check_job_hygiene(job_dir)
    stray.unlink()

    # Build a skill pack and verify next-pack strips compile_meta from stdout
    g = _make_fake_skill_state_group(group_id="sk_abcdef012345", owner_units=[100101], jp_popup="攻撃{0}ダメージ")
    sk_state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "last_synced_db_sha256": "b" * 64,
        "groups": {g["group_id"]: g},
    }
    specs, raw_packets = build_skill_workpacks(sk_state, glossary=None)
    assert len(specs) == 1
    wp_id = specs[0]["workpack_id"]
    raw_pkt = raw_packets[wp_id]
    decoded_pkt = json.loads(raw_pkt.decode("utf-8"))
    assert "compile_meta" in decoded_pkt

    rules_bytes = protocol.SKILL_AGENT_RULES.encode("utf-8")
    assignment = {
        "version": protocol.VERSION,
        "run_id": "test_run",
        "worker_id": "w01",
        "assignment_id": "a1",
        "profile": "v2",
        "rules_path": "README_WORKER.md",
        "rules_sha256": protocol.digest(rules_bytes),
        "return": {"version": protocol.VERSION, "run_id": "test_run", "worker_id": "w01", "assignment_id": "a1"},
        "packs": [{k: v for k, v in specs[0].items() if k not in {"target_ids", "linked_sha256"}}],
    }
    (job_dir / "ASSIGNMENT.json").write_bytes(protocol.encode(assignment))
    (job_dir / "README_WORKER.md").write_bytes(rules_bytes)
    (job_dir / "packs").mkdir()
    (job_dir / specs[0]["input_path"]).write_bytes(raw_pkt)

    proc = subprocess.run(
        [sys.executable, str(job_dir / "worker.py"), "next-pack"],
        cwd=str(job_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["pack_type"] == "skill_effects"
    assert "compile_meta" not in out
    assert out["entries"][0]["id"] == "sk_abcdef012345"

    # Prompt fence check
    p_text = agent_job.prompt("test_run", "w01", job_dir=job_dir, pack_types=["skill_effects"])
    assert "MODE: TRANSLATION ONLY" in p_text
    assert '{"batch":"<8-hex>","t":{"1":"<English>",...},"hold":{"2":"<short reason>"}}' in p_text
    assert "--dispatch-id test_run" in p_text


def test_commit_skill_answers_and_glossary_avoid_self_audit(tmp_path: Path) -> None:
    # Check hard avoid term enforcement in protocol.check_answer
    entry = {"entry_id": "e1", "jp": "キャル", "placeholders": [], "tags": []}
    glossary = [{"jp": "キャル", "en": "Kyaru", "avoid": ["Karyl"], "enforce": True}]
    with pytest.raises(ValueError, match="Avoid term 'Karyl'"):
        protocol.check_answer(entry, "Karyl is here", protected=True, glossary=glossary)
    protocol.check_answer(entry, "Kyaru is here", protected=True, glossary=glossary)

    # Commit valid + invalid skill answers with partial recovery
    g_ok = _make_fake_skill_state_group(group_id="sk_000000000001", owner_units=[100101], jp_popup="回復{0}HP")
    g_bad = _make_fake_skill_state_group(group_id="sk_000000000002", owner_units=[100102], jp_popup="防御{0}UP")
    st_path = tmp_path / "state.json"
    sk_state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "last_synced_db_sha256": "b" * 64,
        "summary": {"unique_groups": 2, "done_by_mimi": 0, "pending": 2, "stale": 0, "held": 0},
        "groups": {g_ok["group_id"]: g_ok, g_bad["group_id"]: g_bad},
    }
    res = commit_skill_answers(
        state_path=st_path,
        skill_state=sk_state,
        answers={
            "sk_000000000001": "►Restore {1} HP.",
            "sk_000000000002": "►Increase defense.",  # missing {1}
        },
        holds={},
        origin="worker_agent",
    )
    assert res["verified"] == ["sk_000000000001"]
    assert "sk_000000000002" in res["errors"]
    assert sk_state["groups"]["sk_000000000001"]["status"] == "VERIFIED"
    assert sk_state["groups"]["sk_000000000002"]["status"] == "PENDING"
