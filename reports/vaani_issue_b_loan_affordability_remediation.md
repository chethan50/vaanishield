# VaaniShield - Issue B: Loan Affordability and Advisor Routing Remediation

Date: 15 November 2026 (Asia/Calcutta).

**Issue B implemented within the expanded allowlist.** All 15 focused Issue B tests and all 16 Issue A tests pass. The final broad run is **169 passed, 2 failed, 0 errors, 0 skipped**; both failing assertions were reproduced with the pre-implementation production snapshot. No out-of-scope fixes were made. Work stops after Issue B.

## Authorization, fresh inspection and database stability

The earlier inspection-only stop was resolved by the user explicitly authorizing `services/loan_eligibility_assistant.py`. Its native workflow remains in place; it now retrieves the breakdown through the existing owner-scoped `get_loan_details` tool and reports both tool results.

Before editing or testing, fresh inspection found the VaaniShield backend on port 8000 (launcher/worker PIDs 9388/24756) and Streamlit on port 8501 (PIDs 38352/26868). Read-only process inspection initially required escalation because sandboxed CIM access was denied. The user explicitly answered "Stop both for verification". Process identities were rechecked before those four application processes were stopped. They were not restarted; final checks found no matching app processes or listeners on those ports.

Repeated filesystem size, SHA-256 and last-write checks after shutdown established the fresh implementation baseline below. No SQLite connection to the workspace database was opened by this agent. All tests used the canonical runner and disposable databases only.

| Database snapshot | Size (bytes) | SHA-256 |
| --- | ---: | --- |
| Fresh baseline, after approved app shutdown | 3870720 | `558502f8acbed926ce94ba08e875734926c2d6544bf78747828c440fde3a96e7` |
| Final verification | 3870720 | `558502f8acbed926ce94ba08e875734926c2d6544bf78747828c440fde3a96e7` |

Size, SHA-256 and filesystem modification time are identical. Last-write UTC remained `2026-11-15T11:48:54.4396406Z`. The earlier read-only inspection had observed a change from `24c174bdd50ae4efe4f27f5713241513762e7a66bf654eb43d1516a335e51b06` to the current hash before implementation. Its historical cause remains unproven; no repair, restoration, migration, reseed or reversal was attempted. This report claims preservation against the newly authorized fresh baseline, not against the earlier differing hash.

## Exact modified files and functions

| File | Functions / changes |
| --- | --- |
| `services/loan_advisor_assistant.py` | `advisor_turn`: bounded additional-EMI intent, compound/native-affordability fall-through, existing simulation-route preservation, recorded breakdown and repayment/affordability limits. |
| `services/loan_eligibility_service.py` | `_assessment`: distinguish absent schedules from inconsistent records; retain recorded values; gate schedule-dependent totals separately; derive stated-income arithmetic from available schedule/recorded EMI. |
| `services/loan_eligibility_assistant.py` | New `_format_recorded_loan_breakdown` (including local numeric formatting helper); `eligibility_turn`: append owner-scoped details through normal succeeded/failed tool results, preserve assessment if details fail, identify arithmetic and financial-data limits. |
| `backend/test_loan_phase3d.py` | `EligibilityTests.test_orchestrator_readonly_boundary`: expect assessment plus the newly authorized details read; retain pending-action and financial-state preservation assertions. |
| `backend/test_loan_phase3e.py` | Update/rename the obsolete missing-schedule exclusion assertion to `AdvisorTests.test_missing_schedule_keeps_records_but_inconsistent_schedule_is_excluded`; add `IssueBLoanRemediationTests` with 15 tests and helpers `recorded_loan`, `turn`, `assert_breakdown`. Reuse existing disposable setup/teardown/snapshot fixtures. |
| `reports/vaani_issue_b_loan_affordability_remediation.md` | Replace the prior blocked inspection report with this implementation/verification report, preserving its historical integrity concern above. |

