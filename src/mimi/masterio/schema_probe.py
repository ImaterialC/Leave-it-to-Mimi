"""Read-only structural anchor verifier and dynamic slot probe (Stage 1-2).

Adapted provenance (VENDOR.md):
- Structural table/PK anchor checking adapted from Kyouka-Asset-Explorer-Beta
  `src/cdb_anchor_map.py` & `src/cdb_master_adapter.py` (@ 86e58796).
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mimi.config import load_json_config
from mimi.exit_codes import CorruptConfigError, SchemaDriftError

_SAFE_SQL_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_PROFILE_RESOURCE = "adapters_derived_v1.json"


@dataclass(frozen=True)
class DriftWarning:
    code: str
    message: str
    detail: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "detail": dict(self.detail),
        }


@dataclass(frozen=True)
class SchemaProbeReport:
    profile_id: str
    schema_fingerprint: str
    table_count: int
    required_tables_verified: list[str]
    optional_tables_present: list[str]
    optional_tables_missing: list[str]
    dynamic_slots_detected: dict[str, list[str]]
    warnings: list[DriftWarning]

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "schema_fingerprint": self.schema_fingerprint,
            "table_count": self.table_count,
            "required_tables_verified": list(self.required_tables_verified),
            "optional_tables_present": list(self.optional_tables_present),
            "optional_tables_missing": list(self.optional_tables_missing),
            "dynamic_slots_detected": {k: list(v) for k, v in self.dynamic_slots_detected.items()},
        }


def _load_packaged_profile_spec(filename: str = DEFAULT_PROFILE_RESOURCE) -> dict[str, Any]:
    """Load the default adapter profile bundled inside `mimi.masterio.profiles`."""
    try:
        resource = importlib.resources.files("mimi.masterio.profiles").joinpath(filename)
        raw_text = resource.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorruptConfigError(
            f"Failed to load packaged adapter profile `{filename}`: {exc}",
            error_code="PACKAGED_PROFILE_ERROR",
            detail={"resource": filename},
        ) from exc

    if not isinstance(data, dict):
        raise CorruptConfigError(
            f"Packaged adapter profile `{filename}` must be a JSON object.",
            error_code="PACKAGED_PROFILE_TYPE",
            detail={"resource": filename},
        )
    return data


def load_profile_spec(
    profile_path: Path | None = None,
    *,
    quarantine_dir: Path | None = None,
) -> dict[str, Any]:
    """Load and structurally validate an adapter anchor profile JSON."""
    if profile_path is None:
        spec = _load_packaged_profile_spec(DEFAULT_PROFILE_RESOURCE)
        source_label = f"package:mimi.masterio.profiles/{DEFAULT_PROFILE_RESOURCE}"
    else:
        spec = load_json_config(
            profile_path,
            quarantine_dir=quarantine_dir,
            in_place_quarantine=False,
        )
        source_label = str(profile_path)

    if "profile_id" not in spec or "required_tables" not in spec:
        raise SchemaDriftError(
            f"Adapter profile missing required keys (`profile_id`, `required_tables`): "
            f"{source_label}",
            error_code="INVALID_PROFILE_SPEC",
            detail={"source": source_label},
        )
    return spec


def _quote_ident(name: str) -> str:
    if not _SAFE_SQL_IDENT.match(name):
        raise SchemaDriftError(
            f"Unsafe SQLite identifier encountered in schema: {name!r}",
            error_code="UNSAFE_SQL_IDENTIFIER",
            detail={"identifier": name},
        )
    return f'"{name}"'


def _introspect_tables(conn: sqlite3.Connection) -> dict[str, list[tuple[str, str, int, int]]]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name ASC;"
    ).fetchall()
    schema: dict[str, list[tuple[str, str, int, int]]] = {}
    for (table_name,) in rows:
        quoted = _quote_ident(str(table_name))
        col_rows = conn.execute(f"PRAGMA table_info({quoted});").fetchall()
        schema[str(table_name)] = [
            (str(col[1]), str(col[2] or "").upper(), int(col[3]), int(col[5]))
            for col in col_rows
        ]
    return schema


def _declared_primary_key(columns: list[tuple[str, str, int, int]]) -> list[str]:
    pk_cols = [(pk_ord, col_name) for col_name, _, _, pk_ord in columns if pk_ord > 0]
    pk_cols.sort(key=lambda item: item[0])
    return [col_name for _, col_name in pk_cols]


def _compute_schema_fingerprint(schema: dict[str, list[tuple[str, str, int, int]]]) -> str:
    canonical = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def probe_derived_schema(
    conn: sqlite3.Connection,
    profile_spec: dict[str, Any],
) -> SchemaProbeReport:
    """Verify structural anchors, required columns, and dynamic slot additions."""
    profile_id = str(profile_spec["profile_id"])
    required_tables: dict[str, dict[str, Any]] = dict(profile_spec.get("required_tables", {}))
    optional_tables: dict[str, dict[str, Any]] = dict(profile_spec.get("optional_tables", {}))

    schema = _introspect_tables(conn)
    fingerprint = _compute_schema_fingerprint(schema)

    missing_required: list[str] = []
    pk_mismatches: list[dict[str, Any]] = []
    missing_columns: list[dict[str, Any]] = []
    verified_required: list[str] = []
    present_optional: list[str] = []
    missing_optional: list[str] = []
    dynamic_slots: dict[str, list[str]] = {}
    warnings: list[DriftWarning] = []

    def _check_required_cols(
        table_name: str,
        table_spec: dict[str, Any],
        *,
        required: bool,
    ) -> bool:
        req_cols = [str(c) for c in table_spec.get("required_columns", [])]
        if not req_cols:
            return True
        actual_names = {col_name for col_name, _, _, _ in schema[table_name]}
        absent = [c for c in req_cols if c not in actual_names]
        if absent:
            missing_columns.append(
                {
                    "table": table_name,
                    "missing_columns": absent,
                    "required_table": required,
                }
            )
            return False
        return True

    for table_name in sorted(required_tables):
        table_spec = required_tables[table_name]
        if table_name not in schema:
            missing_required.append(table_name)
            continue

        expected_pk = list(table_spec.get("primary_key", []))
        actual_pk = _declared_primary_key(schema[table_name])
        if actual_pk != expected_pk:
            pk_mismatches.append(
                {
                    "table": table_name,
                    "expected_pk": expected_pk,
                    "actual_pk": actual_pk,
                    "required": True,
                }
            )
            continue

        if not _check_required_cols(table_name, table_spec, required=True):
            continue

        verified_required.append(table_name)
        _inspect_dynamic_families(
            table_name,
            schema[table_name],
            table_spec,
            dynamic_slots,
            warnings,
        )

    for table_name in sorted(optional_tables):
        table_spec = optional_tables[table_name]
        if table_name not in schema:
            missing_optional.append(table_name)
            continue

        expected_pk = list(table_spec.get("primary_key", []))
        actual_pk = _declared_primary_key(schema[table_name])
        if actual_pk != expected_pk:
            pk_mismatches.append(
                {
                    "table": table_name,
                    "expected_pk": expected_pk,
                    "actual_pk": actual_pk,
                    "required": False,
                }
            )
            continue

        if not _check_required_cols(table_name, table_spec, required=False):
            continue

        present_optional.append(table_name)
        _inspect_dynamic_families(
            table_name,
            schema[table_name],
            table_spec,
            dynamic_slots,
            warnings,
        )

    if missing_required or pk_mismatches or missing_columns:
        raise SchemaDriftError(
            f"Master DB failed `{profile_id}` anchor verification: "
            f"{len(missing_required)} missing required table(s), "
            f"{len(pk_mismatches)} primary key mismatch(es), "
            f"{len(missing_columns)} table(s) missing required column(s).",
            error_code="SCHEMA_ANCHOR_MISMATCH",
            detail={
                "profile_id": profile_id,
                "schema_fingerprint": fingerprint,
                "missing_required_tables": missing_required,
                "pk_mismatches": pk_mismatches,
                "missing_required_columns": missing_columns,
            },
        )

    return SchemaProbeReport(
        profile_id=profile_id,
        schema_fingerprint=fingerprint,
        table_count=len(schema),
        required_tables_verified=verified_required,
        optional_tables_present=present_optional,
        optional_tables_missing=missing_optional,
        dynamic_slots_detected=dynamic_slots,
        warnings=warnings,
    )


def _inspect_dynamic_families(
    table_name: str,
    columns: list[tuple[str, str, int, int]],
    table_spec: dict[str, Any],
    dynamic_slots: dict[str, list[str]],
    warnings: list[DriftWarning],
) -> None:
    patterns = [re.compile(pat) for pat in table_spec.get("dynamic_column_families", [])]
    if not patterns:
        return

    known = set(table_spec.get("known_dynamic_columns", []))
    matched_cols: list[str] = []
    for col_name, _, _, _ in columns:
        for pat in patterns:
            if pat.match(col_name):
                matched_cols.append(col_name)
                if known and col_name not in known:
                    warnings.append(
                        DriftWarning(
                            code="SCHEMA_DRIFT_NEW_SLOT",
                            message=(
                                f"New dynamic slot column `{table_name}.{col_name}` "
                                f"matches `{pat.pattern}`."
                            ),
                            detail={
                                "table": table_name,
                                "column": col_name,
                                "pattern": pat.pattern,
                            },
                        )
                    )
                break

    if matched_cols:
        dynamic_slots[table_name] = sorted(matched_cols)
