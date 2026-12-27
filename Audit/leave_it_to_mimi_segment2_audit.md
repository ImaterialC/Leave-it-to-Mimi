# Independent Code Audit — Leave-it-to-Mimi, Segment 2

**Reference supplied:** `main` @ `e060246a12004d0da7104e2b89dec75d844b3c4d`  
**Inspected input:** uploaded `Leave-it-to-Mimi-main.zip` source snapshot  
**Scope:** `src/mimi/skill/{assembly,cli,collisions,compiler,dotnet,inventory,metadata,provenance,reconstruct,state,workflow}.py`; cross-checks in `src/mimi/ops/{collector,protocol}.py`, plus relevant relation/archiver helpers and tests.

## Executive summary

I found **two verified code defects** and **two conditional risks requiring corpus or crash-environment validation**:

| ID | Severity | Status | Finding |
|---|---:|---|---|
| S2-01 | **P2** | VERIFIED IN CODE + reproducer | Global skill regex collision guard can miss a real overlap because it relies on a finite probe set. |
| S2-02 | **P3** | VERIFIED IN CODE + round-trip reproducer | `dotnet_replacement_to_en()` can silently turn a user string equal to its private sentinel into `$`. |
| S2-03 | **P2, conditional** | VERIFIED mechanism; impact HYPOTHESIS / UNVERIFIED | `write_json_atomic()` fsyncs the temp file but not the parent directory after `os.replace()`. A power-loss durability gap remains for normal skill-state writes. |
| S2-04 | **P2, conditional** | VERIFIED logic gap; real-row incidence HYPOTHESIS / UNVERIFIED | Skill inventory has no explicit enemy-ID veto; an enemy-table UID that also meets any positive playable-evidence predicate can enter the inventory. |

No P0/P1 issue was established. The v2 skill journal/recovery path is carefully constructed and I did **not** find a reproducible receipt/state corruption or roll-forward defect in the inspected code. The PowerShell/.NET path could not be fully exercised in this environment because neither `pwsh` nor `powershell` is installed.

## Evidence and limitations

- The supplied ZIP is a source snapshot, not a Git checkout (`.git` metadata is absent). I therefore reviewed the uploaded code under the commit identifier supplied in the task, but could not independently prove that the ZIP bytes correspond exactly to that commit.
- The archive does not contain the `ai-slices` branch mirror / `ai-code-slices/` tree. No branch-to-branch comparison is claimed.
- The full `pytest -q` run exceeded the 200-second execution limit after reporting failures; it is **inconclusive**, not a pass or a complete failure inventory.
- `pytest -q --maxfail=1` reached **163 passed, 1 skipped** before failing the first .NET-host-dependent test with `ValueError("NO_DOTNET_HOST")`.
- Excluding `tests/test_pr6b_skill_clauses_v2.py`, another run reached **217 passed, 1 skipped** before a second .NET-host-dependent test hit the same missing-host condition.
- Focused tests covering Slice 1B, PR 6B, PR 8A, constant folding, receipt target IDs, Slice 2A host export/isolation, and Slice 2B worker retry produced **113 passed, 1 failed, 3 deselected**. The single failure attempted the real PowerShell runner and failed because the host is absent. These results are useful partial coverage, not a clean suite result.

---

# Findings — VERIFIED IN CODE

## S2-01 — Global skill collision check can miss a genuine regex-language intersection

**Severity: P2**  
**Files / symbols:**
- `src/mimi/skill/collisions.py::probes()` — especially lines 23–44.
- `src/mimi/skill/workflow.py::_check_global_skill_collisions()` — especially lines 396–457, and the sample test at lines 445–456.

### Failure mechanism

`_check_global_skill_collisions()` groups patterns into skeleton buckets, obtains a finite list from `collisions.probes(left, right)`, and flags a collision only if one generated sample matches both regexes. A generated sample miss is treated as evidence of no overlap even though it is only a sample miss.

The `probes()` docstring says “Return None only for proven disjoint numeric runs. Misses remain holds.” However, when it returns a non-`None` list, those probes are not an exhaustive intersection test. The implementation populates samples using a small fixed numeric value (`"17"`) and limited literal-derived substitutions. Distinct allocations of adjacent numeric characters can create a common match that none of those probes exercises.

### Reproduction

