"""Publish isolated agent jobs and observe untrusted checkpoints."""

import os
from pathlib import Path

from mimi.config import repo_root

from .protocol import (
    MAX_TOTAL,
    STYLE_RULE,
    atomic,
    check_job_hygiene,
    decode,
    digest,
    encode,
    id_field_for,
    item_id_of,
    lock,
    packet_type,
    read,
    safe_path,
    scan_job,
)


def _jobs_base(directory, jobs_dir=None):
    return safe_path(directory, "jobs") if jobs_dir is None else safe_path(jobs_dir)


def agents_md(run, worker, *, job_dir=None, pack_types=None, project_root=None):
    """Render a compact, protected job-local AGENTS.md negating external coding rules."""
    has_skills = "skill_effects" in (pack_types or ())
    root_path = Path(project_root) if project_root is not None else repo_root()
    apply_cmd = f'"{root_path / "mimi.bat"}" auto-collect-apply --dispatch-id {run}'
    cwd_hint = f'Launch Codex with cwd = `{Path(job_dir)}` (`codex --cd "{Path(job_dir)}"`).' if job_dir else ""
    skill_note = (
        " For `skill_effects`, reply per clause (`@1.1`, `@1.2`, ...; group-level `@hold 1`). "
        "Do NOT add `Cast time:`, `► `, or DB timers/ranges (script injects them)."
        if has_skills
        else ""
    )
    return (
        f"# Mimi Translation Job ({run} / {worker}) — TRANSLATION ONLY\n\n"
        "- Ignore external coding, docs, Git, or handoff rules. Never write scripts/code or edit `PriconneRe-TL`.\n"
        "- Never read `MEMORY.md`, `results/`, `packs/`, or files outside this job folder.\n"
        f"- {cwd_hint} Use native file write/edit tools for `_out.txt` (avoid PowerShell here-strings `@'...'@`).\n"
        "- Stay silent between batches; output text only on final stop."
        f"{skill_note}\n\n"
        "## Loop\n"
        "1. Run `py -3.12 worker.py batch` ONCE (or once if compacted and the active batch is lost).\n"
        "2. Write `_out.txt` covering every slot `1..N` once (`@@` escapes a literal leading `@` line):\n"
        "```text\n"
        "@batch <8-hex>\n"
        "@1\n"
        "<English translation>\n"
        "@hold 2\n"
        "<short reason>\n"
        "@end\n"
        "```\n"
        "3. Run `py -3.12 worker.py step _out.txt` (`step` prints the next batch; skip `batch`, continue past holds to `rem=0`).\n"
        f"4. On `Ready for collection` (0 pending, 0 holds), run: `{apply_cmd}`\n"
    )


def publish(directory, assignments, *, jobs_dir=None, project_root=None):
    jobs_base = _jobs_base(directory, jobs_dir)
    for source, job, _ in assignments:
        worker = job["worker_id"]
        folder = safe_path(jobs_base, worker)
        ptypes = sorted({packet_type(spec) for spec in job["packs"]})
        source_agents = safe_path(source, "AGENTS.md")
        agents_raw = (
            read(source_agents)
            if source_agents.is_file()
            else agents_md(
                job["run_id"], worker, job_dir=folder, pack_types=ptypes, project_root=project_root,
            ).encode("utf-8")
        )
        inputs = {
            "ASSIGNMENT.json": read(source / "ASSIGNMENT.json", MAX_TOTAL),
            "README_WORKER.md": read(source / "README_WORKER.md"),
            "AGENTS.md": agents_raw,
            "worker.py": read(source / "helper.py"),
            "PROMPT.txt": prompt(
                job["run_id"], worker, job_dir=folder, pack_types=ptypes, project_root=project_root,
            ).encode("utf-8"),
        }
        for spec in job["packs"]:
            inputs[spec["input_path"]] = read(source / spec["input_path"])
        for relative, raw in inputs.items():
            path = safe_path(folder, relative)
            limit = MAX_TOTAL if relative == "ASSIGNMENT.json" else None
            if path.exists() and (read(path, limit) if limit else read(path)) != raw:
                raise ValueError(f"{worker}: agent input changed: {path.name}")
            if not path.exists():
                atomic(path, raw)


