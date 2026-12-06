# VaaniShield - Issue A: Response Scope Isolation Remediation

Date: 15 November 2026 (Asia/Calcutta). Status: IMPLEMENTED AND VERIFIED. Issue A only; work stopped after verification.

## Files and functions changed

| File | Session change |
| --- | --- |
| `services/assistant_service.py` | Narrow intent normalization, bounded merchant matching, month-scoped transaction selection, and consistent intent views at parser/router entry points. |
| `backend/test_vaani_critical_defect_remediation.py` | Import `_multi_read_plan`; add `ResponseScopeIsolationTests` using the existing disposable seeded fixture. Existing regression methods are unchanged. |
| `reports/vaani_issue_a_scope_isolation_remediation.md` | This requested report. |

Production functions: new `_response_scope_intent_text`; modified `_required_tools_for_question`, `_multi_read_plan`, `RuleBasedIntentRouter.route`, and `AssistantOrchestrator.process_turn` (transaction-parser invocation only).

Test functions added: `ResponseScopeIsolationTests._respond`, `ResponseScopeIsolationTests._add_november_transaction`, and the 16 `test_*` methods listed below. The new class reuses the existing `setUp` and `tearDown` implementations without changing them.

## Root causes and implementation

| Defect | Correction and evidence |
| --- | --- |
| A1: negative all-time wording activated all-time mode | The planner detects periods and all-time intent in a local view with excluded reporting phrases masked. Excluded October/year mentions cannot override positive November scope. Both all-time and overall positive requests still work. |
| A2: `transaction.*merchant` consumed independent intents | Replaced the unbounded fragment with `\btransaction(?:'s)?\s+merchant\b`. Combined transaction-history and top-merchants requests select and render both capabilities. |
| A3: exclusions activated balances/history | A fixed reporting vocabulary recognizes Do not include, Don't include (straight/curly apostrophe), Exclude, Excluding, Without, Not, and No. It handles coordinated exclusions and numbered modifiers. Only continues to qualify the positive requested scope; not only/not just remain additive. Positive requests elsewhere survive. The fallback intent router uses the same view. |
| A4: historical recent transactions appended to month reports | For ordinary explicit-month reporting, replace unfiltered `get_recent_transactions` selection with `search_transactions`; existing planning supplies the requested month dates. The transaction-intelligence caller also uses the intent view so excluded month names cannot create a multi-month range. Empty November reports zero/INSUFFICIENT_DATA without substituting historical amounts. |

Normalization is local to intent detection and query planning. The original customer prompt remains available for persistence, LLM reasoning, and response generation; a regression inspects the mock provider messages to verify this. No global word deletion or prompt mutation was introduced.

Financial calculations, tool contracts, formatter implementations, database schema, provider settings, and banking/security action logic are unchanged. Explicit last-N history, largest-transaction output, month comparisons, and transaction-risk reference-discovery dependencies retain their existing behavior. No handoff update was required by the inspected project workflow; the existing handoff remains unchanged.

## New Issue A regressions

All 16 passed in the final combined run. Tests use temporary SQLite databases, deterministic seeded August-October 2026 data, an explicit November 2026 fixture when needed, and offline MockLLMProvider instances. Selection assertions are paired with executed-tool and rendered-section assertions where applicable.

| Test method (`ResponseScopeIsolationTests`) | Final result |
| --- | --- |
| `test_november_excludes_october_and_all_time` | PASS |
| `test_cards_and_loans_only_exclusion_forms` | PASS |
| `test_transactions_and_top_merchants_both_selected` | PASS |
| `test_positive_all_time_reporting_preserved` | PASS |
| `test_recent_transactions_preserved_and_original_prompt_retained` | PASS |
| `test_last_five_and_largest_preserved` | PASS |
| `test_empty_november_reports_zero_without_substitution` | PASS |
| `test_balance_only_preserved` | PASS |
| `test_exclusions_before_positive_period_do_not_override_it` | PASS |
| `test_positive_requests_after_exclusion_survive` | PASS |
| `test_only_november_lists_are_scoped_without_negative_clause` | PASS |
| `test_month_comparison_preserved` | PASS |
| `test_single_month_transaction_list_respects_excluded_month` | PASS |
| `test_positive_all_time_after_exclusion_survives` | PASS |
| `test_rule_based_balance_does_not_activate_excluded_transactions` | PASS |
| `test_numbered_exclusions_do_not_activate_history_or_merchants` | PASS |

## Test commands actually executed

The existing runner interface was read before use: positional suite/module/test names only. It configures a verified disposable root, copies the workspace database as a read-only source, and opens/initializes only the destination. No invented runner flags were used.

Command T (targeted; repeated as tests were added):

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_vaani_critical_defect_remediation.ResponseScopeIsolationTests
```

Command R (required existing modules plus the added Issue A class):

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_vaani_critical_defect_remediation backend.test_vaani_core_agent_readiness
```

Command F (financial/transaction/assistant regressions):

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_financial_data_scope backend.test_financial_intelligence_boundaries backend.test_financial_intelligence_audit backend.test_financial_intelligence_remediation_phase1 backend.test_financial_intelligence_remediation_phase2 backend.test_transaction_intelligence_phase1 backend.test_transaction_risk_assistant backend.test_assistant_service
```

Command ALL (final verification of the final implementation):

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_vaani_critical_defect_remediation backend.test_vaani_core_agent_readiness backend.test_financial_data_scope backend.test_financial_intelligence_boundaries backend.test_financial_intelligence_audit backend.test_financial_intelligence_remediation_phase1 backend.test_financial_intelligence_remediation_phase2 backend.test_transaction_intelligence_phase1 backend.test_transaction_risk_assistant backend.test_assistant_service
```

| Execution order | Command | Tests | Passed | Failures | Errors | Skips |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | T | 12 | 11 | 1 | 0 | 0 |
| 2 | T | 13 | 12 | 1 | 0 | 0 |
| 3 | T | 13 | 13 | 0 | 0 | 0 |
| 4 | R | 37 | 36 | 1 | 0 | 0 |
| 5 | R | 37 | 37 | 0 | 0 | 0 |
| 6 | T | 15 | 14 | 1 | 0 | 0 |
| 7 | R | 39 | 39 | 0 | 0 | 0 |
| 8 | F | 81 | 81 | 0 | 0 | 0 |
| 9 | T | 15 | 15 | 0 | 0 | 0 |
| 10 | ALL | 121 | 121 | 0 | 0 | 0 |

The final combined run completed in 33.549 seconds. Its 121 results include all 16 new Issue A tests, all 8 pre-existing critical-remediation tests, all 16 core-readiness tests, and 81 financial/transaction/assistant regression tests. Final module totals:

