"""Curated structured pattern rules, non-skill template_regex compiler, and hardened skill_action regex builder."""

from __future__ import annotations

import json
import logging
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
from .lookup_forms import compute_four_forms, effective_ksha, effective_lhs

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
    logger = logging.getLogger(__name__)
    try:
        items = json.loads(path.read_text(encoding="utf-8"))["rules"]
        if not isinstance(items, list):
            raise ValueError("rules must be a list")
    except (OSError, KeyError, TypeError, ValueError, RecursionError) as exc:
        logger.error("Curated patterns disabled: %s", exc)
        return []
    rules = []
    for i, item in enumerate(items):
        try:
            if item.get("enabled", True) is not True:
                continue
            if any(not isinstance(item[k], str) or not item[k].strip()
                   for k in ("rule_id", "kind", "pattern", "replacement")):
                raise ValueError("missing rule text")
            for key in ("target_tables", "target_fields"):
                scope = item.get(key, [])
                if not isinstance(scope, list) or any(not isinstance(t, str) or not t for t in scope):
                    raise ValueError("invalid target scope")
            rules.append(PatternRule(
                item["rule_id"], item["kind"].lower(), item["pattern"], item["replacement"],
                tuple(item.get("target_tables", [])), tuple(item.get("target_fields", [])),
                requires_group1_dict=bool(item.get("requires_group1_dict", False)),
                notes=str(item.get("notes", "")),
            ))
        except (AttributeError, KeyError, TypeError, ValueError, re.error, OverflowError, RecursionError) as exc:
            logger.error("Curated pattern %d disabled: %s", i, exc)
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


# One bounded ASCII number in escaped fixed context. No dictionary recursion.
_CAPTURE = re.compile(r"\(\[0-9\]\{1,([1-9])\}\)")
_REFERENCE = re.compile(r"\$\{1\}|\$1(?![0-9])")


def _dynamic_shape(rule: PatternRule) -> bool:
    if (not rule.enabled or rule.kind != "r" or rule.requires_group1_dict
            or len(rule.pattern) > 512 or rule.compiled.groups != 1
            or not rule.pattern.startswith("^") or not rule.pattern.endswith("$")):
        return False
    parts = _CAPTURE.split(rule.pattern[1:-1])
    if len(parts) != 3:
        return False
    fixed = parts[0] + parts[2]
    if not fixed.strip() or not re.fullmatch(r"(?:[^\\.*+?^{}$()|\[\]\r\n]|\\[\\.*+?^{}$()|\[\] #-])*", fixed):
        return False
    text, count = _REFERENCE.subn("", rule.replacement)
    return count == 1 and "$" not in text and bool(text.strip())


