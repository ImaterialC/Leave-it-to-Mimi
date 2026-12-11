"""Synthetic deterministic Stage 4 validator coverage using ASCII escaped test data."""

from __future__ import annotations

import importlib.resources
import json
from pathlib import Path

import pytest

from mimi.cli import main as cli_main
from mimi.exit_codes import WorkflowValidationError
from mimi.workflow.glossary_matcher import load_workflow_configs
from mimi.workflow.validator import (
    _compare_counters,
    _numeric_multiset,
    parse_json_payload,
    validate_candidate,
)
from mimi.xuat.tags import visible_len


def test_gate1_rejects_nested_duplicates_surrogates_and_controls() -> None:
    with pytest.raises(WorkflowValidationError):
        parse_json_payload(
            '[{"entry_id":"a","translation":"ok","x":{"k":1,"k":2}}]', expected_ids={"a"}
        )
    for payload in (
        '[{"entry_id":"a","translation":"\\uD800"}]',
        '[{"entry_id":"a","translation":"\\u202E"}]',
        '[{"entry_id":"a","translation":"\\u0000"}]',
    ):
        with pytest.raises(WorkflowValidationError):
            parse_json_payload(payload, expected_ids={"a"})


def test_gate5_compares_reordered_numeric_unit_multisets() -> None:
    config = load_workflow_configs()["glossary"]
    jp = "12\u79d2 ... 50%"
    reordered = "50% ... for 12s"
    swapped = "12% ... for 50s"
    source = _numeric_multiset(jp, config)
    assert _compare_counters(source.copy(), _numeric_multiset(reordered, config))
    assert not _compare_counters(source.copy(), _numeric_multiset(swapped, config))


def test_gate4_blocks_japanese_target_and_br_is_invisible() -> None:
    config = load_workflow_configs()
    result = validate_candidate(
        entry_id="entry",
        source_key_text="A skill",
        translation="\u3053\u3093\u306b\u3061\u306f",
        source_table="skill_data",
        field_path="description",
        routing_scope="GLOBAL",
        configs=config,
    )
    assert any(error.startswith("G4_BLOCKED_CODEPOINT") for error in result.errors)
    assert visible_len("<br>") == visible_len("<br/>") == visible_len("<br />") == 0


def test_packaged_workflow_configs_match_ascii_repo_mirrors() -> None:
    root = Path(__file__).resolve().parents[2]
    package = importlib.resources.files("mimi.workflow.config")
    for name in ("routing_rules.json", "glossary.json", "aliases.json"):
        assert package.joinpath(name).read_bytes() == (root / "config" / name).read_bytes()
        assert all(byte < 0x80 for byte in package.joinpath(name).read_bytes())


@pytest.mark.parametrize(
    ("args", "command"),
    [
        (["--json", "review", "import", "--role", "chatgpt"], "review import"),
        (["--json", "entry", "archive"], "entry archive"),
        (["--json", "batch", "import"], "batch import"),
        (["--json", "tl", "seed", "--snapshot-id", "not-an-int"], "tl seed"),
    ],
)
def test_stage4_nested_argument_errors_keep_exact_command_label(
    args: list[str], command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(args) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == command
    assert payload["ok"] is False
    assert payload["exit_code"] == 2
