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
import multiprocessing
import re
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from typing import Any

from mimi.xuat.lookup_forms import WhitespaceForms

REGEX_EVALUATION_TIMEOUT_SECONDS = 2.0
REGEX_EVALUATION_TOTAL_TIMEOUT_SECONDS = 20.0


def _unicode_category_ranges(wanted: set[str]) -> str:
    """Build compact regex ranges for a set of Unicode general categories."""
    ranges: list[str] = []
    first: int | None = None
    previous: int | None = None
    for codepoint in range(0x110000):
        if unicodedata.category(chr(codepoint)) in wanted:
            if first is None:
                first = previous = codepoint
            elif codepoint == previous + 1:
                previous = codepoint
            else:
                ranges.append(_codepoint_range(first, previous))
                first = previous = codepoint
    if first is not None and previous is not None:
        ranges.append(_codepoint_range(first, previous))
    return "".join(ranges)


def _dotnet_word_class(*, negate: bool = False) -> str:
    """Build .NET's Unicode word set (letters, Mn, Nd, and Pc) as a Python class."""
    body = _unicode_category_ranges({"Ll", "Lu", "Lt", "Lm", "Lo", "Mn", "Nd", "Pc"})
    return f"[^{body}]" if negate else f"[{body}]"


def _codepoint_range(first: int, last: int) -> str:
    if first == last:
        return f"\\u{first:04x}" if first <= 0xFFFF else f"\\U{first:08x}"
    start = f"\\u{first:04x}" if first <= 0xFFFF else f"\\U{first:08x}"
    end = f"\\u{last:04x}" if last <= 0xFFFF else f"\\U{last:08x}"
    return f"{start}-{end}"


def _translate_character_class(pattern: str, start: int) -> tuple[str | None, int]:
    """Translate one class, including .NET word classes and leading literal `]`."""
    i = start + 1
    negated = i < len(pattern) and pattern[i] == "^"
    if negated:
        i += 1
    content_start = i
    if i < len(pattern) and pattern[i] == "]":
        i += 1  # In .NET, a first `]` is a literal class member.
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "]":
            raw = pattern[content_start:i]
            tokens: list[str] = []
            has_nonword = False
            j = 0
            while j < len(raw):
                if raw.startswith(r"\W", j):
                    has_nonword = True
                    j += 2
                elif raw.startswith(r"\w", j):
                    tokens.append(_DOTNET_WORD[1:-1])
                    j += 2
                else:
                    if raw[j] == "\\" and j + 1 < len(raw):
                        tokens.extend(("\\", raw[j + 1]))
                        j += 2
                    else:
                        tokens.append(raw[j])
                        j += 1
            body = "".join(tokens)
            if not has_nonword:
                return f"[{'^' if negated else ''}{body}]", i + 1
            if negated:
                if not body:
                    return _DOTNET_WORD, i + 1
                if r"\W" in body:
                    return None, i + 1
                return f"(?:(?![{body}]){_DOTNET_WORD})", i + 1
            if not body:
                return _DOTNET_NONWORD, i + 1
            if r"\W" in body:
                return r"[\s\S]", i + 1
            return f"(?:{_DOTNET_NONWORD}|[{body}])", i + 1
        i += 1
    return None, len(pattern)


_DOTNET_WORD = _dotnet_word_class()
_DOTNET_NONWORD = _dotnet_word_class(negate=True)
_DOTNET_MISSING_FROM_PYTHON_WORD = "[" + _unicode_category_ranges({"Mn", "Pc"}) + "]"
_PYTHON_EXTRA_WORD = "[" + _unicode_category_ranges({"Nl", "No"}) + "]"
_DOTNET_WORD_ATOM = f"(?:(?!{_PYTHON_EXTRA_WORD})\\w|{_DOTNET_MISSING_FROM_PYTHON_WORD})"
_DOTNET_NONWORD_ATOM = f"(?!(?:{_DOTNET_WORD_ATOM}))[\\s\\S]"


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
        if self.enabled_tags:
            scope["enabled_tags"] = sorted(self.enabled_tags)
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
    has_encoding_hazard: bool = False

    def match_forms(self, forms: WhitespaceForms) -> list[str]:
        """Return every 4-form name matched by this regex rule (empty if uncompiled)."""
        if self.compiled is None:
            return []
        matched: list[str] = []
        for form_name in ("exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"):
            if self.compiled.search(getattr(forms, form_name)) is not None:
                matched.append(form_name)
        return matched


class ExternalRegexEvaluationError(RuntimeError):
    """External regex matching could not be completed within its safety bound."""


