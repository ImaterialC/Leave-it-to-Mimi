"""Shared pure-Python synthetic fixtures for Leave-it-to-Mimi test suites."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from mimi import cli as mimi_cli
from mimi import config as mimi_config
from mimi.config import BOSS_DESC_NEWLINE_PROTECTED_FIELDS, MimiConfig, load_config, repo_root


@pytest.fixture(autouse=True)
def _isolate_local_agent_jobs_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Prevent tests from inheriting machine-local settings from repo local_config.json."""
    monkeypatch.delenv("MIMI_AGENT_JOBS_DIR", raising=False)
    real_load = mimi_config.load_config
    real_repo = mimi_config.repo_root().resolve()
    local_file = real_repo / "local_config.json"
    default_file = real_repo / "config" / "default_config.json"
    cfg_tmp = tmp_path_factory.mktemp("isolated_cfg")
    merged_counter = [0]

    def _isolated_load_config(
        *,
        config_path: Path | None = None,
        project_root: Path | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> MimiConfig:
        eff_root = (project_root or real_repo).resolve()
        if eff_root == real_repo and local_file.is_file() and default_file.is_file():
            merged = json.loads(default_file.read_text(encoding="utf-8"))
            if config_path is not None and Path(config_path).is_file():
                merged = mimi_config._deep_merge(merged, json.loads(Path(config_path).read_text(encoding="utf-8")))
            newline_strip = merged.get("newline_strip", {})
            for side in ("lhs_fields", "rhs_fields"):
                if side in newline_strip:
                    newline_strip[side] = [
                        field for field in newline_strip[side]
                        if field not in BOSS_DESC_NEWLINE_PROTECTED_FIELDS
                    ]
            merged_counter[0] += 1
            clean_path = cfg_tmp / f"cfg_{merged_counter[0]}.json"
            clean_path.write_text(json.dumps(merged), encoding="utf-8")
            return real_load(config_path=clean_path, project_root=project_root, overrides=overrides)
        return real_load(config_path=config_path, project_root=project_root, overrides=overrides)

    monkeypatch.setattr(mimi_config, "load_config", _isolated_load_config)
    monkeypatch.setattr(mimi_cli, "load_config", _isolated_load_config)
    for mod_name, mod in list(sys.modules.items()):
        if mod is not None and (mod_name == __name__ or mod_name.startswith("tests.") or mod_name.startswith("test_")):
            if getattr(mod, "load_config", None) is real_load:
                monkeypatch.setattr(mod, "load_config", _isolated_load_config)


def create_synthetic_derived_db(
    db_path: Path,
    *,
    changed_comment: bool = False,
    omit_optional: bool = False,
    omit_required: bool = False,
    drop_item_2: bool = False,
) -> Path:
    """Create a synthetic master_cdb_derived.db using ASCII \\uXXXX escapes only."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE unit_data (
                unit_id INTEGER PRIMARY KEY,
                atk_type INTEGER,
                comment TEXT,
                guild_id INTEGER,
                kana TEXT,
                motion_type INTEGER,
                move_speed INTEGER,
                prefab_id INTEGER,
                prefab_id_battle INTEGER,
                rarity INTEGER,
                search_area_width INTEGER,
                unit_name TEXT
            );
            CREATE TABLE unit_profile (
                unit_id INTEGER PRIMARY KEY,
                age TEXT, birth_day TEXT, birth_month TEXT, blood_type TEXT,
                catch_copy TEXT, favorite TEXT, guild TEXT, height TEXT,
                race TEXT, self_text TEXT, unit_name TEXT, voice TEXT, weight TEXT
            );
            CREATE TABLE unit_comments (
                id INTEGER PRIMARY KEY,
                description TEXT,
                target_unit_id INTEGER,
                unit_id INTEGER,
                use_type INTEGER,
                voice_id INTEGER
            );
            CREATE TABLE room_unit_comments (
                unit_id INTEGER,
                trigger INTEGER,
                voice_id INTEGER,
                time INTEGER,
                description TEXT,
                face_id INTEGER,
                id INTEGER,
                PRIMARY KEY (unit_id, trigger, voice_id, time)
            );
            CREATE TABLE unit_skill_data (
                unit_id INTEGER PRIMARY KEY,
                union_burst INTEGER,
                union_burst_evolution INTEGER,
                main_skill_1 INTEGER,
                main_skill_2 INTEGER,
                main_skill_evolution_1 INTEGER,
                main_skill_revolution_1 INTEGER,
                ex_skill_1 INTEGER,
                ex_skill_evolution_1 INTEGER,
                sp_skill_1 INTEGER,
                sp_skill_2 INTEGER,
                sp_skill_evolution_1 INTEGER,
                sp_union_burst INTEGER
            );
            CREATE TABLE unit_skill_data_rf (
                id INTEGER PRIMARY KEY,
                min_lv INTEGER,
                max_lv INTEGER,
                skill_id INTEGER,
                rf_skill_id INTEGER
            );
            CREATE TABLE skill_data (
                skill_id INTEGER PRIMARY KEY,
                action_1 INTEGER,
                action_2 INTEGER,
                action_3 INTEGER,
                action_4 INTEGER,
                action_5 INTEGER,
                boss_ub_cool_time REAL,
                depend_action_1 INTEGER,
                depend_action_2 INTEGER,
                description TEXT,
                icon_type INTEGER,
                name TEXT,
                skill_area_width INTEGER,
                skill_cast_time REAL,
                skill_type INTEGER
            );
            """
        )
        if not omit_required:
            conn.executescript(
                """
                CREATE TABLE skill_action (
                    action_id INTEGER PRIMARY KEY,
                    action_detail_1 INTEGER, action_detail_2 INTEGER, action_detail_3 INTEGER,
                    action_type INTEGER,
                    action_value_1 REAL, action_value_2 REAL, action_value_3 REAL,
                    class_id INTEGER, description TEXT, level_up_disp TEXT,
                    target_area INTEGER, target_assignment INTEGER, target_count INTEGER,
                    target_number INTEGER, target_range INTEGER, target_type INTEGER
                );
                """
            )
        if not omit_optional:
            conn.executescript(
                """
                CREATE TABLE item_data (
                    item_id INTEGER PRIMARY KEY,
                    description TEXT,
                    item_name TEXT
                );
                CREATE TABLE equipment_data (
                    equipment_id INTEGER PRIMARY KEY,
                    description TEXT,
                    equipment_name TEXT
                );
                CREATE TABLE unique_equipment_data (
                    equipment_id INTEGER PRIMARY KEY,
                    description TEXT,
                    equipment_name TEXT
                );
                CREATE TABLE chara_story_status (
                    story_id INTEGER PRIMARY KEY,
                    chara_id_1 INTEGER,
                    unlock_story_name TEXT
                );
                CREATE TABLE story_detail (
                    story_id INTEGER PRIMARY KEY,
                    love_level INTEGER, pre_story_id INTEGER, requirement_id INTEGER,
                    story_group_id INTEGER, sub_title TEXT, title TEXT
                );
                CREATE TABLE still (
                    still_id INTEGER PRIMARY KEY,
                    my_page_flag INTEGER, story_id INTEGER, unit_id_1 INTEGER
                );
                """
            )

        # Units: Kyouka (103601) and Kyouka (Halloween) (110701)
        kyouka_jp = "\u30ad\u30e7\u30a6\u30ab"
        kyouka_hw_jp = "\u30ad\u30e7\u30a6\u30ab\uff08\u30cf\u30ed\u30a6\u30a3\u30f3\uff09"
        comment_103601 = (
            "\u5f8c\u885b\u306e\u9b54\u6cd5\u653b\u6483\u5f79\\n\u6539\u5b9a\u7248"
            if changed_comment
            else "\u5f8c\u885b\u306e\u9b54\u6cd5\u653b\u6483\u5f79\\n\u30c6\u30b9\u30c8"
        )
        conn.executemany(
            "INSERT INTO unit_data(unit_id, atk_type, comment, guild_id, kana, rarity, unit_name) VALUES (?,?,?,?,?,?,?)",
            [
                (103601, 2, comment_103601, 10, "\u304d\u3087\u3046\u304b", 3, kyouka_jp),
                (110701, 2, "\u30cf\u30ed\u30a6\u30a3\u30f3\u9b54\u6cd5", 10, "\u304d\u3087\u3046\u304b", 3, kyouka_hw_jp),
            ],
        )
        conn.execute(
            "INSERT INTO unit_profile(unit_id, age, guild, self_text, unit_name) VALUES (?,?,?,?,?)",
            (103601, "8", "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "\u512a\u7b49\u751f\\n\u3067\u3059", kyouka_jp),
        )
        # unit_comments with 01/31/61 suffix resolution
        conn.executemany(
            "INSERT INTO unit_comments(id, description, target_unit_id, unit_id, use_type, voice_id) VALUES (?,?,?,?,?,?)",
            [
                (1, "\u3078\u3093\u305f\u3044\u3075\u3057\u3093\u3057\u3083\\n\u3055\u3093\uff01", 0, 103601, 1, 1),
                (2, "\u30b9\u30ad\u30f3\u30bb\u30ea\u30d5\\n\u3067\u3059", 0, 103631, 1, 2),
                (3, "\u661f\uff16\u30bb\u30ea\u30d5", 0, 103661, 1, 3),
                (4, "\u30cf\u30ed\u30a6\u30a3\u30f3\u30bb\u30ea\u30d5", 0, 110701, 1, 4),
            ],
        )
        conn.execute(
            "INSERT INTO room_unit_comments(unit_id, trigger, voice_id, time, description, face_id, id) VALUES (?,?,?,?,?,?,?)",
            (103631, 1, 1, 0, "\u30eb\u30fc\u30e0\u30c6\u30b9\u30c8", 1, 10),
        )
        conn.execute(
            "INSERT INTO room_unit_comments(unit_id, trigger, voice_id, time, description, face_id, id) VALUES (?,?,?,?,?,?,?)",
            (103602, 2, 1, 0, "\u30eb\u30fc\u30e0\u30c02", 1, 11),
        )
        conn.execute(
            "INSERT INTO unique_equipment_data(equipment_id, description, equipment_name) VALUES (?,?,?)",
            (130360, "\u56fa\u6709\u88c5\u5099", "\u30c6\u30b9\u30c8\u88c5\u5099"),
        )
        # Skills + RF propagation
        conn.executemany(
            "INSERT INTO unit_skill_data(unit_id, union_burst, main_skill_1) VALUES (?,?,?)",
            [(103601, 1036001, 1036002), (110701, 1107001, 0)],
        )
        conn.execute(
            "INSERT INTO unit_skill_data_rf(id, min_lv, max_lv, skill_id, rf_skill_id) VALUES (?,?,?,?,?)",
            (1, 261, -1, 1036002, 1036099),
        )
        conn.executemany(
            "INSERT INTO skill_data(skill_id, action_1, description, name) VALUES (?,?,?,?)",
            [
                (1036001, 103600101, "\u9b54\u6cd5\u30c0\u30e1\u30fc\u30b8\u3092\u4e0e\u3048\u308b", "\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc"),
                (1036002, 0, "\u9b54\u653b\u30a2\u30c3\u30d7", "\u30a2\u30a4\u30b9\u30e9\u30f3\u30b9"),
                (1036099, 0, "\u5f37\u5316\u9b54\u653b\u30a2\u30c3\u30d7", "\u30a2\u30a4\u30b9\u30e9\u30f3\u30b9+"),
                (1107001, 0, "\u30cf\u30ed\u30a6\u30a3\u30f3\u653b\u6483", "\u30c8\u30ea\u30c3\u30af\u30dc\u30eb\u30c8"),
                (9990001, 0, "\u5171\u901a\u30b9\u30ad\u30eb", "\u5171\u901a\u6280"),
            ],
        )
        if not omit_required:
            conn.executemany(
                "INSERT INTO skill_action(action_id, description, level_up_disp) VALUES (?,?,?)",
                [
                    (103600101, "\u6575\u5358\u4f53\u306b{0}\u306e\u9b54\u6cd5\u30c0\u30e1\u30fc\u30b8", ""),
                    (999000101, "\u5473\u65b9\u5168\u4f53\u306e\u653b\u6483\u529b\u3092\u5c0f\u30a2\u30c3\u30d7", ""),
                ],
            )
        if not omit_optional:
            items = [(1, "\u56de\u5fa9\u30a2\u30a4\u30c6\u30e0", "\u30dd\u30fc\u30b7\u30e7\u30f3")]
            if not drop_item_2:
                items.append((2, "\u5f37\u5316\u77f3", "\u30de\u30ca\u30b9\u30c8\u30fc\u30f3"))
            conn.executemany("INSERT INTO item_data(item_id, description, item_name) VALUES (?,?,?)", items)
            conn.execute(
                "INSERT INTO chara_story_status(story_id, chara_id_1, unlock_story_name) VALUES (?,?,?)",
                (1036001, 1036, "\u7b2c\uff11\u8a71"),
            )
            conn.execute(
                "INSERT INTO story_detail(story_id, story_group_id, title, sub_title) VALUES (?,?,?,?)",
                (1036001, 1036, "\u30ad\u30e7\u30a6\u30ab \u7b2c1\u8a71", "\u30b5\u30d6\u30bf\u30a4\u30c8\u30eb"),
            )

        conn.commit()
    finally:
        conn.close()
    return db_path


def create_synthetic_priconne_tl(tl_root: Path) -> Path:
    """Create a synthetic PriconneRe-TL tree using a native v4 glossary directory."""
    cfg_dir = tl_root / "src" / "BepInEx" / "config"
    text_dir = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
    docs_gl = tl_root / "docs" / "glossary"
    ag_rules = tl_root / ".agent" / "rules"
    for d in (cfg_dir, text_dir, docs_gl, ag_rules):
        d.mkdir(parents=True, exist_ok=True)

    (cfg_dir / "AutoTranslatorConfig.ini").write_text(
        "[Behaviour]\nIgnoreWhitespaceInDialogue=True\nMaxCharactersPerTranslation=2000\n"
        "[Files]\nOutputFile=Translation\\{Lang}\\Text\\_AutoGeneratedTranslations.txt\n",
        encoding="utf-8",
    )
    from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4

    def _w(name: str, obj: object) -> None:
        (docs_gl / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

    _w(
        "characters.json",
        [
            {
                "id": 1001,
                "category": "character",
                "jp": "\u30ad\u30e7\u30a6\u30ab",
                "en": "Kyouka",
                "gender": "F",
                "pronoun": "she",
                "mode": "auto",
                "subtype": "short_name",
                "enforce": "error",
                "avoid": ["Kyoka"],
                "contexts": ["dialogue", "profile", "unit_name"],
                "voice": {"key": "kyouka", "tone": "Polite, slightly stiff honor student", "calls_yuuki": "Hentai Fushinsha-san", "tl_guidance": "Formal diction."},
            },
            {
                "id": 1002,
                "category": "character",
                "jp": "\u30ad\u30e3\u30eb",
                "en": "Kyaru",
                "gender": "F",
                "pronoun": "she",
                "mode": "auto",
                "subtype": "short_name",
                "enforce": "error",
                "avoid": ["Karyl"],
                "contexts": ["dialogue", "profile", "unit_name"],
            },
        ],
    )
    _w("nicknames.json", [{"id": 2001, "category": "nickname", "jp": "\u3055\u3093", "en": "-san", "mode": "prompt_only", "contexts": ["dialogue"]}])
    _w("guilds.json", [{"id": 3001, "category": "guild", "jp": "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb", "en": "Little Lyrical", "mode": "auto", "contexts": ["all"]}])
    _w("locations.json", [{"id": 4001, "category": "term", "subtype": "location", "jp": "\u30e9\u30f3\u30c9\u30bd\u30eb", "en": "Landsol", "mode": "auto", "contexts": ["all"]}])
    _w("terms.json", [{"id": 4002, "category": "term", "jp": "\u30dd\u30fc\u30b7\u30e7\u30f3", "en": "Potion", "mode": "prompt_only", "contexts": ["all"]}])
    _w("variants.json", [{"id": 5001, "category": "variant", "jp": "\u30cf\u30ed\u30a6\u30a3\u30f3", "en": "Halloween", "number": "singular"}])
    _w("units.json", {"references": {"103601": 1001}, "exceptions": {}})
    _w(
        "rules.json",
        {
            "meta": {
                "schema_version": 3,
                "profile": GLOSSARY_PROFILE_V4,
                "contract_revision": CONTRACT_REVISION_V4,
                "updated_at": "2026-12-23",
                "placeholder": {
                    "template": "[[G_{tag}_{id}]]",
                    "slotted_template": "[[G_{tag}_{id}:{slot}]]",
                    "tags": ["F", "M", "PL", "IT", "U"],
                    "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
                    "leak_regex": r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])",
                },
            },
            "guardrails": {
                "protected_contexts": ["skill"],
                "forbidden_rhs_patterns": [
                    {"id": "TL_NOTE_LEAK", "pattern": r"\bTL\s*Note\s*:", "reason": "No notes on RHS."}
                ],
            },
        },
    )
    _w(
        "honorifics.json",
        {
            "policy": "Preserve honorifics.",
            "suffix_lexeme_excludes": [],
            "standalone_or_kinship": [],
            "suffixes": [
                {"slot": slot, "jp": [jp], "en": "-" + slot}
                for slot, jp in [
                    ("san", "\u3055\u3093"), ("kun", "\u304f\u3093"),
                    ("chan", "\u3061\u3083\u3093"), ("sama", "\u3055\u307e"),
                    ("senpai", "\u305b\u3093\u3071\u3044"), ("sensei", "\u305b\u3093\u305b\u3044"),
                    ("dono", "\u6bbf"), ("han", "\u306f\u3093"),
                    ("tan", "\u305f\u3093"), ("cchi", "\u3063\u3061"),
                ]
            ],
        },
    )
    _w(
        "manifest.json",
        {
            "schema_version": SCHEMA_VERSION_V4,
            "files": {
                "characters": "characters.json",
                "nicknames": "nicknames.json",
                "guilds": "guilds.json",
                "locations": "locations.json",
                "terms": "terms.json",
                "variants": "variants.json",
                "units": "units.json",
                "rules": "rules.json",
                "honorifics": "honorifics.json",
            },
        },
    )
    (ag_rules / "01-xunity-syntax.md").write_text("# Rule 01\nUse %3D for =\n", encoding="utf-8")

    # Sample legacy files
    skills_dir = text_dir / "Skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / "LegacySkills.txt").write_text(
        "\u30b3\u30b9\u30e2\u30d6\u30eb\u30fc=Cosmo Blue\n"
        "\u672a\u767b\u9332\u30b9\u30ad\u30eb=Custom Legacy Skill\n"
        'r:"^\u30c0\u30e1\u30fc\u30b8(\\d+)$"=Deals $1 damage\n',
        encoding="utf-8",
    )
    (text_dir / "Common.txt").write_text(
        "\u30dd\u30fc\u30b7\u30e7\u30f3=Potion\n"
        "\u5473\u65b9\u5168\u4f53\u306e\u653b\u6483\u529b\u3092\u5c0f\u30a2\u30c3\u30d7=Slightly boosts all allies' ATK.\n"
        "\u3042\u3042\u3042\\n\u3044\u3044\u3044=Line A\n",
        encoding="utf-8",
    )
    # Ignored files that should never be indexed
    (text_dir / "_AutoGeneratedTranslations.txt").write_text("\u30c0\u30df\u30fc=Dummy\n", encoding="utf-8")
    (text_dir / "Common.txt.bak").write_text("\u30dd\u30fc\u30b7\u30e7\u30f3=OldPotion\n", encoding="utf-8")

    return tl_root


