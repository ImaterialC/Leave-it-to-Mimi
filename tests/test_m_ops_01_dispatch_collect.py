"""Phase 5 lean verification tests for M-OPS-01 multi-mode dispatch & collection."""

from __future__ import annotations

import io
import json
import sqlite3
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest

from mimi import cli
from mimi.config import SplitConfig, load_config
from mimi.db.store import SCHEMA_VERSION, WorkspaceStore
from mimi.extract.glossary_sync import load_and_sync_glossary
from mimi.ops import dashboard, github, manifest, protocol, zip_bundle
from mimi.ops.capacity import PRESETS, Capacity, assign, required_ceiling


def _init_v2_workspace(synthetic_env: tuple[Any, Path, Path], *, max_entries: int = 1) -> tuple[Any, Path]:
    cfg, derived_db, tl_root = synthetic_env
    cfg_file = cfg.workspace_db_path.parent / "mops_cfg.json"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        json.dumps(
            {
                "derived_db_path": str(derived_db),
                "priconne_tl_root": str(tl_root),
                "glossary_profile": "v2",
                "glossary_path": str(tl_root / "docs" / "glossary" / "glossary.json"),
                "workspace_db_path": str(cfg.workspace_db_path),
                "archive_dir": str(cfg.archive_dir),
                "workpack_dir": str(cfg.workpack_dir),
                "staging_dir": str(cfg.staging_dir),
                "reports_dir": str(cfg.reports_dir),
                "split": {
                    "max_entries_per_batch": max_entries,
                    "max_jp_chars_per_batch": 6000,
                    "max_terms_per_batch": 60,
                },
            }
        ),
        encoding="utf-8",
    )
    base = ["--json", "--config", str(cfg_file)]
    assert cli.main([*base, "extract"]) == 0
    assert cli.main([*base, "split", "--category", "Items"]) == 0
    return cfg, cfg_file


def test_defaults_schema_and_repo_owner_pins() -> None:
    cfg = load_config()
    raw_defaults = json.loads((cfg.project_root / "config" / "default_config.json").read_text(encoding="utf-8"))
    assert raw_defaults["glossary_profile"] == "v2"
    assert raw_defaults["ops"]["pilot_verified_modes"] == []
    assert SCHEMA_VERSION == "2"
    assert github.REPO == "ImaterialC/Mimi"
    assert "ImmaterialC" not in Path(github.__file__).read_text(encoding="utf-8")
    assert "ImmaterialC" not in Path(dashboard.__file__).read_text(encoding="utf-8")


def test_capacity_boundaries_and_oversized_pack() -> None:
    cap = Capacity(SplitConfig(10, 100, 60), entries=3, jp_chars=30, packs=2)
    packs = [
        {"workpack_id": "p1", "entry_ids": ["a", "b"], "jp_chars": 15},
        {"workpack_id": "p2", "entry_ids": ["c"], "jp_chars": 15},
        {"workpack_id": "p3", "entry_ids": ["d"], "jp_chars": 5},
    ]
    groups = assign(packs, cap)
    assert [[p["workpack_id"] for p in g] for g in groups] == [["p1", "p2"], ["p3"]]
    assert "precision" in PRESETS and "standard" in PRESETS and "bulk-zip" in PRESETS

    oversized = [{"workpack_id": "huge", "entry_ids": ["a", "b", "c", "d"], "jp_chars": 10}]
    with pytest.raises(ValueError, match="ceiling"):
        assign(oversized, cap)


