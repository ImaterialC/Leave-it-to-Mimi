"""Read-only skill-popup provenance, inventory, assembly, and empirical verification (M-SKILL-01 Slice 1A)."""

from __future__ import annotations

from .assembly import (
    SKILL_EFFECT_HEADER_JP,
    NormalizedPopupLookup,
    apply_skill_text_store_plate_rule,
    assemble_skill_popup,
    decode_skill_action_text,
    normalize_popup_lookup,
)
from .inventory import (
    CANONICAL_UNIT_SKILL_SLOTS,
    SkillInventoryResult,
    build_skill_inventory,
)
from .provenance import (
    COMPILER_STAGE_REVISION,
    MANIFEST_SCHEMA_VERSION,
    ExtendedSkillDbExtractGuardError,
    SkillDbProvenance,
    SkillProvenanceError,
    assert_no_extended_skill_columns,
    guard_ordinary_extract_against_extended_skill_db,
    resolve_safe_skill_output_dir,
    validate_skill_derived_db,
    write_json_atomic,
)
from .reconstruct import (
    CONFIRMED_12_REFERENCES,
    ReferenceVerificationResult,
    verify_reference_reconstructions,
)

__all__ = [
    "CANONICAL_UNIT_SKILL_SLOTS",
    "COMPILER_STAGE_REVISION",
    "CONFIRMED_12_REFERENCES",
    "ExtendedSkillDbExtractGuardError",
    "MANIFEST_SCHEMA_VERSION",
    "NormalizedPopupLookup",
    "ReferenceVerificationResult",
    "SKILL_EFFECT_HEADER_JP",
    "SkillDbProvenance",
    "SkillInventoryResult",
    "SkillProvenanceError",
    "apply_skill_text_store_plate_rule",
    "assemble_skill_popup",
    "assert_no_extended_skill_columns",
    "build_skill_inventory",
    "decode_skill_action_text",
    "guard_ordinary_extract_against_extended_skill_db",
    "normalize_popup_lookup",
    "resolve_safe_skill_output_dir",
    "validate_skill_derived_db",
    "verify_reference_reconstructions",
    "write_json_atomic",
]
