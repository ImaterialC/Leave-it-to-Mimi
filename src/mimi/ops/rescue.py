"""Zero-quota conflict rescue, literal materialization, export, and pending-pattern census."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import MimiConfig, NewlineStripConfig, load_config, strip_lhs_newlines
from mimi.db.readonly_snapshot import inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.global_masterdb import GLOBAL_MASTERDB_ORIGIN, validate_global_translation
from mimi.ops import manifest, wizard
from mimi.ops.protocol import lock
from mimi.skill.state import skill_state_path
from mimi.workpack.materialize import (
    MIMI_DETERMINISTIC_LITERAL_ORIGIN,
    V4_AUTHORITATIVE_ORIGINS,
    MaterializationContext,
    materialize_literals,
    materialize_v4_shadow_names,
    materialize_v4_unit_names,
    parse_v4_name_entry_meta,
    summarize_v4_key_name_constraints,
)
from mimi.workpack.validator import _detect_wire_echo_leak
from mimi.workpack.warning_review import delete_warning_ack
from mimi.xuat.boss_desc import format_boss_description_en, is_boss_description_group
from mimi.xuat.exporter import build_export_plans, export_translations
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import _row_authority_rank
from mimi.xuat.patterns import load_pattern_rules

RESCUE_SHARED_SYNC_ORIGIN = "mimi_shared_key_sync"
_DIGITS_RE = re.compile(r"[0-9０-９]+")
_QUOTED_SPAN_RE = re.compile(r"「[^「」\n]{2,24}」")
_LENTICULAR_SPAN_RE = re.compile(r"【[^【】\n]{2,24}】")


def _effective_ksha(row: dict[str, Any], nl_cfg: NewlineStripConfig) -> str:
    jp = str(row["decoded_jp"])
    if nl_cfg.should_strip_lhs(str(row["source_table"]), str(row["field_path"])):
        stripped = strip_lhs_newlines(jp)
        if stripped != jp:
            return compute_four_forms(stripped).trimmed_collapsed_sha
    return str(row.get("key_collapsed_sha") or "") or compute_four_forms(jp).trimmed_collapsed_sha


def _is_drifted(row: dict[str, Any]) -> bool:
    return str(row.get("tl_source_sha256") or "") != str(row["source_sha256"])


def _is_protected(row: dict[str, Any]) -> bool:
    en_val = str(row.get("en_text") or "").strip()
    if not en_val or _is_drifted(row):
        return False
    st = str(row.get("tl_status") or "")
    if st == "APPROVED":
        return True
    return str(row.get("tl_origin") or "") == "human" and st in ("REVIEWED", "DRAFT")


def _origin_priority(origin: str) -> int:
    if origin == "human":
        return 0
    if origin in V4_AUTHORITATIVE_ORIGINS:
        return 1
    if origin == GLOBAL_MASTERDB_ORIGIN:
        return 2
    if origin == MIMI_DETERMINISTIC_LITERAL_ORIGIN:
        return 3
    if origin == RESCUE_SHARED_SYNC_ORIGIN:
        return 4
    if origin.startswith("worker_"):
        return 5
    return 6


def _is_clean_candidate(row: dict[str, Any], en: str) -> bool:
    cleaned = en.strip()
    if not cleaned or "//" in cleaned or "%3D" in cleaned:
        return False
    if _detect_wire_echo_leak(str(row["decoded_jp"]), cleaned) is not None:
        return False
    return True


def _backup_sqlite(db_path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = db_path.with_name(f"{db_path.name}.pre_rescue_{stamp}.bak")
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(backup_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def _load_active_rows(
    store: WorkspaceStore, *, include_skill_action_literals: bool
) -> list[dict[str, Any]]:
    sa_filter = (
        ""
        if include_skill_action_literals
        else (
            "AND NOT (e.source_table = 'skill_action' "
            "AND e.field_path IN ('description', 'level_up_disp') "
            "AND e.export_mode != 'skill_action_regex')"
        )
    )
    return [
        dict(r)
        for r in store.conn.execute(
            f"""
            SELECT
                e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
                e.export_mode, e.decoded_jp, e.record_group_key, e.field_order,
                e.key_collapsed_sha, e.source_sha256, e.context_json, e.last_snapshot_id,
                e.placeholders_json, e.tags_json,
                t.en_text, t.status AS tl_status, t.source_sha256 AS tl_source_sha256,
                t.origin AS tl_origin, t.origin_ref AS tl_origin_ref
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
              {sa_filter}
            ORDER BY e.source_table, e.record_group_key, e.field_order, e.entry_id
            """
        ).fetchall()
    ]


def _pick_group_winner(
    full_grp: list[dict[str, Any]],
    eligible: list[dict[str, Any]],
    meta_by_eid: dict[str, Any],
    *,
    is_boss_grp: bool,
) -> tuple[str | None, str, str | None]:
    """Return (winner_en, reason, unresolvable_error) for a divergent shared-key group."""
    def _norm(val: str) -> str:
        text = val.strip()
        return format_boss_description_en(text) if is_boss_grp else text

    protected_rows = [r for r in full_grp if _is_protected(r)]
    if protected_rows:
        prot_vals = sorted({_norm(str(r["en_text"])) for r in protected_rows})
        if len(prot_vals) == 1:
            return prot_vals[0], "protected_human_or_approved", None
        return None, "unresolvable_protected_conflict", f"Protected rows disagree: {prot_vals[:3]}"

    nc = summarize_v4_key_name_constraints(full_grp, meta_by_eid)
    if len(nc.reserved_candidates) == 1:
        return nc.reserved_candidates[0], "glossary_v4_reserved", None

    clean_rows = [r for r in eligible if _is_clean_candidate(r, str(r["en_text"]))]
    if not clean_rows:
        return None, "all_candidates_invalid", "All eligible translations failed wire/codec hygiene"

    votes = Counter(_norm(str(r["en_text"])) for r in clean_rows)
    best_row = min(
        clean_rows,
        key=lambda r: (
            _origin_priority(str(r.get("tl_origin") or "")),
            _row_authority_rank(r),
            -votes[_norm(str(r["en_text"]))],
            str(r["entry_id"]),
        ),
    )
    winner = _norm(str(best_row["en_text"]))
    origin = str(best_row.get("tl_origin") or "unknown")
    field = f"{best_row['source_table']}.{best_row['field_path']}"
    return winner, f"authority:{origin}@{field}", None


def build_pending_repetitive_census(
    store: WorkspaceStore,
    *,
    include_skill_action_literals: bool = False,
) -> dict[str, Any]:
    """Analyze remaining pending literal entries and group repetitive skeletons."""
    rows = _load_active_rows(store, include_skill_action_literals=include_skill_action_literals)

    unit_names: set[str] = set()
    for r in rows:
        if r["source_table"] in ("unit_data", "unit_profile") and r["field_path"] == "unit_name":
            name = str(r["decoded_jp"]).strip()
            if len(name) >= 2:
                unit_names.add(name)
    unit_re = (
        re.compile("|".join(re.escape(n) for n in sorted(unit_names, key=len, reverse=True)))
        if unit_names
        else None
    )

    pending: list[dict[str, Any]] = []
    for r in rows:
        if r["export_mode"] != "literal":
            continue
        is_done = (
            str(r.get("tl_status") or "") in ("REVIEWED", "APPROVED")
            and str(r.get("tl_origin") or "") not in ("seed", "")
            and not _is_drifted(r)
            and bool(str(r.get("en_text") or "").strip())
        )
        if not is_done:
            pending.append(r)

    by_field: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skel_rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for r in pending:
        field = f"{r['source_table']}.{r['field_path']}"
        jp = str(r["decoded_jp"]).strip()
        by_field[field].append(r)

        skel = _DIGITS_RE.sub("{N}", jp)
        if unit_re is not None:
            skel = unit_re.sub("{UNIT}", skel)
        skel = _QUOTED_SPAN_RE.sub("「{X}」", skel)
        skel = _LENTICULAR_SPAN_RE.sub("【{X}】", skel)
        if skel != jp:
            skel_rows[(field, skel)].append(r)

    top_fields = []
    for field, frows in sorted(by_field.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:35]:
        uniq_keys = {str(r["key_collapsed_sha"]) for r in frows}
        samples = list(
            dict.fromkeys(str(r["decoded_jp"]).replace("\n", "\\n")[:70] for r in frows)
        )[:2]
        top_fields.append(
            {
                "field": field,
                "rows": len(frows),
                "unique_keys": len(uniq_keys),
                "samples": samples,
            }
        )

    rep_patterns = []
    covered_eids: set[str] = set()
    for (field, skel), prows in sorted(skel_rows.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(prows) < 5:
            continue
        uniq_keys = {str(r["key_collapsed_sha"]) for r in prows}
        if len(uniq_keys) < 5:
            continue
        covered_eids.update(str(r["entry_id"]) for r in prows)
        if len(rep_patterns) < 80:
            samples = list(
                dict.fromkeys(str(r["decoded_jp"]).replace("\n", "\\n")[:70] for r in prows)
            )[:2]
            rep_patterns.append(
                {
                    "field": field,
                    "skeleton": skel.replace("\n", "\\n")[:120],
                    "rows": len(prows),
                    "unique_keys": len(uniq_keys),
                    "samples": samples,
                }
            )

    return {
        "pending_entries": len(pending),
        "pending_unique_keys": len({str(r["key_collapsed_sha"]) for r in pending}),
        "repetitive_entries_ge5": len(covered_eids),
        "top_fields": top_fields,
        "top_patterns": rep_patterns,
    }


def _format_census_markdown(census: dict[str, Any]) -> str:
    lines = [
        "# Remaining Pending Entries — Repetitive Pattern Census",
        "",
        f"- **Pending literal entries:** {census['pending_entries']:,}",
        f"- **Pending unique keys:** {census['pending_unique_keys']:,}",
        f"- **Covered by repetitive skeletons (>=5 unique keys):** {census['repetitive_entries_ge5']:,}",
        "",
        "## Top Pending Fields",
        "",
        "| Table.Field | Rows | Unique Keys | Samples |",
        "|---|---:|---:|---|",
    ]
    for item in census["top_fields"]:
        samp = " / ".join(s.replace("|", "\\|") for s in item["samples"])
        lines.append(f"| `{item['field']}` | {item['rows']:,} | {item['unique_keys']:,} | {samp} |")
    lines.extend(
        [
            "",
            "## Top Repetitive Pattern Skeletons (>=5 Unique Keys)",
            "",
            "| Table.Field | Rows | Unique | Skeleton | Samples |",
            "|---|---:|---:|---|---|",
        ]
    )
    for p in census["top_patterns"]:
        skel = p["skeleton"].replace("|", "\\|")
        samp = " / ".join(s.replace("|", "\\|") for s in p["samples"])
        lines.append(
            f"| `{p['field']}` | {p['rows']:,} | {p['unique_keys']:,} | `{skel}` | {samp} |"
        )
    lines.append("")
    return "\n".join(lines)


def _format_conflicts_markdown(
    *,
    wire_cleared: list[dict[str, Any]],
    resolved: list[dict[str, Any]],
    unresolvable: list[dict[str, Any]],
) -> str:
    lines = [
        "# Mimi Export Conflict & Wire-Echo Rescue Report",
        "",
        f"- **Wire-echo garbage rows cleared:** {len(wire_cleared)}",
        f"- **Shared-key conflicts resolved:** {len(resolved)}",
        f"- **Unresolvable protected conflicts:** {len(unresolvable)}",
        "",
    ]
    if wire_cleared:
        lines.extend(["## Wire-Echo Garbage Cleared", ""])
        for item in wire_cleared[:50]:
            lines.append(
                f"- `{item['field']}` (`{item['entry_id'][:12]}`): "
                f"JP={item['jp']!r} bad_EN={item['bad_en']!r}"
            )
        lines.append("")
    if resolved:
        lines.extend(["## Resolved Shared-Key Conflicts", ""])
        for item in resolved:
            lines.append(
                f"- **[{item['kind']}]** `{item['key_preview']}` -> `{item['winner']}` "
                f"({item['reason']}; aligned {item['aligned_rows']} row(s); "
                f"prior variants={item['variants']})"
            )
        lines.append("")
    if unresolvable:
        lines.extend(["## Unresolvable Conflicts (Manual Review Required)", ""])
        for item in unresolvable:
            lines.append(f"- `{item['key_preview']}`: {item['error']}")
        lines.append("")
    return "\n".join(lines)


def run_rescue(
    cfg: MimiConfig,
    *,
    apply_export: bool = False,
    dry_run: bool = False,
    close_active: bool = True,
    materialize: bool = True,
    propagate_shared: bool = True,
) -> dict[str, Any]:
    """Clean wire-echo leaks, resolve export conflicts, materialize literals, and optionally export."""
    if not cfg.workspace_db_path.is_file():
        raise FileNotFoundError(f"Workspace DB not found: {cfg.workspace_db_path}")

    backup_path: Path | None = None
    closed_dispatch_id: str | None = None
    wire_cleared: list[dict[str, Any]] = []
    resolved_conflicts: list[dict[str, Any]] = []
    unresolvable_conflicts: list[dict[str, Any]] = []
    propagated_count = 0
    materialization_summary: dict[str, Any] = {}
    export_summary: dict[str, Any] | None = None

    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        if not dry_run:
            backup_path = _backup_sqlite(cfg.workspace_db_path)

            pointer = manifest.get_pointer(cfg)
            if close_active and pointer.get("active"):
                closed_dispatch_id = str(pointer.get("run_id") or "")
                try:
                    directory, _run, _sha, state = manifest.load_run(cfg)
                    wizard.save_state(
                        directory,
                        state,
                        "CLOSED",
                        closed_at=manifest.timestamp(),
                        rescued=True,
                    )
                except (OSError, ValueError, KeyError):
                    pass
                wizard.release(cfg)

        with WorkspaceStore(cfg.workspace_db_path) as store:
            snap = inspect_latest_workspace_snapshot(store)
            if snap is None:
                raise RuntimeError("No workspace snapshot found in mimi.db")
            nl_cfg = cfg.newline_strip
            rows = _load_active_rows(
                store, include_skill_action_literals=cfg.include_skill_action_literals
            )

            # Pass 1: Sweep worker wire-echo garbage across ALL translations.
            garbage_eids: set[str] = set()
            for r in rows:
                en_val = str(r.get("en_text") or "")
                if not en_val.strip() or _is_protected(r):
                    continue
                if _detect_wire_echo_leak(str(r["decoded_jp"]), en_val) is not None:
                    eid = str(r["entry_id"])
                    garbage_eids.add(eid)
                    wire_cleared.append(
                        {
                            "entry_id": eid,
                            "field": f"{r['source_table']}.{r['field_path']}",
                            "jp": str(r["decoded_jp"])[:80],
                            "bad_en": en_val[:120],
                        }
                    )

            if garbage_eids and not dry_run:
                with store.transaction() as conn:
                    for eid in sorted(garbage_eids):
                        delete_warning_ack(conn, eid)
                        conn.execute(
                            "DELETE FROM translations "
                            "WHERE entry_id = ? AND status != 'APPROVED' AND origin != 'human'",
                            (eid,),
                        )
                for r in rows:
                    if str(r["entry_id"]) in garbage_eids:
                        r.update(
                            en_text=None,
                            tl_status=None,
                            tl_origin=None,
                            tl_origin_ref=None,
                            tl_source_sha256=None,
                        )

            # Pass 2: Resolve all shared-key conflicts across literals and templates.
            meta_by_eid = {str(r["entry_id"]): parse_v4_name_entry_meta(r) for r in rows}
            groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
            for r in rows:
                mode = str(r["export_mode"])
                if mode == "literal":
                    groups[("literal", _effective_ksha(r, nl_cfg))].append(r)
                else:
                    groups[(mode, str(r["decoded_jp"]))].append(r)

            updates: list[tuple[dict[str, Any], str, str]] = []
            for (kind, _gkey), full_grp in groups.items():
                eligible = [
                    r
                    for r in full_grp
                    if str(r.get("tl_status") or "") in ("REVIEWED", "APPROVED")
                    and str(r.get("en_text") or "").strip()
                    and not _is_drifted(r)
                ]
                if not eligible:
                    continue
                is_boss = kind == "literal" and is_boss_description_group(
                    full_grp, newline_strip=nl_cfg
                )
                if is_boss:
                    distinct = sorted(
                        {format_boss_description_en(str(r["en_text"]).strip()) for r in eligible}
                    )
                else:
                    distinct = sorted({str(r["en_text"]).strip() for r in eligible})

                nc = (
                    summarize_v4_key_name_constraints(full_grp, meta_by_eid)
                    if kind == "literal"
                    else None
                )
                v4_mismatch = bool(
                    nc is not None
                    and len(nc.reserved_candidates) == 1
                    and distinct != [nc.reserved_candidates[0]]
                )
                if len(distinct) <= 1 and not v4_mismatch:
                    continue

                winner, reason, err = _pick_group_winner(
                    full_grp, eligible, meta_by_eid, is_boss_grp=is_boss
                )
                key_preview = str(eligible[0]["decoded_jp"])[:80]
                if winner is None:
                    unresolvable_conflicts.append(
                        {"key_preview": key_preview, "error": err or reason}
                    )
                    continue

                aligned = 0
                for r in eligible:
                    cur_en = str(r["en_text"]).strip()
                    cur_norm = format_boss_description_en(cur_en) if is_boss else cur_en
                    if cur_norm == winner:
                        continue
                    if _is_protected(r):
                        unresolvable_conflicts.append(
                            {
                                "key_preview": key_preview,
                                "error": f"Cannot align protected row {r['entry_id']} ({cur_en!r})",
                            }
                        )
                        continue
                    updates.append((r, winner, reason))
                    aligned += 1

                resolved_conflicts.append(
                    {
                        "kind": kind,
                        "key_preview": key_preview,
                        "variants": distinct,
                        "winner": winner,
                        "reason": reason,
                        "aligned_rows": aligned,
                    }
                )

            now = utc_now_iso()
            if updates and not dry_run:
                with store.transaction() as conn:
                    for r, winner, reason in updates:
                        eid = str(r["entry_id"])
                        delete_warning_ack(conn, eid)
                        store.upsert_translation(
                            entry_id=eid,
                            source_sha256=str(r["source_sha256"]),
                            en_text=winner,
                            status="REVIEWED",
                            origin=str(r.get("tl_origin") or RESCUE_SHARED_SYNC_ORIGIN),
                            origin_ref=f"rescue:{reason}",
                            validation={"ok": True, "source": f"rescue:{reason}"},
                            now_iso=now,
                            commit=False,
                            allow_overwrite_protected=False,
                        )
                        r.update(
                            en_text=winner,
                            tl_status="REVIEWED",
                            tl_origin_ref=f"rescue:{reason}",
                            tl_source_sha256=str(r["source_sha256"]),
                        )

            # Pass 3: Materialize waiting deterministic literals & sync unambiguous shared-key siblings.
            if not dry_run and materialize:
                ctx = MaterializationContext(store, newline_strip=nl_cfg)
                mat_names = materialize_v4_unit_names(store, snapshot_id=snap.snapshot_id, ctx=ctx)
                mat_shadows = materialize_v4_shadow_names(
                    store, snapshot_id=snap.snapshot_id, ctx=ctx
                )
                mat_lits = materialize_literals(store, snapshot_id=snap.snapshot_id, ctx=ctx)
                materialization_summary = {
                    "names": mat_names.to_dict(),
                    "shadows": mat_shadows.to_dict(),
                    "literals": mat_lits.to_dict(),
                }
                del ctx

            if not dry_run and propagate_shared:
                fresh_rows = _load_active_rows(
                    store, include_skill_action_literals=cfg.include_skill_action_literals
                )
                fresh_meta = {str(r["entry_id"]): parse_v4_name_entry_meta(r) for r in fresh_rows}
                lit_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for r in fresh_rows:
                    if r["export_mode"] == "literal":
                        lit_groups[_effective_ksha(r, nl_cfg)].append(r)

                prop_writes: list[tuple[dict[str, Any], str]] = []
                for full_grp in lit_groups.values():
                    nc = summarize_v4_key_name_constraints(full_grp, fresh_meta)
                    if nc.manual_review_entry_ids or len(nc.reserved_candidates) > 1:
                        continue
                    done_rows = [
                        r
                        for r in full_grp
                        if str(r.get("tl_status") or "") in ("REVIEWED", "APPROVED")
                        and str(r.get("tl_origin") or "") not in ("seed", "")
                        and not _is_drifted(r)
                        and _is_clean_candidate(r, str(r.get("en_text") or ""))
                    ]
                    if not done_rows:
                        continue
                    done_vals = {str(r["en_text"]).strip() for r in done_rows}
                    if len(done_vals) != 1:
                        continue
                    shared_en = next(iter(done_vals))
                    if nc.reserved_candidates and nc.reserved_candidates[0] != shared_en:
                        continue
                    for r in full_grp:
                        st = str(r.get("tl_status") or "")
                        if st in ("REVIEWED", "APPROVED") and not _is_drifted(r):
                            continue
                        if _is_protected(r):
                            continue
                        if not validate_global_translation(r, shared_en)[0]:
                            continue
                        prop_writes.append((r, shared_en))

                if prop_writes:
                    with store.transaction() as conn:
                        for r, shared_en in prop_writes:
                            eid = str(r["entry_id"])
                            delete_warning_ack(conn, eid)
                            store.upsert_translation(
                                entry_id=eid,
                                source_sha256=str(r["source_sha256"]),
                                en_text=shared_en,
                                status="REVIEWED",
                                origin=RESCUE_SHARED_SYNC_ORIGIN,
                                origin_ref=f"snapshot:{snap.snapshot_id}",
                                validation={"ok": True, "source": RESCUE_SHARED_SYNC_ORIGIN},
                                now_iso=now,
                                commit=False,
                                allow_overwrite_protected=False,
                            )
                    propagated_count = len(prop_writes)

            # Pass 4: Verify export plans (dry-run) or apply directly to 0_MasterDB/.
            sk_path = skill_state_path(cfg)
            active_sk = sk_path if sk_path.is_file() else None
            schema_path = cfg.extraction_schema_path if cfg.extraction_schema_path.is_file() else None
            pr_path = cfg.pattern_rules_path if cfg.pattern_rules_path.is_file() else None
            if apply_export and not dry_run and not unresolvable_conflicts:
                exp_res = export_translations(
                    store=store,
                    tl_root=cfg.priconne_tl_root,
                    tl_text_dir=cfg.tl_text_dir,
                    staging_dir=cfg.staging_dir,
                    archive_dir=cfg.archive_dir,
                    pattern_rules_path=pr_path,
                    min_status="REVIEWED",
                    apply_to_tl=True,
                    retire_duplicates="none",
                    include_skill_action_literals=cfg.include_skill_action_literals,
                    newline_strip=nl_cfg,
                    defer_manual_review_names=True,
                    skill_state_path=active_sk,
                    extraction_schema_path=schema_path,
                    skip_unmanaged_scan=True,
                )
                export_summary = exp_res.to_dict()
            elif not dry_run and not unresolvable_conflicts:
                plans, _skipped, _warnings, _ownership = build_export_plans(
                    store=store,
                    pattern_rules=load_pattern_rules(pr_path) if pr_path else [],
                    min_status="REVIEWED",
                    include_skill_action_literals=cfg.include_skill_action_literals,
                    newline_strip=nl_cfg,
                    defer_manual_review_names=True,
                    skill_state_path=active_sk,
                    extraction_schema_path=schema_path,
                )
                export_summary = {
                    "dry_run_ok": True,
                    "files_planned": len(plans),
                }

            # Pass 5: Census remaining pending repetitive patterns.
            census = build_pending_repetitive_census(
                store, include_skill_action_literals=cfg.include_skill_action_literals
            )

    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    conflict_md = cfg.reports_dir / "rescue_conflicts_report.md"
    conflict_json = cfg.reports_dir / "rescue_conflicts_report.json"
    census_md = cfg.reports_dir / "pending_repetitive_census.md"
    census_json = cfg.reports_dir / "pending_repetitive_census.json"

    conflict_md.write_text(
        _format_conflicts_markdown(
            wire_cleared=wire_cleared,
            resolved=resolved_conflicts,
            unresolvable=unresolvable_conflicts,
        ),
        encoding="utf-8",
    )
    conflict_json.write_text(
        json.dumps(
            {
                "wire_cleared": wire_cleared,
                "resolved_conflicts": resolved_conflicts,
                "unresolvable_conflicts": unresolvable_conflicts,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    census_md.write_text(_format_census_markdown(census), encoding="utf-8")
    census_json.write_text(json.dumps(census, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "dry_run": dry_run,
        "backup_path": str(backup_path) if backup_path else None,
        "closed_dispatch_id": closed_dispatch_id,
        "wire_echo_cleared": len(wire_cleared),
        "conflicts_resolved": len(resolved_conflicts),
        "unresolvable_conflicts": len(unresolvable_conflicts),
        "materialization": materialization_summary,
        "shared_key_propagated": propagated_count,
        "export": export_summary,
        "pending_census": {
            "pending_entries": census["pending_entries"],
            "pending_unique_keys": census["pending_unique_keys"],
            "repetitive_entries_ge5": census["repetitive_entries_ge5"],
            "report_md": str(census_md),
        },
        "conflict_report_md": str(conflict_md),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mimi.ops.rescue",
        description=(
            "Rescue export conflicts, sweep wire-echo leaks, "
            "materialize literals, and census pending patterns."
        ),
    )
    parser.add_argument("--config", type=Path, default=None, help="Optional config JSON path")
    parser.add_argument("--dry-run", action="store_true", help="Inspect only without mutating DB or files")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Also export directly to 0_MasterDB/ after rescue",
    )
    parser.add_argument(
        "--keep-active",
        action="store_true",
        help="Do not close active dispatch pointer (skips materialization if unsafe)",
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(list(argv) if argv is not None else None)

    cfg = load_config(config_path=args.config)
    res = run_rescue(
        cfg,
        apply_export=bool(args.apply),
        dry_run=bool(args.dry_run),
        close_active=not bool(args.keep_active),
    )
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print("=== Mimi Rescue Complete ===")
        if res["backup_path"]:
            print(f"  DB Backup           : {res['backup_path']}")
        if res["closed_dispatch_id"]:
            print(f"  Closed Active Job   : {res['closed_dispatch_id']}")
        print(f"  Wire-Echo Cleared   : {res['wire_echo_cleared']}")
        print(f"  Conflicts Resolved  : {res['conflicts_resolved']}")
        print(f"  Unresolvable        : {res['unresolvable_conflicts']}")
        lits = (res.get("materialization") or {}).get("literals") or {}
        if lits:
            print(
                f"  Literals Unlocked   : {lits.get('materialized', 0):,} written "
                f"({lits.get('waiting_for_base', 0):,} still waiting)"
            )
        print(f"  Shared-Key Synced   : {res['shared_key_propagated']:,}")
        exp = res.get("export") or {}
        if exp.get("applied"):
            print(
                f"  Exported to Game    : {exp.get('files_planned', 0):,} file(s), "
                f"{exp.get('entries_exported', 0):,} entries/rules (Run ID: {exp.get('run_id')})"
            )
        elif exp.get("dry_run_ok"):
            print(f"  Export Preflight    : PASS ({exp.get('files_planned', 0):,} files ready)")
        pc = res["pending_census"]
        print(
            f"  Remaining Pending   : {pc['pending_entries']:,} entries "
            f"({pc['pending_unique_keys']:,} unique; {pc['repetitive_entries_ge5']:,} repetitive)"
        )
        print(f"  Conflict Report     : {res['conflict_report_md']}")
        print(f"  Pattern Census      : {pc['report_md']}")
    return 0 if res["unresolvable_conflicts"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
