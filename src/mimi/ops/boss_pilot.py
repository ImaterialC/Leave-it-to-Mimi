"""Read-only Slice 4 projection. No dispatch, translation writes or file deployment."""

import hashlib
from collections import Counter, defaultdict
from dataclasses import asdict, replace

from mimi.db.store import SCHEMA_VERSION
from mimi.extract.global_masterdb import validate_global_translation
from mimi.workpack.binding import parse_json_unique_object
from mimi.workpack.boss import GRAMMAR, WHOLE_ONLY, Parent, align_reviewed, parse_comment, verified_wording
from mimi.workpack.boss_graph import plan_graph, preview, replay, whole_cost
from mimi.workpack.materialize import MaterializationContext
from mimi.workpack.splitter import plan_workpacks
from mimi.xuat.boss_desc import (
    BOSS_DESC_COMMENT_TABLES,
    format_boss_description_checked,
    is_boss_description_group,
)
from mimi.xuat.codec import parse_xuat_line, split_xuat_lines
from mimi.xuat.lookup_forms import compute_four_forms, effective_lhs, strip_dotnet_whitespace
from mimi.xuat.ownership import ENEMIES_REL_PATH

from .auto_flow import AUTO_ORDINARY_STATUSES
from .capacity import PRESETS
from .mine_patterns import _glossary, _inputs
from .mining_baseline import digest
from .mining_inventory import WorkspaceReader, snapshot


def _managed(conn, raw):
    registry = conn.execute("SELECT * FROM managed_files WHERE rel_path=?", (ENEMIES_REL_PATH,)).fetchone()
    if (not registry or registry["min_status"] != "REVIEWED"
            or hashlib.sha256(raw).hexdigest() != registry["file_sha256"]):
        raise ValueError("Missing or changed reviewed Enemies file")
    entries = {}
    for n, line in enumerate(split_xuat_lines(raw.decode("utf-8-sig")), 1):
        pair = parse_xuat_line(line, n)
        if pair.kind in {"blank", "comment"}:
            continue
        if pair.kind != "entry" or not pair.decoded_key or not pair.decoded_value:
            raise ValueError(f"Invalid Enemies literal at line {n}")
        key = compute_four_forms(pair.decoded_key).trimmed_collapsed_sha
        if key in entries:
            raise ValueError(f"Duplicate Enemies owner at line {n}")
        entries[key] = (pair.decoded_key, pair.decoded_value)
    if len(entries) != registry["entry_count"]:
        raise ValueError("Managed literal count drift")
    return entries, registry["file_sha256"]


def _comment(row):
    return row["source_table"] in BOSS_DESC_COMMENT_TABLES and row["field_path"] == "comment"


def _owners(ctx, row):
    jp, key = row["decoded_jp"], row["export_key"]
    group = ctx.by_export[key]
    if (key in ctx.expanded or key in ctx.aliases or not all(_comment(r) for r in group)
            or not is_boss_description_group(group, newline_strip=ctx.nl)):
        raise ValueError("mixed_or_transformed")
    if key != compute_four_forms(jp).trimmed_collapsed_sha:
        raise ValueError("key_drift")
    source_sha = hashlib.sha256(jp.encode()).hexdigest()
    for r in group:
        if (r["source_sha256"] != source_sha or r["decoded_jp"] != jp or effective_lhs(r, ctx.nl) != jp
                or r["export_mode"] != "literal" or r["last_snapshot_id"] != ctx.snapshot.snapshot_id
                or ctx.is_preserved(r["source_table"], r["field_path"])):
            raise ValueError("source_or_owner_drift")
        if r["record_key"] in WHOLE_ONLY:
            raise ValueError("whole_only")
    return group


def _validated(raw):
    try:
        val = parse_json_unique_object(raw or "{}")
    except ValueError:
        return False
    if not isinstance(val, dict) or val.get("ok") is not True:
        return False
    if "warning_review" not in val:
        return True
    review = val["warning_review"]
    return (isinstance(review, dict) and type(review.get("required")) is bool
            and type(review.get("acknowledged")) is bool
            and (not review["required"] or review["acknowledged"]))


def _spans(ctx, row):
    return parse_comment(row["decoded_jp"], f"{row['source_table']}.comment", ctx.lexicon, ctx.avatars)


