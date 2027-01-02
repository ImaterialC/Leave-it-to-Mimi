"""Local content-addressed audits, bounded language review and durable replay."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path

from mimi.db.readonly_snapshot import open_workspace_readonly
from mimi.workpack.binding import parse_json_unique_object
from mimi.xuat.archiver import _atomic_write_json, _durable_write_bytes

from .corpus import safe_path
from .inventory import RULES, Inventory, has_table
from .sources import bounded, canonical, digest, sha


def root(cfg):
    path = cfg.reports_dir / "repair"
    if path.resolve().is_relative_to(cfg.priconne_tl_root.resolve()):
        raise ValueError("Repair reports must be outside the TL repository")
    safe_path(cfg.reports_dir, "repair").mkdir(parents=True, exist_ok=True)
    return path


def read(path):
    return parse_json_unique_object(bounded(path, 32 << 20).decode("utf-8-sig"), context=str(path))


def folder(cfg, code):
    if not re.fullmatch("[0-9a-f]{64}", code):
        raise ValueError("Invalid audit or plan ID")
    path = safe_path(root(cfg), code)
    data = read(safe_path(path, "index.json"))
    if digest(data) != code:
        raise ValueError("Index digest mismatch")
    return path, data


def publish(tmp, data):
    code = digest(data)
    _atomic_write_json(tmp / "index.json", data)
    tmp.rename(tmp.parent / code)
    return code


def keep_key(item, dependencies):
    if item["kind"] == "physical":
        dependencies = {k: dependencies[k] for k in ("root", "glossary", "rules")}
    return digest([dependencies, item["kind"], item["id"], item["binding"], item["jp"],
                   item["old"], item["locks"], item.get("issues", [])])


def retained(cfg):
    index = safe_path(root(cfg), "retained.sqlite")
    if not index.exists():
        return set()
    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return {r[0] for r in conn.execute("SELECT identity FROM retained")}


def remember(cfg, code, number, items, answers, deps):
    # The index can only suppress an identical, already-locked local review.
    # It never grants write access, and a different decision removes the suppression.
    records = [(keep_key(items[k], deps), k, v["action"]) for k, v in answers.items() if items[k]["locks"]]
    if not records:
        return
    with closing(sqlite3.connect(safe_path(root(cfg), "retained.sqlite"))) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS retained(identity TEXT PRIMARY KEY, plan TEXT, wave INTEGER, cid TEXT)")
        for identity, cid, action in records:
            if action == "keep":
                conn.execute("INSERT OR REPLACE INTO retained VALUES(?,?,?,?)", (identity, code, number, cid))
            else:
                conn.execute("DELETE FROM retained WHERE identity=?", (identity,))


def full(cfg, glossary, previous=None):
    base = root(cfg)
    kept = retained(cfg)
    tmp = base / ("audit-" + uuid.uuid4().hex)
    tmp.mkdir()
    counts, started = Counter(), time.monotonic()
    last = {}
    if previous:
        old, meta = folder(cfg, previous)
        if meta["type"] != "audit" or meta["dependencies"]["root"] != str(cfg.tl_text_dir.resolve()):
            raise ValueError("Wrong baseline")
        last = read(old / "sources.json")
        if digest(last) != meta["sources"]:
            raise ValueError("Invalid previous source index")
    with ExitStack() as stack:
        conn = stack.enter_context(open_workspace_readonly(cfg.workspace_db_path))
        conn.execute("BEGIN")
        log = stack.enter_context((tmp / "inventory.jsonl").open("xb"))
        files = [stack.enter_context((tmp / f"queue-{n}.jsonl").open("xb")) for n in range(3)]
        hashes = [hashlib.sha256() for _ in files]
        waves = [0, 0, 0]
        physical_deps = dict(root=str(cfg.tl_text_dir.resolve()), glossary=glossary.tree_sha256, rules=RULES)

        def emit(category, decision, **record):
            counts[category + "." + decision] += 1
            log.write((canonical(dict(object=category, decision=decision, **record)) + "\n").encode())
            if category in {"regex", "unlinked"} or (category == "line" and decision != "managed"):
                item = dict(id=f"physical/{record['path']}/{record['line']}", kind="physical",
                           jp=record.get("jp", record.get("raw")), old=record.get("en"),
                           target=record["path"], line=record["line"], origin=None,
                           status=decision, context=record, binding=digest(record),
                           locks=["physical_review_only"], suggestion=None)
                if kept and keep_key(item, physical_deps) in kept:
                    counts["retained.keep"] += 1
                else:
                    queue(item, 2)

        def queue(item, priority):
            row = (canonical(item) + "\n").encode()
            files[priority].write(row)
            hashes[priority].update(row)
            waves[priority] += 1

        view = Inventory(cfg, conn, glossary, emit)
        def logical(item, priority):
            if item["locks"] and kept and keep_key(item, view.dependencies) in kept:
                emit("retained", "keep", id=item["id"])
                return
            queue(item, priority)
        view.audit(logical)
        current = {str(k): sha(v.encode()) for k, v in view.rows.items()}
        if view.receipt["status"] == "current":
            for key in sorted(last.keys() | current.keys()):
                if last.get(key) != current.get(key):
                    emit("delta", "added" if key not in last else "missing" if key not in current
                         else "changed", id=key, before=last.get(key), after=current.get(key))
        else:
            current = last
        _atomic_write_json(tmp / "sources.json", current)
        if view.raw:
            _durable_write_bytes(tmp / "ConstText.consttext.json", view.raw)
        for f in [log, *files]:
            f.flush()
            os.fsync(f.fileno())
        if not view.corpus.errors:
            view.corpus.verify(cfg, view.corpus.hashes)
    meta = dict(type="audit", nonce=tmp.name, previous=previous, dependencies=view.dependencies,
                sources=digest(current), receipt=view.receipt, files=view.corpus.hashes,
                skill=view.skill_hash, unverified=view.corpus.errors,
                queues=[h.hexdigest() for h in hashes], counts=dict(counts), pending=sum(waves),
                seconds=round(time.monotonic() - started, 2))
    summary = ["# Mimi full audit", "", f"ConstText {view.receipt['status']}",
               f"Pending local language assessments {sum(waves)}", "External calls 0",
               "Static XUAT inventory only. Runtime and unprobed regex coverage remain unverified.",
               "See inventory.jsonl for writers, scope, blockers, history and pilot evidence.", "",
               "| Object and outcome | Count |", "| --- | ---: |"]
    summary.extend(f"| {k} | {v} |" for k, v in sorted(counts.items()))
    _durable_write_bytes(tmp / "summary.md", ("\n".join(summary) + "\n").encode())
    code = publish(tmp, meta)
    return dict(audit=code, summary=str(base / code / "summary.md"), counts=dict(counts),
                pending=sum(waves), unverified=meta["unverified"], consttext=view.receipt["status"])


def plan(cfg, audit):
    source, meta = folder(cfg, audit)
    if meta["type"] != "audit":
        raise ValueError("Expected audit ID")
    tmp = root(cfg) / ("plan-" + uuid.uuid4().hex)
    tmp.mkdir()
    waves, totals = [], Counter()

    def save(items):
        wave = len(waves) + 1
        data = dict(wave=wave, audit=audit, items=items)
        _atomic_write_json(tmp / f"{wave}.json", data)
        waves.append(digest(data))

    for n, expected in enumerate(meta["queues"]):
        h = hashlib.sha256()
        items = []
        size = 0
        with safe_path(source, f"queue-{n}.jsonl").open("rb") as stream:
            for line in stream:
                h.update(line)
                item = json.loads(line)
                item["candidate"] = digest([audit, item])
                if items and (len(items) >= 64 or size + len(line) > 2 << 20):
                    save(items)
                    items = []
                    size = 0
                size += len(line)
                items.append(item)
                totals["protected" if item["locks"] else "review"] += 1
                totals["suggestions"] += int(bool(item["suggestion"]))
        if items:
            save(items)
        if h.hexdigest() != expected:
            raise ValueError("Audit queue digest mismatch")
    code = publish(tmp, dict(type="plan", nonce=tmp.name, audit=audit, waves=waves, counts=dict(totals)))
    return dict(plan=code, waves=len(waves), counts=dict(totals), external_calls=0,
                preview=str(root(cfg) / code), status="local review required")


def wave_data(cfg, code, number):
    path, meta = folder(cfg, code)
    if meta["type"] != "plan" or not 1 <= number <= len(meta["waves"]):
        raise ValueError("Unknown review wave")
    data = read(safe_path(path, f"{number}.json"))
    if digest(data) != meta["waves"][number - 1] or data["audit"] != meta["audit"]:
        raise ValueError("Wave digest mismatch")
    _, baseline = folder(cfg, meta["audit"])
    items = {i["candidate"]: i for i in data["items"]}
    if len(items) != len(data["items"]):
        raise ValueError("Ambiguous candidate identity")
    return path, items, baseline


def decisions(path, number, items):
    file = safe_path(path, f"review-{number}.json")
    if not file.exists():
        return {}
    data = read(file)
    if (data["plan"] != path.name or data["wave"] != number
            or data["sha"] != digest([path.name, number, data["answers"]])
            or not set(data["answers"]).issubset(items)):
        raise ValueError("Review digest mismatch")
    return data["answers"]


def committed(conn, code):
    if not has_table(conn, "repair_journal"):
        return []
    return [json.loads(row[0]) for row in conn.execute(
        """SELECT j.payload FROM repair_journal j JOIN archive_runs a USING(run_id)
           WHERE j.plan_id=? AND a.status='ACTIVE' ORDER BY j.rowid""", (code,))]


def held_answers(path, number, answers):
    file = safe_path(path, f"held-{number}.json")
    if not file.exists():
        return {}
    data = read(file)
    if data["plan"] != path.name or data["wave"] != number:
        raise ValueError("Held answers belong to another wave")
    return {k: row["reason"] for k, row in data["held"].items()
            if k in answers and row["sha"] == digest(answers[k])}


def resume(cfg, code):
    path, meta = folder(cfg, code)
    if meta["type"] != "plan":
        raise ValueError("Expected plan ID")
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        receipts = committed(conn, code)
    done = {key for r in receipts for key in r["accepted"]}
    for n in range(1, len(meta["waves"]) + 1):
        _, items, _ = wave_data(cfg, code, n)
        answers = decisions(path, n, items)
        held = set(held_answers(path, n, answers)) - done
        pending = (set(items) - set(answers) - done) | held
        ready = [k for k, v in answers.items() if v["action"] == "accept" and k not in done | held]
        if pending or ready:
            return dict(plan=code, wave=n, pending=len(pending), ready=len(ready), held=len(held),
                        action="apply" if ready else "review", applied=len(done))
    return dict(plan=code, action="complete", applied=len(done))


def review(cfg, code, number=None, answers_file=None, export=False, worker=False):
    if not number:
        status = resume(cfg, code)
        if status["action"] == "complete":
            return status
        number = status["wave"]
    path, items, baseline = wave_data(cfg, code, number)
    answers = decisions(path, number, items)
    with open_workspace_readonly(cfg.workspace_db_path) as conn:
        done = {k for r in committed(conn, code) for k in r["accepted"]}
    held = held_answers(path, number, answers)
    remaining = {k: v for k, v in items.items() if k not in done and (k not in answers or k in held)}
    if export:
        # No automatic dispatch. Only confirmed machine-owned pairs leave the private review queue.
        work = [dict(candidate=k, jp=i["jp"], old=i["old"], category=i["kind"])
                for k, i in remaining.items() if not i["locks"] and i["origin"] in
                {"worker_agent", "worker_github", "worker_zip", "mimi_repair"}]
        file = safe_path(path, f"worker-{number}.json")
        _atomic_write_json(file, dict(plan=code, wave=number, items=work))
        return dict(local_file=str(file), candidates=len(work), external_calls=0,
                    estimated_batches=int(bool(work)), characters=len(canonical(work)))
    proposed = {}
    if answers_file:
        packet = read(Path(answers_file))
        if packet["plan"] != code or packet["wave"] != number or not isinstance(packet["items"], list):
            raise ValueError("Unbound review packet")
        for row in packet["items"]:
            key = row["candidate"]
            if key in proposed or key not in items or key in done:
                raise ValueError("Duplicate, committed or unknown candidate")
            proposed[key] = row
        if worker:
            if any(items[k]["locks"] for k in proposed):
                raise ValueError("Worker cannot review protected translations")
            _atomic_write_json(path / f"proposals-{number}.json", packet)
            return dict(saved=len(proposed), approved=0, action="local review required")
    else:
        saved = safe_path(path, f"proposals-{number}.json")
        if saved.exists():
            packet = read(saved)
            if packet["plan"] == code and packet["wave"] == number:
                proposed = {v["candidate"]: v for v in packet["items"]}
    rejected = {}

    def record(k, row):
        item = items[k]
        action = row.get("action")
        if action not in {"accept", "keep", "note"} or (action == "accept" and item["locks"]):
            rejected[k] = "invalid action or protected"
            return
        if action == "accept" and (not isinstance(row.get("en"), str) or not row["en"].strip()
                                   or row["en"] == item["old"]):
            rejected[k] = "empty or unchanged"
            return
        answers[k] = row
        _atomic_write_json(path / f"review-{number}.json", dict(
            plan=code, wave=number, answers=answers, sha=digest([code, number, answers])))

    if answers_file:
        for key, row in proposed.items():
            record(key, row)
    else:
        for key, item in remaining.items():
            suggestion = proposed.get(key, {}).get("en") or item["suggestion"]
            print(f"\n{item['id']}  |  {item['target']}  |  {item['status']} ({item['origin'] or 'unknown'})")
            print(f"Japanese: {item['jp']}\nCurrent English: {item['old'] or '(empty)'}")
            if held.get(key):
                print(f"Held: {held[key]}")
            if item["locks"]:
                print(f"Protected (review only): {', '.join(item['locks'])}")
            elif suggestion:
                print(f"Suggested English: {suggestion}")
            options = "[K] Keep  [N] Note  [D] Details  [Enter] Save and return"
            if not item["locks"]:
                options += "  [E] Edit" + ("  [A] Accept suggestion" if suggestion else "")
            choice = input(options + " > ").strip().lower()
            if choice == "d":
                print(canonical(item))
                choice = input("Decision [K/N/E/A] or Enter to return: ").strip().lower()
            if choice in ("", "q"):
                break
            if (choice == "e" or (choice == "a" and suggestion)) and not item["locks"]:
                value = suggestion if choice == "a" else input("Reviewed English > ")
                row = dict(action="accept", en=value)
                if item["kind"] == "skill" and item["context"].get("clause_en"):
                    row["clauses"] = [
                        input(f"Clause {i} [{old}] (Enter keeps it): ").strip() or old
                        for i, old in enumerate(item["context"]["clause_en"], 1)
                    ]
                record(key, row)
            elif choice in ("n", "k"):
                record(key, dict(action="note", note=input("Local note > ")) if choice == "n"
                       else dict(action="keep"))
    if rejected:
        _atomic_write_json(path / f"rejected-{number}.json", rejected)
    remember(cfg, code, number, items, answers, baseline["dependencies"])
    pending = ((set(items) - set(answers)) | set(held_answers(path, number, answers))) - done
    return dict(plan=code, wave=number, recorded=len(answers), rejected=rejected,
                pending=len(pending), review_sha=digest([code, number, answers]))
