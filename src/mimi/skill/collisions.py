"""Numeric skeleton intersection for whole-popup skill regexes."""
import re
from collections import defaultdict

# SKILL_NUMBER_CAPTURE plus braces around a source token.
NUM = r"[\d.,，+-]"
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


def _symbols(layout):
    for i, literal in enumerate(layout.literals):
        if i:
            yield None  # One or more decimal digits
        yield from literal


def overlap(left, right):
    """Intersect anchored literal/digit+ patterns by visiting reachable offset pairs.

    Each digit token can advance or loop after consuming one digit. Repeated
    captures are relaxed to independent runs, so an unproven backreference
    constraint can only cause a conservative collision.
    """
    a, b = tuple(_symbols(left)), tuple(_symbols(right))
    pending = [(0, 0)]
    seen = set()
    while pending:
        i, j = pending.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == len(a) or j == len(b):
            if i == len(a) and j == len(b):
                return True
            continue
        x, y = a[i], b[j]
        if x != y and not ((x is None and y.isdecimal()) or (y is None and x.isdecimal())):
            continue
        pending.append((i + 1, j + 1))
        if x is None:
            pending.append((i, j + 1))
        if y is None:
            pending.append((i + 1, j))
    return False
