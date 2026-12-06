# VaaniShield — Account Management Comprehensive Audit

**Date**: 2026-11-15  
**Audit Type**: Read-Only Architecture, Security, Functional & Integration Audit  
**Scope**: Account Management (post-Account Opening lifecycle, customer information updates, address management, account settings, account-specific transactions, security & ownership enforcement, assistant routing across text/voice in EN/HI/KN, frontend UI).  
**Database Status**: `data/vaanishield.db` untouched (Size: `3,731,456` bytes, SHA-256: `CB38034493ACE4C54FE4F438CB105509DBB72537C202737E81732BC021E816AB`).  
**Git Working Tree**: Preserved all existing uncommitted and untracked changes (`383` modified/untracked files before and after the audit; `384` with this report). No code modifications, staging, commits, resets, or deployments were performed.

---

## 1. Executive Summary

VaaniShield features a robust, complete **Account Opening Assistant** module (with document OCR verification, multi-step drafts, synthetic approvals, and customer creation). However, **Account Management** (the ongoing maintenance, configuration, profile lifecycle, and servicing of active bank accounts) currently exists primarily as a **read-only inspection layer** alongside card and loan management.

While read-only account data is thoroughly shielded by strong customer ownership boundaries, token-based authentication, and sensitive field masking, **interactive account management operations** (e.g., updating contact details or addresses, managing account status/freezing, editing transaction limits, nominating beneficiaries, ordering chequebooks/statements, or handling account closure requests) are **either non-existent or hard-coded as stubs/placeholders**.

### High-Level Classification Summary

| Functional Area | Audit Status | Key Finding |
| :--- | :--- | :--- |
| **Account Information & Balance** | **IMPLEMENTED AND VERIFIED** | `GET /api/v1/me/accounts`, `/api/v1/me/balance`, and `/api/v1/me/context` correctly return masked account numbers, balances, account types, and public opaque refs (`VSA-xxxx`). Multi-account profiles are fully supported. |
| **Account Ownership & Identity Isolation** | **IMPLEMENTED AND VERIFIED** | Enforces `CustomerPrincipal` via demo cookies/bearer tokens. Strips internal `customer_id` and `account_id` from external API payloads. Cross-customer query attempts (`customer_id` / `customer_key` URL spoofing) are strictly blocked. |
| **Customer Profile / Contact / Address Updates** | **NOT IMPLEMENTED** | No REST endpoints, service functions, or database columns exist for updating customer address, email, or phone after account creation. The `customers` table lacks a dedicated address schema. |
| **Account Lifecycle & Status Management** | **NOT IMPLEMENTED** | Accounts possess a `status` field (`ACTIVE`), but there are no backend APIs, service methods, or database mutations to freeze, lock, suspend, or close an active account. Card freeze/block exists, but account-level freeze does not. |
| **Account-Specific Transaction Filtering** | **PARTIALLY IMPLEMENTED** | `GET /api/v1/me/transactions` and `search` query transactions across *all* accounts belonging to the customer. No filter exists to query transactions for a specific `account_ref` or `account_id`. |
| **Account Settings, Limits & Service Requests** | **NOT IMPLEMENTED** | No mechanisms exist for managing daily debit limits, UPI limits, international usage, nominee details, or requesting account statements / chequebooks. |
| **Vaani AI Voice & Text Intent Routing** | **IMPLEMENTED BUT PARTIALLY VERIFIED** | Read-only banking queries (`"What is my balance?"`, `"Show my accounts"`) route cleanly to `get_account_balance` in EN/HI/KN with speech synthesis via Gnani Timbre v2.5. However, mutative requests like `"close my account"` trigger a hardcoded fallback (`CONFIRMATION_FLOW_UNAVAILABLE`), and update intents have no tools. |
| **Frontend UI (Accounts Page)** | **PARTIALLY IMPLEMENTED** | `frontend/app.py` renders account summary cards, account directory tables, and KYC status overview. However, "Link External Bank Account" is a static RBI AA mock, and there are no controls for account configuration or profile updates. |

---

## 2. Existing Architecture & Implementation Inventory

