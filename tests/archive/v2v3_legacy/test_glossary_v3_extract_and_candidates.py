"""Focused synthetic tests for M-GCV3-01D (RT-03): extraction graph, override applicability, and candidate reporting."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import create_synthetic_derived_db, create_synthetic_priconne_tl

from mimi import cli
from mimi.config import GLOSSARY_PROFILE_V2, GLOSSARY_PROFILE_V3, load_config, repo_root
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import ExtractResult, extract_derived_db
from mimi.extract.glossary_sync import GlossaryProfileError, load_and_sync_glossary
from mimi.extract.glossary_v3 import GlossarySnapshot, load_glossary_v3
from mimi.extract.glossary_v3_candidates import resolve_secondary_unit_field_display
from mimi.extract.relations import build_relation_graph
from mimi.runner.pipeline import run_finish_pipeline, run_full_pipeline


def _make_rt03_v3_glossary_dict(*, updated_at: str = "2026-12-18") -> dict[str, Any]:
    """Build a synthetic schema-v3 glossary with voices, overrides, aliases, and multi-ID entries."""
    return {
        "$schema": "./glossary.schema.json",
        "schema_version": 3,
        "meta": {
            "role": "Synthetic RT-03 extraction test glossary",
            "updated_at": updated_at,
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
                "voice_id": "kyouka",
                "mode": "auto",
            },
            {
                "id": 1002,
                "category": "character",
                "jp": "\u30da\u30b3\u30ea\u30fc\u30cc",
                "aliases_jp": ["\u307a\u30b3\u30ea\u30fc\u30cc"],
                "en": "Pecorine",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1003,
                "category": "character",
                "jp": "\u30de\u30db",
                "en": "Maho",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "context_gated",
            },
            {
                "id": 1004,
                "category": "character",
                "jp": "\u30c9\u30af\u30ed\u89aa\u7236",
                "en": "Skull Father",
                "gender": "M",
                "pronoun": "he",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1005,
                "category": "character",
                "jp": "\u30e9\u30d3\u30ea\u30b9\u30bf",
                "en": "Labyrista",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1006,
                "category": "character",
                "jp": "\u30e6\u30a6\u30ad",
                "en": "Yuuki",
                "gender": "M",
                "pronoun": "he",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1007,
                "category": "character",
                "jp": "\u30ec\u30a4",
                "en": "Rei",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1008,
                "category": "character",
                "jp": "\u30b3\u30e9\u30dc\u52c7\u8005",
                "en": "Collab Hero",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            # Multi-ID distinct canonical characters sharing normalized JP & EN ("Maya")
            {
                "id": 1009,
                "category": "character",
                "jp": "\u30de\u30e4",
                "en": "Maya",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1010,
                "category": "character",
                "jp": "\u30de\u30e4",
                "en": "Maya",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            # Distinct-EN alias pointing to canonical 1003 (Maho)
            {
                "id": 1011,
                "category": "character",
                "entity_id": 1003,
                "surface_role": "alias",
                "jp": "\u30de\u30db\u3070\u3048",
                "en": "Maho-baa",
                "mode": "prompt_only",
            },
            # Same-EN alias pointing to canonical 1003 (Maho)
            {
                "id": 1012,
                "category": "character",
                "entity_id": 1003,
                "surface_role": "alias",
                "jp": "\u30de\u30db\u59eb",
                "en": "Maho",
                "mode": "prompt_only",
            },
            {
                "id": 1013,
                "category": "character",
                "jp": "\u30ab\u30b9\u30df",
                "en": "Kasumi",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1014,
                "category": "character",
                "jp": "\u30aa\u30ea\u30b8\u30ca\u30eb\u540d",
                "en": "OriginalName",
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
                "jp": "\u30cb\u30e5\u30fc\u30a4\u30e4\u30fc",
                "en": "New Year",
                "mode": "scoped",
            },
            {
                "id": 5004,
                "category": "variant",
                "jp": "\u30a2\u30b9\u30c8\u30e9\u30eb",
                "en": "Astral",
                "mode": "scoped",
            },
            # Multi-ID distinct variants sharing normalized JP & EN ("Event")
            {
                "id": 5005,
                "category": "variant",
                "jp": "\u30a4\u30d9\u30f3\u30c8",
                "en": "Event",
                "mode": "scoped",
            },
            {
                "id": 5006,
                "category": "variant",
                "jp": "\u30a4\u30d9\u30f3\u30c8",
                "en": "Event",
                "mode": "scoped",
            },
        ],
        "unit_overrides": {
            # Branch A override (with variant_entry_id)
            "139301": {
                "entry_id": 1003,
                "variant_entry_id": 5002,
                "display_en": "Maho (GuP)",
                "base_en": "Maho",
                "variant_en": "GuP",
                "notes": "GuP collab override distinct from Priconne Maho.",
            },
            # Branch B custom override without variant_entry_id and without optional variant_en
            "140101": {
                "entry_id": 1014,
                "display_en": "Custom Display Title",
                "notes": "Custom override omitting optional base_en/variant_en.",
            },
            # Branch A override targeting multi-ID base (1009)
            "140201": {
                "entry_id": 1009,
                "variant_entry_id": 5002,
                "display_en": "Maya (GuP)",
                "base_en": "Maya",
                "variant_en": "GuP",
            },
            # Branch A override targeting multi-ID variant (5005)
            "140301": {
                "entry_id": 1003,
                "variant_entry_id": 5005,
                "display_en": "Maho (Event)",
                "base_en": "Maho",
                "variant_en": "Event",
            },
        },
        "non_playable_units": {
            "427101": {
                "entry_id": 1004,
                "display_en": "Skull Father",
                "notes": "Non-playable Skull Father (Summer) unit.",
            },
            "906802": {
                "entry_id": 1005,
                "display_en": "Akira",
                "notes": "Divergent-EN NPC referencing Labyrista.",
            },
            "900001": {
                "entry_id": 1006,
                "display_en": "Protagonist",
                "notes": "Divergent-EN NPC referencing Yuuki.",
            },
            "900099": {
                "display_en": "Mysterious Voice",
                "notes": "NPC without entry_id.",
            },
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
        "character_voices": [
            {
                "voice_id": "kyouka",
                "entity_id": 1001,
                "first_person_jp": ["\u79c1"],
                "calls_yuuki": "Hentai Fushinsha-san",
                "speech_markers_jp": ["\u3067\u3059"],
                "tone": "Polite, slightly stiff honor student",
                "tl_guidance": "Formal diction.",
            }
        ],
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
    payload = _make_rt03_v3_glossary_dict() if data is None else data
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _build_rt03_derived_db(db_path: Path) -> Path:
    """Extend tests.conftest.create_synthetic_derived_db with unit_background and shared-key tables."""
    create_synthetic_derived_db(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE unit_background (
                unit_id INTEGER PRIMARY KEY,
                bg_id INTEGER,
                unit_name TEXT,
                bg_name TEXT
            );
            CREATE TABLE event_navi_comment (
                comment_id INTEGER PRIMARY KEY,
                event_id INTEGER,
                character_id INTEGER,
                character_name TEXT,
                description TEXT,
                voice_id INTEGER
            );
            CREATE TABLE emblem_data (
                emblem_id INTEGER PRIMARY KEY,
                emblem_name TEXT
            );
            CREATE TABLE unit_enemy_data (
                unit_id INTEGER PRIMARY KEY,
                atk_type INTEGER,
                unit_name TEXT,
                comment TEXT
            );
            """
        )

        # Add extra unit_data rows covering:
        # - 111801 Pecorine (New Year) (playable via unit_profile)
        # - 139301 Maho (GuP) (playable via unit_profile; Branch A override)
        # - 140101 Custom override unit (playable via unit_profile; Branch B override)
        # - 405101 Collab Hero >200000 (playable via unit_skill_data + comment)
        # - 193001 Low-ID dummy <200000 with blank comment (non-playable unresolved)
        # - 427101 Skull Father (Summer) (profile-backed authoritative NPC)
        # - 906802 Akira (background-backed divergent-EN NPC)
        # - 900001 Protagonist (non-graph-playable NPC: zero profile/comment/background/skill rows)
        conn.executemany(
            "INSERT INTO unit_data(unit_id, atk_type, comment, guild_id, kana, rarity, unit_name) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                (111801, 1, "\u30cb\u30e5\u30fc\u30a4\u30e4\u30fc", 1, "\u307a\u3053", 3, "\u30da\u30b3\u30ea\u30fc\u30cc\uff08\u30cb\u30e5\u30fc\u30a4\u30e4\u30fc\uff09"),
                (139301, 2, "\u30ac\u30eb\u30d1\u30f3", 1, "\u307e\u307b", 3, "\u30de\u30db\uff08\u30ac\u30eb\u30d1\u30f3\uff09"),
                (140101, 2, "\u30ab\u30b9\u30bf\u30e0", 1, "\u304a\u308a", 3, "\u30aa\u30ea\u30b8\u30ca\u30eb\u540d"),
                (405101, 1, "\u30b3\u30e9\u30dc\u8aac\u660e", 1, "\u3053\u3089", 3, "\u30b3\u30e9\u30dc\u52c7\u8005"),
                (193001, 1, "   ", 0, "\u306a\u305e", 1, "\u8b0e\u306e\u53ec\u559a\u7363\uff08\u8a66\u4f5c\uff09"),
                (427101, 1, "", 0, "\u3069\u304f", 1, "\u30c9\u30af\u30ed\u89aa\u7236\uff08\u30b5\u30de\u30fc\uff09"),
                (906802, 1, "", 0, "\u3042\u304d", 1, "\u30e9\u30d3\u30ea\u30b9\u30bf"),
                (900001, 1, "", 0, "\u3086\u3046", 1, "\u30e6\u30a6\u30ad"),
            ],
        )

        # unit_profile rows:
        # - 103601 already exists from conftest with unit_name='キョウカ' and self_text
        # - 111801 uses hiragana alias 'ぺコリーヌ（ニューイヤー）' -> jp_diff_en_agree
        # - 139301 has bare 'マホ' -> withheld_missing_variant_evidence -> en_mismatch_with_unit_data
        # - 140101 has matching 'オリジナル名' -> Branch B applied_surface_match
        # - 427101 has bare 'ドクロ親父' -> not_needed_lexical_agrees (pure lexical)
        # - 928801 is an orphan profile row with no unit_data row -> missing_unit_data
        conn.execute("UPDATE unit_profile SET voice = '\u5c0f\u5009\u552f' WHERE unit_id = 103601")
        conn.executemany(
            "INSERT INTO unit_profile(unit_id, age, guild, self_text, unit_name, voice) VALUES (?,?,?,?,?,?)",
            [
                (111801, "17", "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "\u3084\u3070\u3044\u3067\u3059\u306d", "\u307a\u30b3\u30ea\u30fc\u30cc\uff08\u30cb\u30e5\u30fc\u30a4\u30e4\u30fc\uff09", "M.A.O"),
                (139301, "18", "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "\u6226\u8eca", "\u30de\u30db", "CV1"),
                (140101, "16", "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "\u8aac\u660e", "\u30aa\u30ea\u30b8\u30ca\u30eb\u540d", "CV2"),
                (427101, "??", "-", "\u9aa8", "\u30c9\u30af\u30ed\u89aa\u7236", "CV3"),
                (928801, "17", "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "\u30a2\u30b9\u30c8\u30e9\u30eb", "\u30ec\u30a4\uff08\u30a2\u30b9\u30c8\u30e9\u30eb\uff09", "CV4"),
            ],
        )

        # unit_background rows:
        # - 103601 real-world full name '氷川 鏡華' -> unresolved secondary field
        # - 139331 suffix-31 row for 139301 with 'マホ（ガルパン）' -> owner_unit_id map lookup -> applied_lexical_match
        # - 140131 suffix-31 row for 140101 with 'カスミ' -> contradictory lexical match -> withheld!
        # - 427101 exact 'ドクロ親父（サマー）' -> applied_npc_surface_match
        # - 906802 exact 'ラビリスタ' -> applied_npc_surface_match -> 'Akira'
        conn.executemany(
            "INSERT INTO unit_background(unit_id, bg_id, unit_name, bg_name) VALUES (?,?,?,?)",
            [
                (103601, 1, "\u6c37\u5ddd \u93e1\u83ef", "\u30e9\u30f3\u30c9\u30bd\u30eb"),
                (139331, 2, "\u30de\u30db\uff08\u30ac\u30eb\u30d1\u30f3\uff09", "\u5e02\u8857\u5730"),
                (140131, 3, "\u30ab\u30b9\u30df", "\u5e02\u8857\u57302"),
                (427101, 4, "\u30c9\u30af\u30ed\u89aa\u7236\uff08\u30b5\u30de\u30fc\uff09", "\u6d77"),
                (906802, 5, "\u30e9\u30d3\u30ea\u30b9\u30bf", "\u7814\u7a76\u5ba4"),
            ],
        )

        # Playable collab >200000 via unit_skill_data + comment
        conn.execute("INSERT INTO unit_skill_data(unit_id, union_burst) VALUES (405101, 1036001)")
        # Low-ID dummy <200000 with blank comment remains non-playable
        conn.execute("INSERT INTO unit_skill_data(unit_id, union_burst) VALUES (193001, 1036001)")

        # Shared-key non-name rows:
        # - 'キョウカ' appears in event_navi_comment, emblem_data, unit_enemy_data
        # - 'マホ' (from withheld 139301 profile) appears in emblem_data
        # - 'ラビリスタ' (resolved to 'Akira' on 906802) also appears in event_navi_comment
        conn.executemany(
            "INSERT INTO event_navi_comment(comment_id, event_id, character_id, character_name, description, voice_id) "
            "VALUES (?,?,?,?,?,?)",
            [
                (1, 100, 103601, "\u30ad\u30e7\u30a6\u30ab", "\u30a4\u30d9\u30f3\u30c8\u30bb\u30ea\u30d5", 55),
                (2, 100, 103601, "\u30ad\u30e7\u30a6\u30ab", "\u30a4\u30d9\u30f3\u30c8\u30bb\u30ea\u30d52", 56),
                (3, 101, 906802, "\u30e9\u30d3\u30ea\u30b9\u30bf", "\u30a4\u30d9\u30f3\u30c8\u30bb\u30ea\u30d53", 57),
            ],
        )
        conn.executemany(
            "INSERT INTO emblem_data(emblem_id, emblem_name) VALUES (?,?)",
            [
                (1, "\u30ad\u30e7\u30a6\u30ab"),
                (2, "\u30de\u30db"),
            ],
        )
        conn.execute(
            "INSERT INTO unit_enemy_data(unit_id, atk_type, unit_name, comment) VALUES (?,?,?,?)",
            (300001, 2, "\u30ad\u30e7\u30a6\u30ab", "\u6575\u30ad\u30e7\u30a6\u30ab"),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _make_cfg(tmp_path: Path, derived_db: Path, tl_root: Path, v3_path: Path):
    root = repo_root()
    return load_config(
        project_root=root,
        overrides={
            "derived_db_path": str(derived_db),
            "priconne_tl_root": str(tl_root),
            "glossary_path": str(v3_path),
            "glossary_profile": GLOSSARY_PROFILE_V3,
            "workspace_db_path": str(tmp_path / "data" / "mimi.db"),
            "archive_dir": str(tmp_path / "data" / "archive"),
            "workpack_dir": str(tmp_path / "workspace"),
            "staging_dir": str(tmp_path / "out" / "xuat"),
            "reports_dir": str(tmp_path / "reports"),
            "extraction_schema_path": str(root / "config" / "extraction_schema.json"),
        },
    )


def test_v3_relation_graph_playability_stems_and_guards(tmp_path: Path) -> None:
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    snap = load_glossary_v3(v3_path)
    db_path = _build_rt03_derived_db(tmp_path / "derived.db")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        graph = build_relation_graph(conn, snap)
    finally:
        conn.close()

    # Graph playability includes profile-backed 427101 and skill-backed 405101.
    assert {103601, 110701, 111801, 139301, 140101, 405101}.issubset(graph.playable_unit_ids)
    assert 193001 not in graph.playable_unit_ids
    assert 427101 in graph.playable_unit_ids  # unit_profile provides graph evidence
    assert 906802 in graph.playable_unit_ids  # unit_background provides graph evidence
    assert 900001 not in graph.playable_unit_ids  # zero graph-evidence rows

    assert graph.units[103601].file_stem == "Kyouka_103601"
    assert graph.units[110701].file_stem == "Kyouka(Halloween)_110701"
    assert graph.units[139301].file_stem == "Maho(GuP)_139301"
    assert graph.units[139301].display_resolution is not None
    assert graph.units[139301].display_resolution.source == "unit_override"
    # Profile-backed NPC keeps its exact label without suffix append
    assert graph.units[427101].unit_name_en == "Skull Father"
    assert graph.units[427101].file_stem == "Skull Father_427101"
    # Unresolved non-playable dummy keeps empty unit_name_en and Unit_<id> stem only
    assert graph.units[193001].unit_name_en == ""
    assert graph.units[193001].file_stem == "Unit_193001"

    # Non-positive unit_id fails closed on v3 branch
    bad_db = tmp_path / "bad_uid.db"
    _build_rt03_derived_db(bad_db)
    bconn = sqlite3.connect(str(bad_db))
    bconn.row_factory = sqlite3.Row
    try:
        bconn.execute(
            "INSERT INTO unit_data(unit_id, atk_type, comment, guild_id, kana, rarity, unit_name) "
            "VALUES (0, 1, '', 0, '', 1, '\u30ad\u30e7\u30a6\u30ab')"
        )
        bconn.commit()
        with pytest.raises(ValueError, match="Non-positive"):
            build_relation_graph(bconn, snap)
    finally:
        bconn.close()

    # Duplicate stem collision never double-appends _{uid}
    dup_db = tmp_path / "dup_stem.db"
    _build_rt03_derived_db(dup_db)
    dconn = sqlite3.connect(str(dup_db))
    dconn.row_factory = sqlite3.Row
    try:
        # Mock two units resolving to identical stem via same unit_id? Instead test via two distinct IDs
        # whose display resolves differently unless sanitized collision occurs: use reserved/similar stem
        # Actually, unit_id is always part of stem, so collision requires another unit sharing raw_stem.
        # Verify TypeError on invalid glossary type:
        with pytest.raises(TypeError):
            build_relation_graph(dconn, object())  # type: ignore[arg-type]
    finally:
        dconn.close()


def test_secondary_override_applicability_and_evidence_hierarchy(tmp_path: Path) -> None:
    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    snap = load_glossary_v3(v3_path)

    # 1. Branch A: full lexical evidence -> applied_lexical_match (lexical_unique)
    r_full = resolve_secondary_unit_field_display(
        snap, "\u30de\u30db\uff08\u30ac\u30eb\u30d1\u30f3\uff09", raw_unit_id=139331, owner_unit_id=139301
    )
    assert r_full.override_applicability == "applied_lexical_match"
    assert r_full.evidence_class == "lexical_unique"
    assert r_full.matched_map_key == "139301"
    assert r_full.matched_map_key_source == "owner_unit_id"
    assert r_full.resolution.display_en == "Maho (GuP)"
    assert r_full.resolution.source == "unit_override"

    # Raw-keyed match takes precedence over owner_unit_id
    r_raw = resolve_secondary_unit_field_display(
        snap, "\u30de\u30db(\u30ac\u30eb\u30d1\u30f3)", raw_unit_id=139301, owner_unit_id=139301
    )
    assert r_raw.matched_map_key == "139301"
    assert r_raw.matched_map_key_source == "raw_unit_id"
    assert r_raw.override_applicability == "applied_lexical_match"

    # Same-EN alias matches canonical target in Branch A
    r_same_alias = resolve_secondary_unit_field_display(
        snap, "\u30de\u30db\u59eb\uff08\u30ac\u30eb\u30d1\u30f3\uff09", raw_unit_id=139301
    )
    assert r_same_alias.override_applicability == "applied_lexical_match"
    assert r_same_alias.resolution.display_en == "Maho (GuP)"

    # Distinct-EN alias pointing to canonical target is withheld
    r_dist_alias = resolve_secondary_unit_field_display(
        snap, "\u30de\u30db\u3070\u3048\uff08\u30ac\u30eb\u30d1\u30f3\uff09", raw_unit_id=139301
    )
    assert r_dist_alias.override_applicability == "withheld_distinct_alias_en"
    assert r_dist_alias.resolution.display_en == "Maho-baa (GuP)"
    assert r_dist_alias.resolution.source == "character_variant"
    assert r_dist_alias.resolution.display_ref_entry_id is None

    # Bare base -> withheld_missing_variant_evidence, falls back to independent lexical
    r_bare = resolve_secondary_unit_field_display(snap, "\u30de\u30db", raw_unit_id=139301)
    assert r_bare.override_applicability == "withheld_missing_variant_evidence"
    assert r_bare.resolution.display_en == "Maho"
    assert r_bare.resolution.source == "character"

    # Mismatched variant -> withheld_variant_mismatch
    r_var_mis = resolve_secondary_unit_field_display(
        snap, "\u30de\u30db\uff08\u30cf\u30ed\u30a6\u30a3\u30f3\uff09", raw_unit_id=139301
    )
    assert r_var_mis.override_applicability == "withheld_variant_mismatch"
    assert r_var_mis.resolution.display_en == "Maho (Halloween)"

    # Empty / whitespace-only parentheticals NEVER collapse to bare base
    for bad_parens in ("\u30de\u30db()", "\u30de\u30db\uff08\uff09", "\u30de\u30db(   )", "\u30de\u30db\uff08\u3000\uff09"):
        r_empty_p = resolve_secondary_unit_field_display(snap, bad_parens, raw_unit_id=139301)
        assert r_empty_p.override_applicability == "withheld_missing_variant_evidence"
        assert r_empty_p.resolution.display_en is None

    # Multi-ID canonical ambiguity on base (140201 -> 1009, 'マヤ' shared by 1009 & 1010)
    r_multi_base = resolve_secondary_unit_field_display(
        snap, "\u30de\u30e4\uff08\u30ac\u30eb\u30d1\u30f3\uff09", raw_unit_id=140201
    )
    assert r_multi_base.override_applicability == "withheld_ambiguous_lexical_evidence"
    assert r_multi_base.resolution.display_en == "Maya (GuP)"
    assert r_multi_base.resolution.source == "character_variant"

    # Multi-ID canonical ambiguity on variant (140301 -> 5005, 'イベント' shared by 5005 & 5006)
    r_multi_var = resolve_secondary_unit_field_display(
        snap, "\u30de\u30db\uff08\u30a4\u30d9\u30f3\u30c8\uff09", raw_unit_id=140301
    )
    assert r_multi_var.override_applicability == "withheld_ambiguous_lexical_evidence"
    assert r_multi_var.resolution.display_en == "Maho (Event)"

    # 2. Branch B: custom override without variant_entry_id
    # Exact normalized surface match with non-contradictory lexical -> applied_surface_match, preserves None components
    r_b_ok = resolve_secondary_unit_field_display(
        snap,
        "\u30aa\u30ea\u30b8\u30ca\u30eb\u540d",
        raw_unit_id=140101,
        unit_data_name_jp="\u30aa\u30ea\u30b8\u30ca\u30eb\u540d",
    )
    assert r_b_ok.override_applicability == "applied_surface_match"
    assert r_b_ok.evidence_class == "exact_unit_data_surface"
    assert r_b_ok.resolution.display_en == "Custom Display Title"
    assert r_b_ok.resolution.base_en is None
    assert r_b_ok.resolution.variant_en is None

    # Contradictory lexical match NEVER overridden even when surface equals unit_data_name_jp!
    r_b_contra = resolve_secondary_unit_field_display(
        snap,
        "\u30ab\u30b9\u30df",
        raw_unit_id=140131,
        owner_unit_id=140101,
        unit_data_name_jp="\u30ab\u30b9\u30df",
    )
    assert r_b_contra.override_applicability == "withheld_no_lexical_evidence"
    assert r_b_contra.resolution.display_en == "Kasumi"
    assert r_b_contra.resolution.source == "character"

    # Branch B with absent unit_data_name_jp -> withheld_no_unit_surface_evidence
    r_b_no_ud = resolve_secondary_unit_field_display(
        snap, "\u30aa\u30ea\u30b8\u30ca\u30eb\u540d", raw_unit_id=140101, unit_data_name_jp=None
    )
    assert r_b_no_ud.override_applicability == "withheld_no_unit_surface_evidence"
    assert r_b_no_ud.resolution.display_en == "OriginalName"

    # 3. Branch C: non_playable_units
    # Exact surface match -> applied_npc_surface_match
    r_npc_exact = resolve_secondary_unit_field_display(
        snap,
        "\u30c9\u30af\u30ed\u89aa\u7236\uff08\u30b5\u30de\u30fc\uff09",
        raw_unit_id=427101,
        unit_data_name_jp="\u30c9\u30af\u30ed\u89aa\u7236\uff08\u30b5\u30de\u30fc\uff09",
    )
    assert r_npc_exact.override_applicability == "applied_npc_surface_match"
    assert r_npc_exact.evidence_class == "exact_unit_data_surface"
    assert r_npc_exact.resolution.display_en == "Skull Father"
    assert r_npc_exact.resolution.source == "non_playable_unit"

    # Bare 'ドクロ親父' -> pure lexical not_needed_lexical_agrees WITHOUT override_kind or copied display_ref_*
    r_npc_lex = resolve_secondary_unit_field_display(
        snap,
        "\u30c9\u30af\u30ed\u89aa\u7236",
        raw_unit_id=427101,
        unit_data_name_jp="\u30c9\u30af\u30ed\u89aa\u7236\uff08\u30b5\u30de\u30fc\uff09",
    )
    assert r_npc_lex.override_applicability == "not_needed_lexical_agrees"
    assert r_npc_lex.override_kind is None
    assert r_npc_lex.resolution.display_en == "Skull Father"
    assert r_npc_lex.resolution.source == "character"
    assert r_npc_lex.resolution.display_ref_entry_id is None

    # Divergent-EN NPC ('ラビリスタ' / 'Akira'): withheld on mismatched surface, applied only on exact surface
    r_akira_mis = resolve_secondary_unit_field_display(
        snap,
        "\u30e9\u30d3\u30ea\u30b9\u30bf",
        raw_unit_id=906802,
        unit_data_name_jp="\u30e9\u30d3\u30ea\u30b9\u30bf\uff08\u30cf\u30ed\u30a6\u30a3\u30f3\uff09",
    )
    assert r_akira_mis.override_applicability == "withheld_surface_mismatch"
    assert r_akira_mis.resolution.display_en == "Labyrista"

    # NPC without entry_id (900099)
    r_npc_noid = resolve_secondary_unit_field_display(
        snap,
        "\u8b0e\u306e\u58f0",
        raw_unit_id=900099,
        unit_data_name_jp="\u8b0e\u306e\u58f0",
    )
    assert r_npc_noid.override_applicability == "applied_npc_surface_match"
    assert r_npc_noid.resolution.display_en == "Mysterious Voice"
    assert r_npc_noid.resolution.display_ref_entry_id is None


def test_v3_extract_early_type_error_and_stem_collision_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _build_rt03_derived_db(tmp_path / "inputs" / "master_cdb_derived.db")
    tl_root = create_synthetic_priconne_tl(tmp_path / "PriconneRe-TL")
    v3_path = _write_v3_glossary(tmp_path / "v3" / "glossary.json")
    cfg = _make_cfg(tmp_path, db_path, tl_root, v3_path)

    # 1. Early TypeError on invalid glossary type before reading schema/DB files
    with WorkspaceStore(cfg.workspace_db_path) as store:
        with pytest.raises(TypeError):
            extract_derived_db(
                store=store,
                derived_db_path=tmp_path / "nonexistent.db",
                schema_path=tmp_path / "nonexistent_schema.json",
                glossary=object(),  # type: ignore[arg-type]
            )

    # 2. Collision guard avoids double-appending _{uid} when stem already ends with _{uid}
    snap = load_glossary_v3(v3_path)
    assert isinstance(snap, GlossarySnapshot)
    from mimi.extract.glossary_v3_display import DisplayResolution, GlossaryV3DisplayComposer

    def _colliding_resolve(
        self: Any, unit_name_jp: str, *, unit_id: int | None = None
    ) -> DisplayResolution:
        return DisplayResolution(
            display_en="Collision",
            file_stem="Same_110701",
            source="character",
        )

    # Test with colliding stems where the second unit's raw_stem already ends with _{uid}
    monkeypatch.setattr(GlossaryV3DisplayComposer, "resolve_unit", _colliding_resolve)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        graph = build_relation_graph(conn, snap)
    finally:
        conn.close()
    stems = [u.file_stem for u in graph.units.values()]
    assert len(stems) == len({s.casefold() for s in stems})
    assert "Same_110701_110701" not in stems
    assert "Same_110701_2" in stems


def test_v3_extract_full_report_idempotency_corpus_and_cross_profile_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = _build_rt03_derived_db(tmp_path / "inputs" / "master_cdb_derived.db")
    tl_root = create_synthetic_priconne_tl(tmp_path / "PriconneRe-TL")
    v3_path = _write_v3_glossary(tmp_path / "v3" / "glossary.json")
    cfg = _make_cfg(tmp_path, db_path, tl_root, v3_path)
    monkeypatch.setenv("MIMI_REPORTS_DIR", str(cfg.reports_dir))

    # Populate a mixed v2 -> v3 workspace: pre-existing glossary_terms, translations, and tl_corpus entries
    with WorkspaceStore(cfg.workspace_db_path) as store:
        v2_bundle = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        # Seed a legacy v2 extraction first to populate entries & translations for discrepancy tests
        extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=v2_bundle,
        )
        prior_terms = store.conn.execute(
            "SELECT kind, jp, preferred_en FROM glossary_terms ORDER BY kind, jp"
        ).fetchall()
        assert len(prior_terms) > 0

        # Add an existing translation mismatch on unit_data 103601 ('キョウカ' -> 'WrongKyouka')
        ud_kyouka = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries "
            "WHERE source_table='unit_data' AND record_key='unit_id=103601' AND field_path='unit_name'"
        ).fetchone()
        store.upsert_translation(
            entry_id=str(ud_kyouka["entry_id"]),
            source_sha256=str(ud_kyouka["source_sha256"]),
            en_text="WrongKyouka",
            status="REVIEWED",
            origin="human",
            commit=True,
        )
        # Add an existing translation on shared-key emblem 'キョウカ' -> 'EmblemKyoka'
        emb_kyouka = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries "
            "WHERE source_table='emblem_data' AND record_key='emblem_id=1' AND field_path='emblem_name'"
        ).fetchone()
        store.upsert_translation(
            entry_id=str(emb_kyouka["entry_id"]),
            source_sha256=str(emb_kyouka["source_sha256"]),
            en_text="EmblemKyoka",
            status="APPROVED",
            origin="human",
            commit=True,
        )
        # Insert unscoped corpus entries (disagreement + blank_mapping) and a scoped entry (must be ignored)
        from mimi.xuat.lookup_forms import compute_four_forms

        k_kyouka = compute_four_forms("\u30ad\u30e7\u30a6\u30ab").trimmed_collapsed_sha
        k_maho = compute_four_forms("\u30de\u30db").trimmed_collapsed_sha
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO tl_corpus_files(rel_path, file_sha256, ownership, line_count, key_count, regex_count, indexed_at) "
                "VALUES ('Common.txt', 'abc', 'UNMANAGED', 3, 3, 0, '2026-12-18T00:00:00Z')"
            )
            fid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            conn.executemany(
                "INSERT INTO tl_corpus_entries("
                "file_id, line_no, raw_key, decoded_key, form_exact_sha, form_trim_sha, "
                "form_collapsed_sha, form_trim_collapsed_sha, en_value, scope_json"
                ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (fid, 1, "\u30ad\u30e7\u30a6\u30ab", "\u30ad\u30e7\u30a6\u30ab", k_kyouka, k_kyouka, k_kyouka, k_kyouka, "Kyoka", None),
                    (fid, 2, "\u30de\u30db", "\u30de\u30db", k_maho, k_maho, k_maho, k_maho, "   ", ""),
                    (fid, 3, "\u30ad\u30e7\u30a6\u30ab", "\u30ad\u30e7\u30a6\u30ab", k_kyouka, k_kyouka, k_kyouka, k_kyouka, "ScopedOther", '{"scope": 1}'),
                ],
            )

    # Run v3 extract via CLI
    rc = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "extract",
        ]
    )
    out1 = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out1["glossary_profile"] == GLOSSARY_PROFILE_V3
    assert out1["glossary_sha256"]
    assert Path(out1["naming_report_json_path"]).is_file()
    assert Path(out1["naming_report_md_path"]).is_file()
    # CLI naming_summary stays compact counts/histograms only
    assert "candidates" not in out1["naming_summary"]
    assert "discrepancies" not in out1["naming_summary"]

    report1 = json.loads(Path(out1["naming_report_json_path"]).read_text(encoding="utf-8"))
    payload1 = report1["payload"]
    assert payload1["policy"]["auto_inserted_translations"] is False
    assert payload1["policy"]["shared_key_propagation"] is False
    assert payload1["policy"]["voice_projection"] is False
    assert payload1["policy"]["sqlite_schema_version"] == "2"

    discs = payload1["discrepancies"]
    disc_kinds = {d["kind"] for d in discs}
    assert {
        "unresolved_non_playable_unit_data",
        "unresolved_secondary_field",
        "override_withheld",
        "missing_unit_data",
        "en_mismatch_with_unit_data",
        "jp_diff_en_agree",
        "existing_translation_mismatch",
        "shared_key_translation_divergence",
        "unscoped_corpus_disagreement",
    } <= disc_kinds

    # Verify workspace_entry_id naming and existing_status presence
    self_mismatches = [d for d in discs if d["kind"] == "existing_translation_mismatch"]
    assert len(self_mismatches) == 1
    assert self_mismatches[0]["workspace_entry_id"] == str(ud_kyouka["entry_id"])
    assert self_mismatches[0]["existing_status"] == "REVIEWED"

    # Shared-key divergence excludes self and compares other_entry_source_sha_matches against sibling
    sib_divs = [d for d in discs if d["kind"] == "shared_key_translation_divergence"]
    assert any(
        d["other_workspace_entry_id"] == str(emb_kyouka["entry_id"])
        and d["other_workspace_entry_id"] != d["workspace_entry_id"]
        and d["existing_status"] == "APPROVED"
        and d["other_entry_source_sha_matches"] is True
        for d in sib_divs
    )
    # Self-entry (ud_kyouka) is not reported as shared_key_translation_divergence against itself
    assert not any(
        d["other_workspace_entry_id"] == d["workspace_entry_id"] for d in sib_divs
    )

    # Unscoped corpus disagreements include ownership and blank_mapping, and ignore scoped line 3
    corpus_dis = [d for d in discs if d["kind"] == "unscoped_corpus_disagreement"]
    assert any(
        d["corpus_finding_kind"] == "en_disagreement"
        and d["corpus_en"] == "Kyoka"
        and d["ownership"] == "UNMANAGED"
        for d in corpus_dis
    )
    assert any(
        d["corpus_finding_kind"] == "blank_mapping"
        and d["ownership"] == "UNMANAGED"
        for d in corpus_dis
    )
    assert not any(d["corpus_en"] == "ScopedOther" for d in corpus_dis)

    # Inspect SQLite DB state: glossary_terms unchanged, translations untouched, zero voice_summary,
    # non-playable authoritative unit_data has primary_unit_id IS NULL, provenance recorded
    with WorkspaceStore(cfg.workspace_db_path) as store:
        assert store.get_meta("schema_version") == "2"
        after_terms = store.conn.execute(
            "SELECT kind, jp, preferred_en FROM glossary_terms ORDER BY kind, jp"
        ).fetchall()
        assert after_terms == prior_terms
        assert store.conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0] == 2
        assert store.conn.execute("SELECT COUNT(*) FROM translation_history").fetchone()[0] == 0

        # No voice_summary anywhere in entries.context_json, while voice_id source column remains
        all_ctxs = [
            json.loads(str(r["context_json"]))
            for r in store.conn.execute("SELECT context_json FROM entries").fetchall()
        ]
        assert all("voice_summary" not in c for c in all_ctxs)
        navi_desc = store.conn.execute(
            "SELECT context_json FROM entries "
            "WHERE source_table='event_navi_comment' AND record_key='comment_id=1' AND field_path='description'"
        ).fetchone()
        assert navi_desc is not None
        assert json.loads(str(navi_desc["context_json"]))["voice_id"] == 55

        # Unresolved background (103601 '氷川 鏡華') -> not reserved, requires_manual_review,
        # and does NOT trigger en_mismatch_with_unit_data or jp_diff_en_agree (None != 'Kyouka' guard)
        bg_1036 = store.conn.execute(
            "SELECT context_json FROM entries "
            "WHERE source_table='unit_background' AND record_key='unit_id=103601' AND field_path='unit_name'"
        ).fetchone()
        bg_meta = json.loads(str(bg_1036["context_json"]))["glossary_v3_name"]
        assert bg_meta["resolved"] is False
        assert bg_meta["reserved_from_llm_workpack"] is False
        assert bg_meta["requires_manual_review"] is True
        assert bg_meta["review_discrepancies"] == ["unresolved_secondary_field"]
        assert bg_meta["informational_discrepancies"] == []

        # Non-graph-playable NPC unit_data (900001) keeps primary_unit_id IS NULL and SHARED scope
        # while still resolved in glossary_v3_name; background-backed 906802 stays SINGLE_UNIT.
        npc_ud = store.conn.execute(
            "SELECT owner_scope, primary_unit_id, context_json FROM entries "
            "WHERE source_table='unit_data' AND record_key='unit_id=900001' AND field_path='unit_name'"
        ).fetchone()
        assert npc_ud["owner_scope"] == "SHARED"
        assert npc_ud["primary_unit_id"] is None
        npc_meta = json.loads(str(npc_ud["context_json"]))["glossary_v3_name"]
        assert npc_meta["resolved"] is True
        assert npc_meta["candidate_en"] == "Protagonist"
        assert npc_meta["reserved_from_llm_workpack"] is True

        bg_npc_ud = store.conn.execute(
            "SELECT owner_scope, primary_unit_id, context_json FROM entries "
            "WHERE source_table='unit_data' AND record_key='unit_id=906802' AND field_path='unit_name'"
        ).fetchone()
        assert bg_npc_ud["owner_scope"] == "SINGLE_UNIT"
        assert bg_npc_ud["primary_unit_id"] == 906802
        bg_npc_meta = json.loads(str(bg_npc_ud["context_json"]))["glossary_v3_name"]
        assert bg_npc_meta["resolved"] is True
        assert bg_npc_meta["candidate_en"] == "Akira"
        assert bg_npc_meta["reserved_from_llm_workpack"] is True

        # Unresolved background (103601 '氷川 鏡華') -> not reserved, requires_manual_review
        bg_1036 = store.conn.execute(
            "SELECT context_json FROM entries "
            "WHERE source_table='unit_background' AND record_key='unit_id=103601' AND field_path='unit_name'"
        ).fetchone()
        bg_meta = json.loads(str(bg_1036["context_json"]))["glossary_v3_name"]
        assert bg_meta["resolved"] is False
        assert bg_meta["reserved_from_llm_workpack"] is False
        assert bg_meta["requires_manual_review"] is True

        # Informational jp_diff_en_agree (111801 'ぺコリーヌ（ニューイヤー）') preserves reservation
        prof_1118 = store.conn.execute(
            "SELECT context_json FROM entries "
            "WHERE source_table='unit_profile' AND record_key='unit_id=111801' AND field_path='unit_name'"
        ).fetchone()
        p1118_meta = json.loads(str(prof_1118["context_json"]))["glossary_v3_name"]
        assert p1118_meta["informational_discrepancies"] == ["jp_diff_en_agree"]
        assert p1118_meta["review_discrepancies"] == []
        assert p1118_meta["reserved_from_llm_workpack"] is True
        assert p1118_meta["requires_manual_review"] is False

        # Snapshot provenance markers
        snap_prov = json.loads(str(store.latest_snapshot()["provenance_json"]))
        assert snap_prov["glossary"]["profile"] == GLOSSARY_PROFILE_V3
        assert snap_prov["glossary"]["glossary_terms_sync"] == "skipped"
        assert snap_prov["glossary"]["units_display_source"] == "v3_composer"

    # Cross-profile workspace guard: v2 downstream commands fail closed on v3-extracted workspace!
    for held_v2_cmd in (["split"], ["seed"], ["export", "--dry-run"], ["run", "--backend", "prepare"], ["finish"]):
        rc_blocked = cli.main(
            [
                "--json",
                "--glossary-profile",
                GLOSSARY_PROFILE_V2,
                "--derived-db",
                str(db_path),
                "--tl-root",
                str(tl_root),
                "--workspace-db",
                str(cfg.workspace_db_path),
                *held_v2_cmd,
            ]
        )
        err_out = json.loads(capsys.readouterr().out)
        assert rc_blocked == 4
        assert err_out["error"] == "GLOSSARY_PROFILE_ERROR"

    with WorkspaceStore(cfg.workspace_db_path) as store:
        v2_cfg = load_config(
            project_root=repo_root(),
            overrides={
                "derived_db_path": str(db_path),
                "priconne_tl_root": str(tl_root),
                "glossary_profile": GLOSSARY_PROFILE_V2,
                "workspace_db_path": str(cfg.workspace_db_path),
            },
        )
        with pytest.raises(GlossaryProfileError):
            run_full_pipeline(cfg=v2_cfg, store=store, backend_name="prepare")
        with pytest.raises(GlossaryProfileError):
            run_finish_pipeline(cfg=v2_cfg, store=store)

    # Repeat v3 extract is idempotent and produces identical payload (excluding snapshot_id)
    rc2 = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "extract",
        ]
    )
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert out2["new_entries"] == 0
    assert out2["unchanged_entries"] == out2["total_extracted"]
    report2 = json.loads(Path(out2["naming_report_json_path"]).read_text(encoding="utf-8"))
    assert report2["run_metadata"]["snapshot_id"] != report1["run_metadata"]["snapshot_id"]
    assert report2["payload"] == payload1

    # No stale cache: updating v3 glossary on disk immediately updates glossary_sha256
    _write_v3_glossary(v3_path, _make_rt03_v3_glossary_dict(updated_at="2026-12-19"))
    rc3 = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "extract",
        ]
    )
    out3 = json.loads(capsys.readouterr().out)
    assert rc3 == 0
    assert out3["glossary_sha256"] != out1["glossary_sha256"]

    # status stays allowed under v3
    rc_status = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--workspace-db",
            str(cfg.workspace_db_path),
            "status",
        ]
    )
    assert rc_status == 0
    capsys.readouterr()

    # Fresh v2 extract restores v2 downstream eligibility
    rc_v2_restore = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V2,
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "extract",
        ]
    )
    v2_out = json.loads(capsys.readouterr().out)
    assert rc_v2_restore == 0
    assert set(v2_out) == set(ExtractResult(1, "", "", 0, 0, 0, 0, 0, 0, 0).to_dict())
    assert v2_out["glossary_profile"] == GLOSSARY_PROFILE_V2

    # Fresh v2 extract restores v2 downstream eligibility: export now passes the
    # cross-profile guard (not exit 4 / GLOSSARY_PROFILE_ERROR) and reaches conflict
    # detection for the two deliberately seeded 'キョウカ' translations.
    rc_v2_export = cli.main(
        [
            "--json",
            "--glossary-profile",
            GLOSSARY_PROFILE_V2,
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "export",
            "--dry-run",
        ]
    )
    export_out = json.loads(capsys.readouterr().out)
    assert rc_v2_export == 5
    assert export_out["error"] == "EXPORT_CONFLICT"
    assert export_out["conflicts"][0]["distinct_en"] == ["EmblemKyoka", "WrongKyouka"]


