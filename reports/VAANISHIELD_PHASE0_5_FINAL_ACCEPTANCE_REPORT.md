# VaaniShield — Phase 0.5 Final Acceptance Verification Report

**Date:** 2026-11-27  
**Role:** Senior QA & Backend Reliability Verification  
**Verdict:** **PASS (Offline Acceptance Verified)** — All 358 tests across the complete 24-module isolated backend regression suite and all 12 dedicated Phase 0 security remediation tests passed with `0` failures, `0` errors, and `0` skipped. Database and `.env` SHA-256 hashes are byte-for-byte unchanged. Zero live external API calls were made during acceptance verification; live upstream IPO endpoint availability remains unverified until authorized live testing.

---

## 1. Full 24-Module Isolated Backend Regression Verification

### Exact Command Executed
```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests `
  backend.test_phase0_5_correctness_and_market_data `
  backend.test_phase0_security_remediation `
  backend.test_phase1_security_hardening `
  backend.test_assistant_service `
  backend.test_assistant_reliability `
  backend.test_llm_integration `
  backend.test_customer_support_assistant `
  backend.test_conversational_support_assistant `
  backend.test_interrupted_support_workflow `
  backend.test_task1_support_workflow `
  backend.test_task1_regressions `
  backend.test_pending_action_confirmation `
  backend.test_conversations `
  backend.test_conversation_api `
  backend.test_card_operations `
  backend.test_card_replacements `
  backend.test_card_workflow_assistant `
  backend.test_card_assistant `
  backend.test_account_management_phase1 `
  backend.test_account_management_phase2 `
  backend.test_transaction_intelligence_phase1 `
  backend.test_payment_intelligence_phase2 `
  backend.test_loan_phase2b `
  backend.test_provider_egress
```

### Exact Result
- **Total Tests Executed:** `358`
- **Passed:** `358`
- **Failures:** `0`
- **Errors:** `0`
- **Skipped:** `0`
- **Exit Code:** `0`
- **Corrections Required During Acceptance Pass:** None — all 358 tests passed cleanly on the first full-suite run after the Phase 0.5 fixes were completed.
- **Isolation Guarantee:** Executed strictly through `scripts.run_isolated_tests` on a disposable temporary SQLite copy; workspace `data/vaanishield.db` was never opened by SQLite during test execution.

---

## 2. Phase 0 Security Remediation Verification

### Exact Command Executed
```powershell
.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_phase0_security_remediation
```

### Exact Result
- **Total Tests Executed:** `12`
- **Passed:** `12`
- **Failures:** `0`
- **Errors:** `0`
- **Skipped:** `0`
- **Exit Code:** `0`

### Verified Security & Reliability Controls (All 12 Tests Passing)
| Area | Test Method | Result |
|---|---|---|
| **Attachment Ownership (SEC-01)** | `test_sec01_missing_forged_foreign_deleted_expired_and_wrong_conv_attachments_rejected` | PASS |
| **Server-Side Attachment Truth (SEC-01)** | `test_sec01_client_manipulated_extracted_text_is_ignored_and_server_record_is_used` | PASS |
| **Document / PDF Safety Validation (SEC-04)** | `test_sec04_general_pdf_safety_rejects_javascript_and_embedded_files` | PASS |
| **Investigation Ref Grounding (SEC-02)** | `test_sec02_investigation_ref_grounding_accepts_owned_and_blocks_unknown_foreign_and_ungrounded` | PASS |
| **Confirmation & EMI Execution (REL-01)** | `test_rel01_live_llm_mode_registers_dispatches_and_confirms_propose_pay_loan_emi` | PASS |
| **Strict Loan-Type Matching (REL-01)** | `test_rel01_live_llm_unmatched_loan_type_does_not_silently_pick_other_loan` | PASS |
| **Final EMI Loan Closure (REL-01)** | `test_rel01_final_emi_closes_loan_and_completes_schedule` | PASS |
| **Turn-ID Delete Mapping (REL-02)** | `test_rel02_frontend_turn_id_mapping_targets_exact_backend_turn_on_delete` | PASS |
| **Failed Turn Retry w/ Attachment & Redaction (REL-03)** | `test_rel03_failed_turn_with_attachment_and_redacted_card_retries_cleanly` | PASS |
| **Completed Turn Replay Without Re-Execution (REL-04)** | `test_rel04_completed_turn_replay_preserves_pending_action_speech_tools_and_scam_without_reexecution` | PASS |
| **Tool Schemas & Governance Alignment (REL-05)** | `test_rel05_tool_schemas_and_governance_match_handlers` | PASS |
| **Expired Clarification Isolation (REL-08)** | `test_rel08_expired_account_clarification_does_not_hijack_unrelated_question` | PASS |

