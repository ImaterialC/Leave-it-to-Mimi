"""Costed, in-memory boss requests. No ordinary workpack or fragment ownership."""

from collections import Counter, defaultdict
from dataclasses import asdict

from mimi.xuat.boss_desc import boss_lengths
from mimi.xuat.ownership import ENEMIES_REL_PATH

from .binding import canonical_json_bytes
from .boss import Parent, assemble, independent, validate_answer


def frame_bytes(request, reply) -> int:
    """Two compact JSONL records, excluding unknown translated text."""
    return len(canonical_json_bytes(request)) + len(canonical_json_bytes(reply)) + 2


def whole_cost(pid, jp):
    return frame_bytes([pid, jp], [pid, ""])


def _bundle(parent, shared):
    context, slots, refs = [], {}, {}
    for i, span in enumerate(parent.spans):
        sid = str(i)
        if span.fixed is not None:
            context.append({"en": span.fixed})
        elif independent(span) and span.key in shared:
            refs[sid] = shared[span.key]
            context.append({"ref": refs[sid]})
        else:
            context.append(span.raw)
            slots[sid] = ""
    request = [parent.pid, context]
    cost = frame_bytes(request, [parent.pid, slots]) if slots else 0
    return request, slots, refs, cost


def plan_graph(parents: list[Parent], *, max_bytes: int | None = None):
    """Remove unprofitable edges, then parents, until every remaining share pays."""
    active = {p.pid: p for p in parents}
    consumers = defaultdict(set)
    for p in parents:
        for span in p.spans:
            if independent(span):
                consumers[span.key].add(p.pid)
    keys = [key for key in sorted(consumers) if len(consumers[key]) >= 2]
    shared = {key: f"s{i}" for i, key in enumerate(keys)}
    children = {cid: [cid, "battle start", key[1]] for key, cid in shared.items()}
    costs = {cid: frame_bytes(req, [cid, ""]) for cid, req in children.items()}
    fallback = {}
    while True:
        groups = {k: consumers[k] & active.keys() for k in shared}
        for k, group in groups.items():
            cid = shared[k]
            if len(group) < 2 or (max_bytes and len(canonical_json_bytes(children[cid])) > max_bytes):
                del shared[k]
        bundles = {pid: _bundle(p, shared) for pid, p in active.items()}
        # Marginal savings include the change to each parent's answer shape.
        for key, cid in list(shared.items()):
            without = shared.copy()
            del without[key]
            gain = sum(_bundle(active[pid], without)[3] - bundles[pid][3] for pid in groups[key])
            if gain <= costs[cid]:
                del shared[key]
                break
        else:
            charges = Counter()
            for key, cid in shared.items():
                n = len(groups[key])
                for pid in groups[key]:
                    charges[pid] += (costs[cid] + n - 1) // n
            for pid, (req, slots, _, size) in bundles.items():
                if slots and max_bytes and len(canonical_json_bytes(req)) > max_bytes:
                    fallback[pid] = "oversize_residual"
                elif size + charges[pid] >= whole_cost(pid, active[pid].jp):
                    fallback[pid] = "no_net_savings"
            removed = active.keys() & fallback.keys()
            if not removed:
                break
            for pid in removed:
                del active[pid]

    requests = [b[0] for b in bundles.values() if b[1]] + [children[cid] for cid in shared.values()]
    refs = {pid: b[2] for pid, b in bundles.items()}
    slots = {pid: b[1] for pid, b in bundles.items() if b[1]}
    cost = sum(b[3] for b in bundles.values()) + sum(costs[cid] for cid in shared.values())
    return active, requests, slots, refs, cost, fallback


def replay(active, slots, refs, binding, envelopes):
    """Accept at most one repair per request. Freeze successes across reply files."""
    required = {**slots}
    for links in refs.values():
        required.update({cid: "" for cid in links.values()})
    examples = {cid: active[pid].spans[int(i)] for pid, links in refs.items() for i, cid in links.items()}
    accepted, failures, attempts = {}, {}, Counter()
    for envelope in envelopes:
        if (not isinstance(envelope, dict) or set(envelope) != {"binding", "answers"}
                or envelope["binding"] != binding or not isinstance(envelope["answers"], dict)
                or envelope["answers"].keys() - required.keys()):
            raise ValueError("Unknown request or stale boss binding")
        for rid, value in envelope["answers"].items():
            attempts[rid] += 1
            if attempts[rid] > 2 or rid in accepted:
                raise ValueError("Duplicate accepted reply or retry exhausted")
            try:
                if rid in examples:
                    validate_answer(examples[rid], value)
                else:
                    if not isinstance(value, dict) or value.keys() != slots[rid].keys():
                        raise ValueError("span_ids")
                    for sid, text in value.items():
                        validate_answer(active[rid].spans[int(sid)], text)
            except ValueError as error:
                failures[rid] = str(error)
            else:
                failures.pop(rid, None)
                accepted[rid] = value
    return accepted, failures, sorted(required.keys() - accepted.keys())


def preview(active, slots, refs, accepted, by_id):
    literals, blocked = {}, {}
    for pid, parent in active.items():
        needed = set(refs[pid].values())
        if pid in slots:
            needed.add(pid)
        if missing := needed - accepted.keys():
            blocked[pid] = sorted(missing)
            continue
        answers = dict(accepted.get(pid, {}))
        answers.update({sid: accepted[cid] for sid, cid in refs[pid].items()})
        try:
            en, line = assemble(parent, answers, by_id)
        except ValueError as error:
            blocked[pid] = str(error)
            continue
        size = boss_lengths(parent.jp, en)
        literals[pid] = dict(line=line, **asdict(size), verify_lookup=size.source_over_limit)
    return dict(destination=ENEMIES_REL_PATH, literals=literals, blocked=blocked)
