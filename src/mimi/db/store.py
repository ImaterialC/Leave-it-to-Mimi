"""SQLite workspace storage layer for Leave-it-to-Mimi."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.xuat.lookup_forms import compute_four_forms

SCHEMA_VERSION = "2"


class ProtectedTranslationError(ValueError):
    """Raised when a non-human write attempts to overwrite an APPROVED or human-origin translation."""


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def manual_history_ids(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute(
        "SELECT DISTINCT entry_id FROM translation_history WHERE status='APPROVED' OR origin='human'"
    )}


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
        try:
            self._init_schema()
        except Exception:
            self._conn.close()
            raise

    def _init_schema(self) -> None:
        schema_sql = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")
        self._conn.executescript(schema_sql)
        self._migrate_schema()

    def _table_columns(self, table: str) -> set[str]:
        return {str(r[1]) for r in self._conn.execute(f'PRAGMA table_info("{table}")').fetchall()}

    def _migrate_schema(self) -> None:
        """Transactional idempotent v1 -> v2 migration with post-backfill index creation."""
        with self.transaction() as conn:
            from mimi.ops.isolation import ledger_available

            ledger_available(conn, install=True)
            # 1. glossary_terms columns
            g_cols = self._table_columns("glossary_terms")
            if "enforce" not in g_cols:
                conn.execute(
                    "ALTER TABLE glossary_terms ADD COLUMN enforce TEXT NOT NULL DEFAULT 'advisory'"
                )
            if "jp_exclude_json" not in g_cols:
                conn.execute(
                    "ALTER TABLE glossary_terms ADD COLUMN jp_exclude_json TEXT NOT NULL DEFAULT '[]'"
                )

            # 2. entries columns
            e_cols = self._table_columns("entries")
            if "record_group_key" not in e_cols:
                conn.execute(
                    "ALTER TABLE entries ADD COLUMN record_group_key TEXT NOT NULL DEFAULT ''"
                )
            if "field_order" not in e_cols:
                conn.execute(
                    "ALTER TABLE entries ADD COLUMN field_order INTEGER NOT NULL DEFAULT 0"
                )
            if "key_collapsed_sha" not in e_cols:
                conn.execute(
                    "ALTER TABLE entries ADD COLUMN key_collapsed_sha TEXT NOT NULL DEFAULT ''"
                )
            if "pattern_rule_id" not in e_cols:
                conn.execute(
                    "ALTER TABLE entries ADD COLUMN pattern_rule_id TEXT NOT NULL DEFAULT ''"
                )

            # 3. workpack_items deduplication/propagation column
            wi_cols = self._table_columns("workpack_items")
            if "linked_entries_json" not in wi_cols:
                conn.execute(
                    "ALTER TABLE workpack_items ADD COLUMN linked_entries_json TEXT NOT NULL DEFAULT '[]'"
                )

            # 4. managed_files min_status column
            mf_cols = self._table_columns("managed_files")
            if "min_status" not in mf_cols:
                conn.execute(
                    "ALTER TABLE managed_files ADD COLUMN min_status TEXT NOT NULL DEFAULT 'REVIEWED'"
                )

            # 5. archived_lines CHECK constraint upgrade ('ARCHIVED', 'RESTORED', 'UNDONE')
            al_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'archived_lines'"
            ).fetchone()
            if al_sql_row and "'UNDONE'" not in str(al_sql_row["sql"]):
                conn.execute(
                    """
                    CREATE TABLE archived_lines_v2 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        run_id TEXT NOT NULL REFERENCES archive_runs(run_id) ON DELETE CASCADE,
                        original_rel_path TEXT NOT NULL,
                        original_line_no INTEGER NOT NULL,
                        raw_line TEXT NOT NULL,
                        raw_line_sha256 TEXT NOT NULL,
                        decoded_key TEXT NOT NULL,
                        form_collapsed_sha TEXT NOT NULL,
                        en_value TEXT NOT NULL,
                        superseded_by_rel_path TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ('ARCHIVED', 'RESTORED', 'UNDONE'))
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO archived_lines_v2(
                        id, run_id, original_rel_path, original_line_no, raw_line,
                        raw_line_sha256, decoded_key, form_collapsed_sha, en_value,
                        superseded_by_rel_path, status
                    )
                    SELECT
                        id, run_id, original_rel_path, original_line_no, raw_line,
                        raw_line_sha256, decoded_key, form_collapsed_sha, en_value,
                        superseded_by_rel_path, status
                    FROM archived_lines
                    """
                )
                conn.execute("DROP TABLE archived_lines")
                conn.execute("ALTER TABLE archived_lines_v2 RENAME TO archived_lines")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_archived_lines_run ON archived_lines(run_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_archived_lines_lookup "
                    "ON archived_lines(original_rel_path, form_collapsed_sha, status)"
                )

            # 6. Backfill key_collapsed_sha & record_group_key BEFORE creating indexes
            rows_to_backfill = conn.execute(
                "SELECT entry_id, source_table, record_key, decoded_jp, record_group_key, key_collapsed_sha "
                "FROM entries WHERE key_collapsed_sha = '' OR record_group_key = ''"
            ).fetchall()
            if rows_to_backfill:
                updates: list[tuple[str, str, str]] = []
                for r in rows_to_backfill:
                    ksha = (
                        str(r["key_collapsed_sha"])
                        or compute_four_forms(str(r["decoded_jp"])).trimmed_collapsed_sha
                    )
                    rgk = (
                        str(r["record_group_key"])
                        or f"{r['source_table']}|{r['record_key']}"
                    )
                    updates.append((ksha, rgk, str(r["entry_id"])))
                conn.executemany(
                    "UPDATE entries SET key_collapsed_sha = ?, record_group_key = ? WHERE entry_id = ?",
                    updates,
                )

            # 7. Create indexes strictly AFTER ALTER TABLE + backfill
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_collapsed_sha ON entries(key_collapsed_sha)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_entries_group "
                "ON entries(category, record_group_key, field_order)"
            )

            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (SCHEMA_VERSION,),
            )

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
        except BaseException:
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
        allow_overwrite_protected: bool = False,
    ) -> None:
        ts = now_iso or utc_now_iso()
        existing = self._conn.execute(
            """
            SELECT t.source_sha256, t.en_text, t.status, t.origin, t.origin_ref,
                   EXISTS(SELECT 1 FROM translation_history h WHERE h.entry_id=t.entry_id
                          AND (h.status='APPROVED' OR h.origin='human')) AS manual_history
            FROM translations t
            WHERE t.entry_id = ?
            """,
            (entry_id,),
        ).fetchone()
        if existing is None:
            protected = self._conn.execute(
                "SELECT 1 FROM translation_history WHERE entry_id=? AND (status='APPROVED' OR origin='human') LIMIT 1",
                (entry_id,),
            ).fetchone()
            if protected and origin != "human":
                raise ProtectedTranslationError(f"Manual history prevents automatic restoration of {entry_id!r}")
        elif (
            (existing["status"] == "APPROVED" or existing["origin"] in ("human", "mimi_repair") or existing["manual_history"])
            and origin != "human"
            and not (
                existing["en_text"] == en_text and existing["source_sha256"] == source_sha256
                and existing["origin"] == origin and existing["origin_ref"] == origin_ref
                and (status == existing["status"] or (allow_overwrite_protected and status == "APPROVED"))
            )
        ):
            raise ProtectedTranslationError(
                f"Refusing non-human overwrite (origin={origin!r}) of protected translation "
                f"for entry_id={entry_id!r} (status={existing['status']!r}, origin={existing['origin']!r})"
            )
        if existing and (
            existing["en_text"] != en_text
            or existing["status"] != status
            or existing["source_sha256"] != source_sha256
            or existing["origin"] != origin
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

    def get_status_summary(self, *, covered_entry_ids: set[str] | None = None) -> dict[str, Any]:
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
                SUM(CASE WHEN COALESCE(t.status, 'UNTRANSLATED') IN ('REVIEWED','APPROVED') THEN 1 ELSE 0 END) AS exported_ready,
                SUM(CASE WHEN COALESCE(t.status, 'UNTRANSLATED') = 'DRAFT' THEN 1 ELSE 0 END) AS draft,
                SUM(CASE WHEN COALESCE(t.status, 'UNTRANSLATED') IN ('UNTRANSLATED','SEEDED') THEN 1 ELSE 0 END) AS untranslated,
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
            "pattern_covered": len(covered_entry_ids) if covered_entry_ids else 0,
        }


def compute_ordinary_mimi_delta(
    conn: sqlite3.Connection,
    *,
    is_v3: bool = False,
    include_skill_action_literals: bool = False,
    covered_entry_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Compute exact ordinary-text delta counting ONLY Mimi-generated translations as done.

    An ACTIVE ordinary entry (excluding export_mode='skill_action_regex', and excluding standalone
    skill_action literal rows unless include_skill_action_literals=True) is counted as done by Mimi
    ONLY when translations.status IN ('REVIEWED', 'APPROVED'), translations.origin NOT IN ('seed', ''),
    and translations.source_sha256 == entries.source_sha256.
    """
    sa_lit_filter = (
        ""
        if include_skill_action_literals
        else "AND NOT (e.source_table = 'skill_action' AND e.field_path IN ('description', 'level_up_disp'))"
    )
    rows = conn.execute(
        f"""
        SELECT
            e.entry_id, e.category, e.source_sha256, e.context_json,
            COALESCE(t.status, 'UNTRANSLATED') AS tl_status,
            COALESCE(t.origin, '') AS tl_origin,
            COALESCE(t.source_sha256, '') AS tl_source_sha256,
            COALESCE(t.en_text, '') AS en_text
        FROM entries e
        LEFT JOIN translations t ON t.entry_id = e.entry_id
        WHERE e.presence_status = 'ACTIVE'
          AND e.export_mode != 'skill_action_regex'
          {sa_lit_filter}
        """
    ).fetchall()

    from mimi.ops.isolation import isolated_entries

    isolated = isolated_entries(conn)
    covered_set = covered_entry_ids or set()
    done_by_mimi = 0
    pattern_covered = 0
    pending = 0
    flagged = 0
    stale = 0
    drafts = 0
    seeded_ignored = 0
    manual_review_deferred = 0
    pending_by_category: dict[str, int] = {}

    for r in rows:
        if str(r["entry_id"]) in covered_set:
            pattern_covered += 1
            continue
        tl_status = str(r["tl_status"])
        tl_origin = str(r["tl_origin"])
        tl_sha = str(r["tl_source_sha256"])
        src_sha = str(r["source_sha256"])
        en_text = str(r["en_text"]).strip()

        if is_v3:
            raw_ctx = str(r["context_json"] or "")
            if '"requires_manual_review": true' in raw_ctx or '"requires_manual_review":true' in raw_ctx:
                try:
                    ctx_obj = json.loads(raw_ctx)
                    gmeta = ctx_obj.get("glossary_v4_name") if isinstance(ctx_obj, dict) else None
                    if isinstance(gmeta, dict) and gmeta.get("requires_manual_review") is True:
                        if not (tl_status == "APPROVED" and tl_sha == src_sha and en_text):
                            manual_review_deferred += 1
                            continue
                except (ValueError, TypeError):
                    pass

        is_done = (
            tl_status in ("REVIEWED", "APPROVED")
            and tl_origin not in ("seed", "")
            and tl_sha == src_sha
            and bool(en_text)
        )
        if is_done:
            done_by_mimi += 1
            continue

        if r["entry_id"] in isolated:
            continue
        pending += 1
        cat = str(r["category"])
        pending_by_category[cat] = pending_by_category.get(cat, 0) + 1
        if tl_status == "FLAGGED":
            flagged += 1
        elif tl_status == "STALE" or (tl_status in ("REVIEWED", "APPROVED") and tl_sha != src_sha):
            stale += 1
        elif tl_status == "DRAFT":
            drafts += 1
        elif tl_status == "SEEDED" or tl_origin == "seed":
            seeded_ignored += 1

    return {
        "total_ordinary": len(rows) - manual_review_deferred,
        "open_isolations": len(isolated),
        "done_by_mimi": done_by_mimi,
        "pattern_covered": pattern_covered,
        "pending": pending,
        "flagged": flagged,
        "stale": stale,
        "drafts": drafts,
        "seeded_ignored": seeded_ignored,
        "manual_review_deferred": manual_review_deferred,
        "pending_by_category": dict(sorted(pending_by_category.items())),
    }


