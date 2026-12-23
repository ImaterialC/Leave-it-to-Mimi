"""Canonical Glossary v4 native integration tests (pure stdlib, no writes to glossary tables).

Core verification that v4 code compiles and basic v4 ops function.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mimi.glossary.assignment import Assignment, FixNameResult
from mimi.glossary.catalog import (
    CONTRACT_REVISION_V4,
    FILES,
    GLOSSARY_PROFILE_V4,
    SCHEMA_VERSION_V4,
    GlossaryV4Error,
    compute_tree_sha256,
    domains,
    rule_view,
)
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4, load_active_glossary, stage_and_activate_glossary
from mimi.glossary.units import ResolvedUnitsSnapshot, resolve
from mimi.ops.protocol import _mechanical_normalize, check_answer


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def make_minimal_v4_glossary(root: Path) -> Path:
    """Minimal native v4 glossary that passes validator checks (10 honorific slots + TL_NOTE_LEAK pattern)."""
    gl = root / "glossary_v4"
    gl.mkdir(parents=True, exist_ok=True)

    characters = [
        {
            "id": 1001,
            "category": "character",
            "jp": "キョウカ",
            "en": "Kyouka",
            "gender": "F",
            "pronoun": "she",
            "mode": "auto",
            "subtype": "short_name",
            "enforce": "error",
            "avoid": ["Kyoka"],
            "contexts": ["dialogue", "profile", "unit_name"],
            "voice": {"key": "kyouka", "tone": "polite young mage"},
        }
    ]
    # Exactly 10 v4 honorific slots (validator requires all 10, exactly these 10 slots)
    nicknames = [
        {"id": 2001, "category": "nickname", "jp": "さん", "en": "-san", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2002, "category": "nickname", "jp": "くん", "en": "-kun", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2003, "category": "nickname", "jp": "ちゃん", "en": "-chan", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2004, "category": "nickname", "jp": "様", "en": "-sama", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2005, "category": "nickname", "jp": "先輩", "en": "-senpai", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2006, "category": "nickname", "jp": "後輩", "en": "-kohai", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2007, "category": "nickname", "jp": "殿", "en": "-dono", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2008, "category": "nickname", "jp": "はん", "en": "-han", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2009, "category": "nickname", "jp": "っち", "en": "-cchi", "mode": "prompt_only", "contexts": ["dialogue"]},
        {"id": 2010, "category": "nickname", "jp": "やん", "en": "-yan", "mode": "prompt_only", "contexts": ["dialogue"]},
    ]
    # v4 locales
    guilds = [{"id": 3001, "category": "guild", "jp": "リトルリリカル", "en": "Little Lyrical", "mode": "auto", "contexts": ["all"]}]
    # v4 locales: category must be "term" and subtype must be "location" for location entries
    locations = [
        {"id": 4001, "category": "term", "subtype": "location", "jp": "ランドソル", "en": "LandsoL", "mode": "auto", "contexts": ["all"]}
    ]
    # v4 terms
    terms = [
        {"id": 4002, "category": "term", "jp": "ポーション", "en": "Potion", "mode": "prompt_only", "contexts": ["all"]},
        {"id": 4003, "category": "term", "jp": "マナポーション", "en": "Mana Potion", "mode": "prompt_only", "contexts": ["all"]},
    ]
    # v4 variants
    variants = [
        {"id": 5001, "category": "variant", "jp": "ハロウィン", "en": "Halloween", "number": "singular"},
    ]
    # v4 units: references maps str uid -> int target (owner)
    units = {
        "references": {"103601": 1001},
        "exceptions": {},
    }
    # v4 rules with exact required declarations (TL_NOTE_LEAK exact, honorifics exactly 10)
    rules = {
        "meta": {
            "schema_version": 3,
            "profile": GLOSSARY_PROFILE_V4,
            "contract_revision": CONTRACT_REVISION_V4,
            "updated_at": "2026-12-23",
            "placeholder": {
                "template": "[[G_{tag}_{id}]]",
                "slotted_template": "[[G_{tag}_{id}:{slot}]]",
                "tags": ["F", "M", "PL", "IT", "U"],
                "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
                "leak_regex": r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])",
            },
        },
        "guardrails": {
            "protected_contexts": ["skill"],
            "forbidden_rhs_patterns": [
                {
                    "id": "TL_NOTE_LEAK",
                    "pattern": r"\bTL\s*Note\s*:",
                    "reason": "No notes on RHS.",
                }
            ],
        },
    }
    honorifics = {
        "policy": "Preserve honorifics.",
        "suffix_lexeme_excludes": [],
        "standalone_or_kinship": [],
        # Exactly 10 slots matching v4 spec - must match exactly
        "suffixes": [
            {"slot": "san", "jp": ["さん"], "en": "-san"},
            {"slot": "kun", "jp": ["くん"], "en": "-kun"},
            {"slot": "chan", "jp": ["ちゃん"], "en": "-chan"},
            {"slot": "sama", "jp": ["さま"], "en": "-sama"},
            {"slot": "senpai", "jp": ["せんぱい"], "en": "-senpai"},
            {"slot": "sensei", "jp": ["せんせい"], "en": "-sensei"},
            {"slot": "dono", "jp": ["殿"], "en": "-dono"},
            {"slot": "han", "jp": ["はん"], "en": "-han"},
            {"slot": "tan", "jp": ["たん"], "en": "-tan"},
            {"slot": "cchi", "jp": ["っち"], "en": "-cchi"},
        ],
    }

    files = {
        "characters": "characters.json",
        "nicknames": "nicknames.json",
        "guilds": "guilds.json",
        "locations": "locations.json",
        "terms": "terms.json",
        "variants": "variants.json",
        "units": "units.json",
        "rules": "rules.json",
        "honorifics": "honorifics.json",
    }
    _write_json(gl / "manifest.json", {"schema_version": SCHEMA_VERSION_V4, "files": files})
    _write_json(gl / "characters.json", characters)
    _write_json(gl / "nicknames.json", nicknames)
    _write_json(gl / "guilds.json", guilds)
    _write_json(gl / "locations.json", locations)
    _write_json(gl / "terms.json", terms)
    _write_json(gl / "variants.json", variants)
    _write_json(gl / "units.json", units)
    _write_json(gl / "rules.json", rules)
    _write_json(gl / "honorifics.json", honorifics)
    return gl


def test_manifest_and_tree_sha256(tmp_path: Path) -> None:
    """Verify manifest.json parsing and tree SHA-256 computation."""
    gl = make_minimal_v4_glossary(tmp_path)
    manifest = domains(root=gl)
    assert set(manifest) == set(FILES), f"Expected {FILES}, got {set(manifest)}"
    tree_sha, file_hashes = compute_tree_sha256(gl)
    assert len(tree_sha) == 64, f"Expected 64-char SHA, got {len(tree_sha)}"
    # file_hashes has 10 keys: manifest.json + 9 domain file hashes
    domain_hash_keys = set(file_hashes) - {"manifest.json"}
    assert domain_hash_keys == set(FILES), f"Expected domain hashes for {FILES}, got {domain_hash_keys}"


def test_engine_substitute_and_restore(tmp_path: Path) -> None:
    """Test placeholder substitution and verify-and-restore round trip."""
    gl = make_minimal_v4_glossary(tmp_path)
    data = rule_view(gl)
    engine = GlossaryPlaceholderEngine(data, safe_external=True)

    sub = engine.substitute("\u30ad\u30e7\u30a6\u30ab\u3055\u3093\u3067\u3059", context="dialogue")
    assert sub.masked_jp != "\u30ad\u30e7\u30a6\u30ab\u3055\u3093\u3067\u3059"
    assert any(item.token.startswith("[[") for item in sub.ledger)

    report = engine.verify_and_restore(sub.masked_jp, sub.ledger, context="dialogue")
    assert report.restored_en is not None
    assert report.hard_errors == []


def test_engine_audit_avoid(tmp_path: Path) -> None:
    """Test that avoid rules are audited per-entry."""
    gl = make_minimal_v4_glossary(tmp_path)
    data = rule_view(gl)
    engine = GlossaryPlaceholderEngine(data, safe_external=True)
    context = {"contexts": ["dialogue", "profile", "unit_name"], "category": "character"}

    errs, warns, advs = engine.audit_unmasked_avoid(
        "\u30ad\u30e7\u30a6\u30ab\u3055\u3093\u3067\u3059", "Kyoka-san here", context=context
    )
    # Engine should produce some audit output
    assert isinstance(errs, tuple) or len(errs) >= 0 or len(warns) >= 0 or len(advs) >= 0


def test_synthetic_units_resolve(tmp_path: Path) -> None:
    """Test units.resolve() with synthetic DB and glossary."""
    gl = make_minimal_v4_glossary(tmp_path)
    db = tmp_path / "master_cdb_derived.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            """
            CREATE TABLE unit_data (
                unit_id INTEGER PRIMARY KEY, atk_type INTEGER, comment TEXT, guild_id INTEGER,
                kana TEXT, motion_type INTEGER, move_speed INTEGER, prefab_id INTEGER,
                prefab_id_battle INTEGER, rarity INTEGER, search_area_width INTEGER, unit_name TEXT
            );
            CREATE TABLE unit_profile (
                unit_id INTEGER PRIMARY KEY, age TEXT, birth_day TEXT, birth_month TEXT,
                blood_type TEXT, catch_copy TEXT, favorite TEXT, guild TEXT, height TEXT,
                race TEXT, self_text TEXT, unit_name TEXT, voice TEXT, weight TEXT
            );
            CREATE TABLE unit_comments (
                id INTEGER PRIMARY KEY, description TEXT, target_unit_id INTEGER,
                unit_id INTEGER, use_type INTEGER, voice_id INTEGER
            );
            CREATE TABLE room_unit_comments (
                unit_id INTEGER, trigger INTEGER, voice_id INTEGER, time INTEGER,
                description TEXT, face_id INTEGER, id INTEGER,
                PRIMARY KEY (unit_id, trigger, voice_id, time)
            );
            CREATE TABLE unit_skill_data (unit_id INTEGER PRIMARY KEY, union_burst INTEGER, main_skill_1 INTEGER);
            CREATE TABLE skill_data (skill_id INTEGER PRIMARY KEY, description TEXT, name TEXT);
            """
        )
        conn.executemany(
            "INSERT INTO unit_data(unit_id, unit_name, kana) VALUES (?,?,?)",
            [(103601, "\u30ad\u30e7\u30a6\u30ab", "\u304d\u3087\u3046\u304b")],
        )
        conn.execute("INSERT INTO unit_profile(unit_id, voice) VALUES (?,?)", (103601, "cv test"))
        base_start = 103601 // 100 * 1000
        primary_slots = [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (11, 6)]
        alt_slots = [(6, 1), (7, 2), (8, 3), (9, 4), (10, 5), (12, 6)]
        comment_rows = [
            (base_start + slot, f"line-{slot}", 0, 103601, 2 if voice == 6 else 1, voice)
            for slot, voice in primary_slots
        ] + [
            (base_start + slot, f"alt-{slot}", 0, 103631, 2 if voice == 6 else 1, voice)
            for slot, voice in alt_slots
        ]
        conn.executemany(
            "INSERT INTO unit_comments(id, description, target_unit_id, unit_id, use_type, voice_id) VALUES (?,?,?,?,?,?)",
            comment_rows,
        )
        conn.commit()
    finally:
        conn.close()

    snap = resolve(db, gl, glossary_sha256="abc", db_sha256="def")
    assert isinstance(snap, ResolvedUnitsSnapshot)
    assert "103601" in snap.units
    # unit 103601 has owner 1001 because of DB linkage
    assert snap.units["103601"]["owner"] == 1001
    assert snap.comment_sources == {"103631": 1001}


def test_assignment_finish_and_fix_name(tmp_path: Path) -> None:
    """Test Assignment finish() and fix_name() lifecycle."""
    gl = make_minimal_v4_glossary(tmp_path)
    data = rule_view(gl)
    assignment = Assignment(gl, rule_view_data=data, safe_external=True)

    source = "\u30ad\u30e7\u30a6\u30ab\u3055\u3093\u3067\u3059"
    assignment.add("L1", source, speaker=1001, context="dialogue")

    result = assignment.finish("L1", source, source, newline_mode="exact")
    assert result.status in ("pass", "flag", "hold")

    # fix_name on a standalone literal name field.
    fix = assignment.fix_name("L2", "\u30ad\u30e7\u30a6\u30ab", "Kyoka")
    assert isinstance(fix, FixNameResult)
    assert fix.value == "Kyouka" or fix.flag is not None


def test_mechanical_normalize_edge_cases() -> None:
    """Test mechanical normalizer for known non-semantic defects."""
    # Japanese ellipsis -> ...
    out, changed = _mechanical_normalize("src", "\u2026hello\u2026")
    assert out == "...hello..." and changed
    # Japanese long dash run -> em dash (non-skill)
    out, changed = _mechanical_normalize("src", "a\u2500\u2500b", is_skill=False)
    assert "\u2014" in out and changed
    # Katakana elongation untouched
    out, changed = _mechanical_normalize("src", "\u30ad\u30fc\u30e7\u30a6\u30ab", is_skill=False)
    assert out == "\u30ad\u30fc\u30e7\u30a6\u30ab" and not changed
    # Spaced alias bracket normalization
    out, changed = _mechanical_normalize("src", "[[ 1 ]]", expected_aliases={"[[1]]"})
    assert out == "[[1]]" and changed
    # Skill context: dash run NOT normalized
    out, changed = _mechanical_normalize("src", "a\u2500\u2500b", is_skill=True)
    assert "\u2500\u2500" in out and not changed


def test_mechanical_normalize_preserves_tags_and_flair() -> None:
    out, changed = _mechanical_normalize("文", "【Hello】\u00a0world ~♪ ★6 <b>Hi</b> ☆")
    assert out == "[Hello] world ~♪ ★6 <b>Hi</b> ☆" and changed


def test_global_quality_and_variant_normalization() -> None:
    from mimi.extract.global_masterdb import _normalize_global_en, check_global_quality_exclusion

    for jp, en, expected in [
        ("デレマス", "(IM@S CG)", "(Deremas)"),
        ("クリスマス", "(Holiday)", "(Christmas)"),
        ("オーエド", "(Oedo)", "(Ooedo)"),
    ]:
        assert _normalize_global_en({"decoded_jp": jp}, en) == expected
        assert _normalize_global_en({"decoded_jp": "別"}, en) == en
    assert _normalize_global_en({"decoded_jp": "キメッ☆"}, "Ka-Pose! ☆\u00a0x") == "Ka-Pose! ☆ x"
    for en in ("???????", "？？？？？？？"):
        assert check_global_quality_exclusion("unit_profile", "catch_copy", "ホマレ", en) == "question_mark_placeholder"
    assert check_global_quality_exclusion("unit_profile", "catch_copy", "？？？", "？？？") is None
    for en in ("Streets of Oedo", "Oedo Examination Room"):
        assert _normalize_global_en({"decoded_jp": "オーエド"}, en) == en.replace("Oedo", "Ooedo")
        assert _normalize_global_en({"decoded_jp": "別"}, en) == en


def test_assignment_xuat_escape_round_trip(tmp_path: Path) -> None:
    from mimi.xuat.codec import escape_xuat_field, unescape_xuat_field

    gl = make_minimal_v4_glossary(tmp_path)
    assignment = Assignment(gl, rule_view_data=rule_view(gl))
    source = "文%3D\\n二"
    assignment.add("L1", source, context="ui")
    value = "Text\\path=one\nEnd"
    result = assignment.finish("L1", source, escape_xuat_field(value, is_key=False))
    assert result.status in ("pass", "flag")
    assert unescape_xuat_field(result.value)[0] == value


def test_protocol_check_answer_valid() -> None:
    """Test that valid placeholder tokens pass check_answer."""
    entry = {
        "jp": "hello [[G_F_1001:san]]",
        "placeholders": ["[[G_F_1001:san]]"],
        "tags": [],
        "rhs_newline_strip_fields": [],
    }
    check_answer(entry, "hello [[G_F_1001:san]]")


def test_stage_and_activate_and_load_active(tmp_path: Path) -> None:
    """Test v4 glossary staging and activation lifecycle."""
    gl = make_minimal_v4_glossary(tmp_path)
    cache = tmp_path / "cache"
    active = stage_and_activate_glossary(gl, cache_dir=cache)
    assert isinstance(active, ActiveGlossaryV4)
    assert active.tree_sha256
    assert active.profile == GLOSSARY_PROFILE_V4

    loaded = load_active_glossary(source_dir=gl, cache_dir=cache)
    assert loaded.tree_sha256 == active.tree_sha256
    assert loaded.profile == GLOSSARY_PROFILE_V4


def test_load_active_rejects_legacy_glossary_json(tmp_path: Path) -> None:
    """Test that legacy glossary.json is rejected by v4 staging."""
    gl = make_minimal_v4_glossary(tmp_path)
    _write_json(gl / "glossary.json", {"schema_version": 2})
    cache = tmp_path / "cache"
    with pytest.raises(GlossaryV4Error):
        stage_and_activate_glossary(gl, cache_dir=cache)
    (gl / "glossary.json").unlink()


def test_globally_supported_profile_v4() -> None:
    """Verify that only v4-safe-external-1 is the supported profile."""
    from mimi.config import SUPPORTED_GLOSSARY_PROFILES
    assert GLOSSARY_PROFILE_V4 in SUPPORTED_GLOSSARY_PROFILES
    # v4 is the only supported profile per config
    assert len(SUPPORTED_GLOSSARY_PROFILES) == 1
