"""Compile only Slice 1A's ordered, visible numeric spans."""
import re
from dataclasses import dataclass

from mimi.xuat.codec import dotnet_regex_escape, format_xuat_regex_line, parse_xuat_line, verify_dotnet_regex
from mimi.xuat.patterns import SKILL_NUMBER_CAPTURE
from mimi.xuat.rhs_scanner import scan_translation_rhs, validate_rich_tag_nesting

_CAPTURE_PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")
_RAW_DOTNET_CAPTURE_RE = re.compile(r"\$(?:\{\d+\}|\d+)")
_JP_CHAR_RE = re.compile(
    r"[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9d]"
)
_SKILL_SAMPLES_A = ("1234", "567", "890", "42", "12340", "99", "321", "77", "555", "18", "64", "250")
_SKILL_SAMPLES_B = ("9876", "125", "345", "99", "56780", "11", "654", "33", "888", "27", "128", "500")


def format_dotnet_group_ref(group: int | str, next_char: str) -> str:
    """Emit clean $N unless immediately followed by an ASCII digit 0-9 (which requires ${N})."""
    return f"${{{group}}}" if next_char.isascii() and next_char.isdigit() else f"${group}"


@dataclass(frozen=True)
class Shape:
    literals: tuple[str, ...]
    groups: tuple[int, ...]
    slots: tuple[int, ...]

    def sample(self, values):
        return self.literals[0] + "".join(
            values[g - 1] + tail for g, tail in zip(self.groups, self.literals[1:], strict=True)
        )

    def pattern(self):
        parts = [dotnet_regex_escape(self.literals[0])]
        seen = set()
        for g, literal in zip(self.groups, self.literals[1:], strict=True):
            parts.append(rf"(?:\{g})" if g in seen else SKILL_NUMBER_CAPTURE)
            seen.add(g)
            parts.append(dotnet_regex_escape(literal))
        return "^" + "".join(parts) + "$"


def shape(p, form):
    key = p[form + "_lookup_template"]
    cursor = 0
    literals, groups, slots = [], [], []
    seen = {}
    for c in p["captures"]:
        span = c[form + "_span"]
        if not span or not c["supported"]:
            raise ValueError("unsupported span")
        start, end = span
        token = c["placeholder_key"]
        identity = c["occurrence_id"], token
        if start < cursor or key[start:end] != "{" + token + "}" or c["is_backref"] != (identity in seen):
            raise ValueError("stale binding")
        if identity not in seen:
            slots.append(c["slot_index"])
        g = seen.setdefault(identity, len(seen) + 1)
        if g != c["capture_index"] or g > 99:
            raise ValueError("invalid capture order")
        groups.append(g)
        literals.append(key[cursor:start])
        cursor = end
    literals.append(key[cursor:])
    fixed = "".join(literals)
    if not fixed.strip() or re.search(r"[{}]", fixed) or re.fullmatch(r"[\d.,，+\s-]+", fixed):
        raise ValueError("unbound or numeric-only key")
    return Shape(tuple(literals), tuple(groups), tuple(slots))


def render(layout, clauses, annotations):
    lines = []
    cast = annotations.get("cast")
    if cast:
        lines.append(f"Cast time: {cast:g}s.")
    used = []
    for slot, clause in clauses:
        if "|" in clause:
            title, clause = clause.split("|")
            if len(lines) > bool(cast):
                lines.append("")
            lines.append(title + ":")
        if not clause:
            continue
        text = clause.replace("$", "$$")
        if "@" in text:
            g = layout.slots.index(slot) + 1
            used.append(slot)
            text = re.sub(
                r"@",
                lambda m, grp=g, src=text: format_dotnet_group_ref(grp, src[m.end() : m.end() + 1]),
                text,
            )
        for tag, suffix in (("duration", "s"), ("radius", ""), ("range", "")):
            if "{" + tag + "}" in text:
                text = text.replace("{" + tag + "}", f"{annotations[slot, tag]:g}{suffix}")
        lines.append("►" + text + ".")
    if tuple(used) != layout.slots:
        raise ValueError("clause bindings differ")
    return "\n".join(lines)


def serialize(pattern, replacement):
    line = format_xuat_regex_line("r", pattern, replacement)
    parsed = parse_xuat_line(line, 1)
    if (parsed.decoded_key, parsed.decoded_value) != (pattern, replacement):
        raise ValueError("codec mismatch")
    if not verify_dotnet_regex(parsed.decoded_key)[0]:
        raise ValueError("Python syntax")
    return line