def test_privacy_projection_strips_private_fields_and_sibling_english() -> None:
    doc = {
        "workpack_id": "wp1",
        "binding_sha256": "a" * 64,
        "category": "Story",
        "relevant_glossary": [
            {"jp": "回復", "en": "recover", "notes": "internal", "local_path": "C:/secret"}
        ],
        "speaker_profile": {
            "name": "Pecorine",
            "voice_file": "vo_1001.awb",
            "secret": "do-not-leak",
            "tone": "cheerful",
        },
        "entries": [
            {
                "entry_id": "e1",
                "jp": "HPを回復",
                "field_path": "line_1",
                "tags": [],
                "placeholders": [],
                "record_group_key": "grp1",
                "prior_en": "DRAFT SIBLING ENGLISH",
            },
            {
                "entry_id": "e2",
                "jp": "MPを回復",
                "field_path": "line_2",
                "tags": [],
                "placeholders": [],
                "record_group_key": "grp1",
                "prior_en": "ANOTHER DRAFT",
            },
        ],
    }
    linked = {
        "e1": [{"entry_id": "e1", "prior_status": "NEW"}],
        "e2": [{"entry_id": "e2", "prior_status": "NEW"}],
    }
    projected = manifest.project_packet(doc, linked, include_speaker=False)
    serialized = json.dumps(projected)
    assert "speaker_guidance" not in projected
    assert "voice_file" not in serialized
    assert "C:/secret" not in serialized
    assert "DRAFT SIBLING ENGLISH" not in serialized
    assert projected["entries"][0]["context_only"] == [{"field_path": "line_2", "jp": "MPを回復"}]


def test_binding_reconstruction_rejects_tampered_jp(synthetic_env) -> None:
    cfg, _ = _init_v2_workspace(synthetic_env, max_entries=1)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=cfg.priconne_tl_root)
        identity = manifest.current(cfg, glossary)
        # Tamper one JP row actually bound in the generated Items workpack
        target_id = store.conn.execute("SELECT entry_id FROM entries WHERE category = 'Items' LIMIT 1").fetchone()[0]
        store.conn.execute("UPDATE entries SET decoded_jp = 'TAMPERED_JP' WHERE entry_id = ?", (target_id,))
        store.conn.commit()
        with pytest.raises(ValueError):
            manifest.verify_generation(store.conn, cfg, glossary, identity)


