"""Regression tests for Glossary v4 (2026-12-29) adaptation, token efficiency, and dashboard resilience."""

from __future__ import annotations

from mimi.config import load_lexicon
from mimi.glossary.auto_swap import AutoSwapIndex, compute_safe_swap_avoids
from mimi.ops import auto_flow, dashboard, protocol
from mimi.ops.manifest import _should_suppress_wire_term, project_glossary
from mimi.workpack.deterministic_rules import match_literal


def test_lexicon_scoped_keeps_exact_matching_v4_roles_and_blocks_conflicts() -> None:
    raw = load_lexicon()
    matching_entries = [
        {"id": 4234, "jp": "アタッカー", "en": "Attacker", "status": "active"},
        {"id": 4235, "jp": "ブレイカー", "en": "Breaker", "status": "active"},
        {"id": 4007, "jp": "ユニオンバースト", "en": "Union Burst", "status": "active"},
    ]
    scoped_ok = raw.scoped(matching_entries)
    assert scoped_ok.lookup("unit_role_mastery_slot_data.name", "role", "アタッカー") == "Attacker"
    assert scoped_ok.lookup("unit_role_mastery_slot_data.name", "role", "ブレイカー") == "Breaker"
    assert scoped_ok.lookup("unit_enemy_data.comment", "heading", "ユニオンバースト") == "Union Burst"

    conflicting_entries = [
        {"id": 4234, "jp": "アタッカー", "en": "Striker", "status": "active"},
        {"id": 4007, "jp": "ユニオンバースト", "en": "Union Burst", "status": "active"},
    ]
    scoped_conflict = raw.scoped(conflicting_entries)
    assert scoped_conflict.lookup("unit_role_mastery_slot_data.name", "role", "アタッカー") is None


def test_auto_swap_blocks_common_words_and_swaps_unambiguous_typos() -> None:
    entries = [
        {
            "id": 1221,
            "jp": "パック",
            "en": "Puck",
            "category": "character",
            "subtype": "npc_name",
            "enforce": "warning",
            "avoid": ["Pack"],
            "status": "active",
        },
        {
            "id": 1200,
            "jp": "ぺんぽこりん",
            "en": "Penpokorin",
            "category": "character",
            "subtype": "npc_name",
            "enforce": "warning",
            "avoid": ["Pempokorin"],
            "status": "active",
        },
        {
            "id": 1209,
            "jp": "ラストドラゴン",
            "en": "Last Dragon",
            "category": "character",
            "subtype": "npc_name",
            "enforce": "error",
            "avoid": ["Lust Dragon"],
            "status": "active",
        },
        {
            "id": 2108,
            "jp": "変貌大妃",
            "en": "Metamorph Regnant",
            "category": "nickname",
            "enforce": "error",
            "avoid": ["Metamorph Monarch"],
            "status": "active",
        },
        {
            "id": 4212,
            "jp": "機械人族",
            "en": "Mechanoid",
            "category": "term",
            "enforce": "warning",
            "avoid": ["Automaton"],
            "status": "active",
        },
    ]
    idx = AutoSwapIndex.from_entries(entries)
    assert compute_safe_swap_avoids(entries[0], idx) == []
    assert compute_safe_swap_avoids(entries[4], idx) == []
    assert [s["bad"] for s in compute_safe_swap_avoids(entries[1], idx)] == ["Pempokorin"]
    assert [s["bad"] for s in compute_safe_swap_avoids(entries[2], idx)] == ["Lust Dragon"]
    assert [s["bad"] for s in compute_safe_swap_avoids(entries[3], idx)] == ["Metamorph Monarch"]


def test_wire_projection_suppresses_short_real_world_and_generic_advisory_terms() -> None:
    prose = [{"ctx": "dialogue", "source_table": "unit_comments", "jp": "希望を与える。"}]
    profile = [{"ctx": "profile", "source_table": "actual_unit_background", "jp": "望"}]

    short_rw = {
        "mode": "prompt_only",
        "jp": "望",
        "en": "Nozomi",
        "category": "character",
        "subtype": "real_world_given_name",
        "enforce": "advisory",
    }
    generic_adv = {
        "mode": "prompt_only",
        "jp": "魔物",
        "en": "Monster",
        "category": "term",
        "subtype": "world",
        "enforce": "advisory",
    }
    warning_npc = {
        "mode": "prompt_only",
        "jp": "アンチビースト",
        "en": "Anti-Beast",
        "category": "character",
        "subtype": "npc_name",
        "enforce": "warning",
        "avoid": ["Antibeast"],
    }
    assert _should_suppress_wire_term(short_rw, prose) is True
    assert _should_suppress_wire_term(short_rw, profile) is False
    assert _should_suppress_wire_term(generic_adv, prose) is True
    assert _should_suppress_wire_term(warning_npc, prose) is False

    projected = project_glossary([{"jp": "ハッピーちゃん", "en": "Happy-chan", "notes": "Appears in: Event Foo"}])
    assert "notes" not in projected[0]


