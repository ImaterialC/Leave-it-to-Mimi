"""Materialize validated, field-scoped translations against one active snapshot."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from mimi.config import NewlineStripConfig, atom_view, collapse_rhs_newlines, load_lexicon, repo_root
from mimi.db.readonly_snapshot import inspect_latest_workspace_snapshot
from mimi.db.store import WorkspaceStore, manual_history_ids, utc_now_iso
from mimi.extract.text_utils import extract_placeholders, extract_rich_tags, sha256_text
from mimi.glossary.catalog import compute_tree_sha256, rule_view
from mimi.workpack.deterministic_rules import RULE_DIGEST, RULE_VERSION, TARGET_FIELDS, match_literal
from mimi.workpack.warning_review import delete_warning_ack
from mimi.xuat.codec import escape_xuat_field, parse_xuat_line
from mimi.xuat.lookup_forms import compute_four_forms, effective_ksha, effective_lhs

V4_DETERMINISTIC_ORIGIN = "glossary_v4_deterministic"
V4_SHADOW_DETERMINISTIC_ORIGIN = "glossary_v4_shadow_deterministic"
V4_ALIGNED_ORIGIN = "glossary_v4_aligned"

_FULLWIDTH_TO_ASCII_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_SHADOW_PLAIN_RE = re.compile(r"^(.+)のシャドウ$")
_SHADOW_MODE_RE = re.compile(r"^(.+)のシャドウ(?:（モード([0-9０-９]+)）|\(モード([0-9０-９]+)\))$")

_SHADOW_NAME_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("unit_enemy_data", "unit_name"),
        ("enemy_parameter", "name_jp"),
        ("tower_enemy_parameter", "name"),
        ("talent_quest_enemy_parameter", "name"),
        ("abyss_enemy_parameter", "name"),
        ("labyrinth_enemy_parameter", "name"),
        ("seven_enemy_parameter", "name"),
        ("invasion_enemy_parameter", "name"),
        ("hunt_enemy_parameter", "name"),
        ("zodiac_enemy_parameter", "name"),
        ("mirage_enemy_parameter", "name"),
        ("sre_enemy_parameter", "name"),
        ("mre_enemy_parameter", "name"),
        ("acn_enemy_parameter", "name"),
        ("empress_enemy_parameter", "name"),
        ("sekai_enemy_parameter", "name"),
        ("secret_dungeon_enemy_info", "enemy_name"),
    }
)


@dataclass(frozen=True, slots=True)
class V4NameEntryMeta:
    candidate_en: str
    reserved_from_llm_workpack: bool
    requires_manual_review: bool
    owner: int | None = None
    display_issue: str = ""


def parse_v4_name_entry_meta(row: dict[str, Any]) -> V4NameEntryMeta | None:
    """Parse context_json['glossary_v4_name'] if present."""
    raw_ctx = row.get("context_json")
    if not raw_ctx:
        return None
    try:
        ctx = json.loads(str(raw_ctx)) if isinstance(raw_ctx, str) else raw_ctx
    except (TypeError, ValueError, RecursionError):
        return V4NameEntryMeta("", False, True) if "glossary_v4_name" in str(raw_ctx) else None
    if not isinstance(ctx, dict) or "glossary_v4_name" not in ctx:
        return None
    meta = ctx["glossary_v4_name"]
    if not isinstance(meta, dict):
        return V4NameEntryMeta("", False, True)
    if (not isinstance(meta.get("candidate_en", ""), str)
            or any(type(meta.get(k, False)) is not bool for k in
                   ("reserved_from_llm_workpack", "requires_manual_review"))
            or (meta.get("owner") is not None and type(meta["owner"]) is not int)):
        return V4NameEntryMeta("", False, True)
    return V4NameEntryMeta(
        candidate_en=meta.get("candidate_en", "").strip(),
        reserved_from_llm_workpack=bool(meta.get("reserved_from_llm_workpack", False)),
        requires_manual_review=bool(meta.get("requires_manual_review", False)),
        owner=int(meta["owner"]) if meta.get("owner") is not None else None,
        display_issue=str(meta.get("display_issue") or ""),
    )


@dataclass(frozen=True, slots=True)
class V4KeyNameConstraints:
    reserved_candidates: tuple[str, ...]
    reserved_entry_ids: tuple[str, ...]
    manual_review_entry_ids: tuple[str, ...]


def summarize_v4_key_name_constraints(
    group_rows: list[dict[str, Any]],
    meta_by_eid: dict[str, V4NameEntryMeta | None],
) -> V4KeyNameConstraints:
    reserved_cands: set[str] = set()
    reserved_eids: list[str] = []
    manual_eids: list[str] = []
    for row in group_rows:
        eid = str(row["entry_id"])
        meta = meta_by_eid.get(eid)
        if meta is None:
            continue
        if meta.reserved_from_llm_workpack and meta.candidate_en:
            reserved_cands.add(meta.candidate_en)
            reserved_eids.append(eid)
        if meta.requires_manual_review:
            manual_eids.append(eid)
    return V4KeyNameConstraints(
        reserved_candidates=tuple(sorted(reserved_cands)),
        reserved_entry_ids=tuple(sorted(reserved_eids)),
        manual_review_entry_ids=tuple(sorted(manual_eids)),
    )


@dataclass(slots=True)
class MaterializeResult:
    snapshot_id: int
    families: dict[str, dict[str, int]] = field(default_factory=dict)
    reasons: dict[str, int] = field(default_factory=dict)
    materialized: int = 0
    already_current: int = 0
    skipped_protected: int = 0
    skipped_worker_owned: int = 0
    deferred_manual_review_keys: int = 0
    deferred_manual_review_entries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "families": self.families,
            "reasons": self.reasons,
            "waiting_for_base": sum(c["waiting_for_base"] for c in self.families.values()),
            "materialized": self.materialized,
            "already_current": self.already_current,
            "skipped_protected": self.skipped_protected,
            "skipped_worker_owned": self.skipped_worker_owned,
            "deferred_manual_review_keys": self.deferred_manual_review_keys,
            "deferred_manual_review_entries": self.deferred_manual_review_entries,
        }


def _resolve_preserved_guards(
    store: WorkspaceStore,
    preserved_optional_tables: set[str] | frozenset[str] | None,
    preserved_optional_fields: set[tuple[str, str]] | frozenset[tuple[str, str]] | None,
) -> tuple[set[str], set[tuple[str, str]]]:
    if preserved_optional_tables is not None and preserved_optional_fields is not None:
        return set(preserved_optional_tables), set(preserved_optional_fields)
    try:
        snap = inspect_latest_workspace_snapshot(store)
    except Exception:
        snap = None
    tables = (
        set(preserved_optional_tables)
        if preserved_optional_tables is not None
        else (set(snap.preserved_optional_tables) if snap is not None else set())
    )
    fields = (
        set(preserved_optional_fields)
        if preserved_optional_fields is not None
        else (set(snap.preserved_optional_fields) if snap is not None else set())
    )
    return tables, fields


def _match_shadow_enemy_en(decoded_jp: str, avatar_jp_to_en: dict[str, str]) -> str | None:
    text = decoded_jp.strip()
    m_mode = _SHADOW_MODE_RE.match(text)
    if m_mode:
        base_en = avatar_jp_to_en.get(m_mode.group(1))
        if not base_en:
            return None
        mode_num = (m_mode.group(2) or m_mode.group(3)).translate(_FULLWIDTH_TO_ASCII_DIGITS)
        return f"{base_en}'s Shadow (Mode {mode_num})"
    m_plain = _SHADOW_PLAIN_RE.match(text)
    if m_plain:
        base_en = avatar_jp_to_en.get(m_plain.group(1))
        if not base_en:
            return None
        return f"{base_en}'s Shadow"
    return None


V4_AUTHORITATIVE_ORIGINS = frozenset({V4_DETERMINISTIC_ORIGIN, V4_SHADOW_DETERMINISTIC_ORIGIN, V4_ALIGNED_ORIGIN})
MIMI_DETERMINISTIC_LITERAL_ORIGIN = "mimi_deterministic_literal"
ALL_DETERMINISTIC_ORIGINS = V4_AUTHORITATIVE_ORIGINS | {MIMI_DETERMINISTIC_LITERAL_ORIGIN}
Row = dict[str, Any]


def _current(row: Row) -> bool:
    return row["tl_source_sha256"] == row["source_sha256"]


def _accepted(row: Row) -> bool:
    return _current(row) and row["tl_status"] in ("REVIEWED", "APPROVED") and bool(row["en_text"])


_RESIDUE = re.compile(
    r"[@{}]|\$\d|\[\[|\]\]|//|\x00|[\u3005-\u3007\u3040-\u30ff\u31f0-\u31ff"
    r"\u3400-\u9fff\uf900-\ufaff\uff66-\uff9f\U0001b000-\U0001b16f\U00020000-\U000323af]"
)


def literal_error(row: Row, en: str, policy: NewlineStripConfig) -> str | None:
    """Check both original and delivered pairs. No partial render is usable."""
    from mimi.extract.global_masterdb import validate_global_translation
    from mimi.workpack.validator import detect_wire_echo_leak

    jp = row["decoded_jp"]
    try:
        if sha256_text(jp) != row["source_sha256"]:
            return "source_drift"
        if not en.strip() or en != en.strip() or _RESIDUE.search(en) or detect_wire_echo_leak(jp, en):
            return "residue"
        if extract_rich_tags(jp) != extract_rich_tags(en) or extract_placeholders(jp) != extract_placeholders(en):
            return "token_order"
        ok, errors = validate_global_translation(row, en)
        if not ok:
            return errors[0].split(":", 1)[0]
        rhs = escape_xuat_field(en, is_key=False)
        for key in {jp, effective_lhs(row, policy)}:
            line = parse_xuat_line(f"{escape_xuat_field(key, is_key=True)}={rhs}", 1)
            if line.kind != "entry" or line.decoded_key != key or line.decoded_value != en:
                return "codec"
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, RecursionError):
        return "invalid_metadata"
    return None


def _catalog(snapshot, glossary):
    if glossary is not None and (snapshot is None or glossary.tree_sha256 == snapshot.glossary_sha256):
        return glossary.rule_view_data["entries"]
    if snapshot is None:
        return []
    root = repo_root() / "data/glossary_v4/revisions" / snapshot.glossary_sha256
    try:
        if compute_tree_sha256(root)[0] == snapshot.glossary_sha256:
            return rule_view(root)["entries"]
    except (ValueError, OSError, KeyError, TypeError):
        pass
    logging.getLogger(__name__).error("Missing verified glossary revision, disabling dependent generation")
    return None


# Term IDs bind these existing finite productions to the v4 wording and exclusions.
_TERMS = {
    4008: ("シャドウ", "Shadow"), 4011: ("メモリーピース", "Memory Shard"),
    4012: ("ピュアメモリーピース", "Pure Memory Shard"), 4014: ("専用装備", "Unique Equipment"),
}


def _intact(row):
    ref = row["tl_origin_ref"] or ""
    return bool(re.fullmatch(r"literal:v2:[0-9a-f]{64}:[0-9a-f]{64}", ref)
                and ref.endswith(":" + sha256_text(row["en_text"] or "")))


class MaterializationContext:
    """One active-row scan. All passes share row objects, including Global clears."""

    def __init__(
        self,
        store: WorkspaceStore,
        preserved_optional_tables=None,
        newline_strip=None,
        preserved_optional_fields=None,
        glossary=None,
    ):
        self.data_version = store.conn.execute("PRAGMA data_version").fetchone()[0]
        self.manual_history = manual_history_ids(store.conn)
        self.preserved, self.preserved_fields = _resolve_preserved_guards(
            store, preserved_optional_tables, preserved_optional_fields
        )
        self.nl = newline_strip or NewlineStripConfig()
        try:
            snap = inspect_latest_workspace_snapshot(store)
        except ValueError:
            # Empty provenance is supported for standalone, unbound workspaces only.
            if (store.latest_snapshot() or {}).get("provenance_json") != "{}":
                raise
            snap = None
        self.snapshot = snap
        self.binding = (snap.glossary_sha256, snap.resolved_units_sha256) if snap else ()
        terms = _catalog(snap, glossary)
        self.catalog_available = terms is not None
        self.lexicon = load_lexicon().scoped(terms or ())
        self.reserved = defaultdict(set)
        self.terms = set()
        for term in terms or ():
            if term.get("status", "active") != "active":
                continue
            for surface in (term["jp"], *(term.get("aliases_jp") or ())):
                self.reserved[atom_view(surface)].add(term["en"])
            tid = term["id"]
            if _TERMS.get(tid) == (term["jp"], term["en"]):
                if tid != 4011 or _TERMS[4012][0] in (term.get("jp_exclude") or ()):
                    self.terms.add(tid)
        self.terms = {tid for tid in self.terms if len(self.reserved[atom_view(_TERMS[tid][0])]) == 1}
        self.by_id: dict[str, Row] = {}
        self.by_ksha = defaultdict(list)
        self.by_export = defaultdict(list)
        self.expanded = set()
        self.by_jp = defaultdict(list)
        self.by_field = defaultdict(list)
        self.meta = {}
        self._trusted: dict[str, bool] = {}
        candidates = defaultdict(set)
        spellings = set()
        self.areas = {}
        for raw in store.conn.execute("""
            SELECT e.entry_id, e.source_table, e.record_key, e.field_path, e.category,
                   e.decoded_jp, e.source_sha256, e.key_collapsed_sha, e.context_json,
                   e.last_snapshot_id, e.placeholders_json, e.tags_json, e.export_mode,
                   t.en_text, t.status AS tl_status, t.origin AS tl_origin,
                   t.origin_ref AS tl_origin_ref, t.source_sha256 AS tl_source_sha256
            FROM entries e LEFT JOIN translations t USING(entry_id)
            WHERE e.presence_status = 'ACTIVE'
            ORDER BY e.source_table, e.field_path, e.record_key, e.entry_id
        """):
            row = dict(raw)
            eid, table, field = row["entry_id"], row["source_table"], row["field_path"]
            jp = row["decoded_jp"]
            key = row["key_collapsed_sha"] or compute_four_forms(jp).trimmed_collapsed_sha
            row["key_collapsed_sha"] = key
            row["export_key"] = effective_ksha(row, self.nl)
            if table == "skill_data" and field == "description" and ("{0}" in jp or "{disp_order" in jp):
                from mimi.xuat.boss_desc import parse_boss_context
                from mimi.xuat.exporter import _DISPLAY_ORDER, expand_enemy_skill_slot_placeholders

                expanded_keys: list[str] = []
                slots = parse_boss_context(row["context_json"]).get("enemy_skill_slots")
                if isinstance(slots, list) and slots:
                    pairs, errors = expand_enemy_skill_slot_placeholders(jp, None, slots)
                    if not errors:
                        expanded_keys = [k for k, _ in pairs]
                if not expanded_keys:
                    prefix = _DISPLAY_ORDER.match(jp)
                    stripped = jp.removeprefix(prefix[0]) if prefix else jp
                    variants = [jp, stripped] if stripped != jp else [jp]
                    if "{0}" in jp:
                        expanded_keys = [v.replace("{0}", digit) for v in variants for digit in "１２３４"]
                    elif stripped != jp:
                        expanded_keys = variants
                self.expanded.update(compute_four_forms(k).trimmed_collapsed_sha for k in expanded_keys)
            self.by_id[eid] = row
            self.by_ksha[key].append(row)
            self.by_export[row["export_key"]].append(row)
            meta = parse_v4_name_entry_meta(row)
            self.meta[eid] = meta
            if row["export_mode"] != "literal" or self.is_preserved(table, field):
                continue
            self.by_field[f"{table}.{field}"].append(row)
            self.by_jp[jp.strip()].append(row)
            if table == "quest_area_data" and field == "area_name":
                self.areas[row["record_key"]] = row
            if (field == "unit_name" and table in ("unit_data", "unit_profile", "unit_background")
                    and meta and (meta.reserved_from_llm_workpack or meta.requires_manual_review)):
                spellings.add(jp.strip())
                valid = (not meta.requires_manual_review and meta.candidate_en
                         and (not snap or row["last_snapshot_id"] == snap.snapshot_id)
                         and (not row["en_text"] or (_accepted(row) and row["en_text"] == meta.candidate_en)))
                candidates[atom_view(jp)].add(meta.candidate_en if valid else None)
        # Connect raw and delivered aliases transitively. Most keys have no edge.
        self.aliases = {}
        for row in self.by_id.values():
            raw, delivered = row["key_collapsed_sha"], row["export_key"]
            if raw != delivered:
                keys = self.aliases.get(raw, {raw}) | self.aliases.get(delivered, {delivered})
                for k in keys:
                    self.aliases[k] = keys
        self.avatars = {}
        for jp in sorted(spellings):
            values = candidates[atom_view(jp)]
            if None not in values and len(values) == 1 and not self.reserved.get(atom_view(jp), set()) - values:
                self.avatars[jp] = next(iter(values))

    def is_preserved(self, table: str, field_name: str) -> bool:
        return table in self.preserved or (table, field_name) in self.preserved_fields

    def is_reserved(self, row: Row) -> bool:
        return (row["entry_id"] in self.manual_history or row["tl_status"] == "APPROVED"
                or row["tl_origin"] in ("human", "mimi_repair"))

    def protected(self, row: Row) -> bool:
        origin = row["tl_origin"] or ""
        return (
            self.is_preserved(row["source_table"], row["field_path"])
            or self.is_reserved(row)
            or (_current(row) and (origin.startswith("worker_") or origin in V4_AUTHORITATIVE_ORIGINS))
        )

    def siblings(self, row: Row):
        raw = row["key_collapsed_sha"]
        for key in self.aliases.get(raw, (raw,)):
            yield from self.by_ksha[key]

    def trusted(self, row: Row) -> bool:
        if not _accepted(row) or row["tl_origin"] in ("seed", "", None, MIMI_DETERMINISTIC_LITERAL_ORIGIN):
            return False
        eid = row["entry_id"]
        if eid not in self._trusted:
            self._trusted[eid] = (
                literal_error(row, row["en_text"], self.nl) is None
                and all(
                    other["export_mode"] == "literal"
                    and (not self.snapshot or other["last_snapshot_id"] == self.snapshot.snapshot_id)
                    and not self.is_preserved(other["source_table"], other["field_path"])
                    and not (self.meta[other["entry_id"]] and self.meta[other["entry_id"]].requires_manual_review)
                    and (not other["en_text"] or (_accepted(other) and other["en_text"] == row["en_text"]))
                    for other in self.siblings(row)
                )
            )
        return self._trusted[eid]

    def base(self, jp: str, target: Row) -> str | None:
        values = set()
        for row in self.by_jp.get(jp, ()):
            if target["source_table"] == "bsm_parts_bonus" and (
                row["source_table"], row["field_path"]
            ) != ("bsm_parts", "name"):
                continue
            if row is not target and self.trusted(row):
                values.add(row["en_text"].strip())
        if target["source_table"] == "quest_data":
            key = re.fullmatch(r"quest_id=(\d+)", target["record_key"])
            stage = re.fullmatch(r"(.+) ([0-9０-９]+)-[0-9０-９]+", target["decoded_jp"].strip())
            if not key or not stage:
                return None
            area = self.areas.get(f"area_id={int(key[1]) // 1000}")
            prefix = stage[2].translate(_FULLWIDTH_TO_ASCII_DIGITS) + "."
            if not area or area["decoded_jp"] != prefix + jp:
                return None
            if not self.trusted(area) or not area["en_text"].startswith(prefix):
                return None
            name = area["en_text"][len(prefix):].strip()
            if not name or re.match(r"\d+\.", name) or re.search(r"\d+-\d+$", name):
                return None
            values.add(name)
        v4_exact = self.reserved.get(atom_view(jp), set())
        if target["source_table"] in (
            "quest_data",
            "hatsune_quest",
            "shiori_quest",
            "stationary_mission_data",
            "labyrinth_mission",
            "labyrinth_summon_unit",
        ) and len(v4_exact) == 1:
            return next(iter(v4_exact))
        if v4_exact - values:
            return None
        return next(iter(values)) if len(values) == 1 else None


@dataclass(frozen=True, slots=True)
class Decision:
    family: str
    en: str | None
    reason: str | None = None
    reference: str | None = None


def _check(ctx, row, family, en):
    if not en:
        return Decision(family, None, family if family in ("rule_defect", "no_longer_matched") else "unresolved")
    if ctx.nl.should_strip_rhs(row["source_table"], row["field_path"]):
        en = collapse_rhs_newlines(en)
    error = literal_error(row, en, ctx.nl)
    if error:
        return Decision(family, None, error)
    jp = row["decoded_jp"]
    if ctx.reserved.get(atom_view(jp), set()) - {en}:
        return Decision(family, None, "reserved_alias")
    if ctx.snapshot:
        if row["last_snapshot_id"] != ctx.snapshot.snapshot_id:
            return Decision(family, None, "stale_owner")
        if not ctx.catalog_available:
            return Decision(family, None, "catalog_unavailable")
        for tid, (term, _) in _TERMS.items():
            if tid == 4011 and _TERMS[4012][0] in jp:
                continue
            if term in jp and tid not in ctx.terms:
                return Decision(family, None, "v4_term_drift")
    atom = family in {"mastery_slot", "mastery_item", "mastery_desc", "mastery_mission", "role_sign"}
    identity = (RULE_VERSION, RULE_DIGEST, family, row["source_sha256"], ctx.binding, ctx.lexicon.digest if atom else None)
    ref = f"{RULE_VERSION}:{sha256_text(json.dumps(identity))}:{sha256_text(en)}"
    return Decision(family, en, reference=ref)


def _proofs(ctx, origin, candidates):
    """Prepare every candidate before deciding any owner or mutating the workspace."""
    proposals = {row["entry_id"]: _check(ctx, row, family, en) for row, family, en in candidates}
    for eid, decision in proposals.items():
        row = ctx.by_id[eid]
        if not decision.en:
            yield row, decision
            continue
        for other in ctx.siblings(row):
            oid = other["entry_id"]
            peer = proposals.get(oid)
            meta = ctx.meta[oid]
            if peer is None:
                if (
                    origin == V4_DETERMINISTIC_ORIGIN
                    and _accepted(other)
                    and (other["en_text"] or "").strip() == decision.en
                    and other["export_key"] not in ctx.expanded
                    and other["key_collapsed_sha"] not in ctx.expanded
                    and not (meta and meta.requires_manual_review)
                ):
                    continue
                yield row, Decision(decision.family, None, "owner_scope")
                break
            if (peer.en != decision.en or other["export_key"] in ctx.expanded
                    or other["key_collapsed_sha"] in ctx.expanded
                    or (meta and (meta.requires_manual_review or
                                  (meta.reserved_from_llm_workpack and meta.candidate_en != decision.en)))):
                yield row, Decision(decision.family, None, "owner_scope")
                break
            refreshable = (origin == MIMI_DETERMINISTIC_LITERAL_ORIGIN and other["tl_origin"] == origin
                           and _intact(other) and other["tl_status"] in ("REVIEWED", "STALE"))
            v4_supersedes = (
                origin == V4_DETERMINISTIC_ORIGIN
                and other["tl_status"] != "APPROVED"
                and (other["tl_origin"] or "") != "human"
            )
            if (not refreshable and not v4_supersedes and
                    (ctx.protected(other) or _accepted(other) or other["tl_status"] == "FLAGGED"
                     or (other["tl_origin"] or "").startswith("worker_"))
                    and (not _current(other) or other["en_text"] != decision.en)):
                yield row, Decision(decision.family, None, "owner_conflict")
                break
        else:
            yield row, decision


def _apply(store, snapshot_id, ctx, origin, candidates):
    if ctx.snapshot and ctx.snapshot.snapshot_id != snapshot_id:
        raise ValueError("Deterministic snapshot mismatch")
    result = MaterializeResult(snapshot_id)
    finite = origin == MIMI_DETERMINISTIC_LITERAL_ORIGIN
    decisions = list(_proofs(ctx, origin, candidates))
    manual = set()
    now = utc_now_iso()
    with store.transaction() as conn:
        if conn.execute("PRAGMA data_version").fetchone()[0] != ctx.data_version:
            raise ValueError("Workspace changed during deterministic validation")
        for row, decision in decisions:
            counts = result.families.setdefault(decision.family, dict.fromkeys((
                "matched", "materialized", "already_current", "waiting_for_base",
                "skipped_existing_or_protected", "skipped_conflict", "invalid", "stale",
            ), 0))
            counts["matched"] += 1
            eid = row["entry_id"]
            meta = ctx.meta[eid]
            if meta and meta.requires_manual_review and not (_accepted(row) and row["tl_status"] == "APPROVED"):
                manual.add(row["export_key"])
                result.deferred_manual_review_entries.append(eid)
            en = decision.en
            reason = decision.reason
            own = row["tl_origin"] == origin
            ref = decision.reference if finite else f"snapshot:{snapshot_id}"
            if reason:
                result.reasons[reason] = result.reasons.get(reason, 0) + 1
                if reason == "unresolved":
                    counts["waiting_for_base"] += 1
                elif reason.startswith("owner_"):
                    counts["skipped_conflict"] += 1
                else:
                    counts["invalid"] += 1
            if (en and own and _accepted(row) and row["en_text"] == en
                    and (not finite or row["tl_origin_ref"] in (ref, "literal:v1"))):
                counts["already_current"] += 1
                result.already_current += 1
                continue
            v4_row_supersedes = (
                origin == V4_DETERMINISTIC_ORIGIN
                and bool(en)
                and not ctx.is_reserved(row)
            )
            if not v4_row_supersedes and (
                ctx.protected(row) or (row["tl_origin"] or "").startswith("worker_")
                or (finite and own and (not _intact(row) or row["tl_status"] not in ("REVIEWED", "STALE")))
                or (not own and
                    (_accepted(row) or row["tl_status"] == "FLAGGED" or row["tl_origin"] == "global_masterdb"))
            ):
                counts["skipped_existing_or_protected"] += 1
                if (row["tl_origin"] or "").startswith("worker_"):
                    result.skipped_worker_owned += 1
                else:
                    result.skipped_protected += 1
                continue
            if not en:
                if not (finite and own and row["tl_status"] == "REVIEWED"):
                    continue
                counts["stale"] += 1
                status, en, ref = "STALE", row["en_text"], row["tl_origin_ref"]
            else:
                status = "REVIEWED"
                result.materialized += 1
                counts["materialized"] += 1
            delete_warning_ack(conn, eid)
            store.upsert_translation(
                entry_id=eid, source_sha256=row["source_sha256"], en_text=en, status=status,
                origin=origin, origin_ref=ref, validation={"ok": status == "REVIEWED", "source": origin},
                now_iso=now, commit=False,
            )
            row.update(tl_status=status, tl_origin=origin, tl_origin_ref=ref,
                       tl_source_sha256=row["source_sha256"], en_text=en)
    result.deferred_manual_review_keys = len(manual)
    result.deferred_manual_review_entries.sort()
    return result


def materialize_v4_unit_names(
    store, *, snapshot_id, preserved_optional_tables=None, preserved_optional_fields=None, ctx=None
):
    from mimi.glossary.contexts import is_literal_name_field, resolve_entry_context

    ctx = ctx or MaterializationContext(
        store, preserved_optional_tables, preserved_optional_fields=preserved_optional_fields
    )
    candidates: list[tuple[Row, str, str | None]] = []
    seen_eids: set[str] = set()
    # First collect all reserved/manual-review unit_name entries, and propagate clean
    # canonical v4 display names across identical-key sibling literal name rows so
    # owner_scope never deadlocks unit_data/unit_profile/unit_background.
    for eid, meta in ctx.meta.items():
        if not (meta and (meta.reserved_from_llm_workpack or meta.requires_manual_review)):
            continue
        row = ctx.by_id[eid]
        if ctx.is_preserved(row["source_table"], row["field_path"]) or row["export_mode"] != "literal":
            continue
        cand_en = meta.candidate_en if not meta.requires_manual_review else None
        if eid not in seen_eids:
            seen_eids.add(eid)
            candidates.append((row, "unit_name", cand_en))
        if not cand_en:
            continue
        sibs = list(ctx.siblings(row))
        constraints = summarize_v4_key_name_constraints(sibs, ctx.meta)
        if constraints.manual_review_entry_ids or len(constraints.reserved_candidates) != 1:
            continue
        for other in sibs:
            oid = other["entry_id"]
            if oid in seen_eids:
                continue
            if ctx.is_preserved(other["source_table"], other["field_path"]) or other["export_mode"] != "literal":
                continue
            if not (
                resolve_entry_context(other["source_table"], other["field_path"], other["category"]) == "unit_name"
                or is_literal_name_field(other["source_table"], other["field_path"])
            ):
                continue
            if other["tl_status"] == "APPROVED" or (other["tl_origin"] or "") == "human":
                continue
            seen_eids.add(oid)
            candidates.append((other, "unit_name", cand_en))
    return _apply(store, snapshot_id, ctx, V4_DETERMINISTIC_ORIGIN, candidates)


_ALIGN_EXACT_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("unit_profile", "race"),
        ("unit_role_type", "unit_role_name"),
        ("quest_area_data", "area_name"),
        ("quest_area_data", "area_display_name"),
        ("dungeon_area", "dungeon_name"),
        ("dungeon_area_data", "dungeon_name"),
        ("travel_area_data", "travel_area_name"),
        ("mirage_nemesis_area", "nemesis_area_name"),
        ("hatsune_quest_area", "area_name"),
        ("shiori_quest_area", "area_name"),
        ("guild", "guild_name"),
        ("labyrinth_enter_guild", "guild_name"),
        ("sfc_group_name", "group_name"),
        ("unit_enemy_data", "unit_name"),
        ("enemy_parameter", "name_jp"),
        ("tower_enemy_parameter", "name"),
        ("labyrinth_enemy_parameter", "name"),
        ("talent_quest_enemy_parameter", "name"),
        ("abyss_enemy_parameter", "name"),
        ("seven_enemy_parameter", "name"),
        ("mirage_enemy_parameter", "name"),
        ("sre_enemy_parameter", "name"),
        ("emblem_data", "emblem_name"),
        ("glossary_detail", "title"),
        ("event_navi_comment", "character_name"),
        ("caravan_navi_comment", "character_name"),
        ("seven_navi_comment", "character_name"),
        ("gacha_pickup", "name"),
    }
)
_NUMBERED_AREA_RE = re.compile(r"^([0-9０-９]+\.)\s*(.+)$")


def align_glossary_v4_exact(
    store: WorkspaceStore,
    *,
    glossary: Any,
    newline_strip: NewlineStripConfig | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deterministically align non-APPROVED/non-human exact-match rows to canonical Glossary v4 spellings.

    Covers exact canonical matches in locations, terms (races/roles/lore), guilds, and NPCs
    plus numbered quest_area_data entries (e.g. '62.プロピーナ岬' -> '62. Propina Cape') at 0 LLM tokens.
    """
    nl = newline_strip or NewlineStripConfig()
    ctx = MaterializationContext(store, newline_strip=nl, glossary=glossary)
    if ctx.snapshot is None:
        raise ValueError("No workspace snapshot available for align-glossary-v4")
    if not ctx.catalog_available:
        raise ValueError("Active Glossary v4 catalog unavailable")

    snap_id = ctx.snapshot.snapshot_id
    entries = glossary.rule_view_data.get("entries", ())
    canonical_by_jp: dict[str, set[str]] = defaultdict(set)
    for item in entries:
        if item.get("status", "active") != "active":
            continue
        cat = str(item.get("category") or "")
        sub = str(item.get("subtype") or "")
        if cat == "variant" or sub in ("protagonist_nickname", "kinship", "real_world_given_name", "catchphrase"):
            continue
        en_val = str(item.get("en") or "").strip()
        jp_val = str(item.get("jp") or "").strip()
        if not jp_val or not en_val or " / " in en_val:
            continue
        canonical_by_jp[atom_view(jp_val)].add(en_val)
        for alias in item.get("aliases_jp") or ():
            if isinstance(alias, str) and alias.strip():
                canonical_by_jp[atom_view(alias)].add(en_val)

    unique_v4 = {k: next(iter(v)) for k, v in canonical_by_jp.items() if len(v) == 1}
    updates: list[tuple[Row, str]] = []
    skipped_protected = 0
    already_aligned = 0
    samples: list[dict[str, Any]] = []

    for table, fld in sorted(_ALIGN_EXACT_FIELDS):
        for row in ctx.by_field.get(f"{table}.{fld}", ()):
            jp = row["decoded_jp"].strip()
            target_en: str | None = None
            if table == "quest_area_data":
                m = _NUMBERED_AREA_RE.fullmatch(jp)
                if m:
                    prefix = m.group(1).translate(_FULLWIDTH_TO_ASCII_DIGITS)
                    base_en = unique_v4.get(atom_view(m.group(2)))
                    if base_en:
                        target_en = f"{prefix} {base_en}"
            if target_en is None:
                target_en = unique_v4.get(atom_view(jp))
            if not target_en:
                continue
            if literal_error(row, target_en, nl) is not None:
                continue
            if ctx.is_reserved(row):
                skipped_protected += 1
                continue
            cur_en = (row["en_text"] or "").strip()
            if _accepted(row) and cur_en == target_en:
                already_aligned += 1
                continue
            # Never conflict with an APPROVED/human sibling sharing the same key.
            if any(
                ctx.is_reserved(other)
                and (other["en_text"] or "").strip() != target_en
                for other in ctx.siblings(row)
            ):
                skipped_protected += 1
                continue
            updates.append((row, target_en))
            if len(samples) < 25:
                samples.append(
                    {
                        "field": f"{table}.{fld}",
                        "jp": jp,
                        "before": cur_en,
                        "after": target_en,
                        "prior_status": row["tl_status"] or "UNTRANSLATED",
                        "prior_origin": row["tl_origin"] or "",
                    }
                )

    aligned = 0
    if not dry_run and updates:
        now = utc_now_iso()
        ref = f"glossary_v4:{glossary.tree_sha256[:16]}"
        with store.transaction() as conn:
            for row, target_en in updates:
                eid = row["entry_id"]
                delete_warning_ack(conn, eid)
                store.upsert_translation(
                    entry_id=eid,
                    source_sha256=row["source_sha256"],
                    en_text=target_en,
                    status="REVIEWED",
                    origin=V4_ALIGNED_ORIGIN,
                    origin_ref=ref,
                    validation={"ok": True, "source": V4_ALIGNED_ORIGIN},
                    now_iso=now,
                    commit=False,
                    allow_overwrite_protected=False,
                )
                aligned += 1
    else:
        aligned = len(updates)

    return {
        "dry_run": dry_run,
        "snapshot_id": snap_id,
        "glossary_tree_sha256": glossary.tree_sha256,
        "aligned" if not dry_run else "would_align": aligned,
        "already_aligned": already_aligned,
        "skipped_protected": skipped_protected,
        "samples": samples,
    }