### 2.1 Backend APIs & Routes

| Endpoint | HTTP Method | Implementation File & Line | Status / Description |
| :--- | :---: | :--- | :--- |
| `/api/v1/me/accounts` | `GET` | `backend/customer_routes.py` (L200) | **IMPLEMENTED AND VERIFIED**: Returns `list[SelfServiceAccount]` with masked `account_number`, `balance`, `status`, `account_type`, `account_ref`, `opened_at`, and `source_application_ref`. |
| `/api/v1/me/balance` | `GET` | `backend/customer_routes.py` (L205) | **IMPLEMENTED AND VERIFIED**: Aggregates `total_balance` across all customer accounts; returns currency `INR`. |
| `/api/v1/me/context` | `GET` | `backend/customer_routes.py` (L158) | **IMPLEMENTED AND VERIFIED**: Aggregates customer summary (`name`, `monthly_income`), accounts, recent transactions, cards, loans, and advisory data. Internal IDs are cleanly sanitized. |
| `/api/v1/me/transactions` | `GET` | `backend/customer_routes.py` (L214) | **IMPLEMENTED AND VERIFIED**: Retrieves recent transactions across all customer accounts. |
| `/api/v1/me/transactions/search` | `GET` | `backend/customer_routes.py` (L224) | **IMPLEMENTED AND VERIFIED**: Multi-filter transaction search (`merchant`, `category`, `transaction_type`, `min_amount`, `max_amount`, `start_date`, `end_date`). |
| `/api/v1/me/account-applications/*` | Various | `backend/account_application_routes.py` (L62) | **IMPLEMENTED AND VERIFIED**: Dedicated endpoints for drafting, updating, reviewing, submitting, and cancelling new account applications. (Belongs to Account Opening, not ongoing management). |
| *Account Profile / Contact Update* | N/A | *None* | **NOT IMPLEMENTED**: No endpoint exists to update customer profile data (phone, email, address). |
| *Account Status Modification / Freeze* | N/A | *None* | **NOT IMPLEMENTED**: No endpoint exists to alter account status (unlike cards, which have `/api/v1/me/cards/{ref}/freeze`). |
| *Account Statement Generation* | N/A | *None* | **NOT IMPLEMENTED**: No statement download or export endpoint exists. |

### 2.2 Services & Business Logic

- **`services/banking_service.py`**:
  - `get_account_balance(customer_id)` (L252): Generates/ensures public opaque refs (`ensure_account_public_refs`) and returns list of customer accounts joined with `account_applications`. Excludes internal `account_id` and strips `None` fields.
  - `ensure_account_public_refs(conn, customer_id)` (L12): Maps internal integer `account_id` to public format `VSA-{hash}` in memory.
  - `resolve_customer_account_conn(conn, customer_id, account_ref)` (L45): Resolves public `account_ref` back to internal account record scoped to `customer_id`.
  - `get_customer_profile(customer_id)` (L192) & `get_customer_profile_by_key(customer_key)` (L206): Fetches `customer_id`, `customer_key`, `name`, `email`, `phone`, `monthly_income`.
  - *Missing in `banking_service.py`*: No functions to update customer profile, update account status, set account limits, or manage account settings.

### 2.3 Database Schema & Models

- **`accounts` Table (`services/database.py` L266–275)**:
  ```sql
  CREATE TABLE IF NOT EXISTS accounts (
      account_id INTEGER PRIMARY KEY AUTOINCREMENT,
      customer_id INTEGER NOT NULL,
      account_number TEXT UNIQUE NOT NULL,
      account_type TEXT NOT NULL,
      balance REAL DEFAULT 0,
      status TEXT DEFAULT 'ACTIVE',
      FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
  );
  ```
  *(Note: Migrations in `services/database.py` also add `opened_at TEXT` and `source_application_id INTEGER`).*
- **`customers` Table (`services/database.py` L256–264)**:
  ```sql
  CREATE TABLE IF NOT EXISTS customers (
      customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
      customer_key TEXT UNIQUE NOT NULL,
      name TEXT NOT NULL,
      email TEXT UNIQUE,
      phone TEXT,
      monthly_income REAL DEFAULT 0,
      password_hash TEXT,
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP
  );
  ```
