"""Focused regression tests for Post-Slice 4 Audit Remediation Batch 1."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mimi.audit.auditor import audit_priconnere_tl
from mimi.config import NewlineStripConfig, ValidationConfig, load_config, load_lexicon
from mimi.db.store import WorkspaceStore
from mimi.extract.global_masterdb import compute_global_import_fingerprint
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.ops import capacity, manifest, protocol, reset
from mimi.skill.compiler import dotnet_replacement_to_en
from mimi.workpack.binding import WORKPACK_BINDING_META_PREFIX
from mimi.workpack.validator import _detect_wire_echo_leak
from mimi.xuat.archiver import undo_run

# ---------------------------------------------------------------------------
# M-P1-01: Wire echo detector parity & tag/fence/JP-exemption edge cases
# ---------------------------------------------------------------------------


def test_wire_echo_detector_catches_tagged_and_fenced_leaks_and_exempts_exact_jp() -> None:
    assert _detect_wire_echo_leak is protocol.detect_wire_echo_leak

    # Tagged / fenced wire leaks
    assert protocol.detect_wire_echo_leak("攻撃力アップ", '[FF0000]["batch","x"][-]') is not None
    assert protocol.detect_wire_echo_leak("回復する", '[-]["status","ok"]') is not None
    assert protocol.detect_wire_echo_leak("テスト", '```json\n[1, "hello"]\n```') is not None
    assert protocol.detect_wire_echo_leak("テスト", '<color%3D#FF0000>["rule","x"]</color>') is not None

    # Exact JP payload exemption (retaining interior tags)
    assert protocol.detect_wire_echo_leak('[-]["status","ok"]', '[-]["status","ok"]') is None
    assert protocol.detect_wire_echo_leak("毒", "[Poison]") is None
    assert protocol.detect_wire_echo_leak("テスト", "[1, 2]") is None


# ---------------------------------------------------------------------------
# M-P1-02: Undo unlink-before-restore, metadata-only files, and drift/dir guards
# ---------------------------------------------------------------------------


def test_undo_unlinks_metadata_only_and_rejects_dir_restore(tmp_path: Path) -> None:
    tl_root = tmp_path / "tl_root"
    tl_text = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    (tl_text / "0_MasterDB").mkdir(parents=True)
    archive_dir = tmp_path / "archive"
    db_path = tmp_path / "mimi.db"

    f_existing = tl_text / "0_MasterDB" / "a.txt"
    f_meta_only = tl_text / "0_MasterDB" / "meta_only.txt"
    f_existing.write_bytes(b"before\n")
    f_meta_only.write_bytes(b"created_after\n")
    before_sha = hashlib.sha256(b"before\n").hexdigest()

    run_id = "20261227T010203Z_undo_m1"
    run_dir = archive_dir / run_id
    (run_dir / "prev_managed" / "0_MasterDB").mkdir(parents=True)
    (run_dir / "prev_managed" / "0_MasterDB" / "a.txt").write_bytes(b"before\n")
    manifest_doc = {
        "schema_version": 2,
        "run_id": run_id,
        "action": "export",
        "state": "COMMITTED",
        "tl_root": str(tl_root),
        "tl_text_dir": str(tl_text.resolve()),
        "updated_managed_files": [
            {"rel_path": "0_MasterDB/a.txt", "pre_sha256": before_sha, "post_sha256": before_sha},
        ],
        "removed_managed_files": [
            {"rel_path": "0_MasterDB/meta_only.txt", "prev_existed": False},
        ],
        "archived_files": [],
        "archived_empty_files": [],
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest_doc), encoding="utf-8")

    with WorkspaceStore(db_path) as store:
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO archive_runs(run_id, action, tl_root, archive_path, status, files_written, created_at) "
                "VALUES (?, 'export', ?, ?, 'ACTIVE', 2, '2026-12-27T00:00:00Z')",
                (run_id, str(tl_root), str(run_dir)),
            )
        f_existing.write_bytes(b"drifted\n")
        with pytest.raises(RuntimeError, match="Destination hash mismatch"):
            undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive_dir, force=False)

        res = undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive_dir, force=True)
        assert res["reverted_managed_files"] == 2
        assert f_existing.read_bytes() == b"before\n"
        assert not f_meta_only.exists()

    # Forced metadata-only restore where destination is a directory fails during planning
    dir_run_id = "20261227T010204Z_undo_dir"
    dir_run = archive_dir / dir_run_id
    dir_run.mkdir(parents=True)
    (tl_text / "0_MasterDB" / "is_a_dir").mkdir(parents=True)
    (dir_run / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "run_id": dir_run_id,
                "action": "export",
                "state": "COMMITTED",
                "tl_root": str(tl_root),
                "tl_text_dir": str(tl_text.resolve()),
                "removed_managed_files": [{"rel_path": "0_MasterDB/is_a_dir", "prev_existed": False}],
                "archived_files": [],
                "archived_empty_files": [],
            }
        ),
        encoding="utf-8",
    )
    with WorkspaceStore(db_path) as store:
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO archive_runs(run_id, action, tl_root, archive_path, status, files_written, created_at) "
                "VALUES (?, 'export', ?, ?, 'ACTIVE', 1, '2026-12-27T00:00:01Z')",
                (dir_run_id, str(tl_root), str(dir_run)),
            )
        with pytest.raises(RuntimeError, match="Unexpected non-file"):
            undo_run(store=store, tl_text_dir=tl_text, archive_dir=archive_dir, run_id=dir_run_id, force=True)


# ---------------------------------------------------------------------------
# M-P1-04 & M-P1-06: Reset job verification, dispatch non-authority, >500 bindings
# ---------------------------------------------------------------------------


def _make_bound_worker_dir(run_dir: Path, run_id: str, worker_id: str) -> None:
    wdir = run_dir / worker_id
    wdir.mkdir(parents=True, exist_ok=True)
    assn = protocol.encode(
        {
            "version": protocol.PROTOCOL_VERSION_V2,
            "run_id": run_id,
            "worker_id": worker_id,
            "assignment_id": f"{run_id}_{worker_id}",
            "packs": [{"workpack_id": "wp_1"}],
        }
    )
    (wdir / "ASSIGNMENT.json").write_bytes(assn)
    (wdir / "worker.py").write_bytes(manifest._bind_agent_helper(Path(protocol.__file__).read_bytes(), assn))


def test_reset_jobs_ignores_outside_dispatch_and_mixed_or_forged_runs(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    outside_dir = tmp_path / "outside_control"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("keep", encoding="utf-8")

    tl_root = tmp_path / "tl"
    (tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text").mkdir(parents=True)
    cfg = load_config(
        project_root=proj,
        overrides={
            "priconne_tl_root": str(tl_root),
            "workspace_db_path": str(proj / "data" / "mimi.db"),
            "archive_dir": str(proj / "data" / "archive"),
            "workpack_dir": str(proj / "workspace"),
            "staging_dir": str(proj / "out" / "xuat"),
            "reports_dir": str(proj / "reports"),
            "ops": {"agent_jobs_dir": str(jobs_dir)},
        },
    )

    # Valid run
    valid_id = "20261227T010203Z_abcdef012345"
    _make_bound_worker_dir(jobs_dir / valid_id, valid_id, "w01")

    # Mixed run (valid w01 + unbound w02)
    mixed_id = "20261227T010204Z_112233445566"
    _make_bound_worker_dir(jobs_dir / mixed_id, mixed_id, "w01")
    (jobs_dir / mixed_id / "w02").mkdir(parents=True)
    (jobs_dir / mixed_id / "w02" / "PROMPT.txt").write_text("hi", encoding="utf-8")

    # Empty run dir
    empty_id = "20261227T010205Z_000000000000"
    (jobs_dir / empty_id).mkdir()

    # Dispatch manifest pointing outside jobs_dir
    dispatch_run = cfg.workpack_dir / "dispatch" / valid_id
    dispatch_run.mkdir(parents=True)
    (dispatch_run / "manifest.json").write_text(
        json.dumps({"run_id": valid_id, "agent_jobs_dir": str(outside_dir)}),
        encoding="utf-8",
    )

    # Seed >500 OPEN workpack bindings + 1 non-OPEN control
    with WorkspaceStore(cfg.workspace_db_path) as store:
        with store.transaction() as conn:
            for i in range(505):
                wid = f"wp_open_{i:04d}"
                conn.execute(
                    "INSERT INTO workpacks(workpack_id, category, batch_index, json_path, prompt_path, entry_count, status, created_at) "
                    "VALUES (?, 'Home', ?, 'a.json', 'a.md', 1, 'OPEN', '2026-12-27T00:00:00Z')",
                    (wid, i + 1),
                )
                if i < 502:
                    conn.execute(
                        "INSERT INTO meta(key, value) VALUES (?, '{}')",
                        (f"{WORKPACK_BINDING_META_PREFIX}{wid}",),
                    )
            conn.execute(
                "INSERT INTO workpacks(workpack_id, category, batch_index, json_path, prompt_path, entry_count, status, created_at) "
                "VALUES ('wp_closed', 'Home', 999, 'b.json', 'b.md', 1, 'VALIDATED', '2026-12-27T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, '{}')",
                (f"{WORKPACK_BINDING_META_PREFIX}wp_closed",),
            )

    res = reset.execute_reset(cfg, "jobs", interactive=False)
    assert res.ok
    assert not (jobs_dir / valid_id).exists()
    assert (jobs_dir / mixed_id).is_dir()
    assert (jobs_dir / empty_id).is_dir()
    assert (outside_dir / "keep.txt").is_file()
    assert res.db_cleared["open_workpacks"] == 505
    assert res.db_cleared["workpack_bindings"] == 502
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.get_meta(f"{WORKPACK_BINDING_META_PREFIX}wp_closed") == "{}"


# ---------------------------------------------------------------------------
# M-P2-01: WorkspaceStore.transaction rolls back on BaseException
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit])
def test_transaction_rolls_back_on_base_exception(tmp_path: Path, exc_type: type[BaseException]) -> None:
    db_path = tmp_path / "tx.db"
    with WorkspaceStore(db_path) as store:
        with pytest.raises(exc_type):
            with store.transaction() as conn:
                conn.execute("INSERT INTO meta(key, value) VALUES ('k_abort', 'v1')")
                raise exc_type()
        assert not store.conn.in_transaction
        store.set_meta("k_after", "v2")

    with WorkspaceStore(db_path) as store2:
        assert store2.get_meta("k_abort") == ""
        assert store2.get_meta("k_after") == "v2"


# ---------------------------------------------------------------------------
# M-P2-02: mimi.bat exit code propagation on Windows
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows batch launcher test")
def test_mimi_bat_propagates_exit_codes() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    bat = repo_root / "mimi.bat"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("MIMI_")}
    env["PYTHONUTF8"] = "1"
    p_ok = subprocess.run(["cmd.exe", "/c", str(bat), "--version"], cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=15)
    p_bad = subprocess.run(["cmd.exe", "/c", str(bat), "__invalid_subcmd__"], cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=15)
    assert p_ok.returncode == 0
    assert p_bad.returncode == 2


# ---------------------------------------------------------------------------
# M-P2-03: Escaped equals in audit_priconnere_tl
# ---------------------------------------------------------------------------


def _make_minimal_glossary(tmp_path: Path) -> ActiveGlossaryV4:
    return ActiveGlossaryV4(tmp_path, tmp_path, "a" * 64, {}, "", {"schema_version": 3, "entries": []})


def test_audit_ignores_escaped_equals_and_flags_unescaped(tmp_path: Path) -> None:
    gl = _make_minimal_glossary(tmp_path)
    tl_text = tmp_path / "Text"
    (tl_text / "0_MasterDB").mkdir(parents=True)
    (tl_text / "0_MasterDB" / "sample.txt").write_text(
        "Key1=ATK\\=100\nKey2%3DFoo=Bar%3DBaz\nBadKey=A=B\n",
        encoding="utf-8",
    )
    report = audit_priconnere_tl(tl_text_dir=tl_text, glossary=gl, val_config=ValidationConfig())
    assert report.entries_scanned == 2
    assert report.counts_by_category.get("SYNTAX_MALFORMED", 0) == 1


# ---------------------------------------------------------------------------
# M-P2-04: Global MasterDB import fingerprint includes newline_strip config
# ---------------------------------------------------------------------------


def test_global_import_fingerprint_tracks_newline_strip(tmp_path: Path) -> None:
    gl = _make_minimal_glossary(tmp_path)
    en_db = tmp_path / "en.db"
    jp_db = tmp_path / "jp.db"
    en_db.write_bytes(b"en")
    jp_db.write_bytes(b"jp")

    fp1 = compute_global_import_fingerprint(
        en_db_path=en_db,
        jp_ref_db_path=jp_db,
        source_tag="tag",
        snapshot_id=1,
        glossary=gl,
        exclude_fields=(),
        exclude_entries=("a", "b"),
        propagate_shared_keys=True,
        skip_semantic_drift=True,
        newline_strip=NewlineStripConfig(enabled=False, lhs_fields=("x", "y"), rhs_fields=("z",)),
    )
    fp_reordered = compute_global_import_fingerprint(
        en_db_path=en_db,
        jp_ref_db_path=jp_db,
        source_tag="tag",
        snapshot_id=1,
        glossary=gl,
        exclude_fields=(),
        exclude_entries=("b", "a"),
        propagate_shared_keys=True,
        skip_semantic_drift=True,
        newline_strip=NewlineStripConfig(enabled=False, lhs_fields=("y", "x"), rhs_fields=("z",)),
    )
    fp_toggled = compute_global_import_fingerprint(
        en_db_path=en_db,
        jp_ref_db_path=jp_db,
        source_tag="tag",
        snapshot_id=1,
        glossary=gl,
        exclude_fields=(),
        exclude_entries=("a", "b"),
        propagate_shared_keys=True,
        skip_semantic_drift=True,
        newline_strip=NewlineStripConfig(enabled=True, lhs_fields=("x", "y"), rhs_fields=("z",)),
    )
    assert fp1 == fp_reordered
    assert fp1 != fp_toggled


# ---------------------------------------------------------------------------
# M-P2-06 & M-P2-07: check_answer tag multiset + _u?(\d{6})_p\d+_ cohort parity
# ---------------------------------------------------------------------------


def test_check_answer_tag_multiset_and_cohort_unit_extraction() -> None:
    entry_multi = {
        "jp": "[FF0000]炎[-]の[00FF00]剣[-]",
        "placeholders": [],
        "tags": ["[FF0000]", "[-]", "[00FF00]", "[-]"],
    }
    assert protocol.check_answer(entry_multi, "[00FF00]Sword[-] of [FF0000]Flame[-]", protected=True) is None
    entry_single = {
        "jp": "[FF0000]炎[-]",
        "placeholders": [],
        "tags": ["[FF0000]", "[-]"],
    }
    with pytest.raises(ValueError, match="Preserve tags"):
        protocol.check_answer(entry_single, "[FF0000]Flame[-][-]", protected=True)

    assert capacity._pack_cohort_key({"workpack_id": "skills_u100601_p01_b01"}) == 100601
    assert capacity._pack_cohort_key({"workpack_id": "skills_100601_p01_b01"}) == 100601
    assert protocol._pack_unit_key({"workpack_id": "skills_u100601_p01_b01"}) == "100601"
    assert protocol._pack_unit_key({"workpack_id": "skills_100601_p01_b01"}) == "100601"
    assert protocol._pack_unit_key({"workpack_id": "skills_u100601_p01_b01", "unit_id": "100701"}) == "100701"
    assert protocol._pack_unit_key({"workpack_id": "skills_shared_b01"}) is None


# ---------------------------------------------------------------------------
# M-P2-09: Lexicon CRLF/CR normalization & LF hash pin
# ---------------------------------------------------------------------------


def test_load_lexicon_normalizes_crlf_and_cr(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    lex_lf = (repo_root / "config" / "mimi_lexicon.json").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(lex_lf).hexdigest() == "5b714de221b4d04e3bc14ad7e6af221d51a7d78819de30bd2d6250da7c3c12e8"

    crlf_path = tmp_path / "lex_crlf.json"
    cr_path = tmp_path / "lex_cr.json"
    crlf_path.write_bytes(lex_lf.replace(b"\n", b"\r\n"))
    cr_path.write_bytes(lex_lf.replace(b"\n", b"\r"))
    assert load_lexicon(crlf_path).digest == load_lexicon(cr_path).digest


# ---------------------------------------------------------------------------
# M-P2-10: dotnet_replacement_to_en single-pass without sentinel collision
# ---------------------------------------------------------------------------


def test_dotnet_replacement_to_en_single_pass_no_sentinel_collision() -> None:
    assert dotnet_replacement_to_en("$$100 ${1} $2 \x00MIMI_DOLLAR\x00") == "$100 {1} {2} \x00MIMI_DOLLAR\x00"


# ---------------------------------------------------------------------------
# M-P2-11: Removed require_clean_staged_validation inert flag
# ---------------------------------------------------------------------------


def test_removed_inert_require_clean_staged_validation_flag() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    defaults = json.loads((repo_root / "config" / "default_config.json").read_text(encoding="utf-8"))
    assert "require_clean_staged_validation" not in defaults

    cfg = load_config(overrides={"require_clean_staged_validation": False})
    assert not hasattr(cfg, "require_clean_staged_validation")