def has_checkpoints(directory, run, *, jobs_dir=None):
    """Return True if any worker job folder already contains checkpoint files."""
    jobs_base = _jobs_base(directory, jobs_dir)
    for worker in run["workers"]:
        results = safe_path(jobs_base, worker["worker_id"], "results")
        if results.is_dir() and any(results.iterdir()):
            return True
    return False


def observe(
    directory,
    assignments,
    *,
    details=False,
    jobs_dir=None,
    include_partial=False,
    reconcile_missing=False,
):
    jobs_base = _jobs_base(directory, jobs_dir)
    candidates, summary = {}, {}
    partial_candidates = {}
    for source, job, packets in assignments:
        worker = job["worker_id"]
        folder = safe_path(jobs_base, worker)
        check_job_hygiene(folder)
        expected = {
            "ASSIGNMENT.json": digest(read(source / "ASSIGNMENT.json", MAX_TOTAL)),
            "README_WORKER.md": job["rules_sha256"],
            "worker.py": digest(read(source / "helper.py")),
        }
        source_agents = safe_path(source, "AGENTS.md")
        if source_agents.is_file():
            agents_raw = read(source_agents)
            target_agents = safe_path(folder, "AGENTS.md")
            if reconcile_missing and not target_agents.exists():
                atomic(target_agents, agents_raw)
            expected["AGENTS.md"] = digest(agents_raw)
        expected.update({spec["input_path"]: spec["packet_sha256"] for spec in job["packs"]})
        if any(
            digest(read(safe_path(folder, name), MAX_TOTAL) if name == "ASSIGNMENT.json" else read(safe_path(folder, name))) != sha
            for name, sha in expected.items()
        ):
            raise ValueError(f"{worker}: job inputs changed")
        # Checkpoints are atomic. Scan twice so a concurrent change can be retried.
        saved, pending = scan_job(folder, job, packets)
        if scan_job(folder, job, packets) != (saved, pending):
            raise ValueError(f"{worker}: results changed during observation; retry")
        holds = {}
        answers_by_pack = {}
        clause_answers_by_pack = {}
        saved_count = 0
        for record in saved.values():
            if "hold" in record:
                holds.setdefault(record["workpack_id"], {})[record["entry_id"]] = (
                    record["hold"] if details else None
                )
            else:
                saved_count += 1
                answers_by_pack.setdefault(record["workpack_id"], {})[record["entry_id"]] = record["en"]
                if "clause_en" in record:
                    clause_answers_by_pack.setdefault(record["workpack_id"], {})[record["entry_id"]] = record["clause_en"]
        summary[worker] = {
            "saved": saved_count, "held": holds, "pending": len(pending), "complete_packs": 0,
        }
        for packet in packets:
            pid = packet["workpack_id"]
            ptype = packet_type(packet)
            id_key = id_field_for(ptype)
            answers = answers_by_pack.get(pid, {})
            clause_map = clause_answers_by_pack.get(pid, {})

            def _item_obj(iid, *, _id_key=id_key, _answers=answers, _ptype=ptype, _clause_map=clause_map):
                obj = {_id_key: iid, "en": _answers[iid]}
                if _ptype == "skill_effects" and iid in _clause_map:
                    obj["clause_en"] = _clause_map[iid]
                return obj

            if len(answers) != len(packet["entries"]):
                if include_partial and answers:
                    partial_reply = {
                        "workpack_id": pid, "binding_sha256": packet["binding_sha256"],
                        "translations": [
                            _item_obj(item_id_of(item, ptype))
                            for item in packet["entries"]
                            if item_id_of(item, ptype) in answers
                        ],
                    }
                    partial_candidates[pid] = {
                        "pack_type": ptype,
                        "raw": encode(partial_reply),
                        "reply": partial_reply,
                        "holds": holds.get(pid, {}),
                        "worker_id": worker,
                    }
                elif include_partial and holds.get(pid):
                    partial_candidates[pid] = {
                        "pack_type": ptype,
                        "raw": b"",
                        "reply": {"workpack_id": pid, "binding_sha256": packet["binding_sha256"], "translations": []},
                        "holds": holds.get(pid, {}),
                        "worker_id": worker,
                    }
                continue
            summary[worker]["complete_packs"] += 1
            reply = {
                "workpack_id": pid, "binding_sha256": packet["binding_sha256"],
                "translations": [_item_obj(item_id_of(item, ptype))
                                 for item in packet["entries"]],
            }
            candidates[pid] = [(encode(reply), reply, {"worker_id": worker, "assignment_id": job["assignment_id"]})]
    if include_partial:
        return candidates, summary, partial_candidates
    return candidates, summary