No other production or test file was modified. `services/assistant_service.py` was inspected only. No Issue A file was edited.

## Root causes and exact behavior changes

1. **Advisor routing:** removed `additional.*(?:month|EMI)`. Bare additional-EMI requests now match an adjacent, bounded phrase. Amount-based monthly-contribution intent requires an explicit additional amount and adjacent monthly wording; unrelated later EMI clauses cannot trigger it. Requests for loan details or compound banking reads fall through to the existing coordinator; standalone affordability falls through to the native eligibility handler. Existing `extra monthly ...` what-if requests keep the dedicated simulator route.
2. **Record consistency versus schedule coverage:** missing an active schedule no longer sets an otherwise valid active loan to inconsistent. The absent-schedule path validates the available principal, outstanding, rate and recorded EMI; invalid/missing core terms remain inconsistent. An existing empty or corrupt schedule still fails validation and cannot be rescued by a valid recorded EMI. As a result, the unchanged advisor composition service includes valid unscheduled loan records rather than incorrectly returning `PARTIAL_RECORDS` solely for schedule absence.
3. **Provenance and unavailable metrics:** `total_monthly_emi` retains its schedule-verified contract and stays null when any active loan lacks a schedule. Full-portfolio overdue/history metrics likewise remain unavailable rather than reporting zero from partial coverage. Recorded EMI and outstanding remain available. A missing per-loan recorded EMI is null, not zero; the renderer will not label the loan-details tool's independently computed EMI fallback as a recorded value.
4. **Affordability arithmetic:** with explicit positive stated income and consistent records, the EMI ratio/residual arithmetic uses schedule EMI where available and recorded loan EMI otherwise, including mixed portfolios. For INR 13,080 EMI and INR 50,000 stated monthly income, the independently derived ratio is 26.16% and income less existing EMI is INR 36,920. This is not an affordability verdict or disposable income; missing schedules/history retain `INSUFFICIENT_DATA`, and missing verified income, living expenses, external debts and lender rules are disclosed. Missing/nonpositive income does not produce a ratio or residual.
5. **Complete responses:** native eligibility adds principal, outstanding, recorded monthly EMI, interest rate and next due date using the existing authenticated details tool. The advisor renders existing per-loan health-source records and labels its due dates as active-schedule dates when available, otherwise loan-record dates. Both retain repayment limitations and supported next steps. If corrupt records prevent an advisor overview, the response says an overview is unavailable rather than falsely saying no loans exist. No schedule or payment history is generated.

Tool payload structures, existing owner/session checks and action boundaries are preserved. The native eligibility response now has a normal additional `get_loan_details` ToolExecutionResult, as expressly authorized. The existing assessment result remains first. No provider-output schema, database schema or financial/simulation engine was changed.

## Focused Issue B coverage

All 15 new tests pass. Fixtures use disposable seeded SQLite databases and explicit recorded values: principal INR 500,000, outstanding INR 320,000, recorded EMI INR 13,080, rate 11.5%, next due 2026-12-05. Schedule fixtures are generated only inside disposable databases. Native/orchestrated tests use offline providers or deterministic handlers.

| New test (`IssueBLoanRemediationTests`) | Final result |
| --- | --- |
| `test_valid_record_without_schedule_retains_advisor_coverage_and_emi` | PASS |
| `test_valid_schedule_preserves_schedule_indicators_and_recorded_breakdown` | PASS |
| `test_present_but_empty_schedule_is_inconsistent_not_merely_missing` | PASS |
| `test_corrupt_schedule_cannot_fall_back_to_valid_recorded_emi` | PASS |
| `test_advisor_without_schedule_renders_breakdown_without_invented_history` | PASS |
| `test_native_affordability_has_owned_breakdown_and_missing_income_limits` | PASS |
| `test_recorded_emi_ratio_is_arithmetic_not_an_affordability_verdict` | PASS |
| `test_missing_recorded_emi_does_not_display_tool_estimate_as_recorded` | PASS |
| `test_compound_details_and_additional_emi_falls_through_to_coordinator` | PASS |
| `test_standalone_additional_emi_and_monthly_contribution_remain_advisory` | PASS |
| `test_standalone_affordability_keeps_native_eligibility_workflow` | PASS |
| `test_normal_loan_details_do_not_activate_advisor` | PASS |
| `test_breakdown_tool_failure_retains_assessment_and_reports_failure` | PASS |
| `test_foreign_loan_and_revoked_session_cannot_retrieve_breakdown` | PASS |
| `test_mixed_schedules_include_recorded_obligations_without_partial_schedule_totals` | PASS |

