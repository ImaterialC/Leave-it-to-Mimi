"""Numeric skeleton overlap probe generator for whole-popup skill regexes."""
import re
from collections import defaultdict
from typing import Any

# SKILL_NUMBER_CAPTURE plus braces around a source token.
NUM = r"[0-9０-９.,，+-]"
TOKEN = r"\{[0-9]+\}"


def index(popups: list[dict[str, Any]]) -> tuple[dict[str, dict[str, tuple[dict[str, Any], list[str]]]], dict[str, set[str]]]:
    """Index popups by initial and retry lookup templates."""
    owners: dict[str, dict[str, tuple[dict[str, Any], list[str]]]] = defaultdict(dict)
    buckets: dict[str, set[str]] = defaultdict(set)
    for p in popups:
        pid = str(p["popup_id"])
        init_key = p["initial_lookup_template"]
        owners[init_key][pid] = (p, ["initial"])
        buckets[init_key].add(pid)
        if not p.get("retry_excluded") and p.get("retry_lookup_template") and p["retry_lookup_template"] != init_key:
            retry_key = str(p["retry_lookup_template"])
            if pid in owners[retry_key]:
                owners[retry_key][pid][1].append("retry")
            else:
                owners[retry_key][pid] = (p, ["retry"])
            buckets[retry_key].add(pid)
    return owners, buckets


def probes(left, right):
    """Return None only for proven disjoint numeric runs. Misses remain holds."""
    runs = []
    for layout in (left, right):
        marked = "".join(t + ("\0" if n < len(layout.groups) else "")
                         for n, t in enumerate(layout.literals))
        runs.append(re.split(r"[^0-9０-９.,，+\-\x00]", marked))
    for a, b in zip(*runs, strict=True):
        if "\0" not in a + b and a != b:
            return None
    samples = set()
    for layout, own, other in ((left, *runs), (right, *reversed(runs))):
        values = ["17"] * len(layout.slots)
        samples.add(layout.sample(values))
        groups = iter(layout.groups)
        for a, b in zip(own, other, strict=True):
            for _ in range(a.count("\0")):
                group = next(groups)
                if a == "\0" and b and "\0" not in b:
                    values[group - 1] = b
        samples.add(layout.sample(values))
    return sorted(samples)
