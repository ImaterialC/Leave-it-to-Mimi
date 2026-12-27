# Segment 3 — Independent Adversarial Code Audit

**Repository:** `ImaterialC/Leave-it-to-Mimi`  
**Requested base:** `main` @ `e060246a12004d0da7104e2b89dec75d844b3c4d`  
**Supplied archive marker:** `0f453a8df6e50a754b4309f7f4c7b41fbdbfaa10`  
**Scope:** `src/mimi/ops/{protocol,agent_job,auto_flow,collector,dashboard,health,isolation,manifest,rescue,reset,retry_isolated,wizard,capacity,github,zip_bundle}.py`  
**Supplementary downstream file inspected:** `src/mimi/workpack/importer.py`.

## Executive summary

**Two verified high-priority findings; no P0 finding established.**

| ID | Severity | Area | Summary |
|---|---|---|---|
| S3-01 | **P1** | Worker v2 / host / importer | Frozen-window duplicate-collapse evidence is omitted from the v2 receipt. The agent host path does not recompute the window check, and the importer falls back to a weaker whole-pack threshold. A reproduced tampering scenario converts 12 worker-isolated slots into 20 apparently ordinary translations, with zero host isolates and zero importer collapse flags. |
| S3-02 | **P1** | Reset path confinement | `reset --scope jobs` trusts an unvalidated dispatch manifest's `agent_jobs_dir`, then treats the dispatch child name as proof that a same-named external directory is a Mimi job run. Reproduction recursively deleted an unrelated directory outside the configured jobs root. |

P1 is assigned because both defects can cause integrity-impacting or destructive outcomes through supported workflows. S3-01 requires a writable/tampered worker result directory (or compromised agent); S3-02 requires an untrusted or malformed local dispatch manifest. Neither is shown to be remotely exploitable from an unauthenticated network actor.

## Revision and source provenance

The ZIP central-directory comment identifies `0f453a8...`, not the requested `e060246...`. GitHub commit comparison confirmed the archive marker is two commits ahead of the requested base. Intervening changes are confined to `.gitignore`, `FETCH_HEAD`, snapshot/prehash/report/workspace artifacts; none of the 15 requested source files changed. The audited target source files can therefore be attributed to the requested base revision, while the archive as a whole is a two-commit-later snapshot.

All 15 requested source files were present and inspected directly. `importer.py` was additionally inspected to trace host receipts through final import.

---

## Findings — VERIFIED IN CODE

### S3-01 — P1: Worker-v2 frozen-window collapse isolation is lost at the host boundary

**Affected files and symbols**

- `src/mimi/ops/protocol.py::_evaluate_window` — lines 2930–2984.
- `src/mimi/ops/protocol.py::_step_v2` — lines 3044–3079.
- `src/mimi/ops/agent_job.py::observe` / candidate construction — lines 388–439.
- `src/mimi/ops/collector.py::inventory` — lines 292–322.
- `src/mimi/workpack/importer.py` response parsing — lines 397–447; collapse evaluation — lines 1010–1020; validation/promotion — lines 1131–1177.
- `src/mimi/ops/auto_flow.py::auto_collect_apply` / `_collect_apply_locked` — lines 1179–1191 and 1230–1239.

**Failure mechanism**

1. The worker detects duplicate collapse over the *frozen active window*. `_evaluate_window` builds `pairs` and per-workpack groups, calls `detect_batch_collapse(pairs)` and checks each pack group (protocol.py:2946–2949). Implicated slots are converted to `SUSPECT_DUPLICATE_COLLAPSE` isolation records (2970–2977).
2. `_step_v2` persists the `collapse` result in the `pending_batch` intent before checkpoint publication (3044–3047). When creating the completed receipt, it explicitly removes `collapse`, along with `verdicts`, `aliases`, and `slots` (3079).
3. The host observer scans and validates checkpoints individually. Its v2 reply includes `protocol_version=2`, `isolated`, and `translations`, but it does not include `window_collapse` or frozen window membership (agent_job.py:427–434). `scan_job(..., host=True)` enforces per-checkpoint validation; it does not reconstruct the cross-checkpoint collapse decision.
4. `collector.inventory` validates v2 binding, disposition shape, and exact disjoint/exhaustive representative-slot coverage (collector.py:301–322). It does not recompute `detect_batch_collapse` over worker windows or require authenticated window metadata.
5. The importer only populates its `windows` map if the incoming response contains `window_collapse` (importer.py:446–447). That field is not emitted by the v2 agent observer. Consequently, the importer takes the `else` branch and evaluates `detect_batch_collapse(reps.values())` over the whole pack (1015–1020), not over the frozen worker window(s).
6. These checks are not equivalent. The worker can flag three equal answers in a five-slot window; the importer whole-pack detector can accept those same three answers when diluted by a larger pack. If no other validator rejects the text, the importer follows the clean path and stores it as `REVIEWED` when `promote_clean=True` (1131–1177). `auto_collect_apply` calls `collector.collect(..., promote_clean=True)` (auto_flow.py:1230–1239).

