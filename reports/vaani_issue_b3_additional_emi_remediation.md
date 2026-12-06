# VaaniShield - Issue B3: Additional EMI Affordability Remediation

Date: 15 November 2026 (Asia/Calcutta). Status: IMPLEMENTED AND VERIFIED within the authorized Issue B scope. Work stops after B3.

The exact manual prompt now displays recorded active EMI **INR 13,080 + proposed EMI INR 5,000 = INR 18,080/month combined monthly EMI commitment**. It explicitly states that this calculation does not determine affordability. Additional-EMI affordability is `INSUFFICIENT_DATA`, with missing financial information explained.

Final verification: **143 passed, 0 failures, 0 errors, 0 skipped**, including all 12 new B3 tests, all 15 existing Issue B tests and all 16 Issue A tests. Workspace database size, SHA-256 and modification time match the fresh post-shutdown baseline.

## Root cause and inspection

Inspected the three authorized Issue B modules, Phase 3D/3E tests, the isolated runner, and the routing/coordinator/formatter in `services/assistant_service.py` without changing that file.

The native `eligibility_turn` skipped prompts mentioning loan details. The manual compound prompt therefore reached the general coordinator, which forwards explicit monthly income and an optional owned loan reference to `assess_loan_eligibility`, but no proposed EMI amount. Existing service/tool contracts assess existing commitments. Neither the coordinator's reply nor the native reply extracted the proposed amount or calculated the combined commitment. The INR 5,000 was consequently omitted.

The fix stays in the native loan module. A bounded proposed additional-EMI amount in an affordability request allows that handler to serve the loan-details compound using its existing authenticated assessment and owned-details reads. The general coordinator and unrelated banking routing are unchanged.

## Exact modified files and functions

| File | Changes |
| --- | --- |
| `services/loan_eligibility_assistant.py` | Add `_additional_emi_amount` and `_format_additional_emi_assessment`; narrowly update `eligibility_turn` for routing, separate existing-loan status labels, and the proposed-EMI explanation. |
| `backend/test_loan_phase3e.py` | Append `AdditionalEmiAffordabilityTests`: 12 tests plus helpers `prepare_recorded_loan`, `native`, `turn`, `assert_combined`. Reuse existing disposable fixtures. All pre-existing source bytes remain intact. |
| `reports/vaani_issue_b3_additional_emi_remediation.md` | This report. |

No other production/test/report file changed. In particular, `services/assistant_service.py`, `services/loan_advisor_assistant.py`, `services/loan_eligibility_service.py`, `backend/test_loan_phase3d.py`, Issue A files and the Issue B report retain their entry hashes.

## Behavior before and after

| Area | Before | After |
| --- | --- | --- |
| Exact manual compound | Loan details and generic existing-loan assessment; INR 5,000 omitted. | Native assessment/details plus explicit INR 13,080 + INR 5,000 = INR 18,080/month calculation and missing-information explanation. |
| Existing EMI basis | Existing loan assessment only. | New combined calculation sums actual recorded EMI fields of all owned ACTIVE loans and excludes CLOSED loans. |
| Proposed amount | No extraction for affordability. | Parse the amount immediately attached to the additional/extra/another/proposed/new EMI phrase, bounded to its clause. Numeric currency, spoken `five thousand`, mixed `5 thousand` and compact `5k` conventions are supported. Preceding income is not mistaken for the proposal. |
| Invalid/ambiguous amount | Could be omitted by generic assessment. | Ask for one positive amount with at most two currency decimal places. Do not select between multiple proposals or invent a total. |
| Missing recorded EMI | Loan-details tool can return a calculated fallback. | Do not use that fallback as a recorded EMI; explicitly say the full combined commitment cannot be calculated from incomplete/invalid recorded EMI. |
| Affordability | Existing-loan indicators could be mistaken for a proposed-EMI assessment. | Label existing indicators separately. The new additional-EMI section returns INSUFFICIENT_DATA and makes no approval/rejection from commitment arithmetic. |
| Other loan behavior | Existing details, affordability, advice and simulator routes. | Preserved by the existing regression tests. No general router rewrite. |

