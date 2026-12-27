"""Slice 2A host export/undo, importer precedence, ledger and lock contracts."""

import hashlib
import json
from pathlib import Path

import pytest

from mimi.config import SplitConfig, ValidationConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.ops import manifest as ops_manifest
from mimi.ops import protocol
from mimi.ops.collector import reconcile_skill_journal
from mimi.ops.isolation import effective_key_rank, isolated_entries, record_isolation_case
from mimi.ops.protocol import verify_collapse_windows
from mimi.skill.workflow import commit_skill_answers
from mimi.workpack.importer import import_responses
from mimi.workpack.splitter import plan_workpacks, split_workpacks
from mimi.xuat import exporter as xuat_exporter
from mimi.xuat.archiver import undo_run
from mimi.xuat.exporter import export_translations


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _glossary(tmp_path: Path) -> ActiveGlossaryV4:
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [],
        "missing_guidance": [],
    })
    return ActiveGlossaryV4(tmp_path, tmp_path, "a" * 64, {}, "", {"schema_version": 3, "entries": []},
                            resolved_units=units)


def _store(tmp_path: Path) -> WorkspaceStore:
    store = WorkspaceStore(tmp_path / "mimi.db")
    meta = {"glossary_v4": {"profile": GLOSSARY_PROFILE_V4, "tree_sha256": "a" * 64,
                            "contract_revision": CONTRACT_REVISION_V4,
                            "schema_version": SCHEMA_VERSION_V4}}
    store.conn.execute(
        "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at)"
        " VALUES (?,?,?,?,?)",
        ("test", "test", "test", json.dumps(meta), "now"),
    )
    store.conn.commit()
    return store


def _entry(store: WorkspaceStore, eid: str, jp: str, *, table: str = "unit_profile",
           field: str = "voice", category: str = "Profiles") -> str:
    sha = _sha(jp)
    store.conn.execute(
        """INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
        file_stem_hint,raw_jp,decoded_jp,source_sha256,first_snapshot_id,last_snapshot_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,1,1)""",
        (eid, table, eid, field, category, "", "Profiles", jp, jp, sha),
    )
    store.conn.commit()
    return sha


def _tl(store: WorkspaceStore, eid: str, en: str, status: str, origin: str, jp_sha: str) -> None:
    store.upsert_translation(
        entry_id=eid, source_sha256=jp_sha, en_text=en, status=status, origin=origin,
        origin_ref="", validation={}, now_iso="now", commit=True,
    )


def _export_kwargs(tmp_path: Path) -> dict:
    tl_root = tmp_path / "tlroot"
    return dict(tl_root=tl_root, tl_text_dir=tl_root / "Text",
                staging_dir=tmp_path / "stage", archive_dir=tmp_path / "archive")


def _cfg(tmp_path: Path):
    return load_config(overrides={
        "workspace_db_path": str(tmp_path / "data" / "mimi.db"),
        "archive_dir": str(tmp_path / "data" / "archive"),
        "workpack_dir": str(tmp_path / "workspace"),
        "priconne_tl_root": str(tmp_path / "tl"),
    })


# ---------------------------------------------------------------- key rank


def test_effective_key_rank_precedence() -> None:
    base = {"en_text": "x", "tl_status": "REVIEWED", "tl_origin": "worker_a",
            "tl_source_sha256": "s", "source_sha256": "s"}
    assert effective_key_rank({**base, "tl_status": "APPROVED"}) == 0
    assert effective_key_rank({**base, "tl_origin": "human"}) == 0
    assert effective_key_rank({**base, "tl_origin": "glossary_v4_deterministic"}) == 1
    assert effective_key_rank({**base, "tl_origin": "global_masterdb"}) == 2
    assert effective_key_rank({**base, "tl_origin": "mimi_deterministic_literal"}) == 3
    assert effective_key_rank(base) == 4
    assert effective_key_rank({**base, "tl_status": "DRAFT"}) == 6
    assert effective_key_rank({**base, "tl_source_sha256": "other"}) == 6
    assert effective_key_rank({**base, "en_text": "  "}) == 6


# ---------------------------------------------------------------- ledger + splitter


