"""End-to-end $0-budget pipeline orchestrator for Leave-it-to-Mimi."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mimi.audit.auditor import audit_priconnere_tl
from mimi.audit.reporter import write_audit_reports
from mimi.config import GLOSSARY_PROFILE_V3, MimiConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import (
    GlossaryBundle,
    load_and_sync_glossary,
    require_v2_workspace_snapshot,
    require_workspace_snapshot_profile,
    validate_glossary_profile,
)
from mimi.extract.glossary_v3 import GlossarySnapshot, load_glossary_v3
from mimi.workpack.binding import load_latest_generation_meta, parse_json_unique_object
from mimi.workpack.env_builder import build_translation_environment
from mimi.workpack.importer import ImportResult, import_responses
from mimi.workpack.splitter import split_workpacks
from mimi.xuat.exporter import export_translations
from mimi.xuat.indexer import index_priconnere_tl
from mimi.xuat.seeder import seed_from_corpus

from .backends import AgentCLIBackend, PrepareOnlyBackend, TranslatorBackend


def _make_backend(name: str, cfg: MimiConfig) -> TranslatorBackend:
    low = name.lower()
    if low == "agent-cli":
        return AgentCLIBackend(cfg.runner)
    if low == "prepare":
        return PrepareOnlyBackend()
    raise ValueError(f"Unsupported backend: {name} (allowed: prepare, agent-cli)")


def run_full_pipeline(
    *,
    cfg: MimiConfig,
    store: WorkspaceStore,
    backend_name: str = "prepare",
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    limit: int | None = None,
    apply_to_tl: bool = False,
    retire_duplicates: str = "none",
    copy_snapshot: bool = False,
    include_skill_action_regex: bool = False,
    preloaded_v3_snapshot: GlossarySnapshot | None = None,
) -> dict[str, Any]:
    """Execute extract -> index -> seed -> split -> env-init -> [agent-cli -> import/repair -> export -> audit]."""
    validated_profile = validate_glossary_profile(cfg.glossary_profile)
    is_v3 = validated_profile == GLOSSARY_PROFILE_V3
    results: dict[str, Any] = {"backend": backend_name}

    # 1. Profile check, load glossary (no glossary_terms writes under v3) & extract derived DB
    glossary: GlossaryBundle | GlossarySnapshot
    if is_v3:
        require_workspace_snapshot_profile(
            store,
            expected_profile=GLOSSARY_PROFILE_V3,
            operation="run_full_pipeline",
            expected_glossary_sha256=None,
            require_snapshot=False,
        )
        v3_snap = (
            preloaded_v3_snapshot
            if preloaded_v3_snapshot is not None
            else load_glossary_v3(cfg.resolved_glossary_path)
        )
        glossary = v3_snap
        ext_res = extract_derived_db(
            store=store,
            derived_db_path=cfg.derived_db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=v3_snap,
            ref_master_db_path=cfg.ref_master_db_path,
            reports_dir=cfg.reports_dir,
            copy_snapshot=copy_snapshot,
            glossary_path=cfg.resolved_glossary_path,
        )
    else:
        require_v2_workspace_snapshot(store, operation="run_full_pipeline")
        v3_snap = None
        glossary = load_and_sync_glossary(
            store,
            glossary_path=cfg.resolved_glossary_path,
            profile=validated_profile,
        )
        ext_res = extract_derived_db(
            store=store,
            derived_db_path=cfg.derived_db_path,
            schema_path=cfg.extraction_schema_path,
            glossary=glossary,
            ref_master_db_path=cfg.ref_master_db_path,
            reports_dir=cfg.reports_dir,
            copy_snapshot=copy_snapshot,
        )
    results["extract"] = ext_res.to_dict()

    # 2. Index PriconneRe-TL & seed
    if cfg.tl_text_dir.is_dir():
        idx_res = index_priconnere_tl(
            store=store,
            tl_text_dir=cfg.tl_text_dir,
            tl_config_ini=cfg.tl_config_ini,
        )
        results["index_tl"] = idx_res.to_dict()
        seed_res = seed_from_corpus(store, glossary=v3_snap)
        results["seed"] = seed_res.to_dict()

    # 3. Split deduplicated paired workpacks & build self-contained workspace
    split_res = split_workpacks(
        store=store,
        workpack_dir=cfg.workpack_dir,
        glossary=glossary,
        split_config=cfg.split,
        categories=categories,
        unit_ids=unit_ids,
        limit=limit,
        pattern_rules_path=cfg.pattern_rules_path,
        clean_stale=True,
        include_skill_action_regex=include_skill_action_regex,
        include_skill_action_literals=cfg.include_skill_action_literals,
    )
    results["split"] = split_res.to_dict()
    results["env"] = build_translation_environment(
        workpack_dir=cfg.workpack_dir,
        priconne_tl_root=cfg.priconne_tl_root,
        glossary=glossary,
    )

    if backend_name == "prepare":
        return results

    # 4. Local agent CLI execution + import + repair pass
    imp_res: ImportResult | None = None
    if split_res.workpacks_created == 0:
        results["translate"] = None
        results["import"] = None
    else:
        backend = _make_backend(backend_name, cfg)
        tr_res = backend.translate_workpacks(
            workpack_dir=cfg.workpack_dir,
            workpack_ids=split_res.workpack_ids,
        )
        results["translate"] = tr_res.to_dict()
        if tr_res.errors:
            raise RuntimeError(f"Translation backend failed before import: {tr_res.errors}")

        origin = "agent_auto"
        expected_ids = set(split_res.workpack_ids)
        imp_res = import_responses(
            store=store,
            responses_dir=cfg.workpack_dir / "responses",
            glossary=glossary,
            val_config=cfg.validation,
            newline_strip=cfg.newline_strip,
            origin=origin,
            promote_clean=True,
            expected_packs=expected_ids,
            require_complete_packs=True,
        )
        results["import"] = imp_res.to_dict()
        if imp_res.parse_errors or imp_res.partial_packs:
            raise RuntimeError(
                f"Import blocked before repair/export (parse_errors={len(imp_res.parse_errors)}, "
                f"partial_packs={imp_res.partial_packs}): {imp_res.parse_errors[:3]}"
            )

        prev_wp_ids = list(split_res.workpack_ids)
        repair_rounds: list[dict[str, Any]] = []
        for rnd in range(1, cfg.runner.max_repair_rounds + 1):
            if imp_res.entries_flagged == 0:
                break
            rep_split = split_workpacks(
                store=store,
                workpack_dir=cfg.workpack_dir,
                glossary=glossary,
                split_config=cfg.split,
                statuses=["FLAGGED"],
                categories=categories,
                unit_ids=unit_ids,
                pattern_rules_path=cfg.pattern_rules_path,
                clean_stale=False,
                include_skill_action_regex=include_skill_action_regex,
                include_skill_action_literals=cfg.include_skill_action_literals,
                parent_workpack_ids=prev_wp_ids,
            )
            if rep_split.workpacks_created == 0:
                break
            for wp_id in rep_split.workpack_ids:
                old_resp = cfg.workpack_dir / "responses" / f"{wp_id}.json"
                if old_resp.is_file():
                    old_resp.unlink()
            rep_tr = backend.translate_workpacks(
                workpack_dir=cfg.workpack_dir,
                workpack_ids=rep_split.workpack_ids,
            )
            if rep_tr.errors:
                raise RuntimeError(f"Repair round {rnd} backend failed: {rep_tr.errors}")
            imp_res = import_responses(
                store=store,
                responses_dir=cfg.workpack_dir / "responses",
                glossary=glossary,
                val_config=cfg.validation,
                newline_strip=cfg.newline_strip,
                origin=origin,
                promote_clean=True,
                expected_packs=set(rep_split.workpack_ids),
                require_complete_packs=True,
            )
            repair_rounds.append(
                {
                    "round": rnd,
                    "split": rep_split.to_dict(),
                    "translate": rep_tr.to_dict(),
                    "import": imp_res.to_dict(),
                }
            )
            if imp_res.parse_errors or imp_res.partial_packs:
                raise RuntimeError(
                    f"Repair round {rnd} import failed (parse_errors={len(imp_res.parse_errors)}, "
                    f"partial_packs={imp_res.partial_packs}): {imp_res.parse_errors[:3]}"
                )
            prev_wp_ids = list(rep_split.workpack_ids)
        if repair_rounds:
            results["repair_rounds"] = repair_rounds

    if imp_res is not None and (
        imp_res.parse_errors
        or imp_res.partial_packs
        or imp_res.entries_flagged > 0
        or imp_res.entries_soft_flagged > 0
        or imp_res.entries_imported == 0
    ):
        raise RuntimeError(
            "Pipeline stopped before export due to incomplete, invalid, flagged, or soft-flagged import "
            f"(imported={imp_res.entries_imported}, flagged={imp_res.entries_flagged}, "
            f"soft_flagged={imp_res.entries_soft_flagged}, "
            f"partial_packs={imp_res.partial_packs}, parse_errors={len(imp_res.parse_errors)})"
        )

    # 5. Export (full 0_MasterDB/ tree on --apply; staged otherwise) & audit
    exp_res = export_translations(
        store=store,
        tl_root=cfg.priconne_tl_root,
        tl_text_dir=cfg.tl_text_dir,
        staging_dir=cfg.staging_dir,
        archive_dir=cfg.archive_dir,
        pattern_rules_path=cfg.pattern_rules_path,
        min_status="REVIEWED",
        categories=None if apply_to_tl else categories,
        unit_ids=None if apply_to_tl else unit_ids,
        apply_to_tl=apply_to_tl,
        stage=not apply_to_tl,
        retire_duplicates=retire_duplicates,
        include_skill_action_regex=include_skill_action_regex,
        include_skill_action_literals=cfg.include_skill_action_literals,
        newline_strip=cfg.newline_strip,
    )
    results["export"] = exp_res.to_dict()

    if cfg.tl_text_dir.is_dir():
        audit_rep = audit_priconnere_tl(
            tl_text_dir=cfg.tl_text_dir,
            glossary=glossary,
            val_config=cfg.validation,
            store=store,
        )
        jpath, mpath = write_audit_reports(audit_rep, cfg.reports_dir)
        results["audit"] = {
            "json_report": str(jpath),
            "md_report": str(mpath),
            "counts_by_severity": audit_rep.counts_by_severity,
        }

    return results


def run_finish_pipeline(
    *,
    cfg: MimiConfig,
    store: WorkspaceStore,
    responses_dir: Path | None = None,
    categories: list[str] | None = None,
    apply_to_tl: bool = False,
    retire_duplicates: str = "none",
    include_skill_action_regex: bool = False,
    preloaded_v3_snapshot: GlossarySnapshot | None = None,
) -> dict[str, Any]:
    """One-click finish after parallel Web AI sessions: import -> export -> audit."""
    validated_profile = validate_glossary_profile(cfg.glossary_profile)
    glossary: GlossaryBundle | GlossarySnapshot
    if validated_profile == GLOSSARY_PROFILE_V3:
        v3_snap = (
            preloaded_v3_snapshot
            if preloaded_v3_snapshot is not None
            else load_glossary_v3(cfg.resolved_glossary_path)
        )
        require_workspace_snapshot_profile(
            store,
            expected_profile=GLOSSARY_PROFILE_V3,
            operation="run_finish_pipeline",
            expected_glossary_sha256=v3_snap.sha256,
            require_snapshot=True,
        )
        glossary = v3_snap
    else:
        require_v2_workspace_snapshot(store, operation="run_finish_pipeline")
        glossary = load_and_sync_glossary(
            store,
            glossary_path=cfg.resolved_glossary_path,
            profile=validated_profile,
        )
    manifest_path = cfg.workpack_dir / "workpacks" / "MANIFEST.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Cannot run finish without MANIFEST.json: {manifest_path}")
    try:
        manifest = parse_json_unique_object(
            manifest_path.read_text(encoding="utf-8"), context="MANIFEST.json"
        )
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Invalid MANIFEST.json ({manifest_path}): {exc}") from exc
    if not isinstance(manifest, dict):
        raise RuntimeError(f"MANIFEST.json must be a JSON object: {manifest_path}")
    raw_wps = manifest.get("workpacks")
    if not isinstance(raw_wps, list) or not raw_wps:
        raise RuntimeError("MANIFEST.json contains no expected workpacks to finish")
    expected: set[str] = set()
    for idx, entry in enumerate(raw_wps):
        if not isinstance(entry, dict):
            raise RuntimeError(f"MANIFEST.json workpacks[{idx}] must be an object")
        wp_id = entry.get("workpack_id")
        if type(wp_id) is not str or not wp_id.strip():
            raise RuntimeError(f"MANIFEST.json workpacks[{idx}] missing non-empty string 'workpack_id'")
        clean_id = wp_id.strip()
        if clean_id in expected:
            raise RuntimeError(f"MANIFEST.json contains duplicate workpack_id {clean_id!r}")
        expected.add(clean_id)

    # Strict cross-check against DB latest generation (no fail-open when generation_id is omitted).
    latest_gen = load_latest_generation_meta(store.conn)
    if latest_gen is not None:
        manifest_gen = manifest.get("generation_id")
        if type(manifest_gen) is not str or manifest_gen != latest_gen["generation_id"]:
            raise RuntimeError(
                f"MANIFEST.json generation_id={manifest_gen!r} does not match workspace latest "
                f"generation {latest_gen['generation_id']!r}"
            )
        expected_db = set(latest_gen["workpack_ids"])
        if expected != expected_db:
            raise RuntimeError(
                "MANIFEST.json workpack_ids do not match workspace latest generation "
                f"(manifest={sorted(expected)}, db={sorted(expected_db)})"
            )

    resp_dir = responses_dir or (cfg.workpack_dir / "responses")
    imp_res = import_responses(
        store=store,
        responses_dir=resp_dir,
        glossary=glossary,
        val_config=cfg.validation,
        newline_strip=cfg.newline_strip,
        origin="web_ai",
        promote_clean=True,
        expected_packs=expected,
        require_complete_packs=True,
    )
    if (
        imp_res.parse_errors
        or imp_res.partial_packs
        or imp_res.entries_flagged > 0
        or imp_res.entries_soft_flagged > 0
        or imp_res.entries_imported == 0
    ):
        raise RuntimeError(
            "Finish blocked before export due to incomplete, invalid, drifted, flagged, or soft-flagged responses "
            f"(imported={imp_res.entries_imported}, flagged={imp_res.entries_flagged}, "
            f"soft_flagged={imp_res.entries_soft_flagged}, "
            f"partial_packs={imp_res.partial_packs}, parse_errors={imp_res.parse_errors[:3]})"
        )
    exp_res = export_translations(
        store=store,
        tl_root=cfg.priconne_tl_root,
        tl_text_dir=cfg.tl_text_dir,
        staging_dir=cfg.staging_dir,
        archive_dir=cfg.archive_dir,
        pattern_rules_path=cfg.pattern_rules_path,
        min_status="REVIEWED",
        categories=None if apply_to_tl else categories,
        apply_to_tl=apply_to_tl,
        stage=not apply_to_tl,
        retire_duplicates=retire_duplicates,
        include_skill_action_regex=include_skill_action_regex,
        include_skill_action_literals=cfg.include_skill_action_literals,
        newline_strip=cfg.newline_strip,
    )
    out: dict[str, Any] = {
        "import": imp_res.to_dict(),
        "export": exp_res.to_dict(),
    }
    if cfg.tl_text_dir.is_dir():
        audit_rep = audit_priconnere_tl(
            tl_text_dir=cfg.tl_text_dir,
            glossary=glossary,
            val_config=cfg.validation,
            store=store,
        )
        jpath, mpath = write_audit_reports(audit_rep, cfg.reports_dir)
        out["audit"] = {
            "json_report": str(jpath),
            "md_report": str(mpath),
            "counts_by_severity": audit_rep.counts_by_severity,
        }
    return out