@dataclass(frozen=True)
class RegexEvaluationResult:
    """Completed matches plus rule-local failures from a bounded evaluation run."""

    matches: dict[int, dict[int, list[str]]]
    unverifiable: dict[int, str]
    evaluated_count: int
    timed_out_count: int


def _longest_common_substring(left: str, right: str) -> str | None:
    """Return one common literal run; used only for conservative pruning."""
    if not left or not right:
        return None
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    for size in range(len(shorter), 1, -1):
        for offset in range(len(shorter) - size + 1):
            candidate = shorter[offset : offset + size]
            if candidate in longer:
                return candidate
    return None


def _required_literal(pattern: str) -> str | None:
    """Find a conservative literal guaranteed in every match, or return None.

    The parser is part of the Python stdlib. Unknown tokens and case-insensitive rules
    intentionally disable pruning; this function must never remove a possible match.
    """
    parser = getattr(re, "_parser", None)
    constants = getattr(re, "_constants", None)
    if parser is None or constants is None:
        return None

    def has_case_insensitive_subpattern(tokens: Any) -> bool:
        for operation, argument in tokens:
            if operation is constants.SUBPATTERN:
                _group, add_flags, _del_flags, child = argument
                if add_flags & re.IGNORECASE or has_case_insensitive_subpattern(child):
                    return True
            elif operation is constants.BRANCH:
                if any(has_case_insensitive_subpattern(branch) for branch in argument[1]):
                    return True
            elif operation in (
                constants.MAX_REPEAT,
                constants.MIN_REPEAT,
                getattr(constants, "POSSESSIVE_REPEAT", object()),
            ):
                if has_case_insensitive_subpattern(argument[2]):
                    return True
            elif operation is constants.ASSERT:
                if has_case_insensitive_subpattern(argument[1]):
                    return True
            elif operation is constants.GROUPREF_EXISTS:
                _group, yes_branch, no_branch = argument
                if has_case_insensitive_subpattern(yes_branch) or (
                    no_branch is not None and has_case_insensitive_subpattern(no_branch)
                ):
                    return True
        return False

    def requirements(tokens: Any) -> set[str]:
        found: set[str] = set()
        run: list[str] = []

        def flush() -> None:
            if run:
                found.add("".join(run))
                run.clear()

        for operation, argument in tokens:
            if operation is constants.LITERAL:
                run.append(chr(argument))
                continue
            flush()
            if operation is constants.SUBPATTERN:
                found.update(requirements(argument[-1]))
            elif operation is constants.BRANCH:
                branches = [requirements(branch) for branch in argument[1]]
                if branches and all(branches):
                    common = set(branches[0])
                    for branch in branches[1:]:
                        shared = {
                            literal
                            for left in common
                            for right in branch
                            if (literal := _longest_common_substring(left, right)) is not None
                        }
                        common = shared
                    found.update(common)
            elif operation in (
                constants.MAX_REPEAT,
                constants.MIN_REPEAT,
                getattr(constants, "POSSESSIVE_REPEAT", object()),
            ):
                minimum, _maximum, child = argument
                if minimum:
                    found.update(requirements(child))
            elif operation is constants.IN:
                choices = [value for kind, value in argument if kind is constants.LITERAL]
                if len(argument) == 1 and len(choices) == 1:
                    found.add(chr(choices[0]))
            elif operation is constants.ASSERT:
                found.update(requirements(argument[1]))
        flush()
        return found

    try:
        parsed = parser.parse(pattern)
        if parsed.state.flags & re.IGNORECASE or has_case_insensitive_subpattern(parsed):
            return None
        return max(requirements(parsed), key=len, default=None)
    except (AttributeError, IndexError, TypeError, ValueError, re.error):
        return None


