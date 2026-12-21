"""Verify local workpacks and freeze the dispatch contract."""

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from mimi.config import GLOSSARY_PROFILE_V2, GLOSSARY_PROFILE_V3
from mimi.extract.glossary_sync import require_workspace_snapshot_profile_readonly
from mimi.extract.text_utils import sha256_text
from mimi.workpack.binding import (
    compute_binding_sha256,
    compute_prior_en_sha256,
    compute_v2_glossary_sha256,
    is_protected_translation,
    load_latest_generation_meta,
    load_workpack_binding,
)
from mimi.workpack.splitter import build_pack_binding_payload

from .capacity import assign
from .protocol import (
    AGENT_RULES,
    MAX_TOTAL,
    MIXED_AGENT_RULES,
    MIXED_RULES,
    RULES,
    SKILL_AGENT_RULES,
    SKILL_RULES,
    VERSION,
    atomic,
    decode,
    digest,
    encode,
    exact,
    identifier,
    packet_name,
    packet_type,
    read,
    response_name,
    safe_path,
)


def timestamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _assert_no_overlap(base, protected_paths, label):
    resolved_base = base.resolve()
    for path in protected_paths:
        if path is None:
            continue
        protected = path.resolve()
        if protected.is_relative_to(resolved_base) or resolved_base.is_relative_to(protected):
            raise ValueError(f"{label} overlaps protected inputs or outputs")


def _protected_paths(cfg):
    return (
        cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_path,
        cfg.global_masterdb.en_db_path, cfg.global_masterdb.jp_ref_db_path,
        cfg.workspace_db_path, cfg.priconne_tl_root, cfg.archive_dir, cfg.staging_dir,
    )


def agent_jobs_root(cfg, raw_path=None):
    target = cfg.ops.agent_jobs_dir if raw_path is None else Path(raw_path)
    if target is None:
        return None
    base = safe_path(target)
    if base.exists() and not base.is_dir():
        raise ValueError("Agent jobs directory must be a directory")
    workpack_base = cfg.workpack_dir.resolve()
    _assert_no_overlap(
        base,
        (
            *_protected_paths(cfg),
            cfg.project_root / "src",
            workpack_base / "dispatch",
            workpack_base / "workpacks",
            workpack_base / "inbox",
            workpack_base / "responses",
        ),
        "Agent jobs directory",
    )
    return base


def agent_jobs_run_dir(cfg, directory, run):
    raw = run.get("agent_jobs_dir") if isinstance(run, dict) else None
    if raw:
        return safe_path(agent_jobs_root(cfg, raw), identifier(run["run_id"], label="run_id"))
    return safe_path(directory, "jobs")


def root(cfg):
    base = safe_path(cfg.workpack_dir)
    _assert_no_overlap(base, _protected_paths(cfg), "Dispatch workspace")
    for name in ("dispatch", "inbox", "workpacks", "responses", "worker_dashboard.html"):
        safe_path(base, name)
    workpacks = base / "workpacks"
    if workpacks.exists():
        for item in workpacks.iterdir():
            safe_path(workpacks, item.name)
    agent_jobs_root(cfg)
    return base


def pointer(cfg):
    db = cfg.workspace_db_path.resolve()
    return safe_path(db.parent, f".{db.name}.ops.json")


def operation_lock(cfg):
    db = cfg.workspace_db_path.resolve()
    return safe_path(db.parent, f".{db.name}.ops.lock")


def get_pointer(cfg):
    path = pointer(cfg)
    return decode(read(path)) if path.exists() else {}


def current(cfg, glossary):
    sha = compute_v2_glossary_sha256(glossary) if cfg.glossary_profile == GLOSSARY_PROFILE_V2 else glossary.sha256
    snap = require_workspace_snapshot_profile_readonly(
        cfg.workspace_db_path, expected_profile=cfg.glossary_profile, operation="dispatch/collect",
        expected_glossary_sha256=sha if cfg.glossary_profile != GLOSSARY_PROFILE_V2 else None,
        require_snapshot=True,
    )
    return {
        "profile": snap.profile, "snapshot_id": snap.snapshot_id, "db_sha256": snap.db_sha256,
        "glossary_sha256": sha,
    }


