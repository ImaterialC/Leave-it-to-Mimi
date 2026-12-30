"""Glossary v4 Assignment batch lifecycle (payload isolation, finish, standalone fix_name)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .catalog import GlossaryV4Error, rule_view
from .placeholder import (
    PROTECTED_SPAN_RE,
    STRUCTURAL_PROTECTED_RE,
    GlossaryPlaceholderEngine,
    LedgerItem,
    SubstituteOutput,
)
from .units import ResolvedUnitsSnapshot
from .validator import validate_candidate_conflicts, validate_display_conflicts

LOCAL_STATE_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class FinishResult:
    line_id: str | int
    status: str  # "pass" | "flag" | "hold"
    value: str | None = None
    flags: list[str] = field(default_factory=list)
    hold_reason: str | list[str] | None = None

    def to_compat_dict(self) -> dict[str, Any]:
        if self.status == "hold":
            return {"line": self.line_id, "hold": self.hold_reason}
        return {"line": self.line_id, "value": self.value, "flags": list(self.flags)}


@dataclass(frozen=True, slots=True)
class FixNameResult:
    line_id: str | int
    value: str
    before: str | None = None
    flag: str | None = None

    def to_compat_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"line": self.line_id, "value": self.value}
        if self.before is not None:
            out["before"] = self.before
        if self.flag is not None:
            out["flag"] = self.flag
        return out


class Assignment:
    """One batch assignment. Keeps original keys, ledgers, and gaps strictly local."""

    def __init__(
        self,
        root: Path,
        snapshot: ResolvedUnitsSnapshot | Mapping[str, Any] | None = None,
        *,
        rule_view_data: dict[str, Any] | None = None,
        safe_external: bool = True,
    ) -> None:
        root_path = Path(root)
        if rule_view_data is None:
            if not (root_path / "manifest.json").is_file():
                raise GlossaryV4Error("Expected a native v4 glossary directory", code="missing_manifest")
            data = rule_view(root_path)
            conflicts = validate_candidate_conflicts(data) + validate_display_conflicts(data)
            if conflicts:
                raise GlossaryV4Error(conflicts[0], code="glossary_conflict")
        else:
            data = rule_view_data

        self.root = root_path
        self.engine = GlossaryPlaceholderEngine(data, safe_external=safe_external)
        self.people: dict[int, dict[str, Any]] = {
            int(r["id"]): r
            for r in self.engine.active_entries
            if r["category"] == "character" and "entity_id" not in r
        }
        self.voices: dict[int, dict[str, Any]] = {
            int(r["entity_id"]): r for r in data.get("character_voices", [])
        }

        gated = [
            r
            for r in self.engine.active_entries
            if r.get("subtype") == "protagonist_nickname" and r.get("mode") == "context_gated"
        ]
        self.addresses: dict[int, set[int]] = {
            eid: {
                int(r["id"])
                for r in gated
                if r.get("speaker_hint") == person["en"]
                and f"({r['jp']})" in (self.voices.get(eid, {}).get("calls_yuuki") or "")
            }
            for eid, person in self.people.items()
        }

        if isinstance(snapshot, ResolvedUnitsSnapshot):
            self.snapshot: dict[str, Any] | None = snapshot.to_raw_dict()
        elif isinstance(snapshot, Mapping):
            self.snapshot = dict(snapshot)
        else:
            self.snapshot = None

        self.gaps: dict[tuple[Any, ...], str] = {}
        self.original: dict[str | int, tuple[str, int | None, str, SubstituteOutput, list[str]]] = {}
        self.line_mentions: dict[str | int, tuple[int, ...]] = {}
        self.line_keys: set[str] = set()
        self.prompt: dict[str, dict[Any, Any]] = {"lines": {}, "speakers": {}, "terms": {}, "tokens": {}}

    def payload_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.prompt.items() if v}

    def payload(self) -> str:
        """Compact JSON for the worker, excluding private audit data and unused sections."""
        return json.dumps(self.payload_dict(), ensure_ascii=False, separators=(",", ":"))

    def add(
        self,
        line_id: str | int,
        source: str,
        *,
        speaker: int | None = None,
        unit: int | str | None = None,
        comment_target: int | str | None = None,
        confirmed_mentions: Sequence[int] = (),
        context: str = "dialogue",
    ) -> None:
        """Supply only independently confirmed attribution. Regex keys stay outside translation."""
        if not isinstance(line_id, (str, int)) or isinstance(line_id, bool):
            raise ValueError("Expected a string or integer line ID")
        if line_id in self.original or str(line_id) in self.line_keys:
            raise ValueError("Duplicate line ID")
        if source.startswith(("r:", "sr:")):
            return
        if comment_target and unit is None:
            raise ValueError("A comment target needs a source unit")
        if unit is not None:
            if self.snapshot is None:
                raise ValueError("Unit attribution requires a DB snapshot")
            info = self.snapshot["units"].get(str(unit), {})
            owner = info.get("owner")
            if not info and not comment_target and context == "dialogue":
                owner = self.snapshot.get("comment_sources", {}).get(str(unit))
            if comment_target:
                member = self.snapshot["comment_members"].get(str(unit), {}).get(str(comment_target))
                if member is None:
                    if not self.people.get(owner, {}).get("members"):
                        owner = None
                    self.gaps[("target", unit, comment_target)] = "unconfirmed member"
                else:
                    owner = member
            if owner is None or (speaker is not None and speaker != owner):
                self.gaps[("unit", unit)] = (
                    info.get("reason", "missing unit") if owner is None else "conflicting attribution"
                )
                speaker = None
            else:
                speaker = int(owner)

        if speaker is not None:
            person = self.people.get(speaker)
            if not person:
                self.gaps[("character", speaker)] = "unknown identity"
                speaker = None
            elif context == "dialogue":
                profile: dict[str, Any] = {"en": person["en"]}
                if not person.get("members"):
                    if speaker not in self.voices:
                        self.gaps[("character", speaker)] = "missing guidance"
                    for key in ("pronoun", "self_ref_style"):
                        if person.get(key):
                            profile[key] = person[key]
                    voice = self.voices.get(speaker, {})
                    for key in ("tone", "calls_yuuki", "tl_guidance"):
                        if voice.get(key):
                            profile[key] = voice[key]
                self.prompt["speakers"][speaker] = profile

        addresses: set[int] | None = (
            set(self.addresses.get(speaker, ())) if (context == "dialogue" and speaker is not None) else None
        )
        mentions = {int(m) for m in confirmed_mentions}
        # Reviewed BondStory_1124 Uzuki cue for Rin Shibuya (pinned to PriconneRe-TL@b3b12ded).
        if (
            context == "dialogue"
            and speaker == 1060
            and 1130 not in mentions
            and source.count("リン") == 1
            and any(
                cue in source.replace("\\n", "")
                for cue in ("私もリンちゃんみたいな必殺技", "リンちゃんミオちゃん二人に負けない")
            )
        ):
            addresses = (addresses or set()) | {2100}

        sub = self.engine.substitute(
            source,
            context=context,
            active_entry_ids=addresses,
            active_entity_ids=mentions,
        )
        cautions = sub.unconfirmed
        self.line_keys.add(str(line_id))
        self.original[line_id] = (source, speaker, context, sub, cautions)
        if mentions:
            self.line_mentions[line_id] = tuple(sorted(mentions))

        line: dict[str, Any] = {"text": sub.masked_jp}
        if speaker and context == "dialogue":
            line["speaker"] = speaker
        if cautions:
            line["unconfirmed"] = cautions
        self.prompt["lines"][line_id] = line
        for item in sub.ledger:
            self.prompt["tokens"][item.token] = item.en + (item.slot_en or "")
        for term in sub.active_unmasked_terms:
            term_id = term["id"]
            self.prompt["terms"][term_id] = [term["jp"], term["en"]]
            rule = self.engine.entries_by_id[int(term_id)]
            surfaces = [s for s in (rule.get("jp"), *(rule.get("aliases_jp") or ())) if s and s in source]
            if not surfaces and rule.get("jp"):
                surfaces = [str(rule["jp"])]
            term_rule = self.prompt.setdefault("term_rules", {}).setdefault(term_id, {})
            if rule.get("avoid"):
                for key in ("avoid", "enforce", "plural_en", "category", "subtype"):
                    if key in rule:
                        term_rule[key] = rule[key]
                term_rule["id"] = int(term_id)
            if surfaces:
                prev_s = term_rule.setdefault("matched_surfaces", [])
                for s in surfaces:
                    if s not in prev_s:
                        prev_s.append(s)

    def finish(
        self,
        line_id: str | int,
        key: str,
        value: str,
        *,
        newline_mode: str = "exact",
    ) -> FinishResult:
        """Verify and restore a translated XUnity value. Never emit an edited key.

        newline_mode:
        - "exact": exact PROTECTED_SPAN_RE parity (including \\n count; matches upstream worker.py).
        - "strip_rhs": Mimi newline_strip.rhs_fields mode (non-newline spans exact; 0 newlines in RHS).
        - "adaptive": Mimi Protocol v2 adaptive newlines (non-newline spans exact).
        """
        if line_id not in self.original or self.original[line_id][0] != key:
            return FinishResult(line_id=line_id, status="hold", hold_reason="unknown line or changed key")
        source, speaker, context, sub, cautions = self.original[line_id]
        if not isinstance(value, str) or not value.strip() or any(c in value for c in "=\r\n"):
            return FinishResult(line_id=line_id, status="hold", hold_reason="invalid XUnity value")

        report = self.engine.verify_and_restore(
            value,
            sub.ledger,
            context=context,
            speaker_id=speaker,
            active_unmasked_terms=sub.active_unmasked_terms,
            stutter_skips=sub.stutter_skips,
        )
        if context in ("ui", "profile", "unit_name", "skill_name", "item_name"):
            expected = Counter(item.token for item in sub.ledger)
            if any(value.count(token) != count for token, count in expected.items()):
                return FinishResult(line_id=line_id, status="hold", hold_reason="structured token count changed")
        if report.hard_errors:
            return FinishResult(line_id=line_id, status="hold", hold_reason=report.hard_errors)

        restored = report.restored_en or ""
        if newline_mode == "exact":
            if PROTECTED_SPAN_RE.findall(source) != PROTECTED_SPAN_RE.findall(restored):
                return FinishResult(line_id=line_id, status="hold", hold_reason="protected spans changed")
        elif newline_mode == "strip_rhs":
            if STRUCTURAL_PROTECTED_RE.findall(source) != STRUCTURAL_PROTECTED_RE.findall(restored):
                return FinishResult(line_id=line_id, status="hold", hold_reason="protected spans changed")
            if "\\n" in restored or "\n" in restored or "\r" in restored:
                return FinishResult(line_id=line_id, status="hold", hold_reason="unexpected newline in strip_rhs field")
        elif newline_mode == "adaptive":
            if STRUCTURAL_PROTECTED_RE.findall(source) != STRUCTURAL_PROTECTED_RE.findall(restored):
                return FinishResult(line_id=line_id, status="hold", hold_reason="protected spans changed")
        else:
            raise ValueError(f"Unsupported newline_mode: {newline_mode!r}")

        flags = list(dict.fromkeys(report.soft_flags + report.avoid_warnings))
        if cautions:
            flags.append("Review ambiguous reference: " + ", ".join(cautions))
        status = "flag" if flags else "pass"
        return FinishResult(line_id=line_id, status=status, value=restored, flags=flags)

    def fix_name(self, line_id: str | int, source: str, value: str) -> FixNameResult:
        """Only for an entire standalone literal character-name field. Never prose."""
        if source.startswith(("r:", "sr:")):
            return FixNameResult(line_id=line_id, value=value)
        if not isinstance(value, str):
            return FixNameResult(line_id=line_id, value=str(value), flag="invalid name field")
        rows = self.engine.active_entries
        matches = [r for r in rows if source in (r["jp"], *r.get("aliases_jp", []))]
        if len(matches) != 1:
            return FixNameResult(line_id=line_id, value=value, flag="ambiguous or unknown name")
        row = matches[0]
        if value == row["en"]:
            return FixNameResult(line_id=line_id, value=value)
        if row.get("enforce") == "advisory":
            # Advisory entries (e.g. real_world_given_name) must not trap valid translations in DRAFT.
            return FixNameResult(line_id=line_id, value=value)
        competing = any(
            other["en"].casefold() == value.casefold()
            or (
                other["id"] != row["id"]
                and any(bad.casefold() == value.casefold() for bad in other.get("avoid", []))
            )
            for other in rows
        )
        if (
            row["category"] == "character"
            and row.get("subtype") == "avatar_name"
            and row.get("mode") == "auto"
            and row.get("enforce") == "error"
            and "entity_id" not in row
            and source in (row["jp"], *row.get("aliases_jp", []))
            and not competing
        ):
            checked = self.fix_name(line_id, source, row["en"])
            if checked.flag is None:
                return FixNameResult(line_id=line_id, value=checked.value, before=value)
        return FixNameResult(line_id=line_id, value=value, flag="review name in context")

    def to_local_state(
        self,
        *,
        glossary_sha256: str = "",
        db_sha256: str = "",
        resolved_units_sha256: str = "",
        binding_sha256: str = "",
    ) -> dict[str, Any]:
        """Serialize private local Assignment state (never sent to worker)."""
        lines_out: dict[str, dict[str, Any]] = {}
        for lid, (source, speaker, context, sub, cautions) in self.original.items():
            line_rec: dict[str, Any] = {
                "source": source,
                "speaker": speaker,
                "context": context,
                "masked_jp": sub.masked_jp,
                "ledger": [item.to_dict() for item in sub.ledger],
                "active_unmasked_terms": list(sub.active_unmasked_terms),
                "stutter_skips": [list(pair) for pair in sub.stutter_skips],
                "unconfirmed": list(cautions),
            }
            mentions = self.line_mentions.get(lid)
            if mentions:
                line_rec["confirmed_mentions"] = list(mentions)
            lines_out[str(lid)] = line_rec
        gaps_out = [{"key": list(k), "reason": v} for k, v in self.gaps.items()]
        return {
            "schema_version": LOCAL_STATE_SCHEMA_VERSION,
            "glossary_sha256": glossary_sha256,
            "db_sha256": db_sha256,
            "resolved_units_sha256": resolved_units_sha256,
            "binding_sha256": binding_sha256,
            "gaps": gaps_out,
            "lines": lines_out,
        }

    @classmethod
    def from_local_state(
        cls,
        state: Mapping[str, Any],
        *,
        root: Path,
        rule_view_data: dict[str, Any] | None = None,
        safe_external: bool = True,
        expected_glossary_sha256: str | None = None,
        expected_db_sha256: str | None = None,
        expected_resolved_units_sha256: str | None = None,
        expected_binding_sha256: str | None = None,
        verify_canonical: bool = True,
    ) -> Assignment:
        """Reconstruct and integrity-verify a local Assignment strictly for finish()/fix_name()."""
        if not isinstance(state, Mapping):
            raise ValueError("Local Assignment state must be a JSON object")
        sv = state.get("schema_version")
        if type(sv) is not int or sv != LOCAL_STATE_SCHEMA_VERSION:
            raise ValueError(
                f"Invalid local Assignment schema_version={sv!r} (expected {LOCAL_STATE_SCHEMA_VERSION})"
            )
        for field_name, expected_val in (
            ("glossary_sha256", expected_glossary_sha256),
            ("db_sha256", expected_db_sha256),
            ("resolved_units_sha256", expected_resolved_units_sha256),
            ("binding_sha256", expected_binding_sha256),
        ):
            if expected_val is not None:
                actual_val = state.get(field_name)
                if type(actual_val) is not str or actual_val != expected_val:
                    raise ValueError(
                        f"Local Assignment {field_name} mismatch: expected {expected_val!r}, got {actual_val!r}"
                    )

        raw_gaps = state.get("gaps", [])
        if not isinstance(raw_gaps, list):
            raise ValueError("Local Assignment 'gaps' must be a list")
        raw_lines = state.get("lines")
        if not isinstance(raw_lines, Mapping):
            raise ValueError("Local Assignment 'lines' must be an object")

        inst = cls(root, snapshot=None, rule_view_data=rule_view_data, safe_external=safe_external)
        for item in raw_gaps:
            if not isinstance(item, Mapping) or not isinstance(item.get("key"), list):
                raise ValueError("Malformed entry in local Assignment 'gaps'")
            inst.gaps[tuple(item["key"])] = str(item.get("reason", ""))

        fresh = (
            cls(root, snapshot=None, rule_view_data=inst.engine.data, safe_external=safe_external)
            if verify_canonical
            else None
        )

        for lid, rec in raw_lines.items():
            lid_str = str(lid)
            if not isinstance(rec, Mapping):
                raise ValueError(f"Local Assignment line {lid_str!r} must be an object")
            source = rec.get("source")
            context = rec.get("context")
            speaker = rec.get("speaker")
            masked_jp = rec.get("masked_jp")
            raw_ledger = rec.get("ledger")
            raw_unmasked = rec.get("active_unmasked_terms", [])
            raw_stutter = rec.get("stutter_skips", [])
            raw_unconfirmed = rec.get("unconfirmed", [])
            raw_mentions = rec.get("confirmed_mentions", [])

            if type(source) is not str or type(context) is not str or type(masked_jp) is not str:
                raise ValueError(f"Local Assignment line {lid_str!r} missing valid source/context/masked_jp")
            if speaker is not None and (type(speaker) is not int or isinstance(speaker, bool)):
                raise ValueError(f"Local Assignment line {lid_str!r} has invalid speaker={speaker!r}")
            if (
                not isinstance(raw_ledger, list)
                or not isinstance(raw_unmasked, list)
                or not isinstance(raw_stutter, list)
                or not isinstance(raw_unconfirmed, list)
                or not isinstance(raw_mentions, list)
                or not all(type(m) is int and not isinstance(m, bool) and m > 0 for m in raw_mentions)
            ):
                raise ValueError(f"Local Assignment line {lid_str!r} has malformed list fields")

            if fresh is not None:
                if source.startswith(("r:", "sr:")):
                    raise ValueError(f"Local Assignment line {lid_str!r} unexpectedly contains a regex key")
                fresh.add(
                    lid_str,
                    source,
                    speaker=speaker,
                    confirmed_mentions=raw_mentions,
                    context=context,
                )
                canon_sub = fresh.original[lid_str][3]
                canon_ledger = [item.to_dict() for item in canon_sub.ledger]
                canon_stutter = [list(pair) for pair in canon_sub.stutter_skips]
                if (
                    masked_jp != canon_sub.masked_jp
                    or raw_ledger != canon_ledger
                    or raw_unmasked != list(canon_sub.active_unmasked_terms)
                    or raw_stutter != canon_stutter
                    or raw_unconfirmed != list(canon_sub.unconfirmed)
                ):
                    raise ValueError(f"Tampered or stale local Assignment ledger for line {lid_str!r}")
                sub = canon_sub
            else:
                sub = SubstituteOutput(
                    masked_jp=masked_jp,
                    ledger=[LedgerItem.from_dict(x) for x in raw_ledger],
                    active_unmasked_terms=[dict(x) for x in raw_unmasked],
                    stutter_skips=[(str(p[0]), str(p[1])) for p in raw_stutter],
                    unconfirmed=[str(u) for u in raw_unconfirmed],
                )
            inst.line_keys.add(lid_str)
            inst.original[lid_str] = (source, speaker, context, sub, list(sub.unconfirmed))
            if raw_mentions:
                inst.line_mentions[lid_str] = tuple(sorted(raw_mentions))
        return inst