- **Schema Findings**:
  - `accounts` lacks metadata columns for currency code, interest rate, branch/IFSC, daily withdrawal/transfer limits, freeze reason, or closed timestamp.
  - `customers` lacks an address line, city, state, pin code, or KYC tier column (KYC documents live in `account_application_documents` and `account_applications`).
  - No audit log table exists for tracking account management state transitions or profile modifications.

---

## 3. Feature-by-Feature Implementation Status

### 3.1 Account Information
- **View Account Details**: **IMPLEMENTED AND VERIFIED** via `GET /api/v1/me/accounts` and `GET /api/v1/me/context`.
- **Account Number & Type**: **IMPLEMENTED AND VERIFIED**. Account numbers are securely masked to `••••XXXX` on all self-service endpoints. Supported types include `SAVINGS`, `SALARY`, and `CURRENT`.
- **Available and Current Balance**: **IMPLEMENTED AND VERIFIED**. Stored as `REAL` and exposed as float in `balance` and aggregated in `my_balance`.
- **Account Status**: **IMPLEMENTED AND VERIFIED**. Displayed in API and UI pill badges (defaults to `ACTIVE`).
- **Account-Specific Transactions**: **PARTIALLY IMPLEMENTED**. Transactions can be queried customer-wide, but cannot be filtered down to an individual account reference.
- **Multiple Accounts**: **IMPLEMENTED AND VERIFIED**. Both backend queries and frontend layouts dynamically iterate over multiple accounts for a single customer.

### 3.2 Account Management Operations
- **Customer Contact Detail Updates**: **NOT IMPLEMENTED**. No service or endpoint exists to update `phone` or `email`.
- **Address Updates**: **NOT IMPLEMENTED**. No address fields exist on `customers`.
- **Account Status / Lifecycle Management**: **NOT IMPLEMENTED**. No ability to freeze, block, or close an account. While `"close my account"` is caught by keyword routing in `RuleBasedIntentRouter`, it routes to `confirmation_required` which returns `CONFIRMATION_FLOW_UNAVAILABLE` without taking action.
- **Account Settings & Limits**: **NOT IMPLEMENTED**. No controls for ATM limits, POS limits, or international transactions.
- **Account Statements & Service Requests**: **NOT IMPLEMENTED**. No facility to generate statement PDFs, request chequebooks, or update account nominees.

### 3.3 Security, Authorization & Customer Isolation
- **Authentication**: **IMPLEMENTED AND VERIFIED**. All customer self-service endpoints require `get_authenticated_principal` from `backend/auth.py`.
- **Customer Ownership Enforcement**: **IMPLEMENTED AND VERIFIED**. Identity is strictly derived from the authenticated session (`principal.customer_key`). Querying `/api/v1/me/accounts?customer_key=demo-priya` while authenticated as Arjun completely ignores the query parameter and returns Arjun's data.
- **Internal Identifier Masking**: **IMPLEMENTED AND VERIFIED**. Database primary keys `customer_id` and `account_id` are completely excised from HTTP response bodies. Accounts use ephemeral opaque public references (`VSA-xxxx`).
- **Audit Logging**: **NOT IMPLEMENTED** for account operations. (Security event notifications exist for cards and loans in `services/banking_service.py`, but not for accounts).

---

## 4. Vaani AI Integration Audit (Groq-Based Assistant)

### 4.1 Intent Identification & Routing
- In `services/assistant_service.py` (`RuleBasedIntentRouter` L3400–3488):
  - Intent `account_balance` matches keywords: `"balance"`, `"ಬ್ಯಾಲೆನ್ಸ್"`, `"ಬಾಕಿ"`, `"शेष"`, `"बैलेंस"`.
  - Intent `confirmation_required` matches: `"close my account"`, `"transfer money"`.
  - Banking queries default to `get_account_balance`, `get_recent_transactions`, and `search_transactions`.
