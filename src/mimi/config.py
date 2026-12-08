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
    token = stamp or utc_quarantine_stamp()

    if in_place:
        dest = _unique_quarantine_dest(path.parent, path.name, token)
        os.replace(path, dest)
        return dest

    target_dir = quarantine_dir if quarantine_dir is not None else path.parent / "quarantine"
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = _unique_quarantine_dest(target_dir, path.name, token)
    shutil.copy2(path, dest)
    return dest


def load_json_config(
    path: Path,
    *,
    quarantine_dir: Path | None = None,
    in_place_quarantine: bool = False,
) -> dict[str, Any]:
    """Load a JSON object config fail-closed, quarantining corrupt files (Exit 6)."""
    safe_path = reject_link_components(path)
    if not safe_path.is_file():
        raise CorruptConfigError(
            f"Configuration file not found: {safe_path}",
            error_code="CONFIG_NOT_FOUND",
            detail={"path": str(safe_path)},
        )

    try:
        raw_text = safe_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        quarantined = quarantine_corrupt_file(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place=in_place_quarantine,
        )
        raise CorruptConfigError(
            f"Corrupt JSON config quarantined to {quarantined}: {exc}",
            error_code="CORRUPT_CONFIG_JSON",
            detail={
                "path": str(safe_path),
                "quarantined_path": str(quarantined),
                "in_place": in_place_quarantine,
            },
        ) from exc

    if not isinstance(data, dict):
        quarantined = quarantine_corrupt_file(
            safe_path,
            quarantine_dir=quarantine_dir,
            in_place=in_place_quarantine,
        )
        raise CorruptConfigError(
            f"Config root must be a JSON object; quarantined to {quarantined}",
            error_code="CORRUPT_CONFIG_TYPE",
            detail={
                "path": str(safe_path),
                "quarantined_path": str(quarantined),
                "in_place": in_place_quarantine,
            },
        )

    return data
