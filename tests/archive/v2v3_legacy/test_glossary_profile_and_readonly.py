"""Focused synthetic tests for M-GCV3-01C (RT-02): profile selection, fail-closed guards, and v3 read-only MasterDB coverage."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from mimi import cli
from mimi.config import (
    GLOSSARY_PROFILE_V2,
    GLOSSARY_PROFILE_V3,
    load_config,
    repo_root,
)
from mimi.db.store import WorkspaceStore
from mimi.extract.glossary_sync import (
    GlossaryProfileError,
    GlossarySchemaError,
    load_and_sync_glossary,
    load_glossary_bundle,
    validate_glossary_against_db,
)
from mimi.extract.glossary_v3 import GlossaryV3Error
from mimi.extract.glossary_v3_coverage import validate_glossary_v3_against_db
from mimi.extract.readonly import DatabaseSafetyError, detect_sidecars, sha256_file
from mimi.extract.relations import build_relation_graph
from mimi.runner.pipeline import run_finish_pipeline, run_full_pipeline
from mimi.xuat.exporter import export_translations
from mimi.xuat.indexer import index_priconnere_tl


def _make_v3_glossary_dict() -> dict[str, Any]:
    """Build a compact synthetic schema-v3 glossary compliant with v3-safe-external-1."""
    return {
        "$schema": "./glossary.schema.json",
        "schema_version": 3,
        "meta": {
            "role": "Synthetic RT-02 test glossary",
            "updated_at": "2026-12-18",
            "policy": {"note": "synthetic only"},
            "id_ranges": {
                "character": [1000, 1999],
                "nickname_or_title": [2000, 2999],
                "guild": [3000, 3999],
                "term_or_location": [4000, 4999],
                "variant": [5000, 5999],
            },
            "placeholder": {
                "template": "[[G_{tag}_{id}]]",
                "slotted_template": "[[G_{tag}_{id}:{slot}]]",
                "tags": ["F", "M", "PL", "IT", "U"],
                "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
                "leak_regex": (
                    r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
                    r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
                ),
            },
        },
        "entries": [
            {
                "id": 1001,
                "category": "character",
                "jp": "\u30ad\u30e7\u30a6\u30ab",
                "en": "Kyouka",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1002,
                "category": "character",
                "jp": "\u30de\u30db",
                "en": "Maho",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1003,
                "category": "character",
                "jp": "\u30b3\u30e9\u30dc\u52c7\u8005",
                "en": "Collab Hero",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1004,
                "category": "character",
                "jp": "\u30b9\u30ab\u30eb\u30d5\u30a1\u30fc\u30b6\u30fc",
                "en": "Skull Father",
                "gender": "M",
                "pronoun": "he",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1005,
                "category": "character",
                "jp": "\u30df\u30e9",
                "en": "Mira",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1006,
                "category": "character",
                "jp": "\u30df\u30e9",
                "en": "Mira",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 3001,
                "category": "guild",
                "jp": "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb",
                "en": "Little Lyrical",
                "mode": "prompt_only",
            },
            {
                "id": 3002,
                "category": "guild",
                "jp": "\u738b\u5bae\u9a0e\u58eb\u56e3\uff08NIGHTMARE\uff09",
                "aliases_jp": ["\u738b\u5bae\u9a0e\u58eb\u56e3\u30fcNIGHTMARE\u30fc"],
                "en": "Nightmare",
                "mode": "prompt_only",
            },
            {
                "id": 5001,
                "category": "variant",
                "jp": "\u30cf\u30ed\u30a6\u30a3\u30f3",
                "en": "Halloween",
                "mode": "scoped",
            },
            {
                "id": 5002,
                "category": "variant",
                "jp": "\u30ac\u30eb\u30d1\u30f3",
                "en": "GuP",
                "mode": "scoped",
            },
            {
                "id": 5003,
                "category": "variant",
                "jp": "\u30ab\u30d5\u30a7",
                "en": "Caf\u00e9",
                "mode": "scoped",
            },
        ],
        "unit_overrides": {
            "139301": {
                "entry_id": 1002,
                "variant_entry_id": 5002,
                "display_en": "Maho (GuP)",
                "base_en": "Maho",
                "variant_en": "GuP",
                "notes": "Synthetic collab override distinct from Priconne Maho.",
            }
        },
        "non_playable_units": {
            "427101": {
                "entry_id": 1004,
                "display_en": "Skull Father",
                "notes": "Synthetic non-playable NPC unit.",
            }
        },
        "honorifics": {
            "policy": "Preserve honorifics.",
            "suffix_lexeme_excludes": [],
            "standalone_or_kinship": [],
            "suffixes": [
                {"slot": "san", "jp": ["\u3055\u3093"], "en": "-san"},
                {"slot": "kun", "jp": ["\u304f\u3093"], "en": "-kun"},
                {"slot": "chan", "jp": ["\u3061\u3083\u3093"], "en": "-chan"},
                {"slot": "sama", "jp": ["\u3055\u307e"], "en": "-sama"},
                {"slot": "senpai", "jp": ["\u305b\u3093\u3071\u3044"], "en": "-senpai"},
                {"slot": "sensei", "jp": ["\u305b\u3093\u305b\u3044"], "en": "-sensei"},
                {"slot": "dono", "jp": ["\u6bbf"], "en": "-dono"},
                {"slot": "han", "jp": ["\u306f\u3093"], "en": "-han"},
                {"slot": "tan", "jp": ["\u305f\u3093"], "en": "-tan"},
                {"slot": "cchi", "jp": ["\u3063\u3061"], "en": "-cchi"},
            ],
        },
        "character_voices": [],
        "guardrails": {
            "protected_contexts": ["skill"],
            "forbidden_rhs_patterns": [
                {
                    "id": "TL_NOTE_LEAK",
                    "pattern": r"\bTL\s*Note\s*:",
                    "reason": "No translator notes on RHS.",
                }
            ],
        },
    }


def _write_v3_glossary(path: Path, data: dict[str, Any] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _make_v3_glossary_dict() if data is None else data
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _create_graph_evidence_db(
    db_path: Path,
    *,
    include_unresolved_playable: bool = False,
    include_unknown_variant: bool = False,
    include_missing_guild: bool = False,
    omit_unit_profile: bool = False,
    omit_unit_data_comment: bool = False,
    empty_unit_data: bool = False,
    zero_playable: bool = False,
) -> Path:
    """Create a synthetic MasterDB testing graph playability, collabs > 200000, low-ID dummies, overrides, and guilds."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        if omit_unit_data_comment:
            conn.execute(
                "CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY, unit_name TEXT, kana TEXT)"
            )
        else:
            conn.execute(
                "CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY, unit_name TEXT, comment TEXT, kana TEXT)"
            )
        if not omit_unit_profile:
            conn.execute(
                "CREATE TABLE unit_profile (unit_id INTEGER PRIMARY KEY, guild TEXT, unit_name TEXT)"
            )
        conn.execute("CREATE TABLE unit_comments (id INTEGER PRIMARY KEY, unit_id INTEGER, description TEXT)")
        conn.execute("CREATE TABLE room_unit_comments (id INTEGER PRIMARY KEY, unit_id INTEGER, description TEXT)")
        conn.execute("CREATE TABLE unit_background (unit_id INTEGER PRIMARY KEY, unit_name TEXT)")
        conn.execute("CREATE TABLE unit_skill_data (unit_id INTEGER PRIMARY KEY, union_burst INTEGER)")

        if not empty_unit_data and not omit_unit_data_comment:
            unit_rows = [
                # Standard playable via unit_profile
                (103601, "\u30ad\u30e7\u30a6\u30ab", "Mage", "\u304d\u3087\u3046\u304b"),
                # Variant playable via unit_comments (with ASCII-folded stem check)
                (110701, "\u30ad\u30e7\u30a6\u30ab\uff08\u30ab\u30d5\u30a7\uff09", "Cafe mage", "\u304d\u3087\u3046\u304b"),
                # Playable unit_override (distinct collab identity)
                (139301, "\u30de\u30db\uff08\u30ac\u30eb\u30d1\u30f3\uff09", "Tank commander", "\u307e\u307b"),
                # Playable collab OUTSIDE legacy uid<200000 threshold via skill+comment
                (405101, "\u30b3\u30e9\u30dc\u52c7\u8005", "Playable collab comment", "\u3053\u3089\u307c"),
                # Playable collab OUTSIDE threshold via unit_background qualified suffix 31
                (405201, "\u30df\u30e9", "", "\u307f\u3089"),
                # Playable collab OUTSIDE threshold via room_unit_comments qualified suffix 02
                (405301, "\u30ad\u30e7\u30a6\u30ab\uff08\u30cf\u30ed\u30a6\u30a3\u30f3\uff09", "", "\u304d\u3087\u3046\u304b"),
                # NON-PLAYABLE low-ID dummy (< 200000) in unit_skill_data with EMPTY comment
                (193001, "\u8b0e\u306e\u53ec\u559a\u7363\uff08\u8a66\u4f5c\uff09", "   ", "\u306a\u305e"),
                # NON-PLAYABLE NPC mapped in non_playable_units (exact label, no suffix append)
                (427101, "\u30b9\u30ab\u30eb\u30d5\u30a1\u30fc\u30b6\u30fc\uff08\u30cf\u30ed\u30a6\u30a3\u30f3\uff09", "", "\u3059\u304b\u308b"),
            ]
            if include_unresolved_playable:
                unit_rows.append((409901, "\u672a\u767b\u9332\u30b3\u30e9\u30dc", "Playable unknown", ""))
            if include_unknown_variant:
                unit_rows.append(
                    (119901, "\u30ad\u30e7\u30a6\u30ab\uff08\u672a\u767b\u9332\u8863\u88c5\uff09", "Unknown var", "")
                )

            conn.executemany(
                "INSERT INTO unit_data(unit_id, unit_name, comment, kana) VALUES (?, ?, ?, ?)",
                unit_rows,
            )

            if not zero_playable:
                if not omit_unit_profile:
                    profile_rows = [
                        (103601, "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "\u30ad\u30e7\u30a6\u30ab"),
                        # Guild matched via aliases_jp
                        (139301, "\u738b\u5bae\u9a0e\u58eb\u56e3\u30fcNIGHTMARE\u30fc", "\u30de\u30db"),
                        # Sentinel guild skipped
                        (110701, "-", "\u30ad\u30e7\u30a6\u30ab"),
                    ]
                    if include_missing_guild:
                        profile_rows.append((405101, "\u672a\u767b\u9332\u30ae\u30eb\u30c9", "\u30b3\u30e9\u30dc\u52c7\u8005"))
                    conn.executemany(
                        "INSERT INTO unit_profile(unit_id, guild, unit_name) VALUES (?, ?, ?)",
                        profile_rows,
                    )
                conn.execute(
                    "INSERT INTO unit_comments(id, unit_id, description) VALUES (1, 110701, 'hi')"
                )
                # Qualified suffix 31 in unit_background -> marks 405201 playable
                conn.execute(
                    "INSERT INTO unit_background(unit_id, unit_name) VALUES (405231, '\u30df\u30e9')"
                )
                # Qualified suffix 02 in room_unit_comments -> marks 405301 playable
                conn.execute(
                    "INSERT INTO room_unit_comments(id, unit_id, description) VALUES (1, 405302, 'room')"
                )
                # unit_skill_data entries: 405101 has comment (playable), 193001 has blank comment (non-playable!)
                skill_rows = [(405101, 1001), (193001, 1002)]
                if include_unresolved_playable:
                    skill_rows.append((409901, 1003))
                if include_unknown_variant:
                    skill_rows.append((119901, 1004))
                conn.executemany(
                    "INSERT INTO unit_skill_data(unit_id, union_burst) VALUES (?, ?)",
                    skill_rows,
                )

        conn.commit()
    finally:
        conn.close()
    return db_path


def test_config_profile_default_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = repo_root()
    monkeypatch.delenv("MIMI_GLOSSARY_PROFILE", raising=False)
    monkeypatch.delenv("MIMI_GLOSSARY_PATH", raising=False)

    # 1. Default config pins v2
    cfg_default = load_config(project_root=root)
    assert cfg_default.glossary_profile == GLOSSARY_PROFILE_V2

    # 2. --config JSON overrides default
    cfg_file = tmp_path / "override.json"
    cfg_file.write_text(
        json.dumps({"glossary_profile": GLOSSARY_PROFILE_V3, "glossary_path": str(tmp_path / "g.json")}),
        encoding="utf-8",
    )
    cfg_from_file = load_config(project_root=root, config_path=cfg_file)
    assert cfg_from_file.glossary_profile == GLOSSARY_PROFILE_V3
    assert cfg_from_file.glossary_path == tmp_path / "g.json"

    # 3. Env overrides config file
    monkeypatch.setenv("MIMI_GLOSSARY_PROFILE", GLOSSARY_PROFILE_V2)
    cfg_from_env = load_config(project_root=root, config_path=cfg_file)
    assert cfg_from_env.glossary_profile == GLOSSARY_PROFILE_V2

    # 4. CLI/explicit overrides win over env
    cfg_from_override = load_config(
        project_root=root,
        config_path=cfg_file,
        overrides={"glossary_profile": GLOSSARY_PROFILE_V3},
    )
    assert cfg_from_override.glossary_profile == GLOSSARY_PROFILE_V3


def test_validate_glossary_v2_default_and_explicit_is_read_only(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg, derived_db, tl_root = synthetic_env
    absent_ws = tmp_path / "never_created_v2" / "mimi.db"
    before_sha = sha256_file(derived_db)

    # Default profile (omitted -> v2)
    rc_default = cli.main(
        [
            "--json",
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    out_default = json.loads(capsys.readouterr().out)
    assert rc_default == 0
    assert out_default["ok"] is True
    assert out_default["profile"] == GLOSSARY_PROFILE_V2
    assert out_default["schema_version"] == 2
    assert not absent_ws.exists()
    assert not absent_ws.parent.exists()

    # Explicit --glossary-profile v2
    rc_explicit = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V2,
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    out_explicit = json.loads(capsys.readouterr().out)
    assert rc_explicit == 0
    assert out_explicit["ok"] is True
    assert out_explicit["profile"] == GLOSSARY_PROFILE_V2
    assert not absent_ws.exists()
    assert sha256_file(derived_db) == before_sha
    assert detect_sidecars(derived_db) == []


def test_validate_glossary_v3_read_only_graph_evidence_and_provenance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    db_path = _create_graph_evidence_db(tmp_path / "master_cdb_derived.db")
    absent_ws = tmp_path / "never_created_v3" / "mimi.db"

    expected_glossary_sha = sha256_file(v3_path)
    expected_db_sha = sha256_file(db_path)

    rc = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(db_path),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["ok"] is True
    assert payload["status"] == "ok"
    assert payload["scope"] == "read_only_masterdb_coverage_only"
    assert payload["profile"] == GLOSSARY_PROFILE_V3
    assert payload["schema_version"] == 3
    assert payload["contract_revision"] == 1
    assert payload["snapshot"]["sha256"] == expected_glossary_sha
    assert payload["source_db"]["db_sha256"] == expected_db_sha
    assert payload["source_db"]["read_only_mode"] == "ro_immutable_query_only"

    # Read-only guarantees: no workspace creation, no DB mutation, no sidecars
    assert not absent_ws.exists()
    assert not absent_ws.parent.exists()
    assert sha256_file(db_path) == expected_db_sha
    assert detect_sidecars(db_path) == []

    # Graph playability parity: 6 playable units (including collabs 405101/405201/405301 > 200000),
    # 2 non-playable rows (including low-ID dummy 193001 < 200000 and NPC 427101)
    counts = payload["counts"]
    assert counts["unit_data_total"] == 8
    assert counts["playable_units_total"] == 6
    assert counts["playable_units_resolved"] == 6
    assert counts["playable_units_unresolved"] == 0
    assert counts["non_playable_units_total"] == 2
    assert counts["non_playable_units_resolved"] == 1
    assert counts["non_playable_units_unresolved"] == 1
    assert counts["applicable_variants_total"] == 2
    assert counts["applicable_variants_resolved"] == 2
    assert counts["applicable_variants_missing"] == 0
    assert counts["guilds_total"] == 2
    assert counts["guilds_resolved"] == 2
    assert counts["guilds_missing"] == 0

    playable_by_id = {u["unit_id"]: u for u in payload["resolved_playable_units"]}
    assert set(playable_by_id) == {103601, 110701, 139301, 405101, 405201, 405301}

    # Override precedence + provenance (no speaker/voice inference)
    assert playable_by_id[139301]["display_en"] == "Maho (GuP)"
    assert playable_by_id[139301]["file_stem"] == "Maho(GuP)_139301"
    assert playable_by_id[139301]["resolution_source"] == "unit_override"
    assert playable_by_id[139301]["display_ref_entry_id"] == 1002
    assert playable_by_id[139301]["display_ref_variant_entry_id"] == 5002

    # ASCII-folded variant stem
    assert playable_by_id[110701]["display_en"] == "Kyouka (Caf\u00e9)"
    assert playable_by_id[110701]["file_stem"] == "Kyouka(Cafe)_110701"

    # Collab units outside uid<200000 threshold qualified by skill+comment, background suffix 31, room suffix 02
    assert playable_by_id[405101]["display_en"] == "Collab Hero"
    assert playable_by_id[405101]["playability_evidence"] == ["unit_skill_data_with_comment"]
    assert playable_by_id[405201]["display_en"] == "Mira"
    assert playable_by_id[405201]["matched_base_entry_ids"] == [1005, 1006]
    assert playable_by_id[405201]["playability_evidence"] == ["dialogue_or_background"]
    assert playable_by_id[405301]["display_en"] == "Kyouka (Halloween)"
    assert playable_by_id[405301]["file_stem"] == "Kyouka(Halloween)_405301"
    assert playable_by_id[405301]["playability_evidence"] == ["dialogue_or_background"]

    # Non-playable diagnostic rows kept strictly separate:
    # - 193001 (<200000 dummy) unresolved with Unit_193001 routing stem only (display_en=None)
    # - 427101 NPC exact label without suffix append
    non_play_by_id = {u["unit_id"]: u for u in payload["non_playable_units"]}
    assert set(non_play_by_id) == {193001, 427101}
    assert non_play_by_id[193001]["resolved"] is False
    assert non_play_by_id[193001]["display_en"] is None
    assert non_play_by_id[193001]["file_stem"] == "Unit_193001"
    assert non_play_by_id[193001]["stem_strategy"] == "unit_id_fallback"
    assert non_play_by_id[427101]["resolved"] is True
    assert non_play_by_id[427101]["display_en"] == "Skull Father"
    assert non_play_by_id[427101]["file_stem"] == "Skull Father_427101"
    assert non_play_by_id[427101]["resolution_source"] == "non_playable_unit"
    assert non_play_by_id[427101]["display_ref_entry_id"] == 1004
    assert payload["non_playable_unresolved_variants"] == ["\u8a66\u4f5c"]

    # Verify exact playability parity with relations.build_relation_graph
    v2_stub_path = tmp_path / "v2_stub.json"
    v2_stub_path.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
    v2_bundle = load_glossary_bundle(glossary_path=v2_stub_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        graph = build_relation_graph(conn, v2_bundle)
    finally:
        conn.close()
    assert graph.playable_unit_ids == set(playable_by_id)


def test_v3_coverage_failure_classifications_and_no_fake_certification(tmp_path: Path) -> None:
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")

    # 1. Unresolved playable collab outside uid<200000 threshold -> coverage_incomplete, no guessed English
    db_unresolved = _create_graph_evidence_db(
        tmp_path / "unresolved.db", include_unresolved_playable=True
    )
    res_unres = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_unresolved)
    assert res_unres["ok"] is False
    assert res_unres["status"] == "coverage_incomplete"
    assert [u["unit_id"] for u in res_unres["unresolved_playable_units"]] == [409901]
    assert res_unres["unresolved_playable_units"][0]["display_en"] is None
    assert res_unres["unresolved_playable_units"][0]["file_stem"] == "Unit_409901"
    assert res_unres["unresolved_playable_units"][0]["unresolved_reason"] == "unknown_base"

    # 2. Playable unknown variant -> coverage_incomplete + missing_variants
    db_var = _create_graph_evidence_db(tmp_path / "unknown_var.db", include_unknown_variant=True)
    res_var = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_var)
    assert res_var["ok"] is False
    assert res_var["status"] == "coverage_incomplete"
    assert res_var["missing_variants"] == ["\u672a\u767b\u9332\u8863\u88c5"]
    assert res_var["unresolved_playable_units"][0]["unresolved_reason"] == "unknown_variant"

    # 3. Missing guild -> coverage_incomplete + missing_guilds
    db_guild = _create_graph_evidence_db(tmp_path / "missing_guild.db", include_missing_guild=True)
    res_guild = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_guild)
    assert res_guild["ok"] is False
    assert res_guild["status"] == "coverage_incomplete"
    assert res_guild["missing_guilds"] == ["\u672a\u767b\u9332\u30ae\u30eb\u30c9"]

    # 4. Missing required table unit_profile -> schema_incomplete (not ok)
    db_no_prof = _create_graph_evidence_db(tmp_path / "no_prof.db", omit_unit_profile=True)
    res_no_prof = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_no_prof)
    assert res_no_prof["ok"] is False
    assert res_no_prof["status"] == "schema_incomplete"
    assert "unit_profile" in res_no_prof["schema_evidence"]["missing_required_tables"]

    # 5. Missing required column unit_data.comment -> schema_incomplete
    db_no_col = _create_graph_evidence_db(tmp_path / "no_col.db", omit_unit_data_comment=True)
    res_no_col = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_no_col)
    assert res_no_col["ok"] is False
    assert res_no_col["status"] == "schema_incomplete"
    assert res_no_col["schema_evidence"]["missing_columns"] == {"unit_data": ["comment"]}

    # 6. Empty unit_data -> schema_incomplete (no fake full certification)
    db_empty = _create_graph_evidence_db(tmp_path / "empty.db", empty_unit_data=True)
    res_empty = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_empty)
    assert res_empty["ok"] is False
    assert res_empty["status"] == "schema_incomplete"

    # 7. Non-empty unit_data with zero playable units -> schema_incomplete
    db_zero_play = _create_graph_evidence_db(tmp_path / "zero_play.db", zero_playable=True)
    res_zero = validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=db_zero_play)
    assert res_zero["ok"] is False
    assert res_zero["status"] == "schema_incomplete"


