"""Observe deliveries, reconcile receipt history, and import only complete packs."""

from pathlib import Path
from sqlite3 import Error as SQLiteError
from tempfile import TemporaryDirectory

from mimi.db.store import WorkspaceStore
from mimi.extract.glossary_sync import open_workspace_readonly
from mimi.workpack.binding import compute_binding_sha256
from mimi.workpack.importer import import_responses

from . import agent_job, github, zip_bundle
from .manifest import agent_jobs_run_dir, binding, current, frozen_worker, root, target_state
from .protocol import VERSION, decode, digest, response_digest


def assignments(directory, manifest):
    return [frozen_worker(directory, worker) for worker in manifest["workers"]]


def observe(cfg, directory, manifest, state, workers, *, details=False):
    mode = manifest["mode"]
    if state["status"] in {"PREPARED", "CLOSED"} or not state.get("published"):
        return {}, {}, [], 0, []
    if mode == "agent":
        jobs_dir = agent_jobs_run_dir(cfg, directory, manifest)
        candidates, progress = agent_job.observe(directory, workers, details=details, jobs_dir=jobs_dir)
        return candidates, progress, [], 0, []
    if mode == "zip":
        candidates, archives, ignored, diagnostics = zip_bundle.observe(root(cfg), manifest["run_id"], workers)
        progress = {}
        for _, job, _ in workers:
            count = sum(spec["workpack_id"] in candidates for spec in job["packs"])
            progress[job["worker_id"]] = {
                "complete_packs": count, "delivery": "Returned and checked" if count else "Awaiting ZIP",
            }
        return candidates, progress, archives, ignored, diagnostics
    candidates, progress = github.Board(cfg.ops.credential_name).observe(manifest, state, workers)
    return candidates, progress, [], 0, []


def inventory(conn, manifest, manifest_sha, candidates):
    receipts, ready = {}, {}
    packs = {
        spec["workpack_id"]: (worker["worker_id"], spec)
        for worker in manifest["workers"] for spec in worker["packs"]
    }
    for pid, (worker, pack) in packs.items():
        key = f"ops_receipt:v1:{manifest['run_id']}:{pid}"
        saved = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        replies = candidates.get(pid, [])
        canonical = {response_digest(reply) for _, reply, _ in replies}
        if len(canonical) > 1:
            raise ValueError(f"{pid}: conflicting versions were delivered")
        if saved is not None:
            receipt = decode(saved["value"].encode("utf-8"))
            if (
                receipt["manifest_sha256"] != manifest_sha or receipt["binding_sha256"] != pack["binding_sha256"]
                or receipt["worker_id"] != worker or sorted(receipt["targets"]) != pack["target_ids"]
                or canonical and canonical != {receipt["canonical_sha256"]}
                or any(
                    origin.get("correction") and origin["pr"] != receipt.get("pr")
                    for _, _, origin in replies
                )
            ):
                raise ValueError(f"{pid}: delivered response conflicts with its committed receipt")
            receipts[pid] = receipt
            continue
        if replies:
            raw, reply, provenance = replies[0]
            if provenance["worker_id"] != worker:
                raise ValueError(f"{pid}: wrong worker")
            ready[pid] = (raw, {
                "key": key, "version": VERSION, "manifest_sha256": manifest_sha,
                "binding_sha256": pack["binding_sha256"], "linked_sha256": pack["linked_sha256"],
                "raw_sha256": digest(raw),
                "canonical_sha256": response_digest(reply), "mode": manifest["mode"], **provenance,
            })
    return packs, receipts, ready


def review(conn, receipts, *, details=False):
    counts = {"drafts": 0, "hard_flags": 0, "soft_flags": 0, "approved": 0}
    rows = []
    for pid, receipt in receipts.items():
        groups = {
            eid: (representative, sorted(ids))
            for representative, ids in receipt.get("linked_groups", {}).items() for eid in ids
        } if details else {}
        for eid in receipt["targets"]:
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


