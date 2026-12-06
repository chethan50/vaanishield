# VaaniShield — Phase 2: Test Stability & Regression Elimination Report

**Date:** 2026-11-26  
**Scope:** Phase 2 only (restore a 100% green isolated regression baseline across backend, services, frontend, and JS voice suites without reverting Phase 1 security hardening or modifying `data/vaanishield.db`).  
**Workspace DB Integrity:** `data/vaanishield.db` SHA-256 verified unchanged before and after Phase 2:
`C9A1ADD1D61DF49E85C91CF8E164D5997170D187A3163F98A4C882EDA465C38F`.

---

## 1. Executive Summary — Before vs. After Phase 2

All **17 backend failures**, **2 backend errors**, and **14 frontend `AppTest` errors** have been resolved with **0 failures and 0 errors** across the entire automated test suite (**1,327 total tests** across Python + Node.js, with only 1 pre-existing opt-in browser test skipped).

| Suite | Runner Command | Post-Phase-1 Baseline | Post-Phase-2 Final | Delta |
|---|---|---:|---:|---|
| Backend (`backend/test_*.py`, 79 modules, excluding imperative `test_prisma.py` & `test_timbre.py`) | `.\.venv\Scripts\python.exe -m scripts.run_isolated_tests backend` | 934 tests, **17 failures, 2 errors**, 0 skipped | **934 tests, 0 failures, 0 errors, 0 skipped** | **-17 failures, -2 errors** |
| Services (`services/test_*.py`) | `.\.venv\Scripts\python.exe -m scripts.run_isolated_tests services` | 71 tests, 0 failures, 0 errors, 0 skipped | **71 tests, 0 failures, 0 errors, 0 skipped** | Clean |
| Frontend top-level (`frontend/test_*.py`) | `.\.venv\Scripts\python.exe -m scripts.run_isolated_tests frontend` | 246 tests, 0 failures, **14 errors**, 1 skipped | **246 tests, 0 failures, 0 errors, 1 skipped\*** | **-14 errors** |
| Frontend nested (`frontend/components/test_*.py`, `frontend/pages/test_*.py`) | `.\.venv\Scripts\python.exe -m scripts.run_isolated_tests frontend.components.test_conversation frontend.components.test_floating_assistant frontend.pages.test_investigations frontend.pages.test_transaction_risk` | 28 tests, 0 failures, 0 errors, 0 skipped | **28 tests, 0 failures, 0 errors, 0 skipped** | Clean |
| Voice Lifecycle JS (`frontend/test_voice_lifecycle.js`) | `node frontend/test_voice_lifecycle.js` | 48 tests, 48 passed, 0 failed | **48 tests, 48 passed, 0 failed, 0 skipped** | Clean |
| **Grand Total** | | **1,327 tests (17F / 16E / 1S)** | **1,327 tests (0F / 0E / 1S)** | **100% green** |

\* The single skipped test in `frontend` is the pre-existing opt-in headless browser check in `frontend/test_demo_processing_readability.py` (`@unittest.skipUnless(EDGE.exists() and os.environ.get('VAANISHIELD_RUN_BROWSER_TESTS') == '1', ...)`).

---

## 2. Step 1 — Post-Phase-1 Baseline Verification

- Confirmed **zero regressions** were introduced by Phase 1 security hardening:
  - All 7 new backend security regression tests in `backend/test_phase1_security_hardening.py` passed.
  - All 4 new frontend UI security tests in `frontend/test_phase1_security_ui.py` passed.
  - `backend/test_phase5_document_intelligence.py` passed.
