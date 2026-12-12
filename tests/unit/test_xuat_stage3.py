"""Stage 3 unit & Hypothesis property tests: XUAT codec, indexer/seeder, collision gate."""

from __future__ import annotations

import io
import os
import re
import sqlite3
import subprocess
import zipfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import mimi.xuat.indexer as indexer_mod
from mimi.delta.engine import ingest_master_snapshot
from mimi.exit_codes import (
    CliUsageError,
    ExitCode,
    GlobalCollisionError,
    IllegalStateTransitionError,
    PathSafetyError,
    XuatCodecError,
)
from mimi.extract.db_text import extract_placeholder_tokens
from mimi.extract.entry_id import compute_entry_id
from mimi.state.db import init_state_db, open_state_db
from mimi.state.transitions import create_revision, transition_work_state
from mimi.xuat.codec import (
    decode_xuat_segment,
    encode_xuat_line,
    encode_xuat_segment,
    parse_xuat_line,
    split_xuat_lines,
)
from mimi.xuat.collision import run_codec_validation_gate, run_global_collision_gate
from mimi.xuat.indexer import index_tl_root, seed_from_external_keys
from mimi.xuat.lookup_forms import compute_whitespace_forms, is_dotnet_whitespace
from mimi.xuat.regex_rules import (
    ScopeTracker,
    _required_literal,
    compile_external_regex_rule,
    evaluate_external_regexes_detailed,
    translate_dotnet_regex,
)
from mimi.xuat.tags import validate_tags_and_placeholders, visible_len
from tests.fixtures.synthetic_master import build_stage2_derived_db

# Safe non-surrogate characters for Hypothesis round-trip property testing
_SAFE_CHARS = st.characters(
    blacklist_categories=("Cs",),
    blacklist_characters=("\x00",),
)


def _is_valid_managed_key(text: str) -> bool:
    if not text or "//" in text or "%3D" in text:
        return False
    stripped = text.lstrip().lower()
    return not stripped.startswith(("r:", "sr:", "#set", "#unset", "#enable"))


def _is_valid_managed_value(text: str) -> bool:
    # Values MAY legitimately start with R:/SR:/#set or contain lowercase %3d
    return bool(text) and "//" not in text and "%3D" not in text


_SAFE_KEYS = st.text(_SAFE_CHARS, min_size=1, max_size=40).filter(_is_valid_managed_key)
_SAFE_VALUES = st.text(_SAFE_CHARS, min_size=1, max_size=40).filter(_is_valid_managed_value)


def test_space_flag_printf_and_br_void_codec_parity() -> None:
    for token in ("% +d", "% 05d", "%  d"):
        assert extract_placeholder_tokens(token) == [token]
    for prose in ("% is", "% us", "% ds", "% Xs"):
        assert extract_placeholder_tokens(prose) == []
    assert visible_len("<br>") == visible_len("<br/>") == visible_len("<br />") == 0


def test_streamreader_decode_replaces_bad_utf8_and_detects_utf16_bom() -> None:
    raw = b"Key=Value\nBroken=bad\x81\xae\n"
    text, encoding, hazards = indexer_mod._decode_streamreader_text(raw)
    assert encoding == "UTF-8"
    assert text == "Key=Value\nBroken=bad\ufffd\ufffd\n"
    assert [item["byte_offset"] for item in hazards] == [20, 21]
    assert [item["line_no"] for item in hazards] == [2, 2]
    assert [item["bad_bytes_hex"] for item in hazards] == ["81", "ae"]

    utf16 = "Key=Value\r\n".encode("utf-16")
    text16, encoding16, hazards16 = indexer_mod._decode_streamreader_text(utf16)
    assert text16 == "Key=Value\r\n"
    assert encoding16 == "UTF-16LE"
    assert hazards16 == []


def test_dotnet_regex_named_group_translation_and_unsupported_fail_closed() -> None:
    translated, error = translate_dotnet_regex(r"(?<=id:)(?<name>[A-Z]+)-\k<name>-[\k'name']")
    assert error is None
    assert translated == r"(?<=id:)(?P<name>[A-Z]+)-(?P=name)-[\k'name']"
    translated, error = translate_dotnet_regex(r"(?<word>ab)\k<word>")
    assert error is None
    assert translated == r"(?P<word>ab)(?P=word)"
    translated, error = translate_dotnet_regex(r"(?'word'ab)\k'word'")
    assert error is None
    assert translated == r"(?P<word>ab)(?P=word)"
    assert translate_dotnet_regex(r"(?'open-close'a)")[0] is None

    for pattern in (r"[](?<name>a)]", r"[^](?<name>a)]"):
        translated, error = translate_dotnet_regex(pattern)
        assert error is None
        assert translated == pattern
        compiled = re.compile(translated)
        if pattern.startswith("[]"):
            assert compiled.fullmatch("]") is not None
        else:
            assert compiled.fullmatch("]") is None

    translated, error = translate_dotnet_regex(r"[\W_]+")
    assert error is None
    compiled = re.compile(translated)
    assert compiled.fullmatch("!") and compiled.fullmatch("_")
    assert compiled.fullmatch("\u3099") is None
    word, error = translate_dotnet_regex(r"^\w$")
    assert error is None
    assert re.fullmatch(word, "\u203f") is not None  # Pc connector punctuation
    assert re.fullmatch(word, "\u2160") is None  # Nl is not in .NET's \w set
    assert re.fullmatch(word, "\u00bd") is None  # No is not in .NET's \w set
    boundary, error = translate_dotnet_regex(r"^\b\w+\b$")
    assert error is None
    assert re.fullmatch(boundary, "\u304b\u3099") is not None

    balancing = compile_external_regex_rule(
        rule_id=1,
        rel_path="rules.txt",
        line_no=1,
        rule_kind="REGEX",
        decoded_key="r:(?<open-close>a)",
        decoded_value="x",
        scope_json=None,
    )
    unicode_category = compile_external_regex_rule(
        rule_id=2,
        rel_path="rules.txt",
        line_no=2,
        rule_kind="REGEX",
        decoded_key=r"r:\p{L}+",
        decoded_value="x",
        scope_json=None,
    )
    pathological = compile_external_regex_rule(
        rule_id=3,
        rel_path="rules.txt",
        line_no=3,
        rule_kind="REGEX",
        decoded_key=r"r:^(a+)+$",
        decoded_value="x",
        scope_json=None,
    )
    assert not balancing.verifiable
    assert not unicode_category.verifiable
    assert not pathological.verifiable


def test_external_regex_evaluator_deduplicates_forms_and_keeps_named_rule_matches() -> None:
    rule = compile_external_regex_rule(
        rule_id=7,
        rel_path="rules.txt",
        line_no=1,
        rule_kind="REGEX",
        decoded_key=r"r:^(?<token>Alpha)\k<token>$",
        decoded_value="x",
        scope_json=None,
    )
    assert rule.verifiable
    forms = compute_whitespace_forms("AlphaAlpha")
    result = evaluate_external_regexes_detailed([rule], [forms, forms])
    assert result.unverifiable == {}
    assert result.evaluated_count == 1
    assert result.matches[7] == {
        0: ["exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"],
        1: ["exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"],
    }


