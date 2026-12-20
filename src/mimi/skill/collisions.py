"""Resolve exact keys globally, then bound comparisons by numeric skeleton."""
import hashlib
import json
import re
from collections import defaultdict

from . import metadata, pilot_specs
from .compiler import shape

LIMIT = 256
# SKILL_NUMBER_CAPTURE plus braces around a source token.
NUM = r"[0-9０-９.,，+-]"
TOKEN = r"\{[0-9]+\}"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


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


def common(items):
    keys = set().union(*items)
    return {k: items[0][k] for k in keys if all(k in a and a[k] == items[0].get(k) for a in items)}


def resolve(members, sid, columns, report):
    choices = []
    meanings = set()
    failures = []
    for owner, (p, forms) in members.items():
        row = dict(owner=owner, forms=forms, content=p["content_sha256"],
                   cast=p["skill_cast_time"], width=p["skill_area_width"],
                   occurrences=p["occurrences"], captures=p["captures"], holds=p["hold_reasons"],
                   lookups=[p[f + "_lookup_sha256"] for f in ("initial", "retry")])
        report["owners"].append(row)
        try:
            clauses, values, row["annotations"] = metadata.review(p, sid, columns)
            for form in forms:
                layout = shape(p, form)
                fragments = tuple(o[f"normalized_{form}_fragment"] for o in p["occurrences"]
                                  if o["visibility"] == "VISIBLE")
                meanings.add((fragments, layout.groups, tuple(t for _, t in clauses)))
            row["clauses"] = clauses
            choices.append(values)
            row["predicate"] = "compatible"
        except (ValueError, KeyError, TypeError) as exc:
            row["predicate"] = str(exc)
            failures.append(owner)
        row["fingerprint"] = digest([metadata.REVISION, pilot_specs.REVISION, row])
    if failures or len(meanings) != 1:
        raise ValueError("MEANING_CONFLICT")
    if sid in metadata.SHARED:
        units = {p["unit_id"] for p, _ in members.values()}
        if len(members) != 22 or len(units) != 16:
            raise ValueError("STALE_MEMBERSHIP")
    agreed = common(choices)
    report["omissions"] = sorted(str(k) for k in set().union(*choices) - agreed.keys())
    report["agreed"] = {str(k): v for k, v in agreed.items()}
    return agreed


def shortlist(keys, buckets, limit=LIMIT):
    pairs, blocked = set(), set()
    for key in sorted(keys):
        bucket = buckets[re.sub(NUM, "", re.sub(TOKEN, "", key))]
        if len(bucket) - 1 > limit:
            blocked.add(key)
            continue
        for other in sorted(bucket - {key}):
            pair = tuple(sorted((key, other)))
            if len(pairs) >= limit and pair not in pairs:
                blocked.update(pair)
            else:
                pairs.add(pair)
    return sorted(pairs), blocked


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
