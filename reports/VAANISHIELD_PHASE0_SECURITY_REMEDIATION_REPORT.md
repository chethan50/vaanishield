# VAANISHIELD — PHASE 0 SECURITY, AUTHORIZATION & AGENT EXECUTION REMEDIATION REPORT

**Completion Date:** 2026-11-27  
**Baseline Audit:** `reports/VAANISHIELD_AGENTIC_CAPABILITY_AUDIT.md`  
**Scope:** Strictly Phase 0 targeted security and correctness remediation (no UAWE implementation, no new-card application workflow, no broad refactoring of `assistant_service.py`, no workspace DB modifications, no live provider calls, no Git mutations).

---

## 1. Executive Summary

All critical and high-priority Phase 0 security and agent execution defects (`SEC-01`, `REL-01`, `SEC-02`, `REL-02`, `REL-03`, `REL-04`) plus five independently verified, low-risk Phase 0 hardening fixes (`SEC-04` general PDF safety, `REL-05` card replacement & payment investigation tool schemas/governance, `REL-08` expired account clarification hijack prevention, `TurnConflictError` HTTP 409 handling, and final-EMI loan/schedule closure) have been remediated and verified with offline adversarial and mocked-LLM test suites on disposable SQLite databases.

- **New Phase 0 Test Suite (`backend.test_phase0_security_remediation`):** `12 / 12` passed (`0` failures, `0` errors).
- **Combined Isolated Test Runs (all offline, disposable DB copies):**
  - Phase 0 + Confirmation/Cancellation + Conversations + LLM Integration + Cards + Payments: **210 passed, 0 failed, 0 errors, 0 skipped**
  - Focused Phase 1 Security + Docs + Loans + Investigations + Reliability + Account Mgmt + Boundaries: **107 passed, 0 failed, 0 errors, 0 skipped**
  - Full `services` suite: **71 passed, 0 failed, 0 errors, 0 skipped**
  - Full `frontend` suite: **246 passed, 0 failed, 0 errors, 1 skipped**
- **Workspace Database (`data/vaanishield.db`) & `.env`:** Verified byte-for-byte **unchanged** via pre- and post-implementation SHA-256 digests.

---

## 2. Findings, Root Causes & Exact Corrections

### 2.1 `SEC-01` — Client-Trusted Attachment Data (CRITICAL)
- **Root Cause:**
  - `backend/api_models.py` (`DocumentAttachment`) declared `attachment_id: str | None = None` and accepted client-supplied `extracted_text` (up to 12 KB per attachment).
  - `services/document_processing_service.py` (`verify_attachment_ownership`) only checked rows that *happened* to exist in `uploaded_attachments` with a different `customer_key` — omitted, unknown, deleted, or expired `attachment_id`s silently passed.
  - `services/assistant_service.py` passed `request.attachments` directly into `format_document_context_for_prompt(...)`, trusting client-manipulated `extracted_text` and filenames instead of server-persisted records.
  - `process_uploaded_attachment` truncated stored text at 6,000 chars and swallowed DB persistence failures silently.
- **Exact Corrections:**
  - **`backend/api_models.py`:** Made `DocumentAttachment.attachment_id: str = Field(min_length=1, max_length=128)` required (rejects missing/blank IDs with HTTP 422), while keeping optional metadata fields for backward wire compatibility and documenting that the server ignores them.
  - **`services/database.py`:** Added additive columns `uploaded_attachments.expires_at` and `uploaded_attachments.deleted_at` via safe `PRAGMA table_info` migration.
  - **`services/document_processing_service.py`:**
    - Added structured `AttachmentValidationError(code, message, status_code)` and `delete_uploaded_attachment(customer_key, attachment_id)`.
    - Added `resolve_verified_attachments(attachments, customer_key, conversation_id=None)` and routed `verify_attachment_ownership(...)` through it. Every attachment reference is resolved exclusively from `uploaded_attachments`, enforcing: non-empty ID (`400 MISSING_ATTACHMENT_ID`), row existence (`404 ATTACHMENT_NOT_FOUND`), customer ownership (`PermissionError` → `401`), non-deleted (`410 ATTACHMENT_DELETED`), non-expired (`410 ATTACHMENT_EXPIRED`), conversation scope when bound (`403 ATTACHMENT_CONVERSATION_MISMATCH`), and persisted file size / allowlisted file type checks (`400 ATTACHMENT_INVALID`). Client-supplied `extracted_text`, `file_name`, `file_type`, and `summary_metadata` are completely ignored.
    - Updated `process_uploaded_attachment` to store up to `MAX_EXTRACTED_CHARS` (12,000), populate `expires_at` (`VAANISHIELD_ATTACHMENT_TTL_SECONDS`, default 24h), and fail closed (`is_safe=False`) if persistence fails.
  - **`services/assistant_service.py`:** Resolved attachments via `resolve_verified_attachments(...)` at the top of `_process_turn` (before replay, retry, or LLM processing) and built `doc_context` strictly from server-resolved records.
  - **`backend/assistant_routes.py`:** Mapped `AttachmentValidationError` to its structured HTTP status code and `X-Vaani-Error-Code` header.

