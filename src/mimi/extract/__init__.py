"""Game database extraction, relation graph, and glossary sync."""

from __future__ import annotations

from .extractor import ExtractResult, extract_derived_db
from .glossary_sync import (
    GlossaryBundle,
    GlossarySchemaError,
    load_and_sync_glossary,
    load_glossary_bundle,
    validate_glossary_against_db,
)

__all__ = [
    "ExtractResult",
    "GlossaryBundle",
    "GlossarySchemaError",
    "extract_derived_db",
    "load_and_sync_glossary",
    "load_glossary_bundle",
    "validate_glossary_against_db",
]
