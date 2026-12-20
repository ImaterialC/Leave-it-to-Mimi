"""Empirical reference reconstruction verifier against confirmed post-revamp rules and Akari (Angel)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from mimi.xuat.codec import parse_xuat_line, split_xuat_lines

from .inventory import SkillInventoryResult

VERIFICATION_ENGINE_LABEL = "python_re_reference_parity_only"
VERIFICATION_ENGINE_NOTE = (
    "Validates empirical reference lookup reconstruction via Python re.fullmatch; "
    "offline .NET Regex compilation and substitution are deferred to Slice 1B."
)


@dataclass(frozen=True, slots=True)
class ConfirmedRefSpec:
    unit_id: int
    unit_label: str
    slot_name: str
    skill_id: int
    rel_path: str
    expected_line_no: int
    anchor_prefix: str
    notes: str = ""


# Pinned 12 confirmed post-revamp rules (ImaterialC/PriconneRe-TL@4f1d8d28).
# Rules are located resiliently by unique decoded regex prefix anchor rather than fragile line_no alone.
CONFIRMED_12_REFERENCES: tuple[ConfirmedRefSpec, ...] = (
    ConfirmedRefSpec(
        unit_id=141901,
        unit_label="KururuX",
        slot_name="union_burst",
        skill_id=1419001,
        rel_path="Character/KururuX.txt",
        expected_line_no=7,
        anchor_prefix=r"^範囲内の敵に(\d+)の魔法ダメージ範囲内の敵の魔法防御力を(\d+)ダウン範囲内の敵の物理・魔法攻撃力を",
    ),
    ConfirmedRefSpec(
        unit_id=141901,
        unit_label="KururuX",
        slot_name="main_skill_2",
        skill_id=1419003,
        rel_path="Character/KururuX.txt",
        expected_line_no=12,
        anchor_prefix=r"^範囲内の敵に(\d+)の魔法ダメージ範囲内の敵の魔法防御力を(\d+)ダウン自分のＨＰを",
        notes="Labeled ##S1## in KururuX.txt while stored in unit_skill_data.main_skill_2",
    ),
    ConfirmedRefSpec(
        unit_id=141901,
        unit_label="KururuX",
        slot_name="main_skill_1",
        skill_id=1419002,
        rel_path="Character/KururuX.txt",
        expected_line_no=17,
        anchor_prefix=r"^かばばん君サンタさんモードをすべて消費する",
        notes="Labeled ##S2## in KururuX.txt while stored in unit_skill_data.main_skill_1",
    ),
    ConfirmedRefSpec(
        unit_id=141301,
        unit_label="DaringTact",
        slot_name="union_burst",
        skill_id=1413001,
        rel_path="Character/DaringTact.txt",
        expected_line_no=7,
        anchor_prefix=r"^範囲内の敵に(\d+)の物理ダメージを２回与える",
    ),
    ConfirmedRefSpec(
        unit_id=141301,
        unit_label="DaringTact",
        slot_name="main_skill_1",
        skill_id=1413002,
        rel_path="Character/DaringTact.txt",
        expected_line_no=12,
        anchor_prefix=r"^範囲内の敵に(\d+)の物理ダメージ範囲内の敵の物理防御力を",
    ),
    ConfirmedRefSpec(
        unit_id=141301,
        unit_label="DaringTact",
        slot_name="main_skill_2",
        skill_id=1413003,
        rel_path="Character/DaringTact.txt",
        expected_line_no=17,
        anchor_prefix=r"^自分が物理攻撃力アップ状態の場合、以下の効果が発動する",
    ),
    ConfirmedRefSpec(
        unit_id=141101,
        unit_label="AlmondEye",
        slot_name="union_burst",
        skill_id=1411001,
        rel_path="Character/AlmondEye.txt",
        expected_line_no=13,
        anchor_prefix=r"^敵単体に(\d+)の物理ダメージを３回与える",
    ),
    ConfirmedRefSpec(
        unit_id=141101,
        unit_label="AlmondEye",
        slot_name="main_skill_1",
        skill_id=1411002,
        rel_path="Character/AlmondEye.txt",
        expected_line_no=18,
        anchor_prefix=r"^敵単体に(\d+)の物理ダメージ毎秒",
    ),
    ConfirmedRefSpec(
        unit_id=141101,
        unit_label="AlmondEye",
        slot_name="main_skill_2",
        skill_id=1411003,
        rel_path="Character/AlmondEye.txt",
        expected_line_no=23,
        anchor_prefix=r"^自分のスタミナを(\d+)回復する",
        notes="Hand-authored regex captures DB literal '99' as (\\d+)",
    ),
    ConfirmedRefSpec(
        unit_id=141001,
        unit_label="GoldenShip",
        slot_name="union_burst",
        skill_id=1410001,
        rel_path="Character/GoldenShip.txt",
        expected_line_no=10,
        anchor_prefix=r"^バトルの残り時間が30秒以上の場合、以下の効果が発動する",
    ),
    ConfirmedRefSpec(
        unit_id=141001,
        unit_label="GoldenShip",
        slot_name="main_skill_1",
        skill_id=1410002,
        rel_path="Character/GoldenShip.txt",
        expected_line_no=15,
        anchor_prefix=r"^自分のスタミナを回復するバトルの残り時間が30秒以上の場合",
    ),
    ConfirmedRefSpec(
        unit_id=141001,
        unit_label="GoldenShip",
        slot_name="main_skill_2",
        skill_id=1410003,
        rel_path="Character/GoldenShip.txt",
        expected_line_no=20,
        anchor_prefix=r"^自分のスタミナを(\d+)回復する",
        notes="Hand-authored regex captures DB literal '99' as (\\d+)",
    ),
)


@dataclass(slots=True)
class ReferenceVerificationResult:
    ok: bool
    verification_engine: str
    verification_note: str
    tl_text_dir: str
    passed_references: int
    total_references: int
    reference_results: list[dict[str, Any]] = field(default_factory=list)
    akari_ok: bool = False
    akari_checks: dict[str, Any] = field(default_factory=dict)

    def to_manifest(self, inventory: SkillInventoryResult) -> dict[str, Any]:
        return {
            **inventory.provenance.manifest_stamp(),
            "ok": self.ok,
            "verification_engine": self.verification_engine,
            "verification_note": self.verification_note,
            "tl_text_dir": self.tl_text_dir,
            "passed_references": self.passed_references,
            "total_references": self.total_references,
            "reference_results": self.reference_results,
            "akari_ok": self.akari_ok,
            "akari_checks": self.akari_checks,
        }


def _format_const_number(val: float) -> str:
    if val == int(val):
        return str(int(val))
    return f"{val:g}"


def _infer_verified_constant_value(occ: dict[str, Any]) -> tuple[str, str] | None:
    """Strictly isolated reference-parity helper for non-scaling {0} actions.

    Never used by assembly.py or Slice 1B regex emission; exists solely to instantiate
    hand-authored reference patterns that hardcoded constant TP/buff integers.
    """
    if str(occ.get("level_up_disp_raw") or "").strip():
        return None
    params = occ.get("action_params")
    if not isinstance(params, dict):
        return None
    at = params.get("action_type")
    v1 = params.get("action_value_1")
    v2 = params.get("action_value_2")
    v3 = params.get("action_value_3")
    if at == 16 and v2 == 0.0 and v1 is not None:
        return _format_const_number(float(v1)), "type16_tp_zero_scale_v1"
    if at == 10 and v3 == 0.0 and v2 is not None:
        return _format_const_number(float(v2)), "type10_buff_zero_scale_v2"
    return None


def _load_file_regex_rules(path: Path) -> list[dict[str, Any]]:
    """Parse all r:/sr: lines from a read-only XUAT file via Mimi's strict codec."""
    text = path.read_text(encoding="utf-8-sig")
    out: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(split_xuat_lines(text), 1):
        parsed = parse_xuat_line(raw_line, line_no)
        if parsed.kind == "regex":
            out.append(
                {
                    "line_no": line_no,
                    "regex_kind": parsed.regex_kind,
                    "pattern": parsed.decoded_key,
                    "replacement": parsed.decoded_value,
                }
            )
    return out


