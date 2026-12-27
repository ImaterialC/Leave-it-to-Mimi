# Leave-it-to-Mimi — Whole-Repository Cross-Slice Audit

**Audit date:** 2026-12-27  
**Repository:** `ImaterialC/Leave-it-to-Mimi`  
**Requested baseline:** `main` @ `e060246a12004d0da7104e2b89dec75d844b3c4d`  
**Uploaded source snapshot:** `0f453a8df6e50a754b4309f7f4c7b41fbdbfaa10`  
**Scope:** full `src/mimi/`, `config/`, `mimi.bat`, `mimi.ps1`, and `tests/`  
**Review stance:** independent architectural review; findings distinguish verified code facts from inferred failure scenarios.

---

## 1. Executive assessment

### Verdict

**The Slice 2A/2B worker contract is internally coherent on the main v2 Agent path, and the common Slice 3 identity/key rules are centralized rather than reimplemented independently.** The current worker writes a complete v2 response envelope; the host observes and validates it; the collector enforces exact slot accounting and binds receipts to the frozen manifest. I did not verify a direct producer/consumer schema mismatch in that path.

**I would not call the release path fully closed yet.** There is one meaningful concurrency hole in dispatch publication, one compatibility boundary that is broader than its own comment implies, and an inert configuration option. The test suite has good focused safety coverage but lacks a single integration test that drives the entire current operator/worker lifecycle. The local test run also found stale and order-dependent assertions.

### Highest-priority findings

| ID | Priority | Finding | Status |
|---|---|---|---|
| A-01 | **P1** | `auto_start()` verifies a workpack generation before acquiring the operation lock, then publishes without revalidating the snapshot/generation under that lock. A concurrent sync can make a just-published dispatch stale. | Missing recheck **verified**; race trigger **hypothesis** |
| A-02 | **P2** | `supported_matcher_version()` accepts the bare legacy matcher identifier globally, not only when loading already-dispatched v1 work. A pre-digest binding may therefore pass a current dispatch/import check. | Acceptance path **verified**; production reachability **unverified** |
| A-03 | **P2** | `glossary_v4.require_clean_staged_validation` is parsed and exposed but has no production consumer; staged validation is unconditional. | **Verified in code** |
| A-04 | **P2** | The lexicon test pins a digest that does not match the shipped lexicon; the current lexicon loads without an error but the test fails before its scope assertions. | **Verified by test run** |
| A-05 | **P3** | A worker test reads the first `glob("*.json")` result and assumes it is the translation record. Filesystem ordering is not a test contract. | **Verified in test code** |

### Release recommendation

Treat this as **conditional readiness**, not an unconditional release sign-off. Close A-01 with a deterministic interleaving test and under-lock revalidation. Resolve A-02 with an explicit compatibility policy and regression test. Repair A-04/A-05 so CI actually exercises the intended assertions. Then run the final Slice 5 A/B replay on the intended Windows/Python 3.12 environment and preserve its trace data.

---

## 2. Scope, provenance, and method

### Source authority and revision note

The uploaded ZIP identifies its source commit as `0f453a8df6e50a754b4309f7f4c7b41fbdbfaa10` (`Update .gitignore`), two commits ahead of the requested `e060246a12004d0da7104e2b89dec75d844b3c4d`. A GitHub compare of those two commits reports `ahead_by: 2`; the changed paths are `.gitignore`, handoff/freshness artifacts, generated workspace/report artifacts, and related incidental files. **No file in the requested audit scope (`src/mimi/`, `config/`, `mimi.bat`, `mimi.ps1`, `tests/`) changes between the requested commit and the uploaded snapshot.** The code audit therefore uses the uploaded ZIP as the inspectable source and treats the requested in-scope source as equivalent for this review. It does not claim the ZIP itself is byte-for-byte the requested commit.

The `ai-slices` branch is an analysis aid, not the canonical source for this report. Its `ai-code-slices/00_MAP.md` declares `Source Base HEAD: 0f453a8...`, `selected=500`, `split=43`, and an inventory truncation (`budget_truncated=9651`). Its own instructions identify canonical repository files as authoritative. I inspected the mirror map to assess its coverage, but did not treat truncated mirrors as a substitute for the ZIP's full source files.

### Coverage and execution

- `src/mimi/`: **47,774 Python lines** across the package; modules and import/call paths inspected across audit, extract, glossary, ops, runner, skill, workpack, and XUAT subsystems.
- Tests: `pytest --collect-only -q` collected **477 tests**. There are 34 active top-level/current test modules and 23 archived legacy test files under `tests/archive/`; `pyproject.toml` excludes `tests/archive` from normal pytest collection.
- Project declaration: Python `>=3.12`; `.github/workflows/ci.yml` runs Windows CI on Python 3.12, compileall, config loading, pytest, and Ruff.
- Local execution environment: Python 3.13.5 on Linux; neither `pwsh` nor `powershell` is installed. The skill verifier explicitly needs one of those hosts (`src/mimi/skill/dotnet.py:29-32`).
- Focused test execution found the stale lexicon digest and filesystem-order issue described below. A broader local run passed 232 tests before the runner hit its 300-second timeout; the timeout's exact test/cause was not established. Some skill recovery tests also require the PowerShell host and cannot pass in this local environment. **This is not evidence of a Windows CI failure.**

