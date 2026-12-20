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

    pilot = skill_sub.add_parser("verify-pilot", help="Compile and verify the private whole-popup pilot")
    pilot.add_argument("--unit", type=int, help="Limit displayed details only")
    pilot.add_argument("--copy-snapshot", action="store_true")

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


def execute_skill(cfg: MimiConfig, args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    """Execute a 'mimi skill' subcommand strictly read-only on MasterDB/TL and write-free on mimi.db."""
    subcmd = str(args.skill_command)
    copy_snapshot = bool(getattr(args, "copy_snapshot", False))
    glossary_path = cfg.resolved_glossary_path if cfg.resolved_glossary_path.is_file() else None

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

    if subcmd == "verify-pilot":
        from .pilot import begin, verify

        out_dir = resolve_safe_skill_output_dir(cfg)
        run = begin(out_dir)
        with open_readonly_sqlite(cfg.derived_db_path, copy_snapshot=copy_snapshot) as conn:
            inv = build_skill_inventory(
                conn,
                cfg.derived_db_path,
                ref_master_db_path=cfg.ref_master_db_path,
                glossary_path=glossary_path,
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(skill_action)")}
        return verify(inv, cfg.tl_text_dir, columns, out_dir, args.unit, run)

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

    return 2, {"error": "UNKNOWN_SKILL_SUBCOMMAND", "message": f"Unsupported subcommand: {subcmd}"}