def test_v3_coverage_rejects_sidecars_and_invalid_db_sources(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    db_path = _create_graph_evidence_db(tmp_path / "master.db")
    absent_ws = tmp_path / "absent_sidecar_ws" / "mimi.db"

    # Active -wal sidecar rejected
    wal = Path(f"{db_path}-wal")
    wal.write_bytes(b"fake-wal")
    rc = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(db_path),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert payload["error"] == "DATABASE_SAFETY_ERROR"
    assert not absent_ws.exists()
    wal.unlink()

    # Invalid header rejected
    bad_db = tmp_path / "not_sqlite.db"
    bad_db.write_bytes(b"not a sqlite file")
    with pytest.raises(DatabaseSafetyError):
        validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=bad_db)

    # Missing DB rejected
    with pytest.raises(DatabaseSafetyError):
        validate_glossary_v3_against_db(glossary_path=v3_path, derived_db_path=tmp_path / "missing.db")


@pytest.mark.parametrize("bad_profile", ["", " ", "v3", "v3-reference-1", "misora-gloss01-1", "V2", "auto"])
def test_unknown_profiles_fail_closed_without_fallback_or_workspace_creation(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_profile: str
) -> None:
    _cfg, derived_db, tl_root = synthetic_env
    absent_ws = tmp_path / f"ws_{abs(hash(bad_profile))}" / "mimi.db"

    rc = cli.main(
        [
            "--json",
            "--glossary-profile",
            bad_profile,
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 4
    assert payload["error"] == "GLOSSARY_PROFILE_ERROR"
    assert not absent_ws.exists()
    assert not absent_ws.parent.exists()


def test_schema_mismatch_malformed_missing_and_no_stale_cache(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _cfg, derived_db, tl_root = synthetic_env
    v2_path = tl_root / "docs" / "glossary" / "glossary.json"
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    missing_path = tmp_path / "does_not_exist.json"
    malformed_path = tmp_path / "malformed.json"
    malformed_path.write_text("{not valid json", encoding="utf-8")
    non_obj_path = tmp_path / "non_obj.json"
    non_obj_path.write_text("[]", encoding="utf-8")
    absent_ws = tmp_path / "no_ws" / "mimi.db"

    # v2 profile + v3 file -> GlossarySchemaError (no automatic switching)
    with pytest.raises(GlossarySchemaError, match="automatic schema-based switching is disabled"):
        load_glossary_bundle(glossary_path=v3_path, profile=GLOSSARY_PROFILE_V2)

    # v3 profile + v2 file -> GlossaryV3Error (no fallback to v2)
    with pytest.raises(GlossaryV3Error):
        validate_glossary_against_db(
            glossary_path=v2_path, derived_db_path=derived_db, profile=GLOSSARY_PROFILE_V3
        )

    # Missing file under v2 -> FileNotFoundError (never empty bundle)
    with pytest.raises(FileNotFoundError):
        load_glossary_bundle(glossary_path=missing_path, profile=GLOSSARY_PROFILE_V2)

    # Malformed / non-object JSON under v2 -> GlossarySchemaError
    with pytest.raises(GlossarySchemaError):
        load_glossary_bundle(glossary_path=malformed_path, profile=GLOSSARY_PROFILE_V2)
    with pytest.raises(GlossarySchemaError):
        load_glossary_bundle(glossary_path=non_obj_path, profile=GLOSSARY_PROFILE_V2)

    # Missing file under v3 -> GlossaryV3Error
    rc_v3_missing = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(missing_path),
            "--derived-db",
            str(derived_db),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc_v3_missing == 4
    assert out["error"] == "GLOSSARY_V3_ERROR"
    assert out["code"] == "file_read"
    assert not absent_ws.exists()

    # Non-string glossary_profile in config file fails closed
    bad_cfg = tmp_path / "bad_profile_cfg.json"
    bad_cfg.write_text(json.dumps({"glossary_profile": 3}), encoding="utf-8")
    rc_non_str = cli.main(
        [
            "--json",
            "--config",
            str(bad_cfg),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    out_non_str = json.loads(capsys.readouterr().out)
    assert rc_non_str == 4
    assert out_non_str["error"] == "GLOSSARY_PROFILE_ERROR"
    assert not absent_ws.exists()

    # No stale cache: updating v3 file on disk immediately changes snapshot sha256 or fails
    db_v3 = _create_graph_evidence_db(tmp_path / "cache_test.db")
    r1 = validate_glossary_against_db(
        glossary_path=v3_path, derived_db_path=db_v3, profile=GLOSSARY_PROFILE_V3
    )
    data2 = _make_v3_glossary_dict()
    data2["meta"]["updated_at"] = "2026-12-19"
    _write_v3_glossary(v3_path, data2)
    r2 = validate_glossary_against_db(
        glossary_path=v3_path, derived_db_path=db_v3, profile=GLOSSARY_PROFILE_V3
    )
    assert r1["snapshot"]["sha256"] != r2["snapshot"]["sha256"]
    assert r2["snapshot"]["updated_at"] == "2026-12-19"


def test_existing_glossary_terms_and_workspace_bytes_unchanged_on_failure(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, derived_db, tl_root = synthetic_env
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    missing_path = tmp_path / "missing_glossary.json"
    malformed_path = tmp_path / "malformed_glossary.json"
    malformed_path.write_text("{broken", encoding="utf-8")

    # Seed an existing workspace DB with valid v2 glossary_terms and close cleanly
    with WorkspaceStore(cfg.workspace_db_path) as store:
        load_and_sync_glossary(store, priconne_tl_root=tl_root)
        before_terms = [
            tuple(r)
            for r in store.conn.execute(
                "SELECT kind, jp, preferred_en FROM glossary_terms ORDER BY kind, jp"
            ).fetchall()
        ]
        assert len(before_terms) > 0
        # Checkpoint WAL so main DB file holds complete state for byte comparison
        store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    before_db_sha = sha256_file(cfg.workspace_db_path)

    # 1. CLI failures MUST reject before opening WorkspaceStore -> DB bytes untouched
    v2_path = tl_root / "docs" / "glossary" / "glossary.json"
    for extra_args, expected_rc in (
        (["--glossary-path", str(missing_path), "extract"], 3),
        (["--glossary-path", str(malformed_path), "extract"], 4),
        (["--glossary-path", str(v3_path), "extract"], 4),
        (["--glossary-profile", GLOSSARY_PROFILE_V3, "--glossary-path", str(missing_path), "extract"], 4),
        (["--glossary-profile", GLOSSARY_PROFILE_V3, "--glossary-path", str(malformed_path), "extract"], 4),
        (["--glossary-profile", GLOSSARY_PROFILE_V3, "--glossary-path", str(v2_path), "extract"], 4),
        (["--glossary-profile", GLOSSARY_PROFILE_V3, "--glossary-path", str(v3_path), "split"], 4),
        (["--glossary-profile", "unknown-prof", "extract"], 4),
    ):
        rc = cli.main(
            [
                "--json",
                "--derived-db",
                str(derived_db),
                "--tl-root",
                str(tl_root),
                "--workspace-db",
                str(cfg.workspace_db_path),
                *extra_args,
            ]
        )
        capsys.readouterr()
        assert rc == expected_rc
        assert sha256_file(cfg.workspace_db_path) == before_db_sha

    # 2. Direct load_and_sync_glossary failures MUST NOT trigger DELETE FROM glossary_terms
    with WorkspaceStore(cfg.workspace_db_path) as store:
        with pytest.raises(FileNotFoundError):
            load_and_sync_glossary(store, glossary_path=missing_path)
        with pytest.raises(GlossarySchemaError):
            load_and_sync_glossary(store, glossary_path=malformed_path)
        with pytest.raises(GlossarySchemaError):
            load_and_sync_glossary(store, glossary_path=v3_path)
        with pytest.raises(GlossaryProfileError):
            load_and_sync_glossary(store, glossary_path=v3_path, profile=GLOSSARY_PROFILE_V3)
        with pytest.raises(GlossaryProfileError):
            load_and_sync_glossary(store, glossary_path=v3_path, profile="v3-reference-1")

        after_terms = [
            tuple(r)
            for r in store.conn.execute(
                "SELECT kind, jp, preferred_en FROM glossary_terms ORDER BY kind, jp"
            ).fetchall()
        ]
        assert after_terms == before_terms


@pytest.mark.parametrize(
    "cmd_argv",
    [
        ["index-tl"],
        ["sync-edits"],
        ["seed"],
        ["export", "--dry-run"],
        ["effective-map"],
        ["run", "--backend", "prepare"],
        ["finish"],
    ],
)
def test_v3_commands_check_workspace_before_opening_store(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str], cmd_argv: list[str]
) -> None:
    cfg, derived_db, tl_root = synthetic_env
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    absent_ws = tmp_path / f"blocked_{cmd_argv[0]}" / "mimi.db"
    config = tmp_path / "guard_config.json"
    config.write_text(json.dumps({
        "workpack_dir": str(cfg.workpack_dir), "staging_dir": str(cfg.staging_dir),
        "archive_dir": str(cfg.archive_dir), "reports_dir": str(cfg.reports_dir),
    }), encoding="utf-8")
    def invoke(ws: Path, glossary: Path, args: list[str]) -> int:
        return cli.main([
            "--json", "--config", str(config),
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(glossary),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(ws),
            *args,
        ])

    if cmd_argv[0] == "run":
        # Fresh extraction is allowed for run. Use the normal fixture workspace.
        assert invoke(cfg.workspace_db_path, v3_path, ["run", "--backend", "prepare", "--category", "Items", "--limit", "1"]) == 0
        capsys.readouterr()
    else:
        rc = invoke(absent_ws, v3_path, cmd_argv)
        payload = json.loads(capsys.readouterr().out)
        assert rc == 4 and payload["error"] == "GLOSSARY_PROFILE_ERROR"
        assert not absent_ws.parent.exists()
    v2_ws = tmp_path / "v2" / "mimi.db"
    assert cli.main(["--json", "--config", str(config), "--workspace-db", str(v2_ws), "--derived-db",
                     str(derived_db), "--tl-root", str(tl_root), "extract"]) == 0
    capsys.readouterr()
    before = sha256_file(v2_ws)
    assert invoke(v2_ws, v3_path, cmd_argv) == 4
    assert json.loads(capsys.readouterr().out)["error"] == "GLOSSARY_PROFILE_ERROR"
    assert sha256_file(v2_ws) == before
    v3_ws = tmp_path / "v3" / "mimi.db"
    assert invoke(v3_ws, v3_path, ["extract"]) == 0
    capsys.readouterr()
    before = sha256_file(v3_ws)
    changed = _make_v3_glossary_dict()
    changed["meta"]["updated_at"] = "2026-12-20"
    changed_path = _write_v3_glossary(tmp_path / "changed.json", changed)
    if cmd_argv[0] == "run":
        assert invoke(v3_ws, changed_path, ["run", "--backend", "prepare", "--category", "Items", "--limit", "1"]) == 0
        capsys.readouterr()
        return
    assert invoke(v3_ws, changed_path, cmd_argv) == 4
    assert json.loads(capsys.readouterr().out)["error"] == "GLOSSARY_PROFILE_ERROR"
    assert sha256_file(v3_ws) == before


@pytest.mark.parametrize("cmd_name", ["split", "env-init"])
def test_v3_split_and_env_init_fail_closed_without_workspace_creation_or_db_mutation(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str], cmd_name: str
) -> None:
    cfg, derived_db, tl_root = synthetic_env
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    absent_ws = tmp_path / f"absent_v3_{cmd_name}" / "mimi.db"

    # 1. Absent workspace -> exit 4, zero DB creation
    rc_absent = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(absent_ws),
            cmd_name,
        ]
    )
    out_absent = json.loads(capsys.readouterr().out)
    assert rc_absent == 4
    assert out_absent["error"] == "GLOSSARY_PROFILE_ERROR"
    assert not absent_ws.exists()
    assert not absent_ws.parent.exists()

    # 2. v2-extracted workspace -> exit 4, byte-identical mimi.db
    v2_ws = tmp_path / f"v2_ws_{cmd_name}" / "mimi.db"
    rc_ext_v2 = cli.main(
        [
            "--json",
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(v2_ws),
            "extract",
        ]
    )
    capsys.readouterr()
    assert rc_ext_v2 == 0
    before_v2_sha = sha256_file(v2_ws)

    rc_mismatch = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(v2_ws),
            cmd_name,
        ]
    )
    out_mismatch = json.loads(capsys.readouterr().out)
    assert rc_mismatch == 4
    assert out_mismatch["error"] == "GLOSSARY_PROFILE_ERROR"
    assert sha256_file(v2_ws) == before_v2_sha

    # 3. v3-extracted workspace + changed glossary.sha256 -> exit 4, byte-identical mimi.db
    v3_ws = tmp_path / f"v3_ws_{cmd_name}" / "mimi.db"
    rc_ext_v3 = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(v3_ws),
            "extract",
        ]
    )
    capsys.readouterr()
    assert rc_ext_v3 == 0
    before_v3_sha = sha256_file(v3_ws)

    v3_changed_data = _make_v3_glossary_dict()
    v3_changed_data["meta"]["updated_at"] = "2026-12-20"
    v3_changed_path = _write_v3_glossary(tmp_path / f"glossary_v3_changed_{cmd_name}.json", v3_changed_data)
    rc_digest = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_changed_path),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(v3_ws),
            cmd_name,
        ]
    )
    out_digest = json.loads(capsys.readouterr().out)
    assert rc_digest == 4
    assert out_digest["error"] == "GLOSSARY_PROFILE_ERROR"
    assert sha256_file(v3_ws) == before_v3_sha

    # 4. Matching v3 workspace + env-init succeeds with ZERO mimi.db byte mutation
    if cmd_name == "env-init":
        env_cfg = tmp_path / "env_only_cfg.json"
        env_cfg.write_text(
            json.dumps({"workpack_dir": str(tmp_path / "v3_env_out")}),
            encoding="utf-8",
        )
        rc_ok = cli.main(
            [
                "--json",
                "--config",
                str(env_cfg),
                "--glossary-profile",
                GLOSSARY_PROFILE_V3,
                "--glossary-path",
                str(v3_path),
                "--derived-db",
                str(derived_db),
                "--tl-root",
                str(tl_root),
                "--workspace-db",
                str(v3_ws),
                "env-init",
            ]
        )
        out_ok = json.loads(capsys.readouterr().out)
        assert rc_ok == 0
        assert out_ok["profile"] == GLOSSARY_PROFILE_V3
        assert out_ok["full_glossary_copied"] is False
        assert sha256_file(v3_ws) == before_v3_sha


