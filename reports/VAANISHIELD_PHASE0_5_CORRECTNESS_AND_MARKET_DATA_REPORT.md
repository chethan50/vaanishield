# VaaniShield — Phase 0.5: Conversation Correctness, Intent Routing & Live Market Data Report

**Date:** 2026-11-27  
**Scope:** Conversation correctness remediation (Issues A–E) + modular Indian IPO live market-data capability (`services/market_data/`).  
**Preservation Status:** Phase 0 security hardening preserved; zero database schema/data changes; zero `.env` changes; zero live external LLM/speech/market-data API calls during testing; Phase 1 UAWE and New Card Application intentionally NOT started.

---

## 1. Root Causes of Observed Manual-Test Defects

| Issue | Observed Symptom | Verified Root Cause |
|---|---|---|
| **Issue A — Account Count & Listing** | `"How many bank accounts do I have?"` returned `"I don't have that information available."` | `_required_tools_for_question()` in `services/assistant_service.py` checked only balance phrases (`"balance"`, `"show accounts"`, `"my accounts"`, `"savings account"`, `"current account"`), omitting account-count and listing queries (`"how many bank accounts"`, `"accounts do i have"`, `"show all my accounts"`, `"list my accounts"`, status-filtered accounts). As a result, `required_tools` was empty and `tool_catalog` offered zero tools to the LLM. In addition, `_format_account_balances()` lacked explicit singular/plural count summaries, masked account numbers, and account status display, and `account_security_control_turn()` intercepted `"Show my frozen accounts."` without status filtering. |
| **Issue B — Read-Only UPI Query Misrouted as Complaint** | `"What was my last UPI transaction?"` asked `"Is the amount deducted from your account?"` and led to a high-priority ticket. | `_SUPPORT_CREATE_TERMS` in `services/assistant_service.py` contained bare neutral nouns (`"upi payment"`, `"upi transaction"`, `"ಯುಪಿಐ ಪಾವತಿ"`, `"यूपीआई भुगतान"`). That forced `_is_support_create_request("What was my last UPI transaction?")` to return `True`, stripped all read-only transaction tools, activated `support_create_active` and `upi_draft`, and triggered support slot-filling. Furthermore, `banking_service.get_recent_transactions` / `search_transactions` lacked a `payment_method` filter. |
| **Issue C — Workflow Context Contamination** | Active or stale workflow state leaked across unrelated banking questions. | `banking_read_tools` in `_llm_response()` omitted several read-only tools (loan schedules/health/intelligence, transaction details, support reads, investigations, and `get_ipo_market_data`); `_is_explicit_topic_switch()` missed account-count, UPI-read, new-card, and IPO queries; `_is_support_create_request()` history continuation lacked an explicit topic-switch guard; history tool-inheritance could fire on standalone turns; `support_ticket_drafts` and `card_workflow_contexts` lacked TTL expiry cleanup; `card_workflow_contexts` were not cleared on terminal replacement transitions; `account_management_assistant` did not pause cleanly on all unrelated topics; and `card_workflow_assistant` could hijack non-card turns during `CARD_SELECTION`. |
| **Issue D — Unsafe Support Ticket Creation** | Read-only question `"What was my last UPI transaction?"` was stored verbatim as a `HIGH`-priority ticket description (`Failed UPI payment issue`). | Because bare neutral UPI phrases activated support creation, `_extract_support_ticket_slots()` copied the user's question verbatim into `description` and synthesized `subject = "Failed UPI payment issue"`. Additionally, `propose_support_ticket` did not verify mentioned `TR-` transaction references against owned customer records, and standalone `"My UPI payment failed."` (without explicit complaint intent or deduction details) entered ticket creation instead of clarifying/offering investigation. |
| **Issue E — Card & Banking Response Quality** | Card details were inconsistently formatted or missing a fallback formatter, risking mixed attributes across multiple cards. | `_format_read_value()` emitted raw enum labels (`DEBIT`, `BLOCKED`, `Card ending:`), `_format_reply()` had no `card_details` branch at all (falling through to generic help text in fallback mode), and single-tool `get_card_details` turns relied on unguarded LLM prose. |

---

## 2. Manual-Test Ticket Investigation (Read-Only)

Read-only inspection (`sqlite3` `mode=ro`) of `data/vaanishield.db` confirmed the exact ticket created during manual testing:

- **Database:** `data/vaanishield.db` (active demo database)
- **Table:** `support_cases`
- **Ticket Reference:** `VS-F31C927B88C90C1B1C5AEF1637ED2047`
- **Customer ID:** `4`
- **Category / Priority / Status:** `transaction` / `HIGH` / `OPEN`
- **Origin:** `assistant_confirmed`
- **Subject:** `"Failed UPI payment issue"`
- **Description:** `"What was my last UPI transaction?"`
- **Created At:** `2026-11-27T05:27:25.795545+00:00`

