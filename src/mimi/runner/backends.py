"""Pluggable $0-budget translation backends: Parallel Web AI (prepare) and Local Agent CLI."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from mimi.config import RunnerConfig


@dataclass(slots=True)
class BackendRunSummary:
    backend: str
    batches_attempted: int
    batches_succeeded: int
    batches_skipped_existing: int
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "batches_attempted": self.batches_attempted,
            "batches_succeeded": self.batches_succeeded,
            "batches_skipped_existing": self.batches_skipped_existing,
            "errors": self.errors,
        }


class TranslatorBackend(Protocol):
    """Protocol seam for $0-budget local translation backends (e.g. prepare, agent-cli, future local MT)."""

    name: str

    def translate_workpacks(
        self,
        *,
        workpack_dir: Path,
        workpack_ids: list[str],
    ) -> BackendRunSummary: ...


class PrepareOnlyBackend:
    """No-op backend that leaves prompt packs ready for parallel Web AI tabs."""

    name = "prepare"

    def translate_workpacks(
        self,
        *,
        workpack_dir: Path,
        workpack_ids: list[str],
    ) -> BackendRunSummary:
        return BackendRunSummary(
            backend=self.name,
            batches_attempted=0,
            batches_succeeded=0,
            batches_skipped_existing=len(workpack_ids),
        )


def _split_agent_cmd_template(cmd_tpl: str, replacements: dict[str, str]) -> list[str]:
    """Tokenize command template first, then substitute paths so Windows spaces never split args."""
    raw_tokens = shlex.split(cmd_tpl, posix=(os.name != "nt"))
    out: list[str] = []
    for tok in raw_tokens:
        if os.name == "nt" and len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
            tok = tok[1:-1]
        out.append(tok.format(**replacements))
    return out


class AgentCLIBackend:
    """Runs a local coding-agent CLI command template per batch ({prompt}, {workpack}, {response}, {workspace}).

    Requires the agent to write its JSON response explicitly to {response} (no stdout fallback).
    """

    name = "agent-cli"

    def __init__(self, runner_cfg: RunnerConfig) -> None:
        self.cfg = runner_cfg

    def translate_workpacks(
        self,
        *,
        workpack_dir: Path,
        workpack_ids: list[str],
    ) -> BackendRunSummary:
        cmd_tpl = self.cfg.agent_cli_cmd.strip()
        if not cmd_tpl:
            return BackendRunSummary(
                self.name,
                0,
                0,
                0,
                ["No runner.agent_cli_cmd configured. Set MIMI_AGENT_CLI_CMD or pass --agent-cmd."],
            )
        manifest_path = workpack_dir / "workpacks" / "MANIFEST.json"
        if not manifest_path.is_file():
            return BackendRunSummary(self.name, 0, 0, 0, ["MANIFEST.json not found"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_workpacks = manifest.get("workpacks", [])
        id_set = set(workpack_ids)
        targets = [w for w in manifest_workpacks if not id_set or w["workpack_id"] in id_set]
        responses_dir = workpack_dir / "responses"
        responses_dir.mkdir(parents=True, exist_ok=True)

        attempted = 0
        succeeded = 0
        skipped = 0
        errors: list[str] = []

        if id_set:
            found_ids = {str(w["workpack_id"]) for w in targets}
            for missing_id in sorted(id_set - found_ids):
                errors.append(f"{missing_id}: requested workpack_id not found in MANIFEST.json")

        for item in targets:
            wp_id = str(item["workpack_id"])
            resp_path = responses_dir / f"{wp_id}.json"
            if resp_path.is_file() and resp_path.stat().st_size > 0:
                skipped += 1
                continue
            attempted += 1
            prompt_path = workpack_dir / str(item["prompt_path"])
            wp_path = workpack_dir / str(item["json_path"])
            args = _split_agent_cmd_template(
                cmd_tpl,
                {
                    "prompt": str(prompt_path),
                    "workpack": str(wp_path),
                    "response": str(resp_path),
                    "workspace": str(workpack_dir),
                    "workpack_id": wp_id,
                    "binding_sha256": str(item.get("binding_sha256") or ""),
                },
            )
            try:
                proc = subprocess.run(
                    args,
                    cwd=str(workpack_dir),
                    capture_output=True,
                    text=True,
                    timeout=self.cfg.timeout_seconds,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"{wp_id}: agent exited {proc.returncode}: {proc.stderr.strip()[:200]}")
                    continue
                if resp_path.is_file() and resp_path.stat().st_size > 0:
                    succeeded += 1
                else:
                    errors.append(
                        f"{wp_id}: agent did not write response file {resp_path.name} "
                        f"(stdout fallback is disabled)"
                    )
            except Exception as exc:
                errors.append(f"{wp_id}: {exc}")

        return BackendRunSummary(
            backend=self.name,
            batches_attempted=attempted,
            batches_succeeded=succeeded,
            batches_skipped_existing=skipped,
            errors=errors,
        )
