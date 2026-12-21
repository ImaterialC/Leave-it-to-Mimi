"""Focused Phase 6 regression coverage for codec, ownership, and CLI contracts."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest

import mimi.db.store as store_module
import mimi.xuat.archiver as archiver_module
import mimi.xuat.exporter as exporter_module
from mimi.cli import build_parser
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.workpack.importer import import_responses
from mimi.workpack.splitter import split_workpacks
from mimi.xuat.archiver import list_archive_runs, undo_run
from mimi.xuat.codec import (
    dotnet_regex_escape,
    format_xuat_regex_line,
    parse_xuat_line,
    unescape_xuat_field,
)
from mimi.xuat.exporter import build_export_plans, export_translations
from mimi.xuat.indexer import index_priconnere_tl
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import ExportConflictError
from mimi.xuat.patterns import (
    SKILL_NUMBER_CAPTURE,
    PatternRule,
    build_skill_action_regex,
    load_pattern_rules,
    preflight_pattern_rules,
)
from mimi.xuat.seeder import seed_from_corpus
from mimi.xuat.simulator import simulate_xuat_load


def test_rapid_exports_have_windows_safe_run_ids_and_same_second_lifo(synthetic_env, monkeypatch) -> None:
    cfg, derived_db, tl_root = synthetic_env
    fixed_time = "2026-12-16T00:00:00+00:00"
    monkeypatch.setattr(store_module, "utc_now_iso", lambda: fixed_time)
    monkeypatch.setattr(archiver_module, "utc_now_iso", lambda: fixed_time)
    monkeypatch.setattr(exporter_module, "utc_now_iso", lambda: fixed_time)

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store, derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path, glossary=glossary,
        )
        store.conn.execute("UPDATE translations SET status='REVIEWED'")
        store.conn.commit()
        # Exercise LIFO with actual output. Empty exports no longer create runs.
        row = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE category='Items' LIMIT 1"
        ).fetchone()
        store.upsert_translation(entry_id=row["entry_id"], source_sha256=row["source_sha256"],
                                 en_text="Reviewed item", status="REVIEWED", origin="human", commit=True)

        common = dict(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True,
        )
        first = export_translations(**common)
        second = export_translations(**common)

        assert first.run_id != second.run_id
        for result in (first, second):
            assert re.fullmatch(r"[A-Za-z0-9_-]+", result.run_id)
            run_dir = cfg.archive_dir / result.run_id
            manifest_path = run_dir / "manifest.json"
            assert run_dir.is_dir() and manifest_path.is_file()
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert manifest["run_id"] == result.run_id

        runs = list_archive_runs(store)
        assert [row["run_id"] for row in runs[:2]] == [second.run_id, first.run_id]
        with pytest.raises(RuntimeError, match="LIFO undo guard"):
            undo_run(store=store, tl_text_dir=cfg.tl_text_dir, run_id=first.run_id)
        assert undo_run(store=store, tl_text_dir=cfg.tl_text_dir)["run_id"] == second.run_id
        assert undo_run(store=store, tl_text_dir=cfg.tl_text_dir)["run_id"] == first.run_id


def test_texthelper_comment_equals_and_backslash_parity() -> None:
    inline = parse_xuat_line(r"Key=Value // trailing comment", 1)
    assert inline.kind == "entry"
    assert inline.decoded_key == "Key" and inline.decoded_value == "Value "

    for kind in ("r", "sr"):
        line = format_xuat_regex_line(kind, r"^A=B\\d+$", r"X=Y $1")
        assert "\\\"" not in line
        assert line.endswith("=X\\=Y $1")
        parsed = parse_xuat_line(line, 1)
        assert parsed.kind == "regex"
        assert parsed.decoded_key == r"^A=B\\d+$"
        assert parsed.decoded_value == "X=Y $1"
        quoted = format_xuat_regex_line(kind, r"^Q (\d+)$", 'Grants "Fury" $1')
        assert quoted.endswith('="Grants "Fury" $1"')
        parsed_q = parse_xuat_line(quoted, 1)
        assert parsed_q.kind == "regex"
        assert parsed_q.decoded_value == 'Grants "Fury" $1'

    decoded, _ = unescape_xuat_field(r"tab=\t unknown=\q regex=\d quote=\""
    )
    assert decoded == r"tab=\t unknown=\q regex=\d quote=\""
    decoded, _ = unescape_xuat_field(r"path=\\server")
    assert decoded == r"path=\server"


def test_percent3d_is_codec_escape_and_raw_hazard_is_detected() -> None:
    literal = parse_xuat_line("A%3DB=Value%3D1", 1)
    assert literal.kind == "entry"
    assert literal.decoded_key == "A=B"
    assert literal.decoded_value == "Value=1"
    assert literal.has_percent3d_escape
    assert not literal.has_percent3d_hazard
    assert unescape_xuat_field("100%3d") == ("100%3d", False)


def test_dotnet_literal_escape_and_skill_number_regex_rules() -> None:
    assert dotnet_regex_escape("a.b#c\nd") == r"a\.b\#c\nd"
    line = build_skill_action_regex("Damage {0} then {0}", "Hit {0} and {0}9")
    assert line is not None
    parsed = parse_xuat_line(line, 1)
    assert parsed.kind == "regex"
    assert parsed.decoded_value == "Hit $1 and ${1}9"
    assert re.search(r"\\1", parsed.decoded_key)
    assert SKILL_NUMBER_CAPTURE == r"(\d+(?:\.\d+)?)"
    assert re.fullmatch(SKILL_NUMBER_CAPTURE, "1234")
    assert re.fullmatch(SKILL_NUMBER_CAPTURE, "12.5")
    assert not re.fullmatch(SKILL_NUMBER_CAPTURE, "1,234")
    multiline = build_skill_action_regex("Line 1\nLine {0}", "Line")
    assert multiline is not None
    parsed_default = parse_xuat_line(multiline, 1)
    assert parsed_default.kind == "regex"
    assert re.search(parsed_default.decoded_key, "Line 1Line 100")
    assert not re.search(parsed_default.decoded_key, "Line 1\nLine 100")
    wrapped = build_skill_action_regex("Line 1\nLine {0}", "Line", allow_vertical_wrap=True)
    assert wrapped is not None
    parsed_wrapped = parse_xuat_line(wrapped, 1)
    assert parsed_wrapped.kind == "regex"
    assert "\\n?" in parsed_wrapped.decoded_key
    assert re.search(parsed_wrapped.decoded_key, "Line 1Line 100")
    assert re.search(parsed_wrapped.decoded_key, "Line 1\nLine 100")
    assert build_skill_action_regex("\u3000{0}\n{1}", "Bare numbers") is None


def test_simulator_duplicate_regex_original_is_first_wins(tmp_path: Path) -> None:
    text_dir = tmp_path / "Text"
    managed_units = text_dir / "0_MasterDB" / "Units"
    managed_units.mkdir(parents=True)
    (text_dir / "A.txt").write_text('r:"^same$"=first\nShared=unmanaged\n', encoding="utf-8")
    (text_dir / "Z.txt").write_text('r:"^same$"=second\nShared=unmanaged-z\n', encoding="utf-8")
    shared = text_dir / "0_MasterDB" / "Z_Shared.txt"
    shared.write_text("Shared=managed-shared\n", encoding="utf-8")
    unit = managed_units / "Unit_1.txt"
    unit.write_text('r:"^same$"=managed\nShared=managed-unit\n', encoding="utf-8")
    state = simulate_xuat_load(text_dir)
    assert len(state.registered_regexes) == 1
    assert state.blocked_regexes
    assert state.registered_regexes["r:^same$"][1] == "second"
    assert state.exact_map["Shared"][0] == "managed-unit"
    assert state.exact_map["Shared"][1] == "0_MasterDB/Units/Unit_1.txt"
    assert any(blocked[2] == "0_MasterDB/Units/Unit_1.txt" for blocked in state.blocked_regexes)


def test_removed_paid_runner_references_are_absent() -> None:
    root = Path(__file__).resolve().parents[1]
    paths = [root / "src", root / "tests", root / "config", root / "README.md", root / "mimi.bat"]
    forbidden = ["OpenAI" + "CompatBackend", "MIMI" + "_API_", "--backend" + " api", "_" + "legacy"]
    hits: list[str] = []
    for path in paths:
        files = path.rglob("*") if path.is_dir() else [path]
        for file in files:
            if not file.is_file() or ".git" in file.parts:
                continue
            try:
                text = file.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for token in forbidden:
                if token in text:
                    hits.append(f"{file.relative_to(root)}:{token}")
    assert not hits


def test_refactor_cli_flags_and_global_flag_order() -> None:
    parser = build_parser()
    args = parser.parse_args(["--json", "--workspace-db", "verify.db", "export", "--min-status", "SEEDED", "--dry-run"])
    assert args.as_json and args.workspace_db == "verify.db"
    assert args.command == "export" and args.dry_run and args.retire_duplicates == "none"
    staged = parser.parse_args(["export", "--stage", "--retire-duplicates", "all"])
    assert staged.stage and staged.retire_duplicates == "all"
    effective = parser.parse_args(["effective-map", "--staged"])
    assert effective.command == "effective-map" and effective.staged
    for command in ("split", "export", "effective-map", "run", "finish"):
        args = parser.parse_args([command, "--include-skill-action-regex"])
        assert args.include_skill_action_regex
    assert set(parser._subparsers._group_actions[0].choices["run"]._option_string_actions["--backend"].choices) == {"prepare", "agent-cli"}


def test_skill_action_regex_is_opt_in_for_split_export_and_simulation(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(
            store=store, derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path, glossary=glossary,
        )
        index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)
        seed_from_corpus(store)
        skill_regex_row = store.conn.execute(
            "SELECT entry_id FROM entries WHERE source_table='skill_action' AND export_mode='skill_action_regex' LIMIT 1"
        ).fetchone()
        assert skill_regex_row is not None
        regex_entry_id = str(skill_regex_row["entry_id"])

        split_default = split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
            split_config=cfg.split, categories=["Skills"],
        )
        manifest = json.loads(Path(split_default.manifest_path).read_text(encoding="utf-8"))
        assert split_default.skipped_skill_action_regex > 0
        assert any("--include-skill-action-regex" in warning for warning in split_default.warnings)
        assert manifest["skipped_skill_action_regex"] == split_default.skipped_skill_action_regex
        assert manifest["warnings"] == split_default.warnings
        assert store.conn.execute(
            "SELECT 1 FROM entries WHERE entry_id=? AND export_mode='skill_action_regex'", (regex_entry_id,)
        ).fetchone() is not None
        assert store.conn.execute(
            "SELECT 1 FROM translations t JOIN entries e USING(entry_id) "
            "WHERE e.source_table='skill_data' AND e.field_path IN ('name','description') "
            "AND t.status='SEEDED' LIMIT 1"
        ).fetchone() is not None

        split_opt_in = split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
            split_config=cfg.split, categories=["Skills"], include_skill_action_regex=True,
        )
        assert split_opt_in.skipped_skill_action_regex == 0
        assert store.conn.execute(
            "SELECT 1 FROM workpack_items WHERE entry_id=?", (regex_entry_id,)
        ).fetchone() is not None

        regex_rows = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE source_table='skill_action' "
            "AND export_mode='skill_action_regex' AND presence_status='ACTIVE'"
        ).fetchall()
        assert regex_rows
        for row in regex_rows:
            store.upsert_translation(
                entry_id=str(row["entry_id"]), source_sha256=str(row["source_sha256"]),
                en_text="Translated skill {0}", status="REVIEWED", origin="test", commit=True,
            )
        curated = PatternRule(
            rule_id="test_curated_skill", kind="r", pattern="^\\u30b3\\u30b9\\u30e2\\u30d6\\u30eb\\u30fc$",
            replacement="Curated skill", target_tables=("skill_data",),
        )
        literal_rows = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE source_table='skill_data' "
            "AND field_path IN ('name','description') AND presence_status='ACTIVE'"
        ).fetchall()
        for row in literal_rows:
            store.upsert_translation(
                entry_id=str(row["entry_id"]), source_sha256=str(row["source_sha256"]),
                en_text="Skill literal", status="REVIEWED", origin="test", commit=True,
            )

        plans, _skipped, warnings, _ownership = build_export_plans(
            store=store, min_status="REVIEWED", pattern_rules=[curated],
        )
        combined = "\n".join(plan.content for plan in plans)
        assert "skill_action_regex" in " ".join(warnings)
        assert "--include-skill-action-regex" in " ".join(warnings)
        assert "Curated skill" in combined
        assert "Skill literal" in combined
        assert "Translated skill" not in combined

        dry_export = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", dry_run=True,
        )
        stage_export = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", stage=True,
        )
        apply_export = export_translations(
            store=store, tl_root=tl_root, tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir, archive_dir=cfg.archive_dir,
            min_status="REVIEWED", apply_to_tl=True,
        )
        for result in (dry_export, stage_export, apply_export):
            assert any("--include-skill-action-regex" in warning for warning in result.warnings)
        assert dry_export.dry_run and not dry_export.applied and not dry_export.staged
        assert stage_export.staged and not stage_export.applied
        assert apply_export.applied and not apply_export.staged
        for output in (cfg.staging_dir / "0_MasterDB", cfg.tl_text_dir / "0_MasterDB"):
            if output.is_dir():
                assert not any(
                    line.startswith(("r:", "sr:"))
                    for path in output.rglob("*.txt")
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if "skill_action" in str(path)
                )

        opt_in_plans, _skipped, _warnings, _ownership = build_export_plans(
            store=store, min_status="REVIEWED", pattern_rules=[curated],
            include_skill_action_regex=True,
        )
        opt_in_combined = "\n".join(plan.content for plan in opt_in_plans)
        assert "Translated skill $1" in opt_in_combined
        overlay = {plan.rel_path: plan.content for plan in opt_in_plans}
        simulated = simulate_xuat_load(cfg.tl_text_dir, overlay_files=overlay)
        assert any(
            rep == "Translated skill $1"
            for _kind, rep, _rel, _ln in simulated.registered_regexes.values()
        )


def test_chara_story_regex_requires_ascii_numbers_and_group1_dictionary(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    conn = sqlite3.connect(derived_db)
    try:
        conn.execute(
            "UPDATE chara_story_status SET unlock_story_name=? WHERE story_id=1036001",
            ("\u30ad\u30e7\u30a6\u30ab\u306e\u30a8\u30d4\u30bd\u30fc\u30c9\u7b2c1\u8a71",),
        )
        conn.execute(
            "INSERT INTO chara_story_status(story_id, chara_id_1, unlock_story_name) VALUES (?,?,?)",
            (1036002, 1036, "\u30ad\u30e7\u30a6\u30ab\u306e\u30a8\u30d4\u30bd\u30fc\u30c9\u7b2c\uff11\u8a71"),
        )
        conn.commit()
    finally:
        conn.close()
    (cfg.tl_text_dir / "Dictionary.txt").write_text("\u30ad\u30e7\u30a6\u30ab=Kyouka\n", encoding="utf-8")
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(store=store, derived_db_path=derived_db, schema_path=cfg.extraction_schema_path, glossary=glossary)
        index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir)
        known = {
            str(row[0]) for row in store.conn.execute(
                "SELECT DISTINCT form_trim_collapsed_sha FROM tl_corpus_entries"
            )
        }
        rules = load_pattern_rules(cfg.pattern_rules_path)
        rule = next(item for item in rules if item.rule_id == "chara_story_episode")
        result = preflight_pattern_rules(store=store, rules=[rule], known_literal_shas=known)
        ascii_entry = store.conn.execute(
            "SELECT entry_id FROM entries WHERE source_table='chara_story_status' AND record_key='story_id=1036001' AND presence_status='ACTIVE'"
        ).fetchone()[0]
        fullwidth_entry = store.conn.execute(
            "SELECT entry_id FROM entries WHERE source_table='chara_story_status' AND record_key='story_id=1036002' AND presence_status='ACTIVE'"
        ).fetchone()[0]
        assert result.covered_entry_ids.get(ascii_entry) == "chara_story_episode"
        assert fullwidth_entry not in result.covered_entry_ids


def test_global_four_form_conflict_gate_fails_export_planning(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(store=store, derived_db_path=derived_db, schema_path=cfg.extraction_schema_path, glossary=glossary)
        rows = store.conn.execute(
            "SELECT entry_id, source_sha256, decoded_jp FROM entries WHERE source_table IN ('unit_data','unit_comments') AND presence_status='ACTIVE' LIMIT 2"
        ).fetchall()
        assert len(rows) == 2
        canonical = str(rows[0]["decoded_jp"])
        first_sha = compute_four_forms(canonical).trimmed_collapsed_sha
        store.conn.execute(
            "UPDATE entries SET decoded_jp=?, key_collapsed_sha=? WHERE entry_id=?",
            (canonical, first_sha, rows[1]["entry_id"]),
        )
        store.conn.commit()
        for idx, row in enumerate(rows):
            store.upsert_translation(
                entry_id=str(row["entry_id"]), source_sha256=str(row["source_sha256"]),
                en_text=f"Different {idx}", status="REVIEWED", origin="test", commit=True,
            )
        try:
            build_export_plans(store=store, min_status="REVIEWED")
        except ExportConflictError:
            pass
        else:
            raise AssertionError("divergent translations for a canonical four-form key must block export")


def test_workpack_canonical_dedup_import_propagates_to_linked_entries(synthetic_env) -> None:
    cfg, derived_db, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        extract_derived_db(store=store, derived_db_path=derived_db, schema_path=cfg.extraction_schema_path, glossary=glossary)
        split = split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
            split_config=cfg.split, categories=["Character"], pattern_rules_path=cfg.pattern_rules_path,
        )
        assert split.workpacks_created > 0
        rows = store.conn.execute(
            "SELECT workpack_id, entry_id, linked_entries_json FROM workpack_items WHERE linked_entries_json != '[]'"
        ).fetchall()
        linked_row = next(row for row in rows if len(json.loads(row["linked_entries_json"])) > 1)
        linked = json.loads(linked_row["linked_entries_json"])
        response = cfg.workpack_dir / "responses" / f"{linked_row['workpack_id']}.json"
        response.write_text(json.dumps({"workpack_id": linked_row["workpack_id"], "translations": [{"entry_id": linked_row["entry_id"], "en": "Kyouka"}]}), encoding="utf-8")
        imported = import_responses(
            store=store, responses_dir=response.parent, glossary=glossary,
            val_config=cfg.validation, promote_clean=True,
        )
        assert imported.entries_imported >= len(linked)
        for target in linked:
            translation = store.conn.execute("SELECT en_text FROM translations WHERE entry_id=?", (target["entry_id"],)).fetchone()
            assert translation is not None and translation["en_text"] == "Kyouka"
