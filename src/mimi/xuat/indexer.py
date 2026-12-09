"""Read-only PriconneRe-TL indexer, auditor, and conservative seeder (ADR-0006, ADR-0008)."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mimi.config import ensure_within_root, is_reparse_or_symlink, reject_link_components
from mimi.exit_codes import CliUsageError, PathSafetyError, StateDBBusyError, XuatCodecError
from mimi.state.db import is_busy_error
from mimi.state.transitions import (
    create_revision,
    record_state_event,
    transition_work_state,
    utc_now_iso,
)
from mimi.xuat.codec import parse_xuat_line, validate_xuat_literal_pair
from mimi.xuat.lookup_forms import compute_whitespace_forms
from mimi.xuat.tags import validate_tags_and_placeholders

MANAGED_HEADER_MARKERS = ("// mimi:managed", "# mimi:managed")
MAX_ZIP_ENTRY_BYTES = 32 * 1024 * 1024  # 32 MiB defensive cap per archive member


@dataclass(frozen=True)
class IndexSummary:
    """Structured result from indexing a PriconneRe-TL translation tree."""

    root_path: str
    root_kind: str
    files_indexed: int
    zip_members_indexed: int
    files_ignored: int
    keys_indexed: int
    managed_keys: int
    unmanaged_keys: int
    regex_lines: int
    directive_lines: int
    anomalies: list[dict[str, Any]]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "root_path": self.root_path,
            "root_kind": self.root_kind,
            "files_indexed": self.files_indexed,
            "zip_members_indexed": self.zip_members_indexed,
            "files_ignored": self.files_ignored,
            "keys_indexed": self.keys_indexed,
            "managed_keys": self.managed_keys,
            "unmanaged_keys": self.unmanaged_keys,
            "regex_lines": self.regex_lines,
            "directive_lines": self.directive_lines,
            "anomaly_count": len(self.anomalies),
        }


@dataclass(frozen=True)
class SeedSummary:
    """Structured result from conservative PRICONNERE_SEED seeding."""

    snapshot_id: int
    dry_run: bool
    eligible_entries: int
    matched_exact: int
    seeded_drafted: int
    skipped_already_translated: int
    skipped_ambiguous: int
    skipped_codec_hazard: int
    skipped_tag_mismatch: int
    warnings: list[dict[str, Any]]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "dry_run": self.dry_run,
            "eligible_entries": self.eligible_entries,
            "matched_exact": self.matched_exact,
            "seeded_drafted": self.seeded_drafted,
            "skipped_already_translated": self.skipped_already_translated,
            "skipped_ambiguous": self.skipped_ambiguous,
            "skipped_codec_hazard": self.skipped_codec_hazard,
            "skipped_tag_mismatch": self.skipped_tag_mismatch,
            "warning_count": len(self.warnings),
        }


def _should_ignore_filename(filename: str) -> bool:
    """Mirror XUAT TextTranslationCache.GetTranslationFiles exclusions (ADR-0008)."""
    lower = filename.lower()
    if lower.startswith("."):
        return True
    if lower.endswith("resizer.txt"):
        return True
    if ".txt.bak" in lower or lower.endswith((".bak", ".bak2", ".tmp", ".orig")):
        return True
    return not lower.endswith((".txt", ".zip"))


def _detect_managed_status(lines: list[str], rel_path: str) -> tuple[str, str | None]:
    """Identify Mimi-managed `.txt` files vs unmanaged upstream PriconneRe-TL files."""
    for raw in lines[:10]:
        norm = raw.strip().lower()
        for marker in MANAGED_HEADER_MARKERS:
            if norm.startswith(marker):
                rest = raw.strip()[len(marker) :].strip()
                return "MANAGED", rest or "mimi"
    lower_rel = rel_path.replace("\\", "/").lower()
    if lower_rel.startswith("mimi/") or "/mimi/" in lower_rel:
        return "MANAGED", "mimi"
    return "UNMANAGED", None


def _resolve_tl_scan_root(tl_root: Path) -> Path:
    """Validate *tl_root* (no symlinks/reparse points) and resolve Translation/en/Text if present."""
    safe_root = reject_link_components(tl_root)
    if not safe_root.exists():
        raise CliUsageError(
            f"PriconneRe-TL root directory does not exist: {safe_root}",
            error_code="TL_ROOT_NOT_FOUND",
            detail={"tl_root": str(safe_root)},
        )
    st = os.lstat(safe_root)
    if not stat.S_ISDIR(st.st_mode):
        raise CliUsageError(
            f"PriconneRe-TL root path is not a directory: {safe_root}",
            error_code="TL_ROOT_NOT_DIRECTORY",
            detail={"tl_root": str(safe_root)},
        )
    canonical_sub = safe_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    if canonical_sub.exists():
        return ensure_within_root(canonical_sub, safe_root)
    return safe_root.resolve(strict=True)


def _discover_tl_sources(scan_root: Path) -> tuple[list[Path], int]:
    """Recursively discover `.txt` and `.zip` files under *scan_root*, rejecting links."""
    discovered: list[Path] = []
    ignored_count = 0

    for dirpath, dirnames, filenames in os.walk(scan_root, followlinks=False):
        base = Path(dirpath)
        ensure_within_root(base, scan_root)

        safe_dirs: list[str] = []
        for dname in sorted(dirnames):
            child_dir = base / dname
            if is_reparse_or_symlink(child_dir):
                raise PathSafetyError(
                    f"Symlink or reparse point directory forbidden inside TL root: {child_dir}",
                    error_code="REPARSE_OR_SYMLINK_FORBIDDEN",
                    detail={"path": str(child_dir)},
                )
            if dname.startswith("."):
                continue
            safe_dirs.append(dname)
        dirnames[:] = safe_dirs

        for fname in sorted(filenames):
            candidate = base / fname
            if is_reparse_or_symlink(candidate):
                raise PathSafetyError(
                    f"Symlink or reparse point file forbidden inside TL root: {candidate}",
                    error_code="REPARSE_OR_SYMLINK_FORBIDDEN",
                    detail={"path": str(candidate)},
                )
            ensure_within_root(candidate, scan_root)
            if _should_ignore_filename(fname):
                ignored_count += 1
                continue
            discovered.append(candidate)

    return discovered, ignored_count


def _extract_zip_txt_members(
    zip_path: Path,
    rel_zip_posix: str,
) -> list[tuple[str, bytes]]:
    """Read `.txt` members from a `.zip` translation archive fail-closed (ADR-0008)."""
    members: list[tuple[str, bytes]] = []
    try:
        with zipfile.ZipFile(zip_path, mode="r") as archive:
            for info in sorted(archive.infolist(), key=lambda item: item.filename):
                if info.is_dir():
                    continue
                member_name = info.filename.replace("\\", "/")
                if member_name.startswith("/") or ".." in member_name.split("/"):
                    raise PathSafetyError(
                        f"Unsafe zip member path in {rel_zip_posix}: {info.filename!r}",
                        error_code="ZIP_SLIP_BLOCKED",
                        detail={"zip": rel_zip_posix, "member": info.filename},
                    )
                leaf = member_name.rsplit("/", 1)[-1]
                if not leaf.lower().endswith(".txt") or leaf.lower().endswith("resizer.txt"):
                    continue
                if info.file_size > MAX_ZIP_ENTRY_BYTES:
                    raise CliUsageError(
                        f"Zip member exceeds size cap ({MAX_ZIP_ENTRY_BYTES} bytes): "
                        f"{rel_zip_posix}!/{member_name}",
                        error_code="ZIP_MEMBER_TOO_LARGE",
                    )
                raw_bytes = archive.read(info)
                members.append((f"{rel_zip_posix}!/{member_name}", raw_bytes))
    except (zipfile.BadZipFile, OSError) as exc:
        raise CliUsageError(
            f"Unreadable or corrupt XUAT translation archive `{rel_zip_posix}`: {exc}",
            error_code="CORRUPT_TL_ZIP_ARCHIVE",
            detail={"path": rel_zip_posix, "error": str(exc)},
        ) from exc
    return members


def _parse_text_source(
    rel_path: str,
    raw_bytes: bytes,
) -> tuple[str, int, str, str | None, list[dict[str, Any]], int, int, list[dict[str, Any]]]:
    """Decode UTF-8-SIG content and parse all XUAT lines."""
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CliUsageError(
            f"Non-UTF-8 encoding in translation file `{rel_path}`: {exc}",
            error_code="TL_FILE_INVALID_UTF8",
            detail={"rel_path": rel_path},
        ) from exc

    lines = text.splitlines()
    managed_status, owner_tag = _detect_managed_status(lines, rel_path)
    entries: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    regex_count = 0
    directive_count = 0

    for line_no, raw_line in enumerate(lines, start=1):
        parsed = parse_xuat_line(raw_line, line_no=line_no)
        if parsed.kind in ("BLANK", "COMMENT"):
            continue
        if parsed.kind == "DIRECTIVE":
            directive_count += 1
            continue
        if parsed.kind == "REGEX":
            regex_count += 1
            anomalies.append(
                {
                    "code": "REGEX_DIRECTIVE",
                    "rel_path": rel_path,
                    "line_no": line_no,
                    "detail": "Regex directive line preserved as audit finding (not seeded).",
                }
            )
            continue
        if parsed.kind == "ANOMALY":
            anomalies.append(
                {
                    "code": parsed.anomaly_code or "MALFORMED_LINE",
                    "rel_path": rel_path,
                    "line_no": line_no,
                    "detail": parsed.anomaly_detail or "",
                }
            )
            continue

        assert parsed.raw_key is not None
        assert parsed.decoded_key is not None
        assert parsed.decoded_value is not None

        if parsed.has_percent3d_hazard:
            anomalies.append(
                {
                    "code": "PERCENT3D_HAZARD",
                    "rel_path": rel_path,
                    "line_no": line_no,
                    "detail": "Legacy %3D sequence decoded as '='.",
                }
            )

        forms = compute_whitespace_forms(parsed.decoded_key)
        key_sha256 = hashlib.sha256(parsed.decoded_key.encode("utf-8")).hexdigest()
        entries.append(
            {
                "line_no": line_no,
                "raw_key": parsed.raw_key,
                "decoded_key": parsed.decoded_key,
                "decoded_value": parsed.decoded_value,
                "key_sha256": key_sha256,
                "form_exact": forms.exact,
                "form_trimmed": forms.trimmed,
                "form_ws_collapsed": forms.ws_collapsed,
                "form_trimmed_ws_collapsed": forms.trimmed_ws_collapsed,
                "managed_status": managed_status,
                "owner_tag": owner_tag,
            }
        )

    return (
        file_sha256,
        len(lines),
        managed_status,
        owner_tag,
        entries,
        regex_count,
        directive_count,
        anomalies,
    )


def index_tl_root(
    conn: sqlite3.Connection,
    tl_root: str | Path,
    *,
    root_kind: str = "priconnere_tl",
) -> IndexSummary:
    """Scan *tl_root* read-only and atomically index all XUAT keys into State DB."""
    scan_root = _resolve_tl_scan_root(Path(tl_root))
    sources, ignored_count = _discover_tl_sources(scan_root)

    parsed_files: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    total_regex = 0
    total_directives = 0
    zip_members_count = 0

    for src_path in sources:
        rel_posix = src_path.relative_to(scan_root).as_posix()
        if src_path.suffix.lower() == ".zip":
            members = _extract_zip_txt_members(src_path, rel_posix)
            zip_members_count += len(members)
            for member_rel, member_bytes in members:
                (
                    sha256,
                    line_count,
                    _mstatus,
                    _owner,
                    entries,
                    rx_cnt,
                    dir_cnt,
                    file_anoms,
                ) = _parse_text_source(member_rel, member_bytes)
                parsed_files.append(
                    {
                        "rel_path": member_rel,
                        "file_sha256": sha256,
                        "line_count": line_count,
                        "entries": entries,
                    }
                )
                total_regex += rx_cnt
                total_directives += dir_cnt
                anomalies.extend(file_anoms)
        else:
            raw_bytes = src_path.read_bytes()
            (
                sha256,
                line_count,
                _mstatus,
                _owner,
                entries,
                rx_cnt,
                dir_cnt,
                file_anoms,
            ) = _parse_text_source(rel_posix, raw_bytes)
            parsed_files.append(
                {
                    "rel_path": rel_posix,
                    "file_sha256": sha256,
                    "line_count": line_count,
                    "entries": entries,
                }
            )
            total_regex += rx_cnt
            total_directives += dir_cnt
            anomalies.extend(file_anoms)

    # Detect duplicate exact keys across indexed files for audit visibility
    seen_key_values: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    managed_keys = 0
    unmanaged_keys = 0
    total_keys = 0

    for pf in parsed_files:
        for item in pf["entries"]:
            total_keys += 1
            if item["managed_status"] == "MANAGED":
                managed_keys += 1
            else:
                unmanaged_keys += 1
            seen_key_values[item["decoded_key"]].append(
                (pf["rel_path"], item["line_no"], item["decoded_value"])
            )

    for key_text, occurrences in sorted(seen_key_values.items()):
        if len(occurrences) < 2:
            continue
        distinct_vals = {val for _, _, val in occurrences}
        code = "DUPLICATE_IDENTICAL" if len(distinct_vals) == 1 else "DUPLICATE_CONFLICT"
        anomalies.append(
            {
                "code": code,
                "key_sha256": hashlib.sha256(key_text.encode("utf-8")).hexdigest(),
                "occurrences": [
                    {"rel_path": rp, "line_no": ln} for rp, ln, _ in occurrences[:10]
                ],
                "distinct_values": len(distinct_vals),
            }
        )

    now_utc = utc_now_iso()
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DELETE FROM external_files WHERE root_kind = ?;", (root_kind,))
        for pf in parsed_files:
            cur = conn.execute(
                "INSERT INTO external_files("
                "root_kind, rel_path, file_sha256, line_count, indexed_at"
                ") VALUES (?, ?, ?, ?, ?);",
                (root_kind, pf["rel_path"], pf["file_sha256"], pf["line_count"], now_utc),
            )
            if cur.lastrowid is None:
                raise RuntimeError("Failed to insert external_files row.")
            file_id = int(cur.lastrowid)
            if pf["entries"]:
                conn.executemany(
                    "INSERT INTO external_keys("
                    "file_id, line_no, raw_key, decoded_key, decoded_value, key_sha256, "
                    "form_exact, form_trimmed, form_ws_collapsed, form_trimmed_ws_collapsed, "
                    "managed_status, owner_tag"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    [
                        (
                            file_id,
                            e["line_no"],
                            e["raw_key"],
                            e["decoded_key"],
                            e["decoded_value"],
                            e["key_sha256"],
                            e["form_exact"],
                            e["form_trimmed"],
                            e["form_ws_collapsed"],
                            e["form_trimmed_ws_collapsed"],
                            e["managed_status"],
                            e["owner_tag"],
                        )
                        for e in pf["entries"]
                    ],
                )

        record_state_event(
            conn,
            entity_type="external_index",
            entity_id=root_kind,
            from_state=None,
            to_state="INDEXED",
            actor="xuat_indexer",
            reason="TL_ROOT_INDEXED",
            detail={
                "files_indexed": len(parsed_files),
                "keys_indexed": total_keys,
                "anomaly_count": len(anomalies),
            },
            created_at=now_utc,
        )
        conn.execute("COMMIT;")
    except sqlite3.OperationalError as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        if is_busy_error(exc):
            raise StateDBBusyError(f"State DB locked during index-tl: {exc}") from exc
        raise
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise

    return IndexSummary(
        root_path=str(scan_root),
        root_kind=root_kind,
        files_indexed=len(parsed_files),
        zip_members_indexed=zip_members_count,
        files_ignored=ignored_count,
        keys_indexed=total_keys,
        managed_keys=managed_keys,
        unmanaged_keys=unmanaged_keys,
        regex_lines=total_regex,
        directive_lines=total_directives,
        anomalies=anomalies,
    )


def _resolve_target_snapshot(conn: sqlite3.Connection, snapshot_id: int | None) -> int:
    if snapshot_id is not None:
        row = conn.execute(
            "SELECT snapshot_id, status FROM master_snapshots WHERE snapshot_id = ?;",
            (snapshot_id,),
        ).fetchone()
        if row is None:
            raise CliUsageError(
                f"Snapshot {snapshot_id} does not exist.",
                error_code="SNAPSHOT_NOT_FOUND",
                detail={"snapshot_id": snapshot_id},
            )
        if str(row[1]) != "COMPLETE":
            raise CliUsageError(
                f"Snapshot {snapshot_id} has status `{row[1]}`; only COMPLETE snapshots "
                "are supported.",
                error_code="SNAPSHOT_NOT_COMPLETE",
                detail={"snapshot_id": snapshot_id, "status": str(row[1])},
            )
        return int(row[0])

    row = conn.execute(
        "SELECT snapshot_id FROM master_snapshots "
        "WHERE status = 'COMPLETE' ORDER BY snapshot_id DESC LIMIT 1;"
    ).fetchone()
    if row is None:
        raise CliUsageError(
            "No COMPLETE snapshot exists in State DB (run `mimi ingest` first).",
            error_code="NO_COMPLETE_SNAPSHOT",
        )
    return int(row[0])


def seed_from_external_keys(
    conn: sqlite3.Connection,
    *,
    snapshot_id: int | None = None,
    dry_run: bool = False,
) -> SeedSummary:
    """Conservatively seed exact-matched PriconneRe-TL translations as DRAFTED only (ADR-0006).

    Never promotes any entry to APPROVED. Skips ambiguous keys (conflicting external values),
    codec hazards (//, %3D, r:/sr:), and placeholder/tag mismatches with structured warnings.
    """
    target_sid = _resolve_target_snapshot(conn, snapshot_id)

    ext_rows = conn.execute(
        "SELECT decoded_key, decoded_value, ef.rel_path, ek.line_no "
        "FROM external_keys AS ek "
        "JOIN external_files AS ef ON ef.file_id = ek.file_id "
        "ORDER BY ef.rel_path ASC, ek.line_no ASC;"
    ).fetchall()
    ext_by_key: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    for dkey, dval, rel_path, line_no in ext_rows:
        ext_by_key[str(dkey)].append((str(dval), str(rel_path), int(line_no)))

    snap_rows = conn.execute(
        """
        SELECT
            se.entry_id,
            se.source_version_id,
            sv.key_text,
            ew.workflow_state
        FROM snapshot_entries AS se
        JOIN entries AS e
            ON e.entry_id = se.entry_id
        JOIN source_versions AS sv
            ON sv.source_version_id = se.source_version_id
           AND sv.entry_id = se.entry_id
        JOIN entry_work AS ew
            ON ew.entry_id = se.entry_id
           AND ew.source_version_id = se.source_version_id
        WHERE se.snapshot_id = ?
          AND e.presence = 'ACTIVE'
        ORDER BY se.entry_id ASC;
        """,
        (target_sid,),
    ).fetchall()

    matched_exact = 0
    seeded_drafted = 0
    skipped_already_translated = 0
    skipped_ambiguous = 0
    skipped_codec_hazard = 0
    skipped_tag_mismatch = 0
    warnings: list[dict[str, Any]] = []
    seed_plan: list[tuple[str, int, str, str, int]] = []

    for entry_id, sv_id, key_text, wf_state in snap_rows:
        eid = str(entry_id)
        sv = int(sv_id)
        ktext = str(key_text)
        state = str(wf_state)

        candidates = ext_by_key.get(ktext)
        if not candidates:
            continue
        matched_exact += 1

        if state not in ("UNTRANSLATED", "NEEDS_RETRANSLATION"):
            skipped_already_translated += 1
            continue

        distinct_vals = sorted({val for val, _, _ in candidates})
        if len(distinct_vals) > 1:
            skipped_ambiguous += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_AMBIGUOUS_EXTERNAL",
                    "message": (
                        f"Skipped seeding {eid}: {len(distinct_vals)} conflicting external values."
                    ),
                    "detail": {"entry_id": eid, "distinct_values": len(distinct_vals)},
                }
            )
            continue

        chosen_val, src_rel, src_line = candidates[0]
        try:
            validate_xuat_literal_pair(ktext, chosen_val)
        except XuatCodecError as exc:
            skipped_codec_hazard += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_CODEC_HAZARD",
                    "message": f"Skipped seeding {eid}: {exc.error_code}",
                    "detail": {
                        "entry_id": eid,
                        "source_file": src_rel,
                        "line_no": src_line,
                        "codec_error": exc.error_code,
                    },
                }
            )
            continue

        tag_check = validate_tags_and_placeholders(ktext, chosen_val)
        if not tag_check.ok:
            skipped_tag_mismatch += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_TAG_MISMATCH",
                    "message": f"Skipped seeding {eid}: {', '.join(tag_check.errors)}",
                    "detail": {
                        "entry_id": eid,
                        "source_file": src_rel,
                        "line_no": src_line,
                        "tag_errors": list(tag_check.errors),
                    },
                }
            )
            continue

        seed_plan.append((eid, sv, chosen_val, src_rel, src_line))

    if not dry_run and seed_plan:
        now_utc = utc_now_iso()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            for eid, sv, chosen_val, src_rel, src_line in seed_plan:
                rev_id = create_revision(
                    conn,
                    entry_id=eid,
                    source_version_id=sv,
                    target_text=chosen_val,
                    origin="PRICONNERE_SEED",
                    notes=f"seeded from {src_rel}:{src_line}",
                    created_at=now_utc,
                )
                transition_work_state(
                    conn,
                    entry_id=eid,
                    source_version_id=sv,
                    to_state="DRAFTED",
                    actor="priconnere_seeder",
                    reason="PRICONNERE_SEED_IMPORT",
                    selected_revision_id=rev_id,
                    detail={"source_file": src_rel, "line_no": src_line},
                    now_utc=now_utc,
                )
                seeded_drafted += 1
            conn.execute("COMMIT;")
        except sqlite3.OperationalError as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            if is_busy_error(exc):
                raise StateDBBusyError(f"State DB locked during seed-tl: {exc}") from exc
            raise
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    else:
        seeded_drafted = len(seed_plan)

    return SeedSummary(
        snapshot_id=target_sid,
        dry_run=dry_run,
        eligible_entries=len(snap_rows),
        matched_exact=matched_exact,
        seeded_drafted=seeded_drafted,
        skipped_already_translated=skipped_already_translated,
        skipped_ambiguous=skipped_ambiguous,
        skipped_codec_hazard=skipped_codec_hazard,
        skipped_tag_mismatch=skipped_tag_mismatch,
        warnings=warnings,
    )