def test_deterministic_story_opening_and_ending() -> None:
    op = match_literal("seven_story_data.title", "VILLAINESS オープニング")
    ed = match_literal("event_story_detail.title", "テストイベント エンディング")
    assert op is not None and op.family == "story_opening" and op.base == "VILLAINESS"
    assert ed is not None and ed.family == "story_ending" and ed.base == "テストイベント"


def test_auto_dispatch_excludes_draft_and_dashboard_handles_timeout() -> None:
    assert "DRAFT" not in auto_flow.AUTO_ORDINARY_STATUSES
    assert protocol.WINDOW_MAX_GLOSSARY == 25
    assert protocol.RULE_REFRESH_INTERVAL == 8
    assert "taq_data" in protocol._JP_QUIZ_ALLOW_TABLES
    assert "asm_data" in protocol._JP_QUIZ_ALLOW_TABLES

    assert 'err.name==="TimeoutError"' in dashboard.HTML
    assert "Reconnect & Check" in dashboard.HTML
    assert "45000" in dashboard.HTML
    assert "coming in Slice 2B" not in dashboard.HTML


def test_align_glossary_skips_slash_alternatives_and_catchphrases(tmp_path) -> None:
    from types import SimpleNamespace

    from mimi.db.store import WorkspaceStore
    from mimi.workpack.materialize import align_glossary_v4_exact

    db_path = tmp_path / "mimi.db"
    with WorkspaceStore(db_path) as store:
        import json as _json

        cur = store.conn.execute(
            "INSERT INTO snapshots(provider, game_version, db_path, db_sha256, provenance_json, entry_count, created_at) "
            "VALUES ('kyouka', '1', 'fake.db', ?, ?, 2, '2026-12-30T00:00:00Z')",
            (
                "a" * 64,
                _json.dumps(
                    {
                        "glossary_profile": "v4-safe-external-1",
                        "glossary_v4": {
                            "profile": "v4-safe-external-1",
                            "tree_sha256": "b" * 64,
                            "resolved_units_sha256": "c" * 64,
                            "contract_revision": 3,
                            "schema_version": 4,
                        },
                    }
                ),
            ),
        )
        sid = int(cur.lastrowid)
        store.conn.execute(
            "INSERT INTO entries(entry_id, source_table, record_key, field_path, category, "
            "folder_name, file_stem_hint, export_mode, owner_scope, raw_jp, decoded_jp, "
            "source_sha256, first_snapshot_id, last_snapshot_id) VALUES "
            "('e1','emblem_data','emblem_id=1','emblem_name','Emblems','Emblems','Emblems',"
            "'literal','SHARED','やばいですね☆','やばいですね☆',?,?,?), "
            "('e2','emblem_data','emblem_id=2','emblem_name','Emblems','Emblems','Emblems',"
            "'literal','SHARED','変貌大妃','変貌大妃',?,?,?)",
            (
                "0" * 64, sid, sid,
                "1" * 64, sid, sid,
            ),
        )
        # Recompute real sha256_text so literal_error passes
        from mimi.extract.text_utils import sha256_text

        store.conn.execute("UPDATE entries SET source_sha256=? WHERE entry_id='e1'", (sha256_text("やばいですね☆"),))
        store.conn.execute("UPDATE entries SET source_sha256=? WHERE entry_id='e2'", (sha256_text("変貌大妃"),))
        fake_gl = SimpleNamespace(
            tree_sha256="b" * 64,
            rule_view_data={
                "entries": [
                    {"id": 2070, "jp": "やばいですね☆", "en": "Yabai desu ne☆ / That's crazy, isn't it☆", "category": "nickname", "subtype": "catchphrase", "status": "active"},
                    {"id": 2108, "jp": "変貌大妃", "en": "Metamorph Regnant", "category": "nickname", "status": "active"},
                ]
            },
        )
        res = align_glossary_v4_exact(store, glossary=fake_gl, dry_run=True)
        assert res["would_align"] == 1
        assert res["samples"][0]["jp"] == "変貌大妃"
        assert res["samples"][0]["after"] == "Metamorph Regnant"
