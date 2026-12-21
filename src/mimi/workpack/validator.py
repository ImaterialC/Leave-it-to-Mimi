"""Deterministic 7-Gate validator and safe approval engine for English translations."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.config import NewlineStripConfig, ValidationConfig
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.glossary_sync import GlossaryBundle
from mimi.extract.glossary_v3 import GlossarySnapshot, GlossaryV3Error
from mimi.extract.glossary_v3_matcher import (
    AvoidRule,
    GlossaryContext,
    GlossaryV3Matcher,
    OccurrenceMatchResult,
    resolve_v3_entry_context,
)
from mimi.extract.text_utils import (
    compile_term_pattern,
    contains_japanese,
    extract_placeholders,
    extract_rich_tags,
    sha256_text,
)
from mimi.ops.protocol import detect_dummy_translation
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
    WRAP_NORMALIZE_RE,
    scan_translation_rhs,
    validate_rich_tag_nesting,
)

_DIALOGUE_CATEGORIES = frozenset({"HomeScreen", "GuildHouse", "Events", "Caravan"})
_NON_DIALOGUE_CARAVAN_TABLES = frozenset(
    {
        "caravan_dish",
        "caravan_buddy",
        "caravan_buff_disp",
        "caravan_treasure",
        "caravan_event_effect",
        "caravan_rival_bonus",
    }
)
_DEFAULT_ACK_REASON = "Acknowledged via approve --ack-warnings"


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
class V3AvoidEvaluation:
    error_findings: tuple[ValidationFinding, ...]
    warning_findings: tuple[ValidationFinding, ...]
    advisory_findings: tuple[ValidationFinding, ...]
    warning_hits: tuple[WarningAvoidHit, ...]


def _compile_v3_avoid_pattern(
    literal: str,
    *,
    en: str,
    plural_en: str,
) -> tuple[re.Pattern[str], bool]:
    """Compile Contract §5 asymmetric avoid regex with per-entry en/plural_en case override."""
    body = rf"(?<![A-Za-z0-9'\u2019]){re.escape(literal)}(?![A-Za-z0-9])"
    icase_pat = re.compile(body, re.IGNORECASE)
    if (en and icase_pat.search(en)) or (plural_en and icase_pat.search(plural_en)):
        return re.compile(body), True
    return icase_pat, False


def evaluate_v3_avoid_rules(
    en_text: str,
    match_result: OccurrenceMatchResult,
) -> V3AvoidEvaluation:
    """Evaluate per-entry AvoidRule records independently per Contract §5.

    NEVER reads flattened prompt-summary fields (MatchedTerm.enforce / MatchedTerm.avoid).
    """
    norm_en = WRAP_NORMALIZE_RE.sub(" ", en_text)

    # Collect per-entry source spans from accepted span matches and stutter skips.
    spans_by_entry_id: dict[int, list[list[int]]] = defaultdict(list)
    for sm in match_result.span_matches:
        spans_by_entry_id[sm.source_entry_id].append([sm.start, sm.end])
    for sk in match_result.stutter_skips:
        spans_by_entry_id[sk.source_entry_id].append([sk.start, sk.end])

    # Deduplicate AvoidRule strictly by rule.entry_id in deterministic sorted order.
    rules_by_id: dict[int, AvoidRule] = {}
    for mt in match_result.matched_terms:
        for rule in mt.avoid_rules:
            rules_by_id.setdefault(rule.entry_id, rule)

    error_findings: list[ValidationFinding] = []
    warning_findings: list[ValidationFinding] = []
    advisory_findings: list[ValidationFinding] = []
    warning_hits: list[WarningAvoidHit] = []

    for rule_eid in sorted(rules_by_id):
        rule = rules_by_id[rule_eid]
        if rule.enforce == "none" or not rule.avoid:
            continue
        source_spans = spans_by_entry_id.get(rule.entry_id, [])
        for bad in rule.avoid:
            if not bad:
                continue
            pat, case_sensitive = _compile_v3_avoid_pattern(
                bad,
                en=rule.en,
                plural_en=rule.plural_en,
            )
            for m in pat.finditer(norm_en):
                details: dict[str, Any] = {
                    "glossary_entry_id": rule.entry_id,
                    "enforce": rule.enforce,
                    "jp": rule.jp,
                    "recommended_en": rule.en,
                    "avoid_literal": bad,
                    "matched_text": m.group(0),
                    "en_span": [m.start(), m.end()],
                    "source_spans": source_spans,
                    "case_sensitive": case_sensitive,
                }
                msg = (
                    f"Use '{rule.en}' instead of '{m.group(0)}' "
                    f"(avoid '{bad}' for '{rule.jp}', entry #{rule.entry_id})"
                )
                if rule.enforce == "error":
                    error_findings.append(
                        ValidationFinding(5, "GLOSSARY_FORBIDDEN_SPELLING", "ERROR", msg, details=details)
                    )
                elif rule.enforce == "warning":
                    warning_findings.append(
                        ValidationFinding(5, "GLOSSARY_AVOID_WARNING", "WARNING", msg, details=details)
                    )
                    warning_hits.append(
                        WarningAvoidHit(
                            glossary_entry_id=rule.entry_id,
                            avoid_literal=bad,
                            recommended_en=rule.en,
                            matched_text=m.group(0),
                            en_span=(m.start(), m.end()),
                        )
                    )
                else:
                    advisory_findings.append(
                        ValidationFinding(5, "GLOSSARY_AVOID_ADVISORY", "ADVISORY", msg, details=details)
                    )

    return V3AvoidEvaluation(
        error_findings=tuple(error_findings),
        warning_findings=tuple(warning_findings),
        advisory_findings=tuple(advisory_findings),
        warning_hits=tuple(warning_hits),
    )


def _check_shared_rhs_and_nesting(
    *,
    jp: str,
    cleaned_en: str,
    escaped_rhs: str | None,
    errors: list[ValidationFinding],
) -> None:
    """Shared Gate 3 tag-nesting and Gate 5 RHS guardrail checks (TL_NOTE_LEAK + XU003)."""
    nest_res = validate_rich_tag_nesting(cleaned_en, source_text=jp)
    if not nest_res.ok:
        errors.append(
            ValidationFinding(3, "TAG_NESTING_ERROR", "ERROR", nest_res.reason)
        )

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


def validate_translation(
    *,
    entry: dict[str, Any],
    en_text: str,
    glossary: GlossaryBundle | GlossarySnapshot,
    val_config: ValidationConfig,
    newline_strip: NewlineStripConfig | None = None,
    store: WorkspaceStore | None = None,
    expected_source_sha: str | None = None,
    matcher: GlossaryV3Matcher | None = None,
    glossary_context: GlossaryContext | None = None,
    warning_ack: WarningAck | None = None,
    ack_warnings: bool = False,
) -> ValidationResult:
    """Run all 7 deterministic gates on a single (entry, en_text) candidate."""
    if isinstance(glossary, GlossarySnapshot):
        is_v3 = True
    elif isinstance(glossary, GlossaryBundle):
        is_v3 = False
    else:
        raise TypeError(
            f"glossary must be GlossaryBundle or GlossarySnapshot, got {type(glossary).__name__}"
        )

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

    nest_res = validate_rich_tag_nesting(cleaned_en, source_text=jp)
    if not nest_res.ok:
        errors.append(
            ValidationFinding(3, "TAG_NESTING_ERROR", "ERROR", nest_res.reason)
        )

    # Gate 4: Untranslated / Half-Translated JP Leak & dummy/sabotage guard
    if contains_japanese(cleaned_en):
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

    # Gate 5: Glossary & Guardrail Compliance
    if is_v3:
        assert isinstance(glossary, GlossarySnapshot)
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

        occ_context: GlossaryContext = (
            glossary_context
            if glossary_context is not None
            else resolve_v3_entry_context(source_table, field_path, category)
        )
        active_matcher = matcher if matcher is not None else GlossaryV3Matcher(glossary)
        try:
            match_res = active_matcher.match_occurrence(
                jp,
                context=occ_context,
                authorized_entity_ids=None,
                is_regex_line=False,
            )
        except GlossaryV3Error as exc:
            err_code = f"GLOSSARY_V3_{exc.code.upper()}"
            errors.append(ValidationFinding(5, err_code, "ERROR", str(exc)))
        else:
            avoid_eval = evaluate_v3_avoid_rules(cleaned_en, match_res)
            errors.extend(avoid_eval.error_findings)
            warnings.extend(avoid_eval.warning_findings)
            advisories.extend(avoid_eval.advisory_findings)

            if avoid_eval.warning_hits:
                en_sha = sha256_text(cleaned_en)
                w_digest = compute_warning_digest(avoid_eval.warning_hits)
                live_fp = compute_warning_fingerprint(
                    profile=glossary.profile,
                    contract_revision=glossary.contract_revision,
                    entry_id=entry_id,
                    source_sha256=source_sha,
                    en_sha256=en_sha,
                    glossary_sha256=glossary.sha256,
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
                    glossary_sha256=glossary.sha256,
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
    else:
        assert isinstance(glossary, GlossaryBundle)
        norm_en = WRAP_NORMALIZE_RE.sub(" ", cleaned_en)
        tl_note_reason = "Translator note ('TL Note:') is forbidden in XUAT value"
        for fpat in glossary.forbidden_rhs_patterns:
            if fpat.rule_id == "TL_NOTE_LEAK" and fpat.reason:
                tl_note_reason = fpat.reason
                break

        emitted_rhs_rules: set[tuple[int, str]] = set()
        rhs_res = scan_translation_rhs(cleaned_en, raw_rhs=escaped_rhs)
        if rhs_res.has_tl_note:
            errors.append(ValidationFinding(5, "TL_NOTE_LEAK", "ERROR", tl_note_reason))
            emitted_rhs_rules.add((5, "TL_NOTE_LEAK"))
        if rhs_res.has_xu003:
            errors.append(
                ValidationFinding(
                    5,
                    "XU003_TOKEN_LEAK",
                    "ERROR",
                    "Forbidden placeholder/token leak detected (Contract §5 XU003)",
                )
            )
            emitted_rhs_rules.add((5, "XU003_TOKEN_LEAK"))

        for fpat in glossary.forbidden_rhs_patterns:
            rule_key = (5, fpat.rule_id)
            if rule_key in emitted_rhs_rules:
                continue
            if fpat.compiled.search(cleaned_en) or fpat.compiled.search(norm_en):
                errors.append(ValidationFinding(5, fpat.rule_id, "ERROR", fpat.reason))
                emitted_rhs_rules.add(rule_key)

        seen_glossary_entries: set[tuple[str, str]] = set()
        for g_entry in (*glossary.characters.values(), *glossary.terms.values()):
            key_id = (g_entry.kind, g_entry.jp)
            if key_id in seen_glossary_entries:
                continue
            seen_glossary_entries.add(key_id)
            if not g_entry.avoid or g_entry.enforce == "advisory":
                continue
            if not g_entry.matches_jp(jp):
                continue
            for bad in g_entry.avoid:
                if not bad:
                    continue
                if compile_term_pattern(bad).search(cleaned_en):
                    msg = f"Use '{g_entry.preferred_en}' instead of '{bad}' for '{g_entry.jp}'"
                    if g_entry.enforce == "error":
                        errors.append(ValidationFinding(5, "GLOSSARY_FORBIDDEN_SPELLING", "ERROR", msg))
                    else:
                        warnings.append(ValidationFinding(5, "GLOSSARY_FORBIDDEN_SPELLING", "WARNING", msg))

    # Gate 6: Dialogue / UI Length & Line Count Warnings
    # Skip newline/line-length penalties for fields configured in newline_strip.rhs_fields
    # (export collapses \n to spaces so in-game word-wrap handles wrapping cleanly).
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    if not nl_cfg.should_strip_rhs(source_table, field_path):
        lines = cleaned_en.split("\n")
        is_dialogue = (
            category in _DIALOGUE_CATEGORIES
            and source_table not in _NON_DIALOGUE_CARAVAN_TABLES
        )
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

    _check_shared_rhs_and_nesting(
        jp=jp,
        cleaned_en=cleaned_en,
        escaped_rhs=escaped_rhs,
        errors=errors,
    )
    dummy_reason = detect_dummy_translation(jp, cleaned_en)
    if dummy_reason is not None:
        errors.append(
            ValidationFinding(4, "SUSPECT_DUMMY_TRANSLATION", "ERROR", dummy_reason)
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
    glossary: GlossaryBundle | GlossarySnapshot | None = None,
    val_config: ValidationConfig | None = None,
    newline_strip: NewlineStripConfig | None = None,
) -> dict[str, Any]:
    """Validate and promote eligible REVIEWED (or DRAFT) translations to APPROVED atomically.

    - Under v2: glossary may be None; enforces SOURCE_DRIFT, Gate 2 codec round-trip,
      placeholder/tag parity, P2 rich-text tag nesting, and shared RHS scanning (TL_NOTE_LEAK + XU003).
    - Under v3-safe-external-1: requires GlossarySnapshot; runs full Gate 1-7 + AvoidRule +
      warning acknowledgement checks. Passing --ack-warnings acknowledges soft-flagged warning
      hits atomically with a drift-detecting meta['warning_ack:<entry_id>'] fingerprint.
      Hard errors are never waivable.
    """
    is_v3 = isinstance(glossary, GlossarySnapshot)
    if ack_warnings and not is_v3:
        raise WarningAckError(
            "Warning acknowledgement (--ack-warnings) is only supported under profile 'v3-safe-external-1'"
        )
    if glossary is not None and not is_v3 and not isinstance(glossary, GlossaryBundle):
        raise TypeError(
            f"glossary must be GlossaryBundle, GlossarySnapshot, or None, got {type(glossary).__name__}"
        )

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
    matcher = GlossaryV3Matcher(glossary) if is_v3 else None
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
                matcher=matcher,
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
            if is_v3:
                assert isinstance(glossary, GlossarySnapshot)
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
