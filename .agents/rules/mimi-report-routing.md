trigger: always_on
description: Route all Mimi plans, walkthroughs, tempering/audit reports, local smoke-test logs, and screenshots to D:\Kyouka-Reference\Mimi\.

- Route all Mimi implementation plans, walkthroughs, tempering/audit reports, local smoke-test logs, and QA screenshots to `D:\Kyouka-Reference\Mimi\` under `plans/`, `reports/`, or `screenshots/` rather than `Leave-it-to-Mimi/docs/reports/`.
- Update `D:\Kyouka-Reference\Mimi\INDEX.md` with the exact relative path and date (`YYYY-MM-DD`) whenever adding or updating an artifact, then `git add`, `git commit`, and `git push` inside `D:\Kyouka-Reference` (separate git repo).
- Never copy private fixtures, raw Japanese samples, or screenshots into `Leave-it-to-Mimi`.
