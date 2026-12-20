"""Focused invariant tests for M-SKILL-01 Slice 1A (provenance, F-01 guard, assembly, inventory, CLI)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from mimi.cli import main as cli_main
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.extract.readonly import open_readonly_sqlite, sha256_file
from mimi.skill.assembly import (
    SKILL_EFFECT_HEADER_JP,
    apply_skill_text_store_plate_rule,
    assemble_skill_popup,
    decode_skill_action_text,
    normalize_popup_lookup,
)
from mimi.skill.inventory import build_skill_inventory
from mimi.skill.provenance import (
    SkillProvenanceError,
    detect_extended_skill_columns,
    validate_skill_derived_db,
)
from mimi.skill.reconstruct import ConfirmedRefSpec, verify_reference_reconstructions


def _create_skill_db(
    db_path: Path,
    *,
    five_slot: bool = False,
    omit_rf: bool = False,
    omit_skill_data_cols: set[str] | None = None,
    reordered_action_cols: bool = False,
    units: list[tuple[int, str, str]] | None = None,
    profiles: list[int] | None = None,
    unit_skills: list[dict[str, Any]] | None = None,
    rf_rows: list[tuple[int, int, int, int, int]] | None = None,
    skills: list[dict[str, Any]] | None = None,
    actions: list[dict[str, Any]] | None = None,
    write_provenance: bool = True,
    provenance_overrides: dict[str, Any] | None = None,
    write_meta: bool = False,
    meta_overrides: dict[str, Any] | None = None,
) -> Path:
    """Create a minimal synthetic 20-slot/7-value (or 5-slot) derived SQLite DB with sidecars."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    max_act = 5 if five_slot else 20
    max_dep = 2 if five_slot else 20
    max_val = 3 if five_slot else 7
    omit = omit_skill_data_cols or set()

    if reordered_action_cols and not five_slot:
        action_col_order = [10, 2, 1, 3, 4, 5, 6, 7, 8, 9, *range(11, 21)]
    else:
        action_col_order = list(range(1, max_act + 1))

    sd_cols_sql = [
        "skill_id INTEGER PRIMARY KEY",
        "name TEXT DEFAULT ''",
        "description TEXT DEFAULT ''",
        "skill_type INTEGER DEFAULT 0",
        "skill_cast_time REAL DEFAULT 0.0",
        "skill_area_width INTEGER DEFAULT 0",
        *(f"action_{i} INTEGER DEFAULT 0" for i in action_col_order if f"action_{i}" not in omit),
        *(f"depend_action_{i} INTEGER DEFAULT 0" for i in range(1, max_dep + 1) if f"depend_action_{i}" not in omit),
    ]
    sa_cols_sql = [
        "action_id INTEGER PRIMARY KEY",
        "class_id INTEGER DEFAULT 1",
        "action_type INTEGER DEFAULT 1",
        "action_detail_1 INTEGER DEFAULT 0",
        "action_detail_2 INTEGER DEFAULT 0",
        "action_detail_3 INTEGER DEFAULT 0",
        *(f"action_value_{i} REAL DEFAULT 0.0" for i in range(1, max_val + 1)),
        "target_assignment INTEGER DEFAULT 0",
        "target_area INTEGER DEFAULT 0",
        "target_range INTEGER DEFAULT 0",
        "target_type INTEGER DEFAULT 0",
        "target_number INTEGER DEFAULT 0",
        "target_count INTEGER DEFAULT 0",
        "description TEXT DEFAULT ''",
        "level_up_disp TEXT DEFAULT ''",
    ]
    usd_cols = [
        "unit_id INTEGER PRIMARY KEY",
        "union_burst INTEGER DEFAULT 0",
        "union_burst_evolution INTEGER DEFAULT 0",
        "sp_union_burst INTEGER DEFAULT 0",
        *(f"main_skill_{i} INTEGER DEFAULT 0" for i in range(1, 5 if five_slot else 11)),
        "main_skill_evolution_1 INTEGER DEFAULT 0",
        *([] if five_slot else ["main_skill_evolution_2 INTEGER DEFAULT 0"]),
        "main_skill_revolution_1 INTEGER DEFAULT 0",
        "sp_skill_1 INTEGER DEFAULT 0",
        "sp_skill_2 INTEGER DEFAULT 0",
        *([] if five_slot else ["sp_skill_3 INTEGER DEFAULT 0"]),
        "sp_skill_evolution_1 INTEGER DEFAULT 0",
        *([] if five_slot else ["sp_skill_revolution_1 INTEGER DEFAULT 0"]),
        "ex_skill_1 INTEGER DEFAULT 0",
        "ex_skill_evolution_1 INTEGER DEFAULT 0",
    ]

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            f"""
            CREATE TABLE unit_data (
                unit_id INTEGER PRIMARY KEY,
                unit_name TEXT DEFAULT '',
                comment TEXT DEFAULT '',
                kana TEXT DEFAULT '',
                rarity INTEGER DEFAULT 3,
                guild_id INTEGER DEFAULT 0,
                atk_type INTEGER DEFAULT 1
            );
            CREATE TABLE unit_profile (
                unit_id INTEGER PRIMARY KEY,
                unit_name TEXT DEFAULT '',
                guild TEXT DEFAULT ''
            );
            CREATE TABLE unit_comments (
                id INTEGER PRIMARY KEY,
                unit_id INTEGER,
                description TEXT DEFAULT ''
            );
            CREATE TABLE room_unit_comments (
                unit_id INTEGER,
                trigger INTEGER,
                voice_id INTEGER,
                time INTEGER,
                description TEXT DEFAULT '',
                PRIMARY KEY (unit_id, trigger, voice_id, time)
            );
            CREATE TABLE unit_background (
                unit_id INTEGER PRIMARY KEY,
                unit_name TEXT DEFAULT '',
                bg_name TEXT DEFAULT ''
            );
            CREATE TABLE unit_skill_data ({", ".join(usd_cols)});
            CREATE TABLE skill_data ({", ".join(sd_cols_sql)});
            CREATE TABLE skill_action ({", ".join(sa_cols_sql)});
            """
        )
        if not omit_rf:
            conn.execute(
                """
                CREATE TABLE unit_skill_data_rf (
                    id INTEGER PRIMARY KEY,
                    skill_id INTEGER,
                    rf_skill_id INTEGER,
                    min_lv INTEGER,
                    max_lv INTEGER
                )
                """
            )

        for uid, uname, comment in units or []:
            conn.execute(
                "INSERT INTO unit_data(unit_id, unit_name, comment) VALUES (?, ?, ?)",
                (uid, uname, comment),
            )
        for uid in profiles or []:
            conn.execute("INSERT INTO unit_profile(unit_id) VALUES (?)", (uid,))
        for row in unit_skills or []:
            cols = list(row.keys())
            conn.execute(
                f"INSERT INTO unit_skill_data({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                [row[c] for c in cols],
            )
        if not omit_rf:
            for rf in rf_rows or []:
                conn.execute(
                    "INSERT INTO unit_skill_data_rf(id, skill_id, rf_skill_id, min_lv, max_lv) VALUES (?,?,?,?,?)",
                    rf,
                )
        for row in skills or []:
            cols = list(row.keys())
            conn.execute(
                f"INSERT INTO skill_data({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                [row[c] for c in cols],
            )
        for row in actions or []:
            cols = list(row.keys())
            conn.execute(
                f"INSERT INTO skill_action({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                [row[c] for c in cols],
            )
        conn.commit()
    finally:
        conn.close()

    actual_sha = sha256_file(db_path)
    prov_path = db_path.parent / "cdb_master_provenance.json"
    meta_path = Path(f"{db_path}.meta.json")
    if prov_path.exists():
        prov_path.unlink()
    if meta_path.exists():
        meta_path.unlink()

    if write_provenance:
        prov: dict[str, Any] = {
            "schema_version": 1,
            "adapter_schema_version": 2,
            "adapter_contract_sha256": "contract_sha_v1_0_124",
            "application_version": "1.0.124",
            "provider": "official_cdb",
            "derived_db_filename": db_path.name,
            "truth_version": "10071810",
            "source_cdb_sha256": "src_cdb_sha",
            "decoded_sqlite_sha256": "decoded_sha",
            "derived_db_sha256": actual_sha,
            "rsa_signature_status": "skipped_by_config",
            "aes_gcm_status": "authenticated",
            "decryption_outcome": "partial",
            "resolved_tables": {
                "skill_data": {
                    "twin_tables": ["phys_sd_a", "phys_sd_b"],
                    "unavailable_columns": [],
                    "unmapped_column_census": {
                        "phys_sd_a": {"all_zero": [], "other": ["legit_extra_col"]},
                        "phys_sd_b": {"all_zero": [], "other": ["legit_extra_col"]},
                    },
                },
                "skill_action": {
                    "twin_tables": ["phys_sa_a", "phys_sa_b"],
                    "unavailable_columns": [],
                    "unmapped_column_census": {
                        "phys_sa_a": {"all_zero": [], "other": ["legit_sa_extra"]},
                        "phys_sa_b": {"all_zero": [], "other": ["legit_sa_extra"]},
                    },
                },
                "unit_skill_data": {
                    "twin_tables": ["phys_usd_a", "phys_usd_b"],
                    "unavailable_columns": [],
                    "unmapped_column_census": {
                        "phys_usd_a": {"all_zero": [f"z{i}" for i in range(13)], "other": []},
                        "phys_usd_b": {"all_zero": [f"z{i}" for i in range(13)], "other": []},
                    },
                },
                # unit_skill_data_rf is optional in Kyouka (single twin, no census/unavailable keys)
                "unit_skill_data_rf": {
                    "twin_tables": ["phys_rf_a"],
                },
            },
        }
        if provenance_overrides:
            for k, v in provenance_overrides.items():
                if k == "resolved_tables" and isinstance(v, dict):
                    for tbl, tval in v.items():
                        prov["resolved_tables"][tbl] = tval
                else:
                    prov[k] = v
        prov_path.write_text(json.dumps(prov, ensure_ascii=False, indent=2), encoding="utf-8")

    if write_meta:
        meta: dict[str, Any] = {
            "version": "10071810",
            "sha256": actual_sha,
            "adapter_contract_sha256": "contract_sha_v1_0_124",
        }
        if meta_overrides:
            meta.update(meta_overrides)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return db_path


