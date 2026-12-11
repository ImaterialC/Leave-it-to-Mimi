"""Fail-closed configuration loader, path-safety guards, and atomic UTF-8 writes.

Adapted provenance (VENDOR.md):
- Reparse/symlink component guard adapted from Kyouka-Asset-Explorer-Beta
  `src/coneshell_v3.py` (@ 86e58796).
- Atomic UTF-8 temp-replace write adapted from Misora-Editor
  `core/text_encoding.py` (@ 29dc964).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.exit_codes import CorruptConfigError, PathSafetyError

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is forbidden: {value}")


def utc_quarantine_stamp() -> str:
    """Return a Windows-safe, colon-free microsecond UTC timestamp."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def is_reparse_or_symlink(path: Path) -> bool:
    """Return True if *path* is a POSIX symlink or Windows reparse point/junction."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def reject_link_components(path: Path) -> Path:
    """Reject any symlink or Windows reparse point along *path*'s segments."""
    abs_path = Path(os.path.abspath(os.fspath(path)))
    parts = abs_path.parts
    if not parts:
        raise PathSafetyError("Empty path is not permitted.", detail={"path": str(path)})

    current = Path(parts[0])
    for segment in parts[1:]:
        current = current / segment
        if is_reparse_or_symlink(current):
            raise PathSafetyError(
                f"Symlink or reparse point is forbidden in path: {current}",
                error_code="REPARSE_OR_SYMLINK_FORBIDDEN",
                detail={"path": str(abs_path), "blocked_component": str(current)},
            )
    return abs_path


def ensure_within_root(path: Path, root: Path) -> Path:
    """Verify *path* contains no links and resolves strictly inside *root*."""
    safe_root = reject_link_components(root).resolve()
    safe_target = reject_link_components(path).resolve()
    if not safe_target.is_relative_to(safe_root):
        raise PathSafetyError(
            f"Path escapes containment root: {safe_target} is outside {safe_root}",
            error_code="PATH_TRAVERSAL_BLOCKED",
            detail={"path": str(safe_target), "root": str(safe_root)},
        )
    return safe_target


def write_atomic_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: str = "\n",
) -> None:
    """Atomically write UTF-8 text via sibling temp file + fsync + os.replace."""
    safe_path = reject_link_components(path)
    safe_path.parent.mkdir(parents=True, exist_ok=True)

    fd, raw_tmp = tempfile.mkstemp(
        prefix=f".{safe_path.name}.",
        suffix=".tmp",
        dir=str(safe_path.parent),
    )
    tmp_path = Path(raw_tmp)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, safe_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _unique_quarantine_dest(directory: Path, base_name: str, token: str) -> Path:
    dest = directory / f"{base_name}.corrupt.{token}.bak"
    suffix_idx = 1
    while dest.exists():
        dest = directory / f"{base_name}.corrupt.{token}.{suffix_idx}.bak"
        suffix_idx += 1
    return dest


def quarantine_corrupt_file(
    path: Path,
    *,
    quarantine_dir: Path | None = None,
    in_place: bool = False,
    stamp: str | None = None,
) -> Path:
    """Quarantine a corrupt file using colon-free UTC `.corrupt.<UTC>.bak` naming.

    When *in_place* is False (required for tracked repo configs), the file is
    copied to *quarantine_dir* so the Git worktree is never mutated.
    """
    safe_src = reject_link_components(path)
    token = stamp or utc_quarantine_stamp()

    if in_place:
        dest = _unique_quarantine_dest(safe_src.parent, safe_src.name, token)
        os.replace(safe_src, dest)
        return dest

    raw_target_dir = (
        quarantine_dir if quarantine_dir is not None else safe_src.parent / "quarantine"
    )
    safe_target_dir = reject_link_components(raw_target_dir)
    safe_target_dir.mkdir(parents=True, exist_ok=True)
    dest = _unique_quarantine_dest(safe_target_dir, safe_src.name, token)
    shutil.copy2(safe_src, dest)
    return dest


