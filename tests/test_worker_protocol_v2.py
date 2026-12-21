"""Synthetic skill compilation contracts. No local game files or .NET installation."""
import base64
import json
import re
import subprocess
from unittest.mock import Mock

import pytest

from mimi.skill import collisions, dotnet, metadata


@pytest.mark.parametrize("kind,duration,radius", [(10, 4, None), (83, 3, None), (36, 5, 7),
                                                   (38, 3, 5), (1, None, None)])
def test_context_fields(kind, duration, radius):
    """Test metadata context fields."""
    assert metadata.DURATION.get(kind) == duration
    assert metadata.RADIUS.get(kind) == radius


def test_host_failure(monkeypatch):
    """Test dotnet.run_batch with various failure modes."""
    monkeypatch.setattr(dotnet.shutil, "which", lambda _: "pwsh")
    response = dict(echo="test", rows=[])
    raw = b"! "
    run = Mock(return_value=Mock(stdout=raw))
    monkeypatch.setattr(dotnet.subprocess, "run", run)
    with pytest.raises((ValueError, subprocess.TimeoutExpired)):
        dotnet.run_batch([dict(id="one")])
    assert run.call_count == 1


def test_host_failure_missing(monkeypatch):
    """Test dotnet.run_batch with missing pwsh."""
    monkeypatch.setattr(dotnet.shutil, "which", lambda _: None)
    response = dict(echo="test", rows=[])
    raw = b"! "
    run = Mock(return_value=Mock(stdout=raw))
    monkeypatch.setattr(dotnet.subprocess, "run", run)
    with pytest.raises((ValueError, subprocess.TimeoutExpired)):
        dotnet.run_batch([dict(id="one")])
    assert run.call_count == 0


def test_host_failure_timeout(monkeypatch):
    """Test dotnet.run_batch with timeout."""
    import subprocess as sp
    monkeypatch.setattr(dotnet.shutil, "which", lambda _: "pwsh")
    monkeypatch.setattr(sp, "TimeoutExpired", sp.TimeoutExpired)
    run = Mock(side_effect=sp.TimeoutExpired("pwsh", 60))
    monkeypatch.setattr(dotnet.subprocess, "run", run)
    with pytest.raises(subprocess.TimeoutExpired):
        dotnet.run_batch([dict(id="one")])
    assert run.call_count == 1


def test_host_failure_wrong_id(monkeypatch):
    """Test dotnet.run_batch with wrong_id failure."""
    monkeypatch.setattr(dotnet.shutil, "which", lambda _: "pwsh")
    response = dict(echo=dotnet.SENTINEL, rows=[{"id": "wrong"}])
    raw = b"! "
    run = Mock(return_value=Mock(stdout=raw))
    monkeypatch.setattr(dotnet.subprocess, "run", run)
    with pytest.raises(ValueError):
        dotnet.run_batch([dict(id="one")])
    assert run.call_count == 1
