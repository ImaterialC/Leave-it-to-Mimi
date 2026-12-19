"""Canonical v2 glossary loader, DB validator, and synchronizer."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mimi.config import (
    GLOSSARY_PROFILE_V2,
    GLOSSARY_PROFILE_V3,
    SUPPORTED_GLOSSARY_PROFILES,
)
from mimi.db.store import WorkspaceStore

from .readonly import open_readonly_sqlite
from .text_utils import ascii_fold, normalize_variant_jp, split_unit_variant_jp

_VALID_ENFORCE = frozenset({"error", "warning", "advisory"})
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON object key: {key!r}")
        out[key] = value
    return out


class GlossaryProfileError(ValueError):
    """Raised when an unknown, malformed, or currently held glossary profile is requested."""


class GlossarySchemaError(ValueError):
    """Raised when canonical glossary.json violates schema_version 2 invariants."""


def validate_glossary_profile(profile: Any) -> str:
    """Validate that ``profile`` is an exact supported glossary profile identifier."""
    if type(profile) is not str or profile not in SUPPORTED_GLOSSARY_PROFILES:
        supported = ", ".join(SUPPORTED_GLOSSARY_PROFILES)
        raise GlossaryProfileError(
            f"Unsupported glossary_profile={profile!r} (supported: {supported}; "
            "no automatic schema switching or fallback to v2)"
        )
    return profile


def require_v2_runtime_profile(profile: Any, *, operation: str) -> str:
    """Validate profile and enforce the hold blocking RT-07 v3 corpus-bridge/export operations."""
    validated = validate_glossary_profile(profile)
    if validated != GLOSSARY_PROFILE_V2:
        raise GlossaryProfileError(
            f"Glossary profile {validated!r} is not enabled for {operation!r}; "
            "supported for v3-safe-external-1 in RT-06: read-only 'validate-glossary', "
            "'extract', 'split', DB-write-free 'env-init', 'import', 'validate', 'approve', "
            "and DB-write-free 'audit' (plus profile-checked 'status' and glossary-independent 'undo'); "
            "the remaining 7 commands ('index-tl', 'seed', 'sync-edits', 'export', 'effective-map', "
            "'run', 'finish') remain held pending RT-07"
        )
    return validated


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshotInfo:
    snapshot_id: int
    db_sha256: str
    game_version: str
    profile: str
    glossary_sha256: str
    contract_revision: int | None
    schema_version: int | None
    created_at: str


def _parse_snapshot_row(snap: Mapping[str, Any]) -> WorkspaceSnapshotInfo:
    snap_dict = dict(snap)
    sid = snap_dict.get("snapshot_id")
    try:
        prov = json.loads(snap_dict["provenance_json"], object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError, KeyError) as exc:
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={sid}) has unreadable provenance_json"
        ) from exc
    if not isinstance(prov, dict):
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={sid}) has non-object provenance_json"
        )
    if "glossary" not in prov:
        return WorkspaceSnapshotInfo(
            snapshot_id=int(snap_dict["snapshot_id"]),
            db_sha256=str(snap_dict["db_sha256"]),
            game_version=str(snap_dict.get("game_version") or ""),
            profile=GLOSSARY_PROFILE_V2,
            glossary_sha256="",
            contract_revision=None,
            schema_version=2,
            created_at=str(snap_dict["created_at"]),
        )
    glossary_meta = prov["glossary"]
    if not isinstance(glossary_meta, dict) or not isinstance(glossary_meta.get("profile"), str):
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={sid}) has malformed glossary profile marker"
        )
    snap_profile = validate_glossary_profile(glossary_meta["profile"])
    if snap_profile == GLOSSARY_PROFILE_V3:
        sha = glossary_meta.get("sha256")
        crev = glossary_meta.get("contract_revision")
        sver = glossary_meta.get("schema_version")
        if (
            type(sha) is not str
            or _SHA256_HEX_RE.fullmatch(sha) is None
            or type(crev) is not int
            or crev != 1
            or type(sver) is not int
            or sver != 3
        ):
            raise GlossaryProfileError(
                f"Workspace latest v3 snapshot (snapshot_id={sid}) "
                "has malformed glossary digest/version provenance"
            )
        return WorkspaceSnapshotInfo(
            snapshot_id=int(snap_dict["snapshot_id"]),
            db_sha256=str(snap_dict["db_sha256"]),
            game_version=str(snap_dict.get("game_version") or ""),
            profile=snap_profile,
            glossary_sha256=sha,
            contract_revision=crev,
            schema_version=sver,
            created_at=str(snap_dict["created_at"]),
        )
    return WorkspaceSnapshotInfo(
        snapshot_id=int(snap_dict["snapshot_id"]),
        db_sha256=str(snap_dict["db_sha256"]),
        game_version=str(snap_dict.get("game_version") or ""),
        profile=snap_profile,
        glossary_sha256=str(glossary_meta.get("sha256") or ""),
        contract_revision=None,
        schema_version=2,
        created_at=str(snap_dict["created_at"]),
    )


@contextmanager
def open_workspace_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open an existing workspace SQLite database strictly read-only (zero WAL/DDL/writes).

    Uses ``mode=ro&immutable=1`` on closed DBs (zero sidecar creation or byte mutation) and
    ``mode=ro`` when live non-empty ``-wal``/``-journal`` sidecars exist so uncheckpointed
    rows remain visible.
    """
    has_active_sidecar = any(
        Path(f"{db_path}{suffix}").exists() and Path(f"{db_path}{suffix}").stat().st_size > 0
        for suffix in ("-wal", "-journal")
    )
    posix = db_path.resolve().as_posix()
    encoded = quote(posix, safe="/:")
    uri = f"file:{encoded}?mode=ro" if has_active_sidecar else f"file:{encoded}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise GlossaryProfileError(
            f"Failed to inspect workspace database read-only ({db_path}): {exc}"
        ) from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA trusted_schema = OFF;")
        yield conn
    finally:
        conn.close()