- Confirmed all 19 backend failures/errors and all 14 frontend errors existed prior to Phase 1:
  - **Step 2 (Backend routing & formatting — 12 failures, 1 error):** `test_llm_integration` (2F, 1E), `test_loan_phase2a` (1F), `test_loan_phase2b` (1F), `test_phase3_refinements` (1F), `test_task2_multilingual_intelligence` (5F), `test_task2b_natural_voice_and_reports` (2F).
  - **Step 3 (Account opening & provisioning — 4 failures):** `test_account_opening` (1F), `test_account_correction` (1F — via imported `AccountOpeningTests`), `test_phase3_unified_agent` (1F — via imported `AccountOpeningTests`), `test_account_provisioning` (1F).
  - **Step 4 (Other backend — 1 failure, 1 error):** `test_post_demo_refinements` (1F), `test_task1_support_workflow` (1E).
  - **Step 5 (Frontend `AppTest` — 14 errors):** `test_loan_phase1_ui` (2E), `test_loan_phase2a_ui` (3E), `test_loan_phase2b_ui` (2E), `test_loan_phase3a_ui` (2E), `test_loan_phase3b_ui` (2E), `test_sign_out` (3E).

---

## 3. Root Causes & Minimal Targeted Fixes

### 3.1 Step 2 & Step 3 — Deterministic Security-Status Pre-Routing Boundary
- **File:** `services/account_management_assistant.py` (`_is_security_status_request`, lines 612–638)
- **Root Cause:** `AssistantOrchestrator._process_turn()` invokes `account_security_control_turn()` ahead of `card_assistant`, `account_application_assistant`, and `_llm_response()`. `_is_security_status_request()` matched any query containing `accounts?` or `cards?` with `status|frozen|blocked|locked` and failed to exclude account-opening/application/onboarding/KYC keywords:
  1. Intercepted `"What is the status of my savings account application?"` (`test_account_opening`, `test_account_correction`, `test_phase3_unified_agent`) as `get_security_status` instead of `get_account_application_status`.
  2. Intercepted general card-status queries (`"Is my debit card active or blocked?"`, `"What is my debit card status?"`) before the established owner-scoped `get_card_details` read pipeline (`test_llm_integration`), despite `services/card_assistant.py:63-65` explicitly reserving pure card-status reads for that pipeline.
- **Fix:**
  - Added `applications?|opening|onboarding|kyc` to the exclusion list so account-opening status checks flow cleanly to `account_application_assistant`.
  - Separated account-status vs. card-security verification rules:
    - Account security status checks (`Is my account frozen?`, `What is my account's current status?`, `Has my account freeze request been completed?`, `Is my account locked?`) remain deterministic.
    - Card security control stays focused on explicit block/freeze/lock request verification (`Has my debit card block request been completed?`) and strict lock/block state checks (`Is my card blocked?`, preserving full-card-number privacy guard), while letting general card `status` / `active` queries flow through the owner-scoped `get_card_details` pipeline.
- **Preservation Verified:** All tests in `backend/test_account_security_cancellation.py`, `backend/test_card_assistant.py`, `backend/test_llm_integration.py`, `backend/test_account_opening.py`, `backend/test_account_correction.py`, and `backend/test_phase3_unified_agent.py` pass.

### 3.2 Step 2 — Period vs. Category-Breakdown & Multilingual Spending Routing
- **File:** `services/assistant_service.py` (`_required_tools_for_question`, lines 2890–2970)
- **Root Cause:**
  1. Adding `or explicit_period is not None` to the `get_category_breakdown` bypass caused pure monthly category queries (`"Show my expenditure category-wise for October 2026..."` and Kannada `"ಕಳೆದ ತಿಂಗಳು ನಾನು ಯಾವ ವಿಭಾಗದಲ್ಲಿ..."`) to also request `get_monthly_transaction_summary`, breaking `test_phase3_refinements`.
  2. Adding `or explicit_period is not None` to the period condition caused code-mixed spending queries (`"ಈ month ನನ್ನ spending ಎಷ್ಟು ಆಯ್ತು?"`, `"Is month mera spending kitna hai?"`) to trigger `get_monthly_transaction_summary`, while the possessive regex at line 2954 lacked Kannada `ನನ್ನ` / Hindi `मेरा|मेरी`, breaking 4 tests in `test_task2_multilingual_intelligence`.
