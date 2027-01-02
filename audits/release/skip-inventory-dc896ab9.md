# Skipped test inventory — 0.6.0 at dc896ab9 plus evidence commit

Full-suite run in the release-proof environment (Python 3.12.3, `python -m unittest discover -s tests -t .`): Ran 10715 tests in 434.888s; OK (skipped=113).

| Group | Count | Status |
|---|---:|---|
| Windows platform blockers (Adam job) | 71 | Listed below; unchanged from `audits/release/skip-inventory.md` |
| Live network or API-key gates | 2 | Need a live API key and `HARNESS_TEST_ALLOW_NETWORK=1` |
| Missing fixture (environment) | 7 | Still skip in CI and on a clean clone. Exact need: untracked `audits/scmessenger/_runs/v4` fixture. The repo guard `tests.test_local_fit_optional_ci_311.ContractTests.test_the_audit_fixture_the_old_suites_read_is_not_committed` forbids committing any audit-run fixture, and committing it failed required hermetic jobs at `96def58c`. |
| Train-time dependency | 33 | Still skip in the release-proof environment; all 33 pass in a throwaway Python 3.11.18 venv with numpy 2.4.6, onnx 1.24.0, onnxruntime 1.32.0 (`Ran 33 tests in 0.302s`, `OK`, exit 0; none still skip). |
| **Total skipped in release-proof environment** | **113** | |

With the train-time extra installed, expected remaining skips are 80: 71 Windows + 2 live network + 7 missing fixture.

## Windows platform blockers (71)

These 71 tests stay listed for the Adam Windows job.

### Windows Job lifetime containment (7)

- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_a_different_job_name_cannot_stop_the_root_or_the_other_job`
- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_a_wrong_root_birth_identity_is_refused`
- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_breakaway_is_not_permitted`
- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_existing_job_name_is_rejected_before_assignment`
- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_job_stops_a_descendant_that_is_still_spawning_children`
- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_root_exit_closes_the_job_and_kills_a_detached_descendant`
- `tests.test_driver_watch_lifetime.WatchLifetimeTests.test_stop_proves_the_job_empty_including_detached_descendants`

### Windows PowerShell required (48)

- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_active_drain_timeout_preserves_last_known_ids`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_active_run_marker_invalid_never_reads_as_zero`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_active_run_marker_is_bound_to_current_generation_and_timestamp`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_active_run_marker_unknown_blocks_critical_recycle`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_cached_pid_birth_time_mismatch_is_not_owned_and_gets_no_auth`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_critical_drain_record_failure_stays_unresolved_until_durable`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_critical_low_memory_forces_recycle_with_verified_recovery`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_critical_low_memory_recycles_when_rss_is_below_soft_bound`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_drain_signal_write_failure_blocks_recycle`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_drain_timeout_record_write_failure_retries_until_durable`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_emergency_stop_ends_remaining_tree_when_recorded_pid_is_dead`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_emergency_stop_ends_supervisor_gui_and_launch_with_stale_marker`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_emergency_stop_fails_closed_on_missing_or_corrupt_marker`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_emergency_stop_kills_only_owned_tree_under_churn_with_leaked_child`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_emergency_stop_refuses_mismatched_foreign_identity_and_signals_nothing`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_failed_stop_records_stop_failed_not_healthy_and_no_duplicate`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_foreign_correct_headers_never_receive_owner_auth`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_hard_limit_overrides_cannot_drop_below_safety_floor`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_health_check_does_not_flap_on_single_transient_failure`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_health_probe_latency_does_not_spawn_netstat_under_load`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_health_probe_recovers_buffered_response_after_supervisor_stall`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_inflight_drain_hits_deadline_records_durably_and_recovers`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_legacy_dotnet_birth_ticks_marker_still_names_exact_process`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_low_memory_persistent_write_failure_survives_and_reports_both`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_owned_listener_birth_ticks_use_filetime_epoch`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_owned_wrong_commit_is_rejected_after_identity_is_verified`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_owner_stop_during_inflight_probe_finishes_about_a_second`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_prebirth_or_stale_marker_before_drain_is_unknown`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_recovery_requires_verified_page_headers_and_api_status`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_recycle_recovers_owner_verified_with_no_duplicate_process`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_soft_overrun_records_and_keeps_serving_on_isolated_port`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_stop_query_failure_is_not_gone_and_critical_drain_stays_unresolved`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_sustained_overrun_forces_recycle_while_page_answers`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_test_cleanup_does_not_kill_an_untracked_listener`
- `tests.test_memory_bound_overrun.MemoryBoundOverrunTests.test_wrong_listener_200_is_not_healthy_and_is_not_killed`
- `tests.test_supervisor_state_atomic.NativeStateTests.test_atomic_state_and_exact_generation`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_headless_service_starts_and_stops_the_server_in_one_process`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_old_state_does_not_report_green_mcp`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_one_entrypoint_owns_supervisor_and_tray`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_open_target_is_the_shortcut_file_not_its_ini_text`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_running_port_with_fresh_state_reports_green_surfaces`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_snapshot_cli_row_uses_repo_exe_or_path`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_stop_action_waits_for_the_stop_script_to_finish`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_stopped_port_cannot_report_stale_green_mcp`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_unavailable_control_endpoint_is_not_advertised`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_web_control_endpoint_survives_stop_and_can_start_again`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_web_exit_action_stops_supervisor_tray_and_server`
- `tests.test_windows_status_icon.WindowsStatusIconTests.test_web_open_action_opens_the_gui_shortcut`

### Windows junction behavior (1)

- `tests.test_workspace_security.WorkspacePathTests.test_discovery_does_not_follow_windows_junctions`

### Windows legacy snapshot contract (2)

- `tests.test_runtime_contract.WatchControlIntegrationTests.test_a_finished_legacy_tick_is_not_lifetime_proof`
- `tests.test_runtime_contract.WatchControlIntegrationTests.test_native_legacy_stop_terminates_captured_processes_without_claiming_the_lifetime`

### Windows retained process handles (2)

- `tests.test_driver_owned_termination.OwnedTerminationTests.test_retained_handles_reject_an_unrelated_process_in_the_snapshot`
- `tests.test_driver_owned_termination.OwnedTerminationTests.test_wrong_creation_identity_never_signals_the_live_process`

### Windows watch lifetime controller (1)

- `tests.test_runtime_contract.WatchControlIntegrationTests.test_controller_stop_uses_the_published_lifetime_and_persists_zero_member_proof`

### byte-range locks are a Windows concern (1)

- `tests.test_driver_core.test_budget_audit.AuditLockWaitTests.test_seeding_the_sidecar_is_not_a_race`

### captured frame is not on this host: C:/Users/SCM/AppData/Local/harness-freebuff-runner/attempts/dyn-7251861405-315608d2-2026-11-29T110800Z/after-freebuff.png (2)

- `tests.test_live_layout.CapturedFrameTests.test_the_legacy_send_target_uses_the_measured_column`
- `tests.test_live_layout.CapturedFrameTests.test_the_legacy_window_reads_its_own_send_arrow`

### captured frame is not on this host: C:/Users/SCM/AppData/Local/harness-freebuff-runner/dyn-7304663989-918dad1a/after-freebuff.png (6)

- `tests.test_live_layout.CapturedFrameTests.test_the_live_send_target_stays_inside_the_card`
- `tests.test_live_layout.CapturedFrameTests.test_the_live_send_target_without_a_chip_stays_inside_the_card`
- `tests.test_live_layout.CapturedFrameTests.test_the_live_window_reads_idle_instead_of_zero_on_an_unknown_size`
- `tests.test_live_layout.CapturedFrameTests.test_the_live_window_reads_its_own_card_edge`
- `tests.test_live_layout.CardTopAttributionTests.test_the_live_card_top_is_measured_below_the_transcript`
- `tests.test_live_layout.EndToEndCurrentLayoutTests.test_the_live_frame_carries_preflight_to_a_verified_submit`

### platform: the lock is an msvcrt byte range (1)

- `tests.test_laptop_driver_ctl.WedgedTickReapTests.test_a_skipped_tick_is_recorded_where_it_can_be_read`

## Live network or API-key gates (2)

### live API key gated operator smoke (1)

- `tests.test_jev_smoke.LiveJevSmokeTests.test_live_contract_and_cost`

### live catalog check needs an API key and HARNESS_TEST_ALLOW_NETWORK=1 (1)

- `tests.test_judge.ShippedModelFreshnessTests.test_shipped_ids_resolve_in_live_catalog`

## Missing fixture (environment) (7)

Recorded skip reason: `optional deps/audit corpus fixture absent (environment)`. Restoring `audits/scmessenger/_runs/v4` locally from `13ab5760^` made all 7 pass (`Ran 7 tests in 0.050s`, `OK`, exit 0), but the repo contract test forbids tracking that fixture. The path is gitignored and cannot be committed; CI therefore keeps these 7 skips. Exact need: provide the untracked local fixture on the machine running the old sweep suite.

- `tests.test_local_fit_extract.TestAllAuditsExtraction.test_all_audits_extraction_produces_expected_union`
- `tests.test_local_fit_extract.TestAllAuditsExtraction.test_all_audits_union_label_distribution`
- `tests.test_local_fit_extract.TestAllAuditsExtraction.test_all_run_files_finds_v4_only`
- `tests.test_local_fit_extract.TestExtractionBasics.test_extract_v4_produces_nonzero_rows`
- `tests.test_local_fit_extract.TestExtractionBasics.test_extracted_rows_have_all_labels`
- `tests.test_local_fit_extract.TestExtractionBasics.test_extracted_rows_have_features`
- `tests.test_local_fit_extract.TestExtractionBasics.test_specialist_seat_extracted_when_convergence_present`

## Train-time dependency (33)

Recorded skip reason: `train-time deps (numpy+onnx+onnxruntime) required`. These 33 still skip in the release-proof environment. In a throwaway Python 3.11.18 venv with numpy 2.4.6, onnx 1.24.0, onnxruntime 1.32.0, all 33 run and pass (`Ran 33 tests in 0.302s`, `OK`, exit 0).

- `tests.test_local_fit_guard.TestEndToEndRealArtifact.test_artifact_distinguishes_bad_from_good`
- `tests.test_local_fit_guard.TestEndToEndRealArtifact.test_influence_demotes_flagged_within_tier`
- `tests.test_local_fit_guard.TestEndToEndRealArtifact.test_influence_stands_down_on_flat_synthetic_scores`
- `tests.test_local_fit_guard.TestEndToEndRealArtifact.test_observe_order_identical_to_baseline`
- `tests.test_local_fit_guard.TestEndToEndRealArtifact.test_off_order_identical_to_baseline_and_no_stderr`
- `tests.test_local_fit_guard.TestEndToEndRealArtifact.test_runtime_scoring_stays_stdlib_only`
- `tests.test_local_fit_guard.TestExportCalibration.test_exported_temperature_is_persisted_and_applied`
- `tests.test_local_fit_guard.TestExportCalibration.test_no_contrast_dataset_refuses_sharpening`
- `tests.test_local_fit_guard.TestExportCalibration.test_onnx_parity_holds_after_calibration`
- `tests.test_local_fit_infer.TestImportIsolation.test_enabled_scoring_path_imports_no_numpy_or_onnxruntime`
- `tests.test_local_fit_infer.TestImportIsolation.test_pipeline_exports_weights_json`
- `tests.test_local_fit_model.TestAllAuditsTrainEval.test_all_audits_eval_artifact_carries_eval_block`
- `tests.test_local_fit_model.TestAllAuditsTrainEval.test_all_audits_run_eval_succeeds`
- `tests.test_local_fit_model.TestFeatureVector.test_vector_length_matches_schema`
- `tests.test_local_fit_model.TestFeatureVector.test_vector_shape_stable`
- `tests.test_local_fit_model.TestHoldOutEval.test_eval_metadata_frozen_in_artifact`
- `tests.test_local_fit_model.TestHoldOutEval.test_eval_stats_from_train_only`
- `tests.test_local_fit_model.TestHoldOutEval.test_eval_top1_and_top2_reported`
- `tests.test_local_fit_model.TestHoldOutEval.test_run_eval_produces_artifact_with_eval_metadata`
- `tests.test_local_fit_model.TestMultiSeedEval.test_multi_seed_eval_prints_range`
- `tests.test_local_fit_model.TestMultiSeedEval.test_multi_seed_range_reproducible`
- `tests.test_local_fit_model.TestRunLevelSplit.test_split_by_file_is_deterministic`
- `tests.test_local_fit_model.TestRunLevelSplit.test_split_no_row_leakage`
- `tests.test_local_fit_model.TestTrainingAndExport.test_advisory_hook_reads_scores`
- `tests.test_local_fit_model.TestTrainingAndExport.test_flag_off_is_inert`
- `tests.test_local_fit_model.TestTrainingAndExport.test_onnx_runtime_loads_and_scores`
- `tests.test_local_fit_model.TestTrainingAndExport.test_train_export_and_smoke`
- `tests.test_local_fit_optional_311.FeatureShapeTests.test_the_vector_matches_the_declared_length`
- `tests.test_local_fit_optional_311.ReloadAndScoreTests.test_the_enabled_scorer_reloads_the_artifact_and_returns_the_schema`
- `tests.test_local_fit_optional_311.ReloadAndScoreTests.test_the_flag_off_path_stays_inert`
- `tests.test_local_fit_optional_311.TrainingAndExportTests.test_the_exported_graph_loads_in_onnxruntime`
- `tests.test_local_fit_optional_311.TrainingAndExportTests.test_training_writes_a_model_and_its_metadata`
- `tests.test_local_fit_wiring.TestEndToEndWithRealArtifact.test_order_pool_loads_stdlib_scorer_without_numpy`