def inspect_workspace_snapshot_readonly(db_path: Path) -> WorkspaceSnapshotInfo | None:
    """Inspect latest workspace snapshot strictly read-only BEFORE WorkspaceStore (zero WAL/DDL/writes)."""
    if not db_path.is_file():
        return None
    try:
        with open_workspace_readonly(db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshots'"
            ).fetchone()
            if has_table is None:
                return None
            row = conn.execute(
                "SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            return _parse_snapshot_row(dict(row))
    except sqlite3.Error as exc:
        raise GlossaryProfileError(
            f"Workspace database {db_path} has unreadable snapshots table: {exc}"
        ) from exc


def _validate_snapshot_info(
    info: WorkspaceSnapshotInfo | None,
    *,
    expected_profile: str,
    operation: str,
    expected_glossary_sha256: str | None = None,
    require_snapshot: bool = False,
) -> WorkspaceSnapshotInfo | None:
    validated = validate_glossary_profile(expected_profile)
    if info is None:
        if require_snapshot:
            raise GlossaryProfileError(
                f"Operation {operation!r} under profile {validated!r} requires an extracted "
                "workspace snapshot (run 'extract' with the matching glossary profile first)"
            )
        return None
    if info.profile != validated:
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={info.snapshot_id}) was extracted under "
            f"glossary profile {info.profile!r}; operation {operation!r} requested {validated!r}"
        )
    if expected_glossary_sha256 is not None and info.glossary_sha256 != expected_glossary_sha256:
        raise GlossaryProfileError(
            f"Workspace latest snapshot (snapshot_id={info.snapshot_id}) is bound to glossary "
            f"sha256={info.glossary_sha256!r}, but loaded glossary has sha256={expected_glossary_sha256!r} "
            f"(re-run 'extract' under {validated!r} before {operation!r})"
        )
    return info


def inspect_latest_workspace_snapshot(store: WorkspaceStore) -> WorkspaceSnapshotInfo | None:
    snap = store.latest_snapshot()
    return _parse_snapshot_row(snap) if snap is not None else None


def require_workspace_snapshot_profile_readonly(
    db_path: Path,
    *,
    expected_profile: str,
    operation: str,
    expected_glossary_sha256: str | None = None,
    require_snapshot: bool = False,
) -> WorkspaceSnapshotInfo | None:
    info = inspect_workspace_snapshot_readonly(db_path)
    return _validate_snapshot_info(
        info,
        expected_profile=expected_profile,
        operation=operation,
        expected_glossary_sha256=expected_glossary_sha256,
        require_snapshot=require_snapshot,
    )