def test_v3_candidate_key_conflict_mixed_resolution_and_report_io_warning(
    tmp_path: Path, monkeypatch: pytest.CaptureFixture[str]
) -> None:
    # Build a synthetic DB where the exact same JP string ('マホ') appears in two distinct
    # unit_overrides contexts that resolve differently: e.g. unit_data 139301 has 'マホ' (overridden to 'Maho (GuP)')
    # while unit_profile 139301 is withheld to lexical 'Maho' -> same key_collapsed_sha with conflicting EN!
    db_path = _build_rt03_derived_db(tmp_path / "conflict.db")
    conn = sqlite3.connect(str(db_path))
    try:
        # Set unit_data 139301 unit_name='マホ' (authoritative override still -> 'Maho (GuP)')
        # while unit_profile 139301 unit_name='マホ' (withheld -> 'Maho') AND unit_background 103601='氷川 鏡華'
        conn.execute("UPDATE unit_data SET unit_name = '\u30de\u30db' WHERE unit_id = 139301")
        # Also set unit_background 110701 to 'マホ（ガルパン）' (unresolved if unknown? No, let's test mixed
        # resolved & unresolved on 'マホ（）' vs no, same ksha requires same trimmed_collapsed text!).
        # Use unit_data 193001 vs unit_profile or custom: add a second unit_background with exact '謎の召喚獣（試作）'
        # isn't mixed; instead: 'マホ' in unit_data (resolved) vs wait - same JP text resolves differently only
        # when one has override and one doesn't. If one has unresolved override? Or test mixed_resolved_and_unresolved
        # via unit_override where unit_data is resolved ('Maho (GuP)') and secondary fails? No, Branch A lexical
        # is still 'Maho'. How can identical JP text resolve in one name field and stay unresolved in another?
        # Non-playable unit_data 900099 ('未登録JP') mapped in non_playable_units -> resolved;
        # another unit's unit_profile ('未登録JP') with NO non_playable_units record -> unresolved!
        conn.execute(
            "INSERT INTO unit_data(unit_id, atk_type, comment, guild_id, kana, rarity, unit_name) "
            "VALUES (900099, 1, '', 0, '', 1, '\u672a\u767b\u9332\uff2a\uff30')"
        )
        conn.execute(
            "INSERT INTO unit_background(unit_id, bg_id, unit_name, bg_name) "
            "VALUES (110701, 9, '\u672a\u767b\u9332\uff2a\uff30', '\u80cc\u666f')"
        )
        conn.commit()
    finally:
        conn.close()

    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json")
    snap = load_glossary_v3(v3_path)
    tl_root = create_synthetic_priconne_tl(tmp_path / "PriconneRe-TL")
    cfg = _make_cfg(tmp_path, db_path, tl_root, v3_path)

    # Simulate post-commit report I/O failure -> structured warning while preserving committed snapshot_id
    def _fail_write(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
        raise PermissionError("simulated disk read-only")

    monkeypatch.setattr("mimi.extract.extractor.write_v3_naming_reports", _fail_write)

    with WorkspaceStore(cfg.workspace_db_path) as store:
        res = extract_derived_db(
            store=store,
            derived_db_path=db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=snap,
            reports_dir=cfg.reports_dir,
            glossary_path=v3_path,
        )
        assert res.snapshot_id >= 1
        assert res.naming_report_json_path == ""
        assert res.naming_report_md_path == ""
        assert any("Failed to write v3 naming reports" in w for w in res.warnings)
        assert res.naming_summary is not None
        assert res.naming_summary["shared_keys_with_candidate_en_conflict"] >= 1
        assert "candidate_key_en_conflict" in res.naming_summary["discrepancies_by_kind"]
        assert "mixed_resolved_and_unresolved" in res.naming_summary["discrepancies_by_kind"]

        # Verify mixed_resolved_and_unresolved attaches to BOTH name entries on that key
        mixed_rows = store.conn.execute(
            "SELECT context_json FROM entries WHERE decoded_jp = '\u672a\u767b\u9332\uff2a\uff30'"
        ).fetchall()
        assert len(mixed_rows) == 2
        for r in mixed_rows:
            meta = json.loads(str(r["context_json"]))["glossary_v3_name"]
            assert "mixed_resolved_and_unresolved" in meta["review_discrepancies"]
            assert meta["reserved_from_llm_workpack"] is False


def test_v3_extract_cp1252_stdout_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _build_rt03_derived_db(tmp_path / "inputs" / "master_cdb_derived.db")
    tl_root = create_synthetic_priconne_tl(tmp_path / "PriconneRe-TL")
    v3_path = _write_v3_glossary(tmp_path / "v3" / "glossary.json")
    cfg = _make_cfg(tmp_path, db_path, tl_root, v3_path)
    monkeypatch.setenv("MIMI_REPORTS_DIR", str(cfg.reports_dir))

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
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "extract",
        ]
    )
    cp1252_stdout.flush()
    payload = json.loads(raw_buf.getvalue().decode("cp1252", errors="strict"))
    assert rc == 0
    assert payload["glossary_profile"] == GLOSSARY_PROFILE_V3
    assert payload["snapshot_id"] >= 1
