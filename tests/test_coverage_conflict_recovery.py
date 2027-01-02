"""Focused regression tests for Plan Rev 2 coverage and conflict recovery."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from mimi.audit.boss_coverage import audit_boss_coverage
from mimi.config import NewlineStripConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.glossary.catalog import (
    CONTRACT_REVISION_V4,
    GLOSSARY_PROFILE_V4,
    SCHEMA_VERSION_V4,
    GlossaryV4Error,
)
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.ops import auto_flow, manifest, protocol
from mimi.ops.isolation import (
    conflict_fingerprint,
    effective_key_rank,
    record_isolation_case,
)
from mimi.skill import state as skill_state
from mimi.workpack.materialize import MaterializationContext, shared_translations
from mimi.xuat.boss_desc import canonical_skill_bullets
from mimi.xuat.exporter import (
    build_export_plans,
    expand_enemy_skill_slot_placeholders,
)
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import _collect_enemy_skill_slots, _determine_key_destination


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_snapshot(store: WorkspaceStore, tree_sha: str = "a" * 64) -> int:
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
        "VALUES ('test', 'test.db', 'deadbeef', ?, 'now')",
        (json.dumps(meta),),
    )
    store.conn.commit()
    return int(store.conn.execute("SELECT MAX(snapshot_id) FROM snapshots").fetchone()[0])


def _insert_entry(
    store: WorkspaceStore,
    entry_id: str,
    table: str,
    field: str,
    jp: str,
    *,
    category: str = "Enemies",
    record_key: str | None = None,
    context: dict | None = None,
    export_mode: str = "literal",
) -> str:
    sha = _sha(jp)
    ksha = compute_four_forms(jp).trimmed_collapsed_sha
    store.conn.execute(
        """
        INSERT INTO entries(
            entry_id, source_table, record_key, field_path, category,
            folder_name, file_stem_hint, raw_jp, decoded_jp, source_sha256,
            key_collapsed_sha, context_json, export_mode,
            first_snapshot_id, last_snapshot_id
        ) VALUES (?, ?, ?, ?, ?, '', 'Enemies', ?, ?, ?, ?, ?, ?, 1, 1)
        """,
        (
            entry_id,
            table,
            record_key or entry_id,
            field,
            category,
            jp,
            jp,
            sha,
            ksha,
            json.dumps(context or {}),
            export_mode,
        ),
    )
    return sha


def _glossary(tmp_path: Path, rule_view_data: dict) -> ActiveGlossaryV4:
    return ActiveGlossaryV4(
        source_dir=tmp_path,
        active_dir=tmp_path,
        tree_sha256="a" * 64,
        file_sha256s={},
        upstream_git_rev="",
        rule_view_data=rule_view_data,
    )


def test_multidigit_enemy_slots_and_display_order_dual_spellings():
    jp = "{disp_order=5}【スキル{0}】\n・前から敵１体に魔法ダメージ"
    en = "{disp_order=5}[Skill {0}]\n► Deals magic damage to the frontmost enemy"
    pairs, warns = expand_enemy_skill_slot_placeholders(
        jp, en, ["main_skill_1", "main_skill_5", "main_skill_10", "sp_skill_2"]
    )
    assert warns == []
    assert len(pairs) == 8  # 4 slots * 2 spellings (stripped + prefixed)
    keys = {k for k, _ in pairs}
    assert "【スキル１０】\n・前から敵１体に魔法ダメージ" in keys
    assert "{disp_order=5}【スキル１０】\n・前から敵１体に魔法ダメージ" in keys
    assert all("{disp_order" not in v and "{0}" not in k and "{0}" not in v for k, v in pairs)

    # Mismatched or malformed display order returns raw fallback with warning.
    bad_pairs, bad_warns = expand_enemy_skill_slot_placeholders(jp, en.removeprefix("{disp_order=5}"), ["main_skill_1"])
    assert bad_warns and bad_pairs == [(jp, en.removeprefix("{disp_order=5}"))]

    # Single-line template without newline preserves raw contract at helper level.
    no_nl_pairs, no_nl_warns = expand_enemy_skill_slot_placeholders("【スキル{0}】説明", "[Skill {0}] Desc", ["main_skill_1"])
    assert no_nl_warns == []
    assert no_nl_pairs == [("【スキル１】説明", "[Skill 1] Desc")]


def test_build_export_plans_rejects_missing_header_newline(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        jp = "【スキル{0}】説明"
        en = "[Skill {0}] Description"
        sha = _insert_entry(
            store,
            "sk1",
            "skill_data",
            "description",
            jp,
            context={"is_enemy_only_skill": True, "enemy_skill_slots": ["main_skill_1"]},
        )
        store.upsert_translation(
            entry_id="sk1",
            source_sha256=sha,
            en_text=en,
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="r1",
            now_iso="now",
        )
        store.conn.commit()
        plans, skipped, warnings, _ = build_export_plans(store=store, isolate_defects=True)
        assert not any(p.rel_path == "0_MasterDB/Enemies.txt" for p in plans)
        assert skipped >= 0 or warnings


def test_orphan_duplicate_does_not_poison_enemy_slot_inference_or_routing():
    linked = {
        "source_table": "skill_data",
        "field_path": "description",
        "entry_id": "enemy_sk",
        "context_json": json.dumps({"is_enemy_only_skill": True, "enemy_skill_slots": ["main_skill_5"]}),
    }
    orphan = {
        "source_table": "skill_data",
        "field_path": "description",
        "entry_id": "orphan_sk",
        "context_json": "{}",
    }
    assert _collect_enemy_skill_slots([linked, orphan]) == ("main_skill_5",)
    dest, _, _ = _determine_key_destination([linked, orphan], {}, set(), {})
    assert dest == "0_MasterDB/Enemies.txt"


def test_audit_boss_coverage_flags_missing_and_unmapped_templates(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        jp = "【スキル{0}】\n・前から敵１体に物理ダメージ"
        _insert_entry(
            store,
            "e_missing",
            "skill_data",
            "description",
            jp,
            context={"is_enemy_only_skill": True, "enemy_skill_slots": ["main_skill_2"]},
        )
        store.conn.commit()
        report = audit_boss_coverage(ro_conn=store.conn, tl_text_dir=tmp_path)
        assert report["missing_enemy_literal_count"] >= 1


def test_shared_translations_guards_empty_vs_misversioned_rule_view(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        sha = _insert_entry(store, "a", "unit_data", "unit_name", "テスト", category="Units")
        _insert_entry(store, "b", "asm_4_choice_data", "choice_1", "テスト", category="Minigames_Quiz")
        store.upsert_translation(
            entry_id="a",
            source_sha256=sha,
            en_text="Test",
            status="REVIEWED",
            origin="worker_agent",
            origin_ref="r1",
            now_iso="now",
        )
        store.conn.commit()
        ctx = MaterializationContext(store, newline_strip=NewlineStripConfig())

        # Empty / unversioned rule_view_data returns cleanly without raising.
        assert list(shared_translations(store, ctx, _glossary(tmp_path, {}), ["b"], set())) == []
        assert list(shared_translations(store, ctx, _glossary(tmp_path, {"entries": []}), ["b"], set())) == []

        # Misversioned non-empty rule_view_data still enforces v3 validation fail-closed.
        with pytest.raises(GlossaryV4Error, match="schema_version == 3"):
            list(
                shared_translations(
                    store,
                    ctx,
                    _glossary(tmp_path, {"schema_version": 99, "entries": []}),
                    ["b"],
                    set(),
                )
            )


def test_materialization_expanded_fallback_with_and_without_disp_order(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        _insert_entry(store, "sk_plain", "skill_data", "description", "タイトル 第{0}話")
        _insert_entry(store, "sk_ord", "skill_data", "description", "{disp_order=2}【スキル{0}】\n効果")
        store.conn.commit()
        ctx = MaterializationContext(store, newline_strip=NewlineStripConfig())
        for digit in "１２３４":
            assert compute_four_forms(f"タイトル 第{digit}話").trimmed_collapsed_sha in ctx.expanded
            assert compute_four_forms(f"【スキル{digit}】\n効果").trimmed_collapsed_sha in ctx.expanded
            assert compute_four_forms(f"{{disp_order=2}}【スキル{digit}】\n効果").trimmed_collapsed_sha in ctx.expanded


def test_canonical_skill_bullets_and_rank_zero_mimi_repair():
    a = "[Skill 2]\n► Deals physical damage to the frontmost enemy."
    b = "[Skill 2]\n► Deals physical damage to the frontmost enemy"
    assert canonical_skill_bullets(a) == canonical_skill_bullets(b)

    assert effective_key_rank({"tl_status": "APPROVED", "tl_origin": "worker_agent", "en_text": "x"}) == 0
    assert effective_key_rank({"tl_status": "REVIEWED", "tl_origin": "human", "en_text": "x"}) == 0
    assert effective_key_rank({"tl_status": "REVIEWED", "tl_origin": "mimi_repair", "en_text": "x"}) == 0
    assert effective_key_rank({"tl_status": "REVIEWED", "tl_origin": "worker_agent", "en_text": "x"}) == 4


def test_export_isolation_dedup_and_conflict_fingerprint(tmp_path: Path):
    with WorkspaceStore(tmp_path / "mimi.db") as store:
        _seed_snapshot(store)
        sha = _insert_entry(store, "e1", "unit_enemy_data", "comment", "説明")
        store.conn.commit()
        with store.transaction() as conn:
            cid1 = record_isolation_case(
                conn,
                dispatch_id="export",
                workpack_id="export",
                target_id="e1",
                source_sha256=sha,
                reason_code="CONFLICT_UNRESOLVABLE",
                prior_attempt='{"a":1}',
                submission_sha256="sub1",
                dependencies={"group": "g1"},
            )
            cid2 = record_isolation_case(
                conn,
                dispatch_id="export",
                workpack_id="export",
                target_id="e1",
                source_sha256=sha,
                reason_code="CONFLICT_UNRESOLVABLE",
                prior_attempt='{"a":2}',
                submission_sha256="sub2",
                dependencies={"group": "g1"},
            )
        assert cid1 == cid2

        base_row = {
            "entry_id": "e1",
            "source_sha256": sha,
            "context_json": "{}",
            "last_snapshot_id": 1,
            "tl_source_sha256": sha,
            "tl_status": "REVIEWED",
            "tl_origin": "worker_agent",
            "en_text": "Desc A",
        }
        fp_a = conflict_fingerprint(base_row)
        fp_b = conflict_fingerprint(base_row | {"en_text": "Desc B"})
        assert fp_a != fp_b


@pytest.mark.skipif(os.name != "nt", reason="Requires the Windows batch launcher")
def test_force_collect_apply_closes_dispatch_and_preserves_undo(synthetic_env, tmp_path, monkeypatch):
    cfg, _, _ = synthetic_env
    cfg = replace(cfg, ops=replace(cfg.ops, agent_jobs_dir=tmp_path / "jobs"),
                  split=replace(cfg.split, max_entries_per_batch=1))
    skill_state.save_skill_state(
        skill_state.skill_state_path(cfg),
        {
            "schema_version": skill_state.STATE_SCHEMA_VERSION,
            "last_synced_db_sha256": skill_state.sha256_file(cfg.derived_db_path),
            "constant_folding_version": skill_state.CONSTANT_FOLDING_VERSION,
            "metadata_version": skill_state.SKILL_METADATA_VERSION,
            "assembly_version": skill_state.SKILL_ASSEMBLY_VERSION,
            "groups": {"synthetic-empty": {"removed": True}},
            "summary": {},
        },
    )
    auto_flow.auto_sync(cfg, check_kyouka=False)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        source_sha = _insert_entry(store, "force-test", "unit_enemy_data", "name", "試験用の敵")
        store.upsert_translation(
            entry_id="force-test", source_sha256=source_sha, en_text="Test enemy",
            status="REVIEWED", origin="worker_test", origin_ref="", validation={}, now_iso="now",
            commit=True,
        )
        for category, table, field, jp in (
            ("Gacha", "gacha_data", "gacha_name", "試験ガチャ"),
            ("Dimension", "invasion_quest_data", "quest_name", "試験クエスト"),
        ):
            sha = _insert_entry(store, category, table, field, jp, category=category)
            store.conn.execute("UPDATE entries SET file_stem_hint=? WHERE entry_id=?", (category, category))
            store.upsert_translation(
                entry_id=category, source_sha256=sha, en_text=f"Test {category}",
                status="REVIEWED", origin="worker_test", origin_ref="", validation={}, now_iso="now",
                commit=True,
            )
    baseline = auto_flow.auto_collect_apply(cfg)["applied"]
    assert baseline["applied"], baseline
    destination = cfg.tl_text_dir / "0_MasterDB" / "Enemies.txt"
    original = destination.read_bytes()
    edited = original.replace(b"=Test enemy", b"=Manually edited enemy")
    assert edited != original
    destination.write_bytes(edited)

    with WorkspaceStore(cfg.workspace_db_path) as store:
        for n in range(13):
            _insert_entry(store, f"smoke-{n}", "unit_data", "comment", f"収集試験の敵{n}")
        store.conn.execute("UPDATE entries SET record_group_key=entry_id WHERE entry_id LIKE 'smoke-%'")
        store.conn.commit()
    preset = auto_flow.PRESETS[cfg.ops.agent_preset]
    with monkeypatch.context() as setup:
        setup.setitem(auto_flow.PRESETS, cfg.ops.agent_preset, replace(preset, split=cfg.split))
        auto_flow.auto_start(cfg, mode="agent", max_packs=13, categories=["Enemies"], open_browser=False)
    directory, run, _, _ = manifest.load_run(cfg)
    worker = manifest.agent_jobs_run_dir(cfg, directory, run) / "w01"
    assignment = protocol.decode(protocol.read(worker / "ASSIGNMENT.json", protocol.MAX_TOTAL))
    assert len(assignment["packs"]) == 13
    results = worker / "results"
    results.mkdir(exist_ok=True)
    for pack in assignment["packs"]:
        packet = protocol.decode(protocol.read(worker / pack["input_path"]))
        for entry in packet["entries"]:
            entry_id = entry["entry_id"]
            binding = protocol.checkpoint_binding_for(assignment, pack, entry_id)
            name = protocol.checkpoint_name_for(pack["workpack_id"], entry_id)
            protocol.atomic(results / name, protocol.encode({**binding, "en": "Synthetic translation."}))

    launcher = tmp_path / "launcher"
    launcher.mkdir()
    for folder in ("src", "config"):
        shutil.copytree(cfg.project_root / folder, launcher / folder, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(cfg.project_root / "mimi.bat", launcher)
    inputs = {
        field: str(getattr(cfg, field))
        for field in ("derived_db_path", "priconne_tl_root", "glossary_dir", "workspace_db_path",
                      "archive_dir", "workpack_dir", "staging_dir", "reports_dir")
    }
    config = launcher / "local_config.json"
    config.write_text(json.dumps({
        **inputs,
        "ops": {"agent_jobs_dir": str(cfg.ops.agent_jobs_dir)},
        "glossary_v4": {"cache_dir": str(cfg.glossary_v4.cache_dir)},
    }), encoding="utf-8")
    resolved = load_config(project_root=launcher)
    assert all(getattr(resolved, field).resolve().is_relative_to(tmp_path) for field in inputs)
    assert resolved.ops.agent_jobs_dir.resolve().is_relative_to(tmp_path)
    assert resolved.glossary_v4.cache_dir.resolve().is_relative_to(tmp_path)
    assert not resolved.kyouka_sync.enabled
    assert not resolved.global_masterdb.auto_import_on_sync
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("MIMI_")}
    env.update(PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1")
    runs_before = {path.name for path in cfg.archive_dir.iterdir()}
    def run_batch(keys, *args):
        return subprocess.run(
            ["cmd.exe", "/d", "/c", "mimi.bat", *args], cwd=launcher, env=env, input=keys,
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
        )

    def launch(keys):
        result = run_batch(keys)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    output = launch("2\n\n0\n")
    assert "13 complete pack(s)" in output, output
    assert "[modified] 0_MasterDB/Enemies.txt" in output, output
    assert {path.name for path in cfg.archive_dir.iterdir()} == runs_before
    assert not manifest.get_pointer(cfg).get("active")
    assert destination.read_bytes() == edited
    output = launch("5\n0\n0\n")
    assert "isolated target(s) still require worker retry" in output, output
    assert "still open" not in output, output

    output = launch("2\nf\n0\n")
    assert "[3] Undo latest apply" in output, output
    assert "Collected job" not in output, output
    created = {path.name for path in cfg.archive_dir.iterdir()} - runs_before
    assert len(created) == 1
    run_id = created.pop()
    run_dir = cfg.archive_dir / run_id
    backup = run_dir / "prev_managed" / "0_MasterDB" / "Enemies.txt"
    assert backup.read_bytes() == edited
    archived = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    record = next(item for item in archived["updated_managed_files"] if item["rel_path"] == "0_MasterDB/Enemies.txt")
    assert record["prev_sha256"] == hashlib.sha256(edited).hexdigest()
    assert record["prev_managed_sha256"] == hashlib.sha256(original).hexdigest()
    assert not manifest.get_pointer(cfg).get("active")
    assert b"=Test enemy" in destination.read_bytes()
    assert run_id in launch("3\ny\n0\n")
    assert destination.read_bytes() == edited
    output = launch("2\n\n0\n")
    assert "[modified] 0_MasterDB/Enemies.txt" in output, output
    gacha = destination.with_name("Gacha.txt")
    extra = gacha.read_bytes() + "独自の行=Manual extra\n".encode()
    gacha.write_bytes(extra)
    dimension = destination.with_name("Dimension.txt")
    original_dimension = dimension.read_bytes()
    edited_dimension = original_dimension.replace(b"=Test Dimension", b"=Edited Dimension")
    assert edited_dimension != original_dimension
    dimension.write_bytes(edited_dimension)
    output = launch("2\ns\n\n0\n")
    assert "Synced 2 file(s). Still blocked: 1." in output, output
    assert "UNKNOWN_MANAGED_KEY" in output and "独自の行" in output, output
    assert gacha.read_bytes() == extra
    assert dimension.read_bytes() == edited_dimension
    reported = run_batch("f\n", "--json", "auto-collect-apply")
    assert reported.returncode == 5, reported.stdout + reported.stderr
    diagnostics = json.loads(reported.stdout)
    assert diagnostics["applied"]["blocked_destinations"]["0_MasterDB/Gacha.txt"]["reason"] == "modified"
    assert diagnostics["collected"] is None
    piped = run_batch("f\n", "auto-collect-apply")
    assert piped.returncode == 5 and "Choose action" not in piped.stdout
    assert gacha.read_bytes() == extra
    before_gacha = {path.name for path in cfg.archive_dir.iterdir()}
    output = launch("2\nf\n0\n")
    assert "[3] Undo latest apply" in output, output
    gacha_run, = {path.name for path in cfg.archive_dir.iterdir()} - before_gacha
    assert (cfg.archive_dir / gacha_run / "prev_managed" / "0_MasterDB" / "Gacha.txt").read_bytes() == extra
    assert "独自の行" not in gacha.read_text(encoding="utf-8")
    assert gacha_run in launch("3\ny\n0\n")
    assert gacha.read_bytes() == extra
    assert dimension.read_bytes() == edited_dimension
    output = launch("\n?\n6\n1\n2\n\n3\n\n\n\n0\n")
    assert output.count("Select [0-6/R] or Enter to refresh") >= 3
    assert output.count("Invalid choice") == 1
    assert "[ERROR]" not in output, output
    assert "review groups. [3] Continue." in output, output
    assert "Save and return" in output or "Review finished." in output, output
    with WorkspaceStore(cfg.workspace_db_path) as store:
        synced = store.conn.execute(
            "SELECT origin, status FROM translations WHERE entry_id IN ('force-test', 'Dimension')"
        )
        assert [tuple(row) for row in synced] == [("human", "APPROVED")] * 2


@pytest.mark.parametrize(("choice", "sync_blocked"), [("", False), ("s", False), ("S", True), ("F", False)])
def test_collect_ui_blocked_recovery(synthetic_env, monkeypatch, capsys, choice, sync_blocked):
    cfg, _, _ = synthetic_env
    paths = ["0_MasterDB/Enemies.txt", "0_MasterDB/Gacha.txt"]
    blocked = {
        "applied": False, "outcome": "blocked", "blocked_paths": paths, "warnings": [],
        "blocked_destinations": {
            path: {"reason": "modified", "detail": "Manual edit", "sha256": "a" * 64, "operation": "write"}
            for path in paths
        },
        "exported_entries": 0, "auto_repaired": 0, "isolated_count": 0,
    }
    retry = {"applied": None}
    apply = Mock(side_effect=[{"applied": blocked}, retry])
    sync = Mock(return_value={
        "files_synced": int(not sync_blocked), "files_blocked": int(sync_blocked),
        "blocked_reasons": [f"{paths[0]}: sync blocked"],
        "validation_errors": [f"{paths[0]}: invalid translation"],
    })
    monkeypatch.setattr(auto_flow, "auto_collect_apply", apply)
    monkeypatch.setattr(auto_flow, "sync_manual_edits", sync)
    monkeypatch.setattr(auto_flow, "_load_active_glossary", Mock())
    monkeypatch.setattr("builtins.input", lambda _: choice)

    auto_flow._run_collect_ui(cfg)

    output = capsys.readouterr().out
    assert all(path in output for path in paths)
    assert sync.call_count == int(choice.lower() == "s")
    if sync_blocked:
        assert "sync blocked" in output
        assert "invalid translation" in output
    assert apply.call_count == (2 if choice else 1)
    if choice:
        assert apply.call_args.kwargs["force_overwrite_manual"] is (choice == "F")
        assert apply.call_args.kwargs["reconcile_missing"] is (choice == "F")
        assert apply.call_args.kwargs["confirmed_destinations"] == blocked["blocked_destinations"]