def preflight_pattern_rules(
    *,
    store: WorkspaceStore | None = None,
    conn: sqlite3.Connection | None = None,
    rules: list[PatternRule],
    known_literal_shas: set[str],
    verify_dotnet: bool = False,
    newline_strip: NewlineStripConfig | None = None,
) -> PatternPreflightResult:
    """Only suppress after every active alias has one exact, safe runtime rendering."""
    res = PatternPreflightResult()
    if not rules:
        return res

    from mimi.db.readonly_snapshot import _parse_snapshot_row
    from mimi.workpack.materialize import literal_error

    db = conn if conn is not None else (store.conn if store is not None else None)
    if db is None:
        raise ValueError("preflight_pattern_rules requires either store or conn")
    latest = db.execute("SELECT * FROM snapshots ORDER BY snapshot_id DESC LIMIT 1").fetchone()
    try:
        snapshot = _parse_snapshot_row(dict(latest)) if latest else None
    except ValueError:
        snapshot = None
    if snapshot is None:
        res.disabled_rules.extend((r.rule_id, "unverified snapshot") for r in rules)
        res.warnings.append("Curated patterns disabled without a verified workspace snapshot")
        return res
    policy = newline_strip or NewlineStripConfig()
    active = []
    blocked = set(known_literal_shas)
    for raw in db.execute("""
        SELECT e.entry_id, e.source_table, e.field_path, e.decoded_jp, e.context_json,
               e.key_collapsed_sha, e.export_mode, e.source_sha256, e.tags_json, e.placeholders_json,
               e.last_snapshot_id, t.entry_id AS translated
        FROM entries e LEFT JOIN translations t USING(entry_id)
        WHERE e.presence_status = 'ACTIVE'
    """):
        row = dict(raw)
        jp = row["decoded_jp"]
        lhs = effective_lhs(row, policy)
        keys = {row["key_collapsed_sha"] or compute_four_forms(jp).trimmed_collapsed_sha,
                effective_ksha(row, policy)}
        if row["source_table"] == "skill_data" and row["field_path"] == "description" and "{0}" in jp:
            blocked.update(compute_four_forms(jp.replace("{0}", d)).trimmed_collapsed_sha for d in "１２３４")
        active.append((row, jp, lhs, keys))
    corpus = [r[0] for r in db.execute("""
        SELECT DISTINCT ce.decoded_key FROM tl_corpus_entries ce
        JOIN tl_corpus_files cf USING(file_id) WHERE cf.ownership = 'UNMANAGED'
    """) if r[0]]

    def disable(rule, reason):
        res.disabled_rules.append((rule.rule_id, reason))
        res.warnings.append(f"Pattern rule {rule.rule_id} disabled ({reason})")

    admitted = []
    claims = set()
    overlaps = set()
    for rule in rules:
        if not _dynamic_shape(rule) or set(rule.target_tables) & ENEMY_LITERAL_ONLY_TABLES:
            disable(rule, "unsupported dynamic shape or scope")
            continue
        try:
            rule.format_xuat_line()
        except XuatCodecError as exc:
            disable(rule, str(exc))
            continue
        if any(rule.compiled.search(key) for key in corpus):
            disable(rule, "unmanaged corpus collision")
            continue
        matched = {}
        values = {}
        denied = blocked.copy()
        for row, jp, lhs, keys in active:
            match = rule.compiled.search(jp)
            if not match and not rule.compiled.search(lhs):
                denied.update(keys)
                continue
            table = row["source_table"]
            field = f"{table}.{row['field_path']}"
            if (not match or match.end() != len(jp) or lhs != jp or row["export_mode"] != "literal"
                    or row["last_snapshot_id"] != snapshot.snapshot_id
                    or table in snapshot.preserved_optional_tables
                    or (table, row["field_path"]) in snapshot.preserved_optional_fields
                    or row["translated"] or _is_enemy_protected_entry(row)
                    or "glossary_v4_name" in (row["context_json"] or "")
                    or (table not in rule.target_tables if not rule.target_fields else field not in rule.target_fields)
                    or (rule.target_tables and table not in rule.target_tables)):
                disable(rule, "partial match, protected owner or out of scope")
                break
            en = _REFERENCE.sub(match[1], rule.replacement)
            if literal_error(row, en, policy) or any(values.setdefault(k, en) != en for k in keys):
                disable(rule, "invalid or competing output")
                break
            matched[row["entry_id"]] = (jp, en)
        else:
            if not matched or denied.intersection(values):
                disable(rule, "no positive or conflicting literal alias")
                continue
            # Mandatory even if optional checks for legacy templates are off.
            sample, expected = next(iter(matched.values()))
            ok, error = verify_dotnet_regex(rule.pattern, use_powershell=True,
                                            probe=(sample, rule.replacement, expected))
            if not ok:
                disable(rule, error)
                continue
            tokens = set(values) | {rule.rule_id}
            overlaps.update(claims.intersection(tokens))
            claims.update(tokens)
            admitted.append((rule, matched, tokens))
    for rule, matched, tokens in admitted:
        if overlaps.intersection(tokens):
            disable(rule, "overlapping runtime rule")
            continue
        res.active_rules.append(rule)
        res.covered_entry_ids.update(dict.fromkeys(matched, rule.rule_id))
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
