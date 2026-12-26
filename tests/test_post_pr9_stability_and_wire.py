"""Regression tests for post-PR 9 GPT audit fixes (F-01, F-02, F-03, F-04, F-05, H-01)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mimi.config import NewlineStripConfig, load_config
from mimi.extract.global_masterdb import compute_global_import_fingerprint
from mimi.ops import auto_flow, health, manifest, wizard
from mimi.skill.state import STATE_SCHEMA_VERSION
from mimi.xuat import archiver
from test_pr5a_bossdesc_formatter import _make_glossary


def test_f01_scoped_hybrid_partial_finalize_is_rejected_without_closing_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config(project_root=tmp_path)
    cfg = replace(
        cfg,
        workspace_db_path=tmp_path / "data" / "mimi.db",
        workpack_dir=tmp_path / "workspace",
        staging_dir=tmp_path / "staging",
        archive_dir=tmp_path / "archive",
        reports_dir=tmp_path / "reports",
        priconne_tl_root=tmp_path / "tl",
    )
    gl = _make_glossary(tmp_path)
    run = {
        "run_id": "20261226T000000Z_deadbeef",
        "mode": "hybrid",
        "batches": [
            {"batch_id": "b01", "worker_ids": ["w01", "w02"], "packs": []},
            {"batch_id": "b02", "worker_ids": ["w03", "w04"], "packs": []},
        ],
        "workers": [
            {"worker_id": "w01", "batch_id": "b01", "packs": []},
            {"worker_id": "w02", "batch_id": "b01", "packs": []},
            {"worker_id": "w03", "batch_id": "b02", "packs": []},
            {"worker_id": "w04", "batch_id": "b02", "packs": []},
        ],
    }
    state = {"status": "PUBLISHED", "published": True}
    released = False

    def _fake_release(_cfg: Any) -> None:
        nonlocal released
        released = True

    monkeypatch.setattr(auto_flow, "_load_active_glossary", lambda _cfg: gl)
    monkeypatch.setattr(
        manifest,
        "get_pointer",
        lambda _cfg: {"active": True, "run_id": run["run_id"]},
    )
    monkeypatch.setattr(
        manifest,
        "load_run",
        lambda _cfg, _did=None: (tmp_path / "dispatch_dir", run, "a" * 64, dict(state)),
    )
    monkeypatch.setattr(wizard, "release", _fake_release)

    with pytest.raises(ValueError, match="Cannot combine --finalize-partial"):
        auto_flow.auto_collect_apply(cfg, worker_id="b01", finalize_partial=True)
    with pytest.raises(ValueError, match="Cannot combine --finalize-partial"):
        auto_flow.auto_collect_apply(cfg, lane="agent", finalize_partial=True)
    assert released is False


def test_f02_f03_f04_health_deep_bypasses_skill_cache_and_rejects_lone_surrogates(
    tmp_path: Path,
) -> None:
    # F-04: health._loads_strict must reject escaped lone surrogates like protocol.decode().
    with pytest.raises(UnicodeEncodeError):
        health._loads_strict(b'"\\ud800"')
    with pytest.raises(UnicodeEncodeError):
        health._loads_strict(b'"\\udc00"')
    assert health._loads_strict(b'"\\ud83d\\ude00"') == "\U0001f600"

    # F-03: deep=True must bypass _SKILL_STATE_CACHE even on same-size, same-mtime mutation.
    health.clear_health_caches()
    sk_path = tmp_path / "state.json"
    p1 = json.dumps(
        {
            "schema_version": STATE_SCHEMA_VERSION,
            "groups": {"g1": {"removed": False, "status": "PENDING"}},
        }
    )
    p2 = json.dumps(
        {
            "schema_version": STATE_SCHEMA_VERSION,
            "groups": {"g1": {"removed": False, "status": "FLAGGED"}},
        }
    )
    assert len(p1.encode("utf-8")) == len(p2.encode("utf-8"))

    sk_path.write_text(p1, encoding="utf-8")
    st1 = sk_path.stat()
    idx1 = health._load_skill_status_index_cached(sk_path, deep=False)
    assert idx1 is not None and idx1["g1"] == (False, "PENDING")

    sk_path.write_text(p2, encoding="utf-8")
    os.utime(sk_path, ns=(st1.st_atime_ns, st1.st_mtime_ns))

    idx_cached = health._load_skill_status_index_cached(sk_path, deep=False)
    assert idx_cached is not None and idx_cached["g1"] == (False, "PENDING")

    idx_deep = health._load_skill_status_index_cached(sk_path, deep=True)
    assert idx_deep is not None and idx_deep["g1"] == (False, "FLAGGED")

    # F-02: report explicitly labels cached vs verified deep mode.
    cfg = replace(
        load_config(project_root=tmp_path),
        workspace_db_path=tmp_path / "data" / "mimi.db",
        workpack_dir=tmp_path / "workspace",
    )
    rep_fast = health.inspect_dispatch_health(cfg, deep=False)
    rep_deep = health.inspect_dispatch_health(cfg, deep=True)
    assert rep_fast["deep"] is False and rep_fast["cache_mode"] == "cached"
    assert rep_deep["deep"] is True and rep_deep["cache_mode"] == "verified"


def test_f05_archiver_atomic_write_json_fsyncs_before_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    real_fsync = os.fsync
    real_replace = os.replace

    def _spy_fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def _spy_replace(src: Any, dst: Any) -> None:
        events.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", _spy_fsync)
    monkeypatch.setattr(os, "replace", _spy_replace)

    target = tmp_path / "manifest.json"
    archiver._atomic_write_json(target, {"state": "UNDO_IN_PROGRESS", "run_id": "r1"})
    assert "fsync" in events and "replace" in events
    assert events.index("fsync") < events.index("replace")
    assert json.loads(target.read_text(encoding="utf-8"))["state"] == "UNDO_IN_PROGRESS"


def test_h01_global_import_fingerprint_tracks_extraction_schema(tmp_path: Path) -> None:
    gl = _make_glossary(tmp_path)
    en_db = tmp_path / "en.db"
    en_db.write_bytes(b"sqlite-en-bytes")
    schema = tmp_path / "extraction_schema.json"
    schema.write_text('{"schema_version": 3, "tables": {}}', encoding="utf-8")

    fp1 = compute_global_import_fingerprint(
        en_db_path=en_db,
        jp_ref_db_path=None,
        source_tag="global_master.db_20230330",
        snapshot_id=1,
        glossary=gl,
        exclude_fields=(),
        propagate_shared_keys=True,
        skip_semantic_drift=True,
        newline_strip=NewlineStripConfig(),
        schema_path=schema,
    )
    schema.write_text('{"schema_version": 3, "tables": {"extra": {}}}', encoding="utf-8")
    fp2 = compute_global_import_fingerprint(
        en_db_path=en_db,
        jp_ref_db_path=None,
        source_tag="global_master.db_20230330",
        snapshot_id=1,
        glossary=gl,
        exclude_fields=(),
        propagate_shared_keys=True,
        skip_semantic_drift=True,
        newline_strip=NewlineStripConfig(),
        schema_path=schema,
    )
    fp_no_schema = compute_global_import_fingerprint(
        en_db_path=en_db,
        jp_ref_db_path=None,
        source_tag="global_master.db_20230330",
        snapshot_id=1,
        glossary=gl,
        exclude_fields=(),
        propagate_shared_keys=True,
        skip_semantic_drift=True,
        newline_strip=NewlineStripConfig(),
    )
    assert fp1["extraction_schema_sha256"] != fp2["extraction_schema_sha256"]
    assert fp1 != fp2
    assert fp_no_schema["extraction_schema_sha256"] == ""