---

## 3. Cross-slice lifecycle and contract review

### 3.1 Lifecycle map

| Lifecycle stage | Primary implementation | Observed contract / review result |
|---|---|---|
| `auto-sync` | `ops/auto_flow.py:auto_sync` | Reads Kyouka/derived DB and Glossary v4 state; protects active dispatches from snapshot mutation; extracts and synchronizes skill state; may bootstrap managed files; performs optional Global MasterDB import/materialization and pattern preflight. |
| Materialize | `workpack/materialize.py`; `ops/auto_flow.py:auto_sync`, `_collect_apply_locked` | Slice 3 `MaterializationContext` is used for canonical unit/shadow/literal work; full literal materialization is deferred until dispatch close in the auto-collect path. |
| `mine-patterns` | `ops/mine_patterns.py` + `mining_inventory.py`, `mining_baseline.py`, `pattern_scan.py` | Read-only opportunity scan; fingerprints master/workspace/schema/rules/glossary and verifies inputs did not change during the scan. |
| `pilot-boss` | `ops/boss_pilot.py` | Read-only Slice 4 projection; binds workspace snapshot, MasterDB, Glossary v4, resolved-unit state, managed Enemies file and scoped lexicon; rejects changed inputs after projection. |
| `auto-start` | `ops/auto_flow.py:auto_start`; `ops/manifest.py` | Selects ordinary/skill work, verifies workpack generation, freezes v2 assignments/helper and publishes dispatch. Main concern is the missing under-lock revalidation in A-01. |
| Worker `batch` / `step` | `ops/protocol.py` standalone helper | `batch` renders a bounded window; v2 `step` validates/replays input, persists per-slot checkpoints and returns the next window in the same invocation. |
| Worker `finish` | `ops/protocol.py:_finish` | Requires v2 Agent assignment, no remaining slots/holds and clean job state; invokes host `mimi auto-collect-apply` with `shell=False`. |
| `auto-collect-apply` | `ops/auto_flow.py:auto_collect_apply`, `collector.py`, `agent_job.py` | Locks, reconciles interrupted state, validates worker responses/receipts, commits only complete v2 Agent packs, exports incrementally, and closes/releases only when finalization conditions are met. |
| `retry-isolated` | `ops/retry_isolated.py` + `ops/rescue.py` | Selects current isolation cases, groups by effective key, reserves work transactionally and delegates to `auto_start`; does not invent an independent matcher. |
| `export --apply` | `cli.py` + `xuat/exporter.py` | Direct CLI writes are guarded against active dispatches; auto-collect uses the exporter through its controlled internal path to allow incremental apply. |
| `undo` | `xuat/archiver.py:undo_run` | Hash-verified, LIFO, archive-first undo with resumable progress and fail-closed handling of changed/missing managed files. |
| `reset` | `ops/reset.py:execute_reset` | Separate explicitly scoped destructive operation; guarded, locked and confirmation-aware; clears jobs/receipts/reservations and DB state according to selected scope. |

Relevant implementation anchors: `ops/auto_flow.py:257-455`, `582-1055`, `1169-1361`, `1543-1714`; `ops/manifest.py:150-160`, `519-674`, `705-955`; `ops/protocol.py:2987-3114`, `3117+`, `3816-3877`; `ops/agent_job.py:119-172`, `263-320`, `390-439`; `ops/collector.py:295-365`, `525-536`; `ops/retry_isolated.py:1-198`; `xuat/archiver.py:1171+`; `ops/reset.py:654-790`.

### 3.2 A-01 — dispatch publication has a snapshot/generation TOCTOU window

**VERIFIED IN CODE**

1. `auto_start()` captures the current dispatch identity at `src/mimi/ops/auto_flow.py:698` using `manifest.current(cfg, glossary)`.
2. It plans/splits and verifies ordinary workpacks before entering the publication lock. The ordinary verification path is at `auto_flow.py:738-785`; `manifest.verify_generation()` validates the workpack manifest against the latest DB generation and supplied identity at `ops/manifest.py:519-545`.
3. Only later, at `auto_flow.py:1041-1044`, it acquires `manifest.operation_lock(cfg)` and checks only whether another dispatch pointer is active. It does **not** recompute `manifest.current()` or re-run `verify_generation()` under the lock before `manifest.freeze()` at `1045-1051`.
4. The collector independently checks the frozen dispatch identity against the current identity at `ops/collector.py:534-536` and rejects it with `Dispatch snapshot, profile or glossary changed. Close and dispatch again.`

**HYPOTHESIS / UNVERIFIED TRIGGER**

