"""RT-07 shared keys, interrupted writes, and staged simulator regressions."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from mimi import cli
from mimi.config import GLOSSARY_PROFILE_V3
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_v3 import load_glossary_v3
from mimi.workpack.warning_review import build_warning_ack, verify_warning_ack
from mimi.xuat.archiver import (
    DuplicateCandidate,
    InterruptedApplyError,
    archive_duplicates,
    recover_interrupted_apply,
    scan_pending_apply_manifests,
    undo_run,
)
from mimi.xuat.exporter import ExportValidationError, build_export_plans, export_translations
from mimi.xuat.indexer import index_priconnere_tl, sync_manual_edits
from mimi.xuat.ownership import ExportConflictError, resolve_corpus_ownership
from mimi.xuat.seeder import seed_from_corpus
from mimi.xuat.simulator import diff_effective_maps, simulate_xuat_load


def _glossary(factory):
    return factory([{"id": 1920, "category": "character", "jp": "クウカ", "en": "Kuuka",
                     "gender": "F", "pronoun": "she", "gender_status": "verified",
                     "mode": "auto", "avoid": ["Kouka"], "enforce": "warning"}])


@pytest.fixture
def rt07(synthetic_env, v3_glossary_factory):
    cfg, derived, root = synthetic_env
    path = _glossary(v3_glossary_factory)
    snap = load_glossary_v3(path)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extract_derived_db(
            store=store, derived_db_path=derived, schema_path=cfg.extraction_schema_path,
            glossary=snap, glossary_path=path, reports_dir=cfg.reports_dir,
        )
        yield cfg, root, store, snap


def _translate(store, row, text, status="REVIEWED", origin="web_ai"):
    store.upsert_translation(
        entry_id=row["entry_id"], source_sha256=row["source_sha256"], en_text=text,
        status=status, origin=origin, commit=True,
    )


def _group(store):
    rows = store.conn.execute(
        "SELECT * FROM entries WHERE category='Items' AND presence_status='ACTIVE' "
        "AND export_mode != 'skill_action_regex' ORDER BY entry_id LIMIT 2"
    ).fetchall()
    first, second = rows
    store.conn.execute(
        "UPDATE entries SET decoded_jp=?, key_collapsed_sha=?, source_sha256=?, context_json='{}' "
        "WHERE entry_id=?",
        (first["decoded_jp"], first["key_collapsed_sha"], first["source_sha256"], second["entry_id"]),
    )
    store.conn.commit()
    return first, store.conn.execute("SELECT * FROM entries WHERE entry_id=?", (second["entry_id"],)).fetchone()


def _name_meta(store, row, *, manual=False):
    meta = {"glossary_v3_name": {
        "deterministic_name_field": True, "reserved_from_llm_workpack": not manual,
        "requires_manual_review": manual, "resolved": not manual,
        "candidate_en": None if manual else "Reserved",
    }}
    store.conn.execute("UPDATE entries SET context_json=? WHERE entry_id=?", (json.dumps(meta), row["entry_id"]))
    store.conn.commit()


def _apply(cfg, root, store, **kwargs):
    return export_translations(
        store=store, tl_root=root, tl_text_dir=cfg.tl_text_dir, staging_dir=cfg.staging_dir,
        archive_dir=cfg.archive_dir, apply_to_tl=True, **kwargs,
    )


def _mark(store):
    for row in store.conn.execute(
        "SELECT * FROM entries WHERE presence_status='ACTIVE' AND category IN ('Items','Skills')"
    ).fetchall():
        _translate(store, row, "English " + row["key_collapsed_sha"][:12])


@pytest.mark.parametrize("manual,kind", [
    (False, "v3_reserved_name_conflict"), (True, "v3_manual_review_name_conflict"),
])
def test_shared_key_name_constraints(rt07, manual, kind):
    _cfg, _root, store, _snap = rt07
    first, second = _group(store)
    _name_meta(store, first, manual=manual)
    _translate(store, second, "Other")
    with pytest.raises(ExportConflictError) as error:
        resolve_corpus_ownership(store=store, allowed_statuses=["REVIEWED", "APPROVED"])
    assert any(c.kind == kind and c.resolution_hint for c in error.value.conflicts)
    _translate(store, second, "Reserved")
    if manual:
        _translate(store, first, "Reserved", status="APPROVED")
    plan = resolve_corpus_ownership(store=store, allowed_statuses=["REVIEWED", "APPROVED"])
    assert sum(len(items) for items in plan.items_by_file.values()) == 1


def test_drift_and_protected_siblings(rt07):
    _cfg, _root, store, _snap = rt07
    first, second = _group(store)
    _translate(store, first, "One")
    _translate(store, second, "Two", status="FLAGGED", origin="human")
    resolve_corpus_ownership(store=store, allowed_statuses=["REVIEWED", "APPROVED"])
    _translate(store, second, "Two", status="APPROVED", origin="human")
    with pytest.raises(ExportConflictError) as error:
        resolve_corpus_ownership(store=store, allowed_statuses=["REVIEWED"])
    assert any(c.kind == "protected_human_conflict" for c in error.value.conflicts)
    store.conn.execute("UPDATE translations SET source_sha256=? WHERE entry_id IN (?,?)",
                       ("0" * 64, first["entry_id"], second["entry_id"]))
    store.conn.commit()
    with pytest.raises(ExportValidationError) as error:
        build_export_plans(store=store)
    assert "SOURCE_DRIFT" in str(error.value)


def test_seed_and_sync_reserved_key_and_invalid_edits(rt07):
    cfg, root, store, snap = rt07
    first, second = _group(store)
    _name_meta(store, first)
    key = first["decoded_jp"]
    (cfg.tl_text_dir / "SeedConflict.txt").write_text(key + "=Wrong\n", encoding="utf-8")
    index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)
    result = seed_from_corpus(store, glossary=snap)
    assert result.skipped_v3_name_conflict > 0
    _translate(store, second, "Reserved")
    _apply(cfg, root, store)
    index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)
    path = next(p for p in (cfg.tl_text_dir / "0_MasterDB").rglob("*.txt")
                if key + "=Reserved" in p.read_text(encoding="utf-8"))
    content = path.read_text(encoding="utf-8")
    assert key in content
    path.write_text(content.replace(key + "=Reserved", key + "=Wrong"), encoding="utf-8")
    blocked = sync_manual_edits(store=store, tl_text_dir=cfg.tl_text_dir, glossary=snap, archive_dir=cfg.archive_dir)
    assert blocked["files_blocked"] and "V3_RESERVED_NAME_CONFLICT" in str(blocked)
    for extra, reason in [(key + "=", "EMPTY_TRANSLATION"), ("未知=Value", "UNKNOWN_MANAGED_KEY"),
                          (key + "=Other", "DUPLICATE_KEY_CONFLICT")]:
        path.write_text(content + extra + "\n", encoding="utf-8")
        blocked = sync_manual_edits(store=store, tl_text_dir=cfg.tl_text_dir, glossary=snap, archive_dir=cfg.archive_dir)
        assert reason in str(blocked)
    assert store.conn.execute("SELECT status FROM translations WHERE entry_id=?", (first["entry_id"],)).fetchone() is None


def test_warning_ack_fingerprint_rejects_drift():
    fields = dict(profile="v3-safe-external-1", contract_revision=1, entry_id="entry",
                  source_sha256="a" * 64, en_sha256="b" * 64, glossary_sha256="c" * 64,
                  glossary_context="{}", warning_digest="")
    ack = build_warning_ack(**{k: v for k, v in fields.items() if k != "warning_digest"},
                            hits=[], reason="Reviewed", acked_at="2026-12-20")
    fields["warning_digest"] = ack.warning_digest
    assert verify_warning_ack(ack, **fields)
    assert not verify_warning_ack(ack, **{**fields, "en_sha256": "d" * 64})


@pytest.mark.parametrize("fault", ["replace", "orphan", "retirement", "commit"])
def test_interrupted_apply_recovers_preimage(rt07, monkeypatch, fault):
    cfg, root, store, _snap = rt07
    _mark(store)
    if fault == "orphan":
        _apply(cfg, root, store)
        store.conn.execute("UPDATE translations SET status='SEEDED'")
        store.conn.commit()
    if fault == "retirement":
        row = store.conn.execute("SELECT * FROM entries WHERE category='Items' LIMIT 1").fetchone()
        (cfg.tl_text_dir / "ExtraDup.txt").write_text(
            row["decoded_jp"] + "=English " + row["key_collapsed_sha"][:12] + "\n", encoding="utf-8",
        )
    before = {p.relative_to(cfg.tl_text_dir).as_posix(): p.read_bytes()
              for p in cfg.tl_text_dir.rglob("*.txt")}
    replace, unlink, transaction = os.replace, Path.unlink, store.transaction
    calls = 0

    def fail_replace(src, dst):
        nonlocal calls
        if Path(dst).is_relative_to(cfg.tl_text_dir):
            calls += 1
            if calls == 2:
                raise OSError("injected replace")
        return replace(src, dst)

    def fail_unlink(path, *args, **kwargs):
        if path.is_relative_to(cfg.tl_text_dir) and path.suffix == ".txt":
            if fault == "orphan":
                unlink(path, *args, **kwargs)
            raise OSError("injected unlink")
        return unlink(path, *args, **kwargs)

    @contextmanager
    def fail_commit():
        with transaction() as conn:
            yield conn
            raise OSError("injected commit")

    with monkeypatch.context() as patch:
        if fault == "replace":
            patch.setattr(os, "replace", fail_replace)
        elif fault in ("orphan", "retirement"):
            patch.setattr(Path, "unlink", fail_unlink)
        else:
            patch.setattr(store, "transaction", fail_commit)
        with pytest.raises(OSError, match="injected"):
            _apply(cfg, root, store, retire_duplicates="identical" if fault == "retirement" else "none")
    pending = scan_pending_apply_manifests(archive_dir=cfg.archive_dir, store=store)
    assert len(pending) == 1 and pending[0]["state"] == "IN_PROGRESS"
    preview = recover_interrupted_apply(store=store, archive_dir=cfg.archive_dir,
                                        tl_text_dir=cfg.tl_text_dir, dry_run=True)
    assert preview["dry_run"] and not preview["external_drift"]
    changed = next((cfg.tl_text_dir / a["rel_path"] for a in preview["actions"]
                    if a["action"] in ("unlink", "restore")), None)
    assert changed is not None
    contents = changed.read_bytes() if changed.exists() else None
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_bytes(b"external edit")
    with pytest.raises(RuntimeError, match="external"):
        recover_interrupted_apply(store=store, archive_dir=cfg.archive_dir, tl_text_dir=cfg.tl_text_dir)
    if contents is None:
        changed.unlink()
    else:
        changed.write_bytes(contents)
    result = recover_interrupted_apply(store=store, archive_dir=cfg.archive_dir, tl_text_dir=cfg.tl_text_dir)
    assert result["state"] == "ROLLED_BACK"
    assert not scan_pending_apply_manifests(archive_dir=cfg.archive_dir, store=store)
    assert before == {p.relative_to(cfg.tl_text_dir).as_posix(): p.read_bytes()
                      for p in cfg.tl_text_dir.rglob("*.txt")}
    manifest = Path(pending[0]["manifest_path"])
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["state"] = "IN_PROGRESS"
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    assert recover_interrupted_apply(store=store, archive_dir=cfg.archive_dir,
                                     tl_text_dir=cfg.tl_text_dir)["state"] == "ROLLED_BACK"


def test_corrupt_manifest_and_invalid_utf8_retirement(rt07):
    cfg, root, store, _snap = rt07
    bad = cfg.tl_text_dir / "Bad.txt"
    bad.write_bytes(b"key=value\xff\n")
    candidate = DuplicateCandidate("Bad.txt", 1, "key=value", hashlib.sha256(b"key=value").hexdigest(),
                                   "key", "hash", "value", "0_MasterDB/Items.txt")
    result = archive_duplicates(store=store, tl_root=root, tl_text_dir=cfg.tl_text_dir,
                                archive_root=cfg.archive_dir, run_id="empty", candidates=[candidate])
    assert result.files_modified == 0 and bad.read_bytes().endswith(b"\xff\n")
    assert not (cfg.archive_dir / "empty").exists()
    manifest = cfg.archive_dir / "broken" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"{\xff")
    assert scan_pending_apply_manifests(archive_dir=cfg.archive_dir, store=store)[0]["state"] == "CORRUPT"
    with pytest.raises(RuntimeError, match="corrupt"):
        recover_interrupted_apply(store=store, archive_dir=cfg.archive_dir, tl_text_dir=cfg.tl_text_dir)
    with pytest.raises(InterruptedApplyError):
        _apply(cfg, root, store)


def test_staged_deletions_match_live_simulation(rt07):
    cfg, root, store, _snap = rt07
    _mark(store)
    _apply(cfg, root, store)
    (cfg.tl_text_dir / "ignored.zip").write_bytes(b"not loaded")
    (cfg.tl_text_dir / "scoped.txt").write_text("#set level 1\nScoped=Value\n#unset level 1\n", encoding="utf-8")
    store.conn.execute("UPDATE translations SET status='SEEDED'")
    store.conn.commit()
    dry = export_translations(store=store, tl_root=root, tl_text_dir=cfg.tl_text_dir,
                              staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir, dry_run=True)
    stage = export_translations(store=store, tl_root=root, tl_text_dir=cfg.tl_text_dir,
                                staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir, stage=True)
    manifest = json.loads((cfg.staging_dir / "stage_manifest.json").read_text(encoding="utf-8"))
    removed = set(manifest["removed_managed_files"])
    assert removed and dry.orphans_pruned == stage.orphans_pruned == len(removed)
    db_before = hashlib.sha256(cfg.workspace_db_path.read_bytes()).hexdigest()
    overlay = {rel: (cfg.staging_dir / rel).read_text(encoding="utf-8") for rel in manifest["planned_files"]}
    before = simulate_xuat_load(cfg.tl_text_dir)
    projected = simulate_xuat_load(cfg.tl_text_dir, overlay_files=overlay, remove_rel_paths=removed)
    assert projected.skipped_zip_files == ["ignored.zip"]
    assert projected.skipped_scoped_entries > 0
    diff = diff_effective_maps(before, projected)
    assert diff["removed_keys"] > 0
    assert hashlib.sha256(cfg.workspace_db_path.read_bytes()).hexdigest() == db_before
    applied = _apply(cfg, root, store)
    live = simulate_xuat_load(cfg.tl_text_dir)
    assert applied.orphans_pruned == len(removed)
    assert projected.collapsed_map == live.collapsed_map
    assert diff == diff_effective_maps(before, live)
    undo_run(store=store, tl_text_dir=cfg.tl_text_dir, archive_dir=cfg.archive_dir, force=True)


def test_undo_preserves_unmanaged_ownership(rt07):
    cfg, root, store, _snap = rt07
    _mark(store)
    _apply(cfg, root, store)
    rel = store.conn.execute("SELECT rel_path FROM managed_files ORDER BY rel_path LIMIT 1").fetchone()[0]
    store.conn.execute("DELETE FROM managed_files WHERE rel_path=?", (rel,))
    store.conn.commit()
    original = (cfg.tl_text_dir / rel).read_bytes()
    run = _apply(cfg, root, store, force_overwrite_manual=True)
    manifest = json.loads((cfg.archive_dir / run.run_id / "manifest.json").read_text(encoding="utf-8"))
    assert any(x["rel_path"] == rel and not x["was_managed"] for x in manifest["updated_managed_files"])
    undo_run(store=store, tl_text_dir=cfg.tl_text_dir, archive_dir=cfg.archive_dir, force=True)
    assert (cfg.tl_text_dir / rel).read_bytes() == original
    assert store.conn.execute("SELECT 1 FROM managed_files WHERE rel_path=?", (rel,)).fetchone() is None


def test_v3_cli_pipeline(synthetic_env, v3_glossary_factory, tmp_path, capsys, monkeypatch):
    cfg, derived, root = synthetic_env
    monkeypatch.setenv("MIMI_WORKPACK_DIR", str(cfg.workpack_dir))
    monkeypatch.setenv("MIMI_REPORTS_DIR", str(cfg.reports_dir))
    for path in cfg.tl_text_dir.rglob("*.txt"):
        path.unlink()
    glossary = _glossary(v3_glossary_factory)
    config = tmp_path / "cli.json"
    config.write_text(json.dumps({k: str(getattr(cfg, k)) for k in
                                  ("workpack_dir", "staging_dir", "archive_dir", "reports_dir")}), encoding="utf-8")
    args = ["--json", "--config", str(config), "--glossary-profile", GLOSSARY_PROFILE_V3,
            "--glossary-path", str(glossary), "--derived-db", str(derived),
            "--tl-root", str(root), "--workspace-db", str(cfg.workspace_db_path)]

    def invoke(*command):
        code = cli.main([*args, *command])
        output = json.loads(capsys.readouterr().out)
        assert code == 0, output
        return output

    invoke("run", "--backend", "prepare", "--category", "Items", "--limit", "5")
    invoke("index-tl")
    invoke("seed")
    packs = list((cfg.workpack_dir / "workpacks").rglob("*.workpack.json"))
    assert packs
    responses = cfg.workpack_dir / "responses"
    responses.mkdir(parents=True, exist_ok=True)
    for path in packs:
        pack = json.loads(path.read_text(encoding="utf-8"))
        response = {"workpack_id": pack["workpack_id"], "binding_sha256": pack["binding_sha256"],
                    "translations": [{"entry_id": e["entry_id"], "en": f"Test Item {i + 1}"}
                                     for i, e in enumerate(pack["entries"])]}
        (responses / (pack["workpack_id"] + ".json")).write_text(json.dumps(response), encoding="utf-8")
    invoke("finish")
    invoke("export", "--dry-run")
    invoke("export", "--stage")
    before = cfg.workspace_db_path.read_bytes()
    invoke("effective-map", "--staged")
    assert cfg.workspace_db_path.read_bytes() == before
    invoke("export", "--apply")
    invoke("sync-edits")
    assert invoke("undo", "--list")["pending_interrupted_runs"] == []
    args[args.index(str(glossary))] = str(tmp_path / "missing.json")
    invoke("undo", "--latest", "--force")
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM glossary_terms").fetchone()[0] == 0


@pytest.mark.parametrize("flags", [
    ["--recover", "--list"], ["--recover", "--file", "x"], ["--dry-run", "--latest"],
])
def test_undo_flag_validation(flags):
    with pytest.raises(SystemExit) as error:
        cli.main(["undo", *flags])
    assert error.value.code == 2