def require_workspace_snapshot_profile(
    store: WorkspaceStore,
    *,
    expected_profile: str,
    operation: str,
    expected_glossary_sha256: str | None = None,
    require_snapshot: bool = False,
) -> WorkspaceSnapshotInfo | None:
    info = inspect_latest_workspace_snapshot(store)
    return _validate_snapshot_info(
        info,
        expected_profile=expected_profile,
        operation=operation,
        expected_glossary_sha256=expected_glossary_sha256,
        require_snapshot=require_snapshot,
    )


def require_v2_workspace_snapshot(store: WorkspaceStore, *, operation: str) -> None:
    """Fail closed if the workspace's latest snapshot was extracted under a non-v2 profile.

    Legacy snapshots without a ``provenance_json.glossary.profile`` marker are treated as ``v2``.
    A fresh ``v2`` ``extract`` records ``glossary.profile = 'v2'`` and restores v2 eligibility.
    """
    require_workspace_snapshot_profile(
        store,
        expected_profile=GLOSSARY_PROFILE_V2,
        operation=operation,
        require_snapshot=False,
    )


@dataclass(slots=True)
class GlossaryEntry:
    kind: str  # character | variant | guild | term | nickname | title | kinship | catchphrase
    jp: str
    preferred_en: str
    aliases_jp: list[str] = field(default_factory=list)
    jp_exclude: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    enforce: str = "advisory"  # error | warning | advisory
    context_only: bool = False
    plural_en: str = ""
    notes: str = ""
    source_ref: str = ""

    def matches_jp(self, text: str) -> bool:
        """Return True if jp or any alias appears in text after stripping jp_exclude substrings."""
        if not text:
            return False
        stripped = text
        if self.jp_exclude:
            for ex in sorted(self.jp_exclude, key=len, reverse=True):
                if ex:
                    stripped = stripped.replace(ex, "")
        if self.jp and self.jp in stripped:
            return True
        return any(alias and alias in stripped for alias in self.aliases_jp)


@dataclass(slots=True)
class UnitOverride:
    unit_id: int
    display_en: str
    base_en: str
    variant_en: str = ""
    notes: str = ""


@dataclass(slots=True)
class CharacterVoice:
    name: str
    jp_name: str
    exclude_unit_ids: set[int] = field(default_factory=set)
    first_person_jp: list[str] = field(default_factory=list)
    calls_yuuki: str = ""
    speech_markers_jp: list[str] = field(default_factory=list)
    tone: str = ""
    tl_guidance: str = ""


@dataclass(slots=True)
class ForbiddenPattern:
    rule_id: str
    pattern: str
    reason: str
    compiled: re.Pattern[str]


