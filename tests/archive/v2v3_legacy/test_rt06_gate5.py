import hashlib
import json
import sqlite3

import pytest

from mimi import cli
from mimi.audit.auditor import audit_priconnere_tl
from mimi.config import ValidationConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.extract.glossary_v3 import load_glossary_v3
from mimi.extract.glossary_v3_matcher import GlossaryV3Matcher
from mimi.workpack.validator import approve_translations, validate_translation
from mimi.workpack.warning_review import WarningAckError, load_warning_ack, warning_ack_meta_key
from mimi.xuat.exporter import ExportValidationError, build_export_plans
from mimi.xuat.indexer import sync_manual_edits
from mimi.xuat.patterns import PatternRule
from mimi.xuat.rhs_scanner import (
    scan_raw_xuat_line_rhs,
    scan_translation_rhs,
    validate_rich_tag_nesting,
)


def character(**changes):
    return {
        "id": 1920, "category": "character", "jp": "\u30af\u30a6\u30ab",
        "en": "Kuuka", "gender": "F", "pronoun": "she", "gender_status": "verified",
        "mode": "auto", "avoid": ["Kouka"], "enforce": "warning", **changes,
    }


@pytest.fixture
def rt06_glossary(v3_glossary_factory):
    return load_glossary_v3(v3_glossary_factory([
        character(),
        {
            "id": 1921, "category": "character", "jp": "\u7a7a\u82b1",
            "en": "Kuuka", "entity_id": 1920, "surface_role": "alias", "mode": "auto",
            "avoid": ["Kuka"], "enforce": "error",
        },
    ]))


def test_per_entry_avoid_and_minimal_entry(rt06_glossary):
    matched = GlossaryV3Matcher(rt06_glossary).match_occurrence("\u7a7a\u82b1")
    assert {r.entry_id: r.enforce for r in matched.matched_terms[0].avoid_rules} == {
        1920: "warning", 1921: "error",
    }
    entry = {"decoded_jp": "\u7a7a\u82b1", "source_sha256": "a" * 64}
    def validate(text):
        return validate_translation(entry=entry, en_text=text, glossary=rt06_glossary,
                                    val_config=ValidationConfig())
    warning = validate("Kouka")
    assert warning.ok and warning.soft_flags
    assert not warning.errors
    error = validate("Kuka")
    assert not error.ok and any(e.code == "GLOSSARY_FORBIDDEN_SPELLING" for e in error.errors)
    assert validate("Kuuka").is_clean_for_promotion


@pytest.mark.parametrize("text", [
    "[FF0000,00FF00]text[-]",
    "[FF0000FF,00FF00AA][rub:reading]text[/rub][-]",
    "<b>[123456,ABCDEF]text[-]</b>",
])
def test_ngui_nesting(text):
    assert validate_rich_tag_nesting(text, source_text=text).ok
    assert not validate_rich_tag_nesting(text + "[/rub]").ok


def test_ack_drift_and_cleanup(synthetic_env, rt06_glossary, tmp_path):
    cfg, derived, root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=root)
        extract_derived_db(store=store, derived_db_path=derived,
                           schema_path=cfg.extraction_schema_path, glossary=glossary)
        row = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE presence_status='ACTIVE' LIMIT 1"
        ).fetchone()
        eid, sha = row
        store.conn.execute("UPDATE entries SET decoded_jp=? WHERE entry_id=?", ("\u30af\u30a6\u30ab", eid))
        store.conn.commit()
        def put(text):
            store.upsert_translation(entry_id=eid, source_sha256=sha, en_text=text,
                                     status="REVIEWED", origin="test", commit=True,
                                     allow_overwrite_protected=True)
        def approve(ack=False):
            return approve_translations(store=store, entry_ids=[eid], glossary=rt06_glossary,
                                        val_config=ValidationConfig(), ack_warnings=ack)
        put("Kouka")
        assert approve()["blocked"] == 1
        assert approve(True)["warnings_acked"] == 1
        ack = load_warning_ack(store.conn, eid)
        assert ack is not None
        key = warning_ack_meta_key(eid)
        raw = store.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]
        forged = json.loads(raw)
        forged["fingerprint"] = "0" * 64
        store.set_meta(key, json.dumps(forged))
        with pytest.raises(WarningAckError):
            load_warning_ack(store.conn, eid)
        store.set_meta(key, raw)
        put("Kouka returns")
        assert approve()["blocked"] == 1
        put("Kuuka")
        assert approve()["approved"] == 1
        assert load_warning_ack(store.conn, eid) is None
        put("Kouka")
        prov = json.loads(store.conn.execute(
            "SELECT provenance_json FROM snapshots ORDER BY snapshot_id DESC LIMIT 1"
        ).fetchone()[0])
        prov["glossary"] = {
            "profile": "v3-safe-external-1", "schema_version": 3,
            "contract_revision": 1, "sha256": rt06_glossary.sha256,
        }
        store.conn.execute("UPDATE snapshots SET provenance_json=?", (json.dumps(prov),))
        store.conn.commit()
    base = [
        "--workspace-db", str(cfg.workspace_db_path), "--tl-root", str(root),
        "--glossary-profile", "v3-safe-external-1",
        "--glossary-path", str(tmp_path / "glossary_v3.json"),
    ]
    assert cli.main(base + ["approve", "--entry-id", eid, "--ack-warnings"]) == 0
    result = cli.main(base + ["validate", "--status", "APPROVED"])
    assert result == 0
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT status FROM translations WHERE entry_id=?", (eid,)).fetchone()[0] == "APPROVED"
        store.upsert_translation(entry_id=eid, source_sha256=sha, en_text="Kouka returns",
                                 status="APPROVED", origin="test", commit=True,
                                 allow_overwrite_protected=True)
    assert cli.main(base + ["validate", "--status", "APPROVED"]) == 5
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.conn.execute("SELECT status FROM translations WHERE entry_id=?", (eid,)).fetchone()[0] == "APPROVED"


