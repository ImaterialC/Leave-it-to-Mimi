"""Pure, observational pattern mining. Coordinates are half-open decoded JP code points."""

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from itertools import combinations

from mimi.config import load_lexicon
from mimi.extract.text_utils import NGUI_TAG_RE, PLACEHOLDER_RE
from mimi.workpack.deterministic_rules import match_literal

_SHIELD = re.compile(
    NGUI_TAG_RE.pattern + "|" + PLACEHOLDER_RE.pattern + "|"
    r"\\(?:u[0-9a-fA-F]{4}|.)|</?[A-Za-z][^<>\n]*>|\[(?:-|/?[a-zA-Z]+|[0-9a-fA-F]{6,8})\]"
    r"|\$\{[^{}\n]+\}|\{[^{}\n]+\}|%(?:\d+\$)?[-.0-9]*[dsif]|%%"
)
_NUMBER = re.compile(r"[0-9]+(?:[.,][0-9]+)*")
_BOUNDARY = re.compile(r"(?m)^【[^】\n]+】|^・")
_QUOTED = re.compile(r"[「『](.+?)[」』]")
_TYPES = {
    "character": "UNIT", "nickname": "UNIT", "unit": "UNIT", "boss": "BOSS",
    "guild": "GUILD", "item": "ITEM", "equipment": "EQUIP", "location": "AREA",
    "role": "ROLE", "stat": "STAT", "element": "ELEM",
}
_ATOMS = {
    "ROLE": ("アタッカー", "タンク", "サポーター", "ヒーラー"),
    "STAT": ("物理攻撃力", "魔法攻撃力", "物理防御力", "魔法防御力", "最大HP"),
    "ELEM": ("火属性", "水属性", "風属性", "光属性", "闇属性"),
}


def _view(text):
    """Map each normalized character to its original extent, including space runs."""
    chars, offsets = [], []
    for i, ch in enumerate(text):
        if ch in " \t　":
            if chars and chars[-1] == " ":
                offsets[-1] = (offsets[-1][0], i + 1)
                continue
            ch = " "
        if "\uff01" <= ch <= "\uff5e":
            ch = unicodedata.normalize("NFKC", ch)
        chars.append(ch)
        offsets.append((i, i + 1))
    return "".join(chars), offsets


def _base_type(field):
    table, _, col = field.partition(".")
    if col not in {"name", "unit_name", "item_name", "equipment_name", "area_name", "guild_name"}:
        return None
    for prefix, kind in (("enemy", "BOSS"), ("unit_enemy", "BOSS"), ("unit", "UNIT"),
                         ("equipment", "EQUIP"), ("item", "ITEM"), ("quest_area", "AREA"),
                         ("guild", "GUILD")):
        if table.startswith(prefix):
            return kind
    return None


def _dictionary(entries, sources, preserved, lexicon):
    terms = defaultdict(set)
    for entry in entries:
        if entry.get("status", "active") != "active":
            continue
        kind = _TYPES.get(entry.get("subtype")) or _TYPES.get(entry.get("category"), "TERM")
        for jp in (entry.get("jp"), *(entry.get("aliases_jp") or ())):
            if jp and jp.strip():
                terms[_view(jp.strip())[0]].add((kind, entry["en"]))
    for row in sources.values():
        kind = _base_type(row.field)
        if kind and row.verified and row.jp.strip() and row.field not in preserved:
            terms[_view(row.jp.strip())[0]].add((kind, row.verified))
    for kind, atoms in _ATOMS.items():
        for atom in atoms:
            atom = _view(atom)[0]
            if atom not in terms:
                terms[atom].add((kind, ""))
    for _, kind, jp in lexicon.forms:
        if kind != "heading" and jp not in terms:
            terms[jp].add(("ROLE" if kind == "role" else "STAT", ""))
    trie = {}
    for term, options in terms.items():
        node = trie
        for c in term:
            node = node.setdefault(c, {})
        node[""] = next(iter(options))[0] if len(options) == 1 else "collision"
    return trie, {k: sorted(v) for k, v in terms.items() if len(v) > 1}


