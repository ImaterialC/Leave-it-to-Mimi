"""Common operator entry points for the CLI and launcher."""
from __future__ import annotations

import argparse
from pathlib import Path

from mimi.config import GLOSSARY_PROFILE_V4
from mimi.db.readonly_snapshot import require_workspace_snapshot_profile_readonly
from mimi.ops.manifest import operation_lock
from mimi.ops.protocol import lock

from . import review


def register(audit, repair):
    audit.add_argument("--full", action="store_true", help="Include all origins, skill groups and XUAT files")
    audit.add_argument("--previous", help="Compare ConstText with this earlier full audit ID")
    commands = repair.add_subparsers(dest="action", required=True)
    commands.add_parser("plan").add_argument("--audit", required=True)
    for action in ("review", "preview", "apply", "resume"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--plan", required=True)
        if action != "resume":
            cmd.add_argument("--wave", type=int, required=action != "review")
        if action == "review":
            files = cmd.add_mutually_exclusive_group()
            files.add_argument("--answers", type=Path, help="Local decisions bound to plan, wave and candidate")
            files.add_argument("--export-worker", action="store_true", help="Write a private machine-only packet")
            files.add_argument("--proposals", type=Path, help="Import suggestions for local review only")


def readonly_glossary(cfg):
    from mimi.glossary.catalog import compute_tree_sha256
    from mimi.glossary.staged import load_active_glossary

    if cfg.glossary_profile != GLOSSARY_PROFILE_V4:
        raise ValueError("Full audit requires Glossary v4")
    source = cfg.resolved_glossary_dir
    active = load_active_glossary(
        source_dir=source, cache_dir=cfg.glossary_v4.cache_dir, db_path=None,
        pinned_tree_sha256=cfg.glossary_v4.pinned_tree_sha256,
        pinned_revision=cfg.glossary_v4.pinned_revision, allow_stage=False)
    if source.is_dir() and compute_tree_sha256(source)[0] != active.tree_sha256:
        raise ValueError("Glossary source differs from active revision. Refresh Mimi first.")
    return active


def execute(cfg, args):
    audit = args.command == "audit"
    if audit and (not args.full or getattr(args, "emit_fix_workpacks", False) or getattr(args, "out_dir", None)):
        raise ValueError("Use audit --full [--previous ID] with the configured private reports directory")
    if getattr(args, "wave", None) is not None and args.wave < 1:
        raise ValueError("Wave numbers start at 1")
    if not audit and args.action == "plan":
        return review.plan(cfg, args.audit)
    if not audit and args.action == "resume":
        return review.resume(cfg, args.plan)
    if not audit and args.action == "review":
        return review.review(cfg, args.plan, args.wave, args.answers or args.proposals,
                             args.export_worker, bool(args.proposals))
    with lock(operation_lock(cfg), wait_seconds=30.0):
        glossary = readonly_glossary(cfg)
        require_workspace_snapshot_profile_readonly(
            cfg.workspace_db_path, expected_profile=GLOSSARY_PROFILE_V4, operation="audit",
            expected_glossary_sha256=glossary.tree_sha256, require_snapshot=True)
        if audit:
            return review.full(cfg, glossary, args.previous)
        from .apply import apply
        return apply(cfg, glossary, args.plan, args.wave, preview=args.action == "preview",
                     expected_preview=getattr(args, "expected_preview", None))


def menu(cfg):
    audit_id = plan_id = ""
    while True:
        print("\nAudit and repair   |   [Enter] Back")
        print("  1. Full audit (inspect only)")
        print("  2. Create a review plan from an audit")
        print("  3. Resume a plan to review or preview and apply changes")
        try:
            choice = input("Select [1-3]: ").strip()
            if choice in ("", "0"):
                return
            if choice == "1":
                result = execute(cfg, argparse.Namespace(command="audit", full=True, previous=None))
                audit_id = result["audit"]
                print(f"Audit {audit_id}  |  {result['pending']} waiting for review")
                print(f"Report: {result['summary']}\n[2] Create a plan for this audit.")
            elif choice == "2":
                code = input(f"Audit ID [{audit_id}]: ").strip() or audit_id
                if code:
                    result = review.plan(cfg, code)
                    plan_id = result["plan"]
                    print(f"Plan {plan_id}  |  {result['waves']} review groups. [3] Continue.")
            elif choice == "3":
                code = input(f"Plan ID [{plan_id}]: ").strip() or plan_id
                if not code:
                    continue
                status = review.resume(cfg, code)
                plan_id = code
                if status["action"] == "complete":
                    print(f"Review finished. {status['applied']} applied.")
                    continue
                wave = status["wave"]
                print(f"Group {wave}  |  {status['pending']} pending, {status['held']} held, "
                      f"{status['ready']} ready to preview.")
                if status["action"] == "review":
                    result = review.review(cfg, code, wave)
                    print(f"Saved {result['recorded']} decisions. {result['pending']} pending. [3] Continue.")
                    for key, reason in result["rejected"].items():
                        print(f"  Skipped {key}: {reason}")
                    continue
                args = argparse.Namespace(command="repair", action="preview", plan=code, wave=wave)
                preview = execute(cfg, args)
                for key, reason in preview.get("held", {}).items():
                    print(f"  Held {key}: {reason}")
                if not preview["ready"]:
                    print("Nothing ready. [3] Review held items.")
                    continue
                print(f"Ready to apply {preview['ready']} reviewed changes to:")
                for path in sorted(preview["files"]):
                    print(f"  {path}")
                if input("Apply this group now with backup? [y/N] ").strip().lower() == "y":
                    args.action = "apply"
                    args.expected_preview = preview
                    result = execute(cfg, args)
                    if result["applied"]:
                        print(f"Applied {result['applied']}. Run {result['undo_id']}. [3] Undo from main menu.")
                    else:
                        print("Nothing applied. Resume to check the current group.")
            else:
                print("Choose 1, 2 or 3. Enter returns to the main menu.")
        except EOFError:
            return
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"Stopped: {exc}")
