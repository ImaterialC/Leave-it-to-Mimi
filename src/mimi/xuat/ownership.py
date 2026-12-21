"""Corpus-wide key-level ownership resolver and export conflict hard-fail gate."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.config import (
    GLOSSARY_PROFILE_V3,
    NewlineStripConfig,
    strip_lhs_newlines,
)
from mimi.db.store import WorkspaceStore
from mimi.extract.global_masterdb import GLOBAL_MASTERDB_ORIGIN, GLOBAL_SOURCE_TAG_RE
from mimi.extract.glossary_sync import WorkspaceSnapshotInfo, inspect_latest_workspace_snapshot
from mimi.extract.glossary_v3_candidates import (
    V3NameEntryMeta,
    parse_v3_name_entry_meta,
    summarize_v3_key_name_constraints,
)
from mimi.extract.relations import UNIT_CONSOLIDATED_TABLES
from mimi.workpack.materialize import V3_DETERMINISTIC_ORIGIN

from .lookup_forms import compute_four_forms
from .patterns import PatternPreflightResult, PatternRule, preflight_pattern_rules

MANAGED_ROOT = "0_MasterDB"
SHARED_REL_PATH = f"{MANAGED_ROOT}/Z_Shared.txt"
UNITS_SUBDIR = f"{MANAGED_ROOT}/Units"


@dataclass(frozen=True, slots=True)
class DriftedEntry:
    entry_id: str
    rel_path: str
    category: str
    unit_id: int | None
    reason: str


@dataclass(slots=True)
class ExportConflict:
    kind: str  # literal | skill_action_regex | protected_human_conflict | v3_reserved_name_conflict | v3_manual_review_name_conflict
    key_preview: str
    distinct_en: list[str]
    entry_ids: list[str]
    tables: list[str]
    resolution_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "key_preview": self.key_preview,
            "distinct_en": self.distinct_en,
            "entry_ids": self.entry_ids,
            "tables": self.tables,
        }
        if self.resolution_hint:
            out["resolution_hint"] = self.resolution_hint
        return out


class ExportConflictError(RuntimeError):
    """Raised when identical 4-form keys or skill_action templates violate export agreement."""

    def __init__(self, conflicts: list[ExportConflict]) -> None:
        self.conflicts = conflicts
        parts: list[str] = []
        for c in conflicts[:5]:
            if len(c.distinct_en) > 1:
                summary = f"[{c.kind}] {c.key_preview!r} -> {len(c.distinct_en)} variants ({c.distinct_en[:2]})"
            else:
                summary = f"[{c.kind}] {c.key_preview!r} ({c.distinct_en[:1]})"
            if c.resolution_hint:
                summary = f"{summary} — {c.resolution_hint}"
            parts.append(summary)
        super().__init__(
            f"Export blocked: {len(conflicts)} divergent translation conflict(s) detected. {'; '.join(parts)}"
        )


@dataclass(slots=True)
class RoutedItem:
    rel_path: str
    category: str
    unit_id: int | None
    kind: str  # literal | skill_action_regex | pattern_rule
    source_table: str
    field_path: str
    record_group_key: str
    field_order: int
    decoded_jp: str
    en_text: str
    entry_ids: list[str] = field(default_factory=list)
    pattern_rule: PatternRule | None = None
    source_categories: frozenset[str] = field(default_factory=frozenset)
    source_fields: frozenset[str] = field(default_factory=frozenset)
    is_deterministic_only: bool = False
    global_source_tag: str = ""


@dataclass(slots=True)
class OwnershipPlan:
    items_by_file: dict[str, list[RoutedItem]] = field(default_factory=dict)
    file_meta: dict[str, tuple[str, int | None]] = field(default_factory=dict)
    covered_entry_ids: dict[str, str] = field(default_factory=dict)
    all_active_target_files: set[str] = field(default_factory=set)
    drifted_entries: list[DriftedEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _group_sort_key(record_group_key: str) -> tuple[str, int, str]:
    """Sort record_group_key numerically when suffix is an integer (e.g. equipment_data|101011)."""
    if "|" in record_group_key:
        prefix, tail = record_group_key.split("|", 1)
        try:
            return (prefix, int(tail), "")
        except ValueError:
            return (prefix, 0, tail)
    return ("", 0, record_group_key)


def _determine_key_destination(
    rows: list[dict[str, Any]],
    unit_stems: dict[int, str],
    playable_units: set[int],
    entry_links: dict[str, set[int]],
) -> tuple[str, str, int | None]:
    """Return (rel_path, category, unit_id) for all active DB occurrences of one canonical key/template."""
    all_tables = {str(r["source_table"]) for r in rows}
    all_unit_consolidated = all_tables <= UNIT_CONSOLIDATED_TABLES

    if all_unit_consolidated:
        # True single-unit iff EVERY occurrence belongs to the exact same single playable unit
        owner_units: set[int] = set()
        has_unowned = False
        for r in rows:
            eid = str(r["entry_id"])
            linked = {u for u in entry_links.get(eid, set()) if u in playable_units}
            p_uid = r["primary_unit_id"]
            if p_uid is not None and int(p_uid) in playable_units:
                linked.add(int(p_uid))
            if not linked:
                has_unowned = True
            else:
                owner_units.update(linked)
        if len(owner_units) == 1 and not has_unowned:
            uid = next(iter(owner_units))
            stem = unit_stems.get(uid, f"Unit_{uid}")
            return f"{UNITS_SUBDIR}/{stem}.txt", "Units", uid
        return SHARED_REL_PATH, "Shared", None

    # If any occurrence is in a unit-consolidated table AND another is in a catalog table -> Z_Shared.txt
    if all_tables & UNIT_CONSOLIDATED_TABLES:
        return SHARED_REL_PATH, "Shared", None

    # Non-unit catalog keys: single category -> 0_MasterDB/<Category>.txt, cross-category -> Z_Shared.txt
    stems = {
        str(r["file_stem_hint"] or r["category"]).strip()
        for r in rows
    }
    cats = {str(r["category"]) for r in rows}
    if len(stems) == 1 and len(cats) == 1:
        stem = next(iter(stems))
        cat = next(iter(cats))
        return f"{MANAGED_ROOT}/{stem}.txt", cat, None
    return SHARED_REL_PATH, "Shared", None


def resolve_corpus_ownership(
    *,
    store: WorkspaceStore,
    allowed_statuses: list[str],
    pattern_rules: list[PatternRule] | None = None,
    verify_dotnet: bool = False,
    include_skill_action_regex: bool = False,
    include_skill_action_literals: bool = False,
    newline_strip: NewlineStripConfig | None = None,
    snapshot_info: WorkspaceSnapshotInfo | None = None,
    defer_manual_review_names: bool = False,
    populated_skill_units: set[int] | None = None,
) -> OwnershipPlan:
    """Compute corpus-wide key-level routing over ALL active DB entries + hard-fail conflict gate."""
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    active_snap = snapshot_info if snapshot_info is not None else inspect_latest_workspace_snapshot(store)
    is_v3 = active_snap is not None and active_snap.profile == GLOSSARY_PROFILE_V3

    unit_stems: dict[int, str] = {}
    playable_units: set[int] = set()
    for r in store.conn.execute("SELECT unit_id, file_stem FROM units").fetchall():
        uid = int(r["unit_id"])
        unit_stems[uid] = str(r["file_stem"])
    # Determine playable units from active SINGLE_UNIT entries + units table
    for r in store.conn.execute(
        "SELECT DISTINCT primary_unit_id FROM entries WHERE presence_status = 'ACTIVE' AND owner_scope = 'SINGLE_UNIT' AND primary_unit_id IS NOT NULL"
    ).fetchall():
        playable_units.add(int(r["primary_unit_id"]))

    entry_links: dict[str, set[int]] = defaultdict(set)
    for r in store.conn.execute("SELECT entry_id, unit_id FROM entry_unit_links").fetchall():
        entry_links[str(r["entry_id"])].add(int(r["unit_id"]))

    # Load ALL active entries (with optional translation) so key sharing is ALWAYS computed corpus-wide
    sa_lit_filter = (
        ""
        if include_skill_action_literals
        else "AND NOT (e.source_table = 'skill_action' AND e.field_path IN ('description', 'level_up_disp') AND e.export_mode != 'skill_action_regex')"
    )
    all_rows = [
        dict(r)
        for r in store.conn.execute(
            f"""
            SELECT
                e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
                e.folder_name, e.file_stem_hint, e.export_mode, e.owner_scope,
                e.primary_unit_id, e.decoded_jp, e.record_group_key, e.field_order,
                e.key_collapsed_sha, e.source_sha256, e.context_json, e.last_snapshot_id,
                t.en_text, t.status AS tl_status, t.source_sha256 AS tl_source_sha256,
                t.origin AS tl_origin, t.origin_ref AS tl_origin_ref
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
              {sa_lit_filter}
            ORDER BY e.source_table, e.record_group_key, e.field_order, e.entry_id
            """
        ).fetchall()
    ]

    v3_meta_by_eid: dict[str, V3NameEntryMeta | None] = {}
    if is_v3:
        assert active_snap is not None
        for r in all_rows:
            v3_meta_by_eid[str(r["entry_id"])] = parse_v3_name_entry_meta(
                r, active_snapshot_id=active_snap.snapshot_id
            )

    allowed_set = set(allowed_statuses)
    approved_only_mode = allowed_set == {"APPROVED"}

    def _is_drifted(row: dict[str, Any]) -> bool:
        return str(row.get("tl_source_sha256") or "") != str(row["source_sha256"])

    def _effective_lhs_jp(row: dict[str, Any]) -> str:
        jp = str(row["decoded_jp"])
        if nl_cfg.should_strip_lhs(str(row["source_table"]), str(row["field_path"])):
            return strip_lhs_newlines(jp)
        return jp

    def _effective_ksha(row: dict[str, Any]) -> str:
        jp = str(row["decoded_jp"])
        if nl_cfg.should_strip_lhs(str(row["source_table"]), str(row["field_path"])):
            stripped = strip_lhs_newlines(jp)
            if stripped != jp:
                return compute_four_forms(stripped).trimmed_collapsed_sha
        return str(row["key_collapsed_sha"]) or compute_four_forms(jp).trimmed_collapsed_sha

    # Known translated literal shas (non-drifted eligible DB translations + indexed unmanaged corpus)
    known_literal_shas: set[str] = set()
    for r in all_rows:
        if (
            r["export_mode"] != "skill_action_regex"
            and r["tl_status"] in allowed_set
            and str(r["en_text"] or "").strip()
            and not _is_drifted(r)
        ):
            raw_ksha = str(r["key_collapsed_sha"]) or compute_four_forms(str(r["decoded_jp"])).trimmed_collapsed_sha
            known_literal_shas.add(raw_ksha)
            known_literal_shas.add(_effective_ksha(r))
    for r in store.conn.execute(
        """
        SELECT DISTINCT ce.form_trim_collapsed_sha
        FROM tl_corpus_entries ce
        JOIN tl_corpus_files cf ON cf.file_id = ce.file_id
        WHERE cf.ownership = 'UNMANAGED' AND ce.scope_json IS NULL
        """
    ).fetchall():
        known_literal_shas.add(str(r["form_trim_collapsed_sha"]))

    pf: PatternPreflightResult = preflight_pattern_rules(
        store=store,
        rules=pattern_rules or [],
        known_literal_shas=known_literal_shas,
        verify_dotnet=verify_dotnet,
    )

    plan = OwnershipPlan(
        covered_entry_ids=dict(pf.covered_entry_ids),
        warnings=list(pf.warnings),
    )

    # Build FULL active literal groups BEFORE pattern-rule or status filtering so siblings remain visible
    all_literal_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    regex_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped_sa_total = 0
    skipped_sa_eligible = 0

    for r in all_rows:
        if r["export_mode"] == "skill_action_regex":
            if str(r["entry_id"]) in pf.covered_entry_ids:
                continue
            if not include_skill_action_regex:
                skipped_sa_total += 1
                if r["tl_status"] in allowed_set and str(r["en_text"] or "").strip():
                    skipped_sa_eligible += 1
                continue
            regex_groups[str(r["decoded_jp"])].append(r)
        else:
            ksha = _effective_ksha(r)
            all_literal_groups[ksha].append(r)

    if not include_skill_action_regex and skipped_sa_total > 0:
        plan.warnings.append(
            f"Skipped {skipped_sa_total} skill_action_regex entry/entries "
            f"({skipped_sa_eligible} eligible at current min_status): "
            "skill_action regex export is disabled by default until multi-action "
            "_detailTextList assembly parity is verified; pass --include-skill-action-regex "
            "to opt in (see docs/ledger/PLUGINS_AND_SKILL_HOOKS.md)."
        )

    conflicts: list[ExportConflict] = []
    items_by_file: dict[str, list[RoutedItem]] = defaultdict(list)
    file_meta: dict[str, tuple[str, int | None]] = {}

    # Emit active curated pattern rules into Z_Shared.txt
    if pf.active_rules:
        plan.all_active_target_files.add(SHARED_REL_PATH)
        file_meta[SHARED_REL_PATH] = ("Shared", None)
        for rule in pf.active_rules:
            items_by_file[SHARED_REL_PATH].append(
                RoutedItem(
                    rel_path=SHARED_REL_PATH,
                    category="Shared",
                    unit_id=None,
                    kind="pattern_rule",
                    source_table=",".join(rule.target_tables),
                    field_path=rule.rule_id,
                    record_group_key=f"pattern|{rule.rule_id}",
                    field_order=999999,
                    decoded_jp=rule.pattern,
                    en_text=rule.replacement,
                    entry_ids=[eid for eid, rid in pf.covered_entry_ids.items() if rid == rule.rule_id],
                    pattern_rule=rule,
                )
            )

    def _is_protected_human(row: dict[str, Any]) -> bool:
        en_val = str(row.get("en_text") or "").strip()
        if not en_val or _is_drifted(row):
            return False
        st = str(row.get("tl_status") or "")
        if st == "APPROVED":
            return True
        if str(row.get("tl_origin") or "") == "human":
            if st == "REVIEWED":
                return True
            if st == "DRAFT" and not approved_only_mode:
                return True
        return False

    # Resolve literal groups against FULL active membership
    for _ksha, full_grp in all_literal_groups.items():
        uncovered_grp = [r for r in full_grp if str(r["entry_id"]) not in pf.covered_entry_ids]
        if not uncovered_grp:
            continue
        rel_path, cat, uid = _determine_key_destination(uncovered_grp, unit_stems, playable_units, entry_links)
        plan.all_active_target_files.add(rel_path)

        eligible: list[dict[str, Any]] = []
        for r in uncovered_grp:
            if r["tl_status"] not in allowed_set or not str(r["en_text"] or "").strip():
                continue
            if _is_drifted(r):
                plan.drifted_entries.append(
                    DriftedEntry(
                        entry_id=str(r["entry_id"]),
                        rel_path=rel_path,
                        category=cat,
                        unit_id=uid,
                        reason="Translation source_sha256 differs from active entry source_sha256",
                    )
                )
                continue
            eligible.append(r)

        if not eligible:
            continue

        distinct_ens = sorted({str(r["en_text"]).strip() for r in eligible})
        if len(distinct_ens) > 1:
            conflicts.append(
                ExportConflict(
                    kind="literal",
                    key_preview=str(eligible[0]["decoded_jp"])[:80],
                    distinct_en=distinct_ens,
                    entry_ids=[str(r["entry_id"]) for r in eligible],
                    tables=sorted({f"{r['source_table']}.{r['field_path']}" for r in eligible}),
                    resolution_hint="Align all eligible translations for this shared key to a single EN value.",
                )
            )
            continue

        chosen_en = distinct_ens[0]
        full_tables = sorted({f"{r['source_table']}.{r['field_path']}" for r in full_grp})
        key_preview = str(eligible[0]["decoded_jp"])[:80]

        # Protected human divergence check across full_grp (incl. pattern-covered rows)
        divergent_protected = [
            r for r in full_grp if _is_protected_human(r) and str(r["en_text"]).strip() != chosen_en
        ]
        if divergent_protected:
            prot_vals = sorted({str(r["en_text"]).strip() for r in divergent_protected})
            conflicts.append(
                ExportConflict(
                    kind="protected_human_conflict",
                    key_preview=key_preview,
                    distinct_en=sorted({chosen_en, *prot_vals}),
                    entry_ids=sorted({str(r["entry_id"]) for r in (*eligible, *divergent_protected)}),
                    tables=full_tables,
                    resolution_hint="Reconcile sibling translation with protected APPROVED/human row(s).",
                )
            )
            continue

        # v3 deterministic-name & manual-review constraints across full_grp
        if is_v3:
            nc = summarize_v3_key_name_constraints(full_grp, v3_meta_by_eid)
            if nc.reserved_candidates and (
                len(nc.reserved_candidates) > 1 or nc.reserved_candidates[0] != chosen_en
            ):
                hint = (
                    f"Align shared key translation to reserved candidate_en {nc.reserved_candidates[0]!r}."
                    if len(nc.reserved_candidates) == 1
                    else f"Conflicting reserved candidate_en values: {list(nc.reserved_candidates)}."
                )
                conflicts.append(
                    ExportConflict(
                        kind="v3_reserved_name_conflict",
                        key_preview=key_preview,
                        distinct_en=sorted({chosen_en, *nc.reserved_candidates}),
                        entry_ids=sorted({str(r["entry_id"]) for r in eligible} | set(nc.reserved_entry_ids)),
                        tables=full_tables,
                        resolution_hint=hint,
                    )
                )
                continue

            if nc.manual_review_entry_ids:
                by_eid = {str(r["entry_id"]): r for r in full_grp}
                unresolved_rev_ids = [
                    eid
                    for eid in nc.manual_review_entry_ids
                    if not (
                        eid in by_eid
                        and by_eid[eid]["tl_status"] == "APPROVED"
                        and not _is_drifted(by_eid[eid])
                        and str(by_eid[eid]["en_text"] or "").strip() == chosen_en
                    )
                ]
                if unresolved_rev_ids:
                    if defer_manual_review_names:
                        plan.warnings.append(
                            f"Deferred manual-review name key {key_preview!r} ({len(unresolved_rev_ids)} entry/entries)"
                        )
                        continue
                    sample_ids = ", ".join(unresolved_rev_ids[:5])
                    conflicts.append(
                        ExportConflict(
                            kind="v3_manual_review_name_conflict",
                            key_preview=key_preview,
                            distinct_en=[chosen_en],
                            entry_ids=sorted({str(r["entry_id"]) for r in eligible} | set(unresolved_rev_ids)),
                            tables=full_tables,
                            resolution_hint=f"Review and approve manual-review entry_id(s): {sample_ids} with matching EN {chosen_en!r}.",
                        )
                    )
                    continue

        rep = eligible[0]
        global_tag = ""
        if all(str(r.get("tl_origin") or "") == GLOBAL_MASTERDB_ORIGIN for r in eligible):
            tags = {
                str(r.get("tl_origin_ref") or "").split(":", 1)[0].strip()
                for r in eligible
            }
            if len(tags) == 1:
                candidate_tag = next(iter(tags))
                if GLOBAL_SOURCE_TAG_RE.fullmatch(candidate_tag):
                    global_tag = candidate_tag
        file_meta[rel_path] = (cat, uid)
        items_by_file[rel_path].append(
            RoutedItem(
                rel_path=rel_path,
                category=cat,
                unit_id=uid,
                kind="literal",
                source_table=str(rep["source_table"]),
                field_path=str(rep["field_path"]),
                record_group_key=str(rep["record_group_key"] or f"{rep['source_table']}|{rep['record_key']}"),
                field_order=int(rep["field_order"] or 0),
                decoded_jp=_effective_lhs_jp(rep),
                en_text=chosen_en,
                entry_ids=[str(r["entry_id"]) for r in eligible],
                source_categories=frozenset(str(r["category"]) for r in eligible),
                source_fields=frozenset(f"{r['source_table']}.{r['field_path']}" for r in eligible),
                is_deterministic_only=all(
                    str(r.get("tl_origin") or "") == V3_DETERMINISTIC_ORIGIN for r in eligible
                ),
                global_source_tag=global_tag,
            )
        )

    # Resolve skill_action regex template groups
    for tpl_jp, grp in regex_groups.items():
        rel_path, cat, uid = _determine_key_destination(grp, unit_stems, playable_units, entry_links)
        plan.all_active_target_files.add(rel_path)

        eligible = []
        for r in grp:
            if r["tl_status"] not in allowed_set or not str(r["en_text"] or "").strip():
                continue
            if _is_drifted(r):
                plan.drifted_entries.append(
                    DriftedEntry(
                        entry_id=str(r["entry_id"]),
                        rel_path=rel_path,
                        category=cat,
                        unit_id=uid,
                        reason="Translation source_sha256 differs from active entry source_sha256",
                    )
                )
                continue
            eligible.append(r)

        if not eligible:
            continue
        distinct_ens = sorted({str(r["en_text"]).strip() for r in eligible})
        if len(distinct_ens) > 1:
            conflicts.append(
                ExportConflict(
                    kind="skill_action_regex",
                    key_preview=tpl_jp[:80],
                    distinct_en=distinct_ens,
                    entry_ids=[str(r["entry_id"]) for r in eligible],
                    tables=sorted({f"{r['source_table']}.{r['field_path']}" for r in eligible}),
                )
            )
            continue

        rep = eligible[0]
        file_meta[rel_path] = (cat, uid)
        items_by_file[rel_path].append(
            RoutedItem(
                rel_path=rel_path,
                category=cat,
                unit_id=uid,
                kind="skill_action_regex",
                source_table=str(rep["source_table"]),
                field_path=str(rep["field_path"]),
                record_group_key=str(rep["record_group_key"] or f"{rep['source_table']}|{rep['record_key']}"),
                field_order=int(rep["field_order"] or 0),
                decoded_jp=tpl_jp,
                en_text=distinct_ens[0],
                entry_ids=[str(r["entry_id"]) for r in eligible],
                source_categories=frozenset(str(r["category"]) for r in eligible),
                is_deterministic_only=all(
                    str(r.get("tl_origin") or "") == V3_DETERMINISTIC_ORIGIN for r in eligible
                ),
            )
        )

    if conflicts:
        raise ExportConflictError(conflicts)

    # Fold standalone auto-materialized glossary_v3_deterministic unit names into Z_Shared.txt
    # until the unit has real translated content or verified single-unit skill effects.
    skill_units = populated_skill_units or set()
    sparse_unit_paths: list[str] = []
    for rel_path, items in items_by_file.items():
        if not rel_path.startswith(f"{UNITS_SUBDIR}/"):
            continue
        _cat, uid = file_meta.get(rel_path, ("Units", None))
        if uid is not None and uid in skill_units:
            continue
        if items and all(it.kind == "literal" and it.is_deterministic_only for it in items):
            sparse_unit_paths.append(rel_path)

    if sparse_unit_paths:
        file_meta[SHARED_REL_PATH] = ("Shared", None)
        plan.all_active_target_files.add(SHARED_REL_PATH)
        for rel_path in sparse_unit_paths:
            moved = items_by_file.pop(rel_path)
            file_meta.pop(rel_path, None)
            plan.all_active_target_files.discard(rel_path)
            for it in moved:
                it.rel_path = SHARED_REL_PATH
                it.category = "Shared"
                it.unit_id = None
                items_by_file[SHARED_REL_PATH].append(it)

    # Deterministic per-file ordering:
    # - Non-unit catalogs: pair sibling fields adjacently via (record_group_key numeric, field_order)
    # - Unit files: group by table/field_order then record_group_key; regexes at bottom sorted general->specific
    for rel_path, items in items_by_file.items():
        if rel_path.startswith(f"{UNITS_SUBDIR}/") or rel_path == SHARED_REL_PATH:
            items.sort(
                key=lambda x: (
                    0 if x.kind == "literal" else (1 if x.kind == "pattern_rule" else 2),
                    x.field_order // 1000,
                    _group_sort_key(x.record_group_key),
                    x.field_order,
                    len(x.decoded_jp),  # shorter/more general regexes first -> specific at bottom
                    x.decoded_jp,
                )
            )
        else:
            items.sort(
                key=lambda x: (
                    0 if x.kind == "literal" else 1,
                    x.field_order // 1000,
                    _group_sort_key(x.record_group_key),
                    x.field_order,
                    x.decoded_jp,
                )
            )

    plan.items_by_file = dict(items_by_file)
    plan.file_meta = file_meta
    return plan