Per Phase 0.5 preservation rules, this record was **not deleted or modified**.

---

## 3. Files Inspected and Changed

### New Modular Package (`services/market_data/`)
Decoupled completely from private customer banking tables and schemas:
- `services/market_data/__init__.py` — Public package exports.
- `services/market_data/market_data_models.py` — Strict Pydantic models (`IPORecord`, `IPOQueryFilters`, `ProviderFetchResult`, `IPOResponse`), IST (`Asia/Kolkata` with UTC+05:30 fallback), and typed errors (`MarketDataError`, `MarketDataUnavailableError`, `MarketDataInvalidResponseError`).
- `services/market_data/market_data_cache.py` — Thread-safe in-memory freshness cache (`live_ttl_seconds=300`, `max_stale_seconds=3600`, explicit `LIVE` / `CACHED` / `STALE` states).
- `services/market_data/market_data_provider.py` — Provider-neutral interface (`MarketDataProvider`) with `UpstoxIPOProvider`, `CustomIPOFeedProvider`, `NSEPublicIPOProvider`, and `CompositeMarketDataProvider`.
- `services/market_data/ipo_service.py` — IST date utilities (`today_ist`), strict status classification (`classify_ipo_status`), and filtering (`filter_and_classify_ipos`) where `listed_today` filters strictly on `listing_date == target_date` (never `open_date`).
- `services/market_data/market_data_service.py` — High-level `MarketDataService`, `get_ipo_market_data` tool entrypoint, and deterministic `format_ipo_response()` renderer with `"Data as of"` IST timestamp, freshness notice, source attribution, and disclaimer.

### Extended Existing Services (Minimal, Additive Changes)
- `services/banking_service.py` — Added optional `account_type` and `status` SQL filters to `get_account_balance()`; added optional `payment_method` SQL filtering (`LEFT JOIN transaction_payment_metadata` + description/merchant fallback) to `get_recent_transactions()` and `search_transactions()` while preserving exact existing response schema when `payment_method` is omitted (so `GET /api/v1/me/transactions` `TransactionItem(extra="forbid")` stays 100% compatible).
- `services/agent_tools.py` — Registered `get_ipo_market_data` in `TOOL_DEFINITIONS`, `execute_tool()`, and `_TOOL_GOVERNANCE_SPECS` (`ownership_scope="PUBLIC_MARKET_DATA"`, `effect_class="READ_ONLY"`); added optional `account_type`/`status` validation on `get_account_balance` and optional `payment_method` validation on `get_recent_transactions` and `search_transactions`.
- `services/provider_egress.py` — Added `_IPO_RECORD_SPEC` and `_IPO_MARKET_DATA_SPEC` (using `nested_specs`) and registered `get_ipo_market_data` in `TOOL_OUTPUT_CONTRACTS`.
- `services/support_draft_service.py` — Added TTL expiry enforcement (`VAANISHIELD_SUPPORT_DRAFT_TTL_SECONDS`, default `1800`s) in `get_active_draft()`, auto-cancelling stale drafts (`status='cancelled'`).
- `services/card_workflows.py` — Added `timedelta` import, 30-minute TTL expiry in `workflow_context()`, and cleanup of `card_workflow_contexts` when a replacement reaches terminal state (`CANCELLED`, `REJECTED`, `DELIVERED`).
- `services/card_workflow_assistant.py` — Hardened `CARD_SELECTION` continuation so unrelated turns do not get hijacked by a paused card selection prompt.
- `services/account_management_assistant.py` — Paused (rather than hijacking or destroying) pending account clarifications on unrelated banking/IPO/UPI questions; excluded plural status-filtered account listing queries (`"Show my frozen accounts."`) from `_is_security_status_request()`; guarded `get_account_balance()` lookup inside `account_management_turn()` so DB failures surface cleanly through the assistant tool layer.
- `services/transaction_intelligence_assistant.py` — Excluded IPO queries and read-only last/yesterday UPI queries from `transaction_turn()` while preserving `"Find my UPI payment to Amazon"` metadata-clarification behavior.
- `services/assistant_service.py` — Surgical additive updates (no file rewrite):
  - Removed bare neutral UPI nouns from `_SUPPORT_CREATE_TERMS` while preserving explicit multilingual complaint/dispute phrases.
  - Added helpers `_is_ipo_market_query`, `_parse_ipo_query_args`, `_is_account_list_or_count_query`, `_extract_account_balance_filters` (explicitly excluding `"current account balance"` from filtering to `account_type="CURRENT"`), `_is_read_only_upi_or_tx_query`, `_extract_upi_tx_query`, `_is_bare_payment_failure_without_complaint`, `_is_new_card_application_request`, and `_find_unverified_transaction_ref`.
  - Updated `_required_tools_for_question`, `LLM_TOOL_NAMES`, `_TOOL_PARAMETERS`, `_validate_llm_arguments` (added `boolean` support), `RuleBasedIntentRouter`, `_tool_name`, `_multi_read_plan`, `AgentToolFeatureHandler`, and `AssistantOrchestrator.__init__` (`market_data` feature registration).
  - Hardened workflow context isolation (`banking_read_tools`, `_is_explicit_topic_switch`, history inheritance guards) and `TR-` transaction reference ownership verification on `propose_support_ticket`.
  - Added deterministic post-tool rendering and localized formatters for `get_ipo_market_data`, `get_card_details` (grouped per card with canonical uppercase status + plain-English/Hindi/Kannada explanation, zero CVV/PIN/full-number leakage), `get_account_balance` (0 / singular 1 / plural N counts, type breakdown, masked account numbers, statuses, total balance), and UPI transaction reads (both live-LLM and fallback parity).

