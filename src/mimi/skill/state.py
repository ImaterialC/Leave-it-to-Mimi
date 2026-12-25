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
from mimi.extract.global_masterdb import GLOBAL_MASTERDB_ORIGIN, validate_global_translation
from mimi.extract.readonly import open_readonly_sqlite, sha256_file
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.progress import ProgressReporter, get_progress
from mimi.workpack.binding import is_protected_translation
from mimi.workpack.validator import validate_translation
from mimi.xuat.boss_desc import format_boss_description_en, is_boss_description_group
from mimi.xuat.codec import parse_mimi_header, parse_xuat_line, split_xuat_lines
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import MANAGED_ROOT
from mimi.xuat.patterns import (
    compile_template_regex_pattern,
    load_template_regex_field_specs,
    template_regex_replacement_to_en,
)

from . import collisions, dotnet
from .assembly import SKILL_ASSEMBLY_VERSION, assemble_popup_v2, assemble_skill_popup, format_skill_number
from .compiler import (
    Shape,
    build_action_prompt_text,
    build_skill_prompt_text,
    dotnet_replacement_to_en,
    rewrite_skill_en_placeholders,
    shape,
)
from .inventory import SkillInventoryResult, build_skill_inventory
from .metadata import extract_skill_group_metadata, infer_verified_constant_value
from .provenance import resolve_safe_skill_output_dir, write_json_atomic

STATE_SCHEMA_VERSION = 1
CONSTANT_FOLDING_VERSION = 1
SKILL_METADATA_VERSION = 3
_CLAUSE_PH_RE = re.compile(r"\{(\d+)\}")
BOOTSTRAP_ORIGIN = "mimi_managed_bootstrap"
SKILL_STAMP_RE = re.compile(r"^//\s*mimi:sk=(sk_[0-9a-f]{12}):([0-9a-f]{16})\s*$")
TEMPLATE_STAMP_RE = re.compile(r"^//\s*mimi:tr=([0-9a-f]{16}):([0-9a-f]{16})\s*$")
GLOBAL_ATTR_RE = re.compile(r"^//\s*\((global_master\.db_[A-Za-z0-9._-]+)\)\s*$")
SECTION_HEADER_RE = re.compile(r"^//\s*---\s+.+\s+---\s*$")
_NUM_CHAR_RE = re.compile(collisions.NUM)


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


