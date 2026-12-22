"""Offline synthetic tests for the unmasked Glossary v3 terminology matcher (RT-04)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from mimi.extract import glossary_v3 as v3
from mimi.extract import glossary_v3_matcher as m


def _base_glossary_dict() -> dict[str, Any]:
    """Synthetic fixture modeled on pinned conformance_vectors.json base shape."""
    return {
        "schema_version": 3,
        "meta": {
            "role": "Synthetic isolated matcher fixture; no production identities",
            "updated_at": "2026-12-19",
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
                "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
                "leak_regex": (
                    r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
                    r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
                ),
                "tags": ["F", "M", "PL", "IT", "U"],
            },
        },
        "entries": [
            {
                "id": 1901,
                "category": "character",
                "jp": "ミラ",
                "en": "Mira",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "jp_exclude": ["黒ミラ"],
                "avoid": ["Milla"],
                "enforce": "error",
            },
            {
                "id": 1902,
                "category": "character",
                "jp": "ケン",
                "en": "Ken",
                "gender": "M",
                "pronoun": "he",
                "gender_status": "verified",
                "mode": "auto",
                "self_ref_style": "first_person",
            },
            {
                "id": 1903,
                "category": "character",
                "jp": "ア＆イ",
                "en": "A and I",
                "gender": "U",
                "pronoun": "they",
                "gender_status": "verified",
                "mode": "auto",
                "number": "plural",
                "members": [1901, 1902],
            },
            {
                "id": 1904,
                "category": "character",
                "jp": "ロボ",
                "en": "Robo",
                "gender": "N",
                "pronoun": "it",
                "gender_status": "verified",
                "mode": "auto",
            },
            {
                "id": 1905,
                "category": "character",
                "jp": "ナゾ",
                "en": "Nazo",
                "gender": "U",
                "pronoun": "they",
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
                "id": 1907,
                "category": "character",
                "jp": "ミー",
                "en": "Mi",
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
                "id": 1909,
                "category": "character",
                "jp": "クナ",
                "en": "Kuna",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "self_ref_style": "third_person_name",
            },
            {
                "id": 1910,
                "category": "character",
                "jp": "リリ",
                "en": "Lili",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "self_ref_style": "mixed",
            },
            {
                "id": 2901,
                "category": "nickname",
                "jp": "ミラ殿さん",
                "en": "Mira-dono-san",
                "entity_id": 1901,
                "surface_role": "nickname",
                "mode": "auto",
            },
            {
                "id": 4901,
                "category": "term",
                "jp": "魔法",
                "en": "Magic",
                "mode": "prompt_only",
                "avoid": ["Mage", "a.b"],
                "enforce": "advisory",
            },
            {
                "id": 5901,
                "category": "variant",
                "jp": "夏",
                "en": "Summer",
                "mode": "scoped",
                "contexts": ["unit_name"],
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
        },
        "non_playable_units": {
            "190103": {
                "entry_id": 1901,
                "display_en": "Guest",
            }
        },
        "honorifics": {
            "policy": "Synthetic fixture using contract slots.",
            "suffixes": [
                {"slot": "san", "jp": ["さん"], "en": "-san"},
                {"slot": "kun", "jp": ["くん"], "en": "-kun"},
                {"slot": "chan", "jp": ["ちゃん"], "en": "-chan"},
                {"slot": "sama", "jp": ["さま", "様"], "en": "-sama"},
                {"slot": "senpai", "jp": ["せんぱい", "先輩"], "en": "-senpai"},
                {"slot": "sensei", "jp": ["せんせい", "先生"], "en": "-sensei"},
                {"slot": "dono", "jp": ["殿"], "en": "-dono"},
                {"slot": "han", "jp": ["はん"], "en": "-han"},
                {"slot": "tan", "jp": ["たん"], "en": "-tan"},
                {"slot": "cchi", "jp": ["っち"], "en": "-cchi"},
            ],
            "suffix_lexeme_excludes": [
                "さんざん",
                "ちゃんこ鍋",
                "ちゃんぽん",
                "さまよう",
                "さまよっ",
                "くんくん",
            ],
            "standalone_or_kinship": [],
        },
        "character_voices": [],
        "guardrails": {
            "forbidden_rhs_patterns": [
                {
                    "id": "TL_NOTE_LEAK",
                    "pattern": r"\bTL\s*Note\s*:",
                    "reason": "Translation note leakage",
                }
            ],
            "protected_contexts": [],
        },
    }


def _load_snapshot(tmp_path: Path, data: dict[str, Any], name: str = "glossary.json") -> v3.GlossarySnapshot:
    path = tmp_path / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return v3.load_glossary_v3(path)


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(val) for k, val in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _make_raw_snapshot(data: dict[str, Any]) -> v3.GlossarySnapshot:
    """Build a GlossarySnapshot bypassing load-time conflict rejection for runtime-conflict tests."""
    frozen = _freeze(data)
    entries_by_id = MappingProxyType({int(e["id"]): e for e in frozen["entries"]})
    return v3.GlossarySnapshot(
        sha256="0" * 64,
        data=frozen,
        entries_by_id=entries_by_id,
        characters_by_jp=MappingProxyType({}),
        variants_by_jp=MappingProxyType({}),
    )


def test_tags_alias_collapse_and_order_independence(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    snap = _load_snapshot(tmp_path, data)
    res = m.match_glossary_v3_occurrence(snap, "ミラ、ケン、ア＆イ、ロボ、ナゾ")
    assert [s.resolved_term_id for s in res.span_matches] == [1901, 1902, 1903, 1904, 1905]
    assert [s.en for s in res.span_matches] == ["Mira", "Ken", "A and I", "Robo", "Nazo"]

    # alias-collapse & alias-reorder
    alias_res = m.match_glossary_v3_occurrence(snap, "美羅、ミー")
    assert [
        (s.source_entry_id, s.resolved_term_id, s.entity_id, s.en) for s in alias_res.span_matches
    ] == [
        (1906, 1901, 1901, "Mira"),
        (1907, 1907, 1901, "Mi"),
    ]

    rev_data = copy.deepcopy(data)
    rev_data["entries"].reverse()
    rev_snap = _load_snapshot(tmp_path, rev_data, "rev.json")
    rev_res = m.match_glossary_v3_occurrence(rev_snap, "美羅、ミー")
    assert rev_res == alias_res

    # compound nickname beats base + honorific slot
    comp = m.match_glossary_v3_occurrence(snap, "ミラ殿さん")
    assert len(comp.span_matches) == 1
    assert comp.span_matches[0].source_entry_id == 2901
    assert comp.span_matches[0].resolved_term_id == 2901
    assert comp.span_matches[0].entity_id == 1901
    assert comp.span_matches[0].en == "Mira-dono-san"
    assert comp.span_matches[0].slot is None


@pytest.mark.parametrize(
    ("text", "expected_slot", "expected_slot_en", "expected_matched"),
    [
        ("ミラさん", "san", "-san", "ミラさん"),
        ("ミラくん", "kun", "-kun", "ミラくん"),
        ("ミラちゃん", "chan", "-chan", "ミラちゃん"),
        ("ミラさま", "sama", "-sama", "ミラさま"),
        ("ミラ様", "sama", "-sama", "ミラ様"),
        ("ミラせんぱい", "senpai", "-senpai", "ミラせんぱい"),
        ("ミラ先輩", "senpai", "-senpai", "ミラ先輩"),
        ("ミラせんせい", "sensei", "-sensei", "ミラせんせい"),
        ("ミラ先生", "sensei", "-sensei", "ミラ先生"),
        ("ミラ殿", "dono", "-dono", "ミラ殿"),
        ("ミラはん", "han", "-han", "ミラはん"),
        ("ミラたん", "tan", "-tan", "ミラたん"),
        ("ミラっち", "cchi", "-cchi", "ミラっち"),
    ],
)
def test_all_ten_honorific_slots(
    tmp_path: Path,
    text: str,
    expected_slot: str,
    expected_slot_en: str,
    expected_matched: str,
) -> None:
    snap = _load_snapshot(tmp_path, _base_glossary_dict())
    res = m.match_glossary_v3_occurrence(snap, text)
    assert len(res.span_matches) == 1
    span = res.span_matches[0]
    assert span.slot == expected_slot
    assert span.slot_en == expected_slot_en
    assert span.matched_jp == expected_matched
    assert span.rendered_en == f"Mira{expected_slot_en}"
    assert res.matched_terms[0].observed_forms[0].rendered_en == f"Mira{expected_slot_en}"


def test_honorific_guards_and_plural_alias_inheritance(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    # Add singular character with allow_honorific_slot=False and alias of plural character 1903
    data["entries"].extend(
        [
            {
                "id": 1912,
                "category": "character",
                "jp": "ソラ",
                "en": "Sora",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "allow_honorific_slot": False,
            },
            {
                "id": 1913,
                "category": "character",
                "jp": "二人組",
                "en": "A and I",
                "entity_id": 1903,
                "surface_role": "alias",
                "mode": "auto",
            },
        ]
    )
    snap = _load_snapshot(tmp_path, data)
    matcher = m.GlossaryV3Matcher(snap)

    # elongated honorific & lexeme exclusion
    elong_hon = matcher.match_occurrence("ミラさーん")
    assert elong_hon.span_matches[0].slot is None
    assert elong_hon.span_matches[0].matched_jp == "ミラ"

    lexeme = matcher.match_occurrence("ミラさんざん")
    assert lexeme.span_matches[0].slot is None

    # explicit allow_honorific_slot=False
    disallowed = matcher.match_occurrence("ソラさん")
    assert disallowed.span_matches[0].slot is None

    # plural canonical character and its alias inheriting canonical number="plural"
    plural_canon = matcher.match_occurrence("ア＆イさん")
    assert plural_canon.span_matches[0].slot is None

    plural_alias = matcher.match_occurrence("二人組さん")
    assert len(plural_alias.span_matches) == 1
    assert plural_alias.span_matches[0].source_entry_id == 1913
    assert plural_alias.span_matches[0].resolved_term_id == 1903
    assert plural_alias.span_matches[0].slot is None
    assert plural_alias.matched_terms[0].observed_forms == ()

    # suffix blocked by next accepted span adjacency
    adj_data = _base_glossary_dict()
    adj_data["entries"].append(
        {
            "id": 2902,
            "category": "nickname",
            "jp": "さん",
            "en": "San",
            "entity_id": 1902,
            "surface_role": "nickname",
            "mode": "auto",
        }
    )
    adj_snap = _load_snapshot(tmp_path, adj_data, "adj.json")
    adj_res = m.match_glossary_v3_occurrence(adj_snap, "ミラさん")
    assert len(adj_res.span_matches) == 2
    assert adj_res.span_matches[0].slot is None
    assert adj_res.span_matches[0].matched_jp == "ミラ"

    # suffix blocked by protected span overlap (e.g. regex-line '(さん)' vs non-regex)
    prot_rx = m.match_glossary_v3_occurrence(snap, "ミラ(さん)", is_regex_line=True)
    assert prot_rx.span_matches[0].slot is None
    prot_plain = m.match_glossary_v3_occurrence(snap, "ミラ<color=#FF0000>さん</color>")
    assert prot_plain.span_matches[0].slot is None


def test_step_d_suffix_blocked_by_conflict_span() -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            {
                "id": 2902,
                "category": "nickname",
                "jp": "さん",
                "en": "SanA",
                "entity_id": 1901,
                "surface_role": "nickname",
                "mode": "auto",
            },
            {
                "id": 2903,
                "category": "nickname",
                "jp": "さん",
                "en": "SanB",
                "entity_id": 1902,
                "surface_role": "nickname",
                "mode": "auto",
            },
        ]
    )
    snap = _make_raw_snapshot(data)
    res = m.match_glossary_v3_occurrence(snap, "ミラさん")
    assert len(res.conflicts) == 1
    assert res.conflicts[0].start == 2
    assert res.conflicts[0].end == 4
    assert res.conflicts[0].source_entry_ids == (2902, 2903)
    assert len(res.span_matches) == 1
    assert res.span_matches[0].source_entry_id == 1901
    assert res.span_matches[0].slot is None
    assert res.span_matches[0].matched_jp == "ミラ"


def test_katakana_boundaries_elongation_and_boundary_override(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            {
                "id": 1914,
                "category": "character",
                "jp": "ミミ",
                "en": "Mimi",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "boundary_override": "none",
            },
            {
                "id": 4902,
                "category": "term",
                "jp": "星",
                "en": "Star",
                "mode": "prompt_only",
                "boundary_override": "katakana_word",
            },
        ]
    )
    snap = _load_snapshot(tmp_path, data)
    matcher = m.GlossaryV3Matcher(snap)

    assert matcher.match_occurrence("アミラ").span_matches == ()
    assert matcher.match_occurrence("ミラコ").span_matches == ()

    elong = matcher.match_occurrence("ミラー！")
    assert len(elong.span_matches) == 1
    assert elong.span_matches[0].matched_jp == "ミラ"
    assert elong.span_matches[0].trailing_elongation == "ー"
    assert elong.span_matches[0].slot is None

    # boundary_override="none" allows embedded katakana match
    assert [s.source_entry_id for s in matcher.match_occurrence("アミミコ").span_matches] == [1914]
    # boundary_override="katakana_word" blocks kanji surface adjacent to katakana
    assert 4902 not in matcher.match_occurrence("ア星").term_ids
    assert 4902 in matcher.match_occurrence("赤い星").term_ids


@pytest.mark.parametrize(
    "text",
    [
        "黒\\nミラ",
        "ミ\\nラ",
        "黒\nミラ",
        "ミ\nラ",
        "黒\r\nミラ",
        "ミ\r\nラ",
        "黒\rミラ",
        "ミ\rラ",
    ],
)
def test_newline_shadow_and_no_cross_newline_matching(tmp_path: Path, text: str) -> None:
    snap = _load_snapshot(tmp_path, _base_glossary_dict())
    res = m.match_glossary_v3_occurrence(snap, text)
    assert res.span_matches == ()
    assert 1901 not in res.term_ids


def test_separate_line_positive_match_and_protected_spans(tmp_path: Path) -> None:
    snap = _load_snapshot(tmp_path, _base_glossary_dict())
    matcher = m.GlossaryV3Matcher(snap)

    sep = matcher.match_occurrence("よー\nリリちゃん")
    assert len(sep.span_matches) == 1
    assert sep.span_matches[0].matched_jp == "リリちゃん"

    prot = matcher.match_occurrence("[FF0000]ミラ[-] {0} %s %d %3D")
    assert len(prot.span_matches) == 1
    assert prot.span_matches[0].surface_jp == "ミラ"

    url = matcher.match_occurrence("[url=https://example.test/ミラ]ミラ[/url]")
    assert len(url.span_matches) == 1
    assert url.span_matches[0].start == len("[url=https://example.test/ミラ]")

    ruby = matcher.match_occurrence("[rub:ミラ]ミラ[/rub]")
    assert len(ruby.span_matches) == 1
    assert ruby.span_matches[0].start == len("[rub:ミラ]")

    ruby_empty = matcher.match_occurrence("[rub:]ミラ[/rub]")
    assert len(ruby_empty.span_matches) == 1

    ruby_ml = matcher.match_occurrence("[rub:ミラ]\nミラ[/rub]")
    assert len(ruby_ml.span_matches) == 1

    unity = matcher.match_occurrence("<color%3D#FF0000>ミラ</color>")
    assert len(unity.span_matches) == 1

    # regex-line protection
    assert matcher.match_occurrence("(ミラ)[ミラ]", is_regex_line=True).span_matches == ()
    assert len(matcher.match_occurrence("(ミラ)[ミラ]", is_regex_line=False).span_matches) == 2


def test_stutter_detection_winners_only(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            {
                "id": 2902,
                "category": "nickname",
                "jp": "騎士くん",
                "en": "Kishi-kun",
                "entity_id": 1902,
                "surface_role": "nickname",
                "mode": "auto",
                "allow_honorific_slot": False,
            },
            {
                "id": 2903,
                "category": "nickname",
                "jp": "主さま",
                "en": "Aruji-sama",
                "entity_id": 1902,
                "surface_role": "nickname",
                "mode": "auto",
                "allow_honorific_slot": False,
            },
            {
                "id": 2904,
                "category": "nickname",
                "jp": "ミ、ミラ！",
                "en": "Mi-Mira!",
                "entity_id": 1901,
                "surface_role": "nickname",
                "mode": "auto",
                "allow_honorific_slot": False,
            },
        ]
    )
    snap = _load_snapshot(tmp_path, data)
    matcher = m.GlossaryV3Matcher(snap)

    # Winning compound blocks inner stuttered subspan
    comp = matcher.match_occurrence("ミ、ミラ！")
    assert comp.stutter_skips == ()
    assert len(comp.span_matches) == 1
    assert comp.span_matches[0].source_entry_id == 2904

    # Targeted kanji stutter on winner (and non-generalization for 主さま)
    kishi = matcher.match_occurrence("き、騎士くん")
    assert len(kishi.stutter_skips) == 1
    assert kishi.stutter_skips[0].surface_jp == "騎士くん"
    assert 2902 in kishi.term_ids
    assert kishi.matched_terms[0].has_stutter_skip is True
    assert kishi.span_matches == ()

    aruji = matcher.match_occurrence("あ、主さま")
    assert aruji.stutter_skips == ()
    assert len(aruji.span_matches) == 1
    assert aruji.span_matches[0].source_entry_id == 2903

    # Pure katakana stutter suppresses honorific slot while preserving term guidance
    base_snap = _load_snapshot(tmp_path, _base_glossary_dict(), "base_stutter.json")
    kat = m.match_glossary_v3_occurrence(base_snap, "ミ、ミラさん！")
    assert len(kat.stutter_skips) == 1
    assert kat.span_matches == ()
    assert 1901 in kat.term_ids
    assert kat.matched_terms[0].has_stutter_skip is True
    assert kat.matched_terms[0].observed_forms == ()


def test_context_gated_abstention_shadowing_and_step_c_tiebreak(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            {
                "id": 2902,
                "category": "nickname",
                "jp": "騎士",
                "en": "Kishi",
                "entity_id": 1902,
                "surface_role": "nickname",
                "mode": "context_gated",
            },
            {
                "id": 2903,
                "category": "nickname",
                "jp": "騎士くん",
                "en": "Kishi-kun",
                "entity_id": 1902,
                "surface_role": "nickname",
                "mode": "auto",
            },
            # Step C tie-break fixture: equal length (2), equal rank (character=1)
            {
                "id": 1915,
                "category": "character",
                "jp": "アブ",
                "en": "Abu",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "context_gated",
                "boundary_override": "none",
            },
            {
                "id": 1916,
                "category": "character",
                "jp": "ブシ",
                "en": "Bushi",
                "gender": "M",
                "pronoun": "he",
                "gender_status": "verified",
                "mode": "auto",
                "boundary_override": "none",
            },
        ]
    )
    snap = _load_snapshot(tmp_path, data)
    matcher = m.GlossaryV3Matcher(snap)

    # gated-no-context
    no_ctx = matcher.match_occurrence("リン")
    assert no_ctx.span_matches == ()
    assert 1908 not in no_ctx.term_ids
    assert len(no_ctx.abstentions) == 1
    assert no_ctx.abstentions[0].source_entry_id == 1908

    # gated-active with explicit authorization
    active = matcher.match_occurrence("リン", authorized_entity_ids={1908})
    assert [s.source_entry_id for s in active.span_matches] == [1908]
    assert active.abstentions == ()

    # gated-wrong-context
    wrong_ctx = matcher.match_occurrence("リン", context="ui", authorized_entity_ids={1908})
    assert wrong_ctx.span_matches == ()
    assert wrong_ctx.abstentions == ()

    # invocation context="all" is NOT a wildcard for narrow contexts=["dialogue"]
    all_ctx = matcher.match_occurrence("リン", context="all", authorized_entity_ids={1908})
    assert all_ctx.span_matches == ()
    assert 1908 not in all_ctx.term_ids

    # occurrence-abstain: unrelated auto term still matches cleanly
    mixed = matcher.match_occurrence("リン、ケン", authorized_entity_ids=None)
    assert [s.source_entry_id for s in mixed.span_matches] == [1902]
    assert [a.source_entry_id for a in mixed.abstentions] == [1908]

    # Longer auto winner shadows shorter unauthorized context_gated subspan
    shadowed = matcher.match_occurrence("騎士くん", authorized_entity_ids=None)
    assert [s.source_entry_id for s in shadowed.span_matches] == [2903]
    assert shadowed.abstentions == ()

    # Step C tie-break regression: earlier-starting equal-length equal-rank gated candidate
    # is NOT falsely suppressed by a later-starting overlapping auto winner.
    tie = matcher.match_occurrence("アブシ", authorized_entity_ids=None)
    assert [s.source_entry_id for s in tie.span_matches] == [1916]
    assert [a.source_entry_id for a in tie.abstentions] == [1915]


def test_prompt_only_scoped_variants_and_deprecated_excluded(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            {
                "id": 3901,
                "category": "guild",
                "jp": "星団",
                "en": "Star Guild",
                "aliases_jp": ["スター団"],
                "jp_exclude": ["暗星団"],
            },
            {
                "id": 4902,
                "category": "term",
                "jp": "旧語",
                "en": "Old Term",
                "status": "deprecated",
            },
        ]
    )
    snap = _load_snapshot(tmp_path, data)
    matcher = m.GlossaryV3Matcher(snap)

    res = matcher.match_occurrence("魔法と夏と旧語と暗\n星団とスター団", context="unit_name")
    assert 4901 in res.term_ids  # prompt_only term matched
    assert 5901 not in res.term_ids  # scoped variant NEVER matched even in unit_name
    assert 4902 not in res.term_ids  # deprecated NEVER matched
    # '暗\n星団' blocked by shadow jp_exclude, while alias 'スター団' matches
    assert 3901 in res.term_ids
    guild_term = next(t for t in res.matched_terms if t.term_id == 3901)
    assert guild_term.matched_surfaces == ("スター団",)


def test_alias_avoid_rules_isolation_no_cross_escalation(tmp_path: Path) -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            # Same-EN alias with differing enforce tier (canonical error vs alias advisory)
            {
                "id": 1920,
                "category": "character",
                "jp": "クウカ",
                "en": "Kuuka",
                "plural_en": "Kuukas",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "avoid": ["Kouka"],
                "enforce": "error",
            },
            {
                "id": 1921,
                "category": "character",
                "jp": "空花",
                "en": "Kuuka",
                "entity_id": 1920,
                "surface_role": "alias",
                "mode": "auto",
                "avoid": ["Kuka"],
                "enforce": "advisory",
            },
            # Distinct-EN alias must NOT inherit canonical avoid=["Naana"] / ["Nana"]
            {
                "id": 1922,
                "category": "character",
                "jp": "ナーナ",
                "en": "Naana",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "avoid": ["Nana"],
                "enforce": "error",
            },
            {
                "id": 1923,
                "category": "character",
                "jp": "斜",
                "en": "Nana",
                "entity_id": 1922,
                "surface_role": "alias",
                "mode": "auto",
                "avoid": ["Naana"],
                "enforce": "warning",
            },
            # Reverse enforce tier: canonical advisory vs same-EN alias error
            {
                "id": 1924,
                "category": "character",
                "jp": "カヤ",
                "en": "Kaya",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "avoid": ["Kaia"],
                "enforce": "advisory",
            },
            {
                "id": 1925,
                "category": "character",
                "jp": "茅",
                "en": "Kaya",
                "entity_id": 1924,
                "surface_role": "alias",
                "mode": "auto",
                "avoid": ["Kaja"],
                "enforce": "error",
            },
        ]
    )
    snap = _load_snapshot(tmp_path, data)
    matcher = m.GlossaryV3Matcher(snap)

    # Case 1: canonical error + same-EN alias advisory
    kuuka_res = matcher.match_occurrence("空花")
    kuuka_term = kuuka_res.matched_terms[0]
    assert kuuka_term.term_id == 1920
    assert kuuka_term.audit_entry_ids == (1920, 1921)
    rules_by_id = {r.entry_id: r for r in kuuka_term.avoid_rules}
    assert set(rules_by_id.keys()) == {1920, 1921}
    assert rules_by_id[1920].enforce == "error"
    assert rules_by_id[1920].avoid == ("Kouka",)
    assert rules_by_id[1920].en == "Kuuka"
    assert rules_by_id[1920].plural_en == "Kuukas"
    assert rules_by_id[1921].enforce == "advisory"
    assert rules_by_id[1921].avoid == ("Kuka",)

    # Case 2: reverse (canonical advisory + same-EN alias error)
    kaya_res = matcher.match_occurrence("茅")
    kaya_term = kaya_res.matched_terms[0]
    assert kaya_term.term_id == 1924
    kaya_rules = {r.entry_id: r for r in kaya_term.avoid_rules}
    assert kaya_rules[1924].enforce == "advisory"
    assert kaya_rules[1924].avoid == ("Kaia",)
    assert kaya_rules[1925].enforce == "error"
    assert kaya_rules[1925].avoid == ("Kaja",)

    # Case 3: distinct-EN alias does NOT inherit canonical 1922's avoid=["Nana"]
    nana_res = matcher.match_occurrence("斜")
    nana_term = nana_res.matched_terms[0]
    assert nana_term.term_id == 1923
    assert nana_term.audit_entry_ids == (1923,)
    assert [r.entry_id for r in nana_term.avoid_rules] == [1923]
    assert nana_term.avoid_rules[0].enforce == "warning"
    assert nana_term.avoid_rules[0].avoid == ("Naana",)


def test_runtime_conflict_withholding_blocks_shorter_overlap() -> None:
    data = _base_glossary_dict()
    data["entries"].extend(
        [
            {
                "id": 1930,
                "category": "character",
                "jp": "アブ",
                "en": "AbuA",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "boundary_override": "none",
            },
            {
                "id": 1931,
                "category": "character",
                "jp": "アブ",
                "en": "AbuB",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "boundary_override": "none",
            },
            {
                "id": 1932,
                "category": "character",
                "jp": "ア",
                "en": "AShort",
                "gender": "F",
                "pronoun": "she",
                "gender_status": "verified",
                "mode": "auto",
                "boundary_override": "none",
            },
        ]
    )
    snap = _make_raw_snapshot(data)
    res = m.match_glossary_v3_occurrence(snap, "アブ")
    assert len(res.conflicts) == 1
    assert res.conflicts[0].source_entry_ids == (1930, 1931)
    assert res.span_matches == ()
    assert res.term_ids == frozenset()


def test_sentinel_bounds_and_strict_typing(tmp_path: Path) -> None:
    snap = _load_snapshot(tmp_path, _base_glossary_dict())
    matcher = m.GlossaryV3Matcher(snap)

    for bad in ("[[g_", "[[G_F_1901]]"):
        with pytest.raises(v3.GlossaryV3Error) as exc_info:
            matcher.match_occurrence(bad)
        assert exc_info.value.code == "placeholder_sentinel"
        assert isinstance(exc_info.value, ValueError)

    with pytest.raises(v3.GlossaryV3Error) as exc_len:
        matcher.match_occurrence("あ" * (m.MAX_INPUT_CHARS + 1))
    assert exc_len.value.code == "limit"

    with pytest.raises(v3.GlossaryV3Error) as exc_sur:
        matcher.match_occurrence("bad\ud800text")
    assert exc_sur.value.code == "invalid_unicode"

    with pytest.raises(ValueError):
        matcher.match_occurrence("ミラ", context="unknown")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        m.GlossaryV3Matcher("not-a-snapshot")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        matcher.match_occurrence("ミラ", is_regex_line=1)  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        matcher.match_occurrence("ミラ", authorized_entity_ids={True})  # type: ignore[arg-type]

    with pytest.raises(v3.GlossaryV3Error) as exc_work:
        original_limit = m.MAX_MATCH_WORK
        m.MAX_MATCH_WORK = 1
        try:
            matcher.match_occurrence("ミラ")
        finally:
            m.MAX_MATCH_WORK = original_limit
    assert exc_work.value.code == "limit"


def test_explicit_field_contexts_covers_100_percent_of_extraction_schema() -> None:
    schema_path = Path(__file__).resolve().parents[1] / "config" / "extraction_schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema_specs: list[tuple[str, str, str]] = []
    for table_name, table_spec in schema["tables"].items():
        if table_spec.get("relation_only"):
            continue
        for field_name, field_spec in table_spec.get("fields", {}).items():
            schema_specs.append((table_name, field_name, str(field_spec["category"])))

    assert len(schema_specs) == 87
    assert len(m.EXPLICIT_FIELD_CONTEXTS) == 87
    for table_name, field_name, category in schema_specs:
        assert (table_name, field_name) in m.EXPLICIT_FIELD_CONTEXTS, (
            f"Missing explicit context mapping for {table_name}.{field_name}"
        )
        ctx = m.resolve_v3_entry_context(table_name, field_name, category)
        assert ctx in {"dialogue", "ui", "unit_name", "profile"}
        assert ctx == m.EXPLICIT_FIELD_CONTEXTS[(table_name, field_name)]
