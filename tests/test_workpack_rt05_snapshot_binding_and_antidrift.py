"""Offline synthetic test suite for M-GCV3-02B (RT-05):
Snapshot-bound workpacks, immutable generation identity, strict anti-drift import,
non-partial finish/run gating, validate safety, and v3 workpack/env wiring.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from mimi import cli
from mimi.config import GLOSSARY_PROFILE_V3, SplitConfig, load_config, repo_root
from mimi.db.store import ProtectedTranslationError, WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import GlossaryProfileError, load_and_sync_glossary
from mimi.extract.glossary_v3 import GlossaryV3Error, load_glossary_v3
from mimi.extract.readonly import sha256_file
from mimi.extract.text_utils import sha256_text
from mimi.runner.pipeline import run_finish_pipeline, run_full_pipeline
from mimi.workpack.binding import (
    format_workpack_id,
    load_latest_generation_meta,
    load_workpack_binding,
)
from mimi.workpack.importer import extract_json_payload, import_responses
from mimi.workpack.splitter import split_workpacks
from mimi.workpack.validator import validate_translation


def _make_v3_glossary_dict(*, extra_terms: int = 0, updated_at: str = "2026-12-19") -> dict[str, Any]:
    entries: list[dict[str, Any]] = [
        {
            "id": 1001,
            "category": "character",
            "jp": "\u30ad\u30e7\u30a6\u30ab",
            "en": "Kyouka",
            "gender": "F",
            "pronoun": "she",
            "gender_status": "verified",
            "mode": "auto",
        },
        {
            "id": 1002,
            "category": "character",
            "jp": "\u30df\u30e9",
            "en": "Mira",
            "gender": "F",
            "pronoun": "she",
            "gender_status": "verified",
            "mode": "auto",
        },
        {
            "id": 3001,
            "category": "guild",
            "jp": "\u30ea\u30c8\u30eb\u30ea\u30ea\u30ab\u30eb",
            "en": "Little Lyrical",
            "mode": "prompt_only",
        },
        {
            "id": 5001,
            "category": "variant",
            "jp": "\u30cf\u30ed\u30a6\u30a3\u30f3",
            "en": "Halloween",
            "mode": "scoped",
        },
    ]
    for i in range(extra_terms):
        entries.append(
            {
                "id": 4001 + i,
                "category": "term",
                "jp": f"\u7279\u6b8a\u7528\u8a9e{i:02d}",
                "en": f"Special Term {i:02d}",
                "mode": "prompt_only",
            }
        )
    return {
        "$schema": "./glossary.schema.json",
        "schema_version": 3,
        "meta": {
            "role": "Synthetic RT-05 test glossary",
            "updated_at": updated_at,
            "policy": {"note": "synthetic only"},
            "id_ranges": {
                "character": [1000, 1999],
                "nickname_or_title": [2000, 2999],
                "guild": [3000, 3999],
                "term_or_location": [4000, 4999],
                "variant": [5000, 5999],
            },
            "placeholder": {
                "template": "[[G_{tag}_{id}]]",
                "slotted_template": "[[G_{tag}_{id}:{slot}]]",
                "tags": ["F", "M", "PL", "IT", "U"],
                "regex": r"\[\[G_(F|M|PL|IT|U)_(\d{4,})(?::([a-z0-9_]+))?\]\]",
                "leak_regex": (
                    r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
                    r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
                ),
            },
        },
        "entries": entries,
        "unit_overrides": {},
        "non_playable_units": {},
        "honorifics": {
            "policy": "Preserve honorifics.",
            "suffix_lexeme_excludes": [],
            "standalone_or_kinship": [],
            "suffixes": [
                {"slot": "san", "jp": ["\u3055\u3093"], "en": "-san"},
                {"slot": "kun", "jp": ["\u304f\u3093"], "en": "-kun"},
                {"slot": "chan", "jp": ["\u3061\u3083\u3093"], "en": "-chan"},
                {"slot": "sama", "jp": ["\u3055\u307e"], "en": "-sama"},
                {"slot": "senpai", "jp": ["\u305b\u3093\u3071\u3044"], "en": "-senpai"},
                {"slot": "sensei", "jp": ["\u305b\u3093\u305b\u3044"], "en": "-sensei"},
                {"slot": "dono", "jp": ["\u6bbf"], "en": "-dono"},
                {"slot": "han", "jp": ["\u306f\u3093"], "en": "-han"},
                {"slot": "tan", "jp": ["\u305f\u3093"], "en": "-tan"},
                {"slot": "cchi", "jp": ["\u3063\u3061"], "en": "-cchi"},
            ],
        },
        "character_voices": [],
        "guardrails": {
            "protected_contexts": ["skill"],
            "forbidden_rhs_patterns": [
                {
                    "id": "TL_NOTE_LEAK",
                    "pattern": r"\bTL\s*Note\s*:",
                    "reason": "No translator notes on RHS.",
                }
            ],
        },
    }


def _write_v3_glossary(path: Path, data: dict[str, Any] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_make_v3_glossary_dict() if data is None else data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def _setup_v2_workspace(synthetic_env):
    cfg, derived_db, tl_root = synthetic_env
    store = WorkspaceStore(cfg.workspace_db_path)
    glossary = load_and_sync_glossary(store, priconne_tl_root=tl_root)
    extract_derived_db(
        store=store,
        derived_db_path=derived_db,
        schema_path=cfg.extraction_schema_path,
        glossary=glossary,
    )
    return cfg, store, glossary, derived_db, tl_root


# ---------------------------------------------------------------------------
# 1. Protected APPROVED / human translations & --origin human guard (P0 #2)
# ---------------------------------------------------------------------------


def test_protected_translations_cannot_be_overwritten_by_import_or_non_human_upsert(
    synthetic_env,
) -> None:
    cfg, store, glossary, _db, _tl = _setup_v2_workspace(synthetic_env)
    with store:
        split = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
        )
        wp_id = split.workpack_ids[0]
        wp_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp_id}.workpack.json").read_text(encoding="utf-8")
        )
        e0 = wp_json["entries"][0]
        e1 = wp_json["entries"][1]

        # Mark e0 as APPROVED/human AFTER split was issued
        store.upsert_translation(
            entry_id=e0["entry_id"],
            source_sha256=e0["source_sha256"],
            en_text="Human Approved Potion",
            status="APPROVED",
            origin="human",
            commit=True,
        )
        hist_before = store.conn.execute("SELECT COUNT(*) FROM translation_history").fetchone()[0]

        # Direct non-human upsert must raise ProtectedTranslationError with zero history rows added
        with pytest.raises(ProtectedTranslationError):
            store.upsert_translation(
                entry_id=e0["entry_id"],
                source_sha256=e0["source_sha256"],
                en_text="Agent Overwrite",
                status="REVIEWED",
                origin="web_ai",
                commit=True,
            )
        assert store.conn.execute("SELECT COUNT(*) FROM translation_history").fetchone()[0] == hist_before

        # Mixed pack touching protected e0 and untranslated e1 -> ZERO writes for BOTH e0 and e1
        resp_dir = cfg.workpack_dir / "responses"
        resp_dir.mkdir(parents=True, exist_ok=True)
        (resp_dir / f"{wp_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "binding_sha256": wp_json["binding_sha256"],
                    "translations": [
                        {"entry_id": e0["entry_id"], "en": "AI Replace"},
                        {"entry_id": e1["entry_id"], "en": "Mana Stone"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        imp = import_responses(
            store=store,
            responses_dir=resp_dir,
            glossary=glossary,
            val_config=cfg.validation,
            promote_clean=True,
        )
        assert imp.entries_imported == 0
        assert imp.rejected_packs == 1
        assert len(imp.parse_errors) == 1
        row_e0 = store.conn.execute("SELECT en_text, status, origin FROM translations WHERE entry_id = ?", (e0["entry_id"],)).fetchone()
        assert (row_e0["en_text"], row_e0["status"], row_e0["origin"]) == ("Human Approved Potion", "APPROVED", "human")
        assert store.conn.execute("SELECT 1 FROM translations WHERE entry_id = ?", (e1["entry_id"],)).fetchone() is None
        assert store.conn.execute("SELECT COUNT(*) FROM translation_history").fetchone()[0] == hist_before

        # Spoofing --origin human on import_responses is refused
        with pytest.raises(ValueError, match="human"):
            import_responses(
                store=store,
                responses_dir=resp_dir,
                glossary=glossary,
                val_config=cfg.validation,
                origin="human",
            )


# ---------------------------------------------------------------------------
# 2. Strict parser, membership, cross-pack collisions & partial atomicity
# ---------------------------------------------------------------------------


def test_strict_response_parsing_membership_and_collisions(synthetic_env, tmp_path: Path) -> None:
    cfg, store, glossary, _db, _tl = _setup_v2_workspace(synthetic_env)
    with store:
        split = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
        )
        wp_id = split.workpack_ids[0]
        wp_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp_id}.workpack.json").read_text(encoding="utf-8")
        )
        e0 = wp_json["entries"][0]
        e1 = wp_json["entries"][1]

        # Single fenced block with inline prose backticks works; loose prose & multi-fence rejected
        ok_md = 'Note: do not output ``` inline.\n```json\n{"workpack_id": "x", "translations": []}\n```\n'
        assert extract_json_payload(ok_md)["workpack_id"] == "x"
        with pytest.raises(ValueError):
            extract_json_payload('Prose {"workpack_id": "x", "translations": []} trailing')
        with pytest.raises(ValueError):
            extract_json_payload('```json\n{"a": 1}\n```\n```json\n{"b": 2}\n```')
        with pytest.raises(ValueError, match="Duplicate JSON object key"):
            extract_json_payload('{"a": 1, "a": 2}')

        # Find an existing DB entry_id from Character (out-of-pack for Items workpack)
        char_eid = store.conn.execute(
            "SELECT entry_id FROM entries WHERE category = 'Character' LIMIT 1"
        ).fetchone()[0]

        bad_payloads = [
            # Absent workpack
            json.dumps({"workpack_id": "nonexistent_wp", "translations": [{"entry_id": e0["entry_id"], "en": "X"}]}),
            # Unknown entry_id
            json.dumps({"workpack_id": wp_id, "translations": [{"entry_id": "does_not_exist", "en": "X"}]}),
            # Out-of-pack existing entry_id
            json.dumps({"workpack_id": wp_id, "translations": [{"entry_id": char_eid, "en": "Cross-pack leak"}]}),
            # Non-string value 42
            json.dumps({"workpack_id": wp_id, "translations": [{"entry_id": e0["entry_id"], "en": 42}]}),
            # Empty translations list
            json.dumps({"workpack_id": wp_id, "translations": []}),
            # Duplicate entry_id
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "translations": [
                        {"entry_id": e0["entry_id"], "en": "One"},
                        {"entry_id": e0["entry_id"], "en": "Two"},
                    ],
                }
            ),
        ]

        for idx, raw in enumerate(bad_payloads):
            rdir = tmp_path / f"bad_{idx}"
            rdir.mkdir()
            (rdir / f"{wp_id}.json").write_text(raw, encoding="utf-8")
            imp = import_responses(
                store=store,
                responses_dir=rdir,
                glossary=glossary,
                val_config=cfg.validation,
                promote_clean=True,
            )
            assert imp.entries_imported == 0, f"case {idx} must write zero entries"
            assert imp.rejected_packs >= 1
            assert imp.parse_errors
            status = store.conn.execute("SELECT status FROM workpacks WHERE workpack_id = ?", (wp_id,)).fetchone()[0]
            assert status == "OPEN"

        # Duplicate workpack across two files -> both rejected, zero writes
        dup_dir = tmp_path / "dup_wp"
        dup_dir.mkdir()
        valid_body = json.dumps(
            {
                "workpack_id": wp_id,
                "binding_sha256": wp_json["binding_sha256"],
                "translations": [
                    {"entry_id": e0["entry_id"], "en": "Potion"},
                    {"entry_id": e1["entry_id"], "en": "Mana Stone"},
                ],
            }
        )
        (dup_dir / "a.json").write_text(valid_body, encoding="utf-8")
        (dup_dir / "b.json").write_text(valid_body, encoding="utf-8")
        imp_dup = import_responses(
            store=store, responses_dir=dup_dir, glossary=glossary, val_config=cfg.validation
        )
        assert imp_dup.entries_imported == 0
        assert imp_dup.rejected_packs == 2
        assert len(imp_dup.parse_errors) == 2

        # Cross-pack target entry_id collision across two generations -> BOTH packs rejected, zero writes
        split2 = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
        )
        wp2_id = split2.workpack_ids[0]
        assert wp2_id != wp_id
        wp2_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp2_id}.workpack.json").read_text(encoding="utf-8")
        )
        coll_dir = tmp_path / "coll_dir"
        coll_dir.mkdir()
        (coll_dir / f"{wp_id}.json").write_text(valid_body, encoding="utf-8")
        (coll_dir / f"{wp2_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp2_id,
                    "binding_sha256": wp2_json["binding_sha256"],
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"Alt {i}"}
                        for i, e in enumerate(wp2_json["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        imp_coll = import_responses(
            store=store, responses_dir=coll_dir, glossary=glossary, val_config=cfg.validation
        )
        assert imp_coll.entries_imported == 0
        assert imp_coll.rejected_packs == 2
        assert any("Cross-pack target entry_id collision" in e for e in imp_coll.parse_errors)

        # Partial import: require_complete_packs=True rejects with zero writes; False imports & marks IMPORTED (not VALIDATED)
        part_dir = tmp_path / "part_dir"
        part_dir.mkdir()
        (part_dir / f"{wp2_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp2_id,
                    "binding_sha256": wp2_json["binding_sha256"],
                    "translations": [{"entry_id": wp2_json["entries"][0]["entry_id"], "en": "Healing Potion"}],
                }
            ),
            encoding="utf-8",
        )
        imp_strict = import_responses(
            store=store,
            responses_dir=part_dir,
            glossary=glossary,
            val_config=cfg.validation,
            require_complete_packs=True,
        )
        assert imp_strict.entries_imported == 0
        assert imp_strict.partial_packs == 1
        assert imp_strict.parse_errors

        imp_partial = import_responses(
            store=store,
            responses_dir=part_dir,
            glossary=glossary,
            val_config=cfg.validation,
            require_complete_packs=False,
        )
        assert imp_partial.entries_imported >= 1
        assert imp_partial.partial_packs == 1
        wp2_status = store.conn.execute("SELECT status FROM workpacks WHERE workpack_id = ?", (wp2_id,)).fetchone()[0]
        assert wp2_status == "IMPORTED"


# ---------------------------------------------------------------------------
# 3. Generation uniqueness, 0-workpack split/run, format_workpack_id & drift
# ---------------------------------------------------------------------------


def test_generation_ids_history_zero_split_and_drift_revalidation(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # format_workpack_id preserves _{uid} even with long unit stem
    long_id = format_workpack_id(
        "HomeScreen",
        "VeryLongCollabCharacterVariantNameExceedingSixtyCharacters_ExtraSuffix",
        103601,
        batch_index=1,
        generation_id="g0001",
        binding_sha256="a" * 64,
    )
    assert "_103601_p01_g0001_" in long_id

    cfg, store, glossary, derived_db, tl_root = _setup_v2_workspace(synthetic_env)
    with store:
        s1 = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
        )
        s2 = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            categories=["Items"],
        )
        assert s1.generation_id == "g0001"
        assert s2.generation_id == "g0002"
        assert s1.workpack_ids[0] != s2.workpack_ids[0]
        assert (cfg.workpack_dir / "workpacks" / "generations" / "MANIFEST_g0001.json").is_file()
        assert (cfg.workpack_dir / "workpacks" / "generations" / "MANIFEST_g0002.json").is_file()
        assert load_workpack_binding(store.conn, s1.workpack_ids[0]) is not None
        assert load_workpack_binding(store.conn, s2.workpack_ids[0]) is not None
        assert store.conn.execute("SELECT COUNT(*) FROM workpacks").fetchone()[0] == 2

        # 0-workpack split updates MANIFEST.json and meta['workpack_latest_generation'] cleanly
        s0 = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=glossary,
            split_config=cfg.split,
            statuses=["FLAGGED"],
            categories=["Items"],
        )
        assert s0.workpacks_created == 0
        assert s0.generation_id == "g0003"
        latest_meta = load_latest_generation_meta(store.conn)
        assert latest_meta is not None and latest_meta["generation_id"] == "g0003"
        assert latest_meta["workpack_ids"] == []
        manifest0 = json.loads((cfg.workpack_dir / "workpacks" / "MANIFEST.json").read_text(encoding="utf-8"))
        assert manifest0["workpack_count"] == 0 and manifest0["workpacks"] == []

        # Prior translation drift: importing s2 cleanly blocks replaying s1 over newer REVIEWED row
        wp2_id = s2.workpack_ids[0]
        wp2_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp2_id}.workpack.json").read_text(encoding="utf-8")
        )
        r_ok = tmp_path / "r_ok"
        r_ok.mkdir()
        (r_ok / f"{wp2_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp2_id,
                    "binding_sha256": wp2_json["binding_sha256"],
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"Item {i}"}
                        for i, e in enumerate(wp2_json["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        imp2 = import_responses(
            store=store, responses_dir=r_ok, glossary=glossary, val_config=cfg.validation, promote_clean=True
        )
        assert imp2.entries_passed == len(wp2_json["entries"])

        wp1_id = s1.workpack_ids[0]
        wp1_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp1_id}.workpack.json").read_text(encoding="utf-8")
        )
        r_old = tmp_path / "r_old"
        r_old.mkdir()
        (r_old / f"{wp1_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp1_id,
                    "binding_sha256": wp1_json["binding_sha256"],
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"Stale Old {i}"}
                        for i, e in enumerate(wp1_json["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        imp_old = import_responses(
            store=store, responses_dir=r_old, glossary=glossary, val_config=cfg.validation, promote_clean=True
        )
        assert imp_old.entries_imported == 0
        assert imp_old.drift_rejections and imp_old.parse_errors

        # Source drift: mutate live entry source_sha256 -> import rejected, validate preserves FLAGGED/STALE/APPROVED
        target_eid = wp2_json["entries"][0]["entry_id"]
        old_sha = wp2_json["entries"][0]["source_sha256"]
        new_sha = sha256_text("mutated_jp_source")
        store.conn.execute(
            "UPDATE entries SET source_sha256 = ? WHERE entry_id = ?", (new_sha, target_eid)
        )
        # Put one drifted FLAGGED, one drifted STALE, and one APPROVED row
        store.conn.execute(
            "UPDATE translations SET status = 'FLAGGED', source_sha256 = ? WHERE entry_id = ?",
            (old_sha, target_eid),
        )
        stale_eid = wp2_json["entries"][1]["entry_id"]
        stale_old_sha = wp2_json["entries"][1]["source_sha256"]
        store.conn.execute(
            "UPDATE entries SET source_sha256 = ? WHERE entry_id = ?", (new_sha, stale_eid)
        )
        store.conn.execute(
            "UPDATE translations SET status = 'STALE', source_sha256 = ? WHERE entry_id = ?",
            (stale_old_sha, stale_eid),
        )
        approved_eid = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE category = 'Character' LIMIT 1"
        ).fetchone()
        store.upsert_translation(
            entry_id=str(approved_eid["entry_id"]),
            source_sha256=str(approved_eid["source_sha256"]),
            en_text="Approved Text",
            status="APPROVED",
            origin="web_ai",
            commit=True,
        )
        store.conn.commit()

    # Run CLI validate across FLAGGED, STALE, APPROVED
    rc_val = cli.main(
        [
            "--json",
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "validate",
            "--status",
            "FLAGGED,STALE,APPROVED",
        ]
    )
    val_out = json.loads(capsys.readouterr().out)
    assert rc_val == 5  # drifted FLAGGED and STALE remain flagged
    assert val_out["checked"] == 3

    with WorkspaceStore(cfg.workspace_db_path) as store:
        r_flg = store.conn.execute(
            "SELECT status, source_sha256 FROM translations WHERE entry_id = ?", (target_eid,)
        ).fetchone()
        assert r_flg["status"] == "FLAGGED" and r_flg["source_sha256"] == old_sha

        r_stl = store.conn.execute(
            "SELECT status, source_sha256 FROM translations WHERE entry_id = ?", (stale_eid,)
        ).fetchone()
        assert r_stl["status"] == "STALE" and r_stl["source_sha256"] == stale_old_sha

        r_app = store.conn.execute(
            "SELECT status, en_text FROM translations WHERE entry_id = ?", (str(approved_eid["entry_id"]),)
        ).fetchone()
        assert r_app["status"] == "APPROVED" and r_app["en_text"] == "Approved Text"


# ---------------------------------------------------------------------------
# 4. Finish / run gating (P1 #8) & CLI budget fail-closed validation
# ---------------------------------------------------------------------------


def test_finish_and_run_non_partial_gating_and_budget_cli_validation(
    synthetic_env, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, derived_db, tl_root = synthetic_env
    with WorkspaceStore(cfg.workspace_db_path) as store:
        prep = run_full_pipeline(cfg=cfg, store=store, backend_name="prepare", categories=["Items"])
        wp_id = prep["split"]["workpack_ids"][0]
        wp_json = json.loads(
            (cfg.workpack_dir / "workpacks" / "Items" / f"{wp_id}.workpack.json").read_text(encoding="utf-8")
        )
        resp_dir = cfg.workpack_dir / "responses"

        # 1. Empty responses/ blocks finish before export
        with pytest.raises(RuntimeError):
            run_finish_pipeline(cfg=cfg, store=store, categories=["Items"], apply_to_tl=False)
        assert not (cfg.staging_dir / "0_MasterDB" / "Items.txt").exists()

        # 2. Invalid JSON blocks finish
        (resp_dir / f"{wp_id}.json").write_text("{broken json", encoding="utf-8")
        with pytest.raises(RuntimeError):
            run_finish_pipeline(cfg=cfg, store=store, categories=["Items"], apply_to_tl=False)
        assert not (cfg.staging_dir / "0_MasterDB" / "Items.txt").exists()

        # 3. Partial response blocks finish with ZERO DB writes
        (resp_dir / f"{wp_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "binding_sha256": wp_json["binding_sha256"],
                    "translations": [{"entry_id": wp_json["entries"][0]["entry_id"], "en": "Only One"}],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError):
            run_finish_pipeline(cfg=cfg, store=store, categories=["Items"], apply_to_tl=False)
        assert store.conn.execute("SELECT COUNT(*) FROM translations WHERE origin = 'web_ai'").fetchone()[0] == 0

        # 4. Tampered MANIFEST.json (omitted generation_id) must NOT bypass DB generation check
        manifest_path = cfg.workpack_dir / "workpacks" / "MANIFEST.json"
        orig_manifest_text = manifest_path.read_text(encoding="utf-8")
        tampered = json.loads(orig_manifest_text)
        tampered.pop("generation_id", None)
        manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
        (resp_dir / f"{wp_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": wp_id,
                    "binding_sha256": wp_json["binding_sha256"],
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"Clean Item {i}"}
                        for i, e in enumerate(wp_json["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="generation_id"):
            run_finish_pipeline(cfg=cfg, store=store, categories=["Items"], apply_to_tl=False)
        manifest_path.write_text(orig_manifest_text, encoding="utf-8")

        # 5. Complete clean response succeeds and stages output
        fin = run_finish_pipeline(cfg=cfg, store=store, categories=["Items"], apply_to_tl=False)
        assert fin["import"]["entries_passed"] == len(wp_json["entries"])
        assert (cfg.staging_dir / "0_MasterDB" / "Items.txt").is_file()

        # 5b. CLI import --latest-generation ignores stale older response files cleanly
        char_split = split_workpacks(
            store=store,
            workpack_dir=cfg.workpack_dir,
            glossary=load_and_sync_glossary(store, priconne_tl_root=tl_root),
            split_config=cfg.split,
            categories=["Character"],
            limit=1,
        )
        c_wp_id = char_split.workpack_ids[0]
        c_wp_obj = json.loads(
            (cfg.workpack_dir / "workpacks" / "Character" / f"{c_wp_id}.workpack.json").read_text(encoding="utf-8")
        )
        # Keep old VALIDATED Items response in resp_dir alongside new Character response
        (resp_dir / f"{c_wp_id}.json").write_text(
            json.dumps(
                {
                    "workpack_id": c_wp_id,
                    "binding_sha256": c_wp_obj["binding_sha256"],
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"Char {i}"}
                        for i, e in enumerate(c_wp_obj["entries"])
                    ],
                }
            ),
            encoding="utf-8",
        )

    rc_latest = cli.main(
        [
            "--json",
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(cfg.workspace_db_path),
            "import",
            "--responses-dir",
            str(resp_dir),
            "--latest-generation",
            "--require-complete",
        ]
    )
    latest_out = json.loads(capsys.readouterr().out)
    assert rc_latest == 0
    assert latest_out["files_processed"] == 1
    assert latest_out["parse_errors"] == []

    with WorkspaceStore(cfg.workspace_db_path) as store:
        # 6. 0-workpack run_full_pipeline (all Items already translated) completes without UnboundLocalError
        res_zero = run_full_pipeline(
            cfg=cfg, store=store, backend_name="agent-cli", categories=["Items"], apply_to_tl=False
        )
        assert res_zero["split"]["workpacks_created"] == 0
        assert res_zero["translate"] is None and res_zero["import"] is None

    # 7. --max-terms 0, --max-entries 0, and --limit 0 fail closed on CLI v2
    for flag in ("--max-terms", "--max-entries", "--limit"):
        rc = cli.main(
            [
                "--json",
                "--derived-db",
                str(derived_db),
                "--tl-root",
                str(tl_root),
                "--workspace-db",
                str(cfg.workspace_db_path),
                "split",
                flag,
                "0",
            ]
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["error"] == "ValueError"


# ---------------------------------------------------------------------------
# 5. v3 Lifecycle, RT-03 Reservation, RT-04 Batching, Env-Init & Contract §5/§7
# ---------------------------------------------------------------------------


def test_v3_snapshot_bound_lifecycle_reservation_batching_env_and_contract_conformance(
    synthetic_env, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MIMI_WORKPACK_DIR", raising=False)
    cfg, derived_db, tl_root = synthetic_env

    # Add legacy contradictory rules to synthetic PriconneRe-TL to verify v3 env-init strips them
    rules_src = tl_root / ".agent" / "rules"
    (rules_src / "02-desync-context-protocol.md").write_text("Consult character_voices in glossary.json\n", encoding="utf-8")
    (rules_src / "03-fan-tl-style-and-honorifics.md").write_text("Check docs/glossary/glossary.json\n", encoding="utf-8")
    (rules_src / "04-character-voices.md").write_text("# Voice rules\n", encoding="utf-8")

    # Add an extra item containing multiple v3 glossary terms to exercise RT-04 max_terms_per_batch splitting
    conn = sqlite3.connect(str(derived_db))
    try:
        conn.executemany(
            "INSERT INTO item_data(item_id, description, item_name) VALUES (?,?,?)",
            [
                (10, "\u7279\u6b8a\u7528\u8a9e00\u3068\u7279\u6b8a\u7528\u8a9e01", "\u30ad\u30e7\u30a6\u30ab"),
                (11, "\u7279\u6b8a\u7528\u8a9e02\u3068\u7279\u6b8a\u7528\u8a9e03", "\u30df\u30e9"),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    v3_path = _write_v3_glossary(tmp_path / "glossary_v3.json", _make_v3_glossary_dict(extra_terms=5))
    v3_ws = tmp_path / "v3_data" / "mimi.db"
    v3_workpack_dir = tmp_path / "v3_workspace"
    v3_cfg = load_config(
        project_root=repo_root(),
        overrides={
            "derived_db_path": str(derived_db),
            "priconne_tl_root": str(tl_root),
            "glossary_path": str(v3_path),
            "glossary_profile": GLOSSARY_PROFILE_V3,
            "workspace_db_path": str(v3_ws),
            "workpack_dir": str(v3_workpack_dir),
            "reports_dir": str(tmp_path / "v3_reports"),
        },
    )
    snap = load_glossary_v3(v3_path)

    # Step 1: extract (v3)
    with WorkspaceStore(v3_ws) as store:
        ext = extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=v3_cfg.extraction_schema_path,
            glossary=snap,
            reports_dir=v3_cfg.reports_dir,
            glossary_path=v3_path,
        )
        assert ext.glossary_profile == GLOSSARY_PROFILE_V3
        assert store.conn.execute("SELECT COUNT(*) FROM glossary_terms").fetchone()[0] == 0

    # Pre-seed stale v2 artifacts in v3_workpack_dir to prove v3 env-init cleans them
    (v3_workpack_dir / "glossary").mkdir(parents=True, exist_ok=True)
    (v3_workpack_dir / "glossary" / "glossary.json").write_text("{}", encoding="utf-8")
    (v3_workpack_dir / "glossary" / "character_voices.json").write_text("{}", encoding="utf-8")
    (v3_workpack_dir / "rules").mkdir(parents=True, exist_ok=True)
    (v3_workpack_dir / "rules" / "04-character-voices.md").write_text("stale", encoding="utf-8")
    (v3_workpack_dir / "rules" / "02-desync-context-protocol.md").write_text("stale", encoding="utf-8")

    before_env_sha = sha256_file(v3_ws)
    # Step 2: env-init (v3) via CLI -> DB-write-free, zero full glossary, zero voice/v2 rules
    env_cfg_path = tmp_path / "v3_cli_cfg.json"
    env_cfg_path.write_text(json.dumps({"workpack_dir": str(v3_workpack_dir)}), encoding="utf-8")
    rc_env = cli.main(
        [
            "--json",
            "--config",
            str(env_cfg_path),
            "--glossary-profile",
            GLOSSARY_PROFILE_V3,
            "--glossary-path",
            str(v3_path),
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(v3_ws),
            "env-init",
        ]
    )
    env_out = json.loads(capsys.readouterr().out)
    assert rc_env == 0
    assert sha256_file(v3_ws) == before_env_sha
    assert env_out["full_glossary_copied"] is False
    assert env_out["voice_profiles"] == 0
    assert env_out["rules_copied"] == ["01-xunity-syntax.md"]
    assert not (v3_workpack_dir / "glossary" / "glossary.json").exists()
    assert not (v3_workpack_dir / "glossary" / "character_voices.json").exists()
    assert not (v3_workpack_dir / "rules" / "04-character-voices.md").exists()
    assert not (v3_workpack_dir / "rules" / "02-desync-context-protocol.md").exists()
    assert not (v3_workpack_dir / "rules" / "03-fan-tl-style-and-honorifics.md").exists()
    snap_meta = json.loads((v3_workpack_dir / "glossary" / "SNAPSHOT_META.json").read_text(encoding="utf-8"))
    assert snap_meta["glossary_sha256"] == snap.sha256 and snap_meta["full_glossary_omitted"] is True

    # Cross-profile isolation: v2 split on v3 workspace -> exit 4, zero DB byte mutation
    rc_v2_on_v3 = cli.main(
        [
            "--json",
            "--derived-db",
            str(derived_db),
            "--tl-root",
            str(tl_root),
            "--workspace-db",
            str(v3_ws),
            "split",
        ]
    )
    out_v2_on_v3 = json.loads(capsys.readouterr().out)
    assert rc_v2_on_v3 == 4 and out_v2_on_v3["error"] == "GLOSSARY_PROFILE_ERROR"
    assert sha256_file(v3_ws) == before_env_sha

    # Step 3: split (v3) with max_terms_per_batch=2 -> verifies RT-03 reservation & RT-04 bounded re-batching
    with WorkspaceStore(v3_ws) as store:
        # Inject an already-translated sibling on item 10 so sibling_en is attached while raw context_sha256 still matches!
        item10_name = store.conn.execute(
            "SELECT entry_id, source_sha256 FROM entries WHERE source_table='item_data' AND record_key='item_id=10' AND field_path='item_name'"
        ).fetchone()
        assert item10_name is not None
        store.upsert_translation(
            entry_id=str(item10_name["entry_id"]),
            source_sha256=str(item10_name["source_sha256"]),
            en_text="Kyouka Token",
            status="REVIEWED",
            origin="web_ai",
            commit=True,
        )

        # Check Character + Items split: unit_data.unit_name for Kyouka is RT-03 reserved!
        res_char = split_workpacks(
            store=store,
            workpack_dir=v3_workpack_dir,
            glossary=snap,
            split_config=SplitConfig(max_entries_per_batch=80, max_jp_chars_per_batch=6000, max_terms_per_batch=2),
            categories=["Character", "Items"],
        )
        assert res_char.skipped_reserved_name_entries > 0
        assert res_char.glossary_profile == GLOSSARY_PROFILE_V3
        assert store.conn.execute("SELECT COUNT(*) FROM glossary_terms").fetchone()[0] == 0

        # Verify reserved entry_ids never appear in any .workpack.json or linked_entries_json,
        # and glossary_v3_name/voice_summary/speaker_profile are stripped.
        reserved_eids = {
            str(r["entry_id"])
            for r in store.conn.execute("SELECT entry_id, context_json FROM entries").fetchall()
            if json.loads(str(r["context_json"])).get("glossary_v3_name", {}).get("reserved_from_llm_workpack") is True
        }
        assert len(reserved_eids) > 0
        for wp_id in res_char.workpack_ids:
            row = store.conn.execute("SELECT json_path, prompt_path FROM workpacks WHERE workpack_id = ?", (wp_id,)).fetchone()
            wp_obj = json.loads(Path(row["json_path"]).read_text(encoding="utf-8"))
            prompt_txt = Path(row["prompt_path"]).read_text(encoding="utf-8")
            assert wp_obj["speaker_profile"] is None
            assert "Character Voice Profile" not in prompt_txt
            assert wp_obj["binding_sha256"] in prompt_txt
            for e in wp_obj["entries"]:
                assert e["entry_id"] not in reserved_eids
                assert "glossary_v3_name" not in e["context"]
                assert "voice_summary" not in e["context"]
                assert "speaker_profile" not in e["context"]
            for wi in store.conn.execute(
                "SELECT linked_entries_json FROM workpack_items WHERE workpack_id = ?", (wp_id,)
            ).fetchall():
                for lk in json.loads(str(wi["linked_entries_json"])):
                    assert lk["entry_id"] not in reserved_eids

        # Pick an Items workpack (which has item 10/11 bounded re-batching with max_terms_per_batch=2)
        items_wps = [w for w in res_char.workpack_ids if w.startswith("items_")]
        assert len(items_wps) >= 2  # split cleanly under max_terms_per_batch=2 without truncation
        target_wp = items_wps[0]
        target_row = store.conn.execute("SELECT json_path FROM workpacks WHERE workpack_id = ?", (target_wp,)).fetchone()
        target_obj = json.loads(Path(target_row["json_path"]).read_text(encoding="utf-8"))

        # Contract §7 token-free-session-mismatch: plain token-free reply ("I left.") with wrong binding_sha256 -> ZERO writes
        mismatch_dir = tmp_path / "v3_mismatch"
        mismatch_dir.mkdir()
        (mismatch_dir / f"{target_wp}.json").write_text(
            json.dumps(
                {
                    "workpack_id": target_wp,
                    "binding_sha256": "0" * 64,
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"I left item {idx}."}
                        for idx, e in enumerate(target_obj["entries"], 1)
                    ],
                }
            ),
            encoding="utf-8",
        )
        imp_mis = import_responses(
            store=store, responses_dir=mismatch_dir, glossary=snap, val_config=v3_cfg.validation
        )
        assert imp_mis.entries_imported == 0
        assert imp_mis.drift_rejections and imp_mis.parse_errors

        # Contract §7 snapshot-drift: modified glossary (new sha256) invalidates previously issued workpack -> ZERO writes
        drifted_data = _make_v3_glossary_dict(extra_terms=5, updated_at="2026-12-20")
        drifted_snap = load_glossary_v3(_write_v3_glossary(tmp_path / "glossary_v3_drift.json", drifted_data))
        ok_dir = tmp_path / "v3_ok"
        ok_dir.mkdir()
        (ok_dir / f"{target_wp}.json").write_text(
            json.dumps(
                {
                    "workpack_id": target_wp,
                    "binding_sha256": target_obj["binding_sha256"],
                    "translations": [
                        {"entry_id": e["entry_id"], "en": f"I left item {idx}."}
                        for idx, e in enumerate(target_obj["entries"], 1)
                    ],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(GlossaryProfileError):
            import_responses(
                store=store, responses_dir=ok_dir, glossary=drifted_snap, val_config=v3_cfg.validation
            )

        # Clean v3 import succeeds even when sibling_en was injected in prompt context (raw-DB context_sha256 parity!)
        imp_ok = import_responses(
            store=store,
            responses_dir=ok_dir,
            glossary=snap,
            val_config=v3_cfg.validation,
            promote_clean=True,
        )
        assert imp_ok.parse_errors == []
        assert imp_ok.entries_passed == len(target_obj["entries"])

        # Contract §7 snapshot-drift after re-extract with drifted glossary -> old OPEN workpack invalidated with ZERO writes
        second_wp = items_wps[1]
        second_row = store.conn.execute("SELECT json_path FROM workpacks WHERE workpack_id = ?", (second_wp,)).fetchone()
        second_obj = json.loads(Path(second_row["json_path"]).read_text(encoding="utf-8"))
        second_dir = tmp_path / "v3_second_drift"
        second_dir.mkdir()
        (second_dir / f"{second_wp}.json").write_text(
            json.dumps(
                {
                    "workpack_id": second_wp,
                    "binding_sha256": second_obj["binding_sha256"],
                    "translations": [{"entry_id": e["entry_id"], "en": "I left."} for e in second_obj["entries"]],
                }
            ),
            encoding="utf-8",
        )
        extract_derived_db(
            store=store,
            derived_db_path=derived_db,
            schema_path=v3_cfg.extraction_schema_path,
            glossary=drifted_snap,
            reports_dir=v3_cfg.reports_dir,
            glossary_path=tmp_path / "glossary_v3_drift.json",
        )
        imp_drift = import_responses(
            store=store,
            responses_dir=second_dir,
            glossary=drifted_snap,
            val_config=v3_cfg.validation,
            promote_clean=True,
        )
        assert imp_drift.entries_imported == 0
        assert imp_drift.drift_rejections and imp_drift.parse_errors

        # Tampered last_snapshot_id on a reserved active row fails closed with GlossaryV3Error("snapshot_mismatch")
        any_reserved = next(iter(reserved_eids))
        other_snapshot = store.conn.execute(
            "SELECT snapshot_id FROM snapshots WHERE snapshot_id != "
            "(SELECT last_snapshot_id FROM entries WHERE entry_id = ?) ORDER BY snapshot_id LIMIT 1",
            (any_reserved,),
        ).fetchone()
        assert other_snapshot is not None
        store.conn.execute(
            "UPDATE entries SET last_snapshot_id = ? WHERE entry_id = ?", (other_snapshot[0], any_reserved)
        )
        with pytest.raises(GlossaryV3Error) as exc_info:
            split_workpacks(
                store=store,
                workpack_dir=v3_workpack_dir,
                glossary=drifted_snap,
                split_config=v3_cfg.split,
                categories=["Character"],
            )
        assert exc_info.value.code == "snapshot_mismatch"

    # Contract §5 wrap-normalized TL_NOTE_LEAK & raw/normalized XU003 floor
    sample_entry = {
        "entry_id": "v3_val_1",
        "category": "HomeScreen",
        "decoded_jp": "\u30c6\u30b9\u30c8",
        "source_sha256": sha256_text("\u30c6\u30b9\u30c8"),
        "placeholders_json": "[]",
        "tags_json": "[]",
    }
    for bad_tl in ("Hello TL\nNote: extra", "Hello TL\\nNote: extra"):
        res = validate_translation(
            entry=sample_entry, en_text=bad_tl, glossary=snap, val_config=v3_cfg.validation
        )
        assert not res.ok and any(f.code == "TL_NOTE_LEAK" for f in res.errors)

    for leak in ("[[G_F_1001]]", "unclosed [[G_ token", "bare G_F_1001 here", "after\\nG_F_1001", "G_F_\uff19\uff10\uff10\uff11"):
        res = validate_translation(
            entry=sample_entry, en_text=leak, glossary=snap, val_config=v3_cfg.validation
        )
        assert not res.ok and any(f.code == "XU003_TOKEN_LEAK" for f in res.errors), f"Missed leak: {leak!r}"

    # Kelvin sign U+212A (G_K_9001) must NOT match ASCII [A-Za-z]+ (Contract §5)
    kelvin = validate_translation(
        entry=sample_entry,
        en_text="G_\u212a_9001 stays clear",
        glossary=snap,
        val_config=v3_cfg.validation,
    )
    assert kelvin.ok is True
