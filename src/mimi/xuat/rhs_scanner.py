"""Pure stdlib shared XUnity raw RHS guardrail scanner & source-aware P2 rich-text tag nesting validator."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Contract §5: Python Unicode word/space semantics, re.IGNORECASE, literal ASCII colon.
TL_NOTE_LEAK_RE = re.compile(r"\bTL\s*Note\s*:", re.IGNORECASE)

# Contract §4/§5 wrap normalization (inspection copy only; never rewrites stored text).
WRAP_NORMALIZE_RE = re.compile(r"\\n|\r\n|\r|\n")

# Contract §5 exact XU003 leak scanner: default Python Unicode semantics, NO IGNORECASE, NO ASCII.
XU003_LEAK_RE = re.compile(
    r"\[\[[Gg]_[^\]]*\]\]|\[\[[Gg]_|"
    r"(?<![A-Za-z0-9_])[Gg]_[A-Za-z]+_\d{4,}(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_])"
)

# Combined left-to-right Unity + NGUI rich-text tokenizer.
# Includes dual-color NGUI gradients ([RRGGBB,RRGGBB] / 8-digit RGBA) and [rub:...]...[/rub]
# verified across live PriconneRe-TL corpus files.
_COMBINED_TAG_RE = re.compile(
    r"(?P<unity_close></(?P<uc_name>color|b|i|size|material|quad|rub)(?P<uc_attr>[^<>]*)>)"
    r"|(?P<unity_open><(?P<uo_name>color|b|i|size|material|quad|rub)(?:(?:=|%3D)[^<>]+)?>)"
    r"|(?P<ngui_color_open>\[[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?(?:,[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?)?\])"
    r"|(?P<ngui_color_close>\[-\])"
    r"|(?P<ngui_open>\[(?:(?P<no_simple>b|i|u|s|sub|sup|c)|(?P<no_param>rub|url|size)[:=][^\]]+)\])"
    r"|(?P<ngui_close>\[/(?P<nc_name>b|i|u|s|sub|sup|c|rub|url|size)\])",
    re.IGNORECASE,
)

_VOID_UNITY_TAGS = frozenset({"quad"})


@dataclass(frozen=True, slots=True)
class RawRhsScanResult:
    is_mapping: bool
    raw_rhs: str
    xu003_matches: tuple[str, ...]
    tl_note_matches: tuple[str, ...]

    @property
    def has_xu003(self) -> bool:
        return bool(self.xu003_matches)

    @property
    def has_tl_note(self) -> bool:
        return bool(self.tl_note_matches)

    @property
    def has_any(self) -> bool:
        return bool(self.xu003_matches or self.tl_note_matches)


@dataclass(frozen=True, slots=True)
class TranslationRhsScanResult:
    xu003_matches: tuple[str, ...]
    tl_note_matches: tuple[str, ...]

    @property
    def has_xu003(self) -> bool:
        return bool(self.xu003_matches)

    @property
    def has_tl_note(self) -> bool:
        return bool(self.tl_note_matches)

    @property
    def has_any(self) -> bool:
        return bool(self.xu003_matches or self.tl_note_matches)


@dataclass(frozen=True, slots=True)
class TagNestingResult:
    ok: bool
    reason: str = ""
    en_signature: tuple[tuple[str, str, str], ...] = ()
    source_signature: tuple[tuple[str, str, str], ...] | None = None


def _is_escaped(text: str, index: int) -> bool:
    """Return True iff text[index] is preceded by an odd run of backslashes."""
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def find_first_unescaped_equals(line: str) -> int:
    """Return index of first unescaped ASCII '=' on a mapping line, else -1.

    Blank lines and comment/heading lines starting with '#' or '//' return -1
    (matching pinned validate_xunity.py).
    """
    stripped = line.lstrip()
    if not stripped or stripped.startswith(("#", "//")):
        return -1
    for idx, ch in enumerate(line):
        if ch == "=" and not _is_escaped(line, idx):
            return idx
    return -1


def _dedup_preserve(items: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def scan_raw_xuat_line_rhs(raw_line: str) -> RawRhsScanResult:
    """Scan the raw RHS after the first unescaped '=' of a physical XUnity line."""
    eq_idx = find_first_unescaped_equals(raw_line)
    if eq_idx == -1:
        return RawRhsScanResult(
            is_mapping=False,
            raw_rhs="",
            xu003_matches=(),
            tl_note_matches=(),
        )
    raw_rhs = raw_line[eq_idx + 1 :]
    xu003 = _dedup_preserve([m.group(0) for m in XU003_LEAK_RE.finditer(raw_rhs)])
    norm_rhs = WRAP_NORMALIZE_RE.sub(" ", raw_rhs)
    tl_notes = _dedup_preserve([m.group(0) for m in TL_NOTE_LEAK_RE.finditer(norm_rhs)])
    return RawRhsScanResult(
        is_mapping=True,
        raw_rhs=raw_rhs,
        xu003_matches=xu003,
        tl_note_matches=tl_notes,
    )


def scan_translation_rhs(en_text: str, *, raw_rhs: str | None = None) -> TranslationRhsScanResult:
    """Scan decoded translation text (raw + wrap-normalized + optional raw RHS) per Contract §5."""
    norm_en = WRAP_NORMALIZE_RE.sub(" ", en_text)
    tl_notes = [m.group(0) for m in TL_NOTE_LEAK_RE.finditer(norm_en)]
    xu003 = [m.group(0) for m in XU003_LEAK_RE.finditer(en_text)]
    xu003.extend(m.group(0) for m in XU003_LEAK_RE.finditer(norm_en))
    if raw_rhs is not None:
        xu003.extend(m.group(0) for m in XU003_LEAK_RE.finditer(raw_rhs))
        norm_raw = WRAP_NORMALIZE_RE.sub(" ", raw_rhs)
        tl_notes.extend(m.group(0) for m in TL_NOTE_LEAK_RE.finditer(norm_raw))
    return TranslationRhsScanResult(
        xu003_matches=_dedup_preserve(xu003),
        tl_note_matches=_dedup_preserve(tl_notes),
    )


def _check_lifo_tags(
    text: str,
) -> tuple[bool, str, tuple[tuple[str, str, str], ...]]:
    """Validate strict LIFO nesting of Unity + NGUI rich-text tags in true L-to-R order."""
    stack: list[tuple[str, str]] = []
    signature: list[tuple[str, str, str]] = []
    first_error = ""

    for m in _COMBINED_TAG_RE.finditer(text):
        if m.group("unity_close") is not None:
            name = m.group("uc_name").lower()
            attr = m.group("uc_attr") or ""
            signature.append(("close", "unity", name))
            if attr.strip():
                if not first_error:
                    first_error = f"Closing Unity tag contains attributes: {m.group(0)!r}"
                continue
            if name in _VOID_UNITY_TAGS:
                if not first_error:
                    first_error = f"Unexpected closing tag for void Unity tag <{name}>"
                continue
            if not stack:
                if not first_error:
                    first_error = f"Unexpected closing tag </{name}> with no open tag"
                continue
            top_kind, top_name = stack[-1]
            if (top_kind, top_name) != ("unity", name):
                if not first_error:
                    first_error = (
                        f"Mismatched closing tag </{name}> (expected closing for "
                        f"{top_kind}:{top_name})"
                    )
                continue
            stack.pop()
            continue

        if m.group("unity_open") is not None:
            name = m.group("uo_name").lower()
            if name in _VOID_UNITY_TAGS:
                signature.append(("void", "unity", name))
                continue
            signature.append(("open", "unity", name))
            stack.append(("unity", name))
            continue

        if m.group("ngui_color_open") is not None:
            signature.append(("open", "ngui", "color"))
            stack.append(("ngui", "color"))
            continue

        if m.group("ngui_color_close") is not None:
            signature.append(("close", "ngui", "color"))
            if not stack:
                if not first_error:
                    first_error = "Unexpected NGUI color close [-] with no open tag"
                continue
            top_kind, top_name = stack[-1]
            if (top_kind, top_name) != ("ngui", "color"):
                if not first_error:
                    first_error = (
                        f"Mismatched NGUI color close [-] (expected closing for "
                        f"{top_kind}:{top_name})"
                    )
                continue
            stack.pop()
            continue

        if m.group("ngui_open") is not None:
            raw_name = m.group("no_simple") or m.group("no_param")
            name = raw_name.lower()
            signature.append(("open", "ngui", name))
            stack.append(("ngui", name))
            continue

        if m.group("ngui_close") is not None:
            name = m.group("nc_name").lower()
            signature.append(("close", "ngui", name))
            if not stack:
                if not first_error:
                    first_error = f"Unexpected NGUI closing tag [/{name}] with no open tag"
                continue
            top_kind, top_name = stack[-1]
            if (top_kind, top_name) != ("ngui", name):
                if not first_error:
                    first_error = (
                        f"Mismatched NGUI closing tag [/{name}] (expected closing for "
                        f"{top_kind}:{top_name})"
                    )
                continue
            stack.pop()

    if not first_error and stack:
        unclosed = ", ".join(f"{kind}:{name}" for kind, name in stack)
        first_error = f"Unclosed rich-text tag(s): {unclosed}"

    return (not first_error), first_error, tuple(signature)


def validate_rich_tag_nesting(
    en_text: str,
    *,
    source_text: str | None = None,
) -> TagNestingResult:
    """Validate source-aware LIFO nesting of Unity + NGUI rich-text tags.

    - If source_text is None or itself well-nested: require strict LIFO nesting on en_text.
    - If source_text itself is non-nested (legacy quirk): allow en_text iff it is well-nested
      OR preserves the exact ordered open/close tag signature of source_text.
    """
    en_ok, en_err, en_sig = _check_lifo_tags(en_text)
    if source_text is None:
        return TagNestingResult(ok=en_ok, reason=en_err, en_signature=en_sig, source_signature=None)

    src_ok, _src_err, src_sig = _check_lifo_tags(source_text)
    if src_ok:
        return TagNestingResult(ok=en_ok, reason=en_err, en_signature=en_sig, source_signature=src_sig)

    if en_ok or en_sig == src_sig:
        return TagNestingResult(ok=True, reason="", en_signature=en_sig, source_signature=src_sig)

    return TagNestingResult(
        ok=False,
        reason=en_err or "Non-nested tag sequence does not match source tag sequence",
        en_signature=en_sig,
        source_signature=src_sig,
    )