def test_direct_run_and_finish_pipeline_guards_cannot_be_bypassed(
    synthetic_env, tmp_path: Path
) -> None:
    cfg, derived_db, tl_root = synthetic_env
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    missing_path = tmp_path / "missing.json"

    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary_v2 = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        from mimi.extract.extractor import extract_derived_db

        extract_derived_db(store=store, derived_db_path=derived_db,
                           schema_path=cfg.extraction_schema_path, glossary=glossary_v2,
                           reports_dir=cfg.reports_dir)
        before_terms = store.conn.execute("SELECT COUNT(*) FROM glossary_terms").fetchone()[0]
        assert before_terms > 0

        # 1. Direct v3 profile rejected before mutation
        cfg_v3 = load_config(
            project_root=repo_root(),
            overrides={
                "derived_db_path": str(cfg.derived_db_path),
                "priconne_tl_root": str(tl_root),
                "glossary_path": str(v3_path),
                "glossary_profile": GLOSSARY_PROFILE_V3,
                "workspace_db_path": str(cfg.workspace_db_path),
                "workpack_dir": str(cfg.workpack_dir),
                "staging_dir": str(cfg.staging_dir),
                "reports_dir": str(cfg.reports_dir),
            },
        )
        with pytest.raises(GlossaryProfileError):
            run_full_pipeline(cfg=cfg_v3, store=store, backend_name="prepare")
        with pytest.raises(GlossaryProfileError):
            run_finish_pipeline(cfg=cfg_v3, store=store)

        # 2. Direct unknown profile rejected
        cfg_bad = load_config(
            project_root=repo_root(),
            overrides={
                "derived_db_path": str(cfg.derived_db_path),
                "priconne_tl_root": str(tl_root),
                "glossary_profile": "v3-reference-1",
                "workspace_db_path": str(cfg.workspace_db_path),
            },
        )
        with pytest.raises(GlossaryProfileError):
            run_full_pipeline(cfg=cfg_bad, store=store, backend_name="prepare")
        with pytest.raises(GlossaryProfileError):
            run_finish_pipeline(cfg=cfg_bad, store=store)

        # 3. Direct v2 with missing glossary file fails closed without deleting glossary_terms
        cfg_missing = load_config(
            project_root=repo_root(),
            overrides={
                "derived_db_path": str(cfg.derived_db_path),
                "priconne_tl_root": str(tl_root),
                "glossary_path": str(missing_path),
                "glossary_profile": GLOSSARY_PROFILE_V2,
                "workspace_db_path": str(cfg.workspace_db_path),
            },
        )
        with pytest.raises(FileNotFoundError):
            run_full_pipeline(cfg=cfg_missing, store=store, backend_name="prepare")
        with pytest.raises(FileNotFoundError):
            run_finish_pipeline(cfg=cfg_missing, store=store)

        assert store.conn.execute("SELECT COUNT(*) FROM glossary_terms").fetchone()[0] == before_terms
        assert store.conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1
        assert not cfg.workpack_dir.exists()
        assert not cfg.staging_dir.exists()

    from mimi.extract.extractor import extract_derived_db
    from mimi.extract.glossary_v3 import load_glossary_v3

    snap = load_glossary_v3(v3_path)
    with WorkspaceStore(tmp_path / "direct_v3.db") as store:
        with pytest.raises(GlossaryProfileError):
            run_finish_pipeline(cfg=cfg_v3, store=store)
        extract_derived_db(store=store, derived_db_path=cfg.derived_db_path,
                           schema_path=cfg.extraction_schema_path, glossary=snap,
                           glossary_path=v3_path, reports_dir=cfg.reports_dir)
        changed = _make_v3_glossary_dict()
        changed["meta"]["updated_at"] = "2026-12-20"
        cfg_v3.glossary_path = _write_v3_glossary(tmp_path / "direct_changed.json", changed)
        with pytest.raises(GlossaryProfileError):
            run_finish_pipeline(cfg=cfg_v3, store=store)


