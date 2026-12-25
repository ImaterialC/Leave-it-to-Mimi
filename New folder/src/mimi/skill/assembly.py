"""Plugin-faithful skill popup assembly, dual-form lookup normalization, and capture allocation."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from mimi.extract.text_utils import extract_rich_tags, sha256_text
from mimi.ops.protocol import (
    SKILL_ASSEMBLY_VERSION,
    assemble_popup_v2,
    classify_skill_clause_kind,
    format_clause_metric_tags,
    format_skill_number,
    inspect_jp_duration,
    sanitize_prior_en,
)

__all__ = [
    "SKILL_ASSEMBLY_VERSION",
    "SKILL_EFFECT_HEADER_JP",
    "NormalizedPopupLookup",
    "apply_skill_text_store_plate_rule",
    "assemble_popup_v2",
    "assemble_skill_popup",
    "classify_skill_clause_kind",
    "decode_skill_action_text",
    "detect_text_hazards",
    "format_clause_metric_tags",
    "format_skill_number",
    "inspect_jp_duration",
    "normalize_popup_lookup",
    "sanitize_prior_en",
    "scan_braced_tokens",
]

# Exact skill-effect header matched by PriconneTLFixup.dll SkillTextStorePatch.Prefix
SKILL_EFFECT_HEADER_JP = "\u30b9\u30ad\u30eb\u52b9\u679c"

_RETRY_BAIL_U203B = "\u203b"
_RETRY_BAIL_LBRACKET = "["
_DIGITS_ONLY_RE = re.compile(r"^\d+$")


def decode_skill_action_text(raw: str | None) -> str:
    """Decode literal '\\n' into LF while strictly preserving '\\r' (CR).

    Matches verified IL of PriconneTLFixup / PriconneSkillTLFixup (CR is never normalized away).
    """
    if not raw:
        return ""
    return raw.replace("\\n", "\n")


def apply_skill_text_store_plate_rule(
    detail_text_list: Sequence[tuple[int, str]],
) -> list[dict[str, Any]]:
    """Exact Python port of PriconneTLFixup.dll SkillTextStorePatch.Prefix.

    - Walks _detailTextList with counter = 0, groupFlag = 0.
    - Exact match on 'スキル効果' resets counter = 1, groupFlag = 1.
    - counter <= 2 keeps the plate in StoredOriginalTexts.
    - counter > 2 concatenates onto the previous kept plate with zero delimiter.
    - Performs no newline, CR, space, or bracket mutation.
    """
    stored: list[dict[str, Any]] = []
    counter = 0
    group_flag = 0
    for plate_type, text in detail_text_list:
        counter += 1
        if text == SKILL_EFFECT_HEADER_JP:
            counter = 1
            group_flag = 1
        if counter <= 2:
            stored.append(
                {
                    "plate_type": int(plate_type),
                    "text": text,
                    "group_flag": group_flag,
                }
            )
        else:
            stored[-1]["text"] = stored[-1]["text"] + text
    return stored


def scan_braced_tokens(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan a fragment for numeric placeholders and any unsupported brace/placeholder syntax.

    Returns (numeric_tokens, unsupported_braces):
    - '{0}' -> supported numeric placeholder.
    - '{1}', '{2}', ... -> numeric placeholder flagged as unsupported_nonzero_placeholder.
    - '{}', '{foo}', nested '{{0}}', or stray '{'/'}' -> unsupported_braces entry (triggers HELD).
    """
    numeric_tokens: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            close = text.find("}", i + 1)
            if close == -1:
                unsupported.append({"kind": "unmatched_open_brace", "raw": text[i:], "span": [i, n]})
                break
            inner = text[i + 1 : close]
            if "{" in inner:
                next_open = text.find("{", i + 1)
                unsupported.append(
                    {
                        "kind": "nested_or_unmatched_open_brace",
                        "raw": text[i:next_open],
                        "span": [i, next_open],
                    }
                )
                i = next_open
                continue
            raw_tok = text[i : close + 1]
            if _DIGITS_ONLY_RE.match(inner):
                is_zero = inner == "0"
                tok_rec: dict[str, Any] = {
                    "placeholder_key": inner,
                    "raw_token": raw_tok,
                    "span": [i, close + 1],
                    "supported": is_zero,
                }
                if not is_zero:
                    tok_rec["issue"] = "unsupported_nonzero_placeholder"
                    unsupported.append(
                        {
                            "kind": "unsupported_nonzero_placeholder",
                            "raw": raw_tok,
                            "span": [i, close + 1],
                        }
                    )
                numeric_tokens.append(tok_rec)
            else:
                unsupported.append(
                    {
                        "kind": "unsupported_brace_placeholder",
                        "raw": raw_tok,
                        "span": [i, close + 1],
                    }
                )
            i = close + 1
            continue
        if ch == "}":
            unsupported.append({"kind": "unmatched_close_brace", "raw": "}", "span": [i, i + 1]})
        i += 1
    return numeric_tokens, unsupported


