# VaaniShield 2.0 — Autonomous Engineering Sprint Report

**Date:** 2026-11-13  
**Workspace:** `c:\Users\cc402\OneDrive\Desktop\vaanishield` (`main` branch)  
**Runtime Stack Preserved:** FastAPI + Streamlit + SQLite (`data/vaanishield.db`) + Groq (`openai/gpt-oss-20b`) + Gnani Prisma V3 STT + Gnani Timbre V2.5 TTS (no Evon, no Supabase migration, no git commits/resets).

---

## 1. Executive Summary

The autonomous engineering sprint audited and stabilized VaaniShield 2.0 across P0 critical stability, P1 feature/test reliability, P2 multi-step agentic intelligence, and P3 UI/UX design-system consistency:

- **P0 Critical Stability:** Verified panel-independent `"Hey Vaani"` wake-word mounting (`frontend/components/wake_word.py`, `frontend/components/voice_capture/voice.js`), docked voice controls, `Stop audio` interruption, sticky bottom composer + Enter-to-send (`frontend/pages/assistant.py`, `frontend/assets/styles.css`), intent arbitration, idempotent support-ticket confirmation (`services/assistant_service.py`), and multilingual banking system instructions (`services/llm_adapters.py`).
- **P1 Reliability Fixes:** Resolved all 5 pre-existing backend test failures (notification ordering/pagination, multilingual `response_language` expectations, and refactored UI component assertions) and ensured `services/notification_service.py` surfaces unread notifications first (`ORDER BY is_read ASC, created_at DESC`).
- **P2 Multi-Step Agentic Orchestration:** Added multi-step balance-change explanation orchestration (`_is_balance_decrease_query` and `AssistantOrchestrator._format_balance_change_summary` in `services/assistant_service.py`) so queries like `"Why did my account balance decrease?"` automatically coordinate `get_account_balance`, `get_recent_transactions`, `get_category_breakdown`, and `detect_unusual_spending` and synthesize grounded next-step recommendations.
- **P3 UI/UX Consistency:** Added reusable empty-state (`render_empty_state_html`) and page-header (`render_page_header_html`) design tokens in `frontend/components/fintech_ui.py` and `frontend/assets/styles.css`.
- **Final Verification:** `471/471` backend unit tests passed, `186/187` frontend unit tests passed (`1` skipped, `0` failures), and `46/46` JS voice lifecycle tests passed (`mocked/unit` coverage; live browser microphone/TTS playback remains to be manually verified by the user).

---

## 2. Existing Feature & Architecture Inventory

### Backend Routers (`backend/`)
- `backend/main.py`: FastAPI application entrypoint and router registration.
- `backend/auth.py` & `backend/customer_routes.py`: Demo session authentication, principal resolution, and customer-isolated banking endpoints.
- `backend/assistant_routes.py` & `backend/assistant_voice_routes.py`: Unified `POST /api/v1/assistant/turns`, audio upload, and Timbre TTS audio retrieval.
- `backend/conversation_routes.py`: Multi-turn conversation history and creation.
- `backend/agent_routes.py`: Direct banking agent tool execution routes.
- `backend/customer_support_routes.py`: Support ticket creation, listing, events, and two-step closure.
- `backend/account_application_routes.py`: Guided account opening application flow.
- `backend/scam_routes.py`, `backend/scam_report_routes.py`, `backend/sms_threat_routes.py`, `backend/transaction_risk_routes.py`, `backend/investigation_routes.py`: Fraud/scam assessment, SMS threat scanning, transaction risk scoring, and investigation case management.
- `backend/voice_routes.py` & `backend/gateway.py`: Speech service endpoints and gateway utilities.

