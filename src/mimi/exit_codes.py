"""Contractual CLI exit codes and typed exception hierarchy (RFC-0001 §5.2)."""

from __future__ import annotations

from enum import IntEnum
from typing import Any


class ExitCode(IntEnum):
    """Stable machine-consumable exit codes for Mimi CLI and Kyouka subprocesses."""

    OK = 0
    INTERNAL_ERROR = 1
    CLI_USAGE_ERROR = 2
    MASTER_DB_ERROR = 3
    SCHEMA_DRIFT_OR_MASS_REMOVAL = 4
    GLOBAL_COLLISION_BLOCKED = 5
    CORRUPT_STATE_OR_CONFIG = 6
    VALIDATION_OR_CODEC_BLOCKED = 7
    STATE_DB_BUSY = 8


class MimiError(Exception):
    """Base structured exception mapped to a contractual exit code and error code."""

    exit_code: ExitCode = ExitCode.INTERNAL_ERROR
    error_code: str = "INTERNAL_ERROR"

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        exit_code: ExitCode | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        if error_code is not None:
            self.error_code = error_code
        if exit_code is not None:
            self.exit_code = exit_code
        self.detail: dict[str, Any] = dict(detail) if detail is not None else {}

    def to_error_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.error_code,
            "message": str(self),
        }
        if self.detail:
            payload["detail"] = self.detail
        return payload


class CliUsageError(MimiError):
    exit_code = ExitCode.CLI_USAGE_ERROR
    error_code = "CLI_USAGE_ERROR"


class IllegalStateTransitionError(CliUsageError):
    exit_code = ExitCode.CLI_USAGE_ERROR
    error_code = "ILLEGAL_STATE_TRANSITION"


class PathSafetyError(MimiError):
    exit_code = ExitCode.MASTER_DB_ERROR
    error_code = "PATH_SAFETY_ERROR"


class MasterReadOnlyError(MimiError):
    exit_code = ExitCode.MASTER_DB_ERROR
    error_code = "MASTER_DB_ERROR"


class SchemaDriftError(MimiError):
    exit_code = ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    error_code = "SCHEMA_DRIFT_BLOCKED"


class MassRemovalError(MimiError):
    exit_code = ExitCode.SCHEMA_DRIFT_OR_MASS_REMOVAL
    error_code = "MASS_REMOVAL_BREAKER_TRIPPED"


class GlobalCollisionError(MimiError):
    exit_code = ExitCode.GLOBAL_COLLISION_BLOCKED
    error_code = "GLOBAL_COLLISION_BLOCKED"


class CorruptConfigError(MimiError):
    exit_code = ExitCode.CORRUPT_STATE_OR_CONFIG
    error_code = "CORRUPT_CONFIG"


class CorruptStateDBError(MimiError):
    exit_code = ExitCode.CORRUPT_STATE_OR_CONFIG
    error_code = "CORRUPT_STATE_DB"


class XuatCodecError(MimiError):
    exit_code = ExitCode.VALIDATION_OR_CODEC_BLOCKED
    error_code = "XUAT_CODEC_BLOCKED"


class WorkflowValidationError(MimiError):
    """Structured Exit 7 for Stage 4 workflow validation failures."""

    exit_code = ExitCode.VALIDATION_OR_CODEC_BLOCKED
    error_code = "WORKFLOW_VALIDATION_FAILED"

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        detail: dict[str, Any] | None = None,
        summary: dict[str, Any] | None = None,
        warnings: list[dict[str, Any]] | None = None,
        artifacts: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, error_code=error_code, detail=detail)
        self.summary = dict(summary or {})
        self.warnings = list(warnings or [])
        self.artifacts = dict(artifacts or {})


class StateDBMissingError(MimiError):
    exit_code = ExitCode.CLI_USAGE_ERROR
    error_code = "STATE_DB_NOT_FOUND"


class StateDBBusyError(MimiError):
    exit_code = ExitCode.STATE_DB_BUSY
    error_code = "STATE_DB_BUSY"