def _tokens(text, trie):
    view, offsets = _view(text)
    blocked = {m.start(): m.end() for m in _SHIELD.finditer(view)}
    i = 0
    while i < len(view):
        if i in blocked:
            end, kind = blocked[i], "shield"
        else:
            node, j, end, kind = trie, i, i, None
            while j < len(view) and j not in blocked and view[j] in node:
                node = node[view[j]]
                j += 1
                if "" in node:
                    end, kind = j, node[""]
            if not kind:
                number = _NUMBER.match(view, i)
                if not number:
                    i += 1
                    continue
                end, kind = number.end(), "N"
        yield offsets[i][0], offsets[end - 1][1], kind, view[i:end]
        i = end


def _spans(text):
    yield "whole", 0, len(text)
    for m in re.finditer(r"[^\n]+", text):
        if m.span() != (0, len(text)):
            yield "line", *m.span()
    markers = list(_BOUNDARY.finditer(text))
    for i, m in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        if m[0] == "・":
            yield "bullet", m.end(), end
        else:
            yield "heading", m.start(), m.end()
            yield "section_intro", m.end(), end
    for m in re.finditer(r"[^。！？\n]+[。！？]?", text):
        if m.span() != (0, len(text)):
            yield "sentence", *m.span()
        cut = max(m[0].rfind(mark) for mark in "、，：")
        if cut >= 0:
            yield "suffix", m.start() + cut + 1, m.end()
        for suffix in ("のメモリーピース", "のシャドウ", "の設計図", "の欠片", "が追加される", "をアップ", "を獲得"):
            body = m[0].rstrip("。！？")
            if body.endswith(suffix) and len(body) > len(suffix):
                yield "suffix", m.start() + len(body) - len(suffix), m.end()


def _mask(text, start, end, tokens):
    cursor, parts, slots, issues = start, [], {}, set()
    for lo, hi, kind, surface in tokens:
        if lo >= end:
            break
        if hi <= start:
            continue
        if lo < start or hi > end:
            return None
        parts.append(_view(text[cursor:lo])[0])
        if kind in {"collision", "shield"}:
            parts.append(text[lo:hi])
            if kind == "collision":
                issues.add("collision")
        else:
            if kind == "TERM":
                issues.add("generic term")
            ids = slots.setdefault(kind, {})
            parts.append("{" + kind + ":" + str(ids.setdefault(surface, len(ids) + 1)) + "}")
        cursor = hi
    parts.append(_view(text[cursor:end])[0])
    return "".join(parts), issues


def _class(kind, shape):
    if kind in {"bullet", "heading", "section_intro"} or "【" in shape and "\n" in shape:
        return 5
    if "シャドウ" in shape and "追加" in shape:
        return 4
    if re.search(r"\{(?:ROLE|STAT|ELEM):", shape):
        return 3
    if re.search(r"\{(?:UNIT|BOSS|GUILD|ITEM|EQUIP|AREA):", shape):
        return 2
    return 1 if "{N:" in shape else None


def _coverage(intervals):
    """Sweep unique active families. A containing match owns its children within a family."""
    totals, pairs = Counter(), Counter()
    for spans in intervals.values():
        events = sorted((pos, delta, fid) for a, b, fid in spans for pos, delta in ((a, 1), (b, -1)))
        active, last = Counter(), 0
        for pos, delta, fid in events:
            if pos > last:
                for owner in active:
                    totals[owner] += pos - last
                for pair in combinations(sorted(active), 2):
                    pairs[pair] += pos - last
            active[fid] += delta
            if not active[fid]:
                del active[fid]
            last = pos
    return totals, pairs


