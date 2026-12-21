"""Immutable, generation-specific workpack binding contract (zero SQLite schema bump)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mimi.extract.glossary_sync import GlossaryBundle
from mimi.extract.text_utils import sanitize_filename, sha256_text

BINDING_SCHEMA_VERSION = 1
WORKPACK_BINDING_META_PREFIX = "workpack_binding:"
WORKPACK_GENERATION_SEQ_KEY = "workpack_generation_seq"
WORKPACK_LATEST_GENERATION_KEY = "workpack_latest_generation"
MATCHER_VERSION_V2 = "v2-substring-1"
MATCHER_VERSION_V3 = "v3-rt04-1"
PROTECTED_STATUSES: frozenset[str] = frozenset({"APPROVED"})
PROTECTED_ORIGINS: frozenset[str] = frozenset({"human"})

_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")


def is_sha256_hex(value: Any) -> bool:
    """Return True iff value is an exact 64-character lowercase hex SHA-256 string."""
    return type(value) is str and _SHA256_HEX_RE.fullmatch(value) is not None


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def parse_json_unique_object(raw: str, *, context: str = "JSON") -> Any:
    """Parse JSON while rejecting duplicate object keys."""
    try:
        return json.loads(raw, object_pairs_hook=_unique_object_pairs)
    except ValueError as exc:
        raise ValueError(f"Invalid {context}: {exc}") from exc


def canonical_json_bytes(obj: Any) -> bytes:
    """Serialize obj deterministically to UTF-8 JSON bytes."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def compute_binding_sha256(payload: Mapping[str, Any]) -> str:
    """Compute canonical 64-hex SHA-256 over the full immutable workpack binding payload."""
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def compute_prior_en_sha256(en_text: str | None) -> str:
    """Canonical fingerprint for a slot's prior translation (empty string for untranslated slots)."""
    if not en_text:
        return ""
    return sha256_text(en_text)


def compute_v2_glossary_sha256(glossary: GlossaryBundle) -> str:
    """Hash raw canonical v2 glossary bytes when on disk, else canonical bundle contents."""
    src = Path(glossary.source_path) if glossary.source_path else None
    if src is not None and src.is_file():
        return hashlib.sha256(src.read_bytes()).hexdigest()
    fallback = {
        "characters": sorted(
            (e.jp, e.preferred_en, list(e.avoid), e.enforce, list(e.jp_exclude))
            for e in {entry.jp: entry for entry in glossary.characters.values()}.values()
        ),
        "terms": sorted(
            (e.kind, e.jp, e.preferred_en, list(e.avoid), e.enforce, list(e.jp_exclude))
            for e in glossary.terms.values()
        ),
        "variants": sorted(glossary.variants.items()),
        "voices": sorted(
            (v.jp_name, v.name, v.calls_yuuki, v.tone, v.tl_guidance, sorted(v.exclude_unit_ids))
            for v in glossary.voices_by_jp.values()
        ),
        "forbidden_rhs_patterns": sorted(
            (p.rule_id, p.pattern, p.reason) for p in glossary.forbidden_rhs_patterns
        ),
    }
    return hashlib.sha256(canonical_json_bytes(fallback)).hexdigest()


def is_protected_translation(
    status: str | None,
    origin: str | None,
    *,
    source_sha256: str | None = None,
    entry_source_sha256: str | None = None,
) -> bool:
    """Return True if a current (non-drifted) translation must never be overwritten automatically.

    When an active entry's JP source has actually changed (source_sha256 != entry_source_sha256)
    and the outdated translation was marked STALE, allow it back into the translation queue so
    Cygames text revamps are never silently stranded.
    """
    if (
        status == "STALE"
        and source_sha256 is not None
        and entry_source_sha256 is not None
        and source_sha256 != entry_source_sha256
    ):
        return False
    return (status in PROTECTED_STATUSES) or (origin in PROTECTED_ORIGINS)


def format_workpack_id(
    cat_prefix: str,
    safe_label: str,
    uid: int | None,
    *,
    batch_index: int,
    generation_id: str,
    binding_sha256: str,
) -> str:
    """Build a compact, collision-free, generation-specific workpack ID preserving cat and _{uid}."""
    clean_cat = sanitize_filename(cat_prefix.lower(), "general")
    clean_label = sanitize_filename(safe_label, "batch").replace(" ", "_")
    uid_suffix = ""
    if uid is not None and not clean_label.endswith(f"_{uid}"):
        uid_suffix = f"_{uid}"
    max_label_len = max(8, 64 - len(clean_cat) - 1 - len(uid_suffix))
    if len(clean_label) > max_label_len:
        clean_label = clean_label[:max_label_len].rstrip("_-")
    base = sanitize_filename(f"{clean_cat}_{clean_label}{uid_suffix}", "wp")
    return f"{base}_p{batch_index:02d}_{generation_id}_{binding_sha256[:12]}"