The combined commitment uses Decimal arithmetic and the authenticated assessment's per-loan recorded EMI fields. It never infers income from balances, deposits, stored profile income or transaction history. Positive stated income remains unverified. Existing-loan ratios are identified as existing-loan indicators rather than proposed-EMI affordability. No disposable income, repayment capacity, score or lender eligibility is invented.

Tool contracts are unchanged. The original assessment result still describes existing-loan indicators; the new proposal calculation is rendered deterministically after that owner-scoped assessment succeeds. The existing `_number` validator and spoken-number helper are reused without editing their source. No new provider parameter or tool schema was introduced.

Validated deterministic-fixture response excerpt:

```text
Additional-EMI affordability: INSUFFICIENT_DATA.
Proposed additional EMI: INR 5,000.00/month (explicitly supplied).
Existing active monthly EMI: INR 13,080.00/month (recorded loan values).
Combined monthly EMI commitment: INR 13,080.00 + INR 5,000.00 = INR 18,080.00/month.
INR 18,080.00 is the combined monthly EMI commitment, not a determination that you can afford it.
Missing: a positive explicitly supplied monthly income.
Complete living expenses and relevant external monthly debt commitments are not captured by this assessment.
```

The full response retains principal, outstanding balance, recorded EMI, interest rate, next due date, repayment limitations and existing disclaimers.

## Tests executed

Read the runner's supported interface before execution: positional suite/module/test names only. It configures a verified disposable database before importing application code. No invented flags were used. All new orchestrated checks use MockLLMProvider or deterministic native handlers; provider regressions use mocks.

Focused command, executed twice during development:

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase3e.AdditionalEmiAffordabilityTests
```

Regression command:

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase3c backend.test_loan_phase3d backend.test_loan_phase3e backend.test_vaani_critical_defect_remediation backend.test_vaani_core_agent_readiness backend.test_assistant_service backend.test_provider_egress
```

| Run | Tests | Passed | Failures | Errors | Skipped |
| --- | ---: | ---: | ---: | ---: | ---: |
| Initial focused run, test-class placement error | 17 | 11 | 0 | 6 | 0 |
| Corrected focused B3 class | 12 | 12 | 0 | 0 | 0 |
| Final regression run | 143 | 143 | 0 | 0 | 0 |

The corrected focused run took 11.310 seconds; the final regression run took 116.079 seconds. Repeated tests are not extra unique coverage: the final run contains 143 unique tests.

The initial errors came from inserting the new class at an existing class boundary incorrectly, associating five old methods and a trailing method fragment with the new class. This caused missing-fixture-method errors and one NameError. The new class was moved to the end, and a byte-prefix check verified every pre-existing test source byte was preserved. All affected original tests and the new foreign-focus test pass in the final run.

Initial development error names, all resolved:

- `test_api_auth_owner_validation_no_ids_and_readonly`
- `test_english_hindi_kannada_and_hypothetical_requests`
- `test_foreign_focus_cannot_leak_a_combined_commitment`
- `test_no_automatic_scenario_or_invented_figures`
- `test_orchestrator_advice_never_proposes_payment`
- `test_unreadable_core_terms_reduce_coverage_and_bad_scenario_is_unavailable`

| Final module | Passed | Failures/errors/skips |
| --- | ---: | --- |
| `backend.test_loan_phase3c` | 13 | 0 / 0 / 0 |
| `backend.test_loan_phase3d` | 14 | 0 / 0 / 0 |
| `backend.test_loan_phase3e` | 38 | 0 / 0 / 0 |
| `backend.test_vaani_critical_defect_remediation` | 24 | 0 / 0 / 0 |
| `backend.test_vaani_core_agent_readiness` | 16 | 0 / 0 / 0 |
| `backend.test_assistant_service` | 23 | 0 / 0 / 0 |
| `backend.test_provider_egress` | 15 | 0 / 0 / 0 |

This includes the unchanged Phase 3E AdvisorTests (11), IssueBLoanRemediationTests (15), all 16 Issue A tests, and all 13 simulator tests. Standalone details, ordinary native affordability and simulator behavior remain passing. Individual final outcomes are listed below.

