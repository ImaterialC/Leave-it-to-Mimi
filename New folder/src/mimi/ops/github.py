"""Fixed private board publication and merged-PR intake."""

import ctypes
import os
import re
from base64 import b64decode
from ctypes import wintypes
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .protocol import MAX_RESPONSE, check_response, decode, digest, encode, identifier, read

REPO = "ImaterialC/Mimi"
API = "https://api.github.com/repos/" + REPO
MARKER = "MIMI_WORKER_BOARD.json"
GIT_ID = re.compile(r"[a-f0-9]{40}")
ENDPOINT = re.compile(
    r"(?:/git/(?:ref/heads/main|refs/heads/main|commits(?:/[a-f0-9]{40})?|"
    r"trees(?:/[a-f0-9]{40})?|blobs/[a-f0-9]{40})|"
    r"/pulls(?:/\d+(?:/files)?)?|/compare/[a-f0-9]{40}\.\.\.[a-f0-9]{40})?"
)


class BoardError(ValueError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def credential(name):
    if os.name != "nt" or not name:
        raise BoardError("Set a dedicated Windows Credential Manager credential name")

    class Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
        ]

    advapi = ctypes.WinDLL("Advapi32", use_last_error=True)
    ptr = ctypes.POINTER(Credential)()
    advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(type(ptr))]
    advapi.CredReadW.restype = wintypes.BOOL
    advapi.CredFree.argtypes = [ctypes.c_void_p]
    advapi.CredFree.restype = None
    if not advapi.CredReadW(name, 1, 0, ctypes.byref(ptr)):
        raise BoardError("Board credential is unavailable")
    try:
        blob = ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize)
        try:
            token = blob.decode("ascii")
            if "\x00" in token:
                token = blob.decode("utf-16le")
        except UnicodeError:
            raise BoardError("Board credential encoding is invalid") from None
        token = token.rstrip("\x00")
        if not re.fullmatch(r"[A-Za-z0-9_]{20,300}", token):
            raise BoardError("Board credential format is invalid")
        return token
    finally:
        advapi.CredFree(ptr)


def git_id(value):
    if type(value) is not str or not GIT_ID.fullmatch(value):
        raise BoardError("Invalid Git object identity")
    return value


