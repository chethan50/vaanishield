# VAANISHIELD — AGENTIC CAPABILITY AND WORKFLOW AUDIT

**Audit Date:** 2026-11-26  
**Scope:** Complete read-only audit of VaaniShield's backend orchestration, tool router, domain workflows, `PendingAction` confirmation lifecycle, document/KYC pipelines, voice & multilingual continuity, and frontend-to-backend agentic contracts.  
**Repository Baseline:** `c:\Users\cc402\OneDrive\Desktop\vaanishield`  
**Database Integrity Verification (`data/vaanishield.db` SHA-256):** `16CABC3BBCF10255C8C2C26C4BBE6E30CAD1687EFD946B3A6B542F18ACA893D3` (`LastWriteTime: 2026-11-26 17:27:01`, verified unmodified during this read-only audit)

---

## Executive Verdict

VaaniShield is **not yet a general-purpose agentic banking copilot**. It is currently a **deterministic-first, read-heavy conversational assistant with four bespoke, domain-specific mini-workflows** (Account Opening, Customer Support Ticketing, Card Incident/Replacement, and Account Disambiguation/Statements/Security) bolted onto a 9,540-line monolithic orchestrator (`services/assistant_service.py`).

### Flagship Scenario Verdict: `"Hey Vaani, get me a new card."`

**Classification: `NOT IMPLEMENTED` (with unguarded LLM hallucination risk)**

1. **Zero new-card issuance capability exists anywhere in the stack.** There are no database tables, Pydantic contracts, services, agent tools, HTTP routes, or UI flows for applying for a new debit or credit card. No production code outside `services/seed_data.py:322` inserts rows into the `cards` table. Existing card workflows cover only read-only details, security toggles (`freeze_card`, `unfreeze_card`, `block_card`), and existing-card incident/replacement tracking (`services/card_workflows.py:19-29`).
2. **In live LLM mode (`llm_provider is not None`), the request falls into an unguarded free-text LLM path:**
   - All pre-LLM deterministic interceptors (`services/assistant_service.py:8979-9021`) return `None` (`card_workflow_assistant.py:10` regex requires `new card.{0,40}(?:lost|stolen|damaged|expired)` in English, though Hindi transliteration `naya card` matches unconditionally).
   - `_required_tools_for_question()` (`services/assistant_service.py:2970-2987`) checks `"my"/"mine"` (misses `"me"`) and `"cards"/"debit card"/"credit card"` (misses singular `"card"`) and returns `frozenset()`.
   - Because `allowed_tool_names` is empty (`:5895-5916`), `tool_catalog = ()` (zero tools are exposed to the LLM).
   - **Critical Hallucination Risk:** The post-generation fabricated-claim guard (`services/assistant_service.py:6400-6438`) only inspects `account_status_context` / `documents|kyc|application|account` claims. It does **not** detect or block hallucinated claims such as *"I have submitted your new card request"*.
3. **In fallback mode (`llm_provider is None`),** `RuleBasedIntentRouter.RULES` (`services/assistant_service.py:3777`) matches the substring `"card"` and silently calls `get_card_details`, listing existing cards instead of initiating or declining a new card application.

### Systemic Finding

Every existing multi-step capability has been built with its own custom state table, custom regex parser, custom confirmation contract, and custom error handling. Furthermore, auditing traced execution paths (rather than trusting function names or unit tests that mock `llm_provider=None`) uncovered **critical live-mode defects**, including:
- `propose_pay_loan_emi` is **completely unreachable in live LLM mode** (`assistant_service.py:2544-2551, 5895-5916, 6735-6738`).
- `DocumentAttachment.extracted_text` is **client-trusted**, and omitted/unknown `attachment_id`s bypass ownership checks (`backend/api_models.py:107-113`, `services/document_processing_service.py:331-356`).
- `available_investigation_refs` grounding validation is **unreachable dead code** nested inside `elif support_tool:` (`assistant_service.py:6624, 6674-6683`).
- `turn_id` and `assistant_turn_id` are **swapped** on live frontend chat messages (`frontend/components/conversation.py:261, 291`), causing user-message deletion to delete the wrong turn.

---

## 1. Existing Architecture

### 1.1 High-Level Stack & Codebase Footprint
- **Backend API (`backend/` — 24 non-test modules):** FastAPI application mounted in `backend/main.py`, organized into 19 domain routers (`assistant_routes.py`, `assistant_voice_routes.py`, `conversation_routes.py`, `customer_routes.py`, `card_workflow_routes.py`, `account_application_routes.py`, `customer_support_routes.py`, `investigation_routes.py`, `scam_routes.py`, `scam_report_routes.py`, `transaction_risk_routes.py`, `payment_intelligence_routes.py`, `transaction_intelligence_routes.py`, `loan_advisor_routes.py`, `loan_eligibility_routes.py`, `loan_simulation_routes.py`, `sms_threat_routes.py`, `voice_routes.py`, and deprecated `agent_routes.py`).
- **Domain & AI Services (`services/` — 66 non-test modules):** Dominated by `services/assistant_service.py` (564 KB / 9,540 lines), `services/account_application_service.py` (115 KB), `services/agent_tools.py` (89 KB), `services/account_application_assistant.py` (83 KB), `services/database.py` (80 KB / 45+ SQLite tables), and `services/account_management_assistant.py` (57 KB).
- **Frontend (`frontend/`):** Streamlit multi-page application + docked Vaani AI floating copilot (`frontend/components/floating_assistant.py`, `frontend/pages/assistant.py`, `frontend/components/conversation.py`, `frontend/components/voice_capture/voice.js`), communicating with FastAPI via `frontend/services/api_client.py` using HttpOnly session cookies.
- **Database:** Local SQLite (`data/vaanishield.db`) with `BEGIN IMMEDIATE` write transactions in security-sensitive services and `PRAGMA query_only=ON` in read-only advisory/fraud services.

### 1.2 Assistant Turn Request Flow (`POST /api/v1/assistant/turns`)

```
Client (Text / Voice WAV / Attachments)
  │
  ├─► POST /api/v1/assistant/turns (backend/assistant_routes.py:38-72)
  │     ├─► get_authenticated_principal (HS256 HttpOnly cookie + fail-closed revocation check)
  │     ├─► enforce_rate_limit("assistant", subject=customer_key)
  │     └─► AssistantOrchestrator.process_turn() (services/assistant_service.py:4949-4984)
  │           └─► _process_turn() (:8786-9337)
  │                 ├─► 1. Principal & conversation ownership check (:8790-8808)
  │                 ├─► 2. client_turn_id idempotency / retry check (:8811-8864)
  │                 ├─► 3. Speech mode → GnaniPrismaTranscriber.transcribe() (:8873-8888)
  │                 ├─► 4. Language detection & previous_language continuity (:8894-8937)
  │                 ├─► 5. Attachment check + redact_card_text() + save_user_turn() (:8939-8969)
  │                 ├─► 6. Deterministic Pre-LLM Cascade (Stages 1–8, :8979-9021)
  │                 ├─► 7. _llm_response() (:5127-7035) [if llm_provider configured]
  │                 │        ├─► Stage 9: Deterministic in-LLM interceptors (wake word,
  │                 │        │     account opening, scam guards, deposit rates, support drafts)
  │                 │        ├─► Stage 10: _multi_read_plan() parallel ThreadPoolExecutor(5)
  │                 │        └─► Stage 11: Constrained LLM tool loop (Groq/Gemini)
  │                 │              └─► Post-tool deterministic overrides & grounding guards
  │                 ├─► 8. Fallback RuleBasedIntentRouter (:9100-9239) [if llm_provider is None]
  │                 └─► 9. redact_card_text() + spoken TTS synthesis (Timbre v2.5) + save_assistant_turn()
  └─► AssistantTurnResponse (text, speech_output, tool_results, pending_action, cards)
```

### 1.3 Routing Arbitration: Deterministic vs. LLM

Routing is **heavily deterministic**. The LLM (`GroqLLMProvider` default `openai/gpt-oss-20b` or `GeminiLLMProvider` `gemini-2.5-flash` via `services/llm_registry.py:9-83`) is only reached after **10 deterministic stages decline the turn**:

| Stage | Handler | Location | Bypasses LLM? |
|---|---|---|---|
| 1 | `account_security_control_turn` | `assistant_service.py:8979-8982`, `account_management_assistant.py:641-723` | Always |
| 2 | `payment_fraud_turn` | `assistant_service.py:8983-8984`, `payment_intelligence_assistant.py:81-185` | Always |
| 3 | `transaction_turn` | `assistant_service.py:8985-8988`, `transaction_intelligence_assistant.py:8-38` | Always |
| 4 | `advisor_turn` | `assistant_service.py:8989-8990`, `loan_advisor_assistant.py:10-89` | Always |
| 5 | `eligibility_turn` | `assistant_service.py:8991-8992`, `loan_eligibility_assistant.py:108-187` | Always |
| 6 | `simulation_turn` | `assistant_service.py:8993-8994`, `loan_simulation_assistant.py:10-36` | Always |
| 7 | `run_card_turn` → `run_card_workflow_turn` | `assistant_service.py:8995-9000`, `card_assistant.py:21-114`, `card_workflow_assistant.py:25-147` | Always |
| 8 | `account_management_turn` | `assistant_service.py:9015-9021`, `account_management_assistant.py:726-1121` | Always |
| 9 | Wake word, `run_account_application_turn`, scam guards, deposit-rate guard, support draft state machine | `assistant_service.py:5140-5893` | Always |
| 10 | `_multi_read_plan` (≥2 read tools executed concurrently) | `assistant_service.py:5934-6060` | Always |
| 11 | Constrained LLM tool loop (`allowed_tool_names` whitelist) | `assistant_service.py:6088-7035` | Uses LLM |
| 12 | `RuleBasedIntentRouter` + `FeatureRegistry` (when `llm_provider is None`) | `assistant_service.py:9100-9239, 3690-3854` | Always |