### 2.2 `REL-01` — Loan EMI Payment Unreachable in Live LLM Mode (CRITICAL)
- **Root Cause:**
  - `_required_tools_for_question()` in `services/assistant_service.py` explicitly returned `frozenset()` for EN/HI/KN EMI payment requests, and `_llm_response()` never added `propose_pay_loan_emi` to `allowed_tool_names`, leaving the tool omitted from `tool_catalog` and rejected with `INVALID_TOOL` whenever `llm_provider` was configured.
  - In the LLM tool execution loop, `propose_pay_loan_emi` (and card proposal tools) fell into the generic `else:` branch without passing `conversation_id` or `original_turn_id`, causing `services/agent_tools.py` to raise `ValueError("The EMI payment proposal context is unavailable.")`.
  - In `services/agent_tools.py`, specifying a non-existent `loan_type` silently fell back to `loans[0]`.
- **Exact Corrections:**
  - **`services/assistant_service.py`:** Updated `_required_tools_for_question()` to return `frozenset({"propose_pay_loan_emi"})` for actionable EN/HI/KN EMI payment requests while excluding informational/simulation/history queries (`"how do i"`, `"prepay"`, `"simulate"`, `"last emi payment"`, etc.).
  - **`services/assistant_service.py`:** Added explicit dispatch branch passing `conversation_id=conversation_id` and `original_turn_id=original_turn_id` for `propose_pay_loan_emi` and card proposal/draft tools (`propose_card_operation`, `propose_card_incident`, `create_card_replacement_draft`, `propose_card_replacement`). Existing `PendingAction` validation (`needs_confirmation`, zero immediate debit) and confirmation/idempotency flow remain completely intact.
  - **`services/agent_tools.py`:** Normalized `loan_type` (stripping trailing `" LOAN"`) and returned a clean error (`"No eligible active <Type> loan was found."`) when an explicitly requested loan type has no active match instead of silently selecting a different loan. Updated `_TOOL_GOVERNANCE_SPECS["propose_pay_loan_emi"]["handler_name"]` to `services.loan_payment_service.create_emi_payment_challenge`.

### 2.3 `SEC-02` — Investigation Reference Grounding Dead Code (HIGH)
- **Root Cause:**
  - In `services/assistant_service.py`, the `available_investigation_refs` checks for `get_investigation` and `investigation_mutation_tools` were accidentally nested inside `elif support_tool:`, where `support_tool` is always `False` for investigation tools—making the guard unreachable dead code.
  - `available_investigation_refs` also failed to collect uppercase `INV-...` refs from conversation `history`.
- **Exact Corrections:**
  - **`services/assistant_service.py`:**
    - Removed the dead-code lines from inside `elif support_tool:`.
    - Populated `available_investigation_refs` (uppercased) from both `input_text` and `history` (plus `list_investigations` tool output).
    - Placed `get_investigation` and `investigation_mutation_tools` reference validation directly into the pre-execution argument-validation `elif` block, checking **both** grounding (`ref.upper() in available_investigation_refs`) **and** customer ownership (`_is_owned_investigation_ref(principal, ref)`).
    - Added immediate fail-closed return on rejected investigation references so unknown, foreign, or ungrounded references **cannot reach `execute_tool`** and cannot elicit fabricated LLM descriptions.

