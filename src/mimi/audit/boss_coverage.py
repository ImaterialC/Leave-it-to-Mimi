"""Read-only boss description & enemy literal coverage audit (PriconneBossDescFixup Rev 4 gate)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mimi.xuat.boss_desc import boss_lengths, format_boss_description_en, parse_boss_context
from mimi.xuat.codec import parse_xuat_line, split_xuat_lines
from mimi.xuat.exporter import expand_enemy_skill_slot_placeholders
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import ENEMIES_REL_PATH

DEFAULT_MAX_CHARS_PER_TRANSLATION = 2000

_ENEMY_NAME_TABLES: tuple[str, ...] = (
    "unit_enemy_data",
    "enemy_parameter",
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
    "enemy_m_parts",
)
_BOSS_EXTRA_TABLES: tuple[str, ...] = (
    "hatsune_boss_extra_effect",
    "seven_boss_extra_effect",
    "environment_skill_detail",
    "labyrinth_skill_action_replace",
)
_MAX_CHARS_INI_RE = re.compile(r"^\s*MaxCharactersPerTranslation\s*=\s*(\d+)\s*$", re.MULTILINE | re.IGNORECASE)


def _read_max_chars_setting(tl_config_ini: Path | None) -> int:
    if tl_config_ini is None or not tl_config_ini.is_file():
        return DEFAULT_MAX_CHARS_PER_TRANSLATION
    try:
        text = tl_config_ini.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return DEFAULT_MAX_CHARS_PER_TRANSLATION
    m = _MAX_CHARS_INI_RE.search(text)
    if m:
        val = int(m.group(1))
        if val > 0:
            return val
    return DEFAULT_MAX_CHARS_PER_TRANSLATION


def _parse_xuat_file_inventory(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "exists": False,
            "path": str(path),
            "literal_rows": 0,
            "distinct_literal_keys": 0,
            "regex_rules": 0,
            "malformed_lines": 0,
            "duplicate_conflicts": 0,
            "literals": {},
            "regex_preview": [],
        }
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    literals: dict[str, set[str]] = defaultdict(set)
    literal_rows = 0
    regex_rules = 0
    malformed = 0
    regex_preview: list[dict[str, str]] = []
    for idx, line in enumerate(split_xuat_lines(text), start=1):
        parsed = parse_xuat_line(line, idx)
        if parsed.kind == "entry":
            literal_rows += 1
            literals[parsed.decoded_key].add(parsed.decoded_value)
        elif parsed.kind == "regex":
            regex_rules += 1
            if len(regex_preview) < 25:
                regex_preview.append(
                    {"line": str(idx), "kind": parsed.regex_kind, "pattern": parsed.decoded_key[:120]}
                )
        elif parsed.kind == "malformed":
            malformed += 1
    dup_conflicts = sum(1 for vals in literals.values() if len(vals) > 1)
    return {
        "exists": True,
        "path": str(path),
        "literal_rows": literal_rows,
        "distinct_literal_keys": len(literals),
        "regex_rules": regex_rules,
        "malformed_lines": malformed,
        "duplicate_conflicts": dup_conflicts,
        "literals": literals,
        "regex_preview": regex_preview,
    }


def audit_boss_coverage(
    *,
    ro_conn: sqlite3.Connection | None,
    tl_text_dir: Path,
    tl_config_ini: Path | None = None,
    enemy_tables: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Audit literal coverage for boss descriptions, enemy skills, Shadow names, and legacy regex files."""
    max_chars = _read_max_chars_setting(tl_config_ini)
    target_enemy_tables = set(enemy_tables or _ENEMY_NAME_TABLES)

    buckets: dict[str, dict[str, set[str]]] = defaultdict(lambda: {"total": set(), "translated": set()})
    untranslated_shadows: set[str] = set()
    all_shadows: set[str] = set()
    enemy_skill_expanded_keys = 0
    enemy_skill_unmapped_templates: list[str] = []
    max_jp_len = 0
    max_en_len = 0
    over_limit_jp: list[dict[str, Any]] = []
    over_limit_en: list[dict[str, Any]] = []
    measurements = []
    expanded_keys = set()
    required_literals = set()
    modular_sources = defaultdict(list)
    linked_templates = set()

    if ro_conn is not None:
        rows = ro_conn.execute(
            """
            SELECT
                e.source_table, e.field_path, e.record_key, e.decoded_jp,
                e.source_sha256, e.key_collapsed_sha, e.context_json,
                t.en_text, t.status AS tl_status, t.source_sha256 AS tl_source_sha256
            FROM entries e
            LEFT JOIN translations t ON t.entry_id = e.entry_id
            WHERE e.presence_status = 'ACTIVE'
            ORDER BY e.source_table, e.field_path, e.record_key
            """
        ).fetchall()

        for r in rows:
            tbl = str(r["source_table"])
            fld = str(r["field_path"])
            jp = str(r["decoded_jp"])
            ksha = str(r["key_collapsed_sha"] or "") or compute_four_forms(jp).trimmed_collapsed_sha
            en = str(r["en_text"] or "").strip()
            is_tl = (
                str(r["tl_status"] or "") in ("REVIEWED", "APPROVED")
                and str(r["tl_source_sha256"] or "") == str(r["source_sha256"])
                and bool(en)
            )
            ctx = parse_boss_context(r["context_json"])

            if tbl == "skill_data" and fld == "description" and "【スキル{0}】" in jp:
                modular_sources[ksha].append(str(r["record_key"]))
                if ctx.get("is_enemy_only_skill") is True:
                    linked_templates.add(ksha)

            bucket_name = ""
            pairs = [(jp, en)]
            if tbl == "unit_enemy_data" and fld == "comment":
                bucket_name = "unit_enemy_data.comment"
            elif tbl == "enemy_comment_override" and fld == "comment":
                bucket_name = "enemy_comment_override.comment"
            elif tbl == "skill_data" and fld == "description" and ctx.get("is_enemy_only_skill") is True:
                bucket_name = "enemy_only.skill_data.description"
                if "{0}" in jp or "{disp_order" in jp:
                    raw_slots = ctx.get("enemy_skill_slots") or []
                    pairs, warns = expand_enemy_skill_slot_placeholders(
                        jp, en if is_tl else None, raw_slots if isinstance(raw_slots, list) else []
                    )
                    if warns:
                        enemy_skill_unmapped_templates.append(str(r["record_key"]))
                        pairs = []
                    else:
                        enemy_skill_expanded_keys += len(pairs)
                        expanded_keys.update(compute_four_forms(k).trimmed_collapsed_sha for k, _ in pairs)
            elif tbl in target_enemy_tables and fld in ("unit_name", "name", "name_jp", "enemy_name"):
                bucket_name = "enemy_names"
                if "シャドウ" in jp:
                    all_shadows.add(jp)
                    if not is_tl:
                        untranslated_shadows.add(jp)
            elif tbl in _BOSS_EXTRA_TABLES:
                bucket_name = "boss_extra_and_env_effects"

            if not bucket_name:
                continue

            b = buckets[bucket_name]
            b["total"].add(ksha)
            if is_tl:
                b["translated"].add(ksha)

            if bucket_name in ("unit_enemy_data.comment", "enemy_comment_override.comment",
                               "enemy_only.skill_data.description"):
                for source, target in pairs:
                    required_literals.add(source)
                    size = boss_lengths(source, format_boss_description_en(target) if is_tl else "", max_chars)
                    if fld == "comment":
                        max_jp_len = max(max_jp_len, size.jp_utf16)
                        max_en_len = max(max_en_len, size.en_utf16)
                    detail = dict(table=tbl, record_key=str(r["record_key"]),
                                  key=compute_four_forms(source).trimmed_collapsed_sha,
                                  jp_utf16=size.jp_utf16, en_utf16=size.en_utf16 if is_tl else None)
                    measurements.append(dict(detail, verify_lookup=size.source_over_limit))
                    if size.source_over_limit:
                        over_limit_jp.append(dict(detail, length=size.jp_utf16))
                    if size.en_utf16 > max_chars:
                        over_limit_en.append(dict(detail, length=size.en_utf16))

    for key, records in modular_sources.items():
        if key not in linked_templates:
            enemy_skill_unmapped_templates.extend(records)

    # Managed Enemies.txt vs unmanaged legacy BossDesc / MobsRegex / ShadowRegex
    managed_enemies_inv = _parse_xuat_file_inventory(tl_text_dir / ENEMIES_REL_PATH)
    actual = managed_enemies_inv["literals"]
    actual_forms = {compute_four_forms(k).trimmed_collapsed_sha for k in actual}
    unmatched = required_literals - actual.keys()
    missing = sorted(k for k in unmatched if compute_four_forms(k).trimmed_collapsed_sha not in actual_forms)
    raw_templates = sorted(k for k, values in actual.items()
                           if "{0}" in k or any("{0}" in value for value in values))
    literal_errors = any(managed_enemies_inv[k] for k in ("regex_rules", "malformed_lines", "duplicate_conflicts"))
    bossdesc_inv = _parse_xuat_file_inventory(tl_text_dir / "Enemy" / "BossDesc.txt")
    mobs_regex_inv = _parse_xuat_file_inventory(tl_text_dir / "Enemy" / "MobsRegex.txt")
    shadow_regex_inv = _parse_xuat_file_inventory(tl_text_dir / "Enemy" / "ShadowRegex.txt")

    cross_file_conflicts: list[dict[str, Any]] = []
    shared_keys = sorted(
        set(managed_enemies_inv["literals"].keys()) & set(bossdesc_inv["literals"].keys())
    )
    for key in shared_keys:
        m_vals = sorted(managed_enemies_inv["literals"][key])
        b_vals = sorted(bossdesc_inv["literals"][key])
        if m_vals != b_vals:
            # In descending OrdinalIgnoreCase load order, 0_MasterDB/Enemies.txt loads after
            # Enemy/BossDesc.txt and therefore wins inside the same scope.
            cross_file_conflicts.append(
                {
                    "key": key[:120],
                    "winner": ENEMIES_REL_PATH,
                    "managed_values": m_vals[:3],
                    "legacy_values": b_vals[:3],
                }
            )

    coverage_summary: dict[str, dict[str, Any]] = {}
    for name in sorted(buckets):
        tot = len(buckets[name]["total"])
        tl = len(buckets[name]["translated"])
        coverage_summary[name] = {
            "unique_total": tot,
            "unique_translated": tl,
            "unique_pending": tot - tl,
            "pct_translated": round(100.0 * tl / tot, 2) if tot else 100.0,
        }

    # Summarize remaining Shadow name coverage explicitly
    shadow_translated = len(all_shadows) - len(untranslated_shadows)
    coverage_summary["shadow_names_subset"] = {
        "unique_total": len(all_shadows),
        "unique_translated": shadow_translated,
        "unique_pending": len(untranslated_shadows),
        "pct_translated": round(100.0 * shadow_translated / len(all_shadows), 2) if all_shadows else 100.0,
    }

    legacy_files_summary = {
        name: {k: v for k, v in inv.items() if k != "literals"}
        for name, inv in (
            ("0_MasterDB/Enemies.txt", managed_enemies_inv),
            ("Enemy/BossDesc.txt", bossdesc_inv),
            ("Enemy/MobsRegex.txt", mobs_regex_inv),
            ("Enemy/ShadowRegex.txt", shadow_regex_inv),
        )
    }

    shadow_status_counts = Counter(
        "untranslated" if s in untranslated_shadows else "translated" for s in all_shadows
    )
    return {
        "workspace_db_loaded": ro_conn is not None,
        "max_chars_per_translation": max_chars,
        "lengths_utf16": measurements,
        "max_boss_comment_jp_chars": max_jp_len,
        "max_boss_comment_en_chars": max_en_len,
        "over_limit_jp": over_limit_jp[:50],
        "over_limit_en": over_limit_en[:50],
        "coverage": coverage_summary,
        "shadow_status_counts": dict(shadow_status_counts),
        "untranslated_shadows_sample": sorted(untranslated_shadows)[:50],
        "enemy_skill_expanded_literal_count": enemy_skill_expanded_keys,
        "enemy_skill_distinct_expanded_keys": len(expanded_keys),
        "enemy_skill_unmapped_templates": sorted(set(enemy_skill_unmapped_templates)),
        "legacy_files": legacy_files_summary,
        "enemies_vs_bossdesc_shared_keys": len(shared_keys),
        "enemies_vs_bossdesc_conflicts_count": len(cross_file_conflicts),
        "enemies_vs_bossdesc_conflicts_sample": cross_file_conflicts[:50],
        "enemy_whitespace_alias_count": len(unmatched) - len(missing),
        "missing_enemy_literal_count": len(missing),
        "missing_enemy_literal_sample": missing[:50],
        "raw_enemy_template_count": len(raw_templates),
        "raw_enemy_template_sample": raw_templates[:50],
        "regex_retirement_ready": bool(
            ro_conn is not None
            and coverage_summary.get("unit_enemy_data.comment", {}).get("unique_pending", 0) == 0
            and coverage_summary.get("enemy_comment_override.comment", {}).get("unique_pending", 0) == 0
            and coverage_summary.get("enemy_only.skill_data.description", {}).get("unique_pending", 0) == 0
            and managed_enemies_inv["exists"] and not (missing or raw_templates or literal_errors)
            and not untranslated_shadows
            and not enemy_skill_unmapped_templates
            and not over_limit_jp
        ),
    }


