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
from mimi.extract.db_text import _PLACEHOLDER_PATTERN, extract_placeholder_tokens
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
_JP_MAGNITUDE = re.compile(
    r"(?<![A-Za-z0-9])(?P<body>\d+(?:\.\d+)?(?:[\u5104\u4e07\u5343]\d*)+)"
    r"(?P<unit>\u79d2\u9593|\u79d2|\u30bf\u30fc\u30f3|\u56de|\u500d|%|\uff05)?"
)
_UNITY = re.compile(
    "<(?P<close>/)?(?P<name>color|size|b|i|material|quad|ruby|rt|"
    "rb|sprite|br|link|align|alpha|indent|line-height|margin|mark"
    "|mspace|noparse|page|pos|rotate|s|u|sub|sup|voffset|width|cspace)"
    "(?P<attrs>(?:[ \\t]+[A-Za-z_:][A-Za-z0-9_.:-]*[ \\t]*=[ \\t]*(?"
    ":\\\"[^\\\"]*\\\"|'[^']*'|[^\\s<>/]+))*(?:=(?:\\\"[^\\\"]*\\\"|'[^']*'|[^<>/]*?))?)"
    r"[ \t]*(?P<slash>/)?>",
    re.I,
)
_NGUI_MARKUP = re.compile(
    r"\[(?:/?(?:b|i|u|s|sub|sup|c|url)(?:=[^\[\]]*)?|-|[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?)\]",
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
    if text.lstrip().startswith("```"):
        fenced = _FENCE.fullmatch(text)
        if fenced is None:
            raise WorkflowValidationError(
                "Only one complete outer json fence is accepted.",
                error_code="GATE_1_FAILED",
                detail={"gate_errors": ["INVALID_JSON_FENCE"]},
            )
        text = fenced.group(1)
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
        if name == "br" and not match.group("close") and not attrs:
            tokens[("", "br", "")] += 1
            continue
        if name == "br" and (match.group("close") or attrs or match.group("slash")):
            continue
        # Canonicalize attribute whitespace but preserve attribute/value spelling.
        attrs = re.sub(r"\s*=\s*", "=", attrs)
        attrs = re.sub(r"\s+", " ", attrs)
        tokens[(match.group("close") or "", name, attrs)] += 1
    return tokens


def _check_braces(text: str) -> bool:
    valid = Counter(extract_placeholder_tokens(text))
    masked_parts: list[str] = []
    cursor = 0
    for match in _PLACEHOLDER.finditer(text):
        token = match.group(0)
        if valid[token]:
            masked_parts.append(text[cursor : match.start()])
            cursor = match.end()
            valid[token] -= 1
    masked_parts.append(text[cursor:])
    masked = "".join(masked_parts)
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
    clean_text = _NGUI_MARKUP.sub(" ", _COLOR_MARKUP.sub(" ", _UNITY.sub(" ", text)))
    source = _normalize_digits(clean_text)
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
    tokens: Counter[tuple[Decimal | None, str]] = Counter()
    consumed: list[tuple[int, int]] = []

    def alias_after(value: str) -> tuple[str, str, int] | None:
        leading = len(value) - len(value.lstrip())
        tail = value[leading:]
        for alias, kind in aliases:
            candidate = tail[: len(alias)]
            if candidate.casefold() != alias.casefold():
                continue
            if alias.isascii() and alias[-1:].isalnum():
                following = tail[len(alias) : len(alias) + 1]
                if following and following[0].isascii() and following[0].isalnum():
                    continue
            return alias, kind, leading + len(alias)
        return None

    # Real placeholder occurrences must be walked by span; repeated identical tokens can
    # bind to different adjacent units and must not share the first occurrence's tail.
    for placeholder in _PLACEHOLDER_PATTERN.finditer(source):
        tail = source[placeholder.end() :]
        if tail.lstrip().startswith(("%", "\uff05")):
            tokens[(None, "percent")] += 1
            percent_len = len(tail) - len(tail.lstrip()) + 1
            consumed.append((placeholder.start(), placeholder.end() + percent_len))
            continue
        match = alias_after(tail)
        if match:
            alias, kind, unit_length = match
            if alias.casefold() == "times":
                kind = "multiplier_or_count"
            tokens[(None, kind)] += 1
            consumed.append((placeholder.start(), placeholder.end() + unit_length))
        else:
            consumed.append(placeholder.span())

    compound_spans: list[tuple[int, int]] = []
    for compound in _JP_MAGNITUDE.finditer(source):
        body = compound.group("body")
        value = Decimal(0)
        scales = {
            "\u5104": Decimal(100000000),
            "\u4e07": Decimal(10000),
            "\u5343": Decimal(1000),
        }
        for segment in re.finditer(r"(\d+(?:\.\d+)?)([\u5104\u4e07\u5343]?)", body):
            part = Decimal(segment.group(1))
            scale = scales.get(segment.group(2), Decimal(1))
            value += part * scale
        unit_text = compound.group("unit") or ""
        unit = next(
            (kind for alias, kind in aliases if alias == unit_text and unit_text),
            "percent" if unit_text in {"%", "\uff05"} else "dimensionless",
        )
        tokens[(value, unit)] += 1
        compound_spans.append(compound.span())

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
        if any(begin <= match.start() < end for begin, end in consumed + compound_spans):
            continue
        raw_num = match.group(1).replace(",", "")
        end = match.end()
        tail = source[end:]
        ordinal_suffix = re.match(r"(st|nd|rd|th)\b", tail, re.I)
        if ordinal_suffix:
            try:
                tokens[(Decimal(raw_num), "ordinal")] += 1
            except InvalidOperation:
                pass
            consumed.append((match.start(), end + ordinal_suffix.end()))
            continue
        alias_match = alias_after(tail)
        unit, unit_kind, unit_length = alias_match if alias_match else ("", "", 0)
        immediate_letters = re.match(r"[A-Za-z]+", tail)
        if immediate_letters and not unit:
            consumed.append(match.span())
            continue
        kind = unit_kind if unit else "dimensionless"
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
        consumed.append((match.start(), end + unit_length))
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
        (
            "(?<![A-Za-z0-9])(?:first|second|third|fourth|fifth|sixth|sev"
            "enth|eighth|ninth|tenth)(?![A-Za-z0-9])"
        ),
        source,
        re.I,
    ):
        if any(start <= word.start() < stop for start, stop in consumed):
            continue
        if re.search(r"\b(?:per|every)\s+$", source[: word.start()], re.I):
            continue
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
    return tokens


