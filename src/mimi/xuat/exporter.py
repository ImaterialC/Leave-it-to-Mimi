"""Full-tree Text/0_MasterDB/ XUAT exporter with write-ahead manifests and opt-in retirement."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import NewlineStripConfig, collapse_rhs_newlines, strip_lhs_newlines
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.progress import ProgressReporter, get_progress
from mimi.workpack.binding import parse_json_unique_object

from .archiver import (
    ArchiveSummary,
    InterruptedApplyError,
    PlannedRetirement,
    _atomic_write_json,
    _durable_write_bytes,
    _prune_empty_managed_dirs,
    assert_archive_outside_tl_root,
    execute_planned_retirement,
    find_duplicate_lines,
    plan_duplicate_retirement,
    scan_pending_apply_manifests,
    write_retirement_backups,
)
from .boss_desc import boss_lengths, format_boss_description_en
from .codec import (
    XuatCodecError,
    escape_xuat_field,
    format_mimi_header,
    parse_xuat_line,
    split_xuat_lines,
)
from .lookup_forms import compute_four_forms, strip_dotnet_whitespace
from .ownership import (
    ENEMIES_REL_PATH,
    MANAGED_ROOT,
    SKILLS_SHARED_REL_PATH,
    UNITS_SUBDIR,
    OwnershipPlan,
    is_field_sectioned_path,
    resolve_corpus_ownership,
)
from .patterns import (
    PatternRule,
    build_skill_action_regex,
    build_template_regex,
    load_pattern_rules,
    load_template_regex_field_specs,
)
from .rhs_scanner import scan_raw_xuat_line_rhs, scan_translation_rhs, validate_rich_tag_nesting

_SQLITE_IN_CHUNK_SIZE = 500
_ASCII_TO_FULLWIDTH_DIGITS = str.maketrans("0123456789", "０１２３４５６７８９")
_ENEMY_SLOT_INDEX_RE = re.compile(r"(?:main|sp)_skill_([1-9][0-9]*)")
_DISPLAY_ORDER = re.compile(r"\{disp_order=[1-9][0-9]*\}")


def _strip_display_order(text: str) -> tuple[str, str]:
    prefix = _DISPLAY_ORDER.match(text)
    marker = prefix[0] if prefix else ""
    return marker, text.removeprefix(marker)


def expand_enemy_skill_slot_placeholders(
    export_jp: str,
    export_en: str | None,
    enemy_skill_slots: Sequence[str],
) -> tuple[list[tuple[str, str]], list[str]]:
    """Expand runtime '【スキル{0}】' enemy skill literals to concrete full-width/ASCII slot literals.

    PriconneBossDescFixup Rev 4 (ImaterialC/A@8c77a117) captures MasterDB entries 1:1 via native
    UILabel.set_text while keeping 0_MasterDB/Enemies.txt strictly literal-only. Expands JP '{0}'
    -> full-width decimal digits and EN '{0}' -> ASCII decimal digits.
    """
    # None requests a source-only inventory (audit and duplicate prevention).
    marker, body_jp = _strip_display_order(export_jp)
    raw_en = (
        marker + body_jp.replace("【スキル{0}】", "[Skill {0}]")
        if export_en is None
        else export_en
    )
    if not raw_en.startswith(marker):
        return [(export_jp, raw_en)], ["Mismatched enemy display order"]
    body_en = raw_en.removeprefix(marker)
    if "{disp_order" in body_jp or "{disp_order" in body_en:
        return [(export_jp, raw_en)], ["Malformed enemy display order"]

    def spellings(jp: str, en: str) -> list[tuple[str, str]]:
        # Cover both wrapper spellings until a client trace establishes which one survives.
        return [(jp, en), (marker + jp, en)] if marker else [(jp, en)]

    if "{0}" not in body_jp and "{0}" not in body_en:
        return spellings(body_jp, body_en), []
    matches = [_ENEMY_SLOT_INDEX_RE.fullmatch(s) if isinstance(s, str) else None for s in enemy_skill_slots]
    if not matches or not all(matches):
        return [(export_jp, raw_en)], [
            f"Enemy skill '{{0}}' has no main_skill_N/sp_skill_N slot mapping; kept raw template: {export_jp[:40]!r}"
        ]
    slot_nums = sorted({int(m.group(1)) for m in matches if m})
    if (body_jp.count("{0}") != 1 or body_en.count("{0}") != 1
            or re.search(r"[{}]", body_jp.replace("{0}", "") + body_en.replace("{0}", ""))):
        return [(export_jp, raw_en)], [
            f"Enemy skill '{{0}}' has a missing or invalid '{{0}}' placeholder; kept raw template: {export_jp[:40]!r}"
        ]
    expanded: list[tuple[str, str]] = []
    for num in slot_nums:
        num_ascii = str(num)
        num_fw = num_ascii.translate(_ASCII_TO_FULLWIDTH_DIGITS)
        expanded.extend(spellings(body_jp.replace("{0}", num_fw), body_en.replace("{0}", num_ascii)))
    return expanded, []


@dataclass(frozen=True, slots=True)
class ExportValidationViolation:
    code: str
    rel_path: str
    entry_ids: tuple[str, ...]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "rel_path": self.rel_path,
            "entry_ids": list(self.entry_ids),
            "message": self.message,
        }


class ExportValidationError(RuntimeError):
    """Raised when planned export output violates RHS guardrails, tag nesting, or warning review."""

    def __init__(self, violations: list[ExportValidationViolation]) -> None:
        self.violations = violations
        preview = "; ".join(f"{v.rel_path}: {v.code}" for v in violations[:5])
        super().__init__(
            f"Export blocked by {len(violations)} validation violation(s): {preview}"
        )

STATUS_RANK = {
    "UNTRANSLATED": 0,
    "FLAGGED": 0,
    "STALE": 0,
    "SEEDED": 1,
    "DRAFT": 2,
    "REVIEWED": 3,
    "APPROVED": 4,
}


@dataclass(slots=True)
class ExportFilePlan:
    rel_path: str
    category: str
    unit_id: int | None
    tables: list[str]
    lines: list[str]
    entry_count: int
    content: str
    content_sha256: str


@dataclass(slots=True)
class ExportResult:
    run_id: str
    applied: bool
    dry_run: bool
    staged: bool
    output_root: str
    files_planned: int
    entries_exported: int
    entries_skipped_codec: int
    outcome: str = "ok"
    isolated_count: int = 0
    auto_repaired: int = 0
    isolated_items: list[dict[str, Any]] = field(default_factory=list)
    blocked_paths: list[str] = field(default_factory=list)
    blocked_destinations: dict[str, dict[str, str]] = field(default_factory=dict)
    held_count: int = 0
    orphans_pruned: int = 0
    removed_managed_paths: list[str] = field(default_factory=list)
    duplicate_identical_count: int = 0
    duplicate_conflicting_count: int = 0
    duplicate_files_count: int = 0
    archive_summary: ArchiveSummary | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "applied": self.applied,
            "dry_run": self.dry_run,
            "staged": self.staged,
            "output_root": self.output_root,
            "files_planned": self.files_planned,
            "entries_exported": self.entries_exported,
            "entries_skipped_codec": self.entries_skipped_codec,
            "outcome": self.outcome, "isolated_count": self.isolated_count,
            "isolated_items": self.isolated_items, "blocked_paths": self.blocked_paths,
            "blocked_destinations": self.blocked_destinations,
            "exported_entries": self.entries_exported, "exported_files": self.files_planned,
            "auto_repaired": self.auto_repaired, "held_count": self.held_count,
            "isolated_targets": len({eid for i in self.isolated_items for eid in i["entry_ids"]}),
            "isolated_unique_keys": len({i.get("effective_ksha") or tuple(i["entry_ids"]) for i in self.isolated_items}),
            "blocked_files": len(self.blocked_paths), "removed_files": len(self.removed_managed_paths),
            "orphans_pruned": self.orphans_pruned,
            "removed_managed_paths": self.removed_managed_paths,
            "duplicate_identical_count": self.duplicate_identical_count,
            "duplicate_conflicting_count": self.duplicate_conflicting_count,
            "duplicate_files_count": self.duplicate_files_count,
            "archive_summary": self.archive_summary.to_dict() if self.archive_summary else None,
            "warnings": self.warnings,
        }


_RUN_ID_LOCK = threading.Lock()
_RUN_ID_SEQ = 0


def _make_run_id() -> str:
    global _RUN_ID_SEQ
    with _RUN_ID_LOCK:
        _RUN_ID_SEQ += 1
        seq = _RUN_ID_SEQ
        ts = datetime.now(UTC).strftime("run_%Y%m%d_%H%M%S_%f")
    return f"{ts}_{seq:06d}"


def _assert_unique_section_headers(rel_path: str, lines: list[str]) -> None:
    seen: set[str] = set()
    for line in lines:
        if line.startswith("// --- ") and line.endswith(" ---"):
            if line in seen:
                raise RuntimeError(f"Duplicate section header {line!r} emitted in {rel_path}")
            seen.add(line)


def _build_skill_action_regex(jp: str, en: str) -> str | None:
    """Backward-compatible wrapper around patterns.build_skill_action_regex."""
    return build_skill_action_regex(jp, en)


def build_export_plans(
    *,
    store: WorkspaceStore,
    isolate_defects: bool = False,
    min_status: str = "REVIEWED",
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    pattern_rules: list[PatternRule] | None = None,
    allow_vertical_wrap: bool = False,
    verify_dotnet: bool = False,
    include_skill_action_regex: bool = False,
    include_skill_action_literals: bool = False,
    newline_strip: NewlineStripConfig | None = None,
    defer_manual_review_names: bool = False,
    skill_state_path: Path | None = None,
    extraction_schema_path: Path | None = None,
) -> tuple[list[ExportFilePlan], int, list[str], OwnershipPlan]:
    """Compile eligible translations from mimi.db into deterministic Text/0_MasterDB/ plans.

    Always resolves key-level ownership corpus-wide FIRST; optional categories/unit_ids filter
    selects complete target files (for staging/dry-run inspection only).
    Hard-fails via ExportConflictError on divergent EN translations for identical keys/templates.
    """
    min_rank = STATUS_RANK.get(min_status.upper(), STATUS_RANK["REVIEWED"])
    allowed_statuses = [st for st, rk in STATUS_RANK.items() if rk >= min_rank and rk > 0]

    skill_state: dict[str, Any] | None = None
    populated_skill_units: set[int] = set()
    if skill_state_path is not None and skill_state_path.is_file():
        import json as _json

        try:
            loaded_sk = _json.loads(skill_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if isolate_defects:
                raise
            loaded_sk = None
        if isolate_defects and not (isinstance(loaded_sk, dict) and isinstance(loaded_sk.get("groups"), dict)):
            raise ValueError("Invalid skill state")
        if isinstance(loaded_sk, dict) and isinstance(loaded_sk.get("groups"), dict):
            skill_state = loaded_sk
            for g in skill_state["groups"].values():
                if g.get("removed") or g.get("status") != "VERIFIED":
                    continue
                owners = [int(u) for u in (g.get("owner_units") or ())]
                if len(owners) == 1 and (
                    g.get("compiled_rules") or (g.get("en_text") and g.get("compile_patterns"))
                ):
                    populated_skill_units.add(owners[0])

    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    lhs_strip_fields = set(nl_cfg.lhs_fields) if nl_cfg.enabled else set()
    rhs_strip_fields = set(nl_cfg.rhs_fields) if nl_cfg.enabled else set()
    template_regex_specs = load_template_regex_field_specs(extraction_schema_path)

    violations: list[ExportValidationViolation] = []
    validation_json_by_eid: dict[str, str] = {}
    expanded = {}

    def _check_item_validation_json(rel_path: str, item_eids: list[str]) -> None:
        for eid in item_eids:
            raw_vj = validation_json_by_eid.get(eid, "").strip()
            if not raw_vj or raw_vj == "{}":
                continue
            try:
                parsed_vj = parse_json_unique_object(raw_vj, context=f"validation_json[{eid}]")
            except ValueError as exc:
                violations.append(
                    ExportValidationViolation(
                        code="MALFORMED_VALIDATION_JSON",
                        rel_path=rel_path,
                        entry_ids=(eid,),
                        message=str(exc),
                    )
                )
                continue
            if not isinstance(parsed_vj, dict):
                violations.append(
                    ExportValidationViolation(
                        code="MALFORMED_VALIDATION_JSON",
                        rel_path=rel_path,
                        entry_ids=(eid,),
                        message="validation_json must be a JSON object",
                    )
                )
                continue
            wr = parsed_vj.get("warning_review")
            if wr is None:
                continue
            if not isinstance(wr, dict):
                violations.append(
                    ExportValidationViolation(
                        code="MALFORMED_VALIDATION_JSON",
                        rel_path=rel_path,
                        entry_ids=(eid,),
                        message="validation_json.warning_review must be a JSON object",
                    )
                )
                continue
            req = wr.get("required")
            ack = wr.get("acknowledged")
            if type(req) is not bool or type(ack) is not bool:
                violations.append(
                    ExportValidationViolation(
                        code="MALFORMED_VALIDATION_JSON",
                        rel_path=rel_path,
                        entry_ids=(eid,),
                        message="validation_json.warning_review.required/acknowledged must be booleans",
                    )
                )
                continue
            if req and not ack:
                violations.append(
                    ExportValidationViolation(
                        code="UNACKNOWLEDGED_WARNING_REVIEW",
                        rel_path=rel_path,
                        entry_ids=(eid,),
                        message="Translation has unacknowledged v3 Gate 5 warning review",
                    )
                )

    def _check_output_guards(
        rel_path: str,
        item_eids: tuple[str, ...],
        *,
        en_text: str,
        rule_line: str,
        source_text: str | None,
    ) -> None:
        raw_scan = scan_raw_xuat_line_rhs(rule_line)
        dec_scan = scan_translation_rhs(en_text)
        if raw_scan.has_tl_note or dec_scan.has_tl_note:
            violations.append(
                ExportValidationViolation(
                    code="TL_NOTE_LEAK",
                    rel_path=rel_path,
                    entry_ids=item_eids,
                    message="Translator note ('TL Note:') detected in planned export output",
                )
            )
        if raw_scan.has_xu003 or dec_scan.has_xu003:
            violations.append(
                ExportValidationViolation(
                    code="XU003_TOKEN_LEAK",
                    rel_path=rel_path,
                    entry_ids=item_eids,
                    message="Forbidden placeholder/token leak (XU003) detected in planned export output",
                )
            )
        nest_res = validate_rich_tag_nesting(en_text, source_text=source_text)
        if not nest_res.ok:
            violations.append(
                ExportValidationViolation(
                    code="TAG_NESTING_ERROR",
                    rel_path=rel_path,
                    entry_ids=item_eids,
                    message=nest_res.reason,
                )
            )

    from mimi.workpack.validator import detect_wire_echo_leak

    def candidate_error(path, row, rule):
        start = len(violations)
        try:
            if rule is not None:
                ids = (rule.rule_id,)
                en, source = rule.replacement, None
                line = rule.format_xuat_line()
            else:
                eid = row["entry_id"]
                ids = (eid,)
                validation_json_by_eid[eid] = str(row["validation_json"] or "")
                _check_item_validation_json(path, [eid])
                en, source = row["en_text"].strip(), row["decoded_jp"]
                line = "key=" + escape_xuat_field(en, is_key=False)
            echo = detect_wire_echo_leak(source or "", en)
            if echo:
                return "WIRE_ECHO_LEAK", echo
            _check_output_guards(path, ids, en_text=en, rule_line=line, source_text=source)
            if len(violations) > start:
                return violations[start].code, violations[start].message
        except XuatCodecError as exc:
            return "CODEC_ROUNDTRIP_FAIL", str(exc)
        finally:
            del violations[start:]
        return None

    ownership_plan = resolve_corpus_ownership(
        isolate_defects=isolate_defects, candidate_error=candidate_error,
        store=store,
        allowed_statuses=allowed_statuses,
        pattern_rules=pattern_rules,
        verify_dotnet=verify_dotnet,
        include_skill_action_regex=include_skill_action_regex,
        include_skill_action_literals=include_skill_action_literals,
        newline_strip=nl_cfg,
        defer_manual_review_names=defer_manual_review_names,
        populated_skill_units=populated_skill_units,
    )

    cat_filter = set(categories) if categories else None
    uid_filter = set(unit_ids) if unit_ids else None

    plans: list[ExportFilePlan] = []
    skipped_codec = 0
    warnings = list(ownership_plan.warnings)


    # Independent SOURCE_DRIFT check across ownership_plan.drifted_entries (catches all-drifted files!)
    for d in ownership_plan.drifted_entries:
        if cat_filter is not None and d.category not in cat_filter:
            continue
        if uid_filter is not None and d.unit_id not in uid_filter:
            continue
        violations.append(
            ExportValidationViolation(
                code="SOURCE_DRIFT",
                rel_path=d.rel_path,
                entry_ids=(d.entry_id,),
                message=d.reason,
            )
        )

    # Collect entry_ids ONLY from literal and skill_action_regex items (never pattern_rule.entry_ids,
    # which represent covered untranslated/unexported rows).
    selected_entry_ids: set[str] = set()
    literal_owners: dict[str, tuple[str, str]] = {}
    for rel_path in sorted(ownership_plan.items_by_file.keys()):
        items = ownership_plan.items_by_file[rel_path]
        category, uid = ownership_plan.file_meta[rel_path]
        if cat_filter is not None and category not in cat_filter:
            if not any(i.category in cat_filter or bool(i.source_categories & cat_filter) for i in items):
                continue
        if uid_filter is not None and uid not in uid_filter:
            continue
        for item in items:
            if item.kind in ("literal", "skill_action_regex", "template_regex"):
                selected_entry_ids.update(item.entry_ids)

    # Chunk IN (...) queries to stay safely below SQLite's bind-parameter limit on full exports.

    ordered_eids = sorted(selected_entry_ids)
    for start in range(0, len(ordered_eids), _SQLITE_IN_CHUNK_SIZE):
        chunk = ordered_eids[start : start + _SQLITE_IN_CHUNK_SIZE]
        ph = ",".join("?" for _ in chunk)
        for vrow in store.conn.execute(
            f"SELECT entry_id, validation_json FROM translations WHERE entry_id IN ({ph})",
            chunk,
        ).fetchall():
            validation_json_by_eid[str(vrow["entry_id"])] = str(vrow["validation_json"] or "")

    for rel_path in sorted(ownership_plan.items_by_file.keys()):
        items = ownership_plan.items_by_file[rel_path]
        category, uid = ownership_plan.file_meta[rel_path]
        if cat_filter is not None and category not in cat_filter:
            if not any(i.category in cat_filter or bool(i.source_categories & cat_filter) for i in items):
                continue
        if uid_filter is not None and uid not in uid_filter:
            continue

        tables = sorted({i.source_table for i in items if i.source_table})
        header = format_mimi_header(category=category, tables=tables, unit_id=uid)

        lines: list[str] = [header, ""]
        seen_rules: set[str] = set()
        seen_literal_shas: set[str] = set()
        current_section = ""
        is_catalog_file = not is_field_sectioned_path(rel_path)
        exported_in_file = 0
        literal_buf_section = ""
        literal_buf: list[tuple[Any, str]] = []

        def _flush_literal_section(lines: list[str] = lines, is_catalog_file: bool = is_catalog_file) -> None:
            nonlocal current_section, literal_buf_section, literal_buf
            if not literal_buf:
                literal_buf_section = ""
                return
            sec = literal_buf_section
            if current_section:
                lines.append("")
            lines.append(f"// --- {sec} ---")
            current_section = sec

            non_global: list[tuple[Any, str]] = []
            global_by_tag: dict[str, list[tuple[Any, str]]] = {}
            for buf_item, buf_line in literal_buf:
                gtag = buf_item.global_source_tag
                if gtag:
                    global_by_tag.setdefault(gtag, []).append((buf_item, buf_line))
                else:
                    non_global.append((buf_item, buf_line))

            emitted_any = False
            prev_gk = ""
            for buf_item, buf_line in non_global:
                if is_catalog_file and prev_gk and buf_item.record_group_key != prev_gk:
                    lines.append("")
                lines.append(buf_line)
                prev_gk = buf_item.record_group_key
                emitted_any = True

            for tag in sorted(global_by_tag):
                if emitted_any:
                    lines.append("")
                lines.append(f"// ({tag})")
                prev_gk = ""
                for buf_item, buf_line in global_by_tag[tag]:
                    if is_catalog_file and prev_gk and buf_item.record_group_key != prev_gk:
                        lines.append("")
                    lines.append(buf_line)
                    prev_gk = buf_item.record_group_key
                    emitted_any = True

            literal_buf = []
            literal_buf_section = ""

        for item in items:
            before = len(violations)
            if rel_path == ENEMIES_REL_PATH and item.kind != "literal":
                raise ValueError(f"Non-literal item forbidden in {ENEMIES_REL_PATH}")
            if item.kind == "pattern_rule" and item.pattern_rule is not None:
                _flush_literal_section()
                try:
                    rule_line = item.pattern_rule.format_xuat_line()
                except XuatCodecError as exc:
                    if isolate_defects:
                        violations.append(ExportValidationViolation(
                            "CODEC_ROUNDTRIP_FAIL", rel_path, tuple(item.entry_ids), "Cannot encode item"))
                    skipped_codec += 1
                    warnings.append(f"Pattern codec skip ({item.pattern_rule.rule_id}): {exc}")
                    continue
                if rule_line in seen_rules:
                    continue
                seen_rules.add(rule_line)
                # Pattern rules have regex LHS (never pass regex pattern as source_text to tag nesting)
                # and are not bound to individual translation validation_json rows.
                _check_output_guards(
                    rel_path,
                    (item.pattern_rule.rule_id,),
                    en_text=item.pattern_rule.replacement,
                    rule_line=rule_line,
                    source_text=None,
                )
                if isolate_defects and len(violations) != before:
                    continue
                section = "Pattern Rules (Curated)"
                if section != current_section:
                    if current_section:
                        lines.append("")
                    lines.append(f"// --- {section} ---")
                    current_section = section
                lines.append(rule_line)
                exported_in_file += 1
                continue

            if item.kind == "template_regex":
                _flush_literal_section()
                tr_kind, tr_cap = template_regex_specs.get(
                    (item.source_table, item.field_path), ("r", "auto")
                )
                rule_line = build_template_regex(
                    item.decoded_jp,
                    item.en_text,
                    kind=tr_kind,
                    capture_mode=tr_cap,
                    verify_dotnet=verify_dotnet,
                )
                if not rule_line:
                    if isolate_defects:
                        violations.append(ExportValidationViolation(
                            "CODEC_ROUNDTRIP_FAIL", rel_path, tuple(item.entry_ids), "Cannot encode item"))
                    skipped_codec += 1
                    warnings.append(f"Template regex skip: {item.decoded_jp[:40]!r}")
                    continue
                if rule_line in seen_rules:
                    continue
                seen_rules.add(rule_line)
                _check_item_validation_json(rel_path, item.entry_ids)
                _check_output_guards(
                    rel_path,
                    tuple(item.entry_ids),
                    en_text=item.en_text,
                    rule_line=rule_line,
                    source_text=item.decoded_jp,
                )
                if isolate_defects and len(violations) != before:
                    continue
                section = f"{item.source_table}.{item.field_path} (template regex)"
                if section != current_section:
                    if current_section:
                        lines.append("")
                    lines.append(f"// --- {section} ---")
                    current_section = section
                if item.global_source_tag:
                    lines.append(f"// ({item.global_source_tag})")
                if item.entry_ids and item.source_sha256:
                    lines.append(f"// mimi:tr={item.entry_ids[0][:16]}:{item.source_sha256[:16]}")
                lines.append(rule_line)
                exported_in_file += 1
                continue

            if item.kind == "skill_action_regex":
                _flush_literal_section()
                if not include_skill_action_regex:
                    continue
                rule_line = build_skill_action_regex(
                    item.decoded_jp,
                    item.en_text,
                    allow_vertical_wrap=allow_vertical_wrap,
                    verify_dotnet=verify_dotnet,
                )
                if not rule_line:
                    if isolate_defects:
                        violations.append(ExportValidationViolation(
                            "CODEC_ROUNDTRIP_FAIL", rel_path, tuple(item.entry_ids), "Cannot encode item"))
                    skipped_codec += 1
                    warnings.append(f"Skill action regex skip: {item.decoded_jp[:40]!r}")
                    continue
                if rule_line in seen_rules:
                    continue
                seen_rules.add(rule_line)
                _check_item_validation_json(rel_path, item.entry_ids)
                _check_output_guards(
                    rel_path,
                    tuple(item.entry_ids),
                    en_text=item.en_text,
                    rule_line=rule_line,
                    source_text=item.decoded_jp,
                )
                if isolate_defects and len(violations) != before:
                    continue
                section = f"{item.source_table}.{item.field_path} (regex)"
                if section != current_section:
                    if current_section:
                        lines.append("")
                    lines.append(f"// --- {section} ---")
                    current_section = section
                lines.append(rule_line)
                exported_in_file += 1
                continue

            # Standard literal entry (with deterministic {0} slot expansion for enemy skill_data.description)
            item_fields = item.source_fields or frozenset({f"{item.source_table}.{item.field_path}"})
            base_jp = (
                strip_lhs_newlines(item.decoded_jp)
                if lhs_strip_fields and item_fields <= lhs_strip_fields
                else item.decoded_jp
            )
            base_en = (
                collapse_rhs_newlines(item.en_text)
                if rhs_strip_fields and item_fields <= rhs_strip_fields
                else item.en_text
            )
            if rel_path == ENEMIES_REL_PATH and item.boss_description:
                base_en = format_boss_description_en(base_en)
            if (
                rel_path == ENEMIES_REL_PATH
                and any(token in base_jp or token in base_en for token in ("{0}", "{disp_order"))
            ):
                pairs, exp_warnings = expand_enemy_skill_slot_placeholders(
                    base_jp, base_en, item.enemy_skill_slots
                )
                _, header_jp = _strip_display_order(base_jp)
                _, header_en = _strip_display_order(base_en)
                bad_header = (
                    ("{0}" in header_jp or "{0}" in header_en)
                    and (
                        header_jp.partition("\n")[0] != "【スキル{0}】"
                        or header_en.partition("\n")[0] != "[Skill {0}]"
                    )
                )
                if exp_warnings or bad_header or "skill_data.description" not in item_fields:
                    violations.append(ExportValidationViolation(
                        "INVALID_ENEMY_SLOT", rel_path, tuple(item.entry_ids),
                        "Enemy skill needs complete slot mappings and matching placeholders"))
                    continue
            else:
                pairs = [(base_jp, base_en)]

            section = item.source_table if is_catalog_file else f"{item.source_table}.{item.field_path}"
            for export_jp, export_en in pairs:
                before = len(violations)
                if item.boss_description:
                    lengths = boss_lengths(export_jp, export_en)
                    if lengths.source_over_limit:
                        warnings.append(
                            f"{item.record_group_key} exceeds XUAT source limit {lengths.limit} "
                            f"(UTF-16 JP={lengths.jp_utf16}, EN={lengths.en_utf16}). Verify literal lookup."
                        )
                try:
                    ek = escape_xuat_field(export_jp, is_key=True)
                    ev = escape_xuat_field(export_en, is_key=False)
                except XuatCodecError as exc:
                    if isolate_defects or rel_path == ENEMIES_REL_PATH:
                        violations.append(ExportValidationViolation(
                            "CODEC_ROUNDTRIP_FAIL", rel_path, tuple(item.entry_ids), "Cannot encode item"))
                    skipped_codec += 1
                    warnings.append(f"Codec skip ({export_jp[:30]!r}): {exc}")
                    continue
                forms = compute_four_forms(export_jp)

                literal_line = f"{ek}={ev}"
                rt = parse_xuat_line(literal_line, 1)
                expected_key = strip_dotnet_whitespace(export_jp)
                if rt.kind != "entry" or rt.decoded_key != expected_key or rt.decoded_value != export_en:
                    violations.append(
                        ExportValidationViolation(
                            code="CODEC_ROUNDTRIP_FAIL",
                            rel_path=rel_path,
                            entry_ids=tuple(item.entry_ids),
                            message="Emitted literal XUAT line failed exact round-trip verification",
                        )
                    )
                    continue
                _check_item_validation_json(rel_path, item.entry_ids)
                _check_output_guards(
                    rel_path,
                    tuple(item.entry_ids),
                    en_text=export_en,
                    rule_line=literal_line,
                    source_text=export_jp,
                )

                if isolate_defects:
                    if len(violations) != before:
                        continue
                    rank = min(ownership_plan.ranks[e] for e in item.entry_ids)
                    expanded.setdefault(forms.trimmed_collapsed_sha, []).append(
                        (rank, export_en, rel_path, literal_line, item.entry_ids))
                else:
                    key = forms.trimmed_collapsed_sha
                    prior = literal_owners.setdefault(key, (rel_path, export_en))
                    if ENEMIES_REL_PATH in (prior[0], rel_path) and prior != (rel_path, export_en):
                        violations.append(ExportValidationViolation(
                            "ENEMY_LITERAL_COLLISION", rel_path, tuple(item.entry_ids),
                            "Enemy literal collides with a different translation or destination"))
                    if key in seen_literal_shas:
                        continue
                    seen_literal_shas.add(key)
                if literal_buf and section != literal_buf_section:
                    _flush_literal_section()
                literal_buf_section = section
                literal_buf.append((item, literal_line))
                exported_in_file += 1

        _flush_literal_section()

        if exported_in_file == 0:
            continue
        _assert_unique_section_headers(rel_path, lines)
        content = "\n".join(lines) + "\n"
        plans.append(
            ExportFilePlan(
                rel_path=rel_path,
                category=category,
                unit_id=uid,
                tables=tables,
                lines=lines,
                entry_count=exported_in_file,
                content=content,
                content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            )
        )

    if isolate_defects:
        # Resolve after expansion, across every file, before identical-line deduplication.
        from collections import Counter

        discard = Counter()
        for sha, rows in expanded.items():
            if len(rows) == 1:
                continue
            best = min(r[0] for r in rows)
            values = {r[1] for r in rows if r[0] == best}
            kept = False
            for rank, en, path, line, ids in rows:
                if len(values) == 1 and rank == best and not kept:
                    kept = True
                    continue
                discard[path, line] += 1
                if len(values) > 1 or en not in values:
                    ownership_plan.isolated_items.append(dict(
                        entry_ids=ids, effective_ksha=sha, rel_path=path,
                        reason_code="CONFLICT_UNRESOLVABLE", reason_detail="Expanded literal collision"))
        for file in plans:
            retained = []
            for line in file.lines:
                if discard[file.rel_path, line]:
                    discard[file.rel_path, line] -= 1
                    file.entry_count -= 1
                else:
                    retained.append(line)
            file.lines = retained
            file.content = "\n".join(retained) + "\n"
            file.content_sha256 = hashlib.sha256(file.content.encode()).hexdigest()
        plans = [file for file in plans if file.entry_count]

    # Merge verified Mimi skill-effect rules into Units/<Unit>.txt & Skills_Shared.txt
    if skill_state is not None:
        from mimi.skill.workflow import compile_group_en_from_state_record

        unit_stems: dict[int, str] = {
            int(r["unit_id"]): str(r["file_stem"])
            for r in store.conn.execute("SELECT unit_id, file_stem FROM units").fetchall()
        }
        skills_by_file: dict[str, tuple[str, int | None, list[tuple[str, str, list[str]]]]] = {}
        for g in sorted(
            skill_state["groups"].values(),
            key=lambda x: (
                int((x.get("skill_ids") or [0])[0]),
                str(x.get("group_id") or ""),
            ),
        ):
            if g.get("removed") or g.get("status") != "VERIFIED":
                continue
            compiled_rules: list[str] = []
            if g.get("en_text") and g.get("compile_patterns"):
                try:
                    compiled_rules = [
                        str(r)
                        for r in compile_group_en_from_state_record(g, str(g["en_text"]))["compiled_rules"]
                        if str(r).strip()
                    ]
                except ValueError:
                    compiled_rules = []
            if not compiled_rules and not (isolate_defects and g.get("en_text") and g.get("compile_patterns")):
                compiled_rules = [str(r) for r in (g.get("compiled_rules") or ()) if str(r).strip()]
            if not compiled_rules and not isolate_defects:
                continue
            owners = [int(u) for u in (g.get("owner_units") or ())]
            if len(owners) == 1:
                suid = owners[0]
                stem = unit_stems.get(suid, f"Unit_{suid}")
                srel = f"{UNITS_SUBDIR}/{stem}.txt"
                scat = "Units"
            else:
                suid = None
                srel = SKILLS_SHARED_REL_PATH
                scat = "Skills_Shared"
            ownership_plan.all_active_target_files.add(srel)
            if cat_filter is not None and scat not in cat_filter and "Skills" not in cat_filter and "SkillEffects" not in cat_filter:
                continue
            if uid_filter is not None and suid not in uid_filter:
                continue
            gid = str(g["group_id"])
            ownership_plan.skill_sources[gid] = str(g.get("group_content_sha256") or "")
            if not compiled_rules:
                violations.append(ExportValidationViolation(
                    "SKILL_COMPILE_FAILED", srel, (gid,), "No valid compiled rules for verified group"))
                continue
            sha16 = str(g.get("group_content_sha256") or "")[:16]
            bucket = skills_by_file.setdefault(srel, (scat, suid, []))
            bucket[2].append((gid, sha16, compiled_rules))

        plans_by_rel = {p.rel_path: p for p in plans}
        for srel in sorted(skills_by_file):
            scat, suid, entries_list = skills_by_file[srel]
            existing_plan = plans_by_rel.get(srel)
            if existing_plan is None:
                hdr = format_mimi_header(category=scat, tables=["skill_effects"], unit_id=suid)
                lines_buf: list[str] = [hdr, ""]
                tables_buf = ["skill_effects"]
                entry_cnt = 0
            else:
                lines_buf = list(existing_plan.lines)
                tables_buf = sorted(set(existing_plan.tables) | {"skill_effects"})
                entry_cnt = existing_plan.entry_count
                if lines_buf and lines_buf[-1] != "":
                    lines_buf.append("")

            lines_buf.append("// --- Skill Effects (Whole-Popup Regex) ---")
            seen_srules: set[str] = set()
            added = 0
            for gid, sha16, rule_lines in entries_list:
                for rline in rule_lines:
                    if rline in seen_srules:
                        continue
                    seen_srules.add(rline)
                    before = len(violations)
                    parsed_rule = parse_xuat_line(rline, 1)
                    rule_rhs = (
                        parsed_rule.decoded_value
                        if parsed_rule.kind == "regex"
                        else (rline.split("=", 1)[1] if "=" in rline else "")
                    )
                    _check_output_guards(
                        srel,
                        (gid,),
                        en_text=rule_rhs,
                        rule_line=rline,
                        source_text=None,
                    )
                    if isolate_defects and (parsed_rule.kind != "regex" or detect_wire_echo_leak("", rule_rhs)):
                        violations.append(ExportValidationViolation(
                            "CODEC_ROUNDTRIP_FAIL", srel, (gid,), "Invalid skill regex"))
                    if isolate_defects and len(violations) != before:
                        continue
                    if sha16:
                        lines_buf.append(f"// mimi:sk={gid}:{sha16}")
                    lines_buf.append(rline)
                    added += 1

            if added == 0:
                continue
            _assert_unique_section_headers(srel, lines_buf)
            content = "\n".join(lines_buf) + "\n"
            updated_plan = ExportFilePlan(
                rel_path=srel,
                category=scat,
                unit_id=suid,
                tables=tables_buf,
                lines=lines_buf,
                entry_count=entry_cnt + added,
                content=content,
                content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            )
            plans_by_rel[srel] = updated_plan

        plans = [plans_by_rel[k] for k in sorted(plans_by_rel)]

    if isolate_defects:
        for v in violations:
            ownership_plan.isolated_items.append(dict(
                entry_ids=list(v.entry_ids), rel_path=v.rel_path, reason_code=v.code,
                effective_ksha=ownership_plan.effective_keys.get(v.entry_ids[0], "") if v.entry_ids else "",
                key_preview="", reason_detail=v.message))
    elif violations:
        raise ExportValidationError(violations)

    from mimi.repair.sources import OUTPUT
    if any(p.rel_path.casefold() == OUTPUT.casefold() for p in plans):
        raise ValueError(f"Reserved independent ConstText output: {OUTPUT}")
    return plans, skipped_codec, warnings, ownership_plan


def _human_revisions(store: WorkspaceStore, ownership: OwnershipPlan, targets: set) -> set:
    """Allow an explicit human revision only for its own prior export and source."""
    revisions = set()
    previous = {}
    for eid, jp, old, new in store.conn.execute("""
        SELECT e.entry_id, e.decoded_jp, h.en_text, t.en_text
        FROM translations t
        JOIN entries e ON e.entry_id=t.entry_id AND e.source_sha256=t.source_sha256
        JOIN translation_history h ON h.entry_id=t.entry_id AND h.source_sha256=t.source_sha256
        WHERE t.origin='human' AND t.status IN ('REVIEWED', 'APPROVED')
          AND e.presence_status='ACTIVE' AND h.en_text<>t.en_text
    """):
        previous.setdefault(eid, []).append((jp, old, new))
    if previous:
        for rel, items in ownership.items_by_file.items():
            for item in items:
                if item.kind != "literal" or len(item.entry_ids) != 1:
                    continue
                for jp, old, new in previous.get(item.entry_ids[0], ()):
                    if (rel, jp, new) in targets and item.decoded_jp == jp and item.en_text == new:
                        revisions.add((rel, jp, old))
    return revisions


def _extract_projected_key_map(plans: list[ExportFilePlan]) -> dict[str, tuple[str, str]]:
    projected: dict[str, tuple[str, str]] = {}
    for p in plans:
        for idx, line in enumerate(p.lines, start=1):
            parsed = parse_xuat_line(line, idx)
            if parsed.kind == "entry" and parsed.decoded_key:
                forms = compute_four_forms(parsed.decoded_key)
                projected[forms.trimmed_collapsed_sha] = (p.rel_path, parsed.decoded_value)
    return projected


def compute_managed_orphans(
    *,
    store: WorkspaceStore,
    planned_paths: set[str],
    all_active_target_files: set[str],
    min_status: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Compute --min-status-safe managed orphan files under 0_MasterDB/ (shared by export & effective-map)."""
    known_managed: dict[str, dict[str, Any]] = {
        str(r["rel_path"]): dict(r)
        for r in store.conn.execute("SELECT * FROM managed_files").fetchall()
    }
    cur_min_rank = STATUS_RANK.get(min_status.upper(), STATUS_RANK["REVIEWED"])
    orphans: list[dict[str, Any]] = []
    warnings: list[str] = []
    for rel, mrow in sorted(known_managed.items()):
        if mrow["category"] == "consttext":
            continue
        if not rel.startswith(f"{MANAGED_ROOT}/") or rel in planned_paths:
            continue
        prev_min_rank = STATUS_RANK.get(
            str(mrow.get("min_status", "REVIEWED")).upper(), STATUS_RANK["REVIEWED"]
        )
        # Safe to prune iff routed file is no longer in active corpus OR current min_status is not stricter
        if rel not in all_active_target_files or cur_min_rank <= prev_min_rank:
            orphans.append(mrow)
        else:
            warnings.append(
                f"Preserved {rel} (exported at {mrow.get('min_status')}, stricter --min-status {min_status} active)"
            )
    return orphans, warnings