def binding(conn, pid, identity, generation):
    record = load_workpack_binding(conn, pid)
    if record is None:
        raise ValueError(f"{pid}: generate fresh bound workpacks")
    if record.generation_id != generation or record.include_skill_action_regex or any(
        getattr(record, key) != value for key, value in identity.items()
    ):
        raise ValueError(f"{pid}: stale binding or unsupported skill-action scope")
    return record


def _comment_voices(snapshot):
    voices = {v["voice_id"]: v for v in snapshot.data["character_voices"]}
    owners = {}
    for eid, entry in snapshot.entries_by_id.items():
        if (entry["category"] != "character" or "entity_id" in entry
                or entry.get("status", "active") != "active"):
            continue
        ref = entry.get("db_ref", {})
        ids = set(ref.get("unit_ids", ()))
        if "base_unit_id" in ref:
            ids.add(ref["base_unit_id"])
        for uid in ids:
            # Even an unvoiced second claimant makes this unit ambiguous.
            owners[uid] = eid if uid not in owners else None

    result = {}
    for uid, eid in owners.items():
        if eid is None:
            continue
        entry = snapshot.entries_by_id[eid]
        voice = voices.get(entry.get("voice_id"))
        if voice and voice["entity_id"] == eid and uid not in voice.get("exclude_unit_ids", ()):
            result[uid] = (entry, voice)
    return owners, result


def _matches_comment(live, uid, owners, entry, voice):
    if (live["source_table"] not in ("unit_comments", "room_unit_comments")
            or live["field_path"] != "description" or live["owner_scope"] != "SINGLE_UNIT"
            or live["primary_unit_id"] != uid):
        return False
    try:
        context = decode(live["context_json"].encode("utf-8"))
    except ValueError:
        return False
    raw = context.get("unit_id") if isinstance(context, dict) else None
    return (
        type(raw) is int and raw > 0
        and raw not in voice.get("exclude_unit_ids", ())
        and owners.get(raw) == entry["id"]
    )


def target_state(conn, pid, record, *, check_live, comment=None, eligible=None):
    items = {}
    targets = set()
    for row in conn.execute("SELECT * FROM workpack_items WHERE workpack_id = ?", (pid,)):
        linked = decode(row["linked_entries_json"].encode("utf-8"))
        eid = row["entry_id"]
        if not isinstance(linked, list) or not any(
            item["entry_id"] == eid and item["source_sha256"] == row["source_sha256"]
            for item in linked
        ):
            raise ValueError(f"{pid}: missing linked representative")
        items[eid] = linked
        matches = comment is not None
        for item in linked:
            target = identifier(item["entry_id"], label="entry_id")
            if target in targets:
                raise ValueError(f"{pid}: duplicate linked target {target}")
            targets.add(target)
            if not check_live:
                continue
            live = conn.execute(
                """
                SELECT e.*, t.en_text, COALESCE(t.status, 'UNTRANSLATED') AS status,
                       COALESCE(t.origin, '') AS origin,
                       COALESCE(t.source_sha256, '') AS tl_source_sha256
                FROM entries e LEFT JOIN translations t USING(entry_id) WHERE e.entry_id = ?
                """,
                (target,),
            ).fetchone()
            if (
                live is None or live["presence_status"] != "ACTIVE"
                or live["source_sha256"] != item["source_sha256"]
                or live["last_snapshot_id"] != item["last_snapshot_id"]
                or sha256_text(live["context_json"]) != item["context_sha256"]
                or live["status"] != item["prior_status"] or live["origin"] != item["prior_origin"]
                or compute_prior_en_sha256(live["en_text"]) != item["prior_en_sha256"]
                or is_protected_translation(
                    live["status"],
                    live["origin"],
                    source_sha256=live["tl_source_sha256"],
                    entry_source_sha256=live["source_sha256"],
                )
            ):
                raise ValueError(f"{pid}: linked target drift for {target}")
            if matches:
                matches = _matches_comment(live, *comment)
        if matches and check_live:
            eligible.add(eid)
    if set(items) != set(record.representative_entry_ids) or len(targets) != record.linked_entry_count:
        raise ValueError(f"{pid}: linked membership differs from the binding")
    return items, targets