def _cluster_popups(popups: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group popups into canonical lookup equivalence clusters via union-find."""
    by_id = {str(p["popup_id"]): p for p in popups}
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

    owners, _buckets = collisions.index(popups)
    for _key, members in owners.items():
        pids = sorted(members.keys())
        for pid in pids[1:]:
            union(pids[0], pid)

    clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pid in sorted(by_id):
        clusters[find(pid)].append(by_id[pid])
    return clusters


def _tokenize_skeleton_runs(
    orig_popup: dict[str, Any],
    form: str,
    fold_map: dict[tuple[str, str], str],
) -> tuple[str, list[list[tuple[str, int]]], list[str]] | None:
    """Split an original popup's lookup text into skeleton-aligned numeric/token runs."""
    key = orig_popup.get(f"{form}_lookup_template")
    if not key or (form == "retry" and orig_popup.get("retry_excluded")):
        return None
    pid = str(orig_popup["popup_id"])
    parts: list[str] = []
    occ_ids: list[str] = []
    for o in orig_popup.get("occurrences", ()):
        if o.get("visibility") != "VISIBLE":
            continue
        frag = o.get(f"normalized_{form}_fragment")
        if frag is None:
            continue
        frag_s = str(frag)
        if o.get("local_tokens") and "{0}" in frag_s:
            oid = str(o["occurrence_id"])
            oidx = len(occ_ids)
            occ_ids.append(oid)
            if (pid, oid) in fold_map:
                frag_s = frag_s.replace("{0}", f"\x03{oidx}\x04")
            else:
                frag_s = frag_s.replace("{0}", f"\x01{oidx}\x02")
        parts.append(frag_s)

    marked = "".join(parts)
    skel_chars: list[str] = []
    runs: list[list[tuple[str, int]]] = []
    cur_run: list[tuple[str, int]] = []
    i = 0
    n = len(marked)
    while i < n:
        ch = marked[i]
        if ch in ("\x01", "\x03"):
            end_ch = "\x02" if ch == "\x01" else "\x04"
            j = marked.index(end_ch, i + 1)
            oidx = int(marked[i + 1 : j])
            cur_run.append(("FOLD" if ch == "\x03" else "DYN", oidx))
            i = j + 1
        elif _NUM_CHAR_RE.match(ch):
            cur_run.append(("LIT", -1))
            i += 1
        else:
            runs.append(cur_run)
            cur_run = []
            skel_chars.append(ch)
            i += 1
    runs.append(cur_run)
    return "".join(skel_chars), runs, occ_ids


def _materialize_folded_popup(
    orig: dict[str, Any],
    fold_map: dict[tuple[str, str], str],
) -> dict[str, Any] | None:
    """Apply active constant folds to one READY_FOR_1B popup and re-assemble lookup/captures."""
    pid = str(orig["popup_id"])
    has_fold = any(
        o.get("visibility") == "VISIBLE" and (pid, str(o["occurrence_id"])) in fold_map
        for o in orig.get("occurrences", ())
    )
    if not has_fold:
        return dict(orig)

    occs = [dict(o) for o in orig.get("occurrences", ())]
    for o in occs:
        if o.get("visibility") != "VISIBLE":
            continue
        cval = fold_map.get((pid, str(o["occurrence_id"])))
        if cval is not None:
            o["decoded_description"] = str(o["decoded_description"]).replace("{0}", cval)

    assembled = assemble_skill_popup(occs)
    if assembled["assembly_status"] != "READY_FOR_1B":
        return None
    lk = assembled["lookup"]
    p2 = dict(orig)
    p2.update(
        {
            "assembly_status": assembled["assembly_status"],
            "hold_reasons": assembled["hold_reasons"],
            "plate_count_after_fold": assembled["plate_count_after_fold"],
            "initial_lookup_template": lk["initial_lookup_template"],
            "initial_lookup_sha256": lk["initial_lookup_sha256"],
            "retry_excluded": lk["retry_excluded"],
            "retry_exclusion_reasons": lk["retry_exclusion_reasons"],
            "retry_lookup_template": lk["retry_lookup_template"],
            "retry_lookup_sha256": lk["retry_lookup_sha256"],
            "has_lf_divergence": lk["has_lf_divergence"],
            "predicted_lookup_form": lk["predicted_lookup_form"],
            "predicted_lookup_template": lk["predicted_lookup_template"],
            "predicted_lookup_sha256": lk["predicted_lookup_sha256"],
            "lookup_hazards": lk["lookup_hazards"],
            "captures": assembled["captures"],
            "capture_layout_signature": assembled["capture_layout_signature"],
            "unsupported_braces": assembled["unsupported_braces"],
            "occurrences": occs,
        }
    )
    try:
        shape(p2, "initial")
        if (
            not p2["retry_excluded"]
            and p2["retry_lookup_template"]
            and p2["retry_lookup_template"] != p2["initial_lookup_template"]
        ):
            shape(p2, "retry")
    except ValueError:
        return None
    return p2


def fold_verified_constants_for_ready_popups(ready: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold verified non-scaling constant {0} values into literal numbers upstream of grouping.

    Operates on shallow copies so SkillInventoryResult / Slice 1A/1B pins remain untouched.
    Includes a slot-precise overlap guard: if folding a constant {0} creates a regex overlap
    against a dynamic {0} in another popup on the same non-numeric skeleton (e.g. RF capped TP
    vs pre-261 scaling TP, or constant buff vs scaling EX+ buff), only the conflicting slot(s)
    are unfolded back to {0} so corpus-wide regex overlaps stay zero.
    """
    if not ready:
        return []

    orig_by_id: dict[str, dict[str, Any]] = {str(p["popup_id"]): p for p in ready}
    raw_occ_to_cap: dict[str, dict[str, int]] = {}
    raw_cap_count: dict[str, int] = {}
    fold_map: dict[tuple[str, str], str] = {}

    for p in ready:
        pid = str(p["popup_id"])
        o2c: dict[str, int] = {}
        max_c = 0
        for c in p.get("captures", ()):
            cidx = int(c["capture_index"])
            o2c.setdefault(str(c["occurrence_id"]), cidx)
            if cidx > max_c:
                max_c = cidx
        raw_occ_to_cap[pid] = o2c
        raw_cap_count[pid] = max_c

        for o in p.get("occurrences", ()):
            if o.get("visibility") != "VISIBLE":
                continue
            toks = o.get("local_tokens") or ()
            if not toks or not all(
                isinstance(t, dict) and t.get("placeholder_key") == "0" and t.get("supported")
                for t in toks
            ):
                continue
            hit = infer_verified_constant_value(o)
            if hit is not None:
                fold_map[(pid, str(o["occurrence_id"]))] = hit[0]

    folded: list[dict[str, Any]] = [dict(p) for p in ready]
    for _ in range(8):
        if not fold_map:
            folded = [dict(p) for p in ready]
            break

        invalid_pids: set[str] = set()
        trial: list[dict[str, Any]] = []
        for p in ready:
            mat = _materialize_folded_popup(p, fold_map)
            if mat is None:
                invalid_pids.add(str(p["popup_id"]))
                trial.append(dict(p))
            else:
                trial.append(mat)
        if invalid_pids:
            for k in [k for k in fold_map if k[0] in invalid_pids]:
                fold_map.pop(k, None)
            continue

        folded = trial
        clusters = _cluster_popups(folded)

        pattern_to_cid: dict[str, str] = {}
        shape_by_pattern: dict[str, Shape] = {}
        form_by_pattern: dict[str, str] = {}
        popup_by_pattern: dict[str, str] = {}
        skel_buckets: dict[str, set[str]] = defaultdict(set)
        for cid, mems in clusters.items():
            seen_cluster_pats: set[str] = set()
            for mem in mems:
                for form in ("initial", "retry"):
                    if form == "retry" and (
                        mem["retry_excluded"]
                        or not mem["retry_lookup_template"]
                        or mem["retry_lookup_template"] == mem["initial_lookup_template"]
                    ):
                        continue
                    sh = shape(mem, form)
                    pat = sh.pattern()
                    if pat in seen_cluster_pats:
                        continue
                    seen_cluster_pats.add(pat)
                    pattern_to_cid[pat] = cid
                    shape_by_pattern[pat] = sh
                    form_by_pattern[pat] = form
                    popup_by_pattern[pat] = str(mem["popup_id"])
                    skel = re.sub(collisions.NUM, "", "".join(sh.literals))
                    skel_buckets[skel].add(pat)

        to_unfold: set[tuple[str, str]] = set()
        for pats in skel_buckets.values():
            if len(pats) < 2:
                continue
            pat_list = sorted(pats)
            for i, pa in enumerate(pat_list):
                ga = pattern_to_cid[pa]
                for pb in pat_list[i + 1 :]:
                    gb = pattern_to_cid[pb]
                    if ga == gb:
                        continue
                    samples = collisions.probes(shape_by_pattern[pa], shape_by_pattern[pb])
                    if samples is None:
                        continue
                    ra = re.compile(pa)
                    rb = re.compile(pb)
                    if not any(ra.search(s) and rb.search(s) for s in samples):
                        continue

                    pair_unfolded: set[tuple[str, str]] = set()
                    form_a = form_by_pattern[pa]
                    form_b = form_by_pattern[pb]
                    rm_a = _tokenize_skeleton_runs(orig_by_id[popup_by_pattern[pa]], form_a, fold_map)
                    rm_b = _tokenize_skeleton_runs(orig_by_id[popup_by_pattern[pb]], form_b, fold_map)
                    if rm_a is not None and rm_b is not None and len(rm_a[1]) == len(rm_b[1]):
                        for run_idx, (ra_toks, rb_toks) in enumerate(zip(rm_a[1], rm_b[1], strict=True)):
                            a_dyn = any(k == "DYN" for k, _ in ra_toks)
                            b_dyn = any(k == "DYN" for k, _ in rb_toks)
                            a_fold = any(k == "FOLD" for k, _ in ra_toks)
                            b_fold = any(k == "FOLD" for k, _ in rb_toks)
                            if a_dyn and b_fold:
                                for m in clusters[gb]:
                                    mpid = str(m["popup_id"])
                                    rm_m = _tokenize_skeleton_runs(orig_by_id[mpid], form_b, fold_map)
                                    if rm_m is not None and run_idx < len(rm_m[1]):
                                        for k, oidx in rm_m[1][run_idx]:
                                            if k == "FOLD":
                                                pair_unfolded.add((mpid, rm_m[2][oidx]))
                            if b_dyn and a_fold:
                                for m in clusters[ga]:
                                    mpid = str(m["popup_id"])
                                    rm_m = _tokenize_skeleton_runs(orig_by_id[mpid], form_a, fold_map)
                                    if rm_m is not None and run_idx < len(rm_m[1]):
                                        for k, oidx in rm_m[1][run_idx]:
                                            if k == "FOLD":
                                                pair_unfolded.add((mpid, rm_m[2][oidx]))

                    if not pair_unfolded:
                        for cid in (ga, gb):
                            for m in clusters[cid]:
                                mpid = str(m["popup_id"])
                                for o in orig_by_id[mpid].get("occurrences", ()):
                                    key = (mpid, str(o["occurrence_id"]))
                                    if key in fold_map:
                                        pair_unfolded.add(key)
                    to_unfold.update(pair_unfolded)

        if not to_unfold:
            break
        for k in to_unfold:
            fold_map.pop(k, None)

    for p2 in folded:
        pid = str(p2["popup_id"])
        orig = orig_by_id[pid]
        p2["_raw_initial_lookup_sha256"] = str(orig["initial_lookup_sha256"])
        p2["_raw_retry_lookup_sha256"] = (
            str(orig["retry_lookup_sha256"] or "") if not orig["retry_excluded"] else ""
        )
        p2["_raw_retry_lookup_sha256_raw"] = orig["retry_lookup_sha256"]
        p2["_raw_capture_count"] = raw_cap_count[pid]
        fmap: dict[int, str] = {}
        o2c = raw_occ_to_cap[pid]
        for o in orig.get("occurrences", ()):
            oid = str(o["occurrence_id"])
            cval = fold_map.get((pid, oid))
            if cval is not None and oid in o2c:
                fmap[o2c[oid]] = cval
        p2["_folded_capture_map"] = fmap

    return folded


def _group_ready_popups(inv: SkillInventoryResult) -> list[dict[str, Any]]:
    """Fold verified constants, then collapse READY_FOR_1B popups into canonical lookup groups."""
    ready = [p for p in inv.popups if p.get("assembly_status") == "READY_FOR_1B"]
    if not ready:
        return []

    folded_ready = fold_verified_constants_for_ready_popups(ready)
    clusters = _cluster_popups(folded_ready)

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

        # Build lean prompt data & regex compile metadata once from canonical representative + group facts.
        # Also include any distinct initial/retry lookup patterns from LF-divergent cluster members
        # so non-representative members never lose initial lookup coverage.
        jp_popup, placeholders = build_skill_prompt_text(rep, "initial")
        init_shape = shape(rep, "initial")
        init_cap_count = max(init_shape.groups, default=0)
        seen_patterns: set[str] = {init_shape.pattern()}
        patterns = [{"form": "initial", "pattern": init_shape.pattern(), "literals": list(init_shape.literals), "groups": list(init_shape.groups)}]
        if retry_tpl and retry_tpl != init_tpl:
            retry_shape = shape(rep, "retry")
            rpat = retry_shape.pattern()
            if rpat not in seen_patterns:
                seen_patterns.add(rpat)
                patterns.append({"form": "retry", "pattern": rpat, "literals": list(retry_shape.literals), "groups": list(retry_shape.groups)})
        extra_member_shas: set[str] = set()
        extra_idx = 0
        for m in members[1:]:
            for m_form in ("initial", "retry"):
                if m_form == "retry" and m.get("retry_excluded"):
                    continue
                m_tpl = str(m.get(f"{m_form}_lookup_template") or "")
                if not m_tpl:
                    continue
                try:
                    m_shape = shape(m, m_form)
                except ValueError:
                    continue
                if max(m_shape.groups, default=0) != init_cap_count:
                    continue
                mpat = m_shape.pattern()
                if mpat not in seen_patterns:
                    seen_patterns.add(mpat)
                    extra_idx += 1
                    patterns.append(
                        {
                            "form": f"member_{m_form}_{extra_idx}",
                            "pattern": mpat,
                            "literals": list(m_shape.literals),
                            "groups": list(m_shape.groups),
                        }
                    )
                    m_sha = str(m.get(f"{m_form}_lookup_sha256") or "")
                    if m_sha:
                        extra_member_shas.add(m_sha)

        facts = extract_skill_group_metadata(members)
        # Attach numbered JP text onto visible action facts
        rep_visible_occs = [
            o for o in rep["occurrences"] if o.get("visibility") == "VISIBLE"
        ]
        vis_by_slot = {
            int(o["slot_index"]): build_action_prompt_text(o, rep["captures"])
            for o in rep_visible_occs
        }
        lean_actions: list[dict[str, Any]] = []
        for a in facts["actions"]:
            item = dict(a)
            slot = int(item["slot"])
            if slot in vis_by_slot and not item.get("hidden"):
                item["jp"] = vis_by_slot[slot]
            lean_actions.append(item)

        lean_clauses: list[dict[str, Any]] = []
        for c_idx, c_fact in enumerate(facts.get("clauses") or ()):
            c_item = dict(c_fact)
            if c_idx < len(rep_visible_occs):
                c_jp = build_action_prompt_text(rep_visible_occs[c_idx], rep["captures"])
            else:
                c_jp = vis_by_slot.get(int(c_item.get("slot") or 0), "")
            c_item["jp"] = c_jp
            seen_ph: set[str] = set()
            c_phs: list[str] = []
            for m_ph in _CLAUSE_PH_RE.finditer(c_jp):
                tok = f"{{{m_ph.group(1)}}}"
                if tok not in seen_ph:
                    seen_ph.add(tok)
                    c_phs.append(tok)
            c_item["placeholders"] = c_phs
            lean_clauses.append(c_item)

        jp_text_payload: dict[str, Any] = {
            "initial_lookup_sha256": init_sha,
            "retry_lookup_sha256": retry_sha,
            "capture_layout_signature": list(rep.get("capture_layout_signature") or ()),
            "clauses": [
                {
                    "jp": c["jp"],
                    "kind": c["kind"],
                    "placeholders": c["placeholders"],
                }
                for c in lean_clauses
            ],
        }
        if extra_member_shas:
            jp_text_payload["extra_lookup_sha256s"] = sorted(extra_member_shas)
        jp_text_sha = _canonical_sha256(jp_text_payload)
        facts_sha = _canonical_sha256(
            {
                "cast_time": facts["cast_time"],
                "clauses": [
                    {
                        "idx": c["idx"],
                        "kind": c["kind"],
                        "duration": c.get("duration"),
                        "radius": c.get("radius"),
                        "range": c.get("range"),
                        "jp_dur_status": c.get("jp_dur_status"),
                        "disputed": c.get("disputed") or [],
                    }
                    for c in lean_clauses
                ],
                "omitted_disputed": facts["omitted_disputed"],
            }
        )

        owner_units = sorted({int(m["unit_id"]) for m in members})
        unit_names_by_id = {
            str(m["unit_id"]): (str(m.get("unit_name_en") or "") or str(m.get("unit_name_jp") or f"Unit_{m['unit_id']}"))
            for m in members
        }
        skill_ids = sorted({int(m["skill_id"]) for m in members})
        popup_ids = [str(m["popup_id"]) for m in members]

        group_rec: dict[str, Any] = {
            "group_id": group_id,
            "initial_lookup_template": init_tpl,
            "initial_lookup_sha256": init_sha,
            "retry_lookup_template": retry_tpl,
            "retry_lookup_sha256": retry_sha,
            "retry_excluded": bool(rep["retry_excluded"]),
            "group_content_sha256": group_content_sha,
            "jp_text_sha256": jp_text_sha,
            "facts_sha256": facts_sha,
            "assembly_version": SKILL_ASSEMBLY_VERSION,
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
            "clauses": lean_clauses,
            "omitted_disputed": facts["omitted_disputed"],
            "disputes": facts.get("disputes") or [],
            "compile_patterns": patterns,
        }

        # Attach transient upgrade metadata when every member had an identical unfolded template & fold map
        raw_pairs = {
            (str(m["_raw_initial_lookup_sha256"]), str(m["_raw_retry_lookup_sha256"]))
            for m in members
        }
        raw_caps = {int(m["_raw_capture_count"]) for m in members}
        fold_maps = {tuple(sorted(m["_folded_capture_map"].items())) for m in members}
        if len(raw_pairs) == 1 and len(raw_caps) == 1 and len(fold_maps) == 1:
            raw_init_sha, raw_retry_sha = next(iter(raw_pairs))
            raw_fmap = dict(next(iter(fold_maps)))
            if raw_fmap:
                raw_key_sha = _canonical_sha256({"initial": raw_init_sha, "retry": raw_retry_sha})
                raw_content_sha = _canonical_sha256(
                    [
                        {
                            "popup_id": m["popup_id"],
                            "content_sha256": m["content_sha256"],
                            "skill_desc_jp": m.get("skill_desc_jp", ""),
                            "initial_lookup_sha256": m["_raw_initial_lookup_sha256"],
                            "retry_lookup_sha256": m["_raw_retry_lookup_sha256_raw"],
                        }
                        for m in members
                    ]
                )
                group_rec["_fold_upgrade"] = {
                    "raw_group_id": f"sk_{raw_key_sha[:12]}",
                    "raw_group_content_sha256": raw_content_sha,
                    "raw_capture_count": next(iter(raw_caps)),
                    "folded_capture_map": raw_fmap,
                }

        groups.append(group_rec)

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
        and existing.get("constant_folding_version") == CONSTANT_FOLDING_VERSION
        and existing.get("metadata_version") == SKILL_METADATA_VERSION
        and existing.get("assembly_version") == SKILL_ASSEMBLY_VERSION
        and existing.get("groups")
        and not any(
            not g.get("removed") and g.get("reassembly_pending")
            for g in existing.get("groups", {}).values()
        )
    ):
        refreshed = _refresh_cached_skill_patterns(existing)
        recompute_skill_summary(existing)
        if refreshed:
            save_skill_state(path, existing)
        return existing, refreshed

    glossary_path = cfg.resolved_glossary_dir if cfg.resolved_glossary_dir.is_dir() else None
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

    from .workflow import _check_global_skill_collisions, compile_group_en_from_state_record

    seen_ids: set[str] = set()
    upgrade_candidates: dict[str, tuple[str, dict[str, Any], str, dict[str, Any]]] = {}
    reassembly_candidates: dict[str, tuple[dict[str, Any], list[str], str, dict[str, Any]]] = {}
    for raw_g in fresh_groups:
        fold_upgrade = raw_g.get("_fold_upgrade")
        g = {k: v for k, v in raw_g.items() if not k.startswith("_")}
        gid = g["group_id"]
        seen_ids.add(gid)
        prev = old_groups.get(gid)
        if prev is not None and not prev.get("removed"):
            prev_status = str(prev.get("status") or "PENDING")
            prev_origin = str(prev.get("origin") or "")
            prev_en = str(prev.get("en_text") or "")
            prev_sha = str(prev.get("group_content_sha256") or "")
            prev_mode = str(prev.get("assembly_mode") or "legacy_whole")
            prev_clause_en = prev.get("clause_en")
            has_valid_clause_en = (
                prev_mode == "clause_v1"
                and isinstance(prev_clause_en, list)
                and bool(prev_clause_en)
                and all(isinstance(x, str) for x in prev_clause_en)
            )
            can_clause_reassemble = (
                (
                    prev_status == "VERIFIED"
                    or (prev_status == "STALE" and bool(prev.get("reassembly_pending")))
                )
                and bool(prev_origin)
                and has_valid_clause_en
                and str(prev.get("jp_text_sha256") or "") == str(g.get("jp_text_sha256") or "")
            )
            if can_clause_reassemble:
                if (
                    prev_status == "VERIFIED"
                    and str(prev.get("facts_sha256") or "") == str(g.get("facts_sha256") or "")
                    and int(prev.get("assembly_version") or 0) == SKILL_ASSEMBLY_VERSION
                    and prev_en
                ):
                    merged = {
                        **g,
                        "status": "VERIFIED",
                        "assembly_mode": "clause_v1",
                        "assembly_version": SKILL_ASSEMBLY_VERSION,
                        "en_text": prev_en,
                        "clause_en": list(prev_clause_en),
                        "prior_en": str(prev.get("prior_en") or ""),
                        "compiled_rules": list(prev.get("compiled_rules") or []),
                        "origin": prev_origin,
                        "truth_version": str(prev.get("truth_version") or truth_ver),
                        "derived_db_sha256": str(prev.get("derived_db_sha256") or db_sha),
                        "hold_reason": "",
                        "updated_at": str(prev.get("updated_at") or now),
                        "removed": False,
                    }
                else:
                    # Balance patch, assembly bump, or retry after transient verifier outage with
                    # identical JP text: deterministically re-assemble, recompile, and batch .NET
                    # re-verify with 0 LLM calls. Preserve clause_v1 + clause_en across transient
                    # verifier failures so subsequent syncs recover cleanly without downgrading.
                    prior_en_val = prev_en or str(prev.get("prior_en") or "")
                    reasm_err = ""
                    try:
                        reassembled_en = assemble_popup_v2(
                            g.get("cast_time"),
                            list(g.get("clauses") or ()),
                            list(prev_clause_en),
                        )
                        comp = compile_group_en_from_state_record(g, reassembled_en)
                        if comp["cases"] and all(c["python_ok"] for c in comp["cases"]):
                            reassembly_candidates[gid] = (prev, list(prev_clause_en), reassembled_en, comp)
                        else:
                            reasm_err = "python_regex_verification_failed"
                    except ValueError as exc:
                        reasm_err = str(exc)

                    if gid in reassembly_candidates:
                        merged = {
                            **g,
                            "status": "STALE",
                            "assembly_mode": "clause_v1",
                            "assembly_version": SKILL_ASSEMBLY_VERSION,
                            "en_text": "",
                            "clause_en": list(prev_clause_en),
                            "prior_en": prior_en_val,
                            "compiled_rules": [],
                            "origin": prev_origin,
                            "truth_version": truth_ver,
                            "derived_db_sha256": db_sha,
                            "hold_reason": "",
                            "reassembly_pending": True,
                            "reassembly_error": "",
                            "updated_at": now,
                            "removed": False,
                        }
                    else:
                        merged = {
                            **g,
                            "status": "STALE",
                            "assembly_mode": "legacy_whole",
                            "assembly_version": 0,
                            "en_text": "",
                            "prior_en": prior_en_val,
                            "compiled_rules": [],
                            "origin": prev_origin,
                            "truth_version": truth_ver,
                            "derived_db_sha256": db_sha,
                            "hold_reason": "",
                            "reassembly_error": reasm_err,
                            "updated_at": now,
                            "removed": False,
                        }
            elif (
                prev_status == "VERIFIED"
                and prev_mode != "clause_v1"
                and prev_origin
                and prev_en
                and prev_sha == g["group_content_sha256"]
            ):
                merged = {
                    **g,
                    "status": "VERIFIED",
                    "assembly_mode": "legacy_whole",
                    "assembly_version": 0,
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
                    "assembly_mode": "legacy_whole",
                    "assembly_version": 0,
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
                    "assembly_mode": prev_mode,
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
                    "assembly_mode": prev_mode,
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

            # Safe deterministic 1-to-1 upgrade for VERIFIED groups whose only change is constant folding
            if isinstance(fold_upgrade, dict):
                old_gid = str(fold_upgrade.get("raw_group_id") or "")
                old_prev = old_groups.get(old_gid)
                if (
                    old_prev is not None
                    and old_gid not in fresh_ids
                    and not old_prev.get("removed")
                    and str(old_prev.get("status") or "") == "VERIFIED"
                    and str(old_prev.get("origin") or "").strip()
                    and str(old_prev.get("en_text") or "").strip()
                    and list(old_prev.get("popup_ids") or []) == list(g["popup_ids"])
                    and str(old_prev.get("group_content_sha256") or "") == str(fold_upgrade.get("raw_group_content_sha256") or "")
                    and old_prev.get("cast_time") == g.get("cast_time")
                    and list(old_prev.get("omitted_disputed") or []) == list(g.get("omitted_disputed") or [])
                    and int(old_prev.get("capture_count", -1)) == int(fold_upgrade.get("raw_capture_count", -2))
                ):
                    try:
                        upgraded_en = rewrite_skill_en_placeholders(
                            str(old_prev["en_text"]),
                            int(fold_upgrade["raw_capture_count"]),
                            dict(fold_upgrade["folded_capture_map"]),
                        )
                        comp = compile_group_en_from_state_record(g, upgraded_en)
                        if comp["cases"] and all(c["python_ok"] for c in comp["cases"]):
                            upgrade_candidates[gid] = (old_gid, old_prev, upgraded_en, comp)
                    except ValueError:
                        pass

            merged = {
                **g,
                "status": "STALE" if revamp_prior_en else "PENDING",
                "assembly_mode": "clause_v1",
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

    # Batch-verify deterministic clause_v1 balance-patch re-assemblies against collisions + .NET Regex
    if reassembly_candidates:
        col_errors_r = _check_global_skill_collisions(
            {"groups": new_groups},
            {gid: info[3]["compiled_rules"] for gid, info in reassembly_candidates.items()},
        )
        for bad_gid, col_reason in col_errors_r.items():
            reassembly_candidates.pop(bad_gid, None)
            if bad_gid in new_groups:
                new_groups[bad_gid]["reassembly_pending"] = False
                new_groups[bad_gid]["reassembly_error"] = col_reason

        all_reasm_cases = [c for info in reassembly_candidates.values() for c in info[3]["cases"]]
        dotnet_reasm_passed: set[str] = set()
        dotnet_reasm_exc: str = ""
        if all_reasm_cases:
            try:
                batch_r = dotnet.run_batch(all_reasm_cases, progress=progress)
                for c, row in zip(all_reasm_cases, batch_r["rows"], strict=True):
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
                        dotnet_reasm_passed.add(str(c["id"]))
            except (ValueError, OSError, Exception) as exc:
                dotnet_reasm_passed = set()
                dotnet_reasm_exc = str(exc) or type(exc).__name__

        for gid, (prev_rec, prev_clauses, reassembled_en, comp) in reassembly_candidates.items():
            cases = comp["cases"]
            target = new_groups[gid]
            if cases and all(str(c["id"]) in dotnet_reasm_passed for c in cases):
                target["status"] = "VERIFIED"
                target["assembly_mode"] = "clause_v1"
                target["assembly_version"] = SKILL_ASSEMBLY_VERSION
                target["en_text"] = reassembled_en
                target["clause_en"] = prev_clauses
                target["prior_en"] = str(prev_rec.get("prior_en") or "")
                target["compiled_rules"] = comp["compiled_rules"]
                target["origin"] = str(prev_rec.get("origin") or "")
                target["truth_version"] = truth_ver
                target["derived_db_sha256"] = db_sha
                target["hold_reason"] = ""
                target.pop("reassembly_pending", None)
                target.pop("reassembly_error", None)
                target["updated_at"] = now
            elif dotnet_reasm_exc:
                # Transient verifier outage: preserve retryable clause_v1 + clause_en state.
                target["reassembly_pending"] = True
                target["reassembly_error"] = f"dotnet_unavailable: {dotnet_reasm_exc}"
            else:
                # Verifier ran and rejected this candidate: keep clause_en intact for inspection,
                # but clear pending flag so non-forced syncs do not spin on deterministic failures.
                target["reassembly_pending"] = False
                target["reassembly_error"] = "dotnet_verification_failed"

    # Batch-verify safe deterministic VERIFIED upgrades against collision checks and .NET Regex
    upgraded_old_gids: set[str] = set()
    if upgrade_candidates:
        col_errors = _check_global_skill_collisions(
            {"groups": new_groups},
            {gid: info[3]["compiled_rules"] for gid, info in upgrade_candidates.items()},
        )
        for bad_gid in col_errors:
            upgrade_candidates.pop(bad_gid, None)

        all_upgrade_cases = [c for info in upgrade_candidates.values() for c in info[3]["cases"]]
        dotnet_passed_ids: set[str] = set()
        if all_upgrade_cases:
            try:
                batch = dotnet.run_batch(all_upgrade_cases, progress=progress)
                for c, row in zip(all_upgrade_cases, batch["rows"], strict=True):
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
                dotnet_passed_ids = set()

        for gid, (old_gid, old_prev, upgraded_en, comp) in upgrade_candidates.items():
            cases = comp["cases"]
            if cases and all(str(c["id"]) in dotnet_passed_ids for c in cases):
                target = new_groups[gid]
                target["status"] = "VERIFIED"
                target["en_text"] = upgraded_en
                target["prior_en"] = str(old_prev.get("prior_en") or "")
                target["compiled_rules"] = comp["compiled_rules"]
                target["origin"] = str(old_prev.get("origin") or "")
                target["truth_version"] = truth_ver
                target["derived_db_sha256"] = db_sha
                target["hold_reason"] = ""
                target["updated_at"] = now
                upgraded_old_gids.add(old_gid)

    # Retain removed entries with prior translations marked removed=True so history is preserved without exporting
    for gid, prev in old_groups.items():
        if gid not in seen_ids and gid not in upgraded_old_gids and (prev.get("en_text") or prev.get("prior_en")):
            archived = dict(prev)
            archived["removed"] = True
            new_groups[gid] = archived

    state: dict[str, Any] = {
        "schema_version": STATE_SCHEMA_VERSION,
        "constant_folding_version": CONSTANT_FOLDING_VERSION,
        "metadata_version": SKILL_METADATA_VERSION,
        "assembly_version": SKILL_ASSEMBLY_VERSION,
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
    _refresh_cached_skill_patterns(state)
    recompute_skill_summary(state)
    save_skill_state(path, state)
    return state, True


def bootstrap_from_managed_tree(
    *,
    cfg: MimiConfig,
    store: WorkspaceStore,
    glossary: ActiveGlossaryV4,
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

    # Index active ordinary entries by key_collapsed_sha (plus LHS-stripped sha when configured),
    # and template_regex entries by // mimi:tr= stamp and compiled (kind, pattern).
    entries_by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    tr_by_stamp: dict[tuple[str, str], list[tuple[dict[str, Any], list[str]]]] = defaultdict(list)
    tr_by_pattern: dict[tuple[str, str], list[tuple[dict[str, Any], list[str]]]] = defaultdict(list)
    if bootstrap_ordinary:
        tr_field_specs = load_template_regex_field_specs(cfg.extraction_schema_path)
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
            if str(row.get("export_mode") or "literal") == "template_regex":
                tr_kind, tr_cap = tr_field_specs.get(
                    (str(row["source_table"]), str(row["field_path"])), ("r", "auto")
                )
                compiled_tr = compile_template_regex_pattern(raw_jp, capture_mode=tr_cap)
                if compiled_tr is not None:
                    tr_pat, tr_slots, _ = compiled_tr
                    tr_by_pattern[(tr_kind, tr_pat)].append((row, tr_slots))
                    stamp_key = (str(row["entry_id"])[:16], str(row["source_sha256"])[:16])
                    tr_by_stamp[stamp_key].append((row, tr_slots))
                continue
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

    v4_engine = GlossaryPlaceholderEngine(glossary.rule_view_data)

    now = utc_now_iso()
    ordinary_writes: list[tuple[dict[str, Any], str, dict[str, Any], str, str, str]] = []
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
            pending_tr_stamp: tuple[str, str] | None = None
            pending_tr_global_tag = ""
            active_global_tag = ""

            for idx, line in enumerate(lines, start=1):
                stripped = line.strip()
                if SECTION_HEADER_RE.match(stripped):
                    active_global_tag = ""
                    pending_stamp = None
                    pending_tr_stamp = None
                    pending_tr_global_tag = ""
                    continue
                m_global = GLOBAL_ATTR_RE.match(stripped)
                if m_global:
                    active_global_tag = m_global.group(1)
                    pending_tr_global_tag = active_global_tag
                    pending_stamp = None
                    continue
                m_stamp = SKILL_STAMP_RE.match(stripped)
                if m_stamp:
                    pending_stamp = (m_stamp.group(1), m_stamp.group(2))
                    pending_tr_stamp = None
                    pending_tr_global_tag = ""
                    continue
                m_tr_stamp = TEMPLATE_STAMP_RE.match(stripped)
                if m_tr_stamp:
                    pending_tr_stamp = (m_tr_stamp.group(1), m_tr_stamp.group(2))
                    pending_stamp = None
                    continue
                parsed = parse_xuat_line(line, idx)
                if parsed.kind == "entry":
                    pending_stamp = None
                    pending_tr_stamp = None
                    pending_tr_global_tag = ""
                    active_entries_in_file += 1
                    if not bootstrap_ordinary:
                        continue
                    en_val = parsed.decoded_value.strip()
                    if not en_val:
                        continue
                    ksha = compute_four_forms(parsed.decoded_key).trimmed_collapsed_sha
                    matched_entries = entries_by_ksha.get(ksha, ())
                    if matched_entries and is_boss_description_group(
                        matched_entries, newline_strip=cfg.newline_strip
                    ):
                        en_val = format_boss_description_en(en_val)
                    for entry in matched_entries:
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
                        if active_global_tag:
                            g_ok, _g_errs = validate_global_translation(
                                entry,
                                en_val,
                                expected_source_sha=str(entry["source_sha256"]),
                            )
                            if g_ok:
                                val_meta: dict[str, Any] = {
                                    "ok": True,
                                    "source": GLOBAL_MASTERDB_ORIGIN,
                                    "source_tag": active_global_tag,
                                    "gate5_status": "skipped_global",
                                    "bootstrapped": True,
                                }
                                ordinary_writes.append(
                                    (
                                        entry,
                                        en_val,
                                        val_meta,
                                        GLOBAL_MASTERDB_ORIGIN,
                                        f"{active_global_tag}:bootstrap:{rel}",
                                        rel,
                                    )
                                )
                            else:
                                counts["ordinary_skipped"] += 1
                        else:
                            vres = validate_translation(
                                entry=entry,
                                en_text=en_val,
                                glossary=glossary,
                                val_config=cfg.validation,
                                newline_strip=cfg.newline_strip,
                                store=store,
                                expected_source_sha=str(entry["source_sha256"]),
                                engine=v4_engine,
                                ack_warnings=False,
                            )
                            if vres.ok and not vres.soft_flags:
                                ordinary_writes.append(
                                    (entry, en_val, vres.to_dict(), BOOTSTRAP_ORIGIN, rel, rel)
                                )
                            else:
                                counts["ordinary_skipped"] += 1
                elif parsed.kind == "regex":
                    active_entries_in_file += 1
                    stamp_used = pending_stamp
                    tr_stamp_used = pending_tr_stamp
                    tr_global_used = pending_tr_global_tag
                    pending_stamp = None
                    pending_tr_stamp = None
                    pending_tr_global_tag = ""

                    matched_tr: list[tuple[dict[str, Any], list[str]]] = []
                    if bootstrap_ordinary:
                        if tr_stamp_used is not None and tr_stamp_used in tr_by_stamp:
                            matched_tr = tr_by_stamp[tr_stamp_used]
                        elif (parsed.regex_kind, parsed.decoded_key) in tr_by_pattern:
                            matched_tr = tr_by_pattern[(parsed.regex_kind, parsed.decoded_key)]
                    if matched_tr:
                        for entry, slot_order in matched_tr:
                            en_val = template_regex_replacement_to_en(parsed.decoded_value, slot_order).strip()
                            if not en_val:
                                continue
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
                            if tr_global_used:
                                g_ok, _g_errs = validate_global_translation(
                                    entry,
                                    en_val,
                                    expected_source_sha=str(entry["source_sha256"]),
                                )
                                if g_ok:
                                    val_meta = {
                                        "ok": True,
                                        "source": GLOBAL_MASTERDB_ORIGIN,
                                        "source_tag": tr_global_used,
                                        "gate5_status": "skipped_global",
                                        "bootstrapped": True,
                                    }
                                    ordinary_writes.append(
                                        (
                                            entry,
                                            en_val,
                                            val_meta,
                                            GLOBAL_MASTERDB_ORIGIN,
                                            f"{tr_global_used}:bootstrap:{rel}",
                                            rel,
                                        )
                                    )
                                else:
                                    counts["ordinary_skipped"] += 1
                            else:
                                vres = validate_translation(
                                    entry=entry,
                                    en_text=en_val,
                                    glossary=glossary,
                                    val_config=cfg.validation,
                                    newline_strip=cfg.newline_strip,
                                    store=store,
                                    expected_source_sha=str(entry["source_sha256"]),
                                    engine=v4_engine,
                                    ack_warnings=False,
                                )
                                if vres.ok and not vres.soft_flags:
                                    ordinary_writes.append(
                                        (entry, en_val, vres.to_dict(), BOOTSTRAP_ORIGIN, rel, rel)
                                    )
                                else:
                                    counts["ordinary_skipped"] += 1
                        continue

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
                    pending_tr_stamp = None
                    pending_tr_global_tag = ""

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
            for entry, en_val, val_dict, origin_val, origin_ref_val, _rel in ordinary_writes:
                eid = str(entry["entry_id"])
                if eid in seen_eids:
                    continue
                seen_eids.add(eid)
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=str(entry["source_sha256"]),
                    en_text=en_val,
                    status="REVIEWED",
                    origin=origin_val,
                    origin_ref=origin_ref_val,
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
                target["assembly_mode"] = "legacy_whole"
                target["assembly_version"] = 0
                target["en_text"] = en_text
                target.pop("clause_en", None)
                target["compiled_rules"] = rules
                target["origin"] = BOOTSTRAP_ORIGIN
                target["hold_reason"] = ""
                target["updated_at"] = now
                counts["skills_verified"] += 1
                changed_skill_state = True
            else:
                target["status"] = "STALE"
                target["assembly_mode"] = "legacy_whole"
                target["assembly_version"] = 0
                target["en_text"] = ""
                target.pop("clause_en", None)
                target.pop("reassembly_pending", None)
                target.pop("reassembly_error", None)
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


_SKILL_ENUM_LEAK_RE = re.compile(
    r"(?:(?:AoE\s+)?(?:radius|range)(?:\s+of)?\s*:?|(?:target[_\s]+)?area\s*:?|AoE\s*:?)\s*[123]\b"
    r"(?!\.\d)(?!\s*(?:enemies|enemy|allies|ally|targets?|hits?|times?|stacks?|s\b|sec|secs|second|seconds|%|％))"
    r"|\(\s*(?:AoE\s+[123]|[123]\s*(?:range|radius))\s*\)",
    re.IGNORECASE,
)
_SKILL_EN_SEC_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)\b", re.IGNORECASE)
_SKILL_NON_DUR_SEC_PREFIX_RE = re.compile(
    r"(?:\bevery|\bper|\bafter|\bdelay(?:ed)?(?:\s+(?:of|by))?|\bcooldown(?:\s+of)?)\s+$",
    re.IGNORECASE,
)
_SKILL_CAST_LINE_RE = re.compile(r"^Cast time:\s*[0-9.]+s\.?", re.IGNORECASE | re.MULTILINE)
_SKILL_VAGUE_TIME_RE = re.compile(
    r"\bfor\s+a\s+(?:set\s+|short\s+|certain\s+)?(?:time|duration|period)\b",
    re.IGNORECASE,
)
_SKILL_VAGUE_RANGE_RE = re.compile(
    r"\b(?:(?:with)?in\s+(?:(?:a|an|the)\s+)?(?:(?:certain|set|short|wide|front|local)\s+)?(?:range|area)|nearby)\b",
    re.IGNORECASE,
)


def audit_skill_state(state: dict[str, Any]) -> dict[str, Any]:
    """Read-only audit of active VERIFIED skill groups for historical corruption.

    Classifies every active VERIFIED group into:
    - CONFIRMED_BAD: enum leak (radius of / AoE range: / area / (AoE [123]) / (1-3 range|radius)) or
      visible-action duration divided by 10 (excluding cast time, interval/delay wording, and
      cross-action exact durations).
    - SUSPECTED: vague timing/range phrasing when agreed DB metrics are absent from EN,
      or ambiguous dual-duration overlap (reported only; never auto-reset).
    - UNVERIFIABLE: no visible duration/radius/range in DB and no enum leak.
    - CLEAN: verifiable DB metrics present and no findings.
    """
    groups = state.get("groups") or {}
    confirmed_bad: list[dict[str, Any]] = []
    suspected: list[dict[str, Any]] = []
    unverifiable: list[str] = []
    clean: list[str] = []
    div10_count = 0
    enum_count = 0

    for gid in sorted(groups):
        g = groups[gid]
        if g.get("removed") or g.get("status") != "VERIFIED":
            continue
        en = str(g.get("en_text") or "")
        en_no_cast = _SKILL_CAST_LINE_RE.sub("", en)
        en_secs = [
            float(m.group(1))
            for m in _SKILL_EN_SEC_RE.finditer(en_no_cast)
            if not _SKILL_NON_DUR_SEC_PREFIX_RE.search(en_no_cast[: m.start()])
        ]
        acts = g.get("actions") or []

        all_durs = [
            float(a["duration"])
            for a in acts
            if isinstance(a.get("duration"), (int, float)) and a["duration"] > 0
        ]
        vis_durs = [
            float(a["duration"])
            for a in acts
            if not a.get("hidden") and isinstance(a.get("duration"), (int, float)) and a["duration"] > 0
        ]
        vis_spatial = [
            format_skill_number(v)
            for a in acts
            if not a.get("hidden")
            for v in (a.get("radius"), a.get("range"))
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        ]

        reasons: list[str] = []
        enum_matches = [m.group(0) for m in _SKILL_ENUM_LEAK_RE.finditer(en)]
        if enum_matches:
            reasons.append(f"enum_leak:{','.join(sorted(set(enum_matches)))}")
            enum_count += 1

        div10_hits: list[float] = []
        ambiguous_div10 = False
        for d in sorted(set(vis_durs)):
            tenth = round(d / 10.0, 4)
            has_true = any(abs(s - d) < 1e-3 for s in en_secs)
            has_tenth = any(abs(s - tenth) < 1e-3 for s in en_secs)
            if has_tenth and not has_true:
                if any(abs(other - tenth) < 1e-3 for other in all_durs):
                    # Only treat non-mark visible actions as ambiguous; mark/seal (type 35) 180s is omitted by design.
                    if any(
                        not a.get("hidden")
                        and a.get("type") != 35
                        and isinstance(a.get("duration"), (int, float))
                        and abs(float(a["duration"]) - d) < 1e-3
                        for a in acts
                    ):
                        ambiguous_div10 = True
                else:
                    div10_hits.append(d)
        if div10_hits:
            reasons.append(
                "div10_duration:"
                + ",".join(
                    f"{format_skill_number(d)}->{format_skill_number(round(d / 10.0, 4))}s"
                    for d in div10_hits
                )
            )
            div10_count += 1

        if reasons:
            confirmed_bad.append(
                {
                    "group_id": gid,
                    "reasons": reasons,
                    "en_preview": en[:160],
                }
            )
            continue

        has_metric = bool(vis_durs or vis_spatial)
        if not has_metric:
            unverifiable.append(gid)
            continue

        susp_reasons: list[str] = []
        if ambiguous_div10:
            susp_reasons.append("ambiguous_dual_duration")
        if vis_durs and _SKILL_VAGUE_TIME_RE.search(en):
            if any(not any(abs(s - d) < 1e-3 for s in en_secs) for d in set(vis_durs)):
                susp_reasons.append("vague_duration")
        if vis_spatial and _SKILL_VAGUE_RANGE_RE.search(en):
            en_plain_nums = en.replace(",", "")
            if any(
                not re.search(rf"(?<![\d.]){re.escape(val)}(?![\d.])", en_plain_nums)
                for val in set(vis_spatial)
            ):
                susp_reasons.append("vague_range")

        if susp_reasons:
            suspected.append(
                {
                    "group_id": gid,
                    "reasons": susp_reasons,
                    "en_preview": en[:160],
                }
            )
        else:
            clean.append(gid)

    return {
        "verified_scanned": len(confirmed_bad) + len(suspected) + len(unverifiable) + len(clean),
        "counts": {
            "CONFIRMED_BAD": len(confirmed_bad),
            "SUSPECTED": len(suspected),
            "UNVERIFIABLE": len(unverifiable),
            "CLEAN": len(clean),
            "confirmed_bad_div10": div10_count,
            "confirmed_bad_enum_leak": enum_count,
        },
        "confirmed_bad": confirmed_bad,
        "suspected": suspected,
    }


def reset_bad_skill_groups(state_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Back up state.json and idempotently reset ONLY CONFIRMED_BAD VERIFIED groups to STALE."""
    report = audit_skill_state(state)
    bad_ids = [item["group_id"] for item in report["confirmed_bad"]]
    if not bad_ids:
        return {
            **report,
            "reset_count": 0,
            "reset_group_ids": [],
            "backup_path": None,
        }

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = state_path.with_name(f"{state_path.name}.bak.{stamp}.json")
    if state_path.is_file():
        backup_path.write_bytes(state_path.read_bytes())
    else:
        write_json_atomic(backup_path, state)

    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    groups = state.get("groups") or {}
    for gid in bad_ids:
        g = groups[gid]
        prior = str(g.get("en_text") or "").strip()
        g["status"] = "STALE"
        g["assembly_mode"] = "legacy_whole"
        g["assembly_version"] = 0
        g.pop("clause_en", None)
        g.pop("reassembly_pending", None)
        g.pop("reassembly_error", None)
        if prior:
            g["prior_en"] = prior
        g["en_text"] = ""
        g["compiled_rules"] = []
        g["hold_reason"] = ""
        g["updated_at"] = now

    recompute_skill_summary(state)
    save_skill_state(state_path, state)
    return {
        **report,
        "reset_count": len(bad_ids),
        "reset_group_ids": bad_ids,
        "backup_path": str(backup_path),
        "summary": state.get("summary", {}),
    }
