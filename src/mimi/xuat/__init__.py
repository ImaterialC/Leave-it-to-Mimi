"""Stage 3 XUAT codec, 4-form whitespace lookup, PriconneRe-TL indexer/seeder & collision gate."""

from mimi.xuat.codec import (
    ParsedXuatLine,
    decode_xuat_segment,
    encode_xuat_line,
    encode_xuat_segment,
    parse_xuat_line,
    split_xuat_lines,
    validate_xuat_literal_pair,
)
from mimi.xuat.collision import (
    CodecGateReport,
    CollisionFinding,
    CollisionGateReport,
    run_codec_validation_gate,
    run_global_collision_gate,
)
from mimi.xuat.indexer import (
    IndexSummary,
    SeedSummary,
    index_tl_root,
    resolve_complete_snapshot,
    seed_from_external_keys,
)
from mimi.xuat.lookup_forms import (
    WhitespaceForms,
    compute_whitespace_forms,
    is_dotnet_whitespace,
    perform_internal_trimming,
)
from mimi.xuat.regex_rules import (
    CompiledExternalRegex,
    ScopeTracker,
    compile_external_regex_rule,
    extract_xuat_regex_body,
)
from mimi.xuat.tags import (
    TagValidationResult,
    validate_tags_and_placeholders,
    visible_len,
)

__all__ = [
    "CodecGateReport",
    "CollisionFinding",
    "CollisionGateReport",
    "CompiledExternalRegex",
    "IndexSummary",
    "ParsedXuatLine",
    "ScopeTracker",
    "SeedSummary",
    "TagValidationResult",
    "WhitespaceForms",
    "compile_external_regex_rule",
    "compute_whitespace_forms",
    "decode_xuat_segment",
    "encode_xuat_line",
    "encode_xuat_segment",
    "extract_xuat_regex_body",
    "index_tl_root",
    "is_dotnet_whitespace",
    "parse_xuat_line",
    "perform_internal_trimming",
    "resolve_complete_snapshot",
    "run_codec_validation_gate",
    "run_global_collision_gate",
    "seed_from_external_keys",
    "split_xuat_lines",
    "validate_tags_and_placeholders",
    "validate_xuat_literal_pair",
    "visible_len",
]
