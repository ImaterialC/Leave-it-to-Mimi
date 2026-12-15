"""Strict XUnity.AutoTranslator (XUAT) line codec and [mimi:managed] header helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass

MIMI_MANAGED_PREFIX = "// [mimi:managed]"

_LINE_SPLIT_RE = re.compile(r"\r\n|\n|\r")
_DIRECTIVE_RE = re.compile(r"^#(set|unset|enable|disable)\s+(.*)$", re.IGNORECASE)
_REGEX_LINE_RE = re.compile(r'^(sr|r):"((?:\\.|[^"\\])*)"="((?:\\.|[^"\\])*)"$')
_REGEX_PREFIX_RE = re.compile(r"^(?:sr|r):", re.IGNORECASE)
_HEX4_RE = re.compile(r"^[0-9a-fA-F]{4}$")


class XuatCodecError(ValueError):
    """Raised when an entry cannot be safely encoded or decoded in XUAT format."""


@dataclass(slots=True)
class XuatLine:
    line_no: int
    kind: str  # blank | comment | directive | entry | regex | malformed
    raw_line: str
    raw_key: str = ""
    decoded_key: str = ""
    raw_value: str = ""
    decoded_value: str = ""
    regex_kind: str = ""  # r | sr
    directive_name: str = ""
    directive_arg: str = ""
    has_percent3d_hazard: bool = False
    error: str = ""


def split_xuat_lines(text: str) -> list[str]:
    """Split strictly on CRLF, LF, or CR (matching upstream XUnity TextTranslationCache)."""
    if not text:
        return []
    lines = _LINE_SPLIT_RE.split(text)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def split_xuat_lines_with_eol(text: str) -> list[tuple[str, str]]:
    """Return [(line_without_eol, eol), ...] splitting strictly on CRLF, LF, or CR."""
    if not text:
        return []
    out: list[tuple[str, str]] = []
    pos = 0
    for m in _LINE_SPLIT_RE.finditer(text):
        out.append((text[pos : m.start()], m.group(0)))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], ""))
    return out


def format_mimi_header(
    *,
    category: str,
    tables: list[str],
    unit_id: int | None = None,
) -> str:
    parts = [MIMI_MANAGED_PREFIX, f"category={category}"]
    if unit_id is not None:
        parts.append(f"unit_id={unit_id}")
    if tables:
        parts.append(f"tables={','.join(sorted(set(tables)))}")
    return " ".join(parts)


def parse_mimi_header(first_line: str) -> dict[str, str] | None:
    """Parse line 1 of a file to check if it is Mimi-managed."""
    s = first_line.lstrip("\ufeff").strip()
    if not s.startswith(MIMI_MANAGED_PREFIX):
        return None
    meta: dict[str, str] = {}
    rest = s[len(MIMI_MANAGED_PREFIX) :].strip()
    for token in rest.split():
        if "=" in token:
            k, v = token.split("=", 1)
            meta[k.strip()] = v.strip()
    return meta


def _check_no_lone_surrogates(text: str) -> None:
    for ch in text:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise XuatCodecError(f"Lone surrogate code point U+{code:04X} is not allowed")


def unescape_xuat_field(raw: str) -> tuple[str, bool]:
    """Decode XUAT escapes (\\n, \\r, \\t, \\\\, \\=, \\uXXXX, uppercase %3D).

    Returns (decoded_text, had_percent3d_escape).
    """
    had_percent3d = "%3D" in raw
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "%" and raw[i : i + 3] == "%3D":
            out.append("=")
            i += 3
            continue
        if ch == "\\":
            if i + 1 >= n:
                # Mirror upstream TextHelper.cs: dangling single backslash at EOF is dropped.
                break
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "r":
                out.append("\r")
                i += 2
            elif nxt == "t":
                out.append("\t")
                i += 2
            elif nxt == "\\":
                out.append("\\")
                i += 2
            elif nxt == "=":
                out.append("=")
                i += 2
            elif nxt == "u" and i + 6 <= n and _HEX4_RE.match(raw[i + 2 : i + 6]):
                code = int(raw[i + 2 : i + 6], 16)
                if 0xD800 <= code <= 0xDBFF:
                    # Try combining valid UTF-16 surrogate pair
                    if (
                        i + 12 <= n
                        and raw[i + 6 : i + 8] == "\\u"
                        and _HEX4_RE.match(raw[i + 8 : i + 12])
                    ):
                        low = int(raw[i + 8 : i + 12], 16)
                        if 0xDC00 <= low <= 0xDFFF:
                            cp = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                            out.append(chr(cp))
                            i += 12
                            continue
                    raise XuatCodecError(f"Unpaired high surrogate \\u{raw[i + 2 : i + 6]}")
                if 0xDC00 <= code <= 0xDFFF:
                    raise XuatCodecError(f"Unpaired low surrogate \\u{raw[i + 2 : i + 6]}")
                out.append(chr(code))
                i += 6
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    decoded = "".join(out)
    _check_no_lone_surrogates(decoded)
    return decoded, had_percent3d


def escape_xuat_field(text: str, *, is_key: bool) -> str:
    """Encode a decoded string safely for a standard XUAT Key=Value line."""
    _check_no_lone_surrogates(text)
    if is_key:
        if not text:
            raise XuatCodecError("XUAT key cannot be empty")
        if text.startswith("//") or text.startswith("#") or _REGEX_PREFIX_RE.match(text):
            raise XuatCodecError(f"XUAT key starts with reserved prefix: {text[:16]!r}")
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "=":
            out.append("%3D")
        else:
            out.append(ch)
    return "".join(out)


def find_unescaped_equals(line: str) -> int:
    """Find the index of the first unescaped '=' separator in a standard XUAT line."""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "=":
            return i
        i += 1
    return -1


def parse_xuat_line(raw_line: str, line_no: int) -> XuatLine:
    """Parse a single physical line from a XUAT .txt file."""
    line = raw_line[1:] if line_no == 1 and raw_line.startswith("\ufeff") else raw_line
    stripped = line.strip()
    if not stripped:
        return XuatLine(line_no=line_no, kind="blank", raw_line=line)
    if stripped.startswith("//"):
        return XuatLine(line_no=line_no, kind="comment", raw_line=line)
    dm = _DIRECTIVE_RE.match(stripped)
    if dm:
        return XuatLine(
            line_no=line_no,
            kind="directive",
            raw_line=line,
            directive_name=dm.group(1).lower(),
            directive_arg=dm.group(2).strip(),
        )
    if stripped.startswith("#"):
        # Legacy section headers in PriconneRe-TL like ##Profile## or ##UB##
        return XuatLine(line_no=line_no, kind="comment", raw_line=line)
    if stripped.startswith("---") and stripped.endswith("---"):
        # Legacy section dividers like ---story_detail---
        return XuatLine(line_no=line_no, kind="comment", raw_line=line)

    if _REGEX_PREFIX_RE.match(stripped):
        rm = _REGEX_LINE_RE.match(stripped)
        if rm:
            return XuatLine(
                line_no=line_no,
                kind="regex",
                raw_line=line,
                regex_kind=rm.group(1).lower(),
                raw_key=rm.group(2),
                decoded_key=rm.group(2),
                raw_value=rm.group(3),
                decoded_value=rm.group(3),
            )
        # Fallback for PriconneRe-TL unquoted RHS regexes like: r:"^pattern$"=Replacement
        if stripped.startswith(('r:"', 'sr:"')):
            prefix, rest = stripped.split(":", 1)
            eq_idx = rest.find('"=')
            if eq_idx > 1:
                pat = rest[1:eq_idx]
                rep = rest[eq_idx + 2 :]
                if rep.startswith('"') and rep.endswith('"') and len(rep) >= 2:
                    rep = rep[1:-1]
                return XuatLine(
                    line_no=line_no,
                    kind="regex",
                    raw_line=line,
                    regex_kind=prefix.lower(),
                    raw_key=pat,
                    decoded_key=pat,
                    raw_value=rep,
                    decoded_value=rep,
                )
        return XuatLine(
            line_no=line_no,
            kind="malformed",
            raw_line=line,
            error="Malformed regex translation line",
        )

    eq_pos = find_unescaped_equals(line)
    if eq_pos <= 0:
        return XuatLine(
            line_no=line_no,
            kind="malformed",
            raw_line=line,
            error="Missing '=' separator",
        )

    raw_key = line[:eq_pos]
    raw_val = line[eq_pos + 1 :]
    try:
        dec_key, key_p3d = unescape_xuat_field(raw_key)
        dec_val, val_p3d = unescape_xuat_field(raw_val)
    except XuatCodecError as exc:
        return XuatLine(
            line_no=line_no,
            kind="malformed",
            raw_line=line,
            raw_key=raw_key,
            raw_value=raw_val,
            error=str(exc),
        )

    return XuatLine(
        line_no=line_no,
        kind="entry",
        raw_line=line,
        raw_key=raw_key,
        decoded_key=dec_key,
        raw_value=raw_val,
        decoded_value=dec_val,
        has_percent3d_hazard=key_p3d or val_p3d,
    )
