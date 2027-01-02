"""Join logical sources to physical writers without mutating the workspace."""
from __future__ import annotations

import subprocess
from collections import Counter, defaultdict

from mimi.glossary.contexts import resolve_entry_context
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.ops.mining_inventory import WorkspaceReader
from mimi.skill.state import load_skill_state, skill_state_path
from mimi.skill.workflow import compile_group_en_from_state_record
from mimi.workpack.validator import (
    auto_fix_v4_avoid_en,
    extract_placeholders,
    extract_rich_tags,
    normalize_latin_middot_en,
    validate_translation,
)
from mimi.xuat.codec import parse_xuat_line
from mimi.xuat.exporter import build_export_plans
from mimi.xuat.lookup_forms import effective_lhs
from mimi.xuat.patterns import load_pattern_rules
from mimi.xuat.simulator import simulate_xuat_load

from .corpus import Corpus, findings, forms, literal, probe
from .sources import (
    EXCHANGE,
    OUTPUT,
    canonical,
    classify,
    compositions,
    digest,
    local_observations,
    sha,
    snapshot,
)

MACHINE = frozenset({
    "worker_agent", "worker_github", "worker_zip", "global_masterdb",
    "mimi_deterministic_literal", "glossary_v4_deterministic", "glossary_v4_shadow_deterministic",
    "glossary_v4_aligned", "stage0_host_revalidated", "mimi_repair",
})
QUERY = """
SELECT e.*, t.en_text, t.source_sha256 AS translated_sha, t.origin, t.origin_ref, t.status,
       t.updated_at, t.validation_json
FROM entries e LEFT JOIN translations t USING(entry_id)
"""
RULES = 1


def approved(row):
    return row["origin"] == "human" or row["status"] == "APPROVED"


def key_id(key):
    return digest(sorted(forms(key)))


