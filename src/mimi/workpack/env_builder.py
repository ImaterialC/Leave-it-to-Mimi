"""Self-contained translation workspace generator for Web AIs and autonomous coding agents."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from mimi.extract.glossary_sync import GlossaryBundle


def _agents_md_content() -> str:
    return """# Leave-it-to-Mimi — Autonomous Translation Workspace

You are translating *Princess Connect! Re:Dive* (JP -> EN) workpacks targeting **ImaterialC/PriconneRe-TL**.

## Workflow
1. Read `workpacks/MANIFEST.json` and pick `OPEN` workpacks.
2. For each workpack `<workpack_id>`, read `workpacks/<category>/<workpack_id>.workpack.json` (and its companion `.prompt.md` if needed).
3. **Token-Efficient Glossary Rule**: Do **NOT** load the full `glossary/glossary.json` into context. Rely on each workpack's embedded `relevant_glossary` and `speaker_profile` (only run a targeted lookup/grep into `glossary/glossary.json` if you are genuinely uncertain about a specific term), backed by post-import Gate 5 validation and micro-repair. Consult `rules/` for XUAT syntax and Fan-TL conventions.
4. Write the completed translations to `responses/<workpack_id>.json` in this exact format:
   ```json
   {
     "workpack_id": "<workpack_id>",
     "translations": [
       {"entry_id": "<exact entry_id>", "en": "<English translation>"}
     ]
   }
   ```
5. Validate and import with `py -3.12 -m mimi import --promote-clean`.
6. If any entries are `FLAGGED`, re-split (`py -3.12 -m mimi split --status FLAGGED`) and fix all errors.
7. Preview with `py -3.12 -m mimi export --dry-run`, then stage with `py -3.12 -m mimi export --stage`.
8. Review load precedence with `py -3.12 -m mimi effective-map --staged`.

## Export Layout
- Managed output is under `Text/0_MasterDB/`.
- Shared keys go to `Text/0_MasterDB/Z_Shared.txt`.
- Playable unit keys go to `Text/0_MasterDB/Units/`.
- Category catalogs go to `Text/0_MasterDB/<Category>.txt`.
- `--dry-run` writes no files; `--stage` writes only to `out/xuat/0_MasterDB/`.
- `--apply` writes the full managed tree. Do not combine it with partial `--category` or `--unit` filters.
- Duplicate retirement is opt-in with `--retire-duplicates identical` or `--retire-duplicates all`; default is `none`.
- This is a `$0-budget` workflow using Web AI tabs or a user-configured local agent CLI.

## Mandatory Rules
- **Fan-TL Style**: Preserve Japanese honorifics (`-san`, `-kun`, `-chan`, `-sama`, `-senpai`, `Onii-chan`, `Onee-chan`, `Aruji-sama`, `Kishi-kun`, `Do-S-san`, `Assistant-kun`, `Hentai Fushinsha-san`, `Ouji-han`) and canonical spellings (`Kyaru`, `Kuuka`, `Kyouka`, `Yuuki`, `Illya`, `Lima`, `Ameth`, `Vikala`, `Quria`, `Riri`, etc.).
- **No Hallucinated Voice Tics on Shared/Global Strings**: Only apply character-specific verbal tics when `owner_scope == "SINGLE_UNIT"` and matching JP markers exist.
- **Strict Token Safety**: Preserve every `{0}`, `{1}`, `%s`, `%d`, `{playername}`, `<color=...>`, `<b>`, `<i>`, `[FF0000]...[-]` verbatim. Never include `TL Note:` or leftover Japanese kana/kanji.
- **Line Wrapping**: Use `\\n` for dialogue breaks (<= 65 chars/line, <= 3 lines).
"""


def _parallel_web_ai_guide() -> str:
    return """# Parallel Web AI Editing Guide

This workspace supports **$0-budget translation** across Web AI tabs or a user-configured local agent CLI:

1. Open `workpacks/MANIFEST.json` to see all pending batches (`*.prompt.md`).
2. Open 3–6 Web AI chats in parallel and paste/upload one `.prompt.md` file per tab.
   - Each `.prompt.md` already embeds ONLY the relevant character voice profile and glossary subset for that batch.
