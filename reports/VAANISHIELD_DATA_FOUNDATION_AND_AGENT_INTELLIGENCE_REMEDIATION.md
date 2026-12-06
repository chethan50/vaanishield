# VaaniShield — Data Foundation and Agent Intelligence Remediation Report

**Date:** 2026-11-27  
**Scope:** Data foundation, time-aware financial intelligence, multi-intent orchestration, independent scam detection, multi-step UPI investigation, support-ticket lifecycle hardening, and English/Hindi/Kannada multilingual parity.  
**Exclusions Enforced:** No Phase 1 Unified Agentic Workflow Engine, no new-card application workflow, no `.env` edits, no live external provider calls, no Git mutations, and zero modification of the original workspace database `data/vaanishield.db`.

---

## 1. Initial Database Audit (Read-Only)

Baseline integrity hashes captured prior to any code or test execution:
- **`data/vaanishield.db` SHA-256:** `5122B10FCB2B929E388890ED83624C131E66D9F860770090073A68CFB022F020`
- **`.env` SHA-256:** `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2`

### Observed Table Counts & Key Records (`data/vaanishield.db`)
- **Customers (`3`) & Accounts (`3`, all `SAVINGS`):**
  - `customer_id=4`, `demo-arjun` (Arjun Sharma), `account_id=4`, `balance=₹278,354.00`
  - `customer_id=5`, `demo-priya` (Priya Nair), `account_id=5`, `balance=₹428,897.00`
  - `customer_id=6`, `demo-rahul` (Rahul Verma), `account_id=6`, `balance=₹167,144.00`
- **Transactions (`117` total — `39` per customer):**
  - Coverage: `2026-08-01 09:00:00` through `2026-10-31 18:44:34` (**zero November 2026 rows**).
  - Status distribution: `117 SUCCESS`, `0 PENDING`, `0 FAILED`, `0 REVERSED`.
  - Type distribution: `108 DEBIT`, `9 CREDIT` (monthly salary credits Aug–Oct).
  - `transaction_payment_metadata`: **`0` rows** (zero populated `UPI`, `IMPS`, `NEFT`, `DEBIT_CARD`, or `CREDIT_CARD` metadata).
  - `demo-arjun` monthly breakdown: Aug 2026 (`13` tx, ₹13,080 debits / ₹75,000 credits), Sep 2026 (`8` tx, ₹9,028 / ₹75,000), Oct 2026 (`18` tx, ₹24,538 / ₹75,000), **Nov 2026 (`0` tx)**.
- **Cards (`5` total — preserved untouched):**
  - `demo-arjun`: `DEBIT ****1234` (`BLOCKED`), `CREDIT ****5678` (`BLOCKED`), `DEBIT ****4321` (`ACTIVE`, synthetic demo card)
  - `demo-priya`: `DEBIT ****9012` (`ACTIVE`)
  - `demo-rahul`: `DEBIT ****3456` (`ACTIVE`)
- **Loans (`4` total):** Arjun (`PERSONAL` ACTIVE EMI ₹13,080, `EDUCATION` CLOSED), Priya (`HOME` ACTIVE), Rahul (`PERSONAL` ACTIVE).
- **Support Cases (`73` total — all `demo-arjun`, `70 OPEN`, `3 CLOSED`, left completely untouched):**
  - Duplicate `OPEN` groups identified:
    - `UPI payment not received` (`transaction`, `OPEN`): **45 duplicates** (`2026-11-07` to `2026-11-15`)
    - `UPI payment issue` (`transaction`, `OPEN`): **6 duplicates** (`2026-11-08` to `2026-11-10`)
    - `UPI payment debited but not received by beneficiary` (`transaction`, `OPEN`): **4 duplicates**
    - `UPI payment debited but not received by merchant` (`transaction`, `OPEN`): **3 duplicates**
    - `Unable to make online payments with debit card` (`card`, `OPEN`): **2 duplicates**
  - **Accidental Read-Only Ticket (preserved untouched):**
    - `case_id=73`, `ticket_ref=VS-F31C927B88C90C1B1C5AEF1637ED2047`, `customer_id=4` (`demo-arjun`), `status='OPEN'`, `category='transaction'`, `priority='HIGH'`, `subject='Failed UPI payment issue'`, `description='What was my last UPI transaction?'`, `conversation_id='69e86f31-689c-419f-bd7f-92f17eecdf90'`, `created_at='2026-11-27T05:27:25.795545+00:00'`.
  - **Separate Recommendation for `VS-F31C927B88C90C1B1C5AEF1637ED2047` (Not Applied):** Close it via the audited support-case close workflow (`close_support_case`) with reason code `created_in_error_readonly_query` rather than hard-deleting the row, preserving audit history while removing it from active open tickets. Similarly, the historical 45+ pre-isolation duplicate synthetic tickets can be bulk-closed with an audited `synthetic_duplicate_cleanup` event in a dedicated authorized cleanup step.

