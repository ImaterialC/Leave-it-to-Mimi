"""Slice 3 regression contracts: five-class literals, shadow chains, lexicon, codec/preflight."""

import hashlib
import json
import shutil
import subprocess
from contextlib import closing

import pytest

from mimi.config import NewlineStripConfig, load_lexicon, repo_root, strip_lhs_newlines
from mimi.db.store import WorkspaceStore
from mimi.workpack.deterministic_rules import match_literal
from mimi.workpack.materialize import (
    MIMI_DETERMINISTIC_LITERAL_ORIGIN,
    MaterializationContext,
    materialize_literals,
    materialize_v4_shadow_names,
    materialize_v4_unit_names,
    rejected_generated,
)
from mimi.workpack.splitter import _defer_derivatives
from mimi.xuat.codec import escape_xuat_field, parse_xuat_line, verify_dotnet_regex
from mimi.xuat.lookup_forms import compute_four_forms, effective_ksha, effective_lhs
from mimi.xuat.patterns import (
    PatternRule,
    compute_pattern_known_literal_shas,
    preflight_pattern_rules,
)

LEXICON_PATH = repo_root() / "config" / "mimi_lexicon.json"
LEXICON_DATA = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))
LEXICON = load_lexicon()
NAMES = {"アリス": "Alice", "ボブ": "Bob", "カリン": "Karin", "レイン": "Rain",
         "ノゾミ": "Nozomi", "ミサキ": "Misaki", "ヒヨリ": "Hiyori"}


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _entry(store, eid, table, field, jp, record_key=None, context=None, mode="literal"):
    store.conn.execute(
        """INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
        file_stem_hint,raw_jp,decoded_jp,source_sha256,first_snapshot_id,last_snapshot_id,
        export_mode,context_json) VALUES (?,?,?,?,?,?,?,?,?,?,1,1,?,?)""",
        (eid, table, record_key or eid, field, "Items", "", "Items", jp, jp, _sha(jp),
         mode, json.dumps(context or {})),
    )


def _translation(store, eid, jp, en, origin, status="REVIEWED", source_sha=None, ref=""):
    store.upsert_translation(
        entry_id=eid, source_sha256=source_sha or _sha(jp), en_text=en, status=status,
        origin=origin, origin_ref=ref, validation={}, now_iso="now",
    )


@pytest.fixture
def store(tmp_path):
    with closing(WorkspaceStore(tmp_path / "slice3.db")) as db:
        db.conn.execute(
            "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at) "
            "VALUES ('test','test','test','{}','now')"
        )
        db.conn.commit()
        yield db


@pytest.fixture
def snap_store(tmp_path):
    from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4

    with closing(WorkspaceStore(tmp_path / "slice3_snap.db")) as db:
        meta = {"glossary_v4": {
            "profile": GLOSSARY_PROFILE_V4,
            "tree_sha256": "a" * 64,
            "contract_revision": CONTRACT_REVISION_V4,
            "schema_version": SCHEMA_VERSION_V4,
        }}
        db.conn.execute(
            "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at) "
            "VALUES ('test','test','test',?,'now')",
            (json.dumps(meta),),
        )
        yield db


def _batch_item(eid, table, field, record_key, jp, links=None):
    return {
        "entry_id": eid, "source_table": table, "field_path": field,
        "record_key": record_key, "jp": jp,
        "_linked_entries": links if links is not None else [{"entry_id": eid}],
    }


def _fragment_setup(store):
    _entry(store, "base", "item_data", "item_name", "プリン")
    _entry(store, "derived", "item_data", "item_name", "プリン（欠片）")


# ---------------------------------------------------------------- lexicon --

