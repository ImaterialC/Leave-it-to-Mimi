# ADR-0010: Python 3.12 Stdlib-Only Core & Repository Hygiene Gates

- **Status:** Proposed (RFC-0001)
- **Context:** Mimi must run cleanly across Windows 64-bit workstations and dual-OS GitHub Actions CI (`windows-latest`, `ubuntu-latest`) with zero copyright/binary leaks.
- **Decision:** Keep Mimi's runtime core 100% Python 3.12 standard library (`sqlite3`, `json`, `hashlib`, `pathlib`, `re`, `dataclasses`, `argparse`, `ctypes`); restrict `pytest`, `hypothesis`, and `ruff` to dev-only dependencies. Enforce `scripts/check_repo_hygiene.py` in CI to reject binary game extensions, files `> 1 MB`, and raw Japanese Unicode dialogue literals in committed code/tests (synthetic fixtures must use ASCII `\uXXXX` escapes).
- **Consequences:** Zero dependency/wheel conflicts when invoked by Kyouka, fast reproducible CI, and strong defense against accidental binary or copyrighted text commits.
