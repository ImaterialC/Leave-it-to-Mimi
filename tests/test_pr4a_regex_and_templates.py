"""PR 4A regression contracts for curated rules and template exports."""

import hashlib
import json
import shutil
from contextlib import closing
from types import SimpleNamespace

import pytest

from mimi.config import load_config
from mimi.db.store import WorkspaceStore, compute_ordinary_mimi_delta
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.ops import auto_flow
from mimi.skill.state import bootstrap_from_managed_tree
from mimi.workpack.deterministic_rules import match_literal
from mimi.xuat.codec import parse_xuat_line, verify_dotnet_regex
from mimi.xuat.exporter import _assert_unique_section_headers, build_export_plans, export_translations
from mimi.xuat.patterns import (
    PatternRule,
    build_template_regex,
    compile_template_regex_pattern,
    compute_pattern_known_literal_shas,
    pattern_specificity_key,
    preflight_pattern_rules,
    template_regex_replacement_to_en,
)
from mimi.xuat.simulator import SimulatedState, diff_effective_maps


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def entry(store, eid, table, field, jp, mode="literal", ctx="{}"):
    store.conn.execute(
        """INSERT INTO entries(entry_id,source_table,record_key,field_path,category,folder_name,
        file_stem_hint,raw_jp,decoded_jp,source_sha256,first_snapshot_id,last_snapshot_id,
        export_mode,context_json) VALUES (?,?,?,?,?,?,?,?,?,?,1,1,?,?)""",
        (eid, table, eid, field, "Catalog", "", "Catalog", jp, jp, sha(jp), mode, ctx),
    )


@pytest.fixture
def store(tmp_path):
    with closing(WorkspaceStore(tmp_path / "test.db")) as db:
        meta = {
            "glossary_v4": {
                "profile": GLOSSARY_PROFILE_V4,
                "tree_sha256": "a" * 64,
                "contract_revision": CONTRACT_REVISION_V4,
                "schema_version": SCHEMA_VERSION_V4,
            }
        }
        db.conn.execute(
            "INSERT INTO snapshots(provider,db_path,db_sha256,provenance_json,created_at) "
            "VALUES ('test','test','test',?,'now')",
            (json.dumps(meta),),
        )
        yield db


def translate(store, eid, jp, en, origin="test", ref=""):
    store.upsert_translation(
        entry_id=eid,
        source_sha256=sha(jp),
        en_text=en,
        status="REVIEWED",
        origin=origin,
        origin_ref=ref,
        validation={},
        now_iso="now",
    )


def rule(name, pattern, tables, fields=(), **kwargs):
    return PatternRule(name, "r", pattern, "Value", tables, fields, **kwargs)


def test_preflight_scope_and_known_dictionary(store, monkeypatch):
    import mimi.xuat.patterns as patterns_mod

    # Keep the suite deterministic off-Windows; the real .NET probe is covered
    # separately in test_slice3_five_class_safety_and_lexicon.py.
    monkeypatch.setattr(patterns_mod, "verify_dotnet_regex", lambda *a, **k: (True, ""))
    entry(store, "a", "item_data", "name", "対象")
    entry(store, "b", "item_data", "description", "別文")
    entry(store, "c", "unit_enemy_data", "comment", "敵専用")
    entry(store, "d", "skill_data", "description", "敵軍Lv2", ctx='{"is_enemy_only_skill": true}')
    entry(store, "e", "item_data", "name", "獲得経験値100")
    entry(store, "f", "item_data", "description", "別文Lv9")
    entry(store, "r", "item_data", "name", "熟練度Lv7")
    translate(store, "a", "対象", "Target")
    translate(store, "b", "古い文", "Old")
    translate(store, "r", "熟練度Lv7", "Proficiency Lv.7", origin="worker_test")
    known = compute_pattern_known_literal_shas(store.conn)
    from mimi.xuat.lookup_forms import compute_four_forms

    assert compute_four_forms("対象").trimmed_collapsed_sha in known
    assert compute_four_forms("別文").trimmed_collapsed_sha not in known
    rules = [
        # Fixed/static regexes are denied under the Slice 3 dynamic-only policy.
        rule("target", "^対象$", ("item_data",), ("item_data.name",)),
        rule("forbidden", "^敵専用$", ("unit_enemy_data",)),
        rule("enemy_static", "^敵軍Lv2$", ("skill_data",)),
        rule("outside_static", "^別文Lv9$", ("item_data",), ("item_data.name",)),
        # Dynamic-shaped but unsafe: enemy-protected owner, out-of-scope field,
        # non-r kind, unscoped, and a reviewed/known literal key.
        PatternRule("enemy_dyn", "r", "^敵軍Lv([0-9]{1,3})$", "Enemy Lv $1",
                    ("skill_data",), ("skill_data.description",)),
        PatternRule("outside_dyn", "r", "^別文Lv([0-9]{1,3})$", "Else $1",
                    ("item_data",), ("item_data.name",)),
        PatternRule("sr_dyn", "sr", "^獲得経験値([0-9]{1,6})$", "SR $1",
                    ("item_data",), ("item_data.name",)),
        PatternRule("unscoped", "r", "^獲得経験値([0-9]{1,6})$", "U $1", (), ()),
        PatternRule("reviewed_dyn", "r", "^熟練度Lv([0-9]{1,3})$", "Prof Lv $1",
                    ("item_data",), ("item_data.name",)),
        # One genuinely dynamic anchored r: rule with a single bounded ASCII
        # numeric capture and one mapped replacement covering untranslated "e".
        PatternRule("dynamic", "r", "^獲得経験値([0-9]{1,6})$", "Gained EXP $1",
                    ("item_data",), ("item_data.name",)),
    ]
    result = preflight_pattern_rules(conn=store.conn, rules=rules, known_literal_shas=known)
    assert result.covered_entry_ids == {"e": "dynamic"}
    assert {name for name, _ in result.disabled_rules} == {
        "target", "forbidden", "enemy_static", "outside_static",
        "enemy_dyn", "outside_dyn", "sr_dyn", "unscoped", "reviewed_dyn",
    }
    assert [r.rule_id for r in result.active_rules] == ["dynamic"]
    assert (
        preflight_pattern_rules(store=store, rules=rules, known_literal_shas=known).covered_entry_ids
        == result.covered_entry_ids
    )
    delta = compute_ordinary_mimi_delta(store.conn, covered_entry_ids={"e": "dynamic"})
    assert delta["pattern_covered"] == 1 and delta["pending"] == 4
    assert compute_ordinary_mimi_delta(store.conn)["pending"] == 5


