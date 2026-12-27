"""Headless subprocess adapter for Kyouka's `--update-master-db --json` CLI (v1.0.144+)."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mimi.config import MimiConfig

KYOUKA_ENTRYPOINT_NAME = "kyouka_asset_explorer.py"
KYOUKA_SCHEMA_VERSION = 1
KYOUKA_LOCK_TIMEOUT_SECONDS = 30
_STDERR_SNIPPET_MAX = 300
_REPARSE_ATTR = 0x0400

_SUCCESS_UPDATED_STATUSES = frozenset({"updated", "rebuilt_local"})
_SUCCESS_UNCHANGED_STATUSES = frozenset({"up_to_date", "offline_fallback"})
_ALL_CONTRACT_STATUSES = frozenset(
    {
        "up_to_date",
        "updated",
        "rebuilt_local",
        "offline_fallback",
        "update_available",
        "error",
        "cancelled",
    }
)


@dataclass(frozen=True, slots=True)
class KyoukaSyncResult:
    attempted: bool
    status: str
    updated: bool = False
    provider: str | None = None
    previous_truth_version: str | None = None
    truth_version: str | None = None
    previous_sha256: str | None = None
    sha256: str | None = None
    db_path: str | None = None
    application_version: str | None = None
    elapsed_ms: int = 0
    warnings: tuple[str, ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "status": self.status,
            "updated": self.updated,
            "provider": self.provider,
            "previous_truth_version": self.previous_truth_version,
            "truth_version": self.truth_version,
            "previous_sha256": self.previous_sha256,
            "sha256": self.sha256,
            "db_path": self.db_path,
            "application_version": self.application_version,
            "elapsed_ms": self.elapsed_ms,
            "warnings": list(self.warnings),
            "error": self.error,
        }


def _is_reparse_or_symlink(path: Path) -> bool:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_ATTR)


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON key in Kyouka output: {key!r}")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant in Kyouka output: {token!r}")


def _parse_kyouka_json_strict(stdout: str) -> dict[str, Any]:
    raw = stdout.strip()
    if not raw:
        raise ValueError("Kyouka CLI returned empty stdout (expected a single JSON object)")
    parsed = json.loads(
        raw,
        object_pairs_hook=_unique_json_pairs,
        parse_constant=_reject_nonfinite,
    )
    if not isinstance(parsed, dict):
        raise ValueError(f"Kyouka CLI stdout must be a JSON object, got {type(parsed).__name__}")
    if "\\u" in raw or "\\U" in raw:
        try:
            json.dumps(parsed, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Kyouka CLI JSON output contains unpaired surrogate code point") from exc
    sver = parsed.get("schema_version")
    if type(sver) is not int or sver != KYOUKA_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported Kyouka CLI schema_version={sver!r} (expected {KYOUKA_SCHEMA_VERSION})"
        )
    status = parsed.get("status")
    if type(status) is not str or status not in _ALL_CONTRACT_STATUSES:
        raise ValueError(f"Unknown Kyouka CLI status={status!r}")
    if type(parsed.get("updated")) is not bool:
        raise ValueError("Kyouka CLI 'updated' field must be a boolean")
    warnings_raw = parsed.get("warnings", [])
    if type(warnings_raw) is not list or any(type(item) is not str for item in warnings_raw):
        raise ValueError("Kyouka CLI 'warnings' field must be a list of strings")
    err_raw = parsed.get("error")
    if err_raw is not None and type(err_raw) is not str:
        raise ValueError("Kyouka CLI 'error' field must be a string or null")
    required_strings = {"provider", "db_path", "application_version"}
    nullable_strings = {"previous_truth_version", "truth_version", "rsa_signature_status", "aes_gcm_status"}
    hashes = {"previous_sha256", "sha256", "adapter_contract_sha256"}
    integers = {"adapter_schema_version", "table_count"}
    fields = required_strings | nullable_strings | hashes | integers | {
        "schema_version", "status", "updated", "warnings", "error",
    }
    if parsed.keys() != fields:
        raise ValueError(f"Kyouka CLI v1 field mismatch: {sorted(fields ^ parsed.keys())}")
    for key in required_strings:
        if not isinstance(parsed[key], str) or not parsed[key].strip():
            raise ValueError(f"Kyouka CLI {key!r} must be a nonempty string")
    for key in nullable_strings:
        if parsed[key] is not None and type(parsed[key]) is not str:
            raise ValueError(f"Kyouka CLI {key!r} must be a string or null")
    for key in integers:
        val = parsed[key]
        if val is not None and (type(val) is not int or val < 0):
            raise ValueError(f"Kyouka CLI {key!r} must be a non-negative integer or null")
    for key in hashes:
        val = parsed[key]
        if val is not None and (type(val) is not str or not re.fullmatch("[0-9a-f]{64}", val)):
            raise ValueError(f"Kyouka CLI invalid {key}")
    if status in _SUCCESS_UPDATED_STATUSES | _SUCCESS_UNCHANGED_STATUSES and parsed["sha256"] is None:
        raise ValueError(f"Kyouka CLI {status} requires sha256")
    return parsed


def _resolve_kyouka_root(cfg: MimiConfig) -> Path:
    if cfg.kyouka_sync.kyouka_root is not None:
        return cfg.kyouka_sync.kyouka_root
    fallback_dir = cfg.derived_db_path.parent
    if (fallback_dir / KYOUKA_ENTRYPOINT_NAME).exists():
        return fallback_dir
    raise FileNotFoundError(
        "kyouka_sync.kyouka_root is not configured and "
        f"{KYOUKA_ENTRYPOINT_NAME} was not found in {fallback_dir}"
    )


def _is_usable_python_file(path: Path) -> bool:
    """Return True if path resolves to an existing file (allows POSIX venv symlinks & Windows shims)."""
    try:
        return path.exists() and path.is_file()
    except OSError:
        return False


def _resolve_python_executable(cfg: MimiConfig, root_dir: Path) -> str:
    explicit = cfg.kyouka_sync.python_executable.strip()
    if explicit:
        explicit_path = Path(explicit)
        if explicit_path.is_absolute() or "/" in explicit or "\\" in explicit:
            if not _is_usable_python_file(explicit_path):
                raise FileNotFoundError(
                    f"Configured kyouka_sync.python_executable is missing or not a file: {explicit}"
                )
            return str(explicit_path)
        found = shutil.which(explicit)
        if not found:
            raise FileNotFoundError(
                f"Configured kyouka_sync.python_executable command not found on PATH: {explicit}"
            )
        return found

    venv_candidates = (
        root_dir / ".venv" / "Scripts" / "python.exe",
        root_dir / ".venv" / "bin" / "python",
    )
    for cand in venv_candidates:
        if _is_usable_python_file(cand):
            return str(cand)
    return sys.executable


def _norm_compare_path(raw: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(raw)))


def _bounded_snippet(text: str) -> str:
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= _STDERR_SNIPPET_MAX:
        return cleaned
    return cleaned[: _STDERR_SNIPPET_MAX - 3] + "..."


def _handle_failure(cfg: MimiConfig, msg: str, *, elapsed_ms: int) -> KyoukaSyncResult:
    if cfg.kyouka_sync.on_error == "fail":
        raise RuntimeError(msg)
    return KyoukaSyncResult(
        attempted=True,
        status="error",
        elapsed_ms=elapsed_ms,
        warnings=(msg,),
        error=msg,
    )


def sync_kyouka_master_db(
    cfg: MimiConfig,
    *,
    active_dispatch_id: str | None = None,
    enabled_override: bool | None = None,
    force: bool = False,
) -> KyoukaSyncResult:
    """Invoke Kyouka's headless `--update-master-db --json` CLI when opted in and safe.

    Never mutates `master_cdb_derived.db` directly, never uses `shell=True`, and skips
    whenever an active Mimi translation dispatch is open (even if `force=True`).
    """
    if enabled_override is False:
        return KyoukaSyncResult(attempted=False, status="skipped_flag")
    if not cfg.kyouka_sync.enabled and enabled_override is not True:
        return KyoukaSyncResult(attempted=False, status="disabled")
    if active_dispatch_id:
        return KyoukaSyncResult(
            attempted=False,
            status="skipped_active_dispatch",
            warnings=(
                f"Skipped Kyouka MasterDB update while active dispatch {active_dispatch_id} is open.",
            ),
        )

    t0 = time.perf_counter()
    try:
        root_dir = _resolve_kyouka_root(cfg)
        if not root_dir.exists() or _is_reparse_or_symlink(root_dir) or not root_dir.is_dir():
            raise FileNotFoundError(
                f"Kyouka root directory does not exist or is not a safe regular directory: {root_dir}"
            )
        entrypoint = root_dir / KYOUKA_ENTRYPOINT_NAME
        if not entrypoint.exists() or _is_reparse_or_symlink(entrypoint) or not entrypoint.is_file():
            raise FileNotFoundError(
                f"Kyouka CLI entrypoint missing or unsafe (must be a regular non-symlink file): {entrypoint}"
            )
        python_exe = _resolve_python_executable(cfg, root_dir)
    except OSError as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return _handle_failure(cfg, f"Kyouka sync setup failed: {exc}", elapsed_ms=elapsed_ms)

    argv = [
        python_exe,
        str(entrypoint),
        "--update-master-db",
        "--json",
        "--lock-timeout",
        str(KYOUKA_LOCK_TIMEOUT_SECONDS),
    ]
    if force:
        argv.append("--force")

    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    try:
        proc = subprocess.run(
            argv,
            cwd=str(root_dir),
            capture_output=True,
            timeout=cfg.kyouka_sync.timeout_seconds,
            shell=False,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return _handle_failure(
            cfg,
            f"Kyouka MasterDB update timed out after {cfg.kyouka_sync.timeout_seconds}s.",
            elapsed_ms=elapsed_ms,
        )
    except OSError as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return _handle_failure(
            cfg,
            f"Failed to launch Kyouka CLI ({python_exe}): {exc}",
            elapsed_ms=elapsed_ms,
        )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    raw_stderr = proc.stderr
    if isinstance(raw_stderr, bytes):
        stderr_text = raw_stderr.decode("utf-8", errors="replace")
    else:
        stderr_text = str(raw_stderr or "")
    stderr_snippet = _bounded_snippet(stderr_text)

    if proc.returncode == 130:
        raise KeyboardInterrupt("Kyouka MasterDB update was cancelled (exit 130).")

    if (
        proc.returncode == 2
        and "unrecognized arguments" in stderr_text
        and "--update-master-db" in stderr_text
    ):
        return _handle_failure(
            cfg,
            "Installed Kyouka version does not yet support --update-master-db; "
            "pull latest Kyouka (v1.0.144+) or disable kyouka_sync.",
            elapsed_ms=elapsed_ms,
        )

    raw_stdout = proc.stdout
    if isinstance(raw_stdout, bytes):
        try:
            stdout_text = raw_stdout.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            detail = f" (stderr: {stderr_snippet})" if stderr_snippet else ""
            return _handle_failure(
                cfg,
                f"Kyouka CLI returned non-UTF-8 stdout (exit {proc.returncode}): {exc}{detail}",
                elapsed_ms=elapsed_ms,
            )
    else:
        stdout_text = str(raw_stdout or "")

    try:
        payload = _parse_kyouka_json_strict(stdout_text)
    except ValueError as exc:
        detail = f" (stderr: {stderr_snippet})" if stderr_snippet else ""
        return _handle_failure(
            cfg,
            f"Kyouka CLI returned invalid JSON (exit {proc.returncode}): {exc}{detail}",
            elapsed_ms=elapsed_ms,
        )

    status = str(payload["status"])
    updated = bool(payload["updated"])
    if status == "cancelled":
        raise KeyboardInterrupt("Kyouka MasterDB update reported status='cancelled'.")

    if proc.returncode != 0 or status == "error":
        err_text = str(payload.get("error") or stderr_snippet or f"exit code {proc.returncode}")
        return _handle_failure(
            cfg,
            f"Kyouka MasterDB update failed (exit {proc.returncode}, status={status}): {err_text}",
            elapsed_ms=elapsed_ms,
        )

    if status == "update_available":
        return _handle_failure(
            cfg,
            "Kyouka CLI returned check-only status 'update_available' for an update run.",
            elapsed_ms=elapsed_ms,
        )
    if status in _SUCCESS_UPDATED_STATUSES and not updated:
        return _handle_failure(
            cfg,
            f"Kyouka CLI status={status!r} inconsistent with updated=False.",
            elapsed_ms=elapsed_ms,
        )
    if status in _SUCCESS_UNCHANGED_STATUSES and updated:
        return _handle_failure(
            cfg,
            f"Kyouka CLI status={status!r} inconsistent with updated=True.",
            elapsed_ms=elapsed_ms,
        )

    warnings: list[str] = list(payload.get("warnings") or ())
    returned_db_path = payload.get("db_path")
    if returned_db_path and _norm_compare_path(returned_db_path) != _norm_compare_path(cfg.derived_db_path):
        warnings.append(
            f"Kyouka updated {returned_db_path} but Mimi is configured to read {cfg.derived_db_path}; "
            "continuing with Mimi's configured derived_db_path."
        )

    return KyoukaSyncResult(
        attempted=True,
        status=status,
        updated=updated,
        provider=payload.get("provider"),
        previous_truth_version=payload.get("previous_truth_version"),
        truth_version=payload.get("truth_version"),
        previous_sha256=payload.get("previous_sha256"),
        sha256=payload.get("sha256"),
        db_path=returned_db_path,
        application_version=payload.get("application_version"),
        elapsed_ms=elapsed_ms,
        warnings=tuple(warnings),
        error=None,
    )
