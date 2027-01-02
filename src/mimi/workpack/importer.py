"""Strict, anti-drift response importer for JSON and Markdown Web AI / Agent translation outputs."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from mimi.config import NewlineStripConfig, ValidationConfig, collapse_rhs_newlines
from mimi.db.readonly_snapshot import (
    inspect_latest_workspace_snapshot,
    require_workspace_snapshot_profile,
)
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.text_utils import sha256_text
from mimi.glossary.assignment import Assignment
from mimi.glossary.catalog import GlossaryV4Error
from mimi.glossary.contexts import is_literal_name_field, resolve_entry_context
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.ops.isolation import conflict_fingerprint, effective_key_rank, record_isolation_case
from mimi.ops.protocol import (
    detect_batch_collapse,
    detect_wire_echo_leak,
    response_digest,
    validate_isolation,
    verify_collapse_windows,
)
from mimi.workpack.materialize import parse_v4_name_entry_meta
from mimi.workpack.warning_review import delete_warning_ack
from mimi.xuat.boss_desc import format_boss_description_en, is_boss_description_group
from mimi.xuat.codec import escape_xuat_field, unescape_xuat_field
from mimi.xuat.lookup_forms import compute_four_forms, effective_ksha

from .binding import (
    BINDING_SCHEMA_VERSION,
    compute_binding_sha256,
    compute_prior_en_sha256,
    is_sha256_hex,
    load_workpack_binding,
    parse_json_unique_object,
    supported_matcher_version,
)
from .validator import (
    ValidationFinding,
    auto_fix_v4_avoid_en,
    normalize_latin_middot_en,
    validate_translation,
)

MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB
_FENCED_JSON_RE = re.compile(
    r"^[ \t]*```(?:json)?[ \t]*\r?\n([\s\S]*?)^[ \t]*```[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_ANY_FENCED_BLOCK_RE = re.compile(
    r"^[ \t]*```[^\r\n]*\r?\n[\s\S]*?^[ \t]*```[ \t]*$",
    re.MULTILINE,
)


@dataclass(slots=True)
class ImportResult:
    files_processed: int
    entries_imported: int
    entries_passed: int
    entries_flagged: int
    entries_skipped_unknown: int
    parse_errors: list[str] = field(default_factory=list)
    partial_packs: int = 0
    rejected_packs: int = 0
    drift_rejections: list[str] = field(default_factory=list)
    entries_soft_flagged: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_processed": self.files_processed,
            "entries_imported": self.entries_imported,
            "entries_passed": self.entries_passed,
            "entries_flagged": self.entries_flagged,
            "entries_soft_flagged": self.entries_soft_flagged,
            "entries_skipped_unknown": self.entries_skipped_unknown,
            "parse_errors": self.parse_errors,
            "partial_packs": self.partial_packs,
            "rejected_packs": self.rejected_packs,
            "drift_rejections": self.drift_rejections,
        }


@dataclass(slots=True)
class _PreparedTarget:
    rep_eid: str
    entry_dict: dict[str, Any]
    expected_source_sha: str
    en_text: str


@dataclass(slots=True)
class _ReadyPack:
    resp_file: Path
    wp_id: str
    complete: bool
    targets: list[_PreparedTarget]
    target_entry_ids: set[str]
    prior_partial_receipt: dict[str, Any] | None = None
    local_assignment: Assignment | None = None


def _shared_key(row, policy):
    mode = row["export_mode"]
    return mode, row["decoded_jp"] if mode == "template_regex" else effective_ksha(row, policy)


def _reserved_conflicts(conn, pack, dispatch, policy, siblings):
    """Only the host ledger can authorize a replacement, never a worker hint."""
    if not dispatch:
        return {}
    groups = defaultdict(list)
    for target in pack.targets:
        groups[target.rep_eid].append(target.entry_dict)
    authorized = {}
    for rep, rows in groups.items():
        bindings = {}
        for row in rows:
            eid = row["entry_id"]
            for case in conn.execute("""
                SELECT source_sha256, dependencies_json FROM isolation_ledger
                WHERE target_type='ordinary' AND target_id=? AND state='RESERVED'
                  AND reserved_dispatch_id=? AND reason_code='CONFLICT_UNRESOLVABLE'
            """, (eid, dispatch)):
                binding = json.loads(case["dependencies_json"])
                if binding.get("pack") != pack.wp_id or case["source_sha256"] != row["source_sha256"]:
                    raise ValueError("Conflict reservation drift")
                bindings[eid] = binding
        if not bindings:
            continue
        keys = set()
        for row in rows:
            eid = row["entry_id"]
            binding = bindings.get(eid, {})
            prior = conflict_fingerprint(dict(row, en_text=row["tl_en_text"]))
            if (effective_key_rank(row) != 4 or not row["tl_origin"].startswith("worker_")
                    or binding.get("prior") != prior or binding.get("count") != len(rows)):
                raise ValueError("Conflict group or prior translation changed during retry")
            keys.add(_shared_key(row, policy))
        if len(keys) != 1 or len(rows) < 2 or siblings[next(iter(keys))] != bindings.keys():
            raise ValueError("Invalid conflict group membership")
        authorized[rep] = bindings.keys()
    return authorized


def _validate_prior_partial_receipt(raw_value: str, *, context: dict[str, Any]) -> dict[str, Any]:
    """Validate an existing partial ops receipt before allowing incremental or final import."""
    doc = parse_json_unique_object(raw_value, context="ops_partial_receipt")
    if (
        doc.get("partial") is not True
        or doc.get("manifest_sha256") != context.get("manifest_sha256")
        or doc.get("binding_sha256") != context.get("binding_sha256")
        or doc.get("linked_sha256") != context.get("linked_sha256")
        or doc.get("worker_id") != context.get("worker_id")
        or not isinstance(doc.get("targets"), dict)
        or not isinstance(doc.get("target_states"), dict)
    ):
        raise ValueError("Committed partial receipt disagrees with frozen dispatch contract")
    for tid, st in doc["target_states"].items():
        if (
            type(tid) is not str
            or not tid
            or not isinstance(st, dict)
            or type(st.get("status")) is not str
            or not st["status"]
            or type(st.get("origin")) is not str
            or not st["origin"]
            or type(st.get("en_sha256")) is not str
            or not st["en_sha256"]
        ):
            raise ValueError("Committed partial receipt has malformed target_states")
    return doc


def _check_utf8_encodable(text: str, *, label: str) -> None:
    try:
        text.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} contains unpaired surrogates or non-UTF-8 characters") from exc


def extract_json_payload(raw_text: str) -> dict[str, Any] | list[Any]:
    """Parse raw JSON or a single fenced JSON Markdown block (rejects loose prose & multi-fence)."""
    raw_bytes = raw_text.encode("utf-8", errors="surrogatepass")
    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        raise ValueError(f"Response exceeds maximum size ({MAX_RESPONSE_BYTES} bytes)")
    _check_utf8_encodable(raw_text, label="Response text")

    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("Empty response file")

    # 1. Try direct raw JSON first (strict unique keys).
    try:
        parsed = parse_json_unique_object(stripped, context="response JSON")
    except ValueError as direct_exc:
        if stripped.startswith(("{", "[")) and "Duplicate JSON object key" in str(direct_exc):
            raise
        parsed = None

    if parsed is not None:
        if not isinstance(parsed, (dict, list)):
            raise ValueError("Unsupported JSON payload root type (expected object or array)")
        return parsed

    # 2. Require strictly ONE fenced Markdown block (no loose outer {}/[] prose slicing).
    all_blocks = _ANY_FENCED_BLOCK_RE.findall(raw_text)
    json_blocks = _FENCED_JSON_RE.findall(raw_text)
    if len(all_blocks) != 1 or len(json_blocks) != 1:
        raise ValueError(
            f"Expected raw JSON or exactly one fenced JSON code block (found {len(all_blocks)} fenced block(s))"
        )
    parsed = parse_json_unique_object(json_blocks[0].strip(), context="fenced response JSON")
    if not isinstance(parsed, (dict, list)):
        raise ValueError("Unsupported JSON payload root type (expected object or array)")
    return parsed


def _normalize_response_items(
    payload: dict[str, Any] | list[Any],
    default_workpack_id: str,
    *,
    is_v3: bool = False,
    allow_empty: bool = False,
) -> tuple[str, str | None, list[tuple[str, str]]]:
    """Validate response structure strictly and return (workpack_id, binding_sha256, [(entry_id, en)])."""
    binding_sha: str | None = None
    wp_id = default_workpack_id

    if isinstance(payload, dict):
        if "binding_sha256" in payload and payload["binding_sha256"] is not None:
            raw_bsha = payload["binding_sha256"]
            if not is_sha256_hex(raw_bsha):
                raise ValueError(f"Invalid binding_sha256 (expected 64-hex lowercase string): {raw_bsha!r}")
            binding_sha = raw_bsha

        if is_v3:
            raw_wp = payload.get("workpack_id")
            if type(raw_wp) is not str or not raw_wp.strip():
                raise ValueError("v3 response requires non-empty string 'workpack_id'")
            wp_id = raw_wp.strip()
            if binding_sha is None:
                raise ValueError("v3 response requires exact 64-hex 'binding_sha256'")
            if "entries" in payload:
                raise ValueError("v3 response must use 'translations' list, not 'entries'")
            if "translations" not in payload or not isinstance(payload["translations"], list):
                raise ValueError("v3 response requires a 'translations' list")
            items: list[Any] = payload["translations"]
        else:
            if "workpack_id" in payload and payload["workpack_id"] is not None:
                raw_wp = payload["workpack_id"]
                if type(raw_wp) is not str or not raw_wp.strip():
                    raise ValueError("'workpack_id' must be a non-empty string")
                wp_id = raw_wp.strip()
            has_tl = "translations" in payload
            has_ent = "entries" in payload
            if has_tl and has_ent:
                raise ValueError("Ambiguous response container: both 'translations' and 'entries' present")
            if has_tl:
                if not isinstance(payload["translations"], list):
                    raise ValueError("'translations' must be a JSON list")
                items = payload["translations"]
            elif has_ent:
                if not isinstance(payload["entries"], list):
                    raise ValueError("'entries' must be a JSON list")
                items = payload["entries"]
            else:
                # Shorthand {entry_id: en_text} mapping for v2 only — strict string typing.
                pairs_map: list[tuple[str, str]] = []
                seen_ids: set[str] = set()
                for k, v in payload.items():
                    if k in ("workpack_id", "binding_sha256"):
                        continue
                    if type(k) is not str or not k.strip():
                        raise ValueError(f"Invalid entry_id key in shorthand mapping: {k!r}")
                    if type(v) is not str:
                        raise ValueError(
                            f"Translation value for entry_id={k!r} must be a string, got {type(v).__name__}"
                        )
                    _check_utf8_encodable(v, label=f"translation[{k}]")
                    eid = k.strip()
                    if eid in seen_ids:
                        raise ValueError(f"Duplicate entry_id in response: {eid!r}")
                    seen_ids.add(eid)
                    pairs_map.append((eid, v))
                if not pairs_map:
                    raise ValueError("Response contains zero translations")
                return wp_id, binding_sha, pairs_map
    elif isinstance(payload, list):
        if is_v3:
            raise ValueError("v3 response root must be a JSON object with 'workpack_id', 'binding_sha256', and 'translations'")
        items = payload
    else:
        raise ValueError("Unsupported JSON payload root type")

    pairs: list[tuple[str, str]] = []
    seen_eids: set[str] = set()
    for idx, obj in enumerate(items):
        if not isinstance(obj, dict):
            raise ValueError(f"Translation item at index {idx} must be a JSON object, got {type(obj).__name__}")
        raw_eid = obj.get("entry_id")
        if type(raw_eid) is not str or not raw_eid.strip():
            raise ValueError(f"Translation item at index {idx} missing non-empty string 'entry_id'")
        eid = raw_eid.strip()
        if eid in seen_eids:
            raise ValueError(f"Duplicate entry_id in response: {eid!r}")
        seen_eids.add(eid)

        has_en = "en" in obj
        has_tr = "translation" in obj
        if has_en and has_tr:
            raise ValueError(f"Ambiguous fields for entry_id={eid!r}: both 'en' and 'translation' present")
        if has_en:
            en_val = obj["en"]
        elif has_tr:
            en_val = obj["translation"]
        else:
            raise ValueError(f"Translation item for entry_id={eid!r} missing string 'en'")
        if type(en_val) is not str:
            raise ValueError(
                f"Translation value for entry_id={eid!r} must be a string, got {type(en_val).__name__}"
            )
        _check_utf8_encodable(en_val, label=f"translation[{eid}]")
        pairs.append((eid, en_val))

    if not pairs and not allow_empty:
        raise ValueError("Response contains zero translations")
    return wp_id, binding_sha, pairs


def import_responses(
    *,
    store: WorkspaceStore,
    responses_dir: Path,
    glossary: ActiveGlossaryV4,
    val_config: ValidationConfig,
    newline_strip: NewlineStripConfig | None = None,
    origin: str = "web_ai",
    promote_clean: bool = False,
    expected_packs: AbstractSet[str] | None = None,
    require_complete_packs: bool = False,
    ops_receipts: dict[str, dict[str, Any]] | None = None,
    ops_partial_receipts: dict[str, dict[str, Any]] | None = None,
    allow_ops_promote: bool = False,
    assignments_dir: Path | None = None,
    reports_dir: Path | None = None,
) -> ImportResult:
    """Import .json/.md responses with strict pre-write anti-drift, local Assignment.finish(), and fix_name()."""
    if ops_receipts is not None and ops_partial_receipts is not None:
        raise ValueError("ops_receipts and ops_partial_receipts are mutually exclusive")
    if ops_receipts is not None and (
        expected_packs is None or set(ops_receipts) != expected_packs
        or not require_complete_packs or (promote_clean and not allow_ops_promote)
    ):
        raise ValueError("Dispatch receipts require exact pack membership and draft-only strict import")
    if ops_partial_receipts is not None and (
        expected_packs is None or set(ops_partial_receipts) != expected_packs
        or require_complete_packs or (promote_clean and not allow_ops_promote)
    ):
        raise ValueError("Partial dispatch receipts require exact pack membership and require_complete_packs=False")
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    active_ops_receipts = ops_receipts if ops_receipts is not None else ops_partial_receipts
    if not isinstance(glossary, ActiveGlossaryV4):
        raise TypeError(f"glossary must be ActiveGlossaryV4, got {type(glossary).__name__}")
    active_profile = glossary.profile

    if type(origin) is not str or not origin.strip() or origin.strip().lower() == "human":
        raise ValueError(
            f"Invalid import origin={origin!r}: external response imports must use a non-empty non-'human' origin"
        )
    clean_origin = origin.strip()

    require_workspace_snapshot_profile(
        store,
        expected_profile=active_profile,
        operation="import_responses",
        expected_glossary_sha256=glossary.tree_sha256,
        require_snapshot=True,
    )

    if not responses_dir.is_dir():
        return ImportResult(0, 0, 0, 0, 0, [f"Responses directory not found: {responses_dir}"])

    files = sorted(
        p for p in responses_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".json", ".md")
    )
    if not files:
        if expected_packs:
            return ImportResult(
                0,
                0,
                0,
                0,
                0,
                [f"Missing responses for {len(expected_packs)} expected workpack(s): {sorted(expected_packs)}"],
            )
        return ImportResult(0, 0, 0, 0, 0, [])

    now = utc_now_iso()
    files_processed = 0
    entries_imported = 0
    entries_passed = 0
    entries_flagged = 0
    entries_soft_flagged = 0
    entries_skipped_unknown = 0
    parse_errors: list[str] = []
    drift_rejections: list[str] = []
    partial_packs = 0
    rejected_packs = 0

    def _reject(msg: str, *, is_drift: bool = False) -> None:
        nonlocal rejected_packs
        parse_errors.append(msg)
        if is_drift:
            drift_rejections.append(msg)
        rejected_packs += 1

    # Phase 1: Parse & group ALL response files BEFORE any DB writes.
    parsed_by_wp: dict[str, list[tuple[Path, str | None, list[tuple[str, str]]]]] = defaultdict(list)
    defects = {}
    windows = {}
    submissions = {}
    for resp_file in files:
        try:
            if resp_file.stat().st_size > MAX_RESPONSE_BYTES:
                raise ValueError(f"Response file exceeds maximum size ({MAX_RESPONSE_BYTES} bytes)")
            v2 = False
            if active_ops_receipts is None:
                raw_text = resp_file.read_text(encoding="utf-8-sig")
            else:
                raw_bytes = resp_file.read_bytes()
                raw_text = raw_bytes.decode("utf-8")
                strict_obj = parse_json_unique_object(raw_text)
                context = active_ops_receipts[strict_obj["workpack_id"]]
                v2 = context.get("version", 1) == 2 and context.get("mode", "agent") == "agent"
                if (sha256(raw_bytes).hexdigest() != context["raw_sha256"]
                        or response_digest(strict_obj) != context["canonical_sha256"]):
                    raise ValueError("Dispatch response digest changed before import")
            payload = strict_obj if active_ops_receipts is not None else extract_json_payload(raw_text)
            if v2:
                if (payload.get("protocol_version") != 2 or not isinstance(payload.get("isolated"), list)
                        or assignments_dir is None or not context.get("assignment_sha256")
                        or payload.get("binding_sha256") != context["binding_sha256"]):
                    raise ValueError("Incomplete v2 dispatch binding or dispositions")
            elif isinstance(payload, dict) and ("isolated" in payload or "window_collapse" in payload
                                               or payload.get("protocol_version", 1) != 1):
                raise ValueError("Worker isolation requires a v2 agent dispatch")
            wp_id, resp_binding_sha, pairs = _normalize_response_items(
                payload, resp_file.stem, is_v3=True, allow_empty=v2
            )
            submissions[wp_id] = context["canonical_sha256"] if active_ops_receipts else sha256(raw_text.encode()).hexdigest()
            if v2:
                seen = {eid for eid, _ in pairs}
                if any({"hold", "isolated"} & row.keys() for row in payload["translations"]):
                    raise ValueError("Overlapping v2 dispositions")
                for item in payload["isolated"]:
                    eid = item["entry_id"]
                    if type(eid) is not str or not eid or eid in seen or "en" in item or "hold" in item:
                        raise ValueError("Invalid or duplicate isolation disposition")
                    seen.add(eid)
                    evidence = {k: v for k, v in item.items() if k != "entry_id"}
                    validate_isolation(evidence, checkpoint=True)
                    defects[wp_id, eid] = evidence
                    pairs.append((eid, evidence["prior_attempt"]))
                if not pairs:
                    raise ValueError("Missing v2 dispositions")
                if "window_collapse" in payload or not context.get("host_windows"):
                    raise ValueError("Expected host-owned v2 collapse windows")
                windows[wp_id] = context["host_windows"]
        except Exception as exc:
            _reject(f"{resp_file.name}: {exc}")
            continue

        if expected_packs is not None and wp_id not in expected_packs:
            continue
        parsed_by_wp[wp_id].append((resp_file, resp_binding_sha, pairs))

    candidates: list[tuple[Path, str, str | None, list[tuple[str, str]]]] = []
    for wp_id, entries_list in sorted(parsed_by_wp.items()):
        if len(entries_list) > 1:
            names = ", ".join(p.name for p, _, _ in entries_list)
            for resp_file, _, _ in entries_list:
                _reject(f"{resp_file.name}: Multiple responses for one workpack {wp_id!r} ({names})")
            continue
        resp_file, resp_binding_sha, pairs = entries_list[0]
        candidates.append((resp_file, wp_id, resp_binding_sha, pairs))

    # Phase 2 & 3 inside single BEGIN IMMEDIATE transaction.
    with store.transaction() as conn:
        latest_snap = inspect_latest_workspace_snapshot(store)
        ready_packs: list[_ReadyPack] = []

        for resp_file, wp_id, resp_binding_sha, pairs in candidates:
            try:
                wp_row = conn.execute(
                    "SELECT workpack_id, status FROM workpacks WHERE workpack_id = ?",
                    (wp_id,),
                ).fetchone()
                if wp_row is None:
                    _reject(f"{resp_file.name}: Unknown workpack_id {wp_id!r}", is_drift=True)
                    continue
                prior_partial_receipt: dict[str, Any] | None = None
                if ops_receipts is not None:
                    context = ops_receipts[wp_id]
                    receipt_exists = conn.execute(
                        "SELECT 1 FROM meta WHERE key = ?", (context["key"],)
                    ).fetchone()
                    if receipt_exists is not None:
                        _reject(f"{wp_id}: dispatch receipt already exists", is_drift=True)
                        continue
                    p_key = context.get("partial_key")
                    if p_key:
                        p_row = conn.execute("SELECT value FROM meta WHERE key = ?", (p_key,)).fetchone()
                        if p_row is not None:
                            prior_partial_receipt = _validate_prior_partial_receipt(
                                str(p_row["value"]), context=context
                            )
                    allowed_statuses = {"OPEN", "IMPORTED"} if prior_partial_receipt is not None else {"OPEN"}
                    if str(wp_row["status"]) not in allowed_statuses:
                        _reject(f"{wp_id}: dispatch receipt or external import already exists", is_drift=True)
                        continue
                    if resp_binding_sha != context["binding_sha256"]:
                        _reject(f"{wp_id}: dispatch binding changed", is_drift=True)
                        continue
                elif ops_partial_receipts is not None:
                    context = ops_partial_receipts[wp_id]
                    full_key = context.get("full_key")
                    if full_key:
                        full_exists = conn.execute(
                            "SELECT 1 FROM meta WHERE key = ?", (full_key,)
                        ).fetchone()
                        if full_exists is not None:
                            _reject(f"{wp_id}: full dispatch receipt already exists", is_drift=True)
                            continue
                    p_row = conn.execute("SELECT value FROM meta WHERE key = ?", (context["key"],)).fetchone()
                    if p_row is not None:
                        prior_partial_receipt = _validate_prior_partial_receipt(
                            str(p_row["value"]), context=context
                        )
                    allowed_statuses = {"OPEN", "IMPORTED"} if prior_partial_receipt is not None else {"OPEN"}
                    if str(wp_row["status"]) not in allowed_statuses:
                        _reject(f"{wp_id}: workpack was imported externally", is_drift=True)
                        continue
                    if resp_binding_sha != context["binding_sha256"]:
                        _reject(f"{wp_id}: dispatch binding changed", is_drift=True)
                        continue
                if str(wp_row["status"]) == "VALIDATED":
                    _reject(
                        f"{resp_file.name}: Workpack {wp_id!r} is already VALIDATED (re-import blocked)",
                        is_drift=True,
                    )
                    continue

                item_rows = conn.execute(
                    "SELECT entry_id, source_sha256, linked_entries_json FROM workpack_items WHERE workpack_id = ?",
                    (wp_id,),
                ).fetchall()
                if not item_rows:
                    _reject(f"{resp_file.name}: Workpack {wp_id!r} has no workpack_items", is_drift=True)
                    continue

                binding = load_workpack_binding(conn, wp_id)

                # Validate immutable v4 binding metadata against live snapshot & glossary.
                if binding is None:
                    _reject(
                        f"{resp_file.name}: v4 workpack {wp_id!r} is missing immutable binding record",
                        is_drift=True,
                    )
                    continue
                if (
                    binding.binding_schema_version != BINDING_SCHEMA_VERSION
                    or binding.profile != glossary.profile
                    or binding.contract_revision != glossary.contract_revision
                    or not supported_matcher_version(
                        binding.matcher_version,
                        frozen_v1=active_ops_receipts is not None and active_ops_receipts[wp_id].get("version") == 1,
                    )
                ):
                    _reject(
                        f"{resp_file.name}: Workpack {wp_id!r} binding profile/revision/matcher mismatch",
                        is_drift=True,
                    )
                    continue
                if binding.glossary_sha256 != glossary.tree_sha256:
                    _reject(
                        f"{resp_file.name}: Workpack {wp_id!r} glossary digest drift "
                        f"(bound={binding.glossary_sha256}, active={glossary.tree_sha256})",
                        is_drift=True,
                    )
                    continue
                if resp_binding_sha != binding.binding_sha256:
                    _reject(
                        f"{resp_file.name}: Workpack {wp_id!r} binding_sha256 mismatch "
                        f"(response={resp_binding_sha!r}, expected={binding.binding_sha256!r})",
                        is_drift=True,
                    )
                    continue
                if latest_snap is None or (
                    latest_snap.profile,
                    latest_snap.snapshot_id,
                    latest_snap.db_sha256,
                    latest_snap.glossary_sha256,
                ) != (
                    binding.profile,
                    binding.snapshot_id,
                    binding.db_sha256,
                    binding.glossary_sha256,
                ):
                    _reject(
                        f"{resp_file.name}: Workpack {wp_id!r} snapshot drift against active workspace snapshot",
                        is_drift=True,
                    )
                    continue

                # Parse workpack_items and validate linked_entries_json strictly.
                wp_items_meta: dict[str, tuple[str, list[dict[str, Any]]]] = {}
                pack_corrupt_msg: str | None = None
                total_linked_count = 0
                for r in item_rows:
                    rep_eid = str(r["entry_id"])
                    rep_sha = str(r["source_sha256"])
                    raw_linked = str(r["linked_entries_json"] or "")
                    try:
                        parsed_linked = parse_json_unique_object(
                            raw_linked, context=f"workpack_items[{wp_id}:{rep_eid}].linked_entries_json"
                        )
                    except ValueError as exc:
                        pack_corrupt_msg = f"{resp_file.name}: {exc}"
                        break
                    if not isinstance(parsed_linked, list) or not all(
                        isinstance(x, dict) for x in parsed_linked
                    ):
                        pack_corrupt_msg = (
                            f"{resp_file.name}: Malformed linked_entries_json for {wp_id}:{rep_eid}"
                        )
                        break
                    if binding is not None and not parsed_linked:
                        pack_corrupt_msg = (
                            f"{resp_file.name}: Bound workpack {wp_id}:{rep_eid} has empty linked_entries_json"
                        )
                        break
                    if not parsed_linked:
                        # Legacy pre-RT-05 workpack without linked_entries_json populated.
                        parsed_linked = [{"entry_id": rep_eid, "source_sha256": rep_sha}]
                    total_linked_count += len(parsed_linked)
                    wp_items_meta[rep_eid] = (rep_sha, parsed_linked)

                if pack_corrupt_msg is not None:
                    _reject(pack_corrupt_msg, is_drift=True)
                    continue

                if binding is not None:
                    if set(binding.representative_entry_ids) != set(wp_items_meta.keys()):
                        _reject(
                            f"{resp_file.name}: Workpack {wp_id!r} representative membership mismatch against binding",
                            is_drift=True,
                        )
                        continue
                    if binding.linked_entry_count != total_linked_count:
                        _reject(
                            f"{resp_file.name}: Workpack {wp_id!r} linked_entry_count mismatch against binding",
                            is_drift=True,
                        )
                        continue

                if active_ops_receipts is not None and compute_binding_sha256(
                    {eid: links for eid, (_, links) in wp_items_meta.items()}
                ) != active_ops_receipts[wp_id]["linked_sha256"]:
                    _reject(f"{resp_file.name}: Frozen linked metadata changed", is_drift=True)
                    continue

                # Strict response membership check (unknown or out-of-pack entry_ids rejected).
                unknown_eids = [eid for eid, _ in pairs if eid not in wp_items_meta]
                if unknown_eids:
                    entries_skipped_unknown += len(unknown_eids)
                    _reject(
                        f"{resp_file.name}: Response contains {len(unknown_eids)} out-of-pack/unknown entry_id(s): "
                        f"{unknown_eids[:5]}"
                    )
                    continue

                complete = len(pairs) == len(wp_items_meta)
                if not complete and active_ops_receipts and active_ops_receipts[wp_id].get("version") == 2:
                    raise ValueError("Incomplete v2 dispositions")
                if require_complete_packs and not complete:
                    partial_packs += 1
                    _reject(
                        f"{resp_file.name}: Partial response rejected (require_complete_packs=True; "
                        f"got {len(pairs)}/{len(wp_items_meta)} entries)"
                    )
                    continue

                # Per-item & per-linked-occurrence verification (unconditional incl. token-free replies).
                seen_targets_in_pack: set[str] = set()
                prepared_targets: list[_PreparedTarget] = []
                pack_fail_reason: tuple[str, bool] | None = None

                for rep_eid, en_text in pairs:
                    rep_sha, linked_list = wp_items_meta[rep_eid]
                    has_rep = any(
                        str(lk.get("entry_id") or "") == rep_eid
                        and str(lk.get("source_sha256") or "") == rep_sha
                        for lk in linked_list
                    )
                    if not has_rep:
                        pack_fail_reason = (
                            f"{resp_file.name}: Representative ({rep_eid}) missing from linked_entries_json",
                            True,
                        )
                        break

                    for lk in linked_list:
                        t_eid = lk.get("entry_id")
                        t_expected_sha = lk.get("source_sha256")
                        if type(t_eid) is not str or not t_eid or type(t_expected_sha) is not str or not t_expected_sha:
                            pack_fail_reason = (
                                f"{resp_file.name}: Malformed linked entry in {wp_id}:{rep_eid}",
                                True,
                            )
                            break
                        if t_eid in seen_targets_in_pack:
                            pack_fail_reason = (
                                f"{resp_file.name}: Duplicate linked target entry_id {t_eid!r} in workpack {wp_id!r}",
                                False,
                            )
                            break
                        seen_targets_in_pack.add(t_eid)

                        live_row_raw = conn.execute(
                            """
                            SELECT
                                e.*,
                                COALESCE(t.status, 'UNTRANSLATED') AS tl_status,
                                t.en_text AS tl_en_text,
                                COALESCE(t.origin, '') AS tl_origin,
                                COALESCE(t.source_sha256, '') AS tl_source_sha256
                            FROM entries e
                            LEFT JOIN translations t ON t.entry_id = e.entry_id
                            WHERE e.entry_id = ?
                            """,
                            (t_eid,),
                        ).fetchone()
                        if live_row_raw is None:
                            pack_fail_reason = (
                                f"{resp_file.name}: Target entry_id {t_eid!r} no longer exists in DB",
                                True,
                            )
                            break
                        live_row = dict(live_row_raw)
                        if str(live_row["presence_status"]) != "ACTIVE":
                            pack_fail_reason = (
                                f"{resp_file.name}: Target entry_id {t_eid!r} is not ACTIVE "
                                f"(presence_status={live_row['presence_status']!r})",
                                True,
                            )
                            break
                        if (
                            str(live_row["source_sha256"]) != t_expected_sha
                            or sha256_text(str(live_row["decoded_jp"])) != t_expected_sha
                        ):
                            pack_fail_reason = (
                                f"{resp_file.name}: Source drift detected for entry_id={t_eid!r}",
                                True,
                            )
                            break
                        live_status = str(live_row["tl_status"])
                        live_origin = str(live_row["tl_origin"])
                        preserved = effective_key_rank(live_row) <= 4
                        live_en = str(live_row["tl_en_text"] or "")
                        partial_t_states = (
                            prior_partial_receipt["target_states"]
                            if prior_partial_receipt is not None
                            else {}
                        )
                        if preserved:
                            pass  # Current independent resolution supersedes the frozen TL baseline only.
                        elif t_eid in partial_t_states:
                            p_st = partial_t_states[t_eid]
                            live_prior_en_sha = compute_prior_en_sha256(live_row["tl_en_text"])
                            if (
                                p_st["en_sha256"] != live_prior_en_sha
                                or p_st["status"] != live_status
                                or p_st["origin"] != live_origin
                            ):
                                pack_fail_reason = (
                                    f"{resp_file.name}: Partial translation baseline drift for entry_id={t_eid!r} "
                                    f"(partial status={p_st['status']!r}/origin={p_st['origin']!r}, "
                                    f"live status={live_status!r}/origin={live_origin!r})",
                                    True,
                                )
                                break
                        elif "prior_en_sha256" in lk:
                            exp_prior_en_sha = lk.get("prior_en_sha256")
                            exp_prior_status = lk.get("prior_status")
                            exp_prior_origin = lk.get("prior_origin")
                            live_prior_en_sha = compute_prior_en_sha256(live_row["tl_en_text"])
                            if (
                                exp_prior_en_sha != live_prior_en_sha
                                or exp_prior_status != live_status
                                or exp_prior_origin != live_origin
                            ):
                                pack_fail_reason = (
                                    f"{resp_file.name}: Prior translation baseline drift for entry_id={t_eid!r} "
                                    f"(bound status={exp_prior_status!r}/origin={exp_prior_origin!r}, "
                                    f"live status={live_status!r}/origin={live_origin!r})",
                                    True,
                                )
                                break
                        else:
                            # Legacy pre-RT-05 v2 pack: only permit empty slot or identical repeat text.
                            if live_en and live_en != en_text.strip():
                                pack_fail_reason = (
                                    f"{resp_file.name}: Legacy workpack cannot overwrite differing "
                                    f"existing translation for entry_id={t_eid!r}",
                                    True,
                                )
                                break

                        if "context_sha256" in lk:
                            live_ctx_sha = sha256_text(str(live_row["context_json"]))
                            if lk.get("context_sha256") != live_ctx_sha:
                                pack_fail_reason = (
                                    f"{resp_file.name}: Context drift detected for entry_id={t_eid!r}",
                                    True,
                                )
                                break

                        if "last_snapshot_id" in lk and lk["last_snapshot_id"] is not None:
                            if type(lk["last_snapshot_id"]) is not int or live_row.get("last_snapshot_id") != lk["last_snapshot_id"]:
                                pack_fail_reason = (
                                    f"{resp_file.name}: Snapshot ID drift on entry_id={t_eid!r}",
                                    True,
                                )
                                break

                        v4_name_meta = parse_v4_name_entry_meta(live_row)
                        if v4_name_meta is not None and v4_name_meta.reserved_from_llm_workpack:
                            pack_fail_reason = (
                                f"{resp_file.name}: Target entry_id={t_eid!r} is reserved from v4 LLM workpacks",
                                True,
                            )
                            break
                        live_gctx = resolve_entry_context(
                            str(live_row["source_table"]),
                            str(live_row["field_path"]),
                            str(live_row["category"]),
                        )
                        if lk.get("glossary_context") != live_gctx:
                            pack_fail_reason = (
                                f"{resp_file.name}: Glossary context drift on entry_id={t_eid!r}",
                                True,
                            )
                            break

                        prepared_targets.append(
                            _PreparedTarget(
                                rep_eid=rep_eid,
                                entry_dict=live_row,
                                expected_source_sha=t_expected_sha,
                                en_text=en_text,
                            )
                        )

                    if pack_fail_reason is not None:
                        break

                if pack_fail_reason is not None:
                    _reject(pack_fail_reason[0], is_drift=pack_fail_reason[1])
                    continue

                # Fail-closed local Assignment verification when dispatched with assignments_dir.
                local_assignment: Assignment | None = None
                if assignments_dir is not None:
                    assn_root = assignments_dir.resolve()
                    assn_path = assignments_dir / f"{wp_id}.assignment.json"
                    if (
                        assn_path.is_symlink()
                        or not assn_path.resolve().is_relative_to(assn_root)
                        or not assn_path.is_file()
                    ):
                        _reject(
                            f"{resp_file.name}: Missing or unsafe local Assignment ledger for workpack {wp_id!r}",
                            is_drift=True,
                        )
                        continue
                    assn_bytes = assn_path.read_bytes()
                    expected_assn_sha = (
                        active_ops_receipts[wp_id].get("assignment_sha256")
                        if active_ops_receipts is not None
                        else None
                    )
                    if expected_assn_sha and sha256(assn_bytes).hexdigest() != expected_assn_sha:
                        _reject(
                            f"{resp_file.name}: Local Assignment digest mismatch for workpack {wp_id!r}",
                            is_drift=True,
                        )
                        continue
                    try:
                        assn_state = parse_json_unique_object(
                            assn_bytes.decode("utf-8"), context=f"assignment[{wp_id}]"
                        )
                        local_assignment = Assignment.from_local_state(
                            assn_state,
                            root=glossary.active_dir,
                            rule_view_data=glossary.rule_view_data,
                            expected_glossary_sha256=glossary.tree_sha256,
                            expected_db_sha256=binding.db_sha256,
                            expected_resolved_units_sha256=binding.resolved_units_sha256,
                            expected_binding_sha256=binding.binding_sha256,
                            verify_canonical=True,
                        )
                    except (UnicodeDecodeError, ValueError, GlossaryV4Error) as exc:
                        _reject(
                            f"{resp_file.name}: Invalid or tampered local Assignment for {wp_id!r}: {exc}",
                            is_drift=True,
                        )
                        continue

                    assn_mismatch: str | None = None
                    # Recompute from verified source bytes, bypassing the DB's cached key.
                    keys = {
                        row["entry_id"]: effective_ksha(dict(row, key_collapsed_sha=""), nl_cfg)
                        for row in (t.entry_dict for t in prepared_targets)
                    }
                    for tgt in prepared_targets:
                        eid = str(tgt.entry_dict["entry_id"])
                        if keys.get(tgt.rep_eid) != keys[eid]:
                            assn_mismatch = f"{resp_file.name}: Linked effective key drift for {eid!r}"
                            break
                        if tgt.rep_eid != eid:
                            continue
                        expected_xuat_key = escape_xuat_field(str(tgt.entry_dict["decoded_jp"]), is_key=True)
                        if expected_xuat_key.startswith(("r:", "sr:")):
                            continue
                        orig = local_assignment.original.get(tgt.rep_eid)
                        if orig is None or orig[0] != expected_xuat_key:
                            assn_mismatch = (
                                f"{resp_file.name}: Local Assignment missing or mismatched source for "
                                f"entry_id={tgt.rep_eid!r} in workpack {wp_id!r}"
                            )
                            break
                    if assn_mismatch is not None:
                        _reject(assn_mismatch, is_drift=True)
                        continue

                ready_packs.append(
                    _ReadyPack(
                        resp_file=resp_file,
                        wp_id=wp_id,
                        complete=complete,
                        targets=prepared_targets,
                        target_entry_ids=seen_targets_in_pack,
                        prior_partial_receipt=prior_partial_receipt,
                        local_assignment=local_assignment,
                    )
                )
            except GlossaryV4Error as exc:
                _reject(f"{resp_file.name}: {exc}", is_drift=True)
            except ValueError as exc:
                _reject(f"{resp_file.name}: {exc}")

        # Cross-pack target entry_id collision pass: reject ALL packs touching any overlapping target.
        target_owners: dict[str, list[str]] = defaultdict(list)
        for pack in ready_packs:
            for t_eid in pack.target_entry_ids:
                target_owners[t_eid].append(pack.wp_id)
        colliding_wp_ids: set[str] = set()
        for _t_eid, owners in target_owners.items():
            if len(owners) > 1:
                colliding_wp_ids.update(owners)
        if colliding_wp_ids:
            filtered_packs: list[_ReadyPack] = []
            for pack in ready_packs:
                if pack.wp_id in colliding_wp_ids:
                    _reject(
                        f"{pack.resp_file.name}: Cross-pack target entry_id collision for workpack {pack.wp_id!r}"
                    )
                else:
                    filtered_packs.append(pack)
            ready_packs = filtered_packs

        # Missing expected_packs check.
        if expected_packs is not None:
            ready_ids = {p.wp_id for p in ready_packs}
            missing = sorted(expected_packs - ready_ids)
            if missing:
                parse_errors.append(
                    f"Missing or rejected responses for {len(missing)} expected workpack(s): {missing}"
                )

        # Whole-batch all-or-nothing gate for require_complete_packs=True (ZERO DB writes on any error).
        if require_complete_packs and (parse_errors or partial_packs > 0):
            return ImportResult(
                files_processed=0,
                entries_imported=0,
                entries_passed=0,
                entries_flagged=0,
                entries_skipped_unknown=entries_skipped_unknown,
                parse_errors=parse_errors,
                partial_packs=partial_packs,
                rejected_packs=rejected_packs,
                drift_rejections=drift_rejections,
            )

        # Phase 3: Apply ready packs using local Assignment.finish() + standalone literal fix_name().
        v4_engine = GlossaryPlaceholderEngine(glossary.rule_view_data)
        review_queue_items: list[dict[str, Any]] = []
        fix_name_logs: list[dict[str, Any]] = []

        # Precompute group-atomic boss-description eligibility across ALL active DB siblings
        # sharing each touched key_collapsed_sha so mixed boss+non-boss keys never diverge.
        touched_keys = {_shared_key(tgt.entry_dict, nl_cfg) for pack in ready_packs for tgt in pack.targets}
        siblings = defaultdict(set)
        accepted = defaultdict(dict)
        touched_kshas = sorted(
            {key for mode, key in touched_keys if mode == "literal"} | {
                str(tgt.entry_dict.get("key_collapsed_sha") or "")
                or compute_four_forms(str(tgt.entry_dict["decoded_jp"])).trimmed_collapsed_sha
                for pack in ready_packs
                for tgt in pack.targets
            }
        )
        active_siblings_by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for start in range(0, len(touched_kshas), 500):
            chunk = touched_kshas[start : start + 500]
            ph = ",".join("?" for _ in chunk)
            # A stripped LHS can match another field with a different raw key.
            extra = ""
            if not start and nl_cfg.enabled and nl_cfg.lhs_fields:
                fields = ",".join("?" for _ in nl_cfg.lhs_fields)
                extra = f""" OR ((instr(e.decoded_jp, char(10)) OR instr(e.decoded_jp, char(13)))
                                AND e.source_table || '.' || e.field_path IN ({fields}))"""
                chunk.extend(nl_cfg.lhs_fields)
            for srow in conn.execute(
                f"""SELECT e.source_table, e.field_path, e.context_json, e.key_collapsed_sha,
                           e.entry_id, e.export_mode, e.decoded_jp, t.en_text, t.status, t.origin,
                           e.source_sha256, t.source_sha256 AS tl_source_sha256
                    FROM entries e LEFT JOIN translations t USING(entry_id)
                    WHERE e.presence_status='ACTIVE' AND (e.key_collapsed_sha IN ({ph}){extra})""", chunk,
            ):
                sibling = dict(srow)
                key = _shared_key(sibling, nl_cfg)
                if key not in touched_keys or sibling["entry_id"] in siblings[key]:
                    continue
                siblings[key].add(sibling["entry_id"])
                if effective_key_rank(sibling) <= 4:
                    accepted[key][sibling["entry_id"]] = sibling["en_text"]
                active_siblings_by_ksha[str(srow["key_collapsed_sha"])].append(sibling)
        boss_group_by_ksha: dict[str, bool] = {
            ksha: is_boss_description_group(rows_for_k, newline_strip=nl_cfg)
            for ksha, rows_for_k in active_siblings_by_ksha.items()
        }
        # Precompute canonical resolved unit display names (JP -> {EN}) so seasonal
        # variants like 'ペコリーヌ（サマー）' -> 'Pecorine (Summer)' are recognized cleanly
        # without triggering false-positive bare fix_name 'ambiguous or unknown name' flags.
        resolved_display_by_jp: dict[str, set[str]] = defaultdict(set)
        if glossary.resolved_units is not None:
            for uinfo in (glossary.resolved_units.units or {}).values():
                if isinstance(uinfo, dict) and uinfo.get("name") and uinfo.get("display"):
                    resolved_display_by_jp[str(uinfo["name"]).strip()].add(str(uinfo["display"]).strip())

        for pack in ready_packs:
            files_processed += 1
            if not pack.complete:
                partial_packs += 1
            all_clean = True
            outcomes: dict[str, str] = {}
            target_states: dict[str, dict[str, str]] = {}

            # Local Assignment was verified fail-closed in Phase 2 when assignments_dir is provided.
            local_assignment = pack.local_assignment

            reps = {
                tgt.rep_eid: (tgt.rep_eid, str(tgt.entry_dict["decoded_jp"]), tgt.en_text)
                for tgt in pack.targets if tgt.rep_eid == tgt.entry_dict["entry_id"]
            }
            ctx = (active_ops_receipts or {}).get(pack.wp_id, {})
            dispatch = ctx.get("dispatch_id") or (ctx.get("key", "") + "::").split(":")[2]
            conflicts = _reserved_conflicts(conn, pack, dispatch, nl_cfg, siblings)
            staged = defaultdict(dict)
            collapsed_reps = detect_batch_collapse(reps.values())
            if pack.wp_id in windows:
                attempts = {
                    eid: (en, defects.get((pack.wp_id, eid), {}).get("truncated", False))
                    for eid, _, en in reps.values()
                }
                collapsed_reps.update(verify_collapse_windows(
                    pack.wp_id, windows[pack.wp_id], attempts,
                    sources={eid: jp for eid, jp, _ in reps.values()},
                ))
            for tgt in pack.targets:
                target_eid = str(tgt.entry_dict["entry_id"])
                tbl = str(tgt.entry_dict["source_table"])
                fld = str(tgt.entry_dict["field_path"])
                decoded_jp = str(tgt.entry_dict["decoded_jp"])
                candidate_en = tgt.en_text.strip()
                v4_finish_flags: list[str] = []
                v4_advisory_flags: list[str] = []
                fix_name_before: str | None = None

                live = dict(conn.execute("""
                    SELECT e.source_sha256, t.source_sha256 AS tl_source_sha256, t.status,
                           t.origin, t.en_text FROM entries e LEFT JOIN translations t USING(entry_id)
                    WHERE e.entry_id=?
                """, (target_eid,)).fetchone())
                if live["source_sha256"] != tgt.expected_source_sha:
                    raise ValueError("Target changed during fan-out")
                rank = effective_key_rank(live)
                reconciling = tgt.rep_eid in conflicts
                protected = rank <= 4 or live["status"] == "APPROVED" or live["origin"] in ("human", "mimi_repair")
                evidence = defects.get((pack.wp_id, tgt.rep_eid), {})
                key_sha = effective_ksha(tgt.entry_dict, nl_cfg)

                def isolate(code, detail, *, conflict=False, _rank=rank, _protected=protected,
                            _ctx=ctx, _pack=pack, _target_eid=target_eid, _tgt=tgt,
                            _key_sha=key_sha, _evidence=evidence, _outcomes=outcomes, _group=reconciling):
                    if _group:
                        return  # The entire reserved group is released below.
                    state = ("REVIEW" if conflict and _rank == 0 else "RESOLVED") if _protected else "OPEN"
                    record_isolation_case(
                        conn, dispatch_id=_ctx.get("dispatch_id") or (_ctx.get("key", "") + "::manual").split(":")[2],
                        workpack_id=_pack.wp_id, target_id=_target_eid, source_sha256=_tgt.expected_source_sha,
                        effective_key_sha=_key_sha, submission_sha256=submissions[_pack.wp_id],
                        reason_code=code, reason_detail=detail, prior_attempt=_tgt.en_text,
                        prior_attempt_sha256=_evidence.get("prior_attempt_sha256", ""),
                        truncated=_evidence.get("truncated", False), state=state,
                        dependencies={"representative": _tgt.rep_eid}, provenance={"origin": clean_origin},
                    )
                    _outcomes[_target_eid] = "INDEPENDENTLY_RESOLVED" if _protected else "ISOLATED"

                echo = detect_wire_echo_leak(decoded_jp, tgt.en_text)
                if evidence or echo:
                    isolate(evidence.get("code", "WIRE_ECHO_LEAK"), evidence.get("reason", echo))
                    entries_flagged += int(not protected)
                    all_clean &= protected
                    continue

                # 1. Local Assignment.finish() restoration & hold/flag enforcement
                if local_assignment is not None and tgt.rep_eid in local_assignment.original:
                    # finish authenticates the dispatched representative. All subsequent
                    # validation and writes still use the individual target's source.
                    xuat_key = escape_xuat_field(reps[tgt.rep_eid][1], is_key=True)
                    if nl_cfg.should_strip_rhs(tbl, fld):
                        candidate_en = collapse_rhs_newlines(candidate_en)
                    xuat_val = escape_xuat_field(candidate_en, is_key=False)
                    nl_mode = "strip_rhs" if nl_cfg.should_strip_rhs(tbl, fld) else "adaptive"
                    fres = local_assignment.finish(tgt.rep_eid, xuat_key, xuat_val, newline_mode=nl_mode)
                    if fres.status == "hold":
                        # On hold: keep original record unchanged in mimi.db (never overwrite prior good TL).
                        entries_flagged += 1
                        all_clean = False
                        isolate("ASSIGNMENT_HOLD", str(fres.hold_reason))
                        review_queue_items.append(
                            {
                                "workpack_id": pack.wp_id,
                                "entry_id": target_eid,
                                "kind": "assignment_hold",
                                "reason": fres.hold_reason,
                            }
                        )
                        continue
                    assert fres.value is not None
                    candidate_en, _ = unescape_xuat_field(fres.value)
                    # Separate non-blocking cautions (ambiguous-reference & self-ref style) from
                    # blocking soft flags so clean translations export while remaining auditable.
                    for flg in fres.flags:
                        if str(flg).startswith(("Review ambiguous reference:", "Self-reference drop")):
                            v4_advisory_flags.append(str(flg))
                        else:
                            v4_finish_flags.append(str(flg))

                # 2. Standalone literal character-name fix_name() (NEVER prose; zero AI retries)
                if is_literal_name_field(tbl, fld):
                    canonical_displays = resolved_display_by_jp.get(decoded_jp.strip())
                    if canonical_displays and candidate_en in canonical_displays:
                        pass  # Exact match to resolved Glossary v4 unit/variant display name.
                    else:
                        fixer = local_assignment or Assignment(
                            glossary.active_dir, rule_view_data=glossary.rule_view_data
                        )
                        fn_res = fixer.fix_name(target_eid, decoded_jp, candidate_en)
                        if fn_res.before is not None:
                            fix_name_before = fn_res.before
                            candidate_en = fn_res.value
                            fix_name_logs.append(
                                {
                                    "entry_id": target_eid,
                                    "source": decoded_jp,
                                    "before": fn_res.before,
                                    "after": fn_res.value,
                                    "glossary_sha256": glossary.tree_sha256,
                                    "at": now,
                                }
                            )
                        elif fn_res.flag == "ambiguous or unknown name":
                            # Unlisted NPCs, seasonal variants, or real-world full names in mixed
                            # name fields are advisory only; never trap them in DRAFT.
                            v4_advisory_flags.append(f"fix_name: {fn_res.flag}")
                        elif fn_res.flag is not None:
                            v4_finish_flags.append(f"fix_name: {fn_res.flag}")

                # 2b. Group-atomic host-side Boss Description formatting (Rev 4 alignment)
                tgt_ksha = (
                    str(tgt.entry_dict.get("key_collapsed_sha") or "")
                    or compute_four_forms(decoded_jp).trimmed_collapsed_sha
                )
                if boss_group_by_ksha.get(tgt_ksha, False):
                    candidate_en = format_boss_description_en(candidate_en)

                # 2c. Deterministic host-side script auto-fix (Latin middot + proven Gate 5 avoid swaps)
                auto_fixes: list[dict[str, Any]] = []
                pre_autofix_en = candidate_en
                candidate_en, middot_fixes = normalize_latin_middot_en(candidate_en)
                auto_fixes.extend(middot_fixes)
                entry_gctx = resolve_entry_context(tbl, fld, str(tgt.entry_dict["category"]))
                candidate_en, avoid_fixes = auto_fix_v4_avoid_en(
                    decoded_jp,
                    candidate_en,
                    engine=v4_engine,
                    context=entry_gctx,
                )
                auto_fixes.extend(avoid_fixes)

                # 3. 7-gate validation on restored candidate (external AI may never ack warnings)
                vres = validate_translation(
                    entry=tgt.entry_dict,
                    en_text=candidate_en,
                    glossary=glossary,
                    val_config=val_config,
                    newline_strip=newline_strip,
                    store=store,
                    expected_source_sha=tgt.expected_source_sha,
                    engine=v4_engine,
                    ack_warnings=False,
                    v4_flags=v4_finish_flags or None,
                )
                if auto_fixes and not vres.ok:
                    # Roll back auto-fix only if it unexpectedly introduced a hard validation error.
                    orig_vres = validate_translation(
                        entry=tgt.entry_dict,
                        en_text=pre_autofix_en,
                        glossary=glossary,
                        val_config=val_config,
                        newline_strip=newline_strip,
                        store=store,
                        expected_source_sha=tgt.expected_source_sha,
                        engine=v4_engine,
                        ack_warnings=False,
                        v4_flags=v4_finish_flags or None,
                    )
                    if orig_vres.ok:
                        candidate_en = pre_autofix_en
                        vres = orig_vres
                        auto_fixes = []
                if tgt.rep_eid in collapsed_reps:
                    vres.errors.append(
                        ValidationFinding(
                            4,
                            "SUSPECT_DUPLICATE_COLLAPSE",
                            "ERROR",
                            f"Suspected mass-duplicate translation across {len(collapsed_reps)} distinct entries in pack",
                        )
                    )
                    vres.ok = False
                if reconciling:
                    if vres.ok and not vres.soft_flags and promote_clean and clean_origin.startswith("worker_"):
                        staged[tgt.rep_eid][target_eid] = (candidate_en, tgt.expected_source_sha, vres.to_dict())
                    continue
                if protected:
                    existing = (live["en_text"] or "").strip()
                    if boss_group_by_ksha.get(tgt_ksha, False):
                        existing = format_boss_description_en(existing)
                    if not vres.ok or vres.soft_flags:
                        isolate("VALIDATION_FAILED", "Candidate did not pass clean validation")
                    elif existing != candidate_en.strip():
                        isolate("CONFLICT_UNRESOLVABLE", "Current translation preserved", conflict=True)
                    else:
                        outcomes[target_eid] = "INDEPENDENTLY_RESOLVED"
                    continue
                # A different wave may have supplied the key since the packet was frozen.
                shared_key = _shared_key(tgt.entry_dict, nl_cfg)
                donors = accepted[shared_key]
                if (shared_key[0] in ("literal", "template_regex") and donors
                        and any(value != candidate_en for value in donors.values())):
                    isolate("SHARED_KEY_DIVERGENCE", "Existing sibling has different wording")
                    entries_flagged += 1
                    all_clean = False
                    continue
                if not vres.ok:
                    finding = vres.errors[0] if vres.errors else None
                    isolate(finding.code if finding else "VALIDATION_FAILED",
                            finding.message if finding else "Invalid translation")
                    if detect_wire_echo_leak(decoded_jp, candidate_en) or ctx.get("version") == 2:
                        entries_flagged += 1
                        all_clean = False
                        continue
                    status = "FLAGGED"
                    entries_flagged += 1
                    all_clean = False
                elif vres.soft_flags:
                    status = "DRAFT"
                    entries_soft_flagged += 1
                    all_clean = False
                    review_queue_items.append(
                        {
                            "workpack_id": pack.wp_id,
                            "entry_id": target_eid,
                            "kind": "v4_flags",
                            "flags": [s.message for s in vres.soft_flags],
                        }
                    )
                else:
                    status = "REVIEWED" if promote_clean else "DRAFT"
                    entries_passed += 1
                    if vres.warning_review is None:
                        delete_warning_ack(conn, target_eid)

                val_doc = vres.to_dict()
                if v4_finish_flags:
                    val_doc["v4_flags"] = v4_finish_flags
                if v4_advisory_flags:
                    val_doc["v4_advisories"] = v4_advisory_flags
                    review_queue_items.append(
                        {
                            "workpack_id": pack.wp_id,
                            "entry_id": target_eid,
                            "kind": "v4_advisory",
                            "flags": list(v4_advisory_flags),
                        }
                    )
                if fix_name_before is not None:
                    val_doc["fix_name_before"] = fix_name_before
                if auto_fixes:
                    val_doc["auto_fixes"] = auto_fixes

                store.upsert_translation(
                    entry_id=target_eid,
                    source_sha256=str(tgt.entry_dict["source_sha256"]),
                    en_text=candidate_en,
                    status=status,
                    origin=clean_origin,
                    origin_ref=pack.resp_file.name,
                    validation=val_doc,
                    now_iso=now,
                    allow_overwrite_protected=False,
                )
                if status == "REVIEWED":
                    donors[target_eid] = candidate_en
                if vres.ok and not vres.soft_flags:
                    conn.execute("""
                        UPDATE isolation_ledger SET state='RESOLVED', resolved_at=?, updated_at=?,
                            reserved_dispatch_id=NULL, resolution_note='Validated import'
                        WHERE target_type='ordinary' AND target_id=? AND source_sha256=?
                          AND state IN ('OPEN','RESERVED') AND dispatch_id!='export'
                          AND reason_code NOT IN ('CONFLICT_UNRESOLVABLE','INVALID_ENEMY_SLOT',
                                                  'ENEMY_LITERAL_COLLISION','CODEC_ROUNDTRIP_FAIL')
                    """, (now, now, target_eid, tgt.expected_source_sha))
                entries_imported += 1
                if active_ops_receipts is not None:
                    outcomes[target_eid] = "SOFT" if vres.ok and vres.soft_flags else status
                    if ops_partial_receipts is not None:
                        target_states[target_eid] = {
                            "status": status,
                            "origin": clean_origin,
                            "en_sha256": compute_prior_en_sha256(candidate_en),
                        }

            for rep, members in conflicts.items():
                complete = staged[rep].keys() == members and len({v[0] for v in staged[rep].values()}) == 1
                if not complete:
                    all_clean = False
                    entries_flagged += len(members)
                for eid in members:
                    if complete:
                        winner, source, validation = staged[rep][eid]
                        delete_warning_ack(conn, eid)
                        store.upsert_translation(
                            entry_id=eid, source_sha256=source, en_text=winner, status="REVIEWED",
                            origin=clean_origin, origin_ref=f"reconcile:{dispatch}:{pack.wp_id}:{rep}",
                            validation=validation, now_iso=now, commit=False,
                        )
                        entries_passed += 1
                        entries_imported += 1
                        outcomes[eid] = "REVIEWED"
                        if ops_partial_receipts is not None:
                            target_states[eid] = dict(status="REVIEWED", origin=clean_origin,
                                                     en_sha256=compute_prior_en_sha256(winner))
                    else:
                        outcomes[eid] = "ISOLATED"
                    conn.execute("""
                        UPDATE isolation_ledger SET state=?, resolved_at=?, updated_at=?,
                            reserved_dispatch_id=NULL, resolution_note=?
                        WHERE target_type='ordinary' AND target_id=? AND state='RESERVED'
                          AND reserved_dispatch_id=? AND reason_code='CONFLICT_UNRESOLVABLE'
                    """, ("RESOLVED" if complete else "OPEN", now if complete else None, now,
                          "Validated canonical group" if complete else "Group validation incomplete", eid, dispatch))

            if ops_partial_receipts is not None and not pack.complete:
                wp_status = "OPEN"
            else:
                wp_status = "VALIDATED" if all_clean and pack.complete else "IMPORTED"
            conn.execute(
                "UPDATE workpacks SET status = ?, imported_at = ? WHERE workpack_id = ?",
                (wp_status, now, pack.wp_id),
            )
            if ops_receipts is not None:
                context = ops_receipts[pack.wp_id]
                receipt = {
                    key: value
                    for key, value in context.items()
                    if key not in {"key", "partial_key", "host_windows", "host_collapsed"}
                }
                linked_groups: dict[str, list[str]] = defaultdict(list)
                for target in pack.targets:
                    linked_groups[target.rep_eid].append(target.entry_dict["entry_id"])
                receipt.update(collected_at=now, pack_status=wp_status, targets=outcomes,
                               linked_groups=dict(linked_groups))
                conn.execute(
                    "INSERT INTO meta(key, value) VALUES (?, ?)",
                    (context["key"], json.dumps(receipt, ensure_ascii=False, sort_keys=True)),
                )
                if context.get("partial_key"):
                    conn.execute("DELETE FROM meta WHERE key = ?", (context["partial_key"],))
            elif ops_partial_receipts is not None:
                context = ops_partial_receipts[pack.wp_id]
                merged_outcomes: dict[str, str] = {}
                merged_states: dict[str, dict[str, str]] = {}
                merged_groups: dict[str, list[str]] = defaultdict(list)
                if pack.prior_partial_receipt is not None:
                    merged_outcomes.update(pack.prior_partial_receipt.get("targets") or {})
                    merged_states.update(pack.prior_partial_receipt.get("target_states") or {})
                    for rep_k, grp_v in (pack.prior_partial_receipt.get("linked_groups") or {}).items():
                        merged_groups[str(rep_k)] = list(grp_v)
                merged_outcomes.update(outcomes)
                merged_states.update(target_states)
                for target in pack.targets:
                    t_id = str(target.entry_dict["entry_id"])
                    if t_id not in merged_groups[target.rep_eid]:
                        merged_groups[target.rep_eid].append(t_id)
                partial_rec = {
                    key: value
                    for key, value in context.items()
                    if key not in {"key", "full_key"}
                }
                partial_rec.update(
                    partial=True,
                    collected_at=now,
                    pack_status=wp_status,
                    targets=merged_outcomes,
                    target_states=merged_states,
                    linked_groups=dict(merged_groups),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (context["key"], json.dumps(partial_rec, ensure_ascii=False, sort_keys=True)),
                )

        if reports_dir is not None and (review_queue_items or fix_name_logs):
            gv4_rep = reports_dir / "glossary_v4"
            gv4_rep.mkdir(parents=True, exist_ok=True)
            if review_queue_items:
                (gv4_rep / "review_queue_latest.json").write_text(
                    json.dumps(review_queue_items, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            if fix_name_logs:
                with (gv4_rep / "fix_name_log.jsonl").open("a", encoding="utf-8") as fh:
                    for rec in fix_name_logs:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return ImportResult(
        files_processed=files_processed,
        entries_imported=entries_imported,
        entries_passed=entries_passed,
        entries_flagged=entries_flagged,
        entries_skipped_unknown=entries_skipped_unknown,
        parse_errors=parse_errors,
        partial_packs=partial_packs,
        rejected_packs=rejected_packs,
        drift_rejections=drift_rejections,
        entries_soft_flagged=entries_soft_flagged,
    )
