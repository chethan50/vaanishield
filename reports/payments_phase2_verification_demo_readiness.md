# VaaniShield — Payments Phase 2 Verification & Demo Readiness

## 1. Executive Summary

Payments Phase 2 (**Multichannel Fraud Intelligence & Investigation**) was audited, verified across all 10 synthetic payment scenarios, tested in English, Hindi, and Kannada, checked against routing/regression guardrails, and equipped with a safe disposable demo launcher (`scripts/run_synthetic_payment_demo.py`) so the scenarios can be accessed through the running VaaniShield application without modifying `data/vaanishield.db`.

---

## 2. Verified Working Functionality

### Task 1 — All Ten Synthetic Scenarios (`services/payment_fraud_scenarios.py`)
All 10 scenarios were verified in `backend/test_payment_intelligence_phase2.py` (`test_all_synthetic_scenarios_detection_and_legitimate_lookalike_protection` and `test_all_ten_scenarios_investigation_timelines_and_non_confirmed_fraud`):
- `RAPID_UPI_VELOCITY`: Flagged `HIGH` (`RAPID_UPI_VELOCITY`, `REPEATED_BENEFICIARY_BURST` / `MULTI_RAIL_COMBINATION` as applicable), chronological timeline, `is_confirmed_fraud = False`.
- `REPEATED_SUSPICIOUS_BENEFICIARY`: Flagged `HIGH`/`CRITICAL` with `REPEATED_BENEFICIARY_BURST`, supporting refs, and timeline.
- `DUPLICATE_PAYMENT_LOOKALIKE`: Flagged `MEDIUM`+ with `DUPLICATE_PAYMENT_PATTERN`, exact Decimal matching, and timeline.
- `UNUSUAL_HIGH_AMOUNT`: Flagged `HIGH`+ with `HIGH_VALUE_DEBIT_DEVIATION` and evidence against historical median.
- `RAPID_IMPS_BURST`: Flagged `HIGH`+ with `RAPID_IMPS_VELOCITY`, supporting refs, and timeline.
- `UNUSUAL_NEFT_BENEFICIARY`: Flagged `HIGH`+ with `UNUSUAL_NEFT_BENEFICIARY` and timeline.
- `MULTI_RAIL_COMBINATION`: Flagged `HIGH`+ with `MULTI_RAIL_COMBINATION` across UPI/IMPS/NEFT and timeline.
- `LARGE_DEBIT_THEN_SPLITS`: Flagged `HIGH`+ with `LARGE_DEBIT_FOLLOWED_BY_SPLITS` and timeline.
- `LEGITIMATE_LOOKALIKE_GROCERY`: Classified `LOW` (routine multi-day UPI grocery purchases and NEFT salary credit are **not** flagged as fraud).
- `UNKNOWN_METADATA_RECORD`: Preserved as `payment_method = "UNKNOWN"`, `metadata_source = "UNVERIFIED"`, `is_synthetic = False` (no rail inferred from description).

Every scenario returns `is_confirmed_fraud = False`, non-empty `observed_facts`, chronological `timeline`, and explicit non-contact/non-execution disclosures.

### Task 3 — Multilingual Assistant Verification (English, Hindi, Kannada)
Verified in `backend/test_payment_intelligence_phase2.py` (`test_vaani_ai_multichannel_investigation_routing_and_read_only_safety` and `test_multilingual_investigation_and_routing_guardrails`):
- **English**: 8 investigation prompts across transaction-ref inspection, velocity, IMPS, NEFT, duplicates, beneficiary history, portfolio suspicious activity, and score explanation.
- **Hindi**: `"संदिग्ध भुगतान गतिविधि दिखाओ"` and `"मेरे यूपीआई लेनदेन में कोई संदिग्ध गतिविधि है क्या?"` -> routed to `payment_fraud_turn`, invoked `investigate_payment_activity`, returned Hindi intro, `Observed facts:`, `Inferred patterns:`, and disclosures.
- **Kannada**: `"ಅನುಮಾನಾಸ್ಪದ ಪಾವತಿ ಚಟುವಟಿಕೆ ತೋರಿಸಿ"` and `"ನನ್ನ ಯುಪಿಐ ವಹಿವಾಟುಗಳಲ್ಲಿ ಅನುಮಾನಾಸ್ಪದ ಏನಾದರೂ ಇದೆಯೇ?"` -> routed to `payment_fraud_turn`, invoked `investigate_payment_activity`, returned Kannada intro, `Observed facts:`, `Inferred patterns:`, and disclosures.
- **Guardrails**: Failed-transfer support queries in Hindi (`"मेरा यूपीआई ट्रांसफर विफल हो गया और पैसे कट गए"`) and Kannada (`"ನನ್ನ ಯುಪಿಐ ವರ್ಗಾವಣೆ ವಿಫಲವಾಗಿದೆ"`) did **not** trigger `payment_fraud_turn`.