def export_translations(
    *,
    store: WorkspaceStore,
    tl_root: Path,
    tl_text_dir: Path,
    staging_dir: Path,
    archive_dir: Path,
    pattern_rules_path: Path | None = None,
    isolate_defects: bool = False,
    min_status: str = "REVIEWED",
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    apply_to_tl: bool = False,
    dry_run: bool = False,
    stage: bool = False,
    force_overwrite_manual: bool = False,
    confirmed_destinations: dict[str, dict[str, str]] | None = None,
    reconcile_missing: bool = False,
    retire_duplicates: str = "none",  # "none" | "identical" | "all"
    allow_vertical_wrap: bool = False,
    verify_dotnet: bool = False,
    include_skill_action_regex: bool = False,
    include_skill_action_literals: bool = False,
    newline_strip: NewlineStripConfig | None = None,
    defer_manual_review_names: bool = False,
    skill_state_path: Path | None = None,
    extraction_schema_path: Path | None = None,
    skip_unmanaged_scan: bool = False,
    progress: ProgressReporter | None = None,
) -> ExportResult:
    """Export translations to dry-run preview, staging, or full Text/0_MasterDB/ apply.

    - --dry-run writes ZERO files anywhere.
    - --apply ALWAYS emits the complete Text/0_MasterDB/ tree (rejects partial filters).
    - Default retire_duplicates='none' is strictly non-mutating on unmanaged files.
    """
    retire_mode = retire_duplicates.lower()
    if retire_mode not in ("none", "identical", "all"):
        raise ValueError(f"Unsupported retire_duplicates mode: {retire_duplicates!r}")

    if apply_to_tl and not dry_run and (categories or unit_ids):
        raise ValueError(
            "Partial --category / --unit filters are not allowed with --apply. "
            "Always emit the full Text/0_MasterDB/ tree on --apply (use --dry-run or --stage for filtered inspection)."
        )

    rules = load_pattern_rules(pattern_rules_path)
    plans, skipped_codec, warnings, ownership_plan = build_export_plans(
        isolate_defects=isolate_defects,
        store=store,
        min_status=min_status,
        categories=categories,
        unit_ids=unit_ids,
        pattern_rules=rules,
        allow_vertical_wrap=allow_vertical_wrap,
        verify_dotnet=verify_dotnet,
        include_skill_action_regex=include_skill_action_regex,
        include_skill_action_literals=include_skill_action_literals,
        newline_strip=newline_strip,
        defer_manual_review_names=defer_manual_review_names,
        skill_state_path=skill_state_path,
        extraction_schema_path=extraction_schema_path,
    )
    run_id = _make_run_id()
    total_entries = sum(p.entry_count for p in plans)
    from mimi.ops.isolation import ledger_available, record_isolation_case

    issues = ownership_plan.isolated_items
    discovered = list(issues)
    if isolate_defects and ledger_available(store.conn):
        seen = {eid for issue in issues for eid in issue["entry_ids"]}
        for row in store.conn.execute("""
            SELECT i.* FROM isolation_ledger i LEFT JOIN entries e ON i.target_id=e.entry_id
            WHERE i.state != 'RESOLVED' AND (i.target_type='skill_group' OR
                (e.presence_status='ACTIVE' AND e.source_sha256=i.source_sha256))
        """):
            eid = row["target_id"]
            if eid not in seen and ownership_plan.ranks.get(eid, 6) > 4:
                issues.append(dict(entry_ids=[eid], effective_ksha=row["effective_key_sha"],
                                   reason_code=row["reason_code"], reason_detail="Open isolation", rel_path=""))
                seen.add(eid)

    def persist(conn):
        for issue in discovered:
            for eid in issue["entry_ids"]:
                row = conn.execute("""SELECT e.source_sha256,t.en_text FROM entries e
                    LEFT JOIN translations t ON t.entry_id=e.entry_id WHERE e.entry_id=?""", (eid,)).fetchone()
                prior = str(row[1] or "") if row else ""
                submission = hashlib.sha256(json.dumps([issue, prior], sort_keys=True).encode()).hexdigest()
                record_isolation_case(
                    conn, dispatch_id="export", workpack_id=issue["rel_path"], target_id=eid,
                    target_type="skill_group" if skill_state_path and not row and eid in skill_ids else "ordinary",
                    source_sha256=row[0] if row else skill_ids.get(eid, submission),
                    submission_sha256=submission, prior_attempt=prior,
                    effective_key_sha=issue["effective_ksha"], reason_code=issue["reason_code"],
                    reason_detail=issue["reason_detail"], provenance={"run_id": run_id})

    skill_ids = ownership_plan.skill_sources
    summary = dict(outcome=("partial_success" if issues else "ok") if total_entries else "clean_empty",
                   isolated_count=len(issues), isolated_items=issues, auto_repaired=ownership_plan.auto_repaired)

    def stopped(outcome, destinations, warning):
        return ExportResult(run_id=run_id, applied=False, dry_run=dry_run, staged=False,
                            output_root=str(tl_text_dir), files_planned=0, entries_exported=0,
                            entries_skipped_codec=skipped_codec, warnings=[*warnings, warning],
                            blocked_paths=sorted(destinations), blocked_destinations=destinations,
                            **dict(summary, outcome=outcome))

    if apply_to_tl and not dry_run and not stage:
        assert_archive_outside_tl_root(archive_dir, tl_root)

        pending = scan_pending_apply_manifests(
            archive_dir=archive_dir,
            store=store,
            tl_root=tl_root,
            tl_text_dir=tl_text_dir,
        )
        if pending:
            raise InterruptedApplyError(pending)

    if not total_entries and issues:
        if apply_to_tl and not dry_run and not stage and discovered:
            with store.transaction() as conn:
                persist(conn)
        return stopped("all_isolated", {}, "All export candidates were isolated; existing 0_MasterDB/ tree left unchanged and may be stale.")
    projected_keys = _extract_projected_key_map(plans)

    skipped_invalid: list[str] = []
    dup_cands, skipped_restored = (
        ([], 0)
        if (skip_unmanaged_scan and retire_mode == "none")
        else (
            find_duplicate_lines(
                store=store,
                tl_text_dir=tl_text_dir,
                managed_keys=projected_keys,
                skipped_invalid=skipped_invalid,
            )
            if tl_text_dir.is_dir()
            else ([], 0)
        )
    )
    warnings.extend(f"Invalid UTF-8, excluded from retirement: {rel}" for rel in skipped_invalid)
    dup_identical = sum(1 for c in dup_cands if c.is_identical)
    dup_conflicting = len(dup_cands) - dup_identical
    dup_files = len({c.rel_path for c in dup_cands})

    planned_paths = {p.rel_path for p in plans}
    if not categories and not unit_ids:
        orphans, orphan_warnings = compute_managed_orphans(
            store=store,
            planned_paths=planned_paths,
            all_active_target_files=ownership_plan.all_active_target_files,
            min_status=min_status,
        )
        warnings.extend(orphan_warnings)
    else:
        orphans = []
    removed_managed_paths = [str(m["rel_path"]) for m in orphans]

    # 1. Dry-run: strictly zero file writes anywhere
    if dry_run:
        return ExportResult(
            **summary,
            run_id=run_id,
            applied=False,
            dry_run=True,
            staged=False,
            output_root=str(tl_text_dir / MANAGED_ROOT),
            files_planned=len(plans),
            entries_exported=total_entries,
            entries_skipped_codec=skipped_codec,
            orphans_pruned=len(orphans),
            removed_managed_paths=removed_managed_paths,
            duplicate_identical_count=dup_identical,
            duplicate_conflicting_count=dup_conflicting,
            duplicate_files_count=dup_files,
            warnings=warnings,
        )

    # 2. Staging mode (non-apply): purge stale staging_dir/0_MasterDB/ and write stage_manifest.json
    if not apply_to_tl:
        if stage or not dry_run:
            staged_root = staging_dir / MANAGED_ROOT
            if staged_root.exists():
                shutil.rmtree(staged_root)
            staged_root.mkdir(parents=True, exist_ok=True)
            for p in plans:
                dest = staging_dir / p.rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(p.content, encoding="utf-8", newline="\n")
            stage_manifest = {
                "schema_version": 1,
                "run_id": run_id,
                "min_status": min_status.upper(),
                "filtered": bool(categories or unit_ids),
                "planned_files": sorted(planned_paths),
                "removed_managed_files": removed_managed_paths,
                "retire_mode": retire_mode,
                "created_at": utc_now_iso(),
            }
            _atomic_write_json(staging_dir / "stage_manifest.json", stage_manifest)
        return ExportResult(
            **summary,
            run_id=run_id,
            applied=False,
            dry_run=False,
            staged=True,
            output_root=str(staging_dir / MANAGED_ROOT),
            files_planned=len(plans),
            entries_exported=total_entries,
            entries_skipped_codec=skipped_codec,
            orphans_pruned=len(orphans),
            removed_managed_paths=removed_managed_paths,
            duplicate_identical_count=dup_identical,
            duplicate_conflicting_count=dup_conflicting,
            duplicate_files_count=dup_files,
            warnings=warnings,
        )

    # 3. Full-tree --apply to PriconneRe-TL/Text/0_MasterDB/
    known_managed: dict[str, dict[str, Any]] = {
        str(r["rel_path"]): dict(r)
        for r in store.conn.execute("SELECT * FROM managed_files").fetchall()
    }

    # Protect historical literals even when the source has changed or disappeared
    # and the managed file itself has not drifted.
    manual_keys = {r[0] for r in store.conn.execute("""
        SELECT decoded_jp FROM entries WHERE entry_id IN (
            SELECT entry_id FROM translations WHERE origin IN ('human','mimi_repair') OR status='APPROVED'
            UNION SELECT entry_id FROM translation_history WHERE origin IN ('human','mimi_repair') OR status='APPROVED'
        )""")}
    if store.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_key_history'").fetchone():
        manual_keys.update(r[0] for r in store.conn.execute("SELECT decoded_jp FROM manual_key_history"))
    manual_forms = {compute_four_forms(k).trimmed_collapsed_sha for k in manual_keys if k}
    manual_targets = set()
    if manual_forms:
        for plan in plans:
            for n, line in enumerate(plan.lines, 1):
                parsed = parse_xuat_line(line, n)
                if parsed.kind == "entry" and compute_four_forms(parsed.decoded_key).trimmed_collapsed_sha in manual_forms:
                    manual_targets.add((plan.rel_path, parsed.decoded_key, parsed.decoded_value))
    revisions = _human_revisions(store, ownership_plan, manual_targets) if manual_targets else set()

    # Preflight the full write set (creates, replacements, orphan removals) before any mutation
    tl_text_resolved = tl_text_dir.resolve()
    blocked: dict[str, dict[str, str]] = {}
    before: dict[str, str] = {}
    originals: dict[str, bytes] = {}
    for rel in sorted(planned_paths | set(removed_managed_paths)):
        dest = tl_text_dir / rel
        try:
            if (dest.is_symlink() or not dest.resolve().is_relative_to(tl_text_resolved)
                    or (dest.exists() and not dest.is_file())):
                blocked[rel] = dict(reason="protected", detail=(
                    "Unsafe managed destination. Restore a regular file inside the game text folder."
                ))
                continue
            original = dest.read_bytes() if dest.is_file() else None
        except (OSError, RuntimeError) as exc:
            blocked[rel] = dict(reason="protected", detail=f"Cannot inspect file. Check access and retry. {exc}")
            continue
        if original is not None:
            originals[rel] = original
        before[rel] = hashlib.sha256(original).hexdigest() if original is not None else ""
        unchanged = rel in known_managed and before[rel] == known_managed[rel]["file_sha256"]
        if manual_forms and original is not None:
            try:
                lines = split_xuat_lines(original.decode("utf-8-sig"))
            except UnicodeDecodeError:
                blocked[rel] = dict(reason="protected", detail="Invalid UTF-8. Restore a readable copy first.")
                continue
            for n, line in enumerate(lines, 1):
                parsed = parse_xuat_line(line, n)
                if parsed.kind != "entry":
                    continue
                prior = (rel, parsed.decoded_key, parsed.decoded_value)
                if (compute_four_forms(parsed.decoded_key).trimmed_collapsed_sha in manual_forms
                        and prior not in manual_targets and not (unchanged and prior in revisions)):
                    blocked[rel] = dict(reason="protected", detail=(
                        f"Export would change or remove a protected translation at {rel}:{n}. "
                        "Restore the approved text or review ownership in Option 6."
                    ))
                    break
        if rel in blocked:
            continue
        if rel not in known_managed:
            if original is None:
                continue
            reason, detail = "untracked", "File exists outside Mimi's records. Save a copy or explicitly replace it."
        elif original is None:
            reason, detail = "missing", "Managed file absent. Restore it or reconcile from the database."
        elif not unchanged:
            reason, detail = "modified", "Manual edits detected. Sync valid edits before replacing this file."
        else:
            continue
        operation = "remove" if rel in removed_managed_paths else "write"
        issue = dict(reason=reason, detail=detail, sha256=before[rel], operation=operation)
        # Interactive consent covers only the exact files shown, never fresh edits on retry.
        confirmed = confirmed_destinations is None or confirmed_destinations.get(rel) == issue
        if not (confirmed and (force_overwrite_manual or (reason == "missing" and reconcile_missing))):
            blocked[rel] = issue
    if isolate_defects:
        for rel, meta in known_managed.items():
            if (rel.startswith(f"{MANAGED_ROOT}/") and meta["category"] != "consttext"
                    and rel not in planned_paths and rel not in removed_managed_paths):
                blocked[rel] = dict(reason="protected", detail=(
                    "No safe replacement or removal planned. Check drafts [R] and isolated entries [5]."
                ))
    if blocked:
        if isolate_defects:
            if discovered:
                with store.transaction() as conn:
                    persist(conn)
            return stopped("blocked", blocked, "No game files changed. Resolve the listed paths and retry Option 2.")
        raise RuntimeError("Apply blocked:\n" + "\n".join(
            f"{rel} [{issue['reason']}] {issue['detail']}" for rel, issue in sorted(blocked.items())
        ))

    # Pre-plan opt-in retirement purely in memory BEFORE creating run_dir or IN_PROGRESS manifest
    planned_retirement: PlannedRetirement | None = None
    if retire_mode in ("identical", "all") and dup_cands:
        planned_retirement = plan_duplicate_retirement(
            tl_text_dir=tl_text_dir,
            candidates=dup_cands,
            retire_mode=retire_mode,
            skipped_restored=skipped_restored,
        )
        warnings.extend(planned_retirement.warnings)

    has_retirement_mutations = planned_retirement is not None and planned_retirement.has_mutations
    if not plans and not orphans and not has_retirement_mutations:
        # True zero-mutation apply: create NO run_dir, NO manifest.json, and NO archive_runs row.
        empty_summary = (
            ArchiveSummary(
                run_id=run_id,
                archive_path="",
                retire_mode=retire_mode,
                files_modified=0,
                lines_archived=0,
                identical_archived=0,
                conflicting_archived=0,
                conflicting_skipped=planned_retirement.conflicting_skipped,
                empty_files_archived=0,
                skipped_restored=planned_retirement.skipped_restored,
                warnings=planned_retirement.warnings,
            )
            if planned_retirement is not None
            else None
        )
        return ExportResult(
            **summary,
            run_id=run_id,
            applied=True,
            dry_run=False,
            staged=False,
            output_root=str(tl_text_dir / MANAGED_ROOT),
            files_planned=0,
            entries_exported=0,
            entries_skipped_codec=skipped_codec,
            orphans_pruned=0,
            removed_managed_paths=[],
            duplicate_identical_count=dup_identical,
            duplicate_conflicting_count=dup_conflicting,
            duplicate_files_count=dup_files,
            archive_summary=empty_summary,
            warnings=warnings,
        )

    run_dir = archive_dir / run_id
    prev_managed_dir = run_dir / "prev_managed"
    removed_managed_dir = run_dir / "removed_managed"

    def verify_destination(rel: str) -> None:
        dest = tl_text_dir / rel
        if (dest.is_symlink() or not dest.resolve().is_relative_to(tl_text_resolved)
                or (hashlib.sha256(dest.read_bytes()).hexdigest() if dest.exists() else "") != before[rel]):
            raise RuntimeError(f"Destination changed during apply: {rel}. Check edits and retry Option 2.")

    for rel in before:
        verify_destination(rel)
    run_dir.mkdir(parents=True, exist_ok=False)
    manifest_path = run_dir / "manifest.json"

    # Unified write-ahead manifest BEFORE mutating any file in tl_text_dir
    manifest: dict[str, Any] = {
        "schema_version": 2,
        "state": "IN_PROGRESS",
        "run_id": run_id,
        "tl_root": str(tl_root),
        "tl_text_dir": str(tl_text_dir.resolve()),
        "min_status": min_status.upper(),
        "retire_mode": retire_mode,
        "created_at": utc_now_iso(),
        "created_managed_files": [],
        "recreated_managed_files": [],
        "updated_managed_files": [],
        "removed_managed_files": [],
        "archived_files": [],
        "archived_empty_files": [],
    }

    # Pre-populate backups & write-ahead manifest entries
    for p in plans:
        if p.rel_path in originals:
            prev_bytes = originals[p.rel_path]
            prev_sha = before[p.rel_path]
            backup = prev_managed_dir / p.rel_path
            _durable_write_bytes(backup, prev_bytes)
            if hashlib.sha256(backup.read_bytes()).hexdigest() != prev_sha:
                raise OSError(f"Backup verification failed: {backup}")
            mrow = known_managed.get(p.rel_path, {})
            manifest["updated_managed_files"].append(
                {
                    "rel_path": p.rel_path,
                    "was_managed": p.rel_path in known_managed,
                    "prev_managed_sha256": mrow.get("file_sha256"),
                    "prev_sha256": prev_sha,
                    "post_sha256": p.content_sha256,
                    "prev_entry_count": mrow.get("entry_count"),
                    "prev_min_status": mrow.get("min_status"),
                    "prev_last_run_id": mrow.get("last_run_id"),
                    "prev_updated_at": mrow.get("updated_at"),
                }
            )
        elif p.rel_path in known_managed:
            mrow = known_managed[p.rel_path]
            manifest["recreated_managed_files"].append(
                {
                    "rel_path": p.rel_path,
                    "post_sha256": p.content_sha256,
                    "prev_sha256": str(mrow["file_sha256"]),
                    "category": str(mrow["category"]),
                    "unit_id": mrow["unit_id"],
                    "prev_entry_count": int(mrow["entry_count"]),
                    "prev_min_status": str(mrow["min_status"]),
                    "prev_last_run_id": str(mrow["last_run_id"]),
                    "prev_updated_at": str(mrow["updated_at"]),
                }
            )
        else:
            manifest["created_managed_files"].append(
                {
                    "rel_path": p.rel_path,
                    "post_sha256": p.content_sha256,
                }
            )

    for mrow in orphans:
        rel = str(mrow["rel_path"])
        if rel in originals:
            prev_bytes = originals[rel]
            prev_sha = before[rel]
            backup = removed_managed_dir / rel
            _durable_write_bytes(backup, prev_bytes)
            if hashlib.sha256(backup.read_bytes()).hexdigest() != prev_sha:
                raise OSError(f"Backup verification failed: {backup}")
            existed = True
        else:
            existed = False
            prev_sha = str(mrow["file_sha256"])
        manifest["removed_managed_files"].append(
            {
                "rel_path": rel,
                "prev_existed": existed,
                "prev_managed_sha256": str(mrow["file_sha256"]),
                "prev_updated_at": mrow["updated_at"],
                "category": str(mrow.get("category", "")),
                "unit_id": mrow.get("unit_id"),
                "prev_sha256": prev_sha,
                "prev_entry_count": int(mrow.get("entry_count", 0)),
                "prev_min_status": str(mrow.get("min_status", "REVIEWED")),
                "prev_last_run_id": str(mrow.get("last_run_id", "")),
            }
        )

    if has_retirement_mutations and planned_retirement is not None:
        write_retirement_backups(planned=planned_retirement, run_dir=run_dir, manifest=manifest)

    originals.clear()

    # Atomically flush unified write-ahead manifest BEFORE any write/unlink in tl_text_dir
    _atomic_write_json(manifest_path, manifest)

    # Execute atomic managed writes (direct os.replace call keeps fault-injection hooks working)
    now = utc_now_iso()
    written_meta: list[tuple[str, str, int | None, str, int, str, str, str]] = []
    prog = get_progress(progress)
    with prog.bar("Writing 0_MasterDB files", len(plans), unit="files") as bar:
        for p in plans:
            bar.update(1)
            dest = tl_text_dir / p.rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.{run_id}.mimi.tmp")
            stream = tmp.open("xb")
            try:
                with stream:
                    stream.write(p.content.encode("utf-8"))
                verify_destination(p.rel_path)
                os.replace(tmp, dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            written_meta.append(
                (p.rel_path, p.category, p.unit_id, p.content_sha256, p.entry_count, run_id, now, min_status.upper())
            )

    # Prune verified orphans
    orphans_pruned = 0
    for item in manifest["removed_managed_files"]:
        p = tl_text_dir / str(item["rel_path"])
        verify_destination(str(item["rel_path"]))
        if not item["prev_existed"]:
            if p.exists():
                raise RuntimeError(f"Missing orphan reappeared during apply: {p}")
            continue
        if p.is_file():
            p.unlink()
            orphans_pruned += 1
            _prune_empty_managed_dirs(p.parent, tl_text_dir)

    # Execute pre-planned opt-in duplicate retirements
    archive_summary: ArchiveSummary | None = None
    lines_archived = 0
    empty_files_archived = 0
    db_archived_rows: list[tuple[Any, ...]] = []
    if has_retirement_mutations and planned_retirement is not None:
        (
            files_modified,
            lines_archived,
            identical_archived,
            conflicting_archived,
            empty_files_archived,
            db_archived_rows,
        ) = execute_planned_retirement(
            planned=planned_retirement,
            tl_text_dir=tl_text_dir,
            run_id=run_id,
        )
        archive_summary = ArchiveSummary(
            run_id=run_id,
            archive_path=str(run_dir),
            retire_mode=planned_retirement.retire_mode,
            files_modified=files_modified,
            lines_archived=lines_archived,
            identical_archived=identical_archived,
            conflicting_archived=conflicting_archived,
            conflicting_skipped=planned_retirement.conflicting_skipped,
            empty_files_archived=empty_files_archived,
            skipped_restored=planned_retirement.skipped_restored,
            warnings=planned_retirement.warnings,
        )
    elif planned_retirement is not None:
        archive_summary = ArchiveSummary(
            run_id=run_id,
            archive_path=str(run_dir),
            retire_mode=planned_retirement.retire_mode,
            files_modified=0,
            lines_archived=0,
            identical_archived=0,
            conflicting_archived=0,
            conflicting_skipped=planned_retirement.conflicting_skipped,
            empty_files_archived=0,
            skipped_restored=planned_retirement.skipped_restored,
            warnings=planned_retirement.warnings,
        )

    # Single atomic SQLite commit BEFORE flipping manifest state to COMMITTED
    with store.transaction() as conn:
        persist(conn)
        conn.execute(
            """
            INSERT INTO archive_runs(
                run_id, action, tl_root, archive_path, status,
                folders_renamed, files_written, lines_archived, empty_files_archived, created_at
            ) VALUES (?, 'export', ?, ?, 'ACTIVE', 0, ?, ?, ?, ?)
            """,
            (run_id, str(tl_root), str(run_dir), len(written_meta), lines_archived, empty_files_archived, now),
        )
        if written_meta:
            conn.executemany(
                """
                INSERT INTO managed_files(
                    rel_path, category, unit_id, file_sha256, entry_count, last_run_id, updated_at, min_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    category = excluded.category,
                    unit_id = excluded.unit_id,
                    file_sha256 = excluded.file_sha256,
                    entry_count = excluded.entry_count,
                    last_run_id = excluded.last_run_id,
                    updated_at = excluded.updated_at,
                    min_status = excluded.min_status
                """,
                written_meta,
            )
        for item in manifest["removed_managed_files"]:
            conn.execute("DELETE FROM managed_files WHERE rel_path = ?", (str(item["rel_path"]),))
        if db_archived_rows:
            conn.executemany(
                """
                INSERT INTO archived_lines(
                    run_id, original_rel_path, original_line_no, raw_line, raw_line_sha256,
                    decoded_key, form_collapsed_sha, en_value, superseded_by_rel_path, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                db_archived_rows,
            )

    manifest["state"] = "COMMITTED"
    _atomic_write_json(manifest_path, manifest)

    return ExportResult(
            **summary,
        run_id=run_id,
        applied=True,
        dry_run=False,
        staged=False,
        output_root=str(tl_text_dir / MANAGED_ROOT),
        files_planned=len(plans),
        entries_exported=total_entries,
        entries_skipped_codec=skipped_codec,
        orphans_pruned=orphans_pruned,
        removed_managed_paths=[str(item["rel_path"]) for item in manifest["removed_managed_files"]],
        duplicate_identical_count=dup_identical,
        duplicate_conflicting_count=dup_conflicting,
        duplicate_files_count=dup_files,
        archive_summary=archive_summary,
        warnings=warnings,
    )
