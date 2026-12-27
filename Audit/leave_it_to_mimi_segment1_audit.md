# Independent Adversarial Code Audit — Leave-it-to-Mimi, Segment 1

**Audit date:** 2026-12-27  
**Requested provenance:** `ImaterialC/Leave-it-to-Mimi`, `main` at `e060246a12004d0da7104e2b89dec75d844b3c4d`  
**Inspected artifact:** uploaded `Leave-it-to-Mimi-main.zip`  
**Archive SHA-256:** `bb3aafaf990b7c64a7b33afac770431ea336330978edee9bf9c32c965cf2961f`

## 1. Scope and provenance limits

All **26/26 requested target files** were present in the uploaded archive and inspected directly. The archive does **not** contain `.git` metadata and does **not** contain `ai-code-slices/`. Consequently:

- The source contents below are verified against the uploaded archive.
- The requested commit SHA and `main` branch identity are treated as user-supplied provenance; they cannot be independently verified from this archive.
- The compact mirror on `ai-slices` could not be compared because it is not included in the supplied artifact.

The audit focused on the named DB, extraction, Kyouka, global-import, configuration, glossary and launcher paths. This is not a claim that every module in the repository is defect-free.

## 2. Executive summary

| Severity | Count | Result |
|---|---:|---|
| P0 | 0 | No confirmed P0 issue in the requested files. |
| P1 | 0 | No confirmed P1 issue in the requested files. |
| P2 | 5 | Five verified defects/risk windows described below. |
| P3 | 0 confirmed | Conditional hardening concerns are listed separately as hypotheses. |

The five verified P2 findings are:

1. `WorkspaceStore.transaction()` does not roll back on `KeyboardInterrupt`/`SystemExit`; a subsequent commit can persist writes from the interrupted transaction.
2. The Kyouka JSON parser accepts a successful response with only 3 of the 17 contract keys, bypassing useful path/hash mismatch checks.
3. Extraction hashes/provenance-checks a pathname before opening it and hashes the schema after parsing it; source replacement can make snapshot metadata describe different bytes from those extracted.
4. Global MasterDB import builds its data caches before fingerprinting the live files; a replacement in between can store a fingerprint for data that was not imported and then incorrectly skip future imports.
5. `mimi.bat` expands `%ERRORLEVEL%` before executing the command inside the parenthesized `if` block, so argument-bearing calls can return a stale exit code.

No confirmed defect was found in the additive isolation-ledger migration, the legacy read-only tolerance, optional extraction preservation, `last_snapshot_id` handling, entry-unit-link preservation, Global MasterDB protected-row exclusions, or the normal canonical assignment/placeholder tamper checks.

---

## 3. VERIFIED IN CODE — findings

### V-01 — Interrupted SQLite transaction is not rolled back for `BaseException`

**Severity:** P2 — transaction atomicity / silent partial persistence  
**File and symbol:** `src/mimi/db/store.py`, `WorkspaceStore.transaction()`  
**Relevant lines:** 197–205; compare `set_meta()` at 207–213.

**Mechanism:** `transaction()` calls `BEGIN IMMEDIATE`, yields the live connection, then catches only `Exception` at line 203. `KeyboardInterrupt` and `SystemExit` inherit directly from `BaseException`, not `Exception`; they bypass the rollback at line 204. The connection remains in an open transaction containing any writes made before cancellation.

**Reproduction performed against the supplied code:**

```python
with store.transaction() as conn:
    conn.execute("INSERT INTO meta(key,value) VALUES('partial_tx','should_rollback')")
    raise KeyboardInterrupt()
# caller catches KeyboardInterrupt and reuses this WorkspaceStore
store.set_meta('next_operation', 'commit')
```

Observed results:

- `store.conn.in_transaction` remained `True` after the interrupt.
- The pending `partial_tx` row was visible on the same connection.
- A second `transaction()` failed with `OperationalError: cannot start a transaction within a transaction`.
- More seriously, `set_meta()` calls `commit()`; a later call persisted the earlier `partial_tx` row as well as the new marker. The interrupted transaction's write therefore escaped rollback and was committed by an unrelated later operation.

**Impact:** A library/long-lived caller that catches cancellation and continues using the same `WorkspaceStore` can commit partial work that the transaction context was supposed to roll back. The ordinary CLI path often closes the store while unwinding, which causes SQLite to roll back on connection close; that reduces exposure but does not make the transaction context correct for reusable callers.