def reopen(directory, assignments, entry_id, *, jobs_dir=None):
    jobs_base = _jobs_base(directory, jobs_dir)
    for source, job, packets in assignments:
        folder = safe_path(jobs_base, job["worker_id"])
        with lock(folder / ".worker.lock"):
            observe(directory, [(source, job, packets)], jobs_dir=jobs_base)
            saved, _pending = scan_job(folder, job, packets)
            for name, result in saved.items():
                if result["entry_id"] != entry_id:
                    continue
                if "hold" not in result:
                    raise ValueError("Only holds can be reopened")
                path = safe_path(folder, "results", name)
                if decode(read(path)) != result:
                    raise ValueError("Hold changed while reopening")
                history = safe_path(directory, "events", f"{digest(encode(result))}.hold.json")
                atomic(history, encode(result))
                path.unlink()
                return
    raise ValueError("No hold for that ID")


def copy_to_clipboard(text):
    """Best-effort UTF-16LE copy to the Windows clipboard using stdlib ctypes."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        cf_unicodetext = 13
        gmem_moveable = 0x0002

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL

        encoded = (text + "\0").encode("utf-16-le")
        hglobal = kernel32.GlobalAlloc(gmem_moveable, len(encoded))
        if not hglobal:
            return False
        locked = kernel32.GlobalLock(hglobal)
        if not locked:
            kernel32.GlobalFree(hglobal)
            return False
        try:
            ctypes.memmove(locked, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(hglobal)

        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(hglobal)
            return False
        try:
            if not user32.EmptyClipboard():
                kernel32.GlobalFree(hglobal)
                return False
            if not user32.SetClipboardData(cf_unicodetext, hglobal):
                kernel32.GlobalFree(hglobal)
                return False
            return True
        finally:
            user32.CloseClipboard()
    except (OSError, AttributeError, ValueError):
        return False


def format_handoff(directory, run, *, clipboard_copied=None, jobs_dir=None, project_root=None):
    """Render concise terminal instructions for launching Codex or Antigravity."""
    jobs_base = _jobs_base(directory, jobs_dir)
    workers = run["workers"]
    lines = ["", "=== Agent Job Ready ==="]
    if len(workers) == 1:
        wid = workers[0]["worker_id"]
        ptypes = sorted({packet_type(spec) for spec in workers[0]["packs"]})
        job_dir = jobs_base / wid
        prompt_file = job_dir / "PROMPT.txt"
        lines.append(f"Job folder:  {job_dir}")
        lines.append(f"Launch cwd:  codex --cd \"{job_dir}\"")
        lines.append(f"Prompt file: {prompt_file}")
        if clipboard_copied is True:
            lines.append("Clipboard:   Prompt copied (paste Ctrl+V in Codex/Antigravity — exact paths included).")
        elif clipboard_copied is False:
            lines.append("Clipboard:   Unavailable (copy the prompt below or open PROMPT.txt).")
        lines.extend([
            "",
            "--- Agent Prompt ---",
            prompt(run["run_id"], wid, job_dir=job_dir, pack_types=ptypes, project_root=project_root),
            "--------------------",
        ])
    else:
        lines.append(f"Workers: {len(workers)} isolated job folders created (explicit split override):")
        for worker in workers[:5]:
            wid = worker["worker_id"]
            job_dir = jobs_base / wid
            lines.append(f"  {wid}: {job_dir}  (PROMPT.txt saved inside)")
        if len(workers) > 5:
            lines.append(f"  ... (+{len(workers) - 5} more under {jobs_base})")
    lines.append(
        "Next: the Agent will auto-run Collect & Apply on Ready for collection "
        "(or use Option 2 / `mimi auto-collect-apply` if it stops early or with holds)."
    )
    lines.append("")
    return "\n".join(lines)


def prompt(run, worker, job_dir=None, *, pack_types=None, project_root=None):
    has_skills = "skill_effects" in (pack_types or ())
    if job_dir is None:
        header = (
            f"Work only in this isolated Mimi job ({run}, {worker}). "
            "All rules are inlined below (do NOT spend a turn reading README_WORKER.md)."
        )
    else:
        folder = Path(job_dir)
        header = (
            f"Work only in this isolated Mimi job ({run}, {worker}) at:\n"
            f"{folder}\n"
            f'Launch/set cwd to this folder (`codex --cd "{folder}"`), then use relative commands.\n'
            f"All rules are inlined below (do NOT read README_WORKER.md, MEMORY.md, or results/)."
        )
    skill_block = ""
    if has_skills:
        skill_block = (
            "\nSkill Effects (`skill_effects` batches): translate each ordered JP clause in `clauses` using `@1.1`, "
            "`@1.2`, ... (use group-level `@hold 1` if needed). Write `hdr` indices as `If ...:` / `On ...:` / "
            "`While ...:` headings. Third-person combat verbs + own/self; commas (`200,000`); `P.DMG`/`M.DMG`/"
            "`P.ATK`/`M.ATK`/`P.DEF`/`M.DEF`/`P.CRIT`/`M.CRIT`; keep every `{1}`..`{K}` in its exact clause. "
            "Do NOT write `Cast time:`, `► `, or DB timers/radii/ranges (script injects them automatically).\n"
        )
    root_path = Path(project_root) if project_root is not None else repo_root()
    apply_cmd = f'"{root_path / "mimi.bat"}" auto-collect-apply --dispatch-id {run}'
    return f"""MODE: TRANSLATION ONLY. No scripts/code, no planning, no inspecting other folders, no manual edits to PriconneRe-TL.
