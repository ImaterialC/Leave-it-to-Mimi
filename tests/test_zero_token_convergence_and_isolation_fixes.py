"""Regression tests for Rev 3 zero-token convergence, host script auto-fix, %3D parity, and isolation fixes."""

from __future__ import annotations

import json
from pathlib import Path

from mimi.config import NewlineStripConfig, ValidationConfig, load_config
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.text_utils import sha256_text
from mimi.glossary.assignment import Assignment
from mimi.glossary.catalog import rule_view
from mimi.glossary.placeholder import STRUCTURAL_PROTECTED_RE, GlossaryPlaceholderEngine
from mimi.glossary.staged import load_active_glossary, stage_and_activate_glossary
from mimi.ops import manifest, retry_isolated
from mimi.ops.isolation import record_isolation_case
from mimi.workpack.materialize import (
    V4_DETERMINISTIC_ORIGIN,
    MaterializationContext,
    materialize_v4_unit_names,
)
from mimi.workpack.validator import (
    auto_fix_v4_avoid_en,
    normalize_latin_middot_en,
    validate_translation,
)
from mimi.xuat.codec import escape_xuat_field
from mimi.xuat.lookup_forms import compute_four_forms
from test_glossary_v4_core import make_minimal_v4_glossary


def _make_v4_glossary(tmp_path: Path):
    gdir = make_minimal_v4_glossary(tmp_path)
    chars = json.loads((gdir / "characters.json").read_text(encoding="utf-8"))
    chars.extend(
        [
            {
                "id": 1013,
                "jp": "ネフィ＝ネラ",
                "aliases_jp": ["ネフィ=ネラ"],
                "en": "Nephi Nela",
                "gender": "F",
                "pronoun": "she",
                "category": "character",
                "subtype": "avatar_name",
                "mode": "auto",
                "enforce": "error",
                "contexts": ["all"],
                "avoid": ["Nephi-Nela", "Nephy Nela"],
            },
            {
                "id": 1302,
                "jp": "紫布菜",
                "en": "Sheffy",
                "gender": "F",
                "pronoun": "she",
                "category": "character",
                "subtype": "real_world_given_name",
                "mode": "prompt_only",
                "enforce": "advisory",
                "contexts": ["all"],
            },
        ]
    )
    (gdir / "characters.json").write_text(json.dumps(chars, ensure_ascii=False), encoding="utf-8")

    nicks = json.loads((gdir / "nicknames.json").read_text(encoding="utf-8"))
    nicks.append(
        {
            "id": 2067,
            "jp": "お兄ちゃん",
            "en": "Onii-chan",
            "category": "nickname",
            "subtype": "kinship",
            "mode": "prompt_only",
            "enforce": "warning",
            "contexts": ["all"],
            "avoid": ["Big Brother"],
        }
    )
    (gdir / "nicknames.json").write_text(json.dumps(nicks, ensure_ascii=False), encoding="utf-8")

    locs = json.loads((gdir / "locations.json").read_text(encoding="utf-8"))
    locs.append(
        {
            "id": 4004,
            "jp": "ジオ・ニヴルヘル",
            "en": "Gio Nivlhel",
            "category": "term",
            "subtype": "location",
            "mode": "prompt_only",
            "enforce": "warning",
            "contexts": ["all"],
            "avoid": ["Geo-Niflhel"],
        }
    )
    (gdir / "locations.json").write_text(json.dumps(locs, ensure_ascii=False), encoding="utf-8")

    cache_dir = tmp_path / "cache"
    stage_and_activate_glossary(gdir, cache_dir=cache_dir)
    return load_active_glossary(cache_dir=cache_dir, source_dir=gdir)


def _insert_snapshot(store: WorkspaceStore, now: str, count: int) -> int:
    cur = store.conn.execute(
        "INSERT INTO snapshots(provider, game_version, db_path, db_sha256, provenance_json, entry_count, created_at) "
        "VALUES ('kyouka_derived', '10071920', 'dummy.db', ?, '{}', ?, ?)",
        ("a" * 64, count, now),
    )
    store.conn.commit()
    return int(cur.lastrowid)


