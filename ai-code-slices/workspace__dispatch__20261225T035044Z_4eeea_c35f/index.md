# `workspace/dispatch/20261225T035044Z_4eeeac4f2234/out/w01/helper.py` — 2871L | 116.9 KB | `python_ast` (valid) | Base: `9819c5d` | sha256-lf:8d58ad9e036b
> Cite original lines (`orig_line = slice_start + local_line - 1`).

## Context
- **Imports:** `argparse`, `base64`, `json`, `os`, `re`, `shutil`, `stat`, `subprocess`, `sys`, `tempfile`, `zipfile`, `collections`, `contextlib`, `hashlib`, `pathlib`; 2 deferred

## Slices

| # | Slice | Orig Lines | KB | Span |
|---:|---|---:|---:|---|
| 1 | [`01_L1-382.py.txt`](01_L1-382.py.txt) | 1-382 | 16.1 | module: `digest`..`packet_type` (12) |
| 2 | [`02_L383-850.py.txt`](02_L383-850.py.txt) | 383-850 | 18.6 | module: `id_field_for`..`format_clause_metric_tags` (23) |
| 3 | [`03_L851-1317.py.txt`](03_L851-1317.py.txt) | 851-1317 | 18.5 | module: `_insert_metric_tags`..`_valid_batch_receipt` (20) |
| 4 | [`04_L1318-1780.py.txt`](04_L1318-1780.py.txt) | 1318-1780 | 17.5 | module: `_read_cache_doc`..`_render_window_lines` (22) |
| 5 | [`05_L1781-2253.py.txt`](05_L1781-2253.py.txt) | 1781-2253 | 19.1 | module: `_build_turn_window`..`_merge_skill_clause_replies` (6) |
| 6 | [`06_L2254-2871.py.txt`](06_L2254-2871.py.txt) | 2254-2871 | 27.1 | module: `_step_agent`..`main` (6) |

## Symbols

### `module`
- `digest` 264-265 [1]
- `encode` 268-270 [1]
- `decode` 273-287 [1]
  - `unique` 274-280 [1]
  - `invalid` 282-283 [1]
- `identifier` 290-301 [1]
- `exact` 304-306 [1]
- `safe_path` 309-321 [1]
- `read` 324-336 [1]
- `atomic` 339-350 [1]
- `lock` 353-368 [1]
- `packet_name` 371-372 [1]
- `response_name` 375-376 [1]
- `packet_type` 379-380 [1]
- `id_field_for` 383-384 [2]
- `item_id_of` 387-389 [2]
- `check_job_hygiene` 392-408 [2]
- `response_digest` 411-415 [2]
- `_strip_markup` 418-419 [2]
- `detect_dummy_translation` 422-434 [2]
- `detect_batch_collapse` 437-454 [2]
- `_lean_entry` 457-461 [2]
- `_lean_glossary` 464-472 [2]
- `_check_glossary_avoid` 475-496 [2]
- `_is_rhs_newline_strip_entry` 499-507 [2]
- `_unexpected_brackets` 510-522 [2]
- `has_unexpected_brackets` 525-527 [2]
- `_format_expected_tokens_hint` 530-534 [2]
- `_check_v4_tokens` 537-564 [2]
- `_rupie_spelling` 567-569 [2]
- `_apply_glossary_auto_swap` 572-642 [2]
  - `_sub_match` 611-616 [2]
- `_mechanical_normalize` 645-733 [2]
  - `_fix_alias_space` 664-666 [2]
- `check_answer` 736-777 [2]
- `format_skill_number` 780-787 [2]
- `classify_skill_clause_kind` 790-799 [2]
- `inspect_jp_duration` 802-827 [2]
- `format_clause_metric_tags` 830-848 [2]
- `_insert_metric_tags` 851-859 [3]
- `assemble_popup_v2` 862-901 [3]
- `sanitize_prior_en` 904-919 [3]
- `check_skill_answer` 922-991 [3]
- `_verify_skill_dotnet_cases` 994-1030 [3]
- `check_response` 1033-1089 [3]
- `_read_child` 1092-1106 [3]
- `_load_assignment` 1109-1117 [3]
- `_load_packet` 1120-1129 [3]
- `load_job` 1132-1134 [3]
- `checkpoint_name_for` 1137-1138 [3]
- `checkpoint_name` 1141-1142 [3]
- `checkpoint_binding_for` 1145-1150 [3]
- `checkpoint_binding` 1153-1154 [3]
- `check_checkpoint` 1157-1200 [3]
- `scan_job` 1203-1230 [3]
- `_scan_agent_index` 1233-1258 [3]
- `_results_dir_fingerprint` 1261-1270 [3]
- `_read_raw_cache_doc` 1273-1281 [3]
- `_valid_batch_receipt` 1284-1315 [3]
- `_read_cache_doc` 1318-1339 [4]
- `_write_cache_doc` 1342-1351 [4]
- `_read_counts_cache` 1354-1356 [4]
- `_write_counts_cache` 1359-1360 [4]
- `_jsonl_dumps` 1363-1368 [4]
- `_jsonl_line_bytes` 1371-1372 [4]
- `_pack_unit_key` 1375-1380 [4]
- `_short_pack_label` 1383-1384 [4]
- `_compact_glossary_tuple` 1387-1418 [4]
- `_entry_jp_text` 1421-1429 [4]
- `_glossary_term_matches_text` 1432-1437 [4]
- `_filter_sliced_packet_glossary` 1440-1457 [4]
- `_merge_window_glossary` 1460-1502 [4]
- `_collect_window_speakers` 1505-1516 [4]
- `_format_tok_label` 1519-1525 [4]
- `_build_window_aliases` 1528-1564 [4]
- `_apply_aliases` 1567-1570 [4]
- `_expand_aliases` 1573-1596 [4]
  - `_rep` 1586-1595 [4]
- `_section_defaults` 1599-1628 [4]
- `_compact_ordinary_row` 1631-1684 [4]
- `_compact_skill_row` 1687-1741 [4]
- `_render_window_lines` 1744-1778 [4]
- `_build_turn_window` 1781-1903 [5]
  - `_jp_len` 1795-1796 [5]
- `_resolve_counts` 1906-1931 [5]
- `_render_batch_view` 1934-1942 [5]
- `_validate_slot_map` 1945-1963 [5]
- `_parse_block_payload` 1966-2102 [5]
  - `_flush` 1991-2007 [5]
- `_merge_skill_clause_replies` 2105-2251 [5]
- `_step_agent` 2254-2579 [6]
- `_read_save_payload` 2582-2596 [6]
- `_save_agent` 2599-2726 [6]
- `agent` 2729-2798 [6]
- `build_return` 2801-2815 [6]
- `main` 2818-2867 [6]

## Warnings
- Part 6 keeps a complete structural span at 618 lines (18 above the 600-line target; within the 10% semantic allowance). Byte and token limits remain enforced.