A concrete interleaving is possible: `auto_start()` plans/verifies against snapshot A while no dispatch is active; before it acquires its publication lock, `auto_sync()` acquires the same operation lock, updates the workspace snapshot to B, and exits; `auto_start()` then acquires the lock, sees no active dispatch, and freezes a dispatch carrying identity A. The collector later sees B and refuses the dispatch. The source proves the missing recheck and later rejection; no deterministic test or production trace proving this interleaving was found.

**Impact**

A worker can spend turns/tokens on a run that is stale at birth. It can also leave the operator with a dispatch that cannot be collected until the workspace and dispatch are reconciled. This is a release-readiness issue even if the window is narrow.

**Recommendation**

Inside the lock at `auto_flow.py:1041`, recompute `manifest.current(cfg, glossary)` and compare it to the captured identity; also ensure the selected workpack generation still matches and run the minimal `verify_generation()`/binding verification required for the selected packs. Abort before `manifest.freeze()` if anything moved. Add a deterministic race test using a barrier/hook: pause `auto_start` after planning, run a sync that changes the snapshot, resume publication, assert no manifest/pointer is published.

### 3.3 Slice 2A host reader vs Slice 2B worker producer

**VERIFIED IN CODE — no ordinary v2 Agent envelope drift found**

- The v2 worker's `agent_job.observe()` does not emit provisional pack responses for incomplete v2 packs. It only creates a completed reply when answers plus isolations exhaust the packet (`ops/agent_job.py:396-439`). For a v2 Agent reply it adds `protocol_version=2` and an `isolated` list, including an empty list when there are no isolations (`431-434`).
- The collector requires those fields for v2 Agent lane responses, rejects them for non-Agent lanes, checks the frozen `binding_sha256`, validates each isolation, and verifies that translations plus isolations are an exact, duplicate-free partition of `pack["entry_ids"]` (`ops/collector.py:301-322`).
- The collector validates the committed receipt against frozen manifest, binding, linked hash, worker, target IDs and canonical response digest (`ops/collector.py:326-350`).
- The importer contains the same v2 Agent requirements and lane split (`workpack/importer.py:390-430`, `535-580`).
- The standalone helper is copied into the job from the frozen manifest helper; the assignment/rules/helper/pack hashes are checked by `agent_job.publish()` and `observe()` (`ops/agent_job.py:119-172`, `263-320`).

This is a good separation: the worker reports outcomes, host collection independently binds and reconciles them. No schema rename or field omission was found between the current producer and consumer for the ordinary v2 path.

**Stale documentation**

`tests/test_slice2a_host_isolation.py:1` says “The distributed worker stays on protocol v1.” The production manifest/helper path is v2; update the test module docstring. This is a documentation inconsistency, not proof that the test runs v1.

### 3.4 Slice 3 key normalization, effective LHS and lexicon identity

**VERIFIED IN CODE — centralization is healthy**

- `xuat/lookup_forms.py:106-117` owns `effective_lhs()` and `effective_ksha()`. `effective_lhs` applies `newline_strip` only for configured table/field pairs. `effective_ksha` uses the stored collapsed digest only when the effective LHS is exactly the original decoded JP; otherwise it recomputes the four-form normalized digest.
- `workpack/splitter.py:857` records a matcher version generated with the planning lexicon digest, then checks that deterministic dependencies are unchanged before writing the generation at `splitter.py:924-928`.
- The effective-key helper is reused by `workpack/materialize.py`, `xuat/patterns.py`, `xuat/ownership.py`, `workpack/importer.py`, `ops/rescue.py`, `ops/retry_isolated.py` and `ops/boss_pilot.py`. Retry imports the rescue helper rather than carrying a second independent implementation; boss pilot compares the source against `effective_lhs()` (`boss_pilot.py:55-70`).
- `boss_pilot()` binds its scoped lexicon digest into projection inputs and rechecks the physical Enemies file and upstream inputs after projection (`ops/boss_pilot.py:242-264`).

I did not find a divergent `effective_lhs` implementation in the current source. Preserve this centralization; do not “simplify” by re-creating local normalization logic in retry, boss, ownership or exporter code.

### 3.5 A-02 — legacy matcher acceptance is globally permissive

**VERIFIED IN CODE**

`workpack/binding.py:19-36` defines:

```python
MATCHER_VERSION_V4 = "v4-assignment-1"

def current_matcher_version(lexicon_digest=None):
    ...
    return f"{MATCHER_VERSION_V4}:{RULE_DIGEST}:{lexicon_digest or load_lexicon().digest}"

def supported_matcher_version(version):
    # Already dispatched pre-v2 packs retain their original snapshot contract.
    return version == MATCHER_VERSION_V4 or version == current_matcher_version()
```

`ops/manifest.py:150-160` calls `supported_matcher_version()` for the binding check used in new generation verification. `workpack/importer.py:553` also calls it. The compatibility exception is therefore not parameterized by “this is a frozen, already-dispatched v1 run”; the function itself accepts the old bare value everywhere it is called.

