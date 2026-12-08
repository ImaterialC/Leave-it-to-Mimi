"""Byte-identical Kyouka entry_id and composite record_key helpers (ADR-0003).

Adapted provenance (VENDOR.md):
- `compute_entry_id` ported verbatim from Kyouka-Asset-Explorer-Beta
  `src/translation_export.py::build_translation_entry` (@ 86e58796).
- `format_record_key` mirrors Kyouka-Asset-Explorer-Beta
  `src/metadata_catalog.py::_record_key` and `_as_text` (@ 86e58796).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence


def _as_text(value: object) -> str:
    """Convert a SQLite column value to text matching Kyouka `_as_text()`."""
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, memoryview):
        return value.tobytes().decode("utf-8", errors="replace")
    return str(value)


def format_record_key(
    pk_values: Sequence[tuple[str, object]] | Mapping[str, object],
    *,
    pk_order: Sequence[str] | None = None,
    pk_ordinals: Mapping[str, int] | None = None,
) -> str:
    """Format single or composite PK values as `col=val` or `col1=v1, col2=v2`.

    Ordering & Kyouka parity rules:
    - Accepts an explicitly ordered sequence of `(column, value)` pairs, OR a
      mapping paired with `pk_order` (ordered PK column names) or `pk_ordinals`
      (mapping of column name -> `PRAGMA table_info` `pk` ordinal `1..N`).
    - Multi-key mappings without explicit `pk_order`/`pk_ordinals` are rejected
      to prevent accidental reliance on dict insertion order.
    - Bytes/bytearray/memoryview values decode via UTF-8 with replacement.
    - NULL (`None`) PK values are omitted per Kyouka `_record_key()`; raises
      `ValueError` if no non-null primary key parts remain.
    """
    if pk_order is not None and pk_ordinals is not None:
        raise ValueError("Provide either pk_order or pk_ordinals, not both.")

    pairs: list[tuple[str, object]]
    if isinstance(pk_values, Mapping):
        if not pk_values:
            raise ValueError("pk_values must contain at least one primary key column.")
        if pk_order is not None:
            missing = [col for col in pk_order if col not in pk_values]
            if missing:
                raise ValueError(f"pk_values missing required pk_order column(s): {missing}")
            pairs = [(col, pk_values[col]) for col in pk_order]
        elif pk_ordinals is not None:
            missing = [col for col in pk_values if col not in pk_ordinals]
            if missing:
                raise ValueError(f"pk_ordinals missing column(s): {missing}")
            ordered_cols = sorted(pk_values.keys(), key=lambda c: int(pk_ordinals[c]))
            pairs = [(col, pk_values[col]) for col in ordered_cols]
        else:
            if len(pk_values) > 1:
                raise ValueError(
                    "Multi-key Mapping requires explicit `pk_order` or `pk_ordinals` "
                    "(pass an ordered sequence of (col, value) pairs or schema PK ordinals)."
                )
            pairs = list(pk_values.items())
    else:
        pairs = list(pk_values)
        if not pairs:
            raise ValueError("pk_values must contain at least one primary key column.")
        if pk_order is not None:
            by_name = dict(pairs)
            missing = [col for col in pk_order if col not in by_name]
            if missing:
                raise ValueError(f"pk_values missing required pk_order column(s): {missing}")
            pairs = [(col, by_name[col]) for col in pk_order]
        elif pk_ordinals is not None:
            missing = [col for col, _ in pairs if col not in pk_ordinals]
            if missing:
                raise ValueError(f"pk_ordinals missing column(s): {missing}")
            pairs = sorted(pairs, key=lambda item: int(pk_ordinals[item[0]]))

    formatted: list[str] = []
    for column, value in pairs:
        col_name = str(column).strip()
        if not col_name:
            raise ValueError("Primary key column name must not be empty.")
        if value is None:
            continue
        formatted.append(f"{col_name}={_as_text(value)}")

    if not formatted:
        raise ValueError("pk_values contained no non-null primary key values.")
    return ", ".join(formatted)


def compute_entry_id(source_table: str, record_key: str, field_path: str) -> str:
    """Return the deterministic SHA-256 entry_id matching Kyouka byte-for-byte."""
    if not source_table or not record_key or not field_path:
        raise ValueError(
            "source_table, record_key, and field_path must all be non-empty strings."
        )
    identity = "|".join((source_table, record_key, field_path))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()
