# Segment 4 — Independent Adversarial Code Audit

**Repository:** `ImaterialC/Leave-it-to-Mimi`  
**Requested baseline:** `main` at `e060246a12004d0da7104e2b89dec75d844b3c4d`  
**Audited input:** uploaded `Leave-it-to-Mimi-main.zip`  
**Audit date:** 2026-12-27  
**Scope:** the 15 requested modules under `src/mimi/workpack/` and `src/mimi/ops/`.

## Executive summary

I found **three confirmed runtime defects** and **one confirmed test/pin drift**:

| ID | Severity | Finding | Primary impact |
|---|---|---|---|
| S4-01 | **P1** | NGUI color-tag-prefixed worker wire arrays evade the wire-echo guard | A protocol array can pass all translation validation gates and be stored as clean/reviewed text. |
| S4-02 | **P2** | Effective-key linked aliases are checked against the representative's raw local Assignment key | Valid fan-out targets with newline-normalized but different raw Japanese are held and not imported. |
| S4-03 | **P2** | Splitter commits DB rows/latest-generation metadata before writing pack files and manifests | A filesystem failure leaves committed OPEN workpacks pointing at missing files. |
| S4-04 | **P2** | Shipped lexicon digest pin in a Slice 3 test is stale | The focused regression suite is red despite a valid lexicon load and expected form count. |

**No P0 was found.** I found no demonstrated silent overwrite of a current-source `APPROVED`, human-origin, or current-source `REVIEWED` translation in the importer fan-out path. The read-only mining paths inspected did not contain a write path.

The uploaded ZIP has **no Git metadata**. The findings below are verified against the uploaded source snapshot, but I cannot independently certify that the ZIP is byte-identical to the requested Git commit. The archive also lacks the live workspace database and pilot output, so the reported `587 aligned / verified=0` runtime statistic cannot be reproduced from this artifact.

---

## Confirmed findings

### S4-01 — NGUI color-tag-prefixed protocol echo bypasses the wire guard

**Severity: P1 — validation bypass; protocol data can be imported as a clean translation.**

**Files and symbols**

- `src/mimi/workpack/validator.py:44-61` — `_WIRE_ECHO_RE`, `detect_wire_echo_leak()`.
- `src/mimi/workpack/validator.py:313-332` — Gate 4 invokes the detector.
- `src/mimi/workpack/importer.py:1057-1061` — fan-out invokes the detector before validation.
- `src/mimi/ops/protocol.py:831-848` — the protocol-side duplicate detector has the same pattern.

**Verified in code / reproduction**

The regex is anchored at the start of the candidate line (`^`) and recognises the protocol-array prefix, but `detect_wire_echo_leak()` only removes JSON fences and quote/backtick wrappers. It does not skip valid leading NGUI tags such as `[FF0000]`.

Reproduction:

```python
jp = '[FF0000]こんにちは[-]'
en = '[FF0000]["batch","x"][-]'
```

Observed results from the uploaded source:

- `workpack.validator.detect_wire_echo_leak(jp, en)` returns `None`.
- `ops.protocol.detect_wire_echo_leak(jp, en)` also returns `None`.
- `extract_rich_tags(jp)` and `extract_rich_tags(en)` are both `['[FF0000]', '[-]']`.
- A full `validate_translation()` call using this JP/EN pair and matching `tags_json` returns **`ok=True` with no errors or soft flags**.

The failure mechanism is deterministic: the regex sees `[FF0000]` at character zero rather than the nested `[` beginning `"batch"`, and does not search beyond the color tag. Because the source already contains the same valid NGUI open/close tags, Gate 3's tag parity does not reject the example; Gate 4's detector is the remaining intended wire guard.

The importer performs this same check at `importer.py:1057`, then calls `validate_translation()` at `1119-1129`. With `promote_clean=True`, the importer selects `REVIEWED` at `1175-1176` and writes the candidate at `1187-1197`. Therefore this is not merely a warning/reporting weakness: the crafted wrapped protocol payload can traverse the normal clean-import path.

**Test coverage gap**

`tests/test_slice2a_host_isolation.py:40-50` covers the 13 protocol keywords, bare `[1,...]` arrays, quote/fence wrappers, source-side `[FF0000]` presence, and false-positive exclusions. It does not test an NGUI opening tag preceding the protocol array in the English candidate on the same line.