| Module | Passed | Failures/errors/skips |
| --- | ---: | --- |
| `backend.test_vaani_critical_defect_remediation` | 24 | 0 / 0 / 0 |
| `backend.test_vaani_core_agent_readiness` | 16 | 0 / 0 / 0 |
| `backend.test_financial_data_scope` | 2 | 0 / 0 / 0 |
| `backend.test_financial_intelligence_boundaries` | 1 | 0 / 0 / 0 |
| `backend.test_financial_intelligence_audit` | 26 | 0 / 0 / 0 |
| `backend.test_financial_intelligence_remediation_phase1` | 5 | 0 / 0 / 0 |
| `backend.test_financial_intelligence_remediation_phase2` | 5 | 0 / 0 / 0 |
| `backend.test_transaction_intelligence_phase1` | 10 | 0 / 0 / 0 |
| `backend.test_transaction_risk_assistant` | 9 | 0 / 0 / 0 |
| `backend.test_assistant_service` | 23 | 0 / 0 / 0 |

Development failures, all resolved and covered by the final run:

1. `ResponseScopeIsolationTests.test_month_comparison_preserved`: the new assertion expected "Monthly comparison:" but the established label is "Monthly spending comparison:". Corrected the test and asserted the November/October result periods; production formatting was unchanged.
2. `ResponseScopeIsolationTests.test_single_month_transaction_list_respects_excluded_month`: the native transaction parser included October as part of a range. Fixed its caller to supply the same intent-only exclusion view.
3. `VaaniCoreAgentReadinessTests.test_scenario_c_transaction_investigation_with_dependent_risk_assessment`: the first month-list substitution removed an existing transaction-risk reference-discovery dependency. Limited substitution to reporting requests, preserving the risk workflow. The existing core test then passed.
4. `ResponseScopeIsolationTests.test_rule_based_balance_does_not_activate_excluded_transactions`: the fallback router still interpreted excluded history positively. Applied the same local normalization in `RuleBasedIntentRouter.route`.

`git diff --check -- services/assistant_service.py backend/test_vaani_critical_defect_remediation.py` also completed successfully. No packages were installed or upgraded. No live provider calls or credit-consuming tests were run. The existing financial final-validation test that explicitly performs a live Gnani voice round trip was not invoked; offline financial modules and core voice doubles provided the relevant regression checks.

## Workspace database preservation

| Snapshot | File | Size (bytes) | SHA-256 |
| --- | --- | ---: | --- |
| Before implementation | `data/vaanishield.db` | 3870720 | `24c174bdd50ae4efe4f27f5713241513762e7a66bf654eb43d1516a335e51b06` |
| After implementation and verification | `data/vaanishield.db` | 3870720 | `24c174bdd50ae4efe4f27f5713241513762e7a66bf654eb43d1516a335e51b06` |

Size and SHA-256 are identical. No workspace database writes, reseeding, migrations, or cleanup were performed. All test mutations were confined to disposable databases. The runner overwrote its standard `reports/isolated_selected_tests.txt` during execution; that pre-existing log was restored byte-for-byte afterward. The final runner output was retained in the system temporary directory as `vaani_issue_a_final_121_tests.txt`; individual outcomes are included in this report.

## Git and file preservation

Initial Git status: 422 entries. Final Git status: 423 entries. All pre-existing status entries are preserved; the only added entry is this report. The assistant module was already modified and the critical-remediation test file was already untracked at entry. File hashes, rather than Git status alone, were used to verify preservation of existing workspace content.

The entry snapshot covered all 519 files returned by `rg --files -g !scratch/** -g !data/**`; comparing those hashes after verification found changes only in the two authorized source/test files. The workspace database was hashed separately. No Git staging, commit, push, reset, checkout, clean, revert, rebase, or other Git-state mutation was performed.

<details><summary>Exact Git status before implementation</summary>

