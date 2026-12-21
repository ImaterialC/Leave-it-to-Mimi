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
from mimi.ops import agent_job, dashboard, github, manifest, protocol, wizard, zip_bundle
from mimi.ops.capacity import PRESETS, Capacity, agent_capacity, assign, required_ceiling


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


def test_comment_voice_requires_canonical_owner_for_both_unit_ids() -> None:
    owner = {"id": "1108", "category": "character", "status": "active",
             "db_ref": {"base_unit_id": 101001, "unit_ids": [101002, 101003]},
             "voice_id": "voice_maho"}
    snapshot = type("Snapshot", (), {
        "data": {"character_voices": [{"voice_id": "voice_maho", "entity_id": "1108",
                 "exclude_unit_ids": [101003]}]},
        "entries_by_id": {"1108": owner},
    })()
    owners, voices = manifest._comment_voices(snapshot)
    assert set(voices) == {101001, 101002}
    assert 101003 not in voices

    voice = {"exclude_unit_ids": []}
    entry = {"id": "1108"}
    def row(raw: int, primary: int = 101001) -> dict[str, Any]:
        return {
            "source_table": "unit_comments", "field_path": "description",
            "owner_scope": "SINGLE_UNIT", "primary_unit_id": primary,
            "context_json": json.dumps({"unit_id": raw}),
        }
    assert manifest._matches_comment(row(101002), 101001, owners, entry, voice)
    assert not manifest._matches_comment(row(999999), 101001, owners, entry, voice)
    assert not manifest._matches_comment(row(101001, 999999), 101001, owners, entry, voice)
    assert not manifest._matches_comment(row(101003), 101001, owners, entry,
                                         {"exclude_unit_ids": [101003]})

    conflict = {"id": "other", "category": "character", "status": "active",
                "db_ref": {"base_unit_id": 101002}, "voice_id": "other_voice"}
    snapshot.entries_by_id["other"] = conflict
    owners, voices = manifest._comment_voices(snapshot)
    assert owners[101002] is None
    assert 101002 not in voices


def test_binding_reconstruction_rejects_tampered_jp(synthetic_env) -> None:
    cfg, _ = _init_v2_workspace(synthetic_env, max_entries=1)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=cfg.priconne_tl_root)
        identity = manifest.current(cfg, glossary)
        # Tamper one JP row actually bound in the generated Items workpack
        with sqlite3.connect(str(cfg.workspace_db_path)) as conn:
            target_id = conn.execute("SELECT entry_id FROM entries WHERE category = 'Items' LIMIT 1").fetchone()[0]
            conn.execute("UPDATE entries SET decoded_jp = 'TAMPERED_JP' WHERE entry_id = ?", (target_id,))
            conn.commit()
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