### Core Services (`services/`)
- `services/assistant_service.py`: `AssistantOrchestrator`, `_required_tools_for_question`, `_plan_multi_read_tools`, `_format_multi_read_results`, support-draft precedence, and pending-action confirmation.
- `services/agent_tools.py`: Owner-scoped banking, intelligence, risk, support, investigation, and account-application tool router.
- `services/banking_service.py`: Account balances, transactions, cards, loans, EMI details, and customer profile queries.
- `services/financial_intelligence.py` & `services/financial_advisor.py`: Spending summary, category breakdown, top merchants, large transactions, monthly comparisons, savings rate, unusual spending detection (`detect_unusual_spending`), budget recommendations, and advisory reports.
- `services/scam_risk_engine.py`, `services/scam_assessment_service.py`, `services/sms_threat_service.py`, `services/transaction_risk_engine.py`, `services/transaction_risk_service.py`, `services/investigation_service.py`: Fraud, scam, SMS, and transaction risk scoring and investigation workflows.
- `services/customer_support_service.py`, `services/support_draft_service.py`, `services/pending_action_service.py`: Support ticket persistence, conversational draft state (`collecting` / `proposed`), and idempotent action confirmation.
- `services/notification_service.py`: Customer-isolated notifications for `loan_emi`, `banking_alert`, `support_update`, and `security_alert`.
- `services/gnani_speech.py`, `services/speech_adapters.py`, `services/speech_storage.py`, `services/prisma_config.py`: Gnani Prisma V3 STT and Timbre V2.5 TTS adapters and temporary upload lifecycle.
- `services/llm_adapters.py`, `services/llm_registry.py`, `services/llm_interfaces.py`: Groq (`openai/gpt-oss-20b`) primary adapter and Gemini adapter.

### Frontend (`frontend/`)
- `frontend/app.py`: Main Streamlit dashboard shell, navigation, balance hero, and floating copilot integration.
- `frontend/pages/`: `assistant.py`, `banking.py`, `financial_intelligence.py`, `scam_detection.py`, `customer_support.py`, `account_opening.py`.
- `frontend/components/`: `floating_assistant.py`, `wake_word.py`, `voice_composer.py`, `voice_capture/voice.js`, `fintech_ui.py`, `conversation.py`, `conversation_history.py`, `account_application_chat.py`.

---

## 3. P0 Critical Stability & Voice/Conversational Fixes

- **Wake-word host (`frontend/components/wake_word.py`):** Verified docstring and panel-independent `st.container(key="vaani-wake-host")` mount for `render_compact_voice(state)` so `"Hey Vaani"` initialization does not require opening the floating panel first (`frontend.test_ui_refinements`: `5/5` passed).
- **Voice lifecycle (`frontend/components/voice_capture/voice.js`):** Verified `Stop audio` control, `not-allowed` permission handling, `this.stop()`, `processLocally = true`, and standby/speaking/capturing state transitions (`46/46` passed in `node frontend/test_voice_lifecycle.js`).
- **Composer & Enter-to-send (`frontend/pages/assistant.py`, `frontend/assets/styles.css`):** Verified sticky bottom composer (`[class*="st-key-copilot_text_input_"]`), `area.blur()` prior to `sendBtn.click()`, and `resetComposerLock` fallback.
- **Intent arbitration & ticket confirmation (`services/assistant_service.py`):** Verified `_is_explicit_ticket_edit`, `explicit_topic_switch`, `explicit_support_resume`, `_is_explicit_support_confirmation`, and idempotent replay on executed `create_support_ticket` actions.
- **Multilingual prompt policy (`services/llm_adapters.py`):** Verified dedicated banking-domain policy and natural code-mixed Indian language instructions (`"mirror that mix naturally"`).

---

## 4. P1 Feature Audit & Test Failure Resolutions

All 5 pre-existing failures from the initial 470-test backend discovery run were investigated and resolved:

1. **Notification ordering & test isolation (`services/notification_service.py`, `backend/test_phase4_voice_support.py`):**
   - **Root cause:** `list_notifications` ordered only by `created_at DESC` with `LIMIT 25`, causing older `loan_emi` alerts to be pushed out when `data/vaanishield.db` accumulated >25 `security_alert` / `support_update` rows.
   - **Fix:** Updated `list_notifications` in `services/notification_service.py` to sort `ORDER BY is_read ASC, created_at DESC` so unread notifications stay prioritized, and updated `test_sync_notifications_loan_emi_and_idempotency` in `backend/test_phase4_voice_support.py` to pass `limit=500` when scanning all synced categories.
