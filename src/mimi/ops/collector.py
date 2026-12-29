"""Observe deliveries, reconcile receipt history, and import only complete packs."""

import json
from pathlib import Path
from sqlite3 import Error as SQLiteError
from tempfile import TemporaryDirectory
from typing import Any

from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.progress import ProgressReporter
from mimi.skill.assembly import assemble_popup_v2
from mimi.skill.state import load_skill_state, save_skill_state, skill_state_path
from mimi.skill.workflow import _digest, commit_skill_answers
from mimi.workpack.binding import compute_binding_sha256
from mimi.workpack.importer import import_responses

from . import agent_job, github, zip_bundle
from .isolation import record_isolation_case
from .manifest import (
    agent_jobs_run_dir,
    binding,
    current,
    frozen_batch,
    frozen_worker,
    partial_receipt_key,
    receipt_key,
    root,
    target_state,
    valid_dispositions,
    validate_partial_receipt,
)
from .protocol import (
    COLLECTED_PACKS_FILE,
    decode,
    digest,
    packet_type,
    response_digest,
    validate_isolation,
    verify_collapse_windows,
)


def assignments(directory, manifest, *, worker_ids=None):
    target = set(worker_ids) if worker_ids is not None else None
    return [
        frozen_worker(directory, worker)
        for worker in manifest["workers"]
        if target is None or worker["worker_id"] in target
    ]


def batch_assignments(directory, manifest, *, batch_ids=None):
    target = set(batch_ids) if batch_ids is not None else None
    return [
        frozen_batch(directory, batch)
        for batch in (manifest.get("batches") or ())
        if target is None or batch["batch_id"] in target
    ]


def expand_worker_filter(manifest, requested_ids):
    """Expand parent batch IDs (b01) to their child segment IDs (w01..w04)."""
    if not requested_ids:
        return None, None
    batches = {b["batch_id"]: list(b["worker_ids"]) for b in (manifest.get("batches") or ())}
    known_workers = {w["worker_id"] for w in manifest["workers"]}
    seg_ids = set()
    batch_ids = set()
    for raw in requested_ids:
        tid = str(raw).strip()
        if tid in batches:
            batch_ids.add(tid)
            seg_ids.update(batches[tid])
        elif tid in known_workers:
            seg_ids.add(tid)
            for bid, wids in batches.items():
                if tid in wids:
                    batch_ids.add(bid)
        else:
            raise ValueError(f"Unknown worker or batch ID: {tid!r}")
    return seg_ids, (batch_ids or None)


def _merge_hybrid_progress(manifest, target_segs, agent_prog, zip_prog, gh_prog, busy_batches):
    merged = {}
    batch_by_seg = {w["worker_id"]: w.get("batch_id") for w in manifest["workers"]}
    for bid, info in agent_prog.items():
        if bid.startswith("b"):
            merged[bid] = dict(info)
    for worker in manifest["workers"]:
        wid = worker["worker_id"]
        if target_segs is not None and wid not in target_segs:
            continue
        lanes_status = {}
        ap = agent_prog.get(wid)
        zp = zip_prog.get(wid)
        gp = gh_prog.get(wid)
        if ap:
            lanes_status["agent"] = ap
        if zp:
            lanes_status["zip"] = zp
        if gp:
            lanes_status["github"] = gp
        info = dict(ap) if ap else {}
        info["batch_id"] = batch_by_seg.get(wid)
        info["lanes_status"] = lanes_status
        info["complete_packs"] = max(
            int(ap.get("complete_packs", 0)) if ap else 0,
            int(zp.get("complete_packs", 0)) if zp else 0,
            int(gp.get("complete_packs", 0)) if gp else 0,
        )
        if gp and gp.get("pr"):
            info["pr"] = gp["pr"]
        if gp and gp.get("delivery"):
            info["github_delivery"] = gp["delivery"]
        if gp and gp.get("shard_id"):
            info["github_shard"] = gp["shard_id"]
        if zp and zp.get("delivery"):
            info["zip_delivery"] = zp["delivery"]
        if ap and (ap.get("running") or ap.get("busy")):
            info["active_in_agent"] = True
        if batch_by_seg.get(wid) in busy_batches:
            info["busy"] = True
            info["active_in_agent"] = True
        merged[wid] = info
    return merged


