# VAANISHIELD 2.0 — LOAN MANAGEMENT TASK 1
## Existing Functionality Audit (Read-Only Technical Inspection)

**Report Date:** November 14, 2026  
**Auditor:** Senior Banking Software Architect & Security Engineer  
**Mode:** STRICT READ-ONLY INSPECTION  
**Target Repository:** `VaaniShield 2.0` (FastAPI / Streamlit / SQLite / Groq `openai/gpt-oss-20b` / Gnani Prisma V3 / Gnani Timbre V2.5)

---

## 1. Executive Summary

### 1.1 Overview
An exhaustive, read-only architectural and code-level audit was conducted on the existing Loan Management implementation within the VaaniShield codebase. The audit inspected the SQLite database schemas, database records, backend REST APIs, service orchestration logic, agent tooling, conversational pipeline, frontend UI components, speech rendering layers, security posture, and the existing test suite.

### 1.2 Maturity Assessment
The current Loan Management capability is assessed as **Tier-1 Prototype / Read-Only Display (Maturity Level: 1.5 / 5.0)**:
- **Presentation:** The frontend provides styled CSS card representations of active and closed loans with progress bars, but the rendering relies on hardcoded fallback values (`"05 Dec 2026"`, `"₹13,080.00"`, `"15 Aug 2025"`) that leak demo data across users.
- **Backend API:** Only a single read endpoint (`GET /api/v1/customer/loans`) exists. All internal identifiers are stripped from the response, leaving the client with zero references (`loan_id` or opaque `loan_ref`) to identify individual facilities.
- **Transactional Capabilities:** **Zero**. There are no endpoints, services, or UI components for EMI repayment, loan prepayment, foreclosure, document downloading, loan statement generation, or new loan applications.
- **Conversational Intelligence:** The assistant can fetch loan records via `get_loan_details` and provides multilingual text/voice formatting in English, Kannada, and Hindi. However, conversational intent routing has critical architectural flaws: all EMI calculation queries ("Calculate EMI...") incorrectly route to `get_loan_details`, and if `calculate_emi` is planned by the multi-read assistant, it crashes with a `KeyError: 'calculate_emi'` in `_MULTI_READ_LABELS` and validation failure in `_validate_multi_read_result`.

### 1.3 Key Strengths
1. **Isolated Data Ownership:** Database queries in `services/banking_service.py` (`get_loan_details`) join `loans` with `accounts` using parameterized SQL queries scoped strictly to the customer's authenticated identifier (`WHERE a.customer_id = ?`).
2. **Robust Multilingual Speech Formatting:** `AssistantOrchestrator._format_loan_details` provides structured responses in English, Kannada, and Hindi, and `prepare_text_for_tts` converts Indian financial figures into natural spoken words (e.g., ₹25,00,000 into "twenty-five lakh rupees" or "25 ಲಕ್ಷ ರೂಪಾಯಿ").
3. **Dynamic EMI Recovery in Service:** When `monthly_emi` is `NULL` in the database (as with Priya Nair and Rahul Verma), `get_loan_details()` dynamically computes the authoritative EMI using `calculate_emi()` rather than returning empty values.

### 1.4 Critical Gaps & Risks
1. **Hardcoded Fallbacks in Frontend:** In `frontend/app.py` (lines 1507, 1513, 1569), missing `next_emi_date` falls back to `"05 Dec 2026"`, missing `monthly_emi` falls back to `"₹13,080.00"`, and missing `completion_date` falls back to `"15 Aug 2025"`. When Priya Nair or Rahul Verma logs in, they see Arjun Sharma's fallback dates.
2. **Missing Opaque Facility Identifiers:** `GET /api/v1/customer/loans` strips `loan_id` but provides no replacement `loan_ref` (unlike cards which have `card_ref`). No subsequent operations (repay, schedule, statement) can be initiated without an identifier.
3. **Intent Router Collision & Multi-Read Failure:** In `services/assistant_service.py`, `RuleBasedIntentRouter` routes any query containing `"emi"` or `"loan"` to `get_loan_details`. A request like *"Calculate EMI for ₹5,00,000 at 10.5% for 3 years"* returns the user's existing loans instead of calculating the requested hypothetical EMI. Furthermore, `calculate_emi` is missing from `_MULTI_READ_LABELS`, causing an unhandled `KeyError` during multi-read aggregation.
4. **No Repayment or Schedule Infrastructure:** There are no database tables or schemas for tracking loan repayment schedules, installments, transaction-to-loan links, or payment receipts.
5. **Incomplete Seed Data:** Seed records in `services/seed_data.py` only populate 6 columns, leaving `monthly_emi`, `remaining_tenure_months`, `next_emi_date`, and `completion_date` as `NULL` for Priya Nair and Rahul Verma.

---

## 2. Database Schema & Seed Data Inspection

