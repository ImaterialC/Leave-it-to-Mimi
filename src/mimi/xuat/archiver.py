"""Archive-first opt-in duplicate retirement and hash-verified LIFO undo engine."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.workpack.binding import parse_json_unique_object

from .codec import parse_mimi_header, parse_xuat_line, split_xuat_lines_with_eol
from .indexer import should_skip_text_file
from .lookup_forms import compute_four_forms
from .ownership import MANAGED_ROOT


class InterruptedApplyError(RuntimeError):
    """Raised when an unrecovered IN_PROGRESS, uncommitted COMMITTED, or CORRUPT manifest exists."""

    def __init__(self, pending_runs: list[dict[str, Any]], message: str | None = None) -> None:
        self.pending_runs = pending_runs
        first = pending_runs[0] if pending_runs else {}
        default_msg = (
            f"Pending interrupted/corrupt apply manifest(s) detected ({len(pending_runs)}): "
            f"latest={first.get('run_id', '?')} state={first.get('state', '?')}. "
            "Run 'mimi undo --list' to inspect or 'mimi undo --recover' to roll back before proceeding."
        )
        super().__init__(message or default_msg)


@dataclass(slots=True)
class PlannedRetirementItem:
    rel_path: str
    pre_bytes: bytes
    pre_sha256: str
    new_bytes: bytes
    post_sha256: str
    has_bom: bool
    is_empty: bool
    candidates: list[DuplicateCandidate]


@dataclass(slots=True)
class PlannedRetirement:
    retire_mode: str
    items: list[PlannedRetirementItem] = field(default_factory=list)
    conflicting_skipped: int = 0
    skipped_restored: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def has_mutations(self) -> bool:
        return bool(self.items)


@dataclass(slots=True)
class DuplicateCandidate:
    rel_path: str
    line_no: int
    raw_line: str
    raw_line_sha256: str
    decoded_key: str
    form_collapsed_sha: str
    en_value: str
    superseded_by_rel_path: str
    managed_en_value: str = ""
    is_identical: bool = True


@dataclass(slots=True)
class ArchiveSummary:
    run_id: str
    archive_path: str
    retire_mode: str
    files_modified: int
    lines_archived: int
    identical_archived: int
    conflicting_archived: int
    conflicting_skipped: int
    empty_files_archived: int
    skipped_restored: int
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "archive_path": self.archive_path,
            "retire_mode": self.retire_mode,
            "files_modified": self.files_modified,
            "lines_archived": self.lines_archived,
            "identical_archived": self.identical_archived,
            "conflicting_archived": self.conflicting_archived,
            "conflicting_skipped": self.conflicting_skipped,
            "empty_files_archived": self.empty_files_archived,
            "skipped_restored": self.skipped_restored,
            "warnings": self.warnings,
        }


def assert_archive_outside_tl_root(archive_root: Path, tl_root: Path) -> None:
    """Hard safety guard: archive_dir MUST resolve strictly outside priconne_tl_root."""
    arch_res = archive_root.resolve()
    tl_res = tl_root.resolve()
    if arch_res == tl_res or tl_res in arch_res.parents:
        raise ValueError(
            f"Unsafe archive_dir {arch_res}: archives must be stored strictly outside "
            f"priconne_tl_root ({tl_res})."
        )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fsync_dir(directory: Path) -> None:
    """Best-effort parent directory fsync after atomic rename (POSIX durability barrier)."""
    if os.name == "nt":
        return
    flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(str(directory), flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _durable_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write and fsync file bytes (plus parent dir on POSIX) before rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.mimi.tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.mimi.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _durable_write_bytes(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
    )


_BACKUP_SUBDIRS = ("prev_managed", "removed_managed", "originals", "empty_files")


def scan_pending_apply_manifests(
    *,
    archive_dir: Path,
    store: WorkspaceStore | None = None,
    tl_root: Path | None = None,
    tl_text_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Scan archive_dir for unrecovered IN_PROGRESS, uncommitted COMMITTED, or CORRUPT manifests."""
    if not archive_dir.is_dir():
        return []

    pending: list[dict[str, Any]] = []
    children = sorted((p for p in archive_dir.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    for child in children:
        mp = child / "manifest.json"
        if mp.is_file():
            try:
                data = parse_json_unique_object(mp.read_text(encoding="utf-8"), context=str(mp))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                pending.append(
                    {
                        "run_id": child.name,
                        "state": "CORRUPT",
                        "manifest_path": str(mp),
                        "run_dir": str(child),
                        "error": (
                            f"Unreadable/corrupt manifest.json: {exc}. "
                            f"Inspect {child} manually before removing."
                        ),
                    }
                )
                continue
            if not isinstance(data, dict) or type(data.get("state")) is not str or not data["state"].strip():
                pending.append(
                    {
                        "run_id": child.name,
                        "state": "CORRUPT",
                        "manifest_path": str(mp),
                        "run_dir": str(child),
                        "error": (
                            f"Manifest missing valid string 'state' field. "
                            f"Inspect {child} manually before removing."
                        ),
                    }
                )
                continue

            state = str(data["state"])
            if state in ("ROLLED_BACK", "UNDONE"):
                continue
            if state == "COMMITTED":
                if store is None:
                    continue
                exists = store.conn.execute(
                    "SELECT 1 FROM archive_runs WHERE run_id = ?", (str(data.get("run_id") or child.name),)
                ).fetchone()
                if exists is not None:
                    continue
                reason = "COMMITTED manifest missing archive_runs DB row (crashed before SQLite commit)"
            elif state == "IN_PROGRESS":
                reason = "IN_PROGRESS manifest left by interrupted apply"
            elif state == "UNDO_IN_PROGRESS":
                reason = "UNDO_IN_PROGRESS manifest left by interrupted full undo"
            else:
                pending.append(
                    {
                        "run_id": str(data.get("run_id") or child.name),
                        "state": "CORRUPT",
                        "manifest_path": str(mp),
                        "run_dir": str(child),
                        "error": f"Unknown manifest state {state!r}. Inspect {child} manually.",
                    }
                )
                continue

            # Filter non-corrupt pending entries to matching tl_root / tl_text_dir when requested
            rec_root = data.get("tl_root")
            rec_text = data.get("tl_text_dir")
            if tl_root is not None and rec_root:
                if Path(str(rec_root)).resolve() != tl_root.resolve():
                    continue
            if tl_text_dir is not None:
                tl_text_res = tl_text_dir.resolve()
                if rec_text:
                    if Path(str(rec_text)).resolve() != tl_text_res:
                        continue
                elif rec_root:
                    if not tl_text_res.is_relative_to(Path(str(rec_root)).resolve()):
                        continue

            pending.append(
                {
                    "run_id": str(data.get("run_id") or child.name),
                    "state": state,
                    "manifest_path": str(mp),
                    "run_dir": str(child),
                    "tl_root": str(rec_root or ""),
                    "tl_text_dir": str(rec_text or ""),
                    "created_at": str(data.get("created_at") or ""),
                    "reason": reason,
                }
            )
        elif any((child / sub).is_dir() for sub in _BACKUP_SUBDIRS):
            pending.append(
                {
                    "run_id": child.name,
                    "state": "CORRUPT",
                    "manifest_path": str(mp),
                    "run_dir": str(child),
                    "error": (
                        f"Missing manifest.json in archive directory {child} containing backup subdirs. "
                        "If interrupted before manifest flush, tl_text_dir was not mutated; verify before removing."
                    ),
                }
            )

    return pending


def _collect_managed_key_map(tl_text_dir: Path) -> dict[str, tuple[str, str]]:
    """Return {trimmed_collapsed_sha: (managed_rel_path, en_value)} for all managed files."""
    managed_keys: dict[str, tuple[str, str]] = {}
    for root, dirs, files in os.walk(tl_text_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            full = Path(root) / fname
            rel = full.relative_to(tl_text_dir).as_posix()
            if should_skip_text_file(rel):
                continue
            text = full.read_bytes().decode("utf-8-sig", errors="replace")
            lines = split_xuat_lines_with_eol(text)
            is_managed = rel.startswith(f"{MANAGED_ROOT}/") or (
                bool(lines) and parse_mimi_header(lines[0][0]) is not None
            )
            if not is_managed:
                continue
            for idx, (line_str, _) in enumerate(lines, start=1):
                parsed = parse_xuat_line(line_str, idx)
                if parsed.kind == "entry":
                    forms = compute_four_forms(parsed.decoded_key)
                    managed_keys.setdefault(
                        forms.trimmed_collapsed_sha, (rel, parsed.decoded_value)
                    )
    return managed_keys


def find_duplicate_lines(
    *,
    store: WorkspaceStore,
    tl_text_dir: Path,
    managed_keys: dict[str, tuple[str, str]] | None = None,
    rearchive_restored: bool = False,
    skipped_invalid: list[str] | None = None,
) -> tuple[list[DuplicateCandidate], int]:
    """Scan all unmanaged .txt files under tl_text_dir for lines superseded by 0_MasterDB/.

    Only skips lines selectively opted-out via status='RESTORED' (never skips 'UNDONE').
    Classifies each duplicate as identical vs conflicting against the managed EN value.
    """
    key_map = managed_keys if managed_keys is not None else _collect_managed_key_map(tl_text_dir)
    if not key_map:
        return [], 0

    restored_set: set[tuple[str, str]] = set()
    if not rearchive_restored:
        for r in store.conn.execute(
            "SELECT original_rel_path, form_collapsed_sha FROM archived_lines WHERE status = 'RESTORED'"
        ).fetchall():
            restored_set.add((str(r["original_rel_path"]), str(r["form_collapsed_sha"])))

    candidates: list[DuplicateCandidate] = []
    skipped_restored = 0

    for root, dirs, files in os.walk(tl_text_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            full = Path(root) / fname
            rel = full.relative_to(tl_text_dir).as_posix()
            if should_skip_text_file(rel):
                continue
            if rel.startswith(f"{MANAGED_ROOT}/"):
                continue
            raw_bytes = full.read_bytes()
            # Never select a file that cannot be decoded losslessly as UTF-8.
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                if skipped_invalid is None:
                    raise
                skipped_invalid.append(rel)
                continue
            lines = split_xuat_lines_with_eol(text)
            if lines and parse_mimi_header(lines[0][0]) is not None:
                continue

            active_scopes: list[str] = []
            for idx, (line_str, eol) in enumerate(lines, start=1):
                parsed = parse_xuat_line(line_str, idx)
                if parsed.kind == "directive":
                    if parsed.directive_name == "set":
                        active_scopes.append(parsed.directive_arg)
                    elif parsed.directive_name == "unset":
                        if parsed.directive_arg in active_scopes:
                            active_scopes.remove(parsed.directive_arg)
                        elif not parsed.directive_arg:
                            active_scopes.clear()
                    continue
                if parsed.kind != "entry" or active_scopes:
                    continue
                forms = compute_four_forms(parsed.decoded_key)
                superseded = key_map.get(forms.trimmed_collapsed_sha)
                if not superseded:
                    continue
                if (rel, forms.trimmed_collapsed_sha) in restored_set:
                    skipped_restored += 1
                    continue
                sup_rel, managed_en = superseded
                raw_with_eol = line_str + eol
                is_ident = parsed.decoded_value.strip() == managed_en.strip()
                candidates.append(
                    DuplicateCandidate(
                        rel_path=rel,
                        line_no=idx,
                        raw_line=raw_with_eol,
                        raw_line_sha256=hashlib.sha256(raw_with_eol.encode("utf-8")).hexdigest(),
                        decoded_key=parsed.decoded_key,
                        form_collapsed_sha=forms.trimmed_collapsed_sha,
                        en_value=parsed.decoded_value,
                        superseded_by_rel_path=sup_rel,
                        managed_en_value=managed_en,
                        is_identical=is_ident,
                    )
                )

    return candidates, skipped_restored


def plan_duplicate_retirement(
    *,
    tl_text_dir: Path,
    candidates: list[DuplicateCandidate],
    retire_mode: str = "identical",
    skipped_restored: int = 0,
) -> PlannedRetirement:
    """Validate and pre-compute duplicate retirement bytes/hashes purely in memory (zero disk writes)."""
    mode = retire_mode.lower()
    if mode not in ("identical", "all"):
        raise ValueError(f"Unsupported retire_mode: {retire_mode!r}")

    selected: list[DuplicateCandidate] = []
    conflicting_skipped = 0
    for c in candidates:
        if c.is_identical or mode == "all":
            selected.append(c)
        else:
            conflicting_skipped += 1

    if not selected:
        return PlannedRetirement(
            retire_mode=mode,
            conflicting_skipped=conflicting_skipped,
            skipped_restored=skipped_restored,
        )

    tl_text_resolved = tl_text_dir.resolve()
    by_file: dict[str, list[DuplicateCandidate]] = defaultdict(list)
    for cand in selected:
        by_file[cand.rel_path].append(cand)

    items: list[PlannedRetirementItem] = []
    warnings: list[str] = []

    for rel, file_cands in sorted(by_file.items()):
        full = tl_text_dir / rel
        if full.is_symlink() or not full.resolve().is_relative_to(tl_text_resolved):
            raise RuntimeError(f"Unsafe retirement target: {rel}")
        if not full.is_file():
            warnings.append(f"Skipped missing file during archive: {rel}")
            continue
        raw_bytes = full.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        pre_sha = _sha256_bytes(raw_bytes)
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            warnings.append(f"Invalid UTF-8, skipped during archive: {rel}")
            continue
        lines_with_eol = split_xuat_lines_with_eol(text)
        for cand in file_cands:
            if (
                not 1 <= cand.line_no <= len(lines_with_eol)
                or "".join(lines_with_eol[cand.line_no - 1]) != cand.raw_line
            ):
                raise RuntimeError(f"Retirement candidate changed: {rel}")

        remove_line_nos = {c.line_no for c in file_cands}
        kept_parts: list[tuple[str, str]] = []
        remaining_active = 0
        for idx, (line_str, eol) in enumerate(lines_with_eol, start=1):
            if idx in remove_line_nos:
                continue
            kept_parts.append((line_str, eol))
            parsed = parse_xuat_line(line_str, idx)
            if parsed.kind in ("entry", "regex"):
                remaining_active += 1

        if remaining_active == 0:
            items.append(
                PlannedRetirementItem(
                    rel_path=rel,
                    pre_bytes=raw_bytes,
                    pre_sha256=pre_sha,
                    new_bytes=b"",
                    post_sha256="",
                    has_bom=has_bom,
                    is_empty=True,
                    candidates=file_cands,
                )
            )
        else:
            new_text = "".join(s + e for s, e in kept_parts)
            new_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + new_text.encode("utf-8")
            items.append(
                PlannedRetirementItem(
                    rel_path=rel,
                    pre_bytes=raw_bytes,
                    pre_sha256=pre_sha,
                    new_bytes=new_bytes,
                    post_sha256=_sha256_bytes(new_bytes),
                    has_bom=has_bom,
                    is_empty=False,
                    candidates=file_cands,
                )
            )

    return PlannedRetirement(
        retire_mode=mode,
        items=items,
        conflicting_skipped=conflicting_skipped,
        skipped_restored=skipped_restored,
        warnings=warnings,
    )


def write_retirement_backups(
    *,
    planned: PlannedRetirement,
    run_dir: Path,
    manifest: dict[str, Any],
) -> None:
    """Persist verified retirement backups and populate manifest entries BEFORE mutating tl_text_dir."""
    originals_dir = run_dir / "originals"
    empty_dir = run_dir / "empty_files"
    for item in planned.items:
        if item.is_empty:
            _durable_write_bytes(empty_dir / item.rel_path, item.pre_bytes)
            manifest["archived_empty_files"].append(
                {
                    "rel_path": item.rel_path,
                    "pre_sha256": item.pre_sha256,
                    "line_count": len(item.candidates),
                }
            )
        else:
            _durable_write_bytes(originals_dir / item.rel_path, item.pre_bytes)
            manifest["archived_files"].append(
                {
                    "rel_path": item.rel_path,
                    "pre_sha256": item.pre_sha256,
                    "post_sha256": item.post_sha256,
                    "has_bom": item.has_bom,
                    "removed_lines": [
                        {
                            "line_no": c.line_no,
                            "raw_line": c.raw_line,
                            "decoded_key": c.decoded_key,
                            "superseded_by": c.superseded_by_rel_path,
                            "is_identical": c.is_identical,
                        }
                        for c in item.candidates
                    ],
                }
            )


def execute_planned_retirement(
    *,
    planned: PlannedRetirement,
    tl_text_dir: Path,
    run_id: str,
) -> tuple[int, int, int, int, int, list[tuple[Any, ...]]]:
    """Execute pre-planned retirement mutations with immediate pre-image SHA-256 verification."""
    files_modified = 0
    lines_archived = 0
    identical_archived = 0
    conflicting_archived = 0
    empty_files_archived = 0
    db_archived_rows: list[tuple[Any, ...]] = []

    for item in planned.items:
        full = tl_text_dir / item.rel_path
        if not full.is_file() or _sha256_bytes(full.read_bytes()) != item.pre_sha256:
            raise RuntimeError(f"Retirement target changed before write: {item.rel_path}")
        if item.is_empty:
            full.unlink()
            empty_files_archived += 1
        else:
            _atomic_write_bytes(full, item.new_bytes)
        files_modified += 1
        lines_archived += len(item.candidates)
        for c in item.candidates:
            if c.is_identical:
                identical_archived += 1
            else:
                conflicting_archived += 1
            db_archived_rows.append(
                (
                    run_id,
                    c.rel_path,
                    c.line_no,
                    c.raw_line,
                    c.raw_line_sha256,
                    c.decoded_key,
                    c.form_collapsed_sha,
                    c.en_value,
                    c.superseded_by_rel_path,
                    "ARCHIVED",
                )
            )

    return (
        files_modified,
        lines_archived,
        identical_archived,
        conflicting_archived,
        empty_files_archived,
        db_archived_rows,
    )


def archive_duplicates(
    *,
    store: WorkspaceStore,
    tl_root: Path,
    tl_text_dir: Path,
    archive_root: Path,
    run_id: str,
    candidates: list[DuplicateCandidate],
    retire_mode: str = "identical",  # "identical" | "all"
    skipped_restored: int = 0,
) -> ArchiveSummary:
    """Archive selected duplicate lines out of unmanaged files into archive_root/<run_id>/."""
    assert_archive_outside_tl_root(archive_root, tl_root)
    planned = plan_duplicate_retirement(
        tl_text_dir=tl_text_dir,
        candidates=candidates,
        retire_mode=retire_mode,
        skipped_restored=skipped_restored,
    )

    run_dir = archive_root / run_id
    if not planned.has_mutations:
        # Never leave a dangling IN_PROGRESS manifest or empty run_dir on zero-mutation runs.
        return ArchiveSummary(
            run_id=run_id,
            archive_path=str(run_dir),
            retire_mode=planned.retire_mode,
            files_modified=0,
            lines_archived=0,
            identical_archived=0,
            conflicting_archived=0,
            conflicting_skipped=planned.conflicting_skipped,
            empty_files_archived=0,
            skipped_restored=planned.skipped_restored,
            warnings=planned.warnings,
        )

    manifest_path = run_dir / "manifest.json"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schema_version": 2,
        "state": "IN_PROGRESS",
        "run_id": run_id,
        "tl_root": str(tl_root),
        "tl_text_dir": str(tl_text_dir.resolve()),
        "retire_mode": planned.retire_mode,
        "created_at": utc_now_iso(),
        "created_managed_files": [],
        "recreated_managed_files": [],
        "updated_managed_files": [],
        "removed_managed_files": [],
        "archived_files": [],
        "archived_empty_files": [],
    }
    write_retirement_backups(planned=planned, run_dir=run_dir, manifest=manifest)
    _atomic_write_json(manifest_path, manifest)

    (
        files_modified,
        lines_archived,
        identical_archived,
        conflicting_archived,
        empty_files_archived,
        db_archived_rows,
    ) = execute_planned_retirement(
        planned=planned,
        tl_text_dir=tl_text_dir,
        run_id=run_id,
    )

    now = utc_now_iso()
    with store.transaction() as conn:
        conn.execute(
            """
            INSERT INTO archive_runs(
                run_id, action, tl_root, archive_path, status,
                folders_renamed, files_written, lines_archived, empty_files_archived, created_at
            ) VALUES (?, 'archive', ?, ?, 'ACTIVE', 0, 0, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                lines_archived = lines_archived + excluded.lines_archived,
                empty_files_archived = empty_files_archived + excluded.empty_files_archived
            """,
            (run_id, str(tl_root), str(run_dir), lines_archived, empty_files_archived, now),
        )
        if db_archived_rows:
            conn.executemany(
                """
                INSERT INTO archived_lines(
                    run_id, original_rel_path, original_line_no, raw_line, raw_line_sha256,
                    decoded_key, form_collapsed_sha, en_value, superseded_by_rel_path, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                db_archived_rows,
            )

    manifest["state"] = "COMMITTED"
    _atomic_write_json(manifest_path, manifest)

    return ArchiveSummary(
        run_id=run_id,
        archive_path=str(run_dir),
        retire_mode=planned.retire_mode,
        files_modified=files_modified,
        lines_archived=lines_archived,
        identical_archived=identical_archived,
        conflicting_archived=conflicting_archived,
        conflicting_skipped=planned.conflicting_skipped,
        empty_files_archived=empty_files_archived,
        skipped_restored=planned.skipped_restored,
        warnings=planned.warnings,
    )


def list_archive_runs(store: WorkspaceStore) -> list[dict[str, Any]]:
    rows = store.conn.execute(
        "SELECT * FROM archive_runs ORDER BY created_at DESC, run_id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def _prune_empty_managed_dirs(start_dir: Path, tl_text_dir: Path) -> None:
    """Prune empty directories strictly inside Text/0_MasterDB/."""
    managed_root_dir = tl_text_dir / MANAGED_ROOT
    parent = start_dir
    while parent != tl_text_dir and (
        parent == managed_root_dir or managed_root_dir in parent.parents
    ):
        try:
            parent.rmdir()
            parent = parent.parent
        except OSError:
            break


def _plan_undo_actions(
    manifest: Mapping[str, Any],
    *,
    run_dir: Path,
    tl_text_dir: Path,
    allow_already_restored: bool,
    full_undo: bool,
    force: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Classify every manifest file into idempotent 3-state undo/recovery actions without mutating disk."""
    tl_text_resolved = tl_text_dir.resolve()
    run_dir_resolved = run_dir.resolve()
    actions: list[dict[str, Any]] = []
    drifted: list[str] = []

    for section, subdir in (
        ("archived_empty_files", "empty_files"),
        ("archived_files", "originals"),
        ("created_managed_files", None),
        ("recreated_managed_files", None),
        ("updated_managed_files", "prev_managed"),
        ("removed_managed_files", "removed_managed"),
    ):
        for item in manifest.get(section, []):
            rel = str(item["rel_path"]) if isinstance(item, dict) else str(item)
            dest = tl_text_dir / rel
            if dest.is_symlink() or not dest.resolve().is_relative_to(tl_text_resolved):
                raise RuntimeError(f"Unsafe restore destination: {rel}")

            backup_path: Path | None = None
            pre_sha = ""
            post_sha = ""
            if isinstance(item, dict):
                pre_sha = str(item.get("prev_sha256") or item.get("pre_sha256") or "")
                post_sha = str(item.get("post_sha256") or "")
            metadata_only = (section == "removed_managed_files" and isinstance(item, dict)
                             and item.get("prev_existed") is False)
            if subdir and not metadata_only:
                backup_path = run_dir / subdir / rel
                if (
                    backup_path.is_symlink()
                    or not backup_path.resolve().is_relative_to(run_dir_resolved)
                    or not backup_path.is_file()
                    or not pre_sha
                    or _sha256_bytes(backup_path.read_bytes()) != pre_sha
                ):
                    raise RuntimeError(f"Missing or altered undo backup: {rel}")

            exists = dest.is_file()
            cur_sha = _sha256_bytes(dest.read_bytes()) if exists else ""
            if section in ("created_managed_files", "recreated_managed_files"):
                if not exists:
                    action = "noop"
                elif (full_undo and not post_sha) or (post_sha and cur_sha == post_sha):
                    action = "unlink"
                else:
                    action = "external_drift"
            elif section == "updated_managed_files":
                if exists and pre_sha and cur_sha == pre_sha and allow_already_restored:
                    action = "noop"
                elif exists and ((full_undo and not post_sha) or (post_sha and cur_sha == post_sha)):
                    action = "restore"
                elif not exists and full_undo and not allow_already_restored:
                    action = "restore"
                else:
                    action = "external_drift"
            elif metadata_only:
                if force and dest.exists() and not exists:
                    raise RuntimeError(f"Unexpected non-file at restore destination: {rel}")
                action = "external_drift" if dest.exists() else "noop"
                if force and exists:
                    action = "unlink"
            elif section == "removed_managed_files":
                if exists and pre_sha and cur_sha == pre_sha and allow_already_restored:
                    action = "noop"
                elif not exists:
                    action = "restore"
                else:
                    action = "external_drift"
            elif section == "archived_empty_files":
                if exists and pre_sha and cur_sha == pre_sha and allow_already_restored:
                    action = "noop"
                elif not exists:
                    action = "restore"
                elif full_undo and not force:
                    action = "skip_recreated"
                else:
                    action = "external_drift"
            else:  # archived_files
                if exists and pre_sha and cur_sha == pre_sha and allow_already_restored:
                    action = "noop"
                elif (not exists) or (exists and post_sha and cur_sha == post_sha):
                    action = "restore"
                elif full_undo:
                    action = "append"
                else:
                    action = "external_drift"

            if action == "external_drift":
                drifted.append(rel)
            actions.append(
                {
                    "section": section,
                    "rel_path": rel,
                    "action": action,
                    "backup_path": str(backup_path) if backup_path else None,
                    "current_sha256": cur_sha,
                    "pre_sha256": pre_sha,
                    "post_sha256": post_sha,
                    "entry": item if isinstance(item, dict) else {"rel_path": rel},
                }
            )
    return actions, drifted


def _execute_undo_actions(
    actions: list[dict[str, Any]],
    *,
    tl_text_dir: Path,
    force: bool,
) -> dict[str, Any]:
    """Execute planned 3-state undo/recovery file mutations."""
    for a in actions:
        dest = tl_text_dir / a["rel_path"]
        tmp = dest.with_name(f".{dest.name}.mimi.tmp")
        if tmp.is_file():
            tmp.unlink(missing_ok=True)

    restored_files = 0
    restored_empty_files = 0
    reverted_managed = 0
    files_restored = 0
    files_removed = 0
    warnings: list[str] = []

    for a in actions:
        dest = tl_text_dir / a["rel_path"]
        act = a["action"]
        sec = a["section"]
        if act == "noop":
            continue
        if act == "skip_recreated":
            warnings.append(f"Skipped restoring empty file (destination recreated): {a['rel_path']}")
            continue
        if act == "external_drift" and not force:
            continue

        if act == "unlink" or sec in ("created_managed_files", "recreated_managed_files"):
            if dest.is_file():
                dest.unlink()
                files_removed += 1
                reverted_managed += 1
                _prune_empty_managed_dirs(dest.parent, tl_text_dir)
        elif act == "append":
            entry = a["entry"]
            raw_existing = dest.read_bytes() if dest.is_file() else b""
            has_bom = raw_existing.startswith(b"\xef\xbb\xbf") or bool(entry.get("has_bom", False))
            try:
                existing = raw_existing.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise RuntimeError(
                    f"Cannot append archived lines to post-modified non-UTF-8 file {a['rel_path']}: {exc}"
                ) from exc
            existing_set = {ln.strip() for ln in existing.splitlines() if ln.strip()}
            append_lines = [
                str(item["raw_line"])
                for item in entry.get("removed_lines", [])
                if str(item["raw_line"]).strip() not in existing_set
            ]
            if append_lines:
                if existing and not existing.endswith(("\n", "\r")):
                    existing += "\n"
                combined = existing + "".join(
                    ln if ln.endswith(("\n", "\r")) else f"{ln}\n" for ln in append_lines
                )
                out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + combined.encode("utf-8")
                _atomic_write_bytes(dest, out_bytes)
                warnings.append(
                    f"Appended {len(append_lines)} archived line(s) to post-modified file: {a['rel_path']}"
                )
                files_restored += 1
            restored_files += 1
        else:
            bp = Path(str(a["backup_path"]))
            _atomic_write_bytes(dest, bp.read_bytes())
            files_restored += 1
            if sec == "archived_empty_files":
                restored_empty_files += 1
            elif sec == "archived_files":
                restored_files += 1
            else:
                reverted_managed += 1

    return {
        "restored_files": restored_files,
        "restored_empty_files": restored_empty_files,
        "reverted_managed_files": reverted_managed,
        "files_restored": files_restored,
        "files_removed": files_removed,
        "warnings": warnings,
    }


def _apply_undo_db_updates(
    conn: Any,
    *,
    rid: str,
    manifest: Mapping[str, Any],
    now: str,
) -> None:
    """Atomically revert archive_runs, archived_lines, and managed_files rows for an ACTIVE run."""
    conn.execute(
        "UPDATE archive_runs SET status = 'UNDONE', undone_at = ? WHERE run_id = ?",
        (now, rid),
    )
    # Full-run rollback uses 'UNDONE' (NOT 'RESTORED') so lines remain re-eligible later
    conn.execute(
        "UPDATE archived_lines SET status = 'UNDONE' WHERE run_id = ? AND status = 'ARCHIVED'",
        (rid,),
    )
    for entry in manifest.get("created_managed_files", []):
        rel = entry["rel_path"] if isinstance(entry, dict) else str(entry)
        conn.execute("DELETE FROM managed_files WHERE rel_path = ?", (rel,))
    for item in manifest.get("recreated_managed_files", []):
        prev_sha = str(item.get("prev_sha256", ""))
        if prev_sha:
            conn.execute(
                """
                INSERT INTO managed_files(
                    rel_path, category, unit_id, file_sha256, entry_count, last_run_id, updated_at, min_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    category = excluded.category,
                    unit_id = excluded.unit_id,
                    file_sha256 = excluded.file_sha256,
                    entry_count = excluded.entry_count,
                    last_run_id = excluded.last_run_id,
                    updated_at = excluded.updated_at,
                    min_status = excluded.min_status
                """,
                (
                    str(item["rel_path"]),
                    str(item.get("category", "")),
                    item.get("unit_id"),
                    prev_sha,
                    int(item.get("prev_entry_count", 0)),
                    str(item.get("prev_last_run_id", rid)),
                    str(item.get("prev_updated_at") or now),
                    str(item.get("prev_min_status", "REVIEWED")),
                ),
            )
    for item in manifest.get("updated_managed_files", []):
        if item.get("was_managed", True) is False:
            conn.execute("DELETE FROM managed_files WHERE rel_path = ?", (str(item["rel_path"]),))
            continue
        # A forced apply backs up edited bytes. Undo must still recognize them as edits.
        prev_sha = str(item.get("prev_managed_sha256") or item.get("prev_sha256", ""))
        if prev_sha:
            conn.execute(
                """
                UPDATE managed_files
                SET file_sha256 = ?,
                    entry_count = COALESCE(?, entry_count),
                    min_status = COALESCE(?, min_status),
                    last_run_id = COALESCE(?, last_run_id),
                    updated_at = ?
                WHERE rel_path = ?
                """,
                (
                    prev_sha,
                    item.get("prev_entry_count"),
                    item.get("prev_min_status"),
                    item.get("prev_last_run_id"),
                    item.get("prev_updated_at") or now,
                    str(item["rel_path"]),
                ),
            )
    for item in manifest.get("removed_managed_files", []):
        prev_sha = str(item.get("prev_managed_sha256") or item.get("prev_sha256", ""))
        if prev_sha:
            conn.execute(
                """
                INSERT INTO managed_files(
                    rel_path, category, unit_id, file_sha256, entry_count, last_run_id, updated_at, min_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    file_sha256 = excluded.file_sha256,
                    entry_count = excluded.entry_count,
                    last_run_id = excluded.last_run_id,
                    updated_at = excluded.updated_at,
                    min_status = excluded.min_status
                """,
                (
                    str(item["rel_path"]),
                    str(item.get("category", "")),
                    item.get("unit_id"),
                    prev_sha,
                    int(item.get("prev_entry_count", 0)),
                    str(item.get("prev_last_run_id", rid)),
                    item.get("prev_updated_at") or now,
                    str(item.get("prev_min_status", "REVIEWED")),
                ),
            )


def recover_interrupted_apply(
    *,
    store: WorkspaceStore,
    repair_skill_path: Path | None = None,
    archive_dir: Path,
    tl_text_dir: Path,
    run_id: str | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Deterministically roll back an interrupted export/archive/undo run using strict 3-state verification.

    Completely glossary- and profile-independent. Idempotent if a prior recovery or undo crashed
    between its SQLite commit and flipping the terminal manifest state.
    """
    pending = scan_pending_apply_manifests(archive_dir=archive_dir, store=store)
    if not pending:
        raise FileNotFoundError("No pending interrupted apply manifests found.")

    if run_id is None:
        target = pending[0]
    else:
        matches = [p for p in pending if p.get("run_id") == run_id]
        if not matches:
            raise FileNotFoundError(f"Pending interrupted apply manifest not found for run_id={run_id!r}")
        target = matches[0]

    if target["state"] == "CORRUPT":
        raise RuntimeError(
            f"Cannot auto-recover corrupt manifest {target['manifest_path']}: {target.get('error', '')}"
        )

    rid = str(target["run_id"])
    run_dir = Path(str(target["run_dir"]))
    manifest_path = Path(str(target["manifest_path"]))
    manifest = parse_json_unique_object(manifest_path.read_text(encoding="utf-8"), context=str(manifest_path))
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Manifest is not a JSON object: {manifest_path}")

    tl_text_resolved = tl_text_dir.resolve()
    manifest_tl_root = manifest.get("tl_root")
    manifest_tl_text = manifest.get("tl_text_dir")
    if manifest_tl_text:
        if Path(str(manifest_tl_text)).resolve() != tl_text_resolved:
            raise RuntimeError(f"Recovery tl_text_dir differs from recorded manifest directory for run {rid}.")
    elif not manifest_tl_root or not tl_text_resolved.is_relative_to(Path(str(manifest_tl_root)).resolve()):
        raise RuntimeError(f"Recovery root differs from recorded archive root for run {rid}.")

    if rid.endswith("_repair") or "repair_sha" in manifest:
        from mimi.repair.journal import restore
        return restore(store, run_dir, rid, manifest, tl_text_dir, repair_skill_path,
                       force=force, dry_run=dry_run)
    is_undo_resume = target["state"] == "UNDO_IN_PROGRESS"
    actions, drifted = _plan_undo_actions(
        manifest,
        run_dir=run_dir,
        tl_text_dir=tl_text_dir,
        allow_already_restored=True,
        full_undo=is_undo_resume,
        force=force,
    )

    if dry_run:
        return {
            "run_id": rid,
            "state": target["state"],
            "dry_run": True,
            "external_drift": drifted,
            "actions": [
                {k: v for k, v in a.items() if k not in ("backup_path", "entry")} for a in actions
            ],
        }

    if drifted and not force:
        raise RuntimeError(
            f"Recovery blocked due to external post-crash edits in {len(drifted)} file(s): "
            f"{', '.join(drifted[:5])}. Inspect changes or pass --force to overwrite."
        )

    exec_res = _execute_undo_actions(actions, tl_text_dir=tl_text_dir, force=force)

    now = utc_now_iso()
    with store.transaction() as conn:
        existing_run = conn.execute(
            "SELECT status FROM archive_runs WHERE run_id = ?", (rid,)
        ).fetchone()
        if existing_run is None:
            # Window A/B: DB transaction never committed; managed_files stayed at pre-image.
            conn.execute(
                """
                INSERT INTO archive_runs(
                    run_id, action, tl_root, archive_path, status,
                    folders_renamed, files_written, lines_archived, empty_files_archived, created_at, undone_at
                ) VALUES (?, 'recover', ?, ?, 'UNDONE', 0, 0, 0, 0, ?, ?)
                """,
                (
                    rid,
                    str(manifest.get("tl_root") or tl_text_dir.parent),
                    str(run_dir),
                    str(manifest.get("created_at") or now),
                    now,
                ),
            )
        elif existing_run["status"] == "ACTIVE":
            _apply_undo_db_updates(conn, rid=rid, manifest=manifest, now=now)
        # If existing_run['status'] == 'UNDONE': idempotent retry completing manifest flip only.

    final_state = "UNDONE" if is_undo_resume else "ROLLED_BACK"
    manifest["state"] = final_state
    if is_undo_resume:
        manifest["undone_at"] = now
    else:
        manifest["recovered_at"] = now
    _atomic_write_json(manifest_path, manifest)

    return {
        "run_id": rid,
        "state": final_state,
        "dry_run": False,
        "files_restored": exec_res["files_restored"],
        "files_removed": exec_res["files_removed"],
        "external_drift": drifted,
    }


def undo_run(
    *,
    store: WorkspaceStore,
    repair_skill_path: Path | None = None,
    tl_text_dir: Path,
    run_id: str | None = None,
    target_file: str | None = None,
    force: bool = False,
    archive_dir: Path | None = None,
) -> dict[str, Any]:
    """Revert an export/archive run (write-ahead, LIFO + hash verified) or selectively restore one file.

    - Selective file restore marks archived_lines.status = 'RESTORED' (intentional opt-out).
    - Full-run undo writes UNDO_IN_PROGRESS before mutating disk, supports crash-resumable retry,
      and marks archived_lines.status = 'UNDONE' (re-eligible for future runs).
    - Refuses to proceed whenever an unrecovered IN_PROGRESS / uncommitted COMMITTED / CORRUPT
      manifest (or an UNDO_IN_PROGRESS manifest for a different run) exists under archive_dir.
    """
    norm_target = target_file.replace("\\", "/") if target_file else None
    latest_active = store.conn.execute(
        "SELECT * FROM archive_runs WHERE status = 'ACTIVE' ORDER BY created_at DESC, run_id DESC LIMIT 1"
    ).fetchone()

    if run_id is None:
        row = latest_active
    else:
        row = store.conn.execute(
            "SELECT * FROM archive_runs WHERE run_id = ?", (run_id,)
        ).fetchone()

    scan_dir = (
        archive_dir
        if archive_dir is not None
        else (Path(str(row["archive_path"])).parent if row is not None else None)
    )
    if scan_dir is not None:
        pending = scan_pending_apply_manifests(
            archive_dir=scan_dir,
            store=store,
            tl_text_dir=tl_text_dir,
        )
        if pending:
            if (
                not norm_target
                and run_id is None
                and len(pending) == 1
                and pending[0].get("state") == "UNDO_IN_PROGRESS"
            ):
                pending_rid = str(pending[0]["run_id"])
                pending_row = store.conn.execute(
                    "SELECT * FROM archive_runs WHERE run_id = ?", (pending_rid,)
                ).fetchone()
                if pending_row is not None:
                    row = pending_row
            target_rid = str(row["run_id"]) if row is not None else None
            can_resume_self = (
                not norm_target
                and target_rid is not None
                and len(pending) == 1
                and pending[0].get("state") == "UNDO_IN_PROGRESS"
                and pending[0].get("run_id") == target_rid
            )
            if not can_resume_self:
                raise InterruptedApplyError(pending)

    if row is None:
        raise FileNotFoundError(
            "No active archive/export run found to undo."
            if run_id is None
            else f"Archive run not found: {run_id}"
        )

    rid = str(row["run_id"])
    run_dir = Path(str(row["archive_path"]))
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Archive manifest missing for run {rid}: {manifest_path}")
    manifest = parse_json_unique_object(manifest_path.read_text(encoding="utf-8"), context=str(manifest_path))
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Archive manifest is not a JSON object: {manifest_path}")

    is_resuming_undo = (not norm_target) and manifest.get("state") == "UNDO_IN_PROGRESS"

    # Enforce LIFO ordering on fresh full-run undo unless --force
    if (
        not norm_target
        and not force
        and not is_resuming_undo
        and latest_active is not None
        and str(latest_active["run_id"]) != rid
    ):
        raise RuntimeError(
            f"LIFO undo guard: run {rid} is not the latest active run "
            f"(latest is {latest_active['run_id']}). Undo latest first or pass --force."
        )

    # Validate run state and target Text root containment before any write
    if is_resuming_undo:
        if row["status"] not in ("ACTIVE", "UNDONE") or manifest.get("run_id") != rid:
            raise RuntimeError(f"Archive run {rid} cannot resume interrupted undo (status={row['status']!r}).")
    elif row["status"] != "ACTIVE" or manifest.get("run_id") != rid or manifest.get("state") != "COMMITTED":
        raise RuntimeError(f"Archive run {rid} is not active and committed.")

    root = Path(str(row["tl_root"])).resolve()
    manifest_tl_root = manifest.get("tl_root")
    tl_text_resolved = tl_text_dir.resolve()
    if (
        not manifest_tl_root
        or Path(str(manifest_tl_root)).resolve() != root
        or not tl_text_resolved.is_relative_to(root)
    ):
        raise RuntimeError(f"Restore root differs from recorded archive root for run {rid}.")
    manifest_tl_text = manifest.get("tl_text_dir")
    if manifest_tl_text and Path(str(manifest_tl_text)).resolve() != tl_text_resolved:
        raise RuntimeError(f"Restore Text directory differs from recorded manifest directory for run {rid}.")

    if rid.endswith("_repair") or "repair_sha" in manifest:
        from mimi.repair.journal import restore
        return restore(store, run_dir, rid, manifest, tl_text_dir, repair_skill_path,
                       force=force, target=norm_target)

    if norm_target:
        run_dir_resolved = run_dir.resolve()
        for section, subdir in (
            ("created_managed_files", None),
            ("recreated_managed_files", None),
            ("updated_managed_files", "prev_managed"),
            ("removed_managed_files", "removed_managed"),
            ("archived_files", "originals"),
            ("archived_empty_files", "empty_files"),
        ):
            for item in manifest.get(section, []):
                rel = item["rel_path"] if isinstance(item, dict) else str(item)
                if norm_target != rel:
                    continue
                dest = tl_text_dir / rel
                if dest.is_symlink() or not dest.resolve().is_relative_to(tl_text_resolved):
                    raise RuntimeError(f"Unsafe restore destination: {rel}")
                if (section == "removed_managed_files" and isinstance(item, dict)
                        and item.get("prev_existed") is False):
                    if dest.exists():
                        if not force or not dest.is_file():
                            raise RuntimeError(f"Unexpected recreated file: {rel}")
                        dest.unlink()
                    continue
                if subdir:
                    backup = run_dir / subdir / rel
                    digest = (
                        (item.get("prev_sha256") or item.get("pre_sha256"))
                        if isinstance(item, dict)
                        else ""
                    )
                    if (
                        backup.is_symlink()
                        or not backup.resolve().is_relative_to(run_dir_resolved)
                        or not backup.is_file()
                        or not digest
                        or _sha256_bytes(backup.read_bytes()) != digest
                    ):
                        raise RuntimeError(f"Missing or altered undo backup: {rel}")
                if section == "removed_managed_files" and dest.exists() and not force:
                    raise RuntimeError(f"Removed destination has been recreated: {rel}")

        restored_files = 0
        restored_empty_files = 0
        warnings: list[str] = []

        for entry in manifest.get("archived_empty_files", []):
            rel = str(entry["rel_path"])
            if rel != norm_target:
                continue
            backup = run_dir / "empty_files" / rel
            dest = tl_text_dir / rel
            if backup.is_file():
                if dest.exists() and not force:
                    warnings.append(f"Skipped restoring empty file (destination recreated): {rel}")
                    continue
                _atomic_write_bytes(dest, backup.read_bytes())
                restored_empty_files += 1
            else:
                warnings.append(f"Empty-file backup missing: {rel}")

        for entry in manifest.get("archived_files", []):
            rel = str(entry["rel_path"])
            if rel != norm_target:
                continue
            dest = tl_text_dir / rel
            orig_backup = run_dir / "originals" / rel
            if (
                dest.is_file()
                and orig_backup.is_file()
                and _sha256_bytes(dest.read_bytes()) == entry.get("post_sha256")
            ):
                _atomic_write_bytes(dest, orig_backup.read_bytes())
                restored_files += 1
            elif orig_backup.is_file() and not dest.exists():
                _atomic_write_bytes(dest, orig_backup.read_bytes())
                restored_files += 1
            else:
                raw_existing = dest.read_bytes() if dest.is_file() else b""
                has_bom = raw_existing.startswith(b"\xef\xbb\xbf") or bool(entry.get("has_bom", False))
                try:
                    existing = raw_existing.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise RuntimeError(
                        f"Cannot append archived lines to post-modified non-UTF-8 file {rel}: {exc}"
                    ) from exc
                existing_set = {ln.strip() for ln in existing.splitlines() if ln.strip()}
                append_lines = [
                    str(item["raw_line"])
                    for item in entry.get("removed_lines", [])
                    if str(item["raw_line"]).strip() not in existing_set
                ]
                if append_lines:
                    if existing and not existing.endswith(("\n", "\r")):
                        existing += "\n"
                    combined = existing + "".join(
                        ln if ln.endswith(("\n", "\r")) else f"{ln}\n" for ln in append_lines
                    )
                    out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + combined.encode("utf-8")
                    _atomic_write_bytes(dest, out_bytes)
                    warnings.append(
                        f"Appended {len(append_lines)} archived line(s) to post-modified file: {rel}"
                    )
                restored_files += 1

        with store.transaction() as conn:
            conn.execute(
                "UPDATE archived_lines SET status = 'RESTORED' "
                "WHERE run_id = ? AND original_rel_path = ?",
                (rid, norm_target),
            )
        return {
            "run_id": rid,
            "mode": "selective_file",
            "target_file": norm_target,
            "restored_files": restored_files,
            "restored_empty_files": restored_empty_files,
            "warnings": warnings,
        }

    # Full-run undo: preflight all files before mutating manifest or disk
    actions, drifted = _plan_undo_actions(
        manifest,
        run_dir=run_dir,
        tl_text_dir=tl_text_dir,
        allow_already_restored=is_resuming_undo,
        full_undo=True,
        force=force,
    )
    if drifted and not force:
        raise RuntimeError(
            f"Destination hash mismatch in file(s) modified after run {rid}: "
            f"{', '.join(drifted[:5])}. Sync edits or pass --force to undo."
        )

    now = utc_now_iso()
    # Step A: Write-ahead UNDO_IN_PROGRESS flush BEFORE any file mutation
    if manifest.get("state") != "UNDO_IN_PROGRESS":
        manifest["state"] = "UNDO_IN_PROGRESS"
        manifest["undo_started_at"] = now
        _atomic_write_json(manifest_path, manifest)

    # Step B: Execute idempotent file mutations
    exec_res = _execute_undo_actions(actions, tl_text_dir=tl_text_dir, force=force)

    # Step C: Idempotent atomic DB commit (only mutates if archive_runs.status == 'ACTIVE')
    with store.transaction() as conn:
        cur_run = conn.execute(
            "SELECT status FROM archive_runs WHERE run_id = ?", (rid,)
        ).fetchone()
        if cur_run is not None and cur_run["status"] == "ACTIVE":
            _apply_undo_db_updates(conn, rid=rid, manifest=manifest, now=now)

    # Step D: Finalize manifest state to UNDONE
    manifest["state"] = "UNDONE"
    manifest["undone_at"] = now
    _atomic_write_json(manifest_path, manifest)

    return {
        "run_id": rid,
        "mode": "full_run",
        "restored_files": exec_res["restored_files"],
        "restored_empty_files": exec_res["restored_empty_files"],
        "reverted_managed_files": exec_res["reverted_managed_files"],
        "warnings": exec_res["warnings"],
    }
