"""Tests for scripts/check_repo_hygiene.py (ADR-0010)."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest


def _load_hygiene_module():
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "check_repo_hygiene.py"
    spec = importlib.util.spec_from_file_location("check_repo_hygiene", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hygiene_passes_clean_ascii_escape_repo(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "DraftPlan").mkdir()

    (tmp_path / "src" / "clean.py").write_text(
        'SAMPLE = "\\u30c6\\u30b9\\u30c8"\n',
        encoding="utf-8",
    )
    (tmp_path / "config" / "cfg.json").write_text('{"k": "\\u3042"}\n', encoding="utf-8")
    # DraftPlan historical notes are excluded from raw-JP text checks
    (tmp_path / "DraftPlan" / "notes.md").write_text("\u30c6\u30b9\u30c8\n", encoding="utf-8")

    assert hygiene.scan_repository(tmp_path) == []


def test_hygiene_blocks_binaries_and_sidecar_globs(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    (tmp_path / "bad.db").write_bytes(b"x")
    (tmp_path / "master.db-wal").write_bytes(b"x")
    (tmp_path / "state.sqlite3-shm").write_bytes(b"x")
    (tmp_path / "asset.unity3d").write_bytes(b"x")
    (tmp_path / "dump.cdb").write_bytes(b"x")
    (tmp_path / "old.corrupt.20261208T010203000000Z.bak").write_bytes(b"x")

    violations = hygiene.scan_repository(tmp_path)
    assert len(violations) == 6
    assert all("[FORBIDDEN_BINARY]" in v for v in violations)


def test_hygiene_blocks_oversized_file(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    big = tmp_path / "big.txt"
    big.write_bytes(b"a" * (hygiene.MAX_FILE_BYTES + 1))

    violations = hygiene.scan_repository(tmp_path)
    assert any("[FILE_TOO_LARGE]" in v for v in violations)


def test_hygiene_blocks_raw_jp_in_src_tests_scripts_config(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    for folder in ("src", "tests", "scripts", "config"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "leak.txt").write_text("\u30c6\u30b9\u30c8\n", encoding="utf-8")

    violations = hygiene.scan_repository(tmp_path)
    assert len(violations) == 4
    assert all("[RAW_JP_LITERAL]" in v for v in violations)


def test_workflow_config_ascii_is_strict_and_adapters_profile_is_not(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    (tmp_path / "config").mkdir()
    (tmp_path / "src" / "mimi" / "workflow" / "config").mkdir(parents=True)
    (tmp_path / "config" / "routing_rules.json").write_bytes(b'{"label":"\xc2\xa7"}')
    (tmp_path / "config" / "adapters_derived_v1.json").write_bytes(b'{"label":"\xc2\xa7"}')
    (tmp_path / "src" / "mimi" / "workflow" / "config" / "aliases.json").write_bytes(
        b'{"label":"\xc2\xa7"}'
    )
    violations = hygiene.scan_repository(tmp_path)
    assert sum("[NON_ASCII_WORKFLOW_CONFIG]" in item for item in violations) == 2
    assert not any("adapters_derived_v1.json" in item for item in violations)


def test_schemas_are_scanned_for_raw_japanese_literals(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas" / "schema.json").write_text('{"text":"\u30c6"}', encoding="utf-8")
    violations = hygiene.scan_repository(tmp_path)
    assert len(violations) == 1
    assert "[RAW_JP_LITERAL]" in violations[0]


def test_hygiene_git_ls_files_z_preserves_leading_space_and_special_names(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)

    # Leading space is valid on both Windows and POSIX
    lead_file = tmp_path / " leading.db"
    lead_file.write_bytes(b"x")
    expected_hits = 1

    # Trailing space and embedded newline are legal on POSIX filesystems
    if os.name != "nt":
        (tmp_path / "trailing.db ").write_bytes(b"x")
        (tmp_path / "line1\nline2.db").write_bytes(b"x")
        expected_hits += 2

    violations = hygiene.scan_repository(tmp_path)
    assert len(violations) == expected_hits
    assert any(" leading.db" in v for v in violations)
    if os.name != "nt":
        assert any("trailing.db " in v for v in violations)
        assert any("line1\\nline2.db" in v for v in violations)


def test_parse_git_ls_files_z_does_not_strip_whitespace(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    spaced = tmp_path / " keep_leading.txt"
    spaced.write_text("ok", encoding="utf-8")
    parsed = hygiene.parse_git_ls_files_z(b" keep_leading.txt\x00", tmp_path)
    assert parsed == [spaced]

    if os.name != "nt":
        nl_file = tmp_path / "a\nb.txt"
        nl_file.write_text("ok", encoding="utf-8")
        tr_file = tmp_path / "trail.txt "
        tr_file.write_text("ok", encoding="utf-8")
        parsed_posix = hygiene.parse_git_ls_files_z(b"a\nb.txt\x00trail.txt \x00", tmp_path)
        assert set(parsed_posix) == {nl_file, tr_file}
    else:
        assert hygiene.parse_git_ls_files_z(b"  nonexistent  \x00", tmp_path) == []


@pytest.mark.skipif(os.name == "nt", reason="Trailing spaces are disallowed by NTFS")
def test_hygiene_blocks_trailing_space_raw_jp_posix(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "jp \nfile.py ").write_text("\u3042\n", encoding="utf-8")

    violations = hygiene.scan_repository(tmp_path)
    assert any("[RAW_JP_LITERAL]" in v for v in violations)