def _instantiate_popup_samples(
    popup: dict[str, Any],
) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Instantiate two unequal concrete samples (set_a, set_b) from assembled visible occurrences.

    Returns (sample_a, sample_b, occurrence_spans, const_folded_observations).
    """
    parts_a: list[str] = []
    parts_b: list[str] = []
    occ_spans: list[dict[str, Any]] = []
    const_obs: list[dict[str, Any]] = []
    cursor_a = 0
    cursor_b = 0
    scaling_ordinal = 0

    for occ in popup["occurrences"]:
        if occ["visibility"] != "VISIBLE":
            continue
        frag = occ["normalized_retry_fragment"]
        if frag is None:
            frag = occ["normalized_initial_fragment"]
        frag = str(frag)

        has_ph = bool(occ["local_tokens"])
        token_a: str | None = None
        token_b: str | None = None
        const_hit = _infer_verified_constant_value(occ) if has_ph else None

        if has_ph and const_hit is not None:
            const_val, const_reason = const_hit
            rendered_a = frag.replace("{0}", const_val)
            rendered_b = rendered_a
            const_obs.append(
                {
                    "occurrence_id": occ["occurrence_id"],
                    "slot_index": occ["slot_index"],
                    "action_id": occ["action_id"],
                    "constant_value": const_val,
                    "basis": const_reason,
                }
            )
        elif has_ph:
            scaling_ordinal += 1
            token_a = str(1000 + scaling_ordinal)
            token_b = str(2000 + scaling_ordinal)
            rendered_a = frag.replace("{0}", token_a)
            rendered_b = frag.replace("{0}", token_b)
        else:
            rendered_a = frag
            rendered_b = frag

        span_a = [cursor_a, cursor_a + len(rendered_a)]
        span_b = [cursor_b, cursor_b + len(rendered_b)]
        cursor_a = span_a[1]
        cursor_b = span_b[1]
        parts_a.append(rendered_a)
        parts_b.append(rendered_b)

        occ_spans.append(
            {
                "occurrence_id": occ["occurrence_id"],
                "slot_index": occ["slot_index"],
                "action_id": occ["action_id"],
                "has_placeholder": has_ph,
                "scaling_token_a": token_a,
                "scaling_token_b": token_b,
                "span_a": span_a,
                "span_b": span_b,
            }
        )

    return "".join(parts_a), "".join(parts_b), occ_spans, const_obs


def _verify_single_reference(
    spec: ConfirmedRefSpec,
    *,
    tl_text_dir: Path,
    file_cache: dict[str, list[dict[str, Any]]],
    popup_by_key: dict[tuple[int, str, int], dict[str, Any]],
) -> dict[str, Any]:
    ref_file = tl_text_dir / spec.rel_path
    base_report: dict[str, Any] = {
        "unit_id": spec.unit_id,
        "unit_label": spec.unit_label,
        "slot_name": spec.slot_name,
        "skill_id": spec.skill_id,
        "rel_path": spec.rel_path,
        "expected_line_no": spec.expected_line_no,
        "observed_line_no": None,
        "line_shifted": False,
        "notes": spec.notes,
        "passed": False,
        "error": "",
    }

    if not ref_file.is_file():
        base_report["error"] = f"Reference file not found: {ref_file}"
        return base_report

    if spec.rel_path not in file_cache:
        file_cache[spec.rel_path] = _load_file_regex_rules(ref_file)

    matches = [
        r for r in file_cache[spec.rel_path] if str(r["pattern"]).startswith(spec.anchor_prefix)
    ]
    if len(matches) != 1:
        base_report["error"] = (
            f"Expected 1 anchored regex matching prefix in {spec.rel_path}, found {len(matches)}"
        )
        return base_report

    rule = matches[0]
    observed_line_no = int(rule["line_no"])
    pattern = str(rule["pattern"])
    replacement = str(rule["replacement"])
    base_report["observed_line_no"] = observed_line_no
    base_report["line_shifted"] = observed_line_no != spec.expected_line_no

    popup = popup_by_key.get((spec.unit_id, spec.slot_name, spec.skill_id))
    if popup is None:
        base_report["error"] = (
            f"Popup not found in inventory for (unit_id={spec.unit_id}, slot={spec.slot_name}, skill_id={spec.skill_id})"
        )
        return base_report

    sample_a, sample_b, occ_spans, const_obs = _instantiate_popup_samples(popup)
    m_a = re.fullmatch(pattern, sample_a)
    m_b = re.fullmatch(pattern, sample_b)
    if m_a is None or m_b is None:
        base_report["error"] = "Reference regex failed re.fullmatch against assembled popup sample(s)"
        base_report["assembled_predicted_lookup"] = popup["predicted_lookup_template"]
        base_report["sample_a"] = sample_a
        base_report["ref_pattern"] = pattern
        return base_report

    capture_trace: list[dict[str, Any]] = []
    literal_captured: list[dict[str, Any]] = []
    unmapped_groups = 0
    group_count = m_a.lastindex or 0
    for g in range(1, group_count + 1):
        val_a = m_a.group(g)
        val_b = m_b.group(g)
        g_start_a, g_end_a = m_a.span(g)
        owner_occ = next(
            (
                o
                for o in occ_spans
                if o["span_a"][0] <= g_start_a and g_end_a <= o["span_a"][1]
            ),
            None,
        )
        if owner_occ is None:
            unmapped_groups += 1
            capture_trace.append(
                {
                    "ref_group": g,
                    "val_a": val_a,
                    "val_b": val_b,
                    "source_kind": "unmapped_span",
                }
            )
            continue

        if (
            owner_occ["has_placeholder"]
            and owner_occ["scaling_token_a"] == val_a
            and owner_occ["scaling_token_b"] == val_b
        ):
            src_kind = "placeholder:{0}"
        elif (not owner_occ["has_placeholder"]) and val_a == val_b:
            src_kind = f"db_literal:{val_a}"
            literal_captured.append(
                {
                    "ref_group": g,
                    "occurrence_id": owner_occ["occurrence_id"],
                    "slot_index": owner_occ["slot_index"],
                    "action_id": owner_occ["action_id"],
                    "literal_value": val_a,
                }
            )
        else:
            src_kind = "unmapped_or_aliased"
            unmapped_groups += 1

        capture_trace.append(
            {
                "ref_group": g,
                "occurrence_id": owner_occ["occurrence_id"],
                "slot_index": owner_occ["slot_index"],
                "action_id": owner_occ["action_id"],
                "val_a": val_a,
                "val_b": val_b,
                "source_kind": src_kind,
            }
        )

    passed = unmapped_groups == 0
    base_report.update(
        {
            "passed": passed,
            "error": "" if passed else f"{unmapped_groups} capture group(s) failed occurrence tracing",
            "popup_id": popup["popup_id"],
            "assembly_status": popup["assembly_status"],
            "skill_cast_time": popup["skill_cast_time"],
            "ref_has_cast_header": "Cast time:" in replacement,
            "ref_double_break_count": replacement.count("\n\n"),
            "ref_capture_count": group_count,
            "db_placeholder_count": len(popup["captures"]),
            "const_folded_occurrences": const_obs,
            "literal_captured_occurrences": literal_captured,
            "capture_trace": capture_trace,
        }
    )
    return base_report


def _verify_akari_angel(inventory: SkillInventoryResult) -> tuple[bool, dict[str, Any]]:
    """Verify Akari (Angel) 113701 invariants (1137001/1137002/1137003 + 1137012/1137212 + 1137013)."""
    akari_popups = [p for p in inventory.popups if int(p["unit_id"]) == 113701]
    by_sid = {int(p["skill_id"]): p for p in akari_popups}

    checks: dict[str, dict[str, Any]] = {}

    # 1. Collision between 1137001 (UB, cast=0.0) and 1137003 (main_skill_2, cast=0.59)
    p1 = by_sid.get(1137001)
    p3 = by_sid.get(1137003)
    if p1 and p3:
        same_init = p1["initial_lookup_sha256"] == p3["initial_lookup_sha256"]
        same_retry = p1["retry_lookup_sha256"] == p3["retry_lookup_sha256"]
        col = p1["collision_summary"].get("retry") or {}
        cast_times = col.get("cast_times_distinct", [])
        ok_col = (
            same_init
            and same_retry
            and bool(col.get("is_shared"))
            and 1137001 in col.get("unique_skill_ids", [])
            and 1137003 in col.get("unique_skill_ids", [])
            and 0.0 in cast_times
            and any(abs(float(ct) - 0.59) < 1e-6 for ct in cast_times)
        )
        checks["collision_1137001_1137003"] = {
            "passed": ok_col,
            "cast_1137001": p1["skill_cast_time"],
            "cast_1137003": p3["skill_cast_time"],
            "global_collision_group_size": col.get("group_size", 0),
            "cast_times_distinct": cast_times,
        }
    else:
        checks["collision_1137001_1137003"] = {"passed": False, "error": "Missing 1137001 or 1137003"}

    # 2. Independent captures + fixed 24% clause on 1137002
    p2 = by_sid.get(1137002)
    if p2:
        vis = [o for o in p2["occurrences"] if o["visibility"] == "VISIBLE"]
        caps = p2["captures"]
        ok_1137002 = (
            len(vis) == 3
            and len(caps) == 2
            and caps[0]["capture_index"] == 1
            and caps[1]["capture_index"] == 2
            and (not caps[0]["is_backref"])
            and (not caps[1]["is_backref"])
            and caps[0]["occurrence_id"] != caps[1]["occurrence_id"]
            and "24" in str(vis[2]["normalized_initial_fragment"])
            and len(vis[2]["local_tokens"]) == 0
        )
        checks["independent_captures_1137002"] = {
            "passed": ok_1137002,
            "visible_action_ids": [o["action_id"] for o in vis],
            "captures": [
                {
                    "capture_index": c["capture_index"],
                    "occurrence_id": c["occurrence_id"],
                    "action_id": c["action_id"],
                    "is_backref": c["is_backref"],
                }
                for c in caps
            ],
        }
    else:
        checks["independent_captures_1137002"] = {"passed": False, "error": "Missing 1137002"}

    # 3. RF interval preservation on 1137012 -> 1137212
    p12 = by_sid.get(1137012)
    p212 = by_sid.get(1137212)
    if p12 and p212:
        rf_paths = p212.get("rf_paths", [])
        has_261 = any(
            edge.get("min_lv") == 261 and edge.get("max_lv") == -1
            for chain in rf_paths
            for edge in chain
        )
        ok_rf = (
            (not p12["is_rf"])
            and bool(p212["is_rf"])
            and p12["popup_id"] != p212["popup_id"]
            and has_261
        )
        checks["rf_interval_1137012_to_1137212"] = {
            "passed": ok_rf,
            "base_popup_id": p12["popup_id"],
            "rf_popup_id": p212["popup_id"],
            "rf_paths": rf_paths,
        }
    else:
        checks["rf_interval_1137012_to_1137212"] = {"passed": False, "error": "Missing 1137012 or 1137212"}

    # 4. Identical-text consecutive occurrences on 1137013 (main_skill_evolution_2)
    p13 = by_sid.get(1137013)
    if p13:
        vis13 = [o for o in p13["occurrences"] if o["visibility"] == "VISIBLE"]
        caps13 = p13["captures"]
        same_triple = (
            len(vis13) == 4
            and vis13[1]["decoded_description"] == vis13[2]["decoded_description"] == vis13[3]["decoded_description"]
        )
        distinct_caps = (
            len(caps13) == 4
            and [c["capture_index"] for c in caps13] == [1, 2, 3, 4]
            and all(not c["is_backref"] for c in caps13)
            and len({c["occurrence_id"] for c in caps13}) == 4
        )
        checks["identical_clauses_1137013"] = {
            "passed": same_triple and distinct_caps,
            "visible_action_ids": [o["action_id"] for o in vis13],
            "capture_indices": [c["capture_index"] for c in caps13],
        }
    else:
        checks["identical_clauses_1137013"] = {"passed": False, "error": "Missing 1137013"}

    all_ok = all(bool(c.get("passed")) for c in checks.values())
    return all_ok, checks


def verify_reference_reconstructions(
    inventory: SkillInventoryResult,
    tl_text_dir: Path,
    *,
    references: tuple[ConfirmedRefSpec, ...] = CONFIRMED_12_REFERENCES,
    include_akari_checks: bool = True,
) -> ReferenceVerificationResult:
    """Verify assembled popups against the 12 confirmed reference rules and Akari (Angel) invariants."""
    popup_by_key: dict[tuple[int, str, int], dict[str, Any]] = {}
    for p in inventory.popups:
        if not p["is_rf"]:
            popup_by_key[(int(p["unit_id"]), str(p["slot_name"]), int(p["skill_id"]))] = p

    file_cache: dict[str, list[dict[str, Any]]] = {}
    ref_results = [
        _verify_single_reference(
            spec,
            tl_text_dir=tl_text_dir,
            file_cache=file_cache,
            popup_by_key=popup_by_key,
        )
        for spec in references
    ]
    passed_refs = sum(1 for r in ref_results if r["passed"])

    if include_akari_checks:
        akari_ok, akari_checks = _verify_akari_angel(inventory)
    else:
        akari_ok, akari_checks = True, {}

    overall_ok = (passed_refs == len(references)) and akari_ok
    return ReferenceVerificationResult(
        ok=overall_ok,
        verification_engine=VERIFICATION_ENGINE_LABEL,
        verification_note=VERIFICATION_ENGINE_NOTE,
        tl_text_dir=str(tl_text_dir),
        passed_references=passed_refs,
        total_references=len(references),
        reference_results=ref_results,
        akari_ok=akari_ok,
        akari_checks=akari_checks,
    )


def summarize_ref_result(res: ReferenceVerificationResult) -> dict[str, Any]:
    """Return compact CLI summary dict for ReferenceVerificationResult."""
    return asdict(res)
