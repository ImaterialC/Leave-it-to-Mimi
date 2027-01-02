"""Explicit retry of current isolation cases. Caller owns no dispatch locks."""
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace

from mimi.config import collapse_rhs_newlines
from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.db.store import WorkspaceStore
from mimi.glossary.assignment import Assignment
from mimi.glossary.contexts import is_literal_name_field, resolve_entry_context
from mimi.glossary.placeholder import (
    ANY_BRACKET_TOKEN_RE,
    STRUCTURAL_PROTECTED_RE,
    GlossaryPlaceholderEngine,
)
from mimi.skill.state import load_skill_state, skill_state_path
from mimi.workpack.validator import (
    auto_fix_v4_avoid_en,
    normalize_latin_middot_en,
    validate_translation,
)
from mimi.xuat.boss_desc import canonical_skill_bullets, format_boss_description_en, is_boss_description_group
from mimi.xuat.codec import XuatCodecError, escape_xuat_field

from . import manifest, rescue
from .isolation import EXPORT_REASONS, conflict_fingerprint, ledger_available
from .protocol import decode, detect_wire_echo_leak, digest, encode, lock

STAGE0_HOST_REVALIDATED_ORIGIN = "stage0_host_revalidated"
_STAGE0_ELIGIBLE_REASON_CODES: frozenset[str] = frozenset(
    {"ASSIGNMENT_HOLD", "JP_LEAK", "VALIDATION_FAILED"}
)


@dataclass
class _Selection:
    ordinary: dict = field(default_factory=dict)
    skills: dict = field(default_factory=dict)
    conflicts: dict = field(default_factory=dict)

    def targets(self, spec):
        return self.skills if spec.get("pack_type") == "skill_effects" else self.ordinary

    def decorate(self, packs, packets):
        for spec in packs:
            targets = self.targets(spec)
            if not set(spec["target_ids"]) <= targets.keys():
                raise ValueError("Unexpected linked target in isolation retry")
            pid = spec["workpack_id"]
            packet = decode(packets[pid])
            for entry in packet["entries"]:
                cases = targets[entry["id" if targets is self.skills else "entry_id"]]
                case = cases[-1]
                entry["repair"] = dict(
                    reason_code=case["reason_code"], reason=case["reason_detail"],
                    untrusted_prior_attempt=case["prior_attempt_excerpt"],
                    attempt_no=1 + max(max(c["attempt_no"], c["retry_count"] + 1) for c in cases),
                )
                if targets is self.ordinary and (group := self.conflicts.get(entry["entry_id"])):
                    if not group["members"].keys() <= set(spec["target_ids"]):
                        raise ValueError("Incomplete conflict group in isolation retry")
                    entry["repair"].update(
                        reason="Reconcile one English translation for all listed contexts.",
                        untrusted_candidates=group["candidates"], contexts=group["contexts"],
                    )
            raw = packets[pid] = encode(packet)
            spec.update(bytes=len(raw), packet_sha256=digest(raw))

    @contextmanager
    def reservation(self, cfg, run, packs):
        with WorkspaceStore(cfg.workspace_db_path) as store, store.transaction() as conn:
            now = manifest.timestamp()
            for spec in packs:
                for target in spec["target_ids"]:
                    for case in self.targets(spec)[target]:
                        changed = conn.execute("""
                            UPDATE isolation_ledger SET state='RESERVED', reserved_dispatch_id=?,
                                retry_count=retry_count+1, updated_at=?
                            WHERE case_id=? AND state='OPEN' AND source_sha256=? AND retry_count=?
                        """, (run["run_id"], now, case["case_id"], case["source_sha256"], case["retry_count"]))
                        if changed.rowcount != 1:
                            raise ValueError("Isolation changed during dispatch")
                        if self.targets(spec) is self.ordinary and (group := self.conflicts.get(target)):
                            binding = dict(pack=spec["workpack_id"], count=len(group["members"]),
                                           prior=group["members"][target])
                            conn.execute("UPDATE isolation_ledger SET dependencies_json=? WHERE case_id=?",
                                         (encode(binding).decode(), case["case_id"]))
            yield


