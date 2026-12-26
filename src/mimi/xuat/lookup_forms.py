"""4-form whitespace lookup matching XUnity.AutoTranslator (IgnoreWhitespaceInDialogue=True)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

# Exact .NET System.Char.IsWhiteSpace set (excludes ASCII 0x1C-0x1F which Python str.isspace includes)
_DOTNET_WHITESPACE = frozenset(
    {
        "\t", "\n", "\x0b", "\x0c", "\r", " ",
        "\x85", "\xa0", "\u1680",
        "\u2000", "\u2001", "\u2002", "\u2003", "\u2004", "\u2005",
        "\u2006", "\u2007", "\u2008", "\u2009", "\u200a",
        "\u2028", "\u2029", "\u202f", "\u205f", "\u3000",
    }
)


def _is_dotnet_ws(ch: str) -> bool:
    return ch in _DOTNET_WHITESPACE


def strip_dotnet_whitespace(text: str) -> str:
    start = 0
    end = len(text)
    while start < end and _is_dotnet_ws(text[start]):
        start += 1
    while end > start and _is_dotnet_ws(text[end - 1]):
        end -= 1
    return text[start:end]


_dotnet_strip = strip_dotnet_whitespace


def perform_internal_trimming(text: str) -> str:
    """Port of XUnity UntranslatedText.PerformInternalTrimming for IgnoreWhitespaceInDialogue=True.

    - Preserves non-newline horizontal whitespace runs within a line.
    - Collapses a single newline (\\n or \\r\\n) plus surrounding horizontal whitespace.
    - Preserves double-newline (\\n\\n or \\r\\n\\r\\n) paragraph breaks.
    """
    if "\n" not in text and "\r" not in text:
        return text
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = normalized.split("\n\n")
    collapsed_paragraphs: list[str] = []
    for para in paragraphs:
        lines = para.split("\n")
        if len(lines) == 1:
            collapsed_paragraphs.append(lines[0])
            continue
        cleaned: list[str] = []
        for idx, seg in enumerate(lines):
            if idx == 0:
                # Trim trailing horizontal whitespace before collapsed newline
                end = len(seg)
                while end > 0 and _is_dotnet_ws(seg[end - 1]):
                    end -= 1
                cleaned.append(seg[:end])
            elif idx == len(lines) - 1:
                start = 0
                while start < len(seg) and _is_dotnet_ws(seg[start]):
                    start += 1
                cleaned.append(seg[start:])
            else:
                cleaned.append(_dotnet_strip(seg))
        collapsed_paragraphs.append("".join(cleaned))
    return "\n\n".join(collapsed_paragraphs)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class FourForms:
    exact: str
    trimmed: str
    collapsed: str
    trimmed_collapsed: str
    exact_sha: str
    trimmed_sha: str
    collapsed_sha: str
    trimmed_collapsed_sha: str


def compute_four_forms(text: str) -> FourForms:
    exact = text
    trimmed = _dotnet_strip(exact)
    collapsed = perform_internal_trimming(exact)
    trimmed_collapsed = _dotnet_strip(collapsed)
    return FourForms(
        exact=exact,
        trimmed=trimmed,
        collapsed=collapsed,
        trimmed_collapsed=trimmed_collapsed,
        exact_sha=_sha(exact),
        trimmed_sha=_sha(trimmed),
        collapsed_sha=_sha(collapsed),
        trimmed_collapsed_sha=_sha(trimmed_collapsed),
    )


def effective_lhs(row, policy) -> str:
    from mimi.config import strip_lhs_newlines

    jp = row["decoded_jp"]
    return strip_lhs_newlines(jp) if policy.should_strip_lhs(row["source_table"], row["field_path"]) else jp


def effective_ksha(row, policy) -> str:
    lhs = effective_lhs(row, policy)
    if lhs == row["decoded_jp"] and row["key_collapsed_sha"]:
        return row["key_collapsed_sha"]
    return compute_four_forms(lhs).trimmed_collapsed_sha
