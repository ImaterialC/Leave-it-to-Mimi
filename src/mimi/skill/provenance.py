"""Derived-DB 20-slot/7-value provenance gate, interim F-01 guard, and safe manifest I/O."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mimi.config import MimiConfig
from mimi.extract.readonly import (
    DatabaseSafetyError,
    load_full_kyouka_provenance,
    sha256_file,
)

MANIFEST_SCHEMA_VERSION = 1
COMPILER_STAGE_REVISION = "slice1a-v1"

# Required columns for M-SKILL-01 Slice 1A (Kyouka >= v1.0.124 20-slot / 7-value contract)
REQUIRED_SKILL_DATA_COLS: tuple[str, ...] = (
    "skill_id",
    "name",
    "description",
    "skill_type",
    "skill_cast_time",
    "skill_area_width",
    *(f"action_{i}" for i in range(1, 21)),
    *(f"depend_action_{i}" for i in range(1, 21)),
)

REQUIRED_SKILL_ACTION_COLS: tuple[str, ...] = (
    "action_id",
    "class_id",
    "action_type",
    "action_detail_1",
    "action_detail_2",
    "action_detail_3",
    *(f"action_value_{i}" for i in range(1, 8)),
    "target_assignment",
    "target_area",
    "target_range",
    "target_type",
    "target_number",
    "target_count",
    "description",
    "level_up_disp",
)

REQUIRED_UNIT_SKILL_DATA_COLS: tuple[str, ...] = (
    "unit_id",
    "union_burst",
    "union_burst_evolution",
    "sp_union_burst",
    *(f"main_skill_{i}" for i in range(1, 11)),
    "main_skill_evolution_1",
    "main_skill_evolution_2",
    "main_skill_revolution_1",
    "sp_skill_1",
    "sp_skill_2",
    "sp_skill_3",
    "sp_skill_evolution_1",
    "sp_skill_revolution_1",
    "ex_skill_1",
    "ex_skill_evolution_1",
)

REQUIRED_UNIT_SKILL_RF_COLS: tuple[str, ...] = (
    "id",
    "skill_id",
    "rf_skill_id",
    "min_lv",
    "max_lv",
)

# Slice 0 additive columns (absent in pre-Slice-0 5-slot / 3-value derived DBs)
EXTENDED_SKILL_COLUMNS_BY_TABLE: dict[str, frozenset[str]] = {
    "skill_data": frozenset(
        {*(f"action_{i}" for i in range(6, 21)), *(f"depend_action_{i}" for i in range(3, 21))}
    ),
    "skill_action": frozenset({f"action_value_{i}" for i in range(4, 8)}),
    "unit_skill_data": frozenset(
        {
            *(f"main_skill_{i}" for i in range(5, 11)),
            "main_skill_evolution_2",
            "sp_skill_3",
            "sp_skill_revolution_1",
        }
    ),
}

EXPECTED_UNIT_SKILL_ZERO_COLUMNS = 13


class SkillProvenanceError(DatabaseSafetyError):
    """Raised when master_cdb_derived.db fails 20-slot/7-value schema or Kyouka provenance validation."""

    def __init__(self, message: str, *, reason_code: str = "PROVENANCE_ERROR") -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(slots=True)
class SkillDbProvenance:
    derived_db_path: str
    derived_db_sha256: str
    truth_version: str
    application_version: str
    provider: str
    adapter_schema_version: int | None
    adapter_contract_sha256: str
    source_cdb_sha256: str
    decoded_sqlite_sha256: str
    rsa_signature_status: str
    aes_gcm_status: str
    decryption_outcome: str
    meta_present: bool
    table_column_counts: dict[str, int] = field(default_factory=dict)
    table_row_counts: dict[str, int] = field(default_factory=dict)
    twin_counts: dict[str, int] = field(default_factory=dict)
    unavailable_columns: dict[str, list[str]] = field(default_factory=dict)
    unmapped_all_zero_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    unmapped_other_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    ref_master_ignored: bool = False
    warnings: list[str] = field(default_factory=list)
    optional_missing_tables: list[str] = field(default_factory=list)
    optional_table_issues: dict[str, dict[str, Any]] = field(default_factory=dict)
    partial_build: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def manifest_stamp(self) -> dict[str, Any]:
        """Return consistent per-file DB/contract stamp so manifests cannot silently mix generations."""
        return {
            "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
            "stage_revision": COMPILER_STAGE_REVISION,
            "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "derived_db_sha256": self.derived_db_sha256,
            "truth_version": self.truth_version,
            "application_version": self.application_version,
            "adapter_schema_version": self.adapter_schema_version,
            "adapter_contract_sha256": self.adapter_contract_sha256,
            "source_cdb_sha256": self.source_cdb_sha256,
            "decryption_outcome": self.decryption_outcome,
        }


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def detect_extended_skill_columns(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Return any Slice 0 additive skill columns present in ``conn`` keyed by table name."""
    present_tables = _existing_tables(conn)
    found: dict[str, list[str]] = {}
    for tbl, ext_cols in EXTENDED_SKILL_COLUMNS_BY_TABLE.items():
        if tbl not in present_tables:
            continue
        cols = _table_columns(conn, tbl)
        hits = sorted(cols & ext_cols)
        if hits:
            found[tbl] = hits
    return found


