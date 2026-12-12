"""Master DB text normalization, source hashing, and placeholder/tag signatures (RFC-0001 §3.2)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

# Match double-brace placeholders (`{{A}}`) before single-brace placeholders (`{0}`, `{A}`),
# literal escaped printf percent (`%%`), and real printf specifiers. Space flags are supported
# while requiring a conversion boundary to avoid reading English prose such as "Crit % down".
_PLACEHOLDER_PATTERN = re.compile(
    r"\{\{[0-9A-Za-z_]+(?::[^}]*)?\}\}"
    r"|(?<!\{)\{[0-9A-Za-z_]+(?::[^}]*)?\}(?!\})"
    r"|%%"
    r"|(?<![0-9])%(?:\d+\$)?[-+0#]*(?:\d+)?(?:\.\d+)?[sdifuxX](?![A-RT-Za-rt-z])"
    r"|(?<![0-9])%(?:\d+\$)?[-+0# ]*(?:\d+)?(?:\.\d+)?[sdifuxX](?![A-Za-z])",
    re.ASCII,
)

# Match Unity TMP/rich-text `<...>` tags and NGUI `[b]`, `[/b]`, `[i]`, `[/i]`, `[u]`, `[/u]`,
# `[s]`, `[/s]`, `[sub]`, `[/sub]`, `[sup]`, `[/sup]`, `[c]`, `[/c]`, `[url=...]`, `[/url]`,
# `[-]`, and `[RRGGBB]`/`[RRGGBBAA]` color markers.
_TAG_PATTERN = re.compile(
    r"</?(?:color|size|b|i|material|quad|ruby|rt|rb|sprite|br|link|align|alpha|indent|"
    r"line-height|margin|mark|mspace|noparse|page|pos|rotate|s|u|sub|sup|voffset|width|cspace)"
    r"(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*[ \t]*=[ \t]*(?:\"[^\"]*\"|'[^']*'|[^\s<>/]+))*"
    r"(?:=(?:\"[^\"]*\"|'[^']*'|[^<>/]*?))?[ \t]*/?>"
    r"|\[(?:/?(?:b|i|u|s|sub|sup|c|url)(?:=[^\[\]]*)?|-|[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?)\]",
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


def decode_db_text(raw_text: str, *, unescape_db_newlines: bool = True) -> str:
    """Decode Master DB text representation into runtime `key_text` (ADR-0003).

    Always normalizes CRLF (`\\r\\n`) and CR (`\\r`) line endings to LF (`\\n`).
    Literal two-character `\\n` sequences are decoded to LF strictly according to
    the per-field `unescape_db_newlines` adapter policy.
    """
    unified = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if unescape_db_newlines:
        return unified.replace("\\n", "\n")
    return unified


def extract_placeholder_tokens(key_text: str) -> list[str]:
    """Return ordered list of format placeholder tokens in *key_text*."""
    return _PLACEHOLDER_PATTERN.findall(key_text)


def extract_placeholder_signature(key_text: str) -> str:
    """Return a canonical JSON signature of format placeholders in *key_text*."""
    tokens = extract_placeholder_tokens(key_text)
    return json.dumps(tokens, separators=(",", ":"), ensure_ascii=True)


def extract_tag_signature(key_text: str) -> str:
    """Return a canonical JSON signature of rich-text/UI tags in *key_text*."""
    tokens = _TAG_PATTERN.findall(key_text)
    return json.dumps(tokens, separators=(",", ":"), ensure_ascii=True)


def normalize_db_text(raw_text: str, *, unescape_db_newlines: bool = True) -> NormalizedText:
    """Produce `NormalizedText` with `source_sha256 = SHA-256(key_text UTF-8)`."""
    key_text = decode_db_text(raw_text, unescape_db_newlines=unescape_db_newlines)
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