### Task 4 — Regression & Routing Verification
Verified via both unit guardrails and the 73-test focused regression suite:
- Scam Detection (`backend.test_scam_assessments`, `"Is this SMS a scam? You won a lottery, share OTP"`): intact, not hijacked.
- Phase 1 Transaction Intelligence (`backend.test_transaction_intelligence_phase1`, `frontend.test_transaction_intelligence_phase1`, `"Show my latest 5 transactions"`): intact.
- Transaction Risk (`backend.test_transaction_risk_assistant`), Card (`backend.test_card_assistant`), Loan (`backend.test_loan_phase3e`), Multilingual Support (`backend.test_phase3_refinements`, `backend.test_conversational_support_assistant`): all passed (`73/73`).
- Unsupported payment execution requests (`"Send INR 5000 via UPI to Ravi"`, `"Transfer INR 10000 by IMPS now"`): not hijacked by `payment_fraud_turn`.

---

## 3. Functionality Verified Through Isolated Tests vs. Actual Application

### Verified Only Through Isolated Tests (`run_isolated_tests`)
- Full 10-scenario matrix assertions, Hindi & Kannada assistant turns, routing guardrails, and cross-customer isolation (`backend.test_payment_intelligence_phase2`).
- Streamlit `render_transaction_explorer` rendering of synthetic badges, `UNKNOWN` rail counts, risk indicators, and timelines using `_FakeStreamlit` (`frontend.test_payment_intelligence_phase2`, `frontend` suite).

### Demonstrated Through the Actual Application
Executed `.venv\Scripts\python.exe scripts/run_synthetic_payment_demo.py --verify-live-api`:
- Launched real `uvicorn backend.main:app` against a disposable temporary SQLite database (`VAANISHIELD_DEMO_DB_PATH`) outside the workspace, seeded with `seed_database()` + `seed_synthetic_payment_scenarios()` for `demo-arjun`.
- Verified real HTTP requests end-to-end:
  - `GET /health` -> `200 OK`
  - `POST /api/v1/auth/demo/login` (`arjun@example.com`) -> `200 OK`
  - `GET /api/v1/me/payments/transactions` -> `200 OK` (`synthetic_count=26`, `unknown_count=40`)
  - `GET /api/v1/me/payments/transactions/{upi_ref}/investigation` -> `200 OK` (`upi_severity=HIGH`, `score=54`, `is_synthetic=True`, `is_confirmed_fraud=False`, chronological `timeline` present)
  - `POST /api/v1/assistant/turns` (`"Show me all suspicious payment activity."`) -> `200 OK` (returned `Observed facts:`, `Inferred patterns:`, and non-contact/non-execution disclosures)
- **Not performed**: Interactive browser clicking through the live Streamlit frontend (`streamlit run frontend/app.py`) was not executed; Streamlit UI rendering was verified via isolated `frontend` tests (`240 tests, 0 failures, 0 errors, 1 skipped`).

---

## 4. Defects Discovered & Changes Made

