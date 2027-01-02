"""Strictly read-only live batch health checker and loopback dashboard server."""

from __future__ import annotations

import errno
import io
import json
import os
import secrets
import sqlite3
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zipfile import BadZipFile, ZipFile

from mimi.config import MimiConfig
from mimi.db.readonly_snapshot import (
    GlossaryProfileError,
    _parse_snapshot_row,
    open_workspace_readonly,
)
from mimi.extract.text_utils import sha256_text
from mimi.skill.state import load_skill_state, skill_state_path
from mimi.workpack.binding import (
    WORKPACK_BINDING_META_PREFIX,
    compute_binding_sha256,
    compute_prior_en_sha256,
)

from . import github, manifest, zip_bundle
from .protocol import (
    _PROTECTED_SCRIPTS,
    COLLECTED_PACKS_FILE,
    FORBIDDEN_SCRIPT_EXTS,
    MAX_MEMBERS,
    MAX_RESPONSE,
    MAX_TOTAL,
    checkpoint_name_for,
    decode,
    encode,
    id_field_for,
    packet_type,
    response_digest,
    safe_path,
)

HEALTH_SCHEMA_VERSION = 1
ACTIVE_MTIME_SECONDS = 300
_SQL_CHUNK = 500
_MAX_LISTED_ERRORS = 20
_HASH_WORKERS = 8
_HASH_PARALLEL_THRESHOLD = 16
_SKILL_CACHE_LOCK = threading.Lock()
_SKILL_STATE_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, tuple[bool, str]]]] = {}
_INPUT_HASH_LOCK = threading.Lock()
_INPUT_HASH_CACHE: dict[str, tuple[tuple[int, int, int], str]] = {}
_CHECKPOINT_CACHE_LOCK = threading.Lock()
_CHECKPOINT_CACHE: dict[str, tuple[tuple[Any, ...], tuple[str, Any, Any]]] = {}
_MANIFEST_CACHE_LOCK = threading.Lock()
_MANIFEST_CACHE: dict[str, tuple[tuple[Any, ...], tuple[Path, dict[str, Any], str, dict[str, Any]]]] = {}
_DB_HEALTH_CACHE_LOCK = threading.Lock()
_DB_HEALTH_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_ALL_CACHE_ENTRIES: tuple[tuple[threading.Lock, dict[Any, Any]], ...] = (
    (_SKILL_CACHE_LOCK, _SKILL_STATE_CACHE),
    (_INPUT_HASH_LOCK, _INPUT_HASH_CACHE),
    (_CHECKPOINT_CACHE_LOCK, _CHECKPOINT_CACHE),
    (_MANIFEST_CACHE_LOCK, _MANIFEST_CACHE),
    (_DB_HEALTH_CACHE_LOCK, _DB_HEALTH_CACHE),
)
_CSP_HEADER = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "connect-src 'self' https://api.github.com; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
_CHECKPOINT_BOUND_KEYS = frozenset(
    {"assignment_id", "workpack_id", "binding_sha256", "packet_sha256", "entry_id"}
)
_HEALTH_RANK = {"healthy": 0, "collected": 0, "running": 1, "attention": 2, "error": 3}


def clear_health_caches() -> None:
    """Clear all in-memory health inspection caches atomically."""
    for cache_lock, cache_dict in _ALL_CACHE_ENTRIES:
        with cache_lock:
            cache_dict.clear()


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _loads_strict(raw: bytes) -> Any:
    return decode(raw)


def _is_reparse_or_symlink(info: os.stat_result) -> bool:
    return bool(
        stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400)
    )


def _sha256_file_readonly(path: Path, limit: int = MAX_RESPONSE, *, deep: bool = False) -> str:
    info = path.lstat()
    if _is_reparse_or_symlink(info):
        raise ValueError(f"Linked path is forbidden: {path.name}")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Unsafe file type or link count: {path.name}")
    if info.st_size > limit:
        raise ValueError(f"Oversized file: {path.name}")
    sig = (info.st_size, info.st_mtime_ns, info.st_ino)
    cache_key = os.path.abspath(path)
    if not deep:
        with _INPUT_HASH_LOCK:
            cached = _INPUT_HASH_CACHE.get(cache_key)
            if cached is not None and cached[0] == sig:
                return cached[1]
    with path.open("rb") as handle:
        raw = handle.read(info.st_size + 1)
    if len(raw) > limit:
        raise ValueError(f"Oversized file: {path.name}")
    digest_hex = sha256(raw).hexdigest()
    with _INPUT_HASH_LOCK:
        if len(_INPUT_HASH_CACHE) >= 16384:
            _INPUT_HASH_CACHE.clear()
        _INPUT_HASH_CACHE[cache_key] = (sig, digest_hex)
    return digest_hex


def _file_header_sig(path: Path, header_slice: slice | None = None) -> tuple[Any, ...] | None:
    """Return a fast (size, mtime_ns, ino, header_bytes) signature without opening SQLite."""
    try:
        info = path.lstat()
    except OSError:
        return None
    if _is_reparse_or_symlink(info) or not stat.S_ISREG(info.st_mode):
        return None
    hdr = b""
    if header_slice is not None and info.st_size >= (header_slice.stop or 0):
        try:
            with path.open("rb") as handle:
                hdr = handle.read(header_slice.stop)[header_slice]
        except OSError:
            return None
    return (info.st_size, info.st_mtime_ns, info.st_ino, hdr)


def _load_run_cached(
    cfg: MimiConfig,
    pointer: dict[str, Any],
    *,
    deep: bool = False,
) -> tuple[Path, dict[str, Any], str, dict[str, Any]]:
    """Load frozen dispatch manifest/state using a stat-keyed cache unless deep=True."""
    run_id = str(pointer.get("run_id") or "")
    expected_sha = str(pointer.get("manifest_sha256") or "")
    if not deep and run_id:
        try:
            directory = safe_path(manifest.root(cfg), "dispatch", run_id)
            m_st = (directory / "manifest.json").lstat()
            s_st = (directory / "state.json").lstat()
            if (
                not _is_reparse_or_symlink(m_st)
                and not _is_reparse_or_symlink(s_st)
                and stat.S_ISREG(m_st.st_mode)
                and stat.S_ISREG(s_st.st_mode)
            ):
                cache_key = os.path.abspath(directory)
                sig = (
                    expected_sha,
                    m_st.st_size,
                    m_st.st_mtime_ns,
                    m_st.st_ino,
                    s_st.st_size,
                    s_st.st_mtime_ns,
                    s_st.st_ino,
                )
                with _MANIFEST_CACHE_LOCK:
                    cached = _MANIFEST_CACHE.get(cache_key)
                    if cached is not None and cached[0] == sig:
                        return cached[1]
                loaded = manifest.load_run(cfg)
                with _MANIFEST_CACHE_LOCK:
                    if len(_MANIFEST_CACHE) >= 8:
                        _MANIFEST_CACHE.clear()
                    _MANIFEST_CACHE[cache_key] = (sig, loaded)
                return loaded
        except (OSError, ValueError):
            pass
    return manifest.load_run(cfg)


def _inspect_db_readonly_cached(
    cfg: MimiConfig,
    run: dict[str, Any],
    manifest_sha: str,
    state: dict[str, Any],
    *,
    is_active: bool = True,
    deep: bool = False,
) -> dict[str, Any]:
    """Stat + SQLite-header-keyed wrapper around _inspect_db_readonly (bypassed when deep=True)."""
    if deep:
        return _inspect_db_readonly(cfg, run, manifest_sha, state, is_active=is_active, deep=True)
    db_path = cfg.workspace_db_path
    wal_path = Path(str(db_path) + "-wal")
    sk_path = skill_state_path(cfg)
    cache_key = (
        os.path.abspath(db_path),
        _file_header_sig(db_path, slice(24, 28)),  # SQLite file change counter
        _file_header_sig(wal_path, slice(8, 16)),  # SQLite WAL salt1/salt2
        _file_header_sig(sk_path),
        manifest_sha,
        str(state.get("status") or ""),
        bool(is_active),
    )
    with _DB_HEALTH_CACHE_LOCK:
        cached = _DB_HEALTH_CACHE.get(cache_key)
        if cached is not None:
            return cached
    result = _inspect_db_readonly(cfg, run, manifest_sha, state, is_active=is_active, deep=False)
    with _DB_HEALTH_CACHE_LOCK:
        if len(_DB_HEALTH_CACHE) >= 8:
            _DB_HEALTH_CACHE.clear()
        _DB_HEALTH_CACHE[cache_key] = result
    return result


def _load_skill_status_index_cached(
    sk_path: Path,
    *,
    deep: bool = False,
) -> dict[str, tuple[bool, str]] | None:
    """Load slim {gid: (removed, status)} map, cached by (size, mtime_ns, ino) unless deep=True."""
    try:
        st = sk_path.lstat()
    except OSError:
        return None
    if _is_reparse_or_symlink(st) or not stat.S_ISREG(st.st_mode):
        return None
    key = str(sk_path.resolve())
    sig = (st.st_size, st.st_mtime_ns, st.st_ino)
    if not deep:
        with _SKILL_CACHE_LOCK:
            cached = _SKILL_STATE_CACHE.get(key)
            if cached is not None and cached[0] == sig:
                return cached[1]
    sk_state = load_skill_state(sk_path)
    if sk_state is None:
        return None
    raw_groups = sk_state.get("groups") or {}
    slim: dict[str, tuple[bool, str]] = {
        str(gid): (bool(grp.get("removed")), str(grp.get("status") or ""))
        for gid, grp in raw_groups.items()
        if isinstance(grp, dict)
    }
    with _SKILL_CACHE_LOCK:
        if len(_SKILL_STATE_CACHE) >= 16:
            _SKILL_STATE_CACHE.clear()
        _SKILL_STATE_CACHE[key] = (sig, slim)
    return slim


def _read_bytes_readonly(path: Path, limit: int = MAX_RESPONSE) -> bytes:
    info = path.lstat()
    if _is_reparse_or_symlink(info):
        raise ValueError(f"Linked path is forbidden: {path.name}")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Unsafe file type or link count: {path.name}")
    if info.st_size > limit:
        raise ValueError(f"Oversized file: {path.name}")
    with path.open("rb") as handle:
        raw = handle.read(info.st_size + 1)
    if len(raw) > limit:
        raise ValueError(f"Oversized file: {path.name}")
    return raw