**Recommended correction**

Recognise and step over valid leading NGUI tag tokens before testing for the wire-array prefix, or scan the candidate line for a protocol array after a sequence of recognised markup tokens. Keep the Japanese verbatim exemption scoped to the actual candidate wire payload; do not solve this by stripping arbitrary square-bracket content. Add a regression using the exact source/translation pair above and assert that both detector copies reject it. Consider consolidating the duplicate implementation so the importer, validator, and worker protocol cannot drift.

### S4-02 — Effective-key-linked aliases are passed through the representative's raw Assignment key

**Severity: P2 — valid fan-out targets fail closed and remain untranslated.**

**Files and symbols**

- `src/mimi/workpack/splitter.py:604-628` — `plan_workpacks()` deduplication by `effective_ksha()` and `_linked_entries` accumulation.
- `src/mimi/ops/manifest.py:336-373` — `packet_assignment()` creates the local `Assignment` for packet representatives only.
- `src/mimi/workpack/importer.py:828-835` — linked targets are prepared with the representative ID.
- `src/mimi/workpack/importer.py:892-907` — local Assignment verification checks representative entries only.
- `src/mimi/workpack/importer.py:1021-1070` — fan-out passes each target's raw JP key to `finish()` using the representative ID.
- `src/mimi/glossary/assignment.py:242-259` — `Assignment.finish()` requires exact equality with the stored raw key.

**Verified in code / reproduction**

The splitter links literal rows by `effective_ksha(row, nl)`, without requiring their raw `decoded_jp` strings to be equal. The default LHS newline-strip policy includes `unit_data.comment` (see `src/mimi/config.py:143-148`). Thus two rows can intentionally share an effective XUnity key while retaining different raw Japanese strings.

The local Assignment is built from `pack['entries']`, which contains representatives, not all linked rows (`manifest.py:342-371`). During import, each linked row is then passed to:

```python
local_assignment.finish(
    tgt.rep_eid,
    escape_xuat_field(decoded_jp, is_key=True),
    ...,
)
```

`Assignment.finish()` immediately returns `hold` when `self.original[line_id][0] != key` (`assignment.py:257-258`). The linked alias's raw key is therefore compared against the representative's raw key, not against a per-alias Assignment record.

Minimal reproduction using the default newline policy:

- Representative: `unit_data.comment`, JP `"あ\n\nい"`.
- Alias: `item_data.description`, JP `"あい"`.
- `effective_ksha()` is equal for both rows.
- Build the local Assignment ledger using the representative's escaped raw key.
- Call `finish("rep", escape_xuat_field("あい", is_key=True), ...)`.
- Observed result: `status='hold'`, `hold_reason='unknown line or changed key'`.

The importer catches this at `1069-1083`, records `ASSIGNMENT_HOLD`, and skips the alias. It does not overwrite the target's existing translation, so the failure is fail-closed; nevertheless, the feature deliberately links these rows and then cannot complete fan-out for the raw-different members.

**Recommended correction**

Make the local Assignment proof cover each linked target's own raw source and relevant per-target context, or store/replay a separately verified target ledger. Do not simply replace the alias key with the representative key and bypass source verification: that would erase the exact-key safety check which currently protects `finish()`.

Add an end-to-end regression where `plan_workpacks()` produces a cross-field effective-key group with different raw Japanese, dispatch packet assignment, and import fan-out. Assert that each target either passes its own Assignment proof or is deliberately not linked at planning time.

### S4-03 — Splitter commits database state before filesystem artifacts exist

**Severity: P2 — generation metadata and OPEN workpack rows can reference missing pack files.**

**Files and symbols**

- `src/mimi/workpack/splitter.py:939-1094` — `split_workpacks()` inserts workpack rows/items/bindings and saves latest-generation metadata inside `store.transaction()`.
- `src/mimi/workpack/splitter.py:1096-1127` — filesystem artifacts and manifests are written only after that transaction exits.
- `src/mimi/workpack/binding.py:308-317` — `save_latest_generation_meta()` persists the latest-generation pointer.

**Verified in code / reproduction**