```text
 M .gitignore
 M backend/__init__.py
 M backend/account_application_routes.py
 M backend/agent_routes.py
 M backend/api_models.py
 M backend/assistant_routes.py
 M backend/assistant_voice_routes.py
 M backend/auth.py
 M backend/customer_routes.py
 M backend/main.py
 M backend/test_account_correction.py
 M backend/test_account_opening.py
 M backend/test_assistant_service.py
 M backend/test_auth.py
 M backend/test_conversational_support_assistant.py
 M backend/test_customer_routes.py
 M backend/test_customer_support_api.py
 M backend/test_customer_support_assistant.py
 M backend/test_legacy_customer_routes.py
 M backend/test_llm_integration.py
 M backend/test_pending_action_confirmation.py
 M backend/test_phase3_refinements.py
 M backend/test_phase3_unified_agent.py
 M backend/test_phase4_voice_support.py
 M backend/test_post_demo_refinements.py
 M backend/test_prisma_speech.py
 M backend/test_scam_assessments.py
 M backend/test_scam_voice_assessments.py
 M backend/test_speech_integration.py
 M backend/test_transaction_risk_assistant.py
 M backend/voice_routes.py
 M data/audio/warning_kn.wav
 M frontend/api_client.py
 M frontend/app.py
 M frontend/assets/styles.css
 M frontend/components/account_application_chat.py
 M frontend/components/conversation.py
 M frontend/components/fintech_ui.py
 M frontend/components/floating_assistant.py
 M frontend/components/voice_capture/voice.js
 M frontend/components/voice_composer.py
 M frontend/components/wake_word.py
 M frontend/pages/account_opening.py
 M frontend/pages/assistant.py
 M frontend/session_state.py
 M frontend/test_assistant_submission.py
 M frontend/test_kyc_chat_upload.py
 M frontend/test_phase3_voice_bridge.py
 M frontend/test_phase5_copilot_ux.py
 M frontend/test_session_state.py
 M frontend/test_voice_lifecycle.js
 M services/__init__.py
 M services/account_application_assistant.py
 M services/account_application_service.py
 M services/agent_tools.py
 M services/assistant_service.py
 M services/banking_service.py
 M services/database.py
 M services/financial_advisor.py
 M services/financial_intelligence.py
 M services/gnani_speech.py
 M services/llm_adapters.py
 M services/llm_interfaces.py
 M services/notification_service.py
 M services/pending_action_service.py
 M services/scam_risk_engine.py
 M services/seed_data.py
 M services/speech_adapters.py
 M services/support_draft_service.py
 M services/transaction_risk_persistence.py
?? backend/card_workflow_routes.py
?? backend/kyc_test_fixtures.py
?? backend/loan_advisor_routes.py
?? backend/loan_eligibility_routes.py
?? backend/loan_simulation_routes.py
?? backend/payment_intelligence_routes.py
?? backend/test_account_management_phase1.py
?? backend/test_account_management_phase2.py
?? backend/test_account_management_phase3.py
?? backend/test_account_onboarding_lifecycle.py
?? backend/test_account_opening_enhancement.py
?? backend/test_account_provisioning.py
?? backend/test_account_readiness.py
?? backend/test_agent_authenticated_boundary.py
?? backend/test_assistant_reliability.py
?? backend/test_card_assistant.py
?? backend/test_card_migration.py
?? backend/test_card_operations.py
?? backend/test_card_replacements.py
?? backend/test_card_workflow_assistant.py
?? backend/test_card_workflow_migration.py
?? backend/test_database_isolation.py
?? backend/test_demo_reliability.py
?? backend/test_financial_intelligence_audit.py
?? backend/test_financial_intelligence_final_validation.py
?? backend/test_financial_intelligence_remediation_phase1.py
?? backend/test_financial_intelligence_remediation_phase2.py
?? backend/test_interrupted_support_workflow.py
?? backend/test_kyc_pdf_upload.py
?? backend/test_loan_phase1.py
?? backend/test_loan_phase2a.py
?? backend/test_loan_phase2b.py
?? backend/test_loan_phase2b_security_verification.py
?? backend/test_loan_phase3a.py
?? backend/test_loan_phase3b.py
?? backend/test_loan_phase3c.py
?? backend/test_loan_phase3d.py
?? backend/test_loan_phase3e.py
?? backend/test_payment_intelligence_phase2.py
?? backend/test_phase2a_security.py
?? backend/test_provider_egress.py
?? backend/test_task1_regressions.py
?? backend/test_task1_support_workflow.py
?? backend/test_task1b_acceptance.py
?? backend/test_task2_multilingual_intelligence.py
?? backend/test_task2b_natural_voice_and_reports.py
?? backend/test_task3_conversational_intelligence.py
?? backend/test_transaction_intelligence_phase1.py
?? backend/test_vaani_core_agent_readiness.py
?? backend/test_vaani_critical_defect_remediation.py
?? backend/transaction_intelligence_routes.py
?? conftest.py
?? frontend/browser_test_support.py
?? frontend/components/card_operations.py
?? frontend/components/card_workflows.py
?? frontend/components/financial_views.py
?? frontend/components/loan_advisor.py
?? frontend/components/loan_eligibility.py
?? frontend/components/loan_simulator.py
?? frontend/components/transaction_explorer.py
?? frontend/security_helpers.py
?? frontend/test_account_choice_layout.py
?? frontend/test_account_onboarding_lifecycle.py
?? frontend/test_account_opening_enhancement.py
?? frontend/test_account_provisioning.py
?? frontend/test_account_ux_refinement.py
?? frontend/test_card_operations.py
?? frontend/test_card_replacements.py
?? frontend/test_card_workflow_layout.py
?? frontend/test_demo_processing_readability.py
?? frontend/test_financial_intelligence_remediation_phase1.py
?? frontend/test_interrupted_support_composer.py
?? frontend/test_kyc_pdf_upload.py
?? frontend/test_loan_phase1_ui.py
?? frontend/test_loan_phase2a_ui.py
?? frontend/test_loan_phase2b_ui.py
?? frontend/test_loan_phase3a_ui.py
?? frontend/test_loan_phase3b_ui.py
?? frontend/test_loan_phase3c_ui.py
?? frontend/test_loan_phase3d_ui.py
?? frontend/test_loan_phase3e_ui.py
?? frontend/test_payment_intelligence_phase2.py
?? frontend/test_phase2a_security_ui.py
?? frontend/test_sign_out.py
?? frontend/test_task1b_layout_and_sync.py
?? frontend/test_transaction_intelligence_phase1.py
?? reports/AUTONOMOUS_ENGINEERING_SPRINT_REPORT.md
?? reports/VAANISHIELD_COMPREHENSIVE_TECHNICAL_AUDIT.md
?? reports/account_enhancement_backend_tests.txt
?? reports/account_enhancement_database_verification.json
?? reports/account_enhancement_frontend_tests.txt
?? reports/account_enhancement_git_status.txt
?? reports/account_enhancement_initial_tests.txt
?? reports/account_enhancement_new_backend_tests.txt
?? reports/account_enhancement_new_tests.txt
?? reports/account_enhancement_preservation.json
?? reports/account_enhancement_regression_tests.txt
?? reports/account_enhancement_unified_agent_tests.txt
?? reports/account_enhancement_voice_tests.txt
?? reports/account_management_comprehensive_audit.md
?? reports/account_management_final_validation.md
?? reports/account_management_phase1_implementation.md
?? reports/account_management_phase2_implementation.md
?? reports/account_management_phase3_implementation.md
?? reports/account_opening_enhancement.md
?? reports/account_opening_ux_refinement.md
?? reports/account_ux_additional_tests.txt
?? reports/account_ux_backend_tests.txt
?? reports/account_ux_browser_startup.json
?? reports/account_ux_choice_layout.json
?? reports/account_ux_database_verification.json
?? reports/account_ux_focused_tests.txt
?? reports/account_ux_frontend_tests.txt
?? reports/account_ux_git_status.txt
?? reports/account_ux_incremental_diff.txt
?? reports/account_ux_initial_tests.txt
?? reports/account_ux_layout_tests.txt
?? reports/account_ux_optional_browser_test.txt
?? reports/account_ux_preservation.json
?? reports/account_ux_streamlit_startup.json
?? reports/account_ux_streamlit_startup.txt
?? reports/account_ux_voice_tests.txt
?? reports/agent_enhancement_handoff.md
?? reports/agent_enhancement_master_plan.md
?? reports/agent_task_00_audit_verification.md
?? reports/agent_task_01_baseline.json
?? reports/agent_task_01_baseline_tests.txt
?? reports/agent_task_01_final_focused_tests.txt
?? reports/agent_task_01_final_provider_regression_tests.txt
?? reports/agent_task_01_focused_privacy_tests.txt
?? reports/agent_task_01_focused_tests.txt
?? reports/agent_task_01_independent_security_review.md
?? reports/agent_task_01_initial_boundary_tests.txt
?? reports/agent_task_01_initial_focused_tests.txt
?? reports/agent_task_01_llm_integration_tests.txt
?? reports/agent_task_01_preservation.json
?? reports/agent_task_01_regression_tests.txt
?? reports/agent_task_01_security_privacy.md
?? reports/assistant_latency_after.json
?? reports/assistant_latency_before.json
?? reports/assistant_reliability.md
?? reports/assistant_reliability_test_results.json
?? reports/benchmark_assistant_latency.py
?? reports/card_foundation_additional_tests.txt
?? reports/card_foundation_backend_initial_regression.txt
?? reports/card_foundation_backend_tests.txt
?? reports/card_foundation_contract_tests.txt
?? reports/card_foundation_final_focused_tests.txt
?? reports/card_foundation_focused_tests.txt
?? reports/card_foundation_frontend_tests.txt
?? reports/card_foundation_git_status.txt
?? reports/card_foundation_incremental_diff.txt
?? reports/card_foundation_initial_tests.txt
?? reports/card_foundation_migration_tests.txt
?? reports/card_foundation_preservation.json
?? reports/card_foundation_reference_integration_tests.txt
?? reports/card_foundation_reference_privacy_test.txt
?? reports/card_foundation_regression_fix_tests.txt
?? reports/card_foundation_service_tests.txt
?? reports/card_foundation_voice_tests.txt
?? reports/card_replacement_assistant_tests.txt
?? reports/card_replacement_backend_tests.txt
?? reports/card_replacement_button_contrast.json
?? reports/card_replacement_chat_ui_debug.txt
?? reports/card_replacement_focused_tests.txt
?? reports/card_replacement_frontend_tests.txt
?? reports/card_replacement_git_status.txt
?? reports/card_replacement_incremental_diff.txt
?? reports/card_replacement_initial_tests.txt
?? reports/card_replacement_integration_initial_tests.txt
?? reports/card_replacement_migration_tests.txt
?? reports/card_replacement_preservation.json
?? reports/card_replacement_service_tests.txt
?? reports/card_replacement_streamlit_startup.json
?? reports/card_replacement_streamlit_startup.txt
?? reports/card_replacement_voice_tests.txt
?? reports/demo_backend_results.json
?? reports/demo_frontend_results.json
?? reports/final_demo_reliability.md
?? reports/financial_intelligence_comprehensive_audit.md
?? reports/financial_intelligence_final_integration_validation.md
?? reports/financial_intelligence_remediation_phase1.md
?? reports/financial_intelligence_remediation_phase2.md
?? reports/hands_free_workflow.md
?? reports/isolated_backend_tests.txt
?? reports/isolated_frontend_tests.txt
?? reports/isolated_selected_tests.txt
?? reports/isolated_services_tests.txt
?? reports/isolation_before_fixture_close_backend_tests.txt
?? reports/isolation_preoptimization_backend_tests.txt
?? reports/isolation_preoptimization_frontend_partial.txt
?? reports/kyc_pdf_upload_backend_tests.txt
?? reports/kyc_pdf_upload_fix.md
?? reports/kyc_pdf_upload_fixture_inspection.json
?? reports/kyc_pdf_upload_focused_tests.txt
?? reports/kyc_pdf_upload_frontend_tests.txt
?? reports/kyc_pdf_upload_git_status.txt
?? reports/kyc_pdf_upload_preservation.json
?? reports/loan3c_backend_tests.txt
?? reports/loan3c_existing_account_contract_check.txt
?? reports/loan3c_final_git_status.txt
?? reports/loan3c_final_routing_tests.txt
?? reports/loan3c_focused_tests.txt
?? reports/loan3c_frontend_tests.txt
?? reports/loan3c_incremental_diff.txt
?? reports/loan3c_loan_regressions.txt
?? reports/loan3c_loan_regressions_output.txt
?? reports/loan3c_preservation.json
?? reports/loan3c_voice_tests.txt
?? reports/loan3d_backend_tests.txt
?? reports/loan3d_final_git_status.txt
?? reports/loan3d_focused_tests.txt
?? reports/loan3d_frontend_tests.txt
?? reports/loan3d_incremental_diff.txt
?? reports/loan3d_loan_regressions.txt
?? reports/loan3d_loan_regressions_output.txt
?? reports/loan3d_preservation.json
?? reports/loan3d_voice_tests.txt
?? reports/loan3e_backend_tests.txt
?? reports/loan3e_final_git_status.txt
?? reports/loan3e_focused_tests.txt
?? reports/loan3e_frontend_tests.txt
?? reports/loan3e_incremental_diff.txt
?? reports/loan3e_loan_regressions.txt
?? reports/loan3e_loan_regressions_output.txt
?? reports/loan3e_preservation.json
?? reports/loan3e_voice_tests.txt
?? reports/loan_management_existing_functionality_audit.md
?? reports/loan_management_phase1_implementation.md
?? reports/loan_management_phase2a_implementation.md
?? reports/loan_management_phase2b_implementation.md
?? reports/loan_management_phase2b_security_verification.md
?? reports/loan_management_phase3a_implementation.md
?? reports/loan_management_phase3b_correctness_hardening.md
?? reports/loan_management_phase3b_implementation.md
?? reports/loan_management_phase3b_recovery_audit.md
?? reports/loan_management_phase3b_security_correctness_audit.md
?? reports/loan_management_phase3c_implementation.md
?? reports/loan_management_phase3d_implementation.md
?? reports/loan_management_phase3e_implementation.md
?? reports/logout_backend_auth_tests.txt
?? reports/logout_frontend_tests.txt
?? reports/logout_session_state_fix.md
?? reports/logout_targeted_tests.txt
?? reports/logout_voice_tests.txt
?? reports/lost_stolen_card_replacements.md
?? reports/payments_phase2_verification_demo_readiness.md
?? reports/payments_transaction_intelligence_initial_audit.md
?? reports/payments_transaction_intelligence_phase1_implementation.md
?? reports/payments_transaction_intelligence_phase2_implementation.md
?? reports/phase2b1_account_provisioning.md
?? reports/phase2b1_backend_tests.txt
?? reports/phase2b1_frontend_tests.txt
?? reports/phase2b1_git_status.txt
?? reports/phase2b1_initial_tests.txt
?? reports/phase2b1_migration_verification.json
?? reports/phase2b1_provisioning_tests.txt
?? reports/phase2b1_targeted_tests.txt
?? reports/phase2b1_ui_tests.txt
?? reports/phase2b1_voice_tests.txt
?? reports/secure_card_operations_foundation.md
?? reports/test_database_isolation_hardening.md
?? reports/test_isolation_direct_startup_tests.txt
?? reports/test_isolation_emi_diagnostic_tests.txt
?? reports/test_isolation_final_git_status.txt
?? reports/test_isolation_focused_tests.txt
?? reports/test_isolation_incremental_diff.txt
?? reports/test_isolation_preservation.json
?? reports/test_isolation_test_path_inventory.json
?? reports/transaction1_backend_selected_tests.txt
?? reports/transaction1_backend_tests.txt
?? reports/transaction1_database_incident.json
?? reports/transaction1_final_focused_tests.txt
?? reports/transaction1_final_git_status.txt
?? reports/transaction1_focused_tests.txt
?? reports/transaction1_frontend_tests.txt
?? reports/transaction1_incremental_diff.txt
?? reports/transaction1_preservation.json
?? reports/transaction1_routing_regressions.txt
?? reports/transaction1_selected_tests.txt
?? reports/transaction1_support_regressions.txt
?? reports/transaction1_targeted_regressions.txt
?? reports/transaction1_voice_tests.txt
?? reports/vaani_ai_agent_comprehensive_audit.md
?? reports/vaani_ai_core_agent_readiness.md
?? reports/vaani_ai_critical_defect_remediation.md
?? reports/vaani_critical_defect_remediation_test_log.txt
?? scratch/account_ux_baseline/
?? scratch/card_foundation_baseline/
?? scratch/card_replacement_baseline/
?? scratch/check_card_replacement_startup.py
?? scratch/evaluate_financial_intelligence.py
?? scratch/inspect_loans.py
?? scratch/isolation_baseline/
?? scratch/isolation_initial_status.txt
?? scratch/kyc_pdf_upload_baseline/
?? scratch/loan3c_baseline/
?? scratch/loan3c_initial_status.txt
?? scratch/loan3d_baseline/
?? scratch/loan3d_initial_diff_stat.txt
?? scratch/loan3d_initial_status.txt
?? scratch/loan3e_baseline/
?? scratch/loan3e_initial_diff_stat.txt
?? scratch/loan3e_initial_status.txt
?? scratch/phase2b1_baseline/
?? scratch/phase2b1_enhancement_baseline/
?? scratch/run_account_ux_checks.py
?? scratch/run_card_foundation_checks.py
?? scratch/run_card_replacement_checks.py
?? scratch/run_loan3c_checks.py
?? scratch/run_loan3d_checks.py
?? scratch/run_loan3e_checks.py
?? scratch/run_transaction1_checks.py
?? scratch/test_loan_prompts.py
?? scratch/transaction1_baseline/
?? scratch/transaction1_initial_status.txt
?? scratch/verify_card_replacement_preservation.py
?? scratch/verify_isolation_preservation.py
?? scripts/
?? services/account_management_assistant.py
?? services/account_security_service.py
?? services/account_statement_service.py
?? services/assistant_diagnostics.py
?? services/card_assistant.py
?? services/card_operations.py
?? services/card_privacy.py
?? services/card_workflow_assistant.py
?? services/card_workflows.py
?? services/database_test_isolation.py
?? services/kyc_document_validation.py
?? services/loan_advisor_assistant.py
?? services/loan_advisor_service.py
?? services/loan_eligibility_assistant.py
?? services/loan_eligibility_service.py
?? services/loan_health_service.py
?? services/loan_payment_service.py
?? services/loan_schedule_service.py
?? services/loan_simulation_assistant.py
?? services/loan_simulation_service.py
?? services/onboarding_policy.py
?? services/payment_fraud_engine.py
?? services/payment_fraud_scenarios.py
?? services/payment_intelligence_assistant.py
?? services/payment_investigation_service.py
?? services/profile_service.py
?? services/provider_egress.py
?? services/rate_limiter.py
?? services/repayment_intelligence_service.py
?? services/transaction_intelligence_assistant.py
?? services/transaction_intelligence_parser.py
?? services/transaction_intelligence_service.py
?? sitecustomize.py
```

