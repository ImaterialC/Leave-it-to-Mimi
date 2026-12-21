"""Unit tests for upstream skill constant folding, overlap guard, and VERIFIED upgrade."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mimi.config import load_config
from mimi.skill import state as sk_state_mod
from mimi.skill.assembly import assemble_skill_popup
from mimi.skill.compiler import rewrite_skill_en_placeholders
from mimi.skill.inventory import SkillInventoryResult
from mimi.skill.metadata import infer_verified_constant_value
from mimi.skill.provenance import SkillDbProvenance
from mimi.skill.state import (
    CONSTANT_FOLDING_VERSION,
    STATE_SCHEMA_VERSION,
    _group_ready_popups,
    fold_verified_constants_for_ready_popups,
    save_skill_state,
    sync_skill_state,
)


def _make_occ(
    *,
    popup_id: str,
    slot_index: int,
    action_id: int,
    description: str,
    action_type: int,
    v1: float = 0.0,
    v2: float = 0.0,
    v3: float = 0.0,
    v4: float = 0.0,
    v5: float = 0.0,
    level_up_disp_raw: str = "",
) -> dict[str, Any]:
    return {
        "occurrence_id": f"{popup_id}:slot{slot_index}",
        "slot_index": slot_index,
        "action_id": action_id,
        "depend_action_id": 0,
        "depend_target_in_skill": None,
        "visibility": "VISIBLE",
        "visibility_reason": "non_empty_action_description",
        "raw_description": description,
        "decoded_description": description,
        "normalized_initial_fragment": "",
        "normalized_retry_fragment": None,
        "level_up_disp_raw": level_up_disp_raw,
        "action_params": {
            "action_type": action_type,
            "class_id": 1,
            "action_detail_1": 1,
            "action_detail_2": 0,
            "action_detail_3": 0,
            "action_value_1": v1,
            "action_value_2": v2,
            "action_value_3": v3,
            "action_value_4": v4,
            "action_value_5": v5,
            "action_value_6": 0.0,
            "action_value_7": 0.0,
            "target_assignment": 1,
            "target_area": 1,
            "target_range": 0,
            "target_type": 1,
            "target_number": 0,
            "target_count": 1,
        },
        "local_tokens": [],
        "unsupported_braces": [],
        "rich_tags": [],
        "initial_span": None,
        "retry_span": None,
    }


def _make_popup(
    *,
    unit_id: int,
    unit_name: str,
    skill_id: int,
    slot_name: str,
    cast_time: float,
    occs_spec: list[dict[str, Any]],
    is_rf: bool = False,
) -> dict[str, Any]:
    owner_path_id = f"u{unit_id}:{slot_name}:s{skill_id}"
    popup_id = f"{owner_path_id}:default"
    occs = [_make_occ(popup_id=popup_id, **spec) for spec in occs_spec]
    assembled = assemble_skill_popup(occs)
    lk = assembled["lookup"]
    return {
        "popup_id": popup_id,
        "owner_path_id": owner_path_id,
        "display_variant": "default",
        "unit_id": unit_id,
        "unit_name_jp": unit_name,
        "unit_name_en": unit_name,
        "slot_name": slot_name,
        "slot_kind": "main",
        "is_evolution": False,
        "is_revolution": False,
        "is_rf": is_rf,
        "rf_paths": [],
        "skill_id": skill_id,
        "skill_name_jp": f"スキル{skill_id}",
        "skill_desc_jp": "",
        "skill_type": 1,
        "skill_cast_time": cast_time,
        "skill_area_width": 0,
        "content_sha256": f"{skill_id:064x}",
        "assembly_status": assembled["assembly_status"],
        "hold_reasons": assembled["hold_reasons"],
        "plate_count_after_fold": assembled["plate_count_after_fold"],
        "initial_lookup_template": lk["initial_lookup_template"],
        "initial_lookup_sha256": lk["initial_lookup_sha256"],
        "retry_excluded": lk["retry_excluded"],
        "retry_exclusion_reasons": lk["retry_exclusion_reasons"],
        "retry_lookup_template": lk["retry_lookup_template"],
        "retry_lookup_sha256": lk["retry_lookup_sha256"],
        "has_lf_divergence": lk["has_lf_divergence"],
        "predicted_lookup_form": lk["predicted_lookup_form"],
        "predicted_lookup_template": lk["predicted_lookup_template"],
        "predicted_lookup_sha256": lk["predicted_lookup_sha256"],
        "lookup_hazards": lk["lookup_hazards"],
        "captures": assembled["captures"],
        "capture_layout_signature": assembled["capture_layout_signature"],
        "unsupported_braces": assembled["unsupported_braces"],
        "occurrences": occs,
        "collision_summary": {"initial": None, "retry": None},
    }


def _make_inv(popups: list[dict[str, Any]], truth_version: str = "10071810") -> SkillInventoryResult:
    prov = SkillDbProvenance(
        derived_db_path="fake.db",
        derived_db_sha256="a" * 64,
        truth_version=truth_version,
        application_version="1.0.0",
        provider="test",
        adapter_schema_version=2,
        adapter_contract_sha256="b" * 64,
        source_cdb_sha256="c" * 64,
        decoded_sqlite_sha256="d" * 64,
        rsa_signature_status="ok",
        aes_gcm_status="ok",
        decryption_outcome="ok",
        meta_present=True,
    )
    return SkillInventoryResult(
        provenance=prov,
        popups=popups,
        census={
            "playable": {
                "playable_unit_count": len({p["unit_id"] for p in popups}),
                "assembly_status_counts": {"READY_FOR_1B": len(popups)},
            }
        },
    )


def test_infer_verified_constant_value_types_and_exclusions() -> None:
    # Verified zero-scale integer types (including non-empty level_up_disp_raw)
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 10, "action_value_2": 6.0, "action_value_3": 0.0}, "level_up_disp_raw": "魔法クリティカルアップ+{0}"}
    ) == ("6", "type10_buff_zero_scale_v2")
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 16, "action_value_1": 150.0, "action_value_2": 0.0}, "level_up_disp_raw": "ＴＰ回復量+{0}"}
    ) == ("150", "type16_tp_zero_scale_v1")
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 38, "action_value_1": 15.0, "action_value_2": 0.0}, "level_up_disp_raw": "ＴＰ上昇アップ+{0}"}
    ) == ("15", "type38_aura_field_zero_scale_v1")
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 72, "action_value_1": 25.0, "action_value_2": 0.0}}
    ) == ("25", "type72_dmg_cut_zero_scale_v1")
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 96, "action_value_1": 10.0, "action_value_2": 0.0}}
    ) == ("10", "type96_tp_field_zero_scale_v1")

    # Exclusions: non-integer (Miyako 30.1), scaling nonzero, zero/negative, type 90, type 1, type 102
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 10, "action_value_2": 30.1, "action_value_3": 0.0}}
    ) is None
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 10, "action_value_2": 10.0, "action_value_3": 1.0}}
    ) is None
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 16, "action_value_1": 0.0, "action_value_2": 0.0}}
    ) is None
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 16, "action_value_1": -5.0, "action_value_2": 0.0}}
    ) is None
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 90, "action_value_2": 30.0, "action_value_3": 0.0}}
    ) is None
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 1, "action_value_1": 5.0, "action_value_2": 0.0, "action_value_3": 0.0}}
    ) is None
    assert infer_verified_constant_value(
        {"action_params": {"action_type": 102, "action_value_2": 1500.0, "action_value_3": 0.0}}
    ) is None


def test_rewrite_skill_en_placeholders() -> None:
    rewritten = rewrite_skill_en_placeholders(
        "►Deals {1} P.DMG.\n►Boosts crit DMG by {2}%.\n►Lowers DEF by {3}.\n►Recovers {4} TP.",
        4,
        {2: "6", 4: "150"},
    )
    assert rewritten == (
        "►Deals {1} P.DMG.\n►Boosts crit DMG by 6%.\n►Lowers DEF by {2}.\n►Recovers 150 TP."
    )
    with pytest.raises(ValueError):
        rewrite_skill_en_placeholders("►Deals {1} P.DMG.", 2, {2: "6"})
    with pytest.raises(ValueError):
        rewrite_skill_en_placeholders("►Deals {1} P.DMG.", 1, {2: "6"})


def test_group_ready_popups_splits_units_with_different_constants_and_preserves_metadata() -> None:
    p_a = _make_popup(
        unit_id=141301,
        unit_name="Daring Tact",
        skill_id=1413001,
        slot_name="union_burst",
        cast_time=0.8,
        occs_spec=[
            dict(slot_index=1, action_id=1, description="範囲内の敵に{0}の物理ダメージ", action_type=1, v1=10.0, v3=1.0),
            dict(slot_index=2, action_id=2, description="範囲内の敵の被クリダメを{0}％アップ", action_type=10, v2=3.0, v3=0.0, v4=18.0),
        ],
    )
    p_b = _make_popup(
        unit_id=141001,
        unit_name="Gold Ship",
        skill_id=1410001,
        slot_name="union_burst",
        cast_time=1.2,
        occs_spec=[
            dict(slot_index=1, action_id=3, description="範囲内の敵に{0}の物理ダメージ", action_type=1, v1=10.0, v3=1.0),
            dict(slot_index=2, action_id=4, description="範囲内の敵の被クリダメを{0}％アップ", action_type=10, v2=6.0, v3=0.0, v4=12.0),
        ],
    )

    groups = _group_ready_popups(_make_inv([p_a, p_b]))
    assert len(groups) == 2
    by_unit = {g["primary_unit_id"]: g for g in groups}

    ga, gb = by_unit[141301], by_unit[141001]
    assert ga["owner_units"] == [141301]
    assert ga["cast_time"] == 0.8
    assert ga["actions"][1]["duration"] == 18
    assert "3％アップ" in ga["jp_popup"]
    assert ga["placeholders"] == ["{1}"]
    assert ga["compile_patterns"][0]["pattern"] == r"^範囲内の敵に(\d+)の物理ダメージ範囲内の敵の被クリダメを3％アップ$"

    assert gb["owner_units"] == [141001]
    assert gb["cast_time"] == 1.2
    assert gb["actions"][1]["duration"] == 12
    assert "6％アップ" in gb["jp_popup"]
    assert gb["placeholders"] == ["{1}"]
    assert gb["compile_patterns"][0]["pattern"] == r"^範囲内の敵に(\d+)の物理ダメージ範囲内の敵の被クリダメを6％アップ$"


def test_overlap_guard_unfolds_only_conflicting_slot() -> None:
    # Mirrors 1137012 (scaling TP) vs 1137212 (RF constant TP=360), both having constant M.CRIT=600
    p_base = _make_popup(
        unit_id=113701,
        unit_name="Akari (Angel)",
        skill_id=1137012,
        slot_name="main_skill_evolution_1",
        cast_time=0.59,
        occs_spec=[
            dict(slot_index=1, action_id=10, description="自分の魔法攻撃力を{0}アップ", action_type=10, v2=5.0, v3=5.0, v4=6.0),
            dict(slot_index=2, action_id=11, description="自分の魔法クリティカルを{0}アップ", action_type=10, v2=600.0, v3=0.0, v4=6.0),
            dict(slot_index=3, action_id=12, description="自分のＴＰを{0}回復", action_type=16, v1=100.0, v2=1.0),
        ],
    )
    p_rf = _make_popup(
        unit_id=113701,
        unit_name="Akari (Angel)",
        skill_id=1137212,
        slot_name="main_skill_evolution_1",
        cast_time=0.59,
        is_rf=True,
        occs_spec=[
            dict(slot_index=1, action_id=20, description="自分の魔法攻撃力を{0}アップ", action_type=10, v2=5.0, v3=5.0, v4=6.0),
            dict(slot_index=2, action_id=21, description="自分の魔法クリティカルを{0}アップ", action_type=10, v2=600.0, v3=0.0, v4=6.0),
            dict(slot_index=3, action_id=22, description="自分のＴＰを{0}回復", action_type=16, v1=360.0, v2=0.0),
        ],
    )

    folded = fold_verified_constants_for_ready_popups([p_base, p_rf])
    assert len(folded) == 2
    for p in folded:
        assert "600アップ" in p["initial_lookup_template"]
        assert "ＴＰを{0}回復" in p["initial_lookup_template"]
    groups = _group_ready_popups(_make_inv([p_base, p_rf]))
    assert len(groups) == 1
    assert groups[0]["placeholders"] == ["{1}", "{2}"]
    assert "600アップ" in groups[0]["jp_popup"]


def test_sync_skill_state_deterministic_verified_upgrade_and_stale_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "derived.db"
    db_file.write_bytes(b"fake-db")
    out_dir = tmp_path / "skill_effects"
    out_dir.mkdir()
    state_file = out_dir / "state.json"

    # Case 1: Single-unit 1-to-1 group (upgrades VERIFIED -> VERIFIED)
    p_single = _make_popup(
        unit_id=141301,
        unit_name="Daring Tact",
        skill_id=1413002,
        slot_name="main_skill_1",
        cast_time=1.05,
        occs_spec=[
            dict(slot_index=1, action_id=101, description="範囲内の敵に{0}の物理ダメージ", action_type=1, v1=10.0, v3=1.0),
            dict(slot_index=2, action_id=102, description="自分のＴＰを{0}回復", action_type=16, v1=30.0, v2=0.0),
        ],
    )
    # Case 2: Previously shared 2-unit group that now splits (falls back to STALE with prior_en)
    p_split_a = _make_popup(
        unit_id=127801,
        unit_name="Wurm",
        skill_id=1278001,
        slot_name="union_burst",
        cast_time=0.0,
        occs_spec=[
            dict(slot_index=1, action_id=201, description="敵単体に{0}の魔法ダメージ", action_type=1, v1=10.0, v3=1.0),
            dict(slot_index=2, action_id=202, description="敵単体の被クリダメを{0}％アップ", action_type=10, v2=12.0, v3=0.0, v4=18.0),
        ],
    )
    p_split_b = _make_popup(
        unit_id=132001,
        unit_name="EchidnaS",
        skill_id=1320001,
        slot_name="union_burst",
        cast_time=0.0,
        occs_spec=[
            dict(slot_index=1, action_id=301, description="敵単体に{0}の魔法ダメージ", action_type=1, v1=10.0, v3=1.0),
            dict(slot_index=2, action_id=302, description="敵単体の被クリダメを{0}％アップ", action_type=10, v2=6.0, v3=0.0, v4=18.0),
        ],
    )

    # Seed old (unfolded) state.json by monkeypatching fold_verified_constants_for_ready_popups to identity
    orig_fold = sk_state_mod.fold_verified_constants_for_ready_popups
    old_inv = _make_inv([p_single, p_split_a, p_split_b])

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    cfg = load_config(project_root=Path(__file__).resolve().parents[1])
    cfg.derived_db_path = db_file

    monkeypatch.setattr(sk_state_mod, "skill_state_path", lambda _cfg: state_file)
    monkeypatch.setattr(sk_state_mod, "open_readonly_sqlite", lambda *_a, **_k: _FakeConn())
    monkeypatch.setattr(sk_state_mod, "build_skill_inventory", lambda *_a, **_k: old_inv)
    monkeypatch.setattr(
        sk_state_mod,
        "fold_verified_constants_for_ready_popups",
        lambda ready: [
            {
                **p,
                "_raw_initial_lookup_sha256": p["initial_lookup_sha256"],
                "_raw_retry_lookup_sha256": p["retry_lookup_sha256"] or "",
                "_raw_retry_lookup_sha256_raw": p["retry_lookup_sha256"],
                "_raw_capture_count": len(p["captures"]),
                "_folded_capture_map": {},
            }
            for p in ready
        ],
    )
    old_groups_list = _group_ready_popups(old_inv)
    assert len(old_groups_list) == 2

    old_groups_dict: dict[str, dict[str, Any]] = {}
    for og in old_groups_list:
        if og["owner_units"] == [141301]:
            old_single_gid = og["group_id"]
            old_groups_dict[old_single_gid] = {
                **og,
                "status": "VERIFIED",
                "en_text": "Cast time: 1.05s.\n►Deals {1} P.DMG.\n►Restores {2} of own TP.",
                "prior_en": "",
                "compiled_rules": ['r:"^old1$"=old1'],
                "origin": "worker_agent",
                "removed": False,
            }
        else:
            old_shared_gid = og["group_id"]
            old_groups_dict[old_shared_gid] = {
                **og,
                "status": "VERIFIED",
                "en_text": "►Deals {1} M.DMG.\n►Increases critical damage taken by {2}% (18s).",
                "prior_en": "",
                "compiled_rules": ['r:"^old2$"=old2'],
                "origin": "worker_agent",
                "removed": False,
            }

    save_skill_state(
        state_file,
        {
            "schema_version": STATE_SCHEMA_VERSION,
            "last_synced_db_sha256": sk_state_mod.sha256_file(db_file),  # same DB sha!
            "truth_version": "10071810",
            "summary": {"unique_groups": 2, "done_by_mimi": 2, "pending": 0, "stale": 0, "held": 0},
            "groups": old_groups_dict,
        },
    )

    # Restore real constant folding and run sync_skill_state(force=False)
    # Must auto-trigger re-sync because constant_folding_version is missing from old state!
    monkeypatch.setattr(sk_state_mod, "fold_verified_constants_for_ready_popups", orig_fold)

    def _fake_run_batch(cases, progress=None):
        return {
            "rows": [
                {
                    "id": c["id"],
                    "success": c["groups"] is not None,
                    "index": 0 if c["groups"] is not None else -1,
                    "length": len(c["text"].encode("utf-16le")) // 2 if c["groups"] is not None else 0,
                    "groups": c["groups"] if c["groups"] is not None else [],
                    "value": c["expected"] if c["groups"] is not None else None,
                }
                for c in cases
            ]
        }

    monkeypatch.setattr(sk_state_mod.dotnet, "run_batch", _fake_run_batch)

    new_state, changed = sync_skill_state(cfg, force=False)
    assert changed is True
    assert new_state["constant_folding_version"] == CONSTANT_FOLDING_VERSION

    # Old single-unit group replaced cleanly (not left as zombie removed=True)
    assert old_single_gid not in new_state["groups"]
    active = [g for g in new_state["groups"].values() if not g.get("removed")]
    assert len(active) == 3

    by_unit = {g["primary_unit_id"]: g for g in active}
    upgraded = by_unit[141301]
    assert upgraded["status"] == "VERIFIED"
    assert upgraded["en_text"] == "Cast time: 1.05s.\n►Deals {1} P.DMG.\n►Restores 30 of own TP."
    assert upgraded["capture_count"] == 1
    assert upgraded["compiled_rules"]

    # Split groups fall back to STALE with prior_en preserved
    assert new_state["groups"][old_shared_gid]["removed"] is True
    for uid in (127801, 132001):
        sg = by_unit[uid]
        assert sg["status"] == "STALE"
        assert sg["en_text"] == ""
        assert "Increases critical damage taken by {2}%" in sg["prior_en"]