def _shadow_candidates(ctx):
    for table, field_name in sorted(_SHADOW_NAME_FIELDS | {("unit_enemy_data", "comment"), ("emblem_data", "emblem_name")}):
        for row in ctx.by_field[f"{table}.{field_name}"]:
            jp = row["decoded_jp"].strip()
            family = "shadow_name"
            en = _match_shadow_enemy_en(jp, ctx.avatars)
            if field_name == "comment":
                family = "shadow_comment"
                if jp.endswith("の姿をした特殊な魔物"):
                    name = ctx.avatars.get(jp.removesuffix("の姿をした特殊な魔物"))
                    en = f"A peculiar monster bearing a striking resemblance to {name}." if name else None
                elif not jp.endswith("のシャドウ"):
                    continue
            elif field_name == "emblem_name":
                if not jp.endswith("の絆"):
                    continue
                family = "bond_emblem"
                name = ctx.avatars.get(jp.removesuffix("の絆"))
                en = f"{name} Fan" if name else None
            elif not (_SHADOW_PLAIN_RE.fullmatch(jp) or _SHADOW_MODE_RE.fullmatch(jp)):
                continue
            yield row, family, en


def materialize_v4_shadow_names(
    store, *, snapshot_id, preserved_optional_tables=None, preserved_optional_fields=None, ctx=None
):
    ctx = ctx or MaterializationContext(
        store, preserved_optional_tables, preserved_optional_fields=preserved_optional_fields
    )
    return _apply(store, snapshot_id, ctx, V4_SHADOW_DETERMINISTIC_ORIGIN, _shadow_candidates(ctx))