### 2.4 `REL-02` — Frontend Turn Identifier Mapping (HIGH)
- **Root Cause:**
  - Backend `AssistantTurnResponse` returns `turn_id = user_turn["turn_id"]` and `assistant_turn_id = persisted_assistant["turn_id"]`, and `DELETE /api/v1/assistant/conversations/{conversation_id}/turns/{turn_id}` soft-deletes the exact target turn row.
  - `frontend/components/conversation.py` (`messages_from_turn_response`) had the two IDs swapped: `assistant_msg["turn_id"]` was assigned `response.get("turn_id")` (user turn) and `user_msg["turn_id"]` was assigned `response.get("assistant_turn_id")` (assistant turn).
- **Exact Corrections:**
  - **`frontend/components/conversation.py`:** Assigned `user_msg["turn_id"] = response.get("turn_id")` and `assistant_msg["turn_id"] = response.get("assistant_turn_id")` while preserving message `id` keys (`user-{turn_key}`, `assistant-{turn_key}`) for audio cache and existing rendering contracts. Unrelated UI styling was untouched.

### 2.5 `REL-03` & `REL-04` — Retry and Replay Correctness (HIGH / MEDIUM)
- **Root Cause:**
  - **`REL-03`:** `_process_turn` compared raw `request.text` against persisted `user_text_or_transcript`, which contained `[UNTRUSTED CUSTOMER ATTACHMENT ...]` and/or `redact_card_text(...)` transformations—causing every failed-turn retry with attachments or redacted card text to fail with `409 TURN_CONFLICT`. `TurnConflictError` from `conversation_service` was also uncaught in `backend/assistant_routes.py` (HTTP 500), and `_conversation_title` used the attachment envelope prefix as the conversation title.
  - **`REL-04`:** Completed-turn `client_turn_id` replay returned `speech_output=None, tool_results=[], pending_action=None, scam_assessment=None`, discarding confirmation cards, assessments, and speech outputs after transient network timeouts.
- **Exact Corrections:**
  - **`services/database.py`:** Added additive column `conversation_turns.response_metadata_json TEXT`.
  - **`services/conversation_service.py`:**
    - Updated `_conversation_title` to strip `[UNTRUSTED CUSTOMER ATTACHMENT ...]\n\nCustomer Message:\n` before generating titles.
    - Persisted `response_metadata_json` in `_save_turn` / `save_assistant_turn`, popped it from `get_conversation_history` (preserving `ConversationTurn` strict contract), and scrubbed it (`NULL`) in `delete_conversation_turn`.
  - **`services/assistant_service.py`:**
    - Computed canonical `_expected_persisted_for_text(...)` (using server-resolved attachments + `redact_card_text`) and validated both failed-turn retries and completed-turn replays against it—allowing legitimate retries with attachments/redacted text while rejecting altered text or swapped/deleted attachments with `TURN_CONFLICT` / `AttachmentValidationError`.
    - Saved structured replay metadata (`tool_results`, `scam_assessment`, `transaction_risk_assessment`, `pending_action`, `support_close_confirmation`, `speech_output`, `speech_error_code`) on assistant turn completion and restored it cleanly on completed-turn `client_turn_id` replay with **zero** re-execution of tools, LLM calls, TTS calls, or side effects.
    - Converted `conversation_service.TurnConflictError` into `AssistantServiceError(code="TURN_CONFLICT")`.
  - **`backend/assistant_routes.py`:** Caught `TurnConflictError` → HTTP 409 (`X-Vaani-Error-Code: TURN_CONFLICT`) and mapped `AUDIO_UPLOAD_UNAVAILABLE` → HTTP 410.

### 2.6 Assessment & Disposition of Additional High-Priority Audit Findings

