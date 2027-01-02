"""Unified Click-and-Apply auto-flow and mimi.bat launcher."""

from __future__ import annotations

import json
import os
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from sqlite3 import Error as SQLiteError
from typing import Any

from mimi.config import GLOSSARY_PROFILE_V4, MimiConfig
from mimi.db.readonly_snapshot import open_workspace_readonly, require_workspace_snapshot_profile
from mimi.db.store import WorkspaceStore, compute_ordinary_mimi_delta
from mimi.extract.extractor import extract_derived_db
from mimi.extract.global_masterdb import (
    compute_global_import_fingerprint,
    derive_global_source_tag,
    import_global_masterdb,
    is_global_import_current,
)
from mimi.extract.kyouka_sync import KyoukaSyncResult, sync_kyouka_master_db
from mimi.extract.readonly import load_kyouka_provenance, sha256_file
from mimi.glossary.staged import ActiveGlossaryV4, load_active_glossary
from mimi.progress import ProgressReporter, get_progress
from mimi.skill.state import (
    bootstrap_from_managed_tree,
    load_skill_state,
    skill_state_path,
    sync_skill_state,
)
from mimi.skill.workflow import (
    AGENT_SKILL_PACK_SIZE,
    SKILL_PACK_DEFAULT_SIZE,
    build_skill_workpacks,
)
from mimi.workpack.materialize import (
    ALL_DETERMINISTIC_ORIGINS,
    MaterializationContext,
    align_glossary_v4_exact,
    apply_shared_translations,
    materialize_literals,
    materialize_v4_shadow_names,
    materialize_v4_unit_names,
    rejected_generated,
    shared_translations,
)
from mimi.workpack.splitter import split_workpacks
from mimi.workpack.validator import approve_translations, validate_translation
from mimi.xuat.archiver import (
    InterruptedApplyError,
    list_archive_runs,
    recover_interrupted_apply,
    scan_pending_apply_manifests,
    undo_run,
)
from mimi.xuat.exporter import export_translations
from mimi.xuat.indexer import sync_manual_edits
from mimi.xuat.patterns import (
    compute_pattern_known_literal_shas,
    load_pattern_rules,
    preflight_pattern_rules,
)

from . import agent_job, collector, dashboard, github, health, manifest, reset, wizard
from .capacity import (
    PRESETS,
    agent_capacity,
    partition_bounded_workers,
    partition_even_workers,
    partition_nested_hybrid,
)
from .isolation import isolated_entries, ledger_available
from .protocol import lock

GITHUB_SAFE_MAX_PACKS = github.SHARD_MAX_PACKS
GITHUB_MAX_PUBLISH_FILES = github.MAX_PUBLISH_FILES
GITHUB_MAX_WALK_FILES = github.MAX_WALK_FILES
AUTO_ORDINARY_STATUSES: list[str] = ["UNTRANSLATED", "STALE", "FLAGGED", "SEEDED"]


def _exceeds_github_board_limit(pack_count: int, worker_count: int) -> bool:
    """Return True if a single GitHub shard would exceed github.py's publish or walk ceilings."""
    return github.exceeds_shard_limit(pack_count, worker_count)


def _select_bounded_skill_state(
    skill_state: dict[str, Any],
    *,
    unit_ids: list[int] | None,
    chosen_ord_units: list[int],
    priority_units: list[int],
    max_groups: int,
) -> dict[str, Any]:
    """Select up to max_groups pending skill groups, pairing chosen ordinary units first."""
    groups = skill_state.get("groups") or {}
    allowed = set(unit_ids or ())
    chosen_set = set(chosen_ord_units)
    prio_set = set(priority_units)
    candidates: list[tuple[tuple[Any, ...], str, dict[str, Any]]] = []
    for gid, g in groups.items():
        if g.get("removed") or g.get("status") not in ("PENDING", "STALE"):
            continue
        owners = [int(u) for u in (g.get("owner_units") or ())]
        if allowed and allowed.isdisjoint(owners):
            continue
        is_shared = len(owners) > 1
        p_uid = int(g.get("primary_unit_id") or 0)
        in_chosen = 0 if (chosen_set and any(u in chosen_set for u in owners)) else 1
        in_prio = 0 if (not is_shared and p_uid in prio_set) else 1
        sort_key = (in_chosen, is_shared, in_prio, p_uid, int((g.get("skill_ids") or [0])[0]), str(gid))
        candidates.append((sort_key, str(gid), g))
    candidates.sort(key=lambda item: item[0])
    selected = {gid: g for _, gid, g in candidates[:max_groups]}
    return {**skill_state, "groups": selected}