The following two `Shape` layouts compile to different anchored expressions:

```python
left = Shape(("敵", "味方", "2"), (1, 2), (1, 2))
right = Shape(("敵", "2味方", ""), (1, 2), (1, 2))

left.pattern()  # ^敵(\d+)味方(\d+)2$
right.pattern() # ^敵(\d+)2味方(\d+)$
```

Both expressions match the same lookup string:

```text
敵112味方112
```

The capture partition differs:

- left: `("112", "11")`
- right: `("11", "112")`

But `collisions.probes(left, right)` produces only `敵172味方17` and `敵17味方172`; neither is a shared match. I then placed the two shapes in different pending skill-group records and invoked `_check_global_skill_collisions()` with both as candidates. It returned `{}` even though the shared string above matches both expressions.

### Impact

If two such groups are present together, the collision guard can approve both rules. At runtime, the same Japanese lookup can be claimed by whichever XUnity regex rule is evaluated first, potentially causing a silent wrong-skill translation or rule-order-dependent behavior. I have **not** established that this exact pair occurs in the shipped production corpus; the guard false-negative itself is verified.

### Recommendation

Replace sample-based overlap acceptance with an exact intersection check for the supported regex grammar (anchored literals plus numeric capture groups/backreferences), or fail closed when intersection cannot be proven empty. Keep the candidate-versus-existing ownership behavior, but do not interpret finite probe non-matches as proof of disjointness. Add the exact reproduction above as a regression test.

## S2-02 — Replacement decoder can silently corrupt text equal to its private sentinel

**Severity: P3**  
**File / symbol:** `src/mimi/skill/compiler.py::dotnet_replacement_to_en()` — lines 167–174.

### Failure mechanism

The decoder protects .NET literal-dollar escapes (`$$`) by replacing them with the fixed string `"\x00MIMI_DOLLAR\x00"`, performs capture-reference substitutions, then globally replaces that sentinel with `$`. The sentinel is not escaped or length-delimited relative to user content. If a legitimate translation contains that exact sequence, the final restoration mutates it.

### Reproduction

```python
sentinel = "\x00MIMI_DOLLAR\x00"
replacement = en_to_dotnet_replacement(sentinel, 0)
line = format_xuat_regex_line("r", r"^敵(\d+)$", replacement)
parsed = parse_xuat_line(line, 1)
result = dotnet_replacement_to_en(parsed.decoded_value)

assert result == "$"              # actual result
assert result != sentinel         # expected round-trip preservation
```

The conversion/codec path accepts the string and the decoder returns `$`, not the original input. This is silent text loss rather than a validation error.

### Impact

A translation that contains the reserved NUL-delimited token can be altered on a compiled-replacement-to-English round trip. This is unusual input, so P3; nevertheless it violates lossless conversion.

### Recommendation

Use a parser/state machine that distinguishes escaped dollar tokens structurally rather than reserving a user-visible string. Alternatively, reject NUL/control characters before any such data can enter the codec and report a hard validation error; do not silently rewrite them.

---

# Conditional risks — mechanism verified, incidence / impact not reproduced

## S2-03 — Normal skill-state atomic writer omits parent-directory fsync

**Severity: P2 (conditional on power-loss durability requirements)**  
**Files / symbols:**
- `src/mimi/skill/provenance.py::write_json_atomic()` — lines 541–558.
- `src/mimi/skill/state.py::save_skill_state()` — lines 82–83.
- Contrast: `src/mimi/xuat/archiver.py::_durable_write_bytes()` — lines 138–151.

### Verified mechanism

`write_json_atomic()` writes a sibling temp file, flushes it, calls `os.fsync()` on the temp-file descriptor, then calls `os.replace(tmp_path, path)`. It does not fsync the containing directory after the rename. The same repository's `_durable_write_bytes()` explicitly calls `_fsync_dir(path.parent)` after `os.replace()`.

### Risk / uncertainty

This is not an ordinary process-crash bug: the Python process can return successfully and the rename is visible. The unclosed durability window is a machine/kernel crash or sudden power loss in which file data was synced but directory-entry metadata for the rename was not. Depending on filesystem and mount semantics, the last state file may fail to survive reboot or the prior name may reappear. I did not perform a power-cut test and cannot claim that this loss has occurred in the user's environment.

### Recommendation

