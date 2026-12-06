# VaaniShield — Payments Phase 2: Multichannel Fraud Intelligence & Investigation

## 1. Architecture & Design Decisions

Payments Phase 2 adds deterministic multichannel payment fraud intelligence, controlled synthetic scenario simulation, explainable risk scoring, cross-transaction anomaly correlation, chronological investigation timelines, Vaani AI investigation routing, and an enhanced Transactions explorer UI.

Key design decisions:
- **Fraud Intelligence Only (No Payment Execution)**: All Phase 2 services, API endpoints, assistant tools, and UI controls are strictly read-only on customer balances and never initiate, settle, reverse, freeze, or block payments, nor contact banks, payment networks, or beneficiaries.
- **Strict Separation of Legacy vs. Synthetic Metadata**: Existing `transactions` rows are never backfilled or heuristically classified from descriptions. Absent `transaction_payment_metadata` rows resolve to `payment_method = "UNKNOWN"` and `metadata_source = "LEGACY_ABSENT"`.
- **Opaque External Identifiers**: All API responses, investigation timelines, assistant tool outputs, and UI views expose only opaque `TR-` public references (`transaction_ref`), never internal integer `transaction_id` or `account_id` primary keys.
- **Deterministic Financial Math**: All monetary totals and ratios use `decimal.Decimal` (`ROUND_HALF_UP`).
- **Owner-Scoped Read-Only Queries**: Investigation queries open SQLite connections with `PRAGMA query_only = ON` and filter every query by `c.customer_key = ?`.
- **Provider & Auth Preservation**: Preserves FastAPI, Streamlit, SQLite, Groq (`openai/gpt-oss-20b`), Gnani Prisma V3 STT, Gnani Timbre V2.5 TTS, and dormant Gemini 2.5 Flash.

---

## 2. Schema Changes

Added backward-compatible table creation in `services/database.py` (`initialize_database()`):

```sql
CREATE TABLE IF NOT EXISTS transaction_payment_metadata (
    metadata_id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id INTEGER NOT NULL UNIQUE,
    payment_method TEXT NOT NULL DEFAULT 'UNKNOWN',
    is_synthetic INTEGER NOT NULL DEFAULT 0,
    synthetic_scenario TEXT,
    synthetic_network_ref TEXT,
    synthetic_beneficiary TEXT,
    metadata_source TEXT NOT NULL DEFAULT 'LEGACY_ABSENT',
    created_at TEXT NOT NULL,
    FOREIGN KEY (transaction_id) REFERENCES transactions(transaction_id)
);
```

- Existing `transactions` rows are untouched.
- Synthetic rows carry `is_synthetic = 1`, `metadata_source = 'SYNTHETIC_SCENARIO'`, `synthetic_network_ref = 'SIMULATED-...'`, and `TR-...` public refs in `transaction_public_refs`.

---

## 3. Synthetic Scenario Definitions

Implemented in `services/payment_fraud_scenarios.py` (`SCENARIO_CATALOG`, `seed_synthetic_payment_scenarios`) for disposable/isolated test databases:

| Scenario Key | Description |
|---|---|
| `RAPID_UPI_VELOCITY` | Five rapid UPI debits within 2 minutes. |
| `REPEATED_SUSPICIOUS_BENEFICIARY` | Repeated UPI transfers to one synthetic beneficiary within 25 minutes. |
| `DUPLICATE_PAYMENT_LOOKALIKE` | Two identical-amount debits to the same merchant within 10 minutes. |
| `UNUSUAL_HIGH_AMOUNT` | Single high-value IMPS debit far above historical median. |
| `RAPID_IMPS_BURST` | Three IMPS transfers within 12 minutes. |
| `UNUSUAL_NEFT_BENEFICIARY` | Large NEFT debit to a newly seen synthetic beneficiary. |
| `MULTI_RAIL_COMBINATION` | Combined UPI, IMPS, and NEFT debits within 22 minutes. |
| `LARGE_DEBIT_THEN_SPLITS` | Large debit followed within 18 minutes by three smaller split transfers. |
| `LEGITIMATE_LOOKALIKE_GROCERY` | Normal lookalike: routine BigBasket UPI purchases on separate days and NEFT salary credit. |
| `UNKNOWN_METADATA_RECORD` | Legacy-style record with no payment metadata row (must remain `UNKNOWN`). |