def _interleave_agent_skills(
    ordinary: list[dict[str, Any]],
    skill_state: dict[str, Any],
    *,
    glossary: ActiveGlossaryV4,
    unit_ids: list[int] | None,
    priority_units: list[int],
    generation: str,
    pack_size: int = AGENT_SKILL_PACK_SIZE,
    absorb_tail: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """Group nearby owners and emit their ordinary work before their skills."""
    ordinary_by_unit: dict[int | None, list[dict[str, Any]]] = {}
    for pack in ordinary:
        ordinary_by_unit.setdefault(pack.get("unit_id"), []).append(pack)

    # Partition before packing. A finished skill packet can span several owners
    # and its binding covers every group in it.
    allowed = set(unit_ids or ())
    skills_by_unit: dict[int | None, dict[str, Any]] = {}
    for gid, group in skill_state["groups"].items():
        if group.get("removed") or group.get("status") not in ("PENDING", "STALE"):
            continue
        owners = group.get("owner_units") or ()
        if allowed and allowed.isdisjoint(owners):
            continue
        uid = int(owners[0]) if len(owners) == 1 else None
        skills_by_unit.setdefault(uid, {})[gid] = group

    # Match the splitter's priority order, including units with only skills left.
    priority = set(priority_units)
    units = ordinary_by_unit.keys() | skills_by_unit.keys()
    ordered = sorted(units - {None}, key=lambda uid: (uid not in priority, uid))
    packs: list[dict[str, Any]] = []
    packets: dict[str, bytes] = {}
    cohort_skills: dict[str, Any] = {}

    def flush_skills() -> None:
        if not cohort_skills:
            return
        specs, raw = build_skill_workpacks(
            {**skill_state, "groups": cohort_skills},
            priority_unit_ids=priority_units,
            glossary=glossary,
            pack_size=pack_size,
            absorb_tail=absorb_tail,
            generation_tag=generation,
        )
        packs.extend(specs)
        packets.update(raw)
        cohort_skills.clear()

    cohort_size = 0
    for uid in ordered:
        owner_skills = skills_by_unit.get(uid, {})
        # The builder can absorb at most two extra skills. Avoid forcing a
        # second short pack when the current cohort is already nearly full.
        if (
            len(cohort_skills) >= max(1, pack_size - 2)
            and len(owner_skills) > 2
            and len(cohort_skills) + len(owner_skills) > pack_size
        ):
            flush_skills()
            cohort_size = 0
        packs.extend(ordinary_by_unit.get(uid, ()))
        cohort_skills.update(owner_skills)
        cohort_size += 1
        if len(cohort_skills) >= pack_size or cohort_size >= 6:
            flush_skills()
            cohort_size = 0
    flush_skills()

    packs.extend(ordinary_by_unit.get(None, ()))
    cohort_skills.update(skills_by_unit.get(None, {}))
    flush_skills()
    return packs, packets


def _load_active_glossary(cfg: MimiConfig) -> ActiveGlossaryV4:
    return load_active_glossary(
        source_dir=cfg.resolved_glossary_dir,
        cache_dir=cfg.glossary_v4.cache_dir,
        db_path=cfg.derived_db_path,
        pinned_tree_sha256=cfg.glossary_v4.pinned_tree_sha256,
        pinned_revision=cfg.glossary_v4.pinned_revision,
        reports_dir=cfg.reports_dir,
    )


def _active_dispatch_summary(cfg: MimiConfig) -> dict[str, Any] | None:
    pointer = manifest.get_pointer(cfg)
    if not pointer.get("active"):
        return None
    dashboard_path = str(manifest.root(cfg) / "worker_dashboard.html")
    try:
        directory, run, sha, state = manifest.load_run(cfg)
    except (OSError, ValueError, KeyError) as exc:
        return {
            "run_id": str(pointer.get("run_id") or "unknown"),
            "mode": "unknown",
            "status": "ERROR",
            "collected_packs": 0,
            "total_packs": 0,
            "pack_types": [],
            "dashboard": dashboard_path,
            "error": str(exc),
        }
    total_packs = sum(len(worker["packs"]) for worker in run["workers"])
    collected_packs = 0
    error_msg: str | None = None
    try:
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            packs, receipts, _ = collector.inventory(conn, run, sha, {})
        total_packs = len(packs)
        collected_packs = len(receipts)
    except (OSError, SQLiteError, ValueError, KeyError) as exc:
        error_msg = str(exc)
    out: dict[str, Any] = {
        "run_id": run["run_id"],
        "mode": run["mode"],
        "status": state["status"],
        "collected_packs": collected_packs,
        "total_packs": total_packs,
        "pack_types": run.get("pack_types", ["ordinary"]),
        "dashboard": dashboard_path,
    }
    if error_msg is not None:
        out["error"] = error_msg
    return out


def _read_active_dispatch_id_safe(cfg: MimiConfig) -> tuple[bool, str | None, str | None]:
    """Return (has_active_or_unsafe, active_run_id, pointer_warning) without opening derived_db_path."""
    try:
        pointer = manifest.get_pointer(cfg)
    except (OSError, ValueError) as exc:
        return True, "unreadable_pointer", f"Dispatch pointer unreadable ({exc}); skipping Kyouka update."
    if pointer.get("active"):
        return True, str(pointer.get("run_id") or "active"), None
    return False, None, None


def auto_sync(
    cfg: MimiConfig,
    *,
    copy_snapshot: bool = False,
    check_kyouka: bool = True,
    force_kyouka: bool = False,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Automatically sync MasterDB delta (ordinary + skill effects) with zero unmanaged file reads.

    - Optional Kyouka headless MasterDB sync runs BEFORE opening `derived_db_path` or loading
      Glossary v4 unit resolution so Windows `os.replace()` never hits an open handle.
    - Never runs index_priconnere_tl() or seed.
    - Protects in-flight active dispatches from snapshot mutation if MasterDB changed mid-job.
    - On cold reset (empty mimi.db or newly created skill state.json), bootstraps strictly
      from verified Mimi-header files inside 0_MasterDB/ only.
    """
    prog = get_progress(progress)
    warnings: list[str] = []

    pending_interrupted = scan_pending_apply_manifests(
        archive_dir=cfg.archive_dir,
        tl_root=cfg.priconne_tl_root,
        tl_text_dir=cfg.tl_text_dir,
    )

    # Run optional Kyouka headless update BEFORE opening derived_db_path or resolving Glossary v4 units.
    if not check_kyouka:
        kyouka_res = KyoukaSyncResult(
            attempted=False,
            status="skipped_flag" if (cfg.kyouka_sync.enabled or force_kyouka) else "disabled",
        )
    elif cfg.kyouka_sync.enabled or force_kyouka:
        with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
            has_active_k, active_run_id, ptr_warn = _read_active_dispatch_id_safe(cfg)
            if ptr_warn:
                warnings.append(ptr_warn)
            if has_active_k:
                kyouka_res = sync_kyouka_master_db(
                    cfg,
                    active_dispatch_id=active_run_id or "active",
                    enabled_override=True if force_kyouka else None,
                    force=force_kyouka,
                )
            else:
                with prog.stage("Checking Kyouka MasterDB update"):
                    kyouka_res = sync_kyouka_master_db(
                        cfg,
                        active_dispatch_id=None,
                        enabled_override=True if force_kyouka else None,
                        force=force_kyouka,
                    )
    else:
        kyouka_res = KyoukaSyncResult(attempted=False, status="disabled")
    warnings.extend(kyouka_res.warnings)

    glossary = _load_active_glossary(cfg)

    with prog.stage("Checking MasterDB version"):
        db_sha = sha256_file(cfg.derived_db_path)
        game_version, _prov = load_kyouka_provenance(cfg.derived_db_path)

    if (
        kyouka_res.attempted
        and kyouka_res.status in ("updated", "rebuilt_local", "up_to_date")
        and kyouka_res.sha256
        and (
            not kyouka_res.db_path
            or os.path.normcase(os.path.abspath(kyouka_res.db_path))
            == os.path.normcase(os.path.abspath(str(cfg.derived_db_path)))
        )
        and kyouka_res.sha256.lower() != db_sha.lower()
    ):
        warnings.append(
            f"MasterDB bytes changed after Kyouka update handoff "
            f"(reported {kyouka_res.sha256[:8]}, on-disk {db_sha[:8]}); "
            "continuing with validated on-disk file."
        )

    pointer = manifest.get_pointer(cfg)
    has_active = bool(pointer.get("active"))

    db_existed = cfg.workspace_db_path.is_file()
    needs_extract = not db_existed
    last_db_sha = ""
    last_glossary_sha = ""
    last_units_sha = ""
    last_schema_sha = ""
    current_schema_sha = (
        sha256_file(cfg.extraction_schema_path)
        if cfg.extraction_schema_path.is_file()
        else ""
    )
    expected_units_sha = glossary.resolved_units.snapshot_sha256 if glossary.resolved_units else ""
    if db_existed:
        with open_workspace_readonly(cfg.workspace_db_path) as ro:
            snap = ro.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
            if snap is None:
                needs_extract = True
            else:
                last_db_sha = str(snap["db_sha256"] or "")
                if last_db_sha != db_sha:
                    needs_extract = True
                import json as _json
                try:
                    prov_j = _json.loads(str(snap["provenance_json"] or "{}"))
                    gv4 = prov_j.get("glossary_v4") or {}
                    last_glossary_sha = str(gv4.get("tree_sha256") or "")
                    last_units_sha = str(gv4.get("resolved_units_sha256") or "")
                    last_schema_sha = str(prov_j.get("extraction_schema_sha256") or "")
                except ValueError:
                    last_glossary_sha = ""
                    last_units_sha = ""
                    last_schema_sha = ""
                if (
                    last_glossary_sha != glossary.tree_sha256
                    or (expected_units_sha and last_units_sha != expected_units_sha)
                    or (current_schema_sha and last_schema_sha != current_schema_sha)
                ):
                    needs_extract = True

    extracted_now = False
    materialized_count = 0
    bootstrap_counts: dict[str, int] | None = None

    if needs_extract and has_active:
        warnings.append(
            "MasterDB, extraction schema, or glossary changed while an active job is open. "
            "Collect/apply or close the active job before syncing the new database."
        )
    elif needs_extract:
        with lock(manifest.operation_lock(cfg)):
            # Re-verify under operation_lock to prevent TOCTOU snapshot mutation if a dispatch opened concurrently.
            if bool(manifest.get_pointer(cfg).get("active")):
                has_active = True
                warnings.append(
                    "MasterDB, extraction schema, or glossary changed while an active job is open. "
                    "Collect/apply or close the active job before syncing the new database."
                )
            else:
                with WorkspaceStore(cfg.workspace_db_path) as store:
                    ext_res = extract_derived_db(
                        store=store,
                        derived_db_path=cfg.derived_db_path,
                        schema_path=cfg.extraction_schema_path,
                        glossary=glossary,
                        ref_master_db_path=cfg.ref_master_db_path,
                        reports_dir=cfg.reports_dir,
                        copy_snapshot=copy_snapshot,
                        glossary_path=cfg.resolved_glossary_dir,
                        progress=progress,
                    )
                    extracted_now = True
                    warnings.extend(ext_res.warnings)

    # Sync skill-effects state.json (skipped if active dispatch + DB changed)
    sk_path = skill_state_path(cfg)
    sk_existed = sk_path.is_file()
    if has_active and needs_extract and sk_existed:
        skill_state = load_skill_state(sk_path) or {"groups": {}, "summary": {}}
    else:
        skill_state, _sk_updated = sync_skill_state(
            cfg,
            copy_snapshot=copy_snapshot,
            progress=progress,
        )

    # Cold-reset continuity: if mimi.db or state.json was freshly created while 0_MasterDB/ exists,
    # bootstrap strictly from verified Mimi-header files inside 0_MasterDB/ only.
    if not has_active and (not db_existed or not sk_existed) and (cfg.tl_text_dir / "0_MasterDB").is_dir():
        with WorkspaceStore(cfg.workspace_db_path) as store:
            bootstrap_counts = bootstrap_from_managed_tree(
                cfg=cfg,
                store=store,
                glossary=glossary,
                skill_state=skill_state,
                bootstrap_ordinary=not db_existed,
                bootstrap_skills=not sk_existed,
                progress=progress,
            )

    # Optional fingerprint-cached Global MasterDB auto-import on sync.
    global_import_summary: dict[str, Any] | None = None
    gm_cfg = cfg.global_masterdb
    materialization = {}
    if not has_active:
        with lock(manifest.operation_lock(cfg)):
            if bool(manifest.get_pointer(cfg).get("active")):
                has_active = True
            else:
                with WorkspaceStore(cfg.workspace_db_path) as store:
                    snap_row = store.latest_snapshot()
                    if snap_row is None:
                        raise RuntimeError("No workspace snapshot after extraction")
                    sid = int(snap_row["snapshot_id"])
                    if gm_cfg.auto_import_on_sync and gm_cfg.en_db_path and gm_cfg.en_db_path.is_file():
                        gm_tag = derive_global_source_tag(gm_cfg.en_db_path, gm_cfg.source_tag)
                        fp = compute_global_import_fingerprint(
                            en_db_path=gm_cfg.en_db_path,
                            jp_ref_db_path=gm_cfg.jp_ref_db_path,
                            source_tag=gm_tag,
                            snapshot_id=int(snap_row["snapshot_id"]),
                            glossary=glossary,
                            exclude_fields=gm_cfg.exclude_fields,
                            exclude_entries=gm_cfg.exclude_entries,
                            propagate_shared_keys=gm_cfg.propagate_shared_keys,
                            skip_semantic_drift=gm_cfg.skip_semantic_drift,
                            newline_strip=cfg.newline_strip,
                            schema_path=cfg.extraction_schema_path,
                        )
                        if not is_global_import_current(store.conn, fp):
                            with prog.stage(f"Auto-importing Global MasterDB ({gm_tag})"):
                                ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=glossary)
                                gm_res = import_global_masterdb(
                                    store=store,
                                    ctx=ctx,
                                    en_db_path=gm_cfg.en_db_path,
                                    schema_path=cfg.extraction_schema_path,
                                    glossary=glossary,
                                    jp_ref_db_path=gm_cfg.jp_ref_db_path,
                                    source_tag=gm_tag,
                                    exclude_fields=gm_cfg.exclude_fields,
                                    exclude_entries=gm_cfg.exclude_entries,
                                    propagate_shared_keys=gm_cfg.propagate_shared_keys,
                                    skip_semantic_drift=gm_cfg.skip_semantic_drift,
                                    newline_strip=cfg.newline_strip,
                                    reports_dir=cfg.reports_dir,
                                    dry_run=False,
                                    copy_snapshot=copy_snapshot,
                                )
                                del ctx
                            global_import_summary = gm_res.to_dict()
                    conv = _converge_zero_token_unlocked(
                        cfg,
                        store=store,
                        glossary=glossary,
                        snapshot_id=sid,
                        include_stage0_isolations=True,
                        progress=prog,
                    )
                    materialized_count = (
                        int(conv["names"].get("materialized", 0))
                        + int(conv["shadows"].get("materialized", 0))
                    )
                    materialization = conv

    rules = load_pattern_rules(cfg.pattern_rules_path)
    with open_workspace_readonly(cfg.workspace_db_path) as ro:
        covered_ids: set[str] = set()
        if rules:
            known_shas = compute_pattern_known_literal_shas(
                ro,
                allowed_statuses=("REVIEWED", "APPROVED"),
                newline_strip=cfg.newline_strip,
            )
            pf = preflight_pattern_rules(conn=ro, rules=rules, known_literal_shas=known_shas,
                                         newline_strip=cfg.newline_strip)
            covered_ids = set(pf.covered_entry_ids.keys())
        ordinary_delta = compute_ordinary_mimi_delta(
            ro,
            is_v3=True,
            include_skill_action_literals=cfg.include_skill_action_literals,
            covered_entry_ids=covered_ids,
        )
        unexported_updates = _count_unexported_updates(ro)

    sk_summary = dict(skill_state.get("summary") or {})
    sk_done = int(sk_summary.get("done_by_mimi", 0))
    sk_pending = int(sk_summary.get("pending", 0))
    active = _active_dispatch_summary(cfg)

    return {
        "game_version": game_version,
        "db_sha256": db_sha,
        "db_short_sha": db_sha[:8],
        "glossary_tree_sha256": glossary.tree_sha256,
        "kyouka_sync": kyouka_res.to_dict(),
        "extracted_now": extracted_now,
        "materialized_v4_names": materialized_count,
        "materialization": materialization,
        "bootstrap": bootstrap_counts,
        "global_import": global_import_summary,
        "pending_interrupted_runs": pending_interrupted,
        "ordinary": ordinary_delta,
        "skills": sk_summary,
        "total_done_by_mimi": int(ordinary_delta["done_by_mimi"]) + sk_done,
        "total_pending": int(ordinary_delta["pending"]) + sk_pending,
        "unexported_updates": unexported_updates,
        "active_dispatch": active,
        "warnings": warnings,
    }


def _resolve_hybrid_lanes(
    cfg: MimiConfig,
    explicit_lanes: list[str] | None,
    *,
    verify_board: bool = True,
) -> tuple[list[str], Any, list[str]]:
    """Resolve active Hybrid lanes and optionally verify GitHub board enrollment."""
    warnings: list[str] = []
    if explicit_lanes:
        dedup = list(dict.fromkeys(str(item).strip().lower() for item in explicit_lanes if str(item).strip()))
        invalid = [item for item in dedup if item not in ("agent", "zip", "github")]
        if not dedup or invalid:
            raise ValueError(f"Unsupported hybrid lane(s): {invalid or dedup}. Use agent, zip, github.")
        lanes = dedup
    else:
        lanes = list(cfg.ops.hybrid.lanes)

    board = None
    if "github" in lanes:
        try:
            board = wizard.selected_board(cfg)
            if verify_board:
                github.Board(cfg.ops.credential_name).verify(board)
        except (ValueError, OSError) as exc:
            if cfg.ops.hybrid.require_github_board:
                raise
            warnings.append(
                f"GitHub lane disabled for this run (board unavailable: {exc}). "
                "Continuing with remaining lanes."
            )
            lanes = [item for item in lanes if item != "github"]
            board = None
            if not lanes:
                raise ValueError("No usable Hybrid lanes remain after skipping GitHub.") from exc
    return lanes, board, warnings


def auto_start(
    cfg: MimiConfig,
    *,
    mode: str,
    _retry=None,
    only: str | None = None,  # None (unified) | "ordinary" | "skill"
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    max_packs: int | None = None,
    workers: int | None = None,
    batches: int | None = None,
    lanes: list[str] | None = None,
    unlimited: bool = False,
    open_browser: bool = True,
    dashboard_url: str | None = None,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Pack the unified Mimi delta and open worker_dashboard.html.

    Supports 4 distinct modes (full remaining backlog by default):
      - agent:  single unbounded autonomous job (w01 = 100% backlog; opt-in --workers N splits evenly)
      - hybrid: parallel Agent batches (b01..bM) each subdivided into Web AI segments (w01..wN)
      - zip:    Web AI upload/download bundles (w01..wN)
      - github: private board PR lane (automatically sharded across safe per-shard limits when needed)
    """
    if mode not in ("agent", "zip", "github", "hybrid"):
        raise ValueError(f"Unsupported worker mode: {mode!r}")
    if only not in (None, "ordinary", "skill"):
        raise ValueError(f"Unsupported --only filter: {only!r}")
    if unlimited and (max_packs is not None or workers is not None or batches is not None):
        raise ValueError("--unlimited cannot be combined with --max-packs, --workers, or --batches")
    if workers is not None and workers < 1:
        raise ValueError("--workers must be >= 1")
    if batches is not None and batches < 1:
        raise ValueError("--batches must be >= 1")
    if max_packs is not None and max_packs < 1:
        raise ValueError("--max-packs must be >= 1")

    manifest.root(cfg)
    if manifest.get_pointer(cfg).get("active"):
        raise ValueError("An active job already exists. Collect & Apply (Option 2) or close it first.")

    glossary = _load_active_glossary(cfg)
    prog = get_progress(progress)
    is_hybrid = mode == "hybrid"
    wave_cfg = cfg.ops.agent_wave
    hybrid_cfg = cfg.ops.hybrid

    configured_pack_limit = (cfg.ops.auto_batch_packs or {}).get(mode)
    if unlimited:
        pack_limit: int | None = None
        target_workers: int | None = None
        target_batches: int | None = None
    elif max_packs is not None:
        pack_limit = max_packs
        target_workers = None
        target_batches = None
    elif (mode == "agent" and workers is not None) or (is_hybrid and batches is not None):
        pack_limit = None
        target_workers = workers if mode == "agent" else None
        target_batches = batches if is_hybrid else None
    elif configured_pack_limit is not None and configured_pack_limit > 0:
        pack_limit = int(configured_pack_limit)
        target_workers = None
        target_batches = None
    else:
        pack_limit = None
        target_workers = wave_cfg.workers_per_wave if mode == "agent" else None
        target_batches = hybrid_cfg.batches_per_wave if is_hybrid else None

    skill_pack_size = AGENT_SKILL_PACK_SIZE if mode in ("agent", "hybrid") else SKILL_PACK_DEFAULT_SIZE
    skill_absorb_tail = True

    preset = getattr(cfg.ops, "agent_preset" if is_hybrid else f"{mode}_preset")
    initial_cap = PRESETS[preset]

    warnings: list[str] = []
    active_lanes: list[str] | None = None
    board = None
    if is_hybrid:
        # Defer network github.Board.verify() until after verifying there is pending work.
        active_lanes, board, warnings = _resolve_hybrid_lanes(cfg, lanes, verify_board=False)
    elif mode == "github":
        board = wizard.selected_board(cfg)
        github.Board(cfg.ops.credential_name).verify(board)

    deferred = 0
    selected_packs: list[dict[str, Any]] = []
    selected_packets: dict[str, bytes] = {}
    selected_assignments: dict[str, dict[str, Any]] = {}
    generation_label = "auto"
    generation_limit = None
    ord_packs = []
    ord_packets = {}
    ord_assignments = {}

    # Decide pack allocation across ordinary & skill_effects (homogeneous typed packs inside one unified dispatch)
    want_ordinary = only in (None, "ordinary")
    want_skills = only in (None, "skill") and categories is None

    skill_state = load_skill_state(skill_state_path(cfg)) or {"groups": {}, "summary": {}}
    planned_skill_state = skill_state
    groups = skill_state["groups"]
    if _retry is not None:
        want_ordinary, want_skills = bool(_retry.ordinary), bool(_retry.skills)
        groups = {gid: group for gid, group in groups.items() if gid in _retry.skills}
        if any(g["group_content_sha256"] != _retry.skills[gid][-1]["source_sha256"]
               for gid, g in groups.items()):
            raise ValueError("Skill source changed during retry")
    elif want_skills and groups:
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            if ledger_available(conn):
                blocked = set(map(tuple, conn.execute("""
                    SELECT target_id, source_sha256 FROM isolation_ledger
                    WHERE target_type='skill_group' AND state!='RESOLVED'
                """)))
                groups = {gid: g for gid, g in groups.items()
                          if (gid, g.get("group_content_sha256")) not in blocked}
    skill_state = dict(skill_state, groups=groups)
    sk_pending_count = sum(g.get("status") in ("PENDING", "STALE") and not g.get("removed") for g in groups.values())

    identity = manifest.current(cfg, glossary)

    # Identify characters that already have partial Mimi progress so cohesive auto_start finishes them first
    in_progress_units: list[int] = []
    if categories is None and unit_ids is None:
        prog_uids: set[int] = set()
        for g in (skill_state.get("groups") or {}).values():
            if g.get("removed") or g.get("status") != "VERIFIED":
                continue
            owners = [int(u) for u in (g.get("owner_units") or ())]
            if len(owners) == 1:
                prog_uids.add(owners[0])
        if cfg.workspace_db_path.is_file():
            sa_lit_filter = (
                ""
                if cfg.include_skill_action_literals
                else (
                    "AND NOT (e.source_table = 'skill_action' "
                    "AND e.field_path IN ('description', 'level_up_disp'))"
                )
            )
            det_ph = ", ".join("?" for _ in ALL_DETERMINISTIC_ORIGINS)
            with open_workspace_readonly(cfg.workspace_db_path) as ro:
                for r in ro.execute(
                    f"""
                    SELECT DISTINCT e.primary_unit_id
                    FROM entries e
                    JOIN translations t ON t.entry_id = e.entry_id
                    WHERE e.presence_status = 'ACTIVE'
                      AND e.primary_unit_id IS NOT NULL
                      AND t.status IN ('REVIEWED', 'APPROVED')
                      AND COALESCE(t.origin, '') NOT IN ('seed', '', {det_ph})
                      AND t.source_sha256 = e.source_sha256
                      AND COALESCE(t.en_text, '') != ''
                      {sa_lit_filter}
                    """,
                    tuple(ALL_DETERMINISTIC_ORIGINS),
                ).fetchall():
                    prog_uids.add(int(r["primary_unit_id"]))
        in_progress_units = sorted(prog_uids)

    # 1. Select packs: full backlog by default (or explicit opt-in --batches / --max-packs slice).
    if pack_limit is None:
        wave_ord_soft = (
            target_batches * wave_cfg.soft_ordinary_entries
            if (is_hybrid and target_batches is not None)
            else None
        )
        wave_ord_hard = (
            target_batches * wave_cfg.hard_ordinary_entries
            if (is_hybrid and target_batches is not None)
            else None
        )
        if want_ordinary:
            with WorkspaceStore(cfg.workspace_db_path) as store:
                split_res = split_workpacks(
                    store=store,
                    workpack_dir=cfg.workpack_dir,
                    glossary=glossary,
                    split_config=initial_cap.split, newline_strip=cfg.newline_strip,
                    statuses=AUTO_ORDINARY_STATUSES + (["DRAFT", "REVIEWED", "APPROVED"] if _retry else []),
                    entry_ids=list(_retry.ordinary) if _retry else None,
                    include_isolated=_retry is not None,
                    categories=categories,
                    unit_ids=unit_ids,
                    limit=wave_ord_hard,
                    soft_entry_limit=wave_ord_soft,
                    dispatch_limit=0,
                    write_prompts=False,
                    pattern_rules_path=cfg.pattern_rules_path,
                    include_skill_action_literals=cfg.include_skill_action_literals,
                    exclude_mimi_done=_retry is None,
                    unit_first=(categories is None),
                    priority_unit_ids=in_progress_units or None,
                    progress=progress,
                )
            deferred = split_res.deferred
            if split_res.workpacks_created > 0:
                with prog.stage("Verifying ordinary workpacks"), open_workspace_readonly(
                    cfg.workspace_db_path
                ) as conn:
                    conn.execute("BEGIN")
                    gen, ord_packs, ord_packets, _skipped, ord_assignments = manifest.verify_generation(
                        conn, cfg, glossary, identity, mode=mode,
                    )
                generation_label = gen
                selected_packs.extend(ord_packs)
                selected_packets.update(ord_packets)
                selected_assignments.update(ord_assignments)

        if want_skills and sk_pending_count > 0:
            active_skill_state = skill_state
            if is_hybrid and target_batches is not None:
                chosen_ord_units = sorted(
                    {int(p["unit_id"]) for p in selected_packs if p.get("unit_id") is not None}
                )
                skill_cap = (
                    target_batches * wave_cfg.max_skill_groups
                    if selected_packs
                    else target_batches * wave_cfg.skill_only_max_groups
                )
                active_skill_state = _select_bounded_skill_state(
                    skill_state,
                    unit_ids=unit_ids,
                    chosen_ord_units=chosen_ord_units,
                    priority_units=in_progress_units,
                    max_groups=skill_cap,
                )
            if selected_packs:
                selected_packs, sk_packets = _interleave_agent_skills(
                    selected_packs,
                    active_skill_state,
                    glossary=glossary,
                    unit_ids=unit_ids,
                    priority_units=in_progress_units,
                    generation=generation_label,
                    pack_size=skill_pack_size,
                    absorb_tail=skill_absorb_tail,
                )
            else:
                sk_specs, sk_packets = build_skill_workpacks(
                    active_skill_state,
                    glossary=glossary,
                    unit_ids=unit_ids,
                    priority_unit_ids=in_progress_units or None,
                    pack_size=skill_pack_size,
                    absorb_tail=skill_absorb_tail,
                    generation_tag=generation_label,
                )
                selected_packs.extend(sk_specs)
            selected_packets.update(sk_packets)
    else:
        if want_ordinary and want_skills and sk_pending_count > 0:
            skill_quota = max(1, pack_limit // 4) if pack_limit >= 2 else 0
            ord_quota = max(1, pack_limit - skill_quota)
        elif want_skills and not want_ordinary:
            skill_quota = pack_limit
            ord_quota = 0
        else:
            ord_quota = pack_limit
            skill_quota = 0

        ord_unit_ids: list[int] = []
        if want_ordinary and ord_quota > 0:
            entry_limit = ord_quota * initial_cap.split.max_entries_per_batch
            with WorkspaceStore(cfg.workspace_db_path) as store:
                split_res = split_workpacks(
                    store=store,
                    workpack_dir=cfg.workpack_dir,
                    glossary=glossary,
                    split_config=initial_cap.split, newline_strip=cfg.newline_strip,
                    statuses=AUTO_ORDINARY_STATUSES + (["DRAFT", "REVIEWED", "APPROVED"] if _retry else []),
                    entry_ids=list(_retry.ordinary) if _retry else None,
                    include_isolated=_retry is not None,
                    categories=categories,
                    unit_ids=unit_ids,
                    limit=entry_limit,
                    dispatch_limit=ord_quota,
                    write_prompts=False,
                    pattern_rules_path=cfg.pattern_rules_path,
                    include_skill_action_literals=cfg.include_skill_action_literals,
                    exclude_mimi_done=_retry is None,
                    unit_first=(categories is None),
                    priority_unit_ids=in_progress_units or None,
                    progress=progress,
                )
            deferred = split_res.deferred
            if split_res.workpacks_created > 0:
                with prog.stage("Verifying ordinary workpacks"), open_workspace_readonly(
                    cfg.workspace_db_path
                ) as conn:
                    conn.execute("BEGIN")
                    generation_limit = ord_quota
                    gen, ord_packs, ord_packets, _skipped, ord_assignments = manifest.verify_generation(
                        conn, cfg, glossary, identity, limit=generation_limit, mode=mode,
                    )
                seen_ouids: set[int] = set()
                for p in ord_packs:
                    if p.get("unit_id") is not None:
                        ouid = int(p["unit_id"])
                        if ouid not in seen_ouids:
                            seen_ouids.add(ouid)
                            ord_unit_ids.append(ouid)
                generation_label = gen
                selected_packs.extend(ord_packs)
                selected_packets.update(ord_packets)
                selected_assignments.update(ord_assignments)

        remaining_slots = pack_limit - len(selected_packs)
        if want_skills and remaining_slots > 0:
            target_sk_packs = max(skill_quota, remaining_slots)
            if unit_ids is not None:
                sk_specs, sk_packets = build_skill_workpacks(
                    skill_state,
                    glossary=glossary,
                    unit_ids=unit_ids,
                    max_packs=target_sk_packs,
                    pack_size=skill_pack_size,
                    absorb_tail=skill_absorb_tail,
                    generation_tag=generation_label,
                )
            elif ord_unit_ids:
                sk_specs, sk_packets = build_skill_workpacks(
                    skill_state,
                    glossary=glossary,
                    unit_ids=ord_unit_ids,
                    max_packs=target_sk_packs,
                    pack_size=skill_pack_size,
                    absorb_tail=skill_absorb_tail,
                    generation_tag=generation_label,
                )
                if len(sk_specs) < target_sk_packs:
                    picked_gids = {eid for sp in sk_specs for eid in sp["entry_ids"]}
                    extra_specs, extra_packets = build_skill_workpacks(
                        skill_state,
                        glossary=glossary,
                        unit_ids=None,
                        priority_unit_ids=in_progress_units or None,
                        exclude_group_ids=picked_gids,
                        max_packs=target_sk_packs - len(sk_specs),
                        pack_size=skill_pack_size,
                        absorb_tail=skill_absorb_tail,
                        generation_tag=generation_label,
                    )
                    sk_specs.extend(extra_specs)
                    sk_packets.update(extra_packets)
            else:
                sk_specs, sk_packets = build_skill_workpacks(
                    skill_state,
                    glossary=glossary,
                    unit_ids=None,
                    priority_unit_ids=in_progress_units or None,
                    max_packs=target_sk_packs,
                    pack_size=skill_pack_size,
                    absorb_tail=skill_absorb_tail,
                    generation_tag=generation_label,
                )
            selected_packs.extend(sk_specs)
            selected_packets.update(sk_packets)

    if not selected_packs:
        return {"status": "Nothing pending — all Mimi translations are up to date!", "packs": 0}

    # Preserve the generation before retry hints and lane partitioning decorate it.
    planned_ordinary = deepcopy(ord_packs)
    if _retry:
        _retry.decorate(selected_packs, selected_packets)
    worker_groups = None
    nested_batches = None
    ws = hybrid_cfg.web_segment
    if is_hybrid:
        assert active_lanes is not None
        nested_batches = partition_nested_hybrid(
            selected_packs,
            agent_cfg=wave_cfg,
            hybrid_cfg=hybrid_cfg,
            max_batches=target_batches,
            max_packs_per_batch=None,
        )
        selected_packs = [pack for batch in nested_batches for pack in batch["packs"]]
        kept_pids = {pack["workpack_id"] for pack in selected_packs}
        selected_packets = {k: v for k, v in selected_packets.items() if k in kept_pids}
        selected_assignments = {k: v for k, v in selected_assignments.items() if k in kept_pids}
        if "github" in active_lanes and board is not None:
            try:
                github.Board(cfg.ops.credential_name).verify(board)
            except (ValueError, OSError) as exc:
                if hybrid_cfg.require_github_board or active_lanes == ["github"]:
                    raise
                warnings.append(
                    f"GitHub lane disabled for this run (board unavailable: {exc}). "
                    "Continuing with remaining lanes."
                )
                active_lanes = [item for item in active_lanes if item != "github"]
                board = None
        capacity = agent_capacity(initial_cap, selected_packs)
    elif mode == "agent":
        if target_workers is not None and target_workers > 1:
            worker_groups = partition_even_workers(selected_packs, target_workers)
        else:
            worker_groups = [selected_packs]
        capacity = agent_capacity(initial_cap, selected_packs)
    elif mode == "zip":
        worker_groups = partition_bounded_workers(
            selected_packs,
            max_workers=None,
            soft_ordinary_entries=ws.soft_ordinary_entries,
            hard_ordinary_entries=ws.hard_ordinary_entries,
            max_skill_groups=ws.max_skill_groups,
            skill_only_max_groups=ws.max_skill_groups,
            max_jp_chars=ws.max_jp_chars,
            max_packet_bytes=ws.max_packet_bytes,
            max_packs=ws.max_packs,
        )
        capacity = agent_capacity(initial_cap, selected_packs)
    else:
        worker_groups = partition_bounded_workers(
            selected_packs,
            max_workers=None,
            soft_ordinary_entries=ws.soft_ordinary_entries,
            hard_ordinary_entries=ws.hard_ordinary_entries,
            max_skill_groups=ws.max_skill_groups,
            skill_only_max_groups=ws.max_skill_groups,
            max_jp_chars=ws.max_jp_chars,
            max_packet_bytes=ws.max_packet_bytes,
            max_packs=ws.max_packs,
        )
        capacity = agent_capacity(initial_cap, selected_packs)

    with (nullcontext() if _retry else lock(manifest.operation_lock(cfg), wait_seconds=30.0)):
        if manifest.get_pointer(cfg).get("active"):
            raise ValueError("Another dispatch opened during planning")
        with prog.stage(f"Publishing {mode} job ({len(selected_packs)} pack(s))"):
            fresh_glossary = _load_active_glossary(cfg)
            if manifest.current(cfg, fresh_glossary) != identity:
                raise ValueError("Workspace identity changed during planning")
            if (fresh_glossary.resolved_units is not None
                    and fresh_glossary.resolved_units.snapshot_sha256 != identity["resolved_units_sha256"]):
                raise ValueError("Resolved units changed during planning")
            if planned_ordinary:
                with open_workspace_readonly(cfg.workspace_db_path) as conn:
                    conn.execute("BEGIN")
                    fresh_gen, fresh_packs, packets, _, assignments = manifest.verify_generation(
                        conn, cfg, fresh_glossary, identity, limit=generation_limit, mode=mode,
                    )
                if (fresh_gen != generation_label or fresh_packs != planned_ordinary
                        or packets != ord_packets or assignments != ord_assignments):
                    raise ValueError("Ordinary generation changed during planning")
            if any(p.get("pack_type") == "skill_effects" for p in selected_packs):
                if load_skill_state(skill_state_path(cfg)) != planned_skill_state:
                    raise ValueError("Skill state changed during planning")
            directory, run, _ = manifest.freeze(
                cfg, identity, generation_label, mode, capacity, selected_packs, selected_packets,
                board=board, synthetic=False, assignments=selected_assignments,
                worker_groups=worker_groups,
                nested_batches=nested_batches,
                lanes=active_lanes,
            )
            with (_retry.reservation(cfg, run, selected_packs) if _retry else nullcontext()):
                state = wizard.publish(cfg, directory, run, {"status": "PREPARED"})
            counts = {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0}
            dash_path = dashboard.render(cfg, directory, run, state, {}, {}, counts)

    clipboard_copied: bool | None = None
    agent_extra: dict[str, Any] = {}
    if is_hybrid:
        agent_extra["lanes"] = list(state.get("published_lanes") or active_lanes or ())
        agent_extra["batches"] = [b["batch_id"] for b in (run.get("batches") or ())]
        agent_extra["segments"] = [w["worker_id"] for w in run["workers"]]
        if "agent" in agent_extra["lanes"]:
            jobs_root = manifest.agent_jobs_run_dir(cfg, directory, run)
            agent_extra["job_dirs"] = [str(jobs_root / b["batch_id"]) for b in (run.get("batches") or ())]
        if "zip" in agent_extra["lanes"]:
            agent_extra["zip_files"] = [
                str(directory / "out" / name) for name in (state.get("artifacts") or {}).values()
            ]
            agent_extra["inbox_dir"] = str(manifest.root(cfg) / "inbox")
        if state.get("publication_sha"):
            agent_extra["publication_sha"] = state["publication_sha"]
        if state.get("github_shards"):
            agent_extra["github_shards"] = list(state["github_shards"].keys())
    elif mode == "github":
        if state.get("publication_sha"):
            agent_extra["publication_sha"] = state["publication_sha"]
        if state.get("github_shards"):
            agent_extra["github_shards"] = list(state["github_shards"].keys())
    elif mode == "agent":
        jobs_root = manifest.agent_jobs_run_dir(cfg, directory, run)
        job_dir = jobs_root / run["workers"][0]["worker_id"]
        ptypes = sorted({str(p.get("pack_type") or "ordinary") for p in run["workers"][0]["packs"]})
        if len(run["workers"]) == 1:
            prompt_text = agent_job.prompt(
                run["run_id"],
                run["workers"][0]["worker_id"],
                job_dir=job_dir,
                pack_types=ptypes,
                project_root=cfg.project_root,
                total_workers=1,
            )
            agent_extra["job_dir"] = str(job_dir)
            agent_extra["prompt_file"] = str(job_dir / "PROMPT.txt")
            clipboard_copied = agent_job.copy_to_clipboard(prompt_text)
            agent_extra["clipboard_copied"] = clipboard_copied
        else:
            agent_extra["job_dirs"] = [str(jobs_root / w["worker_id"]) for w in run["workers"]]
            agent_extra["workers"] = [w["worker_id"] for w in run["workers"]]

    if (mode == "agent" or (is_hybrid and "agent" in (agent_extra.get("lanes") or ()))) and cfg.ops.agent_jobs_dir is not None:
        jobs_base = cfg.ops.agent_jobs_dir.resolve()
        if not jobs_base.is_relative_to(cfg.project_root.resolve()):
            warnings.append(
                f"ops.agent_jobs_dir ({jobs_base}) is outside {cfg.project_root.resolve()}; "
                "IDE agents restricted to this workspace may report 'workspace inaccessible'. "
                "Set ops.agent_jobs_dir inside 'workspace/agent_jobs' or open the job folder directly."
            )

    if is_hybrid:
        should_open_browser = open_browser and hybrid_cfg.auto_open_dashboard
    else:
        should_open_browser = open_browser
    opened = wizard.open_dashboard(dash_path, should_open_browser, url=dashboard_url)
    result: dict[str, Any] = {
        "status": state["status"],
        "dispatch_id": run["run_id"],
        "mode": mode,
        "packs": len(selected_packs),
        "worker_count": len(run["workers"]),
        "deferred": deferred,
        "pack_types": run.get("pack_types", ["ordinary"]),
        "entries": sum(len(p["entry_ids"]) for p in selected_packs),
        "dashboard": str(dash_path),
        "warnings": warnings,
        **opened,
        **agent_extra,
    }
    if mode == "zip":
        result["zip_files"] = [
            str(directory / "out" / name) for name in (state.get("artifacts") or {}).values()
        ]
        result["inbox_dir"] = str(manifest.root(cfg) / "inbox")
    return result


def auto_status(
    cfg: MimiConfig,
    *,
    open_browser: bool = False,
    check_github: bool = False,
    dashboard_url: str | None = None,
) -> dict[str, Any]:
    """Refresh static worker_dashboard.html with full read-only health snapshot."""
    pointer = manifest.get_pointer(cfg)
    if not pointer.get("active") and not pointer.get("run_id"):
        return {"active": False, "status": "No active dispatch"}
    report = health.inspect_dispatch_health(cfg, check_github=check_github)
    directory, run, sha, state = manifest.load_run(cfg)
    diagnostics: list[str] = list(report.get("global_issues") or ())
    inventory_failed = False
    try:
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            _, receipts, _ = collector.inventory(conn, run, sha, {})
    except (OSError, SQLiteError, ValueError, KeyError) as exc:
        receipts = {}
        inventory_failed = True
        diagnostics.append(f"Receipt inventory error: {exc}")
    dash_path = dashboard.render(
        cfg,
        directory,
        run,
        state,
        {},
        receipts,
        report["review"],
        stale=bool(report["db"].get("snapshot_drift")) or inventory_failed,
        health_report=report,
    )
    opened = wizard.open_dashboard(dash_path, open_browser, url=dashboard_url)
    return {
        "active": bool(report["active"]),
        "dispatch_id": run["run_id"],
        "mode": run["mode"],
        "status": state["status"],
        "collected_packs": len(receipts),
        "total_packs": sum(len(w["packs"]) for w in run["workers"]),
        "dashboard": str(dash_path),
        "diagnostics": diagnostics,
        "health": report,
        **opened,
    }


def auto_collect_apply(
    cfg: MimiConfig,
    *,
    dispatch_id: str | None = None,
    worker_id: str | None = None,
    lane: str | None = None,
    finalize_partial: bool = False,
    reconcile_missing: bool = False,
    force_overwrite_manual: bool = False,
    confirmed_destinations: dict[str, dict[str, str]] | None = None,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Collect verified worker outputs incrementally, auto-promote, and apply to 0_MasterDB/."""
    manifest.root(cfg)
    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        if confirmed_destinations is not None:
            wizard.guard_active_dispatch(cfg, output=True)
        with WorkspaceStore(cfg.workspace_db_path) as store:
            pending = scan_pending_apply_manifests(
                archive_dir=cfg.archive_dir, store=store, tl_root=cfg.priconne_tl_root,
                tl_text_dir=cfg.tl_text_dir)
            if pending:
                raise InterruptedApplyError(pending)
        collector.reconcile_skill_journal(cfg)
        return _collect_apply_locked(
            cfg, dispatch_id=dispatch_id, worker_id=worker_id, lane=lane,
            finalize_partial=finalize_partial, reconcile_missing=reconcile_missing,
            force_overwrite_manual=force_overwrite_manual,
            confirmed_destinations=confirmed_destinations, progress=progress,
        )


def _collect_apply_locked(
    cfg: MimiConfig,
    *,
    dispatch_id: str | None = None,
    worker_id: str | None = None,
    lane: str | None = None,
    finalize_partial: bool = False,
    reconcile_missing: bool = False,
    force_overwrite_manual: bool = False,
    confirmed_destinations: dict[str, dict[str, str]] | None = None,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    prog = get_progress(progress)
    manifest.root(cfg)
    glossary = _load_active_glossary(cfg)
    pointer = manifest.get_pointer(cfg)

    collect_summary: dict[str, Any] | None = None
    dispatch_closed = False
    should_close = False
    all_done = False

    if dispatch_id is not None or pointer.get("active"):
        pointer = manifest.get_pointer(cfg)
        if dispatch_id is not None and not pointer.get("active"):
            raise ValueError(f"No active dispatch matching --dispatch-id {dispatch_id!r}")
        if pointer.get("active"):
            directory, run, sha, state = manifest.load_run(cfg, dispatch_id)
            is_scoped = worker_id is not None or lane is not None
            is_multi_target = len(run.get("batches") or ()) > 1 or len(run["workers"]) > 1
            if finalize_partial and is_scoped and is_multi_target:
                raise ValueError(
                    "Cannot combine --finalize-partial with --worker/--lane on a multi-worker "
                    "or multi-batch dispatch. Run scoped collect without --finalize-partial, "
                    "or run unscoped --finalize-partial to close the full dispatch."
                )
            wizard.record_event(directory, "auto_collect_apply", worker=worker_id, lane=lane)
            want_partial = finalize_partial
            with prog.stage(f"Collecting {run['mode']} worker outputs"):
                code, col_res, receipts = collector.collect(
                    cfg, glossary, directory, run, sha, state,
                    dry_run=False, require_all=False,
                    promote_clean=True,
                    include_partial=want_partial,
                    reconcile_missing=reconcile_missing,
                    worker_ids=[worker_id] if worker_id else None,
                    lanes=[lane] if lane else None,
                    tolerate_live_writes=(worker_id is None and not finalize_partial),
                    progress=progress,
                )
            has_parse_errors = bool(col_res.get("errors"))
            total_packs = sum(len(w["packs"]) for w in run["workers"])
            all_done = (
                len(receipts) == total_packs
                and not col_res["cleanup_pending"]
                and not has_parse_errors
            )
            # Keep dispatch open (PARTIAL) until all packs collect or unscoped --finalize-partial.
            can_finalize_partial = want_partial and (not is_scoped or not is_multi_target)
            should_close = all_done or (
                can_finalize_partial
                and not has_parse_errors
                and not col_res["cleanup_pending"]
                and (
                    bool(receipts)
                    or col_res["committed"]
                    or col_res["partial_ordinary_committed"]
                    or col_res["skill_verified"]
                    or col_res["skill_held"]
                )
            )
            holds = len({
                (pid, eid) for worker in col_res["workers"].values()
                for pid, entries in (worker.get("held") or {}).items() for eid in entries
            })
            should_close = should_close and not (holds or col_res["skill_held"] or col_res["skill_errors"])
            if receipts:
                state = wizard.save_state(directory, state, "PARTIAL")
            # Refresh full-dispatch dashboard without re-decoding every worker pack on scoped collect.
            dash_health = None
            dash_progress = col_res["workers"]
            if worker_id is not None or lane is not None:
                try:
                    dash_health = health.inspect_dispatch_health(cfg, check_github=False)
                    dash_progress = {}
                except (OSError, ValueError, KeyError):
                    pass
            dashboard.render(
                cfg, directory, run, state, dash_progress, receipts, col_res,
                health_report=dash_health,
            )
            collect_summary = {
                "dispatch_id": run["run_id"],
                "mode": run["mode"],
                "exit_code": code,
                "committed": col_res["committed"],
                "new_packs": col_res["new_packs"],
                "partial_ordinary_committed": col_res["partial_ordinary_committed"],
                "skill_verified": col_res["skill_verified"],
                "skill_held": col_res["skill_held"],
                "skill_errors": col_res["skill_errors"],
                "hard_flags": col_res["hard_flags"],
                "soft_flags": col_res["soft_flags"],
                "pending_packs": col_res["pending"],
                "cleanup_pending": col_res["cleanup_pending"],
                "diagnostics": col_res.get("diagnostics", []),
                "dispatch_closed": dispatch_closed,
                "isolated": col_res.get("isolated", 0),
                "held_count": holds,
                "errors": col_res.get("errors", []),
            }
    # Fail closed before exporting if strict import/parse errors blocked collection.
    if collect_summary is not None and collect_summary.get("errors"):
        return {
            "collected": collect_summary,
            "applied": None,
        }

    # Apply unified 0_MasterDB/ tree (ordinary literals + pattern rules + compiled skill effects)
    # Zero unmanaged file reads or retirement (retire_duplicates="none", skip_unmanaged_scan=True)
    sk_path = skill_state_path(cfg)
    has_new_commits = bool(
        collect_summary
        and (collect_summary.get("committed") or collect_summary.get("partial_ordinary_committed"))
    )
    with WorkspaceStore(cfg.workspace_db_path) as store:
        literal_summary = None
        convergence_summary = None
        snap_row = store.latest_snapshot()
        has_drafts_or_open = bool(
            store.conn.execute(
                "SELECT 1 FROM entries e JOIN translations t ON t.entry_id=e.entry_id "
                "WHERE e.presence_status='ACTIVE' AND t.status='DRAFT' AND t.source_sha256=e.source_sha256 LIMIT 1"
            ).fetchone()
        ) or (
            ledger_available(store.conn)
            and bool(store.conn.execute("SELECT 1 FROM isolation_ledger WHERE state='OPEN' LIMIT 1").fetchone())
        )
        can_self_heal_iso = (not bool(manifest.get_pointer(cfg).get("active"))) or should_close
        if snap_row is not None and (should_close or has_new_commits or has_drafts_or_open):
            convergence_summary = _converge_zero_token_unlocked(
                cfg,
                store=store,
                glossary=glossary,
                snapshot_id=int(snap_row["snapshot_id"]),
                include_stage0_isolations=can_self_heal_iso,
                progress=prog,
            )
            literal_summary = convergence_summary.get("literals")
        exp_res = export_translations(
            isolate_defects=True,
            store=store,
            tl_root=cfg.priconne_tl_root,
            tl_text_dir=cfg.tl_text_dir,
            staging_dir=cfg.staging_dir,
            archive_dir=cfg.archive_dir,
            pattern_rules_path=cfg.pattern_rules_path,
            min_status="REVIEWED",
            apply_to_tl=True,
            retire_duplicates="none",
            include_skill_action_literals=cfg.include_skill_action_literals,
            newline_strip=cfg.newline_strip,
            defer_manual_review_names=True,
            skill_state_path=sk_path if sk_path.is_file() else None,
            extraction_schema_path=cfg.extraction_schema_path,
            skip_unmanaged_scan=True,
            reconcile_missing=reconcile_missing,
            force_overwrite_manual=force_overwrite_manual and (collect_summary is None or should_close),
            confirmed_destinations=confirmed_destinations,
            progress=progress,
        )

    if collect_summary is not None:
        exp_res.held_count = collect_summary["held_count"]
    # Operator flows can release verified receipts independently of file delivery.
    # A blocked export never authorizes closing a partially recovered wave.
    if should_close and (
        exp_res.applied or exp_res.outcome in ("clean_empty", "all_isolated")
        or (all_done and exp_res.outcome == "blocked")
    ):
        if all_done:
            state = wizard.save_state(directory, state, "RECEIVED")
        else:
            state = wizard.save_state(directory, state, "CLOSED", closed_at=manifest.timestamp(),
                                      partial_recovered=True)
        wizard.release(cfg)
        collect_summary["dispatch_closed"] = True
        dashboard.render(cfg, directory, run, state, dash_progress, receipts, col_res)
    next_action = None
    if exp_res.outcome == "blocked":
        next_action = (
            "Game files unchanged. Finish the open job with Option 2 before resolving files."
            if collect_summary and not collect_summary["dispatch_closed"] else
            "Game files unchanged. Resolve the paths below and retry [2]. No new job needed."
        )
    elif exp_res.outcome in ("partial_success", "all_isolated") or (collect_summary and collect_summary["isolated"]):
        next_action = "Use Option 5 after collection to recheck isolated entries before sending any for translation."
    return {
        "collected": collect_summary,
        "applied": exp_res.to_dict(),
        "literals": literal_summary,
        "convergence": convergence_summary,
        **({"next_action": next_action} if next_action else {}),
    }


def _count_unexported_updates(conn) -> int:
    """Count active REVIEWED/APPROVED literal rows updated in mimi.db after the last export."""
    row = conn.execute("SELECT MAX(updated_at) FROM managed_files").fetchone()
    last_export = str(row[0] or "") if row else ""
    if not last_export:
        return int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM entries e
                JOIN translations t ON t.entry_id = e.entry_id AND t.source_sha256 = e.source_sha256
                WHERE e.presence_status = 'ACTIVE'
                  AND e.export_mode = 'literal'
                  AND t.status IN ('REVIEWED', 'APPROVED')
                  AND TRIM(COALESCE(t.en_text, '')) != ''
                """
            ).fetchone()[0]
        )
    return int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM entries e
            JOIN translations t ON t.entry_id = e.entry_id AND t.source_sha256 = e.source_sha256
            WHERE e.presence_status = 'ACTIVE'
              AND e.export_mode = 'literal'
              AND t.status IN ('REVIEWED', 'APPROVED')
              AND TRIM(COALESCE(t.en_text, '')) != ''
              AND t.updated_at > ?
            """,
            (last_export,),
        ).fetchone()[0]
    )


def _reconcile_drafts_unlocked(
    cfg: MimiConfig,
    store: WorkspaceStore,
    glossary: Any,
    *,
    dry_run: bool = False,
    run_post_materialize: bool = True,
) -> dict[str, Any]:
    """Re-evaluate & script-auto-fix existing DRAFT rows inside an already-locked WorkspaceStore."""
    import json as _json

    from mimi.db.store import utc_now_iso
    from mimi.glossary.assignment import Assignment
    from mimi.glossary.contexts import is_literal_name_field, resolve_entry_context
    from mimi.glossary.placeholder import GlossaryPlaceholderEngine
    from mimi.workpack.validator import (
        auto_fix_v4_avoid_en,
        normalize_latin_middot_en,
    )

    v4_engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
    fixer = Assignment(glossary.active_dir, rule_view_data=glossary.rule_view_data)
    resolved_display_by_jp: dict[str, set[str]] = {}
    if glossary.resolved_units is not None:
        for uinfo in (glossary.resolved_units.units or {}).values():
            if isinstance(uinfo, dict) and uinfo.get("name") and uinfo.get("display"):
                resolved_display_by_jp.setdefault(str(uinfo["name"]).strip(), set()).add(
                    str(uinfo["display"]).strip()
                )

    promoted = 0
    auto_fixed = 0
    kept_draft = 0
    hard_failed = 0
    samples_promoted: list[dict[str, Any]] = []
    samples_kept: list[dict[str, Any]] = []
    literal_summary: dict[str, Any] | None = None

    rows = store.conn.execute(
        """
        SELECT e.*, t.en_text, t.status AS tl_status, t.origin AS tl_origin,
               t.origin_ref AS tl_origin_ref, t.source_sha256 AS tl_source_sha256,
               t.validation_json AS tl_validation_json
        FROM entries e
        JOIN translations t ON t.entry_id = e.entry_id
        WHERE e.presence_status = 'ACTIVE'
          AND t.status = 'DRAFT' AND t.origin NOT IN ('human', 'mimi_repair')
          AND t.source_sha256 = e.source_sha256
          AND TRIM(COALESCE(t.en_text, '')) != ''
        ORDER BY e.source_table, e.field_path, e.entry_id
        """
    ).fetchall()

    to_promote: list[tuple[dict[str, Any], str, dict[str, Any]]] = []
    for raw in rows:
        row = dict(raw)
        tbl = str(row["source_table"])
        fld = str(row["field_path"])
        jp = str(row["decoded_jp"])
        en_text = str(row["en_text"]).strip()
        row_auto_fixes: list[dict[str, Any]] = []

        prior_v4_flags: list[str] = []
        try:
            old_val = _json.loads(str(row.get("tl_validation_json") or "{}"))
            if isinstance(old_val, dict):
                prior_v4_flags = [str(f) for f in (old_val.get("v4_flags") or ()) if str(f)]
        except ValueError:
            prior_v4_flags = []

        blocking_flags: list[str] = []
        advisory_flags: list[str] = []
        for flg in prior_v4_flags:
            if (
                flg.startswith(("Review ambiguous reference:", "Self-reference drop"))
                or flg == "fix_name: ambiguous or unknown name"
            ):
                advisory_flags.append(flg)
            elif flg.startswith("fix_name:"):
                # Re-evaluate fix_name live against current Glossary v4.
                continue
            else:
                blocking_flags.append(flg)

        if is_literal_name_field(tbl, fld):
            canonical_displays = resolved_display_by_jp.get(jp.strip())
            if not (canonical_displays and en_text in canonical_displays):
                fn_res = fixer.fix_name(str(row["entry_id"]), jp, en_text)
                if fn_res.before is not None:
                    row_auto_fixes.append(
                        {"kind": "fix_name", "before": fn_res.before, "after": fn_res.value}
                    )
                    en_text = fn_res.value
                elif fn_res.flag == "ambiguous or unknown name":
                    if f"fix_name: {fn_res.flag}" not in advisory_flags:
                        advisory_flags.append(f"fix_name: {fn_res.flag}")
                elif fn_res.flag is not None:
                    blocking_flags.append(f"fix_name: {fn_res.flag}")

        pre_autofix_en = en_text
        en_text, middot_fixes = normalize_latin_middot_en(en_text)
        row_auto_fixes.extend(middot_fixes)
        entry_gctx = resolve_entry_context(tbl, fld, str(row["category"]))
        en_text, avoid_fixes = auto_fix_v4_avoid_en(
            jp, en_text, engine=v4_engine, context=entry_gctx
        )
        row_auto_fixes.extend(avoid_fixes)

        vres = validate_translation(
            entry=row,
            en_text=en_text,
            glossary=glossary,
            val_config=cfg.validation,
            newline_strip=cfg.newline_strip,
            store=store,
            expected_source_sha=str(row["source_sha256"]),
            engine=v4_engine,
            ack_warnings=False,
            v4_flags=blocking_flags or None,
        )
        if (middot_fixes or avoid_fixes) and not vres.ok:
            orig_vres = validate_translation(
                entry=row,
                en_text=pre_autofix_en,
                glossary=glossary,
                val_config=cfg.validation,
                newline_strip=cfg.newline_strip,
                store=store,
                expected_source_sha=str(row["source_sha256"]),
                engine=v4_engine,
                ack_warnings=False,
                v4_flags=blocking_flags or None,
            )
            if orig_vres.ok:
                en_text = pre_autofix_en
                vres = orig_vres
                row_auto_fixes = [f for f in row_auto_fixes if f.get("kind") == "fix_name"]

        if not vres.ok:
            hard_failed += 1
            if len(samples_kept) < 15:
                samples_kept.append(
                    {"field": f"{tbl}.{fld}", "jp": jp[:40], "en": en_text[:40], "reason": vres.errors[0].message}
                )
            continue
        if vres.soft_flags:
            kept_draft += 1
            if len(samples_kept) < 15:
                samples_kept.append(
                    {
                        "field": f"{tbl}.{fld}",
                        "jp": jp[:40],
                        "en": en_text[:40],
                        "reason": vres.soft_flags[0].message,
                    }
                )
            continue

        val_doc = vres.to_dict()
        if advisory_flags:
            val_doc["v4_advisories"] = advisory_flags
        if row_auto_fixes:
            val_doc["auto_fixes"] = row_auto_fixes
            auto_fixed += 1
        to_promote.append((row, en_text, val_doc))
        if len(samples_promoted) < 15:
            samples_promoted.append({"field": f"{tbl}.{fld}", "jp": jp[:40], "en": en_text[:40]})

    promoted = len(to_promote)
    if not dry_run and to_promote:
        now = utc_now_iso()
        with store.transaction() as conn:
            for row, en_text, val_doc in to_promote:
                eid = str(row["entry_id"])
                sha = str(row["source_sha256"])
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=sha,
                    en_text=en_text,
                    status="REVIEWED",
                    origin=str(row["tl_origin"] or "worker_agent"),
                    origin_ref=str(row["tl_origin_ref"] or "reconcile_drafts"),
                    validation=val_doc,
                    now_iso=now,
                    commit=False,
                    allow_overwrite_protected=False,
                )
                if ledger_available(conn):
                    conn.execute(
                        """
                        UPDATE isolation_ledger
                        SET state='RESOLVED', resolved_at=?, updated_at=?,
                            reserved_dispatch_id=NULL, resolution_note='Reconciled clean draft'
                        WHERE target_type='ordinary' AND target_id=? AND source_sha256=?
                          AND state='OPEN' AND dispatch_id!='export'
                          AND reason_code NOT IN ('CONFLICT_UNRESOLVABLE','INVALID_ENEMY_SLOT',
                                                  'ENEMY_LITERAL_COLLISION','CODEC_ROUNDTRIP_FAIL')
                        """,
                        (now, now, eid, sha),
                    )
        if run_post_materialize:
            snap_row = store.latest_snapshot()
            if snap_row is not None:
                sid = int(snap_row["snapshot_id"])
                ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=glossary)
                materialize_v4_unit_names(store, snapshot_id=sid, ctx=ctx)
                literal_summary = materialize_literals(store, snapshot_id=sid, ctx=ctx).to_dict()
                del ctx

    return {
        "dry_run": dry_run,
        "scanned_drafts": len(rows),
        "promoted" if not dry_run else "would_promote": promoted,
        "auto_fixed": auto_fixed,
        "kept_draft": kept_draft,
        "hard_failed": hard_failed,
        "literals": literal_summary,
        "samples_promoted": samples_promoted,
        "samples_kept": samples_kept,
    }


def _converge_zero_token_unlocked(
    cfg: MimiConfig,
    *,
    store: WorkspaceStore,
    glossary: Any,
    snapshot_id: int,
    include_stage0_isolations: bool = True,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Run deterministic 5-stage zero-token self-healing convergence inside an already-locked store."""
    from .retry_isolated import recover_open_isolations_stage0

    prog = progress or ProgressReporter(enabled=False)

    # Stage 1: Reconcile & script-auto-fix DRAFT rows
    has_drafts = bool(
        store.conn.execute(
            "SELECT 1 FROM entries e JOIN translations t ON t.entry_id=e.entry_id "
            "WHERE e.presence_status='ACTIVE' AND t.status='DRAFT' AND t.source_sha256=e.source_sha256 LIMIT 1"
        ).fetchone()
    )
    if has_drafts:
        with prog.stage("Reconciling & auto-fixing drafts"):
            drafts_res = _reconcile_drafts_unlocked(
                cfg, store, glossary, dry_run=False, run_post_materialize=False
            )
    else:
        drafts_res = {"scanned_drafts": 0, "promoted": 0, "auto_fixed": 0, "kept_draft": 0, "hard_failed": 0}

    # Stage 2: Align canonical Glossary v4 exact-match fields
    with prog.stage("Aligning Glossary v4 exact terms"):
        align_res = align_glossary_v4_exact(
            store, glossary=glossary, newline_strip=cfg.newline_strip, dry_run=False
        )

    # Stage 3: Materialize canonical v4 unit names & shadows (unlocking sibling deadlocks)
    ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=glossary)
    with prog.stage("Materializing canonical v4 names"):
        mat = materialize_v4_unit_names(store, snapshot_id=snapshot_id, ctx=ctx)
        shadow = materialize_v4_shadow_names(store, snapshot_id=snapshot_id, ctx=ctx)

    # Stage 4 (before literals): Stage-0 zero-token recovery of OPEN isolations
    iso_res: dict[str, Any] = {"stage0_recovered": 0, "stage1_repaired": 0, "auto_resolved": 0}
    if (
        include_stage0_isolations
        and ledger_available(store.conn)
        and store.conn.execute("SELECT 1 FROM isolation_ledger WHERE state='OPEN' LIMIT 1").fetchone()
    ):
        del ctx
        with prog.stage("Recovering open isolations (Stage-0)"):
            iso_res = recover_open_isolations_stage0(cfg, store=store, glossary=glossary, dry_run=False)
        ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=glossary)

    # Stage 5: Materialize deterministic derived literals
    with prog.stage("Materializing deterministic literals"):
        literals = materialize_literals(store, snapshot_id=snapshot_id, ctx=ctx)
        excluded = isolated_entries(store.conn) | rejected_generated(ctx)
        updates = dict(shared_translations(store, ctx, glossary, ctx.by_id, excluded, cfg.validation))
        with store.transaction():
            apply_shared_translations(store, updates, ctx.data_version)
    del ctx

    return {
        "drafts": drafts_res,
        "aligned": align_res,
        "names": mat.to_dict(),
        "shadows": shadow.to_dict(),
        "isolations": iso_res,
        "shared_translations": len(updates),
        "literals": literals.to_dict(),
    }