def test_external_regex_timeout_marks_rule_unverifiable_and_keeps_prior_matches() -> None:
    safe = compile_external_regex_rule(
        rule_id=10,
        rel_path="rules.txt",
        line_no=1,
        rule_kind="REGEX",
        decoded_key="r:^safe$",
        decoded_value="x",
        scope_json=None,
    )
    slow = compile_external_regex_rule(
        rule_id=11,
        rel_path="rules.txt",
        line_no=2,
        rule_kind="REGEX",
        decoded_key="r:^(?:a|aa)+$",
        decoded_value="x",
        scope_json=None,
    )
    assert safe.verifiable and slow.verifiable
    result = evaluate_external_regexes_detailed(
        [safe, slow],
        [compute_whitespace_forms("safe"), compute_whitespace_forms("a" * 50 + "!")],
        timeout_seconds=0.05,
        total_timeout_seconds=2.0,
    )
    assert 10 in result.matches
    assert result.matches[10][0] == ["exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"]
    assert 11 in result.unverifiable
    assert result.timed_out_count == 1


def test_scoped_case_insensitive_regex_disables_literal_pruning() -> None:
    rule = compile_external_regex_rule(
        rule_id=8,
        rel_path="rules.txt",
        line_no=1,
        rule_kind="REGEX",
        decoded_key=r"r:(?mi:alpha)",
        decoded_value="x",
        scope_json=None,
    )
    assert rule.verifiable
    assert _required_literal(r"(?mi:alpha)") is None

    result = evaluate_external_regexes_detailed([rule], [compute_whitespace_forms("ALPHA")])
    assert result.unverifiable == {}
    assert result.matches[8] == {0: ["exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"]}


def test_total_regex_deadline_counts_unfinished_rules_as_timeouts() -> None:
    rule = compile_external_regex_rule(
        rule_id=9,
        rel_path="rules.txt",
        line_no=1,
        rule_kind="REGEX",
        decoded_key="r:^safe$",
        decoded_value="x",
        scope_json=None,
    )
    result = evaluate_external_regexes_detailed(
        [rule], [compute_whitespace_forms("safe")], total_timeout_seconds=0.0
    )
    assert result.timed_out_count == 1
    assert 9 in result.unverifiable


def test_total_deadline_counts_an_actively_running_rule() -> None:
    safe = compile_external_regex_rule(
        rule_id=11,
        rel_path="rules.txt",
        line_no=1,
        rule_kind="REGEX",
        decoded_key="r:^safe$",
        decoded_value="x",
        scope_json=None,
    )
    slow = compile_external_regex_rule(
        rule_id=12,
        rel_path="rules.txt",
        line_no=2,
        rule_kind="REGEX",
        decoded_key="r:^(?:a|aa)+$",
        decoded_value="x",
        scope_json=None,
    )
    result = evaluate_external_regexes_detailed(
        [safe, slow],
        [compute_whitespace_forms("safe"), compute_whitespace_forms("a" * 5000 + "!")],
        timeout_seconds=10.0,
        total_timeout_seconds=5.0,
    )
    assert result.evaluated_count == 1
    assert result.timed_out_count == 1
    assert 12 in result.unverifiable


def test_unicode_word_regex_blocks_seed_and_collision_for_japanese_key(tmp_path: Path) -> None:
    state = tmp_path / "state.sqlite3"
    init_state_db(state)
    master = build_stage2_derived_db(tmp_path / "master.db", item_count=1)
    raw = sqlite3.connect(str(master))
    try:
        raw.execute(
            "UPDATE item_data SET item_name = ? WHERE item_id = 1;",
            ("\u30ab\u3099\u30bf\u30ab\u30ca\u6f22\u5b57",),
        )
        raw.commit()
    finally:
        raw.close()

    conn = open_state_db(state, require_latest_schema=True)
    try:
        ingest_master_snapshot(conn, master)
        root = tmp_path / "tl"
        root.mkdir()
        (root / "rules.txt").write_text(
            "\u30ab\u3099\u30bf\u30ab\u30ca\u6f22\u5b57=Same Translation\n"
            "r:^\\w+$=Regex Override\n",
            encoding="utf-8",
        )
        index_tl_root(conn, root)

        seed = seed_from_external_keys(conn, dry_run=True)
        assert seed.matched_exact == 1
        assert seed.skipped_collision == 1
        assert seed.seeded_drafted == 0

        entry_id = compute_entry_id("item_data", "item_id=1", "item_name")
        _draft_entry(conn, 1, entry_id, "Same Translation")
        with pytest.raises(GlobalCollisionError) as collision:
            run_global_collision_gate(conn)
        assert collision.value.detail["class_d_count"] == 1
        assert any(
            item["detail"].get("conflict_kind") == "REGEX_OVERRIDE"
            for item in collision.value.detail["blocking_items"]
        )
    finally:
        conn.close()


def test_invalid_utf8_source_is_indexed_visible_and_seed_hazard(tmp_path: Path) -> None:
    parsed = indexer_mod._parse_text_source("bad.txt", b"BadKey=bad\x81\xae\n")
    assert len(parsed) == 9
    assert parsed[4][0]["decoded_key"] == "BadKey"
    assert parsed[4][0]["decoded_value"] == "bad\ufffd\ufffd"
    assert parsed[4][0]["has_encoding_hazard"] == 1
    assert parsed[7][0]["code"] == "TL_INVALID_UTF8_REPLACED"
    assert parsed[8][0]["byte_offset"] == 10

    state = tmp_path / "state.sqlite3"
    init_state_db(state)
    conn = open_state_db(state, require_latest_schema=True)
    try:
        root = tmp_path / "tl"
        root.mkdir()
        (root / "bad.txt").write_bytes(b"BadKey=bad\x81\xae\n")
        summary = index_tl_root(conn, root)
        assert summary.encoding_hazard_count == 2
        assert summary.encoding_hazard_files_count == 1
        visible = conn.execute(
            "SELECT decoded_key, has_encoding_hazard FROM external_keys WHERE decoded_key='BadKey';"
        ).fetchone()
        assert visible == ("BadKey", 1)
        provenance = conn.execute(
            "SELECT encoding_hazards_json FROM external_files WHERE rel_path='bad.txt';"
        ).fetchone()
        assert '"byte_offset":10' in provenance[0]
    finally:
        conn.close()


def test_malformed_utf16_reports_utf16_anomaly_code() -> None:
    malformed = b"\xff\xfe" + "Key=Value\n".encode("utf-16-le") + b"\x00\xd8"
    parsed = indexer_mod._parse_text_source("bad16.txt", malformed)
    anomalies = [item for item in parsed[7] if item["code"] == "TL_INVALID_UTF16_REPLACED"]
    assert len(anomalies) == 1
    assert anomalies[0]["code"] == "TL_INVALID_UTF16_REPLACED"
    assert anomalies[0]["detail"]["encoding"] == "UTF-16LE"


