"""Safe Hard Delete / Reset engine for Leave-it-to-Mimi local testing."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.config import MimiConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.readonly import assert_workspace_not_aliasing_sources
from mimi.skill.state import load_skill_state, skill_state_path
from mimi.xuat.archiver import assert_archive_outside_tl_root
from mimi.xuat.ownership import MANAGED_ROOT

from . import manifest
from .protocol import lock as ops_lock

RESET_SCOPES: tuple[str, ...] = ("db", "jobs", "masterdb", "all")
DESTRUCTIVE_CONFIRM_SCOPES: frozenset[str] = frozenset({"masterdb", "all"})

_RUN_ID_DIR_RE = re.compile(r"^\d{8}T\d{6}Z_[0-9a-f]{12}$")
_WORKER_DIR_RE = re.compile(r"^[wb]\d{2,}$")
_WORKER_MARKER_FILES: tuple[str, ...] = ("ASSIGNMENT.json", "worker.py", "PROMPT.txt", "README_WORKER.md")
_SQLITE_SIDECAR_SUFFIXES: tuple[str, ...] = ("-wal", "-shm", "-journal")
_WORKPACK_ARTIFACT_CHILDREN: tuple[tuple[str, str], ...] = (
    ("dispatch", "dir"),
    ("workpacks", "dir"),
    ("responses", "dir"),
    ("inbox", "dir"),
    ("worker_dashboard.html", "file"),
)
_STAGING_ARTIFACT_CHILDREN: tuple[tuple[str, str], ...] = (
    (MANAGED_ROOT, "dir"),
    ("stage_manifest.json", "file"),
)


class ResetSafetyError(ValueError):
    """Raised when a reset target fails path confinement or anti-catastrophe validation."""


class ResetConfirmationError(RuntimeError):
    """Raised when a destructive reset scope is invoked non-interactively without --yes."""


@dataclass(slots=True)
class ResetTarget:
    kind: str  # "file" | "dir"
    label: str
    path: Path
    exists: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "path": str(self.path),
            "exists": self.exists,
        }


@dataclass(slots=True)
class ResetPlan:
    scope: str
    requires_confirmation: bool
    include_skill_state: bool
    targets: list[ResetTarget] = field(default_factory=list)
    db_actions: list[str] = field(default_factory=list)
    archive_run_ids_to_prune: list[str] = field(default_factory=list)
    preserved: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "requires_confirmation": self.requires_confirmation,
            "include_skill_state": self.include_skill_state,
            "targets": [t.to_dict() for t in self.targets],
            "db_actions": list(self.db_actions),
            "preserved": list(self.preserved),
            "notes": list(self.notes),
            "warnings": list(self.warnings),
        }


@dataclass(slots=True)
class ResetResult:
    scope: str
    dry_run: bool
    cancelled: bool = False
    removed: list[str] = field(default_factory=list)
    already_absent: list[str] = field(default_factory=list)
    db_cleared: dict[str, int] = field(default_factory=dict)
    preserved: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    planned_targets: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.cancelled

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "scope": self.scope,
            "dry_run": self.dry_run,
            "cancelled": self.cancelled,
            "ok": self.ok,
            "removed": list(self.removed),
            "already_absent": list(self.already_absent),
            "db_cleared": dict(self.db_cleared),
            "preserved": list(self.preserved),
            "notes": list(self.notes),
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }
        if self.dry_run:
            payload["planned_targets"] = list(self.planned_targets)
        return payload


def _is_dangerous_root(path: Path) -> bool:
    """Return True if path is a filesystem/drive root or the user's home directory."""
    resolved = path.resolve()
    if resolved == resolved.parent or len(resolved.parts) <= 1:
        return True
    try:
        if resolved == Path.home().resolve():
            return True
    except RuntimeError:
        pass
    return False


