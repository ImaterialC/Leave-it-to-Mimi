"""Stage 3 unit & Hypothesis property tests: XUAT codec, indexer/seeder, collision gate."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import zipfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mimi.delta.engine import ingest_master_snapshot
from mimi.exit_codes import (
    CliUsageError,
    ExitCode,
    GlobalCollisionError,
    PathSafetyError,
    XuatCodecError,
)
from mimi.extract.entry_id import compute_entry_id
from mimi.state.db import init_state_db, open_state_db
from mimi.state.transitions import create_revision, transition_work_state
from mimi.xuat.codec import (
    decode_xuat_segment,
    encode_xuat_line,
    encode_xuat_segment,
    parse_xuat_line,
)
from mimi.xuat.collision import run_global_collision_gate
from mimi.xuat.indexer import index_tl_root, seed_from_external_keys
from mimi.xuat.lookup_forms import compute_whitespace_forms
from mimi.xuat.tags import validate_tags_and_placeholders, visible_len
from tests.fixtures.synthetic_master import build_stage2_derived_db

# Safe non-surrogate characters for Hypothesis round-trip property testing
_SAFE_CHARS = st.characters(
    blacklist_categories=("Cs",),
    blacklist_characters=("\x00",),
)


def _is_valid_managed_segment(text: str) -> bool:
    if not text or "//" in text or "%3d" in text.lower():
        return False
    stripped = text.lstrip().lower()
    return not stripped.startswith(("r:", "sr:", "#set", "#unset"))


_SAFE_SEGMENTS = st.text(_SAFE_CHARS, min_size=1, max_size=40).filter(_is_valid_managed_segment)


@given(key=_SAFE_SEGMENTS, value=_SAFE_SEGMENTS)
@settings(max_examples=150, deadline=None)
def test_xuat_codec_roundtrip_property(key: str, value: str) -> None:
    encoded = encode_xuat_line(key, value)
    parsed = parse_xuat_line(encoded, line_no=1)
    assert parsed.kind == "ENTRY"
    assert parsed.decoded_key == key
    assert parsed.decoded_value == value


def test_xuat_codec_escapes_and_hard_blocks() -> None:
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

    # Reader decodes \uXXXX and legacy %3D -> '=' with hazard flag
    dec_u, had_p3d = decode_xuat_segment("\\u30c6\\u30b9\\u30c8%3D1")
    assert dec_u == "\u30c6\u30b9\u30c8=1"
    assert had_p3d is True

    # Unknown escape retains backslash (upstream TextHelper.cs reader behavior)
    dec_unk, _ = decode_xuat_segment("\\/path")
    assert dec_unk == "\\/path"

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

    # Regex and directives recognized cleanly by reader
    assert parse_xuat_line("r:^foo$=bar").kind == "REGEX"
    assert parse_xuat_line("sr:^foo$=bar").kind == "REGEX"
    assert parse_xuat_line("#set level 1").kind == "DIRECTIVE"
    assert parse_xuat_line("// full comment").kind == "COMMENT"

    # Malformed \uXXXX and lone surrogate fail closed (Exit 7)
    for bad_seq in ("\\u123", "\\uZZZZ", "\\uD800"):
        with pytest.raises(XuatCodecError) as u_exc:
            decode_xuat_segment(bad_seq)
        assert u_exc.value.exit_code == ExitCode.VALIDATION_OR_CODEC_BLOCKED

    # Hard-blocks on encode (Exit 7): //, %3D, r:/sr:, NUL, #set
    for bad_k, bad_v, expected_code in (
        ("http://example", "ok", "XUAT_DOUBLE_SLASH_UNVERIFIED"),
        ("ok", "a//b", "XUAT_DOUBLE_SLASH_UNVERIFIED"),
        ("k%3Dv", "ok", "XUAT_LEGACY_PERCENT3D_HAZARD"),
        ("ok", "v%3d1", "XUAT_LEGACY_PERCENT3D_HAZARD"),
        ("r:^test$", "ok", "XUAT_REGEX_DIRECTIVE_FORBIDDEN"),
        ("ok", "sr:^test$", "XUAT_REGEX_DIRECTIVE_FORBIDDEN"),
        ("#set foo", "ok", "XUAT_DIRECTIVE_FORBIDDEN"),
        ("bad\x00key", "ok", "XUAT_CONTROL_CHAR_FORBIDDEN"),
        ("", "ok", "XUAT_EMPTY_FIELD"),
    ):
        with pytest.raises(XuatCodecError) as enc_exc:
            encode_xuat_line(bad_k, bad_v)
        assert enc_exc.value.exit_code == ExitCode.VALIDATION_OR_CODEC_BLOCKED
        assert enc_exc.value.error_code == expected_code

    # Ensure encode_xuat_segment also enforces hazards directly
    with pytest.raises(XuatCodecError):
        encode_xuat_segment("a//b")


def test_whitespace_forms_and_tag_validation() -> None:
    forms = compute_whitespace_forms("  Hello   World \n  Line\u3000\u3000Two  ")
    assert forms.exact == "  Hello   World \n  Line\u3000\u3000Two  "
    assert forms.trimmed == "Hello   World \n  Line\u3000\u3000Two"
    assert forms.ws_collapsed == "  Hello World\nLine Two  "
    assert forms.trimmed_ws_collapsed == "Hello World\nLine Two"

    # Placeholders, Unity rich-text, strict NGUI tags vs literal [EX]/[SP]
    src = "<color=#FF0000>{0}</color> [b]{{A}}[/b] [EX]"
    good_tgt = "<color=#FF0000>{0}</color> [b]{{A}}[/b] [SP] damage"
    assert validate_tags_and_placeholders(src, good_tgt).ok is True
    assert visible_len("<color=#FF0000>Hi</color>[FF00AA]![-][EX]") == 7

    assert validate_tags_and_placeholders(src, "<color=#FF0000>{0}</color> [b]{A}[/b]").ok is False
    assert validate_tags_and_placeholders(src, "<color=#FF0000>{0} [b]{{A}}[/b]").ok is False
    assert validate_tags_and_placeholders(src, "<color=#FF0000>{0}</color> {{A}}[/b]").ok is False


def test_indexer_reads_txt_zip_bom_ignores_backups_and_rejects_links(tmp_path: Path) -> None:
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    tl_repo = tmp_path / "PriconneRe-TL"
    text_root = tl_repo / "src" / "BepInEx" / "Translation" / "en" / "Text"
    (text_root / "Character").mkdir(parents=True)
    (text_root / "mimi").mkdir(parents=True)

    # UTF-8 BOM file with unmanaged entries, directive, regex, and anomaly
    bom_content = (
        "\ufeff"
        "// header comment\n"
        "#set level 1\n"
        "\u30e6\u30cb\u30c3\u30c8A=Unit Alpha\n"
        "r:^regex$=ignored\n"
        "broken_no_equals\n"
    )
    (text_root / "Character" / "units.txt").write_bytes(bom_content.encode("utf-8"))

    # Managed Mimi file detected via header marker
    (text_root / "mimi" / "managed.txt").write_text(
        "// mimi:managed unit_100101\n\u30e6\u30cb\u30c3\u30c8B=Unit Beta\n",
        encoding="utf-8",
    )

    # Ignored files: resizer + bak2 + dotfile
    (text_root / "_01.resizer.txt").write_text("resize=1\n", encoding="utf-8")
    (text_root / "old.txt.bak2").write_text("stale=1\n", encoding="utf-8")
    (text_root / ".hidden.txt").write_text("hidden=1\n", encoding="utf-8")

    # Zip archive containing a valid .txt member and an ignored resizer member
    zip_path = text_root / "extra.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("nested/items.txt", "\u30a2\u30a4\u30c6\u30e01=Potion One\n")
        zf.writestr("nested/_02.resizer.txt", "skip=me\n")

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        summary = index_tl_root(conn, tl_repo)
        assert summary.files_indexed == 3
        assert summary.zip_members_indexed == 1
        assert summary.files_ignored == 3
        assert summary.keys_indexed == 3
        assert summary.managed_keys == 1
        assert summary.unmanaged_keys == 2
        assert summary.regex_lines == 1
        assert summary.directive_lines == 1
        anom_codes = {a["code"] for a in summary.anomalies}
        assert {"REGEX_DIRECTIVE", "MALFORMED_LINE"}.issubset(anom_codes)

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


def test_conservative_seeder_drafts_only_never_approves_and_skips_unsafe(tmp_path: Path) -> None:
    """ADR-0006: Seeder creates PRICONNERE_SEED in DRAFTED only; skips ambiguous/tag/codec."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)
    master = build_stage2_derived_db(tmp_path / "m1.db", item_count=3)

    tl_root = tmp_path / "tl"
    tl_root.mkdir()
    # 1. Clean exact match for item 1 name -> seeded as DRAFTED
    # 2. Conflicting duplicate for item 2 name -> skipped ambiguous
    # 3. Tag/placeholder mismatch for skill 1001001 description -> skipped tag mismatch
    # 4. Codec hazard (r:) for item 3 name -> skipped codec hazard
    (tl_root / "a.txt").write_text(
        "\u30a2\u30a4\u30c6\u30e01=Item One\n"
        "\u30a2\u30a4\u30c6\u30e02=Item Two A\n"
        "<color\\=#FF0000>{0}</color>\u30c0\u30e1\u30fc\u30b8=Missing Placeholder\n"
        "\u30a2\u30a4\u30c6\u30e03=r:^regex_val$\n",
        encoding="utf-8",
    )
    (tl_root / "b.txt").write_text(
        "\u30a2\u30a4\u30c6\u30e02=Item Two B\n",
        encoding="utf-8",
    )

    conn = open_state_db(state_db, require_latest_schema=True)
    try:
        ingest_master_snapshot(conn, master)
        index_tl_root(conn, tl_root)

        # Dry run evaluates counts without mutating DB
        dry = seed_from_external_keys(conn, dry_run=True)
        assert dry.seeded_drafted == 1
        assert dry.skipped_ambiguous == 1
        assert dry.skipped_tag_mismatch == 1
        assert dry.skipped_codec_hazard == 1
        assert conn.execute("SELECT COUNT(*) FROM revisions;").fetchone() == (0,)

        # Live seed writes DRAFTED revision, NEVER APPROVED
        live = seed_from_external_keys(conn, dry_run=False)
        assert live.seeded_drafted == 1
        assert live.skipped_ambiguous == 1
        assert live.skipped_tag_mismatch == 1
        assert live.skipped_codec_hazard == 1

        approved_cnt = conn.execute(
            "SELECT COUNT(*) FROM entry_work WHERE workflow_state = 'APPROVED';"
        ).fetchone()
        assert approved_cnt == (0,)

        item1_eid = compute_entry_id("item_data", "item_id=1", "item_name")
        row = conn.execute(
            "SELECT ew.workflow_state, r.origin, r.target_text "
            "FROM entry_work AS ew "
            "JOIN revisions AS r ON r.revision_id = ew.selected_revision_id "
            "WHERE ew.entry_id = ?;",
            (item1_eid,),
        ).fetchone()
        assert row == ("DRAFTED", "PRICONNERE_SEED", "Item One")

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
) -> None:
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