`split_workpacks()` creates the database records, immutable binding records, and `meta['workpack_latest_generation']` inside the transaction. The transaction exits at line 1094. Only afterwards does the function create directories, write JSON/prompt files, and then write the generation and current manifests (lines 1096-1127).

I reproduced this against a temporary fixture workspace by replacing `splitter._atomic_write_text` with a function that raises `OSError('simulated disk full')` on the first write. After `split_workpacks()` raised:

- `workpacks` contained **1** committed row.
- `workpack_items` contained **2** committed rows.
- `meta['workpack_latest_generation']` pointed at generation `g0001` and its workpack ID.
- No workpack JSON, prompt, or manifest artifact existed; only the created directories remained.

The per-file atomic writer does not provide transactionality across the DB and the full artifact set. A failure after the DB commit leaves an OPEN workpack whose required source artifact does not exist, and the latest-generation pointer has already advanced.

**Recommended correction**

Use a recoverable publish protocol. For example, write the complete generation into a staging directory first, verify all expected artifact hashes, then publish it and mark the database generation complete/latest. Alternatively, persist a `PREPARING` generation and implement startup/retry reconciliation that either completes the artifact set or rolls back the associated rows and latest-generation metadata. Do not leave the latest pointer referring to an incomplete generation.

### S4-04 — The shipped lexicon digest pin in the Slice 3 regression test is stale

**Severity: P2 — deterministic regression suite/CI gate failure; no runtime lexicon parse failure demonstrated.**

**Files and symbols**

- `tests/test_slice3_five_class_safety_and_lexicon.py:104-108` — `test_shipped_lexicon_loads_with_expected_digest_and_scope()`.
- `src/mimi/config.py:128-138` — `_parse_lexicon()` and `load_lexicon()` compute the digest from the raw shipped bytes.
- `config/mimi_lexicon.json` — current shipped lexicon input.

**Verified in code / test run**

The test hard-codes digest `39212227cfaee42bce01ced1ce7dd6b6b4f168c27e4121ed488b554d7ad26380`. The SHA-256 of the actual shipped `config/mimi_lexicon.json` bytes, and `load_lexicon().digest`, is `5b714de221b4d04e3bc14ad7e6af221d51a7d78819de30bd2d6250da7c3c12e8`.

The current lexicon loads with `error == ''` and has 96 resolved forms across 29 entries. The focused suite fails solely at the pinned digest assertion in this test; this is consistent with a changed lexicon whose regression pin was not updated. The digest is also included in `current_matcher_version()`, so current workpack bindings correctly identify the actual file bytes; this finding is the stale expected test value, not evidence that the loader is hashing incorrectly.

**Recommended correction**

Confirm the lexicon change is intentional and reviewed, then update the pinned digest in the test to the actual expected revision. If the old digest is intended as an immutable baseline, restore the corresponding lexicon bytes instead. Do not remove digest pinning.

---

## HYPOTHESIS / UNVERIFIED — Slice 4 donor mining `verified=0` despite 587 structural alignments

**Not a confirmed defect; the live donor database and pilot report were not included.**

Relevant code:

- `src/mimi/ops/boss_pilot.py:93-151` — `mine_reviewed()`.
- `src/mimi/workpack/boss.py:123-149` — `align_reviewed()`.
- `src/mimi/workpack/boss.py:152-170` — the exact `_WITNESSES` mapping and `verified_wording()`.

`screen['aligned']` is incremented immediately after structural alignment succeeds (`boss_pilot.py:133`). It is **not** a semantic-verification count. A candidate is added to `verified` only if:

1. all preceding ownership, source, review provenance, managed Enemies, formatting, and validation checks pass;
2. structural headings/bullets align in order;
3. the exact `(heading, Japanese bullet body)` is accepted by `verified_wording()`; and
4. the English body exactly equals one of the nine `_WITNESSES` values, with number and signature parity.

`verified_wording()` also rejects an empty heading. The 587 aligned candidates can therefore all remain unverified without indicating a bug in alignment: common wording variants, punctuation differences, continuation text, unheaded bullets, altered numbers/signatures, or conflicting donor variants are intentionally not accepted. The code separately records `semantic_review_required` and `conflicting` counts (`boss_pilot.py:139-150`). Those counters are the first diagnostics to inspect in the actual pilot report.

