# ADR-0005: Model `COMPILED` as a Derived SQL View

- **Status:** Updated (Rev 2 — Revision-Pinned `v_compiled` Fix)
- **Context:** Overwriting a stored `APPROVED` status with `COMPILED` destroys approval state semantics during recompiles, staging dry-runs, or PR rollbacks. Conversely, joining `v_compiled` only by `(entry_id, source_version_id)` would falsely report a newly re-approved revision (`R1 -> R2`) as compiled.
- **Decision:** Keep `APPROVED` as the terminal human-controlled status on `entry_work`. Pin `revision_id` and `emitted_en_sha256` on `compile_items`, and define `v_compiled` as a derived SQL view joining the latest `OK` `compile_runs` -> `compile_items` against current `COMPLETE` `snapshot_entries` and `entry_work` where:
  - `entries.presence = 'ACTIVE'` AND `entries.compile_policy != 'EXCLUDE'`
  - `entry_work.status = 'APPROVED'`
  - `entry_work.source_version_id = current_snapshot_entry.source_version_id`
  - `entry_work.reviewed_context_sha256 = current_snapshot_entry.context_sha256`
  - `entry_work.selected_revision_id = compile_items.revision_id` (with `validator_verdict = 'PASS'`)
- **Consequences:** Recompiling or rolling back staging output never mutates human approval history, and editing/re-approving a revision immediately clears its compiled status until the new revision is actually emitted.