def _finite_candidates(ctx):
    for field_name in sorted(TARGET_FIELDS):
        for row in ctx.by_field[field_name]:
            try:
                rule = match_literal(field_name, row["decoded_jp"], names=ctx.avatars, lexicon=ctx.lexicon)
                if rule is None:
                    if row["tl_origin"] == MIMI_DETERMINISTIC_LITERAL_ORIGIN:
                        yield row, "no_longer_matched", None
                    continue
                bases = {}
                if rule.base and not rule.unit:
                    base = ctx.base(rule.base, row)
                    if base:
                        bases[rule.base] = base
                yield row, rule.family, rule.resolve(ctx.avatars, bases)
            except (TypeError, ValueError, IndexError, KeyError, AttributeError, OverflowError, RecursionError):
                yield row, "rule_defect", None


def rejected_generated(ctx):
    """Replay proofs on reads too. Never reclassify an approval as machine-owned."""
    rejected = {
        eid for eid, row in ctx.by_id.items()
        if row["tl_origin"] in (MIMI_DETERMINISTIC_LITERAL_ORIGIN, V4_SHADOW_DETERMINISTIC_ORIGIN)
        and row["tl_status"] == "REVIEWED" and not ctx.is_preserved(row["source_table"], row["field_path"])
    }
    if not rejected:
        return rejected
    for origin, candidates in ((MIMI_DETERMINISTIC_LITERAL_ORIGIN, _finite_candidates(ctx)),
                               (V4_SHADOW_DETERMINISTIC_ORIGIN, _shadow_candidates(ctx))):
        for row, decision in _proofs(ctx, origin, candidates):
            if (row["tl_origin"] == origin and _accepted(row) and decision.en == row["en_text"]
                    and (origin != MIMI_DETERMINISTIC_LITERAL_ORIGIN
                         or row["tl_origin_ref"] in ("literal:v1", decision.reference))):
                rejected.discard(row["entry_id"])
    return rejected