</details>

<details><summary>Exact Git status after implementation and report creation</summary>

```text
 M .gitignore
 M backend/__init__.py
 M backend/account_application_routes.py
 M backend/agent_routes.py
 M backend/api_models.py
 M backend/assistant_routes.py
 M backend/assistant_voice_routes.py
 M backend/auth.py
 M backend/customer_routes.py
 M backend/main.py
 M backend/test_account_correction.py
 M backend/test_account_opening.py
 M backend/test_assistant_service.py
 M backend/test_auth.py
 M backend/test_conversational_support_assistant.py
 M backend/test_customer_routes.py
 M backend/test_customer_support_api.py
 M backend/test_customer_support_assistant.py
 M backend/test_legacy_customer_routes.py
 M backend/test_llm_integration.py
 M backend/test_pending_action_confirmation.py
 M backend/test_phase3_refinements.py
 M backend/test_phase3_unified_agent.py
 M backend/test_phase4_voice_support.py
 M backend/test_post_demo_refinements.py
 M backend/test_prisma_speech.py
 M backend/test_scam_assessments.py
 M backend/test_scam_voice_assessments.py
 M backend/test_speech_integration.py
 M backend/test_transaction_risk_assistant.py
 M backend/voice_routes.py
 M data/audio/warning_kn.wav
 M frontend/api_client.py
 M frontend/app.py
 M frontend/assets/styles.css
 M frontend/components/account_application_chat.py
 M frontend/components/conversation.py
 M frontend/components/fintech_ui.py
 M frontend/components/floating_assistant.py
 M frontend/components/voice_capture/voice.js
 M frontend/components/voice_composer.py
 M frontend/components/wake_word.py
 M frontend/pages/account_opening.py
 M frontend/pages/assistant.py
 M frontend/session_state.py
 M frontend/test_assistant_submission.py
 M frontend/test_kyc_chat_upload.py
 M frontend/test_phase3_voice_bridge.py
 M frontend/test_phase5_copilot_ux.py
 M frontend/test_session_state.py
 M frontend/test_voice_lifecycle.js
 M services/__init__.py
 M services/account_application_assistant.py
 M services/account_application_service.py
 M services/agent_tools.py
 M services/assistant_service.py
 M services/banking_service.py
 M services/database.py
 M services/financial_advisor.py
 M services/financial_intelligence.py
 M services/gnani_speech.py
 M services/llm_adapters.py
 M services/llm_interfaces.py
 M services/notification_service.py
 M services/pending_action_service.py
 M services/scam_risk_engine.py
 M services/seed_data.py
 M services/speech_adapters.py
 M services/support_draft_service.py
 M services/transaction_risk_persistence.py
?? backend/card_workflow_routes.py
?? backend/kyc_test_fixtures.py
?? backend/loan_advisor_routes.py
?? backend/loan_eligibility_routes.py
?? backend/loan_simulation_routes.py
?? backend/payment_intelligence_routes.py
?? backend/test_account_management_phase1.py
?? backend/test_account_management_phase2.py
?? backend/test_account_management_phase3.py
?? backend/test_account_onboarding_lifecycle.py
?? backend/test_account_opening_enhancement.py
?? backend/test_account_provisioning.py
?? backend/test_account_readiness.py
?? backend/test_agent_authenticated_boundary.py
?? backend/test_assistant_reliability.py
?? backend/test_card_assistant.py
?? backend/test_card_migration.py
?? backend/test_card_operations.py
?? backend/test_card_replacements.py
?? backend/test_card_workflow_assistant.py
?? backend/test_card_workflow_migration.py
?? backend/test_database_isolation.py
?? backend/test_demo_reliability.py
?? backend/test_financial_intelligence_audit.py
?? backend/test_financial_intelligence_final_validation.py
?? backend/test_financial_intelligence_remediation_phase1.py
?? backend/test_financial_intelligence_remediation_phase2.py
?? backend/test_interrupted_support_workflow.py
?? backend/test_kyc_pdf_upload.py
?? backend/test_loan_phase1.py
?? backend/test_loan_phase2a.py
?? backend/test_loan_phase2b.py
?? backend/test_loan_phase2b_security_verification.py
?? backend/test_loan_phase3a.py
?? backend/test_loan_phase3b.py
?? backend/test_loan_phase3c.py
?? backend/test_loan_phase3d.py
?? backend/test_loan_phase3e.py
?? backend/test_payment_intelligence_phase2.py
?? backend/test_phase2a_security.py
?? backend/test_provider_egress.py
?? backend/test_task1_regressions.py
?? backend/test_task1_support_workflow.py
?? backend/test_task1b_acceptance.py
?? backend/test_task2_multilingual_intelligence.py
?? backend/test_task2b_natural_voice_and_reports.py
?? backend/test_task3_conversational_intelligence.py
?? backend/test_transaction_intelligence_phase1.py
?? backend/test_vaani_core_agent_readiness.py
?? backend/test_vaani_critical_defect_remediation.py
?? backend/transaction_intelligence_routes.py
?? conftest.py
?? frontend/browser_test_support.py
?? frontend/components/card_operations.py
?? frontend/components/card_workflows.py
?? frontend/components/financial_views.py
?? frontend/components/loan_advisor.py
?? frontend/components/loan_eligibility.py
?? frontend/components/loan_simulator.py
?? frontend/components/transaction_explorer.py
?? frontend/security_helpers.py
?? frontend/test_account_choice_layout.py
?? frontend/test_account_onboarding_lifecycle.py
?? frontend/test_account_opening_enhancement.py
?? frontend/test_account_provisioning.py
?? frontend/test_account_ux_refinement.py
?? frontend/test_card_operations.py
?? frontend/test_card_replacements.py
?? frontend/test_card_workflow_layout.py
?? frontend/test_demo_processing_readability.py
?? frontend/test_financial_intelligence_remediation_phase1.py
?? frontend/test_interrupted_support_composer.py
?? frontend/test_kyc_pdf_upload.py
?? frontend/test_loan_phase1_ui.py
?? frontend/test_loan_phase2a_ui.py
?? frontend/test_loan_phase2b_ui.py
?? frontend/test_loan_phase3a_ui.py
?? frontend/test_loan_phase3b_ui.py
?? frontend/test_loan_phase3c_ui.py
?? frontend/test_loan_phase3d_ui.py
?? frontend/test_loan_phase3e_ui.py
?? frontend/test_payment_intelligence_phase2.py
?? frontend/test_phase2a_security_ui.py
?? frontend/test_sign_out.py
?? frontend/test_task1b_layout_and_sync.py
?? frontend/test_transaction_intelligence_phase1.py
?? reports/AUTONOMOUS_ENGINEERING_SPRINT_REPORT.md
?? reports/VAANISHIELD_COMPREHENSIVE_TECHNICAL_AUDIT.md
?? reports/account_enhancement_backend_tests.txt
?? reports/account_enhancement_database_verification.json
?? reports/account_enhancement_frontend_tests.txt
?? reports/account_enhancement_git_status.txt
?? reports/account_enhancement_initial_tests.txt
?? reports/account_enhancement_new_backend_tests.txt
?? reports/account_enhancement_new_tests.txt
?? reports/account_enhancement_preservation.json
?? reports/account_enhancement_regression_tests.txt
?? reports/account_enhancement_unified_agent_tests.txt
?? reports/account_enhancement_voice_tests.txt
?? reports/account_management_comprehensive_audit.md
?? reports/account_management_final_validation.md
?? reports/account_management_phase1_implementation.md
?? reports/account_management_phase2_implementation.md
?? reports/account_management_phase3_implementation.md
?? reports/account_opening_enhancement.md
?? reports/account_opening_ux_refinement.md
?? reports/account_ux_additional_tests.txt
?? reports/account_ux_backend_tests.txt
?? reports/account_ux_browser_startup.json
?? reports/account_ux_choice_layout.json
?? reports/account_ux_database_verification.json
?? reports/account_ux_focused_tests.txt
?? reports/account_ux_frontend_tests.txt
?? reports/account_ux_git_status.txt
?? reports/account_ux_incremental_diff.txt
?? reports/account_ux_initial_tests.txt
?? reports/account_ux_layout_tests.txt
?? reports/account_ux_optional_browser_test.txt
?? reports/account_ux_preservation.json
?? reports/account_ux_streamlit_startup.json
?? reports/account_ux_streamlit_startup.txt
?? reports/account_ux_voice_tests.txt
?? reports/agent_enhancement_handoff.md
?? reports/agent_enhancement_master_plan.md
?? reports/agent_task_00_audit_verification.md
?? reports/agent_task_01_baseline.json
?? reports/agent_task_01_baseline_tests.txt
?? reports/agent_task_01_final_focused_tests.txt
?? reports/agent_task_01_final_provider_regression_tests.txt
?? reports/agent_task_01_focused_privacy_tests.txt
?? reports/agent_task_01_focused_tests.txt
?? reports/agent_task_01_independent_security_review.md
?? reports/agent_task_01_initial_boundary_tests.txt
?? reports/agent_task_01_initial_focused_tests.txt
?? reports/agent_task_01_llm_integration_tests.txt
?? reports/agent_task_01_preservation.json
?? reports/agent_task_01_regression_tests.txt
?? reports/agent_task_01_security_privacy.md
?? reports/assistant_latency_after.json
?? reports/assistant_latency_before.json
?? reports/assistant_reliability.md
?? reports/assistant_reliability_test_results.json
?? reports/benchmark_assistant_latency.py
?? reports/card_foundation_additional_tests.txt
?? reports/card_foundation_backend_initial_regression.txt
?? reports/card_foundation_backend_tests.txt
?? reports/card_foundation_contract_tests.txt
?? reports/card_foundation_final_focused_tests.txt
?? reports/card_foundation_focused_tests.txt
?? reports/card_foundation_frontend_tests.txt
?? reports/card_foundation_git_status.txt
?? reports/card_foundation_incremental_diff.txt
?? reports/card_foundation_initial_tests.txt
?? reports/card_foundation_migration_tests.txt
?? reports/card_foundation_preservation.json
?? reports/card_foundation_reference_integration_tests.txt
?? reports/card_foundation_reference_privacy_test.txt
?? reports/card_foundation_regression_fix_tests.txt
?? reports/card_foundation_service_tests.txt
?? reports/card_foundation_voice_tests.txt
?? reports/card_replacement_assistant_tests.txt
?? reports/card_replacement_backend_tests.txt
?? reports/card_replacement_button_contrast.json
?? reports/card_replacement_chat_ui_debug.txt
?? reports/card_replacement_focused_tests.txt
?? reports/card_replacement_frontend_tests.txt
?? reports/card_replacement_git_status.txt
?? reports/card_replacement_incremental_diff.txt
?? reports/card_replacement_initial_tests.txt
?? reports/card_replacement_integration_initial_tests.txt
?? reports/card_replacement_migration_tests.txt
?? reports/card_replacement_preservation.json
?? reports/card_replacement_service_tests.txt
?? reports/card_replacement_streamlit_startup.json
?? reports/card_replacement_streamlit_startup.txt
?? reports/card_replacement_voice_tests.txt
?? reports/demo_backend_results.json
?? reports/demo_frontend_results.json
?? reports/final_demo_reliability.md
?? reports/financial_intelligence_comprehensive_audit.md
?? reports/financial_intelligence_final_integration_validation.md
?? reports/financial_intelligence_remediation_phase1.md
?? reports/financial_intelligence_remediation_phase2.md
?? reports/hands_free_workflow.md
?? reports/isolated_backend_tests.txt
?? reports/isolated_frontend_tests.txt
?? reports/isolated_selected_tests.txt
?? reports/isolated_services_tests.txt
?? reports/isolation_before_fixture_close_backend_tests.txt
?? reports/isolation_preoptimization_backend_tests.txt
?? reports/isolation_preoptimization_frontend_partial.txt
?? reports/kyc_pdf_upload_backend_tests.txt
?? reports/kyc_pdf_upload_fix.md
?? reports/kyc_pdf_upload_fixture_inspection.json
?? reports/kyc_pdf_upload_focused_tests.txt
?? reports/kyc_pdf_upload_frontend_tests.txt
?? reports/kyc_pdf_upload_git_status.txt
?? reports/kyc_pdf_upload_preservation.json
?? reports/loan3c_backend_tests.txt
?? reports/loan3c_existing_account_contract_check.txt
?? reports/loan3c_final_git_status.txt
?? reports/loan3c_final_routing_tests.txt
?? reports/loan3c_focused_tests.txt
?? reports/loan3c_frontend_tests.txt
?? reports/loan3c_incremental_diff.txt
?? reports/loan3c_loan_regressions.txt
?? reports/loan3c_loan_regressions_output.txt
?? reports/loan3c_preservation.json
?? reports/loan3c_voice_tests.txt
?? reports/loan3d_backend_tests.txt
?? reports/loan3d_final_git_status.txt
?? reports/loan3d_focused_tests.txt
?? reports/loan3d_frontend_tests.txt
?? reports/loan3d_incremental_diff.txt
?? reports/loan3d_loan_regressions.txt
?? reports/loan3d_loan_regressions_output.txt
?? reports/loan3d_preservation.json
?? reports/loan3d_voice_tests.txt
?? reports/loan3e_backend_tests.txt
?? reports/loan3e_final_git_status.txt
?? reports/loan3e_focused_tests.txt
?? reports/loan3e_frontend_tests.txt
?? reports/loan3e_incremental_diff.txt
?? reports/loan3e_loan_regressions.txt
?? reports/loan3e_loan_regressions_output.txt
?? reports/loan3e_preservation.json
?? reports/loan3e_voice_tests.txt
?? reports/loan_management_existing_functionality_audit.md
?? reports/loan_management_phase1_implementation.md
?? reports/loan_management_phase2a_implementation.md
?? reports/loan_management_phase2b_implementation.md
?? reports/loan_management_phase2b_security_verification.md
?? reports/loan_management_phase3a_implementation.md
?? reports/loan_management_phase3b_correctness_hardening.md
?? reports/loan_management_phase3b_implementation.md
?? reports/loan_management_phase3b_recovery_audit.md
?? reports/loan_management_phase3b_security_correctness_audit.md
?? reports/loan_management_phase3c_implementation.md
?? reports/loan_management_phase3d_implementation.md
?? reports/loan_management_phase3e_implementation.md
?? reports/logout_backend_auth_tests.txt
?? reports/logout_frontend_tests.txt
?? reports/logout_session_state_fix.md
?? reports/logout_targeted_tests.txt
?? reports/logout_voice_tests.txt
?? reports/lost_stolen_card_replacements.md
?? reports/payments_phase2_verification_demo_readiness.md
?? reports/payments_transaction_intelligence_initial_audit.md
?? reports/payments_transaction_intelligence_phase1_implementation.md
?? reports/payments_transaction_intelligence_phase2_implementation.md
?? reports/phase2b1_account_provisioning.md
?? reports/phase2b1_backend_tests.txt
?? reports/phase2b1_frontend_tests.txt
?? reports/phase2b1_git_status.txt
?? reports/phase2b1_initial_tests.txt
?? reports/phase2b1_migration_verification.json
?? reports/phase2b1_provisioning_tests.txt
?? reports/phase2b1_targeted_tests.txt
?? reports/phase2b1_ui_tests.txt
?? reports/phase2b1_voice_tests.txt
?? reports/secure_card_operations_foundation.md
?? reports/test_database_isolation_hardening.md
?? reports/test_isolation_direct_startup_tests.txt
?? reports/test_isolation_emi_diagnostic_tests.txt
?? reports/test_isolation_final_git_status.txt
?? reports/test_isolation_focused_tests.txt
?? reports/test_isolation_incremental_diff.txt
?? reports/test_isolation_preservation.json
?? reports/test_isolation_test_path_inventory.json
?? reports/transaction1_backend_selected_tests.txt
?? reports/transaction1_backend_tests.txt
?? reports/transaction1_database_incident.json
?? reports/transaction1_final_focused_tests.txt
?? reports/transaction1_final_git_status.txt
?? reports/transaction1_focused_tests.txt
?? reports/transaction1_frontend_tests.txt
?? reports/transaction1_incremental_diff.txt
?? reports/transaction1_preservation.json
?? reports/transaction1_routing_regressions.txt
?? reports/transaction1_selected_tests.txt
?? reports/transaction1_support_regressions.txt
?? reports/transaction1_targeted_regressions.txt
?? reports/transaction1_voice_tests.txt
?? reports/vaani_ai_agent_comprehensive_audit.md
?? reports/vaani_ai_core_agent_readiness.md
?? reports/vaani_ai_critical_defect_remediation.md
?? reports/vaani_critical_defect_remediation_test_log.txt
?? reports/vaani_issue_a_scope_isolation_remediation.md
?? scratch/account_ux_baseline/
?? scratch/card_foundation_baseline/
?? scratch/card_replacement_baseline/
?? scratch/check_card_replacement_startup.py
?? scratch/evaluate_financial_intelligence.py
?? scratch/inspect_loans.py
?? scratch/isolation_baseline/
?? scratch/isolation_initial_status.txt
?? scratch/kyc_pdf_upload_baseline/
?? scratch/loan3c_baseline/
?? scratch/loan3c_initial_status.txt
?? scratch/loan3d_baseline/
?? scratch/loan3d_initial_diff_stat.txt
?? scratch/loan3d_initial_status.txt
?? scratch/loan3e_baseline/
?? scratch/loan3e_initial_diff_stat.txt
?? scratch/loan3e_initial_status.txt
?? scratch/phase2b1_baseline/
?? scratch/phase2b1_enhancement_baseline/
?? scratch/run_account_ux_checks.py
?? scratch/run_card_foundation_checks.py
?? scratch/run_card_replacement_checks.py
?? scratch/run_loan3c_checks.py
?? scratch/run_loan3d_checks.py
?? scratch/run_loan3e_checks.py
?? scratch/run_transaction1_checks.py
?? scratch/test_loan_prompts.py
?? scratch/transaction1_baseline/
?? scratch/transaction1_initial_status.txt
?? scratch/verify_card_replacement_preservation.py
?? scratch/verify_isolation_preservation.py
?? scripts/
?? services/account_management_assistant.py
?? services/account_security_service.py
?? services/account_statement_service.py
?? services/assistant_diagnostics.py
?? services/card_assistant.py
?? services/card_operations.py
?? services/card_privacy.py
?? services/card_workflow_assistant.py
?? services/card_workflows.py
?? services/database_test_isolation.py
?? services/kyc_document_validation.py
?? services/loan_advisor_assistant.py
?? services/loan_advisor_service.py
?? services/loan_eligibility_assistant.py
?? services/loan_eligibility_service.py
?? services/loan_health_service.py
?? services/loan_payment_service.py
?? services/loan_schedule_service.py
?? services/loan_simulation_assistant.py
?? services/loan_simulation_service.py
?? services/onboarding_policy.py
?? services/payment_fraud_engine.py
?? services/payment_fraud_scenarios.py
?? services/payment_intelligence_assistant.py
?? services/payment_investigation_service.py
?? services/profile_service.py
?? services/provider_egress.py
?? services/rate_limiter.py
?? services/repayment_intelligence_service.py
?? services/transaction_intelligence_assistant.py
?? services/transaction_intelligence_parser.py
?? services/transaction_intelligence_service.py
?? sitecustomize.py
```