def test_provenance_healthy_direct_build_without_meta_passes(tmp_path: Path) -> None:
    """Healthy 20-slot DB without .meta.json, partial decryption, non-empty skill_data/skill_action 'other', and 1 RF twin passes."""
    db_path = _create_skill_db(tmp_path / "kyouka" / "master_cdb_derived.db", write_meta=False)
    with open_readonly_sqlite(db_path) as conn:
        prov = validate_skill_derived_db(conn, db_path)
    assert prov.decryption_outcome == "partial"
    assert prov.rsa_signature_status == "skipped_by_config"
    assert prov.aes_gcm_status == "authenticated"
    assert prov.meta_present is False
    assert prov.twin_counts["skill_data"] == 2
    assert prov.twin_counts["unit_skill_data_rf"] == 1
    assert prov.unmapped_other_counts["skill_data"]["phys_sd_a"] == 1


@pytest.mark.parametrize(
    ("case_kwargs", "expected_code"),
    [
        ({"five_slot": True}, "STALE_FIVE_SLOT_DB"),
        (
            {
                "omit_skill_data_cols": {"action_19"},
                "provenance_overrides": {
                    "resolved_tables": {
                        "skill_data": {
                            "twin_tables": ["a", "b"],
                            "unavailable_columns": ["action_19"],
                        }
                    }
                },
            },
            "SPARSE_ANCHOR_UNAVAILABLE",
        ),
        ({"omit_rf": True}, "MISSING_RF_TABLE_OR_COLUMNS"),
        ({"write_provenance": False}, "PROVENANCE_MISSING"),
        ({"provenance_overrides": {"derived_db_sha256": "0" * 64}}, "PROVENANCE_HASH_MISMATCH"),
        (
            {
                "provenance_overrides": {
                    "resolved_tables": {
                        "unit_skill_data": {
                            "twin_tables": ["a", "b"],
                            "unavailable_columns": [],
                            "unmapped_column_census": {
                                "a": {"all_zero": [f"z{i}" for i in range(12)], "other": ["new_slot_col"]}
                            },
                        }
                    }
                }
            },
            "UNMAPPED_UNIT_SKILL_DRIFT",
        ),
        (
            {
                "provenance_overrides": {
                    "resolved_tables": {
                        "skill_data": {"twin_tables": ["only_one"], "unavailable_columns": []}
                    }
                }
            },
            "PROVENANCE_TWIN_COUNT",
        ),
        ({"write_meta": True, "meta_overrides": {"version": "99999999"}}, "META_VERSION_MISMATCH"),
    ],
)
def test_provenance_error_taxonomy(
    tmp_path: Path,
    case_kwargs: dict[str, Any],
    expected_code: str,
) -> None:
    db_path = _create_skill_db(tmp_path / expected_code / "master_cdb_derived.db", **case_kwargs)
    with open_readonly_sqlite(db_path) as conn:
        with pytest.raises(SkillProvenanceError) as exc_info:
            validate_skill_derived_db(conn, db_path)
    assert exc_info.value.reason_code == expected_code


