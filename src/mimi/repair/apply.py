"""Validate reviewed candidates against live evidence and publish a narrowly scoped overlay."""
from __future__ import annotations

import codecs
import copy
import json
import subprocess
from collections import defaultdict
from types import SimpleNamespace

from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.ops.wizard import guard_active_dispatch
from mimi.skill.workflow import commit_skill_answers
from mimi.xuat.archiver import _atomic_write_json, scan_pending_apply_manifests
from mimi.xuat.codec import format_mimi_header, parse_xuat_line, split_xuat_lines_with_eol
from mimi.xuat.exporter import _make_run_id
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.simulator import diff_effective_maps, simulate_xuat_load

from .corpus import findings, forms, literal, probe
from .inventory import QUERY, Inventory, synthetic
from .journal import SKILL, destination, file_hash, image, prepare, replace, restore, schema
from .review import committed, decisions, wave_data
from .sources import OUTPUT, canonical, digest, sha, snapshot


def _live(view, item):
    kind, _, key = item["id"].partition("/")
    if kind == "master":
        row = view.conn.execute(QUERY + " WHERE e.entry_id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Entry missing")
        return view.entry(dict(row)), dict(row)
    if kind == "skill":
        return view.skill(key), None
    current = view.extra(item["jp"])
    return current, synthetic(current)


def _evaluate(view, item, answer):
    if item["locks"] or view.corpus.errors:
        raise ValueError("Protected or incomplete inventory")
    live, row = _live(view, item)
    if live["locks"] or any(item.get(k) != v for k, v in live.items()):
        raise ValueError("Candidate changed or protected since audit")
    en = answer["en"]
    if not isinstance(en, str) or en != en.strip() or not en or en == item["old"] or len(en) > 32768:
        raise ValueError("Empty, untrimmed, oversized or unchanged answer")
    if any(p in item["jp"] or p in en or p in (item["old"] or "") for p in view.corpus.processors):
        raise ValueError("Processor overlap")
    if item["kind"] == "skill":
        return _skill(view, item, answer)
    issues = findings(item["jp"], en)
    evidence = item["context"]
    if item["kind"] == "dynamic" and "base" in evidence["compositions"][0]:
        part = evidence["compositions"][0]
        base = part["members"][0]["en"]
        if not en.endswith(base) or en.count(base) != 1 or en.count("《R》") != base.count("《R》"):
            raise ValueError("Base or variant changed")
    validation = view.check(row, en)
    if issues or not validation["ok"] or validation["warnings"] or validation["soft_flags"]:
        raise ValueError("Validation held: " + ",".join(issues + [
            v["code"] for name in ("errors", "warnings", "soft_flags") for v in validation[name]]))
    return dict(validation=validation, changes=[(item["line"], literal(item["jp"], en))])


def _skill(view, item, answer):
    gid = item["id"].split("/", 1)[1]
    original = view.skills["groups"][gid]
    if original.get("clause_en") and not answer.get("clauses"):
        raise ValueError("Clause translations required")
    if findings(item["old"], answer["en"]):
        raise ValueError("Invalid skill English")
    trial = copy.deepcopy(view.skills)
    result = commit_skill_answers(state_path=None, skill_state=trial, answers={gid: answer["en"]},
                                  clause_answers={gid: answer["clauses"]} if answer.get("clauses") else None,
                                  origin="mimi_repair")
    if gid not in result["verified"]:
        raise ValueError(str(result["errors"]))
    updated = trial["groups"][gid]
    edits = []
    rules = []
    for (path, number), old, new in zip(item["locations"], original["compiled_rules"],
                                        updated["compiled_rules"], strict=True):
        before, after = parse_xuat_line(old, number), parse_xuat_line(new, number)
        if after.kind != "regex" or after.regex_kind != "r" or before.decoded_key != after.decoded_key:
            raise ValueError("Skill rule coverage would change")
        rules.append(("r", after.decoded_key, after.decoded_value, path, number))
        edits.append((number, new))
    # A rule must never start rewriting a manual literal, even under a different scope.
    if probe(SimpleNamespace(rules=rules), view.corpus.literals.keys() | view.protected_forms):
        raise ValueError("Skill rule overlaps literal inventory")
    return dict(group=updated, changes=edits, rules=rules)


