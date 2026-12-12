"""Read-only PriconneRe-TL indexer, auditor, and conservative seeder (ADR-0006, ADR-0008)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import zipfile
import zlib
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any

from mimi.config import ensure_within_root, is_reparse_or_symlink, reject_link_components
from mimi.exit_codes import (
    CliUsageError,
    MimiError,
    PathSafetyError,
    StateDBBusyError,
    XuatCodecError,
)
from mimi.state.db import is_busy_error
from mimi.state.transitions import (
    create_revision,
    record_state_event,
    transition_work_state,
    utc_now_iso,
)
from mimi.xuat.codec import (
    encode_xuat_segment,
    parse_xuat_line,
    split_xuat_lines,
    validate_xuat_literal_pair,
)
from mimi.xuat.lookup_forms import WhitespaceForms, compute_whitespace_forms
from mimi.xuat.regex_rules import (
    CompiledExternalRegex,
    ScopeTracker,
    compile_external_regex_rule,
    evaluate_external_regexes_detailed,
    parse_scope_json,
)
from mimi.xuat.tags import validate_tags_and_placeholders

MANAGED_HEADER_MARKERS = ("// mimi:managed", "# mimi:managed")
MAX_TEXT_FILE_BYTES = 32 * 1024 * 1024  # 32 MiB defensive cap per regular .txt file
MAX_ZIP_ENTRY_BYTES = 32 * 1024 * 1024  # 32 MiB defensive cap per zip member (streamed)
MAX_ZIP_TOTAL_BYTES = 128 * 1024 * 1024  # 128 MiB aggregate decompressed cap per zip archive
MAX_ZIP_MEMBERS = 4_096  # Defensive member-count cap per zip archive
MAX_TOTAL_INDEX_BYTES = 256 * 1024 * 1024  # 256 MiB aggregate cap per index-tl run
_READ_CHUNK_BYTES = 64 * 1024
_INDEX_WRITE_CACHE_KIB = 128 * 1024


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
    encoding_hazard_count: int
    encoding_hazard_files_count: int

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
            "encoding_hazard_count": self.encoding_hazard_count,
            "encoding_hazard_files_count": self.encoding_hazard_files_count,
        }


@dataclass(frozen=True)
class SeedSummary:
    """Structured result from conservative Stage 3 PRICONNERE_SEED seeding."""

    snapshot_id: int
    dry_run: bool
    eligible_entries: int
    matched_exact: int
    seeded_drafted: int
    skipped_already_translated: int
    skipped_ambiguous: int
    skipped_codec_hazard: int
    skipped_tag_mismatch: int
    skipped_collision: int
    warnings: list[dict[str, Any]]
    regex_unverifiable_count: int = 0
    regex_timeout_count: int = 0
    seed_run_id: int | None = None
    reviewed_count: int = 0
    flagged_count: int = 0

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
            "skipped_collision": self.skipped_collision,
            "regex_unverifiable_count": self.regex_unverifiable_count,
            "regex_timeout_count": self.regex_timeout_count,
            "warning_count": len(self.warnings),
            "seed_run_id": self.seed_run_id,
            "reviewed_count": self.reviewed_count,
            "flagged_count": self.flagged_count,
        }


@dataclass(frozen=True)
class _UnmanagedExternalKey:
    rel_path: str
    line_no: int
    decoded_key: str
    decoded_value: str
    has_percent3d_hazard: bool
    has_encoding_hazard: bool
    scope_json: str | None
    forms: WhitespaceForms


@dataclass(frozen=True)
class _ActiveMimiEntry:
    entry_id: str
    key_text: str
    target_text: str
    forms: WhitespaceForms


@dataclass(frozen=True)
class _PlannedSeed:
    entry_id: str
    source_version_id: int
    key_text: str
    target_text: str
    source_rel: str
    source_line: int
    forms: WhitespaceForms


def resolve_complete_snapshot(
    conn: sqlite3.Connection,
    snapshot_id: int | None,
    *,
    action_label: str = "supported",
) -> int:
    """Resolve explicit or latest COMPLETE snapshot_id, failing closed otherwise."""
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
                f"are {action_label}.",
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


def _should_ignore_zip_member(norm_member: str) -> bool:
    """Skip dotfiles/hidden directories, resizers, backups, and non-`.txt` inside `.zip`."""
    parts = norm_member.split("/")
    if any(part.startswith(".") for part in parts):
        return True
    leaf = parts[-1].lower()
    if leaf.endswith("resizer.txt"):
        return True
    if ".txt.bak" in leaf or leaf.endswith((".bak", ".bak2", ".tmp", ".orig")):
        return True
    return not leaf.endswith(".txt")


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
    """Validate *tl_root* (no links) and safely resolve Translation/en/Text if present."""
    safe_root = reject_link_components(tl_root)
    try:
        st = os.lstat(safe_root)
    except FileNotFoundError as exc:
        raise CliUsageError(
            f"PriconneRe-TL root directory does not exist: {safe_root}",
            error_code="TL_ROOT_NOT_FOUND",
            detail={"tl_root": str(safe_root)},
        ) from exc
    except OSError as exc:
        raise CliUsageError(
            f"Failed to inspect PriconneRe-TL root `{safe_root}`: {exc}",
            error_code="TL_SCAN_IO_ERROR",
            detail={"tl_root": str(safe_root), "os_error": str(exc)},
        ) from exc

    if not stat.S_ISDIR(st.st_mode):
        raise CliUsageError(
            f"PriconneRe-TL root path is not a directory: {safe_root}",
            error_code="TL_ROOT_NOT_DIRECTORY",
            detail={"tl_root": str(safe_root)},
        )

    # Validate every component of canonical subpath without following symlinks/junctions
    cur = safe_root
    canonical_present = True
    for seg in ("src", "BepInEx", "Translation", "en", "Text"):
        cur = cur / seg
        if is_reparse_or_symlink(cur):
            raise PathSafetyError(
                f"Symlink or reparse point forbidden along canonical TL subpath: {cur}",
                error_code="REPARSE_OR_SYMLINK_FORBIDDEN",
                detail={"path": str(cur)},
            )
        try:
            seg_st = os.lstat(cur)
        except FileNotFoundError:
            canonical_present = False
            break
        except OSError as exc:
            raise CliUsageError(
                f"Failed to inspect canonical TL subpath `{cur}`: {exc}",
                error_code="TL_SCAN_IO_ERROR",
                detail={"path": str(cur), "os_error": str(exc)},
            ) from exc

        if not stat.S_ISDIR(seg_st.st_mode):
            if seg == "Text":
                raise CliUsageError(
                    f"Canonical TL subpath is not a directory: {cur}",
                    error_code="TL_ROOT_NOT_DIRECTORY",
                    detail={"path": str(cur)},
                )
            canonical_present = False
            break

    if canonical_present:
        return ensure_within_root(cur, safe_root)
    return safe_root.resolve(strict=True)


def _discover_tl_sources(scan_root: Path) -> tuple[list[Path], int]:
    """Recursively discover `.txt` and `.zip` files under *scan_root*, fail-closed on I/O/links."""
    discovered: list[Path] = []
    ignored_count = 0

    def _on_walk_error(exc: OSError) -> None:
        bad_path = str(exc.filename) if exc.filename else str(scan_root)
        raise CliUsageError(
            f"Failed to traverse TL directory `{bad_path}`: {exc}",
            error_code="TL_SCAN_IO_ERROR",
            detail={"path": bad_path, "os_error": str(exc)},
        ) from exc

    for dirpath, dirnames, filenames in os.walk(
        scan_root,
        followlinks=False,
        onerror=_on_walk_error,
    ):
        base = Path(dirpath)
        ensure_within_root(base, scan_root)

        safe_dirs: list[str] = []
        for dname in sorted(dirnames):
            child_dir = base / dname
            try:
                is_link = is_reparse_or_symlink(child_dir)
            except OSError as exc:
                raise CliUsageError(
                    f"Failed to stat directory `{child_dir}`: {exc}",
                    error_code="TL_SCAN_IO_ERROR",
                    detail={"path": str(child_dir), "os_error": str(exc)},
                ) from exc
            if is_link:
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
            try:
                is_link = is_reparse_or_symlink(candidate)
            except OSError as exc:
                raise CliUsageError(
                    f"Failed to stat file `{candidate}`: {exc}",
                    error_code="TL_SCAN_IO_ERROR",
                    detail={"path": str(candidate), "os_error": str(exc)},
                ) from exc
            if is_link:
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


def _normalize_zip_member_path(raw_name: str, rel_zip_posix: str) -> str:
    """Normalize a zip member path and reject traversal, drive letters, and NUL bytes."""
    if "\x00" in raw_name:
        raise PathSafetyError(
            f"NUL byte forbidden in zip member path in {rel_zip_posix}: {raw_name!r}",
            error_code="ZIP_SLIP_BLOCKED",
            detail={"zip": rel_zip_posix, "member": raw_name},
        )
    slash_norm = raw_name.replace("\\", "/")
    if slash_norm.startswith("/") or (len(slash_norm) >= 2 and slash_norm[1] == ":"):
        raise PathSafetyError(
            f"Unsafe absolute zip member path in {rel_zip_posix}: {raw_name!r}",
            error_code="ZIP_SLIP_BLOCKED",
            detail={"zip": rel_zip_posix, "member": raw_name},
        )
    clean_parts: list[str] = []
    for seg in slash_norm.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise PathSafetyError(
                f"Unsafe zip member path in {rel_zip_posix}: {raw_name!r}",
                error_code="ZIP_SLIP_BLOCKED",
                detail={"zip": rel_zip_posix, "member": raw_name},
            )
        clean_parts.append(seg)
    if not clean_parts:
        raise PathSafetyError(
            f"Empty normalized zip member path in {rel_zip_posix}: {raw_name!r}",
            error_code="ZIP_SLIP_BLOCKED",
            detail={"zip": rel_zip_posix, "member": raw_name},
        )
    return "/".join(clean_parts)


def _read_bounded_stream(
    stream: IO[bytes],
    *,
    per_item_cap: int,
    item_error_code: str,
    item_label: str,
    aggregate_remaining: int | None = None,
    aggregate_error_code: str = "TL_INDEX_SIZE_LIMIT_EXCEEDED",
    aggregate_label: str = "",
    run_remaining: int | None = None,
) -> bytes:
    """Stream-read bytes from *stream* enforcing per-item, archive, and run byte caps."""
    chunks: list[bytes] = []
    total = 0
    while True:
        caps = [per_item_cap - total]
        if aggregate_remaining is not None:
            caps.append(aggregate_remaining - total)
        if run_remaining is not None:
            caps.append(run_remaining - total)
        read_limit = min(_READ_CHUNK_BYTES, max(0, min(caps)) + 1)
        chunk = stream.read(read_limit)
        if not chunk:
            break
        total += len(chunk)
        if total > per_item_cap:
            raise CliUsageError(
                f"Source exceeds size cap ({per_item_cap} bytes): {item_label}",
                error_code=item_error_code,
                detail={"path": item_label, "max_bytes": per_item_cap},
            )
        if aggregate_remaining is not None and total > aggregate_remaining:
            raise CliUsageError(
                f"Archive exceeds aggregate decompressed size cap: {aggregate_label or item_label}",
                error_code=aggregate_error_code,
                detail={"path": aggregate_label or item_label},
            )
        if run_remaining is not None and total > run_remaining:
            raise CliUsageError(
                f"TL index run exceeds aggregate byte cap ({MAX_TOTAL_INDEX_BYTES} bytes) "
                f"at {item_label}",
                error_code="TL_INDEX_SIZE_LIMIT_EXCEEDED",
                detail={"path": item_label, "max_total_bytes": MAX_TOTAL_INDEX_BYTES},
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _read_bounded_text_file(
    src_path: Path,
    rel_posix: str,
    *,
    run_bytes_remaining: int,
) -> bytes:
    """Read a regular `.txt` file with strict pre-check and streaming byte caps."""
    try:
        st = os.lstat(src_path)
    except OSError as exc:
        raise CliUsageError(
            f"Failed to stat translation file `{rel_posix}`: {exc}",
            error_code="TL_SCAN_IO_ERROR",
            detail={"path": rel_posix, "os_error": str(exc)},
        ) from exc

    if st.st_size > MAX_TEXT_FILE_BYTES:
        raise CliUsageError(
            f"Translation file exceeds size cap ({MAX_TEXT_FILE_BYTES} bytes): {rel_posix}",
            error_code="TL_FILE_TOO_LARGE",
            detail={"path": rel_posix, "size_bytes": st.st_size, "max_bytes": MAX_TEXT_FILE_BYTES},
        )
    if st.st_size > run_bytes_remaining:
        raise CliUsageError(
            f"TL index run exceeds aggregate byte cap ({MAX_TOTAL_INDEX_BYTES} bytes) "
            f"at {rel_posix}",
            error_code="TL_INDEX_SIZE_LIMIT_EXCEEDED",
            detail={"path": rel_posix, "max_total_bytes": MAX_TOTAL_INDEX_BYTES},
        )

    try:
        with src_path.open("rb") as handle:
            return _read_bounded_stream(
                handle,
                per_item_cap=MAX_TEXT_FILE_BYTES,
                item_error_code="TL_FILE_TOO_LARGE",
                item_label=rel_posix,
                run_remaining=run_bytes_remaining,
            )
    except MimiError:
        raise
    except OSError as exc:
        raise CliUsageError(
            f"Failed to read translation file `{rel_posix}`: {exc}",
            error_code="TL_SCAN_IO_ERROR",
            detail={"path": rel_posix, "os_error": str(exc)},
        ) from exc


def _extract_zip_txt_members(
    zip_path: Path,
    rel_zip_posix: str,
    *,
    run_bytes_remaining: int,
) -> tuple[list[tuple[str, bytes]], int, int]:
    """Read `.txt` members from a `.zip` translation archive fail-closed with streaming caps."""
    members: list[tuple[str, bytes]] = []
    archive_bytes_read = 0
    ignored_members = 0
    seen_members: set[str] = set()

    try:
        with zipfile.ZipFile(zip_path, mode="r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                raise CliUsageError(
                    f"Zip archive `{rel_zip_posix}` exceeds member cap ({MAX_ZIP_MEMBERS} entries, "
                    f"found {len(infos)}).",
                    error_code="ZIP_TOO_MANY_MEMBERS",
                    detail={
                        "zip": rel_zip_posix,
                        "member_count": len(infos),
                        "max_members": MAX_ZIP_MEMBERS,
                    },
                )

            ordered = sorted(infos, key=lambda item: (item.filename, item.header_offset))
            for info in ordered:
                if info.is_dir():
                    continue
                norm_member = _normalize_zip_member_path(info.filename, rel_zip_posix)
                if _should_ignore_zip_member(norm_member):
                    ignored_members += 1
                    continue
                if norm_member in seen_members:
                    raise CliUsageError(
                        f"Duplicate normalized zip member path in `{rel_zip_posix}`: "
                        f"{norm_member!r}",
                        error_code="DUPLICATE_ZIP_MEMBER_PATH",
                        detail={"zip": rel_zip_posix, "member": norm_member},
                    )
                seen_members.add(norm_member)

                member_label = f"{rel_zip_posix}!/{norm_member}"
                if info.file_size > MAX_ZIP_ENTRY_BYTES:
                    raise CliUsageError(
                        f"Zip member exceeds size cap ({MAX_ZIP_ENTRY_BYTES} bytes): "
                        f"{member_label}",
                        error_code="ZIP_MEMBER_TOO_LARGE",
                        detail={"path": member_label, "max_bytes": MAX_ZIP_ENTRY_BYTES},
                    )
                archive_rem = MAX_ZIP_TOTAL_BYTES - archive_bytes_read
                run_rem = run_bytes_remaining - archive_bytes_read
                with archive.open(info, "r") as stream:
                    raw_bytes = _read_bounded_stream(
                        stream,
                        per_item_cap=MAX_ZIP_ENTRY_BYTES,
                        item_error_code="ZIP_MEMBER_TOO_LARGE",
                        item_label=member_label,
                        aggregate_remaining=archive_rem,
                        aggregate_error_code="ZIP_ARCHIVE_TOO_LARGE",
                        aggregate_label=rel_zip_posix,
                        run_remaining=run_rem,
                    )
                archive_bytes_read += len(raw_bytes)
                members.append((member_label, raw_bytes))
    except MimiError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, RuntimeError, OSError) as exc:
        raise CliUsageError(
            f"Unreadable or corrupt XUAT translation archive `{rel_zip_posix}`: {exc}",
            error_code="CORRUPT_TL_ZIP_ARCHIVE",
            detail={"path": rel_zip_posix, "error": str(exc)},
        ) from exc

    return members, archive_bytes_read, ignored_members


def _parse_text_source(
    rel_path: str,
    raw_bytes: bytes,
) -> tuple[
    str,
    int,
    str,
    str | None,
    list[dict[str, Any]],
    list[dict[str, Any]],
    int,
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Decode like .NET StreamReader and parse XUAT lines, retaining byte hazards."""
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    text, encoding, encoding_hazards = _decode_streamreader_text(raw_bytes)
    hazard_lines = {int(item["line_no"]) for item in encoding_hazards}

    lines = split_xuat_lines(text)
    managed_status, owner_tag = _detect_managed_status(lines, rel_path)
    scope_tracker = ScopeTracker()
    entries: list[dict[str, Any]] = []
    regex_rules: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    directive_count = 0
    scope_encoding_hazard = False

    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for hazard in encoding_hazards:
        grouped[int(hazard["line_no"])].append(hazard)
    for line_no, line_hazards in sorted(grouped.items()):
        anomalies.append(
            {
                "code": (
                    "TL_INVALID_UTF16_REPLACED"
                    if encoding.startswith("UTF-16")
                    else "TL_INVALID_UTF8_REPLACED"
                ),
                "rel_path": rel_path,
                "line_no": line_no,
                "detail": {
                    "encoding": encoding,
                    "replacement_count": len(line_hazards),
                    "byte_offsets": [item["byte_offset"] for item in line_hazards],
                    "bad_bytes_hex": [item["bad_bytes_hex"] for item in line_hazards],
                },
            }
        )

    for line_no, raw_line in enumerate(lines, start=1):
        parsed = parse_xuat_line(raw_line, line_no=line_no)
        if parsed.kind in ("BLANK", "COMMENT"):
            continue
        if parsed.kind == "DIRECTIVE":
            directive_count += 1
            if line_no in hazard_lines:
                scope_encoding_hazard = True
            scope_tracker.apply_directive(parsed.raw_line)
            continue
        if parsed.kind == "REGEX":
            assert parsed.raw_key is not None
            assert parsed.decoded_key is not None
            assert parsed.decoded_value is not None
            rule_kind = "SPLITTER_REGEX" if parsed.decoded_key.startswith("sr:") else "REGEX"
            scope_json = scope_tracker.to_scope_json()
            regex_rules.append(
                {
                    "line_no": line_no,
                    "rule_kind": rule_kind,
                    "raw_key": parsed.raw_key,
                    "decoded_key": parsed.decoded_key,
                    "decoded_value": parsed.decoded_value,
                    "managed_status": managed_status,
                    "owner_tag": owner_tag,
                    "scope_json": scope_json,
                    "has_encoding_hazard": int(line_no in hazard_lines or scope_encoding_hazard),
                }
            )
            anomalies.append(
                {
                    "code": "REGEX_DIRECTIVE",
                    "rel_path": rel_path,
                    "line_no": line_no,
                    "rule_kind": rule_kind,
                    "scope": parse_scope_json(scope_json),
                    "detail": (
                        f"{rule_kind} rule indexed into external_regex_rules "
                        "(not seeded; enforced by collision gate)."
                    ),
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
                "has_percent3d_hazard": 1 if parsed.has_percent3d_hazard else 0,
                "scope_json": scope_tracker.to_scope_json(),
                "has_encoding_hazard": int(line_no in hazard_lines or scope_encoding_hazard),
            }
        )

    return (
        file_sha256,
        len(lines),
        managed_status,
        owner_tag,
        entries,
        regex_rules,
        directive_count,
        anomalies,
        encoding_hazards,
    )