def test_agent_pack_save_retry_reopen_and_collect(synthetic_env, capsys) -> None:
    _, cfg_file = _init_v2_workspace(synthetic_env, max_entries=2)
    base = ["--json", "--config", str(cfg_file)]
    capsys.readouterr()
    assert cli.main([*base, "dispatch", "--mode", "agent", "--reuse", "--synthetic"]) == 0
    dispatch = json.loads(capsys.readouterr().out)
    run_id = dispatch["dispatch_id"]
    folder = Path(dispatch["job_dir"])

    def worker(command, payload=None, *, rc=0):
        proc = subprocess.run(
            [sys.executable, str(folder / "worker.py"), command],
            input=protocol.encode(payload) if payload is not None else None,
            capture_output=True,
        )
        assert proc.returncode == rc, proc.stderr
        return json.loads(proc.stdout) if rc == 0 else None

    pack = worker("next-pack")
    first, second = pack["entries"]
    assert pack["status"] == "Pending" and first == worker("next")["current"]
    answer = {"entry_id": first["entry_id"], "en": "Potion"}
    hold = {"entry_id": second["entry_id"], "hold": "Unclear effect"}
    worker("save-pack", [answer, answer], rc=5)
    worker("save-pack", [answer, {"entry_id": second["entry_id"], "en": "Extra {0}"}], rc=5)
    assert worker("next-pack") == pack

    assert worker("save-pack", [answer, hold]) == {"confirmed": 2, "held": 1, "already_saved": 0}
    other = worker("next-pack")
    assert other["workpack_id"] != pack["workpack_id"]
    assert worker("save-pack", [answer, hold])["already_saved"] == 2
    worker("save-pack", [answer, dict(hold, hold="Changed")], rc=5)
    answers = [{"entry_id": e["entry_id"], "en": f"Item {i}"} for i, e in enumerate(other["entries"])]
    worker("save-pack", [answer, *answers], rc=5)
    worker("save", answers[0])
    assert worker("next-pack")["entries"] == other["entries"][1:]
    assert worker("save-pack", answers)["already_saved"] == 1
    assert worker("next-pack")["status"] == "Needs clarification"

    assert cli.main([*base, "collect", "--dispatch-id", run_id]) == 5
    assert json.loads(capsys.readouterr().out)["new_packs"] == [other["workpack_id"]]
    assert cli.main([*base, "dispatch", "--reopen-hold", second["entry_id"]]) == 0
    capsys.readouterr()
    assert worker("next-pack")["entries"] == [second]
    worker("save-pack", [{"entry_id": second["entry_id"], "en": "Restores health"}])
    assert worker("next-pack")["status"] == "Ready for collection"
    assert cli.main([*base, "collect", "--dispatch-id", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["new_packs"] == [pack["workpack_id"]]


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

    # Close untouched run1 (0 receipts, 0 checkpoints) -> packs remain OPEN and reusable
    assert cli.main([*base, "dispatch", "--close", run1_id, "--yes"]) == 0
    closed_untouched = json.loads(capsys.readouterr().out)
    assert closed_untouched["status"] == "CLOSED" and closed_untouched["untouched"] is True
    assert closed_untouched["abandoned"] == [] and len(closed_untouched["unreceived"]) == 1
    first_pack_id = closed_untouched["unreceived"][0]

    # Re-dispatching reuses the same open pack with 0 abandoned
    assert cli.main(
        [*base, "dispatch", "--mode", "agent", "--reuse", "--allow-unverified", "--category", "Items", "--limit", "1"]
    ) == 0
    d1_retry = json.loads(capsys.readouterr().out)
    assert d1_retry["packs"] == 1 and d1_retry["skipped"].get("ABANDONED", 0) == 0
    run1_retry_id = d1_retry["dispatch_id"]
    job_dir = Path(d1_retry["job_dir"])
    assert (job_dir / "PROMPT.txt").is_file()

    # Save 1 hold checkpoint so partial work exists, then close -> only that pack is abandoned
    next_proc = subprocess.run(
        [sys.executable, str(job_dir / "worker.py"), "next"],
        cwd=str(job_dir),
        capture_output=True,
        text=True,
    )
    assert next_proc.returncode == 0, next_proc.stderr
    held_eid = json.loads(next_proc.stdout)["current"]["entry_id"]
    save_proc = subprocess.run(
        [sys.executable, str(job_dir / "worker.py"), "save"],
        cwd=str(job_dir),
        input=json.dumps({"entry_id": held_eid, "hold": "Needs owner check"}),
        capture_output=True,
        text=True,
    )
    assert save_proc.returncode == 0, save_proc.stderr

    assert cli.main([*base, "dispatch", "--close", run1_retry_id, "--yes"]) == 0
    closed_partial = json.loads(capsys.readouterr().out)
    assert closed_partial["status"] == "CLOSED" and closed_partial["untouched"] is False
    assert closed_partial["abandoned"] == [first_pack_id]

    assert cli.main(
        [*base, "dispatch", "--mode", "agent", "--reuse", "--allow-unverified", "--category", "Items", "--limit", "1"]
    ) == 0
    d2 = json.loads(capsys.readouterr().out)
    assert d2["packs"] == 1 and d2["skipped"].get("ABANDONED") == 1
    _, run2, _, _ = manifest.load_run(cfg, d2["dispatch_id"])
    picked_id = run2["workers"][0]["packs"][0]["workpack_id"]
    assert picked_id != first_pack_id


def test_agent_single_folder_many_packs_no_browser_and_explicit_split(
    synthetic_env, capsys, monkeypatch
) -> None:
    # 1,500 packs exceeding every Web AI preset stay in 1 worker by default, and split only when overridden
    many_packs = [
        {"workpack_id": f"p{i:04d}", "entry_ids": [f"e{i}_{j}" for j in range(20)], "jp_chars": 400}
        for i in range(1500)
    ]
    single_cap = agent_capacity(PRESETS["precision"], many_packs)
    single_groups = assign(many_packs, single_cap)
    assert len(single_groups) == 1 and len(single_groups[0]) == 1500

    split_cap = agent_capacity(PRESETS["precision"], many_packs, packs_limit=500)
    split_groups = assign(many_packs, split_cap)
    assert [len(g) for g in split_groups] == [500, 500, 500]

    # End-to-end workspace with >4 open packs (exceeds precision packs=4 limit)
    cfg, derived_db, tl_root = synthetic_env
    cfg_file = cfg.workspace_db_path.parent / "mops_agent_ux.json"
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
                "split": {"max_entries_per_batch": 1, "max_jp_chars_per_batch": 6000, "max_terms_per_batch": 60},
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["--json", "--config", str(cfg_file), "extract"]) == 0
    assert cli.main(["--json", "--config", str(cfg_file), "split"]) == 0
    capsys.readouterr()

    # Interactive D -> 3 (Agent): default Enter selects DEFAULT_LIMITS["agent"] (2), no browser
    browser_calls: list[str] = []
    clipboard_calls: list[str] = []
    monkeypatch.setattr(wizard.webbrowser, "open", lambda url: browser_calls.append(url) or True)
    monkeypatch.setattr(agent_job, "copy_to_clipboard", lambda text: clipboard_calls.append(text) or True)
    answers = iter(["3", "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    rc = cli.main(["--config", str(cfg_file), "dispatch", "--interactive"])
    out = capsys.readouterr().out
    assert rc == 0
    assert not browser_calls
    assert len(clipboard_calls) == 1

    directory, run, _, _ = manifest.load_run(cfg)
    assert run["mode"] == "agent"
    assert len(run["workers"]) == 1
    assert len(run["workers"][0]["packs"]) == wizard.DEFAULT_LIMITS["agent"]
    assert cli.main(["--json", "--config", str(cfg_file), "dispatch", "--close", run["run_id"], "--yes"]) == 0
    capsys.readouterr()

    # Interactive D -> 3 (Agent) with explicit 'all': single folder holds all packs (> precision limit)
    clipboard_calls.clear()
    answers_all = iter(["3", "", "all", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers_all))
    rc_all = cli.main(["--config", str(cfg_file), "dispatch", "--interactive"])
    out = capsys.readouterr().out
    assert rc_all == 0
    assert not browser_calls
    assert len(clipboard_calls) == 1

    directory, run, _, _ = manifest.load_run(cfg)
    assert run["mode"] == "agent"
    assert len(run["workers"]) == 1
    assert len(run["workers"][0]["packs"]) > PRESETS["precision"].packs
    job_dir = directory / "jobs" / "w01"
    prompt_file = job_dir / "PROMPT.txt"
    expected_prompt = agent_job.prompt(run["run_id"], "w01", job_dir=job_dir)
    assert prompt_file.read_text(encoding="utf-8") == expected_prompt
    assert str(job_dir / "README_WORKER.md") in expected_prompt
    assert "py -3.12 worker.py batch" in expected_prompt
    assert "py -3.12 worker.py step _out.json" in expected_prompt
    assert "binding_sha256" not in (job_dir / "README_WORKER.md").read_text(encoding="utf-8")
    assert "Do NOT write Python/shell scripts, helper files, or code." in expected_prompt
    assert "glossary tokens, or dummy text." in expected_prompt
    assert "require confirmation before advancing" not in expected_prompt.lower()
    assert "NEVER pause to ask the user for confirmation" in expected_prompt
    assert "NEVER print per-entry JP/EN previews" in expected_prompt
    assert "Confirmation means ONLY exit 0 with `confirmed` == `N`" in expected_prompt
    assert f"--dispatch-id {run['run_id']}" in expected_prompt
    assert clipboard_calls[0] == expected_prompt
    assert str(job_dir) in out and "=== Agent Job Ready ===" in out

    # Close untouched -> all packs remain reusable; explicit --packs-per-worker splits on demand
    assert cli.main(["--json", "--config", str(cfg_file), "dispatch", "--close", run["run_id"], "--yes"]) == 0
    closed = json.loads(capsys.readouterr().out)
    assert closed["untouched"] is True and closed["abandoned"] == []

    assert cli.main(
        [
            "--json",
            "--config",
            str(cfg_file),
            "dispatch",
            "--mode",
            "agent",
            "--reuse",
            "--allow-unverified",
            "--packs-per-worker",
            "2",
        ]
    ) == 0
    split_res = json.loads(capsys.readouterr().out)
    assert split_res["workers"] > 1 and not browser_calls


def test_interactive_dispatch_idle_menu_and_active_upfront_handling(
    synthetic_env, capsys, monkeypatch
) -> None:
    cfg, cfg_file = _init_v2_workspace(synthetic_env, max_entries=1)
    monkeypatch.setattr(wizard.webbrowser, "open", lambda _url: True)
    monkeypatch.setattr(agent_job, "copy_to_clipboard", lambda _text: True)
    capsys.readouterr()

    # 1. Idle D menu shows only 1/2/3/B/Q (no P/V/R/H/X clutter)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "q")
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 0
    idle_out = capsys.readouterr().out
    assert "1. GitHub MCP" in idle_out and "2. ZIP round trip" in idle_out and "3. Agent" in idle_out
    assert "B. Set up board" in idle_out and "Q. Cancel" in idle_out
    for clutter in ("P. Progress", "V. Review", "R. Resume", "H. Reopen hold", "X. Close"):
        assert clutter not in idle_out

    monkeypatch.setattr("builtins.input", lambda _prompt="": "p")
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 5
    assert "Unknown dispatch action" in capsys.readouterr().out

    # 2. Active untouched run is detected up front and can be replaced in 1 key (N)
    assert cli.main(
        ["--json", "--config", str(cfg_file), "dispatch", "--mode", "agent", "--reuse", "--allow-unverified"]
    ) == 0
    run1 = json.loads(capsys.readouterr().out)
    run1_id = run1["dispatch_id"]
    total_packs = run1["packs"]

    replace_inputs = iter(["n", "3", "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(replace_inputs))
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 0
    replace_out = capsys.readouterr().out
    assert f"Active dispatch: {run1_id} (agent, 0/{total_packs} packs collected, untouched)" in replace_out
    assert "N. Close & start new" in replace_out
    assert f"Closed untouched dispatch {run1_id}." in replace_out
    assert "OPS_BLOCKED" not in replace_out

    run2_dir, run2, _, _ = manifest.load_run(cfg)
    run2_id = run2["run_id"]
    assert run2_id != run1_id
    run1_state = json.loads((cfg.workpack_dir / "dispatch" / run1_id / "state.json").read_text(encoding="utf-8"))
    assert run1_state["status"] == "CLOSED" and run1_state["untouched"] is True

    # 3. Active agent run with checkpoint work shows active actions (including H) and no N/1/2/3
    job_dir = run2_dir / "jobs" / "w01"
    next_proc = subprocess.run(
        [sys.executable, str(job_dir / "worker.py"), "next"],
        cwd=str(job_dir),
        capture_output=True,
        text=True,
    )
    assert next_proc.returncode == 0, next_proc.stderr
    held_eid = json.loads(next_proc.stdout)["current"]["entry_id"]
    save_proc = subprocess.run(
        [sys.executable, str(job_dir / "worker.py"), "save"],
        cwd=str(job_dir),
        input=json.dumps({"entry_id": held_eid, "hold": "Need context"}),
        capture_output=True,
        text=True,
    )
    assert save_proc.returncode == 0, save_proc.stderr

    monkeypatch.setattr("builtins.input", lambda _prompt="": "q")
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 0
    active_agent_out = capsys.readouterr().out
    assert f"Active dispatch: {run2_id} (agent, 0/{total_packs} packs collected, uncollected work)" in active_agent_out
    for action in ("P. Progress", "V. Review", "R. Resume", "H. Reopen hold", "X. Close", "Q. Cancel"):
        assert action in active_agent_out
    assert "N. Close & start new" not in active_agent_out
    assert "1. GitHub MCP" not in active_agent_out

    reopen_inputs = iter(["h", held_eid])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(reopen_inputs))
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 0
    capsys.readouterr()

    # Close run2 cleanly (now untouched again after reopening its only hold) and verify non-agent ZIP active menu
    assert cli.main(["--json", "--config", str(cfg_file), "dispatch", "--close", run2_id, "--yes"]) == 0
    capsys.readouterr()
    assert cli.main(
        ["--json", "--config", str(cfg_file), "dispatch", "--mode", "zip", "--reuse", "--allow-unverified", "--packs-per-worker", "1"]
    ) == 0
    zip_run = json.loads(capsys.readouterr().out)
    zip_id = zip_run["dispatch_id"]
    zip_dir = cfg.workpack_dir / "dispatch" / zip_id
    w1_zip = sorted((zip_dir / "out").glob("*.zip"))[0]
    w1_extract = cfg.workpack_dir.parent / "w1_ux_extract"
    w1_extract.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(w1_zip, "r") as zf:
        zf.extractall(w1_extract)
    assign_doc = json.loads((w1_extract / "ASSIGNMENT.json").read_text(encoding="utf-8"))
    for spec in assign_doc["packs"]:
        pkt = json.loads((w1_extract / spec["input_path"]).read_text(encoding="utf-8"))
        out_path = w1_extract / spec["output_path"]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "workpack_id": spec["workpack_id"],
                    "binding_sha256": spec["binding_sha256"],
                    "translations": [{"entry_id": e["entry_id"], "en": "Zip EN"} for e in pkt["entries"]],
                }
            ),
            encoding="utf-8",
        )
    ret_zip = cfg.workpack_dir / "inbox" / "w01_ux_return.zip"
    pack_proc = subprocess.run(
        [sys.executable, str(w1_extract / "check_bundle.py"), "responses", "responses", "--out", str(ret_zip)],
        cwd=str(w1_extract),
        capture_output=True,
        text=True,
    )
    assert pack_proc.returncode == 0, pack_proc.stderr
    assert cli.main(["--json", "--config", str(cfg_file), "collect", "--dispatch-id", zip_id]) == 0
    capsys.readouterr()

    monkeypatch.setattr("builtins.input", lambda _prompt="": "q")
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 0
    active_zip_out = capsys.readouterr().out
    assert f"Active dispatch: {zip_id} (zip, 1/{zip_run['packs']} packs collected)" in active_zip_out
    assert "V. Review" in active_zip_out
    assert "H. Reopen hold" not in active_zip_out
    assert "N. Close & start new" not in active_zip_out

    monkeypatch.setattr("builtins.input", lambda _prompt="": "h")
    assert cli.main(["--config", str(cfg_file), "dispatch", "--interactive"]) == 5
    assert "Unknown dispatch action" in capsys.readouterr().out


def test_agent_external_jobs_dir_and_protected_overlap_guards(synthetic_env, capsys) -> None:
    cfg, cfg_file = _init_v2_workspace(synthetic_env, max_entries=1)
    raw_defaults = json.loads((cfg.project_root / "config" / "default_config.json").read_text(encoding="utf-8"))
    assert raw_defaults["ops"]["agent_jobs_dir"] is None
    assert load_config().ops.agent_jobs_dir is None

    # Reject aliasing or overlapping protected inputs/outputs and managed workspace folders
    base_cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
    for bad_path in (
        cfg.derived_db_path.parent,
        cfg.workspace_db_path.parent,
        cfg.priconne_tl_root,
        cfg.archive_dir,
        cfg.staging_dir,
        cfg.project_root / "src",
        cfg.workpack_dir,
    ):
        bad_cfg = load_config(
            project_root=cfg.project_root,
            config_path=cfg_file,
            overrides={"ops": {"agent_jobs_dir": str(bad_path)}},
        )
        with pytest.raises(ValueError, match="overlaps protected"):
            manifest.agent_jobs_root(bad_cfg)

    # Configure an external job root outside workpack_dir (simulating D:\Mimi\jobs)
    external_root = cfg.workpack_dir.parent / "mimi_external"
    external_jobs = external_root / "jobs"
    external_root.mkdir(parents=True, exist_ok=True)
    base_cfg_data["ops"] = {"agent_jobs_dir": str(external_jobs)}
    cfg_file.write_text(json.dumps(base_cfg_data), encoding="utf-8")
    ext_cfg = load_config(project_root=cfg.project_root, config_path=cfg_file)
    base = ["--json", "--config", str(cfg_file)]
    capsys.readouterr()

    # Dispatch -> frozen manifest/out/state stay in workpack_dir, job publishes to external_jobs/<run>/<worker>
    assert cli.main([*base, "dispatch", "--mode", "agent", "--reuse", "--synthetic"]) == 0
    d_res = json.loads(capsys.readouterr().out)
    run_id = d_res["dispatch_id"]
    dispatch_dir = ext_cfg.workpack_dir / "dispatch" / run_id
    job_dir = external_jobs / run_id / "w01"
    assert d_res["job_dir"] == str(job_dir)
    assert (dispatch_dir / "manifest.json").is_file()
    assert (dispatch_dir / "state.json").is_file()
    assert (dispatch_dir / "out" / "w01" / "ASSIGNMENT.json").is_file()
    assert not (dispatch_dir / "jobs").exists()

    # PROMPT.txt and dashboard embed exact paths and v2 relative worker.py commands
    prompt_text = (job_dir / "PROMPT.txt").read_text(encoding="utf-8")
    assert str(job_dir) in prompt_text
    assert str(job_dir / "README_WORKER.md") in prompt_text
    assert "py -3.12 worker.py batch" in prompt_text
    assert "Read: README_WORKER.md" not in prompt_text
    assert "py -3.12 worker.py step _out.json" in prompt_text
    assert f"--dispatch-id {run_id}" in prompt_text
    dash_html = (ext_cfg.workpack_dir / "worker_dashboard.html").read_text(encoding="utf-8")
    assert json.dumps(str(job_dir))[1:-1] in dash_html

    # Run worker.py via full path from a different CWD (external_root)
    worker = str(job_dir / "worker.py")

    def w_next() -> dict[str, Any]:
        proc = subprocess.run([sys.executable, worker, "next"], cwd=str(external_root), capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    def w_save(payload: dict[str, Any]) -> None:
        proc = subprocess.run(
            [sys.executable, worker, "save"],
            cwd=str(external_root),
            input=json.dumps(payload),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr

    held_id = w_next()["current"]["entry_id"]
    w_save({"entry_id": held_id, "hold": "Needs check"})
    assert not (external_root / "results").exists()
    assert (job_dir / "results").is_dir()

    n = 0
    while (cur := w_next())["status"] == "Pending":
        n += 1
        w_save({"entry_id": cur["current"]["entry_id"], "en": f"External EN {n}"})
    assert cur["status"] == "Needs clarification" and cur["held"] == 1

    # Collect imports the completed pack from external_jobs; has_checkpoints sees the hold
    _, run_doc, _, _ = manifest.load_run(ext_cfg, run_id)
    assert agent_job.has_checkpoints(dispatch_dir, run_doc, jobs_dir=manifest.agent_jobs_run_dir(ext_cfg, dispatch_dir, run_doc))
    rc_c1 = cli.main([*base, "collect", "--dispatch-id", run_id])
    c1 = json.loads(capsys.readouterr().out)
    assert rc_c1 == 5 and c1["committed"] is True and len(c1["new_packs"]) == 1 and len(c1["pending"]) == 1

    # Reopen hold from external job_dir (archiving history inside dispatch_dir/events), resolve, and collect
    assert cli.main([*base, "dispatch", "--reopen-hold", held_id]) == 0
    capsys.readouterr()
    assert any((dispatch_dir / "events").glob("*.hold.json"))
    assert w_next()["current"]["entry_id"] == held_id
    w_save({"entry_id": held_id, "en": "External Resolved"})
    assert w_next()["status"] == "Ready for collection"

    rc_c2 = cli.main([*base, "collect", "--dispatch-id", run_id])
    c2 = json.loads(capsys.readouterr().out)
    assert rc_c2 == 0 and c2["committed"] is True and len(c2["new_packs"]) == 1 and not c2["pending"]


def test_worker_hardening_lean_cache_antisabotage_and_ngui_gradient(synthetic_env, capsys, tmp_path) -> None:
    from mimi.extract.text_utils import extract_rich_tags
    from mimi.workpack.validator import validate_translation

    # 1. Dual-color NGUI gradient tags are recognized consistently in text_utils & protocol
    gradient_jp = "[FF7C4E,D62146]\u3010\u4e0a\u66f8\u304d\u4e0d\u53ef\u3011[-]\u30c6\u30b9\u30c8"
    assert extract_rich_tags(gradient_jp) == ["[FF7C4E,D62146]", "[-]"]
    assert protocol.NGUI.findall(gradient_jp) == ["[FF7C4E,D62146]", "[-]"]

    # 2. Adaptive newlines, JP leak, dummy probes, repetition, and no-false-positive checks
    multi_entry = {"entry_id": "e1", "jp": "L1\nL2\nL3\nL4", "placeholders": [], "tags": []}
    protocol.check_answer(multi_entry, "Line A\nLine B", protected=True, adaptive_newlines=True)
    protocol.check_answer(multi_entry, "Line A\n\nLine B", protected=True, adaptive_newlines=True)
    with pytest.raises(ValueError, match="Too many line breaks"):
        protocol.check_answer(multi_entry, "A\nB\nC\nD\nE\nF", protected=True, adaptive_newlines=True)
    with pytest.raises(ValueError, match="Too many line breaks"):
        protocol.check_answer(multi_entry, "A\n\n\nB", protected=True, adaptive_newlines=True)

    single_entry = {"entry_id": "e2", "jp": "\u56de\u5fa9\u30a2\u30a4\u30c6\u30e0", "placeholders": [], "tags": []}
    with pytest.raises(ValueError, match="Line break not allowed"):
        protocol.check_answer(single_entry, "Healing\nItem", protected=True, adaptive_newlines=True)
    with pytest.raises(ValueError, match="Japanese characters"):
        protocol.check_answer(single_entry, "\u56de\u5fa9 item", protected=True, adaptive_newlines=True)
    for bad in ("Simple English", "Test line", "Translated: foo", "Part\nPart\nPart"):
        with pytest.raises(ValueError, match="Placeholder|Repeated"):
            protocol.check_answer(
                {"entry_id": "e3", "jp": "\u884cA\n\u884cB\n\u884cC", "placeholders": [], "tags": []},
                bad,
                protected=True,
                adaptive_newlines=True,
            )
    # No false positive on genuine repeated-line JP source or non-JP symbol entry
    assert protocol.detect_dummy_translation("\u5f85\u3063\u3066\uff01\n\u5f85\u3063\u3066\uff01", "Wait!\nWait!") is None
    non_jp_entry = {"entry_id": "e4", "jp": "\uff5e\u266a", "placeholders": [], "tags": []}
    protocol.check_answer(non_jp_entry, "\uff5e\u266a", protected=True, adaptive_newlines=True)

    # 3. Batch collapse detector catches auto_loop spam while allowing synonyms in large packs
    spam_pairs = [(f"id{i}", f"\u30c6\u30ad\u30b9\u30c8{i}\u3067\u3059\u3088", "Simple item") for i in range(5)]
    assert protocol.detect_batch_collapse(spam_pairs) == {f"id{i}" for i in range(5)}
    small_synonym_pack = [
        (f"s{i}", f"\u7570\u306a\u308b\u8868\u73fe\u306e\u6587{i}", "Same label") for i in range(3)
    ] + [(f"u{i}", f"\u5225\u306e\u6587\u7ae0\u30c7\u30fc\u30bf{i}", f"Unique line {i}") for i in range(10)]
    assert protocol.detect_batch_collapse(small_synonym_pack) == set()

    # 4. Core validator blocks dummy text with SUSPECT_DUMMY_TRANSLATION
    cfg, cfg_file = _init_v2_workspace(synthetic_env, max_entries=1)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        glossary = load_and_sync_glossary(store, priconne_tl_root=cfg.priconne_tl_root)
        row = dict(store.conn.execute("SELECT * FROM entries WHERE category = 'Items' LIMIT 1").fetchone())
        vres = validate_translation(entry=row, en_text="Simple English", glossary=glossary, val_config=cfg.validation)
        assert not vres.ok and any(err.code == "SUSPECT_DUMMY_TRANSLATION" for err in vres.errors)

    # 5. End-to-end worker.py: lean projection, --file save, multi-item stderr, O(1) cache & invalidation
    base = ["--json", "--config", str(cfg_file)]
    capsys.readouterr()
    assert cli.main([*base, "dispatch", "--mode", "agent", "--reuse", "--synthetic"]) == 0
    dispatch = json.loads(capsys.readouterr().out)
    job_dir = Path(dispatch["job_dir"])
    worker = str(job_dir / "worker.py")
    assert "binding_sha256" not in (job_dir / "README_WORKER.md").read_text(encoding="utf-8")

    p_next = subprocess.run([sys.executable, worker, "next-pack"], capture_output=True, text=True)
    assert p_next.returncode == 0, p_next.stderr
    pack = json.loads(p_next.stdout)
    entry = pack["entries"][0]
    assert "placeholders" not in entry and "tags" not in entry
    for term in pack.get("glossary", []):
        assert term.get("avoid") != []

    bad_file = tmp_path / "bad_save.json"
    bad_file.write_text(json.dumps([{"entry_id": entry["entry_id"], "en": "Simple English"}]), encoding="utf-8")
    p_bad = subprocess.run([sys.executable, worker, "save-pack", "--file", str(bad_file)], capture_output=True, text=True)
    assert p_bad.returncode == 5
    assert entry["entry_id"][:12] in p_bad.stderr
    assert "Placeholder" in p_bad.stderr

    # Protected path rejection for --file
    p_prot = subprocess.run(
        [sys.executable, worker, "save-pack", "--file", str(job_dir / "ASSIGNMENT.json")],
        capture_output=True,
        text=True,
    )
    assert p_prot.returncode == 5 and "protected" in p_prot.stderr.lower()

    # Valid --file save from another CWD creates/updates O(1) counts cache
    good_file = tmp_path / "good_save.json"
    good_file.write_text(json.dumps([{"entry_id": entry["entry_id"], "en": "Healing item"}]), encoding="utf-8")
    p_ok = subprocess.run(
        [sys.executable, worker, "save-pack", "--file", str(good_file)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
    )
    assert p_ok.returncode == 0, p_ok.stderr
    assert json.loads(p_ok.stdout)["confirmed"] == 1
    assert json.loads(subprocess.run([sys.executable, worker, "next-pack"], capture_output=True, text=True).stdout)["saved"] == 1
    assert (job_dir / ".worker.counts.json").is_file()
    # Tampering cache triggers safe full rescan
    (job_dir / ".worker.counts.json").write_text('{"names_sha":"bad","total":99,"held":99}', encoding="utf-8")
    after_tamper = json.loads(subprocess.run([sys.executable, worker, "next-pack"], capture_output=True, text=True).stdout)
    assert after_tamper["saved"] == 1 and after_tamper["held"] == 0





def test_auto_collect_apply_exit_code_and_reconcile_flag(synthetic_env, monkeypatch, capsys) -> None:
    cfg, _, _ = synthetic_env
    cfg_file = cfg.workspace_db_path.parent / "auto_collect_cfg.json"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(json.dumps({"workspace_db_path": str(cfg.workspace_db_path)}), encoding="utf-8")
    called: dict[str, Any] = {}

    def fail_collect(_cfg, *, dispatch_id=None, reconcile_missing=False, progress=None):
        called.update(dispatch_id=dispatch_id, reconcile_missing=reconcile_missing)
        return {"collected": {"exit_code": 0, "errors": ["synthetic parse error"]}, "applied": None}

    monkeypatch.setattr(cli, "auto_collect_apply", fail_collect)
    rc = cli.main(["--json", "--config", str(cfg_file), "auto-collect-apply", "--reconcile-missing"])
    assert rc == 5
    assert called["reconcile_missing"] is True
    assert json.loads(capsys.readouterr().out)["applied"] is None


def test_explicit_missing_config_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Explicit --config"):
        load_config(project_root=tmp_path, config_path=tmp_path / "missing.json")


def test_launchers_work_from_hostile_cwd(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    hostile = tmp_path / "mimi.py"
    hostile.write_text("raise RuntimeError('CWD shadow import')\n", encoding="utf-8")
    bat = subprocess.run([str(repo / "mimi.bat"), "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert bat.returncode == 0, bat.stderr
    ps = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(repo / "mimi.ps1"), "--help"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert ps.returncode == 0, ps.stderr
    assert "usage:" in bat.stdout.lower() and "usage:" in ps.stdout.lower()
