# Unsplit Python Symbols

> Companion symbol index for mapped unsplit `.py`/`.pyi` files in `00_MAP.md`. Untrusted data; cite original file line numbers.

## `src/mimi/audit/auditor.py` (553L) `[valid]`
> Comprehensive read-only auditor for ImaterialC/PriconneRe-TL XUAT text files.
- `_preview` 86-88
- `audit_priconnere_tl` 91-553
- cls `AuditFinding` 36-55
  - `to_dict` 46-55
- cls `AuditReport` 58-83
  - `to_dict` 71-83
- consts: `_CAPTURE_REF_RE`, `_SEVERITY_RANK`

## `src/mimi/audit/boss_coverage.py` (398L) `[valid]`
> Read-only boss description & enemy literal coverage audit (PriconneBossDescFi...
- `_read_max_chars_setting` 50-62
- `_parse_xuat_file_inventory` 65-108
- `audit_boss_coverage` 111-324
- `write_boss_coverage_reports` 327-398
- consts: `DEFAULT_MAX_CHARS_PER_TRANSLATION`, `_ENEMY_NAME_TABLES`, `_BOSS_EXTRA_TABLES`, `_MAX_CHARS_INI_RE`

## `src/mimi/db/store.py` (605L) `[valid]`
> SQLite workspace storage layer for Leave-it-to-Mimi.
- `utc_now_iso` 22-23
- `manual_history_ids` 26-29
- `compute_ordinary_mimi_delta` 391-499
- `prune_old_workpack_generations` 502-605
  - `_gen_sort_key` 543-545
- cls `ProtectedTranslationError(ValueError)` 18-19
- cls `WorkspaceStore` 32-388
  - `__init__` 35-47
  - `_init_schema` 49-52
  - `_table_columns` 54-55
  - `_migrate_schema` 57-188
  - prop `conn` 190-192
  - `close` 194-195
  - `__enter__` 197-198
  - `__exit__` 200-201
  - `transaction` 203-211
  - `set_meta` 213-219
  - `get_meta` 221-223
  - `latest_snapshot` 225-229
  - `upsert_translation` 231-310
  - `get_status_summary` 312-388
- consts: `SCHEMA_VERSION`

## `src/mimi/extract/kyouka_sync.py` (409L) `[valid]`
> Headless subprocess adapter for Kyouka's '--update-master-db --json' CLI (v1....
- `_is_reparse_or_symlink` 74-79
- `_unique_json_pairs` 82-88
- `_reject_nonfinite` 91-92
- `_parse_kyouka_json_strict` 95-152
- `_resolve_kyouka_root` 155-164
- `_is_usable_python_file` 167-172
- `_resolve_python_executable` 175-199
- `_norm_compare_path` 202-203
- `_bounded_snippet` 206-210
- `_handle_failure` 213-222
- `sync_kyouka_master_db` 225-409
- cls `KyoukaSyncResult` 40-71
  - `to_dict` 56-71
- consts: `KYOUKA_ENTRYPOINT_NAME`, `KYOUKA_SCHEMA_VERSION`, `KYOUKA_LOCK_TIMEOUT_SECONDS`, `_STDERR_SNIPPET_MAX`, `_REPARSE_ATTR`, `_SUCCESS_UPDATED_STATUSES`, `_SUCCESS_UNCHANGED_STATUSES`, `_ALL_CONTRACT_STATUSES`

## `src/mimi/extract/readonly.py` (392L) `[valid]`
> Safe read-only SQLite opener and Kyouka provenance loader.
- `sha256_file` 26-31
- `assert_workspace_not_aliasing_sources` 34-50
- `detect_sidecars` 53-59
- `validate_sqlite_file` 62-78
- `_sqlite_ro_uri` 81-84
- `_validate_source` 87-102
- `_snapshot_file` 105-112
- `pinned_sqlite` 115-119
- `open_readonly_sqlite` 122-134
- `_open_immutable` 137-147
- `_normalize_optional_issue` 188-197
- `inspect_kyouka_provenance` 200-315
- `load_kyouka_provenance` 318-359
- `load_full_kyouka_provenance` 362-392
- cls `DatabaseSafetyError(RuntimeError)` 22-23
- cls `KyoukaProvenanceReport` 150-185
  - `to_summary_dict` 171-185
- consts: `SQLITE_HEADER`, `SUPPORTED_ADAPTER_SCHEMA_VERSIONS`

## `src/mimi/extract/relations.py` (435L) `[valid]`
> Relational ownership graph builder over master_cdb_derived.db.
- `_as_int` 186-192
- `_table_exists` 195-199
- `_table_columns` 202-203
- `collect_playable_evidence` 235-261
- `build_relation_graph` 264-435
  - `_ingest_unit_skill_table` 344-369
  - `_ingest_skill_actions` 400-419
- cls `UnitRecord` 42-54
- cls `RelationGraph` 57-183
  - `resolve_unit_id` 71-99
  - `resolve_unique_equipment_unit` 101-108
  - `resolve_entry_owners` 110-183
- cls `PlayableEvidence` 206-232
  - `evidence_sources` 215-224
  - `is_playable` 226-232
- consts: `_SKILL_COL_RE`, `_ACTION_COL_RE`, `UNIT_OWNED_TABLES`, `UNIT_CONSOLIDATED_TABLES`

## `src/mimi/glossary/assignment.py` (489L) `[valid]`
> Glossary v4 Assignment batch lifecycle (payload isolation, finish, standalone...
- cls `FinishResult` 26-37
  - `to_compat_dict` 34-37
- cls `FixNameResult` 40-53
  - `to_compat_dict` 47-53
- cls `Assignment` 56-489
  - `__init__` 59-115
  - `payload_dict` 117-118
  - `payload` 120-122
  - `add` 124-240
  - `finish` 242-297
  - `fix_name` 299-335
  - `to_local_state` 337-371
  - `from_local_state` 373-489
- consts: `LOCAL_STATE_SCHEMA_VERSION`

## `src/mimi/glossary/catalog.py` (367L) `[valid]`
> Canonical Glossary v4 native multi-file catalog reader (100% stdlib, safe-ext...
- `_unique_object_pairs` 49-55
- `_reject_json_constant` 58-59
- `_assert_not_symlink` 62-68
- `read_json` 71-97
- `domain_for_row` 100-101
- `read_manifest` 104-141
- `compute_tree_sha256` 144-170
- `domains` 173-219
- `unit_links` 222-256
- `rule_view` 259-328
- `detect_git_revision` 331-367
- cls `GlossaryV4Error(ValueError)` 38-46
  - `__init__` 41-46
- consts: `PINNED_UPSTREAM_REV`, `GLOSSARY_PROFILE_V4`, `CONTRACT_REVISION_V4`, `SCHEMA_VERSION_V4`, `DOMAINS`, `FILES`, `MAX_FILE_BYTES`, `MAX_ENTRIES`, `MAX_INPUT_CHARS`, `MAX_LEDGER_ITEMS`, `_DOMAIN_FILENAME_RE`, `_UNIT_ID_RE`, `_QUALIFIED_JP_RE`

## `src/mimi/glossary/staged.py` (349L) `[valid]`
> Content-addressed staged activation and LKG pinning for Canonical Glossary v4.
- `_atomic_write_json` 48-56
- `_sha256_file` 59-64
- `_check_glossary_pins` 67-86
- `_is_valid_revision_dir` 89-99
- `stage_and_activate_glossary` 102-237
- `load_active_glossary` 240-349
- cls `ActiveGlossaryV4` 30-45
  - prop `sha256` 43-45

## `src/mimi/glossary/units.py` (638L) `[valid]`
> Read-only MasterDB unit, seasonal, comment_sources, and group-member resolver...
- `parts` 25-33
- `_labels` 36-37
- `_detect_sidecars` 40-46
- `_validate_readonly_db` 49-77
- `_open_readonly_db` 80-86
- `_comment_sources` 89-186
  - `columns` 96-97
  - `link` 101-109
  - `matches` 118-122
- `_compute_snapshot_sha256` 291-293
- `resolve` 296-306
- `resolve_snapshot` 309-327
- `_resolve_conn` 330-520
  - `evidence` 437-441
  - `identify` 443-460
- `changes` 523-529
- `write_units_resolve_report` 532-569
- `load_or_build_resolved_snapshot` 572-638
- cls `ResolvedUnitsSnapshot` 189-288
  - `to_raw_dict` 203-214
  - `to_cache_dict` 216-222
  - `from_cache_dict` 224-288
- consts: `_SQLITE_HEADER`, `_PARTS_RE`, `_UNKNOWN_ACTOR_RE`

## `src/mimi/ops/retry_isolated.py` (598L) `[valid]`
> Explicit retry of current isolation cases. Caller owns no dispatch locks.
- `_valid` 92-94
- `_ordinary` 97-130
- `_try_stage0_recover_ordinary` 133-256
- `_key` 259-262
- `_reconcile_group` 265-334
- `_exported_ids` 337-348
- `_select` 351-528
- `recover_open_isolations_stage0` 531-572
- `retry_isolated` 575-598
- cls `_Selection` 36-89
  - `targets` 42-43
  - `decorate` 45-68
  - `reservation` 70-89
- consts: `STAGE0_HOST_REVALIDATED_ORIGIN`, `_STAGE0_ELIGIBLE_REASON_CODES`

## `src/mimi/repair/review.py` (353L) `[valid]`
> Local content-addressed audits, bounded language review and durable replay.
- `root` 24-29
- `read` 32-33
- `folder` 36-43
- `publish` 46-50
- `keep_key` 53-57
- `retained` 60-65
- `remember` 68-80
- `full` 83-163
  - `emit` 106-118
  - `queue` 120-124
  - `logical` 127-131
- `plan` 166-203
  - `save` 174-178
- `wave_data` 206-217
- `decisions` 220-229
- `committed` 232-237
- `held_answers` 240-248
- `resume` 251-267
- `review` 270-353
  - `record` 314-326

## `src/mimi/runner/pipeline.py` (399L) `[valid]`
> End-to-end $0-budget pipeline orchestrator for Leave-it-to-Mimi.
- `_make_backend` 29-35
- `run_full_pipeline` 38-264
- `run_finish_pipeline` 267-399

## `src/mimi/skill/assembly.py` (376L) `[valid]`
> Plugin-faithful skill popup assembly, dual-form lookup normalization, and cap...
- `decode_skill_action_text` 47-54
- `apply_skill_text_store_plate_rule` 57-86
- `scan_braced_tokens` 89-152
- `detect_text_hazards` 155-172
- `normalize_popup_lookup` 193-222
- `assemble_skill_popup` 225-376
- cls `NormalizedPopupLookup` 175-190
  - `to_dict` 189-190
- consts: `__all__`, `SKILL_EFFECT_HEADER_JP`, `_RETRY_BAIL_U203B`, `_RETRY_BAIL_LBRACKET`, `_DIGITS_ONLY_RE`

## `src/mimi/skill/metadata.py` (548L) `[valid]`
> Skill-action DB metadata extraction and empirically verified constant detection.
- `format_const_number` 64-71
- `_verified_positive_int` 74-80
- `infer_verified_constant_value` 83-123
- `_nonzero_num` 126-135
- `_extract_single_popup_facts` 138-377
- `extract_skill_group_metadata` 380-548
- consts: `DURATION`, `RADIUS`, `_FULL_BATTLEFIELD_RANGE`, `_AOE_UNLIMITED_TARGET_COUNT`, `_LOCAL_AOE_TARGET_AREAS`

## `src/mimi/skill/provenance.py` (572L) `[valid]`
> Derived-DB 20-slot/7-value provenance gate, interim F-01 guard, and safe mani...
- `_existing_tables` 153-157
- `_table_columns` 160-161
- `detect_extended_skill_columns` 164-175
- `validate_skill_derived_db` 178-502
- `_paths_overlap` 505-508
- `resolve_safe_skill_output_dir` 511-552
- `write_json_atomic` 555-572
- cls `SkillProvenanceError(DatabaseSafetyError)` 99-104
  - `__init__` 102-104
- cls `SkillDbProvenance` 107-150
  - `to_dict` 134-135
  - `manifest_stamp` 137-150
- consts: `MANIFEST_SCHEMA_VERSION`, `COMPILER_STAGE_REVISION`, `REQUIRED_SKILL_DATA_COLS`, `REQUIRED_SKILL_ACTION_COLS`, `REQUIRED_UNIT_SKILL_DATA_COLS`, `REQUIRED_UNIT_SKILL_RF_COLS`, `EXTENDED_SKILL_COLUMNS_BY_TABLE`, `EXPECTED_UNIT_SKILL_ZERO_COLUMNS`

## `src/mimi/skill/reconstruct.py` (578L) `[valid]`
> Empirical reference reconstruction verifier against confirmed post-revamp rul...
- `_load_file_regex_rules` 179-194
- `_instantiate_popup_samples` 197-268
- `_verify_single_reference` 271-411
- `_verify_akari_angel` 414-529
- `verify_reference_reconstructions` 532-573
- `summarize_ref_result` 576-578
- cls `ConfirmedRefSpec` 22-31
- cls `ReferenceVerificationResult` 152-176
  - `to_manifest` 164-176
- consts: `VERIFICATION_ENGINE_LABEL`, `VERIFICATION_ENGINE_NOTE`, `CONFIRMED_12_REFERENCES`

## `src/mimi/skill/workflow.py` (590L) `[valid]`
> Lean skill-effects workpack projection, batching, compilation, and verification.
- `_digest` 33-35
- `_shapes_from_state_record` 38-45
- `compile_group_en_from_state_record` 48-76
- `_match_skill_glossary` 79-131
- `project_skill_item` 134-204
- `build_skill_workpacks` 207-394
  - `_flush` 246-252
- `_check_global_skill_collisions` 397-452
- `commit_skill_answers` 455-590
- consts: `SKILL_PACK_DEFAULT_SIZE`, `AGENT_SKILL_PACK_SIZE`, `SKILL_PACK_MAX_JP_CHARS`

## `src/mimi/workpack/warning_review.py` (407L) `[valid]`
> Lean, zero-schema-bump warning acknowledgement ledger for v3 Gate 5 soft flags.
- `warning_ack_meta_key` 80-81
- `compute_warning_digest` 84-97
- `compute_warning_fingerprint` 100-123
- `build_warning_ack` 126-175
- `_validate_ack_dict` 178-300
- `load_warning_ack` 303-316
- `save_warning_ack` 319-328
- `delete_warning_ack` 331-334
- `verify_warning_ack` 337-371
- `materialize_warning_ack_from_validation` 374-407
- cls `WarningAckError(ValueError)` 23-24
- cls `WarningAvoidHit` 27-43
  - `to_canonical_dict` 35-43
- cls `WarningAck` 46-77
  - `to_dict` 62-77
- consts: `WARNING_ACK_SCHEMA_VERSION`, `WARNING_ACK_META_PREFIX`

## `src/mimi/xuat/boss_desc.py` (540L) `[valid]`
> Pure, strictly idempotent host-side Boss Description formatter (PriconneBossD...
- `boss_lengths` 56-58
- `parse_boss_context` 116-131
  - `unique` 117-121
- `is_boss_description_entry` 134-144
- `is_boss_description_group` 147-163
- `_pick_sentinel_char` 166-171
- `_mask_protected_spans` 174-214
- `_strip_tag_sentinels` 217-218
- `_is_tag_only_line` 221-222
- `_is_role_tag_text` 225-229
- `_is_standalone_bracket_header` 232-243
- `_ends_with_sentence_punct` 246-250
- `_fold_cjk_outside_sentinels` 253-264
- `_signature` 267-270
- `_content_matches` 273-297
- `_passes_parity_guard` 300-318
- `canonical_skill_bullets` 321-323
- `format_boss_description_en` 326-328
- `format_boss_description_checked` 331-528
- `format_boss_description_for_group` 531-540
- cls `BossLengths` 41-53
  - prop `source_over_limit` 47-49
  - `allows_queue` 51-53
- consts: `BOSS_DESC_COMMENT_TABLES`, `BOSS_DESC_FIELD_SPECS`, `_GLOSSARY_TOKEN_RE`, `_MULTI_HSPACE_RE`, `_UNCONDITIONAL_BULLET_RE`, `_HYPHEN_BULLET_RE`, `_STANDALONE_HEADER_RE`, `_SENTENCE_END_CHARS`, `_TRAILING_WRAP_CHARS`, `MAX_SOURCE_UNITS`, `_LINE1_ROLE_TAGS`, `_CJK_PUNCT_MAP`

## `src/mimi/xuat/codec.py` (608L) `[valid]`
> Strict Kevga XUnity.AutoTranslator 5.2 line codec and \[mimi:managed\] header...
- `split_xuat_lines` 46-53
- `split_xuat_lines_with_eol` 56-67
- `format_mimi_header` 70-81
- `parse_mimi_header` 84-95
- `_check_no_lone_surrogates` 98-102
- `_read_translation_line_and_decode` 105-229
- `unescape_xuat_field` 232-293
- `escape_xuat_field` 296-330
- `dotnet_regex_escape` 333-349
- `_encode_for_texthelper_regex` 352-405
- `format_xuat_regex_line` 408-435
- `verify_dotnet_regex` 438-483
- `_slice_xuat_regex_quotes` 486-495
- `find_unescaped_equals` 498-510
- `parse_xuat_line` 513-608
- cls `XuatCodecError(ValueError)` 25-26
- cls `XuatLine` 29-43
- consts: `MIMI_MANAGED_PREFIX`, `_LINE_SPLIT_RE`, `_DIRECTIVE_RE`, `_REGEX_PREFIX_RE`, `_HEX4_RE`, `_DOTNET_REGEX_META`

## `src/mimi/xuat/patterns.py` (616L) `[valid]`
> Curated structured pattern rules, non-skill template_regex compiler, and hard...
- `pattern_specificity_key` 94-103
- `load_pattern_rules` 134-166
- `load_template_regex_field_specs` 169-193
- `compute_pattern_known_literal_shas` 196-245
- `_is_enemy_protected_entry` 248-257
- `_dynamic_shape` 265-277
- `preflight_pattern_rules` 280-397
  - `disable` 332-334
- `compile_template_regex_pattern` 400-458
- `build_template_regex` 461-505
  - `_replace_en` 492-498
- `template_regex_replacement_to_en` 508-522
  - `_restore` 510-520
- `build_skill_action_regex` 525-616
  - `_replace_en` 603-609
- cls `PatternRule` 106-123
  - `__post_init__` 119-120
  - `format_xuat_line` 122-123
- cls `PatternPreflightResult` 126-131
- consts: `_PLACEHOLDER_TOKEN_RE`, `_TRAILING_DIGIT_RE`, `_DOTNET_GROUP_REF_RE`, `_SPECIFICITY_TOKEN_RE`, `SKILL_NUMBER_CAPTURE`, `TEMPLATE_REGEX_NUMBER_CAPTURE`, `TEMPLATE_REGEX_TEXT_CAPTURE`, `_AUTO_NUMERIC_SUFFIX_PREFIXES`, `ENEMY_LITERAL_ONLY_TABLES`, `TEMPLATE_REGEX_BLOCKED_TABLES`, `_CAPTURE`, `_REFERENCE`

## `tests/conftest.py` (516L) `[valid]`
> Shared pure-Python synthetic fixtures for Leave-it-to-Mimi test suites.
- `_isolate_local_agent_jobs_dir` 18-61
  - `_isolated_load_config` 32-54
- `create_synthetic_derived_db` 64-293
- `create_synthetic_priconne_tl` 296-433
  - `_w` 312-313
- `synthetic_env` 436-456
- `v3_glossary_factory` 459-516
  - `write` 462-515

## `tests/test_audit_batch1_regressions.py` (413L) `[valid]`
> Focused regression tests for Post-Slice 4 Audit Remediation Batch 1.
- `test_wire_echo_detector_catches_tagged_and_fenced_leaks_and_exempts_exact_jp` 30-42
- `test_undo_unlinks_metadata_only_and_rejects_dir_restore` 50-130
- `_make_bound_worker_dir` 138-151
- `test_reset_jobs_ignores_outside_dispatch_and_mixed_or_forged_runs` 154-233
- `test_transaction_rolls_back_on_base_exception` 241-254
- `test_mimi_bat_propagates_exit_codes` 262-271
- `_make_minimal_glossary` 279-280
- `test_audit_ignores_escaped_equals_and_flags_unescaped` 283-293
- `test_global_import_fingerprint_tracks_newline_strip` 301-345
- `test_check_answer_tag_multiset_and_cohort_unit_extraction` 353-373
- `test_load_lexicon_normalizes_crlf_and_cr` 381-390
- `test_dotnet_replacement_to_en_single_pass_no_sentinel_collision` 398-399
- `test_removed_inert_require_clean_staged_validation_flag` 407-413

## `tests/test_audit_batch2_consistency.py` (529L) `[valid]`
> Focused regression tests for Post-Slice 4 Audit Remediation Batch 2.
- `_sha` 32-33
- `_make_schema` 36-80
- `_make_derived_db` 83-92
- `_make_cfg` 95-119
- `_min_glossary` 122-131
- `test_auto_start_aborts_before_freeze_on_lock_revalidation_mismatch` 139-249
  - cls `_BarrierLock` 187-239
    - `__init__` 188-189
    - `__enter__` 191-236
    - `__exit__` 238-239
- `test_auto_start_succeeds_without_mutation` 252-266
- `_full_kyouka_payload` 274-295
- `test_kyouka_17_key_strict_contract` 298-327
- `test_supported_matcher_version_contextual_legacy` 335-341
- `test_effective_key_fanout_and_manual_sync_and_seed` 349-409
- `test_skill_collision_overlap_exact_and_dotnet_failure` 417-457
- `test_splitter_verified_publish_rollback_and_retry` 465-506
  - `_fail_pub` 485-488
- `test_pinned_sqlite_hashes_consumed_image_and_rejects_sidecars` 509-529

## `tests/test_coverage_conflict_recovery.py` (397L) `[valid]`
> Focused regression tests for Plan Rev 2 coverage and conflict recovery.
- `_sha` 41-42
- `_seed_snapshot` 45-60
- `_insert_entry` 63-100
- `_glossary` 103-111
- `test_multidigit_enemy_slots_and_display_order_dual_spellings` 114-134
- `test_build_export_plans_rejects_missing_header_newline` 137-162
- `test_orphan_duplicate_does_not_poison_enemy_slot_inference_or_routing` 165-180
- `test_audit_boss_coverage_flags_missing_and_unmapped_templates` 183-197
- `test_shared_translations_guards_empty_vs_misversioned_rule_view` 200-231
- `test_materialization_expanded_fallback_with_and_without_disp_order` 234-244
- `test_canonical_skill_bullets_and_rank_zero_mimi_repair` 247-255
- `test_export_isolation_dedup_and_conflict_fingerprint` 258-300
- `test_force_collect_apply_closes_dispatch_and_preserves_undo` 303-364
- `test_collect_ui_blocked_recovery` 367-397

## `tests/test_glossary_v4_core.py` (377L) `[valid]`
> Canonical Glossary v4 native integration tests (pure stdlib, no writes to glo...
- `_write_json` 31-32
- `make_minimal_v4_glossary` 35-155
- `test_manifest_and_tree_sha256` 158-167
- `test_engine_substitute_and_restore` 170-182
- `test_engine_audit_avoid` 185-195
- `test_synthetic_units_resolve` 198-260
- `test_assignment_finish_and_fix_name` 263-278
- `test_mechanical_normalize_edge_cases` 281-297
- `test_mechanical_normalize_preserves_tags_and_flair` 300-302
- `test_global_quality_and_variant_normalization` 305-321
- `test_assignment_xuat_escape_round_trip` 324-334
- `test_protocol_check_answer_valid` 337-345
- `test_stage_and_activate_and_load_active` 348-359
- `test_load_active_rejects_legacy_glossary_json` 362-369
- `test_globally_supported_profile_v4` 372-377

## `tests/test_kyouka_sync.py` (388L) `[valid]`
> Regression tests for Kyouka headless MasterDB auto-sync integration (#8).
- `_make_cfg` 24-56
- `_kyouka_payload_bytes` 59-91
- `test_kyouka_sync_config_defaults_and_validation` 94-109
- `test_kyouka_sync_disabled_flag_and_active_dispatch_guards` 112-125
- `test_kyouka_sync_contract_outcomes_and_path_mismatch` 128-177
  - `_fake_run` 135-148
- `test_kyouka_sync_strict_utf8_surrogates_and_17key_validation` 180-221
- `test_kyouka_sync_error_policies_timeout_cancel_and_unsupported_flag` 224-290
  - `_raise_timeout` 256-257
- `test_auto_sync_order_extraction_toctou_and_launcher_ctrl_c` 293-373
  - `_fake_kyouka` 301-309
  - `_stop_after_order` 311-313
  - `_fake_auto_sync` 335-348
  - `_fake_refresh` 350-352
  - cls `_DummyServer` 354-362
    - `__init__` 355-356
    - `start` 358-359
    - `stop` 361-362
- `test_cli_kyouka_flags_parsing` 376-388

## `tests/test_pr5a_bossdesc_formatter.py` (499L) `[valid]`
> Tests for PR 5A: pure Boss Description formatter (Rev 4) and conflict-free bo...
- `_sha` 47-48
- `_make_glossary` 51-72
- `_clean_load_config` 75-87
- `_seed_snapshot` 90-103
- `_insert_entry` 106-131
- `test_is_boss_description_entry_and_group` 134-166
- `test_format_boss_description_edge_cases_and_idempotence` 169-230
- `test_slot_expansion_after_format` 233-245
- `test_ownership_legacy_and_protected_sibling_no_conflict` 248-283
- `test_playable_skill_description_untouched_on_export` 286-316
- `test_sync_manual_edits_zero_false_promotion_for_boss_desc` 319-365
- `test_global_masterdb_v8_format_and_zero_churn` 368-422
- `test_importer_group_atomic_skips_mixed_key` 425-469
- `test_bootstrap_normalizes_legacy_boss_desc` 472-499

## `tests/test_pr6b_skill_clauses_v2.py` (345L) `[valid]`
> Contract tests for PR 6B skill clause assembly and worker persistence.
- `_occ` 19-26
- `_facts` 29-30
- `test_dependency_attribution_and_hidden_guards` 33-69
- `test_type_35_consumption_and_long_duration` 72-81
- `test_strict_range_and_slot_union_disputes_and_ordinal_alignment` 84-108
- `test_format_skill_number` 111-113
- `test_clause_classification_and_duration_inspection` 116-126
- `test_assembly_tag_order_punctuation_headers_and_idempotency` 129-136
- `test_clauses_v2_projection_is_lean` 139-147
- `test_standalone_protocol_has_no_mimi_imports` 150-160
- `test_clause_reply_markers_holds_flat_rejection_and_placeholders` 163-194
- `test_live_worker_clause_persistence_and_commit` 197-284
- `test_clause_balance_patch_refresh_reassembles_and_fails_closed` 287-345
  - `_compile` 327-331

## `tests/test_pr7b_live_health.py` (420L) `[valid]`
> PR 7B live health, loopback security, and lifecycle contracts.
- `live_cfg` 27-59
- `dispatch` 62-68
- `checkpoint` 71-82
- `return_zip` 85-99
- `fingerprint` 102-103
- `request` 106-113
- `server` 116-119
- `test_a1_idle` 122-125
- `test_a2_healthy_readonly` 128-140
- `test_a3_tampered_manifest` 143-150
- `test_a4_sibling_checks_continue` 153-166
- `test_a5_running_lock_and_mtime` 169-195
  - `hold_lock` 175-178
- `test_a6_corrupt_and_valid_checkpoints` 198-206
- `test_a7_inbox_isolation` 209-218
- `test_a8_overlap_and_conflict` 221-239
- `test_a9_database_drift` 242-253
- `test_a10_opt_in_github` 256-270
- `test_a11_received_state` 273-301
- `test_b1_bind` 304-306
- `test_b2_headers_and_static` 309-322
- `test_b3_token_required` 325-328
- `test_b4_host_required` 331-334
- `test_b5_cross_site` 337-339
- `test_b6_get_only` 342-346
- `test_b7_authenticated` 349-355
- `test_b8_shutdown` 358-366
- `test_c1_cli_json` 369-376
- `test_c2_cli_serve_interrupt` 379-388
- `test_c3_launcher_lifecycle` 391-405
- `test_c4_static_invariants` 408-420

## `tests/test_pr9_full_backlog_dispatch.py` (387L) `[valid]`
> Regression tests for PR 9: unbounded single-agent, full-backlog hybrid/zip, f...
- `_mk_pack` 22-38
- `pr9_cfg` 41-90
- `test_pr9_config_defaults_and_backward_compat` 93-127
- `test_partition_nested_hybrid_none_is_truly_unlimited_and_even_workers` 130-151
- `test_github_board_limit_helper_uses_shard_ceiling` 154-158
- `test_protocol_io_fixes_and_stdlib_boundary` 161-176
- `test_auto_start_agent_unbounded_and_mid_run_collect_keeps_open` 179-216
- `test_auto_start_hybrid_full_backlog_scoped_collect_and_health_caches` 219-273
  - `spy_fb` 233-235
  - `spy_fw` 237-239
- `test_auto_start_zip_full_backlog_and_hybrid_github_lane_stays_enabled` 276-319
  - cls `ReachableBoard` 292-300
    - `__init__` 293-294
    - `verify` 296-297
    - `publish` 299-300
- `test_dashboard_scalable_ux_and_live_prompt_hiding` 322-387

## `tests/test_reset.py` (573L) `[valid]`
> Focused unit tests for Hard Delete / Reset (mimi reset & launcher Option 4).
- `_make_isolated_env` 21-65
- `_seed_workspace_db` 68-132
- `_seed_skill_state` 135-148
- `_seed_archives` 151-185
- `_seed_jobs_and_staging` 188-263
- `_assert_readonly_assets_intact` 266-272
- `test_scope_db_preserves_skill_state_by_default_and_prunes_managed_archives` 275-303
- `test_scope_db_include_skill_state_deletes_state_json` 306-315
- `test_scope_db_sidecar_skipped_if_main_db_locked` 318-338
  - `fake_delete` 328-331
- `test_scope_jobs_cleans_artifacts_and_open_rows_only` 341-387
- `test_scope_masterdb_requires_confirmation_and_clears_baseline` 390-420
- `test_scope_all_full_clean_reset_keeps_gitkeep_and_readonly_assets` 423-445
- `test_dry_run_makes_zero_mutations` 448-461
- `test_path_confinement_rejects_dangerous_targets` 464-483
- `test_cli_reset_dry_run_json_and_confirm_exit_codes` 486-536
- `test_launcher_option_4_exits_cleanly_without_resync` 539-573
  - `fake_auto_sync` 547-560

## `tests/test_skill_constant_folding.py` (466L) `[valid]`
> Unit tests for upstream skill constant folding, overlap guard, and VERIFIED u...
- `_make_occ` 27-79
- `_make_popup` 82-136
- `_make_inv` 139-164
- `test_infer_verified_constant_value_types_and_exclusions` 167-206
- `test_rewrite_skill_en_placeholders` 209-221
- `test_group_ready_popups_splits_units_with_different_constants_and_preserves_metadata` 224-265
- `test_overlap_guard_unfolds_only_conflicting_slot` 268-304
- `test_sync_skill_state_deterministic_verified_upgrade_and_stale_fallback` 307-466
  - cls `_FakeConn` 356-361
    - `__enter__` 357-358
    - `__exit__` 360-361
  - `_fake_run_batch` 427-440

## `tests/test_slice1_mine_patterns.py` (353L) `[valid]`
> Lean regression tests for Slice 1 'mimi mine-patterns' (read-only mining).
- `_source` 25-26
- `_glossary` 29-34
- `_fixture_db` 37-50
- `_fixture_schema` 53-59
- `test_snapshot_reads_committed_wal` 65-78
- `test_snapshot_refuses_rollback_journal_and_unmatched_sidecars` 81-99
- `test_snapshot_detects_concurrent_drift` 102-120
  - `spy` 110-115
- `test_inventory_physical_census_and_malformed_text` 126-178
- `_scan_fixture` 184-200
- `test_scan_alias_shapes_and_shuffled_determinism` 203-218
- `test_scan_collision_and_pairwise_overlap_accounting` 221-239
- `test_scan_preserved_and_raw_only_flags` 242-255
- `_plan_parity` 261-297
- `test_plan_split_parity_linked_keys_and_base_deferral` 300-320
- `test_plan_split_parity_missing_base_and_capped_selection` 323-353
- consts: `ROOT`, `SCHEMA`

## `tests/test_slice2a_host_export.py` (504L) `[valid]`
> Slice 2A host export/undo, importer precedence, ledger and lock contracts.
- `_sha` 27-28
- `_glossary` 31-38
- `_store` 41-52
- `_entry` 55-65
- `_tl` 68-72
- `_export_kwargs` 75-78
- `_cfg` 81-87
- `test_effective_key_rank_precedence` 93-104
- `test_plan_workpacks_source_aware_exclusion_and_include_isolated` 110-135
- `test_verify_windows_recomputes_and_fails_closed` 141-153
- `test_import_wire_echo_isolates_and_preserves_protected_sibling` 159-236
  - `row` 198-201
- `test_export_isolate_defects_partial_success` 242-263
- `test_export_all_isolated_returns_before_orphan_planning` 266-307
  - `spy` 290-292
- `test_export_equal_rank_conflict_isolated` 310-323
- `_exported_file` 329-332
- `test_export_undo_byte_parity_and_durable_backup_order` 335-391
  - `spy_durable` 361-363
  - `spy_json` 365-367
- `test_export_reconcile_missing_prev_existed_false_and_undo` 394-434
- `test_commit_skill_answers_state_path_none_skips_write` 440-449
- `test_reconcile_skill_journal_rollforward_and_drift` 452-492
- `test_operation_lock_excludes_concurrent_holder` 495-504

## `tests/test_slice4_boss_decomposition.py` (440L) `[valid]`
> Slice 4 regression contracts: boss comment grammar, checked assembly, graph e...
- `_lexicon` 36-46
- `_parse` 53-54
- `test_parse_comment_lossless_offsets_and_kinds` 71-83
- `test_parse_comment_mode_prefix_and_continuation` 86-90
- `test_parse_comment_shadow_and_lore_merge` 93-97
- `test_parse_comment_rejects_non_lossless_or_empty_section` 100-114
- `_en_for` 120-127
- `test_align_reviewed_pairs_and_errors` 130-145
- `test_verified_wording_requires_exact_witness` 148-153
- `test_independent_detects_only_fresh_defense_bullets` 159-164
- `test_validate_answer_rejects_malformed` 167-185
- `test_validate_answer_plain_bullet_allows_translation` 188-193
- `_simple_parent` 196-198
- `_owners_for` 201-205
- `test_assemble_roundtrip_and_guards` 208-219
- `_graph_parent` 225-227
- `test_plan_graph_shares_only_profitable_independent_spans` 230-241
- `test_plan_graph_drops_unprofitable_singleton` 244-249
- `test_replay_binding_duplicates_and_repair` 252-269
- `test_preview_blocks_until_accepted_and_assembles` 272-288
- `test_parse_boss_context_strict_boolean_and_duplicates` 294-298
- `test_enemy_only_skill_requires_json_true` 301-308
- `test_boss_lengths_utf16_boundaries_and_non_bmp` 311-327
- `test_format_boss_description_idempotent_and_rejects_malformed` 330-338
- `test_boss_323402_style_repeated_section_survives_formatting` 341-362
- `test_boss_323402_indented_bracket_continuation_and_mid_hyphen_parity` 365-384
- `test_expand_enemy_skill_slots_strict_mapping` 390-407
- `test_xuat_modules_import_in_isolation` 413-422
- `test_protocol_has_no_mimi_imports` 425-430
- `test_schema_version_and_grammar_constants` 433-440
- consts: `SRC`, `FIELD`, `LEX`, `AVATARS`, `DEFENSE_JP_LINE`, `DEFENSE_JP`, `DEFENSE_EN`

## `tests/test_zero_token_convergence_and_isolation_fixes.py` (402L) `[valid]`
> Regression tests for Rev 3 zero-token convergence, host script auto-fix, %3D...
- `_make_v4_glossary` 32-101
- `_insert_snapshot` 104-111
- `test_structural_protected_re_allows_prose_equals_but_protects_tags` 114-142
- `test_normalize_latin_middot_and_auto_fix_v4_avoid` 145-175
- `test_fix_name_alias_and_advisory_enforcement` 178-191
- `test_materialize_v4_unit_names_breaks_worker_sibling_deadlock_and_status_splits_draft` 194-284
- `test_stage0_isolation_recovery_and_workspace_agent_jobs_path` 287-402

## No declarations (`[no_declarations]`)
- `src/mimi/__main__.py` (8L)

- Collapsed 3 empty `__init__.py` file(s) (`[no_declarations]`).

## Budget-skipped (`[budget_skipped]`)
- `src/mimi/audit/__init__.py` (17L) `[budget_skipped]`
- `src/mimi/audit/reporter.py` (148L) `[budget_skipped]`
- `src/mimi/db/__init__.py` (7L) `[budget_skipped]`
- `src/mimi/db/readonly_snapshot.py` (252L) `[budget_skipped]`
- `src/mimi/extract/__init__.py` (21L) `[budget_skipped]`
- `src/mimi/extract/text_utils.py` (186L) `[budget_skipped]`
- `src/mimi/glossary/__init__.py` (123L) `[budget_skipped]`
- `src/mimi/glossary/auto_swap.py` (165L) `[budget_skipped]`
- `src/mimi/glossary/validator.py` (341L) `[budget_skipped]`
- `src/mimi/ops/boss_pilot.py` (265L) `[budget_skipped]`
- `src/mimi/ops/capacity.py` (282L) `[budget_skipped]`
- `src/mimi/ops/isolation.py` (180L) `[budget_skipped]`
- `src/mimi/ops/mine_patterns.py` (147L) `[budget_skipped]`
- `src/mimi/ops/mining_baseline.py` (137L) `[budget_skipped]`
- `src/mimi/ops/mining_inventory.py` (186L) `[budget_skipped]`
- `src/mimi/ops/pattern_scan.py` (296L) `[budget_skipped]`
- `src/mimi/ops/zip_bundle.py` (236L) `[budget_skipped]`
- `src/mimi/progress.py` (144L) `[budget_skipped]`
- `src/mimi/repair/apply.py` (337L) `[budget_skipped]`
- `src/mimi/repair/corpus.py` (239L) `[budget_skipped]`
- `src/mimi/repair/inventory.py` (341L) `[budget_skipped]`
- `src/mimi/repair/journal.py` (217L) `[budget_skipped]`
- `src/mimi/repair/service.py` (90L) `[budget_skipped]`
- `src/mimi/repair/sources.py` (232L) `[budget_skipped]`
- `src/mimi/runner/__init__.py` (14L) `[budget_skipped]`
- `src/mimi/runner/backends.py` (171L) `[budget_skipped]`
- `src/mimi/skill/__init__.py` (53L) `[budget_skipped]`
- `src/mimi/skill/cli.py` (206L) `[budget_skipped]`
- `src/mimi/skill/collisions.py` (57L) `[budget_skipped]`
- `src/mimi/skill/compiler.py` (297L) `[budget_skipped]`
- `src/mimi/skill/dotnet.py` (56L) `[budget_skipped]`
- `src/mimi/workpack/__init__.py` (53L) `[budget_skipped]`
- `src/mimi/workpack/binding.py` (337L) `[budget_skipped]`
- `src/mimi/workpack/boss.py` (250L) `[budget_skipped]`
- `src/mimi/workpack/boss_graph.py` (141L) `[budget_skipped]`
- `src/mimi/workpack/env_builder.py` (91L) `[budget_skipped]`
- `src/mimi/xuat/__init__.py` (52L) `[budget_skipped]`
- `src/mimi/xuat/lookup_forms.py` (117L) `[budget_skipped]`
- `src/mimi/xuat/rhs_scanner.py` (274L) `[budget_skipped]`
- `src/mimi/xuat/seeder.py` (278L) `[budget_skipped]`
- `src/mimi/xuat/simulator.py` (286L) `[budget_skipped]`
- `tests/test_boss_desc_alignment.py` (73L) `[budget_skipped]`
- `tests/test_cross_slice_e2e_lifecycle.py` (131L) `[budget_skipped]`
- `tests/test_export_routing_and_indexing.py` (144L) `[budget_skipped]`
- `tests/test_glossary_v4_20261229_and_hardening.py` (209L) `[budget_skipped]`
- `tests/test_hybrid_github_sharded.py` (178L) `[budget_skipped]`
- `tests/test_kyouka_v3_provenance_and_pks.py` (311L) `[budget_skipped]`
- `tests/test_m_skill_01_slice1b.py` (70L) `[budget_skipped]`
- `tests/test_post_pr9_stability_and_wire.py` (201L) `[budget_skipped]`
- `tests/test_pr2_gameplay_domains.py` (101L) `[budget_skipped]`
- `tests/test_pr3_events_and_raids.py` (127L) `[budget_skipped]`
- `tests/test_pr4a_regex_and_templates.py` (302L) `[budget_skipped]`
- `tests/test_pr4b_minigames_and_final_capture.py` (207L) `[budget_skipped]`
- `tests/test_pr5b_deterministic_materializer.py` (175L) `[budget_skipped]`
- `tests/test_pr6a_worker_protocol.py` (209L) `[budget_skipped]`
- `tests/test_pr7_multiworker_hybrid.py` (90L) `[budget_skipped]`
- `tests/test_pr8a_audit_hardening.py` (292L) `[budget_skipped]`
- `tests/test_pr8b_audit_hardening.py` (273L) `[budget_skipped]`
- `tests/test_public_github_board_auth.py` (75L) `[budget_skipped]`
- `tests/test_remote_rescue_and_guards.py` (260L) `[budget_skipped]`
- `tests/test_runner_pipeline.py` (77L) `[budget_skipped]`
- `tests/test_skill_receipt_target_ids.py` (172L) `[budget_skipped]`
- `tests/test_slice2a_host_isolation.py` (205L) `[budget_skipped]`
- `tests/test_xuat_codec_and_forms.py` (129L) `[budget_skipped]`
