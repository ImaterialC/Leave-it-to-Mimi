-- Stage 3 XUAT External Key-Space & Global Collision Schema (0003_xuat_collision.sql)
-- Per RFC-0001 §4, ADR-0006, ADR-0007, ADR-0008, and Issue #7.
-- Stage 4 batches, compile_runs, compile_items, and v_compiled belong in 0004+.

CREATE TABLE IF NOT EXISTS external_files (
    file_id INTEGER PRIMARY KEY AUTOINCREMENT,
    root_kind TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    line_count INTEGER NOT NULL CHECK (line_count >= 0),
    indexed_at TEXT NOT NULL,
    UNIQUE (root_kind, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_external_files_root_kind
    ON external_files(root_kind);

CREATE TABLE IF NOT EXISTS external_keys (
    external_key_id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER NOT NULL REFERENCES external_files(file_id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL CHECK (line_no >= 1),
    raw_key TEXT NOT NULL,
    decoded_key TEXT NOT NULL,
    decoded_value TEXT NOT NULL,
    key_sha256 TEXT NOT NULL,
    form_exact TEXT NOT NULL,
    form_trimmed TEXT NOT NULL,
    form_ws_collapsed TEXT NOT NULL,
    form_trimmed_ws_collapsed TEXT NOT NULL,
    managed_status TEXT NOT NULL CHECK (managed_status IN ('MANAGED', 'UNMANAGED')),
    owner_tag TEXT,
    has_percent3d_hazard INTEGER NOT NULL DEFAULT 0 CHECK (has_percent3d_hazard IN (0, 1)),
    scope_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_external_keys_file_id
    ON external_keys(file_id);

CREATE INDEX IF NOT EXISTS idx_external_keys_sha256
    ON external_keys(key_sha256);

CREATE INDEX IF NOT EXISTS idx_external_keys_form_exact
    ON external_keys(form_exact);

CREATE INDEX IF NOT EXISTS idx_external_keys_form_trimmed
    ON external_keys(form_trimmed);

CREATE INDEX IF NOT EXISTS idx_external_keys_form_ws_collapsed
    ON external_keys(form_ws_collapsed);

CREATE INDEX IF NOT EXISTS idx_external_keys_form_trimmed_ws_collapsed
    ON external_keys(form_trimmed_ws_collapsed);

CREATE TABLE IF NOT EXISTS external_regex_rules (
    rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER NOT NULL REFERENCES external_files(file_id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL CHECK (line_no >= 1),
    rule_kind TEXT NOT NULL CHECK (rule_kind IN ('REGEX', 'SPLITTER_REGEX')),
    raw_key TEXT NOT NULL,
    decoded_key TEXT NOT NULL,
    decoded_value TEXT NOT NULL,
    managed_status TEXT NOT NULL CHECK (managed_status IN ('MANAGED', 'UNMANAGED')),
    owner_tag TEXT,
    scope_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_external_regex_rules_file_id
    ON external_regex_rules(file_id);

CREATE INDEX IF NOT EXISTS idx_external_regex_rules_managed
    ON external_regex_rules(managed_status);

CREATE TABLE IF NOT EXISTS collision_reports (
    report_id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES master_snapshots(snapshot_id),
    created_at TEXT NOT NULL,
    class_a_count INTEGER NOT NULL CHECK (class_a_count >= 0),
    class_b_count INTEGER NOT NULL CHECK (class_b_count >= 0),
    class_c_count INTEGER NOT NULL CHECK (class_c_count >= 0),
    class_d_count INTEGER NOT NULL CHECK (class_d_count >= 0),
    blocking_count INTEGER NOT NULL CHECK (blocking_count >= 0),
    report_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_collision_reports_snapshot
    ON collision_reports(snapshot_id, report_id);

CREATE TABLE IF NOT EXISTS collision_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL REFERENCES collision_reports(report_id) ON DELETE CASCADE,
    collision_class TEXT NOT NULL CHECK (collision_class IN ('A', 'B', 'C', 'D')),
    severity TEXT NOT NULL CHECK (severity IN ('INFO', 'BLOCK')),
    normalized_form TEXT NOT NULL,
    detail_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_collision_items_report_class
    ON collision_items(report_id, collision_class);
