"""Tests for the $0-budget prepare and local agent CLI pipeline."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from mimi.db.store import WorkspaceStore
from mimi.runner.backends import AgentCLIBackend, _split_agent_cmd_template
from mimi.runner.pipeline import run_finish_pipeline, run_full_pipeline


def test_prepare_and_finish_web_ai(synthetic_env) -> None:
    cfg, _, _ = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        prep = run_full_pipeline(
            cfg=cfg, store=store, backend_name="prepare", categories=["Items"]
        )
        assert prep["split"]["workpacks_created"] == 1
        wp_id = prep["split"]["workpack_ids"][0]
        wp_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp_id}.workpack.json")
            .read_text(encoding="utf-8")
        )
        response = cfg.workpack_dir / "responses" / f"{wp_id}.json"
        response.write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "binding_sha256": wp_json["binding_sha256"],
                    "translations": [
                        {"entry_id": entry["entry_id"], "en": f"WebAI Item {i}"}
                        for i, entry in enumerate(wp_json["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        finished = run_finish_pipeline(
            cfg=cfg, store=store, categories=["Items"], apply_to_tl=False
        )
        assert finished["import"]["entries_passed"] == len(wp_json["entries"])
        assert (cfg.staging_dir / "0_MasterDB" / "Items.txt").is_file()


def test_agent_cli_requires_response_file_and_handles_windows_paths(tmp_path: Path) -> None:
    argv = _split_agent_cmd_template(
        'agent --workpack "{workpack}" --response "{response}"',
        {"workpack": r"C:\work space\pack.json", "response": r"C:\work space\out.json"},
    )
    assert [argv[2], argv[4]] == [r"C:\work space\pack.json", r"C:\work space\out.json"]

    workspace = tmp_path / "workspace with spaces"
    (workspace / "workpacks" / "Items").mkdir(parents=True)
    workpack = workspace / "workpacks" / "Items" / "w1.workpack.json"
    prompt = workspace / "workpacks" / "Items" / "w1.prompt.md"
    workpack.write_text("{}", encoding="utf-8")
    prompt.write_text("prompt", encoding="utf-8")
    (workspace / "workpacks" / "MANIFEST.json").write_text(
        json.dumps(
            {"workpacks": [{"workpack_id": "w1", "json_path": "workpacks/Items/w1.workpack.json", "prompt_path": "workpacks/Items/w1.prompt.md"}]}
        ),
        encoding="utf-8",
    )
    # Successful JSON on stdout is deliberately insufficient; a response file is mandatory.
    stdout_script = workspace / "stdout_agent.py"
    stdout_script.write_text("print('{}')\n", encoding="utf-8")
    cfg = type(
        "Runner",
        (),
        {"agent_cli_cmd": f'"{sys.executable}" "{stdout_script}"', "timeout_seconds": 5},
    )()
    summary = AgentCLIBackend(cfg).translate_workpacks(workpack_dir=workspace, workpack_ids=["w1"])
    assert summary.batches_attempted == 1
    assert summary.batches_succeeded == 0
    assert any("stdout fallback is disabled" in error for error in summary.errors)