**Do not relax the witness rule to accept structural alignment alone.** That would turn reviewed formatting/alignment into an unsupported semantic proof. Safe expansion should be through a curated, reviewed list of additional exact witnesses, backed by independent source/translation evidence. The ZIP does not include the live 587-candidate data or its detailed counters, so attributing the zero to a specific candidate mismatch would be speculation.

---

## Additional verified controls — no finding raised

### Importer precedence and protected-row monotonicity

`src/mimi/ops/isolation.py:135-155` defines the precedence ranks. A current-source nonblank `APPROVED` or human-origin row ranks `0`; current authoritative `REVIEWED`, global-masterdb, deterministic, and other non-seed `REVIEWED` rows rank `1` through `4`. Stale-source or empty rows fall out of the protected range.

`src/mimi/workpack/importer.py:1030-1038` re-reads each fan-out target inside the write transaction, checks its live source SHA, and recomputes the rank. `1141-1151` preserves protected rows instead of upserting them. `store.upsert_translation(... allow_overwrite_protected=False)` adds a second guard at `1187-1197`. I found no confirmed current-source protected-row downgrade/overwrite in this path.

### Wire detector coverage that does work

The 13 configured protocol keywords are present in `_WIRE_ECHO_RE` (`validator.py:44-48`), and bare `[1,...]`-style payloads are caught. The JP substring exemption is present and the targeted tests exercise it. The uncovered case is a protocol array prefixed by a valid NGUI tag on the same line (S4-01).

### Local Assignment tamper resistance and warning digest binding

`Assignment.from_local_state()` checks schema, glossary/DB/resolved-unit/workpack binding fields, reconstructs canonical substitution state, and rejects tampering (`src/mimi/glossary/assignment.py:372-440` onward). The test suite exercises altered/missing ledgers. S4-02 is specifically the linked-target/raw-key mismatch after a valid representative ledger has been loaded; it is not a tamper-verification bypass.

`src/mimi/workpack/warning_review.py:84-123` binds sorted warning hits and live context into the digest/fingerprint. `_validate_ack_dict()` re-computes the warning digest and fingerprint (`178-285`), and `verify_warning_ack()` compares all live bound fields (`337-371`). The validator recomputes the current warning digest/fingerprint from the current translation and glossary context (`validator.py:364-406`). I found no digest/hash mismatch in this core acknowledgment path.

### Five-Class/deterministic literal safety and compatibility

`src/mimi/workpack/deterministic_rules.py:292-355` conservatively parses Shadow subjects (up to six), rejects ambiguous parses, and segments effect chains including the 6★ line-wrap case. Tests cover 1–6 subjects, reject 7 and malformed/ambiguous chains, and exercise the multi-clause and newline-wrap cases.

`src/mimi/workpack/materialize.py:209-232` requires current source SHA, zero residual JP/protocol residue, rich-tag/placeholder parity, Global validation, and codec round-trips for both raw JP and effective LHS. `_check()` binds deterministic references to `literal:v2`, rule digest, family, source hash, glossary/resolved-unit binding, lexicon digest where applicable, and EN hash (`materialize.py:436-460`). `_proofs()` prepares decisions before mutation and checks owner conflicts; `_apply()` rechecks `data_version` and protected/worker-owned states (`493-559`). The legacy `literal:v1` path is accepted as already-current only when the exact recomputed English still matches; it is not treated as a refreshable v2 proof. The relevant Slice 3 tests passed apart from S4-04.

### Planner parity

`split_workpacks()` calls `plan_workpacks()` with the same planning inputs (`splitter.py:895-915`). The Slice 1 parity tests compare deterministic plans, generated workpack content, links, and deferred counts; they passed. The parity result does not cover the separate DB/filesystem publication ordering defect in S4-03.

### Boss grammar, graph costs, replay, and literal assembly

