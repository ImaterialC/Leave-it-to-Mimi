"""Keep every physical writer, including files the normal exporter deliberately ignores."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import zipfile
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from mimi.xuat.codec import escape_xuat_field, parse_xuat_line, split_xuat_lines_with_eol
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.simulator import should_skip_text_file

from .sources import JP, bounded, digest, sha

MARK = re.compile(r"\{[^{}\n]*\}|</?[^>\n]+>|\[(?:/?color[^\]]*|[0-9a-fA-F]{6,8}|-)\]|"
                  r"[-+−]?[0-9０-９]+(?:[.,][0-9０-９]+)*[%％]?|\\n|\n|《[^》]+》")
CAPTURE = re.compile(r"\$(?:[0-9]+|\{[^}]+\}|[&'+" + chr(96) + r"_])")


def findings(jp, en):
    issues = []
    if not en.strip():
        issues.append("empty")
    if JP.search(en):
        issues.append("japanese")
    if MARK.findall(jp) != MARK.findall(en):
        issues.append("markers_or_numbers")
    if "\ufffd" in en or "\0" in en or "\r" in en:
        issues.append("encoding")
    return issues


def forms(key):
    f = compute_four_forms(key)
    return tuple(dict.fromkeys((f.exact, f.trimmed, f.collapsed, f.trimmed_collapsed)))


def literal(key, value):
    line = escape_xuat_field(key, is_key=True) + "=" + escape_xuat_field(value, is_key=False)
    p = parse_xuat_line(line, 1)
    if (p.kind != "entry" or p.has_percent3d_hazard or p.decoded_key != key
            or p.decoded_value != value or "\n" in line or "\r" in line):
        raise ValueError("Unsafe XUAT literal")
    return line


def safe_path(root, rel):
    path = root / rel
    if (not rel or Path(rel).is_absolute() or ":" in rel or ".." in Path(rel).parts
            or not path.resolve().is_relative_to(root.resolve())):
        raise ValueError(f"Unsafe relative path {rel!r}")
    for item in (path, *path.parents):
        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise ValueError(f"Linked path {item}")
    return path


def _fail(error):
    raise error


def files(root):
    if not root.is_dir():
        raise FileNotFoundError(root)
    for parent, dirs, names in os.walk(root, onerror=_fail):
        dirs.sort()
        for name in dirs:
            safe_path(root, (Path(parent) / name).relative_to(root).as_posix())
        for name in sorted(names):
            rel = (Path(parent) / name).relative_to(root).as_posix()
            if name.lower().endswith((".txt", ".zip")):
                yield rel, safe_path(root, rel)


class Corpus:
    def __init__(self, cfg, managed, emit):
        self.literals = defaultdict(list)
        self.aliases = defaultdict(set)
        self.rules = []
        self.errors = []
        self.hashes = {}
        self.managed = managed
        self.frozen = set()
        self.observed = set()
        self.processors = set()
        self.uncertain = set()
        self.config = sha(cfg.tl_config_ini.read_bytes()) if cfg.tl_config_ini.exists() else None
        if not self.config:
            self.errors.append("missing_loader_config")
        for rel, path in files(cfg.tl_text_dir):
            try:
                raw = bounded(path, 128 << 20)
                h = self.hashes[rel] = sha(raw)
                state = "external"
                if rel in managed:
                    state = "managed" if h == managed[rel]["file_sha256"] else "drift"
                if state != "managed":
                    self.frozen.add(rel)
                if rel.lower().endswith(".zip"):
                    self._zip(rel, raw, emit)
                else:
                    self._text(rel, raw, emit)
                emit("file", state, path=rel, sha=h)
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, EOFError) as exc:
                self.errors.append(rel)
                self.frozen.add(rel)
                emit("file", "unverified", path=rel, reason=str(exc))
        for rel in sorted(managed.keys() - self.hashes.keys()):
            self.frozen.add(rel)
            emit("managed", "missing", path=rel)
        self.binding = digest([self.hashes, self.config, self.errors])

    def _zip(self, rel, raw, emit):
        with zipfile.ZipFile(BytesIO(raw)) as z:
            total = 0
            if len(z.infolist()) > 4096:
                raise ValueError("ZIP member limit")
            for idx, item in enumerate(z.infolist()):
                if item.is_dir() or not item.filename.lower().endswith(".txt"):
                    continue
                total += item.file_size
                if item.file_size > 16 << 20 or total > 64 << 20 or item.flag_bits & 1:
                    raise ValueError("Unsupported ZIP member")
                name = f"{rel}!{idx}/{item.filename}"
                self.frozen.add(name)
                data = z.read(item)
                self._text(name, data, emit)
                emit("zip_member", "external", path=name, sha=sha(data))

    def _text(self, rel, raw, emit):
        text = raw.decode("utf-8-sig")
        name = Path(rel).name.casefold()
        cache = name == "_autogeneratedtranslations.txt"
        processor = name in {"_substitutions.txt", "_preprocessors.txt", "_postprocessors.txt"}
        ignored = should_skip_text_file(rel)
        scopes = []
        for n, (line, _) in enumerate(split_xuat_lines_with_eol(text), 1):
            p = parse_xuat_line(line, n)
            if p.kind in ("blank", "comment"):
                continue
            if p.kind == "directive":
                self.frozen.add(rel)
                if p.directive_name == "set":
                    scopes.append(p.directive_arg)
                elif p.directive_name == "unset":
                    if p.directive_arg in scopes:
                        scopes.remove(p.directive_arg)
                    elif not p.directive_arg:
                        scopes.clear()
                emit("directive", "protected", path=rel, line=n, raw=line)
                continue
            if p.kind == "malformed":
                self.frozen.add(rel)
                raw_key, separator, _ = line.partition("=")
                if separator and raw_key.strip():
                    if re.match(r'^\s*s?r:".+"$', raw_key):
                        self.errors.append(f"Unresolved regex at {rel}:{n}")
                    else:
                        self.uncertain.update(forms(raw_key.strip()))
                emit("line", "unverified", path=rel, line=n, reason=p.error, raw=line)
                continue
            key, value = p.decoded_key, p.decoded_value
            if processor:
                self.frozen.add(rel)
                if key:
                    self.processors.add(key)
            if p.has_percent3d_hazard:
                self.frozen.add(rel)
            item = dict(path=rel, line=n, jp=key, en=value, scope=tuple(scopes), cache=cache,
                        raw_sha=sha(line.encode()), value_sha=sha(value.encode()),
                        ignored=ignored, processor=processor, hazard=p.has_percent3d_hazard)
            if p.kind == "regex":
                self.rules.append((p.regex_kind, key, value, rel, n))
                emit("regex", p.regex_kind, **item, captures=CAPTURE.findall(value))
            else:
                if cache:
                    self.observed.add(key)
                self.literals[key].append(item)
                for variant in forms(key):
                    self.aliases[variant].add(key)
                emit("line", "external" if rel in self.frozen else "managed",
                     **item, issues=findings(key, value))

    def lookup(self, key):
        keys = set().union(*(self.aliases.get(form, ()) for form in forms(key)))
        return [item for k in sorted(keys) for item in self.literals[k]]

    def verify(self, cfg, expected):
        if self.errors or self.config != sha(cfg.tl_config_ini.read_bytes()):
            raise ValueError("Unverified or changed loader configuration")
        actual = {rel: sha(bounded(path, 128 << 20)) for rel, path in files(cfg.tl_text_dir)}
        if actual != expected:
            raise ValueError("Text inventory changed")


# Matching is deliberately conservative: every match, even a losing rule or splitter,
# protects the key. We never promote a guessed sr: reconstruction to a literal.
_PROBE = r"""
$ErrorActionPreference = 'Stop'
$d = [Console]::In.ReadToEnd() | ConvertFrom-Json
$hits = @()
foreach ($r in $d.rules) {
  $rx = [regex]::new($r[1], [Text.RegularExpressions.RegexOptions]::None,
                     [TimeSpan]::FromMilliseconds(200))
  foreach ($s in $d.keys) {
    if ($rx.IsMatch($s)) {
      $out = $rx.Replace($s, [string]$r[2])
      if ($out.Length -gt 32768 -or $hits.Count -ge 4096) { throw 'probe limit' }
      $pieces = if ($r[0] -eq 'sr') { @($rx.Split($s)) } else { @() }
      $hits += @{key=$s; kind=$r[0]; result=$out; parts=$pieces; path=$r[3]; line=$r[4]}
    }
  }
}
$json = ConvertTo-Json -Compress -Depth 6 -InputObject @($hits)
[Console]::Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
"""


def probe(corpus, keys):
    variants = sorted({v for k in keys for v in forms(k)})
    if not variants or not corpus.rules:
        return []
    exe = shutil.which("pwsh") or shutil.which("powershell.exe")
    if not exe:
        raise ValueError(".NET regex host unavailable")
    proc = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-EncodedCommand",
                           base64.b64encode(_PROBE.encode("utf-16le")).decode()],
                          input=json.dumps(dict(keys=variants, rules=corpus.rules)).encode("ascii"),
                          capture_output=True, timeout=90, check=True)
    hits = json.loads(base64.b64decode(proc.stdout.strip(), validate=True))
    if not isinstance(hits, list):
        raise ValueError("Incomplete regex probe")
    return hits
