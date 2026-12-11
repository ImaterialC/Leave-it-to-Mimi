-- Stage 4 workflow, validation, review and compiler schema.
-- Additive only: preserve 0001-0004 and the existing revisions.origin CHECK.

CREATE TABLE IF NOT EXISTS seed_runs (
    seed_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    tl_fingerprint_sha256 TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('APPLY', 'RECHECK_APPLY')),
    created_at TEXT NOT NULL,
    summary_json TEXT NOT NULL
);

ALTER TABLE revisions ADD COLUMN validator_verdict TEXT
    CHECK (validator_verdict IS NULL OR validator_verdict IN ('PASS', 'FAIL'));
ALTER TABLE revisions ADD COLUMN validator_report_json TEXT;
ALTER TABLE revisions ADD COLUMN validator_policy_sha256 TEXT;
ALTER TABLE revisions ADD COLUMN agent_role TEXT
    CHECK (agent_role IS NULL OR agent_role IN (
        'GEMINI', 'CHATGPT_QA', 'QWEN_ESCALATION', 'HUMAN', 'SEEDER'
    ));
ALTER TABLE revisions ADD COLUMN seed_run_id INTEGER
    REFERENCES seed_runs(seed_run_id);

ALTER TABLE entry_work ADD COLUMN reviewed_context_sha256 TEXT;
ALTER TABLE entry_work ADD COLUMN approved_by TEXT;
ALTER TABLE entry_work ADD COLUMN approved_at TEXT;

CREATE TABLE IF NOT EXISTS batches (
    batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    scope_key TEXT NOT NULL,
    unit_id INTEGER REFERENCES units(unit_id),
    category TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('OPEN', 'IMPORTED', 'REPAIR_NEEDED', 'COMPLETED', 'CANCELLED')
    ),
    prompt_sha256 TEXT NOT NULL,
    manifest_path TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0 AND retry_count <= 2),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batch_items (
    batch_id INTEGER NOT NULL REFERENCES batches(batch_id),
    entry_id TEXT NOT NULL,
    source_version_id INTEGER NOT NULL,
    context_sha256 TEXT NOT NULL,
    item_order INTEGER NOT NULL CHECK (item_order >= 0),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'PASSED', 'FAILED', 'SKIPPED')),
    revision_id INTEGER,
    validation_report_json TEXT,
    PRIMARY KEY (batch_id, entry_id),
    UNIQUE (batch_id, item_order),
    CHECK (status NOT IN ('PASSED', 'FAILED') OR revision_id IS NOT NULL),
    FOREIGN KEY (source_version_id, entry_id)
        REFERENCES source_versions(source_version_id, entry_id),
    FOREIGN KEY (revision_id, entry_id, source_version_id)
        REFERENCES revisions(revision_id, entry_id, source_version_id)
);

CREATE TABLE IF NOT EXISTS review_events (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL,
    source_version_id INTEGER NOT NULL,
    revision_id INTEGER,
    reviewer_role TEXT NOT NULL CHECK (
        reviewer_role IN ('CHATGPT_QA', 'QWEN_ESCALATION', 'HUMAN')
    ),
    decision TEXT NOT NULL CHECK (decision IN ('PASS', 'FIX', 'ESCALATE', 'FLAG', 'APPROVE')),
    note TEXT,
    created_at TEXT NOT NULL,
    CHECK (decision NOT IN ('PASS', 'FIX', 'APPROVE') OR revision_id IS NOT NULL),
    FOREIGN KEY (source_version_id, entry_id)
        REFERENCES source_versions(source_version_id, entry_id),
    FOREIGN KEY (revision_id, entry_id, source_version_id)
        REFERENCES revisions(revision_id, entry_id, source_version_id)
);

CREATE TABLE IF NOT EXISTS global_key_overrides (
    jp_xuat_key TEXT PRIMARY KEY NOT NULL,
    canonical_en_raw TEXT NOT NULL,
    resolution_mode TEXT NOT NULL CHECK (
        resolution_mode IN ('REPLACE_EXTERNAL', 'ADOPT_EXTERNAL')
    ),
    external_removal_path TEXT,
    rationale TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (
        resolution_mode != 'REPLACE_EXTERNAL'
        OR (external_removal_path IS NOT NULL AND length(trim(external_removal_path)) > 0)
    )
);