**HYPOTHESIS / UNVERIFIED IMPACT**

The comment implies the bare version exists to keep already-dispatched pre-v2 work alive. The code accepts it in generic binding validation too. This could admit a legacy digest-less workpack into a fresh v2 dispatch/import path if that pack survives as the current generation. The audit did not establish a user-reachable route that reliably produces such a new dispatch, so this is a compatibility-boundary risk rather than a confirmed production bug.

**Recommendation**

Make compatibility contextual. Permit the bare `v4-assignment-1` value only when loading a frozen legacy assignment/manifest that explicitly needs it. Require a current digest-bearing matcher for newly generated/current dispatches. Add tests for (a) old v1 manifest still collecting, (b) old bare matcher binding rejected by new dispatch verification, and (c) rule/lexicon digest drift invalidating a current workpack.

### 3.6 Legacy v1/v2 fallbacks

**VERIFIED IN CODE — intentionally retained, no definite mismatch found**

- `ops/manifest.py:944-955` accepts frozen dispatch manifest versions 1 and 2.
- `ops/protocol.py` declares `PROTOCOL_VERSION_V1=1`, `PROTOCOL_VERSION_V2=2`, and helper `VERSION=2`; assignment loading and packet parsing retain explicit version branches.
- v2 adds durable batch/checkpoint/isolated accounting. `_step_v2()` persists a `pending_batch` intent before result writes, verifies deterministic checkpoint hashes and then clears/re-renders the next state (`protocol.py:2987-3085`). The old path is retained for existing v1 assignments.
- `finish` is deliberately v2-only and verifies its frozen assignment/lane/run binding, pending/hold state and job hygiene before invoking the host collector (`protocol.py:3088-3114`).

No concrete v1/v2 mismatch was found on the paths inspected. The important follow-up is to make the compatibility exception in A-02 narrower; do not remove all v1 parsing simply because new jobs use v2.

### 3.7 Collection, incremental export, undo and reset

**VERIFIED IN CODE — boundaries are intentionally separate**

- `auto_collect_apply()` acquires the operation lock and refuses to proceed over pending interrupted-apply manifests (`auto_flow.py:1169-1191`).
- `_collect_apply_locked()` asks the collector to reconcile/collect with `require_all=False`, `promote_clean=True`; it holds the dispatch open until all packs are received or a supported partial-finalize path is selected (`auto_flow.py:1230-1261`). Holds/isolations are reflected in the close decision. Parse errors cause a fail-closed return before exporting (`1301-1306`).
- The exporter runs incrementally with `retire_duplicates="none"` and `skip_unmanaged_scan=True`; full literal materialization is done only if the dispatch is closing (`auto_flow.py:1308-1338`). The operation lock and dispatch state are the reason this internal apply path is allowed while direct CLI `export --apply` is guarded from active dispatches (`cli.py:1008-1018`, `1350-1380`).
- Dispatch close and pointer release occur only after the exporter returns a safe result and the close conditions are met (`auto_flow.py:1342-1352`). The returned next action advertises `retry-isolated` for partial/all-isolated outcomes (`1357-1360`).
- `retry_isolated.py` is not a second independent matcher: it groups literal siblings by the effective key from rescue, decorates retries with isolation context, and reserves cases inside the dispatch/publish transaction (module lines 1-198; called by auto-start for `_retry` selections).
- `xuat/archiver.py:1171+` implements hash-verified LIFO undo with resumable state. Existing PR 8C hardening tests exercise interruption and tamper cases.
- `ops/reset.py:654-790` clears job metadata under its lock and removes DB/sidecar state in a controlled order; `cli.py:649-678` requires explicit scope for non-interactive reset and uses the reset engine.

No obvious export/undo/reset contract drift was verified. These are not one giant transaction; they are separate guarded transitions with explicit recovery state. That is preferable to coupling all file deployment into collection.

---

## 4. Dead code, obsolete shims, and overengineering

### 4.1 Classification summary

**No file among the specific examples below is verified safe to delete.** Several look legacy by age or by naming, but have live imports/CLI entry points/tests. Deleting them based on architectural appearance would break supported surfaces.