@pytest.fixture
def synthetic_env(tmp_path: Path) -> tuple[MimiConfig, Path, Path]:
    derived_db = create_synthetic_derived_db(tmp_path / "inputs" / "master_cdb_derived.db")
    tl_root = create_synthetic_priconne_tl(tmp_path / "PriconneRe-TL")
    root = repo_root()
    cfg = load_config(
        project_root=root,
        overrides={
            "derived_db_path": str(derived_db),
            "priconne_tl_root": str(tl_root),
            "glossary_dir": str(tl_root / "docs" / "glossary"),
            "glossary_v4": {"cache_dir": str(tmp_path / "data" / "glossary_v4")},
            "workspace_db_path": str(tmp_path / "data" / "mimi.db"),
            "archive_dir": str(tmp_path / "data" / "archive"),
            "workpack_dir": str(tmp_path / "workspace"),
            "staging_dir": str(tmp_path / "out" / "xuat"),
            "reports_dir": str(tmp_path / "reports"),
            "extraction_schema_path": str(root / "config" / "extraction_schema.json"),
        },
    )
    return cfg, derived_db, tl_root


@pytest.fixture
def v3_glossary_factory(tmp_path: Path):
    """Write a small, independent v3 glossary for each requested set of entries."""
    def write(entries: list[dict]) -> Path:
        payload = {
            "schema_version": 3,
            "meta": {
                "role": "Synthetic glossary",
                "updated_at": "2026-12-18",
                "policy": {"note": "synthetic only"},
                "id_ranges": {
                    "character": [1000, 1999],
                    "nickname_or_title": [2000, 2999],
                    "guild": [3000, 3999],
                    "term_or_location": [4000, 4999],
                    "variant": [5000, 5999],
                },
                "placeholder": {
                    "template": "[[G_{tag}_{id}]]",
                    "slotted_template": "[[G_{tag}_{id}:{slot}]]",
                    "tags": ["F", "M", "PL", "IT", "U"],
                    "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
                    "leak_regex": (
                        r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
                        r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
                    ),
                },
            },
            "entries": entries,
            "unit_overrides": {},
            "non_playable_units": {},
            "honorifics": {
                "policy": "Preserve honorifics.",
                "suffix_lexeme_excludes": [],
                "standalone_or_kinship": [],
                "suffixes": [
                    {"slot": slot, "jp": [jp], "en": "-" + slot}
                    for slot, jp in [
                        ("san", "\u3055\u3093"), ("kun", "\u304f\u3093"),
                        ("chan", "\u3061\u3083\u3093"), ("sama", "\u3055\u307e"),
                        ("senpai", "\u305b\u3093\u3071\u3044"), ("sensei", "\u305b\u3093\u305b\u3044"),
                        ("dono", "\u6bbf"), ("han", "\u306f\u3093"),
                        ("tan", "\u305f\u3093"), ("cchi", "\u3063\u3061"),
                    ]
                ],
            },
            "character_voices": [],
            "guardrails": {
                "protected_contexts": ["skill"],
                "forbidden_rhs_patterns": [
                    {"id": "TL_NOTE_LEAK", "pattern": r"\bTL\s*Note\s*:", "reason": "No notes on RHS."}
                ],
            },
        }
        path = tmp_path / "glossary_v3.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path
    return write