def test_shipped_lexicon_loads_with_expected_digest_and_scope():
    assert LEXICON.error == ""
    assert LEXICON.digest == "5b714de221b4d04e3bc14ad7e6af221d51a7d78819de30bd2d6250da7c3c12e8"
    assert len(LEXICON_DATA["entries"]) == 29
    assert len(LEXICON.forms) == 96
    for entry in LEXICON_DATA["entries"]:
        expected = entry["v4_id"] if entry["id"] == "heading.union_burst" else entry["en"]
        for field_name in entry["contexts"]:
            assert LEXICON.lookup(field_name, entry["type"], entry["jp"]) == expected


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schema_version=2),
        lambda d: d["entries"].pop(),
        lambda d: d["entries"][0].update(contexts=["item_data.nope"]),
        lambda d: d["entries"][0].update(en="bad!!"),
        lambda d: d["entries"][1].update(jp=d["entries"][0]["jp"]),
        lambda d: d["entries"][0].update(aliases=[" "]),
    ],
    ids=["schema", "missing", "context", "english", "overlap", "alias"],
)
def test_malformed_lexicon_disables_atoms(tmp_path, mutate):
    data = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))
    mutate(data)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    lex = load_lexicon(path)
    assert lex.forms == {} and lex.error
    assert match_literal(
        "knight_mission_data.description",
        "アタッカーのマスタリー3ヵ所をレベル5以上にしよう", lexicon=lex,
    ) is None


def test_missing_lexicon_file_disables_atoms(tmp_path):
    lex = load_lexicon(tmp_path / "absent.json")
    assert lex.forms == {} and lex.error


def test_lexicon_duplicate_json_key_rejected(tmp_path):
    raw = LEXICON_PATH.read_text(encoding="utf-8")
    raw = raw.replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1)
    path = tmp_path / "dup.json"
    path.write_text(raw, encoding="utf-8")
    lex = load_lexicon(path)
    assert lex.forms == {} and lex.error


def test_lexicon_scoped_blocks_atoms_reserved_by_v4_terms():
    entries = [
        {"id": 1, "status": "active", "jp": "アタッカー", "en": "Striker", "aliases_jp": []},
    ]
    scoped = LEXICON.scoped(entries)
    assert scoped.lookup("item_data.item_name", "role", "アタッカー") is None
    assert scoped.lookup("knight_mission_data.description", "role", "アタッカー") is None
    assert scoped.lookup("item_data.item_name", "role", "ブレイカー") == "Breaker"


def test_lexicon_scoped_resolves_v4_reference_and_blocks_orphans():
    resolved = LEXICON.scoped([
        {"id": 4007, "status": "active", "jp": "ユニオンバースト", "en": "Union Burst", "aliases_jp": []},
    ])
    assert resolved.lookup("unit_enemy_data.comment", "heading", "ユニオンバースト") == "Union Burst"
    orphan = LEXICON.scoped([])
    assert orphan.lookup("unit_enemy_data.comment", "heading", "ユニオンバースト") is None
    wrong_id = LEXICON.scoped([
        {"id": 1, "status": "active", "jp": "ユニオンバースト", "en": "Nope", "aliases_jp": []},
    ])
    assert wrong_id.lookup("unit_enemy_data.comment", "heading", "ユニオンバースト") is None


def _near_miss(jp):
    return jp[:-1] + ("・" if jp[-1] != "・" else "x")


@pytest.mark.parametrize("entry", LEXICON_DATA["entries"], ids=lambda e: e["id"])
def test_lexicon_atom_positive_and_near_miss(entry):
    kind, jp = entry["type"], entry["jp"]
    bad = _near_miss(jp)
    if kind == "heading":
        expected = entry["v4_id"] if entry["id"] == "heading.union_burst" else entry["en"]
        assert LEXICON.lookup("unit_enemy_data.comment", "heading", jp) == expected
        assert LEXICON.lookup("unit_enemy_data.comment", "heading", bad) is None
        assert LEXICON.lookup("enemy_comment_override.comment", "heading", jp) == expected
        # Headings are scoped to boss comment fields only.
        assert LEXICON.lookup("item_data.item_name", "heading", jp) is None
    elif kind == "role":
        field = "knight_mission_data.description"
        jp_text = f"{jp}のマスタリー3ヵ所をレベル5以上にしよう"
        hit = match_literal(field, jp_text)
        assert hit is not None and hit.atom and hit.rule_class == 3 and hit.family == "mastery_mission"
        assert entry["en"] in hit.text
        assert match_literal(field, f"{bad}のマスタリー3ヵ所をレベル5以上にしよう") is None
        # Role atoms are scoped; unrelated fields do not resolve them.
        assert LEXICON.lookup("equipment_data.equipment_name", "role", jp) is None
    else:
        field = "item_data.item_name"
        jp_text = f"【アタッカー】{jp}マスタリーLv5"
        hit = match_literal(field, jp_text)
        assert hit is not None and hit.atom and hit.rule_class == 3 and hit.family == "mastery_item"
        assert entry["en"] in hit.text
        assert "Attacker" in hit.text
        assert match_literal(field, f"【アタッカー】{bad}マスタリーLv5") is None
        # Effect atoms are mastery-scoped only.
        assert LEXICON.lookup("knight_mission_data.description", "effect", jp) is None