### 2.1 Table Definition: `loans`
Inspected from `data/vaanishield.db` and defined in `services/database.py` (lines 283-298):

```sql
CREATE TABLE IF NOT EXISTS loans (
    loan_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    loan_type TEXT NOT NULL,
    principal_amount REAL NOT NULL,
    interest_rate REAL NOT NULL,
    tenure_months INTEGER NOT NULL,
    outstanding_amount REAL,
    status TEXT DEFAULT 'ACTIVE',
    monthly_emi REAL,
    remaining_tenure_months INTEGER,
    next_emi_date TEXT,
    completion_date TEXT,
    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
);
```

### 2.2 Schema Telemetry & PRAGMA Verification
```text
PRAGMA table_info(loans):
(0, 'loan_id', 'INTEGER', 0, None, 1)                  -- Primary Key
(1, 'account_id', 'INTEGER', 1, None, 0)                -- FK to accounts(account_id)
(2, 'loan_type', 'TEXT', 1, None, 0)                   -- e.g. 'PERSONAL', 'HOME', 'EDUCATION'
(3, 'principal_amount', 'REAL', 1, None, 0)            -- Sanctioned amount
(4, 'interest_rate', 'REAL', 1, None, 0)               -- Annual percentage rate (e.g. 11.5)
(5, 'tenure_months', 'INTEGER', 1, None, 0)            -- Total term in months
(6, 'outstanding_amount', 'REAL', 0, None, 0)          -- Current unpaid balance
(7, 'status', 'TEXT', 0, "'ACTIVE'", 0)                -- 'ACTIVE', 'CLOSED'
(8, 'monthly_emi', 'REAL', 0, None, 0)                 -- Stored monthly installment
(9, 'remaining_tenure_months', 'INTEGER', 0, None, 0)  -- Unpaid months left
(10, 'next_emi_date', 'TEXT', 0, None, 0)              -- YYYY-MM-DD
(11, 'completion_date', 'TEXT', 0, None, 0)            -- YYYY-MM-DD (for closed loans)

PRAGMA foreign_key_list(loans):
(0, 0, 'accounts', 'account_id', 'account_id', 'NO ACTION', 'NO ACTION', 'NONE')

PRAGMA index_list(loans):
[No secondary indexes found on loans]
```

### 2.3 Actual Synthetic Loan Records in `data/vaanishield.db`

| Loan ID | Customer | Account Number | Facility Type | Principal | Rate | Tenure | Outstanding | Status | Stored EMI | Rem. Tenure | Next Due Date | Completion Date |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **7** | Arjun Sharma (CID 4) | `VS10000001` | `PERSONAL` | ₹5,00,000 | 11.5% | 48m | ₹3,20,000 | `ACTIVE` | ₹13,080.00 | 32m | `2026-12-05` | `NULL` |
| **8** | Arjun Sharma (CID 4) | `VS10000001` | `EDUCATION` | ₹8,00,000 | 9.5% | 60m | ₹0 | `CLOSED` | ₹0.00 | 0m | `NULL` | `2025-08-15` |
| **5** | Priya Nair (CID 5) | `VS10000002` | `HOME` | ₹25,00,000 | 8.5% | 240m | ₹23,00,000 | `ACTIVE` | `NULL` *(Calc: ₹21,695.58)* | `NULL` | `NULL` | `NULL` |
| **6** | Rahul Verma (CID 6) | `VS10000003` | `PERSONAL` | ₹2,00,000 | 12.0% | 36m | ₹1,50,000 | `ACTIVE` | `NULL` *(Calc: ₹6,642.86)* | `NULL` | `NULL` | `NULL` |

### 2.4 Data Gaps & Inconsistencies
1. **Missing Repayment History / Schedule Table:** The database has no `loan_repayments` or `loan_schedules` table. No audit trail exists for past EMIs paid, breakdown of principal vs. interest components, penal charges, or payment transaction IDs.
2. **Missing Loan Applications Table:** No `loan_applications` table exists to support customer self-service loan requests.
3. **Seed Data Incompleteness (`services/seed_data.py` lines 326-342):**
   ```python
   loans = [
       (account_ids[0], "EDUCATION", 500000, 9.5, 60, 420000),
       (account_ids[1], "HOME", 2500000, 8.5, 240, 2300000),
       (account_ids[2], "PERSONAL", 200000, 12.0, 36, 150000),
   ]
   ```
   The seed script completely omits `monthly_emi`, `remaining_tenure_months`, `next_emi_date`, and `completion_date` from insertion. Priya Nair and Rahul Verma's loans were left in this incomplete state. Arjun Sharma's records contain extended data only because of ad-hoc database updates in prior testing.
4. **No Direct Customer Relationship:** `loans` references `accounts(account_id)`, not `customers(customer_id)`. While linked via accounts, if a customer has multiple accounts, loans are tied strictly to an individual account.

---

## 3. Backend Route Inventory

### 3.1 Existing Loan Routes

