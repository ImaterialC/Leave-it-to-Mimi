"""Read-only whole-database opportunity report, streamed to stdout by the CLI."""

import json
from dataclasses import asdict
from pathlib import Path

from mimi.config import load_lexicon
from mimi.db.store import SCHEMA_VERSION
from mimi.extract.readonly import sha256_file
from mimi.glossary.catalog import compute_tree_sha256, detect_git_revision
from mimi.glossary.staged import ActiveGlossaryV4, _check_glossary_pins
from mimi.glossary.units import resolve_snapshot
from mimi.glossary.validator import require_valid_tree
from mimi.workpack import deterministic_rules, splitter

from . import manifest, mining_baseline, mining_inventory, pattern_scan
from .mining_baseline import baseline, digest
from .mining_inventory import WorkspaceReader, inventory, snapshot, workspace_sources


def _glossary(cfg, conn, master_sha):
    root = cfg.resolved_glossary_dir
    tree, files = compute_tree_sha256(root)
    rev = detect_git_revision(root)
    _check_glossary_pins(
        tree_sha=tree, upstream_rev=rev, pinned_tree_sha256=cfg.glossary_v4.pinned_tree_sha256,
        pinned_revision=cfg.glossary_v4.pinned_revision, path=str(root),
    )
    data = require_valid_tree(root)
    units = resolve_snapshot(conn, root, glossary_sha256=tree, db_sha256=master_sha)
    return ActiveGlossaryV4(root, root, tree, files, rev, data, units)


def _inputs(cfg):
    return {
        "lexicon": load_lexicon().digest,
        "schema": sha256_file(cfg.extraction_schema_path),
        "rules": sha256_file(cfg.pattern_rules_path) if cfg.pattern_rules_path.is_file() else None,
        "glossary": compute_tree_sha256(cfg.resolved_glossary_dir)[0],
    }


def mine_patterns(cfg, *, workers=1, limit=None):
    if workers < 1 or (limit is not None and limit < 1):
        raise ValueError("Workers and optional ordinary limit must be positive")
    inputs = _inputs(cfg)
    schema = json.loads(cfg.extraction_schema_path.read_text(encoding="utf-8-sig"))
    if schema.get("schema_version") != 3 or not isinstance(schema.get("tables"), dict):
        raise ValueError("Expected extraction schema v3")
    with snapshot(cfg.derived_db_path) as (master, db), snapshot(cfg.workspace_db_path) as (workspace, ws):
        version = workspace.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if not version or version[0] != SCHEMA_VERSION:
            raise ValueError(f"Expected workspace schema {SCHEMA_VERSION}")
        master_sha = digest(db) if db["wal"] else db["main"]
        glossary = _glossary(cfg, master, master_sha)
        snap, reps, control = baseline(cfg, WorkspaceReader(workspace), glossary, master_sha, workers, limit)
        sources = workspace_sources(workspace)
        physical = inventory(master, schema, snap, sources)
        if inputs != _inputs(cfg) or inputs["glossary"] != glossary.tree_sha256:
            raise ValueError("Schema, rules or glossary changed during mining")
    inputs.update(master=db, workspace=ws, snapshot=asdict(snap), glossary_revision=glossary.upstream_git_rev,
                  resolved_units=glossary.resolved_units.snapshot_sha256)
    if snap.db_sha256 != master_sha:
        control["warnings"].append("Master fingerprint differs from extraction. Control uses workspace JP.")
    if snap.resolved_units_sha256 != inputs["resolved_units"]:
        control["warnings"].append("Resolved units differ from extraction.")
    configured = {f"{name}.{col}" for name, s in schema["tables"].items() for col in s.get("fields", {})}
    preserved = {".".join(pair) for pair in physical["preserved_fields"]}
    eligible = configured - preserved
    excluded = sorted(eid for eid in reps if sources[eid].field not in eligible)
    control["excluded_from_savings"] = excluded
    policy = control["policy"]
    policy["modules"] = {
        mod.__name__: sha256_file(Path(mod.__file__))
        for mod in (splitter, manifest, mining_baseline, mining_inventory, pattern_scan, deterministic_rules)
    }
    return {
        "inputs": inputs, "input_sha256": digest(inputs), "policy_sha256": digest(policy),
        "inventory": physical, "control": control,
        "scan": pattern_scan.scan(sources, reps, glossary.rule_view_data["entries"], preserved, set(excluded)),
    }