def mine_reviewed(ctx, managed, validations):
    comments = [r for r in ctx.by_id.values() if _comment(r)]
    reviewed = [r for r in comments if r["tl_status"] == "REVIEWED"]
    keys = {r["export_key"]: r for r in reviewed}
    reasons, screen = Counter(), Counter()
    rejected = {}
    evidence = defaultdict(lambda: defaultdict(list))
    for key, row in keys.items():
        n = sum(line.startswith("・") for line in row["decoded_jp"].split("\n"))
        if n:
            screen["with_bullets"] += 1
            if n == sum(line.startswith("►") for line in (row["en_text"] or "").split("\n")):
                screen["equal_positive"] += 1
            if key in managed and n == sum(line.startswith("►") for line in managed[key][1].split("\n")):
                screen["managed_equal_positive"] += 1
        try:
            group = _owners(ctx, row)
            if key not in managed or managed[key][0] != strip_dotnet_whitespace(row["decoded_jp"]):
                raise ValueError("managed_key")
            en = managed[key][1]
            for donor in group:
                if (donor["tl_status"] != "REVIEWED" or donor["tl_source_sha256"] != donor["source_sha256"]
                        or not donor["tl_origin_ref"] or donor["tl_origin"] not in {
                            "global_masterdb", "worker_agent", "glossary_v4_shadow_deterministic",
                            "mimi_shared_key_sync", "human",
                        } or not _validated(validations.get(donor["entry_id"]))):
                    raise ValueError("review_provenance")
                if (format_boss_description_checked((donor["en_text"] or "").strip()) != en
                        or format_boss_description_checked(en) != en
                        or not validate_global_translation(donor, en)[0]):
                    raise ValueError("render_or_validation")
            try:
                pairs = align_reviewed(_spans(ctx, row), en)
            except ValueError:
                screen["unalignable"] += 1
                raise
        except ValueError as exc:
            reasons[str(exc)] += 1
            rejected[row["entry_id"]] = str(exc)
            continue
        screen["aligned"] += 1
        ids = [r["entry_id"] for r in group]
        proof = digest([group, [validations[eid] for eid in ids], managed[key]])
        for i, (identity, value) in enumerate(pairs):
            evidence[identity][value].append(dict(owners=ids, dependency=proof, bullet=i))

    verified = {}
    for identity, variants in evidence.items():
        if len(variants) != 1:
            screen["conflicting"] += 1
            continue
        value, sources = next(iter(variants.items()))
        if verified_wording(identity, value):
            verified[identity] = (value, sources)
        else:
            screen["semantic_review_required"] += 1
    stats = dict(active=len(comments), reviewed_rows=len(reviewed), reviewed_keys=len(keys),
                 rejected=reasons, screen=screen, unique_candidates=len(evidence), verified=len(verified))
    return verified, stats, rejected


def _pending(cfg, store, glossary, ctx, managed, verified):
    split = PRESETS[cfg.ops.agent_preset].split
    plan = plan_workpacks(
        store=store, glossary=glossary, split_config=split, newline_strip=cfg.newline_strip,
        statuses=AUTO_ORDINARY_STATUSES, pattern_rules_path=cfg.pattern_rules_path,
        include_skill_action_literals=cfg.include_skill_action_literals,
        exclude_mimi_done=True, dispatch_limit=0, unit_first=True,
    )
    parents, originals, fallback, hits = [], {}, {}, Counter()
    seen = set()
    for batch in plan.batches:
        for entry in batch["packed_entries"]:
            row = ctx.by_id[entry["entry_id"]]
            if not _comment(row):
                continue
            key = row["export_key"]
            if key in seen:
                raise ValueError("Repeated comment representative")
            seen.add(key)
            pid = f"p{len(originals)}"
            jp = row["decoded_jp"]
            originals[pid] = (row["entry_id"], whole_cost(pid, jp))
            try:
                group = _owners(ctx, row)
                ids = tuple(r["entry_id"] for r in group)
                if (set(ids) != {r["entry_id"] for r in entry["_linked_entries"]} or key in managed
                        or any(r["tl_status"] not in (None, *AUTO_ORDINARY_STATUSES) for r in group)):
                    raise ValueError("incomplete_owner_set")
                if len(jp) > split.max_jp_chars_per_batch:
                    raise ValueError("oversize_single")
                if "{" in jp or "}" in jp or "[[" in jp:
                    raise ValueError("unsupported_slots")
                spans = _spans(ctx, row)
                if any(s.kind == "heading" and not s.fixed for s in spans):
                    raise ValueError("unscoped_heading")
            except ValueError as exc:
                fallback[pid] = str(exc)
                continue
            fixed = []
            for span in spans:
                if span.kind == "bullet" and span.key in verified:
                    hits[pid] += 1
                    span = replace(span, fixed=verified[span.key][0])
                fixed.append(span)
            parents.append(Parent(pid, jp, ids, tuple(fixed)))
    return parents, originals, fallback, hits


