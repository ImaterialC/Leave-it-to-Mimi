"""Host isolation ledger and translation precedence."""

import hashlib
import json
import unicodedata
from datetime import UTC, datetime

EXPORT_REASONS = frozenset({
    "CONFLICT_UNRESOLVABLE", "INVALID_ENEMY_SLOT", "ENEMY_LITERAL_COLLISION", "CODEC_ROUNDTRIP_FAIL",
})


def conflict_fingerprint(row):
    """Bind the authorization to one exact live source and prior translation."""
    fields = [row[k] for k in ("entry_id", "source_sha256", "context_json", "last_snapshot_id",
                                "tl_source_sha256", "tl_status", "tl_origin", "en_text")]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


ISOLATION_LEDGER_META_KEY = "isolation_ledger_schema_version"
ISOLATION_LEDGER_SCHEMA_VERSION = "1"
_DDL = """
CREATE TABLE IF NOT EXISTS isolation_ledger (
    case_id TEXT PRIMARY KEY,
    dispatch_id TEXT NOT NULL,
    workpack_id TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('ordinary', 'skill_group')),
    target_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    effective_key_sha TEXT NOT NULL DEFAULT '',
    submission_sha256 TEXT NOT NULL,
    attempt_no INTEGER NOT NULL DEFAULT 1 CHECK (attempt_no >= 1),
    state TEXT NOT NULL CHECK (state IN ('OPEN', 'RESERVED', 'RESOLVED', 'REVIEW')),
    reason_code TEXT NOT NULL,
    reason_detail TEXT NOT NULL DEFAULT '',
    prior_attempt_excerpt TEXT NOT NULL DEFAULT '',
    prior_attempt_sha256 TEXT NOT NULL DEFAULT '',
    prior_attempt_truncated INTEGER NOT NULL DEFAULT 0 CHECK (prior_attempt_truncated IN (0, 1)),
    provenance_json TEXT NOT NULL DEFAULT '{}',
    dependencies_json TEXT NOT NULL DEFAULT '{}',
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    reserved_dispatch_id TEXT,
    resolution_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE (dispatch_id, workpack_id, target_type, target_id, source_sha256, submission_sha256)
);
CREATE INDEX IF NOT EXISTS idx_isolation_open_target
    ON isolation_ledger (state, target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_isolation_open_key
    ON isolation_ledger (state, effective_key_sha);
CREATE INDEX IF NOT EXISTS idx_isolation_target_src
    ON isolation_ledger (target_type, target_id, source_sha256);
"""


def ledger_available(conn, *, install=False):
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('meta','isolation_ledger')"
    )}
    marker = conn.execute(
        "SELECT value FROM meta WHERE key=?", (ISOLATION_LEDGER_META_KEY,)
    ).fetchone() if "meta" in tables else None
    if marker is None and "isolation_ledger" not in tables:
        if not install:
            return False
        for statement in _DDL.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute("INSERT INTO meta(key,value) VALUES (?,?)",
                     (ISOLATION_LEDGER_META_KEY, ISOLATION_LEDGER_SCHEMA_VERSION))
        return True
    required = [line.split()[0] for line in _DDL.split("    UNIQUE")[0].splitlines()[2:]]
    if (not marker or marker[0] != ISOLATION_LEDGER_SCHEMA_VERSION
            or "isolation_ledger" not in tables
            or [r[1] for r in conn.execute("PRAGMA table_info(isolation_ledger)")] != required):
        raise RuntimeError("Incompatible or corrupt isolation_ledger schema or marker")
    return True


def isolated_entries(conn):
    if not ledger_available(conn):
        return set()
    return {r[0] for r in conn.execute("""
        SELECT DISTINCT target_id FROM isolation_ledger i JOIN entries e ON e.entry_id=i.target_id
        WHERE target_type='ordinary' AND state IN ('OPEN','RESERVED','REVIEW')
          AND i.source_sha256=e.source_sha256 AND e.presence_status='ACTIVE'
    """)}


def open_isolations(conn):
    if not ledger_available(conn):
        return 0
    return conn.execute("SELECT count(*) FROM isolation_ledger WHERE state != 'RESOLVED'").fetchone()[0]


