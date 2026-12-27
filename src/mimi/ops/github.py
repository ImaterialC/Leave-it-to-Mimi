"""Pinned worker board publication and merged-PR intake."""

import ctypes
import os
import re
import subprocess
from base64 import b64decode, b64encode
from copy import deepcopy
from ctypes import wintypes
from hashlib import sha1
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .protocol import MAX_RESPONSE, check_response, decode, digest, encode, identifier, read

REPO = "ImaterialC/Mimi"
REPO_ID = 1487799275
API = "https://api.github.com/repos/" + REPO
MARKER = "MIMI_WORKER_BOARD.json"
MARKER_V1 = {"protocol": "mimi-worker-board", "version": 1}
TOKEN = re.compile(r"[A-Za-z0-9_]{20,300}")
TOKEN_ENV = ("MIMI_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")
SHARD_MAX_PACKS = 1500
MAX_PUBLISH_FILES = 3000
MAX_WALK_FILES = 4000
TREE_BATCH_MAX_ENTRIES = 300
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


def _windows_credential(name):
    if os.name != "nt" or not name:
        return ""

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
        return ""
    try:
        blob = ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize)
        return blob.decode("utf-16le" if b"\x00" in blob else "ascii").rstrip("\x00")
    finally:
        advapi.CredFree(ptr)


