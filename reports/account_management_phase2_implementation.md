# VaaniShield — Account Management Phase 2 + Phase 1 Follow-up Remediation Implementation Report

## 1. Executive Summary

This report documents the implementation and verification of **Account Management Phase 2 (Profile & Contact Management)** together with **Phase 1 Follow-up Remediation** for multiple-account disambiguation and Vaani AI-prepared downloadable CSV/PDF account statements.

All deliverables were implemented without modifying `data/vaanishield.db` and without starting Phase 3 (account freeze/unfreeze or AI mutation tools). The full 17-module isolated test suite passed after the final edit (`137 tests, 0 failures, 0 errors, 0 skipped`).

---

## 2. Database Integrity & Workspace Safety

- **Workspace database (`data/vaanishield.db`)**:
  - Size: `3731456` bytes (unchanged before and after).
  - SHA-256: `CB38034493ACE4C54FE4F438CB105509DBB72537C202737E81732BC021E816AB` (unchanged before and after).
- **Test isolation**:
  - Every database-writing test ran via `.venv\Scripts\python.exe -m scripts.run_isolated_tests` using disposable temporary SQLite databases.
- **Git hygiene**:
  - No `git add`, `commit`, `push`, `reset`, `clean`, `revert`, or `rebase` operations were executed.
  - Existing tracked, untracked, and uncommitted changes were preserved (`git status -s` line count: `387` before Phase 2, `390` before writing this report).

---

## 3. Scope Delivered

1. **Feature A — Profile & Contact Management**:
   - Authenticated profile read (`GET /api/v1/me/profile`).
   - Authenticated profile update (`PATCH /api/v1/me/profile`) for `phone`, `email`, and residential address (`address_line_1`, `address_line_2`, `city`, `state`, `postal_code`, `country`).
   - Profile change audit trail (`GET /api/v1/me/profile/audit`).
   - Frontend profile display, edit form, explicit confirmation checkbox, optional `current_password` re-verification input, and audit trail expander in `frontend/app.py` (`page == "Accounts"`).
2. **Feature B — Multiple-Account Disambiguation**:
   - Resolves ambiguous account-type queries (e.g., `"Show transactions from my savings account."`) across English (`en-IN`), Hindi (`hi-IN`), and Kannada (`kn-IN`).
   - Persists pending clarification state in `account_clarifications` scoped to `(customer_key, conversation_id)` with a 600-second TTL, ownership validation, and clean expiry/clearing.
3. **Feature C — Vaani AI Statement Downloads**:
   - Handles statement download requests in `services/account_management_assistant.py`, prompting for missing account/period and disambiguating multiple accounts.
   - Issues short-lived (600-second TTL), single-use, customer-bound download tokens (`VSDL-...`) stored in `statement_download_tokens`.
   - Serves downloadable CSV/PDF bytes through `GET /api/v1/me/accounts/statements/downloads/{download_token}` without exposing raw statement bytes to the LLM or TTS.
   - Renders statement download controls in `frontend/components/conversation.py`.

---

## 4. Database Schema & Migrations

Implemented in `services/database.py` (lines 723–783):

1. **`customers` table extensions** (additive `ALTER TABLE` migrations):
   - `address_line_1`, `address_line_2`, `city`, `state`, `postal_code`, `country`, `profile_updated_at`.
2. **`profile_change_audit_logs` table**:
   - Stores `audit_id`, `customer_id`, `customer_key`, `changed_fields_json`, `previous_values_json`, `new_values_json`, `verification_method`, `confirmed`, `created_at`.
3. **`account_clarifications` table** (+ `idx_account_clarifications_scope`):
   - Stores pending disambiguation state keyed by `clarification_id`, scoped to `(customer_key, conversation_id)`, with `original_turn_id`, `action_kind`, `account_type`, `candidate_refs_json`, `request_context_json`, `status`, `expires_at`, `created_at`, `resolved_at`.
4. **`statement_download_tokens` table**:
   - Stores `token`, `customer_key`, `account_ref`, `format`, `start_date`, `end_date`, `filename`, `expires_at`, `used_at`, `created_at`.

---

## 5. Feature A: Profile & Contact Management Architecture