def _is_lock_contention(exc: OSError) -> bool:
    if isinstance(exc, BlockingIOError):
        return True
    if getattr(exc, "winerror", None) == 33:
        return True
    return exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)


def _probe_lock_readonly(folder: Path) -> bool:
    """Probe .worker.lock without ever creating or modifying it."""
    try:
        lock_path = safe_path(folder, ".worker.lock")
    except ValueError:
        return False
    if not lock_path.exists():
        return False
    try:
        info = lock_path.lstat()
        if _is_reparse_or_symlink(info) or not stat.S_ISREG(info.st_mode):
            return False
        with lock_path.open("r+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    return _is_lock_contention(exc)
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                return False

            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                return _is_lock_contention(exc)
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            except OSError:
                pass
            return False
    except FileNotFoundError:
        return False
    except OSError as exc:
        return _is_lock_contention(exc)


def _scan_job_hygiene_all(folder: Path) -> list[str]:
    """Collect stray script paths and symlink violations via scandir without aborting early."""
    errors: list[str] = []
    root_abs = os.path.abspath(folder)
    stack: list[tuple[str, str]] = [(root_abs, "")]
    while stack:
        cur_path, rel_prefix = stack.pop()
        is_root = cur_path == root_abs
        try:
            with os.scandir(cur_path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[tuple[str, str]] = []
        for entry in entries:
            name = entry.name
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if _is_reparse_or_symlink(info):
                kind = "directory" if stat.S_ISDIR(info.st_mode) else "file"
                errors.append(f"Linked {kind} forbidden: {rel}")
                if len(errors) >= _MAX_LISTED_ERRORS:
                    return errors
                continue
            if stat.S_ISDIR(info.st_mode):
                subdirs.append((entry.path, rel))
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in FORBIDDEN_SCRIPT_EXTS and not (is_root and name in _PROTECTED_SCRIPTS):
                errors.append(f"Forbidden script file: {rel}")
                if len(errors) >= _MAX_LISTED_ERRORS:
                    return errors
        stack.extend(reversed(subdirs))
    return errors


def _latest_activity_mtime(folder: Path) -> float | None:
    latest: float | None = None
    results = folder / "results"
    if results.is_dir():
        try:
            with os.scandir(results) as it:
                for entry in it:
                    try:
                        mt = entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    if latest is None or mt > latest:
                        latest = mt
        except OSError:
            pass
    try:
        with os.scandir(folder) as it:
            for entry in it:
                name = entry.name
                if name.startswith("_out") and (name.endswith(".txt") or name.endswith(".json")):
                    try:
                        mt = entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    if latest is None or mt > latest:
                        latest = mt
    except OSError:
        pass
    return latest


def _format_age(age_seconds: int | None) -> str:
    if age_seconds is None:
        return ""
    if age_seconds < 60:
        return f"{age_seconds}s ago"
    if age_seconds < 3600:
        return f"{age_seconds // 60}m ago"
    return f"{age_seconds // 3600}h ago"


def _escape_like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _chunks(items: list[str], size: int = _SQL_CHUNK) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _inspect_db_readonly(
    cfg: MimiConfig,
    run: dict[str, Any],
    manifest_sha: str,
    state: dict[str, Any],
    *,
    is_active: bool = True,
    deep: bool = False,
) -> dict[str, Any]:
    """Read-only batched inspection of receipts, review counts, and pending DB drift."""
    run_id = str(run["run_id"])
    packs_by_id: dict[str, tuple[str, dict[str, Any]]] = {
        spec["workpack_id"]: (worker["worker_id"], spec)
        for worker in run["workers"]
        for spec in worker["packs"]
    }
    out: dict[str, Any] = {
        "ok": True,
        "snapshot_drift": False,
        "global_issues": [],
        "receipts": {},
        "receipt_errors": {},
        "review": {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0},
        "worker_flags": {},
        "drifted_packs": [],
        "pack_drift_reasons": {},
        "skill_drift_groups": [],
        "pack_skill_drift": {},
    }

    if not cfg.workspace_db_path.is_file():
        out["ok"] = False
        out["global_issues"].append("Workspace database mimi.db is missing.")
        return out

    identity: dict[str, Any] | None = None
    try:
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshots'"
            ).fetchone()
            snap_row = (
                conn.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
                if has_table is not None
                else None
            )
            if snap_row is None:
                out["ok"] = False
                out["snapshot_drift"] = True
                out["global_issues"].append("Workspace database has no extracted snapshot.")
                return out
            snap = _parse_snapshot_row(dict(snap_row))

            check_drift = is_active and state.get("status") != "RECEIVED"
            if check_drift:
                identity = {
                    "profile": snap.profile,
                    "snapshot_id": snap.snapshot_id,
                    "db_sha256": snap.db_sha256,
                    "glossary_sha256": snap.glossary_sha256,
                    "resolved_units_sha256": snap.resolved_units_sha256,
                }
                if any(run.get(k) != v for k, v in identity.items()):
                    out["ok"] = False
                    out["snapshot_drift"] = True
                    out["global_issues"].append(
                        "Workspace snapshot, DB hash, or glossary changed since dispatch freeze."
                    )

            from .isolation import effective_key_rank, open_isolations

            version = run.get("version", 1)
            out["open_isolations"] = open_isolations(conn)
            out["review"].update(open_isolations=out["open_isolations"], isolated=0)
            prefix = manifest.receipt_key(run_id, "", version=version)
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE ? ESCAPE '\\'",
                (_escape_like_prefix(prefix),),
            ).fetchall()
            receipts: dict[str, dict[str, Any]] = {}
            for row in rows:
                key = str(row["key"])
                if not key.startswith(prefix):
                    continue
                pid = key[len(prefix) :]
                if pid not in packs_by_id:
                    continue
                wid, spec = packs_by_id[pid]
                try:
                    rec = _loads_strict(str(row["value"]).encode("utf-8"))
                except (ValueError, TypeError) as exc:
                    out["receipt_errors"][pid] = f"Corrupt receipt JSON: {exc}"
                    out["ok"] = False
                    continue
                if (
                    not isinstance(rec, dict)
                    or not manifest.valid_dispositions(rec, version)
                    or (version == 2 and rec.get("linked_sha256") != spec["linked_sha256"])
                    or rec.get("manifest_sha256") != manifest_sha
                    or rec.get("binding_sha256") != spec["binding_sha256"]
                    or rec.get("worker_id") != wid
                    or not isinstance(rec.get("targets"), (dict, list))
                    or sorted(rec["targets"]) != sorted(spec["target_ids"])
                ):
                    out["receipt_errors"][pid] = "Committed receipt disagrees with frozen manifest."
                    out["ok"] = False
                    continue
                receipts[pid] = rec
            out["receipts"] = receipts

            # Batched review & per-worker flag counts across receipt targets.
            target_to_worker: dict[str, str] = {}
            for pid, rec in receipts.items():
                wid = packs_by_id[pid][0]
                for eid in rec.get("targets") or ():
                    if isinstance(rec["targets"], dict) and rec["targets"][eid] == "ISOLATED":
                        out["review"]["isolated"] += 1
                        continue
                    target_to_worker[str(eid)] = wid
            if target_to_worker:
                rev = out["review"]
                w_flags: dict[str, dict[str, int]] = {}
                for batch in _chunks(sorted(target_to_worker)):
                    ph = ",".join("?" for _ in batch)
                    t_rows = conn.execute(
                        f"""
                        SELECT e.entry_id, t.status, t.validation_json
                        FROM entries e
                        LEFT JOIN translations t USING(entry_id)
                        WHERE e.entry_id IN ({ph})
                        """,
                        batch,
                    ).fetchall()
                    for tr in t_rows:
                        status = tr["status"]
                        wid = target_to_worker[str(tr["entry_id"])]
                        if status == "FLAGGED":
                            rev["hard_flags"] += 1
                            w_flags.setdefault(wid, {"hard": 0, "soft": 0})["hard"] += 1
                        elif status == "DRAFT":
                            rev["drafts"] += 1
                            try:
                                val = json.loads(tr["validation_json"] or "{}")
                            except ValueError:
                                val = {}
                            if bool(val.get("soft_flags")) and not (
                                val.get("warning_review") or {}
                            ).get("acknowledged", False):
                                rev["soft_flags"] += 1
                                w_flags.setdefault(wid, {"hard": 0, "soft": 0})["soft"] += 1
                        elif status in {"APPROVED", "REVIEWED"}:
                            rev["approved"] += 1
                out["worker_flags"] = w_flags

            # Load committed partial ops receipts for pending ordinary packs (if any).
            partial_prefix = manifest.partial_receipt_key(run_id, "", version=version)
            p_rows = conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE ? ESCAPE '\\'",
                (_escape_like_prefix(partial_prefix),),
            ).fetchall()
            partial_receipts: dict[str, dict[str, Any]] = {}
            for p_row in p_rows:
                p_key = str(p_row["key"])
                if not p_key.startswith(partial_prefix):
                    continue
                pid = p_key[len(partial_prefix) :]
                if pid not in packs_by_id or pid in receipts:
                    continue
                wid, spec = packs_by_id[pid]
                try:
                    partial_receipts[pid] = manifest.validate_partial_receipt(
                        p_row["value"], version=version,
                        manifest_sha=manifest_sha,
                        spec=spec,
                        worker_id=wid,
                    )
                except ValueError as exc:
                    out["pack_drift_reasons"][pid] = f"Partial receipt error: {exc}"
                    out["ok"] = False

            # Batched pending ordinary pack DB drift check (skipped once dispatch is RECEIVED/CLOSED).
            if identity is not None:
                pending_ordinary = [
                    (pid, spec)
                    for pid, (_wid, spec) in packs_by_id.items()
                    if pid not in receipts and packet_type(spec) != "skill_effects"
                ]
                if pending_ordinary:
                    pids = [pid for pid, _ in pending_ordinary]
                    wp_status: dict[str, str] = {}
                    bindings_raw: dict[str, str] = {}
                    items_by_pid: dict[str, dict[str, list[dict[str, Any]]]] = {}
                    for batch in _chunks(pids):
                        ph = ",".join("?" for _ in batch)
                        for r in conn.execute(
                            f"SELECT workpack_id, status FROM workpacks WHERE workpack_id IN ({ph})",
                            batch,
                        ).fetchall():
                            wp_status[str(r["workpack_id"])] = str(r["status"])
                        m_keys = [f"{WORKPACK_BINDING_META_PREFIX}{pid}" for pid in batch]
                        for r in conn.execute(
                            f"SELECT key, value FROM meta WHERE key IN ({ph})",
                            m_keys,
                        ).fetchall():
                            pid_k = str(r["key"])[len(WORKPACK_BINDING_META_PREFIX) :]
                            bindings_raw[pid_k] = str(r["value"])
                        for r in conn.execute(
                            f"""
                            SELECT workpack_id, entry_id, source_sha256, linked_entries_json
                            FROM workpack_items
                            WHERE workpack_id IN ({ph})
                            """,
                            batch,
                        ).fetchall():
                            p_id = str(r["workpack_id"])
                            e_id = str(r["entry_id"])
                            try:
                                linked_list = _loads_strict(
                                    str(r["linked_entries_json"]).encode("utf-8")
                                )
                            except (ValueError, TypeError):
                                linked_list = None
                            if not isinstance(linked_list, list) or not any(
                                isinstance(item, dict)
                                and item.get("entry_id") == e_id
                                and item.get("source_sha256") == r["source_sha256"]
                                for item in linked_list
                            ):
                                out["pack_drift_reasons"][p_id] = "Malformed linked representative metadata."
                                continue
                            items_by_pid.setdefault(p_id, {})[e_id] = linked_list

                    # Validate pack-level status & bindings, collecting target IDs for one batched live query.
                    live_needed: set[str] = set()
                    valid_linked: dict[str, dict[str, list[dict[str, Any]]]] = {}
                    for pid, spec in pending_ordinary:
                        if pid in out["pack_drift_reasons"]:
                            continue
                        allowed_statuses = {"OPEN", "IMPORTED"} if pid in partial_receipts else {"OPEN"}
                        if wp_status.get(pid) not in allowed_statuses:
                            out["pack_drift_reasons"][pid] = (
                                f"Workpack status is {wp_status.get(pid, 'MISSING')} (expected OPEN)."
                            )
                            continue
                        raw_b = bindings_raw.get(pid)
                        if not raw_b:
                            out["pack_drift_reasons"][pid] = "Missing workpack binding record."
                            continue
                        try:
                            b_doc = _loads_strict(raw_b.encode("utf-8"))
                        except (ValueError, TypeError):
                            out["pack_drift_reasons"][pid] = "Corrupt workpack binding record."
                            continue
                        if (
                            not isinstance(b_doc, dict)
                            or b_doc.get("workpack_id") != pid
                            or b_doc.get("generation_id") != run.get("generation")
                            or b_doc.get("include_skill_action_regex") is not False
                            or b_doc.get("binding_sha256") != spec["binding_sha256"]
                            or b_doc.get("representative_entry_ids") != spec["entry_ids"]
                            or b_doc.get("linked_entry_count") != len(spec["target_ids"])
                            or any(b_doc.get(k) != v for k, v in identity.items())
                        ):
                            out["pack_drift_reasons"][pid] = "Workpack binding differs from frozen manifest."
                            continue
                        linked_map = items_by_pid.get(pid) or {}
                        if set(linked_map) != set(spec["entry_ids"]):
                            out["pack_drift_reasons"][pid] = "Workpack membership changed in DB."
                            continue
                        if compute_binding_sha256(linked_map) != spec["linked_sha256"]:
                            out["pack_drift_reasons"][pid] = "Linked target binding hash changed."
                            continue
                        targets_seen: set[str] = set()
                        dup_target = False
                        for linked_list in linked_map.values():
                            for item in linked_list:
                                tid = str(item.get("entry_id") or "")
                                if not tid or tid in targets_seen:
                                    dup_target = True
                                    break
                                targets_seen.add(tid)
                            if dup_target:
                                break
                        if dup_target or sorted(targets_seen) != sorted(spec["target_ids"]):
                            out["pack_drift_reasons"][pid] = "Linked target IDs changed in DB."
                            continue
                        valid_linked[pid] = linked_map
                        live_needed.update(targets_seen)

                    # One batched entries+translations query across all pending linked targets.
                    live_rows: dict[str, sqlite3.Row] = {}
                    for batch in _chunks(sorted(live_needed)):
                        ph = ",".join("?" for _ in batch)
                        for r in conn.execute(
                            f"""
                            SELECT e.entry_id, e.presence_status, e.source_sha256,
                                   e.last_snapshot_id, e.context_json,
                                   t.en_text,
                                   COALESCE(t.status, 'UNTRANSLATED') AS status,
                                   COALESCE(t.origin, '') AS origin,
                                   COALESCE(t.source_sha256, '') AS tl_source_sha256
                            FROM entries e
                            LEFT JOIN translations t USING(entry_id)
                            WHERE e.entry_id IN ({ph})
                            """,
                            batch,
                        ).fetchall():
                            live_rows[str(r["entry_id"])] = r

                    for pid, linked_map in valid_linked.items():
                        reason = None
                        p_target_states = (
                            partial_receipts[pid]["target_states"]
                            if pid in partial_receipts
                            else {}
                        )
                        for linked_list in linked_map.values():
                            for item in linked_list:
                                tid = str(item["entry_id"])
                                live = live_rows.get(tid)
                                p_st = p_target_states.get(tid)
                                expected_status = p_st["status"] if p_st is not None else item["prior_status"]
                                expected_origin = p_st["origin"] if p_st is not None else item["prior_origin"]
                                expected_en_sha = (
                                    p_st["en_sha256"] if p_st is not None else item["prior_en_sha256"]
                                )
                                if (
                                    live is None
                                    or live["presence_status"] != "ACTIVE"
                                    or live["source_sha256"] != item["source_sha256"]
                                    or live["last_snapshot_id"] != item["last_snapshot_id"]
                                    or sha256_text(live["context_json"]) != item["context_sha256"]
                                    or ((live["status"] != expected_status or live["origin"] != expected_origin
                                         or compute_prior_en_sha256(live["en_text"]) != expected_en_sha)
                                        and effective_key_rank(dict(live)) > 4)
                                ):
                                    reason = f"Linked target drift on {tid}."
                                    break
                            if reason:
                                break
                        if reason:
                            out["pack_drift_reasons"][pid] = reason

                    if out["pack_drift_reasons"]:
                        out["ok"] = False
                        out["drifted_packs"] = sorted(out["pack_drift_reasons"])
    except (GlossaryProfileError, OSError, sqlite3.Error, ValueError) as exc:
        out["ok"] = False
        out["global_issues"].append(f"Read-only DB inspection failed: {exc}")

    # Pending skill_effects state.json drift check.
    if identity is not None:
        receipts_ok = out["receipts"]
        pending_skills = [
            (pid, spec)
            for pid, (_wid, spec) in packs_by_id.items()
            if pid not in receipts_ok and packet_type(spec) == "skill_effects"
        ]
        if pending_skills:
            sk_path = skill_state_path(cfg)
            status_idx = _load_skill_status_index_cached(sk_path, deep=deep)
            if status_idx is None:
                out["ok"] = False
                out["global_issues"].append(
                    "Missing or unreadable data/skill_effects/state.json for pending skill_effects packs."
                )
            else:
                drifted_groups: set[str] = set()
                for pid, spec in pending_skills:
                    bad_for_pack: list[str] = []
                    for gid in spec["entry_ids"]:
                        entry = status_idx.get(str(gid))
                        if entry is None or entry[0] or entry[1] not in ("PENDING", "STALE"):
                            bad_for_pack.append(str(gid))
                            drifted_groups.add(str(gid))
                    if bad_for_pack:
                        out["pack_skill_drift"][pid] = bad_for_pack
                        out["ok"] = False
                out["skill_drift_groups"] = sorted(drifted_groups)

    return out