def _paths_overlap(a: Path, b: Path) -> bool:
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def _protected_never_delete_paths(cfg: MimiConfig) -> list[tuple[str, Path]]:
    root = cfg.project_root.resolve()
    items: list[tuple[str, Path]] = [
        ("local_config.json", root / "local_config.json"),
        ("GlobalMasterData/", root / "GlobalMasterData"),
        ("config/", root / "config"),
        ("src/", root / "src"),
        ("tests/", root / "tests"),
        ("docs/", root / "docs"),
        (".git/", root / ".git"),
        ("derived DB", cfg.derived_db_path),
        ("glossary dir", cfg.resolved_glossary_dir),
    ]
    if cfg.ref_master_db_path is not None:
        items.append(("ref_master DB", cfg.ref_master_db_path))
    if cfg.global_masterdb.en_db_path is not None:
        items.append(("Global EN DB", cfg.global_masterdb.en_db_path))
    if cfg.global_masterdb.jp_ref_db_path is not None:
        items.append(("Global JP ref DB", cfg.global_masterdb.jp_ref_db_path))
    return items


def _assert_safe_delete_target(target: Path, cfg: MimiConfig, *, label: str) -> Path:
    """Reject symlinks, filesystem roots, home directory, project root, or any protected asset."""
    if target.is_symlink():
        raise ResetSafetyError(f"Refusing to delete symlink for {label}: {target}")
    resolved = target.resolve()
    if _is_dangerous_root(resolved):
        raise ResetSafetyError(f"Refusing to delete root/home path for {label}: {resolved}")
    root = cfg.project_root.resolve()
    if resolved == root or root.is_relative_to(resolved):
        raise ResetSafetyError(f"Refusing to delete project root or ancestor for {label}: {resolved}")
    for prot_label, prot_path in _protected_never_delete_paths(cfg):
        if _paths_overlap(resolved, prot_path):
            raise ResetSafetyError(
                f"Refusing to delete {label} ({resolved}): overlaps protected {prot_label} ({prot_path.resolve()})."
            )
    return resolved


def _resolve_managed_masterdb_dir(cfg: MimiConfig) -> Path:
    """Strictly resolve <priconne_tl_root>/src/BepInEx/Translation/en/Text/0_MasterDB ONLY."""
    tl_root = cfg.priconne_tl_root
    if tl_root.is_symlink():
        raise ResetSafetyError(f"Refusing to reset 0_MasterDB under symlinked priconne_tl_root: {tl_root}")
    tl_root_res = tl_root.resolve()
    if _is_dangerous_root(tl_root_res):
        raise ResetSafetyError(f"Refusing to reset 0_MasterDB under root/home priconne_tl_root: {tl_root_res}")

    tl_text = cfg.tl_text_dir
    if tl_text.is_symlink():
        raise ResetSafetyError(f"Refusing to reset 0_MasterDB under symlinked Text dir: {tl_text}")
    tl_text_res = tl_text.resolve()
    if not tl_text_res.is_relative_to(tl_root_res):
        raise ResetSafetyError(
            f"Refusing to reset 0_MasterDB: Text dir {tl_text_res} is outside priconne_tl_root {tl_root_res}."
        )

    target = tl_text / MANAGED_ROOT
    if target.is_symlink():
        raise ResetSafetyError(f"Refusing to delete symlinked 0_MasterDB target: {target}")
    target_res = target.resolve()
    if (
        target.name != MANAGED_ROOT
        or target_res.name != MANAGED_ROOT
        or target_res.parent != tl_text_res
        or not target_res.is_relative_to(tl_root_res)
        or target_res == tl_text_res
        or target_res == tl_root_res
    ):
        raise ResetSafetyError(
            f"Refusing to delete {target_res}: must resolve to exact managed {MANAGED_ROOT} under {tl_text_res}."
        )
    if target_res.exists() and not target_res.is_dir():
        raise ResetSafetyError(f"Refusing to delete {target_res}: expected a directory, found non-directory.")
    _assert_safe_delete_target(target_res, cfg, label=MANAGED_ROOT)
    return target_res


