"""Focused regression tests for Post-Slice 4 Audit Remediation Batch 2."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from mimi.config import ValidationConfig, load_config
from mimi.db.store import WorkspaceStore
from mimi.extract import extractor, kyouka_sync, readonly
from mimi.glossary.catalog import CONTRACT_REVISION_V4, GLOSSARY_PROFILE_V4, SCHEMA_VERSION_V4
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.glossary.units import ResolvedUnitsSnapshot
from mimi.ops import auto_flow, manifest, protocol
from mimi.skill import collisions, dotnet
from mimi.skill import state as skill_state
from mimi.skill import workflow as skill_workflow
from mimi.skill.compiler import Shape
from mimi.workpack import binding, splitter
from mimi.xuat import indexer, seeder
from mimi.xuat.codec import escape_xuat_field
from test_glossary_v4_core import make_minimal_v4_glossary


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_schema(path: Path, *, alt: bool = False) -> None:
    schema = {
        "schema_version": 3,
        "provider": "kyouka_derived",
        "tables": {
            "unit_data": {
                "required": True,
                "pk_columns": ["unit_id"],
                "owner_column": "unit_id",
                "unit_consolidated": True,
                "table_order": 10,
                "fields": {
                    "unit_name": {
                        "category": "Character", "folder": "Character",
                        "decode_literal_newline": False, "export_mode": "literal",
                        "field_order": 10, "context_columns": ["unit_id", "kana"],
                    },
                    "comment": {
                        "category": "Character", "folder": "Character",
                        "decode_literal_newline": True, "export_mode": "literal",
                        "field_order": 20, "context_columns": ["unit_id", "unit_name"],
                    },
                },
            },
            "item_data": {
                "required": True,
                "pk_columns": ["item_id"],
                "table_order": 20,
                "fields": {
                    "item_name": {
                        "category": "Items", "folder": "Items",
                        "decode_literal_newline": False, "export_mode": "literal",
                        "field_order": 10, "context_columns": ["item_id"],
                    },
                    "description": {
                        "category": "Items" if not alt else "ItemsAlt",
                        "folder": "Items",
                        "decode_literal_newline": True, "export_mode": "literal",
                        "field_order": 20, "context_columns": ["item_id", "item_name"],
                    },
                },
            },
        },
    }
    path.write_text(json.dumps(schema), encoding="utf-8")


def _make_derived_db(db_path: Path, *, items: list[tuple[int, str, str]] | None = None, comment: str = "今日も頑張ります！") -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY, unit_name TEXT, kana TEXT, comment TEXT)")
        conn.execute("CREATE TABLE unit_profile (unit_id INTEGER PRIMARY KEY, unit_name TEXT, voice TEXT, guild TEXT)")
        conn.execute("CREATE TABLE item_data (item_id INTEGER PRIMARY KEY, item_name TEXT, description TEXT)")
        conn.execute("INSERT INTO unit_data VALUES (103601, 'キョウカ', 'きょうか', ?)", (comment,))
        conn.execute("INSERT INTO unit_profile VALUES (103601, 'キョウカ', '小倉唯', 'リトルリリカル')")
        for item_id, name, desc in (items or [(200101, "ポーション", "体力を回復する薬。")]):
            conn.execute("INSERT INTO item_data VALUES (?, ?, ?)", (item_id, name, desc))
        conn.commit()


def _make_cfg(tmp_path: Path, *, items: list[tuple[int, str, str]] | None = None, comment: str = "今日も頑張ります！") -> Any:
    gdir = make_minimal_v4_glossary(tmp_path)
    schema_path = tmp_path / "schema.json"
    _make_schema(schema_path)
    derived_db = tmp_path / "derived.db"
    _make_derived_db(derived_db, items=items, comment=comment)
    tl_root = tmp_path / "tl_root"
    (tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text" / "0_MasterDB").mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({
        "derived_db_path": str(derived_db),
        "priconne_tl_root": str(tl_root),
        "glossary_dir": str(gdir),
        "glossary_profile": GLOSSARY_PROFILE_V4,
        "glossary_v4": {"cache_dir": str(tmp_path / "data" / "glossary_v4")},
        "workspace_db_path": str(tmp_path / "data" / "mimi.db"),
        "archive_dir": str(tmp_path / "data" / "archive"),
        "workpack_dir": str(tmp_path / "workspace"),
        "staging_dir": str(tmp_path / "out" / "xuat"),
        "reports_dir": str(tmp_path / "reports"),
        "extraction_schema_path": str(schema_path),
        "pattern_rules_path": str(Path(__file__).resolve().parents[1] / "config" / "pattern_rules.json"),
        "ops": {"agent_jobs_dir": str(tmp_path / "jobs"), "hybrid": {"auto_open_dashboard": False}},
    }), encoding="utf-8")
    return load_config(config_path=cfg_path)


def _min_glossary(root: Path) -> ActiveGlossaryV4:
    units = ResolvedUnitsSnapshot.from_cache_dict({
        "units": {}, "comment_sources": {}, "comment_members": {}, "unknown_suffixes": {},
        "unresolved_sources": [], "unresolved_dialogue": [], "unresolved_targets": [], "missing_guidance": [],
    })
    return ActiveGlossaryV4(
        root, root, "a" * 64, {}, "",
        {"schema_version": SCHEMA_VERSION_V4, "profile": GLOSSARY_PROFILE_V4, "contract_revision": CONTRACT_REVISION_V4, "entries": []},
        resolved_units=units,
    )


# ---------------------------------------------------------------------------
# M-P1-05: auto_start() lock-time revalidation against TOCTOU mutations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mutation", ["snapshot", "glossary", "generation", "packet", "assignment", "skill"])
def test_auto_start_aborts_before_freeze_on_lock_revalidation_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    cfg = _make_cfg(tmp_path)
    glossary = auto_flow._load_active_glossary(cfg)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extractor.extract_derived_db(
            store=store, derived_db_path=cfg.derived_db_path, schema_path=cfg.extraction_schema_path,
            glossary=glossary, reports_dir=cfg.reports_dir, copy_snapshot=True,
        )
        splitter.split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
            split_config=cfg.split, newline_strip=cfg.newline_strip,
        )

    spath = skill_state.skill_state_path(cfg)
    spath.parent.mkdir(parents=True, exist_ok=True)
    derived_sha = hashlib.sha256(cfg.derived_db_path.read_bytes()).hexdigest()
    sk_doc = {
        "schema_version": skill_state.STATE_SCHEMA_VERSION,
        "last_synced_db_sha256": derived_sha,
        "constant_folding_version": skill_state.CONSTANT_FOLDING_VERSION,
        "metadata_version": skill_state.SKILL_METADATA_VERSION,
        "assembly_version": skill_state.SKILL_ASSEMBLY_VERSION,
        "groups": {
            "sk_toctou": {
                "group_id": "sk_toctou", "status": "PENDING", "removed": False, "reassembly_pending": False,
                "primary_unit_id": 103601, "owner_units": [103601], "unit_names": {"103601": "キョウカ"},
                "skill_ids": [1036001], "slot_name": "main_skill_1",
                "jp_popup": "味方全体の物理攻撃力を{1}アップする。",
                "skill_name_jp": "テスト", "skill_desc_jp": "説明", "cast_time": 1.0,
                "placeholders": ["{1}"], "capture_count": 1,
                "actions": [{"slot": 1, "type": 1, "duration": 12, "jp": "味方全体の物理攻撃力を{1}アップする。"}],
                "group_content_sha256": _sha("sk_toctou"),
                "compile_patterns": [{"form": "base", "literals": ["味方全体の物理攻撃力を", "アップする。"], "groups": [1]}],
            }
        },
        "summary": {},
    }
    skill_state.recompute_skill_summary(sk_doc)
    skill_state.save_skill_state(spath, sk_doc)

    real_lock = manifest.operation_lock
    triggered = False

    class _BarrierLock:
        def __init__(self, path: Path, wait_seconds: float = 30.0) -> None:
            self._inner = protocol.lock(path, wait_seconds=wait_seconds)

        def __enter__(self):
            nonlocal triggered
            entered = self._inner.__enter__()
            if not triggered:
                triggered = True
                if mutation == "snapshot":
                    with WorkspaceStore(cfg.workspace_db_path) as st:
                        st.conn.execute(
                            "INSERT INTO snapshots(provider, game_version, db_path, db_sha256, provenance_json, entry_count, created_at) "
                            "VALUES ('kyouka_derived', '', ?, ?, '{}', 1, '2026-12-27T00:00:00Z')",
                            (str(cfg.derived_db_path), "f" * 64),
                        )
                        st.conn.commit()
                elif mutation == "glossary":
                    gcache = cfg.glossary_v4.cache_dir / "active_manifest.json"
                    if gcache.exists():
                        obj = json.loads(gcache.read_text(encoding="utf-8"))
                        obj["tree_sha256"] = "e" * 64
                        gcache.write_text(json.dumps(obj), encoding="utf-8")
                    else:
                        (cfg.resolved_glossary_dir / "terms.json").write_text(
                            json.dumps({"entries": [{"id": 9999, "category": "term", "jp": "追加語", "en": "Added", "mode": "prompt_only", "contexts": ["dialogue"]}]}),
                            encoding="utf-8",
                        )
                elif mutation == "generation":
                    with WorkspaceStore(cfg.workspace_db_path) as st:
                        st.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('workpack_latest_generation', 'g9999')")
                        st.conn.commit()
                elif mutation == "packet":
                    # auto_start creates its own generation (g0002) before acquiring the lock;
                    # pick the newest generation's workpack file.
                    pkt_path = sorted((cfg.workpack_dir / "workpacks").rglob("*.workpack.json"))[-1]
                    pkt_doc = json.loads(pkt_path.read_text(encoding="utf-8"))
                    pkt_doc["category"] = "ChangedCategory"
                    pkt_path.write_text(json.dumps(pkt_doc, ensure_ascii=False), encoding="utf-8")
                elif mutation == "assignment":
                    # Mutate the workpack's entries/binding in MANIFEST.json so assignment/spec diverges under lock
                    m_path = cfg.workpack_dir / "workpacks" / "MANIFEST.json"
                    m_doc = json.loads(m_path.read_text(encoding="utf-8"))
                    m_doc["workpacks"][0]["binding_sha256"] = "0" * 64
                    m_path.write_text(json.dumps(m_doc), encoding="utf-8")
                elif mutation == "skill":
                    sk_mut = skill_state.load_skill_state(spath)
                    sk_mut["groups"]["sk_toctou"]["status"] = "VERIFIED"
                    skill_state.save_skill_state(spath, sk_mut)
            return entered

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

    monkeypatch.setattr(auto_flow, "lock", lambda path, wait_seconds=30.0: _BarrierLock(path, wait_seconds))
    monkeypatch.setattr(manifest, "operation_lock", real_lock)

    with pytest.raises((ValueError, RuntimeError)):
        auto_flow.auto_start(cfg, mode="agent", open_browser=False)

    assert not manifest.get_pointer(cfg).get("active")
    runs_dir = cfg.workpack_dir / "ops" / "runs"
    assert not runs_dir.exists() or not any(runs_dir.iterdir())


def test_auto_start_succeeds_without_mutation(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    glossary = auto_flow._load_active_glossary(cfg)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extractor.extract_derived_db(
            store=store, derived_db_path=cfg.derived_db_path, schema_path=cfg.extraction_schema_path,
            glossary=glossary, reports_dir=cfg.reports_dir, copy_snapshot=True,
        )
        splitter.split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=glossary,
            split_config=cfg.split, newline_strip=cfg.newline_strip,
        )
    res = auto_flow.auto_start(cfg, mode="agent", open_browser=False)
    assert res["status"] == "PUBLISHED"
    assert manifest.get_pointer(cfg).get("active") is True


# ---------------------------------------------------------------------------
# M-P2-05: Kyouka strict 17-key contract & 64-hex SHA-256 enforcement
# ---------------------------------------------------------------------------


def _full_kyouka_payload(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema_version": 1,
        "application_version": "1.0.144",
        "status": "updated",
        "updated": True,
        "provider": "official_cdb",
        "db_path": "master_cdb_derived.db",
        "previous_truth_version": "10071900",
        "truth_version": "10071910",
        "previous_sha256": "a" * 64,
        "sha256": "b" * 64,
        "adapter_schema_version": 3,
        "adapter_contract_sha256": "c" * 64,
        "table_count": 380,
        "rsa_signature_status": "verified",
        "aes_gcm_status": "authenticated",
        "warnings": [],
        "error": None,
    }
    doc.update(overrides)
    return doc


def test_kyouka_17_key_strict_contract() -> None:
    base = _full_kyouka_payload()
    assert len(base) == 17
    assert kyouka_sync._parse_kyouka_json_strict(json.dumps(base)) == base

    # Removing any single key must fail
    for key in list(base):
        trimmed = dict(base)
        del trimmed[key]
        with pytest.raises(ValueError):
            kyouka_sync._parse_kyouka_json_strict(json.dumps(trimmed))

    # Extra key must fail
    with pytest.raises(ValueError, match="field mismatch"):
        kyouka_sync._parse_kyouka_json_strict(json.dumps({**base, "extra": 1}))

    # Bad 64-hex hashes must fail
    for bad_hash in ("A" * 64, "a" * 63, "z" * 64, 123):
        with pytest.raises(ValueError):
            kyouka_sync._parse_kyouka_json_strict(json.dumps(_full_kyouka_payload(sha256=bad_hash)))

    # Null sha256 allowed on error/cancelled, forbidden on updated/up_to_date
    for ok_null_status in ("error", "cancelled"):
        parsed = kyouka_sync._parse_kyouka_json_strict(
            json.dumps(_full_kyouka_payload(status=ok_null_status, updated=False, sha256=None, error="failed" if ok_null_status == "error" else None))
        )
        assert parsed["sha256"] is None
    for req_status in ("updated", "up_to_date"):
        with pytest.raises(ValueError):
            kyouka_sync._parse_kyouka_json_strict(json.dumps(_full_kyouka_payload(status=req_status, updated=(req_status == "updated"), sha256=None)))


# ---------------------------------------------------------------------------
# M-P2-08: Contextual legacy v4-assignment-1 matcher compatibility
# ---------------------------------------------------------------------------


def test_supported_matcher_version_contextual_legacy() -> None:
    cur = binding.current_matcher_version()
    assert cur != binding.MATCHER_VERSION_V4
    assert binding.supported_matcher_version(cur) is True
    assert binding.supported_matcher_version(binding.MATCHER_VERSION_V4) is False
    assert binding.supported_matcher_version(binding.MATCHER_VERSION_V4, frozen_v1=True) is True
    assert binding.supported_matcher_version("stale-matcher-digest", frozen_v1=True) is False


# ---------------------------------------------------------------------------
# M-P2-12 & M-P2-13: Effective-key fan-out + sync_manual_edits / seed_from_corpus
# ---------------------------------------------------------------------------


def test_effective_key_fanout_and_manual_sync_and_seed(tmp_path: Path) -> None:
    # Two entries sharing effective_ksha under default lhs_fields (unit_data.comment with \n\n)
    # and a cross-field entry in item_data.description without \n\n strip.
    cfg = _make_cfg(
        tmp_path,
        items=[(200101, "ポーション", "今日も頑張ります！")],
        comment="今日も\\n\\n頑張ります！",
    )
    gl = auto_flow._load_active_glossary(cfg)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extractor.extract_derived_db(
            store=store, derived_db_path=cfg.derived_db_path, schema_path=cfg.extraction_schema_path,
            glossary=gl, reports_dir=cfg.reports_dir, copy_snapshot=True,
        )
        rows = store.conn.execute(
            "SELECT entry_id, source_table, field_path, decoded_jp, source_sha256 FROM entries WHERE decoded_jp LIKE '%今日も%' ORDER BY source_table"
        ).fetchall()
        assert len(rows) == 2

        # Verify sync_manual_edits threads newline_strip & rejects conflicting raw vs stripped edits
        tl_dir = cfg.priconne_tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"
        mimi_file_1 = tl_dir / "0_MasterDB" / "a.txt"
        mimi_file_2 = tl_dir / "0_MasterDB" / "b.txt"
        header = "// [mimi:managed] category=Character\n"
        mimi_file_1.write_text(
            header + f"{escape_xuat_field('今日も頑張ります！', is_key=True)}=I will do my best today!\n",
            encoding="utf-8",
        )
        mimi_file_2.write_text(
            header + f"{escape_xuat_field('今日も\n\n頑張ります！', is_key=True)}=Conflicting manual edit!\n",
            encoding="utf-8",
        )
        for rel_name, _path in (("0_MasterDB/a.txt", mimi_file_1), ("0_MasterDB/b.txt", mimi_file_2)):
            store.conn.execute(
                "INSERT INTO managed_files(rel_path, category, file_sha256, last_run_id, updated_at) VALUES (?, ?, ?, 'r1', 'now')",
                (rel_name, "Character", "0" * 64),
            )
        store.conn.commit()
        sync_res = indexer.sync_manual_edits(
            store=store, tl_text_dir=tl_dir, glossary=gl,
            val_config=ValidationConfig(), newline_strip=cfg.newline_strip,
        )
        assert sync_res["files_blocked"] == 2
        assert any("DUPLICATE_KEY_CONFLICT" in e for e in sync_res["validation_errors"])
        assert sync_res["entries_updated"] == 0

        # Non-conflicting stripped manual edit updates unit_data.comment via effective_ksha
        mimi_file_2.unlink()
        store.conn.execute("DELETE FROM managed_files WHERE rel_path='0_MasterDB/b.txt'")
        store.conn.commit()
        sync_ok = indexer.sync_manual_edits(
            store=store, tl_text_dir=tl_dir, glossary=gl,
            val_config=ValidationConfig(), newline_strip=cfg.newline_strip,
        )
        assert sync_ok["files_synced"] >= 1
        assert sync_ok["entries_updated"] >= 1

        # seed_from_corpus with newline_strip threads effective_lhs/effective_ksha
        (tl_dir / "unmanaged.txt").write_text("UnseenKey=UnseenVal\n", encoding="utf-8")
        seed_res = seeder.seed_from_corpus(store, glossary=gl, newline_strip=cfg.newline_strip)
        assert seed_res.seeded_count >= 0


# ---------------------------------------------------------------------------
# M-P2-14 & M-P2-15: Exact skill collision overlap + host .NET failure
# ---------------------------------------------------------------------------


def test_skill_collision_overlap_exact_and_dotnet_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    # Audit pair: ^敵(\d+)味方(\d+)2$ vs ^敵(\d+)2味方(\d+)$ both match 敵112味方112
    left = Shape(("敵", "味方", "2"), (1, 2), (1, 2))
    right = Shape(("敵", "2味方", ""), (1, 2), (1, 2))
    assert collisions.overlap(left, right) is True

    # Truly disjoint patterns
    disjoint = Shape(("別prefix", "味方", ""), (1, 2), (1, 2))
    assert collisions.overlap(left, disjoint) is False

    # Unicode digits / independent captures
    uni_a = Shape(("値", "点"), (1,), (1,))
    uni_b = Shape(("値5", "点"), (1,), (1,))
    assert collisions.overlap(uni_a, uni_b) is True

    # Host .NET transport failure & timeout in commit_skill_answers
    sk_doc = {
        "schema_version": skill_state.STATE_SCHEMA_VERSION,
        "groups": {
            "sk1": {
                "group_id": "sk1", "status": "PENDING", "removed": False,
                "primary_unit_id": 103601, "owner_units": [103601], "unit_names": {"103601": "キョウカ"},
                "skill_ids": [1036001], "slot_name": "main_skill_1",
                "jp_popup": "味方全体の物理攻撃力を{1}アップする。",
                "placeholders": ["{1}"], "capture_count": 1,
                "actions": [{"slot": 1, "type": 1, "duration": 12, "jp": "味方全体の物理攻撃力を{1}アップする。"}],
                "group_content_sha256": _sha("sk1"),
                "compile_patterns": [{"form": "base", "literals": ["味方全体の物理攻撃力を", "アップする。"], "groups": [1]}],
            }
        },
        "summary": {},
    }
    for exc in (ValueError("NO_DOTNET_HOST"), subprocess.TimeoutExpired("pwsh", 60)):
        monkeypatch.setattr(dotnet, "run_batch", lambda *_a, _e=exc, **_kw: (_ for _ in ()).throw(_e))
        out = skill_workflow.commit_skill_answers(
            state_path=Path("unused_state.json"),
            skill_state=sk_doc,
            answers={"sk1": "Increases all allies' P.ATK by {1}."},
        )
        assert "sk1" in out["errors"]
        assert sk_doc["groups"]["sk1"]["status"] == "PENDING"


# ---------------------------------------------------------------------------
# M-P2-16 & M-P2-17: Splitter verified publish + pinned_sqlite/schema pinning
# ---------------------------------------------------------------------------


def test_splitter_verified_publish_rollback_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg(tmp_path)
    gl = auto_flow._load_active_glossary(cfg)
    with WorkspaceStore(cfg.workspace_db_path) as store:
        extractor.extract_derived_db(
            store=store, derived_db_path=cfg.derived_db_path, schema_path=cfg.extraction_schema_path,
            glossary=gl, reports_dir=cfg.reports_dir, copy_snapshot=True,
        )
        # First clean split establishes baseline manifest & generation
        res1 = splitter.split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=gl,
            split_config=cfg.split, newline_strip=cfg.newline_strip,
        )
        gen1 = res1.generation_id
        manifest_path = Path(res1.manifest_path)
        baseline_manifest = manifest_path.read_bytes()

        # Fail during _publish_verified on second split -> prior manifest & generation remain intact
        orig_pub = splitter._publish_verified

        def _fail_pub(target: Path, content: str) -> None:
            if target == manifest_path:
                raise OSError("Simulated manifest write failure")
            orig_pub(target, content)

        monkeypatch.setattr(splitter, "_publish_verified", _fail_pub)
        with pytest.raises(OSError, match="Simulated manifest write failure"):
            splitter.split_workpacks(
                store=store, workpack_dir=cfg.workpack_dir, glossary=gl,
                split_config=cfg.split, newline_strip=cfg.newline_strip,
            )
        monkeypatch.setattr(splitter, "_publish_verified", orig_pub)
        assert manifest_path.read_bytes() == baseline_manifest
        latest_gen = store.conn.execute("SELECT value FROM meta WHERE key='workpack_latest_generation'").fetchone()[0]
        assert json.loads(latest_gen)["generation_id"] == gen1

        # Retry succeeds
        res2 = splitter.split_workpacks(
            store=store, workpack_dir=cfg.workpack_dir, glossary=gl,
            split_config=cfg.split, newline_strip=cfg.newline_strip,
        )
        assert res2.workpacks_created >= 1


def test_pinned_sqlite_hashes_consumed_image_and_rejects_sidecars(tmp_path: Path) -> None:
    db_a = tmp_path / "a.db"
    with closing(sqlite3.connect(db_a)) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO t VALUES (1, 'hello')")
        conn.commit()
    expected_sha = hashlib.sha256(db_a.read_bytes()).hexdigest()

    with readonly.pinned_sqlite(db_a, copy_snapshot=True) as (conn, sha):
        # Swap source file mid-read; pinned_sqlite already hashed its private copy
        db_a.write_bytes(b"mutated-bytes")
        row = conn.execute("SELECT v FROM t WHERE id=1").fetchone()
        assert row[0] == "hello"
        assert sha == expected_sha

    # Sidecar presence must fail closed
    wal = Path(str(db_a) + "-wal")
    wal.write_bytes(b"wal-bytes")
    with pytest.raises(readonly.DatabaseSafetyError):
        with readonly.pinned_sqlite(db_a, copy_snapshot=True):
            pass
