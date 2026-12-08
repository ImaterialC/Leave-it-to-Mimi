"""Byte-identical Kyouka entry_id and composite record_key helpers (ADR-0003).

Adapted provenance (VENDOR.md):
- `compute_entry_id` ported verbatim from Kyouka-Asset-Explorer-Beta
  `src/translation_export.py::build_translation_entry` (@ 86e58796).
- `format_record_key` mirrors Kyouka-Asset-Explorer-Beta
  `src/metadata_catalog.py::_record_key` (@ 86e58796).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence


def format_record_key(pk_values: Sequence[tuple[str, object]] | Mapping[str, object]) -> str:
    """Format single or composite PK values as `col=val` or `col1=v1, col2=v2`.

    Callers MUST pass composite primary-key columns ordered by `PRAGMA table_info`
    `pk` ordinal `1..N` to maintain exact Kyouka parity.
    """
    pairs = list(pk_values.items()) if isinstance(pk_values, Mapping) else list(pk_values)
    if not pairs:
        raise ValueError("pk_values must contain at least one primary key column.")

    formatted: list[str] = []
    for column, value in pairs:
        col_name = str(column).strip()
        if not col_name:
            raise ValueError("Primary key column name must not be empty.")
        if value is None:
            raise ValueError(f"Primary key value for `{col_name}` must not be None.")
        formatted.append(f"{col_name}={value}")
    return ", ".join(formatted)


def compute_entry_id(source_table: str, record_key: str, field_path: str) -> str:
    """Return the deterministic SHA-256 entry_id matching Kyouka byte-for-byte."""
    if not source_table or not record_key or not field_path:
        raise ValueError("source_table, record_key, and field_path must all be non-empty strings.")
    identity = "|".join((source_table, record_key, field_path))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()
