"""Four-form XUAT runtime whitespace lookup normalization (RFC-0001 §4.2, ADR-0008).

Exact Python port of upstream `bbepis/XUnity.AutoTranslator` `UntranslatedText.cs`
(`PerformInternalTrimming` and `.NET System.Char.IsWhiteSpace`):
- `exact`                -> `Original_Text`
- `trimmed`              -> `Original_Text_ExternallyTrimmed`
- `ws_collapsed`         -> `Original_Text_InternallyTrimmed`
- `trimmed_ws_collapsed` -> `Original_Text_FullyTrimmed`

Ordinary horizontal whitespace runs NOT surrounding a `\\n` newline boundary
(e.g., `"Space  Key"` vs `"Space Key"`) are preserved verbatim, matching upstream XUAT.
"""

from __future__ import annotations

from dataclasses import dataclass

# Exact .NET System.Char.IsWhiteSpace(char) set:
# ASCII/Latin-1 controls (0x09..0x0D, 0x85) + Unicode Zs, Zl, Zp categories.
# Deliberately excludes Python str.isspace() extras (0x1C..0x1F).
DOTNET_WHITESPACE: frozenset[str] = frozenset(
    "\t\n\v\f\r \x85\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


@dataclass(frozen=True)
class WhitespaceForms:
    """All 4 canonical lookup forms used by XUAT collision detection."""

    exact: str
    trimmed: str
    ws_collapsed: str
    trimmed_ws_collapsed: str


def is_dotnet_whitespace(ch: str) -> bool:
    """Return True iff *ch* matches `.NET char.IsWhiteSpace(char)`."""
    return ch in DOTNET_WHITESPACE


def _split_external_whitespace(text: str) -> tuple[str, str, str]:
    """Split *text* into `(leading_ws, trimmed_core, trailing_ws)` using .NET whitespace."""
    length = len(text)
    start = 0
    while start < length and text[start] in DOTNET_WHITESPACE:
        start += 1
    leading = text[:start]

    if start == length:
        return leading, "", ""

    end = length - 1
    while end >= start and text[end] in DOTNET_WHITESPACE:
        end -= 1
    trailing = text[end + 1 :]
    core = text[start : end + 1]
    return leading, core, trailing


def perform_internal_trimming(
    text: str,
    *,
    whitespace_between_words: bool = False,
) -> str:
    """Port of upstream `UntranslatedText.PerformInternalTrimming(text, whitespaceBetweenWords)`.

    Japanese (`FromLanguage="ja"`) has `whitespace_between_words=False` in upstream
    `LanguageHelper.RequiresWhitespaceUponLineMerging("ja")`.
    """
    out: list[str] = []
    modified = False
    length = len(text)
    whitespace_start = -1
    i = 0

    while i < length:
        c = text[i]
        if c == "\n":
            # Expand backward and forward across all adjacent .NET whitespace
            u = i - 1
            while u >= 0 and text[u] in DOTNET_WHITESPACE:
                u -= 1

            o = i + 1
            while o < length and text[o] in DOTNET_WHITESPACE:
                o += 1

            u += 1
            o -= 1
            span_diff = o - u
            last_char_added = "\x00"

            if span_diff > 0:
                added_characters = 0
                current_ws = text[u]
                added_current_ws = False
                k = u + 1

                while k <= o:
                    ch = text[k]
                    if ch == current_ws:
                        # Keep repeating identical whitespace runs (e.g. \n\n, double spaces)
                        if not added_current_ws:
                            added_characters += 1
                            out.append(current_ws)
                            added_current_ws = True
                        added_characters += 1
                        out.append(ch)
                        last_char_added = ch
                    elif current_ws == "\r" and ch == "\n":
                        # Keep repeating \r\n\r\n paragraph breaks; drop single \r\n
                        if k + 2 <= o and text[k + 1] == "\r" and text[k + 2] == "\n":
                            if not added_current_ws:
                                added_characters += 1
                                out.append("\r")
                                out.append("\n")
                                added_current_ws = True
                            added_characters += 1
                            out.append("\r")
                            out.append("\n")
                            last_char_added = "\n"
                            k += 1
                    else:
                        added_current_ws = False
                        current_ws = ch
                    k += 1

                if added_characters - 1 != span_diff:
                    modified = True
            else:
                modified = True

            if whitespace_between_words and last_char_added not in DOTNET_WHITESPACE:
                if out and out[-1] != " ":
                    modified = True
                    out.append(" ")

            i = o + 1
            whitespace_start = -1
        elif c not in DOTNET_WHITESPACE:
            if whitespace_start != -1:
                out.append(text[whitespace_start:i])
                whitespace_start = -1
            out.append(c)
            i += 1
        else:
            if whitespace_start == -1:
                whitespace_start = i
            i += 1

    if whitespace_start != -1:
        out.append(text[whitespace_start:length])

    if modified:
        return "".join(out)
    return text


def compute_whitespace_forms(
    key_text: str,
    *,
    whitespace_between_words: bool = False,
) -> WhitespaceForms:
    """Compute the 4 canonical XUAT whitespace normalization forms for *key_text*."""
    exact = key_text
    leading, trimmed, trailing = _split_external_whitespace(key_text)
    trimmed_ws_collapsed = perform_internal_trimming(
        trimmed,
        whitespace_between_words=whitespace_between_words,
    )
    if trimmed_ws_collapsed == trimmed:
        ws_collapsed = exact
    else:
        ws_collapsed = f"{leading}{trimmed_ws_collapsed}{trailing}"
    return WhitespaceForms(
        exact=exact,
        trimmed=trimmed,
        ws_collapsed=ws_collapsed,
        trimmed_ws_collapsed=trimmed_ws_collapsed,
    )
