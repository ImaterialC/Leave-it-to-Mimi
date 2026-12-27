"""Build worker archives and verify bounded return archives without extracting them."""

import io
import re
import stat
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from .protocol import (
    ID_PATTERN,
    MAX_MEMBERS,
    MAX_RESPONSE,
    MAX_TOTAL,
    atomic,
    check_response,
    decode,
    digest,
    identifier,
    read,
    response_name,
    safe_path,
)

MAX_INBOX_BYTES = 256 * 1024 * 1024
MEMBER = re.compile(rf"(?:RETURN\.json|responses/|responses/({ID_PATTERN})\.response\.json)")


def publish(directory, workers):
    output = directory / "out"
    artifacts = {}
    for folder, job, _ in workers:
        if len(job["packs"]) + 3 > MAX_MEMBERS:
            raise ValueError("ZIP assignment exceeds the member ceiling")
        rules_name = job["rules_path"]
        contents = {
            rules_name: read(safe_path(folder, rules_name)),
            "ASSIGNMENT.json": read(folder / "ASSIGNMENT.json"),
            "check_bundle.py": read(folder / "helper.py"),
        }
        for spec in job["packs"]:
            contents[spec["input_path"]] = read(folder / spec["input_path"])
        if sum(map(len, contents.values())) > MAX_TOTAL:
            raise ValueError("ZIP assignment exceeds the expanded byte ceiling")
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            for name, raw in sorted(contents.items()):
                member = ZipInfo(name)
                member.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(member, raw)
        path = output / f"worker_{job['worker_id'][1:]}.zip"
        raw = stream.getvalue()
        if path.exists() and read(path, MAX_TOTAL + 1024 * 1024) != raw:
            raise ValueError(f"Frozen ZIP changed: {path.name}")
        if not path.exists():
            atomic(path, raw, sync=False)
        artifacts[job["worker_id"]] = path.name
    return artifacts


def inspect_archive(raw, run, workers):
    with ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ValueError("Too many ZIP members")
        envelopes = [info for info in infos if info.filename.casefold() == "return.json"]
        if len(envelopes) != 1:
            raise ValueError("Repack the return with one root RETURN.json")
        envelope = decode(read_member(archive, envelopes[0], 32768))
        if type(envelope) is not dict or type(envelope.get("run_id")) is not str:
            raise ValueError("Malformed return envelope")
        if envelope["run_id"] != run:
            return None
        worker = envelope.get("worker_id")
        if worker not in workers or workers[worker][0]["return"] != envelope:
            raise ValueError("Return envelope does not identify an assigned worker")
        expected = {response_name(packet): packet for packet in workers[worker][1]}
        seen, candidates = set(), {}
        expanded = 0
        for info in infos:
            name = info.orig_filename
            match = MEMBER.fullmatch(name)
            if not match or name.casefold() in seen:
                raise ValueError("Unsafe, duplicate or unexpected archive member")
            if match.group(1) is not None:
                identifier(match.group(1), label="workpack_id")
            seen.add(name.casefold())
            mode = stat.S_IFMT(info.external_attr >> 16)
            if name == "responses/":
                if info.file_size or mode not in (0, stat.S_IFDIR) or info.flag_bits & 1:
                    raise ValueError("Invalid responses directory member")
                continue
            if name != "RETURN.json" and name not in expected:
                raise ValueError("Response path is outside the assignment")
            data = read_member(archive, info, MAX_RESPONSE)
            expanded += len(data)
            if expanded > MAX_TOTAL:
                raise ValueError("Return expanded size exceeds the ceiling")
            if name in expected:
                packet = expected.pop(name)
                candidates[packet["workpack_id"]] = (data, check_response(data, packet))
        if expected:
            raise ValueError("ZIP return is missing assigned response files")
        return worker, candidates


def read_member(archive, info, ceiling):
    mode = stat.S_IFMT(info.external_attr >> 16)
    if (
        mode not in (0, stat.S_IFREG) or info.flag_bits & 1 or info.file_size > ceiling
        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
        or info.file_size > max(info.compress_size, 1) * 1000
    ):
        raise ValueError("Unsafe ZIP member encoding, type or size")
    with archive.open(info) as source:
        raw = source.read(info.file_size + 1)
    if len(raw) != info.file_size or len(raw) > ceiling:
        raise ValueError("ZIP member size differs from the declaration")
    return raw