# ------------------------------------------------------- five-class rules --

def test_class1_counts_and_dates_validate_bounds():
    hit = match_literal("stationary_mission_data.description", "クリアランクの☆を2個集めよう")
    assert hit is not None and hit.rule_class == 1
    assert hit.text == "Gather 2 clear rank stars"
    assert match_literal("stationary_mission_data.description", "クリアランクの☆を1個集めよう") is None
    hit = match_literal("story_detail.sub_title", "12月3日のストーリー")
    assert hit is not None and hit.text == "12/3 Story"
    assert match_literal("story_detail.sub_title", "13月1日のストーリー") is None
    assert match_literal("story_detail.sub_title", "2月30日のストーリー") is None
    hit = match_literal(
        "hatsune_stationary_mission_data.description",
        "討伐証交換の報酬ラインナップを1回リセットしよう",
    )
    assert hit is not None and hit.text == "Reset the Victory Medal reward lineup 1 time"
    hit = match_literal(
        "hatsune_stationary_mission_data.description",
        "討伐証交換の報酬ラインナップを2回リセットしよう",
    )
    assert hit is not None and hit.text == "Reset the Victory Medal reward lineup 2 times"


def test_shadow_effect_segmentation_and_resolution():
    field = "tdf_battle_effect.description"

    def render(jp, names=NAMES):
        hit = match_literal(field, jp)
        assert hit is not None and hit.family == "shadow_effect" and hit.rule_class == 4
        return hit.resolve(names, {})

    assert render("アリスのシャドウが追加される。") == "Add the Shadow of Alice."
    assert render("アリス、ボブのシャドウが追加される。") == "Add the Shadows of Alice and Bob."
    assert render("アリスのシャドウとボブのシャドウが追加される。") == (
        "Add the Shadows of Alice and Bob."
    )
    assert render("アリスのシャドウ、ボブのシャドウ、カリンのシャドウが追加される。") == (
        "Add the Shadows of Alice, Bob and Karin."
    )
    # Six subjects is the inclusive bound; seven must fail closed.
    six = "、".join(NAMES[k] and k for k in ("アリス", "ボブ", "カリン", "レイン", "ノゾミ", "ミサキ"))
    assert render(f"{six}のシャドウが追加される。") is not None
    seven = six + "、ヒヨリ"
    assert match_literal(field, f"{seven}のシャドウが追加される。") is None

    # 6-star promotion, including the internal 'な\nる' wrap and full-width digit.
    assert render("アリスのシャドウが★６にな\nる。") == "Raise the Shadow of Alice to 6★."
    assert render("アリスのシャドウが★6になる。") == "Raise the Shadow of Alice to 6★."
    # Dedicated equipment, numbered and unnumbered.
    assert render("アリスのシャドウに専用装備が追加される。") == (
        "Give Unique Equipment to the Shadow of Alice."
    )
    assert render("アリスのシャドウに専用装備２が追加される。") == (
        "Give Unique Equipment 2 to the Shadow of Alice."
    )
    # Multi-clause chains preserve the LF wrap and space separation.
    assert render("アリスのシャドウが追加される。\nボブのシャドウが★6になる。") == (
        "Add the Shadow of Alice.\nRaise the Shadow of Bob to 6★."
    )
    assert render("アリスのシャドウが追加される。ボブのシャドウが★6になる。") == (
        "Add the Shadow of Alice. Raise the Shadow of Bob to 6★."
    )
    # Chain defers resolution when names are not yet known.
    deferred = match_literal(field, "アリスのシャドウが追加される。")
    assert deferred.chain and deferred.resolve({}, {}) is None
    assert match_literal(field, "未知の影のシャドウが追加される。", names=NAMES) is None


