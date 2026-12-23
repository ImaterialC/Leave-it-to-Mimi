"""Text normalization, placeholder/tag extraction, and filename helpers."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

# Hiragana, Katakana, CJK Unified Ideographs, CJK Compatibility, Half-width Katakana
JAPANESE_CHAR_RE = re.compile(
    r"[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9d]"
)

# Strictly ASCII printf/format placeholders without matching English percentages like "100%damage" or "100%s".
PLACEHOLDER_RE = re.compile(
    r"\{(?:\d+|playername)\}|%%|(?<![0-9%])%(?:[+-0#]?\d*(?:\.\d+)?)?[sdifuxX]",
    re.ASCII,
)

# Full-width characters/symbols that represent valid display tokens even without kana/kanji
# (e.g. '？？？', 'ＳＰ', 'ＥＸ', 'CONQUEST！').
FULLWIDTH_DISPLAY_RE = re.compile(r"[\uff01-\uff5e]")

_DUMMY_ASCII_VALUES = frozenset({"sample", "test", "ohoho", "none", "null", "dummy", "todo"})
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")
_PURE_NUMERIC_OR_PUNCT_RE = re.compile(r"^[0-9\s.,:;/+\-?？!%()\[\]_~]+$")
_BLOOD_TYPE_ASCII_RE = re.compile(r"^(?:A|B|O|AB)$")

# Unity rich-text tags (with '=' or '%3D') and NGUI bracket tags ([FF0000], [-], [b], [/b], etc.)
UNITY_TAG_RE = re.compile(
    r"</?(?:color|b|i|size|material|quad)(?:(?:=|%3D)[^<>]+)?>",
    re.IGNORECASE,
)
NGUI_TAG_RE = re.compile(
    r"\[(?:[0-9a-fA-F]{6}(?:,[0-9a-fA-F]{6})?|[0-9a-fA-F]{8}(?:,[0-9a-fA-F]{8})?|-|/?(?:b|i|u|s|sub|sup|c))\]"
)

# Parenthetical variant suffix in JP unit names: e.g. "Name(Variant)" or fullwidth "Name（Variant）"
_VARIANT_RE = re.compile(r"^(?P<base>.+?)[(\uff08](?P<variant>[^)\uff09]+)[)\uff09]\s*$")
_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def compute_entry_id(source_table: str, record_key: str, field_path: str) -> str:
    payload = f"{source_table}|{record_key}|{field_path}".encode()
    return hashlib.sha256(payload).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def format_record_key(pk_columns: list[str], values: list[Any]) -> str:
    """Format single, composite, or string PKs deterministically in canonical column order."""
    if not pk_columns:
        raise ValueError("pk_columns must be non-empty")
    parts: list[str] = []
    for col, val in zip(pk_columns, values, strict=True):
        if val is None or isinstance(val, bool):
            raise ValueError(f"Invalid PK value {val!r} for column {col!r}")
        if isinstance(val, (bytes, bytearray)):
            raise ValueError(f"Binary PK value is not supported for column {col!r}")
        text = str(val)
        if not text or "\r" in text or "\n" in text:
            raise ValueError(
                f"Invalid PK value {val!r} for column {col!r}: empty or contains CR/LF"
            )
        parts.append(f"{col}={text}")
    return ", ".join(parts)


def decode_db_text(raw: str, *, decode_literal_newline: bool) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    if decode_literal_newline:
        text = text.replace("\\n", "\n")
    return text


def is_extractable_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_translatable_field_value(
    text: str,
    *,
    policy: str = "require_jp_or_fullwidth",
    table: str = "",
    field: str = "",
) -> tuple[bool, str]:
    """Field-aware non-JP filter returning (keep, quarantine_reason).

    Preserves Japanese strings and valid full-width/special display tokens ('？？？', 'ＳＰ', 'ＥＸ',
    'CONQUEST！'), while quarantining pure ASCII numbers/punctuation, hex colors, and dummy values.
    """
    stripped = text.strip()
    if not stripped:
        return False, "empty"
    if _HEX_COLOR_RE.match(stripped):
        return False, "hex_color_metadata"
    if stripped.casefold() in _DUMMY_ASCII_VALUES:
        return False, "dummy_placeholder_string"
    if contains_japanese(stripped):
        return True, ""
    # Preserve valid full-width display tokens (e.g. ？？？, ＳＰ, ＥＸ, 1st Round Clear！)
    if FULLWIDTH_DISPLAY_RE.search(stripped):
        return True, ""
    if table == "unit_profile" and field == "blood_type" and _BLOOD_TYPE_ASCII_RE.match(stripped):
        return False, "ascii_blood_type"
    if _PURE_NUMERIC_OR_PUNCT_RE.match(stripped):
        return False, "pure_numeric_or_punct"
    if policy == "allow_ascii":
        return True, ""
    return False, "non_jp_ascii"


def contains_japanese(text: str) -> bool:
    return bool(JAPANESE_CHAR_RE.search(text))


def extract_placeholders(text: str) -> list[str]:
    found: list[str] = []
    for m in PLACEHOLDER_RE.finditer(text):
        tok = m.group(0)
        if tok == "%%":
            continue
        found.append(tok)
    return found


def extract_rich_tags(text: str) -> list[str]:
    tags: list[str] = []
    for m in UNITY_TAG_RE.finditer(text):
        tags.append(m.group(0).replace("%3D", "="))
    for m in NGUI_TAG_RE.finditer(text):
        tags.append(m.group(0))
    return tags


def split_unit_variant_jp(unit_name_jp: str) -> tuple[str, str]:
    """Split 'Base（Variant）' into (base, variant), or (unit_name_jp, '')."""
    s = unit_name_jp.strip()
    m = _VARIANT_RE.match(s)
    if not m:
        return s, ""
    return m.group("base").strip(), m.group("variant").strip()


def ascii_fold(text: str) -> str:
    """Fold Latin diacritics to ASCII for safe filenames (e.g. Café -> Cafe)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return decomposed.encode("ascii", "ignore").decode("ascii")


def normalize_variant_jp(variant_jp: str) -> str:
    """Normalize full-width ampersands and whitespace for duo/costume variant lookups."""
    s = variant_jp.strip().replace("\uff06", "&")
    return re.sub(r"\s*&\s*", "&", re.sub(r"\s+", " ", s))


def compile_term_pattern(term: str) -> re.Pattern[str]:
    """Compile an apostrophe- and possessive-safe boundary regex for a forbidden EN term.

    Left boundary excludes ASCII letters/digits and apostrophes; right boundary excludes
    ASCII letters/digits only so possessive forms (e.g. Karyl's, Vikara's) are caught
    while terms containing apostrophes (e.g. Dragon's Nest) or hyphens remain safe.
    """
    return re.compile(
        rf"(?<![A-Za-z0-9'\u2019]){re.escape(term)}(?![A-Za-z0-9])",
        re.IGNORECASE,
    )


def sanitize_filename(name: str, fallback: str) -> str:
    """Return a clean Windows-safe file stem without extension."""
    cleaned = _INVALID_FILENAME_RE.sub("_", name).strip().rstrip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return fallback
    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if cleaned.upper() in reserved:
        cleaned = f"{cleaned}_unit"
    return cleaned