The tests cover valid scheduled/unscheduled records, empty/corrupt schedules, retained recorded EMI, missing income/expenses, independently labeled ratios, mixed portfolios, compound versus standalone routing, normal details routing, tool failure, foreign-loan rejection and revoked-session rejection. Existing simulation calculations, action-confirmation boundaries and provider-privacy tests were also executed without changing those implementations.

## Test commands actually executed

The runner source was inspected before use. Supported positional suite/module/test names were used; no flags were invented. Every test invocation used the canonical isolated runner. Command aliases below name the exact executed commands:

**F**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase3e.IssueBLoanRemediationTests
```

**R**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase3d backend.test_loan_phase3e backend.test_vaani_critical_defect_remediation backend.test_vaani_core_agent_readiness backend.test_assistant_service
```

**B**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase1 backend.test_loan_phase2a backend.test_loan_phase2b backend.test_loan_phase2b_security_verification backend.test_loan_phase3a backend.test_loan_phase3b backend.test_loan_phase3c backend.test_loan_phase3d backend.test_loan_phase3e backend.test_vaani_critical_defect_remediation backend.test_vaani_core_agent_readiness backend.test_assistant_service backend.test_provider_egress
```

**S**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase3e.IssueBLoanRemediationTests backend.test_loan_phase3c.SimulationTests.test_orchestrator_intercepts_before_payment_or_model
```

**P2**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase2a.TestLoanPhase2APersistenceAPIAndAssistant.test_vaani_ai_multilingual_schedule_queries_and_tool_isolation backend.test_loan_phase2b.TestLoanPhase2B.test_vaani_ai_controlled_emi_payment_and_history
```

**P19**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase1 backend.test_loan_phase2a backend.test_loan_phase2b
```

