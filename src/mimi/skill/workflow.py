"""Lean skill-effects workpack projection, batching, compilation, and verification."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any

from mimi.glossary.auto_swap import AutoSwapIndex, compute_safe_swap_avoids
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.progress import ProgressReporter

from . import collisions, dotnet
from .assembly import SKILL_ASSEMBLY_VERSION, assemble_popup_v2, sanitize_prior_en
from .compiler import (
    Shape,
    build_skill_verification_cases,
    en_to_dotnet_replacement,
    serialize,
)
from .state import recompute_skill_summary, save_skill_state

SKILL_PACK_DEFAULT_SIZE = 8
AGENT_SKILL_PACK_SIZE = 12
SKILL_PACK_MAX_JP_CHARS = 3500


def _digest(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _shapes_from_state_record(group: dict[str, Any]) -> list[tuple[str, Shape]]:
    out: list[tuple[str, Shape]] = []
    for pspec in group.get("compile_patterns", ()):
        lits = tuple(str(x) for x in pspec["literals"])
        grps = tuple(int(x) for x in pspec["groups"])
        max_g = max(grps, default=0)
        out.append((str(pspec["form"]), Shape(lits, grps, tuple(range(1, max_g + 1)))))
    return out


def compile_group_en_from_state_record(group: dict[str, Any], en_text: str) -> dict[str, Any]:
    """Compile flat skill EN ({1}..{K}) using a state.json group record (no SQLite needed)."""
    shapes = _shapes_from_state_record(group)
    if not shapes:
        raise ValueError("Missing compiled pattern shapes in skill state")
    capture_count = int(group.get("capture_count", 0))
    primary_groups = shapes[0][1].groups
    expected_counts = (
        Counter(primary_groups)
        if primary_groups or capture_count == 0
        else Counter({i: 1 for i in range(1, capture_count + 1)})
    )
    replacement = en_to_dotnet_replacement(en_text, capture_count, expected_counts=expected_counts)

    compiled_rules: list[str] = []
    forms_compiled: list[tuple[str, str, Shape]] = []
    for form_name, layout in shapes:
        line = serialize(layout.pattern(), replacement)
        if line not in compiled_rules:
            compiled_rules.append(line)
            forms_compiled.append((form_name, line, layout))

    cases = build_skill_verification_cases(str(group["group_id"]), forms_compiled, en_text)
    return {
        "capture_count": capture_count,
        "replacement": replacement,
        "compiled_rules": compiled_rules,
        "cases": cases,
    }


def _match_skill_glossary(
    jp_texts: list[str],
    glossary: ActiveGlossaryV4 | None,
) -> list[dict[str, Any]]:
    """Extract active unmasked v4 term guidance & avoid rules for skill_effects packs (never masked)."""
    if glossary is None:
        return []
    combined = "\n".join(t for t in jp_texts if t)
    if not combined:
        return []
    engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
    sub = engine.substitute(combined, context="ui")
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    candidate_ids: list[int] = []
    for item in sub.ledger:
        for eid in (item.source_entry_id, item.token_id):
            if eid not in seen:
                seen.add(eid)
                candidate_ids.append(eid)
    for term in sub.active_unmasked_terms:
        eid = int(term["id"])
        if eid not in seen:
            seen.add(eid)
            candidate_ids.append(eid)
    swap_index = AutoSwapIndex.from_entries(glossary.rule_view_data.get("entries", ()))
    for eid in candidate_ids:
        entry = engine.entries_by_id.get(eid)
        if not entry:
            continue
        item_out: dict[str, Any] = {"jp": entry["jp"], "en": entry["en"]}
        surfaces = [
            s for s in (entry.get("jp"), *(entry.get("aliases_jp") or ())) if s and s in combined
        ]
        if surfaces and surfaces != [entry["jp"]]:
            item_out["matched_surfaces"] = surfaces
        if entry.get("avoid"):
            item_out["avoid"] = list(entry["avoid"])
        if entry.get("enforce") == "error":
            item_out["enforce"] = True
        if entry.get("category"):
            item_out["category"] = str(entry["category"])
        if entry.get("subtype"):
            item_out["subtype"] = str(entry["subtype"])
        swap_avoids = compute_safe_swap_avoids(entry, swap_index)
        if swap_avoids:
            item_out["swap_avoids"] = swap_avoids
        if entry.get("notes"):
            item_out["notes"] = str(entry["notes"])[:180]
        out.append(item_out)
        if len(out) >= 40:
            break
    return out


def project_skill_item(group: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project one state.json skill group into (lean_prompt_item, compile_meta_for_worker)."""
    owner_units = list(group.get("owner_units") or [])
    unit_names = dict(group.get("unit_names") or {})
    primary_uid = str(owner_units[0]) if owner_units else ""
    primary_unit = unit_names.get(primary_uid, f"Unit_{primary_uid}")

    clauses_meta = list(group.get("clauses") or ())
    use_clauses_v2 = bool(clauses_meta)

    item: dict[str, Any] = {
        "id": str(group["group_id"]),
        "unit": primary_unit,
        "slot": str(group.get("slot_name") or ""),
        "jp_popup": str(group["jp_popup"]),
    }
    if group.get("skill_name_jp"):
        item["skill_name_jp"] = str(group["skill_name_jp"])
    if use_clauses_v2:
        item["clauses"] = [str(c.get("jp") or "") for c in clauses_meta]
        hdr_indices = [i + 1 for i, c in enumerate(clauses_meta) if c.get("kind") == "header"]
        if hdr_indices:
            item["hdr"] = hdr_indices
    else:
        if group.get("skill_desc_jp"):
            item["skill_desc_jp"] = str(group["skill_desc_jp"])
        if group.get("cast_time") is not None and float(group["cast_time"]) > 0:
            item["cast_time"] = group["cast_time"]
        if group.get("actions"):
            item["actions"] = [dict(a) for a in group["actions"]]
        if group.get("omitted_disputed"):
            item["omitted_disputed"] = list(group["omitted_disputed"])
    if group.get("placeholders"):
        item["placeholders"] = list(group["placeholders"])
    if len(owner_units) > 1:
        names = [unit_names.get(str(u), f"Unit_{u}") for u in owner_units]
        shown = names[:6]
        if len(names) > 6:
            shown.append(f"+{len(names) - 6} more")
        item["shared_units"] = shown
    if group.get("status") == "STALE" and group.get("prior_en"):
        raw_prior = str(group["prior_en"])
        clean_prior = sanitize_prior_en(raw_prior) if use_clauses_v2 else raw_prior
        if clean_prior:
            item["prior_en"] = clean_prior[:500]

    # Build lightweight compile metadata stored in pack file on disk (stripped on worker stdout)
    shapes = _shapes_from_state_record(group)
    patterns_meta = []
    for form_name, layout in shapes:
        k = max(layout.groups, default=0)
        vals = [str(100 + i * 17) for i in range(k)]
        patterns_meta.append(
            {
                "form": form_name,
                "pattern": layout.pattern(),
                "sample_text": layout.sample(vals),
                "sample_groups": vals,
            }
        )
    compile_meta: dict[str, Any] = {
        "id": str(group["group_id"]),
        "capture_count": int(group.get("capture_count", 0)),
        "group_content_sha256": str(group["group_content_sha256"]),
        "patterns": patterns_meta,
    }
    if use_clauses_v2:
        compile_meta["assembly_mode"] = "clause_v1"
        compile_meta["cast_time"] = group.get("cast_time")
        compile_meta["clauses"] = [dict(c) for c in clauses_meta]
    return item, compile_meta