@dataclass(slots=True)
class GlossaryBundle:
    characters: dict[str, GlossaryEntry] = field(default_factory=dict)  # jp -> entry
    unit_overrides: dict[int, UnitOverride] = field(default_factory=dict)  # unit_id -> override
    non_playable_units: dict[int, str] = field(default_factory=dict)  # unit_id -> display label
    variants: dict[str, str] = field(default_factory=dict)  # normalized jp variant -> EN display
    terms: dict[str, GlossaryEntry] = field(default_factory=dict)  # jp -> guild/term/nickname
    honorifics: dict[str, str] = field(default_factory=dict)  # jp suffix -> EN suffix
    voices_by_jp: dict[str, CharacterVoice] = field(default_factory=dict)
    voices_by_en: dict[str, CharacterVoice] = field(default_factory=dict)
    forbidden_rhs_patterns: list[ForbiddenPattern] = field(default_factory=list)
    protected_contexts: list[str] = field(default_factory=list)
    source_path: str = ""

    def resolve_voice(self, base_jp: str, unit_id: int | None = None) -> CharacterVoice | None:
        """Resolve a character voice profile while respecting unit_id exclusions."""
        voice = self.voices_by_jp.get(base_jp)
        if voice is None:
            return None
        if unit_id is not None and unit_id in voice.exclude_unit_ids:
            return None
        return voice

    def resolve_variant(self, variant_jp: str) -> str:
        """Resolve a JP variant suffix using ampersand/whitespace normalization."""
        if not variant_jp:
            return ""
        return self.variants.get(normalize_variant_jp(variant_jp), "")

    def resolve_unit_name(self, base_jp: str, variant_jp: str, unit_id: int) -> tuple[str, str]:
        """Return (english_display_name, file_stem) for a unit form.

        Canonical Mimi ``file_stem`` format (no ``#``, diacritics ASCII-folded):
        - Base unit: ``Name_ID`` (e.g. ``Kyouka_103601``)
        - Variant unit: ``Name(Variant)_ID`` (e.g. ``Kyouka(Halloween)_110701``, ``Tamaki(Cafe)_123401``)
        - Unknown unit: ``Unit_ID`` (e.g. ``Unit_109901``)
        """
        override = self.unit_overrides.get(unit_id)
        if override is not None:
            stem_base = ascii_fold(override.base_en).strip() or override.base_en
            if override.variant_en:
                stem_var = ascii_fold(override.variant_en).strip() or override.variant_en
                return override.display_en, f"{stem_base}({stem_var})_{unit_id}"
            return override.display_en, f"{stem_base}_{unit_id}"

        non_playable = self.non_playable_units.get(unit_id)
        if non_playable:
            stem_base = ascii_fold(non_playable).strip() or non_playable
            if variant_jp:
                var_en = self.resolve_variant(variant_jp)
                if var_en:
                    stem_var = ascii_fold(var_en).strip() or var_en
                    return f"{non_playable} ({var_en})", f"{stem_base}({stem_var})_{unit_id}"
            return non_playable, f"{stem_base}_{unit_id}"

        base_entry = self.characters.get(base_jp)
        base_en = base_entry.preferred_en if base_entry else ""
        if not base_en:
            if variant_jp:
                full_entry = self.characters.get(f"{base_jp}\uff08{variant_jp}\uff09") or self.characters.get(
                    f"{base_jp}({variant_jp})"
                )
                if full_entry:
                    compact_stem = re.sub(r"\s+\(", "(", ascii_fold(full_entry.preferred_en))
                    return full_entry.preferred_en, f"{compact_stem}_{unit_id}"
            return "", f"Unit_{unit_id}"

        stem_base = ascii_fold(base_en).strip() or base_en
        if not variant_jp:
            return base_en, f"{stem_base}_{unit_id}"

        var_en = self.resolve_variant(variant_jp)
        if not var_en:
            full_entry = self.characters.get(f"{base_jp}\uff08{variant_jp}\uff09") or self.characters.get(
                f"{base_jp}({variant_jp})"
            )
            if full_entry:
                compact_stem = re.sub(r"\s+\(", "(", ascii_fold(full_entry.preferred_en))
                return full_entry.preferred_en, f"{compact_stem}_{unit_id}"
            return f"{base_en} ({unit_id})", f"{stem_base}_{unit_id}"

        stem_var = ascii_fold(var_en).strip() or var_en
        return f"{base_en} ({var_en})", f"{stem_base}({stem_var})_{unit_id}"

    def match_relevant_terms(self, texts: list[str]) -> list[GlossaryEntry]:
        """Return only glossary entries matching at least one JP text (honoring jp_exclude)."""
        combined = "\n".join(texts)
        matched: list[GlossaryEntry] = []
        seen: set[tuple[str, str]] = set()
        for mapping in (self.characters, self.terms):
            for entry in mapping.values():
                if entry.context_only:
                    continue
                if entry.matches_jp(combined) and (entry.kind, entry.jp) not in seen:
                    seen.add((entry.kind, entry.jp))
                    matched.append(entry)
        matched.sort(key=lambda e: (e.kind, e.jp))
        return matched


def _clean_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


def _parse_enforce(raw: Any, context: str) -> str:
    val = str(raw or "advisory").strip().lower()
    if val not in _VALID_ENFORCE:
        raise GlossarySchemaError(f"Invalid enforce level {val!r} in {context}")
    return val