def reconcile_drafts(
    cfg: MimiConfig,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Re-evaluate & script-auto-fix existing DRAFT translations and promote clean rows to REVIEWED."""
    glossary = _load_active_glossary(cfg)
    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        with WorkspaceStore(cfg.workspace_db_path) as store:
            return _reconcile_drafts_unlocked(
                cfg, store, glossary, dry_run=dry_run, run_post_materialize=True
            )


def align_glossary_v4(
    cfg: MimiConfig,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deterministically align exact-match rows to canonical Glossary v4 spellings (0 LLM tokens)."""
    glossary = _load_active_glossary(cfg)
    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        with WorkspaceStore(cfg.workspace_db_path) as store:
            res = align_glossary_v4_exact(
                store,
                glossary=glossary,
                newline_strip=cfg.newline_strip,
                dry_run=dry_run,
            )
            if not dry_run and res.get("aligned", 0) > 0:
                snap_row = store.latest_snapshot()
                if snap_row is not None:
                    sid = int(snap_row["snapshot_id"])
                    ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=glossary)
                    res["unit_names"] = materialize_v4_unit_names(store, snapshot_id=sid, ctx=ctx).to_dict()
                    res["literals"] = materialize_literals(store, snapshot_id=sid, ctx=ctx).to_dict()
                    del ctx
    return res