def _invalid_utf8_spans(data: bytes) -> list[tuple[int, int]]:
    """Find malformed UTF-8 spans without repeatedly decoding a corrupted suffix."""
    spans: list[tuple[int, int]] = []
    try:
        data.decode("utf-8", errors="strict")
        return spans
    except UnicodeDecodeError:
        offset = 0
    while offset < len(data):
        try:
            data[offset:].decode("utf-8", errors="strict")
            break
        except UnicodeDecodeError as exc:
            start = offset + exc.start
            end = offset + max(exc.end, exc.start + 1)
            spans.append((start, end))
            offset = end
    return spans


def _invalid_utf16_spans(data: bytes, *, little_endian: bool) -> list[tuple[int, int]]:
    """Find unpaired UTF-16 surrogates and a trailing byte after a recognized BOM."""
    spans: list[tuple[int, int]] = []
    codec = "utf-16-le" if little_endian else "utf-16-be"
    try:
        data.decode(codec, errors="strict")
        return spans
    except UnicodeDecodeError:
        offset = 0
    while offset < len(data):
        try:
            data[offset:].decode(codec, errors="strict")
            break
        except UnicodeDecodeError as exc:
            start = offset + exc.start
            end = offset + max(exc.end, exc.start + 1)
            spans.append((start, end))
            offset = end
    return spans