def test_ordinary_extract_succeeds_on_extended_20_slot_db(
    synthetic_env,
    tmp_path: Path,
) -> None:
    """F-01 guard removed: ordinary extract natively supports 20-slot/7-value derived DBs."""
    cfg, five_slot_db, tl_root = synthetic_env
    twenty_slot_db = tmp_path / "kyouka20" / "master_cdb_derived.db"
    twenty_slot_db.parent.mkdir(parents=True, exist_ok=True)
    twenty_slot_db.write_bytes(five_slot_db.read_bytes())

    # Add Kyouka >= v1.0.124 additive columns to the synthetic derived DB copy
    conn = sqlite3.connect(str(twenty_slot_db))
    try:
        for i in range(6, 21):
            conn.execute(f"ALTER TABLE skill_data ADD COLUMN action_{i} INTEGER DEFAULT 0")
        for i in range(3, 21):
            conn.execute(f"ALTER TABLE skill_data ADD COLUMN depend_action_{i} INTEGER DEFAULT 0")
        for i in range(4, 8):
            conn.execute(f"ALTER TABLE skill_action ADD COLUMN action_value_{i} REAL DEFAULT 0.0")
        for i in range(5, 11):
            conn.execute(f"ALTER TABLE unit_skill_data ADD COLUMN main_skill_{i} INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE unit_skill_data ADD COLUMN main_skill_evolution_2 INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE unit_skill_data ADD COLUMN sp_skill_3 INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE unit_skill_data ADD COLUMN sp_skill_revolution_1 INTEGER DEFAULT 0")
        conn.commit()
    finally:
        conn.close()

    with open_readonly_sqlite(twenty_slot_db) as ro_conn:
        detected = detect_extended_skill_columns(ro_conn)
        assert "skill_data" in detected and "skill_action" in detected and "unit_skill_data" in detected

    ws_db = tmp_path / "ext_ws" / "mimi.db"
    with WorkspaceStore(ws_db) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
        res = extract_derived_db(
            store=store,
            derived_db_path=twenty_slot_db,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
        )
    assert res.total_extracted > 0
    assert res.tables_processed > 0


