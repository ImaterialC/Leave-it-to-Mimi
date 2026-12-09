"""Stage 3 XUAT codec, 4-form whitespace lookup, PriconneRe-TL indexer/seeder & collision gate."""

from mimi.xuat.codec import (
    ParsedXuatLine,
    decode_xuat_segment,
    encode_xuat_line,
    encode_xuat_segment,
    parse_xuat_line,
    validate_xuat_literal_pair,
)
from mimi.xuat.collision import (
    CollisionFinding,
    CollisionGateReport,
    run_global_collision_gate,
)
from mimi.xuat.indexer import (
    IndexSummary,
    SeedSummary,
    index_tl_root,
    seed_from_external_keys,
)
from mimi.xuat.lookup_forms import WhitespaceForms, compute_whitespace_forms
from mimi.xuat.tags import (
    TagValidationResult,
    validate_tags_and_placeholders,
    visible_len,
)

__all__ = [
    "CollisionFinding",
    "CollisionGateReport",
    "IndexSummary",
    "ParsedXuatLine",
    "SeedSummary",
    "TagValidationResult",
    "WhitespaceForms",
    "compute_whitespace_forms",
    "decode_xuat_segment",
    "encode_xuat_line",
    "encode_xuat_segment",
    "index_tl_root",
    "parse_xuat_line",
    "run_global_collision_gate",
    "seed_from_external_keys",
    "validate_tags_and_placeholders",
    "validate_xuat_literal_pair",
    "visible_len",
]