**Recommended correction:** Roll back on `BaseException`, then re-raise:

```python
        except BaseException:
            self._conn.rollback()
            raise
```

Add a regression test that raises `KeyboardInterrupt`, catches it outside the transaction while keeping the store open, performs a later committed operation, and asserts the interrupted write is absent.

### V-02 — Kyouka parser accepts incomplete “strict” 17-key response objects

**Severity:** P2 — fail-open external contract validation  
**Files and symbols:** `src/mimi/extract/kyouka_sync.py`, `_parse_kyouka_json_strict()` and `sync_kyouka_master_db()`; caller `src/mimi/ops/auto_flow.py`.  
**Relevant lines:** parser 94–145; result mapping 348–402; caller guard 319–334. Test contract fixture: `tests/test_kyouka_sync.py:70–91`.

**Mechanism:** `_parse_kyouka_json_strict()` requires only three keys: `schema_version`, `status`, and `updated` (lines 110–119). The other 14 contract keys—`application_version`, `provider`, `db_path`, previous/current truth versions, previous/current SHA-256, adapter schema and contract hash, table count, RSA/AES status, `warnings`, and `error`—are optional. Their values are type-checked only when present. The test fixture defines all 17 keys, but the parser does not enforce their presence. SHA-256-looking fields are also accepted as arbitrary strings; there is no 64-hex validation here.

**Reproduction performed:** Both of these were accepted by `_parse_kyouka_json_strict()`:

```json
{"schema_version":1,"status":"up_to_date","updated":false}
{"schema_version":1,"status":"updated","updated":true}
```

Each accepted payload contains only 3 of the 17 keys.

**Failure scenario:** A truncated or malformed adapter response can still be accepted as a successful sync. In particular, when `db_path` is omitted, `auto_flow.py:319–327` treats the missing path as acceptable (`not kyouka_res.db_path`); when `sha256` is omitted, the byte-mismatch guard at lines 322–334 is skipped entirely. Mimi therefore loses the response metadata that would let it detect that Kyouka updated a different database path or reported a hash inconsistent with Mimi's configured DB. It proceeds using the configured path.

**Recommended correction:** Enforce the complete contract key set, allowing nullable values only where the contract explicitly permits null, and validate every SHA-256 field as exactly 64 hexadecimal characters when populated. Add tests asserting rejection for each missing required key and for malformed digest strings. If backward compatibility requires multiple response versions, branch on an explicit schema/contract version and validate each version's own complete schema rather than silently accepting partial objects.

### V-03 — Extractor snapshot provenance is not bound to the file bytes actually read

**Severity:** P2 — TOCTOU / incorrect source provenance  
**Files and symbols:** `src/mimi/extract/extractor.py`, `extract_derived_db()`; `src/mimi/extract/readonly.py`, `open_readonly_sqlite()`.  
**Relevant lines:** extractor 160–185 and 461–461; readonly opener 62–78 and 87–125; snapshot insert 482–494.

**Mechanism A — derived DB:** `extract_derived_db()` hashes `derived_db_path` at line 167, validates Kyouka provenance against that digest at line 168, and loads provenance at lines 169–174. It only opens the database for extraction at line 185. `open_readonly_sqlite()` validates the pathname and later opens the pathname at lines 94–116; it does not verify that the opened inode/bytes match the earlier digest. `copy_snapshot=True` does not close this gap: the hash/provenance reads still precede the later copy.

If the DB pathname is atomically replaced between the initial hash/provenance check and line 185, the extractor can read database B while recording database A's `db_sha256` and provenance in the snapshot at lines 482–494. Entry rows then belong to B while the snapshot claims A.

**Mechanism B — extraction schema:** The JSON schema is parsed from `schema_path` at line 160 and used to build `table_specs` at lines 161–166. Its SHA-256 is calculated later at line 461, after extraction has traversed the source DB. A schema replacement between those operations can make snapshot provenance record the hash of schema B while extraction behavior was driven by parsed schema A.

**Impact:** A snapshot's provenance can misidentify the exact source DB and/or extraction schema used to produce its entries. Downstream cache/re-run decisions rely on those digests; mismatched source identity weakens change detection and auditability. The issue requires concurrent replacement of an input path during extraction, but the code does not pin the file identity or compare before/after.

