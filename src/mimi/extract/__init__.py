"""Game database extraction, relation graph, and glossary sync."""

from __future__ import annotations

from .extractor import ExtractResult, extract_derived_db
from .glossary_sync import GlossaryBundle, load_and_sync_glossary

__all__ = ["ExtractResult", "GlossaryBundle", "extract_derived_db", "load_and_sync_glossary"]