2. **Multilingual `response_language` preservation (`backend/test_speech_integration.py`, `backend/test_transaction_risk_assistant.py`):**
   - **Root cause:** `test_speech_input_transcribes_and_persists_transcript_only` (Kannada-English `"ನನ್ನ balance"` with `detected_languages=["kn-IN", "en-IN"]`) and `test_requested_hindi_labels_are_preserved_and_english_engine_text_is_disclosed` (explicit `response_language="hi-IN"`) asserted the legacy `"en-IN"` fallback instead of the preserved `"kn-IN"` / `"hi-IN"` response language.
   - **Fix:** Updated those two assertions to assert `"kn-IN"` and `"hi-IN"` respectively.
3. **Refactored UI structure assertions (`backend/test_phase3_refinements.py`):**
   - **Root cause:** `test_wake_word_greeting_is_english_and_filters_english_voices` and `test_markdown_table_prose_converts_bold_markers_and_copilot_has_sticky_plus_button` checked for legacy inline JS in `wake_word.py` and the old `floating-assistant-new` button in `floating_assistant.py` prior to the `voice.js` / `popover_new_conversation` refactor.
   - **Fix:** Updated the structural assertions to check `render_compact_voice` in `wake_word.py`, `"Say Hey Vaani"` in `voice.js`, and `key="popover_new_conversation"` in `frontend/pages/assistant.py`.

---

## 5. P2 Multi-Step Agentic Orchestration & Financial Intelligence

- **Multi-step balance-decrease orchestration (`services/assistant_service.py`):**
  - Added `_is_balance_decrease_query(text)` covering English, Hindi, and Kannada balance-drop phrasing (e.g., `"Why did my account balance decrease?"`, `"Why did my balance drop?"`, `"बैलेंस क्यों कम"`, `"ಬ್ಯಾಲೆನ್ಸ್ ಏಕೆ ಕಡಿಮೆ"`).
  - Updated `_required_tools_for_question` to require `{get_account_balance, get_recent_transactions, get_category_breakdown, detect_unusual_spending}` together so `_plan_multi_read_tools` executes all 4 owner-scoped reads in parallel for the latest transaction period.
  - Added `AssistantOrchestrator._format_balance_change_summary(by_tool)` inside `_format_multi_read_results` to synthesize a grounded **"Balance Change Analysis & Next Steps"** section: recent debit subtotal & largest debit merchant, top spending category, unusual spending spike status (50% / ₹500 threshold), and actionable next steps (transaction risk assessment, support ticket dispute, or budget recommendations).
- **Regression test (`backend/test_task3_conversational_intelligence.py`):**
  - Added `test_balance_decrease_orchestrates_multistep_analysis_and_next_step`, verifying all 4 tools execute and the grounded analysis + recommended next step appear in `assistant_text`.

---

## 6. P3 UI/UX & Design-System Enhancements

- Added `render_empty_state_html(title, subtitle, icon)` and `render_page_header_html(title, subtitle, badge)` in `frontend/components/fintech_ui.py` using `html.escape` and `textwrap.dedent` to prevent Markdown code-block escaping in Streamlit.
- Added matching `.vaani-empty-state`, `.vaani-empty-icon`, `.vaani-empty-title`, `.vaani-empty-subtitle`, `.vaani-page-header`, `.vaani-header-badge`, `.vaani-page-title`, and `.vaani-page-subtitle` tokens in `frontend/assets/styles.css`.
- Preserved existing `st.info` contract in `frontend/pages/customer_support.py` required by `frontend/test_customer_support.py`.

---

## 7. Files Modified / Added in This Sprint

