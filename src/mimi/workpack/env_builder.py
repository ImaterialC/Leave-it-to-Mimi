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
2. For each workpack `<workpack_id>`, read `workpacks/<category>/<workpack_id>.workpack.json` (and its companion `.prompt.md` for speaker voice & matched glossary terms).
3. Consult `glossary/glossary.json`, `glossary/character_voices.json`, and `rules/`.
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

## Mandatory Rules
- **Fan-TL Style**: Preserve Japanese honorifics (`-san`, `-kun`, `-chan`, `-sama`, `-senpai`, `Onii-chan`, `Onee-chan`, `Aruji-sama`, `Kishi-kun`) and canonical spellings (`Kyaru`, `Kuuka`, `Kyouka`, `Yuuki`, `Illya`, `Quria`, `Riri`, etc.).
- **No Hallucinated Voice Tics on Shared/Global Strings**: Only apply character-specific verbal tics when `owner_scope == "SINGLE_UNIT"` and matching JP markers exist.
- **Strict Token Safety**: Preserve every `{0}`, `{1}`, `%s`, `%d`, `{playername}`, `<color=...>`, `<b>`, `<i>`, `[FF0000]...[-]` verbatim. Never include `TL Note:` or leftover Japanese kana/kanji.
- **Line Wrapping**: Use `\\n` for dialogue breaks (<= 65 chars/line, <= 3 lines).
"""


def _parallel_web_ai_guide() -> str:
    return """# Parallel Web AI Editing Guide

This workspace is designed for **$0 parallel translation** across multiple Web AI tabs (Gemini, ChatGPT, Claude, Qwen):

1. Open `workpacks/MANIFEST.json` to see all pending batches (`*.prompt.md`).
2. Open 3–6 Web AI chats in parallel and paste/upload one `.prompt.md` file per tab.
   - Each `.prompt.md` already embeds ONLY the relevant character voice profile and glossary subset for that batch.
3. Copy each AI's JSON output block and save it to:
   `responses/<workpack_id>.json` (or `.md` — Mimi automatically extracts fenced ` ```json ` blocks!).
4. Run one-click finish:
   ```powershell
   .\\mimi.bat finish
   ```
   Mimi will run all 7 validation gates, import passing translations, generate targeted repair packs for any `FLAGGED` entries, stage/export clean XUAT `.txt` files, and offer to archive duplicate legacy lines (with full `mimi undo`).
"""


def _autonomous_agent_prompt() -> str:
    return """You are operating inside a Leave-it-to-Mimi translation workspace.
Read `AGENTS.md` and `workpacks/MANIFEST.json`.
For every `OPEN` workpack listed in `workpacks/MANIFEST.json`:
1. Read its `.workpack.json` and `.prompt.md`.
2. Translate all entries following `rules/` and `glossary/`.
3. Save the JSON output to `responses/<workpack_id>.json`.
4. After translating all batches, run `py -3.12 -m mimi import --promote-clean`.
5. If any entries are `FLAGGED`, inspect their validation errors, fix the responses, and re-run `py -3.12 -m mimi import --promote-clean` until 0 errors remain.
6. Report the final counts (imported, reviewed, flagged).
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

    # Export compiled glossary & character voices
    compiled_glossary = {
        "characters": [
            {
                "jp": e.jp,
                "preferred_en": e.preferred_en,
                "avoid": e.avoid,
                "notes": e.notes,
                "source": e.source_ref,
            }
            for e in sorted(glossary.characters.values(), key=lambda x: x.jp)
        ],
        "terms": [
            {
                "kind": e.kind,
                "jp": e.jp,
                "preferred_en": e.preferred_en,
                "avoid": e.avoid,
                "notes": e.notes,
                "source": e.source_ref,
            }
            for e in sorted(glossary.terms.values(), key=lambda x: (x.kind, x.jp))
        ],
        "variants": glossary.variants,
        "honorifics": glossary.honorifics,
    }
    (glossary_dir / "glossary.json").write_text(
        json.dumps(compiled_glossary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    voices_out = [
        {
            "name": v.name,
            "jp_name": v.jp_name,
            "first_person_jp": v.first_person_jp,
            "calls_yuuki": v.calls_yuuki,
            "speech_markers_jp": v.speech_markers_jp,
            "tone": v.tone,
            "tl_guidance": v.tl_guidance,
        }
        for v in sorted(glossary.voices_by_jp.values(), key=lambda x: x.name)
    ]
    (glossary_dir / "character_voices.json").write_text(
        json.dumps({"profiles": voices_out}, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    (prompts_dir / "PARALLEL_WEB_AI_GUIDE.md").write_text(_parallel_web_ai_guide(), encoding="utf-8")
    (prompts_dir / "AUTONOMOUS_AGENT_PROMPT.md").write_text(
        _autonomous_agent_prompt(), encoding="utf-8"
    )

    return {
        "workspace_dir": str(workpack_dir),
        "rules_copied": copied_rules,
        "glossary_characters": len(glossary.characters),
        "glossary_terms": len(glossary.terms),
        "voice_profiles": len(voices_out),
    }