</details>

## Scope confirmation and limitations

Issues B and C were not started. No session edits were made to loan affordability, PendingAction lifecycle, UI/UX, provider configuration, security architecture, authentication/authorization, database modules/schemas, frontend, provider adapters, or any other production module. In particular, services/loan_advisor_assistant.py, services/loan_eligibility_service.py, services/account_management_assistant.py, services/account_security_service.py, services/provider_egress.py, and services/agent_tools.py retain their exact entry hashes. Existing changes in those files predate this task.

The architecture remains FastAPI + Streamlit + SQLite; Groq openai/gpt-oss-20b remains the primary reasoning configuration, Gnani Prisma V3/Timbre V2.5 remain the STT/TTS configuration, Gemini 2.5 Flash remains dormant, and Gnani Evon remains unused. No configuration was changed.

Limits: exclusion handling is deliberately bounded to common English reporting vocabulary and the requested forms; it is not a general natural-language negation parser. Existing comparison, explicit last-N history, largest-recorded-transaction, and transaction-risk workflow scopes are preserved. Live-provider behavior was not exercised because it was prohibited. No changes outside the authorized production scope were needed. Work stops here pending explicit authorization for any further issue.

## Individual final test results

Every test below was loaded and passed in Command ALL (121 tests, zero failures/errors/skips). Module counts were reconciled to the runner total.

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