### New Automated Test Suite
- `backend/test_phase0_5_correctness_and_market_data.py` — 14 comprehensive offline test methods covering Issues A–E, all 4 context-isolation sequences, TTL expiry, cross-conversation/cross-customer/concurrent isolation, support-ticket safety, card formatting, and Indian IPO market-data classification/caching/error/IST-boundary handling.

---

## 4. Live Indian IPO Market-Data Architecture & Provider Selection

### Architecture
- **Strictly decoupled** from private banking data (`services/market_data/` has zero imports from `database.py` or `banking_service.py`).
- **Authorized tool boundary:** Registered as `get_ipo_market_data` (`PUBLIC_MARKET_DATA`, `READ_ONLY`) with strict schema validation, provider-egress contract, and deterministic post-tool formatting (`format_ipo_response`) so the LLM can never fabricate IPO names, dates, or prices.
- **IST Timezone Discipline:** All date comparisons use `Asia/Kolkata` (`IST`), including UTC-night-to-IST-next-day boundary handling.
- **Strict Listing Semantics:** `listed_today` matches **only** `listing_date == target_date_ist` (never `open_date`). Missing fields such as `listing_price` render explicitly as `Not available`.
- **Freshness & Caching:** Fresh hits within 5 minutes return `CACHED`; upstream failures within 1 hour return `STALE` with an explicit stale warning (never labeled `LIVE`); cold failures/timeouts/malformed JSON return `UNAVAILABLE` with zero LLM fallback.
- **GMP Policy:** Grey Market Premium (GMP) is intentionally omitted in Phase 0.5 as unofficial/unverified data.

### Provider Selection, Configuration & Operational Notes
`CompositeMarketDataProvider` tries configured providers in priority order with zero hardcoded secrets:
1. **`UpstoxIPOProvider`** (Primary recommended for production): Uses the official documented Upstox IPO API (`GET https://api.upstox.com/v2/ipos`). Requires environment variable `VAANISHIELD_UPSTOX_ACCESS_TOKEN` (or `UPSTOX_ACCESS_TOKEN`). Free Upstox developer account; standard API rate limits apply; tokens are refreshed externally via Upstox OAuth.
2. **`CustomIPOFeedProvider`** (Optional enterprise/licensed feed): Configured via `VAANISHIELD_MARKET_DATA_API_URL` and optional `VAANISHIELD_MARKET_DATA_API_KEY` (e.g., licensed NSE/BSE/CMOTS/Trendlyne JSON feed).
3. **`NSEPublicIPOProvider`** (Best-effort unauthenticated fallback): Queries official NSE India public JSON endpoints (`/api/ipo-current-issue`, `/api/ipo-upcoming-issue`, `/api/ipo-past-issue`) with standard headers and **zero WAF/CAPTCHA bypass**. If NSE throttles or returns HTTP 403/timeout/invalid JSON, the adapter fails gracefully to `MarketDataUnavailableError`.

---

## 5. Verification, Tests & Integrity Checks

**Live external API calls made during testing:** `0` (strictly offline; all LLM, speech, and market-data providers mocked; all DB runs executed on disposable temporary SQLite copies via `scripts.run_isolated_tests`).

### Exact Commands Executed & Results

