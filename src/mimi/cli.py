"""CLI entrypoint and JSON envelope v1 handler (RFC-0001 §5.2)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, NoReturn

from mimi import __version__
from mimi.config import reject_link_components
from mimi.delta.engine import get_state_status, ingest_master_snapshot
from mimi.exit_codes import CliUsageError, ExitCode, MimiError
from mimi.extract.export_jsonl import export_snapshot_jsonl
from mimi.masterio.readonly import open_master_readonly
from mimi.masterio.schema_probe import load_profile_spec, probe_derived_schema
from mimi.state.db import begin_immediate, init_state_db, open_state_db
from mimi.workflow.batch_builder import create_batches, finish_batch_artifacts, import_batch
from mimi.workflow.glossary_matcher import load_workflow_configs
from mimi.workflow.review import (
    approve_batch,
    approve_entry,
    approve_seed_run,
    archive_entry,
    review_import,
)
from mimi.xuat.collision import run_codec_validation_gate, run_global_collision_gate
from mimi.xuat.indexer import index_tl_root, seed_from_external_keys

CONTRACT_VERSION = 1


class _HelpRequested(Exception):
    def __init__(self, help_text: str, command_label: str) -> None:
        super().__init__(help_text)
        self.help_text = help_text
        self.command_label = command_label


class _VersionRequested(Exception):
    pass


class _HelpAction(argparse.Action):
    def __init__(
        self,
        option_strings: list[str],
        dest: str = argparse.SUPPRESS,
        default: str = argparse.SUPPRESS,
        help: str | None = None,
    ) -> None:
        super().__init__(
            option_strings=option_strings,
            dest=dest,
            default=default,
            nargs=0,
            help=help,
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> NoReturn:
        cmd_label = getattr(parser, "_mimi_command_label", parser.prog)
        raise _HelpRequested(parser.format_help(), str(cmd_label))


class _VersionAction(argparse.Action):
    def __init__(
        self,
        option_strings: list[str],
        dest: str = argparse.SUPPRESS,
        default: str = argparse.SUPPRESS,
        help: str | None = None,
    ) -> None:
        super().__init__(
            option_strings=option_strings,
            dest=dest,
            default=default,
            nargs=0,
            help=help,
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> NoReturn:
        raise _VersionRequested()


class _MimiArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass that raises CliUsageError instead of exiting directly."""

    def __init__(self, *args: Any, command_label: str = "mimi", **kwargs: Any) -> None:
        kwargs.setdefault("add_help", False)
        super().__init__(*args, **kwargs)
        self._mimi_command_label = command_label
        self.add_argument("-h", "--help", action=_HelpAction, help="Show help and exit.")

    def error(self, message: str) -> NoReturn:
        raise CliUsageError(
            message,
            error_code="CLI_ARGUMENT_ERROR",
            detail={"_command_label": self._mimi_command_label},
        )


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


