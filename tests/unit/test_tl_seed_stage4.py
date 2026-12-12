"""Root-isolation and zero-write Stage 4 TL seeding tests."""

from __future__ import annotations

import hashlib

import pytest

from mimi.exit_codes import CliUsageError
from mimi.state.transitions import create_revision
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


def _insert_seed_run(conn, mode="APPLY"):
    cursor = conn.execute(
        "INSERT INTO seed_runs(snapshot_id,tl_fingerprint_sha256,mode,created_at,summary_json) "
        "VALUES(1,?,?,?, '{}')",
        ("f" * 64, mode, "2026-12-12T00:00:00Z"),
    )
    return int(cursor.lastrowid)


def _select_stage3_seed(conn, entry_id, source_version_id, target_text, *, seed_run_id=None):
    revision = create_revision(
        conn,
        entry_id=entry_id,
        source_version_id=source_version_id,
        target_text=target_text,
        origin="PRICONNERE_SEED",
        validator_verdict="PASS" if seed_run_id is not None else None,
        validator_policy_sha256="old-policy" if seed_run_id is not None else None,
        agent_role="SEEDER",
        seed_run_id=seed_run_id,
    )
    conn.execute(
        "UPDATE entry_work SET workflow_state='DRAFTED',selected_revision_id=? "
        "WHERE entry_id=? AND source_version_id=?",
        (revision, entry_id, source_version_id),
    )
    return revision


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


def test_recheck_apply_promotes_only_unvalidated_stage3_seed_drafts(tmp_path):
    conn = make_workflow_db(
        tmp_path,
        [
            {"entry_id": "stage3", "key": "Stage 3 source", "state": "DRAFTED"},
            {"entry_id": "untranslated", "key": "Untranslated source"},
            {"entry_id": "stage4-demoted", "key": "Demoted Stage 4 source", "state": "DRAFTED"},
        ],
    )
    old_run = _insert_seed_run(conn)
    old_revision = _select_stage3_seed(conn, "stage3", 1, "Stage 3 translation")
    demoted_revision = _select_stage3_seed(
        conn, "stage4-demoted", 3, "Earlier Stage 4 translation", seed_run_id=old_run
    )
    _insert_external(conn, "priconnere_tl", "stage3.txt", "Stage 3 source", "Stage 3 translation")
    _insert_external(conn, "priconnere_tl", "untranslated.txt", "Untranslated source", "new")
    _insert_external(
        conn,
        "priconnere_tl",
        "demoted.txt",
        "Demoted Stage 4 source",
        "Earlier Stage 4 translation",
    )
    conn.commit()

    report = seed_from_external_keys(
        conn,
        root_kind="priconnere_tl",
        stage4=True,
        recheck_drafted_seeds=True,
        workflow_configs=load_workflow_configs(),
    )
    assert report.seed_run_id is not None
    assert report.reviewed_count == 1
    selected, state = conn.execute(
        "SELECT selected_revision_id,workflow_state FROM entry_work WHERE entry_id='stage3'"
    ).fetchone()
    assert state == "REVIEWED"
    assert selected != old_revision
    assert conn.execute(
        "SELECT validator_verdict,seed_run_id FROM revisions WHERE revision_id=?", (selected,)
    ).fetchone() == ("PASS", report.seed_run_id)
    assert conn.execute(
        "SELECT validator_verdict,seed_run_id FROM revisions WHERE revision_id=?",
        (old_revision,),
    ).fetchone() == (None, None)
    assert conn.execute(
        "SELECT workflow_state FROM entry_work WHERE entry_id='untranslated'"
    ).fetchone()[0] == "UNTRANSLATED"
    assert conn.execute(
        "SELECT workflow_state,selected_revision_id FROM entry_work "
        "WHERE entry_id='stage4-demoted'"
    ).fetchone() == ("DRAFTED", demoted_revision)
    conn.close()


def test_recheck_apply_class_d_drift_leaves_stage3_draft_unchanged(tmp_path):
    conn = make_workflow_db(
        tmp_path, [{"entry_id": "draft", "key": "Literal source", "state": "DRAFTED"}]
    )
    old_revision = _select_stage3_seed(conn, "draft", 1, "Draft target")
    _insert_external(conn, "priconnere_tl", "unit.txt", "Literal source", "External target")
    conn.commit()
    report = seed_from_external_keys(
        conn,
        root_kind="priconnere_tl",
        stage4=True,
        recheck_drafted_seeds=True,
        workflow_configs=load_workflow_configs(),
    )
    assert report.reviewed_count == 0
    assert any(w["code"] == "SEED_RECHECK_CLASS_D_DRIFT" for w in report.warnings)
    assert conn.execute(
        "SELECT workflow_state,selected_revision_id FROM entry_work WHERE entry_id='draft'"
    ).fetchone() == ("DRAFTED", old_revision)
    conn.close()


