# VaaniShield — Targeted Remediation Report
## Agent Intelligence, Card Replacement UI Readability, and Demo Card Data

**Date:** 2026-11-27  
**Scope:** Strictly targeted remediation of the three specified issues (no Phase 1 Unified Agentic Workflow Engine, no new-card application workflow, no live external API calls, no `.env` edits, no Git write operations).

---

## 1. Root Cause of the Multi-Intent Failure

When a customer asked:
> *"Show my last five transactions and check whether any of them look suspicious. Explain why you flagged them."*

two interacting defects in `services/assistant_service.py` caused VaaniShield to drop the requested transaction list and evaluate only a single transaction:

1. **Multi-read bypass for `{"get_recent_transactions", "assess_transaction_risk"}`:**  
   In `_multi_read_plan()`, an explicit guard returned `None` whenever the detected tool set was `{"get_recent_transactions", "assess_transaction_risk"}` (originally meant to keep single-transaction lookups like *"Check my latest transaction for suspicious activity"* on the LLM loop). As a result, plural multi-transaction requests bypassed the deterministic multi-intent read/dependent planner completely.
2. **Single-tool overwrite in the LLM fallback path:**  
   Inside `_llm_response()`, when `transaction_risk_required` was `True`, the final formatting branch returned `_format_transaction_risk_results(...)` alone—discarding `get_recent_transactions` results and assessing only the single latest transaction (`BigBasket`). In Arjun's seeded history, this missed both the full 5-transaction listing and a deterministic `first_seen_merchant` indicator (`score=10`, `LOW`) on the 5th transaction (`Swiggy`, ₹390.00).
3. **Additional compound payment-intelligence pre-emption:**  
   In `services/payment_intelligence_assistant.py`, `_EXCLUDED_RE` did not exclude `account balance` / `my balance`, so compound prompts such as *"Show my balance and check my recent UPI transactions for suspicious activity"* were intercepted before reaching `_multi_read_plan()`, omitting the account balance section.

---

## 2. Files and Functions Changed

| File | Functions / Sections Changed | Purpose |
|---|---|---|
| `services/assistant_service.py` | `_is_multi_tx_risk_query()`, `_extract_read_payment_method_filter()`, `_required_tools_for_question()`, `_multi_read_plan()`, `AssistantOrchestrator._llm_response()`, `AssistantOrchestrator._format_batch_transaction_risk_results()`, `AssistantOrchestrator._format_multi_read_results()` | Multi-intent detection, payment-method filtering, batch dependent risk evaluation across the exact displayed transaction set, structured `transaction_risk_assessment` preservation, and combined multi-section response formatting. |
| `services/payment_intelligence_assistant.py` | `_EXCLUDED_RE` | Prevent payment-intelligence shortcut from preempting compound queries that also request account balance. |
| `services/card_workflows.py` | `resolve_requested_card_type()` | Clause-aware card-type resolution that extracts card type from the active incident/action clause first and returns `None` (prompting disambiguation) when both `DEBIT` and `CREDIT` appear ambiguously—removing the prior `CREDIT`-first bias. |
| `services/card_workflow_assistant.py` | `_requested_card_type()`, `handle_card_workflow_turn()` | Wire `resolve_requested_card_type()` and prepend `"Current card status:"` when a turn asks for card status alongside a lost/stolen card report. |
| `services/card_assistant.py` | `_requested_card_type()` | Wire `resolve_requested_card_type()` consistently across card status/block/unblock queries. |
| `services/database.py` | `ensure_demo_active_card()`, `initialize_database()` | Idempotent, controlled provisioning of exactly one synthetic `ACTIVE` demo debit card (`4321`, `09/30`) for `demo-arjun` only when `demo-arjun` currently has `0` `ACTIVE` cards, with unique `VSC-...` public reference and `DEMO_SYNTHETIC_CARD_PROVISIONED` audit log entry. |
| `frontend/assets/styles.css` | Assistant chat prose rule (line 4900), fallback user-bubble rule (lines 5765 & 5781), and dedicated `CARD REPLACEMENT & WORKFLOW CONTROLS` stylesheet section (lines 6878–7178) | Eliminate CSS specificity collisions painting `#F8FAFC` / `#FFFFFF` text on white/pale workflow buttons across enabled primary, enabled secondary, disabled, hover, focus-visible, active, loading, and narrow/mobile viewports. |
| `backend/test_targeted_remediation.py` *(new)* | `TargetedRemediationTests` (9 tests) | Full regression coverage for all 8 Issue 1 prompts (including seeded, anomalous, and clean 5-transaction windows), Issue 3 debit-vs-credit clause mapping, `ensure_demo_active_card()` idempotency, ownership isolation, and zero side effects. |
| `frontend/test_card_workflow_layout.py` | `test_replacement_buttons_enabled_and_disabled_readable_inside_chat_message_and_panel()` | Headless Edge computed-style DOM contrast probe verifying WCAG `>= 4.5:1` contrast on enabled primary, enabled secondary, and disabled card replacement buttons inside both `.st-key-floating-assistant-dock` and `.st-key-floating-assistant-panel` at 1440px and 390px viewports. |
| `backend/test_post_demo_refinements.py` | `test_card_customer_isolation()` | Updated Arjun's expected card set assertion to accommodate synthetic active card `4321` alongside `1234` and `5678` while keeping strict zero-overlap isolation checks against Priya (`9012`) and Rahul (`3456`). |