def observe(
    cfg,
    directory,
    manifest,
    state,
    workers,
    *,
    details=False,
    include_partial=False,
    reconcile_missing=False,
    worker_ids=None,
    lanes=None,
    tolerate_live_writes=False,
):
    mode = manifest["mode"]
    if state["status"] in {"PREPARED", "CLOSED"} or not state.get("published"):
        if include_partial:
            return {}, {}, [], 0, [], {}
        return {}, {}, [], 0, []

    if mode == "hybrid":
        target_segs, target_batches = expand_worker_filter(manifest, worker_ids)
        pub_lanes = set(state.get("published_lanes") or manifest.get("lanes") or ())
        requested_lanes = set(lanes) if lanes else pub_lanes
        active_lanes = pub_lanes & requested_lanes
        if not active_lanes:
            raise ValueError(f"Requested lane(s) {sorted(requested_lanes)} not published in this run")

        candidates = {}
        partials = {}
        archives = []
        ignored = 0
        diagnostics = []
        agent_prog, zip_prog, gh_prog = {}, {}, {}
        busy_batches = set()

        if "agent" in active_lanes:
            jobs_dir = agent_jobs_run_dir(cfg, directory, manifest)
            b_assigns = batch_assignments(directory, manifest, batch_ids=target_batches)
            received = None
            if manifest.get("version") == 2:
                # The skip file lives in the writable job. Only durable receipts
                # authorize dropping a pack from the host's current projection.
                with open_workspace_readonly(cfg.workspace_db_path) as conn:
                    received = {
                        sp["workpack_id"] for _, job, _ in b_assigns for sp in job["packs"]
                        if conn.execute("SELECT 1 FROM meta WHERE key = ?", (
                            receipt_key(manifest["run_id"], sp["workpack_id"], version=2),
                        )).fetchone()
                    }
            agent_filter = (
                (target_batches or set()) | (target_segs or set())
                if (target_batches or target_segs)
                else None
            )
            try:
                if include_partial:
                    a_cands, agent_prog, a_partials = agent_job.observe(
                        directory,
                        b_assigns,
                        details=details,
                        jobs_dir=jobs_dir,
                        include_partial=True,
                        reconcile_missing=reconcile_missing,
                        worker_ids=agent_filter,
                        tolerate_live_writes=tolerate_live_writes,
                        is_hybrid_batches=True,
                        received_packs=received,
                    )
                    partials.update(a_partials)
                else:
                    a_cands, agent_prog = agent_job.observe(
                        directory,
                        b_assigns,
                        details=details,
                        jobs_dir=jobs_dir,
                        reconcile_missing=reconcile_missing,
                        worker_ids=agent_filter,
                        tolerate_live_writes=tolerate_live_writes,
                        is_hybrid_batches=True,
                        received_packs=received,
                    )
                for bid, binfo in agent_prog.items():
                    if binfo.get("busy"):
                        busy_batches.add(bid)
                for pid, items in a_cands.items():
                    candidates.setdefault(pid, []).extend(items)
            except (OSError, ValueError) as exc:
                if active_lanes == {"agent"}:
                    raise
                diagnostics.append(f"Agent observation skipped: {exc}")

        filtered_workers = [
            w for w in workers if target_segs is None or w[1]["worker_id"] in target_segs
        ]

        if "zip" in active_lanes:
            z_cands, archives, ignored, z_diags = zip_bundle.observe(
                root(cfg), manifest["run_id"], filtered_workers,
            )
            diagnostics.extend(z_diags)
            for pid, items in z_cands.items():
                tagged = [(raw, reply, {**prov, "lane": "zip"}) for raw, reply, prov in items]
                candidates.setdefault(pid, []).extend(tagged)
            for _, job, _ in filtered_workers:
                wid = job["worker_id"]
                count = sum(spec["workpack_id"] in z_cands for spec in job["packs"])
                zip_prog[wid] = {
                    "complete_packs": count,
                    "delivery": "ZIP ready in inbox" if count else "Awaiting ZIP",
                }

        if "github" in active_lanes and github.is_published(state):
            try:
                g_cands, gh_prog = github.Board(cfg.ops.credential_name).observe(
                    manifest, state, workers, target_worker_ids=target_segs,
                )
                for pid, items in g_cands.items():
                    tagged = [(raw, reply, {**prov, "lane": "github"}) for raw, reply, prov in items]
                    candidates.setdefault(pid, []).extend(tagged)
            except (OSError, ValueError) as exc:
                if active_lanes == {"github"}:
                    raise
                diagnostics.append(f"GitHub observation unavailable: {exc}")

        progress = _merge_hybrid_progress(
            manifest, target_segs, agent_prog, zip_prog, gh_prog, busy_batches,
        )
        if include_partial:
            return candidates, progress, archives, ignored, diagnostics, partials
        return candidates, progress, archives, ignored, diagnostics

    if mode == "agent":
        jobs_dir = agent_jobs_run_dir(cfg, directory, manifest)
        target_segs = set(worker_ids) if worker_ids else None
        if include_partial:
            candidates, progress, partials = agent_job.observe(
                directory,
                workers,
                details=details,
                jobs_dir=jobs_dir,
                include_partial=True,
                reconcile_missing=reconcile_missing,
                worker_ids=target_segs,
                tolerate_live_writes=tolerate_live_writes,
            )
            return candidates, progress, [], 0, [], partials
        candidates, progress = agent_job.observe(
            directory,
            workers,
            details=details,
            jobs_dir=jobs_dir,
            reconcile_missing=reconcile_missing,
            worker_ids=target_segs,
            tolerate_live_writes=tolerate_live_writes,
        )
        return candidates, progress, [], 0, []
    if mode == "zip":
        target_segs = set(worker_ids) if worker_ids else None
        filtered_workers = [
            w for w in workers if target_segs is None or w[1]["worker_id"] in target_segs
        ]
        candidates, archives, ignored, diagnostics = zip_bundle.observe(
            root(cfg), manifest["run_id"], filtered_workers,
        )
        progress = {}
        for _, job, _ in filtered_workers:
            count = sum(spec["workpack_id"] in candidates for spec in job["packs"])
            progress[job["worker_id"]] = {
                "complete_packs": count, "delivery": "Returned and checked" if count else "Awaiting ZIP",
            }
        if include_partial:
            return candidates, progress, archives, ignored, diagnostics, {}
        return candidates, progress, archives, ignored, diagnostics
    target_segs = set(worker_ids) if worker_ids else None
    candidates, progress = github.Board(cfg.ops.credential_name).observe(
        manifest, state, workers, target_worker_ids=target_segs,
    )
    if include_partial:
        return candidates, progress, [], 0, [], {}
    return candidates, progress, [], 0, []


