"""Reader-faithful XUAT codec with strict //, %3D, \\uXXXX, and r:/sr: guards (ADR-0007).

Separates:
- Reader (`parse_xuat_line` / `decode_xuat_segment`): mirrors XUnity.AutoTranslator's
  `TextHelper.ReadTranslationLineAndDecode` semantics for indexing existing `PriconneRe-TL`
  files (`\\`, `\\=`, `\\n`, `\\r`, `\\uXXXX`, legacy `%3D` -> `=`, inline `//` comments,
  literal tabs preserved, rejecting >= 2 unescaped `=` or malformed `\\uXXXX`).
- Writer (`encode_xuat_line` / `encode_xuat_segment`): single-pass encoder with strict
  hard-blocks (`XuatCodecError`, Exit 7) for `//` asymmetry, `%3D` legacy decode hazard,
  `r:`/`sr:` regex directives, raw control chars (`\\x00`), lone surrogates, and verified
  parse-back round-trip equality.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from mimi.exit_codes import XuatCodecError

_HEX4 = re.compile(r"^[0-9A-Fa-f]{4}$")
_DIRECTIVE_PREFIX = re.compile(r"^#(?:set|unset)\b", re.IGNORECASE)
_REGEX_PREFIX = re.compile(r"^(?:sr|r):", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedXuatLine:
    """Structured parse result for a single line in an XUAT `.txt` file."""

    kind: str  # BLANK | COMMENT | DIRECTIVE | REGEX | ENTRY | ANOMALY
    line_no: int
    raw_line: str
    raw_key: str | None = None
    decoded_key: str | None = None
    decoded_value: str | None = None
    anomaly_code: str | None = None
    anomaly_detail: str | None = None
    has_percent3d_hazard: bool = False
    has_inline_comment: bool = False


def decode_xuat_segment(raw: str) -> tuple[str, bool]:
    """Decode one XUAT key or value segment in a single pass.

    Returns `(decoded_text, had_percent3d_hazard)`.
    Raises `XuatCodecError` (Exit 7) on malformed/incomplete `\\uXXXX` escapes.
    """
    out: list[str] = []
    i = 0
    length = len(raw)
    had_percent3d = False

    while i < length:
        ch = raw[i]
        if ch == "\\" and i + 1 < length:
            nxt = raw[i + 1]
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
            if nxt == "=":
                out.append("=")
                i += 2
                continue
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "r":
                out.append("\r")
                i += 2
                continue
            if nxt == "u":
                hex_part = raw[i + 2 : i + 6]
                if len(hex_part) != 4 or _HEX4.match(hex_part) is None:
                    raise XuatCodecError(
                        f"Malformed \\uXXXX escape in XUAT segment: {raw[i : i + 6]!r}",
                        error_code="XUAT_MALFORMED_UNICODE_ESCAPE",
                        detail={"sequence": raw[i : i + 6]},
                    )
                codepoint = int(hex_part, 16)
                if 0xD800 <= codepoint <= 0xDFFF:
                    raise XuatCodecError(
                        f"Lone UTF-16 surrogate escape \\u{hex_part} is forbidden in XUAT.",
                        error_code="XUAT_MALFORMED_UNICODE_ESCAPE",
                        detail={"sequence": raw[i : i + 6]},
                    )
                out.append(chr(codepoint))
                i += 6
                continue
            # Upstream XUAT reader retains backslash on unknown escapes (e.g. `\/`).
            out.append("\\")
            out.append(nxt)
            i += 2
            continue

        if ch == "%" and i + 2 < length and raw[i + 1 : i + 3].upper() == "3D":
            out.append("=")
            had_percent3d = True
            i += 3
            continue

        out.append(ch)
        i += 1

    return "".join(out), had_percent3d


def _scan_xuat_boundaries(line: str) -> tuple[list[int], int | None]:
    """Scan a single line once for unescaped `=` indices and first unescaped `//` comment."""
    eq_positions: list[int] = []
    comment_pos: int | None = None
    i = 0
    length = len(line)

    while i < length:
        ch = line[i]
        if ch == "\\" and i + 1 < length:
            nxt = line[i + 1]
            if nxt == "u":
                i += 2
                continue
            i += 2
            continue

        if ch == "/" and i + 1 < length and line[i + 1] == "/":
            comment_pos = i
            break

        if ch == "=":
            eq_positions.append(i)
        i += 1

    return eq_positions, comment_pos


def parse_xuat_line(raw_line: str, *, line_no: int = 1) -> ParsedXuatLine:
    """Parse one line from an XUAT `.txt` file using reader-faithful rules."""
    line = raw_line.rstrip("\r\n")
    stripped = line.strip()
    if not stripped:
        return ParsedXuatLine(kind="BLANK", line_no=line_no, raw_line=line)

    if stripped.startswith("//"):
        return ParsedXuatLine(kind="COMMENT", line_no=line_no, raw_line=line)

    if _DIRECTIVE_PREFIX.match(stripped):
        return ParsedXuatLine(kind="DIRECTIVE", line_no=line_no, raw_line=line)

    eq_positions, comment_pos = _scan_xuat_boundaries(line)
    effective_line = line[:comment_pos] if comment_pos is not None else line
    has_inline_comment = comment_pos is not None

    if not eq_positions:
        return ParsedXuatLine(
            kind="ANOMALY",
            line_no=line_no,
            raw_line=line,
            anomaly_code="MALFORMED_LINE",
            anomaly_detail=(
                "No unescaped '=' separator before inline '//' comment."
                if has_inline_comment
                else "No unescaped '=' separator found."
            ),
            has_inline_comment=has_inline_comment,
        )

    if len(eq_positions) > 1:
        return ParsedXuatLine(
            kind="ANOMALY",
            line_no=line_no,
            raw_line=line,
            anomaly_code="MULTIPLE_UNESCAPED_EQUALS",
            anomaly_detail=f"Found {len(eq_positions)} unescaped '=' separators.",
            has_inline_comment=has_inline_comment,
        )

    split_idx = eq_positions[0]
    raw_key = effective_line[:split_idx]
    raw_val = effective_line[split_idx + 1 :]

    if _REGEX_PREFIX.match(raw_key.lstrip()):
        return ParsedXuatLine(
            kind="REGEX",
            line_no=line_no,
            raw_line=line,
            raw_key=raw_key,
            decoded_key=raw_key,
            decoded_value=raw_val,
            has_inline_comment=has_inline_comment,
        )

    try:
        decoded_key, key_p3d = decode_xuat_segment(raw_key)
        decoded_val, val_p3d = decode_xuat_segment(raw_val)
    except XuatCodecError as exc:
        return ParsedXuatLine(
            kind="ANOMALY",
            line_no=line_no,
            raw_line=line,
            raw_key=raw_key,
            anomaly_code="BAD_ESCAPE",
            anomaly_detail=str(exc),
            has_inline_comment=has_inline_comment,
        )

    if not decoded_key or not decoded_val:
        return ParsedXuatLine(
            kind="ANOMALY",
            line_no=line_no,
            raw_line=line,
            raw_key=raw_key,
            decoded_key=decoded_key,
            decoded_value=decoded_val,
            anomaly_code="EMPTY_KEY_OR_VALUE",
            anomaly_detail="Decoded XUAT key and value must both be non-empty.",
            has_percent3d_hazard=key_p3d or val_p3d,
            has_inline_comment=has_inline_comment,
        )

    if _REGEX_PREFIX.match(decoded_key.lstrip()):
        return ParsedXuatLine(
            kind="REGEX",
            line_no=line_no,
            raw_line=line,
            raw_key=raw_key,
            decoded_key=decoded_key,
            decoded_value=decoded_val,
            has_percent3d_hazard=key_p3d or val_p3d,
            has_inline_comment=has_inline_comment,
        )

    return ParsedXuatLine(
        kind="ENTRY",
        line_no=line_no,
        raw_line=line,
        raw_key=raw_key,
        decoded_key=decoded_key,
        decoded_value=decoded_val,
        has_percent3d_hazard=key_p3d or val_p3d,
        has_inline_comment=has_inline_comment,
    )


def _check_segment_hazards(text: str, *, field_name: str) -> None:
    if not text:
        raise XuatCodecError(
            f"XUAT {field_name} must not be empty.",
            error_code="XUAT_EMPTY_FIELD",
            detail={"field": field_name},
        )
    if "\x00" in text:
        raise XuatCodecError(
            f"Raw NUL control character is forbidden in XUAT {field_name}.",
            error_code="XUAT_CONTROL_CHAR_FORBIDDEN",
            detail={"field": field_name},
        )
    for ch in text:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise XuatCodecError(
                f"Lone UTF-16 surrogate U+{code:04X} is forbidden in XUAT {field_name}.",
                error_code="XUAT_SURROGATE_FORBIDDEN",
                detail={"field": field_name, "codepoint": f"U+{code:04X}"},
            )
    if "//" in text:
        raise XuatCodecError(
            f"Literal '//' in XUAT {field_name} is hard-blocked due to reader/writer asymmetry "
            "(ADR-0007).",
            error_code="XUAT_DOUBLE_SLASH_UNVERIFIED",
            detail={"field": field_name},
        )
    if "%3d" in text.lower():
        raise XuatCodecError(
            f"Literal '%3D' in XUAT {field_name} is hard-blocked due to legacy XUAT decoding "
            "(ADR-0007).",
            error_code="XUAT_LEGACY_PERCENT3D_HAZARD",
            detail={"field": field_name},
        )
    if field_name == "key" and _DIRECTIVE_PREFIX.match(text.lstrip()):
        raise XuatCodecError(
            "XUAT directive prefix (#set/#unset) is forbidden in literal managed keys.",
            error_code="XUAT_DIRECTIVE_FORBIDDEN",
            detail={"field": field_name},
        )
    if _REGEX_PREFIX.match(text.lstrip()):
        raise XuatCodecError(
            f"Regex directive prefix ('r:'/'sr:') is forbidden in managed XUAT {field_name}.",
            error_code="XUAT_REGEX_DIRECTIVE_FORBIDDEN",
            detail={"field": field_name},
        )


def validate_xuat_literal_pair(key_text: str, value_text: str) -> None:
    """Validate that `(key_text, value_text)` obeys all ADR-0007 literal-line safety rules."""
    _check_segment_hazards(key_text, field_name="key")
    _check_segment_hazards(value_text, field_name="value")


def encode_xuat_segment(text: str, *, field_name: str = "segment") -> str:
    """Encode a single XUAT key or value segment in one pass (ADR-0007).

    Escapes: `\\` -> `\\\\`, `=` -> `\\=`, LF -> `\\n`, CR -> `\\r`.
    Literal tabs (`\\t`) pass through unmodified.
    """
    _check_segment_hazards(text, field_name=field_name)
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "=":
            out.append("\\=")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        else:
            out.append(ch)
    return "".join(out)


def encode_xuat_line(key_text: str, value_text: str) -> str:
    """Encode `(key_text, value_text)` to an XUAT `.txt` line and prove exact round-trip."""
    enc_key = encode_xuat_segment(key_text, field_name="key")
    enc_val = encode_xuat_segment(value_text, field_name="value")
    encoded = f"{enc_key}={enc_val}"

    # Mandatory parse-back round-trip proof (ADR-0007)
    parsed = parse_xuat_line(encoded, line_no=1)
    if (
        parsed.kind != "ENTRY"
        or parsed.decoded_key != key_text
        or parsed.decoded_value != value_text
    ):
        raise XuatCodecError(
            "Encoded XUAT line failed mandatory parse-back round-trip verification.",
            error_code="XUAT_ROUNDTRIP_MISMATCH",
            detail={
                "parsed_kind": parsed.kind,
                "anomaly_code": parsed.anomaly_code,
            },
        )
    return encoded