---

## 2. Existing Data Limitations Identified

1. **Missing November 2026 coverage:** Transaction history stopped at `2026-10-31`, causing November queries to return ₹0 or empty results.
2. **Empty payment-method metadata:** `transaction_payment_metadata` contained `0` rows, making UPI/IMPS/NEFT/card rail filtering and payment investigation return empty sets.
3. **Single status (`SUCCESS`) only:** Zero `FAILED`, `PENDING`, or `REVERSED` transactions existed, preventing testing of non-settled exclusion, failed UPI lookup, and reversal linkage.
4. **No opening-balance snapshot or reversal linkage column:** `accounts` had no persisted `opening_balance`, and `transactions` had no `reversal_of_transaction_id` foreign key.
5. **Ground-truth leakage risk:** Existing `transaction_payment_metadata.synthetic_scenario` was returned in assistant/egress payloads rather than isolated in a separate evaluation-only table.

---

## 3. Synthetic Dataset Design (`services/seed_data.py`)

Implemented via `enrich_synthetic_dataset()` (and `seed_database(reset=False, rich=True)` / CLI `--enrich`):
- **Historical Window:** `2026-08-01` through `2026-11-27` (Asia/Kolkata banking demo).
- **Transaction Volume & Customer Differentiation (385 total across 3 customers):**
  - **`demo-arjun` (Arjun Sharma): `182` transactions** (39 baseline + 143 rich Aug–Nov transactions including full November 2026 density through Nov 27).
  - **`demo-priya` (Priya Nair): `104` transactions** (higher-income travel, luxury retail, diagnostics, NEFT/credit-card profile).
  - **`demo-rahul` (Rahul Verma): `99` transactions** (moderate-income UPI, food, metro/bike transport, roommate split profile).
- **Complete Coverage for `demo-arjun`:**
  - **Payment Methods (`5`):** `UPI`, `IMPS`, `NEFT`, `DEBIT_CARD`, `CREDIT_CARD` (persisted in `transaction_payment_metadata`; `DEBIT_CARD`/`CREDIT_CARD` normalized to `CARD` rail inside `payment_fraud_engine`).
  - **Statuses (`4`):** `SUCCESS`, `PENDING`, `FAILED`, `REVERSED`.
  - **Categories (`10+`):** `GROCERIES`, `FOOD`, `UTILITIES`, `SHOPPING`, `TRAVEL`, `HEALTHCARE`, `BILLS`, `TRANSFERS`, `ENTERTAINMENT`, `OTHER` (plus `INCOME` for monthly salary credits and `REVERSAL` for linked reversal credits).
