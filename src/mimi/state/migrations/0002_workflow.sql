-- Stage 2 Workflow, Snapshot-Entries, Unit-Ownership, Leases & Revision Schema (0002_workflow.sql)
-- Per RFC-0001 §3.2-§3.5, ADR-0003, ADR-0005, and Issue #5.
-- Stage 3-4 XUAT external_keys, batches, compile_items, and v_compiled belong in 0003+.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_leases (
    lease_id INTEGER PRIMARY KEY CHECK (lease_id = 1),
    owner_token TEXT NOT NULL,
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS units (
    unit_id INTEGER PRIMARY KEY,
    unit_name_jp TEXT NOT NULL,
    unit_name_en TEXT,
    folder_slug TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot_entries (
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    entry_id TEXT NOT NULL REFERENCES entries(entry_id),
    source_version_id INTEGER NOT NULL,
    raw_text TEXT NOT NULL,
    routing_scope TEXT NOT NULL CHECK (routing_scope IN ('SINGLE_UNIT', 'SHARED', 'GLOBAL')),
    context_sha256 TEXT NOT NULL,
    context_json TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, entry_id),
    FOREIGN KEY (source_version_id, entry_id)
        REFERENCES source_versions(source_version_id, entry_id)
);

CREATE INDEX IF NOT EXISTS idx_snapshot_entries_entry_id
    ON snapshot_entries(entry_id, snapshot_id);

CREATE TABLE IF NOT EXISTS revisions (
    revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL,
    source_version_id INTEGER NOT NULL,
    target_text TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (
        origin IN ('HUMAN', 'AI_DRAFT', 'PRICONNERE_SEED', 'IMPORT')
    ),
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (revision_id, entry_id, source_version_id),
    FOREIGN KEY (source_version_id, entry_id)
        REFERENCES source_versions(source_version_id, entry_id)
);

CREATE INDEX IF NOT EXISTS idx_revisions_entry_sv
    ON revisions(entry_id, source_version_id);

CREATE TABLE IF NOT EXISTS entry_work (
    entry_id TEXT NOT NULL,
    source_version_id INTEGER NOT NULL,
    workflow_state TEXT NOT NULL DEFAULT 'UNTRANSLATED' CHECK (
        workflow_state IN (
            'UNTRANSLATED',
            'DRAFTED',
            'REVIEWED',
            'APPROVED',
            'NEEDS_RETRANSLATION',
            'FLAGGED'
        )
    ),
    selected_revision_id INTEGER,
    context_sha256 TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (entry_id, source_version_id),
    CHECK (workflow_state NOT IN ('REVIEWED', 'APPROVED') OR selected_revision_id IS NOT NULL),
    FOREIGN KEY (source_version_id, entry_id)
        REFERENCES source_versions(source_version_id, entry_id),
    FOREIGN KEY (selected_revision_id, entry_id, source_version_id)
        REFERENCES revisions(revision_id, entry_id, source_version_id)
);

CREATE INDEX IF NOT EXISTS idx_entry_work_state
    ON entry_work(workflow_state);

CREATE TABLE IF NOT EXISTS entry_unit_links (
    snapshot_id INTEGER NOT NULL,
    entry_id TEXT NOT NULL,
    unit_id INTEGER NOT NULL REFERENCES units(unit_id),
    relation_type TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, entry_id, unit_id, relation_type),
    FOREIGN KEY (snapshot_id, entry_id)
        REFERENCES snapshot_entries(snapshot_id, entry_id)
);

CREATE INDEX IF NOT EXISTS idx_entry_unit_links_unit
    ON entry_unit_links(snapshot_id, unit_id);
