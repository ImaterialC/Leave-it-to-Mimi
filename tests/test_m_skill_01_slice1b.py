"""Synthetic skill compilation contracts. No local game files or .NET installation."""
import base64
import json
import re
import subprocess
from unittest.mock import Mock

import pytest

from mimi.skill import collisions, dotnet, metadata
from mimi.skill.compiler import Shape, en_to_dotnet_replacement, serialize, shape


@pytest.mark.parametrize("tail", ["", "\r\n", "x"])
def test_whole_popup(tail):
    captures = [
        dict(initial_span=[start, start + 3], supported=True, placeholder_key="0",
             occurrence_id=f"a{g}", slot_index=g, capture_index=g, is_backref=repeat)
        for start, g, repeat in [(1, 1, False), (5, 1, True), (10, 2, False)]
    ]
    layout = shape(dict(initial_lookup_template="a{0}/{0}0b{0}", captures=captures), "initial")
    text = layout.sample(["12", "3456"])
    replacement = en_to_dotnet_replacement("Gain {1}.", 1)
    assert replacement == "Gain $1."
    assert layout.pattern().startswith("^") and layout.pattern().endswith("$")
    assert "\n" not in serialize(layout.pattern(), replacement)
    assert bool(re.search(layout.pattern(), text + tail)) == (tail == "")
    assert not re.search(layout.pattern(), text.replace("/12", "/13"))


@pytest.mark.parametrize("kind,duration,radius", [(10, 4, None), (83, 3, None), (36, 5, 7),
                                                   (38, 3, 5), (1, None, None)])
def test_context_fields(kind, duration, radius):
    assert metadata.DURATION.get(kind) == duration
    assert metadata.RADIUS.get(kind) == radius


def test_global_index_and_probes():
    rows = [dict(popup_id=str(i), initial_lookup_template=a, retry_lookup_template=b,
                 retry_excluded=False) for i, a, b in [(1, "v24", "v24"), (2, "v{0}", "v24")]]
    owners, buckets = collisions.index(rows)
    assert list(owners["v24"]) == ["1", "2"]
    assert owners["v24"]["1"][1] == ["initial", "retry"]
    assert owners["v24"]["2"][1] == ["retry"]
    assert buckets["v"] == {"v24", "v{0}"}
    assert collisions.overlap(Shape(("v24",), (), ()), Shape(("v", ""), (1,), (1,)))
    assert not collisions.overlap(Shape(("v24",), (), ()), Shape(("x", ""), (1,), (1,)))


@pytest.mark.parametrize("failure", ["missing", "timeout", "corrupt", "incomplete", "wrong_id"])
def test_host_failure(monkeypatch, failure):
    monkeypatch.setattr(dotnet.shutil, "which", lambda _: None if failure == "missing" else "pwsh")
    response = dict(echo=dotnet.SENTINEL, rows=[{"id": "wrong"}] if failure == "wrong_id" else [])
    raw = b"!" if failure == "corrupt" else base64.b64encode(json.dumps(response).encode())
    run = Mock(return_value=Mock(stdout=raw))
    if failure == "timeout":
        run.side_effect = subprocess.TimeoutExpired("pwsh", 60)
    monkeypatch.setattr(dotnet.subprocess, "run", run)
    with pytest.raises((ValueError, subprocess.TimeoutExpired)):
        dotnet.run_batch([dict(id="one")])
    assert run.call_count == int(failure != "missing")


def test_metadata_group_extraction() -> None:
    group = {
        "group_id": "g1", "owner_units": [100101], "unit_names": {"100101": "Test"},
        "actions": [{"slot": 1, "type": 10, "duration": 4, "range": 300}],
    }
    extracted = metadata.extract_skill_group_metadata([group])
    assert extracted