def build_skill_prompt_text(popup, form="initial"):
    """Render jp_popup with dynamic {0} spans numbered {1}..{K} and return (jp_popup, placeholders)."""
    layout = shape(popup, form)
    parts = [layout.literals[0]]
    max_g = 0
    for g, literal in zip(layout.groups, layout.literals[1:], strict=True):
        parts.append(f"{{{g}}}")
        parts.append(literal)
        if g > max_g:
            max_g = g
    placeholders = [f"{{{i}}}" for i in range(1, max_g + 1)]
    return "".join(parts), placeholders


def build_action_prompt_text(occurrence, captures):
    """Render one visible occurrence's initial fragment with its assigned {1}..{K} capture tokens."""
    text = str(occurrence.get("normalized_initial_fragment") or "")
    occ_id = occurrence.get("occurrence_id")
    occ_caps = [c for c in captures if c.get("occurrence_id") == occ_id]
    if not occ_caps or "{0}" not in text:
        return text
    # All {0} within one occurrence share the same occurrence-scoped capture_index
    idx = int(occ_caps[0]["capture_index"])
    return text.replace("{0}", f"{{{idx}}}")


def en_to_dotnet_replacement(en_text: str, capture_count: int) -> str:
    """Validate flat skill EN text and convert {1}..{K} placeholders to .NET ${1}..${K}."""
    if not isinstance(en_text, str) or not en_text.strip() or en_text.strip() != en_text:
        raise ValueError("Provide nonblank English without outer whitespace")
    if len(en_text) > 65536:
        raise ValueError("Skill translation exceeds maximum length")
    if _JP_CHAR_RE.search(en_text):
        raise ValueError("Japanese characters remain in English skill translation")
    if _RAW_DOTNET_CAPTURE_RE.search(en_text):
        raise ValueError("Use {1}, {2} placeholders instead of raw $1/${1} syntax")

    rhs_scan = scan_translation_rhs(en_text)
    if rhs_scan.has_tl_note:
        raise ValueError("Translator note ('TL Note:') is forbidden")
    if rhs_scan.has_xu003:
        raise ValueError("Forbidden XU003 token leak detected")
    nest = validate_rich_tag_nesting(en_text, source_text=None)
    if not nest.ok:
        raise ValueError(f"Tag nesting error: {nest.reason}")

    found_indices = [int(m.group(1)) for m in _CAPTURE_PLACEHOLDER_RE.finditer(en_text)]
    expected_set = set(range(1, capture_count + 1))
    invalid = sorted({i for i in found_indices if i not in expected_set})
    if invalid:
        raise ValueError(
            f"Unexpected placeholder(s): {', '.join(f'{{{i}}}' for i in invalid)} "
            f"(expected {{1}}..{{{capture_count}}})" if capture_count else
            f"Unexpected placeholder(s): {', '.join(f'{{{i}}}' for i in invalid)} (none expected)"
        )
    missing = sorted(expected_set - set(found_indices))
    if missing:
        raise ValueError(
            f"Missing dynamic placeholder(s): {', '.join(f'{{{i}}}' for i in missing)}"
        )

    escaped = en_text.replace("$", "$$")
    return _CAPTURE_PLACEHOLDER_RE.sub(
        lambda m: format_dotnet_group_ref(m.group(1), escaped[m.end() : m.end() + 1]),
        escaped,
    )


def dotnet_replacement_to_en(replacement: str) -> str:
    """Invert a compiled .NET skill replacement (${n}, $$) back into flat Mimi skill EN ({n}, $)."""
    # Protect literal $$ with a private sentinel before expanding ${n} -> {n}
    sentinel = "\x00MIMI_DOLLAR\x00"
    text = replacement.replace("$$", sentinel)
    text = re.sub(r"\$\{(\d+)\}", r"{\1}", text)
    text = re.sub(r"\$(\d+)", r"{\1}", text)
    return text.replace(sentinel, "$")