def _inspect_collected_file(
    folder: Path, *, valid_pack_ids: set[str] | None = None
) -> tuple[set[str], str | None]:
    path = safe_path(folder, COLLECTED_PACKS_FILE)
    if not path.exists():
        return set(), None
    try:
        doc = _loads_strict(_read_bytes_readonly(path, MAX_RESPONSE))
    except (OSError, ValueError) as exc:
        return set(), f"Corrupt {COLLECTED_PACKS_FILE}: {exc}"
    if type(doc) is not dict:
        return set(), f"Invalid {COLLECTED_PACKS_FILE}: expected JSON object."
    if not set(doc) <= {"version", "collected_pack_ids"} or "collected_pack_ids" not in doc:
        return set(), f"Invalid {COLLECTED_PACKS_FILE}: unexpected or missing fields."
    if "version" in doc and (type(doc["version"]) is not int or doc["version"] != 1):
        return set(), f"Invalid {COLLECTED_PACKS_FILE}: unsupported version {doc['version']!r}."
    raw_ids = doc["collected_pack_ids"]
    if type(raw_ids) is not list or any(type(x) is not str or not x for x in raw_ids):
        return set(), f"Invalid {COLLECTED_PACKS_FILE}: collected_pack_ids must be list[str]."
    ids = set(raw_ids)
    if len(ids) != len(raw_ids):
        return set(), f"Invalid {COLLECTED_PACKS_FILE}: duplicate pack IDs."
    if valid_pack_ids is not None:
        unknown_ids = sorted(ids - valid_pack_ids)
        if unknown_ids:
            sample = ", ".join(unknown_ids[:5])
            return set(), f"Invalid {COLLECTED_PACKS_FILE}: unknown pack ID(s) not in assignment ({sample})."
    return ids, None


