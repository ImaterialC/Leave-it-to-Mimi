"""Seven deterministic Stage 4 validation gates and strict response parsing."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from mimi.exit_codes import WorkflowValidationError
from mimi.extract.db_text import extract_placeholder_tokens
from mimi.workflow.glossary_matcher import (
    routing_for,
    terms_present,
    validator_policy_sha256,
)
from mimi.xuat.codec import encode_xuat_line
from mimi.xuat.tags import validate_tags_and_placeholders, visible_len

MAX_PAYLOAD_BYTES = 8 * 1024 * 1024
_FENCE = re.compile(r"\A[ \t\r\n]*```json\r?\n(.*?)\r?\n```[ \t\r\n]*\Z", re.DOTALL)
_PLACEHOLDER = re.compile(r"\{\{[^{}]+\}\}|\{[^{}]+\}")
_COLOR_MARKUP = re.compile(r"\[[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?\]")
_NUM = re.compile(r"(?<![A-Za-z0-9])([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?!\d)")
_EN_UNIT = re.compile(
    r"(?<![A-Za-z])(?:seconds?|secs?|sec|turns?|times?|percent|pct|x|\u00d7|%|-fold)(?![A-Za-z])",
    re.I,
)
_UNITY = re.compile(
    r"<(?P<close>/)?(?P<name>color|size|b|i|material|quad|ruby|rt|rb|sprite|br|link|align|alpha|indent|line-height|margin|mark|mspace|noparse|page|pos|rotate|s|u|sub|sup|voffset|width|cspace)(?P<attrs>(?:[ \t]+[^<>]*|=[^<>]*)?)\s*/?>",
    re.I,
)
_BLOCKED_RANGES = (
    (0x3040, 0x309F),
    (0x30A0, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2FA1F),
    (0x30000, 0x323AF),
    (0xFF66, 0xFF9F),
    (0x3000, 0x303F),
    (0x31F0, 0x31FF),
    (0xFF01, 0xFF65),
    (0x1AFF0, 0x1B16F),
    (0x3200, 0x33FF),
    (0x1F200, 0x1F2FF),
    (0xFFFD, 0xFFFD),
)
_NON_SCRIPT_PUNCTUATION_RANGES = ((0x3000, 0x303F), (0xFF01, 0xFF65), (0x3200, 0x33FF))


def _reject_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"DUPLICATE_JSON_KEY:{key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"NONFINITE_JSON_CONSTANT:{value}")


def _walk_json_strings(value: Any, *, path: str = "$", errors: list[str]) -> None:
    if isinstance(value, str):
        for char in value:
            cp = ord(char)
            cat = unicodedata.category(char)
            if 0xD800 <= cp <= 0xDFFF:
                errors.append(f"G1_LONE_SURROGATE:{path}")
                break
            if cp == 0 or 0x80 <= cp <= 0x9F or cat == "Cf":
                errors.append(f"G1_FORBIDDEN_STRING_CODEPOINT:{path}")
                break
    elif isinstance(value, dict):
        for key, item in value.items():
            _walk_json_strings(key, path=f"{path}.<key>", errors=errors)
            _walk_json_strings(item, path=f"{path}.{key}", errors=errors)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk_json_strings(item, path=f"{path}[{index}]", errors=errors)


def parse_json_payload(payload: str | bytes, *, expected_ids: set[str]) -> list[dict[str, Any]]:
    """Parse a whole response before any caller is allowed to write to SQLite."""
    try:
        raw = payload if isinstance(payload, bytes) else payload.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise WorkflowValidationError(
            "JSON payload contains a lone surrogate.", error_code="GATE_1_FAILED"
        ) from exc
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise WorkflowValidationError(
            "JSON payload exceeds 8 MiB.",
            error_code="PAYLOAD_TOO_LARGE",
            detail={"max_bytes": MAX_PAYLOAD_BYTES},
        )
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkflowValidationError(
            "JSON payload is not valid UTF-8.", error_code="INVALID_JSON_UTF8"
        ) from exc
    raw_errors = [
        f"G1_FORBIDDEN_RAW_CODEPOINT:U+{ord(ch):04X}"
        for ch in text
        if 0x80 <= ord(ch) <= 0x9F or unicodedata.category(ch) == "Cf"
    ]
    if raw_errors:
        raise WorkflowValidationError(
            "JSON payload contains forbidden controls or format characters.",
            error_code="GATE_1_FAILED",
            detail={"gate_errors": raw_errors},
        )
    fenced = _FENCE.fullmatch(text)
    if fenced:
        text = fenced.group(1)
    elif "```" in text:
        raise WorkflowValidationError(
            "Only one complete outer json fence is accepted.",
            error_code="GATE_1_FAILED",
            detail={"gate_errors": ["INVALID_JSON_FENCE"]},
        )
    try:
        data = json.loads(
            text,
            object_pairs_hook=_reject_pairs,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise WorkflowValidationError(
            "Response is not strict JSON.",
            error_code="GATE_1_FAILED",
            detail={"gate_errors": [str(exc)]},
        ) from exc
    string_errors: list[str] = []
    _walk_json_strings(data, errors=string_errors)
    if string_errors:
        raise WorkflowValidationError(
            "JSON contains unsafe decoded strings.",
            error_code="GATE_1_FAILED",
            detail={"gate_errors": string_errors},
        )
    if not isinstance(data, list):
        raise WorkflowValidationError(
            "Response root must be a JSON array.",
            error_code="GATE_1_FAILED",
            detail={"gate_errors": ["ROOT_NOT_ARRAY"]},
        )
    seen: set[str] = set()
    for index, item in enumerate(data):
        if not isinstance(item, dict) or set(item) - {"entry_id", "translation", "review_note"}:
            raise WorkflowValidationError(
                "Response item has invalid properties.",
                error_code="GATE_1_FAILED",
                detail={"index": index, "allowed": ["entry_id", "translation", "review_note"]},
            )
        if "entry_id" not in item or "translation" not in item:
            raise WorkflowValidationError(
                "Response item requires entry_id and translation.",
                error_code="GATE_1_FAILED",
                detail={"index": index},
            )
        if not isinstance(item["entry_id"], str) or not item["entry_id"].strip():
            raise WorkflowValidationError(
                "entry_id must be nonempty text.", error_code="GATE_1_FAILED"
            )
        if not isinstance(item["translation"], str) or not item["translation"].strip():
            raise WorkflowValidationError(
                "translation must be nonempty text.", error_code="GATE_1_FAILED"
            )
        if "review_note" in item and not isinstance(item["review_note"], str):
            raise WorkflowValidationError("review_note must be text.", error_code="GATE_1_FAILED")
        eid = item["entry_id"]
        if eid in seen or eid not in expected_ids:
            raise WorkflowValidationError(
                "Response contains duplicate or unknown entry IDs.",
                error_code="GATE_1_FAILED",
                detail={"entry_id": eid, "duplicate": eid in seen},
            )
        seen.add(eid)
    if seen != expected_ids:
        raise WorkflowValidationError(
            "Response ID set does not match the expected import set.",
            error_code="GATE_1_FAILED",
            detail={"missing": sorted(expected_ids - seen), "extra": sorted(seen - expected_ids)},
        )
    return data


@dataclass
class CandidateResult:
    entry_id: str
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)


def _tag_attribute_signature(text: str) -> Counter[tuple[str, str, str]]:
    tokens: Counter[tuple[str, str, str]] = Counter()
    for match in _UNITY.finditer(text):
        name = match.group("name").lower()
        attrs = match.group("attrs").strip()
        raw = match.group(0)
        if name == "br" and re.fullmatch(r"<br\s*/?>", raw, re.I) is None:
            continue
        # Canonicalize attribute whitespace but preserve attribute/value spelling.
        attrs = re.sub(r"\s*=\s*", "=", attrs)
        attrs = re.sub(r"\s+", " ", attrs)
        tokens[(match.group("close") or "", name, attrs)] += 1
    return tokens


def _check_braces(text: str) -> bool:
    masked = _PLACEHOLDER.sub("", text)
    return "{" in masked or "}" in masked


def _normalize_digits(text: str) -> str:
    out = []
    for char in text:
        try:
            out.append(str(unicodedata.decimal(char)))
        except (TypeError, ValueError):
            out.append(char)
    value = "".join(out)
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", value)


def _numeric_multiset(text: str, configs: dict[str, Any]) -> Counter[tuple[Decimal | None, str]]:
    original_text = text
    text = _UNITY.sub(" ", text)
    text = _COLOR_MARKUP.sub(" ", text)
    text = _PLACEHOLDER.sub(" ", text)
    for placeholder in extract_placeholder_tokens(text):
        text = text.replace(placeholder, " ")
    source = _normalize_digits(text)
    synonyms = configs.get("unit_synonyms", {})
    aliases: list[tuple[str, str]] = []
    for kind, key in (
        ("seconds", "seconds"),
        ("turns", "turns"),
        ("percent", "percent"),
        ("multiplier", "multipliers"),
        ("count", "counts"),
    ):
        aliases.extend((str(term), kind) for term in synonyms.get(key, []))
    aliases.sort(key=lambda item: (-len(item[0]), item[0].casefold()))
    units = {alias.casefold(): kind for alias, kind in aliases}
    tokens: Counter[tuple[Decimal | None, str]] = Counter()
    for placeholder in extract_placeholder_tokens(original_text):
        position = original_text.find(placeholder)
        tail = original_text[position + len(placeholder) :].lstrip()
        if tail.startswith(("%", "\uff05")):
            tokens[(None, "percent")] += 1
            continue
        for alias, kind in aliases:
            if tail[: len(alias)].casefold() == alias.casefold():
                tokens[(None, kind)] += 1
                break
    consumed: list[tuple[int, int]] = []
    # Prefix multiplier tokens; the left boundary deliberately prevents parsing 0x1F as x1.
    for prefix in ("x", "\u00d7"):
        for prefixed in re.finditer(
            rf"(?<![A-Za-z0-9]){re.escape(prefix)}(\d+(?:\.\d+)?)", source, re.I
        ):
            try:
                tokens[(Decimal(prefixed.group(1)), "multiplier")] += 1
            except InvalidOperation:
                pass
            consumed.append(prefixed.span())
    for match in _NUM.finditer(source):
        if any(begin <= match.start() < end for begin, end in consumed):
            continue
        raw_num = match.group(1).replace(",", "")
        end = match.end()
        tail = source[end:]
        unit = ""
        if tail.lstrip().casefold().startswith("times"):
            unit = "times"
        for alias, _kind in () if unit else aliases:
            if tail[: len(alias)].casefold() == alias.casefold():
                unit = alias
                break
            stripped = tail.lstrip()
            if stripped[: len(alias)].casefold() == alias.casefold():
                unit = alias
                break
        immediate_letters = re.match(r"[A-Za-z]+", tail)
        if immediate_letters and not unit:
            ordinal = re.match(r"(?:st|nd|rd|th)\b", tail, re.I)
            if ordinal is None:
                consumed.append(match.span())
                continue
        kind = units.get(unit.casefold(), "dimensionless") if unit else "dimensionless"
        try:
            value = Decimal(raw_num)
        except InvalidOperation:
            continue
        # A following English "times" can mean either count or multiplier.
        if unit.casefold() == "times":
            kind = "multiplier_or_count"
        if value == 0 and unit.casefold() == "x" and re.match(r"x[0-9a-f]+", tail, re.I):
            consumed.append(match.span())
            continue
        tokens[(value, kind)] += 1
        consumed.append(match.span())
    ordinal_words = {
        "first": 1,
        "second": 2,
        "third": 3,
        "fourth": 4,
        "fifth": 5,
        "sixth": 6,
        "seventh": 7,
        "eighth": 8,
        "ninth": 9,
        "tenth": 10,
    }
    for word in re.finditer(
        r"(?<![A-Za-z0-9])(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)(?![A-Za-z0-9])",
        source,
        re.I,
    ):
        ordinal = ordinal_words[word.group(0).casefold()]
        tokens[(Decimal(ordinal), "ordinal")] += 1
    # Digit and word ordinals share an ordinal kind; 1\u756a\u76ee maps to first/1st.
    for match in re.finditer(r"(?<!\d)(\d+)\u756a\u76ee", source):
        tokens[(Decimal(match.group(1)), "ordinal")] += 1
        base = (Decimal(match.group(1)), "dimensionless")
        if tokens[base]:
            tokens[base] -= 1
            if not tokens[base]:
                del tokens[base]
    for match in re.finditer(r"(?<![A-Za-z0-9])(\d+)(st|nd|rd|th)(?![A-Za-z])", source, re.I):
        tokens[(Decimal(match.group(1)), "ordinal")] += 1
        base = (Decimal(match.group(1)), "dimensionless")
        if tokens[base]:
            tokens[base] -= 1
            if not tokens[base]:
                del tokens[base]
    # Deterministic common multi-part suffix forms: 1\u4e075000 -> 15000,
    # with thousand/hundred-million forms handled by the same arithmetic.
    suffixes = (
        ("\u5104", Decimal(100000000)),
        ("\u4e07", Decimal(10000)),
        ("\u5343", Decimal(1000)),
    )
    for suffix, scale in suffixes:
        pattern = rf"(?<!\d)(\d+){suffix}(\d+)?"
        for match in re.finditer(pattern, source):
            tokens[
                (Decimal(match.group(1)) * scale + Decimal(match.group(2) or 0), "dimensionless")
            ] += 1
            # Remove ordinary tokens consumed by this compound.
            for raw_match in list(_NUM.finditer(source)):
                if match.start() <= raw_match.start() < match.end():
                    key = (Decimal(raw_match.group(1).replace(",", "")), "dimensionless")
                    if tokens[key]:
                        tokens[key] -= 1
                        if not tokens[key]:
                            del tokens[key]
    return tokens


def _compare_counters(source: Counter, target: Counter) -> bool:
    # Resolve ambiguous English "times" only against unmatched equal-value count/multiplier tokens.
    for (value, kind), count in list(target.items()):
        if kind != "multiplier_or_count":
            continue
        remaining = count
        resolved: str | None = None
        for candidate in ("multiplier", "count"):
            available = source[(value, candidate)] - target[(value, candidate)]
            used = min(remaining, max(0, available))
            remaining -= used
            if used:
                resolved = candidate
            if remaining == 0:
                break
        if remaining:
            return False
        del target[(value, kind)]
        target[(value, resolved or "multiplier")] += count
    return source == target


def _gate4(text: str, config: dict[str, Any]) -> list[str]:
    allow = config.get("gate4_allowlist", {})
    allowed_points = {
        int(v, 16) if isinstance(v, str) else int(v) for v in allow.get("codepoints", [])
    }
    allowed_tokens = set(allow.get("tokens", []))
    script_ranges = (
        (0x3040, 0x30FF),
        (0x31F0, 0x31FF),
        (0x3400, 0x4DBF),
        (0x4E00, 0x9FFF),
        (0xF900, 0xFAFF),
        (0x20000, 0x2FA1F),
        (0x30000, 0x323AF),
        (0xFF66, 0xFF9F),
        (0x1AFF0, 0x1B16F),
    )
    allowed_chars: set[str] = set()
    for token in allowed_tokens:
        for char in token:
            cp = ord(char)
            if unicodedata.category(char)[0] in {"P", "S"} and not any(
                start <= cp <= end for start, end in script_ranges
            ):
                allowed_chars.add(char)
    failures: list[str] = []
    for char in text:
        cp = ord(char)
        blocked = any(start <= cp <= end for start, end in _BLOCKED_RANGES)
        is_punctuation_symbol = unicodedata.category(char)[0] in {"P", "S"}
        exempt = (cp in allowed_points and is_punctuation_symbol) or char in allowed_chars
        if (
            blocked
            and exempt
            and not any(start <= cp <= end for start, end in script_ranges)
            and cp != 0xFFFD
        ):
            blocked = False
        if blocked:
            failures.append(f"G4_BLOCKED_CODEPOINT:U+{cp:04X}")
    return failures


def validate_candidate(
    *,
    entry_id: str,
    source_key_text: str,
    translation: str,
    source_table: str,
    field_path: str,
    routing_scope: str,
    configs: dict[str, dict[str, Any]],
    waiver_gates: set[str] | None = None,
) -> CandidateResult:
    """Run deterministic gates 2-7 on one current source/translation pair."""
    waiver_gates = waiver_gates or set()
    errors: list[str] = []
    warnings: list[str] = []
    rules = configs["routing_rules"]
    glossary = configs["glossary"]
    resolved = routing_for(rules, source_table, field_path, routing_scope)
    route = resolved

    tag_result = validate_tags_and_placeholders(source_key_text, translation)
    if not tag_result.ok:
        errors.extend(f"G2_{item}" for item in tag_result.errors)
    if any(
        match.group("name").lower() == "br"
        and re.fullmatch(r"<br\s*/?>", match.group(0), re.I) is None
        for match in _UNITY.finditer(translation)
    ):
        errors.append("G2_BR_ATTRIBUTES_FORBIDDEN")
    if _tag_attribute_signature(source_key_text) != _tag_attribute_signature(translation):
        errors.append("G2_UNITY_ATTRIBUTE_MISMATCH")
    if _check_braces(translation):
        errors.append("G2_STRAY_BRACE")

    for label, value in (("source", source_key_text), ("translation", translation)):
        for char in value:
            cp = ord(char)
            cat = unicodedata.category(char)
            if (
                0xD800 <= cp <= 0xDFFF
                or cat == "Cf"
                or (cat == "Cc" and char not in "\n\t")
                or cp in (0x2028, 0x2029)
            ):
                errors.append(f"G3_UNSAFE_TEXT:{label}:U+{cp:04X}")
                break
    try:
        encode_xuat_line(source_key_text, translation)
    except Exception as exc:
        errors.append(f"G3_XUAT_CODEC:{getattr(exc, 'error_code', type(exc).__name__)}")

    errors.extend(_gate4(translation, rules))

    numeric_policy = str(route.get("numeric_policy", "WARN")).upper()
    source_nums = _numeric_multiset(source_key_text, glossary)
    target_nums = _numeric_multiset(translation, glossary)
    if not _compare_counters(source_nums, target_nums):
        code = "G5_NUMERIC_OR_UNIT_MISMATCH"
        normalized_source = _normalize_digits(source_key_text)
        single_target = (
            source_table in {"skill_data", "skill_action"}
            and re.search(r"(?<!\d)1\s*(?:\u30ad\u30e3\u30e9|\u4f53)", normalized_source)
            is not None
        )
        source_without_single_target = Counter(source_nums)
        single_key = (Decimal(1), "dimensionless")
        if single_target and source_without_single_target[single_key]:
            source_without_single_target[single_key] -= 1
            if not source_without_single_target[single_key]:
                del source_without_single_target[single_key]
        single_target_omission = single_target and _compare_counters(
            source_without_single_target, Counter(target_nums)
        )
        if numeric_policy == "FAIL" and not single_target_omission:
            errors.append(code)
        else:
            warnings.append(code)

    magnitude_policy = str(route.get("magnitude_policy", "WARN")).upper()
    source_tiers: Counter[str] = Counter()
    magnitude_chars: set[str] = set()
    classified_magnitude = False
    for tier in glossary.get("magnitude_tiers", []):
        phrases = tier.get("source_jp", [])
        if isinstance(phrases, str):
            phrases = [phrases]
        magnitude_chars.update(char for phrase in phrases for char in str(phrase))
        excluded = [str(value) for value in tier.get("excluded_jp_compounds", [])]
        allowed = [str(value) for value in tier.get("allowed_jp_compounds", [])]
        phrase_match = any(str(phrase) in source_key_text for phrase in phrases)
        excluded_match = any(value and value in source_key_text for value in excluded)
        allowed_match = not allowed or any(value and value in source_key_text for value in allowed)
        if phrase_match and not excluded_match and allowed_match:
            source_tiers[str(tier.get("tier", ""))] += 1
            classified_magnitude = True
    if any(char in source_key_text for char in magnitude_chars) and not classified_magnitude:
        warnings.append("G5_UNKNOWN_MAGNITUDE_COMPOUND")
    target_folded = translation.casefold()
    target_tiers: Counter[str] = Counter()
    for tier in glossary.get("magnitude_tiers", []):
        for target in tier.get("target_en", []):
            if re.search(
                rf"(?<![A-Za-z0-9]){re.escape(str(target).casefold())}(?![A-Za-z0-9])",
                target_folded,
            ):
                target_tiers[str(tier.get("tier", ""))] += 1
    if source_tiers != target_tiers:
        if magnitude_policy == "FAIL":
            errors.append("G5_MAGNITUDE_TIER_MISMATCH")
        else:
            warnings.append("G5_MAGNITUDE_TIER_MISMATCH")

    budget = int(route.get("min_ui_char_budget", rules.get("default_min_ui_char_budget", 120)))
    has_field_route = any(
        rule.get("source_table") == source_table and rule.get("field_path") in {field_path, "*"}
        for rule in rules.get("rules", [])
    )
    if not has_field_route:
        warnings.append("G6_UI_BUDGET_ROUTE_UNMAPPED")
    if visible_len(translation) > budget:
        errors.append(f"G6_UI_BUDGET_EXCEEDED:{visible_len(translation)}>{budget}")

    for term in terms_present(source_key_text, glossary):
        target_terms = term.get("accepted_targets", term.get("target_en", []))
        if isinstance(target_terms, str):
            target_terms = [target_terms]
        found = any(
            re.search(
                rf"(?<![A-Za-z0-9]){re.escape(str(target).casefold())}"
                + (r"s?" if term.get("allow_plural") else "")
                + r"(?![A-Za-z0-9])",
                target_folded,
                re.I,
            )
            for target in target_terms
        )
        if term.get("locked") and not found:
            errors.append("G7_LOCKED_GLOSSARY_MISSING:" + str(term.get("source_jp", "")))
        elif not term.get("locked"):
            warnings.append("G7_ADVISORY_GLOSSARY_TERM")

    waived_errors: list[str] = []
    for error in list(errors):
        gate = error[:2]
        if gate in waiver_gates and gate in {"G5", "G6", "G7"}:
            warnings.append("WAIVED_" + error)
            errors.remove(error)
            waived_errors.append(error)
    return CandidateResult(
        entry_id=entry_id,
        ok=not errors,
        errors=errors,
        warnings=warnings,
        report={
            "entry_id": entry_id,
            "errors": errors,
            "warnings": warnings,
            "waived": waived_errors,
            "validator_policy_sha256": validator_policy_sha256(configs),
        },
    )


def validate_response(
    payload: str | bytes,
    expected_ids: set[str],
    contexts: dict[str, dict[str, Any]],
    configs: dict[str, dict[str, Any]],
) -> list[CandidateResult]:
    """Parse the full payload first, then apply Gates 2-7 per entry."""
    items = parse_json_payload(payload, expected_ids=expected_ids)
    results: list[CandidateResult] = []
    for item in items:
        context = contexts[item["entry_id"]]
        results.append(
            validate_candidate(
                entry_id=item["entry_id"],
                source_key_text=str(context["source_key_text"]),
                translation=item["translation"],
                source_table=str(context["source_table"]),
                field_path=str(context["field_path"]),
                routing_scope=str(context["routing_scope"]),
                configs=configs,
            )
        )
    return results