| Component | Classification | Evidence / rationale |
|---|---|---|
| `src/mimi/runner/` | **SIMPLIFY** | `cli.py:61`, `1451-1475` still imports/exposes `run` and `finish`; `runner/pipeline.py:38,267` implements those workflows; `tests/test_runner_pipeline.py` covers them. It overlaps conceptually with `ops/auto_flow.py`, but is not dead. Decide whether `run/finish` are a supported legacy/manual route; then document/deprecate or migrate, rather than silently deleting. |
| `src/mimi/workpack/env_builder.py` | **KEEP (Justified)** | Imported by `cli.py:66` and `runner/pipeline.py:19`; backs `env-init`/legacy pipeline paths. |
| `src/mimi/xuat/seeder.py` | **KEEP (Justified)** | Imported by `cli.py:98` and `runner/pipeline.py:24`; used by the supported explicit seed/legacy pipeline path. `auto_sync()` deliberately avoids implicit seeding, but that does not make the explicit `seed` command dead. |
| `src/mimi/ops/github.py` | **KEEP (Justified)** | Imported by `auto_flow.py`, `collector.py`, `dashboard.py`, `health.py` and `wizard.py`; GitHub board publishing/intake is a live worker lane. |
| `src/mimi/ops/zip_bundle.py` | **KEEP (Justified)** | Imported by collector/wizard/dashboard/health and supports ZIP worker delivery/return. |
| `src/mimi/ops/dashboard.py`, `health.py`, `wizard.py` | **KEEP (Justified)** | Operator publication, status, health and browser/dashboard actions call across these modules. Their separate responsibilities are useful; no dead shim was demonstrated. |
| `src/mimi/ops/mining_inventory.py`, `mining_baseline.py`, `pattern_scan.py` | **KEEP (Justified)** | Directly imported by `mine_patterns`; source fingerprints and decomposition are deliberately separate read-only phases. |
| `src/mimi/ops/boss_pilot.py` | **KEEP (Justified)** | Implements the requested read-only boss pilot and binds input identity; not a duplicate dispatcher. |
| `src/mimi/ops/retry_isolated.py`, `rescue.py`, `manifest.py`, `collector.py`, `protocol.py` | **KEEP (Justified)** | All participate in current dispatch/worker/recovery boundaries. `retry_isolated` delegates shared-key work to `rescue`; manifest/collector/protocol each own a separate trust boundary. |
| `src/mimi/ops/protocol.py` (standalone 3,881-line helper) | **KEEP (Justified)** | It is intentionally standard-library-only and copied as `worker.py` into isolated jobs; the remote worker must operate without importing the host Mimi package. The large file is a deployment trade-off, not an unused module. |
| `src/mimi/xuat/lookup_forms.py:106-117` | **KEEP (Justified)** | This is the centralized effective-LHS/key implementation used across splitter, materializer, rescue/retry, ownership and boss pilot. Do not replace it with duplicated local helpers. |
| `glossary_v4.require_clean_staged_validation` | **SIMPLIFY / wire or remove** | Shipped in `config/default_config.json:7-12`, parsed and validated in `config.py:345,618-633`, but there is no production read of the field after parsing. `glossary/staged.py:146-157` always calls `require_valid_tree()` and resolves before activation, regardless of the flag. Changing `true` to `false` has no behavior effect. Either wire the option into a clearly defined policy (while retaining mandatory safety invariants) or remove the misleading config/dataclass/parser field with a migration note. |
| `ops.auto_batch_packs` | **SIMPLIFY (surface the knob)** | `OpsConfig` and parser support it (`config.py:335,493-500`); `auto_flow.py:630` reads the per-mode cap; `cli.py:516-518` documents `--unlimited` as overriding it. It is not dead, but the shipped `config/default_config.json` omits it, so a user may not discover the configured cap mechanism. Document it in the sample config or explicitly keep it advanced-only. |

### 4.2 Safe-to-delete candidates

**None confirmed.** A reliable safe-delete decision requires a complete import/entry-point check plus test and packaging review. The requested examples all have live references. I found no duplicated `effective_lhs`/`effective_ksha` implementation that can be safely consolidated; the shared helper is already doing that job.

### 4.3 Architectural simplification worth doing

The main overengineering is not an isolated dead module; it is the coexistence of two orchestration surfaces:

- the current operator lifecycle (`auto-sync`, `auto-start`, `auto-collect-apply`, retry, dashboard, worker protocol), and
- the older one-shot `mimi run` / `mimi finish` runner pipeline.

Both can be legitimate. What is missing is a crisp support statement and a compatibility boundary. Keep `runner/` while `run`/`finish` remain public. If all production operations have moved to the auto-flow route, mark runner as legacy, define the deprecation window and eventually remove command, config and tests together. Do not delete its dependencies piecemeal.

---

## 5. Token, turn, and operator UX friction for Slice 5

### 5.1 Verified worker-window limits

`ops/protocol.py:303-307` declares the current v2 window limits:

| Packet family | Max entries per window | Max JP chars per window | Shared wire limit |
|---|---:|---:|---:|
| Ordinary | 60 | 3,500 | 7,500 bytes |
| Skill effects | 14 | 2,500 | 7,500 bytes |

`protocol.py:2131-2160` applies entry/character limits and rejects a candidate window when it would exceed `WINDOW_MAX_WIRE_BYTES`. These are per-turn transport/window caps. They are separate from full-dispatch caps in `config/default_config.json:69-76` (`soft_ordinary_entries=2000`, `hard_ordinary_entries=2400`, `max_skill_groups=300`, `skill_only_max_groups=320`) and hybrid web segment caps at `78-88` (`250` soft / `320` hard ordinary, `45` skill groups, `60,000` chars, up to `40` packs).