def test_replacement_decoded_key_stays_collision_visible_but_cannot_seed(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state.sqlite3"
    init_state_db(state)
    master = build_stage2_derived_db(tmp_path / "master.db", item_count=1)
    raw = sqlite3.connect(str(master))
    try:
        row = raw.execute("SELECT item_name FROM item_data WHERE item_id=1;").fetchone()
        key_text = str(row[0])
    finally:
        raw.close()

    conn = open_state_db(state, require_latest_schema=True)
    try:
        ingest_master_snapshot(conn, master)
        root = tmp_path / "tl"
        root.mkdir()
        (root / "corrupt.txt").write_bytes(
            key_text.encode("utf-8") + b"=Different safe draft // \x81\xae\n"
        )
        index_tl_root(conn, root)
        entry_id = compute_entry_id("item_data", "item_id=1", "item_name")
        seed = seed_from_external_keys(conn, dry_run=True)
        assert seed.matched_exact == 1
        assert seed.seeded_drafted == 0
        assert seed.skipped_codec_hazard == 1

        _draft_entry(conn, 1, entry_id, "Different safe draft ")
        with pytest.raises(GlobalCollisionError) as collision:
            run_global_collision_gate(conn)
        assert collision.value.detail["class_d_count"] == 1
        assert collision.value.detail["baseline_satisfied_count"] == 0
        assert collision.value.detail["blocking_items"][0]["detail"]["conflict_kind"] == (
            "LITERAL_ENCODING_HAZARD"
        )
    finally:
        conn.close()


@given(key=_SAFE_KEYS, value=_SAFE_VALUES)
@settings(max_examples=150, deadline=None)
def test_xuat_codec_roundtrip_property(key: str, value: str) -> None:
    encoded = encode_xuat_line(key, value)
    parsed = parse_xuat_line(encoded, line_no=1)
    assert parsed.kind == "ENTRY"
    assert parsed.decoded_key == key
    assert parsed.decoded_value == value


def test_xuat_codec_escapes_surrogates_percent3d_and_hard_blocks() -> None:
    # Single-pass escaping of \, =, LF, CR while preserving literal tabs
    k = "<color=#FF0000>A=B\\C</color>\nLine2\tTab\rEnd"
    v = "Val=1\\2\nNext\tTab"
    line = encode_xuat_line(k, v)
    assert "\\=" in line
    assert "\\n" in line
    assert "\t" in line
    assert "\\t" not in line
    parsed = parse_xuat_line(line)
    assert parsed.kind == "ENTRY"
    assert parsed.decoded_key == k
    assert parsed.decoded_value == v

    # Non-ASCII long-s (\u017f) must NOT be misclassified as ASCII `sr:` or `#set`
    long_s_line = encode_xuat_line("\u017fr:literal", "#\u017fet literal")
    long_s_parsed = parse_xuat_line(long_s_line)
    assert long_s_parsed.kind == "ENTRY"
    assert long_s_parsed.decoded_key == "\u017fr:literal"
    assert long_s_parsed.decoded_value == "#\u017fet literal"

    # P2-3: Legitimate translations starting with "R: ..." / "SR: ..." / "r: ..." are ALLOWED
    for allowed_val in ("R: 100%", "SR: Rare Item", "r: note", "sr: note", "#set note"):
        enc = encode_xuat_line("RankKey", allowed_val)
        p_val = parse_xuat_line(enc)
        assert p_val.kind == "ENTRY"
        assert p_val.decoded_key == "RankKey"
        assert p_val.decoded_value == allowed_val

    # P1-8: Reader decodes ONLY uppercase %3D -> '='; lowercase %3d stays literal (printf %3d)
    dec_upper, had_upper = decode_xuat_segment("\\u30c6\\u30b9\\u30c8%3D1")
    assert dec_upper == "\u30c6\u30b9\u30c8=1"
    assert had_upper is True

    dec_lower, had_lower = decode_xuat_segment("Score: %3d")
    assert dec_lower == "Score: %3d"
    assert had_lower is False

    # Writer allows lowercase printf %3d while blocking uppercase %3D
    enc_printf = encode_xuat_line("Score: %3d", "Points: %3d")
    p_printf = parse_xuat_line(enc_printf)
    assert p_printf.kind == "ENTRY"
    assert p_printf.decoded_key == "Score: %3d"
    assert p_printf.decoded_value == "Points: %3d"
    assert p_printf.has_percent3d_hazard is False

    # P2-4: Reader combines valid UTF-16 surrogate pairs (\uD83D\uDE00 -> U+1F600)
    dec_emoji, _ = decode_xuat_segment("Hi \\uD83D\\uDE00!")
    assert dec_emoji == "Hi \U0001f600!"

    # P2-4: Upstream EOF trailing-backslash handling drops dangling single '\' at EOF
    p_eof_bs = parse_xuat_line("Key=Val\\")
    assert p_eof_bs.kind == "ENTRY"
    assert p_eof_bs.decoded_key == "Key"
    assert p_eof_bs.decoded_value == "Val"

    p_eof_escaped_bs = parse_xuat_line("Key=Val\\\\")
    assert p_eof_escaped_bs.kind == "ENTRY"
    assert p_eof_escaped_bs.decoded_value == "Val\\"

    p_eof_only_bs = parse_xuat_line("Key=\\")
    assert p_eof_only_bs.kind == "ANOMALY"
    assert p_eof_only_bs.anomaly_code == "EMPTY_KEY_OR_VALUE"

    # P1-5: split_xuat_lines splits ONLY on CRLF/LF/CR, never on \v, \f, \x85, \u2028, \u2029
    tricky = "A\u2028B=C\u2029D\vE\fF\x85G\r\nSecond=Line\rThird=End\n"
    assert split_xuat_lines(tricky) == [
        "A\u2028B=C\u2029D\vE\fF\x85G",
        "Second=Line",
        "Third=End",
    ]

    # Unknown escape retains backslash (upstream TextHelper.cs reader behavior)
    dec_unk, _ = decode_xuat_segment("\\/path\\d+")
    assert dec_unk == "\\/path\\d+"

    # Inline comment truncates value after '=', invalidates line if before '='
    p_inline = parse_xuat_line("Key=Value//trailing comment")
    assert p_inline.kind == "ENTRY"
    assert p_inline.decoded_key == "Key"
    assert p_inline.decoded_value == "Value"
    assert p_inline.has_inline_comment is True

    p_bad_inline = parse_xuat_line("Key//comment=Value")
    assert p_bad_inline.kind == "ANOMALY"
    assert p_bad_inline.anomaly_code == "MALFORMED_LINE"

    # Multiple unescaped '=' rejected
    p_multi_eq = parse_xuat_line("A=B=C")
    assert p_multi_eq.kind == "ANOMALY"
    assert p_multi_eq.anomaly_code == "MULTIPLE_UNESCAPED_EQUALS"

    # Regex and directives recognized cleanly by reader (case-sensitive r:/sr: on key)
    assert parse_xuat_line("r:^foo$=bar").kind == "REGEX"
    assert parse_xuat_line("sr:^foo$=bar").kind == "REGEX"
    assert parse_xuat_line("R: Title=R: Title").kind == "ENTRY"
    assert parse_xuat_line("#set level 1").kind == "DIRECTIVE"
    assert parse_xuat_line("#unset level 1 // note").kind == "DIRECTIVE"
    assert parse_xuat_line("#enable fallback").kind == "DIRECTIVE"
    assert parse_xuat_line("// full comment").kind == "COMMENT"

    # Malformed \uXXXX and unpaired surrogates fail closed (Exit 7)
    for bad_seq in ("\\u123", "\\uZZZZ", "\\uD800", "\\uDC00", "\\uD83Dabc", "\\uD83D\\u0041"):
        with pytest.raises(XuatCodecError) as u_exc:
            decode_xuat_segment(bad_seq)
        assert u_exc.value.exit_code == ExitCode.VALIDATION_OR_CODEC_BLOCKED

    # Hard-blocks on encode (Exit 7): //, uppercase %3D, key r:/sr:, NUL, key #set/#unset/#enable
    for bad_k, bad_v, expected_code in (
        ("http://example", "ok", "XUAT_DOUBLE_SLASH_UNVERIFIED"),
        ("ok", "a//b", "XUAT_DOUBLE_SLASH_UNVERIFIED"),
        ("k%3Dv", "ok", "XUAT_LEGACY_PERCENT3D_HAZARD"),
        ("ok", "v%3D1", "XUAT_LEGACY_PERCENT3D_HAZARD"),
        ("r:^test$", "ok", "XUAT_REGEX_DIRECTIVE_FORBIDDEN"),
        ("sr:^test$", "ok", "XUAT_REGEX_DIRECTIVE_FORBIDDEN"),
        ("#set foo", "ok", "XUAT_DIRECTIVE_FORBIDDEN"),
        ("#enable fallback", "ok", "XUAT_DIRECTIVE_FORBIDDEN"),
        ("bad\x00key", "ok", "XUAT_CONTROL_CHAR_FORBIDDEN"),
        ("", "ok", "XUAT_EMPTY_FIELD"),
    ):
        with pytest.raises(XuatCodecError) as enc_exc:
            encode_xuat_line(bad_k, bad_v)
        assert enc_exc.value.exit_code == ExitCode.VALIDATION_OR_CODEC_BLOCKED
        assert enc_exc.value.error_code == expected_code

    with pytest.raises(XuatCodecError):
        encode_xuat_segment("a//b")


def test_whitespace_forms_upstream_parity_and_printf_percentages() -> None:
    # P1-1: Upstream UntranslatedText.PerformInternalTrimming NEVER collapses horizontal runs
    f_double = compute_whitespace_forms("Space  Key")
    f_single = compute_whitespace_forms("Space Key")
    assert f_double.exact == "Space  Key"
    assert f_double.trimmed == "Space  Key"
    assert f_double.ws_collapsed == "Space  Key"
    assert f_double.trimmed_ws_collapsed == "Space  Key"
    assert f_double.trimmed_ws_collapsed != f_single.trimmed_ws_collapsed

    # Surrounding newline whitespace and single \r\n ARE removed (ja: whitespaceBetweenWords=False)
    f_nl = compute_whitespace_forms("  Hello \r\n World  ")
    assert f_nl.exact == "  Hello \r\n World  "
    assert f_nl.trimmed == "Hello \r\n World"
    assert f_nl.ws_collapsed == "  HelloWorld  "
    assert f_nl.trimmed_ws_collapsed == "HelloWorld"

    # Repeating paragraph breaks (\n\n and \r\n\r\n) are preserved verbatim
    assert compute_whitespace_forms("Para1\n\nPara2").trimmed_ws_collapsed == "Para1\n\nPara2"
    assert (
        compute_whitespace_forms("Para1\r\n\r\nPara2").trimmed_ws_collapsed == "Para1\r\n\r\nPara2"
    )

    # Exact .NET char.IsWhiteSpace membership (includes \u3000/\u2000/\x85, excludes \x1c..\x1f)
    for ws_ch in (" ", "\t", "\r", "\n", "\x85", "\u00a0", "\u2000", "\u3000"):
        assert is_dotnet_whitespace(ws_ch) is True
    for non_dotnet_ws in ("\x1c", "\x1d", "\x1e", "\x1f"):
        assert is_dotnet_whitespace(non_dotnet_ws) is False
        assert compute_whitespace_forms(f"{non_dotnet_ws}Key{non_dotnet_ws}").trimmed == (
            f"{non_dotnet_ws}Key{non_dotnet_ws}"
        )

    # P1-2: Normal English percentage prose must NOT trigger printf placeholder false positives
    for pct_phrase in (
        "100% damage",
        "10% for 12s",
        "20% up",
        "15% in battle",
        "50% + 10%",
        "50%+10%",
        "20%up",
        "100%dmg",
        "Crit % down",
        "TP % up",
        "ATK % for 12s",
    ):
        assert extract_placeholder_tokens(pct_phrase) == []
        res = validate_tags_and_placeholders("\u30c0\u30e1\u30fc\u30b8100%", pct_phrase)
        assert res.ok is True, f"False positive on {pct_phrase!r}: {res.errors}"

    # Real printf specifiers remain strictly matched
    assert extract_placeholder_tokens("%1$s deals %.1f (%02d hits, %3d%%)") == [
        "%1$s",
        "%.1f",
        "%02d",
        "%3d",
        "%%",
    ]
    assert extract_placeholder_tokens("Lasts %ds") == ["%d"]
    assert extract_placeholder_tokens("Signed % d and padded % 5d") == ["% d", "% 5d"]
    assert extract_placeholder_tokens("Crit % down; TP % up; ATK % for 12s") == []
    assert validate_tags_and_placeholders("HP %d%%", "HP %d%%").ok is True
    assert validate_tags_and_placeholders("HP %d%%", "HP 100%").ok is False

    # Placeholders, Unity rich-text, strict NGUI tags vs literal [EX]/[SP]
    src = "<color=#FF0000>{0}</color> [b]{{A}}[/b] [EX]"
    good_tgt = "<color=#FF0000>{0}</color> [b]{{A}}[/b] [SP] 100% damage"
    assert validate_tags_and_placeholders(src, good_tgt).ok is True
    assert visible_len("<color=#FF0000>Hi</color>[FF00AA]![-][EX]") == 7

    assert validate_tags_and_placeholders(src, "<color=#FF0000>{0}</color> [b]{A}[/b]").ok is False
    assert validate_tags_and_placeholders(src, "<color=#FF0000>{0} [b]{{A}}[/b]").ok is False
    assert validate_tags_and_placeholders(src, "<color=#FF0000>{0}</color> {{A}}[/b]").ok is False


def test_enable_only_scope_is_persisted_for_literal_and_regex_rules(tmp_path: Path) -> None:
    tracker = ScopeTracker()
    tracker.apply_directive("#enable Zeta")
    tracker.apply_directive("#enable Alpha")
    assert tracker.to_scope_json() == '{"enabled_tags":["alpha","zeta"]}'

    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    tl_root = tmp_path / "tl"
    tl_root.mkdir()
    (tl_root / "enabled.txt").write_text(
        "#enable fallback\nLiteral Enabled=Value\nr:^regex-enabled$=Value\n",
        encoding="utf-8",
    )

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        index_tl_root(conn, tl_root)
        literal_scope = conn.execute(
            "SELECT scope_json FROM external_keys WHERE decoded_key = ?;",
            ("Literal Enabled",),
        ).fetchone()
        regex_scope = conn.execute(
            "SELECT scope_json FROM external_regex_rules WHERE decoded_key = ?;",
            ("r:^regex-enabled$",),
        ).fetchone()
        expected_scope = '{"enabled_tags":["fallback"]}'
        assert literal_scope == (expected_scope,)
        assert regex_scope == (expected_scope,)
    finally:
        conn.close()


def test_indexer_reads_txt_zip_bom_scopes_unicode_lines_and_hard_guards(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    tl_repo = tmp_path / "PriconneRe-TL"
    text_root = tl_repo / "src" / "BepInEx" / "Translation" / "en" / "Text"
    (text_root / "Character").mkdir(parents=True)
    (text_root / "mimi").mkdir(parents=True)

    # UTF-8 BOM file with scoped & unscoped entries, regex, splitter, Unicode U+2028, and anomaly
    bom_content = (
        "\ufeff"
        "// header comment\n"
        "#set level 1,4\n"
        "\u30e6\u30cb\u30c3\u30c8A=Unit Alpha\n"
        "r:^regex$=ignored\n"
        "#unset level 1,4\n"
        'sr:"^Split (.*)$"="$1"\n'
        "Line\u2028Intact=Val\u2029Intact\n"
        "broken_no_equals\n"
    )
    (text_root / "Character" / "units.txt").write_bytes(bom_content.encode("utf-8"))

    # Managed Mimi file detected via header marker
    (text_root / "mimi" / "managed.txt").write_text(
        "// mimi:managed unit_100101\n\u30e6\u30cb\u30c3\u30c8B=Unit Beta\n",
        encoding="utf-8",
    )

    # Ignored filesystem files: resizer + bak2 + dotfile
    (text_root / "_01.resizer.txt").write_text("resize=1\n", encoding="utf-8")
    (text_root / "old.txt.bak2").write_text("stale=1\n", encoding="utf-8")
    (text_root / ".hidden.txt").write_text("hidden=1\n", encoding="utf-8")

    # P2-5: Zip archive containing valid .txt, ignored resizer, and ignored dotfile/dotdir
    zip_path = text_root / "extra.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("nested/items.txt", "\u30a2\u30a4\u30c6\u30e01=Potion One\n")
        zf.writestr("nested/_02.resizer.txt", "skip=me\n")
        zf.writestr("nested/.dotfile.txt", "skip=dot\n")
        zf.writestr(".hidden_dir/secret.txt", "skip=dir\n")

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        summary = index_tl_root(conn, tl_repo)
        assert summary.files_indexed == 3
        assert summary.zip_members_indexed == 1
        assert summary.files_ignored == 6  # 3 fs + 3 zip ignored
        assert summary.keys_indexed == 4
        assert summary.managed_keys == 1
        assert summary.unmanaged_keys == 3
        assert summary.regex_lines == 2
        assert summary.directive_lines == 2
        anom_codes = {a["code"] for a in summary.anomalies}
        assert {"REGEX_DIRECTIVE", "MALFORMED_LINE"}.issubset(anom_codes)

        # P1-5: Unicode line separator U+2028/U+2029 stayed intact on one line
        u2028_row = conn.execute(
            "SELECT decoded_key, decoded_value FROM external_keys WHERE decoded_key LIKE ?;",
            ("Line%",),
        ).fetchone()
        assert u2028_row == ("Line\u2028Intact", "Val\u2029Intact")

        # P1-6: Scopes and regex rules persisted in SQLite
        scoped_row = conn.execute(
            "SELECT scope_json FROM external_keys WHERE decoded_key = ?;",
            ("\u30e6\u30cb\u30c3\u30c8A",),
        ).fetchone()
        assert scoped_row == ('{"levels":[1,4]}',)

        rx_rows = conn.execute(
            "SELECT rule_kind, decoded_key, scope_json FROM external_regex_rules "
            "ORDER BY line_no ASC;"
        ).fetchall()
        assert rx_rows == [
            ("REGEX", "r:^regex$", '{"levels":[1,4]}'),
            ("SPLITTER_REGEX", 'sr:"^Split (.*)$"', None),
        ]

        # P2-1: Distinct root_kind with identical rel_path succeeds without UNIQUE conflict
        alt_tl = tmp_path / "alt_tl"
        (alt_tl / "Character").mkdir(parents=True)
        (alt_tl / "Character" / "units.txt").write_text("AltKey=AltVal\n", encoding="utf-8")
        alt_summary = index_tl_root(conn, alt_tl, root_kind="override_tl")
        assert alt_summary.keys_indexed == 1

        # P2-1: Duplicate normalized zip member paths fail closed
        dup_zip_root = tmp_path / "dup_zip_tl"
        dup_zip_root.mkdir()
        with zipfile.ZipFile(dup_zip_root / "dup.zip", "w") as zf:
            zf.writestr("nested/a.txt", "k1=v1\n")
            zf.writestr("./nested\\a.txt", "k2=v2\n")
        with pytest.raises(CliUsageError) as dup_exc:
            index_tl_root(conn, dup_zip_root)
        assert dup_exc.value.error_code == "DUPLICATE_ZIP_MEMBER_PATH"

        # Corrupt zip fails closed
        bad_zip_root = tmp_path / "bad_zip_tl"
        bad_zip_root.mkdir()
        (bad_zip_root / "corrupt.zip").write_bytes(b"not a zip file")
        with pytest.raises(CliUsageError) as z_exc:
            index_tl_root(conn, bad_zip_root)
        assert z_exc.value.error_code == "CORRUPT_TL_ZIP_ARCHIVE"

        # Zip slip member fails closed
        slip_root = tmp_path / "slip_zip_tl"
        slip_root.mkdir()
        with zipfile.ZipFile(slip_root / "slip.zip", "w") as zf:
            zf.writestr("../escape.txt", "a=b\n")
        with pytest.raises(PathSafetyError) as slip_exc:
            index_tl_root(conn, slip_root)
        assert slip_exc.value.error_code == "ZIP_SLIP_BLOCKED"

        # P2-5: Canonical subpath src/BepInEx/Translation/en/Text as regular file fails closed
        bad_canon = tmp_path / "bad_canon"
        (bad_canon / "src" / "BepInEx" / "Translation" / "en").mkdir(parents=True)
        (bad_canon / "src" / "BepInEx" / "Translation" / "en" / "Text").write_text(
            "not a dir", encoding="utf-8"
        )
        with pytest.raises(CliUsageError) as canon_exc:
            index_tl_root(conn, bad_canon)
        assert canon_exc.value.error_code == "TL_ROOT_NOT_DIRECTORY"

        # Symlink / Windows junction inside TL root fails closed
        link_root = tmp_path / "link_tl"
        link_root.mkdir()
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        link_dir = link_root / "linked"
        if os.name == "nt":
            mk = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_dir), str(outside)],
                capture_output=True,
                text=True,
                check=False,
            )
            if mk.returncode == 0:
                with pytest.raises(PathSafetyError):
                    index_tl_root(conn, link_root)
        else:
            link_dir.symlink_to(outside, target_is_directory=True)
            with pytest.raises(PathSafetyError):
                index_tl_root(conn, link_root)
    finally:
        conn.close()


