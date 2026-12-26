"""Lossless boss comment grammar and checked literal reconstruction for the offline pilot."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace

from mimi.extract.global_masterdb import validate_global_translation
from mimi.ops.protocol import detect_dummy_translation
from mimi.xuat.boss_desc import _signature, format_boss_description_checked
from mimi.xuat.codec import escape_xuat_field, parse_xuat_line
from mimi.xuat.lookup_forms import strip_dotnet_whitespace

from .validator import detect_wire_echo_leak

GRAMMAR = "boss-comment-v1"
WHOLE_ONLY = frozenset({
    "unit_id=324602", "unit_id=321307", "unit_id=321304", "unit_id=320704",
    "unit_id=320703", "unit_id=318200", "unit_id=312200", "enemy_id=924331101",
})
_HEADER = re.compile(r"【([^【】\n]+)】 *")
_PREFIX = re.compile(r"【(物理|魔法|ＭＯＤＥ[０-９]+)】")
_SHADOW = "の姿をした特殊な魔物"
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?%?")
_RESIDUE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\ud800-\udfff]|[►•]|(?:^|\s)//")
Key = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Span:
    kind: str
    start: int
    raw: str
    heading: str = ""
    fixed: str | None = None

    @property
    def body(self) -> str:
        return self.raw.removeprefix("・").removesuffix("\n")

    @property
    def key(self) -> Key:
        return self.heading, self.body


@dataclass(frozen=True, slots=True)
class Parent:
    pid: str
    jp: str
    owners: tuple[str, ...]
    spans: tuple[Span, ...]


def parse_comment(jp: str, field: str, lexicon, avatars: dict[str, str]) -> tuple[Span, ...]:
    """Offsets address the untouched source. Continuations belong to the preceding bullet."""
    spans: list[Span] = []
    pos = 0
    section = ""
    mechanics = False

    def append(kind, raw, fixed=None):
        nonlocal pos
        spans.append(Span(kind, pos, raw, section, fixed))
        pos += len(raw)

    for raw in jp.splitlines(keepends=True):
        line = raw.removesuffix("\n")
        if any(ch in line for ch in "\r\v\f\x85\u2028\u2029"):
            raise ValueError("line_break")
        if not line.strip():
            append("blank", raw, "")
            continue
        if not spans and (prefix := _PREFIX.match(line)):
            role = prefix[1]
            mode = role.startswith("ＭＯＤＥ")
            label = (f"MODE {unicodedata.normalize('NFKC', role[4:])}" if mode
                     else lexicon.lookup(field, "heading", role))
            if not label:
                raise ValueError("unknown_role")
            append("mode" if mode else "role", prefix[0], f"[{label}]")
            raw, line = raw[prefix.end():], line[prefix.end():]
            if line.startswith(("・", "【")):
                raise ValueError("inline_mechanic")
            if not line.strip():
                if raw:
                    append("blank", raw, "")
                continue
        if line.startswith("・"):
            if not line[1:].strip():
                raise ValueError("empty_bullet")
            mechanics = True
            append("bullet", raw)
        elif line.startswith("　") and spans and spans[-1].kind == "bullet":
            spans[-1] = replace(spans[-1], raw=spans[-1].raw + raw)
            pos += len(raw)
        elif header := _HEADER.fullmatch(line):
            section = header[1]
            label = lexicon.lookup(field, "heading", section)
            append("heading", raw, f"[{label}]" if label else None)
            mechanics = True
        elif mechanics or line.startswith((" ", "\t", "　")):
            raise ValueError("stray_prose")
        elif line.endswith(_SHADOW) and (name := avatars.get(line.removesuffix(_SHADOW))):
            append("shadow", raw, f"A peculiar monster bearing a striking resemblance to {name}.")
        elif spans and spans[-1].kind == "lore":
            spans[-1] = replace(spans[-1], raw=spans[-1].raw + raw)
            pos += len(raw)
        else:
            append("lore", raw)
    if "".join(s.raw for s in spans) != jp or not any(s.kind == "bullet" for s in spans):
        raise ValueError("no_lossless_bullets")
    if any(s.kind == "heading" and (i + 1 == len(spans) or spans[i + 1].kind != "bullet")
           for i, s in enumerate(spans)):
        raise ValueError("empty_section")
    return tuple(spans)


def _numbers(text: str):
    return _NUMBER.findall(unicodedata.normalize("NFKC", text))


def align_reviewed(spans: tuple[Span, ...], en: str) -> list[tuple[Key, str]]:
    """Structural candidates only. Semantic admission is a separate, exact check."""
    expected = [s for s in spans if s.kind in ("heading", "bullet")]
    cursor = 0
    pairs = []
    for index, line in enumerate(en.split("\n")):
        if not line:
            continue
        if index == 0 and spans[0].kind in ("role", "mode") and line == spans[0].fixed:
            continue
        if line.startswith("► ") or re.fullmatch(r"\[[^\[\]]+\]", line):
            if cursor == len(expected):
                raise ValueError("extra_mechanic")
            span = expected[cursor]
            cursor += 1
            if span.kind == "heading":
                if not span.fixed or line != span.fixed:
                    raise ValueError("heading_order")
            elif line.startswith("► ") and line[2:].strip() and "►" not in line[2:]:
                pairs.append((span.key, line[2:]))
            else:
                raise ValueError("bullet_order")
        elif cursor or "►" in line:
            raise ValueError("ambiguous_continuation")
    if cursor != len(expected):
        raise ValueError("missing_mechanic")
    return pairs


# Exact semantic witnesses, never a translation source. A live, unambiguous
# reviewed donor is mandatory. No names, slots, implicit targets or suffixes.
_WITNESSES = {
    "敵全体に物理ダメージ": "Deals physical damage to all enemies",
    "敵全体に魔法ダメージ": "Deals magic damage to all enemies",
    "敵全体に魔法割合ダメージ": "Deals percentage-based magic damage to all enemies",
    "敵全体に物理割合ダメージ": "Deals percentage-based physical damage to all enemies",
    "自身にＴＰ回復": "Restores own TP",
    "前から敵１体に物理ダメージ": "Deals physical damage to 1 enemy at the front",
    "自身にＴＰダウン無効": "Immune to TP reduction",
    "全スキルダメージＴＰ回復不可": "Cannot recover TP from damage dealt by any skill",
    "敵全体に物理／魔法攻撃力ダウン（必中）": "Lowers Physical and Magic Attack of all enemies (Sure Hit)",
}


def verified_wording(key: Key, en: str) -> bool:
    heading, jp = key
    return bool(heading and _WITNESSES.get(jp) == en and _numbers(jp) == _numbers(en)
                and _signature(jp) == _signature(en))


# Only these complete, self-contained unheaded effects may become fresh shared
# work. Line unwrapping is used for classification only, never identity.
_DEFENSE = re.compile(
    r"バトル開始時、自身の物理防御力と魔法防御力を([小中大])アップさせる。この防御力アップ効果で"
    r"上昇した防御力は、バトル中に受ける防御力ダウンスキルの影響を受けない。"
)


def independent(span: Span) -> bool:
    return (span.kind == "bullet" and span.fixed is None and not span.heading
            and bool(_DEFENSE.fullmatch(span.body.replace("\n　", ""))))


def validate_answer(span: Span, en: str) -> None:
    if (not isinstance(en, str) or not en.strip() or en != en.strip() or en.splitlines() != [en]
            or _RESIDUE.search(en) or en.startswith(("[", "- ", "r:", "sr:"))
            or re.search(r"[{}]|\[\[|\]\]|@\w|\$\d|\x00", en)
            or _signature(span.body) != _signature(en) or _numbers(span.body) != _numbers(en)
            or detect_wire_echo_leak(span.body, en) or detect_dummy_translation(span.body, en)
            or format_boss_description_checked(en) != en):
        raise ValueError("invalid_span")
    if independent(span):
        magnitude = _DEFENSE.fullmatch(span.body.replace("\n　", ""))[1]
        degree = {"小": r"slight(?:ly)?|small", "中": r"moderate(?:ly)?|medium",
                  "大": r"great(?:ly)?|large"}[magnitude]
        if re.search(r"\b(?:enemies|enemy|allies|allied|decreases|does not|never|except)\b", en, re.I):
            raise ValueError("defense_semantics")
        for pattern in (r"battle start|start of (?:the )?battle", r"own|its|self", r"physical",
                        r"magic(?:al)?", r"defen[sc]e", r"boosts?|increases?|raises?", degree,
                        r"unaffected|immune|cannot be reduced|not affected", r"reduction|down|lowering|reduced"):
            if not re.search(rf"\b(?:{pattern})\b", en, re.I):
                raise ValueError("defense_semantics")


def assemble(parent: Parent, answers: dict[str, str], by_id: dict) -> tuple[str, str]:
    """Return the full decoded English and one encoded literal or fail this parent."""
    if not parent.owners or set(answers) != {str(i) for i, s in enumerate(parent.spans) if s.fixed is None}:
        raise ValueError("span_ids")
    lines = []
    cursor = 0
    for i, span in enumerate(parent.spans):
        if span.start != cursor or not parent.jp.startswith(span.raw, cursor):
            raise ValueError("source_span")
        cursor += len(span.raw)
        value = span.fixed
        if value is None:
            value = answers[str(i)]
            validate_answer(span, value)
        elif span.kind == "bullet" and not verified_wording(span.key, value):
            raise ValueError("invalid_reuse")
        if span.kind == "bullet":
            value = "► " + value
        if i == 1 and parent.spans[0].kind in ("role", "mode") and span.kind in ("lore", "shadow"):
            lines[0] += " " + value
        else:
            lines.append(value)
    if cursor != len(parent.jp):
        raise ValueError("source_span")
    en = format_boss_description_checked("\n".join(lines))
    if (not en or format_boss_description_checked(en) != en
            or list(filter(None, en.split("\n"))) != list(filter(None, lines))
            or _signature(parent.jp) != _signature(en) or _numbers(parent.jp) != _numbers(en)
            or en.count("►") != sum(line.startswith("・") for line in parent.jp.split("\n"))
            or _RESIDUE.search(en.replace("► ", ""))):
        raise ValueError("format_parity")
    if len(align_reviewed(parent.spans, en)) != en.count("►"):
        raise ValueError("structure")
    for eid in parent.owners:
        row = by_id[eid]
        if (row["decoded_jp"] != parent.jp or detect_wire_echo_leak(parent.jp, en)
                or not validate_global_translation(row, en)[0]):
            raise ValueError("owner_validation")
    literal = f"{escape_xuat_field(parent.jp, is_key=True)}={escape_xuat_field(en, is_key=False)}"
    check = parse_xuat_line(literal, 1)
    if (check.kind != "entry" or check.decoded_key != strip_dotnet_whitespace(parent.jp)
            or check.decoded_value != en):
        raise ValueError("literal_roundtrip")
    return en, literal