| Route | Method | File & Line | Auth Requirement | Request Model | Response Model | Description |
| :--- | :---: | :--- | :--- | :---: | :---: | :--- |
| `/api/v1/customer/loans` | `GET` | `backend/customer_routes.py#L276-L279` | `CustomerPrincipal` (Bearer token) | None | `list[SelfServiceLoan]` | Returns authenticated customer's loans with `loan_id` stripped. |
| `/api/customers/{customer_ref}/loans` | `GET` | `backend/main.py#L271-L277` | Public / Query | Path Param | `list[dict]` | Legacy unauthenticated/demo route; strips `loan_id`. |
| `/api/context/{customer_ref}` | `GET` | `backend/main.py#L380-L400` | Public / Query | Path Param | `dict` | Legacy customer context route; bundles loans with `loan_id` stripped. |

### 3.2 Response Payload Analysis
When calling `GET /api/v1/customer/loans`, the backend returns:
```json
[
  {
    "loan_type": "PERSONAL",
    "principal_amount": 500000.0,
    "interest_rate": 11.5,
    "tenure_months": 48,
    "outstanding_amount": 320000.0,
    "status": "ACTIVE",
    "monthly_emi": 13080.0,
    "remaining_tenure_months": 32,
    "next_emi_date": "2026-12-05",
    "completion_date": null
  }
]
```
**Critical Defect:** Because line 279 executes `{key: value for key, value in row.items() if key != "loan_id"}`, the client receives **NO IDENTIFIER**. It is impossible for the client to refer to this specific loan facility in subsequent API requests.

### 3.3 Missing Backend Routes Required for Complete Loan Management
- `GET /api/v1/customer/loans/{loan_ref}` — Get detailed status and statement metadata for a specific loan.
- `GET /api/v1/customer/loans/{loan_ref}/schedule` — Retrieve full amortization / repayment schedule.
- `POST /api/v1/customer/loans/{loan_ref}/pay` — Pay upcoming monthly EMI from account balance.
- `POST /api/v1/customer/loans/{loan_ref}/prepay` — Make partial prepayment towards principal.
- `POST /api/v1/customer/loans/{loan_ref}/foreclose` — Request loan foreclosure and full settlement.
- `POST /api/v1/customer/loans/calculate-emi` — Public/authenticated standalone EMI calculator endpoint.
- `GET /api/v1/customer/loans/eligibility` — Check pre-approved loan eligibility based on income/transactions.
- `POST /api/v1/customer/loans/apply` — Apply for a new loan facility.
- `GET /api/v1/customer/loans/{loan_ref}/statement` — Download/generate PDF loan repayment statement.

---

## 4. Service & Model Inventory

### 4.1 `services/banking_service.py`

#### 1. `get_loan_details(customer_id)` (lines 427-488)
- **Input:** `customer_id: int | str` (resolves string references via `get_customer_profile_by_reference`).
- **SQL Execution:** Parameterized query joining `loans l JOIN accounts a ON l.account_id = a.account_id WHERE a.customer_id = ?`.
- **Dynamic Fallback:**
  ```python
  if item.get("monthly_emi") is None and item.get("principal_amount") and item.get("tenure_months"):
      try:
          item["monthly_emi"] = calculate_emi(
              float(item["principal_amount"]),
              float(item.get("interest_rate", 0)),
              int(item["tenure_months"]),
          )
      except Exception:
          item["monthly_emi"] = None
  ```
- **Return Value:** List of raw dictionary objects containing `l.loan_id`, `l.loan_type`, `l.principal_amount`, `l.interest_rate`, `l.tenure_months`, `l.outstanding_amount`, `l.status`, `l.monthly_emi`, `l.remaining_tenure_months`, `l.next_emi_date`, `l.completion_date`.
- **Limitation:** Does not generate opaque reference tokens (like `loan_ref`).

#### 2. `calculate_emi(principal, annual_interest_rate, tenure_months)` (lines 495-515)
- **Mathematical Formula:** Standard reducing balance formula:
  $$\text{EMI} = \frac{P \cdot r \cdot (1 + r)^n}{(1 + r)^n - 1}$$
  where $r = \frac{\text{annual\_rate}}{12 \times 100}$ and $n = \text{tenure\_months}$.
- **Input Validation:** Enforces $P > 0$, $n > 0$, and $\text{rate} \ge 0$. Handles $0\%$ interest edge case ($P / n$).
- **Return Value:** `round(emi, 2)` as a Python `float`.

### 4.2 Models in `backend/api_models.py`

#### 1. `SelfServiceLoan` (lines 557-568)
```python
class SelfServiceLoan(ContractModel):
    loan_type: str
    principal_amount: float = Field(ge=0)
    interest_rate: float = Field(ge=0)
    tenure_months: int = Field(gt=0)
    outstanding_amount: float | None = Field(default=None, ge=0)
    status: str
    monthly_emi: float | None = Field(default=None, ge=0)
    remaining_tenure_months: int | None = Field(default=None, ge=0)
    next_emi_date: str | None = None
    completion_date: str | None = None
```
*Gap:* Has no `loan_id` or `loan_ref` field.