def _project(cfg, store, glossary, ctx, managed, inputs, envelopes, details):
    validations = dict(store.conn.execute("""
        SELECT entry_id, validation_json FROM translations JOIN entries USING(entry_id)
        WHERE status='REVIEWED' AND field_path='comment' AND presence_status='ACTIVE'
    """))
    verified, mining, rejected_donors = mine_reviewed(ctx, managed, validations)
    parents, originals, fallback, hits = _pending(cfg, store, glossary, ctx, managed, verified)
    active, requests, slots, refs, cost, rejected = plan_graph(
        parents, max_bytes=cfg.ops.agent_wave.max_packet_bytes,
    )
    fallback.update(rejected)
    donors = [dict(heading=k[0], jp=k[1], en=v, evidence=e) for k, (v, e) in sorted(verified.items())]
    frozen = {pid: asdict(p) for pid, p in active.items()}
    binding = digest([GRAMMAR, inputs, donors, originals, frozen, requests, slots, refs])
    accepted, errors, missing = replay(active, slots, refs, binding, envelopes)
    result = preview(active, slots, refs, accepted, ctx.by_id)
    before = sum(n for _, n in originals.values())
    after = cost + sum(originals[pid][1] for pid in fallback)
    if after > before:
        raise ValueError("Invalid boss request cost")
    report = dict(
        grammar=GRAMMAR, binding=binding, inputs=inputs, managed_literals=len(managed), mining=mining,
        representatives=len(originals), fallback=Counter(fallback.values()), matched_spans=sum(hits.values()),
        matched_parents=len(hits), residual_bytes=cost,
        retained_matches=sum(hits[pid] for pid in active), retained_parents=len(active),
        fully_resolved=sum(pid not in slots and not refs[pid] for pid in active),
        residuals=len(slots), shared_requests=len(requests) - len(slots),
        whole_bytes=before, projected_bytes=after, saved_bytes=before - after,
        complete=len(result["literals"]), errors=errors, missing=missing, blocked=result["blocked"],
        verify_lookup=[pid for pid, value in result["literals"].items() if value["verify_lookup"]],
    )
    if details:
        report.update(donors=donors, rejected_donors=rejected_donors, parents=frozen,
                      originals=originals, fallback_by_id=fallback,
                      requests=requests, slots=slots, refs=refs)
    if details or envelopes:
        report.update(result)
    return report


def pilot_boss(cfg, *, details=False, envelopes=()):
    inputs = _inputs(cfg)
    path = cfg.tl_text_dir / ENEMIES_REL_PATH
    raw = path.read_bytes()
    with snapshot(cfg.derived_db_path) as (master, db), snapshot(cfg.workspace_db_path) as (conn, ws):
        version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if not version or version[0] != SCHEMA_VERSION:
            raise ValueError("Workspace schema mismatch")
        master_sha = digest(db) if db["wal"] else db["main"]
        glossary = _glossary(cfg, master, master_sha)
        store = WorkspaceReader(conn)
        ctx = MaterializationContext(store, newline_strip=cfg.newline_strip, glossary=glossary)
        snap = ctx.snapshot
        if (not snap or snap.db_sha256 != master_sha or snap.glossary_sha256 != glossary.tree_sha256
                or snap.resolved_units_sha256 != glossary.resolved_units.snapshot_sha256
                or ctx.lexicon.error):
            raise ValueError("Boss input binding mismatch")
        managed, sha = _managed(conn, raw)
        bound = dict(inputs, master=db, workspace=ws, snapshot=asdict(snap), enemies=sha,
                     scoped_lexicon=ctx.lexicon.digest)
        report = _project(cfg, store, glossary, ctx, managed, bound, envelopes, details)
        if raw != path.read_bytes() or inputs != _inputs(cfg) or inputs["glossary"] != glossary.tree_sha256:
            raise ValueError("Inputs changed during boss projection")
    return report