def test_shadow_effect_adversarial_rejections():
    field = "tdf_battle_effect.description"
    bad = [
        "リン、、リノのシャドウが追加される。。",
        "リンとのシャドウが追加される。",
        "アリスのシャドウが追加される。。",
        "アリスのシャドウが追加され、ボブのシャドウが★6になる。",
        "アリスのシャドウが追加される。\r\nボブのシャドウが追加される。",
        "アリスのシャドウが追加される" + "あ" * 3000 + "。",
        "、アリスのシャドウが追加される。",
        "アリス、、のシャドウが追加される。",
        "アリスのシャドウが消える。",
        "",
    ]
    for jp in bad:
        assert match_literal(field, jp) is None, jp[:40]


def test_shadow_effect_ambiguous_segmentation_rejected():
    # 'と' inside a name forces the parser to prove uniqueness; an ambiguous
    # split ('AとB' vs 'A'+'B') must fail closed rather than guess.
    field = "tdf_battle_effect.description"
    names = {"AとB": "AB", "A": "A", "B": "B"}
    assert match_literal(field, "AとBのシャドウが追加される。", names=names) is None


# ------------------------------------------------ materialize / ownership --

def test_literal_v2_binding_intact_idempotent_and_tamper_rejected(store):
    _fragment_setup(store)
    _translation(store, "base", "プリン", "Pudding", "global_masterdb")
    store.conn.commit()

    result = materialize_literals(store, snapshot_id=1)
    assert result.materialized == 1
    row = store.conn.execute(
        "SELECT en_text,status,origin,origin_ref FROM translations WHERE entry_id='derived'"
    ).fetchone()
    assert row["en_text"] == "Pudding (Fragment)"
    assert row["origin"] == MIMI_DETERMINISTIC_LITERAL_ORIGIN
    assert row["origin_ref"].startswith("literal:v2:")

    ctx = MaterializationContext(store)
    assert "derived" not in rejected_generated(ctx)

    history = store.conn.execute("SELECT COUNT(*) c FROM translation_history").fetchone()["c"]
    second = materialize_literals(store, snapshot_id=1)
    assert second.materialized == 0 and second.already_current == 1
    assert store.conn.execute("SELECT COUNT(*) c FROM translation_history").fetchone()["c"] == history

    # A manual edit breaks the literal:v2 hash binding and must be withheld.
    store.conn.execute(
        "UPDATE translations SET en_text='Pudding (Fragment) EDITED' WHERE entry_id='derived'"
    )
    store.conn.commit()
    ctx2 = MaterializationContext(store)
    assert "derived" in rejected_generated(ctx2)


def test_literal_v1_legacy_ref_still_accepted_until_drift(store):
    _fragment_setup(store)
    _translation(store, "base", "プリン", "Pudding", "global_masterdb")
    _translation(
        store, "derived", "プリン（欠片）", "Pudding (Fragment)",
        MIMI_DETERMINISTIC_LITERAL_ORIGIN, ref="literal:v1",
    )
    store.conn.commit()
    ctx = MaterializationContext(store)
    assert "derived" not in rejected_generated(ctx)
    _translation(
        store, "derived", "プリン（欠片）", "Pudding (Fragment) EDITED",
        MIMI_DETERMINISTIC_LITERAL_ORIGIN, ref="literal:v1",
    )
    ctx2 = MaterializationContext(store)
    assert "derived" in rejected_generated(ctx2)