## Database and process preservation

The backend and Streamlit app had been restarted for manual use. The initial running-app observation was 3,891,200 bytes, SHA-256 `b0f3a4b48bf5afa717c3a926b1e8ddf55a283ccaa7e0a01953357521146fae3d`. This observation was not used as the baseline because the apps could still write.

Under the user's existing explicit approval to stop both for verification, backend launcher/worker PIDs 2808/9932 and frontend PIDs 31608/19564 were verified by command line, executable and ancestry, then stopped before editing or testing. Repeated post-shutdown readings established the fresh baseline. Final process/port checks found no matching app processes or listeners on 8000/8501. The apps remain stopped.

| Snapshot | Size (bytes) | SHA-256 |
| --- | ---: | --- |
| Fresh B3 baseline after process shutdown | 3891200 | `6921866bf1dedbd8803a7a0b7a8945c7fb8c5f2e51357a7e806c2c6535c176e2` |
| After implementation and tests | 3891200 | `6921866bf1dedbd8803a7a0b7a8945c7fb8c5f2e51357a7e806c2c6535c176e2` |

Size, hash and modification time match exactly. Last-write UTC remained `2026-11-15T13:06:38.2186241Z`. The change between the running-app reading and shutdown preceded implementation/tests; its precise writer was not investigated or attributed. No repair, reversal or restoration was attempted. This agent did not open the workspace database through SQLite, write records, reset, reseed, migrate or clean it. The runner copied it as a filesystem source and used disposable destinations only.

## Git, files and Issue A preservation

Initial Git status: 424 entries. Final Git status: 425 entries. Every original path/status code is preserved; the only new entry is `?? reports/vaani_issue_b3_additional_emi_remediation.md`. The modified loan module/test were already untracked at entry, so their content changes are identified through hashes rather than unchanged status codes.

All 521 pre-existing files in the preservation inventory (`rg --files -g !scratch/** -g !data/**`) were hashed. Only the two authorized production/test files differ. This report is the only new inventoried file. The canonical runner's pre-existing `reports/isolated_selected_tests.txt` was restored byte-for-byte. Final test evidence is retained in the system temporary directory as `vaani_issue_b3_final_regressions_143.txt`; focused and development logs are also retained there.

`git diff --check` returned exit code 0 with no whitespace errors. Its 34 LF-to-CRLF warnings concern existing working-copy files. Added lines in the two changed code/test files were separately checked and contain no trailing whitespace. No staging, commit, push, reset, checkout, clean, reversion or other Git mutation occurred. No package installation or upgrade occurred.

Issue A implementation, tests and report remain byte-for-byte unchanged. Their preserved hashes are recorded in the verification appendix below.

## Limitations and remaining failures

- No failures/errors/skips remain in the final 143-test verification. The two older fallback-response failures documented in the unchanged Issue B report were not rerun or addressed here; this task does not claim to fix those unrelated issues.
- The assessment still has no structured living-expense/external-liability input model and no verified income or lender rules. The new section identifies those unavailable inputs and returns INSUFFICIENT_DATA; it does not introduce underwriting or an affordability verdict.
- The targeted native route handles standalone additional-EMI affordability and loan-details-plus-proposed-EMI affordability. Compounds requesting unrelated banking capabilities retain their existing coordinator. Loan-details compounds without a supplied proposal retain their existing Issue B routing.
- Spoken amounts follow established parser conventions. Unsupported or ambiguous amounts require clarification; no new general financial-information parser was introduced.
- The B3 explanation uses English alongside the existing multilingual introductions, consistent with the previous appended loan breakdown. Full translation of the new section was not added.
- No live Groq, OpenAI, Gemini, Prisma or Timbre calls occurred. Live provider, voice, microphone and speaker behavior remain unverified. No frontend, provider configuration, API key, model selection, authentication/ownership logic, schema, seed data, PendingAction or account-security implementation changed.

Work stops after B3. Issue C and other remediation were not started. Backend/frontend remain stopped; no restart was attempted.