def _auth_output(command, payload=b""):
    env = os.environ.copy()
    # Invalid overrides must not mask stored credentials or reach helpers.
    for key in (*TOKEN_ENV, "GIT_ASKPASS", "SSH_ASKPASS", "GH_DEBUG"):
        env.pop(key, None)
    for key in tuple(env):
        if key.startswith(("GIT_TRACE", "GCM_TRACE")):
            del env[key]
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GH_PROMPT_DISABLED="1")
    try:
        result = subprocess.run(
            command, input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return b""
    return result.stdout if result.returncode == 0 else b""


def credential(name):
    try:
        token = _windows_credential(name)
    except (OSError, UnicodeError):
        token = ""
    if TOKEN.fullmatch(token):
        return token
    for key in TOKEN_ENV:
        token = os.environ.get(key, "")
        if TOKEN.fullmatch(token):
            return token
    output = _auth_output(
        ["git", "-c", "core.askPass=", "credential", "fill"],
        b"protocol=https\nhost=github.com\n\n",
    )
    for line in output.splitlines():
        if line.startswith(b"password="):
            token = line.removeprefix(b"password=").decode("ascii", "replace")
            if TOKEN.fullmatch(token):
                return token
    output = _auth_output(["gh", "auth", "token", "--hostname", "github.com"])
    token = output.rstrip(b"\r\n").decode("ascii", "replace")
    if TOKEN.fullmatch(token):
        return token
    raise BoardError(
        "Board credential is unavailable. Sign in to Git for github.com, run gh auth login, "
        "or set MIMI_GITHUB_TOKEN with access to ImaterialC/Mimi."
    )


def git_id(value):
    if type(value) is not str or not GIT_ID.fullmatch(value):
        raise BoardError("Invalid Git object identity")
    return value


class Board:
    def __init__(self, name):
        self._token = credential(name)
        self._http = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, endpoint="", *, query=None, method="GET", data=None):
        if not ENDPOINT.fullmatch(endpoint) and not (
            method == "PUT" and endpoint == "/contents/" + MARKER
        ):
            raise BoardError("Endpoint is outside the worker-board allowlist")
        url = API + endpoint + ("?" + urlencode(query) if query else "")
        request = Request(url, data=None if data is None else encode(data), method=method)
        request.add_header("Authorization", "Bearer " + self._token)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        timeout = 60 if method in {"POST", "PATCH", "PUT"} else 15
        try:
            with self._http.open(request, timeout=timeout) as response:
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
            repo.get("full_name") != REPO or repo.get("id") != REPO_ID
            or repo.get("visibility") not in ("public", "private")
            or repo.get("private") is not (repo["visibility"] == "private")
            or repo.get("archived") is not False
            or repo.get("default_branch") != "main" or type(repo.get("id")) is not int
            or pinned is not None and repo["id"] != pinned["repo_id"]
        ):
            raise BoardError("Board identity differs from the pinned repository on main")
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
            if len(entries) > MAX_WALK_FILES:
                raise BoardError("Run exceeds board file limit")
        return entries

    def verify(self, pinned=None, *, create_missing=False):
        repo_id = self.identity(pinned)
        head = self.head()
        sha = self.commit_tree(head)
        tree = self.tree(sha)
        if "runs" in tree and (tree["runs"]["type"], tree["runs"]["mode"]) != ("tree", "040000"):
            raise BoardError("Board runs must be a regular directory")
        readme = digest(self.blob(tree["README.md"])) if "README.md" in tree else None
        if MARKER not in tree:
            if not create_missing or pinned is not None:
                raise BoardError(f"Missing {MARKER}. Run dispatch --setup-board")
            if any(path.casefold() == MARKER.casefold() for path in tree):
                raise BoardError("Board marker path has conflicting capitalization")
            raw = encode(MARKER_V1)
            # Omitting sha makes this create-only, even if another setup wins the race.
            self.request("/contents/" + MARKER, method="PUT", data={
                "message": "Initialize Mimi worker board", "branch": "main",
                "content": b64encode(raw).decode("ascii"),
            })
            return self.verify({"repo_id": repo_id, "marker_sha256": digest(raw), "readme_sha256": readme})
        marker = self.blob(tree[MARKER], 32768)
        content = decode(marker)
        if content != MARKER_V1 or type(content["version"]) is not int:
            raise BoardError("Board marker content is invalid")
        identity = {"repo_id": repo_id, "marker_sha256": digest(marker), "readme_sha256": readme}
        if pinned is not None and identity != pinned:
            raise BoardError("Board enrollment pins changed")
        return identity, head, sha, tree

    def _publish_root(
        self,
        manifest,
        run,
        workers,
        *,
        root_parts,
        attempts,
        remember,
        commit_message,
        allowed_siblings=None,
    ):
        files = public_inputs(workers)
        if len(files) > MAX_PUBLISH_FILES:
            raise BoardError("Run exceeds board file limit")
        prefix = "/".join(root_parts)
        for _attempt in range(2):
            _, parent, tree_sha, tree = self.verify(manifest["board"])
            if allowed_siblings is not None:
                run_row = self.path(tree, "runs", run)
                if run_row is not None:
                    if (run_row["type"], run_row["mode"]) != ("tree", "040000"):
                        raise BoardError("Unexpected board subtree type")
                    run_entries = self.tree(run_row["sha"])
                    if any(
                        name not in allowed_siblings or (child["type"], child["mode"]) != ("tree", "040000")
                        for name, child in run_entries.items()
                    ):
                        raise BoardError("Unexpected board run paths")
            existing = self.path(tree, *root_parts)
            if existing is not None:
                verify_inputs(self, existing, files, allow_responses=True)
                for commit in attempts:
                    if self.ancestor(commit, parent):
                        published = self.path(self.tree(self.commit_tree(commit)), *root_parts)
                        if published is not None:
                            verify_inputs(self, published, files, allow_responses=False)
                            return commit
                raise BoardError("Run exists without a recorded publication commit")
            original_tree = tree_sha
            entries = []
            size = 0
            for rel, raw in files.items():
                entry = {"path": f"{prefix}/{rel}", "mode": "100644", "type": "blob",
                         "content": raw.decode("utf-8")}
                nbytes = len(encode(entry))
                if nbytes > 4 * 1024 * 1024:
                    raise BoardError("A workpack exceeds the board request limit")
                if entries and (size + nbytes > 4 * 1024 * 1024 or len(entries) >= TREE_BATCH_MAX_ENTRIES):
                    tree_sha = git_id(self.request("/git/trees", method="POST",
                                                   data={"base_tree": tree_sha, "tree": entries})["sha"])
                    entries, size = [], 0
                entries.append(entry)
                size += nbytes
            if entries:
                tree_sha = git_id(self.request("/git/trees", method="POST",
                                               data={"base_tree": tree_sha, "tree": entries})["sha"])
            commit = git_id(self.request("/git/commits", method="POST", data={
                "message": commit_message, "parents": [parent], "tree": tree_sha,
            })["sha"])
            _, now, current_tree, _ = self.verify(manifest["board"])
            if now != parent or current_tree != original_tree:
                continue
            if remember is not None:
                remember(commit)
            try:
                self.request("/git/refs/heads/main", method="PATCH", data={"sha": commit, "force": False})
            except BoardError as exc:
                if exc.status not in {None, 409, 422}:
                    raise
            _, landed, _, landed_tree = self.verify(manifest["board"])
            row = self.path(landed_tree, *root_parts)
            if row is not None:
                verify_inputs(self, row, files, allow_responses=True)
                if self.ancestor(commit, landed):
                    return commit
                raise BoardError("Run landed without the recorded publication commit")
        raise BoardError("Board head changed during publication; resume the prepared run")

    def publish(self, manifest, workers, attempts=None, remember=None, *, shard_state=None, on_shard_update=None):
        run = identifier(manifest["run_id"], label="run_id")
        attempt_list = list(attempts or ())
        plan = _resolve_shard_plan(workers, batches=manifest.get("batches"), shard_state=shard_state)
        if len(plan) == 1 and plan[0][0] is None:
            return self._publish_root(
                manifest,
                run,
                plan[0][1],
                root_parts=("runs", run),
                attempts=attempt_list,
                remember=remember,
                commit_message=f"Publish worker run {run}",
            )

        existing_shards = deepcopy(shard_state) if isinstance(shard_state, dict) else {}
        shards_meta = {}
        worker_map = {}
        for shard_id, shard_workers in plan:
            sid = identifier(shard_id, label="shard_id")
            prev = existing_shards.get(sid) if isinstance(existing_shards.get(sid), dict) else {}
            wids = [job["worker_id"] for _, job, _ in shard_workers]
            pack_count = sum(len(job["packs"]) for _, job, _ in shard_workers)
            shards_meta[sid] = {
                "shard_id": sid,
                "root": f"runs/{run}/{sid}",
                "worker_ids": wids,
                "pack_count": pack_count,
                "publication_attempts": list(prev.get("publication_attempts") or ()),
                "publication_sha": prev.get("publication_sha"),
            }
            for wid in wids:
                worker_map[wid] = sid

        allowed_siblings = set(shards_meta)
        if on_shard_update is not None:
            on_shard_update(deepcopy(shards_meta), dict(worker_map))

        last_commit = None
        for shard_id, shard_workers in plan:
            sid = identifier(shard_id, label="shard_id")
            rec = shards_meta[sid]
            shard_attempts = list(
                dict.fromkeys(
                    [
                        *(rec["publication_attempts"]),
                        *([rec["publication_sha"]] if rec.get("publication_sha") else ()),
                        *attempt_list,
                    ]
                )
            )

            def remember_shard(commit, *, _rec=rec):
                if commit not in _rec["publication_attempts"]:
                    _rec["publication_attempts"].append(commit)
                if commit not in attempt_list:
                    attempt_list.append(commit)
                if on_shard_update is not None:
                    on_shard_update(deepcopy(shards_meta), dict(worker_map))
                if remember is not None:
                    remember(commit)

            shard_commit = self._publish_root(
                manifest,
                run,
                shard_workers,
                root_parts=("runs", run, sid),
                attempts=shard_attempts,
                remember=remember_shard,
                commit_message=f"Publish worker run {run} shard {sid}",
                allowed_siblings=allowed_siblings,
            )
            rec["publication_sha"] = shard_commit
            if shard_commit not in rec["publication_attempts"]:
                rec["publication_attempts"].append(shard_commit)
            if on_shard_update is not None:
                on_shard_update(deepcopy(shards_meta), dict(worker_map))
            last_commit = shard_commit

        if last_commit is None:
            raise BoardError("Cannot publish an empty worker run")
        return last_commit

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
                or full["base"]["ref"] != "main" or (full["base"].get("repo") or {}).get("id") != repo_id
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
        merger = pr.get("merged_by")
        login = merger.get("login") if isinstance(merger, dict) else None
        if not isinstance(login, str) or login.casefold() != "imaterialc":
            raise BoardError(f"PR #{number}: delivery requires a maintainer merge by ImaterialC")
        merge = git_id(pr["merge_commit_sha"])
        tip = git_id(pr["head"]["sha"])
        if merge == base or not all((
            self.ancestor(merge, head), self.ancestor(base, tip), self.ancestor(base, merge),
        )):
            raise BoardError(f"PR #{number}: outside the pinned histories")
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

    def _observe_root(
        self,
        run,
        repo_id,
        head,
        published,
        root_row,
        root_prefix,
        shard_workers,
        target_set,
        *,
        shard_id=None,
        status_only=False,
    ):
        if status_only:
            root_entries = self.tree(root_row["sha"])
            resp_row = root_entries.get("responses")
            if resp_row is None:
                landed = {}
            else:
                tree_obj = self.request("/git/trees/" + git_id(resp_row["sha"]), query={"recursive": "1"})
                if not tree_obj.get("truncated"):
                    landed = {
                        f"responses/{row['path']}": row
                        for row in tree_obj.get("tree", ())
                        if row.get("type") == "blob"
                    }
                else:
                    landed = {f"responses/{k}": v for k, v in self.walk(resp_row).items()}
        else:
            landed = verify_inputs(self, root_row, public_inputs(shard_workers), allow_responses=True)
            known_workers = {job["worker_id"] for _, job, _ in shard_workers}
            if any(path.startswith("responses/") and path.split("/")[1] not in known_workers for path in landed):
                raise BoardError("Unexpected worker response directory")
        candidates, statuses = {}, {}
        for _, job, packets in shard_workers:
            worker = job["worker_id"]
            if worker not in target_set:
                continue
            prefix = f"responses/{worker}/"
            actual = {rel: blob for rel, blob in landed.items() if rel.startswith(prefix)}
            if status_only:
                expected_rels = {f"{prefix}{spec['workpack_id']}.response.json" for spec in job["packs"]}
                done = len(set(actual) & expected_rels)
                bad = set(actual) - expected_rels
                if not actual:
                    delivery = "Awaiting delivery on main"
                elif bad:
                    delivery = f"Error on main ({done}/{len(expected_rels)} ok; unexpected file)"
                elif done == len(expected_rels):
                    delivery = f"Landed on main ({done}/{len(expected_rels)})"
                else:
                    delivery = f"Partial on main ({done}/{len(expected_rels)})"
                status = {"delivery": delivery, "complete_packs": done}
                if shard_id is not None:
                    status["shard_id"] = shard_id
                statuses[worker] = status
                continue
            expected = {prefix + packet["workpack_id"] + ".response.json": packet for packet in packets}
            if set(actual) - set(expected):
                raise BoardError(f"{worker}: unexpected response paths")
            if not actual:
                status = {"delivery": "Awaiting delivery on main"}
                if shard_id is not None:
                    status["shard_id"] = shard_id
                statuses[worker] = status
                continue
            done = 0
            bad = []
            for rel, packet in expected.items():
                if rel not in actual:
                    continue
                try:
                    raw = self.blob(actual[rel])
                    reply = check_response(raw, packet)
                    if decode(raw) != reply:
                        raw = encode(reply)
                except (BoardError, ValueError, KeyError, TypeError) as exc:
                    bad.append(f"{rel.split('/')[-1]}: {exc}")
                    continue
                prov = {"worker_id": worker, "main_sha": head}
                if shard_id is not None:
                    prov["shard_id"] = shard_id
                candidates[packet["workpack_id"]] = [(raw, reply, prov)]
                done += 1
            if bad:
                delivery = f"Error on main ({done}/{len(expected)} ok; {bad[0]})"
            elif done == len(expected):
                delivery = "Landed on main"
            else:
                delivery = f"Partial on main ({done}/{len(expected)})"
            status = {"delivery": delivery, "complete_packs": done}
            if shard_id is not None:
                status["shard_id"] = shard_id
            statuses[worker] = status
        return candidates, statuses

    def observe(self, manifest, state, workers, *, target_worker_ids=None, status_only=False):
        run = identifier(manifest["run_id"], label="run_id")
        _, head, _, tree = self.verify(manifest["board"])
        known_workers = {job["worker_id"] for _, job, _ in workers}
        target_set = set(target_worker_ids) if target_worker_ids is not None else known_workers
        shards_meta = state.get("github_shards") if isinstance(state, dict) else None
        if not shards_meta:
            published = git_id(state["publication_sha"])
            if not self.ancestor(published, head):
                raise BoardError("Published board commit is outside main history")
            row = self.path(tree, "runs", run)
            if row is None:
                raise BoardError("Published run is missing")
            return self._observe_root(
                run,
                manifest["board"]["repo_id"],
                head,
                published,
                row,
                f"runs/{run}",
                workers,
                target_set,
                status_only=status_only,
            )

        if not isinstance(shards_meta, dict):
            raise BoardError("Invalid GitHub shard state")
        if state.get("publication_sha"):
            top_published = git_id(state["publication_sha"])
            if not self.ancestor(top_published, head):
                raise BoardError("Published board commit is outside main history")
        run_row = self.path(tree, "runs", run)
        if run_row is None:
            raise BoardError("Published run is missing")
        if (run_row["type"], run_row["mode"]) != ("tree", "040000"):
            raise BoardError("Unexpected board subtree type")
        run_entries = self.tree(run_row["sha"])

        by_wid = {item[1]["worker_id"]: item for item in workers}
        seen_workers = set()
        shard_specs = []
        for raw_sid, rec in shards_meta.items():
            sid = identifier(raw_sid, label="shard_id")
            if not isinstance(rec, dict) or not isinstance(rec.get("worker_ids"), list) or not rec["worker_ids"]:
                raise BoardError(f"Invalid GitHub shard record for {sid}")
            shard_workers = []
            for wid in rec["worker_ids"]:
                if wid not in by_wid or wid in seen_workers:
                    raise BoardError(f"GitHub shard {sid} references unknown or duplicate worker {wid!r}")
                seen_workers.add(wid)
                shard_workers.append(by_wid[wid])
            expected_root = f"runs/{run}/{sid}"
            if rec.get("root") not in (None, expected_root):
                raise BoardError(f"GitHub shard {sid} root differs from expected path")
            shard_specs.append((sid, rec, shard_workers, expected_root))
        if seen_workers != known_workers:
            raise BoardError("GitHub shard state does not cover all assigned workers")

        expected_sids = {sid for sid, _, _, _ in shard_specs}
        if any(
            name not in expected_sids or (child["type"], child["mode"]) != ("tree", "040000")
            for name, child in run_entries.items()
        ):
            raise BoardError("Unexpected board run paths")

        candidates, statuses = {}, {}
        for sid, rec, shard_workers, expected_root in shard_specs:
            shard_wids = {job["worker_id"] for _, job, _ in shard_workers}
            if not (shard_wids & target_set):
                continue
            shard_published = git_id(rec.get("publication_sha"))
            if not self.ancestor(shard_published, head):
                raise BoardError(f"Published board commit for shard {sid} is outside main history")
            shard_row = run_entries.get(sid)
            if shard_row is None:
                raise BoardError(f"Published run shard {sid} is missing")
            s_cands, s_statuses = self._observe_root(
                run,
                manifest["board"]["repo_id"],
                head,
                shard_published,
                shard_row,
                expected_root,
                shard_workers,
                target_set,
                shard_id=sid,
                status_only=status_only,
            )
            candidates.update(s_cands)
            statuses.update(s_statuses)
        return candidates, statuses


