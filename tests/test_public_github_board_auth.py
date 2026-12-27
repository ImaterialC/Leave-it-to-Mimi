"""Regression coverage for the public worker board and Windows auth fallback."""

from __future__ import annotations

import pytest

from mimi.ops import github


def test_board_identity_accepts_public_and_private_for_pinned_repository(monkeypatch) -> None:
    board = object.__new__(github.Board)
    repo = {
        "id": github.REPO_ID, "full_name": github.REPO, "private": False,
        "visibility": "public", "archived": False, "default_branch": "main",
    }
    monkeypatch.setattr(board, "request", lambda *_args, **_kwargs: repo)
    assert board.identity() == github.REPO_ID
    assert board.identity({"repo_id": github.REPO_ID}) == github.REPO_ID
    repo.update(private=True, visibility="private")
    assert board.identity() == github.REPO_ID
    for changes in (
        {"id": 42}, {"full_name": "ImaterialC/Other"}, {"archived": True},
        {"default_branch": "trunk"}, {"private": False},
    ):
        original = dict(repo)
        repo.update(changes)
        with pytest.raises(github.BoardError):
            board.identity()
        repo.clear()
        repo.update(original)


def test_credential_sources_precedence_and_noninteractive_fallback(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(github, "_windows_credential", lambda _name: "windows_token_123456789")
    monkeypatch.setenv("MIMI_GITHUB_TOKEN", "environment_token_123456")
    assert github.credential("Mimi.PrivateWorkerBoard") == "windows_token_123456789"

    monkeypatch.setattr(github, "_windows_credential", lambda _name: "")
    assert github.credential("Mimi.PrivateWorkerBoard") == "environment_token_123456"
    monkeypatch.delenv("MIMI_GITHUB_TOKEN")
    monkeypatch.setattr(github, "_auth_output", lambda command, payload=b"": (
        calls.append((command, payload)) or b"protocol=https\nhost=github.com\nusername=x\npassword=gittoken_1234567890abcd\n"
    ))
    assert github.credential("Mimi.PrivateWorkerBoard") == "gittoken_1234567890abcd"
    assert calls[0][0][:3] == ["git", "-c", "core.askPass="]
    assert calls[0][1] == b"protocol=https\nhost=github.com\n\n"


def test_credential_gh_fallback_and_actionable_failure(monkeypatch) -> None:
    monkeypatch.setattr(github, "_windows_credential", lambda _name: "")
    for name in github.TOKEN_ENV:
        monkeypatch.delenv(name, raising=False)
    calls = []

    def output(command, _payload=b""):
        calls.append(command)
        if command[0] == "gh":
            return b"ghtoken_1234567890abcd\r\n"
        return b"password=bad-token\n"

    monkeypatch.setattr(github, "_auth_output", output)
    assert github.credential("missing") == "ghtoken_1234567890abcd"
    assert calls[-1] == ["gh", "auth", "token", "--hostname", "github.com"]
    monkeypatch.setattr(github, "_auth_output", lambda *_args, **_kwargs: b"")
    with pytest.raises(github.BoardError, match="gh auth login"):
        github.credential("missing")


def test_landed_pr_requires_maintainer_for_all_pr_types() -> None:
    board = object.__new__(github.Board)
    pr = {"number": 7, "merged_by": {"login": "external-user"}}
    with pytest.raises(github.BoardError, match="maintainer merge"):
        board.landed_pr(pr, "a" * 40, "b" * 40, "runs/x", ["p"])