def test_undo_and_unaffected_v2_commands_stay_independent_of_glossary_state(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, derived_db, tl_root = synthetic_env
    missing_glossary = tmp_path / "gone_glossary.json"

    # Prepare one applied export run under valid v2
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        index_priconnere_tl(store=store, tl_text_dir=cfg.tl_text_dir, tl_config_ini=cfg.tl_config_ini)
        from mimi.extract.extractor import extract_derived_db

        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
        row = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE category = 'Items' LIMIT 1"
        ).fetchone()
        store.upsert_translation(
            entry_id=str(row["entry_id"]),
            source_sha256=str(row["source_sha256"]),
            en_text="Healing Potion",
            status="APPROVED",
            origin="human",
            commit=True,
        )
        export_translations(
            store=store,
            tl_root=tl_root,
            tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            pattern_rules_path=cfg.pattern_rules_path,
            min_status="REVIEWED",
            apply_to_tl=True,
        )

    managed_items = cfg.tl_text_dir / "0_MasterDB" / "Items.txt"
    assert managed_items.is_file()

    # Unaffected v2 command (approve / status) works without a glossary file present
    rc_approve = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V2,
            "--glossary-path",
            str(missing_glossary),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "approve",
        ]
    )
    capsys.readouterr()
    assert rc_approve == 0

    # Recovery undo --list and undo --latest succeed even with missing glossary AND v3 profile
    rc_list = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(missing_glossary),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "undo",
            "--list",
        ]
    )
    list_out = json.loads(capsys.readouterr().out)
    assert rc_list == 0
    assert len(list_out["runs"]) == 1

    rc_undo = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(missing_glossary),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "undo",
            "--latest",
        ]
    )
    undo_out = json.loads(capsys.readouterr().out)
    assert rc_undo == 0
    assert undo_out["run_id"] == list_out["runs"][0]["run_id"]
    assert undo_out["mode"] == "full_run"
    assert undo_out["warnings"] == []
    with WorkspaceStore(cfg.workspace_db_path) as store:
        run = store.conn.execute(
            "SELECT status, undone_at FROM archive_runs WHERE run_id = ?",
            (undo_out["run_id"],),
        ).fetchone()
        assert run["status"] == "UNDONE"
        assert run["undone_at"] is not None
    assert not managed_items.exists()