def test_playable_gating_matches_comment_predicate_and_ignores_ref_master(tmp_path: Path) -> None:
    db_path = _create_skill_db(
        tmp_path / "kyouka" / "master_cdb_derived.db",
        units=[
            (100101, "ヒヨリ", ""),  # playable via unit_profile
            (109901, "コラボ娘", "コラボ限定キャラ"),  # playable via unit_skill_data + comment
            (407701, "召喚ダミー", ""),  # non-playable summon/dummy (must be excluded)
        ],
        profiles=[100101],
        unit_skills=[
            {"unit_id": 100101, "union_burst": 1001001},
            {"unit_id": 109901, "union_burst": 1099001},
            {"unit_id": 407701, "union_burst": 4077001},
        ],
        skills=[
            {"skill_id": 1001001, "name": "UB1", "action_1": 100100101},
            {"skill_id": 1099001, "name": "UB2", "action_1": 109900101},
            {"skill_id": 4077001, "name": "DummyUB", "action_1": 407700101},
        ],
        actions=[
            {"action_id": 100100101, "description": "敵単体に{0}の物理ダメージ"},
            {"action_id": 109900101, "description": "敵単体に{0}の魔法ダメージ"},
            {"action_id": 407700101, "description": "ダミー効果{0}"},
        ],
    )
    fake_ref = tmp_path / "old_ref" / "master.db"
    fake_ref.parent.mkdir(parents=True, exist_ok=True)
    fake_ref.write_bytes(b"unused")

    with open_readonly_sqlite(db_path) as conn:
        inv = build_skill_inventory(conn, db_path, ref_master_db_path=fake_ref)

    uids = {p["unit_id"] for p in inv.popups}
    assert uids == {100101, 109901}
    assert 407701 not in uids
    assert inv.provenance.ref_master_ignored is True
    assert any("ref_master_db_path" in w for w in inv.provenance.warnings)