**Key Architectural Property:** Even in Stage 11, the LLM **cannot freely select from the 62 exposed tools**. `tool_catalog` is filtered to `allowed_tool_names` (`assistant_service.py:5895-5916`), which is strictly computed by deterministic regex rules (`_required_tools_for_question` + `support_create_active` + `investigation_mutation_request`). If `allowed_tool_names` is empty, the LLM receives zero tools (`()`). For `en-IN`, even after the LLM runs a single read tool in `_MULTI_READ_LABELS`, lines `6445-6470` discard the LLM prose and substitute `_format_multi_read_results(...)`.

### 1.4 Tool Registry & Governance (`services/agent_tools.py`)
- **64 tools registered** in `TOOL_DEFINITIONS` (`agent_tools.py:209-534`) and classified in `_TOOL_GOVERNANCE_SPECS` (`:1377-1835`).
- **62 tools** listed in `LLM_TOOL_NAMES` (`assistant_service.py:3245-3268`); 2 tools (`get_customer_profile`, `get_customer_context`) are `BLOCKED` from LLM exposure (though still callable via direct `execute_tool`).
- **Effect classes:** `READ_ONLY`, `REFERENCE_INIT_READ` (mints opaque `TR-`/`VSC-`/`VSL-`/`VSA-` public refs), `ASSESSMENT_READ` (persists `scam_assessments` / `transaction_risk_assessments`), `DRAFT_MUTATION` (`start_account_application`, `update_account_application`, `create_card_replacement_draft`), and `PROPOSAL` (creates `PendingAction` or review digest).
- **Direct bypasses outside `agent_tools.py`:** `account_management_assistant.py` directly invokes `account_security_service` (`freeze_account`, `unfreeze_account`, `cancel_account_status_change`, `read_security_status`) and `account_statement_service.create_statement_download_token` without going through `execute_tool`.

### 1.5 Fragmented Workflow State Stores & Confirmation Architecture

VaaniShield has **no unified workflow engine**. Instead, state and confirmations are scattered across **4 incompatible workflow state stores** and **3 separate confirmation mechanisms**:

| Workflow State Store | Scope Key | TTL / Expiry | Handles Topic Switch? |
|---|---|---|---|
| `support_ticket_drafts` (`database.py:1069`) | `(conversation_id, customer_key)` | None (overwrites terminal) | Yes (`_is_explicit_topic_switch`) |
| `card_workflow_contexts` (`database.py:241`) | `(customer_key, session_id, conversation_id)` | Session lifetime (lost on re-login) | Partial (CARD_SELECTION hijack risk) |
| `account_clarifications` (`database.py:754`) | `(customer_key, conversation_id)` | 600s | Broken (expired row hijacks next turn) |
| `account_applications` (`database.py:997`) + `history[-1]` regex | `customer_key` (one active draft) | None | Yes (`_GLOBAL_BLOCK` / `_OPEN_BLOCK`), but slot tracking uses fragile text regex |

| Confirmation Mechanism | Backing Table / Endpoint | Action Types | Confirmation Method | Double-Click Idempotent? |
|---|---|---|---|---|
| **Primary `PendingAction`** | `pending_actions` (`database.py:644`) / `POST /api/v1/assistant/confirmations/{id}` | `create_support_ticket`, `freeze/unfreeze/block_card`, `report_card_incident`, `*_card_replacement`, `pay_loan_emi`, `freeze/unfreeze_account` | Button (all); **plus** Voice/Text verbal confirm for `create_support_ticket` only (`assistant_service.py:5527-5577`) | Support & Loan EMI: **Yes**. Cards & Accounts: **No (409)** |
| **Investigation `PendingAction`** | `investigation_pending_actions` (`database.py:943`) / `POST /api/v1/assistant/investigation-confirmations/{id}` | `create/link/note/change_status/close_investigation` | Strictly `Literal["button"]` | **No (409)** |
| **Review Digest / Direct Button** | `account_applications.review_digest` (`POST .../submit`, `POST .../cancel`) & `SupportTicketCloseConfirmation` (`PATCH .../status`) | Account opening submit/cancel; Support ticket close | Strictly `Literal["button"]` | Account submit: **409** after submit; Support close: **409** |
| **Legacy Unused Table** | `card_action_confirmations` (`database.py:1415`) | Unused legacy table | N/A | N/A |

### 1.6 Auth, Privacy & Provider Egress Controls (Verified Strengths)
- **Authentication (`backend/auth.py`):** HS256 JWT in HttpOnly, `SameSite=Strict`, `path=/api`, `Cache-Control: no-store` cookie (`vaanishield_demo_session`, 1h TTL). Fail-closed revocation check against `revoked_sessions` and `auth_sessions.revoked_at` (HTTP 503 on SQLite failure). All 19 customer routers enforce `Depends(get_authenticated_principal)`.
- **Provider Egress Firewall (`services/provider_egress.py`):** Closed per-tool output contracts (`ClosedObjectSpec`), `HARD_EXCLUDED_KEYS` (internal IDs, PII, digests, tokens, `confirmation_id`), last-4 masking, and regex scrubbing enforced in both `GeminiLLMProvider` (`llm_adapters.py:635,654`) and `GroqLLMProvider` (`llm_adapters.py:1177,1189`).
- **Storage Redaction (`services/card_privacy.py`):** Scrubs 12–19 digit card/account numbers, PIN/CVV/OTP/passwords, and delivery addresses before persisting chat turns (`assistant_service.py:8941,9245`).

---

## 2. Complete Feature Capability Matrix

### Legend
- **IV** = `IMPLEMENTED AND VERIFIED` (traced end-to-end across chat/voice, service, DB, and controls)
- **II** = `IMPLEMENTED BUT INCOMPLETE` (core flow works, but verified defects or missing sub-capabilities block full end-to-end completion)
- **PI** = `PARTIALLY IMPLEMENTED` (exists in REST/UI or single-turn read-only form, lacks conversational multi-step orchestration or execution)
- **NI** = `NOT IMPLEMENTED` (no backend workflow, schema, or execution path exists)
- **UV** = `UNKNOWN / NOT VERIFIED`

