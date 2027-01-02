# `tests/test_worker_protocol_v2.py` — 764L | 36.0 KB | `python_ast` (valid) | Base: `11ede4a` | sha256-lf:4aa48bbb95ca
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `__future__`, `json`, `subprocess`, `sys`, `pathlib`, `typing`, `pytest`, `mimi`; 13 deferred

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-426.py.txt`](01_L1-426.py.txt) | 1-426 | 18.2 | module: `_write_v2_job`..`test_mid_batch_crash_recovers_and_rejects_conflict` (13) |
| 2 | [`02_L427-764.py.txt`](02_L427-764.py.txt) | 427-764 | 17.8 | module: `test_skill_tail_absorption_and_compact_act_stripping`..`test_skill_metadata_version_refresh_preserves_verified` (16) |

## Symbols

### `module`
- `_write_v2_job` 19-68 [1]
- `_ord_packet` 71-91 [1]
- `_ord_entry` 94-117 [1]
- `_run_worker` 120-128 [1]
- `_fake_skill_group` 131-151 [1]
- `test_agent_preset_and_safety_defaults` 154-164 [1]
- `test_windowing_unit_isolation_hoisting_escaping_and_glossary_dedup` 167-296 [1]
- `test_speaker_isolation_and_window_collapse_guard` 299-329 [1]
- `test_comment_voice_marker_is_scoped_across_mixed_pack_order` 332-350 [1]
- `test_comment_voice_long_guidance_respects_window_byte_boundary` 353-365 [1]
- `test_worker_step_rejects_error_glossary_avoid` 368-379 [1]
- `test_sliced_window_filters_glossary_from_excluded_entries` 382-395 [1]
- `test_mid_batch_crash_recovers_and_rejects_conflict` 398-424 [1]
  - `crash_after_middle` 407-412 [1]
- `test_skill_tail_absorption_and_compact_act_stripping` 427-460 [2]
- `test_select_agent_ordinary_packs_character_boundary` 463-485 [2]
- `test_auto_collect_apply_dispatch_id_fails_closed` 488-491 [2]
- `test_auto_start_soft_entry_limit_stops_only_between_units` 494-505 [2]
- `test_interleave_keeps_skill_owners_together` 508-529 [2]
- `test_fresh_worker_rule_and_hold_progress` 532-550 [2]
- `test_wire_alias_errors_and_invented_brackets` 553-557 [2]
- `test_packet_context_and_unmasked_avoid_rules` 560-583 [2]
- `test_mechanical_normalize_protected_spans_and_rupies` 586-589 [2]
- `test_worker_step_unlinks_only_safe_successful_answer_file` 592-613 [2]
- `test_worker_stale_batch_error_and_json_snippet_are_actionable` 616-632 [2]
- `test_skill_wire_act_filter_and_prompt_recovery_guidance` 635-663 [2]
- `test_skill_placeholder_normalizer_fixes_only_expected_braces` 666-672 [2]
- `test_skill_name_hints_use_nearest_current_rank` 675-698 [2]
- `test_skill_format_normalization_and_metadata` 700-728 [2]
- `test_skill_metadata_version_refresh_preserves_verified` 730-764 [2]
