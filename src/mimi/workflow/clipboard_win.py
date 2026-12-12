"""Small Win32 UTF-16 clipboard helper; other platforms fail with a CLI usage error."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

from mimi.exit_codes import CliUsageError


def copy_text(text: str) -> None:
    if sys.platform != "win32":
        raise CliUsageError(
            "Clipboard support is available only on Windows.", error_code="PLATFORM_UNSUPPORTED"
        )
    if "\x00" in text:
        raise CliUsageError("Clipboard text may not contain NUL.", error_code="CLIPBOARD_NUL")
    try:
        payload = text.encode("utf-16-le", errors="strict") + b"\x00\x00"
    except UnicodeEncodeError as exc:
        raise CliUsageError(
            "Clipboard text contains an unpaired surrogate.", error_code="CLIPBOARD_TEXT_INVALID"
        ) from exc
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    handle = kernel32.GlobalAlloc(0x0002, len(payload))  # GMEM_MOVEABLE
    if not handle:
        raise CliUsageError(
            "Could not allocate clipboard memory.", error_code="CLIPBOARD_ALLOCATION_FAILED"
        )
    locked = kernel32.GlobalLock(handle)
    if not locked:
        kernel32.GlobalFree(handle)
        raise CliUsageError("Could not lock clipboard memory.", error_code="CLIPBOARD_LOCK_FAILED")
    ctypes.memmove(locked, payload, len(payload))
    kernel32.GlobalUnlock(handle)
    opened = False
    try:
        for _ in range(20):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.025)
        if not opened or not user32.EmptyClipboard():
            raise CliUsageError(
                "Could not open or empty the clipboard.", error_code="CLIPBOARD_OPEN_FAILED"
            )
        if not user32.SetClipboardData(13, handle):  # CF_UNICODETEXT
            raise CliUsageError(
                "Could not set clipboard text.", error_code="CLIPBOARD_WRITE_FAILED"
            )
        handle = None
    finally:
        if opened:
            user32.CloseClipboard()
        if handle:
            kernel32.GlobalFree(handle)
