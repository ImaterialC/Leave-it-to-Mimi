"""Lean single-threaded stdlib CLI progress bar and stage reporter (stderr-only, --json-safe)."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO


def _supports_unicode_blocks(stream: TextIO) -> bool:
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        "█░".encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


class ProgressBar:
    """Single-threaded throttled progress bar rendered strictly to stderr when TTY-enabled."""

    def __init__(
        self,
        label: str,
        total: int,
        *,
        unit: str = "items",
        enabled: bool | None = None,
        stream: TextIO | None = None,
        width: int = 20,
        min_interval: float = 0.08,
    ) -> None:
        self.label = label
        self.total = max(int(total), 0)
        self.unit = unit
        self.stream: TextIO = stream if stream is not None else sys.stderr
        self.enabled = (
            bool(enabled)
            if enabled is not None
            else bool(getattr(self.stream, "isatty", lambda: False)())
        )
        self.width = max(int(width), 8)
        self.min_interval = min_interval
        self.count = 0
        self._start = 0.0
        self._last_draw = 0.0
        self._last_len = 0
        self._use_unicode = _supports_unicode_blocks(self.stream) if self.enabled else False

    def __enter__(self) -> ProgressBar:
        self._start = time.monotonic()
        self._last_draw = 0.0
        if self.enabled:
            self._draw(force=True)
        return self

    def update(self, step: int = 1, *, detail: str = "") -> None:
        self.count += step
        if self.enabled:
            self._draw(force=False, detail=detail)

    def set(self, count: int, *, detail: str = "") -> None:
        self.count = count
        if self.enabled:
            self._draw(force=False, detail=detail)

    def _draw(self, *, force: bool, detail: str = "") -> None:
        now = time.monotonic()
        if not force and (now - self._last_draw) < self.min_interval and self.count < self.total:
            return
        self._last_draw = now
        elapsed = now - self._start
        if self.total > 0:
            ratio = min(max(self.count / self.total, 0.0), 1.0)
            filled = int(round(ratio * self.width))
            pct = int(ratio * 100)
            bar_char, empty_char = ("█", "░") if self._use_unicode else ("#", "-")
            bar = bar_char * filled + empty_char * (self.width - filled)
            line = f"[{self.label}] [{bar}] {pct:3d}% ({self.count:,}/{self.total:,} {self.unit}) {elapsed:.1f}s"
        else:
            line = f"[{self.label}] {self.count:,} {self.unit} ({elapsed:.1f}s)"
        if detail:
            line = f"{line} {detail}"
        pad = max(0, self._last_len - len(line))
        self.stream.write("\r" + line + (" " * pad))
        self.stream.flush()
        self._last_len = len(line)

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if not self.enabled:
            return
        elapsed = time.monotonic() - self._start
        status = "FAILED" if exc_type is not None else "Done"
        if self.total > 0:
            line = f"[{self.label}] {status} ({self.count:,}/{self.total:,} {self.unit}, {elapsed:.1f}s)"
        else:
            line = f"[{self.label}] {status} ({self.count:,} {self.unit}, {elapsed:.1f}s)"
        pad = max(0, self._last_len - len(line))
        self.stream.write("\r" + line + (" " * pad) + "\n")
        self.stream.flush()
        self._last_len = 0


class ProgressReporter:
    """Factory passed through pipeline calls; defaults to quiet when disabled or non-TTY."""

    def __init__(self, *, enabled: bool | None = None, stream: TextIO | None = None) -> None:
        self.stream: TextIO = stream if stream is not None else sys.stderr
        self.enabled = (
            bool(enabled)
            if enabled is not None
            else bool(getattr(self.stream, "isatty", lambda: False)())
        )

    def bar(self, label: str, total: int, *, unit: str = "items") -> ProgressBar:
        return ProgressBar(label, total, unit=unit, enabled=self.enabled, stream=self.stream)

    @contextmanager
    def stage(self, label: str) -> Iterator[None]:
        if not self.enabled:
            yield
            return
        start = time.monotonic()
        self.stream.write(f"[{label}]...")
        self.stream.flush()
        try:
            yield
        except BaseException:
            elapsed = time.monotonic() - start
            self.stream.write(f" FAILED ({elapsed:.1f}s)\n")
            self.stream.flush()
            raise
        elapsed = time.monotonic() - start
        self.stream.write(f" done ({elapsed:.1f}s)\n")
        self.stream.flush()


NULL_PROGRESS = ProgressReporter(enabled=False)


def get_progress(progress: ProgressReporter | None) -> ProgressReporter:
    return progress if progress is not None else NULL_PROGRESS
