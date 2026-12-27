# Segment 5 — Adversarial Code Audit

**Repository:** [`ImaterialC/Leave-it-to-Mimi`](https://github.com/ImaterialC/Leave-it-to-Mimi)  
**Revision reviewed:** `main` at `e060246a12004d0da7104e2b89dec75d844b3c4d`  
**Commit:** [fix(boss_desc): tighten mid-line hyphen parity guard & test indented 323402 continuation (#40)](https://github.com/ImaterialC/Leave-it-to-Mimi/commit/e060246a12004d0da7104e2b89dec75d844b3c4d)  
**Audit type:** static source review of the requested Segment 5 files and relevant same-commit tests/call sites.

## Executive summary

| Severity | Count | Result |
|---|---:|---|
| P0 | 0 | No catastrophic / unconditional blocker found in the reviewed paths. |
| P1 | 1 | A mixed-success isolated export can silently retire a previously published managed file. |
| P2 | 2 | Manual-edit sync/seeding do not consistently use effective newline-stripped keys; target-file writes are not made durable before final commit markers. |
| P3 | 1 | Boss coverage diagnostics do not enforce the `Enemies.txt` literal-only rule and compare cross-file keys less strictly than XUAT lookup semantics. |

**Highest-risk defect:** with `--isolate-defects` and a full apply, a bad entry can cause its old managed file to be classified as an orphan even though the entry is still active. If some other file exports successfully, the all-isolated safety return is bypassed and the old managed file is unlinked. This is a real unpublishing path, not merely an audit/reporting concern.

**Test execution limitation:** I inspected the relevant test sources at the pinned revision, but did not execute the suite or claim a runtime reproduction. Findings below distinguish source-confirmed control flow from unverified operational scenarios.

---

## Finding S5-01 — P1: mixed-success isolation can orphan and delete the last published file for a still-active defective entry

**Affected symbols:** `resolve_corpus_ownership()` / nested `partition()` in `src/mimi/xuat/ownership.py`; `compute_managed_orphans()` and `export_translations()` in `src/mimi/xuat/exporter.py`.

### VERIFIED IN CODE

1. `resolve_corpus_ownership()` builds the full active literal groups. For each group it determines the target path and adds that path to `plan.all_active_target_files` **before** candidate validation and isolation: [`ownership.py#L1066-L1099`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/ownership.py#L1066-L1099).
2. In isolate mode, `partition()` rejects rows with `candidate_error(...)` or rank 6 before winner selection. When every eligible row is rejected it returns an empty list; the caller then `continue`s without creating a routed item for that file: [`ownership.py#L938-L965`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/ownership.py#L938-L965), [`ownership.py#L1093-L1099`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/ownership.py#L1093-L1099).
3. `candidate_error()` can isolate a row for concrete output defects, including wire-echo, TL-note leak, XU003 leak, rich-tag nesting, malformed validation metadata, and codec failures: [`exporter.py#L347-L412`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L347-L412).
4. `compute_managed_orphans()` skips planned paths, but otherwise prunes a managed path when either it is no longer in `all_active_target_files` **or** the current `min_status` is no stricter than the previous export's `min_status`: [`exporter.py#L963-L991`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L963-L991). Therefore, merely retaining the defective row's path in `all_active_target_files` does not protect it when the status threshold is unchanged (the ordinary `REVIEWED` → `REVIEWED` case satisfies `cur_min_rank <= prev_min_rank`).
5. The `all_isolated` early return is only taken when `not total_entries and issues`: [`exporter.py#L1112-L1117`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1112-L1117). A valid translation in another file makes `total_entries > 0`, so this guard does not run in a mixed-success apply.
6. The later protected-path calculation explicitly excludes paths already placed in `removed_managed_paths`; consequently it cannot block this orphan: [`exporter.py#L1241-L1246`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1241-L1246).
7. The orphan is backed up and added to the write-ahead manifest, then actually unlinked from the translation tree: [`exporter.py#L1383-L1415`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1383-L1415), [`exporter.py#L1437-L1448`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1437-L1448). Its `managed_files` row is deleted in the export transaction: [`exporter.py#L1525-L1526`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1525-L1526).

### HYPOTHESIS / UNVERIFIED — concrete reproduction to run

1. Export a valid translation for entry A to a managed file containing A's last-known-good line, with `min_status="REVIEWED"`.
2. Leave A active and with a current eligible translation, but make its candidate fail an isolate-mode output guard (for example, an XU003/TL-note/wire-echo/codec defect).
3. Have an unrelated entry B in a different destination remain valid and exportable.
4. Run full `export_translations(..., isolate_defects=True, apply_to_tl=True, min_status="REVIEWED")`.

Expected from the code path: A is isolated, its prior file gets no new plan, B makes the run mixed-success rather than all-isolated, the unchanged status threshold allows the orphan predicate to select A's prior file, and the protected check excludes it because it is already an orphan. The previous file is then removed. This exact two-destination singleton scenario was not dynamically run during this audit.

### Impact and recommended fix

This can commit a partial-success export that silently removes a previously published, valid translation because the *new candidate* is defective. The write-ahead backup makes rollback possible, but does not prevent the unpublish from being committed.

**Fix:** track active destinations with unresolved isolated candidates separately from ordinary orphan candidates. Any managed path containing an isolated active candidate should be retained or cause apply to block, regardless of `min_status`. Do not rely on `all_active_target_files` alone; the existing orphan predicate can still prune an active path. Add a regression test with (a) a previously managed, single-entry file whose only current candidate is isolated and (b) a separate healthy file that exports successfully. Assert the prior file bytes and `managed_files` row remain unchanged, or that the whole apply is blocked.

**Existing coverage gap:** `test_export_all_isolated_returns_before_orphan_planning` in `tests/test_slice2a_host_export.py` covers the all-isolated case only. `test_partial_export_and_exact_undo` in `tests/test_slice2a_host_isolation.py` exercises partial success/undo but does not establish that a previously managed one-entry destination containing the only isolated candidate is retained while another destination succeeds.

---

## Finding S5-02 — P2: effective newline-stripped keys are not used by manual-edit sync or corpus seeding

**Affected symbols:** `sync_manual_edits()` in `src/mimi/xuat/indexer.py`; `seed_from_corpus()` in `src/mimi/xuat/seeder.py`; `effective_lhs()` / `effective_ksha()` in `src/mimi/xuat/lookup_forms.py`.

### VERIFIED IN CODE

1. The default `NewlineStripConfig` has LHS stripping enabled for `unit_data.comment`, `equipment_data.description`, `unique_equipment_data.description`, and `ex_equipment_data.description`: [`config.py#L143-L148`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/config.py#L143-L148), [`config.py#L222-L242`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/config.py#L222-L242).
2. Export applies `strip_lhs_newlines()` to the emitted key when the item's source fields are covered by the active strip policy: [`exporter.py#L668-L674`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L668-L674).
3. The shared lookup helper already models this policy correctly: `effective_lhs()` strips the key for configured fields, and `effective_ksha()` hashes that effective key when it differs from the original: [`lookup_forms.py#L106-L117`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/lookup_forms.py#L106-L117).
4. `sync_manual_edits()` has no `newline_strip` argument. It builds `entry_lookup` only under the original `key_collapsed_sha` (or hash of unmodified `decoded_jp`): [`indexer.py#L316-L325`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/indexer.py#L316-L325), [`indexer.py#L378-L393`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/indexer.py#L378-L393).
5. While reading the edited managed file, it hashes the key as it appears in the emitted XUAT line and blocks the file as `UNKNOWN_MANAGED_KEY` when that hash is absent from `entry_lookup`: [`indexer.py#L453-L490`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/indexer.py#L453-L490).
6. `seed_from_corpus()` similarly indexes unmanaged corpus rows by source exact/collapsed forms, then compares only `compute_four_forms(decoded_jp)` for active DB entries; it does not add the effective newline-stripped alias: [`seeder.py#L90-L113`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/seeder.py#L90-L113), [`seeder.py#L168-L177`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/seeder.py#L168-L177).

### HYPOTHESIS / UNVERIFIED — concrete reproduction to run

Create an active `unit_data.comment` source whose decoded Japanese key contains a paragraph break, e.g. `"甲\n\n乙"`. With the default LHS policy, export writes `"甲乙"` as the key. `perform_internal_trimming()` intentionally preserves double-newline paragraph breaks, so the hash of the raw DB key is not the hash of `"甲乙"`. After manually editing the English RHS in the managed file, `sync_manual_edits()` computes the emitted-key hash and cannot find the source entry; the file is blocked as `UNKNOWN_MANAGED_KEY`, and the human edit is not imported.

Likewise, an unmanaged legacy line whose LHS is already in the stripped form can fail to seed the source row with embedded double-newline breaks. These are source-level consequences; no database fixture was executed here.

### Impact and recommended fix

This breaks valid manual-edit round trips and can silently exclude otherwise usable corpus matches from seeding for the default newline-stripped fields. It is not the same as a source-drift issue; it is a key-normalization mismatch between export and consumers.

**Fix:** pass the active `NewlineStripConfig` through `sync_manual_edits()` and `seed_from_corpus()`, or centralize effective-key alias generation so these consumers index both raw and effective four-forms consistently. Preserve ambiguity checks when multiple DB entries map to one effective hash. Add regression fixtures with both single-newline and double-newline source keys; the double-newline case is essential because XUAT's four-form trimming preserves paragraph boundaries.

---

## Finding S5-03 — P2: target-file mutations are not fsynced before DB/final-manifest commit

**Affected symbols:** `_durable_write_bytes()` / `_atomic_write_bytes()` and `_execute_undo_actions()` in `src/mimi/xuat/archiver.py`; managed writes and final commit sequencing in `src/mimi/xuat/exporter.py`.

### VERIFIED IN CODE

1. `_durable_write_bytes()` writes a temporary file, flushes and `fsync()`s its file descriptor, replaces the destination, and attempts a parent-directory fsync on POSIX. `_atomic_write_json()` uses this durable helper: [`archiver.py#L121-L151`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/archiver.py#L121-L151), [`archiver.py#L165-L169`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/archiver.py#L165-L169). `_fsync_dir()` deliberately returns immediately on Windows (`os.name == "nt"`), so the directory-entry durability barrier is POSIX-only in this implementation.
2. The actual managed destination writes in `export_translations()` use `tmp.write_bytes(...)` followed by `os.replace(...)`, without an explicit file fsync or parent-directory fsync: [`exporter.py#L1414-L1434`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1414-L1434).
3. `_atomic_write_bytes()` also writes and replaces without fsync: [`archiver.py#L154-L162`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/archiver.py#L154-L162). It is used by duplicate retirement (`execute_planned_retirement()`) and by undo/recovery restoration (`_execute_undo_actions()`): [`archiver.py#L560-L612`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/archiver.py#L560-L612), [`archiver.py#L862-L938`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/archiver.py#L862-L938).
4. Export commits the `archive_runs` and `managed_files` database updates, then writes the durable `COMMITTED` manifest: [`exporter.py#L1496-L1539`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L1496-L1539).
5. Full undo durably writes `UNDO_IN_PROGRESS` before file mutations, then runs file actions, commits DB rollback, and durably writes `UNDONE`: [`archiver.py#L1406-L1442`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/archiver.py#L1406-L1442).

The requested write-ahead ordering is therefore present for **backup bytes and manifests**: backup writes use `_durable_write_bytes()` before the `IN_PROGRESS` manifest, and `UNDO_IN_PROGRESS` precedes undo mutations. The gap is the durability of the destination mutations themselves, not the ordering of the journal marker.

### HYPOTHESIS / UNVERIFIED — power-loss scenario

A sudden system crash or power loss after destination `os.replace()`/`unlink()` but after the SQLite transaction and final manifest have reached durable storage could leave the manifest in `COMMITTED` or `UNDONE` while one or more destination directory entries or file contents have not reached stable storage. On restart, the final manifest may no longer be considered pending, so automatic recovery may not replay the file mutation even though the database records the new/undone SHA.

This is a durability-window inference from the missing fsyncs, **not a demonstrated power-cut reproduction**. Filesystem, OS, mount, and storage-controller behavior affect the exact manifestation. The process-exception tests do not test this class of failure.

### Impact and recommended fix

The current tests establish recoverability from injected Python-level failures, but do not establish power-loss durability. On POSIX, sync each temporary target file before replace and its parent directory after replace/unlink; perform the same durability step for restoration writes before committing the undo DB transaction and final `UNDONE` marker. On Windows, explicitly document the weaker guarantee or implement an appropriate directory/file flush strategy. Keep the write-ahead manifest durable before the first mutation.

---

## Finding S5-04 — P3: Boss coverage diagnostics do not fail the literal-only Enemies contract

**Affected symbols:** `_parse_xuat_file_inventory()` and `audit_boss_coverage()` in `src/mimi/audit/boss_coverage.py`; regex handling in `audit_priconnere_tl()`.

### VERIFIED IN CODE

1. The source contract says `0_MasterDB/Enemies.txt` is strictly literal-only, and the pattern layer prevents curated patterns from targeting enemy-only tables: [`patterns.py#L58-L91`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/patterns.py#L58-L91). The exporter also raises if a non-literal item reaches `Enemies.txt`: [`exporter.py#L543-L547`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/xuat/exporter.py#L543-L547).
2. The boss coverage inventory counts regex rules and exposes the count/preview: [`boss_coverage.py#L65-L108`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/boss_coverage.py#L65-L108).
3. However, `regex_retirement_ready` does not require `0_MasterDB/Enemies.txt` to have zero regex rules or zero malformed lines; it checks coverage, unmapped enemy templates, untranslated Shadows, and JP source lengths only: [`boss_coverage.py#L258-L297`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/boss_coverage.py#L258-L297).
4. The general auditor's regex branch compiles/records regexes and checks capture bounds, but does not emit an error simply because the path is `0_MasterDB/Enemies.txt`: [`auditor.py#L228-L260`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/auditor.py#L228-L260).
5. The boss coverage cross-file conflict calculation compares exact decoded-key strings from its file inventory, rather than the XUAT four-form collapsed keys: [`boss_coverage.py#L78-L97`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/boss_coverage.py#L78-L97), [`boss_coverage.py#L213-L236`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/boss_coverage.py#L213-L236). The general audit does separately detect four-form whitespace collisions in its full-tree pass: [`auditor.py#L378-L380`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/auditor.py#L378-L380), [`auditor.py#L423-L475`](https://github.com/ImaterialC/Leave-it-to-Mimi/blob/e060246a12004d0da7104e2b89dec75d844b3c4d/src/mimi/audit/auditor.py#L423-L475). Thus the cross-file undercount is specific to this report, not proof that every audit path misses the collision.

### HYPOTHESIS / UNVERIFIED — concrete reproduction to run

Put a syntactically valid regex translation line in `0_MasterDB/Enemies.txt` while keeping the boss-coverage prerequisites satisfied. The inventory should report `regex_rules > 0`, but the current `regex_retirement_ready` expression can still evaluate true. Separately, create two cross-file keys that differ textually but have the same XUAT four-form hash (for example, a single embedded newline versus no newline); the boss coverage cross-file exact-string intersection will not count them as shared, while the main auditor's four-form pass should flag the collision if both lines are in active, unscoped files. These exact fixture combinations were not run.

### Impact and recommended fix

This is a diagnostic false-negative, not a path for the exporter to generate regex into `Enemies.txt`: the writer-side guard is present. It can nevertheless leave an invalid hand-edited/pre-existing Enemies regex unclassified as a contract error, and can understate the boss-specific cross-file conflict count.

**Fix:** in the general auditor, emit a dedicated error whenever a regex rule is found in `ENEMIES_REL_PATH`; add zero Enemies regex / malformed-line requirements to the boss readiness predicate. Canonicalize cross-file inventory keys with `compute_four_forms(key).trimmed_collapsed_sha` and retain the original text for report display. Add a readiness regression test with an Enemies regex and a four-form alias collision test.

---

## Stress-test matrix: requested areas

| Requested area | Review result | Evidence / qualification |
|---|---|---|
| Defective partitioning before winner selection | **Pass, with P1 follow-on defect** | `partition()` validates/isolates before choosing best-rank winners (`ownership.py#L938-L965`). However, the destination is marked active before partitioning, and the unplanned old file can still be orphaned in mixed-success apply (S5-01). |
| Pre-orphan `all_isolated` early return | **Pass for all-isolated case** | Early return precedes `compute_managed_orphans()` (`exporter.py#L1112-L1117`). `test_export_all_isolated_returns_before_orphan_planning` checks the guard and that no archive run is created. It does not protect mixed-success runs (S5-01). |
| Protected single-entry retirement | **Fail in mixed-success isolate case** | A rejected singleton's old path is put in `removed_managed_paths`; the later protected set excludes already removed paths (`exporter.py#L1241-L1246`). S5-01. |
| `--reconcile-missing`, `prev_existed=false` metadata-only orphan | **Pass in reviewed code/tests** | Manifest stores `prev_existed`, `prev_updated_at`, previous SHA/metadata without a file backup when the file is already missing (`exporter.py#L1383-L1408`). Undo plans metadata-only state without requiring a backup and rejects a reappeared destination unless forced (`archiver.py#L784-L818`). |
| Restore of `prev_updated_at` | **Pass in reviewed code/tests** | `_apply_undo_db_updates()` restores `updated_at` from `prev_updated_at` for removed managed files (`archiver.py#L1023-L1047`). `test_export_reconcile_missing_prev_existed_false_and_undo` checks exact timestamp restoration; `test_reconcile_missing_preserves_managed_files_row_on_undo_and_recover` checks metadata restoration for a recreated managed file. |
| `_durable_write_bytes` before `IN_PROGRESS` | **Pass for backup/journal ordering** | Durable backup writes precede manifest flush (`exporter.py#L1313-L1415`); `_atomic_write_json()` uses `_durable_write_bytes()` (`archiver.py#L165-L169`). `test_export_undo_byte_parity_and_durable_backup_order` checks backup-before-manifest sequencing. |
| `_durable_write_bytes` before `UNDO_IN_PROGRESS` | **Pass** | `undo_run()` writes `UNDO_IN_PROGRESS` before `_execute_undo_actions()` (`archiver.py#L1421-L1429`); manifest JSON is written through durable helper. |
| Target-file fsync before final commit markers | **Gap** | Managed file output and undo target bytes use non-fsync write/replace helpers (S5-03). |
| Crash-resumable undo idempotence | **Pass for injected process failures / DB-manifest window** | `_plan_undo_actions()` supports already-restored no-ops and metadata-only states (`archiver.py#L749-L859`); undo and recovery retry DB changes only while run status is ACTIVE and finalize manifests idempotently (`archiver.py#L950-L1049`, `#L1051-L1168`, `#L1406-L1442`). Tests `test_crash_resumable_full_undo_and_recover` and `test_crash_between_undo_db_commit_and_manifest_flip_is_idempotent` cover these paths. This does not establish power-loss durability (S5-03). |
| `boss_desc._content_matches()` parity guard | **Pass on reviewed PR #40 change** | It normalizes permitted punctuation and line-initial bullet forms while preserving mid-line hyphens (`boss_desc.py#L273-L297`); `test_boss_323402_indented_bracket_continuation_and_mid_hyphen_parity` explicitly rejects `Phase 1 - Enrage` becoming `Phase 1 ► Enrage`. |
| Indented bracket continuation / 323402 | **Pass on reviewed case** | The formatter joins an indented standalone bracket line into the prior bullet when in bullet context, while leaving column-zero header as a separate heading (`boss_desc.py#L336-L349`). The test asserts `[Return of the Rose]` inline and as a standalone header, and checks idempotence (`test_slice4_boss_decomposition.py#L365-L379`). |
| `format_boss_description_checked()` fail-closed | **Pass** | Invalid/empty text or failed parity returns `None`; wrapper `format_boss_description_en()` preserves the original legacy text on failure rather than certifying the fallback (`boss_desc.py#L321-L329`, `#L514-L523`). |
| `parse_boss_context()` duplicate-key rejection | **Pass** | JSON object-pairs hook rejects duplicate keys and malformed JSON returns `{}` (`boss_desc.py#L116-L131`). Test checks duplicate field rejection (`test_slice4_boss_decomposition.py#L294-L299`). |
| Enemy-only skill strict boolean | **Pass** | All inspected consumers use `ctx.get("is_enemy_only_skill") is True` (`boss_desc.py#L134-L144`; `patterns.py#L248-L257`; `boss_coverage.py#L163-L168`). Tests reject integer `1` and string `"true"`. |
| `boss_lengths()` UTF-16 and JP-only 2000 limit | **Pass** | UTF-16 code-unit count is `len(text.encode("utf-16-le")) // 2`; only `jp_utf16` drives `source_over_limit` (`boss_desc.py#L38-L59`). Tests cover 1999/2000/2001, non-BMP pairs, and EN length 5000 remaining informational (`test_slice4_boss_decomposition.py#L311-L327`). |
| Curated `.NET` regex preflight narrowed | **Pass / fail-closed** | Dynamic patterns are constrained to anchored single numeric capture/fixed context (`patterns.py#L260-L278`); preflight rejects enemy scopes, partial/out-of-scope/protected matches, and requires .NET verification with a probe (`patterns.py#L280-L397`). |
| `ENEMY_LITERAL_ONLY_TABLES` and Enemies writer contract | **Pass for generated output** | Enemy tables are centrally listed and aliased by ownership (`patterns.py#L58-L91`, `ownership.py#L28-L35`); exporter raises on non-literal `Enemies.txt` items (`exporter.py#L543-L547`). Diagnostic enforcement remains incomplete (S5-04). |
| `pattern_specificity_key()` | **Pass on inspected test** | Sorts more fixed-literal patterns ahead of patterns with unescaped dots; `test_pattern_specificity_penalizes_unescaped_dot` asserts the escaped-dot rule sorts first (`patterns.py#L94-L103`; `tests/test_pr8c_audit_hardening.py#L623-L626`). |
| Uppercase `%3D` codec round-trip / collision handling | **Pass in reviewed code** | Literal and regex encoders reject ambiguous literal uppercase `%3D`, encode equals safely, and round-trip parse (`codec.py#L296-L330`, `#L352-L435`). Decoder recognizes uppercase `%3D` while lowercase `%3d` stays literal (`codec.py#L181-L188`, `#L236-L293`). Export has an `ENEMY_LITERAL_COLLISION` guard for a collision involving the Enemies destination (`exporter.py#L750-L755`). |
| Indexer / lookup / seeder assumptions | **P2 finding** | Effective LHS aliases exist but sync/seeder consume only raw hashes (S5-02). |
| Simulator coverage | **No additional finding** | Reviewed simulator explicitly marks unsupported ZIP inputs as skipped/incomplete rather than silently claiming complete simulation. Treat its result as partial whenever its skipped-file/coverage indicator is set. |
| Runner pipeline / backends | **No additional P1/P2 found** | `run_full_pipeline()` and `run_finish_pipeline()` preserve import completeness/flag gates before export and pass the configured newline policy to export; seeding's missing policy propagation is part of S5-02. |
| RHS scanner / audit reporter | **No additional P1/P2 found** | Reviewed scanner guards and reporter formatting did not expose a separate high-impact failure beyond S5-04. |

---

## Tests inspected (not executed)

The following same-revision test sources were inspected for the targeted behaviors:

- `tests/test_slice2a_host_export.py` — all-isolated early return, isolation, partial export, undo and reconcile-missing cases.
- `tests/test_slice2a_host_isolation.py` — mixed export/undo and isolation cases.
- `tests/test_slice3_five_class_safety_and_lexicon.py` — strict structured-safety/lexicon coverage.
- `tests/test_slice4_boss_decomposition.py` — context duplicate keys, strict boolean, UTF-16 boundaries, formatter fail-closed behavior, and 323402 continuations.
- `tests/test_pr8c_audit_hardening.py` — crash-resumable undo, DB/manifest recovery ordering, reconciliation, pattern specificity and Enemies codec isolation.
- `tests/test_post_pr9_stability_and_wire.py` — fsync-before-replace behavior for durable manifest writes.
- `tests/test_boss_desc_alignment.py` and `tests/test_pr5a_bossdesc_formatter.py` — boss routing, formatter parity and related export alignment.
- `tests/test_export_routing_and_indexing.py`, `tests/test_xuat_codec_and_forms.py`, and `tests/test_runner_pipeline.py` — routing/index/codec/pipeline regression surfaces.

**Important:** reading these tests is not equivalent to running them. No passing test count is asserted in this report. The P1 mixed-success singleton case, P2 effective-key sync/seeding case, P2 power-loss durability case, and P3 Enemies diagnostic case need new focused fixtures or runtime validation.

---

## Files reviewed

All requested Segment 5 source files were fetched and inspected at the pinned commit:

- `src/mimi/xuat/archiver.py`
- `src/mimi/xuat/boss_desc.py`
- `src/mimi/xuat/codec.py`
- `src/mimi/xuat/exporter.py`
- `src/mimi/xuat/indexer.py`
- `src/mimi/xuat/lookup_forms.py`
- `src/mimi/xuat/ownership.py`
- `src/mimi/xuat/patterns.py`
- `src/mimi/xuat/rhs_scanner.py`
- `src/mimi/xuat/seeder.py`
- `src/mimi/xuat/simulator.py`
- `src/mimi/audit/auditor.py`
- `src/mimi/audit/boss_coverage.py`
- `src/mimi/audit/reporter.py`
- `src/mimi/runner/backends.py`
- `src/mimi/runner/pipeline.py`

The report also references `config.py` and same-commit tests where needed to verify defaults and call-site/test contracts; these were supporting context, not substitutions for the requested source files.

---

## Final assessment

The PR #40 boss-description changes examined here are internally guarded: formatter parity, indented continuation handling, duplicate context-key rejection, strict enemy-only booleans, and UTF-16 JP source limits are all represented in code and focused tests. The Slice 3/4 pattern and codec hardening also appears conservative and fail-closed in the inspected paths.

The release-blocking concern is **S5-01**: partial-success isolation currently does not guarantee retention of an old managed destination whose only active candidate was rejected. Fix that orphan/protection interaction before relying on `--isolate-defects` for production full-tree apply. S5-02 should be fixed to restore the key-normalization round trip; S5-03 should be addressed or its power-loss durability limitation stated explicitly; S5-04 is an audit/report completeness improvement.