def _format_kyouka_banner_line(ks: dict[str, Any]) -> str | None:
    status = str(ks.get("status") or "")
    if not ks.get("attempted") and status != "skipped_active_dispatch":
        return None
    sec = (int(ks.get("elapsed_ms") or 0)) / 1000.0
    prev_v = ks.get("previous_truth_version")
    cur_v = ks.get("truth_version") or "unknown"
    if status == "updated":
        ver_label = f"v{prev_v} -> v{cur_v}" if prev_v and prev_v != cur_v else f"v{cur_v}"
        return f"  Kyouka Sync   :  Updated ({ver_label}, {sec:.1f}s)"
    if status == "up_to_date":
        return f"  Kyouka Sync   :  Up to date (v{cur_v}, {sec:.1f}s)"
    if status == "rebuilt_local":
        return f"  Kyouka Sync   :  Rebuilt locally (v{cur_v}, {sec:.1f}s)"
    if status == "offline_fallback":
        return f"  Kyouka Sync   :  Offline fallback (using local v{cur_v})"
    if status == "skipped_active_dispatch":
        return "  Kyouka Sync   :  Skipped (active job open)"
    if status == "error":
        return "  Kyouka Sync   :  Failed (continuing with local DB; see warning below)"
    return None


def _print_banner(sync_info: dict[str, Any], *, dashboard_url: str | None = None) -> None:
    ver = sync_info["game_version"] or "unknown"
    sha = sync_info["db_short_sha"]
    ord_info = sync_info["ordinary"]
    sk_info = sync_info["skills"]
    total_done = sync_info["total_done_by_mimi"]
    total_pending = sync_info["total_pending"]
    active = sync_info["active_dispatch"]

    print("")
    print("=" * 68)
    print(f"  Leave-it-to-Mimi  |  MasterDB v{ver} ({sha})")
    print("=" * 68)
    ks_line = _format_kyouka_banner_line(sync_info.get("kyouka_sync") or {})
    if ks_line:
        print(ks_line)
    pat_cov = int(ord_info.get("pattern_covered") or 0)
    pat_suffix = f" (+{pat_cov:,} via pattern rules)" if pat_cov else ""
    print(
        f"  DB Progress   :  {total_done:,} translated{pat_suffix}  |  {total_pending:,} pending  "
        f"({ord_info['pending']:,} text + {int(sk_info.get('pending', 0)):,} skills)"
    )
    literals = sync_info.get("materialization", {}).get("literals")
    if literals:
        print(
            f"  Literals      :  {literals['materialized']:,} written, "
            f"{literals['waiting_for_base']:,} waiting for a base"
        )
    if ord_info.get("drafts"):
        print(
            f"  Drafts        :  {ord_info['drafts']:,} waiting for checks. [2] Recheck, [R] review remaining. "
            "Soft warnings alone need no new translation."
        )
    unexported = int(sync_info.get("unexported_updates") or 0)
    if unexported:
        print(
            f"  Unexported    :  {unexported:,} reviewed or approved updates "
            "(run Option 2 to update 0_MasterDB/)"
        )
    if ord_info.get("flagged") or sk_info.get("held"):
        print(
            f"  Needs Retry   :  {ord_info.get('flagged', 0):,} flagged text, "
            f"{int(sk_info.get('held', 0)):,} held skills. [1] Resume translation"
        )
    open_iso = int(sync_info.get("open_isolations") or ord_info.get("open_isolations") or 0)
    if open_iso:
        print(f"  Set aside     :  {open_iso:,} entries. [5] Check locally before translating again")
    if ord_info.get("manual_review_deferred"):
        print(
            f"  Deferred Info :  {ord_info['manual_review_deferred']:,} v4 names need manual review "
            "(won't block export)"
        )
    if sync_info.get("bootstrap"):
        b = sync_info["bootstrap"]
        if b["ordinary_restored"] or b["skills_verified"] or b["skills_stale"]:
            print(
                f"  Bootstrapped  :  {b['ordinary_restored']:,} text, {b['skills_verified']:,} skills verified, "
                f"{b['skills_stale']:,} stale (from 0_MasterDB/)"
            )
    if sync_info.get("global_import"):
        gm = sync_info["global_import"]
        print(
            f"  Global Import :  {gm['imported_pk']:,} PK + {gm['propagated_siblings']:,} sibling(s) "
            f"[{gm['source_tag']}]"
        )
    if active:
        if active.get("error"):
            print(
                f"  Active Job    :  {active['run_id']} ({active['mode']}, "
                f"status degraded: {active['error']})"
            )
        else:
            print(
                f"  Active Job    :  {active['run_id']} ({active['mode']}, "
                f"{active['collected_packs']}/{active['total_packs']} packs collected)"
            )
            if active["collected_packs"] == active["total_packs"]:
                print("  [2] Finish collection and check game files. No new job needed.")
            else:
                print("  [1] Resume workers. [2] Collect completed packs without closing unfinished work.")
    else:
        print("  Active Job    :  None")
    if dashboard_url:
        print(f"  Live Dashboard:  {dashboard_url}")
    for w in sync_info.get("warnings", ()):
        print(f"  [!] {w}")
    print("-" * 68)
    print("  1. Start / Resume Translation   (pick worker mode -> opens HTML)")
    print("  2. Collect & Apply to Game      (validate + write to 0_MasterDB/)")
    print("  3. Undo Last Apply              (safe LIFO rollback)")
    print("  4. Hard Delete / Reset          (reset DB, jobs, 0_MasterDB, or all)")
    print("  5. Retry Isolated Entries       (local checks first, workers if needed)")
    print("  6. Audit and repair             (inspect, review, preview, apply)")
    print("  R. Review drafts and approve warnings")
    print("  0. Exit")
    print("=" * 68)