- **All 10 Fraud & Operational Test Scenarios (Ground Truth Isolated in `synthetic_fraud_ground_truth`):**
  1. `normal_repeated_grocery` — `DMart` (`DEBIT_CARD`, ₹1,240 & ₹1,380, `LOW_BENIGN`).
  2. `new_merchant_small_purchase` — `Artisan Coffee Roasters` (`UPI`, ₹320, `LOW_BENIGN` — not fraud).
  3. `new_merchant_large_transaction` — `Apex Digital Mart` (`NEFT`, ₹24,500, `ELEVATED_REVIEW`).
  4. `rapid_upi_debits` — 3 rapid `UPI` debits within 7 minutes to `QuickPay Merchants` (₹3,200 / ₹3,500 / ₹3,800, `HIGH_SUSPICIOUS`).
  5. `unusual_amount_deviation` — `Luxe Electronics Hub` (`IMPS`, ₹48,000 late-night `01:40`, `HIGH_SUSPICIOUS`).
  6. `short_window_burst` — 3 rapid multi-rail debits within 11 minutes (`UPI` ₹4,200 + `IMPS` ₹4,500 + `DEBIT_CARD` ₹4,800, `HIGH_SUSPICIOUS`).
  7. `failed_upi_payment` — `UrbanClap Home` (`UPI`, `FAILED`, ₹2,450 — excluded from settled spend & balance).
  8. `failed_payment_with_reversal` — `IRCTC Rail` (`UPI`, `REVERSED` ₹3,600) linked via `reversal_of_transaction_id` to `CREDIT` `REVERSAL` (`SUCCESS`, ₹3,600) — net balance & spend impact = ₹0.
  9. `legitimate_high_value_purchase` — `IndiGo Airlines` (`CREDIT_CARD`, ₹16,500 daytime travel booking — `LEGITIMATE_HIGH_VALUE`, not assumed fraud).
  10. `suspicious_high_risk_pattern` — `Metro Digital Collect` rapid UPI burst culminating in **₹8,000.00** (`2026-11-25 23:18:00`, `HIGH`/`CRITICAL` screening score, enabling end-to-end ₹8,000 UPI investigation testing).
- **Exact Ledger Reconciliation:** Computed with `Decimal` arithmetic (`compute_reconciled_balance`):
  `opening_balance + SUM(SUCCESS ordinary CREDITS) - SUM(SUCCESS ordinary DEBITS) + applicable reversals = closing_balance` (excluding `FAILED`, `PENDING`, and neutralized `REVERSED` pairs).
- **Zero Ground-Truth Leakage:** Ground-truth labels live exclusively in `synthetic_fraud_ground_truth`; `transactions.description` contains realistic banking descriptions and `transaction_payment_metadata.synthetic_scenario` is `NULL` on all enriched rows.

---

## 4. Files Changed

| File | Summary of Changes |
|---|---|
| `services/database.py` | Added additive `ensure_data_foundation_schema(conn)` creating `accounts.opening_balance`, `transactions.reversal_of_transaction_id`, performance indexes, and isolated `synthetic_fraud_ground_truth` table. |
| `services/seed_data.py` | Added `enrich_synthetic_dataset()`, `compute_reconciled_balance()`, customer-differentiated Aug–Nov 2026 generator, 10 fraud scenarios, `--enrich`/`--rich` CLI flags, and FK-safe `reset_synthetic_data()`. Preserved legacy `seed_database()` defaults for backward compatibility. |
| `services/financial_intelligence.py` | Added Asia/Kolkata (`IST`) `resolve_reporting_period()`, `parse_reporting_period_from_text()`, linked-reversal detection (`_linked_reversed_original_ids`), `get_period_financial_summary()` with explicit `COMPLETE`/`PARTIAL_HISTORY`/`INSUFFICIENT_DATA`/`NO_MATCHING_TRANSACTIONS` statuses, and period-aware `get_spending_summary`/`get_category_breakdown`/`get_top_merchants`. |
| `services/financial_advisor.py` | Upgraded `detect_unusual_spending()` and `generate_budget_recommendations()` for multi-month IST periods with data-grounded category/merchant/target savings recommendations. |
| `services/payment_fraud_engine.py` | Normalized `DEBIT_CARD`/`CREDIT_CARD` to `CARD` rail and excluded non-`SUCCESS` (`FAILED`/`PENDING`/`REVERSED`) rows from historical baseline velocity/median denominators. |
| `services/banking_service.py` | Preserved explicit persisted `payment_method` metadata on `get_recent_transactions` rows when populated (while omitting `UNKNOWN`/missing values for backward compatibility). |
| `services/agent_tools.py` | Enabled optional `period_key`, `start_date`, and `end_date` arguments on `get_spending_summary`, `get_category_breakdown`, `get_top_merchants`, `detect_unusual_spending`, and `generate_budget_recommendations`. |
| `services/scam_risk_engine.py` | Fixed bank-manager impersonation and failed-UPI-reversal deception detection across English, Hindi, Kannada, and code-mixed text; fixed `mat\s+batao` negation typo and Kannada/Hindi remote-access regex placement. |
| `services/payment_intelligence_assistant.py` | Fixed English-Hindi and English-Kannada code-mixed UPI/IMPS/NEFT trigger matching. |
| `services/customer_support_service.py` | Added `_find_recent_duplicate_open_case()` inside `_insert_support_case()` to prevent duplicate OPEN ticket creation from retries/replays/same-conversation double submits. |
| `services/assistant_service.py` | Fixed `_is_failed_transaction_list_request()` scam interception, upgraded `_has_scam_intent()` & multilingual `_scam_assessment_summary()` + separate failed-tx evidence & incident status, added `_is_upi_security_investigation_request()` & `_run_upi_security_investigation()`, wired IST multi-month periods & `generate_budget_recommendations` intent into `_multi_read_plan()`, included `transaction_ref`/`payment_method` in batch risk output, hardened expired confirmation / bare `"yes"` / existing open-ticket resume / `LLMRateLimited` draft survival, and expanded Hindi/Kannada multi-intent parity. |
| `backend/test_data_foundation_and_agent_intelligence.py` *(new)* | Added 9 comprehensive end-to-end test suites covering all Section 8 requirements. |

