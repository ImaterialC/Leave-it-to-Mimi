"""Pack and assignment budgets for dispatch."""

import re
from dataclasses import dataclass

from mimi.config import AgentWaveConfig, HybridConfig, SplitConfig

_UNIT_ID_FROM_WP_RE = re.compile(r"_u?(\d{6})_p\d+_")


@dataclass(frozen=True, slots=True)
class Capacity:
    split: SplitConfig
    entries: int
    jp_chars: int
    packs: int


PRESETS = {
    "precision": Capacity(SplitConfig(25, 2500, 60), 50, 4500, 4),
    "standard": Capacity(SplitConfig(50, 4500, 60), 100, 9000, 5),
    "bulk-zip": Capacity(SplitConfig(80, 6000, 60), 320, 24000, 12),
}


def required_ceiling(packs):
    if not packs:
        return 0, 0
    return (
        max(len(pack["entry_ids"]) for pack in packs),
        max(pack["jp_chars"] for pack in packs),
    )


def agent_capacity(base, packs, *, entries=None, jp_chars=None, packs_limit=None):
    """Build capacity for agent mode: single job folder unless explicitly split."""
    total_entries = sum(len(pack["entry_ids"]) for pack in packs)
    total_chars = sum(pack["jp_chars"] for pack in packs)
    return Capacity(
        split=base.split,
        entries=entries or max(base.entries, total_entries, 1),
        jp_chars=jp_chars or max(base.jp_chars, total_chars, 1),
        packs=packs_limit or max(base.packs, len(packs), 1),
    )


def _pack_cohort_key(pack):
    uid = pack.get("unit_id")
    if uid is not None:
        return int(uid)
    m = _UNIT_ID_FROM_WP_RE.search(str(pack.get("workpack_id") or ""))
    return int(m.group(1)) if m else None


def _pack_stats(pack):
    is_skill = str(pack.get("pack_type") or "ordinary") == "skill_effects"
    n = len(pack["entry_ids"])
    return (0 if is_skill else n), (n if is_skill else 0), int(pack.get("jp_chars") or 0), int(pack.get("bytes") or 0)


def partition_bounded_workers(
    packs,
    *,
    max_workers=None,
    soft_ordinary_entries=2000,
    hard_ordinary_entries=2400,
    max_skill_groups=300,
    skill_only_max_groups=None,
    max_jp_chars=None,
    max_packet_bytes=None,
    max_packs=None,
):
    """Partition packs into bounded character-cohort-cohesive groups up to max_workers."""
    if not packs:
        return []
    sk_only_cap = max_skill_groups if skill_only_max_groups is None else skill_only_max_groups

    # Keep contiguous packs sharing the same unit_id together when possible.
    cohorts = []
    for pack in packs:
        key = _pack_cohort_key(pack)
        ord_n, sk_n, chars, nbytes = _pack_stats(pack)
        if key is not None and cohorts and cohorts[-1][0] == key:
            p_key, p_packs, p_ord, p_sk, p_c, p_b = cohorts[-1]
            cohorts[-1] = (p_key, [*p_packs, pack], p_ord + ord_n, p_sk + sk_n, p_c + chars, p_b + nbytes)
        else:
            cohorts.append((key, [pack], ord_n, sk_n, chars, nbytes))

    # Split any single oversized cohort along pack boundaries so every pack stays assignable.
    atomic_chunks = []
    for _key, c_packs, c_ord, c_sk, c_c, c_b in cohorts:
        eff_sk_cap = sk_only_cap if c_ord == 0 else max_skill_groups
        exceeds = (
            c_ord > hard_ordinary_entries
            or c_sk > eff_sk_cap
            or (max_jp_chars is not None and c_c > max_jp_chars)
            or (max_packet_bytes is not None and c_b > max_packet_bytes)
            or (max_packs is not None and len(c_packs) > max_packs)
        )
        if not exceeds or len(c_packs) == 1:
            atomic_chunks.append((c_packs, c_ord, c_sk, c_c, c_b))
            continue
        sub_packs, s_ord, s_sk, s_c, s_b = [], 0, 0, 0, 0
        for p in c_packs:
            po, ps, pc, pb = _pack_stats(p)
            sub_eff_sk = sk_only_cap if (s_ord + po) == 0 else max_skill_groups
            if sub_packs and (
                s_ord + po > hard_ordinary_entries
                or s_sk + ps > sub_eff_sk
                or (max_jp_chars is not None and s_c + pc > max_jp_chars)
                or (max_packet_bytes is not None and s_b + pb > max_packet_bytes)
                or (max_packs is not None and len(sub_packs) + 1 > max_packs)
            ):
                atomic_chunks.append((sub_packs, s_ord, s_sk, s_c, s_b))
                sub_packs, s_ord, s_sk, s_c, s_b = [], 0, 0, 0, 0
            sub_packs.append(p)
            s_ord += po
            s_sk += ps
            s_c += pc
            s_b += pb
        if sub_packs:
            atomic_chunks.append((sub_packs, s_ord, s_sk, s_c, s_b))

    groups = []
    cur_packs, cur_ord, cur_sk, cur_c, cur_b = [], 0, 0, 0, 0
    for c_packs, c_ord, c_sk, c_c, c_b in atomic_chunks:
        eff_sk_cap = sk_only_cap if (cur_ord + c_ord) == 0 else max_skill_groups
        soft_reached = cur_ord >= soft_ordinary_entries and c_ord > 0
        would_exceed = (
            cur_ord + c_ord > hard_ordinary_entries
            or cur_sk + c_sk > eff_sk_cap
            or (max_jp_chars is not None and cur_c + c_c > max_jp_chars)
            or (max_packet_bytes is not None and cur_b + c_b > max_packet_bytes)
            or (max_packs is not None and len(cur_packs) + len(c_packs) > max_packs)
        )
        if cur_packs and (soft_reached or would_exceed):
            groups.append(cur_packs)
            if max_workers is not None and len(groups) >= max_workers:
                return groups
            cur_packs, cur_ord, cur_sk, cur_c, cur_b = [], 0, 0, 0, 0
        cur_packs.extend(c_packs)
        cur_ord += c_ord
        cur_sk += c_sk
        cur_c += c_c
        cur_b += c_b
    if cur_packs and (max_workers is None or len(groups) < max_workers):
        groups.append(cur_packs)
    return groups


