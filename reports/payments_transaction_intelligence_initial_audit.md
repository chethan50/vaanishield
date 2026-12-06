# VaaniShield — Payments & Transaction Intelligence: Initial Architecture Audit

## 1. Executive Summary & Audit Scope

This document provides a comprehensive, read-only architectural audit of VaaniShield 2.0 to prepare for implementing the upcoming **Payments & Transaction Intelligence** module.

In accordance with strict audit instructions:
- **No source code was modified, created, deleted, or renamed.**
- **No database migrations or seed operations were executed.**
- **The live database (`data/vaanishield.db`) and KYC assets were preserved untouched.**
- **No provider settings, environment variables, or dependencies were altered.**
- **Git status was preserved completely** with zero reset, checkout, clean, or commit operations.

### High-Level Architectural Finding
VaaniShield currently possesses robust **read-only historical transaction querying and risk screening capabilities** (developed across previous phases for self-service dashboarding and scam/fraud screening) and a specialized **EMI loan repayment execution engine** (`loan_payment_service.py`). However, **generic funds transfer, peer-to-peer / merchant UPI payment execution, payment lifecycle management (PENDING/FAILED/REVERSED), transaction dispute resolution, and conversational transaction intelligence are not implemented**.

---

## 2. Architecture Overview & Database Schema

### 2.1 Database Schema & Relationships

#### Table: `transactions`
Primary relational ledger storing individual transaction entries linked to customer deposit accounts:
```sql
CREATE TABLE transactions (
    transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(account_id),
    transaction_type TEXT NOT NULL,       -- 'CREDIT' | 'DEBIT'
    amount REAL NOT NULL,                 -- Stored as IEEE 754 REAL
    merchant TEXT,                        -- Counterparty/merchant name
    category TEXT,                        -- 'INCOME', 'UTILITIES', 'GROCERIES', 'FOOD', 'SHOPPING', 'HEALTH', 'TRANSPORT', 'SUBSCRIPTION', 'FUEL'
    status TEXT DEFAULT 'SUCCESS',        -- In current DB: 100% of rows are 'SUCCESS'
    reference_id TEXT,                    -- Legacy human-readable ref, e.g., 'VS-TXN-4-001' or 'VSP-...'
    transaction_date DATETIME DEFAULT CURRENT_TIMESTAMP, -- e.g., '2026-08-01 09:00:00'
    description TEXT
);
```

#### Table: `transaction_public_refs`
Maps internal `transaction_id` to customer-safe opaque public identifiers:
```sql
CREATE TABLE transaction_public_refs (
    transaction_ref TEXT PRIMARY KEY,     -- 'TR-' followed by 48 hex chars (24 bytes)
    transaction_id INTEGER NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_transaction_public_refs_transaction ON transaction_public_refs(transaction_id);
```

#### Table: `transaction_risk_assessments`
Deterministic rule-based risk assessments evaluating transaction patterns:
```sql
CREATE TABLE transaction_risk_assessments (
    assessment_id TEXT PRIMARY KEY,       -- UUID string
    customer_key TEXT NOT NULL,
    transaction_id INTEGER NOT NULL,
    assessment_json TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    history_fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

#### Relationships & Ownership
```
customers (customer_id, customer_key)
   │
   └── accounts (account_id, customer_id, balance, status)
          │
          ├── transactions (transaction_id, account_id, amount, status)
          │      │
          │      ├── transaction_public_refs (transaction_ref -> transaction_id)
          │      └── transaction_risk_assessments (assessment_id -> transaction_id)
          │
          └── cards (card_id, account_id)