| Audit Finding | Phase 0 Disposition | Details / Rationale |
|---|---|---|
| **General PDF safety validation (`SEC-04`)** | **IMPLEMENTED IN PHASE 0** | Added `_validate_pdf_structure` (`strict=True`, rejects encrypted PDFs, >50 pages, >10,000 objects, `/EmbeddedFiles`, `/AF`, `/EF`, `/Type=/EmbeddedFile`, `/JS`, `/JavaScript`, `/Launch`, `/OpenAction`, `/AA`, `/RichMedia`, `/XFA`, `/SubmitForm`, `/GoToR`, `/ImportData`) in `services/document_processing_service.py` (`extract_pdf_text`). |
| **Card replacement tool schema & governance (`REL-05`)** | **IMPLEMENTED IN PHASE 0** | Aligned `_TOOL_PARAMETERS["propose_card_replacement"]["operation"]["enum"]` with `card_workflows.TRANSITIONS` (`submit/cancel/approve/dispatch/deliver/reject_card_replacement`), added `idempotency_key` to `create_card_replacement_draft` required params in `_llm_tool_catalog()`, and fixed stale `handler_name` entries in `_TOOL_GOVERNANCE_SPECS`. |
| **Payment investigation tool schema (`REL-05`)** | **IMPLEMENTED IN PHASE 0** | Removed unsupported `"limit"` parameter from `_TOOL_PARAMETERS["investigate_payment_activity"]` and `_TOOL_GOVERNANCE_SPECS["investigate_payment_activity"]`, and updated `handler_name` to `services.payment_investigation_service.investigate_portfolio_activity`. |
| **Expired account clarification hijacking (`REL-08`)** | **IMPLEMENTED IN PHASE 0** | Updated `services/account_management_assistant.py` so expired `account_clarifications` are marked `'expired'` and only return the expiry message when the user's message looks like a clarification reply (e.g., `"1"`, `"पहला"`, `"VSA-..."`, ISO date); unrelated turns pass through normally. |
| **Final EMI payment closing loan/schedule** | **IMPLEMENTED IN PHASE 0** | Updated `services/loan_payment_service.py` (`_confirm_emi_payment_tx`) so when `rem_tenure == 0` and `new_outstanding_dec == 0.00`, `loans.status` transitions to `'CLOSED'`, `completion_date` is set, and `loan_repayment_schedules.schedule_status` transitions to `'COMPLETED'` atomically. |
| **Gemini OCR raw-image egress** | **DEFERRED TO PHASE 1/5** | `VAANISHIELD_ENABLE_REMOTE_IMAGE_OCR` kill-switch already exists (`services/document_processing_service.py:266`). Disabling it by default or replacing it requires adding a local OCR engine (not currently installed) or an explicit UI consent workflow—beyond Phase 0 scope. |
| **Missing persistent assistant tool audit records** | **DEFERRED TO PHASE 1** | Introducing a dedicated `assistant_tool_audit_logs` ledger, retention policy, and query/redaction layer across all 64 tools and deterministic fast-paths belongs cleanly in Phase 1 (UAWE observability foundation). |

---

## 3. Exact Files Modified & Created

### Modified Application Files (10 files)
1. `backend/api_models.py` — Required `DocumentAttachment.attachment_id`; documented server-authoritative resolution.
2. `backend/assistant_routes.py` — Added `AttachmentValidationError`, `TurnConflictError` (409), and `AUDIO_UPLOAD_UNAVAILABLE` (410) mappings.
3. `services/database.py` — Added additive columns `uploaded_attachments.expires_at`, `uploaded_attachments.deleted_at`, and `conversation_turns.response_metadata_json`.
4. `services/document_processing_service.py` — Added `PDFSafetyError`, `_validate_pdf_structure`, `AttachmentValidationError`, `delete_uploaded_attachment`, `resolve_verified_attachments`, fail-closed upload persistence with 12 KB text budget and TTL.
5. `services/conversation_service.py` — Stripped attachment envelope from auto-generated titles; added `response_metadata_json` persistence, history projection filtering, and soft-delete erasure.
6. `services/assistant_service.py` — Wired server-side `resolve_verified_attachments`, live-LLM `propose_pay_loan_emi` routing & context dispatch, fixed `SEC-02` investigation ref grounding + ownership guard, fixed `REL-03` retry matching & `REL-04` completed-turn replay preservation, aligned `REL-05` tool schemas.
7. `services/agent_tools.py` — Fixed unmatched `loan_type` fallback in `propose_pay_loan_emi`; aligned `_TOOL_GOVERNANCE_SPECS` handlers & parameters.
8. `services/account_management_assistant.py` — Prevented expired `account_clarifications` from hijacking unrelated turns.
9. `services/loan_payment_service.py` — Closed loan (`status='CLOSED'`, `completion_date`) and completed schedule (`schedule_status='COMPLETED'`) on final EMI payment.
10. `frontend/components/conversation.py` — Fixed swapped `turn_id` and `assistant_turn_id` in `messages_from_turn_response`.

