"""Operator entry points for dispatch, progress and collection."""

import webbrowser
from dataclasses import replace
from uuid import uuid4

from mimi.db.store import WorkspaceStore
from mimi.extract.glossary_sync import open_workspace_readonly
from mimi.workpack.splitter import split_workpacks

from . import agent_job, collector, dashboard, github, manifest, zip_bundle
from .capacity import PRESETS, assign, required_ceiling
from .protocol import atomic, decode, encode, lock, read, safe_path

MODES = ("github", "zip", "agent")
DEFAULT_LIMITS = {"agent": 2, "github": 5, "zip": 12}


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


def guard_active_dispatch(cfg, *, output=False):
    pointer = manifest.get_pointer(cfg)
    if pointer.get("active"):
        raise ValueError("An active dispatch reserves its workpacks. Collect or close it first.")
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
        raise ValueError("Enroll the private worker board with dispatch --setup-board")
    pinned = decode(read(path))
    if cfg.ops.board_id is not None and cfg.ops.board_id != pinned["repo_id"]:
        raise ValueError("Configured board repository ID differs from local enrollment")
    return pinned


def setup_board(cfg, args):
    identity, _, _, _ = github.Board(cfg.ops.credential_name).verify()
    if cfg.ops.board_id is not None and cfg.ops.board_id != identity["repo_id"]:
        raise ValueError("Configured board ID differs from authenticated repository ID")
    if not (args.yes or confirm(f"Enroll {github.REPO} repository ID {identity['repo_id']}?")):
        return 0, {"status": "Cancelled"}
    atomic(safe_path(manifest.root(cfg), "dispatch", "board.json"), encode(identity))
    return 0, {"status": "Enrolled", "board_id": identity["repo_id"]}


def publish(cfg, directory, run, state):
    if state.get("published"):
        return state
    workers = collector.assignments(directory, run)
    try:
        if run["mode"] == "agent":
            agent_job.publish(directory, workers)
            changes = {}
        elif run["mode"] == "zip":
            changes = {"artifacts": zip_bundle.publish(directory, workers)}
            safe_path(manifest.root(cfg), "inbox").mkdir(parents=True, exist_ok=True)
        else:
            if selected_board(cfg) != run["board"]:
                raise ValueError("Local board enrollment changed")
            def remember(commit):
                nonlocal state
                previous = state.get("publication_attempts", [])
                state = save_state(directory, state, publication_attempts=[*previous, commit])

            changes = {"publication_sha": github.Board(cfg.ops.credential_name).publish(
                run, workers, state.get("publication_attempts", []), remember,
            )}
    except (ValueError, OSError) as exc:
        save_state(directory, state, "BLOCKED", publication_error=str(exc))
        raise
    return save_state(directory, state, "PUBLISHED", published=True, **changes)


def open_dashboard(path, requested):
    if not requested:
        return {}
    try:
        opened = webbrowser.open(path.resolve().as_uri())
    except (OSError, webbrowser.Error):
        opened = False
    return {"browser_opened": bool(opened)}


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
        except ValueError as exc:
            diagnostics.append(str(exc))
            _, receipts, _ = collector.inventory(conn, run, sha, {})
        counts, rows = collector.review(conn, receipts, details=details)
    if details:
        return 0, {"review": counts, "translations": rows, "workers": progress, "diagnostics": diagnostics}
    path = dashboard.render(cfg, directory, run, state, progress, receipts, counts, stale=bool(diagnostics))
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


def _format_preview(preview):
    skipped = preview.get("skipped") or {}
    skipped_text = ", ".join(f"{k}={v}" for k, v in sorted(skipped.items())) if skipped else "none"
    return "\n".join([
        "--- Dispatch Preview ---",
        f"  Mode:           {preview['mode']} ({preview['profile']})",
        f"  Preset:         {preview['preset']}",
        f"  Packs:          {preview['packs']}",
        f"  Entries:        {preview['representatives']} representatives ({preview['linked_targets']} linked targets)",
        f"  Workers:        {preview['workers']}",
        f"  Packet bytes:   {preview['packet_bytes']:,}",
        f"  Skipped:        {skipped_text}",
    ])


def choose(cfg, args):
    print("1. GitHub MCP    2. ZIP round trip    3. Agent")
    print("P. Progress      V. Review local      R. Resume")
    print("H. Reopen hold   X. Close active      B. Set up board")
    print("Q. Cancel")
    selection = input("Select dispatch action: ").strip().lower()
    if selection == "q" or not selection:
        return False
    if selection == "b":
        args.setup_board = True
    elif selection == "p":
        args.status, args.open = True, True
    elif selection == "v":
        args.review = True
    elif selection == "r":
        args.resume = manifest.get_pointer(cfg).get("run_id")
        if not args.resume:
            raise ValueError("No current dispatch to resume")
    elif selection == "h":
        entry_id = input("Held entry ID to reopen (Enter to cancel): ").strip()
        if not entry_id:
            return False
        args.reopen_hold = entry_id
    elif selection == "x":
        active_run = manifest.get_pointer(cfg).get("run_id")
        if not active_run:
            raise ValueError("No current dispatch to close")
        args.close = active_run
    elif selection in {"1", "2", "3"}:
        args.mode = MODES[int(selection) - 1]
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
    else:
        raise ValueError("Unknown dispatch action")
    return True


