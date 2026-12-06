# VaaniShield - Issue C: PendingAction Cancellation Lifecycle Remediation

Date: 15 November 2026 (Asia/Calcutta). Status: IMPLEMENTED AND VERIFIED within the Issue C production allowlist. Work stops after Issue C.

Final offline verification: **221 tests passed, 0 failures, 0 errors, 0 skipped**, including 24 focused Issue C tests, all 16 Issue A tests, all 15 Issue B tests and all 12 B3 tests. Workspace database size, SHA-256 and modification time match the fresh baseline.

**Provider restriction exception:** an older regression fixture unexpectedly selected the configured Groq provider when constructed with `llm_provider=None`. One test triggered SDK connection activity and failed with `APIConnectionError`; no provider response or HTTP success was observed. An unconditional claim that no outbound provider connection was attempted would be false. Remaining verification used a test-process-only offline override, restored afterward. Production configuration/model/key files were not changed. Transport retries and billing were not independently verified.

## Confirmed root causes

1. `account_management_turn` only cancelled an `account_clarifications` selection. It did not consume an actual outstanding account-security PendingAction. Negative phrases containing `freeze` could reach the mutation-keyword extractor and prepare another action.
2. Account proposal supersession searched an `action_context` containing both conversation and originating turn. A later turn in the same conversation used a different context, so older proposals for the same account could remain pending. The existing decline consumer correctly terminated its selected token, but did not repair this proposal-supersession gap.
3. Account/card status questions could reach keyword-based mutation handlers. The account handler did not distinguish completion/status questions containing `freeze`; card workflow handling ran before account-management controls.
4. The account confirmation consumer ran global expired-payload cleanup before resolving its selected row. Even a precise decline could therefore expire unrelated actions. The selected-row expiry validation already present in that consumer is sufficient.

These findings were verified against the current account/security services, PendingAction model/schema, generic confirmation dispatcher, card workflow, assistant routing and existing tests before editing. The existing terminal state `declined` represents user cancellation; no new state or schema was introduced.

## Exact modified files and functions

| File | Exact functions / changes |
| --- | --- |
| `services/account_security_service.py` | Modify `request_account_status_change` and `confirm_account_status_change`; add `cancel_account_status_change` and `read_security_status`. |
| `services/account_management_assistant.py` | Modify `_extract_account_security_op` and `account_management_turn`; add `_is_security_status_request` and `account_security_control_turn`. |
| `services/assistant_service.py` | Modify only `AssistantOrchestrator._process_turn`: early security-control dispatch and short-circuit guards before other native handlers. |
| `backend/test_account_security_cancellation.py` | New focused disposable-database test file containing 24 tests. No existing test file was modified. |
| `reports/vaani_issue_c_pending_action_remediation.md` | This report. |

No other production, test or existing report file changed. `services/pending_action_service.py`, API models, schemas, seed data, authentication modules, frontend, provider configuration and unrelated banking implementations were not modified.

## Cancellation lifecycle before and after

| Area | Before | After |
| --- | --- | --- |
| Explicit cancellation | Account-selection clarification could be cancelled; an actual token remained pending. Negative freeze wording could prepare another proposal. | Cancellation/decline is recognized before mutation keywords. One authenticated, session/conversation-bound account action is resolved and passed to the existing atomic confirmation consumer with `confirmed=False`. |
| Target selection | No native conversational cancellation of the actual token. | Exact confirmation ID/account reference is respected when supplied. Generic “Cancel that” resolves the latest proposal in that exact customer/session/conversation and does not reach behind an unrelated latest card/support proposal. |
| Terminal state | Selected explicit button-decline already used `declined`, but conversational cancellation did not reach it. | The intended token becomes `declined`, its payload becomes `{}`, `consumed_at` is set and the existing decline audit is recorded. Account status/version, cards, balances and transactions are not changed by cancellation. |
| Supersession | Same-account proposals from different turns were not found by the per-turn context query. | New same-account proposals supersede older pending account-security proposals within the same customer/session/conversation. Same-turn/same-payload replay still reuses its token. Other accounts, sessions, conversations and action families are preserved. |
| Replay/stale token | Older unsuperseded proposals could remain executable after the latest proposal was declined. | Superseded/cancelled tokens are terminal; confirmation or decline replay cannot execute or revive them. Fresh genuine requests still need their own explicit confirmation. |
| Repeated cancellation | Could create another proposal or leave the actual token outstanding. | Repeating cancellation of the latest declined action is safe and does not create another decline audit or mutate account state. |
| Current account selection | Only the old basic cancel words were recognized. | A current security account-selection request can be cancelled before an older declined token is reused. Actor/session validation runs before that clarification write. Explicit token/reference cancellation does not instead cancel an unrelated selection. |
| Expiry during decline | Global cleanup could touch unrelated pending rows. | The existing exact-token expiry path is retained; account confirmation/decline no longer runs global cleanup. |