#### 2. `LoanSummary` (lines 610-618)
```python
class LoanSummary(ContractModel):
    loan_id: str
    loan_type: str
    principal_amount: float = Field(ge=0)
    interest_rate: float = Field(ge=0)
    tenure_months: int = Field(gt=0)
    outstanding_amount: float | None = Field(default=None, ge=0)
    status: str
```
*Status:* Defined in schema contract, but **completely unused** in any customer router endpoint.

#### 3. `LoanListResponse` (lines 624-626)
```python
class LoanListResponse(ContractModel):
    items: list[LoanSummary]
```
*Status:* Defined in schema contract, but **completely unused**.

---

## 5. Frontend Feature Inventory

### 5.1 Architecture & Component Mapping
- **File:** `frontend/app.py` (lines 1378-1614)
- **Navigation:** Under `Banking Information` -> Sub-navigation `Loans`.
- **API Client:** `frontend/api_client.py#L411-L412`:
  ```python
  def get_my_loans(self):
      return self._json("GET", "/api/v1/me/loans")
  ```

### 5.2 Visual Rendering & Layout
1. **Active Loans Display:** Renders `.fintech-loan-card.active-loan` containing:
   - Header: Facility type badge (`PERSONAL LOAN`, `HOME LOAN`), outstanding balance (`₹3,20,000.00 Outstanding`), status pill (`ACTIVE`), and monthly EMI callout (`₹13,080.00`).
   - Details Grid: Original Principal, Interest Rate (% p.a.), Tenure (remaining vs original), and Next EMI Due Date.
   - Progress Bar: `st.progress(pct_repaid / 100.0)` showing repayment percentage and repaid vs total principal.
2. **Closed Loans Display:** Renders `.fintech-loan-card.closed-loan` with status `CLOSED`, `₹0.00 Fully Repaid & Closed`, Sanctioned Principal, Historical Interest Rate, Original Tenure, and Settlement Date.

### 5.3 Critical Hardcoded Fallbacks in `frontend/app.py`
In `frontend/app.py`, the following fallback values are hardcoded directly into the UI rendering logic:
- **Line 1507:** `next_emi = loan.get("next_emi_date") or "05 Dec 2026"`
  *Impact:* Priya Nair and Rahul Verma have `next_emi_date = NULL`. The UI falsely tells them their next EMI is due on `"05 Dec 2026"`!
- **Line 1513:** `emi_label = money(emi) if emi else "₹13,080.00"`
  *Impact:* If `monthly_emi` is absent, the UI displays Arjun's EMI (`₹13,080.00`).
- **Line 1565:** `loan_type = loan.get("loan_type", "EDUCATION").upper()`
- **Line 1569:** `completion_date = loan.get("completion_date") or "15 Aug 2025"`
  *Impact:* Any closed loan without a recorded settlement date displays Arjun's closed loan date (`15 Aug 2025`).

### 5.4 Missing UI Elements
- **No EMI Repayment Action:** Users cannot pay their upcoming EMI from their account balance.
- **No Amortization / Repayment Schedule:** No table showing monthly breakdown of past or future EMIs.
- **No Loan Calculator:** No interactive slider/widget for calculating EMIs for new loan amounts.
- **No Loan Application:** No button or modal to apply for a personal/home/vehicle loan.
- **No Loan Statements:** No download option for interest certificates, provisional certificates, or NOC.

---

## 6. Vaani AI Conversational Capabilities

### 6.1 Tool Definitions in `services/agent_tools.py`
```json
{
  "name": "get_loan_details",
  "description": "Retrieve the customer's loan details, including active/closed loans, monthly EMI, next EMI due date, remaining tenure, and outstanding amount."
},
{
  "name": "calculate_emi",
  "description": "Calculate the EMI for a hypothetical loan.",
  "parameters": {
    "principal": "number",
    "annual_interest_rate": "number",
    "tenure_months": "integer"
  }
}
```

### 6.2 Tool Execution & Security Issue in `agent_tools.py`
In lines 864-866 of `services/agent_tools.py`:
```python
elif tool_name == "get_loan_details":
    validate_arguments(arguments, [])
    return get_loan_details(customer_id)
```
Unlike cards (which redact cardholder data and strip numeric IDs), `get_loan_details` returns internal database integer IDs (`loan_id: 7`) directly into the agent context.