---

## 4. Detection Rules & Scoring

Implemented in `services/payment_fraud_engine.py` (`PaymentSnapshot`, `FraudIndicator`, `FraudAssessment`, `analyze_payment_fraud`):

- Reuses `services.transaction_risk_engine.analyze_transaction_risk` on timestamp-awareness-compatible history snapshots to avoid naive/aware `datetime` comparison errors.
- Evaluates deterministic multichannel rules:
  - **Velocity**: `RAPID_UPI_VELOCITY`, `RAPID_IMPS_VELOCITY`
  - **Amount Deviation**: Unusual debit magnitude relative to customer historical median
  - **Duplicate Lookalike**: Identical-amount debits to the same merchant/beneficiary within a short window
  - **Beneficiary Repetition / Novelty**: Repeated transfers to one synthetic beneficiary or large NEFT transfer to a newly seen beneficiary
  - **Cross-Rail & Split Sequences**: `MULTI_RAIL_COMBINATION` (UPI + IMPS + NEFT burst) and `LARGE_DEBIT_THEN_SPLITS`
- **Legitimate Lookalike Protection**: Routine multi-day purchases and salary credits remain `LOW` / non-suspicious.
- **Explicit Uncertainty**: `is_confirmed_fraud` is always `False`; outputs report deterministic risk indicators only.

---

## 5. Investigation Workflow & API Routes

Implemented in `services/payment_investigation_service.py` and `backend/payment_intelligence_routes.py` (registered in `backend/main.py`):

- **Service Functions** (`services/payment_investigation_service.py`):
  - `list_payment_transactions(principal, payment_method=..., suspicious_only=..., beneficiary=...)`
  - `assess_payment_transaction(principal, transaction_ref)`
  - `investigate_payment_transaction(principal, transaction_ref)`
  - `investigate_portfolio_activity(principal, payment_method=..., focus=...)`
  - Chronological timeline ordering, explicit separation of `observed_facts`, `inferred_patterns`, and `unknown_information`, and mandatory non-contact/non-execution disclosures.
- **Authenticated Owner-Scoped API Routes** (`/api/v1/me/payments/...`):
  - `GET /api/v1/me/payments/transactions`
  - `GET /api/v1/me/payments/transactions/{transaction_ref}/assess`
  - `GET /api/v1/me/payments/transactions/{transaction_ref}/related`
  - `GET /api/v1/me/payments/transactions/{transaction_ref}/investigation`
  - `GET /api/v1/me/payments/investigations/portfolio`

---

## 6. Assistant Integration

- **`services/agent_tools.py`**: Registered read-only tools `investigate_payment_transaction` and `investigate_payment_activity` in `TOOL_DEFINITIONS` and `execute_tool`.
- **`services/payment_intelligence_assistant.py`**: Added `payment_fraud_turn` with targeted English, Hindi, and Kannada investigation triggers and explicit exclusions for scam/loan/card/support/category-breakdown queries so existing workflows are preserved.
- **`services/assistant_service.py`**: Wired `payment_fraud_turn` into `_process_turn`, guarded by `not has_attachments and not _has_scam_intent(input_text)`.

---

## 7. Frontend Integration

- **`frontend/api_client.py`**: Added Phase 2 client methods for listing payment transactions, assessing a transaction, fetching related transactions, fetching a transaction investigation, and running portfolio payment investigations.
- **`frontend/components/transaction_explorer.py`**: Enhanced `render_transaction_explorer` with payment method filter, suspicious-only toggle, synthetic vs. `UNKNOWN` rail badges, risk severity/score display, indicators, related transaction refs, and chronological investigation timeline (preserving `Mock()` compatibility for Phase 1 frontend tests).

---

## 8. Test Results

All Python database tests were executed exclusively via the centralized isolated test runner (`.venv\Scripts\python.exe -m scripts.run_isolated_tests`):