def translate_dotnet_regex(pattern: str) -> tuple[str | None, str | None]:
    """Translate safe .NET named groups/backreferences; reject unsupported constructs."""
    result: list[str] = []
    in_class = False
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if char == "[" and not in_class:
            translated_class, next_index = _translate_character_class(pattern, i)
            if translated_class is None:
                return None, "Unterminated or unsupported character class."
            result.append(translated_class)
            i = next_index
            continue
        if char == "\\":
            if i + 1 >= len(pattern):
                result.append(char)
                i += 1
                continue
            nxt = pattern[i + 1]
            if nxt == "w":
                result.append(_DOTNET_WORD[1:-1] if in_class else _DOTNET_WORD_ATOM)
                i += 2
                continue
            if nxt == "W":
                result.append(_DOTNET_NONWORD_ATOM if not in_class else _DOTNET_NONWORD[1:-1])
                i += 2
                continue
            if not in_class and nxt in ("b", "B"):
                boundary = (
                    f"(?:(?<={_DOTNET_WORD})(?!{_DOTNET_WORD})|"
                    f"(?<!{_DOTNET_WORD})(?={_DOTNET_WORD}))"
                )
                nonboundary = (
                    f"(?:(?<={_DOTNET_WORD})(?={_DOTNET_WORD})|"
                    f"(?<!{_DOTNET_WORD})(?!{_DOTNET_WORD}))"
                )
                result.append(boundary if nxt == "b" else nonboundary)
                i += 2
                continue
            if not in_class and nxt == "p" and i + 2 < len(pattern) and pattern[i + 2] == "{":
                return None, ".NET Unicode category escapes \\p{...} are not verifiable in Python."
            if not in_class and nxt == "k" and i + 2 < len(pattern):
                quote = pattern[i + 2]
                close = ">" if quote == "<" else ("'" if quote == "'" else None)
                if close is not None:
                    end = pattern.find(close, i + 3)
                    if end < 0:
                        return None, "Unterminated .NET named backreference."
                    name = pattern[i + 3 : end]
                    if not re.fullmatch(r"[A-Za-z_]\w*", name, re.ASCII):
                        return None, "Unsupported .NET named backreference name."
                    result.append(f"(?P={name})")
                    i = end + 1
                    continue
            result.extend((char, nxt))
            i += 2
            continue
        if not in_class and pattern.startswith("(?<", i):
            if pattern.startswith("(?<=", i) or pattern.startswith("(?<!", i):
                result.append("(?<")
                i += 3
                continue
            end = pattern.find(">", i + 3)
            if end < 0:
                return None, "Unterminated .NET named capture group."
            name = pattern[i + 3 : end]
            if "-" in name or "+" in name:
                return None, "Balancing .NET capture groups are not verifiable in Python."
            if not re.fullmatch(r"[A-Za-z_]\w*", name, re.ASCII):
                return None, "Unsupported .NET named capture group syntax."
            result.append(f"(?P<{name}>")
            i = end + 1
            continue
        if not in_class and pattern.startswith("(?'", i):
            end = pattern.find("'", i + 3)
            if end < 0:
                return None, "Unterminated .NET named capture group."
            name = pattern[i + 3 : end]
            if "-" in name or "+" in name:
                return None, "Balancing .NET capture groups are not verifiable in Python."
            if not re.fullmatch(r"[A-Za-z_]\w*", name, re.ASCII):
                return None, "Unsupported .NET named capture group syntax."
            result.append(f"(?P<{name}>")
            i = end + 1
            continue
        result.append(char)
        i += 1
    return "".join(result), None


def _has_nested_repeats(pattern: str) -> bool:
    """Conservatively reject nested quantified groups before they reach the worker."""
    parser = getattr(re, "_parser", None)
    constants = getattr(re, "_constants", None)
    if parser is None or constants is None:
        # Without the parser, be conservative about syntactically obvious nested repeats.
        return bool(re.search(r"\([^)]*[+*][^)]*\)[+*]", pattern))
    try:
        parsed = parser.parse(pattern)
    except re.error:
        return True

    def has_unbounded_repeat(tokens: Any, nested_unbounded: bool = False) -> bool:
        for operation, argument in tokens:
            if operation in (
                constants.MAX_REPEAT,
                constants.MIN_REPEAT,
                getattr(constants, "POSSESSIVE_REPEAT", object()),
            ):
                minimum, maximum, child = argument
                unbounded = maximum == constants.MAXREPEAT
                if unbounded and nested_unbounded:
                    return True
                if has_unbounded_repeat(child, nested_unbounded or unbounded):
                    return True
            elif operation is constants.SUBPATTERN:
                if has_unbounded_repeat(argument[-1], nested_unbounded):
                    return True
            elif operation is constants.BRANCH:
                if any(has_unbounded_repeat(branch, nested_unbounded) for branch in argument[1]):
                    return True
            elif operation is constants.ASSERT:
                if has_unbounded_repeat(argument[1], nested_unbounded):
                    return True
        return False

    return has_unbounded_repeat(parsed)