def load_glossary_bundle(
    *,
    glossary_path: Path | None = None,
    priconne_tl_root: Path | None = None,
    profile: str = GLOSSARY_PROFILE_V2,
) -> GlossaryBundle:
    """Load the single canonical schema_version=2 glossary.json (fail-closed)."""
    validated_profile = require_v2_runtime_profile(profile, operation="load_glossary_bundle")
    resolved = glossary_path
    if resolved is None:
        if priconne_tl_root is None:
            raise ValueError("Either glossary_path or priconne_tl_root must be provided")
        resolved = priconne_tl_root / "docs" / "glossary" / "glossary.json"

    if not resolved.exists():
        raise FileNotFoundError(
            f"Canonical v2 glossary not found: {resolved} "
            "(fail-closed: missing glossary cannot fall back to an empty bundle)"
        )
    if not resolved.is_file():
        raise GlossarySchemaError(f"Canonical glossary path is not a regular file: {resolved}")

    bundle = GlossaryBundle(source_path=str(resolved))

    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GlossarySchemaError(f"Failed to parse canonical glossary {resolved}: {exc}") from exc

    if not isinstance(data, dict):
        raise GlossarySchemaError(f"Canonical glossary {resolved} must be a JSON object")

    schema_version = data.get("schema_version")
    if type(schema_version) is not int or schema_version != 2:
        hint = (
            " (select explicit profile 'v3-safe-external-1' for schema_version 3; "
            "automatic schema-based switching is disabled)"
            if type(schema_version) is int and schema_version == 3
            else ""
        )
        raise GlossarySchemaError(
            f"Unsupported glossary schema_version={schema_version!r} in {resolved} "
            f"for profile {validated_profile!r} (expected 2){hint}"
        )

    source_ref = "docs/glossary/glossary.json"
    chars_sec = data.get("characters") or {}
    if not isinstance(chars_sec, dict):
        raise GlossarySchemaError(f"Expected object for 'characters' in {resolved}")

    # 1. Character exceptions
    exception_jps: set[str] = set()
    for item in chars_sec.get("exceptions") or []:
        jp = str(item.get("jp", "")).strip()
        en = str(item.get("en", "")).strip()
        if not jp or not en:
            raise GlossarySchemaError(f"Character exception missing jp/en: {item!r}")
        if jp in exception_jps:
            raise GlossarySchemaError(f"Duplicate character exception key: {jp!r}")
        exception_jps.add(jp)
        entry = GlossaryEntry(
            kind="character",
            jp=jp,
            preferred_en=en,
            aliases_jp=_clean_str_list(item.get("aliases_jp")),
            jp_exclude=_clean_str_list(item.get("jp_exclude")),
            avoid=_clean_str_list(item.get("avoid")),
            enforce=_parse_enforce(item.get("enforce", "advisory"), f"characters.exceptions[{jp}]"),
            context_only=bool(item.get("context_only", False)),
            notes=str(item.get("notes", "")).strip(),
            source_ref=source_ref,
        )
        bundle.characters[jp] = entry
        for alias in entry.aliases_jp:
            bundle.characters.setdefault(alias, entry)

    # 2. Standard defaults (must be disjoint from exceptions)
    for jp_raw, en_raw in (chars_sec.get("standard_defaults") or {}).items():
        jp = str(jp_raw).strip()
        en = str(en_raw).strip()
        if not jp or not en:
            raise GlossarySchemaError(f"Empty standard_defaults entry: {jp_raw!r}={en_raw!r}")
        if jp in exception_jps:
            raise GlossarySchemaError(
                f"Character key {jp!r} appears in both characters.exceptions and characters.standard_defaults"
            )
        bundle.characters[jp] = GlossaryEntry(
            kind="character",
            jp=jp,
            preferred_en=en,
            enforce="advisory",
            source_ref=source_ref,
        )

    # 3. Unit overrides & non-playable unit labels
    for uid_str, ov in (chars_sec.get("unit_overrides") or {}).items():
        uid = int(uid_str)
        display_en = str(ov.get("display_en", "")).strip()
        base_en = str(ov.get("base_en", "")).strip()
        variant_en = str(ov.get("variant_en", "")).strip()
        if not display_en or not base_en:
            raise GlossarySchemaError(f"unit_overrides[{uid}] missing display_en or base_en")
        bundle.unit_overrides[uid] = UnitOverride(
            unit_id=uid,
            display_en=display_en,
            base_en=base_en,
            variant_en=variant_en,
            notes=str(ov.get("notes", "")).strip(),
        )

    for uid_str, label in (chars_sec.get("non_playable_units") or {}).items():
        uid = int(uid_str)
        lbl = str(label).strip()
        if lbl:
            bundle.non_playable_units[uid] = lbl

    # 4. Variants (normalized key)
    variants_sec = data.get("variants") or {}
    if not isinstance(variants_sec, dict):
        raise GlossarySchemaError(f"Expected object for 'variants' in {resolved}")
    for jp_raw, en_raw in variants_sec.items():
        norm_jp = normalize_variant_jp(str(jp_raw))
        en = str(en_raw).strip()
        if not norm_jp or not en:
            raise GlossarySchemaError(f"Empty variant entry: {jp_raw!r}={en_raw!r}")
        if norm_jp in bundle.variants:
            raise GlossarySchemaError(f"Duplicate normalized variant key: {norm_jp!r}")
        bundle.variants[norm_jp] = en

    # 5. Guilds, terms, nicknames_and_titles
    def _ingest_entries(items: Any, default_kind: str, sec_name: str) -> None:
        if not isinstance(items, list):
            raise GlossarySchemaError(f"Expected array for {sec_name!r} in {resolved}")
        for item in items:
            if not isinstance(item, dict):
                raise GlossarySchemaError(f"Expected object item in {sec_name!r}: {item!r}")
            jp = str(item.get("jp", "")).strip()
            en = str(item.get("en", "")).strip()
            if not jp or not en:
                raise GlossarySchemaError(f"{sec_name} entry missing jp/en: {item!r}")
            kind = str(item.get("kind") or default_kind).strip()
            entry = GlossaryEntry(
                kind=kind,
                jp=jp,
                preferred_en=en,
                aliases_jp=_clean_str_list(item.get("aliases_jp")),
                jp_exclude=_clean_str_list(item.get("jp_exclude")),
                avoid=_clean_str_list(item.get("avoid")),
                enforce=_parse_enforce(item.get("enforce", "advisory"), f"{sec_name}[{jp}]"),
                context_only=bool(item.get("context_only", False)),
                plural_en=str(item.get("plural_en", "")).strip(),
                notes=str(item.get("notes", "")).strip(),
                source_ref=source_ref,
            )
            bundle.terms[jp] = entry

    _ingest_entries(data.get("guilds") or [], "guild", "guilds")
    _ingest_entries(data.get("terms") or [], "term", "terms")
    _ingest_entries(data.get("nicknames_and_titles") or [], "nickname", "nicknames_and_titles")

    # 6. Honorifics
    hon_sec = data.get("honorifics") or {}
    if not isinstance(hon_sec, dict):
        raise GlossarySchemaError(f"Expected object for 'honorifics' in {resolved}")
    for k, v in (hon_sec.get("suffixes") or {}).items():
        ks, vs = str(k).strip(), str(v).strip()
        if ks and vs:
            bundle.honorifics[ks] = vs

    # 7. Character voices
    for item in data.get("character_voices") or []:
        jp_name = str(item.get("jp_name", "")).strip()
        en_name = str(item.get("name", "")).strip()
        if not en_name:
            continue
        excl_ids = {int(x) for x in (item.get("exclude_unit_ids") or [])}
        voice = CharacterVoice(
            name=en_name,
            jp_name=jp_name,
            exclude_unit_ids=excl_ids,
            first_person_jp=_clean_str_list(item.get("first_person_jp")),
            calls_yuuki=str(item.get("calls_yuuki", "")).strip(),
            speech_markers_jp=_clean_str_list(item.get("speech_markers_jp")),
            tone=str(item.get("tone", "")).strip(),
            tl_guidance=str(item.get("tl_guidance", "")).strip(),
        )
        if jp_name:
            bundle.voices_by_jp[jp_name] = voice
        bundle.voices_by_en[en_name.casefold()] = voice

    # 8. Exclusions & guardrails
    guard_sec = data.get("exclusions_and_guardrails") or {}
    if not isinstance(guard_sec, dict):
        raise GlossarySchemaError(f"Expected object for 'exclusions_and_guardrails' in {resolved}")
    for pat_item in guard_sec.get("forbidden_rhs_patterns") or []:
        rid = str(pat_item.get("id", "")).strip()
        pat = str(pat_item.get("pattern", "")).strip()
        reason = str(pat_item.get("reason", "")).strip()
        if rid and pat:
            bundle.forbidden_rhs_patterns.append(
                ForbiddenPattern(
                    rule_id=rid,
                    pattern=pat,
                    reason=reason or f"Forbidden pattern matched ({rid})",
                    compiled=re.compile(pat, re.IGNORECASE),
                )
            )
    bundle.protected_contexts = _clean_str_list(guard_sec.get("protected_contexts"))

    return bundle


