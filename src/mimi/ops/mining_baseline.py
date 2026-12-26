"""One successful agent-lane pass. No generation, job, result cache or worker files."""

import hashlib
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from mimi.extract.readonly import sha256_file
from mimi.skill.state import load_skill_state, skill_state_path
from mimi.skill.workflow import AGENT_SKILL_PACK_SIZE, build_skill_workpacks
from mimi.workpack.binding import format_workpack_id
from mimi.workpack.splitter import plan_workpacks

from . import manifest, protocol
from .auto_flow import AUTO_ORDINARY_STATUSES
from .capacity import PRESETS, partition_even_workers
from .rescue import build_pending_repetitive_census


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def count_windows(specs, packets, workers):
    expected = [(s["workpack_id"], eid) for s in specs for eid in s["entry_ids"]]
    if len(set(expected)) != len(expected) or len(specs) != len(packets):
        raise ValueError("Duplicate projected pack or slot")
    windows = []
    seen = set()
    partitions = []
    for worker, group in enumerate(partition_even_workers(specs, workers), 1):
        partitions.append([s["workpack_id"] for s in group])
        saved = set()
        size = sum(len(s["entry_ids"]) for s in group)
        while True:
            window = protocol._build_turn_window(
                None, {"packs": group}, saved,
                {"saved": len(saved), "held": 0, "remaining": size - len(saved)},
                packet_reader=lambda root, spec: packets[spec["workpack_id"]],
            )
            if window is None:
                break
            slots = [(s["workpack_id"], eid) for s, _, _, eid in window["slots"]]
            if not slots or len(set(slots)) != len(slots) or seen.intersection(slots):
                raise ValueError("Window failed to advance distinct slots")
            seen.update(slots)
            saved.update(slots)
            windows.append({
                "worker": worker, "type": window["pack_type"], "slots": slots,
                "wire_bytes": window["wire_bytes"],
                "oversized_single": len(slots) == 1 and window["wire_bytes"] > protocol.WINDOW_MAX_WIRE_BYTES,
            })
    if seen != set(expected):
        raise ValueError("Window coverage differs from projected membership")
    return {
        "available": True, "partitions": partitions, "distinct_slots": len(seen),
        "packet_sha256": digest(packets), "windows": windows,
        "windows_by_type": dict(Counter(w["type"] for w in windows)),
        "wire_bytes": sum(w["wire_bytes"] for w in windows),
        "oversized_singles": sum(w["oversized_single"] for w in windows),
    }


def _skill(cfg, glossary, master_sha, workers):
    path = skill_state_path(cfg)
    state_hash = sha256_file(path) if path.is_file() else None
    try:
        state = load_skill_state(path)
    except UnicodeDecodeError:
        state = None
    if not state or state.get("last_synced_db_sha256") != master_sha:
        return {"available": False, "reason": "missing, invalid or stale skill state", "sha256": state_hash}
    try:
        specs, raw = build_skill_workpacks(state, glossary=glossary, pack_size=AGENT_SKILL_PACK_SIZE)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return {"available": False, "reason": f"invalid skill input: {exc}", "sha256": state_hash}
    if sha256_file(path) != state_hash:
        raise ValueError("Skill state changed during projection")
    packets = {pid: protocol.decode(data) for pid, data in raw.items()}
    return dict(count_windows(specs, packets, workers), sha256=state_hash)


def baseline(cfg, store, glossary, master_sha, workers, limit):
    preset = PRESETS[cfg.ops.agent_preset]
    plan = plan_workpacks(
        store=store, glossary=glossary, split_config=preset.split, newline_strip=cfg.newline_strip,
        statuses=AUTO_ORDINARY_STATUSES, pattern_rules_path=cfg.pattern_rules_path,
        include_skill_action_literals=cfg.include_skill_action_literals,
        exclude_mimi_done=True, dispatch_limit=0, limit=limit, unit_first=True,
    )
    confirmed = manifest._load_confirmed_mentions(cfg)
    swap = manifest.AutoSwapIndex.from_entries(glossary.rule_view_data.get("entries", ()))
    strip = cfg.newline_strip.rhs_fields if cfg.newline_strip.enabled else ()
    specs, packets, reps = [], {}, {}
    for b in plan.batches:
        binding = digest(b)
        pid = format_workpack_id(
            b["category"], b["grp_label"], b["unit_id"], batch_index=b["batch_index"],
            generation_id="g0000", binding_sha256=binding,
        )
        entries = b["packed_entries"]
        linked = {e["entry_id"]: e["_linked_entries"] for e in entries}
        if len(linked) != len(entries) or reps.keys() & linked.keys():
            raise ValueError("Repeated representative in split plan")
        reps.update({eid: [r["entry_id"] for r in links] for eid, links in linked.items()})
        pack = dict(b, workpack_id=pid, binding_sha256=binding, entries=entries)
        packet = manifest.project_packet(
            pack, linked, batch=manifest.packet_assignment(pack, glossary, confirmed),
            resolved_units=glossary.resolved_units, rhs_newline_strip_fields=strip, swap_index=swap,
        )
        packets[pid] = protocol.decode(protocol.encode(packet))
        specs.append(dict(workpack_id=pid, entry_ids=list(linked), unit_id=b["unit_id"], category=b["category"]))
    policy = {
        "lane": "agent", "order": "unit-first, no priorities, contiguous cohorts per type",
        "workers_per_type": workers, "ordinary_limit": limit, "dispatch_limit": 0,
        "exclude_mimi_done": True, "statuses": plan.statuses, "preset": cfg.ops.agent_preset,
        "include_skill_action_literals": cfg.include_skill_action_literals,
        "split": asdict(preset.split), "skill_pack_size": AGENT_SKILL_PACK_SIZE,
        "rhs_strip": sorted(strip), "confirmed_mentions_sha256": digest(confirmed),
        "headers": [protocol.BATCH_RULE, protocol.SKILL_BATCH_RULE],
        "serializer_sha256": sha256_file(Path(protocol.__file__)),
        "caps": {k: v for k, v in vars(protocol).items() if k.startswith("WINDOW_")},
    }
    report = {
        "policy": policy, "ordinary": count_windows(specs, packets, workers),
        "skill": _skill(cfg, glossary, master_sha, workers),
        "ordinary_jp_chars": sum(len(e["jp"]) for b in plan.batches for e in b["packed_entries"]),
        "deferred": plan.deferred, "warnings": plan.warnings,
        "skipped": {"skill_regex": plan.skipped_skill_action_regex,
                    "reserved": plan.skipped_reserved_name_entries, "protected": plan.skipped_protected_entries},
        "pre_deferral_census": build_pending_repetitive_census(
            store, include_skill_action_literals=cfg.include_skill_action_literals,
        ),
    }
    return plan.snapshot, reps, report