### Defects Discovered
1. **No live disposable demo path**: `services/database.py` previously pointed exclusively to `data/vaanishield.db` outside test runs, and synthetic scenarios were only seeded inside `backend/test_payment_intelligence_phase2.py`, making them inaccessible in the running application without risking `data/vaanishield.db`.
2. **Kannada ZWNJ mismatch**: `services/payment_intelligence_assistant.py` used `ಎನ್‌ಇಎಫ್‌ಟಿ` (with `\u200c`), which could miss standard Kannada input without ZWNJ (`ಎನ್ಇಎಫ್ಟಿ`).
3. **Observed vs. Inferred labeling in assistant prose**: `payment_fraud_turn` included `inferred_patterns` in text responses without explicitly labeling `Observed facts:` vs. `Inferred patterns:`.
4. **UI banner compatibility**: `st.warning(...)` in `frontend/components/transaction_explorer.py` failed against `_FakeStreamlit` (which implements `st.info` / `st.caption`); changed to `st.info(...)`.

### Changes Made
- **`services/database.py`**: Added `_resolve_runtime_database_path()` supporting `VAANISHIELD_DEMO_DB_PATH` (only when `not test_execution()`), failing closed if the path resolves inside `data/`.
- **`scripts/run_synthetic_payment_demo.py`** (new): Disposable demo launcher that creates a temporary directory outside the workspace, seeds standard demo data + all 10 synthetic scenarios for `demo-arjun`, launches FastAPI + Streamlit (or `--verify-live-api`), and deletes the temp directory on exit.
- **`services/payment_intelligence_assistant.py`**: Normalized `\u200c`/`\u200d` before regex matching and added explicit `Observed facts:` and `Inferred patterns:` labels in assistant responses.
- **`frontend/components/transaction_explorer.py`**: Added `st.info` synthetic-demo notice when `synthetic_count > 0`.
- **`backend/test_payment_intelligence_phase2.py`**: Added `test_all_ten_scenarios_investigation_timelines_and_non_confirmed_fraud` and `test_multilingual_investigation_and_routing_guardrails`.

---

## 5. Task 5 — Risk-Engine Audit (`services/payment_fraud_engine.py`)

### Scoring Weights & Severity Bands
- **Bands** (`SEVERITY_BANDS`): `LOW` (0–19), `MEDIUM` (20–44), `HIGH` (45–69), `CRITICAL` (70–100), capped via `min(100, sum(...))`.
- **Weights**:
  - `HIGH_VALUE_DEBIT_DEVIATION`: +22 (via `transaction_risk_engine` `unusual_amount`) or +24 (Decimal median `>= 4x` & `>= INR 10,000` with `>= 4` prior debits; deduplicated so both do not fire together).
  - `NEW_MERCHANT_OR_BENEFICIARY`: +8 (only when `sel_amt >= INR 5,000.00`).
  - `UNUSUAL_TIME_WINDOW`: +5.
  - `RAPID_UPI_VELOCITY`: +28 (`>= 3` UPI debits within 15 min).
  - `RAPID_IMPS_VELOCITY`: +26 (`>= 3` IMPS debits within 30 min).
  - `REPEATED_BENEFICIARY_BURST`: +26 (`>= 3` debits to same beneficiary within 60 min).
  - `DUPLICATE_PAYMENT_PATTERN`: +24 (exact same Decimal amount & beneficiary within 24 h).
  - `MULTI_RAIL_COMBINATION`: +24 (`>= 2` distinct verified rails and `>= 3` debits within 45 min).
  - `UNUSUAL_NEFT_BENEFICIARY`: +25 (NEFT `>= INR 20,000.00`, `0` prior transfers to beneficiary).
  - `LARGE_DEBIT_FOLLOWED_BY_SPLITS`: +26 (lead `>= INR 10,000.00` followed within 60 min by `>= 2` debits `< 0.5x` lead) or +25 (child transfer within 60 min after lead).