---

## 3. Summary of Intent Detection & Multi-Intent Orchestration Changes

- **General multi-intent detection (`_is_multi_tx_risk_query` + `_required_tools_for_question`):**  
  Detects compound read queries combining a transaction list (`last N transactions`, `recent transactions`, `recent UPI transactions`, etc.) with a suspicious/risk evaluation request, keeping both `get_recent_transactions` and `assess_transaction_risk` (plus any co-requested banking reads such as `get_account_balance` or `get_spending_summary`).
- **Dependent batch risk evaluation (`_multi_read_plan` + `_llm_response`):**  
  1. Executes independent read tools first (passing extracted limits like `limit=5` and payment-method filters like `payment_method="UPI"`).
  2. When a transaction-list tool (`get_recent_transactions`, `search_transactions`, `find_large_transactions`) is present and `assess_all_retrieved=True`, evaluates `assess_transaction_risk` across **every transaction in the exact retrieved set** (capped at 20), rather than only the newest row.
  3. Preserves `assessment_id`, `transaction`, `assessment`, and `created_at` from the highest-risk assessed transaction so `response.transaction_risk_assessment` remains populated for structured UI rendering.
  4. When no list tool ran (e.g., Scenario C *"Find unusual transactions this month and explain why they are suspicious"* using `detect_unusual_spending` + `investigate_payment_activity`), falls through cleanly to the existing dependent discovery path.
- **Complete, grounded formatting (`_format_batch_transaction_risk_results`):**  
  Displays all retrieved transactions followed by a **Transaction risk assessment** section reporting:
  - Total displayed transactions assessed,
  - Overall highest risk level and highest rule score,
  - Every flagged transaction with its exact deterministic indicator code(s), explanation, and evidence—or an explicit statement that no suspicious indicators were flagged across any of the displayed transactions,
  - Explicit handling when 0 matching transactions exist (e.g., 0 UPI transactions while still returning account balance cleanly),
  - Mandatory disclaimer that a low rule score / absence of flags does not prove a transaction is legitimate.
- **Strict safety & context isolation:**  
  All read/risk combinations remain strictly read-only (`pending_action=None`, zero support tickets, zero card incidents), and subsequent banking turns after a scam assessment do not carry stale scam state.

---

## 4. Summary of Card Replacement UI Contrast & Readability Changes

### Root Causes Identified
1. **Line 4900 (`styles.css`):** `.st-key-floating-assistant-dock [data-testid="stChatMessage"]:not(:has([data-testid="chatAvatarIcon-user"])):not([aria-label*="user" i]) p, span, div ... { color: #F8FAFC !important; }` had specificity `(0, 4, 1)` and matched every `p`/`span`/`div` inside Streamlit `<button>` labels rendered inside assistant chat messages, painting near-white `#F8FAFC` text onto `#FFFFFF` / `#EDE9FE` buttons (`1.13:1` contrast).
2. **Lines 5765 & 5781 (`styles.css`):** The user-bubble fallback `* { color: #FFFFFF !important; }` lacked exclusions for `[data-testid="chatAvatarIcon-assistant"]`, `[class*="st-key-card-workflow-"]`, and `[class*="st-key-chat-replacement-offer-"]`.