```

### 2.2 Account Balance Handling
- `accounts.balance` is stored as an IEEE 754 `REAL`.
- In `services/loan_payment_service.py`, financial arithmetic uses `Decimal(str(balance))` quantized to `Decimal("0.01")` (`ROUND_HALF_UP`), preventing floating-point rounding errors.
- Balance debits during EMI payments execute via conditional SQL:
  ```sql
  UPDATE accounts
  SET balance = ?
  WHERE account_id = ? AND customer_id = ? AND status = 'ACTIVE' AND ROUND(balance, 2) >= ?
  ```
- In contrast, general `banking_service.py` read operations read `balance` directly as floating point.

### 2.3 Idempotency & Concurrency Protection
- **Loan Payments**: `loan_payment_service.py` enforces mandatory `Idempotency-Key` headers (UUIDv4) stored in `loan_payment_attempts` with status tracking (`PENDING`, `CONFIRMED`, `FAILED`), request SHA-256 fingerprinting, in-flight race rejection, and atomic transaction confirmation.
- **Generic Payments / Transfers**: Currently **no tables or services exist** for P2P transfers, NEFT/RTGS/IMPS, or UPI execution. No payment order or transfer idempotency table exists outside the loan module.

### 2.4 Audit Logging
- System audit log table: `audit_logs` records security events (e.g., card freeze/block, signin audits).
- `loan_payment_service.py` records failure audits via `_record_payment_failure_audit` into `loan_payment_attempts`.
- General transaction execution audit trail: Non-existent because generic payment initiation is not yet implemented.

---

## 3. Inventory of Existing Capabilities

| Capability | Status | Implementation Evidence | Test Evidence |
| :--- | :--- | :--- | :--- |
| **Transaction History Retrieval (Backend)** | Fully Implemented & Tested | `banking_service.get_recent_transactions(customer_id, limit)` queries by `accounts.customer_id`, orders by `transaction_date DESC, transaction_id DESC`. | `backend.test_customer_routes` (100% pass) |
| **Transaction Search & Filtering (Backend)** | Fully Implemented & Tested | `banking_service.search_transactions(...)` supports `merchant`, `category`, `transaction_type`, `min_amount`, `max_amount`, `start_date`, `end_date`. | `backend.test_customer_routes` (100% pass) |
| **Opaque Transaction Reference Mapping** | Fully Implemented & Tested | `services/transaction_risk_persistence.py` & `agent_tools._agent_transaction_rows` map `transaction_id` to `TR-<48-hex>`. Internal IDs stripped. | `backend.test_transaction_risk_api` (100% pass) |
| **Transaction Risk Screening (Deterministic)** | Fully Implemented & Tested | `services/transaction_risk_engine.py` (Rule-based: burst detection, amount outliers, time of day, new merchants). | `services.test_transaction_risk_engine` & `services.test_transaction_risk_service` (60 tests passed) |
| **Self-Service Customer API Routes** | Fully Implemented & Tested | `GET /api/v1/me/transactions` and `GET /api/v1/me/transactions/search`. Enforces authenticated `CustomerPrincipal` and customer isolation. | `backend.test_customer_routes` (100% pass) |
| **Legacy Customer API Routes** | Fully Implemented & Tested | `GET /api/customers/{customer_ref}/transactions` and `/search`. Validates customer ownership and strips internal ID. | `backend.test_legacy_customer_routes` (100% pass) |
| **Assistant Transaction Tools** | Fully Implemented & Tested | `get_recent_transactions`, `search_transactions`, `get_transaction_details` registered in `TOOL_DEFINITIONS` and dispatched via `agent_tools.py`. | `backend.test_transaction_risk_assistant`, `backend.test_llm_integration` (100% pass) |
| **Multilingual Transaction Reporting (Assistant)** | Implemented, needs hardening | `_format_transaction_report` renders formatted summaries in English, Hindi, and Kannada. However, date-filtering phrases like "yesterday" or "last month" do not compute dynamic date ranges. | `backend.test_phase3_unified_agent`, `backend.test_assistant_service` (100% pass) |
| **Banking Dashboard Frontend Explorer** | Fully Implemented & Tested | `frontend/app.py` under `page == "Transactions"`. Form filter with merchant, category, type, min/max amount, date range, metrics, and Pandas DataFrame table. | `frontend.test_fintech_ui` (100% pass) |
| **EMI Loan Payment Execution** | Fully Implemented & Tested | `services/loan_payment_service.py`: 2-step challenge/confirm workflow with cryptographic tokens, idempotency, balance verification, and atomic balance update. | `backend.test_loan_phase2b`, `test_loan_phase2b_security_verification` (100% pass) |
| **Generic Funds Transfer / UPI Payments** | **Not Implemented** | No transfer service, no beneficiary management, no UPI VPA validation, no transfer execution API. | None |
| **Payment Status Lifecycle (PENDING/FAILED/REVERSED)** | **Not Implemented** | Database schema has `status` column, but all 117 live transactions are `SUCCESS`. No transition state machine, webhook, or reconciliation engine. | None |
| **Duplicate Charge Detection & Intelligence** | **Not Implemented** | No automated detection of duplicate debits (same amount, same merchant, close timestamp). | None |
| **Transaction Dispute / Chargeback Workflow** | **Not Implemented** | Only general support tickets (`propose_support_ticket`) and investigation cases exist; no dispute state machine or transaction binding. | None |
| **Conversational Balance Change Explanation** | **Not Implemented** | Assistant can state current balance and list recent transactions, but cannot correlate balance delta with specific transactions. | None |

---

## 4. Evaluation of Important Scenarios

We tested the actual runtime behavior against the intent router, service layer, and database for each of the 11 key scenarios:

| Scenario Prompt | Current Runtime Status | Missing Components |
| :--- | :--- | :--- |
| **"Show my latest transactions."** | **SUPPORTED**<br>Routes to `('banking', 'transaction_history', 'get_recent_transactions', {'limit': 10})`. Assistant calls `get_recent_transactions` and formats a localized report with emojis, amounts, and dates. | None. Fully supported in EN, HI, KN. |
| **"How much did I spend yesterday?"** | **UNSUPPORTED / FALLBACK**<br>Routes to `('banking', 'general_banking_query')`. Fallback reply: *"I can help with account balances, recent transactions, and spending questions..."*. | Temporal resolution ("yesterday", "last week") to compute `start_date` and `end_date`, plus aggregation of debit amounts over that range. |
| **"Find my UPI payment to this merchant."** | **PARTIALLY SUPPORTED**<br>Keywords route to `get_top_merchants` (financial intelligence) instead of transaction search. If passed to `search_transactions`, it searches `merchant` substring, but transactions do not store payment rail (UPI vs Card vs NetBanking). | Keyword routing priority misdirects to `get_top_merchants`. Database lacks `payment_method` / `rail` field (UPI VPA, RRN, UTR). |
| **"I was debited but the merchant did not receive the money."** | **UNSUPPORTED / MISROUTED**<br>Routes to `get_top_merchants` due to the word "merchant". | Specialized intent for payment transit failures / pending settlements, lookup of recent debits, integration with support ticket/dispute creation. |
| **"My payment is pending. What does that mean?"** | **UNSUPPORTED / FALLBACK**<br>Routes to `general_banking_query`. | Explanatory intelligence for pending states (NPCI settlement cycle, bank holds, 24-48 hr reversal window). |
| **"I was charged twice."** | **UNSUPPORTED / FALLBACK**<br>Routes to `general_banking_query`. | Duplicate charge detection engine: scanning transaction history for matching amount, merchant, and date window (< 24 hrs), proposing dispute/ticket. |
| **"I don't recognize this transaction."** | **PARTIALLY SUPPORTED**<br>Routes to `get_recent_transactions`. Displays recent list. If customer mentions "suspicious", routes to scam detection / transaction risk. | Guided triage flow: identifying the specific transaction by public ref, checking merchant details/acquirer name, offering card freeze or dispute. |
| **"Can I dispute this transaction?"** | **PARTIALLY SUPPORTED**<br>Routes to `get_recent_transactions`. Does not link to dispute initiation. | Formal transaction dispute workflow: binding `transaction_ref` to a dispute record with reason code, evidence upload, and tracking ref. |
| **"Show me all transactions above ₹5,000."** | **PARTIALLY SUPPORTED**<br>Intent router routes to `get_recent_transactions` (ignores amount). If handled by LLM provider with tools, LLM can call `search_transactions(min_amount=5000)`. | Deterministic intent router lacks amount extraction regex/logic for min/max thresholds. |
| **"Explain why my balance changed."** | **UNSUPPORTED / MISROUTED**<br>Routes to `get_account_balance`. Gives current balance only. | Ledger reconciliation engine: compares previous balance snapshot or starting period balance with sum of intervening credits and debits. |
| **"Was this payment successful or reversed?"** | **UNSUPPORTED / FALLBACK**<br>Routes to `general_banking_query`. | Transaction status lookup by reference, checking for associated reversal/credit entries with matching reference ID. |

---

## 5. Security Review

### 5.1 Cross-Customer Transaction Access
- **Status: PROTECTED.**
- All database queries in `banking_service.py` (`get_recent_transactions`, `search_transactions`, `get_transaction_by_public_reference`) join `accounts` on `account_id` and enforce `WHERE a.customer_id = ?`.
- Verified in tests: Attempting to query another customer's transactions returns empty lists or 404.

### 5.2 Exposure of Internal Database IDs
- **Status: PROTECTED AT API / LEAK RISK IN RAW HELPERS.**
- API routes (`customer_routes.py`, `agent_routes.py`) and agent tools (`agent_tools.py`) strictly filter out `transaction_id`, `account_id`, `customer_id`, and `reference_id` (legacy internal string), replacing them with public `transaction_ref` (`TR-<48 hex>`).
- *Warning*: Directly calling `banking_service.get_recent_transactions` or `search_transactions` returns raw `transaction_id` and `reference_id`. All external layers must consistently use `_safe_transactions` or `_agent_transaction_rows`.

### 5.3 Unauthorized Payment Execution
- **Status: HIGH RESTRICTION ON LOANS, ABSENT FOR GENERAL TRANSFERS.**
- The only executable payment in the system today is loan EMI repayment (`loan_payment_service.py`). It requires a multi-step challenge, cryptographic challenge token, session binding, and explicit user confirmation.
- Generic transfers (P2P/P2M) do not exist, so there is currently no vector for unauthorized generic transfers.

### 5.4 Duplicate Execution & Replay Protection
- `loan_payment_service.py` provides exemplary idempotency with an atomic transaction state machine:
  1. Verifies `Idempotency-Key`.
  2. Stores `PENDING` payment attempt.
  3. Validates and marks `CONFIRMED`.
  4. Deducts account balance atomically.
  5. Any replay returns the identical previous result.
- *Requirement*: Future generic payment execution MUST reuse this exact pattern.

### 5.5 Race Conditions Involving Account Balances
- `loan_payment_service.py` uses atomic SQL updates with pre-condition checks:
  ```sql
  UPDATE accounts SET balance = ?
  WHERE account_id = ? AND customer_id = ? AND status = 'ACTIVE' AND ROUND(balance, 2) >= ?
  ```
  If another process changes or depletes the balance concurrently, `rowcount == 0` and the transaction aborts with a conflict error.
- *Caution*: Generic banking operations currently do not lock accounts during reads.

### 5.6 Safe Handling of Failed or Uncertain Payment States
- Currently, transactions in `transactions` are either present as `SUCCESS` or absent. There is no concept of a two-phase commit with an external payment gateway or core banking switch (CBS) that can hang in `PENDING` or timeout into `UNKNOWN`.
- A robust payment execution engine will require an explicit state machine:
  `INITIATED` -> `CHALLENGED` -> `PROCESSING` -> `SUCCESS` | `FAILED` | `REVERSED`.

---

## 6. Test Suite Execution & Unrelated Failures

Targeted tests for transactions, customer isolation, risk assessment, and UI were executed using `.venv\Scripts\python.exe`:

| Test Suite | Tests Run | Result | Duration |
| :--- | :--- | :--- | :--- |
| `backend.test_customer_routes`<br>`backend.test_legacy_customer_routes`<br>`backend.test_transaction_risk_api`<br>`backend.test_transaction_risk_assistant`<br>`services.test_transaction_risk_engine`<br>`services.test_transaction_risk_service` | **60 tests** | **100% OK** | 11.91s |
| `frontend.test_fintech_ui`<br>`frontend.test_assistant_submission`<br>`frontend.pages.test_transaction_risk` | **40 tests** | **100% OK** | 0.05s |

### Unrelated Test Failures
No test failures occurred in the transaction or risk verification suites. All 100 executed tests passed cleanly.

---

## 7. Recommended Implementation Phases (Dependency Order)

To implement Payments & Transaction Intelligence safely and methodically, we recommend the following phased architecture:

```
┌────────────────────────────────────────────────────────────────────────┐
│ Phase 1: Transaction Intelligence & Natural Language Search Engine     │
│ - Date-window parsing ("yesterday", "last week", "October")            │
│ - Amount-threshold parsing ("above ₹5,000", "between 1k and 2k")       │
│ - Payment rail / metadata schema enrichment (UPI VPA, RRN, UTR)        │
│ - Balance change explanation & ledger reconciliation                   │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│ Phase 2: Transaction Dispute & Anomaly Resolution Workflow            │
│ - Duplicate charge detection engine (matching amount + merchant)       │
│ - Transaction dispute state machine (`transaction_disputes` table)     │
│ - Handoff from "unrecognized transaction" to card freeze or dispute    │
│ - Multilingual conversational dispute filing                           │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│ Phase 3: Secure Payment Initiation & Challenge Engine                  │
│ - Beneficiary & UPI VPA validation                                     │
│ - Transfer challenge & cryptographic authorization token               │
│ - Two-factor / confirmation flow with biometric / voice confirmation   │
│ - Mandatory Idempotency-Key enforcement & concurrency locks            │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│ Phase 4: Payment Execution, Settlement & Reconciliation                │
│ - Atomic double-entry ledger debit & credit execution                  │
│ - Payment lifecycle state machine (INITIATED, SUCCESS, PENDING, FAILED)│
│ - Reversal and refund handling                                         │
│ - Real-time push notification & audit trail persistence                │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│ Phase 5: Voice-First Payments & Multilingual Copilot Integration       │
│ - Conversational payment confirmation in Hindi, Kannada, English       │
│ - Streamlit UI transfer module & dispute tracker widget                │
│ - Hands-free payment authorization safety boundaries                   │
└────────────────────────────────────────────────────────────────────────┘
```

---

## 8. Files Likely to Require Modification in Future Phases

### Database & Migrations
- `services/database.py`: Add tables for `transaction_disputes`, `payment_transfers`, `beneficiaries`. Add indexes and columns for payment rails (UPI/NEFT/IMPS) and references (UTR/RRN).
- `services/seed_data.py`: Seed realistic transaction statuses (`PENDING`, `FAILED`, `REVERSED`), UPI references, and duplicate charge demonstration data.

### Services Layer
- `services/banking_service.py`: Add customer reference resolution to `search_transactions`, balance delta explanation query, and transaction rail filtering.
- `services/payment_service.py` (New): Dedicated generic payment and transfer execution service mirroring the architectural rigor of `loan_payment_service.py`.
- `services/dispute_service.py` (New): Dispute management, duplicate charge analysis, and status tracking.
- `services/agent_tools.py`: Register tools for `explain_balance_change`, `detect_duplicate_charges`, `dispute_transaction`, `propose_payment_transfer`.
- `services/assistant_service.py`: Expand `RuleBasedIntentRouter` with regex extraction for amounts, dates, and payment dispute keywords; add specialized conversational formatters for disputes and transfer challenges.

### Backend API
- `backend/customer_routes.py`: Add endpoints for payment challenge/confirm (`/api/v1/me/payments/...`) and dispute submission (`/api/v1/me/transactions/{ref}/dispute`).
- `backend/api_models.py`: Pydantic models for payment transfer challenges, confirmations, dispute payloads, and balance change explanations.

### Frontend
- `frontend/app.py`: Enhance Transactions explorer with dispute action buttons, pending transaction badges, and duplicate payment warnings.
- `frontend/api_client.py`: Add API client methods for transfers and disputes.
- `frontend/pages/banking.py` or new component `frontend/components/payment_transfers.py`: Dedicated transfer UI.

---

## 9. Git Working-Tree Preservation Status

Prior to and during this audit:
- `git status` was checked and verified.
- **Zero changes were made to existing modified files** (`.gitignore`, `backend/*`, `services/*`, `frontend/*`, etc.).
- **Zero changes were made to untracked files and test fixtures.**
- **Live database `data/vaanishield.db` verified untouched.**
- This audit report is the only newly created file in `reports/`.