def _handle_active_resume(
    cfg: MimiConfig,
    active: dict[str, Any],
    *,
    dashboard_url: str | None = None,
) -> None:
    dash = Path(active["dashboard"])
    if dashboard_url or dash.is_file():
        wizard.open_dashboard(dash, True, url=dashboard_url)
    print(f"\nActive job: {active['run_id']} ({active['mode']})")
    if active.get("error"):
        print(f"  [!] Active job issue: {active['error']}")
    if dashboard_url:
        print(f"Live Dashboard: {dashboard_url}")
    print(f"Static Fallback: {dash}")
    print("  [Enter] Back   [C] Collect & Apply now   [X] Close/Discard job")
    choice = input("Select action: ").strip().lower()
    if choice == "c":
        _run_collect_ui(cfg)
    elif choice == "x":
        confirm = input(f"Close active job {active['run_id']}? [y/N]: ").strip().lower()
        if confirm == "y":
            with lock(manifest.operation_lock(cfg)):
                if not manifest.get_pointer(cfg).get("active"):
                    print("Job already closed.")
                    return
                directory, _run, _sha, state = manifest.load_run(cfg, active["run_id"])
                wizard.save_state(directory, state, "CLOSED", closed_at=manifest.timestamp())
                wizard.release(cfg)
            print("Active job closed.")


