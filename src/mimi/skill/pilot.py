"""Private, reproducible pilot. No export or deployment path."""
import hashlib
import re
import subprocess
import sys
import time
import uuid

from mimi.xuat.codec import parse_xuat_line

from . import collisions, dotnet, metadata
from .compiler import Shape, render, serialize, shape
from .pilot_specs import CLAUSES, DATABASE, EXPECTED, FILES, REVISION, SAMPLES
from .provenance import write_json_atomic
from .reconstruct import (
    CONFIRMED_12_REFERENCES,
    _instantiate_popup_samples,
    _load_file_regex_rules,
    verify_reference_reconstructions,
)


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_snapshot(stamp):
    if stamp["derived_db_sha256"] != DATABASE or str(stamp["truth_version"]) != "10071810":
        raise ValueError("STALE_DB")


def add(cases, name, pattern, replacement, text, groups=None, expected=None):
    match = re.search(pattern, text)
    ok = match is None if groups is None else (
        match is not None and match.span() == (0, len(text)) and list(match.groups()) == groups
    )
    cases.append(dict(id=name, pattern=pattern, replacement=replacement, text=text,
                      groups=groups, expected=expected, python_ok=ok))


def passed(case, row):
    if not case["python_ok"]:
        return False
    if case["groups"] is None:
        return not row["success"]
    return (row["success"] and row["index"] == 0
            and row["length"] == len(case["text"].encode("utf-16le")) // 2
            and row["groups"] == case["groups"] and row["value"] == case["expected"])


def generated(cases, prefix, p, form, line):
    parsed = parse_xuat_line(line, 1)
    pattern, replacement = parsed.decoded_key, parsed.decoded_value
    sid = p["skill_id"]
    # Drive the oracle from visible occurrences, never from regex group indices.
    visible = [o for o in p["occurrences"] if o["visibility"] == "VISIBLE"]
    names = [f"s{o['slot_index']}_0" for o in visible if o["local_tokens"]]
    a, b = (list(values[:len(names)]) for values in SAMPLES)
    samples = [a, b] + [a[:i] + [b[i]] + a[i + 1:] for i in range(len(a))]
    for n, values in enumerate(samples):
        slots = dict(zip(names, values, strict=True))
        parts = []
        for o in visible:
            fragment = o[f"normalized_{form}_fragment"]
            if o["local_tokens"]:
                fragment = fragment.replace("{0}", slots[f"s{o['slot_index']}_0"])
            parts.append(fragment)
        text = "".join(parts)
        add(cases, f"{prefix}/{n}", pattern, replacement, text, values, EXPECTED[sid].format(**slots))
        if n == 0:
            misses = [text + suffix for suffix in ("\n", "\r\n", "X")] + ["".join(parts[:-1]), "neighbor"]
            if sid == 1137002:
                misses.append(text.replace("24", "25"))
            for i, miss in enumerate(misses):
                add(cases, f"{prefix}/miss{i}", pattern, replacement, miss)


def originals(inv, root, popups, cases, review):
    baseline = verify_reference_reconstructions(inv, root)
    review["reconstruction"] = baseline.to_manifest(inv)
    if not baseline.ok or baseline.passed_references != 12:
        raise ValueError("RECONSTRUCTION")
    for ref in CONFIRMED_12_REFERENCES:
        sid = ref.skill_id
        rule, = [r for r in _load_file_regex_rules(root / ref.rel_path)
                 if r["line_no"] == ref.expected_line_no and r["pattern"].startswith(ref.anchor_prefix)]
        for n, text in enumerate(_instantiate_popup_samples(popups[sid])[:2]):
            match = re.fullmatch(rule["pattern"], text)
            if not match:
                raise ValueError("REFERENCE_MISS")
            expected = re.sub(r"\$(\d+)", lambda m, match=match: match[int(m[1])], rule["replacement"])
            add(cases, f"reference/{sid}/{n}", rule["pattern"], rule["replacement"],
                text, list(match.groups()), expected)
        review["differences"][sid] = dict(
            original=rule["replacement"], candidate=EXPECTED[sid],
            original_pattern=rule["pattern"],
            cast_added=sid in (1419002, 1419003), timers_added=sid // 10 == 141900,
            policy="DB tokens stay variable, fixed literals stay fixed. Mimi wording and conditional spacing.",
            original_final_lf=bool(re.search(rule["pattern"], text + "\n")),
        )