- **Fix:**
  - Replaced `explicit_period is not None` in the `get_monthly_transaction_summary` condition with `month_mentioned or past_month_mentioned or any(term in query for term in ("this month", "इस महीने", "ಈ ತಿಂಗಳು"))`.
  - Restricted adding `get_monthly_transaction_summary` alongside `get_category_breakdown` to queries that also explicitly ask for credits/income/received, transactions, or an overall spending/monthly summary/analysis (`"spending summary"`, `"analyse my spending"`, etc.).
  - Extended the possessive regex for `get_spending_summary` to include Kannada `ನನ್ನ` and Devanagari `मेरा|मेरी`.
- **Preservation Verified:** Both `backend/test_task2_multilingual_intelligence.py`, `backend/test_phase3_refinements.py`, `backend/test_financial_intelligence_remediation_phase1.py`, `backend/test_vaani_core_agent_readiness.py`, and `backend/test_vaani_critical_defect_remediation.py` pass 100%.

### 3.3 Step 2 — Missing Rule-Based Reply Formatters & Kannada Mixed-Script Defect
- **File:** `services/assistant_service.py` (`AssistantOrchestrator._format_reply`, lines 9387–9498)
- **Root Cause:**
  1. `loan_details`, `loan_repayment_schedule`, and `loan_payment_history` had no branches in `_format_reply()`, causing rule-based mode to return the generic fallback string (`"I can help with account balances..."`) despite rich formatters `_format_loan_details`, `_format_loan_repayment_schedule`, and `_format_loan_payment_history` already existing in the class. This broke `test_loan_phase2a`, `test_loan_phase2b`, and `test_task2b_natural_voice_and_reports`.
  2. `transaction_history` returned a bare count stub instead of delegating to `_format_transaction_report()`, breaking merchant/status/summary reporting in `test_task2b_natural_voice_and_reports`.
  3. `category_spending` returned a bare count stub AND contained a Devanagari typo (`खर्चದ`) inside the Kannada string, breaking both `test_task2_multilingual_intelligence` (pure Kannada script check) and `test_task2b_natural_voice_and_reports` (highest category name & amount).
- **Fix:**
  - Wired `transaction_history` to `_format_transaction_report(..., language=language)`.
  - Upgraded `category_spending` to render the top category and breakdown amounts in EN/KN/HI using pure Kannada (`ಖರ್ಚಿನ`) with zero Devanagari characters.
  - Wired `loan_details`, `loan_repayment_schedule`, and `loan_payment_history` to `_format_loan_details`, `_format_loan_repayment_schedule`, and `_format_loan_payment_history`.

### 3.4 Step 2 — Multi-Read Summary Formatter Zero-Count Guard
- **File:** `services/assistant_service.py` (`AssistantOrchestrator._format_multi_read_results`, lines 7607–7626)
- **Root Cause:** Line 7601 checked `if int(value.get("transaction_count") or 0) == 0:` even when `transaction_count` was omitted from a summary payload that contained non-zero `successful_credits` / `successful_debits` (`test_llm_integration.py:1331`), falsely emitting `INSUFFICIENT_DATA` and hiding `"Successful credits: ₹2,000.00"`.
- **Fix:** Trigger `INSUFFICIENT_DATA` only when `transaction_count` is explicitly present and zero AND no non-zero credit/debit totals exist. Preserves exact empty-month `INSUFFICIENT_DATA` behavior (`test_vaani_critical_defect_remediation.py:415-434`).

### 3.5 Step 3 — Provisioned Account Payload Contract Parity (`account_ref`)
- **File:** `services/account_application_service.py` (`_fulfillment`, lines 1042–1105; `provision_approved_application`, line 2387)
- **Root Cause:** `GET /api/v1/me/accounts` returns opaque `"account_ref": "VSA-..."` on every account, whereas `_fulfillment()` omitted `"account_ref"` from the `"account"` object returned by `/provision` and `/status`, failing strict contract equality in `test_account_provisioning.py:146`.
- **Fix:**
  - Persist the opaque `account_ref` atomically during provisioning via `ensure_account_public_refs(conn, int(profile["customer_id"]))`.
  - Join `account_public_refs` in `_fulfillment()` (ensuring a ref if absent on older rows) and include `"account_ref"` in the returned `"account"` dict.