def test_failed_base_and_unit_rule_stay_in_batch(store):
    # Derivative-of-derivative: the base 'プリン（欠片）' is itself a literal
    # rule hit, so no direct base exists in the batch and nothing may defer.
    _entry(store, "frag", "item_data", "item_name", "プリン（欠片）")
    _entry(store, "frag2", "item_data", "item_name", "プリン（欠片）（欠片）")
    # Unit-sourced rules resolve through v4 names, never through dispatch deferral.
    _entry(store, "mem", "item_data", "item_name", "プリンのメモリーピース")
    store.conn.commit()
    ctx = MaterializationContext(store)
    batches = [{"packed_entries": [
        _batch_item("frag", "item_data", "item_name", "frag", "プリン（欠片）"),
        _batch_item("frag2", "item_data", "item_name", "frag2", "プリン（欠片）（欠片）"),
        _batch_item("mem", "item_data", "item_name", "mem", "プリンのメモリーピース"),
    ]}]
    rows = list(ctx.by_id.values())
    assert _defer_derivatives(batches, rows, owners=ctx) == 0
    assert {e["entry_id"] for e in batches[0]["packed_entries"]} == {"frag", "frag2", "mem"}


def _defer_ctx(store):
    store.conn.commit()
    return MaterializationContext(store)


def _defer_batch(*items):
    return {"packed_entries": [
        _batch_item(eid, table, field, eid, jp, links=links)
        for eid, table, field, jp, links in items
    ]}


def test_dispatch_defers_regardless_of_owner_order(store):
    _fragment_setup(store)
    ctx = _defer_ctx(store)
    rows = list(ctx.by_id.values())
    for order in (("base", "derived"), ("derived", "base")):
        jp = {"base": "プリン", "derived": "プリン（欠片）"}
        batches = [_defer_batch(*[
            (eid, "item_data", "item_name", jp[eid], None) for eid in order
        ])]
        assert _defer_derivatives(batches, rows, owners=ctx) == 1
        assert [e["entry_id"] for e in batches[0]["packed_entries"]] == ["base"]


def test_dispatch_filtered_batch_keeps_derivative(store):
    _fragment_setup(store)
    ctx = _defer_ctx(store)
    rows = list(ctx.by_id.values())
    batches = [_defer_batch(("derived", "item_data", "item_name", "プリン（欠片）", None))]
    assert _defer_derivatives(batches, rows, owners=ctx) == 0
    assert [e["entry_id"] for e in batches[0]["packed_entries"]] == ["derived"]


def test_dispatch_preserved_peer_blocks_deferral(store):
    _fragment_setup(store)
    _entry(store, "equip", "equipment_data", "equipment_name", "プリン（欠片）")
    _translation(store, "equip", "プリン（欠片）", "Custom Wording", "worker_test")
    ctx = _defer_ctx(store)
    rows = list(ctx.by_id.values())
    links = [{"entry_id": "derived"}, {"entry_id": "equip"}]
    batches = [_defer_batch(
        ("base", "item_data", "item_name", "プリン", None),
        ("derived", "item_data", "item_name", "プリン（欠片）", links),
    )]
    assert _defer_derivatives(batches, rows, owners=ctx) == 0
    assert {e["entry_id"] for e in batches[0]["packed_entries"]} == {"base", "derived"}


def test_dispatch_foreign_field_owner_blocks_deferral(store):
    _fragment_setup(store)
    _entry(store, "equip", "equipment_data", "equipment_name", "プリン（欠片）")
    ctx = _defer_ctx(store)
    rows = list(ctx.by_id.values())
    links = [{"entry_id": "derived"}, {"entry_id": "equip"}]
    batches = [_defer_batch(
        ("base", "item_data", "item_name", "プリン", None),
        ("derived", "item_data", "item_name", "プリン（欠片）", links),
    )]
    assert _defer_derivatives(batches, rows, owners=ctx) == 0


