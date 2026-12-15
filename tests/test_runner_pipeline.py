"""Tests for end-to-end runner pipeline (mock OpenAI API + repair retry, Web AI prepare/finish, agent CLI)."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mimi.db.store import WorkspaceStore
from mimi.runner.pipeline import run_finish_pipeline, run_full_pipeline


def _start_mock_openai_server() -> tuple[ThreadingHTTPServer, list[str]]:
    seen_models: list[str] = []
    attempt_counter = {"count": 0}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen_models.append(body.get("model", ""))
            prompt = body["messages"][-1]["content"]

            # Parse workpack_id & entries from prompt JSON block
            wp_id = "unknown"
            for line in prompt.splitlines():
                if line.startswith("# Translation Workpack:"):
                    wp_id = line.split("`")[1]
                    break
            json_marker = "## Entries to Translate\n```json\n"
            start = prompt.index(json_marker) + len(json_marker)
            end = prompt.index("\n```", start)
            entries = json.loads(prompt[start:end])

            attempt_counter["count"] += 1
            translations = []
            for idx, e in enumerate(entries):
                # On the very first API call's first entry, inject a deliberate JP leak to exercise repair retry!
                if attempt_counter["count"] == 1 and idx == 0 and not e.get("fix_errors"):
                    translations.append({"entry_id": e["entry_id"], "en": "Broken \u3042 leak"})
                else:
                    phs = "".join(e.get("placeholders", []))
                    translations.append(
                        {"entry_id": e["entry_id"], "en": f"Mock EN {idx} {phs}".strip()}
                    )

            resp = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"workpack_id": wp_id, "translations": translations},
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, seen_models


def test_full_api_pipeline_with_repair_and_export(synthetic_env, monkeypatch) -> None:
    cfg, _, _ = synthetic_env
    server, seen_models = _start_mock_openai_server()
    try:
        port = server.server_address[1]
        cfg.runner.api_base = f"http://127.0.0.1:{port}/v1"
        cfg.runner.model = "mock-gemini"
        cfg.runner.concurrency = 2
        cfg.runner.max_repair_rounds = 1
        monkeypatch.setenv("MIMI_API_KEY", "test-key")

        with WorkspaceStore(cfg.workspace_db_path) as store:
            res = run_full_pipeline(
                cfg=cfg,
                store=store,
                backend_name="api",
                categories=["Items"],
                apply_to_tl=True,
                archive_duplicates_mode="yes",
            )
        assert seen_models and all(m == "mock-gemini" for m in seen_models)
        assert "repair_rounds" in res
        assert res["repair_rounds"][0]["import"]["entries_flagged"] == 0
        assert res["export"]["applied"] is True
        assert (cfg.tl_text_dir / "Items" / "Items.txt").is_file()
        assert Path(res["audit"]["md_report"]).is_file()
    finally:
        server.shutdown()
        server.server_close()


def test_prepare_and_finish_web_ai_and_agent_cli(synthetic_env, tmp_path: Path) -> None:
    cfg, _, _ = synthetic_env

    # 1. Web AI prepare -> manually fill response -> finish
    with WorkspaceStore(cfg.workspace_db_path) as store:
        prep = run_full_pipeline(
            cfg=cfg,
            store=store,
            backend_name="prepare",
            categories=["Items"],
        )
        assert prep["split"]["workpacks_created"] == 1
        wp_id = prep["split"]["workpack_ids"][0]
        wp_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp_id}.workpack.json").read_text(encoding="utf-8")
        )
        resp_file = cfg.workpack_dir / "responses" / f"{wp_id}.json"
        resp_file.write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"WebAI Item {i}"}
                        for i, e in enumerate(wp_json["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        fin = run_finish_pipeline(
            cfg=cfg,
            store=store,
            categories=["Items"],
            apply_to_tl=False,
        )
        assert fin["import"]["entries_passed"] == len(wp_json["entries"])
        assert (cfg.staging_dir / "Items" / "Items.txt").is_file()

    # 2. AgentCLIBackend smoke test via a tiny helper script
    helper = tmp_path / "fake_agent.py"
    helper.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "wp = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
        "out = {'workpack_id': wp['workpack_id'], 'translations': ["
        "{'entry_id': e['entry_id'], 'en': 'Agent ' + str(i)} for i, e in enumerate(wp['entries'])]}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out), encoding='utf-8')\n",
        encoding="utf-8",
    )
    cfg.runner.agent_cli_cmd = f'"{sys.executable}" "{helper}" "{{workpack}}" "{{response}}"'
    with WorkspaceStore(cfg.workspace_db_path) as store:
        res_agent = run_full_pipeline(
            cfg=cfg,
            store=store,
            backend_name="agent-cli",
            categories=["Tips"],
            apply_to_tl=False,
        )
        assert res_agent["backend"] == "agent-cli"