After `os.replace()`, fsync the parent directory on supported POSIX platforms, using the same helper as the v2 recovery writer. Consider sharing one durability primitive so normal state saves and journal roll-forward have consistent durability guarantees.

## S2-04 — Inventory has no explicit enemy-ID veto after positive evidence collection

**Severity: P2 conditional; verify against the real derived DB**  
**Files / symbols:**
- `src/mimi/skill/inventory.py::build_skill_inventory()` — lines 389–407.
- `src/mimi/extract/relations.py::PlayableEvidence` / `PlayableEvidence.is_playable()` — lines 206–232.
- `src/mimi/extract/relations.py::build_relation_graph()` enemy ownership path — lines 337–369.

### Verified mechanism

`build_skill_inventory()` obtains `collect_playable_evidence(conn)` and admits each `unit_data` row whenever `evidence.is_playable(uid, has_comment=...)` returns true. `PlayableEvidence` only tracks positive profile, dialogue/background, and `unit_skill_data`-with-comment evidence. It does not carry or consult `enemy_unit_ids`.

Separately, `build_relation_graph()` reads `unit_enemy_data` into `enemy_unit_ids` and uses that set to assign enemy skill ownership when a UID is not already in `playable_unit_ids`. That enemy classification is not connected to the skill inventory gate above.

Therefore an ID present in `unit_enemy_data` will still be admitted to skill inventory if it also has a positive evidence row (for example, profile evidence or eligible dialogue/comment evidence). This is a real omission of a negative enemy-membership check in this gate.

### Risk / uncertainty

The ZIP does not include the MasterDB/derived SQLite corpus needed to determine whether enemy UIDs overlap the positive evidence sets in the actual target dataset, or whether such overlaps represent intentional playable/enemy dual roles. A strictly enemy-only row with no positive evidence remains excluded by the current `is_playable()` predicate. I therefore do **not** claim that an enemy-only record is currently leaking from the shipped database.

### Recommendation

Clarify the intended policy for UIDs present in both `unit_enemy_data` and positive playable-evidence tables. If enemy-table membership is intended to be a hard exclusion, pass enemy IDs into the inventory gate and add explicit regression fixtures for (1) enemy-only UID, (2) enemy UID with positive profile/dialogue evidence, and (3) explicitly allowed dual-role UID.

---

# Focus-area review — no defect established

## 1. v2 skill receipt journal, staged bytes, roll-forward, and isolated packs

**Relevant symbols:** `src/mimi/ops/collector.py::reconcile_skill_journal()` and `collect()`; `src/mimi/skill/workflow.py::commit_skill_answers()`.

The transaction boundary is deliberately split between SQLite receipts and the filesystem state file, with a durable roll-forward journal bridging them:

1. `collect()` records the live state file SHA-256 before verification (`collector.py:716–719`).
2. For v2, `commit_skill_answers()` is called with `state_path=None` (`collector.py:765–773`), so the workflow mutates the in-memory state but does not independently write the live file.
3. A staged file is serialized using `save_skill_state()` and its exact bytes are read back (`collector.py:847–854`). The journal stores the exact UTF-8 state text, before/after hashes, resolved state path, and receipt-value hashes.
4. In the same SQLite transaction, the code rechecks that the live state hash still equals the original before hash, writes isolation/receipt records, and inserts the journal (`collector.py:823–859`).
5. After commit, `reconcile_skill_journal()` checks the stored after-bytes hash, resolved path, and every referenced receipt hash (`collector.py:480–502`). If the live file is still at `before_sha256`, it rolls forward the stored exact bytes through `_durable_write_bytes()`; if already at `after_sha256`, it accepts the completed write. Any third hash results in `ValueError("Skill state drift during journal reconciliation")`; it does not overwrite that third-party version (`collector.py:503–508`).

This gives the expected crash cases:

- Crash before the SQLite transaction commits: no committed journal/receipt set exists; the live state has not yet been changed by the v2 path.
- Crash after SQLite commit but before state replacement: the journal remains and a later `collect()` calls reconciliation before processing (`collector.py:529–531`); it rolls forward from the recorded before-hash.
- Crash after state replacement but before journal deletion/SQLite commit: on retry, the current hash equals the after-hash, so the journal is finalized without rewriting state.
- External edit/drift to a third version: reconciliation fails closed and preserves the journal instead of overwriting the external state.

