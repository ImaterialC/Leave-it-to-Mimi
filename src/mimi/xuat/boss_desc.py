"""Pure, strictly idempotent host-side Boss Description formatter (PriconneBossDescFixup Rev 4)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mimi.config import NewlineStripConfig
from mimi.extract.text_utils import PLACEHOLDER_RE, extract_placeholders, extract_rich_tags

from .codec import XuatCodecError, escape_xuat_field
from .rhs_scanner import _COMBINED_TAG_RE, validate_rich_tag_nesting

BOSS_DESC_COMMENT_TABLES: frozenset[str] = frozenset(
    {
        "unit_enemy_data",
        "enemy_comment_override",
    }
)
BOSS_DESC_FIELD_SPECS: frozenset[str] = frozenset(
    {
        "unit_enemy_data.comment",
        "enemy_comment_override.comment",
        "skill_data.description",
    }
)

_GLOSSARY_TOKEN_RE = re.compile(r"\[\[(?:[^\[\]]|\[(?!\[)|\](?!\]))*\]\]")
_MULTI_HSPACE_RE = re.compile(r"[ \t]{2,}")
_UNCONDITIONAL_BULLET_RE = re.compile(r"^[ \t]*(?:・|•|►)[ \t]*(?=\S)")
_HYPHEN_BULLET_RE = re.compile(r"^[ \t]*-(?:[ \t]+|(?=[A-Z]))(?=\S)")
_STANDALONE_HEADER_RE = re.compile(r"^\[[^\[\]]+(?:\[[^\[\]]+\][^\[\]]*)*\]$")
_SENTENCE_END_CHARS = frozenset(".!?…:")
_TRAILING_WRAP_CHARS = frozenset("\"'”’)]")
MAX_SOURCE_UNITS = 2000


@dataclass(frozen=True, slots=True)
class BossLengths:
    jp_utf16: int
    en_utf16: int
    limit: int

    @property
    def source_over_limit(self) -> bool:
        return self.jp_utf16 > self.limit

    def allows_queue(self, *, passthrough: bool = False, spammer: bool = False) -> bool:
        # Spamming components have a separate early guard, even for passthrough.
        return not self.source_over_limit or (passthrough and not spammer)


def boss_lengths(jp: str, en: str, limit: int = MAX_SOURCE_UNITS) -> BossLengths:
    """Measure decoded, expanded text as .NET strings. Cache lookup is UI-dependent."""
    return BossLengths(len(jp.encode("utf-16-le")) // 2, len(en.encode("utf-16-le")) // 2, limit)


_LINE1_ROLE_TAGS: frozenset[str] = frozenset(
    {
        "physical",
        "magic",
        "healing",
        "healer",
        "support",
        "defense",
        "physical defense",
        "magic defense",
        "tank",
        "physical tank",
        "magic tank",
        "summon",
        "area",
        "range",
        "mid-range",
        "long-range",
        "obstruction",
    }
)

# Explicit non-CJK punctuation & fullwidth ASCII table (no blanket NFKC).
_CJK_PUNCT_MAP = str.maketrans(
    {
        "\u3010": "[",  # 【
        "\u3011": "]",  # 】
        "\u300a": "<",  # 《
        "\u300b": ">",  # 》
        "\uff08": "(",  # （
        "\uff09": ")",  # ）
        "\uff1a": ":",  # ：
        "\uff0f": "/",  # ／
        "\uff05": "%",  # ％
        "\uff0b": "+",  # ＋
        "\uff0d": "-",  # －
        "\uff01": "!",  # ！
        "\uff1f": "?",  # ？
        "\uff1b": ";",  # ；
        "\uff0c": ",",  # ，
        "\u3001": ", ",  # 、
        "\u3002": ".",  # 。
        "\u3000": " ",  # fullwidth space
        "\u00a0": " ",  # NBSP
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        **{chr(0xFF10 + i): chr(0x30 + i) for i in range(10)},  # ０-９ -> 0-9
        **{chr(0xFF21 + i): chr(0x41 + i) for i in range(26)},  # Ａ-Ｚ -> A-Z
        **{chr(0xFF41 + i): chr(0x61 + i) for i in range(26)},  # ａ-ｚ -> a-z
    }
)


def parse_boss_context(raw_ctx: Any) -> dict[str, Any]:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate context field")
        return result

    if not raw_ctx:
        return {}
    if isinstance(raw_ctx, dict):
        return raw_ctx
    try:
        parsed = json.loads(str(raw_ctx), object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def is_boss_description_entry(entry: Mapping[str, Any]) -> bool:
    """Return True strictly for unit_enemy_data.comment, enemy_comment_override.comment,
    or enemy-only skill_data.description (never playable/shared skill_data.description)."""
    tbl = str(entry.get("source_table") or "")
    fld = str(entry.get("field_path") or "")
    if tbl in BOSS_DESC_COMMENT_TABLES and fld == "comment":
        return True
    if tbl == "skill_data" and fld == "description":
        ctx = parse_boss_context(entry.get("context_json"))
        return ctx.get("is_enemy_only_skill") is True
    return False


def is_boss_description_group(
    entries: Sequence[Mapping[str, Any]],
    *,
    newline_strip: NewlineStripConfig | None = None,
) -> bool:
    """Return True iff every entry in a key group is a boss-desc field and none strip RHS newlines."""
    if not entries:
        return False
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    for entry in entries:
        if not is_boss_description_entry(entry):
            return False
        tbl = str(entry.get("source_table") or "")
        fld = str(entry.get("field_path") or "")
        if nl_cfg.should_strip_rhs(tbl, fld):
            return False
    return True


def _pick_sentinel_char(text: str) -> str | None:
    for code in (0x0000, 0xE000, 0xE001, 0xE002, 0xE003):
        ch = chr(code)
        if ch not in text:
            return ch
    return None


def _mask_protected_spans(text: str, sentinel: str) -> tuple[str, dict[str, str], re.Pattern[str]]:
    """Mask glossary tokens, Unity/NGUI tags (case-insensitive superset), and placeholders."""
    # Collect spans from each regex with its exact native flags (re.IGNORECASE vs re.ASCII).
    raw_spans: list[tuple[int, int, str, str]] = []
    for m in _GLOSSARY_TOKEN_RE.finditer(text):
        raw_spans.append((m.start(), m.end(), "P", m.group(0)))
    for m in _COMBINED_TAG_RE.finditer(text):
        raw_spans.append((m.start(), m.end(), "T", m.group(0)))
    for m in PLACEHOLDER_RE.finditer(text):
        raw_spans.append((m.start(), m.end(), "P", m.group(0)))

    if not raw_spans:
        empty_re = re.compile(r"(?!)")
        return text, {}, empty_re

    # Sort left-to-right, longest match first on ties; greedily drop overlapping spans.
    raw_spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    chosen: list[tuple[int, int, str, str]] = []
    cursor = 0
    for start, end, kind, val in raw_spans:
        if start < cursor:
            continue
        chosen.append((start, end, kind, val))
        cursor = end

    out: list[str] = []
    tokens: dict[str, str] = {}
    pos = 0
    for idx, (start, end, kind, val) in enumerate(chosen):
        if start > pos:
            out.append(text[pos:start])
        tok = f"{sentinel}{kind}{idx}{sentinel}"
        tokens[tok] = val
        out.append(tok)
        pos = end
    if pos < len(text):
        out.append(text[pos:])

    esc = re.escape(sentinel)
    tag_tok_re = re.compile(rf"{esc}T\d+{esc}")
    return "".join(out), tokens, tag_tok_re


def _strip_tag_sentinels(line: str, tag_tok_re: re.Pattern[str]) -> str:
    return tag_tok_re.sub("", line).strip(" \t")


def _is_tag_only_line(line: str, tag_tok_re: re.Pattern[str]) -> bool:
    return bool(line) and not _strip_tag_sentinels(line, tag_tok_re)


def _is_role_tag_text(residue: str) -> bool:
    if len(residue) < 3 or not (residue.startswith("[") and residue.endswith("]")):
        return False
    inner = residue[1:-1].strip().casefold()
    return inner in _LINE1_ROLE_TAGS


def _is_standalone_bracket_header(
    line: str,
    tag_tok_re: re.Pattern[str],
    *,
    is_first_nonblank: bool = False,
) -> bool:
    residue = _strip_tag_sentinels(line, tag_tok_re)
    if not residue or not _STANDALONE_HEADER_RE.fullmatch(residue):
        return False
    if is_first_nonblank and _is_role_tag_text(residue):
        return False
    return True


def _ends_with_sentence_punct(line: str, tag_tok_re: re.Pattern[str]) -> bool:
    s = _strip_tag_sentinels(line, tag_tok_re)
    while s and s[-1] in _TRAILING_WRAP_CHARS:
        s = s[:-1].rstrip(" \t")
    return bool(s) and s[-1] in _SENTENCE_END_CHARS


def _fold_cjk_outside_sentinels(text: str, sentinel: str) -> str:
    esc = re.escape(sentinel)
    split_re = re.compile(rf"({esc}[PT]\d+{esc})")
    parts = split_re.split(text)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        if not seg:
            continue
        seg = seg.translate(_CJK_PUNCT_MAP)
        seg = _MULTI_HSPACE_RE.sub(" ", seg)
        parts[idx] = seg
    return "".join(parts)


def _signature(text: str) -> list[str]:
    matches = [m for rx in (_COMBINED_TAG_RE, PLACEHOLDER_RE, _GLOSSARY_TOKEN_RE)
               for m in rx.finditer(text)]
    return [m[0] for m in sorted(matches, key=lambda m: m.start())]


def _content_matches(original: str, formatted: str) -> bool:
    # Compare all non-layout characters. Normalize only the formatter's allowed
    # punctuation substitutions and line-initial bullet markers; a line-initial
    # hyphen in original may stay '-' (unwrapped prose) or become '►' (bullet),
    # while mid-line hyphens must stay literal '-'.
    orig_chars: list[str | None] = []
    for line in original.translate(_CJK_PUNCT_MAP).splitlines():
        if m := _UNCONDITIONAL_BULLET_RE.match(line):
            orig_chars.append("►")
            rest = line[m.end() :]
        elif m := _HYPHEN_BULLET_RE.match(line):
            orig_chars.append(None)
            rest = line[m.end() :]
        else:
            rest = line
        orig_chars.extend("".join(rest.split()))

    fmt_chars: list[str] = []
    for line in formatted.translate(_CJK_PUNCT_MAP).splitlines():
        line = _UNCONDITIONAL_BULLET_RE.sub("► ", line, count=1)
        fmt_chars.extend("".join(line.split()))

    if len(orig_chars) != len(fmt_chars):
        return False
    return all(oc == fc or (oc is None and fc in ("-", "►")) for oc, fc in zip(orig_chars, fmt_chars, strict=True))


def _passes_parity_guard(original: str, formatted: str) -> bool:
    if not formatted.strip() or not _content_matches(original, formatted):
        return False
    if _signature(original) != _signature(formatted):
        return False
    if extract_placeholders(original) != extract_placeholders(formatted):
        return False
    if extract_rich_tags(original) != extract_rich_tags(formatted):
        return False
    if not all(validate_rich_tag_nesting(s).ok for s in (original, formatted)):
        return False
    if any(ln.lstrip().startswith("//") for ln in formatted.split("\n")):
        return False

    try:
        escape_xuat_field(formatted, is_key=False)
    except XuatCodecError:
        return False
    return True


def canonical_skill_bullets(text: str) -> str:
    """Compare formatted ability lists without optional terminal sentence stops."""
    return re.sub(r"(?m)^(► [^\n]+[a-zA-Z])\.$", r"\1", text)


def format_boss_description_en(en_text: str) -> str:
    """Preserve legacy whole translations verbatim on a failed format."""
    return format_boss_description_checked(en_text) or en_text


def format_boss_description_checked(en_text: str) -> str | None:
    """Return no candidate on a failed Rev 4 guard. Never certify the fallback."""
    if not isinstance(en_text, str) or not en_text.strip():
        return None

    normalized_nl = en_text.replace("\r\n", "\n").replace("\r", "\n")
    sentinel = _pick_sentinel_char(normalized_nl)
    if sentinel is None:
        return None

    masked, tokens, tag_tok_re = _mask_protected_spans(normalized_nl, sentinel)
    # Preserve the distinction between an indented buff name and the following
    # column-zero header (323402), even after a sentence-ending bullet.
    lines: list[str] = []
    in_bullet = False
    for raw in masked.split("\n"):
        stripped = raw.lstrip(" \t　")
        if in_bullet and stripped and raw != stripped and not _UNCONDITIONAL_BULLET_RE.match(stripped):
            if _is_standalone_bracket_header(stripped.translate(_CJK_PUNCT_MAP), tag_tok_re):
                lines[-1] = f"{lines[-1].rstrip()} {stripped}"
                continue
        else:
            in_bullet = bool(_UNCONDITIONAL_BULLET_RE.match(raw) or _HYPHEN_BULLET_RE.match(raw))
        lines.append(raw)
    folded = _fold_cjk_outside_sentinels("\n".join(lines), sentinel)

    # Line-wise horizontal trim (never \s* under re.MULTILINE so \n\n breaks stay intact).
    raw_lines = [ln.strip(" \t") for ln in folded.split("\n")]

    # Step 1: Line-wise bullet detection & unification (unconditional ・/•/► + context-guarded - ).
    bullet_lines: list[str] = []
    bullet_flags: list[bool] = []
    for i, ln in enumerate(raw_lines):
        if _UNCONDITIONAL_BULLET_RE.match(ln):
            bullet_lines.append(_UNCONDITIONAL_BULLET_RE.sub("► ", ln, count=1))
            bullet_flags.append(True)
            continue

        if _HYPHEN_BULLET_RE.match(ln):
            in_bullet_ctx = False
            if i == 0:
                in_bullet_ctx = True
            else:
                prev_ln = bullet_lines[i - 1]
                prev_is_bullet = bullet_flags[i - 1]
                if (
                    prev_ln == ""
                    or prev_is_bullet
                    or _is_tag_only_line(prev_ln, tag_tok_re)
                    or _is_standalone_bracket_header(prev_ln, tag_tok_re)
                    or _ends_with_sentence_punct(prev_ln, tag_tok_re)
                ):
                    in_bullet_ctx = True
                elif i + 1 < len(raw_lines) and (
                    _HYPHEN_BULLET_RE.match(raw_lines[i + 1])
                    or _UNCONDITIONAL_BULLET_RE.match(raw_lines[i + 1])
                ):
                    in_bullet_ctx = True

            if in_bullet_ctx:
                bullet_lines.append(_HYPHEN_BULLET_RE.sub("► ", ln, count=1))
                bullet_flags.append(True)
                continue

        bullet_lines.append(ln)
        bullet_flags.append(False)

    # Step 2: Unwrap mid-sentence prose BEFORE final header classification
    # (ensures soft-wrapped headers like "[Triggers at 30s\nRemaining]" converge in 1 pass).
    unwrapped: list[str] = []
    unwrapped_is_bullet: list[bool] = []
    first_nonblank_seen = False

    for ln, is_bul in zip(bullet_lines, bullet_flags, strict=True):
        if ln == "":
            unwrapped.append("")
            unwrapped_is_bullet.append(False)
            continue

        is_first = not first_nonblank_seen
        first_nonblank_seen = True

        cur_tag_only = _is_tag_only_line(ln, tag_tok_re)
        cur_header = _is_standalone_bracket_header(ln, tag_tok_re, is_first_nonblank=is_first)

        if unwrapped and unwrapped[-1] != "":
            prev_ln = unwrapped[-1]
            prev_bul = unwrapped_is_bullet[-1]
            prev_tag_only = _is_tag_only_line(prev_ln, tag_tok_re)
            prev_is_first = all(x == "" for x in unwrapped[:-1])
            prev_header = _is_standalone_bracket_header(
                prev_ln, tag_tok_re, is_first_nonblank=prev_is_first
            )
            prev_role_tag_only = prev_is_first and _is_role_tag_text(
                _strip_tag_sentinels(prev_ln, tag_tok_re)
            )

            if not is_bul and not cur_tag_only and not cur_header:
                if prev_role_tag_only:
                    unwrapped[-1] = f"{prev_ln} {ln}"
                    continue
                if (
                    not prev_tag_only
                    and not prev_header
                    and not _ends_with_sentence_punct(prev_ln, tag_tok_re)
                ):
                    unwrapped[-1] = f"{prev_ln} {ln}"
                    unwrapped_is_bullet[-1] = prev_bul
                    continue

        unwrapped.append(ln)
        unwrapped_is_bullet.append(is_bul)

    # Step 2b: Re-check hyphen bullets now preceded by a newly-unwrapped header or bullet
    # (guarantees 1-pass idempotence on soft-wrapped headers like "[Triggers at 30s\nRemaining]\n- ...").
    for idx, (ln, is_bul) in enumerate(zip(unwrapped, unwrapped_is_bullet, strict=True)):
        if ln == "" or is_bul or not _HYPHEN_BULLET_RE.match(ln):
            continue
        if idx > 0 and unwrapped[idx - 1] != "":
            prev_ln = unwrapped[idx - 1]
            prev_is_first = all(x == "" for x in unwrapped[: idx - 1])
            if (
                unwrapped_is_bullet[idx - 1]
                or _is_standalone_bracket_header(prev_ln, tag_tok_re, is_first_nonblank=prev_is_first)
            ):
                unwrapped[idx] = _HYPHEN_BULLET_RE.sub("► ", ln, count=1)
                unwrapped_is_bullet[idx] = True

    # Step 3: Post-unwrap classification & structural block spacing.
    # Precedence: header-before \n\n wins over header-after \n.
    # First trim outer blanks and collapse 2+ blank lines into 1.
    trimmed: list[tuple[str, str]] = []  # (kind, text)
    first_seen = False
    for ln, is_bul in zip(unwrapped, unwrapped_is_bullet, strict=True):
        if ln == "":
            if trimmed and trimmed[-1][0] != "BLANK":
                trimmed.append(("BLANK", ""))
            continue
        is_first = not first_seen
        first_seen = True
        if is_bul:
            kind = "BULLET"
        elif _is_tag_only_line(ln, tag_tok_re):
            kind = "TAG_ONLY"
        elif _is_standalone_bracket_header(ln, tag_tok_re, is_first_nonblank=is_first):
            kind = "HEADER"
        else:
            kind = "PROSE"
        trimmed.append((kind, ln))

    while trimmed and trimmed[-1][0] == "BLANK":
        trimmed.pop()

    emitted: list[str] = []
    emitted_kinds: list[str] = []
    n_items = len(trimmed)
    for idx, (kind, ln) in enumerate(trimmed):
        if kind == "BLANK":
            # Look ahead to next non-blank item.
            nxt_kind = trimmed[idx + 1][0] if idx + 1 < n_items else ""
            prev_kind = emitted_kinds[-1] if emitted_kinds else ""
            # Header-before \n\n wins: keep blank before HEADER.
            if nxt_kind == "HEADER":
                if prev_kind and prev_kind != "BLANK":
                    emitted.append("")
                    emitted_kinds.append("BLANK")
                continue
            # Drop blank line immediately after HEADER (0 blank lines between header & first body line).
            if prev_kind == "HEADER":
                continue
            # Drop stray blank line between consecutive BULLET lines.
            if prev_kind == "BULLET" and nxt_kind == "BULLET":
                continue
            if prev_kind and prev_kind != "BLANK":
                emitted.append("")
                emitted_kinds.append("BLANK")
            continue

        if kind == "HEADER" and emitted and emitted_kinds[-1] != "BLANK":
            emitted.append("")
            emitted_kinds.append("BLANK")

        emitted.append(ln)
        emitted_kinds.append(kind)

    joined = "\n".join(emitted)

    # Step 4: Restore protected spans and trim trailing spaces per line.
    if tokens:
        esc = re.escape(sentinel)
        restore_re = re.compile(rf"{esc}[PT]\d+{esc}")
        joined = restore_re.sub(lambda m: tokens.get(m.group(0), m.group(0)), joined)

    formatted = "\n".join(ln.rstrip(" \t") for ln in joined.split("\n")).strip("\n")
    if not _passes_parity_guard(en_text, formatted):
        return None

    return formatted


def format_boss_description_for_group(
    entries: Sequence[Mapping[str, Any]],
    en_text: str,
    *,
    newline_strip: NewlineStripConfig | None = None,
) -> str:
    """Group-atomic wrapper: format EN text only when the entire key group is boss-desc eligible."""
    if not is_boss_description_group(entries, newline_strip=newline_strip):
        return en_text
    return format_boss_description_en(en_text)