def project_glossary(terms):
    result = []
    for item in terms:
        projection = {
            key: item[key] for key in ("jp", "en", "preferred_en", "plural_en")
            if type(item.get(key)) is str
        }
        if type(item.get("avoid")) is list and all(type(word) is str for word in item["avoid"]):
            projection["avoid"] = item["avoid"]
        if type(item.get("notes")) is str and item["notes"]:
            projection["notes"] = item["notes"][:240]
        if type(item.get("matched_surfaces")) is list:
            projection["matched_surfaces"] = [
                surface for surface in item["matched_surfaces"] if type(surface) is str
            ]
        raw_enforce = item.get("enforce")
        if raw_enforce is True or raw_enforce == "error":
            projection["enforce"] = True
        elif raw_enforce is False:
            projection["enforce"] = False
        if "observed_forms" in item:
            projection["observed_forms"] = [
                {key: form[key] for key in ("matched_jp", "rendered_en") if type(form.get(key)) is str}
                for form in item["observed_forms"]
            ]
        result.append(projection)
    return result


def project_packet(doc, linked, *, include_speaker, rhs_newline_strip_fields=(), comment=None, eligible=()):
    rhs_strip_set = set(rhs_newline_strip_fields or ())
    entries = []
    for item in doc["entries"]:
        entry = {key: item[key] for key in ("entry_id", "jp", "field_path", "tags", "placeholders")}
        if item["entry_id"] in eligible:
            entry["voice"] = True
        src_table = item.get("source_table")
        if type(src_table) is str and src_table:
            entry["source_table"] = src_table
            if rhs_strip_set and f"{src_table}.{item['field_path']}" in rhs_strip_set:
                entry["strip_rhs_newlines"] = True
        siblings = [
            {"field_path": sibling["field_path"], "jp": sibling["jp"][:240]}
            for sibling in doc["entries"]
            if item["record_group_key"] and sibling["record_group_key"] == item["record_group_key"]
            and sibling["entry_id"] != item["entry_id"]
        ]
        if siblings:
            entry["context_only"] = siblings[:3]
        live = next(row for row in linked[item["entry_id"]] if row["entry_id"] == item["entry_id"])
        if live["prior_status"] == "FLAGGED":
            entry["repair"] = {"prior_english_hint": item["prior_en"][:500]} if item["prior_en"] else {}
        elif live["prior_status"] == "STALE" and item["prior_en"]:
            entry["repair"] = {"prior_english_hint": item["prior_en"][:500]}
        entries.append(entry)
    packet = {
        "workpack_id": doc["workpack_id"], "binding_sha256": doc["binding_sha256"],
        "category": doc["category"], "glossary": project_glossary(doc["relevant_glossary"]),
        "entries": entries,
    }
    if rhs_strip_set and any(e.get("strip_rhs_newlines") for e in entries):
        packet["rhs_newline_strip_fields"] = sorted(rhs_strip_set)
    if eligible:
        _, _, owner, voice = comment
        packet["comment_voice"] = {
            "name": owner["en"],
            **{key: voice[key] for key in ("calls_yuuki", "tone", "tl_guidance")},
        }
    if include_speaker and doc["speaker_profile"]:
        packet["speaker_guidance"] = {
            key: value[:240] for key, value in doc["speaker_profile"].items()
            if key in {"name", "jp_name", "calls_yuuki", "tone", "tl_guidance"} and type(value) is str
        }
    return packet


def abandoned_for_generation(cfg, generation):
    selected = get_pointer(cfg)
    by_gen = selected.get("abandoned_pack_ids")
    if isinstance(by_gen, dict):
        return set(by_gen.get(generation) or ())
    return set()


def list_open_categories(conn, cfg):
    base = root(cfg)
    manifest_path = base / "workpacks" / "MANIFEST.json"
    if not manifest_path.is_file():
        return None, {}, 0
    doc = decode(read(manifest_path))
    generation = doc.get("generation_id")
    if not generation:
        return None, {}, 0
    abandoned = abandoned_for_generation(cfg, generation)
    listed_ids = {str(row["workpack_id"]) for row in doc.get("workpacks", ())}
    rows = conn.execute(
        "SELECT workpack_id, category, status FROM workpacks"
    ).fetchall()
    counts = {}
    for row in rows:
        wid = str(row["workpack_id"])
        if wid not in listed_ids or row["status"] != "OPEN" or wid in abandoned:
            continue
        cat = str(row["category"])
        counts[cat] = counts.get(cat, 0) + 1
    return generation, dict(sorted(counts.items())), sum(counts.values())