## Verification appendix

Issue A files checked against the fresh B3 entry hashes:

| File | Unchanged SHA-256 |
| --- | --- |
| `services/assistant_service.py` | `c2999bdb137e2acca4aeb333eb251fd305b20c9ccfdcd2df72c681a71dd417c2` |
| `backend/test_vaani_critical_defect_remediation.py` | `4580ffa34474b072fa2d2c8401ab035ffde43aa01dc85ada5cb88560a295d979` |
| `reports/vaani_issue_a_scope_isolation_remediation.md` | `33fd444f64b1d786be64af6ef257079bb753926eaf22bf3054bf02277634e5d3` |

## Individual final test results

All 143 tests below passed in the final canonical isolated run. Names and module counts reconcile to the runner total.

### backend.test_loan_phase3c

| Test | Result |
| --- | --- |
| `SimulationTests.test_baseline_and_savings_conservation` | PASS |
| `SimulationTests.test_prepayments_timing_and_multiple` | PASS |
| `SimulationTests.test_month_end_leap_and_half_up` | PASS |
| `SimulationTests.test_zero_and_invalid_data` | PASS |
| `SimulationTests.test_invalid_excessive_inputs` | PASS |
| `SimulationTests.test_authentication_isolation_and_readonly_tool` | PASS |
| `SimulationTests.test_assistant_never_proposes_payment` | PASS |
| `SimulationTests.test_inconsistent_schedule_rejected` | PASS |
| `SimulationTests.test_paid_prefix_simulates_only_remaining_principal` | PASS |
| `SimulationTests.test_zero_rate_exact_duration_and_between_due_prepayment` | PASS |
| `SimulationTests.test_early_payoff_caps_and_exposes_unused_prepayment` | PASS |
| `SimulationTests.test_orchestrator_intercepts_before_payment_or_model` | PASS |
| `SimulationTests.test_unrelated_financial_queries_are_not_intercepted` | PASS |

### backend.test_loan_phase3d

| Test | Result |
| --- | --- |
| `EligibilityTests.test_healthy_facts_decimal_ratio_and_no_mutation` | PASS |
| `EligibilityTests.test_overdue_and_late_history_are_facts_not_denial` | PASS |
| `EligibilityTests.test_missing_zero_negative_income_never_uses_profile_or_balance` | PASS |
| `EligibilityTests.test_missing_schedule_and_history` | PASS |
| `EligibilityTests.test_decimal_half_up_tie` | PASS |
| `EligibilityTests.test_inconsistent_schedule_and_unverified_paid_rows` | PASS |
| `EligibilityTests.test_stale_schedule_emi_cannot_understate_obligations` | PASS |
| `EligibilityTests.test_multiple_loans_include_all_obligations_even_with_focus` | PASS |
| `EligibilityTests.test_foreign_invalid_refs_and_authentication` | PASS |
| `EligibilityTests.test_input_contract_and_no_internal_identifiers` | PASS |
| `EligibilityTests.test_missing_public_reference_is_not_created` | PASS |
| `EligibilityTests.test_readonly_tool_and_session_revocation` | PASS |
| `EligibilityTests.test_orchestrator_readonly_boundary` | PASS |
| `EligibilityTests.test_english_hindi_kannada_and_explicit_income_only` | PASS |

### backend.test_loan_phase3e