class Board:
    def __init__(self, name):
        self._token = credential(name)
        self._http = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, endpoint="", *, query=None, method="GET", data=None):
        if not ENDPOINT.fullmatch(endpoint):
            raise BoardError("Endpoint is outside the worker-board allowlist")
        url = API + endpoint + ("?" + urlencode(query) if query else "")
        request = Request(url, data=None if data is None else encode(data), method=method)
        request.add_header("Authorization", "Bearer " + self._token)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        try:
            with self._http.open(request, timeout=15) as response:
                raw = response.read(24 * 1024 * 1024 + 1)
        except HTTPError as exc:
            exc.close()
            raise BoardError(f"Board API refused {method} ({exc.code})", exc.code) from None
        except (URLError, TimeoutError, OSError):
            raise BoardError(f"Board API unavailable during {method}") from None
        if len(raw) > 24 * 1024 * 1024:
            raise BoardError("Board API response exceeds limit")
        return decode(raw)

    def identity(self, pinned=None):
        repo = self.request()
        if (
            repo.get("full_name") != REPO or repo.get("private") is not True
            or repo.get("visibility") != "private" or repo.get("archived") is not False
            or repo.get("default_branch") != "main" or type(repo.get("id")) is not int
            or pinned is not None and repo["id"] != pinned["repo_id"]
        ):
            raise BoardError("Board is not the enrolled private repository on main")
        return repo["id"]

    def head(self):
        return git_id(self.request("/git/ref/heads/main")["object"]["sha"])

    def commit_tree(self, sha):
        return git_id(self.request("/git/commits/" + git_id(sha))["tree"]["sha"])

    def tree(self, sha):
        obj = self.request("/git/trees/" + git_id(sha))
        if obj["truncated"]:
            raise BoardError("Incomplete board tree")
        rows = obj["tree"]
        result = {row["path"]: row for row in rows}
        if len(result) != len(rows) or len({key.casefold() for key in result}) != len(rows):
            raise BoardError("Colliding board tree paths")
        return result

    def blob(self, row, limit=MAX_RESPONSE):
        if row["mode"] != "100644" or row["type"] != "blob" or row["size"] > limit:
            raise BoardError("Unexpected board blob mode or size")
        blob = self.request("/git/blobs/" + git_id(row["sha"]))
        if blob["encoding"] != "base64":
            raise BoardError("Unknown board blob encoding")
        raw = b64decode("".join(blob["content"].split()), validate=True)
        if len(raw) != row["size"] or len(raw) > limit:
            raise BoardError("Board blob size mismatch")
        return raw

    def path(self, tree, *parts):
        for part in parts[:-1]:
            row = tree.get(part)
            if row is None:
                return None
            if row["mode"] != "040000" or row["type"] != "tree":
                raise BoardError("Unexpected board subtree type")
            tree = self.tree(row["sha"])
        return tree.get(parts[-1])

    def walk(self, row, *, depth=0):
        if row["type"] != "tree" or row["mode"] != "040000" or depth > 4:
            raise BoardError("Unexpected response tree shape")
        entries = {}
        for name, child in self.tree(row["sha"]).items():
            if child["type"] == "tree":
                entries.update({f"{name}/{key}": value for key, value in self.walk(child, depth=depth + 1).items()})
            else:
                entries[name] = child
            if len(entries) > 4000:
                raise BoardError("Run exceeds board file limit")
        return entries

    def verify(self, pinned=None):
        repo_id = self.identity(pinned)
        head = self.head()
        sha = self.commit_tree(head)
        tree = self.tree(sha)
        if not {"README.md", MARKER} <= tree.keys() or set(tree) - {"README.md", MARKER, "runs"}:
            raise BoardError("Board root requires a reviewed README, marker and optional runs directory")
        if "runs" in tree and (tree["runs"]["type"], tree["runs"]["mode"]) != ("tree", "040000"):
            raise BoardError("Board runs must be a regular directory")
        marker = self.blob(tree[MARKER], 32768)
        if decode(marker) != {"protocol": "mimi-worker-board", "version": 1}:
            raise BoardError("Board marker content is invalid")
        identity = {"repo_id": repo_id, "marker_sha256": digest(marker),
                    "readme_sha256": digest(self.blob(tree["README.md"], 32768))}
        if pinned is not None and identity != pinned:
            raise BoardError("Board enrollment pins changed")
        return identity, head, sha, tree

    def publish(self, manifest, workers, attempts, remember):
        run = identifier(manifest["run_id"], label="run_id")
        files = public_inputs(workers)
        if len(files) > 3000:
            raise BoardError("Run exceeds board file limit")
        for _attempt in range(2):
            _, parent, tree_sha, tree = self.verify(manifest["board"])
            existing = self.path(tree, "runs", run)
            if existing is not None:
                verify_inputs(self, existing, files, allow_responses=True)
                for commit in attempts:
                    if self.ancestor(commit, parent):
                        published = self.path(self.tree(self.commit_tree(commit)), "runs", run)
                        if published is not None:
                            verify_inputs(self, published, files, allow_responses=False)
                            return commit
                raise BoardError("Run exists without a recorded publication commit")
            original_tree = tree_sha
            entries = []
            size = 0
            for rel, raw in files.items():
                entry = {"path": f"runs/{run}/{rel}", "mode": "100644", "type": "blob",
                         "content": raw.decode("utf-8")}
                nbytes = len(encode(entry))
                if nbytes > 4 * 1024 * 1024:
                    raise BoardError("A workpack exceeds the board request limit")
                if entries and size + nbytes > 4 * 1024 * 1024:
                    tree_sha = git_id(self.request("/git/trees", method="POST",
                                                   data={"base_tree": tree_sha, "tree": entries})["sha"])
                    entries, size = [], 0
                entries.append(entry)
                size += nbytes
            if entries:
                tree_sha = git_id(self.request("/git/trees", method="POST",
                                               data={"base_tree": tree_sha, "tree": entries})["sha"])
            commit = git_id(self.request("/git/commits", method="POST", data={
                "message": f"Publish worker run {run}", "parents": [parent], "tree": tree_sha,
            })["sha"])
            _, now, current_tree, _ = self.verify(manifest["board"])
            if now != parent or current_tree != original_tree:
                continue
            remember(commit)
            try:
                self.request("/git/refs/heads/main", method="PATCH", data={"sha": commit, "force": False})
            except BoardError as exc:
                if exc.status not in {None, 409, 422}:
                    raise
            _, landed, _, landed_tree = self.verify(manifest["board"])
            row = self.path(landed_tree, "runs", run)
            if row is not None:
                verify_inputs(self, row, files, allow_responses=True)
                if self.ancestor(commit, landed):
                    return commit
                raise BoardError("Run landed without the recorded publication commit")
        raise BoardError("Board head changed during publication; resume the prepared run")

    def ancestor(self, base, head):
        if base == head:
            return True
        comparison = self.request(f"/compare/{git_id(base)}...{git_id(head)}", query={"per_page": 1})
        return comparison["status"] in {"ahead", "identical"} and comparison["merge_base_commit"]["sha"] == base

    def pages(self, endpoint, params, maximum):
        for number in range(1, maximum + 1):
            page = self.request(endpoint, query=dict(params, page=number, per_page=100))
            if type(page) is not list or len(page) > 100:
                raise BoardError("Incomplete GitHub pagination")
            yield from page
            if len(page) < 100:
                return
        raise BoardError("GitHub pagination limit exceeded")

    def delivery_pr(self, branch, worker, repo_id):
        merged = []
        open_pr = None
        pulls = self.pages("/pulls", {"state": "all", "base": "main", "head": f"ImaterialC:{branch}"}, 10)
        for pull in pulls:
            number = pull["number"]
            if type(number) is not int or number <= 0 or pull["head"]["ref"] != branch:
                raise BoardError("Unexpected PR identity")
            full = self.request(f"/pulls/{number}")
            if (
                full["head"]["ref"] != branch or (full["head"].get("repo") or {}).get("id") != repo_id
                or full["base"]["ref"] != "main" or full["base"]["repo"]["id"] != repo_id
            ):
                raise BoardError(f"{worker}: PR repository or ref differs from assignment")
            if full.get("merged_at"):
                merged.append(full)
            elif full["state"] == "open":
                open_pr = number
        if len(merged) > 1:
            raise BoardError(f"{worker}: response files lack unique merged PR provenance")
        return (merged[0] if merged else None), open_pr

    def landed_pr(self, pr, base, head, root, expected, *, correction=False):
        number = pr["number"]
        merge = git_id(pr["merge_commit_sha"])
        tip = git_id(pr["head"]["sha"])
        if merge == base or not all((
            self.ancestor(merge, head), self.ancestor(base, tip), self.ancestor(base, merge),
        )):
            raise BoardError(f"PR #{number}: outside the pinned histories")
        if correction and (pr.get("merged_by") or {}).get("login", "").casefold() != "imaterialc":
            raise BoardError(f"PR #{number}: correction requires a maintainer merge")
        diff = list(self.pages(f"/pulls/{number}/files", {}, 31))
        names = {item["filename"] for item in diff}
        allowed = {f"{root}/{name}" for name in expected}
        expected_status = "modified" if correction else "added"
        if (
            not diff or len(diff) != pr["changed_files"] or len(names) != len(diff)
            or not names <= allowed or not correction and names != allowed
            or any(item["status"] != expected_status for item in diff)
        ):
            raise BoardError(f"PR #{number}: merged diff differs from the assignment")
        merge_tree = self.tree(self.commit_tree(merge))
        pr_tree = self.tree(self.commit_tree(tip))
        blobs = {}
        for name in names:
            parts = name.split("/")
            merged_blob = self.path(merge_tree, *parts)
            pr_blob = self.path(pr_tree, *parts)
            if not merged_blob or not pr_blob or (
                merged_blob["sha"], merged_blob["mode"]
            ) != (pr_blob["sha"], pr_blob["mode"]):
                raise BoardError(f"PR #{number}: merge and PR content disagree")
            blobs[name.removeprefix(root + "/")] = merged_blob
        return merge, blobs

    def observe(self, manifest, state, workers, *, target_worker_ids=None):
        run = identifier(manifest["run_id"], label="run_id")
        _, head, _, tree = self.verify(manifest["board"])
        published = git_id(state["publication_sha"])
        if not self.ancestor(published, head):
            raise BoardError("Published board commit is outside main history")
        row = self.path(tree, "runs", run)
        if row is None:
            raise BoardError("Published run is missing")
        landed = verify_inputs(self, row, public_inputs(workers), allow_responses=True)
        known_workers = {job["worker_id"] for _, job, _ in workers}
        if any(path.startswith("responses/") and path.split("/")[1] not in known_workers for path in landed):
            raise BoardError("Unexpected worker response directory")
        target_set = set(target_worker_ids) if target_worker_ids is not None else known_workers
        candidates, statuses = {}, {}
        for _, job, packets in workers:
            worker = job["worker_id"]
            if worker not in target_set:
                continue
            branch = f"worker/{run}/{worker}"
            prefix = f"responses/{worker}/"
            actual = {rel: blob for rel, blob in landed.items() if rel.startswith(prefix)}
            expected = {prefix + packet["workpack_id"] + ".response.json": packet for packet in packets}
            if set(actual) - set(expected):
                raise BoardError(f"{worker}: unexpected response paths")
            pr, open_pr = self.delivery_pr(branch, worker, manifest["board"]["repo_id"])
            if pr is None and not actual:
                statuses[worker] = (
                    {"delivery": "PR open", "pr": open_pr} if open_pr
                    else {"delivery": "Awaiting verified delivery"}
                )
                continue
            if pr is None:
                raise BoardError(f"{worker}: response files lack merged PR provenance")
            root = f"runs/{run}"
            merge, blobs = self.landed_pr(pr, published, head, root, expected)
            correction, correction_open = self.delivery_pr(
                branch + "-correction", worker, manifest["board"]["repo_id"],
            )
            fixes = {}
            corrected_merge = None
            if correction is not None:
                corrected_merge, fixes = self.landed_pr(correction, merge, head, root, expected, correction=True)
                blobs.update(fixes)
            for rel, packet in expected.items():
                blob = blobs[rel]
                if rel not in actual or (blob["sha"], blob["mode"]) != (actual[rel]["sha"], actual[rel]["mode"]):
                    raise BoardError(f"{worker}: main differs from the verified response at {rel}")
                raw = self.blob(actual[rel])
                fixed = rel in fixes
                number = correction["number"] if fixed else pr["number"]
                try:
                    reply = check_response(raw, packet)
                except (ValueError, KeyError, TypeError) as exc:
                    raise BoardError(f"PR #{number}, {rel}: {exc}") from exc
                candidates[packet["workpack_id"]] = [(raw, reply, {
                    "worker_id": worker, "main_sha": head, "pr": number, "correction": fixed,
                    "merge_sha": corrected_merge if fixed else merge,
                })]
            statuses[worker] = {
                "delivery": "Correction PR open" if correction_open else "Landed and verified",
                "pr": correction_open or (correction or pr)["number"], "complete_packs": len(expected),
            }
        return candidates, statuses


