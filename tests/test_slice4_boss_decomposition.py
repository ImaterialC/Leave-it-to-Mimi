"""Slice 4 regression contracts: boss comment grammar, checked assembly, graph economics, export guards."""

import os
import subprocess
import sys

import pytest

from mimi.config import Lexicon, repo_root
from mimi.workpack.boss import (
    GRAMMAR,
    WHOLE_ONLY,
    Parent,
    align_reviewed,
    assemble,
    independent,
    parse_comment,
    validate_answer,
    verified_wording,
)
from mimi.workpack.boss_graph import plan_graph, preview, replay, whole_cost
from mimi.xuat.boss_desc import (
    _passes_parity_guard,
    boss_lengths,
    format_boss_description_checked,
    is_boss_description_entry,
    parse_boss_context,
)
from mimi.xuat.exporter import expand_enemy_skill_slot_placeholders
from mimi.xuat.patterns import _is_enemy_protected_entry

SRC = repo_root() / "src"
FIELD = "unit_enemy_data.comment"


def _lexicon():
    return Lexicon(
        digest="test",
        forms={
            (FIELD, "heading", "物理"): "Physical",
            (FIELD, "heading", "魔法"): "Magic",
            (FIELD, "heading", "特殊効果"): "Special Effects",
            (FIELD, "heading", "スキル１"): "Skill 1",
            (FIELD, "heading", "スキル２"): "Skill 2",
        },
    )


LEX = _lexicon()
AVATARS = {"テスト": "Test"}


def _parse(jp):
    return parse_comment(jp, FIELD, LEX, AVATARS)


DEFENSE_JP_LINE = (
    "バトル開始時、自身の物理防御力と魔法防御力を中アップさせる。"
    "この防御力アップ効果で上昇した防御力は、バトル中に受ける防御力ダウンスキルの影響を受けない。"
)
DEFENSE_JP = "・" + DEFENSE_JP_LINE + "\n"
DEFENSE_EN = (
    "At the start of battle, moderately boosts own Physical and Magic Defense. "
    "Defense gained from this boost is unaffected by Defense Down skills during battle."
)


# --- parse_comment ---------------------------------------------------------


def test_parse_comment_lossless_offsets_and_kinds():
    jp = "【魔法】ロア本文です。\n\n【特殊効果】\n・効果その一\n・効果その二\n"
    spans = _parse(jp)
    assert "".join(s.raw for s in spans) == jp
    assert [s.kind for s in spans] == ["role", "lore", "blank", "heading", "bullet", "bullet"]
    assert spans[0].fixed == "[Magic]"
    assert spans[3].fixed == "[Special Effects]"
    assert spans[3].heading == "特殊効果"
    pos = 0
    for s in spans:
        assert s.start == pos
        pos += len(s.raw)
    assert pos == len(jp)


def test_parse_comment_mode_prefix_and_continuation():
    jp = "【ＭＯＤＥ２】本文\n・一行目\n　続きの行\n"
    spans = _parse(jp)
    assert spans[0].kind == "mode" and spans[0].fixed == "[MODE 2]"
    assert spans[-1].kind == "bullet" and "続きの行" in spans[-1].raw


def test_parse_comment_shadow_and_lore_merge():
    jp = "テストの姿をした特殊な魔物\n追加の行\n・効果\n"
    spans = _parse(jp)
    assert spans[0].kind == "shadow" and "Test" in spans[0].fixed
    assert spans[1].kind == "lore" and "追加の行" in spans[1].raw


def test_parse_comment_rejects_non_lossless_or_empty_section():
    with pytest.raises(ValueError, match="no_lossless_bullets"):
        _parse("【魔法】本文だけ\n")
    with pytest.raises(ValueError, match="empty_section"):
        _parse("【魔法】本文\n【特殊効果】\n【スキル１】\n・効果\n")
    with pytest.raises(ValueError, match="empty_bullet"):
        _parse("【魔法】本文\n・\n")
    with pytest.raises(ValueError, match="line_break"):
        _parse("【魔法】本文\r\n・効果\n")
    with pytest.raises(ValueError, match="stray_prose"):
        _parse("【魔法】本文\n  stray\n・効果\n")
    with pytest.raises(ValueError, match="unknown_role"):
        parse_comment("【魔法】本文\n・効果\n", FIELD, Lexicon(digest="t", forms={}), AVATARS)
    with pytest.raises(ValueError, match="inline_mechanic"):
        _parse("【魔法】・効果\n")