def test_structural_protected_re_allows_prose_equals_but_protects_tags(tmp_path: Path) -> None:
    glossary = _make_v4_glossary(tmp_path)
    assn = Assignment(glossary.active_dir, rule_view_data=glossary.rule_view_data)

    # Fullwidth ＝ translated to ASCII = (escaped to %3D) in adaptive mode must NOT hold.
    src_math = escape_xuat_field("502＋502＝？", is_key=True)
    assn.add("L_math", src_math, context="ui")
    res_math = assn.finish(
        "L_math",
        src_math,
        escape_xuat_field("502 + 502 = ?", is_key=False),
        newline_mode="adaptive",
    )
    assert res_math.status == "pass"

    # Markup tags containing %3D must STILL remain strictly protected.
    src_tag = escape_xuat_field("<color=#FF0000>警告</color>", is_key=True)
    assert STRUCTURAL_PROTECTED_RE.findall(src_tag) == ["<color%3D#FF0000>", "</color>"]
    assn.add("L_tag", src_tag, context="ui")
    bad_tag = assn.finish("L_tag", src_tag, "Warning", newline_mode="adaptive")
    assert bad_tag.status == "hold"
    assert bad_tag.hold_reason == "protected spans changed"

    # [size%3D20] and [url%3D...] tags stay protected.
    assert STRUCTURAL_PROTECTED_RE.findall("[size%3D20]Hi[/size]") == ["[size%3D20]", "[/size]"]
    assert STRUCTURAL_PROTECTED_RE.findall("[url%3Dhttps://x]Link[/url]") == [
        "[url%3Dhttps://x]",
        "[/url]",
    ]


def test_normalize_latin_middot_and_auto_fix_v4_avoid(tmp_path: Path) -> None:
    glossary = _make_v4_glossary(tmp_path)
    engine = GlossaryPlaceholderEngine(glossary.rule_view_data)

    # Latin-flanked middot normalizes cleanly; Japanese text keeps katakana middot untouched.
    fixed_mao, mfixes = normalize_latin_middot_en("Vocals / Pecorine (M・A・O)")
    assert fixed_mao == "Vocals / Pecorine (M·A·O)"
    assert mfixes == [{"kind": "latin_middot", "count": 2}]

    unchanged_jp, no_fixes = normalize_latin_middot_en("ジオ・ニヴルヘル")
    assert unchanged_jp == "ジオ・ニヴルヘル"
    assert no_fixes == []

    # Proven Gate 5 avoid spans auto-replace deterministically without touching protected tags.
    fixed_bro, bfixes = auto_fix_v4_avoid_en(
        "ミニゲーム「お兄ちゃん争奪！」",
        "Minigame [FF0000]Big Brother[-] Showdown!",
        engine=engine,
        context="ui",
    )
    assert fixed_bro == "Minigame [FF0000]Onii-chan[-] Showdown!"
    assert len(bfixes) == 1 and bfixes[0]["after"] == "Onii-chan"

    fixed_geo, gfixes = auto_fix_v4_avoid_en(
        "ジオ・ニヴルヘル",
        "Geo-Niflhel",
        engine=engine,
        context="ui",
    )
    assert fixed_geo == "Gio Nivlhel"
    assert len(gfixes) == 1 and gfixes[0]["after"] == "Gio Nivlhel"


def test_fix_name_alias_and_advisory_enforcement(tmp_path: Path) -> None:
    glossary = _make_v4_glossary(tmp_path)
    fixer = Assignment(glossary.active_dir, rule_view_data=rule_view(glossary.active_dir))

    # Alias ネフィ=ネラ with punctuation variant Nephi=Nela auto-fixes to Nephi Nela.
    res_nephi = fixer.fix_name("L1", "ネフィ=ネラ", "Nephi=Nela")
    assert res_nephi.value == "Nephi Nela"
    assert res_nephi.before == "Nephi=Nela"
    assert res_nephi.flag is None

    # enforce='advisory' real_world_given_name must NOT block as review-name-in-context.
    res_shifuna = fixer.fix_name("L2", "紫布菜", "Shifuna")
    assert res_shifuna.value == "Shifuna"
    assert res_shifuna.flag is None