### backend.test_financial_data_scope

| Test | Result |
| --- | --- |
| `FinancialDataScopeTests.test_monthly_counts_and_totals_have_explicit_calendar_success_scope` | PASS |
| `FinancialDataScopeTests.test_all_time_summary_and_merchant_totals_use_successful_records` | PASS |

### backend.test_financial_intelligence_boundaries

| Test | Result |
| --- | --- |
| `LargeTransactionBoundaryTests.test_above_threshold_is_strict_at_currency_cent_boundaries` | PASS |

### backend.test_financial_intelligence_audit

| Test | Result |
| --- | --- |
| `FinancialIntelligenceServiceAuditTests.test_spending_summary_calculates_all_time_totals` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_category_breakdown_orders_by_spending_desc` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_top_merchants_respects_limit` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_monthly_spending_filters_by_calendar_month` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_monthly_spending_invalid_month_raises_value_error` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_compare_monthly_spending_trend_and_percentage` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_calculate_savings_rate_uses_monthly_income` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_generate_budget_recommendations_50_30_20_heuristic` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_unusual_spending_detection` | PASS |
| `FinancialIntelligenceServiceAuditTests.test_customer_isolation_between_arjun_and_priya` | PASS |
| `FinancialIntelligenceApiAuditTests.test_authenticated_summary_endpoint` | PASS |
| `FinancialIntelligenceApiAuditTests.test_authenticated_categories_endpoint` | PASS |
| `FinancialIntelligenceApiAuditTests.test_authenticated_merchants_endpoint` | PASS |
| `FinancialIntelligenceApiAuditTests.test_authenticated_monthly_comparison_endpoint` | PASS |
| `FinancialIntelligenceApiAuditTests.test_authenticated_advisory_endpoint` | PASS |
| `FinancialIntelligenceApiAuditTests.test_unauthenticated_request_is_rejected` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_get_spending_summary_tool` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_get_category_breakdown_tool` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_compare_monthly_spending_tool` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_calculate_savings_rate_tool` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_generate_budget_recommendations_tool` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_generate_financial_advisory_report_tool` | PASS |
| `FinancialIntelligenceToolExecutionAuditTests.test_execute_tool_customer_isolation` | PASS |
| `IntentRoutingAuditTests.test_intent_routing_task4_queries` | PASS |
| `IntentRoutingAuditTests.test_multilingual_routing` | PASS |
| `VoiceTextPreparationAuditTests.test_prepare_text_for_tts_formats_currency_and_numbers` | PASS |