def _screen(view, candidates, answers):
    accepted, held, keys = {}, {}, {}
    for cid, item in candidates.items():
        try:
            result = _evaluate(view, item, answers[cid])
            if item["kind"] != "skill":
                for variant in forms(item["jp"]):
                    if variant in keys:
                        held[keys[variant]] = "Shared candidate alias"
                        raise ValueError("Shared candidate alias")
                    keys[variant] = cid
            accepted[cid] = result
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            held[cid] = str(exc)
    try:
        for hit in probe(view.corpus, keys):
            held[keys[hit["key"]]] = f"Covered by {hit['kind']} at {hit['path']}:{hit['line']}"
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        for cid in keys.values():
            held[cid] = f"Regex unverified: {exc}"
    for cid in held:
        accepted.pop(cid, None)
    return accepted, held


def _overlay(view, candidates, accepted):
    edits = defaultdict(list)
    skill = None
    for cid, proposal in accepted.items():
        item = candidates[cid]
        edits[item["target"]].extend(proposal["changes"])
        if "group" in proposal:
            if skill is None:
                skill = copy.deepcopy(view.skills)
            skill["groups"][item["id"].split("/", 1)[1]] = proposal["group"]
    outputs, added = {}, defaultdict(int)
    for rel, changes in edits.items():
        path = destination(view.cfg.tl_text_dir, view.state_path, rel)
        if rel in view.corpus.hashes:
            raw = path.read_bytes()
            if sha(raw) != view.corpus.hashes[rel]:
                raise ValueError("Destination changed")
        elif rel == OUTPUT:
            raw = (format_mimi_header(category="consttext", tables=["ConstText"]) + "\n").encode()
        else:
            raise ValueError("Missing managed file")
        bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b""
        lines = split_xuat_lines_with_eol(raw.decode("utf-8-sig"))
        seen = set()
        for number, new in changes:
            if number is None:
                if rel != OUTPUT:
                    raise ValueError("Unexpected insertion")
                if lines and not lines[-1][1]:
                    lines[-1] = (lines[-1][0], "\n")
                lines.append((new, "\n"))
                added[rel] += 1
            else:
                if number in seen or not 1 <= number <= len(lines):
                    raise ValueError("Ambiguous physical line")
                seen.add(number)
                old, eol = lines[number - 1]
                p, q = parse_xuat_line(old, number), parse_xuat_line(new, number)
                if p.kind != q.kind or p.decoded_key != q.decoded_key:
                    raise ValueError("Physical key changed")
                if p.kind == "entry" and old != literal(p.decoded_key, p.decoded_value):
                    raise ValueError("Noncanonical line or inline comment")
                lines[number - 1] = (new, eol)
        outputs[rel] = bom + "".join(s + eol for s, eol in lines).encode()
    if skill is not None:
        from mimi.skill.state import recompute_skill_summary
        recompute_skill_summary(skill)
        outputs[SKILL] = (json.dumps(skill, ensure_ascii=False, indent=2) + "\n").encode()
    return outputs, added


def _delta(view, outputs, candidates, accepted, answers):
    before = simulate_xuat_load(view.cfg.tl_text_dir)
    overlay = {k: v.decode("utf-8-sig") for k, v in outputs.items() if k != SKILL}
    after = simulate_xuat_load(view.cfg.tl_text_dir, overlay_files=overlay)
    expected = dict(before.exact_map)
    collapsed = dict(before.collapsed_map)
    rules = dict(before.registered_regexes)
    for cid, proposal in accepted.items():
        item = candidates[cid]
        if "rules" in proposal:
            for kind, pat, value, rel, n in proposal["rules"]:
                rid = kind + ":" + pat
                if rid not in rules or rules[rid][2:] != (rel, n):
                    raise ValueError("Unexpected regex owner")
                rules[rid] = (kind, value, rel, n)
            continue
        key, en, path = item["jp"], answers[cid]["en"], item["target"]
        hit = after.exact_map.get(key)
        old = before.exact_map.get(key)
        if (not hit or hit[:2] != (en, path) or (item["line"] is None and old)
                or (item["line"] and old != (item["old"], path, item["line"]))):
            raise ValueError("Unexpected literal owner or value")
        expected[key] = hit
        collapsed[compute_four_forms(key).trimmed_collapsed_sha] = (*hit, key)
    if (after.exact_map != expected or after.collapsed_map != collapsed
            or after.registered_regexes != rules or after.blocked_regexes != before.blocked_regexes
            or after.overwritten_collapsed != before.overwritten_collapsed):
        raise ValueError("Unexpected XUAT coverage delta")
    stats = diff_effective_maps(before, after)
    return {k: v for k, v in stats.items() if type(v) is int}