def _run_collect_ui(cfg: MimiConfig) -> None:
    result = auto_collect_apply(cfg, progress=ProgressReporter())
    show_collect_result(cfg, result, interactive=True)


def _sync_reviewed_files(cfg: MimiConfig, files: dict[str, str], *, warnings: set[str] | None = None):
    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        wizard.guard_active_dispatch(cfg, output=True)
        glossary = _load_active_glossary(cfg)
        with WorkspaceStore(cfg.workspace_db_path) as store:
            synced = sync_manual_edits(
                store=store, tl_text_dir=cfg.tl_text_dir, glossary=glossary,
                val_config=cfg.validation, newline_strip=cfg.newline_strip,
                archive_dir=cfg.archive_dir, reviewed_files=files,
                ack_warnings=bool(warnings), reviewed_warnings=warnings, ack_reason="Reviewed manual edits in Mimi",
            )
    print(f"Synced {synced['files_synced']} file(s). Still blocked: {synced['files_blocked']}.")
    for field in ("blocked_reasons", "validation_errors"):
        for detail in synced.get(field, ()):
            print(f"  {detail}")
    return synced


def show_collect_result(cfg: MimiConfig, result: dict[str, Any], *, interactive: bool) -> dict[str, Any]:
    """Keep the original collection receipt when retrying just the file delivery."""
    collected = result.get("collected")
    attempted = {}
    while True:
        _print_collect_result(result)
        app = result.get("applied") or {}
        if app.get("applied") and (app["files_planned"] or app.get("removed_files")):
            print(f"Backup: {cfg.archive_dir / app['run_id']}  |  [3] Undo latest apply")
        if (not interactive or app.get("outcome") != "blocked"
                or (collected and not collected.get("dispatch_closed"))):
            break
        issues = app.get("blocked_destinations", {})
        modified = {p: d["sha256"] for p, d in issues.items() if d["reason"] == "modified"}
        can_sync = modified != attempted and bool(modified)
        can_replace = bool(issues) and all(d["reason"] != "protected" for d in issues.values())
        missing_only = all(d["reason"] == "missing" for d in issues.values())
        if can_sync:
            print("[S] Save valid edited files as approved human translations in Mimi. "
                  "Skipped files stay intact. Undo cannot reverse this import.")
        if can_replace:
            if missing_only:
                print("[M] Reconcile the listed missing paths from Mimi (Option 3 can undo).")
            else:
                print("[F] Back up and replace or remove ALL listed files as shown, including extra lines. "
                      "Reconcile missing paths too. [3] restores the previous files.")
        if not (can_sync or can_replace):
            break
        try:
            choice = input("[Enter] Keep files and return | Choose action: ").strip().lower()
        except EOFError:
            break
        if choice == "s" and can_sync:
            attempted = modified
            synced = _sync_reviewed_files(cfg, modified)
            warnings = synced.get("warning_files")
            if warnings and wizard.confirm("Accept the warnings shown and sync eligible files?"):
                _sync_reviewed_files(cfg, warnings, warnings=set(synced["warning_fingerprints"]))
        elif not can_replace or choice != ("m" if missing_only else "f"):
            break
        result = auto_collect_apply(
            cfg, progress=ProgressReporter(), confirmed_destinations=issues,
            force_overwrite_manual=choice == "f", reconcile_missing=choice in ("f", "m"),
        )
    return {**result, "collected": collected}