### backend.test_financial_intelligence_remediation_phase1

| Test | Result |
| --- | --- |
| `FinancialIntelligenceRemediationPhase1Tests.test_explicit_november_2026_zero_transactions_not_fabricated` | PASS |
| `FinancialIntelligenceRemediationPhase1Tests.test_unspecified_period_defaults_to_latest_customer_period` | PASS |
| `FinancialIntelligenceRemediationPhase1Tests.test_six_financial_intents_en_hi_kn_routing` | PASS |
| `FinancialIntelligenceRemediationPhase1Tests.test_no_hijack_of_scam_loan_card_or_payment_workflows` | PASS |
| `FinancialIntelligenceRemediationPhase1Tests.test_scratch_and_evaluate_scripts_fail_closed_without_isolated_db` | PASS |

### backend.test_financial_intelligence_remediation_phase2

| Test | Result |
| --- | --- |
| `FinancialIntelligenceRemediationPhase2Tests.test_decimal_precision_and_round_half_up` | PASS |
| `FinancialIntelligenceRemediationPhase2Tests.test_refunds_reversals_and_failed_transactions_handling` | PASS |
| `FinancialIntelligenceRemediationPhase2Tests.test_missing_and_uncategorized_categories_and_top_merchants` | PASS |
| `FinancialIntelligenceRemediationPhase2Tests.test_50_30_20_reconciliation_and_single_transaction_query` | PASS |
| `FinancialIntelligenceRemediationPhase2Tests.test_zero_income_zero_transactions_and_customer_isolation` | PASS |