def _try_quarantine_config(
    safe_path: Path,
    *,
    quarantine_dir: Path | None,
    in_place_quarantine: bool,
) -> tuple[Path | None, str | None]:
    try:
        dest = quarantine_corrupt_file(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place=in_place_quarantine,
        )
        return dest, None
    except (OSError, PathSafetyError) as exc:
        return None, str(exc)


def load_json_config(
    path: Path,
    *,
    quarantine_dir: Path | None = None,
    in_place_quarantine: bool = False,
) -> dict[str, Any]:
    """Load a JSON object config fail-closed, quarantining corrupt/unreadable files (Exit 6)."""
    try:
        safe_path = reject_link_components(path)
    except OSError as exc:
        raise CorruptConfigError(
            f"Failed to inspect configuration path {path}: {exc}",
            error_code="CONFIG_READ_ERROR",
            detail={"path": str(path), "os_error": str(exc)},
        ) from exc

    try:
        st = safe_path.lstat()
    except FileNotFoundError as exc:
        raise CorruptConfigError(
            f"Configuration file not found: {safe_path}",
            error_code="CONFIG_NOT_FOUND",
            detail={"path": str(safe_path)},
        ) from exc
    except OSError as exc:
        raise CorruptConfigError(
            f"Failed to stat configuration file {safe_path}: {exc}",
            error_code="CONFIG_READ_ERROR",
            detail={"path": str(safe_path), "os_error": str(exc)},
        ) from exc

    if not stat.S_ISREG(st.st_mode):
        raise CorruptConfigError(
            f"Configuration path is not a regular file: {safe_path}",
            error_code="CONFIG_NOT_REGULAR_FILE",
            detail={"path": str(safe_path)},
        )

    try:
        raw_text = safe_path.read_text(encoding="utf-8")
    except OSError as exc:
        quarantined, q_err = _try_quarantine_config(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place_quarantine=in_place_quarantine,
        )
        detail: dict[str, Any] = {
            "path": str(safe_path),
            "os_error": str(exc),
            "in_place": in_place_quarantine,
        }
        if quarantined is not None:
            detail["quarantined_path"] = str(quarantined)
        if q_err is not None:
            detail["quarantine_error"] = q_err
        raise CorruptConfigError(
            f"Failed to read configuration file {safe_path}: {exc}",
            error_code="CONFIG_READ_ERROR",
            detail=detail,
        ) from exc
    except UnicodeDecodeError as exc:
        quarantined, q_err = _try_quarantine_config(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place_quarantine=in_place_quarantine,
        )
        detail = {
            "path": str(safe_path),
            "in_place": in_place_quarantine,
        }
        if quarantined is not None:
            detail["quarantined_path"] = str(quarantined)
        if q_err is not None:
            detail["quarantine_error"] = q_err
        raise CorruptConfigError(
            f"Corrupt UTF-8 config quarantined to {quarantined}: {exc}",
            error_code="CORRUPT_CONFIG_JSON",
            detail=detail,
        ) from exc

    try:
        data = json.loads(
            raw_text,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        quarantined, q_err = _try_quarantine_config(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place_quarantine=in_place_quarantine,
        )
        detail = {
            "path": str(safe_path),
            "in_place": in_place_quarantine,
        }
        if quarantined is not None:
            detail["quarantined_path"] = str(quarantined)
        if q_err is not None:
            detail["quarantine_error"] = q_err
        raise CorruptConfigError(
            f"Corrupt JSON config quarantined to {quarantined}: {exc}",
            error_code="CORRUPT_CONFIG_JSON",
            detail=detail,
        ) from exc

    if not isinstance(data, dict):
        quarantined, q_err = _try_quarantine_config(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place_quarantine=in_place_quarantine,
        )
        detail = {
            "path": str(safe_path),
            "in_place": in_place_quarantine,
        }
        if quarantined is not None:
            detail["quarantined_path"] = str(quarantined)
        if q_err is not None:
            detail["quarantine_error"] = q_err
        raise CorruptConfigError(
            f"Config root must be a JSON object; quarantined to {quarantined}",
            error_code="CORRUPT_CONFIG_TYPE",
            detail=detail,
        )

    return data