- **Service layer**: `services/profile_service.py`
  - `get_authenticated_profile(principal)`
  - `update_authenticated_profile(principal, payload)`
  - `list_profile_audit_events(principal, limit=20)`
  - Validation & normalization: `_normalize_phone` (Indian mobile `+91XXXXXXXXXX`), `_normalize_email` (lowercase, regex check, conflict detection returning `409 Conflict`), `_clean_text` & postal code validation.
  - Explicit confirmation enforcement (`confirm_update=True` required; otherwise `422`).
  - Step-up verification: when `current_password` is provided, verifies against `customers.password_hash` via `services.database.verify_password` (returns `403` on mismatch).
  - **Honest verification disclosure**: No external SMS or email OTP provider is integrated in this repository; `verification_method` records `password_plus_confirmation` when `current_password` is verified or `explicit_confirmation` when confirmed without password.
  - Read-only/non-editable fields (`customer_id`, `customer_key`, `name`, `monthly_income`) are not mutated by `PATCH /api/v1/me/profile`.
- **API models**: `backend/api_models.py` (lines 448–485)
  - `SelfServiceProfile`, `SelfServiceProfileUpdateRequest`, `SelfServiceProfileUpdateResponse`, `ProfileAuditEvent`.
- **API routes**: `backend/customer_routes.py`
  - `GET /api/v1/me/profile` (`my_profile`)
  - `PATCH /api/v1/me/profile` (`update_my_profile`)
  - `GET /api/v1/me/profile/audit` (`my_profile_audit`)

---

## 6. Feature B: Multiple-Account Disambiguation Architecture

- **Assistant handler**: `services/account_management_assistant.py` (`account_management_turn`)
- **Orchestrator wiring**: `services/assistant_service.py` (`AssistantOrchestrator._process_turn`, lines 8377–8383), invoked after `card_turn` when no scam/attachment/higher-priority specialized handler claimed the turn.
- **Behavior**:
  - When a customer asks for transactions or statements by `account_type` (e.g., `SAVINGS`, `SALARY`, `CURRENT`) and owns multiple accounts of that type, `account_management_turn` creates a pending clarification in `account_clarifications` (`CLARIFICATION_TTL_SECONDS = 600`) and asks the user to choose using masked account numbers (`••••XXXX`) and public `VSA-...` references in English, Hindi, or Kannada.
  - On follow-up turn in the same `(customer_key, conversation_id)`, the customer's selection (ordinal, last-4 digits, or `VSA-...` ref) is validated against the customer's own candidate list, executes the original request, and marks the clarification resolved/cleared.
  - Cross-customer and cross-conversation isolation is enforced by `(customer_key, conversation_id)` scoping and ownership checks.
  - Expired clarifications (`expires_at <= now`) are marked expired cleanly and do not execute stale actions.

---

## 7. Feature C: Vaani AI Statement Download Architecture

- **Token lifecycle**: `services/account_statement_service.py`
  - `StatementTokenError`, `create_statement_download_token`, `consume_statement_download_token` (`STATEMENT_TOKEN_TTL_SECONDS = 600`, `VSDL-...` tokens).
  - Tokens are bound to `customer_key`, single-use (`used_at` set atomically on first consumption; subsequent downloads fail), and expire after 600 seconds.
- **Download endpoint**: `backend/customer_routes.py` (lines 265–285)
  - `GET /api/v1/me/accounts/statements/downloads/{download_token}` (`download_prepared_account_statement`), placed before `/accounts/{account_ref}` so route matching never collides.
  - Reuses `generate_account_statement` from `services/account_statement_service.py` at download time, setting `Content-Disposition: attachment; filename="..."` and `X-Content-Type-Options: nosniff`.
- **Assistant & TTS isolation**:
  - `account_management_turn` collects missing account/period/format (`csv` or `pdf`), disambiguates multiple accounts if needed, creates the single-use `download_token`, and returns structured metadata in `ToolExecutionResult.data` (`statement_download`) without placing raw CSV/PDF bytes into `assistant_text` or LLM context.
  - `AssistantOrchestrator._build_spoken_banking_response` in `services/assistant_service.py` produces concise spoken narration for `prepare_account_statement` without reading file bytes or tokens aloud.

---

## 8. Frontend Integration

- **`frontend/api_client.py`**:
  - Added `get_my_profile`, `update_my_profile`, `get_my_profile_audit`, and `download_prepared_statement`.