@dataclass(frozen=True, slots=True)
class LinkedTargetBinding:
    entry_id: str
    source_sha256: str
    prior_en_sha256: str
    prior_status: str
    prior_origin: str
    context_sha256: str
    last_snapshot_id: int | None
    glossary_context: str | None = None
    reserved_from_llm_workpack: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "entry_id": self.entry_id,
            "source_sha256": self.source_sha256,
            "prior_en_sha256": self.prior_en_sha256,
            "prior_status": self.prior_status,
            "prior_origin": self.prior_origin,
            "context_sha256": self.context_sha256,
            "last_snapshot_id": self.last_snapshot_id,
        }
        if self.glossary_context is not None:
            payload["glossary_context"] = self.glossary_context
            payload["reserved_from_llm_workpack"] = self.reserved_from_llm_workpack
        return payload


@dataclass(frozen=True, slots=True)
class WorkpackBindingRecord:
    binding_schema_version: int
    workpack_id: str
    generation_id: str
    binding_sha256: str
    prompt_sha256: str
    profile: str
    contract_revision: int | None
    snapshot_id: int | None
    db_sha256: str
    glossary_sha256: str
    matcher_version: str
    include_skill_action_regex: bool
    category: str
    unit_id: int | None
    owner_scope: str
    batch_index: int
    representative_entry_ids: tuple[str, ...]
    linked_entry_count: int
    parent_workpack_ids: tuple[str, ...]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "binding_schema_version": self.binding_schema_version,
            "workpack_id": self.workpack_id,
            "generation_id": self.generation_id,
            "binding_sha256": self.binding_sha256,
            "prompt_sha256": self.prompt_sha256,
            "profile": self.profile,
            "contract_revision": self.contract_revision,
            "snapshot_id": self.snapshot_id,
            "db_sha256": self.db_sha256,
            "glossary_sha256": self.glossary_sha256,
            "matcher_version": self.matcher_version,
            "include_skill_action_regex": self.include_skill_action_regex,
            "category": self.category,
            "unit_id": self.unit_id,
            "owner_scope": self.owner_scope,
            "batch_index": self.batch_index,
            "representative_entry_ids": list(self.representative_entry_ids),
            "linked_entry_count": self.linked_entry_count,
            "parent_workpack_ids": list(self.parent_workpack_ids),
            "created_at": self.created_at,
        }


def allocate_generation_id(conn: sqlite3.Connection) -> str:
    """Atomically increment meta['workpack_generation_seq'] inside an active BEGIN IMMEDIATE tx."""
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (WORKPACK_GENERATION_SEQ_KEY,)
    ).fetchone()
    if row is None:
        seq = 1
    else:
        raw = str(row["value"]).strip()
        if not raw.isdigit():
            raise ValueError(f"Corrupted {WORKPACK_GENERATION_SEQ_KEY} value: {raw!r}")
        seq = int(raw) + 1
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (WORKPACK_GENERATION_SEQ_KEY, str(seq)),
    )
    return f"g{seq:04d}"


def save_workpack_binding(conn: sqlite3.Connection, record: WorkpackBindingRecord) -> None:
    """Persist an immutable WorkpackBindingRecord into meta (no overwrite permitted)."""
    meta_key = f"{WORKPACK_BINDING_META_PREFIX}{record.workpack_id}"
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?)",
        (meta_key, json.dumps(record.to_dict(), ensure_ascii=False, separators=(",", ":"))),
    )


def _require_exact_int(data: Mapping[str, Any], key: str, *, allow_none: bool = False) -> int | None:
    val = data.get(key)
    if val is None and allow_none:
        return None
    if type(val) is not int:
        raise ValueError(f"binding.{key} must be an int, got {type(val).__name__}")
    return val


def _require_str(data: Mapping[str, Any], key: str, *, allow_empty: bool = False) -> str:
    val = data.get(key)
    if type(val) is not str or (not allow_empty and not val):
        raise ValueError(f"binding.{key} must be a {'str' if allow_empty else 'non-empty str'}")
    return val