def rewrite_skill_en_placeholders(
    en_text: str,
    old_capture_count: int,
    folded_constants: dict[int, str],
) -> str:
    """Deterministically substitute folded {k} -> constant literal and renumber remaining {j} -> {1..K'}."""
    if not isinstance(en_text, str) or not en_text.strip():
        raise ValueError("Empty skill English text")
    if not folded_constants:
        return en_text
    if old_capture_count <= 0:
        raise ValueError("Invalid unfolded capture count")

    expected_set = set(range(1, old_capture_count + 1))
    if not set(folded_constants).issubset(expected_set):
        raise ValueError("Folded capture index out of range")

    found_indices = [int(m.group(1)) for m in _CAPTURE_PLACEHOLDER_RE.finditer(en_text)]
    if set(found_indices) != expected_set:
        raise ValueError("Existing EN placeholders do not match expected unfolded capture set")

    mapping: dict[int, str] = {}
    next_idx = 0
    for old_idx in range(1, old_capture_count + 1):
        if old_idx in folded_constants:
            mapping[old_idx] = str(folded_constants[old_idx])
        else:
            next_idx += 1
            mapping[old_idx] = f"{{{next_idx}}}"

    return _CAPTURE_PLACEHOLDER_RE.sub(
        lambda m: mapping[int(m.group(1))],
        en_text,
    )


def build_skill_verification_cases(group_id: str, patterns_and_shapes: list[tuple[str, str, Shape]], en_text: str):
    """Build deterministic positive & negative verification cases for Python re + .NET run_batch."""
    cases = []
    for form_name, line, layout in patterns_and_shapes:
        parsed = parse_xuat_line(line, 1)
        pattern, replacement = parsed.decoded_key, parsed.decoded_value
        k = max(layout.groups, default=0)
        vals_a = [
            _SKILL_SAMPLES_A[i % len(_SKILL_SAMPLES_A)] if i < len(_SKILL_SAMPLES_A) else str(100 + i)
            for i in range(k)
        ]
        vals_b = [
            _SKILL_SAMPLES_B[i % len(_SKILL_SAMPLES_B)] if i < len(_SKILL_SAMPLES_B) else str(500 + i)
            for i in range(k)
        ]
        sample_sets = [vals_a, vals_b] if k > 0 else [[]]
        for idx, vals in enumerate(sample_sets):
            text = layout.sample(vals)
            expected = _CAPTURE_PLACEHOLDER_RE.sub(
                lambda m, v=vals: v[int(m.group(1)) - 1],
                en_text,
            )
            match = re.search(pattern, text)
            py_ok = (
                match is not None
                and match.span() == (0, len(text))
                and list(match.groups()) == vals
            )
            cases.append({
                "id": f"{group_id}/{form_name}/pos{idx}",
                "pattern": pattern,
                "replacement": replacement,
                "text": text,
                "groups": vals,
                "expected": expected,
                "python_ok": py_ok,
            })
        # Negative miss probes
        base_sample = layout.sample(vals_a)
        for m_idx, miss in enumerate((base_sample + "\r\n", base_sample + "X")):
            match = re.search(pattern, miss)
            cases.append({
                "id": f"{group_id}/{form_name}/miss{m_idx}",
                "pattern": pattern,
                "replacement": replacement,
                "text": miss,
                "groups": None,
                "expected": None,
                "python_ok": match is None,
            })
    return cases


def compile_skill_en_to_rules(popup, en_text: str, *, group_id: str = "skill"):
    """Compile flat skill EN ({1}..{K}) into standard r:\"^...$\"= lines (initial + distinct retry)."""
    init_shape = shape(popup, "initial")
    k = max(init_shape.groups, default=0)
    replacement = en_to_dotnet_replacement(en_text, k)

    forms_compiled = []
    rules = []
    init_line = serialize(init_shape.pattern(), replacement)
    rules.append(init_line)
    forms_compiled.append(("initial", init_line, init_shape))

    if (
        not popup.get("retry_excluded")
        and popup.get("retry_lookup_template")
        and popup["retry_lookup_template"] != popup["initial_lookup_template"]
    ):
        retry_shape = shape(popup, "retry")
        if max(retry_shape.groups, default=0) != k:
            raise ValueError("Initial and retry capture counts diverge")
        retry_line = serialize(retry_shape.pattern(), replacement)
        if retry_line not in rules:
            rules.append(retry_line)
            forms_compiled.append(("retry", retry_line, retry_shape))

    cases = build_skill_verification_cases(group_id, forms_compiled, en_text)
    return {
        "capture_count": k,
        "replacement": replacement,
        "compiled_rules": rules,
        "cases": cases,
    }
