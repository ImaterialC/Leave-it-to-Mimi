"""Deterministic 7-Gate validator and safe approval engine for English translations."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from mimi.config import NewlineStripConfig, ValidationConfig
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.text_utils import (
    contains_japanese,
    extract_placeholders,
    extract_rich_tags,
    sha256_text,
)
from mimi.glossary.catalog import GlossaryV4Error
from mimi.glossary.contexts import GlossaryContext, resolve_entry_context
from mimi.glossary.placeholder import PROTECTED_SPAN_RE, GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.ops.protocol import (
    _JP_QUIZ_ALLOW_TABLES,
    detect_dummy_translation,
    detect_wire_echo_leak,
    has_unexpected_brackets,
)
from mimi.workpack.warning_review import (
    WarningAck,
    WarningAckError,
    WarningAvoidHit,
    compute_warning_digest,
    compute_warning_fingerprint,
    delete_warning_ack,
    load_warning_ack,
    materialize_warning_ack_from_validation,
    save_warning_ack,
    verify_warning_ack,
)
from mimi.xuat.codec import XuatCodecError, escape_xuat_field, parse_xuat_line
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.rhs_scanner import (
    scan_translation_rhs,
    validate_rich_tag_nesting,
)

_DEFAULT_ACK_REASON = "Acknowledged via approve --ack-warnings"
_detect_wire_echo_leak = detect_wire_echo_leak


@dataclass(slots=True)
class ValidationFinding:
    gate: int
    code: str
    severity: str  # ERROR | WARNING | ADVISORY
    message: str
    details: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "gate": self.gate,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }
        if self.details is not None:
            out["details"] = self.details
        return out


@dataclass(slots=True)
class ValidationResult:
    ok: bool
    errors: list[ValidationFinding] = field(default_factory=list)
    warnings: list[ValidationFinding] = field(default_factory=list)
    soft_flags: list[ValidationFinding] = field(default_factory=list)
    advisories: list[ValidationFinding] = field(default_factory=list)
    gate5_status: str = "pass"  # pass | soft_flag | hard_reject
    warning_review: dict[str, Any] | None = None

    @property
    def is_clean_for_promotion(self) -> bool:
        return self.ok and not self.soft_flags

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "gate5_status": self.gate5_status,
            "errors": [e.to_dict() for e in self.errors],
            "warnings": [w.to_dict() for w in self.warnings],
            "soft_flags": [s.to_dict() for s in self.soft_flags],
            "advisories": [a.to_dict() for a in self.advisories],
        }
        if self.warning_review is not None:
            out["warning_review"] = self.warning_review
        return out


@dataclass(frozen=True, slots=True)
class V4AvoidEvaluation:
    error_findings: tuple[ValidationFinding, ...]
    warning_findings: tuple[ValidationFinding, ...]
    advisory_findings: tuple[ValidationFinding, ...]
    warning_hits: tuple[WarningAvoidHit, ...]


def evaluate_v4_avoid_rules(
    jp_text: str,
    en_text: str,
    *,
    engine: GlossaryPlaceholderEngine,
    context: GlossaryContext,
) -> V4AvoidEvaluation:
    """Evaluate active v4 avoid rules independently per CONTRACT.md §5."""
    errs, warns, advs = engine.audit_unmasked_avoid(jp_text, en_text, context=context)
    error_findings = [
        ValidationFinding(
            5,
            "GLOSSARY_FORBIDDEN_SPELLING",
            "ERROR",
            f"Use '{r['recommended_en']}' instead of '{r['matched_text']}' "
            f"(avoid '{r['avoid_literal']}' for '{r['jp']}', entry #{r['glossary_entry_id']})",
            details=r,
        )
        for r in errs
    ]
    warning_findings = [
        ValidationFinding(
            5,
            "GLOSSARY_AVOID_WARNING",
            "WARNING",
            f"Use '{r['recommended_en']}' instead of '{r['matched_text']}' "
            f"(avoid '{r['avoid_literal']}' for '{r['jp']}', entry #{r['glossary_entry_id']})",
            details=r,
        )
        for r in warns
    ]
    warning_hits = [
        WarningAvoidHit(
            glossary_entry_id=int(r["glossary_entry_id"]),
            avoid_literal=str(r["avoid_literal"]),
            recommended_en=str(r["recommended_en"]),
            matched_text=str(r["matched_text"]),
            en_span=(int(r["en_span"][0]), int(r["en_span"][1])),
        )
        for r in warns
    ]
    advisory_findings = [
        ValidationFinding(
            5,
            "GLOSSARY_AVOID_ADVISORY",
            "ADVISORY",
            f"Use '{r['recommended_en']}' instead of '{r['matched_text']}' "
            f"(avoid '{r['avoid_literal']}' for '{r['jp']}', entry #{r['glossary_entry_id']})",
            details=r,
        )
        for r in advs
    ]
    return V4AvoidEvaluation(
        error_findings=tuple(error_findings),
        warning_findings=tuple(warning_findings),
        advisory_findings=tuple(advisory_findings),
        warning_hits=tuple(warning_hits),
    )


_LATIN_MIDDOT_RE = re.compile(r"(?<=[A-Za-z])・(?=[A-Za-z])")


def normalize_latin_middot_en(en_text: str) -> tuple[str, list[dict[str, Any]]]:
    """Replace katakana middle dot U+30FB flanked by ASCII letters (e.g. M・A・O -> M·A·O) outside protected spans."""
    if "・" not in en_text:
        return en_text, []
    protected = [(m.start(), m.end()) for m in PROTECTED_SPAN_RE.finditer(en_text)]
    spans: list[tuple[int, int]] = []
    for m in _LATIN_MIDDOT_RE.finditer(en_text):
        s, e = m.start(), m.end()
        if any(ps < e and s < pe for ps, pe in protected):
            continue
        spans.append((s, e))
    if not spans:
        return en_text, []
    out = en_text
    for s, e in reversed(spans):
        out = out[:s] + "·" + out[e:]
    return out, [{"kind": "latin_middot", "count": len(spans)}]


def auto_fix_v4_avoid_en(
    jp_text: str,
    en_text: str,
    *,
    engine: GlossaryPlaceholderEngine,
    context: GlossaryContext,
) -> tuple[str, list[dict[str, Any]]]:
    """Deterministically replace context-proven Glossary v4 error/warning avoid spans with recommended_en.

    Never touches protected markup spans, overlapping spans, or multi-option (' / ') recommendations.
    """
    try:
        avoid_eval = evaluate_v4_avoid_rules(jp_text, en_text, engine=engine, context=context)
    except (GlossaryV4Error, ValueError):
        return en_text, []

    candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    for finding in (*avoid_eval.error_findings, *avoid_eval.warning_findings):
        det = finding.details or {}
        span = det.get("en_span")
        rec = str(det.get("recommended_en") or "").strip()
        if (
            not isinstance(span, (list, tuple))
            or len(span) != 2
            or not rec
            or " / " in rec
        ):
            continue
        s, e = int(span[0]), int(span[1])
        if s < 0 or e <= s or e > len(en_text):
            continue
        if en_text[s:e] == rec:
            continue
        candidates.append((s, e, rec, det))

    if not candidates:
        return en_text, []

    protected = [(m.start(), m.end()) for m in PROTECTED_SPAN_RE.finditer(en_text)]
    # Prefer longest non-overlapping spans outside protected markup.
    candidates.sort(key=lambda item: (-(item[1] - item[0]), item[0]))
    chosen: list[tuple[int, int, str, dict[str, Any]]] = []
    for s, e, rec, det in candidates:
        if any(ps < e and s < pe for ps, pe in protected):
            continue
        if any(cs < e and s < ce for cs, ce, _, _ in chosen):
            continue
        chosen.append((s, e, rec, det))

    if not chosen:
        return en_text, []

    chosen.sort(key=lambda item: item[0], reverse=True)
    fixed = en_text
    applied: list[dict[str, Any]] = []
    for s, e, rec, det in chosen:
        before = fixed[s:e]
        fixed = fixed[:s] + rec + fixed[e:]
        applied.append(
            {
                "kind": "glossary_v4_avoid",
                "glossary_entry_id": int(det.get("glossary_entry_id", -1)),
                "jp": str(det.get("jp") or ""),
                "before": before,
                "after": rec,
            }
        )
    applied.reverse()
    return fixed, applied


def _check_nesting(jp: str, cleaned_en: str, errors: list[ValidationFinding]) -> None:
    nest_res = validate_rich_tag_nesting(cleaned_en, source_text=jp)
    if not nest_res.ok:
        errors.append(
            ValidationFinding(3, "TAG_NESTING_ERROR", "ERROR", nest_res.reason)
        )


def _check_shared_rhs(
    jp: str,
    cleaned_en: str,
    escaped_rhs: str | None,
    errors: list[ValidationFinding],
) -> None:
    rhs_res = scan_translation_rhs(cleaned_en, raw_rhs=escaped_rhs)
    if rhs_res.has_tl_note:
        errors.append(
            ValidationFinding(
                5,
                "TL_NOTE_LEAK",
                "ERROR",
                "Translator note ('TL Note:') is forbidden in XUAT value",
            )
        )
    if rhs_res.has_xu003:
        errors.append(
            ValidationFinding(
                5,
                "XU003_TOKEN_LEAK",
                "ERROR",
                "Forbidden placeholder/token leak detected (Contract §5 XU003)",
            )
        )
    elif has_unexpected_brackets(jp, cleaned_en):
        errors.append(
            ValidationFinding(5, "UNEXPECTED_DOUBLE_BRACKETS", "ERROR", "Double-bracket span absent from JP source")
        )


def validate_translation(
    *,
    entry: dict[str, Any],
    en_text: str,
    glossary: ActiveGlossaryV4,
    val_config: ValidationConfig,
    newline_strip: NewlineStripConfig | None = None,
    store: WorkspaceStore | None = None,
    expected_source_sha: str | None = None,
    engine: GlossaryPlaceholderEngine | None = None,
    glossary_context: GlossaryContext | None = None,
    warning_ack: WarningAck | None = None,
    ack_warnings: bool = False,
    v4_flags: list[str] | None = None,
) -> ValidationResult:
    """Run all 7 deterministic gates on a single (entry, en_text) candidate under Glossary v4."""
    if not isinstance(glossary, ActiveGlossaryV4):
        raise TypeError(f"glossary must be ActiveGlossaryV4, got {type(glossary).__name__}")

    errors: list[ValidationFinding] = []
    warnings: list[ValidationFinding] = []
    soft_flags: list[ValidationFinding] = []
    advisories: list[ValidationFinding] = []
    warning_review: dict[str, Any] | None = None

    jp = str(entry["decoded_jp"])
    source_sha = str(entry["source_sha256"])
    entry_id = str(entry.get("entry_id") or "")
    source_table = str(entry.get("source_table") or "")
    field_path = str(entry.get("field_path") or "")
    category = str(entry.get("category") or "")
    cleaned_en = en_text.strip()

    # Gate 1: Identity & completeness (blank/corrupted expected_source_sha must not bypass drift)
    if expected_source_sha is not None and expected_source_sha != source_sha:
        errors.append(
            ValidationFinding(1, "SOURCE_DRIFT", "ERROR", "JP source hash changed since workpack creation")
        )
    if not cleaned_en:
        errors.append(ValidationFinding(1, "EMPTY_TRANSLATION", "ERROR", "Translation text is empty"))
        return ValidationResult(
            ok=False,
            errors=errors,
            warnings=warnings,
            soft_flags=soft_flags,
            advisories=advisories,
            gate5_status="pass",
        )

    # Gate 2: XUAT Codec Safety
    escaped_rhs: str | None = None
    try:
        ek = escape_xuat_field(jp, is_key=True)
        ev = escape_xuat_field(cleaned_en, is_key=False)
        parsed = parse_xuat_line(f"{ek}={ev}", 1)
        if parsed.kind != "entry" or parsed.decoded_value != cleaned_en:
            errors.append(
                ValidationFinding(2, "CODEC_ROUNDTRIP_FAIL", "ERROR", "XUAT round-trip mismatch")
            )
        else:
            escaped_rhs = ev
    except XuatCodecError as exc:
        errors.append(ValidationFinding(2, "CODEC_ERROR", "ERROR", str(exc)))

    # Gate 3: Tag & Placeholder Parity + source-aware P2 rich-text tag nesting
    expected_ph = Counter(json.loads(str(entry.get("placeholders_json", "[]"))))
    actual_ph = Counter(extract_placeholders(cleaned_en))
    if expected_ph != actual_ph:
        errors.append(
            ValidationFinding(
                3,
                "PLACEHOLDER_MISMATCH",
                "ERROR",
                f"Placeholder mismatch: expected {dict(expected_ph)}, got {dict(actual_ph)}",
            )
        )

    expected_tags = Counter(json.loads(str(entry.get("tags_json", "[]"))))
    actual_tags = Counter(extract_rich_tags(cleaned_en))
    if expected_tags != actual_tags:
        errors.append(
            ValidationFinding(
                3,
                "TAG_MISMATCH",
                "ERROR",
                f"Rich-text tag mismatch: expected {dict(expected_tags)}, got {dict(actual_tags)}",
            )
        )

    _check_nesting(jp, cleaned_en, errors)

    # Gate 4: Untranslated / Half-Translated JP Leak & dummy/sabotage guard
    if source_table not in _JP_QUIZ_ALLOW_TABLES and contains_japanese(cleaned_en):
        errors.append(
            ValidationFinding(
                4,
                "JP_LEAK",
                "ERROR",
                "Japanese kana/kanji characters remain in English translation",
            )
        )
    dummy_reason = detect_dummy_translation(jp, cleaned_en)
    if dummy_reason is not None:
        errors.append(
            ValidationFinding(4, "SUSPECT_DUMMY_TRANSLATION", "ERROR", dummy_reason)
        )
    wire_reason = _detect_wire_echo_leak(jp, cleaned_en)
    if wire_reason is not None:
        errors.append(
            ValidationFinding(4, "WIRE_ECHO_LEAK", "ERROR", wire_reason)
        )

    # Gate 5: Glossary v4 & Guardrail Compliance
    _check_shared_rhs(jp, cleaned_en, escaped_rhs, errors)

    occ_context: GlossaryContext = (
        glossary_context
        if glossary_context is not None
        else resolve_entry_context(source_table, field_path, category)
    )
    active_engine = engine if engine is not None else GlossaryPlaceholderEngine(glossary.rule_view_data)
    try:
        avoid_eval = evaluate_v4_avoid_rules(
            jp,
            cleaned_en,
            engine=active_engine,
            context=occ_context,
        )
    except GlossaryV4Error as exc:
        err_code = f"GLOSSARY_V4_{exc.code.upper()}"
        errors.append(ValidationFinding(5, err_code, "ERROR", str(exc)))
    except ValueError as exc:
        errors.append(ValidationFinding(5, "GLOSSARY_V4_INVALID_INPUT", "ERROR", str(exc)))
    else:
        errors.extend(avoid_eval.error_findings)
        warnings.extend(avoid_eval.warning_findings)
        advisories.extend(avoid_eval.advisory_findings)

        if v4_flags:
            for flg in v4_flags:
                soft_flags.append(ValidationFinding(5, "GLOSSARY_V4_REVIEW_FLAG", "WARNING", str(flg)))

        if avoid_eval.warning_hits:
            en_sha = sha256_text(cleaned_en)
            w_digest = compute_warning_digest(avoid_eval.warning_hits)
            live_fp = compute_warning_fingerprint(
                profile=glossary.profile,
                contract_revision=glossary.contract_revision,
                entry_id=entry_id,
                source_sha256=source_sha,
                en_sha256=en_sha,
                glossary_sha256=glossary.tree_sha256,
                glossary_context=occ_context,
                warning_digest=w_digest,
            )
            stored_ack = warning_ack
            if stored_ack is None and store is not None and entry_id:
                stored_ack = load_warning_ack(store.conn, entry_id)

            acked_by_store = stored_ack is not None and verify_warning_ack(
                stored_ack,
                profile=glossary.profile,
                contract_revision=glossary.contract_revision,
                entry_id=entry_id,
                source_sha256=source_sha,
                en_sha256=en_sha,
                glossary_sha256=glossary.tree_sha256,
                glossary_context=occ_context,
                warning_digest=w_digest,
            )
            has_hard_errors = len(errors) > 0
            is_acked = (not has_hard_errors) and (acked_by_store or ack_warnings)
            warning_review = {
                "required": True,
                "acknowledged": is_acked,
                "fingerprint": live_fp,
                "warning_digest": w_digest,
                "glossary_context": occ_context,
                "warnings": [h.to_canonical_dict() for h in avoid_eval.warning_hits],
            }
            if is_acked and acked_by_store and stored_ack is not None:
                warning_review["acked_at"] = stored_ack.acked_at
                warning_review["reason"] = stored_ack.reason
            elif not is_acked:
                soft_flags.extend(avoid_eval.warning_findings)

    # Gate 6: Dialogue / UI Length & Line Count Warnings
    # Skip newline/line-length penalties for fields configured in newline_strip.rhs_fields
    # (export collapses \n to spaces so in-game word-wrap handles wrapping cleanly).
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    if not nl_cfg.should_strip_rhs(source_table, field_path):
        lines = cleaned_en.split("\n")
        # Drive dialogue line-length checks from the resolved field context so mixed
        # catalogs (Events, Raids, Caravan, DawnLabyrinth, SystemUI) only check spoken lines.
        is_dialogue = occ_context == "dialogue"
        if is_dialogue:
            if len(lines) > val_config.max_dialogue_lines:
                warnings.append(
                    ValidationFinding(
                        6,
                        "TOO_MANY_LINES",
                        "WARNING",
                        f"Dialogue has {len(lines)} lines (recommended <= {val_config.max_dialogue_lines})",
                    )
                )
            for idx, ln in enumerate(lines, start=1):
                if len(ln) > val_config.max_dialogue_line_chars:
                    warnings.append(
                        ValidationFinding(
                            6,
                            "LINE_TOO_LONG",
                            "WARNING",
                            f"Line {idx} is {len(ln)} chars (recommended <= {val_config.max_dialogue_line_chars})",
                        )
                    )
        else:
            if len(lines) == 1 and len(cleaned_en) > val_config.max_ui_label_chars * 4:
                warnings.append(
                    ValidationFinding(6, "LONG_SINGLE_LINE", "WARNING", f"Long single line ({len(cleaned_en)} chars)")
                )

    # Gate 7: Unmanaged Corpus Collision & Regex Shadowing Preflight
    if store is not None:
        forms = compute_four_forms(jp)
        existing = store.conn.execute(
            """
            SELECT cf.rel_path, ce.line_no, ce.en_value
            FROM tl_corpus_entries ce
            JOIN tl_corpus_files cf ON cf.file_id = ce.file_id
            WHERE cf.ownership IN ('UNMANAGED', 'LEGACY_RENAMED')
              AND ce.form_trim_collapsed_sha = ?
              AND ce.scope_json IS NULL
            LIMIT 3
            """,
            (forms.trimmed_collapsed_sha,),
        ).fetchall()
        if existing:
            refs = ", ".join(f"{r['rel_path']}:{r['line_no']}" for r in existing)
            warnings.append(
                ValidationFinding(
                    7,
                    "UNMANAGED_DUPLICATE_PRESENT",
                    "WARNING",
                    f"Key currently exists in unmanaged/legacy file(s): {refs} (will be archived on export)",
                )
            )

    has_gate5_error = any(e.gate == 5 for e in errors)
    if has_gate5_error:
        gate5_status = "hard_reject"
    elif soft_flags:
        gate5_status = "soft_flag"
    else:
        gate5_status = "pass"

    return ValidationResult(
        ok=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        soft_flags=soft_flags,
        advisories=advisories,
        gate5_status=gate5_status,
        warning_review=warning_review,
    )


def _validate_glossary_free_row(
    entry: dict[str, Any],
    *,
    en_text: str,
    expected_source_sha: str,
) -> list[ValidationFinding]:
    """Run glossary-free safety gates for v2 approve when no glossary file is loaded."""
    errors: list[ValidationFinding] = []
    jp = str(entry["decoded_jp"])
    source_sha = str(entry["source_sha256"])
    cleaned_en = en_text.strip()

    if expected_source_sha != source_sha:
        errors.append(
            ValidationFinding(1, "SOURCE_DRIFT", "ERROR", "JP source hash changed since translation was saved")
        )
    if not cleaned_en:
        errors.append(ValidationFinding(1, "EMPTY_TRANSLATION", "ERROR", "Translation text is empty"))
        return errors

    escaped_rhs: str | None = None
    try:
        ek = escape_xuat_field(jp, is_key=True)
        ev = escape_xuat_field(cleaned_en, is_key=False)
        parsed = parse_xuat_line(f"{ek}={ev}", 1)
        if parsed.kind != "entry" or parsed.decoded_value != cleaned_en:
            errors.append(
                ValidationFinding(2, "CODEC_ROUNDTRIP_FAIL", "ERROR", "XUAT round-trip mismatch")
            )
        else:
            escaped_rhs = ev
    except XuatCodecError as exc:
        errors.append(ValidationFinding(2, "CODEC_ERROR", "ERROR", str(exc)))

    expected_ph = Counter(json.loads(str(entry.get("placeholders_json", "[]"))))
    actual_ph = Counter(extract_placeholders(cleaned_en))
    if expected_ph != actual_ph:
        errors.append(
            ValidationFinding(
                3,
                "PLACEHOLDER_MISMATCH",
                "ERROR",
                f"Placeholder mismatch: expected {dict(expected_ph)}, got {dict(actual_ph)}",
            )
        )

    expected_tags = Counter(json.loads(str(entry.get("tags_json", "[]"))))
    actual_tags = Counter(extract_rich_tags(cleaned_en))
    if expected_tags != actual_tags:
        errors.append(
            ValidationFinding(
                3,
                "TAG_MISMATCH",
                "ERROR",
                f"Rich-text tag mismatch: expected {dict(expected_tags)}, got {dict(actual_tags)}",
            )
        )

    _check_nesting(jp, cleaned_en, errors)
    _check_shared_rhs(jp, cleaned_en, escaped_rhs, errors)
    if str(entry.get("source_table") or "") not in _JP_QUIZ_ALLOW_TABLES and contains_japanese(cleaned_en):
        errors.append(
            ValidationFinding(
                4,
                "JP_LEAK",
                "ERROR",
                "Japanese kana/kanji characters remain in English translation",
            )
        )
    dummy_reason = detect_dummy_translation(jp, cleaned_en)
    if dummy_reason is not None:
        errors.append(
            ValidationFinding(4, "SUSPECT_DUMMY_TRANSLATION", "ERROR", dummy_reason)
        )
    wire_reason = _detect_wire_echo_leak(jp, cleaned_en)
    if wire_reason is not None:
        errors.append(
            ValidationFinding(4, "WIRE_ECHO_LEAK", "ERROR", wire_reason)
        )
    return errors


def approve_translations(
    *,
    store: WorkspaceStore,
    categories: list[str] | None = None,
    entry_ids: list[str] | None = None,
    include_draft: bool = False,
    ack_warnings: bool = False,
    ack_reason: str = _DEFAULT_ACK_REASON,
    glossary: ActiveGlossaryV4 | None = None,
    val_config: ValidationConfig | None = None,
    newline_strip: NewlineStripConfig | None = None,
) -> dict[str, Any]:
    """Validate and promote eligible REVIEWED (or DRAFT) translations to APPROVED atomically."""
    if glossary is not None and not isinstance(glossary, ActiveGlossaryV4):
        raise TypeError(f"glossary must be ActiveGlossaryV4 or None, got {type(glossary).__name__}")
    if ack_warnings and glossary is None:
        raise WarningAckError("Warning acknowledgement (--ack-warnings) requires an ActiveGlossaryV4")

    allowed = ["REVIEWED", "DRAFT"] if include_draft else ["REVIEWED"]
    ph = ",".join("?" for _ in allowed)
    sql = f"""
        SELECT
            e.*,
            t.source_sha256 AS tl_source_sha256,
            t.en_text,
            t.status AS tl_status,
            t.origin,
            t.origin_ref,
            t.validation_json
        FROM entries e
        JOIN translations t ON t.entry_id = e.entry_id
        WHERE e.presence_status = 'ACTIVE'
          AND t.status IN ({ph})
    """
    params: list[Any] = list(allowed)
    if categories:
        cph = ",".join("?" for _ in categories)
        sql += f" AND e.category IN ({cph})"
        params.extend(categories)
    if entry_ids:
        eph = ",".join("?" for _ in entry_ids)
        sql += f" AND e.entry_id IN ({eph})"
        params.extend(entry_ids)
    sql += " ORDER BY e.entry_id"

    now = utc_now_iso()
    active_val_cfg = val_config if val_config is not None else ValidationConfig()
    v4_engine = GlossaryPlaceholderEngine(glossary.rule_view_data) if glossary is not None else None
    clean_reason = ack_reason.strip() or _DEFAULT_ACK_REASON

    to_approve: list[tuple[dict[str, Any], dict[str, Any], WarningAck | None, bool]] = []
    blocked_details: list[dict[str, Any]] = []

    with store.transaction() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        # Phase 1: Preflight ALL candidate rows before any write.
        for r in rows:
            eid = str(r["entry_id"])
            tl_sha = str(r["tl_source_sha256"])
            en_text = str(r["en_text"])

            if glossary is None:
                err_list = _validate_glossary_free_row(r, en_text=en_text, expected_source_sha=tl_sha)
                if err_list:
                    blocked_details.append(
                        {
                            "entry_id": eid,
                            "reasons": [f"{e.code}: {e.message}" for e in err_list],
                        }
                    )
                    continue
                try:
                    existing_val = json.loads(str(r.get("validation_json") or "{}"))
                    if not isinstance(existing_val, dict):
                        existing_val = {}
                except ValueError:
                    existing_val = {}
                to_approve.append((r, existing_val, None, False))
                continue

            vres = validate_translation(
                entry=r,
                en_text=en_text,
                glossary=glossary,
                val_config=active_val_cfg,
                newline_strip=newline_strip,
                store=store,
                expected_source_sha=tl_sha,
                engine=v4_engine,
                ack_warnings=ack_warnings,
            )
            if not vres.ok:
                blocked_details.append(
                    {
                        "entry_id": eid,
                        "reasons": [f"{e.code}: {e.message}" for e in vres.errors],
                    }
                )
                continue
            if vres.soft_flags:
                blocked_details.append(
                    {
                        "entry_id": eid,
                        "reasons": [f"{s.code}: {s.message}" for s in vres.soft_flags],
                        "warning_fingerprint": (
                            vres.warning_review.get("fingerprint") if vres.warning_review else None
                        ),
                    }
                )
                continue

            new_ack: WarningAck | None = None
            clear_stale_ack = False
            val_dict = vres.to_dict()
            if glossary is not None:
                wr = vres.warning_review
                if wr is None:
                    clear_stale_ack = True
                elif ack_warnings and wr.get("required") is True and "acked_at" not in wr:
                    new_ack = materialize_warning_ack_from_validation(
                        snapshot=glossary,
                        entry_id=eid,
                        source_sha256=str(r["source_sha256"]),
                        cleaned_en=en_text.strip(),
                        warning_review=wr,
                        reason=clean_reason,
                        acked_at=now,
                    )
                    val_dict["warning_review"]["acked_at"] = new_ack.acked_at
                    val_dict["warning_review"]["reason"] = new_ack.reason

            to_approve.append((r, val_dict, new_ack, clear_stale_ack))

        # Phase 2: Atomic apply reusing store.upsert_translation for history logging.
        warnings_acked = 0
        for r, val_dict, new_ack, clear_stale_ack in to_approve:
            eid = str(r["entry_id"])
            if new_ack is not None:
                save_warning_ack(conn, new_ack)
                warnings_acked += 1
            elif clear_stale_ack:
                delete_warning_ack(conn, eid)

            store.upsert_translation(
                entry_id=eid,
                source_sha256=str(r["tl_source_sha256"]),
                en_text=str(r["en_text"]),
                status="APPROVED",
                origin=str(r["origin"]),
                origin_ref=str(r["origin_ref"]),
                validation=val_dict,
                now_iso=now,
                commit=False,
                allow_overwrite_protected=True,
            )

    return {
        "approved": len(to_approve),
        "blocked": len(blocked_details),
        "warnings_acked": warnings_acked,
        "blocked_details": blocked_details,
    }