@pytest.mark.parametrize(
    ("jp", "en", "kind", "mode", "sample"),
    [
        ("{0}回", "{0} times", "r", "number", "12回"),
        ("贈り物{0}個", "Gift {0}", "sr", "auto", "贈り物12個"),
        ("期間{1}日", "Period {1}0", "r", "auto", "期間12日"),
        ("{0}と{0}", "{0} and {0}", "r", "text", "AとA"),
        ("[FFBB00,CE4F00]{0}[-]", "${0}", "r", "text", "[FFBB00,CE4F00]A[-]"),
        ("行\n{0}円", "Line\n${0}", "r", "number", "行\n12円"),
    ],
)
def test_template_round_trip(jp, en, kind, mode, sample):
    import re

    compiled = compile_template_regex_pattern(jp, capture_mode=mode)
    assert compiled is not None
    pattern, slots, _ = compiled
    line = build_template_regex(jp, en, kind=kind, capture_mode=mode)
    assert line is not None and re.fullmatch(pattern, sample)
    parsed = parse_xuat_line(line, 1)
    assert parsed.regex_kind == kind and parsed.decoded_key == pattern
    assert template_regex_replacement_to_en(parsed.decoded_value, slots) == en
    assert build_template_regex("{0}", "{0}", kind=kind) is None


def test_sections_specificity_and_enemy_refusal(store, monkeypatch):
    from mimi.xuat import ownership

    assert sorted(["^(.+?)$", "^prefix(.+?)suffix$"], key=pattern_specificity_key)[0] == "^prefix(.+?)suffix$"
    headers = ["// --- literal ---", "// --- template (template regex) ---", "// --- patterns ---"]
    _assert_unique_section_headers("Catalog.txt", headers)
    with pytest.raises(RuntimeError, match="Duplicate section header"):
        _assert_unique_section_headers("Catalog.txt", [*headers, headers[1]])
    entry(store, "a", "gift_message", "discription", "贈り物{0}個", "template_regex")
    translate(store, "a", "贈り物{0}個", "Gift {0}")
    monkeypatch.setattr(
        ownership,
        "_determine_key_destination",
        lambda *args, **kwargs: (ownership.ENEMIES_REL_PATH, "Enemies", None),
    )
    with pytest.raises(ValueError, match="template_regex is forbidden"):
        build_export_plans(store=store)


