"""Root-isolation and zero-write Stage 4 TL seeding tests."""

from __future__ import annotations

import hashlib

from mimi.workflow.glossary_matcher import load_workflow_configs
from mimi.xuat.indexer import (
    _load_unmanaged_external_keys,
    _load_unmanaged_regex_rules,
    fingerprint_tl_root,
    seed_from_external_keys,
)
from mimi.xuat.lookup_forms import compute_whitespace_forms
from tests.unit.workflow_fixtures import make_workflow_db


def _insert_external(conn, root_kind: str, path: str, key: str, value: str):
    digest = hashlib.sha256((key + "=" + value + "\n").encode("utf-8")).hexdigest()
    file_id = conn.execute(
        "INSERT INTO external_files(root_kind,rel_path,file_sha256,line_count,indexed_at) "
        "VALUES(?,?,?,?,?)",
        (root_kind, path, digest, 1, "2026-12-12T00:00:00Z"),
    ).lastrowid
    forms = compute_whitespace_forms(key)
    conn.execute(
        (
            "INSERT INTO external_keys(file_id,line_no,raw_key,decoded_ke"
            "y,decoded_value,key_sha256,\n           form_exact,form_trimm"
            "ed,form_ws_collapsed,form_trimmed_ws_collapsed,managed_statu"
            "s,scope_json)\n           VALUES(?,1,?,?,?,?,?,?,?,?,'UNMANAG"
            "ED',NULL)"
        ),
        (
            file_id,
            key,
            key,
            value,
            hashlib.sha256(key.encode()).hexdigest(),
            forms.exact,
            forms.trimmed,
            forms.ws_collapsed,
            forms.trimmed_ws_collapsed,
        ),
    )


def test_literal_and_regex_candidate_loaders_filter_both_roots(tmp_path):
    conn = make_workflow_db(tmp_path, [])
    for root, rel in [("priconnere_tl", "a.txt"), ("decoy", "b.txt")]:
        file_id = conn.execute(
            "INSERT INTO external_files(root_kind,rel_path,file_sha256,line_count,indexed_at) "
            "VALUES(?,?,?,?,?)",
            (root, rel, "hash", 1, "now"),
        ).lastrowid
        conn.execute(
            (
                "INSERT INTO external_keys(file_id,line_no,raw_key,decoded_ke"
                "y,decoded_value,key_sha256,form_exact,form_trimmed,form_ws_c"
                "ollapsed,form_trimmed_ws_collapsed,managed_status) VALUES(?,"
                "1,'K','K','V','h','K','K','K','K','UNMANAGED')"
            ),
            (file_id,),
        )
        conn.execute(
            (
                "INSERT INTO external_regex_rules(file_id,line_no,rule_kind,r"
                "aw_key,decoded_key,decoded_value,managed_status) VALUES(?,1,"
                "'REGEX','r:.*','.*','V','UNMANAGED')"
            ),
            (file_id,),
        )
    assert len(_load_unmanaged_external_keys(conn, root_kind="priconnere_tl")) == 1
    assert len(_load_unmanaged_regex_rules(conn, root_kind="priconnere_tl")) == 1
    conn.close()


def test_stage4_dry_run_validates_candidate_without_any_database_writes(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "e1", "key": "A plain key"}])
    _insert_external(conn, "priconnere_tl", "unit.txt", "A plain key", "A plain key")
    conn.commit()
    before_revisions = conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
    report = seed_from_external_keys(
        conn,
        dry_run=True,
        root_kind="priconnere_tl",
        stage4=True,
        workflow_configs=load_workflow_configs(),
    )
    assert report.seed_run_id is None
    assert report.reviewed_count == 1
    assert report.flagged_count == 0
    assert report.seeded_drafted == 0
    assert conn.execute("SELECT COUNT(*) FROM seed_runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == before_revisions
    conn.close()


def test_stage4_apply_reviews_clean_candidate_and_flags_gate_failure(tmp_path):
    conn = make_workflow_db(
        tmp_path,
        [
            {"entry_id": "clean", "key": "A plain key"},
            {"entry_id": "bad-tags", "key": "A tagged key"},
        ],
    )
    _insert_external(conn, "priconnere_tl", "clean.txt", "A plain key", "Translated")
    _insert_external(conn, "priconnere_tl", "bad.txt", "A tagged key", "<b>open")
    conn.commit()
    report = seed_from_external_keys(
        conn,
        dry_run=False,
        root_kind="priconnere_tl",
        stage4=True,
        workflow_configs=load_workflow_configs(),
    )
    assert report.seed_run_id is not None
    assert report.reviewed_count == 1
    assert report.flagged_count == 1
    rows = {
        row[0]: (row[1], row[3])
        for row in conn.execute(
            "SELECT ew.entry_id,ew.workflow_state,ew.selected_revision_id,r.validator_verdict "
            "FROM entry_work ew JOIN revisions r ON r.revision_id=ew.selected_revision_id "
            "WHERE ew.entry_id IN ('clean','bad-tags')"
        )
    }
    assert rows == {"clean": ("REVIEWED", "PASS"), "bad-tags": ("FLAGGED", "FAIL")}
    assert conn.execute(
        "SELECT COUNT(*) FROM revisions WHERE seed_run_id=?", (report.seed_run_id,)
    ).fetchone()[0] == 2
    conn.close()


def test_stage4_skips_unencodable_source_keys_before_gate_validation(tmp_path):
    conn = make_workflow_db(tmp_path, [{"entry_id": "directive", "key": "r:"}])
    _insert_external(conn, "priconnere_tl", "directive.txt", "r:", "translation")
    conn.commit()
    report = seed_from_external_keys(
        conn,
        dry_run=False,
        root_kind="priconnere_tl",
        stage4=True,
        workflow_configs=load_workflow_configs(),
    )
    assert report.flagged_count == 0
    assert report.seeded_drafted == 0
    assert any(w["code"] == "SEED_SKIPPED_CODEC_HAZARD" for w in report.warnings)
    assert conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 0
    assert conn.execute(
        "SELECT workflow_state FROM entry_work WHERE entry_id='directive'"
    ).fetchone()[0] == "UNTRANSLATED"
    conn.close()


def test_tl_root_fingerprint_uses_sorted_path_hash_framing(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one=two\n")
    (tmp_path / "b.txt").write_bytes(b"three=four\n")
    result = fingerprint_tl_root(tmp_path)
    assert len(result) == 64
    assert result == fingerprint_tl_root(tmp_path)