def _print_collect_result(res: dict[str, Any]) -> None:
    if res.get("next_action"):
        print(res["next_action"])
    col = res.get("collected")
    app = res["applied"]
    print("")
    if col:
        print(
            f"Collected job {col['dispatch_id']}: "
            f"{len(col['new_packs'])} complete pack(s), "
            f"{col['skill_verified']} verified skill(s), "
            f"{col['hard_flags']} flagged, {col['soft_flags']} soft-warning, "
            f"{col['skill_held']} held."
        )
        if col.get("skill_errors"):
            for gid, msg in list(col["skill_errors"].items())[:5]:
                print(f"  Skill rejected ({gid}): {msg}")
        if col.get("errors"):
            for err in col["errors"][:5]:
                print(f"  Import error: {err}")
        if col.get("diagnostics"):
            for diag in col["diagnostics"][:5]:
                print(f"  [!] {diag}")
        if col.get("dispatch_closed"):
            print("Job closed. Collected translations are saved in Mimi.")
        else:
            print(f"Job open. {len(col.get('pending_packs') or [])} packs pending, "
                  f"{col.get('held_count', 0)} text entries held. "
                  "[1] Resume or close early with X. [2] Collect again.")
            if col.get("cleanup_pending"):
                print("Cleanup is pending. Retry [2] after releasing any locked files.")
    drafts = (res.get("convergence") or {}).get("drafts") or {}
    if drafts.get("scanned_drafts"):
        print(f"Draft checks: {drafts['promoted']} ready, {drafts['kept_draft']} waiting for review, "
              f"{drafts['hard_failed']} need correction.")
    if drafts.get("kept_draft") or (col and col.get("soft_flags")):
        print("Soft warnings mean English exists. Use [R] for remaining drafts after collection.")
    if app is not None:
        if app["outcome"] == "blocked":
            print("Apply paused. Check these game files:")
            for path, issue in sorted(app["blocked_destinations"].items()):
                action = issue.get("operation", "keep")
                print(f"  [{issue['reason']}] {path} ({action})  {issue['detail']}")
            return
        print(f"Exported {app['exported_entries']:,} | Auto-repaired {app['auto_repaired']:,} | "
              f"Isolated/Skipped {app['isolated_count']:,} ({app['outcome']})")
        if app["applied"] and not (app["files_planned"] or app.get("removed_files")):
            print("No game files to update. No Undo run created.")
        elif app["applied"]:
            print(f"Applied {app['files_planned']:,} files to {app['output_root']} (run {app['run_id']}).")
        else:
            for warning in app["warnings"][-3:]:
                print(warning)
    else:
        print("Apply skipped due to collection errors. Resolve errors and retry.")


def _draft_page(cfg: MimiConfig, after: str, *, reviewed=None):
    """Rebuild the exact page under lock before accepting any operator decision."""
    from mimi.glossary.placeholder import GlossaryPlaceholderEngine

    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        wizard.guard_active_dispatch(cfg, output=True)
        glossary = _load_active_glossary(cfg)
        with WorkspaceStore(cfg.workspace_db_path) as store:
            require_workspace_snapshot_profile(
                store, expected_profile=GLOSSARY_PROFILE_V4, operation="approve",
                expected_glossary_sha256=glossary.tree_sha256, require_snapshot=True,
            )
            pending = scan_pending_apply_manifests(
                archive_dir=cfg.archive_dir, store=store, tl_root=cfg.priconne_tl_root,
                tl_text_dir=cfg.tl_text_dir,
            )
            if pending:
                raise InterruptedApplyError(pending)
            excluded = isolated_entries(store.conn)
            rows = store.conn.execute("""
                SELECT e.*, t.en_text, t.origin, t.validation_json
                FROM entries e JOIN translations t ON t.entry_id=e.entry_id
                WHERE e.presence_status='ACTIVE' AND t.source_sha256=e.source_sha256
                  AND t.status='DRAFT' AND t.origin NOT IN ('human', 'mimi_repair')
                  AND TRIM(t.en_text)<>'' AND e.entry_id>?
                ORDER BY e.entry_id
            """, (after,))
            engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
            page = []
            for raw in rows:
                row = dict(raw)
                if row["entry_id"] in excluded:
                    continue
                previous = json.loads(row["validation_json"] or "{}")
                check = validate_translation(
                    entry=row, en_text=row["en_text"], glossary=glossary, engine=engine,
                    store=store, val_config=cfg.validation, newline_strip=cfg.newline_strip,
                    expected_source_sha=row["source_sha256"], v4_flags=previous.get("v4_flags"),
                )
                findings = [f"{v.code}: {v.message}" for v in check.errors + check.soft_flags + check.warnings]
                page.append((row, check.ok, findings))
                if len(page) == 10:
                    break
            if reviewed is None:
                return glossary.tree_sha256, page
            ids = [row["entry_id"] for row, ok, _ in page if ok]
            if reviewed != (glossary.tree_sha256, page) or not ids:
                raise ValueError("Drafts or checks changed. Press R to review again.")
            return approve_translations(
                store=store, entry_ids=ids, include_draft=True, ack_warnings=True,
                ack_reason="Reviewed draft in Mimi launcher", glossary=glossary,
                val_config=cfg.validation, newline_strip=cfg.newline_strip,
            )


def _review_drafts_ui(cfg: MimiConfig) -> None:
    after = ""
    approved = 0
    while True:
        reviewed = _draft_page(cfg, after)
        _, page = reviewed
        if not page:
            print("No more eligible drafts. [5] Recheck isolated entries. [6] Audit protected text.")
            break
        for row, ok, findings in page:
            label = "Review" if ok else "Cannot approve - needs correction"
            print(f"\n{label}  {row['entry_id']}  {row['decoded_jp']} -> {row['en_text']}")
            for message in findings:
                print(f"  {message}")
        count = sum(ok for _, ok, _ in page)
        if count:
            print(f"[A] Approve all {count} eligible translations shown and accept their warnings")
        choice = input("[N] Skip page  [Enter] Finish review: ").strip().lower()
        if choice == "a" and count:
            result = _draft_page(cfg, after, reviewed=reviewed)
            approved += result["approved"]
            for detail in result["blocked_details"]:
                print(f"  {detail['entry_id']} skipped: {', '.join(detail['reasons'])}")
        elif choice != "n":
            break
        after = page[-1][0]["entry_id"]
    if approved and wizard.confirm(f"{approved} approved. Apply to game now?"):
        _run_collect_ui(cfg)