### 6.3 Tool Routing & Formatting Defects in `services/assistant_service.py`
1. **Keyword Collision in `RuleBasedIntentRouter` (line 3286):**
   ```python
   ("banking", "loan_details", ("loan", "emi", "ಸಾಲ", "ಲೋನ್", "लोन", "ईएमआई", "कर्ज")),
   ```
   `RuleBasedIntentRouter` does not contain `calculate_emi` in its rules table. Whenever a user says *"Calculate EMI for ₹5,00,000 at 10.5% for 3 years"*, the router matches `"emi"` and routes to `get_loan_details`, completely discarding the calculation request!
2. **Missing `calculate_emi` in `_MULTI_READ_LABELS` (lines 3324-3340):**
   `_MULTI_READ_LABELS` maps tool names to section headers. `calculate_emi` is missing from this dictionary.
   When `AssistantOrchestrator._format_multi_read_results` executes:
   ```python
   label = _MULTI_READ_LABELS[name]
   ```
   If `name == "calculate_emi"`, it immediately crashes with:
   ```text
   KeyError: 'calculate_emi'
   ```
3. **Validation Failure in `_validate_multi_read_result` (lines 3414-3423):**
   ```python
   if tool_name in list_results:
       return isinstance(value, list) and all(isinstance(row, dict) for row in value)
   return isinstance(value, dict)
   ```
   Because `calculate_emi` returns a `float` (`16251.22`), `isinstance(16251.22, dict)` evaluates to `False`. The pipeline marks the result as:
   `"Unavailable: the returned data could not be validated."`
4. **Data Rejection in `_format_read_value` (line 7024):**
   ```python
   if not isinstance(value, (dict, list)):
       return ["Details are unavailable because the returned data was malformed."]
   ```
   Even if called directly, a float return value from `calculate_emi` produces `"Details are unavailable because the returned data was malformed."`
5. **Hardcoded EMI Due Date Verification (lines 7179-7184):**
   `_ensure_loan_emi_in_response` checks for hardcoded variations of Arjun's due date:
   `"december 5, 2026" in lowered or "dec 5, 2026" in lowered or "05-12-2026" in lowered`.
   Furthermore, line 7170 takes `primary = active_loans[0]`, completely ignoring subsequent active loans if a user has more than one.

---

## 7. Evaluation of the 10 User Prompt Scenarios

| # | Prompt | Detected Language | Current Routing & Tool | Current Response Behavior | Assessment & Status |
| :---: | :--- | :---: | :---: | :--- | :--- |
| **1** | *"Show my active loans and repayment progress"* | `en-IN` | `loan_details` (`get_loan_details`) | Formats personal loan (₹5L, ₹3.2L outstanding, 32 mos remaining, ₹13,080 EMI) and education loan (closed). | **Working** (Read-only) |
| **2** | *"Mera loan EMI kitna hai?"* | `en-IN` / `hi-IN` | `loan_details` (`get_loan_details`) | Formats active EMI details with Hindi labels if requested in Hindi; reports ₹13,080.00 for Arjun. | **Working** (Read-only) |
| **3** | *"ನನ್ನ ಸಾಲದ ವಿವರಗಳನ್ನು ತೋರಿಸಿ"* | `kn-IN` | `loan_details` (`get_loan_details`) | Formats loan details in Kannada ("ಡೆಮೊ ದಾಖಲೆಗಳಲ್ಲಿ ಲಭ್ಯವಿರುವ ಸಾಲದ ವಿವರಗಳು ಇಲ್ಲಿವೆ..."). | **Working** (Read-only) |
| **4** | *"Calculate EMI for ₹5,00,000 at 10.5% for 3 years"* | `en-IN` | `loan_details` (`get_loan_details`) | **BROKEN**: Matches `"emi"` in keyword router and returns user's existing loans instead of calculating EMI. If forced to `calculate_emi`, crashes with `KeyError` or validation failure. | **Defective / Broken** |
| **5** | *"Can I pay my EMI early or prepay part of my loan?"* | `en-IN` | `loan_details` (`get_loan_details`) | Matches `"loan"` and returns raw loan details. No ability to answer prepayment policy or execute early payment. | **Not Implemented** |
| **6** | *"What documents do I need for a home loan?"* | `en-IN` | `loan_details` (`get_loan_details`) | Matches `"loan"` and mistakenly returns the user's active personal loan records instead of policy guidance. | **Defective / Not Implemented** |
| **7** | *"What is my remaining loan tenure?"* | `en-IN` | `loan_details` (`get_loan_details`) | Returns 32 months for Arjun. For Priya/Rahul, accurately notes remaining tenure is unavailable in stored data. | **Partially Working** |
| **8** | *"Show closed loans"* | `en-IN` | `loan_details` (`get_loan_details`) | Returns all loans (both active and closed); does not filter to closed-only loans. | **Partially Working** |
| **9** | *"Check my loans" (Priya Nair)* | `en-IN` | `loan_details` (`get_loan_details`) | Returns Home Loan (₹25L, ₹23L outstanding, calculated EMI ₹21,695.58, no tenure/next EMI date). | **Working with Data Gaps** |
| **10** | *"Check my loans" (Rahul Verma)* | `en-IN` | `loan_details` (`get_loan_details`) | Returns Personal Loan (₹2L, ₹1.5L outstanding, calculated EMI ₹6,642.86, no tenure/next EMI date). | **Working with Data Gaps** |

