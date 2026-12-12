"""Workflow config loading, filtered glossary matching, and policy digesting."""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import re
from pathlib import Path
from typing import Any

from mimi.config import load_json_config, reject_link_components
from mimi.exit_codes import CorruptConfigError

CONFIG_NAMES = ("routing_rules.json", "glossary.json", "aliases.json")
VALIDATOR_CODE_VERSION = "stage4a-validator-1"


def _reject_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant: {value}")


def load_workflow_configs(
    config_dir: Path | None = None, *, quarantine_dir: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Load validated workflow JSON from an override directory or package resources."""
    configs: dict[str, dict[str, Any]] = {}
    for filename in CONFIG_NAMES:
        if config_dir is not None:
            root = reject_link_components(config_dir)
            path = reject_link_components(root / filename)
            value = load_json_config(path, quarantine_dir=quarantine_dir, in_place_quarantine=False)
        else:
            resource = importlib.resources.files("mimi.workflow.config").joinpath(filename)
            try:
                raw = resource.read_text(encoding="utf-8")
                value = json.loads(
                    raw,
                    object_pairs_hook=_reject_pairs,
                    parse_constant=_reject_constant,
                )
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                raise CorruptConfigError(
                    f"Invalid packaged workflow config {filename}: {exc}",
                    error_code="WORKFLOW_CONFIG_INVALID",
                    detail={"config": filename},
                ) from exc
            if not isinstance(value, dict):
                raise CorruptConfigError(
                    f"Workflow config root must be an object: {filename}",
                    error_code="WORKFLOW_CONFIG_TYPE",
                )
        if not isinstance(value, dict):
            raise CorruptConfigError(
                f"Workflow config root must be an object: {filename}",
                error_code="WORKFLOW_CONFIG_TYPE",
            )
        expected_types = {
            "routing_rules.json": dict,
            "glossary.json": dict,
            "aliases.json": dict,
        }
        if not isinstance(value, expected_types[filename]):
            raise CorruptConfigError(
                f"Workflow config has an invalid top-level type: {filename}",
                error_code="WORKFLOW_CONFIG_TYPE",
            )
        required = {
            "routing_rules.json": {
                "policy_version": str,
                "default_min_ui_char_budget": int,
                "tables": dict,
                "rules": list,
                "gate4_allowlist": dict,
            },
            "glossary.json": {
                "locked_terms": list,
                "advisory_terms": list,
                "magnitude_tiers": list,
                "unit_synonyms": dict,
            },
            "aliases.json": {"voice_cards": list, "sibling_mappings": list},
        }[filename]
        if any(
            key not in value or not isinstance(value[key], kind) for key, kind in required.items()
        ):
            raise CorruptConfigError(
                f"Workflow config is missing required properties: {filename}",
                error_code="WORKFLOW_CONFIG_SCHEMA_INVALID",
            )
        configs[filename.removesuffix(".json")] = value
    return configs


def validator_policy_sha256(configs: dict[str, dict[str, Any]]) -> str:
    """Hash only deterministic gate-affecting policy fields."""
    rules = configs["routing_rules"]
    glossary = configs["glossary"]
    policy = {
        "validator_code_version": rules.get("validator_code_version", VALIDATOR_CODE_VERSION),
        "policy_version": rules.get("policy_version", "stage4a-policy-1"),
        "gate4_allowlist": rules.get("gate4_allowlist", {}),
        "gate5_strictness_and_compounds": [
            rules.get("default_numeric_policy"),
            rules.get("default_magnitude_policy"),
            rules.get("rules", []),
            glossary.get("magnitude_tiers", []),
            glossary.get("unit_synonyms", {}),
        ],
        "gate6_budgets": {
            "default": rules.get("default_min_ui_char_budget", 120),
            "tables": rules.get("tables", {}),
            "rules": rules.get("rules", []),
        },
        "gate7_locked_glossary_terms": glossary.get("locked_terms", []),
    }
    raw = json.dumps(
        policy,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def terms_present(source_text: str, glossary: dict[str, Any]) -> list[dict[str, Any]]:
    """Return locked/advisory terms whose source string occurs, longest first."""
    candidates: list[dict[str, Any]] = []
    for locked, key in ((True, "locked_terms"), (False, "advisory_terms")):
        for term in glossary.get(key, []):
            jp = str(term.get("source_jp", ""))
            if jp and jp in source_text:
                candidates.append({**term, "locked": locked})
    candidates.sort(
        key=lambda item: (-len(str(item.get("source_jp", ""))), str(item.get("source_jp", "")))
    )
    selected: list[dict[str, Any]] = []
    masked: list[tuple[int, int]] = []
    for term in candidates:
        jp = str(term["source_jp"])
        matches = list(re.finditer(re.escape(jp), source_text))
        fresh: list[tuple[int, int]] = []
        for match in matches:
            span = (match.start(), match.end())
            if not any(span[0] < end and span[1] > begin for begin, end in masked):
                fresh.append(span)
        if fresh:
            selected.append(term)
            masked.extend(fresh)
    return selected


def filtered_glossary(source_texts: list[str], glossary: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministically return only glossary entries mentioned by a batch source."""
    result: dict[str, dict[str, Any]] = {}
    for source in source_texts:
        for term in terms_present(source, glossary):
            result[str(term.get("source_jp", ""))] = term
    return [result[key] for key in sorted(result, key=lambda item: (-len(item), item))]


def routing_for(
    rules: dict[str, Any], source_table: str, field_path: str, routing_scope: str
) -> dict[str, Any]:
    """Resolve routing metadata with exact, wildcard, table-default, then global fallback."""
    tables = rules.get("tables", {})
    table_default = dict(tables.get(source_table, {}))
    fallback = {
        "category": rules.get("default_category", "GENERAL"),
        "min_ui_char_budget": rules.get("default_min_ui_char_budget", 120),
        "numeric_policy": rules.get("default_numeric_policy", "WARN"),
        "magnitude_policy": rules.get("default_magnitude_policy", "WARN"),
    }
    for rule in rules.get("rules", []):
        if (rule.get("source_table"), rule.get("field_path"), rule.get("routing_scope")) == (
            "*",
            "*",
            "*",
        ):
            fallback.update(rule)
            break
    fallback.update(table_default)
    keys = (
        (source_table, field_path, routing_scope),
        (source_table, field_path, "*"),
        (source_table, "*", routing_scope),
        (source_table, "*", "*"),
    )
    for key in keys:
        for rule in rules.get("rules", []):
            if (rule.get("source_table"), rule.get("field_path"), rule.get("routing_scope")) == key:
                fallback.update(rule)
                return fallback
    return fallback