Simple upper-bound arithmetic from the row caps alone gives roughly 34 windows for 2,000 ordinary entries, 40 for 2,400, and 23 windows for 320 skill groups. Actual counts will be higher when character or byte limits bind. These are **capacity-derived estimates, not measured replay results**.

### 5.2 Good existing turn reduction: `step` returns the next window

`worker.py step` does not require a separate explicit `batch` command after every successful submission. `protocol.py:3857-3867` prints the accepted result and the next window in the same call. The v2 pending-batch record and deterministic checkpoint replay (`2987-3085`) also make interrupted resubmission safe. Slice 5 should measure how many `step` round trips remain; it should not add a redundant per-window `batch` turn.

### 5.3 Prompt and job-folder duplication

`agent_job.publish()` writes both `AGENTS.md` and `PROMPT.txt` in each isolated job (`agent_job.py:150-161`). The v2 `agents_md()` instructions at `96-115` and v2 `prompt()` at `611-639` overlap on translation-only scope, one-time initial batch, `step` loop, hold semantics, replay and finish-on-ready. Measured generated instruction lengths:

| Job type | `AGENTS.md` | `PROMPT.txt` | Combined text |
|---|---:|---:|---:|
| Ordinary | 755 chars | 701 chars | 1,456 chars |
| Skill | 871 chars | 798 chars | 1,669 chars |

The copy-to-clipboard prompt is intentional operator UX; `agent_job.py:577-605` also displays/points to `PROMPT.txt`, and dashboard buttons expose per-worker prompts. But agents may ingest both files, depending on their environment. This is a **verified duplicate instruction surface** and a **hypothesized token charge**: actual auto-index/context behavior depends on the client. Do not assume the whole standalone helper is tokenized merely because it exists in the folder; the worker runtime needs it as a local executable, but it is not necessarily model context.

**Candidate experiment:** retain `AGENTS.md` as the single canonical full instruction, reduce clipboard `PROMPT.txt` to a short launch card (working directory, one command, “follow AGENTS.md”, output file, finish condition). A/B this only after confirming that the target agent clients actually load local `AGENTS.md` and that a terse clipboard prompt is sufficient.

### 5.4 Dynamic rule text is mostly not repeated every window

`protocol.py:180-240` defines the long ordinary/skill rules; `BATCH_RULE` is 552 chars and `SKILL_BATCH_RULE` 635 chars. `_render_window_lines()` appends the type-specific batch rule when requested (`2063`), while `_v2_view()` tracks packet type and includes the rule on a new type/recovery transition rather than blindly appending it to every ordinary window (`2845-2865`). This is already a sensible amortization strategy. Measure rule re-emission on mixed ordinary/skill jobs and recovery; do not claim it is repeated on every batch.

### 5.5 Slice 5 replay plan — measure before changing caps

Record these for each replay, not just total wall-clock time:

1. **Workload dimensions:** ordinary count, skill groups, JP chars, serialized packet bytes, number/type of packs, number of worker folders, Agent vs Hybrid lane.
2. **Token accounting:** system/developer/context tokens, `AGENTS.md` and clipboard prompt, dynamic packet/rule input tokens, output tokens; separate cached and uncached input where the agent platform reports them.
3. **Turn accounting:** initial prompt turn, each `step` submission, holds/isolations and recovery replays, finish/auto-collect turns, and operator interventions/copy-paste operations.
4. **Quality/safety:** complete pack rate, validation pass rate, isolation/hold count, content repair rate, retry rate, stale snapshot/manifest errors, duplicate or replayed writes.
5. **Latency:** worker-side parse/verify/render time vs human/model time vs host collect/export time.

Run ordinary-only, skill-only, mixed, and hybrid parent+external-lane A/B cases. Keep workload and source identity fixed. Change one cap at a time: ordinary rows `60`, JP chars `3,500`, skill rows `14`, skill chars `2,500`, wire bytes `7,500`; then full-dispatch soft/hard caps. A cap change should be accepted only if it reduces model turns/tokens without degrading exact slot coverage, validation/hold behavior, or retry rate. The `None` defaults for `max_packet_bytes` at `default_config.json:75,86` should be called out in reports: the worker has a 7.5 KB wire cap, but the higher-level wave/segment packet-byte caps are not configured in the shipped example.

### 5.6 Operator flow friction to measure

- `auto_start` supports `agent`, `zip`, `github`, `hybrid` and has multiple opt-in caps and `--unlimited` (`cli.py:506-520`). The flexibility is useful but raises the decision burden; keep the launcher’s recommended/default route explicit and expose advanced caps in status output.
- One worker can get a clipboard prompt, but multi-worker/hybrid modes distribute many isolated folders; dashboard prompt-copy buttons exist (`agent_job.py:565-605`). Measure prompt handoff failures and the number of manual context starts per wave.
- `mimi.ps1` delegates no-argument use to `mimi.bat`; `mimi.bat` sets UTF-8, `PYTHONPATH`, pins `py -3.12 -P`, and opens the launcher. Both use the same interpreter target as worker prompts. I found no verified launcher interpreter mismatch.