def _valid(row, text):
    return (not rescue._is_drifted(row) and rescue._is_clean_candidate(row, text)
            and rescue.validate_global_translation(row, text)[0])


def _ordinary(row, group):
    text = row["en_text"] or ""
    if row["tl_status"] in ("REVIEWED", "APPROVED") and _valid(row, text):
        return "independently_resolved", None
    if rescue._is_protected(row) or (row["tl_status"] == "REVIEWED" and not rescue._is_drifted(row)):
        return "protected_conflict", None
    if not group:
        return None, None
    meta = {r["entry_id"]: rescue.parse_v4_name_entry_meta(r) for r in group}
    rules = rescue.summarize_v4_key_name_constraints(group, meta)
    if rules.manual_review_entry_ids or len(rules.reserved_candidates) > 1:
        return "protected_conflict", None
    values = set(rules.reserved_candidates)
    protected = False
    for sibling in group:
        candidate = sibling["en_text"] or ""
        if rescue._is_protected(sibling):
            protected = True
            if not _valid(sibling, candidate):
                return "protected_conflict", None
        elif (sibling["tl_status"] not in ("REVIEWED", "APPROVED")
              or sibling["tl_origin"] in ("seed", "", None) or not _valid(sibling, candidate)):
            continue
        if sibling["tl_status"] in ("REVIEWED", "APPROVED"):
            values.add(candidate.strip())
        elif protected:
            return "protected_conflict", None
    if len(values) == 1:
        winner = next(iter(values))
        if rescue._is_clean_candidate(row, winner) and rescue.validate_global_translation(row, winner)[0]:
            return "stage1_auto_repaired", winner
    if protected or rules.reserved_candidates:
        return "protected_conflict", None
    return None, None


def _try_stage0_recover_ordinary(
    cfg,
    store,
    row,
    pending,
    group,
    *,
    glossary,
    v4_engine,
    fixer,
    resolved_display_by_jp,
):
    """Deterministically recover an OPEN ordinary isolation when a fixed host rule makes a stored attempt clean."""
    if not pending or glossary is None:
        return None
    if not any(
        str(c.get("reason_code") or "") in _STAGE0_ELIGIBLE_REASON_CODES
        or str(c.get("reason_code") or "").startswith("GLOSSARY_V4_")
        for c in pending
    ):
        return None
    if rescue._is_protected(row):
        return None

    tbl = str(row["source_table"])
    fld = str(row["field_path"])
    decoded_jp = str(row["decoded_jp"])
    candidates: list[str] = []
    if (
        row["tl_status"] == "DRAFT"
        and row["tl_source_sha256"] == row["source_sha256"]
        and (row["en_text"] or "").strip()
    ):
        candidates.append(str(row["en_text"]).strip())
    for case in reversed(pending):
        if case.get("prior_attempt_truncated"):
            continue
        excerpt = str(case.get("prior_attempt_excerpt") or "").strip()
        if excerpt and excerpt not in candidates:
            candidates.append(excerpt)

    if not candidates:
        return None

    is_boss = bool(group) and is_boss_description_group(group, newline_strip=cfg.newline_strip)
    strip_rhs = cfg.newline_strip.should_strip_rhs(tbl, fld)
    gctx = resolve_entry_context(tbl, fld, str(row["category"]))

    try:
        xuat_key = escape_xuat_field(decoded_jp, is_key=True)
    except XuatCodecError:
        return None
    expected_spans = STRUCTURAL_PROTECTED_RE.findall(xuat_key)

    for raw_cand in candidates:
        if ANY_BRACKET_TOKEN_RE.search(raw_cand):
            continue
        if detect_wire_echo_leak(decoded_jp, raw_cand) is not None:
            continue

        cand = collapse_rhs_newlines(raw_cand) if strip_rhs else raw_cand
        auto_fixes: list[dict] = []
        cand, middot_fixes = normalize_latin_middot_en(cand)
        auto_fixes.extend(middot_fixes)

        if is_literal_name_field(tbl, fld):
            canonical_displays = resolved_display_by_jp.get(decoded_jp.strip())
            if not (canonical_displays and cand in canonical_displays):
                fn_res = fixer.fix_name(str(row["entry_id"]), decoded_jp, cand)
                if fn_res.before is not None:
                    cand = fn_res.value
                    auto_fixes.append(
                        {"kind": "fix_name", "before": fn_res.before, "after": fn_res.value}
                    )
                elif fn_res.flag and fn_res.flag != "ambiguous or unknown name":
                    continue

        if is_boss:
            cand = format_boss_description_en(cand)

        cand, avoid_fixes = auto_fix_v4_avoid_en(
            decoded_jp, cand, engine=v4_engine, context=gctx
        )
        auto_fixes.extend(avoid_fixes)

        try:
            xuat_val = escape_xuat_field(cand, is_key=False)
        except XuatCodecError:
            continue
        if strip_rhs and ("\\n" in xuat_val or "\n" in cand or "\r" in cand):
            continue
        if STRUCTURAL_PROTECTED_RE.findall(xuat_val) != expected_spans:
            continue

        # Never introduce a conflicting translation against an accepted or protected sibling.
        if any(
            (rescue._is_protected(sib) or sib["tl_status"] in ("REVIEWED", "APPROVED"))
            and sib["entry_id"] != row["entry_id"]
            and (sib["en_text"] or "").strip()
            and (sib["en_text"] or "").strip() != cand
            for sib in group
        ):
            continue

        vres = validate_translation(
            entry=row,
            en_text=cand,
            glossary=glossary,
            val_config=cfg.validation,
            newline_strip=cfg.newline_strip,
            store=store,
            expected_source_sha=str(row["source_sha256"]),
            engine=v4_engine,
            ack_warnings=False,
        )
        if not vres.ok or vres.soft_flags:
            continue

        val_doc = vres.to_dict()
        val_doc["source"] = STAGE0_HOST_REVALIDATED_ORIGIN
        if auto_fixes:
            val_doc["auto_fixes"] = auto_fixes
        return cand, val_doc
    return None