*(In addition, `backend.test_phase1_security_hardening` and `backend.test_pending_action_confirmation` passed inside the 358-test full backend suite.)*

---

## 3. Database Integrity & Manual-Test Support Ticket Inspection

### File Integrity Verification (SHA-256)
Verified before and after all test runs using PowerShell `Get-FileHash -Algorithm SHA256`:

| File | Pre-Phase 0.5 Baseline SHA-256 | Post-Acceptance SHA-256 | Status |
|---|---|---|---|
| `data/vaanishield.db` | `8FD353DB24E5BE6A78F8FE0475EA668F3B5D07DDC454DC07BB010BF5B413463F` | `8FD353DB24E5BE6A78F8FE0475EA668F3B5D07DDC454DC07BB010BF5B413463F` | **UNCHANGED** |
| `.env` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | **UNCHANGED** |

### Read-Only Inspection of `VS-F31C927B88C90C1B1C5AEF1637ED2047`
Opened strictly with `sqlite3.connect("file:data/vaanishield.db?mode=ro", uri=True)` (no mutation or deletion performed):

- **Database Location:** `c:\Users\cc402\OneDrive\Desktop\vaanishield\data\vaanishield.db`
- **Tables:** `support_cases` (`case_id = 73`) and `support_case_events` (`event_id = 78f7db46-3d3d-43ea-b638-637a280c1811`)
- **Customer Association:**
  - `customer_id`: `4`
  - `customer_key`: `demo-arjun`
  - `name`: `Arjun Sharma`
  - `email`: `arjun@example.com`
- **Ticket Record Fields:**
  - `ticket_ref`: `VS-F31C927B88C90C1B1C5AEF1637ED2047`
  - `conversation_id`: `69e86f31-689c-419f-bd7f-92f17eecdf90`
  - `category` / `issue_type`: `transaction`
  - `priority`: `HIGH`
  - `status`: `OPEN`
  - `origin`: `assistant_confirmed`
  - `is_synthetic_demo`: `1`
  - `language`: `en-IN`
  - `subject`: `"Failed UPI payment issue"`
  - `description`: `"What was my last UPI transaction?"`
  - `created_at` / `updated_at`: `2026-11-27T05:27:25.795545+00:00`
  - `support_case_events`: `from_status=NULL -> to_status='OPEN'`, `actor_type='customer'`, `reason_code='case_created'`

---

## 4. IPO Provider Implementation Audit (`services/market_data/market_data_provider.py`)

Inspected the complete source code of `services/market_data/market_data_provider.py` (531 lines), `services/market_data/market_data_cache.py` (81 lines), and `services/market_data/market_data_service.py` (223 lines). **Zero live external HTTP calls were executed during this verification.**

### Provider-by-Provider Matrix

