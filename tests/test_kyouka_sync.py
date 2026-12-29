"""Regression tests for Kyouka headless MasterDB auto-sync integration (#8)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mimi.cli import build_parser
from mimi.config import KyoukaSyncConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.extract.kyouka_sync import (
    KYOUKA_ENTRYPOINT_NAME,
    KyoukaSyncResult,
    sync_kyouka_master_db,
)
from mimi.ops import auto_flow


def _make_cfg(
    tmp_path: Path,
    *,
    enabled: bool = True,
    kyouka_root: Path | None = None,
    python_executable: str = "",
    timeout_seconds: int = 180,
    on_error: str = "warn_and_continue",
) -> Any:
    kroot = kyouka_root if kyouka_root is not None else (tmp_path / "kyouka")
    kroot.mkdir(parents=True, exist_ok=True)
    ep = kroot / KYOUKA_ENTRYPOINT_NAME
    if not ep.exists():
        ep.write_text("# stub kyouka entrypoint\n", encoding="utf-8")
    db_path = kroot / "master_cdb_derived.db"
    cfg = load_config(project_root=tmp_path)
    return replace(
        cfg,
        derived_db_path=db_path,
        workspace_db_path=tmp_path / "data" / "mimi.db",
        workpack_dir=tmp_path / "workspace",
        staging_dir=tmp_path / "staging",
        archive_dir=tmp_path / "archive",
        reports_dir=tmp_path / "reports",
        priconne_tl_root=tmp_path / "tl",
        kyouka_sync=KyoukaSyncConfig(
            enabled=enabled,
            kyouka_root=kroot,
            python_executable=python_executable,
            timeout_seconds=timeout_seconds,
            on_error=on_error,
        ),
    )


def _kyouka_payload_bytes(
    *,
    status: str = "up_to_date",
    updated: bool = False,
    db_path: str = "master_cdb_derived.db",
    previous_truth_version: str | None = "10071910",
    truth_version: str | None = "10071910",
    warnings: list[str] | None = None,
    error: str | None = None,
    extra: dict[str, Any] | None = None,
) -> bytes:
    obj: dict[str, Any] = {
        "schema_version": 1,
        "application_version": "1.0.144",
        "status": status,
        "updated": updated,
        "provider": "official_cdb",
        "db_path": db_path,
        "previous_truth_version": previous_truth_version,
        "truth_version": truth_version,
        "previous_sha256": "a" * 64,
        "sha256": "b" * 64,
        "adapter_schema_version": 3,
        "adapter_contract_sha256": "c" * 64,
        "table_count": 380,
        "rsa_signature_status": "skipped_by_config",
        "aes_gcm_status": "authenticated",
        "warnings": warnings if warnings is not None else [],
        "error": error,
    }
    if extra:
        obj.update(extra)
    return json.dumps(obj).encode("utf-8")


def test_kyouka_sync_config_defaults_and_validation(tmp_path: Path) -> None:
    cfg = load_config()
    assert cfg.kyouka_sync.enabled is False
    assert cfg.kyouka_sync.kyouka_root is None
    assert cfg.kyouka_sync.python_executable == ""
    assert cfg.kyouka_sync.timeout_seconds == 180
    assert cfg.kyouka_sync.on_error == "warn_and_continue"

    with pytest.raises(ValueError, match="kyouka_sync.enabled"):
        load_config(project_root=tmp_path, overrides={"kyouka_sync": {"enabled": "yes"}})
    with pytest.raises(ValueError, match="kyouka_sync.timeout_seconds"):
        load_config(project_root=tmp_path, overrides={"kyouka_sync": {"timeout_seconds": 4}})
    with pytest.raises(ValueError, match="kyouka_sync.timeout_seconds"):
        load_config(project_root=tmp_path, overrides={"kyouka_sync": {"timeout_seconds": 1801}})
    with pytest.raises(ValueError, match="kyouka_sync.on_error"):
        load_config(project_root=tmp_path, overrides={"kyouka_sync": {"on_error": "ignore"}})


def test_kyouka_sync_disabled_flag_and_active_dispatch_guards(tmp_path: Path) -> None:
    cfg_off = _make_cfg(tmp_path, enabled=False)
    res_off = sync_kyouka_master_db(cfg_off)
    assert res_off.attempted is False and res_off.status == "disabled"

    cfg_on = _make_cfg(tmp_path, enabled=True)
    res_skip = sync_kyouka_master_db(cfg_on, enabled_override=False)
    assert res_skip.attempted is False and res_skip.status == "skipped_flag"

    # Active dispatch blocks Kyouka sync even with force=True.
    res_active = sync_kyouka_master_db(cfg_on, active_dispatch_id="20261226T000000Z_abc", force=True)
    assert res_active.attempted is False
    assert res_active.status == "skipped_active_dispatch"
    assert any("20261226T000000Z_abc" in w for w in res_active.warnings)


def test_kyouka_sync_contract_outcomes_and_path_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_cfg(tmp_path, enabled=True)
    seen_calls: list[dict[str, Any]] = []

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen_calls.append({"argv": argv, "kwargs": kwargs})
        return subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=_kyouka_payload_bytes(
                status="updated",
                updated=True,
                db_path=str(cfg.derived_db_path),
                previous_truth_version="10071910",
                truth_version="10071920",
            ),
            stderr=b"[INFO] updated\n",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    res = sync_kyouka_master_db(cfg, force=True)
    assert res.attempted is True
    assert res.status == "updated"
    assert res.updated is True
    assert res.previous_truth_version == "10071910"
    assert res.truth_version == "10071920"
    assert res.warnings == ()
    assert seen_calls[0]["kwargs"]["shell"] is False
    assert "--update-master-db" in seen_calls[0]["argv"]
    assert "--json" in seen_calls[0]["argv"]
    assert "--force" in seen_calls[0]["argv"]

    # Path mismatch emits warning without adopting alternate path.
    other_db = tmp_path / "other" / "master_cdb_derived.db"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=_kyouka_payload_bytes(status="offline_fallback", updated=False, db_path=str(other_db)),
            stderr=b"",
        ),
    )
    res_mm = sync_kyouka_master_db(cfg)
    assert res_mm.status == "offline_fallback"
    assert any("configured to read" in w for w in res_mm.warnings)


def test_kyouka_sync_strict_utf8_surrogates_and_17key_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_warn = _make_cfg(tmp_path, enabled=True, on_error="warn_and_continue")

    # Non-UTF-8 stdout must be rejected strictly (no silent U+FFFD replacement).
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(args=argv, returncode=0, stdout=b"\xff\xfe", stderr=b""),
    )
    res_bad_utf8 = sync_kyouka_master_db(cfg_warn)
    assert res_bad_utf8.status == "error" and "non-UTF-8 stdout" in (res_bad_utf8.error or "")

    # Escaped lone surrogates must be rejected.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=b'{"schema_version":1,"status":"up_to_date","updated":false,"db_path":"\\ud800"}',
            stderr=b"",
        ),
    )
    res_sur = sync_kyouka_master_db(cfg_warn)
    assert res_sur.status == "error" and "surrogate" in (res_sur.error or "")

    # Bad table_count / adapter_schema_version types rejected.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=_kyouka_payload_bytes(extra={"table_count": "380"}),
            stderr=b"",
        ),
    )
    res_tc = sync_kyouka_master_db(cfg_warn)
    assert res_tc.status == "error" and "table_count" in (res_tc.error or "")


def test_kyouka_sync_error_policies_timeout_cancel_and_unsupported_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_warn = _make_cfg(tmp_path, enabled=True, on_error="warn_and_continue")
    cfg_fail = _make_cfg(tmp_path, enabled=True, on_error="fail")

    # Exit 130 cancels and stops cleanly via KeyboardInterrupt.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(args=argv, returncode=130, stdout=b"", stderr=b""),
    )
    with pytest.raises(KeyboardInterrupt):
        sync_kyouka_master_db(cfg_warn)

    # Exit 2 with unrecognized --update-master-db emits upgrade guidance.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            args=argv,
            returncode=2,
            stdout=b"",
            stderr=b"error: unrecognized arguments: --update-master-db",
        ),
    )
    res_old = sync_kyouka_master_db(cfg_warn)
    assert res_old.status == "error"
    assert res_old.error is not None and "v1.0.144+" in res_old.error

    # Timeout respects warn_and_continue vs fail.
    def _raise_timeout(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd=argv, timeout=180)

    monkeypatch.setattr(subprocess, "run", _raise_timeout)
    res_to = sync_kyouka_master_db(cfg_warn)
    assert res_to.status == "error" and "timed out" in (res_to.error or "")
    with pytest.raises(RuntimeError, match="timed out"):
        sync_kyouka_master_db(cfg_fail)

    # Duplicate JSON keys or check-only status rejected strictly.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=b'{"schema_version":1,"schema_version":1,"status":"up_to_date","updated":false}',
            stderr=b"",
        ),
    )
    res_dup = sync_kyouka_master_db(cfg_warn)
    assert res_dup.status == "error" and "Duplicate JSON key" in (res_dup.error or "")

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            args=argv,
            returncode=0,
            stdout=_kyouka_payload_bytes(status="update_available", updated=False),
            stderr=b"",
        ),
    )
    res_chk = sync_kyouka_master_db(cfg_warn)
    assert res_chk.status == "error" and "check-only" in (res_chk.error or "")


def test_auto_sync_order_extraction_toctou_and_launcher_ctrl_c(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_cfg(tmp_path, enabled=True)
    order: list[str] = []
    WorkspaceStore(cfg.workspace_db_path).close()

    def _fake_kyouka(
        _cfg: Any,
        *,
        active_dispatch_id: str | None = None,
        enabled_override: bool | None = None,
        force: bool = False,
    ) -> KyoukaSyncResult:
        order.append(f"kyouka:{active_dispatch_id}:{force}")
        return KyoukaSyncResult(attempted=True, status="up_to_date", updated=False, truth_version="10071920")

    def _stop_after_order(_cfg: Any) -> Any:
        order.append("glossary_load")
        raise RuntimeError("stop-test-after-order-check")

    monkeypatch.setattr(auto_flow, "scan_pending_apply_manifests", lambda **_kw: [])
    monkeypatch.setattr(auto_flow, "sync_kyouka_master_db", _fake_kyouka)
    monkeypatch.setattr(auto_flow, "_load_active_glossary", _stop_after_order)

    with pytest.raises(RuntimeError, match="stop-test-after-order-check"):
        auto_flow.auto_sync(cfg, check_kyouka=True)
    assert order == ["kyouka:None:False", "glossary_load"]

    # run_launcher handles startup KeyboardInterrupt (exit 130) cleanly without traceback.
    monkeypatch.setattr(
        auto_flow,
        "auto_sync",
        lambda *_a, **_kw: (_ for _ in ()).throw(KeyboardInterrupt("cancelled")),
    )
    assert auto_flow.run_launcher(cfg, check_kyouka=True) == 0

    # run_launcher runs check_kyouka=True once at startup, then lightweight summary refresh on redraw.
    sync_flags: list[bool] = []
    refresh_calls: list[int] = []

    def _fake_auto_sync(_cfg: Any, *, check_kyouka: bool = True, **_kw: Any) -> dict[str, Any]:
        sync_flags.append(check_kyouka)
        return {
            "game_version": "10071920",
            "db_short_sha": "deadbeef",
            "kyouka_sync": {"attempted": check_kyouka, "status": "up_to_date", "truth_version": "10071920"},
            "ordinary": {"pending": 0, "done_by_mimi": 0},
            "skills": {"pending": 0},
            "total_done_by_mimi": 0,
            "total_pending": 0,
            "active_dispatch": None,
            "pending_interrupted_runs": [],
            "warnings": [],
        }

    def _fake_refresh(_cfg: Any, prev: dict[str, Any]) -> dict[str, Any]:
        refresh_calls.append(1)
        return prev

    class _DummyServer:
        def __init__(self, _cfg: Any) -> None:
            pass

        def start(self) -> str:
            return "http://127.0.0.1:12345"

        def stop(self) -> None:
            pass

    inputs2 = iter(["3", "0"])
    monkeypatch.setattr(auto_flow, "auto_sync", _fake_auto_sync)
    monkeypatch.setattr(auto_flow, "_refresh_launcher_summary", _fake_refresh)
    monkeypatch.setattr(auto_flow.health, "DashboardHealthServer", _DummyServer)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs2))
    monkeypatch.setattr(auto_flow, "list_archive_runs", lambda _store: [])
    rc = auto_flow.run_launcher(cfg, check_kyouka=True)
    assert rc == 0
    assert sync_flags == [True]
    assert refresh_calls == [1]


def test_cli_kyouka_flags_parsing() -> None:
    parser = build_parser()
    ns1 = parser.parse_args(["auto-sync", "--no-kyouka-update"])
    assert ns1.no_kyouka_update is True and ns1.force_kyouka_update is False

    ns2 = parser.parse_args(["auto-sync", "--force-kyouka-update"])
    assert ns2.no_kyouka_update is False and ns2.force_kyouka_update is True

    ns3 = parser.parse_args(["launcher", "--no-kyouka-update"])
    assert ns3.no_kyouka_update is True

    with pytest.raises(SystemExit):
        parser.parse_args(["auto-sync", "--no-kyouka-update", "--force-kyouka-update"])
