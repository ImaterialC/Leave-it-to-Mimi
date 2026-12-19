"""Comprehensive read-only auditor for ImaterialC/PriconneRe-TL XUAT text files."""

from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.config import ValidationConfig
from mimi.db.store import WorkspaceStore, utc_now_iso
from mimi.extract.glossary_sync import GlossaryBundle, GlossaryEntry
from mimi.extract.glossary_v3 import GlossarySnapshot, GlossaryV3Error
from mimi.extract.glossary_v3_matcher import (
    GlossaryContext,
    GlossaryV3Matcher,
    OccurrenceMatchResult,
    resolve_v3_entry_context,
)
from mimi.extract.text_utils import (
    compile_term_pattern,
    contains_japanese,
    extract_placeholders,
    extract_rich_tags,
)
from mimi.workpack.validator import evaluate_v3_avoid_rules
from mimi.xuat.codec import parse_mimi_header, parse_xuat_line, split_xuat_lines
from mimi.xuat.indexer import should_skip_text_file
from mimi.xuat.lookup_forms import compute_four_forms
from mimi.xuat.ownership import MANAGED_ROOT
from mimi.xuat.rhs_scanner import scan_raw_xuat_line_rhs, scan_translation_rhs, validate_rich_tag_nesting
from mimi.xuat.simulator import simulate_xuat_load

_CAPTURE_REF_RE = re.compile(r"\$(\d+)")
_SEVERITY_RANK = {"INFO": 1, "WARNING": 2, "ERROR": 3}


@dataclass(slots=True)
class AuditFinding:
    severity: str  # ERROR | WARNING | INFO
    category: str
    rel_path: str
    line_no: int
    message: str
    key_preview: str = ""
    value_preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "rel_path": self.rel_path,
            "line_no": self.line_no,
            "message": self.message,
            "key_preview": self.key_preview,
            "value_preview": self.value_preview,
        }


@dataclass(slots=True)
class AuditReport:
    generated_at: str
    tl_text_dir: str
    files_scanned: int
    entries_scanned: int
    regexes_scanned: int
    counts_by_severity: dict[str, int] = field(default_factory=dict)
    counts_by_category: dict[str, int] = field(default_factory=dict)
    ownership_breakdown: dict[str, int] = field(default_factory=dict)
    db_coverage: list[dict[str, Any]] = field(default_factory=list)
    findings: list[AuditFinding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "tl_text_dir": self.tl_text_dir,
            "files_scanned": self.files_scanned,
            "entries_scanned": self.entries_scanned,
            "regexes_scanned": self.regexes_scanned,
            "counts_by_severity": self.counts_by_severity,
            "counts_by_category": self.counts_by_category,
            "ownership_breakdown": self.ownership_breakdown,
            "db_coverage": self.db_coverage,
            "findings": [f.to_dict() for f in self.findings],
        }


def _preview(text: str, max_len: int = 80) -> str:
    s = text.replace("\n", "\\n")
    return s if len(s) <= max_len else s[: max_len - 3] + "..."