---

## 6. Test signal vs bloat

### 6.1 Strong coverage worth preserving

- `tests/test_slice2a_host_export.py` and `test_slice2a_host_isolation.py`: host-side receipt, isolation, precedence and undo behavior.
- `tests/test_slice2b_worker_wire_retry.py`: v2 worker wire cleanup and pending-batch crash/replay behavior.
- `tests/test_slice3_five_class_safety_and_lexicon.py`: five-class/source classification, shared-key and lexicon behavior.
- `tests/test_slice4_boss_decomposition.py`: boss grammar, formatter parity and decomposition/graph behavior.
- `tests/test_worker_protocol_v2.py`, `test_pr6a_worker_protocol.py`, `test_pr6b_skill_clauses_v2.py`: standalone worker protocol and skill clause path.
- `tests/test_post_pr9_stability_and_wire.py`, `test_pr9_full_backlog_dispatch.py`: hybrid/backlog dispatch regression paths.
- `tests/test_pr7b_live_health.py`: loopback health/dashboard security and lifecycle.
- `tests/test_pr8a_audit_hardening.py`, `test_pr8b_audit_hardening.py`, `test_pr8c_audit_hardening.py`, `test_reset.py`: import, crash recovery, undo, reset and destructive-path coverage.

The archived `tests/archive/v2v3_legacy/` suite is intentionally excluded by `pyproject.toml`; it is useful historical evidence but should not be counted as active release gate coverage.

### 6.2 A-04 — shipped lexicon test digest is stale

**VERIFIED BY LOCAL TEST RUN**

`tests/test_slice3_five_class_safety_and_lexicon.py:104-113` pins `LEXICON.digest` to `39212227...`. The current loaded shipped lexicon digest is `5b714de221b4d04e3bc14ad7e6af221d51a7d78819de30bd2d6250da7c3c12e8`; `LEXICON.error` is empty, so the file parses and validates. The test fails at line 106 before checking the 29 entries/96 forms at lines 107-112.

This is a stale fixture/assertion, not evidence that production lexicon loading is broken. Update the golden digest after verifying the intended lexicon change, and keep the content/count/context assertions; do not simply remove the digest check.

### 6.3 A-05 — filesystem-order-dependent worker test

**VERIFIED IN TEST CODE**

`tests/test_pr6a_worker_protocol.py:109-123` writes one translation (`e1`) and one hold (`e2`), then reads `list(results.glob("*.json"))[0]` and assumes it is the translation. `Path.glob()` iteration order is not a stable semantic ordering. The assertion can select the hold checkpoint and fail even when the worker behavior is correct.

Select by the checkpoint filename derived from `e1`, or load all result objects and select by `entry_id == "e1"`. Add an assertion that the hold checkpoint exists separately. Do not sort and still assume first equals the desired answer unless the naming convention is the actual contract.

### 6.4 PowerShell host requirement and local test interpretation

`src/mimi/skill/dotnet.py:29-32` deliberately selects `pwsh` or `powershell` and raises `NO_DOTNET_HOST` if neither exists. Several skill-state recovery tests call the real verifier after monkeypatching only an outage/failure first pass; they therefore require a functioning PowerShell host for the later successful verification. One PR 4 test explicitly skips if PowerShell is absent; not all tests do. Local Linux failures in those recovery tests are environment limitations, not established CI failures. The GitHub CI workflow is `windows-latest` and installs Python 3.12.

Recommendation: either provide a test fixture that clearly skips the “subsequent successful .NET verification” branch without PowerShell, or document these tests as Windows-only and keep CI as the authoritative gate. Avoid silently mocking the entire verifier in tests that claim to validate its real recovery path.

### 6.5 Missing integration test — highest test-design gap

The suite has good unit/segment-level regression coverage but no single deterministic test observed that exercises the complete current flow across the host/standalone boundary. The greatest risk is not another parser unit; it is lifecycle composition and state ownership.

Add one `tmp_path` integration harness that:

1. Creates a tiny v4 snapshot, glossary, rules and ordinary+skill entries.
2. Runs `auto_sync()` and verifies materialized/snapshot identities.
3. Runs read-only `mine_patterns()` and `pilot_boss()` and verifies their input fingerprints.
4. Runs `auto_start(mode="agent")`, then invokes the frozen standalone `worker.py` through `batch`, `step` and `finish` using a synthetic complete reply and a second pack with an isolation/hold path.
5. Runs host `auto_collect_apply()` and checks receipt/ledger/pointer state, partial/final close behavior and exporter file/hash results.
6. Runs `retry-isolated`, completes the retry and verifies the effective-key group/digest did not drift.
7. Runs undo and reset in separate test phases, verifying LIFO hash protection, interruption recovery, lock release and no unowned-file deletion.