# --- align_reviewed / verified_wording --------------------------------------


def _en_for(jp):
    lines = []
    for s in _parse(jp):
        if s.kind in ("role", "mode", "heading"):
            lines.append(s.fixed)
        elif s.kind == "bullet":
            lines.append("► body " + str(len(lines)))
    return "\n".join(lines)


def test_align_reviewed_pairs_and_errors():
    jp = "【魔法】本文\n【特殊効果】\n・甲\n・乙\n"
    spans = _parse(jp)
    en = _en_for(jp)
    pairs = align_reviewed(spans, en)
    assert len(pairs) == 2  # bullets only; headings are validated but not paired
    assert pairs[0][0] == ("特殊効果", "甲")

    with pytest.raises(ValueError, match="heading_order"):
        align_reviewed(spans, en.replace("[Special Effects]", "[Skill 1]"))
    with pytest.raises(ValueError, match="missing_mechanic"):
        align_reviewed(spans, "\n".join(en.split("\n")[:-1]))
    with pytest.raises(ValueError, match="extra_mechanic"):
        align_reviewed(spans, en + "\n► extra")
    with pytest.raises(ValueError, match="bullet_order"):
        align_reviewed(spans, en.replace("► body 2", "[NotAHeader]"))


def test_verified_wording_requires_exact_witness():
    key = ("特殊効果", "敵全体に物理ダメージ")
    assert verified_wording(key, "Deals physical damage to all enemies")
    assert not verified_wording(key, "Deals physical damage to all enemies.")
    assert not verified_wording(("", "敵全体に物理ダメージ"), "Deals physical damage to all enemies")
    assert not verified_wording(key, "Deals physical damage to all foes")


# --- validate_answer / assemble --------------------------------------------


def test_independent_detects_only_fresh_defense_bullets():
    spans = _parse("【魔法】本文\n" + DEFENSE_JP)
    bullet = [s for s in spans if s.kind == "bullet"][0]
    assert independent(bullet)
    other = _parse("【魔法】本文\n・敵全体に物理ダメージ\n")[2]
    assert not independent(other)


def test_validate_answer_rejects_malformed():
    spans = _parse("【魔法】本文\n" + DEFENSE_JP)
    span = [s for s in spans if s.kind == "bullet"][0]
    validate_answer(span, DEFENSE_EN)  # valid
    for bad in (
        DEFENSE_EN + "敵",                                   # CJK residue
        "[bracket] start",
        "- dash start",
        "r:regex",
        "sr:static",
        DEFENSE_EN.replace("moderately", "moderately {0}"),
        DEFENSE_EN.replace("moderately", "moderately [[x]]"),
        DEFENSE_EN + " @cmd",
        DEFENSE_EN + " $1",
        DEFENSE_EN.replace("moderately boosts", "boosts"),   # missing degree
        DEFENSE_EN.replace("Defense", "Enemy Defense"),      # enemy semantics
    ):
        with pytest.raises(ValueError, match="invalid_span|defense_semantics"):
            validate_answer(span, bad)


def test_validate_answer_plain_bullet_allows_translation():
    spans = _parse("【魔法】本文\n・敵全体に物理ダメージ\n")
    span = spans[2]
    validate_answer(span, "Deals physical damage to all enemies")
    with pytest.raises(ValueError):
        validate_answer(span, "Deals physical damage to all enemies and 2 more")


def _simple_parent():
    jp = "【魔法】ロアです。\n\n" + DEFENSE_JP
    return Parent("p0", jp, ("e1",), _parse(jp))