def test_schema_refresh_on_existing_workspace(tmp_path, monkeypatch):
    cfg = load_config(
        overrides={
            "workspace_db_path": str(tmp_path / "db"),
            "extraction_schema_path": str(tmp_path / "schema"),
            "derived_db_path": str(tmp_path / "derived"),
        }
    )
    cfg.workspace_db_path.touch()
    cfg.extraction_schema_path.write_text("new", encoding="utf-8")

    class ExtractionRequested(Exception):
        pass

    class ReadOnly:
        def __enter__(self):
            return SimpleNamespace(
                execute=lambda *args: SimpleNamespace(
                    fetchone=lambda: {
                        "db_sha256": "same",
                        "provenance_json": json.dumps(
                            {"extraction_schema_sha256": "old", "glossary_v4": {"tree_sha256": "tree"}}
                        ),
                    }
                )
            )

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        auto_flow,
        "_load_active_glossary",
        lambda cfg: SimpleNamespace(tree_sha256="tree", resolved_units=None),
    )
    monkeypatch.setattr(auto_flow, "scan_pending_apply_manifests", lambda **kwargs: [])
    monkeypatch.setattr(
        auto_flow, "sha256_file", lambda path: "same" if path == cfg.derived_db_path else "new"
    )
    monkeypatch.setattr(auto_flow, "load_kyouka_provenance", lambda path: ("v", {}))
    monkeypatch.setattr(auto_flow.manifest, "get_pointer", lambda cfg: {})
    monkeypatch.setattr(auto_flow, "open_workspace_readonly", lambda path: ReadOnly())

    def stop(**kwargs):
        raise ExtractionRequested

    monkeypatch.setattr(auto_flow, "extract_derived_db", stop)
    with pytest.raises(ExtractionRequested):
        auto_flow.auto_sync(cfg)


def test_template_bootstrap_and_effective_diff(store, tmp_path):
    cfg = load_config(
        overrides={
            "priconne_tl_root": str(tmp_path / "tl"),
            "workspace_db_path": str(tmp_path / "test.db"),
            "archive_dir": str(tmp_path / "archive"),
            "staging_dir": str(tmp_path / "stage"),
        }
    )
    glossary = ActiveGlossaryV4(tmp_path, tmp_path, "a" * 64, {}, "", {"schema_version": 3, "entries": []})
    for eid, jp, en, origin, ref in [
        (sha("a"), "贈り物{0}個", "Gift {0}", "global_masterdb", "global_master.db_20230330:ref"),
        (sha("b"), "箱{1}個", "Box {1}", "test", ""),
    ]:
        entry(store, eid, "gift_message", "discription", jp, "template_regex")
        store.conn.execute(
            "UPDATE entries SET placeholders_json = ? WHERE entry_id = ?",
            (json.dumps(["{0}" if eid == sha("a") else "{1}"]), eid),
        )
        translate(store, eid, jp, en, origin, ref)
    result = export_translations(
        store=store,
        tl_root=cfg.priconne_tl_root,
        tl_text_dir=cfg.tl_text_dir,
        staging_dir=cfg.staging_dir,
        archive_dir=cfg.archive_dir,
        stage=True,
    )
    assert result.entries_skipped_codec == 0
    shutil.copytree(cfg.staging_dir / "0_MasterDB", cfg.tl_text_dir / "0_MasterDB")
    store.conn.execute("DELETE FROM translations")
    store.conn.commit()
    counts = bootstrap_from_managed_tree(cfg=cfg, store=store, glossary=glossary, skill_state={"groups": {}})
    assert counts["ordinary_restored"] == 2
    restored = {
        r["entry_id"]: (r["en_text"], r["origin"]) for r in store.conn.execute("SELECT * FROM translations")
    }
    assert restored[sha("a")][0] == "Gift {0}" and restored[sha("b")][0] == "Box {1}"
    assert restored[sha("a")][1] != restored[sha("b")][1]
    before = SimulatedState(collapsed_map={"sha": ("Gift", "old", 1, "Gift 2")})
    after = SimulatedState(registered_regexes={"r:^Gift ([0-9]+)$": ("r", "Gift $1", "new", 1)})
    diff = diff_effective_maps(before, after)
    assert diff["covered_by_regex_keys"] == 1 and diff["removed_keys"] == 0


def test_plural_one_stays_literal():
    samples = [
        ("stationary_mission_data.description", "クリアランクの☆を{}個集めよう"),
        ("knight_mission_data.description", "ノードを{}個強化完了しよう"),
        ("stationary_mission_data.description", "{}キャラをRANK2にしよう"),
        ("stationary_mission_data.description", "{}キャラ獲得しよう"),
        ("dome_mission_data.description", "★を累計{}個獲得しよう"),
        ("stationary_mission_data.description", "{}人のプレイヤーと共闘をクリアしよう"),
    ]
    for field, sample in samples:
        assert match_literal(field, sample.format(1)) is None
        assert match_literal(field, sample.format(2)) is not None
        assert match_literal(field, sample.format(10)) is not None
    assert match_literal("item_data.item_name", "プリン（欠片）").base == "プリン"
    assert match_literal("equipment_data.equipment_name", "プリン（欠片）").base == "プリン"
    assert match_literal("unit_data.unit_name", "プリン（欠片）") is None


@pytest.mark.skipif(shutil.which("powershell") is None, reason="PowerShell unavailable")
def test_dotnet_regex_utf8_stdin():
    assert verify_dotnet_regex(r"お知らせ([0-9]+)個", use_powershell=True) == (True, "")
    ok, error = verify_dotnet_regex("(?P<name>a)", use_powershell=True)
    assert not ok and ".NET regex error" in error
