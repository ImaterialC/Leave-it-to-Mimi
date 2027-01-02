"""Operator entry points for dispatch, progress and collection."""

import webbrowser
from dataclasses import replace
from sqlite3 import Error as SQLiteError
from typing import Any
from uuid import uuid4

from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.db.store import WorkspaceStore
from mimi.workpack.splitter import split_workpacks

from . import agent_job, collector, dashboard, github, manifest, zip_bundle
from .capacity import PRESETS, agent_capacity, assign, required_ceiling
from .protocol import atomic, decode, encode, lock, read, safe_path

MODES = ("github", "zip", "agent", "hybrid")
DEFAULT_LIMITS = {"agent": 2, "github": 5, "zip": 12, "hybrid": 4}


def positive(text):
    from argparse import ArgumentTypeError

    try:
        value = int(text)
    except ValueError:
        raise ArgumentTypeError("enter a positive integer") from None
    if value < 1:
        raise ArgumentTypeError("enter a positive integer")
    return value


def register(subs):
    dispatch = subs.add_parser("dispatch", help="Prepare or inspect translation assignments")
    action = dispatch.add_mutually_exclusive_group()
    action.add_argument("--interactive", action="store_true")
    action.add_argument("--status", action="store_true")
    action.add_argument("--review", action="store_true")
    action.add_argument("--resume", metavar="RUN_ID")
    action.add_argument("--close", metavar="RUN_ID")
    action.add_argument("--reopen-hold", metavar="ENTRY_ID")
    action.add_argument("--setup-board", action="store_true")
    dispatch.add_argument("--mode", choices=MODES)
    dispatch.add_argument("--preset", choices=PRESETS)
    source = dispatch.add_mutually_exclusive_group()
    source.add_argument("--reuse", action="store_true")
    source.add_argument("--prepare", action="store_true")
    source.add_argument("--repair", action="store_true")
    dispatch.add_argument("--category", help="Comma-separated category filter for reuse, prepare or repair")
    dispatch.add_argument("--unit", help="Comma-separated unit ID filter for reuse, prepare or repair")
    dispatch.add_argument("--limit", type=positive, help="Max open packs for reuse, or entry limit for prepare/repair")
    dispatch.add_argument("--packs-per-worker", type=positive)
    dispatch.add_argument("--max-entries-per-worker", type=positive)
    dispatch.add_argument("--max-jp-chars-per-worker", type=positive)
    dispatch.add_argument("--open", action="store_true")
    dispatch.add_argument("--yes", action="store_true", help="Confirm explicitly requested setup or closure")
    dispatch.add_argument("--synthetic", action="store_true", help="Confirm the workspace contains isolated synthetic pilot data")
    dispatch.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Allow a draft-only trial of an unverified mode without marking the workspace synthetic",
    )
    collect = subs.add_parser("collect", help="Validate and collect complete worker responses as drafts")
    collect.add_argument("--dispatch-id")
    collect.add_argument("--dry-run", action="store_true")
    collect.add_argument("--require-all", action="store_true")
    collect.add_argument("--promote-clean", action="store_true", help="Promote clean passing entries directly to REVIEWED")


def guard_active_dispatch(cfg, *, output=False):
    pointer = manifest.get_pointer(cfg)
    if pointer.get("active"):
        raise ValueError("An active dispatch reserves its workpacks. Use [2] to collect or [1] to resume or close it.")
    if output and pointer.get("synthetic_workspace"):
        raise ValueError("Use a separate workspace for production staging and export.")