def _owners_for(parent):
    return {
        eid: {"decoded_jp": parent.jp, "source_sha256": "x", "placeholders_json": "[]", "tags_json": "[]"}
        for eid in parent.owners
    }


def test_assemble_roundtrip_and_guards():
    parent = _simple_parent()
    needed = {str(i) for i, s in enumerate(parent.spans) if s.fixed is None}
    assert needed == {"1", "3"}  # lore + defense bullet
    answers = {"1": "Lore text here.", "3": DEFENSE_EN}
    en, literal = assemble(parent, answers, _owners_for(parent))
    assert "[Magic]" in en and "►" in en and "moderately boosts" in en

    with pytest.raises(ValueError, match="span_ids"):
        assemble(parent, {}, _owners_for(parent))
    with pytest.raises(ValueError, match="invalid_span"):
        assemble(parent, {"1": "本文", "3": DEFENSE_EN}, _owners_for(parent))


# --- boss_graph -------------------------------------------------------------


def _graph_parent(pid, bullet_jp):
    jp = "【魔法】本文\n" + bullet_jp + "・敵全体に物理ダメージ\n"
    return Parent(pid, jp, (f"e-{pid}",), _parse(jp))


def test_plan_graph_shares_only_profitable_independent_spans():
    parents = [_graph_parent(f"p{i}", DEFENSE_JP) for i in range(3)]
    small = DEFENSE_JP_LINE.replace("中", "小")
    parents.append(_graph_parent("p9", "・" + small + "\n"))  # singleton, unshared
    active, requests, slots, refs, cost, fallback = plan_graph(parents)
    shared = [r for r in requests if r[0].startswith("s")]
    assert len(shared) == 1
    cid = shared[0][0]
    consumers = {pid for pid, links in refs.items() for v in links.values() if v == cid}
    assert len(consumers) >= 2
    whole = sum(whole_cost(p.pid, p.jp) for p in parents)
    assert cost <= whole


def test_plan_graph_drops_unprofitable_singleton():
    active, requests, slots, refs, cost, fallback = plan_graph(
        [_graph_parent("only", DEFENSE_JP)]
    )
    assert not [r for r in requests if r[0].startswith("s")]
    assert "only" in fallback or "only" in active


def test_replay_binding_duplicates_and_repair():
    parents = [_graph_parent("p0", DEFENSE_JP), _graph_parent("p1", DEFENSE_JP)]
    active, requests, slots, refs, cost, fallback = plan_graph(parents)
    binding = "b" * 64
    good = {"binding": binding, "answers": {"s0": DEFENSE_EN}}
    accepted, errors, missing = replay(active, slots, refs, binding, [good])
    assert accepted == {"s0": DEFENSE_EN}
    assert "s0" not in missing

    with pytest.raises(ValueError, match="stale boss binding"):
        replay(active, slots, refs, binding, [{"binding": "0" * 64, "answers": {"s0": "x"}}])
    with pytest.raises(ValueError, match="Unknown request"):
        replay(active, slots, refs, binding, [{"binding": binding, "answers": {"nope": "x"}}])
    with pytest.raises(ValueError, match="Duplicate accepted reply or retry exhausted"):
        replay(active, slots, refs, binding, [good, good])
    accepted2, errors2, _ = replay(active, slots, refs, binding, [
        {"binding": binding, "answers": {"s0": "敵"}}, good])
    assert accepted2 == {"s0": DEFENSE_EN} and not errors2


def test_preview_blocks_until_accepted_and_assembles():
    parents = [_graph_parent("p0", DEFENSE_JP), _graph_parent("p1", DEFENSE_JP)]
    active, requests, slots, refs, cost, fallback = plan_graph(parents)
    binding = "b" * 64
    by_id = {eid: {"decoded_jp": p.jp, "source_sha256": "x",
                   "placeholders_json": "[]", "tags_json": "[]"}
             for p in active.values() for eid in p.owners}
    accepted, _, _ = replay(active, slots, refs, binding, [])
    assert preview(active, slots, refs, accepted, by_id)["literals"] == {}

    env = {"binding": binding, "answers": {"s0": DEFENSE_EN}}
    for pid in active:
        env["answers"][pid] = {sid: "Plain translated line." for sid in slots[pid]}
    accepted, _, _ = replay(active, slots, refs, binding, [env])
    result = preview(active, slots, refs, accepted, by_id)
    assert set(result["literals"]) == set(active)
    assert all("r:" not in v["line"] and "sr:" not in v["line"] for v in result["literals"].values())


