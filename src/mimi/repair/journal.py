"""Two-image recovery. A committed SQLite journal and its outputs form one undo unit."""
from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager

from mimi.db.store import utc_now_iso
from mimi.xuat.archiver import _atomic_write_json, _durable_write_bytes, _fsync_dir

from .corpus import files, safe_path
from .sources import canonical, digest, sha

SKILL = "@skill-state"
TABLES = {"translations": "entry_id", "repair_outputs": "jp", "managed_files": "rel_path"}


def schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS repair_outputs(
        jp TEXT PRIMARY KEY, en TEXT NOT NULL, origin TEXT NOT NULL, evidence TEXT NOT NULL,
        last_run_id TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS repair_journal(
        run_id TEXT PRIMARY KEY REFERENCES archive_runs(run_id), plan_id TEXT NOT NULL,
        payload TEXT NOT NULL)""")


def image(conn, table, key):
    row = conn.execute(f"SELECT * FROM {table} WHERE {TABLES[table]}=?", (key,)).fetchone()
    return dict(row) if row else None


def file_hash(path):
    return sha(path.read_bytes()) if path.exists() else None


@contextmanager
def deny_writes(path):
    """Refuse a busy destination. Allow the directory entry to be atomically replaced."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = kernel.CreateFileW
        open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        open_file.restype = wintypes.HANDLE
        handle = open_file(str(path), 0x80000000, 1 | 4, None, 3, 0, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    else:
        import fcntl
        with path.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def replace(path, expected, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(".mimi-" + uuid.uuid4().hex)
    try:
        if data is not None:
            with stage.open("xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        if expected is None:
            if data is None:
                raise ValueError("Invalid empty repair")
            os.link(stage, path)
        else:
            with deny_writes(path):
                if file_hash(path) != expected:
                    raise ValueError(f"Concurrent edit: {path}")
                if data is None:
                    path.unlink()
                else:
                    os.replace(stage, path)
        _fsync_dir(path.parent)
        if file_hash(path) != (sha(data) if data is not None else None):
            raise ValueError(f"Post-write mismatch: {path}")
    finally:
        stage.unlink(missing_ok=True)


def destination(text, skill, rel):
    if rel == SKILL:
        if skill is None or skill.resolve().is_relative_to(text.resolve()):
            raise ValueError("Skill state path required for this repair")
        return safe_path(skill.parent, skill.name)
    if not rel.startswith("0_MasterDB/") or not rel.lower().endswith(".txt"):
        raise ValueError("Unexpected repair target")
    return safe_path(text, rel)


def prepare(cfg, rid, payload, outputs, old_hashes, skill):
    run = safe_path(cfg.archive_dir, rid)
    if run.resolve().is_relative_to(cfg.priconne_tl_root.resolve()):
        raise ValueError("Archive cannot be inside the TL repository")
    run.mkdir(parents=True)
    updates, created = [], []
    for rel, data in outputs.items():
        old = old_hashes.get(rel)
        record = dict(rel_path=rel, prev_sha256=old, post_sha256=sha(data))
        if old is not None:
            path = destination(cfg.tl_text_dir, skill, rel)
            raw = path.read_bytes()
            backup = run / "prev_managed" / rel
            _durable_write_bytes(backup, raw)
            if sha(raw) != old or file_hash(backup) != old:
                raise ValueError(f"Backup mismatch: {rel}")
            updates.append(record)
        else:
            created.append(record)
    payload.update(updated=updates, created=created,
                   skill_path=str(skill.resolve()) if SKILL in outputs else None)
    _durable_write_bytes(run / "repair.json", canonical(payload).encode())
    if digest(json.loads((run / "repair.json").read_bytes())) != digest(payload):
        raise ValueError("Journal backup mismatch")
    manifest = dict(schema_version=2, state="IN_PROGRESS", run_id=rid, created_at=payload["created_at"],
                    tl_root=str(cfg.priconne_tl_root.resolve()), tl_text_dir=str(cfg.tl_text_dir.resolve()),
                    repair_sha=digest(payload), updated_managed_files=updates,
                    created_managed_files=created, removed_managed_files=[], recreated_managed_files=[],
                    archived_files=[], archived_empty_files=[])
    _atomic_write_json(run / "manifest.json", manifest)
    return run, manifest


def _check_db(conn, payload):
    for change in payload["changes"]:
        table, key = change["table"], change["key"]
        if image(conn, table, key) != change["after"]:
            raise ValueError(f"Post-repair database drift: {table} {key}")
        if table == "translations":
            history = conn.execute("SELECT * FROM translation_history WHERE entry_id=? "
                                   "ORDER BY history_id DESC LIMIT 1", (key,)).fetchone()
            entry = conn.execute("SELECT * FROM entries WHERE entry_id=?", (key,)).fetchone()
            if (not history or dict(history) != change["history"] or not entry
                    or digest(dict(entry)) != change["entry"]):
                raise ValueError("Source or history changed after repair")


def _restore_db(conn, payload):
    for change in reversed(payload["changes"]):
        table, key, old = change["table"], change["key"], change["before"]
        pk = TABLES[table]
        if old is None:
            conn.execute(f"DELETE FROM {table} WHERE {pk}=?", (key,))
        else:
            columns = [c for c in image(conn, table, key) if c != pk]
            assignments = ",".join(f"{c}=?" for c in columns)
            conn.execute(f"UPDATE {table} SET {assignments} WHERE {pk}=?", [old[c] for c in columns] + [key])
        if table == "translations":
            conn.execute("DELETE FROM translation_history WHERE history_id=?", (change["history"]["history_id"],))


def restore(store, run, rid, manifest, text, skill, *, force=False, target=None, dry_run=False):
    if force or target:
        raise ValueError("Repair undo requires a complete, hash-checked run")
    if run.name != rid or manifest["run_id"] != rid or not rid.endswith("_repair"):
        raise ValueError("Repair identity mismatch")
    payload = json.loads(safe_path(run, "repair.json").read_bytes())
    if digest(payload) != manifest["repair_sha"] or payload["run_id"] != rid:
        raise ValueError("Damaged repair journal")
    if payload["skill_path"] and (not skill or str(skill.resolve()) != payload["skill_path"]):
        raise ValueError("Skill state location changed")
    actions = []
    with store.transaction() as conn:
        status = conn.execute("SELECT status FROM archive_runs WHERE run_id=?", (rid,)).fetchone()
        active = status and status[0] == "ACTIVE"
        if active:
            newest = conn.execute("SELECT run_id FROM archive_runs WHERE status='ACTIVE' "
                                  "ORDER BY created_at DESC, run_id DESC LIMIT 1").fetchone()
            row = conn.execute("SELECT payload FROM repair_journal WHERE run_id=?", (rid,)).fetchone()
            if not row or row[0] != canonical(payload) or newest[0] != rid:
                raise ValueError("Repair journal or LIFO mismatch")
            _check_db(conn, payload)
        elif manifest["state"] == "COMMITTED":
            raise ValueError("Missing committed repair journal")
        targets = {v["rel_path"] for v in payload["updated"] + payload["created"]}
        if active and manifest["state"] == "COMMITTED":
            other = {k: file_hash(p) for k, p in files(text) if k not in targets}
            if digest(other) != payload["other_files"]:
                raise ValueError("External lookup inventory changed since repair")
        for item in payload["updated"] + payload["created"]:
            rel, old, post = item["rel_path"], item["prev_sha256"], item["post_sha256"]
            path = destination(text, skill, rel)
            current = file_hash(path)
            data = None
            if old is not None:
                data = safe_path(run, "prev_managed/" + rel).read_bytes()
                if sha(data) != old:
                    raise ValueError(f"Corrupt repair backup: {rel}")
            if current == old and manifest["state"] != "COMMITTED":
                continue
            if current != post:
                raise ValueError(f"External edit prevents recovery: {rel}")
            actions.append((path, post, data))
        result = dict(run_id=rid, mode="repair", dry_run=dry_run, restored_files=len(actions),
                      reverted_managed_files=len(actions), warnings=[])
        if dry_run:
            return result
        manifest["state"] = "UNDO_IN_PROGRESS"
        _atomic_write_json(run / "manifest.json", manifest)
        for path, expected, data in actions:
            replace(path, expected, data)
        now = utc_now_iso()
        if active:
            _restore_db(conn, payload)
            conn.execute("UPDATE archive_runs SET status='UNDONE', undone_at=? WHERE run_id=?", (now, rid))
    manifest.update(state="UNDONE", undone_at=now)
    _atomic_write_json(run / "manifest.json", manifest)
    return result