def exceeds_shard_limit(pack_count: int, worker_count: int) -> bool:
    """Return True if a single shard exceeds safe pack, publish-file, or walk-file limits."""
    return (
        pack_count > SHARD_MAX_PACKS
        or (1 + worker_count + pack_count) > MAX_PUBLISH_FILES
        or (1 + worker_count + 2 * pack_count) > MAX_WALK_FILES
    )


def plan_shards(workers, *, batches=None):
    """Partition workers into contiguous GitHub shards within safe per-shard limits.

    Returns ``[(None, list(workers))]`` when the entire dispatch fits within a single
    shard (preserving the classic ``runs/<run_id>/`` layout), or
    ``[("g01", [...]), ("g02", [...]), ...]`` when sharding is required.
    """
    ordered = list(workers)
    if not ordered:
        raise BoardError("Cannot publish an empty worker run")
    total_packs = sum(len(job["packs"]) for _, job, _ in ordered)
    if not exceeds_shard_limit(total_packs, len(ordered)):
        return [(None, ordered)]

    units = []
    if batches:
        by_wid = {item[1]["worker_id"]: item for item in ordered}
        seen = set()
        for batch in batches:
            wids = [wid for wid in (batch.get("worker_ids") or ()) if wid in by_wid and wid not in seen]
            if not wids:
                continue
            seen.update(wids)
            batch_items = [by_wid[wid] for wid in wids]
            batch_packs = sum(len(job["packs"]) for _, job, _ in batch_items)
            if not exceeds_shard_limit(batch_packs, len(batch_items)):
                units.append(batch_items)
            else:
                for item in batch_items:
                    units.append([item])
        for item in ordered:
            if item[1]["worker_id"] not in seen:
                units.append([item])
    else:
        units = [[item] for item in ordered]

    for unit in units:
        u_packs = sum(len(job["packs"]) for _, job, _ in unit)
        if exceeds_shard_limit(u_packs, len(unit)):
            wid = unit[0][1]["worker_id"]
            raise BoardError(
                f"{wid}: worker has {u_packs} pack(s), exceeding the per-shard GitHub board limit "
                f"({SHARD_MAX_PACKS} packs / {MAX_WALK_FILES} files)"
            )

    grouped = []
    cur = []
    cur_packs = 0
    for unit in units:
        u_packs = sum(len(job["packs"]) for _, job, _ in unit)
        if cur and exceeds_shard_limit(cur_packs + u_packs, len(cur) + len(unit)):
            grouped.append(cur)
            cur = []
            cur_packs = 0
        cur.extend(unit)
        cur_packs += u_packs
    if cur:
        grouped.append(cur)

    if len(grouped) == 1:
        return [(None, grouped[0])]
    return [(f"g{idx:02d}", grp) for idx, grp in enumerate(grouped, 1)]


