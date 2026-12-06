# VAANISHIELD 2.0 — LOAN MANAGEMENT
## Phase 2A Implementation Report: Repayment Schedule Engine and Persistent Repayment Ledger

## 1. Executive Summary

Phase 2A implements VaaniShield's reducing-balance repayment schedule calculation engine, persistent versioned schedule and installment ledger schema in SQLite, owner-scoped authenticated REST endpoints, read-only multilingual Vaani AI integration, and a modest `"View Repayment Schedule"` expander on the Streamlit Loans page.

All Phase 2A deliverables were implemented within strict Phase 2A boundaries:
- **No EMI payment execution**, account balance deductions, partial payments (`PARTIALLY_PAID`), loan closure, prepayment, or loan application workflows were added.
- **Workspace database `data/vaanishield.db` was never migrated, reset, or modified**; all schema verification ran against isolated temporary SQLite databases and a disposable copy of `data/vaanishield.db`.
- **Existing architecture preserved**: FastAPI, Streamlit, SQLite, Groq (`openai/gpt-oss-20b`), Gnani Prisma V3 STT, Gnani Timbre V2.5 TTS, and Gemini 2.5 Flash dormant/secondary.

---

## 2. Exact Files Modified and Created

### Created Files
- `services/loan_schedule_service.py` — Decimal-backed reducing-balance EMI schedule calculation engine, month-end/leap-year due-date helper, persistent schedule generation (`BEGIN IMMEDIATE` concurrency safety, idempotency, stale detection, `SUPERSEDED` versioning, paid-installment regeneration guard, `audit_logs` recording), schedule retrieval with `as_of_date` overdue classification, and paginated repayment ledger reads.
- `backend/test_loan_phase2a.py` — 9 focused backend tests covering financial calculations, date arithmetic, persistence/concurrency, stale detection, paid-installment 409 conflicts, security/404/401/pagination/no-internal-IDs, and Vaani AI multilingual routing/formatting.
- `frontend/test_loan_phase2a_ui.py` — 3 focused Streamlit `AppTest` UI tests covering schedule generation, persisted breakdown/table rendering, stale schedule regeneration, unavailable state handling, and absence of any Pay EMI button.
- `reports/loan_management_phase2a_implementation.md` — This implementation report.

### Modified Files
- `services/database.py` — Added `loan_repayment_schedules` and `loan_repayments` tables plus `idx_loan_schedules_one_active`, `idx_loan_schedules_loan_version`, `idx_loan_repayments_loan_due`, and `idx_loan_repayments_schedule` inside `initialize_database()`.
- `services/seed_data.py` — Updated `reset_synthetic_data` to delete `loan_repayments` and `loan_repayment_schedules` before `loan_public_refs` and `loans`.
- `backend/api_models.py` — Added `LoanRepaymentInstallment`, `LoanRepaymentScheduleSummary`, `LoanRepaymentSchedule`, `LoanRepaymentScheduleStateResponse`, `LoanScheduleGenerateRequest`, and `LoanRepaymentLedgerResponse`.
- `backend/customer_routes.py` — Added `GET /loans/{loan_ref}/repayment-schedule`, `POST /loans/{loan_ref}/repayment-schedule/generate`, and `GET /loans/{loan_ref}/repayments` under `/api/v1/me`.
- `services/agent_tools.py` — Registered and implemented read-only, owner-scoped `get_loan_repayment_schedule` tool returning projected schedule facts without internal numeric IDs.
- `services/assistant_service.py` — Registered `get_loan_repayment_schedule` across tool allowlists, `AgentToolFeatureHandler.TOOLS["banking"]`, `_required_tools_for_question`, `RuleBasedIntentRouter.RULES`, multi-read formatting, and `_format_loan_repayment_schedule` (English, Hindi, Kannada).
- `frontend/api_client.py` — Added `get_loan_repayment_schedule`, `generate_loan_repayment_schedule`, and `get_loan_repayments`.
- `frontend/app.py` — Added `"View Repayment Schedule"` expander on active loan cards with schedule status, monthly breakdown metrics, projected total interest, remaining principal after 5 EMIs, upcoming installments table, and Generate/Regenerate buttons (with no Pay EMI button).