def _decode_streamreader_text(raw_bytes: bytes) -> tuple[str, str, list[dict[str, Any]]]:
    """Match UTF-8 StreamReader BOM detection and replacement fallback, with byte provenance."""
    bom_size = 0
    if raw_bytes.startswith(b"\xff\xfe"):
        encoding, codec, little_endian = "UTF-16LE", "utf-16-le", True
        bom_size = 2
        spans = _invalid_utf16_spans(raw_bytes[bom_size:], little_endian=little_endian)
    elif raw_bytes.startswith(b"\xfe\xff"):
        encoding, codec, little_endian = "UTF-16BE", "utf-16-be", False
        bom_size = 2
        spans = _invalid_utf16_spans(raw_bytes[bom_size:], little_endian=little_endian)
    else:
        encoding, codec = "UTF-8", "utf-8"
        if raw_bytes.startswith(b"\xef\xbb\xbf"):
            bom_size = 3
        spans = _invalid_utf8_spans(raw_bytes[bom_size:])

    payload = raw_bytes[bom_size:]
    text = payload.decode(codec, errors="replace")
    if not spans:
        return text, encoding, []

    line_break_ends: list[int] = []
    if codec == "utf-8":
        offset = 0
        while offset < len(payload):
            byte = payload[offset]
            if byte == 0x0D:
                if offset + 1 < len(payload) and payload[offset + 1] == 0x0A:
                    offset += 2
                else:
                    offset += 1
                line_break_ends.append(offset)
            elif byte == 0x0A:
                offset += 1
                line_break_ends.append(offset)
            else:
                offset += 1
    else:
        byteorder = "little" if codec == "utf-16-le" else "big"
        offset = 0
        while offset + 1 < len(payload):
            unit = int.from_bytes(payload[offset : offset + 2], byteorder)
            if unit == 0x000D:
                next_unit = (
                    int.from_bytes(payload[offset + 2 : offset + 4], byteorder)
                    if offset + 3 < len(payload)
                    else -1
                )
                offset += 4 if next_unit == 0x000A else 2
                line_break_ends.append(offset)
            elif unit == 0x000A:
                offset += 2
                line_break_ends.append(offset)
            else:
                offset += 2
        if offset < len(payload):
            offset += 1
    hazards: list[dict[str, Any]] = []
    for start, end in spans:
        absolute_start = bom_size + start
        absolute_end = bom_size + end
        line_no = bisect_right(line_break_ends, start) + 1
        hazards.append(
            {
                "encoding": encoding,
                "byte_offset": absolute_start,
                "byte_end_offset": absolute_end,
                "bad_bytes_hex": raw_bytes[absolute_start:absolute_end].hex(" "),
                "line_no": line_no,
            }
        )
    return text, encoding, hazards


