"""SQLite workspace storage layer for Leave-it-to-Mimi."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1"


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class WorkspaceStore:
    """Manages the persistent Mimi SQLite translation database."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.execute("PRAGMA synchronous = NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        schema_sql = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")
        self._conn.executescript(schema_sql)
        # Idempotent v1 -> v2 migration for existing mimi.db workspaces
        cols = {
            str(r[1])
            for r in self._conn.execute('PRAGMA table_info("glossary_terms")').fetchall()
        }
        if "enforce" not in cols:
            self._conn.execute(
                "ALTER TABLE glossary_terms ADD COLUMN enforce TEXT NOT NULL DEFAULT 'advisory'"
            )
        if "jp_exclude_json" not in cols:
            self._conn.execute(
                "ALTER TABLE glossary_terms ADD COLUMN jp_exclude_json TEXT NOT NULL DEFAULT '[]'"
            )
        self._conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (SCHEMA_VERSION,),
        )
        self._conn.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> WorkspaceStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def get_meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def latest_snapshot(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def upsert_translation(
        self,
        *,
        entry_id: str,
        source_sha256: str,
        en_text: str,
        status: str,
        origin: str,
        origin_ref: str = "",
        validation: dict[str, Any] | None = None,
        now_iso: str | None = None,
        commit: bool = False,
    ) -> None:
        ts = now_iso or utc_now_iso()
        existing = self._conn.execute(
            "SELECT source_sha256, en_text, status, origin, origin_ref FROM translations WHERE entry_id = ?",
            (entry_id,),
        ).fetchone()
        if existing and (
            existing["en_text"] != en_text
            or existing["status"] != status
            or existing["source_sha256"] != source_sha256
        ):
            self._conn.execute(
                "INSERT INTO translation_history(entry_id, source_sha256, en_text, status, origin, origin_ref, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    entry_id,
                    existing["source_sha256"],
                    existing["en_text"],
                    existing["status"],
                    existing["origin"],
                    existing["origin_ref"],
                    ts,
                ),
            )
        val_json = json.dumps(validation or {}, ensure_ascii=False)
        self._conn.execute(
            "INSERT INTO translations(entry_id, source_sha256, en_text, status, origin, origin_ref, validation_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(entry_id) DO UPDATE SET "
            "source_sha256 = excluded.source_sha256, "
            "en_text = excluded.en_text, "
            "status = excluded.status, "
            "origin = excluded.origin, "
            "origin_ref = excluded.origin_ref, "
            "validation_json = excluded.validation_json, "
            "updated_at = excluded.updated_at",
            (entry_id, source_sha256, en_text, status, origin, origin_ref, val_json, ts),
        )
        if commit:
            self._conn.commit()

    def get_status_summary(self) -> dict[str, Any]:
        snap = self.latest_snapshot()
        entry_totals = {
            r["presence_status"]: r["cnt"]
            for r in self._conn.execute(
                "SELECT presence_status, COUNT(*) AS cnt FROM entries GROUP BY presence_status"
            ).fetchall()
        }
        tl_counts = {
            r["status"]: r["cnt"]
            for r in self._conn.execute(
                """
                SELECT COALESCE(t.status, 'UNTRANSLATED') AS status, COUNT(*) AS cnt
                FROM entries e
                LEFT JOIN translations t ON t.entry_id = e.entry_id
                WHERE e.presence_status = 'ACTIVE'
                GROUP BY COALESCE(t.status, 'UNTRANSLATED')
                """
            ).fetchall()
        }
        cat_rows = self._conn.execute(
            """
            SELECT
                e.category,
                COUNT(*) AS total,
                SUM(CASE WHEN COALESCE(t.status, 'UNTRANSLATED') IN ('SEEDED','DRAFT','REVIEWED','APPROVED') THEN 1 ELSE 0 END) AS translated,
                SUM(CASE WHEN COALESCE(t.status, 'UNTRANSLATED') = 'FLAGGED' THEN 1 ELSE 0 END) AS flagged,
                SUM(CASE WHEN COALESCE(t.status, 'UNTRANSLATED') = 'STALE' THEN 1 ELSE 0 END) AS stale
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
            GROUP BY e.category
            ORDER BY e.category
            """
        ).fetchall()
        corpus_counts = {
            r["ownership"]: {"files": r["files"], "keys": r["keys"] or 0, "regexes": r["regexes"] or 0}
            for r in self._conn.execute(
                """
                SELECT ownership, COUNT(*) AS files, SUM(key_count) AS keys, SUM(regex_count) AS regexes
                FROM tl_corpus_files
                GROUP BY ownership
                """
            ).fetchall()
        }
        archived_counts = {
            r["status"]: r["cnt"]
            for r in self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM archived_lines GROUP BY status"
            ).fetchall()
        }
        workpack_counts = {
            r["status"]: r["cnt"]
            for r in self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM workpacks GROUP BY status"
            ).fetchall()
        }
        managed_count = self._conn.execute("SELECT COUNT(*) FROM managed_files").fetchone()[0]
        active_runs = self._conn.execute(
            "SELECT COUNT(*) FROM archive_runs WHERE status = 'ACTIVE'"
        ).fetchone()[0]

        return {
            "snapshot": snap,
            "entries": entry_totals,
            "translations_active": tl_counts,
            "categories": [dict(r) for r in cat_rows],
            "corpus_by_ownership": corpus_counts,
            "managed_files": managed_count,
            "archived_lines": archived_counts,
            "active_archive_runs": active_runs,
            "workpacks": workpack_counts,
        }
