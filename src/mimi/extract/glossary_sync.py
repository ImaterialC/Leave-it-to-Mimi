"""Glossary loader and synchronizer from PriconneRe-TL docs/glossary and .agent/glossary."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mimi.db.store import WorkspaceStore


@dataclass(slots=True)
class GlossaryEntry:
    kind: str  # character | variant | guild | term | honorific | nickname
    jp: str
    preferred_en: str
    avoid: list[str] = field(default_factory=list)
    notes: str = ""
    source_ref: str = ""


@dataclass(slots=True)
class CharacterVoice:
    name: str
    jp_name: str
    first_person_jp: list[str] = field(default_factory=list)
    calls_yuuki: str = ""
    speech_markers_jp: list[str] = field(default_factory=list)
    tone: str = ""
    tl_guidance: str = ""


@dataclass(slots=True)
class GlossaryBundle:
    characters: dict[str, GlossaryEntry] = field(default_factory=dict)  # jp -> entry
    variants: dict[str, str] = field(default_factory=dict)  # jp variant -> EN variant
    terms: dict[str, GlossaryEntry] = field(default_factory=dict)  # jp -> guild/term/nickname
    honorifics: dict[str, str] = field(default_factory=dict)  # jp suffix -> EN suffix
    voices_by_jp: dict[str, CharacterVoice] = field(default_factory=dict)
    voices_by_en: dict[str, CharacterVoice] = field(default_factory=dict)

    def resolve_unit_name(self, base_jp: str, variant_jp: str, unit_id: int) -> tuple[str, str]:
        """Return (english_display_name, file_stem) for a unit form.

        Canonical output ``file_stem`` format:
        - Base unit: ``Name_#ID`` (e.g. ``Kyouka_#103601``)
        - Variant unit: ``Name(Variant)_#ID`` (e.g. ``Kyouka(Halloween)_#110701``)
        - Unknown unit: ``Unit_#ID`` (e.g. ``Unit_#109901``)
        """
        base_entry = self.characters.get(base_jp)
        base_en = base_entry.preferred_en if base_entry else ""
        if not base_en:
            if variant_jp:
                full_entry = self.characters.get(f"{base_jp}（{variant_jp}）") or self.characters.get(
                    f"{base_jp}({variant_jp})"
                )
                if full_entry:
                    compact_stem = re.sub(r"\s+\(", "(", full_entry.preferred_en)
                    return full_entry.preferred_en, f"{compact_stem}_#{unit_id}"
            return "", f"Unit_#{unit_id}"
        if not variant_jp:
            return base_en, f"{base_en}_#{unit_id}"
        var_en = self.variants.get(variant_jp, "")
        if not var_en:
            # Check if full form is explicitly in characters
            full_entry = self.characters.get(f"{base_jp}（{variant_jp}）") or self.characters.get(
                f"{base_jp}({variant_jp})"
            )
            if full_entry:
                compact_stem = re.sub(r"\s+\(", "(", full_entry.preferred_en)
                return full_entry.preferred_en, f"{compact_stem}_#{unit_id}"
            return f"{base_en} ({unit_id})", f"{base_en}_#{unit_id}"
        full_en = f"{base_en} ({var_en})"
        return full_en, f"{base_en}({var_en})_#{unit_id}"

    def match_relevant_terms(self, texts: list[str]) -> list[GlossaryEntry]:
        """Return only glossary entries whose JP text appears in at least one string."""
        combined = "\n".join(texts)
        matched: list[GlossaryEntry] = []
        seen: set[tuple[str, str]] = set()
        for mapping in (self.characters, self.terms):
            for jp, entry in mapping.items():
                if jp and jp in combined and (entry.kind, jp) not in seen:
                    seen.add((entry.kind, jp))
                    matched.append(entry)
        matched.sort(key=lambda e: (e.kind, e.jp))
        return matched


_MD_TABLE_ROW_RE = re.compile(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|$")


def _parse_volume_i_markdown(md_path: Path) -> list[GlossaryEntry]:
    if not md_path.is_file():
        return []
    text = md_path.read_text(encoding="utf-8")
    entries: list[GlossaryEntry] = []
    in_section = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## Explicit spelling decisions"):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if not in_section or not line.startswith("|"):
            continue
        m = _MD_TABLE_ROW_RE.match(line)
        if not m:
            continue
        jp, canonical, notes = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        if jp.lower() == "japanese" or set(jp) <= {"-", ":"}:
            continue
        avoid: list[str] = []
        if notes:
            # Extract simple alternative spellings from comma-separated notes before parentheses
            for part in notes.split(","):
                tok = re.sub(r"\([^)]*\)", "", part).strip()
                if tok and tok.isascii() and len(tok.split()) <= 3 and tok != canonical:
                    avoid.append(tok)
        entries.append(
            GlossaryEntry(
                kind="character",
                jp=jp,
                preferred_en=canonical,
                avoid=avoid,
                notes=notes,
                source_ref="docs/glossary/VOLUME_I_CHARACTER_NAMES.md",
            )
        )
    return entries


def _load_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def load_glossary_bundle(
    *,
    priconne_tl_root: Path,
    overrides_path: Path | None = None,
) -> GlossaryBundle:
    """Load unified glossary: .agent/glossary -> docs/glossary/VOLUME_I -> glossary_overrides."""
    bundle = GlossaryBundle()
    agent_glossary = priconne_tl_root / ".agent" / "glossary"

    # 1. Base: .agent/glossary/names.json
    names_data = _load_json_safe(agent_glossary / "names.json")
    for item in names_data.get("characters", []):
        jp = str(item.get("jp", "")).strip()
        pref = str(item.get("preferred", "")).strip()
        if jp and pref:
            bundle.characters[jp] = GlossaryEntry(
                kind="character",
                jp=jp,
                preferred_en=pref,
                avoid=[str(x) for x in item.get("avoid_official_or_wrong", []) if str(x).strip()],
                notes=str(item.get("notes", "")),
                source_ref=".agent/glossary/names.json",
            )

    # 2. Base: .agent/glossary/guilds_and_terms.json
    guilds_data = _load_json_safe(agent_glossary / "guilds_and_terms.json")
    for section_key, kind in (("guilds", "guild"), ("locations", "term"), ("mechanics", "term"), ("terms", "term")):
        for item in guilds_data.get(section_key, []):
            jp = str(item.get("jp", "")).strip()
            pref = str(item.get("preferred_short") or item.get("fan_tl") or item.get("preferred") or "").strip()
            if jp and pref:
                bundle.terms[jp] = GlossaryEntry(
                    kind=kind,
                    jp=jp,
                    preferred_en=pref,
                    avoid=[str(x) for x in item.get("avoid", []) if str(x).strip()],
                    notes=str(item.get("notes", "")),
                    source_ref=".agent/glossary/guilds_and_terms.json",
                )

    # 3. Base: .agent/glossary/honorifics_and_nicknames.json
    hon_data = _load_json_safe(agent_glossary / "honorifics_and_nicknames.json")
    for k, v in (hon_data.get("suffixes") or {}).items():
        bundle.honorifics[str(k)] = str(v)
    for item in hon_data.get("signature_nicknames", []):
        jp = str(item.get("jp", "")).strip()
        pref = str(item.get("fan_tl", "")).strip()
        if jp and pref:
            bundle.terms[jp] = GlossaryEntry(
                kind="nickname",
                jp=jp,
                preferred_en=pref,
                avoid=[str(x) for x in item.get("avoid", []) if str(x).strip()],
                notes=str(item.get("notes", "")),
                source_ref=".agent/glossary/honorifics_and_nicknames.json",
            )

    # 4. Base: .agent/glossary/character_voices.json
    voices_data = _load_json_safe(agent_glossary / "character_voices.json")
    for item in voices_data.get("profiles", []):
        jp_name = str(item.get("jp_name", "")).strip()
        en_name = str(item.get("name", "")).strip()
        if not en_name:
            continue
        voice = CharacterVoice(
            name=en_name,
            jp_name=jp_name,
            first_person_jp=[str(x) for x in item.get("first_person_jp", [])],
            calls_yuuki=str(item.get("calls_yuuki", "")),
            speech_markers_jp=[str(x) for x in item.get("speech_markers_jp", [])],
            tone=str(item.get("tone", "")),
            tl_guidance=str(item.get("tl_guidance", "")),
        )
        if jp_name:
            bundle.voices_by_jp[jp_name] = voice
            if jp_name not in bundle.characters:
                bundle.characters[jp_name] = GlossaryEntry(
                    kind="character",
                    jp=jp_name,
                    preferred_en=en_name,
                    source_ref=".agent/glossary/character_voices.json",
                )
        bundle.voices_by_en[en_name.casefold()] = voice

    # 5. Higher precedence: docs/glossary/VOLUME_I_CHARACTER_NAMES.md
    vol1_path = priconne_tl_root / "docs" / "glossary" / "VOLUME_I_CHARACTER_NAMES.md"
    for entry in _parse_volume_i_markdown(vol1_path):
        existing = bundle.characters.get(entry.jp)
        if existing:
            merged_avoid = list(dict.fromkeys([*entry.avoid, *existing.avoid]))
            entry.avoid = [a for a in merged_avoid if a != entry.preferred_en]
        bundle.characters[entry.jp] = entry

    # 6. Highest precedence: config/glossary_overrides.json
    if overrides_path:
        ov = _load_json_safe(overrides_path)
        for jp, val in (ov.get("variants") or {}).items():
            bundle.variants[str(jp)] = str(val)
        for jp, val in (ov.get("characters") or {}).items():
            if isinstance(val, str):
                bundle.characters[str(jp)] = GlossaryEntry(
                    kind="character",
                    jp=str(jp),
                    preferred_en=val,
                    source_ref="config/glossary_overrides.json",
                )
            elif isinstance(val, dict):
                bundle.characters[str(jp)] = GlossaryEntry(
                    kind="character",
                    jp=str(jp),
                    preferred_en=str(val.get("preferred", "")),
                    avoid=[str(x) for x in val.get("avoid", [])],
                    notes=str(val.get("notes", "")),
                    source_ref="config/glossary_overrides.json",
                )
        for jp, val in (ov.get("terms") or {}).items():
            pref = val if isinstance(val, str) else str(val.get("preferred", ""))
            avoid = [] if isinstance(val, str) else [str(x) for x in val.get("avoid", [])]
            if pref:
                bundle.terms[str(jp)] = GlossaryEntry(
                    kind="term",
                    jp=str(jp),
                    preferred_en=pref,
                    avoid=avoid,
                    source_ref="config/glossary_overrides.json",
                )

    # Also seed base names from PriconneRe-TL Character/1_Names.txt if missing from glossary
    names_txt = priconne_tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text" / "Character" / "1_Names.txt"
    if names_txt.is_file():
        try:
            for raw_line in names_txt.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("//") or "=" not in line:
                    continue
                jp, en = line.split("=", 1)
                jp = jp.strip()
                en = en.strip()
                if jp and en and jp not in bundle.characters and not jp.startswith(("r:", "sr:")):
                    bundle.characters[jp] = GlossaryEntry(
                        kind="character",
                        jp=jp,
                        preferred_en=en,
                        source_ref="Text/Character/1_Names.txt",
                    )
        except OSError:
            pass

    return bundle


def load_and_sync_glossary(
    store: WorkspaceStore,
    *,
    priconne_tl_root: Path,
    overrides_path: Path | None = None,
) -> GlossaryBundle:
    """Load glossary bundle and sync terms into mimi.db."""
    bundle = load_glossary_bundle(priconne_tl_root=priconne_tl_root, overrides_path=overrides_path)
    with store.transaction() as conn:
        conn.execute("DELETE FROM glossary_terms")
        rows: list[tuple[str, str, str, str, str, str]] = []
        for entry in (*bundle.characters.values(), *bundle.terms.values()):
            rows.append(
                (
                    entry.kind,
                    entry.jp,
                    entry.preferred_en,
                    json.dumps(entry.avoid, ensure_ascii=False),
                    entry.notes,
                    entry.source_ref,
                )
            )
        for jp, en in bundle.variants.items():
            rows.append(("variant", jp, en, "[]", "", "config/glossary_overrides.json"))
        conn.executemany(
            "INSERT INTO glossary_terms(kind, jp, preferred_en, avoid_json, notes, source_ref) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    return bundle
