"""Operator entry points for dispatch, progress and collection."""

import webbrowser
from dataclasses import replace
from uuid import uuid4

from mimi.db.store import WorkspaceStore
from mimi.extract.glossary_sync import open_workspace_readonly
from mimi.workpack.splitter import split_workpacks

from . import agent_job, collector, dashboard, github, manifest, zip_bundle
from .capacity import PRESETS, assign
from .protocol import atomic, decode, encode, lock, read, safe_path

MODES = ("github", "zip", "agent")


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
    dispatch.add_argument("--category")
    dispatch.add_argument("--unit")
    dispatch.add_argument("--limit", type=positive)
    dispatch.add_argument("--packs-per-worker", type=positive)
    dispatch.add_argument("--max-entries-per-worker", type=positive)
    dispatch.add_argument("--max-jp-chars-per-worker", type=positive)
    dispatch.add_argument("--open", action="store_true")
    dispatch.add_argument("--yes", action="store_true", help="Confirm explicitly requested setup or closure")
    dispatch.add_argument("--synthetic", action="store_true", help="Confirm the workspace contains synthetic pilot data")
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


def choose(cfg, args):
    print("1. GitHub MCP    2. ZIP round trip    3. Agent    B. Set up board")
    print("P. Progress      R. Resume           Q. Cancel")
    selection = input("Select dispatch action: ").strip().lower()
    if selection == "q" or not selection:
        return False
    if selection == "b":
        args.setup_board = True
    elif selection == "p":
        args.status, args.open = True, True
    elif selection == "r":
        args.resume = manifest.get_pointer(cfg).get("run_id")
        if not args.resume:
            raise ValueError("No current dispatch to resume")
    elif selection in {"1", "2", "3"}:
        args.mode = MODES[int(selection) - 1]
        preset = input("Capacity [precision / standard / bulk-zip, Enter for default]: ").strip().lower()
        if preset and preset not in PRESETS:
            raise ValueError("Unknown capacity preset")
        args.preset = preset or None
        print("Prepare and repair write reusable workpacks before previewing the delivery.")
        source = input("Input [reuse / prepare / repair]: ").strip().lower() or "reuse"
        if source not in {"reuse", "prepare", "repair"}:
            raise ValueError("Unknown workpack selection")
        setattr(args, source, True)
        if args.mode not in cfg.ops.pilot_verified_modes:
            args.synthetic = confirm("Confirm the selected workspace contains only synthetic pilot data")
        args.open = True
    else:
        raise ValueError("Unknown dispatch action")
    return True


def start(cfg, glossary, args):
    if not args.mode:
        raise ValueError("Choose --mode github, zip or agent")
    if args.mode not in cfg.ops.pilot_verified_modes and not args.synthetic:
        raise ValueError("Transport pilot is unverified. Use synthetic pilot data with --synthetic.")
    if not (args.prepare or args.repair) and (args.category or args.unit or args.limit):
        raise ValueError("Category, unit and limit filters require --prepare or --repair")
    if manifest.get_pointer(cfg).get("active"):
        raise ValueError("An active dispatch already exists. Use --status, --resume or --close.")
    identity = manifest.current(cfg, glossary)
    preset = args.preset or getattr(cfg.ops, f"{args.mode}_preset")
    initial = PRESETS[preset]
    capacity = replace(initial, entries=args.max_entries_per_worker or initial.entries,
                       jp_chars=args.max_jp_chars_per_worker or initial.jp_chars,
                       packs=args.packs_per_worker or initial.packs)
    board = selected_board(cfg) if args.mode == "github" else None
    if board is not None:
        github.Board(cfg.ops.credential_name).verify(board)
    if args.prepare or args.repair:
        statuses = ["FLAGGED"] if args.repair else ["UNTRANSLATED", "STALE"]
        parents = []
        if args.repair and manifest.get_pointer(cfg).get("run_id"):
            _, previous, _, _ = manifest.load_run(cfg)
            parents = [pack["workpack_id"] for worker in previous["workers"] for pack in worker["packs"]]
        with WorkspaceStore(cfg.workspace_db_path) as store:
            split_workpacks(
                store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
                split_config=capacity.split, statuses=statuses, limit=args.limit,
                categories=args.category.split(",") if args.category else None,
                unit_ids=[int(uid) for uid in args.unit.split(",")] if args.unit else None,
                pattern_rules_path=cfg.pattern_rules_path, parent_workpack_ids=parents,
                fail_on_v2_term_overflow=True,
            )
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        conn.execute("BEGIN")
        generation, packs, packets, skipped = manifest.verify_generation(conn, cfg, glossary, identity)
    if not packs:
        return 0, {"status": "No open workpacks", "skipped": skipped}
    previous = manifest.get_pointer(cfg)
    if previous.get("abandoned_generation") == generation:
        raise ValueError("Prepare a fresh generation before reassigning abandoned work")
    groups = assign(packs, capacity)
    preview = {
        "mode": args.mode, "profile": identity["profile"], "preset": preset,
        "workers": len(groups), "packs": len(packs), "representatives": sum(len(p["entry_ids"]) for p in packs),
        "linked_targets": sum(len(p["target_ids"]) for p in packs),
        "packet_bytes": sum(p["bytes"] for p in packs), "skipped": skipped,
    }
    if args.interactive:
        print(encode(preview).decode("utf-8"))
        if args.repair:
            for pack in packs:
                print(pack["workpack_id"], ", ".join(pack["target_ids"]))
        if not confirm("Publish this assignment?"):
            return 0, dict(preview, status="Cancelled")
        identity_now = manifest.current(cfg, glossary)
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            conn.execute("BEGIN")
            if identity_now != identity or manifest.verify_generation(conn, cfg, glossary, identity) != (
                generation, packs, packets, skipped
            ):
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
        atomic(manifest.pointer(cfg), encode(dict(selected, abandoned_generation=run["generation"])))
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
