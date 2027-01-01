"""Lean canonical Global MasterDB translation importer and technical validator."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from mimi.config import (
    DEFAULT_GLOBAL_EXCLUDE_FIELDS,
    GLOSSARY_PROFILE_V4,
    NewlineStripConfig,
    collapse_rhs_newlines,
)
from mimi.db.readonly_snapshot import require_workspace_snapshot_profile
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.glossary.catalog import GlossaryV4Error
from mimi.glossary.contexts import resolve_entry_context
from mimi.glossary.placeholder import GlossaryPlaceholderEngine, avoid_pattern_for_entry
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.ops.protocol import detect_dummy_translation
from mimi.workpack.binding import (
    parse_json_unique_object,
)
from mimi.workpack.materialize import (
    MaterializationContext,
    summarize_v4_key_name_constraints,
)
from mimi.workpack.warning_review import delete_warning_ack
from mimi.xuat.boss_desc import format_boss_description_en, is_boss_description_group
from mimi.xuat.codec import XuatCodecError, escape_xuat_field, parse_xuat_line
from mimi.xuat.rhs_scanner import scan_raw_xuat_line_rhs, scan_translation_rhs, validate_rich_tag_nesting

from .readonly import pinned_sqlite, sha256_file
from .text_utils import (
    contains_japanese,
    decode_db_text,
    extract_placeholders,
    extract_rich_tags,
    format_record_key,
    is_extractable_text,
    sanitize_filename,
)

GLOBAL_MASTERDB_ORIGIN = "global_masterdb"
GLOBAL_IMPORT_META_KEY = "global_masterdb_last_import"
GLOBAL_QUALITY_FILTER_VERSION = 8
GLOBAL_SOURCE_TAG_RE = re.compile(r"^global_master\.db_[A-Za-z0-9._-]+$")
_YYYYMMDD_RE = re.compile(r"^\d{8}$")
_WS_RUN_RE = re.compile(r"\s+")
_ELLIPSIS_RUN_RE = re.compile(r"(?:\u2026+|\.{3,})")
_GLOBAL_VARIANTS = (
    ("デレマス", "(IM@S CG)", "(Deremas)"),
    ("クリスマス", "(Holiday)", "(Christmas)"),
)

# Confirmed Global MasterDB quality exclusions (never blindly import defective Global rows):
# 1. American 12-hour clock (a.m./p.m.) or UTC/US timezone-shifted schedules (must use 24h JST).
_GLOBAL_AMERICAN_TIME_RE = re.compile(
    r"(?:\b\d{1,2}(?::\d{2})?\s*(?:a\.m\.|p\.m\.|am|pm)\b"
    r"|\b(?:UTC|GMT|PST|PDT|EST|EDT|CST|CDT|MST|MDT)\b)",
    re.IGNORECASE,
)
# 2. Popup/navi message windows where Global stripped all \n breaks needed by JP popup boxes.
_GLOBAL_POPUP_NEWLINE_REQUIRED_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("event_navi_comment", "description"),
        ("seven_navi_comment", "description"),
        ("caravan_navi_comment", "description"),
        ("navi_comment", "description"),
        ("login_bonus_detail", "description"),
        ("login_bonus_message_data", "message"),
        ("sd_navi_comment", "description"),
        ("mre_navi_comment", "description"),
        ("empress_sfc_navi_comment", "description"),
        ("sfc_navi_comment", "description"),
        ("sre_announce_data", "comment"),
        ("arcade_list", "description"),
        ("bsm_navi_comment", "description"),
        ("kmk_navi_comment", "description"),
        ("nbb_navi_comment", "description"),
        ("pkb_navi_comment", "description"),
        ("ttk_navi_comment", "description"),
        ("srt_action", "talk_text"),
        ("asm_reaction_data", "message"),
    }
)
# 3. Extended dramatic JP ellipses (4+ … chars) crushed by Global down to a single 3-dot ellipsis.
_JP_EXTENDED_ELLIPSIS_RE = re.compile(r"\u2026{4,}")
_EN_EXTENDED_ELLIPSIS_RE = re.compile(r"(?:\.{4,}|\u2026{2,})")
# 4. Missing Global copy represented only by question marks.
_QUESTION_MARKS_RE = re.compile(r"[?？][?？\s]*")


def check_global_quality_exclusion(
    source_table: str,
    field_path: str,
    live_jp: str,
    global_en: str,
    *,
    newline_strip: NewlineStripConfig | None = None,
) -> str | None:
    """Return a confirmed exclusion reason when a Global row must be skipped for AI translation."""
    if _QUESTION_MARKS_RE.fullmatch(global_en.strip()) and not _QUESTION_MARKS_RE.fullmatch(live_jp.strip()):
        return "question_mark_placeholder"
    if _GLOBAL_AMERICAN_TIME_RE.search(global_en):
        return "american_time_or_timezone"
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    if (
        (source_table, field_path) in _GLOBAL_POPUP_NEWLINE_REQUIRED_FIELDS
        and not nl_cfg.should_strip_rhs(source_table, field_path)
        and "\n" in live_jp
        and "\n" not in global_en
    ):
        return "missing_popup_newlines"
    if _JP_EXTENDED_ELLIPSIS_RE.search(live_jp) and not _EN_EXTENDED_ELLIPSIS_RE.search(global_en):
        return "crushed_extended_ellipsis"
    return None


@dataclass(slots=True)
class GlobalImportResult:
    source_tag: str
    dry_run: bool
    en_db_path: str
    jp_ref_db_path: str
    snapshot_id: int
    pk_candidates: int = 0
    imported_pk: int = 0
    propagated_siblings: int = 0
    overridden_existing: int = 0
    already_current: int = 0
    swapped_entries: int = 0
    swap_replacements: int = 0
    fallback_kept_global: int = 0
    cosmetic_drift_allowed: int = 0
    skipped_semantic_drift: int = 0
    skipped_quality_exclusion: int = 0
    reverted_stale_global: int = 0
    skipped_shared_key_conflict: int = 0
    skipped_protected: int = 0
    skipped_v3_name_constraint: int = 0
    skipped_technical_error: int = 0
    report_json_path: str = ""
    report_md_path: str = ""
    by_field: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_tag": self.source_tag,
            "dry_run": self.dry_run,
            "en_db_path": self.en_db_path,
            "jp_ref_db_path": self.jp_ref_db_path,
            "snapshot_id": self.snapshot_id,
            "pk_candidates": self.pk_candidates,
            "imported_pk": self.imported_pk,
            "propagated_siblings": self.propagated_siblings,
            "overridden_existing": self.overridden_existing,
            "already_current": self.already_current,
            "swapped_entries": self.swapped_entries,
            "swap_replacements": self.swap_replacements,
            "fallback_kept_global": self.fallback_kept_global,
            "cosmetic_drift_allowed": self.cosmetic_drift_allowed,
            "skipped_semantic_drift": self.skipped_semantic_drift,
            "skipped_quality_exclusion": self.skipped_quality_exclusion,
            "reverted_stale_global": self.reverted_stale_global,
            "skipped_shared_key_conflict": self.skipped_shared_key_conflict,
            "skipped_protected": self.skipped_protected,
            "skipped_v3_name_constraint": self.skipped_v3_name_constraint,
            "skipped_technical_error": self.skipped_technical_error,
            "report_json_path": self.report_json_path,
            "report_md_path": self.report_md_path,
            "by_field": dict(sorted(self.by_field.items())),
        }


def derive_global_source_tag(en_db_path: Path, explicit_tag: str = "") -> str:
    """Derive and validate the Global MasterDB attribution tag (e.g. global_master.db_20230330)."""
    cleaned = explicit_tag.strip()
    if cleaned:
        if not GLOBAL_SOURCE_TAG_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid Global source tag {cleaned!r}: must match {GLOBAL_SOURCE_TAG_RE.pattern}"
            )
        return cleaned
    parent_name = en_db_path.parent.name.strip()
    if _YYYYMMDD_RE.fullmatch(parent_name):
        return f"global_master.db_{parent_name}"
    stem = sanitize_filename(en_db_path.stem, "snapshot").replace(" ", "_")
    tag = f"global_master.db_{stem}"
    if not GLOBAL_SOURCE_TAG_RE.fullmatch(tag):
        return "global_master.db_snapshot"
    return tag


def _norm_cosmetic(text: str) -> str:
    s = unicodedata.normalize("NFKC", text)
    s = _WS_RUN_RE.sub("", s)
    return _ELLIPSIS_RUN_RE.sub("...", s)


def classify_jp_drift(archive_jp: str, live_jp: str) -> Literal["EXACT", "COSMETIC", "SEMANTIC"]:
    """Classify JP text drift between archive JP snapshot and live master_cdb_derived.db."""
    if archive_jp == live_jp:
        return "EXACT"
    if _norm_cosmetic(archive_jp) == _norm_cosmetic(live_jp):
        return "COSMETIC"
    return "SEMANTIC"


def _compile_v3_swap_pattern(literal: str, *, en: str, plural_en: str) -> re.Pattern[str]:
    """Mirror validator._compile_v3_avoid_pattern without circular import."""
    body = rf"(?<![A-Za-z0-9'\u2019]){re.escape(literal)}(?![A-Za-z0-9])"
    icase_pat = re.compile(body, re.IGNORECASE)
    if (en and icase_pat.search(en)) or (plural_en and icase_pat.search(plural_en)):
        return re.compile(body)
    return icase_pat


def validate_global_translation(
    entry: Mapping[str, Any],
    en_text: str,
    *,
    expected_source_sha: str | None = None,
) -> tuple[bool, list[str]]:
    """Shared technical-only validator for Global MasterDB translations (Gates 1-4 + RHS/nesting).

    Deliberately omits Gate 5 glossary rejection and warning_review so Global fallback wording
    remains exportable, validatable, and cold-reset bootstrappable.
    """
    errors: list[str] = []
    jp = str(entry["decoded_jp"])
    source_sha = str(entry["source_sha256"])
    cleaned = en_text.strip()

    if expected_source_sha is not None and expected_source_sha != source_sha:
        errors.append("SOURCE_DRIFT: JP source hash changed since import")
    if not cleaned:
        errors.append("EMPTY_TRANSLATION: Translation text is empty")
        return False, errors

    escaped_rhs: str | None = None
    try:
        ek = escape_xuat_field(jp, is_key=True)
        ev = escape_xuat_field(cleaned, is_key=False)
        parsed = parse_xuat_line(f"{ek}={ev}", 1)
        if parsed.kind != "entry" or parsed.decoded_value != cleaned:
            errors.append("CODEC_ROUNDTRIP_FAIL: XUAT round-trip mismatch")
        else:
            escaped_rhs = ev
            raw_scan = scan_raw_xuat_line_rhs(f"{ek}={ev}")
            if raw_scan.has_tl_note:
                errors.append("TL_NOTE_LEAK: Translator note detected in raw RHS")
            if raw_scan.has_xu003:
                errors.append("XU003_TOKEN_LEAK: Forbidden placeholder token detected in raw RHS")
    except XuatCodecError as exc:
        errors.append(f"CODEC_ERROR: {exc}")

    expected_ph = Counter(json.loads(str(entry.get("placeholders_json", "[]"))))
    actual_ph = Counter(extract_placeholders(cleaned))
    if expected_ph != actual_ph:
        errors.append(
            f"PLACEHOLDER_MISMATCH: expected {dict(expected_ph)}, got {dict(actual_ph)}"
        )

    expected_tags = Counter(json.loads(str(entry.get("tags_json", "[]"))))
    actual_tags = Counter(extract_rich_tags(cleaned))
    if expected_tags != actual_tags:
        errors.append(
            f"TAG_MISMATCH: expected {dict(expected_tags)}, got {dict(actual_tags)}"
        )

    nest_res = validate_rich_tag_nesting(cleaned, source_text=jp)
    if not nest_res.ok:
        errors.append(f"TAG_NESTING_ERROR: {nest_res.reason}")

    if contains_japanese(cleaned):
        errors.append("JP_LEAK: Japanese kana/kanji characters remain in English translation")

    dummy_reason = detect_dummy_translation(jp, cleaned)
    if dummy_reason is not None:
        errors.append(f"SUSPECT_DUMMY_TRANSLATION: {dummy_reason}")

    rhs_res = scan_translation_rhs(cleaned, raw_rhs=escaped_rhs)
    if rhs_res.has_tl_note and not any(e.startswith("TL_NOTE_LEAK:") for e in errors):
        errors.append("TL_NOTE_LEAK: Translator note detected in translation value")
    if rhs_res.has_xu003 and not any(e.startswith("XU003_TOKEN_LEAK:") for e in errors):
        errors.append("XU003_TOKEN_LEAK: Forbidden placeholder token detected in translation value")

    return len(errors) == 0, errors


def _normalize_global_en(entry: Mapping[str, Any], en_text: str) -> str:
    en_text = en_text.replace("\u00a0", " ")
    jp = str(entry["decoded_jp"])
    if "オーエド" in jp:
        en_text = re.sub(r"\bOedo\b", "Ooedo", en_text)
    for trigger, old, new in _GLOBAL_VARIANTS:
        if trigger in jp:
            en_text = en_text.replace(old, new)
    if (
        str(entry.get("source_table") or "") == "unit_profile"
        and str(entry.get("field_path") or "") == "voice"
        and "\u30fb" in en_text
    ):
        return en_text.replace("\u30fb", ".")
    return en_text


def apply_best_effort_glossary_swap(
    jp: str,
    en_text: str,
    *,
    entry: Mapping[str, Any],
    glossary: ActiveGlossaryV4,
    engine: GlossaryPlaceholderEngine | None = None,
) -> tuple[str, list[dict[str, str]], bool]:
    """Run logged longest-first v4 avoid swap (enforce='error') strictly inside Global MasterDB import.

    Preserves 100% Global 20230330 coverage with Global fallback on technical failure; isolated from
    Assignment and AI worker pipelines (Owner Decision Q1).
    """
    candidates: list[tuple[str, str, re.Pattern[str], str]] = []
    occ_ctx = resolve_entry_context(
        str(entry.get("source_table") or ""),
        str(entry.get("field_path") or ""),
        str(entry.get("category") or ""),
    )
    active_engine = engine if engine is not None else GlossaryPlaceholderEngine(glossary.rule_view_data)
    try:
        sub = active_engine.substitute(jp, context=occ_ctx, is_regex_line=False)
    except (ValueError, GlossaryV4Error):
        return en_text, [], False

    audit_ids: set[int] = set()
    for item in sub.ledger:
        audit_ids.add(item.source_entry_id)
        audit_ids.add(item.token_id)
    for term in sub.active_unmasked_terms:
        audit_ids.add(int(term["id"]))

    for eid in sorted(audit_ids):
        row = active_engine.entries_by_id.get(eid)
        if not row or row.get("enforce", "advisory") != "error":
            continue
        pref_en = str(row.get("en") or "")
        if not pref_en:
            continue
        for bad in row.get("avoid", ()):
            if not bad:
                continue
            pat = avoid_pattern_for_entry(bad, row)
            candidates.append((bad, pref_en, pat, str(row.get("jp") or "")))

    if not candidates:
        return en_text, [], False

    # Longest avoid literal first so e.g. "Big Bro" precedes "Bro".
    candidates.sort(key=lambda item: (-len(item[0]), item[0], item[3]))
    dedup_seen: set[tuple[str, str]] = set()
    swapped = en_text
    applied: list[dict[str, str]] = []
    for bad, preferred_en, pat, trigger_jp in candidates:
        dk = (bad.casefold(), preferred_en)
        if dk in dedup_seen:
            continue
        dedup_seen.add(dk)
        new_text, count = pat.subn(preferred_en, swapped)
        if count > 0 and new_text != swapped:
            swapped = new_text
            applied.append(
                {
                    "jp": trigger_jp,
                    "from": bad,
                    "to": preferred_en,
                    "count": str(count),
                }
            )

    if not applied:
        return en_text, [], False

    ok, _errs = validate_global_translation(entry, swapped)
    if ok:
        return swapped, applied, False
    return en_text, [], True


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _load_source_table_map(
    conn: sqlite3.Connection,
    present_tables: set[str],
    table_specs: Mapping[str, Any],
    *,
    exclude_set: set[tuple[str, str]],
) -> dict[str, dict[str, dict[str, Any]]]:
    cache: dict[str, dict[str, dict[str, Any]]] = {}
    for tname, tspec in table_specs.items():
        if tspec.get("relation_only") or not tspec.get("fields") or tname not in present_tables:
            continue
        pks: list[str] = list(tspec["pk_columns"])
        cols = _table_columns(conn, tname)
        if not all(c in cols for c in pks):
            continue
        # Resolve canonical derived field -> source column (supports global_column aliasing).
        field_to_src: dict[str, str] = {}
        for fname, fspec in tspec["fields"].items():
            if (tname, fname) in exclude_set:
                continue
            if fname in cols:
                field_to_src[fname] = fname
            else:
                alias = str(fspec.get("global_column") or "").strip() if isinstance(fspec, Mapping) else ""
                if alias and alias in cols:
                    field_to_src[fname] = alias
        if not field_to_src:
            continue
        select_cols = sorted(set(pks) | set(field_to_src.values()))
        select_list = ", ".join(f'"{c}"' for c in select_cols)
        table_map: dict[str, dict[str, Any]] = {}
        for row in conn.execute(f'SELECT {select_list} FROM "{tname}"'):
            raw_rd = dict(row)
            rk = format_record_key(pks, [raw_rd[c] for c in pks])
            mapped: dict[str, Any] = {c: raw_rd[c] for c in pks}
            for fname, src_col in field_to_src.items():
                mapped[fname] = raw_rd[src_col]
            table_map[rk] = mapped
        cache[tname] = table_map
    return cache


def compute_global_import_fingerprint(
    *,
    en_db_path: Path,
    jp_ref_db_path: Path | None,
    source_tag: str,
    snapshot_id: int,
    glossary: ActiveGlossaryV4,
    exclude_fields: Sequence[str],
    exclude_entries: Sequence[str] = (),
    propagate_shared_keys: bool,
    skip_semantic_drift: bool,
    newline_strip: NewlineStripConfig,
    schema_path: Path | None = None,
    source_hashes: tuple[str, str, str] | None = None,
) -> dict[str, Any]:
    """Compute a deterministic fingerprint used by auto_sync() to skip redundant imports."""
    if source_hashes is None:
        en_sha = sha256_file(en_db_path)
        jp_sha = sha256_file(jp_ref_db_path) if jp_ref_db_path is not None and jp_ref_db_path.is_file() else ""
        schema_sha = sha256_file(schema_path) if schema_path is not None and schema_path.is_file() else ""
    else:
        en_sha, jp_sha, schema_sha = source_hashes
    glossary_sha = glossary.tree_sha256
    return {
        "en_db_sha256": en_sha,
        "jp_ref_db_sha256": jp_sha,
        "extraction_schema_sha256": schema_sha,
        "source_tag": source_tag,
        "snapshot_id": snapshot_id,
        "glossary_sha256": glossary_sha,
        "exclude_entries": sorted({spec.strip() for spec in exclude_entries}),
        "exclude_fields": sorted({f.strip() for f in exclude_fields if f.strip()}),
        "propagate_shared_keys": bool(propagate_shared_keys),
        "skip_semantic_drift": bool(skip_semantic_drift),
        "newline_strip_enabled": newline_strip.enabled,
        "lhs_strip_fields": sorted(newline_strip.lhs_fields),
        "rhs_strip_fields": sorted(newline_strip.rhs_fields),
        "global_quality_filter_version": GLOBAL_QUALITY_FILTER_VERSION,
    }


def is_global_import_current(conn: sqlite3.Connection, fingerprint: Mapping[str, Any]) -> bool:
    """Return True if meta['global_masterdb_last_import'] matches the live fingerprint."""
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (GLOBAL_IMPORT_META_KEY,)
    ).fetchone()
    if row is None:
        return False
    try:
        saved = parse_json_unique_object(str(row["value"]), context=f"meta[{GLOBAL_IMPORT_META_KEY}]")
    except ValueError:
        return False
    if not isinstance(saved, dict):
        return False
    saved_fp = saved.get("fingerprint")
    if not isinstance(saved_fp, dict):
        return False
    return saved_fp == dict(fingerprint)


def _write_import_reports(
    reports_dir: Path,
    result: GlobalImportResult,
    *,
    drift_samples: list[dict[str, Any]],
    quality_exclusion_samples: list[dict[str, Any]],
    conflict_samples: list[dict[str, Any]],
    protected_samples: list[dict[str, Any]],
    v3_samples: list[dict[str, Any]],
    tech_error_samples: list[dict[str, Any]],
    swap_samples: list[dict[str, Any]],
) -> tuple[str, str]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / "global_masterdb_import.json"
    md_path = reports_dir / "global_masterdb_import.md"

    payload = {
        "summary": result.to_dict(),
        "semantic_drift_skipped": drift_samples,
        "quality_exclusions_skipped": quality_exclusion_samples,
        "shared_key_conflicts_skipped": conflict_samples,
        "protected_conflicts_skipped": protected_samples,
        "v3_name_constraints_skipped": v3_samples,
        "technical_errors_skipped": tech_error_samples,
        "glossary_swaps_sample": swap_samples[:200],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Global MasterDB Import Report",
        "",
        f"- **Source Tag:** `{result.source_tag}`",
        f"- **Dry Run:** `{result.dry_run}`",
        f"- **Snapshot ID:** `{result.snapshot_id}`",
        f"- **Global EN DB:** `{result.en_db_path}`",
        f"- **Archive JP Ref DB:** `{result.jp_ref_db_path or '(none)'}`",
        "",
        "## Summary",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| PK-matched eligible candidates | {result.pk_candidates:,} |",
        f"| Imported / updated (PK) | {result.imported_pk:,} |",
        f"| Propagated to `key_collapsed_sha` siblings | {result.propagated_siblings:,} |",
        f"| Overrode existing AI/seed/draft rows | {result.overridden_existing:,} |",
        f"| Already current (idempotent skip) | {result.already_current:,} |",
        f"| Entries normalized by glossary swap | {result.swapped_entries:,} ({result.swap_replacements:,} replacement(s)) |",
        f"| Kept Global wording after failed swap | {result.fallback_kept_global:,} |",
        f"| Cosmetic JP drift allowed | {result.cosmetic_drift_allowed:,} |",
        f"| Skipped: semantic JP-revamp drift | {result.skipped_semantic_drift:,} |",
        f"| Skipped: confirmed Global quality exclusions | {result.skipped_quality_exclusion:,} |",
        f"| Reverted prior excluded `global_masterdb` rows | {result.reverted_stale_global:,} |",
        f"| Skipped: internal Global shared-key conflict | {result.skipped_shared_key_conflict:,} |",
        f"| Skipped: protected APPROVED/human conflict | {result.skipped_protected:,} |",
        f"| Skipped: v4 reserved/manual-review name constraint | {result.skipped_v3_name_constraint:,} |",
        f"| Skipped: technical validation error | {result.skipped_technical_error:,} |",
        "",
        "## Written Entries by Field",
        "",
        "| Field | Count |",
        "|---|---:|",
    ]
    for field_key, cnt in sorted(result.by_field.items(), key=lambda x: (-x[1], x[0])):
        lines.append(f"| `{field_key}` | {cnt:,} |")

    def _append_section(title: str, rows: list[dict[str, Any]], fmt_fn: Any) -> None:
        if not rows:
            return
        lines.extend(["", f"## {title} ({len(rows):,})", ""])
        for item in rows[:50]:
            lines.append(f"- {fmt_fn(item)}")
        if len(rows) > 50:
            lines.append(f"- ... ({len(rows) - 50:,} more in `global_masterdb_import.json`)")

    _append_section(
        "Semantic JP Drift Skipped",
        drift_samples,
        lambda x: f"`{x['field']}` `{x['record_key']}`: OLD={x['archive_jp'][:50]!r} vs LIVE={x['live_jp'][:50]!r}",
    )
    _append_section(
        "Confirmed Global Quality Exclusions Skipped",
        quality_exclusion_samples,
        lambda x: f"`{x['field']}` `{x['record_key']}` [{x['reason']}]: EN={x['global_en'][:60]!r}",
    )
    _append_section(
        "Shared-Key Conflicts Skipped",
        conflict_samples,
        lambda x: f"JP={x['jp'][:50]!r}: {x['values'][:3]}",
    )
    _append_section(
        "Protected Conflicts Skipped",
        protected_samples,
        lambda x: f"JP={x['jp'][:50]!r}: protected={x['existing'][:2]} vs global={x['global']!r}",
    )
    _append_section(
        "v4 Name Constraints Skipped",
        v3_samples,
        lambda x: f"JP={x['jp'][:50]!r}: reason={x['reason']}",
    )
    _append_section(
        "Technical Errors Skipped",
        tech_error_samples,
        lambda x: f"`{x['field']}` `{x['record_key']}`: {', '.join(x['errors'][:3])}",
    )

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(json_path), str(md_path)


def import_global_masterdb(
    *,
    store: WorkspaceStore,
    en_db_path: Path,
    schema_path: Path,
    glossary: ActiveGlossaryV4,
    jp_ref_db_path: Path | None = None,
    source_tag: str = "",
    exclude_fields: Sequence[str] = DEFAULT_GLOBAL_EXCLUDE_FIELDS,
    exclude_entries: Sequence[str] = (),
    propagate_shared_keys: bool = True,
    skip_semantic_drift: bool = True,
    force_overwrite_protected: bool = False,
    ctx: MaterializationContext | None = None,
    newline_strip: NewlineStripConfig | None = None,
    reports_dir: Path | None = None,
    dry_run: bool = False,
    copy_snapshot: bool = False,
) -> GlobalImportResult:
    """Import Global MasterDB EN rows as canonical REVIEWED translations with isolated logged swap."""
    if not isinstance(glossary, ActiveGlossaryV4):
        raise TypeError(f"glossary must be ActiveGlossaryV4, got {type(glossary).__name__}")

    snap_info = require_workspace_snapshot_profile(
        store,
        expected_profile=GLOSSARY_PROFILE_V4,
        operation="import_global_masterdb",
        expected_glossary_sha256=glossary.tree_sha256,
        require_snapshot=True,
    )
    assert snap_info is not None

    resolved_tag = derive_global_source_tag(en_db_path, source_tag)
    excluded_entries = {spec.strip() for spec in exclude_entries}
    exclude_set: set[tuple[str, str]] = set()
    for raw_spec in exclude_fields:
        parts = raw_spec.strip().split(".", 1)
        if len(parts) == 2 and parts[0] and parts[1]:
            exclude_set.add((parts[0], parts[1]))

    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    schema_bytes = schema_path.read_bytes()
    schema = json.loads(schema_bytes.decode("utf-8"))
    table_specs: dict[str, Any] = schema.get("tables", {})
    use_jp_ref = jp_ref_db_path is not None and jp_ref_db_path.is_file()

    # Read Global EN (+ optional same-era Archive JP) strictly read-only.
    with pinned_sqlite(en_db_path, copy_snapshot=copy_snapshot) as (en_conn, en_sha):
        en_tables = _existing_tables(en_conn)
        en_cache = _load_source_table_map(en_conn, en_tables, table_specs, exclude_set=exclude_set)

    jp_sha = ""
    ajp_cache: dict[str, dict[str, dict[str, Any]]] = {}
    if use_jp_ref:
        assert jp_ref_db_path is not None
        with pinned_sqlite(jp_ref_db_path, copy_snapshot=copy_snapshot) as (ajp_conn, jp_sha):
            ajp_tables = _existing_tables(ajp_conn)
            ajp_cache = _load_source_table_map(ajp_conn, ajp_tables, table_specs, exclude_set=exclude_set)

    fingerprint = compute_global_import_fingerprint(
        en_db_path=en_db_path,
        jp_ref_db_path=jp_ref_db_path if use_jp_ref else None,
        source_tag=resolved_tag,
        snapshot_id=snap_info.snapshot_id,
        glossary=glossary,
        exclude_fields=exclude_fields,
        exclude_entries=exclude_entries,
        propagate_shared_keys=propagate_shared_keys,
        skip_semantic_drift=skip_semantic_drift,
        newline_strip=nl_cfg,
        schema_path=schema_path,
        source_hashes=(en_sha, jp_sha, hashlib.sha256(schema_bytes).hexdigest()),
    )

    ctx = ctx or MaterializationContext(store, snap_info.preserved_optional_tables, nl_cfg)
    full_ksha_groups = ctx.by_ksha
    meta_by_eid = ctx.meta
    staged_export_values: dict[str, str] = {}

    engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
    result = GlobalImportResult(
        source_tag=resolved_tag,
        dry_run=dry_run,
        en_db_path=str(en_db_path),
        jp_ref_db_path=str(jp_ref_db_path) if use_jp_ref else "",
        snapshot_id=snap_info.snapshot_id,
    )

    drift_samples: list[dict[str, Any]] = []
    quality_exclusion_samples: list[dict[str, Any]] = []
    conflict_samples: list[dict[str, Any]] = []
    protected_samples: list[dict[str, Any]] = []
    v3_samples: list[dict[str, Any]] = []
    tech_error_samples: list[dict[str, Any]] = []
    swap_samples: list[dict[str, Any]] = []

    staged_writes: list[tuple[str, str, str, str, dict[str, Any], bool, str]] = []
    stale_global_eids_to_clear: set[str] = set()

    def _mark_stale_if_global(entry_row: Mapping[str, Any]) -> None:
        if (
            str(entry_row.get("tl_origin") or "") == GLOBAL_MASTERDB_ORIGIN
            and str(entry_row.get("tl_status") or "") != "APPROVED"
        ):
            stale_global_eids_to_clear.add(str(entry_row["entry_id"]))

    for ksha in sorted(full_ksha_groups):
        full_grp = full_ksha_groups[ksha]
        is_boss_grp = is_boss_description_group(full_grp, newline_strip=nl_cfg)
        pk_candidates: list[tuple[dict[str, Any], str]] = []
        had_quality_exclusion = False
        had_semantic_drift = False

        propagation_pool: list[dict[str, Any]] = []
        for row in full_grp:
            tname = str(row["source_table"])
            fname = str(row["field_path"])
            rk = str(row["record_key"])
            if f"{tname}.{fname}:{rk}" in excluded_entries:
                _mark_stale_if_global(row)
                continue
            if (tname, fname) in exclude_set:
                _mark_stale_if_global(row)
                continue
            erow = en_cache.get(tname, {}).get(rk)
            if erow is None or fname not in erow or not is_extractable_text(erow[fname]):
                propagation_pool.append(row)
                continue
            dec_nl = bool(table_specs[tname]["fields"][fname].get("decode_literal_newline", False))
            raw_en = decode_db_text(str(erow[fname]), decode_literal_newline=dec_nl).strip()
            if not raw_en:
                propagation_pool.append(row)
                continue
            if nl_cfg.should_strip_rhs(tname, fname):
                raw_en = collapse_rhs_newlines(raw_en)
            if not raw_en:
                propagation_pool.append(row)
                continue

            result.pk_candidates += 1

            # Exclude defective Global copy before shared-key propagation.
            q_reason = check_global_quality_exclusion(
                tname,
                fname,
                str(row["decoded_jp"]),
                raw_en,
                newline_strip=nl_cfg,
            )
            if q_reason is not None:
                had_quality_exclusion = True
                result.skipped_quality_exclusion += 1
                quality_exclusion_samples.append(
                    {
                        "field": f"{tname}.{fname}",
                        "record_key": rk,
                        "reason": q_reason,
                        "live_jp": str(row["decoded_jp"]),
                        "global_en": raw_en,
                    }
                )
                _mark_stale_if_global(row)
                continue

            # JP-revamp drift detection using archive JP reference DB when available.
            if use_jp_ref:
                arow = ajp_cache.get(tname, {}).get(rk)
                if arow is not None and fname in arow and is_extractable_text(arow[fname]):
                    archive_jp = decode_db_text(str(arow[fname]), decode_literal_newline=dec_nl)
                    drift_kind = classify_jp_drift(archive_jp, str(row["decoded_jp"]))
                    if drift_kind == "COSMETIC":
                        result.cosmetic_drift_allowed += 1
                    elif drift_kind == "SEMANTIC" and skip_semantic_drift:
                        had_semantic_drift = True
                        result.skipped_semantic_drift += 1
                        drift_samples.append(
                            {
                                "field": f"{tname}.{fname}",
                                "record_key": rk,
                                "archive_jp": archive_jp,
                                "live_jp": str(row["decoded_jp"]),
                                "global_en": raw_en,
                            }
                        )
                        _mark_stale_if_global(row)
                        continue

            norm_en = _normalize_global_en(row, raw_en)
            if is_boss_grp:
                norm_en = format_boss_description_en(norm_en)
            propagation_pool.append(row)
            pk_candidates.append((row, norm_en))

        if not pk_candidates:
            if had_quality_exclusion or had_semantic_drift:
                for grp_row in full_grp:
                    _mark_stale_if_global(grp_row)
            continue

        distinct_raw_ens = sorted({en for _r, en in pk_candidates})
        if len(distinct_raw_ens) > 1:
            result.skipped_shared_key_conflict += 1
            conflict_samples.append(
                {
                    "jp": str(pk_candidates[0][0]["decoded_jp"]),
                    "values": distinct_raw_ens,
                    "fields": sorted({f"{r['source_table']}.{r['field_path']}" for r, _ in pk_candidates}),
                }
            )
            continue

        rep_row, base_en = pk_candidates[0]
        pk_eids = {str(r["entry_id"]) for r, _ in pk_candidates}
        swapped_en, applied_swaps, fell_back = apply_best_effort_glossary_swap(
            str(rep_row["decoded_jp"]),
            base_en,
            entry=rep_row,
            glossary=glossary,
            engine=engine,
        )
        if applied_swaps:
            result.swapped_entries += 1
            result.swap_replacements += sum(int(s["count"]) for s in applied_swaps)
            swap_samples.append(
                {
                    "field": f"{rep_row['source_table']}.{rep_row['field_path']}",
                    "record_key": str(rep_row["record_key"]),
                    "swaps": applied_swaps,
                }
            )
        elif fell_back:
            result.fallback_kept_global += 1

        chosen_en = swapped_en

        # Target set: PK-matched rows plus non-excluded, non-vetoed siblings when propagate_shared_keys=True.
        if propagate_shared_keys:
            raw_targets = propagation_pool
        else:
            raw_targets = [r for r, _ in pk_candidates]

        # Ensure every target satisfies newline policy consistently across the shared key group.
        # If any target requires RHS newline stripping, collapse once so export stays conflict-free.
        if any(nl_cfg.should_strip_rhs(str(t["source_table"]), str(t["field_path"])) for t in raw_targets):
            chosen_en = collapse_rhs_newlines(chosen_en)
        elif is_boss_grp:
            chosen_en = format_boss_description_en(chosen_en)

        # Verify target-specific quality exclusions (e.g. missing_popup_newlines, crushed_extended_ellipsis)
        # against every propagation target so shared-key propagation cannot bypass per-target rules.
        targets: list[dict[str, Any]] = []
        for t in raw_targets:
            t_table = str(t["source_table"])
            t_field = str(t["field_path"])
            tq_reason = check_global_quality_exclusion(
                t_table,
                t_field,
                str(t["decoded_jp"]),
                chosen_en,
                newline_strip=nl_cfg,
            )
            if tq_reason is not None:
                result.skipped_quality_exclusion += 1
                quality_exclusion_samples.append(
                    {
                        "field": f"{t_table}.{t_field}",
                        "record_key": str(t["record_key"]),
                        "reason": tq_reason,
                        "live_jp": str(t["decoded_jp"]),
                        "global_en": chosen_en,
                    }
                )
                _mark_stale_if_global(t)
                continue
            targets.append(t)

        if not targets:
            continue

        # v4 character-name constraint safety across FULL ksha group (including excluded name fields).
        nc = summarize_v4_key_name_constraints(full_grp, meta_by_eid)
        if nc.manual_review_entry_ids:
            result.skipped_v3_name_constraint += 1
            v3_samples.append(
                {
                    "jp": str(rep_row["decoded_jp"]),
                    "reason": f"manual_review_entry_ids={list(nc.manual_review_entry_ids[:5])}",
                }
            )
            continue
        if nc.reserved_candidates and (
            len(nc.reserved_candidates) > 1 or nc.reserved_candidates[0] != chosen_en
        ):
            result.skipped_v3_name_constraint += 1
            v3_samples.append(
                {
                    "jp": str(rep_row["decoded_jp"]),
                    "reason": f"reserved={list(nc.reserved_candidates)} vs global={chosen_en!r}",
                }
            )
            continue

        # Protect APPROVED / human-origin siblings across FULL ksha group to prevent ExportConflictError.
        # The legacy force flag cannot bypass authoritative ownership.
        target_ids = {t["entry_id"] for t in targets}
        if targets:
            export_keys = {t["export_key"] for t in targets}
            siblings = {r["entry_id"]: r for r in full_grp}
            for export_key in export_keys:
                siblings.update((r["entry_id"], r) for r in ctx.by_export[export_key])
            divergent_prot = [
                r
                for r in siblings.values()
                if (
                    ctx.protected(r)
                    or (
                        r["entry_id"] not in target_ids
                        and str(r["entry_id"]) not in stale_global_eids_to_clear
                        and r["tl_status"] == "REVIEWED"
                        and r["tl_source_sha256"] == r["source_sha256"]
                    )
                )
                and str(r.get("en_text") or "").strip()
                and (
                    format_boss_description_en(str(r.get("en_text") or "").strip())
                    if is_boss_grp
                    else str(r.get("en_text") or "").strip()
                )
                != chosen_en
            ]
            if any(staged_export_values.get(t["export_key"], chosen_en) != chosen_en for t in targets):
                result.skipped_protected += 1
                continue
            if divergent_prot:
                result.skipped_protected += 1
                protected_samples.append(
                    {
                        "jp": str(rep_row["decoded_jp"]),
                        "existing": sorted({str(r["en_text"]).strip() for r in divergent_prot}),
                        "global": chosen_en,
                    }
                )
                continue

        # Technical-only validation on every target entry in the group.
        group_tech_err: tuple[dict[str, Any], list[str]] | None = None
        for t in targets:
            ok, errs = validate_global_translation(t, chosen_en, expected_source_sha=str(t["source_sha256"]))
            if not ok:
                group_tech_err = (t, errs)
                break
        if group_tech_err is not None:
            bad_row, bad_errs = group_tech_err
            result.skipped_technical_error += 1
            tech_error_samples.append(
                {
                    "field": f"{bad_row['source_table']}.{bad_row['field_path']}",
                    "record_key": str(bad_row["record_key"]),
                    "errors": bad_errs,
                }
            )
            continue

        rep_ref = f"{rep_row['source_table']}:{rep_row['record_key']}:{rep_row['field_path']}"
        val_meta: dict[str, Any] = {
            "ok": True,
            "source": GLOBAL_MASTERDB_ORIGIN,
            "source_tag": resolved_tag,
            "gate5_status": "skipped_global",
        }
        if applied_swaps:
            val_meta["glossary_swaps"] = applied_swaps

        for t in targets:
            eid = str(t["entry_id"])
            is_pk = eid in pk_eids
            ref = f"{resolved_tag}:{rep_ref}" if is_pk else f"{resolved_tag}:prop:{rep_ref}"
            cur_status = str(t.get("tl_status") or "")
            cur_origin = str(t.get("tl_origin") or "")
            cur_ref = str(t.get("tl_origin_ref") or "")
            cur_en = str(t.get("en_text") or "")
            cur_src_sha = str(t.get("tl_source_sha256") or "")
            live_src_sha = str(t["source_sha256"])

            if ctx.protected(t):
                result.skipped_protected += 1
                continue

            if (
                cur_status == "REVIEWED"
                and cur_origin == GLOBAL_MASTERDB_ORIGIN
                and cur_ref == ref
                and cur_src_sha == live_src_sha
                and cur_en == chosen_en
            ):
                result.already_current += 1
                continue

            if cur_status and cur_status != "UNTRANSLATED" and cur_origin != GLOBAL_MASTERDB_ORIGIN:
                result.overridden_existing += 1

            field_key = f"{t['source_table']}.{t['field_path']}"
            staged_export_values[t["export_key"]] = chosen_en
            staged_writes.append((eid, live_src_sha, chosen_en, ref, val_meta, is_pk, field_key))

    now = utc_now_iso()
    staged_eids = {item[0] for item in staged_writes}
    clear_eids = sorted(
        eid for eid in stale_global_eids_to_clear - staged_eids if not ctx.protected(ctx.by_id[eid])
    )
    result.reverted_stale_global = len(clear_eids)

    for _eid, _src_sha, _en, _ref, _val, is_pk, field_key in staged_writes:
        if is_pk:
            result.imported_pk += 1
        else:
            result.propagated_siblings += 1
        result.by_field[field_key] = result.by_field.get(field_key, 0) + 1

    if not dry_run:
        with store.transaction() as conn:
            for eid in clear_eids:
                deleted = conn.execute(
                    "DELETE FROM translations WHERE entry_id = ? AND origin = ? AND status != 'APPROVED' "
                    "AND NOT EXISTS (SELECT 1 FROM translation_history h WHERE h.entry_id=translations.entry_id "
                    "AND (h.status='APPROVED' OR h.origin='human'))",
                    (eid, GLOBAL_MASTERDB_ORIGIN),
                )
                if deleted.rowcount != 1:
                    raise ValueError("Translation ownership changed during Global import")
                delete_warning_ack(conn, eid)
                ctx.by_id[eid].update(
                    tl_status=None,
                    tl_origin=None,
                    tl_origin_ref=None,
                    tl_source_sha256=None,
                    en_text=None,
                )
            for eid, live_src_sha, chosen_en, ref, val_meta, _is_pk, _fkey in staged_writes:
                delete_warning_ack(conn, eid)
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=live_src_sha,
                    en_text=chosen_en,
                    status="REVIEWED",
                    origin=GLOBAL_MASTERDB_ORIGIN,
                    origin_ref=ref,
                    validation=val_meta,
                    now_iso=now,
                    commit=False,
                    allow_overwrite_protected=False,
                )
                ctx.by_id[eid].update(
                    tl_status="REVIEWED",
                    tl_origin=GLOBAL_MASTERDB_ORIGIN,
                    tl_origin_ref=ref,
                    tl_source_sha256=live_src_sha,
                    en_text=chosen_en,
                )
            meta_payload = {
                "fingerprint": fingerprint,
                "imported_at": now,
                "summary": result.to_dict(),
            }
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (GLOBAL_IMPORT_META_KEY, json.dumps(meta_payload, ensure_ascii=False)),
            )

    if reports_dir is not None:
        jpath, mpath = _write_import_reports(
            reports_dir,
            result,
            drift_samples=drift_samples,
            quality_exclusion_samples=quality_exclusion_samples,
            conflict_samples=conflict_samples,
            protected_samples=protected_samples,
            v3_samples=v3_samples,
            tech_error_samples=tech_error_samples,
            swap_samples=swap_samples,
        )
        result.report_json_path = jpath
        result.report_md_path = mpath

    return result
