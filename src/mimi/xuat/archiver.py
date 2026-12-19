"""Archive-first opt-in duplicate retirement and hash-verified LIFO undo engine."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.db.store import WorkspaceStore, utc_now_iso

from .codec import parse_mimi_header, parse_xuat_line, split_xuat_lines_with_eol
from .indexer import should_skip_text_file
from .lookup_forms import compute_four_forms
from .ownership import MANAGED_ROOT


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


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.mimi.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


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


def _load_or_init_manifest(manifest_path: Path, run_id: str, tl_root: Path) -> dict[str, Any]:
    if manifest_path.is_file():
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    return {
        "schema_version": 2,
        "state": "IN_PROGRESS",
        "run_id": run_id,
        "tl_root": str(tl_root),
        "created_at": utc_now_iso(),
        "created_managed_files": [],
        "updated_managed_files": [],
        "removed_managed_files": [],
        "archived_files": [],
        "archived_empty_files": [],
    }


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

    run_dir = archive_root / run_id
    originals_dir = run_dir / "originals"
    empty_dir = run_dir / "empty_files"
    manifest_path = run_dir / "manifest.json"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = _load_or_init_manifest(manifest_path, run_id, tl_root)

    if not selected:
        return ArchiveSummary(
            run_id=run_id,
            archive_path=str(run_dir),
            retire_mode=mode,
            files_modified=0,
            lines_archived=0,
            identical_archived=0,
            conflicting_archived=0,
            conflicting_skipped=conflicting_skipped,
            empty_files_archived=0,
            skipped_restored=skipped_restored,
        )

    by_file: dict[str, list[DuplicateCandidate]] = defaultdict(list)
    for cand in selected:
        by_file[cand.rel_path].append(cand)

    files_modified = 0
    lines_archived = 0
    identical_archived = 0
    conflicting_archived = 0
    empty_files_archived = 0
    warnings: list[str] = []
    db_archived_rows: list[tuple[Any, ...]] = []

    for rel, file_cands in sorted(by_file.items()):
        full = tl_text_dir / rel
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
        orig_backup = originals_dir / rel
        orig_backup.parent.mkdir(parents=True, exist_ok=True)
        orig_backup.write_bytes(raw_bytes)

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
            empty_dest = empty_dir / rel
            empty_dest.parent.mkdir(parents=True, exist_ok=True)
            empty_dest.write_bytes(raw_bytes)
            full.unlink()
            empty_files_archived += 1
            manifest["archived_empty_files"].append(
                {
                    "rel_path": rel,
                    "pre_sha256": pre_sha,
                    "line_count": len(file_cands),
                }
            )
        else:
            new_text = "".join(s + e for s, e in kept_parts)
            new_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + new_text.encode("utf-8")
            post_sha = _sha256_bytes(new_bytes)
            _atomic_write_bytes(full, new_bytes)
            manifest["archived_files"].append(
                {
                    "rel_path": rel,
                    "pre_sha256": pre_sha,
                    "post_sha256": post_sha,
                    "has_bom": has_bom,
                    "removed_lines": [
                        {
                            "line_no": c.line_no,
                            "raw_line": c.raw_line,
                            "decoded_key": c.decoded_key,
                            "superseded_by": c.superseded_by_rel_path,
                            "is_identical": c.is_identical,
                        }
                        for c in file_cands
                    ],
                }
            )

        files_modified += 1
        lines_archived += len(file_cands)
        for c in file_cands:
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

    manifest["state"] = "COMMITTED"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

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

    return ArchiveSummary(
        run_id=run_id,
        archive_path=str(run_dir),
        retire_mode=mode,
        files_modified=files_modified,
        lines_archived=lines_archived,
        identical_archived=identical_archived,
        conflicting_archived=conflicting_archived,
        conflicting_skipped=conflicting_skipped,
        empty_files_archived=empty_files_archived,
        skipped_restored=skipped_restored,
        warnings=warnings,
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


def undo_run(
    *,
    store: WorkspaceStore,
    tl_text_dir: Path,
    run_id: str | None = None,
    target_file: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Revert an export/archive run (LIFO + destination hash verified) or selectively restore one file.

    - Selective file restore marks archived_lines.status = 'RESTORED' (intentional opt-out).
    - Full-run undo marks archived_lines.status = 'UNDONE' (re-eligible for future runs).
    """
    latest_active = store.conn.execute(
        "SELECT * FROM archive_runs WHERE status = 'ACTIVE' ORDER BY created_at DESC, run_id DESC LIMIT 1"
    ).fetchone()

    if run_id is None:
        row = latest_active
    else:
        row = store.conn.execute(
            "SELECT * FROM archive_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    if row is None:
        raise FileNotFoundError(
            "No active archive/export run found to undo."
            if run_id is None
            else f"Archive run not found: {run_id}"
        )

    rid = str(row["run_id"])
    norm_target = target_file.replace("\\", "/") if target_file else None

    # Enforce LIFO ordering on full-run undo unless --force
    if (
        not norm_target
        and not force
        and latest_active is not None
        and str(latest_active["run_id"]) != rid
    ):
        raise RuntimeError(
            f"LIFO undo guard: run {rid} is not the latest active run "
            f"(latest is {latest_active['run_id']}). Undo latest first or pass --force."
        )

    run_dir = Path(str(row["archive_path"]))
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Archive manifest missing for run {rid}: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Validate run state, target Text root containment, backup integrity, and orphan absence before any write
    if row["status"] != "ACTIVE" or manifest.get("run_id") != rid or manifest.get("state") != "COMMITTED":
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
    run_dir_resolved = run_dir.resolve()
    for section, subdir in (
        ("created_managed_files", None),
        ("updated_managed_files", "prev_managed"),
        ("removed_managed_files", "removed_managed"),
        ("archived_files", "originals"),
        ("archived_empty_files", "empty_files"),
    ):
        for item in manifest.get(section, []):
            rel = item["rel_path"] if isinstance(item, dict) else str(item)
            if norm_target and norm_target != rel:
                continue
            dest = tl_text_dir / rel
            if dest.is_symlink() or not dest.resolve().is_relative_to(tl_text_resolved):
                raise RuntimeError(f"Unsafe restore destination: {rel}")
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

    # Destination hash preflight on full-run undo (refuse to clobber post-run external edits without --force)
    if not norm_target and not force:
        drifted: list[str] = []
        for entry in manifest.get("created_managed_files", []):
            rel = entry["rel_path"] if isinstance(entry, dict) else str(entry)
            expected_post = entry.get("post_sha256", "") if isinstance(entry, dict) else ""
            p = tl_text_dir / rel
            if p.is_file() and expected_post and _sha256_bytes(p.read_bytes()) != expected_post:
                drifted.append(rel)
        for item in manifest.get("updated_managed_files", []):
            rel = str(item["rel_path"])
            expected_post = str(item.get("post_sha256", ""))
            p = tl_text_dir / rel
            if p.is_file() and expected_post and _sha256_bytes(p.read_bytes()) != expected_post:
                drifted.append(rel)
        if drifted:
            raise RuntimeError(
                f"Destination hash mismatch in managed file(s) modified after run {rid}: "
                f"{', '.join(drifted[:5])}. Sync edits or pass --force to undo."
            )

    restored_files = 0
    restored_empty_files = 0
    reverted_managed = 0
    warnings: list[str] = []

    # 1. Restore archived empty files
    for entry in manifest.get("archived_empty_files", []):
        rel = str(entry["rel_path"])
        if norm_target and rel != norm_target:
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

    # 2. Restore archived lines in modified unmanaged files
    for entry in manifest.get("archived_files", []):
        rel = str(entry["rel_path"])
        if norm_target and rel != norm_target:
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
            # File was edited after archival -> preserve BOM + idempotently append missing lines
            raw_existing = dest.read_bytes() if dest.is_file() else b""
            has_bom = raw_existing.startswith(b"\xef\xbb\xbf") or bool(entry.get("has_bom", False))
            existing = raw_existing.decode("utf-8-sig", errors="replace")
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
                warnings.append(f"Appended {len(append_lines)} archived line(s) to post-modified file: {rel}")
            restored_files += 1

    now = utc_now_iso()
    if norm_target:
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

    # 3. Full run undo: remove newly created managed files, restore updated & removed managed files
    for entry in manifest.get("created_managed_files", []):
        rel = entry["rel_path"] if isinstance(entry, dict) else str(entry)
        p = tl_text_dir / rel
        if p.is_file():
            p.unlink()
            reverted_managed += 1
            _prune_empty_managed_dirs(p.parent, tl_text_dir)

    for item in manifest.get("updated_managed_files", []):
        rel = str(item["rel_path"])
        prev_backup = run_dir / "prev_managed" / rel
        if prev_backup.is_file():
            _atomic_write_bytes(tl_text_dir / rel, prev_backup.read_bytes())
            reverted_managed += 1

    for item in manifest.get("removed_managed_files", []):
        rel = str(item["rel_path"])
        rem_backup = run_dir / "removed_managed" / rel
        if rem_backup.is_file():
            _atomic_write_bytes(tl_text_dir / rel, rem_backup.read_bytes())
            reverted_managed += 1

    with store.transaction() as conn:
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
        for item in manifest.get("updated_managed_files", []):
            prev_sha = str(item.get("prev_sha256", ""))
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
                        now,
                        str(item["rel_path"]),
                    ),
                )
        for item in manifest.get("removed_managed_files", []):
            prev_sha = str(item.get("prev_sha256", ""))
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
                        now,
                        str(item.get("prev_min_status", "REVIEWED")),
                    ),
                )

    return {
        "run_id": rid,
        "mode": "full_run",
        "restored_files": restored_files,
        "restored_empty_files": restored_empty_files,
        "reverted_managed_files": reverted_managed,
        "warnings": warnings,
    }