def _resolve_shard_plan(workers, *, batches=None, shard_state=None):
    ordered = list(workers)
    if not ordered:
        raise BoardError("Cannot publish an empty worker run")
    if not shard_state:
        return plan_shards(ordered, batches=batches)
    if not isinstance(shard_state, dict):
        raise BoardError("Invalid GitHub shard state")
    by_wid = {item[1]["worker_id"]: item for item in ordered}
    seen = set()
    plan = []
    for raw_sid, rec in shard_state.items():
        sid = identifier(raw_sid, label="shard_id")
        if not isinstance(rec, dict) or not isinstance(rec.get("worker_ids"), list) or not rec["worker_ids"]:
            raise BoardError(f"Invalid GitHub shard record for {sid}")
        shard_workers = []
        for wid in rec["worker_ids"]:
            if wid not in by_wid or wid in seen:
                raise BoardError(f"GitHub shard {sid} references unknown or duplicate worker {wid!r}")
            seen.add(wid)
            shard_workers.append(by_wid[wid])
        pack_count = sum(len(job["packs"]) for _, job, _ in shard_workers)
        if exceeds_shard_limit(pack_count, len(shard_workers)):
            raise BoardError(f"GitHub shard {sid} exceeds per-shard board limit")
        plan.append((sid, shard_workers))
    if seen != set(by_wid):
        raise BoardError("GitHub shard state does not cover all assigned workers")
    return plan