**Recommended correction:** Open/copy each source to a private immutable snapshot first, then calculate the digest and run provenance inspection and extraction against that exact snapshot path/file descriptor. For the schema, read raw bytes once, hash those bytes, and parse those same bytes; do not reopen the path later for the recorded digest. Consider checking file identity/size/mtime before and after copying and rejecting drift.

### V-04 — Global MasterDB cache fingerprint can describe different inputs from the imported cache

**Severity:** P2 — TOCTOU / stale cache incorrectly marked current  
**File and symbol:** `src/mimi/extract/global_masterdb.py`, `import_global_masterdb()` and `compute_global_import_fingerprint()`.  
**Relevant lines:** schema read 652–653; EN/JP DB reads 656–666; fingerprint call 668–680; fingerprint implementation 448–480; metadata persistence 1063–1072.

**Mechanism:** The importer parses the extraction schema at lines 652–653 and builds the EN cache by reading the live DB at lines 657–660. It may similarly build the JP cache at lines 664–666. Only after those reads does it hash the current EN DB, JP DB and schema path in `compute_global_import_fingerprint()` at lines 668–680 (implementation lines 463–470). It stores that fingerprint in the same transaction as the imported translations at lines 1063–1072.

**Failure scenario:** The importer reads EN database A/schema A into its in-memory caches. Before the fingerprint is calculated, a process replaces the source pathname and/or schema with B. The import then writes translations derived from A but stores B's file hashes as the import fingerprint. On the next auto-sync, B's hashes match the saved fingerprint; the cache-current check can skip the import even though B's content was never imported. The same race exists with the JP reference cache.

**Impact:** Silent stale translations can be marked “current” for a different Global MasterDB/schema version. Including `extraction_schema_sha256` in the fingerprint is good, but the timing means it may fingerprint different schema bytes from those used to build `table_specs` and caches.

**Recommended correction:** Use immutable source snapshots for EN/JP/schema, derive both cache contents and fingerprints from those exact snapshots, and persist fingerprints only after confirming the snapshot identities used by the importer. A before/after hash check can detect drift but a single pinned copy is stronger.

### V-05 — `mimi.bat` can return the pre-command `%ERRORLEVEL%`

**Severity:** P2 — automation reports failed CLI calls as successful  
**File:** `mimi.bat`  
**Relevant lines:** 7–10.

**Mechanism:** The argument-bearing branch is a parenthesized command block:

```bat
if not "%~1"=="" (
    py -3.12 -P -m mimi %*
    exit /b %ERRORLEVEL%
)
```

In `cmd.exe`, `%...%` expansion for a compound parenthesized block occurs when the block is parsed, before the `py` command runs. Consequently, `%ERRORLEVEL%` on line 9 is expanded to the prior status, not the exit code produced by line 8. Since line 3 runs `chcp ...` successfully in the usual case, a failing Mimi invocation can still exit with code 0. The no-argument branch captures `%ERRORLEVEL%` on a separate line after the Python command and does not have this specific parse-time expansion issue.

**Impact:** CI scripts, batch automation, or callers that rely on `mimi.bat <args>` exit status can interpret a failed operation as successful and continue.

**Runtime limitation:** The archive was audited in a Linux environment without native `cmd.exe`; the conclusion is based on Windows batch parsing semantics and the concrete block structure, not a native Windows execution in this session.

**Recommended correction:** Capture the status after the command outside the block (e.g. `goto` a separate label) or enable delayed expansion and use `!ERRORLEVEL!` after the invocation. Add a Windows CI test that invokes a deliberately failing Mimi command through `mimi.bat` and asserts a non-zero exit code.

---

## 4. HYPOTHESIS / UNVERIFIED — conditional concerns

These are code-observable weaknesses, but exploitability or material impact depends on deployment assumptions that cannot be established from the supplied Mimi-only archive. They are **not** included in the five confirmed P2 findings.

### H-01 — Glossary root symlink rejection is bypassed by resolving the path first

