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
from mimi.state.db import init_state_db, open_state_db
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
        raise CliUsageError(message, error_code="CLI_ARGUMENT_ERROR")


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


def _detect_command_label(argv: list[str]) -> str:
    tokens = [tok for tok in argv if not tok.startswith("-")]
    if not tokens:
        return "mimi"
    if tokens[0] == "db" and len(tokens) >= 2:
        return f"db {tokens[1]}"
    return tokens[0]


def _emit_output(*, json_mode: bool, envelope: dict[str, Any]) -> None:
    if json_mode:
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return

    if envelope["ok"]:
        sys.stdout.write(
            f"[OK] {envelope['command']}: "
            f"{json.dumps(envelope['summary'], ensure_ascii=False)}\n"
        )
        for warning in envelope["warnings"]:
            sys.stderr.write(f"[WARN] {warning['code']}: {warning['message']}\n")
    else:
        for err in envelope["errors"]:
            sys.stderr.write(f"[ERROR] {err['code']}: {err['message']}\n")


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
        envelope = build_envelope(
            ok=False,
            command=command_label,
            exit_code=exc.exit_code,
            summary={},
            warnings=[],
            errors=[exc.to_error_dict()],
            artifacts={},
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