- `parse_comment()` records source offsets and verifies exact re-join of the raw JP (`boss.py:55-116`). It rejects unsupported line breaks/ambiguous structures rather than silently normalizing them.
- `align_reviewed()` is explicitly structural, checks heading/bullet order, and rejects missing/extra mechanics and ambiguous continuations (`boss.py:123-149`).
- `verified_wording()` is a separate exact semantic gate (`boss.py:152-170`).
- `plan_graph()` computes marginal savings with the parent answer-shape change included, charges shared child cost, and removes parents when marginal cost is not beneficial (`boss_graph.py:39-88`). The adversarial randomized cost check run during this audit found no `after > before` violation across 20,000 generated graph cases.
- `replay()` rejects stale/unknown bindings and answer keys, permits at most one repair after an initial invalid attempt, and freezes successful answers (`boss_graph.py:91-120`).
- `assemble()` requires exact span IDs and lossless source spans, validates every generated/reused bullet, checks signatures/numbers/format/structure for all owners, and emits one codec-checked literal (`boss.py:207-249`). No non-literal assembly path was found.

### Read-only mining and deterministic pattern scan

`mine_patterns()` acquires master/workspace read snapshots and compares configured inputs before returning (`src/mimi/ops/mine_patterns.py:34-80`). `mining_inventory.snapshot()` opens SQLite in read-only mode, enables `query_only`, avoids creating sidecars on idle DBs, refuses rollback/incomplete sidecar states, pins a read transaction, and compares fingerprints after the scan (`mining_inventory.py:29-53`). `inventory()` restores `text_factory` in a `finally` block (`155-165`). `mining_baseline.baseline()` uses planning/projection rather than dispatch, and `pattern_scan.scan()` computes deterministic in-memory classifications; I found no write operation in the five requested mining modules. The focused tests for read snapshots, WAL handling, drift detection, and deterministic scan passed.

### Boss-pilot validation metadata hardening note

`boss_pilot._validated()` (`src/mimi/ops/boss_pilot.py:74-86`) accepts stored `validation_json` based on `ok is True` and simple warning-review booleans; it does not independently re-run the warning digest/fingerprint verification done by `warning_review.py`. `mine_reviewed()` does additionally re-check current source/provenance, compare against the managed Enemies file, run `validate_global_translation()`, and require an exact semantic witness before a candidate can be admitted. I did not establish a normal workflow that makes stale warning metadata pass all those gates and produce unsafe wording, so this remains a **P3 hardening hypothesis**, not a confirmed finding. A live validation recomputation or explicit fingerprint check would make the provenance contract clearer.

---

## Test execution

**Focused Segment 4 / adjacent regression command**

```text
PYTHONPATH=src pytest -q \
  tests/test_pr8c_audit_hardening.py \
  tests/test_post_pr9_stability_and_wire.py \
  tests/test_slice3_five_class_safety_and_lexicon.py \
  tests/test_slice4_boss_decomposition.py \
  tests/test_slice1_mine_patterns.py \
  tests/test_slice2a_host_export.py \
  tests/test_slice2a_host_isolation.py \
  tests/test_boss_desc_alignment.py
```

Result: **127 passed, 1 skipped, 1 failed** in 6.00 seconds. The only failure is S4-04, the pinned lexicon digest assertion at `tests/test_slice3_five_class_safety_and_lexicon.py:106`.

Additional ad hoc reproductions performed:

- NGUI-prefixed protocol payload: both detector copies return `None`; full `validate_translation()` returns `ok=True` with matching NGUI tag metadata.
- Effective-key alias: `effective_ksha()` values match but `Assignment.finish()` returns `hold / unknown line or changed key` for the linked alias.
- Splitter publication failure: injected first-write `OSError`; committed DB rows and latest-generation metadata remain while generated pack files/manifests are absent.

A broader repository run was also attempted with `--maxfail=5`; it reached 232 passing / 1 skipped before stopping on five failures in unrelated PR6/PR8 test areas, including the missing `.NET` host environment. Those failures are not attributed to the requested Segment 4 modules.

---

## Final disposition

Prioritise **S4-01** first because it can turn a wire payload into a clean imported translation. Fix **S4-02** before relying on newline-normalized cross-field fan-out with local Assignment enabled. Fix **S4-03** to make workpack generation recoverable after I/O failure. Resolve **S4-04** by confirming the intended lexicon revision and reconciling the digest pin.

No source files in the uploaded repository snapshot were modified during this audit.
