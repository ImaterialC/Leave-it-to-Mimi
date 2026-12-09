"""Four-form XUAT runtime whitespace lookup normalization (RFC-0001 §4.2, ADR-0008)."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Horizontal whitespace characters (spaces, tabs, form-feed, vertical tab, ideographic space)
_HORIZONTAL_WS_RUN = re.compile(r"[ \t\f\v\u00a0\u3000]+")
# Whitespace directly surrounding newline boundaries (mirrors XUAT TrimPerNewline)
_NEWLINE_ADJACENT_WS = re.compile(r"[ \t\f\v\u00a0\u3000]*\n[ \t\f\v\u00a0\u3000]*")
_LEADING_WS = re.compile(r"^[ \t\f\v\u00a0\u3000\r\n]+")
_TRAILING_WS = re.compile(r"[ \t\f\v\u00a0\u3000\r\n]+$")


@dataclass(frozen=True)
class WhitespaceForms:
    """All 4 canonical lookup forms used by XUAT collision detection."""

    exact: str
    trimmed: str
    ws_collapsed: str
    trimmed_ws_collapsed: str


def _collapse_internal_ws(text: str) -> str:
    """Collapse internal horizontal whitespace runs and trim whitespace around newlines."""
    if not text:
        return ""
    lead_match = _LEADING_WS.match(text)
    lead = lead_match.group(0) if lead_match else ""
    rest = text[len(lead) :]
    if not rest:
        return lead
    trail_match = _TRAILING_WS.search(rest)
    trail = trail_match.group(0) if trail_match else ""
    core = rest[: len(rest) - len(trail)] if trail else rest

    core_nl = _NEWLINE_ADJACENT_WS.sub("\n", core)
    core_collapsed = _HORIZONTAL_WS_RUN.sub(" ", core_nl)
    return f"{lead}{core_collapsed}{trail}"


def compute_whitespace_forms(key_text: str) -> WhitespaceForms:
    """Compute the 4 canonical XUAT whitespace normalization forms for *key_text*."""
    exact = key_text
    trimmed = key_text.strip()
    ws_collapsed = _collapse_internal_ws(key_text)
    trimmed_ws_collapsed = _collapse_internal_ws(trimmed)
    return WhitespaceForms(
        exact=exact,
        trimmed=trimmed,
        ws_collapsed=ws_collapsed,
        trimmed_ws_collapsed=trimmed_ws_collapsed,
    )