### backend.test_transaction_intelligence_phase1

| Test | Result |
| --- | --- |
| `ParserTests.test_calendar_periods` | PASS |
| `ParserTests.test_amounts_combined_and_comparison` | PASS |
| `ParserTests.test_ambiguous_invalid_and_unavailable` | PASS |
| `IntelligenceTests.test_metrics_statuses_reversals_decimal_and_movement` | PASS |
| `IntelligenceTests.test_timezone_filters_and_inclusive_exclusive_amount` | PASS |
| `IntelligenceTests.test_auth_isolation_references_and_readonly_api` | PASS |
| `IntelligenceTests.test_deterministic_assistant_and_no_payment` | PASS |
| `IntelligenceTests.test_unavailable_method_clarifies_without_query` | PASS |
| `IntelligenceTests.test_comparison_largest_and_unknown_dates` | PASS |
| `IntelligenceTests.test_multilingual_intents_and_orchestrator_boundary` | PASS |

### backend.test_transaction_risk_assistant

| Test | Result |
| --- | --- |
| `TransactionRiskAssistantTests.test_tools_are_registered_allowlisted_and_schema_validated` | PASS |
| `TransactionRiskAssistantTests.test_existing_transaction_tool_returns_only_opaque_references_to_model` | PASS |
| `TransactionRiskAssistantTests.test_assess_invocation_uses_principal_and_preserves_deterministic_fields` | PASS |
| `TransactionRiskAssistantTests.test_unknown_or_other_customer_transaction_reference_is_rejected` | PASS |
| `TransactionRiskAssistantTests.test_missing_reference_and_unapproved_arguments_are_rejected` | PASS |
| `TransactionRiskAssistantTests.test_assessment_history_and_detail_are_owner_scoped` | PASS |
| `TransactionRiskAssistantTests.test_latest_transaction_is_retrieved_then_assessed_and_llm_cannot_rewrite_risk` | PASS |
| `TransactionRiskAssistantTests.test_specific_transaction_ref_must_be_user_provided_or_retrieved` | PASS |
| `TransactionRiskAssistantTests.test_requested_hindi_labels_are_preserved_and_english_engine_text_is_disclosed` | PASS |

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

