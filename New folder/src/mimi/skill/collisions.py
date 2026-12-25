"""Numeric skeleton overlap probe generator for whole-popup skill regexes."""
import re
from collections import defaultdict

# SKILL_NUMBER_CAPTURE plus braces around a source token.
NUM = r"[0-9０-９.,，+-]"
TOKEN = r"\{[0-9]+\}"


def index(popups):
    owners = defaultdict(dict)
    buckets = defaultdict(set)
    for p in sorted(popups, key=lambda item: item["popup_id"]):
        for form in ("initial", "retry"):
            key = p[form + "_lookup_template"]
            if not key or (form == "retry" and p["retry_excluded"]):
                continue
            owners[key].setdefault(p["popup_id"], (p, []))[1].append(form)
            buckets[re.sub(NUM, "", re.sub(TOKEN, "", key))].add(key)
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