| Test | Result |
| --- | --- |
| `AdvisorTests.test_integrated_obligations_provenance_and_no_mutation` | PASS |
| `AdvisorTests.test_multiple_loans_and_cluster` | PASS |
| `AdvisorTests.test_overdue_late_and_priority` | PASS |
| `AdvisorTests.test_explicit_missing_nonpositive_income_and_no_profile_inference` | PASS |
| `AdvisorTests.test_missing_schedule_keeps_records_but_inconsistent_schedule_is_excluded` | PASS |
| `AdvisorTests.test_simulator_reuse_and_estimates_are_not_executed` | PASS |
| `AdvisorTests.test_api_auth_owner_validation_no_ids_and_readonly` | PASS |
| `AdvisorTests.test_no_automatic_scenario_or_invented_figures` | PASS |
| `AdvisorTests.test_unreadable_core_terms_reduce_coverage_and_bad_scenario_is_unavailable` | PASS |
| `AdvisorTests.test_orchestrator_advice_never_proposes_payment` | PASS |
| `AdvisorTests.test_english_hindi_kannada_and_hypothetical_requests` | PASS |
| `IssueBLoanRemediationTests.test_valid_record_without_schedule_retains_advisor_coverage_and_emi` | PASS |
| `IssueBLoanRemediationTests.test_valid_schedule_preserves_schedule_indicators_and_recorded_breakdown` | PASS |
| `IssueBLoanRemediationTests.test_present_but_empty_schedule_is_inconsistent_not_merely_missing` | PASS |
| `IssueBLoanRemediationTests.test_corrupt_schedule_cannot_fall_back_to_valid_recorded_emi` | PASS |
| `IssueBLoanRemediationTests.test_advisor_without_schedule_renders_breakdown_without_invented_history` | PASS |
| `IssueBLoanRemediationTests.test_native_affordability_has_owned_breakdown_and_missing_income_limits` | PASS |
| `IssueBLoanRemediationTests.test_recorded_emi_ratio_is_arithmetic_not_an_affordability_verdict` | PASS |
| `IssueBLoanRemediationTests.test_missing_recorded_emi_does_not_display_tool_estimate_as_recorded` | PASS |
| `IssueBLoanRemediationTests.test_compound_details_and_additional_emi_falls_through_to_coordinator` | PASS |
| `IssueBLoanRemediationTests.test_standalone_additional_emi_and_monthly_contribution_remain_advisory` | PASS |
| `IssueBLoanRemediationTests.test_standalone_affordability_keeps_native_eligibility_workflow` | PASS |
| `IssueBLoanRemediationTests.test_normal_loan_details_do_not_activate_advisor` | PASS |
| `IssueBLoanRemediationTests.test_breakdown_tool_failure_retains_assessment_and_reports_failure` | PASS |
| `IssueBLoanRemediationTests.test_foreign_loan_and_revoked_session_cannot_retrieve_breakdown` | PASS |
| `IssueBLoanRemediationTests.test_mixed_schedules_include_recorded_obligations_without_partial_schedule_totals` | PASS |
| `AdditionalEmiAffordabilityTests.test_exact_manual_compound_prompt_displays_18080_and_complete_loan_details` | PASS |
| `AdditionalEmiAffordabilityTests.test_missing_income_expenses_and_external_debts_are_explicit` | PASS |
| `AdditionalEmiAffordabilityTests.test_explicit_income_does_not_turn_commitment_into_an_affordability_verdict` | PASS |
| `AdditionalEmiAffordabilityTests.test_available_existing_loan_indicators_do_not_claim_proposed_emi_is_affordable` | PASS |
| `AdditionalEmiAffordabilityTests.test_numeric_spoken_and_compact_amount_conventions` | PASS |
| `AdditionalEmiAffordabilityTests.test_decimal_additional_emi_uses_exact_currency_arithmetic` | PASS |
| `AdditionalEmiAffordabilityTests.test_other_amounts_in_prompt_are_not_treated_as_the_proposed_emi` | PASS |
| `AdditionalEmiAffordabilityTests.test_missing_recorded_emi_does_not_use_loan_details_calculated_fallback` | PASS |
| `AdditionalEmiAffordabilityTests.test_all_active_recorded_emis_are_included_and_closed_loan_is_excluded` | PASS |
| `AdditionalEmiAffordabilityTests.test_invalid_or_ambiguous_proposed_amount_requires_clarification` | PASS |
| `AdditionalEmiAffordabilityTests.test_standalone_affordability_without_proposed_amount_keeps_existing_behavior` | PASS |
| `AdditionalEmiAffordabilityTests.test_foreign_focus_cannot_leak_a_combined_commitment` | PASS |

### backend.test_vaani_critical_defect_remediation

