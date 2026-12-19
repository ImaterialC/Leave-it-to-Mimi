"""Game database extraction, relation graph, and glossary sync."""

from __future__ import annotations

from .extractor import ExtractResult, extract_derived_db
from .glossary_sync import (
    GlossaryBundle,
    GlossaryProfileError,
    GlossarySchemaError,
    load_and_sync_glossary,
    load_glossary_bundle,
    open_workspace_readonly,
    require_v2_runtime_profile,
    validate_glossary_against_db,
    validate_glossary_profile,
)
from .glossary_v3_coverage import validate_glossary_v3_against_db

__all__ = [
    "ExtractResult",
    "GlossaryBundle",
    "GlossaryProfileError",
    "GlossarySchemaError",
    "extract_derived_db",
    "load_and_sync_glossary",
    "load_glossary_bundle",
    "open_workspace_readonly",
    "require_v2_runtime_profile",
    "validate_glossary_against_db",
    "validate_glossary_profile",
    "validate_glossary_v3_against_db",
]