@pytest.mark.parametrize(
    ("candidate_key", "other_key", "collision_class"),
    [("Exact collision key", "Exact collision key", "B"), ("A spaced key", " A spaced key", "C")],
)
def test_recheck_apply_checks_collisions_against_drafted_targets(
    tmp_path, candidate_key, other_key, collision_class
):
    conn = make_workflow_db(
        tmp_path,
        [
            {"entry_id": "candidate", "key": candidate_key, "state": "DRAFTED"},
            {"entry_id": "other", "key": other_key, "state": "DRAFTED"},
        ],
    )
    old_revision = _select_stage3_seed(conn, "candidate", 1, "Draft candidate target")
    other_revision = create_revision(
        conn,
        entry_id="other",
        source_version_id=2,
        target_text="Different Mimi target",
        origin="HUMAN",
    )
    conn.execute(
        "UPDATE entry_work SET selected_revision_id=? WHERE entry_id='other'", (other_revision,)
    )
    _insert_external(conn, "priconnere_tl", "unit.txt", candidate_key, "Draft candidate target")
    conn.commit()
    report = seed_from_external_keys(
        conn,
        root_kind="priconnere_tl",
        stage4=True,
        recheck_drafted_seeds=True,
        workflow_configs=load_workflow_configs(),
    )
    collision_warnings = [
        w for w in report.warnings if w["code"] == "SEED_SKIPPED_COLLISION_PREFLIGHT"
    ]
    assert collision_warnings, report
    collision = collision_warnings[0]
    assert collision["detail"]["collision_class"] == collision_class
    assert conn.execute(
        "SELECT workflow_state,selected_revision_id FROM entry_work WHERE entry_id='candidate'"
    ).fetchone() == ("DRAFTED", old_revision)
    conn.close()


def test_stage4_seed_detects_midflight_state_mutation_as_stale(tmp_path):
    conn = make_workflow_db(
        tmp_path, [{"entry_id": "draft", "key": "Stale source", "state": "DRAFTED"}]
    )
    _select_stage3_seed(conn, "draft", 1, "Stale source")
    _insert_external(conn, "priconnere_tl", "unit.txt", "Stale source", "Stale source")
    conn.commit()
    changed = False

    def mutate_on_begin(statement):
        nonlocal changed
        if not changed and statement.upper().startswith("BEGIN IMMEDIATE"):
            changed = True
            conn.set_trace_callback(None)
            conn.execute("UPDATE entry_work SET selected_revision_id=NULL WHERE entry_id='draft'")
            conn.commit()

    conn.set_trace_callback(mutate_on_begin)
    with pytest.raises(CliUsageError) as stale:
        seed_from_external_keys(
            conn,
            root_kind="priconnere_tl",
            stage4=True,
            recheck_drafted_seeds=True,
            workflow_configs=load_workflow_configs(),
        )
    conn.set_trace_callback(None)
    assert stale.value.error_code == "TL_INDEX_STALE"
    assert conn.execute("SELECT COUNT(*) FROM seed_runs").fetchone()[0] == 0
    conn.close()


def test_stage4_seed_fails_closed_on_stale_fingerprint_and_empty_index(tmp_path):
    populated = make_workflow_db(tmp_path / "populated", [])
    _insert_external(populated, "priconnere_tl", "unit.txt", "key", "value")
    populated.commit()
    with pytest.raises(CliUsageError) as stale:
        seed_from_external_keys(
            populated,
            root_kind="priconnere_tl",
            stage4=True,
            expected_fingerprint="0" * 64,
            workflow_configs=load_workflow_configs(),
        )
    assert stale.value.error_code == "TL_INDEX_STALE"
    populated.close()

    empty = make_workflow_db(tmp_path / "empty", [])
    with pytest.raises(CliUsageError) as no_index:
        seed_from_external_keys(
            empty,
            root_kind="priconnere_tl",
            stage4=True,
            workflow_configs=load_workflow_configs(),
        )
    assert no_index.value.error_code == "EXTERNAL_INDEX_EMPTY"
    empty.close()


def test_tl_root_fingerprint_uses_sorted_path_hash_framing(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one=two\n")
    (tmp_path / "b.txt").write_bytes(b"three=four\n")
    result = fingerprint_tl_root(tmp_path)
    assert len(result) == 64
    assert result == fingerprint_tl_root(tmp_path)
