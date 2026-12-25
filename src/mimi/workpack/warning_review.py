"""Lean, zero-schema-bump warning acknowledgement ledger for v3 Gate 5 soft flags."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mimi.extract.text_utils import sha256_text
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.workpack.binding import (
    compute_binding_sha256,
    is_sha256_hex,
    parse_json_unique_object,
)

WARNING_ACK_SCHEMA_VERSION = 1
WARNING_ACK_META_PREFIX = "warning_ack:"


class WarningAckError(ValueError):
    """Raised when a warning acknowledgement request or stored meta record is invalid."""


@dataclass(frozen=True, slots=True)
class WarningAvoidHit:
    glossary_entry_id: int
    avoid_literal: str
    recommended_en: str
    matched_text: str
    en_span: tuple[int, int]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "glossary_entry_id": self.glossary_entry_id,
            "avoid_literal": self.avoid_literal,
            "enforce": "warning",
            "recommended_en": self.recommended_en,
            "matched_text": self.matched_text,
            "en_span": [self.en_span[0], self.en_span[1]],
        }


@dataclass(frozen=True, slots=True)
class WarningAck:
    schema_version: int
    fingerprint: str
    profile: str
    contract_revision: int
    entry_id: str
    source_sha256: str
    en_sha256: str
    glossary_sha256: str
    glossary_context: str
    warning_digest: str
    warnings: tuple[dict[str, Any], ...]
    reason: str
    acked_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "fingerprint": self.fingerprint,
            "profile": self.profile,
            "contract_revision": self.contract_revision,
            "entry_id": self.entry_id,
            "source_sha256": self.source_sha256,
            "en_sha256": self.en_sha256,
            "glossary_sha256": self.glossary_sha256,
            "glossary_context": self.glossary_context,
            "warning_digest": self.warning_digest,
            "warnings": list(self.warnings),
            "reason": self.reason,
            "acked_at": self.acked_at,
        }


def warning_ack_meta_key(entry_id: str) -> str:
    return f"{WARNING_ACK_META_PREFIX}{entry_id}"


def compute_warning_digest(hits: Sequence[WarningAvoidHit]) -> str:
    """Return deterministic 64-hex SHA-256 over sorted canonical warning avoid hits."""
    ordered = sorted(
        hits,
        key=lambda h: (
            h.glossary_entry_id,
            h.avoid_literal,
            h.en_span[0],
            h.en_span[1],
            h.matched_text,
        ),
    )
    payload = [h.to_canonical_dict() for h in ordered]
    return compute_binding_sha256({"warnings": payload}) if payload else compute_binding_sha256({"warnings": []})


def compute_warning_fingerprint(
    *,
    profile: str,
    contract_revision: int,
    entry_id: str,
    source_sha256: str,
    en_sha256: str,
    glossary_sha256: str,
    glossary_context: str,
    warning_digest: str,
) -> str:
    """Compute drift-detecting 64-hex SHA-256 binding a warning acknowledgement to exact live state."""
    payload = {
        "schema_version": WARNING_ACK_SCHEMA_VERSION,
        "profile": profile,
        "contract_revision": contract_revision,
        "entry_id": entry_id,
        "source_sha256": source_sha256,
        "en_sha256": en_sha256,
        "glossary_sha256": glossary_sha256,
        "glossary_context": glossary_context,
        "warning_digest": warning_digest,
    }
    return compute_binding_sha256(payload)


def build_warning_ack(
    *,
    profile: str,
    contract_revision: int,
    entry_id: str,
    source_sha256: str,
    en_sha256: str,
    glossary_sha256: str,
    glossary_context: str,
    hits: Sequence[WarningAvoidHit],
    reason: str,
    acked_at: str,
) -> WarningAck:
    ordered = sorted(
        hits,
        key=lambda h: (
            h.glossary_entry_id,
            h.avoid_literal,
            h.en_span[0],
            h.en_span[1],
            h.matched_text,
        ),
    )
    warnings_tuple = tuple(h.to_canonical_dict() for h in ordered)
    digest = compute_warning_digest(ordered)
    fp = compute_warning_fingerprint(
        profile=profile,
        contract_revision=contract_revision,
        entry_id=entry_id,
        source_sha256=source_sha256,
        en_sha256=en_sha256,
        glossary_sha256=glossary_sha256,
        glossary_context=glossary_context,
        warning_digest=digest,
    )
    return WarningAck(
        schema_version=WARNING_ACK_SCHEMA_VERSION,
        fingerprint=fp,
        profile=profile,
        contract_revision=contract_revision,
        entry_id=entry_id,
        source_sha256=source_sha256,
        en_sha256=en_sha256,
        glossary_sha256=glossary_sha256,
        glossary_context=glossary_context,
        warning_digest=digest,
        warnings=warnings_tuple,
        reason=reason.strip() or "Acknowledged via approve --ack-warnings",
        acked_at=acked_at,
    )


def _validate_ack_dict(data: Any, *, expected_entry_id: str) -> WarningAck:
    if not isinstance(data, dict):
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} must be a JSON object"
        )
    sv = data.get("schema_version")
    if type(sv) is not int or sv != WARNING_ACK_SCHEMA_VERSION:
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} has invalid schema_version={sv!r}"
        )
    entry_id = data.get("entry_id")
    if type(entry_id) is not str or entry_id != expected_entry_id:
        raise WarningAckError(
            f"Stored warning ack entry_id mismatch: expected {expected_entry_id!r}, got {entry_id!r}"
        )
    profile = data.get("profile")
    if type(profile) is not str or not profile:
        raise WarningAckError(f"Stored warning ack for entry_id={expected_entry_id!r} missing profile")
    contract_rev = data.get("contract_revision")
    if type(contract_rev) is not int:
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} has invalid contract_revision={contract_rev!r}"
        )
    glossary_context = data.get("glossary_context")
    if type(glossary_context) is not str or not glossary_context:
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} missing glossary_context"
        )
    for field_name in ("fingerprint", "source_sha256", "en_sha256", "glossary_sha256", "warning_digest"):
        val = data.get(field_name)
        if not is_sha256_hex(val):
            raise WarningAckError(
                f"Stored warning ack for entry_id={expected_entry_id!r} has invalid {field_name}={val!r}"
            )
    warnings = data.get("warnings")
    if not isinstance(warnings, list) or not all(isinstance(w, dict) for w in warnings):
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} has invalid warnings list"
        )
    expected_warn_keys = {
        "glossary_entry_id",
        "avoid_literal",
        "enforce",
        "recommended_en",
        "matched_text",
        "en_span",
    }
    stored_hits: list[WarningAvoidHit] = []
    for idx, w in enumerate(warnings):
        if set(w.keys()) != expected_warn_keys:
            raise WarningAckError(
                f"Stored warning ack for entry_id={expected_entry_id!r} has unexpected keys in warnings[{idx}]"
            )
        gid = w.get("glossary_entry_id")
        avoid_lit = w.get("avoid_literal")
        enforce = w.get("enforce")
        rec_en = w.get("recommended_en")
        matched = w.get("matched_text")
        en_span = w.get("en_span")
        if (
            type(gid) is not int
            or type(avoid_lit) is not str
            or enforce != "warning"
            or type(rec_en) is not str
            or type(matched) is not str
            or not isinstance(en_span, list)
            or len(en_span) != 2
            or type(en_span[0]) is not int
            or type(en_span[1]) is not int
            or en_span[0] < 0
            or en_span[0] > en_span[1]
        ):
            raise WarningAckError(
                f"Stored warning ack for entry_id={expected_entry_id!r} has malformed warnings[{idx}]"
            )
        stored_hits.append(
            WarningAvoidHit(
                glossary_entry_id=gid,
                avoid_literal=avoid_lit,
                recommended_en=rec_en,
                matched_text=matched,
                en_span=(en_span[0], en_span[1]),
            )
        )
    if compute_warning_digest(stored_hits) != data["warning_digest"]:
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} display warnings do not match warning_digest"
        )
    reason = data.get("reason")
    acked_at = data.get("acked_at")
    if type(reason) is not str or type(acked_at) is not str:
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} has invalid reason/acked_at"
        )
    recomputed = compute_warning_fingerprint(
        profile=profile,
        contract_revision=contract_rev,
        entry_id=entry_id,
        source_sha256=data["source_sha256"],
        en_sha256=data["en_sha256"],
        glossary_sha256=data["glossary_sha256"],
        glossary_context=glossary_context,
        warning_digest=data["warning_digest"],
    )
    if recomputed != data["fingerprint"]:
        raise WarningAckError(
            f"Stored warning ack for entry_id={expected_entry_id!r} failed fingerprint integrity check"
        )
    return WarningAck(
        schema_version=sv,
        fingerprint=data["fingerprint"],
        profile=profile,
        contract_revision=contract_rev,
        entry_id=entry_id,
        source_sha256=data["source_sha256"],
        en_sha256=data["en_sha256"],
        glossary_sha256=data["glossary_sha256"],
        glossary_context=glossary_context,
        warning_digest=data["warning_digest"],
        warnings=tuple(warnings),
        reason=reason,
        acked_at=acked_at,
    )


def load_warning_ack(conn: sqlite3.Connection, entry_id: str) -> WarningAck | None:
    """Load and verify a stored WarningAck from meta table, or return None if absent."""
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?",
        (warning_ack_meta_key(entry_id),),
    ).fetchone()
    if row is None:
        return None
    raw = str(row["value"])
    try:
        parsed = parse_json_unique_object(raw, context=f"meta[{warning_ack_meta_key(entry_id)}]")
    except ValueError as exc:
        raise WarningAckError(str(exc)) from exc
    return _validate_ack_dict(parsed, expected_entry_id=entry_id)


def save_warning_ack(conn: sqlite3.Connection, ack: WarningAck) -> None:
    """Persist a verified WarningAck in meta table inside the caller's active transaction."""
    encoded = json.dumps(ack.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    conn.execute(
        """
        INSERT INTO meta(key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (warning_ack_meta_key(ack.entry_id), encoded),
    )


def delete_warning_ack(conn: sqlite3.Connection, entry_id: str) -> bool:
    """Delete a stale WarningAck from meta table when warnings clear. Returns True if a row was removed."""
    cur = conn.execute("DELETE FROM meta WHERE key = ?", (warning_ack_meta_key(entry_id),))
    return cur.rowcount > 0


def verify_warning_ack(
    ack: WarningAck,
    *,
    profile: str,
    contract_revision: int,
    entry_id: str,
    source_sha256: str,
    en_sha256: str,
    glossary_sha256: str,
    glossary_context: str,
    warning_digest: str,
) -> bool:
    """Return True iff stored WarningAck matches every bound live field and fingerprint."""
    live_fp = compute_warning_fingerprint(
        profile=profile,
        contract_revision=contract_revision,
        entry_id=entry_id,
        source_sha256=source_sha256,
        en_sha256=en_sha256,
        glossary_sha256=glossary_sha256,
        glossary_context=glossary_context,
        warning_digest=warning_digest,
    )
    return (
        ack.schema_version == WARNING_ACK_SCHEMA_VERSION
        and ack.fingerprint == live_fp
        and ack.profile == profile
        and ack.contract_revision == contract_revision
        and ack.entry_id == entry_id
        and ack.source_sha256 == source_sha256
        and ack.en_sha256 == en_sha256
        and ack.glossary_sha256 == glossary_sha256
        and ack.glossary_context == glossary_context
        and ack.warning_digest == warning_digest
    )


def materialize_warning_ack_from_validation(
    *,
    snapshot: ActiveGlossaryV4,
    entry_id: str,
    source_sha256: str,
    cleaned_en: str,
    warning_review: Mapping[str, Any],
    reason: str,
    acked_at: str,
) -> WarningAck:
    """Build a canonical :class:`WarningAck` directly from ``ValidationResult.warning_review``."""
    occ_ctx = str(warning_review["glossary_context"])
    hits = [
        WarningAvoidHit(
            glossary_entry_id=int(w["glossary_entry_id"]),
            avoid_literal=str(w["avoid_literal"]),
            recommended_en=str(w["recommended_en"]),
            matched_text=str(w["matched_text"]),
            en_span=(int(w["en_span"][0]), int(w["en_span"][1])),
        )
        for w in warning_review["warnings"]
    ]
    return build_warning_ack(
        profile=snapshot.profile,
        contract_revision=snapshot.contract_revision,
        entry_id=entry_id,
        source_sha256=source_sha256,
        en_sha256=sha256_text(cleaned_en.strip()),
        glossary_sha256=snapshot.sha256,
        glossary_context=occ_ctx,
        hits=hits,
        reason=reason,
        acked_at=acked_at,
    )