def record_isolation_case(conn, *, dispatch_id, workpack_id, target_id, source_sha256,
                          submission_sha256, reason_code, target_type="ordinary", state="OPEN",
                          prior_attempt="", reason_detail="", effective_key_sha="", provenance=None,
                          dependencies=None, prior_attempt_sha256="", truncated=False, attempt_no=1):
    if not conn.in_transaction:
        raise RuntimeError("Isolation requires the caller's write transaction")
    identity = (dispatch_id, workpack_id, target_type, target_id, source_sha256, submission_sha256)
    deps = json.dumps(dependencies or {}, sort_keys=True)
    raw_sha = prior_attempt_sha256 or hashlib.sha256(prior_attempt.encode()).hexdigest()
    previous = conn.execute("""
        SELECT case_id, reason_code, prior_attempt_sha256, dependencies_json FROM isolation_ledger
        WHERE dispatch_id=? AND workpack_id=? AND target_type=? AND target_id=?
          AND source_sha256=? AND submission_sha256=?
    """, identity).fetchone()
    if dispatch_id == "export":
        active = conn.execute("""
            SELECT case_id FROM isolation_ledger
            WHERE target_type=? AND target_id=? AND source_sha256=? AND reason_code=?
              AND state!='RESOLVED' LIMIT 1
        """, (target_type, target_id, source_sha256, reason_code)).fetchone()
        if active:
            return active[0]
        if previous:
            # A genuine recurrence after resolution needs a new immutable attempt.
            submission_sha256 = hashlib.sha256((submission_sha256 + datetime.now(UTC).isoformat()).encode()).hexdigest()
            identity = (*identity[:-1], submission_sha256)
            previous = None
    if previous:
        if tuple(previous)[1:] != (reason_code, raw_sha, deps):
            raise ValueError("Conflicting isolation attempt for identical submission identity")
        return previous[0]
    case_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    excerpt = "".join(c for c in prior_attempt if c == "\n" or unicodedata.category(c) != "Cc")[:1024]
    now = datetime.now(UTC).isoformat()
    retry_key = (target_type, target_id, source_sha256, dispatch_id)
    retry_count, prior = conn.execute("""
        SELECT max(retry_count), max(attempt_no) FROM isolation_ledger
        WHERE target_type=? AND target_id=? AND source_sha256=?
          AND reserved_dispatch_id=? AND state='RESERVED'
    """, retry_key).fetchone()
    if prior:
        attempt_no = max(attempt_no, prior + 1, retry_count + 1)
        conn.execute("""
            UPDATE isolation_ledger SET state='RESOLVED', resolved_at=?, updated_at=?,
                resolution_note='superseded_by_retry', reserved_dispatch_id=NULL
            WHERE target_type=? AND target_id=? AND source_sha256=?
              AND reserved_dispatch_id=? AND state='RESERVED'
        """, (now, now, *retry_key))
    conn.execute("""
        INSERT INTO isolation_ledger (
          case_id,dispatch_id,workpack_id,target_type,target_id,source_sha256,submission_sha256,
          effective_key_sha,state,reason_code,reason_detail,prior_attempt_excerpt,prior_attempt_sha256,
          prior_attempt_truncated,dependencies_json,provenance_json,attempt_no,created_at,updated_at,resolved_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (case_id, *identity, effective_key_sha, state, reason_code, reason_detail, excerpt,
          raw_sha, int(truncated or excerpt != prior_attempt), deps, json.dumps(provenance or {}, sort_keys=True),
          attempt_no, now, now, now if state == "RESOLVED" else None))
    if retry_count:
        conn.execute("UPDATE isolation_ledger SET retry_count=? WHERE case_id=?", (retry_count, case_id))
    return case_id


def effective_key_rank(row):
    from mimi.extract.global_masterdb import GLOBAL_MASTERDB_ORIGIN
    from mimi.workpack.materialize import ALL_DETERMINISTIC_ORIGINS, V4_AUTHORITATIVE_ORIGINS

    origin = row.get("tl_origin", row.get("origin"))
    status = row.get("tl_status", row.get("status"))
    if row.get("tl_source_sha256", row.get("source_sha256")) != row.get("source_sha256"):
        return 6
    if not str(row.get("en_text") or row.get("tl_en_text") or "").strip():
        return 6
    if status == "APPROVED" or origin in ("human", "mimi_repair"):
        return 0
    if status != "REVIEWED":
        return 5 if row.get("incoming") else 6
    if origin in V4_AUTHORITATIVE_ORIGINS:
        return 1
    if origin == GLOBAL_MASTERDB_ORIGIN:
        return 2
    if origin in ALL_DETERMINISTIC_ORIGINS:
        return 3
    return 4 if origin and origin != "seed" else 6
