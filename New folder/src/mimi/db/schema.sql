PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    game_version TEXT NOT NULL DEFAULT '',
    db_path TEXT NOT NULL,
    db_sha256 TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    entry_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS units (
    unit_id INTEGER PRIMARY KEY,
    unit_name_jp TEXT NOT NULL,
    base_name_jp TEXT NOT NULL,
    variant_jp TEXT NOT NULL DEFAULT '',
    unit_name_en TEXT NOT NULL DEFAULT '',
    file_stem TEXT NOT NULL,
    kana TEXT NOT NULL DEFAULT '',
    guild_jp TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    entry_id TEXT PRIMARY KEY,
    source_table TEXT NOT NULL,
    record_key TEXT NOT NULL,
    field_path TEXT NOT NULL,
    category TEXT NOT NULL,
    folder_name TEXT NOT NULL,
    file_stem_hint TEXT NOT NULL DEFAULT '',
    export_mode TEXT NOT NULL DEFAULT 'literal',
    owner_scope TEXT NOT NULL DEFAULT 'GLOBAL',
    primary_unit_id INTEGER,
    raw_jp TEXT NOT NULL,
    decoded_jp TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    placeholders_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    context_json TEXT NOT NULL DEFAULT '{}',
    presence_status TEXT NOT NULL DEFAULT 'ACTIVE',
    first_snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
    last_snapshot_id INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
    record_group_key TEXT NOT NULL DEFAULT '',
    field_order INTEGER NOT NULL DEFAULT 0,
    key_collapsed_sha TEXT NOT NULL DEFAULT '',
    pattern_rule_id TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_entries_category ON entries(category, presence_status);
CREATE INDEX IF NOT EXISTS idx_entries_unit ON entries(primary_unit_id, category);
CREATE INDEX IF NOT EXISTS idx_entries_source_sha ON entries(source_sha256);
CREATE INDEX IF NOT EXISTS idx_entries_table ON entries(source_table, field_path);
-- Note: idx_entries_collapsed_sha and idx_entries_group are created in store._migrate_schema()
-- strictly AFTER ALTER TABLE + backfill inside a BEGIN IMMEDIATE transaction.

CREATE TABLE IF NOT EXISTS entry_unit_links (
    entry_id TEXT NOT NULL REFERENCES entries(entry_id) ON DELETE CASCADE,
    unit_id INTEGER NOT NULL,
    relation_type TEXT NOT NULL,
    PRIMARY KEY (entry_id, unit_id, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_entry_unit_links_unit ON entry_unit_links(unit_id);

CREATE TABLE IF NOT EXISTS translations (
    entry_id TEXT PRIMARY KEY REFERENCES entries(entry_id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    en_text TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('UNTRANSLATED', 'SEEDED', 'DRAFT', 'REVIEWED', 'APPROVED', 'FLAGGED', 'STALE')
    ),
    origin TEXT NOT NULL,
    origin_ref TEXT NOT NULL DEFAULT '',
    validation_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_translations_status ON translations(status);

CREATE TABLE IF NOT EXISTS translation_history (
    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL REFERENCES entries(entry_id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    en_text TEXT NOT NULL,
    status TEXT NOT NULL,
    origin TEXT NOT NULL,
    origin_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_translation_history_entry ON translation_history(entry_id);

CREATE TABLE IF NOT EXISTS tl_corpus_files (
    file_id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT NOT NULL UNIQUE,
    file_sha256 TEXT NOT NULL,
    ownership TEXT NOT NULL CHECK (ownership IN ('MANAGED', 'LEGACY_RENAMED', 'UNMANAGED')),
    managed_category TEXT NOT NULL DEFAULT '',
    line_count INTEGER NOT NULL DEFAULT 0,
    key_count INTEGER NOT NULL DEFAULT 0,
    regex_count INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tl_corpus_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER NOT NULL REFERENCES tl_corpus_files(file_id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL,
    raw_key TEXT NOT NULL,
    decoded_key TEXT NOT NULL,
    form_exact_sha TEXT NOT NULL,
    form_trim_sha TEXT NOT NULL,
    form_collapsed_sha TEXT NOT NULL,
    form_trim_collapsed_sha TEXT NOT NULL,
    en_value TEXT NOT NULL,
    scope_json TEXT,
    has_percent3d_hazard INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_corpus_exact ON tl_corpus_entries(form_exact_sha);
CREATE INDEX IF NOT EXISTS idx_corpus_trim ON tl_corpus_entries(form_trim_sha);
CREATE INDEX IF NOT EXISTS idx_corpus_collapsed ON tl_corpus_entries(form_collapsed_sha);
CREATE INDEX IF NOT EXISTS idx_corpus_trim_collapsed ON tl_corpus_entries(form_trim_collapsed_sha);
CREATE INDEX IF NOT EXISTS idx_corpus_file ON tl_corpus_entries(file_id);

CREATE TABLE IF NOT EXISTS tl_corpus_regexes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER NOT NULL REFERENCES tl_corpus_files(file_id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('r', 'sr')),
    pattern TEXT NOT NULL,
    replacement TEXT NOT NULL,
    scope_json TEXT,
    compilable INTEGER NOT NULL DEFAULT 1,
    compile_error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_corpus_regex_file ON tl_corpus_regexes(file_id);

CREATE TABLE IF NOT EXISTS managed_files (
    rel_path TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    unit_id INTEGER,
    file_sha256 TEXT NOT NULL,
    entry_count INTEGER NOT NULL DEFAULT 0,
    last_run_id TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    min_status TEXT NOT NULL DEFAULT 'REVIEWED'
);

CREATE TABLE IF NOT EXISTS archive_runs (
    run_id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    tl_root TEXT NOT NULL,
    archive_path TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'UNDONE')),
    folders_renamed INTEGER NOT NULL DEFAULT 0,
    files_written INTEGER NOT NULL DEFAULT 0,
    lines_archived INTEGER NOT NULL DEFAULT 0,
    empty_files_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    undone_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS archived_lines (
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
);

CREATE INDEX IF NOT EXISTS idx_archived_lines_run ON archived_lines(run_id);
CREATE INDEX IF NOT EXISTS idx_archived_lines_lookup ON archived_lines(original_rel_path, form_collapsed_sha, status);

CREATE TABLE IF NOT EXISTS archive_renames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES archive_runs(run_id) ON DELETE CASCADE,
    old_rel_path TEXT NOT NULL,
    new_rel_path TEXT NOT NULL,
    is_dir INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'UNDONE'))
);

CREATE TABLE IF NOT EXISTS workpacks (
    workpack_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    unit_id INTEGER,
    batch_index INTEGER NOT NULL,
    json_path TEXT NOT NULL,
    prompt_path TEXT NOT NULL,
    entry_count INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'IMPORTED', 'VALIDATED')),
    created_at TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS workpack_items (
    workpack_id TEXT NOT NULL REFERENCES workpacks(workpack_id) ON DELETE CASCADE,
    entry_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    linked_entries_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (workpack_id, entry_id)
);

CREATE TABLE IF NOT EXISTS glossary_terms (
    term_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    jp TEXT NOT NULL,
    preferred_en TEXT NOT NULL,
    avoid_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    enforce TEXT NOT NULL DEFAULT 'advisory',
    jp_exclude_json TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_glossary_jp ON glossary_terms(kind, jp);