def build_skill_workpacks(
    skill_state: dict[str, Any],
    *,
    glossary: ActiveGlossaryV4 | None = None,
    unit_ids: list[int] | None = None,
    priority_unit_ids: list[int] | None = None,
    exclude_group_ids: set[str] | None = None,
    max_packs: int | None = None,
    max_entries: int | None = None,
    pack_size: int = SKILL_PACK_DEFAULT_SIZE,
    absorb_tail: bool = False,
    generation_tag: str = "sk01",
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """Build lean, unit-grouped skill_effects packet specs & encoded JSON bytes for ops dispatch."""
    groups = skill_state.get("groups", {})
    unit_filter = set(unit_ids) if unit_ids else None
    prio_units = set(priority_unit_ids or ())
    excluded = exclude_group_ids or set()

    pending: list[dict[str, Any]] = []
    for g in groups.values():
        if g.get("removed"):
            continue
        if g.get("status") not in ("PENDING", "STALE"):
            continue
        if str(g["group_id"]) in excluded:
            continue
        if unit_filter is not None and not (set(g.get("owner_units") or ()) & unit_filter):
            continue
        pending.append(g)

    if not pending:
        return [], {}

    raw_chunks: list[tuple[str, list[dict[str, Any]]]] = []
    cur_label = ""
    cur_chunk: list[dict[str, Any]] = []
    cur_chars = 0

    def _flush() -> None:
        nonlocal cur_chunk, cur_chars, cur_label
        if cur_chunk:
            raw_chunks.append((cur_label, cur_chunk))
            cur_chunk = []
            cur_chars = 0
            cur_label = ""

    if unit_filter is not None:
        # Targeted character mode: pack a unit's single-unit and shared skills together cohesively
        pending.sort(
            key=lambda g: (
                len(g.get("owner_units") or ()) > 1,
                int(g.get("primary_unit_id") or 0),
                int((g.get("skill_ids") or [0])[0]),
                str(g["group_id"]),
            )
        )
        if max_entries is not None and max_entries > 0:
            pending = pending[:max_entries]
        target_label = f"u{next(iter(unit_filter))}" if len(unit_filter) == 1 else "units"
        for m in pending:
            mlen = len(str(m["jp_popup"]))
            if cur_chunk and (len(cur_chunk) >= pack_size or cur_chars + mlen > SKILL_PACK_MAX_JP_CHARS):
                _flush()
            cur_label = target_label
            cur_chunk.append(m)
            cur_chars += mlen
        _flush()
    else:
        # Sort priority units first, then single-unit skills (by unit_id), then shared skills
        pending.sort(
            key=lambda g: (
                len(g.get("owner_units") or ()) > 1,
                0 if int(g.get("primary_unit_id") or 0) in prio_units else 1,
                int(g.get("primary_unit_id") or 0),
                int((g.get("skill_ids") or [0])[0]),
                str(g["group_id"]),
            )
        )
        if max_entries is not None and max_entries > 0:
            pending = pending[:max_entries]

        # Bucket by unit (or "Shared") and split cleanly into lean packs
        buckets: dict[tuple[bool, int, int], list[dict[str, Any]]] = defaultdict(list)
        for g in pending:
            is_shared = len(g.get("owner_units") or ()) > 1
            p_uid = 0 if is_shared else int(g.get("primary_unit_id") or 0)
            p_rank = 0 if (not is_shared and p_uid in prio_units) else 1
            buckets[(is_shared, p_rank, p_uid)].append(g)

        for (is_shared, _prank, uid), members in sorted(buckets.items()):
            bucket_label = "shared" if is_shared else f"u{uid}"
            # Keep small single-unit skills packed together up to pack_size without splitting a unit mid-way if avoidable
            if cur_chunk and (
                is_shared != (cur_label == "shared")
                or len(cur_chunk) + len(members) > pack_size
                or cur_chars + sum(len(str(m["jp_popup"])) for m in members) > SKILL_PACK_MAX_JP_CHARS
            ):
                _flush()
            for m in members:
                mlen = len(str(m["jp_popup"]))
                if cur_chunk and (len(cur_chunk) >= pack_size or cur_chars + mlen > SKILL_PACK_MAX_JP_CHARS):
                    _flush()
                if not cur_label:
                    cur_label = bucket_label
                elif cur_label != bucket_label:
                    cur_label = "units"
                cur_chunk.append(m)
                cur_chars += mlen
        _flush()

    if absorb_tail and len(raw_chunks) >= 2:
        prev_label, prev_chunk = raw_chunks[-2]
        last_label, last_chunk = raw_chunks[-1]
        same_kind = (prev_label == "shared") == (last_label == "shared")
        prev_chars = sum(len(str(m["jp_popup"])) for m in prev_chunk)
        last_chars = sum(len(str(m["jp_popup"])) for m in last_chunk)
        if (
            len(last_chunk) <= 2
            and same_kind
            and len(prev_chunk) + len(last_chunk) <= pack_size + 2
            and prev_chars + last_chars <= int(SKILL_PACK_MAX_JP_CHARS * 1.25)
        ):
            merged_label = (
                prev_label if prev_label == last_label
                else ("shared" if prev_label == "shared" else "units")
            )
            raw_chunks[-2] = (merged_label, [*prev_chunk, *last_chunk])
            raw_chunks.pop()

    if max_packs is not None and max_packs > 0:
        raw_chunks = raw_chunks[:max_packs]

    specs: list[dict[str, Any]] = []
    raw_packets: dict[str, bytes] = {}
    for idx, (label, chunk) in enumerate(raw_chunks, start=1):
        items = []
        compile_meta: dict[str, dict[str, Any]] = {}
        jp_texts: list[str] = []
        for g in chunk:
            it, cm = project_skill_item(g)
            items.append(it)
            compile_meta[it["id"]] = cm
            if it.get("clauses"):
                jp_texts.extend(str(c) for c in it["clauses"] if c)
            else:
                jp_texts.append(it["jp_popup"])
            if it.get("skill_name_jp"):
                jp_texts.append(it["skill_name_jp"])

        glossary_hits = _match_skill_glossary(jp_texts, glossary)
        binding_sha = _digest(
            {
                "pack_type": "skill_effects",
                "db_sha256": skill_state.get("last_synced_db_sha256", ""),
                "items": [(it["id"], compile_meta[it["id"]]["group_content_sha256"]) for it in items],
            }
        )
        wp_id = f"skills_{label}_p{idx:02d}_{generation_tag}_{binding_sha[:12]}"
        packet = {
            "pack_type": "skill_effects",
            "workpack_id": wp_id,
            "binding_sha256": binding_sha,
            "category": "SkillEffects",
            "glossary": glossary_hits,
            "entries": items,
            "compile_meta": compile_meta,
        }
        raw = json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        raw_packets[wp_id] = raw
        entry_ids = [it["id"] for it in items]
        specs.append(
            {
                "pack_type": "skill_effects",
                "workpack_id": wp_id,
                "binding_sha256": binding_sha,
                "category": "SkillEffects",
                "entry_ids": entry_ids,
                "target_ids": sorted(entry_ids),
                "jp_chars": sum(len(it["jp_popup"]) for it in items),
                "bytes": len(raw),
                "packet_sha256": hashlib.sha256(raw).hexdigest(),
                "linked_sha256": binding_sha,
                "input_path": f"packs/{wp_id}.workpack.json",
                "output_path": f"responses/{wp_id}.response.json",
            }
        )
    return specs, raw_packets


def _check_global_skill_collisions(
    skill_state: dict[str, Any],
    candidate_rules_by_gid: dict[str, list[str]],
) -> dict[str, str]:
    """Detect exact duplicate and non-numeric skeleton overlaps across new + existing verified skill rules."""
    pattern_owners: dict[str, set[str]] = defaultdict(set)
    shape_by_pattern: dict[str, Shape] = {}
    buckets: dict[str, set[str]] = defaultdict(set)

    all_gids = set(candidate_rules_by_gid.keys())
    for gid, g in sorted((skill_state.get("groups") or {}).items()):
        if g.get("removed"):
            continue
        if gid in candidate_rules_by_gid or g.get("status") == "VERIFIED":
            for _form, layout in _shapes_from_state_record(g):
                pat = layout.pattern()
                pattern_owners[pat].add(gid)
                shape_by_pattern.setdefault(pat, layout)
                tpl = "".join(layout.literals)
                skel = re.sub(collisions.NUM, "", tpl)
                buckets[skel].add(pat)

    failed_gids: dict[str, str] = {}
    # Fail closed on identical compiled regex patterns owned by two distinct group IDs.
    for _pat, owners in sorted(pattern_owners.items()):
        if len(owners) < 2:
            continue
        sorted_owners = sorted(owners)
        for cand_gid in sorted_owners:
            if cand_gid in all_gids:
                others = [o for o in sorted_owners if o != cand_gid]
                failed_gids[cand_gid] = f"Duplicate compiled regex collision with {', '.join(others)}"

    for _skel, pats in buckets.items():
        if len(pats) < 2:
            continue
        pat_list = sorted(pats)
        for i, pa in enumerate(pat_list):
            owners_a = sorted(pattern_owners[pa])
            for pb in pat_list[i + 1 :]:
                owners_b = sorted(pattern_owners[pb])
                cross_pairs = [
                    (ga, gb)
                    for ga in owners_a
                    for gb in owners_b
                    if ga != gb and (ga in all_gids or gb in all_gids)
                ]
                if not cross_pairs:
                    continue
                if collisions.overlap(shape_by_pattern[pa], shape_by_pattern[pb]):
                    for ga, gb in cross_pairs:
                        if ga in all_gids and ga not in failed_gids:
                            failed_gids[ga] = f"Regex overlap collision with {gb}"
                        if gb in all_gids and gb not in failed_gids:
                            failed_gids[gb] = f"Regex overlap collision with {ga}"
    return failed_gids


def commit_skill_answers(
    *,
    state_path: Any,
    skill_state: dict[str, Any],
    answers: dict[str, str],
    clause_answers: dict[str, list[str]] | None = None,
    holds: dict[str, str] | None = None,
    origin: str = "worker_agent",
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Compile, .NET-verify, collision-check, and commit valid skill answers with partial recovery."""
    groups = skill_state.get("groups", {})
    clause_map = clause_answers or {}
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    compiled: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    all_cases: list[dict[str, Any]] = []

    for gid, en_text in sorted(answers.items()):
        g = groups.get(gid)
        if g is None or g.get("removed"):
            errors[gid] = "Unknown or removed skill group ID"
            continue
        clause_en = clause_map.get(gid)
        if clause_en is not None:
            clauses_meta = list(g.get("clauses") or ())
            if not clauses_meta:
                errors[gid] = "Skill group lacks clauses metadata for clause_v1 commit"
                continue
            try:
                expected_en = assemble_popup_v2(g.get("cast_time"), clauses_meta, list(clause_en))
            except ValueError as exc:
                errors[gid] = f"clause_v1 assembly error: {exc}"
                continue
            if expected_en != en_text:
                errors[gid] = "clause_en re-assembly mismatch with submitted en_text"
                continue
        try:
            res = compile_group_en_from_state_record(g, en_text)
        except ValueError as exc:
            errors[gid] = str(exc)
            continue
        # Check python_ok immediately
        if not all(c["python_ok"] for c in res["cases"]):
            errors[gid] = "Python regex match verification failed"
            continue
        compiled[gid] = {
            **res,
            "en_text": en_text,
            "clause_en": list(clause_en) if clause_en is not None else None,
        }
        all_cases.extend(res["cases"])

    # Global collision check against existing VERIFIED + new candidate rules
    if compiled:
        col_errors = _check_global_skill_collisions(
            skill_state,
            {gid: info["compiled_rules"] for gid, info in compiled.items()},
        )
        for gid, reason in col_errors.items():
            compiled.pop(gid, None)
            errors[gid] = reason
        if col_errors:
            all_cases = [c for gid in compiled for c in compiled[gid]["cases"]]

    # Authoritative local .NET batch verification
    dotnet_ok_by_case: dict[str, bool] = {}
    if all_cases:
        try:
            batch = dotnet.run_batch(all_cases, progress=progress)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.update(dict.fromkeys(compiled, f".NET verification unavailable: {exc}"))
            return {"verified": [], "held": [], "errors": errors, "summary": skill_state.get("summary", {})}
        for c, row in zip(all_cases, batch["rows"], strict=True):
            if c["groups"] is None:
                ok = not row["success"]
            else:
                ok = (
                    row["success"]
                    and row["index"] == 0
                    and row["length"] == len(c["text"].encode("utf-16le")) // 2
                    and row["groups"] == c["groups"]
                    and row["value"] == c["expected"]
                )
            dotnet_ok_by_case[str(c["id"])] = ok

    verified_ids: list[str] = []
    held_ids: list[str] = []
    changed = False

    for gid, info in compiled.items():
        if not all(dotnet_ok_by_case.get(str(c["id"]), False) for c in info["cases"]):
            errors[gid] = ".NET regex verification failed"
            continue
        g = groups[gid]
        g["status"] = "VERIFIED"
        g["en_text"] = info["en_text"]
        if info.get("clause_en") is not None:
            g["assembly_mode"] = "clause_v1"
            g["assembly_version"] = SKILL_ASSEMBLY_VERSION
            g["clause_en"] = list(info["clause_en"])
        else:
            g["assembly_mode"] = "legacy_whole"
            g["assembly_version"] = 0
            g.pop("clause_en", None)
        g["compiled_rules"] = info["compiled_rules"]
        g["origin"] = origin
        g["hold_reason"] = ""
        g.pop("reassembly_pending", None)
        g.pop("reassembly_error", None)
        g["updated_at"] = now
        verified_ids.append(gid)
        changed = True

    for gid, reason in sorted((holds or {}).items()):
        g = groups.get(gid)
        if g is None or g.get("removed") or gid in verified_ids:
            continue
        g["status"] = "HELD"
        g["hold_reason"] = str(reason)[:500]
        g["updated_at"] = now
        held_ids.append(gid)
        changed = True

    if changed:
        recompute_skill_summary(skill_state)
        if state_path is not None:
            save_skill_state(state_path, skill_state)

    return {
        "verified": verified_ids,
        "held": held_ids,
        "errors": errors,
        "summary": skill_state.get("summary", {}),
    }