### 3.6 Step 4 — Test Isolation, Live API Safety Guard, Offline Single-Tool Fallback, & Stale UI Mock
- **Files:**
  - `backend/test_financial_intelligence_final_validation.py` (lines 3–11, 138–150, 204–352)
  - `services/assistant_service.py` (`_llm_response`, lines 5934–5947)
  - `backend/test_task1_support_workflow.py` (`_DummyStreamlit.container`, line 77)
- **Root Causes & Fixes:**
  1. **Shared-DB pollution (`test_post_demo_refinements` failure `20500.0 != 24538.0`):** `test_financial_intelligence_final_validation.py` deleted and replaced `demo-arjun`'s transactions directly in the runner's shared `regression.sqlite3` without isolating `database.DB_PATH`. Fixed by isolating `FinancialIntelligenceFinalValidationTests` to its own `TemporaryDirectory` SQLite DB in `setUpClass`/`tearDownClass`. Valid financial math was **not** altered.
  2. **Unmocked live provider calls discovered during Step 4:** `test_financial_intelligence_final_validation.py` was invoking live Groq + Gnani Prisma + Gnani Timbre calls during ordinary backend runs (causing ~800s runtimes and Groq 429 retries). Guarded live calls behind explicit `VAANISHIELD_RUN_LIVE_VOICE_TESTS=1`; default offline execution exercises the full HTTP text + voice upload/STT/TTS/audio-fetch pipeline with `orchestrator.llm_provider=None` and mocked Gnani adapters (zero API credits consumed).
  3. **Real offline-mode crash discovered during Step 4 (`services/assistant_service.py:5934`):** When `self.llm_provider is None` and `_process_turn()` entered `_llm_response()` via `_multi_read_plan()`, a follow-up context narrowing `required_tools` to a single read-only tool caused `read_plan` to become empty and crashed at `self.llm_provider.generate(...)` with `AttributeError` (HTTP 503). Fixed by executing the single read-only tool via `read_plan` whenever `self.llm_provider is None` and the resolved tool(s) are in `_MULTI_READ_LABELS`.
  4. **Stale test mock (`test_task1_support_workflow` `TypeError`):** `_DummyStreamlit.container(self, border=True)` rejected `key=...` now passed by `frontend/components/conversation.py:1082`. Updated to `def container(self, *args, **kwargs):`.

### 3.7 Step 5 — Frontend `AppTest` Login Submit Button Selector
- **Files:**
  - `frontend/app.py` (line 228)
  - `frontend/test_loan_phase1_ui.py` (line 73)
  - `frontend/test_loan_phase2a_ui.py` (line 70)
  - `frontend/test_loan_phase2b_ui.py` (line 71)
  - `frontend/test_loan_phase3a_ui.py` (line 70)
  - `frontend/test_loan_phase3b_ui.py` (line 70)
  - `frontend/test_sign_out.py` (line 65)
- **Root Cause:** The approved sign-in screen updated the submit button label to the dynamic persona label `f"🔒  Sign In as {active_persona['first']}  →"`, breaking 14 `AppTest` cases that selected `b.label == "Sign In Securely"` (`StopIteration`).
- **Fix:** Added a stable widget key `key="signin_submit_button"` to `st.form_submit_button(...)` in `frontend/app.py` (zero visual or behavioral change to the approved sign-in screen) and updated the 6 UI test files to click `button(key="signin_submit_button")`, matching the existing `signin_email_field` / `signin_password_field` / `sidebar_sign_out` selector convention.

---

## 4. Files Modified in Phase 2

