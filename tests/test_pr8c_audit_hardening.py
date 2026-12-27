"""Regression coverage for PR 8C Segment 4 audit hardening (undo, reconcile-missing, Assignment, %3D, specificity, warning_review, validator)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mimi.config import ValidationConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.text_utils import sha256_text
from mimi.glossary.assignment import Assignment
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.workpack.binding import compute_prior_en_sha256, current_matcher_version
from mimi.workpack.importer import import_responses
from mimi.workpack.validator import _validate_glossary_free_row, validate_translation
from mimi.workpack.warning_review import (
    WarningAckError,
    WarningAvoidHit,
    _validate_ack_dict,
    build_warning_ack,
)
from mimi.xuat import archiver
from mimi.xuat.archiver import (
    InterruptedApplyError,
    recover_interrupted_apply,
    scan_pending_apply_manifests,
    undo_run,
)
from mimi.xuat.codec import (
    XuatCodecError,
    escape_xuat_field,
    format_xuat_regex_line,
    parse_xuat_line,
)
from mimi.xuat.exporter import ExportValidationError, export_translations
from mimi.xuat.patterns import pattern_specificity_key
from test_pr5a_bossdesc_formatter import _insert_entry, _make_glossary, _seed_snapshot, _sha


def _make_rule_view() -> dict[str, Any]:
    return {
        "schema_version": 3,
        "entries": [
            {
                "id": 1001,
                "status": "active",
                "category": "character",
                "subtype": "named_character",
                "mode": "auto",
                "enforce": "error",
                "jp": "ジオ",
                "en": "Gio Gehenna",
                "pronoun": "he",
                "avoid": ["Gio"],
                "contexts": ["all"],
                "allow_honorific_slot": False,
            },
            {
                "id": 1002,
                "status": "active",
                "category": "character",
                "subtype": "named_character",
                "mode": "auto",
                "enforce": "error",
                "jp": "コッコロ",
                "en": "Kokkoro",
                "pronoun": "she",
                "avoid": ["Kokoro"],
                "contexts": ["all"],
                "allow_honorific_slot": True,
            },
            {
                "id": 2001,
                "status": "active",
                "category": "nickname",
                "subtype": "protagonist_nickname",
                "mode": "context_gated",
                "enforce": "error",
                "speaker_hint": "Kokkoro",
                "jp": "主さま",
                "en": "My Lord",
                "pronoun": "he",
                "avoid": ["Master"],
                "contexts": ["dialogue"],
                "allow_honorific_slot": False,
            },
        ],
        "character_voices": [
            {
                "entity_id": 1002,
                "calls_yuuki": "My Lord (主さま)",
                "tone": "polite",
            }
        ],
        "honorifics": {
            "suffixes": [],
            "suffix_lexeme_excludes": [],
        },
    }


def _setup_two_file_workspace(tmp_path: Path) -> tuple[WorkspaceStore, Path, Path, Path, Path]:
    db_path = tmp_path / "data" / "mimi.db"
    tl_root = tmp_path / "PriconneRe-TL"
    tl_text = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    tl_text.mkdir(parents=True, exist_ok=True)
    staging = tmp_path / "staging"
    archive = tmp_path / "archives"
    store = WorkspaceStore(db_path)
    _seed_snapshot(store, tree_sha="a" * 64)
    _insert_entry(
        store,
        "e_enemy",
        "unit_enemy_data",
        "comment",
        "敵の説明テスト",
        category="Enemies",
    )
    _insert_entry(
        store,
        "e_item",
        "equipment_data",
        "equipment_name",
        "鉄の剣テスト",
        category="Items",
        file_stem="Items",
    )
    store.upsert_translation(
        entry_id="e_enemy",
        source_sha256=_sha("敵の説明テスト"),
        en_text="Enemy v1",
        status="REVIEWED",
        origin="human",
        origin_ref="seed",
        allow_overwrite_protected=True,
    )
    store.upsert_translation(
        entry_id="e_item",
        source_sha256=_sha("鉄の剣テスト"),
        en_text="Iron Sword v1",
        status="REVIEWED",
        origin="human",
        origin_ref="seed",
        allow_overwrite_protected=True,
    )
    store.conn.commit()
    return store, tl_root, tl_text, staging, archive


# ---------------------------------------------------------------------------
# S4-06: Crash-resumable full undo
# ---------------------------------------------------------------------------


def test_crash_resumable_full_undo_and_recover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, tl_root, tl_text, staging, archive = _setup_two_file_workspace(tmp_path)
    try:
        r1 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text,
            staging_dir=staging,
            archive_dir=archive,
            apply_to_tl=True,
        )
        assert r1.applied and r1.files_planned == 2

        # Update both entries and apply run 2
        store.upsert_translation(
            entry_id="e_enemy",
            source_sha256=_sha("敵の説明テスト"),
            en_text="Enemy v2",
            status="REVIEWED",
            origin="human",
            origin_ref="seed",
            allow_overwrite_protected=True,
        )
        store.upsert_translation(
            entry_id="e_item",
            source_sha256=_sha("鉄の剣テスト"),
            en_text="Iron Sword v2",
            status="REVIEWED",
            origin="human",
            origin_ref="seed",
            allow_overwrite_protected=True,
        )
        store.conn.commit()
        r2 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text,
            staging_dir=staging,
            archive_dir=archive,
            apply_to_tl=True,
        )
        assert r2.applied and r2.files_planned == 2

        # Inject a crash on the second file restore inside undo_run
        real_write = archiver._atomic_write_bytes
        write_calls = {"managed": 0}

        def _crash_on_second(path: Path, data: bytes) -> None:
            if tl_text in path.parents:
                write_calls["managed"] += 1
                if write_calls["managed"] == 2:
                    raise RuntimeError("simulated crash during undo")
            real_write(path, data)

        monkeypatch.setattr(archiver, "_atomic_write_bytes", _crash_on_second)
        with pytest.raises(RuntimeError, match="simulated crash during undo"):
            undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive)

        monkeypatch.setattr(archiver, "_atomic_write_bytes", real_write)

        # Manifest must be UNDO_IN_PROGRESS and detected by scan_pending_apply_manifests (with & without store)
        manifest_path = archive / r2.run_id / "manifest.json"
        mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert mdata["state"] == "UNDO_IN_PROGRESS"

        pending_with_store = scan_pending_apply_manifests(archive_dir=archive, store=store, tl_text_dir=tl_text)
        pending_no_store = scan_pending_apply_manifests(archive_dir=archive, store=None, tl_text_dir=tl_text)
        assert len(pending_with_store) == 1 and pending_with_store[0]["state"] == "UNDO_IN_PROGRESS"
        assert len(pending_no_store) == 1 and pending_no_store[0]["state"] == "UNDO_IN_PROGRESS"

        # New apply and selective file restore must both be blocked with InterruptedApplyError
        with pytest.raises(InterruptedApplyError):
            export_translations(
                store=store,
                tl_root=tl_root,
                tl_text_dir=tl_text,
                staging_dir=staging,
                archive_dir=archive,
                apply_to_tl=True,
            )
        with pytest.raises(InterruptedApplyError):
            undo_run(
                store=store,
                tl_text_dir=tl_text,
                run_id=r2.run_id,
                target_file="0_MasterDB/Enemies.txt",
                archive_dir=archive,
            )

        # External edit to the unrestored file must still fail closed without --force
        unrestored_rel = mdata["updated_managed_files"][1]["rel_path"]
        unrestored_path = tl_text / unrestored_rel
        orig_unrestored_bytes = unrestored_path.read_bytes()
        unrestored_path.write_bytes(orig_unrestored_bytes + b"\n// external edit\n")
        with pytest.raises(RuntimeError, match="Destination hash mismatch"):
            undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive)
        unrestored_path.write_bytes(orig_unrestored_bytes)

        # Retry undo_run() completes cleanly (file 1 skipped as noop, file 2 restored)
        res = undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive)
        assert res["run_id"] == r2.run_id
        assert res["reverted_managed_files"] == 1
        assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "UNDONE"
        assert scan_pending_apply_manifests(archive_dir=archive, store=store, tl_text_dir=tl_text) == []
        row = store.conn.execute("SELECT status FROM archive_runs WHERE run_id = ?", (r2.run_id,)).fetchone()
        assert row["status"] == "UNDONE"
    finally:
        store.close()


def test_crash_between_undo_db_commit_and_manifest_flip_is_idempotent(tmp_path: Path) -> None:
    store, tl_root, tl_text, staging, archive = _setup_two_file_workspace(tmp_path)
    try:
        r1 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text,
            staging_dir=staging,
            archive_dir=archive,
            apply_to_tl=True,
        )
        undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive)

        # Simulate crash between Step C (DB UNDONE) and Step D (manifest UNDONE)
        manifest_path = archive / r1.run_id / "manifest.json"
        mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
        mdata["state"] = "UNDO_IN_PROGRESS"
        manifest_path.write_text(json.dumps(mdata), encoding="utf-8")

        # Both recover_interrupted_apply() and undo_run() can finalize cleanly
        preview = recover_interrupted_apply(
            store=store, archive_dir=archive, tl_text_dir=tl_text, dry_run=True
        )
        assert preview["state"] == "UNDO_IN_PROGRESS"
        assert all(a["action"] == "noop" for a in preview["actions"])

        rec = recover_interrupted_apply(store=store, archive_dir=archive, tl_text_dir=tl_text)
        assert rec["state"] == "UNDONE"
        assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "UNDONE"
        assert scan_pending_apply_manifests(archive_dir=archive, store=store, tl_text_dir=tl_text) == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# S4-05: --reconcile-missing ownership preservation
# ---------------------------------------------------------------------------


def test_reconcile_missing_preserves_managed_files_row_on_undo_and_recover(tmp_path: Path) -> None:
    store, tl_root, tl_text, staging, archive = _setup_two_file_workspace(tmp_path)
    try:
        r1 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text,
            staging_dir=staging,
            archive_dir=archive,
            apply_to_tl=True,
        )
        enemies_rel = "0_MasterDB/Enemies.txt"
        before_row = dict(
            store.conn.execute("SELECT * FROM managed_files WHERE rel_path = ?", (enemies_rel,)).fetchone()
        )

        # Externally delete Enemies.txt, then re-apply with reconcile_missing=True
        (tl_text / enemies_rel).unlink()
        r2 = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text,
            staging_dir=staging,
            archive_dir=archive,
            apply_to_tl=True,
            reconcile_missing=True,
        )
        m2 = json.loads((archive / r2.run_id / "manifest.json").read_text(encoding="utf-8"))
        assert any(item["rel_path"] == enemies_rel for item in m2["recreated_managed_files"])
        assert all(
            (item["rel_path"] if isinstance(item, dict) else item) != enemies_rel
            for item in m2["created_managed_files"]
        )

        # Undo run 2: disk file removed, pre-existing managed_files row restored intact!
        undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive)
        assert not (tl_text / enemies_rel).exists()
        after_row = dict(
            store.conn.execute("SELECT * FROM managed_files WHERE rel_path = ?", (enemies_rel,)).fetchone()
        )
        assert after_row["file_sha256"] == before_row["file_sha256"]
        assert after_row["last_run_id"] == r1.run_id
        assert after_row["updated_at"] == before_row["updated_at"]
    finally:
        store.close()


# ---------------------------------------------------------------------------
# S4-02 & S4-03: Local Assignment fail-closed & tamper-evident integrity
# ---------------------------------------------------------------------------


def test_assignment_from_local_state_rejects_tampering_and_preserves_speaker(tmp_path: Path) -> None:
    rv = _make_rule_view()
    assn = Assignment(tmp_path, rule_view_data=rv)
    k_gio = escape_xuat_field("ジオ", is_key=True)
    k_lord = escape_xuat_field("主さま、おはようございます。", is_key=True)
    assn.add("e1", k_gio, context="unit_name")
    assn.add("e2", k_lord, speaker=1002, context="dialogue")

    state = assn.to_local_state(
        glossary_sha256="a" * 64,
        db_sha256="b" * 64,
        resolved_units_sha256="c" * 64,
        binding_sha256="d" * 64,
    )

    # Clean round-trip including speaker-gated protagonist nickname
    loaded = Assignment.from_local_state(
        state,
        root=tmp_path,
        rule_view_data=rv,
        expected_glossary_sha256="a" * 64,
        expected_db_sha256="b" * 64,
        expected_resolved_units_sha256="c" * 64,
        expected_binding_sha256="d" * 64,
    )
    assert loaded.original["e2"][3].ledger[0].en == "My Lord"

    # Tampered ledger en must be rejected
    tampered = json.loads(json.dumps(state))
    tampered["lines"]["e1"]["ledger"][0]["en"] = "Forged Translation"
    with pytest.raises(ValueError, match="Tampered or stale"):
        Assignment.from_local_state(tampered, root=tmp_path, rule_view_data=rv)

    # Tampered digests or schema_version must be rejected
    for field_name, kw in (
        ("glossary_sha256", {"expected_glossary_sha256": "a" * 64}),
        ("db_sha256", {"expected_db_sha256": "b" * 64}),
        ("resolved_units_sha256", {"expected_resolved_units_sha256": "c" * 64}),
        ("binding_sha256", {"expected_binding_sha256": "d" * 64}),
    ):
        bad = json.loads(json.dumps(state))
        bad[field_name] = "f" * 64
        with pytest.raises(ValueError, match=field_name):
            Assignment.from_local_state(bad, root=tmp_path, rule_view_data=rv, **kw)

    bad_sv = json.loads(json.dumps(state))
    bad_sv["schema_version"] = 99
    with pytest.raises(ValueError, match="schema_version"):
        Assignment.from_local_state(bad_sv, root=tmp_path, rule_view_data=rv)


def test_import_responses_fails_closed_when_local_assignment_missing_or_tampered(tmp_path: Path) -> None:
    rv = _make_rule_view()
    gl = ActiveGlossaryV4(
        source_dir=tmp_path,
        active_dir=tmp_path,
        tree_sha256="a" * 64,
        file_sha256s={},
        upstream_git_rev="",
        rule_view_data=rv,
    )
    store = WorkspaceStore(tmp_path / "mimi.db")
    try:
        _seed_snapshot(store, tree_sha=gl.tree_sha256)
        _insert_entry(store, "e1", "unit_comments", "description", "ジオ", category="Units")
        store.conn.commit()
        snap_row = store.conn.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
        entry_row = dict(store.conn.execute("SELECT * FROM entries WHERE entry_id = 'e1'").fetchone())
        binding_sha = "e" * 64
        wp_id = "wp_001"
        linked = [
            {
                "entry_id": "e1",
                "source_sha256": entry_row["source_sha256"],
                "prior_en_sha256": compute_prior_en_sha256(None),
                "prior_status": "UNTRANSLATED",
                "prior_origin": "",
                "context_sha256": sha256_text(str(entry_row["context_json"])),
                "last_snapshot_id": entry_row["last_snapshot_id"],
                "glossary_context": "dialogue",
            }
        ]
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO workpacks(workpack_id, category, unit_id, batch_index, status, entry_count, json_path, prompt_path, created_at) "
                "VALUES (?, 'Units', NULL, 0, 'OPEN', 1, 'wp_001.workpack.json', '', '2026-12-26T00:00:00Z')",
                (wp_id,),
            )
            conn.execute(
                "INSERT INTO workpack_items(workpack_id, entry_id, source_sha256, linked_entries_json) "
                "VALUES (?, 'e1', ?, ?)",
                (wp_id, entry_row["source_sha256"], json.dumps(linked)),
            )
            binding_doc = {
                "binding_schema_version": 2,
                "workpack_id": wp_id,
                "generation_id": "gen1",
                "binding_sha256": binding_sha,
                "profile": gl.profile,
                "contract_revision": gl.contract_revision,
                "snapshot_id": int(snap_row["snapshot_id"]),
                "db_sha256": str(snap_row["db_sha256"]),
                "glossary_sha256": gl.tree_sha256,
                "resolved_units_sha256": "",
                "matcher_version": current_matcher_version(),
                "category": "Units",
                "unit_id": None,
                "owner_scope": "category:Units",
                "batch_index": 0,
                "include_skill_action_regex": False,
                "representative_entry_ids": ["e1"],
                "linked_entry_count": 1,
                "parent_workpack_ids": [],
                "prompt_sha256": "0" * 64,
                "created_at": "2026-12-26T00:00:00Z",
            }
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?)",
                (f"workpack_binding:{wp_id}", json.dumps(binding_doc)),
            )

        resp_dir = tmp_path / "responses"
        resp_dir.mkdir()
        (resp_dir / f"{wp_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "binding_sha256": binding_sha,
                    "translations": [{"entry_id": "e1", "en": "Different Proper Name"}],
                }
            ),
            encoding="utf-8",
        )
        assign_dir = tmp_path / "assignments"
        assign_dir.mkdir()

        # 1. Missing assignment file -> fail closed (pack rejected, zero DB writes)
        res_missing = import_responses(
            store=store,
            responses_dir=resp_dir,
            glossary=gl,
            val_config=ValidationConfig(),
            assignments_dir=assign_dir,
        )
        assert res_missing.rejected_packs == 1
        assert res_missing.entries_imported == 0
        assert any("Missing or unsafe local Assignment" in e for e in res_missing.parse_errors)

        # 2. Tampered assignment ledger -> fail closed
        assn = Assignment(tmp_path, rule_view_data=rv)
        assn.add("e1", escape_xuat_field("ジオ", is_key=True), context="dialogue")
        st = assn.to_local_state(
            glossary_sha256=gl.tree_sha256,
            db_sha256=str(snap_row["db_sha256"]),
            resolved_units_sha256="",
            binding_sha256=binding_sha,
        )
        st["lines"]["e1"]["ledger"][0]["en"] = "Forged Translation"
        (assign_dir / f"{wp_id}.assignment.json").write_text(json.dumps(st), encoding="utf-8")

        res_tampered = import_responses(
            store=store,
            responses_dir=resp_dir,
            glossary=gl,
            val_config=ValidationConfig(),
            assignments_dir=assign_dir,
        )
        assert res_tampered.rejected_packs == 1
        assert res_tampered.entries_imported == 0
        assert any("Tampered or stale" in e for e in res_tampered.parse_errors)

        # 3. Deleted line from assignment -> fail closed
        st_del = assn.to_local_state(
            glossary_sha256=gl.tree_sha256,
            db_sha256=str(snap_row["db_sha256"]),
            resolved_units_sha256="",
            binding_sha256=binding_sha,
        )
        st_del["lines"] = {}
        (assign_dir / f"{wp_id}.assignment.json").write_text(json.dumps(st_del), encoding="utf-8")
        res_del = import_responses(
            store=store,
            responses_dir=resp_dir,
            glossary=gl,
            val_config=ValidationConfig(),
            assignments_dir=assign_dir,
        )
        assert res_del.rejected_packs == 1
        assert res_del.entries_imported == 0
    finally:
        store.close()


# ---------------------------------------------------------------------------
# S4-04: XUAT literal uppercase %3D fail-closed & round-trip safety
# ---------------------------------------------------------------------------


def test_xuat_percent3d_rejection_and_hazard_semantics(tmp_path: Path) -> None:
    with pytest.raises(XuatCodecError, match="%3D"):
        escape_xuat_field("Literal %3D value", is_key=False)
    with pytest.raises(XuatCodecError, match="%3D"):
        escape_xuat_field("Literal %3D key", is_key=True)
    with pytest.raises(XuatCodecError, match="%3D"):
        format_xuat_regex_line("r", "^Literal %3D$", "out")

    # Normal '=' escaping and lowercase '%3d' remain valid
    assert escape_xuat_field("A=B", is_key=True) == "A%3DB"
    assert escape_xuat_field("Score: %3d", is_key=False) == "Score: %3d"

    # Hazard semantics: normal %3D escape is NOT a hazard; %253D on literal and %3D on regex ARE hazards
    normal = parse_xuat_line("a%3Db=c%3Dd\\ne", 1)
    assert normal.has_percent3d_escape is True and normal.has_percent3d_hazard is False
    dbl = parse_xuat_line("a%253Db=c", 1)
    assert dbl.has_percent3d_hazard is True
    rx = parse_xuat_line('r:"a%3Db"=c', 1)
    assert rx.kind == "regex" and rx.has_percent3d_hazard is True

    # Staged export skips pre-existing REVIEWED translation containing literal %3D (never writes lossy line)
    store, tl_root, tl_text, staging, archive = _setup_two_file_workspace(tmp_path)
    try:
        store.upsert_translation(
            entry_id="e_enemy",
            source_sha256=_sha("敵の説明テスト"),
            en_text="Literal %3D should never be emitted",
            status="REVIEWED",
            origin="human",
            origin_ref="seed",
            allow_overwrite_protected=True,
        )
        # Slice 4: an unencodable literal in the managed Enemies file is a hard
        # violation under strict export and an isolated defect under --isolate-defects.
        with pytest.raises(ExportValidationError):
            export_translations(
                store=store,
                tl_root=tl_root,
                tl_text_dir=tl_text,
                staging_dir=staging,
                archive_dir=archive,
                stage=True,
            )
        assert not (staging / "0_MasterDB" / "Enemies.txt").exists()
        res = export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text,
            staging_dir=staging,
            archive_dir=archive,
            stage=True,
            isolate_defects=True,
        )
        assert res.isolated_count >= 1
        assert any(i["rel_path"] == "0_MasterDB/Enemies.txt" for i in res.isolated_items)
        assert not (staging / "0_MasterDB" / "Enemies.txt").exists()
    finally:
        store.close()


# ---------------------------------------------------------------------------
# S4-07, S4-08, B1, B2: Remaining Segment 4 hardening gates
# ---------------------------------------------------------------------------


def test_pattern_specificity_penalizes_unescaped_dot() -> None:
    ordered = sorted(["^A.*BCDE$", r"^A\.BCDE$"], key=pattern_specificity_key)
    assert ordered == [r"^A\.BCDE$", "^A.*BCDE$"]
    assert len(pattern_specificity_key(r"^A\.BCDE$")) == 4


def test_warning_ack_integrity_binds_display_warnings() -> None:
    hit = WarningAvoidHit(
        glossary_entry_id=1001,
        avoid_literal="Gio",
        recommended_en="Gio Gehenna",
        matched_text="Gio",
        en_span=(0, 3),
    )
    ack = build_warning_ack(
        profile="v4-safe-external-1",
        contract_revision=4,
        entry_id="e1",
        source_sha256="a" * 64,
        en_sha256="b" * 64,
        glossary_sha256="c" * 64,
        glossary_context="dialogue",
        hits=[hit],
        reason="Reviewed",
        acked_at="2026-12-26T00:00:00Z",
    )
    raw = ack.to_dict()
    assert _validate_ack_dict(raw, expected_entry_id="e1").warning_digest == ack.warning_digest

    tampered = json.loads(json.dumps(raw))
    tampered["warnings"][0]["matched_text"] = "Forged"
    with pytest.raises(WarningAckError, match="warning_digest"):
        _validate_ack_dict(tampered, expected_entry_id="e1")

    extra_key = json.loads(json.dumps(raw))
    extra_key["warnings"][0]["injected"] = "x"
    with pytest.raises(WarningAckError, match="unexpected keys"):
        _validate_ack_dict(extra_key, expected_entry_id="e1")


def test_audit_unmasked_avoid_propagates_and_validator_flags_gate5_and_jp_leak(tmp_path: Path) -> None:
    gl = _make_glossary(tmp_path)
    engine = GlossaryPlaceholderEngine(gl.rule_view_data)

    with pytest.raises(ValueError, match="forbidden placeholder sentinel"):
        engine.audit_unmasked_avoid("ペコリーヌ[[G_x", "Pecorine", context="dialogue")

    # validate_translation must convert ValueError into a Gate 5 finding (never crash)
    entry = {
        "entry_id": "e_sent",
        "decoded_jp": "ペコリーヌ[[G_x",
        "source_sha256": sha256_text("ペコリーヌ[[G_x"),
        "source_table": "unit_comments",
        "field_path": "description",
        "category": "Units",
        "placeholders_json": "[]",
        "tags_json": "[]",
    }
    vres = validate_translation(
        entry=entry,
        en_text="Pecorine",
        glossary=gl,
        val_config=ValidationConfig(),
    )
    assert not vres.ok
    assert any(e.code == "GLOSSARY_V4_INVALID_INPUT" and e.gate == 5 for e in vres.errors)

    # _validate_glossary_free_row must catch residual Japanese text (B1)
    jp_entry = {
        "entry_id": "e_jp",
        "decoded_jp": "こんにちは",
        "source_sha256": sha256_text("こんにちは"),
        "placeholders_json": "[]",
        "tags_json": "[]",
    }
    gf_errs = _validate_glossary_free_row(
        jp_entry,
        en_text="こんにちは World",
        expected_source_sha=jp_entry["source_sha256"],
    )
    assert any(e.code == "JP_LEAK" and e.gate == 4 for e in gf_errs)