Cancellation resolves a precise target in a read-only lookup, then delegates to `confirm_account_status_change`, whose `BEGIN IMMEDIATE` transaction serializes token consumption with confirmation. If confirmation wins the race, cancellation does not claim to have cancelled an executed operation. If cancellation wins, the confirmation fails. No separate cancellation path can execute the account operation.

Chat cancellation does not reach dashboard-only proposals or another conversation/session. Those contexts retain their corresponding existing confirmation controls. No workspace pending rows were rewritten, migrated or repaired as part of verification.

## Status-query behavior

The following are handled as read-only status requests before keyword-based action routing:

- `Is my account frozen?`
- `What is my account's current status?`
- `Is my card blocked?`
- `Has my account freeze request been completed?`

The status reader reuses the existing principal/session checks and executes owner-filtered SELECTs under `PRAGMA query_only=ON`. It does not create public references, clean up expired proposals, create a PendingAction or update account/card state. It reports persisted current status and, where applicable, the latest account-security request state in the same session/conversation. Expired request status can be rendered without writing an expiry transition during the read.

Tests confirm that cancellation followed by these inquiries returns actual ACTIVE account status, preserves the declined token and creates no new proposal. Card status before and after a genuine confirmed block is also correct and read-only. The existing card `get_card_details` tool-result name/shape and credential/full-card-number guard are preserved.

Status routing is bounded so compound banking reads and card-security guidance retain their existing routes. Read-only questions cannot fall back to account mutation keyword extraction merely because a status word is present. Genuine `Freeze my account` and `Block my card` still produce protected proposals. `Lock`/`unlock` wording uses the existing synthetic freeze/unfreeze operations and FROZEN/ACTIVE states, with the same confirmation boundary; no new state or real-bank integration was introduced.

Read-only service calls were checked against full disposable-database dumps. Orchestrated status turns were checked against account/card/transaction/PendingAction/security-audit snapshots. Normal conversation-turn persistence remains part of the existing chat architecture.

## Security and ownership safeguards

- Existing `_assert_actor`, owned-account resolution, revoked-session checks, expiry checks, original user-turn checks, operation/reference validation and optimistic account state/version checks remain in use.
- Cancellation lookup is bound to customer key, originating session and owned conversation. A foreign/unknown token or a token from another context is not cancelled or disclosed.
- Only the selected account-security token is declined. Unrelated card actions, another account in the same conversation and another conversation's actions remain unchanged and usable through their own confirmation controls.
- Cancelled/superseded payloads are purged using existing conventions. No generic customer-wide cancellation was added.
- Card status returns only owner-scoped reference/type/last-four/status data. No full card number, balance, credential or unrelated customer's data is returned.
- Attachments and explicit scam assessments retain their existing routing guards. No model decides which token to cancel or performs the account mutation.
- Existing card-block, synthetic account-lock, freeze/unfreeze, decline, stale-token and concurrent-confirmation workflows pass their regressions.

## Test execution and results

The runner was inspected before use. Supported positional suite/module/test names were used; no flags were invented. Every test invocation used `.venv\Scripts\python.exe -m scripts.run_isolated_tests` and disposable databases.

Focused command F:

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_account_security_cancellation
```

Security regression command S:

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_account_security_cancellation backend.test_account_management_phase3 backend.test_pending_action_confirmation backend.test_card_assistant
```

Full regression command R:

```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_account_security_cancellation backend.test_account_management_phase1 backend.test_account_management_phase2 backend.test_account_management_phase3 backend.test_pending_action_confirmation backend.test_card_assistant backend.test_card_operations backend.test_card_workflow_assistant backend.test_vaani_critical_defect_remediation backend.test_vaani_core_agent_readiness backend.test_loan_phase3c backend.test_loan_phase3d backend.test_loan_phase3e backend.test_assistant_service backend.test_provider_egress
```

For the offline R runs and the final focused F run, the command ran inside this test-process-only override, with the previous process value restored in `finally`. No application configuration file, API key or model selection was edited:

```powershell
$vaaniPreviousTestProvider = [Environment]::GetEnvironmentVariable('VAANISHIELD_LLM_PROVIDER','Process')
try {
    $env:VAANISHIELD_LLM_PROVIDER = 'rule_based'
    # Execute command R or F above, using its exact positional module list.
    $vaaniTestExit = $LASTEXITCODE
} finally {
    if ($null -eq $vaaniPreviousTestProvider) {
        Remove-Item Env:VAANISHIELD_LLM_PROVIDER -ErrorAction SilentlyContinue
    } else {
        $env:VAANISHIELD_LLM_PROVIDER = $vaaniPreviousTestProvider
    }
}
exit $vaaniTestExit
```

| Run | Command | Tests | Passed | Failures | Errors | Skips |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | F, initial | 19 | 18 | 0 | 1 | 0 |
| 2 | S, initial | 45 | 44 | 1 | 0 | 0 |
| 3 | S, corrected | 47 | 47 | 0 | 0 | 0 |
| 4 | R, initial full run | 220 | 218 | 1 | 1 | 0 |
| 5 | R, offline | 220 | 220 | 0 | 0 | 0 |
| 6 | F, offline with selection regression | 24 | 24 | 0 | 0 | 0 |
| 7 | R, final offline implementation | 221 | 221 | 0 | 0 | 0 |

The final run completed in 113.805 seconds. Repeated runs are not additional unique tests; the final suite contains 221 unique tests. Individual final results and module counts are included in the verification appendix.

Resolved development findings:

1. `test_card_block_status_is_read_only_before_and_after_confirm`: the initial new SQL query referenced a nonexistent full-number column. It was corrected to the actual `cards.last_four` schema field. No schema was changed.
2. `CardAssistantTests.test_card_status_preserves_the_existing_owner_scoped_read_pipeline`: the initial native card-status response used a new internal tool label. The existing `get_card_details` name and result shape were restored.
3. `VaaniCoreAgentReadinessTests.test_scenario_e_card_security_inspection_and_confirmation_boundary`: the first status matcher captured card status plus security guidance. The matcher was narrowed so the existing guided workflow retains that request.
4. `AccountManagementPhase2Tests.test_multiple_account_disambiguation_en_hi_kn_and_isolation`: an older fixture constructed `AssistantOrchestrator(llm_provider=None)`, which selects the configured provider. Its bare “2” fallback attempted a Groq connection and raised `APIConnectionError`. It passed under the explicit offline test-process override. This was not fixed by altering production provider selection or the unrelated existing test file.

The final suite also covers cancellation of an unfreeze, no pending freeze after negative wording, cross-customer/conversation/session rejection, revoked/expired actors, stale confirms/declines, repeated cancellation, unrelated account/card actions, read-only status without reference generation, privacy guards, current account-selection cancellation, and cancellation/confirmation races.

## Provider-call exception and limits of verification

The earlier unmocked test's failed SDK connection is recorded in `vaani_issue_c_initial_full_220.txt` in the system temporary directory. It must not be described as an offline mock call. No provider response or HTTP success was observed, but transport retries and billing were not independently established, so zero attempted outbound calls or zero billing cannot be certified.

Subsequent complete verification ran with the process-local offline override and mocks. The final log contains no `APIConnectionError`. Its Groq `RuntimeError`/HTTP-400 diagnostic is from the existing captured-wire mock test in `backend.test_provider_egress`, not a successful network request. No live OpenAI, Gemini, Prisma or Timbre activity was invoked. No live voice, provider quality, microphone or speaker behavior was verified.

## Database integrity and application processes

The backend/frontend had been restarted for manual use. Under the user's existing explicit approval to stop both for verification, backend launcher/worker PIDs 40676/30792 and frontend PIDs 40776/36744 were checked by command line/executable/ancestry and stopped before implementation/testing. Repeated filesystem readings established the fresh baseline. Final process/port checks found no matching app processes or listeners on ports 8000/8501. The apps remain stopped.

| Snapshot | Size (bytes) | SHA-256 |
| --- | ---: | --- |
| Fresh Issue C baseline after approved process shutdown | 3899392 | `a74a1b1c647d62bd147a503639c01be34c785289c03d6ea76efde7450f6b693a` |
| After implementation and final tests | 3899392 | `a74a1b1c647d62bd147a503639c01be34c785289c03d6ea76efde7450f6b693a` |