| Field | `UpstoxIPOProvider` (Priority 1) | `CustomIPOFeedProvider` (Priority 2) | `NSEPublicIPOProvider` (Priority 3 / Default Fallback) |
|---|---|---|---|
| **Provider Name** | `"Upstox IPO API"` | `"Configured Market Data Feed"` (or payload `provider_name`) | `"NSE India Official Public Issues"` |
| **Endpoint(s)** | `GET https://api.upstox.com/v2/ipos` with query params `status` ∈ `("open", "upcoming", "listed", "closed")`, `issue_type` ∈ `("regular", "sme")`, `page_number=1`, `records=30` | `GET <VAANISHIELD_MARKET_DATA_API_URL>` | Warm-up `GET https://www.nseindia.com/market-data/all-upcoming-issues-ipo`, then `GET https://www.nseindia.com/api/ipo-current-issue`, `/api/ipo-upcoming-issue`, `/api/ipo-past-issue` |
| **Authentication** | `Authorization: Bearer <token>` (OAuth bearer token) | Optional `Authorization: Bearer <api_key>` | None (unauthenticated cookie warm-up + browser-like headers; **no WAF/CAPTCHA bypass**) |
| **Required Config (Env Vars)** | `VAANISHIELD_UPSTOX_ACCESS_TOKEN` or `UPSTOX_ACCESS_TOKEN` | `VAANISHIELD_MARKET_DATA_API_URL` (optional `VAANISHIELD_MARKET_DATA_API_KEY`) | Enabled by default unless `VAANISHIELD_ENABLE_NSE_PUBLIC_IPO` ∈ `{"0", "false", "no", "off"}` |
| **Documented & Currently Supported?** | **UNVERIFIED LIVE.** Endpoint path `/v2/ipos` and its 8-query matrix have NOT been verified against live Upstox production API in this offline audit. Upstox OAuth tokens expire daily (3:30 AM IST) and require external token refresh. | Depends on user-supplied licensed/internal vendor feed. | **Unofficial web-portal JSON XHR endpoints** (not an SLA-backed public developer REST API). Frequently subject to Akamai/bot-protection HTTP 401/403 from server IPs; **UNVERIFIED LIVE**. |
| **Rate Limits** | **Not documented in code / not verified live.** Note: makes up to **8 sequential HTTP GET calls** per cache miss (`4 statuses × 2 issue types`), which increases latency and rate-limit exposure on cold refresh. | Vendor-specific (1 GET per cache miss). | **Not officially published** (1 warm-up GET + 3 endpoint GETs per cache miss; prone to IP throttling). |
| **Actually Performs Live HTTP Retrieval?** | **Yes** — uses `requests.Session().get(..., timeout=timeout_seconds)` (default `8.0s`). | **Yes** — uses `requests.Session().get(..., timeout=timeout_seconds)` (default `8.0s`). | **Yes** — uses `requests.Session().get(..., timeout=timeout_seconds)` (default `8.0s`). |
| **Live-Provider Verification Status** | **NOT RUN** (offline verification only; no external calls authorized). | **NOT RUN** (no custom feed URL configured). | **NOT RUN** (offline verification only; no external calls authorized). |

### Error, Timeout, Stale-Cache & Hallucination Handling Audit
- **Timeouts & Network Failures:** Every adapter catches `requests.RequestException` and raises `MarketDataUnavailableError`; non-200 HTTP codes raise `MarketDataUnavailableError`; malformed/non-JSON payloads raise `MarketDataInvalidResponseError` (or `MarketDataUnavailableError` in `NSEPublicIPOProvider` when all 3 endpoints fail).
- **Composite Fallback (`CompositeMarketDataProvider`):** Tries configured adapters in order (`UpstoxIPOProvider` → `CustomIPOFeedProvider` → `NSEPublicIPOProvider`). Logs failures cleanly without leaking secrets and raises `MarketDataUnavailableError` if all fail.
- **Caching & Freshness (`MarketDataCache` + `MarketDataService`):**
  - Fresh hit (`age <= VAANISHIELD_MARKET_DATA_TTL_SECONDS`, default `300s`, clamped `10..1800s`): returns `data_freshness="CACHED"`, `is_stale=False`.
  - Live refresh success: caches snapshot and returns `data_freshness="LIVE"`, `is_stale=False`.
  - Live refresh failure WITH cached entry (`age <= VAANISHIELD_MARKET_DATA_MAX_STALE_SECONDS`, default `3600s`, clamped `60..86400s`): returns `data_freshness="STALE"`, `is_stale=True`, and `format_ipo_response()` prints an explicit **Freshness notice** warning that live refresh failed and the snapshot is **stale** (never labeled live).
  - Live refresh failure WITH no usable cache (cold or expired past `max_stale_seconds`): returns `data_freshness="UNAVAILABLE"`, `items=[]`, and `format_ipo_response()` returns an honest unavailability message directing the user to NSE/BSE official portals—never falling back to LLM memory.