def _evaluate_regex_batch(
    connection: Any,
    rules: list[tuple[int, str]],
    forms: list[str],
    required_literals: dict[int, str | None],
) -> None:
    """Child target that streams bounded match chunks for hard parent-side deadlines."""
    try:
        for rule_id, pattern in rules:
            connection.send(("start", rule_id))
            compiled = re.compile(pattern)
            literal = required_literals.get(rule_id)
            hit_bits = bytearray((len(forms) + 7) // 8)
            for candidate_index, value in enumerate(forms):
                if literal is not None and literal not in value:
                    continue
                if compiled.search(value) is not None:
                    hit_bits[candidate_index // 8] |= 1 << (candidate_index % 8)
            connection.send(("result", rule_id, zlib.compress(bytes(hit_bits), level=1)))
        connection.send(("done",))
    except BaseException as exc:  # child failures must be reported as unverifiable
        try:
            connection.send(("failed", type(exc).__name__, str(exc)))
        except (BrokenPipeError, OSError):
            pass
    finally:
        connection.close()


def evaluate_external_regexes(
    rules: list[CompiledExternalRegex],
    forms: list[WhitespaceForms],
    *,
    timeout_seconds: float = REGEX_EVALUATION_TIMEOUT_SECONDS,
) -> dict[int, list[list[str]]]:
    """Compatibility wrapper that raises if any rule could not be verified."""
    result = evaluate_external_regexes_detailed(
        rules,
        forms,
        timeout_seconds=timeout_seconds,
    )
    if result.unverifiable:
        raise ExternalRegexEvaluationError(
            "; ".join(f"rule {rid}: {reason}" for rid, reason in result.unverifiable.items())
        )
    return {
        rule_id: [hits.get(index, []) for index in range(len(forms))]
        for rule_id, hits in result.matches.items()
    }


def evaluate_external_regexes_detailed(
    rules: list[CompiledExternalRegex],
    forms: list[WhitespaceForms],
    *,
    timeout_seconds: float = REGEX_EVALUATION_TIMEOUT_SECONDS,
    total_timeout_seconds: float = REGEX_EVALUATION_TOTAL_TIMEOUT_SECONDS,
) -> RegexEvaluationResult:
    """Evaluate each rule under independent and total deadlines, preserving completed results."""
    verifiable = [rule for rule in rules if rule.verifiable and rule.pattern is not None]
    if not verifiable or not forms:
        return RegexEvaluationResult({}, {}, 0, 0)

    started = time.monotonic()
    unique_forms: list[str] = []
    form_indexes: dict[str, int] = {}
    candidate_form_indexes: list[list[int]] = []
    text_to_candidate_forms: list[list[tuple[int, str]]] = []
    for candidate_index, item in enumerate(forms):
        indexes: list[int] = []
        for name, value in zip(
            ("exact", "trimmed", "ws_collapsed", "trimmed_ws_collapsed"),
            (item.exact, item.trimmed, item.ws_collapsed, item.trimmed_ws_collapsed),
            strict=True,
        ):
            if value not in form_indexes:
                form_indexes[value] = len(unique_forms)
                unique_forms.append(value)
                text_to_candidate_forms.append([])
            indexes.append(form_indexes[value])
            text_to_candidate_forms[form_indexes[value]].append((candidate_index, name))
        candidate_form_indexes.append(indexes)

    literals: dict[int, str | None] = {
        rule.rule_id: _required_literal(str(rule.pattern)) for rule in verifiable
    }
    rule_payload = [(rule.rule_id, str(rule.pattern)) for rule in verifiable]
    completed: dict[int, bytes] = {}
    unverifiable: dict[int, str] = {}
    pending = list(rule_payload)
    timed_out_count = 0
    evaluated_count = 0
    deadline = started + total_timeout_seconds
    rule_literals = {
        rule_id: (literal if literal is not None and len(literal) >= 2 else None)
        for rule_id, literal in literals.items()
    }
    recv_conn, send_conn = multiprocessing.Pipe(duplex=False)
    worker = multiprocessing.Process(
        target=_evaluate_regex_batch,
        args=(send_conn, pending, unique_forms, rule_literals),
        daemon=True,
    )
    current_rule: int | None = None
    current_started = 0.0
    worker_error: str | None = None
    try:
        worker.start()
        send_conn.close()
        while True:
            now = time.monotonic()
            if now >= deadline:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                if current_rule is not None:
                    unverifiable[current_rule] = (
                        "Regex evaluation exceeded "
                        f"{total_timeout_seconds:.1f} second total safety limit."
                    )
                    timed_out_count += 1
                for rule_id, _pattern in pending:
                    if rule_id not in completed and rule_id not in unverifiable:
                        unverifiable[rule_id] = (
                            "Regex evaluation exceeded "
                            f"{total_timeout_seconds:.1f} second total safety limit."
                        )
                        timed_out_count += 1
                break
            if current_rule is not None and now - current_started >= timeout_seconds:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                unverifiable[current_rule] = (
                    f"Regex rule exceeded {timeout_seconds:.1f} second safety limit."
                )
                timed_out_count += 1
                for rule_id, _pattern in pending:
                    if rule_id not in completed and rule_id not in unverifiable:
                        unverifiable[rule_id] = (
                            "Regex worker stopped after an earlier rule timeout."
                        )
                break
            wait_for = min(0.05, max(0.0, deadline - now))
            if current_rule is not None:
                wait_for = min(wait_for, max(0.0, timeout_seconds - (now - current_started)))
            if recv_conn.poll(wait_for):
                message = recv_conn.recv()
                if message[0] == "start":
                    current_rule = int(message[1])
                    current_started = time.monotonic()
                elif message[0] == "result":
                    rule_id = int(message[1])
                    completed[rule_id] = zlib.decompress(message[2])
                    evaluated_count += 1
                    current_rule = None
                elif message[0] == "failed":
                    worker_error = f"Regex worker failed: {message[1]}: {message[2]}"
                    break
                elif message[0] == "done":
                    break
            elif worker.exitcode is not None:
                worker_error = f"Regex worker exited unexpectedly with code {worker.exitcode}."
                break
        if worker_error:
            for rule_id, _pattern in pending:
                if rule_id not in completed and rule_id not in unverifiable:
                    unverifiable[rule_id] = worker_error
    except (EOFError, OSError, RuntimeError, ValueError) as exc:
        worker_error = f"Regex worker could not verify rules: {type(exc).__name__}: {exc}"
        for rule_id, _pattern in pending:
            if rule_id not in completed:
                unverifiable[rule_id] = worker_error
    finally:
        recv_conn.close()
        send_conn.close()
        if worker.is_alive():
            worker.terminate()
            worker.join()

    matches: dict[int, dict[int, list[str]]] = {}
    for rule in verifiable:
        rule_hits = completed.get(rule.rule_id, b"")
        if rule.rule_id in completed:
            sparse: dict[int, list[str]] = {}
            for byte_index, byte_value in enumerate(rule_hits):
                if byte_value == 0:
                    continue
                while byte_value:
                    bit = byte_value & -byte_value
                    bit_index = bit.bit_length() - 1
                    text_index = byte_index * 8 + bit_index
                    if text_index < len(text_to_candidate_forms):
                        for candidate_index, form_name in text_to_candidate_forms[text_index]:
                            sparse.setdefault(candidate_index, []).append(form_name)
                    byte_value ^= bit
            matches[rule.rule_id] = sparse
    return RegexEvaluationResult(matches, unverifiable, evaluated_count, timed_out_count)


def compile_external_regex_rule(
    *,
    rule_id: int,
    rel_path: str,
    line_no: int,
    rule_kind: str,
    decoded_key: str,
    decoded_value: str,
    scope_json: str | None,
    has_encoding_hazard: bool = False,
) -> CompiledExternalRegex:
    """Extract and compile an external XUAT regex/splitter rule, failing closed on error."""
    parsed_kind, pattern, replacement, extract_err = extract_xuat_regex_body(
        decoded_key, decoded_value
    )
    effective_kind = rule_kind or parsed_kind
    translated_pattern: str | None = None
    translation_error: str | None = None
    if pattern is not None:
        translated_pattern, translation_error = translate_dotnet_regex(pattern)
    if extract_err is not None or pattern is None or translation_error is not None:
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
            compile_error=extract_err or translation_error or "Missing regex pattern.",
            has_encoding_hazard=has_encoding_hazard,
        )

    pattern = str(translated_pattern)

    if _has_nested_repeats(str(translated_pattern)):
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
            compile_error=(
                "Nested quantified groups are not evaluated because of backtracking risk."
            ),
            has_encoding_hazard=has_encoding_hazard,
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
            has_encoding_hazard=has_encoding_hazard,
        )

    if has_encoding_hazard:
        return CompiledExternalRegex(
            rule_id=rule_id,
            rel_path=rel_path,
            line_no=line_no,
            rule_kind=effective_kind,
            decoded_key=decoded_key,
            decoded_value=decoded_value,
            scope_json=scope_json,
            pattern=str(translated_pattern),
            replacement=replacement,
            compiled=compiled,
            verifiable=False,
            compile_error="Regex source line required replacement decoding.",
            has_encoding_hazard=True,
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
        has_encoding_hazard=False,
    )