---

## 3. Financial Calculation Engine (`services/loan_schedule_service.py`)

- **Exact Decimal Arithmetic**: All monetary and rate computations use `decimal.Decimal` with `ROUND_HALF_UP` (`QUANT_2 = Decimal("0.01")`) and zero `float` arithmetic.
- **Reducing-Balance Formula (`REDUCING_BALANCE_V1`)**:
  - Monthly rate `r = annual_interest_rate / Decimal("1200")`.
  - When `r > 0`, base EMI `= P * r * (1 + r)^n / ((1 + r)^n - 1)`, quantized to `0.01` via `ROUND_HALF_UP`.
  - When `annual_interest_rate == 0`, principal is divided evenly across `n` installments (`ROUND_HALF_UP`), with zero interest.
  - Final installment clears `closing_principal` to exact `"0.00"` by setting `principal_component = opening_principal` and `emi_amount = principal_component + interest_component`.
  - For every installment: `principal_component + interest_component == emi_amount`, `opening_principal - principal_component == closing_principal`, and `sum(principal_component) == principal_amount`.
- **Date Handling (`add_months_preserving_day`)**:
  - Preserves anchor day where valid and clamps to month-end otherwise (e.g., `2027-01-31` -> `2027-02-28` -> `2027-03-31` -> `2027-04-30`; `2024-01-31` -> `2024-02-29`; `2024-02-29` + 12 months -> `2025-02-28`, + 48 months -> `2028-02-29`).
- **Input Validation**: Rejects `bool`, non-positive principal, negative interest rate, non-positive tenure, invalid ISO dates, and non-`MONTHLY` frequencies with `LoanScheduleValidationError` (mapped to HTTP `422`).

---

## 4. Database Schema & Persistence Lifecycle

- **`loan_repayment_schedules`**: Stores `schedule_id`, opaque `schedule_ref` (`VSS-...`), `loan_id`, `schedule_version`, term snapshot (`principal_amount`, `interest_rate`, `monthly_emi`, `remaining_tenure_months`, `first_due_date`, `frequency`), `schedule_status` (`ACTIVE` | `SUPERSEDED`), `calculation_version`, `rounding_mode`, `inputs_fingerprint` (SHA-256 of loan terms), and `generated_at`. Enforces a single active schedule per loan via partial unique index `idx_loan_schedules_one_active`.
- **`loan_repayments`**: Stores `repayment_id`, opaque `repayment_ref` (`VSR-...`), `schedule_id`, `loan_id`, `installment_number`, `due_date`, `opening_principal`, `emi_amount`, `interest_component`, `principal_component`, `closing_principal`, `status` (`SCHEDULED` | `PAID` | `OVERDUE` | `WAIVED`), `paid_amount`, and `paid_at`. Enforces uniqueness per `(schedule_id, installment_number)`.
- **Concurrency & Versioning**:
  - `generate_loan_repayment_schedule` uses `BEGIN IMMEDIATE` so concurrent requests for the same loan converge idempotently on version 1 without duplicate active rows.
  - Changing underlying loan terms sets `is_stale = True` on read via `inputs_fingerprint` comparison.
  - Explicit regeneration (`regenerate=True`) marks the prior `ACTIVE` schedule `SUPERSEDED` and creates `schedule_version + 1` while preserving historical rows.
  - Regeneration is blocked with `LoanScheduleConflictError` (HTTP `409`) if any installment on the active schedule has `status = 'PAID'` or `paid_at IS NOT NULL`.