---

## 5. Database Schema Changes (Additive Only)

All changes in `ensure_data_foundation_schema(conn)` (`services/database.py`) are strictly additive and idempotent:
1. `ALTER TABLE accounts ADD COLUMN opening_balance REAL` (nullable; never invented when absent).
2. `ALTER TABLE transactions ADD COLUMN reversal_of_transaction_id INTEGER REFERENCES transactions(transaction_id)` (nullable parent link for reversals).
3. Indexes:
   - `idx_transactions_account_date ON transactions(account_id, transaction_date DESC)`
   - `idx_transactions_status ON transactions(status)`
   - `idx_transactions_reversal_of ON transactions(reversal_of_transaction_id) WHERE reversal_of_transaction_id IS NOT NULL`
4. New isolated evaluation table:
   - `synthetic_fraud_ground_truth(transaction_id INTEGER PRIMARY KEY REFERENCES transactions(transaction_id) ON DELETE CASCADE, scenario_code TEXT NOT NULL, expected_risk_category TEXT NOT NULL, notes TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)`.

---

## 6. Seed-Data Generation Method & Safe Regeneration

- **Non-destructive enrichment on an existing workspace DB (recommended for manual UI testing):**
  ```powershell
  .venv\Scripts\python.exe -m services.seed_data --enrich
  ```
  This command is **idempotent and additive**: it preserves all existing customers, cards (`1234`, `5678`, `4321`, `9012`, `3456`), loans, support cases, and audit logs; backfills missing payment metadata; inserts stable-reference Aug 1 – Nov 27, 2026 transactions; stores fraud ground truth separately; and reconciles account balances via exact `Decimal` math. Running it repeatedly inserts `0` duplicate transactions.
- **Fresh disposable DB with rich dataset:**
  ```powershell
  .venv\Scripts\python.exe -m services.seed_data --rich
  ```
- **Note:** During this remediation, `data/vaanishield.db` was **NOT** modified (verified by SHA-256 in Section 14) so you retain full control over when to run `--enrich`.

---

## 7. Financial Reporting Fixes

- **Asia/Kolkata (`UTC+05:30`) Calendar Boundaries & Documented Rolling-Window Policy:**
  - `this_month`: 1st of current IST month to `as_of_date` (`2026-11-01` → `2026-11-27`).
  - `last_month`: previous completed IST calendar month (`2026-10-01` → `2026-10-31`).
  - `last_three_months`: **current IST calendar month + 2 previous calendar months** (`2026-09-01` → `2026-11-27`, covering Sep, Oct, Nov 2026).
  - `last_six_months`: **current IST calendar month + 5 previous calendar months** (`2026-06-01` → `2026-11-27`).
  - `this_financial_year`: Indian FY Apr 1 → `as_of_date` (`2026-04-01` → `2026-11-27`).
  - `previous_financial_year`: prior completed Indian FY (`2025-04-01` → `2026-03-31`).
  - `custom_date_range`: validated explicit `start_date`..`end_date`.