**Conditional severity:** P2 if the no-symlink rule is a security boundary and a lower-trust actor can replace the configured root path; otherwise no demonstrated impact.  
**Files/symbols:** `src/mimi/glossary/staged.py`, `stage_and_activate_glossary()` and `load_active_glossary()`; `src/mimi/glossary/catalog.py`, `read_manifest()` / `_assert_not_symlink()`.  
**Lines:** `staged.py:115–121` and `251–258`; `catalog.py:62–68` and `104–120`.

Both staged entry points call `Path(source_dir).resolve()` before passing the path to `read_manifest()`. `read_manifest()` then calls `_assert_not_symlink()` on the already-resolved target, so the original symlink/reparse-point path is no longer visible to the guard. A symlinked configured root therefore reaches normal tree validation instead of being rejected as a symlink. The code-level bypass is clear; whether this is exploitable depends on whether root-path symlinks are supposed to be prohibited in the actual deployment and who can alter the configured path. Check `lstat()` on the original configured path before resolving it, if root symlinks are meant to be rejected.

### H-02 — Read-only workspace snapshot sidecar selection has a narrow WAL race

**Conditional severity:** P3 (stale read or transient inspection failure under concurrent writers).  
**File/symbol:** `src/mimi/db/readonly_snapshot.py`, `open_workspace_readonly()`.  
**Lines:** 140–160.

The function checks `-wal`/`-journal` with separate `.exists()` and `.stat()` calls, then selects either `mode=ro` or `mode=ro&immutable=1` and opens the DB. A WAL can appear after the sidecar test but before the immutable connection opens; immutable mode may then inspect the main DB without the newly active WAL. Conversely, a sidecar can disappear between `.exists()` and `.stat()`, producing a transient `FileNotFoundError`. No concurrent-writer reproduction was performed. The CLI uses this path for preflight/audit reads, so the likely impact is stale or failed read-only inspection rather than direct data mutation. Consider coordinating with the workspace writer lock or using a stable SQLite read-only transaction strategy that does not choose immutable mode based on a racy pathname probe.

### H-03 — Kyouka executable/path validation is a check-then-execute window; lock inversion cannot be proven here

**Conditional severity:** P2 only if the configured Kyouka root is writable by a lower-trust concurrent actor; otherwise no demonstrated issue.  
**File/symbol:** `src/mimi/extract/kyouka_sync.py`, `sync_kyouka_master_db()`.  
**Lines:** path checks 243–255; subprocess launch 260–285. Caller lock: `src/mimi/ops/auto_flow.py:283–308`.

Mimi `lstat()`-checks the Kyouka root and entrypoint before launching a subprocess, but the process executes the pathname later. An actor able to replace the entrypoint after the check and before `subprocess.run()` could change what is executed. This requires control of a shared writable Kyouka directory and was not reproduced. The in-repository caller acquires the Mimi operation lock before invoking the Kyouka CLI. The Kyouka implementation and its internal lock code are not part of this archive, so a reverse lock order or cross-process deadlock cannot be verified; no lock inversion is asserted as a confirmed defect.

### H-04 — Unit-resolution cache digest detects accidental corruption, not an intentional rewrite

**Conditional severity:** P2 only if the resolved-units cache directory is writable by an untrusted actor and cache contents are within the threat model.  
**File/symbol:** `src/mimi/glossary/units.py`, `ResolvedUnitsSnapshot.from_cache_dict()` and `load_or_build_resolved_snapshot()`.  
**Lines:** 224–293 and 572–609.

A cache hit verifies `snapshot_sha256` against a canonical hash of the cache's own `to_raw_dict()` contents. This detects accidental edits, but it is an unkeyed digest: an actor who can edit the JSON can also alter unit ownership/resolution fields and recompute the digest. The expected glossary and DB SHA values are checked as cache-key metadata, not as an authenticated signature over the resolved content. This is not a demonstrated remote or worker-ledger exploit; it matters only if local cache JSON is considered adversarial input. Protect the cache directory with filesystem permissions or re-resolve it when the local cache is outside the trusted boundary.

---

## 5. Requested stress-test areas — disposition

### DB schema / isolation ledger

