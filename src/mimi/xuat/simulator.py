"""Pure-Python Kevga XUnity.AutoTranslator 5.2 load simulator & effective-map diff."""

from __future__ import annotations

import os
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
    if tl_text_dir.is_dir():
        for root, dirs, files in os.walk(tl_text_dir):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.casefold() != "plugins"]
            for fname in files:
                full = Path(root) / fname
                rel = full.relative_to(tl_text_dir).as_posix()
                if rel in removed or should_skip_text_file(rel):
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

    state = SimulatedState()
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
                continue
            if parsed.kind == "entry":
                if not parsed.decoded_key or not parsed.decoded_value:
                    continue
                # Last-write wins in _translations[key] = value
                state.exact_map[parsed.decoded_key] = (parsed.decoded_value, rel, idx)
                forms = compute_four_forms(parsed.decoded_key)
                state.collapsed_map[forms.trimmed_collapsed_sha] = (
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
    value_changed = 0
    winner_moved_to_managed = 0
    still_shadowed_by_unmanaged = 0
    changed_samples: list[dict[str, Any]] = []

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

    return {
        "files_before": len(before.files_loaded),
        "files_after": len(after.files_loaded),
        "effective_keys_before": len(before.collapsed_map),
        "effective_keys_after": len(after.collapsed_map),
        "newly_translated_keys": newly_translated,
        "effective_value_changes": value_changed,
        "winner_moved_to_managed": winner_moved_to_managed,
        "still_shadowed_by_unmanaged": still_shadowed_by_unmanaged,
        "managed_regexes_blocked_count": len(managed_regexes_blocked),
        "managed_regexes_blocked": managed_regexes_blocked[:25],
        "value_change_samples": changed_samples,
    }
