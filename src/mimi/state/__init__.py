"""SQLite State DB foundation, migrations, and state transitions."""

from mimi.state.db import (
    BUSY_TIMEOUT_ENV_VAR,
    DEFAULT_BUSY_TIMEOUT_MS,
    LATEST_SCHEMA_VERSION,
    STATE_SIDECAR_SUFFIXES,
    init_state_db,
    is_busy_error,
    open_state_db,
    quarantine_state_db,
)
from mimi.state.transitions import (
    ALLOWED_PRESENCE_TRANSITIONS,
    ALLOWED_WORKFLOW_TRANSITIONS,
    PRESENCE_STATES,
    WORKFLOW_STATES,
    create_revision,
    record_state_event,
    transition_entry_presence,
    transition_work_state,
)

__all__ = [
    "ALLOWED_PRESENCE_TRANSITIONS",
    "ALLOWED_WORKFLOW_TRANSITIONS",
    "BUSY_TIMEOUT_ENV_VAR",
    "DEFAULT_BUSY_TIMEOUT_MS",
    "LATEST_SCHEMA_VERSION",
    "PRESENCE_STATES",
    "STATE_SIDECAR_SUFFIXES",
    "WORKFLOW_STATES",
    "create_revision",
    "init_state_db",
    "is_busy_error",
    "open_state_db",
    "quarantine_state_db",
    "record_state_event",
    "transition_entry_presence",
    "transition_work_state",
]