def _key(row, policy):
    if row["export_mode"] == "template_regex":
        return "template_regex", row["decoded_jp"]
    return row["export_mode"], rescue._effective_ksha(row, policy)


def _reconcile_group(cfg, store, group, glossary, engine, now, dry_run):
    """Prefer a verified deterministic value. Never vote among competing prose."""
    if not glossary or any(rescue._is_protected(r) for r in group):
        return None
    meta = {r["entry_id"]: rescue.parse_v4_name_entry_meta(r) for r in group}
    rules = rescue.summarize_v4_key_name_constraints(group, meta)
    if rules.manual_review_entry_ids or len(rules.reserved_candidates) > 1:
        return None
    reserved = rules.reserved_candidates
    boss = is_boss_description_group(group, newline_strip=cfg.newline_strip)
    candidates = set()
    normalized = set()
    for row in group:
        if not row["en_text"] and row["tl_status"] in (None, "UNTRANSLATED"):
            continue
        if row["tl_status"] != "REVIEWED" or rescue._is_drifted(row):
            return None
        if not (row["tl_origin"] or "").startswith("worker_") and row["en_text"] not in reserved:
            return None
        text = row["en_text"].strip()
        if text in candidates:
            continue
        candidates.add(text)
        text, _ = normalize_latin_middot_en(text)
        text, _ = auto_fix_v4_avoid_en(
            row["decoded_jp"], text, engine=engine,
            context=resolve_entry_context(row["source_table"], row["field_path"], row["category"]),
        )
        if boss:
            text = format_boss_description_en(text)
            if row["source_table"] == "skill_data":
                text = canonical_skill_bullets(text)
        normalized.add(text)
    if reserved:
        winner = reserved[0]
    elif len(normalized) == 1:
        winner = next(iter(normalized))
    elif len(candidates) > 1 and all(r["en_text"] for r in group):
        return dict(
            candidates=sorted(candidates),
            contexts=sorted({f"{r['category']} / {r['source_table']}.{r['field_path']}" for r in group}),
            members={r["entry_id"]: conflict_fingerprint(r) for r in group},
        )
    else:
        return None

    updates = []
    for row in group:
        if row["en_text"] == winner:
            continue
        if not rescue._is_clean_candidate(row, winner):
            return None
        result = validate_translation(
            entry=row, en_text=winner, glossary=glossary, val_config=cfg.validation,
            newline_strip=cfg.newline_strip, store=store, expected_source_sha=row["source_sha256"],
            engine=engine, ack_warnings=False,
        )
        if not result.ok or result.soft_flags:
            return None
        updates.append((row, result.to_dict()))
    if not dry_run:
        for row, validation in updates:
            rescue.delete_warning_ack(store.conn, row["entry_id"])
            store.upsert_translation(
                entry_id=row["entry_id"], source_sha256=row["source_sha256"], en_text=winner,
                status="REVIEWED", origin="glossary_v4_aligned" if reserved else "conflict_normalized",
                origin_ref="reconcile:" + rescue._effective_ksha(row, cfg.newline_strip),
                validation=validation, now_iso=now, commit=False,
            )
    return None