Size, hash and modification time are identical. Last-write UTC remained `2026-11-15T13:30:12.4995460Z`. No workspace SQLite connection, record update, reset, reseed, migration, restoration or cleanup was performed by this agent. The canonical runner copied the workspace file as a filesystem source and used disposable destinations; all test mutations were confined to those disposable databases.

## Git and Issue A/B/B3 preservation

No staging, commit, push, reset, checkout, clean, revert, rebase or other Git mutation occurred. `git diff --check` returned exit code 0; its 34 LF-to-CRLF warnings concern existing working-copy files. Added-line whitespace checks also passed for all modified source and the new test file. No packages were installed or upgraded.

The shared `services/assistant_service.py` necessarily has a different whole-file hash because Issue C explicitly permits minimal account-security routing changes there. AST comparison proves that **only `AssistantOrchestrator._process_turn` changed**. Every other existing function/method is unchanged, including the Issue A intent/scope functions and the spoken-number helper used by B3. The existing month-scoped transaction parser call arguments also remain unchanged; only the early security-control short-circuit guard was added.

Issue A tests/report and every Issue B/B3 implementation/test/report file retain their entry hashes. All 16 Issue A, 15 Issue B and 12 B3 focused tests pass in the final run. The same comparison protects all unrelated account/card/loan/auth/provider implementations.

The pre-existing canonical runner log was restored byte-for-byte after final test evidence was copied to the system temporary directory. Git-status comparison, protected-file hashes and individual test results follow in the appendix.

## Remaining limitations and stop boundary

- No failures/errors/skips remain in the final 221-test offline suite. The failed provider connection attempt in the earlier run is an explicit exception to the requested no-live-provider-call assurance, as documented above.
- Conversational cancellation here targets account freeze/unfreeze PendingActions and existing account-security account-selection requests. Unrelated card/loan/support confirmation workflows retain their existing controls and lifecycle consumers.
- Chat cancellation is restricted to the same customer, session and conversation. It does not cancel dashboard-only tokens or another context's action.
- Existing lifecycle states are retained. No pre-existing workspace pending rows were migrated or rewritten; supersession is enforced when preparing new proposals.
- New deterministic cancellation/status wording is English. Existing multilingual mutation/history/card workflows remain passing; full translation of the new messages was not added.
- The previously documented unrelated older loan fallback-response failures were not rerun or remediated. No claim is made that those separate issues are fixed.
- Live provider/voice/device behavior remains unverified. Frontend, production provider configuration, keys, schemas, authentication architecture and loan implementations remain unchanged.

Work stops after Issue C. No further remediation was started. Backend/frontend remain stopped; no restart or deployment was attempted.

## Verification appendix

Git status comparison: **425 entries before, 427 after**. Every initial entry/status code is preserved. The only added entries are:

```text
?? backend/test_account_security_cancellation.py
?? reports/vaani_issue_c_pending_action_remediation.md
```

All 522 pre-existing files in the non-data/non-scratch inventory were hashed. Only the three authorized production files differ; the focused test and this report are new. The prior runner log is restored exactly.

### Shared assistant file and protected files