def build_envelope(
    *,
    ok: bool,
    command: str,
    exit_code: int,
    summary: dict[str, Any] | None = None,
    warnings: list[dict[str, Any]] | None = None,
    errors: list[dict[str, Any]] | None = None,
    artifacts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a schema-valid cli_envelope.v1 dict."""
    code = int(exit_code)
    if code != 0 and ok:
        raise ValueError("Non-zero exit_code must never be paired with ok=True.")
    return {
        "contract_version": CONTRACT_VERSION,
        "ok": ok,
        "command": command,
        "exit_code": code,
        "summary": summary if summary is not None else {},
        "warnings": warnings if warnings is not None else [],
        "errors": errors if errors is not None else [],
        "artifacts": artifacts if artifacts is not None else {},
    }


def _add_shared_flags(target: argparse.ArgumentParser, *, is_root: bool) -> None:
    json_default: Any = False if is_root else argparse.SUPPRESS
    ws_default: Any = Path.cwd() / "workspace" if is_root else argparse.SUPPRESS
    sdb_default: Any = None if is_root else argparse.SUPPRESS
    target.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=json_default,
        help="Emit a single UTF-8 cli_envelope.v1 JSON object on stdout.",
    )
    target.add_argument(
        "--workspace",
        type=Path,
        default=ws_default,
        help="Runtime workspace root directory (gitignored).",
    )
    target.add_argument(
        "--state-db",
        type=Path,
        default=sdb_default,
        help="Explicit path to mimi_state.sqlite3 (overrides --workspace default).",
    )
    target.add_argument("--config-dir", type=Path, default=None if is_root else argparse.SUPPRESS)


def _build_parser() -> _MimiArgumentParser:
    parser = _MimiArgumentParser(
        prog="mimi",
        command_label="mimi",
        description="Leave it to Mimi — deterministic Priconne JP Master DB localization toolkit.",
    )
    parser.add_argument("--version", action=_VersionAction, help="Show program version and exit.")
    _add_shared_flags(parser, is_root=True)

    subparsers = parser.add_subparsers(dest="command_group")

    init_parser = subparsers.add_parser(
        "init",
        command_label="init",
        help="Initialize or migrate workspace and State DB.",
    )
    _add_shared_flags(init_parser, is_root=False)
    init_parser.set_defaults(handler=_cmd_init, command_label="init")

    db_parser = subparsers.add_parser(
        "db",
        command_label="db",
        help="Read-only Master DB inspection commands.",
    )
    _add_shared_flags(db_parser, is_root=False)
    db_sub = db_parser.add_subparsers(dest="db_command")

    inspect_parser = db_sub.add_parser(
        "inspect",
        command_label="db inspect",
        help="Inspect a Master DB snapshot read-only and verify schema anchors.",
    )
    _add_shared_flags(inspect_parser, is_root=False)
    inspect_parser.add_argument(
        "--master-db",
        type=Path,
        required=True,
        help="Path to finalized read-only Master DB (e.g. master_cdb_derived.db).",
    )
    inspect_parser.add_argument(
        "--profile",
        choices=("derived-v1",),
        default="derived-v1",
        help="Adapter profile to verify (supports derived-v1).",
    )
    inspect_parser.add_argument(
        "--profile-config",
        type=Path,
        default=None,
        help="Optional explicit path to adapter anchor JSON config.",
    )
    inspect_parser.add_argument(
        "--quick-check",
        action="store_true",
        help="Run SQLite PRAGMA quick_check(2) on the read-only Master DB.",
    )
    inspect_parser.set_defaults(handler=_cmd_db_inspect, command_label="db inspect")

    ingest_parser = subparsers.add_parser(
        "ingest",
        command_label="ingest",
        help="Extract a finalized Master DB read-only and publish a Delta snapshot.",
    )
    _add_shared_flags(ingest_parser, is_root=False)
    ingest_parser.add_argument(
        "--master-db",
        type=Path,
        required=True,
        help="Path to finalized read-only Master DB (e.g. master_cdb_derived.db).",
    )
    ingest_parser.add_argument(
        "--profile",
        choices=("derived-v1",),
        default="derived-v1",
        help="Adapter profile to extract (supports derived-v1).",
    )
    ingest_parser.add_argument(
        "--profile-config",
        type=Path,
        default=None,
        help="Optional explicit path to adapter anchor JSON config.",
    )
    ingest_parser.add_argument(
        "--allow-mass-removal",
        action="store_true",
        help="Explicitly override the >20%% per-table mass-removal circuit breaker.",
    )
    ingest_parser.add_argument(
        "--quick-check",
        action="store_true",
        help="Run SQLite PRAGMA quick_check(2) on the read-only Master DB.",
    )
    ingest_parser.set_defaults(handler=_cmd_ingest, command_label="ingest")

    export_parser = subparsers.add_parser(
        "export-jsonl",
        command_label="export-jsonl",
        help="Export a COMPLETE snapshot from State DB into a Kyouka-compatible JSONL file.",
    )
    _add_shared_flags(export_parser, is_root=False)
    export_parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Destination path for the exported UTF-8 JSONL file.",
    )
    export_parser.add_argument(
        "--snapshot-id",
        type=int,
        default=None,
        help="Specific COMPLETE snapshot_id to export (defaults to latest COMPLETE).",
    )
    export_parser.set_defaults(handler=_cmd_export_jsonl, command_label="export-jsonl")

    status_parser = subparsers.add_parser(
        "status",
        command_label="status",
        help="Report State DB snapshot, presence, and workflow counts.",
    )
    _add_shared_flags(status_parser, is_root=False)
    status_parser.set_defaults(handler=_cmd_status, command_label="status")

    index_tl_parser = subparsers.add_parser(
        "index-tl",
        command_label="index-tl",
        help="Index a PriconneRe-TL XUAT translation tree read-only into State DB.",
    )
    _add_shared_flags(index_tl_parser, is_root=False)
    index_tl_parser.add_argument(
        "--tl-root",
        type=Path,
        required=True,
        help="Path to PriconneRe-TL repository root or Translation/en/Text directory.",
    )
    index_tl_parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="Allow clearing an existing external index when the scanned TL root has no keys.",
    )
    index_tl_parser.set_defaults(handler=_cmd_index_tl, command_label="index-tl")

    seed_tl_parser = subparsers.add_parser(
        "seed-tl",
        command_label="seed-tl",
        help="Conservatively seed exact PriconneRe-TL matches as DRAFTED revisions.",
    )
    _add_shared_flags(seed_tl_parser, is_root=False)
    seed_tl_parser.add_argument(
        "--snapshot-id",
        type=int,
        default=None,
        help="Specific COMPLETE snapshot_id to seed (defaults to latest COMPLETE).",
    )
    seed_tl_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate candidate seeds without writing to State DB.",
    )
    seed_tl_parser.set_defaults(handler=_cmd_seed_tl, command_label="seed-tl")

    collisions_parser = subparsers.add_parser(
        "check-collisions",
        command_label="check-collisions",
        help="Run the global 4-form whitespace XUAT collision gate (Classes A/B/C/D).",
    )
    _add_shared_flags(collisions_parser, is_root=False)
    collisions_parser.add_argument(
        "--snapshot-id",
        type=int,
        default=None,
        help="Specific COMPLETE snapshot_id to check (defaults to latest COMPLETE).",
    )
    collisions_parser.set_defaults(handler=_cmd_check_collisions, command_label="check-collisions")

    codec_parser = subparsers.add_parser(
        "check-codec",
        command_label="check-codec",
        help="Validate active translated candidates against XUAT codec & tag/placeholder rules.",
    )
    _add_shared_flags(codec_parser, is_root=False)
    codec_parser.add_argument(
        "--snapshot-id",
        type=int,
        default=None,
        help="Specific COMPLETE snapshot_id to validate (defaults to latest COMPLETE).",
    )
    codec_parser.set_defaults(handler=_cmd_check_codec, command_label="check-codec")

    batch_parser = subparsers.add_parser(
        "batch", command_label="batch", help="Build and manage pinned translation batches."
    )
    _add_shared_flags(batch_parser, is_root=False)
    batch_sub = batch_parser.add_subparsers(dest="batch_command")
    p = batch_sub.add_parser("create", command_label="batch create")
    _add_shared_flags(p, is_root=False)
    p.add_argument("--snapshot-id", type=int)
    p.add_argument("--unit-id", type=int)
    p.add_argument("--category")
    p.add_argument("--max-batches", type=int)
    p.add_argument("--clipboard", action="store_true")
    p.set_defaults(handler=_cmd_batch_create, command_label="batch create")
    p = batch_sub.add_parser("import", command_label="batch import")
    _add_shared_flags(p, is_root=False)
    p.add_argument("--batch-id", type=int, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--retry", action="store_true")
    p.add_argument("--origin", choices=("ai", "human"), default="ai")
    p.add_argument("--waive-gates", default="")
    p.add_argument("--waive-reason")
    p.set_defaults(handler=_cmd_batch_import, command_label="batch import")
    p = batch_sub.add_parser("status", command_label="batch status")
    _add_shared_flags(p, is_root=False)
    p.add_argument("--batch-id", type=int)
    p.add_argument("--regenerate-artifacts", action="store_true")
    p.set_defaults(handler=_cmd_batch_status, command_label="batch status")
    p = batch_sub.add_parser("cancel", command_label="batch cancel")
    _add_shared_flags(p, is_root=False)
    p.add_argument("--batch-id", type=int, required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=_cmd_batch_cancel, command_label="batch cancel")

    review_parser = subparsers.add_parser(
        "review", command_label="review", help="Import tiered QA review decisions."
    )
    _add_shared_flags(review_parser, is_root=False)
    review_sub = review_parser.add_subparsers(dest="review_command")
    p = review_sub.add_parser("import", command_label="review import")
    _add_shared_flags(p, is_root=False)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--role", choices=("chatgpt", "qwen", "human"), required=True)
    p.add_argument("--batch-id", type=int)
    p.add_argument("--waive-gates", default="")
    p.add_argument("--waive-reason")
    p.set_defaults(handler=_cmd_review_import, command_label="review import")

    p = subparsers.add_parser("approve", command_label="approve")
    _add_shared_flags(p, is_root=False)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--entry-id")
    g.add_argument("--batch-id", type=int)
    g.add_argument("--import-run", type=int)
    p.add_argument("--source-version-id", type=int)
    p.add_argument("--clean-only", action="store_true")
    p.add_argument("--spot-check-note")
    p.add_argument("--approved-by", default="maintainer")
    p.set_defaults(handler=_cmd_approve, command_label="approve")

    entry_parser = subparsers.add_parser("entry", command_label="entry")
    _add_shared_flags(entry_parser, is_root=False)
    entry_sub = entry_parser.add_subparsers(dest="entry_command")
    for action in ("archive", "unarchive"):
        p = entry_sub.add_parser(action, command_label=f"entry {action}")
        _add_shared_flags(p, is_root=False)
        p.add_argument("entry_id")
        p.add_argument("--reason", required=True)
        p.set_defaults(
            handler=_cmd_entry_presence,
            command_label=f"entry {action}",
            unarchive=action == "unarchive",
        )

    tl_parser = subparsers.add_parser("tl", command_label="tl")
    _add_shared_flags(tl_parser, is_root=False)
    tl_sub = tl_parser.add_subparsers(dest="tl_command")
    p = tl_sub.add_parser("seed", command_label="tl seed")
    _add_shared_flags(p, is_root=False)
    p.add_argument("--snapshot-id", type=int)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--recheck-drafted-seeds", action="store_true")
    p.add_argument("--tl-root", type=Path)
    p.set_defaults(handler=_cmd_tl_seed, command_label="tl seed")

    return parser


def _resolve_state_db_path(args: argparse.Namespace) -> Path:
    if args.state_db is not None:
        return Path(args.state_db)
    return Path(args.workspace) / "state" / "mimi_state.sqlite3"


def _cmd_init(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    workspace = reject_link_components(Path(args.workspace))
    state_db_path = reject_link_components(_resolve_state_db_path(args))

    summary = init_state_db(state_db_path)

    for subdir in ("state", "quarantine", "reports", "batches", "out"):
        target_dir = reject_link_components(workspace / subdir)
        target_dir.mkdir(parents=True, exist_ok=True)

    artifacts = {
        "workspace": str(workspace),
        "state_db": summary["state_db"],
    }
    return summary, [], artifacts


def _cmd_db_inspect(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    quarantine_dir = reject_link_components(Path(args.workspace) / "quarantine")
    profile_spec = load_profile_spec(args.profile_config, quarantine_dir=quarantine_dir)

    with open_master_readonly(
        args.master_db,
        run_quick_check=bool(args.quick_check),
    ) as handle:
        report = probe_derived_schema(handle.connection, profile_spec)
        master_sha256 = handle.sha256
        master_size = handle.size_bytes
        master_path = str(handle.path)

    summary = report.to_summary_dict()
    summary["master_db_sha256"] = master_sha256
    summary["master_db_size_bytes"] = master_size
    warnings = [w.to_dict() for w in report.warnings]
    artifacts = {"master_db": master_path}
    return summary, warnings, artifacts


def _cmd_ingest(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    quarantine_dir = reject_link_components(Path(args.workspace) / "quarantine")
    state_db_path = reject_link_components(_resolve_state_db_path(args))

    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        report = ingest_master_snapshot(
            conn,
            args.master_db,
            profile_config_path=args.profile_config,
            quarantine_dir=quarantine_dir,
            allow_mass_removal=bool(args.allow_mass_removal),
            run_quick_check=bool(args.quick_check),
        )
    finally:
        conn.close()

    artifacts = {
        "state_db": str(state_db_path),
        "master_db": str(Path(args.master_db).resolve()),
    }
    return report.to_summary_dict(), list(report.warnings), artifacts


def _cmd_export_jsonl(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    state_db_path = reject_link_components(_resolve_state_db_path(args))
    out_path = reject_link_components(Path(args.output))

    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        summary = export_snapshot_jsonl(
            conn,
            out_path,
            snapshot_id=args.snapshot_id,
            protected_db_path=state_db_path,
        )
    finally:
        conn.close()

    artifacts = {
        "state_db": str(state_db_path),
        "jsonl": summary["output_path"],
    }
    return summary, [], artifacts


def _cmd_status(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    state_db_path = reject_link_components(_resolve_state_db_path(args))
    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        summary = get_state_status(conn)
        summary["stage4"] = {
            "seed_runs": int(conn.execute("SELECT COUNT(*) FROM seed_runs").fetchone()[0]),
            "batches_open": int(
                conn.execute("SELECT COUNT(*) FROM batches WHERE status='OPEN'").fetchone()[0]
            ),
            "batches_repair_needed": int(
                conn.execute(
                    "SELECT COUNT(*) FROM batches WHERE status='REPAIR_NEEDED'"
                ).fetchone()[0]
            ),
            "batches_imported": int(
                conn.execute("SELECT COUNT(*) FROM batches WHERE status='IMPORTED'").fetchone()[0]
            ),
            "review_events": int(conn.execute("SELECT COUNT(*) FROM review_events").fetchone()[0]),
            "compiled_rows": int(conn.execute("SELECT COUNT(*) FROM v_compiled").fetchone()[0]),
        }
    finally:
        conn.close()

    artifacts = {"state_db": str(state_db_path)}
    return summary, [], artifacts


def _cmd_index_tl(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    state_db_path = reject_link_components(_resolve_state_db_path(args))
    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        report = index_tl_root(conn, args.tl_root, allow_empty=bool(args.allow_empty))
    finally:
        conn.close()

    warnings = [
        {
            "code": str(a.get("code", "TL_ANOMALY")),
            "message": str(a.get("detail", a.get("code", "TL anomaly detected."))),
            "detail": {k: v for k, v in a.items() if k not in ("code", "detail")},
        }
        for a in report.anomalies[:50]
    ]
    artifacts = {
        "state_db": str(state_db_path),
        "tl_root": report.root_path,
    }
    return report.to_summary_dict(), warnings, artifacts


def _cmd_seed_tl(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    state_db_path = reject_link_components(_resolve_state_db_path(args))
    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        report = seed_from_external_keys(
            conn,
            snapshot_id=args.snapshot_id,
            dry_run=bool(args.dry_run),
        )
    finally:
        conn.close()

    artifacts = {"state_db": str(state_db_path)}
    return report.to_summary_dict(), list(report.warnings[:50]), artifacts


def _cmd_check_collisions(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    state_db_path = reject_link_components(_resolve_state_db_path(args))
    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        report = run_global_collision_gate(
            conn,
            snapshot_id=args.snapshot_id,
            raise_on_block=True,
        )
    finally:
        conn.close()

    artifacts = {"state_db": str(state_db_path)}
    return report.to_summary_dict(), [], artifacts


def _cmd_check_codec(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    state_db_path = reject_link_components(_resolve_state_db_path(args))
    conn = open_state_db(state_db_path, require_latest_schema=True)
    try:
        report = run_codec_validation_gate(
            conn,
            snapshot_id=args.snapshot_id,
            raise_on_block=True,
        )
    finally:
        conn.close()

    artifacts = {"state_db": str(state_db_path)}
    return report.to_summary_dict(), [], artifacts


def _workflow_db(args: argparse.Namespace):
    return open_state_db(
        reject_link_components(_resolve_state_db_path(args)), require_latest_schema=True
    )


def _read_workflow_input(path: Path) -> bytes:
    try:
        safe = reject_link_components(path)
        if not safe.is_file():
            raise OSError("input is not a regular file")
        if safe.stat().st_size > 8 * 1024 * 1024:
            from mimi.exit_codes import WorkflowValidationError

            raise WorkflowValidationError(
                "Workflow input exceeds 8 MiB.",
                error_code="PAYLOAD_TOO_LARGE",
                detail={"max_bytes": 8 * 1024 * 1024},
            )
        return safe.read_bytes()
    except MimiError:
        raise
    except OSError as exc:
        raise CliUsageError(
            f"Cannot read workflow input {path}: {exc}", error_code="WORKFLOW_INPUT_UNREADABLE"
        ) from exc


def _cmd_batch_create(args: argparse.Namespace):
    if args.clipboard and sys.platform != "win32":
        raise CliUsageError(
            "Clipboard support is available only on Windows.", error_code="PLATFORM_UNSUPPORTED"
        )
    config = load_workflow_configs(
        args.config_dir, quarantine_dir=Path(args.workspace) / "quarantine"
    )
    conn = _workflow_db(args)
    staged = []
    try:
        begin_immediate(conn, "batch create")
        summary, warnings, staged = create_batches(
            conn,
            workspace=Path(args.workspace),
            snapshot_id=args.snapshot_id,
            config=config,
            unit_id_filter=args.unit_id,
            category_filter=args.category,
            max_batches=args.max_batches,
        )
        conn.execute("COMMIT")
        try:
            finish_batch_artifacts(staged)
        except OSError as exc:
            warnings.append(
                {
                    "code": "BATCH_ARTIFACT_REPLACE_FAILED",
                    "message": (
                        "Batch was committed but artifact replacement failed; "
                        "regenerate with batch status."
                    ),
                    "detail": {"error": str(exc)},
                }
            )
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        for temp_path, _target_path in staged:
            temp_path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    if args.clipboard and not any(
        warning.get("code") == "BATCH_ARTIFACT_REPLACE_FAILED" for warning in warnings
    ):
        if not summary.get("batches_created"):
            warnings.append(
                {
                    "code": "CLIPBOARD_NO_BATCH",
                    "message": "No batch was created; clipboard was not changed.",
                    "detail": {},
                }
            )
        else:
            if len(summary["batches_created"]) > 1:
                warnings.append(
                    {
                        "code": "CLIPBOARD_PACKS_SKIPPED",
                        "message": (
                            "Copied the first deterministic batch; "
                            "remaining packs were not copied."
                        ),
                        "detail": {
                            "skipped_batch_ids": [
                                b["batch_id"] for b in summary["batches_created"][1:]
                            ]
                        },
                    }
                )
            from mimi.workflow.clipboard_win import copy_text

            batch_path = (
                Path(args.workspace)
                / "batches"
                / str(summary["batches_created"][0]["batch_id"])
                / "prompt_translate_gemini.md"
            )
            copy_text(batch_path.read_text(encoding="utf-8"))
    return summary, warnings, {"state_db": str(_resolve_state_db_path(args))}


def _cmd_batch_import(args: argparse.Namespace):
    config = load_workflow_configs(
        args.config_dir, quarantine_dir=Path(args.workspace) / "quarantine"
    )
    conn = _workflow_db(args)
    try:
        summary, warnings, artifacts = import_batch(
            conn,
            batch_id=args.batch_id,
            payload=_read_workflow_input(args.input),
            origin=args.origin,
            retry=args.retry,
            config=config,
            workspace=Path(args.workspace),
            waiver_gates={x.strip().upper() for x in args.waive_gates.split(",") if x.strip()},
            waiver_reason=args.waive_reason,
        )
        return summary, warnings, artifacts
    finally:
        conn.close()


def _cmd_batch_status(args: argparse.Namespace):
    config = (
        load_workflow_configs(args.config_dir, quarantine_dir=Path(args.workspace) / "quarantine")
        if args.regenerate_artifacts
        else None
    )
    conn = _workflow_db(args)
    staged = []
    try:
        if args.regenerate_artifacts:
            begin_immediate(conn, "batch status artifact regeneration")
        sql = (
            "SELECT batch_id,snapshot_id,scope_key,status,retry_count,pro"
            "mpt_sha256,manifest_path,unit_id,category FROM batches"
        )
        rows = conn.execute(
            sql + (" WHERE batch_id=?" if args.batch_id is not None else "") + " ORDER BY batch_id",
            ((args.batch_id,) if args.batch_id is not None else ()),
        ).fetchall()
        summary = {
            "batches": [
                dict(
                    zip(
                        (
                            "batch_id",
                            "snapshot_id",
                            "scope_key",
                            "status",
                            "retry_count",
                            "prompt_sha256",
                            "manifest_path",
                            "unit_id",
                            "category",
                        ),
                        row,
                        strict=True,
                    )
                )
                for row in rows
            ]
        }
        warnings = []
        if args.regenerate_artifacts:
            from mimi.state.transitions import record_state_event
            from mimi.workflow.batch_builder import (
                _canonical_json,
                _prior_translation,
                _write_after_commit,
                render_batch_artifacts,
                render_repair_prompt,
            )

            for row in rows:
                (
                    batch_id,
                    snapshot,
                    scope,
                    status,
                    retry_count,
                    old_hash,
                    manifest_raw,
                    unit_id,
                    category,
                ) = row
                manifest_path = reject_link_components(Path(manifest_raw))
                batch_items = conn.execute(
                    """SELECT bi.entry_id,bi.source_version_id,bi.context_sha256,bi.item_order,
                              bi.status,bi.revision_id,bi.validation_report_json,sv.key_text,
                              e.source_table,e.field_path,se.routing_scope,ew.workflow_state,
                              r.origin,r.agent_role
                       FROM batch_items bi JOIN source_versions sv ON sv.entry_id=bi.entry_id
                        AND sv.source_version_id=bi.source_version_id
                       JOIN entries e ON e.entry_id=bi.entry_id
                       JOIN snapshot_entries se ON se.snapshot_id=? AND se.entry_id=bi.entry_id
                        AND se.source_version_id=bi.source_version_id
                       LEFT JOIN entry_work ew ON ew.entry_id=bi.entry_id
                        AND ew.source_version_id=bi.source_version_id
                       LEFT JOIN revisions r ON r.revision_id=bi.revision_id
                       WHERE bi.batch_id=? ORDER BY bi.item_order""",
                    (snapshot, batch_id),
                ).fetchall()
                render_items = []
                for item in batch_items:
                    prior = None
                    prior = _prior_translation(conn, str(item[0]), int(item[1]), int(snapshot))
                    render_items.append(
                        {
                            "entry_id": str(item[0]),
                            "source_version_id": int(item[1]),
                            "context_sha256": str(item[2]),
                            "key_text": str(item[7]),
                            "source_table": str(item[8]),
                            "field_path": str(item[9]),
                            "routing_scope": str(item[10]),
                            "prior": prior,
                        }
                    )
                manifest, prompt_text, new_hash = render_batch_artifacts(
                    conn,
                    batch_id=int(batch_id),
                    snapshot_id=int(snapshot),
                    scope_key=str(scope),
                    unit_id=unit_id,
                    category=str(category),
                    items=render_items,
                    config=config,
                )
                staged.append(_write_after_commit(manifest_path, _canonical_json(manifest) + "\n"))
                staged.append(
                    _write_after_commit(
                        manifest_path.parent / "prompt_translate_gemini.md", prompt_text
                    )
                )
                ai_failed = any(
                    item[4] == "FAILED"
                    and item[5] is not None
                    and (item[12] == "AI_DRAFT" or item[13] == "GEMINI")
                    for item in batch_items
                )
                if status == "REPAIR_NEEDED" and int(retry_count) < 2 and ai_failed:
                    failures = [item for item in batch_items if item[4] == "FAILED"]
                    repair_rows = []
                    for item in failures:
                        try:
                            report = json.loads(item[6] or "{}")
                        except (TypeError, ValueError):
                            report = {}
                        errors = report.get("errors", []) if isinstance(report, dict) else []
                        repair_rows.append(
                            {"entry_id": item[0], "errors": errors or ["GATE_FAILURE"]}
                        )
                    staged.append(
                        _write_after_commit(
                            manifest_path.parent / "repair_prompt.md",
                            render_repair_prompt(repair_rows),
                        )
                    )
                conn.execute(
                    (
                        "UPDATE batches SET prompt_sha256=?,updated_at=strftime('%Y-%"
                        "m-%dT%H:%M:%SZ','now') WHERE batch_id=?"
                    ),
                    (new_hash, batch_id),
                )
                record_state_event(
                    conn,
                    entity_type="batch",
                    entity_id=str(batch_id),
                    from_state=status,
                    to_state=status,
                    actor="maintainer",
                    reason="BATCH_ARTIFACT_REGENERATED",
                    detail={"old_prompt_sha256": old_hash, "new_prompt_sha256": new_hash},
                )
                if new_hash != old_hash:
                    warnings.append(
                        {
                            "code": "BATCH_CONFIG_DRIFT",
                            "message": "Stored prompt hash differs from the generated prompt.",
                            "detail": {"batch_id": batch_id},
                        }
                    )
            conn.execute("COMMIT")
            try:
                finish_batch_artifacts(staged)
            except OSError as exc:
                warnings.append(
                    {
                        "code": "BATCH_ARTIFACT_REPLACE_FAILED",
                        "message": (
                            "Database status is current but artifacts need another "
                            "regeneration attempt."
                        ),
                        "detail": {"error": str(exc)},
                    }
                )
            summary["batches"] = [
                {
                    **batch,
                    "prompt_sha256": conn.execute(
                        "SELECT prompt_sha256 FROM batches WHERE batch_id=?", (batch["batch_id"],)
                    ).fetchone()[0],
                }
                for batch in summary["batches"]
            ]
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        for temp, _target in staged:
            temp.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    if args.regenerate_artifacts:
        return summary, warnings, {}
    return summary, [], {}


def _cmd_batch_cancel(args: argparse.Namespace):
    if not args.reason.strip():
        raise CliUsageError(
            "A nonblank reason is required.", error_code="BATCH_CANCEL_REASON_REQUIRED"
        )
    conn = _workflow_db(args)
    try:
        begin_immediate(conn, "batch cancel")
        row = conn.execute(
            "SELECT status FROM batches WHERE batch_id=?", (args.batch_id,)
        ).fetchone()
        if row is None or row[0] not in ("OPEN", "REPAIR_NEEDED", "IMPORTED"):
            raise CliUsageError(
                "Batch cannot be cancelled in this state.", error_code="BATCH_NOT_CANCELLABLE"
            )
        conn.execute(
            "UPDATE batch_items SET status='SKIPPED' WHERE batch_id=? "
            "AND status IN ('PENDING','FAILED')",
            (args.batch_id,),
        )
        conn.execute(
            (
                "UPDATE batches SET status='CANCELLED',updated_at=strftime('%"
                "Y-%m-%dT%H:%M:%SZ','now') WHERE batch_id=?"
            ),
            (args.batch_id,),
        )
        from mimi.state.transitions import record_state_event

        record_state_event(
            conn,
            entity_type="batch",
            entity_id=str(args.batch_id),
            from_state=row[0],
            to_state="CANCELLED",
            actor="maintainer",
            reason=args.reason,
        )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {"batch_id": args.batch_id, "status": "CANCELLED"}, [], {}


def _cmd_review_import(args: argparse.Namespace):
    config = load_workflow_configs(
        args.config_dir, quarantine_dir=Path(args.workspace) / "quarantine"
    )
    conn = _workflow_db(args)
    try:
        summary, warnings = review_import(
            conn,
            payload=_read_workflow_input(args.input),
            role=args.role,
            configs=config,
            batch_id=args.batch_id,
            waiver_gates={x.strip().upper() for x in args.waive_gates.split(",") if x.strip()},
            waiver_reason=args.waive_reason,
        )
        return summary, warnings, {}
    finally:
        conn.close()


def _cmd_approve(args: argparse.Namespace):
    config = load_workflow_configs(
        args.config_dir, quarantine_dir=Path(args.workspace) / "quarantine"
    )
    conn = _workflow_db(args)
    approved = []
    summary = {}
    try:
        begin_immediate(conn, "approve")
        if args.entry_id:
            if args.clean_only or args.spot_check_note is not None:
                raise CliUsageError(
                    "Seed-run approval flags cannot be used with --entry-id.",
                    error_code="APPROVAL_MODE_FLAGS_INVALID",
                )
            if args.source_version_id is None:
                raise CliUsageError(
                    "--source-version-id is required with --entry-id",
                    error_code="APPROVAL_SOURCE_VERSION_REQUIRED",
                )
            from mimi.workflow.glossary_matcher import validator_policy_sha256

            approve_entry(
                conn,
                args.entry_id,
                args.source_version_id,
                approved_by=args.approved_by,
                policy_hash=validator_policy_sha256(config),
            )
            approved.append(args.entry_id)
        elif args.batch_id is not None:
            if (
                args.source_version_id is not None
                or args.clean_only
                or args.spot_check_note is not None
            ):
                raise CliUsageError(
                    "Batch approval does not accept entry or seed-run flags.",
                    error_code="APPROVAL_MODE_FLAGS_INVALID",
                )
            from mimi.workflow.glossary_matcher import validator_policy_sha256

            summary = approve_batch(
                conn,
                args.batch_id,
                approved_by=args.approved_by,
                policy_hash=validator_policy_sha256(config),
            )
        else:
            if args.source_version_id is not None:
                raise CliUsageError(
                    "--source-version-id cannot be used with --import-run.",
                    error_code="APPROVAL_MODE_FLAGS_INVALID",
                )
            if (
                not args.clean_only
                or args.spot_check_note is None
                or not args.spot_check_note.strip()
            ):
                raise CliUsageError(
                    "--import-run requires --clean-only and nonblank --spot-check-note",
                    error_code="IMPORT_RUN_APPROVAL_ARGS",
                )
            from mimi.workflow.glossary_matcher import validator_policy_sha256

            summary = approve_seed_run(
                conn,
                args.import_run,
                approved_by=args.approved_by,
                policy_hash=validator_policy_sha256(config),
                spot_check_note=args.spot_check_note,
            )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    if args.entry_id:
        return {"approved": approved, "approved_count": len(approved)}, [], {}
    warnings = summary.pop("warnings", []) if args.batch_id is not None else []
    return summary, warnings, {}


def _cmd_entry_presence(args: argparse.Namespace):
    if not args.reason.strip():
        raise CliUsageError("A nonblank reason is required.", error_code="ENTRY_REASON_REQUIRED")
    conn = _workflow_db(args)
    try:
        summary = archive_entry(conn, args.entry_id, reason=args.reason, unarchive=args.unarchive)
    finally:
        conn.close()
    return summary, [], {}


def _cmd_tl_seed(args: argparse.Namespace):
    from mimi.xuat.indexer import fingerprint_tl_root, seed_from_external_keys

    config = load_workflow_configs(
        args.config_dir, quarantine_dir=Path(args.workspace) / "quarantine"
    )
    conn = _workflow_db(args)
    try:
        disk_fingerprint = fingerprint_tl_root(args.tl_root) if args.tl_root else None
        report = seed_from_external_keys(
            conn,
            snapshot_id=args.snapshot_id,
            dry_run=bool(args.dry_run),
            root_kind="priconnere_tl",
            stage4=True,
            workflow_configs=config,
            expected_fingerprint=disk_fingerprint,
            recheck_drafted_seeds=bool(args.recheck_drafted_seeds),
        )
        return report.to_summary_dict(), report.warnings[:50], {"seed_run_id": report.seed_run_id}
    finally:
        conn.close()


def _detect_command_label(argv: list[str]) -> str:
    value_options = {"--workspace", "--state-db", "--config-dir"}
    tokens: list[str] = []
    skip_value = False
    for token in argv:
        if skip_value:
            skip_value = False
            continue
        if token in value_options:
            skip_value = True
            continue
        if token.startswith(tuple(f"{option}=" for option in value_options)):
            continue
        if not token.startswith("-"):
            tokens.append(token)
    if not tokens:
        return "mimi"
    if tokens[0] in {"db", "batch", "review", "entry", "tl"} and len(tokens) >= 2:
        return f"{tokens[0]} {tokens[1]}"
    return tokens[0]


def _emit_output(*, json_mode: bool, envelope: dict[str, Any]) -> None:
    envelope = _sanitize_envelope(envelope)
    if json_mode:
        sys.stdout.write(json.dumps(envelope, ensure_ascii=True) + "\n")
        sys.stdout.flush()
        return

    if envelope["ok"]:
        sys.stdout.write(
            f"[OK] {envelope['command']}: {json.dumps(envelope['summary'], ensure_ascii=True)}\n"
        )
        for warning in envelope["warnings"]:
            sys.stderr.write(f"[WARN] {warning['code']}: {warning['message']}\n")
    else:
        for err in envelope["errors"]:
            sys.stderr.write(f"[ERROR] {err['code']}: {err['message']}\n")


def _sanitize_envelope(value: Any) -> Any:
    if isinstance(value, str):
        return "".join("[SURROGATE]" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in value)
    if isinstance(value, list):
        return [_sanitize_envelope(item) for item in value]
    if isinstance(value, dict):
        return {
            str(_sanitize_envelope(key)): _sanitize_envelope(item) for key, item in value.items()
        }
    return value


def main(argv: list[str] | None = None) -> int:
    """Execute the Mimi CLI and return a contractual ExitCode integer."""
    _configure_utf8_streams()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in raw_argv
    command_label = _detect_command_label(raw_argv)
    parser = _build_parser()

    try:
        args = parser.parse_args(raw_argv)
        json_mode = bool(getattr(args, "json_output", json_mode))
        handler = getattr(args, "handler", None)
        if handler is None:
            raise CliUsageError(
                "A subcommand is required (try `mimi init`, `mimi db inspect`, "
                "`mimi ingest`, `mimi export-jsonl`, `mimi status`, "
                "`mimi index-tl`, `mimi seed-tl`, `mimi check-collisions`, or `mimi check-codec`).",
                error_code="MISSING_SUBCOMMAND",
            )
        command_label = str(getattr(args, "command_label", command_label))
        summary, warnings, artifacts = handler(args)
        envelope = build_envelope(
            ok=True,
            command=command_label,
            exit_code=ExitCode.OK,
            summary=summary,
            warnings=warnings,
            errors=[],
            artifacts=artifacts,
        )
        _emit_output(json_mode=json_mode, envelope=envelope)
        return int(ExitCode.OK)

    except _HelpRequested as exc:
        if json_mode:
            envelope = build_envelope(
                ok=True,
                command=exc.command_label,
                exit_code=ExitCode.OK,
                summary={"help": exc.help_text},
                warnings=[],
                errors=[],
                artifacts={},
            )
            _emit_output(json_mode=True, envelope=envelope)
        else:
            sys.stdout.write(exc.help_text)
            sys.stdout.flush()
        return int(ExitCode.OK)

    except _VersionRequested:
        if json_mode:
            envelope = build_envelope(
                ok=True,
                command="version",
                exit_code=ExitCode.OK,
                summary={"version": __version__},
                warnings=[],
                errors=[],
                artifacts={},
            )
            _emit_output(json_mode=True, envelope=envelope)
        else:
            sys.stdout.write(f"mimi {__version__}\n")
            sys.stdout.flush()
        return int(ExitCode.OK)

    except MimiError as exc:
        parser_label = exc.detail.pop("_command_label", None)
        if parser_label:
            command_label = str(parser_label)
        envelope = build_envelope(
            ok=False,
            command=command_label,
            exit_code=exc.exit_code,
            summary=getattr(exc, "summary", {}),
            warnings=getattr(exc, "warnings", []),
            errors=[exc.to_error_dict()],
            artifacts=getattr(exc, "artifacts", {}),
        )
        _emit_output(json_mode=json_mode, envelope=envelope)
        return int(exc.exit_code)

    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else int(ExitCode.INTERNAL_ERROR)
        if code == 0:
            return 0
        envelope = build_envelope(
            ok=False,
            command=command_label,
            exit_code=code if 0 <= code <= 8 else ExitCode.INTERNAL_ERROR,
            summary={},
            warnings=[],
            errors=[{"code": "SYSTEM_EXIT", "message": f"Exited with code {code}."}],
            artifacts={},
        )
        _emit_output(json_mode=json_mode, envelope=envelope)
        return int(envelope["exit_code"])

    except Exception as exc:
        envelope = build_envelope(
            ok=False,
            command=command_label,
            exit_code=ExitCode.INTERNAL_ERROR,
            summary={},
            warnings=[],
            errors=[
                {
                    "code": "INTERNAL_ERROR",
                    "message": f"{type(exc).__name__}: {exc}",
                }
            ],
            artifacts={},
        )
        _emit_output(json_mode=json_mode, envelope=envelope)
        return int(ExitCode.INTERNAL_ERROR)
