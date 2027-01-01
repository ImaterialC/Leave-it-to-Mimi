"""Common operator entry points for the CLI and launcher."""
from __future__ import annotations

import argparse
import json
import shlex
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
        return apply(cfg, glossary, args.plan, args.wave, preview=args.action == "preview")


def menu(cfg):
    parser = argparse.ArgumentParser(prog="mimi")
    commands = parser.add_subparsers(dest="command", required=True)
    register(commands.add_parser("audit"), commands.add_parser("repair"))
    print("audit --full | repair plan --audit ID | repair review --plan ID [--wave N]")
    print("repair preview --plan ID --wave N | repair apply --plan ID --wave N | repair resume --plan ID")
    while True:
        command = input("mimi (blank to return) > ").strip()
        if not command:
            return
        try:
            args = parser.parse_args(shlex.split(command.replace('\\', '/')))
            print(json.dumps(execute(cfg, args), ensure_ascii=False, indent=2))
        except SystemExit:
            continue
        except (ValueError, OSError, RuntimeError) as exc:
            print(str(exc))