def test_dispatch_malformed_metadata_peer_blocks_deferral(store):
    _fragment_setup(store)
    _entry(store, "equip", "equipment_data", "equipment_name", "プリン（欠片）",
           context={"glossary_v4_name": "broken"})
    ctx = _defer_ctx(store)
    rows = list(ctx.by_id.values())
    links = [{"entry_id": "derived"}, {"entry_id": "equip"}]
    batches = [_defer_batch(
        ("base", "item_data", "item_name", "プリン", None),
        ("derived", "item_data", "item_name", "プリン（欠片）", links),
    )]
    assert _defer_derivatives(batches, rows, owners=ctx) == 0


def test_dispatch_expanded_alias_blocks_deferral(store):
    # A {0}-expanded skill variant shares the victim's delivered key; the
    # victim must stay on the ordinary worker path, never the deterministic one.
    _entry(store, "sk", "skill_data", "description", "タイトル 第{0}話")
    _entry(store, "base", "story_detail", "title", "タイトル")
    _entry(store, "victim", "story_detail", "title", "タイトル 第１話")
    ctx = _defer_ctx(store)
    assert ctx.by_id["victim"]["export_key"] in ctx.expanded
    batches = [_defer_batch(
        ("base", "story_detail", "title", "タイトル", None),
        ("victim", "story_detail", "title", "タイトル 第１話", None),
    )]
    assert _defer_derivatives(batches, list(ctx.by_id.values()), owners=ctx) == 0
    assert [e["entry_id"] for e in batches[0]["packed_entries"]] == ["base", "victim"]


def test_materialize_owner_conflict_with_preserved_peer(store):
    _fragment_setup(store)
    _entry(store, "equip", "equipment_data", "equipment_name", "プリン（欠片）")
    _translation(store, "base", "プリン", "Pudding", "global_masterdb")
    _translation(store, "derived", "プリン（欠片）", "Custom Wording", "worker_test")
    store.conn.commit()
    result = materialize_literals(store, snapshot_id=1)
    # The reviewed worker wording on the item sibling is preserved and the
    # equipment peer is withheld as an owner conflict rather than overwritten.
    rows = {r["entry_id"]: r for r in store.conn.execute(
        "SELECT e.entry_id,t.en_text,t.origin FROM entries e LEFT JOIN translations t USING(entry_id)"
    )}
    assert rows["derived"]["en_text"] == "Custom Wording"
    assert rows["equip"]["en_text"] is None
    assert result.reasons.get("owner_conflict", 0) >= 1


def test_v4_shadow_names_comments_and_emblems(store):
    _entry(store, "unit", "unit_data", "unit_name", "アリス",
           context={"glossary_v4_name": {
               "candidate_en": "Alice", "reserved_from_llm_workpack": True,
               "requires_manual_review": False}})
    _entry(store, "shadow", "unit_enemy_data", "unit_name", "アリスのシャドウ")
    _entry(store, "comment", "unit_enemy_data", "comment", "アリスの姿をした特殊な魔物")
    _entry(store, "emblem", "emblem_data", "emblem_name", "アリスの絆")
    _entry(store, "manual", "unit_data", "unit_name", "ボブ",
           context={"glossary_v4_name": {
               "candidate_en": "Bob", "reserved_from_llm_workpack": False,
               "requires_manual_review": True}})
    store.conn.commit()

    names = materialize_v4_unit_names(store, snapshot_id=1)
    assert names.deferred_manual_review_keys == 1
    rows = {r["entry_id"]: r["en_text"] for r in store.conn.execute(
        "SELECT entry_id,en_text FROM translations"
    )}
    assert rows.get("unit") == "Alice"
    assert "manual" not in rows

    shadows = materialize_v4_shadow_names(store, snapshot_id=1)
    assert shadows.materialized == 3
    rows = {r["entry_id"]: r["en_text"] for r in store.conn.execute(
        "SELECT entry_id,en_text FROM translations"
    )}
    assert rows["shadow"] == "Alice's Shadow"
    assert rows["comment"] == "A peculiar monster bearing a striking resemblance to Alice."
    assert rows["emblem"] == "Alice Fan"


# ------------------------------------------------- newline/codec parity ----

def _fake_row(table, field, jp):
    return {
        "decoded_jp": jp,
        "source_table": table,
        "field_path": field,
        "key_collapsed_sha": compute_four_forms(jp).trimmed_collapsed_sha,
    }