**No confirmed issue found.** `src/mimi/db/store.py:15` keeps `SCHEMA_VERSION = "2"`. `WorkspaceStore._migrate_schema()` runs inside the store transaction and calls `ledger_available(conn, install=True)` at lines 51–56 before its other idempotent additive changes. The ledger DDL and marker are separate from the application schema version: `src/mimi/ops/isolation.py:8–43, 46–67` creates `isolation_ledger` and marker version `"1"` only when both are absent; an incomplete/mismatched marker/table/column set raises instead of silently repairing an incompatible ledger. `readonly_snapshot.py:140–163` opens the workspace read-only and calls `ledger_available(conn)` without installing; the fully legacy case (no marker and no table) is tolerated. The targeted legacy install/replay/rollback tests passed.

### Kyouka sync

**UTF-8 handling:** stdout is decoded using strict UTF-8 at `kyouka_sync.py:324–337`; invalid byte sequences go through `_handle_failure()`. stderr intentionally uses replacement decoding for bounded diagnostics. This is not a finding.

**17-key validation:** see V-02. This is the confirmed gap.

**Lock ordering:** `auto_flow.py:290–308` takes the Mimi operation lock before invoking the subprocess. There was no in-repository reverse-order path identified. The external Kyouka lock implementation was not supplied, so cross-repository lock ordering remains unverified (H-03).

**Extraction TOCTOU:** see V-03.

### Extractor optional preservation / snapshot bookkeeping

**No confirmed issue found in these paths.**

- `extractor.py:188–203` marks absent optional tables as preserved and does not treat them as deletion evidence; a missing required table raises `SchemaDriftError`.
- `extractor.py:229–259` handles missing optional columns by preserving prior entries/links; required missing columns fail rather than silently dropping fields.
- `extractor.py:604–619` excludes preserved optional tables/fields from mass `REMOVED` marking while marking genuinely absent, non-preserved active entries as removed.
- `extractor.py:621–645` preserves `entry_unit_links` for active entries in skipped optional tables/columns, deletes stale non-preserved links, then inserts newly extracted links.
- The upsert updates `last_snapshot_id` for rows actually extracted at `extractor.py:580–595`; preserved entries remain associated with their last observed snapshot. This appears consistent with “last seen”, not “latest global snapshot”, semantics.

Regression tests directly cover optional-table preservation and real deletion (`tests/test_kyouka_v3_provenance_and_pks.py:94–168`), optional-column preservation (`:178` onward), and snapshot/link behavior. These targeted tests passed.

### Global MasterDB exclusions / protected rows / fingerprint

**Quality exclusions:** `global_masterdb.py:101–124` explicitly excludes question-mark placeholder values, American-time/timezone strings, required popup newline loss, and crushed extended ellipses. No concrete exclusion defect was established from the supplied schema/config and tests.

**Protected-row preservation:** `global_masterdb.py:910–950` checks protected siblings and divergent current REVIEWED values; stale Global-owned rows are cleared only when `ctx.protected()` is false at lines 1015–1017. Writes call `store.upsert_translation(... allow_overwrite_protected=False)` at lines 1042–1055. No protected-row overwrite defect was found.

**Schema fingerprint:** `extraction_schema_sha256` is included in `compute_global_import_fingerprint()` at lines 448–480. The defect is not omission of this field; it is the ordering race between cache construction and fingerprint calculation (V-04).

### Config / lexicon

**No fail-open lexicon validation defect found.** `config.py:90–128` validates the lexicon structure, schema, exact entry keys, required atom IDs, context scope, duplicate surfaces and the required `heading.union_burst` identifier. `load_lexicon()` at lines 131–138 catches parse/validation errors and returns an empty lexicon with an error, disabling lookup rather than partially loading invalid data. `mimi_lexicon.json` is schema version 1, content revision `2026-12-26.1`; its current SHA-256 is `5b714de221b4d04e3bc14ad7e6af221d51a7d78819de30bd2d6250da7c3c12e8`.

One supplied test expects the old lexicon digest `39212227cfaee42bce01ced1ce7dd6b6b4f168c27e4121ed488b554d7ad26380` (`tests/test_slice3_five_class_safety_and_lexicon.py:104–108`). The current file digest differs, so that digest assertion fails even though the lexicon loads and the other tests in that module pass. This is classified as stale test expectation / test maintenance, not a runtime lexicon fail-open.

### Glossary v4 integrity / untrusted ledger tampering