def _discover_dispatch_records(cfg: MimiConfig) -> tuple[set[str], set[Path]]:
    """Collect known dispatch run_ids and any recorded external agent_jobs_dir roots."""
    run_ids: set[str] = set()
    extra_job_roots: set[Path] = set()
    dispatch_dir = cfg.workpack_dir.resolve() / "dispatch"
    if not dispatch_dir.is_dir() or dispatch_dir.is_symlink():
        return run_ids, extra_job_roots
    for child in sorted(dispatch_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.is_symlink():
            continue
        run_ids.add(child.name)
        mpath = child / "manifest.json"
        if mpath.is_file() and not mpath.is_symlink():
            try:
                doc = json.loads(mpath.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict):
                rid = doc.get("run_id")
                if isinstance(rid, str) and rid:
                    run_ids.add(rid)
                raw_jobs = doc.get("agent_jobs_dir")
                if isinstance(raw_jobs, str) and raw_jobs.strip():
                    extra_job_roots.add(Path(raw_jobs.strip()))
    return run_ids, extra_job_roots


def _is_verified_mimi_job_run_dir(child: Path, known_run_ids: set[str]) -> bool:
    """Return True only if child is a verified Mimi agent job run directory."""
    if not child.is_dir() or child.is_symlink():
        return False
    if child.name in known_run_ids:
        return True
    if not _RUN_ID_DIR_RE.fullmatch(child.name):
        return False
    try:
        entries = list(child.iterdir())
    except OSError:
        return False
    if not entries:
        return True
    for sub in entries:
        if sub.is_dir() and not sub.is_symlink() and _WORKER_DIR_RE.fullmatch(sub.name):
            if any((sub / marker).is_file() for marker in _WORKER_MARKER_FILES):
                return True
    return False


def _collect_agent_job_targets(
    cfg: MimiConfig,
    known_run_ids: set[str],
    extra_job_roots: set[Path],
) -> tuple[list[ResetTarget], list[str]]:
    """Find verified Mimi job run folders under ops.agent_jobs_dir without wiping unrelated files."""
    targets: list[ResetTarget] = []
    preserved: list[str] = []
    roots_to_scan: list[Path] = []
    seen_roots: set[Path] = set()

    candidates: list[Path | None] = [cfg.ops.agent_jobs_dir, *sorted(extra_job_roots)]
    for raw_root in candidates:
        if raw_root is None:
            continue
        validated = manifest.agent_jobs_root(cfg, raw_root)
        if validated is None:
            continue
        res = validated.resolve()
        if _is_dangerous_root(res) or res == cfg.project_root.resolve():
            raise ResetSafetyError(f"Refusing to scan dangerous agent_jobs_dir: {res}")
        if res not in seen_roots:
            seen_roots.add(res)
            roots_to_scan.append(res)

    for job_root in roots_to_scan:
        if not job_root.is_dir():
            continue
        for child in sorted(job_root.iterdir(), key=lambda p: p.name):
            if _is_verified_mimi_job_run_dir(child, known_run_ids):
                safe_child = _assert_safe_delete_target(child, cfg, label=f"agent job {child.name}")
                targets.append(
                    ResetTarget(
                        kind="dir",
                        label=f"Agent job folder ({child.name})",
                        path=safe_child,
                        exists=True,
                    )
                )
            else:
                preserved.append(f"Non-Mimi item in agent_jobs_dir (preserved): {child}")
    return targets, preserved


def _classify_archive_runs(
    cfg: MimiConfig,
    *,
    include_unmanaged_retirements: bool,
) -> tuple[list[ResetTarget], list[str], list[str], list[str]]:
    """Inspect archive_dir run directories and separate safe-to-prune runs from unmanaged backups."""
    archive_dir = cfg.archive_dir
    assert_archive_outside_tl_root(archive_dir, cfg.priconne_tl_root)
    if archive_dir.is_symlink():
        raise ResetSafetyError(f"Refusing to inspect symlinked archive_dir: {archive_dir}")
    archive_res = archive_dir.resolve()
    if _is_dangerous_root(archive_res):
        raise ResetSafetyError(f"Refusing to operate on dangerous archive_dir: {archive_res}")

    targets: list[ResetTarget] = []
    run_ids: list[str] = []
    preserved: list[str] = []
    warnings: list[str] = []

    if not archive_res.is_dir():
        return targets, run_ids, preserved, warnings

    tl_text_res = cfg.tl_text_dir.resolve()
    tl_root_res = cfg.priconne_tl_root.resolve()

    for child in sorted(archive_res.iterdir(), key=lambda p: p.name):
        if child.name == ".gitkeep":
            continue
        if child.is_symlink():
            preserved.append(f"Symlink in archive_dir (preserved): {child}")
            continue
        if include_unmanaged_retirements:
            safe_child = _assert_safe_delete_target(child, cfg, label=f"archive entry {child.name}")
            targets.append(
                ResetTarget(
                    kind="dir" if child.is_dir() else "file",
                    label=f"Archive entry ({child.name})",
                    path=safe_child,
                    exists=True,
                )
            )
            if child.is_dir():
                run_ids.append(child.name)
            continue

        if not child.is_dir():
            continue
        mp = child / "manifest.json"
        has_unmanaged_backups = False
        matches_tl = True
        rid = child.name
        if mp.is_file() and not mp.is_symlink():
            try:
                data = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                rid = str(data.get("run_id") or child.name)
                rec_text = data.get("tl_text_dir")
                rec_root = data.get("tl_root")
                if rec_text:
                    matches_tl = Path(str(rec_text)).resolve() == tl_text_res
                elif rec_root:
                    matches_tl = tl_text_res.is_relative_to(Path(str(rec_root)).resolve()) or (
                        Path(str(rec_root)).resolve() == tl_root_res
                    )
                if data.get("archived_files") or data.get("archived_empty_files"):
                    has_unmanaged_backups = True
        if (child / "originals").is_dir() and any((child / "originals").iterdir()):
            has_unmanaged_backups = True
        if (child / "empty_files").is_dir() and any((child / "empty_files").iterdir()):
            has_unmanaged_backups = True

        if not matches_tl:
            continue
        if has_unmanaged_backups:
            preserved.append(f"Archive with unmanaged retirement backups (preserved): {child}")
            warnings.append(
                f"Preserved archive run {rid} because it contains unmanaged duplicate-retirement backups. "
                "Use '--scope all' to clear all archives."
            )
            continue

        safe_child = _assert_safe_delete_target(child, cfg, label=f"archive manifest {rid}")
        targets.append(
            ResetTarget(
                kind="dir",
                label=f"0_MasterDB apply archive ({rid})",
                path=safe_child,
                exists=True,
            )
        )
        run_ids.append(rid)

    return targets, run_ids, preserved, warnings


def plan_reset(
    cfg: MimiConfig,
    scope: str,
    *,
    include_skill_state: bool = False,
) -> ResetPlan:
    """Build a strictly validated, read-only deletion plan for the requested reset scope."""
    if scope not in RESET_SCOPES:
        raise ValueError(f"Unsupported reset scope {scope!r}. Expected one of: {', '.join(RESET_SCOPES)}")

    assert_workspace_not_aliasing_sources(
        cfg.workspace_db_path,
        (
            cfg.derived_db_path,
            cfg.ref_master_db_path,
            cfg.resolved_glossary_dir,
            cfg.global_masterdb.en_db_path,
            cfg.global_masterdb.jp_ref_db_path,
        ),
    )

    plan = ResetPlan(
        scope=scope,
        requires_confirmation=scope in DESTRUCTIVE_CONFIRM_SCOPES,
        include_skill_state=include_skill_state or (scope == "all"),
    )
    seen_paths: set[Path] = set()

    def _add_target(kind: str, label: str, path: Path) -> None:
        safe = _assert_safe_delete_target(path, cfg, label=label)
        if safe in seen_paths:
            return
        seen_paths.add(safe)
        exists = safe.is_dir() if kind == "dir" else safe.is_file()
        plan.targets.append(ResetTarget(kind=kind, label=label, path=safe, exists=exists))

    db_path = cfg.workspace_db_path.resolve()
    pointer_path = manifest.pointer(cfg).resolve()
    sk_path = skill_state_path(cfg).resolve()
    masterdb_dir = _resolve_managed_masterdb_dir(cfg)

    # Scope 1: mimi.db (+ WAL/SHM/journal sidecars + ops pointer)
    if scope in ("db", "all"):
        _add_target("file", "Workspace DB (mimi.db)", db_path)
        for suffix in _SQLITE_SIDECAR_SUFFIXES:
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.exists():
                _add_target("file", f"SQLite sidecar ({sidecar.name})", sidecar)
        _add_target("file", "Ops dispatch pointer", pointer_path)
        gv4_cache = cfg.glossary_v4.cache_dir.resolve()
        if gv4_cache.is_dir():
            for cache_file in sorted(gv4_cache.glob("resolved_units_*.json")):
                _add_target("file", f"Glossary v4 resolved cache ({cache_file.name})", cache_file)

        # Prune 0_MasterDB-only apply archives in Scope 1 so recreating mimi.db does not trigger
        # InterruptedApplyError ("COMMITTED manifest missing archive_runs DB row") on the next apply.
        if scope == "db":
            arch_targets, arch_rids, arch_preserved, arch_warnings = _classify_archive_runs(
                cfg, include_unmanaged_retirements=False,
            )
            for t in arch_targets:
                if t.path not in seen_paths:
                    seen_paths.add(t.path)
                    plan.targets.append(t)
            plan.archive_run_ids_to_prune.extend(arch_rids)
            plan.preserved.extend(arch_preserved)
            plan.warnings.extend(arch_warnings)

            if include_skill_state:
                _add_target("file", "Skill effects state (state.json)", sk_path)
            elif sk_path.is_file():
                sk_data = load_skill_state(sk_path)
                sk_sum = (sk_data or {}).get("summary") or {}
                done_sk = int(sk_sum.get("done_by_mimi", 0))
                pend_sk = int(sk_sum.get("pending", 0))
                plan.preserved.append(
                    f"Skill effects state preserved ({sk_path}): {done_sk} done, {pend_sk} pending."
                )
                plan.notes.append(
                    "data/skill_effects/state.json is preserved by default in '--scope db' so verified "
                    "skill translations are not lost. Pass '--include-skill-state' (or use '--scope all') "
                    "to clear skill state too."
                )

            if masterdb_dir.is_dir():
                plan.notes.append(
                    f"0_MasterDB/ still exists ({masterdb_dir}): the next 'mimi auto-sync' will run "
                    "bootstrap_from_managed_tree() to restore ordinary translations from 0_MasterDB/ into "
                    "the fresh mimi.db. Use '--scope all' for a 100% cold start."
                )

    # Scope 2: worker queries & job artifacts
    if scope in ("jobs", "all"):
        known_run_ids, extra_job_roots = _discover_dispatch_records(cfg)
        wp_root = manifest.root(cfg).resolve()
        for rel_name, kind in _WORKPACK_ARTIFACT_CHILDREN:
            child = wp_root / rel_name
            _add_target(kind, f"Workspace {rel_name}", child)

        staging_root = cfg.staging_dir.resolve()
        if not _is_dangerous_root(staging_root) and staging_root != cfg.project_root.resolve():
            for rel_name, kind in _STAGING_ARTIFACT_CHILDREN:
                child = staging_root / rel_name
                _add_target(kind, f"Staging {rel_name}", child)

        _add_target("file", "Ops dispatch pointer", pointer_path)
        gv4_cache = cfg.glossary_v4.cache_dir.resolve()
        if gv4_cache.is_dir():
            for cache_file in sorted(gv4_cache.glob("resolved_units_*.json")):
                _add_target("file", f"Glossary v4 resolved cache ({cache_file.name})", cache_file)

        job_targets, job_preserved = _collect_agent_job_targets(cfg, known_run_ids, extra_job_roots)
        for t in job_targets:
            if t.path not in seen_paths:
                seen_paths.add(t.path)
                plan.targets.append(t)
        plan.preserved.extend(job_preserved)

        if scope == "jobs" and db_path.is_file():
            plan.db_actions.append(
                f"Clear OPEN workpacks, open workpack_items, workpack_latest_generation, "
                f"open workpack bindings, and ops_receipt:* rows in {db_path} "
                "(preserves all translations, entries, Global imports, and 0_MasterDB/)"
            )

    # Scope 3: 0_MasterDB ONLY
    if scope in ("masterdb", "all"):
        _add_target("dir", "Managed 0_MasterDB directory", masterdb_dir)
        if scope == "masterdb":
            arch_targets, arch_rids, arch_preserved, arch_warnings = _classify_archive_runs(
                cfg, include_unmanaged_retirements=False,
            )
            for t in arch_targets:
                if t.path not in seen_paths:
                    seen_paths.add(t.path)
                    plan.targets.append(t)
            plan.archive_run_ids_to_prune.extend(arch_rids)
            plan.preserved.extend(arch_preserved)
            plan.warnings.extend(arch_warnings)
            if db_path.is_file():
                plan.db_actions.append(
                    f"Clear managed_files rows (0_MasterDB/%) and pruned export-only archive_runs in {db_path} "
                    "so the next auto-collect-apply re-materializes 0_MasterDB/ cleanly without missing-file drift errors"
                )

    # Scope 4 extras: skill_effects/state.json + full data/archive/
    if scope == "all":
        _add_target("file", "Skill effects state (state.json)", sk_path)
        arch_targets, arch_rids, arch_preserved, arch_warnings = _classify_archive_runs(
            cfg, include_unmanaged_retirements=True,
        )
        for t in arch_targets:
            if t.path not in seen_paths:
                seen_paths.add(t.path)
                plan.targets.append(t)
        plan.archive_run_ids_to_prune.extend(arch_rids)
        plan.preserved.extend(arch_preserved)
        plan.warnings.extend(arch_warnings)
        plan.notes.append(
            "Read-only & local assets are NEVER touched: local_config.json, GlobalMasterData/, "
            "master_cdb_derived.db, glossary.json, and unmanaged PriconneRe-TL files."
        )

    return plan


def format_reset_plan(plan: ResetPlan) -> str:
    """Render a clear, human-readable preview of exact resolved paths before deletion."""
    lines = [
        "",
        f"=== Reset Plan: {plan.scope} ===",
        "Targets to delete:",
    ]
    present = [t for t in plan.targets if t.exists]
    absent = [t for t in plan.targets if not t.exists]
    if present:
        for t in present:
            tag = "[DIR] " if t.kind == "dir" else "[FILE]"
            lines.append(f"  {tag} {t.label}: {t.path}")
    else:
        lines.append("  (none currently present on disk)")
    if absent:
        lines.append(f"Already absent ({len(absent)}): " + ", ".join(t.label for t in absent[:6]))
        if len(absent) > 6:
            lines.append(f"  ... (+{len(absent) - 6} more)")
    if plan.db_actions:
        lines.append("Database cleanup:")
        for act in plan.db_actions:
            lines.append(f"  - {act}")
    if plan.preserved:
        lines.append("Preserved:")
        for item in plan.preserved:
            lines.append(f"  - {item}")
    if plan.warnings:
        lines.append("Warnings:")
        for w in plan.warnings:
            lines.append(f"  [!] {w}")
    if plan.notes:
        lines.append("Notes:")
        for n in plan.notes:
            lines.append(f"  * {n}")
    lines.append("")
    return "\n".join(lines)


def _format_os_error(path: Path, exc: OSError) -> str:
    winerr = getattr(exc, "winerror", None)
    if isinstance(exc, PermissionError) or winerr in (5, 32, 33):
        return (
            f"File locked or permission denied: {path} ({exc}). "
            "Close any running worker, SQLite viewer, editor, or game holding this path and retry."
        )
    return f"Failed to delete {path}: {exc}"


def _delete_target(target: ResetTarget) -> tuple[str, str | None]:
    """Delete a single validated file or directory. Returns ('removed'|'absent'|'error', error_msg)."""
    p = target.path
    if not p.exists() and not p.is_symlink():
        return "absent", None
    if p.is_symlink():
        return "error", f"Refusing to delete symlink: {p}"
    try:
        if target.kind == "dir":
            if not p.is_dir():
                return "error", f"Expected directory but found non-directory: {p}"
            shutil.rmtree(p)
        else:
            if not p.is_file():
                return "error", f"Expected regular file but found non-file: {p}"
            p.unlink()
        return "removed", None
    except OSError as exc:
        return "error", _format_os_error(p, exc)


def _clear_jobs_in_db(db_path: Path) -> dict[str, int]:
    """Clear open workpack/dispatch queue rows in mimi.db without touching translations/entries."""
    cleared: dict[str, int] = {
        "open_workpacks": 0,
        "workpack_bindings": 0,
        "ops_receipts": 0,
        "latest_generation_cleared": 0,
    }
    if not db_path.is_file():
        return cleared
    with WorkspaceStore(db_path) as store:
        with store.transaction() as conn:
            open_ids = [
                str(r["workpack_id"])
                for r in conn.execute("SELECT workpack_id FROM workpacks WHERE status = 'OPEN'").fetchall()
            ]
            if open_ids:
                # workpack_items cascades via ON DELETE CASCADE (PRAGMA foreign_keys = ON)
                cur = conn.execute("DELETE FROM workpacks WHERE status = 'OPEN'")
                cleared["open_workpacks"] = cur.rowcount
                binding_keys = [f"workpack_binding:v1:{wid}" for wid in open_ids]
                for i in range(0, len(binding_keys), 500):
                    chunk = binding_keys[i : i + 500]
                    ph = ",".join("?" for _ in chunk)
                    bcur = conn.execute(f"DELETE FROM meta WHERE key IN ({ph})", chunk)
                    cleared["workpack_bindings"] += bcur.rowcount
            lcur = conn.execute("DELETE FROM meta WHERE key = 'workpack_latest_generation'")
            cleared["latest_generation_cleared"] = lcur.rowcount
            conn.execute("UPDATE isolation_ledger SET state='OPEN', reserved_dispatch_id=NULL "
                         "WHERE state='RESERVED' AND reserved_dispatch_id IS NOT NULL")
            rcur = conn.execute(
                "DELETE FROM meta WHERE key GLOB 'ops_receipt:v[12]:*' OR key GLOB 'ops_partial_receipt:v[12]:*'"
            )
            cleared["ops_receipts"] = rcur.rowcount
    return cleared


def _clear_masterdb_baseline_in_db(db_path: Path, pruned_run_ids: list[str]) -> dict[str, int]:
    """Clear managed_files (0_MasterDB/%) and pruned export-only archive_runs rows in mimi.db."""
    cleared: dict[str, int] = {
        "managed_files": 0,
        "archive_runs": 0,
    }
    if not db_path.is_file():
        return cleared
    with WorkspaceStore(db_path) as store:
        with store.transaction() as conn:
            mcur = conn.execute("DELETE FROM managed_files WHERE rel_path LIKE ?", (f"{MANAGED_ROOT}/%",))
            cleared["managed_files"] = mcur.rowcount
            if pruned_run_ids:
                for i in range(0, len(pruned_run_ids), 500):
                    chunk = pruned_run_ids[i : i + 500]
                    ph = ",".join("?" for _ in chunk)
                    acur = conn.execute(f"DELETE FROM archive_runs WHERE run_id IN ({ph})", chunk)
                    cleared["archive_runs"] += acur.rowcount
    return cleared


def execute_reset(
    cfg: MimiConfig,
    scope: str,
    *,
    dry_run: bool = False,
    yes: bool = False,
    include_skill_state: bool = False,
    interactive: bool | None = None,
    input_fn: Callable[[str], str] | None = None,
    echo_fn: Callable[[str], None] | None = None,
) -> ResetResult:
    """Execute (or dry-run preview) a validated Hard Delete / Reset operation."""
    plan = plan_reset(cfg, scope, include_skill_state=include_skill_state)
    result = ResetResult(
        scope=plan.scope,
        dry_run=dry_run,
        preserved=list(plan.preserved),
        notes=list(plan.notes),
        warnings=list(plan.warnings),
        planned_targets=[t.to_dict() for t in plan.targets],
    )

    if dry_run:
        return result

    is_tty = sys.stdin.isatty() if interactive is None else bool(interactive)

    if plan.requires_confirmation and not yes:
        if not is_tty:
            raise ResetConfirmationError(
                f"Reset scope {scope!r} is destructive and requires explicit confirmation. "
                "Re-run interactively to confirm [y/N] or pass '--yes' (use '--dry-run' to preview targets first)."
            )
        reader = input_fn or input
        printer = echo_fn or print
        printer(format_reset_plan(plan))
        try:
            answer = reader(f"Proceed with Hard Delete / Reset ({scope})? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        if answer != "y":
            result.cancelled = True
            return result

    db_path = cfg.workspace_db_path.resolve()
    db_deleted_ok = True

    try:
        lock_cm = ops_lock(manifest.operation_lock(cfg))
        with lock_cm:
            if scope == "jobs" and db_path.is_file():
                from .collector import reconcile_skill_journal

                try:
                    reconcile_skill_journal(cfg)
                except (ValueError, KeyError, sqlite3.Error, OSError) as exc:
                    result.errors.append(f"Cannot reset jobs with an unreconciled skill journal: {exc}")
                    return result
            # If deleting mimi.db, delete the main DB file FIRST before WAL/SHM/journal sidecars
            # so a Windows lock on mimi.db never leaves a live WAL DB missing its sidecars.
            ordered_targets = list(plan.targets)
            sidecar_paths = {Path(f"{db_path}{s}").resolve() for s in _SQLITE_SIDECAR_SUFFIXES}
            if scope in ("db", "all"):
                ordered_targets.sort(key=lambda t: (0 if t.path == db_path else (2 if t.path in sidecar_paths else 1)))

            for target in ordered_targets:
                if scope in ("db", "all") and target.path in sidecar_paths and not db_deleted_ok:
                    result.warnings.append(
                        f"Skipped sidecar {target.path.name} because {db_path.name} could not be deleted."
                    )
                    continue
                status, err = _delete_target(target)
                if status == "removed":
                    result.removed.append(str(target.path))
                elif status == "absent":
                    result.already_absent.append(str(target.path))
                else:
                    assert err is not None
                    result.errors.append(err)
                    if target.path == db_path:
                        db_deleted_ok = False

            # SQLite cleanup for scopes that keep mimi.db intact
            try:
                if scope == "jobs" and db_path.is_file():
                    result.db_cleared.update(_clear_jobs_in_db(db_path))
                elif scope == "masterdb" and db_path.is_file():
                    result.db_cleared.update(_clear_masterdb_baseline_in_db(db_path, plan.archive_run_ids_to_prune))
            except (sqlite3.Error, OSError) as exc:
                result.errors.append(f"Failed to update {db_path}: {exc}")
    except OSError as exc:
        result.errors.append(
            f"Could not acquire Mimi operation lock ({manifest.operation_lock(cfg)}): {exc}. "
            "Close any active Mimi command and retry."
        )

    return result


def run_reset_menu(
    cfg: MimiConfig,
    *,
    input_fn: Callable[[str], str] | None = None,
    echo_fn: Callable[[str], None] | None = None,
) -> ResetResult | None:
    """Interactive 4-option Hard Delete / Reset menu shared by mimi.bat launcher and `mimi reset`."""
    reader = input_fn or input
    printer = echo_fn or print
    printer("")
    printer("-" * 68)
    printer("  Hard Delete / Reset (Local Testing Cleanup)")
    printer("-" * 68)
    printer("  1. Delete mimi.db              (SQLite workspace DB + WAL/SHM/journal)")
    printer("  2. Delete Worker Queries/Jobs  (dispatches, workpacks, staging, agent jobs)")
    printer("  3. Delete 0_MasterDB           (managed 0_MasterDB/ folder ONLY) [y/N]")
    printer("  4. Reset All                   (1-3 + skill state.json + archive/) [y/N]")
    printer("  0. Cancel / Back")
    printer("-" * 68)
    try:
        sel = reader("Select reset scope [0-4]: ").strip()
    except EOFError:
        return None
    scope_map = {"1": "db", "2": "jobs", "3": "masterdb", "4": "all"}
    if sel in ("", "0"):
        return None
    if sel not in scope_map:
        printer("Invalid choice. Enter 0, 1, 2, 3, or 4.")
        return None

    scope = scope_map[sel]
    include_skill_state = False

    # For scopes 1 & 2, show the exact resolved plan first for transparency;
    # scopes 3 & 4 show the plan and enforce [y/N] confirmation inside execute_reset().
    plan = plan_reset(cfg, scope, include_skill_state=include_skill_state)
    if scope not in DESTRUCTIVE_CONFIRM_SCOPES:
        printer(format_reset_plan(plan))

    res = execute_reset(
        cfg,
        scope,
        dry_run=False,
        yes=False,
        include_skill_state=include_skill_state,
        interactive=True,
        input_fn=reader,
        echo_fn=printer,
    )
    if res.cancelled:
        printer("Reset cancelled. Nothing was deleted.")
        return res

    printer(f"\nReset ({scope}) complete: {len(res.removed)} removed, {len(res.already_absent)} already absent.")
    if res.db_cleared:
        summary = ", ".join(f"{k}={v}" for k, v in res.db_cleared.items() if v)
        if summary:
            printer(f"  DB cleanup : {summary}")
    for w in res.warnings:
        printer(f"  [!] {w}")
    for n in res.notes:
        printer(f"  * {n}")
    for err in res.errors:
        printer(f"  [ERROR] {err}")
    return res
