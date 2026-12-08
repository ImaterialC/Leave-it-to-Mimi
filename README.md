# Leave it to Mimi (`mimi`)

Standalone, deterministic Python 3.12 localization pipeline for *Princess Connect! Re:Dive* (JP) Master Database translation, bridging `Kyouka-Asset-Explorer-Beta` and `PriconneRe-TL`.

## Core Principles
- **Deterministic Python owns structure:** read-only Master DB extraction, stable `entry_id`s, relational grouping, Delta diffing, SQLite State DB, 7-Gate JSON validation, XUAT escaping, and 4-class global key-space collision blocking.
- **LLMs own language only:** zero paid API spend (`$0`), operating through official web/app interfaces (Gemini Pro primary translation, ChatGPT primary QA, Qwen targeted edge-case escalation) via strict JSON batch contracts.
- **Hard ecosystem boundaries:**
  - `Kyouka-Asset-Explorer-Beta` remains permanently read-only and invokes Mimi via CLI subprocess (`py -3.12 -m mimi --json ...`).
  - `Misora-Editor` owns `.unity3d` story bundles (out of scope for Mimi).
  - `PriconneRe-TL` receives strictly `APPROVED`, collision-free XUAT `.txt` outputs via human Pull Requests.

## Architecture & Governance
- **Master Synthesis RFC:** [`docs/RFC-0001-mimi-architecture.md`](docs/RFC-0001-mimi-architecture.md)
- **Architecture Decision Records:** [`docs/adr/README.md`](docs/adr/README.md) (`ADR-0001` through `ADR-0010`)
- **Upstream Reuse Provenance:** [`VENDOR.md`](VENDOR.md)
- **Pre-RFC Multi-AI Census Plans:** [`DraftPlan/`](DraftPlan/)

## Multi-AI Development & Review Roles
- **Neon:** Architecture planning & browser-assisted research/orchestration.
- **GPT:** Unbiased code & contract critic (reviews via GitHub Issues and PR comments).
- **Qwen:** Codec/linguistic edge-case reviewer (offline/chat review packs).
- **Google Antigravity:** Scoped local code execution inside isolated Git worktrees on Windows 64-bit (`Python 3.12`).

## Repository Hygiene Policy
Zero binary game assets (`.db`, `.sqlite*`, `.cdb`, `.unity3d`, `.sig`, `.exe`, `.dll`) and zero copyrighted Japanese dialogue literals may ever be committed to this repository. Runtime workspaces (`workspace/`) are gitignored; public CI tests use pure-Python synthetic fixtures with ASCII `\uXXXX` escapes only.