def verify_generation(
    conn,
    cfg,
    glossary,
    identity,
    *,
    categories=None,
    unit_ids=None,
    limit=None,
    abandoned_packs=None,
    mode=None,
):
    base = root(cfg)
    doc = decode(read(base / "workpacks" / "MANIFEST.json"))
    latest = load_latest_generation_meta(conn)
    if not latest or any(
        latest.get(key) != doc.get(key)
        for key in ("generation_id", "snapshot_id", "glossary_sha256")
    ) or latest["profile"] != doc["glossary_profile"] or any(
        latest[key] != identity[key] for key in ("profile", "snapshot_id", "glossary_sha256")
    ):
        raise ValueError("Disk workpack manifest differs from the current bound generation")
    generation = latest["generation_id"]
    listed = doc["workpacks"]
    if [row["workpack_id"] for row in listed] != latest["workpack_ids"]:
        raise ValueError("Workpack manifest membership differs from the database")
    abandoned_set = (
        abandoned_for_generation(cfg, generation)
        if abandoned_packs is None
        else set(abandoned_packs)
    )
    category_filter = {c.casefold() for c in categories if c} if categories else None
    unit_filter = set(unit_ids) if unit_ids else None
    workpacks_by_id = {
        str(row["workpack_id"]): row
        for row in conn.execute("SELECT * FROM workpacks").fetchall()
    }
    packs, raw_packets, skipped = [], {}, {}
    all_targets, all_paths = set(), set()
    owners, voices = {}, {}
    if mode == "agent" and cfg.glossary_profile == GLOSSARY_PROFILE_V3:
        canonical = cfg.priconne_tl_root / "docs" / "glossary" / "glossary.json"
        if cfg.resolved_glossary_path.resolve() == canonical.resolve():
            owners, voices = _comment_voices(glossary)
    for row in listed:
        pid = identifier(row["workpack_id"], label="workpack_id")
        relative = row["json_path"]
        if relative.casefold() in all_paths:
            raise ValueError(f"{pid}: invalid workpack location")
        all_paths.add(relative.casefold())
        workpack = workpacks_by_id.get(pid)
        if workpack is None:
            raise ValueError(f"{pid}: no workpack record")
        if pid in abandoned_set:
            skipped["ABANDONED"] = skipped.get("ABANDONED", 0) + 1
            continue
        if workpack["status"] != "OPEN":
            status = workpack["status"]
            skipped[status] = skipped.get(status, 0) + 1
            continue
        if category_filter is not None and str(workpack["category"]).casefold() not in category_filter:
            continue
        if unit_filter is not None and workpack["unit_id"] not in unit_filter:
            continue
        if limit is not None and len(packs) >= limit:
            continue
        path = safe_path(base, relative)
        if (
            Path(relative).is_absolute() or not path.is_relative_to(base / "workpacks")
            or path.name != f"{pid}.workpack.json"
            or path.resolve() != Path(workpack["json_path"]).resolve()
        ):
            raise ValueError(f"{pid}: invalid workpack location")
        record = binding(conn, pid, identity, generation)
        if row["generation_id"] != generation or row["binding_sha256"] != record.binding_sha256:
            raise ValueError(f"{pid}: manifest binding mismatch")
        pack = decode(read(path))
        exact(pack, "schema_version", "workpack_id", "generation_id", "binding_sha256",
              "snapshot_binding", "parent_workpack_ids", "category", "unit_id", "owner_scope",
              "speaker_profile", "relevant_glossary", "created_at", "entries")
        if (
            pack["workpack_id"] != pid or pack["generation_id"] != generation
            or pack["binding_sha256"] != record.binding_sha256
            or pack["parent_workpack_ids"] != list(record.parent_workpack_ids)
            or pack["created_at"] != workpack["created_at"] or pack["category"] != workpack["category"]
            or pack["unit_id"] != workpack["unit_id"] or len(pack["entries"]) != workpack["entry_count"]
            or [e["entry_id"] for e in pack["entries"]] != list(record.representative_entry_ids)
        ):
            raise ValueError(f"{pid}: workpack file metadata differs from binding")
        snapshot_binding = pack["snapshot_binding"]
        exact(snapshot_binding, "binding_schema_version", "profile", "contract_revision",
              "snapshot_id", "db_sha256", "glossary_sha256", "matcher_version", "include_skill_action_regex")
        if any(getattr(record, name) != value for name, value in snapshot_binding.items()):
            raise ValueError(f"{pid}: workpack snapshot differs from binding")
        uid = pack["unit_id"]
        comment = None
        eligible = set()
        if uid in voices and pack["owner_scope"] == "SINGLE_UNIT":
            comment = (uid, owners, *voices[uid])
        linked, targets = target_state(
            conn, pid, record, check_live=True, comment=comment, eligible=eligible,
        )
        if all_targets & targets:
            raise ValueError(f"{pid}: overlapping linked targets")
        all_targets.update(targets)
        for entry in pack["entries"]:
            exact(entry, "entry_id", "source_table", "record_key", "record_group_key", "field_path",
                  "jp", "source_sha256", "linked_entry_count", "placeholders", "tags", "context",
                  "prior_en", "validation_errors", "en")
            eid = identifier(entry["entry_id"], label="entry_id")
            source = conn.execute(
                "SELECT record_group_key, decoded_jp FROM entries WHERE entry_id = ?", (eid,)
            ).fetchone()
            if (source["record_group_key"] != entry["record_group_key"] or source["decoded_jp"] != entry["jp"]
                or entry["linked_entry_count"] != len(linked[eid]) or entry["en"] != ""):
                raise ValueError(f"{pid}: changed representative content")
        calculated = build_pack_binding_payload(
            snapshot_binding, category=pack["category"], unit_id=pack["unit_id"],
            owner_scope=pack["owner_scope"], batch_index=record.batch_index,
            speaker_profile=pack["speaker_profile"], relevant_glossary=pack["relevant_glossary"],
            packed_entries=[dict(entry, _linked_entries=linked[entry["entry_id"]]) for entry in pack["entries"]],
        )
        if compute_binding_sha256(calculated) != record.binding_sha256:
            raise ValueError(f"{pid}: altered workpack payload")
        if cfg.glossary_profile == GLOSSARY_PROFILE_V2:
            count = len(glossary.match_relevant_terms([e["jp"] for e in pack["entries"]]))
            if count > 60:
                raise ValueError(f"{pid}: {count} matched v2 glossary terms exceed the split limit (60)")
        rhs_strip = cfg.newline_strip.rhs_fields if cfg.newline_strip.enabled else ()
        raw = encode(
            project_packet(
                pack,
                linked,
                include_speaker=cfg.glossary_profile == GLOSSARY_PROFILE_V2,
                comment=comment, eligible=eligible,
                rhs_newline_strip_fields=rhs_strip,
            )
        )
        raw_packets[pid] = raw
        spec = {
            "workpack_id": pid, "binding_sha256": record.binding_sha256, "category": record.category,
            "entry_ids": list(record.representative_entry_ids), "target_ids": sorted(targets),
            "jp_chars": sum(len(e["jp"]) for e in pack["entries"]),
            "bytes": len(raw), "packet_sha256": digest(raw),
            "linked_sha256": compute_binding_sha256(linked),
        }
        if pack["unit_id"] is not None:
            spec["unit_id"] = pack["unit_id"]
        packs.append(dict(spec, input_path=packet_name(spec), output_path=response_name(spec)))
    return generation, packs, raw_packets, skipped


