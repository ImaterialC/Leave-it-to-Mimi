"""Read-only source acquisition and physical inventory for mine-patterns."""

import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from mimi.extract.readonly import sha256_file
from mimi.extract.text_utils import (
    compute_entry_id,
    contains_japanese,
    decode_db_text,
    format_record_key,
    is_extractable_text,
    is_translatable_field_value,
)


@dataclass(frozen=True)
class WorkspaceReader:
    conn: sqlite3.Connection

    def latest_snapshot(self):
        row = self.conn.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
        return dict(row) if row else None


def _fingerprint(path):
    wal = Path(str(path) + "-wal")
    shm = Path(str(path) + "-shm")
    if Path(str(path) + "-journal").exists() or wal.exists() != shm.exists():
        raise ValueError(f"Cannot safely read incomplete sidecar set or rollback journal at {path}")
    return {"main": sha256_file(path), "wal": sha256_file(wal) if wal.exists() else None}


@contextmanager
def snapshot(path):
    """Avoid creating SQLite sidecars on idle databases. Pin a real WAL reader on live pairs."""
    path = path.resolve(strict=True)
    before = _fingerprint(path)
    uri = path.as_uri() + "?mode=ro"
    if before["wal"] is None:
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; BEGIN;")
        conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        if before["wal"] is None and Path(str(path) + "-wal").exists():
            raise ValueError(f"WAL appeared while opening {path}")
        yield conn, before
        if before != _fingerprint(path):
            raise ValueError(f"Inputs changed while mining {path}")


@dataclass(frozen=True, slots=True)
class Source:
    field: str
    key: str
    raw: str
    jp: str
    collapsed: str = ""
    verified: str = ""
    raw_only: bool = False


def workspace_sources(conn):
    rows = conn.execute("""
        SELECT e.entry_id, e.source_table, e.field_path, e.record_key, e.raw_jp,
               e.decoded_jp, e.key_collapsed_sha, t.en_text
        FROM entries e LEFT JOIN translations t ON t.entry_id=e.entry_id
          AND t.source_sha256=e.source_sha256 AND t.status IN ('REVIEWED','APPROVED')
        WHERE e.presence_status='ACTIVE' ORDER BY e.entry_id
    """)
    return {
        eid: Source(f"{table}.{field}", key, raw, jp, collapsed, en or "")
        for eid, table, field, key, raw, jp, collapsed, en in rows
    }


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


class _InvalidText(bytes):
    """Distinguish a TEXT decoding failure from a legitimate SQLite blob."""


def _text(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return _InvalidText(raw)


def _table(conn, name, sql, spec, sources):
    fields = spec.get("fields", {})
    pk = spec.get("pk_columns", [])
    columns = [dict(c) for c in conn.execute("SELECT * FROM pragma_table_xinfo(?) ORDER BY cid", (name,))]
    names = [c["name"] for c in columns]
    missing_pk = sorted(set(pk) - set(names))
    disposition = "translation" if fields else ("support" if spec else "outside")
    stats = [Counter() for _ in names]
    indices = [names.index(k) for k in pk if k in names]
    count = 0
    query = "SELECT " + ",".join(map(_quote, names)) + " FROM " + _quote(name)
    for row in conn.execute(query):
        count += 1
        key = None
        for i, value in enumerate(row):
            col = names[i]
            stat = stats[i]
            if isinstance(value, bytes):
                stat["undecodable" if isinstance(value, _InvalidText) or col in fields else "binary"] += 1
                continue
            if not isinstance(value, str):
                continue
            stat["text"] += 1
            if not is_extractable_text(value):
                continue
            if contains_japanese(value):
                stat["japanese"] += 1
            if col not in fields:
                continue
            opts = fields[col]
            jp = decode_db_text(value, decode_literal_newline=bool(opts.get("decode_literal_newline")))
            keep, _ = is_translatable_field_value(
                jp, policy=opts.get("non_jp_policy", "require_jp_or_fullwidth"), table=name, field=col,
            )
            if not keep or (opts.get("exclude_single_char_jp") and len(jp.strip()) <= 1):
                stat["filtered"] += 1
                continue
            if missing_pk or not indices or any(isinstance(row[j], bytes) for j in indices):
                stat["unkeyed"] += 1
                continue
            if key is None:
                key = format_record_key(pk, [row[j] for j in indices])
            eid = compute_entry_id(name, key, col)
            prior = sources.get(eid)
            if prior and prior.raw == value:
                stat["matched"] += 1
            else:
                stat["raw_only"] += 1
                if prior:
                    stat["changed"] += 1
                sources["raw:" + eid] = Source(f"{name}.{col}", key, value, jp, raw_only=True)
    for c, counts in zip(columns, stats, strict=True):
        c.update(configured=c["name"] in fields, profile=dict(counts))
    return {
        "table": name, "sql": sql, "rows": count, "columns": columns, "disposition": disposition,
        "missing_fields": sorted(set(fields) - set(names)), "missing_pk": missing_pk,
    }


def inventory(conn, schema, snap, sources):
    specs = schema["tables"]
    physical = dict(conn.execute(
        "SELECT name, sql FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
    ))
    previous = conn.text_factory
    conn.text_factory = _text
    try:
        tables = [_table(conn, name, sql, specs.get(name, {}), sources) for name, sql in physical.items()]
    finally:
        conn.text_factory = previous
    missing = sorted(set(specs) - physical.keys())
    preserved = set(snap.preserved_optional_fields)
    for name in snap.preserved_optional_tables:
        preserved.update((name, f) for f in specs.get(name, {}).get("fields", {}))
    totals = Counter()
    other = Counter()
    for table in tables:
        for c in table["columns"]:
            (totals if c["configured"] else other).update(c["profile"])
    return {
        "physical_tables": len(tables), "dispositions": dict(Counter(t["disposition"] for t in tables)),
        "configured_fields": sum(len(s.get("fields", {})) for s in specs.values()),
        "missing_tables": missing, "unknown_schema": sum(t["disposition"] == "outside" for t in tables),
        "missing_fields": sum(len(t["missing_fields"]) for t in tables)
        + sum(len(specs[n].get("fields", {})) for n in missing),
        "missing_pk_columns": sum(len(t["missing_pk"]) for t in tables),
        "preserved_tables": sorted(snap.preserved_optional_tables),
        "preserved_fields": sorted(preserved), "preserved_count": len(preserved),
        "undecodable": totals["undecodable"] + other["undecodable"], "raw_only": totals["raw_only"],
        "configured_cells": dict(totals), "other_cells": dict(other), "tables": tables,
    }
