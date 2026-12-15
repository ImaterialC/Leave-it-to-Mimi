"""Direct DB-category XUAT exporter with X_legacy renaming and post-export duplicate archival."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.db.store import WorkspaceStore, utc_now_iso

from .archiver import (
    ArchiveSummary,
    archive_duplicates,
    find_duplicate_lines,
)
from .codec import (
    XuatCodecError,
    escape_xuat_field,
    format_mimi_header,
    parse_mimi_header,
    split_xuat_lines,
)
from .lookup_forms import compute_four_forms

STATUS_RANK = {
    "UNTRANSLATED": 0,
    "FLAGGED": 0,
    "STALE": 0,
    "SEEDED": 1,
    "DRAFT": 2,
    "REVIEWED": 3,
    "APPROVED": 4,
}

_PLACEHOLDER_TOKEN_RE = re.compile(r"\{(\d+)\}")


@dataclass(slots=True)
class ExportFilePlan:
    rel_path: str
    category: str
    unit_id: int | None
    tables: list[str]
    lines: list[str]
    entry_count: int
    content: str
    content_sha256: str


@dataclass(slots=True)
class ExportResult:
    run_id: str
    applied: bool
    dry_run: bool
    output_root: str
    files_planned: int
    entries_exported: int
    entries_skipped_codec: int
    folders_to_rename: list[tuple[str, str]] = field(default_factory=list)
    duplicate_candidates_count: int = 0
    duplicate_files_count: int = 0
    archive_summary: ArchiveSummary | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "applied": self.applied,
            "dry_run": self.dry_run,
            "output_root": self.output_root,
            "files_planned": self.files_planned,
            "entries_exported": self.entries_exported,
            "entries_skipped_codec": self.entries_skipped_codec,
            "folders_to_rename": [
                {"old": old, "new": new} for old, new in self.folders_to_rename
            ],
            "duplicate_candidates_count": self.duplicate_candidates_count,
            "duplicate_files_count": self.duplicate_files_count,
            "archive_summary": self.archive_summary.to_dict() if self.archive_summary else None,
            "warnings": self.warnings,
        }


def _make_run_id() -> str:
    return datetime.now(UTC).strftime("run_%Y%m%d_%H%M%S_%f")[:22]


def _build_skill_action_regex(jp: str, en: str) -> str | None:
    """Convert parameterized skill_action JP/EN with {0},{1} into a safe XUAT r: rule."""
    jp_parts = _PLACEHOLDER_TOKEN_RE.split(jp)
    if len(jp_parts) < 3:
        return None
    pattern_chunks: list[str] = ["^"]
    idx_to_group: dict[str, int] = {}
    group_num = 0
    for i, part in enumerate(jp_parts):
        if i % 2 == 0:
            pattern_chunks.append(re.escape(part).replace('"', '\\"'))
        else:
            group_num += 1
            idx_to_group[part] = group_num
            pattern_chunks.append(r"(\d+(?:\.\d+)?)")
    pattern_chunks.append("$")
    pattern = "".join(pattern_chunks)

    def _replace_en(match: re.Match[str]) -> str:
        g = idx_to_group.get(match.group(1))
        return f"${g}" if g is not None else match.group(0)

    rep = _PLACEHOLDER_TOKEN_RE.sub(_replace_en, en)
    rep = rep.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
    try:
        re.compile(pattern)
    except re.error:
        return None
    return f'r:"{pattern}"="{rep}"'


def _is_dir_mimi_managed(folder: Path, rel_folder: str, managed_paths: set[str]) -> bool:
    if any(p.startswith(f"{rel_folder}/") for p in managed_paths):
        return True
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fname in files:
            p = Path(root) / fname
            if not fname.casefold().endswith(".txt"):
                continue
            try:
                first_line = p.read_bytes()[:256].decode("utf-8-sig", errors="replace").splitlines()[0]
                if parse_mimi_header(first_line) is not None:
                    return True
            except (OSError, IndexError):
                continue
    return False


def _choose_legacy_name(parent: Path, name: str, *, is_dir: bool) -> str:
    if is_dir:
        candidate = f"{name}_legacy"
        idx = 2
        while (parent / candidate).exists():
            candidate = f"{name}_legacy_{idx}"
            idx += 1
        return candidate
    stem = Path(name).stem
    suffix = Path(name).suffix
    candidate = f"{stem}_legacy{suffix}"
    idx = 2
    while (parent / candidate).exists():
        candidate = f"{stem}_legacy_{idx}{suffix}"
        idx += 1
    return candidate


def _route_entry(row: dict[str, Any], unit_stems: dict[int, str]) -> tuple[str, int | None]:
    """Determine clean target relative path under Text/ for an entry."""
    folder = str(row["folder_name"])
    export_mode = str(row["export_mode"])
    if export_mode == "skill_action_regex":
        return f"{folder}/SkillActions_Regex.txt", None

    unit_id = row["primary_unit_id"]
    if row["owner_scope"] == "SINGLE_UNIT" and unit_id is not None:
        uid = int(unit_id)
        stem = unit_stems.get(uid, f"Unit_#{uid}")
        return f"{folder}/{stem}.txt", uid

    hint = str(row["file_stem_hint"] or "").strip()
    if hint:
        return f"{folder}/{hint}.txt", None
    if folder == "Skills":
        return "Skills/Shared_Skills.txt", None
    return f"{folder}/Shared.txt", None


def build_export_plans(
    *,
    store: WorkspaceStore,
    min_status: str = "REVIEWED",
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
) -> tuple[list[ExportFilePlan], int, list[str]]:
    """Compile eligible translations from mimi.db into deterministic ExportFilePlan objects."""
    min_rank = STATUS_RANK.get(min_status.upper(), STATUS_RANK["REVIEWED"])
    allowed_statuses = [st for st, rk in STATUS_RANK.items() if rk >= min_rank and rk > 0]
    placeholders = ",".join("?" for _ in allowed_statuses)

    sql = f"""
        SELECT
            e.entry_id, e.source_table, e.field_path, e.category, e.folder_name,
            e.file_stem_hint, e.export_mode, e.owner_scope, e.primary_unit_id,
            e.decoded_jp, t.en_text, t.status
        FROM entries e
        JOIN translations t ON t.entry_id = e.entry_id
        WHERE e.presence_status = 'ACTIVE'
          AND t.status IN ({placeholders})
    """
    params: list[Any] = list(allowed_statuses)
    if categories:
        cat_ph = ",".join("?" for _ in categories)
        sql += f" AND e.category IN ({cat_ph})"
        params.extend(categories)
    if unit_ids:
        uid_ph = ",".join("?" for _ in unit_ids)
        sql += f" AND e.primary_unit_id IN ({uid_ph})"
        params.extend(unit_ids)
    sql += " ORDER BY e.folder_name, e.primary_unit_id, e.source_table, e.field_path, e.entry_id"

    unit_stems = {
        int(r["unit_id"]): str(r["file_stem"])
        for r in store.conn.execute("SELECT unit_id, file_stem FROM units").fetchall()
    }

    rows = [dict(r) for r in store.conn.execute(sql, params).fetchall()]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    file_meta: dict[str, tuple[str, int | None]] = {}

    for r in rows:
        rel_path, uid = _route_entry(r, unit_stems)
        grouped[rel_path].append(r)
        file_meta[rel_path] = (str(r["category"]), uid)

    plans: list[ExportFilePlan] = []
    skipped_codec = 0
    warnings: list[str] = []

    for rel_path in sorted(grouped.keys()):
        items = grouped[rel_path]
        category, uid = file_meta[rel_path]
        tables = sorted({str(i["source_table"]) for i in items})
        header = format_mimi_header(category=category, tables=tables, unit_id=uid)

        lines: list[str] = [header, ""]
        seen_keys: dict[str, str] = {}
        current_section = ""
        exported_in_file = 0

        for item in items:
            jp = str(item["decoded_jp"])
            en = str(item["en_text"]).strip()
            if not en:
                continue
            section = f"{item['source_table']}.{item['field_path']}"
            if item["export_mode"] == "skill_action_regex":
                rule = _build_skill_action_regex(jp, en)
                if not rule:
                    skipped_codec += 1
                    continue
                if rule in seen_keys:
                    continue
                seen_keys[rule] = en
                if section != current_section:
                    if current_section:
                        lines.append("")
                    lines.append(f"// --- {section} ---")
                    current_section = section
                lines.append(rule)
                exported_in_file += 1
            else:
                try:
                    ek = escape_xuat_field(jp, is_key=True)
                    ev = escape_xuat_field(en, is_key=False)
                except XuatCodecError as exc:
                    skipped_codec += 1
                    warnings.append(f"Codec skip ({item['entry_id'][:8]}): {exc}")
                    continue
                forms = compute_four_forms(jp)
                if forms.trimmed_collapsed_sha in seen_keys:
                    if seen_keys[forms.trimmed_collapsed_sha] != en:
                        warnings.append(
                            f"Intra-file key conflict in {rel_path}: kept first value for {jp[:30]!r}"
                        )
                    continue
                seen_keys[forms.trimmed_collapsed_sha] = en
                if section != current_section:
                    if current_section:
                        lines.append("")
                    lines.append(f"// --- {section} ---")
                    current_section = section
                lines.append(f"{ek}={ev}")
                exported_in_file += 1

        if exported_in_file == 0:
            continue
        content = "\n".join(lines) + "\n"
        plans.append(
            ExportFilePlan(
                rel_path=rel_path,
                category=category,
                unit_id=uid,
                tables=tables,
                lines=lines,
                entry_count=exported_in_file,
                content=content,
                content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            )
        )

    return plans, skipped_codec, warnings


def export_translations(
    *,
    store: WorkspaceStore,
    tl_root: Path,
    tl_text_dir: Path,
    staging_dir: Path,
    archive_dir: Path,
    min_status: str = "REVIEWED",
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    apply_to_tl: bool = False,
    dry_run: bool = False,
    force_overwrite_manual: bool = False,
    archive_duplicates_mode: str = "prompt",  # "yes" | "no" | "prompt"
    confirm_archive_fn: Any = None,
) -> ExportResult:
    """Export translations to staging or directly into PriconneRe-TL/Text/ with legacy rename & archive."""
    plans, skipped_codec, warnings = build_export_plans(
        store=store,
        min_status=min_status,
        categories=categories,
        unit_ids=unit_ids,
    )
    run_id = _make_run_id()
    total_entries = sum(p.entry_count for p in plans)

    known_managed: dict[str, str] = {
        str(r["rel_path"]): str(r["file_sha256"])
        for r in store.conn.execute("SELECT rel_path, file_sha256 FROM managed_files").fetchall()
    }
    managed_paths = set(known_managed.keys())

    # Plan unmanaged folder/file renames to *_legacy
    target_folders = sorted({p.rel_path.split("/")[0] for p in plans if "/" in p.rel_path})
    renames_planned: list[tuple[str, str]] = []
    if tl_text_dir.is_dir():
        for folder in target_folders:
            fpath = tl_text_dir / folder
            if fpath.is_dir() and not _is_dir_mimi_managed(fpath, folder, managed_paths):
                legacy_name = _choose_legacy_name(tl_text_dir, folder, is_dir=True)
                renames_planned.append((folder, legacy_name))

    # Build projected managed key map to preview duplicate count even on dry-run
    projected_keys: dict[str, str] = {}
    for p in plans:
        for line in p.lines:
            if not line or line.startswith("//") or line.startswith(('r:"', 'sr:"')):
                continue
            if "=" in line:
                raw_k = line.split("=", 1)[0]
                forms = compute_four_forms(raw_k.replace("\\n", "\n").replace("%3D", "="))
                projected_keys[forms.trimmed_collapsed_sha] = p.rel_path

    if not apply_to_tl or dry_run:
        # Stage to out/xuat/ unless dry_run
        if not dry_run:
            for p in plans:
                dest = staging_dir / p.rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(p.content, encoding="utf-8", newline="\n")
        dup_cands, _ = (
            find_duplicate_lines(store=store, tl_text_dir=tl_text_dir, managed_keys=projected_keys)
            if tl_text_dir.is_dir()
            else ([], 0)
        )
        dup_files = len({c.rel_path for c in dup_cands})
        return ExportResult(
            run_id=run_id,
            applied=False,
            dry_run=dry_run,
            output_root=str(tl_text_dir if dry_run else staging_dir),
            files_planned=len(plans),
            entries_exported=total_entries,
            entries_skipped_codec=skipped_codec,
            folders_to_rename=renames_planned,
            duplicate_candidates_count=len(dup_cands),
            duplicate_files_count=dup_files,
            warnings=warnings,
        )

    # Guard against clobbering un-synced manual edits in Mimi-managed files
    if not force_overwrite_manual:
        dirty: list[str] = []
        for p in plans:
            dest = tl_text_dir / p.rel_path
            if dest.is_file() and p.rel_path in known_managed:
                cur_sha = hashlib.sha256(dest.read_bytes()).hexdigest()
                if cur_sha != known_managed[p.rel_path]:
                    dirty.append(p.rel_path)
        if dirty:
            raise RuntimeError(
                f"Manual edits detected in Mimi-managed file(s): {', '.join(dirty[:5])}. "
                f"Run 'mimi sync-edits' first or pass --force."
            )

    run_dir = archive_dir / run_id
    prev_managed_dir = run_dir / "prev_managed"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "tl_root": str(tl_root),
        "created_at": utc_now_iso(),
        "renames": [],
        "created_managed_files": [],
        "updated_managed_files": [],
        "archived_files": [],
        "archived_empty_files": [],
    }

    # 1. Execute unmanaged folder renames (X -> X_legacy)
    for old_rel, new_rel in renames_planned:
        shutil.move(str(tl_text_dir / old_rel), str(tl_text_dir / new_rel))
        manifest["renames"].append(
            {"old_rel_path": old_rel, "new_rel_path": new_rel, "is_dir": 1}
        )

    # 2. Write Mimi-managed files atomically (backing up previous managed versions)
    now = utc_now_iso()
    written_meta: list[tuple[str, str, int | None, str, int, str, str]] = []
    for p in plans:
        dest = tl_text_dir / p.rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_file():
            prev_bytes = dest.read_bytes()
            first = split_xuat_lines(prev_bytes.decode("utf-8-sig", errors="replace"))
            if first and parse_mimi_header(first[0]) is None and p.rel_path not in known_managed:
                # Single unmanaged file collision -> rename to *_legacy.txt
                leg_name = _choose_legacy_name(dest.parent, dest.name, is_dir=False)
                leg_rel = (dest.parent / leg_name).relative_to(tl_text_dir).as_posix()
                shutil.move(str(dest), str(dest.parent / leg_name))
                manifest["renames"].append(
                    {"old_rel_path": p.rel_path, "new_rel_path": leg_rel, "is_dir": 0}
                )
                manifest["created_managed_files"].append(p.rel_path)
            else:
                prev_sha = hashlib.sha256(prev_bytes).hexdigest()
                backup = prev_managed_dir / p.rel_path
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes(prev_bytes)
                manifest["updated_managed_files"].append(
                    {"rel_path": p.rel_path, "prev_sha256": prev_sha}
                )
        else:
            manifest["created_managed_files"].append(p.rel_path)

        tmp = dest.with_name(f".{dest.name}.mimi.tmp")
        tmp.write_bytes(p.content.encode("utf-8"))
        os.replace(tmp, dest)
        written_meta.append(
            (p.rel_path, p.category, p.unit_id, p.content_sha256, p.entry_count, run_id, now)
        )

    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    with store.transaction() as conn:
        conn.execute(
            """
            INSERT INTO archive_runs(
                run_id, action, tl_root, archive_path, status,
                folders_renamed, files_written, lines_archived, empty_files_archived, created_at
            ) VALUES (?, 'export', ?, ?, 'ACTIVE', ?, ?, 0, 0, ?)
            """,
            (run_id, str(tl_root), str(run_dir), len(manifest["renames"]), len(written_meta), now),
        )
        for item in manifest["renames"]:
            conn.execute(
                "INSERT INTO archive_renames(run_id, old_rel_path, new_rel_path, is_dir, status) "
                "VALUES (?, ?, ?, ?, 'ACTIVE')",
                (run_id, item["old_rel_path"], item["new_rel_path"], item["is_dir"]),
            )
        conn.executemany(
            """
            INSERT INTO managed_files(rel_path, category, unit_id, file_sha256, entry_count, last_run_id, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                category = excluded.category,
                unit_id = excluded.unit_id,
                file_sha256 = excluded.file_sha256,
                entry_count = excluded.entry_count,
                last_run_id = excluded.last_run_id,
                updated_at = excluded.updated_at
            """,
            written_meta,
        )

    # 3. Post-export duplicate detection & archive (default: Yes)
    dup_cands, skipped_restored = find_duplicate_lines(store=store, tl_text_dir=tl_text_dir)
    dup_files = len({c.rel_path for c in dup_cands})
    archive_summary: ArchiveSummary | None = None

    if dup_cands:
        should_archive = False
        if archive_duplicates_mode == "yes":
            should_archive = True
        elif archive_duplicates_mode == "no":
            should_archive = False
        elif callable(confirm_archive_fn):
            should_archive = bool(confirm_archive_fn(len(dup_cands), dup_files, run_id))

        if should_archive:
            archive_summary = archive_duplicates(
                store=store,
                tl_root=tl_root,
                tl_text_dir=tl_text_dir,
                archive_root=archive_dir,
                run_id=run_id,
                candidates=dup_cands,
                skipped_restored=skipped_restored,
            )

    return ExportResult(
        run_id=run_id,
        applied=True,
        dry_run=False,
        output_root=str(tl_text_dir),
        files_planned=len(plans),
        entries_exported=total_entries,
        entries_skipped_codec=skipped_codec,
        folders_to_rename=[(r["old_rel_path"], r["new_rel_path"]) for r in manifest["renames"]],
        duplicate_candidates_count=len(dup_cands),
        duplicate_files_count=dup_files,
        archive_summary=archive_summary,
        warnings=warnings,
    )