# --- boss_desc ----------------------------------------------------------------


def test_parse_boss_context_strict_boolean_and_duplicates():
    assert parse_boss_context('{"is_enemy_only_skill": true}') == {"is_enemy_only_skill": True}
    assert parse_boss_context('{"is_enemy_only_skill": 1}').get("is_enemy_only_skill") is not True
    assert parse_boss_context("not json") == {}
    assert parse_boss_context('{"a": 1, "a": 2}') == {}  # duplicate keys rejected -> {}


def test_enemy_only_skill_requires_json_true():
    base = {"source_table": "skill_data", "field_path": "description"}
    assert _is_enemy_protected_entry({**base, "context_json": '{"is_enemy_only_skill": true}'})
    assert not _is_enemy_protected_entry({**base, "context_json": '{"is_enemy_only_skill": 1}'})
    assert not _is_enemy_protected_entry({**base, "context_json": '{"is_enemy_only_skill": "true"}'})
    assert not _is_enemy_protected_entry({**base, "context_json": "garbage"})
    assert is_boss_description_entry({**base, "context_json": '{"is_enemy_only_skill": true}'})
    assert not is_boss_description_entry({**base, "context_json": '{"is_enemy_only_skill": 1}'})


def test_boss_lengths_utf16_boundaries_and_non_bmp():
    assert boss_lengths("a" * 1999, "x").jp_utf16 == 1999
    assert not boss_lengths("a" * 1999, "x").source_over_limit
    assert boss_lengths("a" * 2000, "x").jp_utf16 == 2000
    assert not boss_lengths("a" * 2000, "x").source_over_limit
    assert boss_lengths("a" * 2001, "x").source_over_limit
    # non-BMP counts as 2 UTF-16 units
    assert boss_lengths("\U00020000" * 1000, "x").jp_utf16 == 2000
    assert boss_lengths("\U00020000" * 1000 + "a", "x").jp_utf16 == 2001
    # EN length never triggers the JP source limit
    size = boss_lengths("short", "y" * 5000)
    assert size.en_utf16 == 5000 and not size.source_over_limit
    over = boss_lengths("a" * 2001, "x")
    assert not over.allows_queue()
    assert over.allows_queue(passthrough=True)
    assert not over.allows_queue(passthrough=True, spammer=True)
    assert boss_lengths("a" * 10, "x").allows_queue(passthrough=True, spammer=True)


def test_format_boss_description_idempotent_and_rejects_malformed():
    sample = "[Magic] Lore line.\n\n[Special Effects]\n► Effect one.\n► Effect two."
    once = format_boss_description_checked(sample)
    assert once is not None
    assert format_boss_description_checked(once) == once
    assert format_boss_description_checked("   ") is None
    assert format_boss_description_checked("") is None
    # translator-note line fails the parity guard
    assert format_boss_description_checked("[Magic] ok.\n// note") is None


def test_boss_323402_style_repeated_section_survives_formatting():
    # Both roles of the repeated section marker must survive as heading + inline reference.
    en = (
        "[Magic] A fading dream residual born of lingering attachment to a lost ideal.\n\n"
        "[Special Effects]\n"
        "► Negates percentage damage.\n"
        "► Greatly raises own Physical and Magic Defense (cannot be lowered).\n"
        "[Skill 1]\n"
        "► Deploys a Physical-nullifying barrier on all allies.\n"
        "► Deploys a Magic-nullifying barrier on all allies.\n"
        "[Skill 3]\n"
        "► When target's HP is 51% or higher: [Return of the Rose] on all allies except self.\n"
        "[Return of the Rose]\n"
        "► When target's HP reaches 0: consumes [Return of the Rose] to recover HP."
    )
    out = format_boss_description_checked(en)
    assert out is not None
    # heading role + two inline reference roles survive; no extra bullet synthesized
    assert "\n[Return of the Rose]\n" in out
    assert out.count("[Return of the Rose]") == 3
    assert out.count("►") == 6
    assert format_boss_description_checked(out) == out


