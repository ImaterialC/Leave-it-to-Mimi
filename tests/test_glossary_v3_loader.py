"""Synthetic acceptance cases for the independent v3 adapter."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from mimi.extract import glossary_v3 as v3


# Independent synthetic fixture modeled on the pinned vector manifest. These ID
# assignments and spellings are confined to tests.
@pytest.fixture
def glossary() -> dict[str, Any]:
    return {
        "$schema": "./glossary.schema.json",
        "schema_version": 3,
        "meta": {
            "role": "Synthetic fixture",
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
                "id": 1901, "category": "character", "jp": "ミラ", "en": "Mira",
                "gender": "F", "pronoun": "she", "gender_status": "verified",
                "mode": "auto", "db_ref": {"base_unit_id": 190101}, "voice_id": "mira",
            },
            {
                "id": 1906, "category": "character", "jp": "美羅", "en": "Mira",
                "entity_id": 1901, "surface_role": "alias", "mode": "auto",
            },
            {
                "id": 1908, "category": "character", "jp": "リン", "en": "Rin",
                "gender": "F", "pronoun": "she", "gender_status": "verified",
                "mode": "context_gated", "contexts": ["dialogue"],
            },
            {"id": 5901, "category": "variant", "jp": "夏", "en": "Summer", "mode": "scoped"},
        ],
        "unit_overrides": {"190101": {"entry_id": 1901, "variant_entry_id": 5901, "display_en": "Mira (Summer)"}},
        "non_playable_units": {"190103": {"entry_id": 1901, "display_en": "Guest"}},
        "honorifics": {
            "policy": "Synthetic policy.",
            "suffixes": [
                {"slot": slot, "jp": [jp], "en": f"-{slot}"}
                for slot, jp in (
                    ("san", "さん"), ("kun", "くん"), ("chan", "ちゃん"), ("sama", "さま"),
                    ("senpai", "せんぱい"), ("sensei", "せんせい"), ("dono", "殿"),
                    ("han", "はん"), ("tan", "たん"), ("cchi", "っち"),
                )
            ],
            "suffix_lexeme_excludes": [],
            "standalone_or_kinship": [],
        },
        "character_voices": [
            {
                "voice_id": "mira", "entity_id": 1901, "exclude_unit_ids": [190102],
                "first_person_jp": ["私"], "calls_yuuki": "",
                "speech_markers_jp": [], "tone": "Synthetic tone.", "tl_guidance": "Synthetic guidance.",
            }
        ],
        "guardrails": {
            "forbidden_rhs_patterns": [
                {"id": "TL_NOTE_LEAK", "pattern": r"\bTL\s*Note\s*:", "reason": "Synthetic reason."}
            ],
            "protected_contexts": [],
        },
    }


def encode(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=True).encode("utf-8")


def load(tmp_path: Path, data: Any) -> v3.GlossarySnapshot:
    path = tmp_path / "glossary.json"
    path.write_bytes(data if isinstance(data, bytes) else encode(data))
    return v3.load_glossary_v3(path)


def reject(tmp_path: Path, data: Any, code: str, detail: str | None = None) -> v3.GlossaryV3Error:
    with pytest.raises(v3.GlossaryV3Error, match=detail) as caught:
        load(tmp_path, data)
    assert caught.value.code == code
    return caught.value


def test_snapshot_identity_and_failed_load_isolation(tmp_path, glossary):
    raw = encode(glossary)
    snapshot = load(tmp_path, raw)
    assert (snapshot.schema_version, snapshot.contract_revision, snapshot.profile) == (
        3, 1, "v3-safe-external-1",
    )
    assert snapshot.sha256 == hashlib.sha256(raw).hexdigest()
    other = load(tmp_path, raw + b"\r\n")
    assert other.sha256 != snapshot.sha256
    assert other.data == snapshot.data
    assert snapshot.entries_by_id[1906]["entity_id"] == 1901
    assert "self_ref_style" not in snapshot.entries_by_id[1901]
    assert snapshot.characters_by_jp["美羅"] == (1906,)
    assert snapshot.variants_by_jp["夏"] == (5901,)

    with pytest.raises(TypeError):
        snapshot.entries_by_id[1901]["db_ref"]["base_unit_id"] = 190999
    with pytest.raises(TypeError):
        snapshot.data["character_voices"][0]["exclude_unit_ids"][0] = 190999
    with pytest.raises(TypeError):
        snapshot.characters_by_jp["美羅"] = (1901,)
    with pytest.raises(FrozenInstanceError):
        snapshot.sha256 = "changed"

    reject(tmp_path, b"{", "invalid_json")
    assert snapshot.entries_by_id[1901]["db_ref"]["base_unit_id"] == 190101


@pytest.mark.parametrize(
    ("variant", "code"),
    [
        ("unknown-rule", "unknown_rule"),
        ("changed-rule", "changed_rule"),
        ("missing-rule", "missing_rule"),
        ("duplicate-rule", "duplicate_rule"),
        ("changed-meta", "fixed_placeholder"),
    ],
)
def test_fixed_declarations(tmp_path, glossary, variant, code):
    load(tmp_path, glossary)
    rules = glossary["guardrails"]["forbidden_rhs_patterns"]
    if variant == "unknown-rule":
        rules[0]["id"] = "UNKNOWN"
    elif variant == "changed-rule":
        rules[0]["pattern"] = "("
    elif variant == "missing-rule":
        rules.clear()
    elif variant == "duplicate-rule":
        rules.append(deepcopy(rules[0]))
    else:
        glossary["meta"]["placeholder"]["leak_regex"] = "("
    reject(tmp_path, glossary, code)


def test_input_expressions_are_never_compiled(tmp_path, glossary, monkeypatch):
    original = v3.re.compile
    supplied = "("

    def compile_pattern(pattern, flags=0):
        assert pattern != supplied
        return original(pattern, flags)

    monkeypatch.setattr(v3.re, "compile", compile_pattern)
    glossary["guardrails"]["forbidden_rhs_patterns"][0]["pattern"] = supplied
    reject(tmp_path, glossary, "changed_rule")


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b'{"schema_version":3,"schema_version":3}', "duplicate_key"),
        (b'{"nested":{"id":1,"id":1}}', "duplicate_key"),
        (b"\xff", "invalid_utf8"),
        (b"\xef\xbb\xbf{}", "invalid_json"),
        (b"[]", "shape"),
        (b"[}", "invalid_json"),
        (b'{"number":1.0}', "invalid_number"),
        (b'{"number":NaN}', "invalid_number"),
        (b'{"number":Infinity}', "invalid_number"),
        (br'{"value":"\ud800"}', "invalid_unicode"),
        (br'{"\udc00":0}', "invalid_unicode"),
    ],
)
def test_invalid_bytes_and_json(tmp_path, raw, code):
    reject(tmp_path, raw, code)


def test_file_errors(tmp_path):
    with pytest.raises(v3.GlossaryV3Error) as missing:
        v3.load_glossary_v3(tmp_path / "missing.json")
    assert missing.value.code == "file_read"
    with pytest.raises(v3.GlossaryV3Error) as directory:
        v3.load_glossary_v3(tmp_path)
    assert directory.value.code == "file_type"


@pytest.mark.parametrize("reverse", [False, True], ids=["gated-tie", "gated-tie-reversed"])
def test_gated_tie(tmp_path, glossary, reverse):
    rin = deepcopy(glossary["entries"][2])
    rin["id"] = 1911
    glossary["entries"].append(rin)
    if reverse:
        glossary["entries"].reverse()
    reject(tmp_path, glossary, "candidate_conflict", "equal-priority")


def test_auto_gated_overlap_and_disjoint_contexts(tmp_path, glossary):
    rin = deepcopy(glossary["entries"][2])
    rin.update(id=1911, mode="auto", contexts=["ui"])
    glossary["entries"].append(rin)
    assert load(tmp_path, glossary).characters_by_jp["リン"] == (1908, 1911)
    rin["contexts"] = ["all"]
    reject(tmp_path, glossary, "candidate_conflict", "equal-priority")


def test_normalized_display_conflict_and_equal_english(tmp_path, glossary):
    first = glossary["entries"][2]
    first["jp"] = "ア ＆ イ"
    second = {**first, "id": 1911, "jp": " ア&イ ", "en": "Other"}
    glossary["entries"].append(second)
    reject(tmp_path, glossary, "display_conflict")
    second["en"] = first["en"]
    expected = (1908, 1911)
    assert load(tmp_path, glossary).characters_by_jp["ア&イ"] == expected
    glossary["entries"].reverse()
    snapshot = load(tmp_path, glossary)
    assert snapshot.characters_by_jp["ア&イ"] == expected
    assert all("entity_id" not in snapshot.entries_by_id[key] for key in expected)


@pytest.mark.parametrize(
    ("updates", "code"),
    [
        ({"schema_version": True}, "unsupported_schema"),
        ({"schema_version": 2}, "unsupported_schema"),
        ({"honorifics": []}, "shape"),
        ({"non_playable_units": None}, "shape"),
        ({"unknown": {}}, "unsupported_field"),
    ],
)
def test_shape(tmp_path, glossary, updates, code):
    glossary.update(updates)
    reject(tmp_path, glossary, code)


@pytest.mark.parametrize(
    ("where", "updates", "code"),
    [
        ("alias", {"id": True}, "shape"),
        ("alias", {"entity_id": 1000}, "missing_reference"),
        ("alias", {"entity_id": 1906}, "alias_identity"),
        ("alias", {"pronoun": "she"}, "alias_identity"),
        ("alias", {"id": 1901}, "duplicate_entry"),
        ("entry", {"members": [1906, 1908]}, "reference_kind"),
        ("entry", {"gender_status": "unverified"}, "unverified_auto"),
        ("entry", {"status": "deprecated"}, "deprecated_reference"),
        ("entry", {"voice_id": "other"}, "voice_reciprocity"),
        ("entry", {"replaced_by": 1908}, "replacement_status"),
        ("voice", {"entity_id": 1908}, "voice_reciprocity"),
        ("voice", {"exclude_unit_ids": [True]}, "shape"),
        ("voice", {"exclude_unit_ids": [1_000_000]}, "shape"),
        ("override", {"variant_entry_id": 1908}, "reference_kind"),
        ("override", {"entry_id": 1906}, "reference_kind"),
        ("override", {"base_en": "Different"}, "display_reference"),
        ("npc", {"entry_id": 1906}, "reference_kind"),
        ("npc", {"entry_id": 1000}, "missing_reference"),
    ],
)
def test_reference_integrity(tmp_path, glossary, where, updates, code):
    targets = {
        "entry": glossary["entries"][0],
        "alias": glossary["entries"][1],
        "voice": glossary["character_voices"][0],
        "override": glossary["unit_overrides"]["190101"],
        "npc": glossary["non_playable_units"]["190103"],
    }
    targets[where].update(updates)
    reject(tmp_path, glossary, code)


def test_replacement_cycle_and_terminal(tmp_path, glossary):
    first = {"id": 4902, "category": "term", "jp": "甲", "en": "A", "status": "deprecated", "replaced_by": 4903}
    second = {"id": 4903, "category": "term", "jp": "乙", "en": "B", "status": "deprecated", "replaced_by": 4902}
    glossary["entries"].extend([first, second])
    reject(tmp_path, glossary, "replacement_cycle")
    del second["replaced_by"]
    reject(tmp_path, glossary, "replacement_terminal")
    first["replaced_by"] = 4904
    reject(tmp_path, glossary, "missing_reference")
    first["replaced_by"] = 4903
    del second["status"]
    snapshot = load(tmp_path, glossary)
    assert snapshot.entries_by_id[4902]["replaced_by"] == 4903
    assert snapshot.entries_by_id[4902]["status"] == "deprecated"


@pytest.mark.parametrize(
    ("limit", "detail"),
    [
        ("_MAX_BYTES", "file bytes"),
        ("_MAX_DEPTH", "JSON depth"),
        ("_MAX_NODES", "JSON nodes"),
        ("_MAX_INTEGER_DIGITS", "integer digits"),
        ("_MAX_STRING", "string"),
        ("_MAX_KEY", "object key"),
        ("_MAX_ENTRIES", "array items"),
        ("_MAX_VOICES", "array items"),
        ("_MAX_UNIT_RECORDS", "unit records"),
        ("_MAX_LIST", "array items"),
        ("_MAX_ALIASES", "array items"),
        ("_MAX_EXCLUSIONS", "array items"),
        ("_MAX_AVOIDS", "array items"),
        ("_MAX_LITERAL", "literal length"),
        ("_MAX_SURFACES", "indexed surfaces"),
        ("_MAX_SLOT_FORMS", "array items"),
        ("_MAX_SUFFIXES", "total suffixes"),
        ("_MAX_WORK", "semantic work"),
    ],
)
def test_resource_boundary(tmp_path, glossary, monkeypatch, limit, detail):
    entry = glossary["entries"][0]
    entry.update(aliases_jp=["ミー"], jp_exclude=["黒ミラ"], avoid=["Milla"])
    glossary["unit_overrides"]["190102"] = {"entry_id": 1901, "display_en": "Other Mira"}
    # Use small fixture-specific ceilings to check the exact transition
    # without allocating maximum-size objects in the default test suite.
    def nodes(value):
        if isinstance(value, dict):
            return 1 + len(value) + sum(map(nodes, value.values()))
        if isinstance(value, list):
            return 1 + sum(map(nodes, value))
        return 1

    budgets = []
    original_charge = v3._WorkBudget.charge

    def charge(work, amount=1):
        original_charge(work, amount)
        budgets.append(work.used)

    if limit == "_MAX_WORK":
        monkeypatch.setattr(v3._WorkBudget, "charge", charge)
        load(tmp_path, glossary)
    boundary = {
        "_MAX_BYTES": len(encode(glossary)),
        "_MAX_DEPTH": 5,
        "_MAX_NODES": nodes(glossary),
        "_MAX_INTEGER_DIGITS": 6,
        "_MAX_STRING": len(glossary["meta"]["placeholder"]["leak_regex"]),
        "_MAX_KEY": len("forbidden_rhs_patterns"),
        "_MAX_ENTRIES": 4,
        "_MAX_VOICES": 1,
        "_MAX_UNIT_RECORDS": 2,
        "_MAX_LIST": 10,
        "_MAX_ALIASES": 1,
        "_MAX_EXCLUSIONS": 1,
        "_MAX_AVOIDS": 1,
        "_MAX_LITERAL": len("Mira (Summer)"),
        "_MAX_SURFACES": 5,
        "_MAX_SLOT_FORMS": 1,
        "_MAX_SUFFIXES": 10,
        "_MAX_WORK": max(budgets, default=0),
    }[limit]
    monkeypatch.setattr(v3, limit, boundary)
    load(tmp_path, glossary)
    monkeypatch.setattr(v3, limit, boundary - 1)
    reject(tmp_path, glossary, "limit", detail)


def test_depth_scan_ignores_delimiters_and_escapes_inside_strings(tmp_path, glossary):
    glossary["meta"]["policy"]["prose"] = r'"\\' + "[" * 100 + "}" * 100
    snapshot = load(tmp_path, glossary)
    assert snapshot.data["meta"]["policy"]["prose"] == glossary["meta"]["policy"]["prose"]