### Fixes Applied (`frontend/assets/styles.css`)
- Lowered the assistant prose fallback specificity cleanly via `:where(...)` at line 4900 and added card-workflow exclusions at lines 5765 and 5781 so chat prose stays `#F8FAFC` without bleeding into button labels.
- Added high-contrast styling for all card workflow controls (`st-key-card-workflow-*`, `st-key-chat-replacement-offer-*`, `st-key-workflow-incident-*`, `st-key-workflow-replacement-*`) across dock, expanded panel, chat messages, and dashboard:
  - **Enabled Primary (`Save delivery address`, `Request a replacement`, primary submit):** Deep VaaniShield purple `#553092` background, `#FFFFFF` text (`~9.6:1` contrast), `#45247C` hover, `#371B66` active.
  - **Enabled Secondary (`Request cancellation`, `Review replacement for confirmation`, `No, not now`):** Crisp `#FFFFFF` background, `#35205E` text (`~12.6:1` contrast), `1.5px solid #B79FF2` border, `#F3EEFF` hover (`#241247` text), `#E7DCFF` active.
  - **Disabled (`Review replacement for confirmation` before address save, disabled states):** Soft lavender `#EDE9FE` background, `#4A3B69` text (`~7.6:1` contrast), `1.5px dashed #A794D4` border, `opacity: 1` (never bleached), `cursor: not-allowed`.
  - **Focus-visible, Loading & Responsive:** High-contrast `3px` focus rings (`#7C3AED` / `#34D399` in dark dock), `aria-busy="true"` progress state, `min-height: 44px`, wrapping labels (`overflow-wrap: anywhere`), and `100%` button width at `<= 768px`.
- **Verified with headless Microsoft Edge DOM probe** (`test_replacement_buttons_enabled_and_disabled_readable_inside_chat_message_and_panel`): all 12 enabled primary, enabled secondary, and disabled buttons across both dock and panel at `1440px` and `390px` computed `>= 4.5:1` WCAG AA contrast with zero clipping.

---

## 5. Card Records Before and After Controlled Demo-Card Update (Masked Only)

### Root Cause of Earlier Debit-vs-Credit Mapping Bug
Inspection of `conversation_turns` (`dec6a309-cba7-4318-9fca-657065e014bf`, Turn 7) confirmed the customer said:
> *"Show my debit and credit card status. My debit card is lost, so help me block it."*

Both `services/card_workflow_assistant.py` and `services/card_assistant.py` previously scanned the entire prompt for `credit` before `debit`, causing the mention of *"debit and credit card status"* to resolve to `CREDIT` (`****5678`) instead of `DEBIT` (`****1234`). This is now fixed via `resolve_requested_card_type()` in `services/card_workflows.py`, which prioritizes the active incident/action clause (`"My debit card is lost..."` -> `DEBIT`) and returns `None` for explicit disambiguation if both card types are mentioned ambiguously without a clear action clause.

### Before Migration (`data/vaanishield.db`)
| `card_id` | Customer | Account | Card Type | Masked Last 4 | Expiry | Status | Public Ref |
|---:|---|---:|---|---|---|---|---|
| 5 | `demo-arjun` (Arjun Sharma) | 4 | DEBIT | `****1234` | `12/29` | `BLOCKED` | `VSC-3140BEB7019D1CA62361DB38` |
| 6 | `demo-arjun` (Arjun Sharma) | 4 | CREDIT | `****5678` | `08/28` | `BLOCKED` | `VSC-A5229068CD3A5E913044BBC8` |
| 7 | `demo-priya` (Priya Nair) | 5 | DEBIT | `****9012` | `05/30` | `ACTIVE` | `VSC-EF074A4F5A7BB748E4CDF3FD` |
| 8 | `demo-rahul` (Rahul Verma) | 6 | DEBIT | `****3456` | `11/29` | `ACTIVE` | `VSC-4C0A3CE0F22E81543041FEE4` |

### After Controlled Idempotent Migration (`data/vaanishield.db`)
| `card_id` | Customer | Account | Card Type | Masked Last 4 | Expiry | Status | Public Ref |
|---:|---|---:|---|---|---|---|---|
| 5 | `demo-arjun` (Arjun Sharma) | 4 | DEBIT | `****1234` | `12/29` | `BLOCKED` *(preserved)* | `VSC-3140BEB7019D1CA62361DB38` |
| 6 | `demo-arjun` (Arjun Sharma) | 4 | CREDIT | `****5678` | `08/28` | `BLOCKED` *(preserved)* | `VSC-A5229068CD3A5E913044BBC8` |
| 7 | `demo-priya` (Priya Nair) | 5 | DEBIT | `****9012` | `05/30` | `ACTIVE` *(untouched)* | `VSC-EF074A4F5A7BB748E4CDF3FD` |
| 8 | `demo-rahul` (Rahul Verma) | 6 | DEBIT | `****3456` | `11/29` | `ACTIVE` *(untouched)* | `VSC-4C0A3CE0F22E81543041FEE4` |
| **9** | **`demo-arjun` (Arjun Sharma)** | **4** | **DEBIT** | **`****4321`** | **`09/30`** | **`ACTIVE` *(new synthetic)*** | **`VSC-F933C21AB2A1DD6BEE27EA3D`** |