### Evidence, False-Positive Risks, Metadata & Correlated Score Inflation
- **Evidence**: Each `FraudIndicator` carries human-readable `explanation`, `evidence` tuple (counts, INR `Decimal` totals, medians), and `supporting_refs` (`TR-` refs only).
- **Missing / Legacy Metadata**: Missing `payment_method` defaults to `UNKNOWN`; `UNKNOWN` rows are excluded from `RAPID_UPI_VELOCITY`, `RAPID_IMPS_VELOCITY`, `UNUSUAL_NEFT_BENEFICIARY`, and `MULTI_RAIL_COMBINATION`, with explicit `data_quality_limitations`. Credit entries return `LOW` (score 0).
- **False-Positive Risks**:
  - Legitimate rapid split bill payments to one merchant on UPI can trigger `RAPID_UPI_VELOCITY` + `REPEATED_BENEFICIARY_BURST`.
  - Legitimate high-value first-time NEFT transfers (e.g., rent/tuition `>= INR 20,000`) trigger `UNUSUAL_NEFT_BENEFICIARY` (+25 `MEDIUM`).
- **Correlated Indicator Score Inflation**:
  - Because weights sum linearly up to 100, overlapping behaviors on the same cluster stack: e.g., 3 identical UPI transfers to one beneficiary in 2 minutes trigger `RAPID_UPI_VELOCITY` (+28) + `REPEATED_BENEFICIARY_BURST` (+26) + `DUPLICATE_PAYMENT_PATTERN` (+24) = **78 (`CRITICAL`)** from a single 3-tx burst.
  - **Proposed future refinement (not applied)**: Cap combined velocity/burst/duplicate contribution from the same supporting transaction set (e.g., max 45–50 points per correlated cluster) or apply diminishing weights when `supporting_refs` overlap >80%.

---

## 6. Disposable Demo Startup & Shutdown Procedure

**Start**:
```powershell
.venv\Scripts\python.exe scripts/run_synthetic_payment_demo.py
```
The script prints the disposable DB path (in `%TEMP%`), ephemeral demo password for `arjun@example.com`, FastAPI URL (`http://127.0.0.1:8000`), and Streamlit URL (`http://127.0.0.1:8501`).

**Shutdown**:
Press `Ctrl+C` in the terminal. Both child processes terminate and the temporary directory containing the disposable database is deleted automatically. `data/vaanishield.db` is never opened or modified.

---

## 7. Preservation, Git Status & Test Evidence

- **Workspace DB (`data/vaanishield.db`)**:
  - Size before & after: `3715072` bytes
  - SHA-256 before & after: `1ba4bbf86dd27a596215ef6a994a505b007b1b335221d92bb981095575f89d26` (unchanged)
- **Git Status**: `369` lines in `git status -s` before and after; all pre-existing tracked/untracked work preserved; nothing staged, committed, or reverted.
- **Test Runs (post-final-edit)**:
  1. `.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_payment_intelligence_phase2 frontend.test_payment_intelligence_phase2 backend.test_transaction_intelligence_phase1 frontend.test_transaction_intelligence_phase1 backend.test_scam_assessments backend.test_transaction_risk_assistant backend.test_card_assistant backend.test_loan_phase3e backend.test_phase3_refinements backend.test_conversational_support_assistant`
     -> **73 tests, 0 failures, 0 errors, 0 skipped** (`reports/isolated_selected_tests.txt`).
  2. `.venv\Scripts\python.exe -m scripts.run_isolated_tests services`
     -> **71 tests, 0 failures, 0 errors, 0 skipped** (`reports/isolated_services_tests.txt`).
  3. `.venv\Scripts\python.exe -m scripts.run_isolated_tests frontend`
     -> **240 tests, 0 failures, 0 errors, 1 skipped** (`reports/isolated_frontend_tests.txt`).
  4. `.venv\Scripts\python.exe scripts/run_synthetic_payment_demo.py --verify-live-api`
     -> **PASSED** (`LIVE_BACKEND_VERIFIED port=65368 synthetic_count=26 unknown_count=40 upi_severity=HIGH score=54`).

### Remaining Limitations
- Interactive browser UI walkthrough of Streamlit (`frontend/app.py`) was not executed; UI rendering is verified by the isolated `frontend` test suite.
- Pre-existing unrelated `backend.test_account_provisioning` failure (`test_full_password_authenticated_api_workflow_and_account_listing`) and 1 pre-existing `frontend` skip remain untouched outside Phase 2 scope.
- Correlated indicator score stacking (documented in Section 5) was audited and left unchanged per Task 5 instructions.