- **Audit Observations / Operational Risks in `market_data_provider.py`:**
  1. `UpstoxIPOProvider.fetch_ipos()` aborts the entire fetch on the first non-200 HTTP status across any of its 8 `(status, issue_type)` requests (e.g., if `status=listed` returns 400/404, valid `status=open` data from earlier loop iterations is discarded).
  2. Neither `UpstoxIPOProvider` nor `NSEPublicIPOProvider` has been verified against live upstream responses yet; schema drift or HTTP 403 blocking from NSE is expected to fall back cleanly to `UNAVAILABLE` rather than returning live IPO rows unless an authorized, live-verified feed is configured.
  3. Because `MarketDataCache` is process-local in-memory, multiple backend workers will not share cache state.

---

## 5. Manual Test Instructions (Signed in as `Arjun Sharma` / `demo-arjun`)

*Current unmodified `data/vaanishield.db` baseline for `Arjun Sharma` (`customer_id=4`):*
- **Accounts:** 1 account — `SAVINGS` (`••••0001`), `ACTIVE`, balance `₹278,354.00`
- **Cards:** 2 cards — Debit ending `1234` (`BLOCKED`, expiry `12/29`), Credit ending `5678` (`ACTIVE`, expiry `08/28`)
- **UPI-tagged transactions:** `0` rows in the unmodified workspace database

Use a **fresh conversation** for each numbered test (except Test 6 which is multi-turn within one conversation):

### 1. Account Count
- **Prompt:** `How many bank accounts do I have?`
- **Expected Result:**
  - Singular count with breakdown: `You currently have 1 bank account: one savings account.`
  - Lists `- **Savings account** (••••0001, Status: Active) — available balance: ₹278,354.00.` and `Total available balance: **₹278,354.00**.`
  - **Must NOT** say `"I don't have that information available."` or expose the full account number.
  - *(For a customer with 2+ accounts, states exact plural count e.g. `You currently have 2 bank accounts: one savings account and one current account.`)*

### 2. Account Listing (and Type/Status Filtering)
- **Prompt A:** `Show all my accounts.`
  - **Expected Result:** Lists `Savings account` (`••••0001`, `Status: Active`, `₹278,354.00`) plus total available balance.
- **Prompt B:** `Show my frozen accounts.`
  - **Expected Result:** On the unmodified DB (0 frozen accounts for Arjun), returns `You currently have 0 frozen bank accounts on file.` (Does **not** list active accounts).

### 3. Last UPI Transaction
- **Prompt:** `What was my last UPI transaction?`
- **Expected Result:**
  - On the unmodified seeded DB (0 UPI rows): returns `No UPI transactions were found in your recorded transaction history.`
  - *(If UPI transactions exist in the DB: returns the single latest UPI transaction with merchant, `₹` amount, date, status, `Method: UPI`, and masked account.)*
  - **Must NOT** ask `"Is the amount deducted from your account?"`, **must NOT** create a support ticket draft, and **must NOT** produce a `pending_action`.

### 4. Failed UPI Transaction (Bare Failure Statement)
- **Prompt:** `My UPI payment failed.`
- **Expected Result:**
  - Clarifies and offers investigation: asks for transaction amount, date, merchant/recipient, or transaction reference and whether the amount was deducted; offers to check recent UPI transactions or prepare a complaint once confirmed.
  - Explicitly states `No support ticket has been created.`
  - **Must NOT** create a `support_ticket_drafts` record or `pending_action`.

### 5. Explicit Complaint Creation (Multi-Turn Confirmation Gate)
- **Turn 1 Prompt:** `I want to raise a complaint about my failed UPI payment.`
  - **Expected Result:** Starts support ticket draft (`collecting`), asks for missing complaint details (deduction/amount/priority), creates **no** ticket yet and **no** `pending_action` yet.