Preserved existing workflow records on `****5678` (verified unchanged):
- Incident: `CIR-A22278C0F5D48311CF127DFB` (`LOST`, `REPORTED`, `2026-11-27T09:24:43.097829+00:00`)
- Replacement Draft: `CRR-9236EDDB5856668B63C7BCD1` (`LOST`, `DRAFT`, `version=2`, `2026-11-27T09:25:00.535476+00:00`)

---

## 6. Newly Added Synthetic ACTIVE Card Details (No Sensitive Credentials)

- **Customer:** `demo-arjun` (Arjun Sharma, `customer_id=4`)
- **Linked Account:** Primary `SAVINGS` account (`account_id=4`)
- **Card Type:** `DEBIT` (chosen to restore everyday debit card testing and lost/block/replace demonstrations without disturbing blocked cards `1234` and `5678`)
- **Masked Last Four:** `4321` (synthetic)
- **Expiry Date:** `09/30` (synthetic)
- **Status:** `ACTIVE` (`state_version=0`)
- **Public Reference:** `VSC-F933C21AB2A1DD6BEE27EA3D`
- **Sensitive Fields Stored:** None (no full PAN, CVV, PIN, or real personal card numbers)
- **Audit Log Entry:** `log_id=93`, `customer_id=4`, `action=DEMO_SYNTHETIC_CARD_PROVISIONED`, `details=card_ref=VSC-F933C21AB2A1DD6BEE27EA3D|card_type=DEBIT|last_four=4321|status=ACTIVE|expiry_date=09/30|synthetic_demo=true`, `created_at=2026-11-27 10:05:40`
- **Idempotency:** Verified by invoking `initialize_database()` twice—`cards` remained at `5` total rows and `audit_logs` remained at `93` total rows with exactly `1` `DEMO_SYNTHETIC_CARD_PROVISIONED` entry.

---

## 7. Test Commands Executed & Exact Pass/Fail/Error/Skip Counts

All tests ran strictly offline against disposable database copies via the canonical `scripts.run_isolated_tests` runner.

| Suite / Command | Total | Passed | Failed | Errors | Skipped | Notes |
|---|---:|---:|---:|---:|---:|---|
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_targeted_remediation backend.test_post_demo_refinements backend.test_vaani_core_agent_readiness.VaaniCoreAgentReadinessTests backend.test_transaction_risk_assistant backend.test_payment_intelligence_phase2 backend.test_transaction_intelligence_phase1 backend.test_card_workflow_assistant backend.test_card_assistant backend.test_card_operations backend.test_card_replacements frontend.test_card_workflow_layout frontend.test_card_replacements` | **117** | **117** | **0** | **0** | **0** | Final verification of all modified remediation, card, transaction risk, payment intelligence, core readiness, and Edge DOM contrast suites (`EXIT_CODE=0`). |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests backend.test_phase0_security_remediation backend.test_phase0_5_correctness_and_market_data` | **26** | **26** | **0** | **0** | **0** | Phase 0 security & Phase 0.5 correctness/market-data regression check (`EXIT_CODE=0`). |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests services` | **71** | **71** | **0** | **0** | **0** | Full isolated services suite (`EXIT_CODE=0`). |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests frontend` | **247** | **246** | **0** | **0** | **1** | Full isolated frontend suite (`EXIT_CODE=0`; 1 standard conditional skip). |
| `.venv\Scripts\python.exe -m scripts.run_isolated_tests backend` *(executed before Scenario C & `test_card_customer_isolation` follow-up fix)* | **969** | **960** | **5** | **4** | **0** | Caught 2 direct regressions (`test_scenario_c_transaction_investigation_with_dependent_risk_assessment` and `test_card_customer_isolation`), both subsequently fixed and verified passing above. The remaining 7 items were pre-existing unrelated issues (see Section 9). |

---

## 8. Database Isolation & `.env` SHA-256 Verification