def _refresh_launcher_summary(cfg: MimiConfig, prev: dict[str, Any]) -> dict[str, Any]:
    """Fast read-only summary refresh for launcher redraws (<100ms, zero DB re-hash/glossary reload)."""
    out = dict(prev)
    out["warnings"] = []
    out["extracted_now"] = False
    out["global_import"] = None
    out["bootstrap"] = None
    if cfg.workspace_db_path.is_file():
        rules = load_pattern_rules(cfg.pattern_rules_path)
        with open_workspace_readonly(cfg.workspace_db_path) as ro:
            covered_ids: set[str] = set()
            if rules:
                known_shas = compute_pattern_known_literal_shas(
                    ro,
                    allowed_statuses=("REVIEWED", "APPROVED"),
                    newline_strip=cfg.newline_strip,
                )
                pf = preflight_pattern_rules(
                    conn=ro,
                    rules=rules,
                    known_literal_shas=known_shas,
                    newline_strip=cfg.newline_strip,
                )
                covered_ids = set(pf.covered_entry_ids.keys())
            ordinary_delta = compute_ordinary_mimi_delta(
                ro,
                is_v3=True,
                include_skill_action_literals=cfg.include_skill_action_literals,
                covered_entry_ids=covered_ids,
            )
            open_iso = (
                int(ro.execute("SELECT count(*) FROM isolation_ledger WHERE state='OPEN'").fetchone()[0])
                if ledger_available(ro)
                else 0
            )
            unexported_updates = _count_unexported_updates(ro)
        out["ordinary"] = ordinary_delta
        out["open_isolations"] = open_iso
        out["unexported_updates"] = unexported_updates
    sk_state = load_skill_state(skill_state_path(cfg)) or {"groups": {}, "summary": {}}
    sk_summary = dict(sk_state.get("summary") or {})
    out["skills"] = sk_summary
    ord_info = out.get("ordinary") or {}
    out["total_done_by_mimi"] = int(ord_info.get("done_by_mimi", 0)) + int(sk_summary.get("done_by_mimi", 0))
    out["total_pending"] = int(ord_info.get("pending", 0)) + int(sk_summary.get("pending", 0))
    out["active_dispatch"] = _active_dispatch_summary(cfg)
    return out


def run_launcher(cfg: MimiConfig, *, check_kyouka: bool = True) -> int:
    """Interactive launcher invoked by double-clicking mimi.bat."""
    prog = ProgressReporter()
    try:
        sync_info = auto_sync(cfg, check_kyouka=check_kyouka, progress=prog)
    except KeyboardInterrupt:
        print("\nExiting Mimi launcher.")
        return 0
    except Exception as exc:
        print(f"\n[ERROR] Startup sync failed: {exc}")
        return 1

    server: health.DashboardHealthServer | None = None
    dashboard_url: str | None = None
    try:
        server = health.DashboardHealthServer(cfg)
        dashboard_url = server.start()
    except OSError as exc:
        print(f"\n[WARN] Live dashboard server unavailable (offline fallback active): {exc}")
        server = None
        dashboard_url = None

    try:
        if sync_info["pending_interrupted_runs"]:
            pending = sync_info["pending_interrupted_runs"]
            print(
                f"\n[!] Detected {len(pending)} interrupted apply manifest(s) "
                f"(latest: {pending[0].get('run_id')})."
            )
            ans = input("Recover interrupted apply now? [Y/n]: ").strip().lower()
            if ans in ("", "y"):
                with lock(manifest.operation_lock(cfg)), WorkspaceStore(cfg.workspace_db_path) as store:
                    rec = recover_interrupted_apply(
                        repair_skill_path=skill_state_path(cfg),
                        store=store, archive_dir=cfg.archive_dir, tl_text_dir=cfg.tl_text_dir,
                    )
                print(f"Recovered run {rec.get('run_id', '?')}.")

        choice = None
        while True:
            if choice is not None:
                try:
                    if choice == "4":
                        sync_info = auto_sync(cfg, check_kyouka=False, progress=prog)
                    else:
                        sync_info = _refresh_launcher_summary(cfg, sync_info)
                except Exception as exc:
                    print(f"\n[WARN] Status may be stale. Refresh failed: {exc}")
            _print_banner(sync_info, dashboard_url=dashboard_url)
            try:
                choice = input("Select [0-6/R] or Enter to refresh: ").strip().lower()
            except EOFError:
                return 0

            if not choice:
                continue
            if choice == "0":
                return 0

            try:
                if choice == "6":
                    from mimi.repair.service import menu
                    menu(cfg)
                elif choice == "r":
                    _review_drafts_ui(cfg)
                elif choice == "1":
                    active = _active_dispatch_summary(cfg)
                    if active is not None:
                        _handle_active_resume(cfg, active, dashboard_url=dashboard_url)
                    else:
                        print("\nSelect worker mode:")
                        print("  1. Agent   (1 unbounded autonomous job covering 100% of backlog)")
                        print("  2. GitHub  (Web AI via private board PR / GitHub MCP)")
                        print("  3. ZIP     (Web AI upload/download bundles for 100% of backlog)")
                        print("  4. Hybrid  (parallel Agent batches + nested Web AI segments, 100% backlog)")
                        print("  0. Cancel")
                        m_choice = input("Worker mode [1-4]: ").strip()
                        mode_map = {"1": "agent", "2": "github", "3": "zip", "4": "hybrid"}
                        if m_choice not in mode_map:
                            continue
                        mode = mode_map[m_choice]
                        start_res = auto_start(
                            cfg,
                            mode=mode,
                            open_browser=True,
                            dashboard_url=dashboard_url,
                            progress=prog,
                        )
                        if start_res.get("packs", 0) == 0:
                            print(f"\n{start_res['status']}")
                        else:
                            batch_ids = start_res.get("batches") or []
                            seg_ids = start_res.get("segments") or []
                            if batch_ids:
                                shape_label = (
                                    f"{batch_ids[0]}..{batch_ids[-1]} ({len(batch_ids)} batches, "
                                    f"{len(seg_ids)} segments)"
                                )
                            else:
                                shape_label = f"{start_res.get('worker_count', 1)} worker(s)"
                            print(
                                f"\nJob ready: {start_res['dispatch_id']} "
                                f"({start_res['packs']} pack(s), {start_res['entries']:,} items, {shape_label})"
                            )
                            if dashboard_url:
                                print(f"Live Dashboard: {dashboard_url}")
                            print(f"HTML Dashboard: {start_res['dashboard']}")
                            if start_res.get("job_dir"):
                                print(f"Agent Job Dir : {start_res['job_dir']}")
                            if start_res.get("job_dirs"):
                                jdirs = start_res["job_dirs"]
                                if len(jdirs) <= 4:
                                    print(f"Agent Folders : {', '.join(jdirs)}")
                                else:
                                    parent_dir = Path(jdirs[0]).parent
                                    print(
                                        f"Agent Folders : {Path(jdirs[0]).name}..{Path(jdirs[-1]).name} "
                                        f"({len(jdirs)} folders under {parent_dir})"
                                    )
                            if start_res.get("clipboard_copied"):
                                print("Clipboard     : Prompt copied! Paste Ctrl+V directly into your Agent.")
                            if start_res.get("zip_files"):
                                print(f"ZIP Bundle(s) : {len(start_res['zip_files'])} archive(s)")
                                print(f"Return Inbox  : {start_res['inbox_dir']}")
                            for w in start_res.get("warnings", ()):
                                print(f"  [!] {w}")
                elif choice == "2":
                    _run_collect_ui(cfg)
                elif choice == "3":
                    with WorkspaceStore(cfg.workspace_db_path) as store:
                        runs = [r for r in list_archive_runs(store) if r.get("status") == "ACTIVE"]
                        if not runs:
                            print("\nNo active apply runs to undo.")
                        else:
                            latest = runs[0]
                            print(
                                f"\nLatest active run: {latest['run_id']} "
                                f"({latest['files_written']} files written, {latest['created_at']})"
                            )
                            if wizard.confirm("Undo this apply run?"):
                                with lock(manifest.operation_lock(cfg)):
                                    wizard.guard_active_dispatch(cfg)
                                    u_res = undo_run(
                                        store=store,
                                        tl_text_dir=cfg.tl_text_dir,
                                        run_id=latest["run_id"],
                                        repair_skill_path=skill_state_path(cfg),
                                        archive_dir=cfg.archive_dir,
                                    )
                                print(f"Undone run {u_res.get('run_id', latest['run_id'])}.")
                elif choice == "4":
                    reset_res = reset.run_reset_menu(cfg)
                    if (
                        reset_res is not None
                        and not reset_res.cancelled
                        and reset_res.ok
                        and reset_res.scope in ("db", "all")
                    ):
                        try:
                            resync_ans = input(
                                "\nRe-sync now and return to main menu? [y/N] (Enter exits cleanly): "
                            ).strip().lower()
                        except EOFError:
                            return 0
                        if resync_ans != "y":
                            return 0
                elif choice == "5":
                    from .retry_isolated import recover_open_isolations_stage0, retry_isolated

                    active = _active_dispatch_summary(cfg)
                    if active is not None:
                        print(f"\nJob {active['run_id']} is still open. Finish collection before starting a retry.")
                        if input("[C] Collect now  [Enter] Back: ").strip().lower() != "c":
                            continue
                        _run_collect_ui(cfg)
                        if _active_dispatch_summary(cfg) is not None:
                            continue
                    s0 = recover_open_isolations_stage0(cfg, dry_run=False)
                    recovered_total = (
                        int(s0.get("stage0_recovered", 0))
                        + int(s0.get("stage1_repaired", 0))
                        + int(s0.get("auto_resolved", 0))
                    )
                    if recovered_total:
                        print(f"\nRecovered {recovered_total:,} entries locally. No new translation needed.")
                    if s0.get("routed_review"):
                        print(f"{s0['routed_review']:,} need manual review. [6] Audit the affected text.")
                    rem_total = int(s0.get("remaining_ordinary", 0)) + int(s0.get("remaining_skills", 0))
                    if s0.get("export_blocked"):
                        print(f"{s0['export_blocked']:,} still fail export checks. [6] Inspect with a full audit.")
                    if rem_total == 0:
                        if recovered_total:
                            ans_apply = input("Apply recovered translations to 0_MasterDB/ now? [Y/n]: ").strip().lower()
                            if ans_apply in ("", "y"):
                                _run_collect_ui(cfg)
                        else:
                            print("\nNo isolated entries need a worker retry.")
                        continue
                    print(f"\n{rem_total:,} isolated target(s) still require worker retry. Select worker mode:")
                    print("  1. Agent   (local worker folder inside workspace)")
                    print("  2. GitHub  (Web AI via private board PR / GitHub MCP)")
                    print("  3. ZIP     (Web AI upload/download bundle)")
                    print("  4. Hybrid  (parallel Agent + Web AI segments)")
                    print("  0. Cancel")
                    m_choice = input("Worker mode [1-4]: ").strip()
                    mode_map = {"1": "agent", "2": "github", "3": "zip", "4": "hybrid"}
                    if m_choice not in mode_map:
                        continue
                    r_res = retry_isolated(
                        cfg,
                        mode=mode_map[m_choice],
                        open_browser=True,
                        progress=prog,
                    )
                    if not r_res.get("job_created"):
                        print(f"\nNo retry job needed. {r_res.get('routed_review', 0)} need manual review. "
                              "[2] Apply ready translations.")
                    else:
                        print(
                            f"\nRetry job ready: {r_res['dispatch_id']} ({r_res['mode']}, "
                            f"{r_res['packs']} pack(s), {r_res.get('entries', 0):,} item(s))"
                        )
                        if r_res.get("job_dir"):
                            print(f"Agent Job Dir : {r_res['job_dir']}")
                        if r_res.get("job_dirs"):
                            print(f"Agent Folders : {', '.join(r_res['job_dirs'][:4])}")
                        if r_res.get("clipboard_copied"):
                            print("Clipboard     : Prompt copied! Paste Ctrl+V directly into your Agent.")
                        for w in r_res.get("warnings", ()):
                            print(f"  [!] {w}")
                else:
                    print("Invalid choice. Choose 0 through 6 or R. Enter refreshes the menu.")
                    continue
            except Exception as exc:
                print(f"\n[ERROR] {exc}")

    except KeyboardInterrupt:
        print("\nExiting Mimi launcher.")
        return 0
    finally:
        if server is not None:
            server.stop()
