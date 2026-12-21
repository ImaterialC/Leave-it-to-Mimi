"""Durable Mimi-generated skill-effects state store and 0_MasterDB/-only cold-reset bootstrap."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import MimiConfig, strip_lhs_newlines
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.glossary_sync import GlossaryBundle
from mimi.extract.glossary_v3 import GlossarySnapshot
from mimi.extract.readonly import open_readonly_sqlite, sha256_file
from mimi.progress import ProgressReporter, get_progress
from mimi.workpack.binding import is_protected_translation
from mimi.workpack.validator import validate_translation
from mimi.xuat.codec import parse_mimi_header, parse_xuat_line, split_xuat_lines
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import MANAGED_ROOT

from . import collisions, dotnet
from .compiler import (
    Shape,
    build_action_prompt_text,
    build_skill_prompt_text,
    dotnet_replacement_to_en,
    shape,
)
from .inventory import SkillInventoryResult, build_skill_inventory
from .metadata import extract_skill_group_metadata
from .provenance import resolve_safe_skill_output_dir, write_json_atomic

STATE_SCHEMA_VERSION = 1
BOOTSTRAP_ORIGIN = "mimi_managed_bootstrap"
SKILL_STAMP_RE = re.compile(r"^//\s*mimi:sk=(sk_[0-9a-f]{12}):([0-9a-f]{16})\s*$")


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def skill_state_path(cfg: MimiConfig) -> Path:
    return resolve_safe_skill_output_dir(cfg) / "state.json"


def load_skill_state(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("schema_version") != STATE_SCHEMA_VERSION:
        return None
    if not isinstance(data.get("groups"), dict):
        return None
    return data


def save_skill_state(path: Path, state: dict[str, Any]) -> None:
    write_json_atomic(path, state)


def _group_ready_popups(inv: SkillInventoryResult) -> list[dict[str, Any]]:
    """Collapse READY_FOR_1B popups into canonical lookup equivalence groups via union-find."""
    ready = [p for p in inv.popups if p.get("assembly_status") == "READY_FOR_1B"]
    if not ready:
        return []

    by_id = {str(p["popup_id"]): p for p in ready}
    parent: dict[str, str] = {pid: pid for pid in by_id}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    owners, _buckets = collisions.index(ready)
    for _key, members in owners.items():
        pids = sorted(members.keys())
        for pid in pids[1:]:
            union(pids[0], pid)

    clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pid in sorted(by_id):
        clusters[find(pid)].append(by_id[pid])

    groups: list[dict[str, Any]] = []
    for members in clusters.values():
        members.sort(key=lambda m: (int(m["unit_id"]), int(m["skill_id"]), str(m["popup_id"])))
        rep = members[0]
        init_tpl = str(rep["initial_lookup_template"])
        init_sha = str(rep["initial_lookup_sha256"])
        retry_tpl = str(rep["retry_lookup_template"] or "") if not rep["retry_excluded"] else ""
        retry_sha = str(rep["retry_lookup_sha256"] or "") if retry_tpl else ""
        canonical_key_sha = _canonical_sha256({"initial": init_sha, "retry": retry_sha})
        group_id = f"sk_{canonical_key_sha[:12]}"

        # Group content hash covers popup content_sha256 + skill_desc_jp + lookup templates
        # so balance patches, cast times, descriptions, or action params trigger delta automatically.
        group_content_sha = _canonical_sha256(
            [
                {
                    "popup_id": m["popup_id"],
                    "content_sha256": m["content_sha256"],
                    "skill_desc_jp": m.get("skill_desc_jp", ""),
                    "initial_lookup_sha256": m["initial_lookup_sha256"],
                    "retry_lookup_sha256": m["retry_lookup_sha256"],
                }
                for m in members
            ]
        )

        # Build lean prompt data & regex compile metadata once from canonical representative + group facts
        jp_popup, placeholders = build_skill_prompt_text(rep, "initial")
        init_shape = shape(rep, "initial")
        patterns = [{"form": "initial", "pattern": init_shape.pattern(), "literals": list(init_shape.literals), "groups": list(init_shape.groups)}]
        if retry_tpl and retry_tpl != init_tpl:
            retry_shape = shape(rep, "retry")
            patterns.append({"form": "retry", "pattern": retry_shape.pattern(), "literals": list(retry_shape.literals), "groups": list(retry_shape.groups)})

        facts = extract_skill_group_metadata(members)
        # Attach numbered JP text onto visible action facts
        vis_by_slot = {
            int(o["slot_index"]): build_action_prompt_text(o, rep["captures"])
            for o in rep["occurrences"]
            if o.get("visibility") == "VISIBLE"
        }
        lean_actions: list[dict[str, Any]] = []
        for a in facts["actions"]:
            item = dict(a)
            slot = int(item["slot"])
            if slot in vis_by_slot and not item.get("hidden"):
                item["jp"] = vis_by_slot[slot]
            lean_actions.append(item)

        owner_units = sorted({int(m["unit_id"]) for m in members})
        unit_names_by_id = {
            str(m["unit_id"]): (str(m.get("unit_name_en") or "") or str(m.get("unit_name_jp") or f"Unit_{m['unit_id']}"))
            for m in members
        }
        skill_ids = sorted({int(m["skill_id"]) for m in members})
        popup_ids = [str(m["popup_id"]) for m in members]

        groups.append(
            {
                "group_id": group_id,
                "initial_lookup_template": init_tpl,
                "initial_lookup_sha256": init_sha,
                "retry_lookup_template": retry_tpl,
                "retry_lookup_sha256": retry_sha,
                "retry_excluded": bool(rep["retry_excluded"]),
                "group_content_sha256": group_content_sha,
                "owner_units": owner_units,
                "unit_names": unit_names_by_id,
                "skill_ids": skill_ids,
                "popup_ids": popup_ids,
                "primary_unit_id": owner_units[0],
                "slot_name": str(rep["slot_name"]),
                "skill_name_jp": str(rep.get("skill_name_jp") or ""),
                "skill_desc_jp": str(rep.get("skill_desc_jp") or ""),
                "jp_popup": jp_popup,
                "placeholders": placeholders,
                "capture_count": len(placeholders),
                "cast_time": facts["cast_time"],
                "actions": lean_actions,
                "omitted_disputed": facts["omitted_disputed"],
                "compile_patterns": patterns,
            }
        )

    groups.sort(key=lambda g: (len(g["owner_units"]) > 1, g["primary_unit_id"], g["skill_ids"][0], g["group_id"]))
    return groups


def recompute_skill_summary(state: dict[str, Any]) -> dict[str, int]:
    groups = state.get("groups", {})
    active = [g for g in groups.values() if not g.get("removed")]
    done = sum(1 for g in active if g.get("status") == "VERIFIED" and bool(g.get("origin")))
    stale = sum(1 for g in active if g.get("status") == "STALE")
    held = sum(1 for g in active if g.get("status") == "HELD")
    pending = sum(1 for g in active if g.get("status") in ("PENDING", "STALE", "HELD"))
    summary = dict(state.get("summary") or {})
    summary.update(
        {
            "unique_groups": len(active),
            "done_by_mimi": done,
            "pending": pending,
            "stale": stale,
            "held": held,
        }
    )
    state["summary"] = summary
    return summary


def _refresh_cached_skill_patterns(state: dict[str, Any]) -> bool:
    """Upgrade cached compile_patterns and VERIFIED compiled_rules in-place if compiler format changed."""
    from .workflow import compile_group_en_from_state_record

    changed = False
    for g in state.get("groups", {}).values():
        if g.get("removed"):
            continue
        for pspec in g.get("compile_patterns", ()):
            lits = tuple(str(x) for x in pspec.get("literals", ()))
            grps = tuple(int(x) for x in pspec.get("groups", ()))
            if not lits:
                continue
            max_g = max(grps, default=0)
            fresh_pat = Shape(lits, grps, tuple(range(1, max_g + 1))).pattern()
            if pspec.get("pattern") != fresh_pat:
                pspec["pattern"] = fresh_pat
                changed = True
        if g.get("status") == "VERIFIED" and g.get("en_text") and g.get("compile_patterns"):
            try:
                fresh_rules = compile_group_en_from_state_record(g, str(g["en_text"]))["compiled_rules"]
            except ValueError:
                continue
            if list(g.get("compiled_rules") or []) != fresh_rules:
                g["compiled_rules"] = fresh_rules
                changed = True
    return changed


def sync_skill_state(
    cfg: MimiConfig,
    *,
    force: bool = False,
    copy_snapshot: bool = False,
    progress: ProgressReporter | None = None,
) -> tuple[dict[str, Any], bool]:
    """Sync data/skill_effects/state.json with master_cdb_derived.db.

    Returns (state_dict, was_freshly_created_or_updated).
    Skips full inventory scan when derived_db_sha256 is unchanged unless force=True.
    """
    path = skill_state_path(cfg)
    existing = load_skill_state(path)
    db_sha = sha256_file(cfg.derived_db_path)

    if (
        not force
        and existing is not None
        and existing.get("last_synced_db_sha256") == db_sha
        and existing.get("groups")
    ):
        refreshed = _refresh_cached_skill_patterns(existing)
        recompute_skill_summary(existing)
        if refreshed:
            save_skill_state(path, existing)
        return existing, refreshed

    glossary_path = cfg.resolved_glossary_path if cfg.resolved_glossary_path.is_file() else None
    with open_readonly_sqlite(cfg.derived_db_path, copy_snapshot=copy_snapshot) as conn:
        inv = build_skill_inventory(
            conn,
            cfg.derived_db_path,
            ref_master_db_path=cfg.ref_master_db_path,
            glossary_path=glossary_path,
            progress=progress,
        )

    fresh_groups = _group_ready_popups(inv)
    old_groups: dict[str, dict[str, Any]] = dict(existing.get("groups", {})) if existing else {}
    new_groups: dict[str, dict[str, Any]] = {}
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    truth_ver = str(inv.provenance.truth_version or "")

    fresh_ids = {str(g["group_id"]) for g in fresh_groups}

    # Index removed old groups that carry a prior translation so Cygames skill revamps
    # (which mint a new group_id while removing the old one) inherit prior_en and mark STALE.
    removed_by_popup: dict[str, list[tuple[str, dict[str, Any], str]]] = defaultdict(list)
    removed_by_skill: dict[int, list[tuple[str, dict[str, Any], str]]] = defaultdict(list)
    for old_gid, prev in old_groups.items():
        if old_gid in fresh_ids:
            continue
        old_en = str(prev.get("en_text") or prev.get("prior_en") or "").strip()
        if not old_en:
            continue
        for pid in prev.get("popup_ids") or ():
            removed_by_popup[str(pid)].append((old_gid, prev, old_en))
        for sid in prev.get("skill_ids") or ():
            try:
                removed_by_skill[int(sid)].append((old_gid, prev, old_en))
            except (TypeError, ValueError):
                continue

    def _find_revamp_prior_en(group: dict[str, Any]) -> str:
        g_popups = {str(p) for p in (group.get("popup_ids") or ())}
        g_skills = {int(s) for s in (group.get("skill_ids") or ())}

        def _pick_best(candidates: dict[str, tuple[dict[str, Any], str, int]]) -> str:
            if not candidates:
                return ""
            best_gid = min(
                candidates,
                key=lambda ogid: (
                    1 if candidates[ogid][0].get("removed") else 0,
                    0 if str(candidates[ogid][0].get("en_text") or "").strip() else 1,
                    -candidates[ogid][2],
                    ogid,
                ),
            )
            return candidates[best_gid][1]

        popup_hits: dict[str, tuple[dict[str, Any], str, int]] = {}
        for pid in g_popups:
            for ogid, prev_rec, old_en in removed_by_popup.get(pid, ()):
                cur = popup_hits.get(ogid)
                popup_hits[ogid] = (prev_rec, old_en, (cur[2] + 1) if cur else 1)
        if popup_hits:
            return _pick_best(popup_hits)

        skill_hits: dict[str, tuple[dict[str, Any], str, int]] = {}
        for sid in g_skills:
            for ogid, prev_rec, old_en in removed_by_skill.get(sid, ()):
                cur = skill_hits.get(ogid)
                skill_hits[ogid] = (prev_rec, old_en, (cur[2] + 1) if cur else 1)
        return _pick_best(skill_hits)

    seen_ids: set[str] = set()
    for g in fresh_groups:
        gid = g["group_id"]
        seen_ids.add(gid)
        prev = old_groups.get(gid)
        if prev is not None and not prev.get("removed"):
            prev_status = str(prev.get("status") or "PENDING")
            prev_origin = str(prev.get("origin") or "")
            prev_en = str(prev.get("en_text") or "")
            prev_sha = str(prev.get("group_content_sha256") or "")
            if prev_status == "VERIFIED" and prev_origin and prev_en and prev_sha == g["group_content_sha256"]:
                merged = {
                    **g,
                    "status": "VERIFIED",
                    "en_text": prev_en,
                    "prior_en": str(prev.get("prior_en") or ""),
                    "compiled_rules": list(prev.get("compiled_rules") or []),
                    "origin": prev_origin,
                    "truth_version": str(prev.get("truth_version") or truth_ver),
                    "derived_db_sha256": str(prev.get("derived_db_sha256") or db_sha),
                    "hold_reason": "",
                    "updated_at": str(prev.get("updated_at") or now),
                    "removed": False,
                }
            elif prev_status == "VERIFIED" and prev_en:
                merged = {
                    **g,
                    "status": "STALE",
                    "en_text": "",
                    "prior_en": prev_en,
                    "compiled_rules": [],
                    "origin": prev_origin,
                    "truth_version": truth_ver,
                    "derived_db_sha256": db_sha,
                    "hold_reason": "",
                    "updated_at": now,
                    "removed": False,
                }
            elif prev_status == "HELD" and prev_sha == g["group_content_sha256"]:
                merged = {
                    **g,
                    "status": "HELD",
                    "en_text": "",
                    "prior_en": str(prev.get("prior_en") or ""),
                    "compiled_rules": [],
                    "origin": prev_origin,
                    "truth_version": truth_ver,
                    "derived_db_sha256": db_sha,
                    "hold_reason": str(prev.get("hold_reason") or ""),
                    "updated_at": str(prev.get("updated_at") or now),
                    "removed": False,
                }
            else:
                merged = {
                    **g,
                    "status": "STALE" if prev.get("prior_en") else "PENDING",
                    "en_text": "",
                    "prior_en": str(prev.get("prior_en") or prev_en),
                    "compiled_rules": [],
                    "origin": "",
                    "truth_version": truth_ver,
                    "derived_db_sha256": db_sha,
                    "hold_reason": "",
                    "updated_at": now,
                    "removed": False,
                }
        else:
            revamp_prior_en = ""
            if prev is not None and prev.get("removed"):
                revamp_prior_en = str(prev.get("en_text") or prev.get("prior_en") or "").strip()
            if not revamp_prior_en:
                revamp_prior_en = _find_revamp_prior_en(g)
            merged = {
                **g,
                "status": "STALE" if revamp_prior_en else "PENDING",
                "en_text": "",
                "prior_en": revamp_prior_en,
                "compiled_rules": [],
                "origin": "",
                "truth_version": truth_ver,
                "derived_db_sha256": db_sha,
                "hold_reason": "",
                "updated_at": now,
                "removed": False,
            }
        new_groups[gid] = merged

    # Retain removed entries with prior translations marked removed=True so history is preserved without exporting
    for gid, prev in old_groups.items():
        if gid not in seen_ids and (prev.get("en_text") or prev.get("prior_en")):
            archived = dict(prev)
            archived["removed"] = True
            new_groups[gid] = archived

    state: dict[str, Any] = {
        "schema_version": STATE_SCHEMA_VERSION,
        "last_synced_db_sha256": db_sha,
        "truth_version": truth_ver,
        "derived_db_path": str(cfg.derived_db_path),
        "synced_at_utc": now,
        "summary": {
            "playable_units": int(inv.census["playable"]["playable_unit_count"]),
            "ready_popups": int(inv.census["playable"]["assembly_status_counts"].get("READY_FOR_1B", 0)),
            "unique_groups": 0,
            "done_by_mimi": 0,
            "pending": 0,
            "stale": 0,
            "held": 0,
        },
        "groups": new_groups,
    }
    recompute_skill_summary(state)
    save_skill_state(path, state)
    return state, True


def bootstrap_from_managed_tree(
    *,
    cfg: MimiConfig,
    store: WorkspaceStore,
    glossary: GlossaryBundle | GlossarySnapshot,
    skill_state: dict[str, Any],
    bootstrap_ordinary: bool = True,
    bootstrap_skills: bool = True,
    progress: ProgressReporter | None = None,
) -> dict[str, int]:
    """Cold-reset continuity: restore Mimi translations strictly from Text/0_MasterDB/ ONLY.

    Never reads any file outside 0_MasterDB/. Only accepts files bearing a verified Mimi header.
    Skill rules with a matching // mimi:sk=<group_id>:<sha16> stamp restore as VERIFIED;
    rules whose stamp is missing or mismatched restore as STALE with prior_en preserved.
    """
    managed_dir = cfg.tl_text_dir / MANAGED_ROOT
    counts = {
        "files_scanned": 0,
        "ordinary_restored": 0,
        "ordinary_skipped": 0,
        "skills_verified": 0,
        "skills_stale": 0,
        "skills_skipped": 0,
        "managed_files_registered": 0,
    }
    if not managed_dir.is_dir():
        return counts

    txt_files: list[Path] = []
    for root, dirs, files in os.walk(managed_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            if fname.lower().endswith(".txt"):
                txt_files.append(Path(root) / fname)
    if not txt_files:
        return counts

    prog = get_progress(progress)

    # Index active ordinary entries by key_collapsed_sha (plus LHS-stripped sha when configured)
    entries_by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if bootstrap_ordinary:
        sa_lit_filter = (
            ""
            if cfg.include_skill_action_literals
            else "AND NOT (e.source_table = 'skill_action' AND e.field_path IN ('description', 'level_up_disp'))"
        )
        for r in store.conn.execute(
            f"""
            SELECT e.*, COALESCE(t.status, 'UNTRANSLATED') AS tl_status,
                   COALESCE(t.origin, '') AS tl_origin,
                   COALESCE(t.source_sha256, '') AS tl_source_sha256
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE' AND e.export_mode != 'skill_action_regex'
              {sa_lit_filter}
            """
        ).fetchall():
            row = dict(r)
            raw_jp = str(row["decoded_jp"])
            ksha = str(row["key_collapsed_sha"]) or compute_four_forms(raw_jp).trimmed_collapsed_sha
            entries_by_ksha[ksha].append(row)
            if cfg.newline_strip.should_strip_lhs(str(row["source_table"]), str(row["field_path"])):
                stripped_jp = strip_lhs_newlines(raw_jp)
                if stripped_jp != raw_jp:
                    stripped_ksha = compute_four_forms(stripped_jp).trimmed_collapsed_sha
                    if stripped_ksha != ksha:
                        entries_by_ksha[stripped_ksha].append(row)

    # Index active skill groups by compiled regex pattern
    groups_by_pattern: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if bootstrap_skills:
        for g in skill_state.get("groups", {}).values():
            if g.get("removed") or g.get("status") == "VERIFIED":
                continue
            for pspec in g.get("compile_patterns", ()):
                lits = tuple(str(x) for x in pspec.get("literals", ()))
                grps = tuple(int(x) for x in pspec.get("groups", ()))
                if lits:
                    max_g = max(grps, default=0)
                    pat = Shape(lits, grps, tuple(range(1, max_g + 1))).pattern()
                else:
                    pat = str(pspec["pattern"])
                groups_by_pattern[pat].append(g)

    v3_matcher = None
    if isinstance(glossary, GlossarySnapshot):
        from mimi.extract.glossary_v3_matcher import GlossaryV3Matcher
        v3_matcher = GlossaryV3Matcher(glossary)

    now = utc_now_iso()
    ordinary_writes: list[tuple[dict[str, Any], str, dict[str, Any], str]] = []
    managed_meta_rows: list[tuple[str, str, int | None, str, int, str, str, str]] = []
    candidate_skills: dict[str, tuple[dict[str, Any], str, bool]] = {}  # gid -> (group, en_text, stamp_matches)

    with prog.bar("Bootstrapping from 0_MasterDB", len(txt_files), unit="files") as bar:
        for full in txt_files:
            bar.update(1)
            rel = full.relative_to(cfg.tl_text_dir).as_posix()
            raw_bytes = full.read_bytes()
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            lines = split_xuat_lines(text)
            if not lines:
                continue
            header = parse_mimi_header(lines[0])
            if header is None:
                continue
            counts["files_scanned"] += 1
            file_sha = hashlib.sha256(raw_bytes).hexdigest()
            active_entries_in_file = 0
            pending_stamp: tuple[str, str] | None = None

            for idx, line in enumerate(lines, start=1):
                stripped = line.strip()
                m_stamp = SKILL_STAMP_RE.match(stripped)
                if m_stamp:
                    pending_stamp = (m_stamp.group(1), m_stamp.group(2))
                    continue
                parsed = parse_xuat_line(line, idx)
                if parsed.kind == "entry":
                    pending_stamp = None
                    active_entries_in_file += 1
                    if not bootstrap_ordinary:
                        continue
                    en_val = parsed.decoded_value.strip()
                    if not en_val:
                        continue
                    ksha = compute_four_forms(parsed.decoded_key).trimmed_collapsed_sha
                    for entry in entries_by_ksha.get(ksha, ()):
                        tl_st = str(entry["tl_status"])
                        tl_or = str(entry["tl_origin"])
                        if is_protected_translation(
                            tl_st,
                            tl_or,
                            source_sha256=str(entry["tl_source_sha256"]),
                            entry_source_sha256=str(entry["source_sha256"]),
                        ):
                            continue
                        if (
                            tl_st in ("REVIEWED", "APPROVED")
                            and tl_or not in ("seed", "")
                            and str(entry["tl_source_sha256"]) == str(entry["source_sha256"])
                        ):
                            continue
                        vres = validate_translation(
                            entry=entry,
                            en_text=en_val,
                            glossary=glossary,
                            val_config=cfg.validation,
                            newline_strip=cfg.newline_strip,
                            store=store,
                            expected_source_sha=str(entry["source_sha256"]),
                            matcher=v3_matcher,
                            ack_warnings=False,
                        )
                        if vres.ok and not vres.soft_flags:
                            ordinary_writes.append((entry, en_val, vres.to_dict(), rel))
                        else:
                            counts["ordinary_skipped"] += 1
                elif parsed.kind == "regex":
                    active_entries_in_file += 1
                    stamp_used = pending_stamp
                    pending_stamp = None
                    if not bootstrap_skills or parsed.regex_kind != "r":
                        continue
                    matched_groups = groups_by_pattern.get(parsed.decoded_key, [])
                    if not matched_groups:
                        continue
                    en_candidate = dotnet_replacement_to_en(parsed.decoded_value)
                    for g in matched_groups:
                        gid = str(g["group_id"])
                        stamp_ok = (
                            stamp_used is not None
                            and stamp_used[0] == gid
                            and stamp_used[1] == str(g["group_content_sha256"])[:16]
                        )
                        if gid not in candidate_skills or (stamp_ok and not candidate_skills[gid][2]):
                            candidate_skills[gid] = (g, en_candidate, stamp_ok)
                elif stripped and not stripped.startswith("//"):
                    pending_stamp = None

            # Register verified Mimi-header file in managed_files if table currently lacks it
            cat = str(header.get("category") or "Managed")
            raw_uid = header.get("unit_id")
            uid = int(raw_uid) if raw_uid and str(raw_uid).isdigit() else None
            managed_meta_rows.append(
                (rel, cat, uid, file_sha, active_entries_in_file, "bootstrap", now, "REVIEWED")
            )

    # Commit ordinary restorations & managed_files registrations
    if ordinary_writes or managed_meta_rows:
        seen_eids: set[str] = set()
        with store.transaction() as conn:
            for entry, en_val, val_dict, rel in ordinary_writes:
                eid = str(entry["entry_id"])
                if eid in seen_eids:
                    continue
                seen_eids.add(eid)
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=str(entry["source_sha256"]),
                    en_text=en_val,
                    status="REVIEWED",
                    origin=BOOTSTRAP_ORIGIN,
                    origin_ref=rel,
                    validation=val_dict,
                    now_iso=now,
                    allow_overwrite_protected=False,
                )
                counts["ordinary_restored"] += 1
            for row_tuple in managed_meta_rows:
                exists = conn.execute(
                    "SELECT 1 FROM managed_files WHERE rel_path = ?", (row_tuple[0],)
                ).fetchone()
                if exists is None:
                    conn.execute(
                        """
                        INSERT INTO managed_files(
                            rel_path, category, unit_id, file_sha256, entry_count,
                            last_run_id, updated_at, min_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        row_tuple,
                    )
                    counts["managed_files_registered"] += 1

    # Re-compile and .NET-verify candidate skill restorations
    if candidate_skills:
        from .workflow import compile_group_en_from_state_record

        compiled_ok: dict[str, tuple[dict[str, Any], str, bool, list[str], list[dict[str, Any]]]] = {}
        all_cases: list[dict[str, Any]] = []
        for gid, (g, en_text, stamp_ok) in candidate_skills.items():
            try:
                comp = compile_group_en_from_state_record(g, en_text)
            except ValueError:
                counts["skills_skipped"] += 1
                continue
            compiled_ok[gid] = (g, en_text, stamp_ok, comp["compiled_rules"], comp["cases"])
            all_cases.extend(comp["cases"])

        dotnet_passed_ids: set[str] = set()
        if all_cases:
            try:
                batch = dotnet.run_batch(all_cases, progress=progress)
                for c, row in zip(all_cases, batch["rows"], strict=True):
                    ok = bool(c["python_ok"])
                    if c["groups"] is None:
                        ok = ok and (not row["success"])
                    else:
                        ok = (
                            ok
                            and row["success"]
                            and row["index"] == 0
                            and row["length"] == len(c["text"].encode("utf-16le")) // 2
                            and row["groups"] == c["groups"]
                            and row["value"] == c["expected"]
                        )
                    if ok:
                        dotnet_passed_ids.add(str(c["id"]))
            except (ValueError, OSError, Exception):
                # Fallback: if .NET host unavailable, mark restored skills STALE so local collect verifies later
                dotnet_passed_ids = set()

        changed_skill_state = False
        for gid, (_g, en_text, stamp_ok, rules, cases) in compiled_ok.items():
            all_ok = bool(cases) and all(str(c["id"]) in dotnet_passed_ids for c in cases)
            target = skill_state["groups"].get(gid)
            if target is None:
                continue
            if stamp_ok and all_ok:
                target["status"] = "VERIFIED"
                target["en_text"] = en_text
                target["compiled_rules"] = rules
                target["origin"] = BOOTSTRAP_ORIGIN
                target["hold_reason"] = ""
                target["updated_at"] = now
                counts["skills_verified"] += 1
                changed_skill_state = True
            else:
                target["status"] = "STALE"
                target["en_text"] = ""
                target["prior_en"] = en_text
                target["compiled_rules"] = []
                target["origin"] = BOOTSTRAP_ORIGIN
                target["updated_at"] = now
                counts["skills_stale"] += 1
                changed_skill_state = True

        if changed_skill_state:
            recompute_skill_summary(skill_state)
            save_skill_state(skill_state_path(cfg), skill_state)

    return counts
