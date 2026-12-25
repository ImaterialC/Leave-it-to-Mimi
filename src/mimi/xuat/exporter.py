"""Full-tree Text/0_MasterDB/ XUAT exporter with write-ahead manifests and opt-in retirement."""

from __future__ import annotations

import hashlib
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
    _atomic_write_bytes,
    _atomic_write_json,
    _prune_empty_managed_dirs,
    assert_archive_outside_tl_root,
    execute_planned_retirement,
    find_duplicate_lines,
    plan_duplicate_retirement,
    scan_pending_apply_manifests,
    write_retirement_backups,
)
from .boss_desc import BOSS_DESC_FIELD_SPECS, format_boss_description_en
from .codec import (
    XuatCodecError,
    escape_xuat_field,
    format_mimi_header,
    parse_xuat_line,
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
_ENEMY_SLOT_INDEX_RE = re.compile(r"^(?:main|sp)_skill_(\d+)$")


def expand_enemy_skill_slot_placeholders(
    export_jp: str,
    export_en: str,
    enemy_skill_slots: Sequence[str],
) -> tuple[list[tuple[str, str]], list[str]]:
    """Expand runtime '【スキル{0}】' enemy skill literals to concrete full-width/ASCII slot literals.

    PriconneBossDescFixup Rev 4 (ImaterialC/A@8c77a117) captures MasterDB entries 1:1 via native
    UILabel.set_text while keeping 0_MasterDB/Enemies.txt strictly literal-only. Expands JP '{0}'
    -> full-width '１'..'４' and EN '{0}' -> ASCII '1'..'4'.
    """
    if "{0}" not in export_jp:
        return [(export_jp, export_en)], []
    slot_nums = sorted(
        {
            int(m.group(1))
            for slot in enemy_skill_slots
            if (m := _ENEMY_SLOT_INDEX_RE.match(slot.strip())) is not None and int(m.group(1)) > 0
        }
    )
    if not slot_nums:
        return [(export_jp, export_en)], [
            f"Enemy skill '{{0}}' has no main_skill_N/sp_skill_N slot mapping; kept raw template: {export_jp[:40]!r}"
        ]
    if "{0}" not in export_en:
        return [(export_jp, export_en)], [
            f"Enemy skill '{{0}}' EN translation is missing '{{0}}' placeholder; kept raw template: {export_jp[:40]!r}"
        ]
    expanded: list[tuple[str, str]] = []
    for num in slot_nums:
        num_ascii = str(num)
        num_fw = num_ascii.translate(_ASCII_TO_FULLWIDTH_DIGITS)
        expanded.append((export_jp.replace("{0}", num_fw), export_en.replace("{0}", num_ascii)))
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
            loaded_sk = None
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

    ownership_plan = resolve_corpus_ownership(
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
    violations: list[ExportValidationViolation] = []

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
    validation_json_by_eid: dict[str, str] = {}
    ordered_eids = sorted(selected_entry_ids)
    for start in range(0, len(ordered_eids), _SQLITE_IN_CHUNK_SIZE):
        chunk = ordered_eids[start : start + _SQLITE_IN_CHUNK_SIZE]
        ph = ",".join("?" for _ in chunk)
        for vrow in store.conn.execute(
            f"SELECT entry_id, validation_json FROM translations WHERE entry_id IN ({ph})",
            chunk,
        ).fetchall():
            validation_json_by_eid[str(vrow["entry_id"])] = str(vrow["validation_json"] or "")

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
            if item.kind == "pattern_rule" and item.pattern_rule is not None:
                _flush_literal_section()
                try:
                    rule_line = item.pattern_rule.format_xuat_line()
                except XuatCodecError as exc:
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
            if (
                rel_path == ENEMIES_REL_PATH
                and item_fields <= BOSS_DESC_FIELD_SPECS
                and not (rhs_strip_fields and item_fields & rhs_strip_fields)
            ):
                base_en = format_boss_description_en(base_en)
            if (
                item.source_table == "skill_data"
                and item.field_path == "description"
                and "{0}" in base_jp
                and item.enemy_skill_slots
            ):
                pairs, exp_warnings = expand_enemy_skill_slot_placeholders(
                    base_jp, base_en, item.enemy_skill_slots
                )
                warnings.extend(exp_warnings)
            else:
                pairs = [(base_jp, base_en)]

            section = item.source_table if is_catalog_file else f"{item.source_table}.{item.field_path}"
            for export_jp, export_en in pairs:
                try:
                    ek = escape_xuat_field(export_jp, is_key=True)
                    ev = escape_xuat_field(export_en, is_key=False)
                except XuatCodecError as exc:
                    skipped_codec += 1
                    warnings.append(f"Codec skip ({export_jp[:30]!r}): {exc}")
                    continue
                forms = compute_four_forms(export_jp)
                if forms.trimmed_collapsed_sha in seen_literal_shas:
                    continue
                seen_literal_shas.add(forms.trimmed_collapsed_sha)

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
            if not compiled_rules:
                compiled_rules = [str(r) for r in (g.get("compiled_rules") or ()) if str(r).strip()]
            if not compiled_rules:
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

    if violations:
        raise ExportValidationError(violations)

    return plans, skipped_codec, warnings, ownership_plan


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
    min_status: str = "REVIEWED",
    categories: list[str] | None = None,
    unit_ids: list[int] | None = None,
    apply_to_tl: bool = False,
    dry_run: bool = False,
    stage: bool = False,
    force_overwrite_manual: bool = False,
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
    assert_archive_outside_tl_root(archive_dir, tl_root)

    pending = scan_pending_apply_manifests(
        archive_dir=archive_dir,
        store=store,
        tl_root=tl_root,
        tl_text_dir=tl_text_dir,
    )
    if pending:
        raise InterruptedApplyError(pending)

    known_managed: dict[str, dict[str, Any]] = {
        str(r["rel_path"]): dict(r)
        for r in store.conn.execute("SELECT * FROM managed_files").fetchall()
    }

    # Preflight the full write set (creates, replacements, orphan removals) before any mutation
    tl_text_resolved = tl_text_dir.resolve()
    untracked: list[str] = []
    modified: list[str] = []
    missing: list[str] = []
    for rel in sorted(planned_paths | set(removed_managed_paths)):
        dest = tl_text_dir / rel
        if dest.is_symlink() or not dest.resolve().is_relative_to(tl_text_resolved):
            raise RuntimeError(f"Unsafe managed destination: {rel}")
        if dest.exists() and not dest.is_file():
            raise RuntimeError(f"Unsafe managed destination (not a regular file): {rel}")
        if rel not in known_managed:
            if dest.exists() and not force_overwrite_manual:
                untracked.append(rel)
            continue
        if not force_overwrite_manual:
            if not dest.is_file():
                if not reconcile_missing:
                    missing.append(rel)
            else:
                cur_sha = hashlib.sha256(dest.read_bytes()).hexdigest()
                if cur_sha != str(known_managed[rel]["file_sha256"]):
                    modified.append(rel)
    if untracked:
        raise RuntimeError(
            f"Untracked destination file(s) would be overwritten: {', '.join(untracked[:5])}. "
            f"Move aside before apply or pass --force."
        )
    if modified:
        raise RuntimeError(
            f"Manual edits detected in Mimi-managed file(s): {', '.join(modified[:5])}. "
            f"Run 'mimi sync-edits' first or pass --force."
        )
    if missing:
        raise RuntimeError(
            f"Missing Mimi-managed file(s) on disk: {', '.join(missing[:5])}. "
            f"Restore 0_MasterDB/ from backup or pass --reconcile-missing (or --force)."
        )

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
    run_dir.mkdir(parents=True, exist_ok=True)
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
        dest = tl_text_dir / p.rel_path
        if dest.is_file():
            prev_bytes = dest.read_bytes()
            prev_sha = hashlib.sha256(prev_bytes).hexdigest()
            _atomic_write_bytes(prev_managed_dir / p.rel_path, prev_bytes)
            mrow = known_managed.get(p.rel_path, {})
            manifest["updated_managed_files"].append(
                {
                    "rel_path": p.rel_path,
                    "was_managed": p.rel_path in known_managed,
                    "prev_sha256": prev_sha,
                    "post_sha256": p.content_sha256,
                    "prev_entry_count": mrow.get("entry_count"),
                    "prev_min_status": mrow.get("min_status"),
                    "prev_last_run_id": mrow.get("last_run_id"),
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
        dest = tl_text_dir / rel
        if dest.is_file():
            prev_bytes = dest.read_bytes()
            prev_sha = hashlib.sha256(prev_bytes).hexdigest()
            _atomic_write_bytes(removed_managed_dir / rel, prev_bytes)
            manifest["removed_managed_files"].append(
                {
                    "rel_path": rel,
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
            tmp = dest.with_name(f".{dest.name}.mimi.tmp")
            try:
                tmp.write_bytes(p.content.encode("utf-8"))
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
