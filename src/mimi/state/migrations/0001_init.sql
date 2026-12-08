-- Stage 1 Foundation Schema (0001_init.sql)
-- Strictly limited to the 6 foundation tables per RFC-0001 §3.3 & Issue #3.
-- Stage 2+ workflow, batch, external_keys, and compile tables belong in 0002_workflow.sql+.

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS master_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL CHECK (status IN ('PREPARING', 'COMPLETE', 'FAILED')),
    db_sha256 TEXT NOT NULL,
    schema_fingerprint TEXT NOT NULL,
    adapter_profile TEXT NOT NULL,
    provenance_json TEXT,
    run_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_snapshots_complete_run_hash
    ON master_snapshots(run_hash)
    WHERE status = 'COMPLETE';

CREATE TABLE IF NOT EXISTS snapshot_tables (
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    table_name TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    pk_fingerprint TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, table_name)
);

CREATE TABLE IF NOT EXISTS entries (
    entry_id TEXT PRIMARY KEY,
    source_table TEXT NOT NULL,
    record_key TEXT NOT NULL,
    field_path TEXT NOT NULL,
    presence TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (presence IN ('ACTIVE', 'REMOVED', 'ARCHIVED')),
    compile_policy TEXT NOT NULL DEFAULT 'AUTO'
        CHECK (compile_policy IN ('AUTO', 'EXCLUDE', 'SHARED_FORCE')),
    exclude_reason TEXT,
    UNIQUE (source_table, record_key, field_path)
);

CREATE TABLE IF NOT EXISTS source_versions (
    source_version_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL REFERENCES entries(entry_id),
    raw_text TEXT NOT NULL,
    key_text TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    placeholder_sig TEXT NOT NULL,
    tag_sig TEXT NOT NULL,
    UNIQUE (entry_id, key_text),
    UNIQUE (source_version_id, entry_id)
);

CREATE INDEX IF NOT EXISTS idx_source_versions_entry_sha256
    ON source_versions(entry_id, source_sha256);

CREATE TABLE IF NOT EXISTS state_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL
);