def test_indexer_fail_closed_walk_empty_root_and_streaming_caps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3 & P1-4: Walk errors, empty/non-TL roots, spoofed ZIP sizes, and file caps."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    healthy_root = tmp_path / "healthy_tl"
    healthy_root.mkdir()
    (healthy_root / "base.txt").write_text("KeepMe=Preserved\n", encoding="utf-8")

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        index_tl_root(conn, healthy_root)
        assert conn.execute("SELECT COUNT(*) FROM external_keys;").fetchone() == (1,)

        # P1-3: Empty directory fails closed and preserves healthy prior index
        empty_root = tmp_path / "empty_tl"
        empty_root.mkdir()
        with pytest.raises(CliUsageError) as empty_exc:
            index_tl_root(conn, empty_root)
        assert empty_exc.value.error_code == "TL_ROOT_EMPTY"
        assert conn.execute("SELECT COUNT(*) FROM external_keys;").fetchone() == (1,)

        # P1-3: Non-TL directory with random .txt (0 valid keys/regexes) also fails closed
        non_tl = tmp_path / "non_tl"
        non_tl.mkdir()
        (non_tl / "readme.txt").write_text("just plain prose without equals\n", encoding="utf-8")
        with pytest.raises(CliUsageError) as nontl_exc:
            index_tl_root(conn, non_tl)
        assert nontl_exc.value.error_code == "TL_ROOT_EMPTY"
        assert conn.execute("SELECT COUNT(*) FROM external_keys;").fetchone() == (1,)

        # P1-3: os.walk I/O error fails closed instead of silently dropping subtrees
        def _failing_walk(top, topdown=True, onerror=None, followlinks=False):
            if onerror is not None:
                onerror(PermissionError(13, "Access denied", str(top)))
            return iter(())

        with monkeypatch.context() as mp:
            mp.setattr(indexer_mod.os, "walk", _failing_walk)
            with pytest.raises(CliUsageError) as walk_exc:
                index_tl_root(conn, healthy_root)
            assert walk_exc.value.error_code == "TL_SCAN_IO_ERROR"
        assert conn.execute("SELECT COUNT(*) FROM external_keys;").fetchone() == (1,)

        # P1-4: Regular .txt file exceeding MAX_TEXT_FILE_BYTES fails closed
        big_txt_root = tmp_path / "big_txt_tl"
        big_txt_root.mkdir()
        (big_txt_root / "big.txt").write_text("K=" + ("A" * 512) + "\n", encoding="utf-8")
        with monkeypatch.context() as mp:
            mp.setattr(indexer_mod, "MAX_TEXT_FILE_BYTES", 128)
            with pytest.raises(CliUsageError) as txt_exc:
                index_tl_root(conn, big_txt_root)
            assert txt_exc.value.error_code == "TL_FILE_TOO_LARGE"

        # P1-4: Tampered ZIP header fails closed, AND streaming cap stops spoofed streams
        spoof_root = tmp_path / "spoof_zip_tl"
        spoof_root.mkdir()
        spoof_zip = spoof_root / "spoof.zip"
        with zipfile.ZipFile(spoof_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("a.txt", "K=" + ("B" * 2048) + "\n")

        orig_infolist = zipfile.ZipFile.infolist

        def _spoofed_infolist(self):
            infos = orig_infolist(self)
            for info in infos:
                info.file_size = 4  # Lie in header: claim only 4 bytes!
            return infos

        with monkeypatch.context() as mp:
            mp.setattr(zipfile.ZipFile, "infolist", _spoofed_infolist)
            mp.setattr(indexer_mod, "MAX_ZIP_ENTRY_BYTES", 256)
            with pytest.raises(CliUsageError) as tampered_exc:
                index_tl_root(conn, spoof_root)
            assert tampered_exc.value.error_code == "CORRUPT_TL_ZIP_ARCHIVE"

        # Now prove streaming cap enforces MAX_ZIP_ENTRY_BYTES even when header says 4 bytes
        with monkeypatch.context() as mp:
            mp.setattr(zipfile.ZipFile, "infolist", _spoofed_infolist)
            mp.setattr(
                zipfile.ZipFile,
                "open",
                lambda self, info, mode="r": io.BytesIO(b"K=" + (b"B" * 2048) + b"\n"),
            )
            mp.setattr(indexer_mod, "MAX_ZIP_ENTRY_BYTES", 256)
            with pytest.raises(CliUsageError) as spoof_exc:
                index_tl_root(conn, spoof_root)
            assert spoof_exc.value.error_code == "ZIP_MEMBER_TOO_LARGE"

        # P1-4: Aggregate ZIP decompressed byte cap fails closed
        agg_root = tmp_path / "agg_zip_tl"
        agg_root.mkdir()
        with zipfile.ZipFile(agg_root / "agg.zip", "w") as zf:
            zf.writestr("a.txt", "A=" + ("X" * 180) + "\n")
            zf.writestr("b.txt", "B=" + ("Y" * 180) + "\n")
        with monkeypatch.context() as mp:
            mp.setattr(indexer_mod, "MAX_ZIP_ENTRY_BYTES", 256)
            mp.setattr(indexer_mod, "MAX_ZIP_TOTAL_BYTES", 250)
            with pytest.raises(CliUsageError) as agg_exc:
                index_tl_root(conn, agg_root)
            assert agg_exc.value.error_code == "ZIP_ARCHIVE_TOO_LARGE"

        # P1-4: ZIP member-count cap fails closed
        cnt_root = tmp_path / "cnt_zip_tl"
        cnt_root.mkdir()
        with zipfile.ZipFile(cnt_root / "cnt.zip", "w") as zf:
            for idx in range(5):
                zf.writestr(f"f{idx}.txt", f"K{idx}=V{idx}\n")
        with monkeypatch.context() as mp:
            mp.setattr(indexer_mod, "MAX_ZIP_MEMBERS", 3)
            with pytest.raises(CliUsageError) as cnt_exc:
                index_tl_root(conn, cnt_root)
            assert cnt_exc.value.error_code == "ZIP_TOO_MANY_MEMBERS"

        # Explicit allow_empty=True clears prior index cleanly
        cleared = index_tl_root(conn, empty_root, allow_empty=True)
        assert cleared.keys_indexed == 0
        assert conn.execute("SELECT COUNT(*) FROM external_keys;").fetchone() == (0,)
    finally:
        conn.close()


def test_conservative_seeder_drafts_only_preflight_provenance_and_exclusions(
    tmp_path: Path,
) -> None:
    """ADR-0006, P1-2, P1-8, P1-9, P2-2, P2-3: Conservative DRAFTED-only seeder hardening."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=8)

    # Customize item names so we can test %3D provenance, whitespace Class C preflight,
    # managed/exclude skipping, scoped keys, and clean English percentages + SR: values.
    raw = sqlite3.connect(str(master))
    try:
        # item 1: clean match with English percentage + SR: prefix (MUST seed cleanly!)
        # item 2: conflicting exact duplicates -> skipped_ambiguous
        # item 3: %3D-sourced external key ("Item=3" written as "Item%3D3") -> skipped_codec_hazard
        raw.execute("UPDATE item_data SET item_name = 'Item=3' WHERE item_id = 3;")
        # item 4: Class C whitespace collision with unmanaged external variant -> skipped_collision
        raw.execute("UPDATE item_data SET item_name = 'LineA\nLineB' WHERE item_id = 4;")
        # item 5: matched only by MANAGED external file -> NOT seeded
        # item 6: marked compile_policy='EXCLUDE' -> NOT seeded
        # item 7: matched only under #set level 5 scope -> skipped_collision (scoped)
        # item 8: matched by unmanaged r: regex rule -> skipped_collision
        raw.execute("UPDATE item_data SET item_name = 'RegexTarget8' WHERE item_id = 8;")
        raw.commit()
    finally:
        raw.close()

    tl_root = tmp_path / "tl"
    (tl_root / "mimi").mkdir(parents=True)
    (tl_root / "a.txt").write_text(
        "\u30a2\u30a4\u30c6\u30e01=SR: 100% damage + 10% for 12s (50% + 10%)\n"
        "\u30a2\u30a4\u30c6\u30e02=Item Two A\n"
        "<color\\=#FF0000>{0}</color>\u30c0\u30e1\u30fc\u30b8=Missing Placeholder\n"
        "Item%3D3=Item Three From Legacy\n"
        "LineA\\nLineB=Target Four A\n"
        "LineA \\r\\n LineB=Target Four Conflict\n"
        "\u30a2\u30a4\u30c6\u30e06=Excluded Item Six\n"
        "RegexTarget8=Seed Blocked By Regex\n"
        "r:^RegexTarget\\d+$=Dynamic Override\n"
        "#set level 5\n"
        "\u30a2\u30a4\u30c6\u30e07=Scoped Only Item Seven\n"
        "#unset level 5\n",
        encoding="utf-8",
    )
    (tl_root / "b.txt").write_text(
        "\u30a2\u30a4\u30c6\u30e02=Item Two B\n",
        encoding="utf-8",
    )
    (tl_root / "mimi" / "managed.txt").write_text(
        "// mimi:managed unit_100101\n\u30a2\u30a4\u30c6\u30e05=Managed Value\n",
        encoding="utf-8",
    )

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        ingest_master_snapshot(conn, master)
        item6_eid = compute_entry_id("item_data", "item_id=6", "item_name")
        conn.execute(
            "UPDATE entries SET compile_policy = 'EXCLUDE' WHERE entry_id = ?;",
            (item6_eid,),
        )
        conn.commit()

        index_tl_root(conn, tl_root)

        # Verify %3D hazard provenance persisted in external_keys (P1-8)
        p3d_flag = conn.execute(
            "SELECT has_percent3d_hazard FROM external_keys WHERE decoded_key = 'Item=3';"
        ).fetchone()
        assert p3d_flag == (1,)

        # Dry run evaluates counts without mutating DB
        dry = seed_from_external_keys(conn, dry_run=True)
        assert dry.seeded_drafted == 1
        assert dry.skipped_ambiguous == 1
        assert dry.skipped_tag_mismatch == 1
        assert dry.skipped_codec_hazard == 1  # Item%3D3 provenance hazard
        assert dry.skipped_collision == 3  # item 4 (Class C), item 7 (scoped), item 8 (r: regex)
        assert conn.execute("SELECT COUNT(*) FROM revisions;").fetchone() == (0,)

        # Live seed writes ONLY item 1 as DRAFTED, NEVER APPROVED
        live = seed_from_external_keys(conn, dry_run=False)
        assert live.seeded_drafted == 1
        assert live.skipped_codec_hazard == 1
        assert live.skipped_collision == 3

        assert conn.execute(
            "SELECT COUNT(*) FROM entry_work WHERE workflow_state = 'APPROVED';"
        ).fetchone() == (0,)

        item1_eid = compute_entry_id("item_data", "item_id=1", "item_name")
        row = conn.execute(
            "SELECT ew.workflow_state, r.origin, r.target_text "
            "FROM entry_work AS ew "
            "JOIN revisions AS r ON r.revision_id = ew.selected_revision_id "
            "WHERE ew.entry_id = ?;",
            (item1_eid,),
        ).fetchone()
        assert row == (
            "DRAFTED",
            "PRICONNERE_SEED",
            "SR: 100% damage + 10% for 12s (50% + 10%)",
        )

        # Managed item 5 and EXCLUDE item 6 were NOT seeded
        for unseeded_id in (
            compute_entry_id("item_data", "item_id=5", "item_name"),
            item6_eid,
        ):
            st_row = conn.execute(
                "SELECT workflow_state FROM entry_work WHERE entry_id = ?;",
                (unseeded_id,),
            ).fetchone()
            assert st_row == ("UNTRANSLATED",)

        # Re-running seeder skips already-drafted entry
        rerun = seed_from_external_keys(conn, dry_run=False)
        assert rerun.seeded_drafted == 0
        assert rerun.skipped_already_translated == 1
    finally:
        conn.close()


def _draft_entry(
    conn: sqlite3.Connection,
    snapshot_id: int,
    entry_id: str,
    target_text: str,
) -> int:
    sv_id = int(
        conn.execute(
            "SELECT source_version_id FROM snapshot_entries "
            "WHERE snapshot_id = ? AND entry_id = ?;",
            (snapshot_id, entry_id),
        ).fetchone()[0]
    )
    rev_id = create_revision(
        conn,
        entry_id=entry_id,
        source_version_id=sv_id,
        target_text=target_text,
        origin="HUMAN",
    )
    transition_work_state(
        conn,
        entry_id=entry_id,
        source_version_id=sv_id,
        to_state="DRAFTED",
        actor="tester",
        reason="DRAFT_FOR_COLLISION_TEST",
        selected_revision_id=rev_id,
    )
    return sv_id


def test_global_collision_gate_classes_a_b_c_d_regex_scopes_and_workflow_filter(
    tmp_path: Path,
) -> None:
    """ADR-0008, P1-1, P1-6, P1-7: Classes A/B/C/D, upstream 4-form, regex/scopes, stale states."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    master = build_stage2_derived_db(tmp_path / "m_col.db", item_count=6)
    raw = sqlite3.connect(str(master))
    try:
        # item 1 & 2: identical exact key ("SharedKey") -> Class A / Class B
        raw.execute("UPDATE item_data SET item_name = 'SharedKey' WHERE item_id IN (1, 2);")
        # item 3 & 4: upstream 4-form whitespace equivalent ("Line1\r\nLine2" vs " Line1 \n Line2 ")
        raw.execute("UPDATE item_data SET item_name = 'Line1\r\nLine2' WHERE item_id = 3;")
        raw.execute("UPDATE item_data SET item_name = ' Line1 \n Line2 ' WHERE item_id = 4;")
        # item 5 & 6: ordinary horizontal double space ("Space  Key" vs "Space Key") -> NO Class C!
        raw.execute("UPDATE item_data SET item_name = 'Space  Key' WHERE item_id = 5;")
        raw.execute("UPDATE item_data SET item_name = 'Space Key' WHERE item_id = 6;")
        raw.commit()
    finally:
        raw.close()

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        r1 = ingest_master_snapshot(conn, master)
        eid1 = compute_entry_id("item_data", "item_id=1", "item_name")
        eid2 = compute_entry_id("item_data", "item_id=2", "item_name")
        eid3 = compute_entry_id("item_data", "item_id=3", "item_name")
        eid4 = compute_entry_id("item_data", "item_id=4", "item_name")
        eid5 = compute_entry_id("item_data", "item_id=5", "item_name")
        eid6 = compute_entry_id("item_data", "item_id=6", "item_name")

        # 1. Class A + P1-1 negative check ("Space  Key" vs "Space Key" MUST NOT Class C block!)
        _draft_entry(conn, r1.snapshot_id, eid1, "Same Translation")
        sv2 = _draft_entry(conn, r1.snapshot_id, eid2, "Same Translation")
        _draft_entry(conn, r1.snapshot_id, eid5, "Double Space Target")
        sv6 = _draft_entry(conn, r1.snapshot_id, eid6, "Single Space Target")

        rep_a = run_global_collision_gate(conn)
        assert rep_a.class_a_count == 1
        assert rep_a.class_c_count == 0
        assert rep_a.blocking_count == 0

        # 2. Class B (conflicting targets on identical exact key eid1 vs eid2) -> BLOCK (Exit 5)
        rev2_diff = create_revision(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            target_text="Different Translation",
            origin="HUMAN",
        )
        conn.execute(
            "UPDATE entry_work SET selected_revision_id = ? "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (rev2_diff, eid2, sv2),
        )
        with pytest.raises(GlobalCollisionError) as exc_b:
            run_global_collision_gate(conn)
        assert exc_b.value.exit_code == ExitCode.GLOBAL_COLLISION_BLOCKED
        assert exc_b.value.detail["class_b_count"] == 1

        # P1-7: Transition eid2 DRAFTED -> FLAGGED -> UNTRANSLATED clears selected_revision_id
        # AND even a forced stale selected_revision_id in UNTRANSLATED/FLAGGED does NOT leak!
        transition_work_state(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            to_state="FLAGGED",
            actor="qa",
            reason="FLAG_CONFLICT",
        )
        # FLAGGED must not trigger Class B
        rep_flagged = run_global_collision_gate(conn)
        assert rep_flagged.blocking_count == 0

        # Transitioning to UNTRANSLATED rejects explicit selected_revision_id and clears stale one
        with pytest.raises(IllegalStateTransitionError):
            transition_work_state(
                conn,
                entry_id=eid2,
                source_version_id=sv2,
                to_state="UNTRANSLATED",
                actor="qa",
                reason="RESET",
                selected_revision_id=rev2_diff,
            )
        transition_work_state(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            to_state="UNTRANSLATED",
            actor="qa",
            reason="RESET_TO_UNTRANSLATED",
        )
        assert conn.execute(
            "SELECT selected_revision_id FROM entry_work WHERE entry_id = ?;",
            (eid2,),
        ).fetchone() == (None,)

        # Even if a legacy DB row has a stale selected_revision_id while UNTRANSLATED, gate ignores
        conn.execute(
            "UPDATE entry_work SET selected_revision_id = ? "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (rev2_diff, eid2, sv2),
        )
        rep_stale = run_global_collision_gate(conn)
        assert rep_stale.blocking_count == 0

        # Restore eid2 as clean DRAFTED identical to eid1
        rev2_same = create_revision(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            target_text="Same Translation",
            origin="HUMAN",
        )
        transition_work_state(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            to_state="DRAFTED",
            actor="tester",
            reason="RESTORE",
            selected_revision_id=rev2_same,
        )

        # 3. Class C (upstream 4-form collision: "Line1\r\nLine2" vs " Line1 \n Line2 ")
        _draft_entry(conn, r1.snapshot_id, eid3, "Target Three")
        sv4 = _draft_entry(conn, r1.snapshot_id, eid4, "Target Four")
        with pytest.raises(GlobalCollisionError) as exc_c:
            run_global_collision_gate(conn)
        assert exc_c.value.exit_code == ExitCode.GLOBAL_COLLISION_BLOCKED
        assert exc_c.value.detail["class_c_count"] == 1

        # Align eid4 target to clear Mimi-vs-Mimi Class C
        rev4_same = create_revision(
            conn,
            entry_id=eid4,
            source_version_id=sv4,
            target_text="Target Three",
            origin="HUMAN",
        )
        conn.execute(
            "UPDATE entry_work SET selected_revision_id = ? "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (rev4_same, eid4, sv4),
        )

        # 4. Class D literal + Class C external union + scoped external non-baseline
        tl_dir = tmp_path / "tl_d"
        tl_dir.mkdir()
        (tl_dir / "ext.txt").write_text(
            "SharedKey=Same Translation\n"
            "Line1Line2=External Whitespace Conflict\n"
            "#set level 7\n"
            "Space Key=Single Space Target\n"
            "#unset level 7\n",
            encoding="utf-8",
        )
        index_tl_root(conn, tl_dir)
        with pytest.raises(GlobalCollisionError) as exc_c_ext:
            run_global_collision_gate(conn)
        assert exc_c_ext.value.detail["class_c_count"] == 1
        # Only unscoped SharedKey counts as baseline_satisfied (NOT #set level 7 Space Key!)
        assert exc_c_ext.value.detail["baseline_satisfied_count"] == 1
        assert exc_c_ext.value.detail["class_a_count"] == 0

        # 5. P1-6: Unmanaged r: / sr: regex override -> Class D BLOCK (Exit 5)
        (tl_dir / "ext.txt").write_text(
            "#set level 2\n"
            'r:"^Space Key$"="Regex Override"\n'
            "#unset level 2\n"
            'sr:"^(Line1)(Line2)$"="$1 $2"\n',
            encoding="utf-8",
        )
        index_tl_root(conn, tl_dir)
        with pytest.raises(GlobalCollisionError) as exc_rx:
            run_global_collision_gate(conn)
        assert exc_rx.value.exit_code == ExitCode.GLOBAL_COLLISION_BLOCKED
        assert exc_rx.value.detail["class_d_count"] == 2
        kinds = {item["detail"]["conflict_kind"] for item in exc_rx.value.detail["blocking_items"]}
        assert kinds == {"REGEX_OVERRIDE", "SPLITTER_REGEX_OVERRIDE"}

        # 6. P1-6: Unverifiable .NET-only regex fails closed -> Class D BLOCK (Exit 5)
        (tl_dir / "ext.txt").write_text(
            'r:"(?<a-b>uncompilable_dotnet)"="x"\n',
            encoding="utf-8",
        )
        index_tl_root(conn, tl_dir)
        with pytest.raises(GlobalCollisionError) as exc_unverif:
            run_global_collision_gate(conn)
        assert exc_unverif.value.exit_code == ExitCode.GLOBAL_COLLISION_BLOCKED
        assert exc_unverif.value.detail["class_d_count"] == 1
        assert (
            exc_unverif.value.detail["blocking_items"][0]["detail"]["conflict_kind"]
            == "UNVERIFIABLE_EXTERNAL_REGEX"
        )

        # 7. Codec validation gate catches codec/tag issues (Exit 7) while ignoring clean drafts
        codec_ok = run_codec_validation_gate(conn)
        assert codec_ok.checked_count == 6
        assert codec_ok.violation_count == 0

        bad_rev = create_revision(
            conn,
            entry_id=eid6,
            source_version_id=sv6,
            target_text="Illegal %3D Target",
            origin="HUMAN",
        )
        conn.execute(
            "UPDATE entry_work SET selected_revision_id = ? "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (bad_rev, eid6, sv6),
        )
        with pytest.raises(XuatCodecError) as codec_exc:
            run_codec_validation_gate(conn)
        assert codec_exc.value.exit_code == ExitCode.VALIDATION_OR_CODEC_BLOCKED
        assert codec_exc.value.detail["violation_count"] == 1
    finally:
        conn.close()