- **Overdue Classification**: Evaluated dynamically against `as_of_date` (defaulting to current UTC date) without mutating stored balances or marking installments `PAID`.
- **Audit Logging**: Records `LOAN_SCHEDULE_GENERATED` and `LOAN_SCHEDULE_REGENERATED` in `audit_logs` using opaque `loan_ref` and `schedule_ref`.

---

## 5. Authenticated REST APIs (`backend/customer_routes.py`)

Mounted under `/api/v1/me` (requires authenticated `CustomerPrincipal`):
- `GET /api/v1/me/loans/{loan_ref}/repayment-schedule?as_of_date=YYYY-MM-DD` -> `LoanRepaymentScheduleStateResponse` (`has_schedule`, `can_generate`, `unavailable_reason`, `schedule`).
- `POST /api/v1/me/loans/{loan_ref}/repayment-schedule/generate?as_of_date=YYYY-MM-DD` (body `{"regenerate": bool}`) -> `LoanRepaymentSchedule` (`409` if paid installments exist, `422` if loan terms invalid).
- `GET /api/v1/me/loans/{loan_ref}/repayments?limit=24&offset=0&as_of_date=YYYY-MM-DD` -> `LoanRepaymentLedgerResponse` (`total_items`, `limit`, `offset`, `items`).
- **Isolation & Privacy**: Foreign, unknown, and malformed `loan_ref` values all return indistinguishable `404 {"detail": "Loan not found."}`. Unauthenticated requests return `401`. Payloads expose only opaque `loan_ref`, `schedule_ref`, and `repayment_ref` — never `loan_id`, `schedule_id`, `repayment_id`, or `account_id`.

---

## 6. Vaani AI Integration (`services/agent_tools.py`, `services/assistant_service.py`)

- **Read-Only Tool**: `get_loan_repayment_schedule` is owner-scoped via `CustomerPrincipal`, returns upcoming projected installments and `remaining_principal_after_5_installments`, and strips all internal numeric IDs. Foreign `loan_ref` returns `{"loans": [], "error": "Loan not found."}`.
- **Routing & Guardrails**: Added to `AgentToolFeatureHandler.TOOLS["banking"]`, `RuleBasedIntentRouter.RULES`, and `_required_tools_for_question` (using word-boundary `\bpayments?\b` so `"repayment"` no longer triggers `get_recent_transactions`).
- **Multilingual Formatting**: `_format_loan_repayment_schedule` formats projected schedule summaries in English (`en-IN`), Hindi (`hi-IN`), and Kannada (`kn-IN`), explicitly marking figures as projected/estimated (`projected` / `अनुमानित` / `ಅಂದಾಜು`) rather than confirmed payments.

---

## 7. Frontend Loans Page Additions (`frontend/api_client.py`, `frontend/app.py`)

- Added `get_loan_repayment_schedule`, `generate_loan_repayment_schedule`, and `get_loan_repayments` to `VaaniShieldAPIClient`.
- Added `"View Repayment Schedule (<LOAN_TYPE> · <REF_SUFFIX>)"` expander to active loan cards in `frontend/app.py`:
  - **Not generated**: Displays generation readiness and `"Generate Repayment Schedule"` button (or `unavailable_reason` if loan terms are incomplete).
  - **Generated**: Displays projected disclaimer, monthly principal/interest breakdown, projected total interest, remaining principal after 5 EMIs, upcoming installments table, and `"Regenerate Schedule"` button when `is_stale` is true.
  - **No Pay EMI button**: Strictly read/projection-only in Phase 2A.

---

## 8. Tests Added and Exact Test Results

### New Backend Tests (`backend/test_loan_phase2a.py`)
Command: `.venv\Scripts\python.exe -m unittest backend.test_loan_phase2a -v`
- `Ran 9 tests in 1.573s — OK`
  - `test_standard_reducing_balance_reconciles_to_exact_zero`
  - `test_zero_interest_loan`
  - `test_small_large_and_single_month_tenure`
  - `test_month_end_and_leap_year_dates`
  - `test_invalid_inputs_rejected`
  - `test_schedule_lifecycle_idempotency_concurrency_and_regeneration`
  - `test_overdue_classification_and_paid_regeneration_conflict`
  - `test_api_security_pagination_and_no_internal_ids`
  - `test_vaani_ai_multilingual_schedule_queries_and_tool_isolation`

