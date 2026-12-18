"""End-to-end $0-budget pipeline orchestrator for Leave-it-to-Mimi."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mimi.audit.auditor import audit_priconnere_tl
from mimi.audit.reporter import write_audit_reports
from mimi.config import MimiConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.extractor import extract_derived_db
from mimi.extract.glossary_sync import (
    load_and_sync_glossary,
    require_v2_runtime_profile,
    require_v2_workspace_snapshot,
)
from mimi.workpack.env_builder import build_translation_environment
from mimi.workpack.importer import import_responses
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
) -> dict[str, Any]:
    """Execute extract -> index -> seed -> split -> env-init -> [agent-cli -> import/repair -> export -> audit]."""
    require_v2_runtime_profile(cfg.glossary_profile, operation="run_full_pipeline")
    require_v2_workspace_snapshot(store, operation="run_full_pipeline")
    results: dict[str, Any] = {"backend": backend_name}

    # 1. Sync glossary & extract derived DB
    glossary = load_and_sync_glossary(
        store,
        glossary_path=cfg.resolved_glossary_path,
        profile=cfg.glossary_profile,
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
        seed_res = seed_from_corpus(store)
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
    backend = _make_backend(backend_name, cfg)
    tr_res = backend.translate_workpacks(
        workpack_dir=cfg.workpack_dir,
        workpack_ids=split_res.workpack_ids,
    )
    results["translate"] = tr_res.to_dict()

    origin = "agent_auto"
    imp_res = import_responses(
        store=store,
        responses_dir=cfg.workpack_dir / "responses",
        glossary=glossary,
        val_config=cfg.validation,
        origin=origin,
        promote_clean=True,
    )
    results["import"] = imp_res.to_dict()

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
        imp_res = import_responses(
            store=store,
            responses_dir=cfg.workpack_dir / "responses",
            glossary=glossary,
            val_config=cfg.validation,
            origin=origin,
            promote_clean=True,
        )
        repair_rounds.append(
            {
                "round": rnd,
                "split": rep_split.to_dict(),
                "translate": rep_tr.to_dict(),
                "import": imp_res.to_dict(),
            }
        )
    if repair_rounds:
        results["repair_rounds"] = repair_rounds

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
) -> dict[str, Any]:
    """One-click finish after parallel Web AI sessions: import -> export -> audit."""
    require_v2_runtime_profile(cfg.glossary_profile, operation="run_finish_pipeline")
    require_v2_workspace_snapshot(store, operation="run_finish_pipeline")
    glossary = load_and_sync_glossary(
        store,
        glossary_path=cfg.resolved_glossary_path,
        profile=cfg.glossary_profile,
    )
    resp_dir = responses_dir or (cfg.workpack_dir / "responses")
    imp_res = import_responses(
        store=store,
        responses_dir=resp_dir,
        glossary=glossary,
        val_config=cfg.validation,
        origin="web_ai",
        promote_clean=True,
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