def test_materialize_v4_unit_names_breaks_worker_sibling_deadlock_and_status_splits_draft(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "mimi.db"
    now = utc_now_iso()
    jp = "ヒヨリ（ニューイヤー）"
    sha = sha256_text(jp)
    ksha = compute_four_forms(jp).trimmed_collapsed_sha
    meta_ctx = json.dumps(
        {
            "glossary_v4_name": {
                "candidate_en": "Hiyori (New Year)",
                "reserved_from_llm_workpack": True,
                "requires_manual_review": False,
                "owner": 1100,
                "reason": "variant",
            }
        },
        ensure_ascii=False,
    )

    with WorkspaceStore(db_path) as store:
        snap_id = _insert_snapshot(store, now, 3)
        for eid, tbl, fld, cat, ctx_str in [
            ("e_unit", "unit_data", "unit_name", "Character", meta_ctx),
            ("e_event", "event_navi_comment", "character_name", "Events", "{}"),
            ("e_draft_other", "unit_enemy_data", "comment", "Enemies", "{}"),
        ]:
            raw = jp if eid != "e_draft_other" else "テスト魔物"
            s = sha if eid != "e_draft_other" else sha256_text(raw)
            ks = ksha if eid != "e_draft_other" else compute_four_forms(raw).trimmed_collapsed_sha
            store.conn.execute(
                """
                INSERT INTO entries (
                    entry_id, source_table, record_key, field_path, category,
                    folder_name, file_stem_hint, export_mode, owner_scope, primary_unit_id,
                    raw_jp, decoded_jp, source_sha256, placeholders_json, tags_json,
                    context_json, presence_status, first_snapshot_id, last_snapshot_id,
                    record_group_key, field_order, key_collapsed_sha
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eid, tbl, f"id={eid}", fld, cat, cat, cat, "literal", "SHARED", None,
                    raw, raw, s, "[]", "[]", ctx_str, "ACTIVE", snap_id, snap_id, eid, 10, ks,
                ),
            )
        # Non-canonical worker_github sibling that previously deadlocked unit_data.unit_name
        store.upsert_translation(
            entry_id="e_event",
            source_sha256=sha,
            en_text="Hiyori (New Year's)",
            status="DRAFT",
            origin="worker_github",
            origin_ref="pack1",
            validation={"ok": True},
            now_iso=now,
        )
        store.upsert_translation(
            entry_id="e_draft_other",
            source_sha256=sha256_text("テスト魔物"),
            en_text="Test monster.",
            status="DRAFT",
            origin="worker_agent",
            origin_ref="pack2",
            validation={"ok": True},
            now_iso=now,
        )
        store.conn.commit()

        # Verify status_summary exposes draft & exported_ready per category
        summary = store.get_status_summary()
        enemies_cat = next(c for c in summary["categories"] if c["category"] == "Enemies")
        assert enemies_cat["draft"] == 1
        assert enemies_cat["exported_ready"] == 0

        # Materialize v4 unit names must supersede worker_github drift and unlock unit_data
        ctx = MaterializationContext(store, newline_strip=NewlineStripConfig())
        res = materialize_v4_unit_names(store, snapshot_id=snap_id, ctx=ctx)
        assert res.materialized == 2
        rows = dict(
            store.conn.execute(
                "SELECT entry_id, en_text FROM translations WHERE entry_id IN ('e_unit','e_event')"
            ).fetchall()
        )
        assert rows == {"e_unit": "Hiyori (New Year)", "e_event": "Hiyori (New Year)"}
        origins = dict(
            store.conn.execute(
                "SELECT entry_id, origin FROM translations WHERE entry_id IN ('e_unit','e_event')"
            ).fetchall()
        )
        assert origins == {"e_unit": V4_DETERMINISTIC_ORIGIN, "e_event": V4_DETERMINISTIC_ORIGIN}


def test_stage0_isolation_recovery_and_workspace_agent_jobs_path(tmp_path: Path) -> None:
    glossary = _make_v4_glossary(tmp_path)
    cfg = load_config(
        project_root=tmp_path,
        overrides={
            "workspace_db_path": str(tmp_path / "data" / "mimi.db"),
            "workpack_dir": str(tmp_path / "workspace"),
            "ops": {"agent_jobs_dir": str(tmp_path / "workspace" / "agent_jobs")},
        },
    )
    # workspace/agent_jobs must pass manifest.agent_jobs_root overlap guards cleanly.
    jobs_root = manifest.agent_jobs_root(cfg)
    assert jobs_root == (tmp_path / "workspace" / "agent_jobs").resolve()

    now = utc_now_iso()
    jp_math = "502＋502＝？"
    sha_math = sha256_text(jp_math)
    ksha_math = compute_four_forms(jp_math).trimmed_collapsed_sha
    jp_mao = "歌 / ペコリーヌ（Ｍ・Ａ・Ｏ）"
    sha_mao = sha256_text(jp_mao)
    ksha_mao = compute_four_forms(jp_mao).trimmed_collapsed_sha

    with WorkspaceStore(cfg.workspace_db_path) as store:
        snap_id = _insert_snapshot(store, now, 2)
        for eid, tbl, fld, cat, raw, s, ks in [
            ("e_math", "taq_data", "detail_2", "Minigames_Quiz", jp_math, sha_math, ksha_math),
            ("e_mao", "music_content", "detail", "Music", jp_mao, sha_mao, ksha_mao),
        ]:
            store.conn.execute(
                """
                INSERT INTO entries (
                    entry_id, source_table, record_key, field_path, category,
                    folder_name, file_stem_hint, export_mode, owner_scope, primary_unit_id,
                    raw_jp, decoded_jp, source_sha256, placeholders_json, tags_json,
                    context_json, presence_status, first_snapshot_id, last_snapshot_id,
                    record_group_key, field_order, key_collapsed_sha
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eid, tbl, f"id={eid}", fld, cat, cat, cat, "literal", "SHARED", None,
                    raw, raw, s, "[]", "[]", "{}", "ACTIVE", snap_id, snap_id, eid, 10, ks,
                ),
            )
        store.upsert_translation(
            entry_id="e_mao",
            source_sha256=sha_mao,
            en_text="Vocals / Pecorine (M・A・O)",
            status="DRAFT",
            origin="worker_agent",
            origin_ref="p1",
            validation={"ok": False},
            now_iso=now,
        )
        store.conn.commit()
        with store.transaction() as conn:
            record_isolation_case(
                conn,
                dispatch_id="d1",
                workpack_id="w1",
                target_id="e_math",
                source_sha256=sha_math,
                effective_key_sha=ksha_math,
                submission_sha256="c" * 64,
                reason_code="ASSIGNMENT_HOLD",
                reason_detail="protected spans changed",
                prior_attempt="502 + 502 = ?",
                prior_attempt_sha256="d" * 64,
                truncated=False,
                state="OPEN",
            )
            record_isolation_case(
                conn,
                dispatch_id="d1",
                workpack_id="w1",
                target_id="e_mao",
                source_sha256=sha_mao,
                effective_key_sha=ksha_mao,
                submission_sha256="e" * 64,
                reason_code="JP_LEAK",
                reason_detail="Japanese kana/kanji characters remain in English translation",
                prior_attempt="Vocals / [[G_F_1028]] (M・A・O)",
                prior_attempt_sha256="f" * 64,
                truncated=False,
                state="OPEN",
            )

        rec = retry_isolated.recover_open_isolations_stage0(cfg, store=store, glossary=glossary)
        assert rec["stage0_recovered"] == 2
        assert rec["remaining_ordinary"] == 0

        res_rows = dict(
            store.conn.execute(
                "SELECT entry_id, en_text FROM translations WHERE status='REVIEWED'"
            ).fetchall()
        )
        assert res_rows["e_math"] == "502 + 502 = ?"
        assert res_rows["e_mao"] == "Vocals / Pecorine (M·A·O)"
        open_cnt = store.conn.execute(
            "SELECT COUNT(*) FROM isolation_ledger WHERE state='OPEN'"
        ).fetchone()[0]
        assert open_cnt == 0

        # Double-check recovered M·A·O passes full Gate 1-7 validation cleanly
        mao_entry = dict(
            store.conn.execute("SELECT * FROM entries WHERE entry_id='e_mao'").fetchone()
        )
        vres = validate_translation(
            entry=mao_entry,
            en_text=res_rows["e_mao"],
            glossary=glossary,
            val_config=ValidationConfig(),
            newline_strip=NewlineStripConfig(),
            store=store,
            expected_source_sha=sha_mao,
        )
        assert vres.ok and not vres.soft_flags
