"""Pure-Python Kevga XUnity.AutoTranslator 5.2 load simulator & effective-map diff."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .codec import parse_xuat_line, split_xuat_lines
from .indexer import should_skip_text_file
from .lookup_forms import compute_four_forms


@dataclass(slots=True)
class SimulatedState:
    files_loaded: list[str] = field(default_factory=list)  # in exact XUAT load order
    # exact_key -> (en_value, winning_rel_path, line_no)
    exact_map: dict[str, tuple[str, str, int]] = field(default_factory=dict)
    # trimmed_collapsed_sha -> (en_value, winning_rel_path, line_no, decoded_key)
    collapsed_map: dict[str, tuple[str, str, int, str]] = field(default_factory=dict)
    # regex_original -> (kind, replacement, winning_rel_path, line_no)  [first-seen wins!]
    registered_regexes: dict[str, tuple[str, str, str, int]] = field(default_factory=dict)
    # Blocked duplicate regexes: (pattern, kind, blocked_rel_path, blocked_line, winner_rel_path, winner_line)
    blocked_regexes: list[tuple[str, str, str, int, str, int]] = field(default_factory=list)
    # Prior collapsed_map writers overwritten by later-loaded files in XUAT descending load order
    overwritten_collapsed: dict[str, list[tuple[str, str, int, str]]] = field(default_factory=dict)
    skipped_scoped_entries: int = 0
    skipped_zip_files: list[str] = field(default_factory=list)


def _xuat_sort_key(full_path_str: str) -> tuple[bool, str]:
    """Mirror Kevga TextTranslationCache.GetTranslationFiles():
    OrderByDescending(IsZipped).ThenByDescending(FullName, StringComparer.OrdinalIgnoreCase).
    """
    low = full_path_str.upper()
    return (low.endswith(".ZIP"), low)


def simulate_xuat_load(
    tl_text_dir: Path,
    *,
    overlay_files: dict[str, str] | None = None,
    remove_rel_paths: set[str] | None = None,
) -> SimulatedState:
    """Simulate Kevga XUAT 5.2 TextTranslationCache.LoadTranslationFiles() in pure Python.

    ``overlay_files`` maps relative POSIX paths under tl_text_dir (e.g. '0_MasterDB/Z_Shared.txt')
    to projected file contents so before/after diffs can run without mutating disk.
    """
    overlay = overlay_files or {}
    removed = remove_rel_paths or set()

    file_sources: dict[str, tuple[Path, str | None]] = {}
    skipped_zips: set[str] = set()
    if tl_text_dir.is_dir():
        for root, dirs, files in os.walk(tl_text_dir):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.casefold() != "plugins"]
            for fname in files:
                full = Path(root) / fname
                rel = full.relative_to(tl_text_dir).as_posix()
                if rel in removed:
                    continue
                if not any(p.startswith(".") for p in rel.split("/")) and fname.casefold().endswith(".zip"):
                    skipped_zips.add(rel)
                    continue
                if should_skip_text_file(rel):
                    continue
                file_sources[rel] = (full, None)

    for rel, content in overlay.items():
        if rel in removed or should_skip_text_file(rel):
            continue
        file_sources[rel] = (tl_text_dir / rel, content)

    # Sort descending by (IsZipped, FullName.upper()) matching OrdinalIgnoreCase descending
    ordered = sorted(
        file_sources.items(),
        key=lambda kv: _xuat_sort_key(str(kv[1][0].resolve())),
        reverse=True,
    )

    state = SimulatedState(skipped_zip_files=sorted(skipped_zips))
    for rel, (full_path, mem_content) in ordered:
        state.files_loaded.append(rel)
        if mem_content is not None:
            text = mem_content
        else:
            try:
                text = full_path.read_bytes().decode("utf-8-sig", errors="replace")
            except OSError:
                continue

        active_scopes: list[str] = []
        for idx, raw_line in enumerate(split_xuat_lines(text), start=1):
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
            if active_scopes:
                if parsed.kind in ("entry", "regex"):
                    state.skipped_scoped_entries += 1
                continue
            if parsed.kind == "entry":
                if not parsed.decoded_key or not parsed.decoded_value:
                    continue
                # Last-write wins in _translations[key] = value
                state.exact_map[parsed.decoded_key] = (parsed.decoded_value, rel, idx)
                forms = compute_four_forms(parsed.decoded_key)
                sha = forms.trimmed_collapsed_sha
                prev_entry = state.collapsed_map.get(sha)
                if prev_entry is not None:
                    state.overwritten_collapsed.setdefault(sha, []).append(prev_entry)
                state.collapsed_map[sha] = (
                    parsed.decoded_value,
                    rel,
                    idx,
                    parsed.decoded_key,
                )
            elif parsed.kind == "regex":
                # First-seen wins in !_registeredRegexes.Contains(regex.Original)
                reg_key = f"{parsed.regex_kind}:{parsed.decoded_key}"
                if reg_key in state.registered_regexes:
                    _k, _rep, win_rel, win_ln = state.registered_regexes[reg_key]
                    state.blocked_regexes.append(
                        (parsed.decoded_key, parsed.regex_kind, rel, idx, win_rel, win_ln)
                    )
                else:
                    state.registered_regexes[reg_key] = (
                        parsed.regex_kind,
                        parsed.decoded_value,
                        rel,
                        idx,
                    )

    return state


def diff_effective_maps(
    before: SimulatedState,
    after: SimulatedState,
    *,
    managed_prefix: str = "0_MasterDB/",
) -> dict[str, Any]:
    """Compute effective-translation delta between before and after XUAT load states."""
    newly_translated = 0
    removed_keys = 0
    covered_by_regex_keys = 0
    value_changed = 0
    winner_moved_to_managed = 0
    winner_moved_from_managed = 0
    still_shadowed_by_unmanaged = 0
    still_shadowed_conflicting = 0
    changed_samples: list[dict[str, Any]] = []
    removed_key_samples: list[dict[str, Any]] = []
    covered_by_regex_samples: list[dict[str, Any]] = []
    shadowed_samples: list[dict[str, Any]] = []

    compiled_after_regexes: list[tuple[str, str, str, re.Pattern[str]]] = []
    for reg_key, (rkind, _rep, win_rel, _win_ln) in after.registered_regexes.items():
        pat = reg_key.split(":", 1)[1] if ":" in reg_key else reg_key
        try:
            compiled_after_regexes.append((rkind, pat, win_rel, re.compile(pat)))
        except re.error:
            continue

    for sha, (before_val, before_rel, _before_ln, jp_key) in before.collapsed_map.items():
        if sha not in after.collapsed_map:
            matched_rx = None
            for rkind, pat, win_rel, rx in compiled_after_regexes:
                if rx.search(jp_key):
                    matched_rx = (rkind, pat, win_rel)
                    break
            if matched_rx is not None:
                covered_by_regex_keys += 1
                if len(covered_by_regex_samples) < 25:
                    covered_by_regex_samples.append(
                        {
                            "jp": jp_key[:60],
                            "before_en": before_val[:60],
                            "before_file": before_rel,
                            "regex_kind": matched_rx[0],
                            "regex_pattern": matched_rx[1][:60],
                            "regex_file": matched_rx[2],
                        }
                    )
                continue
            removed_keys += 1
            if len(removed_key_samples) < 25:
                removed_key_samples.append(
                    {
                        "jp": jp_key[:60],
                        "before_en": before_val[:60],
                        "before_file": before_rel,
                    }
                )

    for sha, (after_val, after_rel, _after_ln, jp_key) in after.collapsed_map.items():
        prev = before.collapsed_map.get(sha)
        if prev is None:
            newly_translated += 1
        else:
            prev_val, prev_rel, _prev_ln, _ = prev
            if prev_val != after_val:
                value_changed += 1
                if len(changed_samples) < 25:
                    changed_samples.append(
                        {
                            "jp": jp_key[:60],
                            "before_en": prev_val[:60],
                            "before_file": prev_rel,
                            "after_en": after_val[:60],
                            "after_file": after_rel,
                        }
                    )
            if not prev_rel.startswith(managed_prefix) and after_rel.startswith(managed_prefix):
                winner_moved_to_managed += 1
            elif prev_rel.startswith(managed_prefix) and not after_rel.startswith(managed_prefix):
                winner_moved_from_managed += 1

        if not after_rel.startswith(managed_prefix):
            managed_writers = [
                w for w in after.overwritten_collapsed.get(sha, ()) if w[1].startswith(managed_prefix)
            ]
            if managed_writers:
                still_shadowed_by_unmanaged += 1
                last_m_val, last_m_rel, _last_m_ln, _ = managed_writers[-1]
                if last_m_val != after_val:
                    still_shadowed_conflicting += 1
                if len(shadowed_samples) < 25:
                    shadowed_samples.append(
                        {
                            "jp": jp_key[:60],
                            "managed_file": last_m_rel,
                            "managed_en": last_m_val[:60],
                            "winner_file": after_rel,
                            "winner_en": after_val[:60],
                        }
                    )

    # Check if any managed regex was blocked by an earlier-loaded unmanaged identical regex.Original
    managed_regexes_blocked: list[dict[str, Any]] = []
    for pat, kind, blk_rel, blk_ln, win_rel, win_ln in after.blocked_regexes:
        if blk_rel.startswith(managed_prefix) and not win_rel.startswith(managed_prefix):
            managed_regexes_blocked.append(
                {
                    "kind": kind,
                    "pattern": pat[:80],
                    "blocked_file": f"{blk_rel}:{blk_ln}",
                    "blocked_by": f"{win_rel}:{win_ln}",
                }
            )

    zip_files_unsimulated = sorted(after.skipped_zip_files)
    return {
        "files_before": len(before.files_loaded),
        "files_after": len(after.files_loaded),
        "effective_keys_before": len(before.collapsed_map),
        "effective_keys_after": len(after.collapsed_map),
        "newly_translated_keys": newly_translated,
        "removed_keys": removed_keys,
        "covered_by_regex_keys": covered_by_regex_keys,
        "effective_value_changes": value_changed,
        "winner_moved_to_managed": winner_moved_to_managed,
        "winner_moved_from_managed": winner_moved_from_managed,
        "still_shadowed_by_unmanaged": still_shadowed_by_unmanaged,
        "still_shadowed_conflicting": still_shadowed_conflicting,
        "managed_regexes_blocked_count": len(managed_regexes_blocked),
        "managed_regexes_blocked": managed_regexes_blocked[:25],
        "value_change_samples": changed_samples,
        "removed_key_samples": removed_key_samples,
        "covered_by_regex_samples": covered_by_regex_samples,
        "shadowed_samples": shadowed_samples,
        "unsupported_coverage": {
            "scoped_entries_skipped": after.skipped_scoped_entries,
            "zip_files_unsimulated": zip_files_unsimulated,
            "coverage_complete": after.skipped_scoped_entries == 0 and not zip_files_unsimulated,
        },
    }