def _cell(value):
    return str(value).replace("|", r"\|").replace("\n", r"\n").replace("\r", r"\r").replace("<", "&lt;")


def markdown(report):
    inv, control, scan = report["inventory"], report["control"], report["scan"]
    yield "# Mimi pattern opportunities"
    yield ""
    yield "Each family is an independent ceiling on residual JP characters. Overlapping ceilings cannot be added."
    yield ""
    yield f"Input SHA-256 {report['input_sha256']}  "
    yield f"Policy SHA-256 {report['policy_sha256']}  "
    yield f"Master {report['inputs']['master']}  "
    yield f"Workspace {report['inputs']['workspace']}  "
    yield f"Glossary {report['inputs']['glossary']}"
    yield ""
    yield "## Frozen agent control"
    policy = control["policy"]
    yield f"{policy['preset']}, {policy['workers_per_type']} worker(s) per type, ordinary limit {policy['ordinary_limit']}."
    census = control["pre_deferral_census"]
    yield f"Pre-deferral census has {census['pending_unique_keys']} pending keys. Deferred {control['deferred']} representatives."
    yield (f"Ordinary JP characters {control['ordinary_jp_chars']} · existing grammar hits {scan['pending_grammar_hits']} · "
           f"excluded from savings {len(control['excluded_from_savings'])}.")
    for lane in ("ordinary", "skill"):
        row = control[lane]
        if row["available"]:
            yield (f"- {lane} · {row['distinct_slots']} slots · {len(row['windows'])} windows · "
                   f"{row['wire_bytes']} bytes · {row['oversized_singles']} oversized singles")
        else:
            yield f"- {lane} unavailable · {row['reason']}"
    for warning in control["warnings"]:
        yield f"- {_cell(warning)}"
    yield ""
    yield "## Ranked families"
    yield (f"Scanned {scan['source_rows']} rows. Showing the first 100 families and overlaps. "
           "JSON includes all retained evidence, owner links, windows and physical schemas.")
    yield ""
    yield "|ID|Span|Class|Shape|Fields|Keys|Hits|Variants|Misses and reasons|Reps|JP chars|Example or miss|"
    yield "|---|---|---|---|---|---:|---:|---:|---|---:|---:|---|"
    for f in scan["families"][:100]:
        eid, a, b, *_ = (f["positives"] or f["near_misses"])[0]
        sample = scan["sources"][eid]["jp"][a:b]
        values = (f["id"], f["family"], f["proposed_class"] or "open", f["shape"][:120],
                  ", ".join(f["fields"]), f["distinct_keys"], f["support"], f["variants"],
                  f"{len(f['near_misses'])} {f['reasons']}", f["representatives"], f["residual_chars"], sample[:100])
        yield "|" + "|".join(map(_cell, values)) + "|"
    yield ""
    yield "## Overlapping families"
    for a, b, count in sorted(scan["overlaps"], key=lambda x: -x[2])[:100]:
        yield f"- {a} and {b} share {count} characters"
    yield ""
    yield "## Physical inventory"
    yield f"{inv['physical_tables']} physical tables · {inv['dispositions']} · {inv['configured_fields']} configured fields."
    yield (f"Missing tables {inv['missing_tables']} · missing fields {inv['missing_fields']} · "
           f"preserved fields {inv['preserved_count']} · undecodable {inv['undecodable']} · raw-only {inv['raw_only']}.")
    yield ""
    yield f"Configured columns {inv['configured_cells']}  "
    yield f"Other columns {inv['other_cells']}"
    yield ""
    yield "|Table|Rows|Disposition|Columns (* configured)|Missing fields|"
    yield "|---|---:|---|---|---|"
    for t in inv["tables"]:
        cols = ", ".join(c["name"] + " " + c["type"] + ("*" if c["configured"] else "") for c in t["columns"])
        yield "|" + "|".join(map(_cell, (t["table"], t["rows"], t["disposition"], cols, t["missing_fields"]))) + "|"
