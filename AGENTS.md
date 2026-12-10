# Agent Instructions — Leave it to Mimi

Applies to all local and cloud coding agents (Codex, Antigravity Pro, and other assistants) working in `ImaterialC/Leave-it-to-Mimi`.

## 1. Architecture & Hard Invariants

- **Canonical Spec:** Follow `docs/RFC-0001-mimi-architecture.md`, `docs/CLI_CONTRACT.md`, and `docs/adr/ADR-0001` through `ADR-0010`.
- **Runtime Dependencies:** Keep runtime dependencies 100% Python 3.12 standard library only (`ADR-0010`).
- **Repository Hygiene (CI-Enforced):**
  - Never commit raw Japanese/CJK Unicode literals into source, test, config, or doc files (use `\uXXXX` escapes in synthetic tests).
  - Never commit binary game assets, SQLite/Master DB files (`*.db`, `*.db-*`, `*.sqlite*`), real `PriconneRe-TL` corpus files, screenshots, or private logs into `Leave-it-to-Mimi`.
- **SQLite & Migration Integrity:**
  - Open Master DB inputs strictly read-only (`?mode=ro&immutable=1`, `PRAGMA query_only = ON`) with symlink/reparse and sidecar refusal.
  - Never mutate already-merged SQL migrations (`0001` through `0004`). Any new schema change must be an additive forward migration (`0005+`) with upgrade tests from all prior schema versions and clean `PRAGMA integrity_check` + `PRAGMA foreign_key_check`.
- **PR Gatekeeper Protocol:**
  - Always create and update PRs as **Draft** (`--draft`). Never mark ready for review or merge without independent audit approval (`APPROVED_FOR_MERGE`) and explicit maintainer `GO`.

## 2. Automatic Plan & Report Routing (Two-Repo Boundary)

All plans, walkthroughs, tempering/audit reports, local smoke-test logs, and QA screenshots MUST be delivered to the separate private companion repository **`ImaterialC/Kyouka-Reference`** (local path: `D:\Kyouka-Reference\Mimi\`), never into `Leave-it-to-Mimi`.

### Artifact Paths in `D:\Kyouka-Reference\Mimi\`
- **Implementation / Polish Plans:** `Mimi/plans/YYYY-MM-DD_HHMM_plan_<slug>.md`
- **Execution / Audit / Smoke-Test Reports:** `Mimi/reports/YYYY-MM-DD_HHMM_report_<slug>.md`
- **QA Screenshots:** `Mimi/screenshots/`
- **Delivery Index:** `Mimi/INDEX.md`

### Mandatory Delivery Steps
Whenever you produce a plan, final execution report, or local smoke-test report:
1. Write the Markdown artifact under `D:\Kyouka-Reference\Mimi\plans\` or `D:\Kyouka-Reference\Mimi\reports\` using a clear UTC/local timestamped filename (no raw private secrets or copyrighted dumps).
2. Include exact metadata at the top: timestamp, agent/model, branch, PR/Issue number, base SHA, exact head SHA, CI run ID + status, and concise verification metrics.
3. Add or update the corresponding row in `D:\Kyouka-Reference\Mimi\INDEX.md` (`Date | Kind | Relative Path | Summary`).
4. Run `git add`, `git commit`, and `git push` **strictly inside `D:\Kyouka-Reference`** (separate git repository — never mix with `Leave-it-to-Mimi`).
5. In your chat response, include the exact relative path and pushed commit SHA in `ImaterialC/Kyouka-Reference` so the Lead AI can read it directly via GitHub without manual copy-paste.

### Sandbox Fallback Rule
If your environment blocks writing outside the active worktree or blocks `git push` to `D:\Kyouka-Reference`:
- Do **not** silently skip report delivery and do **not** save the report inside `Leave-it-to-Mimi`.
- Explicitly emit `AUTO_REPORT_BLOCKED_BY_SANDBOX` with the intended `Kyouka-Reference` path and the report summary (or push via connected GitHub tooling if available).

## 3. Standard Verification Gate

Run all checks locally before every push to `ImaterialC/Leave-it-to-Mimi`:

```powershell
py -3.12 scripts/check_repo_hygiene.py
py -3.12 -m ruff check src tests scripts
py -3.12 -m pytest -q
```

Confirm both GitHub Actions matrix jobs (`Validate (ubuntu-latest)` and `Validate (windows-latest)`) pass on the exact pushed head SHA.

## 4. Local Read-Only Inputs (Do Not Modify)

When running real-corpus local smoke tests, always use an isolated scratch workspace outside the repo (e.g. `D:\temp\mimi-smoke-...`) and treat these paths as strictly read-only:
- Master DB: `D:\Kyouka-Asset-Explorer-Beta\master_cdb_derived.db`
- Real `PriconneRe-TL` corpus: `C:\[Gacha]\PriconneRe-TL` (or `D:\PriconneRe-TL` if present)
