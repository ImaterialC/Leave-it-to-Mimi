"""Workpack splitting, translation environment setup, 7-gate validation, and response import."""

from __future__ import annotations

from .env_builder import build_translation_environment
from .importer import ImportResult, import_responses
from .splitter import SplitResult, split_workpacks
from .v3_batching import (
    MAX_BATCH_PLAN_WORK,
    MAX_PROMPT_NOTE_CHARS,
    MAX_SINGLE_ENTRY_TERMS,
    BatchGlossaryTerm,
    LinkedOccurrence,
    PlannedV3Batch,
    PreparedV3Item,
    PreparedV3WorkpackItems,
    V3BatchPlan,
    is_entry_reserved_from_v3_llm,
    plan_v3_workpack_batches,
    prepare_v3_workpack_items,
    render_v3_glossary_prompt_block,
    sanitize_v3_entry_context,
    serialize_v3_relevant_glossary,
)
from .validator import ValidationFinding, ValidationResult, validate_translation

__all__ = [
    "BatchGlossaryTerm",
    "ImportResult",
    "LinkedOccurrence",
    "MAX_BATCH_PLAN_WORK",
    "MAX_PROMPT_NOTE_CHARS",
    "MAX_SINGLE_ENTRY_TERMS",
    "PlannedV3Batch",
    "PreparedV3Item",
    "PreparedV3WorkpackItems",
    "SplitResult",
    "V3BatchPlan",
    "ValidationFinding",
    "ValidationResult",
    "build_translation_environment",
    "import_responses",
    "is_entry_reserved_from_v3_llm",
    "plan_v3_workpack_batches",
    "prepare_v3_workpack_items",
    "render_v3_glossary_prompt_block",
    "sanitize_v3_entry_context",
    "serialize_v3_relevant_glossary",
    "split_workpacks",
    "validate_translation",
]