def test_boss_323402_indented_bracket_continuation_and_mid_hyphen_parity():
    # Indented bracket continuation after a sentence-ending bullet joins the bullet,
    # while a column-zero bracket line remains a standalone section header.
    en = (
        "[Magic] Lore.\n\n"
        "[Skill 3]\n"
        "► Applies a special buff to all allies.\n"
        "　[Return of the Rose]\n"
        "[Return of the Rose]\n"
        "► Consumes [Return of the Rose] to recover HP."
    )
    out = format_boss_description_checked(en)
    assert out is not None
    assert "► Applies a special buff to all allies. [Return of the Rose]\n\n[Return of the Rose]\n►" in out
    assert format_boss_description_checked(out) == out
    # Parity guard must reject corrupting a mid-line prose hyphen into a bullet marker.
    assert _passes_parity_guard("Phase 1 - Enrage", "Phase 1 - Enrage")
    assert not _passes_parity_guard("Phase 1 - Enrage", "Phase 1 ► Enrage")
    assert _passes_parity_guard("Line one\n- continuation", "Line one - continuation")
    assert _passes_parity_guard("[Skill 1]\n- Deals damage", "[Skill 1]\n► Deals damage")


# --- exporter slot expansion -------------------------------------------------


def test_expand_enemy_skill_slots_strict_mapping():
    jp = "【スキル{0}】\n説明テキスト"
    en = "[Skill {0}]\nEffect text"
    pairs, warns = expand_enemy_skill_slot_placeholders(jp, en, ["main_skill_1", "sp_skill_2", "main_skill_9"])
    assert warns == [] and len(pairs) == 3
    assert all("{0}" not in k and "{0}" not in v for k, v in pairs)

    for slots in ([], ["main_skill_0"], ["main_skill_1", "bogus"], ["main_skill_1", 3]):
        pairs, warns = expand_enemy_skill_slot_placeholders(jp, en, slots)
        assert warns and pairs == [(jp, en)]

    for bad_en in ("[Skill 1]\nEffect text", "[Skill {0}]\nEffect {0} {1} text",
                   "[Skill {0}]\nEffect {0} {} text"):
        pairs, warns = expand_enemy_skill_slot_placeholders(jp, bad_en, ["main_skill_1"])
        assert warns and pairs == [(jp, bad_en)]

    pairs, warns = expand_enemy_skill_slot_placeholders("plain jp", "plain en", ["main_skill_1"])
    assert pairs == [("plain jp", "plain en")] and warns == []


# --- import-cycle / invariant regressions ------------------------------------


def test_xuat_modules_import_in_isolation():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    for mod in ("mimi.xuat.boss_desc", "mimi.xuat.patterns", "mimi.xuat.ownership",
                "mimi.workpack.boss", "mimi.workpack.boss_graph", "mimi.ops.boss_pilot"):
        proc = subprocess.run(
            [sys.executable, "-c", f"import {mod}"],
            cwd=repo_root(), env=env, capture_output=True, text=True,
        )
        assert proc.returncode == 0, f"{mod}: {proc.stderr[-400:]}"


def test_protocol_has_no_mimi_imports():
    text = (SRC / "mimi" / "ops" / "protocol.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("import ", "from ")):
            assert "mimi" not in stripped, stripped


def test_schema_version_and_grammar_constants():
    from mimi.db.store import SCHEMA_VERSION

    assert SCHEMA_VERSION == "2"
    assert GRAMMAR == "boss-comment-v1"
    assert len(WHOLE_ONLY) == 8
    assert "enemy_id=924331101" in WHOLE_ONLY
    assert "unit_id=324602" in WHOLE_ONLY