**Reproduction performed**

- Created a v2 agent job with 20 unique Japanese entries, producing four frozen windows of five entries each.
- In each window, the first three answers were identical to one another, with a different repeated answer in each window.
- The worker emitted `#1`, `#2`, `#3: Suspected duplicate collapse` in each window: **12 of 20 slots isolated**.
- Changed those 12 result checkpoints to individually valid ordinary `en` checkpoint dispositions, preserving entry bindings and identity fields.
- `agent_job.observe` returned a ready candidate with **20 translations and 0 isolated**.
- The exact importer whole-pack fallback, `detect_batch_collapse(reps)`, flagged **0** entries because each duplicate group was only 3 of 20 pack representatives.

Observed summary:

```text
window sizes: [5, 5, 5, 5]
worker detected collapsed answers (stderr per window): [3, 3, 3, 3]
checkpoint dispositions forged to en: 12
host candidates ready: ['window_collapse_bypass'] host translations: 20 isolated: 0
importer fallback flags: 0
```

This establishes the host and importer decision mismatch. The reproduction did not run a full live DB commit of these fabricated translations; the subsequent REVIEWED branch and `promote_clean=True` caller were verified directly in code. Another independent translation validator can still reject an individual string, but it does not restore the missing frozen-window check.

**Related truncated-attempt fail-closed gap**

`protocol.validate_isolation` permits `truncated=True` without proving that the excerpt matches the full prior-attempt hash (protocol.py:1392–1400), which is expected when the full attempt is not carried. The importer explicitly refuses collapse verification if a relevant prior attempt is truncated, but only inside the `pack.wp_id in windows` branch (importer.py:1015–1018). Because v2 agent replies omit `window_collapse`, that fail-closed branch is not reached. This is a verified control-flow gap; no separate corruption reproduction based only on truncation was established.

**Why this is not a protocol-replay defect**

The worker's local `pending_batch` replay protocol is substantially stronger: it freezes verdicts and expected checkpoint hashes in the intent, writes the intent before result files, verifies checkpoint hashes, and clears the intent only after verification. The defect is that the host fails to preserve or revalidate the *semantic window-level decision* when reading the resulting checkpoints.

**Recommended correction**

- Make the host authoritative for collapse detection: reconstruct exact frozen-window membership from host-owned immutable assignment/segment data, then recompute collapse for each window before a candidate becomes inventory-ready or is imported.
- Alternatively, carry an authenticated, host-verifiable frozen-window map plus collapse evidence in the receipt; do not trust agent-supplied evidence without recomputation.
- Fail closed when the host cannot reconstruct window membership or when a relevant attempt is truncated and collapse cannot be independently verified.
- Add an integration regression that starts with worker-isolated dispositions, tampers them into valid `en` checkpoints, runs `agent_job.observe` → `collector.inventory` → importer validation, and asserts rejection/isolation rather than REVIEWED promotion. Existing tests separately exercise worker window collapse and the ZIP/GitHub response checker; that does not cover this agent-v2 route.

### S3-02 — P1: `reset --scope jobs` can recursively delete an unrelated external directory named by an untrusted dispatch manifest

**Affected files and symbols**

- `src/mimi/ops/reset.py::_discover_dispatch_records` — lines 229–253.
- `src/mimi/ops/reset.py::_is_verified_mimi_job_run_dir` — lines 256–274.
- `src/mimi/ops/reset.py::_collect_agent_job_targets` — lines 277–318.
- `src/mimi/ops/reset.py::plan_reset` jobs-scope target collection — lines 509–535.
- `src/mimi/ops/reset.py::_delete_target` — lines 633–651.
- `src/mimi/ops/manifest.py::agent_jobs_root` — lines 74–94.

**Failure mechanism**

