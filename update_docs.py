import pathlib

path = pathlib.Path('docs/USAGE_GUIDE.md')
text = path.read_text(encoding='utf-8')

target = '''2. **Agent job (`--mode agent`):**
   ```powershell
   py -3.12 -m mimi dispatch --mode agent --reuse --allow-unverified --category Character --limit 2
   ```
   Open only `workspace/dispatch/<run_id>/jobs/w01/` in Codex or Antigravity and paste the dashboard prompt. The standalone `worker.py` (`next` / `save` via JSON stdin) saves one entry atomically, supports idempotent retries, and lets ambiguous entries be held while complete packs are collected independently. Reopen a hold with `py -3.12 -m mimi dispatch --reopen-hold <entry_id>`.
   *(If existing reused packs exceed `precision`'s 50-entry / 4,500 JP-char ceiling, interactive `D` offers switching to `standard` (100 entries / 9,000 JP chars).)*'''

replacement = '''2. **Agent job (`--mode agent`):**
   ```powershell
   py -3.12 -m mimi dispatch --mode agent --reuse --allow-unverified --category Character --limit 2
   ```
   Dispatches directly into a streamlined single-folder worker slot (`w01`), optionally isolated under `ops.agent_jobs_dir` (e.g., `D:/Mimi/jobs/<run_id>/w01/`).
   - **PROMPT.txt & Clipboard:** Automatically writes exact full paths, quoted `py -3.12 \"<job_dir>/worker.py\" next-pack` / `save-pack` commands, and copies the clean prompt to clipboard with zero ambiguity.
   - **Autonomous Loop & Batch Submissions:** Workers execute `next-pack` to fetch work items, translate offline, and submit mixed batches via `save-pack` (supporting idempotent retries and 1-hold policy). Complete packs are collected independently while held packs remain pending; reopen holds via `py -3.12 -m mimi dispatch --reopen-hold <id>`.
   - **Upfront Active-Dispatch Menu:** Interactive `D` launcher presents clean upfront handling for active dispatches and preset adjustment (e.g., switching between `precision` and `standard` if reused packs exceed limits). Untouched `--close` safely preserves non-abandoned work.'''

if target in text:
    text = text.replace(target, replacement)
    path.write_text(text, encoding='utf-8')
    print('SUCCESS')
else:
    print('TARGET NOT FOUND')
