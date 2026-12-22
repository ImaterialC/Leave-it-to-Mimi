"""Canonical Glossary v4 native multi-file catalog reader (100% stdlib, safe-external)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

PINNED_UPSTREAM_REV = "b3b12dedc33a9ba6d0c340cfe92c627c94198b7f"
GLOSSARY_PROFILE_V4 = "v4-safe-external-1"
CONTRACT_REVISION_V4 = 3
SCHEMA_VERSION_V4 = 4

DOMAINS: tuple[str, ...] = (
    "characters",
    "nicknames",
    "guilds",
    "locations",
    "terms",
    "variants",
)
FILES: tuple[str, ...] = (*DOMAINS, "units", "rules", "honorifics")

# Documented safe-external resource bounds (CONTRACT.md §6).
MAX_FILE_BYTES = 4 * 1024 * 1024  # 4 MiB per domain JSON
MAX_ENTRIES = 10_000
MAX_INPUT_CHARS = 65_536
MAX_LEDGER_ITEMS = 512

_DOMAIN_FILENAME_RE = re.compile(r"[a-z][a-z0-9_-]*\.json")
_UNIT_ID_RE = re.compile(r"[1-9][0-9]{5}")
_QUALIFIED_JP_RE = re.compile(r"([^（）]+)（([^（）]+)）")


class GlossaryV4Error(ValueError):
    """Raised on any native Glossary v4 manifest, domain, validation, or runtime violation."""

    def __init__(self, message: str, *, code: str = "glossary_v4_error", path: str = "") -> None:
        self.code = code
        self.path = path
        prefix = f"[{code}] " if code else ""
        loc = f" ({path})" if path else ""
        super().__init__(f"{prefix}{message}{loc}")


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GlossaryV4Error(f"Duplicate JSON key {key!r}", code="duplicate_json_key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise GlossaryV4Error(f"Invalid JSON constant {value!r}", code="invalid_json_constant")


def _assert_not_symlink(path: Path) -> None:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & 0x400):
        raise GlossaryV4Error(f"Symlink or reparse point rejected: {path}", code="symlink_rejected")


def read_json(path: Path, *, max_bytes: int = MAX_FILE_BYTES) -> Any:
    """Strictly read a regular UTF-8 JSON file with size, symlink, duplicate-key & constant checks."""
    p = Path(path)
    _assert_not_symlink(p)
    if not p.is_file():
        raise GlossaryV4Error(f"Missing JSON file: {p}", code="missing_file", path=str(p))
    size = p.stat().st_size
    if size > max_bytes:
        raise GlossaryV4Error(
            f"JSON file exceeds max size ({size} > {max_bytes} bytes): {p.name}",
            code="file_too_large",
            path=str(p),
        )
    try:
        raw_text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GlossaryV4Error(f"Failed to read UTF-8 JSON {p}: {exc}", code="read_error", path=str(p)) from exc
    try:
        return json.loads(
            raw_text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except GlossaryV4Error:
        raise
    except ValueError as exc:
        raise GlossaryV4Error(f"Malformed JSON in {p.name}: {exc}", code="malformed_json", path=str(p)) from exc


def domain_for_row(row: dict[str, Any]) -> str:
    return "locations" if row.get("subtype") == "location" else str(row["category"]) + "s"


def read_manifest(root: Path) -> dict[str, str]:
    """Validate and return the manifest domain->filename map for a native v4 glossary directory."""
    root_path = Path(root)
    _assert_not_symlink(root_path)
    if not root_path.is_dir():
        raise GlossaryV4Error(
            f"Expected a native v4 glossary directory, got: {root_path}",
            code="invalid_glossary_dir",
            path=str(root_path),
        )
    if (root_path / "glossary.json").exists():
        raise GlossaryV4Error(
            "Expected a single native v4 glossary directory (found legacy glossary.json)",
            code="legacy_monolith_present",
            path=str(root_path / "glossary.json"),
        )
    manifest = read_json(root_path / "manifest.json")
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"schema_version", "files"}
        or type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != SCHEMA_VERSION_V4
    ):
        raise GlossaryV4Error("Expected a v4 manifest (schema_version == 4)", code="invalid_manifest")
    paths = manifest["files"]
    if (
        not isinstance(paths, dict)
        or set(paths) != set(FILES)
        or len({str(v).lower() for v in paths.values()}) != len(FILES)
    ):
        raise GlossaryV4Error("Missing or duplicate glossary domains in manifest.json", code="invalid_manifest_files")
    clean: dict[str, str] = {}
    for key in FILES:
        name = paths[key]
        if not isinstance(name, str) or not _DOMAIN_FILENAME_RE.fullmatch(name) or name == "manifest.json":
            raise GlossaryV4Error(f"Invalid domain path in manifest.json: {name!r}", code="invalid_domain_path")
        clean[key] = name
    return clean


def compute_tree_sha256(root: Path) -> tuple[str, dict[str, str]]:
    """Compute deterministic 10-file SHA-256 digest over manifest.json + all 9 required domain files."""
    root_path = Path(root)
    paths = read_manifest(root_path)
    file_hashes: dict[str, str] = {}
    manifest_file = root_path / "manifest.json"
    _assert_not_symlink(manifest_file)
    file_hashes["manifest.json"] = hashlib.sha256(manifest_file.read_bytes()).hexdigest()
    for domain_key in sorted(FILES):
        fname = paths[domain_key]
        fpath = root_path / fname
        _assert_not_symlink(fpath)
        if not fpath.is_file():
            raise GlossaryV4Error(
                f"Missing domain file {fname!r} referenced by manifest.json",
                code="missing_domain_file",
                path=str(fpath),
            )
        if fpath.stat().st_size > MAX_FILE_BYTES:
            raise GlossaryV4Error(
                f"Domain file {fname!r} exceeds MAX_FILE_BYTES ({MAX_FILE_BYTES})",
                code="file_too_large",
                path=str(fpath),
            )
        file_hashes[domain_key] = hashlib.sha256(fpath.read_bytes()).hexdigest()
    canonical = json.dumps(file_hashes, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest(), file_hashes


def domains(*names: str, root: Path) -> dict[str, Any]:
    """Read one or more validated domains from a native v4 glossary directory."""
    root_path = Path(root)
    paths = read_manifest(root_path)
    requested = names or FILES
    for key in requested:
        if key not in paths:
            raise GlossaryV4Error(f"Unknown glossary domain {key!r}", code="unknown_domain")

    result: dict[str, Any] = {}
    seen_ids: set[int] = set()
    total_entries = 0
    for key in requested:
        value = read_json(root_path / paths[key])
        if key in DOMAINS:
            if not isinstance(value, list) or not value:
                raise GlossaryV4Error(f"Expected nonempty {key} array", code="invalid_domain_array")
            total_entries += len(value)
            if total_entries > MAX_ENTRIES:
                raise GlossaryV4Error(
                    f"Glossary entry count exceeds MAX_ENTRIES ({MAX_ENTRIES})",
                    code="max_entries_exceeded",
                )
            for row in value:
                if not isinstance(row, dict) or "id" not in row or "category" not in row:
                    raise GlossaryV4Error(f"Malformed {key} entry", code="malformed_entry")
                rid = row["id"]
                if type(rid) is not int or rid in seen_ids:
                    raise GlossaryV4Error(f"Invalid or duplicate entry ID: {rid!r}", code="duplicate_entry_id")
                seen_ids.add(rid)
                if domain_for_row(row) != key or (key == "locations" and row["category"] != "term"):
                    raise GlossaryV4Error(f"Misplaced {key} entry: {rid}", code="misplaced_entry")
                if {"voice_id", "db_ref", "character_voices"} & row.keys():
                    raise GlossaryV4Error(f"Legacy ownership field in {key}: {rid}", code="legacy_ownership")
                if "voice" in row:
                    voice = row["voice"]
                    if (
                        not isinstance(voice, dict)
                        or key != "characters"
                        or "entity_id" in row
                        or "members" in row
                        or "key" not in voice
                        or {"entity_id", "voice_id", "exclude_unit_ids"} & voice.keys()
                    ):
                        raise GlossaryV4Error(f"Invalid voice ownership: {rid}", code="invalid_voice_ownership")
        result[key] = value
    return result


def unit_links(
    units: dict[str, Any],
    characters: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    """Validate and return (references, exceptions) from units.json against characters.json."""
    if not isinstance(units, dict) or set(units) != {"references", "exceptions"}:
        raise GlossaryV4Error("Expected references and exceptions in units.json", code="invalid_units")
    owners = {
        row["id"]
        for row in characters
        if "entity_id" not in row and row.get("status", "active") == "active"
    }
    refs = units["references"]
    exceptions = units["exceptions"]
    if not isinstance(refs, dict) or not isinstance(exceptions, dict) or not refs:
        raise GlossaryV4Error("Invalid unit tables in units.json", code="invalid_units")
    if any(type(owner) is not int for owner in refs.values()):
        raise GlossaryV4Error("Invalid reference owner in units.json", code="invalid_unit_owner")
    if set(refs) & set(exceptions) or len(set(refs.values())) != len(refs):
        raise GlossaryV4Error("Conflicting unit ownership in units.json", code="conflicting_unit_ownership")
    for uid in (*refs, *exceptions):
        if not isinstance(uid, str) or not _UNIT_ID_RE.fullmatch(uid):
            raise GlossaryV4Error(f"Invalid unit ID: {uid!r}", code="invalid_unit_id")
        if uid in refs:
            target = refs[uid]
        else:
            row = exceptions[uid]
            if not isinstance(row, dict) or not {"owner", "entry_id", "display_en"} <= row.keys():
                raise GlossaryV4Error(f"Incomplete exception: {uid}", code="incomplete_exception")
            target = row["entry_id"]
            if row["owner"] is not None and (type(row["owner"]) is not int or row["owner"] != target):
                raise GlossaryV4Error(f"Conflicting exception owner: {uid}", code="conflicting_exception_owner")
        if type(target) is not int or target not in owners:
            raise GlossaryV4Error(f"Unknown unit target: {uid}", code="unknown_unit_target")
    return refs, exceptions


def rule_view(root: Path) -> dict[str, Any]:
    """Build transient in-memory logical view for validation & placeholder engine (never published)."""
    root_path = Path(root)
    files = domains(root=root_path)
    rules = files["rules"]
    if not isinstance(rules, dict) or set(rules) != {"meta", "guardrails"}:
        raise GlossaryV4Error("Invalid rules.json (expected meta and guardrails)", code="invalid_rules")

    # Deep-copy mutable dicts so callers never mutate cached domain structures.
    entries = [json.loads(json.dumps(row)) for name in DOMAINS for row in files[name]]
    chars = {row["id"]: row for row in entries if row["category"] == "character"}
    variants_list = [row for row in entries if row["category"] == "variant"]
    refs, raw_exceptions = unit_links(files["units"], list(chars.values()))
    exceptions = {uid: dict(row) for uid, row in raw_exceptions.items()}

    for uid, owner in refs.items():
        chars[owner]["db_ref"] = {"base_unit_id": int(uid)}
    for uid, row in exceptions.items():
        owner = row.pop("owner")
        if owner is not None:
            chars[owner].setdefault("db_ref", {}).setdefault("unit_ids", []).append(int(uid))

    overrides: dict[str, dict[str, Any]] = {}
    for uid, owner in refs.items():
        row = chars[owner]
        qualified = _QUALIFIED_JP_RE.fullmatch(row["jp"])
        if not qualified:
            continue
        bases = [
            c
            for c in chars.values()
            if c["jp"] == qualified[1] and "entity_id" not in c and c.get("status", "active") == "active"
        ]
        variants = [
            v
            for v in variants_list
            if v["jp"] == qualified[2] and v.get("status", "active") == "active"
        ]
        if len(bases) != 1 or len(variants) != 1:
            raise GlossaryV4Error(f"Unresolved qualified display: {uid}", code="unresolved_qualified_display")
        base, variant = bases[0], variants[0]
        if row["en"] != f"{base['en']} ({variant['en']})":
            raise GlossaryV4Error(f"Inconsistent qualified display: {uid}", code="inconsistent_qualified_display")
        overrides[uid] = {
            "entry_id": base["id"],
            "variant_entry_id": variant["id"],
            "base_en": base["en"],
            "variant_en": variant["en"],
            "display_en": row["en"],
        }
        if "voice" in base:
            base["voice"].setdefault("exclude_unit_ids", []).append(int(uid))

    voices: list[dict[str, Any]] = []
    for row in chars.values():
        if "voice" in row:
            voice = row.pop("voice")
            row["voice_id"] = voice.pop("key")
            voices.append(dict(voice, voice_id=row["voice_id"], entity_id=row["id"]))

    return {
        "meta": rules["meta"],
        "guardrails": rules["guardrails"],
        "schema_version": 3,  # Logical projection version expected by placeholder predicates
        "entries": entries,
        "character_voices": voices,
        "honorifics": files["honorifics"],
        "unit_overrides": overrides,
        "non_playable_units": exceptions,
    }


def detect_git_revision(directory: Path) -> str:
    """Best-effort read of git HEAD SHA for a glossary checkout without spawning git."""
    cur = Path(directory).resolve()
    for parent in (cur, *cur.parents):
        git_dir = parent / ".git"
        if git_dir.is_file():
            try:
                text = git_dir.read_text(encoding="utf-8").strip()
                if text.startswith("gitdir:"):
                    target = text.split(":", 1)[1].strip()
                    git_dir = (parent / target).resolve()
            except OSError:
                return ""
        if git_dir.is_dir():
            head = git_dir / "HEAD"
            if not head.is_file():
                return ""
            try:
                ref = head.read_text(encoding="utf-8").strip()
                if ref.startswith("ref:"):
                    ref_name = ref.split(":", 1)[1].strip()
                    ref_file = git_dir / ref_name
                    if ref_file.is_file():
                        return ref_file.read_text(encoding="utf-8").strip()
                    packed = git_dir / "packed-refs"
                    if packed.is_file():
                        for line in packed.read_text(encoding="utf-8").splitlines():
                            if line.startswith("#") or not line.strip():
                                continue
                            parts = line.split()
                            if len(parts) == 2 and parts[1] == ref_name:
                                return parts[0]
                elif re.fullmatch(r"[0-9a-f]{40}", ref):
                    return ref
            except OSError:
                return ""
    return ""
