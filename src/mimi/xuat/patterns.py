"""Curated structured pattern rules and hardened skill_action regex builder."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from mimi.db.store import WorkspaceStore

from .codec import (
    XuatCodecError,
    dotnet_regex_escape,
    format_xuat_regex_line,
    verify_dotnet_regex,
)
from .lookup_forms import compute_four_forms

_PLACEHOLDER_TOKEN_RE = re.compile(r"\{(\d+)\}")
_TRAILING_DIGIT_RE = re.compile(r"^\d")

# Standard PriconneRe-TL numeric capture matching integer and decimal dynamic skill values
SKILL_NUMBER_CAPTURE = r"(\d+(?:\.\d+)?)"


@dataclass(slots=True)
class PatternRule:
    rule_id: str
    kind: str  # r | sr
    pattern: str
    replacement: str
    target_tables: tuple[str, ...]
    requires_group1_dict: bool = False
    enabled: bool = True
    notes: str = ""
    compiled: re.Pattern[str] = field(init=False)

    def __post_init__(self) -> None:
        self.compiled = re.compile(self.pattern)

    def format_xuat_line(self) -> str:
        return format_xuat_regex_line(self.kind, self.pattern, self.replacement)


@dataclass(slots=True)
class PatternPreflightResult:
    active_rules: list[PatternRule] = field(default_factory=list)
    disabled_rules: list[tuple[str, str]] = field(default_factory=list)
    covered_entry_ids: dict[str, str] = field(default_factory=dict)  # entry_id -> rule_id
    warnings: list[str] = field(default_factory=list)


def load_pattern_rules(path: Path | None) -> list[PatternRule]:
    """Load curated pattern rules from config/pattern_rules.json."""
    if path is None or not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    rules: list[PatternRule] = []
    for item in raw.get("rules", []):
        if not item.get("enabled", True):
            continue
        rules.append(
            PatternRule(
                rule_id=str(item["rule_id"]),
                kind=str(item["kind"]).lower(),
                pattern=str(item["pattern"]),
                replacement=str(item["replacement"]),
                target_tables=tuple(str(t) for t in item.get("target_tables", [])),
                requires_group1_dict=bool(item.get("requires_group1_dict", False)),
                enabled=True,
                notes=str(item.get("notes", "")),
            )
        )
    return rules


def preflight_pattern_rules(
    *,
    store: WorkspaceStore,
    rules: list[PatternRule],
    known_literal_shas: set[str],
    verify_dotnet: bool = False,
) -> PatternPreflightResult:
    """Validate curated pattern rules for zero false positives and group-1 dict coverage."""
    res = PatternPreflightResult()
    if not rules:
        return res

    active_entries = [
        dict(r)
        for r in store.conn.execute(
            "SELECT entry_id, source_table, decoded_jp FROM entries WHERE presence_status = 'ACTIVE'"
        ).fetchall()
    ]
    corpus_keys = [
        str(r["decoded_key"])
        for r in store.conn.execute(
            """
            SELECT DISTINCT ce.decoded_key
            FROM tl_corpus_entries ce
            JOIN tl_corpus_files cf ON cf.file_id = ce.file_id
            WHERE cf.ownership = 'UNMANAGED'
            """
        ).fetchall()
    ]

    for rule in rules:
        ok_compile, err = verify_dotnet_regex(rule.pattern, use_powershell=verify_dotnet)
        if not ok_compile:
            res.disabled_rules.append((rule.rule_id, f"compile failed: {err}"))
            res.warnings.append(f"Pattern rule {rule.rule_id} disabled: {err}")
            continue
        try:
            rule.format_xuat_line()
        except XuatCodecError as exc:
            res.disabled_rules.append((rule.rule_id, f"codec error: {exc}"))
            res.warnings.append(f"Pattern rule {rule.rule_id} disabled: {exc}")
            continue

        target_set = set(rule.target_tables)
        # False-positive check against out-of-target active DB entries
        fp_hits: list[str] = []
        for entry in active_entries:
            if entry["source_table"] in target_set:
                continue
            if rule.compiled.search(str(entry["decoded_jp"])):
                fp_hits.append(f"{entry['source_table']}:{str(entry['decoded_jp'])[:40]}")
                if len(fp_hits) >= 3:
                    break
        if fp_hits:
            reason = f"false-positive match outside {sorted(target_set)}: {', '.join(fp_hits)}"
            res.disabled_rules.append((rule.rule_id, reason))
            res.warnings.append(f"Pattern rule {rule.rule_id} disabled ({reason})")
            continue

        # Cross-check against unmanaged corpus keys for unexpected non-target hits
        # (only warn if an sr: rule matches a literal key whose group 1 isn't in dict)
        matched_ids: list[str] = []
        missing_group1 = 0
        for entry in active_entries:
            if entry["source_table"] not in target_set:
                continue
            m = rule.compiled.match(str(entry["decoded_jp"]))
            if not m:
                continue
            if rule.requires_group1_dict:
                g1 = m.group(1) if m.lastindex and m.lastindex >= 1 else ""
                g1_sha = compute_four_forms(g1).trimmed_collapsed_sha
                if g1_sha not in known_literal_shas:
                    missing_group1 += 1
                    continue
            matched_ids.append(str(entry["entry_id"]))

        if missing_group1:
            res.warnings.append(
                f"Pattern rule {rule.rule_id}: {missing_group1} entry/entries kept as literals "
                f"(group-1 capture missing literal dictionary coverage)"
            )
        if not matched_ids:
            # No entries covered (e.g. dictionary not yet populated for group-1); do not emit dead regex
            continue

        # Check unmanaged corpus keys for broad false positives on non-matching dialogue
        unmanaged_fp = 0
        for ck in corpus_keys:
            if rule.compiled.match(ck):
                if rule.requires_group1_dict:
                    m = rule.compiled.match(ck)
                    if m and m.lastindex and m.lastindex >= 1:
                        g1_sha = compute_four_forms(m.group(1)).trimmed_collapsed_sha
                        if g1_sha not in known_literal_shas:
                            unmanaged_fp += 1
        if unmanaged_fp > 20:
            res.warnings.append(
                f"Pattern rule {rule.rule_id}: {unmanaged_fp} unmanaged corpus keys match without group-1 dict"
            )

        res.active_rules.append(rule)
        for eid in matched_ids:
            res.covered_entry_ids.setdefault(eid, rule.rule_id)

    return res


def build_skill_action_regex(
    jp: str,
    en: str,
    *,
    allow_vertical_wrap: bool = False,
    verify_dotnet: bool = False,
) -> str | None:
    """Convert parameterized skill_action JP/EN ({0}, {1}, ...) into a Kevga-safe XUAT r: rule.

    Single-row template only (no multi-action _detailTextList grouping; opt-in via
    --include-skill-action-regex). Key normalization aligns with verified plugin IL:
    - Strips U+3000 (PriconneTLFixup.dll SkillPopupPatch.Postfix).
    - Strips '\\n' by default (PriconneSkillTLFixup.dll SkillTranslationPatch.Prefix)
      or emits '\\n?' when allow_vertical_wrap=True, while preserving '\\r'.
    - Uses .NET-safe dotnet_regex_escape (never Python re.escape).
    - Handles repeated placeholders (e.g. {0} appearing twice) via backreference \\<g>.
    - Uses tightened grouped-number capture that rejects bare commas / malformed groupings.
    - Uses ${N} syntax in replacements so adjacent digits never misparse ($10 vs ${1}0).
    - Verifies compilation and synthetic sample match before returning.
    """
    jp_parts = _PLACEHOLDER_TOKEN_RE.split(jp)
    if len(jp_parts) < 3:
        return None

    pattern_chunks: list[str] = ["^"]
    sample_chunks: list[str] = []
    idx_to_group: dict[str, int] = {}
    group_num = 0
    sample_vals: dict[str, str] = {}

    for i, part in enumerate(jp_parts):
        if i % 2 == 0:
            norm_part = part.replace("\u3000", "")
            if not allow_vertical_wrap:
                norm_part = norm_part.replace("\n", "")
            escaped = dotnet_regex_escape(norm_part)
            if allow_vertical_wrap:
                escaped = escaped.replace("\\n", "\\n?")
            pattern_chunks.append(escaped)
            sample_chunks.append(norm_part)
        else:
            if part in idx_to_group:
                # Repeated placeholder in same template: backreference the first capture group
                pattern_chunks.append(f"\\{idx_to_group[part]}")
                sample_chunks.append(sample_vals[part])
            else:
                group_num += 1
                idx_to_group[part] = group_num
                pattern_chunks.append(SKILL_NUMBER_CAPTURE)
                sample_vals[part] = str(100 + group_num)
                sample_chunks.append(sample_vals[part])

    # Refuse bare-number wildcard regexes if normalization leaves zero literal text
    if not any(sample_chunks[idx] for idx in range(0, len(sample_chunks), 2)):
        return None

    pattern_chunks.append("$")
    pattern = "".join(pattern_chunks)

    # Verify pattern compiles in Python (and optionally .NET) and matches synthetic sample
    ok_compile, _err = verify_dotnet_regex(pattern, use_powershell=verify_dotnet)
    if not ok_compile:
        return None
    sample_str = "".join(sample_chunks)
    try:
        comp = re.compile(pattern)
        if not comp.fullmatch(sample_str):
            return None
        if allow_vertical_wrap and "\n" in sample_str:
            if not comp.fullmatch(sample_str.replace("\n", "")):
                return None
    except re.error:
        return None

    # Escape literal '$' in English text as '$$' for .NET Match.Result before substituting placeholders
    en_safe = en.replace("$", "$$")

    # Emit clean $N by default, falling back to ${N} only when immediately followed by ASCII 0-9
    def _replace_en(match: re.Match[str]) -> str:
        tok = match.group(1)
        g = idx_to_group.get(tok)
        if g is None:
            return match.group(0)
        nxt = en_safe[match.end() : match.end() + 1]
        return f"${{{g}}}" if nxt.isascii() and nxt.isdigit() else f"${g}"

    rep = _PLACEHOLDER_TOKEN_RE.sub(_replace_en, en_safe)

    try:
        return format_xuat_regex_line("r", pattern, rep)
    except XuatCodecError:
        return None