---

## 8. Voice & Text Speech Support

### 8.1 Speech Preparation (`prepare_text_for_tts`)
In `services/assistant_service.py` (lines 3857-3930), text generated for loan details passes through `prepare_text_for_tts`:
- **Currency Numbers to Words:**
  - `₹500,000.00` $\rightarrow$ *"five lakh rupees"* (`en-IN`), *"5 ಲಕ್ಷ ರೂಪಾಯಿ"* (`kn-IN`), *"5 लाख रुपये"* (`hi-IN`).
  - `₹2,500,000.00` $\rightarrow$ *"twenty-five lakh rupees"* (`en-IN`), *"25 ಲಕ್ಷ ರೂಪಾಯಿ"* (`kn-IN`), *"25 लाख रुपये"* (`hi-IN`).
- **Dates:**
  - `2026-12-05` $\rightarrow$ *"December 05, 2026"*
  - `2025-08-15` $\rightarrow$ *"August 15, 2025"*
- **Punctuation & Pronunciation:** Acronyms like `"EMI"` are pronounced clearly without stuttering.

### 8.2 Speech Limitations
- When Priya Nair or Rahul Verma asks about their loans, the speech output verbalizes the disclaimer: *"Remaining tenure is not available in the stored loan data."* (or *"ಉಳಿದ ಸಾಲದ ಅವಧಿ ದಾಖಲೆಯಲ್ಲಿ ಲಭ್ಯವಿಲ್ಲ"*).
- The TTS engine receives no structured information about loan interest type (fixed vs floating) or amortization schedule.

---

## 9. Security & Architecture Assessment

### 9.1 Authentication & Isolation
- **Customer Identity Derivation:** All backend customer routes derive customer identity strictly from the verified session principal:
  ```python
  def my_loans(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
      rows = get_loan_details(_customer_id(principal))
  ```
- **Cross-Customer Isolation (IDOR Prevention):** `services/banking_service.py` enforces customer boundaries at the database layer via `WHERE a.customer_id = ?`. A customer cannot query another customer's loans through the API.
- **SQL Injection Prevention:** All SQL queries in `banking_service.py` use SQLite parameterized queries (`?` placeholders). No string interpolation was found.

### 9.2 Identifier Exposure & Privacy
- **Internal ID Exposure in Tools:** In `services/agent_tools.py`, `get_loan_details` passes internal autoincrement integer `loan_id` to the LLM agent.
- **Missing Opaque Tokenization:** Unlike the Card module which implements `card_ref` (opaque UUID/HMAC-based identifier) and strips internal `card_id`, the Loan module has no `loan_ref`.
- **API Stripping Without Replacement:** `backend/customer_routes.py` removes `loan_id` before sending responses to the client, but because it introduces no public reference token, the client cannot execute any target action on a specific loan.

### 9.3 Notification Architecture
In `services/notification_service.py` (lines 44-77):
- Loan EMI reminders are generated with category `loan_emi`.
- **Defect:** Notifications are only scheduled if `status == "ACTIVE" and loan.get("next_emi_date") and loan.get("monthly_emi")`.
- Because Priya Nair and Rahul Verma have `NULL` values for `next_emi_date`, **neither customer receives EMI payment reminders**.

---

## 10. Existing Test Coverage & Execution Results

### 10.1 Test Inventory

| Test File | Target Functionality | Status |
| :--- | :--- | :---: |
| `backend/test_customer_routes.py#L137` | `test_cards_loans_and_financial_metrics_preserve_existing_calculations` | **PASS** |
| `backend/test_assistant_service.py#L217` | `test_balance_transactions_and_loans_render_as_separate_structured_sections` | **PASS** |
| `backend/test_llm_integration.py#L2130` | `test_card_and_loan_questions_select_only_the_matching_owner_scoped_tools` | **PASS** |
| `backend/test_llm_integration.py#L2159` | `test_card_and_loan_tools_return_owner_service_results_without_model_ids` | **PASS** |
| `backend/test_llm_integration.py#L2187` | `test_loan_answer_never_claims_original_tenure_is_remaining` | **PASS** |
| `backend/test_task2_multilingual_intelligence.py#L523` | Multilingual loan routing (`"Mera loan EMI kitna hai?"`) | **PASS** |
| `backend/test_task2b_natural_voice_and_reports.py` | TTS formatting and natural loan speech output | **PASS** |
| `frontend/test_api_client.py#L231` | `get_my_loans()` API transport test | **PASS** |
| `frontend/test_responsive_copilot_layout.py#L48` | Navigation to "Banking Information" -> "Loans" page | **PASS** |

