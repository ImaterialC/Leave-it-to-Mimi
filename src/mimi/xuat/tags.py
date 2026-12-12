"""Strict placeholder multiset, NGUI/Unity tag balance, and visible length (RFC-0001 §4.1)."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from mimi.extract.db_text import extract_placeholder_signature, extract_placeholder_tokens

# Unity rich-text open/close tags
_UNITY_TAG = re.compile(
    r"<(?P<close>/)?(?P<name>color|size|b|i|material|quad|ruby|rt|rb|sprite|br|link|align|alpha|indent|"
    r"line-height|margin|mark|mspace|noparse|page|pos|rotate|s|u|sub|sup|voffset|width|cspace)"
    r"(?P<attrs>(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*[ \t]*=[ \t]*"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s<>/]+))*(?:=(?:\"[^\"]*\"|'[^']*'|[^<>/]*?))?)"
    r"[ \t]*(?P<slash>/)?>",
    re.IGNORECASE,
)

# Self-closing / void Unity tags that do not require a matching closing tag
_VOID_UNITY_TAGS = frozenset({"quad", "sprite", "br", "page"})
_UNITY_CANDIDATE = re.compile(
    r"<(?P<close>/)?(?P<name>color|size|b|i|material|quad|ruby|rt|rb|sprite|br|link|align|alpha|indent|"
    r"line-height|margin|mark|mspace|noparse|page|pos|rotate|s|u|sub|sup|voffset|width|cspace)\b"
    r"(?P<rest>[^<>]*)>",
    re.IGNORECASE,
)
_ATTRS = re.compile(
    r"(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*[ \t]*=[ \t]*(?:\"[^\"]*\"|'[^']*'|[^\s<>/]+))*"
    r"(?:=(?:\"[^\"]*\"|'[^']*'|[^<>/]*?))?[ \t]*"
)

# Strict NGUI formatting tokens (never matches literal game tags like [EX] or [SP])
_NGUI_TAG = re.compile(
    r"\[(?:/?(?:b|i|u|s|sub|sup|c|url)(?:=[^\[\]]*)?|-|[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?)\]",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TagValidationResult:
    """Structured result for placeholder and UI tag parity validation."""

    ok: bool
    errors: tuple[str, ...]


def extract_placeholder_multiset(text: str) -> Counter[str]:
    """Return exact Counter of placeholder tokens in *text*."""
    return Counter(extract_placeholder_tokens(text))


def check_unity_tag_balance(text: str) -> list[str]:
    """Verify paired Unity rich-text tags are properly nested and closed."""
    errors: list[str] = []
    stack: list[str] = []
    for candidate in _UNITY_CANDIDATE.finditer(text):
        tag_name = candidate.group("name").lower()
        rest = candidate.group("rest")
        is_close = bool(candidate.group("close"))
        valid_void = tag_name == "br" and not is_close and re.fullmatch(r"\s*/?\s*", rest)
        if valid_void:
            continue
        if not is_close and tag_name in {"i", "s"} and not _ATTRS.fullmatch(
            rest.rstrip().removesuffix("/")
        ):
            # Angle-bracketed prose such as <i think> is not Unity markup.
            continue
        if is_close and rest.strip():
            errors.append(f"INVALID_UNITY_CLOSING_TAG:</{tag_name}>")
        elif is_close and tag_name in _VOID_UNITY_TAGS:
            errors.append(f"INVALID_UNITY_VOID_CLOSING_TAG:</{tag_name}>")
        elif tag_name == "br":
            errors.append("INVALID_UNITY_BR_TAG")
        elif not is_close and rest.rstrip().endswith("/") and tag_name not in _VOID_UNITY_TAGS:
            errors.append(f"INVALID_UNITY_SELF_CLOSING_TAG:<{tag_name}/>")
        elif not is_close and not _ATTRS.fullmatch(rest.rstrip().removesuffix("/")):
            errors.append(f"INVALID_UNITY_ATTRIBUTES:<{tag_name}>")
    for match in _UNITY_TAG.finditer(text):
        is_close = bool(match.group("close"))
        tag_name = match.group("name").lower()
        attrs = match.group("attrs")
        if tag_name == "br" and (is_close or attrs):
            continue
        if tag_name in _VOID_UNITY_TAGS:
            if is_close:
                errors.append(f"INVALID_UNITY_VOID_CLOSING_TAG:</{tag_name}>")
            continue
        if is_close and (attrs or match.group("slash")):
            errors.append(f"INVALID_UNITY_CLOSING_TAG:</{tag_name}>")
            continue
        if not is_close and match.group("slash"):
            errors.append(f"INVALID_UNITY_SELF_CLOSING_TAG:<{tag_name}/>")
            continue
        if not is_close:
            stack.append(tag_name)
        elif not stack or stack[-1] != tag_name:
            errors.append(f"UNBALANCED_UNITY_TAG:</{tag_name}>")
        else:
            stack.pop()
    for unclosed in reversed(stack):
        errors.append(f"UNCLOSED_UNITY_TAG:<{unclosed}>")
    return errors


def extract_ngui_tag_multiset(text: str) -> Counter[str]:
    """Return normalized multiset of NGUI formatting tokens (ignoring literal [EX]/[SP])."""
    return Counter(tok.lower() for tok in _NGUI_TAG.findall(text))


def visible_len(text: str) -> int:
    """Compute visible UI character count after stripping invisible Unity/NGUI markup."""
    without_unity = _UNITY_TAG.sub("", text)
    without_ngui = _NGUI_TAG.sub("", without_unity)
    return len(without_ngui)


def validate_tags_and_placeholders(source_key_text: str, target_text: str) -> TagValidationResult:
    """Verify exact placeholder multiset, balanced Unity tags, and NGUI formatting parity."""
    errors: list[str] = []

    src_ph = extract_placeholder_multiset(source_key_text)
    tgt_ph = extract_placeholder_multiset(target_text)
    if src_ph != tgt_ph:
        errors.append(
            f"PLACEHOLDER_MISMATCH:src={extract_placeholder_signature(source_key_text)}"
            f",tgt={extract_placeholder_signature(target_text)}"
        )

    errors.extend(check_unity_tag_balance(target_text))

    src_unity_names = Counter(
        (bool(m.group("close")), m.group("name").lower())
        for m in _UNITY_TAG.finditer(source_key_text)
        if not (m.group("name").lower() == "br" and (m.group("close") or m.group("attrs")))
    )
    tgt_unity_names = Counter(
        (bool(m.group("close")), m.group("name").lower())
        for m in _UNITY_TAG.finditer(target_text)
        if not (m.group("name").lower() == "br" and (m.group("close") or m.group("attrs")))
    )
    if src_unity_names != tgt_unity_names:
        errors.append("UNITY_TAG_SET_MISMATCH")

    src_ngui = extract_ngui_tag_multiset(source_key_text)
    tgt_ngui = extract_ngui_tag_multiset(target_text)
    if src_ngui != tgt_ngui:
        errors.append("NGUI_TAG_MISMATCH")

    return TagValidationResult(ok=not errors, errors=tuple(errors))