def controls(cases):
    layout = Shape(("かな　", "0/", "\r\n", *["/"] * 8, "％"), (1, *range(1, 11)), tuple(range(1, 11)))
    values = list(map(str, range(1, 11)))
    pattern = layout.pattern()
    text = layout.sample(values)
    add(cases, "control/repeat", pattern, "$$1/9/10►", text, values, "$1/9/10►")
    for i, bad in enumerate(("1,23", "2", "1,,000")):
        add(cases, f"control/bad{i}", pattern, "", text.replace("/1\r", "/" + bad + "\r"))
    add(cases, "control/static", Shape(("fixed",), (), ()).pattern(), "ok", "fixed", [], "ok")
    for i, item in enumerate((Shape(("v24",), (), ()), Shape(("v", ""), (1,), (1,)))):
        add(cases, f"control/overlap{i}", item.pattern(), "hit", "v24", ["24"] if i else [], "hit")


def overlap(owners, buckets, lines, cases, review, holds):
    pairs, blocked = collisions.shortlist(lines, buckets)
    review["budget"] = dict(limit=collisions.LIMIT, pairs=len(pairs), blocked=sorted(blocked))
    for key in blocked.intersection(lines):
        holds[key] = "PAIR_LIMIT"
    for a, b in pairs:
        item = dict(keys=[a, b], owners=[sorted(owners[k]) for k in (a, b)])
        review["pairs"].append(item)
        try:
            shapes = []
            for key in (a, b):
                variants = {shape(p, f) for p, forms in owners[key].values() for f in forms}
                if len({(v.literals, v.groups) for v in variants}) != 1:
                    raise ValueError("ambiguous")
                shapes.append(next(iter(variants)))
            samples = collisions.probes(*shapes)
        except (ValueError, KeyError, TypeError):
            samples = []
        if samples is None:
            item["decision"] = "different fixed values"
            continue
        item["decision"] = "unresolved"
        item["probes"] = []
        for sample in samples:
            ids = []
            for layout in shapes:
                name = f"probe/{len(cases)}"
                ids.append(name)
                m = re.search(layout.pattern(), sample)
                add(cases, name, layout.pattern(), "hit", sample, list(m.groups()) if m else None,
                    "hit" if m else None)
            item["probes"].append(ids)
        for key in (a, b):
            if key in lines:
                holds[key] = "UNRESOLVED_OVERLAP"


def compile_groups(inv, columns, popups, review, cases, holds):
    owners, buckets = collisions.index(inv.popups)
    lines = {}
    for key, members in owners.items():
        selected = [(p, forms) for p, forms in members.values() if p["skill_id"] in popups]
        if not selected:
            continue
        p, forms = selected[0]
        sid = p["skill_id"]
        group = dict(owners=[], skills=sorted(q["skill_id"] for q, _ in selected))
        review["groups"][key] = group
        try:
            annotations = collisions.resolve(members, sid, columns, group)
            layout = shape(p, forms[0])
            clauses = [(slot, t) for slot, _, _, t in CLAUSES[sid]]
            line = serialize(layout.pattern(), render(layout, clauses, annotations))
            for q, labels in selected:
                for form in labels:
                    generated(cases, f"generated/{q['skill_id']}/{form}", q, form, line)
            lines[key] = line
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            holds[key] = "GROUP_HOLD"
            group["error"] = str(exc)
        group["fingerprint"] = collisions.digest([REVISION, metadata.REVISION, key, group, lines.get(key)])
    overlap(owners, buckets, lines, cases, review, holds)
    return lines


def begin(out):
    run = uuid.uuid4().hex
    write_json_atomic(out / "pilot_verification.json", dict(run=run, status="INCOMPLETE", ok=False))
    return run


