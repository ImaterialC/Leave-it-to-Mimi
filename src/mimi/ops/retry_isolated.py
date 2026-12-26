"""Explicit retry of current isolation cases. Caller owns no dispatch locks."""
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace

from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.db.store import WorkspaceStore
from mimi.skill.state import load_skill_state, skill_state_path

from . import manifest, rescue
from .isolation import ledger_available
from .protocol import decode, digest, encode, lock


@dataclass
class _Selection:
    ordinary: dict = field(default_factory=dict)
    skills: dict = field(default_factory=dict)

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
            yield


def _valid(row, text):
    return (not rescue._is_drifted(row) and rescue._is_clean_candidate(row, text)
            and rescue.validate_global_translation(row, text)[0])


def _ordinary(row, group):
    text = row["en_text"] or ""
    if row["tl_status"] in ("REVIEWED", "APPROVED") and _valid(row, text):
        return "independently_resolved", None
    protected = row["tl_status"] == "APPROVED" or row["tl_origin"] == "human"
    stale = row["tl_status"] == "STALE" and rescue._is_drifted(row)
    if (protected and not stale) or (row["tl_status"] == "REVIEWED" and not rescue._is_drifted(row)):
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


def _select(cfg, store, dry_run, categories, counts):
    conn = store.conn
    selection = _Selection()
    if not ledger_available(conn):
        return selection
    now = manifest.timestamp()
    if not dry_run:
        conn.execute("""UPDATE isolation_ledger SET state='OPEN', reserved_dispatch_id=NULL,
                        updated_at=? WHERE state='RESERVED'""", (now,))
    cases = defaultdict(list)
    for case in conn.execute("""SELECT * FROM isolation_ledger WHERE state!='RESOLVED'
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
    if any(k[0] == "ordinary" for k in cases):
        latest = conn.execute("SELECT MAX(snapshot_id) FROM snapshots").fetchone()[0]
        for row in rescue._load_active_rows(store, include_skill_action_literals=cfg.include_skill_action_literals):
            if row["last_snapshot_id"] != latest:
                continue
            rows[row["entry_id"]] = row
            if row["export_mode"] == "literal":
                siblings[rescue._effective_ksha(row, cfg.newline_strip)].append(row)
    for (kind, target, sha), history in cases.items():
        pending = [c for c in history if c["state"] != "REVIEW"]
        if not pending:
            continue
        skill = kind == "skill_group"
        row = (groups if skill else rows).get(target)
        if categories and row and ("SkillEffects" if skill else row["category"]) not in categories:
            continue
        winner = None
        if not row or row.get("removed") or row["group_content_sha256" if skill else "source_sha256"] != sha:
            note = "source_changed_or_inactive"
        elif len(pending) != len(history):
            note = "protected_conflict"
        elif skill:
            status = row["status"]
            note = None if status in ("PENDING", "STALE") else (
                "independently_resolved" if status == "VERIFIED" else "protected_conflict")
        else:
            group = siblings[rescue._effective_ksha(row, cfg.newline_strip)] if row["export_mode"] == "literal" else []
            note, winner = _ordinary(row, group)
        if not note:
            (selection.skills if skill else selection.ordinary)[target] = pending
            continue
        review = note == "protected_conflict"
        counts["routed_review" if review else "stage1_repaired" if winner else "auto_resolved"] += len(pending)
        if dry_run:
            continue
        if winner:
            rescue.delete_warning_ack(conn, target)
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


def retry_isolated(cfg, *, mode="agent", categories=None, max_packs=None, dry_run=False,
                   open_browser=True, progress=None):
    from .auto_flow import auto_start

    if mode not in ("agent", "zip", "github", "hybrid") or (max_packs is not None and max_packs < 1):
        raise ValueError("Invalid retry mode or pack limit")
    counts = dict(auto_resolved=0, stage1_repaired=0, routed_review=0, reserved_skipped=0,
                  job_created=False, dry_run=dry_run)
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