- **Turn 2 Prompt:** `Yes, ₹2,500 was deducted from my account and mark it high priority.`
  - **Expected Result:** Presents complete support ticket draft for review (`category=transaction`, `priority=HIGH`, amount `₹2,500`, clean description) with an explicit **Confirm / Cancel** `pending_action` card. Still **no** ticket created until user clicks Confirm.
- **Turn 3 Action:** Click **Confirm** (or click **Cancel** to avoid adding a ticket to the demo DB).
  - **Expected Result:** On Confirm, creates exactly one synthetic ticket with a real `VS-...` reference; clicking/saying `confirm` again reports the ticket was already created without creating a duplicate. On Cancel, cancels draft and creates zero tickets.

### 6. Switching to an Unrelated Query During a Pending Workflow
- **Turn 1 Prompt:** `I want to raise a complaint about a failed UPI payment of ₹2500 that was deducted.`
  - **Expected Result:** Asks for missing priority (draft is active in `collecting` state).
- **Turn 2 Prompt (unrelated topic switch):** `Actually, how many bank accounts do I have?`
  - **Expected Result:** Answers accurately with Arjun's account count (`You currently have 1 bank account: one savings account...` `••••0001`, `₹278,354.00`). Does **not** ask about ticket priority or hijack the balance turn; keeps the draft paused.
- **Turn 3 Prompt (resume paused workflow):** `Resume my support ticket and mark it high priority.`
  - **Expected Result:** Resumes the paused complaint cleanly and prepares the `create_support_ticket` review/confirmation `pending_action` with `priority=HIGH` and `amount=2500`.

### 7. Current IPO Listing Query
- **Prompt A:** `What IPOs are listed today in India?`
- **Prompt B (segment filter):** `Which Mainboard IPOs are listed today?`
- **Expected Result:**
  - Invokes `get_ipo_market_data` (`query_type="listed_today"`, filtering strictly by `listing_date == today_ist`, never `open_date`).
  - **If a live feed succeeds:** Renders matching IPOs (or explicit `"No IPOs are scheduled to list today (<YYYY-MM-DD>, IST)"`), showing exchange, segment, listing date, price band, listing price (or `Not available` if absent), `Data as of: <YYYY-MM-DD HH:MM IST>`, freshness (`Live` / `Cached` / `Stale`), source attribution, and informational disclaimer.
  - **If no live provider is reachable / NSE returns 403:** Honestly responds `Live Indian IPO market data is currently unavailable (...) I will not guess or invent IPO listings from memory.` and points to NSE/BSE official portals—**never** hallucinating IPO names, dates, or prices.

---

## 6. Remaining Risks & Readiness Summary

1. **Live IPO Feed Verification Pending:** Because no external HTTP calls were authorized during acceptance testing, live runtime connectivity and JSON schema compatibility of `UpstoxIPOProvider` (`https://api.upstox.com/v2/ipos`) and `NSEPublicIPOProvider` (`/api/ipo-current-issue`, `/api/ipo-upcoming-issue`, `/api/ipo-past-issue`) remain **unverified live**. Before exposing IPO lookups in production, test once with authorized credentials or configure `VAANISHIELD_MARKET_DATA_API_URL` pointing to a licensed market-data feed, and consider making `UpstoxIPOProvider` tolerant of partial-status HTTP errors instead of aborting all 8 sub-requests on the first non-200 response.
2. **Existing Erroneous Demo Ticket Retained by Policy:** Ticket `VS-F31C927B88C90C1B1C5AEF1637ED2047` remains in `data/vaanishield.db` (`support_cases`, `case_id=73`, `demo-arjun`) because Phase 0.5 rules prohibited altering the workspace database. It can be archived/closed manually later if desired.
3. **Seeded Demo DB Has Zero UPI Rows:** Manual verification of a *non-empty* UPI retrieval response requires either a disposable DB with a synthetic UPI transaction or adding UPI-tagged synthetic seed data in a future approved phase.
4. **Scope Compliance Confirmed:** Phase 1 (Unified Agentic Workflow Engine) and New Card Application were **not** implemented. Phase 0.5 is ready for acceptance sign-off.
