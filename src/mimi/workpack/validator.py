"""Deterministic 7-Gate validator for imported English translations."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from mimi.config import ValidationConfig
from mimi.db.store import WorkspaceStore
from mimi.extract.glossary_sync import GlossaryBundle
from mimi.extract.glossary_v3 import GlossarySnapshot
from mimi.extract.text_utils import (
    compile_term_pattern,
    contains_japanese,
    extract_placeholders,
    extract_rich_tags,
)
from mimi.xuat.codec import XuatCodecError, escape_xuat_field, parse_xuat_line
from mimi.xuat.lookup_forms import compute_four_forms

_TL_NOTE_RE = re.compile(r"\bTL\s*Note\s*:", re.IGNORECASE)
_WRAP_NORMALIZE_RE = re.compile(r"\\n|\r\n|\r|\n")
# Contract §5 exact XU003 leak scanner: default Python Unicode semantics, NO IGNORECASE, NO ASCII.
_V3_XU003_LEAK_RE = re.compile(
    r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
    r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
)
_DIALOGUE_CATEGORIES = frozenset({"HomeScreen", "GuildHouse", "Events", "Caravan"})


@dataclass(slots=True)
class ValidationFinding:
    gate: int
    code: str
    severity: str  # ERROR | WARNING
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass(slots=True)
class ValidationResult:
    ok: bool
    errors: list[ValidationFinding] = field(default_factory=list)
    warnings: list[ValidationFinding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": [e.to_dict() for e in self.errors],
            "warnings": [w.to_dict() for w in self.warnings],
        }


def validate_translation(
    *,
    entry: dict[str, Any],
    en_text: str,
    glossary: GlossaryBundle | GlossarySnapshot,
    val_config: ValidationConfig,
    store: WorkspaceStore | None = None,
    expected_source_sha: str | None = None,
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

    jp = str(entry["decoded_jp"])
    source_sha = str(entry["source_sha256"])
    category = str(entry["category"])
    cleaned_en = en_text.strip()

    # Gate 1: Identity & completeness (blank/corrupted expected_source_sha must not bypass drift)
    if expected_source_sha is not None and expected_source_sha != source_sha:
        errors.append(
            ValidationFinding(1, "SOURCE_DRIFT", "ERROR", "JP source hash changed since workpack creation")
        )
    if not cleaned_en:
        errors.append(ValidationFinding(1, "EMPTY_TRANSLATION", "ERROR", "Translation text is empty"))
        return ValidationResult(ok=False, errors=errors, warnings=warnings)

    # Gate 2: XUAT Codec Safety
    try:
        ek = escape_xuat_field(jp, is_key=True)
        ev = escape_xuat_field(cleaned_en, is_key=False)
        parsed = parse_xuat_line(f"{ek}={ev}", 1)
        if parsed.kind != "entry" or parsed.decoded_value != cleaned_en:
            errors.append(
                ValidationFinding(2, "CODEC_ROUNDTRIP_FAIL", "ERROR", "XUAT round-trip mismatch")
            )
    except XuatCodecError as exc:
        errors.append(ValidationFinding(2, "CODEC_ERROR", "ERROR", str(exc)))

    # Gate 3: Tag & Placeholder Parity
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

    # Gate 4: Untranslated / Half-Translated JP Leak
    if contains_japanese(cleaned_en):
        errors.append(
            ValidationFinding(
                4,
                "JP_LEAK",
                "ERROR",
                "Japanese kana/kanji characters remain in English translation",
            )
        )

    # Gate 5: Glossary & Guardrail Compliance
    if is_v3:
        # Contract §5 RT-05 safety floor: wrap-normalized TL_NOTE_LEAK + raw & normalized XU003.
        norm_en = _WRAP_NORMALIZE_RE.sub(" ", cleaned_en)
        if _TL_NOTE_RE.search(norm_en):
            errors.append(
                ValidationFinding(
                    5,
                    "TL_NOTE_LEAK",
                    "ERROR",
                    "Translator note ('TL Note:') is forbidden in XUAT value",
                )
            )
        if _V3_XU003_LEAK_RE.search(cleaned_en) or _V3_XU003_LEAK_RE.search(norm_en):
            errors.append(
                ValidationFinding(
                    5,
                    "XU003_TOKEN_LEAK",
                    "ERROR",
                    "Forbidden placeholder/token leak detected (Contract §5 XU003)",
                )
            )
    else:
        assert isinstance(glossary, GlossaryBundle)
        if glossary.forbidden_rhs_patterns:
            for fpat in glossary.forbidden_rhs_patterns:
                if fpat.compiled.search(cleaned_en):
                    errors.append(ValidationFinding(5, fpat.rule_id, "ERROR", fpat.reason))
        elif _TL_NOTE_RE.search(cleaned_en):
            errors.append(
                ValidationFinding(5, "TL_NOTE_LEAK", "ERROR", "Translator note ('TL Note:') is forbidden in XUAT value")
            )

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
    lines = cleaned_en.split("\n")
    if category in _DIALOGUE_CATEGORIES:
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

    return ValidationResult(ok=len(errors) == 0, errors=errors, warnings=warnings)
