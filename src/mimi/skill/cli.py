"""CLI subcommand registration and execution for 'mimi skill' (Slice 1A)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mimi.config import MimiConfig
from mimi.extract.readonly import open_readonly_sqlite

from .inventory import build_skill_inventory
from .provenance import resolve_safe_skill_output_dir, write_json_atomic
from .reconstruct import verify_reference_reconstructions
from .state import (
    audit_skill_state,
    load_skill_state,
    reset_bad_skill_groups,
    skill_state_path,
)


def _parse_int_csv(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return [int(p) for p in parts] if parts else None


def register_skill(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the 'mimi skill' subcommand group (inventory | preview | verify-refs)."""
    p_skill = subparsers.add_parser(
        "skill",
        help="Read-only skill-popup provenance, inventory, preview, and reference verification (M-SKILL-01)",
    )
    skill_sub = p_skill.add_subparsers(dest="skill_command", required=True)

    p_inv = skill_sub.add_parser(
        "inventory",
        help="Validate 20-slot/7-value DB & provenance, build full corpus inventory + census, and write private JSON manifest",
    )
    p_inv.add_argument("--unit", type=str, default=None, help="Optional comma-separated unit IDs for filtered CLI summary")
    p_inv.add_argument("--copy-snapshot", action="store_true", help="Copy derived DB to temp dir before reading")
    p_inv.add_argument("--out-dir", type=Path, default=None, help="Override private manifest directory (refuses PriconneRe-TL / DB dirs)")

    p_prev = skill_sub.add_parser(
        "preview",
        help="Inspect assembled skill popups, ordered slots 1..20, captures, RF paths, and global collisions for a unit",
    )
    p_prev.add_argument("--unit", type=int, required=True, help="Playable unit_id to inspect (e.g. 113701)")
    p_prev.add_argument("--skill-id", type=int, default=None, help="Optional skill_id filter within the unit")
    p_prev.add_argument("--copy-snapshot", action="store_true", help="Copy derived DB to temp dir before reading")

    p_ver = skill_sub.add_parser(
        "verify-refs",
        help="Verify 12 confirmed post-revamp character rules + Akari (Angel) invariants against rebuilt derived DB",
    )
    p_ver.add_argument("--copy-snapshot", action="store_true", help="Copy derived DB to temp dir before reading")
    p_ver.add_argument("--out-dir", type=Path, default=None, help="Override private manifest directory (refuses PriconneRe-TL / DB dirs)")

    p_aud = skill_sub.add_parser(
        "audit",
        help="Read-only corruption audit of VERIFIED skill_effects in state.json (with opt-in --reset-bad)",
    )
    p_aud.add_argument(
        "--reset-bad",
        action="store_true",
        help="Back up state.json and reset ONLY CONFIRMED_BAD groups to STALE (preserving prior_en)",
    )
    p_aud.add_argument(
        "--state-path",
        type=Path,
        default=None,
        help="Optional override path to skill_effects state.json",
    )