**All-isolated packs:** `collector.py:798–808` permits a pack with isolated records and no translated IDs (`ids` empty, `isolated` non-empty); `all(iid in verified_set for iid in ids)` is true for the empty list, so the pack receives a receipt whose targets are marked `ISOLATED`. The isolation evidence is recorded in the same transaction (`collector.py:838–846`). Because `total_verified` is zero, no state-after journal is created and the state file is not rewritten (`collector.py:847–861`). The focused isolation tests passed. I found no v2 journal defect in this path.

**Caveat:** a missing state file or third-party state drift leaves the journal unreconciled and blocks the next collection. That is a fail-closed recovery state, not evidence of silent overwrite or corruption. The operator must restore/reconcile the intended state version.

## 2. `dotnet.py` / `compiler.py`: PowerShell transport, timeout, mismatch handling, and escaping

- `src/mimi/skill/dotnet.py::run_batch()` encodes the PowerShell script as UTF-16LE before Base64 for `-EncodedCommand` (`dotnet.py:33–40`), and separately passes JSON payload bytes as Base64 of UTF-8. The PowerShell script decodes the payload with strict UTF-8 (`dotnet.py:14–16`) and returns JSON through UTF-8 bytes wrapped in Base64 (`dotnet.py:23–25`). The non-ASCII sentinel `かな►％` is echoed and checked (`dotnet.py:9`, `43–44`). The encoding layers are internally consistent; no UTF-8/UTF-16LE inversion was found.
- The .NET matcher uses a 250 ms regex timeout (`dotnet.py:10`, `17–20`) and the subprocess uses a 60-second deadline (`dotnet.py:11`, `37–41`). Missing host is surfaced as `NO_DOTNET_HOST` (`dotnet.py:29–32`); timeout and nonzero process outcomes are exceptions, not normal mismatch rows.
- The standalone verifier in `ops/protocol.py::_verify_skill_dotnet_cases()` distinguishes inability to run/parse the validator (`ValidatorUnavailableError`, lines 1145–1178) from a successfully run validator returning an unexpected match/group/replacement (`VALIDATOR_REJECTED`, lines 1179–1194). `workflow.commit_skill_answers()` calls `dotnet.run_batch()` before changing group status or saving state (`workflow.py:526–552`), so host unavailability propagates before the answer mutation is persisted. The state sync/reassembly path retains pending state after transient validator failure and can retry later; no silent downgrade to a successful regex check was found.
- `compiler.py::en_to_dotnet_replacement()` validates placeholder indices/counts, rejects raw .NET capture syntax, and doubles literal dollars before converting `{n}` references (`compiler.py:111–164`). Rich-tag validation, TL Note/XU003 checks, and Japanese-character rejection happen before compilation. The private-sentinel round-trip flaw is separately reported as S2-02.
- The collision false-negative in S2-01 is the material overlap issue. I did not find a second collision defect in replacement-overlap handling.

**Environment limitation:** the host-dependent branches were not validated against an actual installed PowerShell/.NET runtime in this container. The observed test failures at `NO_DOTNET_HOST` are environment limitations, not proof that the Windows/macOS host implementation is defective.

## 3. `state.py` / `metadata.py`: hashes, no-retranslation patching, assembly modes, folding, and metadata guards