- **Structured Output & Accounting Correctness:**
  - Returns `period_start`, `period_end`, `total_successful_debits`, `total_successful_credits`, `net_movement`, `current_account_balance` (strictly separated from period spend/movement), `opening_balance_snapshot` (`None` when unavailable — never invented), `monthly_spending`, `category_totals`, `biggest_spending_category`, `top_merchants`, `average_transaction_amount`, `unusual_transactions`, and `excluded_pending_count`/`excluded_failed_count`/`reversed_entry_count`.
  - Excludes `PENDING` and `FAILED` rows from settled totals and neutralizes linked reversal pairs without double-counting.
- **Data Completeness Disclosure:** Explicit `COMPLETE`, `PARTIAL_HISTORY`, `INSUFFICIENT_DATA`, and `NO_MATCHING_TRANSACTIONS` statuses with `available_history_start`, `available_history_end`, `matching_record_count`, and `missing_history_note`.
- **Data-Grounded Savings Recommendations:** Computes top-category trim targets, discretionary caps, recurring/top-merchant spend highlights, and realistic automated monthly rupee targets directly from actual period data.

---

## 8. Multi-Intent Orchestration Fixes

- Compound prompts combining account balance, multi-month spending, unusual spending, and savings recommendations now include all four tools (`get_account_balance`, `get_spending_summary`, `detect_unusual_spending`, `generate_budget_recommendations`) and pass the resolved IST reporting period cleanly instead of collapsing to `(2026, 11)`.
- Transaction-history + fraud-assessment queries retrieve the exact requested set, score each displayed transaction deterministically, associate every result with its `transaction_ref`, and render complete transaction fields (`merchant`, `amount`, `date`, `type`, `category`, `payment_method`, `status`) while keeping singular `"check my latest transaction"` flows intact.

---

## 9. Scam Detection Fixes

- Fixed `_is_failed_transaction_list_request()` so social-engineering / scam signals (`bank manager`, `OTP`, `UPI PIN`, `AnyDesk`/`TeamViewer`, `scam`, `report the incident`) are **never** hijacked by a failed-transaction lookup.
- Upgraded `scam_risk_engine.py` to detect bank-manager impersonation and failed-UPI-reversal deception across English, Hindi, Kannada, and code-mixed inputs (scoring the reported bank-manager OTP reversal call as **`CRITICAL`** across `credential_request`, `authority_impersonation`, and `account_threat`).
- When a scam message also mentions a failed payment, VaaniShield runs the scam assessment independently first, then checks failed transactions separately and explicitly reports whether transaction evidence was found, confirms caller identity is **not** verified, provides immediate safety advice (never requesting OTP/PIN/CVV/password), and clarifies that no incident report/ticket has been created yet.

---

## 10. UPI Investigation Fixes

- Added `_is_upi_security_investigation_request()` and `_run_upi_security_investigation()` in `services/assistant_service.py` to execute the full 7-step plan:
  1. Retrieve recent UPI transactions (`limit=50`) with exact count and date range inspected.
  2. Match target amount (e.g., ₹8,000), distinguishing **exact single match**, **multiple matches** (lists all and asks which one), **non-matching UPI history**, and **empty UPI history**.
  3. Run deterministic `assess_transaction_risk` on matched transaction(s).
  4. Retrieve customer cards read-only, clearly explaining that a suspicious UPI debit points to UPI/bank-account exposure and **does not by itself prove card compromise**, **never auto-blocking any card**, and asking which card to secure if multiple active cards exist.
  5. Provide actionable security steps (reset UPI PIN, check for remote-access apps, monitor statements).
  6. Prepare a confirmation-gated complaint draft **only** when requested and grounded in a single matched transaction (never claiming fraud is confirmed or payment reversed/disputed when zero matches exist).

---

## 11. Support-Ticket Lifecycle Fixes