| Test | Result |
| --- | --- |
| `VaaniCriticalDefectRemediationTests.test_p0_scam_exact_manual_prompt_detected_high_or_critical` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p0_scam_variants_and_legitimate_vs_educational_boundaries` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p0_last_5_largest_and_filter_this_month_when_november_empty` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p0_this_month_spending_merchants_category_savings_no_silent_substitution` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p0_this_month_with_current_month_transactions_filters_accurately` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p1_loan_repayment_and_eligibility_consistent_without_schedule` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p1_loan_repayment_and_eligibility_consistent_with_schedule` | PASS |
| `VaaniCriticalDefectRemediationTests.test_p1_cards_and_loan_query_does_not_leak_account_balance_or_recent_transactions` | PASS |
| `ResponseScopeIsolationTests.test_november_excludes_october_and_all_time` | PASS |
| `ResponseScopeIsolationTests.test_cards_and_loans_only_exclusion_forms` | PASS |
| `ResponseScopeIsolationTests.test_transactions_and_top_merchants_both_selected` | PASS |
| `ResponseScopeIsolationTests.test_positive_all_time_reporting_preserved` | PASS |
| `ResponseScopeIsolationTests.test_recent_transactions_preserved_and_original_prompt_retained` | PASS |
| `ResponseScopeIsolationTests.test_last_five_and_largest_preserved` | PASS |
| `ResponseScopeIsolationTests.test_empty_november_reports_zero_without_substitution` | PASS |
| `ResponseScopeIsolationTests.test_balance_only_preserved` | PASS |
| `ResponseScopeIsolationTests.test_exclusions_before_positive_period_do_not_override_it` | PASS |
| `ResponseScopeIsolationTests.test_positive_requests_after_exclusion_survive` | PASS |
| `ResponseScopeIsolationTests.test_only_november_lists_are_scoped_without_negative_clause` | PASS |
| `ResponseScopeIsolationTests.test_month_comparison_preserved` | PASS |
| `ResponseScopeIsolationTests.test_single_month_transaction_list_respects_excluded_month` | PASS |
| `ResponseScopeIsolationTests.test_positive_all_time_after_exclusion_survives` | PASS |
| `ResponseScopeIsolationTests.test_rule_based_balance_does_not_activate_excluded_transactions` | PASS |
| `ResponseScopeIsolationTests.test_numbered_exclusions_do_not_activate_history_or_merchants` | PASS |

### backend.test_vaani_core_agent_readiness