def public_inputs(workers):
    files = {}
    for folder, job, _ in workers:
        files["WORKER_RULES.md"] = read(folder / "WORKER_RULES.md")
        files[f"assignments/{job['worker_id']}.json"] = read(folder / "ASSIGNMENT.json")
        for spec in job["packs"]:
            files[spec["input_path"]] = read(folder / spec["input_path"])
    return files


def verify_inputs(board, row, files, *, allow_responses):
    paths = board.walk(row)
    for path, raw in files.items():
        if path not in paths or digest(board.blob(paths[path])) != digest(raw):
            raise BoardError("Board published inputs differ from frozen bytes")
    if any(name not in files and (not allow_responses or not name.startswith("responses/")) for name in paths):
        raise BoardError("Unexpected board run paths")
    return paths


def prompt(run, worker, publication, count, *, has_skills=False, zip_name=None):
    skill_note = (
        ' For skill_effects packs, return {"id":"<ID>","clause_en":["..."]} '
        "(ordered clauses — Mimi assembles Cast time, bullets, and DB metrics on collection)."
        if has_skills
        else ""
    )
    zip_note = (
        f" (You may read the attached {zip_name} locally if uploaded instead of fetching input files via API.)"
        if zip_name
        else ""
    )
    return (
        f"MODE: TRANSLATION ONLY. Do NOT write code, helper scripts, plans, or external reports. "
        f"Use GitHub MCP in {REPO} at {publication}. Read runs/{run}/WORKER_RULES.md "
        f"and runs/{run}/assignments/{worker}.json.{zip_note} Create or resume worker/{run}/{worker} "
        f"at the pinned commit. Translate exactly {count} assigned packs.{skill_note} Commit only "
        f"runs/{run}/responses/{worker}/<pack>.response.json. Check all bindings, IDs and "
        "the full branch diff. Open or reuse one PR to main for this assignment. "
        "Leave it open for the maintainer to review and merge. Report the PR link and any blocker. "
        "Never push directly to main, force-push, edit other jobs or bypass checks."
    )