def test_plan_workpacks_source_aware_exclusion_and_include_isolated(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        glossary = _glossary(tmp_path)
        sha_a = _entry(store, "e_a", "Alpha voice line")
        _entry(store, "e_b", "Beta voice line")
        kwargs = dict(store=store, glossary=glossary, split_config=SplitConfig(),
                      categories=["Profiles"])
        packed = {e["entry_id"] for b in plan_workpacks(**kwargs).batches
                  for e in b["packed_entries"]}
        assert packed == {"e_a", "e_b"}

        with store.transaction() as conn:
            record_isolation_case(
                conn, dispatch_id="d", workpack_id="w", target_id="e_a",
                source_sha256=sha_a, submission_sha256="u" * 64,
                reason_code="WIRE_ECHO_LEAK",
            )
        packed2 = {e["entry_id"] for b in plan_workpacks(**kwargs).batches
                   for e in b["packed_entries"]}
        assert packed2 == {"e_b"}
        packed3 = {e["entry_id"] for b in plan_workpacks(**{**kwargs, "include_isolated": True}).batches
                   for e in b["packed_entries"]}
        assert packed3 == {"e_a", "e_b"}
    finally:
        store.close()


# ---------------------------------------------------------------- collapse windows


def test_verify_windows_recomputes_and_fails_closed() -> None:
    jps = [f"distinct japanese source number {i}" for i in range(5)]
    pid = "pack_a"
    attempts = {f"e{i}": ("Same EN", False) for i in range(5)}
    sources = {f"e{i}": jps[i] for i in range(5)}
    rows = [(pid, f"e{i}", jps[i], "Same EN", False) for i in range(5)]
    assert set(verify_collapse_windows(pid, [[("tok1", rows)]], attempts, sources=sources)) == set(attempts)
    with pytest.raises(ValueError, match="missing host collapse windows"):
        verify_collapse_windows(pid, [], attempts, sources=sources)
    with pytest.raises(ValueError, match="incomplete collapse window coverage"):
        verify_collapse_windows(pid, [[("tok1", rows[:1])]], attempts, sources=sources)
    with pytest.raises(ValueError, match="inconsistent collapse window"):
        verify_collapse_windows(pid, [[("tok1", [*rows, (pid, "zz", "extra", "Same EN", False)])]], attempts, sources=sources)


# ---------------------------------------------------------------- importer precedence


def test_import_wire_echo_isolates_and_preserves_protected_sibling(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        glossary = _glossary(tmp_path)
        jp = "共有ボイス行です"
        _entry(store, "e01_rep", jp)
        sha_rev = _entry(store, "e02_rev", jp)
        _entry(store, "e03_draft", jp)
        _tl(store, "e02_rev", "Reviewed worker line", "REVIEWED", "worker_old", sha_rev)
        _tl(store, "e03_draft", "Draft line", "DRAFT", "worker_old", _sha(jp))

        split_workpacks(
            store=store, workpack_dir=tmp_path / "packs", glossary=glossary,
            split_config=SplitConfig(), statuses=["UNTRANSLATED", "STALE", "FLAGGED", "DRAFT",
                                                  "REVIEWED"],
            categories=["Profiles"], unit_first=True, write_prompts=False,
        )
        manifest = json.loads(
            (tmp_path / "packs" / "workpacks" / "MANIFEST.json").read_text(encoding="utf-8"))
        wp_id = manifest["workpacks"][0]["workpack_id"]
        pack = json.loads(
            (tmp_path / "packs" / manifest["workpacks"][0]["json_path"]).read_text(encoding="utf-8"))
        rep_id = pack["entries"][0]["entry_id"]
        assert rep_id == "e01_rep"

        responses = tmp_path / "responses"
        responses.mkdir()
        binding_sha = pack["binding_sha256"]
        (responses / f"{wp_id}.json").write_text(json.dumps({
            "workpack_id": wp_id,
            "binding_sha256": binding_sha,
            "translations": [{"entry_id": rep_id, "en": '["tok","Emilia","F"]'}],
        }), encoding="utf-8")
        result = import_responses(
            store=store, responses_dir=responses, glossary=glossary,
            val_config=ValidationConfig(), promote_clean=True,
        )
        assert result.parse_errors == []

        def row(eid):
            return store.conn.execute(
                "SELECT en_text, status, origin FROM translations WHERE entry_id=?", (eid,)
            ).fetchone()

        # Protected current-source REVIEWED row is never overwritten or downgraded.
        assert tuple(row("e02_rev")) == ("Reviewed worker line", "REVIEWED", "worker_old")
        # Mutable targets carry no polluted translation; defects live in the ledger.
        cases = {
            r["target_id"]: (r["state"], r["reason_code"])
            for r in store.conn.execute(
                "SELECT target_id, state, reason_code FROM isolation_ledger").fetchall()
        }
        assert cases["e01_rep"][1] == "WIRE_ECHO_LEAK"
        assert cases["e03_draft"][0] == "OPEN"
        assert cases["e02_rev"][0] in ("RESOLVED", "REVIEW")
        assert isolated_entries(store.conn) == {"e01_rep", "e03_draft"}

        # Clean retry resolves open cases and still preserves the protected row.
        store.conn.execute(
            "UPDATE workpacks SET status='IMPORTED' WHERE workpack_id=?", (wp_id,))
        store.conn.commit()
        (responses / f"{wp_id}.json").write_text(json.dumps({
            "workpack_id": wp_id,
            "binding_sha256": binding_sha,
            "translations": [{"entry_id": rep_id, "en": "Shared voice line EN"}],
        }), encoding="utf-8")
        result2 = import_responses(
            store=store, responses_dir=responses, glossary=glossary,
            val_config=ValidationConfig(), promote_clean=True,
        )
        assert result2.parse_errors == []
        assert tuple(row("e02_rev")) == ("Reviewed worker line", "REVIEWED", "worker_old")
        states = {r["target_id"]: r["state"] for r in store.conn.execute(
            "SELECT target_id, state FROM isolation_ledger").fetchall()}
        assert states["e01_rep"] == "RESOLVED" and states["e03_draft"] == "RESOLVED"
        assert isolated_entries(store.conn) == set()
    finally:
        store.close()


# ---------------------------------------------------------------- export isolation


def test_export_isolate_defects_partial_success(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        jp = "共有キーの項目"
        sha = _sha(jp)
        _entry(store, "e_good", jp)
        _entry(store, "e_bad", jp)
        _tl(store, "e_good", "Valid shared EN", "APPROVED", "human", sha)
        _tl(store, "e_bad", '["tok","Emilia","F"]', "REVIEWED", "worker_x", sha)
        res = export_translations(store=store, isolate_defects=True, apply_to_tl=True,
                                  **_export_kwargs(tmp_path))
        d = res.to_dict()
        assert d["outcome"] == "partial_success"
        assert d["isolated_count"] >= 1 and d["exported_entries"] >= 1
        assert res.isolated_items and res.isolated_items[0]["entry_ids"]
        # Valid sibling is exported; defective sibling is ledgered, not written.
        out = (tmp_path / "tlroot" / "Text" / "0_MasterDB").rglob("*.txt")
        text = "".join(p.read_text(encoding="utf-8") for p in out)
        assert "Valid shared EN" in text and '["tok","Emilia","F"]' not in text
        assert store.conn.execute("SELECT count(*) FROM isolation_ledger").fetchone()[0] >= 1
    finally:
        store.close()


def test_export_all_isolated_returns_before_orphan_planning(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        jp = "欠陥のある項目"
        sha = _sha(jp)
        _entry(store, "e_bad", jp)
        _tl(store, "e_bad", '["rule","x","y"]', "REVIEWED", "worker_x", sha)
        kw = _export_kwargs(tmp_path)
        managed = kw["tl_text_dir"] / "0_MasterDB" / "VoiceActors.txt"
        managed.parent.mkdir(parents=True, exist_ok=True)
        managed.write_bytes(b"old content\n")
        before_bytes = managed.read_bytes()
        store.conn.execute(
            "INSERT INTO managed_files(rel_path,category,file_sha256,last_run_id,updated_at,"
            "min_status) VALUES (?,?,?,?,?,?)",
            ("0_MasterDB/VoiceActors.txt", "Profiles",
             hashlib.sha256(managed.read_bytes()).hexdigest(), "old",
             "2020-01-01T00:00:00Z", "REVIEWED"),
        )
        store.conn.commit()

        calls = []
        orig = xuat_exporter.compute_managed_orphans

        def spy(**kwargs):
            calls.append(True)
            return orig(**kwargs)

        xuat_exporter.compute_managed_orphans = spy
        try:
            res = export_translations(store=store, isolate_defects=True, apply_to_tl=True, **kw)
        finally:
            xuat_exporter.compute_managed_orphans = orig
        assert res.outcome == "all_isolated" and not res.applied
        assert res.files_planned == 0 and res.entries_exported == 0 and res.orphans_pruned == 0
        assert calls == []
        assert managed.read_bytes() == before_bytes
        assert store.conn.execute("SELECT count(*) FROM archive_runs").fetchone()[0] == 0
        # The defect was still persisted to the ledger for retry-isolated.
        assert store.conn.execute("SELECT count(*) FROM isolation_ledger").fetchone()[0] >= 1
    finally:
        store.close()


def test_export_equal_rank_conflict_isolated(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        jp = "同位の競合項目"
        sha = _sha(jp)
        _entry(store, "e_a", jp)
        _entry(store, "e_b", jp)
        _tl(store, "e_a", "Peer EN A", "REVIEWED", "worker_a", sha)
        _tl(store, "e_b", "Peer EN B", "REVIEWED", "worker_b", sha)
        res = export_translations(store=store, isolate_defects=True, **_export_kwargs(tmp_path))
        assert res.outcome in ("all_isolated", "partial_success")
        assert any(i.get("reason_code") == "CONFLICT_UNRESOLVABLE" for i in res.isolated_items)
    finally:
        store.close()


# ---------------------------------------------------------------- durable undo


def _exported_file(tmp_path: Path):
    managed = next((tmp_path / "tlroot" / "Text" / "0_MasterDB").rglob("*.txt"))
    rel = managed.relative_to(tmp_path / "tlroot" / "Text").as_posix()
    return managed, rel


def test_export_undo_byte_parity_and_durable_backup_order(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        jp = "監査対象の項目"
        sha = _sha(jp)
        _entry(store, "e1", jp)
        kw = _export_kwargs(tmp_path)

        _tl(store, "e1", "Version One EN", "REVIEWED", "worker_x", sha)
        first = export_translations(store=store, apply_to_tl=True, **kw)
        assert first.applied and first.outcome == "ok"
        managed, rel = _exported_file(tmp_path)
        v1 = managed.read_bytes()

        _tl(store, "e1", "Version Two EN", "REVIEWED", "worker_x", sha)
        second = export_translations(store=store, apply_to_tl=True, **kw)
        assert second.applied
        v2 = managed.read_bytes()
        assert v2 != v1

        # Spy: durable backup writes complete before the IN_PROGRESS manifest write.
        _tl(store, "e1", "Version Three EN", "REVIEWED", "worker_x", sha)
        order = []
        orig_durable = xuat_exporter._durable_write_bytes
        orig_json = xuat_exporter._atomic_write_json

        def spy_durable(path, data):
            order.append(("durable", str(path)))
            return orig_durable(path, data)

        def spy_json(path, payload):
            order.append(("json", payload.get("state") if isinstance(payload, dict) else None))
            return orig_json(path, payload)

        xuat_exporter._durable_write_bytes = spy_durable
        xuat_exporter._atomic_write_json = spy_json
        try:
            third = export_translations(store=store, apply_to_tl=True, **kw)
        finally:
            xuat_exporter._durable_write_bytes = orig_durable
            xuat_exporter._atomic_write_json = orig_json
        assert third.applied
        backup_idx = [i for i, e in enumerate(order)
                      if e[0] == "durable" and ("prev_managed" in e[1] or "removed_managed" in e[1])]
        ip_idx = [i for i, e in enumerate(order) if e[0] == "json" and e[1] == "IN_PROGRESS"]
        assert backup_idx and ip_idx and max(backup_idx) < min(ip_idx)

        # LIFO undo restores exact previous bytes for each run.
        undo_run(store=store, tl_text_dir=kw["tl_text_dir"])
        undo_run(store=store, tl_text_dir=kw["tl_text_dir"])
        assert managed.read_bytes() == v1
        row = store.conn.execute(
            "SELECT file_sha256 FROM managed_files WHERE rel_path=?", (rel,)
        ).fetchone()
        assert row is not None
    finally:
        store.close()


def test_export_reconcile_missing_prev_existed_false_and_undo(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        jp = "孤児になる項目"
        sha = _sha(jp)
        _entry(store, "e1", jp)
        kw = _export_kwargs(tmp_path)
        _tl(store, "e1", "Orphan EN", "REVIEWED", "worker_x", sha)
        first = export_translations(store=store, apply_to_tl=True, **kw)
        assert first.applied
        managed, rel = _exported_file(tmp_path)
        prev_updated_at = store.conn.execute(
            "SELECT updated_at FROM managed_files WHERE rel_path=?", (rel,)
        ).fetchone()[0]

        # Make the key ineligible and delete the file -> metadata-only orphan.
        store.conn.execute("DELETE FROM translations WHERE entry_id='e1'")
        store.conn.commit()
        managed.unlink()
        second = export_translations(store=store, isolate_defects=True, apply_to_tl=True,
                                     reconcile_missing=True, **kw)
        assert second.applied
        assert rel in second.removed_managed_paths
        run_dir = kw["archive_dir"] / second.run_id
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        item = next(i for i in manifest["removed_managed_files"] if i["rel_path"] == rel)
        assert item["prev_existed"] is False
        assert item["prev_updated_at"] == prev_updated_at
        assert not (run_dir / "removed_managed" / rel).exists()
        assert store.conn.execute(
            "SELECT 1 FROM managed_files WHERE rel_path=?", (rel,)
        ).fetchone() is None

        undo_run(store=store, tl_text_dir=kw["tl_text_dir"])
        row = store.conn.execute(
            "SELECT updated_at FROM managed_files WHERE rel_path=?", (rel,)
        ).fetchone()
        assert row is not None and row[0] == prev_updated_at
        assert not managed.exists()
    finally:
        store.close()


# ---------------------------------------------------------------- journal / lock


def test_commit_skill_answers_state_path_none_skips_write(tmp_path: Path) -> None:
    state_path = tmp_path / "skill_effects" / "state.json"
    skill_state = {"groups": {"g1": {"group_id": "g1", "status": "PENDING", "removed": False}}}
    result = commit_skill_answers(
        state_path=None, skill_state=skill_state,
        answers={}, holds={"g1": "needs review"},
    )
    assert result["held"] == ["g1"]
    assert skill_state["groups"]["g1"]["status"] == "HELD"
    assert not state_path.exists()


def test_reconcile_skill_journal_rollforward_and_drift(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    store = WorkspaceStore(cfg.workspace_db_path)
    try:
        from mimi.ops.protocol import digest
        from mimi.skill.state import skill_state_path

        state_path = skill_state_path(cfg)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        before = b'{"schema_version":1,"groups":{}}'
        after = b'{"schema_version":1,"groups":{"g1":{"status":"VERIFIED"}}}'
        state_path.write_bytes(before)
        receipt_val = json.dumps({"version": 2, "targets": {"g1": "VERIFIED"}})
        store.conn.execute("INSERT INTO meta(key,value) VALUES (?,?)",
                           ("ops_receipt:v2:run1:wp1", receipt_val))
        job = {
            "path": str(state_path.resolve()),
            "before_sha256": digest(before),
            "after_sha256": digest(after),
            "state": after.decode(),
            "receipts": {"ops_receipt:v2:run1:wp1": digest(receipt_val.encode())},
        }
        store.conn.execute("INSERT INTO meta(key,value) VALUES ('ops_skill_journal:v2',?)",
                           (json.dumps(job),))
        store.conn.commit()

        reconcile_skill_journal(cfg)
        assert state_path.read_bytes() == after
        assert store.conn.execute(
            "SELECT 1 FROM meta WHERE key='ops_skill_journal:v2'").fetchone() is None

        # External drift (content matches neither before nor after) is rejected fail-closed.
        state_path.write_bytes(b'{"drifted":true}')
        job2 = dict(job, before_sha256=digest(b'{"unrelated":true}'))
        store.conn.execute("INSERT INTO meta(key,value) VALUES ('ops_skill_journal:v2',?)",
                           (json.dumps(job2),))
        store.conn.commit()
        with pytest.raises(ValueError, match="drift"):
            reconcile_skill_journal(cfg)
    finally:
        store.close()


def test_operation_lock_excludes_concurrent_holder(synthetic_env) -> None:
    cfg, _, _ = synthetic_env
    lock_path = ops_manifest.operation_lock(cfg)
    with protocol.lock(lock_path, wait_seconds=0.0):
        with pytest.raises(OSError):
            with protocol.lock(lock_path, wait_seconds=0.0):
                pass
    # Released: a fresh acquire succeeds.
    with protocol.lock(lock_path, wait_seconds=0.0):
        pass
