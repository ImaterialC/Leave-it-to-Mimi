"""Module entrypoint for `py -3.12 -m mimi`."""

from __future__ import annotations

from mimi.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