def observe(base, run, assignments):
    workers = {job["worker_id"]: (job, packets) for _, job, packets in assignments}
    inbox = safe_path(base, "inbox")
    candidates, archives, ignored, diagnostics = {}, [], 0, []
    budget = expanded_budget = MAX_INBOX_BYTES
    for folder in (inbox, safe_path(inbox, run)):
        if not folder.exists():
            continue
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() != ".zip":
                continue
            try:
                size = path.lstat().st_size
                budget -= size
                if budget < 0:
                    raise ValueError("Inbox scan byte budget exhausted")
                raw = read(path, MAX_TOTAL + 1024 * 1024)
            except (OSError, ValueError) as exc:
                if budget < 0 or folder != inbox and "File changed while reading" not in str(exc):
                    raise ValueError(f"{path.name}: {exc}") from exc
                diagnostics.append(f"{path.name}: {exc}")
                continue
            try:
                inspected = inspect_archive(raw, run, workers)
            except (BadZipFile, RuntimeError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
                # An archive that identifies this run must be repaired before any import.
                try:
                    with ZipFile(io.BytesIO(raw)) as archive:
                        envelopes = [
                            decode(read_member(archive, info, 32768))
                            for info in archive.infolist()[:MAX_MEMBERS]
                            if info.filename.casefold() == "return.json"
                        ]
                except (BadZipFile, OSError, RuntimeError, ValueError, KeyError):
                    envelopes = []
                if folder != inbox or any(isinstance(e, dict) and e.get("run_id") == run for e in envelopes):
                    raise ValueError(f"{path.name}: {exc}") from exc
                diagnostics.append(f"{path.name}: unidentifiable return, kept in inbox")
                continue
            if inspected is None:
                ignored += 1
                continue
            worker, replies = inspected
            expanded_budget -= sum(len(data) for data, _ in replies.values())
            if expanded_budget < 0:
                raise ValueError("Expanded inbox scan byte budget exhausted")
            sha = digest(raw)
            archives.append((path, sha, sorted(replies)))
            for pack, (data, obj) in replies.items():
                candidates.setdefault(pack, []).append((data, obj, {
                    "worker_id": worker, "archive_sha256": sha,
                }))
    return candidates, archives, ignored, diagnostics


def prompt(
    run,
    worker,
    zip_name,
    inbox_dir=None,
    *,
    rules_name="README_WORKER.md",
    has_github_lane=False,
    publication_sha=None,
    pack_count=0,
    has_skills=False,
    github_root=None,
):
    returned = f"{run}_{worker}_responses.zip"
    skill_note = (
        ' For skill_effects packs, return {"id":"<ID>","clause_en":["..."]} '
        "(ordered clauses — check_bundle.py / Mimi assembles Cast time, bullets, and DB metrics)."
        if has_skills
        else ""
    )
    gh_root = github_root or f"runs/{run}"
    remote_note = (
        f" If you also have GitHub write access to ImaterialC/Mimi, you may alternatively commit only "
        f"{gh_root}/responses/{worker}/<pack>.response.json to branch worker/{run}/{worker}"
        + (f" at {publication_sha}" if publication_sha else "")
        + " and open one PR to main instead of returning a ZIP."
        if has_github_lane
        else ""
    )
    inbox_hint = f" (drop into {inbox_dir})" if inbox_dir else ""
    count_hint = f"{pack_count} assigned pack(s)" if pack_count else "every assigned pack"
    return (
        f"MODE: TRANSLATION ONLY. Do NOT write code or scripts to generate translations. "
        f"Open {zip_name}. Read {rules_name} and ASSIGNMENT.json. Translate {count_hint}. "
        f"Save responses/<pack>.response.json for each.{skill_note} "
        f"Run python check_bundle.py responses --out {returned} (runs built-in self-audit). "
        f"Fix any reported errors. Return only {returned}{inbox_hint}, including RETURN.json and assigned responses."
        f"{remote_note} "
        "If you cannot finish, report what is missing."
    )


def archive_consumed(base, run, archives, receipts):
    inbox = safe_path(base, "inbox")
    pending = []
    for path, sha, packs in archives:
        if not set(packs) <= receipts.keys():
            continue
        try:
            if digest(read(path, MAX_TOTAL + 1024 * 1024)) != sha:
                raise ValueError("Archive changed after inspection")
            target = safe_path(inbox, "processed", run, sha + ".zip")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if digest(read(target, MAX_TOTAL + 1024 * 1024)) != sha:
                    raise ValueError("Processed archive digest conflict")
                path.unlink()
            else:
                path.rename(target)
        except (OSError, ValueError) as exc:
            pending.append(f"{path.name}: {exc}")
    return pending