### 10.2 Execution Verification
During this audit, the test suite was executed in read-only mode:
- Customer and assistant unit tests: **27 passed in 4.98s**.
- LLM orchestration and owner-scoped tool tests: **3 passed in 0.69s**.
- Multilingual intelligence tests: **11 passed in 3.84s**.
- Natural voice and speech tests: **8 passed in 0.68s**.
- Frontend API client & layout tests: **38 passed in 10.16s**.

### 10.3 Test Coverage Gaps
1. **Zero EMI Calculator Unit Tests:** No tests verify `calculate_emi` under edge cases ($0\%$ interest, short tenures, high principal).
2. **Zero Tests for `calculate_emi` in Assistant:** No test verifies conversational invocation of `calculate_emi` via the assistant orchestrator.
3. **No Repayment Flow Tests:** No tests exist for loan repayment or balance deduction because the feature does not exist.
4. **No Cross-Customer Loan UI Verification:** Frontend tests only verify DOM existence on Arjun Sharma's profile; no tests verify how the UI renders when `next_emi_date` is `NULL` (Priya Nair, Rahul Verma).

---

## 11. Feature Breakdown Matrices

### 11.1 Fully Implemented Features
1. **Authenticated Loan List Endpoint:** `GET /api/v1/customer/loans` safely authenticates via Bearer token and returns owned loans.
2. **Scoped Database Access:** `get_loan_details(customer_id)` prevents IDOR by binding queries strictly to the customer's account.
3. **Dynamic EMI Calculation:** When stored EMI is absent, `banking_service.py` calculates the monthly installment accurately.
4. **Multilingual Speech Output:** Natural Kannada, Hindi, and English voice rendering of Indian currency amounts for loan details.
5. **No Hallucination of Remaining Tenure:** When tenure is absent (Priya/Rahul), the assistant explicitly states that remaining tenure is not available in the stored data rather than guessing.

### 11.2 Partially Implemented Features
1. **Loan Presentation UI:** Renders cards and progress bars, but displays hardcoded dates and fallback values when database columns are `NULL`.
2. **EMI Notification Generation:** Generates alerts for Arjun Sharma, but fails silently for Priya Nair and Rahul Verma due to missing dates.
3. **Closed Loan Tracking:** Database stores closed loans and the UI renders them, but closed loans cannot be filtered or queried separately via API.

### 11.3 Mocked / Synthetic Features
1. **Frontend Fallback Due Date:** `"05 Dec 2026"` hardcoded in `frontend/app.py#L1507`.
2. **Frontend Fallback EMI Amount:** `"₹13,080.00"` hardcoded in `frontend/app.py#L1513`.
3. **Frontend Fallback Closed Date:** `"15 Aug 2025"` hardcoded in `frontend/app.py#L1569`.
4. **Regex Due Date Fallback:** Hardcoded date string checks (`"december 5, 2026"`, `"05-12-2026"`) in `services/assistant_service.py#L7179-L7184`.

### 11.4 Completely Missing Features
1. **Repayment Schedule & Amortization Table:** No data model or API for monthly payment breakdowns.
2. **EMI Repayment Workflow:** No ability to pay an EMI from savings account balance.
3. **Loan Prepayment & Foreclosure:** No mechanism to reduce principal early or close a facility.
4. **Conversational EMI Calculator:** Assistant cannot execute `calculate_emi` or answer "Calculate EMI for ₹X at Y% for Z months".
5. **Loan Application / Eligibility:** No pre-qualification checks, eligibility scoring, or application submission.
6. **Loan Documents & Statements:** No statement or interest certificate generation.

---

## 12. Concrete Bugs, Risks & Architectural Limitations

| # | Severity | File & Line | Issue Description | Impact |
| :---: | :---: | :--- | :--- | :--- |
| **B1** | **High** | `frontend/app.py#L1507, L1513, L1569` | Hardcoded fallback values (`"05 Dec 2026"`, `"₹13,080.00"`, `"15 Aug 2025"`) used when DB fields are `NULL`. | Priya Nair and Rahul Verma see Arjun Sharma's due date and loan dates in their banking dashboard. |
| **B2** | **High** | `services/assistant_service.py#L3324-L3340` | `calculate_emi` is absent from `_MULTI_READ_LABELS`. | Multi-read plans containing `calculate_emi` crash with unhandled `KeyError: 'calculate_emi'`. |
| **B3** | **High** | `services/assistant_service.py#L3414-L3423` | `_validate_multi_read_result` requires non-list tools to return `dict`. `calculate_emi` returns a `float`. | Multi-read pipeline rejects `calculate_emi` results as invalid/unvalidated data. |
| **B4** | **Medium** | `services/assistant_service.py#L3286` | Keyword router routes all queries with `"emi"` to `loan_details`. | Calculation prompts ("Calculate EMI for ₹5L...") mistakenly return the customer's existing loans instead of calculating the requested EMI. |
| **B5** | **Medium** | `backend/customer_routes.py#L279` | `loan_id` is stripped from `/loans` response without providing an opaque `loan_ref`. | Frontend and clients cannot identify individual loan facilities for subsequent actions. |
| **B6** | **Medium** | `services/agent_tools.py#L864-L866` | Raw integer `loan_id` is returned into agent context. | Inconsistent with security design principle of opaque references (`card_ref`, `account_number`). |
| **B7** | **Medium** | `services/notification_service.py#L48` | EMI notification generator requires non-null `next_emi_date`. | Priya Nair and Rahul Verma receive no payment reminders. |
| **B8** | **Low** | `services/financial_intelligence.py` | Financial intelligence completely ignores loans and EMIs. | Debt-to-income (DTI) and monthly liability burdens are omitted from financial health reports. |