def partition_even_workers(packs, worker_count: int):
    """Distribute 100% of packs across up to worker_count contiguous cohort-cohesive workers."""
    if not packs:
        return []
    n = max(1, int(worker_count))
    if n == 1 or len(packs) == 1:
        return [list(packs)]

    cohorts = []
    for pack in packs:
        key = _pack_cohort_key(pack)
        weight = max(1, len(pack["entry_ids"]))
        if key is not None and cohorts and cohorts[-1][0] == key:
            p_key, p_packs, p_w = cohorts[-1]
            cohorts[-1] = (p_key, [*p_packs, pack], p_w + weight)
        else:
            cohorts.append((key, [pack], weight))

    # Fall back to pack-level units if fewer cohorts than requested workers.
    units = (
        [(c_packs, c_w) for _k, c_packs, c_w in cohorts]
        if len(cohorts) >= n
        else [([p], max(1, len(p["entry_ids"]))) for p in packs]
    )
    target_workers = min(n, len(units))
    remaining_weight = sum(w for _, w in units)
    groups = []
    cur_packs = []
    cur_weight = 0
    for idx, (u_packs, u_w) in enumerate(units):
        workers_left = target_workers - len(groups)
        units_left = len(units) - idx
        if workers_left <= 1:
            cur_packs.extend(u_packs)
            cur_weight += u_w
            continue
        ideal = remaining_weight / workers_left
        if cur_packs and (cur_weight >= ideal or units_left == workers_left):
            groups.append(cur_packs)
            remaining_weight -= cur_weight
            cur_packs = []
            cur_weight = 0
        cur_packs.extend(u_packs)
        cur_weight += u_w
    if cur_packs:
        groups.append(cur_packs)
    return groups


def partition_nested_hybrid(
    packs,
    *,
    agent_cfg: AgentWaveConfig,
    hybrid_cfg: HybridConfig,
    max_batches: int | None = None,
    max_packs_per_batch: int | None = None,
):
    """Partition packs into parent Agent batches (b01..bM), each subdivided into Web segments (w01..wN).

    max_batches=None partitions 100% of packs with no wave cap.
    Guarantees flatten(bK['segments']) == bK['packs'] and globally unique w01..wN segment IDs.
    """
    if not packs:
        return []
    parent_groups = partition_bounded_workers(
        packs,
        max_workers=max_batches,
        soft_ordinary_entries=agent_cfg.soft_ordinary_entries,
        hard_ordinary_entries=agent_cfg.hard_ordinary_entries,
        max_skill_groups=agent_cfg.max_skill_groups,
        skill_only_max_groups=agent_cfg.skill_only_max_groups,
        max_jp_chars=agent_cfg.max_jp_chars,
        max_packet_bytes=agent_cfg.max_packet_bytes,
        max_packs=max_packs_per_batch,
    )
    ws = hybrid_cfg.web_segment
    nested = []
    next_seg_num = 1
    for b_idx, b_packs in enumerate(parent_groups, start=1):
        batch_id = f"b{b_idx:02}"
        seg_groups = partition_bounded_workers(
            b_packs,
            max_workers=None,
            soft_ordinary_entries=ws.soft_ordinary_entries,
            hard_ordinary_entries=ws.hard_ordinary_entries,
            max_skill_groups=ws.max_skill_groups,
            skill_only_max_groups=ws.max_skill_groups,
            max_jp_chars=ws.max_jp_chars,
            max_packet_bytes=ws.max_packet_bytes,
            max_packs=ws.max_packs,
        )
        segments = []
        for s_idx, s_packs in enumerate(seg_groups, start=1):
            wid = f"w{next_seg_num:02}"
            next_seg_num += 1
            segments.append(
                {
                    "worker_id": wid,
                    "batch_id": batch_id,
                    "segment_index": s_idx,
                    "segment_total": len(seg_groups),
                    "packs": s_packs,
                }
            )
        nested.append({"batch_id": batch_id, "packs": b_packs, "segments": segments})
    return nested


def assign(packs, capacity):
    groups = []
    current = []
    entries = chars = 0
    for pack in packs:
        n, c = len(pack["entry_ids"]), pack["jp_chars"]
        if n > capacity.entries or c > capacity.jp_chars:
            raise ValueError(
                f"{pack['workpack_id']} requires a ceiling of at least {n} entries "
                f"and {c} JP characters. Increase capacity or prepare a smaller split."
            )
        if current and (
            entries + n > capacity.entries or chars + c > capacity.jp_chars
            or len(current) == capacity.packs
        ):
            groups.append(current)
            current = []
            entries = chars = 0
        current.append(pack)
        entries += n
        chars += c
    if current:
        groups.append(current)
    return groups
