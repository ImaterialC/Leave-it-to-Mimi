"""Workflow config validation, policy digest, and substring matching tests."""

from __future__ import annotations

import importlib.resources
import json
import shutil
from pathlib import Path

import pytest

from mimi.exit_codes import CorruptConfigError
from mimi.workflow.glossary_matcher import (
    load_workflow_configs,
    routing_for,
    terms_present,
    validator_policy_sha256,
)


def test_table_defaults_precede_global_catch_all_fields():
    rules = load_workflow_configs()["routing_rules"]
    assert routing_for(rules, "unit_profile", "catch_copy", "SINGLE_UNIT")[
        "category"
    ] == "PROFILE"
    rules["tables"]["tips"]["min_ui_char_budget"] = 222
    assert routing_for(rules, "tips", "catch_copy", "GLOBAL")[
        "min_ui_char_budget"
    ] == 222


def test_terms_present_masks_all_longest_first_occurrences():
    glossary = {
        "locked_terms": [
            {"source_jp": "AB", "target_en": "Alpha Beta"},
            {"source_jp": "B", "target_en": "Bravo"},
        ],
        "advisory_terms": [],
    }
    found = terms_present("AB ... B", glossary)
    assert {term["source_jp"] for term in found} == {"AB", "B"}


def test_policy_digest_uses_code_version_and_ignores_aliases():
    configs = load_workflow_configs()
    before = validator_policy_sha256(configs)
    configs["aliases"]["voice_cards"] = [{"text": "changed advisory wording"}]
    assert validator_policy_sha256(configs) == before
    configs["routing_rules"]["validator_code_version"] = "mutated-validator"
    assert validator_policy_sha256(configs) != before


def test_custom_config_corrupt_or_wrong_type_is_exit6_without_quarantine_in_override(
    tmp_path: Path,
):
    source = Path(__file__).resolve().parents[2] / "config"
    for filename in ("routing_rules.json", "glossary.json", "aliases.json"):
        shutil.copyfile(source / filename, tmp_path / filename)
    (tmp_path / "glossary.json").write_text("[]", encoding="ascii")
    with pytest.raises(CorruptConfigError):
        load_workflow_configs(tmp_path, quarantine_dir=tmp_path / "workspace" / "quarantine")
    assert not list(tmp_path.glob("*.bak"))
    assert not (tmp_path / "quarantine").exists()


def test_packaged_configs_load_through_resources_and_match_mirrors():
    package = importlib.resources.files("mimi.workflow.config")
    root = Path(__file__).resolve().parents[2] / "config"
    for name in ("routing_rules.json", "glossary.json", "aliases.json"):
        assert package.joinpath(name).read_bytes() == (root / name).read_bytes()
        assert all(byte < 0x80 for byte in package.joinpath(name).read_bytes())
        json.loads(package.joinpath(name).read_text(encoding="ascii"))