3. Copy each AI's JSON output block and save it to:
   `responses/<workpack_id>.json` (or `.md` — Mimi automatically extracts fenced ` ```json ` blocks!).
4. Run one-click finish:
   ```powershell
   .\\mimi.bat finish
   ```
   Mimi will run all 7 validation gates, import passing translations, generate targeted repair packs for any `FLAGGED` entries, and stage clean XUAT files under `out/xuat/0_MasterDB/`.
5. Inspect the simulator with `py -3.12 -m mimi effective-map --staged`.

Exports route shared keys to `Z_Shared.txt`, playable unit keys to `Units/`, and catalog keys to category files under `Text/0_MasterDB/`. `mimi export --dry-run` writes nothing; `--stage` writes only to staging; `--apply` writes the complete tree. Duplicate retirement remains disabled by default and requires `--retire-duplicates identical` or `all`.
"""


def _autonomous_agent_prompt() -> str:
    return """You are operating inside a Leave-it-to-Mimi translation workspace.
Read `AGENTS.md` and `workpacks/MANIFEST.json`.
For every `OPEN` workpack listed in `workpacks/MANIFEST.json`:
1. Read its `.workpack.json` (which already embeds `speaker_profile` and batch-filtered `relevant_glossary`). Do NOT load the full `glossary/glossary.json` into context; only grep it if genuinely uncertain.
2. Translate all entries following `rules/`, `speaker_profile`, and `relevant_glossary`.
3. Save the JSON output to `responses/<workpack_id>.json`.
4. After translating all batches, run `py -3.12 -m mimi import --promote-clean`.
5. If any entries are `FLAGGED`, inspect their Gate 5 / validation errors, fix the responses, and re-run `py -3.12 -m mimi import --promote-clean` until 0 errors remain.
6. Review `py -3.12 -m mimi effective-map --staged` and report the final counts (imported, reviewed, flagged).
"""


def build_translation_environment(
    *,
    workpack_dir: Path,
    priconne_tl_root: Path,
    glossary: GlossaryBundle,
) -> dict[str, Any]:
    """Create self-contained workspace/ with AGENTS.md, GEMINI.md, rules/, glossary/, prompts/."""
    workpack_dir.mkdir(parents=True, exist_ok=True)
    rules_dir = workpack_dir / "rules"
    glossary_dir = workpack_dir / "glossary"
    prompts_dir = workpack_dir / "prompts"
    responses_dir = workpack_dir / "responses"
    for d in (rules_dir, glossary_dir, prompts_dir, responses_dir):
        d.mkdir(parents=True, exist_ok=True)

    agents_text = _agents_md_content()
    (workpack_dir / "AGENTS.md").write_text(agents_text, encoding="utf-8")
    (workpack_dir / "GEMINI.md").write_text(agents_text, encoding="utf-8")

    # Copy PriconneRe-TL .agent/rules/*.md if available
    copied_rules: list[str] = []
    src_rules = priconne_tl_root / ".agent" / "rules"
    if src_rules.is_dir():
        for rule_file in sorted(src_rules.glob("*.md")):
            shutil.copy2(rule_file, rules_dir / rule_file.name)
            copied_rules.append(rule_file.name)

    # Remove stale legacy workspace/glossary/character_voices.json if present
    stale_voices = glossary_dir / "character_voices.json"
    if stale_voices.is_file():
        stale_voices.unlink()

    # Copy canonical glossary.json directly when available; otherwise export structured snapshot
    dst_glossary = glossary_dir / "glossary.json"
    src_glossary = Path(glossary.source_path) if glossary.source_path else None
    if src_glossary is not None and src_glossary.is_file():
        shutil.copy2(src_glossary, dst_glossary)
    else:
        seen_chars: set[str] = set()
        chars_out = []
        for e in sorted(glossary.characters.values(), key=lambda x: x.jp):
            if e.jp in seen_chars:
                continue
            seen_chars.add(e.jp)
            chars_out.append(
                {
                    "jp": e.jp,
                    "en": e.preferred_en,
                    "avoid": e.avoid,
                    "jp_exclude": e.jp_exclude,
                    "enforce": e.enforce,
                    "notes": e.notes,
                }
            )
        terms_out = [
            {
                "kind": e.kind,
                "jp": e.jp,
                "en": e.preferred_en,
                "avoid": e.avoid,
                "jp_exclude": e.jp_exclude,
                "enforce": e.enforce,
                "notes": e.notes,
            }
            for e in sorted(glossary.terms.values(), key=lambda x: (x.kind, x.jp))
        ]
        voices_out = [
            {
                "name": v.name,
                "jp_name": v.jp_name,
                "exclude_unit_ids": sorted(v.exclude_unit_ids),
                "first_person_jp": v.first_person_jp,
                "calls_yuuki": v.calls_yuuki,
                "speech_markers_jp": v.speech_markers_jp,
                "tone": v.tone,
                "tl_guidance": v.tl_guidance,
            }
            for v in sorted(glossary.voices_by_jp.values(), key=lambda x: x.name)
        ]
        snapshot = {
            "schema_version": 2,
            "characters": {"exceptions": chars_out, "standard_defaults": {}},
            "variants": glossary.variants,
            "terms": terms_out,
            "honorifics": {"suffixes": glossary.honorifics},
            "character_voices": voices_out,
        }
        dst_glossary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    (prompts_dir / "PARALLEL_WEB_AI_GUIDE.md").write_text(_parallel_web_ai_guide(), encoding="utf-8")
    (prompts_dir / "AUTONOMOUS_AGENT_PROMPT.md").write_text(
        _autonomous_agent_prompt(), encoding="utf-8"
    )

    return {
        "workspace_dir": str(workpack_dir),
        "rules_copied": copied_rules,
        "glossary_characters": len({e.jp for e in glossary.characters.values()}),
        "glossary_terms": len(glossary.terms),
        "voice_profiles": len(glossary.voices_by_jp),
    }
