"""External XUAT `#set`/`#unset` scope tracking and `r:`/`sr:` regex rule evaluation.

Mirrors upstream `bbepis/XUnity.AutoTranslator`:
- `TranslationFileLoadingContext.cs` (`#set`/`#unset` for `level`, `exe`, `required-resolution`;
  `#enable <tag>`)
- `RegexTranslation.cs` / `RegexTranslationSplitter.cs` (prefix stripping and optional `"..."`
  quote unwrapping)

Shared by `indexer.py` (indexing + seeder collision preflight) and `collision.py` (global
collision gate) so preflight and gate semantics never drift.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from mimi.xuat.lookup_forms import WhitespaceForms


@dataclass
class ScopeTracker:
    """Mutable per-file `#set`/`#unset`/`#enable` directive tracker."""

    levels: set[int] = field(default_factory=set)
    exes: set[str] = field(default_factory=set)
    required_resolution: str | None = None
    enabled_tags: set[str] = field(default_factory=set)

    def apply_directive(self, raw_line: str) -> None:
        """Apply one `#set`, `#unset`, or `#enable` directive line."""
        # Upstream TranslationFileDirective.Create strips inline '//' comments first
        cleaned = raw_line.split("//", 1)[0].strip()
        if not cleaned.startswith("#"):
            return

        parts = [tok for tok in cleaned.split(" ") if tok]
        if len(parts) < 2:
            return

        command = parts[0].lower()
        set_type_raw = parts[1]
        type_pos = cleaned.find(set_type_raw, len(parts[0]))
        argument = cleaned[type_pos + len(set_type_raw) :].strip() if type_pos != -1 else ""
        set_type = set_type_raw.lower()

        if command == "#set":
            if set_type == "level":
                self.levels.update(_parse_int_list(argument))
            elif set_type == "exe":
                self.exes.update(_parse_str_list(argument))
            elif set_type == "required-resolution" and argument:
                self.required_resolution = argument
        elif command == "#unset":
            if set_type == "level":
                parsed = _parse_int_list(argument)
                if parsed:
                    self.levels.difference_update(parsed)
                elif not argument:
                    self.levels.clear()
            elif set_type == "exe":
                parsed_exes = _parse_str_list(argument)
                if parsed_exes:
                    self.exes.difference_update(parsed_exes)
                elif not argument:
                    self.exes.clear()
            elif set_type == "required-resolution":
                self.required_resolution = None
        elif command == "#enable":
            self.enabled_tags.add(set_type)

    def to_scope_dict(self) -> dict[str, Any] | None:
        """Return active scope restrictions, or None when globally unscoped."""
        scope: dict[str, Any] = {}
        if self.levels:
            scope["levels"] = sorted(self.levels)
        if self.exes:
            scope["exes"] = sorted(self.exes)
        if self.required_resolution is not None:
            scope["required_resolution"] = self.required_resolution
        return scope or None

    def to_scope_json(self) -> str | None:
        """Return canonical sorted JSON for active scope restrictions, or None if global."""
        scope = self.to_scope_dict()
        if scope is None:
            return None
        return json.dumps(scope, sort_keys=True, separators=(",", ":"))


def _parse_int_list(argument: str) -> list[int]:
    if not argument:
        return []
    out: list[int] = []
    for tok in re.split(r"[, ]+", argument):
        if not tok:
            continue
        try:
            out.append(int(tok))
        except ValueError:
            continue
    return out


def _parse_str_list(argument: str) -> list[str]:
    if not argument:
        return []
    out: list[str] = []
    for tok in argument.split(","):
        cleaned = tok.strip().lower()
        if cleaned:
            out.append(cleaned)
    return out


def parse_scope_json(scope_json: str | None) -> dict[str, Any] | None:
    """Decode stored `scope_json` column to dict or None."""
    if not scope_json:
        return None
    loaded = json.loads(scope_json)
    return loaded if isinstance(loaded, dict) else None


def _unwrap_xuat_quotes(segment: str) -> tuple[str | None, str | None]:
    """Mirror upstream `RegexTranslation.cs` optional `\"...\"` quote unwrapping."""
    start_idx = segment.find('"')
    if start_idx == -1:
        return segment, None
    end_idx = segment.rfind('"')
    if end_idx == start_idx:
        return None, "Opening '\"' has no matching closing '\"'."
    return segment[start_idx + 1 : end_idx], None


def extract_xuat_regex_body(
    decoded_key: str,
    decoded_value: str,
) -> tuple[str, str | None, str | None, str | None]:
    """Extract `(rule_kind, pattern, replacement, error)` per upstream `RegexTranslation.cs`."""
    if decoded_key.startswith("sr:"):
        rule_kind = "SPLITTER_REGEX"
        key_body = decoded_key[3:]
    elif decoded_key.startswith("r:"):
        rule_kind = "REGEX"
        key_body = decoded_key[2:]
    else:
        return "REGEX", None, None, "Key does not start with 'r:' or 'sr:'."

    pattern, key_err = _unwrap_xuat_quotes(key_body)
    if key_err is not None:
        return rule_kind, None, None, f"Regex key quote error: {key_err}"

    val_body = decoded_value
    if val_body.startswith("sr:"):
        val_body = val_body[3:]
    elif val_body.startswith("r:"):
        val_body = val_body[2:]

    replacement, val_err = _unwrap_xuat_quotes(val_body)
    if val_err is not None:
        return rule_kind, pattern, None, f"Regex value quote error: {val_err}"

    return rule_kind, pattern, replacement, None


@dataclass(frozen=True)
class CompiledExternalRegex:
    """Prepared unmanaged `r:` / `sr:` rule for fail-closed collision & seeder evaluation."""

    rule_id: int
    rel_path: str
    line_no: int
    rule_kind: str  # REGEX | SPLITTER_REGEX
    decoded_key: str
    decoded_value: str
    scope_json: str | None
    pattern: str | None
    replacement: str | None
    compiled: re.Pattern[str] | None
    verifiable: bool
    compile_error: str | None

    def match_forms(self, forms: WhitespaceForms) -> list[str]:
        """Return every 4-form name matched by this regex rule (empty if uncompiled)."""
        if self.compiled is None:
            return []
        matched: list[str] = []
        for form_name in ("exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"):
            if self.compiled.search(getattr(forms, form_name)) is not None:
                matched.append(form_name)
        return matched


def compile_external_regex_rule(
    *,
    rule_id: int,
    rel_path: str,
    line_no: int,
    rule_kind: str,
    decoded_key: str,
    decoded_value: str,
    scope_json: str | None,
) -> CompiledExternalRegex:
    """Extract and compile an external XUAT regex/splitter rule, failing closed on error."""
    parsed_kind, pattern, replacement, extract_err = extract_xuat_regex_body(
        decoded_key, decoded_value
    )
    effective_kind = rule_kind or parsed_kind
    if extract_err is not None or pattern is None:
        return CompiledExternalRegex(
            rule_id=rule_id,
            rel_path=rel_path,
            line_no=line_no,
            rule_kind=effective_kind,
            decoded_key=decoded_key,
            decoded_value=decoded_value,
            scope_json=scope_json,
            pattern=pattern,
            replacement=replacement,
            compiled=None,
            verifiable=False,
            compile_error=extract_err or "Missing regex pattern.",
        )

    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        return CompiledExternalRegex(
            rule_id=rule_id,
            rel_path=rel_path,
            line_no=line_no,
            rule_kind=effective_kind,
            decoded_key=decoded_key,
            decoded_value=decoded_value,
            scope_json=scope_json,
            pattern=pattern,
            replacement=replacement,
            compiled=None,
            verifiable=False,
            compile_error=str(exc),
        )

    return CompiledExternalRegex(
        rule_id=rule_id,
        rel_path=rel_path,
        line_no=line_no,
        rule_kind=effective_kind,
        decoded_key=decoded_key,
        decoded_value=decoded_value,
        scope_json=scope_json,
        pattern=pattern,
        replacement=replacement,
        compiled=compiled,
        verifiable=True,
        compile_error=None,
    )