def detect_text_hazards(text: str) -> dict[str, bool]:
    """Detect character and retry-bail hazards in decoded skill popup text."""
    _nums, unsupported = scan_braced_tokens(text)
    return {
        "has_lf": "\n" in text,
        "has_cr": "\r" in text,
        "has_u3000": "\u3000" in text,
        "has_u203b": _RETRY_BAIL_U203B in text,
        "has_ascii_lbracket": _RETRY_BAIL_LBRACKET in text,
        "has_ascii_rbracket": "]" in text,
        "has_fullwidth_brackets": ("\u3010" in text) or ("\u3011" in text),
        "has_angle_tag": ("<" in text) or (">" in text),
        "has_equals": "=" in text,
        "has_dollar": "$" in text,
        "has_percent_ascii": "%" in text,
        "has_percent_fw": "\uff05" in text,
        "has_unsupported_brace": bool(unsupported),
    }


@dataclass(slots=True)
class NormalizedPopupLookup:
    initial_lookup_template: str
    initial_lookup_sha256: str
    retry_excluded: bool
    retry_exclusion_reasons: list[str]
    retry_lookup_template: str | None
    retry_lookup_sha256: str | None
    has_lf_divergence: bool
    predicted_lookup_form: str  # "initial" | "retry" (pending Pre-1B live Harmony re-entry trace)
    predicted_lookup_template: str
    predicted_lookup_sha256: str
    lookup_hazards: dict[str, bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_popup_lookup(raw_concat: str) -> NormalizedPopupLookup:
    """Apply SkillPopupPatch (strip U+3000) and SkillTranslationPatch (dual initial/retry forms)."""
    raw_hazards = detect_text_hazards(raw_concat)
    initial = raw_concat.replace("\u3000", "")
    reasons: list[str] = []
    if _RETRY_BAIL_U203B in initial:
        reasons.append("contains_u203b")
    if _RETRY_BAIL_LBRACKET in initial:
        reasons.append("contains_ascii_lbracket")
    retry_excluded = bool(reasons)
    retry = None if retry_excluded else initial.replace("\n", "")
    has_lf_divergence = retry is not None and retry != initial
    initial_sha = sha256_text(initial)
    retry_sha = sha256_text(retry) if retry is not None else None
    predicted_form = "initial" if retry_excluded else "retry"
    predicted_text = initial if retry_excluded else (retry if retry is not None else initial)
    predicted_sha = initial_sha if retry_excluded else (retry_sha or initial_sha)
    return NormalizedPopupLookup(
        initial_lookup_template=initial,
        initial_lookup_sha256=initial_sha,
        retry_excluded=retry_excluded,
        retry_exclusion_reasons=reasons,
        retry_lookup_template=retry,
        retry_lookup_sha256=retry_sha,
        has_lf_divergence=has_lf_divergence,
        predicted_lookup_form=predicted_form,
        predicted_lookup_template=predicted_text,
        predicted_lookup_sha256=predicted_sha,
        lookup_hazards=raw_hazards,
    )


def assemble_skill_popup(
    occurrences: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble an ordered action-occurrence stream into a whole-popup lookup and capture plan.

    Wires apply_skill_text_store_plate_rule() directly into live assembly, preserves BOTH
    initial and retry lookup forms, allocates captures by (occurrence_id, local_placeholder_key),
    and holds any popup with missing actions, unsupported brace/placeholder syntax, or
    retry-excluded embedded LF.
    """
    visible_occs = [o for o in occurrences if o["visibility"] == "VISIBLE"]
    has_missing_action = any(o["visibility"] == "UNRESOLVED_MISSING_ACTION" for o in occurrences)

    if not visible_occs:
        hold_reasons = ["missing_skill_action_row"] if has_missing_action else []
        status = "HELD" if hold_reasons else "EMPTY_NO_VISIBLE_ACTIONS"
        empty_norm = normalize_popup_lookup("")
        return {
            "assembly_status": status,
            "hold_reasons": hold_reasons,
            "plate_count_after_fold": 0,
            "lookup": empty_norm.to_dict(),
            "captures": [],
            "capture_layout_signature": [],
            "unsupported_braces": [],
        }

    # Wire verified SkillTextStorePatch.Prefix plate rule into live assembly:
    # plate 0 is 'スキル効果' (counter=1, groupFlag=1), plate 1 starts with visible_occs[0] (counter=2),
    # and all subsequent visible descriptions (counter>2) fold onto plate 1 with zero delimiter.
    raw_plates: list[tuple[int, str]] = [(0, SKILL_EFFECT_HEADER_JP)]
    for occ in visible_occs:
        raw_plates.append((1, str(occ["decoded_description"])))
    folded_plates = apply_skill_text_store_plate_rule(raw_plates)
    raw_concat = str(folded_plates[1]["text"]) if len(folded_plates) >= 2 else ""

    norm = normalize_popup_lookup(raw_concat)

    captures: list[dict[str, Any]] = []
    capture_layout_signature: list[str] = []
    all_unsupported: list[dict[str, Any]] = []
    next_capture_idx = 0
    initial_cursor = 0
    retry_cursor = 0

    for occ in visible_occs:
        decoded_frag = str(occ["decoded_description"])
        initial_frag = decoded_frag.replace("\u3000", "")
        retry_frag = None if norm.retry_excluded else initial_frag.replace("\n", "")

        occ_init_start = initial_cursor
        occ_init_end = initial_cursor + len(initial_frag)
        initial_cursor = occ_init_end

        if retry_frag is not None:
            occ_retry_start: int | None = retry_cursor
            occ_retry_end: int | None = retry_cursor + len(retry_frag)
            retry_cursor = occ_retry_end
        else:
            occ_retry_start = None
            occ_retry_end = None

        numeric_init, unsup_init = scan_braced_tokens(initial_frag)
        numeric_retry, _unsup_retry = (
            scan_braced_tokens(retry_frag) if retry_frag is not None else ([], [])
        )

        occ["normalized_initial_fragment"] = initial_frag
        occ["normalized_retry_fragment"] = retry_frag
        occ["initial_span"] = [occ_init_start, occ_init_end]
        occ["retry_span"] = (
            [occ_retry_start, occ_retry_end]
            if occ_retry_start is not None and occ_retry_end is not None
            else None
        )
        occ["rich_tags"] = extract_rich_tags(initial_frag)
        occ["local_tokens"] = numeric_init
        occ["unsupported_braces"] = unsup_init

        for u in unsup_init:
            all_unsupported.append(
                {
                    "occurrence_id": occ["occurrence_id"],
                    "slot_index": occ["slot_index"],
                    "action_id": occ["action_id"],
                    **u,
                }
            )

        # Capture allocation is scoped per occurrence so distinct occurrences with {0} never alias.
        occ_key_to_group: dict[str, int] = {}
        for tok_idx, tok in enumerate(numeric_init):
            pkey = str(tok["placeholder_key"])
            if pkey in occ_key_to_group:
                c_idx = occ_key_to_group[pkey]
                is_backref = True
            else:
                next_capture_idx += 1
                c_idx = next_capture_idx
                occ_key_to_group[pkey] = c_idx
                is_backref = False

            init_span = [
                occ_init_start + int(tok["span"][0]),
                occ_init_start + int(tok["span"][1]),
            ]
            if retry_frag is not None and tok_idx < len(numeric_retry) and occ_retry_start is not None:
                rtok = numeric_retry[tok_idx]
                retry_span: list[int] | None = [
                    occ_retry_start + int(rtok["span"][0]),
                    occ_retry_start + int(rtok["span"][1]),
                ]
            else:
                retry_span = None

            captures.append(
                {
                    "capture_index": c_idx,
                    "occurrence_id": occ["occurrence_id"],
                    "slot_index": occ["slot_index"],
                    "action_id": occ["action_id"],
                    "local_token_index": tok_idx,
                    "placeholder_key": pkey,
                    "supported": bool(tok["supported"]),
                    "is_backref": is_backref,
                    "initial_span": init_span,
                    "retry_span": retry_span,
                }
            )
            capture_layout_signature.append(
                f"{'backref' if is_backref else 'new'}:{c_idx}:{pkey}"
            )

    hold_reasons: list[str] = []
    if has_missing_action:
        hold_reasons.append("missing_skill_action_row")
    if any(u["kind"] == "unsupported_nonzero_placeholder" for u in all_unsupported):
        hold_reasons.append("unsupported_nonzero_placeholder")
    if any(u["kind"] != "unsupported_nonzero_placeholder" for u in all_unsupported):
        hold_reasons.append("unsupported_brace_syntax")
    if norm.retry_excluded and "\n" in norm.initial_lookup_template:
        hold_reasons.append("retry_excluded_with_embedded_lf")

    return {
        "assembly_status": "HELD" if hold_reasons else "READY_FOR_1B",
        "hold_reasons": hold_reasons,
        "plate_count_after_fold": len(folded_plates),
        "lookup": norm.to_dict(),
        "captures": captures,
        "capture_layout_signature": capture_layout_signature,
        "unsupported_braces": all_unsupported,
    }