def inventory(conn, manifest, manifest_sha, candidates):
    version = manifest.get("version", 1)
    receipts, ready = {}, {}
    packs = {
        spec["workpack_id"]: (worker["worker_id"], spec)
        for worker in manifest["workers"] for spec in worker["packs"]
    }
    for pid, (worker, pack) in packs.items():
        key = receipt_key(manifest["run_id"], pid, version=version)
        saved = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        replies = candidates.get(pid, [])
        if saved is not None:
            try:
                receipt = decode(saved["value"].encode("utf-8"))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{pid}: committed receipt is corrupt ({exc})") from exc
            if (
                not isinstance(receipt, dict)
                or not valid_dispositions(receipt, version)
                or (version == 2 and receipt.get("linked_sha256") != pack["linked_sha256"])
                or receipt.get("manifest_sha256") != manifest_sha
                or receipt.get("binding_sha256") != pack["binding_sha256"]
                or receipt.get("worker_id") != worker
                or not isinstance(receipt.get("targets"), (dict, list))
                or sorted(receipt["targets"]) != sorted(pack["target_ids"])
                or not isinstance(receipt.get("canonical_sha256"), str)
            ):
                raise ValueError(f"{pid}: committed receipt disagrees with frozen manifest")
            same_lane_replies = [
                (raw, reply, origin)
                for raw, reply, origin in replies
                if (origin.get("lane") or manifest["mode"]) == receipt.get("mode", manifest["mode"])
            ]
            canonical = {response_digest(reply) for _, reply, _ in same_lane_replies}
            if (
                canonical and canonical != {receipt["canonical_sha256"]}
                or any(
                    origin.get("correction") and origin["pr"] != receipt.get("pr")
                    for _, _, origin in same_lane_replies
                )
            ):
                raise ValueError(f"{pid}: delivered response conflicts with its committed receipt")
            receipts[pid] = receipt
            continue
        if len({response_digest(reply) for _, reply, _ in replies}) > 1:
            prio = {"agent": 0, "zip": 1, "github": 2}
            replies = [min(replies, key=lambda item: prio.get(item[2].get("lane") or manifest["mode"], 9))]
        collapsed = {}
        if version == 2:
            for raw, reply, origin in replies:
                agent = (origin.get("lane") or manifest["mode"]) == "agent"
                if (decode(raw) != reply or origin["worker_id"] != worker
                        or reply.get("binding_sha256") != pack["binding_sha256"]
                        or reply.get("workpack_id") != pid
                        or not isinstance(reply.get("translations"), list)
                        or (agent and (reply.get("protocol_version") != 2 or not isinstance(reply.get("isolated"), list)))
                        or (not agent and "isolated" in reply)):
                    raise ValueError(f"{pid}: invalid response binding")
                field = "id" if packet_type(pack) == "skill_effects" else "entry_id"
                if any(not isinstance(r, dict) or field not in r or {"isolated", "hold"} & r.keys()
                       or (agent and not isinstance(r.get("en"), str))
                       for r in reply["translations"]):
                    raise ValueError(f"{pid}: invalid translation disposition")
                ids = [r[field] for r in reply["translations"]]
                for item in reply.get("isolated", []):
                    validate_isolation(item)
                    if field not in item or ({"entry_id", "id", "en", "hold", "clause_en", "isolated"} - {field}) & item.keys():
                        raise ValueError(f"{pid}: overlapping dispositions")
                    ids.append(item[field])
                if sorted(ids) != sorted(pack["entry_ids"]) or len(ids) != len(set(ids)):
                    raise ValueError(f"{pid}: missing or duplicate representatives")
                if agent:
                    attempts = {r[field]: (r["en"], False) for r in reply["translations"]}
                    attempts.update({r[field]: (r["prior_attempt"], r["truncated"]) for r in reply["isolated"]})
                    collapsed.update(verify_collapse_windows(pid, origin.get("host_windows"), attempts))
        if replies:
            raw, reply, provenance = replies[0]
            if provenance["worker_id"] != worker:
                raise ValueError(f"{pid}: wrong worker")
            lane = provenance.get("lane") or manifest["mode"]
            ready[pid] = (raw, {
                "key": key, "version": version, "manifest_sha256": manifest_sha,
                "binding_sha256": pack["binding_sha256"], "linked_sha256": pack["linked_sha256"],
                "raw_sha256": digest(raw),
                "canonical_sha256": response_digest(reply),
                "mode": lane, **provenance,
                **({"host_collapsed": collapsed} if collapsed else {}),
            })
    return packs, receipts, ready