def fingerprint_tl_root(tl_root: str | Path) -> str:
    """Hash indexed TL source members without writing to the State DB."""
    scan_root = _resolve_tl_scan_root(Path(tl_root))
    sources, _ignored = _discover_tl_sources(scan_root)
    files: list[tuple[str, str]] = []
    total_bytes = 0
    for source in sources:
        rel = source.relative_to(scan_root).as_posix()
        remaining = MAX_TOTAL_INDEX_BYTES - total_bytes
        if source.suffix.lower() == ".zip":
            members, read_bytes, _ignored_members = _extract_zip_txt_members(
                source, rel, run_bytes_remaining=remaining
            )
            total_bytes += read_bytes
            for member_rel, member_bytes in members:
                if "\t" in member_rel or "\n" in member_rel:
                    raise CliUsageError(
                        "TL relative path contains a forbidden delimiter.",
                        error_code="TL_INDEX_STALE",
                    )
                parsed = _parse_text_source(member_rel, member_bytes)
                files.append((member_rel, str(parsed[0])))
        else:
            raw = _read_bounded_text_file(source, rel, run_bytes_remaining=remaining)
            total_bytes += len(raw)
            if "\t" in rel or "\n" in rel:
                raise CliUsageError(
                    "TL relative path contains a forbidden delimiter.", error_code="TL_INDEX_STALE"
                )
            parsed = _parse_text_source(rel, raw)
            files.append((rel, str(parsed[0])))
    files.sort(key=lambda item: (item[0], item[1]))
    framed = b"".join(
        rel.encode("utf-8") + b"\t" + digest.encode("ascii") + b"\n" for rel, digest in files
    )
    return hashlib.sha256(framed).hexdigest()