def _write_db(store, view, rid, now, candidates, answers, accepted, outputs, added):
    conn, changes = store.conn, []
    for cid, proposal in accepted.items():
        item, en = candidates[cid], answers[cid]["en"]
        if item["kind"] == "skill":
            continue
        if item["kind"] == "master":
            eid = item["id"].split("/", 1)[1]
            old = image(conn, "translations", eid)
            store.upsert_translation(entry_id=eid, source_sha256=item["source"], en_text=en,
                                     status="REVIEWED", origin="mimi_repair", origin_ref=rid,
                                     validation=proposal["validation"], now_iso=now)
            history = conn.execute("SELECT * FROM translation_history WHERE entry_id=? "
                                   "ORDER BY history_id DESC LIMIT 1", (eid,)).fetchone()
            entry = conn.execute("SELECT * FROM entries WHERE entry_id=?", (eid,)).fetchone()
            changes.append(dict(table="translations", key=eid, before=old, history=dict(history),
                                entry=digest(dict(entry)), after=image(conn, "translations", eid)))
        else:
            jp = item["jp"]
            old = image(conn, "repair_outputs", jp)
            evidence = canonical(dict(source=view.receipt, context=item["context"],
                                      validation=proposal["validation"], candidate=cid))
            conn.execute("""INSERT INTO repair_outputs VALUES(?,?,'mimi_repair',?,?)
                            ON CONFLICT(jp) DO UPDATE SET en=excluded.en, evidence=excluded.evidence,
                            last_run_id=excluded.last_run_id""", (jp, en, evidence, rid))
            changes.append(dict(table="repair_outputs", key=jp, before=old, after=image(conn, "repair_outputs", jp)))
    for rel, raw in outputs.items():
        if rel == SKILL:
            continue
        old = view.managed.get(rel)
        if old:
            conn.execute("""UPDATE managed_files SET file_sha256=?,entry_count=entry_count+?,
                            last_run_id=?,updated_at=? WHERE rel_path=?""",
                         (sha(raw), added[rel], rid, now, rel))
        else:
            conn.execute("""INSERT INTO managed_files(rel_path,category,file_sha256,entry_count,last_run_id,updated_at)
                            VALUES(?,'consttext',?,?,?,?)""", (rel, sha(raw), added[rel], rid, now))
        changes.append(dict(table="managed_files", key=rel, before=old, after=image(conn, "managed_files", rel)))
    return changes