def load_and_sync_glossary(
    store: WorkspaceStore,
    *,
    glossary_path: Path | None = None,
    priconne_tl_root: Path | None = None,
    profile: str = GLOSSARY_PROFILE_V2,
    bundle: GlossaryBundle | None = None,
) -> GlossaryBundle:
    """Load canonical v2 glossary bundle and sync terms into mimi.db (fail-closed before write)."""
    validated_profile = require_v2_runtime_profile(profile, operation="load_and_sync_glossary")
    if bundle is None:
        bundle = load_glossary_bundle(
            glossary_path=glossary_path,
            priconne_tl_root=priconne_tl_root,
            profile=validated_profile,
        )
    with store.transaction() as conn:
        conn.execute("DELETE FROM glossary_terms")
        rows: list[tuple[str, str, str, str, str, str, str, str]] = []
        seen_char_jps: set[str] = set()
        for entry in bundle.characters.values():
            if entry.jp in seen_char_jps:
                continue
            seen_char_jps.add(entry.jp)
            rows.append(
                (
                    entry.kind,
                    entry.jp,
                    entry.preferred_en,
                    json.dumps(entry.avoid, ensure_ascii=False),
                    entry.notes,
                    entry.source_ref,
                    entry.enforce,
                    json.dumps(entry.jp_exclude, ensure_ascii=False),
                )
            )
        for entry in bundle.terms.values():
            rows.append(
                (
                    entry.kind,
                    entry.jp,
                    entry.preferred_en,
                    json.dumps(entry.avoid, ensure_ascii=False),
                    entry.notes,
                    entry.source_ref,
                    entry.enforce,
                    json.dumps(entry.jp_exclude, ensure_ascii=False),
                )
            )
        for jp, en in bundle.variants.items():
            rows.append(("variant", jp, en, "[]", "", bundle.source_path or "docs/glossary/glossary.json", "advisory", "[]"))
        conn.executemany(
            "INSERT INTO glossary_terms("
            "kind, jp, preferred_en, avoid_json, notes, source_ref, enforce, jp_exclude_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return bundle


def validate_glossary_against_db(
    *,
    glossary_path: Path,
    derived_db_path: Path,
    profile: str = GLOSSARY_PROFILE_V2,
) -> dict[str, Any]:
    """Verify canonical glossary schema and read-only MasterDB coverage for the selected profile."""
    validated_profile = validate_glossary_profile(profile)
    if validated_profile == GLOSSARY_PROFILE_V3:
        from .glossary_v3_coverage import validate_glossary_v3_against_db

        return validate_glossary_v3_against_db(
            glossary_path=glossary_path,
            derived_db_path=derived_db_path,
        )

    bundle = load_glossary_bundle(glossary_path=glossary_path, profile=validated_profile)
    missing_playable_units: list[dict[str, Any]] = []
    missing_variants: set[str] = set()
    missing_guilds: list[str] = []

    placeholder_names = {"ユニットロール", "宝箱"}
    with open_readonly_sqlite(derived_db_path) as conn:
        for row in conn.execute("SELECT unit_id, unit_name FROM unit_data ORDER BY unit_id"):
            uid = int(row["unit_id"])
            uname = str(row["unit_name"] or "").strip()
            base_jp, variant_jp = split_unit_variant_jp(uname)
            if variant_jp and not bundle.resolve_variant(variant_jp):
                missing_variants.add(variant_jp)
            if uid < 200000 and base_jp not in placeholder_names:
                en_name, stem = bundle.resolve_unit_name(base_jp, variant_jp, uid)
                if not en_name or stem.startswith("Unit_") or (variant_jp and f"({uid})" in en_name):
                    missing_playable_units.append(
                        {"unit_id": uid, "unit_name_jp": uname, "resolved_en": en_name, "stem": stem}
                    )

        for row in conn.execute(
            "SELECT DISTINCT guild FROM unit_profile WHERE guild IS NOT NULL AND guild != '' ORDER BY guild"
        ):
            guild_jp = str(row["guild"]).strip()
            if guild_jp in ("-", "？？？"):
                continue
            if guild_jp not in bundle.terms:
                missing_guilds.append(guild_jp)

    ok = not missing_playable_units and not missing_variants and not missing_guilds
    return {
        "ok": ok,
        "profile": validated_profile,
        "schema_version": 2,
        "glossary_path": str(glossary_path),
        "derived_db_path": str(derived_db_path),
        "characters_loaded": len({e.jp for e in bundle.characters.values()}),
        "variants_loaded": len(bundle.variants),
        "terms_loaded": len(bundle.terms),
        "voices_loaded": len(bundle.voices_by_jp),
        "missing_playable_units": missing_playable_units,
        "missing_variants": sorted(missing_variants),
        "missing_guilds": missing_guilds,
    }
