"""Mocked Win32 clipboard boundary tests (no clipboard or OS mutation)."""

from __future__ import annotations

import ctypes

import pytest

from mimi.exit_codes import CliUsageError
from mimi.workflow import clipboard_win


def test_non_windows_and_invalid_utf16_have_clean_exit2(monkeypatch):
    monkeypatch.setattr(clipboard_win.sys, "platform", "linux")
    with pytest.raises(CliUsageError) as unsupported:
        clipboard_win.copy_text("text")
    assert unsupported.value.error_code == "PLATFORM_UNSUPPORTED"
    monkeypatch.setattr(clipboard_win.sys, "platform", "win32")
    with pytest.raises(CliUsageError):
        clipboard_win.copy_text("bad\x00text")
    with pytest.raises(CliUsageError):
        clipboard_win.copy_text("\ud800")


def test_win32_signatures_and_success_transfer_ownership(monkeypatch):
    monkeypatch.setattr(clipboard_win.sys, "platform", "win32")
    allocation = ctypes.create_string_buffer(256)
    pointer = ctypes.addressof(allocation)
    frees = []

    class FakeFn:
        def __init__(self, result):
            self.result = result
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self.result

    class User32:
        OpenClipboard = FakeFn(1)
        EmptyClipboard = FakeFn(1)
        SetClipboardData = FakeFn(1)
        CloseClipboard = FakeFn(1)

    class Kernel32:
        GlobalAlloc = FakeFn(pointer)
        GlobalLock = FakeFn(pointer)
        GlobalUnlock = FakeFn(1)
        GlobalFree = FakeFn(0)

        @staticmethod
        def free(handle):
            frees.append(handle)
            return 0

    Kernel32.GlobalFree = FakeFn(0)
    Kernel32.GlobalFree.__call__ = Kernel32.free
    libs = {"user32": User32(), "kernel32": Kernel32()}
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **_kwargs: libs[name], raising=False)
    clipboard_win.copy_text("hello")
    assert User32.OpenClipboard.restype is clipboard_win.wintypes.BOOL
    assert User32.SetClipboardData.argtypes[0] is clipboard_win.wintypes.UINT
    assert frees == []


def test_lock_failure_frees_allocation_and_open_retries(monkeypatch):
    monkeypatch.setattr(clipboard_win.sys, "platform", "win32")
    monkeypatch.setattr(clipboard_win.time, "sleep", lambda _delay: None)
    allocation = ctypes.create_string_buffer(64)
    pointer = ctypes.addressof(allocation)
    freed = []

    class FakeFn:
        def __init__(self, values):
            self.values = list(values) if isinstance(values, list) else [values]
            self.argtypes = None
            self.restype = None
            self.calls = 0

        def __call__(self, *args):
            self.calls += 1
            value = self.values.pop(0) if len(self.values) > 1 else self.values[0]
            return value(*args) if callable(value) else value

    class User32:
        OpenClipboard = FakeFn([0, 0, 1])
        EmptyClipboard = FakeFn(1)
        SetClipboardData = FakeFn(1)
        CloseClipboard = FakeFn(1)

    class Kernel32:
        GlobalAlloc = FakeFn(pointer)
        GlobalLock = FakeFn([0, pointer])
        GlobalUnlock = FakeFn(1)
        GlobalFree = FakeFn(lambda handle: freed.append(handle) or 0)

    libs = {"user32": User32(), "kernel32": Kernel32()}
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **_kwargs: libs[name], raising=False)
    with pytest.raises(CliUsageError, match="lock clipboard"):
        clipboard_win.copy_text("text")
    assert freed == [pointer]

    Kernel32.GlobalLock = FakeFn(pointer)
    freed.clear()
    clipboard_win.copy_text("text")
    assert User32.OpenClipboard.calls == 3
    assert freed == []