def test_zip_archive_safety_rejects_traversal_symlink_and_rezipped_input() -> None:
    env = {"protocol": "mimi-return", "version": 1, "run_id": "r1", "worker_id": "w01", "assignment_id": "a1"}
    workers = {"w01": ({"return": env}, [{"workpack_id": "p1", "binding_sha256": "b" * 64, "entries": []}])}

    def make_zip(items: list[tuple[str, bytes, int]]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data, mode in items:
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                zf.writestr(info, data)
        return buf.getvalue()

    reg = stat.S_IFREG | 0o644
    sym = stat.S_IFLNK | 0o777

    # Missing RETURN.json (re-zipped input)
    with pytest.raises(ValueError, match="RETURN.json"):
        zip_bundle.inspect_archive(make_zip([("ASSIGNMENT.json", b"{}", reg)]), "r1", workers)

    # Path traversal
    with pytest.raises(ValueError, match="Unsafe"):
        zip_bundle.inspect_archive(
            make_zip([("RETURN.json", json.dumps(env).encode(), reg), ("../evil.json", b"{}", reg)]),
            "r1",
            workers,
        )

    # Symlink member
    with pytest.raises(ValueError, match="Unsafe ZIP member"):
        zip_bundle.inspect_archive(
            make_zip(
                [
                    ("RETURN.json", json.dumps(env).encode(), reg),
                    ("responses/p1.response.json", b"{}", sym),
                ]
            ),
            "r1",
            workers,
        )


def test_zip_round_trip_incremental_idempotent_review_and_guards(synthetic_env, capsys) -> None:
    cfg, cfg_file = _init_v2_workspace(synthetic_env, max_entries=1)
    base = ["--json", "--config", str(cfg_file)]
    capsys.readouterr()

    # Dispatch 2 ZIP workers
    assert cli.main([*base, "dispatch", "--mode", "zip", "--reuse", "--synthetic", "--packs-per-worker", "1"]) == 0
    d_res = json.loads(capsys.readouterr().out)
    run_id = d_res["dispatch_id"]
    run_dir = cfg.workpack_dir / "dispatch" / run_id
    inbox = cfg.workpack_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    zips = sorted((run_dir / "out").glob("*.zip"))
    assert len(zips) == 2

    # Active dispatch reserves workspace against legacy writes
    assert cli.main([*base, "split", "--category", "Items"]) == 5
    assert "OPS_BLOCKED" in capsys.readouterr().out

    # Build worker 1 clean return via bundled check_bundle.py
    w1_dir = cfg.workpack_dir.parent / "w1_extract"
    w1_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zips[0], "r") as zf:
        zf.extractall(w1_dir)
    assign = json.loads((w1_dir / "ASSIGNMENT.json").read_text(encoding="utf-8"))
    for spec in assign["packs"]:
        pkt = json.loads((w1_dir / spec["input_path"]).read_text(encoding="utf-8"))
        out_path = w1_dir / spec["output_path"]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "workpack_id": spec["workpack_id"],
                    "binding_sha256": spec["binding_sha256"],
                    "translations": [{"entry_id": e["entry_id"], "en": f"Clean EN {i}"} for i, e in enumerate(pkt["entries"])],
                }
            ),
            encoding="utf-8",
        )
    ret1 = inbox / "w01_return.zip"
    proc = subprocess.run(
        [sys.executable, str(w1_dir / "check_bundle.py"), "responses", "responses", "--out", str(ret1)],
        cwd=str(w1_dir),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr

    # Incremental collect #1 -> commits pack 1 as DRAFT (promote_clean=False), archives ZIP
    rc1 = cli.main([*base, "collect", "--dispatch-id", run_id])
    c1 = json.loads(capsys.readouterr().out)
    assert rc1 == 0 and c1["committed"] is True and len(c1["new_packs"]) == 1
    assert not ret1.exists()

    with sqlite3.connect(str(cfg.workspace_db_path)) as conn:
        statuses = dict(conn.execute("SELECT status, COUNT(*) FROM translations GROUP BY status").fetchall())
    assert statuses.get("REVIEWED", 0) == 0 and statuses.get("APPROVED", 0) == 0

    # Repeat collect #2 -> idempotent, zero duplicate writes
    rc2 = cli.main([*base, "collect", "--dispatch-id", run_id])
    c2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and c2["committed"] is False and len(c2["new_packs"]) == 0

    # Review & scoped approve one exact ID
    assert cli.main([*base, "dispatch", "--review"]) == 0
    rev = json.loads(capsys.readouterr().out)
    one_id = rev["translations"][0]["entry_id"]
    assert cli.main([*base, "approve", "--entry-id", one_id, "--include-draft"]) == 0
    capsys.readouterr()

    assert cli.main([*base, "dispatch", "--status"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["approved"] == 1

    # Synthetic workspace blocks legacy staging
    assert cli.main([*base, "export", "--stage"]) == 5
    assert "OPS_BLOCKED" in capsys.readouterr().out

    # Dashboard HTML security: CSP, escaping, in-memory token only
    dash = (cfg.workpack_dir / "worker_dashboard.html").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in dash
    assert "default-src 'none'" in dash
    assert "localStorage" not in dash and "sessionStorage" not in dash


def test_agent_protocol_idempotent_save_hold_reopen_and_independent_collect(synthetic_env, capsys) -> None:
    cfg, cfg_file = _init_v2_workspace(synthetic_env, max_entries=1)
    base = ["--json", "--config", str(cfg_file)]
    capsys.readouterr()

    assert cli.main([*base, "dispatch", "--mode", "agent", "--reuse", "--synthetic"]) == 0
    run_id = json.loads(capsys.readouterr().out)["dispatch_id"]
    job_dir = cfg.workpack_dir / "dispatch" / run_id / "jobs" / "w01"
    worker = str(job_dir / "worker.py")

    def w_next() -> dict[str, Any]:
        p = subprocess.run([sys.executable, worker, "next"], cwd=str(job_dir), capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)

    def w_save(payload: dict[str, Any]) -> tuple[int, str]:
        p = subprocess.run(
            [sys.executable, worker, "save"],
            cwd=str(job_dir),
            input=json.dumps(payload),
            capture_output=True,
            text=True,
        )
        return p.returncode, (p.stdout if p.returncode == 0 else p.stderr)

    # Wrong ID rejected
    rc_bad, _ = w_save({"entry_id": "0" * 64, "en": "Wrong"})
    assert rc_bad != 0

    # Hold first entry, repeat identically (idempotent)
    first_id = w_next()["current"]["entry_id"]
    rc_h, out_h = w_save({"entry_id": first_id, "hold": "Unclear subject"})
    assert rc_h == 0 and json.loads(out_h)["held"] is True
    rc_h2, out_h2 = w_save({"entry_id": first_id, "hold": "Unclear subject"})
    assert rc_h2 == 0 and json.loads(out_h2)["already_saved"] is True

    # Reject conflicting rewrite of held entry
    rc_conf, _ = w_save({"entry_id": first_id, "en": "Conflicting"})
    assert rc_conf != 0

    # Finish remaining entries -> pass ends in "Needs clarification"
    n = 0
    while (cur := w_next())["status"] == "Pending":
        n += 1
        rc_s, _ = w_save({"entry_id": cur["current"]["entry_id"], "en": f"Agent EN {n}"})
        assert rc_s == 0
    assert cur["status"] == "Needs clarification" and cur["held"] == 1

    # Collect pack 2 independently while pack 1 stays held (rc=5 signals held/pending work)
    rc_c1 = cli.main([*base, "collect", "--dispatch-id", run_id])
    c1 = json.loads(capsys.readouterr().out)
    assert rc_c1 == 5 and c1["committed"] is True and len(c1["new_packs"]) == 1 and len(c1["pending"]) == 1

    # Reopen hold, answer, and collect final pack
    assert cli.main([*base, "dispatch", "--reopen-hold", first_id]) == 0
    capsys.readouterr()
    assert w_next()["current"]["entry_id"] == first_id
    rc_fin, _ = w_save({"entry_id": first_id, "en": "Resolved"})
    assert rc_fin == 0
    assert w_next()["status"] == "Ready for collection"

    rc_c2 = cli.main([*base, "collect", "--dispatch-id", run_id])
    c2 = json.loads(capsys.readouterr().out)
    assert rc_c2 == 0 and c2["committed"] is True and len(c2["new_packs"]) == 1 and not c2["pending"]


def test_github_board_enrollment_fail_closed_and_pr_provenance(monkeypatch) -> None:
    monkeypatch.setattr(github, "credential", lambda _name: "ghp_mock_token")
    board = github.Board("Mimi.PrivateWorkerBoard")

    # Public repo fails closed
    monkeypatch.setattr(
        board,
        "request",
        lambda endpoint="", **_kw: {
            "id": 123,
            "full_name": "ImaterialC/Mimi",
            "private": False,
            "visibility": "public",
            "archived": False,
            "default_branch": "main",
        },
    )
    with pytest.raises(github.BoardError, match="private repository"):
        board.identity()

    # Wrong repo_id fails closed
    monkeypatch.setattr(
        board,
        "request",
        lambda endpoint="", **_kw: {
            "id": 999,
            "full_name": "ImaterialC/Mimi",
            "private": True,
            "visibility": "private",
            "archived": False,
            "default_branch": "main",
        },
    )
    with pytest.raises(github.BoardError, match="enrolled private repository"):
        board.identity(pinned={"repo_id": 123})

    # Redirect handler refuses HTTP redirects
    assert github.NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example") is None

    # Fresh Board instance to test real request() allowlist and HTTP error handling
    real_board = github.Board("Mimi.PrivateWorkerBoard")
    with pytest.raises(github.BoardError, match="allowlist"):
        real_board.request("/issues/1/comments")

    # HTTP error maps to BoardError without leaking token
    def raise_http(*_a, **_kw):
        raise HTTPError("https://api.github.com/repos/ImaterialC/Mimi", 403, "Forbidden", {}, None)

    monkeypatch.setattr(real_board._http, "open", raise_http)
    with pytest.raises(github.BoardError) as exc:
        real_board.request()
    assert exc.value.status == 403 and "ghp_mock_token" not in str(exc.value)


def test_real_variant_workpack_ids_and_identifier_safety() -> None:
    real_like_ids = [
        "character_Akari(Angel)_113701_p01_g0003_a1b2c3d4e5f6",
        "character_Pecorine(Princess)_105801_p01_g0003_0123456789ab",
        "character_Hatsune&Shiori_180701_p01_g0003_950e2da2d5b9",
        "character_Maho(Dream_Park)_131001_p01_g0003_1b2ed35d5047",
    ]
    for wid in real_like_ids:
        assert protocol.identifier(wid, label="workpack_id") == wid
        pack = {"workpack_id": wid}
        assert protocol.packet_name(pack) == f"packs/{wid}.workpack.json"
        assert protocol.response_name(pack) == f"responses/{wid}.response.json"

    # ZIP archive accepts real variant IDs in responses/<workpack_id>.response.json
    env = {"protocol": "mimi-return", "version": 1, "run_id": "r1", "worker_id": "w01", "assignment_id": "a1"}
    vid = real_like_ids[0]
    eid = "a" * 64
    bsha = "b" * 64
    packet = {"workpack_id": vid, "binding_sha256": bsha, "entries": [{"entry_id": eid, "jp": "回復", "placeholders": [], "tags": []}]}
    resp = {"workpack_id": vid, "binding_sha256": bsha, "translations": [{"entry_id": eid, "en": "Heal"}]}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in (
            ("RETURN.json", json.dumps(env).encode()),
            (f"responses/{vid}.response.json", json.dumps(resp).encode()),
        ):
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
    _, candidates = zip_bundle.inspect_archive(buf.getvalue(), "r1", {"w01": ({"return": env}, [packet])})
    assert vid in candidates

    # Invalid/unsafe identifiers still fail closed with diagnostic label and value
    for bad in ("../evil", "a/b", r"a\b", "a..b", ".hidden", "trail.", " lead", "trail ", "CON", "NUL.txt", "a:b", "a\x00b", "a*b", ""):
        with pytest.raises(ValueError, match="Invalid protocol workpack_id"):
            protocol.identifier(bad, label="workpack_id")

    # Path traversal and Windows device names remain rejected in ZIP return inspection
    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        for name, data in (
            ("RETURN.json", json.dumps(env).encode()),
            ("responses/CON.response.json", json.dumps(resp).encode()),
        ):
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
    with pytest.raises(ValueError, match="Invalid protocol workpack_id"):
        zip_bundle.inspect_archive(bad_buf.getvalue(), "r1", {"w01": ({"return": env}, [packet])})


def test_scoped_reuse_pack_scoped_close_and_allow_unverified(synthetic_env, capsys) -> None:
    cfg, cfg_file = _init_v2_workspace(synthetic_env, max_entries=1)
    base = ["--json", "--config", str(cfg_file)]
    capsys.readouterr()

    # required_ceiling helper
    assert required_ceiling([]) == (0, 0)
    assert required_ceiling(
        [{"entry_ids": ["a", "b"], "jp_chars": 10}, {"entry_ids": ["c"], "jp_chars": 25}]
    ) == (2, 25)

    # Unverified mode without --allow-unverified or --synthetic is blocked
    assert cli.main([*base, "dispatch", "--mode", "agent", "--reuse", "--category", "Items", "--limit", "1"]) == 5
    assert "OPS_BLOCKED" in capsys.readouterr().out

    # Scoped --reuse with --allow-unverified selects only 1 pack and does NOT poison synthetic_workspace
    assert cli.main(
        [*base, "dispatch", "--mode", "agent", "--reuse", "--allow-unverified", "--category", "Items", "--limit", "1"]
    ) == 0
    d1 = json.loads(capsys.readouterr().out)
    assert d1["packs"] == 1
    run1_id = d1["dispatch_id"]
    ptr1 = manifest.get_pointer(cfg)
    assert ptr1.get("synthetic_workspace") is False

    # Close run1 with pending work -> only that 1 pack is abandoned; the other open pack stays reusable
    assert cli.main([*base, "dispatch", "--close", run1_id, "--yes"]) == 0
    closed = json.loads(capsys.readouterr().out)
    assert closed["status"] == "CLOSED" and len(closed["unreceived"]) == 1
    abandoned_id = closed["unreceived"][0]

    assert cli.main(
        [*base, "dispatch", "--mode", "agent", "--reuse", "--allow-unverified", "--category", "Items", "--limit", "1"]
    ) == 0
    d2 = json.loads(capsys.readouterr().out)
    assert d2["packs"] == 1 and d2["skipped"].get("ABANDONED") == 1
    _, run2, _, _ = manifest.load_run(cfg, d2["dispatch_id"])
    picked_id = run2["workers"][0]["packs"][0]["workpack_id"]
    assert picked_id != abandoned_id