def _validate_checkpoint_light(
    raw: bytes,
    *,
    assignment_id: str | None,
    workpack_id: str,
    spec: dict[str, Any],
    entry_id: str,
    ptype: str,
    version: int = 1,
) -> tuple[str, Any, Any]:
    """Lightweight structural & binding check for live health scans."""
    rec = _loads_strict(raw)
    if type(rec) is not dict:
        raise ValueError("checkpoint must be a JSON object")
    if rec.get("workpack_id") != workpack_id:
        raise ValueError("workpack_id mismatch")
    if rec.get("binding_sha256") != spec["binding_sha256"]:
        raise ValueError("binding_sha256 mismatch")
    if rec.get("packet_sha256") != spec["packet_sha256"]:
        raise ValueError("packet_sha256 mismatch")
    if rec.get("entry_id") != entry_id:
        raise ValueError("entry_id mismatch")
    if assignment_id is not None and rec.get("assignment_id") != assignment_id:
        raise ValueError("assignment_id mismatch")
    keys = set(rec)
    if version == 2 and keys == _CHECKPOINT_BOUND_KEYS | {"isolated"}:
        from .protocol import validate_isolation
        validate_isolation(rec["isolated"], checkpoint=True)
        return "isolated", rec["isolated"], None
    if keys == _CHECKPOINT_BOUND_KEYS | {"en"}:
        if type(rec["en"]) is not str:
            raise ValueError("'en' must be str")
        return "en", rec["en"], None
    if ptype == "skill_effects" and keys == _CHECKPOINT_BOUND_KEYS | {"en", "clause_en"}:
        if type(rec["en"]) is not str:
            raise ValueError("'en' must be str")
        clauses = rec["clause_en"]
        if type(clauses) is not list or not all(type(c) is str for c in clauses):
            raise ValueError("'clause_en' must be list[str]")
        return "en", rec["en"], clauses
    if keys == _CHECKPOINT_BOUND_KEYS | {"hold"}:
        reason = rec["hold"]
        if type(reason) is not str or not reason.strip() or len(reason) > 500:
            raise ValueError("invalid hold reason")
        return "hold", reason, None
    raise ValueError("unexpected checkpoint fields")


def _inspect_agent_unit(
    directory: Path,
    jobs_root: Path,
    unit_rec: dict[str, Any],
    *,
    is_hybrid_batch: bool,
    receipts: dict[str, dict[str, Any]],
    now_epoch: float,
    deep: bool = False,
) -> dict[str, Any]:
    unit_id = str(unit_rec["batch_id"] if is_hybrid_batch else unit_rec["worker_id"])
    packs: list[dict[str, Any]] = list(unit_rec["packs"])
    spec_by_pid = {spec["workpack_id"]: spec for spec in packs}
    seg_ids = sorted(
        {str(spec.get("segment_id") or unit_id) for spec in packs}
        if is_hybrid_batch
        else {unit_id}
    )

    info: dict[str, Any] = {
        "id": unit_id,
        "missing_folder": False,
        "hygiene_errors": [],
        "integrity_errors": [],
        "corrupt_checkpoints": [],
        "collected_sync_issues": [],
        "lock_active": False,
        "last_checkpoint_mtime": None,
        "last_activity_age_seconds": None,
        "running": False,
        "saved": 0, "isolated": 0,
        "pending": 0,
        "held": [],
        "complete_packs": 0,
        "received": sum(1 for spec in packs if spec["workpack_id"] in receipts),
        "pack_count": len(packs),
        "entry_count": sum(len(spec["entry_ids"]) for spec in packs),
        "agent_digests": {},
        "collected_elsewhere": set(),
        "segments": {
            sid: {
                "saved": 0, "isolated": 0,
                "pending": 0,
                "held": [],
                "complete_packs": 0,
                "received": 0,
                "pack_count": 0,
                "entry_count": 0,
                "corrupt_checkpoints": [],
            }
            for sid in seg_ids
        },
    }
    for spec in packs:
        sid = str(spec.get("segment_id") or unit_id) if is_hybrid_batch else unit_id
        st = info["segments"][sid]
        st["pack_count"] += 1
        st["entry_count"] += len(spec["entry_ids"])
        if spec["workpack_id"] in receipts:
            st["received"] += 1

    # 1. Verify frozen out/<id>/ contract and load rules_path/assignment_id.
    rules_name: str | None = None
    rules_sha: str | None = None
    version = 1
    assignment_id: str | None = None
    try:
        out_dir = safe_path(directory, "out", unit_id)
        if not out_dir.is_dir():
            info["integrity_errors"].append(f"Frozen out/{unit_id}/ directory is missing.")
        else:
            assn_raw = _read_bytes_readonly(safe_path(out_dir, "ASSIGNMENT.json"), MAX_TOTAL)
            if sha256(assn_raw).hexdigest() != unit_rec["assignment_sha256"]:
                info["integrity_errors"].append(f"Frozen out/{unit_id}/ASSIGNMENT.json hash mismatch.")
            else:
                job_doc = json.loads(assn_raw.decode("utf-8"))
                if isinstance(job_doc, dict):
                    version = job_doc.get("version", 1)
                    if type(version) is not int or version not in (1, 2):
                        raise ValueError("Invalid frozen job version")
                    if type(job_doc.get("rules_path")) is str:
                        rules_name = job_doc["rules_path"]
                    if type(job_doc.get("rules_sha256")) is str:
                        rules_sha = job_doc["rules_sha256"]
                    if type(job_doc.get("assignment_id")) is str:
                        assignment_id = job_doc["assignment_id"]
            if unit_rec.get("helper_sha256") is not None:
                h_path = safe_path(out_dir, "helper.py")
                if not h_path.exists():
                    info["integrity_errors"].append(f"Frozen out/{unit_id}/helper.py is missing.")
                elif _sha256_file_readonly(h_path, deep=deep) != unit_rec["helper_sha256"]:
                    info["integrity_errors"].append(f"Frozen out/{unit_id}/helper.py hash mismatch.")
            if unit_rec.get("agents_md_sha256") is not None:
                a_path = safe_path(out_dir, "AGENTS.md")
                if not a_path.exists():
                    info["integrity_errors"].append(f"Frozen out/{unit_id}/AGENTS.md is missing.")
                elif _sha256_file_readonly(a_path, deep=deep) != unit_rec["agents_md_sha256"]:
                    info["integrity_errors"].append(f"Frozen out/{unit_id}/AGENTS.md hash mismatch.")
            if rules_name and rules_sha:
                r_path = safe_path(out_dir, rules_name)
                if not r_path.exists():
                    info["integrity_errors"].append(f"Frozen out/{unit_id}/{rules_name} is missing.")
                elif _sha256_file_readonly(r_path, deep=deep) != rules_sha:
                    info["integrity_errors"].append(f"Frozen out/{unit_id}/{rules_name} hash mismatch.")
    except (OSError, ValueError) as exc:
        info["integrity_errors"].append(f"Frozen out/{unit_id}/ check failed: {exc}")

    # 2. Check live Agent job folder.
    try:
        folder = safe_path(jobs_root, unit_id)
    except ValueError as exc:
        info["missing_folder"] = True
        info["integrity_errors"].append(str(exc))
        return info

    if not folder.is_dir():
        info["missing_folder"] = True
        info["integrity_errors"].append(f"Agent job folder {unit_id}/ is missing on disk.")
        return info

    # 3. Hygiene scan (all stray scripts/symlinks, never short-circuiting sibling batches).
    info["hygiene_errors"] = _scan_job_hygiene_all(folder)

    # 4. Input file integrity checks inside the job folder (scandir + parallel SHA-256).
    expected_root_inputs: list[tuple[str, str, int]] = [
        ("ASSIGNMENT.json", unit_rec["assignment_sha256"], MAX_TOTAL),
    ]
    if unit_rec.get("helper_sha256") is not None:
        expected_root_inputs.append(("worker.py", unit_rec["helper_sha256"], MAX_RESPONSE))
    if unit_rec.get("agents_md_sha256") is not None:
        expected_root_inputs.append(("AGENTS.md", unit_rec["agents_md_sha256"], MAX_RESPONSE))
    if rules_name and rules_sha:
        expected_root_inputs.append((rules_name, rules_sha, MAX_RESPONSE))

    to_hash: list[tuple[str, Path, str, int]] = []
    root_entries: dict[str, os.DirEntry[str]] = {}
    try:
        with os.scandir(folder) as it:
            for item in it:
                root_entries[item.name] = item
    except OSError as exc:
        info["integrity_errors"].append(f"Unreadable job folder {unit_id}/: {exc}")

    for rel, expected_sha, limit in expected_root_inputs:
        entry = root_entries.get(rel)
        if entry is None:
            info["integrity_errors"].append(f"Missing input file: {rel}")
            continue
        to_hash.append((rel, Path(entry.path), expected_sha, limit))

    pack_dirs_cache: dict[str, dict[str, os.DirEntry[str]] | None] = {}
    for spec in packs:
        rel = spec["input_path"]
        parent_rel, _, fname = rel.rpartition("/")
        if parent_rel not in pack_dirs_cache:
            try:
                pdir = safe_path(folder, parent_rel) if parent_rel else folder
                if not pdir.is_dir():
                    pack_dirs_cache[parent_rel] = None
                else:
                    with os.scandir(pdir) as it:
                        pack_dirs_cache[parent_rel] = {item.name: item for item in it}
            except (OSError, ValueError):
                pack_dirs_cache[parent_rel] = None
        dir_map = pack_dirs_cache[parent_rel]
        entry = dir_map.get(fname) if dir_map is not None else None
        if entry is None:
            info["integrity_errors"].append(f"Missing input file: {rel}")
            continue
        to_hash.append((rel, Path(entry.path), spec["packet_sha256"], MAX_RESPONSE))

    def _verify_one(item: tuple[str, Path, str, int]) -> str | None:
        rel, ipath, expected_sha, limit = item
        try:
            if _sha256_file_readonly(ipath, limit, deep=deep) != expected_sha:
                return f"Modified input file: {rel}"
        except (OSError, ValueError) as exc:
            return f"Unreadable input {rel}: {exc}"
        return None

    if len(to_hash) >= _HASH_PARALLEL_THRESHOLD:
        with ThreadPoolExecutor(max_workers=_HASH_WORKERS) as pool:
            for err in pool.map(_verify_one, to_hash):
                if err is not None:
                    info["integrity_errors"].append(err)
                    if len(info["integrity_errors"]) >= _MAX_LISTED_ERRORS:
                        break
    else:
        for item in to_hash:
            err = _verify_one(item)
            if err is not None:
                info["integrity_errors"].append(err)
                if len(info["integrity_errors"]) >= _MAX_LISTED_ERRORS:
                    break

    # 5. Non-mutating .worker.lock probe & activity timestamp.
    info["lock_active"] = _probe_lock_readonly(folder)
    last_mtime = _latest_activity_mtime(folder)
    if last_mtime is not None:
        info["last_checkpoint_mtime"] = datetime.fromtimestamp(last_mtime, UTC).isoformat(
            timespec="seconds"
        )
        info["last_activity_age_seconds"] = max(0, int(now_epoch - last_mtime))

    # 6. Hybrid .collected_packs.json validation.
    collected_elsewhere: set[str] = set()
    if is_hybrid_batch:
        collected_elsewhere, c_err = _inspect_collected_file(folder, valid_pack_ids=set(spec_by_pid))
        if c_err:
            info["integrity_errors"].append(c_err)
        info["collected_elsewhere"] = collected_elsewhere
        if info["received"] < len(packs):
            missing_sync = [
                spec["workpack_id"]
                for spec in packs
                if spec["workpack_id"] in receipts and spec["workpack_id"] not in collected_elsewhere
            ]
            if missing_sync:
                info["collected_sync_issues"].append(
                    f"{len(missing_sync)} collected pack(s) not yet synced to {unit_id}/{COLLECTED_PACKS_FILE}."
                )
        ghost_sync = [
            pid for pid in sorted(collected_elsewhere) if pid in spec_by_pid and pid not in receipts
        ]
        if ghost_sync:
            info["collected_sync_issues"].append(
                f"{len(ghost_sync)} pack(s) listed in {COLLECTED_PACKS_FILE} without committed DB receipt."
            )

    # 7. Live single-pass results/ scan (tolerating transient mkstemp files mid-atomic-replace).
    expected_map: dict[str, tuple[str, str, str, dict[str, Any]]] = {}
    for spec in packs:
        pid = spec["workpack_id"]
        sid = str(spec.get("segment_id") or unit_id) if is_hybrid_batch else unit_id
        for eid in spec["entry_ids"]:
            expected_map[checkpoint_name_for(pid, eid)] = (pid, sid, eid, spec)

    results_dir = folder / "results"
    found_files: dict[str, os.DirEntry[str]] = {}
    unknown_names: list[str] = []
    if results_dir.is_dir():
        for attempt in range(2):
            found_files = {}
            unknown_names = []
            try:
                with os.scandir(results_dir) as it:
                    for item in it:
                        if item.name in expected_map:
                            found_files[item.name] = item
                        else:
                            unknown_names.append(item.name)
            except OSError as exc:
                info["integrity_errors"].append(f"Unreadable results/: {exc}")
                break
            if not unknown_names:
                break
            if attempt == 0:
                time.sleep(0.1)
        if unknown_names:
            sample = ", ".join(sorted(unknown_names)[:5])
            suffix = f" (+{len(unknown_names) - 5} more)" if len(unknown_names) > 5 else ""
            info["integrity_errors"].append(f"Unknown result file(s): {sample}{suffix}")
    elif results_dir.exists():
        info["integrity_errors"].append("results path exists but is not a directory.")

    answers_by_pack: dict[str, dict[str, Any]] = {}
    clauses_by_pack: dict[str, dict[str, Any]] = {}
    isolated_by_pack = {}
    holds_by_pack: dict[str, dict[str, str]] = {}
    corrupt_by_pack: set[str] = set()

    for name, (pid, sid, eid, spec) in expected_map.items():
        if name not in found_files:
            continue
        cpath = results_dir / name
        ptype = packet_type(spec)
        last_exc: Exception | None = None
        parsed: tuple[str, Any, Any] | None = None
        ckpt_key = os.path.abspath(cpath)
        for attempt in range(2):
            try:
                st = cpath.lstat()
                if _is_reparse_or_symlink(st):
                    raise ValueError(f"Linked path is forbidden: {cpath.name}")
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise ValueError(f"Unsafe file type or link count: {cpath.name}")
                if st.st_size > 512 * 1024:
                    raise ValueError(f"Oversized file: {cpath.name}")
                ckpt_sig = (
                    version,
                    st.st_size,
                    st.st_mtime_ns,
                    st.st_ino,
                    assignment_id,
                    pid,
                    eid,
                    spec["binding_sha256"],
                    spec["packet_sha256"],
                )
                if not deep:
                    with _CHECKPOINT_CACHE_LOCK:
                        hit = _CHECKPOINT_CACHE.get(ckpt_key)
                        if hit is not None and hit[0] == ckpt_sig:
                            parsed = hit[1]
                            last_exc = None
                            break
                with cpath.open("rb") as handle:
                    raw = handle.read(st.st_size + 1)
                if len(raw) > 512 * 1024:
                    raise ValueError(f"Oversized file: {cpath.name}")
                parsed = _validate_checkpoint_light(
                    raw, version=version,
                    assignment_id=assignment_id,
                    workpack_id=pid,
                    spec=spec,
                    entry_id=eid,
                    ptype=ptype,
                )
                with _CHECKPOINT_CACHE_LOCK:
                    if len(_CHECKPOINT_CACHE) >= 65536:
                        _CHECKPOINT_CACHE.clear()
                    _CHECKPOINT_CACHE[ckpt_key] = (ckpt_sig, parsed)
                last_exc = None
                break
            except (OSError, ValueError, TypeError) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.05)
        if parsed is None:
            msg = f"Corrupt checkpoint {pid}/{eid}: {last_exc}"
            corrupt_by_pack.add(pid)
            if len(info["corrupt_checkpoints"]) < _MAX_LISTED_ERRORS:
                info["corrupt_checkpoints"].append(msg)
            st = info["segments"][sid]
            if len(st["corrupt_checkpoints"]) < _MAX_LISTED_ERRORS:
                st["corrupt_checkpoints"].append(msg)
            continue
        kind, val, clauses = parsed
        if kind == "isolated":
            isolated_by_pack.setdefault(pid, {})[eid] = val
        elif kind == "hold":
            holds_by_pack.setdefault(pid, {})[eid] = str(val)
        else:
            answers_by_pack.setdefault(pid, {})[eid] = val
            if clauses is not None:
                clauses_by_pack.setdefault(pid, {})[eid] = clauses

    for spec in packs:
        pid = spec["workpack_id"]
        sid = str(spec.get("segment_id") or unit_id) if is_hybrid_batch else unit_id
        st = info["segments"][sid]
        eids = spec["entry_ids"]
        ptype = packet_type(spec)
        answers = answers_by_pack.get(pid, {})
        clauses_map = clauses_by_pack.get(pid, {})
        p_holds = holds_by_pack.get(pid, {})

        isolated = isolated_by_pack.get(pid, {})
        complete = pid not in corrupt_by_pack and len(answers) + len(isolated) == len(eids) and not p_holds
        if complete:
            field = id_field_for(ptype)
            items = []
            for eid in eids:
                if eid in isolated:
                    continue
                item = {field: eid, "en": answers[eid]}
                if ptype == "skill_effects" and eid in clauses_map:
                    item["clause_en"] = clauses_map[eid]
                items.append(item)
            reply = dict(workpack_id=pid, binding_sha256=spec["binding_sha256"], translations=items)
            if version == 2:
                reply.update(protocol_version=2, isolated=[
                    {field: eid, **isolated[eid]} for eid in eids if eid in isolated])
            info["agent_digests"][pid] = response_digest(reply)
        if pid in receipts:
            continue
        info["isolated"] += len(isolated)
        st["isolated"] += len(isolated)
        # Count saved/held/pending on uncollected packs.
        p_saved = len(answers)
        p_held = len(p_holds)
        p_pend = max(0, len(eids) - p_saved - p_held - len(isolated))
        info["saved"] += p_saved
        info["pending"] += p_pend
        st["saved"] += p_saved
        st["pending"] += p_pend
        for heid in sorted(p_holds):
            ref = f"{pid}/{heid}"
            info["held"].append(ref)
            st["held"].append(ref)

        if complete:
            info["complete_packs"] += 1
            st["complete_packs"] += 1

    age = info["last_activity_age_seconds"]
    info["running"] = bool(
        info["lock_active"]
        or (info["pending"] > 0 and age is not None and age <= ACTIVE_MTIME_SECONDS)
    )
    return info