def write_boss_coverage_reports(report: dict[str, Any], reports_dir: Path) -> tuple[Path, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / "boss_desc_coverage.json"
    md_path = reports_dir / "boss_desc_coverage.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        "# Boss Description & Enemy Literal Coverage Audit",
        "",
        f"- **Workspace DB loaded:** `{report['workspace_db_loaded']}`",
        f"- **Enemy keys matched through whitespace aliases** {report['enemy_whitespace_alias_count']}",
        f"- **Unmapped enemy templates** {len(report['enemy_skill_unmapped_templates'])}",
        f"- **Missing enemy literals:** {report['missing_enemy_literal_count']}",
        f"- **Raw enemy templates:** {report['raw_enemy_template_count']}",
        f"- **Regex retirement ready (literal gate only; live Observe still required):** `{report['regex_retirement_ready']}`",
        f"- **MaxCharactersPerTranslation:** `{report['max_chars_per_translation']}` "
        f"(comment UTF-16 max JP={report['max_boss_comment_jp_chars']}, EN={report['max_boss_comment_en_chars']})",
        f"- **Enemy `{{0}}` expanded literal count:** `{report['enemy_skill_expanded_literal_count']}` "
        f"(unmapped templates: `{len(report['enemy_skill_unmapped_templates'])}`)",
        "",
        "## Coverage by Surface",
        "",
        "| Surface | Unique Total | Translated | Pending | Coverage |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, info in report["coverage"].items():
        lines.append(
            f"| `{name}` | {info['unique_total']:,} | {info['unique_translated']:,} | "
            f"{info['unique_pending']:,} | {info['pct_translated']:.2f}% |"
        )

    lines.extend(
        [
            "",
            "## Legacy File Inventory & Cross-File Conflicts",
            "",
            "| File | Exists | Literal Rows | Unique Keys | Regex Rules | Malformed | Internal Conflicts |",
            "|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for fname, inv in report["legacy_files"].items():
        lines.append(
            f"| `{fname}` | `{inv['exists']}` | {inv['literal_rows']:,} | {inv['distinct_literal_keys']:,} | "
            f"{inv['regex_rules']:,} | {inv['malformed_lines']:,} | {inv['duplicate_conflicts']:,} |"
        )
    lines.extend(
        [
            "",
            f"- **Shared keys (`0_MasterDB/Enemies.txt` vs `Enemy/BossDesc.txt`):** "
            f"{report['enemies_vs_bossdesc_shared_keys']:,} "
            f"(divergent conflicts: {report['enemies_vs_bossdesc_conflicts_count']:,}; "
            "`0_MasterDB/Enemies.txt` wins in descending OrdinalIgnoreCase load order)",
        ]
    )
    if report["enemies_vs_bossdesc_conflicts_sample"]:
        lines.extend(["", "### Sample Conflicts (first 20)", ""])
        for c in report["enemies_vs_bossdesc_conflicts_sample"][:20]:
            lines.append(
                f"- `{c['key']}`: Enemies={c['managed_values'][:1]!r} vs BossDesc={c['legacy_values'][:1]!r}"
            )
    if report["untranslated_shadows_sample"]:
        lines.extend(["", f"### Untranslated Shadow Names ({len(report['untranslated_shadows_sample'])} shown)", ""])
        for nm in report["untranslated_shadows_sample"][:25]:
            lines.append(f"- `{nm}`")
    if report["over_limit_jp"] or report["over_limit_en"]:
        lines.extend(["", "### UTF-16 lengths above the configured threshold", "",
                      "Verify literal lookup for long sources. English length is informational.", ""])
        for item in (*report["over_limit_jp"][:10], *report["over_limit_en"][:10]):
            lines.append(f"- `{item['table']}` `{item['record_key']}` JP={item['jp_utf16']} EN={item['en_utf16']}")

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path