| Suite / Command | Result | Log |
|---|---|---|
| `backend.test_payment_intelligence_phase2 backend.test_task1_support_workflow backend.test_conversational_support_assistant backend.test_customer_support_assistant backend.test_demo_reliability backend.test_phase3_refinements backend.test_phase4_voice_support backend.test_task1_regressions` | **82 tests, 0 failures, 0 errors, 0 skipped** | `reports/isolated_selected_tests.txt` |
| `services` (`run_isolated_tests services`) | **71 tests, 0 failures, 0 errors, 0 skipped** | `reports/isolated_services_tests.txt` |
| `backend` (`run_isolated_tests backend`) | **761 tests, 1 failure, 0 errors, 0 skipped** | `reports/isolated_backend_tests.txt` |
| `frontend` (`run_isolated_tests frontend`) | **240 tests, 0 failures, 0 errors, 1 skipped** | `reports/isolated_frontend_tests.txt` |
| `node frontend/test_voice_lifecycle.js` | **48 tests, 48 passed, 0 failed, 0 skipped** | (direct node output) |

*Note on `frontend` and `node` runs*: `frontend` (`240 tests, 0 failures, 0 errors, 1 skipped`) and `node frontend/test_voice_lifecycle.js` (`48/48`) ran after all frontend edits (`frontend/api_client.py`, `frontend/components/transaction_explorer.py`, `frontend/test_payment_intelligence_phase2.py`); the subsequent edits only touched `services/payment_intelligence_assistant.py`, `services/assistant_service.py`, and `backend/test_payment_intelligence_phase2.py`, after which `selected` (82/82), `services` (71/71), and `backend` (761 tests, 1 pre-existing failure) all ran.

---

## 9. Remaining Failures & Limitations

- **Pre-existing `backend` failure (1)**: `test_full_password_authenticated_api_workflow_and_account_listing` in `backend.test_account_provisioning` failed on a pre-existing `account_ref` field difference in account provisioning (unrelated to Payments Phase 2).
- **Pre-existing `frontend` skip (1)**: 1 pre-existing skipped test in the `frontend` suite.
- **Multilingual assistant test coverage**: `backend/test_payment_intelligence_phase2.py` directly tested English fraud-investigation prompts. Hindi and Kannada trigger patterns and response prefixes are implemented in `services/payment_intelligence_assistant.py`, and Hindi/Kannada support-workflow regression tests passed in the 82-test regression batch, but dedicated Hindi/Kannada fraud-investigation prompts were not separately asserted in `test_payment_intelligence_phase2.py`.

---

## 10. Workspace Database Preservation Evidence

`data/vaanishield.db` was never modified, reseeded, or migrated:
- **Size**: `3715072` bytes
- **SHA-256 (before and after all work & tests)**: `1ba4bbf86dd27a596215ef6a994a505b007b1b335221d92bb981095575f89d26`

---

## 11. Phase 2 Changed & Created Files

**Created**:
- `services/payment_fraud_scenarios.py`
- `services/payment_fraud_engine.py`
- `services/payment_investigation_service.py`
- `services/payment_intelligence_assistant.py`
- `backend/payment_intelligence_routes.py`
- `backend/test_payment_intelligence_phase2.py`
- `frontend/test_payment_intelligence_phase2.py`
- `reports/payments_transaction_intelligence_phase2_implementation.md`

**Modified (Phase 2 scope)**:
- `services/database.py`
- `services/agent_tools.py`
- `services/assistant_service.py`
- `backend/main.py`
- `frontend/api_client.py`
- `frontend/components/transaction_explorer.py`

*(All pre-existing modified and untracked workspace files were preserved untouched.)*

---

## 12. Manual Verification Steps

1. Start the backend and Streamlit frontend using the existing local launch workflow.
2. Sign in as a customer and open the **Transactions** tab to verify payment-method filtering, suspicious-only toggling, `UNKNOWN` metadata labeling on legacy records, and investigation timeline rendering.
3. Ask Vaani AI an investigation query (e.g., `"Show me all suspicious payment activity."` or `"Are there duplicate-looking payments?"`) and verify deterministic risk-indicator output with explicit non-contact and non-execution disclosures.

