"""Focused synthetic tests for the isolated Glossary v3 display composer."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from mimi.extract import glossary_v3 as v3
from mimi.extract import glossary_v3_display as disp


@pytest.fixture
def glossary() -> dict[str, Any]:
    """Synthetic v3 glossary fixture modeled on pinned display conformance vectors."""
    return {
        "$schema": "./glossary.schema.json",
        "schema_version": 3,
        "meta": {
            "role": "Synthetic display fixture",
            "updated_at": "2026-12-18",
            "policy": {},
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
                "id": 1901,
                "category": "character",
                "jp": "ミラ",
                "en": "Mira",
                "aliases_jp": ["ミラ　ちゃん", "ア ＆ イ"],
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "db_ref": {"base_unit_id": 190101},
                "voice_id": "mira",
            },
            {
                "id": 1902,
                "category": "character",
                "jp": "エクレール",
                "en": "Éclair",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1903,
                "category": "character",
                "jp": "タマキ",
                "en": "Tamaki",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1906,
                "category": "character",
                "jp": "美羅",
                "en": "Mira",
                "entity_id": 1901,
                "surface_role": "alias",
                "mode": "auto",
            },
            {
                "id": 1908,
                "category": "character",
                "jp": "リン",
                "en": "Rin",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "context_gated",
                "contexts": ["dialogue"],
            },
            {
                "id": 2901,
                "category": "nickname",
                "jp": "ミラ殿",
                "en": "Lady Mira",
                "entity_id": 1901,
                "surface_role": "nickname",
                "mode": "auto",
            },
            {
                "id": 3901,
                "category": "guild",
                "jp": "星団",
                "en": "Starlight Guild",
                "mode": "prompt_only",
            },
            {
                "id": 4901,
                "category": "term",
                "jp": "魔法",
                "en": "Magic",
                "mode": "prompt_only",
            },
            {
                "id": 5901,
                "category": "variant",
                "jp": "夏",
                "en": "Summer",
                "aliases_jp": ["水着 ＆ 浴衣"],
                "contexts": ["unit_name"],
                "mode": "scoped",
            },
            {
                "id": 5902,
                "category": "variant",
                "jp": "カフェ",
                "en": "Café",
                "contexts": ["unit_name"],
                "mode": "scoped",
            },
            {
                "id": 5903,
                "category": "variant",
                "jp": "ゲスト",
                "en": "Guest",
                "contexts": ["unit_name"],
                "mode": "scoped",
            },
        ],
        "unit_overrides": {
            "190101": {
                "entry_id": 1901,
                "variant_entry_id": 5901,
                "display_en": "Mira (Summer)",
            },
            "190102": {
                "entry_id": 1901,
                "display_en": "Mira (Guest)",
            },
            "190801": {
                "entry_id": 1908,
                "variant_entry_id": 5903,
                "base_en": "Rin",
                "variant_en": "Guest",
                "display_en": "Rin (Guest)",
            },
        },
        "non_playable_units": {
            "190103": {
                "entry_id": 1901,
                "display_en": "Guest",
            },
            "427101": {
                "display_en": "Skull Father",
            },
        },
        "honorifics": {
            "policy": "Synthetic policy.",
            "suffixes": [
                {"slot": slot, "jp": [jp], "en": f"-{slot}"}
                for slot, jp in (
                    ("san", "さん"),
                    ("kun", "くん"),
                    ("chan", "ちゃん"),
                    ("sama", "さま"),
                    ("senpai", "せんぱい"),
                    ("sensei", "せんせい"),
                    ("dono", "殿"),
                    ("han", "はん"),
                    ("tan", "たん"),
                    ("cchi", "っち"),
                )
            ],
            "suffix_lexeme_excludes": [],
            "standalone_or_kinship": [],
        },
        "character_voices": [
            {
                "voice_id": "mira",
                "entity_id": 1901,
                "exclude_unit_ids": [190102],
                "first_person_jp": ["私"],
                "calls_yuuki": "",
                "speech_markers_jp": [],
                "tone": "Synthetic tone.",
                "tl_guidance": "Synthetic guidance.",
            }
        ],
        "guardrails": {
            "forbidden_rhs_patterns": [
                {
                    "id": "TL_NOTE_LEAK",
                    "pattern": r"\bTL\s*Note\s*:",
                    "reason": "Synthetic reason.",
                }
            ],
            "protected_contexts": [],
        },
    }


def _load(tmp_path: Path, data: dict[str, Any], name: str = "glossary.json") -> v3.GlossarySnapshot:
    path = tmp_path / name
    path.write_bytes(json.dumps(data, ensure_ascii=True).encode("utf-8"))
    return v3.load_glossary_v3(path)


def test_pinned_three_display_projections(tmp_path: Path, glossary: dict[str, Any]) -> None:
    """Cover pinned conformance projections: unit-override, npc-display, variant-display."""
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    # unit-override: exact unit_id match without optional variant_entry_id / base_en / variant_en
    ov = composer.resolve_unit("ignored", unit_id=190102)
    assert ov.resolved is True
    assert ov.source == "unit_override"
    assert ov.display_en == "Mira (Guest)"
    assert ov.file_stem == "Mira(Guest)_190102"
    assert ov.stem_strategy == "display_compact"
    assert ov.base_en is None
    assert ov.variant_en is None
    assert ov.display_ref_entry_id == 1901
    assert ov.display_ref_variant_entry_id is None

    # npc-display: exact non_playable_units match
    npc = composer.resolve_unit("ignored", unit_id=190103)
    assert npc.resolved is True
    assert npc.source == "non_playable_unit"
    assert npc.display_en == "Guest"
    assert npc.file_stem == "Guest_190103"
    assert npc.stem_strategy == "display_compact"
    assert npc.base_en is None
    assert npc.variant_en is None
    assert npc.display_ref_entry_id == 1901

    # variant-display: lexical composition without unit_id
    var = composer.resolve_unit("ミラ（夏）")
    assert var.resolved is True
    assert var.source == "character_variant"
    assert var.display_en == "Mira (Summer)"
    assert var.file_stem is None
    assert var.stem_strategy is None
    assert var.base_en == "Mira"
    assert var.variant_en == "Summer"
    assert var.matched_base_entry_ids == (1901,)
    assert var.matched_variant_entry_ids == (5901,)


def test_normalized_alias_and_variant_composition(tmp_path: Path, glossary: dict[str, Any]) -> None:
    snapshot = _load(tmp_path, glossary)
    composer = disp.GlossaryV3DisplayComposer(snapshot)

    # Exact normalization parity with loader
    for raw in (" ア\u3000＆\u3000イ ", "ア & イ", "ア＆イ", "ア&イ"):
        assert disp.normalize_display_key(raw) == v3._normalize_display_key(raw) == "ア&イ"

    # Inline aliases_jp + normalized ampersand/whitespace on both character and variant
    res = composer.resolve_unit(" ア\u3000&\u3000イ （ 水着＆浴衣 ） ", unit_id=190150)
    assert res.resolved is True
    assert res.source == "character_variant"
    assert res.display_en == "Mira (Summer)"
    assert res.file_stem == "Mira(Summer)_190150"
    assert res.stem_strategy == "components"
    assert res.matched_base_entry_ids == (1901,)
    assert res.matched_variant_entry_ids == (5901,)

    # Linked character alias entry + ASCII parentheses
    alias_res = composer.resolve_unit("美羅(夏)", unit_id=190151)
    assert alias_res.resolved is True
    assert alias_res.display_en == "Mira (Summer)"
    assert alias_res.file_stem == "Mira(Summer)_190151"
    assert alias_res.matched_base_entry_ids == (1906,)
    assert alias_res.matched_variant_entry_ids == (5901,)

    # Whitespace-collapsed inline alias + pre-split helper
    parts_res = composer.resolve_unit_parts("  ミラ   ちゃん ", "水着  ＆  浴衣", unit_id=190152)
    assert parts_res.display_en == "Mira (Summer)"
    assert parts_res.file_stem == "Mira(Summer)_190152"

    # Non-character/non-variant categories do not resolve as unit display names
    for non_unit_jp in ("ミラ殿", "星団", "魔法"):
        non_unit = composer.resolve_unit(non_unit_jp, unit_id=190190)
        assert non_unit.resolved is False
        assert non_unit.display_en is None
        assert non_unit.unresolved_reason == "unknown_base"
        assert non_unit.file_stem == "Unit_190190"


def test_equal_en_distinct_ids_order_independent_without_identity_selection(
    tmp_path: Path, glossary: dict[str, Any]
) -> None:
    """Equal-EN multi-ID keys yield agreed spelling without picking a canonical ID by order."""
    # Add second distinct canonical character sharing normalized key "リン" (disjoint contexts)
    glossary["entries"].append(
        {
            "id": 1911,
            "category": "character",
            "jp": " リン ",
            "en": "Rin",
            "gender": "F",
            "pronoun": "she",
            "gender_status": "verified",
            "mode": "context_gated",
            "contexts": ["ui"],
        }
    )
    # Add second distinct active variant sharing normalized key "夏" with equal EN
    glossary["entries"].append(
        {
            "id": 5911,
            "category": "variant",
            "jp": " 夏 ",
            "en": "Summer",
            "contexts": ["unit_name"],
            "mode": "scoped",
        }
    )

    forward_snap = _load(tmp_path, glossary, "forward.json")
    glossary["entries"].reverse()
    reverse_snap = _load(tmp_path, glossary, "reverse.json")

    fwd = disp.resolve_unit_display(forward_snap, "リン（夏）", unit_id=190899)
    rev = disp.resolve_unit_display(reverse_snap, "リン（夏）", unit_id=190899)

    assert fwd == rev
    assert fwd.resolved is True
    assert fwd.display_en == "Rin (Summer)"
    assert fwd.file_stem == "Rin(Summer)_190899"
    assert fwd.matched_base_entry_ids == (1908, 1911)
    assert fwd.matched_variant_entry_ids == (5901, 5911)
    assert fwd.has_multi_id_base is True
    assert fwd.has_multi_id_variant is True
    assert fwd.display_ref_entry_id is None
    assert fwd.display_ref_variant_entry_id is None

    # No speaker or voice inference attributes on DisplayResolution even for voiced entries
    voiced = disp.resolve_unit_display(forward_snap, "ミラ", unit_id=190199)
    assert voiced.display_en == "Mira"
    for forbidden_attr in ("voice_id", "speaker_id", "canonical_entity_id", "entity_id"):
        assert not hasattr(voiced, forbidden_attr)


def test_deprecated_entries_do_not_resolve_or_auto_follow(
    tmp_path: Path, glossary: dict[str, Any]
) -> None:
    glossary["entries"].extend(
        [
            {
                "id": 1920,
                "category": "character",
                "jp": "旧ミラ",
                "en": "Old Mira",
                "status": "deprecated",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 1921,
                "category": "character",
                "jp": "移行ミラ",
                "en": "Migrated Mira",
                "status": "deprecated",
                "replaced_by": 1901,
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "prompt_only",
            },
            {
                "id": 5920,
                "category": "variant",
                "jp": "旧夏",
                "en": "Old Summer",
                "status": "deprecated",
                "mode": "scoped",
            },
            {
                "id": 5921,
                "category": "variant",
                "jp": "移行夏",
                "en": "Migrated Summer",
                "status": "deprecated",
                "replaced_by": 5901,
                "mode": "scoped",
            },
        ]
    )
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    for jp, uid, reason in (
        ("旧ミラ", 192001, "unknown_base"),
        ("移行ミラ", 192101, "unknown_base"),
        ("ミラ（旧夏）", 190180, "unknown_variant"),
        ("ミラ（移行夏）", 190181, "unknown_variant"),
    ):
        res = composer.resolve_unit(jp, unit_id=uid)
        assert res.resolved is False
        assert res.source == "unresolved"
        assert res.display_en is None
        assert res.unresolved_reason == reason
        assert res.file_stem == f"Unit_{uid}"
        assert res.stem_strategy == "unit_id_fallback"


@pytest.mark.parametrize(
    ("jp", "uid", "reason", "expected_base", "expected_var"),
    [
        ("未知キャラ", 109901, "unknown_base", None, None),
        ("ミラ（未知）", 190199, "unknown_variant", "Mira", None),
        ("未知（夏）", 109902, "unknown_base", None, "Summer"),
        ("未知（不明）", 109903, "unknown_base_and_variant", None, None),
        ("   ", 109904, "empty_input", None, None),
        ("ミラ（）", 190198, "unknown_variant", "Mira", None),
        ("ミラ（　）", 190197, "unknown_variant", "Mira", None),
    ],
)
def test_unknown_base_and_variant_stay_explicitly_unresolved(
    tmp_path: Path,
    glossary: dict[str, Any],
    jp: str,
    uid: int,
    reason: str,
    expected_base: str | None,
    expected_var: str | None,
) -> None:
    """Unknown base/variant never synthesize English text; Unit_<id> is routing only."""
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    res = composer.resolve_unit(jp, unit_id=uid)
    assert res.resolved is False
    assert res.source == "unresolved"
    assert res.display_en is None
    assert res.unresolved_reason == reason
    assert res.base_en == expected_base
    assert res.variant_en == expected_var
    assert res.file_stem == f"Unit_{uid}"
    assert res.stem_strategy == "unit_id_fallback"

    lex = composer.resolve_lexical(jp)
    assert lex.resolved is False
    assert lex.display_en is None
    assert lex.unresolved_reason == reason
    assert lex.file_stem is None
    assert lex.stem_strategy is None


def test_custom_override_without_optional_fields_and_routing_fallbacks(
    tmp_path: Path, glossary: dict[str, Any]
) -> None:
    # Custom override without variant_entry_id, base_en, or variant_en
    glossary["unit_overrides"]["190105"] = {
        "entry_id": 1901,
        "display_en": "Mira — Café Special",
    }
    # Custom override with base_en only, while display_en adds custom suffix (no variant_en)
    glossary["unit_overrides"]["190106"] = {
        "entry_id": 1901,
        "base_en": "Mira",
        "display_en": "Mira (Promo)",
    }
    # Custom override whose display_en has no ASCII-foldable characters -> Unit_ID stem fallback
    glossary["unit_overrides"]["190107"] = {
        "entry_id": 1901,
        "display_en": "？？？",
    }
    # Override takes precedence over non_playable_units if the same unit_id appears in both
    glossary["unit_overrides"]["190103"] = {
        "entry_id": 1901,
        "display_en": "Mira (Override Priority)",
    }
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    # Complete explicit components on override -> components strategy
    complete = composer.resolve_unit("ignored", unit_id=190801)
    assert complete.display_en == "Rin (Guest)"
    assert complete.base_en == "Rin"
    assert complete.variant_en == "Guest"
    assert complete.display_ref_entry_id == 1908
    assert complete.display_ref_variant_entry_id == 5903
    assert complete.file_stem == "Rin(Guest)_190801"
    assert complete.stem_strategy == "components"

    # Ref-only override (entry_id + variant_entry_id, no base_en/variant_en): never invents components
    ref_only = composer.resolve_unit("ignored", unit_id=190101)
    assert ref_only.display_en == "Mira (Summer)"
    assert ref_only.base_en is None
    assert ref_only.variant_en is None
    assert ref_only.display_ref_entry_id == 1901
    assert ref_only.display_ref_variant_entry_id == 5901
    assert ref_only.file_stem == "Mira(Summer)_190101"
    assert ref_only.stem_strategy == "display_compact"

    # Custom display_en with no optional fields
    custom = composer.resolve_unit("ignored", unit_id=190105)
    assert custom.display_en == "Mira — Café Special"
    assert custom.base_en is None
    assert custom.variant_en is None
    assert custom.display_ref_variant_entry_id is None
    assert custom.file_stem == "Mira Cafe Special_190105"
    assert custom.stem_strategy == "display_compact"

    # Partial component (base_en only, display_en differs) keeps full display in fallback stem
    partial = composer.resolve_unit("ignored", unit_id=190106)
    assert partial.display_en == "Mira (Promo)"
    assert partial.base_en == "Mira"
    assert partial.variant_en is None
    assert partial.file_stem == "Mira(Promo)_190106"
    assert partial.stem_strategy == "display_compact"

    # Unfoldable display_en preserves verbatim display_en and falls back cleanly to Unit_ID
    unfoldable = composer.resolve_unit("ignored", unit_id=190107)
    assert unfoldable.resolved is True
    assert unfoldable.display_en == "？？？"
    assert unfoldable.file_stem == "Unit_190107"
    assert unfoldable.stem_strategy == "unit_id_fallback"

    # unit_overrides > non_playable_units precedence
    precedence = composer.resolve_unit("ミラ（夏）", unit_id=190103)
    assert precedence.source == "unit_override"
    assert precedence.display_en == "Mira (Override Priority)"
    assert precedence.file_stem == "Mira(Override Priority)_190103"


def test_npc_suffix_suppression(tmp_path: Path, glossary: dict[str, Any]) -> None:
    """NPC labels never append a variant suffix from JP input."""
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    npc_with_ref = composer.resolve_unit("ミラ（夏）", unit_id=190103)
    assert npc_with_ref.resolved is True
    assert npc_with_ref.source == "non_playable_unit"
    assert npc_with_ref.display_en == "Guest"
    assert npc_with_ref.file_stem == "Guest_190103"
    assert "(Summer)" not in npc_with_ref.display_en
    assert "(Summer)" not in (npc_with_ref.file_stem or "")

    npc_without_ref = composer.resolve_unit("スカル親父（夏）", unit_id=427101)
    assert npc_without_ref.resolved is True
    assert npc_without_ref.source == "non_playable_unit"
    assert npc_without_ref.display_en == "Skull Father"
    assert npc_without_ref.display_ref_entry_id is None
    assert npc_without_ref.file_stem == "Skull Father_427101"

    npc_parts = composer.resolve_unit_parts("ミラ", "夏", unit_id=190103)
    assert npc_parts.display_en == "Guest"
    assert npc_parts.file_stem == "Guest_190103"


def test_ascii_filename_folding_and_sanitization(tmp_path: Path, glossary: dict[str, Any]) -> None:
    glossary["unit_overrides"]["190108"] = {
        "entry_id": 1901,
        "display_en": "Mira: Star / Café?",
    }
    glossary["unit_overrides"]["190109"] = {
        "entry_id": 1901,
        "display_en": "Mira (？？？)",
    }
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    # Diacritic in variant preserved in display_en, ASCII-folded and compact in file_stem, no '#'
    cafe = composer.resolve_unit("タマキ（カフェ）", unit_id=125101)
    assert cafe.display_en == "Tamaki (Café)"
    assert cafe.file_stem == "Tamaki(Cafe)_125101"
    assert "#" not in cafe.file_stem
    assert cafe.stem_strategy == "components"

    # Diacritic in base preserved in display_en, ASCII-folded in file_stem
    eclair = composer.resolve_unit("エクレール", unit_id=190201)
    assert eclair.display_en == "Éclair"
    assert eclair.file_stem == "Eclair_190201"
    assert eclair.stem_strategy == "components"

    # Invalid Windows filename characters sanitized only in file_stem
    sanitized = composer.resolve_unit("ignored", unit_id=190108)
    assert sanitized.display_en == "Mira: Star / Café?"
    assert sanitized.file_stem == "Mira_ Star _ Cafe__190108"
    assert sanitized.stem_strategy == "display_compact"

    # Empty parentheses left after ASCII folding are stripped rather than emitting 'Mira()_ID'
    cleaned_empty_parens = composer.resolve_unit("ignored", unit_id=190109)
    assert cleaned_empty_parens.display_en == "Mira (？？？)"
    assert cleaned_empty_parens.file_stem == "Mira_190109"
    assert "()" not in cleaned_empty_parens.file_stem


@pytest.mark.parametrize(
    ("record", "is_npc", "expected_stem", "expected_strategy"),
    [
        ({"display_en": "Mira #1"}, False, "Mira 1_190105", "display_compact"),
        ({"display_en": "Ｍｉｒａ ＃１"}, False, "Mira 1_190105", "display_compact"),
        ({"display_en": "#＃"}, False, "Unit_190105", "unit_id_fallback"),
        ({"display_en": "Mira (#＃)"}, False, "Mira_190105", "display_compact"),
        (
            {"display_en": "Mira (#1)", "base_en": "Mira", "variant_en": "#1"},
            False,
            "Mira(1)_190105",
            "components",
        ),
        (
            {"display_en": "Mira (Summer ＃2)", "base_en": "Mira", "variant_en": "Summer ＃2"},
            False,
            "Mira(Summer 2)_190105",
            "components",
        ),
        (
            {"display_en": "Mira (#＃)", "base_en": "Mira", "variant_en": "#＃"},
            False,
            "Mira_190105",
            "components",
        ),
        ({"display_en": "Guest #1"}, True, "Guest 1_190105", "display_compact"),
        ({"display_en": "＃"}, True, "Unit_190105", "unit_id_fallback"),
    ],
)
def test_hash_free_routing_stems_preserve_display(
    tmp_path: Path,
    glossary: dict[str, Any],
    record: dict[str, str],
    is_npc: bool,
    expected_stem: str,
    expected_strategy: disp.StemStrategy,
) -> None:
    """ASCII and fullwidth hashes affect routing only, not authoritative spellings."""
    if is_npc:
        glossary["non_playable_units"]["190105"] = record
    else:
        glossary["unit_overrides"]["190105"] = {"entry_id": 1901, **record}
    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))

    res = composer.resolve_unit("ミラ（夏）", unit_id=190105)
    assert res.display_en == record["display_en"]
    assert res.file_stem == expected_stem
    assert "#" not in res.file_stem
    assert res.stem_strategy == expected_strategy
    assert res.source == ("non_playable_unit" if is_npc else "unit_override")
    assert res.base_en == record.get("base_en")
    assert res.variant_en == record.get("variant_en")


def test_hash_free_lexical_components(tmp_path: Path, glossary: dict[str, Any]) -> None:
    """Base-only and base/variant routes exclude folded hashes while lexical display is exact."""
    for entry in glossary["entries"]:
        if entry["id"] == 1902:
            entry["en"] = "Éclair #1"
        elif entry["id"] == 5902:
            entry["en"] = "Café ＃2"

    composer = disp.GlossaryV3DisplayComposer(_load(tmp_path, glossary))
    base = composer.resolve_unit("エクレール", unit_id=190201)
    assert base.display_en == "Éclair #1"
    assert base.file_stem == "Eclair 1_190201"
    assert base.stem_strategy == "components"
    variant = composer.resolve_unit("エクレール（カフェ）", unit_id=190202)
    assert variant.display_en == "Éclair #1 (Café ＃2)"
    assert variant.file_stem == "Eclair 1(Cafe 2)_190202"
    assert variant.stem_strategy == "components"
    lexical = composer.resolve_lexical("エクレール（カフェ）")
    assert lexical.display_en == variant.display_en
    assert lexical.file_stem is None


def test_lexical_lookup_separated_from_id_override_and_npc(
    tmp_path: Path, glossary: dict[str, Any]
) -> None:
    """Profile/background lexical lookup must not inherit unit_data override or NPC labels."""
    snapshot = _load(tmp_path, glossary)
    composer = disp.GlossaryV3DisplayComposer(snapshot)

    # Authoritative unit_data resolution applies ID override and NPC label
    assert composer.resolve_unit("ミラ", unit_id=190102).display_en == "Mira (Guest)"
    assert composer.resolve_unit("ミラ（夏）", unit_id=190103).display_en == "Guest"

    # Lexical-only resolution on the same JP text stays purely lexical with no ID stem/refs
    lex_base = composer.resolve_lexical("ミラ")
    assert lex_base.resolved is True
    assert lex_base.source == "character"
    assert lex_base.display_en == "Mira"
    assert lex_base.file_stem is None
    assert lex_base.display_ref_entry_id is None
    assert lex_base.matched_base_entry_ids == (1901,)

    lex_var = disp.resolve_lexical_display(snapshot, "ミラ（夏）")
    assert lex_var.resolved is True
    assert lex_var.source == "character_variant"
    assert lex_var.display_en == "Mira (Summer)"
    assert lex_var.file_stem is None
    assert lex_var.display_ref_entry_id is None

    # Authoritative call with unit_id=None also skips ID tables and omits file_stem
    no_id = composer.resolve_unit("ミラ（夏）", unit_id=None)
    assert no_id == lex_var


def test_immutability_and_input_validation(tmp_path: Path, glossary: dict[str, Any]) -> None:
    snapshot = _load(tmp_path, glossary)
    composer = disp.GlossaryV3DisplayComposer(snapshot)
    res = composer.resolve_unit("ミラ（夏）", unit_id=190199)

    with pytest.raises(FrozenInstanceError):
        res.display_en = "Changed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        composer.snapshot = snapshot  # type: ignore[misc]

    with pytest.raises(TypeError):
        disp.GlossaryV3DisplayComposer({})  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        composer.resolve_unit("ミラ", unit_id=True)
    with pytest.raises(TypeError):
        composer.resolve_unit("ミラ", unit_id="190101")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        composer.resolve_unit("ミラ", unit_id=0)
    with pytest.raises(ValueError):
        composer.resolve_unit("ミラ", unit_id=-10)
    with pytest.raises(TypeError):
        composer.resolve_lexical(123)  # type: ignore[arg-type]