def start(cfg, glossary, args):
    if not args.mode:
        raise ValueError("Choose --mode github, zip or agent")
    if args.mode not in cfg.ops.pilot_verified_modes and not (args.synthetic or args.allow_unverified):
        raise ValueError(
            "Transport pilot is unverified. Pass --allow-unverified for a draft-only run "
            "on this workspace or --synthetic on an isolated synthetic workspace."
        )
    if manifest.get_pointer(cfg).get("active"):
        raise ValueError("An active dispatch already exists. Use --status, --resume or --close.")
    categories = _parse_csv(args.category)
    unit_ids = _parse_units(args.unit)
    is_fresh_split = bool(args.prepare or args.repair)
    identity = manifest.current(cfg, glossary)
    preset = args.preset or getattr(cfg.ops, f"{args.mode}_preset")
    initial = PRESETS[preset]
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
                split_config=capacity.split, statuses=statuses, limit=args.limit,
                categories=categories,
                unit_ids=unit_ids,
                pattern_rules_path=cfg.pattern_rules_path, parent_workpack_ids=parents,
                fail_on_v2_term_overflow=True,
            )
    reuse_categories = None if is_fresh_split else categories
    reuse_units = None if is_fresh_split else unit_ids
    reuse_limit = None if is_fresh_split else args.limit
    if args.interactive:
        print("Verifying selected workpacks...")
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        conn.execute("BEGIN")
        generation, packs, packets, skipped = manifest.verify_generation(
            conn,
            cfg,
            glossary,
            identity,
            categories=reuse_categories,
            unit_ids=reuse_units,
            limit=reuse_limit,
        )
    if not packs:
        return 0, {"status": "No open workpacks", "skipped": skipped}
    previous = manifest.get_pointer(cfg)
    if not is_fresh_split and previous.get("abandoned_generation") == generation:
        raise ValueError("Prepare a fresh generation before reassigning abandoned work")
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
    groups = assign(packs, capacity)
    preview = {
        "mode": args.mode, "profile": identity["profile"], "preset": preset,
        "workers": len(groups), "packs": len(packs), "representatives": sum(len(p["entry_ids"]) for p in packs),
        "linked_targets": sum(len(p["target_ids"]) for p in packs),
        "packet_bytes": sum(p["bytes"] for p in packs), "skipped": skipped,
    }
    if args.interactive:
        print(_format_preview(preview))
        if args.repair:
            for pack in packs:
                print(pack["workpack_id"], ", ".join(pack["target_ids"]))
        if not confirm("Publish this assignment?"):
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
                unit_ids=reuse_units,
                limit=reuse_limit,
            ) != (generation, packs, packets, skipped):
                raise ValueError("Workspace changed while the preview was open")
    directory, run, _ = manifest.freeze(
        cfg, identity, generation, args.mode, capacity, packs, packets, board=board, synthetic=args.synthetic,
    )
    state = publish(cfg, directory, run, {"status": "PREPARED"})
    counts = {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0}
    path = dashboard.render(cfg, directory, run, state, {}, {}, counts)
    return 0, dict(preview, dispatch_id=run["run_id"], status=state["status"], dashboard=str(path),
                   **open_dashboard(path, args.open))


def dispatch(cfg, glossary, args):
    if args.setup_board:
        return setup_board(cfg, args)
    if not any((args.status, args.review, args.resume, args.close, args.reopen_hold)):
        return start(cfg, glossary, args)
    directory, run, sha, state = manifest.load_run(cfg, args.resume or args.close)
    if args.close:
        if state["status"] == "CLOSED":
            return 0, {"status": "CLOSED", "dispatch_id": run["run_id"]}
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            packs, receipts, _ = collector.inventory(conn, run, sha, {})
        pending = sorted(packs.keys() - receipts.keys())
        if pending and not (args.yes or confirm("Abandon " + ", ".join(pending) + "?")):
            return 0, {"status": "Cancelled", "unreceived": pending}
        selected = manifest.get_pointer(cfg)
        if pending:
            abandoned = dict(selected.get("abandoned_pack_ids") or {})
            prior_ids = set(abandoned.get(run["generation"]) or ())
            abandoned[run["generation"]] = sorted(prior_ids | set(pending))
            atomic(manifest.pointer(cfg), encode(dict(selected, abandoned_pack_ids=abandoned)))
        state = save_state(directory, state, "CLOSED", closed_at=manifest.timestamp())
        release(cfg)
        if args.open:
            _, details = snapshot(cfg, directory, run, sha, state, args)
            return 0, dict(details, unreceived=pending)
        return 0, {"status": "CLOSED", "unreceived": pending}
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
        if run["mode"] != "agent" or not state.get("published"):
            raise ValueError("Only a published Agent dispatch supports reopening holds")
        agent_job.reopen(directory, collector.assignments(directory, run), args.reopen_hold)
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