def confirm(question):
    try:
        return input(question + " [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


def save_state(directory, state, status=None, **changes):
    updated = dict(state, **changes)
    if status is not None:
        updated["status"] = status
    atomic(directory / "state.json", encode(updated))
    if status is not None and status != state["status"]:
        record_event(directory, "state", previous=state["status"], status=status)
    return updated


def record_event(directory, action, **details):
    path = safe_path(directory, "events", f"{uuid4().hex}.json")
    atomic(path, encode(dict(details, action=action, at=manifest.timestamp())))


def release(cfg):
    selected = manifest.get_pointer(cfg)
    atomic(manifest.pointer(cfg), encode(dict(selected, active=False)))


def selected_board(cfg):
    path = safe_path(manifest.root(cfg), "dispatch", "board.json")
    if not path.exists():
        raise ValueError("Enroll the worker board with dispatch --setup-board")
    pinned = decode(read(path))
    if cfg.ops.board_id is not None and cfg.ops.board_id != pinned["repo_id"]:
        raise ValueError("Configured board repository ID differs from local enrollment")
    return pinned


def setup_board(cfg, args):
    if cfg.ops.board_id is not None and cfg.ops.board_id != github.REPO_ID:
        raise ValueError("Configured board ID differs from pinned repository ID")
    question = (
        f"Enroll {github.REPO} (ID {github.REPO_ID}) and create {github.MARKER} "
        "on main if missing? Published workpacks may be publicly visible."
    )
    if not (args.yes or confirm(question)):
        return 0, {"status": "Cancelled"}
    path = safe_path(manifest.root(cfg), "dispatch", "board.json")
    identity, _, _, _ = github.Board(cfg.ops.credential_name).verify(create_missing=True)
    atomic(path, encode(identity))
    return 0, {"status": "Enrolled", "board_id": identity["repo_id"]}


def _publish_github_lane(cfg, directory, run, workers, state_box):
    def remember(commit):
        cur = state_box[0]
        previous = list(cur.get("publication_attempts", []))
        if commit not in previous:
            previous.append(commit)
        state_box[0] = save_state(directory, cur, publication_attempts=previous)

    def update_shards(shards_meta, worker_map):
        state_box[0] = save_state(
            directory,
            state_box[0],
            github_shards=shards_meta,
            worker_github_shards=worker_map,
        )

    pub_sha = github.Board(cfg.ops.credential_name).publish(
        run,
        workers,
        list(state_box[0].get("publication_attempts", [])),
        remember,
        shard_state=state_box[0].get("github_shards"),
        on_shard_update=update_shards,
    )
    changes: dict[str, Any] = {"publication_sha": pub_sha}
    if state_box[0].get("github_shards"):
        changes["github_shards"] = state_box[0]["github_shards"]
        changes["worker_github_shards"] = state_box[0].get("worker_github_shards") or {}
    return changes


def publish(cfg, directory, run, state):
    if state.get("published"):
        return state
    workers = [manifest.frozen_worker_header(directory, worker) for worker in run["workers"]]
    state_box = [state]
    try:
        if run["mode"] == "hybrid":
            active_lanes = list(run.get("lanes") or ("agent", "zip", "github"))
            published_lanes = list(state_box[0].get("published_lanes") or ())
            changes: dict[str, Any] = {}
            if "agent" in active_lanes and "agent" not in published_lanes:
                b_assigns = [manifest.frozen_batch_header(directory, batch) for batch in (run.get("batches") or ())]
                agent_job.publish(
                    directory,
                    b_assigns,
                    jobs_dir=manifest.agent_jobs_run_dir(cfg, directory, run),
                    project_root=cfg.project_root,
                    total_workers=len(b_assigns),
                    hybrid_mode=True,
                )
                published_lanes.append("agent")
                state_box[0] = save_state(directory, state_box[0], published_lanes=published_lanes)
            if "zip" in active_lanes and "zip" not in published_lanes:
                artifacts = zip_bundle.publish(directory, workers)
                safe_path(manifest.root(cfg), "inbox").mkdir(parents=True, exist_ok=True)
                published_lanes.append("zip")
                changes["artifacts"] = artifacts
                state_box[0] = save_state(directory, state_box[0], published_lanes=published_lanes, artifacts=artifacts)
            if "github" in active_lanes and "github" not in published_lanes:
                if selected_board(cfg) != run["board"]:
                    raise ValueError("Local board enrollment changed")
                gh_changes = _publish_github_lane(cfg, directory, run, workers, state_box)
                published_lanes.append("github")
                changes.update(gh_changes)
                state_box[0] = save_state(directory, state_box[0], published_lanes=published_lanes, **gh_changes)
            changes["published_lanes"] = published_lanes
        elif run["mode"] == "agent":
            agent_job.publish(
                directory,
                workers,
                jobs_dir=manifest.agent_jobs_run_dir(cfg, directory, run),
                project_root=cfg.project_root,
                total_workers=len(workers),
            )
            changes = {}
        elif run["mode"] == "zip":
            changes = {"artifacts": zip_bundle.publish(directory, workers)}
            safe_path(manifest.root(cfg), "inbox").mkdir(parents=True, exist_ok=True)
        else:
            if selected_board(cfg) != run["board"]:
                raise ValueError("Local board enrollment changed")
            changes = _publish_github_lane(cfg, directory, run, workers, state_box)
    except (ValueError, OSError) as exc:
        save_state(directory, state_box[0], "BLOCKED", publication_error=str(exc))
        raise
    clean_state = dict(state_box[0])
    clean_state.pop("publication_error", None)
    return save_state(directory, clean_state, "PUBLISHED", published=True, **changes)


def open_dashboard(path, requested, *, url=None):
    if not requested:
        return {}
    target = url if url else path.resolve().as_uri()
    try:
        opened = webbrowser.open(target)
    except (OSError, webbrowser.Error):
        opened = False
    out = {"browser_opened": bool(opened)}
    if url:
        out["dashboard_url"] = url
    return out


def snapshot(cfg, directory, run, sha, state, args):
    candidates, progress = {}, {}
    diagnostics = []
    details = args.review
    try:
        if state.get("published") and state["status"] != "CLOSED":
            workers = collector.assignments(directory, run)
            candidates, progress, _archives, _ignored, diagnostics = collector.observe(
                cfg, directory, run, state, workers, details=details,
            )
    except (ValueError, OSError, KeyError) as exc:
        diagnostics = [str(exc)]
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        try:
            _, receipts, _ = collector.inventory(conn, run, sha, candidates)
        except (OSError, SQLiteError, ValueError, KeyError) as exc:
            diagnostics.append(str(exc))
            try:
                _, receipts, _ = collector.inventory(conn, run, sha, {})
            except (OSError, SQLiteError, ValueError, KeyError) as fallback_exc:
                if str(fallback_exc) != str(exc):
                    diagnostics.append(str(fallback_exc))
                receipts = {}
        counts, rows = collector.review(conn, receipts, details=details)
    if details:
        return 0, {"review": counts, "translations": rows, "workers": progress, "diagnostics": diagnostics}
    path = dashboard.render(cfg, directory, run, state, progress, receipts, counts, stale=False)
    return 0, {"dispatch_id": run["run_id"], "status": state["status"], "packs_collected": len(receipts),
               "dashboard": str(path), "workers": progress, "diagnostics": diagnostics,
               **counts, **open_dashboard(path, args.open)}


def _parse_csv(raw):
    if not raw:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


def _parse_units(raw):
    items = _parse_csv(raw)
    if not items:
        return None
    try:
        return [int(uid) for uid in items]
    except ValueError:
        raise ValueError("Unit filter must be comma-separated integers") from None


def _format_pack_list(pack_ids, *, limit=5):
    if len(pack_ids) <= limit:
        return ", ".join(pack_ids)
    shown = ", ".join(pack_ids[:limit])
    return f"{shown}, ... (+{len(pack_ids) - limit} more, {len(pack_ids)} total)"


def _format_preview(preview, *, unverified_notice=False):
    skipped = preview.get("skipped") or {}
    skipped_text = ", ".join(f"{k}={v}" for k, v in sorted(skipped.items())) if skipped else "none"
    lines = [
        "--- Dispatch Preview ---",
        f"  Mode:           {preview['mode']} ({preview['profile']})",
        f"  Preset:         {preview['preset']}",
        f"  Packs:          {preview['packs']}",
        f"  Entries:        {preview['representatives']} representatives ({preview['linked_targets']} linked targets)",
        f"  Workers:        {preview['workers']}",
        f"  Packet bytes:   {preview['packet_bytes']:,}",
        f"  Skipped:        {skipped_text}",
    ]
    if unverified_notice:
        lines.append(
            "  Notice:         Unverified mode — collected rows stay DRAFT and will not export until approved."
        )
    return "\n".join(lines)


def _has_delivered_work(cfg, directory, run, state, receipts):
    if receipts or state["status"] in {"PARTIAL", "RECEIVED"}:
        return True
    if not state.get("published"):
        return False
    mode = run["mode"]
    active_lanes = set(state.get("published_lanes") or run.get("lanes") or (mode,))
    if mode == "agent" or (mode == "hybrid" and "agent" in active_lanes):
        try:
            if agent_job.has_checkpoints(
                directory, run, jobs_dir=manifest.agent_jobs_run_dir(cfg, directory, run),
            ):
                return True
        except (OSError, ValueError):
            return True
    if mode == "zip" or (mode == "hybrid" and "zip" in active_lanes):
        inbox = safe_path(manifest.root(cfg), "inbox")
        if inbox.is_dir():
            try:
                workers = collector.assignments(directory, run)
                candidates, archives, _, _ = zip_bundle.observe(manifest.root(cfg), run["run_id"], workers)
                if candidates or archives:
                    return True
            except (OSError, ValueError):
                return True
    return False


def _choose_agent(cfg, args):
    gen, cat_counts, total_open = None, {}, 0
    if cfg.workspace_db_path.is_file():
        try:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                gen, cat_counts, total_open = manifest.list_open_categories(conn, cfg)
        except (OSError, ValueError):
            pass
    if total_open > 0 and gen:
        summary = ", ".join(f"{name} ({count})" for name, count in cat_counts.items())
        print(f"Open packs in {gen} ({total_open} total): {summary}")
        first = input("Category [comma-separated, Enter for all, or 'prepare'/'repair']: ").strip()
        if first.lower() in {"prepare", "repair"}:
            source = first.lower()
            setattr(args, source, True)
            category_raw = input("Category [comma-separated, Enter for all]: ").strip()
            if category_raw:
                args.category = category_raw
            limit_raw = input("Entry limit [Enter for all, or number]: ").strip().lower()
            if limit_raw and limit_raw != "all":
                args.limit = positive(limit_raw)
        else:
            args.reuse = True
            if first:
                args.category = first
            default_limit = DEFAULT_LIMITS["agent"]
            limit_raw = input(
                f"Max packs [Enter for {default_limit}, number, or 'all']: "
            ).strip().lower()
            if limit_raw == "all":
                args.limit = None
            elif not limit_raw:
                args.limit = default_limit
            else:
                args.limit = positive(limit_raw)
    else:
        print("No open workpacks to reuse. Prepare or repair to generate workpacks.")
        source = input("Input [prepare / repair, Enter for prepare]: ").strip().lower() or "prepare"
        if source not in {"prepare", "repair"}:
            raise ValueError("Unknown workpack selection")
        setattr(args, source, True)
        category_raw = input("Category [comma-separated, Enter for all]: ").strip()
        if category_raw:
            args.category = category_raw
        limit_raw = input("Entry limit [Enter for all, or number]: ").strip().lower()
        if limit_raw and limit_raw != "all":
            args.limit = positive(limit_raw)
    if (args.prepare or args.repair) and args.mode not in cfg.ops.pilot_verified_modes:
        approved = confirm(
            f"Mode '{args.mode}' is unverified. Collected rows stay DRAFT and will not export until approved. Continue?"
        )
        if not approved:
            return False
        args.allow_unverified = True
    return True


def _inspect_active(cfg):
    if not manifest.get_pointer(cfg).get("active"):
        return None
    directory, run, sha, state = manifest.load_run(cfg)
    total = sum(len(worker["packs"]) for worker in run["workers"])
    try:
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            packs, receipts, _ = collector.inventory(conn, run, sha, {})
        return {
            "run": run,
            "collected": len(receipts),
            "total": len(packs),
            "has_work": _has_delivered_work(cfg, directory, run, state, receipts),
        }
    except (OSError, SQLiteError, ValueError, KeyError) as exc:
        return {
            "run": run,
            "collected": 0,
            "total": total,
            "has_work": True,
            "error": str(exc),
        }


def _close_untouched(cfg, expected_run_id):
    with lock(manifest.operation_lock(cfg)):
        pointer = manifest.get_pointer(cfg)
        if not pointer.get("active") or pointer.get("run_id") != expected_run_id:
            raise ValueError("Active dispatch changed. Retry.")
        directory, run, sha, state = manifest.load_run(cfg, expected_run_id)
        if state["status"] == "CLOSED":
            release(cfg)
            return
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            _, receipts, _ = collector.inventory(conn, run, sha, {})
        if _has_delivered_work(cfg, directory, run, state, receipts):
            raise ValueError("Active dispatch now has delivered work. Review or close it explicitly.")
        save_state(directory, state, "CLOSED", closed_at=manifest.timestamp(), untouched=True)
        release(cfg)


def _choose_active(cfg, args, active):
    run = active["run"]
    run_id = run["run_id"]
    mode = run["mode"]
    collected, total = active["collected"], active["total"]
    has_work = active["has_work"]
    if not has_work:
        note = ", untouched"
    elif collected == 0:
        note = ", uncollected work"
    else:
        note = ""
    print(f"Active dispatch: {run_id} ({mode}, {collected}/{total} packs collected{note})")
    if active.get("error"):
        print(f"  [!] Receipt check failed: {active['error']}")
    if not has_work:
        print("N. Close & start new   P. Progress   R. Resume   X. Close   Q. Cancel")
    elif mode == "agent":
        print("P. Progress   V. Review   R. Resume   H. Reopen hold   X. Close   Q. Cancel")
    else:
        print("P. Progress   V. Review   R. Resume   X. Close   Q. Cancel")
    selection = input("Select action: ").strip().lower()
    if selection == "q" or not selection:
        return "cancel"
    if selection == "n" and not has_work:
        _close_untouched(cfg, run_id)
        print(f"Closed untouched dispatch {run_id}.")
        return "continue"
    if selection == "p":
        args.status, args.open = True, True
        return "done"
    if selection == "v" and has_work:
        args.review = True
        return "done"
    if selection == "r":
        args.resume = run_id
        return "done"
    if selection == "h" and has_work and mode == "agent":
        entry_id = input("Held entry ID to reopen (Enter to cancel): ").strip()
        if not entry_id:
            return "cancel"
        args.reopen_hold = entry_id
        return "done"
    if selection == "x":
        args.close = run_id
        return "done"
    raise ValueError("Unknown dispatch action")


def choose(cfg, args):
    active = _inspect_active(cfg)
    if active is not None:
        outcome = _choose_active(cfg, args, active)
        if outcome == "cancel":
            return False
        if outcome == "done":
            return True
    print("1. GitHub MCP    2. ZIP round trip    3. Agent")
    print("B. Set up board  Q. Cancel")
    selection = input("Select dispatch action: ").strip().lower()
    if selection == "q" or not selection:
        return False
    if selection == "b":
        args.setup_board = True
        return True
    if selection not in {"1", "2", "3"}:
        raise ValueError("Unknown dispatch action")
    args.mode = MODES[int(selection) - 1]
    if args.mode == "agent":
        return _choose_agent(cfg, args)
    print("Prepare and repair write reusable workpacks before previewing the delivery.")
    source = input("Input [reuse / prepare / repair, Enter for reuse]: ").strip().lower() or "reuse"
    if source not in {"reuse", "prepare", "repair"}:
        raise ValueError("Unknown workpack selection")
    setattr(args, source, True)
    if source == "reuse" and cfg.workspace_db_path.is_file():
        try:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                gen, cat_counts, total_open = manifest.list_open_categories(conn, cfg)
            if gen and cat_counts:
                summary = ", ".join(f"{name} ({count})" for name, count in cat_counts.items())
                print(f"Open packs in {gen} ({total_open} total): {summary}")
        except (OSError, ValueError):
            pass
    category_raw = input("Category [comma-separated, Enter for all]: ").strip()
    if category_raw:
        args.category = category_raw
    default_limit = DEFAULT_LIMITS[args.mode]
    limit_label = "Max packs" if source == "reuse" else "Entry limit"
    limit_raw = input(f"{limit_label} [Enter for {default_limit}, or 'all']: ").strip().lower()
    if limit_raw == "all":
        args.limit = None
    elif not limit_raw:
        args.limit = default_limit if source == "reuse" else None
    else:
        args.limit = positive(limit_raw)
    default_preset = getattr(cfg.ops, f"{args.mode}_preset")
    preset = input(f"Capacity [precision / standard / bulk-zip, Enter for {default_preset}]: ").strip().lower()
    if preset and preset not in PRESETS:
        raise ValueError("Unknown capacity preset")
    args.preset = preset or None
    if args.mode not in cfg.ops.pilot_verified_modes:
        approved = confirm(
            f"Mode '{args.mode}' is unverified. Collected rows stay DRAFT and will not export until approved. Continue?"
        )
        if not approved:
            return False
        args.allow_unverified = True
    args.open = True
    return True


def start(cfg, glossary, args):
    if not args.mode:
        raise ValueError("Choose --mode github, zip or agent")
    is_fresh_split = bool(args.prepare or args.repair)
    unverified = args.mode not in cfg.ops.pilot_verified_modes
    defer_unverified_confirm = (
        unverified
        and not (args.synthetic or args.allow_unverified)
        and args.interactive
        and args.mode == "agent"
        and not is_fresh_split
    )
    if unverified and not (args.synthetic or args.allow_unverified or defer_unverified_confirm):
        raise ValueError(
            "Transport pilot is unverified. Pass --allow-unverified for a draft-only run "
            "on this workspace or --synthetic on an isolated synthetic workspace."
        )
    if manifest.get_pointer(cfg).get("active"):
        raise ValueError("An active dispatch already exists. Use --status, --resume or --close.")
    categories = _parse_csv(args.category)
    unit_ids = _parse_units(args.unit)
    identity = manifest.current(cfg, glossary)
    preset = args.preset or getattr(cfg.ops, f"{args.mode}_preset")
    initial = PRESETS[preset]
    explicit_split = any((args.packs_per_worker, args.max_entries_per_worker, args.max_jp_chars_per_worker))
    capacity = replace(initial, entries=args.max_entries_per_worker or initial.entries,
                       jp_chars=args.max_jp_chars_per_worker or initial.jp_chars,
                       packs=args.packs_per_worker or initial.packs)
    board = selected_board(cfg) if args.mode == "github" else None
    if board is not None:
        github.Board(cfg.ops.credential_name).verify(board)
    if is_fresh_split:
        statuses = ["FLAGGED"] if args.repair else ["UNTRANSLATED", "STALE"]
        parents = []
        if args.repair and manifest.get_pointer(cfg).get("run_id"):
            _, previous, _, _ = manifest.load_run(cfg)
            parents = [pack["workpack_id"] for worker in previous["workers"] for pack in worker["packs"]]
        with WorkspaceStore(cfg.workspace_db_path) as store:
            split_workpacks(
                store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
                split_config=initial.split, newline_strip=cfg.newline_strip, statuses=statuses, limit=args.limit,
                categories=categories,
                unit_ids=unit_ids,
                pattern_rules_path=cfg.pattern_rules_path, parent_workpack_ids=parents,
                include_skill_action_literals=cfg.include_skill_action_literals,
            )
    reuse_categories = None if is_fresh_split else categories
    reuse_units = None if is_fresh_split else unit_ids
    reuse_limit = None if is_fresh_split else args.limit
    if args.interactive:
        print("Verifying selected workpacks...")
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        conn.execute("BEGIN")
        generation, packs, packets, skipped, assignments_by_pid = manifest.verify_generation(
            conn,
            cfg,
            glossary,
            identity,
            categories=reuse_categories,
            mode=args.mode,
            unit_ids=reuse_units,
            limit=reuse_limit,
        )
    if not packs:
        return 0, {"status": "No open workpacks", "skipped": skipped}
    previous = manifest.get_pointer(cfg)
    if not is_fresh_split and previous.get("abandoned_generation") == generation:
        raise ValueError("Prepare a fresh generation before reassigning abandoned work")
    if args.mode == "agent":
        capacity = agent_capacity(
            initial,
            packs,
            entries=args.max_entries_per_worker,
            jp_chars=args.max_jp_chars_per_worker,
            packs_limit=args.packs_per_worker,
        )
        preset_label = f"{preset} (custom split)" if explicit_split else "single-job"
    else:
        max_n, max_c = required_ceiling(packs)
        if (max_n > capacity.entries or max_c > capacity.jp_chars) and args.interactive and preset == "precision":
            std = PRESETS["standard"]
            std_cap = replace(
                std,
                entries=args.max_entries_per_worker or std.entries,
                jp_chars=args.max_jp_chars_per_worker or std.jp_chars,
                packs=args.packs_per_worker or std.packs,
            )
            if max_n <= std_cap.entries and max_c <= std_cap.jp_chars:
                if confirm(
                    f"Selected packs require up to {max_n} entries and {max_c} JP characters "
                    f"(precision ceiling is {capacity.entries}/{capacity.jp_chars}). "
                    f"Use 'standard' ({std_cap.entries}/{std_cap.jp_chars}) for this dispatch?"
                ):
                    preset = "standard"
                    capacity = std_cap
        preset_label = preset
    groups = assign(packs, capacity)
    preview = {
        "mode": args.mode, "profile": identity["profile"], "preset": preset_label,
        "workers": len(groups), "packs": len(packs), "representatives": sum(len(p["entry_ids"]) for p in packs),
        "linked_targets": sum(len(p["target_ids"]) for p in packs),
        "packet_bytes": sum(p["bytes"] for p in packs), "skipped": skipped,
    }
    if args.interactive:
        print(_format_preview(preview, unverified_notice=defer_unverified_confirm))
        if args.repair:
            for pack in packs:
                print(pack["workpack_id"], ", ".join(pack["target_ids"]))
        question = "Publish this draft-only assignment?" if defer_unverified_confirm else "Publish this assignment?"
        if args.mode == "agent" and len(packs) > 20:
            question = (
                f"WARNING: {len(packs)} packs is large for one Agent session. "
                + question
            )
        if not confirm(question):
            return 0, dict(preview, status="Cancelled")
        identity_now = manifest.current(cfg, glossary)
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            conn.execute("BEGIN")
            if identity_now != identity or manifest.verify_generation(
                conn,
                cfg,
                glossary,
                identity,
                categories=reuse_categories,
                mode=args.mode,
                unit_ids=reuse_units,
                limit=reuse_limit,
            ) != (generation, packs, packets, skipped, assignments_by_pid):
                raise ValueError("Workspace changed while the preview was open")
    directory, run, _ = manifest.freeze(
        cfg, identity, generation, args.mode, capacity, packs, packets,
        board=board, synthetic=args.synthetic, assignments=assignments_by_pid,
    )
    state = publish(cfg, directory, run, {"status": "PREPARED"})
    counts = {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0}
    path = dashboard.render(cfg, directory, run, state, {}, {}, counts)
    result = dict(
        preview,
        dispatch_id=run["run_id"],
        status=state["status"],
        dashboard=str(path),
        **open_dashboard(path, args.open),
    )
    if args.mode == "agent":
        jobs_root = manifest.agent_jobs_run_dir(cfg, directory, run)
        job_dirs = [jobs_root / worker["worker_id"] for worker in run["workers"]]
        prompt_files = [folder / "PROMPT.txt" for folder in job_dirs]
        if len(job_dirs) == 1:
            result["job_dir"] = str(job_dirs[0])
            result["prompt_file"] = str(prompt_files[0])
        else:
            result["job_dirs"] = [str(folder) for folder in job_dirs]
            result["prompt_files"] = [str(file_path) for file_path in prompt_files]
        if not getattr(args, "as_json", False):
            copied = None
            if len(run["workers"]) == 1:
                ptypes = sorted({str(p.get("pack_type") or "ordinary") for p in run["workers"][0]["packs"]})
                prompt_text = agent_job.prompt(
                    run["run_id"],
                    run["workers"][0]["worker_id"], version=run.get("version", 1),
                    job_dir=job_dirs[0],
                    pack_types=ptypes,
                    project_root=cfg.project_root,
                )
                copied = agent_job.copy_to_clipboard(prompt_text)
                result["clipboard_copied"] = copied
            print(
                agent_job.format_handoff(
                    directory, run, clipboard_copied=copied, jobs_dir=jobs_root, project_root=cfg.project_root,
                )
            )
    return 0, result


def dispatch(cfg, glossary, args):
    if args.setup_board:
        return setup_board(cfg, args)
    if not any((args.status, args.review, args.resume, args.close, args.reopen_hold)):
        return start(cfg, glossary, args)
    directory, run, sha, state = manifest.load_run(cfg, args.resume or args.close)
    if args.close:
        if state["status"] == "CLOSED":
            return 0, {"status": "CLOSED", "dispatch_id": run["run_id"]}
        packs = {
            spec["workpack_id"]: (worker["worker_id"], spec)
            for worker in run["workers"] for spec in worker["packs"]
        }
        close_diagnostics = []
        try:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                packs, receipts, _ = collector.inventory(conn, run, sha, {})
            has_work = _has_delivered_work(cfg, directory, run, state, receipts)
        except (OSError, SQLiteError, ValueError, KeyError) as exc:
            receipts = {}
            has_work = True
            close_diagnostics.append(f"Receipt inventory error during close: {exc}")
        pending = sorted(packs.keys() - receipts.keys())
        untouched = not has_work
        if pending and not args.yes:
            if untouched:
                question = (
                    f"Close untouched dispatch {run['run_id']} "
                    f"({len(pending)} packs remain open for reuse)?"
                )
            else:
                question = f"Abandon {_format_pack_list(pending)}?"
            if not confirm(question):
                return 0, {"status": "Cancelled", "unreceived": pending}
        abandoned_now = []
        if pending and not untouched:
            selected = manifest.get_pointer(cfg)
            abandoned = dict(selected.get("abandoned_pack_ids") or {})
            prior_ids = set(abandoned.get(run["generation"]) or ())
            abandoned[run["generation"]] = sorted(prior_ids | set(pending))
            atomic(manifest.pointer(cfg), encode(dict(selected, abandoned_pack_ids=abandoned)))
            abandoned_now = pending
        state = save_state(directory, state, "CLOSED", closed_at=manifest.timestamp(), untouched=untouched)
        release(cfg)
        if args.open:
            _, details = snapshot(cfg, directory, run, sha, state, args)
            out = dict(details, unreceived=pending, abandoned=abandoned_now, untouched=untouched)
            if close_diagnostics:
                out["diagnostics"] = [*close_diagnostics, *out.get("diagnostics", [])]
            return 0, out
        out = {"status": "CLOSED", "unreceived": pending, "abandoned": abandoned_now, "untouched": untouched}
        if close_diagnostics:
            out["diagnostics"] = close_diagnostics
        return 0, out
    if args.resume or args.reopen_hold:
        if state["status"] == "CLOSED":
            raise ValueError("Closed dispatches cannot be resumed")
        identity = manifest.current(cfg, glossary)
        if any(run[key] != value for key, value in identity.items()):
            raise ValueError("Dispatch is stale. Close and dispatch again.")
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            conn.execute("BEGIN")
            packs, receipts, _ = collector.inventory(conn, run, sha, {})
            collector.verify_pending(conn, run, identity, packs, receipts)
    if args.reopen_hold:
        if run["mode"] not in {"agent", "hybrid"} or not state.get("published"):
            raise ValueError("Only a published Agent or Hybrid dispatch supports reopening holds")
        is_hybrid = run["mode"] == "hybrid"
        if is_hybrid and "agent" not in (state.get("published_lanes") or run.get("lanes") or ()):
            raise ValueError("Hybrid dispatch does not have an active Agent lane")
        reopen_assigns = collector.batch_assignments(directory, run) if is_hybrid else collector.assignments(directory, run)
        agent_job.reopen(
            directory,
            reopen_assigns,
            args.reopen_hold,
            jobs_dir=manifest.agent_jobs_run_dir(cfg, directory, run),
            is_hybrid_batches=is_hybrid,
        )
    if args.resume:
        state = publish(cfg, directory, run, state)
    return snapshot(cfg, directory, run, sha, state, args)


def execute(cfg, args, *, glossary_loader):
    manifest.root(cfg)
    if args.command == "dispatch" and args.interactive:
        if args.as_json:
            raise ValueError("Interactive dispatch cannot emit JSON output")
        if not choose(cfg, args):
            return 0, {"status": "Cancelled"}
    needs_glossary = args.command == "collect" or not any(
        (args.status, args.review, args.close, args.setup_board)
    )
    glossary = glossary_loader() if needs_glossary else None
    if args.command == "collect" and args.dry_run:
        directory, run, sha, state = manifest.load_run(cfg, args.dispatch_id)
        code, result, _ = collector.collect(
            cfg, glossary, directory, run, sha, state, dry_run=True, require_all=args.require_all,
        )
        return code, result
    with lock(manifest.operation_lock(cfg)):
        if args.command == "dispatch":
            return dispatch(cfg, glossary, args)
        directory, run, sha, state = manifest.load_run(cfg, args.dispatch_id)
        record_event(directory, "collect", require_all=args.require_all)
        code, result, receipts = collector.collect(
            cfg, glossary, directory, run, sha, state, dry_run=False, require_all=args.require_all,
            promote_clean=bool(getattr(args, "promote_clean", False)),
        )
        total = sum(len(worker["packs"]) for worker in run["workers"])
        try:
            if len(receipts) == total and not result["cleanup_pending"]:
                state = save_state(directory, state, "RECEIVED")
                release(cfg)
            elif receipts:
                state = save_state(directory, state, "PARTIAL")
            record_event(directory, "collection_result", committed=result["new_packs"],
                         cleanup_pending=bool(result["cleanup_pending"]), exit_code=code)
            path = dashboard.render(cfg, directory, run, state, result["workers"], receipts, result)
            result["dashboard"] = str(path)
        except (OSError, ValueError) as exc:
            result["cleanup_pending"].append(f"Dashboard or run state: {exc}")
            result["next_action"] = "Retry collection bookkeeping"
            code = 5
        return code, result
