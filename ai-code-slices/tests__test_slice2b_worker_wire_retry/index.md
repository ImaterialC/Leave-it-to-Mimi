# `tests/test_slice2b_worker_wire_retry.py` — 765L | 33.1 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:2397e72009ab
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `pathlib`, `pytest`, `mimi`, `test_pr7b_live_health`, `test_slice2a_host_export`, `test_worker_protocol_v2`

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-377.py.txt`](01_L1-377.py.txt) | 1-377 | 15.8 | module: `_eid`..`test_finish_blocked_by_hold_and_pending` (15) |
| 2 | [`02_L378-765.py.txt`](02_L378-765.py.txt) | 378-765 | 17.3 | module: `_collapse_pairs`..`test_retry_isolated_real_dispatch_decorates_and_reserves` (15) |

## Symbols

### `module`
- `_eid` 25-26 [1]
- `_args` 29-32 [1]
- `_batch_json` 35-36 [1]
- `_payload` 39-43 [1]
- `_checkpoints` 46-52 [1]
- `_counts_doc` 55-56 [1]
- `test_wire_echo_leak_detection_isolates_and_reports_slots` 62-98 [1]
- `test_rule_rows_suppressed_on_same_ptype_and_reemitted_on_transition` 101-172 [1]
- `test_wire_bytes_measured_and_accumulated_in_cache` 175-188 [1]
- `_skill_packet_with_dotnet` 194-220 [1]
- `test_dotnet_unavailable_fails_before_intent` 223-235 [1]
- `test_dotnet_mismatch_isolates_slot_and_step_still_succeeds` 238-256 [1]
- `test_pending_batch_interrupt_replay_conflict_and_tamper` 262-331 [1]
  - `crash` 276-281 [1]
- `test_corrupt_pending_cache_is_rejected` 334-345 [1]
- `test_finish_blocked_by_hold_and_pending` 348-372 [1]
- `_collapse_pairs` 378-379 [2]
- `test_detect_batch_collapse_threshold_boundaries` 382-400 [2]
  - `pairs` 383-389 [2]
- `test_host_collapse_catches_cross_window_duplicates_worker_misses` 403-440 [2]
  - `window` 419-423 [2]
- `_seed_case` 446-463 [2]
- `_retry_db` 466-478 [2]
- `_eligible_pair` 481-486 [2]
- `test_retry_dry_run_spares_and_counts_without_job` 489-511 [2]
- `test_retry_category_filter_and_empty_selection` 514-535 [2]
- `test_retry_selection_decorates_untrusted_repair_context` 538-567 [2]
- `_fake_auto_start` 570-580 [2]
  - `fake` 571-579 [2]
- `test_retry_reservation_marks_reserved_and_rolls_back_on_interrupt` 583-618 [2]
- `test_retry_skill_missing_state_fails_closed` 621-636 [2]
- `test_retry_skill_states_route_and_select` 639-675 [2]
- `test_isolation_supersede_carries_retry_counters` 678-703 [2]
- `test_retry_isolated_real_dispatch_decorates_and_reserves` 706-765 [2]