### New Frontend UI Tests (`frontend/test_loan_phase2a_ui.py`)
Command: `.venv\Scripts\python.exe -m unittest frontend.test_loan_phase2a_ui -v`
- `Ran 3 tests in 6.896s — OK`
  - `test_generate_and_view_repayment_schedule_and_no_pay_emi`
  - `test_stale_schedule_warning_and_regenerate_button`
  - `test_unavailable_schedule_state_handled_cleanly`

---

## 9. Existing Regression Test Results

### Backend Regression Suite
Command: `.venv\Scripts\python.exe -m unittest backend.test_loan_phase1 backend.test_loan_phase2a backend.test_customer_routes backend.test_legacy_customer_routes backend.test_assistant_service backend.test_card_operations backend.test_task2_multilingual_intelligence backend.test_task2b_natural_voice_and_reports`
- `Ran 80 tests in 27.208s — OK`

### Frontend Regression Suite
Command: `.venv\Scripts\python.exe -m unittest frontend.test_loan_phase1_ui frontend.test_loan_phase2a_ui frontend.test_api_client frontend.test_sign_out frontend.test_continuous_voice_and_axis_ui frontend.test_responsive_copilot_layout`
- `Ran 48 tests in 63.831s — OK`

---

## 10. Disposable Database Copy Migration Verification

Verified by copying `data/vaanishield.db` to a temporary file (`tempfile.TemporaryDirectory()`) and calling `database.initialize_database()` twice against the copy:
- Output: `OK: tables_present=True loans_before=4 loans_after=4`
- Confirmed `loan_repayment_schedules` and `loan_repayments` were created idempotently while all 4 existing `loans` rows remained intact.

---

## 11. Workspace Database Non-Modification Confirmation

Verified directly against `data/vaanishield.db`:
- `vaanishield.db untouched check: {'loan_public_refs': False, 'loan_repayment_schedules': False, 'loan_repayments': False}`

---

## 12. Remaining Limitations (Deferred to Phase 2B / Phase 3)

- EMI payment execution, account balance deductions, and transaction ledger entries for loan repayments.
- Partial installment payments (`PARTIALLY_PAID`), advance/prepayment recalculation, and loan closure transitions.
- Separate pre-existing `calculate_emi` multi-read defect in `services/assistant_service.py` (untouched per scope).

---

## 13. Manual Verification Instructions (Disposable Database Copy)

```powershell
# 1. Copy workspace DB to a disposable temp path and run initialize_database() twice
.venv\Scripts\python.exe -c "import os, shutil, sqlite3, tempfile; from unittest.mock import patch; from services import database; tmp = tempfile.TemporaryDirectory(); dst = os.path.join(tmp.name, 'copy.db'); shutil.copy2('data/vaanishield.db', dst); p = patch.object(database, 'DB_PATH', dst); p.start(); database.initialize_database(); database.initialize_database(); p.stop(); c = sqlite3.connect(dst); print([r[0] for r in c.execute('SELECT name FROM sqlite_master WHERE type=?', ('table',)).fetchall()]); c.close(); tmp.cleanup()"
```

---

## 14. Final Git Status Summary

`git status --short` confirms all pre-existing modified/untracked files were preserved, no `git reset`/`git clean`/`git checkout`/`git commit`/`git push` was run, and Phase 2A changes are isolated to the files listed in Section 2.

---

## 15. Sign-Off Readiness

Phase 2A is complete and verified across all backend, API, assistant, UI, and disposable-migration checks. Ready for review prior to Phase 2B.