CREATE TABLE IF NOT EXISTS compile_runs (
    compile_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    tl_fingerprint_sha256 TEXT,
    status TEXT NOT NULL CHECK (status IN ('OK', 'BLOCKED', 'FAILED')),
    output_dir TEXT,
    manifest_sha256 TEXT,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (
        status != 'OK'
        OR (
            manifest_sha256 IS NOT NULL AND length(trim(manifest_sha256)) > 0
            AND output_dir IS NOT NULL AND length(trim(output_dir)) > 0
        )
    )
);

CREATE TABLE IF NOT EXISTS compile_items (
    compile_id INTEGER NOT NULL REFERENCES compile_runs(compile_id),
    entry_id TEXT NOT NULL,
    source_version_id INTEGER NOT NULL,
    revision_id INTEGER NOT NULL,
    context_sha256 TEXT NOT NULL,
    output_path TEXT NOT NULL,
    key_text TEXT NOT NULL,
    en_text TEXT NOT NULL,
    emitted_en_sha256 TEXT NOT NULL,
    PRIMARY KEY (compile_id, entry_id),
    FOREIGN KEY (source_version_id, entry_id)
        REFERENCES source_versions(source_version_id, entry_id),
    FOREIGN KEY (revision_id, entry_id, source_version_id)
        REFERENCES revisions(revision_id, entry_id, source_version_id)
);

CREATE INDEX IF NOT EXISTS idx_seed_runs_snapshot_created
    ON seed_runs(snapshot_id, created_at);
CREATE INDEX IF NOT EXISTS idx_revisions_seed_run
    ON revisions(seed_run_id);
CREATE INDEX IF NOT EXISTS idx_batches_status_snapshot
    ON batches(status, snapshot_id);
CREATE INDEX IF NOT EXISTS idx_batch_items_batch_status
    ON batch_items(batch_id, status);
CREATE INDEX IF NOT EXISTS idx_review_events_entry_source_created
    ON review_events(entry_id, source_version_id, created_at);
CREATE INDEX IF NOT EXISTS idx_compile_runs_snapshot_status_id
    ON compile_runs(snapshot_id, status, compile_id);
CREATE INDEX IF NOT EXISTS idx_compile_items_compile
    ON compile_items(compile_id);
CREATE INDEX IF NOT EXISTS idx_state_events_entity
    ON state_events(entity_type, entity_id, event_id);

CREATE VIEW IF NOT EXISTS v_compiled AS
WITH current_snapshot AS (
    SELECT MAX(snapshot_id) AS snapshot_id
    FROM master_snapshots
    WHERE status = 'COMPLETE'
), current_ok_compile AS (
    SELECT MAX(cr.compile_id) AS compile_id
    FROM compile_runs AS cr
    JOIN current_snapshot AS cs ON cs.snapshot_id = cr.snapshot_id
    WHERE cr.status = 'OK'
)
SELECT ci.compile_id, ci.entry_id, ci.source_version_id, ci.revision_id,
       ci.context_sha256, ci.output_path, ci.key_text, ci.en_text,
       ci.emitted_en_sha256
FROM current_ok_compile AS coc
JOIN compile_items AS ci ON ci.compile_id = coc.compile_id
JOIN current_snapshot AS cs
JOIN snapshot_entries AS se
  ON se.snapshot_id = cs.snapshot_id AND se.entry_id = ci.entry_id
 AND se.source_version_id = ci.source_version_id
JOIN entries AS e ON e.entry_id = ci.entry_id
JOIN entry_work AS ew
  ON ew.entry_id = ci.entry_id AND ew.source_version_id = ci.source_version_id
JOIN revisions AS r
  ON r.revision_id = ci.revision_id
 AND r.entry_id = ci.entry_id
 AND r.source_version_id = ci.source_version_id
WHERE e.presence = 'ACTIVE'
  AND e.compile_policy != 'EXCLUDE'
  AND ew.workflow_state = 'APPROVED'
  AND ew.source_version_id = se.source_version_id
  AND ew.reviewed_context_sha256 = se.context_sha256
  AND ew.selected_revision_id = ci.revision_id
  AND ci.context_sha256 = se.context_sha256
  AND r.validator_verdict = 'PASS';
