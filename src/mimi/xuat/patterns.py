"""Curated structured pattern rules, non-skill template_regex compiler, and hardened skill_action regex builder."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.config import NewlineStripConfig, repo_root, strip_lhs_newlines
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
_DOTNET_GROUP_REF_RE = re.compile(r"\$\$|\$\{(\d+)\}|\$(\d+)")
_SPECIFICITY_TOKEN_RE = re.compile(
    r"(\\[dDwWsSbB0-9])"
    r"|(\\.)"
    r"|(\[(?:\\.|[^\]])*\])"
    r"|(\(\?(?:<[=!]|[=!:]|[imsx-]+:?))"
    r"|(\{[0-9,]+\})"
    r"|([?*+^$|()])"
    r"|(\.)"
    r"|([^\\\[\]{}?*+^$|().])"
)

# Standard PriconneRe-TL numeric capture matching integer dynamic skill values
SKILL_NUMBER_CAPTURE = r"(\d+)"

# Non-skill template_regex captures
TEMPLATE_REGEX_NUMBER_CAPTURE = r"([0-9,]+)"
TEMPLATE_REGEX_TEXT_CAPTURE = r"(.+?)"
_AUTO_NUMERIC_SUFFIX_PREFIXES: tuple[str, ...] = (
    "位",
    "日",
    "ピリオド",
    "周",
    "回",
    "体",
    "枚",
    "個",
    "ルピ",
    "月",
)

# PriconneBossDescFixup.dll Rev 4 (ImaterialC/A@8c77a117) captures MasterDB entries 1:1 via native
# UILabel.set_text while keeping 0_MasterDB/Enemies.txt strictly literal-only for O(1) lookup and
# newline safety. Curated pattern rules and non-skill template_regex MUST NEVER target or match these tables.
ENEMY_LITERAL_ONLY_TABLES: frozenset[str] = frozenset(
    {
        "unit_enemy_data",
        "enemy_comment_override",
        "enemy_parameter",
        "enemy_m_parts",
        "enemy_tag_setting",
        "talent_quest_enemy_parameter",
        "abyss_enemy_parameter",
        "tower_enemy_parameter",
        "seven_enemy_parameter",
        "labyrinth_enemy_parameter",
        "invasion_enemy_parameter",
        "hunt_enemy_parameter",
        "zodiac_enemy_parameter",
        "mirage_enemy_parameter",
        "sre_enemy_parameter",
        "mre_enemy_parameter",
        "acn_enemy_parameter",
        "empress_enemy_parameter",
        "sekai_enemy_parameter",
        "secret_dungeon_enemy_info",
        "hatsune_boss_extra_effect",
        "seven_boss_extra_effect",
        "environment_skill_detail",
        "labyrinth_skill_action_replace",
    }
)
TEMPLATE_REGEX_BLOCKED_TABLES: frozenset[str] = ENEMY_LITERAL_ONLY_TABLES | frozenset(
    {"skill_data", "skill_action"}
)


def pattern_specificity_key(pattern: str) -> tuple[int, int, int, str]:
    """Sort key putting more specific regex patterns FIRST (first-match-wins XUAT order)."""
    fixed_literals = 0
    wildcard_dots = 0
    for m in _SPECIFICITY_TOKEN_RE.finditer(pattern):
        if m.group(2) or m.group(8):
            fixed_literals += 1
        elif m.group(7):
            wildcard_dots += 1
    return (-fixed_literals, wildcard_dots, -len(pattern), pattern)


@dataclass(slots=True)
class PatternRule:
    rule_id: str
    kind: str  # r | sr
    pattern: str
    replacement: str
    target_tables: tuple[str, ...]
    target_fields: tuple[str, ...] = ()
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
                target_fields=tuple(str(f) for f in item.get("target_fields", [])),
                requires_group1_dict=bool(item.get("requires_group1_dict", False)),
                enabled=True,
                notes=str(item.get("notes", "")),
            )
        )
    return rules


def load_template_regex_field_specs(
    schema_path: Path | None = None,
) -> dict[tuple[str, str], tuple[str, str]]:
    """Return {(table, field): (kind, capture_mode)} for schema-declared template_regex fields."""
    resolved = schema_path if schema_path is not None else (repo_root() / "config" / "extraction_schema.json")
    if not resolved.is_file():
        return {}
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    specs: dict[tuple[str, str], tuple[str, str]] = {}
    for tname, tspec in (raw.get("tables") or {}).items():
        if not isinstance(tspec, dict) or tspec.get("relation_only"):
            continue
        for fname, fspec in (tspec.get("fields") or {}).items():
            if not isinstance(fspec, dict):
                continue
            if str(fspec.get("export_mode", "literal")) != "template_regex":
                continue
            kind = str(fspec.get("template_regex_kind", "r")).lower()
            cap = str(fspec.get("template_regex_capture", "auto")).lower()
            if kind not in ("r", "sr"):
                raise ValueError(f"Invalid template_regex_kind {kind!r} on {tname}.{fname}")
            if cap not in ("number", "text", "auto"):
                raise ValueError(f"Invalid template_regex_capture {cap!r} on {tname}.{fname}")
            specs[(str(tname), str(fname))] = (kind, cap)
    return specs


def compute_pattern_known_literal_shas(
    conn: sqlite3.Connection,
    *,
    allowed_statuses: Sequence[str] = ("REVIEWED", "APPROVED"),
    newline_strip: NewlineStripConfig | None = None,
) -> set[str]:
    """Compute canonical known literal shas for requires_group1_dict pattern preflight.

    Shared by splitter.py, ownership.py, auto_flow.py, and cli.py status so group-1
    dictionary coverage is 100% consistent across planning, delta reporting, and export.
    """
    nl_cfg = newline_strip if newline_strip is not None else NewlineStripConfig()
    status_list = [str(s).upper() for s in allowed_statuses if str(s).strip()]
    known: set[str] = set()

    if status_list:
        ph = ",".join("?" for _ in status_list)
        rows = conn.execute(
            f"""
            SELECT e.source_table, e.field_path, e.decoded_jp, e.key_collapsed_sha
            FROM entries e
            JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
              AND e.export_mode NOT IN ('skill_action_regex', 'template_regex')
              AND t.status IN ({ph})
              AND t.source_sha256 = e.source_sha256
              AND TRIM(COALESCE(t.en_text, '')) != ''
            """,
            status_list,
        ).fetchall()
        for r in rows:
            jp = str(r["decoded_jp"])
            raw_ksha = str(r["key_collapsed_sha"] or "") or compute_four_forms(jp).trimmed_collapsed_sha
            known.add(raw_ksha)
            if nl_cfg.should_strip_lhs(str(r["source_table"]), str(r["field_path"])):
                stripped = strip_lhs_newlines(jp)
                if stripped != jp:
                    known.add(compute_four_forms(stripped).trimmed_collapsed_sha)

    for r in conn.execute(
        """
        SELECT DISTINCT ce.form_trim_collapsed_sha
        FROM tl_corpus_entries ce
        JOIN tl_corpus_files cf ON cf.file_id = ce.file_id
        WHERE cf.ownership = 'UNMANAGED' AND ce.scope_json IS NULL
        """
    ).fetchall():
        if r[0]:
            known.add(str(r[0]))
    return known


def _is_enemy_protected_entry(entry: dict[str, Any]) -> bool:
    tbl = str(entry["source_table"])
    if tbl in ENEMY_LITERAL_ONLY_TABLES:
        return True
    if tbl == "skill_data":
        raw_ctx = str(entry.get("context_json") or "")
        if '"is_enemy_only_skill": true' in raw_ctx or '"is_enemy_only_skill":true' in raw_ctx:
            try:
                ctx = json.loads(raw_ctx)
                if isinstance(ctx, dict) and bool(ctx.get("is_enemy_only_skill")):
                    return True
            except (TypeError, ValueError):
                pass
    return False


def preflight_pattern_rules(
    *,
    store: WorkspaceStore | None = None,
    conn: sqlite3.Connection | None = None,
    rules: list[PatternRule],
    known_literal_shas: set[str],
    verify_dotnet: bool = False,
) -> PatternPreflightResult:
    """Validate curated pattern rules for zero false positives, enemy-table safety, and group-1 dict coverage."""
    res = PatternPreflightResult()
    if not rules:
        return res

    db_conn = conn if conn is not None else (store.conn if store is not None else None)
    if db_conn is None:
        raise ValueError("preflight_pattern_rules requires either store or conn")

    active_entries = [
        dict(r)
        for r in db_conn.execute(
            "SELECT entry_id, source_table, field_path, decoded_jp, context_json "
            "FROM entries WHERE presence_status = 'ACTIVE'"
        ).fetchall()
    ]
    corpus_keys = [
        str(r["decoded_key"])
        for r in db_conn.execute(
            """
            SELECT DISTINCT ce.decoded_key
            FROM tl_corpus_entries ce
            JOIN tl_corpus_files cf ON cf.file_id = ce.file_id
            WHERE cf.ownership = 'UNMANAGED'
            """
        ).fetchall()
    ]

    for rule in rules:
        # Hard-enforce PriconneBossDescFixup.dll Rev 4 literal-only Enemies.txt boundary
        forbidden_targets = sorted(set(rule.target_tables) & ENEMY_LITERAL_ONLY_TABLES)
        if forbidden_targets:
            reason = f"forbidden enemy literal-only target_tables: {', '.join(forbidden_targets)}"
            res.disabled_rules.append((rule.rule_id, reason))
            res.warnings.append(f"Pattern rule {rule.rule_id} disabled ({reason})")
            continue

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
        target_field_set = set(rule.target_fields)

        def _is_in_target(
            entry: dict[str, Any], target_field_set: set[str] = target_field_set, target_set: set[str] = target_set
        ) -> bool:
            if target_field_set:
                return f"{entry['source_table']}.{entry['field_path']}" in target_field_set
            return str(entry["source_table"]) in target_set

        # False-positive & enemy-boundary check against active DB entries
        fp_hits: list[str] = []
        enemy_hits: list[str] = []
        for entry in active_entries:
            jp_text = str(entry["decoded_jp"])
            if _is_enemy_protected_entry(entry):
                if rule.compiled.search(jp_text):
                    enemy_hits.append(f"{entry['source_table']}:{jp_text[:40]}")
                    if len(enemy_hits) >= 3:
                        break
                continue
            if _is_in_target(entry):
                continue
            if rule.compiled.search(jp_text):
                fp_hits.append(f"{entry['source_table']}.{entry['field_path']}:{jp_text[:40]}")
                if len(fp_hits) >= 3:
                    break

        if enemy_hits:
            reason = f"matched literal-only Enemies.txt entry: {', '.join(enemy_hits)}"
            res.disabled_rules.append((rule.rule_id, reason))
            res.warnings.append(f"Pattern rule {rule.rule_id} disabled ({reason})")
            continue

        if fp_hits:
            scope_desc = sorted(target_field_set) if target_field_set else sorted(target_set)
            reason = f"false-positive match outside {scope_desc}: {', '.join(fp_hits)}"
            res.disabled_rules.append((rule.rule_id, reason))
            res.warnings.append(f"Pattern rule {rule.rule_id} disabled ({reason})")
            continue

        # Collect covered in-target entries (enforcing group-1 dictionary coverage for sr: rules)
        matched_ids: list[str] = []
        missing_group1 = 0
        for entry in active_entries:
            if not _is_in_target(entry):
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


def compile_template_regex_pattern(
    jp: str,
    *,
    capture_mode: str = "auto",
) -> tuple[str, list[str], str] | None:
    """Compile a non-skill JP template containing {0}/{1}/... into a .NET regex pattern.

    Returns (pattern, slot_order, synthetic_sample) or None if the string has no {N}
    placeholders or no literal context around them (refuses bare '{0}' wildcards).
    Preserves exact newlines ('\\n') and full-width spaces (unlike skill_action_regex).
    """
    jp_parts = _PLACEHOLDER_TOKEN_RE.split(jp)
    if len(jp_parts) < 3:
        return None

    cap_mode = capture_mode.lower()
    if cap_mode not in ("number", "text", "auto"):
        raise ValueError(f"Unsupported template_regex capture_mode: {capture_mode!r}")

    pattern_chunks: list[str] = ["^"]
    sample_chunks: list[str] = []
    idx_to_group: dict[str, int] = {}
    slot_order: list[str] = []
    sample_vals: dict[str, str] = {}
    group_num = 0

    for i, part in enumerate(jp_parts):
        if i % 2 == 0:
            pattern_chunks.append(dotnet_regex_escape(part))
            sample_chunks.append(part)
        else:
            if part in idx_to_group:
                pattern_chunks.append(f"\\{idx_to_group[part]}")
                sample_chunks.append(sample_vals[part])
            else:
                group_num += 1
                idx_to_group[part] = group_num
                slot_order.append(part)
                next_lit = jp_parts[i + 1] if i + 1 < len(jp_parts) else ""
                if cap_mode == "number":
                    use_num = True
                elif cap_mode == "text":
                    use_num = False
                else:
                    use_num = any(next_lit.startswith(pfx) for pfx in _AUTO_NUMERIC_SUFFIX_PREFIXES)
                if use_num:
                    pattern_chunks.append(TEMPLATE_REGEX_NUMBER_CAPTURE)
                    sample_vals[part] = str(100 + group_num)
                else:
                    pattern_chunks.append(TEMPLATE_REGEX_TEXT_CAPTURE)
                    sample_vals[part] = f"Sample{group_num}"
                sample_chunks.append(sample_vals[part])

    # Refuse bare-placeholder wildcard regexes if zero non-whitespace literal text exists
    if not any(jp_parts[idx].strip() for idx in range(0, len(jp_parts), 2)):
        return None

    pattern_chunks.append("$")
    return "".join(pattern_chunks), slot_order, "".join(sample_chunks)


def build_template_regex(
    jp: str,
    en: str,
    *,
    kind: str = "r",
    capture_mode: str = "auto",
    verify_dotnet: bool = False,
) -> str | None:
    """Compile an ordinary non-skill {0}/{1}/... JP+EN entry into a Kevga-safe XUAT r:/sr: line."""
    k = kind.lower()
    if k not in ("r", "sr"):
        raise ValueError(f"Unsupported template_regex kind: {kind!r}")

    compiled = compile_template_regex_pattern(jp, capture_mode=capture_mode)
    if compiled is None:
        return None
    pattern, slot_order, sample_str = compiled

    ok_compile, _err = verify_dotnet_regex(pattern, use_powershell=verify_dotnet)
    if not ok_compile:
        return None
    try:
        comp = re.compile(pattern)
        if not comp.fullmatch(sample_str):
            return None
    except re.error:
        return None

    idx_to_group = {slot: pos + 1 for pos, slot in enumerate(slot_order)}
    en_safe = en.replace("$", "$$")

    def _replace_en(match: re.Match[str]) -> str:
        tok = match.group(1)
        g = idx_to_group.get(tok)
        if g is None:
            return match.group(0)
        nxt = en_safe[match.end() : match.end() + 1]
        return f"${{{g}}}" if nxt.isascii() and nxt.isdigit() else f"${g}"

    rep = _PLACEHOLDER_TOKEN_RE.sub(_replace_en, en_safe)

    try:
        return format_xuat_regex_line(k, pattern, rep)
    except XuatCodecError:
        return None


def template_regex_replacement_to_en(replacement: str, slot_order: Sequence[str]) -> str:
    """Inverse of build_template_regex replacement encoding ($g / ${g} -> {slot}, $$ -> $)."""
    def _restore(match: re.Match[str]) -> str:
        raw = match.group(0)
        if raw == "$$":
            return "$"
        grp_str = match.group(1) or match.group(2)
        if grp_str is None:
            return raw
        idx = int(grp_str) - 1
        if 0 <= idx < len(slot_order):
            return f"{{{slot_order[idx]}}}"
        return raw

    return _DOTNET_GROUP_REF_RE.sub(_restore, replacement)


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