def _exported_ids(cfg, store):
    """Require actual routing through the same codec, expansion and collision checks as export."""
    plans, _, _, ownership = rescue.build_export_plans(
        store=store, isolate_defects=True, newline_strip=cfg.newline_strip,
        pattern_rules=rescue.load_pattern_rules(cfg.pattern_rules_path),
        include_skill_action_literals=cfg.include_skill_action_literals,
        extraction_schema_path=cfg.extraction_schema_path, defer_manual_review_names=True,
        skill_state_path=skill_state_path(cfg),
    )
    emitted = {eid for plan in plans for item in ownership.items_by_file.get(plan.rel_path, ())
               for eid in item.entry_ids}
    return emitted.difference(eid for issue in ownership.isolated_items for eid in issue["entry_ids"])


def _select(
    cfg,
    store,
    dry_run,
    categories,
    counts,
    *,
    release_reserved=True,
    glossary=None,
):
    conn = store.conn
    selection = _Selection()
    counts.setdefault("stage0_recovered", 0)
    if not ledger_available(conn):
        return selection
    now = manifest.timestamp()
    if not dry_run and release_reserved:
        conn.execute("""UPDATE isolation_ledger SET state='OPEN', reserved_dispatch_id=NULL,
                        updated_at=? WHERE state='RESERVED'""", (now,))
    cases = defaultdict(list)
    state_filter = "state!='RESOLVED'" if release_reserved else "state IN ('OPEN','REVIEW')"
    for case in conn.execute(f"""SELECT * FROM isolation_ledger WHERE {state_filter}
                                ORDER BY created_at, rowid"""):
        cases[case["target_type"], case["target_id"], case["source_sha256"]].append(dict(case))
    if not cases:
        return selection
    groups = {}
    if any(kind == "skill_group" and any(c["state"] != "REVIEW" for c in history)
           for (kind, _, _), history in cases.items()):
        state = load_skill_state(skill_state_path(cfg))
        if not state or not isinstance(state.get("groups"), dict):
            raise ValueError("Cannot reconcile skill isolations without current skill state")
        groups = state["groups"]
    rows = {}
    siblings = defaultdict(list)
    has_ordinary = any(k[0] == "ordinary" for k in cases)
    if has_ordinary:
        latest = conn.execute("SELECT MAX(snapshot_id) FROM snapshots").fetchone()[0]
        for row in rescue._load_active_rows(store, include_skill_action_literals=cfg.include_skill_action_literals):
            if row["last_snapshot_id"] != latest:
                continue
            rows[row["entry_id"]] = row
            if row["export_mode"] in ("literal", "template_regex"):
                siblings[_key(row, cfg.newline_strip)].append(row)

    v4_engine = None
    fixer = None
    resolved_display_by_jp: dict[str, set[str]] = {}
    if has_ordinary:
        if glossary is None:
            try:
                from .auto_flow import _load_active_glossary

                glossary = _load_active_glossary(cfg)
            except Exception:
                glossary = None
        if glossary is not None:
            v4_engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
            fixer = Assignment(glossary.active_dir, rule_view_data=glossary.rule_view_data)
            if glossary.resolved_units is not None:
                for uinfo in (glossary.resolved_units.units or {}).values():
                    if isinstance(uinfo, dict) and uinfo.get("name") and uinfo.get("display"):
                        resolved_display_by_jp.setdefault(str(uinfo["name"]).strip(), set()).add(
                            str(uinfo["display"]).strip()
                        )

    export_targets = {
        target for (kind, target, sha), history in cases.items()
        if kind == "ordinary" and target in rows and rows[target]["source_sha256"] == sha
        and any(c["dispatch_id"] == "export" or c["reason_code"] in EXPORT_REASONS for c in history)
    }
    exported = set()
    if export_targets:
        manual = rescue.manual_history_ids(conn)
        keys = {_key(rows[eid], cfg.newline_strip) for eid in export_targets}
        for key in keys:
            group = siblings.get(key)
            if not group or (categories and not any(r["category"] in categories for r in group)):
                continue
            if not all(r["entry_id"] in export_targets and r["entry_id"] not in manual and all(
                c["reason_code"] == "CONFLICT_UNRESOLVABLE" and c["state"] != "REVIEW"
                and c["reason_detail"] != "Expanded literal collision"
                for c in cases["ordinary", r["entry_id"], r["source_sha256"]]
            ) for r in group):
                continue
            conflict = _reconcile_group(cfg, store, group, glossary, v4_engine, now, dry_run)
            if conflict:
                for eid in conflict["members"]:
                    selection.conflicts[eid] = conflict
        if export_targets - selection.conflicts.keys():
            if isinstance(store, SimpleNamespace):
                snapshot = conn.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
                store.latest_snapshot = lambda: dict(snapshot) if snapshot else None
            exported = _exported_ids(cfg, store)
    counts["conflict_groups"] = len({id(group) for group in selection.conflicts.values()})
    counts["export_blocked"] = len(export_targets - exported - selection.conflicts.keys())

    for (kind, target, sha), history in cases.items():
        pending = [c for c in history if c["state"] != "REVIEW"]
        if not pending:
            continue
        skill = kind == "skill_group"
        row = (groups if skill else rows).get(target)
        if (categories and row and target not in selection.conflicts
                and ("SkillEffects" if skill else row["category"]) not in categories):
            continue
        winner = None
        stage0_val_doc = None
        if not skill and not row and conn.execute(
            "SELECT 1 FROM entries WHERE entry_id=? AND source_sha256=? AND presence_status='ACTIVE'",
            (target, sha),
        ).fetchone():
            continue  # Preserved or filtered out of this snapshot, not retired.
        if not row or row.get("removed") or row["group_content_sha256" if skill else "source_sha256"] != sha:
            note = "source_changed_or_inactive"
        elif not skill and target in export_targets:
            if target in selection.conflicts:
                selection.ordinary[target] = pending
                continue
            if target not in exported:
                continue
            note = "verified_export"
        elif len(pending) != len(history):
            note = "protected_conflict"
        elif skill:
            status = row["status"]
            note = None if status in ("PENDING", "STALE") else (
                "independently_resolved" if status == "VERIFIED" else "protected_conflict")
        else:
            group = siblings.get(_key(row, cfg.newline_strip), [])
            note, winner = _ordinary(row, group)
            if not note and glossary is not None and v4_engine is not None and fixer is not None:
                recovered = _try_stage0_recover_ordinary(
                    cfg,
                    store,
                    row,
                    pending,
                    group,
                    glossary=glossary,
                    v4_engine=v4_engine,
                    fixer=fixer,
                    resolved_display_by_jp=resolved_display_by_jp,
                )
                if recovered is not None:
                    winner, stage0_val_doc = recovered
                    note = "stage0_revalidated_after_host_fix"
        if not note:
            (selection.skills if skill else selection.ordinary)[target] = pending
            continue
        review = note == "protected_conflict"
        if stage0_val_doc is not None:
            counts["stage0_recovered"] += len(pending)
        else:
            counts["routed_review" if review else "stage1_repaired" if winner else "auto_resolved"] += len(pending)
        if dry_run:
            continue
        if winner:
            rescue.delete_warning_ack(conn, target)
            if stage0_val_doc is not None:
                store.upsert_translation(
                    entry_id=target, source_sha256=sha, en_text=winner, status="REVIEWED",
                    origin=STAGE0_HOST_REVALIDATED_ORIGIN,
                    origin_ref=f"snapshot:{row['last_snapshot_id']}",
                    validation=stage0_val_doc,
                    now_iso=now, commit=False, allow_overwrite_protected=False,
                )
            else:
                store.upsert_translation(
                    entry_id=target, source_sha256=sha, en_text=winner, status="REVIEWED",
                    origin=rescue.RESCUE_SHARED_SYNC_ORIGIN, origin_ref=f"snapshot:{row['last_snapshot_id']}",
                    validation={"ok": True, "source": rescue.RESCUE_SHARED_SYNC_ORIGIN},
                    now_iso=now, commit=False, allow_overwrite_protected=False,
                )
        for case in pending:
            conn.execute("""UPDATE isolation_ledger SET state=?, resolution_note=?, updated_at=?,
                            resolved_at=? WHERE case_id=? AND state='OPEN'""",
                         ("REVIEW" if review else "RESOLVED", note, now, None if review else now, case["case_id"]))
    return selection