- In `services/agent_tools.py`:
  - `get_account_balance` (L245, L799): Read-only tool permitted for LLM invocation. Customer identity is injected exclusively via `principal.customer_key`, preventing prompt-injection identity escalation.
  - `get_customer_profile` (L241, L794): Read-only tool returning customer name and monthly income with sensitive fields redacted.
  - **Missing Assistant Tools**: There are **no tools** defined for account status change, profile update, statement generation, or account settings.

### 4.2 Multi-Language & Speech Evaluation (EN / HI / KN)
- **Speech Recognition (Gnani Prisma v3)**: Correctly transcribes balance and account inquiries across English, Hindi, and Kannada.
- **Speech Synthesis (Gnani Timbre v2.5)**:
  - Concise spoken narration is generated by `_build_spoken_banking_response` in `services/assistant_service.py` (L7438–7455) for single-account balance queries (e.g., *"Your active Savings Account balance is ₹1,250.50"* / *"ನಿಮ್ಮ ಉಳಿತಾಯ ಖಾತೆಯ ಬಾಕಿ ₹1,250.50"* / *"आपके बचत खाते का बैलेंस ₹1,250.50 है"*).
  - Multi-account balances are also formatted concisely for voice output to prevent synthesis timeouts.

### 4.3 Confirmation & Guardrails
- If a user asks the assistant to perform a mutative account operation (such as `"close my account"`), the system routes to `confirmation_required`:
  ```python
  tool_result = ToolExecutionResult(
      status="failed",
      summary="No action was taken. State changes require explicit confirmation.",
      error_code="CONFIRMATION_FLOW_UNAVAILABLE",
  )
  ```
- The assistant properly responds in the customer's language informing them that action execution is not available in this version. No accidental unconfirmed state mutation occurs.

---

## 5. Frontend Audit

File: `frontend/app.py` (Lines 694–790, `page == "Accounts"`)

1. **Active Accounts Grid**:
   - Renders visually refined summary cards using `var(--primary-violet)` and status pill tags.
   - Displays masked account number, formatted balance in INR, account type, opening timestamp, and source application reference.
2. **Account Directory Table**:
   - Displays a structured `st.dataframe` containing all active customer accounts.
3. **Empty State**:
   - If no accounts exist, renders an informational banner with a direct navigation button to the **Account Opening Assistant**.
4. **Planned / Mock Sections**:
   - **Link External Bank Account (RBI NBFC-AA)**: Informational UI banner explaining Account Aggregator consent integration as a planned capability.
   - **Customer KYC Status**: Surfaces KYC document upload progress and verification badge from the application service.
5. **Missing Frontend Controls**:
   - No interactive forms or modals for customer profile editing.
   - No buttons or triggers for account freeze, statement download, or limit adjustment.

---

## 6. Test Coverage & Execution Results

### 6.1 Test Suites Audited

1. **`backend/test_customer_routes.py`**:
   - `test_self_service_routes_scope_identity_and_mask_sensitive_fields`: Validates `/api/v1/me/accounts` and `/api/v1/me/balance`, confirming sensitive IDs are absent and numbers masked.
   - `test_unauthenticated_and_invalid_customer_query`: Verifies HTTP 401 on unauthenticated access and verifies query parameter tampering cannot access another customer's accounts.
   - *Result*: **PASSED** (`4/4` tests pass in isolated test runner).
2. **`backend/test_auth.py`**:
   - Validates that `get_account_balance` and `get_customer_profile` tools cannot be invoked with cross-customer keys.
   - *Result*: **PASSED** (`7/7` tests pass in isolated test runner).
3. **`backend/test_assistant_service.py` & `backend/test_llm_integration.py`**:
   - Verifies tool declarations, forced function-calling constraints, and prompt-injection resistance for `get_account_balance`.
   - *Result*: **PASSED**.

### 6.2 Test Execution Evidence (Isolated Runner)
```bash
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_customer_routes backend.test_auth
```
- **Selected**: 11 tests
- **Failures**: 0
- **Errors**: 0
- **Skipped**: 0
- **Duration**: ~6.2s
- **Database Used**: Disposable SQLite temp database (workspace DB untouched).

---

## 7. Gaps, Bugs & Security Vulnerabilities