| File | Pre-Migration Baseline SHA-256 | Post-Migration SHA-256 | Post-Testing SHA-256 | Status |
|---|---|---|---|---|
| `data/vaanishield.db` | `20857300147D685774B92FFDCF79565B505DAD0E465BEE2AF71DDE41FF781059` | `D6A5FC791E0C4FDD001AE1D311D7CEB197AEAC47E9A82B891FC9A4CA319B898B` | `D6A5FC791E0C4FDD001AE1D311D7CEB197AEAC47E9A82B891FC9A4CA319B898B` | Controlled single-card migration applied once; **byte-for-byte unchanged across all 1,400+ isolated test executions**. |
| `.env` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | `D01A0DA1F15EF38F52B697936F097981672728C3BD075D0F3EDF410B178687E2` | **Unchanged** throughout remediation and testing. |

---

## 9. Remaining Limitations & Pre-Existing Unrelated Test Findings

1. **Batch risk cap:** Multi-transaction batch risk evaluation caps deterministic per-transaction scoring at the first 20 retrieved transactions per turn to bound latency.
2. **Existing blocked card `5678`:** As required, historical incident `CIR-A22278C0F5D48311CF127DFB` and replacement draft `CRR-9236EDDB5856668B63C7BCD1` on `CREDIT 5678` were preserved untouched rather than altered or deleted.
3. **Pre-existing unrelated failures/errors observed in the monolithic 969-test `backend` run (not caused by this remediation):**
   - `backend.test_account_correction.AccountCorrectionTests.test_chat_review_link_rechecks_readiness_and_only_navigates` (pre-existing mock `st.columns` mismatch with Phase 3 `conversation.py`),
   - `backend.test_vaani_core_agent_readiness.ToolRegistryGovernanceTests` (2 tests expecting 62/64 tool counts prior to Phase 0.5 adding `get_public_market_info` -> 63/65),
   - `backend.test_loan_phase2b.TestLoanPhase2B.test_vaani_ai_controlled_emi_payment_and_history` (pre-existing loan suite failure),
   - `backend.test_task3_conversational_intelligence` (2 pre-existing errors in long single-process runs),
   - `backend.test_phase0_5_correctness_and_market_data.test_sequence_c_card_workflow_pause_and_return` (transient Windows `WinError 32` SQLite file-lock during temp cleanup; verified **0 errors** on rerun).

---

## 10. Manual Verification Instructions in the Running UI

1. **Start Backend & Frontend:**
   - Backend: `.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000`
   - Frontend: `.venv\Scripts\python.exe -m streamlit run frontend/app.py`
   - Sign in as demo customer **Arjun Sharma (`demo-arjun`)**.
2. **Verify Issue 1 (Multi-Intent Transactions + Risk Assessment):**
   - In Vaani AI chat, send:  
     `Show my last five transactions and check whether any of them look suspicious. Explain why you flagged them.`
   - Confirm the single reply shows **all 5 transactions** (dates, merchants, amounts) **and** the **Transaction risk assessment** covering all 5 displayed transactions (highest risk level, rule score, exact flagged transaction/reason or no-indicators note, and the non-legitimacy-proof disclaimer).
   - Confirm no support ticket or pending action was created.
   - Follow up with `Show my balance and check my recent UPI transactions for suspicious activity.` and confirm balance is shown alongside the clean zero-UPI explanation.
3. **Verify Issue 2 (Card Replacement Workflow Button Contrast & Readability):**
   - Open the existing replacement draft on `****5678` (or trigger a replacement flow inside Vaani AI chat and on the Cards page).
   - Inspect **Request a replacement**, **Save delivery address**, **Review replacement for confirmation** (both disabled before address save and enabled after), and **Request cancellation** in both the right-hand dock and expanded assistant panel, plus at a narrow/mobile viewport (`~390px`).
   - Confirm every button label is crisp, dark-on-light (secondary/disabled) or white-on-deep-purple (primary), with visible hover and keyboard-focus (`Tab`) outlines.
4. **Verify Issue 3 (Synthetic Active Card & Card-Type Mapping):**
   - Navigate to the **Cards** view (or ask Vaani AI: `Show my cards`).
   - Confirm Arjun has three cards: blocked `DEBIT ****1234`, blocked `CREDIT ****5678`, and active `DEBIT ****4321` (`Exp 09/30`).
   - Ask Vaani AI: `Show my debit and credit card status. My debit card is lost, so help me block it.`
   - Confirm Vaani AI shows current card status and prepares the lost-card confirmation specifically for the active **DEBIT `****4321`** card (not the credit card), and requires explicit confirmation before making any state change.