| Banking Feature / Workflow | Overall Status | Intent Detection | Auth Context Fetch | Missing-Field Detection | Multi-Turn Slot Collection | Doc Upload & Validation | Eligibility / Policy Check | Explicit Confirmation | Backend Execution | Post-Exec Verification | Audit Logging | Interrupt & Resume | Voice & EN/HI/KN Continuity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **1. New Card Application ("get me a new card")** | **NI** | **NI** (unguarded LLM fallthrough) | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** |
| **2. Card Security Ops (Freeze / Unfreeze / Block)** | **IV** (chat/UI) / **II** (voice) | **IV** (`card_assistant.py`) | **IV** | **IV** (disambiguates multi-card) | **PI** (card selection only) | N/A | **IV** (`BLOCKED` terminal, version check) | **IV** (Button `PendingAction`) | **IV** (`card_operations.py`) | **PI** (`rowcount` + notif; no re-read) | **IV** (`audit_logs`) | **PI** | **II** (button-only confirm; EN prompts) |
| **3. Card Incident & Replacement** | **II** | **IV** (`card_workflow_assistant.py`) | **IV** | **II** (address checks only prior apps, misses `customers`) | **II** (`card_workflow_contexts`, no chat cancel) | N/A | **IV** (single active replacement index) | **IV** (Button + address checkbox) | **IV** (synthetic lifecycle only) | **PI** (in-tx only) | **IV** (`audit_logs` + events) | **II** (session-bound; selection hijack risk) | **II** (HI/KN disclaimer only; EN operational prompts) |
| **4. Account Opening & KYC Onboarding** | **II** | **IV** (`account_application_assistant.py`) | **IV** (auto-prefill + conflict detection) | **IV** (3-layer `onboarding_policy.py`) | **II** (8 core fields via fragile `history[-1]` regex; extended fields UI-only) | **IV** (strict PDF/image validation, SHA-256, copy-reuse; UI upload) | **IV** (regulatory + product + demo rules) | **IV** (Button `review_digest` + synthetic OTP) | **IV** (atomic `provision_account`) | **IV** (unique `source_application_id` + status/timeline) | **IV** (`audit_logs` + redacted events) | **IV** (persists across conversations + resume consent) | **II** (HI/KN redirects missing fields to form) |
| **5. Account Freeze / Unfreeze (Close Blocked)** | **IV** | **IV** (`account_management_assistant.py`) | **IV** | **IV** (account + reason) | **II** (`account_clarifications`, expiry hijack bug) | N/A | **IV** (state_version + close blocked) | **IV** (Button `PendingAction`, 180s TTL) | **IV** (`account_security_service.py`) | **PI** (`rowcount == 1`) | **IV** (`account_security_audit_logs`) | **II** (expiry hijack bug) | **II** (button-only confirm) |
| **6. Account Statement Generation (CSV/PDF)** | **II** | **IV** (`account_management_assistant.py`) | **IV** | **II** (account + period; format silently defaults CSV) | **II** (`account_clarifications`; follow-up drops format) | N/A | **IV** (ownership + date checks) | N/A (read-only export) | **IV** (600s single-use `VSDL-` token) | **PI** (`content_sha256` saved, not verified on download) | **NI** (no `audit_logs` entry) | **II** | **II** (download requires UI click) |
| **7. Loan EMI Payment** | **II** (Broken in Live LLM!) | **II** (works in fallback; **unreachable in live LLM mode**) | **IV** | **NI** (silently picks `loans[0]` & first funded account) | **NI** | N/A | **IV** (exact full EMI, active loan/acct, balance) | **IV** (Button `PendingAction`, idempotency key) | **IV** (atomic debit + tx + ledger; **bug: final EMI doesn't close loan**) | **PI** (in-tx `rowcount`, separate receipt GET) | **IV** (`audit_logs` incl. failed rollback) | **NI** | **II** (broken in live LLM; button-only) |
| **8. Loan Eligibility / Advisor / Simulator** | **PI** | **IV** (pre-LLM regex) | **IV** | **PI** (flags `INSUFFICIENT_DATA` / multi-loan) | **NI** (stateless single-turn; follow-up fails) | N/A | **IV** (`PRAGMA query_only=ON`) | N/A (read-only) | N/A (advisory only) | N/A | **NI** | **NI** | **PI** (chat drops dated prepayments) |
| **9. New Loan Application / Prepayment / Closure** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **PI** (read-only eligibility exists) | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** |
| **10. Customer Support Ticketing (Create & Close)** | **II** | **IV** | **IV** (matches recent tx) | **IV** (slot-by-slot EN/HI/KN) | **IV** (`support_ticket_drafts`, edits, cancel) | **PI** (general attachment not linked to ticket) | **IV** (`CUSTOMER_CLOSE_ELIGIBLE`) | **II** (Create: Button + verbal voice; Close: Button only; verbal expired fallthrough bug) | **IV** (`customer_support_service.py`) | **IV** (replay verifies `support_cases` row) | **PI** (`support_case_events` lacks origin/method; not in `audit_logs`) | **IV** (`_is_explicit_topic_switch` + resume) | **IV** (EN/HI/KN + Kanglish/Hinglish; verbal create) |
| **11. Scam Detection (Message / Call / SMS)** | **II** | **IV** (text/call); **NI** (SMS tool / attachment) | **IV** | **IV** (asks for message text if omitted) | **PI** (follow-up via `scam_assessment_id`) | **II** (scam screenshots bypass deterministic engine!) | **IV** (deterministic `scam_risk_engine.py`) | N/A (assessment write) | **IV** (`scam_assessments`, 30d transcript TTL) | **IV** | **PI** (assessment row only) | **IV** | **IV** (Prisma STT -> voice scam + EN/HI/KN) |
| **12. Transaction Risk & Payment Fraud Intelligence** | **IV** (backend) / **II** (chat UI) | **IV** (`payment_fraud_turn` + risk tools) | **IV** | **IV** (requires `TR-` ref) | **PI** | N/A | **IV** (deterministic fingerprint) | N/A | **IV** (`transaction_risk_assessments`) | **IV** | **PI** | **IV** | **II** (`transaction_risk_assessment` card dropped in live chat UI) |
| **13. Personal Security Investigations** | **II** | **II** (EN-only; requires noun+verb same turn) | **IV** | **NI** (no draft/slot collection) | **NI** | **PI** (links prior assessments, not SMS threats) | **II** (transition & link checks skipped at proposal time) | **IV** (Button `investigation_pending_actions`; non-idempotent 409) | **IV** (`investigation_service.py`) | **IV** (re-reads row post-mutation) | **PI** (`investigation_events` only; declines/fails unaudited) | **NI** | **NI** (EN-only templates; button-only) |
| **14. Spending Analytics & Financial Advisory** | **IV** (read-only) / **NI** (custom budgets) | **IV** (multi-read parallel + single-tool) | **IV** | **PI** | **PI** (limited `_resolve_contextual_follow_up`) | N/A | N/A | N/A | **IV** (read-only metrics); **NI** (save budgets/alerts) | **PI** (EN deterministic override; HI/KN unguarded) | **NI** | **IV** | **II** (4 tools lack spoken TTS builders; HI/KN prose unguarded) |
| **15. Profile & Contact Updates** | **PI** (REST/UI only) | **NI** (no chat tool/route) | **IV** (REST) | **NI** | **NI** | **NI** | **IV** (REST field validation) | **NI** (no OTP / `PendingAction`) | **IV** (`PATCH /api/v1/me/profile`) | **PI** | **IV** (`profile_change_audit_logs`) | **NI** | **NI** |
| **16. Notifications Management** | **PI** (REST/UI only) | **NI** (no agent tool) | **IV** (REST) | **NI** | **NI** | N/A | N/A | N/A | **IV** (REST list/read/read-all) | N/A | **NI** | **NI** | **NI** |
| **17. Fund Transfers / UPI / Bill Pay / Add Money** | **NI** | **PI** (fallback blocks as `CONFIRMATION_FLOW_UNAVAILABLE`) | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** |
| **18. Transaction Dispute / Chargeback** | **NI** (generic support ticket only) | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** |
| **19. Open FD / RD / SIP** | **NI** | **PI** (`_is_deposit_rate_question` disclaims catalog) | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** | **NI** |

---

## 3. Existing Workflow Implementations (Traced Code Paths)

### 3.1 Deep Trace: `"Hey Vaani, get me a new card."`
1. **Entry (`backend/assistant_routes.py:38-46` → `services/assistant_service.py:8786`):** Authenticated `CustomerPrincipal` validated, user turn saved to `conversation_turns`.
2. **Pre-LLM Cascade (`assistant_service.py:8979-9021`):**
   - `account_security_control_turn`, `payment_fraud_turn`, `transaction_turn`, `advisor_turn`, `eligibility_turn`, `simulation_turn` → all return `None`.
   - `run_card_turn` (`services/card_assistant.py:21-114`) → matches only freeze/unfreeze/block → returns `None`.
   - `run_card_workflow_turn` (`services/card_workflow_assistant.py:10, 25-147`) → English regex requires `new card.{0,40}(?:lost|stolen|damaged|expired)` → returns `None`. *(Asymmetry: Hindi transliteration `naya card` matches unconditionally and routes into existing-card replacement!)*
   - `account_management_turn` → returns `None`.
3. **Live LLM Path (`_llm_response`, `:5127`):**
   - `run_account_application_turn` → returns `None`.
   - `_required_tools_for_question` (`:2970-2987`) checks `("my" in q or "mine" in q)` and `("cards" in q or "debit card" in q or "credit card" in q)`. `"Hey Vaani, get me a new card"` has `"me"` and singular `"card"` → returns `frozenset()`.
   - `allowed_tool_names` (`:5895-5916`) is empty → `tool_catalog = ()`.
   - LLM responds in free-form prose with **no tool grounding** and **no card-issuance hallucination guard** (`:6410-6438` checks only account/KYC terms).
4. **Fallback Path (`llm_provider is None`, `:9100-9239`):**
   - `RuleBasedIntentRouter.RULES` (`:3777`) matches `"card"` → invokes `get_card_details` → returns existing cards with no indication that new card issuance is unavailable.

### 3.2 Account Opening Assistant (Most Mature Workflow)
- **Modules:** `services/account_application_service.py` (115 KB — includes `approve_application:2312` and `provision_account:2350`; note `account_provisioning_service.py` does not exist), `services/onboarding_policy.py`, `services/account_application_assistant.py` (83 KB), `services/kyc_document_validation.py`, `backend/account_application_routes.py`.
- **Strengths (reusable reference patterns):**
  - Single active draft constraint (`idx_account_applications_one_active`).
  - Declarative 3-layer policy engine (`REGULATORY_BASELINE`, `PRODUCT_POLICY`, `BANK_DEMO_POLICY`).
  - Automatic customer pre-population from `customers` + unambiguous prior `SUBMITTED` applications, with explicit conflict flagging (`_existing_field_conflicts`) and verified KYC document copy-reuse.
  - Explicit resume consent (yes/no), automatic review invalidation (`_invalidate_review`) on any field mutation, salted-SHA-256 synthetic mobile OTP (300s TTL, 3-attempt committed lockout, 5/hr rate limit).
  - Hardened local KYC document validation (`kyc_document_validation.py`: `pypdf` strict mode rejecting `/EmbeddedFiles`, `/JS`, `/OpenAction`, `/Launch`; Pillow decompression-bomb guard; UUID disk paths with traversal and SHA-256 verification).
  - Button-only `review_digest` submission (`POST .../submit`) and atomic `provision_account` with `UNIQUE(source_application_id)` + redacted `account_application_events` & `audit_logs`.
- **Verified Weaknesses:**
  - **Fragile slot inference:** No workflow-turn state table; `account_application_assistant.py:793, 824` infers which slot was asked by regex-matching `"Please tell me your "` in `history[-1]`!
  - **Partial conversational coverage:** Only 8 core fields + `SELECT_TYPE`/`SET_EMPLOYMENT` are conversational; OVD selection, Form 60, employer/business details, initial deposit, declarations, and OTP are UI/REST-only. Hindi/Kannada missing-field prompts redirect to the form.
  - **Disk orphan leak:** `data/kyc_documents/` has no TTL/cleanup worker; even `cancel_application` leaves uploaded KYC files on disk.

### 3.3 Card Operations & Card Replacement Workflows
- **Modules:** `services/card_operations.py`, `services/card_workflows.py`, `services/card_assistant.py`, `services/card_workflow_assistant.py`, `backend/card_workflow_routes.py`.
- **Card Security (`freeze_card`, `unfreeze_card`, `block_card`):** Uses `pending_actions` (300s TTL) with `BEGIN IMMEDIATE`, optimistic locking (`cards.state_version` + `expected_status`), terminal `BLOCKED` enforcement, `audit_logs`, and fail-closed `notifications`.
- **Card Incident & Replacement:** Lifecycle `DRAFT → PENDING_CONFIRMATION → REQUESTED → APPROVED → DISPATCHED → DELIVERED` (plus `CANCELLED`/`REJECTED`), enforced by `idx_one_active_card_replacement` and `card_workflow_contexts` (`database.py:241-245`, never stores delivery addresses).
- **Verified Weaknesses:** `_saved_address` (`card_workflows.py:131-141`) only checks prior `SUBMITTED` `account_applications`, ignoring `customers` profile address; no conversational cancellation in `card_workflow_assistant.py`; `card_workflow_assistant._reply()` only prepends a Hindi/Kannada disclaimer while all operational prompts remain English-only; `card_workflow_contexts` is session-bound (lost on re-login); double-click confirmation returns HTTP 409 instead of idempotent replay.

### 3.4 Account Security & Account Statements
- **Modules:** `services/account_security_service.py`, `services/account_statement_service.py`, `services/account_management_assistant.py`, `backend/customer_routes.py`.
- **Strengths:** Multi-account disambiguation (`account_clarifications`, 600s TTL), `freeze_account`/`unfreeze_account` with `state_version` optimistic locking and `account_security_audit_logs` (`VSAA-`), intentional permanent-closure block, CSV formula-injection escaping (`_csv_safe`), and 192-bit single-use `VSDL-` statement download tokens (`410 Gone` on replay/expiry).
- **Verified Weaknesses:**
  - `account_management_turn` (`:747-761`) loads `account_clarifications` unconditionally; an expired clarification immediately hijacks the next unrelated turn with an expiry error.
  - `_extract_format` (`:93-97`) silently defaults to `"csv"` and `stmt_period_select` (`:872`) ignores format if supplied in the follow-up turn.
  - Statement generation and download write **zero audit logs**, and `consume_statement_download_token` re-runs `generate_account_statement` live (`:537-543`) without verifying the stored `content_sha256`.
  - Account security hardcodes 180s TTL (`account_security_service.py:31, 271`) instead of honoring `VAANISHIELD_PENDING_ACTION_TTL_SECONDS`, and `_clear_expired_payloads` (`:157-162`) omits `consumed_at`.

### 3.5 Loan EMI Payment & Loan Advisory / Eligibility / Simulation
- **Modules:** `services/loan_payment_service.py`, `services/loan_schedule_service.py`, `services/loan_health_service.py`, `services/repayment_intelligence_service.py`, `services/loan_eligibility_{service,assistant}.py`, `services/loan_advisor_{service,assistant}.py`, `services/loan_simulation_{service,assistant}.py`.
- **EMI Payment Engine (`loan_payment_service.py`):** Strongest financial transaction integrity in the codebase — single `BEGIN IMMEDIATE` transaction, `idempotency_key` (`UNIQUE(customer_id, idempotency_key)` + SHA-256 `request_fingerprint` + `idempotent_replay: True`), `UNIQUE(repayment_id)`, exact full-EMI validation, `schedule_version` + balance drift locking, atomic account debit + `transactions` + `loan_repayments` + `loans` update, and post-rollback `LOAN_EMI_PAYMENT_FAILED` audit logging.
- **Verified Critical Defects:**
  1. **Unreachable in Live LLM Mode:** `_required_tools_for_question` (`assistant_service.py:2544-2551`) returns `frozenset()` for EMI payment phrases; `allowed_tool_names` (`:5895-5916`) never adds `propose_pay_loan_emi`; and even if invoked, `:6735-6738` calls `_execute_tool_with_timing` without `conversation_id` or `original_turn_id`, causing `agent_tools.py:1159-1160` to raise `ValueError`. (`backend/test_loan_phase2b.py:366` missed this by patching `create_llm_provider` to `None`.)
  2. **Silent Auto-Selection (Zero Disambiguation):** `RuleBasedIntentRouter` drops loan/account args (`args = {}`), `agent_tools.py:1170-1180` silently selects `loans[0]`, and `loan_payment_service.py:187-212` silently selects the first funded account.
  3. **Loan Never Closes on Final EMI:** `loan_payment_service.py:779-788` zeros `outstanding_amount` and `remaining_tenure_months`, but never updates `loans.status = 'CLOSED'` or `loan_repayment_schedules.schedule_status = 'COMPLETED'`.
  4. **Stateless Advisory/Eligibility/Simulator:** All three assistants (`advisor_turn`, `eligibility_turn`, `simulation_turn`) are single-turn regex handlers with zero session state; follow-up replies (like `"My monthly income is 90000"` or `"Home Loan"`) fail to re-enter the handler, and dated one-time prepayments supported by the REST API are blocked in chat/voice.

### 3.6 Customer Support Ticketing
- **Modules:** `services/customer_support_service.py`, `services/support_draft_service.py`, `services/pending_action_service.py`, `services/assistant_service.py` (~1,000 lines of slot logic).
- **Strengths:** Best conversational UX in the codebase — multi-turn slot collection in EN/HI/KN + Kanglish/Hinglish, automatic transaction matching, edits with prior-proposal superseding, topic-switch pause & resume, atomic confirmation + ticket creation + draft closure, and idempotent replay.
- **Verified Weaknesses:**
  - **Verbal confirmation bypass & bugs (`assistant_service.py:5527-5581`):** Directly invokes `confirm_pending_action(..., confirmation_method="voice", confirmed=True)` even for typed messages (contradicting button-only documentation); silently falls through into the LLM loop if `conf_res.status == "expired"`; leaks SQLite connection on exception (missing `try/finally`).
  - Turn soft-deletion (`conversation_service.py:596-605`) declines `pending_actions` but leaves `support_ticket_drafts` in `status='proposed'`.
  - Frontend `frontend/pages/customer_support.py:185` hides the close control for `RESOLVED` tickets even though backend `CUSTOMER_CLOSE_ELIGIBLE` permits closing them.
  - Direct Support Page form (`POST /api/v1/me/support/tickets`) has no idempotency key; `support_case_events` omits `origin`/`confirmation_method`/`confirmation_id` and doesn't write to `audit_logs`.

### 3.7 Scam Detection, Fraud Intelligence, Investigations & Attachments
- **Modules:** `services/scam_assessment_service.py`, `services/scam_risk_engine.py`, `services/sms_threat_service.py`, `services/scam_report_service.py`, `services/transaction_risk_{service,persistence}.py`, `services/payment_investigation_service.py`, `services/investigation_service.py`, `services/document_processing_service.py`.
- **Strengths:** Deterministic risk engines (`scam_risk_engine.py`, `transaction_risk_service.py`, `payment_fraud_engine.py`), 30-day automatic transcript redaction & background scrubber (`scam_assessment_service.py:331-379`), strict separation of Android `DevicePrincipal` vs `CustomerPrincipal`, and optimistic locking (`expected_updated_at`) on investigations.
- **Verified Weaknesses:**
  - **Dead Investigation Ref Guard (`assistant_service.py:6624, 6674-6683`):** Nested inside `elif support_tool:`, never executes.
  - **No Multi-Turn or Multilingual Investigations:** Requires English noun+verb in one turn (`:5177-5184, 5902-5913`); proposal creation skips link-evidence validation, transition validation, and superseding; confirmation omits `AND deleted_at IS NULL` and returns 409 on replay.
  - **SMS Threats Isolated:** `sms_threat_events` have no assistant read tool and cannot be linked as investigation evidence (`database.py:916-918`).
  - **Broken Attachment-to-Scam Flow & Trust Boundary:** `doc_context` is unused inside `_llm_response` (`:5131`), so uploaded scam screenshots cannot trigger deterministic `assess_current_scam_message`; `DocumentAttachment.extracted_text` is accepted directly from the client; raw unredacted image bytes are sent to Gemini for OCR (`document_processing_service.py:265-299`).

---

## 4. Missing Capabilities

### 4.1 Missing Domain Banking Workflows (End-to-End)

| Priority | Missing Domain Workflow | Current State | What Is Missing |
|---|---|---|---|
| **P0 (Flagship)** | **New Debit / Credit Card Application & Issuance** (`"get me a new card"`) | **NI** | `card_applications` + events/documents tables, card product catalog & eligibility rules (income/account/KYC/existing-card caps), card variant/network/limit/delivery-address slot collection, KYC reuse/upload, confirmation & atomic synthetic card provisioning into `cards` + `card_public_refs`. |
| **P1** | **New Loan Application & Origination** | **NI** (read-only eligibility exists) | `loan_applications` workflow, loan type/amount/tenure/income/employment/collateral slot collection, income/KYC document validation, reuse of `loan_eligibility_service`, confirmation, synthetic sanction/disbursement + auto-schedule generation. |
| **P1** | **Transaction Dispute / Chargeback Workflow** | **NI** (generic support ticket only) | `transaction_disputes` lifecycle tied to `TR-` public ref, dispute reason classification (unauthorized/duplicate/merchant non-delivery), provisional hold/evidence upload, linkage to `transaction_risk_assessments` & `investigations`, confirmation & status tracking. |
| **P1** | **Loan Prepayment / Foreclosure Execution** | **NI** (simulator only) | Extend `loan_payment_service` beyond exact single-EMI equality (`:280-285`), support partial principal prepayment & full foreclosure, recalculate/version `loan_repayment_schedules`, and transition `loans.status = 'CLOSED'` on zero balance. |
| **P2** | **Fund Transfers / UPI / IMPS / NEFT / Bill Pay** | **NI** | Beneficiary directory/validation, transfer amount/rail/remarks slot collection, real-time pre-execution fraud check (`payment_fraud_engine`), explicit confirmation + idempotency key, atomic ledger debit/credit, receipt & notification. |
| **P2** | **Conversational Profile & Contact Update** | **PI** (REST/UI only) | Agent tools + multi-turn workflow over `profile_service.py` with synthetic OTP verification for mobile/email/address changes and `PendingAction` confirmation. |
| **P2** | **Fixed Deposit (FD) / Recurring Deposit (RD) / SIP Opening** | **NI** | Synthetic deposit product rate table, maturity calculator, source-account debit selection, tenure/nominee collection, confirmation & provisioning. |
| **P3** | **Conversational Notifications & Custom Budgets / Spending Alerts** | **PI** (notifications REST-only) / **NI** (budgets) | Agent tools for `list_notifications`, `get_unread_count`, `mark_notification_read`; user-configurable `customer_budgets` & threshold alert rules integrated with `notification_service.py`. |

### 4.2 Missing Universal Agentic Workflow Engine Capabilities

1. **Unified Persistent Workflow Session Store:** No single table tracks active/paused/completed multi-turn workflows, collected slots, pending prompt type, step history, and expiry across conversations and logins.
2. **Declarative Workflow Registry & Slot Schema:** Workflows cannot be registered declaratively (required/optional slots, validators, customer-context auto-fill sources, document requirements, eligibility checks, confirmation policy, executor, post-exec verifier).
3. **Structured Cross-Domain Slot Filling (LLM + Deterministic Validation):** Currently requires hundreds of lines of brittle per-domain regexes (e.g., `assistant_service.py:1520-1995`, `account_application_assistant.py`).
4. **Unified Conversational Document Intake:** No workflow can request a missing document inside chat/voice, bind an uploaded `attachment_id` (validated server-side with `kyc_document_validation` structural checks), and automatically advance the workflow state.
5. **Cross-Workflow Interruption Stack (Pause / Resume / Switch / Cancel):** Interrupting an active workflow for a balance check or switching between two workflows works only in ad-hoc ways for support tickets and account opening; `account_clarifications` and `card_workflow_contexts` actively misfire or hijack turns.
6. **Unified Confirmation & Idempotency Contract:** Confirmation TTLs (180s vs 300s), replay behavior (idempotent vs 409), confirmation channel (button-only vs verbal), and card persistence across history reload are inconsistent across domains.
7. **Post-Execution Verification Layer:** Most mutations rely solely on in-transaction `rowcount` without a standardized post-commit read-back verification contract returning authoritative persisted entity status + receipt reference.
8. **Persistent Assistant Tool & Workflow Audit Ledger:** Tool calls, blocked tool attempts, argument rejections, workflow state transitions, and declined/expired confirmations are not persisted to a queryable customer-scoped SQLite audit table.
9. **True EN/HI/KN Multilingual Prompt & Voice Parity:** Operational prompts for card replacement, investigations, account opening follow-ups, and several financial analytics spoken builders remain English-only or fallback to raw Markdown.

---

## 5. Security and Reliability Gaps

### 5.1 Critical & High Severity

| ID | Severity | Area | Exact File & Lines | Evidence & Impact |
|---|---|---|---|---|
| **SEC-01** | **CRITICAL** | Attachment Trust Boundary | `backend/api_models.py:107-113`, `services/document_processing_service.py:331-356`, `services/assistant_service.py:8948-8951` | `DocumentAttachment.attachment_id` is optional and `extracted_text` (up to 5 × 12 KB) is accepted directly from the client. `verify_attachment_ownership` only rejects IDs that exist for another customer — omitted or arbitrary IDs pass silently, and even valid IDs ignore server-stored text. Enables prompt injection and attachment spoofing. |
| **REL-01** | **CRITICAL** | Live LLM Loan EMI Payment Unreachable | `services/assistant_service.py:2544-2551, 5895-5916, 6527, 6735-6738`; `services/agent_tools.py:1159-1160` | When `llm_provider` is configured, `propose_pay_loan_emi` is never added to `allowed_tool_names` and tool execution fails to pass `conversation_id`/`original_turn_id`. EMI payment via chat/voice is completely broken in production LLM mode (masked because tests patch `create_llm_provider` to `None`). |
| **SEC-02** | **HIGH** | Dead Investigation Ref Guard | `services/assistant_service.py:6624, 6674-6683, 6076` | `available_investigation_refs` validation for `get_investigation` and all 5 investigation mutation tools is accidentally nested inside `elif support_tool:`, making it unreachable dead code. (DB ownership still blocks cross-customer access, but LLM can probe/hallucinate refs.) |
| **SEC-03** | **HIGH** | Unguarded Hallucination Surface | `services/assistant_service.py:2970-2987, 6400-6438, 6448` | Unrouted banking action requests (e.g., `"Hey Vaani, get me a new card"`) run with zero tools and no fabricated-action guard outside account/KYC terms. Non-English (`hi-IN`, `kn-IN`) single-tool analytics responses skip `_format_multi_read_results` override (`:6448`) and numeric verification. |
| **REL-02** | **HIGH** | Swapped `turn_id` in Frontend Chat | `frontend/components/conversation.py:261, 291, 1105-1119` | `assistant_msg["turn_id"]` stores `response["turn_id"]` (user turn) and `user_msg["turn_id"]` stores `response["assistant_turn_id"]` (assistant turn). Deleting a live message deletes the wrong turn on the backend. |
| **REL-03** | **HIGH** | Retry `409 TURN_CONFLICT` on Attachments & Redacted Turns | `services/assistant_service.py:8855-8857, 8941, 8951, 8962` | Persisted `user_text_or_transcript` embeds `[UNTRUSTED CUSTOMER ATTACHMENT ...]` or redacted strings, so retrying a failed turn with the original `request.text` fails equality check (`!=`) with HTTP 409. Also corrupts auto-generated conversation titles (`conversation_service.py:300`). |
| **SEC-04** | **HIGH** | General Attachment PDF & Raw Image Egress | `services/document_processing_service.py:111-130, 265-299` | General chat PDF upload does **not** run `kyc_document_validation._safe_pdf` checks for `/EmbeddedFiles`, `/JS`, `/OpenAction`, or `/Launch`. Image OCR sends raw unredacted image bytes (potentially containing PAN/Aadhaar/card numbers) directly to `gemini-2.5-flash`. |

### 5.2 Medium Severity

| ID | Severity | Area | Exact File & Lines | Evidence & Impact |
|---|---|---|---|---|
| **REL-04** | **MEDIUM** | Completed-Turn Replay Loses Cards & Audio | `services/assistant_service.py:8815-8842`; `frontend/pages/assistant.py:197-205, 605-624` | Replaying a completed `client_turn_id` after transient network timeout or Streamlit rerun returns `speech_output=None, pending_action=None, tool_results=[], scam_assessment=None`, silently losing TTS playback and confirmation buttons. |
| **REL-05** | **MEDIUM** | Tool Schema & Governance Drift | `services/assistant_service.py:3316-3325, 3367, 3546-3547`; `services/agent_tools.py:775, 1103, 1377-1835` | `propose_card_replacement` LLM enum includes invalid `mark_card_dispatched`/`activate_replacement_card` (missing `approve/dispatch/deliver/reject`); `investigate_payment_activity` advertises `limit` which `execute_tool` rejects; `create_card_replacement_draft` schema omits required `idempotency_key`; 9+ `_TOOL_GOVERNANCE_SPECS` entries cite stale handler names. |
| **SEC-05** | **MEDIUM** | Verbal Confirmation Contract Split & Bugs | `services/assistant_service.py:5527-5581`; `services/conversation_service.py:596-605` | Support ticket creation allows plain-text/voice confirmation (hardcoding `confirmation_method="voice"` even on typed text), silently falls through to LLM on `status == "expired"`, and leaks SQLite connections on DB error. Deleting a turn does not cancel `support_ticket_drafts`. |
| **REL-06** | **MEDIUM** | Inconsistent Confirmation Idempotency & TTLs | `services/pending_action_service.py:78-86, 504-505`; `services/account_security_service.py:31, 157-162, 429-430`; `services/investigation_service.py:588-611, 716-724` | Double-clicking confirm returns idempotent success for support/EMI, but HTTP 409 for cards, accounts, and investigations. Account security hardcodes 180s TTL (ignoring env var). `confirm_investigation_action` omits `AND deleted_at IS NULL`, and proposal creation skips transition/link-evidence validation and prior-proposal superseding. |
| **REL-07** | **MEDIUM** | Data & Disk Lifecycle Leaks | `services/account_application_service.py`, `services/document_processing_service.py`, `services/speech_storage.py:19-30`, `backend/voice_routes.py:82-111`, `services/loan_payment_service.py:779-788` | No orphan/TTL cleanup for `data/kyc_documents/` or `uploaded_attachments` SQLite rows; in-memory `_UPLOADS`/`_ARTIFACTS` break multi-worker/restarts; `.webm` passes upload (201) then fails Prisma STT; legacy `/api/voice/speak` leaks WAV files; final EMI payment leaves `loans.status='ACTIVE'` and `schedule_status='ACTIVE'`. |
| **SEC-06** | **MEDIUM** | Audit Coverage Gaps | `services/assistant_service.py:796-805`; `services/account_statement_service.py`; `backend/auth.py:468-520` | Zero persistent DB audit trail for assistant tool executions/denials, statement exports/downloads, demo session creation/logout (`DELETE /api/v1/auth/demo/session`), or declined/expired investigation/support proposals. `record_signin_audit_log` swallows DB errors. |
| **REL-08** | **MEDIUM** | Clarification Hijack & Fragile History Regex | `services/account_management_assistant.py:747-761`; `services/account_application_assistant.py:793, 824`; `backend/assistant_routes.py:45-72` | Expired `account_clarifications` hijacks the next unrelated user query; Account Opening infers pending slot from `"Please tell me your "` in `history[-1]`; `TurnConflictError` is uncaught in `assistant_routes.py` (HTTP 500); `doc_context` unused in `_llm_response` blocks scam-screenshot detection. |

### 5.3 Low-Medium Severity

| ID | Severity | Area | Exact File & Lines | Evidence & Impact |
|---|---|---|---|---|
| **UI-01** | **LOW-MED** | History Reload Drops Interactive Cards & Fields | `frontend/components/conversation.py:195-216, 244-294, 1000-1002` | Switching conversations or refreshing drops all `pending_action`, `scam_assessment`, `account_review`, `card_workflow`, `statement_download`, and `ui_navigation` cards; live chat drops `transaction_risk_assessment` and `created_at`. |
| **UI-02** | **LOW-MED** | Voice Panel Close & Auto-Retry Audio Loss | `frontend/components/voice_capture/voice.js:752, 852`; `frontend/pages/assistant.py:197-209`; `backend/assistant_routes.py:52-68` | Closing the voice panel does not abort an in-flight backend HTTP turn; automatic timeout retry does not re-upload consumed one-time audio (`AUDIO_UPLOAD_UNAVAILABLE` unmapped → 503). |
| **REL-09** | **LOW** | Hardcoded Demo Date & Unused Schema Artifacts | `services/assistant_service.py:8525-8529`; `backend/api_models.py:192`; `frontend/pages/customer_support.py:185` | `_ensure_loan_emi_in_response` hardcodes `"december 5, 2026"` strings; `TransactionInvestigationAction` is declared in `ActionProposal` union but unhandled; Support page UI hides Close button for `RESOLVED` tickets; `account_statement_service` does not verify `content_sha256` on download. |

---

## 6. Recommended Reusable Workflow Architecture

To evolve VaaniShield into a true agentic banking copilot **without rewriting working domain services**, introduce an incremental **Unified Agentic Workflow Engine (UAWE)** as a single deterministic orchestration layer inside `services/workflows/` that wraps existing domain services (`card_operations`, `card_workflows`, `account_application_service`, `loan_payment_service`, `customer_support_service`, `investigation_service`, `account_security_service`, `profile_service`, plus new services like `card_application_service`).

### 6.1 Architectural Diagram

```
                     POST /api/v1/assistant/turns (Text / Voice / Attachments)
                                              │
                                              ▼
                              AssistantOrchestrator._process_turn()
                                              │
          ┌───────────────────────────────────┼────────────────────────────────────┐
          ▼                                   ▼                                    ▼
  1. WorkflowRouter                  2. Active WorkflowSession             3. Read / Advisory /
     (Intent + Active Session)          (SQLite: workflow_sessions)           Scam / LLM Loop
          │                                   │                              (Tool Whitelist +
          └───────────────► Unified WorkflowOrchestrator ◄──────────────────  Grounding Guards)
                            ├─► Context Hydration (customers, accounts, cards, KYC reuse)
                            ├─► Slot Extractor (Deterministic parser + Schema-bound LLM fallback)
                            ├─► Slot & Policy Validator (Declarative rules + Eligibility engine)
                            ├─► Document Intake Bridge (Server-side attachment_id + KYC PDF/img checks)
                            ├─► Interruption Stack (Pause active workflow on topic switch; explicit resume)
                            ├─► Confirmation Generator (Unified PendingAction v2 + idempotency key)
                            └─► Multilingual & Voice Renderer (EN / HI / KN + Spoken TTS + UI Card)
                                              │
                                    [Explicit User Confirmation]
                                              │
                                              ▼
                             POST /api/v1/assistant/confirmations/{id}
                             ├─► Unified BEGIN IMMEDIATE Confirmation Executor
                             ├─► Domain Service Execution (idempotent + optimistic lock)
                             ├─► Post-Execution DB Verification Read-Back (authoritative state)
                             ├─► Notification + Central Audit Log (assistant_tool_audit_logs + audit_logs)
                             └─► WorkflowSession -> COMPLETED (persisted card metadata on turn)
```

### 6.2 Core Reusable Primitives (`services/workflows/`)

1. **`WorkflowDefinition` (Declarative Contract):**
   ```python
   @dataclass(frozen=True)
   class WorkflowDefinition:
       workflow_type: str                     # e.g. "new_card_application", "pay_loan_emi"
       version: str                           # schema version for safe migrations
       intent_matchers: tuple[IntentMatcher, ...]
       context_hydrator: Callable             # pulls customers, accounts, cards, prior verified KYC
       slots: tuple[SlotSpec, ...]            # name, type, required, validator, prompt_key, sensitive
       documents: tuple[DocumentSpec, ...]    # required_when, doc_type, reusable_from_kyc
       eligibility_evaluator: Callable        # deterministic rules (reuse onboarding_policy pattern)
       confirmation_policy: ConfirmationPolicy  # channel ("button_only" | "button_or_voice"), ttl_s, otp_required
       executor: Callable                     # atomic BEGIN IMMEDIATE domain service adapter
       verifier: Callable                     # post-commit authoritative read-back & receipt builder
   ```
2. **Unified Persistent State Table (`workflow_sessions`):**
   - Replaces fragmented turn-level state (`card_workflow_contexts`, `account_clarifications`, `support_ticket_drafts`, and `history[-1]` regexes) while keeping domain entity tables (`account_applications`, `card_applications`, `support_cases`, etc.) as the source of truth for committed records.
   - Columns: `workflow_session_id (PK)`, `customer_key`, `conversation_id`, `workflow_type`, `workflow_version`, `state` (`COLLECTING | AWAITING_DOCUMENT | AWAITING_ELIGIBILITY | READY_FOR_CONFIRMATION | PENDING_CONFIRMATION | PAUSED | EXECUTED | CANCELLED | EXPIRED | FAILED`), `current_slot`, `collected_slots_json` (PII-scrubbed/tokenized), `linked_attachments_json`, `eligibility_snapshot_json`, `domain_entity_ref`, `pending_confirmation_id`, `pause_stack_parent_id`, `version` (optimistic lock), `expires_at`, `created_at`, `updated_at`.
   - **Topic-Switch & Interruption Semantics:** If an active workflow is in `COLLECTING`/`AWAITING_DOCUMENT` and the user asks an unrelated banking query (e.g., *"What is my balance?"*), `WorkflowOrchestrator` sets `state = 'PAUSED'` (or passes through without losing `current_slot`), answers the read query, and appends a subtle non-intrusive resume hint. Explicit cancellation (`"cancel"`, `"stop"`, HI/KN equivalents) atomically transitions `workflow_sessions.state = 'CANCELLED'` and declines any linked `pending_actions`.
   - **Turn-Persistence Hydration:** Persist a lightweight, redacted `turn_cards_json` column on `conversation_turns` (storing non-secret display snapshots + live lookup refs for `pending_action`, `scam_assessment`, `transaction_risk_assessment`, `workflow_progress`) so reloading conversation history or replaying a completed `client_turn_id` restores interactive cards cleanly.
3. **Structured Slot Extraction (Hybrid Deterministic + Schema-Bound LLM):**
   - Step 1: Deterministic extractors (enums, dates, INR amounts, account/card refs, ordinals, EN/HI/KN keywords).
   - Step 2: When free-form multilingual phrasing doesn't match regex, invoke the LLM with a **strict closed JSON schema containing ONLY the active workflow's remaining uncollected slots** (zero banking execution tools). Every LLM-extracted slot value MUST pass the `SlotSpec` deterministic validator before mutating `workflow_sessions`.
4. **Unified Document Intake Bridge (`services/document_intake_service.py`):**
   - Fix `SEC-01` and `SEC-04` at the root: `AssistantTurnRequest.attachments` passes **only `attachment_id`** (never trusts client `extracted_text`). Server loads persisted metadata/text from `uploaded_attachments WHERE attachment_id = ? AND customer_key = ?`.
   - Apply `kyc_document_validation._safe_pdf` (embedded files / JS / OpenAction rejection) and Pillow bomb checks to **all** uploaded files, not just Account Opening KYC.
   - Allow active workflows in `AWAITING_DOCUMENT` state to seamlessly consume chat-uploaded `attachment_id`s, run document-type validation (e.g., PAN / Aadhaar / Salary Slip), and link verified copies into the domain application table.
   - Add a background TTL cleanup worker for `uploaded_attachments` and orphaned `data/kyc_documents/`.
5. **Unified `PendingAction` v2 & Post-Execution Verification:**
   - Standardize all mutating workflows onto `pending_actions` (migrating `investigation_pending_actions` and `SupportTicketCloseConfirmation` over time), with:
     - Uniform env-configured TTL (`VAANISHIELD_PENDING_ACTION_TTL_SECONDS`)
     - Mandatory `idempotency_key` + `request_fingerprint` + **idempotent replay** across ALL action types (eliminating spurious 409 double-clicks)
     - Uniform `deleted_at IS NULL` originating-turn check
     - Explicit confirmation policy per risk tier: **High-risk financial/identity mutations** (card issuance/block, account freeze/open, loan EMI/application, transfers, profile/contact changes) = **strictly `button_only`** (+ synthetic OTP where policy requires); **Low-risk non-financial actions** (support ticket creation) = explicitly configurable `button_or_voice` with proper `confirmation_method` recording and expired-proposal recovery.
   - **Post-Execution Verifier:** Every executor runs inside `BEGIN IMMEDIATE` and returns a `VerificationResult` produced by reading back the committed DB row (`entity_ref`, `persisted_status`, `effective_timestamp`, `audit_log_id`) so Vaani never claims success unless the persisted state is verified.
6. **Central Persistent Audit Table (`assistant_tool_audit_logs`):**
   - Records every assistant turn's routed workflow/tool, outcome (`succeeded | failed | blocked | needs_confirmation`), error code, latency, `customer_key`, `session_id`, `conversation_id`, `turn_id`, and `entity_ref` (strictly zero PII/raw prompts/secrets).
7. **Multilingual & Voice Continuity Layer (`services/workflows/i18n.py`):**
   - All workflow slot prompts, eligibility explanations, confirmation summaries, and post-execution confirmations live in structured EN / HI / KN message catalogs with dual templates: `display_markdown` (structured UI) and `spoken_text` (natural Timbre TTS with `_spoken_inr_amount` and zero raw IDs/Markdown).

### 6.3 End-to-End Walkthrough on UAWE: `"Hey Vaani, get me a new card."`

1. **Turn 1 (Voice/Text):** *"Hey Vaani, get me a new card."*
   - `WorkflowRouter` matches `new_card_application` (EN/HI/KN intents, clearly separated from existing-card replacement).
   - `context_hydrator` loads authenticated `customers` profile, active `accounts`, existing `cards`, and any verified KYC/address from prior `account_applications`.
   - `workflow_sessions` row created (`state='COLLECTING'`, `current_slot='card_type'`).
   - Vaani responds (EN/HI/KN + spoken TTS): *"I can help you apply for a new card. Would you like a **Debit Card** linked to your Savings account (••••4821), or a **Credit Card**?"*
2. **Turn 2:** *"Credit card, please."*
   - `SlotSpec('card_type')` validates `CREDIT`. Eligibility pre-check evaluates `customers.monthly_income`, active account standing, and credit card product tiers (`Classic`, `Platinum`, `Rewards`).
   - Checks KYC/income document requirements: sees verified PAN/Aadhaar already on file (reusable!) or prompts for missing income proof if policy requires.
   - Next missing slot: `card_variant` & `delivery_address` confirmation.
3. **Turn 3 (Interruption):** *"Wait, what's my current savings balance first?"*
   - Interruption detector identifies read-only banking query; pauses `workflow_sessions` without losing collected slots, executes `get_account_balance`, returns grounded balance + *"Whenever you're ready, we can continue your Credit Card application."*
4. **Turn 4 (Resume + Document):** User selects variant, confirms delivery address (stored redacted/tokenized), and uploads salary slip via chat attachment (validated server-side via `attachment_id` + PDF/image security checks).
5. **Turn 5 (Review & Confirmation):**
   - `eligibility_evaluator` runs deterministic rules (income threshold, card count cap, KYC status, account active).
   - Creates `card_applications` record (`status='PENDING_CONFIRMATION'`), computes `review_digest`, and issues a `PendingAction` (`action_type='submit_card_application'`, `button_only`, 300s TTL, `idempotency_key`).
   - Frontend renders structured Application Review Card + Confirm / Decline buttons (persisted via `turn_cards_json`).
6. **Confirmation Click (`POST /api/v1/assistant/confirmations/{id}`):**
   - `BEGIN IMMEDIATE` validates ownership, session, expiry, optimistic lock, and idempotency.
   - Executes `card_application_service.submit_and_provision_card()`: updates `card_applications` → `SUBMITTED`/`APPROVED`, provisions synthetic `cards` row + `card_public_refs` (`VSC-...`), writes `audit_logs` + `notifications`.
   - `verifier` reads back `card_applications` + `cards` row and returns verified application ref (`VSCA-...`), masked new card last-4, and delivery tracking status.

---

## 7. Proposed Implementation Order

Execute strictly incrementally across 6 phases—preserving every existing API contract, test suite, and database record:

| Phase | Name | Primary Scope | Exit Gate |
|---|---|---|---|
| **Phase 0** | **P0 Security & Reliability Remediation** | Fix `SEC-01` (server-side `attachment_id` lookup, drop client `extracted_text`), `REL-01` (live-LLM `propose_pay_loan_emi` routing + context passing), `SEC-02` (un-nest `available_investigation_refs` guard), `REL-02` (un-swap `turn_id`/`assistant_turn_id` in `conversation.py`), `REL-03` (fix retry `409 TURN_CONFLICT` with raw-input hash), `SEC-04` (apply `_safe_pdf` to general attachments), `REL-05` (fix schema/enum drift), `REL-08` (fix expired `account_clarifications` hijack + catch `TurnConflictError`). | All existing tests + new regression tests pass under **both** live-LLM-mocked and fallback modes. |
| **Phase 1** | **Unified Workflow Engine (UAWE) Core & Observability** | Add `workflow_sessions`, `assistant_tool_audit_logs`, and `conversation_turns.turn_cards_json` migrations; implement `services/workflows/` (`engine.py`, `models.py`, `registry.py`, `slot_extractor.py`, `document_intake.py`, `i18n.py`); fix `REL-04` (completed-turn replay returns persisted cards) & `UI-01` (history reload renders cards + `transaction_risk_assessment`); standardize `PendingAction` idempotent replay & TTL. | Engine unit/integration tests pass; zero regressions on existing workflows. |
| **Phase 2** | **Flagship Workflow: New Card Application (`"get me a new card"`)** | Add `card_applications` / `card_application_events` / `card_application_documents` tables, `services/card_application_service.py`, `backend/card_application_routes.py`, and register `new_card_application` on UAWE + add hallucination guard for unsupported banking action intents (`SEC-03`). | Full EN/HI/KN text & voice E2E tests for `"Hey Vaani, get me a new card"` including interruption, doc upload, confirmation, provisioning, and verification. |
| **Phase 3** | **Migrate & Complete Existing Fragmented Workflows** | Migrate `pay_loan_emi` (add loan/account disambiguation + close loan on final EMI), `card_replacement` (profile address fallback + chat cancellation + HI/KN prompts), `support_ticket_drafts` (fix verbal expired handling + turn-delete sync), `account_clarifications` + statements (format prompt + audit logging + SHA-256 verify), `account_application` (replace `history[-1]` regex with `workflow_sessions` + KYC disk cleanup), `investigations` (add multi-turn + proposal validation + `deleted_at IS NULL`), and `loan_{advisor,eligibility,simulation}` (add multi-turn slot collection). | All legacy fragmented state tables retired or wrapped cleanly; 100% pass across EN/HI/KN. |
| **Phase 4** | **High-Value New Banking Workflows** | Implement on UAWE in priority order: (1) Transaction Dispute / Chargeback, (2) New Loan Application & Prepayment/Foreclosure, (3) Conversational Profile & Contact Update (with OTP), (4) Fund Transfer / UPI / Bill Pay (with real-time fraud check), (5) FD/RD/SIP Opening, (6) Conversational Notifications & Custom Budgets/Alerts. | Each workflow passes full security, ownership, idempotency, and multi-turn test suites before merging. |
| **Phase 5** | **Voice, Multilingual & Production Hardening** | Persist audio upload/artifact metadata in SQLite (or configurable store) instead of process RAM; align `.webm`/`.flac`/`.m4a` audio formats; remove legacy `/api/voice/speak` leak; add abort/cancel signaling on voice panel close; add spoken TTS builders for all analytics/workflow replies; add numeric grounding guard for HI/KN LLM responses; add disk/DB TTL cleanup workers. | Full voice + multilingual + restart-resilience verification suite passes. |

---

## 8. Exact Files and Services to Reuse (Do NOT Rebuild)

| Layer | Existing Files / Symbols to Preserve & Reuse | Why Reuse |
|---|---|---|
| **Auth & Principals** | `backend/auth.py` (`get_authenticated_principal`, fail-closed revocation), `services/principal.py` (`CustomerPrincipal`, `DevicePrincipal`), `services/rate_limiter.py` | Already hardened in Phase 1; strict HttpOnly cookie, session revocation, and rate limiting. |
| **Privacy & Egress** | `services/provider_egress.py` (`ClosedObjectSpec`, `project_tool_result`, `text_projection`), `services/card_privacy.py` (`redact_card_text`), `services/llm_adapters.py` (`GroqLLMProvider`, `GeminiLLMProvider`) | Production-grade closed egress contracts and log/PII scrubbing. |
| **Account Onboarding & Policy** | `services/onboarding_policy.py` (3-layer policy model), `services/account_application_service.py` (pre-population, conflict detection, synthetic OTP, atomic `provision_account`), `services/kyc_document_validation.py` (`_safe_pdf`, Pillow guard, SHA-256 storage) | Best-in-class declarative policy engine and document security validator; generalize directly into UAWE. |
| **Cards Domain** | `services/card_operations.py`, `services/card_workflows.py`, `backend/card_workflow_routes.py` | Atomic optimistic locking (`state_version`), `BLOCKED` terminal enforcement, single-active-replacement index, `audit_logs` + notifications. |
| **Loans Domain** | `services/loan_payment_service.py`, `services/loan_schedule_service.py`, `services/loan_eligibility_service.py`, `services/loan_advisor_service.py`, `services/loan_simulation_service.py`, `services/loan_health_service.py`, `services/repayment_intelligence_service.py` | Strongest atomic financial payment/idempotency engine (`loan_payment_service.py`) and deterministic read-only calculators (`PRAGMA query_only=ON`). |
| **Accounts, Statements & Profile** | `services/banking_service.py`, `services/account_security_service.py`, `services/account_statement_service.py`, `services/profile_service.py`, `services/notification_service.py` | Authoritative balance/tx/loan reads, CSV formula-injection protection, single-use `VSDL-` tokens, profile & notification persistence. |
| **Support, Scam & Fraud** | `services/customer_support_service.py`, `services/scam_risk_engine.py`, `services/scam_assessment_service.py` (30d transcript scrubber), `services/sms_threat_service.py`, `services/transaction_risk_{service,persistence}.py`, `services/payment_fraud_engine.py`, `services/payment_investigation_service.py`, `services/investigation_service.py` | Deterministic fraud/scam engines, deduplication fingerprints, and isolated Android SMS companion boundary. |
| **Financial Intelligence** | `services/financial_intelligence.py`, `services/financial_advisor.py`, `services/transaction_intelligence_service.py`, `services/transaction_intelligence_parser.py` | Accurate deterministic spending, category, merchant, and advisory calculations. |
| **Voice & Speech** | `services/gnani_speech.py`, `services/prisma_config.py`, `services/speech_adapters.py` (`GnaniPrismaTranscriber`, `GnaniTimbreV25Synthesizer`), `frontend/components/voice_capture/voice.js` | Working Prisma v3.0 STT + Timbre v2.5 TTS + 16 kHz PCM VAD browser capture. |
| **Pending Actions & Conversations** | `services/pending_action_service.py`, `services/conversation_service.py`, `services/database_test_isolation.py` | Core `BEGIN IMMEDIATE` confirmation ledger, conversation scoping, and canonical isolated SQLite test runner. |

---

## 9. Exact Files That Would Need Changes in Future Phases

### Phase 0 (Targeted Security & Bug Fixes)
- `backend/api_models.py` — Remove/ignore client-trusted `extracted_text` on `DocumentAttachment` (require verified `attachment_id`), clean up unused `TransactionInvestigationAction`, add `turn_cards` contract.
- `services/document_processing_service.py` — Enforce strict `attachment_id` ownership lookup + server-side text loading; integrate `kyc_document_validation._safe_pdf` into PDF extractor; redact/gate raw image OCR egress.
- `services/assistant_service.py` — Wire `propose_pay_loan_emi` into `allowed_tool_names` and pass `conversation_id`/`original_turn_id`; fix dead `available_investigation_refs` block (`:6674-6683`); fix `propose_card_replacement`, `investigate_payment_activity`, and `create_card_replacement_draft` schemas; fix retry `409 TURN_CONFLICT` with attachments/redacted text; wire `doc_context` into scam detection; fix verbal-confirm expired fallthrough and connection leak; remove hardcoded `"december 5, 2026"` date; expand hallucination guard.
- `services/agent_tools.py` — Align `validate_arguments` and `_TOOL_GOVERNANCE_SPECS` with actual handlers and schemas.
- `services/account_management_assistant.py` — Stop expired `account_clarifications` from hijacking unrelated turns; fix follow-up statement format preservation.
- `services/investigation_service.py` — Add proposal-time evidence/transition validation, prior-proposal superseding, `AND deleted_at IS NULL` check, and idempotent confirmation replay.
- `backend/assistant_routes.py` — Catch `TurnConflictError` (409) and map `AUDIO_UPLOAD_UNAVAILABLE` (409/410).
- `frontend/components/conversation.py` — Fix swapped `turn_id` / `assistant_turn_id` (`:261, 291`); pass `created_at` and render `transaction_risk_assessment`.
- `frontend/pages/customer_support.py` — Allow closing `RESOLVED` tickets (`:185`) and send idempotency key on direct form submit.

### Phase 1–2 (UAWE Core + New Card Application)
- **New files:**
  - `services/workflows/__init__.py`, `models.py`, `registry.py`, `engine.py`, `slot_extractor.py`, `document_intake.py`, `i18n.py`
  - `services/card_application_service.py`, `services/workflows/new_card_workflow.py`
  - `backend/card_application_routes.py`
- **Modified files:**
  - `services/database.py` — Additive migrations for `workflow_sessions`, `assistant_tool_audit_logs`, `conversation_turns.turn_cards_json`, `card_applications`, `card_application_events`, `card_application_documents`, and `pending_actions` `action_type` CHECK expansion.
  - `backend/main.py` — Mount `card_application_routes.router` and start document/attachment TTL cleanup worker.
  - `services/pending_action_service.py` — Unified idempotent replay across all action types + `submit_card_application` executor hook + uniform TTL.
  - `services/assistant_service.py` — Plug `WorkflowOrchestrator` into `_process_turn()` as a single cohesive stage; persist `turn_cards_json` and return persisted cards on `client_turn_id` replay; write `assistant_tool_audit_logs`.
  - `services/provider_egress.py` — Register closed egress contracts for new workflow/card-application tools.
  - `frontend/components/conversation.py` & `frontend/pages/assistant.py` — Hydrate persisted `turn_cards_json` on history reload; render generic workflow progress & application review cards.

### Phase 3–5 (Migrations, New Workflows & Hardening)
- `services/loan_payment_service.py` — Close loan/schedule on final EMI; add prepayment/foreclosure methods.
- `services/account_statement_service.py` — Add `audit_logs` writes and `content_sha256` verification on token consumption.
- `services/account_security_service.py` — Honor `VAANISHIELD_PENDING_ACTION_TTL_SECONDS`, set `consumed_at` on expiry, idempotent replay.
- `services/account_application_assistant.py`, `services/card_workflow_assistant.py`, `services/support_draft_service.py`, `services/loan_{advisor,eligibility,simulation}_assistant.py` — Migrate slot state to `workflow_sessions`.
- `services/conversation_service.py` — Cancel active `workflow_sessions` / `support_ticket_drafts` on turn soft-delete.
- `backend/auth.py` — Audit `POST`/`DELETE /api/v1/auth/demo/session`.
- `services/speech_storage.py`, `services/speech_adapters.py`, `backend/voice_routes.py` — SQLite-backed audio metadata, aligned audio formats, remove WAV leak.
- **New workflow services/routes (Phase 4):** `services/dispute_service.py`, `services/loan_application_service.py`, `services/transfer_service.py`, `services/deposit_service.py`, `services/budget_service.py`, plus corresponding UAWE workflow definitions and FastAPI routers.

---

## 10. Tests Needed for Every Major Workflow

All tests MUST use `services/database_test_isolation.py` (disposable SQLite copies, zero writes to `data/vaanishield.db`) and **mocked LLM/STT/TTS providers** (zero live Groq, Gemini, Prisma, or Timbre calls). **Crucially**, every workflow test suite must run under **both** mocked-LLM mode (`llm_provider = FakeLLMProvider`) and fallback mode (`llm_provider = None`) to prevent bugs like `REL-01` from slipping through again.

### Mandatory Cross-Cutting Test Matrix (Apply to Every Workflow)

| Test Category | Required Assertions |
|---|---|
| **1. Happy-Path Multi-Turn (Text + Voice)** | Intent detected → profile/context hydrated → missing slots requested one by one → documents validated → eligibility checked → confirmation card returned → explicit confirmation executes atomically → post-exec DB verification matches response → audit log + notification persisted. |
| **2. Live-LLM Routing & Tool Grounding** | Mocked `GroqLLMProvider` / `GeminiLLMProvider` verifies `allowed_tool_names`, strict argument schema validation, zero ungrounded entity refs (`VSA-`/`VSC-`/`VSL-`/`INV-`/`TR-`), and zero hallucinated execution claims when a workflow is declined or unavailable. |
| **3. Slot Correction, Interruption & Resume** | Mid-workflow slot edit invalidates prior confirmation/review digest; unrelated read query (e.g., balance check) pauses workflow without data loss; resume restores exact slot; explicit cancel declines `PendingAction` and cleans session. |
| **4. Security, Ownership & IDOR** | Cross-customer `conversation_id`, `confirmation_id`, `attachment_id`, `card_ref`, `loan_ref`, `account_ref`, `application_ref`, or `download_token` returns 403/404; revoked session fails closed (401/503); client-forged `extracted_text` rejected; PII/card numbers/PINs/OTPs scrubbed from DB and provider egress. |
| **5. Concurrency, Idempotency & TTL** | Concurrent double-click on confirm executes mutation **exactly once** and returns idempotent replay; mismatched payload with reused `idempotency_key` returns 409; expired `PendingAction` returns `expired` and scrubs `action_json`; optimistic-lock drift (`state_version` / balance / `updated_at`) aborts and rolls back atomically with failure audit. |
| **6. Document & Attachment Hardening** | Malicious PDF (`/JS`, `/EmbeddedFiles`, `/OpenAction`), oversized file (>10 MB), spoofed magic bytes, and decompression-bomb image are rejected; valid upload binds to `attachment_id` owned by customer; failed turn retry with attachment succeeds without `409 TURN_CONFLICT`. |
| **7. Multilingual & Voice Continuity** | EN, HI, KN, Hinglish, and Kanglish turns preserve `response_language` across short slot replies; spoken TTS text omits raw Markdown/IDs and formats INR naturally; completed-turn replay preserves `pending_action` and cards; history reload restores interactive cards; live message deletion deletes the exact `turn_id`. |

### Workflow-Specific Required Test Suites
- **New Card Application (`test_new_card_workflow.py`):** `"Hey Vaani, get me a new card"` (EN/HI/KN) → debit vs credit selection → eligibility checks (income/card cap/active account) → KYC reuse vs missing doc upload → address confirmation → button-only confirm → atomic `cards` + `card_public_refs` creation → post-exec status check → reject duplicate active application.
- **Loan EMI Payment (`test_loan_emi_live_llm.py`):** Live-LLM mode reachability, multi-loan & multi-account disambiguation, exact EMI enforcement, double-click idempotency, balance drift rollback, final EMI closes loan & schedule.
- **Account Opening (`test_account_opening_uawe.py`):** Extended slot collection via `workflow_sessions` (no `history[-1]` regex), KYC file cleanup on cancel/expiry, conflict resolution, OTP lockout, atomic provisioning.
- **Card Security & Replacement (`test_card_workflows_e2e.py`):** Profile address fallback, conversational cancel, EN/HI/KN prompts, idempotent confirmation replay, `BLOCKED` terminal enforcement.
- **Customer Support (`test_support_workflows_e2e.py`):** Expired verbal confirmation recovery (no silent LLM fallthrough), typed vs voice `confirmation_method` accuracy, turn-delete cancels draft, `RESOLVED` ticket closure in UI & API.
- **Scam, Risk & Investigations (`test_security_workflows_e2e.py`):** Uploaded scam screenshot runs deterministic `assess_current_scam_message`; `available_investigation_refs` blocks hallucinated refs; multi-turn investigation creation/link/note/status/close in EN/HI/KN; proposal-time transition validation; `deleted_at IS NULL` check.
- **Account Statements & Security (`test_account_mgmt_e2e.py`):** Expired `account_clarifications` does not hijack next turn; follow-up preserves PDF/CSV format; `content_sha256` verified on download; statement export writes `audit_logs`.
- **Future Phase 4 Workflows:** Dedicated isolated suites for Transaction Disputes, New Loan Applications & Prepayments, Conversational Profile Updates (with OTP), Fund Transfers (with fraud check), FD/RD/SIP, and Notifications/Budgets.

---

## 11. Risks and Dependencies

| Category | Risk | Impact | Mitigation |
|---|---|---|---|
| **Architecture** | `services/assistant_service.py` (9,540 lines) is a single high-coupling bottleneck; ad-hoc edits risk cascading routing regressions across 12 stages. | High | Do **not** add new workflows directly into `assistant_service.py`. Extract UAWE into `services/workflows/` and integrate via a single clean orchestration hook; migrate legacy handlers one domain at a time behind feature flags. |
| **Testing Blind Spot** | Existing tests frequently patch `create_llm_provider` to `None`, masking live-LLM routing bugs (as proven by `REL-01`). | High | Mandate dual-mode fixtures (`FakeLLMProvider` + `None`) in CI for every workflow and tool. |
| **SQLite Concurrency & Durability** | SQLite single-writer lock + in-memory `_UPLOADS`/`_ARTIFACTS` in `speech_storage.py` limit multi-worker concurrency and lose in-flight audio on restart. | Medium-High | Keep `BEGIN IMMEDIATE` transactions short (never hold SQLite transactions across external Groq/Gemini/Prisma/Timbre HTTP calls); move audio metadata to SQLite and plan PostgreSQL compatibility if scaling beyond single-node demo. |
| **Security & Privacy** | Raw images sent to external Gemini OCR (`document_processing_service.py:265-299`) and persistent uncleaned KYC files (`data/kyc_documents/`) expose sensitive PII. | High | Require local/on-device OCR or explicit redaction/consent gate before external vision calls; enforce strict TTL/orphan cleanup workers and server-side `attachment_id` binding. |
| **Confirmation UX vs. Voice Safety** | Users expect hands-free voice completion, but banking regulations and anti-spoofing require explicit non-repudiable authorization for financial/identity mutations. | Medium-High | Enforce tiered confirmation policy: high-risk mutations remain strictly `button_only` (with spoken summary guiding the tap + optional OTP); only low-risk actions allow voice confirmation with explicit verbal read-back. |
| **Multilingual & Provider Dependency** | Groq/Gemini structured JSON output quality varies on code-mixed Hinglish/Kanglish; Prisma STT `.webm` mismatch and hardcoded `en-IN` wake listener (`voice.js:187`) degrade non-English voice UX. | Medium | Keep deterministic validators authoritative over LLM slot extraction; align `speech_storage.py` and `GnaniPrismaTranscriber` supported formats; centralize EN/HI/KN prompt catalogs instead of English-only strings. |
| **Database Schema Compatibility** | Adding new tables and expanding `pending_actions.action_type` CHECK constraints on existing `data/vaanishield.db` requires careful SQLite table-rebuild migrations. | Medium | Follow the existing additive migration pattern in `services/database.py` (e.g., `pending_actions_card_upgrade` pattern), test migrations on disposable copies of production `vaanishield.db`, and preserve all existing synthetic banking records intact. |

---

## Verification Summary (Read-Only Audit Compliance)
- **Application source files modified:** `0`
- **Database schema/records modified:** `0`
- **External provider API calls executed:** `0`
- **Git write operations executed:** `0`
- **Deliverable created:** `reports/VAANISHIELD_AGENTIC_CAPABILITY_AUDIT.md`