### Production Files (4)
1. `services/account_management_assistant.py` — Narrowed `_is_security_status_request()` to exclude account applications/onboarding/KYC and separate card security checks from general card-status reads.
2. `services/assistant_service.py` — Fixed `_required_tools_for_question()` period/category/multilingual routing, `_format_multi_read_results()` absent-count check, `_format_reply()` loan/transaction/category formatters (including Kannada `ಖರ್ಚಿನ` script fix), and offline single-tool read-plan guard in `_llm_response()`.
3. `services/account_application_service.py` — Persisted and returned opaque `"account_ref"` on provisioned accounts for contract parity with `/api/v1/me/accounts`.
4. `frontend/app.py` — Added stable `key="signin_submit_button"` to the sign-in form submit button while preserving its exact visual appearance and label.

### Test Files (8)
5. `backend/test_financial_intelligence_final_validation.py` — Isolated to its own disposable temp DB and defaulted to offline mocked voice/LLM execution unless `VAANISHIELD_RUN_LIVE_VOICE_TESTS=1`.
6. `backend/test_task1_support_workflow.py` — Updated `_DummyStreamlit.container` signature to accept `*args, **kwargs`.
7. `frontend/test_loan_phase1_ui.py` — Updated login selector to `key="signin_submit_button"`.
8. `frontend/test_loan_phase2a_ui.py` — Updated login selector to `key="signin_submit_button"`.
9. `frontend/test_loan_phase2b_ui.py` — Updated login selector to `key="signin_submit_button"`.
10. `frontend/test_loan_phase3a_ui.py` — Updated login selector to `key="signin_submit_button"`.
11. `frontend/test_loan_phase3b_ui.py` — Updated login selector to `key="signin_submit_button"`.
12. `frontend/test_sign_out.py` — Updated login selector to `key="signin_submit_button"`.

---

## 5. Verification Evidence & Phase 1 Preservation

- **All Phase 1 security hardening preserved and re-verified:**
  - `backend/test_phase1_security_hardening.py` (7/7 passing inside full backend run)
  - `frontend/test_phase1_security_ui.py` (4/4 passing inside full frontend run)
  - `backend/test_account_security_cancellation.py`, `backend/test_pending_action_confirmation.py`, `backend/test_auth.py`, `backend/test_provider_egress.py` all pass.
- **No live provider calls executed during final verification:** Zero Groq, Gemini, Gnani Prisma, or Gnani Timbre API calls made during final verification runs.
- **Database immutability confirmed:** `data/vaanishield.db` SHA-256 remains `C9A1ADD1D61DF49E85C91CF8E164D5997170D187A3163F98A4C882EDA465C38F`.
- **Log files generated by canonical isolated runner:**
  - `reports/isolated_backend_tests.txt` (`934 tests, 0 failures, 0 errors, 0 skipped`)
  - `reports/isolated_services_tests.txt` (`71 tests, 0 failures, 0 errors, 0 skipped`)
  - `reports/isolated_frontend_tests.txt` (`246 tests, 0 failures, 0 errors, 1 skipped`)
  - `reports/isolated_selected_tests.txt` (`28 tests, 0 failures, 0 errors, 0 skipped` for nested `frontend/components` + `frontend/pages`)

---

## 6. Remaining Non-Blocking Observations (For Phase 3 / Phase 4)

- `scripts/run_isolated_tests.py` currently globs only top-level `frontend/test_*.py` and does not automatically discover `frontend/components/test_*.py` or `frontend/pages/test_*.py` (those 28 tests must be passed explicitly until Phase 4 updates runner discovery).
- Streamlit emits deprecation warnings for `use_container_width` (to be addressed cleanly in Phase 3 UI modernization) and Starlette emits deprecation warnings for `HTTP_422_UNPROCESSABLE_ENTITY` / `TestClient` `timeout` kwarg (Phase 4 maintenance).
- Live voice end-to-end verification against Gnani Prisma V3 and Gnani Timbre V2.5 remains opt-in (`VAANISHIELD_RUN_LIVE_VOICE_TESTS=1`) and was intentionally **not** run in offline regression testing.

**Phase 2 Status:** COMPLETE. The repository now has a trustworthy, 100% green isolated regression baseline (**1,327 tests, 0 failures, 0 errors**) ready for review before proceeding to Phase 3.