**A**

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_loan_phase3e.IssueBLoanRemediationTests backend.test_vaani_critical_defect_remediation.ResponseScopeIsolationTests
```

| Order | Command / code snapshot | Tests | Passed | Failed | Errors | Skipped |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | F, initial focused class | 14 | 14 | 0 | 0 | 0 |
| 2 | R, first existing regression group | 102 | 102 | 0 | 0 | 0 |
| 3 | F, final focused class including mixed coverage | 15 | 15 | 0 | 0 | 0 |
| 4 | B, initial broad run | 171 | 168 | 3 | 0 | 0 |
| 5 | S, after narrowing simulator intent | 16 | 16 | 0 | 0 | 0 |
| 6 | P2, pre-implementation production snapshot | 2 | 0 | 2 | 0 | 0 |
| 7 | B, final implementation | 171 | 169 | 2 | 0 | 0 |
| 8 | P19, pre-implementation production snapshot and original module order | 19 | 17 | 2 | 0 | 0 |
| 9 | A, final explicit Issue B + Issue A run | 31 | 31 | 0 | 0 | 0 |

The final broad run took 87.285 seconds; the final explicit 31-test run took 17.141 seconds. Repeated runs are not counted as additional unique tests: the broad suite contains 171 unique tests, including the 15 Issue B and 16 Issue A tests.

**Resolved development regression:** `backend.test_loan_phase3c.SimulationTests.test_orchestrator_intercepts_before_payment_or_model` initially received `get_loan_advice` instead of `simulate_loan` because the first new monthly-contribution condition also accepted `extra`. Narrowing bare additional-contribution intent to `additional` preserved the existing extra-monthly simulator route. This test passes in both the 16-test corrective run and the final broad run.

**Two remaining failures, confirmed against the entry production snapshot:**

- `backend.test_loan_phase2a.TestLoanPhase2APersistenceAPIAndAssistant.test_vaani_ai_multilingual_schedule_queries_and_tool_isolation`: line 399 expects the schedule reply to contain `48`; the unchanged fallback formatter returns generic banking help.
- `backend.test_loan_phase2b.TestLoanPhase2B.test_vaani_ai_controlled_emi_payment_and_history`: line 423 expects the recorded payment transaction reference in the history reply; the unchanged fallback formatter returns generic banking help.

For baseline comparison only, the three authorized production modules were temporarily replaced with their exact fresh pre-edit bytes, the canonical runner was invoked, and the Issue B implementation bytes were restored in a guarded finally block. No Git checkout/reset was used, and no Issue A file was changed. The initial two-test subset also failed, with Phase 2B stopping earlier at its pending-action assertion. Repeating the pre-implementation Phase 1/2A/2B module sequence (19 tests) reproduced both final failures at exactly lines 399 and 423, confirming they predate Issue B. No PendingAction diagnosis/fix or assistant fallback change was made; those are outside this task.

Final broad-suite module results:

| Module | Passed | Failed | Errors/skips |
| --- | ---: | ---: | --- |
| `backend.test_loan_phase1` | 4 | 0 | 0 / 0 |
| `backend.test_loan_phase2a` | 8 | 1 | 0 / 0 |
| `backend.test_loan_phase2b` | 5 | 1 | 0 / 0 |
| `backend.test_loan_phase2b_security_verification` | 6 | 0 | 0 / 0 |
| `backend.test_loan_phase3a` | 4 | 0 | 0 / 0 |
| `backend.test_loan_phase3b` | 11 | 0 | 0 / 0 |
| `backend.test_loan_phase3c` | 13 | 0 | 0 / 0 |
| `backend.test_loan_phase3d` | 14 | 0 | 0 / 0 |
| `backend.test_loan_phase3e` | 26 | 0 | 0 / 0 |
| `backend.test_vaani_critical_defect_remediation` | 24 | 0 | 0 / 0 |
| `backend.test_vaani_core_agent_readiness` | 16 | 0 | 0 / 0 |
| `backend.test_assistant_service` | 23 | 0 | 0 / 0 |
| `backend.test_provider_egress` | 15 | 0 | 0 / 0 |

## Preservation and Git comparison

`git diff --check` returned exit code 0 with no whitespace errors. Git emitted 34 existing LF-to-CRLF working-copy warnings. Added lines in each modified production/test file were also checked directly against the fresh snapshot; no added trailing whitespace was found. A read-only attempt to print a Unicode diff initially hit the host console encoding limit; displaying the diff with ASCII escapes succeeded. This was not a test failure or source change.

Git status before implementation and after verification is byte-for-byte identical (424 entries). All six modified files already had status entries at entry, so there are no new status paths or status-code changes. Content hashes identify the actual session changes. The three production modules, the two loan test files and this report are the only final changed files in the 521-file preservation inventory.

The canonical runner temporarily overwrote its normal `reports/isolated_selected_tests.txt`; that pre-existing file was restored byte-for-byte. Verification logs and the fresh baseline were preserved in the system temporary directory, including `vaani_issue_b_final_broad_171.txt`, `vaani_issue_b_preimplementation_baseline_19.txt`, and `vaani_issue_b_final_focused_and_issue_a_31.txt`. The outcomes are recorded here so these temporary artifacts are not needed to interpret the result.

Issue A files remain byte-for-byte unchanged:

| File | Preserved SHA-256 |
| --- | --- |
| `services/assistant_service.py` | `c2999bdb137e2acca4aeb333eb251fd305b20c9ccfdcd2df72c681a71dd417c2` |
| `backend/test_vaani_critical_defect_remediation.py` | `4580ffa34474b072fa2d2c8401ab035ffde43aa01dc85ada5cb88560a295d979` |
| `reports/vaani_issue_a_scope_isolation_remediation.md` | `33fd444f64b1d786be64af6ef257079bb753926eaf22bf3054bf02277634e5d3` |

The unchanged critical-remediation module passes all 24 tests, including all 16 Issue A tests. No handoff update was necessary. No Git staging, commit, push, reset, checkout, clean, revert or rebase was performed. No packages were installed or upgraded.

<details><summary>Exact Git status snapshot, identical before and after Issue B implementation</summary>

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
?? reports/vaani_issue_b_loan_affordability_remediation.md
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

## Remaining limitations and stop boundary

- The two baseline-confirmed fallback-response failures above remain; the broad suite is not fully green. Their correction would require separately authorized work in the unchanged assistant response path. No such scope expansion was attempted.
- Absent schedules still limit future-interest projections, schedule-verified overdue metrics and repayment-history conclusions. Present corrupt schedules remain excluded rather than silently repaired.
- Explicit stated income permits arithmetic indicators only. Verified income, living expenses, external liabilities, lender rules and credit-bureau facts remain unavailable; no approval, maximum eligible amount, new EMI recommendation or affordability guarantee is invented.
- New breakdown labels are English within the existing native multilingual introductions; multilingual routing/regressions remain passing, but full translation of the appended breakdown is not introduced in this scoped change.
- No live Groq, OpenAI, Gemini, Prisma or Timbre calls were made. Provider/privacy checks used mocks; no live voice, provider, microphone or speaker behavior has been verified. Architecture, provider configuration, keys, schemas and frontend remain unchanged.
- The user-approved backend and Streamlit processes remain stopped to preserve the workspace database. They have not been restarted.

Issue B work stops here. Issue C was not started. PendingAction and account-security implementations were not changed. No workspace database writes, repairs, reseeds, migrations, restorations or cleanup were performed.

## Individual final broad-test results

These names reconcile to the final runner total of 171. PASS means the test passed in the final broad run; the two failures are explicitly marked as baseline-confirmed. The final explicit Issue B/Issue A run separately passed all 31 selected tests.

### backend.test_loan_phase1

| Test | Final result |
| --- | --- |
| `TestLoanPhase1.test_seed_data_consistency_and_idempotency` | PASS |
| `TestLoanPhase1.test_backward_compatible_migration_on_legacy_database` | PASS |
| `TestLoanPhase1.test_api_customer_isolation_opaque_refs_and_404_indistinguishability` | PASS |
| `TestLoanPhase1.test_agent_tool_strips_numeric_ids_and_preserves_opaque_ref` | PASS |

### backend.test_loan_phase2a

| Test | Final result |
| --- | --- |
| `TestLoanScheduleCalculations.test_standard_reducing_balance_reconciles_to_exact_zero` | PASS |
| `TestLoanScheduleCalculations.test_zero_interest_loan` | PASS |
| `TestLoanScheduleCalculations.test_small_large_and_single_month_tenure` | PASS |
| `TestLoanScheduleCalculations.test_month_end_and_leap_year_dates` | PASS |
| `TestLoanScheduleCalculations.test_invalid_inputs_rejected` | PASS |
| `TestLoanPhase2APersistenceAPIAndAssistant.test_schedule_lifecycle_idempotency_concurrency_and_regeneration` | PASS |
| `TestLoanPhase2APersistenceAPIAndAssistant.test_overdue_classification_and_paid_regeneration_conflict` | PASS |
| `TestLoanPhase2APersistenceAPIAndAssistant.test_api_security_pagination_and_no_internal_ids` | PASS |
| `TestLoanPhase2APersistenceAPIAndAssistant.test_vaani_ai_multilingual_schedule_queries_and_tool_isolation` | FAIL - also fails at the same assertion before Issue B |

### backend.test_loan_phase2b

| Test | Final result |
| --- | --- |
| `TestLoanPhase2B.test_financial_correctness_and_reconciliation` | PASS |
| `TestLoanPhase2B.test_authorization_foreign_refs_partial_amount_and_unauthenticated` | PASS |
| `TestLoanPhase2B.test_confirmation_security_expiry_replay_session_and_balance_change` | PASS |
| `TestLoanPhase2B.test_idempotency_and_concurrent_double_pay_protection` | PASS |
| `TestLoanPhase2B.test_failure_injection_atomicity_and_ineligible_accounts` | PASS |
| `TestLoanPhase2B.test_vaani_ai_controlled_emi_payment_and_history` | FAIL - also fails at the same assertion before Issue B |

### backend.test_loan_phase2b_security_verification

| Test | Final result |
| --- | --- |
| `TestLoanPhase2BSecurityVerification.test_audit_a_seven_stage_failure_atomicity_and_preserved_failure_audit` | PASS |
| `TestLoanPhase2BSecurityVerification.test_audit_b_idempotency_matrix_and_isolation` | PASS |
| `TestLoanPhase2BSecurityVerification.test_audit_c_confirmation_replay_and_binding` | PASS |
| `TestLoanPhase2BSecurityVerification.test_audit_d_full_reconciliation_including_loan_principal_and_next_due_date` | PASS |
| `TestLoanPhase2BSecurityVerification.test_audit_e_barrier_concurrency_same_key_and_contended_balance` | PASS |
| `TestLoanPhase2BSecurityVerification.test_llm_boundaries_and_multilingual_confirmation_safety` | PASS |

### backend.test_loan_phase3a

| Test | Final result |
| --- | --- |
| `TestLoanPhase3A.test_financial_calculations_actual_vs_projected_and_zero_interest` | PASS |
| `TestLoanPhase3A.test_classification_rules_precedence_and_data_quality_warnings` | PASS |
| `TestLoanPhase3A.test_multi_loan_aggregation_and_affordability_income_safety` | PASS |
| `TestLoanPhase3A.test_api_isolation_no_internal_ids_and_vaani_ai_multilingual` | PASS |

### backend.test_loan_phase3b

| Test | Final result |
| --- | --- |
| `TestLoanPhase3B.test_missing_history_empty_portfolio_and_income_safety` | PASS |
| `TestLoanPhase3B.test_multi_loan_clusters_30_60_90_overdue_and_inconsistent_records` | PASS |
| `TestLoanPhase3B.test_api_authentication_customer_isolation_and_no_internal_ids` | PASS |
| `TestLoanPhase3B.test_assistant_read_only_boundaries_and_multilingual_routing` | PASS |
| `TestLoanPhase3B.test_emi_cluster_suppression_retains_distinct_clusters` | PASS |
| `TestLoanPhase3B.test_unknown_customer_raises_not_found_and_api_returns_404` | PASS |
| `TestLoanPhase3B.test_multi_loan_chronological_streak_ordering` | PASS |
| `TestLoanPhase3B.test_late_paid_irregular_missing_metadata_and_amount_mismatch` | PASS |
| `TestLoanPhase3B.test_closed_loan_excluded_from_monthly_emi_burden` | PASS |
| `TestLoanPhase3B.test_http_api_non_positive_monthly_income_returns_insufficient_data` | PASS |
| `TestLoanPhase3B.test_end_to_end_hindi_and_kannada_process_turn_localized` | PASS |

### backend.test_loan_phase3c

| Test | Final result |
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

| Test | Final result |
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

| Test | Final result |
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

### backend.test_vaani_critical_defect_remediation

| Test | Final result |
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

| Test | Final result |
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

| Test | Final result |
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

| Test | Final result |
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
