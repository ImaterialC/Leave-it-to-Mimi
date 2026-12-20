"""Compile only Slice 1A's ordered, visible numeric spans."""
import re
from dataclasses import dataclass

from mimi.xuat.codec import dotnet_regex_escape, format_xuat_regex_line, parse_xuat_line, verify_dotnet_regex
from mimi.xuat.patterns import SKILL_NUMBER_CAPTURE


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
        return r"\A(?:" + "".join(parts) + r")(?![\s\S])"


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
            text = text.replace("@", "$" + "{" + str(g) + "}")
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