def scan(sources, reps, entries, preserved, excluded=frozenset()):
    lexicon = load_lexicon().scoped(entries)
    headings = Counter()
    trie, collisions = _dictionary(entries, sources, preserved, lexicon)
    by_text = defaultdict(list)
    for eid in sorted(sources):
        by_text[sources[eid].jp].append(eid)
    groups = defaultdict(list)
    dependencies = {}
    unknown, weak = Counter(), Counter()
    for text, owners in by_text.items():
        tokens = list(_tokens(text, trie))
        known = {surface for _, _, kind, surface in tokens if kind not in {"collision", "shield", "N"}}
        for eid in owners:
            field = sources[eid].field
            if field not in preserved and not sources[eid].raw_only and "【" in text:
                for heading in re.finditer(r"(?m)^【([^】\n]+)】", text):
                    label = lexicon.lookup(field, "heading", heading[1])
                    if label:
                        headings[field, label] += 1
            rule = match_literal(field, text.strip(), lexicon=lexicon)
            if rule:
                missing = [v for v in (rule.base, *rule.units) if v and _view(v)[0] not in known]
                dependencies[eid] = {"grammar": rule.family, "missing": missing}
        for m in _QUOTED.finditer(text):
            if not any(a == m.start(1) and b == m.end(1) for a, b, _, _ in tokens):
                unknown[m[1]] += len(owners)
        for kind, a, b in _spans(text):
            while a < b and text[a].isspace():
                a += 1
            while a < b and text[b - 1].isspace():
                b -= 1
            if a == b:
                continue
            masked = _mask(text, a, b, tokens)
            if masked is None:
                continue
            shape, issues = masked
            if kind == "suffix":
                weak[text[a:b]] += len(owners)
                issues.add("suffix heuristic")
            groups[kind, shape].append((owners, a, b, tuple(sorted(issues))))
    families, intervals, retained = [], defaultdict(list), set(reps)
    retained.update(dependencies)
    for linked in reps.values():
        retained.update(linked)
    for (kind, shape), matches in groups.items():
        if len(matches) == 1 and len(matches[0][0]) == 1 and matches[0][0][0] not in reps:
            continue
        fid = hashlib.sha256((kind + "\0" + shape).encode()).hexdigest()[:24]
        affected, fields, variants, keys = set(), set(), set(), set()
        hits, misses, reasons = [], [], Counter()
        proposal = _class(kind, shape)
        singleton = len(matches) == 1 and len(matches[0][0]) == 1
        for owners, a, b, issues in matches:
            for eid in owners:
                row = sources[eid]
                fields.add(row.field)
                keys.add(row.collapsed or eid)
                variants.add(row.jp[a:b])
                retained.add(eid)
                flags = list(issues)
                if singleton and proposal is None and eid not in dependencies:
                    flags.append("singleton without grammar")
                if row.raw_only or row.field in preserved:
                    flags.append("raw-only or preserved")
                if kind == "whole" and eid in dependencies and dependencies[eid]["missing"]:
                    flags.append("unverified base")
                if flags:
                    misses.append([eid, a, b, flags])
                    reasons.update(flags)
                else:
                    hits.append([eid, a, b])
                    if eid in reps and eid not in excluded:
                        affected.add(eid)
                        intervals[eid].append((a, b, fid))
        families.append({
            "id": fid, "family": kind, "shape": shape, "proposed_class": proposal,
            "fields": sorted(fields), "support": len(hits), "distinct_keys": len(keys),
            "variants": len(variants), "positives": hits, "near_misses": misses,
            "reasons": dict(reasons), "representatives": len(affected),
        })
    totals, overlaps = _coverage(intervals)
    for f in families:
        f["residual_chars"] = totals[f["id"]]
    families.sort(key=lambda f: (-f["residual_chars"], -f["representatives"], f["id"]))
    return {
        "source_rows": len(sources), "distinct_texts": len(by_text), "linked_owners": reps,
        "coordinates": "[entry_id,start,end) in decoded jp, Unicode code points; raw is before decoding",
        "sources": {
            eid: {"field": s.field, "record_key": s.key, "raw": s.raw, "jp": s.jp,
                  "key": s.collapsed, "raw_only": s.raw_only}
            for eid in sorted(retained) for s in [sources[eid]]
        },
        "observed_headings": [{"field": f, "heading": h, "count": n}
                              for (f, h), n in sorted(headings.items())],
        "existing_grammars": dependencies,
        "pending_grammar_hits": len(reps.keys() & dependencies.keys()),
        "families": families, "collisions": collisions, "unknown_quoted": dict(unknown),
        "weak_suffixes": dict(weak),
        "overlaps": [[a, b, count] for (a, b), count in sorted(overlaps.items())],
    }