1. **Syntax verification across all 15 created/modified Python files:**
   ```powershell
   .venv\Scripts\python.exe -m py_compile services\market_data\__init__.py services\market_data\market_data_models.py services\market_data\market_data_cache.py services\market_data\market_data_provider.py services\market_data\ipo_service.py services\market_data\market_data_service.py services\banking_service.py services\agent_tools.py services\provider_egress.py services\support_draft_service.py services\card_workflows.py services\card_workflow_assistant.py services\account_management_assistant.py services\transaction_intelligence_assistant.py services\assistant_service.py
   ```
   - **Result:** Exit code `0` (`PY_COMPILE_OK`).

2. **Phase 0.5 offline suite (`backend.test_phase0_5_correctness_and_market_data`):**
   ```powershell
   .venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_phase0_5_correctness_and_market_data
   ```
   - **Result:** **14 tests, 0 failures, 0 errors, 0 skipped.**

3. **24-module Backend Regression Suite (final verification across all affected modules):**
   - Full 24-module run (`test_phase0_5_correctness_and_market_data`, `test_phase0_security_remediation`, `test_phase1_security_hardening`, `test_assistant_service`, `test_assistant_reliability`, `test_llm_integration`, `test_customer_support_assistant`, `test_conversational_support_assistant`, `test_interrupted_support_workflow`, `test_task1_support_workflow`, `test_task1_regressions`, `test_pending_action_confirmation`, `test_conversations`, `test_conversation_api`, `test_card_operations`, `test_card_replacements`, `test_card_workflow_assistant`, `test_card_assistant`, `test_account_management_phase1`, `test_account_management_phase2`, `test_transaction_intelligence_phase1`, `test_payment_intelligence_phase2`, `test_loan_phase2b`, `test_provider_egress`):
     - Initial full run: **358 tests, 357 passed, 1 failure** (`test_native_script_banking_intents_are_tool_gated (tool='get_card_details', language='hi-IN')` on empty card list localization).
     - After localizing the empty-card message in `_format_card_details`, re-verified affected modules:
       ```powershell
       .venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_phase0_5_correctness_and_market_data backend.test_llm_integration backend.test_card_assistant
       ```
       **Result:** **124 tests, 0 failures, 0 errors, 0 skipped.**
   - *(Note: The remaining untested backend modules outside these 24 modules—such as `test_prisma.py` / `test_timbre.py` live-provider scripts—were intentionally not executed.)*

4. **Services Isolated Suite:**
   ```powershell
   .venv\Scripts\python.exe -m scripts.run_isolated_tests services
   ```
   - **Result:** **71 tests, 0 failures, 0 errors, 0 skipped.**

5. **Frontend Isolated Suite:**
   ```powershell
   .venv\Scripts\python.exe -m scripts.run_isolated_tests frontend
   ```
   - **Result:** **246 tests, 0 failures, 0 errors, 1 skipped.**

### Workspace Database & `.env` Integrity Verification (SHA-256)

| File | Pre-Phase 0.5 SHA-256 | Post-Phase 0.5 SHA-256 | Status |
|---|---|---|---|
| `data/vaanishield.db` | `8FD353DB24E5BE6A78F8FE0475EA668F3B5D07DDC454DC07BB010BF5B413463F` | `8FD353DB24E5BE6A78F8FE0475EA668F3B5D07DDC454DC07BB010BF5B413463F` | **UNCHANGED** |
| `.env` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | **UNCHANGED** |

---

## 6. Known Limitations, Risks & Recommended Next Phase

1. **Seeded Demo UPI Data:** The existing seeded `data/vaanishield.db` currently has `0` rows tagged as `UPI` in `transaction_payment_metadata` or `description`/`merchant`. Queries like `"What was my last UPI transaction?"` against the unmodified seeded DB will therefore accurately report `"No UPI transactions were found in your recorded transaction history."` rather than fabricating a transaction or creating a complaint.
2. **Live IPO Feed Credentials:** In live runtime, NSE's public JSON endpoints may periodically throttle or return HTTP 403 depending on network egress. Configuring `VAANISHIELD_UPSTOX_ACCESS_TOKEN` (or `VAANISHIELD_MARKET_DATA_API_URL`) is recommended for reliable production IPO data.
3. **Rule-Based Routing Complexity in `assistant_service.py`:** Phase 0.5 deliberately applied minimal surgical fixes without rewriting `assistant_service.py`. Long-term maintainability will improve once workflow state machines are unified.
4. **Recommended Next Phase:** Proceed to **Phase 1 — Unified Agentic Workflow Engine (UAWE)** to introduce a shared, persistent, resumable multi-step workflow coordinator (supporting New Card Application and future multi-turn banking workflows cleanly on top of this verified Phase 0 + Phase 0.5 foundation).