def is_published(state) -> bool:
    """Return True if GitHub publication completed (unsharded or all shards landed)."""
    if not isinstance(state, dict):
        return False
    shards = state.get("github_shards")
    if isinstance(shards, dict) and shards:
        return all(
            isinstance(rec, dict) and bool(rec.get("publication_sha"))
            for rec in shards.values()
        )
    return bool(state.get("publication_sha"))


def worker_shard_info(run_id, worker_id, state):
    """Return (shard_id_or_None, root_path, publication_sha_or_None) for a worker."""
    run = identifier(run_id, label="run_id")
    worker = identifier(worker_id, label="worker_id")
    shards = state.get("github_shards") if isinstance(state, dict) else None
    if isinstance(shards, dict) and shards:
        worker_map = state.get("worker_github_shards") or {}
        shard_id = worker_map.get(worker)
        if shard_id is None:
            for sid, rec in shards.items():
                if isinstance(rec, dict) and worker in (rec.get("worker_ids") or ()):
                    shard_id = sid
                    break
        if shard_id is not None and shard_id in shards and isinstance(shards[shard_id], dict):
            sid = identifier(shard_id, label="shard_id")
            rec = shards[shard_id]
            root = rec.get("root") or f"runs/{run}/{sid}"
            return sid, root, rec.get("publication_sha")
        return None, f"runs/{run}", None
    pub_sha = state.get("publication_sha") if isinstance(state, dict) else None
    return None, f"runs/{run}", pub_sha


