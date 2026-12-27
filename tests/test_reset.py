"""Focused unit tests for Hard Delete / Reset (mimi reset & launcher Option 4)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from mimi.cli import main as cli_main
from mimi.config import MimiConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.ops import auto_flow, manifest, protocol, reset
from mimi.skill.state import skill_state_path
from mimi.workpack.binding import WORKPACK_BINDING_META_PREFIX
from mimi.xuat.ownership import MANAGED_ROOT


def _make_isolated_env(tmp_path: Path, *, with_agent_jobs_dir: bool = True) -> MimiConfig:
    """Create a fully isolated synthetic MimiConfig + directory tree under tmp_path."""
    proj_root = tmp_path / "mimi_repo"
    (proj_root / "config").mkdir(parents=True)
    (proj_root / "src").mkdir(parents=True)
    (proj_root / "tests").mkdir(parents=True)
    (proj_root / "docs").mkdir(parents=True)
    (proj_root / ".git").mkdir(parents=True)
    (proj_root / "local_config.json").write_text("{}", encoding="utf-8")
    (proj_root / "GlobalMasterData").mkdir(parents=True)
    (proj_root / "GlobalMasterData" / "keep.db").write_bytes(b"global")

    tl_root = tmp_path / "PriconneRe-TL"
    tl_text = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    tl_text.mkdir(parents=True)
    (tl_text / "Manual.txt").write_text("JP=EN\n", encoding="utf-8")
    managed_dir = tl_text / MANAGED_ROOT
    managed_dir.mkdir(parents=True)
    (managed_dir / "Units").mkdir(parents=True)
    (managed_dir / "Units" / "Pecorine.txt").write_text("// mimi:v1\nテスト=Test\n", encoding="utf-8")

    glossary_dir = tl_root / "docs" / "glossary"
    glossary_dir.mkdir(parents=True)
    (glossary_dir / "manifest.json").write_text('{"schema_version": 4, "files": {}}', encoding="utf-8")

    derived_db = tmp_path / "master_cdb_derived.db"
    sqlite3.connect(derived_db).close()

    jobs_dir = tmp_path / "agent_jobs"
    if with_agent_jobs_dir:
        jobs_dir.mkdir(parents=True)

    overrides: dict[str, Any] = {
        "derived_db_path": str(derived_db),
        "priconne_tl_root": str(tl_root),
        "workspace_db_path": str(proj_root / "data" / "mimi.db"),
        "archive_dir": str(proj_root / "data" / "archive"),
        "workpack_dir": str(proj_root / "workspace"),
        "staging_dir": str(proj_root / "out" / "xuat"),
        "reports_dir": str(proj_root / "reports"),
        "ops": {
            "agent_jobs_dir": str(jobs_dir) if with_agent_jobs_dir else None,
        },
    }
    return load_config(project_root=proj_root, overrides=overrides)


def _seed_workspace_db(cfg: MimiConfig) -> None:
    """Populate mimi.db with representative snapshot, entry, translation, workpack, managed, and archive rows."""
    with WorkspaceStore(cfg.workspace_db_path) as store:
        with store.transaction() as conn:
            conn.execute(
                """
                INSERT INTO snapshots(provider, game_version, db_path, db_sha256, entry_count, created_at)
                VALUES ('kyouka', '1.0.0', ?, 'abc', 1, '2026-12-22T00:00:00Z')
                """,
                (str(cfg.derived_db_path),),
            )
            snap_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.execute(
                """
                INSERT INTO entries(
                    entry_id, source_table, record_key, field_path, category, folder_name,
                    raw_jp, decoded_jp, source_sha256, first_snapshot_id, last_snapshot_id
                ) VALUES ('e1', 'unit_comments', '1', 'description', 'HomeScreen', 'Units',
                          'テスト', 'テスト', 'sha1', ?, ?)
                """,
                (snap_id, snap_id),
            )
            conn.execute(
                """
                INSERT INTO translations(entry_id, source_sha256, en_text, status, origin, updated_at)
                VALUES ('e1', 'sha1', 'Test', 'REVIEWED', 'agent', '2026-12-22T00:00:00Z')
                """
            )
            conn.execute(
                """
                INSERT INTO workpacks(workpack_id, category, batch_index, json_path, prompt_path, entry_count, status, created_at)
                VALUES ('wp_open', 'HomeScreen', 1, 'a.json', 'a.md', 1, 'OPEN', '2026-12-22T00:00:00Z'),
                       ('wp_done', 'HomeScreen', 2, 'b.json', 'b.md', 1, 'VALIDATED', '2026-12-22T00:00:00Z')
                """
            )
            conn.execute(
                """
                INSERT INTO workpack_items(workpack_id, entry_id, source_sha256)
                VALUES ('wp_open', 'e1', 'sha1'),
                       ('wp_done', 'e1', 'sha1')
                """
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?), (?, ?), (?, ?), (?, ?)",
                (
                    f"{WORKPACK_BINDING_META_PREFIX}wp_open", "{}",
                    f"{WORKPACK_BINDING_META_PREFIX}wp_done", "{}",
                    "workpack_latest_generation", '{"generation_id":"gen1"}',
                    "ops_receipt:v1:run1:wp_open", '{"ok":true}',
                ),
            )
            conn.execute(
                """
                INSERT INTO managed_files(rel_path, category, file_sha256, entry_count, last_run_id, updated_at)
                VALUES ('0_MasterDB/Units/Pecorine.txt', 'HomeScreen', 'fsha', 1, 'run_managed', '2026-12-22T00:00:00Z')
                """
            )
            conn.execute(
                """
                INSERT INTO archive_runs(run_id, action, tl_root, archive_path, status, files_written, created_at)
                VALUES ('run_managed', 'export', ?, 'arch1', 'ACTIVE', 1, '2026-12-22T00:00:00Z'),
                       ('run_unmanaged', 'archive', ?, 'arch2', 'ACTIVE', 0, '2026-12-22T00:00:00Z')
                """,
                (str(cfg.priconne_tl_root), str(cfg.priconne_tl_root)),
            )


def _seed_skill_state(cfg: MimiConfig) -> Path:
    sk = skill_state_path(cfg)
    sk.parent.mkdir(parents=True, exist_ok=True)
    sk.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "groups": {},
                "summary": {"done_by_mimi": 12, "pending": 5},
            }
        ),
        encoding="utf-8",
    )
    return sk


def _seed_archives(cfg: MimiConfig) -> tuple[Path, Path]:
    arch = cfg.archive_dir
    managed_only = arch / "run_managed"
    managed_only.mkdir(parents=True)
    (managed_only / "manifest.json").write_text(
        json.dumps(
            {
                "state": "COMMITTED",
                "run_id": "run_managed",
                "tl_root": str(cfg.priconne_tl_root),
                "tl_text_dir": str(cfg.tl_text_dir.resolve()),
                "archived_files": [],
                "archived_empty_files": [],
            }
        ),
        encoding="utf-8",
    )
    unmanaged = arch / "run_unmanaged"
    (unmanaged / "originals").mkdir(parents=True)
    (unmanaged / "originals" / "Manual.txt").write_text("old", encoding="utf-8")
    (unmanaged / "manifest.json").write_text(
        json.dumps(
            {
                "state": "COMMITTED",
                "run_id": "run_unmanaged",
                "tl_root": str(cfg.priconne_tl_root),
                "tl_text_dir": str(cfg.tl_text_dir.resolve()),
                "archived_files": [{"rel_path": "Manual.txt"}],
                "archived_empty_files": [],
            }
        ),
        encoding="utf-8",
    )
    (arch / ".gitkeep").write_text("", encoding="utf-8")
    return managed_only, unmanaged


def _seed_jobs_and_staging(cfg: MimiConfig) -> dict[str, Path]:
    wp = cfg.workpack_dir
    run_id = "20261222T010203Z_abcdef012345"
    dispatch_run = wp / "dispatch" / run_id
    dispatch_run.mkdir(parents=True)
    assert cfg.ops.agent_jobs_dir is not None
    (dispatch_run / "manifest.json").write_text(
        json.dumps({"run_id": run_id, "agent_jobs_dir": str(cfg.ops.agent_jobs_dir)}),
        encoding="utf-8",
    )
    (wp / "workpacks").mkdir(parents=True)
    (wp / "workpacks" / "wp_open.workpack.json").write_text("{}", encoding="utf-8")
    (wp / "responses").mkdir(parents=True)
    (wp / "responses" / "resp.json").write_text("{}", encoding="utf-8")
    (wp / "inbox").mkdir(parents=True)
    (wp / "inbox" / "bundle.zip").write_bytes(b"zip")
    dash = wp / "worker_dashboard.html"
    dash.write_text("<html></html>", encoding="utf-8")

    staged_master = cfg.staging_dir / MANAGED_ROOT
    staged_master.mkdir(parents=True)
    (staged_master / "Test.txt").write_text("a=b\n", encoding="utf-8")
    stage_manifest = cfg.staging_dir / "stage_manifest.json"
    stage_manifest.write_text("{}", encoding="utf-8")

    pointer = manifest.pointer(cfg)
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(json.dumps({"active": True, "run_id": run_id}), encoding="utf-8")

    # Verified Mimi job folder (bound ASSIGNMENT.json + worker.py SHA-256)
    verified_run_id = "20261223T010203Z_112233445566"
    job_verified = cfg.ops.agent_jobs_dir / verified_run_id
    (job_verified / "w01").mkdir(parents=True)
    assn_bytes = protocol.encode(
        {
            "version": protocol.PROTOCOL_VERSION_V2,
            "run_id": verified_run_id,
            "worker_id": "w01",
            "assignment_id": f"{verified_run_id}_w01",
            "packs": [{"workpack_id": "wp_open"}],
        }
    )
    (job_verified / "w01" / "ASSIGNMENT.json").write_bytes(assn_bytes)
    helper_bytes = Path(protocol.__file__).read_bytes()
    (job_verified / "w01" / "worker.py").write_bytes(
        manifest._bind_agent_helper(helper_bytes, assn_bytes)
    )

    # Unbound / malformed job folders (MUST be preserved as negatives)
    job_known = cfg.ops.agent_jobs_dir / run_id
    (job_known / "w01").mkdir(parents=True)
    (job_known / "w01" / "ASSIGNMENT.json").write_text("{}", encoding="utf-8")

    job_marked = cfg.ops.agent_jobs_dir / "20261221T112233Z_001122334455"
    (job_marked / "w01").mkdir(parents=True)
    (job_marked / "w01" / "PROMPT.txt").write_text("hi", encoding="utf-8")

    # Non-Mimi user file/folder that MUST be preserved
    unrelated_file = cfg.ops.agent_jobs_dir / "my_notes.txt"
    unrelated_file.write_text("keep me", encoding="utf-8")
    unrelated_dir = cfg.ops.agent_jobs_dir / "personal_backup"
    unrelated_dir.mkdir(parents=True)
    (unrelated_dir / "keep.txt").write_text("keep", encoding="utf-8")

    return {
        "dispatch_run": dispatch_run,
        "dashboard": dash,
        "staged_master": staged_master,
        "stage_manifest": stage_manifest,
        "pointer": pointer,
        "job_verified": job_verified,
        "job_known": job_known,
        "job_marked": job_marked,
        "unrelated_file": unrelated_file,
        "unrelated_dir": unrelated_dir,
    }


def _assert_readonly_assets_intact(cfg: MimiConfig) -> None:
    assert (cfg.project_root / "local_config.json").is_file()
    assert (cfg.project_root / "GlobalMasterData" / "keep.db").is_file()
    assert cfg.derived_db_path.is_file()
    assert cfg.resolved_glossary_path.is_dir()
    assert (cfg.resolved_glossary_path / "manifest.json").is_file()
    assert (cfg.tl_text_dir / "Manual.txt").is_file()


def test_scope_db_preserves_skill_state_by_default_and_prunes_managed_archives(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    sk = _seed_skill_state(cfg)
    managed_arch, unmanaged_arch = _seed_archives(cfg)
    pointer = manifest.pointer(cfg)
    pointer.write_text('{"active": true}', encoding="utf-8")
    wal = Path(f"{cfg.workspace_db_path}-wal")
    shm = Path(f"{cfg.workspace_db_path}-shm")
    journal = Path(f"{cfg.workspace_db_path}-journal")
    wal.write_bytes(b"w")
    shm.write_bytes(b"s")
    journal.write_bytes(b"j")

    res = reset.execute_reset(cfg, "db", interactive=False)
    assert res.ok
    assert not cfg.workspace_db_path.exists()
    assert not wal.exists()
    assert not shm.exists()
    assert not journal.exists()
    assert not pointer.exists()
    assert not managed_arch.exists()
    assert unmanaged_arch.is_dir()
    assert sk.is_file()
    assert (cfg.tl_text_dir / MANAGED_ROOT).is_dir()
    assert any("bootstrap_from_managed_tree" in n for n in res.notes)
    assert any("state.json is preserved" in n for n in res.notes)
    assert any("Preserved archive run run_unmanaged" in w for w in res.warnings)
    _assert_readonly_assets_intact(cfg)


def test_scope_db_include_skill_state_deletes_state_json(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    sk = _seed_skill_state(cfg)

    res = reset.execute_reset(cfg, "db", include_skill_state=True, interactive=False)
    assert res.ok
    assert not cfg.workspace_db_path.exists()
    assert not sk.exists()
    _assert_readonly_assets_intact(cfg)


def test_scope_db_sidecar_skipped_if_main_db_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    wal = Path(f"{cfg.workspace_db_path}-wal")
    wal.write_bytes(b"wal")

    orig_delete = reset._delete_target

    def fake_delete(target: reset.ResetTarget) -> tuple[str, str | None]:
        if target.path == cfg.workspace_db_path.resolve():
            return "error", "File locked or permission denied"
        return orig_delete(target)

    monkeypatch.setattr(reset, "_delete_target", fake_delete)
    res = reset.execute_reset(cfg, "db", interactive=False)
    assert not res.ok
    assert res.errors
    assert wal.is_file()
    assert any("Skipped sidecar" in w for w in res.warnings)


def test_scope_jobs_cleans_artifacts_and_open_rows_only(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    paths = _seed_jobs_and_staging(cfg)

    res = reset.execute_reset(cfg, "jobs", interactive=False)
    assert res.ok
    assert not paths["dispatch_run"].exists()
    assert not paths["dashboard"].exists()
    assert not paths["staged_master"].exists()
    assert not paths["stage_manifest"].exists()
    assert not paths["pointer"].exists()
    assert not paths["job_verified"].exists()
    assert paths["job_known"].is_dir()
    assert paths["job_marked"].is_dir()

    # Non-Mimi items in agent_jobs_dir and agent_jobs_dir itself remain
    assert cfg.ops.agent_jobs_dir is not None and cfg.ops.agent_jobs_dir.is_dir()
    assert paths["unrelated_file"].is_file()
    assert paths["unrelated_dir"].is_dir()

    # mimi.db & 0_MasterDB remain; only OPEN workpack queue & receipts cleared
    assert cfg.workspace_db_path.is_file()
    assert (cfg.tl_text_dir / MANAGED_ROOT / "Units" / "Pecorine.txt").is_file()
    assert res.db_cleared["open_workpacks"] == 1
    assert res.db_cleared["workpack_bindings"] == 1
    assert res.db_cleared["ops_receipts"] == 1
    assert res.db_cleared["latest_generation_cleared"] == 1

    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 1
        assert store.conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0] == 1
        assert store.conn.execute("SELECT COUNT(*) FROM managed_files").fetchone()[0] == 1
        assert store.conn.execute("SELECT COUNT(*) FROM archive_runs").fetchone()[0] == 2
        wps = [r[0] for r in store.conn.execute("SELECT workpack_id FROM workpacks").fetchall()]
        assert wps == ["wp_done"]
        wi = [r[0] for r in store.conn.execute("SELECT workpack_id FROM workpack_items").fetchall()]
        assert wi == ["wp_done"]
        assert store.conn.execute(
            "SELECT COUNT(*) FROM meta WHERE key = ?",
            (f"{WORKPACK_BINDING_META_PREFIX}wp_done",),
        ).fetchone()[0] == 1
        assert store.conn.execute(
            "SELECT COUNT(*) FROM meta WHERE key = ?",
            (f"{WORKPACK_BINDING_META_PREFIX}wp_open",),
        ).fetchone()[0] == 0
    _assert_readonly_assets_intact(cfg)


def test_scope_masterdb_requires_confirmation_and_clears_baseline(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    managed_arch, unmanaged_arch = _seed_archives(cfg)

    # Non-interactive without --yes MUST fail closed
    with pytest.raises(reset.ResetConfirmationError):
        reset.execute_reset(cfg, "masterdb", interactive=False, yes=False)
    assert (cfg.tl_text_dir / MANAGED_ROOT).is_dir()

    # Interactive empty Enter defaults to N (cancelled)
    cancelled = reset.execute_reset(
        cfg, "masterdb", interactive=True, yes=False, input_fn=lambda _q: "", echo_fn=lambda _m: None,
    )
    assert cancelled.cancelled
    assert (cfg.tl_text_dir / MANAGED_ROOT).is_dir()

    # Confirmed deletes ONLY 0_MasterDB, prunes export-only archive, and clears managed_files rows
    res = reset.execute_reset(cfg, "masterdb", interactive=False, yes=True)
    assert res.ok
    assert not (cfg.tl_text_dir / MANAGED_ROOT).exists()
    assert not managed_arch.exists()
    assert unmanaged_arch.is_dir()
    assert res.db_cleared["managed_files"] == 1
    assert res.db_cleared["archive_runs"] == 1
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM managed_files").fetchone()[0] == 0
        runs = [r[0] for r in store.conn.execute("SELECT run_id FROM archive_runs").fetchall()]
        assert runs == ["run_unmanaged"]
        assert store.conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0] == 1
    _assert_readonly_assets_intact(cfg)


def test_scope_all_full_clean_reset_keeps_gitkeep_and_readonly_assets(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    sk = _seed_skill_state(cfg)
    managed_arch, unmanaged_arch = _seed_archives(cfg)
    paths = _seed_jobs_and_staging(cfg)

    with pytest.raises(reset.ResetConfirmationError):
        reset.execute_reset(cfg, "all", interactive=False, yes=False)

    res = reset.execute_reset(cfg, "all", interactive=False, yes=True)
    assert res.ok
    assert not cfg.workspace_db_path.exists()
    assert not sk.exists()
    assert not (cfg.tl_text_dir / MANAGED_ROOT).exists()
    assert not managed_arch.exists()
    assert not unmanaged_arch.exists()
    assert (cfg.archive_dir / ".gitkeep").is_file()
    assert not paths["job_verified"].exists()
    assert paths["job_known"].is_dir()
    assert paths["job_marked"].is_dir()
    assert paths["unrelated_file"].is_file()
    _assert_readonly_assets_intact(cfg)


def test_dry_run_makes_zero_mutations(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    sk = _seed_skill_state(cfg)
    managed_arch, _ = _seed_archives(cfg)

    res = reset.execute_reset(cfg, "all", dry_run=True, interactive=False, yes=False)
    assert res.ok
    assert res.dry_run
    assert res.planned_targets
    assert cfg.workspace_db_path.is_file()
    assert sk.is_file()
    assert (cfg.tl_text_dir / MANAGED_ROOT).is_dir()
    assert managed_arch.is_dir()


def test_path_confinement_rejects_dangerous_targets(tmp_path: Path) -> None:
    cfg = _make_isolated_env(tmp_path)
    with pytest.raises(reset.ResetSafetyError):
        reset._assert_safe_delete_target(cfg.project_root, cfg, label="project root")
    with pytest.raises(reset.ResetSafetyError):
        reset._assert_safe_delete_target(cfg.project_root / "local_config.json", cfg, label="local_config")
    with pytest.raises(reset.ResetSafetyError):
        reset._assert_safe_delete_target(cfg.project_root / "GlobalMasterData", cfg, label="GlobalMasterData")
    with pytest.raises(reset.ResetSafetyError):
        reset._assert_safe_delete_target(cfg.derived_db_path, cfg, label="derived DB")
    with pytest.raises(reset.ResetSafetyError):
        reset._assert_safe_delete_target(cfg.resolved_glossary_path, cfg, label="glossary")
    with pytest.raises(reset.ResetSafetyError):
        reset._assert_safe_delete_target(Path(cfg.project_root.anchor), cfg, label="drive root")

    # Reject agent_jobs_dir set to project root or home directory
    bad_cfg = _make_isolated_env(tmp_path / "bad_jobs")
    bad_cfg.ops.agent_jobs_dir = Path.home()
    with pytest.raises(ValueError):
        reset.plan_reset(bad_cfg, "jobs")


def test_cli_reset_dry_run_json_and_confirm_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)
    cfg_file = tmp_path / "override.json"
    cfg_file.write_text(
        json.dumps(
            {
                "derived_db_path": str(cfg.derived_db_path),
                "priconne_tl_root": str(cfg.priconne_tl_root),
                "workspace_db_path": str(cfg.workspace_db_path),
                "archive_dir": str(cfg.archive_dir),
                "workpack_dir": str(cfg.workpack_dir),
                "staging_dir": str(cfg.staging_dir),
                "reports_dir": str(cfg.reports_dir),
                "glossary_v4": {"cache_dir": str(cfg.glossary_v4.cache_dir)},
                "ops": {"agent_jobs_dir": str(cfg.ops.agent_jobs_dir)},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    # Non-interactive --json without --scope -> exit 2
    code = cli_main(["--config", str(cfg_file), "--json", "reset"])
    assert code == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["error"] == "RESET_SCOPE_REQUIRED"

    # --dry-run --json -> exit 0, no deletion
    code = cli_main(["--config", str(cfg_file), "--json", "reset", "--scope", "all", "--dry-run"])
    assert code == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["dry_run"] is True
    assert dry_payload["planned_targets"]
    assert cfg.workspace_db_path.is_file()

    # Non-interactive masterdb without --yes -> exit 5 (fail closed)
    code = cli_main(["--config", str(cfg_file), "--json", "reset", "--scope", "masterdb"])
    assert code == 5
    conf_payload = json.loads(capsys.readouterr().out)
    assert conf_payload["error"] == "RESET_CONFIRMATION_REQUIRED"
    assert (cfg.tl_text_dir / MANAGED_ROOT).is_dir()

    # With --yes -> exit 0
    code = cli_main(["--config", str(cfg_file), "--json", "reset", "--scope", "masterdb", "--yes"])
    assert code == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["ok"] is True
    assert not (cfg.tl_text_dir / MANAGED_ROOT).exists()


def test_launcher_option_4_exits_cleanly_without_resync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = _make_isolated_env(tmp_path)
    _seed_workspace_db(cfg)

    sync_calls = 0

    def fake_auto_sync(_cfg: MimiConfig, **_kw: Any) -> dict[str, Any]:
        nonlocal sync_calls
        sync_calls += 1
        return {
            "game_version": "1.0.0",
            "db_short_sha": "deadbeef",
            "ordinary": {"pending": 0, "flagged": 0, "manual_review_deferred": 0},
            "skills": {"pending": 0, "held": 0},
            "total_done_by_mimi": 0,
            "total_pending": 0,
            "active_dispatch": None,
            "pending_interrupted_runs": [],
            "warnings": [],
        }

    # Inputs: "4" (Hard Delete / Reset menu), "1" (Delete mimi.db), "" (do NOT re-sync -> exit cleanly)
    answers = iter(["4", "1", ""])
    monkeypatch.setattr(auto_flow, "auto_sync", fake_auto_sync)
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))

    rc = auto_flow.run_launcher(cfg)
    assert rc == 0
    assert sync_calls == 1  # Did NOT immediately re-sync & recreate mimi.db
    assert not cfg.workspace_db_path.exists()
    out = capsys.readouterr().out
    assert "4. Hard Delete / Reset" in out
    assert "Reset (db) complete" in out