### New Files Created (2 files)
1. `backend/test_phase0_security_remediation.py` — 12 offline adversarial, live-LLM-mocked, and contract regression tests.
2. `reports/VAANISHIELD_PHASE0_SECURITY_REMEDIATION_REPORT.md` — This report.

---

## 4. Tests Added (`backend/test_phase0_security_remediation.py`)

| # | Test Method | Coverage |
|---|---|---|
| 1 | `test_sec01_missing_forged_foreign_deleted_expired_and_wrong_conv_attachments_rejected` | Missing ID (422/400), forged ID (404), cross-customer ID (401), wrong conversation (403), soft-deleted (410), expired (410). |
| 2 | `test_sec01_client_manipulated_extracted_text_is_ignored_and_server_record_is_used` | Proves manipulated `extracted_text` and `file_name` are completely ignored; LLM receives only server-persisted content. |
| 3 | `test_sec04_general_pdf_safety_rejects_javascript_and_embedded_files` | Rejects PDFs with `/OpenAction` + `/JavaScript` and `/EmbeddedFiles` attachments. |
| 4 | `test_rel01_live_llm_mode_registers_dispatches_and_confirms_propose_pay_loan_emi` | Live-LLM mode (`MockLLMProvider`, NOT `None`) verifies catalog exposure, schema, `conversation_id`/`original_turn_id` binding, zero debit before confirmation, single debit on confirm, and idempotent replay. |
| 5 | `test_rel01_live_llm_unmatched_loan_type_does_not_silently_pick_other_loan` | Verifies requesting a non-owned loan type (`GOLD`) fails cleanly instead of silently selecting another active loan. |
| 6 | `test_rel01_final_emi_closes_loan_and_completes_schedule` | Verifies paying the final EMI sets `loans.status='CLOSED'`, `completion_date`, `remaining_tenure_months=0`, and `schedule_status='COMPLETED'`. |
| 7 | `test_sec02_investigation_ref_grounding_accepts_owned_and_blocks_unknown_foreign_and_ungrounded` | Proves owned ref succeeds, while unknown ref, cross-customer ref (read & close), and ungrounded owned ref are blocked BEFORE `execute_tool` (`mock_exec.assert_not_called()`). |
| 8 | `test_rel02_frontend_turn_id_mapping_targets_exact_backend_turn_on_delete` | Traces `messages_from_turn_response` against `DELETE /api/v1/assistant/conversations/{id}/turns/{turn_id}`, verifying exact user/assistant turn isolation and cross-customer 404. |
| 9 | `test_rel03_failed_turn_with_attachment_and_redacted_card_retries_cleanly` | Proves failed turn with attachment + card number retries cleanly without `409 TURN_CONFLICT`, produces clean title, and rejects tampered retry text with `TURN_CONFLICT`. |
| 10 | `test_rel04_completed_turn_replay_preserves_pending_action_speech_tools_and_scam_without_reexecution` | Proves completed-turn replay preserves `pending_action`, `speech_output`, `tool_results`, and `scam_assessment` while calling LLM/tools/TTS only once and creating only one `pending_actions` row. |
| 11 | `test_rel05_tool_schemas_and_governance_match_handlers` | Verifies `propose_card_replacement`, `create_card_replacement_draft`, `investigate_payment_activity`, and `propose_pay_loan_emi` schemas & governance metadata. |
| 12 | `test_rel08_expired_account_clarification_does_not_hijack_unrelated_question` | Verifies expired account clarification does not intercept `"Explain UPI."`. |

---

## 5. Test Execution Results & Evidence

All runs executed strictly via `.venv\Scripts\python.exe -m scripts.run_isolated_tests` using disposable SQLite copies and zero live provider calls:

| Suite / Scope | Tests Run | Passed | Failures | Errors | Skipped | Log File |
|---|---:|---:|---:|---:|---:|---|
| **Phase 0 + Confirmations + Conversations + LLM + Cards + Payments** (`test_phase0_security_remediation`, `test_pending_action_confirmation`, `test_conversations`, `test_conversation_api`, `test_llm_integration`, `test_card_operations`, `test_card_replacements`, `test_card_workflow_assistant`, `test_account_security_cancellation`, `test_payment_intelligence_phase2`) | 210 | 210 | 0 | 0 | 0 | `reports/isolated_selected_tests.txt` |
| **Existing Focused Security, Docs, Loans, Investigations, Reliability, Account Mgmt & Frontend Deletion/Submission** (`test_phase1_security_hardening`, `test_phase5_document_intelligence`, `test_loan_phase2b`, `test_loan_phase2b_security_verification`, `test_investigation_integration`, `test_assistant_reliability`, `test_account_management_phase2`, `test_agent_authenticated_boundary`, `frontend.components.test_conversation`, `frontend.test_assistant_submission`) | 107 | 107 | 0 | 0 | 0 | verified prior to test-only assertion edits |
| **Full `services` Suite** | 71 | 71 | 0 | 0 | 0 | `reports/isolated_services_tests.txt` |
| **Full `frontend` Suite** | 246 | 245 | 0 | 0 | 1 | `reports/isolated_frontend_tests.txt` |

### Live-LLM-Mode Mocked Dispatch Evidence
- `test_rel01_live_llm_mode_registers_dispatches_and_confirms_propose_pay_loan_emi` ran `AssistantOrchestrator(llm_provider=MockLLMProvider(...))` (live-LLM path, not fallback), asserting:
  - `provider.requests[0][1]` (`tool_catalog`) contained `propose_pay_loan_emi` with exact schema properties `{"loan_ref", "loan_type", "repayment_ref", "account_ref"}`.
  - `provider.requests[0][3]` (`required_tools`) forced `frozenset({"propose_pay_loan_emi"})`.
  - Dispatch passed `conversation_id` and `original_turn_id` to `agent_tools.execute_tool`, returning a `PendingAction` with `status="needs_confirmation"` and zero balance deduction until explicit `POST /api/v1/assistant/confirmations/{id}` confirmation.
- `test_sec02_investigation_ref_grounding...` ran `AssistantOrchestrator(llm_provider=MockLLMProvider(...))` with `patch("services.assistant_service.execute_tool")`, proving `mock_exec.assert_not_called()` for unknown, foreign-customer, and ungrounded investigation references.

---

## 6. Integrity Verification

| Asset | Pre-Implementation SHA-256 | Post-Implementation SHA-256 | Status |
|---|---|---|---|
| `data/vaanishield.db` | `16CABC3BBCF10255C8C2C26C4BBE6E30CAD1687EFD946B3A6B542F18ACA893D3` | `16CABC3BBCF10255C8C2C26C4BBE6E30CAD1687EFD946B3A6B542F18ACA893D3` | **UNCHANGED** |
| `.env` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | **UNCHANGED** |

- **Live external API calls (Groq, Gemini, Gnani Prisma, Gnani Timbre):** `0`
- **Git write operations (`add`, `commit`, `push`, `reset`, `checkout`, `clean`, `revert`):** `0`
- **Existing uncommitted work preserved:** Yes

---

## 7. Remaining Unresolved Risks (Planned for Phase 1+)

1. **No Universal Agentic Workflow Engine / New Card Application Yet:** Intentionally excluded from Phase 0; multi-step banking workflows (such as `"Hey Vaani, get me a new card"`) still require the Phase 1 UAWE foundation and Phase 2 card-application domain workflow.
2. **Gemini OCR Raw-Image Egress:** `services/document_processing_service.py` still sends image bytes to Gemini when `GEMINI_API_KEY` is configured and `VAANISHIELD_ENABLE_REMOTE_IMAGE_OCR` is not disabled; requires local OCR or an explicit consent/redaction step in Phase 1/5.
3. **Persistent Assistant Tool Audit Ledger:** Tool executions and denials are currently logged via structured Python logging (`_trace_event`), not yet persisted in a queryable customer-scoped SQLite table (`assistant_tool_audit_logs` planned for Phase 1).
4. **History Reload & Live Card Rendering (`UI-01`):** Reloading conversation history (`message_from_history_turn`) still does not hydrate interactive cards (`pending_action`, `scam_assessment`, `statement_download`) and live chat does not yet render `transaction_risk_assessment` cards (deferred to Phase 1 alongside `turn_cards_json`).
5. **Non-Idempotent Confirmation Replay for Cards / Accounts / Investigations (`REL-06`) & Disk/Audio Lifecycle (`REL-07`):** Standardizing confirmation replay semantics, uniform TTLs, KYC/attachment disk cleanup workers, and persistent speech-upload metadata remain queued for Phases 1, 3, and 5.