def git_blob_sha(raw: bytes) -> str:
    """Compute the standard Git blob SHA-1 object ID for raw bytes."""
    return sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()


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
        entry = paths.get(path)
        if (
            entry is None
            or entry.get("mode") != "100644"
            or entry.get("type") != "blob"
            or entry.get("size") != len(raw)
            or entry.get("sha") != git_blob_sha(raw)
        ):
            raise BoardError("Board published inputs differ from frozen bytes")
    if any(name not in files and (not allow_responses or not name.startswith("responses/")) for name in paths):
        raise BoardError("Unexpected board run paths")
    return paths


def prompt(run, worker, publication, count, *, has_skills=False, zip_name=None, shard_id=None):
    run_id = identifier(run, label="run_id")
    worker_id = identifier(worker, label="worker_id")
    root = f"runs/{run_id}/{identifier(shard_id, label='shard_id')}" if shard_id else f"runs/{run_id}"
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
        "@GitHub MCP Server\n"
        f"MODE: TRANSLATION ONLY. Do NOT write code, helper scripts, plans, or external reports. "
        f"Use GitHub MCP in {REPO} at {publication}. Read {root}/WORKER_RULES.md "
        f"and {root}/assignments/{worker_id}.json.{zip_note} "
        f"Translate exactly {count} assigned packs.{skill_note} "
        f"Commit ONLY {root}/responses/{worker_id}/<pack>.response.json directly to branch main "
        "(do NOT create a separate branch or Pull Request; if a commit conflict occurs on main, retry on the latest main head). "
        "Check all bindings and IDs. Never edit input files or other workers' folders."
    )
