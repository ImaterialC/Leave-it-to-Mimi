"""Verify local workpacks and freeze the dispatch contract."""

import re
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from mimi.config import GLOSSARY_PROFILE_V4
from mimi.db.readonly_snapshot import require_workspace_snapshot_profile_readonly
from mimi.extract.text_utils import sha256_text
from mimi.glossary.assignment import Assignment
from mimi.glossary.auto_swap import AutoSwapIndex, compute_safe_swap_avoids
from mimi.glossary.contexts import resolve_entry_context
from mimi.workpack.binding import (
    compute_binding_sha256,
    compute_prior_en_sha256,
    load_latest_generation_meta,
    load_workpack_binding,
    supported_matcher_version,
)
from mimi.workpack.splitter import build_pack_binding_payload
from mimi.xuat.codec import escape_xuat_field, unescape_xuat_field

from .capacity import assign
from .protocol import (
    AGENT_RULES,
    HYBRID_MIXED_RULES,
    HYBRID_RULES,
    HYBRID_SKILL_RULES,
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
        cfg.derived_db_path, cfg.ref_master_db_path, cfg.resolved_glossary_dir,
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
    sha = glossary.tree_sha256
    snap = require_workspace_snapshot_profile_readonly(
        cfg.workspace_db_path,
        expected_profile=GLOSSARY_PROFILE_V4,
        operation="dispatch/collect",
        expected_glossary_sha256=sha,
        require_snapshot=True,
    )
    return {
        "profile": snap.profile,
        "snapshot_id": snap.snapshot_id,
        "db_sha256": snap.db_sha256,
        "glossary_sha256": sha,
        "resolved_units_sha256": snap.resolved_units_sha256,
    }


def binding(conn, pid, identity, generation, *, frozen_v1=False):
    record = load_workpack_binding(conn, pid)
    if record is None:
        raise ValueError(f"{pid}: generate fresh bound workpacks")
    if not supported_matcher_version(record.matcher_version, frozen_v1=frozen_v1):
        raise ValueError(f"{pid}: stale deterministic rules or lexicon")
    if record.generation_id != generation or record.include_skill_action_regex or any(
        getattr(record, key) != value for key, value in identity.items()
    ):
        raise ValueError(f"{pid}: stale binding or unsupported skill-action scope")
    return record


PARTIAL_RECEIPT_PREFIX = "ops_partial_receipt:v1:"


def receipt_key(run_id, pid, *, version=1):
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Unsupported receipt version")
    return f"ops_receipt:v{version}:{run_id}:{pid}"


def partial_receipt_key(run_id, pid, *, version=1):
    return receipt_key(run_id, pid, version=version).replace("ops_receipt:", "ops_partial_receipt:", 1)


def valid_dispositions(rec, version):
    if version == 1:
        return rec.get("version", 1) == 1
    allowed = {"REVIEWED", "DRAFT", "SOFT", "FLAGGED", "ISOLATED", "INDEPENDENTLY_RESOLVED", "VERIFIED"}
    return (rec.get("version") == 2 and isinstance(rec.get("targets"), dict)
            and all(isinstance(v, str) and v in allowed for v in rec["targets"].values())
            and isinstance(rec.get("canonical_sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", rec["canonical_sha256"]) is not None)


def validate_partial_receipt(raw_value, *, manifest_sha, spec, worker_id, version=1):
    """Parse and strictly validate a committed partial ops receipt against the frozen manifest."""
    try:
        rec = decode(str(raw_value).encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"committed partial receipt is corrupt ({exc})") from exc
    if (
        not isinstance(rec, dict)
        or not valid_dispositions(rec, version)
        or rec.get("partial") is not True
        or (manifest_sha is not None and rec.get("manifest_sha256") != manifest_sha)
        or rec.get("binding_sha256") != spec["binding_sha256"]
        or rec.get("linked_sha256") != spec["linked_sha256"]
        or rec.get("worker_id") != worker_id
        or not isinstance(rec.get("canonical_sha256"), str)
        or not isinstance(rec.get("targets"), dict)
        or not isinstance(rec.get("target_states"), dict)
    ):
        raise ValueError("committed partial receipt disagrees with frozen manifest")
    allowed_targets = set(spec["target_ids"])
    if not set(rec["targets"]) <= allowed_targets:
        raise ValueError("Foreign partial targets")
    target_states = rec["target_states"]
    for tid, st in target_states.items():
        if (
            type(tid) is not str
            or tid not in allowed_targets
            or not isinstance(st, dict)
            or type(st.get("status")) is not str
            or not st["status"]
            or type(st.get("origin")) is not str
            or not st["origin"]
            or type(st.get("en_sha256")) is not str
            or not st["en_sha256"]
        ):
            raise ValueError("committed partial receipt has invalid target_states")
    return rec


def target_state(conn, pid, record, *, check_live, partial_target_states=None):
    items = {}
    targets = set()
    from .isolation import effective_key_rank

    partial_map = partial_target_states or {}
    for row in conn.execute("SELECT * FROM workpack_items WHERE workpack_id = ?", (pid,)):
        linked = decode(row["linked_entries_json"].encode("utf-8"))
        eid = row["entry_id"]
        if not isinstance(linked, list) or not any(
            item["entry_id"] == eid and item["source_sha256"] == row["source_sha256"]
            for item in linked
        ):
            raise ValueError(f"{pid}: missing linked representative")
        items[eid] = linked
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
            partial_st = partial_map.get(target)
            expected_status = partial_st["status"] if partial_st is not None else item["prior_status"]
            expected_origin = partial_st["origin"] if partial_st is not None else item["prior_origin"]
            expected_en_sha = partial_st["en_sha256"] if partial_st is not None else item["prior_en_sha256"]
            if (
                live is None or live["presence_status"] != "ACTIVE"
                or live["source_sha256"] != item["source_sha256"]
                or live["last_snapshot_id"] != item["last_snapshot_id"]
                or sha256_text(live["context_json"]) != item["context_sha256"]
                or ((live["status"] != expected_status or live["origin"] != expected_origin
                     or compute_prior_en_sha256(live["en_text"]) != expected_en_sha)
                    and effective_key_rank(dict(live)) > 4)
            ):
                raise ValueError(f"{pid}: linked target drift for {target}")
    if set(items) != set(record.representative_entry_ids) or len(targets) != record.linked_entry_count:
        raise ValueError(f"{pid}: linked membership differs from the binding")
    return items, targets


def project_glossary(terms):
    result = []
    for item in terms:
        projection = {
            key: item[key] for key in ("jp", "en", "preferred_en", "plural_en", "category", "subtype")
            if type(item.get(key)) is str and item[key]
        }
        if type(item.get("id")) is int:
            projection["id"] = item["id"]
        if type(item.get("avoid")) is list and all(type(word) is str for word in item["avoid"]):
            projection["avoid"] = item["avoid"]
        if type(item.get("swap_avoids")) is list and all(
            isinstance(spec, dict) and type(spec.get("bad")) is str for spec in item["swap_avoids"]
        ):
            projection["swap_avoids"] = [
                {"bad": spec["bad"], "case_sensitive": bool(spec.get("case_sensitive", False))}
                for spec in item["swap_avoids"]
            ]
        if type(item.get("notes")) is str and item["notes"]:
            note_s = item["notes"].strip()
            # Never project provenance/appearance catalogs onto the lean worker wire.
            if note_s and not note_s.startswith("Appears in:") and len(note_s) <= 120:
                projection["notes"] = note_s
        if type(item.get("matched_surfaces")) is list:
            projection["matched_surfaces"] = [
                surface for surface in item["matched_surfaces"] if type(surface) is str
            ]
        raw_enforce = item.get("enforce")
        if raw_enforce is True or raw_enforce == "error":
            projection["enforce"] = True
        elif raw_enforce == "warning":
            projection["enforce"] = "warning"
        elif raw_enforce is False or raw_enforce in ("advisory", "none"):
            projection["enforce"] = False
        if "observed_forms" in item:
            projection["observed_forms"] = [
                {key: form[key] for key in ("matched_jp", "rendered_en") if type(form.get(key)) is str}
                for form in item["observed_forms"]
            ]
        result.append(projection)
    return result


_USE_TYPE_LABELS = {1: "home", 2: "birthday", 3: "detail", 4: "gacha", 5: "battle"}
_TRIGGER_LABELS = {
    1: "guildhouse_idle", 2: "guildhouse_tap", 3: "guildhouse_furniture",
    4: "guildhouse_gift", 5: "guildhouse_enter",
}
_TIME_LABELS = {1: "morning", 2: "day", 3: "night"}


def _load_confirmed_mentions(cfg):
    path = cfg.glossary_v4.cache_dir / "confirmed_mentions.json"
    if not path.is_file():
        return {}
    raw = decode(read(path))
    if type(raw) is not dict:
        raise ValueError(f"Invalid confirmed_mentions.json: expected object ({path})")
    out = {}
    for k, v in raw.items():
        if type(k) is str and isinstance(v, list) and all(type(x) is int and x > 0 for x in v):
            out[k] = list(v)
    return out


def packet_assignment(pack, glossary, confirmed_mentions_map):
    batch = Assignment(
        glossary.active_dir,
        snapshot=glossary.resolved_units,
        rule_view_data=glossary.rule_view_data,
    )
    for entry in pack["entries"]:
        eid = entry["entry_id"]
        src_table = entry["source_table"]
        fld = entry["field_path"]
        ctx_obj = entry.get("context") if isinstance(entry.get("context"), dict) else {}
        ctx_name = resolve_entry_context(src_table, fld, pack["category"])
        unit_arg = None
        target_arg = None
        if (
            src_table in ("unit_comments", "room_unit_comments")
            and fld == "description"
            and not ctx_obj.get("_multi_speaker_shared")
        ):
            raw_uid = ctx_obj.get("unit_id")
            if type(raw_uid) is int and raw_uid > 0:
                unit_arg = raw_uid
            if src_table == "unit_comments":
                raw_tgt = ctx_obj.get("target_unit_id")
                if type(raw_tgt) is int and raw_tgt > 0:
                    target_arg = raw_tgt
        mentions = confirmed_mentions_map.get(f"{eid}:{entry['source_sha256']}", ())
        xuat_key = escape_xuat_field(entry["jp"], is_key=True)
        batch.add(
            eid,
            xuat_key,
            unit=unit_arg,
            comment_target=target_arg,
            confirmed_mentions=mentions,
            context=ctx_name,
        )

    return batch


_PURE_KATAKANA_RE = re.compile(r"^[\u30a1-\u30fa\u30fc\u30fb]+$")
_GENERIC_ADVISORY_WIRE_SKIP_EN = frozenset({
    "monster", "stamina", "golem", "spirit", "demon", "zombie",
})


def _should_suppress_wire_term(rule_entry, entries):
    """Filter high-noise prompt_only glossary hints that burden/confuse workers without changing validation."""
    if not isinstance(rule_entry, dict):
        return False
    mode = rule_entry.get("mode") or "prompt_only"
    if mode != "prompt_only":
        return False
    jp = str(rule_entry.get("jp") or "").strip()
    en = str(rule_entry.get("en") or "").strip()
    cat = str(rule_entry.get("category") or "")
    sub = str(rule_entry.get("subtype") or "")
    enforce = rule_entry.get("enforce")
    has_avoid = bool(rule_entry.get("avoid"))

    # 1. Suppress short non-katakana real-world names / <=2-char prompt_only character names
    #    (e.g. える->Lyrael, より->Yori, 望->Nozomi, 純->Jun, 智->Tomo, 碧->Aoi, 鈴->Rin, 宙->Sora Natsume)
    #    from prose/UI/skill batches where they substring-match everyday Japanese verbs/particles/compounds.
    if sub == "real_world_given_name" or (
        cat == "character" and len(jp) <= 2 and not _PURE_KATAKANA_RE.fullmatch(jp)
    ):
        has_name_ctx = any(
            e.get("ctx") in ("profile", "unit_name")
            or str(e.get("source_table") or "") in ("actual_unit_background", "unit_profile")
            or str(e.get("jp") or "").strip() == jp
            for e in entries
        )
        if not has_name_ctx:
            return True

    # 2. Suppress zero-avoid advisory generic dictionary words (e.g. 魔物->Monster, スタミナ->Stamina).
    if (
        enforce in (None, False, "advisory")
        and not has_avoid
        and not rule_entry.get("plural_en")
        and cat == "term"
        and en.casefold() in _GENERIC_ADVISORY_WIRE_SKIP_EN
    ):
        return True
    return False


def project_packet(doc, linked, *, batch, resolved_units=None, rhs_newline_strip_fields=(), swap_index=None):
    rhs_strip_set = set(rhs_newline_strip_fields or ())
    payload = batch.payload_dict()
    lines_map = payload.get("lines") or {}
    decoded_by_eid = {}
    for eid, info in lines_map.items():
        decoded_text, _ = unescape_xuat_field(str(info["text"]))
        decoded_by_eid[str(eid)] = decoded_text

    entries = []
    all_masked_text_parts = []
    for item in doc["entries"]:
        eid = item["entry_id"]
        line_info = lines_map.get(eid) or {}
        masked_jp = decoded_by_eid.get(eid, item["jp"])
        all_masked_text_parts.append(masked_jp)
        entry = {
            "entry_id": eid,
            "jp": masked_jp,
            "field_path": item["field_path"],
            "tags": item["tags"],
            "placeholders": item["placeholders"],
            "ctx": resolve_entry_context(item["source_table"], item["field_path"], doc.get("category")),
        }
        if "speaker" in line_info:
            entry["spk"] = int(line_info["speaker"])
        if line_info.get("unconfirmed"):
            entry["unc"] = list(line_info["unconfirmed"])
        src_table = item.get("source_table")
        if type(src_table) is str and src_table:
            entry["source_table"] = src_table
            if rhs_strip_set and f"{src_table}.{item['field_path']}" in rhs_strip_set:
                entry["strip_rhs_newlines"] = True
        ctx_obj = item.get("context") if isinstance(item.get("context"), dict) else {}
        if isinstance(ctx_obj.get("sibling_en"), dict) and ctx_obj["sibling_en"]:
            entry["sib_en"] = ctx_obj["sibling_en"]
        if src_table == "skill_data" and item["field_path"] == "name" and ctx_obj.get("base_en"):
            entry["base_en"] = ctx_obj["base_en"]
        elif src_table == "unit_comments":
            ut = ctx_obj.get("use_type")
            if type(ut) is int and ut > 0:
                entry["scene"] = _USE_TYPE_LABELS.get(ut, f"use_type={ut}")
        elif src_table == "room_unit_comments":
            tr = ctx_obj.get("trigger")
            if type(tr) is int and tr > 0:
                entry["scene"] = _TRIGGER_LABELS.get(tr, f"trigger={tr}")
            tm = ctx_obj.get("time")
            if type(tm) is int and tm > 0:
                entry["time"] = _TIME_LABELS.get(tm, f"time={tm}")
        siblings = [
            {"field_path": sibling["field_path"], "jp": decoded_by_eid.get(sibling["entry_id"], sibling["jp"])[:240]}
            for sibling in doc["entries"]
            if item["record_group_key"] and sibling["record_group_key"] == item["record_group_key"]
            and sibling["entry_id"] != eid
        ]
        if siblings:
            entry["context_only"] = siblings[:3]
        live = next(row for row in linked[eid] if row["entry_id"] == eid)
        if live["prior_status"] == "FLAGGED":
            entry["repair"] = {"prior_english_hint": item["prior_en"][:500]} if item["prior_en"] else {}
        elif live["prior_status"] == "STALE" and item["prior_en"]:
            entry["repair"] = {"prior_english_hint": item["prior_en"][:500]}
        entries.append(entry)

    combined_masked = "\n".join(all_masked_text_parts)
    by_pair = {}
    for term in project_glossary(doc["relevant_glossary"]):
        surfaces = list(term.get("matched_surfaces") or ())
        if term.get("jp") and term["jp"] not in surfaces:
            surfaces.append(term["jp"])
        if surfaces and not any(s in combined_masked for s in surfaces):
            continue
        key = (term.get("jp", ""), term.get("en", term.get("preferred_en", "")))
        by_pair.setdefault(key, term)
    rules = payload.get("term_rules") or {}
    engine_entries = getattr(getattr(batch, "engine", None), "entries_by_id", None) or {}
    for term_id, pair in (payload.get("terms") or {}).items():
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            try:
                rule_entry = engine_entries.get(int(term_id))
            except (TypeError, ValueError):
                rule_entry = None
            if _should_suppress_wire_term(rule_entry, entries):
                continue
            key = (str(pair[0]), str(pair[1]))
            term = by_pair.setdefault(key, {"jp": key[0], "en": key[1]})
            if term_id in rules:
                rule = project_glossary([rules[term_id]])[0]
                term.update(rule)
    projected_glossary = list(by_pair.values())
    if swap_index is not None:
        for term in projected_glossary:
            if term.get("avoid") and not term.get("swap_avoids"):
                swap_avoids = compute_safe_swap_avoids(term, swap_index)
                if swap_avoids:
                    term["swap_avoids"] = swap_avoids
            term.pop("id", None)

    packet = {
        "workpack_id": doc["workpack_id"],
        "binding_sha256": doc["binding_sha256"],
        "category": doc["category"],
        "glossary": projected_glossary,
        "entries": entries,
    }
    if rhs_strip_set and any(e.get("strip_rhs_newlines") for e in entries):
        packet["rhs_newline_strip_fields"] = sorted(rhs_strip_set)
    if payload.get("tokens"):
        packet["tokens"] = dict(payload["tokens"])
    if payload.get("speakers"):
        packet["speakers"] = {str(k): dict(v) for k, v in payload["speakers"].items()}
    if doc.get("unit_id") is not None and resolved_units is not None:
        uinfo = resolved_units.units.get(str(doc["unit_id"]))
        if isinstance(uinfo, dict) and uinfo.get("display"):
            packet["card"] = str(uinfo["display"])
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
        for key in ("generation_id", "snapshot_id", "glossary_sha256", "resolved_units_sha256")
    ) or latest["profile"] != doc["glossary_profile"] or any(
        latest[key] != identity[key]
        for key in ("profile", "snapshot_id", "glossary_sha256", "resolved_units_sha256")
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
    confirmed_mentions_map = _load_confirmed_mentions(cfg)
    swap_index = AutoSwapIndex.from_entries(glossary.rule_view_data.get("entries", ()))
    packs, raw_packets, skipped, assignments_by_pid = [], {}, {}, {}
    all_targets, all_paths = set(), set()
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
        exact(
            snapshot_binding,
            "binding_schema_version",
            "profile",
            "contract_revision",
            "snapshot_id",
            "db_sha256",
            "glossary_sha256",
            "resolved_units_sha256",
            "matcher_version",
            "include_skill_action_regex",
        )
        if any(getattr(record, name) != value for name, value in snapshot_binding.items()):
            raise ValueError(f"{pid}: workpack snapshot differs from binding")
        linked, targets = target_state(conn, pid, record, check_live=True)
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

        batch = packet_assignment(pack, glossary, confirmed_mentions_map)
        rhs_strip = cfg.newline_strip.rhs_fields if cfg.newline_strip.enabled else ()
        raw = encode(
            project_packet(
                pack,
                linked,
                batch=batch,
                resolved_units=glossary.resolved_units,
                rhs_newline_strip_fields=rhs_strip,
                swap_index=swap_index,
            )
        )
        raw_packets[pid] = raw
        assignments_by_pid[pid] = batch.to_local_state(
            glossary_sha256=identity["glossary_sha256"],
            db_sha256=identity["db_sha256"],
            resolved_units_sha256=identity["resolved_units_sha256"],
            binding_sha256=record.binding_sha256,
        )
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
    return generation, packs, raw_packets, skipped, assignments_by_pid


def _rules_for(mode, group):
    ptypes = {packet_type(pack) for pack in group}
    if mode == "hybrid":
        if ptypes == {"skill_effects"}:
            return HYBRID_SKILL_RULES
        if "skill_effects" in ptypes:
            return HYBRID_MIXED_RULES
        return HYBRID_RULES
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


def _bind_agent_helper(helper, assignment):
    marker = b"FROZEN_ASSIGNMENT_SHA256 = None"
    if helper.count(marker) != 1:
        raise ValueError("Missing worker assignment binding")
    return helper.replace(marker, f'FROZEN_ASSIGNMENT_SHA256 = "{digest(assignment)}"'.encode())


def freeze(
    cfg,
    identity,
    generation,
    mode,
    capacity,
    packs,
    packets,
    *,
    board=None,
    synthetic=False,
    assignments=None,
    worker_groups=None,
    nested_batches=None,
    lanes=None,
    github_scope=None,
):
    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:12]
    directory = safe_path(root(cfg), "dispatch", run)
    is_hybrid = mode == "hybrid"
    active_lanes = list(lanes or (("agent", "zip", "github") if is_hybrid else (mode,)))
    has_agent_lane = mode == "agent" or (is_hybrid and "agent" in active_lanes)
    external_jobs = agent_jobs_root(cfg) if has_agent_lane else None
    rules_path = "WORKER_RULES.md" if (mode == "github" or is_hybrid) else "README_WORKER.md"
    workers = []
    batches = []
    helper = read(Path(__file__).with_name("protocol.py")) if (mode != "github") else None
    all_pack_types = sorted({packet_type(pack) for pack in packs})
    from . import agent_job

    if assignments is not None:
        gap_records = []
        for pack in packs:
            pid = pack["workpack_id"]
            if packet_type(pack) == "ordinary" and pid not in assignments:
                raise ValueError(f"{pid}: missing local Assignment state for ordinary pack")
            if pid in assignments:
                assn_doc = assignments[pid]
                raw_assn = encode(assn_doc)
                atomic(safe_path(directory, "assignments", f"{pid}.assignment.json"), raw_assn, sync=False)
                pack["assignment_sha256"] = digest(raw_assn)
                if assn_doc.get("gaps"):
                    gap_records.append({"workpack_id": pid, "gaps": assn_doc["gaps"]})
        if gap_records:
            atomic(
                safe_path(cfg.reports_dir, "glossary_v4", f"assignment_gaps_{run}.json"),
                encode({"run_id": run, "created_at": timestamp(), "workpacks": gap_records}),
            )

    if is_hybrid:
        if not nested_batches:
            raise ValueError("Hybrid dispatch requires non-empty nested_batches")
        # Single run-wide WORKER_RULES.md so Agent, ZIP, and GitHub board share one rules_sha256.
        hybrid_rules = _rules_for("hybrid", packs).encode("utf-8")
        hybrid_rules_sha = digest(hybrid_rules)
        for batch in nested_batches:
            batch_id = identifier(batch["batch_id"], label="batch_id")
            segments = batch["segments"]
            seg_by_pid = {}
            seg_worker_ids = []
            for seg in segments:
                worker = identifier(seg["worker_id"], label="worker_id")
                seg_worker_ids.append(worker)
                group = seg["packs"]
                for pack in group:
                    seg_by_pid[pack["workpack_id"]] = worker
                envelope = {"version": VERSION, "run_id": run, "worker_id": worker, "assignment_id": uuid4().hex}
                job = dict(
                    envelope,
                    profile=identity["profile"],
                    batch_id=batch_id,
                    segment_index=seg["segment_index"],
                    segment_total=seg["segment_total"],
                    rules_path=rules_path,
                    rules_sha256=hybrid_rules_sha,
                    return_=envelope,
                )
                job["return"] = job.pop("return_")
                job["packs"] = [
                    {key: value for key, value in pack.items() if key not in {"target_ids", "linked_sha256", "assignment_sha256"}}
                    for pack in group
                ]
                raw = encode(job)
                worker_rec = {
                    "worker_id": worker,
                    "batch_id": batch_id,
                    "segment_index": seg["segment_index"],
                    "segment_total": seg["segment_total"],
                    "lanes": list(active_lanes),
                    "packs": group,
                    "assignment_sha256": digest(raw),
                    "helper_sha256": digest(helper) if helper is not None else None,
                }
                workers.append(worker_rec)
                output = directory / "out" / worker
                if helper is not None:
                    atomic(output / "helper.py", helper, sync=False)
                atomic(output / "ASSIGNMENT.json", raw)
                atomic(output / rules_path, hybrid_rules, sync=False)
                for pack in group:
                    atomic(output / packet_name(pack), packets[pack["workpack_id"]], sync=False)

            b_packs = batch["packs"]
            b_packs_with_seg = [dict(pack, segment_id=seg_by_pid[pack["workpack_id"]]) for pack in b_packs]
            b_env = {"version": VERSION, "run_id": run, "worker_id": batch_id, "assignment_id": uuid4().hex}
            b_job = dict(
                b_env,
                profile=identity["profile"],
                segments=seg_worker_ids,
                rules_path=rules_path,
                rules_sha256=hybrid_rules_sha,
                return_=b_env,
            )
            b_job["return"] = b_job.pop("return_")
            b_job["packs"] = [
                {key: value for key, value in pack.items() if key not in {"target_ids", "linked_sha256", "assignment_sha256"}}
                for pack in b_packs_with_seg
            ]
            if has_agent_lane:
                b_job["finish"] = dict(project_root=str(cfg.project_root), run_id=run,
                                       worker_id=batch_id, mode=mode, lane="agent")
            b_raw = encode(b_job)
            agents_raw = None
            if has_agent_lane:
                b_ptypes = sorted({packet_type(pack) for pack in b_packs})
                job_dir = (
                    safe_path(external_jobs, run, batch_id)
                    if external_jobs is not None
                    else safe_path(directory, "jobs", batch_id)
                )
                agents_raw = agent_job.agents_md(
                    run,
                    batch_id,
                    job_dir=job_dir,
                    pack_types=b_ptypes,
                    project_root=cfg.project_root,
                    total_workers=len(nested_batches),
                    hybrid_mode=True,
                    segments=seg_worker_ids,
                ).encode("utf-8")
            batch_helper = _bind_agent_helper(helper, b_raw) if has_agent_lane else helper
            batch_rec = {
                "batch_id": batch_id,
                "worker_ids": seg_worker_ids,
                "packs": b_packs_with_seg,
                "assignment_sha256": digest(b_raw),
                "helper_sha256": digest(batch_helper),
            }
            if agents_raw is not None:
                batch_rec["agents_md_sha256"] = digest(agents_raw)
            batches.append(batch_rec)
            b_out = directory / "out" / batch_id
            if helper is not None:
                atomic(b_out / "helper.py", batch_helper, sync=False)
            if agents_raw is not None:
                atomic(b_out / "AGENTS.md", agents_raw, sync=False)
            atomic(b_out / "ASSIGNMENT.json", b_raw)
            atomic(b_out / rules_path, hybrid_rules, sync=False)
            for pack in b_packs:
                atomic(b_out / packet_name(pack), packets[pack["workpack_id"]], sync=False)
    else:
        groups = assign(packs, capacity) if worker_groups is None else list(worker_groups)
        for index, group in enumerate(groups, 1):
            worker = f"w{index:02}"
            rules = _rules_for(mode, group).encode("utf-8")
            envelope = {"version": VERSION, "run_id": run, "worker_id": worker, "assignment_id": uuid4().hex}
            job = dict(envelope, profile=identity["profile"], rules_path=rules_path,
                       rules_sha256=digest(rules), return_=envelope)
            job["return"] = job.pop("return_")
            job["packs"] = [
                {key: value for key, value in pack.items() if key not in {"target_ids", "linked_sha256", "assignment_sha256"}}
                for pack in group
            ]
            if mode == "agent":
                job["total_workers"] = len(groups)
                job["finish"] = dict(project_root=str(cfg.project_root), run_id=run,
                                     worker_id=worker, mode=mode, lane="agent")
            raw = encode(job)
            agents_raw = None
            if mode == "agent":
                ptypes = sorted({packet_type(pack) for pack in group})
                job_dir = (
                    safe_path(external_jobs, run, worker)
                    if external_jobs is not None
                    else safe_path(directory, "jobs", worker)
                )
                agents_raw = agent_job.agents_md(
                    run,
                    worker,
                    job_dir=job_dir,
                    pack_types=ptypes,
                    project_root=cfg.project_root,
                    total_workers=len(groups),
                ).encode("utf-8")
            worker_helper = _bind_agent_helper(helper, raw) if mode == "agent" else helper
            worker_rec = {
                "worker_id": worker, "packs": group, "assignment_sha256": digest(raw),
                "helper_sha256": digest(worker_helper) if worker_helper is not None else None,
            }
            if agents_raw is not None:
                worker_rec["agents_md_sha256"] = digest(agents_raw)
            workers.append(worker_rec)
            output = directory / "out" / worker
            if worker_helper is not None:
                atomic(output / "helper.py", worker_helper, sync=False)
            if agents_raw is not None:
                atomic(output / "AGENTS.md", agents_raw, sync=False)
            atomic(output / "ASSIGNMENT.json", raw)
            atomic(output / rules_path, rules, sync=False)
            for pack in group:
                atomic(output / packet_name(pack), packets[pack["workpack_id"]], sync=False)
    manifest = dict(identity, version=VERSION, run_id=run, generation=generation, mode=mode,
                    capacity=asdict(capacity), created_at=timestamp(), workers=workers, board=board,
                    synthetic=synthetic)
    if is_hybrid:
        manifest["lanes"] = active_lanes
        manifest["batches"] = batches
        if github_scope is not None:
            manifest["github_scope"] = github_scope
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
    if sha != selected["manifest_sha256"] or doc["run_id"] != run or type(doc["version"]) is not int or doc["version"] not in (1, 2):
        raise ValueError("Frozen dispatch manifest changed")
    return directory, doc, sha, decode(read(directory / "state.json"))


def frozen_worker_header(directory, worker):
    """Verify frozen worker header/rules SHA-256 without JSON-decoding every pack file."""
    from .protocol import _load_assignment

    folder = safe_path(directory, "out", identifier(worker["worker_id"], label="worker_id"))
    if digest(read(folder / "ASSIGNMENT.json", MAX_TOTAL)) != worker["assignment_sha256"]:
        raise ValueError(f"{worker['worker_id']}: frozen assignment changed")
    helper_sha = worker["helper_sha256"]
    if helper_sha is not None and digest(read(folder / "helper.py")) != helper_sha:
        raise ValueError(f"{worker['worker_id']}: frozen helper changed")
    agents_sha = worker.get("agents_md_sha256")
    if agents_sha is not None and digest(read(folder / "AGENTS.md")) != agents_sha:
        raise ValueError(f"{worker['worker_id']}: frozen AGENTS.md changed")
    job = _load_assignment(folder, host=True)
    return folder, job, ()


def frozen_worker(directory, worker):
    from .protocol import load_job

    folder = safe_path(directory, "out", identifier(worker["worker_id"], label="worker_id"))
    if digest(read(folder / "ASSIGNMENT.json", MAX_TOTAL)) != worker["assignment_sha256"]:
        raise ValueError(f"{worker['worker_id']}: frozen assignment changed")
    helper_sha = worker["helper_sha256"]
    if helper_sha is not None and digest(read(folder / "helper.py")) != helper_sha:
        raise ValueError(f"{worker['worker_id']}: frozen helper changed")
    agents_sha = worker.get("agents_md_sha256")
    if agents_sha is not None and digest(read(folder / "AGENTS.md")) != agents_sha:
        raise ValueError(f"{worker['worker_id']}: frozen AGENTS.md changed")
    job, packets = load_job(folder, host=True)
    return folder, job, packets


def frozen_batch_header(directory, batch):
    """Verify frozen batch header/rules SHA-256 without JSON-decoding every pack file."""
    from .protocol import _load_assignment

    bid = identifier(batch["batch_id"], label="batch_id")
    folder = safe_path(directory, "out", bid)
    if digest(read(folder / "ASSIGNMENT.json", MAX_TOTAL)) != batch["assignment_sha256"]:
        raise ValueError(f"{bid}: frozen batch assignment changed")
    helper_sha = batch.get("helper_sha256")
    if helper_sha is not None and digest(read(folder / "helper.py")) != helper_sha:
        raise ValueError(f"{bid}: frozen batch helper changed")
    agents_sha = batch.get("agents_md_sha256")
    if agents_sha is not None and digest(read(folder / "AGENTS.md")) != agents_sha:
        raise ValueError(f"{bid}: frozen batch AGENTS.md changed")
    job = _load_assignment(folder, host=True)
    return folder, job, ()


def frozen_batch(directory, batch):
    from .protocol import load_job

    bid = identifier(batch["batch_id"], label="batch_id")
    folder = safe_path(directory, "out", bid)
    if digest(read(folder / "ASSIGNMENT.json", MAX_TOTAL)) != batch["assignment_sha256"]:
        raise ValueError(f"{bid}: frozen batch assignment changed")
    helper_sha = batch.get("helper_sha256")
    if helper_sha is not None and digest(read(folder / "helper.py")) != helper_sha:
        raise ValueError(f"{bid}: frozen batch helper changed")
    agents_sha = batch.get("agents_md_sha256")
    if agents_sha is not None and digest(read(folder / "AGENTS.md")) != agents_sha:
        raise ValueError(f"{bid}: frozen batch AGENTS.md changed")
    job, packets = load_job(folder, host=True)
    return folder, job, packets
