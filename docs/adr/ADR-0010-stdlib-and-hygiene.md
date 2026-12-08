# ADR-0010: Python 3.12 Stdlib-Only Core & Repository Hygiene Gates

- **Status:** Updated (Rev 2 — Hygiene Gate Scoping & `.gitignore` Sidecar Globs)
- **Context:** Mimi must run cleanly across Windows 64-bit workstations and dual-OS GitHub Actions CI (`windows-latest`, `ubuntu-latest`) with zero copyright/binary leaks, while `DraftPlan/` contains historical pre-RFC census notes and Stage 2 adds `config/aliases.json` / `config/glossary.json`.
- **Decision:**
  1. Keep Mimi's runtime core 100% Python 3.12 standard library (`sqlite3`, `json`, `hashlib`, `pathlib`, `re`, `dataclasses`, `argparse`, `ctypes`); restrict `pytest`, `hypothesis`, and `ruff` strictly to dev-only dependencies.
  2. Enforce `.gitignore` globs `*.db`, `*.db-*`, `*.sqlite`, `*.sqlite*` so all SQLite sidecars (`-wal`, `-shm`, `-journal`) are blocked regardless of extension.
  3. Enforce `scripts/check_repo_hygiene.py` in pre-commit and CI:
     - **Repo-wide:** block forbidden binary/DB extensions (`.db`, `.sqlite*`, `.cdb`, `.unity3d`, `.sig`, `.exe`, `.dll`, `.bak`) and files `> 1 MiB`.
     - **Code, tests, scripts, and configs (`src/`, `tests/`, `scripts/`, `config/`):** block raw non-ASCII Japanese Unicode literals — all synthetic fixtures and committed JSON configs (`aliases.json`, `glossary.json`) MUST use pure ASCII `\uXXXX` escapes. (`DraftPlan/` historical notes are excluded from the raw-JP text check only.)
- **Consequences:** Zero dependency/wheel conflicts when invoked by Kyouka, unambiguous CI enforcement for Stage 2 configs, and airtight protection against accidental binary or copyrighted dialogue commits.