def _peek_return_envelope(raw: bytes) -> dict[str, Any] | None:
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            envelopes = [
                info
                for info in archive.infolist()[:MAX_MEMBERS]
                if info.filename.casefold() == "return.json"
            ]
            if len(envelopes) != 1:
                return None
            env = _loads_strict(zip_bundle.read_member(archive, envelopes[0], 32768))
            return env if isinstance(env, dict) else None
    except (BadZipFile, OSError, RuntimeError, ValueError, KeyError, NotImplementedError):
        return None


def _inspect_inbox_readonly(
    cfg: MimiConfig,
    directory: Path,
    run: dict[str, Any],
) -> dict[str, Any]:
    """Lazily validate inbox/ ZIP archives without aborting on the first broken archive."""
    run_id = str(run["run_id"])
    base = manifest.root(cfg)
    inbox = safe_path(base, "inbox")
    worker_recs = {w["worker_id"]: w for w in run["workers"]}
    loaded_workers: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    out: dict[str, Any] = {
        "valid_archives": 0,
        "broken_archives": [],
        "ignored_other_run": 0,
        "diagnostics": [],
        "zip_digests": {},
        "zip_ready_by_worker": {},
        "worker_errors": {},
        "worker_delivery": {},
    }
    budget = zip_bundle.MAX_INBOX_BYTES
    expanded_budget = zip_bundle.MAX_INBOX_BYTES

    def _ensure_worker_loaded(wid: str) -> None:
        if wid in loaded_workers or wid not in worker_recs:
            return
        _, job, packets = manifest.frozen_worker(directory, worker_recs[wid])
        loaded_workers[wid] = (job, packets)

    for folder in (inbox, safe_path(inbox, run_id)):
        if not folder.is_dir():
            continue
        is_run_subdir = folder != inbox
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() != ".zip":
                continue
            try:
                size = path.lstat().st_size
                budget -= size
                if budget < 0:
                    out["diagnostics"].append("Inbox scan byte budget exhausted.")
                    return out
                raw = _read_bytes_readonly(path, MAX_TOTAL + 1024 * 1024)
            except (OSError, ValueError) as exc:
                msg = f"{path.name}: {exc}"
                if is_run_subdir:
                    out["broken_archives"].append(msg)
                else:
                    out["diagnostics"].append(msg)
                continue

            env = _peek_return_envelope(raw)
            env_run = env.get("run_id") if isinstance(env, dict) else None
            env_worker = env.get("worker_id") if isinstance(env, dict) else None

            if isinstance(env_run, str) and env_run != run_id:
                out["ignored_other_run"] += 1
                continue

            if env_run == run_id and isinstance(env_worker, str) and env_worker in worker_recs:
                try:
                    _ensure_worker_loaded(env_worker)
                except (OSError, ValueError) as exc:
                    msg = f"{path.name}: failed loading frozen worker {env_worker}: {exc}"
                    out["broken_archives"].append(msg)
                    out["worker_errors"].setdefault(env_worker, []).append(msg)
                    continue
            elif env is None and not is_run_subdir:
                out["diagnostics"].append(f"{path.name}: unidentifiable return, kept in inbox.")
                continue

            try:
                inspected = zip_bundle.inspect_archive(raw, run_id, loaded_workers)
            except (BadZipFile, RuntimeError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
                msg = f"{path.name}: {exc}"
                if is_run_subdir or env_run == run_id:
                    out["broken_archives"].append(msg)
                    if isinstance(env_worker, str) and env_worker in worker_recs:
                        out["worker_errors"].setdefault(env_worker, []).append(msg)
                else:
                    out["diagnostics"].append(f"{path.name}: unidentifiable return, kept in inbox.")
                continue

            if inspected is None:
                out["ignored_other_run"] += 1
                continue

            wid, replies = inspected
            expanded_budget -= sum(len(data) for data, _ in replies.values())
            if expanded_budget < 0:
                out["diagnostics"].append("Expanded inbox scan byte budget exhausted.")
                return out
            out["valid_archives"] += 1
            ready_set = out["zip_ready_by_worker"].setdefault(wid, set())
            for pid, (_data, reply) in replies.items():
                ready_set.add(pid)
                out["zip_digests"].setdefault(pid, []).append(response_digest(reply))
            out["worker_delivery"][wid] = "ZIP ready in inbox"

    return out


def _build_idle_report(elapsed_ms: int, *, deep: bool = False) -> dict[str, Any]:
    return {
        "schema_version": HEALTH_SCHEMA_VERSION,
        "deep": bool(deep),
        "cache_mode": "verified" if deep else "cached",
        "active": False,
        "run_id": None,
        "mode": None,
        "profile": None,
        "status": "IDLE",
        "lanes": [],
        "checked_at": _utc_now_iso(),
        "elapsed_ms": elapsed_ms,
        "github_checked": False,
        "github_error": None,
        "overall": "idle",
        "summary": {"healthy": 0, "running": 0, "attention": 0, "error": 0, "collected": 0},
        "packs": {"received": 0, "total": 0},
        "review": {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0},
        "db": {
            "ok": True,
            "snapshot_drift": False,
            "drifted_packs": [],
            "skill_drift_groups": [],
        },
        "inbox": {
            "valid_archives": 0,
            "broken_archives": [],
            "ignored_other_run": 0,
            "diagnostics": [],
        },
        "global_issues": [],
        "batches": {},
        "workers": {},
    }


def _classify_health(
    *,
    pack_count: int,
    received: int,
    error_issues: list[str],
    attention_issues: list[str],
    running: bool,
) -> tuple[str, list[str]]:
    issues = [*error_issues, *attention_issues]
    if error_issues:
        return "error", issues
    if pack_count > 0 and received == pack_count:
        return "collected", issues
    if attention_issues:
        return "attention", issues
    if running:
        return "running", issues
    return "healthy", issues


def inspect_dispatch_health_with_context(
    cfg: MimiConfig,
    *,
    check_github: bool = False,
    deep: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Inspect current (or latest) dispatch health strictly read-only, returning (report, context)."""
    t0 = time.perf_counter()

    try:
        pointer = manifest.get_pointer(cfg)
    except (OSError, ValueError) as exc:
        rep = _build_idle_report(int((time.perf_counter() - t0) * 1000), deep=deep)
        rep["overall"] = "error"
        rep["global_issues"] = [f"Unreadable dispatch pointer: {exc}"]
        return rep, None

    if not pointer.get("run_id"):
        rep = _build_idle_report(int((time.perf_counter() - t0) * 1000), deep=deep)
        rep["open_isolations"] = 0
        if getattr(cfg, "workspace_db_path", None) and cfg.workspace_db_path.is_file():
            from .isolation import open_isolations

            try:
                with open_workspace_readonly(cfg.workspace_db_path) as db:
                    rep["open_isolations"] = open_isolations(db)
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                rep["db"]["ok"] = False
                rep["overall"] = "error"
                rep["global_issues"] = [f"Unreadable isolation ledger: {exc}"]
        rep["review"].update(isolated=0, open_isolations=rep["open_isolations"])
        return rep, None

    try:
        directory, run, manifest_sha, state = _load_run_cached(cfg, pointer, deep=deep)
    except (OSError, ValueError, KeyError) as exc:
        rep = _build_idle_report(int((time.perf_counter() - t0) * 1000), deep=deep)
        rep["run_id"] = str(pointer.get("run_id"))
        rep["overall"] = "error"
        rep["global_issues"] = [f"Frozen dispatch manifest or state unreadable: {exc}"]
        return rep, None

    run_id = str(run["run_id"])
    mode = str(run["mode"])
    is_hybrid = mode == "hybrid"
    is_active = bool(pointer.get("active")) and state.get("status") != "CLOSED"
    pub_lanes = list(state.get("published_lanes") or run.get("lanes") or (mode,))
    has_agent = mode == "agent" or (is_hybrid and "agent" in pub_lanes)
    has_zip = mode == "zip" or (is_hybrid and "zip" in pub_lanes)
    has_github = (mode == "github" or (is_hybrid and "github" in pub_lanes)) and github.is_published(state)
    is_published = bool(state.get("published")) and state.get("status") != "CLOSED"

    global_issues: list[str] = []
    db_info = _inspect_db_readonly_cached(
        cfg, run, manifest_sha, state, is_active=is_active, deep=deep,
    )
    global_issues.extend(db_info["global_issues"])
    receipts: dict[str, dict[str, Any]] = db_info["receipts"]

    # Inspect Agent folders (single-folder bXX for Hybrid, wXX for Agent mode).
    agent_units: dict[str, dict[str, Any]] = {}
    agent_seg_view: dict[str, dict[str, Any]] = {}
    agent_digests: dict[str, list[tuple[str, str]]] = {}
    if has_agent and is_published:
        try:
            jobs_root = manifest.agent_jobs_run_dir(cfg, directory, run)
        except ValueError as exc:
            global_issues.append(f"Invalid agent_jobs_dir: {exc}")
            jobs_root = None
        if jobs_root is not None:
            now_epoch = time.time()
            source_units = list(run.get("batches") or ()) if is_hybrid else list(run["workers"])
            if len(source_units) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(source_units))) as pool:
                    inspected_units = list(
                        pool.map(
                            lambda urec: _inspect_agent_unit(
                                directory,
                                jobs_root,
                                urec,
                                is_hybrid_batch=is_hybrid,
                                receipts=receipts,
                                now_epoch=now_epoch,
                                deep=deep,
                            ),
                            source_units,
                        )
                    )
            else:
                inspected_units = [
                    _inspect_agent_unit(
                        directory,
                        jobs_root,
                        urec,
                        is_hybrid_batch=is_hybrid,
                        receipts=receipts,
                        now_epoch=now_epoch,
                        deep=deep,
                    )
                    for urec in source_units
                ]
            for uinfo in inspected_units:
                uid = uinfo["id"]
                agent_units[uid] = uinfo
                for pid, dig in uinfo["agent_digests"].items():
                    agent_digests.setdefault(pid, []).append(("agent", dig))
                if is_hybrid:
                    for sid, st in uinfo["segments"].items():
                        agent_seg_view[sid] = {
                            **st,
                            "batch_id": uid,
                            "running": uinfo["running"],
                            "lock_active": uinfo["lock_active"],
                            "last_checkpoint_mtime": uinfo["last_checkpoint_mtime"],
                            "last_activity_age_seconds": uinfo["last_activity_age_seconds"],
                            "missing_folder": uinfo["missing_folder"],
                        }

    # Inspect inbox/ ZIP returns lazily.
    inbox_info: dict[str, Any] = {
        "valid_archives": 0,
        "broken_archives": [],
        "ignored_other_run": 0,
        "diagnostics": [],
        "zip_digests": {},
        "zip_ready_by_worker": {},
        "worker_errors": {},
        "worker_delivery": {},
    }
    if has_zip and is_published:
        try:
            inbox_info = _inspect_inbox_readonly(cfg, directory, run)
        except (OSError, ValueError) as exc:
            inbox_info["diagnostics"].append(f"Inbox inspection error: {exc}")
        if inbox_info["broken_archives"]:
            global_issues.append(
                f"{len(inbox_info['broken_archives'])} broken/invalid ZIP archive(s) in inbox."
            )

    # Optional GitHub PR check (zero network calls unless check_github=True).
    github_error: str | None = None
    gh_status: dict[str, dict[str, Any]] = {}
    gh_digests: dict[str, list[str]] = {}
    if check_github and has_github and is_published:
        try:
            workers_assign = [manifest.frozen_worker_header(directory, w) for w in run["workers"]]
            g_cands, gh_status = github.Board(cfg.ops.credential_name).observe(
                run, state, workers_assign, status_only=True,
            )
            for pid, items in g_cands.items():
                for _raw, reply, _prov in items:
                    gh_digests.setdefault(pid, []).append(response_digest(reply))
        except (OSError, ValueError) as exc:
            github_error = str(exc)

    # Cross-lane digest conflict detection (including against committed DB receipts).
    pack_conflicts: dict[str, list[str]] = {}
    for worker in run["workers"]:
        for spec in worker["packs"]:
            pid = spec["workpack_id"]
            by_lane: list[tuple[str, str]] = []
            for lane, dig in agent_digests.get(pid, ()):
                by_lane.append((lane, dig))
            for dig in inbox_info["zip_digests"].get(pid, ()):
                by_lane.append(("zip", dig))
            for dig in gh_digests.get(pid, ()):
                by_lane.append(("github", dig))
            if not by_lane:
                continue
            unique_digs = {dig for _lane, dig in by_lane}
            if pid in receipts:
                expected_dig = receipts[pid].get("canonical_sha256")
                bad_lanes = sorted({ln for ln, dig in by_lane if dig != expected_dig})
                if bad_lanes:
                    pack_conflicts.setdefault(pid, []).append(
                        f"Conflict on {pid}: {', '.join(bad_lanes)} disagrees with committed receipt."
                    )
            elif len(unique_digs) > 1:
                lanes_present = sorted({ln for ln, _dig in by_lane})
                pack_conflicts.setdefault(pid, []).append(
                    f"Cross-lane conflict on {pid}: {', '.join(lanes_present)} disagree."
                )

    # Build worker / segment health entries.
    workers_out: dict[str, dict[str, Any]] = {}
    for worker in run["workers"]:
        wid = str(worker["worker_id"])
        packs = list(worker["packs"])
        pids = [spec["workpack_id"] for spec in packs]
        received_n = sum(1 for pid in pids if pid in receipts)
        via_lanes = sorted(
            {
                str(receipts[pid].get("mode") or "")
                for pid in pids
                if pid in receipts and receipts[pid].get("mode")
            }
        )
        collected_via = ", ".join(via_lanes)
        bid = str(worker.get("batch_id")) if is_hybrid and worker.get("batch_id") else None
        entries_n = sum(len(spec["entry_ids"]) for spec in packs)

        err_issues: list[str] = []
        attn_issues: list[str] = []
        for pid in pids:
            if pid in db_info["receipt_errors"]:
                err_issues.append(f"{pid}: {db_info['receipt_errors'][pid]}")
            if pid in db_info["pack_drift_reasons"]:
                err_issues.append(f"DB drift ({pid}): {db_info['pack_drift_reasons'][pid]}")
            if pid in db_info["pack_skill_drift"]:
                err_issues.append(
                    f"Skill drift ({pid}): {', '.join(db_info['pack_skill_drift'][pid][:4])}"
                )
            err_issues.extend(pack_conflicts.get(pid, ()))
        for msg in inbox_info["worker_errors"].get(wid, ()):
            err_issues.append(msg)

        w_flags = db_info["worker_flags"].get(wid, {})
        if w_flags.get("hard"):
            attn_issues.append(f"{w_flags['hard']} failed checks. [1] Resume translation.")
        if w_flags.get("soft"):
            attn_issues.append(f"{w_flags['soft']} soft warnings. English exists. [2] Recheck, then [R] review.")

        running = False
        active_in_agent = False
        saved = isolated = 0
        pending = max(
            0,
            entries_n - sum(len(p["entry_ids"]) for p in packs if p["workpack_id"] in receipts),
        )
        held: list[str] = []
        complete_packs = 0
        lock_active = False
        age_s: int | None = None
        last_mtime_iso: str | None = None

        if is_hybrid and wid in agent_seg_view:
            st = agent_seg_view[wid]
            saved = int(st["saved"])
            isolated = int(st.get("isolated", 0))
            pending = int(st["pending"])
            held = list(st["held"])
            complete_packs = int(st["complete_packs"])
            running = bool(st["running"])
            lock_active = bool(st["lock_active"])
            age_s = st["last_activity_age_seconds"]
            last_mtime_iso = st["last_checkpoint_mtime"]
            active_in_agent = running and received_n < len(packs)
            if st["missing_folder"]:
                err_issues.append(f"Agent batch folder {bid}/ is missing on disk.")
            err_issues.extend(st["corrupt_checkpoints"])
        elif not is_hybrid and wid in agent_units:
            u = agent_units[wid]
            saved = int(u["saved"])
            isolated = int(u.get("isolated", 0))
            pending = int(u["pending"])
            held = list(u["held"])
            complete_packs = int(u["complete_packs"])
            running = bool(u["running"])
            lock_active = bool(u["lock_active"])
            age_s = u["last_activity_age_seconds"]
            last_mtime_iso = u["last_checkpoint_mtime"]
            err_issues.extend(u["hygiene_errors"])
            err_issues.extend(u["integrity_errors"])
            err_issues.extend(u["corrupt_checkpoints"])

        if held:
            attn_issues.append(f"{len(held)} held item(s) require clarification.")

        zip_ready = len(inbox_info["zip_ready_by_worker"].get(wid, ()))
        zip_delivery = inbox_info["worker_delivery"].get(wid)
        if has_zip and received_n < len(packs) and not zip_delivery:
            zip_delivery = "Awaiting ZIP"
        gp = gh_status.get(wid) or {}
        gh_delivery = gp.get("delivery")
        gh_pr = gp.get("pr")

        # Cross-lane overlap detection for uncollected Hybrid segments.
        overlap = False
        if is_hybrid and received_n < len(packs):
            has_agent_activity = (saved + isolated > 0) or active_in_agent
            has_other_delivery = (zip_ready > 0) or bool(
                gh_pr or (gh_delivery and gh_delivery not in ("Awaiting verified delivery", "Awaiting delivery on main"))
            )
            if has_agent_activity and has_other_delivery:
                overlap = True
                other_labels = []
                if zip_ready > 0:
                    other_labels.append("ZIP")
                if gh_pr or (
                    gh_delivery and gh_delivery not in ("Awaiting verified delivery", "Awaiting delivery on main")
                ):
                    other_labels.append("GitHub")
                attn_issues.append(
                    f"Overlap: active/progress in {bid} Agent and also present in {'/'.join(other_labels)}."
                )
            elif len(
                [
                    ln
                    for ln in (
                        "agent" if any(pid in agent_digests for pid in pids) else None,
                        "zip" if zip_ready > 0 else None,
                        "github" if any(pid in gh_digests for pid in pids) else None,
                    )
                    if ln
                ]
            ) >= 2 and not any(pid in pack_conflicts for pid in pids):
                overlap = True
                attn_issues.append("Duplicate identical delivery available across multiple lanes.")

        health, issues = _classify_health(
            pack_count=len(packs),
            received=received_n,
            error_issues=err_issues,
            attention_issues=attn_issues,
            running=running,
        )

        # Build human-readable status line.
        if received_n == len(packs) and packs:
            status_text = f"Collected (via {collected_via})" if collected_via else "Collected"
        elif is_hybrid:
            parts: list[str] = []
            if wid in agent_seg_view:
                parts.append(f"Agent: {saved}/{entries_n} saved · {isolated} isolated · {len(held)} held · {pending} pending")
            if has_zip and zip_delivery:
                parts.append(f"ZIP: {zip_delivery}")
            if gh_delivery:
                parts.append(f"GitHub: {gh_delivery}")
            if lock_active:
                parts.append("Lock active")
            elif running and age_s is not None:
                parts.append(f"Running (last activity {_format_age(age_s)})")
            status_text = " · ".join(parts) if parts else str(state.get("status") or "PUBLISHED")
        elif mode == "agent" and wid in agent_units:
            status_text = (
                f"{saved}/{entries_n} saved · {isolated} isolated · {len(held)} held · {pending} unprocessed · "
                f"{complete_packs}/{len(packs)} packs complete"
            )
            if lock_active:
                status_text += " · Running (lock active)"
            elif running and age_s is not None:
                status_text += f" · Running (last activity {_format_age(age_s)})"
            elif not pending:
                status_text += " · Needs clarification" if held else " · Ready for collection"
        elif mode == "zip":
            status_text = zip_delivery or "Awaiting ZIP"
        else:
            status_text = gh_delivery or str(state.get("status") or "PUBLISHED")

        workers_out[wid] = {
            "id": wid,
            "batch_id": bid,
            "health": health,
            "status": status_text,
            "running": running,
            "lock_active": lock_active,
            "last_checkpoint_mtime": last_mtime_iso,
            "last_activity_age_seconds": age_s,
            "active_in_agent": active_in_agent,
            "overlap": overlap,
            "collected_via": collected_via,
            "saved": saved, "isolated": isolated,
            "pending": pending,
            "held": held,
            "complete_packs": max(complete_packs, zip_ready, int(gp.get("complete_packs") or 0)),
            "received": received_n,
            "pack_count": len(packs),
            "pr": gh_pr,
            "issues": issues,
        }

    # Build parent batch health entries for Hybrid mode.
    batches_out: dict[str, dict[str, Any]] = {}
    if is_hybrid:
        for batch in run.get("batches") or ():
            bid = str(batch["batch_id"])
            b_packs = list(batch["packs"])
            b_pids = [spec["workpack_id"] for spec in b_packs]
            b_rec = sum(1 for pid in b_pids if pid in receipts)
            b_wids = list(batch["worker_ids"])
            b_unit = agent_units.get(bid)

            b_err: list[str] = []
            b_attn: list[str] = []
            b_drift = [pid for pid in b_pids if pid in db_info["pack_drift_reasons"]]
            b_skill_drift = [pid for pid in b_pids if pid in db_info["pack_skill_drift"]]

            hygiene_errors: list[str] = []
            integrity_errors: list[str] = []
            saved = isolated = 0
            pending = 0
            held: list[str] = []
            complete_packs = 0
            running = False
            lock_active = False
            age_s = None
            last_mtime_iso = None

            if b_unit is not None:
                hygiene_errors = list(b_unit["hygiene_errors"])
                integrity_errors = list(b_unit["integrity_errors"])
                b_err.extend(hygiene_errors)
                b_err.extend(integrity_errors)
                b_err.extend(b_unit["corrupt_checkpoints"])
                b_attn.extend(b_unit["collected_sync_issues"])
                saved = int(b_unit["saved"])
                isolated = int(b_unit.get("isolated", 0))
                pending = int(b_unit["pending"])
                held = list(b_unit["held"])
                complete_packs = int(b_unit["complete_packs"])
                running = bool(b_unit["running"])
                lock_active = bool(b_unit["lock_active"])
                age_s = b_unit["last_activity_age_seconds"]
                last_mtime_iso = b_unit["last_checkpoint_mtime"]

            for pid in b_pids:
                if pid in db_info["receipt_errors"]:
                    b_err.append(f"{pid}: {db_info['receipt_errors'][pid]}")
                if pid in db_info["pack_drift_reasons"]:
                    b_err.append(f"DB drift ({pid}): {db_info['pack_drift_reasons'][pid]}")
                if pid in db_info["pack_skill_drift"]:
                    b_err.append(
                        f"Skill drift ({pid}): {', '.join(db_info['pack_skill_drift'][pid][:4])}"
                    )
                b_err.extend(pack_conflicts.get(pid, ()))

            # Surface child segment errors/overlaps on the parent card without duplicating batch errors.
            child_overlap = any(workers_out[sw]["overlap"] for sw in b_wids if sw in workers_out)
            child_zip_errs = [
                msg for sw in b_wids for msg in inbox_info["worker_errors"].get(sw, ())
            ]
            b_err.extend(child_zip_errs)
            if held:
                b_attn.append(f"{len(held)} held item(s) require clarification.")
            if child_overlap:
                b_attn.append("One or more segments have cross-lane overlap.")

            # Include child flag notices.
            hard_n = sum(db_info["worker_flags"].get(sw, {}).get("hard", 0) for sw in b_wids)
            soft_n = sum(db_info["worker_flags"].get(sw, {}).get("soft", 0) for sw in b_wids)
            if hard_n:
                b_attn.append(f"{hard_n} failed checks. [1] Resume translation.")
            if soft_n:
                b_attn.append(f"{soft_n} soft warnings. English exists. [2] Recheck, then [R] review.")

            b_health, b_issues = _classify_health(
                pack_count=len(b_packs),
                received=b_rec,
                error_issues=b_err,
                attention_issues=b_attn,
                running=running,
            )
            b_entries = sum(len(spec["entry_ids"]) for spec in b_packs)
            if b_rec == len(b_packs) and b_packs:
                b_status = "Collected"
            elif b_unit is not None:
                b_status = (
                    f"{saved}/{b_entries} saved · {isolated} isolated · {len(held)} held · {pending} pending · "
                    f"{complete_packs}/{len(b_packs)} packs complete · {b_rec}/{len(b_packs)} collected"
                )
                if lock_active:
                    b_status += " · Running (lock active)"
                elif running and age_s is not None:
                    b_status += f" · Running (last activity {_format_age(age_s)})"
            else:
                b_status = f"{b_rec}/{len(b_packs)} packs collected"

            gh_complete = sum(
                int((gh_status.get(sw) or {}).get("complete_packs") or 0) for sw in b_wids
            )
            if gh_complete > 0 and b_rec < len(b_packs):
                b_status += f" · GitHub: {gh_complete}/{len(b_packs)} packs on main"

            batches_out[bid] = {
                "id": bid,
                "worker_ids": b_wids,
                "health": b_health,
                "status": b_status,
                "running": running,
                "lock_active": lock_active,
                "last_checkpoint_mtime": last_mtime_iso,
                "last_activity_age_seconds": age_s,
                "saved": saved, "isolated": isolated,
                "pending": pending,
                "held": held,
                "complete_packs": complete_packs,
                "received": b_rec,
                "pack_count": len(b_packs),
                "hygiene_errors": hygiene_errors,
                "integrity_errors": integrity_errors,
                "db_drift_packs": b_drift + [p for p in b_skill_drift if p not in b_drift],
                "overlap": child_overlap,
                "issues": b_issues,
            }

    # Summary counts (parent batches in Hybrid, workers otherwise — matches dashboard.py).
    summary = {"healthy": 0, "running": 0, "attention": 0, "error": 0, "collected": 0}
    summary_source = batches_out.values() if is_hybrid and batches_out else workers_out.values()
    for item in summary_source:
        summary[item["health"]] += 1

    total_packs = sum(len(w["packs"]) for w in run["workers"])
    if global_issues or summary["error"] > 0:
        overall = "error"
    elif (
        total_packs > 0
        and len(receipts) == total_packs
        and summary["attention"] == 0
        and summary["running"] == 0
    ):
        overall = "collected"
    elif summary["running"] > 0:
        overall = "running"
    elif summary["attention"] > 0 or github_error or inbox_info["diagnostics"]:
        overall = "attention"
    else:
        overall = "healthy"

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    report = {
        "schema_version": HEALTH_SCHEMA_VERSION,
        "deep": bool(deep),
        "cache_mode": "verified" if deep else "cached",
        "active": is_active,
        "run_id": run_id,
        "mode": mode,
        "profile": run.get("profile"),
        "status": state.get("status"),
        "lanes": pub_lanes,
        "checked_at": _utc_now_iso(),
        "elapsed_ms": elapsed_ms,
        "github_checked": bool(check_github and has_github and is_published),
        "github_error": github_error,
        "overall": overall,
        "summary": summary,
        "packs": {"received": len(receipts), "total": total_packs},
        "review": db_info["review"],
        "open_isolations": db_info.get("open_isolations", 0),
        "db": {
            "ok": bool(db_info["ok"]),
            "snapshot_drift": bool(db_info["snapshot_drift"]),
            "drifted_packs": db_info["drifted_packs"],
            "skill_drift_groups": db_info["skill_drift_groups"],
        },
        "inbox": {
            "valid_archives": inbox_info["valid_archives"],
            "broken_archives": inbox_info["broken_archives"],
            "ignored_other_run": inbox_info["ignored_other_run"],
            "diagnostics": inbox_info["diagnostics"],
        },
        "global_issues": global_issues,
        "batches": batches_out,
        "workers": workers_out,
    }
    ctx = {
        "directory": directory,
        "run": run,
        "state": state,
        "receipts": receipts,
    }
    return report, ctx


def inspect_dispatch_health(
    cfg: MimiConfig,
    *,
    check_github: bool = False,
    deep: bool = False,
) -> dict[str, Any]:
    """Inspect current (or latest) dispatch health strictly read-only."""
    report, _ctx = inspect_dispatch_health_with_context(cfg, check_github=check_github, deep=deep)
    return report


class _LoopbackHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        cfg: MimiConfig,
        token: str,
    ) -> None:
        self.cfg = cfg
        self.token = token
        self.inspect_lock = threading.Lock()
        self.last_report: dict[str, Any] | None = None
        super().__init__(address, handler_cls)
        self.bound_port = int(self.server_address[1])


class _HealthRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server: _LoopbackHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        send_body: bool = True,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Connection", "close")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._send_bytes(
            status,
            encode(payload),
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _validate_host_and_peer(self) -> bool:
        if self.client_address[0] != "127.0.0.1":
            self._send_json(403, {"error": "forbidden_peer"})
            return False
        hosts = self.headers.get_all("Host") or []
        expected_host = f"127.0.0.1:{self.server.bound_port}"
        if len(hosts) != 1 or hosts[0] != expected_host:
            self._send_json(403, {"error": "forbidden_host"})
            return False
        return True

    def _reject_method(self, *, send_body: bool = True) -> None:
        if not self._validate_host_and_peer():
            return
        body = encode({"error": "method_not_allowed"})
        self._send_bytes(
            405,
            body,
            "application/json; charset=utf-8",
            extra_headers={"Allow": "GET"},
            send_body=send_body,
        )

    def do_POST(self) -> None:
        self._reject_method()

    def do_PUT(self) -> None:
        self._reject_method()

    def do_DELETE(self) -> None:
        self._reject_method()

    def do_PATCH(self) -> None:
        self._reject_method()

    def do_OPTIONS(self) -> None:
        self._reject_method()

    def do_HEAD(self) -> None:
        self._reject_method(send_body=False)

    def do_GET(self) -> None:
        if not self._validate_host_and_peer():
            return
        parsed = urlsplit(self.path)
        path = parsed.path

        if path in ("/", "/index.html", "/worker_dashboard.html"):
            from . import dashboard

            live_cfg = {
                "live": True,
                "apiUrl": "/api/health",
                "token": self.server.token,
            }
            with self.server.inspect_lock:
                raw_html = dashboard.render_live_html(self.server.cfg, live_config=live_cfg)
            self._send_bytes(
                200,
                raw_html,
                "text/html; charset=utf-8",
                extra_headers={"Content-Security-Policy": _CSP_HEADER},
            )
            return

        if path == "/api/health":
            sfs = self.headers.get_all("Sec-Fetch-Site")
            if sfs and (len(sfs) != 1 or sfs[0] != "same-origin"):
                self._send_json(403, {"error": "forbidden_fetch_site"})
                return
            tokens = self.headers.get_all("X-Mimi-Token") or []
            if len(tokens) != 1 or not secrets.compare_digest(tokens[0], self.server.token):
                self._send_json(401, {"error": "unauthorized"})
                return
            qs = parse_qs(parsed.query)
            gh_vals = qs.get("github") or []
            check_github = any(v.lower() in ("1", "true", "yes") for v in gh_vals)
            deep_vals = qs.get("deep") or []
            deep = any(v.lower() in ("1", "true", "yes") for v in deep_vals)
            acquired = self.server.inspect_lock.acquire(timeout=2.0)
            if not acquired:
                cached_report = self.server.last_report
                if not deep and not check_github and cached_report is not None:
                    self._send_json(200, {**cached_report, "refresh_in_progress": True, "cached": True})
                    return
                self._send_json(503, {"error": "busy", "refresh_in_progress": True})
                return
            try:
                report = inspect_dispatch_health(self.server.cfg, check_github=check_github, deep=deep)
                if not check_github:
                    self.server.last_report = report
            finally:
                self.server.inspect_lock.release()
            self._send_json(200, report)
            return

        self._send_json(404, {"error": "not_found"})


class DashboardHealthServer:
    """Stdlib-only read-only loopback server powering live dashboard health checks."""

    def __init__(self, cfg: MimiConfig, *, port: int = 0) -> None:
        if not (0 <= int(port) <= 65535):
            raise ValueError(f"Port must be in 0..65535, got {port!r}")
        self._cfg = cfg
        self._requested_port = int(port)
        self._token = secrets.token_urlsafe(32)
        self._httpd: _LoopbackHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._lock = threading.Lock()

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self._requested_port
        return self._httpd.bound_port

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    @property
    def token(self) -> str:
        return self._token

    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._started and self._thread is not None and self._thread.is_alive())

    def start(self) -> str:
        with self._lock:
            if self._started:
                return self.url
            httpd = _LoopbackHTTPServer(
                ("127.0.0.1", self._requested_port),
                _HealthRequestHandler,
                cfg=self._cfg,
                token=self._token,
            )
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.25},
                name="mimi-health-server",
                daemon=True,
            )
            self._httpd = httpd
            self._thread = thread
            self._started = True
            thread.start()
            return self.url

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            started = self._started
            self._httpd = None
            self._thread = None
            self._started = False
        if httpd is not None:
            if started and thread is not None and thread.is_alive():
                try:
                    httpd.shutdown()
                except OSError:
                    pass
            try:
                httpd.server_close()
            except OSError:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def __enter__(self) -> DashboardHealthServer:
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()
