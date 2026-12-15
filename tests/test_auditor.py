"""Tests for PriconneRe-TL read-only auditor, reporter, and fix-workpack emission."""

from __future__ import annotations

import json

from mimi.audit.auditor import audit_priconnere_tl
from mimi.audit.reporter import emit_audit_fix_workpacks, write_audit_reports
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary


def test_auditor_detects_defects_and_emits_fix_workpacks(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    text_dir = cfg.tl_text_dir

    # Write a defective file covering all major audit checks
    bad_file = text_dir / "Defects.txt"
    bad_file.write_text(
        "malformed_no_equals\n"
        "\u30c6\u30b9\u30c81=<color=#FF0000>Unescaped equals</color>\n"
        "\u30c6\u30b9\u30c82=<color%3D#FF0000>Unbalanced tag\n"
        "\u30c6\u30b9\u30c83 {0}=Missing placeholder\n"
        "\u30c6\u30b9\u30c84=Half \u304b translated\n"
        "\u30c6\u30b9\u30c85=Some line TL Note: oops\n"
        "\u30ad\u30e3\u30eb\u3067\u3059=This is Karyl\n"
        'r:"^HP (\\d+)$"="HP $2"\n'
        "\u3042\u3042\u3042\n\u3044\u3044\u3044=Wait: this has literal newline?\n",
        encoding="utf-8",
    )
    # 4-form collision & conflicting duplicate against Common.txt
    (text_dir / "DupTest.txt").write_text(
        "\u30dd\u30fc\u30b7\u30e7\u30f3=Different Potion\n"
        "\u3042\u3042\u3042  \\n  \u3044\u3044\u3044=Line B\n",
        encoding="utf-8",
    )

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        rep = audit_priconnere_tl(
            tl_text_dir=text_dir,
            glossary=glossary,
            val_config=cfg.validation,
            store=store,
        )
        cats = set(rep.counts_by_category.keys())
        assert {
            "SYNTAX_MALFORMED",
            "UNESCAPED_EQUALS_RHS",
            "UNBALANCED_TAGS",
            "PLACEHOLDER_MISMATCH",
            "JP_LEAK_IN_VALUE",
            "TL_NOTE_LEAK",
            "GLOSSARY_VIOLATION",
            "REGEX_CAPTURE_OUT_OF_BOUNDS",
            "DUPLICATE_KEY_CONFLICT",
            "WHITESPACE_4FORM_COLLISION",
        } <= cats
        assert rep.db_coverage

        jpath, mpath = write_audit_reports(rep, cfg.reports_dir)
        assert jpath.is_file() and mpath.is_file()
        assert "PriconneRe-TL Audit Report" in mpath.read_text(encoding="utf-8")

        fix_info = emit_audit_fix_workpacks(rep, cfg.workpack_dir)
        assert fix_info["fix_workpacks_created"] >= 1
        fix_json = cfg.workpack_dir / "workpacks" / "AuditFixes" / "audit_fix_p01.workpack.json"
        assert fix_json.is_file()
        assert json.loads(fix_json.read_text(encoding="utf-8"))["kind"] == "audit_fix"