- **Confirmation & Ambiguous `"yes"` Guard:** Bare `"yes"`/`"ok"`/`"haan"`/`"ಹೌದು"` on a proposed draft no longer submits or silently re-proposes; VaaniShield requires explicit confirmation.
- **Expired Confirmation Handling:** Explicitly handles `confirm_pending_action` returning `status == "expired"` by informing the user that no ticket was created while preserving their draft for fresh review.
- **Duplicate Prevention:** `_find_recent_duplicate_open_case()` in `customer_support_service.py` deduplicates identical OPEN tickets for the same conversation or within a 120-second replay window, returning the existing `ticket_ref` with `deduplicated=True`.
- **Existing Ticket Retrieval & Continuation:** Resuming support in a conversation with no active draft now checks existing `OPEN` `support_cases` and surfaces open ticket references rather than prompting duplicate ticket creation.
- **Rate-Limit Recovery:** Catching `LLMRateLimited` during support-draft flows persists/preserves the active draft in SQLite and returns a localized message confirming the draft is safe and zero duplicate tickets were created.

---

## 12. Multilingual Coverage

Verified end-to-end across all five required multilingual prompts plus Hindi/Kannada scam fixtures:
- **English:** *"Show my last five transactions and identify suspicious activity."* → `get_recent_transactions` + `assess_transaction_risk` (`en-IN`).
- **Kannada (code-mixed):** *"ನನ್ನ last 5 transaction show ಮಾಡಿ. suspicious transaction ಏನಾದರೂ ಇದ್ದರೆ identify ಮಾಡು."* → `get_recent_transactions` + `assess_transaction_risk` (`kn-IN`).
- **Hindi (code-mixed):** *"मेरे पिछले पांच transactions दिखाओ और suspicious activity पहचानो।"* → `get_recent_transactions` + `assess_transaction_risk` (`hi-IN`).
- **English-Kannada:** *"ನನ್ನ account balance ಹೇಳಿ ಮತ್ತು last three months spending analyse ಮಾಡಿ."* → `get_account_balance` + `get_spending_summary` (`2026-09-01` to `2026-11-27`, `kn-IN`).
- **Hindi-English:** *"मेरे UPI transactions check करो और कोई suspicious payment है तो explain करो."* → UPI transaction retrieval + fraud/risk explanation (`hi-IN`).
- **Hindi & Kannada Scam Fixtures:** Bank impersonation + OTP + failed UPI reversal evaluated by identical deterministic rules (`HIGH`/`CRITICAL`) with localized `_scam_assessment_summary()`.

---

## 13. Exact Test Counts & Results

All suites ran strictly offline on disposable SQLite copies via `scripts.run_isolated_tests`:

| Isolated Test Command | Total | Passed | Failed | Errors | Skipped | Exit Code |
|---|---:|---:|---:|---:|---:|---:|
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_data_foundation_and_agent_intelligence backend.test_targeted_remediation backend.test_financial_intelligence_audit backend.test_financial_intelligence_remediation_phase1 backend.test_financial_intelligence_remediation_phase2 backend.test_financial_intelligence_final_validation backend.test_post_demo_refinements backend.test_vaani_core_agent_readiness.VaaniCoreAgentReadinessTests` | **77** | **77** | **0** | **0** | **0** | `0` |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_phase0_security_remediation backend.test_phase0_5_correctness_and_market_data backend.test_scam_assessments backend.test_transaction_risk_assistant backend.test_payment_intelligence_phase2 backend.test_transaction_intelligence_phase1 backend.test_customer_support_assistant backend.test_conversational_support_assistant backend.test_interrupted_support_workflow backend.test_pending_action_confirmation backend.test_card_workflow_assistant backend.test_card_assistant` | **128** | **128** | **0** | **0** | **0** | `0` |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests services` | **71** | **71** | **0** | **0** | **0** | `0` |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests frontend` | **247** | **246** | **0** | **0** | **1** | `0` |
| **Combined Verified Total** | **523** | **522** | **0** | **0** | **1** | **`0`** |

---

## 14. Original Workspace Database & `.env` Integrity Verification

| File | Pre-Remediation SHA-256 | Post-Testing SHA-256 | Verified Status |
|---|---|---|---|
| `data/vaanishield.db` | `5122B10FCB2B929E388890ED83624C131E66D9F860770090073A68CFB022F020` | `5122B10FCB2B929E388890ED83624C131E66D9F860770090073A68CFB022F020` | **UNCHANGED (byte-for-byte identical)** |
| `.env` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | **UNCHANGED (byte-for-byte identical)** |