def test_effective_lhs_ksha_parity_and_codec_roundtrip():
    policy = NewlineStripConfig()
    stripped = _fake_row("unit_data", "comment", "あ\n\nい")
    protected = _fake_row("unit_enemy_data", "comment", "あ\n\nい")
    plain = _fake_row("item_data", "description", "あい")

    assert effective_lhs(stripped, policy) == "あい" == strip_lhs_newlines("あ\n\nい")
    assert effective_lhs(protected, policy) == "あ\n\nい"
    # Paragraph-collision injection: the stripped LHS of a boss-protected
    # field never collides, while a stripped field joins the plain key group.
    assert effective_ksha(stripped, policy) == effective_ksha(plain, policy)
    assert effective_ksha(protected, policy) != effective_ksha(plain, policy)

    off = NewlineStripConfig(enabled=False)
    assert effective_lhs(stripped, off) == "あ\n\nい"
    with pytest.raises(ValueError, match="newline-preservation"):
        NewlineStripConfig(lhs_fields=("unit_enemy_data.comment",))

    # Codec round-trips both the raw JP and the effective (stripped) LHS.
    en = "Line one\nLine two"
    for key in {stripped["decoded_jp"], effective_lhs(stripped, policy)}:
        line = f"{escape_xuat_field(key, is_key=True)}={escape_xuat_field(en, is_key=False)}"
        parsed = parse_xuat_line(line, 1)
        assert parsed.kind == "entry"
        assert parsed.decoded_key == key and parsed.decoded_value == en


# ------------------------------------------------------- .NET preflight ----

def _dyn(name, pattern, replacement, tables=("item_data",), fields=("item_data.name",), kind="r"):
    return PatternRule(name, kind, pattern, replacement, tables, fields)


def test_preflight_partial_match_and_competing_output_denied(snap_store):
    # Trailing newline: .NET/Python '$' matches before '\n', so the match ends
    # before len(jp) -> partial-match denial rather than silent coverage.
    _entry(snap_store, "near", "item_data", "name", "獲得経験値100\n")
    _entry(snap_store, "jpout", "item_data", "name", "獲得経験値200個")
    rule = _dyn("dyn", "^獲得経験値([0-9]{1,6})$", "Gained EXP $1")
    bad_output = _dyn("badout", "^獲得経験値([0-9]{1,6})個$", "報酬$1")
    known = compute_pattern_known_literal_shas(snap_store.conn)
    res = preflight_pattern_rules(
        conn=snap_store.conn, rules=[rule, bad_output], known_literal_shas=known,
    )
    # 'near' shares the prefix but fails the end anchor -> partial match denial.
    # 'badout' would leave residual JP in the replacement -> invalid output denial.
    assert res.covered_entry_ids == {}
    assert {name for name, _ in res.disabled_rules} == {"dyn", "badout"}


