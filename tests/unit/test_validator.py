"""Mutation coverage for all seven deterministic workflow gates."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

import pytest

from mimi.exit_codes import WorkflowValidationError
from mimi.workflow.glossary_matcher import load_workflow_configs, routing_for
from mimi.workflow.validator import (
    _compare_counters,
    _gate4,
    _numeric_multiset,
    parse_json_payload,
    validate_candidate,
)
from mimi.xuat.tags import check_unity_tag_balance, visible_len


@pytest.fixture
def configs():
    return load_workflow_configs()


def test_gate1_unfenced_json_can_contain_fences_and_rejects_bad_fences():
    payload = '[{"entry_id":"e","translation":"Literal ``` token"}]'
    assert parse_json_payload(payload, expected_ids={"e"})[0]["translation"].endswith("token")
    with pytest.raises(WorkflowValidationError):
        parse_json_payload("```json\n[]\n``` trailing", expected_ids=set())
    with pytest.raises(WorkflowValidationError):
        parse_json_payload('[{"entry_id":"e","translation":"ok","note":3}]', expected_ids={"e"})


@pytest.mark.parametrize("bad", ["{not a placeholder}", "{0 1}"])
def test_gate2_rejects_stray_braces(bad: str, configs):
    result = validate_candidate(
        entry_id="e",
        source_key_text="A",
        translation=bad,
        source_table="tips",
        field_path="text",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert "G2_STRAY_BRACE" in result.errors


@pytest.mark.parametrize("tag", ["<br>", "<br/>", "<br />"])
def test_gate2_br_void_canonical_and_visible_length(tag: str):
    assert visible_len(tag) == 0
    assert check_unity_tag_balance(tag) == []


@pytest.mark.parametrize("tag", ["</br>", "<br=1>", "<b/>", "</color foo>"])
def test_gate2_rejects_invalid_void_and_closing_tags(tag: str):
    assert check_unity_tag_balance(tag)


def test_gate2_attribute_syntax_does_not_consume_prose_and_parity_keeps_attributes(configs):
    good = validate_candidate(
        entry_id="e",
        source_key_text="<sprite index=3 />X",
        translation="<sprite index=3 />Y",
        source_table="tips",
        field_path="text",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert "G2_UNITY_ATTRIBUTE_MISMATCH" not in good.errors
    prose = validate_candidate(
        entry_id="e",
        source_key_text="X",
        translation="<i think>hello",
        source_table="tips",
        field_path="text",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert prose.ok
    assert prose.errors == []
    assert "G2_UNITY_ATTRIBUTE_MISMATCH" not in prose.errors
    from mimi.xuat.tags import _UNITY_TAG

    spaced = _UNITY_TAG.search("<sprite=3 />")
    plain = _UNITY_TAG.search("<sprite=3>")
    assert spaced is not None and plain is not None
    assert spaced.group("attrs") == plain.group("attrs") == "=3"


def test_gate2_unity_quoted_slashes_parse_as_attributes():
    from mimi.extract.db_text import normalize_db_text
    from mimi.xuat.tags import _UNITY_TAG

    for tag in ('<link="https://example.com">text</link>', '<sprite="icons/star">'):
        match = _UNITY_TAG.search(tag)
        assert match is not None
        assert match.group("attrs").startswith("=")
        assert normalize_db_text(tag).tag_sig
        assert check_unity_tag_balance(tag) == []
    spaced = _UNITY_TAG.search("<sprite=3 />")
    assert spaced is not None and spaced.group("attrs") == "=3"


def test_gate3_empty_translation_and_unrelated_source_cr_are_not_blocked(configs):
    empty = validate_candidate(
        entry_id="e",
        source_key_text="source",
        translation="   ",
        source_table="tips",
        field_path="text",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert any(error.startswith("G3_EMPTY_TRANSLATION") for error in empty.errors)
    with_cr = validate_candidate(
        entry_id="e",
        source_key_text="source\rvalue",
        translation="translated",
        source_table="tips",
        field_path="text",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert not any("G3_UNSAFE_TEXT:source" in error for error in with_cr.errors)


def test_gate4_allowlist_is_exact_token_and_never_exempts_script(configs):
    rules = configs["routing_rules"]
    rules["gate4_allowlist"]["tokens"] = ["\u3002\u3001"]
    assert _gate4("\u3002\u3001", rules) == []
    assert _gate4("\u3002", rules)
    assert _gate4("\u3042", rules)


@pytest.mark.parametrize(
    ("target", "bad_unit"),
    [
        ("500 shadow", "seconds"),
        ("2 small", "seconds"),
        ("3 skills", "seconds"),
        ("500 timestamp", "seconds"),
        ("{0} shield", "seconds"),
        ("{0}'s", "seconds"),
    ],
)
def test_gate5_ascii_unit_boundaries(target: str, bad_unit: str, configs):
    tokens = _numeric_multiset(target, configs["glossary"])
    assert not any(kind == bad_unit for _value, kind in tokens)


def test_gate5_duplicate_placeholder_spans_and_ambiguous_times(configs):
    glossary = configs["glossary"]
    src = _numeric_multiset("{0}% and {0}s", glossary)
    target = _numeric_multiset("{0}% and {0}%", glossary)
    assert not _compare_counters(src, target)
    source = _numeric_multiset("3\u500d and 3\u56de", glossary)
    target = _numeric_multiset("3 times and 3 times", glossary)
    assert _compare_counters(source, target)
    assert _compare_counters(
        {(Decimal(3), "multiplier"): 1, (Decimal(3), "count"): 1},
        {(Decimal(3), "multiplier_or_count"): 2},
    )


@pytest.mark.parametrize(
    ("jp", "en"),
    [
        ("3-5 hits", "3 and 5 hits"),
        ("1\u4e072\u5343", "12000"),
        ("1.5\u4e07", "15000"),
        ("1\u4e07\u79d2", "10000 seconds"),
    ],
)
def test_gate5_ranges_aggregates_and_units(jp: str, en: str, configs):
    assert _compare_counters(
        _numeric_multiset(jp, configs["glossary"]),
        _numeric_multiset(en, configs["glossary"]),
    )


def test_gate5_ordinal_unit_collision_warns_not_hard_fail(configs):
    for jp, en in [
        ("1\u756a\u76ee", "1st"),
        ("\u521d\u6483", "the first attack"),
        ("1\u79d2", "for 1 second"),
    ]:
        result = validate_candidate(
            entry_id="e",
            source_key_text=jp,
            translation=en,
            source_table="skill_data",
            field_path="description",
            routing_scope="GLOBAL",
            configs=configs,
        )
        assert "G5_NUMERIC_OR_UNIT_MISMATCH" not in result.errors


def test_gate5_magnitude_longest_match_masks_overlapping_phrase(configs):
    result = validate_candidate(
        entry_id="e",
        source_key_text="\u8d85\u5927\u91cf",
        translation="massive",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert "G5_MAGNITUDE_TIER_MISMATCH" not in result.errors
    assert "G5_MAGNITUDE_TIER_MISMATCH" not in result.warnings


def test_gate5_ordinal_and_magnitude_exclusions(configs):
    ordinal = validate_candidate(
        entry_id="e",
        source_key_text="\u521d\u6483\u3067\u0033\u56de\u653b\u6483",
        translation="First attack hits 3 times",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert ordinal.ok
    for source in ("\u767a\u52d5\u4e2d", "\u6700\u5927HP"):
        result = validate_candidate(
            entry_id="e",
            source_key_text=source,
            translation="ordinary text",
            source_table="skill_data",
            field_path="description",
            routing_scope="GLOBAL",
            configs=configs,
        )
        assert "G5_UNKNOWN_MAGNITUDE_COMPOUND" not in result.warnings


def test_gate5_keeps_english_digit_ordinals_when_japanese_also_has_a_count(configs):
    valid = validate_candidate(
        entry_id="valid-ordinal",
        source_key_text="2\u4f53\u306b\u30c0\u30e1\u30fc\u30b8\u30012\u756a\u76ee\u306e\u6575\u3092\u30b9\u30bf\u30f3",
        translation="Deal damage to 2 enemies and stun the 2nd enemy",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert valid.ok
    hallucinated_count = validate_candidate(
        entry_id="hallucinated-count",
        source_key_text="2\u756a\u76ee\u306e\u6575\u3092\u30b9\u30bf\u30f3",
        translation="Deal damage to 2 enemies and stun the 2nd enemy",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert "G5_NUMERIC_OR_UNIT_MISMATCH" in hallucinated_count.errors


def test_gate5_placeholder_adjacent_units_do_not_create_ordinal_numbers(configs):
    assert _numeric_multiset("{0} second", configs["glossary"]) == Counter(
        {(None, "seconds"): 1}
    )
    assert _numeric_multiset("%d\u79d2", configs["glossary"]) == Counter(
        {(None, "seconds"): 1}
    )
    assert _numeric_multiset("%d%", configs["glossary"]) == Counter(
        {(None, "percent"): 1}
    )


def test_gate5_japanese_magnitude_percent_is_a_percent_counter(configs):
    assert _numeric_multiset("10\u4e07%", configs["glossary"]) == Counter(
        {(Decimal(100000), "percent"): 1}
    )


def test_gate5_ambiguous_times_matches_count_or_multiplier_symmetrically(configs):
    ambiguous = Counter({(Decimal(3), "multiplier_or_count"): 1})
    assert _compare_counters(ambiguous, Counter({(Decimal(3), "count"): 1}))
    assert _compare_counters(ambiguous, Counter({(Decimal(3), "multiplier"): 1}))
    assert _compare_counters(Counter({(Decimal(3), "count"): 1}), ambiguous)
    assert _compare_counters(Counter({(Decimal(3), "multiplier"): 1}), ambiguous)
    source = _numeric_multiset("3 times", configs["glossary"])
    for target_text in ("3 times", "3\u56de", "3\u500d"):
        assert _compare_counters(source, _numeric_multiset(target_text, configs["glossary"]))


def test_gate5_allowed_magnitude_compound_counts_but_exclusion_suppresses(configs):
    rules = configs["routing_rules"]
    rules["rules"] = [
        {
            **rule,
            "magnitude_policy": "FAIL",
        }
        if rule.get("source_table") == "skill_data"
        else rule
        for rule in rules["rules"]
    ]
    small = configs["glossary"]["magnitude_tiers"][0]
    large = configs["glossary"]["magnitude_tiers"][2]
    small["allowed_jp_compounds"] = ["\u5fae\u5c0f\u306a\u56de\u5fa9"]
    large["excluded_jp_compounds"] = ["\u5927\u56de\u5fa9"]

    present = validate_candidate(
        entry_id="allowed-present",
        source_key_text="\u5fae\u5c0f\u306a\u56de\u5fa9",
        translation="small recovery",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    omitted = validate_candidate(
        entry_id="allowed-omitted",
        source_key_text="\u5fae\u5c0f\u306a\u56de\u5fa9",
        translation="recovery",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    excluded = validate_candidate(
        entry_id="excluded",
        source_key_text="\u5927\u56de\u5fa9",
        translation="ordinary recovery",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert "G5_MAGNITUDE_TIER_MISMATCH" not in present.errors
    assert "G5_MAGNITUDE_TIER_MISMATCH" in omitted.errors
    assert "G5_MAGNITUDE_TIER_MISMATCH" not in excluded.errors
    assert "G5_UNKNOWN_MAGNITUDE_COMPOUND" not in excluded.warnings


def test_gate6_route_catch_all_and_mapped_table(configs):
    route = routing_for(configs["routing_rules"], "unknown_table", "text", "GLOBAL")
    assert route["numeric_policy"] == "WARN"
    assert isinstance(route["min_ui_char_budget"], int)
    for table in configs["routing_rules"]["tables"]:
        result = validate_candidate(
            entry_id="e",
            source_key_text="A",
            translation="B",
            source_table=table,
            field_path="anything",
            routing_scope="GLOBAL",
            configs=configs,
        )
        assert "G6_UI_BUDGET_ROUTE_UNMAPPED" not in result.warnings


def test_gate7_strips_tags_placeholders_and_collapses_whitespace(configs):
    glossary = configs["glossary"]
    glossary["locked_terms"] = [{"source_jp": "TERM", "target_en": "Locked Term", "locked": True}]
    result = validate_candidate(
        entry_id="e",
        source_key_text="TERM",
        translation="<b>Locked</b>  {0} Term",
        source_table="tips",
        field_path="text",
        routing_scope="GLOBAL",
        configs=configs,
    )
    assert not any(error.startswith("G7_LOCKED_GLOSSARY_MISSING") for error in result.errors)


def test_waiver_only_clears_g5_to_g7_errors(configs):
    configs["routing_rules"]["rules"].append(
        {
            "source_table": "skill_data",
            "field_path": "description",
            "routing_scope": "*",
            "numeric_policy": "FAIL",
            "min_ui_char_budget": 1,
        }
    )
    result = validate_candidate(
        entry_id="e",
        source_key_text="3",
        translation="three",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=configs,
        waiver_gates={"G5", "G6", "G7"},
    )
    assert result.ok
    assert any(error.startswith("WAIVED_G5") for error in result.warnings)