def verify(inv, root, columns, out, unit, run):
    start = time.monotonic()
    paths = {name: out / ("pilot_" + name + ext) for name, ext in
             (("review", ".json"), ("rules", ".txt"), ("verification", ".json"))}
    stamp = inv.provenance.manifest_stamp()
    review = dict(run=run, stamp=stamp, groups={}, pairs=[], differences={}, spec=REVISION,
                  mapping=metadata.REVISION, files={}, columns=sorted(columns))
    cases, holds, lines, results = [], {}, {}, {}
    evidence = dict(run=run, python=sys.version, verifier="1B.1", cases=cases)
    popups = {p["skill_id"]: p for p in inv.popups if p["skill_id"] in CLAUSES}
    try:
        require_snapshot(stamp)
        if set(popups) != set(CLAUSES):
            raise ValueError("MISSING_PILOT")
        for name in FILES:
            review["files"][name] = file_hash(root / name)
        if review["files"] != FILES:
            raise ValueError("STALE_REFERENCE")
        originals(inv, root, popups, cases, review)
        lines = compile_groups(inv, columns, popups, review, cases, holds)
        for sid, delta in review["differences"].items():
            delta["original_accepts_generated_samples_python"] = {
                c["id"]: bool(re.search(delta["original_pattern"], c["text"]))
                for c in cases if c["id"].startswith(f"generated/{sid}/")
            }
        controls(cases)
        if len({c["id"] for c in cases}) != len(cases):
            raise ValueError("DUPLICATE_CASE")
        batch = dotnet.run_batch(cases)
        evidence["dotnet"] = batch
        for c, row in zip(cases, batch["rows"], strict=True):
            results[c["id"]] = passed(c, row)
        hits = {row["id"] for row in batch["rows"] if row["success"]}
        for pair in review["pairs"]:
            if any(hits.issuperset(probe) for probe in pair.get("probes", [])):
                pair["decision"] = "confirmed overlap"
                for key in pair["keys"]:
                    if key in lines:
                        holds[key] = "CONFIRMED_OVERLAP"
        if not all(results.values()):
            holds["verification"] = "MATCH_FAILURE"
        if any(file_hash(root / name) != value for name, value in FILES.items()):
            raise ValueError("REFERENCE_CHANGED")
    except (ValueError, TypeError, KeyError, IndexError, OSError, subprocess.SubprocessError, re.error) as exc:
        holds["global"] = str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else "UNVERIFIED"
        evidence["failure"] = dict(kind=type(exc).__name__, detail=str(exc))

    def outcome(prefix):
        matches = [v for k, v in results.items() if k.startswith(prefix)]
        return bool(matches) and all(matches)

    details = []
    for sid in sorted(CLAUSES):
        keys = [key for key, group in review["groups"].items() if sid in group["skills"]]
        ok = bool(keys) and not any(k in holds for k in keys) and outcome(f"generated/{sid}/")
        row = dict(skill=sid, unit=popups[sid]["unit_id"] if sid in popups else None, generated=ok)
        if sid >= 1400000:
            row["reference"] = outcome(f"reference/{sid}/")
        details.append(row)
    refs = sum(r.get("reference", False) for r in details)
    if refs != 12 or not all(r["generated"] for r in details):
        holds["coverage"] = "INCOMPLETE_COVERAGE"
    if unit is not None and not any(r["unit"] == unit for r in details):
        holds["unit"] = "UNKNOWN_PILOT_UNIT"
    review["holds"] = holds
    usable = [] if {"global", "verification"} & holds.keys() else [
        lines[k] for k in sorted(lines) if k not in holds
    ]
    if len(set(usable)) != len(usable):
        holds["duplicate"] = "DUPLICATE_RULE"
        usable = []
    write_json_atomic(paths["review"], review)
    tmp = out / f"pilot_rules.{run}.tmp"
    with tmp.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(line + "\n" for line in usable)
    tmp.replace(paths["rules"])
    if paths["rules"].read_text(encoding="utf-8").splitlines() != usable:
        raise ValueError("RULE_READBACK")
    hashes = {k: file_hash(paths[k]) for k in ("rules", "review")}
    fingerprints = sorted(g["fingerprint"] for g in review["groups"].values())
    fingerprint = collisions.digest([evidence["verifier"], DATABASE, review["files"], fingerprints,
                                     review["pairs"], review.get("budget"), cases, hashes["rules"]])
    summary = dict(ok=not holds, run=run, references=refs, generated=sum(r["generated"] for r in details),
                   rules=len(usable), groups=len(fingerprints), cases=len(cases), fingerprint=fingerprint,
                   group_fingerprints=fingerprints, holds=sorted(set(holds.values())), hashes=hashes,
                   paths={k: str(v) for k, v in paths.items()},
                   shared_owners=max((len(g["owners"]) for g in review["groups"].values()), default=0))
    evidence.update(summary, status="HOLD" if holds else "OFFLINE_PASS", outcomes=results,
                    details=details, seconds=time.monotonic() - start)
    # Retain requests separately from the CLI case count.
    evidence["requests"] = cases
    write_json_atomic(paths["verification"], evidence)
    return (5 if holds else 0), dict(summary, details=[r for r in details if unit is None or r["unit"] == unit])