| Test | Result |
| --- | --- |
| `ToolRegistryGovernanceTests.test_tool_metadata_registry_complete_and_unique` | PASS |
| `ToolRegistryGovernanceTests.test_model_exposed_tools_reconciled_across_all_surfaces` | PASS |
| `ToolRegistryGovernanceTests.test_blocked_tools_withheld_with_documented_exclusion_reasons` | PASS |
| `ToolRegistryGovernanceTests.test_tool_schema_and_argument_validation_consistency` | PASS |
| `ToolRegistryGovernanceTests.test_no_unauthorized_direct_mutation_tools_exposed` | PASS |
| `VaaniCoreAgentReadinessTests.test_canonical_four_domain_compound_request` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_a_simple_banking_balance_and_customer_isolation` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_b_compound_financial_analysis` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_c_transaction_investigation_with_dependent_risk_assessment` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_d_loan_intelligence_details_emi_burden_and_affordability` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_e_card_security_inspection_and_confirmation_boundary` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_f_scam_detection` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_g_multilingual_interaction_en_hi_kn` | PASS |
| `VaaniCoreAgentReadinessTests.test_scenario_h_voice_interaction_prisma_v3_and_timbre_v25` | PASS |
| `VaaniCoreAgentReadinessTests.test_compound_request_handles_partial_tool_failure_gracefully` | PASS |
| `VaaniCoreAgentReadinessTests.test_multi_turn_conversation_memory_and_concurrent_ref_thread_safety` | PASS |

### backend.test_assistant_service

| Test | Result |
| --- | --- |
| `AssistantOrchestrationTests.test_long_banking_request_decomposes_all_read_intents` | PASS |
| `AssistantOrchestrationTests.test_multi_intent_reads_run_concurrently_and_are_reported_by_section` | PASS |
| `AssistantOrchestrationTests.test_multi_intent_partial_tool_failure_keeps_other_sections_and_marks_unavailable` | PASS |
| `AssistantOrchestrationTests.test_banking_request_after_support_proposal_is_isolated_from_ticket_state` | PASS |
| `AssistantOrchestrationTests.test_balance_transactions_and_loans_render_as_separate_structured_sections` | PASS |
| `AssistantOrchestrationTests.test_authenticated_dispatch_response_and_turn_persistence` | PASS |
| `AssistantOrchestrationTests.test_customer_cannot_use_another_principals_conversation` | PASS |
| `AssistantOrchestrationTests.test_contract_validates_text_and_speech_inputs` | PASS |
| `AssistantOrchestrationTests.test_temporary_intent_routing_covers_financial_and_unavailable_features` | PASS |
| `AssistantOrchestrationTests.test_service_errors_are_sanitized_and_turns_persist` | PASS |
| `AssistantOrchestrationTests.test_state_changing_request_never_executes_without_confirmation` | PASS |
| `AssistantOrchestrationTests.test_support_ticket_creation_routing_precedes_banking_lookups` | PASS |
| `AssistantOrchestrationTests.test_support_status_and_ordinary_banking_routes_are_preserved` | PASS |
| `AssistantOrchestrationTests.test_cross_feature_banking_query_routing_consistency` | PASS |
| `AssistantOrchestrationTests.test_principal_must_be_live_and_allowlisted` | PASS |
| `AssistantOrchestrationTests.test_speech_interfaces_are_injected_and_language_metadata_is_kept` | PASS |
| `AssistantOrchestrationTests.test_unconfigured_speech_fails_without_external_calls` | PASS |
| `AssistantOrchestrationTests.test_unauthenticated_dependency_rejects_request` | PASS |
| `AssistantOrchestrationTests.test_retry_after_failure_does_not_corrupt_history_with_consecutive_assistant_messages` | PASS |
| `AssistantOrchestrationTests.test_groq_safe_error_metadata_recognizes_tool_use_failed` | PASS |
| `AssistantOrchestrationTests.test_financial_intelligence_intent_routing_acceptance_criteria` | PASS |
| `AssistantOrchestrationTests.test_customer_support_slot_retention_across_turns` | PASS |
| `AssistantOrchestrationTests.test_customer_support_ticket_retrieval_prioritizes_latest_ticket` | PASS |

### backend.test_provider_egress

| Test | Result |
| --- | --- |
| `ProviderEgressTests.test_all_model_visible_tools_have_explicit_closed_contracts` | PASS |
| `ProviderEgressTests.test_unknown_and_blocked_tools_fail_closed` | PASS |
| `ProviderEgressTests.test_schema_drift_rejects_unexpected_top_level_nested_and_array_item_fields` | PASS |
| `ProviderEgressTests.test_history_memory_attachment_and_transcript_wire` | PASS |
| `ProviderEgressTests.test_nested_tool_wire_and_protocol_ids` | PASS |
| `ProviderEgressTests.test_raw_profile_tool_is_withheld` | PASS |
| `ProviderEgressTests.test_camelcase_nested_secrets_and_opaque_refs` | PASS |
| `ProviderEgressTests.test_argument_history_and_signed_urls` | PASS |
| `ProviderEgressTests.test_prefixed_and_prose_embedded_json_and_statement_capability` | PASS |
| `ProviderEgressTests.test_international_and_unstructured_pii_redaction` | PASS |
| `ProviderEgressTests.test_labelled_and_unlabelled_secrets_redaction` | PASS |
| `ProviderEgressTests.test_confirmation_and_statement_download_capabilities_excluded_from_proposal_tools` | PASS |
| `ProviderEgressTests.test_prompt_injection_in_tool_outputs_is_neutralized` | PASS |
| `ProviderEgressTests.test_large_financial_amount_and_numeric_opaque_reference` | PASS |
| `ProviderEgressTests.test_recovery_flattening_enforces_closed_contract_and_blocks_profile` | PASS |