def review(conn, receipts, *, details=False):
    counts = {"isolated": 0, "drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0}
    rows = []
    for pid, receipt in receipts.items():
        groups = {
            eid: (representative, sorted(ids))
            for representative, ids in receipt.get("linked_groups", {}).items() for eid in ids
        } if details else {}
        for eid in receipt["targets"]:
            if isinstance(receipt["targets"], dict) and receipt["targets"][eid] == "ISOLATED":
                counts["isolated"] += 1
                continue
            row = conn.execute(
                """
                SELECT e.entry_id, e.decoded_jp, e.field_path, t.en_text, t.status, t.validation_json
                FROM entries e LEFT JOIN translations t USING(entry_id) WHERE e.entry_id = ?
                """,
                (eid,),
            ).fetchone()
            if row is None:
                continue
            status = row["status"]
            validation = decode((row["validation_json"] or "{}").encode("utf-8"))
            if status == "FLAGGED":
                counts["hard_flags"] += 1
            elif status == "DRAFT":
                counts["drafts"] += 1
                counts["soft_flags"] += bool(validation.get("soft_flags")) and not (
                    validation.get("warning_review") or {}
                ).get("acknowledged", False)
            elif status in {"APPROVED", "REVIEWED"}:
                counts["approved"] += 1
            if details:
                representative, siblings = groups.get(eid, (eid, [eid]))
                source = row["decoded_jp"]
                rows.append({
                    "workpack_id": pid, "representative_id": representative, "linked_entry_ids": siblings,
                    "source_boundary_whitespace": source.strip() != source, **dict(row),
                })
    return counts, rows


def load_partial_receipts(conn, manifest, manifest_sha, packs, receipts):
    """Load and strictly validate committed partial ops receipts for unreceipted ordinary packs."""
    partial_receipts = {}
    run_id = manifest["run_id"]
    for pid, (wid, spec) in packs.items():
        if pid in receipts or packet_type(spec) == "skill_effects":
            continue
        p_key = partial_receipt_key(run_id, pid, version=manifest.get("version", 1))
        saved = conn.execute("SELECT value FROM meta WHERE key = ?", (p_key,)).fetchone()
        if saved is None:
            continue
        try:
            partial_receipts[pid] = validate_partial_receipt(
                saved["value"], manifest_sha=manifest_sha, spec=spec, worker_id=wid, version=manifest.get("version", 1),
            )
        except ValueError as exc:
            raise ValueError(f"{pid}: {exc}") from exc
    return partial_receipts


def verify_pending(conn, manifest, identity, packs, receipts, *, worker_ids=None, partial_receipts=None):
    target_set = set(worker_ids) if worker_ids is not None else None
    partials = (
        partial_receipts
        if partial_receipts is not None
        else load_partial_receipts(conn, manifest, None, packs, receipts)
    )
    for pid, (wid, spec) in packs.items():
        if pid in receipts:
            continue
        if target_set is not None and wid not in target_set:
            continue
        if packet_type(spec) == "skill_effects":
            continue
        record = binding(conn, pid, identity, manifest["generation"], frozen_v1=manifest.get("version") == 1)
        partial_rec = partials.get(pid)
        linked, targets = target_state(
            conn,
            pid,
            record,
            check_live=True,
            partial_target_states=(partial_rec["target_states"] if partial_rec is not None else None),
        )
        row = conn.execute("SELECT status FROM workpacks WHERE workpack_id = ?", (pid,)).fetchone()
        allowed_statuses = {"OPEN", "IMPORTED"} if partial_rec is not None else {"OPEN"}
        if (
            not row or row["status"] not in allowed_statuses or record.binding_sha256 != spec["binding_sha256"]
            or list(record.representative_entry_ids) != spec["entry_ids"] or sorted(targets) != sorted(spec["target_ids"])
            or compute_binding_sha256(linked) != spec["linked_sha256"]
        ):
            raise ValueError(f"{pid}: local binding changed or workpack was imported externally")


def _resolve_skill_item_en(item, skill_state):
    """Resolve 'en' from a skill_effects reply item, assembling clause_en-only payloads."""
    if "en" in item:
        return item["en"], item.get("clause_en")
    clause_en = item.get("clause_en")
    if clause_en is None:
        raise ValueError(f"Skill item {item.get('id')!r} missing both 'en' and 'clause_en'")
    group = (skill_state.get("groups") or {}).get(str(item["id"]))
    if not group or not group.get("clauses"):
        raise ValueError(f"Skill group {item['id']!r} lacks clauses metadata for clause_en assembly")
    assembled = assemble_popup_v2(group.get("cast_time"), list(group["clauses"]), list(clause_en))
    return assembled, list(clause_en)


_SKILL_JOURNAL = "ops_skill_journal:v2"


def reconcile_skill_journal(cfg):
    """Roll forward the exact state bytes committed with a v2 receipt set."""
    from mimi.xuat.archiver import _durable_write_bytes

    if not cfg.workspace_db_path.is_file():
        return
    with open_workspace_readonly(cfg.workspace_db_path) as db:
        if not db.execute("SELECT 1 FROM meta WHERE key=?", (_SKILL_JOURNAL,)).fetchone():
            return
    with WorkspaceStore(cfg.workspace_db_path) as store, store.transaction() as conn:
        saved = conn.execute("SELECT value FROM meta WHERE key=?", (_SKILL_JOURNAL,)).fetchone()
        if not saved:
            return
        job = json.loads(saved[0])
        path = skill_state_path(cfg)
        after = job["state"].encode()
        if (not job["receipts"] or digest(after) != job["after_sha256"]
                or str(path.resolve()) != job["path"]):
            raise ValueError("Invalid skill journal")
        for key, sha in job["receipts"].items():
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            if not key.startswith("ops_receipt:v2:") or not row or digest(row[0].encode()) != sha:
                raise ValueError("Skill journal receipt mismatch")
        current_sha = digest(path.read_bytes())
        if current_sha == job["before_sha256"]:
            _durable_write_bytes(path, after)
        if digest(path.read_bytes()) != job["after_sha256"]:
            raise ValueError("Skill state drift during journal reconciliation")
        conn.execute("DELETE FROM meta WHERE key=?", (_SKILL_JOURNAL,))


def collect(
    cfg,
    glossary,
    directory,
    manifest,
    manifest_sha,
    state,
    *,
    dry_run,
    require_all,
    promote_clean=False,
    include_partial=False,
    reconcile_missing=False,
    worker_ids=None,
    lanes=None,
    tolerate_live_writes=False,
    progress: ProgressReporter | None = None,
):
    version = manifest.get("version", 1)
    if not dry_run:
        reconcile_skill_journal(cfg)
    if not state.get("published") or state["status"] == "CLOSED":
        raise ValueError("Only a published dispatch can be collected")
    identity = current(cfg, glossary)
    if any(manifest[key] != value for key, value in identity.items()):
        raise ValueError("Dispatch snapshot, profile or glossary changed. Close and dispatch again.")
    target_segs, target_batches = (
        expand_worker_filter(manifest, worker_ids)
        if manifest["mode"] == "hybrid" and worker_ids
        else (set(worker_ids) if worker_ids else None, None)
    )
    if manifest["mode"] == "hybrid":
        pub_lanes = set(state.get("published_lanes") or manifest.get("lanes") or ())
        eff_lanes = pub_lanes & (set(lanes) if lanes else pub_lanes)
        need_workers = bool(eff_lanes & {"zip", "github"})
        workers = (
            assignments(directory, manifest, worker_ids=target_segs if "github" not in eff_lanes else None)
            if need_workers
            else []
        )
    else:
        workers = assignments(
            directory,
            manifest,
            worker_ids=target_segs if manifest["mode"] != "github" else None,
        )
    if include_partial:
        candidates, progress_map, archives, ignored, diagnostics, partials = observe(
            cfg,
            directory,
            manifest,
            state,
            workers,
            details=True,
            include_partial=True,
            reconcile_missing=reconcile_missing,
            worker_ids=worker_ids,
            lanes=lanes,
            tolerate_live_writes=tolerate_live_writes,
        )
    else:
        candidates, progress_map, archives, ignored, diagnostics = observe(
            cfg,
            directory,
            manifest,
            state,
            workers,
            reconcile_missing=reconcile_missing,
            worker_ids=worker_ids,
            lanes=lanes,
            tolerate_live_writes=tolerate_live_writes,
        )
        partials = {}
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        conn.execute("BEGIN")
        packs, receipts, ready = inventory(conn, manifest, manifest_sha, candidates)
        partial_receipts = load_partial_receipts(conn, manifest, manifest_sha, packs, receipts)
        verify_pending(
            conn, manifest, identity, packs, receipts,
            worker_ids=target_segs, partial_receipts=partial_receipts,
        )
        counts, _ = review(conn, receipts)
    missing = sorted(packs.keys() - receipts.keys() - ready.keys())
    result = {
        "committed": False, "ready": sorted(ready), "new_packs": [], "already_received": sorted(receipts),
        "pending": missing, "cleanup_pending": [], "workers": progress_map, "ignored_archives": ignored,
        "diagnostics": diagnostics, "skill_verified": 0, "skill_held": 0, "skill_errors": {},
        "partial_ordinary_committed": False, **counts,
    }
    if require_all and missing:
        return 5, dict(result, next_action="Wait for or repair missing deliveries"), receipts
    if dry_run:
        return 0, dict(result, validation="pending", next_action="Run collect to apply ready packs"), receipts

    ready_ordinary = {pid: val for pid, val in ready.items() if packet_type(packs[pid][1]) != "skill_effects"}
    ready_skill = {pid: val for pid, val in ready.items() if packet_type(packs[pid][1]) == "skill_effects"}
    partial_ordinary = {
        pid: info for pid, info in partials.items()
        if pid not in receipts and pid not in ready and info["pack_type"] != "skill_effects" and info["reply"]["translations"]
    }
    partial_skill = {
        pid: info for pid, info in partials.items()
        if pid not in receipts and pid not in ready and info["pack_type"] == "skill_effects"
    }

    committed_packs = []

    if ready_ordinary:
        by_lane: dict[str, dict[str, Any]] = {}
        for pid, val in ready_ordinary.items():
            lane = val[1].get("lane") or manifest["mode"]
            by_lane.setdefault(str(lane), {})[pid] = val
        for lane, lane_ready in sorted(by_lane.items()):
            lane_origin = f"worker_{lane}"
            with TemporaryDirectory(prefix="stage-", dir=directory) as stage:
                staged = Path(stage)
                for pid, (raw, _) in lane_ready.items():
                    (staged / f"{pid}.response.json").write_bytes(raw)
                with WorkspaceStore(cfg.workspace_db_path) as store:
                    imported = import_responses(
                        store=store, responses_dir=staged, glossary=glossary, val_config=cfg.validation,
                        newline_strip=cfg.newline_strip,
                        origin=lane_origin, promote_clean=promote_clean, expected_packs=set(lane_ready),
                        require_complete_packs=True,
                        ops_receipts={
                            pid: {
                                **ctx,
                                "partial_key": partial_receipt_key(manifest["run_id"], pid, version=version),
                                **(
                                    {"assignment_sha256": packs[pid][1]["assignment_sha256"]}
                                    if packs[pid][1].get("assignment_sha256")
                                    else {}
                                ),
                            }
                            for pid, (_, ctx) in lane_ready.items()
                        },
                        allow_ops_promote=promote_clean,
                        assignments_dir=directory / "assignments",
                        reports_dir=cfg.reports_dir,
                    )
                if imported.parse_errors:
                    return 5, dict(result, errors=imported.parse_errors,
                                   next_action="Resolve strict import errors"), receipts
            committed_packs.extend(sorted(lane_ready))

    if partial_ordinary:
        partial_lane = "agent" if manifest["mode"] == "hybrid" else manifest["mode"]
        partial_origin = f"worker_{partial_lane}"
        to_import_partial = {}
        already_committed_partial = []
        for pid, info in partial_ordinary.items():
            p_canonical = response_digest(info["reply"])
            existing_p = partial_receipts.get(pid)
            if existing_p is not None and existing_p.get("canonical_sha256") == p_canonical:
                already_committed_partial.append(pid)
            else:
                to_import_partial[pid] = (info, p_canonical)
        if already_committed_partial:
            result["partial_ordinary_committed"] = True
            result["committed"] = True
        if to_import_partial:
            partial_contexts = {}
            for pid, (info, p_canonical) in to_import_partial.items():
                wid, spec = packs[pid]
                partial_contexts[pid] = {
                    "key": partial_receipt_key(manifest["run_id"], pid, version=version),
                    "full_key": receipt_key(manifest["run_id"], pid, version=version),
                    "version": version,
                    "manifest_sha256": manifest_sha,
                    "binding_sha256": spec["binding_sha256"],
                    "linked_sha256": spec["linked_sha256"],
                    "worker_id": wid,
                    "raw_sha256": digest(info["raw"]),
                    "canonical_sha256": p_canonical,
                    "mode": partial_lane,
                    **(
                        {"assignment_sha256": spec["assignment_sha256"]}
                        if spec.get("assignment_sha256")
                        else {}
                    ),
                }
            with TemporaryDirectory(prefix="stage-partial-", dir=directory) as stage:
                staged = Path(stage)
                for pid, (info, _p_canonical) in to_import_partial.items():
                    (staged / f"{pid}.response.json").write_bytes(info["raw"])
                with WorkspaceStore(cfg.workspace_db_path) as store:
                    imported_p = import_responses(
                        store=store, responses_dir=staged, glossary=glossary, val_config=cfg.validation,
                        newline_strip=cfg.newline_strip,
                        origin=partial_origin, promote_clean=promote_clean,
                        expected_packs=set(to_import_partial),
                        require_complete_packs=False,
                        ops_receipts=None,
                        ops_partial_receipts=partial_contexts,
                        allow_ops_promote=promote_clean,
                        assignments_dir=directory / "assignments",
                        reports_dir=cfg.reports_dir,
                    )
                if imported_p.parse_errors:
                    return 5, dict(result, errors=imported_p.parse_errors,
                                   next_action="Resolve strict partial import errors"), receipts
                if imported_p.entries_imported > 0:
                    result["partial_ordinary_committed"] = True
                    result["committed"] = True

    def collect_skills():
        s_path = skill_state_path(cfg)
        before_sha = digest(s_path.read_bytes()) if version == 2 and s_path.is_file() else None
        s_state = load_skill_state(s_path)
        if s_state is None:
            result.update(errors=["Missing data/skill_effects/state.json"],
                          next_action="Run auto-sync before collecting skill effects")
            return False

        skill_cases = {}
        if version == 2:
            if partial_skill:
                raise ValueError("Incomplete v2 skill disposition set")
            for pid, (raw, ctx) in ready_skill.items():
                ids = packs[pid][1]["entry_ids"]
                groups = s_state["groups"]
                if any(gid not in groups or groups[gid].get("removed")
                       or groups[gid]["status"] not in ("PENDING", "STALE") for gid in ids):
                    raise ValueError(f"{pid}: skill target no longer pending")
                live_sha = _digest(dict(pack_type="skill_effects", db_sha256=s_state.get("last_synced_db_sha256", ""),
                                        items=[(gid, groups[gid]["group_content_sha256"]) for gid in ids]))
                if live_sha != ctx["binding_sha256"] or live_sha != ctx["linked_sha256"]:
                    raise ValueError(f"{pid}: skill group binding drift")
                reply = decode(raw)
                skill_cases[pid] = {item["id"]: item for item in reply.get("isolated", [])}
                for item in reply["translations"]:
                    gid = item["id"]
                    if gid in ctx.get("host_collapsed", {}):
                        en = item["en"]
                        skill_cases[pid][gid] = dict(
                            code="SUSPECT_DUPLICATE_COLLAPSE", reason="Duplicate translation in frozen window",
                            prior_attempt=en, prior_attempt_sha256=digest(en.encode()), truncated=False,
                        )

        def _commit_skill_batch(batch_ready, batch_partial, lane_origin):
            skill_answers = {}
            skill_clause_answers = {}
            skill_holds = {}
            pack_item_ids = {}
            for pid, (raw, _) in batch_ready.items():
                obj = decode(raw)
                ids = []
                for item in obj["translations"]:
                    if item["id"] in skill_cases.get(pid, {}):
                        continue
                    en_val, c_val = _resolve_skill_item_en(item, s_state)
                    skill_answers[item["id"]] = en_val
                    if c_val is not None:
                        skill_clause_answers[item["id"]] = c_val
                    ids.append(item["id"])
                pack_item_ids[pid] = ids
            for _pid, info in batch_partial.items():
                for item in info["reply"]["translations"]:
                    en_val, c_val = _resolve_skill_item_en(item, s_state)
                    skill_answers[item["id"]] = en_val
                    if c_val is not None:
                        skill_clause_answers[item["id"]] = c_val
                for gid, reason in info["holds"].items():
                    skill_holds[gid] = reason or "Held by worker"
            if not skill_answers and not skill_holds:
                return {"verified": [], "held": [], "errors": {}}, pack_item_ids
            sk_res = commit_skill_answers(
                state_path=s_path if version == 1 else None,
                skill_state=s_state,
                answers=skill_answers,
                clause_answers=skill_clause_answers or None,
                holds=skill_holds,
                origin=lane_origin,
                progress=progress,
            )
            return sk_res, pack_item_ids

        skill_errors = {}
        total_verified = 0
        total_held = 0
        skill_receipts_to_write = []
        skill_packs = []
        now = utc_now_iso()

        skill_by_lane: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        for pid, val in ready_skill.items():
            lane = str(val[1].get("lane") or manifest["mode"])
            r_map, p_map = skill_by_lane.setdefault(lane, ({}, {}))
            r_map[pid] = val
        if partial_skill:
            p_lane = "agent" if manifest["mode"] == "hybrid" else manifest["mode"]
            r_map, p_map = skill_by_lane.setdefault(p_lane, ({}, {}))
            p_map.update(partial_skill)

        for lane, (r_map, p_map) in sorted(skill_by_lane.items()):
            sk_res, pack_item_ids = _commit_skill_batch(r_map, p_map, f"worker_{lane}")
            verified_set = set(sk_res["verified"])
            total_verified += len(verified_set)
            total_held += len(sk_res["held"])
            skill_errors.update(sk_res["errors"])
            for pid, (_, ctx) in r_map.items():
                ids = pack_item_ids.get(pid, [])
                isolated = skill_cases.get(pid, {})
                if (ids or isolated) and all(iid in verified_set for iid in ids):
                    rec = {k: v for k, v in ctx.items() if k not in {"key", "host_windows", "host_collapsed"}}
                    rec.update(
                        collected_at=now,
                        pack_status="VALIDATED",
                        pack_type="skill_effects",
                        targets={iid: "VERIFIED" for iid in ids} | dict.fromkeys(isolated, "ISOLATED"),
                    )
                    skill_receipts_to_write.append(
                        (ctx["key"], json.dumps(rec, ensure_ascii=False, sort_keys=True))
                    )
                    skill_packs.append(pid)

        result["skill_verified"] = total_verified
        result["skill_held"] = total_held
        result["skill_errors"] = skill_errors
        if version == 2 and (skill_errors or len(skill_receipts_to_write) != len(ready_skill)):
            result.update(skill_verified=0, skill_held=0, errors=["Skill verification failed"],
                          next_action="Repair rejected skill responses")
            return False
        if version == 1 and (total_verified or total_held):
            result["committed"] = True

        if skill_receipts_to_write:
            with WorkspaceStore(cfg.workspace_db_path) as store:
                with store.transaction() as conn:
                    if version == 2:
                        if digest(s_path.read_bytes()) != before_sha:
                            raise ValueError("Skill state changed during verification")
                        for pid, cases in skill_cases.items():
                            for gid in packs[pid][1]["entry_ids"]:
                                if gid not in cases and s_state["groups"][gid]["status"] == "VERIFIED":
                                    conn.execute("""
                                        UPDATE isolation_ledger SET state='RESOLVED', resolved_at=?, updated_at=?,
                                            reserved_dispatch_id=NULL, resolution_note='Validated skill import'
                                        WHERE target_type='skill_group' AND target_id=? AND source_sha256=?
                                          AND state IN ('OPEN','RESERVED')
                                    """, (now, now, gid, s_state["groups"][gid]["group_content_sha256"]))
                            for gid, evidence in cases.items():
                                record_isolation_case(
                                    conn, dispatch_id=manifest["run_id"], workpack_id=pid,
                                    target_type="skill_group", target_id=gid,
                                    source_sha256=s_state["groups"][gid]["group_content_sha256"],
                                    submission_sha256=ready_skill[pid][1]["canonical_sha256"],
                                    reason_code=evidence["code"], reason_detail=evidence["reason"],
                                    prior_attempt=evidence["prior_attempt"], truncated=evidence["truncated"],
                                    prior_attempt_sha256=evidence["prior_attempt_sha256"])
                        if total_verified:
                            with TemporaryDirectory(dir=directory) as stage:
                                staged = Path(stage) / "state.json"
                                save_skill_state(staged, s_state)
                                after = staged.read_bytes()
                            job = dict(path=str(s_path.resolve()), before_sha256=before_sha,
                                       after_sha256=digest(after), state=after.decode(),
                                       receipts={k: digest(v.encode()) for k, v in skill_receipts_to_write})
                            conn.execute("INSERT INTO meta(key,value) VALUES (?,?)", (_SKILL_JOURNAL, json.dumps(job)))
                    conn.executemany(
                        "INSERT INTO meta(key, value) VALUES (?, ?)",
                        skill_receipts_to_write,
                    )
            committed_packs.extend(skill_packs)
            if version == 2 and total_verified:
                reconcile_skill_journal(cfg)
        return True

    # Ordinary receipts are already durable. Always refresh and clean up their
    # deliveries, even when a subsequent skill batch cannot be verified.
    skill_failed = False
    if ready_skill or partial_skill:
        try:
            skill_failed = not collect_skills()
        except (OSError, SQLiteError, ValueError) as exc:
            skill_failed = True
            result.update(errors=[str(exc)], next_action="Repair or retry skill collection")
            if version == 2 and not set(ready_skill).intersection(committed_packs):
                result.update(skill_verified=0, skill_held=0)

    if committed_packs:
        result.update(committed=True, new_packs=sorted(set(committed_packs)))
        try:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                _, receipts, _ = inventory(conn, manifest, manifest_sha, candidates)
                counts, _ = review(conn, receipts)
        except (OSError, SQLiteError, ValueError, KeyError) as exc:
            return 5, dict(result, cleanup_pending=["Receipt refresh failed"],
                           diagnostics=[*diagnostics, str(exc)], next_action="Retry collection bookkeeping"), receipts
    elif result["partial_ordinary_committed"]:
        with open_workspace_readonly(cfg.workspace_db_path) as conn:
            counts, _ = review(conn, receipts)

    # Sync .collected_packs.json into affected Hybrid Agent batch folders so live Agents auto-skip them.
    sync_cleanup = []
    if (
        manifest["mode"] == "hybrid"
        and "agent" in (state.get("published_lanes") or manifest.get("lanes") or ())
        and receipts
    ):
        jobs_dir = agent_jobs_run_dir(cfg, directory, manifest)
        batch_by_pid = {
            pack["workpack_id"]: batch["batch_id"]
            for batch in (manifest.get("batches") or ())
            for pack in batch["packs"]
        }
        valid_by_batch = {
            batch["batch_id"]: {pack["workpack_id"] for pack in batch["packs"]}
            for batch in (manifest.get("batches") or ())
        }
        collected_by_batch: dict[str, set[str]] = {}
        for pid in receipts:
            bid = batch_by_pid.get(pid)
            if bid:
                collected_by_batch.setdefault(bid, set()).add(pid)
        for bid, pids in sorted(collected_by_batch.items()):
            try:
                agent_job.sync_collected_packs(
                    jobs_dir,
                    [bid],
                    pids,
                    valid_pack_ids_by_target={bid: valid_by_batch.get(bid, set())},
                )
            except (OSError, ValueError) as exc:
                msg = f"Could not sync {bid}/{COLLECTED_PACKS_FILE}: {exc}"
                diagnostics.append(msg)
                sync_cleanup.append(msg)

    cleanup = [*sync_cleanup, *zip_bundle.archive_consumed(root(cfg), manifest["run_id"], archives, receipts)]
    result.update(counts, cleanup_pending=cleanup)
    if cleanup:
        return 5, dict(result, next_action="Retry collection bookkeeping"), receipts
    if skill_failed:
        return 5, result, receipts
    unresolved = counts["hard_flags"] or counts["soft_flags"] or bool(result["skill_errors"]) or any(
        details.get("held") for details in progress_map.values()
    )
    action = "Review flagged or held entries" if unresolved else (
        "Review imported drafts locally" if counts["drafts"] else
        "Wait for pending deliveries" if missing else "All deliveries accounted for"
    )
    return (5 if unresolved else 0), dict(result, next_action=action), receipts