| File | Entry SHA-256 | Final SHA-256 |
| --- | --- | --- |
| `services/assistant_service.py` | `c2999bdb137e2acca4aeb333eb251fd305b20c9ccfdcd2df72c681a71dd417c2` | `1075b7e88b59fb004b5462334ed6abf5b5eb37a795734bbd5fd74d19551da7a2` |
| `backend/test_vaani_critical_defect_remediation.py` | `4580ffa34474b072fa2d2c8401ab035ffde43aa01dc85ada5cb88560a295d979` | `4580ffa34474b072fa2d2c8401ab035ffde43aa01dc85ada5cb88560a295d979` |
| `reports/vaani_issue_a_scope_isolation_remediation.md` | `33fd444f64b1d786be64af6ef257079bb753926eaf22bf3054bf02277634e5d3` | `33fd444f64b1d786be64af6ef257079bb753926eaf22bf3054bf02277634e5d3` |
| `services/loan_advisor_assistant.py` | `cab83a2cfbd9131ce105ae52e7d73f3b044ef5f2104a9d790968f083ccdab15f` | `cab83a2cfbd9131ce105ae52e7d73f3b044ef5f2104a9d790968f083ccdab15f` |
| `services/loan_eligibility_service.py` | `9c84f3ff62dfc0c7147cdaed9e9d2ce01074f3383eddd52eba594ac93f33574f` | `9c84f3ff62dfc0c7147cdaed9e9d2ce01074f3383eddd52eba594ac93f33574f` |
| `services/loan_eligibility_assistant.py` | `e94bf95d8febcfda3a53064a9719159683ff7fbcdf790e4e85a1c2ef74fcc8ab` | `e94bf95d8febcfda3a53064a9719159683ff7fbcdf790e4e85a1c2ef74fcc8ab` |
| `backend/test_loan_phase3d.py` | `0c934eb9338d006b23f5f484fb674a4034b68a6d49ea11a81276a998d81325f1` | `0c934eb9338d006b23f5f484fb674a4034b68a6d49ea11a81276a998d81325f1` |
| `backend/test_loan_phase3e.py` | `601360572c37e2a6e981f3b14600a4b3aec3d7a9cb6793364b9ff7ad7febdcd2` | `601360572c37e2a6e981f3b14600a4b3aec3d7a9cb6793364b9ff7ad7febdcd2` |
| `reports/vaani_issue_b_loan_affordability_remediation.md` | `f4bfd5c0beb85072164d875dee7ff67df5dae7bf424a4b069a46f291006f5d6c` | `f4bfd5c0beb85072164d875dee7ff67df5dae7bf424a4b069a46f291006f5d6c` |
| `reports/vaani_issue_b3_additional_emi_remediation.md` | `dea7424238ff9700b3931e0d8bcc7f311b1bfa1d921f91810510c62a4fb3ad57` | `dea7424238ff9700b3931e0d8bcc7f311b1bfa1d921f91810510c62a4fb3ad57` |

The assistant hash difference is limited to the explicitly authorized C routing method. AST comparison and transaction-parser call-argument comparison both pass; Issue A functions and the B3 number parser are unchanged.

### Final module results

| Module | Passed | Failures/errors/skips |
| --- | ---: | --- |
| `backend.test_account_security_cancellation` | 24 | 0 / 0 / 0 |
| `backend.test_account_management_phase1` | 6 | 0 / 0 / 0 |
| `backend.test_account_management_phase2` | 3 | 0 / 0 / 0 |
| `backend.test_account_management_phase3` | 3 | 0 / 0 / 0 |
| `backend.test_pending_action_confirmation` | 12 | 0 / 0 / 0 |
| `backend.test_card_assistant` | 11 | 0 / 0 / 0 |
| `backend.test_card_operations` | 13 | 0 / 0 / 0 |
| `backend.test_card_workflow_assistant` | 6 | 0 / 0 / 0 |
| `backend.test_vaani_critical_defect_remediation` | 24 | 0 / 0 / 0 |
| `backend.test_vaani_core_agent_readiness` | 16 | 0 / 0 / 0 |
| `backend.test_loan_phase3c` | 13 | 0 / 0 / 0 |
| `backend.test_loan_phase3d` | 14 | 0 / 0 / 0 |
| `backend.test_loan_phase3e` | 38 | 0 / 0 / 0 |
| `backend.test_assistant_service` | 23 | 0 / 0 / 0 |
| `backend.test_provider_egress` | 15 | 0 / 0 / 0 |

### Individual final test results

All 221 names below were executed and passed in the final offline canonical run. Counts reconcile to the runner total.

#### backend.test_account_security_cancellation