def has_table(conn, name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def synthetic(item):
    text = item["jp"]
    return dict(entry_id=item["id"], source_table=item["kind"], field_path="text",
                decoded_jp=text, source_sha256=sha(text.encode()), category="ConstText",
                placeholders_json=canonical(extract_placeholders(text)),
                tags_json=canonical(extract_rich_tags(text)))


class Inventory:
    def __init__(self, cfg, conn, glossary, emit=lambda *a, **kw: None):
        self.cfg, self.conn, self.glossary, self.emit = cfg, conn, glossary, emit
        self.engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
        self.managed = {r["rel_path"]: dict(r) for r in conn.execute("SELECT * FROM managed_files")}
        self.corpus = Corpus(cfg, self.managed, emit)
        self.rows, self.receipt, self.raw = snapshot(cfg)
        self.state_path = skill_state_path(cfg)
        self.skills = load_skill_state(self.state_path)
        self.skill_hash = sha(self.state_path.read_bytes()) if self.state_path.exists() else None
        if self.skill_hash and self.skills is None:
            self.corpus.errors.append("invalid_skill_state")
        self.manual = set()
        self.protected_forms = set(self.corpus.uncertain)
        if has_table(conn, "manual_key_history"):
            for prior in conn.execute("SELECT * FROM manual_key_history"):
                self.protected_forms.update(forms(prior["decoded_jp"]))
                emit("manual_key", "protected", record=dict(prior))
        for archived in conn.execute("SELECT decoded_key FROM archived_lines"):
            self.protected_forms.update(forms(archived[0]))
        self.shared = Counter()
        self.equipment = defaultdict(list)
        self.const = defaultdict(list)
        self.dynamic = defaultdict(list)
        self.derived_bases = set()
        self.extras = {}
        if has_table(conn, "repair_outputs"):
            self.extras = {r["jp"]: dict(r) for r in conn.execute("SELECT * FROM repair_outputs")}
        for r in conn.execute("SELECT * FROM translation_history ORDER BY history_id"):
            if approved(r) or r["origin"] not in MACHINE:
                self.manual.add(r["entry_id"])
            emit("history", "historical", record=dict(r))
        for row in conn.execute(QUERY):
            r = dict(row)
            key = effective_lhs(r, cfg.newline_strip)
            if approved(r) or r["entry_id"] in self.manual:
                self.protected_forms.update(forms(key))
                self.protected_forms.update(forms(r["decoded_jp"]))
            for form in set(forms(key)) | set(forms(r["decoded_jp"])):
                self.shared[form] += 1
            if (r["source_table"] == "ex_equipment_data" and r["field_path"] == "name"
                    and r["presence_status"] == "ACTIVE"):
                self.equipment[key].append(dict(entry_id=r["entry_id"], record=r["record_key"],
                                                source=r["source_sha256"], en=r["en_text"],
                                                status=r["status"], origin=r["origin"]))
        for tid, text in self.rows.items():
            self.const[text].append(tid)
        try:
            observed, observations_sha = local_observations()
        except (ValueError, OSError) as exc:
            emit("observations", "unverified", reason=str(exc))
            observed, observations_sha = set(), None
        for key, evidence in compositions(self.rows, self.equipment, self.corpus.observed | observed):
            evidence["local_observation"] = key in observed
            self.dynamic[key].append(evidence)
            if evidence.get("base"):
                self.derived_bases.add(evidence["base"])
        for key in sorted(observed):
            emit("observation", "matched" if key in self.dynamic else "unresolved", jp=key)
        self.source_forms = Counter(f for key in self.const.keys() | self.dynamic.keys() | self.extras.keys()
                                    for f in forms(key))
        self.routing = {}
        try:
            _, _, warnings, ownership = build_export_plans(
                store=WorkspaceReader(conn), newline_strip=cfg.newline_strip,
                extraction_schema_path=cfg.extraction_schema_path,
                pattern_rules=load_pattern_rules(cfg.pattern_rules_path),
                skill_state_path=self.state_path if self.skills else None, isolate_defects=True,
            )
            for rel, items in ownership.items_by_file.items():
                for item in items:
                    if item.kind == "literal" and len(item.entry_ids) == 1:
                        self.routing[item.entry_ids[0]] = rel
            for item in ownership.isolated_items:
                emit("ownership", "isolated", detail=item)
            for warning in warnings:
                emit("ownership", "warning", detail=str(warning))
        except (ValueError, RuntimeError) as exc:
            self.routing.clear()
            emit("ownership", "unverified", reason=str(exc))
        self.regex_index = defaultdict(list)
        for kind, pattern, en, path, line in self.corpus.rules:
            self.regex_index[pattern].append((kind, en, path, line))
        self.dependencies = dict(rules=RULES, glossary=glossary.tree_sha256,
                                 patterns=sha(cfg.pattern_rules_path.read_bytes()) if cfg.pattern_rules_path.exists() else None,
                                 observations=observations_sha,
                                 db=str(cfg.workspace_db_path.resolve()), root=str(cfg.tl_text_dir.resolve()),
                                 config=self.corpus.config, policy=digest(repr(cfg.newline_strip)),
                                 validation=digest(repr(cfg.validation)))

    def check(self, row, en):
        result = validate_translation(entry=row, en_text=en, glossary=self.glossary,
                                      val_config=self.cfg.validation, engine=self.engine,
                                      newline_strip=self.cfg.newline_strip)
        return result.to_dict()

    def entry(self, row):
        key = effective_lhs(row, self.cfg.newline_strip)
        en, eid = row["en_text"], row["entry_id"]
        hits = self.corpus.lookup(key)
        issues = []
        target = self.routing.get(eid)
        if row["presence_status"] != "ACTIVE":
            issues.append("inactive")
        if en is None:
            issues.append("missing_translation")
        if approved(row) or eid in self.manual:
            issues.append("manual_or_history")
        if row["origin"] not in MACHINE:
            issues.append("unknown_or_external")
        if row["status"] != "REVIEWED" or row["source_sha256"] != row["translated_sha"]:
            issues.append("status_or_source")
        if (any(self.shared[k] > 1 or self.source_forms[k] or k in self.protected_forms for k in forms(key))
                or key in self.derived_bases
                or len(hits) > 1):
            issues.append("shared_or_aliased")
        if not hits:
            issues.append("no_literal_regex_unverified")
        elif any(h["path"] in self.corpus.frozen or h["scope"] or h["jp"] != key for h in hits):
            issues.append("external_or_scoped")
        if not target or not hits or hits[0]["path"] != target or hits[0]["en"] != en:
            issues.append("owner_or_value_mismatch")
        if key != row["decoded_jp"] or row["export_mode"] != "literal":
            issues.append("transformed_key")
        return dict(id="master/" + eid, kind="master", jp=key, old=en, target=target,
                    line=hits[0]["line"] if len(hits) == 1 else None,
                    binding=digest(row), source=row["source_sha256"], locks=issues,
                    context=[row["source_table"], row["record_key"], row["field_path"], row["context_json"]],
                    origin=row["origin"], status=row["status"])

    def extra(self, key):
        ids, parts = sorted(self.const.get(key, [])), self.dynamic.get(key, [])
        kind = "dynamic" if parts else "consttext"
        existing = self.extras.get(key)
        hits = self.corpus.lookup(key)
        locks = []
        if self.receipt["status"] != "current":
            locks.append("no_current_bundle")
        if not parts and (not ids or classify(key) != "literal"):
            locks.append("not_current_literal")
        if parts:
            if ids or len(parts) != 1 or not parts[0]["args"]:
                locks.append("ambiguous_composition")
            elif "base" in parts[0]:
                part = parts[0]
                writers = self.corpus.lookup(part["base"])
                members = part["members"]
                if (len(members) != 1 or len(writers) != 1 or writers[0]["jp"] != part["base"]
                        or writers[0]["en"] != members[0]["en"] or not members[0]["en"]
                        or members[0]["status"] not in {"REVIEWED", "APPROVED"}
                        or (part["expected"] and members[0]["record"] not in part["expected"])):
                    locks.append("unresolved_base")
        if key in EXCHANGE and not set(EXCHANGE[key]).issubset(ids):
            locks.append("unconfirmed_ids")
        if any(self.shared[k] for k in forms(key)):
            locks.append("master_overlap")
        if any(k in self.protected_forms or self.source_forms[k] > 1 for k in forms(key)):
            locks.append("protected_or_ambiguous_alias")
        if OUTPUT in self.corpus.frozen or (OUTPUT in self.managed and
                                            self.managed[OUTPUT]["category"] != "consttext"):
            locks.append("destination_drift")
        if existing:
            if (len(hits) != 1 or hits[0]["path"] != OUTPUT or hits[0]["jp"] != key
                    or hits[0]["en"] != existing["en"] or existing["origin"] != "mimi_repair"):
                locks.append("output_conflict")
        elif hits:
            locks.append("physical_owner")
        return dict(id=kind + "/" + key_id(key), kind=kind, jp=key,
                    old=existing["en"] if existing else None, target=OUTPUT,
                    line=hits[0]["line"] if existing and len(hits) == 1 else None,
                    binding=digest([self.receipt, ids, parts, existing]), locks=locks,
                    context=dict(text_ids=ids, compositions=parts), origin="mimi_repair" if existing else None,
                    status="REVIEWED" if existing else "NEW")

    def skill(self, gid):
        g = self.skills["groups"][gid]
        locks, locations = [], []
        if (g.get("origin") not in {"worker_agent", "worker_github", "worker_zip", "mimi_repair"}
                or g.get("removed") or g.get("status") != "VERIFIED" or g.get("group_id") != gid):
            locks.append("skill_provenance")
        try:
            compiled = compile_group_en_from_state_record(g, g.get("en_text") or "")["compiled_rules"]
            if not compiled or compiled != g.get("compiled_rules"):
                locks.append("skill_state_drift")
            for rule in compiled:
                p = parse_xuat_line(rule, 1)
                matches = self.regex_index.get(p.decoded_key, [])
                if (p.kind != "regex" or len(matches) != 1 or matches[0][:2] != ("r", p.decoded_value)
                        or matches[0][2] in self.corpus.frozen):
                    locks.append("unproven_skill_owner")
                else:
                    locations.append(list(matches[0][2:]))
        except (ValueError, KeyError, TypeError):
            locks.append("skill_compile_error")
        if len({path for path, _ in locations}) != 1:
            locks.append("skill_destination")
        return dict(id="skill/" + gid, kind="skill", jp=g.get("jp_popup", ""),
                    old=g.get("en_text"), origin=g.get("origin"), status=g.get("status"),
                    target=locations[0][0] if locations else None, locations=locations,
                    context={k: g.get(k) for k in ("owner_units", "slot_name", "clauses", "clause_en")},
                    binding=digest(g), locks=sorted(set(locks)))

    def audit(self, queue):
        state = simulate_xuat_load(self.cfg.tl_text_dir)
        emit = self.emit
        for table in ("archive_runs", "archived_lines", "snapshots"):
            for r in self.conn.execute("SELECT * FROM " + table):
                emit(table, "recorded", record=dict(r))
        for key, writers in self.corpus.literals.items():
            emit("lookup", "multiple" if len(writers) > 1 else "single", jp=key,
                 forms=forms(key), writers=len(writers), static_winner=state.exact_map.get(key),
                 aliases=len(self.corpus.lookup(key)) - len(writers))
            if not self.shared[key] and key not in self.extras:
                for writer in writers:
                    if writer["path"] not in self.corpus.frozen:
                        emit("unlinked", "managed", **writer)
        for index, (tid, text) in enumerate(self.rows.items()):
            emit("consttext_id", classify(text), id=f"consttext/{tid}", index=index, raw=text,
                 sha=sha(text.encode()), slots=extract_placeholders(text), tags=extract_rich_tags(text))
        for r in self.conn.execute(QUERY + " ORDER BY e.entry_id"):
            row = dict(r)
            item = self.entry(row)
            self._record(item, queue, row)
        for gid in sorted((self.skills or {}).get("groups", {})):
            self._record(self.skill(gid), queue)
        pilot = set(EXCHANGE) | {k for k, v in self.dynamic.items() if any(p.get("pilot") for p in v)}
        try:
            hits = probe(self.corpus, pilot)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            hits = None
            emit("probe", "unverified", reason=str(exc))
        for key in sorted(set(self.const) | set(self.dynamic) | set(self.extras) | pilot):
            item = self.extra(key)
            if key in pilot:
                emit("pilot", "protected" if item["locks"] else "review", jp=key, locks=item["locks"],
                     evidence=item["context"], writers=self.corpus.lookup(key),
                     matches=None if hits is None else [h for h in hits if h["key"] == key])
            self._record(item, queue)

    def _record(self, item, queue, row=None):
        key, en = item["jp"], item["old"]
        if self.corpus.errors:
            item["locks"].append("incomplete_inventory")
        warnings = findings(key, en) if en is not None else ["empty"]
        if en and item["kind"] != "skill":
            try:
                validation = self.check(row or synthetic(item), en)
                warnings.extend(v["code"] for k in ("errors", "warnings", "soft_flags")
                                for v in validation.get(k, []))
                literal(key, en)
            except (ValueError, TypeError, KeyError) as exc:
                warnings.append("validation_unverified")
                item["locks"].append(str(exc))
        item["issues"] = sorted(set(warnings))
        item["language"] = "pending" if en else "missing"
        item["old_sha"] = digest(en)
        item["suggestion"] = None
        if item["kind"] == "dynamic" and not item["locks"] and "base" in item["context"]["compositions"][0]:
            part = item["context"]["compositions"][0]
            item["suggestion"] = f"【Chapter {part['args']['0']}】{part['members'][0]['en']}"
        elif en and item["kind"] != "skill" and not item["locks"]:
            normalized, _ = normalize_latin_middot_en(en)
            if row and warnings:
                context = resolve_entry_context(row["source_table"], row["field_path"], row["category"])
                normalized, _ = auto_fix_v4_avoid_en(key, normalized, engine=self.engine, context=context)
            if normalized != en:
                item["suggestion"] = normalized
        decision = "protected" if item["locks"] else "review"
        self.emit(item["kind"], decision, **item)
        if en is not None or decision == "review":
            queue(item, priority=0 if warnings and not item["locks"] else 1 if not item["locks"] else 2)
