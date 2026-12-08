"""Tests for byte-identical Kyouka entry_id parity (ADR-0003)."""

from __future__ import annotations

import pytest

from mimi.extract.entry_id import compute_entry_id, format_record_key


@pytest.mark.parametrize(
    ("source_table", "record_key", "field_path", "expected_sha256"),
    [
        (
            "skill_data",
            "skill_id=1001001",
            "description",
            "765f6217d6f5620931b06746cf5bd8c7e45217d5819ef38b5339dfd445ae5593",
        ),
        (
            "unit_comments",
            "id=1001001",
            "description",
            "d86b2501d3a0cbfe054e96d6723620d7b0a4f5db5782c4f39426173f45cba19d",
        ),
        (
            "room_unit_comments",
            "id=51, unit_id=100201, time=1, trigger=1",
            "description",
            "9e81b6607aea08bdf6516e3a82a06ad32dbfe3843024d580fd5c147d47360105",
        ),
    ],
)
def test_kyouka_entry_id_parity_vectors(
    source_table: str,
    record_key: str,
    field_path: str,
    expected_sha256: str,
) -> None:
    result = compute_entry_id(source_table, record_key, field_path)
    assert len(result) == 64
    assert result == expected_sha256


def test_format_record_key_single_and_composite() -> None:
    assert format_record_key([("skill_id", 1001001)]) == "skill_id=1001001"
    composite = format_record_key(
        [("id", 51), ("unit_id", 100201), ("time", 1), ("trigger", 1)]
    )
    assert composite == "id=51, unit_id=100201, time=1, trigger=1"
    assert (
        compute_entry_id("room_unit_comments", composite, "description")
        == "9e81b6607aea08bdf6516e3a82a06ad32dbfe3843024d580fd5c147d47360105"
    )


def test_entry_id_rejects_empty_inputs() -> None:
    with pytest.raises(ValueError):
        compute_entry_id("", "id=1", "description")
    with pytest.raises(ValueError):
        format_record_key([])
    with pytest.raises(ValueError):
        format_record_key([("id", None)])
