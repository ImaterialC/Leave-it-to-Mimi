"""Pluggable translation backends: stdlib OpenAI/Gemini HTTP API, Agent CLI, and Prepare-only."""

from __future__ import annotations

import concurrent.futures
import json
import os
import shlex
import subprocess
import time
import urllib.error
import urllib.request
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


class OpenAICompatBackend:
    """Pure Python 3.12 stdlib OpenAI-compatible HTTP client (Gemini, OpenAI, OpenRouter, Ollama, LM Studio)."""

    name = "api"

    def __init__(self, runner_cfg: RunnerConfig) -> None:
        self.cfg = runner_cfg

    def _call_chat_completion(self, prompt_text: str) -> str:
        api_key = os.environ.get(self.cfg.api_key_env, "")
        url = self.cfg.api_base.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.cfg.model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an expert Japanese-to-English Fan-TL localizer for Princess Connect! Re:Dive. "
                        "Follow every glossary, honorific, and token-preservation rule strictly. "
                        "Return ONLY valid JSON matching the requested output schema."
                    ),
                },
                {"role": "user", "content": prompt_text},
            ],
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        last_err: Exception | None = None
        for attempt in range(1, self.cfg.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.cfg.timeout_seconds) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8"))
                return str(resp_data["choices"][0]["message"]["content"])
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.cfg.max_retries:
                    time.sleep(min(2**attempt, 16))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, KeyError, IndexError) as exc:
                last_err = exc
                if attempt < self.cfg.max_retries:
                    time.sleep(min(2**attempt, 16))
                    continue
                raise
        raise RuntimeError(f"API call failed after retries: {last_err}")

    def translate_workpacks(
        self,
        *,
        workpack_dir: Path,
        workpack_ids: list[str],
    ) -> BackendRunSummary:
        manifest_path = workpack_dir / "workpacks" / "MANIFEST.json"
        if not manifest_path.is_file():
            return BackendRunSummary(self.name, 0, 0, 0, ["MANIFEST.json not found"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        id_set = set(workpack_ids)
        targets = [w for w in manifest.get("workpacks", []) if not id_set or w["workpack_id"] in id_set]

        responses_dir = workpack_dir / "responses"
        responses_dir.mkdir(parents=True, exist_ok=True)

        skipped = 0
        to_run: list[dict[str, Any]] = []
        for item in targets:
            resp_path = responses_dir / f"{item['workpack_id']}.json"
            if resp_path.is_file() and resp_path.stat().st_size > 0:
                skipped += 1
            else:
                to_run.append(item)

        succeeded = 0
        errors: list[str] = []

        def _worker(item: dict[str, Any]) -> tuple[str, str | None]:
            wp_id = str(item["workpack_id"])
            prompt_file = workpack_dir / str(item["prompt_path"])
            try:
                content = self._call_chat_completion(prompt_file.read_text(encoding="utf-8"))
                out_file = responses_dir / f"{wp_id}.json"
                out_file.write_text(content, encoding="utf-8")
                return wp_id, None
            except Exception as exc:
                return wp_id, f"{wp_id}: {exc}"

        workers = max(1, min(self.cfg.concurrency, len(to_run) or 1))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for _wp_id, err in pool.map(_worker, to_run):
                if err:
                    errors.append(err)
                else:
                    succeeded += 1

        return BackendRunSummary(
            backend=self.name,
            batches_attempted=len(to_run),
            batches_succeeded=succeeded,
            batches_skipped_existing=skipped,
            errors=errors,
        )


class AgentCLIBackend:
    """Runs a local coding-agent CLI command template per batch ({prompt}, {workpack}, {response}, {workspace})."""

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
        id_set = set(workpack_ids)
        targets = [w for w in manifest.get("workpacks", []) if not id_set or w["workpack_id"] in id_set]
        responses_dir = workpack_dir / "responses"
        responses_dir.mkdir(parents=True, exist_ok=True)

        attempted = 0
        succeeded = 0
        skipped = 0
        errors: list[str] = []

        for item in targets:
            wp_id = str(item["workpack_id"])
            resp_path = responses_dir / f"{wp_id}.json"
            if resp_path.is_file() and resp_path.stat().st_size > 0:
                skipped += 1
                continue
            attempted += 1
            prompt_path = workpack_dir / str(item["prompt_path"])
            wp_path = workpack_dir / str(item["json_path"])
            formatted = cmd_tpl.format(
                prompt=str(prompt_path),
                workpack=str(wp_path),
                response=str(resp_path),
                workspace=str(workpack_dir),
                workpack_id=wp_id,
            )
            args = shlex.split(formatted, posix=(os.name != "nt"))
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
                if not resp_path.is_file() and proc.stdout.strip():
                    resp_path.write_text(proc.stdout, encoding="utf-8")
                if resp_path.is_file() and resp_path.stat().st_size > 0:
                    succeeded += 1
                else:
                    errors.append(f"{wp_id}: agent produced no response file")
            except Exception as exc:
                errors.append(f"{wp_id}: {exc}")

        return BackendRunSummary(
            backend=self.name,
            batches_attempted=attempted,
            batches_succeeded=succeeded,
            batches_skipped_existing=skipped,
            errors=errors,
        )