def apply(cfg, glossary, code, number, *, preview=False, expected_preview=None):
    directory, items, baseline = wave_data(cfg, code, number)
    answers = decisions(directory, number, items)
    review_sha = digest([code, number, answers])
    guard_active_dispatch(cfg, output=True)
    from mimi.db.readonly_snapshot import open_workspace_readonly
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        history = committed(conn, code)
        done = {k for r in history for k in r["accepted"]}
        candidates = {k: items[k] for k, v in answers.items() if v["action"] == "accept" and k not in done}
        if not candidates:
            return dict(applied=0, ready=0, pending=len(set(items) - set(answers) - done))
        view = Inventory(cfg, conn, glossary)
        if view.dependencies != baseline["dependencies"]:
            raise ValueError("Workspace, rules or glossary changed")
        expected, skill_hash = dict(baseline["files"]), baseline["skill"]
        for prior in history:
            for record in prior["updated"] + prior["created"]:
                rel = record["rel_path"]
                if rel == SKILL:
                    skill_hash = record["post_sha256"]
                else:
                    expected[rel] = record["post_sha256"]
        if view.corpus.hashes != expected or view.skill_hash != skill_hash:
            raise ValueError("Inventory changed outside this plan. Run a fresh full audit.")
        accepted, held = _screen(view, candidates, answers)
        result = dict(plan=code, wave=number, review_sha=review_sha, held=held,
                      ready=len(accepted), applied=0, preview=preview)
        _atomic_write_json(directory / f"held-{number}.json", dict(
            plan=code, wave=number, held={k: dict(reason=v, sha=digest(answers[k])) for k, v in held.items()}))
        if not accepted:
            return result
        outputs, added = _overlay(view, candidates, accepted)
        result["delta"] = _delta(view, outputs, candidates, accepted, answers)
        result["files"] = {k: sha(v) for k, v in outputs.items()}
        if expected_preview is not None and dict(result, preview=True) != expected_preview:
            raise ValueError("The review or file changes differ from the preview. Preview this group again.")
        if preview:
            _atomic_write_json(directory / f"preview-{number}.json", result)
            return result
    rid, now = _make_run_id() + "_repair", utc_now_iso()
    run = manifest = None
    with WorkspaceStore(cfg.workspace_db_path) as store:
        store.conn.execute("PRAGMA synchronous=FULL")
        if scan_pending_apply_manifests(archive_dir=cfg.archive_dir, store=store, tl_text_dir=cfg.tl_text_dir):
            raise ValueError("Resolve interrupted runs first")
        try:
            with store.transaction() as conn:
                schema(conn)
                from .service import readonly_glossary
                current = Inventory(cfg, conn, readonly_glossary(cfg))
                if (current.dependencies != view.dependencies or current.corpus.hashes != expected
                        or current.managed != view.managed or current.skill_hash != skill_hash
                        or current.corpus.errors or decisions(directory, number, items) != answers):
                    raise ValueError("Dependencies changed during preview")
                for cid in accepted:
                    live, _ = _live(current, candidates[cid])
                    if live["locks"] or any(candidates[cid].get(k) != v for k, v in live.items()):
                        raise ValueError("Candidate drift since validation")
                conn.execute("""INSERT INTO archive_runs(run_id,action,tl_root,archive_path,status,
                                folders_renamed,files_written,lines_archived,empty_files_archived,created_at)
                                VALUES(?,'export',?,?,'ACTIVE',0,?,0,0,?)""",
                             (rid, str(cfg.priconne_tl_root.resolve()), str((cfg.archive_dir / rid).resolve()),
                              len(outputs), now))
                changes = _write_db(store, current, rid, now, candidates, answers, accepted, outputs, added)
                payload = dict(run_id=rid, created_at=now, plan=code, wave=number, review_sha=review_sha,
                               accepted=list(accepted), changes=changes, dependencies=view.dependencies,
                               other_files=digest({k: v for k, v in expected.items() if k not in outputs}))
                old = {**expected, SKILL: skill_hash}
                run, manifest = prepare(cfg, rid, payload, outputs, old, view.state_path)
                conn.execute("INSERT INTO repair_journal VALUES(?,?,?)", (rid, code, canonical(payload)))
                guard_active_dispatch(cfg, output=True)
                current.corpus.verify(cfg, expected)
                if file_hash(view.state_path) != skill_hash:
                    raise ValueError("Skill state changed")
                for rel, data in outputs.items():
                    replace(destination(cfg.tl_text_dir, view.state_path, rel), old.get(rel), data)
                new = {**expected, **{k: sha(v) for k, v in outputs.items() if k != SKILL}}
                current.corpus.verify(cfg, new)
                if file_hash(view.state_path) != result["files"].get(SKILL, skill_hash):
                    raise ValueError("Skill state readback failed")
                if any(candidates[k]["kind"] in {"consttext", "dynamic"} for k in accepted):
                    if snapshot(cfg)[1] != view.receipt:
                        raise ValueError("Source changed before commit")
                manifest["verified"] = True
                _atomic_write_json(run / "manifest.json", manifest)
            manifest["state"] = "COMMITTED"
            _atomic_write_json(run / "manifest.json", manifest)
        except BaseException:
            if run and manifest:
                restore(store, run, rid, manifest, cfg.tl_text_dir, view.state_path)
            raise
    result.update(applied=len(accepted), undo_id=rid)
    _atomic_write_json(directory / f"receipt-{rid}.json", result)
    return result