def test_global_collision_gate_classes_a_b_c_d(tmp_path: Path) -> None:
    """ADR-0008: Verify Class A (info), Class B (exact), Class C (4-form ws), Class D (ext)."""
    state_db = tmp_path / "state" / "mimi_state.sqlite3"
    init_state_db(state_db)

    # Build a synthetic Master DB where two entries share identical key_text, and another pair
    # differs only by internal/external whitespace.
    master = build_stage2_derived_db(tmp_path / "m_col.db", item_count=4)
    raw = sqlite3.connect(str(master))
    try:
        # Make item 1 & item 2 have identical key_text ("SharedKey") for Class A / Class B
        raw.execute("UPDATE item_data SET item_name = 'SharedKey' WHERE item_id IN (1, 2);")
        # Make item 3 & item 4 differ only by whitespace ("Space  Key" vs " Space Key ")
        raw.execute("UPDATE item_data SET item_name = 'Space  Key' WHERE item_id = 3;")
        raw.execute("UPDATE item_data SET item_name = ' Space Key ' WHERE item_id = 4;")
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

        # 1. Class A only (identical target across eid1 & eid2) -> CLEAN (no exception)
        _draft_entry(conn, r1.snapshot_id, eid1, "Same Translation")
        _draft_entry(conn, r1.snapshot_id, eid2, "Same Translation")
        rep_a = run_global_collision_gate(conn)
        assert rep_a.class_a_count == 1
        assert rep_a.blocking_count == 0
        assert rep_a.findings[0].collision_class == "A"
        assert rep_a.findings[0].severity == "INFO"

        # 2. Class B (conflicting targets on identical exact key eid1 vs eid2) -> BLOCK (Exit 5)
        sv2 = int(
            conn.execute(
                "SELECT source_version_id FROM snapshot_entries "
                "WHERE snapshot_id = ? AND entry_id = ?;",
                (r1.snapshot_id, eid2),
            ).fetchone()[0]
        )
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

        # Fix Class B back to identical before testing Class C
        rev2_same = create_revision(
            conn,
            entry_id=eid2,
            source_version_id=sv2,
            target_text="Same Translation",
            origin="HUMAN",
        )
        conn.execute(
            "UPDATE entry_work SET selected_revision_id = ? "
            "WHERE entry_id = ? AND source_version_id = ?;",
            (rev2_same, eid2, sv2),
        )

        # 3. Class C (4-form whitespace collision between "Space  Key" and " Space Key ")
        _draft_entry(conn, r1.snapshot_id, eid3, "Target Three")
        _draft_entry(conn, r1.snapshot_id, eid4, "Target Four")
        with pytest.raises(GlobalCollisionError) as exc_c:
            run_global_collision_gate(conn)
        assert exc_c.value.exit_code == ExitCode.GLOBAL_COLLISION_BLOCKED
        assert exc_c.value.detail["class_c_count"] == 1

        # Align eid4 target to clear Mimi-vs-Mimi Class C
        sv4 = int(
            conn.execute(
                "SELECT source_version_id FROM snapshot_entries "
                "WHERE snapshot_id = ? AND entry_id = ?;",
                (r1.snapshot_id, eid4),
            ).fetchone()[0]
        )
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

        # 4. Class D (unmanaged external exact match identical -> baseline_satisfied;
        #    unmanaged external whitespace-variant conflict -> single Class C cluster;
        #    unmanaged external exact conflict -> Class D)
        tl_dir = tmp_path / "tl_d"
        tl_dir.mkdir()
        (tl_dir / "ext.txt").write_text(
            "SharedKey=Same Translation\n"
            "Space Key=External Whitespace Conflict\n",
            encoding="utf-8",
        )
        index_tl_root(conn, tl_dir)
        with pytest.raises(GlobalCollisionError) as exc_c_ext:
            run_global_collision_gate(conn)
        assert exc_c_ext.value.detail["class_c_count"] == 1
        assert exc_c_ext.value.detail["baseline_satisfied_count"] == 1
        assert exc_c_ext.value.detail["class_a_count"] == 0
        c_item = exc_c_ext.value.detail["blocking_items"][0]
        assert set(c_item["detail"]["matched_forms"]) == {
            "trimmed",
            "ws_collapsed",
            "trimmed_ws_collapsed",
        }

        # Now replace with direct Class D exact-key conflict
        (tl_dir / "ext.txt").write_text("SharedKey=External Conflict Value\n", encoding="utf-8")
        index_tl_root(conn, tl_dir)
        with pytest.raises(GlobalCollisionError) as exc_d:
            run_global_collision_gate(conn)
        assert exc_d.value.exit_code == ExitCode.GLOBAL_COLLISION_BLOCKED
        assert exc_d.value.detail["class_d_count"] == 1

        # Persisted reports and items exist in State DB
        rep_cnt = conn.execute("SELECT COUNT(*) FROM collision_reports;").fetchone()
        item_cnt = conn.execute("SELECT COUNT(*) FROM collision_items;").fetchone()
        assert rep_cnt[0] >= 5
        assert item_cnt[0] >= 5
    finally:
        conn.close()