def test_cli_json_emit_falls_back_to_ascii_on_cp1252_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    db_path = _create_graph_evidence_db(tmp_path / "master_cdb_derived.db")
    absent_ws = tmp_path / "never_created_cp1252" / "mimi.db"

    raw_buf = io.BytesIO()
    cp1252_stdout = io.TextIOWrapper(raw_buf, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", cp1252_stdout)

    rc = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(db_path),
            "--workspace-db",
            str(absent_ws),
            "validate-glossary",
        ]
    )
    cp1252_stdout.flush()
    decoded = raw_buf.getvalue().decode("cp1252", errors="strict")
    payload = json.loads(decoded)

    assert rc == 0
    assert payload["ok"] is True
    assert payload["status"] == "ok"
    assert not absent_ws.exists()
    assert not absent_ws.parent.exists()

    playable_jp_by_id = {u["unit_id"]: u["unit_name_jp"] for u in payload["resolved_playable_units"]}
    assert playable_jp_by_id == {
        103601: "\u30ad\u30e7\u30a6\u30ab",
        110701: "\u30ad\u30e7\u30a6\u30ab\uff08\u30ab\u30d5\u30a7\uff09",
        139301: "\u30de\u30db\uff08\u30ac\u30eb\u30d1\u30f3\uff09",
        405101: "\u30b3\u30e9\u30dc\u52c7\u8005",
        405201: "\u30df\u30e9",
        405301: "\u30ad\u30e7\u30a6\u30ab\uff08\u30cf\u30ed\u30a6\u30a3\u30f3\uff09",
    }