1. `_discover_dispatch_records` adds every dispatch child directory name to `known_run_ids` without validating that child as a valid dispatch run (reset.py:236–239). It parses `manifest.json` using plain `json.loads` and trusts any non-empty `agent_jobs_dir` string, adding that arbitrary path to `extra_job_roots` (240–252).
2. `_collect_agent_job_targets` scans both the configured jobs root and every such manifest-supplied external root (277–300). `manifest.agent_jobs_root` checks basic path safety and overlap with selected protected Mimi roots (manifest.py:74–94), but it does not authenticate the dispatch manifest or require the path to be a configured/previously approved jobs root.
3. `_is_verified_mimi_job_run_dir` returns `True` immediately when the child directory name appears in `known_run_ids` (reset.py:256–261). Since every dispatch directory name is inserted into that set, a same-named child below an arbitrary external root is treated as a verified Mimi run directory without worker-marker or assignment-identity checks.
4. The jobs reset plan includes that directory (reset.py:509–535), and `_delete_target` calls `shutil.rmtree(p)` (633–645). `jobs` is not in `DESTRUCTIVE_CONFIRM_SCOPES`; only `masterdb` and `all` are (reset.py:25–26). The unintended external deletion therefore does not receive the stronger destructive-scope confirmation.

**Reproduction performed**

1. Created `workspace/dispatch/<run_id>/manifest.json` with `agent_jobs_dir` pointing to a separate temporary `unrelated_files` directory.
2. Created `unrelated_files/<run_id>/DO_NOT_DELETE.txt`, with no Mimi worker markers.
3. `reset.plan_reset(cfg, "jobs")` selected the external directory as a reset target.
4. `reset.execute_reset(cfg, "jobs")` returned no errors and removed the directory and its marker file.

Observed result:

```text
victim selected by jobs reset: True
victim contents before: True
reset errors: []
victim directory remains: False
marker remains: False
```

This is a reproduced path-confinement failure, not merely a plan/execute TOCTOU hypothesis. The path must still pass existing protected-root overlap checks, but an unrelated external data directory normally does.

**Precondition and impact**

The precondition is a dispatch manifest writable by a local actor or otherwise corrupted/edited so that it names an unrelated `agent_jobs_dir`. The reproduction does not demonstrate remote exploitation. The impact is recursive deletion of a same-named directory in that external location during an ordinary `jobs` reset, even though the directory contains no Mimi worker marker.

**Recommended correction**

- Never use raw `agent_jobs_dir` from an unvalidated dispatch manifest as a reset root. Load and validate the run through the canonical manifest loader and verify its frozen hash/pointer/state before accepting any historical root.
- Constrain roots to the currently configured jobs root or a separately persisted, authenticated allowlist of prior configured roots.
- Do not treat a run-id-shaped directory name (or a dispatch child name) as proof. Require a valid assignment/worker marker whose contents bind it to the verified run and worker.
- Keep untrusted external roots out of automatic deletion. If legacy roots must be supported, surface them as preserved/manual-cleanup candidates until independently verified.

---

## Verified protections / areas with no additional confirmed finding

These are positive observations from direct source inspection and the listed tests, not claims that every possible input or platform race has been exhaustively proven safe.

### Worker protocol and wire behavior

- **Strict import boundary:** `protocol.py` imports only standard-library modules; no `mimi.*` import was found. The standalone worker import constraint is satisfied.
- **Atomic result publication:** v2 uses one `results/<hash>.json` checkpoint per entry, writes through a temporary file and `os.replace`, and verifies checkpoint bytes against the frozen expected digest before acknowledging the batch.
- **Pending-batch recovery:** `pending_batch` is checksummed and binds assignment/segment/token/payload, frozen verdicts, aliases, slots and expected checkpoint hashes. An interrupted intent blocks unrelated work; replay reuses recorded verdict/reason data and rejects conflicting/tampered checkpoints rather than silently reevaluating changed input.
- **Validator-unavailable semantics:** `ValidatorUnavailableError` is raised before the intent is stored; the tested path exits 5 without a pending batch or published result. An attributable .NET regex mismatch becomes `DOTNET_REGEX_MISMATCH` isolation and the worker step completes normally (exit 0).
- **Wire guard parity:** host-side checkpoint checking uses the wire guard. Slice 2B tests exercise `#7` rule-row suppression for consecutive windows with the same `ptype`, re-emission when `ptype` changes, plus `sec` and `#N:` stderr cleanup cases. No additional confirmed wire-echo or rule-transition defect was found.

### Collector, isolation ledger, receipts, and importer

- v1/v2 receipt paths are dual-read; v2 inventory checks binding identity, protocol version, disposition shape and exact disjoint/exhaustive representative-slot coverage.
- Isolation identity includes source/submission evidence; identical replay is idempotent, while conflicting evidence for an existing identity is rejected. Inspected transitions distinguish reserved, open, review and resolved states.
- Skill-import publication uses a before/after journal with hash-based roll-forward/rollback checks and rejects unexpected file state during reconciliation.
- Importer and manifest target-state queries use `LEFT JOIN` semantics and handle entries without a corresponding `translations` row; no missing-translation inner-join omission was found in the inspected paths.
- The importer protects `REVIEWED`/`APPROVED` targets from routine overwrite, and the retry selector excludes those human-reviewed states.

