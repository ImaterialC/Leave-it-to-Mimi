"""Repository hygiene gate for ImaterialC/Leave-it-to-Mimi (ADR-0010).

Blocks:
1. Forbidden binary/database extensions and SQLite sidecar patterns repo-wide
   (.db, *.db-*, .sqlite, *.sqlite*, .cdb, .unity3d, .sig, .exe, .dll, .bak).
2. Any tracked or non-ignored file larger than 1 MiB (1,048,576 bytes) repo-wide.
3. Raw non-ASCII Japanese Unicode literals inside src/, tests/, scripts/, and config/
   (synthetic fixtures and committed configs must use pure ASCII \\uXXXX escapes).
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

MAX_FILE_BYTES = 1_048_576  # 1 MiB

FORBIDDEN_EXTENSIONS = frozenset(
    {
        ".db",
        ".sqlite",
        ".sqlite3",
        ".cdb",
        ".unity3d",
        ".sig",
        ".exe",
        ".dll",
        ".bak",
    }
)

FORBIDDEN_NAME_GLOBS = (
    "*.db-*",
    "*.sqlite*",
    "*.corrupt.*.bak",
)

JP_SCAN_ROOTS = frozenset({"src", "tests", "scripts", "config", "schemas", "docs"})
ASCII_CONFIG_PATHS = frozenset(
    {"config/routing_rules.json", "config/glossary.json", "config/aliases.json"}
)

RAW_JP_PATTERN = re.compile(
    r"[\u3000-\u30ff\u31f0-\u33ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff01-\uff9f\U0001aff0-\U0001b16f\U0001f200-\U0001f2ff\U00020000-\U0002fa1f\U00030000-\U000323af]"
)

WALK_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "workspace",
        "var",
        "staging",
        "out",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".hypothesis",
        "build",
        "dist",
    }
)


def parse_git_ls_files_z(stdout_bytes: bytes, root: Path) -> list[Path]:
    """Parse NUL-delimited `git ls-files -z` output without stripping whitespace/newlines."""
    files: list[Path] = []
    for raw_entry in stdout_bytes.split(b"\x00"):
        if not raw_entry:
            continue
        rel_str = raw_entry.decode("utf-8", errors="surrogateescape")
        candidate = root / Path(rel_str)
        if candidate.is_file():
            files.append(candidate)
    return sorted(set(files))


def _iter_repo_files(root: Path) -> list[Path]:
    """Return tracked + untracked non-ignored files using NUL-safe `git ls-files -z`."""
    if (root / ".git").exists():
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            return parse_git_ls_files_z(proc.stdout, root)

    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in WALK_SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            candidate = base / name
            if candidate.is_file():
                found.append(candidate)
    return found


def _is_forbidden_binary_name(filename: str) -> bool:
    """Detect forbidden binary/sidecar filenames even with trailing whitespace."""
    normalized = filename.lower().rstrip()
    suffix = Path(normalized).suffix
    if suffix in FORBIDDEN_EXTENSIONS:
        return True
    return any(fnmatch.fnmatch(normalized, pattern) for pattern in FORBIDDEN_NAME_GLOBS)


def scan_repository(root: Path, files: Iterable[Path] | None = None) -> list[str]:
    """Inspect files under *root* and return a sorted list of violation messages."""
    resolved_root = root.resolve()
    targets = list(files) if files is not None else _iter_repo_files(resolved_root)
    violations: list[str] = []

    for path in targets:
        try:
            rel = path.resolve().relative_to(resolved_root)
        except ValueError:
            rel = path
        rel_posix = rel.as_posix()

        if _is_forbidden_binary_name(path.name):
            violations.append(f"[FORBIDDEN_BINARY] {rel_posix!r}")
            continue

        try:
            size = path.stat().st_size
        except OSError as exc:
            violations.append(f"[STAT_ERROR] {rel_posix!r}: {exc}")
            continue

        if size > MAX_FILE_BYTES:
            violations.append(
                f"[FILE_TOO_LARGE] {rel_posix!r}: {size} bytes exceeds {MAX_FILE_BYTES} bytes"
            )

        top_dir = rel.parts[0] if len(rel.parts) > 1 else ""
        if top_dir in JP_SCAN_ROOTS:
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError) as exc:
                violations.append(f"[NON_UTF8_TEXT] {rel_posix!r}: {exc}")
                continue

            for lineno, line in enumerate(text.splitlines(), start=1):
                match = RAW_JP_PATTERN.search(line)
                if match is not None:
                    codepoint = f"U+{ord(match.group(0)):04X}"
                    violations.append(
                        f"[RAW_JP_LITERAL] {rel_posix}:{lineno}: "
                        f"raw Japanese character {codepoint} (use ASCII \\uXXXX escape)"
                    )
                    break

        if rel_posix in ASCII_CONFIG_PATHS or (
            rel_posix.startswith("src/mimi/workflow/config/") and rel_posix.endswith(".json")
        ):
            try:
                if any(byte >= 0x80 for byte in path.read_bytes()):
                    violations.append(f"[NON_ASCII_WORKFLOW_CONFIG] {rel_posix!r}")
            except OSError as exc:
                violations.append(f"[READ_ERROR] {rel_posix!r}: {exc}")

    return sorted(violations)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check Mimi repository hygiene (ADR-0010).")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory to scan.",
    )
    args = parser.parse_args(argv)

    violations = scan_repository(args.root)
    if violations:
        print(f"Repository hygiene check FAILED ({len(violations)} issue(s)):", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print("Repository hygiene check PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