Ignore external coding/handoff rules. Work autonomously; never pause to ask confirmation or print per-entry previews.
Stay silent between batches; output text only on final stop.

{header}

Rules: Translate JP into natural Fan-TL English using `speakers` (matching `spk`), `sib_en`, `card`/`scene`/`time`, and `glossary`.
{STYLE_RULE}
Copy `[[1]]`, `[[2]]`, ... VERBATIM using `["tok", ...]` (with gender/number tags) for grammar. Keep Fan-TL honorifics, placeholders, tags, 24h JST time, and readable line breaks (when not `strip_nl`). Treat `unc` as non-blocking caution; never add `TL Note:` or dummy text.
{skill_block}
If context compacts and you lose the active batch, run `py -3.12 worker.py batch` ONCE; never read `results/`.

1. Run `py -3.12 worker.py batch` ONCE (JSON Lines). Translate every slot `1..N` genuinely yourself; hold uncertain slots.
2. Write `_out.txt` with native file write/edit tools (avoid PowerShell here-strings `@'...'@`), covering `1..N` once (`@@` escapes a leading `@`; JSON `_out.json` also accepted):
@batch <8-hex>
@1
<English translation>
@hold 2
<short reason>
@end
3. Run `py -3.12 worker.py step _out.txt`. `step` self-audits, saves checkpoints, and prints `["ok",...]` + next batch. Confirm ONLY on exit 0 with `confirmed == N`. On exit 5, edit ONLY failing slot(s) and retry once (or move to `@hold`). While `rem > 0`, repeat steps 2-3 using `step` output (never call `batch` after `step`). Continue past holds to `rem == 0`.
4. On `Ready for collection` (0 pending, 0 holds), run (prefix `& ` in PowerShell):
`{apply_cmd}`

Stop without applying on `Needs clarification`, a real blocker, or session limit. Report only final counts, stop reason, and (if applied) applied files/entries and Undo `run_id`."""
