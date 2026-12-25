"""Markdown/JSON audit report writer and optional repair-workpack generator."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .auditor import AuditReport


def write_audit_reports(report: AuditReport, out_dir: Path) -> tuple[Path, Path]:
    """Write audit_report.json and audit_report.md into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "audit_report.json"
    md_path = out_dir / "audit_report.md"

    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    lines: list[str] = [
        "# PriconneRe-TL Audit Report",
        "",
        f"- **Generated:** `{report.generated_at}`",
        f"- **Target:** `{report.tl_text_dir}`",
        f"- **Files Scanned:** {report.files_scanned} "
        f"(Managed: {report.ownership_breakdown.get('MANAGED', 0)}, "
        f"Legacy Renamed: {report.ownership_breakdown.get('LEGACY_RENAMED', 0)}, "
        f"Unmanaged: {report.ownership_breakdown.get('UNMANAGED', 0)})",
        f"- **Entries / Regexes Scanned:** {report.entries_scanned:,} / {report.regexes_scanned:,}",
        f"- **Findings:** ERROR={report.counts_by_severity.get('ERROR', 0):,}, "
        f"WARNING={report.counts_by_severity.get('WARNING', 0):,}, "
        f"INFO={report.counts_by_severity.get('INFO', 0):,}",
        "",
        "## Findings by Category",
        "",
        "| Category | Count |",
        "|---|---:|",
    ]
    for cat, cnt in sorted(report.counts_by_category.items(), key=lambda x: (-x[1], x[0])):
        lines.append(f"| `{cat}` | {cnt:,} |")

    if report.db_coverage:
        lines.extend(
            [
                "",
                "## Game DB Coverage (`master_cdb_derived.db`)",
                "",
                "| Category | DB Entries | Covered in PriconneRe-TL | Coverage % | Mimi DB Translated |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        for row in report.db_coverage:
            lines.append(
                f"| {row['category']} | {row['db_entries']:,} | "
                f"{row['covered_in_priconnere_tl']:,} | {row['coverage_pct']:.1f}% | "
                f"{row['mimi_db_translated']:,} |"
            )

    errors_and_warns = [f for f in report.findings if f.severity in ("ERROR", "WARNING")]
    if errors_and_warns:
        top_files = Counter(f.rel_path for f in errors_and_warns).most_common(15)
        lines.extend(
            [
                "",
                "## Top Files with Errors/Warnings",
                "",
                "| File | Issues |",
                "|---|---:|",
            ]
        )
        for rel, cnt in top_files:
            lines.append(f"| `{rel}` | {cnt:,} |")

        lines.extend(
            [
                "",
                "## Sample Actionable Findings (First 100 Errors/Warnings)",
                "",
                "| Severity | Category | Location | Message |",
                "|---|---|---|---|",
            ]
        )
        for f in errors_and_warns[:100]:
            msg = f.message.replace("|", "\\|")
            lines.append(f"| {f.severity} | `{f.category}` | `{f.rel_path}:{f.line_no}` | {msg} |")

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


def emit_audit_fix_workpacks(report: AuditReport, workpack_dir: Path, *, max_per_batch: int = 80) -> dict[str, Any]:
    """Turn actionable audit errors/warnings into ready-to-edit fix workpacks."""
    actionable = [
        f
        for f in report.findings
        if f.category
        in (
            "JP_LEAK_IN_VALUE",
            "GLOSSARY_VIOLATION",
            "UNESCAPED_EQUALS_RHS",
            "UNBALANCED_TAGS",
            "PLACEHOLDER_MISMATCH",
            "TL_NOTE_LEAK",
            "XU003_TOKEN_LEAK",
            "DUPLICATE_KEY_CONFLICT",
        )
    ]
    fix_dir = workpack_dir / "workpacks" / "AuditFixes"
    fix_dir.mkdir(parents=True, exist_ok=True)
    batches: list[str] = []

    for start in range(0, len(actionable), max_per_batch):
        chunk = actionable[start : start + max_per_batch]
        idx = (start // max_per_batch) + 1
        batch_id = f"audit_fix_p{idx:02d}"
        payload = {
            "workpack_id": batch_id,
            "kind": "audit_fix",
            "items": [f.to_dict() for f in chunk],
        }
        (fix_dir / f"{batch_id}.workpack.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        items_json = json.dumps(payload["items"], ensure_ascii=False, indent=2)
        fence_len = 3
        run = 0
        for ch in items_json:
            if ch == "`":
                run += 1
                if run >= fence_len:
                    fence_len = run + 1
            else:
                run = 0
        fence = "`" * fence_len
        prompt_lines = [
            f"# Audit Fix Batch: `{batch_id}`",
            "",
            "Fix each `PriconneRe-TL` defect listed below without changing any left-hand JP key.",
            f"{fence}json",
            items_json,
            fence,
            "",
        ]
        (fix_dir / f"{batch_id}.prompt.md").write_text("\n".join(prompt_lines), encoding="utf-8")
        batches.append(batch_id)

    return {"fix_workpacks_created": len(batches), "items_included": len(actionable), "dir": str(fix_dir)}