def prune_old_workpack_generations(
    store: WorkspaceStore,
    *,
    keep_generations: int = 2,
    dry_run: bool = False,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Prune closed historical workpack_items/workpacks/workpack_binding rows to shrink mimi.db.

    Never deletes entries, translations, archive_runs, managed_files, snapshots, ops_receipt:*,
    the latest ``keep_generations`` generations, or any generation with remaining OPEN packs.
    """
    if keep_generations < 1:
        raise ValueError("keep_generations must be >= 1")
    db_path = store.db_path
    size_before = db_path.stat().st_size if db_path.is_file() else 0

    binding_rows = store.conn.execute(
        "SELECT key, value FROM meta WHERE key LIKE 'workpack_binding:%'"
    ).fetchall()
    wp_by_gen: dict[str, list[str]] = {}
    for row in binding_rows:
        wp_id = str(row["key"]).removeprefix("workpack_binding:")
        try:
            doc = json.loads(str(row["value"]))
            gen = str(doc.get("generation_id") or "")
        except ValueError:
            gen = ""
        if gen:
            wp_by_gen.setdefault(gen, []).append(wp_id)

    latest_row = store.conn.execute(
        "SELECT value FROM meta WHERE key = 'workpack_latest_generation'"
    ).fetchone()
    latest_gen = ""
    if latest_row is not None:
        try:
            latest_gen = str(json.loads(str(latest_row["value"])).get("generation_id") or "")
        except ValueError:
            latest_gen = ""

    def _gen_sort_key(gen: str) -> tuple[int, str]:
        digits = "".join(ch for ch in gen if ch.isdigit())
        return (int(digits) if digits else 0, gen)

    all_gens = sorted(wp_by_gen.keys(), key=_gen_sort_key)
    protected_gens = set(all_gens[-keep_generations:])
    if latest_gen:
        protected_gens.add(latest_gen)

    prune_gens = [g for g in all_gens if g not in protected_gens]
    prune_wp_ids = [wp for g in prune_gens for wp in wp_by_gen[g]]

    pruned_items = 0
    pruned_wps = 0
    pruned_bindings = 0
    if prune_wp_ids:
        if dry_run:
            for i in range(0, len(prune_wp_ids), 500):
                chunk = prune_wp_ids[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                pruned_items += int(
                    store.conn.execute(
                        f"SELECT count(*) FROM workpack_items WHERE workpack_id IN ({ph})", chunk
                    ).fetchone()[0]
                )
                pruned_wps += int(
                    store.conn.execute(
                        f"SELECT count(*) FROM workpacks WHERE workpack_id IN ({ph})", chunk
                    ).fetchone()[0]
                )
                pruned_bindings += len(chunk)
        else:
            with store.transaction() as conn:
                for i in range(0, len(prune_wp_ids), 500):
                    chunk = prune_wp_ids[i : i + 500]
                    ph = ",".join("?" for _ in chunk)
                    pruned_items += conn.execute(
                        f"DELETE FROM workpack_items WHERE workpack_id IN ({ph})", chunk
                    ).rowcount
                    pruned_wps += conn.execute(
                        f"DELETE FROM workpacks WHERE workpack_id IN ({ph})", chunk
                    ).rowcount
                    bkeys = [f"workpack_binding:{wp}" for wp in chunk]
                    bph = ",".join("?" for _ in bkeys)
                    pruned_bindings += conn.execute(
                        f"DELETE FROM meta WHERE key IN ({bph})", bkeys
                    ).rowcount
            if vacuum:
                store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                store.conn.execute("VACUUM")

    size_after = db_path.stat().st_size if db_path.is_file() else 0
    return {
        "dry_run": dry_run,
        "vacuum": bool(vacuum and not dry_run),
        "kept_generations": sorted(protected_gens, key=_gen_sort_key),
        "pruned_generations": prune_gens,
        "pruned_workpacks": pruned_wps,
        "pruned_workpack_items": pruned_items,
        "pruned_bindings": pruned_bindings,
        "size_before_mb": round(size_before / 1048576.0, 2),
        "size_after_mb": round(size_after / 1048576.0, 2),
    }