- Existing card records (`1234`, `5678`, `4321`, `9012`, `3456`): **Preserved untouched**.
- Existing support cases (73 rows, including `VS-F31C927B88C90C1B1C5AEF1637ED2047`): **Preserved untouched**.
- Live provider calls during testing: **Zero**.

---

## 15. Remaining Limitations

1. **Workspace DB enrichment is opt-in:** Because Section 0 & Section 9 strictly prohibit mutating `data/vaanishield.db` during remediation/testing, run `.venv\Scripts\python.exe -m services.seed_data --enrich` once before manual UI acceptance testing so Arjun's live workspace DB receives the rich Aug–Nov 2026 synthetic dataset (non-destructively).
2. **Historical duplicate tickets in `data/vaanishield.db`:** The 60+ pre-existing open duplicate synthetic tickets and accidental ticket `VS-F31C927B88C90C1B1C5AEF1637ED2047` were left untouched per instructions; new duplicates are blocked by `_find_recent_duplicate_open_case()`.
3. **Multi-read section labels:** In `_format_multi_read_results()`, section headings remain English labels (e.g., `Account balance:`, `Spending summary:`) for backwards compatibility with existing assertions while responses, scam summaries, batch risk headers, and support prompts localize to Hindi/Kannada.

---

## 16. Manual Test Instructions

1. **Optional (Recommended Before Manual UI Testing) — Enrich Workspace DB Safely:**
   ```powershell
   .venv\Scripts\python.exe -m services.seed_data --enrich
   ```
   Confirm it preserves Arjun's existing cards (`1234`, `5678`, `4321`) and support cases while adding Aug 1 – Nov 27, 2026 transactions across all payment methods, statuses, categories, and scenarios.
2. **Start Services:**
   - Backend: `.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000`
   - Frontend: `.venv\Scripts\python.exe -m streamlit run frontend/app.py`
   - Sign in as **Arjun Sharma (`demo-arjun`)**.
3. **Test Time-Aware 3-Month Financial Intelligence:**
   - Prompt: `Show my current account balance, summarize my spending over the last three months, identify unusual transactions, and suggest three ways I can improve my savings.`
   - Verify: Account balance, Sep–Nov 2026 (`2026-09-01` to `2026-11-27`) monthly breakdown, category totals & biggest spending category, unusual spending/transactions, and data-grounded savings recommendations.
4. **Test Independent Scam Detection:**
   - Prompt: `I received a call from someone claiming to be my bank manager. They are asking for my OTP to reverse a failed UPI payment. Check whether this is a scam and help me report the incident.`
   - Verify: `CRITICAL` scam assessment (`credential_request`, `authority_impersonation`, `account_threat`), explicit statement that caller identity is unverified, immediate safety advice, separate failed-transaction check, and clear statement that no incident ticket was auto-created.
5. **Test Multi-Step ₹8,000 UPI Investigation & Card Safety:**
   - Prompt: `I noticed a suspicious UPI transaction of ₹8,000. Check my recent UPI transactions, tell me whether my account or card could be at risk, help me secure my card if necessary, and prepare a complaint.`
   - Verify: Exact ₹8,000 `Metro Digital Collect` UPI transaction matched and scored, clear account-vs-card exposure distinction, **no card automatically blocked**, complete complaint draft shown, and explicit confirmation required before any ticket is created.
   - Test replying `"yes"` -> verify Vaani asks for explicit confirmation rather than creating a ticket; then confirm explicitly -> verify exactly one unique `VS-...` ticket is created.
6. **Test Multilingual Parity:**
   - Kannada: `ನನ್ನ last 5 transaction show ಮಾಡಿ. suspicious transaction ಏನಾದರೂ ಇದ್ದರೆ identify ಮಾಡು.`
   - Hindi: `मेरे पिछले पांच transactions दिखाओ और suspicious activity पहचानो।`
   - English-Kannada: `ನನ್ನ account balance ಹೇಳಿ ಮತ್ತು last three months spending analyse ಮಾಡಿ.`
   - Hindi-English: `मेरे UPI transactions check करो और कोई suspicious payment है तो explain करो.`
   - Verify each prompt executes the equivalent backend tools and responds in the requested language without creating unconfirmed actions.
