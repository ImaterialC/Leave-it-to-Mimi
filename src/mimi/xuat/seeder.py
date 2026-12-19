"""Conservative 4-form seeder from indexed PriconneRe-TL entries into mimi.db."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from mimi.config import GLOSSARY_PROFILE_V3
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.glossary_sync import GlossaryProfileError, inspect_latest_workspace_snapshot
from mimi.extract.glossary_v3 import GlossarySnapshot
from mimi.extract.glossary_v3_candidates import (
    V3KeyNameConstraints,
    V3NameEntryMeta,
    parse_v3_name_entry_meta,
    summarize_v3_key_name_constraints,
)
from mimi.extract.glossary_v3_matcher import (
    GlossaryContext,
    GlossaryV3Matcher,
    OccurrenceMatchResult,
    resolve_v3_entry_context,
)
from mimi.extract.text_utils import extract_placeholders, extract_rich_tags
from mimi.workpack.validator import evaluate_v3_avoid_rules

from .codec import XuatCodecError, escape_xuat_field
from .lookup_forms import compute_four_forms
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
    glossary: GlossarySnapshot | None = None,
) -> SeedResult:
    """Seed UNTRANSLATED active entries from unscoped UNMANAGED PriconneRe-TL keys.

    - Valid %3D escapes (e.g. <color%3D#FF5500>) are seeded cleanly (only true hazards skipped).
    - For StoryTitles tables, curated matches from root 'en_story_titles.txt' take priority
      when other unmanaged files hold conflicting values.
    - Under v3-safe-external-1, builds full active key groups BEFORE filtering already-translated
      rows to enforce reserved-name, manual-review-name, and Gate 5 enforce='error' avoid guards.
    """
    snap_info = inspect_latest_workspace_snapshot(store)
    is_v3 = snap_info is not None and snap_info.profile == GLOSSARY_PROFILE_V3
    if glossary is not None:
        if not isinstance(glossary, GlossarySnapshot):
            raise GlossaryProfileError(
                f"seed_from_corpus glossary must be GlossarySnapshot or None, got {type(glossary).__name__}"
            )
        if not is_v3 or snap_info is None or glossary.sha256 != snap_info.glossary_sha256:
            raise GlossaryProfileError(
                "seed_from_corpus received a v3 GlossarySnapshot that does not match the active workspace snapshot"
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

    v3_constraints_by_ksha: dict[str, V3KeyNameConstraints] = {}
    v3_matcher: GlossaryV3Matcher | None = None
    match_cache: dict[tuple[str, GlossaryContext], OccurrenceMatchResult] = {}
    if is_v3:
        assert snap_info is not None
        meta_by_eid: dict[str, V3NameEntryMeta | None] = {}
        groups_by_ksha: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in active_rows:
            meta_by_eid[str(r["entry_id"])] = parse_v3_name_entry_meta(
                r, active_snapshot_id=snap_info.snapshot_id
            )
            ksha = str(r["key_collapsed_sha"] or "") or compute_four_forms(str(r["decoded_jp"])).trimmed_collapsed_sha
            groups_by_ksha[ksha].append(r)
        for ksha, grp in groups_by_ksha.items():
            v3_constraints_by_ksha[ksha] = summarize_v3_key_name_constraints(grp, meta_by_eid)
        if glossary is not None:
            v3_matcher = GlossaryV3Matcher(glossary)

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
            forms = compute_four_forms(decoded_jp)
            matches = exact_map.get(forms.exact_sha) or collapsed_map.get(forms.trimmed_collapsed_sha)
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

            if is_v3:
                ksha = str(r["key_collapsed_sha"] or "") or forms.trimmed_collapsed_sha
                nc = v3_constraints_by_ksha.get(ksha)
                if nc is not None:
                    if nc.manual_review_entry_ids:
                        skipped_v3_manual_review += 1
                        continue
                    if nc.reserved_candidates and (
                        len(nc.reserved_candidates) > 1 or en_val not in nc.reserved_candidates
                    ):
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

            if v3_matcher is not None:
                occ_ctx = resolve_v3_entry_context(
                    str(r["source_table"]), str(r["field_path"]), str(r["category"])
                )
                cache_key = (decoded_jp, occ_ctx)
                mres = match_cache.get(cache_key)
                if mres is None:
                    mres = v3_matcher.match_occurrence(
                        decoded_jp,
                        context=occ_ctx,
                        authorized_entity_ids=None,
                        is_regex_line=False,
                    )
                    match_cache[cache_key] = mres
                if evaluate_v3_avoid_rules(en_val, mres).error_findings:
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
