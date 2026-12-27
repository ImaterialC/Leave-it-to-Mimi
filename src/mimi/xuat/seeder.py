"""Conservative 4-form seeder from indexed PriconneRe-TL entries into mimi.db."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from mimi.config import GLOSSARY_PROFILE_V4, NewlineStripConfig
from mimi.db.readonly_snapshot import GlossaryProfileError, inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.text_utils import extract_placeholders, extract_rich_tags
from mimi.glossary.contexts import resolve_entry_context
from mimi.glossary.placeholder import GlossaryPlaceholderEngine
from mimi.glossary.staged import ActiveGlossaryV4
from mimi.workpack.materialize import (
    V4KeyNameConstraints,
    V4NameEntryMeta,
    parse_v4_name_entry_meta,
    summarize_v4_key_name_constraints,
)
from mimi.workpack.validator import evaluate_v4_avoid_rules

from .codec import XuatCodecError, escape_xuat_field
from .lookup_forms import compute_four_forms, effective_lhs
from .rhs_scanner import scan_raw_xuat_line_rhs, scan_translation_rhs, validate_rich_tag_nesting


@dataclass(slots=True)
class SeedResult:
    candidates_checked: int
    seeded_count: int
    skipped_conflict: int
    skipped_placeholder_mismatch: int
    skipped_hazard: int
    already_translated: int
    skipped_rhs_guard: int = 0
    skipped_tag_nesting: int = 0
    skipped_v3_name_conflict: int = 0
    skipped_v3_manual_review: int = 0
    skipped_v3_avoid_error: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidates_checked": self.candidates_checked,
            "seeded_count": self.seeded_count,
            "skipped_conflict": self.skipped_conflict,
            "skipped_placeholder_mismatch": self.skipped_placeholder_mismatch,
            "skipped_hazard": self.skipped_hazard,
            "skipped_rhs_guard": self.skipped_rhs_guard,
            "skipped_tag_nesting": self.skipped_tag_nesting,
            "skipped_v3_name_conflict": self.skipped_v3_name_conflict,
            "skipped_v3_manual_review": self.skipped_v3_manual_review,
            "skipped_v3_avoid_error": self.skipped_v3_avoid_error,
            "already_translated": self.already_translated,
        }


STORY_TITLE_TABLES = frozenset(
    {
        "story_detail",
        "event_story_detail",
        "dear_story_detail",
        "tower_story_detail",
        "seven_story_data",
    }
)
CURATED_STORY_TITLES_REL = "en_story_titles.txt"


def seed_from_corpus(
    store: WorkspaceStore,
    *,
    glossary: ActiveGlossaryV4 | None = None,
    newline_strip: NewlineStripConfig | None = None,
) -> SeedResult:
    """Seed UNTRANSLATED active entries from unscoped UNMANAGED PriconneRe-TL keys under Glossary v4."""
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    snap_info = inspect_latest_workspace_snapshot(store)
    is_v4 = snap_info is not None and snap_info.profile == GLOSSARY_PROFILE_V4
    if glossary is not None:
        if not isinstance(glossary, ActiveGlossaryV4):
            raise GlossaryProfileError(
                f"seed_from_corpus glossary must be ActiveGlossaryV4 or None, got {type(glossary).__name__}"
            )
        if not is_v4 or snap_info is None or glossary.tree_sha256 != snap_info.glossary_sha256:
            raise GlossaryProfileError(
                "seed_from_corpus received a Glossary v4 snapshot that does not match the active workspace snapshot"
            )

    # Load all unscoped unmanaged/legacy corpus entries grouped by exact & collapsed hashes
    exact_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    collapsed_map: dict[str, list[dict[str, Any]]] = defaultdict(list)

    corpus_rows = store.conn.execute(
        """
        SELECT
            ce.form_exact_sha,
            ce.form_trim_collapsed_sha,
            ce.en_value,
            ce.has_percent3d_hazard,
            ce.line_no,
            cf.rel_path
        FROM tl_corpus_entries ce
        JOIN tl_corpus_files cf ON cf.file_id = ce.file_id
        WHERE cf.ownership IN ('UNMANAGED', 'LEGACY_RENAMED')
          AND ce.scope_json IS NULL
        """
    ).fetchall()

    for r in corpus_rows:
        item = dict(r)
        exact_map[str(r["form_exact_sha"])].append(item)
        collapsed_map[str(r["form_trim_collapsed_sha"])].append(item)

    active_rows = [
        dict(r)
        for r in store.conn.execute(
            """
            SELECT
                e.entry_id,
                e.source_table,
                e.field_path,
                e.category,
                e.decoded_jp,
                e.source_sha256,
                e.key_collapsed_sha,
                e.context_json,
                e.last_snapshot_id,
                e.placeholders_json,
                e.tags_json,
                t.status AS tl_status
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
            """
        ).fetchall()
    ]

    v3_constraints_by_ksha: dict[str, V4KeyNameConstraints] = {}
    v4_engine: GlossaryPlaceholderEngine | None = None
    if is_v4:
        assert snap_info is not None
        meta_by_eid: dict[str, V4NameEntryMeta | None] = {}
        groups_by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in active_rows:
            meta_by_eid[str(r["entry_id"])] = parse_v4_name_entry_meta(r)
            for key in {compute_four_forms(lhs).trimmed_collapsed_sha
                        for lhs in (str(r["decoded_jp"]), effective_lhs(r, nl_cfg))}:
                groups_by_ksha[key].append(r)
        for ksha, grp in groups_by_ksha.items():
            v3_constraints_by_ksha[ksha] = summarize_v4_key_name_constraints(grp, meta_by_eid)
        if glossary is not None:
            v4_engine = GlossaryPlaceholderEngine(glossary.rule_view_data)

    seeded = 0
    skipped_conflict = 0
    skipped_ph = 0
    skipped_hazard = 0
    skipped_rhs_guard = 0
    skipped_tag_nesting = 0
    skipped_v3_name_conflict = 0
    skipped_v3_manual_review = 0
    skipped_v3_avoid_error = 0
    already_tl = 0
    checked = 0
    now = utc_now_iso()

    with store.transaction():
        for r in active_rows:
            if r["tl_status"] and r["tl_status"] != "UNTRANSLATED":
                already_tl += 1
                continue
            checked += 1
            decoded_jp = str(r["decoded_jp"])
            keys = dict.fromkeys((decoded_jp, effective_lhs(r, nl_cfg)))
            forms = [compute_four_forms(key) for key in keys]
            matches = [
                match for form in forms
                for match in (exact_map.get(form.exact_sha) or collapsed_map.get(form.trimmed_collapsed_sha, ()))
            ]
            if not matches:
                continue

            # For StoryTitles, prefer curated root en_story_titles.txt if present
            candidate_matches = matches
            if str(r["source_table"]) in STORY_TITLE_TABLES:
                curated = [
                    m for m in matches
                    if str(m["rel_path"]).casefold() == CURATED_STORY_TITLES_REL
                ]
                if curated:
                    candidate_matches = curated

            if any(m["has_percent3d_hazard"] for m in candidate_matches):
                skipped_hazard += 1
                continue

            distinct_values = {
                str(m["en_value"]).strip()
                for m in candidate_matches
                if str(m["en_value"]).strip()
            }
            if len(distinct_values) != 1:
                skipped_conflict += 1
                continue

            en_val = next(iter(distinct_values))

            if is_v4:
                constraints = [v3_constraints_by_ksha[f.trimmed_collapsed_sha] for f in forms]
                if any(nc.manual_review_entry_ids for nc in constraints):
                    skipped_v3_manual_review += 1
                    continue
                if any(nc.reserved_candidates and (
                    len(nc.reserved_candidates) > 1 or en_val not in nc.reserved_candidates
                ) for nc in constraints):
                    skipped_v3_name_conflict += 1
                    continue

            expected_ph = sorted(json.loads(str(r["placeholders_json"])))
            actual_ph = sorted(extract_placeholders(en_val))
            expected_tags = sorted(json.loads(str(r["tags_json"])))
            actual_tags = sorted(extract_rich_tags(en_val))
            if expected_ph != actual_ph or expected_tags != actual_tags:
                skipped_ph += 1
                continue

            if scan_translation_rhs(en_val).has_any:
                skipped_rhs_guard += 1
                continue
            try:
                ek = escape_xuat_field(decoded_jp, is_key=True)
                ev = escape_xuat_field(en_val, is_key=False)
            except XuatCodecError:
                skipped_hazard += 1
                continue
            if scan_raw_xuat_line_rhs(f"{ek}={ev}").has_any:
                skipped_rhs_guard += 1
                continue
            if not validate_rich_tag_nesting(en_val, source_text=decoded_jp).ok:
                skipped_tag_nesting += 1
                continue

            if v4_engine is not None:
                occ_ctx = resolve_entry_context(
                    str(r["source_table"]), str(r["field_path"]), str(r["category"])
                )
                if evaluate_v4_avoid_rules(decoded_jp, en_val, engine=v4_engine, context=occ_ctx).error_findings:
                    skipped_v3_avoid_error += 1
                    continue

            ref = candidate_matches[0]
            store.upsert_translation(
                entry_id=str(r["entry_id"]),
                source_sha256=str(r["source_sha256"]),
                en_text=en_val,
                status="SEEDED",
                origin="priconnere_tl_seed",
                origin_ref=f"{ref['rel_path']}:{ref['line_no']}",
                now_iso=now,
            )
            seeded += 1

    return SeedResult(
        candidates_checked=checked,
        seeded_count=seeded,
        skipped_conflict=skipped_conflict,
        skipped_placeholder_mismatch=skipped_ph,
        skipped_hazard=skipped_hazard,
        already_translated=already_tl,
        skipped_rhs_guard=skipped_rhs_guard,
        skipped_tag_nesting=skipped_tag_nesting,
        skipped_v3_name_conflict=skipped_v3_name_conflict,
        skipped_v3_manual_review=skipped_v3_manual_review,
        skipped_v3_avoid_error=skipped_v3_avoid_error,
    )