def test_ordered_occurrences_reordered_columns_gaps_duplicates_depend_and_content_hash(tmp_path: Path) -> None:
    def _build_with_cast_and_val(cast_time: float, v4: float) -> dict[str, Any]:
        db_path = _create_skill_db(
            tmp_path / f"db_{cast_time}_{v4}" / "master_cdb_derived.db",
            reordered_action_cols=True,
            units=[(100101, "ヒヨリ", "説明")],
            profiles=[100101],
            unit_skills=[{"unit_id": 100101, "main_skill_1": 1001002}],
            skills=[
                {
                    "skill_id": 1001002,
                    "name": "テストスキル",
                    "skill_cast_time": cast_time,
                    "action_1": 100100201,
                    "action_2": 0,  # gap
                    "action_3": 100100201,  # duplicate action_id
                    "action_4": 0,  # depend-only slot
                    "depend_action_4": 100100201,
                    "action_10": 100100210,
                    "depend_action_10": 999999901,  # external depend_action with non-empty description
                }
            ],
            actions=[
                {
                    "action_id": 100100201,
                    "action_type": 10,
                    "action_value_4": v4,
                    "description": "味方の攻撃力を{0}アップ",
                    "level_up_disp": "攻撃力アップ+{0}",
                },
                {
                    "action_id": 100100210,
                    "action_type": 1,
                    "description": "敵に{0}ダメージ",
                    "level_up_disp": "ダメージ+{0}",
                },
                {
                    "action_id": 999999901,
                    "action_type": 1,
                    "description": "外部依存テキスト（非表示）",
                },
            ],
        )
        with open_readonly_sqlite(db_path) as conn:
            inv = build_skill_inventory(conn, db_path)
        return {"inv": inv, "popup": inv.popups[0]}

    r1 = _build_with_cast_and_val(1.05, 12.0)
    r2 = _build_with_cast_and_val(1.05, 18.0)
    p1 = r1["popup"]
    p2 = r2["popup"]
    inv1 = r1["inv"]

    # Numeric order strictly 1 -> 3 -> 10 (never action_10 before action_2/3)
    vis = [o for o in p1["occurrences"] if o["visibility"] == "VISIBLE"]
    assert [o["slot_index"] for o in vis] == [1, 3, 10]
    assert [o["action_id"] for o in vis] == [100100201, 100100201, 100100210]
    assert len({o["occurrence_id"] for o in vis}) == 3
    assert [c["capture_index"] for c in p1["captures"]] == [1, 2, 3]
    assert all(not c["is_backref"] for c in p1["captures"])

    # depend_action and level_up_disp stay completely out of lookup text
    assert "外部依存テキスト" not in p1["initial_lookup_template"]
    assert "攻撃力アップ+" not in p1["initial_lookup_template"]
    assert vis[0]["level_up_disp_raw"] == "攻撃力アップ+{0}"
    assert len(inv1.diagnostics["gap_action_slot_skills"]) == 1
    assert len(inv1.diagnostics["duplicate_action_slot_skills"]) == 1
    assert len(inv1.diagnostics["depend_only_slots"]) == 1
    assert len(inv1.diagnostics["external_depend_refs"]) == 1

    # Numeric DB balance patch (action_value_4: 12 -> 18) keeps popup_id stable and changes content_sha256
    assert p1["popup_id"] == p2["popup_id"]
    assert p1["content_sha256"] != p2["content_sha256"]


def test_rf_coalescing_and_cycle_protection(tmp_path: Path) -> None:
    db_path = _create_skill_db(
        tmp_path / "kyouka" / "master_cdb_derived.db",
        units=[(113701, "アカリ（エンジェル）", "説明")],
        profiles=[113701],
        unit_skills=[{"unit_id": 113701, "main_skill_1": 1137012, "main_skill_2": 1137090}],
        rf_rows=[
            # Two distinct level intervals resolving to the SAME rf_skill_id -> coalesced into rf_paths
            (1, 1137012, 1137212, 261, 300),
            (2, 1137012, 1137212, 301, -1),
            # RF cycle: 1137090 -> 1137091 -> 1137090
            (3, 1137090, 1137091, 261, -1),
            (4, 1137091, 1137090, 301, -1),
        ],
        skills=[
            {"skill_id": 1137012, "name": "S1", "action_1": 1001},
            {"skill_id": 1137212, "name": "S1 RF", "action_1": 1001},
            {"skill_id": 1137090, "name": "CycleA", "action_1": 1001},
            {"skill_id": 1137091, "name": "CycleB", "action_1": 1001},
        ],
        actions=[{"action_id": 1001, "description": "敵単体に{0}ダメージ"}],
    )
    with open_readonly_sqlite(db_path) as conn:
        inv = build_skill_inventory(conn, db_path)

    rf_popups = [p for p in inv.popups if p["skill_id"] == 1137212]
    assert len(rf_popups) == 1
    assert rf_popups[0]["is_rf"] is True
    assert len(rf_popups[0]["rf_paths"]) == 2
    intervals = sorted((ch[0]["min_lv"], ch[0]["max_lv"]) for ch in rf_popups[0]["rf_paths"])
    assert intervals == [(261, 300), (301, -1)]
    assert len(inv.diagnostics["rf_cycles"]) == 1
    assert inv.diagnostics["rf_cycles"][0]["to_skill_id"] == 1137090