def execute_skill(cfg: MimiConfig, args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    """Execute a 'mimi skill' subcommand strictly read-only on MasterDB/TL and write-free on mimi.db."""
    subcmd = str(args.skill_command)
    copy_snapshot = bool(getattr(args, "copy_snapshot", False))
    glossary_path = cfg.resolved_glossary_dir if cfg.resolved_glossary_dir.is_dir() else None

    if subcmd == "inventory":
        out_dir = resolve_safe_skill_output_dir(cfg, getattr(args, "out_dir", None))
        with open_readonly_sqlite(cfg.derived_db_path, copy_snapshot=copy_snapshot) as conn:
            inv = build_skill_inventory(
                conn,
                cfg.derived_db_path,
                ref_master_db_path=cfg.ref_master_db_path,
                glossary_path=glossary_path,
            )
        manifest_path = out_dir / "skill_inventory.json"
        write_json_atomic(manifest_path, inv.to_manifest())

        unit_filter = _parse_int_csv(getattr(args, "unit", None))
        payload: dict[str, Any] = {
            "manifest_path": str(manifest_path),
            "stamp": inv.provenance.manifest_stamp(),
            "provenance_warnings": inv.provenance.warnings,
            "census_playable": inv.census["playable"],
            "diagnostics_counts": {k: len(v) for k, v in inv.diagnostics.items()},
        }
        if unit_filter is not None:
            uid_set = set(unit_filter)
            payload["filtered_unit_ids"] = sorted(uid_set)
            payload["filtered_popups"] = [p for p in inv.popups if int(p["unit_id"]) in uid_set]
        return 0, payload

    if subcmd == "preview":
        target_uid = int(args.unit)
        target_sid = int(args.skill_id) if args.skill_id is not None else None
        with open_readonly_sqlite(cfg.derived_db_path, copy_snapshot=copy_snapshot) as conn:
            inv = build_skill_inventory(
                conn,
                cfg.derived_db_path,
                ref_master_db_path=cfg.ref_master_db_path,
                glossary_path=glossary_path,
            )
        matched = [
            p
            for p in inv.popups
            if int(p["unit_id"]) == target_uid and (target_sid is None or int(p["skill_id"]) == target_sid)
        ]
        if not matched:
            return 5, {
                "error": "UNIT_OR_SKILL_NOT_FOUND",
                "unit_id": target_uid,
                "skill_id": target_sid,
                "message": f"No playable skill popups matched unit_id={target_uid}"
                + (f", skill_id={target_sid}" if target_sid is not None else ""),
            }
        return 0, {
            "stamp": inv.provenance.manifest_stamp(),
            "unit_id": target_uid,
            "unit_name_jp": matched[0]["unit_name_jp"],
            "unit_name_en": matched[0]["unit_name_en"],
            "popup_count": len(matched),
            "popups": matched,
        }

    if subcmd == "verify-refs":
        out_dir = resolve_safe_skill_output_dir(cfg, getattr(args, "out_dir", None))
        with open_readonly_sqlite(cfg.derived_db_path, copy_snapshot=copy_snapshot) as conn:
            inv = build_skill_inventory(
                conn,
                cfg.derived_db_path,
                ref_master_db_path=cfg.ref_master_db_path,
                glossary_path=glossary_path,
            )
        res = verify_reference_reconstructions(inv, cfg.tl_text_dir)
        manifest_path = out_dir / "ref_reconstruction.json"
        write_json_atomic(manifest_path, res.to_manifest(inv))
        payload = {
            "manifest_path": str(manifest_path),
            "ok": res.ok,
            "verification_engine": res.verification_engine,
            "verification_note": res.verification_note,
            "passed_references": res.passed_references,
            "total_references": res.total_references,
            "akari_ok": res.akari_ok,
            "akari_checks": res.akari_checks,
            "reference_results": [
                {
                    "unit_label": r["unit_label"],
                    "slot_name": r["slot_name"],
                    "skill_id": r["skill_id"],
                    "rel_path": r["rel_path"],
                    "observed_line_no": r["observed_line_no"],
                    "line_shifted": r["line_shifted"],
                    "passed": r["passed"],
                    "ref_capture_count": r.get("ref_capture_count"),
                    "db_placeholder_count": r.get("db_placeholder_count"),
                    "const_folded_count": len(r.get("const_folded_occurrences", [])),
                    "literal_captured_count": len(r.get("literal_captured_occurrences", [])),
                    "error": r["error"],
                }
                for r in res.reference_results
            ],
        }
        return (0 if res.ok else 5), payload

    if subcmd == "audit":
        target_path = Path(args.state_path) if getattr(args, "state_path", None) else skill_state_path(cfg)
        state = load_skill_state(target_path)
        if state is None:
            return 5, {
                "error": "SKILL_STATE_NOT_FOUND",
                "state_path": str(target_path),
                "message": f"Valid skill_effects state.json not found at {target_path}",
            }
        if bool(getattr(args, "reset_bad", False)):
            from mimi.ops import manifest as ops_manifest

            if ops_manifest.get_pointer(cfg).get("active"):
                return 5, {
                    "error": "ACTIVE_DISPATCH_OPEN",
                    "state_path": str(target_path),
                    "message": "Cannot run --reset-bad while an active dispatch is open. Collect or close it first.",
                }
            res = reset_bad_skill_groups(target_path, state)
            return 0, {"state_path": str(target_path), "mode": "reset_bad", **res}
        res = audit_skill_state(state)
        return 0, {"state_path": str(target_path), "mode": "read_only", **res}

    return 2, {"error": "UNKNOWN_SKILL_SUBCOMMAND", "message": f"Unsupported subcommand: {subcmd}"}