def verify_pending(conn, manifest, identity, packs, receipts):
    for pid, (_, spec) in packs.items():
        if pid in receipts:
            continue
        record = binding(conn, pid, identity, manifest["generation"])
        linked, targets = target_state(conn, pid, record, check_live=True)
        row = conn.execute("SELECT status FROM workpacks WHERE workpack_id = ?", (pid,)).fetchone()
        if (
            not row or row["status"] != "OPEN" or record.binding_sha256 != spec["binding_sha256"]
            or list(record.representative_entry_ids) != spec["entry_ids"] or sorted(targets) != spec["target_ids"]
            or compute_binding_sha256(linked) != spec["linked_sha256"]
        ):
            raise ValueError(f"{pid}: local binding changed or workpack was imported externally")


def collect(cfg, glossary, directory, manifest, manifest_sha, state, *, dry_run, require_all):
    if not state.get("published") or state["status"] == "CLOSED":
        raise ValueError("Only a published dispatch can be collected")
    identity = current(cfg, glossary)
    if any(manifest[key] != value for key, value in identity.items()):
        raise ValueError("Dispatch snapshot, profile or glossary changed. Close and dispatch again.")
    workers = assignments(directory, manifest)
    candidates, progress, archives, ignored, diagnostics = observe(cfg, directory, manifest, state, workers)
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        conn.execute("BEGIN")
        packs, receipts, ready = inventory(conn, manifest, manifest_sha, candidates)
        verify_pending(conn, manifest, identity, packs, receipts)
        counts, _ = review(conn, receipts)
    missing = sorted(packs.keys() - receipts.keys() - ready.keys())
    result = {
        "committed": False, "ready": sorted(ready), "new_packs": [], "already_received": sorted(receipts),
        "pending": missing, "cleanup_pending": [], "workers": progress, "ignored_archives": ignored,
        "diagnostics": diagnostics, **counts,
    }
    if require_all and missing:
        return 5, dict(result, next_action="Wait for or repair missing deliveries"), receipts
    if dry_run:
        return 0, dict(result, validation="pending", next_action="Run collect to apply ready packs"), receipts
    if ready:
        with TemporaryDirectory(prefix="stage-", dir=directory) as stage:
            staged = Path(stage)
            for pid, (raw, _) in ready.items():
                (staged / f"{pid}.response.json").write_bytes(raw)
            with WorkspaceStore(cfg.workspace_db_path) as store:
                imported = import_responses(
                    store=store, responses_dir=staged, glossary=glossary, val_config=cfg.validation,
                    origin=f"worker_{manifest['mode']}", promote_clean=False, expected_packs=set(ready),
                    require_complete_packs=True, ops_receipts={pid: ctx for pid, (_, ctx) in ready.items()},
                )
            if imported.parse_errors:
                return 5, dict(result, errors=imported.parse_errors,
                               next_action="Resolve strict import errors"), receipts
        result.update(committed=True, new_packs=sorted(ready))
        try:
            with open_workspace_readonly(cfg.workspace_db_path) as conn:
                _, receipts, _ = inventory(conn, manifest, manifest_sha, candidates)
                counts, _ = review(conn, receipts)
        except (OSError, SQLiteError, ValueError, KeyError) as exc:
            return 5, dict(result, cleanup_pending=["Receipt refresh failed"],
                           diagnostics=[*diagnostics, str(exc)], next_action="Retry collection bookkeeping"), receipts
    cleanup = zip_bundle.archive_consumed(root(cfg), manifest["run_id"], archives, receipts)
    result.update(counts, cleanup_pending=cleanup)
    if cleanup:
        return 5, dict(result, next_action="Retry processed archive bookkeeping"), receipts
    unresolved = counts["hard_flags"] or counts["soft_flags"] or any(
        details.get("held") for details in progress.values()
    )
    action = "Review flagged or held entries" if unresolved else (
        "Review imported drafts locally" if counts["drafts"] else
        "Wait for pending deliveries" if missing else "All deliveries accounted for"
    )
    return (5 if unresolved else 0), dict(result, next_action=action), receipts