def _require_str_tuple(data: Mapping[str, Any], key: str) -> tuple[str, ...]:
    val = data.get(key)
    if not isinstance(val, list) or not all(type(x) is str for x in val):
        raise ValueError(f"binding.{key} must be a list of strings")
    return tuple(val)


def load_workpack_binding(conn: sqlite3.Connection, workpack_id: str) -> WorkpackBindingRecord | None:
    """Load and validate an immutable WorkpackBindingRecord; returns None only if absent."""
    meta_key = f"{WORKPACK_BINDING_META_PREFIX}{workpack_id}"
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (meta_key,)).fetchone()
    if row is None:
        return None
    data = parse_json_unique_object(str(row["value"]), context=f"meta[{meta_key}]")
    if not isinstance(data, dict):
        raise ValueError(f"meta[{meta_key}] must be a JSON object")
    rec_wp_id = _require_str(data, "workpack_id")
    if rec_wp_id != workpack_id:
        raise ValueError(f"Binding workpack_id mismatch: {rec_wp_id!r} != {workpack_id!r}")
    binding_sha = _require_str(data, "binding_sha256")
    if not is_sha256_hex(binding_sha):
        raise ValueError(f"Binding binding_sha256 is not valid 64-hex: {binding_sha!r}")
    prompt_sha = _require_str(data, "prompt_sha256")
    if not is_sha256_hex(prompt_sha):
        raise ValueError(f"Binding prompt_sha256 is not valid 64-hex: {prompt_sha!r}")
    glossary_sha = _require_str(data, "glossary_sha256")
    if not is_sha256_hex(glossary_sha):
        raise ValueError(f"Binding glossary_sha256 is not valid 64-hex: {glossary_sha!r}")
    inc_sa = data.get("include_skill_action_regex")
    if type(inc_sa) is not bool:
        raise ValueError(
            f"binding.include_skill_action_regex must be a bool, got {type(inc_sa).__name__}"
        )
    bsv = _require_exact_int(data, "binding_schema_version")
    batch_idx = _require_exact_int(data, "batch_index")
    linked_cnt = _require_exact_int(data, "linked_entry_count")
    assert bsv is not None and batch_idx is not None and linked_cnt is not None
    return WorkpackBindingRecord(
        binding_schema_version=bsv,
        workpack_id=rec_wp_id,
        generation_id=_require_str(data, "generation_id"),
        binding_sha256=binding_sha,
        prompt_sha256=prompt_sha,
        profile=_require_str(data, "profile"),
        contract_revision=_require_exact_int(data, "contract_revision", allow_none=True),
        snapshot_id=_require_exact_int(data, "snapshot_id", allow_none=True),
        db_sha256=_require_str(data, "db_sha256", allow_empty=True),
        glossary_sha256=glossary_sha,
        matcher_version=_require_str(data, "matcher_version"),
        include_skill_action_regex=inc_sa,
        category=_require_str(data, "category"),
        unit_id=_require_exact_int(data, "unit_id", allow_none=True),
        owner_scope=_require_str(data, "owner_scope"),
        batch_index=batch_idx,
        representative_entry_ids=_require_str_tuple(data, "representative_entry_ids"),
        linked_entry_count=linked_cnt,
        parent_workpack_ids=_require_str_tuple(data, "parent_workpack_ids"),
        created_at=_require_str(data, "created_at"),
    )


def save_latest_generation_meta(conn: sqlite3.Connection, payload: Mapping[str, Any]) -> None:
    """Record the latest split generation summary in meta['workpack_latest_generation']."""
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (
            WORKPACK_LATEST_GENERATION_KEY,
            json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")),
        ),
    )


def load_latest_generation_meta(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Load meta['workpack_latest_generation'] if present and valid."""
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (WORKPACK_LATEST_GENERATION_KEY,)
    ).fetchone()
    if row is None:
        return None
    data = parse_json_unique_object(
        str(row["value"]), context=f"meta[{WORKPACK_LATEST_GENERATION_KEY}]"
    )
    if not isinstance(data, dict):
        raise ValueError(f"meta[{WORKPACK_LATEST_GENERATION_KEY}] must be a JSON object")
    if type(data.get("generation_id")) is not str or not data["generation_id"]:
        raise ValueError(f"meta[{WORKPACK_LATEST_GENERATION_KEY}].generation_id must be non-empty str")
    wp_ids = data.get("workpack_ids")
    if not isinstance(wp_ids, list) or not all(type(x) is str and x for x in wp_ids):
        raise ValueError(f"meta[{WORKPACK_LATEST_GENERATION_KEY}].workpack_ids must be list[str]")
    return data