def test_plate_rule_dual_lookup_cr_lf_and_unsupported_braces() -> None:
    # 1. Exact SkillTextStorePatch.Prefix behavior
    plates = apply_skill_text_store_plate_rule(
        [
            (0, "IgnoredTitle"),
            (0, SKILL_EFFECT_HEADER_JP),
            (1, "第一効果"),
            (1, "第二効果"),
            (1, "第三効果"),
        ]
    )
    assert len(plates) == 3
    assert plates[1] == {"plate_type": 0, "text": SKILL_EFFECT_HEADER_JP, "group_flag": 1}
    assert plates[2] == {"plate_type": 1, "text": "第一効果第二効果第三効果", "group_flag": 1}

    # 2. CR preservation, U+3000 strip, LF dual form
    raw_dec = decode_skill_action_text("行A\u3000\r\\n行B{0}")
    assert "\r\n" in raw_dec
    norm = normalize_popup_lookup(raw_dec)
    assert norm.initial_lookup_template == "行A\r\n行B{0}"
    assert norm.retry_lookup_template == "行A\r行B{0}"
    assert norm.has_lf_divergence is True
    assert norm.retry_excluded is False

    # 3. Retry-bail (※ and [) vs fullwidth 【】 + unsupported braces -> HELD
    for bad_text, expected_reason in [
        ("※注記\n効果{0}", "retry_excluded_with_embedded_lf"),
        ("物理[{0}]ダメージ\n追加", "retry_excluded_with_embedded_lf"),
        ("周囲に{0}と{1}ダメージ", "unsupported_nonzero_placeholder"),
        ("未対応{foo}プレースホルダ", "unsupported_brace_syntax"),
        ("閉じ括弧なし{0", "unsupported_brace_syntax"),
        ("余分な括弧}あり{0}", "unsupported_brace_syntax"),
    ]:
        occ = {
            "occurrence_id": "u1:s1:slot1",
            "slot_index": 1,
            "action_id": 1,
            "visibility": "VISIBLE",
            "decoded_description": bad_text,
        }
        res = assemble_skill_popup([occ])
        assert res["assembly_status"] == "HELD"
        assert expected_reason in res["hold_reasons"]

    fw_ok = normalize_popup_lookup("【特殊状態】効果{0}")
    assert fw_ok.retry_excluded is False


def test_capture_allocation_and_dual_form_collisions(tmp_path: Path) -> None:
    db_path = _create_skill_db(
        tmp_path / "kyouka" / "master_cdb_derived.db",
        units=[(113701, "アカリ", "説明"), (113801, "別キャラ", "説明")],
        profiles=[113701, 113801],
        unit_skills=[
            {"unit_id": 113701, "union_burst": 1137001, "main_skill_1": 1137002, "main_skill_2": 1137003},
            {"unit_id": 113801, "main_skill_1": 1138002},
        ],
        skills=[
            {"skill_id": 1137001, "name": "UB", "skill_cast_time": 0.0, "action_1": 1},
            {"skill_id": 1137003, "name": "S2", "skill_cast_time": 0.59, "action_1": 2},
            {"skill_id": 1137002, "name": "S1", "skill_cast_time": 0.59, "action_1": 3, "action_2": 4},
            {"skill_id": 1138002, "name": "RepeatSame", "skill_cast_time": 1.0, "action_1": 5},
        ],
        actions=[
            {"action_id": 1, "action_type": 1, "description": "敵単体に{0}の魔法ダメージ"},
            {"action_id": 2, "action_type": 1, "description": "敵単体に{0}の\\n魔法ダメージ"},
            {"action_id": 3, "action_type": 10, "description": "魔攻{0}アップ"},
            {"action_id": 4, "action_type": 10, "description": "魔クリ{0}アップ"},
            {"action_id": 5, "action_type": 1, "description": "同じ{0}と{0}ダメージ"},
        ],
    )
    with open_readonly_sqlite(db_path) as conn:
        inv = build_skill_inventory(conn, db_path)

    by_sid = {p["skill_id"]: p for p in inv.popups}
    # 1137001 & 1137003 differ in initial (embedded LF) but collide in retry!
    assert inv.collision_groups_by_form["initial"]["shared_group_count"] == 0
    assert inv.collision_groups_by_form["retry"]["shared_group_count"] == 1
    retry_col = by_sid[1137001]["collision_summary"]["retry"]
    assert retry_col["is_shared"] is True
    assert retry_col["cast_times_distinct"] == [0.0, 0.59]
    assert retry_col["action_params_identical"] is False

    # Cross-action {0} allocates distinct captures; same-action {0}..{0} uses backref
    caps_cross = by_sid[1137002]["captures"]
    assert [(c["capture_index"], c["is_backref"]) for c in caps_cross] == [(1, False), (2, False)]
    caps_same = by_sid[1138002]["captures"]
    assert [(c["capture_index"], c["is_backref"]) for c in caps_same] == [(1, False), (1, True)]