def _rules_for(mode, group):
    ptypes = {packet_type(pack) for pack in group}
    if mode == "agent":
        if ptypes == {"skill_effects"}:
            return SKILL_AGENT_RULES
        if "skill_effects" in ptypes:
            return MIXED_AGENT_RULES
        return AGENT_RULES
    if ptypes == {"skill_effects"}:
        return SKILL_RULES
    if "skill_effects" in ptypes:
        return MIXED_RULES
    return RULES


def freeze(cfg, identity, generation, mode, capacity, packs, packets, *, board=None, synthetic=False):
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:12]
    directory = safe_path(root(cfg), "dispatch", run)
    external_jobs = agent_jobs_root(cfg) if mode == "agent" else None
    rules_path = "README_WORKER.md" if mode != "github" else "WORKER_RULES.md"
    workers = []
    helper = read(Path(__file__).with_name("protocol.py")) if mode != "github" else None
    all_pack_types = sorted({packet_type(pack) for pack in packs})
    for index, group in enumerate(assign(packs, capacity), 1):
        worker = f"w{index:02}"
        rules = _rules_for(mode, group).encode("utf-8")
        envelope = {"version": VERSION, "run_id": run, "worker_id": worker, "assignment_id": uuid4().hex}
        job = dict(envelope, profile=identity["profile"], rules_path=rules_path,
                   rules_sha256=digest(rules), return_=envelope)
        job["return"] = job.pop("return_")
        job["packs"] = [
            {key: value for key, value in pack.items() if key not in {"target_ids", "linked_sha256"}}
            for pack in group
        ]
        raw = encode(job)
        workers.append({
            "worker_id": worker, "packs": group, "assignment_sha256": digest(raw),
            "helper_sha256": digest(helper) if helper is not None else None,
        })
        output = directory / "out" / worker
        if helper is not None:
            atomic(output / "helper.py", helper)
        atomic(output / "ASSIGNMENT.json", raw)
        atomic(output / rules_path, rules)
        for pack in group:
            atomic(output / packet_name(pack), packets[pack["workpack_id"]])
    manifest = dict(identity, version=VERSION, run_id=run, generation=generation, mode=mode,
                    capacity=asdict(capacity), created_at=timestamp(), workers=workers, board=board,
                    synthetic=synthetic)
    if all_pack_types != ["ordinary"]:
        manifest["pack_types"] = all_pack_types
    if external_jobs is not None:
        manifest["agent_jobs_dir"] = str(external_jobs)
    raw = encode(manifest)
    atomic(directory / "manifest.json", raw)
    atomic(directory / "state.json", encode({"status": "PREPARED"}))
    prior_pointer = get_pointer(cfg)
    next_pointer = {
        "run_id": run, "manifest_sha256": digest(raw), "active": True,
        "synthetic_workspace": bool(synthetic) or bool(prior_pointer.get("synthetic_workspace", False)),
    }
    if "abandoned_pack_ids" in prior_pointer:
        next_pointer["abandoned_pack_ids"] = prior_pointer["abandoned_pack_ids"]
    if "abandoned_generation" in prior_pointer:
        next_pointer["abandoned_generation"] = prior_pointer["abandoned_generation"]
    atomic(pointer(cfg), encode(next_pointer))
    return directory, manifest, digest(raw)


def load_run(cfg, requested=None):
    selected = get_pointer(cfg)
    run = selected.get("run_id")
    if not run or requested and requested != run:
        raise ValueError("No matching current dispatch")
    directory = safe_path(root(cfg), "dispatch", identifier(run, label="run_id"))
    raw = read(directory / "manifest.json", 64 * 1024 * 1024)
    sha = digest(raw)
    doc = decode(raw)
    if sha != selected["manifest_sha256"] or doc["run_id"] != run or doc["version"] != VERSION:
        raise ValueError("Frozen dispatch manifest changed")
    return directory, doc, sha, decode(read(directory / "state.json"))


def frozen_worker(directory, worker):
    from .protocol import load_job

    folder = safe_path(directory, "out", identifier(worker["worker_id"], label="worker_id"))
    if digest(read(folder / "ASSIGNMENT.json", MAX_TOTAL)) != worker["assignment_sha256"]:
        raise ValueError(f"{worker['worker_id']}: frozen assignment changed")
    helper_sha = worker["helper_sha256"]
    if helper_sha is not None and digest(read(folder / "helper.py")) != helper_sha:
        raise ValueError(f"{worker['worker_id']}: frozen helper changed")
    job, packets = load_job(folder)
    return folder, job, packets