---

## 13. Recommended Implementation Sequence for Loan Management

To evolve VaaniShield's Loan Management into a complete, secure, and production-grade banking module, the following 5-phase engineering roadmap is recommended:

```mermaid
flowchart TD
    P1["Phase 1: Foundation, Opaque References & Seed Repair"] --> P2["Phase 2: Repayment Engine & Amortization Schedules"]
    P2 --> P3["Phase 3: Conversational EMI Calculator & Routing Fixes"]
    P3 --> P4["Phase 4: Frontend UI Enhancements & Self-Service Actions"]
    P4 --> P5["Phase 5: Financial Health, Eligibility & Applications"]
```

### Phase 1: Foundation, Opaque References & Seed Repair
1. **Opaque Facility Token (`loan_ref`):** Implement `loan_ref` generation (e.g., `LN-XXXXXXXX`) for all loans. Return `loan_ref` in API models (`SelfServiceLoan`) and agent tools while keeping database integer IDs hidden.
2. **Repair Seed Data & Database Consistency:** Update `services/seed_data.py` and existing records to populate realistic, consistent `monthly_emi`, `remaining_tenure_months`, and `next_emi_date` for Priya Nair (`2026-12-10`) and Rahul Verma (`2026-12-15`).
3. **Remove Frontend Hardcoded Fallbacks:** Eliminate `"05 Dec 2026"` and `"₹13,080.00"` fallbacks in `frontend/app.py`. Dynamically calculate or show a clean pending/unassigned state when a field is absent.

### Phase 2: Repayment Engine & Amortization Schedules
1. **Repayment Schedule Generation:** Implement a loan schedule calculation service that computes month-by-month principal, interest, and remaining balance.
2. **Repayment Table & Transactions:** Add `loan_repayments` table to record installment payments linked to transactions.
3. **Repayment API Endpoints:** Create `POST /api/v1/customer/loans/{loan_ref}/pay-emi` with confirmation flow (deducts from savings account balance, updates `outstanding_amount` and `remaining_tenure_months`, logs transaction).

### Phase 3: Conversational EMI Calculator & Routing Fixes
1. **Fix Multi-Read & Label Catalog:** Add `"calculate_emi": "EMI Calculation"` to `_MULTI_READ_LABELS`.
2. **Standardize `calculate_emi` Payload:** Return a structured dictionary `{ "principal": float, "annual_interest_rate": float, "tenure_months": int, "monthly_emi": float, "total_payable": float, "total_interest": float }` so it conforms to `_validate_multi_read_result` and `_format_read_value`.
3. **Refine Intent Routing:** Split loan intent into `loan_details` vs. `calculate_emi` vs. `loan_repayment` in `RuleBasedIntentRouter` and `assistant_service.py`.

### Phase 4: Frontend UI Enhancements & Self-Service Actions
1. **Interactive EMI Calculator Widget:** Add an interactive loan calculator on the Loans page with sliders for Principal, Interest Rate, and Tenure.
2. **Schedule Modal / View:** Add a "View Repayment Schedule" modal displaying past and upcoming EMIs.
3. **"Pay EMI" Action Button:** Add a secure button to pay the current due EMI directly from the active loan card.

### Phase 5: Financial Health, Eligibility & Applications
1. **Debt-to-Income (DTI) Integration:** Integrate loan EMI liabilities into `services/financial_intelligence.py` so advisory reports accurately reflect net discretionary income.
2. **Loan Eligibility & Pre-Approval:** Implement pre-approved loan offers based on income and spending habits.
3. **Loan Application Flow:** Implement conversational and form-based loan applications with document verification.

---

## 14. Audit Conclusion & Compliance Check
- **Preservation Check:** All existing modified and untracked files across the repository remain intact.
- **Database Safety:** `data/vaanishield.db` was accessed exclusively via read-only queries; no schemas were modified and no rows were altered or deleted.
- **Execution Rule:** No implementation, modification, or fixes were applied during this audit turn. Awaiting user review and authorization before proceeding with Phase 1 implementation.

