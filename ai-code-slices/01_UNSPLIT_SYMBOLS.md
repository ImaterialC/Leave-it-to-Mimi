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

## `src/mimi/audit/boss_coverage.py` (368L) `[valid]`
> Read-only boss description & enemy literal coverage audit (PriconneBossDescFi...
- `_read_max_chars_setting` 49-61
- `_parse_xuat_file_inventory` 64-107
- `_safe_context` 110-117
- `audit_boss_coverage` 120-299
- `write_boss_coverage_reports` 302-368
- consts: `DEFAULT_MAX_CHARS_PER_TRANSLATION`, `_ENEMY_NAME_TABLES`, `_BOSS_EXTRA_TABLES`, `_MAX_CHARS_INI_RE`

## `src/mimi/config.py` (638L) `[valid]`
> Configuration loader for Leave-it-to-Mimi.
- `repo_root` 15-17
- `collapse_rhs_newlines` 85-89
- `strip_lhs_newlines` 92-96
- `_resolve_path` 259-265
- `_deep_merge` 268-275
- `load_config` 278-638
  - `_require_int_setting` 335-338
  - `_require_optional_int_setting` 340-343
  - `_require_bool_setting` 345-348
- cls `NewlineStripConfig` 99-124
  - `__post_init__` 105-114
  - `should_strip_lhs` 116-119
  - `should_strip_rhs` 121-124
- cls `GlobalMasterDbConfig` 127-136
- cls `SplitConfig` 139-143
- cls `ValidationConfig` 146-150
- cls `RunnerConfig` 153-157
- cls `AgentWaveConfig` 164-172
- cls `WebSegmentConfig` 175-182
- cls `HybridConfig` 185-191
- cls `OpsConfig` 194-205
- cls `GlossaryV4Config` 208-213
- cls `MimiConfig` 216-256
  - prop `tl_text_dir` 240-242
  - prop `tl_config_ini` 244-246
  - prop `resolved_glossary_dir` 248-252
  - prop `resolved_glossary_path` 254-256
- consts: `SUPPORTED_GLOSSARY_PROFILES`, `DEFAULT_LHS_NEWLINE_STRIP_FIELDS`, `DEFAULT_RHS_NEWLINE_STRIP_FIELDS`, `DEFAULT_GLOBAL_EXCLUDE_FIELDS`, `BOSS_DESC_NEWLINE_PROTECTED_FIELDS`, `SKILL_ACTION_LITERAL_FIELDS`, `_RHS_NEWLINE_RE`, `_LHS_NEWLINE_RE`, `SUPPORTED_OPS_MODES`, `SUPPORTED_HYBRID_LANES`

## `src/mimi/db/readonly_snapshot.py` (249L) `[valid]`
> Read-only workspace snapshot inspection & v4 profile enforcement (zero WAL/DD...
- `validate_glossary_profile` 28-35
- `_unique_json_object` 53-59
- `_parse_snapshot_row` 62-137
- `open_workspace_readonly` 140-160
- `inspect_workspace_snapshot_readonly` 163-178
- `inspect_latest_workspace_snapshot` 181-183
- `_validate_snapshot_info` 186-213
- `require_workspace_snapshot_profile_readonly` 216-231
- `require_workspace_snapshot_profile` 234-249
- cls `GlossaryProfileError(ValueError)` 24-25
- cls `WorkspaceSnapshotInfo` 38-50
- consts: `_SHA256_HEX_RE`

## `src/mimi/db/store.py` (475L) `[valid]`
> SQLite workspace storage layer for Leave-it-to-Mimi.
- `utc_now_iso` 22-23
- `compute_ordinary_mimi_delta` 373-475
- cls `ProtectedTranslationError(ValueError)` 18-19
- cls `WorkspaceStore` 26-370
  - `__init__` 29-37
  - `_init_schema` 39-42
  - `_table_columns` 44-45
  - `_migrate_schema` 47-175
  - prop `conn` 177-179
  - `close` 181-182
  - `__enter__` 184-185
  - `__exit__` 187-188
  - `transaction` 190-198
  - `set_meta` 200-206
  - `get_meta` 208-210
  - `latest_snapshot` 212-216
  - `upsert_translation` 218-295
  - `get_status_summary` 297-370
- consts: `SCHEMA_VERSION`

## `src/mimi/extract/readonly.py` (371L) `[valid]`
> Safe read-only SQLite opener and Kyouka provenance loader.
- `sha256_file` 26-31
- `assert_workspace_not_aliasing_sources` 34-50
- `detect_sidecars` 53-59
- `validate_sqlite_file` 62-78
- `_sqlite_ro_uri` 81-84
- `open_readonly_sqlite` 87-126
- `_normalize_optional_issue` 167-176
- `inspect_kyouka_provenance` 179-294
- `load_kyouka_provenance` 297-338
- `load_full_kyouka_provenance` 341-371
- cls `DatabaseSafetyError(RuntimeError)` 22-23
- cls `KyoukaProvenanceReport` 129-164
  - `to_summary_dict` 150-164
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

## `src/mimi/glossary/assignment.py` (488L) `[valid]`
> Glossary v4 Assignment batch lifecycle (payload isolation, finish, standalone...
- cls `FinishResult` 26-37
  - `to_compat_dict` 34-37
- cls `FixNameResult` 40-53
  - `to_compat_dict` 47-53
- cls `Assignment` 56-488
  - `__init__` 59-115
  - `payload_dict` 117-118
  - `payload` 120-122
  - `add` 124-240
  - `finish` 242-297
  - `fix_name` 299-334
  - `to_local_state` 336-370
  - `from_local_state` 372-488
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

## `src/mimi/glossary/units.py` (631L) `[valid]`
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
- `resolve` 296-320
- `_resolve_conn` 323-513
  - `evidence` 430-434
  - `identify` 436-453
- `changes` 516-522
- `write_units_resolve_report` 525-562
- `load_or_build_resolved_snapshot` 565-631
- cls `ResolvedUnitsSnapshot` 189-288
  - `to_raw_dict` 203-214
  - `to_cache_dict` 216-222
  - `from_cache_dict` 224-288
- consts: `_SQLITE_HEADER`, `_PARTS_RE`, `_UNKNOWN_ACTOR_RE`

## `src/mimi/glossary/validator.py` (341L) `[valid]`
> Pure-stdlib Glossary v4 semantic and safe-external validator (CONTRACT.md §6).
- `normalize_jp_key` 61-65
- `_scan_forbidden_keys` 68-76
- `validate_supported_rule_declarations` 79-137
- `_contexts_overlap` 140-142
- `validate_candidate_conflicts` 145-176
- `validate_display_conflicts` 179-205
- `validate_tree` 208-330
- `require_valid_tree` 333-341
- consts: `IDENTITY_FIELDS`, `ALLOWED_CATEGORIES`, `ALLOWED_STATUS`, `ALLOWED_SURFACE_ROLES`, `ALLOWED_GENDERS`, `ALLOWED_PRONOUNS`, `ALLOWED_NUMBERS`, `ALLOWED_GENDER_STATUS`, `ALLOWED_SELF_REF`, `ALLOWED_MODES`, `ALLOWED_CONTEXTS`, `ALLOWED_BOUNDARIES`, `ALLOWED_ENFORCE`, `ALLOWED_TAGS`, `FORBIDDEN_TOOL_KEYS`, `SUPPORTED_PLACEHOLDER`, `SUPPORTED_RULE_ID`, `SUPPORTED_RULE_PATTERN`, `_EXPECTED_HONORIFIC_SLOTS`

## `src/mimi/ops/capacity.py` (282L) `[valid]`
> Pack and assignment budgets for dispatch.
- `required_ceiling` 26-32
- `agent_capacity` 35-44
- `_pack_cohort_key` 47-52
- `_pack_stats` 55-58
- `partition_bounded_workers` 61-148
- `partition_even_workers` 151-197
- `partition_nested_hybrid` 200-256
- `assign` 259-282
- cls `Capacity` 11-16
- consts: `_UNIT_ID_FROM_WP_RE`, `PRESETS`

## `src/mimi/ops/github.py` (420L) `[valid]`
> Fixed private board publication and merged-PR intake.
- `credential` 36-71
  - cls `Credential` 40-48
- `git_id` 74-77
- `public_inputs` 379-386
- `verify_inputs` 389-396
- `prompt` 399-420
- cls `BoardError(ValueError)` 25-28
  - `__init__` 26-28
- cls `NoRedirect(HTTPRedirectHandler)` 31-33
  - `redirect_request` 32-33
- cls `Board` 80-376
  - `__init__` 81-83
  - `request` 85-104
  - `identity` 106-115
  - `head` 117-118
  - `commit_tree` 120-121
  - `tree` 123-131
  - `blob` 133-142
  - `path` 144-152
  - `walk` 154-165
  - `verify` 167-183
  - `publish` 185-239
  - `ancestor` 241-245
  - `pages` 247-255
  - `delivery_pr` 257-277
  - `landed_pr` 279-311
  - `observe` 313-376
- consts: `REPO`, `API`, `MARKER`, `GIT_ID`, `ENDPOINT`

## `src/mimi/ops/zip_bundle.py` (234L) `[valid]`
> Build worker archives and verify bounded return archives without extracting t...
- `publish` 27-56
- `inspect_archive` 59-102
- `read_member` 105-117
- `observe` 120-172
- `prompt` 175-212
- `archive_consumed` 215-234
- consts: `MAX_INBOX_BYTES`, `MEMBER`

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

## `src/mimi/skill/compiler.py` (297L) `[valid]`
> Compile only Slice 1A's ordered, visible numeric spans.
- `format_dotnet_group_ref` 20-22
- `shape` 46-72
- `serialize` 75-82
- `build_skill_prompt_text` 85-96
- `build_action_prompt_text` 99-108
- `en_to_dotnet_replacement` 111-164
- `dotnet_replacement_to_en` 167-174
- `rewrite_skill_en_placeholders` 177-210
- `build_skill_verification_cases` 213-263
- `compile_skill_en_to_rules` 266-297
- cls `Shape` 25-43
  - `sample` 31-34
  - `pattern` 36-43
- consts: `_CAPTURE_PLACEHOLDER_RE`, `_RAW_DOTNET_CAPTURE_RE`, `_JP_CHAR_RE`, `_SKILL_SAMPLES_A`, `_SKILL_SAMPLES_B`

## `src/mimi/skill/metadata.py` (548L) `[valid]`
> Skill-action DB metadata extraction and empirically verified constant detection.
- `format_const_number` 64-71
- `_verified_positive_int` 74-80
- `infer_verified_constant_value` 83-123
- `_nonzero_num` 126-135
- `_extract_single_popup_facts` 138-377
- `extract_skill_group_metadata` 380-548
- consts: `DURATION`, `RADIUS`, `_FULL_BATTLEFIELD_RANGE`, `_AOE_UNLIMITED_TARGET_COUNT`, `_LOCAL_AOE_TARGET_AREAS`

## `src/mimi/skill/provenance.py` (558L) `[valid]`
> Derived-DB 20-slot/7-value provenance gate, interim F-01 guard, and safe mani...
- `_existing_tables` 153-157
- `_table_columns` 160-161
- `detect_extended_skill_columns` 164-175
- `validate_skill_derived_db` 178-488
- `_paths_overlap` 491-494
- `resolve_safe_skill_output_dir` 497-538
- `write_json_atomic` 541-558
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
- `_digest` 32-34
- `_shapes_from_state_record` 37-44
- `compile_group_en_from_state_record` 47-75
- `_match_skill_glossary` 78-130
- `project_skill_item` 133-203
- `build_skill_workpacks` 206-393
  - `_flush` 245-251
- `_check_global_skill_collisions` 396-457
- `commit_skill_answers` 460-590
- consts: `SKILL_PACK_DEFAULT_SIZE`, `AGENT_SKILL_PACK_SIZE`, `SKILL_PACK_MAX_JP_CHARS`

## `src/mimi/workpack/binding.py` (324L) `[valid]`
> Immutable, generation-specific workpack binding contract (zero SQLite schema...
- `is_sha256_hex` 26-28
- `_unique_object_pairs` 31-37
- `parse_json_unique_object` 40-45
- `canonical_json_bytes` 48-50
- `compute_binding_sha256` 53-55
- `compute_prior_en_sha256` 58-62
- `is_protected_translation` 65-85
- `format_workpack_id` 88-107
- `allocate_generation_id` 188-205
- `save_workpack_binding` 208-214
- `_require_exact_int` 217-223
- `_require_str` 226-230
- `_require_str_tuple` 233-237
- `load_workpack_binding` 240-292
- `save_latest_generation_meta` 295-304
- `load_latest_generation_meta` 307-324
- cls `LinkedTargetBinding` 110-135
  - `to_dict` 122-135
- cls `WorkpackBindingRecord` 138-185
  - `to_dict` 162-185
- consts: `BINDING_SCHEMA_VERSION`, `WORKPACK_BINDING_META_PREFIX`, `WORKPACK_GENERATION_SEQ_KEY`, `WORKPACK_LATEST_GENERATION_KEY`, `MATCHER_VERSION_V4`, `PROTECTED_STATUSES`, `PROTECTED_ORIGINS`, `_SHA256_HEX_RE`

## `src/mimi/workpack/materialize.py` (464L) `[valid]`
> Materialize validated, field-scoped translations against one active snapshot.
- `parse_v4_name_entry_meta` 57-77
- `summarize_v4_key_name_constraints` 87-108
- `_resolve_preserved_guards` 136-157
- `_match_shadow_enemy_en` 160-175
- `_current` 184-185
- `_accepted` 188-189
- `_apply` 301-392
- `materialize_v4_unit_names` 395-408
- `_shadow_candidates` 411-432
- `materialize_v4_shadow_names` 435-441
- `_finite_candidates` 444-454
- `materialize_literals` 457-464
- cls `V4NameEntryMeta` 48-54
- cls `V4KeyNameConstraints` 80-84
- cls `MaterializeResult` 111-133
  - `to_dict` 122-133
- cls `MaterializationContext` 192-298
  - `__init__` 195-247
  - `is_preserved` 249-250
  - `protected` 252-258
  - `siblings` 260-264
  - `trusted` 266-274
  - `base` 276-298
- consts: `V4_DETERMINISTIC_ORIGIN`, `V4_SHADOW_DETERMINISTIC_ORIGIN`, `_FULLWIDTH_TO_ASCII_DIGITS`, `_SHADOW_PLAIN_RE`, `_SHADOW_MODE_RE`, `_SHADOW_NAME_FIELDS`, `V4_AUTHORITATIVE_ORIGINS`, `MIMI_DETERMINISTIC_LITERAL_ORIGIN`, `ALL_DETERMINISTIC_ORIGINS`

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

## `src/mimi/xuat/boss_desc.py` (470L) `[valid]`
> Pure, strictly idempotent host-side Boss Description formatter (PriconneBossD...
- `_parse_context_dict` 94-103
- `is_boss_description_entry` 106-116
- `is_boss_description_group` 119-135
- `_pick_sentinel_char` 138-143
- `_mask_protected_spans` 146-186
- `_strip_tag_sentinels` 189-190
- `_is_tag_only_line` 193-194
- `_is_role_tag_text` 197-201
- `_is_standalone_bracket_header` 204-215
- `_ends_with_sentence_punct` 218-222
- `_fold_cjk_outside_sentinels` 225-236
- `_passes_parity_guard` 239-263
- `format_boss_description_en` 266-458
- `format_boss_description_for_group` 461-470
- consts: `BOSS_DESC_COMMENT_TABLES`, `BOSS_DESC_FIELD_SPECS`, `_GLOSSARY_TOKEN_RE`, `_MULTI_HSPACE_RE`, `_UNCONDITIONAL_BULLET_RE`, `_HYPHEN_BULLET_RE`, `_STANDALONE_HEADER_RE`, `_SENTENCE_END_CHARS`, `_TRAILING_WRAP_CHARS`, `_LINE1_ROLE_TAGS`, `_CJK_PUNCT_MAP`

## `src/mimi/xuat/codec.py` (594L) `[valid]`
> Strict Kevga XUnity.AutoTranslator 5.2 line codec and \[mimi:managed\] header...
- `split_xuat_lines` 45-52
- `split_xuat_lines_with_eol` 55-66
- `format_mimi_header` 69-80
- `parse_mimi_header` 83-94
- `_check_no_lone_surrogates` 97-101
- `_read_translation_line_and_decode` 104-228
- `unescape_xuat_field` 231-292
- `escape_xuat_field` 295-329
- `dotnet_regex_escape` 332-348
- `_encode_for_texthelper_regex` 351-404
- `format_xuat_regex_line` 407-434
- `verify_dotnet_regex` 437-469
- `_slice_xuat_regex_quotes` 472-481
- `find_unescaped_equals` 484-496
- `parse_xuat_line` 499-594
- cls `XuatCodecError(ValueError)` 24-25
- cls `XuatLine` 28-42
- consts: `MIMI_MANAGED_PREFIX`, `_LINE_SPLIT_RE`, `_DIRECTIVE_RE`, `_REGEX_PREFIX_RE`, `_HEX4_RE`, `_DOTNET_REGEX_META`

## `src/mimi/xuat/patterns.py` (615L) `[valid]`
> Curated structured pattern rules, non-skill template_regex compiler, and hard...
- `pattern_specificity_key` 93-102
- `load_pattern_rules` 133-155
- `load_template_regex_field_specs` 158-182
- `compute_pattern_known_literal_shas` 185-234
- `_is_enemy_protected_entry` 237-250
- `preflight_pattern_rules` 253-396
  - `_is_in_target` 313-318
- `compile_template_regex_pattern` 399-457
- `build_template_regex` 460-504
  - `_replace_en` 491-497
- `template_regex_replacement_to_en` 507-521
  - `_restore` 509-519
- `build_skill_action_regex` 524-615
  - `_replace_en` 602-608
- cls `PatternRule` 105-122
  - `__post_init__` 118-119
  - `format_xuat_line` 121-122
- cls `PatternPreflightResult` 125-130
- consts: `_PLACEHOLDER_TOKEN_RE`, `_TRAILING_DIGIT_RE`, `_DOTNET_GROUP_REF_RE`, `_SPECIFICITY_TOKEN_RE`, `SKILL_NUMBER_CAPTURE`, `TEMPLATE_REGEX_NUMBER_CAPTURE`, `TEMPLATE_REGEX_TEXT_CAPTURE`, `_AUTO_NUMERIC_SUFFIX_PREFIXES`, `ENEMY_LITERAL_ONLY_TABLES`, `TEMPLATE_REGEX_BLOCKED_TABLES`

## `src/mimi/xuat/rhs_scanner.py` (274L) `[valid]`
> Pure stdlib shared XUnity raw RHS guardrail scanner & source-aware P2 rich-te...
- `_is_escaped` 82-89
- `find_first_unescaped_equals` 92-104
- `_dedup_preserve` 107-108
- `scan_raw_xuat_line_rhs` 111-130
- `scan_translation_rhs` 133-146
- `_check_lifo_tags` 149-244
- `validate_rich_tag_nesting` 247-274
- cls `RawRhsScanResult` 36-53
  - prop `has_xu003` 43-45
  - prop `has_tl_note` 47-49
  - prop `has_any` 51-53
- cls `TranslationRhsScanResult` 56-71
  - prop `has_xu003` 61-63
  - prop `has_tl_note` 65-67
  - prop `has_any` 69-71
- cls `TagNestingResult` 74-79
- consts: `TL_NOTE_LEAK_RE`, `WRAP_NORMALIZE_RE`, `XU003_LEAK_RE`, `_COMBINED_TAG_RE`, `_VOID_UNITY_TAGS`

## `src/mimi/xuat/seeder.py` (273L) `[valid]`
> Conservative 4-form seeder from indexed PriconneRe-TL entries into mimi.db.
- `seed_from_corpus` 72-273
- cls `SeedResult` 30-57
  - `to_dict` 44-57
- consts: `STORY_TITLE_TABLES`, `CURATED_STORY_TITLES_REL`

## `src/mimi/xuat/simulator.py` (286L) `[valid]`
> Pure-Python Kevga XUnity.AutoTranslator 5.2 load simulator & effective-map diff.
- `_xuat_sort_key` 33-38
- `simulate_xuat_load` 41-143
- `diff_effective_maps` 146-286
- cls `SimulatedState` 16-30

## `tests/conftest.py` (514L) `[valid]`
> Shared pure-Python synthetic fixtures for Leave-it-to-Mimi test suites.
- `_isolate_local_agent_jobs_dir` 18-61
  - `_isolated_load_config` 32-54
- `create_synthetic_derived_db` 64-293
- `create_synthetic_priconne_tl` 296-433
  - `_w` 312-313
- `synthetic_env` 436-454
- `v3_glossary_factory` 457-514
  - `write` 460-513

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

## `tests/test_kyouka_v3_provenance_and_pks.py` (310L) `[valid]`
- `glossary` 24-29
- `test_provenance_validation` 32-49
- `test_pk_round_trip` 52-69
- `test_global_column_aliases` 72-79
- `test_schema_context_and_newline_contract` 82-91
- `test_optional_preservation_and_real_deletion` 94-130
- `optional_case` 133-155
- `_optional_entry` 158-163
- `_has_test_link` 166-169
- `_drop_optional_subtitle` 172-175
- `test_optional_column_preserves_entries_and_links` 178-190
- `test_split_skips_preserved_column_but_rejects_stale_survivor` 193-212
- `test_materialization_respects_field_guards_and_positional_context` 215-254
- `test_optional_column_real_deletion_and_restoration` 257-278
- `test_zero_surviving_fields_and_legacy_snapshot` 281-298
- `test_missing_optional_context_column_does_not_block_survivor` 301-310

## `tests/test_pr4a_regex_and_templates.py` (273L) `[valid]`
> PR 4A regression contracts for curated rules and template exports.
- `sha` 32-33
- `entry` 36-42
- `store` 45-61
- `translate` 64-74
- `rule` 77-78
- `test_preflight_scope_and_known_dictionary` 81-108
- `test_template_round_trip` 111-133
- `test_sections_specificity_and_enemy_refusal` 136-152
- `test_schema_refresh_on_existing_workspace` 155-203
  - cls `ExtractionRequested` 166-167
  - cls `ReadOnly` 169-183
    - `__enter__` 170-180
    - `__exit__` 182-183
  - `stop` 198-199
- `test_template_bootstrap_and_effective_diff` 206-248
- `test_plural_one_stays_literal` 251-266
- `test_dotnet_regex_utf8_stdin` 269-273

## `tests/test_pr4b_minigames_and_final_capture.py` (207L) `[valid]`
> Regression contracts for the final minigame capture.
- `glossary` 37-42
- `fixture_db` 45-57
- `fixture_schema` 60-65
- `test_final_capture_accounting_and_fields` 68-84
- `test_single_character_choices_quarantined` 87-101
- `test_template_extract_import_split_export` 104-140
- `test_global_quality_and_rules` 143-157
- `test_bsm_bonus_rules_require_literal_name_dictionary` 160-173
- `test_ownership_precedence` 176-186
  - `row` 177-179
  - `route` 181-182
- `test_minigames_tail_and_explicit_category` 189-207
- consts: `ROOT`, `SCHEMA`, `NAMES`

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

## `tests/test_pr6a_worker_protocol.py` (209L) `[valid]`
> PR 6A regression coverage for worker protocol and skill-state audit.
- `_entry` 17-19
- `_packet` 21-23
- `_job` 25-45
- `_run` 47-49
- `test_glossary_auto_swap_classifier_and_wire_projection` 51-91
- `test_scoped_mechanical_normalizer_and_sibling_card_dedup` 93-107
- `test_block_reply_fail_closed_and_bom_json` 109-136
- `test_token_diagnostics_gender_tags_and_wire_advisory` 138-149
- `test_protected_agents_and_bounded_jobs` 151-185
- `test_skill_state_audit_and_reset_idempotency` 187-209
  - `group` 188-189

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

## `tests/test_pr7b_live_health.py` (419L) `[valid]`
> PR 7B live health, loopback security, and lifecycle contracts.
- `live_cfg` 27-59
- `dispatch` 62-67
- `checkpoint` 70-81
- `return_zip` 84-98
- `fingerprint` 101-102
- `request` 105-112
- `server` 115-118
- `test_a1_idle` 121-124
- `test_a2_healthy_readonly` 127-139
- `test_a3_tampered_manifest` 142-149
- `test_a4_sibling_checks_continue` 152-165
- `test_a5_running_lock_and_mtime` 168-194
  - `hold_lock` 174-177
- `test_a6_corrupt_and_valid_checkpoints` 197-205
- `test_a7_inbox_isolation` 208-217
- `test_a8_overlap_and_conflict` 220-238
- `test_a9_database_drift` 241-252
- `test_a10_opt_in_github` 255-269
- `test_a11_received_state` 272-300
- `test_b1_bind` 303-305
- `test_b2_headers_and_static` 308-321
- `test_b3_token_required` 324-327
- `test_b4_host_required` 330-333
- `test_b5_cross_site` 336-338
- `test_b6_get_only` 341-345
- `test_b7_authenticated` 348-354
- `test_b8_shutdown` 357-365
- `test_c1_cli_json` 368-375
- `test_c2_cli_serve_interrupt` 378-387
- `test_c3_launcher_lifecycle` 390-404
- `test_c4_static_invariants` 407-419

## `tests/test_pr8a_audit_hardening.py` (292L) `[valid]`
> Regression coverage for PR 8A's import, glossary and skill guards.
- `test_glossary_cache_tampering_and_wal` 26-64
- `test_glossary_revision_repair_and_pins` 67-81
- `test_global_shared_key_rejections_and_stale_cleanup` 84-130
- `test_range_semantics` 133-153
- `test_number_format_and_protocol_metrics` 156-165
- `test_escaped_dollars` 168-171
- `test_raw_dollars_rejected` 174-178
- `test_placeholder_multiplicity` 181-192
- `test_skill_audit_and_reset` 195-208
  - `group` 196-198
- `test_exact_cross_group_collision` 211-218
- `test_lf_divergent_member_initial_pattern` 221-234
- `test_balance_patch_recovers_after_dotnet_outage` 237-292
  - `unavailable` 277-278

## `tests/test_pr8b_audit_hardening.py` (272L) `[valid]`
> Focused PR 8B regression coverage using isolated dispatches and worker jobs.
- `dispatch` 16-21
- `collect_dispatch` 24-27
- `partial_pack` 30-37
- `write_checkpoint` 40-44
- `db_value` 47-49
- `test_partial_converges_and_replays` 52-74
- `test_partial_external_target_drift` 77-99
- `test_reset_removes_partial_receipts` 102-111
- `test_unicode_swap` 114-117
- `test_swap_preserves_markup` 120-125
- `test_step_attributes_normalization_errors` 128-143
  - `fail` 138-139
- `test_dashboard_sentinel_values` 146-152
- `test_collected_marker_fail_closed` 155-182
- `test_sync_failure_is_cleanup_pending` 185-200
  - `fail` 196-197
- `test_segment_replay_and_counts` 203-243
  - `step` 222-224
- `test_segment_save_uses_segment_cache` 246-264
- `test_hybrid_observe_optional_batch_filter` 267-270

## `tests/test_pr9_full_backlog_dispatch.py` (369L) `[valid]`
> Regression tests for PR 9: unbounded single-agent, full-backlog hybrid/zip, f...
- `_mk_pack` 22-38
- `pr9_cfg` 41-90
- `test_pr9_config_defaults_and_backward_compat` 93-127
- `test_partition_nested_hybrid_none_is_truly_unlimited_and_even_workers` 130-151
- `test_github_board_limit_helper_catches_walk_file_ceiling` 154-158
- `test_protocol_io_fixes_and_stdlib_boundary` 161-176
- `test_auto_start_agent_unbounded_and_mid_run_collect_keeps_open` 179-216
- `test_auto_start_hybrid_full_backlog_scoped_collect_and_health_caches` 219-273
  - `spy_fb` 233-235
  - `spy_fw` 237-239
- `test_auto_start_zip_full_backlog_and_hybrid_github_autoskip` 276-301
- `test_dashboard_scalable_ux_and_live_prompt_hiding` 304-369

## `tests/test_remote_rescue_and_guards.py` (252L) `[valid]`
> Regression tests for wire-echo guard, shared-key split skip, and zero-quota c...
- `_make_v4_glossary` 25-47
- `test_validator_rejects_wire_echo_arrays` 50-81
- `test_splitter_skips_shared_key_already_translated_elsewhere` 84-122
- `test_run_rescue_cleans_wire_echo_aligns_conflicts_materializes_and_censuses` 125-252

## `tests/test_reset.py` (545L) `[valid]`
> Focused unit tests for Hard Delete / Reset (mimi reset & launcher Option 4).
- `_make_isolated_env` 20-64
- `_seed_workspace_db` 67-131
- `_seed_skill_state` 134-147
- `_seed_archives` 150-184
- `_seed_jobs_and_staging` 187-243
- `_assert_readonly_assets_intact` 246-252
- `test_scope_db_preserves_skill_state_by_default_and_prunes_managed_archives` 255-283
- `test_scope_db_include_skill_state_deletes_state_json` 286-295
- `test_scope_db_sidecar_skipped_if_main_db_locked` 298-318
  - `fake_delete` 308-311
- `test_scope_jobs_cleans_artifacts_and_open_rows_only` 321-361
- `test_scope_masterdb_requires_confirmation_and_clears_baseline` 364-394
- `test_scope_all_full_clean_reset_keeps_gitkeep_and_readonly_assets` 397-418
- `test_dry_run_makes_zero_mutations` 421-434
- `test_path_confinement_rejects_dangerous_targets` 437-456
- `test_cli_reset_dry_run_json_and_confirm_exit_codes` 459-508
- `test_launcher_option_4_exits_cleanly_without_resync` 511-545
  - `fake_auto_sync` 519-532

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

## No declarations (`[no_declarations]`)
- `src/mimi/__main__.py` (8L)

- Collapsed 2 empty `__init__.py` file(s) (`[no_declarations]`).

## Budget-skipped (`[budget_skipped]`)
- `src/mimi/audit/__init__.py` (17L) `[budget_skipped]`
- `src/mimi/audit/reporter.py` (148L) `[budget_skipped]`
- `src/mimi/db/__init__.py` (7L) `[budget_skipped]`
- `src/mimi/extract/__init__.py` (21L) `[budget_skipped]`
- `src/mimi/extract/text_utils.py` (186L) `[budget_skipped]`
- `src/mimi/glossary/__init__.py` (123L) `[budget_skipped]`
- `src/mimi/glossary/auto_swap.py` (159L) `[budget_skipped]`
- `src/mimi/progress.py` (144L) `[budget_skipped]`
- `src/mimi/runner/__init__.py` (14L) `[budget_skipped]`
- `src/mimi/runner/backends.py` (171L) `[budget_skipped]`
- `src/mimi/skill/__init__.py` (53L) `[budget_skipped]`
- `src/mimi/skill/cli.py` (206L) `[budget_skipped]`
- `src/mimi/skill/collisions.py` (44L) `[budget_skipped]`
- `src/mimi/skill/dotnet.py` (56L) `[budget_skipped]`
- `src/mimi/workpack/__init__.py` (53L) `[budget_skipped]`
- `src/mimi/workpack/env_builder.py` (91L) `[budget_skipped]`
- `src/mimi/xuat/__init__.py` (52L) `[budget_skipped]`
- `src/mimi/xuat/lookup_forms.py` (103L) `[budget_skipped]`
- `tests/test_boss_desc_alignment.py` (68L) `[budget_skipped]`
- `tests/test_export_routing_and_indexing.py` (144L) `[budget_skipped]`
- `tests/test_m_skill_01_slice1b.py` (69L) `[budget_skipped]`
- `tests/test_pr2_gameplay_domains.py` (101L) `[budget_skipped]`
- `tests/test_pr3_events_and_raids.py` (127L) `[budget_skipped]`
- `tests/test_pr5b_deterministic_materializer.py` (175L) `[budget_skipped]`
- `tests/test_pr7_multiworker_hybrid.py` (90L) `[budget_skipped]`
- `tests/test_runner_pipeline.py` (77L) `[budget_skipped]`
- `tests/test_skill_receipt_target_ids.py` (172L) `[budget_skipped]`
- `tests/test_xuat_codec_and_forms.py` (129L) `[budget_skipped]`