**No confirmed assignment-ledger tampering bypass found in the normal importer path.** `workpack/importer.py:844–889` requires a local assignment file when `assignments_dir` is supplied, checks path containment/symlink conditions, verifies the receipt's `assignment_sha256` when present, and calls `Assignment.from_local_state(... verify_canonical=True)` with the expected glossary, DB, resolved-unit and binding hashes. `assignment.py:454–474` reconstructs a fresh canonical assignment from the source/speaker/mentions/context and compares masked JP, ledger, unmasked terms, stutter skips and unconfirmed terms. A changed ledger is rejected. The importer places soft validation outcomes into DRAFT rather than treating them as clean REVIEWED (`workpack/importer.py:1163–1175`).

`placeholder.py:525` onward verifies/restores tokens against expected counters and treats hard integrity errors as failures; the standard importer does not use `verify_canonical=False`. The explicit tampering regression tests in `tests/test_pr8c_audit_hardening.py:356–395, 411–529` passed in the targeted run. The conditional unit-cache concern is separated as H-04; it is not evidence that assignment-ledger JSON bypasses the current canonical checks.

`catalog.py` applies duplicate-key, non-finite JSON, file-size and symlink checks; `validator.py` validates the v4 tree's references/relationships. `auto_swap.py`'s safety filters and the current `contexts.py` allowlist were reviewed; no concrete P0–P2 defect was established in those files.

### Launchers / CLI / progress

`mimi.ps1:13–15` propagates `$LASTEXITCODE` for argument-bearing invocation. The concrete exit-status defect is in `mimi.bat` V-05. The inspected `cli.py` branches return non-zero for blocked/import/validation failures where indicated; `progress.py` uses stderr/TTY-aware output and was not found to introduce an additional issue in the reviewed paths.

---

## 6. Test execution and limitations

Tests were run from the uploaded source tree. Results are reported as observed; the full suite did not complete.

| Command / suite | Result |
|---|---|
| `tests/test_slice2a_host_isolation.py tests/test_kyouka_sync.py tests/test_kyouka_v3_provenance_and_pks.py` | **26 passed** |
| `tests/test_slice2a_host_export.py` | **12 passed** |
| `tests/test_slice4_boss_decomposition.py` | **24 passed** |
| `tests/test_slice3_five_class_safety_and_lexicon.py` | **59 passed, 1 failed, 1 skipped** — failure is the stale expected lexicon digest described above. |
| `tests/test_pr8a_audit_hardening.py tests/test_pr8b_audit_hardening.py tests/test_pr8c_audit_hardening.py` | **63 passed, 2 failed** — both failures are `test_balance_patch_recovers_after_dotnet_outage[False/True]`, expected `VERIFIED` but got `STALE`; this exercises `src/mimi/skill/` behavior outside the requested target-file list. |
| `pytest -x -q --tb=short` | **163 passed, 1 skipped**, then stopped at `test_live_worker_clause_persistence_and_commit`; the environment has no .NET host and the failure is `ValueError("NO_DOTNET_HOST")` from `src/mimi/skill/dotnet.py:32`, outside the requested target files. |
| Full `pytest -q` | Reached approximately 30% and hit the 200-second execution limit with failures visible; **incomplete**, so no overall suite verdict is claimed. |

Focused dynamic reproductions were also run for V-01 (including later-commit persistence) and V-02 (incomplete Kyouka response acceptance); both behaved as described.

## 7. Recommended fix order

1. **V-01 first:** change transaction cleanup to catch `BaseException` and add an interrupted-transaction/later-commit regression test.
2. **V-03 and V-04:** pin DB/schema inputs to immutable copies or file descriptors and derive both parsed content and digests from the same bytes.
3. **V-02:** enforce the full Kyouka contract, including required key presence and digest formats; add malformed-success response tests.
4. **V-05:** fix the batch exit-code expansion and add a Windows CI assertion.
5. Decide whether the conditional symlink/cache/sidecar threat models in H-01/H-02/H-04 are in scope; enforce the corresponding filesystem boundary if they are.

**Overall conclusion:** The requested Slice 1 code contains five verified P2 issues, principally around transaction interruption, external contract enforcement, provenance binding and cache fingerprint timing. The requested legacy DB migration and glossary assignment tamper checks are materially stronger than a superficial review might suggest; no P0/P1 issue was substantiated in the supplied target files. The archive does not permit verification against the stated Git commit or the separate `ai-slices` mirror.