- **`frontend/app.py` (`page == "Accounts"`)**:
  - Added Profile & Contact Management section displaying current contact/address details, edit form with confirmation checkbox and optional `current_password` input, and profile audit trail expander.
- **`frontend/components/conversation.py`**:
  - Extracts `statement_download` metadata from `tool_results` and renders a download fetch + `st.download_button` control directly in the chat message view.

---

## 9. Files Created & Modified

### Created
- `services/profile_service.py`
- `services/account_management_assistant.py`
- `backend/test_account_management_phase2.py`
- `reports/account_management_phase2_implementation.md`

### Modified
- `services/database.py`
- `backend/api_models.py`
- `backend/customer_routes.py`
- `services/account_statement_service.py`
- `services/assistant_service.py`
- `frontend/api_client.py`
- `frontend/components/conversation.py`
- `frontend/app.py`

---

## 10. Regression Fix Observed During Full-Suite Validation

During full-suite regression testing, `backend.test_loan_phase3b` initially failed on 2 tests (`test_assistant_read_only_boundaries_and_multilingual_routing` and `test_end_to_end_hindi_and_kannada_process_turn_localized`) because `AssistantOrchestrator._format_reply` in `services/assistant_service.py` lacked the `intent == "repayment_intelligence"` branch when running without an LLM provider (`create_llm_provider` patched to `None`).

Restoring the `intent == "repayment_intelligence"` branch in `_format_reply` (delegating to `AssistantOrchestrator._format_repayment_intelligence` with `ToolExecutionResult(tool_call_id=uuid4(), ...)`) resolved both failures.

---

## 11. Verification & Test Results

### Phase 2 Focused Suite
Command:
```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_account_management_phase2
```
Result:
- `selected: 3 tests, 0 failures, 0 errors, 0 skipped`

### Full 17-Module Isolated Regression Suite
Command:
```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_account_management_phase2 backend.test_account_management_phase1 backend.test_account_opening backend.test_customer_routes backend.test_auth backend.test_transaction_intelligence_phase1 backend.test_payment_intelligence_phase2 backend.test_financial_data_scope backend.test_financial_intelligence_boundaries backend.test_financial_intelligence_remediation_phase1 backend.test_financial_intelligence_remediation_phase2 backend.test_card_assistant backend.test_loan_phase3b backend.test_scam_assessments backend.test_conversations backend.test_assistant_service backend.test_phase4_voice_support
```
Result (after final edit):
- `selected: 137 tests, 0 failures, 0 errors, 0 skipped`

---

## 12. Security & Privacy Controls

- All profile, clarification, and statement download operations enforce `CustomerPrincipal` authentication and `customer_key` / `customer_id` ownership.
- No internal `customer_id`, `account_id`, or raw card/account numbers are exposed in assistant replies (masked `••••XXXX` + public `VSA-...` references only).
- Statement download tokens (`VSDL-...`) are customer-bound, 600-second TTL, single-use (`used_at`), and served with `X-Content-Type-Options: nosniff`.
- Raw CSV/PDF statement bytes are never passed to the LLM prompt or TTS output.

---

## 13. Known Limitations & Honest Notes

- **Step-up verification**: No external SMS/email OTP delivery provider is configured in VaaniShield; profile updates rely on explicit confirmation plus optional `current_password` verification.
- **Phase 3 boundary**: Account freeze/unfreeze, account closure, and AI mutation tools for account lifecycle remain out of scope and unimplemented.
- **Streamlit UI**: Integrated in `frontend/app.py` and `frontend/components/conversation.py`; verified at the backend/API-client contract level rather than a live browser click-through in this phase.

---

## 14. Next-Step Readiness (Phase 3)

The codebase is ready for Account Management Phase 3 (account freeze/unfreeze and lifecycle controls) with:
- Clean customer-scoped clarification state (`account_clarifications`)
- Customer profile & audit infrastructure (`profile_change_audit_logs`)
- Zero regressions across all 17 tested backend/assistant/voice modules.

---

## 15. Artifact & Evidence Index

- `services/profile_service.py`
- `services/account_management_assistant.py`
- `services/account_statement_service.py`
- `services/database.py`
- `services/assistant_service.py`
- `backend/api_models.py`
- `backend/customer_routes.py`
- `backend/test_account_management_phase2.py`
- `frontend/api_client.py`
- `frontend/components/conversation.py`
- `frontend/app.py`
- `reports/isolated_selected_tests.txt`

