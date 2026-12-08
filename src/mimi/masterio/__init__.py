"""Read-only Master DB I/O and schema inspection."""

from mimi.masterio.readonly import (
    DEFAULT_MAX_DB_BYTES,
    DEFAULT_MAX_PROGRESS_TICKS,
    SIDECAR_SUFFIXES,
    SQLITE_MAGIC,
    MasterDBHandle,
    build_readonly_uri,
    compute_file_sha256,
    find_sqlite_sidecars,
    open_master_readonly,
)
from mimi.masterio.schema_probe import (
    DriftWarning,
    SchemaProbeReport,
    load_profile_spec,
    probe_derived_schema,
)

__all__ = [
    "DEFAULT_MAX_DB_BYTES",
    "DEFAULT_MAX_PROGRESS_TICKS",
    "DriftWarning",
    "MasterDBHandle",
    "SIDECAR_SUFFIXES",
    "SQLITE_MAGIC",
    "SchemaProbeReport",
    "build_readonly_uri",
    "compute_file_sha256",
    "find_sqlite_sidecars",
    "load_profile_spec",
    "open_master_readonly",
    "probe_derived_schema",
]