### Retry, auto-flow, locks, reservation, and publication

- `retry_isolated` holds the shared operation lock while selecting and invoking retry; the nested retry path does not acquire a competing independent lock. `auto_collect_apply` uses the same operation lock around collection/apply and skill-journal reconciliation.
- Stale `RESERVED` isolation rows are reconciled only when no active reservation pointer exists; retry reservations are transaction-scoped and roll back when publication fails.
- The ordinary retry selector filters drifted/stale source bindings and spares `REVIEWED` and `APPROVED` targets.
- Wizard publication records a blocked/error state on expected publish failures and does not mark the complete operation published until all required lanes succeed. No confirmed lock leak or stuck reservation was found in the inspected retry/publication paths.

### Health, dashboard, reset protections, and ancillary operations

- `health.py` uses strict UTF-8 decoding, duplicate-key/non-finite JSON rejection, and an encode round-trip that rejects lone-surrogate values. `deep=True` bypasses relevant caches; shallow cache signatures include DB size/mtime/inode and SQLite/WAL change metadata, plus skill-state file metadata.
- `dashboard.py` renders dynamic content through text-safe DOM APIs in the inspected paths; no executable HTML injection route was confirmed.
- Direct protected-root checks in `reset.py` reject symlinks/dangerous overlaps and preserve unrelated items beneath the configured jobs root. S3-02 is the separate bypass caused by injecting an external root from an unvalidated dispatch manifest.
- `zip_bundle.py` enforces member allowlists, archive/member size limits and path/type constraints; no zip-slip path was found.
- `github.py` constrains repository identity and API paths to expected allowlisted forms; no cross-repository path escape was confirmed.
- `capacity.py` preserves cohort/pack boundaries when applying soft capacity limits; no loss/duplication defect was confirmed.
- `rescue.py` preserves protected human/approved content in the inspected conflict/rescue paths; no additional confirmed corruption issue was established.

---

## Test and reproduction record

Commands were run from the extracted repository with `PYTHONPATH=src`.

| Command / target | Result | Interpretation |
|---|---:|---|
| `pytest -q tests/test_reset.py tests/test_slice2a_host_export.py tests/test_slice2a_host_isolation.py` | **29 passed** | Completed successfully. Covers reset and Slice 2A host export/isolation regressions, but not the malicious external-root manifest reproduction described in S3-02. |
| `pytest -q tests/test_post_pr9_stability_and_wire.py tests/test_pr7_multiworker_hybrid.py tests/test_pr9_full_backlog_dispatch.py` | **16 passed** | Completed successfully; older PR 7/9 multiworker/backlog/wire regression coverage. |
| `pytest -vv tests/test_slice2b_worker_wire_retry.py -x` | **20 test functions reported PASS; process did not exit within the 90-second timebox** | Incomplete at process level; test bodies completed, but no clean process exit was observed. |
| `pytest -vv tests/test_worker_protocol_v2.py -x` | **14 test functions reported PASS; subsequent test stalled beyond the 90-second timebox** | Incomplete suite; no full green result claimed. |

The two custom reproductions were run against the extracted code. S3-01 used an actual worker-v2 execution followed by the production host observer and importer collapse fallback. S3-02 executed the actual reset planner and executor against a disposable external directory.

## Hypotheses / unverified items

- **No additional severity-rated hypothesis is promoted to a finding.** A separate filesystem identity/TOCTOU race between reset planning and deletion may merit hardening, but it was not needed to reproduce S3-02 and was not independently demonstrated as exploitable here.
- The incomplete worker-v2 pytest process means the whole `test_worker_protocol_v2.py` suite cannot be represented as passing. The observed stall is an environment/test-process limitation in this audit run, not evidence of a product defect by itself.
- S3-01 did not execute the final live database write of the fabricated outputs; the host-candidate and importer-collapse bypass were observed directly, and the clean-to-REVIEWED promotion branch/caller were verified in code. Other independent validators may reject particular answer strings.

## Audit conclusion

Do not treat the Slice 2A/2B worker-v2 lane as host-enforced against window-level collapse until the host reconstructs and rechecks frozen-window semantics. Do not run `reset --scope jobs` against dispatch state that may contain untrusted manifests until historical jobs roots and run identities are authenticated. These are the two changes that should block confidence in this segment's current recovery/integrity and cleanup safety.