def test_reconstruct_shifted_line_and_akari_invariants(tmp_path: Path) -> None:
    db_path = _create_skill_db(
        tmp_path / "kyouka" / "master_cdb_derived.db",
        units=[(141101, "アーモンドアイ", "説明"), (113701, "アカリ（エンジェル）", "説明")],
        profiles=[141101, 113701],
        unit_skills=[
            {"unit_id": 141101, "main_skill_1": 1411002, "main_skill_2": 1411003},
            {
                "unit_id": 113701,
                "union_burst": 1137001,
                "main_skill_1": 1137002,
                "main_skill_2": 1137003,
                "main_skill_evolution_1": 1137012,
                "main_skill_evolution_2": 1137013,
            },
        ],
        rf_rows=[(1137012, 1137012, 1137212, 261, -1)],
        skills=[
            {"skill_id": 1411002, "name": "S1", "skill_cast_time": 1.05, "action_1": 141100201, "action_2": 141100208},
            {"skill_id": 1411003, "name": "S2", "skill_cast_time": 1.05, "action_1": 141100301, "action_2": 141100302},
            {"skill_id": 1137001, "name": "UB", "skill_cast_time": 0.0, "action_1": 113700101},
            {"skill_id": 1137002, "name": "S1", "skill_cast_time": 0.59, "action_1": 113700201, "action_2": 113700202, "action_3": 113700203},
            {"skill_id": 1137003, "name": "S2", "skill_cast_time": 0.59, "action_1": 113700301},
            {"skill_id": 1137012, "name": "S1+", "skill_cast_time": 0.59, "action_1": 113700201},
            {"skill_id": 1137212, "name": "S1+RF", "skill_cast_time": 0.59, "action_1": 113700201},
            {
                "skill_id": 1137013,
                "name": "S2+",
                "skill_cast_time": 0.59,
                "action_1": 113701301,
                "action_2": 113701302,
                "action_3": 113701303,
                "action_4": 113701304,
            },
        ],
        actions=[
            {"action_id": 141100201, "action_type": 1, "description": "敵単体に{0}の物理ダメージ", "level_up_disp": "物理ダメージ+{0}"},
            {"action_id": 141100208, "action_type": 16, "action_value_1": 100.0, "action_value_2": 0.0, "description": "自分のＴＰを{0}回復"},
            {"action_id": 141100301, "action_type": 35, "description": "自分のスタミナを99回復する"},
            {"action_id": 141100302, "action_type": 10, "description": "自分の物理・魔法防御力を{0}アップ", "level_up_disp": "防御+{0}"},
            {"action_id": 113700101, "action_type": 1, "description": "敵単体に{0}の魔法ダメージ", "level_up_disp": "魔法+{0}"},
            {"action_id": 113700201, "action_type": 10, "description": "自分の魔法攻撃力を{0}アップ", "level_up_disp": "魔攻+{0}"},
            {"action_id": 113700202, "action_type": 10, "description": "自分の魔法クリティカルを{0}アップ"},
            {"action_id": 113700203, "action_type": 10, "description": "自分の魔法攻撃クリティカル時のダメージを24％アップ"},
            {"action_id": 113700301, "action_type": 1, "description": "敵単体に{0}の魔法ダメージ", "level_up_disp": "魔法+{0}"},
            {"action_id": 113701301, "action_type": 10, "description": "自分の魔法攻撃力を{0}アップ", "level_up_disp": "魔攻+{0}"},
            {"action_id": 113701302, "action_type": 1, "description": "敵単体に{0}の魔法ダメージ", "level_up_disp": "魔法+{0}"},
            {"action_id": 113701303, "action_type": 1, "description": "敵単体に{0}の魔法ダメージ", "level_up_disp": "魔法+{0}"},
            {"action_id": 113701304, "action_type": 1, "description": "敵単体に{0}の魔法ダメージ", "level_up_disp": "魔法+{0}"},
        ],
    )

    tl_text = tmp_path / "tl_root" / "src" / "BepInEx" / "Translation" / "en" / "Text"
    char_file = tl_text / "Character" / "AlmondEye.txt"
    char_file.parent.mkdir(parents=True, exist_ok=True)
    # Deliberately shift line numbers by inserting extra comment lines before the rules
    char_file.write_text(
        "\n".join(
            [
                "// extra line 1",
                "// extra line 2",
                'r:"^敵単体に(\\d+)の物理ダメージ自分のＴＰを100回復$"=Cast time: 1.05s.\\n►Deals $1 P.DMG.\\n►Recovers 100 TP.',
                'r:"^自分のスタミナを(\\d+)回復する自分の物理・魔法防御力を(\\d+)アップ$"=Cast time: 1.05s.\\n►Recovers $1 Stamina.\\n►Boosts DEF by $2.',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    specs = (
        ConfirmedRefSpec(141101, "AlmondEye", "main_skill_1", 1411002, "Character/AlmondEye.txt", 18, r"^敵単体に(\d+)の物理ダメージ自分のＴＰを100回復$"),
        ConfirmedRefSpec(141101, "AlmondEye", "main_skill_2", 1411003, "Character/AlmondEye.txt", 23, r"^自分のスタミナを(\d+)回復する"),
    )
    with open_readonly_sqlite(db_path) as conn:
        inv = build_skill_inventory(conn, db_path)
    res = verify_reference_reconstructions(inv, tl_text, references=specs, include_akari_checks=True)

    assert res.ok is True
    assert res.passed_references == 2
    assert res.verification_engine == "python_re_reference_parity_only"
    assert res.reference_results[0]["observed_line_no"] == 3
    assert res.reference_results[0]["line_shifted"] is True
    assert len(res.reference_results[0]["const_folded_occurrences"]) == 1
    assert len(res.reference_results[1]["literal_captured_occurrences"]) == 1
    assert res.akari_ok is True


def test_cli_skill_write_free_on_mimi_db_and_out_dir_boundary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = _create_skill_db(
        tmp_path / "kyouka" / "master_cdb_derived.db",
        units=[(113701, "アカリ", "説明"), (113801, "別キャラ", "説明")],
        profiles=[113701, 113801],
        unit_skills=[
            {"unit_id": 113701, "union_burst": 1137001},
            {"unit_id": 113801, "union_burst": 1138001},
        ],
        skills=[
            {"skill_id": 1137001, "name": "UB1", "skill_cast_time": 0.0, "action_1": 1},
            {"skill_id": 1138001, "name": "UB2", "skill_cast_time": 0.5, "action_1": 2},
        ],
        actions=[
            {"action_id": 1, "description": "敵単体に{0}の魔法ダメージ"},
            {"action_id": 2, "description": "敵単体に{0}の魔法ダメージ"},
        ],
    )
    tl_root = tmp_path / "PriconneRe-TL"
    (tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text").mkdir(parents=True, exist_ok=True)
    ws_db = tmp_path / "ws_data" / "mimi.db"

    # 1. inventory writes private stamped manifest without creating mimi.db
    rc_inv = cli_main(
        [
            "--json",
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(ws_db),
            "skill",
            "inventory",
            "--unit",
            "113701",
        ]
    )
    inv_out = json.loads(capsys.readouterr().out)
    assert rc_inv == 0
    assert not ws_db.exists()
    manifest_file = Path(inv_out["manifest_path"])
    assert manifest_file.is_file()
    manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest_data["derived_db_sha256"] == sha256_file(db_path)
    assert manifest_data["truth_version"] == "10071810"

    # 2. preview --unit 113701 still shows corpus-wide collision with 113801
    rc_prev = cli_main(
        [
            "--json",
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(ws_db),
            "skill",
            "preview",
            "--unit",
            "113701",
        ]
    )
    prev_out = json.loads(capsys.readouterr().out)
    assert rc_prev == 0
    assert prev_out["popups"][0]["collision_summary"]["retry"]["group_size"] == 2
    assert not ws_db.exists()

    # 3. --out-dir inside PriconneRe-TL or source DB dir is refused with exit 3 and zero files written
    bad_tl_out = tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text" / "SkillLeak"
    rc_bad = cli_main(
        [
            "--json",
            "--derived-db",
            str(db_path),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(ws_db),
            "skill",
            "inventory",
            "--out-dir",
            str(bad_tl_out),
        ]
    )
    bad_out = json.loads(capsys.readouterr().out)
    assert rc_bad == 3
    assert bad_out["error"] == "DATABASE_SAFETY_ERROR"
    assert not bad_tl_out.exists()