def audit_priconnere_tl(
    *,
    tl_text_dir: Path,
    glossary: GlossaryBundle | GlossarySnapshot,
    val_config: ValidationConfig,
    store: WorkspaceStore | None = None,
    ro_conn: sqlite3.Connection | None = None,
) -> AuditReport:
    """Scan PriconneRe-TL Text/ read-only for syntax, collision, quality, glossary, and DB coverage issues."""
    if isinstance(glossary, GlossarySnapshot):
        is_v3 = True
    elif isinstance(glossary, GlossaryBundle):
        is_v3 = False
    else:
        raise TypeError(
            f"glossary must be GlossaryBundle or GlossarySnapshot, got {type(glossary).__name__}"
        )
    if not tl_text_dir.is_dir():
        raise FileNotFoundError(f"PriconneRe-TL Text directory not found: {tl_text_dir}")

    db_conn: sqlite3.Connection | None = store.conn if store is not None else ro_conn

    findings: list[AuditFinding] = []
    files_scanned = 0
    entries_scanned = 0
    regexes_scanned = 0
    ownership_counts: Counter[str] = Counter()

    # Track exact and 4-form keys across unscoped files for duplicate/collision checks
    exact_seen: dict[str, list[tuple[str, int, str, str]]] = defaultdict(list)
    collapsed_seen: dict[str, list[tuple[str, int, str, str]]] = defaultdict(list)
    compiled_regexes: list[tuple[str, int, str, re.Pattern[str]]] = []
    all_corpus_collapsed_shas: set[str] = set()

    # Pre-compile v2 glossary patterns OR prepare v3 matcher + DB context map + per-call memo
    glossary_checks: list[tuple[GlossaryEntry, str, re.Pattern[str]]] = []
    v3_matcher: GlossaryV3Matcher | None = None
    v3_match_memo: dict[tuple[str, GlossaryContext], OccurrenceMatchResult] = {}
    db_contexts_by_ksha: dict[str, tuple[GlossaryContext, ...]] = {}

    if is_v3:
        assert isinstance(glossary, GlossarySnapshot)
        v3_matcher = GlossaryV3Matcher(glossary)
        if db_conn is not None:
            ctx_sets: dict[str, list[GlossaryContext]] = defaultdict(list)
            ctx_seen: dict[str, set[GlossaryContext]] = defaultdict(set)
            has_entries = db_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'entries'"
            ).fetchone()
            if has_entries is not None:
                for erow in db_conn.execute(
                    """
                    SELECT source_table, field_path, category, decoded_jp, key_collapsed_sha
                    FROM entries
                    WHERE presence_status = 'ACTIVE'
                    """
                ).fetchall():
                    ksha = str(erow["key_collapsed_sha"] or "") or compute_four_forms(
                        str(erow["decoded_jp"])
                    ).trimmed_collapsed_sha
                    ctx = resolve_v3_entry_context(
                        str(erow["source_table"] or ""),
                        str(erow["field_path"] or ""),
                        str(erow["category"] or ""),
                    )
                    if ctx not in ctx_seen[ksha]:
                        ctx_seen[ksha].add(ctx)
                        ctx_sets[ksha].append(ctx)
            db_contexts_by_ksha = {k: tuple(v) for k, v in ctx_sets.items()}
    else:
        assert isinstance(glossary, GlossaryBundle)
        seen_entries: set[tuple[str, str]] = set()
        for g in (*glossary.characters.values(), *glossary.terms.values()):
            key_id = (g.kind, g.jp)
            if key_id in seen_entries:
                continue
            seen_entries.add(key_id)
            if not g.avoid or g.enforce == "advisory":
                continue
            for bad in g.avoid:
                if bad:
                    glossary_checks.append((g, bad, compile_term_pattern(bad)))

    for root, dirs, files in os.walk(tl_text_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            full = Path(root) / fname
            rel = full.relative_to(tl_text_dir).as_posix()
            if should_skip_text_file(rel):
                continue
            files_scanned += 1
            raw_bytes = full.read_bytes()
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                findings.append(
                    AuditFinding("ERROR", "ENCODING_ERROR", rel, 1, f"Invalid UTF-8 encoding: {exc}")
                )
                text = raw_bytes.decode("utf-8-sig", errors="replace")

            if "\u2028" in text or "\u2029" in text:
                findings.append(
                    AuditFinding("WARNING", "UNICODE_LINE_SEP", rel, 1, "Contains U+2028/U+2029 separator")
                )

            lines = split_xuat_lines(text)
            is_managed = rel.startswith(f"{MANAGED_ROOT}/") or bool(lines and parse_mimi_header(lines[0]) is not None)
            if is_managed:
                ownership_counts["MANAGED"] += 1
            else:
                ownership_counts["UNMANAGED"] += 1

            active_scopes: list[str] = []
            for idx, raw_line in enumerate(lines, start=1):
                raw_scan = scan_raw_xuat_line_rhs(raw_line)
                line_rhs_emitted: set[str] = set()
                if raw_scan.is_mapping:
                    if raw_scan.has_xu003:
                        findings.append(
                            AuditFinding(
                                "ERROR",
                                "XU003_TOKEN_LEAK",
                                rel,
                                idx,
                                f"Forbidden placeholder/token leak detected in raw RHS: {', '.join(raw_scan.xu003_matches)}",
                                _preview(raw_line),
                                _preview(raw_scan.raw_rhs),
                            )
                        )
                        line_rhs_emitted.add("XU003_TOKEN_LEAK")
                    if raw_scan.has_tl_note:
                        findings.append(
                            AuditFinding(
                                "ERROR",
                                "TL_NOTE_LEAK",
                                rel,
                                idx,
                                "Translator note ('TL Note:') present in raw RHS",
                                _preview(raw_line),
                                _preview(raw_scan.raw_rhs),
                            )
                        )
                        line_rhs_emitted.add("TL_NOTE_LEAK")

                parsed = parse_xuat_line(raw_line, idx)
                if parsed.kind == "directive":
                    if parsed.directive_name == "set":
                        active_scopes.append(parsed.directive_arg)
                    elif parsed.directive_name == "unset":
                        if parsed.directive_arg in active_scopes:
                            active_scopes.remove(parsed.directive_arg)
                        elif not parsed.directive_arg:
                            active_scopes.clear()
                    continue
                if parsed.kind == "malformed":
                    findings.append(
                        AuditFinding(
                            "ERROR", "SYNTAX_MALFORMED", rel, idx, parsed.error, _preview(raw_line)
                        )
                    )
                    continue

                if parsed.kind == "regex":
                    regexes_scanned += 1
                    try:
                        pat = re.compile(parsed.decoded_key)
                        if not active_scopes:
                            compiled_regexes.append((rel, idx, parsed.decoded_key, pat))
                        max_grp = pat.groups
                        for m in _CAPTURE_REF_RE.finditer(parsed.decoded_value):
                            gnum = int(m.group(1))
                            if gnum > max_grp:
                                findings.append(
                                    AuditFinding(
                                        "ERROR",
                                        "REGEX_CAPTURE_OUT_OF_BOUNDS",
                                        rel,
                                        idx,
                                        f"Replacement references ${gnum}, pattern has {max_grp} group(s)",
                                        _preview(parsed.decoded_key),
                                        _preview(parsed.decoded_value),
                                    )
                                )
                    except re.error as exc:
                        findings.append(
                            AuditFinding(
                                "WARNING",
                                "REGEX_NON_PYTHON_OR_INVALID",
                                rel,
                                idx,
                                f"Regex failed Python compile (may be .NET-only or broken): {exc}",
                                _preview(parsed.decoded_key),
                            )
                        )
                    continue

                if parsed.kind != "entry":
                    continue

                entries_scanned += 1
                key = parsed.decoded_key
                val = parsed.decoded_value

                # Check unescaped '=' on RHS (e.g. <color=#FF5500> instead of <color%3D#FF5500>)
                if "=" in parsed.raw_value:
                    findings.append(
                        AuditFinding(
                            "ERROR",
                            "UNESCAPED_EQUALS_RHS",
                            rel,
                            idx,
                            "Unescaped '=' in right-hand value (use '%3D')",
                            _preview(key),
                            _preview(val),
                        )
                    )

                if not val.strip():
                    findings.append(
                        AuditFinding(
                            "WARNING", "EMPTY_VALUE", rel, idx, "Empty translation value", _preview(key)
                        )
                    )
                    continue

                # Source-aware P2 Unity + NGUI rich-text tag nesting
                nest_res = validate_rich_tag_nesting(val, source_text=key)
                if not nest_res.ok:
                    findings.append(
                        AuditFinding(
                            "ERROR",
                            "UNBALANCED_TAGS",
                            rel,
                            idx,
                            nest_res.reason,
                            _preview(key),
                            _preview(val),
                        )
                    )

                # Placeholder & tag parity against key
                k_ph = Counter(extract_placeholders(key))
                v_ph = Counter(extract_placeholders(val))
                if k_ph != v_ph:
                    findings.append(
                        AuditFinding(
                            "ERROR",
                            "PLACEHOLDER_MISMATCH",
                            rel,
                            idx,
                            f"Placeholder mismatch: key={dict(k_ph)} vs value={dict(v_ph)}",
                            _preview(key),
                            _preview(val),
                        )
                    )
                k_tags = Counter(extract_rich_tags(key))
                v_tags = Counter(extract_rich_tags(val))
                if k_tags and k_tags != v_tags:
                    findings.append(
                        AuditFinding(
                            "WARNING",
                            "TAG_PARITY_MISMATCH",
                            rel,
                            idx,
                            f"Rich-text tag parity mismatch: key={dict(k_tags)} vs value={dict(v_tags)}",
                            _preview(key),
                            _preview(val),
                        )
                    )

                # Half-translated JP leak on RHS (when key is JP and value contains JP kana/kanji)
                if contains_japanese(val) and val != key:
                    findings.append(
                        AuditFinding(
                            "ERROR",
                            "JP_LEAK_IN_VALUE",
                            rel,
                            idx,
                            "Japanese characters remain inside English translation value",
                            _preview(key),
                            _preview(val),
                        )
                    )

                dec_rhs = scan_translation_rhs(val)
                if dec_rhs.has_xu003 and "XU003_TOKEN_LEAK" not in line_rhs_emitted:
                    findings.append(
                        AuditFinding(
                            "ERROR",
                            "XU003_TOKEN_LEAK",
                            rel,
                            idx,
                            f"Forbidden placeholder/token leak detected: {', '.join(dec_rhs.xu003_matches)}",
                            _preview(key),
                            _preview(val),
                        )
                    )
                    line_rhs_emitted.add("XU003_TOKEN_LEAK")
                if dec_rhs.has_tl_note and "TL_NOTE_LEAK" not in line_rhs_emitted:
                    findings.append(
                        AuditFinding(
                            "ERROR",
                            "TL_NOTE_LEAK",
                            rel,
                            idx,
                            "Translator note ('TL Note:') present in translation value",
                            _preview(key),
                            _preview(val),
                        )
                    )
                    line_rhs_emitted.add("TL_NOTE_LEAK")

                forms = compute_four_forms(key)
                if is_v3:
                    assert v3_matcher is not None
                    contexts = db_contexts_by_ksha.get(forms.trimmed_collapsed_sha, ("all",))
                    # Deduplicate per-line avoid findings across multiple DB contexts (keep highest severity).
                    dedup_hits: dict[tuple[int, str], tuple[str, str]] = {}
                    for occ_ctx in contexts:
                        memo_key = (key, occ_ctx)
                        match_res = v3_match_memo.get(memo_key)
                        if match_res is None:
                            try:
                                match_res = v3_matcher.match_occurrence(
                                    key,
                                    context=occ_ctx,
                                    authorized_entity_ids=None,
                                    is_regex_line=False,
                                )
                            except GlossaryV3Error as exc:
                                findings.append(
                                    AuditFinding(
                                        "ERROR",
                                        "GLOSSARY_V3_SOURCE_REJECTED",
                                        rel,
                                        idx,
                                        str(exc),
                                        _preview(key),
                                        _preview(val),
                                    )
                                )
                                break
                            v3_match_memo[memo_key] = match_res
                        avoid_eval = evaluate_v3_avoid_rules(val, match_res)
                        for sev_label, flist in (
                            ("ERROR", avoid_eval.error_findings),
                            ("WARNING", avoid_eval.warning_findings),
                            ("INFO", avoid_eval.advisory_findings),
                        ):
                            for af in flist:
                                d = af.details or {}
                                hkey = (int(d.get("glossary_entry_id", -1)), str(d.get("avoid_literal", "")))
                                prev = dedup_hits.get(hkey)
                                if prev is None or _SEVERITY_RANK[sev_label] > _SEVERITY_RANK[prev[0]]:
                                    dedup_hits[hkey] = (sev_label, af.message)
                    for (_gid, _lit), (sev_label, msg) in sorted(dedup_hits.items()):
                        findings.append(
                            AuditFinding(
                                sev_label,
                                "GLOSSARY_VIOLATION",
                                rel,
                                idx,
                                msg,
                                _preview(key),
                                _preview(val),
                            )
                        )
                else:
                    # Glossary forbidden spelling checks (scoped to JP referent with jp_exclude)
                    for g_entry, g_bad, g_pat in glossary_checks:
                        if g_entry.matches_jp(key) and g_pat.search(val):
                            findings.append(
                                AuditFinding(
                                    "WARNING",
                                    "GLOSSARY_VIOLATION",
                                    rel,
                                    idx,
                                    f"Found '{g_bad}' instead of '{g_entry.preferred_en}' for '{g_entry.jp}'",
                                    _preview(key),
                                    _preview(val),
                                )
                            )

                all_corpus_collapsed_shas.add(forms.trimmed_collapsed_sha)
                if not active_scopes:
                    exact_seen[forms.exact_sha].append((rel, idx, key, val))
                    collapsed_seen[forms.trimmed_collapsed_sha].append((rel, idx, key, val))

    # Duplicate & 4-form collision analysis
    reported_exact_pairs: set[str] = set()
    for sha, occs in exact_seen.items():
        if len(occs) < 2:
            continue
        reported_exact_pairs.add(sha)
        distinct_vals = {o[3] for o in occs}
        refs = ", ".join(f"{o[0]}:{o[1]}" for o in occs[:4])
        if len(distinct_vals) > 1:
            findings.append(
                AuditFinding(
                    "ERROR",
                    "DUPLICATE_KEY_CONFLICT",
                    occs[0][0],
                    occs[0][1],
                    f"Conflicting translations ({len(distinct_vals)} variants) across {len(occs)} locations: {refs}",
                    _preview(occs[0][2]),
                    _preview(occs[0][3]),
                )
            )
        else:
            findings.append(
                AuditFinding(
                    "INFO",
                    "DUPLICATE_KEY_IDENTICAL",
                    occs[0][0],
                    occs[0][1],
                    f"Identical duplicate key in {len(occs)} locations: {refs}",
                    _preview(occs[0][2]),
                )
            )

    for _sha, occs in collapsed_seen.items():
        if len(occs) < 2:
            continue
        distinct_keys = {o[2] for o in occs}
        if len(distinct_keys) < 2:
            continue
        distinct_vals = {o[3] for o in occs}
        refs = ", ".join(f"{o[0]}:{o[1]}" for o in occs[:4])
        sev = "ERROR" if len(distinct_vals) > 1 else "WARNING"
        findings.append(
            AuditFinding(
                sev,
                "WHITESPACE_4FORM_COLLISION",
                occs[0][0],
                occs[0][1],
                f"Keys collide under IgnoreWhitespaceInDialogue=True across {refs}",
                _preview(occs[0][2]),
                _preview(occs[0][3]),
            )
        )

    # DB Coverage cross-reference (when workspace DB has extracted entries)
    db_coverage: list[dict[str, Any]] = []
    if db_conn is not None:
        cat_totals: Counter[str] = Counter()
        cat_covered: Counter[str] = Counter()
        cat_mimi_translated: Counter[str] = Counter()
        has_entries = db_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'entries'"
        ).fetchone()
        rows = (
            db_conn.execute(
                """
                SELECT e.category, e.decoded_jp, COALESCE(t.status, 'UNTRANSLATED') AS tl_status
                FROM entries e
                LEFT JOIN translations t ON t.entry_id = e.entry_id
                WHERE e.presence_status = 'ACTIVE'
                """
            ).fetchall()
            if has_entries is not None
            else []
        )
        for r in rows:
            cat = str(r["category"])
            cat_totals[cat] += 1
            forms = compute_four_forms(str(r["decoded_jp"]))
            if forms.trimmed_collapsed_sha in all_corpus_collapsed_shas:
                cat_covered[cat] += 1
            if str(r["tl_status"]) in ("SEEDED", "DRAFT", "REVIEWED", "APPROVED"):
                cat_mimi_translated[cat] += 1
        for cat in sorted(cat_totals.keys()):
            tot = cat_totals[cat]
            cov = cat_covered[cat]
            db_coverage.append(
                {
                    "category": cat,
                    "db_entries": tot,
                    "covered_in_priconnere_tl": cov,
                    "coverage_pct": round((cov / tot) * 100.0, 2) if tot else 0.0,
                    "mimi_db_translated": cat_mimi_translated[cat],
                }
            )

    # Simulator-backed XUAT 5.2 load precedence checks for 0_MasterDB/
    if ownership_counts.get("MANAGED", 0) > 0:
        sim = simulate_xuat_load(tl_text_dir)
        for pat, kind, blk_rel, blk_ln, win_rel, win_ln in sim.blocked_regexes:
            if blk_rel.startswith(f"{MANAGED_ROOT}/") and not win_rel.startswith(f"{MANAGED_ROOT}/"):
                findings.append(
                    AuditFinding(
                        "WARNING",
                        "REGEX_EXACT_DUPLICATE_BLOCKED",
                        blk_rel,
                        blk_ln,
                        f"Managed {kind}: regex blocked by earlier-loaded unmanaged {win_rel}:{win_ln}",
                        _preview(pat),
                    )
                )

    sev_counts = Counter(f.severity for f in findings)
    cat_counts = Counter(f.category for f in findings)

    return AuditReport(
        generated_at=utc_now_iso(),
        tl_text_dir=str(tl_text_dir),
        files_scanned=files_scanned,
        entries_scanned=entries_scanned,
        regexes_scanned=regexes_scanned,
        counts_by_severity=dict(sev_counts),
        counts_by_category=dict(cat_counts),
        ownership_breakdown=dict(ownership_counts),
        db_coverage=db_coverage,
        findings=findings,
    )
