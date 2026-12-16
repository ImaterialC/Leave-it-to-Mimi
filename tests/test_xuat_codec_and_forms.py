"""Tests for XUAT codec, 4-form whitespace parity, headers, and placeholders."""

from __future__ import annotations

import pytest

from mimi.extract.text_utils import extract_placeholders
from mimi.xuat.codec import (
    XuatCodecError,
    escape_xuat_field,
    format_mimi_header,
    parse_mimi_header,
    parse_xuat_line,
    split_xuat_lines,
    split_xuat_lines_with_eol,
    unescape_xuat_field,
)
from mimi.xuat.lookup_forms import compute_four_forms


def test_codec_roundtrip_and_percent3d_parity() -> None:
    samples = [
        "Hello, world!",
        "<color=#FF5500>Critical!</color>",
        "Line 1\nLine 2\tTabbed\\Backslash",
        "100% damage and %3d format",
        "R: 100% / SR: Rare Item",
        "Emoji \U0001f600 test",
    ]
    for s in samples:
        enc = escape_xuat_field(s, is_key=False)
        assert "\n" not in enc and "\r" not in enc
        if "=" in s:
            assert "%3D" in enc
        dec, _ = unescape_xuat_field(enc)
        assert dec == s

    # Lowercase %3d must NOT be decoded as '=' (preserves printf '%3d')
    dec_printf, had_p3d = unescape_xuat_field("Score: %3d pts")
    assert dec_printf == "Score: %3d pts"
    assert had_p3d is False


def test_codec_surrogates_and_eof_backslash() -> None:
    # Valid UTF-16 surrogate pair decodes into supplementary scalar
    dec, _ = unescape_xuat_field(r"Smile \uD83D\uDE00")
    assert dec == "Smile \U0001f600"

    # Lone high or low surrogate rejected
    with pytest.raises(XuatCodecError):
        unescape_xuat_field(r"Broken \uD83D")
    with pytest.raises(XuatCodecError):
        unescape_xuat_field(r"Broken \uDE00")
    with pytest.raises(XuatCodecError):
        escape_xuat_field("Bad \ud800", is_key=False)

    # Dangling backslash at EOF is dropped cleanly (TextHelper.cs parity)
    dec_eof, _ = unescape_xuat_field("abc\\")
    assert dec_eof == "abc"


def test_codec_key_prefix_guards_vs_value() -> None:
    for bad_key in ("r:abc", "SR:test", "//comment", "#set foo"):
        with pytest.raises(XuatCodecError):
            escape_xuat_field(bad_key, is_key=True)

    # Values starting with R: or SR: are valid!
    assert escape_xuat_field("R: 100%", is_key=False) == "R: 100%"
    assert escape_xuat_field("SR: Rare Item", is_key=False) == "SR: Rare Item"


def test_strict_xuat_line_splitting() -> None:
    # \v, \f, \u2028, \u2029 must NOT split physical lines
    text = "a=1\r\nb=2\rc=\u2028kept\n"
    lines = split_xuat_lines(text)
    assert lines == ["a=1", "b=2", "c=\u2028kept"]
    with_eol = split_xuat_lines_with_eol(text)
    assert with_eol == [("a=1", "\r\n"), ("b=2", "\r"), ("c=\u2028kept", "\n")]


def test_parse_xuat_line_variants() -> None:
    assert parse_xuat_line("\ufeff// [mimi:managed] category=Skills", 1).kind == "comment"
    d = parse_xuat_line("#set level 1", 2)
    assert d.kind == "directive" and d.directive_name == "set" and d.directive_arg == "level 1"

    r_quoted = parse_xuat_line('r:"^HP (\\d+)$"="HP: $1"', 3)
    assert r_quoted.kind == "regex" and r_quoted.regex_kind == "r" and r_quoted.decoded_value == "HP: $1"

    r_unquoted = parse_xuat_line('sr:"^ATK (\\d+)$"=ATK $1', 4)
    assert r_unquoted.kind == "regex" and r_unquoted.regex_kind == "sr" and r_unquoted.decoded_value == "ATK $1"

    ent = parse_xuat_line("a%3Db=c%3Dd\\ne", 5)
    assert ent.kind == "entry" and ent.decoded_key == "a=b" and ent.decoded_value == "c=d\ne"
    assert ent.has_percent3d_escape is True
    assert ent.has_percent3d_hazard is False

    assert parse_xuat_line("no_equals_here", 6).kind == "malformed"


def test_mimi_managed_header_roundtrip() -> None:
    hdr = format_mimi_header(category="Skills", tables=["skill_data", "skill_action"], unit_id=103601)
    meta = parse_mimi_header(hdr)
    assert meta == {"category": "Skills", "unit_id": "103601", "tables": "skill_action,skill_data"}
    assert parse_mimi_header("// regular comment") is None


def test_four_forms_whitespace_parity() -> None:
    # Single newline + surrounding spaces collapse; double newline paragraph breaks preserved
    f1 = compute_four_forms("Hello  \n  world\n\nNext paragraph")
    assert f1.collapsed == "Helloworld\n\nNext paragraph"

    # Horizontal runs inside a single line remain distinct
    fa = compute_four_forms("Space  Key")
    fb = compute_four_forms("Space Key")
    assert fa.collapsed_sha != fb.collapsed_sha

    # \x1c-\x1f are NOT .NET whitespace
    fc = compute_four_forms("\x1cTest\x1f")
    assert fc.trimmed == "\x1cTest\x1f"


def test_placeholders_ignore_english_percentages() -> None:
    assert extract_placeholders("100% damage, 10% for 12s, 20% up, 50% + 10%") == []
    assert extract_placeholders("Deals {0} dmg to {playername} (%s / %d)") == [
        "{0}",
        "{playername}",
        "%s",
        "%d",
    ]
