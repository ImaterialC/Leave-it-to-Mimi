"""Strict Kevga XUnity.AutoTranslator 5.2 line codec and [mimi:managed] header helpers."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from dataclasses import dataclass

from .lookup_forms import strip_dotnet_whitespace

MIMI_MANAGED_PREFIX = "// [mimi:managed]"

_LINE_SPLIT_RE = re.compile(r"\r\n|\n|\r")
_DIRECTIVE_RE = re.compile(r"^#(set|unset|enable|disable)\s+(.*)$", re.IGNORECASE)
_REGEX_PREFIX_RE = re.compile(r"^(?:sr|r):", re.IGNORECASE)
_HEX4_RE = re.compile(r"^[0-9a-fA-F]{4}$")

# Exact .NET System.Text.RegularExpressions.Regex.Escape metacharacter set
_DOTNET_REGEX_META = frozenset(r"\*+?|{[()^$.#")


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
    has_percent3d_escape: bool = False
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


def _read_translation_line_and_decode(line: str) -> tuple[str, str, str, str, bool] | None:
    """Port of Kevga/XUnity.AutoTranslator TextHelper.ReadTranslationLineAndDecode.

    Returns (raw_key, decoded_key, raw_value, decoded_value, had_percent3d) or None if
    the line has 0 or >1 unescaped '=' separators or an inline '//' before '='.
    Raises XuatCodecError on invalid \\uXXXX escapes or lone surrogates.
    """
    if not line:
        return None

    parts: list[str] = []
    raw_eq_idx = -1
    raw_end_idx = len(line)
    buf: list[str] = []
    escape_next = False
    had_percent3d = False
    i = 0
    n = len(line)

    while i < n:
        c = line[i]
        if escape_next:
            if c == "=" or c == "\\":
                buf.append(c)
            elif c == "n":
                buf.append("\n")
            elif c == "r":
                buf.append("\r")
            elif c == "u":
                if i + 4 < n and _HEX4_RE.match(line[i + 1 : i + 5]):
                    code = int(line[i + 1 : i + 5], 16)
                    if 0xD800 <= code <= 0xDBFF:
                        if (
                            i + 10 < n
                            and line[i + 5 : i + 7] == "\\u"
                            and _HEX4_RE.match(line[i + 7 : i + 11])
                        ):
                            low = int(line[i + 7 : i + 11], 16)
                            if 0xDC00 <= low <= 0xDFFF:
                                cp = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                                buf.append(chr(cp))
                                i += 10
                                escape_next = False
                                i += 1
                                continue
                        raise XuatCodecError(f"Unpaired high surrogate \\u{line[i + 1 : i + 5]}")
                    if 0xDC00 <= code <= 0xDFFF:
                        raise XuatCodecError(f"Unpaired low surrogate \\u{line[i + 1 : i + 5]}")
                    buf.append(chr(code))
                    i += 4
                else:
                    raise XuatCodecError(f"Invalid unicode escape in line: {line[:60]!r}")
            else:
                # Mirror Kevga TextHelper.cs default branch: preserve '\\' + c verbatim
                # (including '\\t', '\\"', '\\d', '\\[', etc.)
                buf.append("\\")
                buf.append(c)
            escape_next = False
            i += 1
            continue

        if c == "\\":
            escape_next = True
            i += 1
            continue

        if c == "=":
            if len(parts) >= 1:
                # Mirror Kevga TextHelper.cs: >1 unescaped '=' drops the entire line
                return None
            parts.append("".join(buf))
            buf.clear()
            raw_eq_idx = i
            i += 1
            continue

        if c == "%":
            if i + 2 < n and line[i + 1] == "3" and line[i + 2] == "D":
                buf.append("=")
                had_percent3d = True
                i += 3
                continue
            buf.append(c)
            i += 1
            continue

        if c == "/":
            if i + 1 < n and line[i + 1] == "/":
                # Inline '//' comment terminates the line
                parts.append("".join(buf))
                raw_end_idx = i
                if len(parts) == 2:
                    dec_k, dec_v = parts[0], parts[1]
                    _check_no_lone_surrogates(dec_k)
                    _check_no_lone_surrogates(dec_v)
                    return (
                        line[:raw_eq_idx],
                        dec_k,
                        line[raw_eq_idx + 1 : raw_end_idx],
                        dec_v,
                        had_percent3d,
                    )
                return None
            buf.append(c)
            i += 1
            continue

        buf.append(c)
        i += 1

    # Dangling trailing backslash at EOF is dropped (matching TextHelper.cs)
    if len(parts) != 1:
        return None

    parts.append("".join(buf))
    dec_k, dec_v = parts[0], parts[1]
    _check_no_lone_surrogates(dec_k)
    _check_no_lone_surrogates(dec_v)
    return (
        line[:raw_eq_idx],
        dec_k,
        line[raw_eq_idx + 1 : raw_end_idx],
        dec_v,
        had_percent3d,
    )


def unescape_xuat_field(raw: str) -> tuple[str, bool]:
    """Decode a single XUAT field matching Kevga TextHelper.ReadTranslationLineAndDecode.

    Decodes \\\\, \\=, \\n, \\r, \\uXXXX, and uppercase %3D.
    Preserves \\t and all unknown \\x sequences verbatim (\\ + x).
    """
    had_percent3d = False
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "%" and i + 2 < n and raw[i + 1] == "3" and raw[i + 2] == "D":
            out.append("=")
            had_percent3d = True
            i += 3
            continue
        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "r":
                out.append("\r")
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
                out.append("\\")
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    decoded = "".join(out)
    _check_no_lone_surrogates(decoded)
    return decoded, had_percent3d


def escape_xuat_field(text: str, *, is_key: bool) -> str:
    """Encode a decoded string safely for a standard XUAT Key=Value line.

    Aligns with Kevga TextHelper.ReadTranslationLineAndDecode + Rule 01 (%3D for '=').
    Trims outer .NET whitespace on literal keys (matched via XUnity 4-form trimmed lookup)
    so raw leading/trailing tabs or spaces from MasterDB never leak onto exported LHS keys.
    Rejects '//' (which TextHelper strips as an inline comment and cannot round-trip).
    Leaves internal literal tab untouched because TextHelper does not decode '\\t'.
    """
    _check_no_lone_surrogates(text)
    if is_key:
        text = strip_dotnet_whitespace(text)
        if not text:
            raise XuatCodecError("XUAT key cannot be empty")
        if text.startswith("//") or _DIRECTIVE_RE.match(text) or _REGEX_PREFIX_RE.match(text):
            raise XuatCodecError(f"XUAT key starts with reserved prefix: {text[:16]!r}")
    if "//" in text:
        raise XuatCodecError("XUAT field contains '//' which TextHelper treats as an inline comment")
    if "%3D" in text:
        raise XuatCodecError(
            "XUAT field contains literal uppercase '%3D', which cannot round-trip losslessly (decoded as '=')"
        )
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "=":
            out.append("%3D")
        else:
            out.append(ch)
    return "".join(out)


def dotnet_regex_escape(text: str) -> str:
    """Escape a literal substring for .NET System.Text.RegularExpressions.Regex.

    Escapes only .NET regex metacharacters (\\ * + ? | { [ ( ) ^ $ . #) and encodes
    newlines/CR as \\n / \\r so generated patterns remain strictly single-line.
    """
    out: list[str] = []
    for ch in text:
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch in _DOTNET_REGEX_META:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _encode_for_texthelper_regex(text: str) -> str:
    """Encode a regex pattern or replacement so Kevga TextHelper decodes it back verbatim.

    - Encodes '=' as '\\=' (preventing TextHelper lidx > 1 drop).
    - Encodes raw '\\n' / '\\r' as '\\n' / '\\r'.
    - Doubles backslashes that TextHelper would otherwise consume ('\\\\', '\\=', '\\n', '\\r',
      '\\u' followed by 4 hex digits, or trailing '\\'), while leaving regex escapes like '\\d',
      '\\[', '\\.' intact (since TextHelper preserves unknown '\\x' verbatim).
    - Rejects '//' (which TextHelper treats as an inline comment).
    """
    _check_no_lone_surrogates(text)
    if "//" in text:
        raise XuatCodecError("XUAT regex contains '//' which TextHelper strips as an inline comment")
    if "%3D" in text:
        raise XuatCodecError(
            "XUAT regex contains literal uppercase '%3D', which TextHelper decodes as '=' before regex parsing"
        )
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "=":
            out.append("\\=")
            i += 1
            continue
        if ch == "\n":
            out.append("\\n")
            i += 1
            continue
        if ch == "\r":
            out.append("\\r")
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                out.append("\\\\")
                i += 1
                continue
            nxt = text[i + 1]
            if nxt in ("\\", "=", "n", "r"):
                out.append("\\\\")
                i += 1
                continue
            if nxt == "u" and i + 6 <= n and _HEX4_RE.match(text[i + 2 : i + 6]):
                out.append("\\\\")
                i += 1
                continue
            out.append("\\")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def format_xuat_regex_line(kind: str, pattern: str, replacement: str) -> str:
    """Serialize a safe, single-line XUAT r:/sr: rule matching Kevga TextHelper + RegexTranslation.

    Does NOT apply bogus '\\"' escaping (RegexTranslation slices IndexOf('\"')..LastIndexOf('\"')).
    Round-trip verifies through parse_xuat_line before returning.
    """
    k = kind.lower()
    if k not in ("r", "sr"):
        raise XuatCodecError(f"Unsupported regex kind: {kind!r}")
    if not pattern:
        raise XuatCodecError("XUAT regex pattern cannot be empty")
    if "\n" in pattern or "\r" in pattern:
        raise XuatCodecError("Regex pattern contains raw newline; encode as \\\\n before formatting")

    enc_pat = _encode_for_texthelper_regex(pattern)
    enc_rep = _encode_for_texthelper_regex(replacement)
    if "\n" in enc_pat or "\r" in enc_pat or "\n" in enc_rep or "\r" in enc_rep:
        raise XuatCodecError("Formatted regex line must be strictly single-line")

    needs_rhs_quotes = ('"' in enc_rep) or enc_rep.startswith(f"{k}:")
    rhs = f'"{enc_rep}"' if needs_rhs_quotes else enc_rep
    line = f'{k}:"{enc_pat}"={rhs}'
    parsed = parse_xuat_line(line, 1)
    if parsed.kind != "regex" or parsed.regex_kind != k:
        raise XuatCodecError(f"Formatted regex failed round-trip parse: {parsed.error}")
    if parsed.decoded_key != pattern or parsed.decoded_value != replacement:
        raise XuatCodecError("Formatted regex failed exact round-trip decode")
    return line


def verify_dotnet_regex(
    pattern: str, *, use_powershell: bool = False, probe: tuple[str, str, str] | None = None,
) -> tuple[bool, str]:
    """Verify regex compiles (Python baseline, plus optional .NET Regex compile check via PowerShell)."""
    try:
        re.compile(pattern)
    except re.error as exc:
        return False, f"Python regex error: {exc}"
    if not use_powershell:
        return True, ""
    powershell = shutil.which("powershell")
    if not powershell:
        return False, ".NET regex verification unavailable: PowerShell not found"
    try:
        proc = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                """
                $ErrorActionPreference = 'Stop'
                $bytes = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
                $data = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json
                $rx = [regex]::new($data.pattern, [Text.RegularExpressions.RegexOptions]::None,
                                    [TimeSpan]::FromMilliseconds(200))
                if ($null -ne $data.probe) {
                    $sample, $replacement, $expected = $data.probe
                    if (!$rx.IsMatch($sample) -or $rx.Replace($sample, $replacement) -cne $expected -or
                        $rx.IsMatch($sample + '!') -or $rx.IsMatch(('9' * 65536) + $sample)) { exit 1 }
                }
                """,
            ],
            input=base64.b64encode(json.dumps({"pattern": pattern, "probe": probe}).encode()).decode("ascii"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip().splitlines()[0] if (proc.stderr or proc.stdout).strip() else "exit != 0"
            return False, f".NET regex error: {err}"
        return True, ""
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        return False, f".NET regex verification unavailable: {exc}"


def _slice_xuat_regex_quotes(text: str, *, label: str) -> str:
    """Mirror Kevga RegexTranslation.cs quote slicing (IndexOf('\"')..LastIndexOf('\"'))."""
    start_idx = text.find('"')
    if start_idx == -1:
        return text
    start_idx += 1
    end_idx = text.rfind('"')
    if end_idx != start_idx - 1:
        return text[start_idx:end_idx]
    raise XuatCodecError(f"Regex {label} starts with '\"' without a closing '\"'")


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
    """Parse a single physical line matching Kevga TextTranslationCache + TextHelper + RegexTranslation."""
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
    if stripped.startswith("#") and find_unescaped_equals(line) <= 0:
        # Legacy section headers in PriconneRe-TL like ##Profile## or ##UB##
        return XuatLine(line_no=line_no, kind="comment", raw_line=line)
    if stripped.startswith("---") and stripped.endswith("---"):
        # Legacy section dividers like ---story_detail---
        return XuatLine(line_no=line_no, kind="comment", raw_line=line)

    try:
        decoded = _read_translation_line_and_decode(line)
    except XuatCodecError as exc:
        return XuatLine(
            line_no=line_no,
            kind="malformed",
            raw_line=line,
            error=str(exc),
        )

    if decoded is None:
        return XuatLine(
            line_no=line_no,
            kind="malformed",
            raw_line=line,
            error="Missing or multiple unescaped '=' separator(s) (or '//' before '=')",
        )

    raw_key, dec_key, raw_val, dec_val, had_p3d = decoded
    if not dec_key:
        return XuatLine(
            line_no=line_no,
            kind="malformed",
            raw_line=line,
            raw_key=raw_key,
            raw_value=raw_val,
            error="Empty key",
        )

    # Kevga TextTranslationCache checks key.StartsWith("sr:") / "r:" AFTER TextHelper decode
    if dec_key.startswith("sr:") or dec_key.startswith("r:"):
        rkind = "sr" if dec_key.startswith("sr:") else "r"
        key_body = dec_key[len(rkind) + 1 :]
        val_body = dec_val
        if val_body.startswith(f"{rkind}:"):
            val_body = val_body[len(rkind) + 1 :]
        try:
            pat = _slice_xuat_regex_quotes(key_body, label="key")
            rep = _slice_xuat_regex_quotes(val_body, label="value")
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
            kind="regex",
            raw_line=line,
            regex_kind=rkind,
            raw_key=pat,
            decoded_key=pat,
            raw_value=rep,
            decoded_value=rep,
            has_percent3d_escape=had_p3d,
            has_percent3d_hazard=had_p3d,
        )

    return XuatLine(
        line_no=line_no,
        kind="entry",
        raw_line=line,
        raw_key=raw_key,
        decoded_key=dec_key,
        raw_value=raw_val,
        decoded_value=dec_val,
        has_percent3d_escape=had_p3d,
        has_percent3d_hazard=("%253D" in raw_key or "%253D" in raw_val),
    )
