"""Synthetic pilot contracts. No local game files or .NET installation."""
import base64
import json
import re
import subprocess
from unittest.mock import Mock

import pytest

from mimi.skill import collisions, dotnet, metadata
from mimi.skill.compiler import Shape, render, serialize, shape
from mimi.skill.pilot import passed, require_snapshot
from mimi.skill.pilot_specs import DATABASE


@pytest.mark.parametrize("tail", ["", "\r\n", "x"])
def test_whole_popup(tail):
    captures = [
        dict(initial_span=[start, start + 3], supported=True, placeholder_key="0",
             occurrence_id=f"a{g}", slot_index=g, capture_index=g, is_backref=repeat)
        for start, g, repeat in [(1, 1, False), (5, 1, True), (10, 2, False)]
    ]
    layout = shape(dict(initial_lookup_template="a{0}/{0}0b{0}", captures=captures), "initial")
    text = layout.sample(["12", "３，４５６"])
    replacement = render(layout, [(1, "If active|Gain $@"), (2, "Heal @")], {"cast": 1.05})
    assert replacement == "Cast time: 1.05s.\nIf active:\n►Gain $$\u0024{1}.\n►Heal \u0024{2}."
    assert layout.pattern().startswith("^") and layout.pattern().endswith("$")
    assert "\n" not in serialize(layout.pattern(), replacement)
    assert bool(re.search(layout.pattern(), text + tail)) == (tail == "")
    assert not re.search(layout.pattern(), text.replace("/12", "/13"))


@pytest.mark.parametrize("row,status", [({}, "absent"), ({"v": None}, "null"), ({"v": 0}, "zero"),
                                        ({"v": -1}, "unsupported"), ({"v": 12.5}, "emit")])
def test_metadata(row, status):
    assert metadata.observe(row, "v", True) == status
    assert metadata.observe({"v": 18}, "v", False) == "unsupported"
    assert collisions.digest([row, "omit"]) != collisions.digest([row, "emit"])


@pytest.mark.parametrize("kind,duration,radius", [(10, 4, None), (83, 3, None), (36, 5, 7),
                                                   (38, 3, 5), (1, None, None)])
def test_context_fields(kind, duration, radius):
    assert metadata.DURATION.get(kind) == duration
    assert metadata.RADIUS.get(kind) == radius


@pytest.mark.parametrize("limit", [0, 1])
def test_global_index(limit):
    rows = [dict(popup_id=str(i), initial_lookup_template=a, retry_lookup_template=b,
                 retry_excluded=False) for i, a, b in [(1, "v24", "v24"), (2, "v{0}", "v24")]]
    owners, buckets = collisions.index(rows)
    assert set(owners["v24"]) == {"1", "2"}
    assert owners["v24"]["1"][1] == ["initial", "retry"]
    assert collisions.common([{"cast": 1, "timer": 6}, {"timer": 6}]) == {"timer": 6}
    pairs, blocked = collisions.shortlist(owners, buckets, limit)
    assert len(pairs) == limit and bool(blocked) == (not limit)
    assert "v24" in collisions.probes(Shape(("v24",), (), ()), Shape(("v", ""), (1,), (1,)))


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


@pytest.mark.parametrize("length,ok", [(1, False), (2, True)])
def test_utf16(length, ok):
    assert passed(dict(python_ok=True, text="\U0001f338", groups=[], expected="flower"),
                  dict(success=True, index=0, length=length, groups=[], value="flower")) is ok


@pytest.mark.parametrize("sha,version", [("changed", "10071810"), (DATABASE, "old")])
def test_stale(sha, version):
    with pytest.raises(ValueError, match="STALE_DB"):
        require_snapshot(dict(derived_db_sha256=sha, truth_version=version))


@pytest.mark.parametrize("cast", [0, 0.59])
def test_conflicting_owner(cast):
    owner = dict(popup_id="unknown", content_sha256="unknown", assembly_status="READY_FOR_1B",
                 skill_cast_time=cast, skill_area_width=0, occurrences=[], captures=[], hold_reasons=[],
                 initial_lookup_sha256="key", retry_lookup_sha256="key")
    report = dict(owners=[])
    with pytest.raises(ValueError, match="MEANING_CONFLICT"):
        collisions.resolve({"unknown": (owner, ["retry"])}, 1137001, set(), report)
    fingerprint = report["owners"][0].pop("fingerprint")
    report["owners"][0]["cast"] += 1
    assert collisions.digest([metadata.REVISION, "1B.1", report["owners"][0]]) != fingerprint