def index_tl_root(
    conn: sqlite3.Connection,
    tl_root: str | Path,
    *,
    root_kind: str = "priconnere_tl",
    allow_empty: bool = False,
) -> IndexSummary:
    """Scan *tl_root* read-only and atomically index all XUAT keys & regex rules into State DB."""
    scan_root = _resolve_tl_scan_root(Path(tl_root))
    sources, ignored_count = _discover_tl_sources(scan_root)

    parsed_files: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    total_regex = 0
    total_directives = 0
    zip_members_count = 0
    total_bytes_read = 0

    for src_path in sources:
        rel_posix = src_path.relative_to(scan_root).as_posix()
        run_remaining = MAX_TOTAL_INDEX_BYTES - total_bytes_read
        if src_path.suffix.lower() == ".zip":
            members, z_bytes, z_ignored = _extract_zip_txt_members(
                src_path,
                rel_posix,
                run_bytes_remaining=run_remaining,
            )
            total_bytes_read += z_bytes
            ignored_count += z_ignored
            zip_members_count += len(members)
            for member_rel, member_bytes in members:
                (
                    sha256,
                    line_count,
                    _mstatus,
                    _owner,
                    entries,
                    regex_rules,
                    dir_cnt,
                    file_anoms,
                    encoding_hazards,
                ) = _parse_text_source(member_rel, member_bytes)
                parsed_files.append(
                    {
                        "rel_path": member_rel,
                        "file_sha256": sha256,
                        "line_count": line_count,
                        "entries": entries,
                        "regex_rules": regex_rules,
                        "encoding_hazards": encoding_hazards,
                    }
                )
                total_regex += len(regex_rules)
                total_directives += dir_cnt
                anomalies.extend(file_anoms)
        else:
            raw_bytes = _read_bounded_text_file(
                src_path,
                rel_posix,
                run_bytes_remaining=run_remaining,
            )
            total_bytes_read += len(raw_bytes)
            (
                sha256,
                line_count,
                _mstatus,
                _owner,
                entries,
                regex_rules,
                dir_cnt,
                file_anoms,
                encoding_hazards,
            ) = _parse_text_source(rel_posix, raw_bytes)
            parsed_files.append(
                {
                    "rel_path": rel_posix,
                    "file_sha256": sha256,
                    "line_count": line_count,
                    "entries": entries,
                    "regex_rules": regex_rules,
                    "encoding_hazards": encoding_hazards,
                }
            )
            total_regex += len(regex_rules)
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

    # Fail closed if root yielded no valid XUAT keys or regex rules (protects prior index)
    if not allow_empty and (not parsed_files or (total_keys == 0 and total_regex == 0)):
        raise CliUsageError(
            f"TL root `{scan_root}` yielded no XUAT translation entries or regex rules "
            "(refusing to overwrite existing external index; pass --allow-empty to clear).",
            error_code="TL_ROOT_EMPTY",
            detail={
                "root_path": str(scan_root),
                "root_kind": root_kind,
                "files_scanned": len(parsed_files),
                "keys_indexed": total_keys,
                "regex_lines": total_regex,
            },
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
                "occurrences": [{"rel_path": rp, "line_no": ln} for rp, ln, _ in occurrences[:10]],
                "distinct_values": len(distinct_vals),
            }
        )

    now_utc = utc_now_iso()
    prior_cache_size = int(conn.execute("PRAGMA cache_size;").fetchone()[0])
    conn.execute(f"PRAGMA cache_size = -{_INDEX_WRITE_CACHE_KIB};")
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DELETE FROM external_files WHERE root_kind = ?;", (root_kind,))
        for pf in parsed_files:
            cur = conn.execute(
                "INSERT INTO external_files("
                "root_kind, rel_path, file_sha256, line_count, indexed_at, "
                "encoding_hazards_json"
                ") VALUES (?, ?, ?, ?, ?, ?);",
                (
                    root_kind,
                    pf["rel_path"],
                    pf["file_sha256"],
                    pf["line_count"],
                    now_utc,
                    json.dumps(pf["encoding_hazards"], ensure_ascii=True, separators=(",", ":")),
                ),
            )
            if cur.lastrowid is None:
                raise RuntimeError("Failed to insert external_files row.")
            file_id = int(cur.lastrowid)
            if pf["entries"]:
                conn.executemany(
                    "INSERT INTO external_keys("
                    "file_id, line_no, raw_key, decoded_key, decoded_value, key_sha256, "
                    "form_exact, form_trimmed, form_ws_collapsed, form_trimmed_ws_collapsed, "
                    "managed_status, owner_tag, has_percent3d_hazard, scope_json, "
                    "has_encoding_hazard"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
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
                            e["has_percent3d_hazard"],
                            e["scope_json"],
                            e["has_encoding_hazard"],
                        )
                        for e in pf["entries"]
                    ],
                )
            if pf["regex_rules"]:
                conn.executemany(
                    "INSERT INTO external_regex_rules("
                    "file_id, line_no, rule_kind, raw_key, decoded_key, decoded_value, "
                    "managed_status, owner_tag, scope_json, has_encoding_hazard"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    [
                        (
                            file_id,
                            r["line_no"],
                            r["rule_kind"],
                            r["raw_key"],
                            r["decoded_key"],
                            r["decoded_value"],
                            r["managed_status"],
                            r["owner_tag"],
                            r["scope_json"],
                            r["has_encoding_hazard"],
                        )
                        for r in pf["regex_rules"]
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
                "regex_lines": total_regex,
                "anomaly_count": len(anomalies),
                "encoding_hazard_count": sum(len(pf["encoding_hazards"]) for pf in parsed_files),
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
    finally:
        conn.execute(f"PRAGMA cache_size = {prior_cache_size};")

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
        encoding_hazard_count=sum(len(pf["encoding_hazards"]) for pf in parsed_files),
        encoding_hazard_files_count=sum(bool(pf["encoding_hazards"]) for pf in parsed_files),
    )


def _load_unmanaged_external_keys(
    conn: sqlite3.Connection, *, root_kind: str | None = None
) -> list[_UnmanagedExternalKey]:
    rows = conn.execute(
        """
        SELECT
            ef.rel_path,
            ek.line_no,
            ek.decoded_key,
            ek.decoded_value,
            ek.has_percent3d_hazard,
            ek.has_encoding_hazard,
            ek.scope_json,
            ek.form_exact,
            ek.form_trimmed,
            ek.form_ws_collapsed,
            ek.form_trimmed_ws_collapsed
        FROM external_keys AS ek
        JOIN external_files AS ef
            ON ef.file_id = ek.file_id
        WHERE ek.managed_status = 'UNMANAGED'
          AND (? IS NULL OR ef.root_kind = ?)
        ORDER BY ef.rel_path ASC, ek.line_no ASC;
        """,
        (root_kind, root_kind),
    ).fetchall()
    return [
        _UnmanagedExternalKey(
            rel_path=str(row[0]),
            line_no=int(row[1]),
            decoded_key=str(row[2]),
            decoded_value=str(row[3]),
            has_percent3d_hazard=bool(row[4]),
            has_encoding_hazard=bool(row[5]),
            scope_json=str(row[6]) if row[6] is not None else None,
            forms=WhitespaceForms(
                exact=str(row[7]),
                trimmed=str(row[8]),
                ws_collapsed=str(row[9]),
                trimmed_ws_collapsed=str(row[10]),
            ),
        )
        for row in rows
    ]


def _load_unmanaged_regex_rules(
    conn: sqlite3.Connection, *, root_kind: str | None = None
) -> list[CompiledExternalRegex]:
    rows = conn.execute(
        """
        SELECT
            er.rule_id,
            ef.rel_path,
            er.line_no,
            er.rule_kind,
            er.decoded_key,
            er.decoded_value,
            er.scope_json,
            er.has_encoding_hazard
        FROM external_regex_rules AS er
        JOIN external_files AS ef
            ON ef.file_id = er.file_id
        WHERE er.managed_status = 'UNMANAGED'
          AND (? IS NULL OR ef.root_kind = ?)
        ORDER BY ef.rel_path ASC, er.line_no ASC, er.rule_id ASC;
        """,
        (root_kind, root_kind),
    ).fetchall()
    return [
        compile_external_regex_rule(
            rule_id=int(row[0]),
            rel_path=str(row[1]),
            line_no=int(row[2]),
            rule_kind=str(row[3]),
            decoded_key=str(row[4]),
            decoded_value=str(row[5]),
            scope_json=str(row[6]) if row[6] is not None else None,
            has_encoding_hazard=bool(row[7]),
        )
        for row in rows
    ]


def _load_existing_active_mimi_entries(
    conn: sqlite3.Connection,
    snapshot_id: int,
) -> list[_ActiveMimiEntry]:
    rows = conn.execute(
        """
        SELECT
            e.entry_id,
            sv.key_text,
            r.target_text
        FROM snapshot_entries AS se
        JOIN entries AS e
            ON e.entry_id = se.entry_id
        JOIN source_versions AS sv
            ON sv.source_version_id = se.source_version_id
           AND sv.entry_id = se.entry_id
        JOIN entry_work AS ew
            ON ew.entry_id = se.entry_id
           AND ew.source_version_id = se.source_version_id
        JOIN revisions AS r
            ON r.revision_id = ew.selected_revision_id
           AND r.entry_id = ew.entry_id
           AND r.source_version_id = ew.source_version_id
        WHERE se.snapshot_id = ?
          AND e.presence = 'ACTIVE'
          AND e.compile_policy != 'EXCLUDE'
          AND ew.workflow_state IN ('DRAFTED', 'REVIEWED', 'APPROVED')
        ORDER BY e.entry_id ASC;
        """,
        (snapshot_id,),
    ).fetchall()
    return [
        _ActiveMimiEntry(
            entry_id=str(row[0]),
            key_text=str(row[1]),
            target_text=str(row[2]),
            forms=compute_whitespace_forms(str(row[1])),
        )
        for row in rows
    ]


def seed_from_external_keys(
    conn: sqlite3.Connection,
    *,
    snapshot_id: int | None = None,
    dry_run: bool = False,
    root_kind: str | None = None,
    stage4: bool = False,
    workflow_configs: dict[str, dict[str, Any]] | None = None,
    expected_fingerprint: str | None = None,
    recheck_drafted_seeds: bool = False,
) -> SeedSummary:
    """Conservatively seed exact-matched PriconneRe-TL translations as DRAFTED only (ADR-0006).

    Stage 3 contract:
    - Never promotes any entry to REVIEWED or APPROVED.
    - Reads UNMANAGED, unscoped `external_keys` only (never MANAGED or `#set`-scoped rows).
    - Skips `EXCLUDE`-policy entries, `%3D`-sourced entries, ambiguous exact duplicates,
      codec hazards, placeholder/tag mismatches, and Class B/C/D (including `r:`/`sr:`)
      collision preflight conflicts with structured warnings.
    """
    target_sid = resolve_complete_snapshot(conn, snapshot_id, action_label="supported")
    if stage4:
        latest_sid = conn.execute(
            "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='COMPLETE'"
        ).fetchone()[0]
        if target_sid != int(latest_sid or 0):
            raise CliUsageError(
                "Stage 4 tl seed accepts only the current complete snapshot.",
                error_code="SNAPSHOT_NOT_CURRENT",
            )
        if root_kind is None:
            root_kind = "priconnere_tl"
        if workflow_configs is None:
            from mimi.workflow.glossary_matcher import load_workflow_configs

            workflow_configs = load_workflow_configs()

    ext_all = _load_unmanaged_external_keys(conn, root_kind=root_kind)
    ext_regex_rules = _load_unmanaged_regex_rules(conn, root_kind=root_kind)
    fingerprint_rows = conn.execute(
        (
            "SELECT rel_path,file_sha256 FROM external_files WHERE (? IS "
            "NULL OR root_kind=?) ORDER BY rel_path,file_sha256"
        ),
        (root_kind, root_kind),
    ).fetchall()
    if stage4 and not fingerprint_rows:
        raise CliUsageError("PriconneRe-TL index is empty.", error_code="EXTERNAL_INDEX_EMPTY")
    if any("\t" in str(row[0]) or "\n" in str(row[0]) for row in fingerprint_rows):
        raise CliUsageError(
            "Indexed external file paths cannot contain tabs or newlines.",
            error_code="INVALID_EXTERNAL_REL_PATH",
        )
    fingerprint_sha256 = hashlib.sha256(
        b"".join(
            str(row[0]).encode("utf-8") + b"\t" + str(row[1]).encode("ascii") + b"\n"
            for row in fingerprint_rows
        )
    ).hexdigest()
    if expected_fingerprint is not None and expected_fingerprint != fingerprint_sha256:
        raise CliUsageError(
            "On-disk PriconneRe-TL files differ from the indexed fingerprint.",
            error_code="TL_INDEX_STALE",
            detail={"indexed_fingerprint_sha256": fingerprint_sha256},
        )
    existing_mimi = _load_existing_active_mimi_entries(conn, target_sid)

    ext_all_by_exact: dict[str, list[_UnmanagedExternalKey]] = defaultdict(list)
    ext_unscoped_by_exact: dict[str, list[_UnmanagedExternalKey]] = defaultdict(list)
    ext_all_by_norm: dict[str, list[_UnmanagedExternalKey]] = defaultdict(list)
    for item in ext_all:
        ext_all_by_exact[item.decoded_key].append(item)
        if item.scope_json is None:
            ext_unscoped_by_exact[item.decoded_key].append(item)
        ext_all_by_norm[item.forms.trimmed_ws_collapsed].append(item)

    mimi_by_exact: dict[str, list[_ActiveMimiEntry]] = defaultdict(list)
    mimi_by_norm: dict[str, list[_ActiveMimiEntry]] = defaultdict(list)
    for mimi_row in existing_mimi:
        mimi_by_exact[mimi_row.key_text].append(mimi_row)
        mimi_by_norm[mimi_row.forms.trimmed_ws_collapsed].append(mimi_row)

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
          AND e.compile_policy != 'EXCLUDE'
        ORDER BY se.entry_id ASC;
        """,
        (target_sid,),
    ).fetchall()
    recheck_targets: dict[str, str] = {}
    if stage4 and recheck_drafted_seeds:
        recheck_targets = {
            str(row[0]): str(row[1])
            for row in conn.execute(
                (
                    "SELECT ew.entry_id,r.target_text FROM entry_work ew\n        "
                    "           JOIN revisions r ON r.revision_id=ew.selected_rev"
                    "ision_id\n                    AND r.entry_id=ew.entry_id AND "
                    "r.source_version_id=ew.source_version_id\n                   "
                    "JOIN snapshot_entries se ON se.entry_id=ew.entry_id AND se.s"
                    "ource_version_id=ew.source_version_id\n                   WHE"
                    "RE se.snapshot_id=? AND ew.workflow_state='DRAFTED'\n        "
                    "             AND r.origin='PRICONNERE_SEED' AND r.validator_"
                    "verdict IS NULL\n                     AND r.seed_run_id IS NU"
                    "LL"
                ),
                (target_sid,),
            ).fetchall()
        }

    regex_candidate_indexes: dict[str, int] = {}
    regex_candidate_forms: list[WhitespaceForms] = []
    for _entry_id, _sv_id, key_text, _wf_state in snap_rows:
        ktext = str(key_text)
        if ktext in ext_all_by_exact and ktext not in regex_candidate_indexes:
            regex_candidate_indexes[ktext] = len(regex_candidate_forms)
            regex_candidate_forms.append(compute_whitespace_forms(ktext))

    regex_matches: dict[int, list[list[str]]] = {}
    regex_unverifiable: dict[int, str] = {}
    regex_timeout_count = 0
    if regex_candidate_forms and ext_regex_rules:
        regex_result = evaluate_external_regexes_detailed(ext_regex_rules, regex_candidate_forms)
        regex_matches = regex_result.matches
        regex_unverifiable = regex_result.unverifiable
        regex_timeout_count = regex_result.timed_out_count
        if regex_unverifiable:
            ext_regex_rules = [
                replace(
                    rule,
                    verifiable=False,
                    compile_error=regex_unverifiable[rule.rule_id],
                )
                if rule.rule_id in regex_unverifiable
                else rule
                for rule in ext_regex_rules
            ]
    unverifiable_regexes = [r for r in ext_regex_rules if not r.verifiable]
    verifiable_regexes = [r for r in ext_regex_rules if r.verifiable]

    matched_exact = 0
    seeded_drafted = 0
    skipped_already_translated = 0
    skipped_ambiguous = 0
    skipped_codec_hazard = 0
    skipped_tag_mismatch = 0
    skipped_collision = 0
    warnings: list[dict[str, Any]] = []
    candidate_plan: list[_PlannedSeed] = []
    preflight_states: dict[str, tuple[Any, ...]] = {}

    for entry_id, sv_id, key_text, wf_state in snap_rows:
        eid = str(entry_id)
        sv = int(sv_id)
        ktext = str(key_text)
        state = str(wf_state)
        if stage4 and recheck_drafted_seeds and eid not in recheck_targets:
            continue
        all_candidates = ext_all_by_exact.get(ktext)
        if not all_candidates:
            if eid in recheck_targets:
                warnings.append(
                    {
                        "code": "SEED_RECHECK_EXTERNAL_MATCH_MISSING",
                        "message": "No exact external match; drafted seed was left unchanged.",
                        "detail": {"entry_id": eid},
                    }
                )
            continue
        matched_exact += 1

        if stage4:
            preflight_states[eid] = conn.execute(
                "SELECT e.presence,e.compile_policy,ew.workflow_state,"
                "ew.selected_revision_id,r.target_text FROM entries e "
                "JOIN entry_work ew ON ew.entry_id=e.entry_id "
                "LEFT JOIN revisions r ON r.revision_id=ew.selected_revision_id "
                "AND r.entry_id=ew.entry_id AND r.source_version_id=ew.source_version_id "
                "WHERE e.entry_id=? AND ew.source_version_id=?",
                (eid, sv),
            ).fetchone()

        if state not in ("UNTRANSLATED", "NEEDS_RETRANSLATION") and eid not in recheck_targets:
            skipped_already_translated += 1
            continue

        unscoped_candidates = ext_unscoped_by_exact.get(ktext)
        if not unscoped_candidates:
            skipped_collision += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_SCOPED_EXTERNAL",
                    "message": (
                        f"Skipped seeding {eid}: external key exists only under #set scope."
                    ),
                    "detail": {
                        "entry_id": eid,
                        "source_file": all_candidates[0].rel_path,
                        "line_no": all_candidates[0].line_no,
                        "scope": parse_scope_json(all_candidates[0].scope_json),
                    },
                }
            )
            continue

        distinct_vals = sorted({c.decoded_value for c in all_candidates})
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

        chosen = unscoped_candidates[0]
        if any(c.has_encoding_hazard for c in all_candidates):
            skipped_codec_hazard += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_ENCODING_HAZARD",
                    "message": f"Skipped seeding {eid}: source line required replacement decoding.",
                    "detail": {
                        "entry_id": eid,
                        "source_file": chosen.rel_path,
                        "line_no": chosen.line_no,
                    },
                }
            )
            continue

        if any(c.has_percent3d_hazard for c in all_candidates):
            skipped_codec_hazard += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_CODEC_HAZARD",
                    "message": f"Skipped seeding {eid}: XUAT_LEGACY_PERCENT3D_HAZARD",
                    "detail": {
                        "entry_id": eid,
                        "source_file": chosen.rel_path,
                        "line_no": chosen.line_no,
                        "codec_error": "XUAT_LEGACY_PERCENT3D_HAZARD",
                    },
                }
            )
            continue

        chosen_val = chosen.decoded_value
        effective_target = recheck_targets.get(eid, chosen_val)
        if stage4 and not recheck_drafted_seeds:
            try:
                encode_xuat_segment(ktext, field_name="key")
            except (XuatCodecError, ValueError, UnicodeError) as exc:
                skipped_codec_hazard += 1
                warnings.append(
                    {
                        "code": "SEED_SKIPPED_CODEC_HAZARD",
                        "message": "Source key is not safely encodable for XUAT.",
                        "detail": {
                            "entry_id": eid,
                            "codec_error": getattr(exc, "error_code", type(exc).__name__),
                        },
                    }
                )
                continue
        if stage4 and eid in recheck_targets and effective_target != chosen_val:
            warnings.append(
                {
                    "code": "SEED_RECHECK_CLASS_D_DRIFT",
                    "message": (
                        "Drafted seed differs from the current external literal; "
                        "it was left unchanged."
                    ),
                    "detail": {"entry_id": eid},
                }
            )
            continue
        try:
            if not stage4:
                validate_xuat_literal_pair(ktext, chosen_val)
        except XuatCodecError as exc:
            skipped_codec_hazard += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_CODEC_HAZARD",
                    "message": f"Skipped seeding {eid}: {exc.error_code}",
                    "detail": {
                        "entry_id": eid,
                        "source_file": chosen.rel_path,
                        "line_no": chosen.line_no,
                        "codec_error": exc.error_code,
                    },
                }
            )
            continue

        tag_check = validate_tags_and_placeholders(ktext, chosen_val)
        if not stage4 and not tag_check.ok:
            skipped_tag_mismatch += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_TAG_MISMATCH",
                    "message": f"Skipped seeding {eid}: {', '.join(tag_check.errors)}",
                    "detail": {
                        "entry_id": eid,
                        "source_file": chosen.rel_path,
                        "line_no": chosen.line_no,
                        "tag_errors": list(tag_check.errors),
                    },
                }
            )
            continue

        forms = compute_whitespace_forms(ktext)

        # Preflight 1: Class B exact-key conflict against already translated Mimi entries
        conflicting_mimi_exact = [
            m
            for m in mimi_by_exact.get(ktext, [])
            if (m.entry_id != eid or eid not in recheck_targets)
            and m.target_text != effective_target
        ]
        if conflicting_mimi_exact:
            skipped_collision += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_COLLISION_PREFLIGHT",
                    "message": f"Skipped seeding {eid}: Class B conflict with active Mimi entry.",
                    "detail": {
                        "entry_id": eid,
                        "collision_class": "B",
                        "conflicting_entry_ids": [m.entry_id for m in conflicting_mimi_exact[:10]],
                    },
                }
            )
            continue

        # Preflight 2: Class C 4-form whitespace collision against unmanaged external or active Mimi
        conflicting_ext_ws = [
            e
            for e in ext_all_by_norm.get(forms.trimmed_ws_collapsed, [])
            if e.forms.exact != forms.exact and e.decoded_value != effective_target
        ]
        conflicting_mimi_ws = [
            m
            for m in mimi_by_norm.get(forms.trimmed_ws_collapsed, [])
            if (m.entry_id != eid or eid not in recheck_targets)
            and m.forms.exact != forms.exact
            and m.target_text != effective_target
        ]
        if conflicting_ext_ws or conflicting_mimi_ws:
            skipped_collision += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_COLLISION_PREFLIGHT",
                    "message": (
                        f"Skipped seeding {eid}: Class C 4-form whitespace collision detected."
                    ),
                    "detail": {
                        "entry_id": eid,
                        "collision_class": "C",
                        "conflicting_mimi_ids": [m.entry_id for m in conflicting_mimi_ws[:10]],
                        "conflicting_external_refs": [
                            {"rel_path": e.rel_path, "line_no": e.line_no}
                            for e in conflicting_ext_ws[:10]
                        ],
                    },
                }
            )
            continue

        # Preflight 3: Class D unmanaged r:/sr: override (fail-closed if unverifiable)
        if unverifiable_regexes:
            first_bad = unverifiable_regexes[0]
            skipped_collision += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_COLLISION_PREFLIGHT",
                    "message": (
                        f"Skipped seeding {eid}: unverifiable unmanaged external "
                        f"{first_bad.rule_kind} rule blocks safe seeding."
                    ),
                    "detail": {
                        "entry_id": eid,
                        "collision_class": "D",
                        "conflict_kind": "UNVERIFIABLE_EXTERNAL_REGEX",
                        "source_file": first_bad.rel_path,
                        "line_no": first_bad.line_no,
                        "compile_error": first_bad.compile_error,
                    },
                }
            )
            continue

        matched_regex: tuple[CompiledExternalRegex, list[str]] | None = None
        for rule in verifiable_regexes:
            candidate_index = regex_candidate_indexes.get(ktext)
            hit_forms = (
                regex_matches.get(rule.rule_id, {}).get(candidate_index, [])
                if candidate_index is not None
                else []
            )
            if hit_forms:
                matched_regex = (rule, hit_forms)
                break
        if matched_regex is not None:
            hit_rule, hit_forms = matched_regex
            skipped_collision += 1
            warnings.append(
                {
                    "code": "SEED_SKIPPED_COLLISION_PREFLIGHT",
                    "message": (
                        f"Skipped seeding {eid}: matched by unmanaged external "
                        f"{hit_rule.rule_kind} rule."
                    ),
                    "detail": {
                        "entry_id": eid,
                        "collision_class": "D",
                        "conflict_kind": (
                            "SPLITTER_REGEX_OVERRIDE"
                            if hit_rule.rule_kind == "SPLITTER_REGEX"
                            else "REGEX_OVERRIDE"
                        ),
                        "source_file": hit_rule.rel_path,
                        "line_no": hit_rule.line_no,
                        "matched_forms": hit_forms,
                    },
                }
            )
            continue

        candidate_plan.append(
            _PlannedSeed(
                entry_id=eid,
                source_version_id=sv,
                key_text=ktext,
                target_text=effective_target,
                source_rel=chosen.rel_path,
                source_line=chosen.line_no,
                forms=forms,
            )
        )

    # Preflight 4: Intra-batch Class B / Class C self-consistency check
    by_norm_plan: dict[str, list[_PlannedSeed]] = defaultdict(list)
    for item in candidate_plan:
        by_norm_plan[item.forms.trimmed_ws_collapsed].append(item)

    blocked_batch_eids: set[str] = set()
    for _norm_key, group in sorted(by_norm_plan.items()):
        distinct_targets = {item.target_text for item in group}
        if len(distinct_targets) > 1:
            distinct_exact = {item.forms.exact for item in group}
            c_class = "C" if len(distinct_exact) > 1 else "B"
            for item in group:
                blocked_batch_eids.add(item.entry_id)
                skipped_collision += 1
                warnings.append(
                    {
                        "code": "SEED_SKIPPED_COLLISION_PREFLIGHT",
                        "message": (
                            f"Skipped seeding {item.entry_id}: intra-batch Class {c_class} "
                            "collision across candidate seeds."
                        ),
                        "detail": {
                            "entry_id": item.entry_id,
                            "collision_class": c_class,
                            "cluster_entry_ids": [g.entry_id for g in group[:10]],
                        },
                    }
                )

    seed_plan = [item for item in candidate_plan if item.entry_id not in blocked_batch_eids]

    seed_run_id: int | None = None
    reviewed_count = 0
    flagged_count = 0
    if dry_run and stage4:
        from mimi.workflow.validator import validate_candidate

        for item in seed_plan:
            source = conn.execute(
                """SELECT se.routing_scope,e.source_table,e.field_path FROM snapshot_entries se
                   JOIN entries e ON e.entry_id=se.entry_id
                   WHERE se.snapshot_id=? AND se.entry_id=? AND se.source_version_id=?
                     AND e.presence='ACTIVE' AND e.compile_policy!='EXCLUDE'""",
                (target_sid, item.entry_id, item.source_version_id),
            ).fetchone()
            if source is None:
                continue
            result = validate_candidate(
                entry_id=item.entry_id,
                source_key_text=item.key_text,
                translation=item.target_text,
                source_table=str(source[1]),
                field_path=str(source[2]),
                routing_scope=str(source[0]),
                configs=workflow_configs or {},
            )
            if result.ok:
                reviewed_count += 1
            else:
                flagged_count += 1
                warnings.append(
                    {
                        "code": "SEED_GATES_FAILED",
                        "message": "Matched seed would fail deterministic gates.",
                        "detail": {"entry_id": item.entry_id, "gate_errors": result.errors},
                    }
                )
    if not dry_run and (seed_plan or stage4):
        now_utc = utc_now_iso()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            if stage4:
                latest_inside = conn.execute(
                    "SELECT MAX(snapshot_id) FROM master_snapshots WHERE status='COMPLETE'"
                ).fetchone()[0]
                if int(latest_inside or 0) != target_sid:
                    raise CliUsageError(
                        "Snapshot changed during seed preflight.", error_code="SNAPSHOT_NOT_CURRENT"
                    )
                inside_fingerprint = conn.execute(
                    "SELECT rel_path,file_sha256 FROM external_files "
                    "WHERE root_kind=? ORDER BY rel_path,file_sha256",
                    (root_kind,),
                ).fetchall()
                if any(
                    "\t" in str(row[0]) or "\n" in str(row[0])
                    for row in inside_fingerprint
                ):
                    raise CliUsageError(
                        "Indexed external file paths cannot contain tabs or newlines.",
                        error_code="INVALID_EXTERNAL_REL_PATH",
                    )
                digest_inside = hashlib.sha256(
                    b"".join(
                        str(row[0]).encode("utf-8") + b"\t" + str(row[1]).encode("ascii") + b"\n"
                        for row in inside_fingerprint
                    )
                ).hexdigest()
                if digest_inside != fingerprint_sha256:
                    raise CliUsageError(
                        "External index changed during seed preflight.", error_code="TL_INDEX_STALE"
                    )
                cur = conn.execute(
                    (
                        "INSERT INTO seed_runs(snapshot_id,tl_fingerprint_sha256,mode"
                        ",created_at,summary_json) VALUES(?,?,?,?,?)"
                    ),
                    (
                        target_sid,
                        fingerprint_sha256,
                        "RECHECK_APPLY" if recheck_drafted_seeds else "APPLY",
                        now_utc,
                        json.dumps(
                            {"candidate_count": len(seed_plan)},
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    ),
                )
                seed_run_id = int(cur.lastrowid)
            for item in seed_plan:
                if stage4:
                    from mimi.workflow.glossary_matcher import validator_policy_sha256
                    from mimi.workflow.validator import validate_candidate

                    source = conn.execute(
                        (
                            "SELECT se.context_sha256,se.routing_scope,e.source_table,e.f"
                            "ield_path,\n                                  ew.workflow_sta"
                            "te,ew.selected_revision_id,e.presence,e.compile_policy,r.tar"
                            "get_text\n                           FROM snapshot_entries se"
                            " JOIN entries e ON e.entry_id=se.entry_id\n                  "
                            "         JOIN entry_work ew ON ew.entry_id=se.entry_id AND e"
                            "w.source_version_id=se.source_version_id\n                   "
                            "        LEFT JOIN revisions r ON r.revision_id=ew.selected_r"
                            "evision_id\n                            AND r.entry_id=ew.ent"
                            "ry_id AND r.source_version_id=ew.source_version_id\n         "
                            "                  WHERE se.snapshot_id=? AND se.entry_id=? A"
                            "ND se.source_version_id=?\n                             AND e"
                            ".presence='ACTIVE' AND e.compile_policy!='EXCLUDE'"
                        ),
                        (target_sid, item.entry_id, item.source_version_id),
                    ).fetchone()
                    expected_state = preflight_states.get(item.entry_id)
                    actual_state = (
                        (source[6], source[7], source[4], source[5], source[8])
                        if source is not None
                        else None
                    )
                    if (
                        actual_state is None
                        or expected_state is None
                        or actual_state != tuple(expected_state)
                    ):
                        raise CliUsageError(
                            "Candidate changed during seed preflight.",
                            error_code="TL_INDEX_STALE",
                            detail={"entry_id": item.entry_id},
                        )
                    if item.entry_id in recheck_targets:
                        selected = conn.execute(
                            "SELECT origin,validator_verdict,seed_run_id FROM revisions "
                            "WHERE revision_id=?",
                            (source[5],),
                        ).fetchone()
                        if source[4] != "DRAFTED" or selected != ("PRICONNERE_SEED", None, None):
                            continue
                    elif source[4] not in ("UNTRANSLATED", "NEEDS_RETRANSLATION"):
                        raise CliUsageError(
                            "Candidate state changed during seed preflight.",
                            error_code="TL_INDEX_STALE",
                            detail={"entry_id": item.entry_id},
                        )
                    result = validate_candidate(
                        entry_id=item.entry_id,
                        source_key_text=item.key_text,
                        translation=item.target_text,
                        source_table=str(source[2]),
                        field_path=str(source[3]),
                        routing_scope=str(source[1]),
                        configs=workflow_configs or {},
                    )
                    policy_hash = validator_policy_sha256(workflow_configs or {})
                    verdict = "PASS" if result.ok else "FAIL"
                    report_json = json.dumps(
                        result.report,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=True,
                        allow_nan=False,
                    )
                    rev_id = create_revision(
                        conn,
                        entry_id=item.entry_id,
                        source_version_id=item.source_version_id,
                        target_text=item.target_text,
                        origin="PRICONNERE_SEED",
                        notes=f"seeded from {item.source_rel}:{item.source_line}",
                        validator_verdict=verdict,
                        validator_report_json=report_json,
                        validator_policy_sha256=policy_hash,
                        agent_role="SEEDER",
                        seed_run_id=seed_run_id,
                        created_at=now_utc,
                    )
                    next_state = "REVIEWED" if result.ok else "FLAGGED"
                    transition_work_state(
                        conn,
                        entry_id=item.entry_id,
                        source_version_id=item.source_version_id,
                        to_state=next_state,
                        actor="priconnere_seeder",
                        reason="STAGE4_TL_SEED_PASS"
                        if result.ok
                        else "STAGE4_TL_SEED_VALIDATION_FAIL",
                        selected_revision_id=rev_id,
                        context_sha256=str(source[0]),
                        detail={
                            "source_file": item.source_rel,
                            "line_no": item.source_line,
                            "gate_errors": result.errors,
                        },
                        now_utc=now_utc,
                    )
                    if result.ok:
                        reviewed_count += 1
                    else:
                        flagged_count += 1
                        warnings.append(
                            {
                                "code": "SEED_GATES_FAILED",
                                "message": "Matched seed failed deterministic gates.",
                                "detail": {
                                    "entry_id": item.entry_id,
                                    "revision_id": rev_id,
                                    "gate_errors": result.errors,
                                },
                            }
                        )
                    continue
                rev_id = create_revision(
                    conn,
                    entry_id=item.entry_id,
                    source_version_id=item.source_version_id,
                    target_text=item.target_text,
                    origin="PRICONNERE_SEED",
                    notes=f"seeded from {item.source_rel}:{item.source_line}",
                    created_at=now_utc,
                )
                transition_work_state(
                    conn,
                    entry_id=item.entry_id,
                    source_version_id=item.source_version_id,
                    to_state="DRAFTED",
                    actor="priconnere_seeder",
                    reason="PRICONNERE_SEED_IMPORT",
                    selected_revision_id=rev_id,
                    detail={"source_file": item.source_rel, "line_no": item.source_line},
                    now_utc=now_utc,
                )
                seeded_drafted += 1
            if stage4 and seed_run_id is not None:
                conn.execute(
                    "UPDATE seed_runs SET summary_json=? WHERE seed_run_id=?",
                    (
                        json.dumps(
                            {
                                "candidate_count": len(seed_plan),
                                "reviewed_count": reviewed_count,
                                "flagged_count": flagged_count,
                                "warning_count": len(warnings),
                            },
                            sort_keys=True,
                            separators=(",", ":"),
                            ensure_ascii=True,
                        ),
                        seed_run_id,
                    ),
                )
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
        seeded_drafted = 0 if stage4 else len(seed_plan)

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
        skipped_collision=skipped_collision,
        warnings=warnings,
        regex_unverifiable_count=len(unverifiable_regexes),
        regex_timeout_count=regex_timeout_count,
        seed_run_id=seed_run_id,
        reviewed_count=reviewed_count,
        flagged_count=flagged_count,
    )
