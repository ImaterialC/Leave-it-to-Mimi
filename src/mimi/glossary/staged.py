"""Content-addressed staged activation and LKG pinning for Canonical Glossary v4."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .catalog import (
    CONTRACT_REVISION_V4,
    FILES,
    GLOSSARY_PROFILE_V4,
    SCHEMA_VERSION_V4,
    GlossaryV4Error,
    compute_tree_sha256,
    detect_git_revision,
    read_json,
    read_manifest,
)
from .units import ResolvedUnitsSnapshot, load_or_build_resolved_snapshot, resolve
from .validator import require_valid_tree


@dataclass(frozen=True, slots=True)
class ActiveGlossaryV4:
    active_dir: Path
    source_dir: Path
    tree_sha256: str
    file_sha256s: dict[str, str]
    upstream_git_rev: str
    rule_view_data: dict[str, Any]
    resolved_units: ResolvedUnitsSnapshot | None = None
    profile: str = GLOSSARY_PROFILE_V4
    contract_revision: int = CONTRACT_REVISION_V4
    schema_version: int = SCHEMA_VERSION_V4

    @property
    def sha256(self) -> str:
        return self.tree_sha256


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp_{path.name}_{uuid4().hex[:8]}"
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    with tmp.open("wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_glossary_pins(
    *,
    tree_sha: str,
    upstream_rev: str,
    pinned_tree_sha256: str,
    pinned_revision: str,
    path: str,
) -> None:
    if pinned_tree_sha256 and tree_sha != pinned_tree_sha256.strip().lower():
        raise GlossaryV4Error(
            f"Glossary v4 tree SHA mismatch: expected {pinned_tree_sha256}, got {tree_sha}",
            code="pinned_tree_mismatch",
            path=path,
        )
    if pinned_revision and upstream_rev and not upstream_rev.startswith(pinned_revision.strip().lower()):
        raise GlossaryV4Error(
            f"Glossary v4 git revision mismatch: expected {pinned_revision}, got {upstream_rev}",
            code="pinned_revision_mismatch",
            path=path,
        )


def _is_valid_revision_dir(rev_dir: Path, expected_tree_sha: str) -> bool:
    if not rev_dir.is_dir():
        return False
    try:
        cur_sha, _ = compute_tree_sha256(rev_dir)
        if cur_sha != expected_tree_sha:
            return False
        require_valid_tree(rev_dir)
        return True
    except GlossaryV4Error:
        return False


def stage_and_activate_glossary(
    source_dir: Path,
    *,
    cache_dir: Path,
    db_path: Path | None = None,
    pinned_tree_sha256: str = "",
    pinned_revision: str = "",
    reports_dir: Path | None = None,
) -> ActiveGlossaryV4:
    """Validate a staged copy of manifest + 9 domains (and optional DB resolve) before switching active.json.

    Retains the last working revision in active.json untouched if any file is missing or validation fails.
    """
    src = Path(source_dir).resolve()
    cdir = Path(cache_dir).resolve()
    cdir.mkdir(parents=True, exist_ok=True)

    # Validate manifest & compute digest on source first (rejects symlinks & co-located glossary.json)
    manifest_map = read_manifest(src)
    tree_sha, file_hashes = compute_tree_sha256(src)
    upstream_rev = detect_git_revision(src)

    _check_glossary_pins(
        tree_sha=tree_sha,
        upstream_rev=upstream_rev,
        pinned_tree_sha256=pinned_tree_sha256,
        pinned_revision=pinned_revision,
        path=str(src),
    )

    revisions_dir = cdir / "revisions"
    revisions_dir.mkdir(parents=True, exist_ok=True)
    target_rev_dir = revisions_dir / tree_sha
    active_pointer = cdir / "active.json"

    # Stage copy into temporary directory and validate BEFORE switching active pointer.
    staging_dir = cdir / f".staging_{uuid4().hex[:12]}"
    staging_dir.mkdir(parents=True, exist_ok=False)
    try:
        shutil.copyfile(src / "manifest.json", staging_dir / "manifest.json")
        for domain_key in FILES:
            fname = manifest_map[domain_key]
            shutil.copyfile(src / fname, staging_dir / fname)

        staged_sha, staged_hashes = compute_tree_sha256(staging_dir)
        if staged_sha != tree_sha:
            raise GlossaryV4Error("Source glossary mutated during staging copy", code="staging_drift")

        rule_data = require_valid_tree(staging_dir)

        resolved_snap: ResolvedUnitsSnapshot | None = None
        db_sha = ""
        if db_path is not None and Path(db_path).is_file():
            db_sha = _sha256_file(Path(db_path))
            # Dry-run resolve against staged directory before activating
            resolve(Path(db_path), staging_dir, glossary_sha256=tree_sha, db_sha256=db_sha)

        if _is_valid_revision_dir(target_rev_dir, tree_sha):
            shutil.rmtree(staging_dir, ignore_errors=True)
        else:
            pin_meta = {
                "profile": GLOSSARY_PROFILE_V4,
                "contract_revision": CONTRACT_REVISION_V4,
                "schema_version": SCHEMA_VERSION_V4,
                "tree_sha256": tree_sha,
                "file_sha256s": staged_hashes,
                "upstream_git_rev": upstream_rev,
                "source_dir": str(src),
                "validated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "validated_db_sha256": db_sha,
            }
            _atomic_write_json(staging_dir / "pin_meta.json", pin_meta)
            quarantine_dir: Path | None = None
            if target_rev_dir.exists() or target_rev_dir.is_symlink():
                quarantine_dir = revisions_dir / f".corrupt_{tree_sha[:12]}_{uuid4().hex[:8]}"
                try:
                    os.replace(target_rev_dir, quarantine_dir)
                except OSError:
                    if target_rev_dir.is_dir() and not target_rev_dir.is_symlink():
                        shutil.rmtree(target_rev_dir)
                    else:
                        target_rev_dir.unlink(missing_ok=True)
                    quarantine_dir = None
            try:
                try:
                    os.replace(staging_dir, target_rev_dir)
                except OSError:
                    if not target_rev_dir.is_dir():
                        shutil.copytree(staging_dir, target_rev_dir)
                    shutil.rmtree(staging_dir, ignore_errors=True)
                if not _is_valid_revision_dir(target_rev_dir, tree_sha):
                    raise GlossaryV4Error(
                        "Target Glossary v4 revision directory failed post-install verification",
                        code="revision_corrupt",
                        path=str(target_rev_dir),
                    )
            finally:
                if quarantine_dir is not None and quarantine_dir.exists():
                    shutil.rmtree(quarantine_dir, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    # Atomic pointer switch to verified immutable revision
    pointer_payload = {
        "profile": GLOSSARY_PROFILE_V4,
        "contract_revision": CONTRACT_REVISION_V4,
        "schema_version": SCHEMA_VERSION_V4,
        "tree_sha256": tree_sha,
        "file_sha256s": file_hashes,
        "upstream_git_rev": upstream_rev,
        "source_dir": str(src),
        "revision_dir": str(target_rev_dir),
        "activated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _atomic_write_json(active_pointer, pointer_payload)

    if db_path is not None and Path(db_path).is_file():
        resolved_snap = load_or_build_resolved_snapshot(
            Path(db_path),
            target_rev_dir,
            cache_dir=cdir,
            glossary_sha256=tree_sha,
            db_sha256=db_sha,
            reports_dir=reports_dir,
        )

    return ActiveGlossaryV4(
        active_dir=target_rev_dir,
        source_dir=src,
        tree_sha256=tree_sha,
        file_sha256s=file_hashes,
        upstream_git_rev=upstream_rev,
        rule_view_data=rule_data,
        resolved_units=resolved_snap,
    )


def load_active_glossary(
    *,
    source_dir: Path,
    cache_dir: Path,
    db_path: Path | None = None,
    pinned_tree_sha256: str = "",
    pinned_revision: str = "",
    reports_dir: Path | None = None,
    allow_stage: bool = True,
) -> ActiveGlossaryV4:
    """Load the active pinned v4 glossary revision, staging & validating source_dir when needed."""
    src = Path(source_dir).resolve()
    cdir = Path(cache_dir).resolve()
    active_pointer = cdir / "active.json"

    if allow_stage and src.is_dir():
        try:
            src_sha, _ = compute_tree_sha256(src)
        except GlossaryV4Error:
            src_sha = ""
        if active_pointer.is_file() and src_sha:
            ptr = read_json(active_pointer)
            rev_dir = Path(ptr.get("revision_dir", ""))
            live_rev = detect_git_revision(src) if pinned_revision else ""
            eff_rev = live_rev or str(ptr.get("upstream_git_rev") or "")
            _check_glossary_pins(
                tree_sha=src_sha,
                upstream_rev=eff_rev,
                pinned_tree_sha256=pinned_tree_sha256,
                pinned_revision=pinned_revision,
                path=str(src),
            )
            if (
                ptr.get("tree_sha256") == src_sha
                and rev_dir.is_dir()
                and (not pinned_revision or not live_rev or str(ptr.get("upstream_git_rev") or "") == live_rev)
            ):
                try:
                    cur_sha, file_hashes = compute_tree_sha256(rev_dir)
                except GlossaryV4Error:
                    cur_sha, file_hashes = "", {}
                if cur_sha == src_sha:
                    rule_data = require_valid_tree(rev_dir)
                    resolved_snap: ResolvedUnitsSnapshot | None = None
                    if db_path is not None and Path(db_path).is_file():
                        db_sha = _sha256_file(Path(db_path))
                        resolved_snap = load_or_build_resolved_snapshot(
                            Path(db_path),
                            rev_dir,
                            cache_dir=cdir,
                            glossary_sha256=cur_sha,
                            db_sha256=db_sha,
                            reports_dir=reports_dir,
                        )
                    return ActiveGlossaryV4(
                        active_dir=rev_dir,
                        source_dir=src,
                        tree_sha256=cur_sha,
                        file_sha256s=file_hashes,
                        upstream_git_rev=eff_rev or str(ptr.get("upstream_git_rev") or ""),
                        rule_view_data=rule_data,
                        resolved_units=resolved_snap,
                    )
        return stage_and_activate_glossary(
            src,
            cache_dir=cdir,
            db_path=db_path,
            pinned_tree_sha256=pinned_tree_sha256,
            pinned_revision=pinned_revision,
            reports_dir=reports_dir,
        )

    if not active_pointer.is_file():
        raise GlossaryV4Error(
            f"No active Glossary v4 revision in {cdir} and source_dir unavailable: {src}",
            code="no_active_glossary",
        )
    ptr = read_json(active_pointer)
    rev_dir = Path(ptr["revision_dir"])
    cur_sha, file_hashes = compute_tree_sha256(rev_dir)
    if cur_sha != ptr.get("tree_sha256"):
        raise GlossaryV4Error("Active Glossary v4 revision directory failed integrity check", code="active_corrupt")
    _check_glossary_pins(
        tree_sha=cur_sha,
        upstream_rev=str(ptr.get("upstream_git_rev") or ""),
        pinned_tree_sha256=pinned_tree_sha256,
        pinned_revision=pinned_revision,
        path=str(rev_dir),
    )
    rule_data = require_valid_tree(rev_dir)
    resolved_snap = None
    if db_path is not None and Path(db_path).is_file():
        db_sha = _sha256_file(Path(db_path))
        resolved_snap = load_or_build_resolved_snapshot(
            Path(db_path),
            rev_dir,
            cache_dir=cdir,
            glossary_sha256=cur_sha,
            db_sha256=db_sha,
            reports_dir=reports_dir,
        )
    return ActiveGlossaryV4(
        active_dir=rev_dir,
        source_dir=src,
        tree_sha256=cur_sha,
        file_sha256s=file_hashes,
        upstream_git_rev=str(ptr.get("upstream_git_rev") or ""),
        rule_view_data=rule_data,
        resolved_units=resolved_snap,
    )
