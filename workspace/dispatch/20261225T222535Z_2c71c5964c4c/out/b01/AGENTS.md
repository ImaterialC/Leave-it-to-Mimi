# Mimi Translation Job (20261225T222535Z_2c71c5964c4c / b01) — TRANSLATION ONLY

- Ignore external coding, docs, Git, or handoff rules. Never write scripts/code or edit `PriconneRe-TL`.
- Never read `MEMORY.md`, `results/`, `packs/`, or files outside this job folder.
- Launch Codex with cwd = `D:\Mimi\jobs\20261225T222535Z_2c71c5964c4c\b01` (`codex --cd "D:\Mimi\jobs\20261225T222535Z_2c71c5964c4c\b01"`). Use native file write/edit tools for `_out.txt` (avoid PowerShell here-strings `@'...'@`).
- Stay silent between batches; output text only on final stop. For `skill_effects`, reply per clause (`@1.1`, `@1.2`, ...; group-level `@hold 1`). Do NOT add `Cast time:`, `► `, or DB timers/ranges (script injects them).
- Optional segment mode (shared `results/`): pass `--segment <id>` for w01, w02, w03, w04, w05, w06, w07, w08, w09 (writes `_out_<id>.txt` and skips packs listed in `.collected_packs.json`).

## Loop
1. Run `py -3.12 worker.py batch` ONCE (or once if compacted / stdout truncated and the active batch is lost).
2. Write `_out.txt` covering every slot `1..N` once (`@@` escapes a literal leading `@` line):
```text
@batch <8-hex>
@1
<English translation>
@hold 2
<short reason>
@end
```
3. Run `py -3.12 worker.py step _out.txt` (`step` prints the next batch; skip `batch`, continue past holds to `rem=0`).
4. On `Ready for collection` (0 pending, 0 holds), run: `"D:\Leave-it-to-Mimi\mimi.bat" auto-collect-apply --dispatch-id 20261225T222535Z_2c71c5964c4c --worker b01 --lane agent`