def recover_open_isolations_stage0(cfg, *, store=None, glossary=None, dry_run=False):
    """Non-dispatching Stage-0/Stage-1 zero-token recovery of OPEN isolations (never touches RESERVED)."""
    counts = dict(
        auto_resolved=0,
        stage0_recovered=0,
        stage1_repaired=0,
        routed_review=0,
        dry_run=dry_run,
    )
    if store is not None:
        if dry_run:
            selection = _select(
                cfg, store, True, None, counts, release_reserved=False, glossary=glossary
            )
        else:
            with store.transaction():
                selection = _select(
                    cfg, store, False, None, counts, release_reserved=False, glossary=glossary
                )
        counts.update(
            remaining_ordinary=len(selection.ordinary),
            remaining_skills=len(selection.skills),
        )
        return counts
    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        if dry_run:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                conn.execute("BEGIN")
                selection = _select(
                    cfg, SimpleNamespace(conn=conn), True, None, counts,
                    release_reserved=False, glossary=glossary,
                )
        else:
            with WorkspaceStore(cfg.workspace_db_path) as st, st.transaction():
                selection = _select(
                    cfg, st, False, None, counts, release_reserved=False, glossary=glossary
                )
        counts.update(
            remaining_ordinary=len(selection.ordinary),
            remaining_skills=len(selection.skills),
        )
        return counts