### Functional Gaps (High Priority)
1. **Lack of Account Management Mutation APIs**: There are no operational endpoints to update profile details, change phone/email, or update address.
2. **Missing Account Freeze / Status Lifecycle**: Unlike cards (`/api/v1/me/cards/{ref}/freeze`), there is no mechanism to freeze or restrict an account in suspected fraud cases.
3. **No Account-Specific Transaction Scoping**: A customer with multiple accounts (e.g. Salary + Current) cannot filter transactions by `account_ref`.
4. **No Account Statements / Exports**: Customers cannot download periodic statements (PDF/CSV) for a specific account.

### Architectural & Schema Observations (Medium Priority)
1. **No Dedicated Address Entity**: The `customers` table does not store physical address data. While KYC documents collect proof of address, the verified address is not normalized into the customer profile.
2. **No Account Operational Limits**: The schema does not support per-account transaction limits (e.g., daily UPI limit, IMPS limit).
3. **Lack of Account Audit Logging**: Card freeze and loan payments log security events; account-level events currently have no dedicated audit log table or telemetry.

### Security Assessment (Low Risk / Safe Status)
- Cross-customer account access is **prevented** by server-enforced `CustomerPrincipal`.
- Full account numbers and primary keys are **masked** from all API surfaces.
- Prompt injection cannot force the assistant to alter account state because no mutative account tools exist and destructive requests trigger `confirmation_required`.

---

## 8. Prioritized Remediation & Implementation Roadmap

```mermaid
flowchart TD
    subgraph Phase 1: Account Read Enhancements
        A1[Add account_ref query param to /transactions] --> A2[Add GET /api/v1/me/accounts/account_ref detail endpoint]
        A2 --> A3[Expose Account Statements CSV/PDF download]
    end

    subgraph Phase 2: Profile & Contact Management
        B1[Add Address & Contact fields to customers table] --> B2[Implement POST/PATCH /api/v1/me/profile]
        B2 --> B3[Add OTP verification for contact updates]
    end

    subgraph Phase 3: Account Lifecycle & Security
        C1[Add Account Freeze/Block endpoint with OTP challenge] --> C2[Implement Account Audit Logging table]
        C2 --> C3[Integrate Account Management tools into Vaani AI]
    end

    Phase 1 --> Phase 2 --> Phase 3
```

1. **Phase 1: Account Read Enhancements & Detail Scoping**
   - Add `account_ref` filter parameter to `GET /api/v1/me/transactions` and `/search`.
   - Implement `GET /api/v1/me/accounts/{account_ref}` with detailed metadata (branch, IFSC, opening date).
   - Implement account statement export (CSV / PDF format) for selected date ranges.
2. **Phase 2: Profile & Contact Management**
   - Add migration for address and communication preferences in `customers` table.
   - Implement authenticated endpoints for profile updates (`PATCH /api/v1/me/profile`).
   - Require step-up confirmation or OTP challenge for sensitive updates (phone/email changes).
3. **Phase 3: Account Lifecycle, Security & AI Actions**
   - Introduce account freeze / unfreeze endpoints matching existing card security patterns.
   - Introduce account-level audit logging.
   - Define read/action tools in `services/agent_tools.py` for account management and expose through Vaani AI with confirmation flows.

---

## 9. Verification Sign-Off

### Database Integrity Verification
- **Database Path**: `data/vaanishield.db`
- **Initial File Size**: `3,731,456` bytes
- **Final File Size**: `3,731,456` bytes (`UNCHANGED`)
- **Initial SHA-256**: `CB38034493ACE4C54FE4F438CB105509DBB72537C202737E81732BC021E816AB`
- **Final SHA-256**: `CB38034493ACE4C54FE4F438CB105509DBB72537C202737E81732BC021E816AB` (`UNCHANGED`)

### Git Working Tree Integrity
- **Modified & Untracked Files Count Before Audit**: `383`
- **Modified & Untracked Files Count After Audit**: `384` (increment of `+1` representing solely this audit report `reports/account_management_comprehensive_audit.md`).
- **Git State**: No staging, commits, resets, cleanups, or code alterations were executed.