- `frontend/components/wake_word.py` (docstring alignment for hidden-tab pause contract)
- `services/notification_service.py` (unread-first ordering in `list_notifications`)
- `services/assistant_service.py` (`_is_balance_decrease_query`, multi-step balance-decrease tool planning, and `_format_balance_change_summary`)
- `frontend/components/fintech_ui.py` (`render_empty_state_html`, `render_page_header_html`)
- `frontend/assets/styles.css` (P3 empty-state and page-header styles)
- `backend/test_phase3_refinements.py` (updated structural assertions for `voice.js` and `popover_new_conversation`)
- `backend/test_phase4_voice_support.py` (`limit=500` for notification category scan)
- `backend/test_speech_integration.py` (updated expected `response_language` to `"kn-IN"`)
- `backend/test_transaction_risk_assistant.py` (updated expected `response_language` to `"hi-IN"`)
- `backend/test_task3_conversational_intelligence.py` (added `test_balance_decrease_orchestrates_multistep_analysis_and_next_step`)
- `reports/AUTONOMOUS_ENGINEERING_SPRINT_REPORT.md` (this report)

---

## 8. Security, Auth & Isolation Checks

- All assistant reads and multi-step orchestrations remain bound to `CustomerPrincipal` server-side (`customer_id` / `customer_key` resolved from authenticated principal, never trusted from LLM arguments).
- `_safe_value` continues to strip internal identifiers (`customer_id`, `customer_key`, `internal_id`, `account_id`) before LLM/API exposure.
- `services/notification_service.py` queries remain strictly scoped by `WHERE customer_key = ?`.
- No secrets, `.env` files, or API credentials were exposed or modified.

---

## 9. Speech & Multilingual Readiness

- Gnani Prisma V3 STT (`services/gnani_speech.py`, `services/speech_adapters.py`) and Timbre V2.5 TTS remain the configured speech providers, with Groq Whisper fallback intact.
- Code-mixed Kannada/English and Hindi requests preserve `response_language` (`kn-IN`, `hi-IN`) end-to-end without unintended `"en-IN"` downgrade.
- All speech tests in this sprint ran against mocked/unit adapters; no paid Gnani or Groq API calls were triggered during verification.

---

## 10. Database & Data Integrity

- SQLite (`data/vaanishield.db`) schema and seeded demo accounts (`demo-arjun`, `demo-priya`, `demo-rahul`) were preserved without Supabase migration or destructive resets.
- `TestPhase4LoanEMIConsistency` continues to verify Arjun's active Personal Loan (`₹13,080.00` due `2026-12-05`).

---

## 11. Performance & Concurrency Observations

- `_plan_multi_read_tools` executes independent read tools (including the 4-tool balance-decrease plan) concurrently via `ThreadPoolExecutor` in `services/assistant_service.py`, avoiding sequential LLM round-trips for multi-read analytical queries.

---

## 12. Verification Results (Latest Post-Edit Runs)

| Suite | Command | Result | Scope / Notes |
| --- | --- | --- | --- |
| Backend Unit & Integration | `.venv\Scripts\python.exe -m unittest discover -s backend` | **471 tests in 113.471s — OK** (`0` failures, `0` errors, `0` skipped) | Mocked LLM/speech providers; includes new multi-step balance-decrease test |
| Frontend Unit & Integration | `.venv\Scripts\python.exe -m unittest discover -s frontend` | **187 tests in 15.021s — OK (`skipped=1`)** (`0` failures) | Mocked Streamlit/API test client |
| Voice Lifecycle (JS) | `node frontend/test_voice_lifecycle.js` | **46 / 46 passed** (`0` failed, `0` skipped) | Simulated browser Web Speech / MediaRecorder lifecycle |

---

## 13. Known Limitations & Risks

- **Live Browser Voice & Audio:** End-to-end microphone capture, Chrome `SpeechRecognition`, and live Timbre audio playback in a real browser tab were not executed in this headless verification pass (covered only by mocked/simulated JS and Python tests).
- **Live Groq / Gnani Quota:** Live provider latency and rate-limit behavior were not exercised during this sprint to avoid consuming paid API credits.

---

## 14. Recommended Next Steps for Manual / Staging QA

1. Start the FastAPI backend and Streamlit frontend locally and verify `"Hey Vaani"` wake-word activation, `Stop audio` interruption, and Enter-to-send in Chrome.
2. Test `"Why did my account balance decrease?"` in the live Vaani AI panel to confirm real Groq + Prisma/Timbre round-trip latency and formatting.
3. Review the new `render_empty_state_html` and `render_page_header_html` components in `frontend/components/fintech_ui.py` for incremental rollout across additional pages if desired.

