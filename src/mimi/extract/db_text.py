"""Master DB text normalization, source hashing, and placeholder/tag signatures (RFC-0001 §3.2)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

_PLACEHOLDER_PATTERN = re.compile(
    r"\{[0-9A-Za-z_]+(?::[^}]*)?\}|%(?:\d+\$)?[-+0 #]*(?:\d+)?(?:\.\d+)?[sdifuxX%]"
)

_TAG_PATTERN = re.compile(
    r"</?(?:color|size|b|i|material|quad|ruby|rt|rb|sprite|link|align|alpha|indent|"
    r"line-height|margin|mark|mspace|noparse|page|pos|rotate|s|u|sub|sup|voffset|"
    r"width|cspace)(?:=[^<>]*)?>|\[(?:-|[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?)\]",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class NormalizedText:
    """Immutable separation of raw SQLite representation and decoded runtime key."""

    raw_text: str
    key_text: str
    source_sha256: str
    placeholder_sig: str
    tag_sig: str


def decode_db_text(raw_text: str) -> str:
    """Decode Master DB text representation into runtime `key_text`.

    Priconne Unity Master DB rows may encode line breaks as literal two-character
    `\\n`, CRLF (`\\r\\n`), CR (`\\r`), or LF (`\\n`). All decode to runtime LF (`\\n`).
    """
    unified = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    return unified.replace("\\n", "\n")


def extract_placeholder_signature(key_text: str) -> str:
    """Return a canonical JSON signature of format placeholders in *key_text*."""
    tokens = _PLACEHOLDER_PATTERN.findall(key_text)
    return json.dumps(tokens, separators=(",", ":"), ensure_ascii=True)


def extract_tag_signature(key_text: str) -> str:
    """Return a canonical JSON signature of rich-text/UI tags in *key_text*."""
    tokens = _TAG_PATTERN.findall(key_text)
    return json.dumps(tokens, separators=(",", ":"), ensure_ascii=True)


def normalize_db_text(raw_text: str) -> NormalizedText:
    """Produce `NormalizedText` with `source_sha256 = SHA-256(key_text UTF-8)`."""
    key_text = decode_db_text(raw_text)
    source_sha256 = hashlib.sha256(key_text.encode("utf-8")).hexdigest()
    return NormalizedText(
        raw_text=raw_text,
        key_text=key_text,
        source_sha256=source_sha256,
        placeholder_sig=extract_placeholder_signature(key_text),
        tag_sig=extract_tag_signature(key_text),
    )


def is_extractable_text(value: object) -> bool:
    """Return True if *value* is a non-empty string suitable for extraction."""
    return isinstance(value, str) and bool(value.strip())