| Test | Result |
| --- | --- |
| `AccountSecurityCancellationTests.test_freeze_creates_one_pending_action_and_no_account_change` | PASS |
| `AccountSecurityCancellationTests.test_all_explicit_cancellation_phrases_decline_without_freezing` | PASS |
| `AccountSecurityCancellationTests.test_cancel_then_freeze_status_query_returns_active_and_no_new_pending` | PASS |
| `AccountSecurityCancellationTests.test_status_during_pending_request_is_read_only_and_preserves_token` | PASS |
| `AccountSecurityCancellationTests.test_status_does_not_create_refs_or_expire_other_pending_actions` | PASS |
| `AccountSecurityCancellationTests.test_cancelled_confirmation_cannot_execute_or_be_declined_again` | PASS |
| `AccountSecurityCancellationTests.test_repeated_cancellation_is_idempotent` | PASS |
| `AccountSecurityCancellationTests.test_explicit_decline_text_consumes_only_current_action` | PASS |
| `AccountSecurityCancellationTests.test_decline_after_supersession_cannot_leave_older_token_executable` | PASS |
| `AccountSecurityCancellationTests.test_exact_reference_does_not_cancel_unrelated_card_proposal` | PASS |
| `AccountSecurityCancellationTests.test_generic_cancel_does_not_reach_behind_unrelated_latest_proposal` | PASS |
| `AccountSecurityCancellationTests.test_decline_does_not_expire_or_cancel_an_unrelated_conversation` | PASS |
| `AccountSecurityCancellationTests.test_different_customer_cannot_cancel_owned_action` | PASS |
| `AccountSecurityCancellationTests.test_different_conversation_or_session_cannot_cancel` | PASS |
| `AccountSecurityCancellationTests.test_fresh_freeze_after_cancel_still_requires_confirmation` | PASS |
| `AccountSecurityCancellationTests.test_lock_alias_uses_existing_freeze_confirmation_boundary` | PASS |
| `AccountSecurityCancellationTests.test_card_block_status_is_read_only_before_and_after_confirm` | PASS |
| `AccountSecurityCancellationTests.test_revoked_and_expired_actors_cannot_cancel_or_query` | PASS |
| `AccountSecurityCancellationTests.test_cancellation_racing_confirmation_has_only_one_terminal_winner` | PASS |
| `AccountSecurityCancellationTests.test_other_account_in_same_conversation_remains_executable` | PASS |
| `AccountSecurityCancellationTests.test_cancel_unfreeze_preserves_frozen_account_and_blocks_stale_token` | PASS |
| `AccountSecurityCancellationTests.test_status_with_full_card_number_preserves_existing_privacy_guard` | PASS |
| `AccountSecurityCancellationTests.test_negative_freeze_without_pending_request_does_not_create_a_proposal` | PASS |
| `AccountSecurityCancellationTests.test_cancel_current_account_selection_does_not_reuse_an_older_declined_action` | PASS |

#### backend.test_account_management_phase1

| Test | Result |
| --- | --- |
| `AccountManagementPhase1Tests.test_single_and_multi_account_details_and_ownership` | PASS |
| `AccountManagementPhase1Tests.test_account_specific_transaction_filtering_and_isolation` | PASS |
| `AccountManagementPhase1Tests.test_csv_and_pdf_statements_and_empty_and_validation_cases` | PASS |
| `AccountManagementPhase1Tests.test_unauthenticated_requests_rejected` | PASS |
| `AccountManagementPhase1Tests.test_vaani_ai_read_only_account_transaction_routing_and_tools` | PASS |
| `AccountManagementPhase1Tests.test_multipage_pdf_statement_pagination` | PASS |

#### backend.test_account_management_phase2

| Test | Result |
| --- | --- |
| `AccountManagementPhase2Tests.test_profile_management_crud_validation_isolation_and_audit` | PASS |
| `AccountManagementPhase2Tests.test_multiple_account_disambiguation_en_hi_kn_and_isolation` | PASS |
| `AccountManagementPhase2Tests.test_vaani_ai_statement_downloads_and_token_security` | PASS |

#### backend.test_account_management_phase3

| Test | Result |
| --- | --- |
| `AccountManagementPhase3Tests.test_01_rest_freeze_unfreeze_lifecycle_and_audit` | PASS |
| `AccountManagementPhase3Tests.test_02_authorization_isolation_expiry_and_concurrency` | PASS |
| `AccountManagementPhase3Tests.test_03_vaani_ai_disambiguation_multilingual_confirmation_and_closure_block` | PASS |

#### backend.test_pending_action_confirmation

| Test | Result |
| --- | --- |
| `PendingActionConfirmationTests.test_confirmation_creates_one_ticket_and_replay_returns_same_result` | PASS |
| `PendingActionConfirmationTests.test_decline_consumes_action_without_creating_ticket` | PASS |
| `PendingActionConfirmationTests.test_expired_action_is_rejected_and_payload_scrubbed` | PASS |
| `PendingActionConfirmationTests.test_cross_customer_confirmation_is_non_disclosing` | PASS |
| `PendingActionConfirmationTests.test_confirmation_is_bound_to_the_originating_demo_session` | PASS |
| `PendingActionConfirmationTests.test_wrong_conversation_is_rejected_without_consuming_action` | PASS |
| `PendingActionConfirmationTests.test_wrong_action_type_is_rejected_without_consuming_action` | PASS |
| `PendingActionConfirmationTests.test_confirmation_is_bound_to_an_owned_conversation_at_proposal_time` | PASS |
| `PendingActionConfirmationTests.test_unauthenticated_confirmation_is_rejected` | PASS |
| `PendingActionConfirmationTests.test_concurrent_confirmation_can_create_only_one_ticket` | PASS |
| `PendingActionConfirmationTests.test_wrong_original_turn_is_rejected_without_consuming_action` | PASS |
| `PendingActionConfirmationTests.test_additive_pending_migration_is_idempotent_and_preserves_support_case_ids` | PASS |

