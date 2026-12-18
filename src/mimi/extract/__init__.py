"""Game database extraction, relation graph, and glossary sync."""

from __future__ import annotations

from .extractor import ExtractResult, extract_derived_db
from .glossary_sync import (
    GlossaryBundle,
    GlossaryProfileError,
    GlossarySchemaError,
    load_and_sync_glossary,
    load_glossary_bundle,
    require_v2_runtime_profile,
    require_v2_workspace_snapshot,
    validate_glossary_against_db,
    validate_glossary_profile,
)
from .glossary_v3_candidates import (
    DETERMINISTIC_UNIT_NAME_FIELDS,
    INFORMATIONAL_DISCREPANCY_KINDS,
    REVIEW_DISCREPANCY_KINDS,
    SecondaryFieldResolution,
    analyze_v3_naming_candidates,
    resolve_secondary_unit_field_display,
    write_v3_naming_reports,
)
from .glossary_v3_coverage import validate_glossary_v3_against_db

__all__ = [
    "DETERMINISTIC_UNIT_NAME_FIELDS",
    "ExtractResult",
    "GlossaryBundle",
    "GlossaryProfileError",
    "GlossarySchemaError",
    "INFORMATIONAL_DISCREPANCY_KINDS",
    "REVIEW_DISCREPANCY_KINDS",
    "SecondaryFieldResolution",
    "analyze_v3_naming_candidates",
    "extract_derived_db",
    "load_and_sync_glossary",
    "load_glossary_bundle",
    "require_v2_runtime_profile",
    "require_v2_workspace_snapshot",
    "resolve_secondary_unit_field_display",
    "validate_glossary_against_db",
    "validate_glossary_profile",
    "validate_glossary_v3_against_db",
    "write_v3_naming_reports",
]
