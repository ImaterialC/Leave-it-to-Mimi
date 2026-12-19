"""XUnity.AutoTranslator (XUAT) codec, 4-form lookup, indexer, seeder, exporter, and archiver."""

from __future__ import annotations

from .codec import (
    MIMI_MANAGED_PREFIX,
    XuatCodecError,
    XuatLine,
    escape_xuat_field,
    format_mimi_header,
    parse_mimi_header,
    parse_xuat_line,
    split_xuat_lines,
    unescape_xuat_field,
)
from .lookup_forms import FourForms, compute_four_forms
from .rhs_scanner import (
    TL_NOTE_LEAK_RE,
    WRAP_NORMALIZE_RE,
    XU003_LEAK_RE,
    RawRhsScanResult,
    TagNestingResult,
    TranslationRhsScanResult,
    find_first_unescaped_equals,
    scan_raw_xuat_line_rhs,
    scan_translation_rhs,
    validate_rich_tag_nesting,
)

__all__ = [
    "FourForms",
    "MIMI_MANAGED_PREFIX",
    "RawRhsScanResult",
    "TL_NOTE_LEAK_RE",
    "TagNestingResult",
    "TranslationRhsScanResult",
    "WRAP_NORMALIZE_RE",
    "XU003_LEAK_RE",
    "XuatCodecError",
    "XuatLine",
    "compute_four_forms",
    "escape_xuat_field",
    "find_first_unescaped_equals",
    "format_mimi_header",
    "parse_mimi_header",
    "parse_xuat_line",
    "scan_raw_xuat_line_rhs",
    "scan_translation_rhs",
    "split_xuat_lines",
    "unescape_xuat_field",
    "validate_rich_tag_nesting",
]