#### backend.test_card_assistant

| Test | Result |
| --- | --- |
| `CardAssistantTests.test_selection_then_permanent_block_waits_for_exact_explicit_confirmation` | PASS |
| `CardAssistantTests.test_chat_confirmation_binds_card_operation_conversation_and_originating_turn` | PASS |
| `CardAssistantTests.test_tools_cannot_bypass_scope_or_context_or_execute_directly` | PASS |
| `CardAssistantTests.test_hindi_kannada_and_code_mixed_requests_create_only_proposals` | PASS |
| `CardAssistantTests.test_card_status_preserves_the_existing_owner_scoped_read_pipeline` | PASS |
| `CardAssistantTests.test_offline_card_proposal_returns_all_tool_results_without_executing` | PASS |
| `CardAssistantTests.test_full_card_number_is_not_sent_to_model_in_current_or_later_turn` | PASS |
| `CardAssistantTests.test_voice_request_prepares_same_bound_card_action` | PASS |
| `CardAssistantTests.test_generic_acknowledgement_does_not_execute_permanent_block` | PASS |
| `CardAssistantTests.test_unsolicited_llm_tool_call_cannot_even_prepare_card_action` | PASS |
| `CardAssistantTests.test_redaction_preserves_opaque_refs_but_removes_numbers_and_credentials` | PASS |

#### backend.test_card_operations

| Test | Result |
| --- | --- |
| `CardOperationTests.test_card_retrieval_uses_owner_opaque_references_and_masks_data` | PASS |
| `CardOperationTests.test_freeze_unfreeze_and_repeated_intents_are_idempotent` | PASS |
| `CardOperationTests.test_block_active_and_frozen_cards_and_never_unblock` | PASS |
| `CardOperationTests.test_foreign_unknown_and_nonopaque_cards_cannot_be_mutated` | PASS |
| `CardOperationTests.test_missing_body_or_token_cannot_bypass_confirmation` | PASS |
| `CardOperationTests.test_confirmation_is_bound_to_card_and_operation` | PASS |
| `CardOperationTests.test_expiry_is_recorded_without_state_change_or_success_audit` | PASS |
| `CardOperationTests.test_confirmation_is_bound_to_session_and_logout_revocation` | PASS |
| `CardOperationTests.test_unauthenticated_routes_and_legacy_routes_have_no_bypass` | PASS |
| `CardOperationTests.test_atomic_rollback_when_notification_cannot_be_created` | PASS |
| `CardOperationTests.test_audit_has_actual_transition_actor_timestamp_and_no_pii` | PASS |
| `CardOperationTests.test_concurrent_confirmation_executes_once` | PASS |
| `CardOperationTests.test_state_version_rejects_old_chat_proposal_after_state_cycles` | PASS |

#### backend.test_card_workflow_assistant

| Test | Result |
| --- | --- |
| `CardWorkflowAssistantTests.test_lost_then_replacement_address_review_and_actual_tracking` | PASS |
| `CardWorkflowAssistantTests.test_context_survives_interruption_beyond_recent_turn_window` | PASS |
| `CardWorkflowAssistantTests.test_damaged_and_expired_require_backend_facts_and_do_not_block` | PASS |
| `CardWorkflowAssistantTests.test_hindi_kannada_and_code_mixed_incidents` | PASS |
| `CardWorkflowAssistantTests.test_voice_incident_uses_existing_transcriber_and_no_model_mutation` | PASS |
| `CardWorkflowAssistantTests.test_direct_tools_cannot_execute_or_override_ownership` | PASS |

#### backend.test_vaani_critical_defect_remediation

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

#### backend.test_vaani_core_agent_readiness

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

#### backend.test_loan_phase3c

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

#### backend.test_loan_phase3d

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

#### backend.test_loan_phase3e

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

#### backend.test_assistant_service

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

#### backend.test_provider_egress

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