def test_preflight_overlap_and_unmanaged_corpus_denied(snap_store, monkeypatch):
    import mimi.xuat.patterns as patterns_mod

    monkeypatch.setattr(patterns_mod, "verify_dotnet_regex", lambda *a, **k: (True, ""))
    _entry(snap_store, "e", "item_data", "name", "獲得経験値100")
    snap_store.conn.execute(
        "INSERT INTO tl_corpus_files(rel_path,file_sha256,ownership,managed_category,"
        "line_count,key_count,regex_count,indexed_at) VALUES "
        "('Manual.txt','s','UNMANAGED','',1,1,0,'now')"
    )
    fid = snap_store.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    snap_store.conn.execute(
        "INSERT INTO tl_corpus_entries(file_id,line_no,raw_key,decoded_key,form_exact_sha,"
        "form_trim_sha,form_collapsed_sha,form_trim_collapsed_sha,en_value,scope_json,"
        "has_percent3d_hazard) VALUES (?,?,?,?,'a','b','c','d','V','{}',0)",
        (fid, 1, "獲得経験値999", "獲得経験値999"),
    )
    snap_store.conn.commit()
    r1 = _dyn("r1", "^獲得経験値([0-9]{1,6})$", "Gained EXP $1")
    r2 = _dyn("r2", "^獲得経験値([0-9]{1,6})$", "EXP $1")
    known = compute_pattern_known_literal_shas(snap_store.conn)
    res = preflight_pattern_rules(conn=snap_store.conn, rules=[r1], known_literal_shas=known)
    assert res.covered_entry_ids == {} and res.disabled_rules[0][1] == "unmanaged corpus collision"
    # Without the corpus row a lone rule admits; two rules claiming the same
    # literal keys are denied symmetrically as overlapping runtime rules.
    snap_store.conn.execute("DELETE FROM tl_corpus_entries")
    snap_store.conn.execute("DELETE FROM tl_corpus_files")
    snap_store.conn.commit()
    res = preflight_pattern_rules(conn=snap_store.conn, rules=[r1, r2], known_literal_shas=known)
    assert res.covered_entry_ids == {}
    assert {name for name, _ in res.disabled_rules} == {"r1", "r2"}
    assert all(reason == "overlapping runtime rule" for _, reason in res.disabled_rules)
    res = preflight_pattern_rules(conn=snap_store.conn, rules=[r1], known_literal_shas=known)
    assert res.covered_entry_ids == {"e": "r1"}


@pytest.mark.skipif(shutil.which("powershell") is None, reason="PowerShell unavailable")
def test_preflight_real_dotnet_probe_admits_dynamic_rule(snap_store):
    _entry(snap_store, "e", "item_data", "name", "獲得経験値100")
    rule = _dyn("dyn", "^獲得経験値([0-9]{1,6})$", "Gained EXP $1")
    known = compute_pattern_known_literal_shas(snap_store.conn)
    res = preflight_pattern_rules(conn=snap_store.conn, rules=[rule], known_literal_shas=known)
    assert res.covered_entry_ids == {"e": "dyn"}
    assert res.active_rules == [rule]


def test_dotnet_regex_probe_positive_near_miss_and_unavailable():
    pattern = r"^獲得経験値([0-9]{1,6})$"
    probe = ("獲得経験値100", "Gained EXP $1", "Gained EXP 100")
    if shutil.which("powershell") is not None:
        assert verify_dotnet_regex(pattern, use_powershell=True, probe=probe) == (True, "")
        # Near-miss: replacement drift and non-match inputs are rejected by the probe.
        ok, _ = verify_dotnet_regex(
            pattern, use_powershell=True,
            probe=("獲得経験値100", "Gained EXP $1", "WRONG"),
        )
        assert not ok
        ok, _ = verify_dotnet_regex(
            pattern, use_powershell=True,
            probe=("獲得経験値100個", "Gained EXP $1", "Gained EXP 100"),
        )
        assert not ok
        # Unanchored patterns fail the probe's long-input negative check.
        ok, _ = verify_dotnet_regex(
            r"獲得経験値([0-9]{1,6})", use_powershell=True, probe=probe,
        )
        assert not ok
    # Unavailable paths degrade to a refusal, never a silent pass.
    ok, err = verify_dotnet_regex(pattern, use_powershell=True)
    if shutil.which("powershell") is None:
        assert not ok and "unavailable" in err


def test_dotnet_regex_probe_timeout_and_oserror(monkeypatch):
    import mimi.xuat.codec as codec

    monkeypatch.setattr(codec.shutil, "which", lambda _name: "powershell")
    monkeypatch.setattr(
        codec.subprocess, "run",
        lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("powershell", 10)),
    )
    ok, err = codec.verify_dotnet_regex(r"^a([0-9]+)$", use_powershell=True,
                                       probe=("a1", "$1", "1"))
    assert not ok and "unavailable" in err

    def _oserror(*a, **k):
        raise OSError("spawn failed")

    monkeypatch.setattr(codec.subprocess, "run", _oserror)
    ok, err = codec.verify_dotnet_regex(r"^a([0-9]+)$", use_powershell=True,
                                       probe=("a1", "$1", "1"))
    assert not ok and "unavailable" in err