Keep this integration test small and synthetic. Mock only external Kyouka/PowerShell/GitHub/browser integrations at the boundary; do not mock manifest, worker protocol, collector, exporter, archive engine or reset state transitions that the test is intended to connect.

### 6.6 Test suite bloat / brittleness assessment

- The active suite's 477 collected tests across current test modules is not excessive for a stateful pipeline with a standalone worker and destructive file operations.
- The 23 archived legacy test files are excluded; this is sensible provided the team does not mistake them for current contract coverage.
- Some tests import private symbols (`_passes_parity_guard`, protocol internals); this is acceptable for narrow regression tests but should not replace public CLI/host-worker contract tests.
- The stale v1 comment and stale digest pin show that test metadata/fixture assumptions need review during slice transitions. They are cheap maintenance fixes.
- A broad local run did not complete within 300 seconds; no exact culprit was established. Measure CI test durations before deleting tests. Split truly expensive integration tests by markers only if they can still gate release in a deliberate lane.

---

## 7. Prioritized remediation list

### Before final Slice 5 replay

1. **Close A-01:** add current identity + generation revalidation under the publication lock immediately before `manifest.freeze()`. Add a barrier-controlled race regression test.
2. **Resolve A-02:** separate “legacy frozen v1 load” from “fresh v2 dispatch validation”. Add tests proving old v1 jobs remain collectable but old digest-less bindings cannot be used to create new work.
3. **Fix A-04/A-05:** refresh the lexicon golden digest after review; select worker result checkpoints by ID, not filesystem order.
4. **Fix the stale v1 worker comment** in `tests/test_slice2a_host_isolation.py:1`.
5. **Decide the no-op config policy:** either implement a well-defined behavior for `require_clean_staged_validation` or remove it from shipped config, dataclass and parser. Do not leave a user-visible switch that has no effect.
6. **Add one compact cross-slice integration test** covering host assignment → standalone worker → collector → apply → retry → undo/reset as outlined above.

### For Slice 5 cap tuning / UX

7. Capture prompt + packet + output tokens separately; count every `step` turn and operator prompt-copy action.
8. A/B each per-window limit independently before touching full-dispatch caps.
9. A/B a terse `PROMPT.txt` launch card against current duplicate instructions; validate client AGENTS loading first.
10. Make the supported relationship between `runner` (`mimi run/finish`) and auto-flow (`auto-start/auto-collect-apply`) explicit. Retain runner until it is formally deprecated.
11. Surface/document `ops.auto_batch_packs` in the sample configuration or explicitly document it as advanced-only.

### Do not do

- Do not delete `runner/`, `workpack/env_builder.py`, `xuat/seeder.py`, `ops/github.py`, `ops/zip_bundle.py` or the standalone protocol helper based solely on the newer auto-flow architecture; each has active call sites or a deliberate deployment role.
- Do not duplicate or fork `effective_lhs()` / `effective_ksha()` into retry, boss, ownership or materializer modules.
- Do not remove v1 read support globally until frozen legacy dispatch compatibility has been explicitly retired and tested.

---

## 8. Final findings ledger

| ID | Finding | Evidence class | Severity | Owner action |
|---|---|---|---|---|
| A-01 | `auto_start()` does not revalidate identity/generation inside publication lock. | Missing check verified; interleaving scenario hypothesized. | P1 | Recheck under lock; barrier test. |
| A-02 | Bare legacy matcher accepted by generic matcher validator. | Acceptance verified; current-run reachability unverified. | P2 | Contextualize v1 compatibility; add rejection test for fresh v2 dispatch. |
| A-03 | `require_clean_staged_validation` is an inert config option. | Verified from config/parser/stager and no production consumer. | P2 | Wire or remove. |
| A-04 | Lexicon test's pinned digest is stale. | Verified by current loaded digest and failing assertion. | P2 (test gate) | Refresh golden digest after asset review. |
| A-05 | Worker test assumes `glob()` result order. | Verified test implementation. | P3 (flaky gate) | Select checkpoint by ID. |
| A-06 | Slice 2A test module docstring claims distributed worker v1. | Verified stale comment. | P3 | Update documentation. |
| A-07 | No end-to-end lifecycle test across host/worker/collect/export/retry/recovery. | Test inventory review; absence is an audit assessment. | P1/P2 test gap | Add synthetic composition test. |
| A-08 | Runner and auto-flow orchestration coexist without an obvious support/deprecation statement. | Live CLI/import/test call paths verified; policy gap is architectural assessment. | P3 | Document/deprecate deliberately; do not delete ad hoc. |

## Bottom line

The current design has sound separation between worker-side untrusted response production and host-side receipt/identity enforcement. Slice 3's effective-key behavior is centralized, and the v2 pending-batch protocol has careful crash-replay semantics. The main architectural correction is to close the pre-publication snapshot race; the main compatibility correction is to constrain legacy matcher acceptance to genuinely legacy frozen work. Then make the test gates trustworthy and use Slice 5 to measure actual token/turn costs rather than guessing from batch sizes.