def _compare_counters(source: Counter, target: Counter) -> bool:
    source = Counter(source)
    target = Counter(target)
    values = {
        value
        for value, kind in source.keys() | target.keys()
        if kind in {"multiplier", "count", "multiplier_or_count"}
    }
    for value in values:
        s_count, s_mult, s_any = (
            source[(value, kind)]
            for kind in ("count", "multiplier", "multiplier_or_count")
        )
        t_count, t_mult, t_any = (
            target[(value, kind)]
            for kind in ("count", "multiplier", "multiplier_or_count")
        )
        if s_count + s_mult + s_any != t_count + t_mult + t_any:
            return False
        if s_count > t_count + t_any or s_mult > t_mult + t_any:
            return False
        if t_count > s_count + s_any or t_mult > s_mult + s_any:
            return False
        for kind in ("count", "multiplier", "multiplier_or_count"):
            source.pop((value, kind), None)
            target.pop((value, kind), None)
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
    allowed_spans = [
        (match.start(), match.end())
        for token in allowed_tokens
        if token
        for match in re.finditer(re.escape(token), text)
    ]
    failures: list[str] = []
    for index, char in enumerate(text):
        cp = ord(char)
        blocked = any(start <= cp <= end for start, end in _BLOCKED_RANGES)
        is_punctuation_symbol = unicodedata.category(char)[0] in {"P", "S"}
        token_exempt = any(begin <= index < end for begin, end in allowed_spans)
        exempt = (cp in allowed_points and is_punctuation_symbol) or (
            token_exempt and is_punctuation_symbol
        )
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
        re.fullmatch(r"<br\s*/?>", match.group(0), re.I) is None
        for match in re.finditer(r"</?br(?:[ \t]+[^<>]*|=[^<>]*)?[ \t]*/?>", translation, re.I)
    ):
        errors.append("G2_BR_ATTRIBUTES_FORBIDDEN")
    if _UNITY.sub("", translation) != translation:
        # Dedicated validation rejects malformed closes and self-closing paired tags.
        for match in _UNITY.finditer(translation):
            name = match.group("name").lower()
            if (match.group("close") and (match.group("attrs") or match.group("slash"))) or (
                not match.group("close")
                and match.group("slash")
                and name not in {"quad", "sprite", "br", "page"}
            ):
                errors.append("G2_INVALID_UNITY_TAG_FORM")
                break
    if _tag_attribute_signature(source_key_text) != _tag_attribute_signature(translation):
        errors.append("G2_UNITY_ATTRIBUTE_MISMATCH")
    if _check_braces(translation):
        errors.append("G2_STRAY_BRACE")

    if not translation.strip():
        errors.append("G3_EMPTY_TRANSLATION")
    for char in translation:
        cp = ord(char)
        cat = unicodedata.category(char)
        if (
            0xD800 <= cp <= 0xDFFF
            or cat in {"Cc", "Cf"}
            and char not in "\n\t"
            or cp in (0x2028, 0x2029)
        ):
            errors.append(f"G3_UNSAFE_TEXT:translation:U+{cp:04X}")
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
        source_nonordinal = Counter(
            {key: count for key, count in source_nums.items() if key[1] != "ordinal"}
        )
        target_nonordinal = Counter(
            {key: count for key, count in target_nums.items() if key[1] != "ordinal"}
        )
        ordinal_only_mismatch = _compare_counters(source_nonordinal, target_nonordinal)
        if numeric_policy == "FAIL" and not (single_target_omission or ordinal_only_mismatch):
            errors.append(code)
        else:
            warnings.append(code)

    magnitude_policy = str(route.get("magnitude_policy", "WARN")).upper()
    source_tiers: Counter[str] = Counter()
    magnitude_candidates: list[tuple[int, int, int, str]] = []
    tier_exclusions: list[tuple[int, int]] = []
    tier_allowances: list[tuple[int, int]] = []
    for tier_index, tier in enumerate(glossary.get("magnitude_tiers", [])):
        for compound in tier.get("excluded_jp_compounds", []):
            if not str(compound):
                continue
            for match in re.finditer(re.escape(str(compound)), source_key_text):
                tier_exclusions.append((match.start(), match.end()))
        phrases = tier.get("source_jp", [])
        if isinstance(phrases, str):
            phrases = [phrases]
        phrases = [*phrases, *tier.get("allowed_jp_compounds", [])]
        for phrase in phrases:
            phrase = str(phrase)
            if not phrase:
                continue
            for match in re.finditer(re.escape(phrase), source_key_text):
                magnitude_candidates.append(
                    (match.start(), match.end(), tier_index, str(tier.get("tier", "")))
                )
                if phrase in tier.get("allowed_jp_compounds", []):
                    tier_allowances.append((match.start(), match.end()))
    used_magnitude_spans: list[tuple[int, int]] = []
    for start, end, _tier_index, tier_name in sorted(
        magnitude_candidates, key=lambda item: (-(item[1] - item[0]), item[0], item[2])
    ):
        if any(
            start < span_end and end > span_start
            for span_start, span_end in tier_exclusions
        ):
            continue
        if any(start < old_end and end > old_start for old_start, old_end in used_magnitude_spans):
            continue
        source_tiers[tier_name] += 1
        used_magnitude_spans.append((start, end))
    markers = glossary.get("magnitude_markers", [])
    covered_spans = used_magnitude_spans + tier_exclusions + tier_allowances
    has_uncovered_marker = any(
        not any(
            match.start() < span_end and match.end() > span_start
            for span_start, span_end in covered_spans
        )
        for marker in markers
        for match in re.finditer(re.escape(str(marker)), source_key_text)
    )
    if has_uncovered_marker:
        warnings.append("G5_UNKNOWN_MAGNITUDE_COMPOUND")
    target_folded = re.sub(
        r"\s+",
        " ",
        _NGUI_MARKUP.sub(" ", _PLACEHOLDER.sub(" ", _UNITY.sub(" ", translation))),
    ).casefold()
    target_tiers: Counter[str] = Counter()
    target_candidates: list[tuple[int, int, int, str]] = []
    for tier_index, tier in enumerate(glossary.get("magnitude_tiers", [])):
        for target in tier.get("target_en", []):
            pattern = rf"(?<![A-Za-z0-9]){re.escape(str(target))}(?![A-Za-z0-9])"
            target_candidates.extend(
                (match.start(), match.end(), tier_index, str(tier.get("tier", "")))
                for match in re.finditer(pattern, target_folded, re.I)
            )
    used_target_spans: list[tuple[int, int]] = []
    for start, end, _tier_index, tier_name in sorted(
        target_candidates, key=lambda item: (-(item[1] - item[0]), item[0], item[2])
    ):
        if any(start < old_end and end > old_start for old_start, old_end in used_target_spans):
            continue
        target_tiers[tier_name] += 1
        used_target_spans.append((start, end))
    if source_tiers != target_tiers:
        if magnitude_policy == "FAIL":
            errors.append("G5_MAGNITUDE_TIER_MISMATCH")
        else:
            warnings.append("G5_MAGNITUDE_TIER_MISMATCH")

    budget = int(route.get("min_ui_char_budget", rules.get("default_min_ui_char_budget", 120)))
    has_field_route = source_table in rules.get("tables", {}) or any(
        rule.get("source_table") == source_table and rule.get("field_path") in {field_path, "*"}
        for rule in rules.get("rules", [])
    )
    if not has_field_route:
        warnings.append("G6_UI_BUDGET_ROUTE_UNMAPPED")
    if visible_len(translation) > budget:
        errors.append(f"G6_UI_BUDGET_EXCEEDED:{visible_len(translation)}>{budget}")

    for term in terms_present(source_key_text, glossary):
        target_terms = [term.get("target_en", []), term.get("accepted_targets", [])]
        target_terms = [
            target
            for value in target_terms
            for target in (value if isinstance(value, list) else [value])
        ]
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
