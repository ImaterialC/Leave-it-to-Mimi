# `tests/test_worker_protocol_v2.py` — 761L | 35.7 KB | `python_ast` (valid) | Base: `adaef4a` | sha256-lf:8b666ebcf55d
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `subprocess`, `sys`, `pathlib`, `typing`, `pytest`, `mimi`; 13 deferred

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-420.py.txt`](01_L1-420.py.txt) | 1-420 | 17.8 | module: `_write_v2_job`..`test_mid_batch_crash_recovers_and_rejects_conflict` (13) |
| 2 | [`02_L421-761.py.txt`](02_L421-761.py.txt) | 421-761 | 18.0 | module: `test_skill_tail_absorption_and_compact_act_stripping`..`test_skill_metadata_version_refresh_preserves_verified` (16) |

## Symbols

### `module`
- `_write_v2_job` 19-68 [1]
- `_ord_packet` 71-91 [1]
- `_ord_entry` 94-117 [1]
- `_run_worker` 120-128 [1]
- `_fake_skill_group` 131-151 [1]
- `test_agent_preset_and_safety_defaults` 154-164 [1]
- `test_windowing_unit_isolation_hoisting_escaping_and_glossary_dedup` 167-295 [1]
- `test_speaker_isolation_and_window_collapse_guard` 298-325 [1]
- `test_comment_voice_marker_is_scoped_across_mixed_pack_order` 328-346 [1]
- `test_comment_voice_long_guidance_respects_window_byte_boundary` 349-361 [1]
- `test_worker_step_rejects_error_glossary_avoid` 364-373 [1]
- `test_sliced_window_filters_glossary_from_excluded_entries` 376-389 [1]
- `test_mid_batch_crash_recovers_and_rejects_conflict` 392-418 [1]
  - `crash_after_middle` 401-406 [1]
- `test_skill_tail_absorption_and_compact_act_stripping` 421-454 [2]
- `test_select_agent_ordinary_packs_character_boundary` 457-479 [2]
- `test_auto_collect_apply_dispatch_id_fails_closed` 482-485 [2]
- `test_auto_start_soft_entry_limit_stops_only_between_units` 488-499 [2]
- `test_interleave_keeps_skill_owners_together` 502-523 [2]
- `test_fresh_worker_rule_and_hold_progress` 526-544 [2]
- `test_wire_alias_errors_and_invented_brackets` 547-551 [2]
- `test_packet_context_and_unmasked_avoid_rules` 554-577 [2]
- `test_mechanical_normalize_protected_spans_and_rupies` 580-583 [2]
- `test_worker_step_unlinks_only_safe_successful_answer_file` 586-607 [2]
- `test_worker_stale_batch_error_and_json_snippet_are_actionable` 610-627 [2]
- `test_skill_wire_act_filter_and_prompt_recovery_guidance` 630-660 [2]
- `test_skill_placeholder_normalizer_fixes_only_expected_braces` 663-669 [2]
- `test_skill_name_hints_use_nearest_current_rank` 672-695 [2]
- `test_skill_format_normalization_and_metadata` 697-725 [2]
- `test_skill_metadata_version_refresh_preserves_verified` 727-761 [2]