def shared_translations(store, ctx, glossary, targets, excluded, val_config=None):
    """Find clean donors across the snapshot before any category or wave slicing."""
    from mimi.config import ValidationConfig
    from mimi.glossary.placeholder import GlossaryPlaceholderEngine
    from mimi.workpack.validator import validate_translation

    if ctx.snapshot is None or glossary is None:
        return
    rule_data = getattr(glossary, "rule_view_data", None)
    if not isinstance(rule_data, dict) or not rule_data or (
        rule_data.keys() == {"entries"} and not rule_data["entries"]
    ):
        return
    engine = None
    val_config = val_config or ValidationConfig()
    cache = {}
    for eid in targets:
        row = ctx.by_id[eid]
        mode = row["export_mode"]
        if (mode not in ("literal", "template_regex") or row["tl_status"] not in (None, "UNTRANSLATED")
                or row["en_text"] or ctx.protected(row) or eid in excluded
                or row["source_table"] == "skill_action" or len(ctx.by_export[row["export_key"]]) < 2):
            continue
        key = mode, row["export_key"], row["decoded_jp"] if mode == "template_regex" else ""
        if key not in cache:
            group = [r for r in ctx.by_export[key[1]] if r["export_mode"] == mode
                     and (mode == "literal" or r["decoded_jp"] == key[2])]
            rules = summarize_v4_key_name_constraints(group, ctx.meta)
            values = {r["en_text"] for r in group if _accepted(r)}
            cache[key] = None
            if (len(values) == 1 and not rules.manual_review_entry_ids and not rules.reserved_candidates
                    and all(r["entry_id"] not in excluded and r["last_snapshot_id"] == ctx.snapshot.snapshot_id
                            and not ctx.is_preserved(r["source_table"], r["field_path"])
                            and (not r["en_text"] or (_accepted(r) and r["tl_origin"] not in ("seed", "", None)))
                            for r in group)):
                cache[key] = values.pop()
        winner = cache[key]
        if not winner:
            continue
        if engine is None:
            engine = GlossaryPlaceholderEngine(rule_data)
        result = validate_translation(
            entry=row, en_text=winner, glossary=glossary, val_config=val_config, newline_strip=ctx.nl,
            store=store, engine=engine, expected_source_sha=row["source_sha256"], ack_warnings=False,
        )
        if result.ok and not result.soft_flags:
            yield eid, dict(entry_id=eid, source_sha256=row["source_sha256"], en_text=winner,
                            status="REVIEWED", origin="shared_key_sync", origin_ref=row["export_key"],
                            validation=result.to_dict())


def apply_shared_translations(store, updates, data_version):
    if not updates:
        return
    if store.conn.execute("PRAGMA data_version").fetchone()[0] != data_version:
        raise ValueError("Workspace changed during shared translation validation")
    for eid, update in updates.items():
        delete_warning_ack(store.conn, eid)
        store.upsert_translation(**update, commit=False)


def materialize_literals(
    store, *, snapshot_id, ctx=None, preserved_optional_tables=None, preserved_optional_fields=None
):
    ctx = ctx or MaterializationContext(
        store, preserved_optional_tables, preserved_optional_fields=preserved_optional_fields
    )
    ctx._trusted.clear()
    return _apply(store, snapshot_id, ctx, MIMI_DETERMINISTIC_LITERAL_ORIGIN, _finite_candidates(ctx))