def test_export_validation_and_pattern_guard(synthetic_env):
    cfg, derived, root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=root)
        extract_derived_db(store=store, derived_db_path=derived,
                           schema_path=cfg.extraction_schema_path, glossary=glossary)
        rows = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE source_table='skill_data' "
            "AND field_path IN ('name','description') AND presence_status='ACTIVE'"
        ).fetchall()
        assert rows
        for eid, sha in rows:
            store.upsert_translation(entry_id=eid, source_sha256=sha, en_text="Skill literal",
                                     status="REVIEWED", origin="test", commit=True)
        eid = rows[0][0]
        for payload, code in [
            ("{", "MALFORMED_VALIDATION_JSON"),
            ('{"warning_review":{"required":true,"acknowledged":false}}', "UNACKNOWLEDGED_WARNING_REVIEW"),
        ]:
            store.conn.execute("UPDATE translations SET validation_json=? WHERE entry_id=?", (payload, eid))
            store.conn.commit()
            with pytest.raises(ExportValidationError) as exc:
                build_export_plans(store=store)
            assert code in {v.code for v in exc.value.violations}
        store.conn.execute("UPDATE translations SET validation_json='{}'")
        store.conn.commit()
        rule = PatternRule(rule_id="unsafe", kind="r",
                           pattern="^\\u30b3\\u30b9\\u30e2\\u30d6\\u30eb\\u30fc$",
                           replacement="TL Note: leaked", target_tables=("skill_data",))
        with pytest.raises(ExportValidationError) as exc:
            build_export_plans(store=store, pattern_rules=[rule])
        assert "TL_NOTE_LEAK" in {v.code for v in exc.value.violations}


def test_readonly_audit_and_invalid_utf8(synthetic_env, rt06_glossary):
    cfg, _, _ = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        path = cfg.tl_text_dir / "bad.txt"
        path.write_bytes(b"key=\xff")
        store.conn.execute(
            "INSERT INTO managed_files(rel_path,category,file_sha256,last_run_id,updated_at) "
            "VALUES ('bad.txt','test','old','test','now')"
        )
        store.conn.commit()
        result = sync_manual_edits(store=store, tl_text_dir=cfg.tl_text_dir)
        assert result["files_blocked"] == 1
        assert "invalid UTF-8" in result["blocked_reasons"][0]
    before = hashlib.sha256(cfg.workspace_db_path.read_bytes()).hexdigest()
    conn = sqlite3.connect(cfg.workspace_db_path.as_uri() + "?mode=ro", uri=True)
    try:
        audit_priconnere_tl(tl_text_dir=cfg.tl_text_dir, glossary=rt06_glossary,
                            val_config=ValidationConfig(), ro_conn=conn)
    finally:
        conn.close()
    assert hashlib.sha256(cfg.workspace_db_path.read_bytes()).hexdigest() == before


# Contract reference vectors for raw RHS and TL Note scanning.
@pytest.mark.parametrize("text,expected", [
    ('A=[[G_F_1901]]', 1),
    ('A=[[g_ broken', 1),
    ('A=G_X_1901:odd', 1),
    ('A=G_F_\uff11\uff19\uff10\uff11', 1),
    ('A=xG_F_1901', 0),
    ('A=G_F_190', 0),
    ('A=\xe9G_F_1901\xe9', 1),
    ('A=G_\u212a_1901', 0),
    ('A=\\nG_F_1901', 0),
    ('# A=[[G_F_1901]]', 0),
    ('[[G_F_1901]]=ordinary', 0),
    ('A\\=B=[[G_F_1901]]', 1),
])
def test_contract_raw(text, expected):
    assert len(scan_raw_xuat_line_rhs(text).xu003_matches) == expected


@pytest.mark.parametrize("text,expected", [
    ('TL Note:', True),
    ('TLNote:', True),
    ('tl\tNOTE :', True),
    ('TL\xa0Note:', True),
    ('\xe9TL Note:', False),
    ('_TL Note:', False),
    ('TL Note\uff1a', False),
    ('TL\\nNote:', True),
    ('TL\rNote:', True),
])
def test_contract_note(text, expected):
    assert scan_translation_rhs(text).has_tl_note is expected


