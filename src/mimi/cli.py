"""Command-line interface for Leave-it-to-Mimi."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from mimi import __version__
from mimi.audit.auditor import audit_priconnere_tl
from mimi.audit.boss_coverage import audit_boss_coverage, write_boss_coverage_reports
from mimi.audit.reporter import emit_audit_fix_workpacks, write_audit_reports
from mimi.config import GLOSSARY_PROFILE_V4, MimiConfig, load_config
from mimi.db.readonly_snapshot import (
    GlossaryProfileError,
    open_workspace_readonly,
    require_workspace_snapshot_profile,
    require_workspace_snapshot_profile_readonly,
    validate_glossary_profile,
)
from mimi.db.store import WorkspaceStore, prune_old_workpack_generations, utc_now_iso
from mimi.extract.extractor import SchemaDriftError, extract_derived_db
from mimi.extract.global_masterdb import (
    GLOBAL_MASTERDB_ORIGIN,
    import_global_masterdb,
    validate_global_translation,
)
from mimi.extract.readonly import DatabaseSafetyError, assert_workspace_not_aliasing_sources
from mimi.glossary.catalog import GlossaryV4Error, compute_tree_sha256
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4, load_active_glossary
from mimi.glossary.units import resolve as resolve_v4_units
from mimi.glossary.validator import validate_tree
from mimi.ops.auto_flow import (
    align_glossary_v4,
    auto_collect_apply,
    auto_start,
    auto_status,
    auto_sync,
    reconcile_drafts,
    run_launcher,
)
from mimi.ops.health import DashboardHealthServer, inspect_dispatch_health
from mimi.ops.manifest import operation_lock
from mimi.ops.manifest import root as ops_root
from mimi.ops.protocol import lock as ops_lock
from mimi.ops.reset import (
    RESET_SCOPES,
    ResetConfirmationError,
    ResetSafetyError,
    execute_reset,
    run_reset_menu,
)
from mimi.ops.wizard import execute as execute_ops
from mimi.ops.wizard import guard_active_dispatch, open_dashboard
from mimi.ops.wizard import register as register_ops
from mimi.progress import ProgressReporter
from mimi.runner.pipeline import run_finish_pipeline, run_full_pipeline
from mimi.skill.cli import execute_skill, register_skill
from mimi.skill.provenance import SkillProvenanceError
from mimi.skill.state import skill_state_path
from mimi.workpack.binding import load_latest_generation_meta, parse_json_unique_object
from mimi.workpack.env_builder import build_translation_environment
from mimi.workpack.importer import import_responses
from mimi.workpack.materialize import (
    ALL_DETERMINISTIC_ORIGINS,
    MaterializationContext,
    materialize_literals,
    materialize_v4_shadow_names,
    materialize_v4_unit_names,
)
from mimi.workpack.splitter import split_workpacks
from mimi.workpack.validator import approve_translations, validate_translation
from mimi.workpack.warning_review import WarningAckError, delete_warning_ack
from mimi.xuat.archiver import (
    InterruptedApplyError,
    list_archive_runs,
    recover_interrupted_apply,
    scan_pending_apply_manifests,
    undo_run,
)
from mimi.xuat.exporter import (
    ExportValidationError,
    build_export_plans,
    compute_managed_orphans,
    export_translations,
)
from mimi.xuat.indexer import index_priconnere_tl, sync_manual_edits
from mimi.xuat.ownership import MANAGED_ROOT, ExportConflictError
from mimi.xuat.patterns import (
    compute_pattern_known_literal_shas,
    load_pattern_rules,
    preflight_pattern_rules,
)
from mimi.xuat.seeder import seed_from_corpus
from mimi.xuat.simulator import diff_effective_maps, simulate_xuat_load

_SNAPSHOT_COMMANDS = frozenset(
    {
        "split",
        "env-init",
        "import",
        "validate",
        "approve",
        "audit",
        "index-tl",
        "seed",
        "import-global",
        "sync-edits",
        "export",
        "effective-map",
        "finish",
        "dispatch",
        "collect",
        "materialize-names",
    }
)
_GLOSSARY_INDEPENDENT_PROFILE_CHECKED_COMMANDS = frozenset({"status"})
_RECOVERY_COMMANDS = frozenset({"undo"})


def _load_v4_glossary(cfg: MimiConfig) -> ActiveGlossaryV4:
    validate_glossary_profile(cfg.glossary_profile)
    return load_active_glossary(
        source_dir=cfg.resolved_glossary_dir,
        cache_dir=cfg.glossary_v4.cache_dir,
        db_path=cfg.derived_db_path,
        pinned_tree_sha256=cfg.glossary_v4.pinned_tree_sha256,
        pinned_revision=cfg.glossary_v4.pinned_revision,
        reports_dir=cfg.reports_dir,
    )


def _run_staged_effective_map(cfg: MimiConfig) -> dict[str, Any]:
    """Run DB-write-free effective-map --staged with stage_manifest.json validation and removals."""
    staged_root = cfg.staging_dir / MANAGED_ROOT
    if not staged_root.is_dir():
        raise FileNotFoundError(f"Staged directory not found: {staged_root}")

    overlay: dict[str, str] = {}
    for fpath in sorted(staged_root.rglob("*.txt")):
        rel = fpath.relative_to(cfg.staging_dir).as_posix()
        overlay[rel] = fpath.read_text(encoding="utf-8-sig", errors="replace")

    remove_rel_paths: set[str] = set()
    sm_warnings: list[str] = []
    sm_path = cfg.staging_dir / "stage_manifest.json"
    if sm_path.is_file():
        sm_data = parse_json_unique_object(sm_path.read_text(encoding="utf-8"), context=str(sm_path))
        if not isinstance(sm_data, dict):
            raise ValueError(f"Invalid stage_manifest.json: expected JSON object ({sm_path})")
        raw_removed = sm_data.get("removed_managed_files")
        raw_filtered = sm_data.get("filtered")
        if not isinstance(raw_removed, list) or not all(type(x) is str for x in raw_removed):
            raise ValueError(
                f"Invalid stage_manifest.json: 'removed_managed_files' must be a list of strings ({sm_path})"
            )
        if type(raw_filtered) is not bool:
            raise ValueError(f"Invalid stage_manifest.json: 'filtered' must be a boolean ({sm_path})")
        remove_rel_paths = set(raw_removed)
        if raw_filtered:
            sm_warnings.append(
                "Stage manifest was generated with --category/--unit filters; orphan removals were not computed."
            )
    else:
        sm_warnings.append(
            f"Missing stage_manifest.json at {sm_path} (legacy stage); orphan removals cannot be verified."
        )

    before = simulate_xuat_load(cfg.tl_text_dir)
    after = simulate_xuat_load(
        cfg.tl_text_dir,
        overlay_files=overlay,
        remove_rel_paths=remove_rel_paths,
    )
    diff = diff_effective_maps(before, after, managed_prefix=f"{MANAGED_ROOT}/")
    diff["warnings"] = sm_warnings
    diff["staged_removals_applied"] = sorted(remove_rel_paths)
    return diff


def _can_encode(text: str, encoding: str) -> bool:
    """Return True if text can be strictly encoded with encoding."""
    try:
        text.encode(encoding)
        return True
    except UnicodeEncodeError:
        return False


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    enc = getattr(sys.stdout, "encoding", None) or "utf-8"
    if as_json:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if not _can_encode(text, enc):
            text = json.dumps(payload, ensure_ascii=True, indent=2)
        print(text)
        return
    for k, v in payload.items():
        if isinstance(v, (dict, list)):
            line = f"{k}: {json.dumps(v, ensure_ascii=False)}"
            if not _can_encode(line, enc):
                line = f"{k}: {json.dumps(v, ensure_ascii=True)}"
        else:
            line = f"{k}: {v}"
        if not _can_encode(line, enc):
            line = line.encode(enc, errors="backslashreplace").decode(enc)
        print(line)


def _parse_csv(val: str | None) -> list[str] | None:
    if not val:
        return None
    parts = [p.strip() for p in val.split(",") if p.strip()]
    return parts or None


def _parse_int_csv(val: str | None) -> list[int] | None:
    parts = _parse_csv(val)
    return [int(p) for p in parts] if parts else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mimi",
        description="Leave-it-to-Mimi: Princess Connect! Re:Dive localization pipeline for PriconneRe-TL",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path, default=None, help="Path to override JSON config")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    parser.add_argument("--derived-db", type=str, default=None, help="Override master_cdb_derived.db path")
    parser.add_argument("--ref-master-db", type=str, default=None, help="Optional read-only master.db path")
    parser.add_argument("--tl-root", type=str, default=None, help="Override PriconneRe-TL root directory")
    parser.add_argument(
        "--glossary-dir",
        "--glossary-path",
        dest="glossary_dir",
        type=str,
        default=None,
        help="Override canonical v4 glossary directory (docs/glossary/)",
    )
    parser.add_argument(
        "--glossary-profile",
        type=str,
        default=None,
        help="Glossary profile to use (sole supported profile: v4-safe-external-1)",
    )
    parser.add_argument("--workspace-db", type=str, default=None, help="Override mimi.db path")

    sub = parser.add_subparsers(dest="command", required=True)

    pilot = sub.add_parser("pilot-boss", help="Read-only boss decomposition and literal preview (JSON)")
    pilot.add_argument("--json", dest="as_json", action="store_true", default=argparse.SUPPRESS)
    pilot.add_argument("--details", action="store_true", help="Include local source spans, evidence and requests")
    pilot.add_argument("--answers", type=Path, action="append", default=[],
                       help="Bound reply JSON file. Repeat to supply repairs for failed or missing requests")

    mine = sub.add_parser("mine-patterns", help="Read-only physical census, pattern families and agent windows")
    mine.add_argument("--json", dest="as_json", action="store_true", default=argparse.SUPPRESS)
    mine.add_argument("--workers", type=int, default=1, help="Contiguous workers per control lane")
    mine.add_argument("--limit", type=int, help="Optional ordinary splitter limit before deferral")

    p_ext = sub.add_parser("extract", help="Extract translatable text from master_cdb_derived.db into mimi.db")
    p_ext.add_argument("--copy-snapshot", action="store_true", help="Copy DB to temp dir before reading")

    sub.add_parser("index-tl", help="Index PriconneRe-TL Text/ with 3-state ownership awareness")
    p_sync = sub.add_parser("sync-edits", help="Import manual human edits from Mimi-managed files back into mimi.db")
    p_sync.add_argument(
        "--ack-warnings",
        action="store_true",
        help="Acknowledge v3 Gate 5 enforce='warning' soft flags with a drift-detecting local fingerprint",
    )
    p_sync.add_argument(
        "--ack-reason",
        type=str,
        default="Acknowledged via sync-edits --ack-warnings",
        help="Optional reason stored with warning acknowledgements",
    )
    sub.add_parser("seed", help="Conservatively seed UNTRANSLATED entries from PriconneRe-TL")
    p_igl = sub.add_parser(
        "import-global",
        help="Import Global MasterDB EN rows as canonical REVIEWED translations (swap + Global fallback)",
    )
    p_igl.add_argument("--global-en-db", type=str, default=None, help="Override Global EN master.db path")
    p_igl.add_argument("--global-jp-ref-db", type=str, default=None, help="Optional same-era JP reference master.db path")
    p_igl.add_argument("--source-tag", type=str, default=None, help="Override attribution tag (e.g. global_master.db_20230330)")
    p_igl.add_argument("--include-event-story-titles", action="store_true", help="Include event_story_detail.title")
    p_igl.add_argument("--no-propagate-shared-keys", action="store_true", help="Do not propagate across key_collapsed_sha siblings")
    p_igl.add_argument("--allow-semantic-drift", action="store_true", help="Import rows even when JP text semantically drifted")
    p_igl.add_argument("--force-overwrite-protected", action="store_true", help="Legacy compatibility flag; authoritative translations remain protected")
    p_igl.add_argument("--dry-run", action="store_true", help="Preview and write reports without mutating mimi.db")
    p_igl.add_argument("--copy-snapshot", action="store_true", help="Copy source DB(s) to temp dir before reading")
    sub.add_parser("status", help="Show workspace, migration, archive, and translation status")

    p_split = sub.add_parser("split", help="Split target entries into deduplicated JSON workpacks + Web AI .prompt.md files")
    p_split.add_argument("--category", type=str, default=None, help="Comma-separated categories (e.g. Skills,HomeScreen)")
    p_split.add_argument("--unit", type=str, default=None, help="Comma-separated unit IDs")
    p_split.add_argument("--status", type=str, default=None, help="Comma-separated statuses (default: UNTRANSLATED,STALE,FLAGGED)")
    p_split.add_argument("--limit", type=int, default=None, help="Maximum entries to pack (applied after sibling grouping)")
    p_split.add_argument("--max-entries", type=int, default=None, help="Max entries per batch")
    p_split.add_argument("--max-terms", type=int, default=None, help="Max matched glossary terms per batch")
    p_split.add_argument("--clean-stale", action="store_true", help="Prune VALIDATED stale workpack files")
    p_split.add_argument(
        "--include-skill-action-regex",
        action="store_true",
        help="Opt in to packing skill_action_regex template entries (disabled by default)",
    )

    sub.add_parser("env-init", help="Generate self-contained workspace/ (AGENTS.md, GEMINI.md, rules, glossary, prompts)")

    p_imp = sub.add_parser("import", help="Import JSON/Markdown responses from workspace/responses/ with 7-Gate validation")
    p_imp.add_argument("--responses-dir", type=Path, default=None)
    p_imp.add_argument("--origin", type=str, default="web_ai")
    p_imp.add_argument("--promote-clean", action="store_true", help="Mark clean passing entries as REVIEWED")
    p_imp.add_argument(
        "--require-complete",
        action="store_true",
        help="Reject partial packs and abort with zero DB writes on any parse/drift/membership error",
    )
    p_imp.add_argument(
        "--latest-generation",
        action="store_true",
        help="Scope import to the latest split generation's workpack IDs (ignores older response files)",
    )

    p_val = sub.add_parser("validate", help="Re-run 7-Gate validation on existing translations in mimi.db")
    p_val.add_argument("--status", type=str, default="DRAFT,REVIEWED,FLAGGED")

    p_app = sub.add_parser("approve", help="Validate and promote REVIEWED (or DRAFT) entries to APPROVED")
    p_app.add_argument("--category", type=str, default=None)
    p_app.add_argument(
        "--entry-id",
        action="append",
        dest="entry_ids",
        default=None,
        help="Optional entry_id filter (repeatable or comma-separated)",
    )
    p_app.add_argument("--include-draft", action="store_true")
    p_app.add_argument(
        "--ack-warnings",
        action="store_true",
        help="Acknowledge v3 Gate 5 enforce='warning' soft flags with a drift-detecting local fingerprint",
    )
    p_app.add_argument(
        "--ack-reason",
        type=str,
        default="Acknowledged via approve --ack-warnings",
        help="Optional reason stored with warning acknowledgements",
    )

    p_exp = sub.add_parser("export", help="Export XUAT .txt files under Text/0_MasterDB/ (non-mutating default on unmanaged files)")
    p_exp.add_argument("--min-status", type=str, default="REVIEWED", choices=["SEEDED", "DRAFT", "REVIEWED", "APPROVED"])
    p_exp.add_argument("--category", type=str, default=None, help="Filter categories (staging / dry-run only)")
    p_exp.add_argument("--unit", type=str, default=None, help="Filter unit IDs (staging / dry-run only)")
    p_exp.add_argument("--apply", action="store_true", help="Write full Text/0_MasterDB/ tree into PriconneRe-TL/Text/")
    p_exp.add_argument("--stage", action="store_true", help="Write staged Text/0_MasterDB/ tree into out/xuat/")
    p_exp.add_argument("--dry-run", action="store_true", help="Preview plan without writing any files")
    p_exp.add_argument("--isolate-defects", action="store_true", help="Omit defective keys and report isolations")
    p_exp.add_argument("--force", action="store_true", help="Overwrite Mimi-managed files even if manually edited")
    p_exp.add_argument(
        "--reconcile-missing",
        action="store_true",
        help="Re-materialize missing Mimi-managed files on disk without bypassing modified-file protection",
    )
    p_exp.add_argument(
        "--retire-duplicates",
        type=str,
        default="none",
        choices=["none", "identical", "all"],
        help="Opt-in duplicate retirement on unmanaged files (default: none)",
    )
    p_exp.add_argument("--allow-vertical-wrap", action="store_true", help="Allow \\n? in skill_action regexes")
    p_exp.add_argument("--verify-dotnet", action="store_true", help="Verify generated regexes with .NET Regex")
    p_exp.add_argument(
        "--include-skill-action-regex",
        action="store_true",
        help="Opt in to exporting single-row skill_action_regex rules (disabled by default)",
    )

    p_eff = sub.add_parser("effective-map", help="Simulate Kevga XUAT 5.2 load order and diff effective translations")
    p_eff.add_argument("--staged", action="store_true", help="Overlay staged out/xuat/0_MasterDB/ files")
    p_eff.add_argument("--min-status", type=str, default="REVIEWED", choices=["SEEDED", "DRAFT", "REVIEWED", "APPROVED"])
    p_eff.add_argument(
        "--include-skill-action-regex",
        action="store_true",
        help="Opt in to including skill_action_regex rules when simulating without --staged",
    )

    p_undo = sub.add_parser("undo", help="Revert an export/retirement run (LIFO), recover an interrupted apply, or restore one file")
    p_undo.add_argument("--list", action="store_true", dest="list_runs", help="List recorded archive/export runs and pending interrupted runs")
    p_undo.add_argument("--latest", action="store_true", help="Undo the latest active run")
    p_undo.add_argument("--recover", action="store_true", help="Deterministically roll back an interrupted apply manifest (2-hash verified)")
    p_undo.add_argument("--dry-run", action="store_true", help="Preview --recover actions without mutating disk, DB, or manifest")
    p_undo.add_argument("--run-id", type=str, default=None, help="Specific run_id to undo or recover")
    p_undo.add_argument("--file", type=str, default=None, dest="target_file", help="Selectively restore one relative file")
    p_undo.add_argument("--force", action="store_true", help="Bypass LIFO and destination hash / external-drift guards")

    p_aud = sub.add_parser("audit", help="Run read-only audit on PriconneRe-TL Text/")
    p_aud.add_argument("--out-dir", type=Path, default=None)
    p_aud.add_argument("--emit-fix-workpacks", action="store_true")
    from mimi.repair.service import register
    register(p_aud, sub.add_parser("repair", help="Review, preview or apply a bound repair wave"))

    p_bc = sub.add_parser(
        "audit-boss-coverage",
        help="Read-only boss description, enemy skill, Shadow name, and legacy regex retirement audit",
    )
    p_bc.add_argument("--out-dir", type=Path, default=None)

    sub.add_parser(
        "validate-glossary",
        help="Validate canonical v4 docs/glossary/ (manifest + 9 domains) and live master_cdb_derived.db resolution",
    )

    p_run = sub.add_parser("run", help="One-click $0-budget pipeline (prepare | agent-cli)")
    p_run.add_argument("--backend", type=str, default="prepare", choices=["prepare", "agent-cli"])
    p_run.add_argument("--category", type=str, default=None)
    p_run.add_argument("--unit", type=str, default=None)
    p_run.add_argument("--limit", type=int, default=None)
    p_run.add_argument("--apply", action="store_true")
    p_run.add_argument("--copy-snapshot", action="store_true")
    p_run.add_argument("--agent-cmd", type=str, default=None)
    p_run.add_argument(
        "--retire-duplicates",
        type=str,
        default="none",
        choices=["none", "identical", "all"],
    )
    p_run.add_argument(
        "--include-skill-action-regex",
        action="store_true",
        help="Opt in to skill_action_regex workpacks and export (disabled by default)",
    )

    p_fin = sub.add_parser("finish", help="Finish Web AI workflow: import -> export -> audit")
    p_fin.add_argument("--responses-dir", type=Path, default=None)
    p_fin.add_argument("--category", type=str, default=None)
    p_fin.add_argument("--apply", action="store_true")
    p_fin.add_argument(
        "--retire-duplicates",
        type=str,
        default="none",
        choices=["none", "identical", "all"],
    )
    p_fin.add_argument(
        "--include-skill-action-regex",
        action="store_true",
        help="Opt in to exporting skill_action_regex rules (disabled by default)",
    )

    p_launch = sub.add_parser("launcher", help="Streamlined mimi.bat auto-sync, Click-and-Apply & Reset launcher")
    p_launch.add_argument(
        "--no-kyouka-update",
        action="store_true",
        help="Skip optional Kyouka headless MasterDB update check on launcher startup",
    )

    p_reset = sub.add_parser(
        "reset",
        help="Hard Delete / Reset local workspace DB, worker jobs, 0_MasterDB, or all",
    )
    p_reset.add_argument(
        "--scope",
        choices=list(RESET_SCOPES),
        default=None,
        help="Reset scope: db | jobs | masterdb | all (omit for interactive menu in TTY)",
    )
    p_reset.add_argument(
        "--yes",
        action="store_true",
        help="Confirm destructive scopes (masterdb, all) without prompting (required in non-interactive mode)",
    )
    p_reset.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview resolved paths and DB cleanup actions without deleting anything",
    )
    p_reset.add_argument(
        "--include-skill-state",
        action="store_true",
        help="With --scope db, also delete data/skill_effects/state.json",
    )

    p_async = sub.add_parser("auto-sync", help="Auto-sync MasterDB delta (ordinary + skills) with zero unmanaged reads")
    p_async.add_argument("--copy-snapshot", action="store_true")
    p_async_k = p_async.add_mutually_exclusive_group()
    p_async_k.add_argument(
        "--no-kyouka-update",
        action="store_true",
        help="Skip optional Kyouka headless MasterDB update check",
    )
    p_async_k.add_argument(
        "--force-kyouka-update",
        action="store_true",
        help="Force Kyouka headless MasterDB update (--force) unless an active dispatch is open",
    )

    retry = sub.add_parser("retry-isolated", help="Reconcile and retry open isolation cases")
    retry.add_argument("--mode", choices=("agent", "zip", "github", "hybrid"), default="agent")
    retry.add_argument("--category")
    retry.add_argument("--max-packs", type=int)
    retry.add_argument("--dry-run", action="store_true")
    retry.add_argument("--no-open", action="store_true")

    p_astart = sub.add_parser("auto-start", help="Pack remaining unified delta (full backlog by default) and open HTML dashboard")
    p_astart.add_argument("--mode", required=True, choices=["agent", "zip", "github", "hybrid"])
    p_astart.add_argument("--only", choices=["ordinary", "skill"], default=None)
    p_astart.add_argument("--category", type=str, default=None)
    p_astart.add_argument("--unit", type=str, default=None)
    p_astart.add_argument("--max-packs", type=int, default=None, help="Opt-in pack count cap")
    p_astart.add_argument("--workers", type=int, default=None, help="Opt-in worker split count (agent mode; default: 1 unbounded job)")
    p_astart.add_argument("--batches", type=int, default=None, help="Opt-in parent Agent batch cap (hybrid mode; default: full backlog)")
    p_astart.add_argument("--lanes", type=str, default=None, help="Comma-separated hybrid lanes (agent,zip,github)")
    p_astart.add_argument(
        "--unlimited",
        action="store_true",
        help="Override any configured workers_per_wave/batches_per_wave/auto_batch_packs cap and pack 100% of pending work",
    )
    p_astart.add_argument("--no-open", action="store_true", help="Do not auto-open browser dashboard")

    p_astat = sub.add_parser("auto-status", help="Refresh static worker_dashboard.html health snapshot")
    p_astat.add_argument("--open", action="store_true", help="Open worker_dashboard.html in browser")

    p_dash = sub.add_parser(
        "dashboard",
        help="Inspect dispatch health, refresh static dashboard, or serve live loopback health UI",
    )
    p_dash.add_argument("--serve", action="store_true", help="Run read-only 127.0.0.1 live health server")
    p_dash.add_argument("--open", action="store_true", help="Open dashboard in browser")
    p_dash.add_argument(
        "--port",
        type=int,
        default=0,
        help="Loopback port for --serve (default: 0 ephemeral)",
    )
    p_dash.add_argument("--github", action="store_true", help="Include opt-in GitHub PR check")

    p_aca = sub.add_parser(
        "auto-collect-apply",
        help="Collect worker outputs incrementally, auto-promote, and apply to 0_MasterDB/",
    )
    p_aca.add_argument(
        "--dispatch-id",
        type=str,
        default=None,
        help="Fail closed if the active dispatch ID does not match",
    )
    p_aca.add_argument(
        "--worker",
        type=str,
        default=None,
        help="Scope collection to a single worker segment (wXX) or parent batch (bXX)",
    )
    p_aca.add_argument(
        "--lane",
        choices=["agent", "zip", "github"],
        default=None,
        help="Optional lane filter for hybrid collection",
    )
    p_aca.add_argument(
        "--finalize-partial",
        action="store_true",
        help="Recover partial/held entries and close an open multi-worker or hybrid wave",
    )
    p_aca.add_argument(
        "--force",
        action="store_true",
        help="Overwrite modified managed destinations with the normal apply backup",
    )
    p_aca.add_argument(
        "--reconcile-missing",
        action="store_true",
        help="Re-materialize missing Mimi-managed files on disk without bypassing modified-file protection",
    )
    sub.add_parser("materialize-names", help="Materialize clean v4 resolved deterministic unit names as REVIEWED")

    p_rd = sub.add_parser(
        "reconcile-drafts",
        help="Re-validate existing DRAFT rows under fixed name/unc rules and promote clean rows to REVIEWED",
    )
    p_rd.add_argument("--dry-run", action="store_true", help="Preview promotions without mutating mimi.db")

    p_ag = sub.add_parser(
        "align-glossary-v4",
        help="Deterministically align non-APPROVED/non-human exact-match rows to canonical Glossary v4 spellings",
    )
    p_ag.add_argument("--dry-run", action="store_true", help="Preview alignments without mutating mimi.db")

    p_pr = sub.add_parser(
        "prune-db",
        help="Prune closed historical workpack generations from mimi.db to reclaim disk space",
    )
    p_pr.add_argument("--keep-generations", type=int, default=2, help="Number of latest generations to keep (default: 2)")
    p_pr.add_argument("--dry-run", action="store_true", help="Preview rows to prune without deleting")
    p_pr.add_argument("--vacuum", action="store_true", help="Run WAL checkpoint and SQLite VACUUM after pruning")

    register_ops(sub)
    register_skill(sub)
    return parser


def _load_cfg_from_args(args: argparse.Namespace) -> MimiConfig:
    overrides: dict[str, Any] = {}
    if args.derived_db:
        overrides["derived_db_path"] = args.derived_db
    if args.ref_master_db:
        overrides["ref_master_db_path"] = args.ref_master_db
    if args.tl_root:
        overrides["priconne_tl_root"] = args.tl_root
    if args.glossary_dir:
        overrides["glossary_dir"] = args.glossary_dir
    if args.glossary_profile is not None:
        overrides["glossary_profile"] = args.glossary_profile
    if args.workspace_db:
        overrides["workspace_db_path"] = args.workspace_db
    if getattr(args, "agent_cmd", None):
        overrides.setdefault("runner", {})["agent_cli_cmd"] = args.agent_cmd
    if getattr(args, "max_entries", None) is not None:
        overrides.setdefault("split", {})["max_entries_per_batch"] = args.max_entries
    if getattr(args, "max_terms", None) is not None:
        overrides.setdefault("split", {})["max_terms_per_batch"] = args.max_terms
    if getattr(args, "global_en_db", None):
        overrides.setdefault("global_masterdb", {})["en_db_path"] = args.global_en_db
    if getattr(args, "global_jp_ref_db", None):
        overrides.setdefault("global_masterdb", {})["jp_ref_db_path"] = args.global_jp_ref_db
    if getattr(args, "source_tag", None) is not None:
        overrides.setdefault("global_masterdb", {})["source_tag"] = args.source_tag
    return load_config(config_path=args.config, overrides=overrides)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = _load_cfg_from_args(args)
        cmd = args.command
        if cmd == "repair" or (cmd == "audit" and (args.full or args.previous)):
            from mimi.repair.service import execute
            _emit(execute(cfg, args), as_json=args.as_json)
            return 0

        if cmd == "pilot-boss":
            from mimi.ops.boss_pilot import pilot_boss
            from mimi.workpack.binding import parse_json_unique_object

            envelopes = [parse_json_unique_object(p.read_text(encoding="utf-8-sig"), context="boss replies")
                         for p in args.answers]
            report = pilot_boss(cfg, details=args.details, envelopes=envelopes)
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8")
            json.dump(report, sys.stdout, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            print()
            return 0

        if cmd == "mine-patterns":
            from mimi.ops.mine_patterns import markdown, mine_patterns

            report = mine_patterns(cfg, workers=args.workers, limit=args.limit)
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8")
            if args.as_json:
                json.dump(report, sys.stdout, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                print()
            else:
                for line in markdown(report):
                    print(line)
            return 0

        if cmd == "launcher":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            return run_launcher(cfg, check_kyouka=not bool(args.no_kyouka_update))

        if cmd == "reset":
            if args.scope is None:
                if args.as_json or not sys.stdin.isatty():
                    _emit(
                        {
                            "error": "RESET_SCOPE_REQUIRED",
                            "message": (
                                "Specify --scope {db,jobs,masterdb,all} when running non-interactively "
                                "or with --json."
                            ),
                        },
                        as_json=args.as_json,
                    )
                    return 2
                menu_res = run_reset_menu(cfg)
                if menu_res is None or menu_res.cancelled or menu_res.ok:
                    return 0
                return 5
            res = execute_reset(
                cfg,
                args.scope,
                dry_run=args.dry_run,
                yes=args.yes,
                include_skill_state=args.include_skill_state,
                interactive=(not args.as_json and sys.stdin.isatty()),
            )
            _emit(res.to_dict(), as_json=args.as_json)
            if res.errors:
                return 5
            return 0

        if cmd == "auto-sync":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            prog = ProgressReporter(enabled=False) if args.as_json else ProgressReporter()
            res = auto_sync(
                cfg,
                copy_snapshot=args.copy_snapshot,
                check_kyouka=not bool(args.no_kyouka_update),
                force_kyouka=bool(args.force_kyouka_update),
                progress=prog,
            )
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "retry-isolated":
            from mimi.ops.retry_isolated import retry_isolated

            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            res = retry_isolated(
                cfg, mode=args.mode, categories=_parse_csv(args.category), max_packs=args.max_packs,
                dry_run=args.dry_run, open_browser=not args.no_open,
                progress=ProgressReporter(enabled=not args.as_json),
            )
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "auto-start":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            prog = ProgressReporter(enabled=False) if args.as_json else ProgressReporter()
            res = auto_start(
                cfg,
                mode=args.mode,
                only=args.only,
                categories=_parse_csv(args.category),
                unit_ids=_parse_int_csv(args.unit),
                max_packs=args.max_packs,
                workers=args.workers,
                batches=args.batches,
                lanes=_parse_csv(args.lanes),
                unlimited=bool(args.unlimited),
                open_browser=not args.no_open,
                progress=prog,
            )
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "auto-status":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            res = auto_status(cfg, open_browser=bool(args.open))
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "dashboard":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            if not (0 <= int(args.port) <= 65535):
                raise ValueError(f"Port must be in 0..65535, got {args.port!r}")
            if args.serve:
                with DashboardHealthServer(cfg, port=int(args.port)) as server:
                    if args.open:
                        open_dashboard(
                            ops_root(cfg) / "worker_dashboard.html",
                            True,
                            url=server.url,
                        )
                    print(
                        f"Live dashboard server: {server.url} (read-only). Press Ctrl+C to stop.",
                        flush=True,
                    )
                    try:
                        while server.is_running:
                            time.sleep(0.25)
                    except KeyboardInterrupt:
                        print("\nDashboard server stopped.", flush=True)
                return 0
            if args.open or not args.as_json:
                stat_res = auto_status(
                    cfg,
                    open_browser=bool(args.open),
                    check_github=bool(args.github),
                )
                payload = stat_res.get("health") or stat_res
            else:
                payload = inspect_dispatch_health(cfg, check_github=bool(args.github))
            _emit(payload, as_json=args.as_json)
            return 0

        if cmd == "auto-collect-apply":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            prog = ProgressReporter(enabled=False) if args.as_json else ProgressReporter()
            res = auto_collect_apply(
                cfg,
                dispatch_id=args.dispatch_id,
                worker_id=args.worker,
                lane=args.lane,
                finalize_partial=bool(args.finalize_partial),
                reconcile_missing=args.reconcile_missing,
                force_overwrite_manual=args.force,
                progress=prog,
            )
            _emit(res, as_json=args.as_json)
            if res.get("next_action") and not args.as_json:
                print(res["next_action"])
            app = res.get("applied") or {}
            if app and not args.as_json:
                print(f"Exported {app['exported_entries']} | Auto-repaired {app['auto_repaired']} | "
                      f"Isolated/Skipped {app['isolated_count']}")
            if app.get("outcome") == "blocked":
                return 5
            col = res.get("collected")
            if col is not None and (
                col.get("exit_code", 0) != 0
                or bool(col.get("errors"))
                or bool(col.get("skill_errors"))
            ):
                return 5
            return 0

        if cmd == "reconcile-drafts":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            res = reconcile_drafts(cfg, dry_run=bool(args.dry_run))
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "align-glossary-v4":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            res = align_glossary_v4(cfg, dry_run=bool(args.dry_run))
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "prune-db":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            if not args.dry_run:
                guard_active_dispatch(cfg)
            with ops_lock(operation_lock(cfg), wait_seconds=30.0):
                if not args.dry_run:
                    guard_active_dispatch(cfg)
                with WorkspaceStore(cfg.workspace_db_path) as store:
                    res = prune_old_workpack_generations(
                        store,
                        keep_generations=int(args.keep_generations),
                        dry_run=bool(args.dry_run),
                        vacuum=bool(args.vacuum),
                    )
            _emit(res, as_json=args.as_json)
            return 0

        if cmd == "audit-boss-coverage":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            out_dir = args.out_dir or cfg.reports_dir
            if cfg.workspace_db_path.is_file():
                with open_workspace_readonly(cfg.workspace_db_path) as ro_conn:
                    rep = audit_boss_coverage(
                        ro_conn=ro_conn,
                        tl_text_dir=cfg.tl_text_dir,
                        tl_config_ini=cfg.tl_config_ini,
                    )
            else:
                rep = audit_boss_coverage(
                    ro_conn=None,
                    tl_text_dir=cfg.tl_text_dir,
                    tl_config_ini=cfg.tl_config_ini,
                )
            jpath, mpath = write_boss_coverage_reports(rep, out_dir)
            _emit(
                {
                    **rep,
                    "json_report": str(jpath),
                    "md_report": str(mpath),
                },
                as_json=args.as_json,
            )
            return 0

        if cmd == "validate-glossary":
            validate_glossary_profile(cfg.glossary_profile)
            gdir = cfg.resolved_glossary_dir
            _data, errors, warnings = validate_tree(gdir)
            tree_sha, _ = compute_tree_sha256(gdir)
            issues = [*errors, *warnings]
            payload: dict[str, Any] = {
                "ok": len(errors) == 0,
                "profile": GLOSSARY_PROFILE_V4,
                "glossary_dir": str(gdir),
                "tree_sha256": tree_sha,
                "issue_count": len(issues),
                "issues": issues,
            }
            if cfg.derived_db_path.is_file() and not errors:
                snap = resolve_v4_units(cfg.derived_db_path, gdir)
                payload["resolved_units"] = {
                    "snapshot_sha256": snap.snapshot_sha256,
                    "db_sha256": snap.db_sha256,
                    "total_units": len(snap.units),
                    "comment_sources": len(snap.comment_sources),
                    "comment_members": len(snap.comment_members),
                    "unresolved_count": (
                        len(snap.unresolved_sources)
                        + len(snap.unresolved_dialogue)
                        + len(snap.unresolved_targets)
                    ),
                }
            _emit(payload, as_json=args.as_json)
            return 0 if payload["ok"] else 5

        if cmd == "skill":
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )
            code, payload = execute_skill(cfg, args)
            _emit(payload, as_json=args.as_json)
            return code

        if cmd in ("dispatch", "collect"):
            assert_workspace_not_aliasing_sources(
                cfg.workspace_db_path,
                (cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir),
            )

            def load_ops_glossary() -> ActiveGlossaryV4:
                return _load_v4_glossary(cfg)

            try:
                code, payload = execute_ops(cfg, args, glossary_loader=load_ops_glossary)
            except (GlossaryProfileError, GlossaryV4Error, DatabaseSafetyError):
                raise
            except (ValueError, OSError, KeyError, TypeError, EOFError) as exc:
                _emit({"error": "OPS_BLOCKED", "message": str(exc)}, as_json=args.as_json)
                return 5
            _emit(payload, as_json=args.as_json)
            return code

        preloaded_v4: ActiveGlossaryV4 | None = None
        if cmd in ("extract", "run") or cmd in _SNAPSHOT_COMMANDS:
            preloaded_v4 = _load_v4_glossary(cfg)
        elif cmd in _GLOSSARY_INDEPENDENT_PROFILE_CHECKED_COMMANDS:
            validate_glossary_profile(cfg.glossary_profile)
        elif cmd in _RECOVERY_COMMANDS:
            if args.recover and args.target_file:
                parser.error("--recover cannot be combined with --file")
            if args.recover and args.list_runs:
                parser.error("--recover cannot be combined with --list")
            if args.dry_run and not args.recover:
                parser.error("--dry-run is only supported with --recover")
        else:
            return 2

        # Guard before opening WorkspaceStore, which immediately enables WAL and runs migrations.
        assert_workspace_not_aliasing_sources(
            cfg.workspace_db_path,
            (
                cfg.derived_db_path,
                cfg.ref_master_db_path,
                cfg.resolved_glossary_dir,
                cfg.global_masterdb.en_db_path,
                cfg.global_masterdb.jp_ref_db_path,
            ),
        )

        # Strictly read-only pre-WorkspaceStore snapshot profile check (zero DB creation/byte mutation).
        if cmd == "run" and preloaded_v4 is not None and cfg.workspace_db_path.is_file():
            require_workspace_snapshot_profile_readonly(
                cfg.workspace_db_path,
                expected_profile=GLOSSARY_PROFILE_V4,
                operation=cmd,
                expected_glossary_sha256=None,
                require_snapshot=False,
            )
        elif cmd in _SNAPSHOT_COMMANDS and preloaded_v4 is not None:
            # audit is completely DB-write-free (works standalone when workspace DB is absent).
            if cmd == "audit":
                out_dir = args.out_dir or cfg.reports_dir
                if cfg.workspace_db_path.is_file():
                    require_workspace_snapshot_profile_readonly(
                        cfg.workspace_db_path,
                        expected_profile=GLOSSARY_PROFILE_V4,
                        operation=cmd,
                        expected_glossary_sha256=preloaded_v4.tree_sha256,
                        require_snapshot=True,
                    )
                    with open_workspace_readonly(cfg.workspace_db_path) as ro_conn:
                        rep = audit_priconnere_tl(
                            tl_text_dir=cfg.tl_text_dir,
                            glossary=preloaded_v4,
                            val_config=cfg.validation,
                            store=None,
                            ro_conn=ro_conn,
                        )
                else:
                    rep = audit_priconnere_tl(
                        tl_text_dir=cfg.tl_text_dir,
                        glossary=preloaded_v4,
                        val_config=cfg.validation,
                        store=None,
                        ro_conn=None,
                    )
                jpath, mpath = write_audit_reports(rep, out_dir)
                payload = {
                    "json_report": str(jpath),
                    "md_report": str(mpath),
                    "files_scanned": rep.files_scanned,
                    "entries_scanned": rep.entries_scanned,
                    "counts_by_severity": rep.counts_by_severity,
                    "counts_by_category": rep.counts_by_category,
                }
                if args.emit_fix_workpacks:
                    payload["fix_workpacks"] = emit_audit_fix_workpacks(rep, cfg.workpack_dir)
                _emit(payload, as_json=args.as_json)
                return 0

            if not cfg.workspace_db_path.is_file():
                raise GlossaryProfileError(
                    f"Operation {cmd!r} under profile {GLOSSARY_PROFILE_V4!r} requires an extracted "
                    f"workspace database at {cfg.workspace_db_path} (run 'extract' or 'auto-sync' first)"
                )
            require_workspace_snapshot_profile_readonly(
                cfg.workspace_db_path,
                expected_profile=GLOSSARY_PROFILE_V4,
                operation=cmd,
                expected_glossary_sha256=preloaded_v4.tree_sha256,
                require_snapshot=True,
            )
            if cmd == "env-init":
                res = build_translation_environment(
                    workpack_dir=cfg.workpack_dir,
                    priconne_tl_root=cfg.priconne_tl_root,
                    glossary=preloaded_v4,
                )
                _emit(res, as_json=args.as_json)
                return 0
            if cmd == "effective-map" and args.staged:
                _emit(_run_staged_effective_map(cfg), as_json=args.as_json)
                return 0

        if cmd == "effective-map" and args.staged:
            _emit(_run_staged_effective_map(cfg), as_json=args.as_json)
            return 0

        with ExitStack() as stack:
            if cmd in {"extract", "split", "run", "finish", "import", "undo"} or (
                cmd == "export" and (args.apply or args.stage)
            ) or (cmd == "import-global" and not args.dry_run):
                try:
                    stack.enter_context(ops_lock(operation_lock(cfg)))
                    guard_active_dispatch(cfg, output=cmd in {"export", "run", "finish"})
                except (ValueError, OSError) as exc:
                    _emit({"error": "OPS_BLOCKED", "message": str(exc)}, as_json=args.as_json)
                    return 5
            store = stack.enter_context(WorkspaceStore(cfg.workspace_db_path))
            if cmd == "run" and preloaded_v4 is not None:
                require_workspace_snapshot_profile(
                    store,
                    expected_profile=GLOSSARY_PROFILE_V4,
                    operation=cmd,
                    expected_glossary_sha256=None,
                    require_snapshot=False,
                )
            elif cmd in _SNAPSHOT_COMMANDS and preloaded_v4 is not None:
                require_workspace_snapshot_profile(
                    store,
                    expected_profile=GLOSSARY_PROFILE_V4,
                    operation=cmd,
                    expected_glossary_sha256=preloaded_v4.tree_sha256,
                    require_snapshot=True,
                )

            if cmd == "extract":
                assert preloaded_v4 is not None
                res = extract_derived_db(
                    store=store,
                    derived_db_path=cfg.derived_db_path,
                    schema_path=cfg.extraction_schema_path,
                    glossary=preloaded_v4,
                    ref_master_db_path=cfg.ref_master_db_path,
                    reports_dir=cfg.reports_dir,
                    copy_snapshot=args.copy_snapshot,
                    glossary_path=cfg.resolved_glossary_dir,
                )
                _emit(res.to_dict(), as_json=args.as_json)
                return 0

            if cmd == "index-tl":
                res = index_priconnere_tl(
                    store=store,
                    tl_text_dir=cfg.tl_text_dir,
                    tl_config_ini=cfg.tl_config_ini,
                )
                _emit(res.to_dict(), as_json=args.as_json)
                return 0

            if cmd == "sync-edits":
                assert preloaded_v4 is not None
                res = sync_manual_edits(
                    store=store,
                    newline_strip=cfg.newline_strip,
                    tl_text_dir=cfg.tl_text_dir,
                    glossary=preloaded_v4,
                    val_config=cfg.validation,
                    ack_warnings=args.ack_warnings,
                    ack_reason=args.ack_reason,
                    archive_dir=cfg.archive_dir,
                )
                _emit(res, as_json=args.as_json)
                return 0 if res.get("files_blocked", 0) == 0 else 5

            if cmd == "seed":
                assert preloaded_v4 is not None
                res = seed_from_corpus(store, glossary=preloaded_v4, newline_strip=cfg.newline_strip)
                _emit(res.to_dict(), as_json=args.as_json)
                return 0

            if cmd == "import-global":
                assert preloaded_v4 is not None
                en_db_path = cfg.global_masterdb.en_db_path
                if en_db_path is None:
                    raise ValueError(
                        "Global EN MasterDB path not configured (set --global-en-db, MIMI_GLOBAL_EN_DB, or global_masterdb.en_db_path)"
                    )
                excl = list(cfg.global_masterdb.exclude_fields)
                if args.include_event_story_titles:
                    excl = [f for f in excl if f != "event_story_detail.title"]
                res = import_global_masterdb(
                    store=store,
                    en_db_path=en_db_path,
                    schema_path=cfg.extraction_schema_path,
                    glossary=preloaded_v4,
                    jp_ref_db_path=cfg.global_masterdb.jp_ref_db_path,
                    source_tag=cfg.global_masterdb.source_tag,
                    exclude_fields=excl,
                    exclude_entries=cfg.global_masterdb.exclude_entries,
                    propagate_shared_keys=cfg.global_masterdb.propagate_shared_keys and not args.no_propagate_shared_keys,
                    skip_semantic_drift=cfg.global_masterdb.skip_semantic_drift and not args.allow_semantic_drift,
                    force_overwrite_protected=args.force_overwrite_protected,
                    newline_strip=cfg.newline_strip,
                    reports_dir=cfg.reports_dir,
                    dry_run=args.dry_run,
                    copy_snapshot=args.copy_snapshot,
                )
                _emit(res.to_dict(), as_json=args.as_json)
                return 0

            if cmd == "materialize-names":
                snap = store.latest_snapshot()
                if snap is None:
                    raise RuntimeError("No snapshot found in workspace DB (run 'extract' first)")
                sid = int(snap["snapshot_id"])
                ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=preloaded_v4)
                mat_res = materialize_v4_unit_names(store, snapshot_id=sid, ctx=ctx)
                shadow_res = materialize_v4_shadow_names(store, snapshot_id=sid, ctx=ctx)
                payload = mat_res.to_dict()
                payload["shadow_names"] = shadow_res.to_dict()
                payload["literals"] = materialize_literals(store, snapshot_id=sid, ctx=ctx).to_dict()
                _emit(payload, as_json=args.as_json)
                return 0

            if cmd == "status":
                rules = load_pattern_rules(cfg.pattern_rules_path)
                covered_ids: set[str] = set()
                if rules:
                    known_shas = compute_pattern_known_literal_shas(
                        store.conn,
                        allowed_statuses=("REVIEWED", "APPROVED"),
                        newline_strip=cfg.newline_strip,
                    )
                    pf = preflight_pattern_rules(store=store, rules=rules, known_literal_shas=known_shas,
                                                 newline_strip=cfg.newline_strip)
                    covered_ids = set(pf.covered_entry_ids.keys())
                _emit(store.get_status_summary(covered_entry_ids=covered_ids), as_json=args.as_json)
                return 0

            if cmd == "split":
                assert preloaded_v4 is not None
                res = split_workpacks(
                    store=store,
                    workpack_dir=cfg.workpack_dir,
                    glossary=preloaded_v4,
                    split_config=cfg.split, newline_strip=cfg.newline_strip,
                    statuses=_parse_csv(args.status),
                    categories=_parse_csv(args.category),
                    unit_ids=_parse_int_csv(args.unit),
                    limit=args.limit,
                    pattern_rules_path=cfg.pattern_rules_path,
                    clean_stale=args.clean_stale,
                    include_skill_action_regex=args.include_skill_action_regex,
                    include_skill_action_literals=cfg.include_skill_action_literals,
                )
                _emit(res.to_dict(), as_json=args.as_json)
                return 0

            if cmd == "import":
                assert preloaded_v4 is not None
                expected_packs: set[str] | None = None
                if args.latest_generation:
                    latest_gen = load_latest_generation_meta(store.conn)
                    if latest_gen is None or not latest_gen["workpack_ids"]:
                        raise RuntimeError("No workpacks recorded in meta['workpack_latest_generation']")
                    expected_packs = set(latest_gen["workpack_ids"])
                res = import_responses(
                    store=store,
                    responses_dir=args.responses_dir or (cfg.workpack_dir / "responses"),
                    glossary=preloaded_v4,
                    val_config=cfg.validation,
                    newline_strip=cfg.newline_strip,
                    origin=args.origin,
                    promote_clean=args.promote_clean,
                    expected_packs=expected_packs,
                    require_complete_packs=args.require_complete,
                    reports_dir=cfg.reports_dir,
                )
                _emit(res.to_dict(), as_json=args.as_json)
                return 0 if not res.parse_errors and not (args.require_complete and res.partial_packs) else 5

            if cmd == "validate":
                assert preloaded_v4 is not None
                v4_engine = GlossaryPlaceholderEngine(preloaded_v4.rule_view_data)
                statuses = [s.upper() for s in (_parse_csv(args.status) or ["DRAFT", "REVIEWED", "FLAGGED"])]
                ph = ",".join("?" for _ in statuses)
                passed = 0
                soft_flagged = 0
                flagged = 0
                advisory_count = 0
                now = utc_now_iso()
                with store.transaction() as conn:
                    rows = [
                        dict(r)
                        for r in conn.execute(
                            f"""
                            SELECT
                                e.*,
                                t.source_sha256 AS tl_source_sha256,
                                t.en_text,
                                t.status AS tl_status,
                                t.origin,
                                t.origin_ref
                            FROM entries e
                            JOIN translations t ON t.entry_id = e.entry_id
                            WHERE e.presence_status = 'ACTIVE' AND t.status IN ({ph})
                            """,
                            statuses,
                        ).fetchall()
                    ]
                    for r in rows:
                        eid = str(r["entry_id"])
                        tl_sha = str(r["tl_source_sha256"])
                        drifted = tl_sha != str(r["source_sha256"])
                        tl_status = str(r["tl_status"])
                        tl_origin = str(r["origin"])
                        if tl_origin == GLOBAL_MASTERDB_ORIGIN or tl_origin in ALL_DETERMINISTIC_ORIGINS:
                            g_ok, g_errs = validate_global_translation(
                                r,
                                str(r["en_text"]),
                                expected_source_sha=tl_sha,
                            )
                            val_payload: dict[str, Any] = {
                                "ok": g_ok,
                                "gate5_status": "skipped_global" if tl_origin == GLOBAL_MASTERDB_ORIGIN else "deterministic",
                                "source": tl_origin,
                                "errors": [
                                    {
                                        "gate": 0,
                                        "code": e.split(":", 1)[0],
                                        "severity": "ERROR",
                                        "message": e.split(":", 1)[1].strip() if ":" in e else e,
                                    }
                                    for e in g_errs
                                ],
                                "warnings": [],
                                "soft_flags": [],
                                "advisories": [],
                            }
                            if tl_status == "APPROVED":
                                if g_ok:
                                    passed += 1
                                else:
                                    flagged += 1
                                new_status = "APPROVED"
                                allow_protected = True
                            elif tl_status == "STALE" and drifted:
                                flagged += 1
                                new_status = "STALE"
                                allow_protected = False
                            elif not g_ok:
                                flagged += 1
                                new_status = "FLAGGED"
                                allow_protected = False
                            else:
                                passed += 1
                                new_status = "REVIEWED" if tl_status == "FLAGGED" else tl_status
                                allow_protected = False
                            delete_warning_ack(conn, eid)
                            store.upsert_translation(
                                entry_id=eid,
                                source_sha256=tl_sha,
                                en_text=str(r["en_text"]),
                                status=new_status,
                                origin=tl_origin,
                                origin_ref=str(r["origin_ref"]),
                                validation=val_payload,
                                now_iso=now,
                                commit=False,
                                allow_overwrite_protected=allow_protected,
                            )
                            continue
                        vres = validate_translation(
                            entry=r,
                            en_text=str(r["en_text"]),
                            glossary=preloaded_v4,
                            val_config=cfg.validation,
                            newline_strip=cfg.newline_strip,
                            store=store,
                            expected_source_sha=tl_sha,
                            engine=v4_engine,
                        )
                        advisory_count += len(vres.advisories)
                        allow_protected = False
                        if tl_status == "APPROVED":
                            if not vres.ok:
                                flagged += 1
                            elif vres.soft_flags:
                                soft_flagged += 1
                            else:
                                passed += 1
                            new_status = "APPROVED"
                            allow_protected = True
                        elif tl_status == "STALE" and drifted:
                            flagged += 1
                            new_status = "STALE"
                        elif not vres.ok:
                            flagged += 1
                            new_status = "FLAGGED"
                        elif vres.soft_flags:
                            soft_flagged += 1
                            new_status = "DRAFT"
                        else:
                            passed += 1
                            new_status = "REVIEWED" if tl_status == "FLAGGED" else tl_status
                        if vres.warning_review is None:
                            delete_warning_ack(conn, eid)
                        store.upsert_translation(
                            entry_id=eid,
                            source_sha256=tl_sha,
                            en_text=str(r["en_text"]),
                            status=new_status,
                            origin=str(r["origin"]),
                            origin_ref=str(r["origin_ref"]),
                            validation=vres.to_dict(),
                            now_iso=now,
                            commit=False,
                            allow_overwrite_protected=allow_protected,
                        )
                _emit(
                    {
                        "checked": len(rows),
                        "passed": passed,
                        "soft_flagged": soft_flagged,
                        "flagged": flagged,
                        "advisories": advisory_count,
                    },
                    as_json=args.as_json,
                )
                return 0 if flagged == 0 and soft_flagged == 0 else 5

            if cmd == "approve":
                assert preloaded_v4 is not None
                entry_id_list: list[str] = []
                for raw in args.entry_ids or ():
                    entry_id_list.extend(_parse_csv(raw) or [])
                res = approve_translations(
                    store=store,
                    categories=_parse_csv(args.category),
                    entry_ids=entry_id_list or None,
                    include_draft=args.include_draft,
                    ack_warnings=args.ack_warnings,
                    ack_reason=args.ack_reason,
                    glossary=preloaded_v4,
                    val_config=cfg.validation,
                    newline_strip=cfg.newline_strip,
                )
                _emit(res, as_json=args.as_json)
                return 0 if res["blocked"] == 0 else 5

            if cmd == "export":
                sk_path = skill_state_path(cfg)
                res = export_translations(
                    isolate_defects=args.isolate_defects,
                    store=store,
                    tl_root=cfg.priconne_tl_root,
                    tl_text_dir=cfg.tl_text_dir,
                    staging_dir=cfg.staging_dir,
                    archive_dir=cfg.archive_dir,
                    pattern_rules_path=cfg.pattern_rules_path,
                    min_status=args.min_status,
                    categories=_parse_csv(args.category),
                    unit_ids=_parse_int_csv(args.unit),
                    apply_to_tl=args.apply,
                    dry_run=args.dry_run,
                    stage=args.stage,
                    force_overwrite_manual=args.force,
                    reconcile_missing=args.reconcile_missing,
                    retire_duplicates=args.retire_duplicates,
                    allow_vertical_wrap=args.allow_vertical_wrap,
                    verify_dotnet=args.verify_dotnet,
                    include_skill_action_regex=args.include_skill_action_regex,
                    include_skill_action_literals=cfg.include_skill_action_literals,
                    newline_strip=cfg.newline_strip,
                    skill_state_path=sk_path if sk_path.is_file() else None,
                )
                _emit(res.to_dict(), as_json=args.as_json)
                if args.isolate_defects and not args.as_json:
                    print(f"Exported {res.entries_exported} | Auto-repaired {res.auto_repaired} | "
                          f"Isolated/Skipped {res.isolated_count}")
                return 5 if res.outcome == "blocked" else 0

            if cmd == "effective-map":
                before = simulate_xuat_load(cfg.tl_text_dir)
                overlay: dict[str, str] = {}
                rules = load_pattern_rules(cfg.pattern_rules_path)
                plans, _sk, exp_warnings, ownership_plan = build_export_plans(
                    store=store,
                    min_status=args.min_status,
                    pattern_rules=rules,
                    include_skill_action_regex=args.include_skill_action_regex,
                    include_skill_action_literals=cfg.include_skill_action_literals,
                    newline_strip=cfg.newline_strip,
                )
                for p in plans:
                    overlay[p.rel_path] = p.content
                orphans, orphan_warnings = compute_managed_orphans(
                    store=store,
                    planned_paths={p.rel_path for p in plans},
                    all_active_target_files=ownership_plan.all_active_target_files,
                    min_status=args.min_status,
                )
                remove_rel_paths = {str(m["rel_path"]) for m in orphans}
                after = simulate_xuat_load(
                    cfg.tl_text_dir,
                    overlay_files=overlay,
                    remove_rel_paths=remove_rel_paths,
                )
                diff = diff_effective_maps(before, after, managed_prefix=f"{MANAGED_ROOT}/")
                diff["warnings"] = [*exp_warnings, *orphan_warnings]
                diff["staged_removals_applied"] = sorted(remove_rel_paths)
                _emit(diff, as_json=args.as_json)
                return 0

            if cmd == "undo":
                if args.list_runs:
                    _emit(
                        {
                            "runs": list_archive_runs(store),
                            "pending_interrupted_runs": scan_pending_apply_manifests(
                                archive_dir=cfg.archive_dir,
                                store=store,
                            ),
                        },
                        as_json=args.as_json,
                    )
                    return 0
                if args.recover:
                    res = recover_interrupted_apply(
                        store=store,
                        repair_skill_path=skill_state_path(cfg),
                        archive_dir=cfg.archive_dir,
                        tl_text_dir=cfg.tl_text_dir,
                        run_id=args.run_id,
                        dry_run=args.dry_run,
                        force=args.force,
                    )
                    _emit(res, as_json=args.as_json)
                    return 0
                if not args.latest and not args.run_id:
                    parser.error("Specify --list, --recover, --latest, or --run-id <id>")
                res = undo_run(
                    store=store,
                    repair_skill_path=skill_state_path(cfg),
                    tl_text_dir=cfg.tl_text_dir,
                    run_id=None if args.latest else args.run_id,
                    target_file=args.target_file,
                    force=args.force,
                    archive_dir=cfg.archive_dir,
                )
                _emit(res, as_json=args.as_json)
                return 0

            if cmd == "run":
                res = run_full_pipeline(
                    cfg=cfg,
                    store=store,
                    backend_name=args.backend,
                    categories=_parse_csv(args.category),
                    unit_ids=_parse_int_csv(args.unit),
                    limit=args.limit,
                    apply_to_tl=args.apply,
                    retire_duplicates=args.retire_duplicates,
                    copy_snapshot=args.copy_snapshot,
                    include_skill_action_regex=args.include_skill_action_regex,
                    preloaded_glossary=preloaded_v4,
                )
                _emit(res, as_json=args.as_json)
                return 0

            if cmd == "finish":
                res = run_finish_pipeline(
                    cfg=cfg,
                    store=store,
                    responses_dir=args.responses_dir,
                    categories=_parse_csv(args.category),
                    apply_to_tl=args.apply,
                    retire_duplicates=args.retire_duplicates,
                    include_skill_action_regex=args.include_skill_action_regex,
                    preloaded_glossary=preloaded_v4,
                )
                _emit(res, as_json=args.as_json)
                return 0

            return 2
    except (ResetSafetyError, ResetConfirmationError) as exc:
        err_code = "RESET_CONFIRMATION_REQUIRED" if isinstance(exc, ResetConfirmationError) else "RESET_SAFETY_ERROR"
        _emit({"error": err_code, "message": str(exc)}, as_json=args.as_json)
        return 5
    except InterruptedApplyError as exc:
        _emit(
            {
                "error": "INTERRUPTED_APPLY",
                "message": str(exc),
                "pending_runs": exc.pending_runs,
            },
            as_json=args.as_json,
        )
        return 5
    except ExportConflictError as exc:
        _emit(
            {
                "error": "EXPORT_CONFLICT",
                "message": str(exc),
                "conflicts": [c.to_dict() for c in exc.conflicts],
            },
            as_json=args.as_json,
        )
        return 5
    except ExportValidationError as exc:
        _emit(
            {
                "error": "EXPORT_VALIDATION_ERROR",
                "message": str(exc),
                "violations": [v.to_dict() for v in exc.violations],
            },
            as_json=args.as_json,
        )
        return 5
    except WarningAckError as exc:
        _emit({"error": "WARNING_ACK_ERROR", "message": str(exc)}, as_json=args.as_json)
        return 5
    except SkillProvenanceError as exc:
        _emit(
            {
                "error": "SKILL_PROVENANCE_ERROR",
                "reason_code": exc.reason_code,
                "message": str(exc),
            },
            as_json=args.as_json,
        )
        return 3
    except DatabaseSafetyError as exc:
        _emit({"error": "DATABASE_SAFETY_ERROR", "message": str(exc)}, as_json=args.as_json)
        return 3
    except GlossaryProfileError as exc:
        _emit({"error": "GLOSSARY_PROFILE_ERROR", "message": str(exc)}, as_json=args.as_json)
        return 4
    except GlossaryV4Error as exc:
        _emit(
            {
                "error": "GLOSSARY_V4_ERROR",
                "code": exc.code,
                "path": exc.path,
                "message": str(exc),
            },
            as_json=args.as_json,
        )
        return 4
    except SchemaDriftError as exc:
        _emit({"error": "SCHEMA_DRIFT", "message": str(exc)}, as_json=args.as_json)
        return 4
    except FileNotFoundError as exc:
        _emit({"error": "NOT_FOUND", "message": str(exc)}, as_json=args.as_json)
        return 3
    except Exception as exc:
        _emit({"error": type(exc).__name__, "message": str(exc)}, as_json=args.as_json)
        return 1