def retry_isolated(cfg, *, mode="agent", categories=None, max_packs=None, dry_run=False,
                   open_browser=True, progress=None):
    from .auto_flow import auto_start

    if mode not in ("agent", "zip", "github", "hybrid") or (max_packs is not None and max_packs < 1):
        raise ValueError("Invalid retry mode or pack limit")
    counts = dict(auto_resolved=0, stage0_recovered=0, stage1_repaired=0, routed_review=0,
                  reserved_skipped=0, job_created=False, dry_run=dry_run)
    with lock(manifest.operation_lock(cfg), wait_seconds=30.0):
        if manifest.get_pointer(cfg).get("active"):
            raise ValueError("Close the active dispatch before retrying isolated entries")
        if dry_run:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                conn.execute("BEGIN")
                selection = _select(cfg, SimpleNamespace(conn=conn), True, categories, counts)
        else:
            with WorkspaceStore(cfg.workspace_db_path) as store, store.transaction():
                selection = _select(cfg, store, False, categories, counts)
        counts.update(eligible_ordinary=len(selection.ordinary), eligible_skills=len(selection.skills))
        if not dry_run and (selection.ordinary or selection.skills):
            result = auto_start(cfg, mode=mode, max_packs=max_packs, open_browser=open_browser,
                                progress=progress, _retry=selection)
            counts.update(result, job_created=bool(result.get("packs")))
        return counts
