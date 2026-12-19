"""Secondary-field override applicability and naming candidate analysis for Glossary v3.

Operates strictly over a validated immutable :class:`~mimi.extract.glossary_v3.GlossarySnapshot`,
a :class:`~mimi.extract.relations.RelationGraph`, and active post-quarantine extracted rows.

Key boundaries:
- Consumer policy layered on 01B (:mod:`mimi.extract.glossary_v3_display`), never mutating
  snapshot state or inferring speakers, dialogue identity, or character voices.
- Unit ownership alone never authorizes ``unit_overrides`` or ``non_playable_units``
  substitution on ``unit_profile.unit_name`` or ``unit_background.unit_name``.
- Never inserts translations, overwrites human/existing work, or propagates candidates
  across shared keys.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .glossary_v3 import GlossarySnapshot, GlossaryV3Error
from .glossary_v3_display import (
    DisplayResolution,
    GlossaryV3DisplayComposer,
    normalize_display_key,
    resolve_lexical_display,
    split_display_name_jp,
)
from .relations import RelationGraph

DETERMINISTIC_UNIT_NAME_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("unit_data", "unit_name"),
        ("unit_profile", "unit_name"),
        ("unit_background", "unit_name"),
    }
)

REVIEW_DISCREPANCY_KINDS: frozenset[str] = frozenset(
    {
        "unresolved_playable_unit_data",
        "unresolved_non_playable_unit_data",
        "unresolved_secondary_field",
        "override_withheld",
        "missing_unit_data",
        "en_mismatch_with_unit_data",
        "candidate_key_en_conflict",
        "mixed_resolved_and_unresolved",
        "existing_translation_mismatch",
    }
)

INFORMATIONAL_DISCREPANCY_KINDS: frozenset[str] = frozenset(
    {
        "jp_diff_en_agree",
        "shared_key_translation_divergence",
        "unscoped_corpus_disagreement",
    }
)

EvidenceClass = Literal[
    "none",
    "authoritative_unit_data",
    "lexical_unique",
    "exact_unit_data_surface",
]

OverrideApplicability = Literal[
    "not_applicable",
    "authoritative_unit_override",
    "authoritative_non_playable_unit",
    "applied_lexical_match",
    "applied_surface_match",
    "applied_npc_surface_match",
    "not_needed_lexical_agrees",
    "withheld_no_lexical_evidence",
    "withheld_ambiguous_lexical_evidence",
    "withheld_distinct_alias_en",
    "withheld_missing_variant_evidence",
    "withheld_variant_mismatch",
    "withheld_surface_mismatch",
    "withheld_no_unit_surface_evidence",
]

ExposureClass = Literal[
    "UNIQUE",
    "NAME_FIELDS_ONLY_SHARED",
    "SHARED_EXPOSED",
    "CONFLICT",
    "UNRESOLVED",
]

_FIELD_ROLES: dict[tuple[str, str], str] = {
    ("unit_data", "unit_name"): "authoritative_unit_name",
    ("unit_profile", "unit_name"): "secondary_profile_name",
    ("unit_background", "unit_name"): "secondary_background_name",
}


@dataclass(frozen=True, slots=True)
class SecondaryFieldResolution:
    """Deterministic secondary-field resolution with explicit override applicability."""

    resolution: DisplayResolution
    lexical_resolution: DisplayResolution
    override_kind: Literal["unit_override", "non_playable_unit"] | None
    override_applicability: OverrideApplicability
    evidence_class: EvidenceClass = "none"
    matched_map_key: str | None = None
    matched_map_key_source: Literal["raw_unit_id", "owner_unit_id"] | None = None
    override_display_en: str | None = None


@dataclass(frozen=True, slots=True)
class NamingCandidateAnalysis:
    """Complete deterministic RT-03 naming analysis, per-entry metadata, and report."""

    entry_context_meta: dict[str, dict[str, Any]]
    summary: dict[str, Any]
    report: dict[str, Any]


def _validate_optional_unit_id(value: int | None, name: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise TypeError(f"{name} must be an int or None, got {type(value).__name__}")
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


def _canonical_ids(snapshot: GlossarySnapshot, matched_ids: tuple[int, ...]) -> set[int]:
    canon: set[int] = set()
    for eid in matched_ids:
        entry = snapshot.entries_by_id[eid]
        canon.add(int(entry["entity_id"]) if "entity_id" in entry else int(eid))
    return canon


def _all_aliases_agree_with_canonical(
    snapshot: GlossarySnapshot, matched_ids: tuple[int, ...]
) -> bool:
    for eid in matched_ids:
        entry = snapshot.entries_by_id[eid]
        if "entity_id" in entry:
            target = snapshot.entries_by_id[int(entry["entity_id"])]
            if str(entry["en"]) != str(target["en"]):
                return False
    return True


def _check_canonical_target(
    snapshot: GlossarySnapshot,
    matched_ids: tuple[int, ...],
    target_entry_id: int,
) -> Literal["unique_match", "empty", "ambiguous", "distinct_alias_en", "mismatch"]:
    if not matched_ids:
        return "empty"
    canon_ids = _canonical_ids(snapshot, matched_ids)
    if len(canon_ids) > 1:
        return "ambiguous"
    if next(iter(canon_ids)) != target_entry_id:
        return "mismatch"
    target_en = str(snapshot.entries_by_id[target_entry_id]["en"])
    for eid in matched_ids:
        if str(snapshot.entries_by_id[eid]["en"]) != target_en:
            return "distinct_alias_en"
    return "unique_match"


def _find_unit_map_record(
    snapshot: GlossarySnapshot,
    *,
    raw_unit_id: int | None,
    owner_unit_id: int | None,
) -> tuple[
    Literal["unit_override", "non_playable_unit"] | None,
    Mapping[str, Any] | None,
    str | None,
    Literal["raw_unit_id", "owner_unit_id"] | None,
]:
    overrides = snapshot.data.get("unit_overrides", {})
    non_playable = snapshot.data.get("non_playable_units", {})
    candidates: list[tuple[int, Literal["raw_unit_id", "owner_unit_id"]]] = []
    if raw_unit_id is not None:
        candidates.append((raw_unit_id, "raw_unit_id"))
    if owner_unit_id is not None and owner_unit_id != raw_unit_id:
        candidates.append((owner_unit_id, "owner_unit_id"))

    for uid, source_label in candidates:
        uid_key = str(uid)
        if uid_key in overrides:
            return "unit_override", overrides[uid_key], uid_key, source_label
        if uid_key in non_playable:
            return "non_playable_unit", non_playable[uid_key], uid_key, source_label
    return None, None, None, None


def _lexical_is_unambiguous_match(
    snapshot: GlossarySnapshot,
    lexical: DisplayResolution,
    target_display_en: str,
) -> bool:
    if not lexical.resolved or lexical.display_en != target_display_en:
        return False
    if len(_canonical_ids(snapshot, lexical.matched_base_entry_ids)) != 1:
        return False
    if not _all_aliases_agree_with_canonical(snapshot, lexical.matched_base_entry_ids):
        return False
    if lexical.matched_variant_entry_ids:
        if len(_canonical_ids(snapshot, lexical.matched_variant_entry_ids)) != 1:
            return False
        if not _all_aliases_agree_with_canonical(snapshot, lexical.matched_variant_entry_ids):
            return False
    return True


def resolve_secondary_unit_field_display(
    snapshot: GlossarySnapshot,
    field_jp: str,
    *,
    raw_unit_id: int | None = None,
    owner_unit_id: int | None = None,
    unit_data_name_jp: str | None = None,
) -> SecondaryFieldResolution:
    """Resolve ``unit_profile.unit_name`` or ``unit_background.unit_name`` independently.

    Unit ownership alone never authorizes ``unit_overrides`` or ``non_playable_units``
    substitution; applies a two-class consumer policy (``lexical_unique`` vs
    ``exact_unit_data_surface``) layered on 01B :func:`resolve_lexical_display`.
    """
    if not isinstance(snapshot, GlossarySnapshot):
        raise TypeError(f"snapshot must be a GlossarySnapshot, got {type(snapshot).__name__}")
    if not isinstance(field_jp, str):
        raise TypeError(f"field_jp must be a str, got {type(field_jp).__name__}")
    if unit_data_name_jp is not None and not isinstance(unit_data_name_jp, str):
        raise TypeError(
            f"unit_data_name_jp must be a str or None, got {type(unit_data_name_jp).__name__}"
        )
    valid_raw_uid = _validate_optional_unit_id(raw_unit_id, "raw_unit_id")
    valid_owner_uid = _validate_optional_unit_id(owner_unit_id, "owner_unit_id")

    lexical = resolve_lexical_display(snapshot, field_jp)
    field_base_jp, field_var_jp, field_has_parens = split_display_name_jp(field_jp)
    norm_field_base = normalize_display_key(field_base_jp)
    norm_field_var = normalize_display_key(field_var_jp) if field_has_parens else ""

    ud_present = bool(unit_data_name_jp and unit_data_name_jp.strip())
    if ud_present:
        assert unit_data_name_jp is not None
        ud_base_jp, ud_var_jp, ud_has_parens = split_display_name_jp(unit_data_name_jp)
        norm_ud_base = normalize_display_key(ud_base_jp)
        norm_ud_var = normalize_display_key(ud_var_jp) if ud_has_parens else ""
    else:
        norm_ud_base = ""
        norm_ud_var = ""
        ud_has_parens = False

    record_kind, record, matched_map_key, matched_map_key_source = _find_unit_map_record(
        snapshot,
        raw_unit_id=valid_raw_uid,
        owner_unit_id=valid_owner_uid,
    )
    if record_kind is None or record is None:
        return SecondaryFieldResolution(
            resolution=lexical,
            lexical_resolution=lexical,
            override_kind=None,
            override_applicability="not_applicable",
            evidence_class="none",
        )

    record_display_en = str(record["display_en"])

    def _withheld(reason: OverrideApplicability) -> SecondaryFieldResolution:
        return SecondaryFieldResolution(
            resolution=lexical,
            lexical_resolution=lexical,
            override_kind=record_kind,
            override_applicability=reason,
            evidence_class="none",
            matched_map_key=matched_map_key,
            matched_map_key_source=matched_map_key_source,
            override_display_en=record_display_en,
        )

    def _not_needed() -> SecondaryFieldResolution:
        # Display-only agreement: return pure lexical output without override_kind or display_ref_*.
        return SecondaryFieldResolution(
            resolution=lexical,
            lexical_resolution=lexical,
            override_kind=None,
            override_applicability="not_needed_lexical_agrees",
            evidence_class="none",
            matched_map_key=matched_map_key,
            matched_map_key_source=matched_map_key_source,
            override_display_en=record_display_en,
        )

    # Empty or whitespace-only parentheticals never collapse to bare base.
    if field_has_parens and not norm_field_var:
        return _withheld("withheld_missing_variant_evidence")

    if record_kind == "unit_override":
        ov_entry_id = int(record["entry_id"])
        base_status = _check_canonical_target(snapshot, lexical.matched_base_entry_ids, ov_entry_id)
        if base_status == "ambiguous":
            return _withheld("withheld_ambiguous_lexical_evidence")
        if base_status == "distinct_alias_en":
            return _withheld("withheld_distinct_alias_en")

        base_en = str(record["base_en"]) if "base_en" in record else None
        variant_en = str(record["variant_en"]) if "variant_en" in record else None

        if "variant_entry_id" in record:
            # Branch A: requires unambiguous canonical lexical match on BOTH base and variant.
            if base_status != "unique_match":
                return _withheld("withheld_no_lexical_evidence")
            if not field_has_parens:
                return _withheld("withheld_missing_variant_evidence")
            ov_var_id = int(record["variant_entry_id"])
            var_status = _check_canonical_target(
                snapshot, lexical.matched_variant_entry_ids, ov_var_id
            )
            if var_status == "ambiguous":
                return _withheld("withheld_ambiguous_lexical_evidence")
            if var_status == "distinct_alias_en":
                return _withheld("withheld_distinct_alias_en")
            if var_status != "unique_match":
                return _withheld("withheld_variant_mismatch")

            applied = DisplayResolution(
                display_en=record_display_en,
                file_stem=None,
                source="unit_override",
                base_en=base_en,
                variant_en=variant_en,
                matched_base_entry_ids=lexical.matched_base_entry_ids,
                matched_variant_entry_ids=lexical.matched_variant_entry_ids,
                display_ref_entry_id=ov_entry_id,
                display_ref_variant_entry_id=ov_var_id,
            )
            return SecondaryFieldResolution(
                resolution=applied,
                lexical_resolution=lexical,
                override_kind="unit_override",
                override_applicability="applied_lexical_match",
                evidence_class="lexical_unique",
                matched_map_key=matched_map_key,
                matched_map_key_source=matched_map_key_source,
                override_display_en=record_display_en,
            )

        # Branch B: custom unit_override without variant_entry_id.
        if base_status == "mismatch":
            return _withheld("withheld_no_lexical_evidence")
        if lexical.matched_variant_entry_ids:
            if len(_canonical_ids(snapshot, lexical.matched_variant_entry_ids)) > 1:
                return _withheld("withheld_ambiguous_lexical_evidence")
            if not _all_aliases_agree_with_canonical(snapshot, lexical.matched_variant_entry_ids):
                return _withheld("withheld_distinct_alias_en")

        if ud_present:
            surface_exact = (
                norm_field_base == norm_ud_base
                and field_has_parens == ud_has_parens
                and norm_field_var == norm_ud_var
            )
            if surface_exact:
                applied = DisplayResolution(
                    display_en=record_display_en,
                    file_stem=None,
                    source="unit_override",
                    base_en=base_en,
                    variant_en=variant_en,
                    matched_base_entry_ids=lexical.matched_base_entry_ids,
                    matched_variant_entry_ids=lexical.matched_variant_entry_ids,
                    display_ref_entry_id=ov_entry_id,
                    display_ref_variant_entry_id=None,
                )
                return SecondaryFieldResolution(
                    resolution=applied,
                    lexical_resolution=lexical,
                    override_kind="unit_override",
                    override_applicability="applied_surface_match",
                    evidence_class="exact_unit_data_surface",
                    matched_map_key=matched_map_key,
                    matched_map_key_source=matched_map_key_source,
                    override_display_en=record_display_en,
                )
            if ud_has_parens and not field_has_parens:
                return _withheld("withheld_missing_variant_evidence")
            if field_has_parens != ud_has_parens or norm_field_var != norm_ud_var:
                return _withheld("withheld_variant_mismatch")
            return _withheld(
                "withheld_no_lexical_evidence"
                if base_status != "unique_match"
                else "withheld_surface_mismatch"
            )

        if _lexical_is_unambiguous_match(snapshot, lexical, record_display_en) and (
            base_status == "unique_match"
        ):
            return _not_needed()
        return _withheld("withheld_no_unit_surface_evidence")

    # Branch C: non_playable_unit
    npc_entry_id = int(record["entry_id"]) if "entry_id" in record else None
    if npc_entry_id is not None:
        base_status = _check_canonical_target(snapshot, lexical.matched_base_entry_ids, npc_entry_id)
        if base_status == "ambiguous":
            return _withheld("withheld_ambiguous_lexical_evidence")
        if base_status == "distinct_alias_en":
            return _withheld("withheld_distinct_alias_en")
        if base_status == "mismatch":
            return _withheld("withheld_no_lexical_evidence")
    else:
        if len(_canonical_ids(snapshot, lexical.matched_base_entry_ids)) > 1:
            return _withheld("withheld_ambiguous_lexical_evidence")
        if not _all_aliases_agree_with_canonical(snapshot, lexical.matched_base_entry_ids):
            return _withheld("withheld_distinct_alias_en")
        base_status = "empty"

    if lexical.matched_variant_entry_ids:
        if len(_canonical_ids(snapshot, lexical.matched_variant_entry_ids)) > 1:
            return _withheld("withheld_ambiguous_lexical_evidence")
        if not _all_aliases_agree_with_canonical(snapshot, lexical.matched_variant_entry_ids):
            return _withheld("withheld_distinct_alias_en")

    surface_exact = (
        ud_present
        and norm_field_base == norm_ud_base
        and field_has_parens == ud_has_parens
        and norm_field_var == norm_ud_var
    )
    if surface_exact:
        applied = DisplayResolution(
            display_en=record_display_en,
            file_stem=None,
            source="non_playable_unit",
            matched_base_entry_ids=lexical.matched_base_entry_ids,
            matched_variant_entry_ids=lexical.matched_variant_entry_ids,
            display_ref_entry_id=npc_entry_id,
            display_ref_variant_entry_id=None,
        )
        return SecondaryFieldResolution(
            resolution=applied,
            lexical_resolution=lexical,
            override_kind="non_playable_unit",
            override_applicability="applied_npc_surface_match",
            evidence_class="exact_unit_data_surface",
            matched_map_key=matched_map_key,
            matched_map_key_source=matched_map_key_source,
            override_display_en=record_display_en,
        )

    if _lexical_is_unambiguous_match(snapshot, lexical, record_display_en):
        return _not_needed()

    if npc_entry_id is not None and base_status != "unique_match":
        return _withheld("withheld_no_lexical_evidence")
    if not ud_present:
        return _withheld("withheld_no_unit_surface_evidence")
    return _withheld("withheld_surface_mismatch")


def _has_identity_ambiguity(snapshot: GlossarySnapshot, resolution: DisplayResolution) -> bool:
    if len(_canonical_ids(snapshot, resolution.matched_base_entry_ids)) > 1:
        return True
    if len(_canonical_ids(snapshot, resolution.matched_variant_entry_ids)) > 1:
        return True
    return False


def _evaluate_name_entry(
    *,
    snapshot: GlossarySnapshot,
    composer: GlossaryV3DisplayComposer,
    graph: RelationGraph,
    row: Mapping[str, Any],
    unit_data_evals: Mapping[int, tuple[str | None, str]],
) -> dict[str, Any]:
    ws_eid = str(row["entry_id"])
    source_table = str(row["source_table"])
    field_path = str(row["field_path"])
    record_key = str(row["record_key"])
    decoded_jp = str(row["decoded_jp"])
    source_sha256 = str(row["source_sha256"])
    ksha = str(row["key_collapsed_sha"])
    raw_uid_val = row.get("_raw_unit_id")
    raw_uid = int(raw_uid_val) if raw_uid_val is not None else None

    field_role = _FIELD_ROLES[(source_table, field_path)]
    discrepancy_kinds: set[str] = set()
    owner_uid: int | None = None
    owner_relation = ""
    override_kind: str | None = None
    override_applicability: OverrideApplicability = "not_applicable"
    evidence_class: EvidenceClass = "none"
    matched_map_key: str | None = None
    matched_map_key_source: str | None = None

    if source_table == "unit_data":
        unit_rec = graph.units.get(raw_uid) if raw_uid is not None else None
        if unit_rec is not None and unit_rec.display_resolution is not None:
            resolution = unit_rec.display_resolution
        elif raw_uid is not None:
            resolution = composer.resolve_unit(decoded_jp, unit_id=raw_uid)
        else:
            resolution = composer.resolve_lexical(decoded_jp)

        if resolution.source == "unit_override":
            override_kind = "unit_override"
            override_applicability = "authoritative_unit_override"
            evidence_class = "authoritative_unit_data"
            matched_map_key = str(raw_uid) if raw_uid is not None else None
            matched_map_key_source = "raw_unit_id" if raw_uid is not None else None
        elif resolution.source == "non_playable_unit":
            override_kind = "non_playable_unit"
            override_applicability = "authoritative_non_playable_unit"
            evidence_class = "authoritative_unit_data"
            matched_map_key = str(raw_uid) if raw_uid is not None else None
            matched_map_key_source = "raw_unit_id" if raw_uid is not None else None

        owner_uid = raw_uid
        owner_relation = "direct" if raw_uid is not None else ""
        if not resolution.resolved:
            is_playable = unit_rec.is_playable if unit_rec is not None else False
            discrepancy_kinds.add(
                "unresolved_playable_unit_data"
                if is_playable
                else "unresolved_non_playable_unit_data"
            )
    else:
        owner_uid, owner_relation = graph.resolve_unit_id(raw_uid, playable_only=False)
        unit_rec = graph.units.get(owner_uid) if owner_uid is not None else None
        ud_jp = unit_rec.unit_name_jp if unit_rec is not None else None

        sec = resolve_secondary_unit_field_display(
            snapshot,
            decoded_jp,
            raw_unit_id=raw_uid,
            owner_unit_id=owner_uid,
            unit_data_name_jp=ud_jp,
        )
        resolution = sec.resolution
        override_kind = sec.override_kind
        override_applicability = sec.override_applicability
        evidence_class = sec.evidence_class
        matched_map_key = sec.matched_map_key
        matched_map_key_source = sec.matched_map_key_source

        if not resolution.resolved:
            discrepancy_kinds.add("unresolved_secondary_field")
        if override_applicability.startswith("withheld_"):
            discrepancy_kinds.add("override_withheld")
        if unit_rec is None:
            discrepancy_kinds.add("missing_unit_data")
        elif owner_uid is not None and owner_uid in unit_data_evals:
            ud_en, ud_row_jp = unit_data_evals[owner_uid]
            if resolution.display_en is not None and ud_en is not None:
                if resolution.display_en != ud_en:
                    discrepancy_kinds.add("en_mismatch_with_unit_data")
                elif decoded_jp != ud_row_jp:
                    discrepancy_kinds.add("jp_diff_en_agree")

    return {
        "workspace_entry_id": ws_eid,
        "source_table": source_table,
        "field_path": field_path,
        "record_key": record_key,
        "field_role": field_role,
        "raw_unit_id": raw_uid,
        "owner_unit_id": owner_uid,
        "owner_relation": owner_relation,
        "decoded_jp": decoded_jp,
        "source_sha256": source_sha256,
        "key_collapsed_sha": ksha,
        "owner_scope": str(row["owner_scope"]),
        "primary_unit_id": row["primary_unit_id"],
        "resolution": resolution,
        "resolved": resolution.resolved,
        "candidate_en": resolution.display_en,
        "override_kind": override_kind,
        "override_applicability": override_applicability,
        "evidence_class": evidence_class,
        "matched_map_key": matched_map_key,
        "matched_map_key_source": matched_map_key_source,
        "has_identity_ambiguity": _has_identity_ambiguity(snapshot, resolution),
        "discrepancy_kinds": discrepancy_kinds,
    }


def analyze_v3_naming_candidates(
    *,
    snapshot: GlossarySnapshot,
    glossary_path: Path | None,
    graph: RelationGraph,
    extracted_rows: Sequence[Mapping[str, Any]],
    existing_translations: Mapping[str, Mapping[str, Any]],
    existing_corpus_by_ksha: Mapping[str, Sequence[Mapping[str, Any]]],
    source_db_meta: Mapping[str, Any],
) -> NamingCandidateAnalysis:
    """Evaluate v3 naming candidates, discrepancies, and shared-key exposure deterministically."""
    if not isinstance(snapshot, GlossarySnapshot):
        raise TypeError(f"snapshot must be a GlossarySnapshot, got {type(snapshot).__name__}")
    composer = GlossaryV3DisplayComposer(snapshot)

    rows_by_ksha: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    unit_data_rows: list[Mapping[str, Any]] = []
    secondary_name_rows: list[Mapping[str, Any]] = []

    for row in extracted_rows:
        ksha = str(row["key_collapsed_sha"])
        rows_by_ksha[ksha].append(row)
        pair = (str(row["source_table"]), str(row["field_path"]))
        if pair == ("unit_data", "unit_name"):
            unit_data_rows.append(row)
        elif pair in DETERMINISTIC_UNIT_NAME_FIELDS:
            secondary_name_rows.append(row)

    # Pass 1a: evaluate authoritative unit_data.unit_name rows first regardless of input order.
    evaluated_items: dict[str, dict[str, Any]] = {}
    unit_data_evals: dict[int, tuple[str | None, str]] = {}
    for row in sorted(unit_data_rows, key=lambda r: (str(r["record_key"]), str(r["entry_id"]))):
        item = _evaluate_name_entry(
            snapshot=snapshot,
            composer=composer,
            graph=graph,
            row=row,
            unit_data_evals=unit_data_evals,
        )
        ws_eid = item["workspace_entry_id"]
        evaluated_items[ws_eid] = item
        if item["raw_unit_id"] is not None:
            unit_data_evals[int(item["raw_unit_id"])] = (item["candidate_en"], item["decoded_jp"])

    # Pass 1b: evaluate secondary unit_profile / unit_background name rows independently.
    for row in sorted(
        secondary_name_rows,
        key=lambda r: (str(r["source_table"]), str(r["record_key"]), str(r["entry_id"])),
    ):
        item = _evaluate_name_entry(
            snapshot=snapshot,
            composer=composer,
            graph=graph,
            row=row,
            unit_data_evals=unit_data_evals,
        )
        evaluated_items[item["workspace_entry_id"]] = item

    # Pass 1c: check self existing_translations mismatches and collect per-entry discrepancies.
    discrepancy_records: list[dict[str, Any]] = []
    for ws_eid in sorted(evaluated_items):
        item = evaluated_items[ws_eid]
        for kind in sorted(item["discrepancy_kinds"]):
            discrepancy_records.append(
                {
                    "kind": kind,
                    "severity": "review" if kind in REVIEW_DISCREPANCY_KINDS else "informational",
                    "workspace_entry_id": ws_eid,
                    "source_table": item["source_table"],
                    "field_path": item["field_path"],
                    "record_key": item["record_key"],
                    "raw_unit_id": item["raw_unit_id"],
                    "owner_unit_id": item["owner_unit_id"],
                    "decoded_jp": item["decoded_jp"],
                    "candidate_en": item["candidate_en"],
                    "override_applicability": item["override_applicability"],
                    "unresolved_reason": item["resolution"].unresolved_reason,
                }
            )

        candidate_en = item["candidate_en"]
        tl = existing_translations.get(ws_eid)
        if candidate_en is not None and tl is not None:
            tl_status = str(tl.get("status", ""))
            tl_en = str(tl.get("en_text", ""))
            if tl_status and tl_status != "UNTRANSLATED" and tl_en.strip() and tl_en != candidate_en:
                item["discrepancy_kinds"].add("existing_translation_mismatch")
                discrepancy_records.append(
                    {
                        "kind": "existing_translation_mismatch",
                        "severity": "review",
                        "workspace_entry_id": ws_eid,
                        "source_table": item["source_table"],
                        "field_path": item["field_path"],
                        "record_key": item["record_key"],
                        "decoded_jp": item["decoded_jp"],
                        "candidate_en": candidate_en,
                        "existing_en": tl_en,
                        "existing_status": tl_status,
                        "existing_origin": str(tl.get("origin", "")),
                        "source_sha_matches": str(tl.get("source_sha256", ""))
                        == item["source_sha256"],
                    }
                )

    # Pass 2: group all active post-quarantine rows by key_collapsed_sha.
    name_items_by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in evaluated_items.values():
        name_items_by_ksha[item["key_collapsed_sha"]].append(item)

    shared_key_exposure_records: list[dict[str, Any]] = []
    other_exposure_field_counts: Counter[str] = Counter()
    exposure_class_counts: Counter[str] = Counter()
    keys_with_non_name_exposure = 0
    keys_with_candidate_conflict = 0
    keys_with_identity_ambiguity = 0
    total_other_field_occurrences = 0

    key_exposure_summary: dict[str, dict[str, Any]] = {}

    for ksha in sorted(name_items_by_ksha):
        name_items = sorted(
            name_items_by_ksha[ksha],
            key=lambda x: (
                x["source_table"],
                x["field_path"],
                x["record_key"],
                x["workspace_entry_id"],
            ),
        )
        group_rows = sorted(
            rows_by_ksha[ksha],
            key=lambda r: (
                str(r["source_table"]),
                str(r["field_path"]),
                str(r["record_key"]),
                str(r["entry_id"]),
            ),
        )
        other_rows = [
            r
            for r in group_rows
            if (str(r["source_table"]), str(r["field_path"])) not in DETERMINISTIC_UNIT_NAME_FIELDS
        ]
        candidate_ens = sorted(
            {str(it["candidate_en"]) for it in name_items if it["candidate_en"] is not None}
        )
        has_non_name_exposure = len(other_rows) > 0
        has_candidate_en_conflict = len(candidate_ens) > 1
        has_identity_ambiguity = any(bool(it["has_identity_ambiguity"]) for it in name_items)
        has_resolved = any(it["candidate_en"] is not None for it in name_items)
        has_unresolved = any(it["candidate_en"] is None for it in name_items)
        has_mixed_resolution = has_resolved and has_unresolved

        if has_candidate_en_conflict:
            exposure_class: ExposureClass = "CONFLICT"
        elif not candidate_ens:
            exposure_class = "UNRESOLVED"
        elif has_non_name_exposure:
            exposure_class = "SHARED_EXPOSED"
        elif len(name_items) > 1:
            exposure_class = "NAME_FIELDS_ONLY_SHARED"
        else:
            exposure_class = "UNIQUE"

        exposure_class_counts[exposure_class] += 1
        if has_non_name_exposure:
            keys_with_non_name_exposure += 1
            total_other_field_occurrences += len(other_rows)
        if has_candidate_en_conflict:
            keys_with_candidate_conflict += 1
        if has_identity_ambiguity:
            keys_with_identity_ambiguity += 1

        breakdown: Counter[str] = Counter()
        for r in other_rows:
            field_label = f"{r['source_table']}.{r['field_path']}"
            breakdown[field_label] += 1
            other_exposure_field_counts[field_label] += 1

        other_sample = [
            {
                "workspace_entry_id": str(r["entry_id"]),
                "source_table": str(r["source_table"]),
                "field_path": str(r["field_path"]),
                "record_key": str(r["record_key"]),
                "owner_scope": str(r["owner_scope"]),
            }
            for r in other_rows[:10]
        ]

        key_exposure_summary[ksha] = {
            "exposure_class": exposure_class,
            "has_non_name_exposure": has_non_name_exposure,
            "other_occurrence_count": len(other_rows),
            "has_candidate_en_conflict": has_candidate_en_conflict,
            "has_identity_ambiguity": has_identity_ambiguity,
        }

        if has_candidate_en_conflict:
            for it in name_items:
                it["discrepancy_kinds"].add("candidate_key_en_conflict")
            discrepancy_records.append(
                {
                    "kind": "candidate_key_en_conflict",
                    "severity": "review",
                    "key_collapsed_sha": ksha,
                    "decoded_jp": name_items[0]["decoded_jp"],
                    "conflicting_candidate_ens": candidate_ens,
                    "entries": [
                        {
                            "workspace_entry_id": it["workspace_entry_id"],
                            "source_table": it["source_table"],
                            "field_path": it["field_path"],
                            "record_key": it["record_key"],
                            "candidate_en": it["candidate_en"],
                        }
                        for it in name_items
                    ],
                }
            )

        if has_mixed_resolution:
            for it in name_items:
                it["discrepancy_kinds"].add("mixed_resolved_and_unresolved")
            discrepancy_records.append(
                {
                    "kind": "mixed_resolved_and_unresolved",
                    "severity": "review",
                    "key_collapsed_sha": ksha,
                    "decoded_jp": name_items[0]["decoded_jp"],
                    "candidate_ens": candidate_ens,
                    "entries": [
                        {
                            "workspace_entry_id": it["workspace_entry_id"],
                            "source_table": it["source_table"],
                            "field_path": it["field_path"],
                            "record_key": it["record_key"],
                            "resolved": it["resolved"],
                            "candidate_en": it["candidate_en"],
                            "unresolved_reason": it["resolution"].unresolved_reason,
                        }
                        for it in name_items
                    ],
                }
            )

        if len(candidate_ens) == 1:
            agreed_en = candidate_ens[0]
            resolved_name_items = [it for it in name_items if it["candidate_en"] is not None]

            # Cross-entry neutral observation (exclude self).
            for other_row in group_rows:
                other_ws_eid = str(other_row["entry_id"])
                tl = existing_translations.get(other_ws_eid)
                if tl is None:
                    continue
                tl_status = str(tl.get("status", ""))
                tl_en = str(tl.get("en_text", ""))
                if not tl_status or tl_status == "UNTRANSLATED" or not tl_en.strip():
                    continue
                if tl_en == agreed_en:
                    continue
                # Find resolved name items that are distinct from other_row.
                peer_names = [
                    it for it in resolved_name_items if it["workspace_entry_id"] != other_ws_eid
                ]
                if not peer_names:
                    continue
                for it in peer_names:
                    it["discrepancy_kinds"].add("shared_key_translation_divergence")
                rep = peer_names[0]
                discrepancy_records.append(
                    {
                        "kind": "shared_key_translation_divergence",
                        "severity": "informational",
                        "key_collapsed_sha": ksha,
                        "workspace_entry_id": rep["workspace_entry_id"],
                        "related_workspace_entry_ids": [
                            it["workspace_entry_id"] for it in peer_names
                        ],
                        "other_workspace_entry_id": other_ws_eid,
                        "other_source_table": str(other_row["source_table"]),
                        "other_field_path": str(other_row["field_path"]),
                        "other_record_key": str(other_row["record_key"]),
                        "decoded_jp": rep["decoded_jp"],
                        "candidate_en": agreed_en,
                        "existing_en": tl_en,
                        "existing_status": tl_status,
                        "existing_origin": str(tl.get("origin", "")),
                        "other_entry_source_sha_matches": str(tl.get("source_sha256", ""))
                        == str(other_row["source_sha256"]),
                    }
                )

            # Unscoped literal corpus observation (scoped entries and regexes excluded).
            corpus_hits = sorted(
                existing_corpus_by_ksha.get(ksha, ()),
                key=lambda c: (str(c.get("rel_path", "")), int(c.get("line_no", 0))),
            )
            for hit in corpus_hits:
                corpus_en = str(hit.get("en_value", ""))
                if not corpus_en.strip():
                    corpus_finding_kind = "blank_mapping"
                elif corpus_en != agreed_en:
                    corpus_finding_kind = "en_disagreement"
                else:
                    continue
                for it in resolved_name_items:
                    it["discrepancy_kinds"].add("unscoped_corpus_disagreement")
                rep = resolved_name_items[0]
                discrepancy_records.append(
                    {
                        "kind": "unscoped_corpus_disagreement",
                        "severity": "informational",
                        "corpus_finding_kind": corpus_finding_kind,
                        "key_collapsed_sha": ksha,
                        "workspace_entry_id": rep["workspace_entry_id"],
                        "related_workspace_entry_ids": [
                            it["workspace_entry_id"] for it in resolved_name_items
                        ],
                        "decoded_jp": rep["decoded_jp"],
                        "candidate_en": agreed_en,
                        "corpus_en": corpus_en,
                        "rel_path": str(hit.get("rel_path", "")),
                        "line_no": int(hit.get("line_no", 0)),
                        "ownership": str(hit.get("ownership", "")),
                    }
                )

        if has_non_name_exposure or has_candidate_en_conflict or has_identity_ambiguity or len(name_items) > 1:
            shared_key_exposure_records.append(
                {
                    "key_collapsed_sha": ksha,
                    "decoded_jp": name_items[0]["decoded_jp"],
                    "exposure_class": exposure_class,
                    "has_non_name_exposure": has_non_name_exposure,
                    "has_candidate_en_conflict": has_candidate_en_conflict,
                    "has_identity_ambiguity": has_identity_ambiguity,
                    "candidate_ens": candidate_ens,
                    "name_entry_count": len(name_items),
                    "other_occurrence_count": len(other_rows),
                    "other_fields_breakdown": dict(sorted(breakdown.items())),
                    "name_entries": [
                        {
                            "workspace_entry_id": it["workspace_entry_id"],
                            "source_table": it["source_table"],
                            "field_path": it["field_path"],
                            "record_key": it["record_key"],
                            "resolved": it["resolved"],
                            "candidate_en": it["candidate_en"],
                        }
                        for it in name_items
                    ],
                    "other_entries_sample": other_sample,
                }
            )

    # Pass 3: finalize per-entry context metadata, candidate/unresolved lists, and summary.
    entry_context_meta: dict[str, dict[str, Any]] = {}
    candidates_list: list[dict[str, Any]] = []
    unresolved_list: list[dict[str, Any]] = []

    by_table_counts: dict[str, dict[str, int]] = {}
    by_source_counts: Counter[str] = Counter()
    by_applicability_counts: Counter[str] = Counter()
    by_evidence_class_counts: Counter[str] = Counter()
    discrepancy_counts: Counter[str] = Counter()
    reserved_count = 0
    manual_review_count = 0

    for rec in discrepancy_records:
        discrepancy_counts[str(rec["kind"])] += 1

    for ws_eid in sorted(evaluated_items):
        item = evaluated_items[ws_eid]
        res: DisplayResolution = item["resolution"]
        ksha = item["key_collapsed_sha"]
        exp_info = key_exposure_summary[ksha]

        review_discs = sorted(item["discrepancy_kinds"] & REVIEW_DISCREPANCY_KINDS)
        info_discs = sorted(item["discrepancy_kinds"] & INFORMATIONAL_DISCREPANCY_KINDS)
        has_review_discrepancy = bool(review_discs)
        reserved_from_llm = bool(item["resolved"]) and not has_review_discrepancy
        requires_manual_review = (not bool(item["resolved"])) or has_review_discrepancy

        if reserved_from_llm:
            reserved_count += 1
        if requires_manual_review:
            manual_review_count += 1

        tbl = item["source_table"]
        tbl_bucket = by_table_counts.setdefault(tbl, {"total": 0, "resolved": 0, "unresolved": 0})
        tbl_bucket["total"] += 1
        if item["resolved"]:
            tbl_bucket["resolved"] += 1
        else:
            tbl_bucket["unresolved"] += 1

        by_source_counts[res.source] += 1
        by_applicability_counts[item["override_applicability"]] += 1
        by_evidence_class_counts[item["evidence_class"]] += 1

        meta_block = {
            "deterministic_name_field": True,
            "reserved_from_llm_workpack": reserved_from_llm,
            "requires_manual_review": requires_manual_review,
            "field_role": item["field_role"],
            "resolved": bool(item["resolved"]),
            "candidate_en": item["candidate_en"],
            "resolution_source": res.source,
            "unresolved_reason": res.unresolved_reason,
            "override_kind": item["override_kind"],
            "override_applicability": item["override_applicability"],
            "evidence_class": item["evidence_class"],
            "matched_map_key": item["matched_map_key"],
            "matched_map_key_source": item["matched_map_key_source"],
            "matched_base_entry_ids": list(res.matched_base_entry_ids),
            "matched_variant_entry_ids": list(res.matched_variant_entry_ids),
            "display_ref_entry_id": res.display_ref_entry_id,
            "display_ref_variant_entry_id": res.display_ref_variant_entry_id,
            "review_discrepancies": review_discs,
            "informational_discrepancies": info_discs,
            "shared_key_exposure": dict(exp_info),
        }
        entry_context_meta[ws_eid] = meta_block

        record_summary = {
            "workspace_entry_id": ws_eid,
            "source_table": tbl,
            "field_path": item["field_path"],
            "record_key": item["record_key"],
            "field_role": item["field_role"],
            "raw_unit_id": item["raw_unit_id"],
            "owner_unit_id": item["owner_unit_id"],
            "owner_relation": item["owner_relation"],
            "decoded_jp": item["decoded_jp"],
            "key_collapsed_sha": ksha,
            "resolved": bool(item["resolved"]),
            "candidate_en": item["candidate_en"],
            "resolution_source": res.source,
            "unresolved_reason": res.unresolved_reason,
            "override_kind": item["override_kind"],
            "override_applicability": item["override_applicability"],
            "evidence_class": item["evidence_class"],
            "matched_map_key": item["matched_map_key"],
            "matched_map_key_source": item["matched_map_key_source"],
            "display_ref_entry_id": res.display_ref_entry_id,
            "display_ref_variant_entry_id": res.display_ref_variant_entry_id,
            "reserved_from_llm_workpack": reserved_from_llm,
            "requires_manual_review": requires_manual_review,
            "review_discrepancies": review_discs,
            "informational_discrepancies": info_discs,
            "shared_key_exposure": dict(exp_info),
        }
        if item["resolved"]:
            candidates_list.append(record_summary)
        else:
            unresolved_list.append(record_summary)

    candidates_list.sort(
        key=lambda x: (x["source_table"], x["field_path"], x["record_key"], x["workspace_entry_id"])
    )
    unresolved_list.sort(
        key=lambda x: (x["source_table"], x["field_path"], x["record_key"], x["workspace_entry_id"])
    )
    discrepancy_records.sort(
        key=lambda d: (
            str(d.get("kind", "")),
            str(d.get("source_table", "")),
            str(d.get("record_key", "")),
            str(d.get("key_collapsed_sha", "")),
            str(d.get("workspace_entry_id", "")),
            str(d.get("other_workspace_entry_id", "")),
            str(d.get("rel_path", "")),
            int(d.get("line_no", 0)),
        )
    )

    summary = {
        "deterministic_name_entries_total": len(evaluated_items),
        "candidates_resolved_total": len(candidates_list),
        "unresolved_total": len(unresolved_list),
        "reserved_from_llm_workpack_total": reserved_count,
        "requires_manual_review_total": manual_review_count,
        "unique_name_keys_total": len(name_items_by_ksha),
        "unique_resolved_candidate_keys_total": sum(
            1 for k in name_items_by_ksha if any(it["resolved"] for it in name_items_by_ksha[k])
        ),
        "by_table": {k: by_table_counts[k] for k in sorted(by_table_counts)},
        "by_resolution_source": dict(sorted(by_source_counts.items())),
        "by_override_applicability": dict(sorted(by_applicability_counts.items())),
        "by_evidence_class": dict(sorted(by_evidence_class_counts.items())),
        "discrepancies_total": len(discrepancy_records),
        "discrepancies_by_kind": dict(sorted(discrepancy_counts.items())),
        "shared_keys_with_non_name_exposure": keys_with_non_name_exposure,
        "shared_other_field_occurrences_total": total_other_field_occurrences,
        "shared_keys_with_candidate_en_conflict": keys_with_candidate_conflict,
        "shared_keys_with_identity_ambiguity": keys_with_identity_ambiguity,
        "exposure_class_counts": dict(sorted(exposure_class_counts.items())),
        "other_exposure_fields_breakdown": dict(sorted(other_exposure_field_counts.items())),
    }

    report = {
        "run_metadata": {
            "snapshot_id": None,
            "glossary_path": str(glossary_path) if glossary_path is not None else "",
            "derived_db_path": str(source_db_meta.get("derived_db_path", "")),
        },
        "payload": {
            "scope": "rt03_v3_extraction_naming_candidates",
            "glossary_provenance": {
                "profile": snapshot.profile,
                "schema_version": snapshot.schema_version,
                "contract_revision": snapshot.contract_revision,
                "sha256": snapshot.sha256,
                "updated_at": str(snapshot.data["meta"]["updated_at"]),
            },
            "source_db": {
                "db_sha256": str(source_db_meta.get("db_sha256", "")),
                "game_version": str(source_db_meta.get("game_version", "")),
            },
            "policy": {
                "auto_inserted_translations": False,
                "shared_key_propagation": False,
                "voice_projection": False,
                "sqlite_schema_version": "2",
                "reservation_granularity": "entries.entry_id",
                "consumer_override_policy": "lexical_unique_or_exact_unit_data_surface",
            },
            "summary": summary,
            "candidates": candidates_list,
            "unresolved": unresolved_list,
            "discrepancies": discrepancy_records,
            "shared_key_exposure": shared_key_exposure_records,
        },
    }

    return NamingCandidateAnalysis(
        entry_context_meta=entry_context_meta,
        summary=summary,
        report=report,
    )


def _atomic_write_text(target_path: Path, text: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(tmp_path, target_path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def write_v3_naming_reports(
    reports_dir: Path,
    report: Mapping[str, Any],
) -> tuple[str, str]:
    """Atomically write deterministic ``v3_naming_candidates.json`` and ``.md``."""
    json_path = reports_dir / "v3_naming_candidates.json"
    md_path = reports_dir / "v3_naming_candidates.md"

    json_text = json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(json_path, json_text)

    payload = report["payload"]
    summary = payload["summary"]
    glossary_prov = payload["glossary_provenance"]
    source_db = payload["source_db"]

    lines: list[str] = [
        "# Glossary v3 Extraction Naming Candidates & Shared-Key Exposure Report",
        "",
        f"- **Profile:** `{glossary_prov['profile']}` (schema {glossary_prov['schema_version']}, contract rev {glossary_prov['contract_revision']})",
        f"- **Glossary SHA-256:** `{glossary_prov['sha256']}`",
        f"- **Source DB SHA-256:** `{source_db['db_sha256']}` (version `{source_db['game_version']}`)",
        f"- **Total Deterministic Name Entries:** {summary['deterministic_name_entries_total']:,}",
        f"- **Resolved Candidates:** {summary['candidates_resolved_total']:,} | **Unresolved:** {summary['unresolved_total']:,}",
        f"- **Reserved from LLM Workpack:** {summary['reserved_from_llm_workpack_total']:,} | **Requires Manual Review:** {summary['requires_manual_review_total']:,}",
        f"- **Shared Keys with Non-Name Exposure:** {summary['shared_keys_with_non_name_exposure']:,} ({summary['shared_other_field_occurrences_total']:,} other occurrences)",
        f"- **Candidate EN Conflicts:** {summary['shared_keys_with_candidate_en_conflict']:,} | **Identity Ambiguity Keys:** {summary['shared_keys_with_identity_ambiguity']:,}",
        "",
        "## Coverage by Table",
        "",
        "| Table | Total | Resolved | Unresolved |",
        "|---|---:|---:|---:|",
    ]
    for tbl, counts in summary["by_table"].items():
        lines.append(
            f"| `{tbl}` | {counts['total']:,} | {counts['resolved']:,} | {counts['unresolved']:,} |"
        )

    lines.extend(
        [
            "",
            "## Override Applicability",
            "",
            "| Applicability | Count |",
            "|---|---:|",
        ]
    )
    for app_kind, cnt in summary["by_override_applicability"].items():
        lines.append(f"| `{app_kind}` | {cnt:,} |")

    lines.extend(
        [
            "",
            "## Discrepancies by Kind",
            "",
            "| Kind | Severity | Count |",
            "|---|---|---:|",
        ]
    )
    for kind, cnt in summary["discrepancies_by_kind"].items():
        sev = "review" if kind in REVIEW_DISCREPANCY_KINDS else "informational"
        lines.append(f"| `{kind}` | `{sev}` | {cnt:,} |")

    lines.extend(
        [
            "",
            "## Non-Name Shared-Key Exposure Breakdown",
            "",
            "| Target Table.Field | Occurrences |",
            "|---|---:|",
        ]
    )
    for fld, cnt in summary["other_exposure_fields_breakdown"].items():
        lines.append(f"| `{fld}` | {cnt:,} |")

    _atomic_write_text(md_path, "\n".join(lines) + "\n")
    return str(json_path), str(md_path)


@dataclass(frozen=True, slots=True)
class V3NameEntryMeta:
    """Validated subset of ``context_json['glossary_v3_name']`` for downstream safety gates."""

    deterministic_name_field: bool
    reserved_from_llm_workpack: bool
    requires_manual_review: bool
    resolved: bool
    candidate_en: str | None
    review_discrepancies: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class V3KeyNameConstraints:
    """Aggregated v3 deterministic-name constraints across a full active XUAT key group."""

    reserved_candidates: tuple[str, ...]
    reserved_entry_ids: tuple[str, ...]
    manual_review_entry_ids: tuple[str, ...]


def parse_v3_name_entry_meta(
    entry: Mapping[str, Any],
    *,
    active_snapshot_id: int,
) -> V3NameEntryMeta | None:
    """Strictly parse ``glossary_v3_name`` metadata for an active v3 row (fail-closed)."""
    if type(active_snapshot_id) is not int:
        raise TypeError(
            f"active_snapshot_id must be an exact int, got {type(active_snapshot_id).__name__}"
        )
    eid = str(entry.get("entry_id", "<unknown>"))
    last_sid = entry.get("last_snapshot_id")
    if type(last_sid) is not int or last_sid != active_snapshot_id:
        raise GlossaryV3Error(
            "snapshot_mismatch",
            f"entry[{eid}].last_snapshot_id",
            f"expected active snapshot_id={active_snapshot_id}, got {last_sid!r}",
        )

    raw_ctx = entry.get("context_json")
    if raw_ctx is None:
        return None
    if isinstance(raw_ctx, str):
        if not raw_ctx.strip():
            return None
        try:
            parsed = json.loads(raw_ctx)
        except json.JSONDecodeError as exc:
            raise GlossaryV3Error(
                "invalid_context_json",
                f"entry[{eid}].context_json",
                f"malformed JSON: {exc.msg}",
            ) from exc
        if not isinstance(parsed, dict):
            raise GlossaryV3Error(
                "invalid_context_json",
                f"entry[{eid}].context_json",
                "expected JSON object",
            )
        ctx: Mapping[str, Any] = parsed
    elif isinstance(raw_ctx, Mapping):
        ctx = raw_ctx
    else:
        raise GlossaryV3Error(
            "invalid_context_json",
            f"entry[{eid}].context_json",
            f"expected str or mapping, got {type(raw_ctx).__name__}",
        )

    if "glossary_v3_name" not in ctx:
        return None
    v3_meta = ctx["glossary_v3_name"]
    if not isinstance(v3_meta, Mapping):
        raise GlossaryV3Error(
            "invalid_context_json",
            f"entry[{eid}].context_json.glossary_v3_name",
            "expected JSON object",
        )

    def _req_bool(key: str) -> bool:
        val = v3_meta.get(key)
        if type(val) is not bool:
            raise GlossaryV3Error(
                "invalid_context_json",
                f"entry[{eid}].context_json.glossary_v3_name.{key}",
                f"expected bool, got {val!r}",
            )
        return val

    det = _req_bool("deterministic_name_field")
    reserved = _req_bool("reserved_from_llm_workpack")
    manual_rev = _req_bool("requires_manual_review")
    resolved = _req_bool("resolved")

    cand_raw = v3_meta.get("candidate_en")
    if cand_raw is not None and type(cand_raw) is not str:
        raise GlossaryV3Error(
            "invalid_context_json",
            f"entry[{eid}].context_json.glossary_v3_name.candidate_en",
            f"expected str or None, got {type(cand_raw).__name__}",
        )
    cand_en = cand_raw.strip() if isinstance(cand_raw, str) else None
    if cand_en == "":
        cand_en = None

    discs_raw = v3_meta.get("review_discrepancies", [])
    if not isinstance(discs_raw, list) or not all(type(x) is str for x in discs_raw):
        raise GlossaryV3Error(
            "invalid_context_json",
            f"entry[{eid}].context_json.glossary_v3_name.review_discrepancies",
            "expected list of strings",
        )

    if reserved and (not resolved or not cand_en):
        raise GlossaryV3Error(
            "invalid_context_json",
            f"entry[{eid}].context_json.glossary_v3_name",
            "reserved_from_llm_workpack=True requires resolved=True and non-empty candidate_en",
        )

    return V3NameEntryMeta(
        deterministic_name_field=det,
        reserved_from_llm_workpack=reserved,
        requires_manual_review=manual_rev,
        resolved=resolved,
        candidate_en=cand_en,
        review_discrepancies=tuple(discs_raw),
    )


def summarize_v3_key_name_constraints(
    rows: Sequence[Mapping[str, Any]],
    meta_by_eid: Mapping[str, V3NameEntryMeta | None],
) -> V3KeyNameConstraints:
    """Aggregate reserved deterministic-name and manual-review constraints for one key group."""
    reserved_cands: set[str] = set()
    reserved_eids: list[str] = []
    manual_rev_eids: list[str] = []
    for r in rows:
        eid = str(r["entry_id"])
        meta = meta_by_eid.get(eid)
        if meta is None:
            continue
        if meta.reserved_from_llm_workpack and meta.candidate_en:
            reserved_cands.add(meta.candidate_en)
            reserved_eids.append(eid)
        if meta.requires_manual_review:
            manual_rev_eids.append(eid)
    return V3KeyNameConstraints(
        reserved_candidates=tuple(sorted(reserved_cands)),
        reserved_entry_ids=tuple(sorted(set(reserved_eids))),
        manual_review_entry_ids=tuple(sorted(set(manual_rev_eids))),
    )