def validate_skill_derived_db(
    conn: sqlite3.Connection,
    db_path: Path,
    *,
    ref_master_db_path: Path | None = None,
) -> SkillDbProvenance:
    """Strictly validate 20-slot/7-value SQLite schema and Kyouka provenance sidecars."""
    present_tables = _existing_tables(conn)
    actual_sha = sha256_file(db_path)
    prov_bundle = load_full_kyouka_provenance(db_path)
    prov = prov_bundle["provenance"]
    meta = prov_bundle["meta"]
    warnings: list[str] = []

    if ref_master_db_path is not None:
        warnings.append(
            f"Ignored configured ref_master_db_path ({ref_master_db_path}); "
            "M-SKILL-01 reads the native derived DB exclusively."
        )

    # 1. Inspect actual SQLite tables/columns first (never trust sidecars alone)
    required_by_table: dict[str, tuple[str, ...]] = {
        "skill_data": REQUIRED_SKILL_DATA_COLS,
        "skill_action": REQUIRED_SKILL_ACTION_COLS,
        "unit_skill_data": REQUIRED_UNIT_SKILL_DATA_COLS,
        "unit_skill_data_rf": REQUIRED_UNIT_SKILL_RF_COLS,
    }
    actual_cols: dict[str, set[str]] = {}
    missing_tables: list[str] = []
    missing_cols_by_table: dict[str, list[str]] = {}
    for tbl, req_cols in required_by_table.items():
        if tbl not in present_tables:
            missing_tables.append(tbl)
            continue
        cols = _table_columns(conn, tbl)
        actual_cols[tbl] = cols
        missing = [c for c in req_cols if c not in cols]
        if missing:
            missing_cols_by_table[tbl] = missing

    # 2. Check Kyouka sparse unavailable_columns BEFORE classifying missing columns as stale 5-slot DB
    resolved_tables: dict[str, Any] = {}
    opt_missing: list[str] = []
    opt_issues: dict[str, dict[str, Any]] = {}
    if isinstance(prov, dict):
        if isinstance(prov.get("resolved_tables"), dict):
            resolved_tables = prov["resolved_tables"]
        raw_om = prov.get("optional_missing_tables")
        if isinstance(raw_om, list):
            opt_missing = sorted(str(x) for x in raw_om if isinstance(x, str) and x.strip())
        raw_oi = prov.get("optional_table_issues")
        if isinstance(raw_oi, dict):
            opt_issues = {
                str(k): dict(v) if isinstance(v, dict) else {"stage": "unknown", "reason": str(v)}
                for k, v in sorted(raw_oi.items())
            }

    unavailable_by_table: dict[str, list[str]] = {}
    for tbl in ("skill_data", "skill_action", "unit_skill_data"):
        tbl_prov = resolved_tables.get(tbl)
        if isinstance(tbl_prov, dict):
            raw_unavail = tbl_prov.get("unavailable_columns")
            if isinstance(raw_unavail, list):
                cleaned = [str(c) for c in raw_unavail]
                unavailable_by_table[tbl] = cleaned
                if cleaned:
                    raise SkillProvenanceError(
                        f"Kyouka provenance reports unavailable sparse column(s) in {tbl}: "
                        f"{', '.join(cleaned)}. Rebuilding alone will not fix anchor drift; "
                        f"review Kyouka's CDB anchor mappings before running M-SKILL-01.",
                        reason_code="SPARSE_ANCHOR_UNAVAILABLE",
                    )

    # 3. Classify missing required tables / columns with distinct actionable diagnostics
    if "unit_skill_data_rf" in missing_tables or "unit_skill_data_rf" in missing_cols_by_table:
        rf_missing = missing_cols_by_table.get("unit_skill_data_rf", [])
        detail = (
            "table 'unit_skill_data_rf' is absent"
            if "unit_skill_data_rf" in missing_tables
            else f"table 'unit_skill_data_rf' is missing column(s): {', '.join(rf_missing)}"
        )
        rf_issue = opt_issues.get("unit_skill_data_rf")
        if rf_issue:
            detail += (
                f" (Kyouka optional_table_issues: stage={rf_issue.get('stage', 'unknown')}, "
                f"reason={rf_issue.get('reason', 'unknown')})"
            )
        raise SkillProvenanceError(
            f"Derived DB {db_path.name} cannot provide RF-complete skill inventory because {detail}. "
            "Verify unit_skill_data_rf resolution in Kyouka (optional table in Kyouka, required by M-SKILL-01).",
            reason_code="MISSING_RF_TABLE_OR_COLUMNS",
        )

    core_missing_tables = [t for t in missing_tables if t != "unit_skill_data_rf"]
    if core_missing_tables:
        raise SkillProvenanceError(
            f"Derived DB {db_path.name} is missing required skill table(s): {', '.join(core_missing_tables)}.",
            reason_code="MISSING_REQUIRED_TABLE",
        )

    if missing_cols_by_table:
        # Distinguish classic stale 5-slot/3-value snapshot from general schema drift
        missing_extended = {
            tbl: sorted(set(cols) & EXTENDED_SKILL_COLUMNS_BY_TABLE.get(tbl, frozenset()))
            for tbl, cols in missing_cols_by_table.items()
        }
        has_stale_signature = any(missing_extended.values())
        summary = "; ".join(
            f"{tbl}: missing {len(cols)} ({', '.join(cols[:5])}{'...' if len(cols) > 5 else ''})"
            for tbl, cols in sorted(missing_cols_by_table.items())
        )
        if has_stale_signature:
            raise SkillProvenanceError(
                f"Stale derived DB detected ({db_path.name}): missing 20-slot/7-value Slice 0 columns "
                f"({summary}). Rebuild master_cdb_derived.db using Kyouka >= v1.0.124 before running "
                "'mimi skill'. Ordinary translation commands remain unaffected.",
                reason_code="STALE_FIVE_SLOT_DB",
            )
        raise SkillProvenanceError(
            f"Derived DB {db_path.name} failed required skill schema check ({summary}).",
            reason_code="MISSING_REQUIRED_COLUMNS",
        )

    # 4. Enforce primary provenance authority (cdb_master_provenance.json)
    if prov_bundle["provenance_error"]:
        raise SkillProvenanceError(
            f"Invalid Kyouka provenance sidecar: {prov_bundle['provenance_error']}",
            reason_code="PROVENANCE_CORRUPT",
        )
    if prov is None:
        raise SkillProvenanceError(
            f"Missing primary Kyouka provenance file: {prov_bundle['provenance_path']}. "
            "Rebuild master_cdb_derived.db with Kyouka >= v1.0.124 so cdb_master_provenance.json "
            "is generated beside the derived DB.",
            reason_code="PROVENANCE_MISSING",
        )

    prov_db_sha = str(prov.get("derived_db_sha256") or "").strip().lower()
    if not prov_db_sha or prov_db_sha != actual_sha.lower():
        raise SkillProvenanceError(
            f"Derived DB SHA-256 mismatch against {prov_bundle['provenance_path'].name}: "
            f"on-disk={actual_sha}, provenance={prov_db_sha or '<missing>'}. "
            "Rebuild or re-install the derived DB together with its matching provenance sidecar.",
            reason_code="PROVENANCE_HASH_MISMATCH",
        )

    adapter_contract_sha = str(prov.get("adapter_contract_sha256") or "").strip()
    if not adapter_contract_sha:
        raise SkillProvenanceError(
            f"{prov_bundle['provenance_path'].name} is missing adapter_contract_sha256.",
            reason_code="PROVENANCE_CONTRACT_MISSING",
        )

    truth_version = str(prov.get("truth_version") or "").strip()
    application_version = str(prov.get("application_version") or "").strip()
    provider = str(prov.get("provider") or "").strip()
    raw_adapter_ver = prov.get("adapter_schema_version")
    adapter_schema_version: int | None = None
    if raw_adapter_ver is not None:
        if isinstance(raw_adapter_ver, bool) or not isinstance(raw_adapter_ver, int):
            raise SkillProvenanceError(
                f"{prov_bundle['provenance_path'].name} has invalid adapter_schema_version: {raw_adapter_ver!r}.",
                reason_code="UNSUPPORTED_ADAPTER_SCHEMA",
            )
        adapter_schema_version = int(raw_adapter_ver)
        if adapter_schema_version < 2:
            raise SkillProvenanceError(
                f"{prov_bundle['provenance_path'].name} has unsupported adapter_schema_version={adapter_schema_version} "
                "(expected 2 or 3).",
                reason_code="UNSUPPORTED_ADAPTER_SCHEMA",
            )
        if adapter_schema_version > 3:
            warnings.append(
                f"Kyouka adapter_schema_version={adapter_schema_version} is newer than tested versions (2, 3)."
            )

    if opt_issues:
        warnings.append(
            f"Kyouka provenance reported {len(opt_issues)} optional_table_issues "
            f"(non-skill tables do not block M-SKILL-01): {', '.join(sorted(opt_issues)[:10])}."
        )
    elif opt_missing:
        warnings.append(
            f"Kyouka provenance reported {len(opt_missing)} optional_missing_tables: "
            f"{', '.join(opt_missing[:10])}."
        )

    # Kyouka emits this marker only after matching its pinned table inventory.
    marker = "Recognized single-copy layout. No twin comparison available."
    adapter_warnings = prov.get("warnings")
    single_copy = isinstance(adapter_warnings, list) and marker in adapter_warnings
    expected_copies = 1 if single_copy else 2
    if single_copy:
        warnings.append(marker)

    twin_counts: dict[str, int] = {}
    for tbl in ("skill_data", "skill_action", "unit_skill_data"):
        tbl_prov = resolved_tables.get(tbl)
        if not isinstance(tbl_prov, dict):
            raise SkillProvenanceError(
                f"{prov_bundle['provenance_path'].name} is missing resolved_tables entry for '{tbl}'.",
                reason_code="PROVENANCE_TABLE_MISSING",
            )
        twins = tbl_prov.get("twin_tables")
        tcount = len(twins) if isinstance(twins, list) else 0
        twin_counts[tbl] = tcount
        if tcount != expected_copies:
            raise SkillProvenanceError(
                f"Expected {expected_copies} physical table(s) for '{tbl}' in Kyouka provenance, "
                f"found {tcount}.",
                reason_code="PROVENANCE_TWIN_COUNT",
            )
        if single_copy:
            canonical = tbl_prov.get("canonical_table")
            if not isinstance(canonical, str) or not canonical.strip() or twins != [canonical]:
                raise SkillProvenanceError(
                    f"Single copy for '{tbl}' does not match canonical_table in Kyouka provenance.",
                    reason_code="PROVENANCE_TWIN_COUNT",
                )

    rf_prov = resolved_tables.get("unit_skill_data_rf")
    if isinstance(rf_prov, dict) and isinstance(rf_prov.get("twin_tables"), list):
        twin_counts["unit_skill_data_rf"] = len(rf_prov["twin_tables"])

    # Scoped unmapped_column_census check:
    # - unit_skill_data: strictly enforce other == [] (13 all-zero unmapped slots contract)
    # - skill_data & skill_action: record observationally only (non-empty 'other' is legitimate)
    unmapped_all_zero_counts: dict[str, dict[str, int]] = {}
    unmapped_other_counts: dict[str, dict[str, int]] = {}
    for tbl in ("skill_data", "skill_action", "unit_skill_data"):
        tbl_prov = resolved_tables.get(tbl, {})
        census = tbl_prov.get("unmapped_column_census")
        if not isinstance(census, dict):
            continue
        az_map: dict[str, int] = {}
        oth_map: dict[str, int] = {}
        for phys_tbl, buckets in census.items():
            if not isinstance(buckets, dict):
                continue
            az_list = buckets.get("all_zero") if isinstance(buckets.get("all_zero"), list) else []
            oth_list = buckets.get("other") if isinstance(buckets.get("other"), list) else []
            az_map[str(phys_tbl)] = len(az_list)
            oth_map[str(phys_tbl)] = len(oth_list)
            if tbl == "unit_skill_data":
                if oth_list:
                    raise SkillProvenanceError(
                        f"Unmapped column drift detected in unit_skill_data ({phys_tbl}): "
                        f"{len(oth_list)} non-zero unmapped column(s) ({', '.join(str(x) for x in oth_list[:4])}). "
                        "A formerly all-zero unit skill slot may now be populated; review Kyouka mappings.",
                        reason_code="UNMAPPED_UNIT_SKILL_DRIFT",
                    )
                if len(az_list) != EXPECTED_UNIT_SKILL_ZERO_COLUMNS:
                    warnings.append(
                        f"unit_skill_data ({phys_tbl}) recorded {len(az_list)} all_zero unmapped columns "
                        f"(expected {EXPECTED_UNIT_SKILL_ZERO_COLUMNS})."
                    )
        unmapped_all_zero_counts[tbl] = az_map
        unmapped_other_counts[tbl] = oth_map

    # 5. Optional / advisory .meta.json cross-check (only validate keys present)
    meta_present = meta is not None
    if prov_bundle["meta_error"]:
        warnings.append(f"Advisory metadata sidecar error: {prov_bundle['meta_error']}")
    elif isinstance(meta, dict):
        if "sha256" in meta and str(meta["sha256"] or "").strip().lower() != actual_sha.lower():
            raise SkillProvenanceError(
                f"Advisory {prov_bundle['meta_path'].name} sha256 ({meta['sha256']}) disagrees with "
                f"on-disk {db_path.name} ({actual_sha}).",
                reason_code="META_HASH_MISMATCH",
            )
        if (
            "adapter_contract_sha256" in meta
            and str(meta["adapter_contract_sha256"] or "").strip()
            and str(meta["adapter_contract_sha256"]).strip() != adapter_contract_sha
        ):
            raise SkillProvenanceError(
                f"Advisory {prov_bundle['meta_path'].name} adapter_contract_sha256 disagrees with "
                f"{prov_bundle['provenance_path'].name}.",
                reason_code="META_CONTRACT_MISMATCH",
            )
        if (
            "version" in meta
            and str(meta["version"] or "").strip()
            and truth_version
            and str(meta["version"]).strip() != truth_version
        ):
            raise SkillProvenanceError(
                f"Advisory {prov_bundle['meta_path'].name} version ({meta['version']!r}) disagrees "
                f"with provenance truth_version ({truth_version!r}).",
                reason_code="META_VERSION_MISMATCH",
            )

    # 6. Collect live SQLite row/column counts
    table_column_counts = {tbl: len(cols) for tbl, cols in actual_cols.items()}
    table_row_counts = {
        tbl: int(conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
        for tbl in required_by_table
    }

    return SkillDbProvenance(
        derived_db_path=str(db_path),
        derived_db_sha256=actual_sha,
        truth_version=truth_version,
        application_version=application_version,
        provider=provider,
        adapter_schema_version=adapter_schema_version,
        adapter_contract_sha256=adapter_contract_sha,
        source_cdb_sha256=str(prov.get("source_cdb_sha256") or ""),
        decoded_sqlite_sha256=str(prov.get("decoded_sqlite_sha256") or ""),
        rsa_signature_status=str(prov.get("rsa_signature_status") or ""),
        aes_gcm_status=str(prov.get("aes_gcm_status") or ""),
        decryption_outcome=str(prov.get("decryption_outcome") or ""),
        meta_present=meta_present,
        table_column_counts=table_column_counts,
        table_row_counts=table_row_counts,
        twin_counts=twin_counts,
        unavailable_columns=unavailable_by_table,
        unmapped_all_zero_counts=unmapped_all_zero_counts,
        unmapped_other_counts=unmapped_other_counts,
        ref_master_ignored=ref_master_db_path is not None,
        warnings=warnings,
        optional_missing_tables=opt_missing,
        optional_table_issues=opt_issues,
        partial_build=bool(opt_missing or opt_issues),
    )


def _paths_overlap(a: Path, b: Path) -> bool:
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or ra.is_relative_to(rb) or rb.is_relative_to(ra)


def resolve_safe_skill_output_dir(cfg: MimiConfig, out_dir: Path | None = None) -> Path:
    """Resolve and validate the private skill_effects manifest directory.

    Refuses any destination overlapping PriconneRe-TL, source DB directories, or repository code/config.
    """
    target = (
        out_dir.resolve()
        if out_dir is not None
        else (cfg.workspace_db_path.resolve().parent / "skill_effects").resolve()
    )
    if target.exists() and (target.is_symlink() or not target.is_dir()):
        raise DatabaseSafetyError(f"Skill output path must be a regular directory: {target}")

    protected_roots: list[tuple[str, Path]] = [
        ("PriconneRe-TL root", cfg.priconne_tl_root),
        ("PriconneRe-TL Text directory", cfg.tl_text_dir),
        ("repository src/", cfg.project_root / "src"),
        ("repository tests/", cfg.project_root / "tests"),
        ("repository config/", cfg.project_root / "config"),
    ]
    for label, protected in protected_roots:
        if _paths_overlap(target, protected):
            raise DatabaseSafetyError(
                f"Refusing to write private skill manifests to {target}: overlaps protected {label} ({protected})."
            )

    ws_parent = cfg.workspace_db_path.resolve().parent
    db_dirs: list[tuple[str, Path]] = [("derived DB directory", cfg.derived_db_path.resolve().parent)]
    if cfg.ref_master_db_path is not None:
        db_dirs.append(("ref_master DB directory", cfg.ref_master_db_path.resolve().parent))
    for label, db_dir in db_dirs:
        if target == db_dir or db_dir.is_relative_to(target):
            raise DatabaseSafetyError(
                f"Refusing to write private skill manifests to {target}: overlaps protected {label} ({db_dir})."
            )
        if target.is_relative_to(db_dir) and not (
            ws_parent != db_dir and target.is_relative_to(ws_parent)
        ):
            raise DatabaseSafetyError(
                f"Refusing to write private skill manifests to {target}: inside protected {label} ({db_dir})."
            )
    return target


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write UTF-8 JSON (temp file + fsync + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