- The state builder computes `jp_text_sha256` from lookup hashes, capture-layout signature, and JP clause text/kind/placeholders (`state.py:523–538`). It computes `facts_sha256` separately from cast time and agreed per-clause facts such as duration/radius/range, JP duration status, disputes, and omitted disputed fields (`state.py:539–556`). This separation supports reuse of stored English when only balance-derived facts change.
- Existing verified `clause_v1` groups with unchanged JP hash and unchanged facts hash reuse prior `en_text` and `clause_en` (`state.py:811–842`). If JP text is unchanged but the facts hash or assembly version changes, the sync deterministically rebuilds from stored `clause_en`, recompiles, and schedules .NET re-verification without an LLM call (`state.py:843–882`). A transient validation problem leaves a `STALE`/`reassembly_pending` record rather than silently marking it verified. I found no reason that a balance-only patch forces retranslation.
- `assembly_mode` is explicitly branched: clause submissions are recorded as `clause_v1` with the assembly version and `clause_en`; whole-popup legacy answers are marked `legacy_whole` with version 0 (`workflow.py:551–561`). The sync logic defaults missing legacy mode to `legacy_whole` (`state.py:803`) and does not silently reinterpret a legacy answer as clause-based.
- `metadata.py::infer_verified_constant_value()` only folds the documented empirically verified zero-scale formulas for action types 10, 16, 38, 72, and 96 (`metadata.py:83–123`). It does not generally fold unverified numeric action types. `const_value` is retained as metadata in facts/consensus (`metadata.py:270`, `367`, `443`, `456`, `490`); I did not find it being emitted as a clause metric tag by the standalone assembler, so it does not appear to affect reassembly output/hash reuse.
- `depend_action_id` is resolved only when the dependency ID exists exactly once in the popup (`metadata.py:143–183`); missing/external and duplicate IDs are counted and dropped rather than guessed. Hidden metric routing uses dependency-slot links and cycle/ambiguity guards (`metadata.py:284–355`). Cross-owner fact aggregation requires agreement and records disputes when fields disagree (`metadata.py:441–460`, `490–506`).
- `target_range` is not emitted just because the numeric DB field is nonzero. It is combined with `target_count`, `target_area`, and explicit JP AoE/single-target/full-field wording (`metadata.py:214–235` and following gate); target-area enums are not mistaken for spatial range. The code comments indicate `target_count=99` means unlimited targets in range and `target_area=3` is entire battlefield, not local AoE.
- For action type 35, duration is sourced from the configured action-value index, but suppressed if `action_value_4 < 0`, the JP description contains `消費`, or duration is at least 180 seconds (`metadata.py:193–206`). Type-35 local range is generally suppressed for non-AoE text; explicit JP `範囲` is used as a positive override in the subsequent target-range gate, so I did not treat that as an inconsistency.
- The exact identifier `common_slots` does not occur in the inspected skill modules or protocol. The implementation instead works from observed per-owner slot/visible-clause sets and carries forward only agreed facts. Without the referenced Slice 2 design contract, absence of a field named `common_slots` is not sufficient to call this a defect.

## 4. `reconstruct.py`, `inventory.py`, `provenance.py`, `assembly.py` versus standalone protocol

- `src/mimi/skill/assembly.py` imports/re-exports the canonical `assemble_popup_v2`, metric formatting, clause classification, number formatting, duration inspection, and sanitization helpers directly from `mimi.ops.protocol` (`assembly.py:10–37`). There is no separate assembler fork in this module to drift from the standalone protocol implementation.
- `reconstruct.py` uses a small set of hardcoded confirmed references and explicitly labels its Python reference parity result as Python-only; it does not claim Python samples establish .NET parity. The authoritative .NET validation remains in the separate verifier path. I found no silent substitution of Python-only reference checks for the runtime validator.
- `inventory.py` uses the shared playable-evidence predicate and builds stable inventory/census output; the enemy-membership caveat is S2-04. The inventory code otherwise checks derived DB provenance/schema before scanning (`inventory.py:382–388`).
- `provenance.py` validates safe output location and DB-derived provenance; no path traversal or DB overwrite issue was reproduced in this segment. Its temp-file durability gap is S2-03.
- `cli.py` command dispatch and the inspected read/write boundaries revealed no additional issue worth reporting.

---

# Recommended order of remediation

1. **Fix S2-01 first.** A global false-negative in collision prevention can lead to runtime rule ambiguity and silent mis-translation. Use an exact overlap/intersection algorithm for the supported grammar or fail closed.
2. **Fix S2-02.** Make replacement decoding lossless for arbitrary accepted text; add a codec round-trip regression fixture containing the present sentinel.
3. **Close S2-03** if the product promises crash/power-loss durability for skill-state saves. Reuse the directory-fsync path used by journal roll-forward.
4. **Resolve S2-04 with a real MasterDB census** and a documented dual-role policy before adding an unconditional enemy veto.

## Final disposition

**Do not describe this audit as a clean pass.** The v2 transaction journal and state/facts reassembly design look robust under inspected control flow, but the collision guard has a reproducible false-negative (P2), and the replacement decoder has a reproducible silent corruption case (P3). The two conditional risks should be closed or explicitly accepted based on the production DB and durability requirements. PowerShell-dependent tests still need to run on a machine with the supported host installed.
