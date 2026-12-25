"""Tests for workpack splitting, workspace env generation, 7-Gate validator, and response import."""

from __future__ import annotations

import json

from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.workpack.env_builder import build_translation_environment
from mimi.workpack.importer import import_responses
from mimi.workpack.splitter import split_workpacks
from mimi.workpack.validator import validate_translation
from mimi.xuat.indexer import index_priconnere_tl


def test_split_env_and_markdown_json_import(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)

        env_res = build_translation_environment(
            workpack_dir=cfg.workpack_dir,
            priconne_tl_root=tl_root,
            glossary=glossary,
        )
        assert (cfg.workpack_dir / "AGENTS.md").is_file()
        assert (cfg.workpack_dir / "GEMINI.md").is_file()
        assert (cfg.workpack_dir / "glossary" / "glossary.json").is_file()
        assert (cfg.workpack_dir / "prompts" / "PARALLEL_WEB_AI_GUIDE.md").is_file()
        assert env_res["glossary_characters"] >= 2

        split_res = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Skills"],
        )
        assert split_res.workpacks_created >= 3
        manifest = json.loads((cfg.workpack_dir / "workpacks" / "MANIFEST.json").read_text(encoding="utf-8"))
        assert manifest["workpack_count"] == split_res.workpacks_created

        # Verify Kyouka Skills prompt embeds Kyouka's voice profile
        kyouka_wps = [w for w in manifest["workpacks"] if "103601" in w["workpack_id"]]
        assert len(kyouka_wps) == 1
        prompt_text = (cfg.workpack_dir / kyouka_wps[0]["prompt_path"]).read_text(encoding="utf-8")
        assert "Character Voice Profile" in prompt_text
        assert "Kyouka" in prompt_text

        # Simulate Web AI pasting fenced Markdown response into responses/<id>.md
        wp_data = json.loads((cfg.workpack_dir / kyouka_wps[0]["json_path"]).read_text(encoding="utf-8"))
        translations = []
        for idx, e in enumerate(wp_data["entries"]):
            if idx == 0:
                # Deliberate JP leak to test FLAGGED path
                translations.append({"entry_id": e["entry_id"], "en": "Bad \u3042 leak"})
            else:
                ph = "".join(e.get("placeholders", []))
                translations.append({"entry_id": e["entry_id"], "en": f"Translated Skill {idx} {ph}".strip()})

        resp_md = cfg.workpack_dir / "responses" / f"{wp_data['workpack_id']}.md"
        resp_md.write_text(
            "Here is the JSON:\n```json\n"
            + json.dumps({"workpack_id": wp_data["workpack_id"], "translations": translations}, indent=2)
            + "\n```\n",
            encoding="utf-8",
        )

        imp = import_responses(
            store=store,
            responses_dir=cfg.workpack_dir / "responses",
            glossary=glossary,
            val_config=cfg.validation,
            promote_clean=True,
        )
        assert imp.files_processed == 1
        assert imp.entries_flagged == 1
        assert imp.entries_passed == len(translations) - 1

        # FLAGGED entry can be re-split cleanly with its validation error attached
        rep = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            statuses=["FLAGGED"],
        )
        assert rep.entries_packed == 1


def test_validator_all_seven_gates(synthetic_env) -> None:
    cfg, _, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)

        base_entry = {
            "entry_id": "e1",
            "category": "HomeScreen",
            "decoded_jp": "\u30ad\u30e3\u30eb\u3055\u3093<color=#FF0000>{0}</color>",
            "source_sha256": "abc123",
            "placeholders_json": json.dumps(["{0}"]),
            "tags_json": json.dumps(["<color=#FF0000>", "</color>"]),
        }

        # Clean valid translation
        ok = validate_translation(
            entry=base_entry,
            en_text="Kyaru-san <color=#FF0000>{0}</color>",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert ok.ok is True

        # Gate 1: empty & source drift
        g1 = validate_translation(
            entry=base_entry,
            en_text="   ",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert not g1.ok and any(f.gate == 1 for f in g1.errors)

        g1_drift = validate_translation(
            entry=base_entry,
            en_text="Kyaru-san <color=#FF0000>{0}</color>",
            glossary=glossary,
            val_config=cfg.validation,
            expected_source_sha="different",
        )
        assert not g1_drift.ok and any(f.code == "SOURCE_DRIFT" for f in g1_drift.errors)

        # Gate 2: lone surrogate codec error
        g2 = validate_translation(
            entry=base_entry,
            en_text="Bad \ud800 <color=#FF0000>{0}</color>",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert not g2.ok and any(f.gate == 2 for f in g2.errors)

        # Gate 3: placeholder + tag mismatch
        g3 = validate_translation(
            entry=base_entry,
            en_text="Kyaru-san missing placeholder",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert not g3.ok and {f.code for f in g3.errors} >= {"PLACEHOLDER_MISMATCH", "TAG_MISMATCH"}

        # Gate 4: JP leak
        g4 = validate_translation(
            entry=base_entry,
            en_text="Kyaru-san \u304b <color=#FF0000>{0}</color>",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert not g4.ok and any(f.code == "JP_LEAK" for f in g4.errors)

        # Gate 5: Glossary forbidden spelling + TL Note leak
        g5 = validate_translation(
            entry=base_entry,
            en_text="Karyl-san TL Note: test <color=#FF0000>{0}</color>",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert not g5.ok and {f.code for f in g5.errors} >= {
            "GLOSSARY_FORBIDDEN_SPELLING",
            "TL_NOTE_LEAK",
        }

        # Gate 6: Dialogue length & line count soft warnings
        long_entry = {**base_entry, "decoded_jp": "\u3042", "placeholders_json": "[]", "tags_json": "[]"}
        g6 = validate_translation(
            entry=long_entry,
            en_text="A" * 70 + "\nL2\nL3\nL4",
            glossary=glossary,
            val_config=cfg.validation,
        )
        assert g6.ok is True
        assert {w.code for w in g6.warnings} >= {"TOO_MANY_LINES", "LINE_TOO_LONG"}
