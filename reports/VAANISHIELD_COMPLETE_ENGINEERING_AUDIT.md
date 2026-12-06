# VaaniShield — Complete Project Engineering Audit

**Audit Date:** November 26, 2026  
**Scope:** Complete Read-Only Engineering Audit of `vaanishield` (Backend, Services, SQLite Database, Security/Auth, AI/LLM Orchestration, Voice & Multilingual Pipeline, Banking Features, Streamlit Frontend, Android Companion, Testing, Dependencies, Deployment & Documentation)  
**Audit Rules Observed:** Read-only inspection; no source, configuration, database, or Git modifications; no live calls to Groq, Gemini, or Gnani APIs; no secrets or customer PII exposed.

---

## 1. Executive Summary

**VaaniShield** is an ambitious, domain-rich **Multilingual Voice-First Banking and Financial Security Copilot** built on **FastAPI** (`backend/`), a **Python service layer** (`services/`), **SQLite** (`data/vaanishield.db`), a **Streamlit** web application (`frontend/`), and a **Kotlin Android companion** (`android-companion/`).

### Overall Engineering Condition
The repository demonstrates **strong security-engineering intent in its core v1 foundations** (HMAC-signed HttpOnly/SameSite=Strict session cookies, server-side `CustomerPrincipal` / `DevicePrincipal` separation, `BEGIN IMMEDIATE` SQLite transactions, one-time `PendingAction` confirmation flows, and a closed-contract `provider_egress.py` privacy projection layer). However, rapid feature accretion across multiple sprints has introduced **severe structural complexity, test regressions, frontend-backend boundary violations, and several high-priority correctness and security defects**.

### Most Important Findings
1. **32 Failing/Erroring Automated Tests (Unreported in Existing Docs):** Running the isolated test suites during this audit revealed **16 failures and 2 errors in `backend/`** (out of 927 tests) and **14 errors in `frontend/`** (out of 270 tests), contradicting prior sprint reports that claimed 100% pass rates. All 14 frontend `AppTest` errors are `StopIteration` caused by changing the login button label in `frontend/app.py:276` without updating UI tests; backend failures include multilingual routing regressions, a **Devanagari word (`खर्च`) leaking into a Kannada response**, and broken `account_opening` / `card_details` / `loan` routing.
2. **Confirmation Bypass on Support Ticket Closure (`P0` Security/Correctness):** `PATCH /api/v1/me/support/tickets/{ticket_ref}` in `backend/customer_support_routes.py:108-124` ignores `payload.confirmed`, `payload.confirmation_method`, and `payload.status`, unconditionally closing the ticket even when `confirmed=False`.
3. **HTML Injection / XSS Risks in Streamlit Frontend (`P1` Security):** Multiple `st.markdown(..., unsafe_allow_html=True)` calls interpolate user-controlled or backend-sourced strings without `html.escape()`, notably uploaded attachment `file_name` (`frontend/pages/assistant.py:828-836`, `frontend/components/conversation.py:876-885`), header `profile_name` (`frontend/app.py:348-354`), and notification titles/messages (`frontend/app.py:400-425`).
4. **Hardcoded / Fabricated Financial Data & Pre-Auth Demo Injection (`P1` Correctness/Trust):** `frontend/app.py:1721-1732` displays hardcoded figures (`₹15,500`, `₹75,000`, `₹59,450/month`) in *Tailored Savings Plan*; `frontend/app.py:1767` substitutes `278354.0` when card `account_balance` is `0` or `None`; and `?demo_messages=long` (`frontend/app.py:109-149`) injects fake assistant messages (claiming Gnani Prisma voice biometrics are active) before authentication.
5. **Monolithic Orchestrator & Frontend (`P2` Maintainability):** `services/assistant_service.py` has grown to **9,444 lines** (chaining 8 deterministic regex sub-assistants before the LLM), `frontend/app.py` is **2,474 lines**, and `frontend/assets/styles.css` is **5,304 lines** with **1,529 `!important` rules**, 5 `:root` blocks, and a CSS cascade bug that shrinks the main nav container even when the Copilot dock is closed.
6. **Missing Dependencies in `requirements.txt` (`P1` Deployment/Packaging):** `services/document_processing_service.py:23-26` imports `PIL` (`pillow`), `docx` (`python-docx`), `openpyxl`, and `pypdf` at module top level, none of which are declared in `requirements.txt`.
7. **Not Production-Ready for Real Banking:** Authentication is strictly locked to 3 synthetic demo customers (`DEMO_CUSTOMER_KEY_ALLOWLIST`), SQLite lacks WAL mode and uses process-local in-memory state for rate limiting and audio upload tracking, and there is no external secret manager, distributed session store, or observability stack.

---

## 2. Project Architecture

### Actual Implemented Architecture
- **Frontend (`frontend/app.py`):** Streamlit multi-module dashboard + docked floating AI copilot (`Vaani AI`) + panel-independent browser voice controller (`voice.js` via custom component). Communicates with FastAPI via `frontend/api_client.py` (`requests.Session` carrying the `vaanishield_demo_session` cookie), though 5 frontend files also directly import `services.*` modules.
- **Backend (`backend/main.py`):** Single FastAPI application mounting **20 `APIRouter` modules** plus **19 legacy `/api/customers/*` routes** (`190` total route decorators across `backend/`). A separate FastAPI entrypoint `backend/gateway.py` mounts only `backend/agent_routes.py` for Gnani Agent Builder actions.
- **AI Orchestration (`services/assistant_service.py`):** `AssistantOrchestrator._process_turn` first runs **8 deterministic keyword/regex sub-assistants** sequentially (`account_security_control_turn`, `payment_fraud_turn`, `transaction_turn`, `advisor_turn`, `eligibility_turn`, `simulation_turn`, `run_card_turn`, `account_management_turn`). Only if all 8 return `None` does it invoke `_llm_response`, which routes through `llm_registry.py` → `GroqLLMProvider` (primary, `openai/gpt-oss-20b`) or `GeminiLLMProvider` (dormant, `gemini-2.5-flash`), using `provider_egress.py` (for Groq) and `agent_tools.py` (62 LLM-callable tools out of 64 registered).
- **Voice Pipeline (`services/speech_adapters.py`, `services/gnani_speech.py`):** Browser `voice.js` captures 16 kHz mono WAV and sends base64 to Streamlit → `POST /api/v1/voice/uploads` → `POST /api/v1/assistant/turns` → `GnaniPrismaTranscriber` (`https://api.vachana.ai/stt/v3`, default) or `GroqWhisperTranscriber` (`whisper-large-v3`) → orchestrator → `GnaniTimbreV25Synthesizer` (`https://api.vachana.ai/api/v1/tts/inference`, default) → `GET /api/v1/voice/responses/{audio_id}` (auto-deleted after stream). **Gnani Evon is not present in runtime code.**
- **Persistence (`services/database.py`):** Single SQLite file (`data/vaanishield.db`) with **49 tables** and **57 explicit indexes**.

```mermaid
flowchart TB
    subgraph Client["Client Layer"]
        ST["Streamlit Frontend<br/>frontend/app.py + pages/ + components/"]
        VJS["Browser Voice Controller<br/>voice_capture/voice.js (WebAudio + SpeechRecognition)"]
        AND["Android Companion (Kotlin)<br/>NotificationListener + Room + WorkManager"]
    end

    subgraph API["FastAPI Backend (backend/main.py)"]
        AUTH["Auth & Audit<br/>auth.py (HMAC Cookie + PBKDF2)"]
        V1ME["Self-Service & Domain Routers<br/>customer_routes.py, scam_routes.py, loan_*_routes.py,<br/>card_workflow_routes.py, account_application_routes.py, etc."]
        ASST_API["Assistant & Voice Routers<br/>assistant_routes.py, assistant_voice_routes.py,<br/>conversation_routes.py"]
        SMS_API["Device & SMS Router<br/>sms_threat_routes.py (DevicePrincipal Bearer)"]
        LEG["Legacy & Gateway Routes<br/>main.py (/api/customers/*), agent_routes.py, voice_routes.py"]
    end

    subgraph Orch["AI & Service Layer (services/)"]
        ORCH["AssistantOrchestrator<br/>assistant_service.py (9,444 lines)"]
        SUB["8 Deterministic Sub-Assistants<br/>account_mgmt, payment, tx_intel, loan_*, card"]
        TOOLS["Tool Router (agent_tools.py)<br/>64 tools (62 LLM-visible)"]
        EGRESS["Egress Privacy (provider_egress.py)<br/>ClosedObjectSpec + PII/Secret Scrubbing"]
        PA["PendingAction & Confirmations<br/>pending_action_service.py, investigation_service.py"]
        DOM["Domain Services<br/>banking, financial_*, scam_*, loan_*, card_*, support_*"]
    end

    subgraph Ext["External Providers & Storage"]
        GROQ["Groq API (openai/gpt-oss-20b / Whisper)"]
        GEM["Gemini API (2.5 Flash - Dormant / Image OCR)"]
        GNANI["Gnani API (Prisma v3 STT / Timbre v2.5 TTS)"]
        DB[("SQLite: data/vaanishield.db<br/>49 tables, 57 indexes")]
        FS["Local Disk<br/>data/audio/, tempdir uploads, KYC docs"]
    end

    ST -->|"HTTP + Cookie"| AUTH & V1ME & ASST_API & LEG
    ST -.->|"Direct Python Imports (Coupling)"| DOM
    VJS <-->|"Component Events / Base64 WAV"| ST
    AND -->|"Bearer Token (vsd_...)"| SMS_API

    ASST_API --> ORCH
    ORCH --> SUB
    ORCH -->|"Fallback if sub-assistants return None"| EGRESS --> GROQ & GEM
    ORCH --> TOOLS --> DOM & PA
    ASST_API --> GNANI
    V1ME & SMS_API & PA & DOM --> DB
    ASST_API --> FS
```

### Architectural Weaknesses Identified
- **Monolithic Files:** `services/assistant_service.py` (9,444 lines), `frontend/app.py` (2,474 lines), `frontend/assets/styles.css` (5,304 lines), `services/account_application_service.py` (~2,400+ lines), `services/provider_egress.py` (2,430 lines), `services/agent_tools.py` (1,857 lines), `services/database.py` (1,698 lines).
- **Frontend-Backend Layer Violation:** 5 frontend modules (`conversation.py`, `assistant.py`, `loan_simulator.py`, `account_application_chat.py`, `account_opening.py`) directly import from `services.*`, bypassing the REST API boundary.
- **Dead / Unmounted / Unused Code:**
  - `backend/gateway.py` is a standalone FastAPI app not mounted by `main.py`.
  - `reminders` table (`services/database.py:344`) has 0 rows and is never queried or written (replaced by `notifications`).
  - `frontend/app.py:2364-2464` (`elif page == "Security Centre":`) is unreachable because `"Security Centre"` is absent from `FEATURE_SUBFEATURES` (`frontend/navigation.py:3-22`).
  - `render_empty_state_html` and `render_page_header_html` (`frontend/components/fintech_ui.py:391-416`) are unused.
  - `queueWakeAudio()` in `frontend/components/voice_capture/voice.js:271` is defined and `wakeChunks` is buffered, but `queueWakeAudio()` is never called.
  - `frontend/pages/banking.py` (15 lines) and `frontend/pages/financial_intelligence.py` (8 lines) are thin stubs while their UIs remain inline in `frontend/app.py`.

---

## 3. Repository Structure

| Path | Role | Key Entry Points / Files |
|---|---|---|
| `backend/` | FastAPI HTTP API & test suite | `main.py` (primary API), `gateway.py` (Gnani actions app), `auth.py`, `api_models.py`, 20 domain `*_routes.py`, 78 unit test modules + 2 live-API scripts (`test_prisma.py`, `test_timbre.py`) |
| `services/` | Business logic, DB, AI, voice | `database.py`, `seed_data.py`, `assistant_service.py`, `agent_tools.py`, `llm_registry.py`, `llm_adapters.py`, `provider_egress.py`, `speech_adapters.py`, `gnani_speech.py`, `pending_action_service.py`, `banking_service.py`, 8 test modules |
| `frontend/` | Streamlit web UI & JS voice | `app.py` (main UI), `api_client.py`, `session_state.py`, `navigation.py`, `assets/styles.css`, `pages/`, `components/`, 46 Python test modules + `test_voice_lifecycle.js` |
| `android-companion/` | Kotlin Android SMS forwarder | `MainActivity.kt`, `MessagesNotificationListener.kt`, `UploadWorker.kt`, `TokenVault.kt`, `EventDatabase.kt`, `Api.kt` |
| `data/` | SQLite DB & audio/doc storage | `vaanishield.db` (49 tables), `audio/` (TTS WAVs) |
| `scripts/` | Test & demo utilities | `run_isolated_tests.py`, `install_test_safeguard.py`, `run_synthetic_payment_demo.py` |
| `docs/` | Contracts & UI references | `API_CONTRACT_V1.md`, `PRISMA_CONFIGURATION.md`, `ui-reference/` |
| `reports/` | Historical audit & test logs | `VAANISHIELD_COMPLETE_ENGINEERING_AUDIT.md` (this report), plus ~120 historical sprint reports/logs |
| `scratch/` | Baseline snapshots | `phase2b1_baseline/`, `phase2b1_enhancement_baseline/`, `transaction1_baseline/`, `test_loan_prompts.py` |
| Root | Config & test bootstrap | `.env`, `.env.example`, `.gitignore`, `requirements.txt`, `conftest.py`, `sitecustomize.py` |

---

## 4. Backend Audit

### API Design & Consistency
- **Scale:** 190 route decorators across 21 router files (`backend/customer_routes.py` alone has 43 routes; `account_application_routes.py` has 24; `main.py` has 19 legacy routes).
- **Inconsistent Error Schemas:** `docs/API_CONTRACT_V1.md:42` specifies `ErrorResponse: { "error": { "code", "message", "request_id", "retryable", "field_errors" } }`, but most routes raise standard FastAPI `HTTPException(status_code=..., detail=...)`, while `assistant_routes.py:69-72` adds an `X-Vaani-Error-Code` header.
- **Legacy Route Leaks & Validation Gaps:**
  - `backend/main.py:378`: `GET /api/customers/{customer_ref}/financial/advisory` returns `generate_financial_advisory_report(...)` directly **without stripping internal `customer_id`**, unlike `customer_routes.py:802`.
  - `backend/agent_routes.py:44-54`: `POST /api/agent/account-balance` returns raw `accounts` from `get_account_balance()` **without masking `account_number`** and exposes `customer_key`.
  - `backend/main.py:238-269`: Legacy `/api/customers/{customer_ref}/transactions/search` does not validate `start_date`/`end_date` ISO format or `transaction_type` enum.
- **Unbounded Memory Read & Missing Rate Limit on Attachment Upload:** `backend/assistant_routes.py:75-91` (`post_assistant_attachment`) reads the entire `UploadFile` into memory (`file.file.read()`) before `document_processing_service.py:64` checks the 10 MB limit, and lacks `enforce_rate_limit(...)`.
- **Write-on-Read Endpoints:** `GET /api/v1/me/notifications` (`services/notification_service.py:28-190`) and `GET /api/v1/me/scam/reports` (`backend/scam_report_routes.py:30,44`) execute `BEGIN IMMEDIATE` / `INSERT` / `commit()` write transactions during `GET` requests.

### Service-Layer Architecture & Concurrency
- **Synchronous Blocking in FastAPI:** All FastAPI routes are synchronous `def` handlers (running in AnyIO's default 40-thread pool), which prevents blocking the asyncio event loop directly, but heavy synchronous LLM calls (up to 25s), Gnani HTTP calls (up to 60s), and SQLite `BEGIN IMMEDIATE` locks can exhaust the thread pool under load.
- **In-Memory Shared Mutable State:**
  - `services/rate_limiter.py:51`: `_BUCKETS` is an in-process dict (not shared across workers; resets on restart).
  - `services/sms_threat_service.py:60-61`: Separate in-process `_rate_limit_buckets` dict duplicating rate-limiting logic.
  - `services/speech_storage.py:19-20`: `_UPLOADS` and `_ARTIFACTS` dicts are process-local; `start_cleanup_worker()` wipes `UPLOAD_DIR` and `assistant_*.wav` on startup (`line 206`).
  - `services/llm_adapters.py:35-37`: `_GROQ_CALL_SLOTS = threading.BoundedSemaphore(4)` caps concurrent Groq calls at 4 per process with a 5s wait timeout.

---

## 5. Database Audit

### Schema & Integrity (`services/database.py` & `data/vaanishield.db`)
- **Scale:** 49 tables, 57 explicit indexes. `PRAGMA foreign_keys = ON` is enabled in `get_connection()` (`services/database.py:150`).
- **Missing Foreign Keys on Customer-Scoped Tables:** 11 tables (`account_applications`, `conversations`, `investigations`, `notifications`, `scam_assessments`, `support_ticket_drafts`, `uploaded_attachments`, `auth_sessions`, `revoked_sessions`, `statement_download_tokens`, `account_clarifications`) have `fks=0`, relying on application-level `customer_key` text filtering rather than DB-enforced foreign keys.
- **Connection Bypass:** `services/sms_threat_service.py:121` calls `sqlite3.connect(database.DB_PATH, timeout=10.0)` directly, bypassing `database.get_connection()` (missing `_TimedConnection` diagnostics and `PRAGMA foreign_keys = ON`).
- **No WAL Mode / Short Lock Timeout:** `database.get_connection()` (`services/database.py:146-151`) does not set `PRAGMA journal_mode = WAL` or `PRAGMA busy_timeout`, using SQLite's default rollback journal and 5s timeout. Concurrent writes across FastAPI threads risk `sqlite3.OperationalError: database is locked`.
- **Unused Schema:** `reminders` table (`services/database.py:344`) has 0 rows and is never read or written by any service.

### Ownership, Transactions & Consistency
- **Customer Isolation:** Verified across v1 services (`banking_service.py`, `customer_routes.py`, `conversation_service.py`, `pending_action_service.py`, `loan_*`, `card_*`, `account_*`, `investigation_service.py`)—queries filter by `customer_key` or `customer_id` derived from `CustomerPrincipal`.
- **Transaction Boundaries:** Mutations generally use `BEGIN IMMEDIATE` (`_transaction()`), with one notable exception: `profile_service.py:38-40,163-251` (`update_authenticated_profile`) uses a default deferred transaction for its email-uniqueness check + update, and `account_application_service.py:2239` calls `conn.commit()` inside `_transaction()` before raising `ApplicationValidationError`.
- **Data Consistency Bugs:**
  - `services/loan_payment_service.py:769-788`: Paying the final EMI sets `outstanding_amount = 0` and `remaining_tenure_months = 0` while leaving `loans.status = 'ACTIVE'`, causing `loan_eligibility_service.py:110` to flag the paid-off loan as `INSUFFICIENT_DATA`.
  - `services/investigation_service.py:638,648,656,673`: Compares `timespec="microseconds"` DB strings against `datetime.isoformat()` (which omits `.000000` on whole seconds), causing false `InvestigationConfirmationConflict` errors; also omits `closed_at` when `ChangeInvestigationStatusAction` transitions to `CLOSED`.
  - `services/scam_assessment_service.py:177,195`: Hardcodes `source_type = "typed_message"` on `INSERT` even for voice scam assessments.

---

## 6. Authentication and Security Audit

### Confirmed Controls
- **Demo Session Auth (`backend/auth.py`):** HS256 HMAC-SHA256 signed tokens (`VAANISHIELD_DEMO_SESSION_SECRET` >= 32 bytes) using `hmac.compare_digest` (`line 116`), `HttpOnly`, `SameSite=Strict`, `path=/api`, `Cache-Control: no-store`, 1-hour TTL, and server-side revocation (`revoked_sessions` + `auth_sessions`). Passwordless `/api/v1/auth/demo/session` is gated behind `VAANISHIELD_ENABLE_DEMO_SESSION=true` and blocked in `production`/`prod` (`lines 177-181`).
- **Password Hashing (`services/database.py:55-93`):** PBKDF2-SHA256 with 100,000 iterations and 16-byte random salt (`os.urandom(16)`).
- **Principal Separation (`services/principal.py`):** `CustomerPrincipal` (`demo_cookie`) is strictly separated from `DevicePrincipal` (`device_bearer`, `vsd_...` SHA-256 hashed tokens) used by Android companion endpoints.
- **PendingAction Workflow (`services/pending_action_service.py`):** Binds proposals to `customer_key`, `session_id`, `conversation_id`, `original_turn_id`, `action_type`, `action_context`, and `state_version` (cards) / `expected_updated_at` (investigations). Uses `BEGIN IMMEDIATE` and `WHERE confirmation_id = ? AND status = 'pending'` for atomic one-time consumption and replay prevention.

### Confirmed Security Risks & Gaps
1. **Confirmation Bypass on Support Ticket Closure (`P0`, `backend/customer_support_routes.py:108-124`):** `patch_support_ticket_status` ignores `payload.confirmed`, `payload.confirmation_method`, and `payload.status`, unconditionally closing the ticket even if `confirmed=False`.
2. **Fail-Open Session Revocation Check (`P1`, `backend/auth.py:261-278`):** `_is_session_revoked()` catches `sqlite3.OperationalError` and returns `False`, allowing revoked tokens to authenticate if the DB is locked or the table is unavailable.
3. **HTML Injection / XSS in Frontend (`P1`):** Unescaped `file_name` (`frontend/pages/assistant.py:828-836`, `frontend/components/conversation.py:876-885`), `profile_name` (`frontend/app.py:348-354`), and notification fields (`frontend/app.py:400-425`) rendered via `unsafe_allow_html=True`.
4. **Deleted-Turn Check Omitted on Support Confirmation (`P2`, `services/pending_action_service.py:301-307`):** `confirm_pending_action` for `create_support_ticket` checks `conversation_turns` without `AND deleted_at IS NULL` (unlike `create_pending_action` at `line 157` and `confirm_card_pending_action` at `line 517`).
5. **Service-Layer Revocation & Error-Type Gaps (`P2`):** `scam_assessment_service.py:47-55`, `sms_threat_service.py:127-135`, `profile_service.py`, `loan_simulation_service.py`, and `conversation_service.py:46-49` do not check `revoked_sessions` directly (relying on route dependencies), and `scam_assessment_service` / `sms_threat_service` raise `TypeError` instead of `PermissionError`.
6. **Synthetic Allowlist Constraint (`Info`/Design):** Only 3 hardcoded `DEMO_CUSTOMER_KEYS` (`demo-arjun`, `demo-priya`, `demo-rahul`) can authenticate (`backend/auth.py:46,543`). Provisioned accounts belong to those same 3 demo customers.
7. **Silent Audit Log Failures (`P2`, `backend/auth.py:227,476`):** `_record_issued_session` and `record_signin_audit_log` silently swallow database exceptions (`pass`).

---

## 7. AI and Agent Orchestration Audit

### LLM Architecture (`services/llm_interfaces.py`, `services/llm_registry.py`, `services/llm_adapters.py`)
- **Providers:** `GroqLLMProvider` (`openai/gpt-oss-20b`, active default) and `GeminiLLMProvider` (`gemini-2.5-flash`, dormant), plus `legacy_keyword_router` (`None`).
- **Timeouts & Concurrency:** Both providers enforce a 25s timeout (`http_options=types.HttpOptions(timeout=25000)` in Gemini; `deadline = time.monotonic() + 25.0` in Groq) and process-global rate-limit cooldowns. Groq limits concurrency via `_GROQ_CALL_SLOTS = BoundedSemaphore(4)`.
- **Asymmetric Egress Protection (`P1`):** `GroqLLMProvider.generate()` (`services/llm_adapters.py:1161,1173`) calls `provider_egress.project_request_messages()` before every API call, whereas `GeminiLLMProvider.generate()` (`lines 607-647`) does **not** call `project_request_messages()` inside `generate()`. Additionally, `document_processing_service.py:268-287` calls `genai.Client` directly for image OCR, bypassing `llm_registry.py` and `provider_egress.py`.

### Agent Orchestration & Tool Router (`services/assistant_service.py`, `services/agent_tools.py`)
- **Hybrid 8-Stage Deterministic + LLM Pipeline:** `AssistantOrchestrator._process_turn` (`services/assistant_service.py:8938-9005`) executes 8 sequential deterministic regex/keyword sub-assistants before falling back to `_llm_response`. As evidenced by the 16 backend test failures, this tight coupling of 8 regex routers + `_required_tools_for_question` + `_multi_read_plan` causes brittle routing collisions (e.g., category/spending queries misrouted to `get_monthly_transaction_summary`, card/loan queries falling through to generic fallback).
- **Tool Registry:** `agent_tools.get_available_tools()` defines **64 tools**; `LLM_TOOL_NAMES` (`assistant_service.py:3229-3252`) exposes **62 tools** to the LLM (`get_customer_context` and `get_customer_profile` are intentionally blocked from LLM access).
- **Confirmation Gating:** State-changing tools (`propose_support_ticket`, `propose_card_operation`, `propose_card_incident`, `propose_card_replacement`, `propose_pay_loan_emi`, `propose_*_investigation`) only create `PendingAction` records; execution requires an explicit authenticated REST confirmation call.

### Hallucination, Grounding & Context Management
- **Egress Privacy (`services/provider_egress.py`):** 2,430-line closed-contract projection layer (`ClosedObjectSpec`, `HARD_EXCLUDED_KEYS`, regex PII/secret scrubbing, prompt-injection filtering) prevents internal IDs, secrets, and raw account/card numbers from reaching Groq.
- **Grounding Guards (`services/assistant_service.py`):** Includes `_guard_balance_response` (`line 8699`) and `_ensure_loan_emi_in_response` (`line 8462`), plus KYC submission hallucination regex checks (`lines 6400-6410`). However, `_ensure_loan_emi_in_response` (`lines 8488-8492`) contains hardcoded seed dates (`"december 5, 2026"`).
- **Context Window Management:** `_history_turn_limit()` defaults to 12 turns; `_context_budget_tokens()` defaults to 10,000 tokens (char/4 estimate). `_compact_llm_messages()` (`line 155`) condenses older turns and truncates tool outputs to 8 rows / 2,800 chars with explicit `partial_result: True` markers.

---

## 8. Voice and Multilingual Audit

### STT (`services/speech_adapters.py`, `services/gnani_speech.py`, `services/prisma_config.py`)
- **Gnani Prisma v3 (Default):** Posts multipart audio to `https://api.vachana.ai/stt/v3` (`timeout=60`, no retries) with banking `keyterms` (44 defaults, max 200), `topic`, `speaker_names`, and `language_code` (`en-IN,kn-IN,hi-IN` or `indic-auto`).
- **Groq Whisper (Optional):** `GroqWhisperTranscriber` (`services/speech_adapters.py:31-99`) hardcodes `language="en"` (`line 76`) and returns `("en-IN",)`, breaking Kannada, Hindi, and code-mixed STT when `VAANISHIELD_STT_PROVIDER=groq`.
- **Format Mismatch (`P1`):** `speech_storage.py:25-30` accepts `.wav, .mp3, .ogg, .webm`, but `GnaniPrismaTranscriber.SUPPORTED_SUFFIXES` (`speech_adapters.py:115`) accepts `.wav, .mp3, .ogg, .flac, .aac, .m4a`—so `.webm` uploads succeed at `/api/v1/voice/uploads` and fail in Prisma STT, while `.flac/.aac/.m4a` fail at upload with 415.

### TTS (`services/speech_adapters.py`, `services/speech_storage.py`, `backend/voice_routes.py`)
- **Gnani Timbre v2.5 (Default):** Synthesizes 48 kHz mono WAV via `https://api.vachana.ai/api/v1/tts/inference` (`Kaveri` en-IN, `Nalini` hi-IN, `Kavin` kn-IN; `timeout=60`, no retries). Validates `RIFF...WAVE` header and auto-deletes `assistant_*.wav` after streaming via `BackgroundTask`.
- **Missing Text Sanitization & Chunking:** `gnani_speech.py` performs only empty-string checks; markdown formatting, URLs, and emojis are sent raw to TTS, with no length chunking.
- **WAV File Leak on Legacy Route (`P2`, `backend/voice_routes.py:91-105`):** `POST /api/voice/speak` writes `response_<uuid>.wav` to `data/audio` without a `BackgroundTask` deletion, and `_cleanup_orphaned_files()` (`speech_storage.py:244`) only cleans `assistant_*.wav`.

### Frontend Voice Lifecycle (`frontend/components/voice_capture/voice.js`)
- **Verified via Node.js (`48/48` tests passed):** Handles mic permissions (`navigator.permissions.query`), 16 kHz mono WAV encoding, 30s max / 1,100ms silence auto-submit, `generation`-based cancellation, deduplication, tab-visibility pause/resume, and TTS/mic mutual exclusion.
- **Confirmed Issues:**
  - Uses deprecated `ScriptProcessorNode` (`voice.js:170,317`) on the main thread instead of `AudioWorklet`.
  - Autoplay-blocked wake greeting race (`voice.js:401-405,682-695`): clicking `Play audio` interrupts the active command recording.
  - **Multilingual Bug Confirmed by Tests:** `backend.test_task2_multilingual_intelligence` revealed a Devanagari word (`खर्च`) leaking into a Kannada response (`'3 खर्चದ ವರ್ಗಗಳ ಮಾಹಿತಿ ಕಂಡುಬಂದಿದೆ.'`).
- **Requires Live Device/API Testing:** Live Gnani Prisma v3 accuracy on Kannada/Hindi/code-mixed speech, Timbre v2.5 prosody/latency, and real browser `SpeechRecognition` / `processLocally` across Chrome/Edge/Safari/mobile could not be verified (no live API calls permitted).

---

## 9. Banking Feature Audit

1. **Banking Information Assistant:** **Implemented** (`banking_service.py`, `customer_routes.py`). Balances, accounts, recent transactions, search, cards, loans, EMI calculator. *Issues:* Legacy `/api/customers/{ref}/financial/advisory` leaks `customer_id`; `/api/v1/me/context` omits `transaction_ref`; `search_transactions` uses UTC `DATE()` instead of IST.
2. **Scam Detection, SMS Threats & Scam Reports:** **Implemented** (`scam_risk_engine.py`, `scam_assessment_service.py`, `sms_threat_service.py`, `scam_report_service.py`, `android-companion/`). *Issues:* `source_type` hardcoded to `"typed_message"` on voice scam insert; Kannada text in Hindi regex (`scam_risk_engine.py:130`) and space typo in `_is_negated` (`line 164`); in-memory pagination in `scam_report_service.py`; write-on-read in `scam_report_routes.py`.
3. **Transaction Fraud / Risk Intelligence & Investigations:** **Implemented** (`transaction_risk_*`, `transaction_intelligence_*`, `payment_*`, `investigation_service.py`). *Issues:* O(N²) + double DB load in `payment_investigation_service.py:206-285`; timestamp microsecond mismatch + missing `closed_at` in `investigation_service.py:638-673`.
4. **Financial Intelligence & AI Financial Advisor:** **Implemented** (`financial_intelligence.py`, `financial_advisor.py`). *Issues:* SQLite `strftime` UTC vs `fromisoformat` offset inconsistency across endpoints; frontend `Tailored Savings Plan` (`app.py:1721-1732`) displays **hardcoded fabricated numbers** instead of service data.
5. **Loan Management (Schedule, Payment, Health, Advisor, Eligibility, Simulator):** **Implemented** (`loan_*_service.py`). *Issues:* Final EMI payment leaves `loans.status = 'ACTIVE'` with `0` balance (`loan_payment_service.py:769-788`), breaking `loan_eligibility_service.py:110`; assistant routing regressions in `test_loan_phase2a` and `test_loan_phase2b`.
6. **Card & Account Security + Account Opening:** **Implemented** (`card_operations.py`, `card_workflows.py`, `account_security_service.py`, `account_statement_service.py`, `account_application_service.py`). *Issues:* `account_application_service.py:2239` commits inside `_transaction()` before raising; `account_statement_service.py:512` lacks naive-timestamp guard; `test_account_opening` (`test_17`) and `test_account_provisioning` currently fail.
7. **Customer Support, Notifications & Profile:** **Implemented** (`customer_support_service.py`, `support_draft_service.py`, `notification_service.py`, `profile_service.py`). *Issues:* **P0 confirmation bypass** in `customer_support_routes.py:108-124`; internal `loan_id` exposed in notifications (`notification_service.py:49-53,73`); write-on-read in `GET /notifications`; no `BEGIN IMMEDIATE` in `profile_service.py`.
8. **Reminders & Audit Logs:** **Reminders table is Dead/Unused** (`reminders` table has 0 rows; EMI reminders are generated dynamically into `notifications`). **Audit Logs** (`audit_logs`, `account_security_audit_logs`, `signin_audit_logs`, `profile_change_audit_logs`) are **Implemented**, though `signin_audit_logs` silently swallows insert failures.

---

## 10. Frontend Audit

- **Architecture & Coupling:** `frontend/app.py` (2,474 lines) mixes API calls, financial math (FD/SIP), hardcoded recommendations, and raw HTML. Five frontend files import `services.*` directly.
- **Session State & Reruns:** `session_state.py` manages ~75 default keys plus dynamic per-entity keys. Every rerun fetches `api.get_notifications()`; opening the assistant dock fetches `api.list_conversations(limit=25)` on every rerun; `Accounts` eagerly downloads **both CSV and PDF** statements on every rerun (`app.py:1067-1094`) even if unclicked; collapsed `st.expander` blocks still execute API calls on every rerun.
- **CSS Maintainability (`frontend/assets/styles.css`):** 5,304 lines, **1,529 `!important` rules**, 5 `:root` blocks with conflicting width variables, 4 `.st-key-floating-assistant-dock` blocks, 35 `.st-key-*` and 46 `[data-testid="..."]` fragile selectors, 3 orphaned `.st-key-*` rules, and a cascade bug (`styles.css:1128-1133`) that shrinks `.st-key-main-nav-container` even when the Copilot dock is closed.
- **HTML Injection & Broken DOM:** Unescaped `unsafe_allow_html=True` in `assistant.py:828-836`, `conversation.py:876-885`, and `app.py:348-354,400-425`; split `<div>`/`</div>` around `st.columns` in `assistant.py:822-842`; non-disconnecting `MutationObserver` on `parentDoc.body` (`assistant.py:978`).
- **Accessibility & Contrast:** `--text-muted: #8A8498` on `#FFFFFF` (~3.55:1) and `#8D91A9` (~3.15:1) fail WCAG AA 4.5:1; login verification pills (`Hey Vaani`, `Passkey` at `app.py:263-267`) are non-interactive `<span>` elements.

---

## 11. Testing Audit

All Python tests were executed against disposable copies of `data/vaanishield.db` using `services.database_test_isolation`. Live-API scripts (`backend/test_prisma.py`, `backend/test_timbre.py`), `scratch/test_loan_prompts.py`, and `android-companion/` Kotlin tests (no Java/Gradle/Android SDK installed) were not executed.

| Suite | Modules | Executed | Passed | Failed | Errors | Skipped | Notes |
|---|---|---|---|---|---|---|---|
| `services/test_*.py` | 8 | 71 | 71 | 0 | 0 | 0 | All passed |
| `backend/test_*.py` (excl. `test_prisma.py`, `test_timbre.py`) | 78 | 927 | 909 | 16 | 2 | 0 | Executed in 3 isolated slices |
| `frontend/**/test_*.py` | 46 | 270 | 255 | 0 | 14 | 1 | All 14 errors are `StopIteration` on login button label |
| `frontend/test_voice_lifecycle.js` (Node.js) | 1 | 48 | 48 | 0 | 0 | 0 | Mocked browser APIs |
| **Total** | **133** | **1,316** | **1,283** | **16** | **16** | **1** | **32 total failures/errors** |

### Observed Failures & Errors
- **Frontend (`14` errors):** `test_loan_phase1_ui` (3), `test_loan_phase2a_ui` (3), `test_loan_phase2b_ui` (2), `test_loan_phase3a_ui` (1), `test_loan_phase3b_ui` (1), `test_sign_out` (4) — all fail with `StopIteration` looking for `"Sign In Securely"` after `frontend/app.py:276` changed the button label.
- **Backend (`16` failures, `2` errors):**
  - `test_account_opening` / `test_account_correction` / `test_phase3_unified_agent` (3 failures): `test_17_voice_and_text_continuity_across_account_opening_workflow`.
  - `test_account_provisioning` (1 failure): `test_full_password_authenticated_api_workflow_and_account_listing`.
  - `test_llm_integration` (2 failures, 1 error): `get_card_details` not called (`0` times), `Successful credits: ₹2,000.00` missing in multi-read overview, `IndexError` on `'Is my debit card active or blocked?'`.
  - `test_loan_phase2a` (1 failure) & `test_loan_phase2b` (1 failure): both returned generic fallback instead of loan schedule / EMI payment.
  - `test_phase3_refinements` (1 failure) & `test_task2_multilingual_intelligence` (5 failures): Kannada/code-mixed spending queries routed to `get_monthly_transaction_summary` instead of `get_spending_summary`/`get_category_breakdown`; Hindi word `खर्च` leaked into Kannada string.
  - `test_task2b_natural_voice_and_reports` (2 failures): `BigBasket` missing in recent txns; `monthly EMI ₹18,598.00` missing in loan reply.
  - `test_task1_support_workflow` (1 error): `_DummyStreamlit.container() got an unexpected keyword argument 'key'`.

### Missing Test Coverage
- Cross-customer IDOR tests on newly added `profile_service` / `customer_support_routes` edge cases (such as `confirmed=False` on `PATCH /support/tickets/{ref}`).
- Multi-worker / concurrent SQLite write contention tests.
- Live Gnani Prisma v3 / Timbre v2.5 / Groq / Gemini contract tests in CI (currently unrunnable without live keys).
- `android-companion` tests require Android/Gradle toolchain not present in this environment.

---

## 12. Performance and Scalability

*(Engineering estimates based on architecture; no load benchmarks were executed.)*

- **Primary Bottlenecks:**
  1. **Groq Semaphore (`BoundedSemaphore(4)`):** Caps concurrent LLM calls at 4 per FastAPI worker; 5th+ concurrent request waits max 5s then fails with `429`.
  2. **SQLite Without WAL:** Default rollback journal serializes readers and writers; concurrent writes across threads risk `database is locked` after 5s.
  3. **In-Memory Single-Process Stores:** `rate_limiter._BUCKETS`, `sms_threat_service._rate_limit_buckets`, `speech_storage._UPLOADS/_ARTIFACTS` break under multi-worker (`uvicorn --workers > 1`) or multi-instance deployments.
  4. **Streamlit Eager Reruns:** Uncached `get_notifications()`, `list_conversations()`, collapsed expanders, and eager CSV+PDF statement generation multiply backend load per user click.
  5. **O(N²) Payment Analysis:** `payment_investigation_service.list_payment_transactions` runs `analyze_payment_fraud` against all customer snapshots for every row before slicing.

| Concurrency | Expected Behaviour (Engineering Estimate) |
|---|---|
| **1 user** | Smooth for single turns; noticeable Streamlit rerun latency on `Accounts` (eager CSV+PDF) and `Loans` (multiple uncached calls). |
| **10 concurrent users** | Groq `BoundedSemaphore(4)` begins queueing/rejecting (`429`) during simultaneous AI turns; SQLite write contention (`BEGIN IMMEDIATE`) may trigger occasional `database is locked` without WAL. |
| **50 concurrent users** | Severe LLM queueing/503s, SQLite write lock timeouts, AnyIO 40-thread pool saturation from 25s–60s blocking HTTP calls, and Streamlit server memory pressure. |
| **100 concurrent users** | Unviable on current single-process SQLite + synchronous FastAPI + Streamlit architecture; requires horizontal workers, Redis/PostgreSQL, and async I/O. |

---

## 13. Dependencies and Configuration

- **Missing `requirements.txt` Entries (`P1`):** `services/document_processing_service.py:23-26` imports `PIL` (`pillow`), `docx` (`python-docx`), `openpyxl`, and `pypdf` at module top level. They are installed in `.venv` but **omitted from `requirements.txt`**, causing `ModuleNotFoundError` in clean environments.
- **Unpinned Versions:** `requirements.txt` pins only `google-genai<3`; all other 12 packages (`fastapi`, `uvicorn`, `streamlit`, `requests`, `groq`, etc.) are unpinned, risking breaking upgrades (e.g., Streamlit `st.container(key=...)` / `use_container_width` deprecations).
- **Environment & Secret Management:** `.env.example` documents `GNANI_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `VAANISHIELD_DEMO_SESSION_SECRET`, `VAANISHIELD_ACTION_TOKEN`, and voice/model settings. `.env` is untracked in `.gitignore`, but `VAANISHIELD_DEMO_COOKIE_SECURE` defaults to `false` and there is no vault/secret-manager integration.

---

## 14. Deployment and Production Readiness

| Target Stage | Readiness | Blocking Gaps |
|---|---|---|
| **1. Local Development** | **Ready** | Missing packages in `requirements.txt`; 32 failing/erroring tests need triage. |
| **2. Internal Demonstration** | **Conditionally Ready** | Fix `customer_support_routes.py` confirmation bypass, `app.py` hardcoded savings/balance fallbacks, and `?demo_messages=long`. |
| **3. Controlled Pilot** | **Not Ready** | Needs SQLite WAL or PostgreSQL, Redis-backed rate limits/sessions/uploads, pinned deps, structured logging/metrics, and passing test suite. |
| **4. Public Beta** | **Not Ready** | Hardcoded 3-customer allowlist, no real IDP/MFA, single-process bottlenecks, XSS risks in Streamlit, no WAF/CDN/HTTPS enforcement. |
| **5. Production Banking** | **Not Ready** | Synthetic demo data only; no core-banking integration, no PCI-DSS/RBI compliance controls, no KMS/HSM, no disaster recovery or HA database. |

---

## 15. Documentation Audit

- **Missing Root `README.md`:** There is no `README.md` at the repository root describing setup, architecture, or how to run the backend/frontend/tests.
- **Outdated Audit & Sprint Reports:** `reports/VAANISHIELD_COMPREHENSIVE_TECHNICAL_AUDIT.md` cites 28 tables (actually 49), 39 tools (actually 64/62), and 5,327 lines in `assistant_service.py` (actually 9,444). `reports/AUTONOMOUS_ENGINEERING_SPRINT_REPORT.md` claims 471/471 backend and 186/187 frontend tests passing, whereas current runs show 18 backend and 14 frontend failures/errors.
- **Accurate Docs:** `docs/PRISMA_CONFIGURATION.md` and `android-companion/README.md` accurately reflect their respective implementations; `docs/API_CONTRACT_V1.md` is largely accurate on auth/conversations/transaction-risk, though `ErrorResponse` format (`line 42`) is not uniformly implemented by FastAPI `HTTPException` handlers.

---

## 16. Findings Register

| ID | Severity | Area | Finding | Evidence | Impact | Recommended Action |
|---|---|---|---|---|---|---|
| F-01 | **P0** | Security / Auth | Support ticket closure route ignores `confirmed`, `confirmation_method`, and `status` | `backend/customer_support_routes.py:108-124` (`patch_support_ticket_status`) | Any `PATCH` closes the ticket even with `confirmed=False`, bypassing explicit confirmation | Validate `payload.confirmed is True`, `payload.status == "CLOSED"`, and `confirmation_method` before calling `close_support_case` |
| F-02 | **P1** | Frontend / Security | Unescaped `unsafe_allow_html=True` on attachment `file_name`, `profile_name`, and notifications | `frontend/pages/assistant.py:828-836`, `conversation.py:876-885`, `app.py:348-354,400-425` | Stored/reflected HTML injection (XSS) in Streamlit DOM | Wrap all interpolated strings in `html.escape()` or use native `st.markdown` text / widgets |
| F-03 | **P1** | Testing / CI | 32 failing/erroring tests across `backend/` (16F, 2E) and `frontend/` (14E) | Isolated test runs (`task-141`, `task-241`, `task-242`, `task-243`) | Broken routing, Kannada/Hindi script leak (`खर्च` in Kannada), broken UI `AppTest` suite | Fix `app.py:276` test selectors, `assistant_service.py` routing regressions, and Kannada template |
| F-04 | **P1** | Frontend / Correctness | Hardcoded fabricated financial numbers & pre-auth demo message injection | `frontend/app.py:1721-1732`, `1767` (`278354.0`), `109-149` (`?demo_messages=long`) | Misleads users with fake balances/savings; `?demo_messages=long` injects fake biometric claims pre-auth | Remove hardcoded figures and pre-auth query-param injection; show empty/unavailable state when 0/None |
| F-05 | **P1** | Dependencies | `pillow`, `python-docx`, `openpyxl`, `pypdf` missing from `requirements.txt` | `services/document_processing_service.py:23-26` vs `requirements.txt` | Fresh installs crash on import when attachments are used | Add all 4 packages and pin dependency versions in `requirements.txt` |
| F-06 | **P1** | Security / Auth | `_is_session_revoked` fails open on `sqlite3.OperationalError` | `backend/auth.py:261-278` | Revoked session cookies remain accepted during DB lock/error | Fail closed (raise 503) on `OperationalError` in `_is_session_revoked` |
| F-07 | **P1** | AI / Privacy | `GeminiLLMProvider` & image OCR bypass `provider_egress.project_request_messages` | `services/llm_adapters.py:607-647`, `document_processing_service.py:268-287` | Enabling Gemini or image OCR sends unscrubbed payloads/images | Route Gemini messages through `project_request_messages` and centralize OCR in `llm_registry` |
| F-08 | **P1** | Database / Correctness | Final EMI payment leaves `loans.status = 'ACTIVE'` with `0` balance | `services/loan_payment_service.py:769-788`, `loan_eligibility_service.py:110` | Paid-off loans break eligibility checks (`INSUFFICIENT_DATA`) | Set `status = 'CLOSED'` when `remaining_tenure_months == 0` and `outstanding_amount == 0` |
| F-09 | **P1** | Database / Correctness | Timestamp microsecond mismatch & missing `closed_at` in investigation confirmation | `services/investigation_service.py:638,648,656,673` | False `InvestigationConfirmationConflict` on whole-second timestamps; missing `closed_at` | Normalize both sides with `_ts()` and set `closed_at` on `CLOSED` |
| F-10 | **P1** | Backend / Security | Legacy routes leak `customer_id` and unmasked `account_number` | `backend/main.py:378`, `backend/agent_routes.py:44-54` | Exposes internal DB IDs and unmasked synthetic account numbers | Apply `_safe_advisory()` and `_safe_accounts()` or retire legacy routes |
| F-11 | **P1** | Voice / Compatibility | `.webm` accepted by upload endpoint but rejected by Prisma STT | `services/speech_storage.py:25-30` vs `speech_adapters.py:115` | Browser `.webm` uploads fail with `UNSUPPORTED_AUDIO_FORMAT` | Align upload allowlist with active STT provider or transcode |
| F-12 | **P2** | Architecture | Monolithic `assistant_service.py` (9,444 lines) & `app.py` (2,474 lines) | `services/assistant_service.py`, `frontend/app.py` | High regression rate (routing collisions), hard to review/maintain | Split `assistant_service.py` into focused modules; move inline `app.py` pages to `frontend/pages/` |
| F-13 | **P2** | Database / Concurrency | SQLite lacks `WAL` mode and `sms_threat_service.py` bypasses `get_connection()` | `services/database.py:146-151`, `services/sms_threat_service.py:121` | `database is locked` under concurrent writes; missing FK enforcement | Enable `PRAGMA journal_mode=WAL` + `busy_timeout`; use `database.get_connection()` |
| F-14 | **P2** | Voice / Multilingual | Groq Whisper hardcoded to `language="en"`; no TTS markdown/URL stripping | `services/speech_adapters.py:76`, `services/gnani_speech.py:136-187` | Kannada/Hindi STT broken on Groq; TTS reads raw markdown/URLs | Pass language hint/auto-detect to Whisper; strip markdown/URLs before TTS |
| F-15 | **P2** | Backend / Reliability | Unbounded `file.file.read()` & no rate limit on `/api/v1/assistant/attachments` | `backend/assistant_routes.py:75-91` | Memory exhaustion risk from large uploads | Enforce streaming size cap and `enforce_rate_limit` |
| F-16 | **P2** | Frontend / CSS | 5,304-line `styles.css` with 1,529 `!important` rules & closed-nav width bug | `frontend/assets/styles.css:1128-1133`, 5 `:root` blocks | Main nav stays shrunk when Copilot is closed; fragile upgrades | Consolidate `styles.css`, remove duplicate `:root`/dock rules, fix closed-nav selector |
| F-17 | **P2** | Frontend / Perf | Eager CSV+PDF statement generation & uncached API calls on every rerun | `frontend/app.py:357,1067-1094`, `floating_assistant.py:122` | Redundant backend/DB load on every Streamlit widget interaction | Lazy-generate statements on click; cache read-only calls with TTL |
| F-18 | **P2** | Security / Privacy | Internal `loan_id` exposed in notifications; write-on-read `GET` endpoints | `services/notification_service.py:49-53,73`, `scam_report_routes.py:30` | Leaks internal DB PK; `GET` requests mutate DB | Use `loan_ref` in notifications; move sync/cleanup out of `GET` handlers |
| F-19 | **P3** | Dead Code / Schema | Unused `reminders` table, unreachable `Security Centre` page, legacy WAV leak | `database.py:344`, `app.py:2364-2464`, `voice_routes.py:91-105` | Confusing schema/codebase; disk leak on `/api/voice/speak` | Remove dead code/table or implement; add `BackgroundTask` cleanup to `voice_routes.py` |
| F-20 | **P3** | Documentation | Missing root `README.md` & outdated audit/sprint reports | Repo root, `reports/VAANISHIELD_COMPREHENSIVE_TECHNICAL_AUDIT.md` | Onboarding friction and misleading status claims | Add root `README.md`; archive or update stale reports |

---

## 17. Feature Completion Matrix

| Feature | Classification | Notes |
|---|---|---|
| Demo Authentication & Session Revocation | **Complete** (Demo-only) | PBKDF2 + HMAC cookie + revocation; locked to 3 demo users |
| Banking Information Assistant | **Partially complete** | Core works; legacy route leaks `customer_id`; `context` omits `transaction_ref` |
| Scam Detection (Text & Voice) | **Partially complete** | Deterministic engine + persistence work; `source_type` bug on voice insert; regex typos |
| Android SMS Threat Companion | **Partially complete** | Backend + Kotlin code implemented; Android tests/APK build not verified (no SDK) |
| Transaction Risk & Payment Intelligence | **Complete** (perf debt) | Works with `TR-` refs & fingerprinting; O(N²) query in `list_payment_transactions` |
| Fraud Investigations | **Partially complete** | State machine & pending actions implemented; timestamp microsecond bug & missing `closed_at` |
| Financial Intelligence & Advisor | **Partially complete** | Backend math works; frontend `Tailored Savings Plan` uses hardcoded fake numbers |
| Loan Management (Schedule, EMI, Health, Sim) | **Partially complete** | Core works; final EMI doesn't close loan; assistant routing tests failing |
| Card Operations & Replacements | **Partially complete** | Pending-action workflow works; `test_llm_integration` card routing failing |
| Account Security (Freeze/Unfreeze) & Statements | **Complete** | Challenge/confirm + single-use CSV/PDF tokens working |
| Account Opening & KYC | **Partially complete** | Workflow implemented; `test_account_opening` `test_17` & `test_account_provisioning` failing |
| Customer Support Tickets & Drafts | **Partially complete** | Drafts & pending actions work; `PATCH` closure route bypasses confirmation |
| Notifications & Profile Management | **Partially complete** | Implemented; notifications leak `loan_id`; `profile_service` lacks `BEGIN IMMEDIATE` |
| Reminders (`reminders` table) | **Planned** (Dead table) | Table exists with 0 rows; replaced dynamically by `notifications` |
| Voice STT/TTS (Prisma v3 & Timbre v2.5) | **Not verified** (Live) | Code & mocked tests exist; live Gnani API & `.webm` mismatch unverified |
| Multilingual (EN / HI / KN / Code-Mixed) | **Broken** (Regressions) | 5 routing failures in `test_task2_multilingual_intelligence` + Hindi `खर्च` leak in Kannada |
| External Bank Linking (NBFC-AA) & Card Limits | **Planned** | Static UI placeholders in `frontend/app.py:1114-1119,1840-1845` |

---

## 18. Recommended Remediation Roadmap

### Phase A: Critical Security and Correctness
- **Scope:** Fix `F-01` (`patch_support_ticket_status` confirmation bypass), `F-02` (escape all `unsafe_allow_html=True` interpolations), `F-04` (remove hardcoded savings/balance fallbacks and `?demo_messages=long`), `F-06` (fail-closed `_is_session_revoked`), `F-07` (`project_request_messages` in Gemini), `F-10` (mask/strip legacy routes).
- **Why it matters:** Eliminates confirmed authorization bypass, XSS vectors, PII egress gaps, and fabricated financial displays.
- **Dependencies:** None. **Risk:** Low (localized edits). **Expected outcome:** Zero known P0/P1 security or data-fabrication defects.
- **Suggested order:** `F-01` → `F-06` → `F-02` → `F-04` → `F-07` → `F-10`.

### Phase B: Reliability and Stability
- **Scope:** Fix `F-03` (resolve all 32 failing/erroring backend & frontend tests), `F-05` (update & pin `requirements.txt`), `F-08` (close loan on final EMI), `F-09` (investigation timestamp & `closed_at`), `F-13` (SQLite WAL + `get_connection()`).
- **Why it matters:** Restores a green CI baseline and prevents silent DB corruption or lock failures.
- **Dependencies:** Phase A. **Risk:** Medium (test triage in `assistant_service.py` routing). **Expected outcome:** 100% passing isolated test suite.
- **Suggested order:** `F-05` → `F-08` → `F-09` → `F-13` → `F-03`.

### Phase C: AI and Voice Improvements
- **Scope:** Fix `F-12` (decompose `assistant_service.py` 9,444-line monolith and unify deterministic vs LLM routing), `F-11` (align `.webm` / audio formats), `F-14` (Groq Whisper language handling + TTS markdown/URL stripping), `F-19` (`voice_routes.py` WAV cleanup).
- **Why it matters:** Stops recurring multilingual routing regressions and improves voice UX.
- **Dependencies:** Phase B green test suite. **Risk:** High (core orchestrator refactor). **Expected outcome:** Clean, testable agent pipeline and reliable voice I/O.

### Phase D: Feature Completeness
- **Scope:** Fix `F-18` (replace `loan_id` with `loan_ref` in notifications; remove write-on-read `GET`s), `F-19` (remove dead `reminders` table & `Security Centre` page), replace static `Tailored Savings Plan` with real `financial_advisor` output.
- **Why it matters:** Aligns UI claims with actual backend capabilities.
- **Dependencies:** Phase B. **Risk:** Low.

### Phase E: Performance and Scalability
- **Scope:** Fix `F-17` (lazy statement downloads, TTL caching in Streamlit), `F-15` (streaming upload size guard + rate limit), optimize `payment_investigation_service` O(N²) loop, consolidate `styles.css` (`F-16`).
- **Why it matters:** Eliminates UI sluggishness and reduces per-user DB/CPU overhead.
- **Dependencies:** Phase C/D. **Risk:** Medium (CSS consolidation requires visual regression checks).

### Phase F: Deployment Readiness
- **Scope:** Add root `README.md` (`F-20`), migrate SQLite to PostgreSQL + Redis (for sessions, rate limits, audio metadata) if multi-worker scaling is required, enforce HTTPS (`VAANISHIELD_DEMO_COOKIE_SECURE=true`), add structured observability/alerting, and replace demo auth with real IDP/MFA before any non-demo pilot.
- **Why it matters:** Required to move beyond single-host local demonstration.
- **Dependencies:** Phases A–E. **Risk:** High (infrastructure migration).

---

## 19. Final Engineering Verdict

| Dimension | Assessment | Basis |
|---|---|---|
| **Code Quality** | **Fair / Uneven** | Strong defensive patterns in `provider_egress.py` and `pending_action_service.py`, offset by 9.4k-line `assistant_service.py`, 2.4k-line `app.py`, and 5.3k-line `styles.css`. |
| **Architecture** | **Needs Refactoring** | Good service/route separation in v1 modules, but undermined by 8 chained regex routers before the LLM and direct `services.*` imports from Streamlit. |
| **Backend Reliability** | **Moderate** | Good `BEGIN IMMEDIATE` usage and error mapping, but lacks WAL mode, uses in-memory state for rate limits/uploads, and has 18 failing/erroring backend tests. |
| **Database Integrity** | **Good (with gaps)** | 49 tables with `foreign_keys=ON` and atomic mutations, but 11 tables lack FK constraints, final EMI leaves loans `ACTIVE`, and `investigation_service` has a timestamp bug. |
| **Security** | **Moderate (P0/P1 gaps)** | Strong HMAC/PBKDF2/PendingAction/egress foundations, but compromised by `F-01` (support closure confirmation bypass), `F-02` (XSS), `F-06` (fail-open revocation), and `F-10` (legacy leaks). |
| **AI Orchestration** | **Moderate / Brittle** | Excellent `provider_egress.py` privacy layer, but 8 pre-LLM deterministic routers cause brittle routing collisions and multilingual regressions. |
| **Voice Integration** | **Good (Unverified Live)** | Thorough JS lifecycle (`48/48` tests passed) and clean Prisma/Timbre adapters, but `.webm` format mismatch, Groq `en` hardcoding, and live API behaviour remain unverified. |
| **Feature Completeness** | **Broadly Implemented, Rough Edges** | Almost all banking/fraud/loan/card/KYC domains are implemented end-to-end, though `reminders` is dead and several UI sections contain hardcoded placeholders. |
| **Frontend Quality** | **Below Standard** | Rich functionality, but severe CSS duplication (1,529 `!important`), broken closed-nav cascade, unescaped HTML, eager downloads, and 14 broken `AppTest` UI tests. |
| **Testing Maturity** | **High Volume, Stale Baseline** | 1,316 automated tests exist with strong DB isolation, but 32 tests are currently failing/erroring and were not caught or reported. |
| **Production Readiness** | **Not Ready (Demo-Only)** | Suitable for local development and controlled internal demos (after Phase A fixes); not ready for public beta or production banking. |

---

## 11. Testing Audit

All Python tests were executed against an isolated disposable copy of `data/vaanishield.db` using `services.database_test_isolation` (preventing any writes to the workspace database). Live-API scripts `backend/test_prisma.py` and `backend/test_timbre.py` were excluded to avoid external API calls and credit consumption.

### Executed Test Results

| Suite | Modules | Tests Run | Passed | Failed | Errors | Skipped | Notes |
|---|---|---|---|---|---|---|---|
| **Backend (`backend/test_*.py`)** | 78 | 927 | 908 | 17 | 2 | 0 | `test_prisma.py`, `test_timbre.py` excluded (live API scripts) |
| **Services (`services/test_*.py`)** | 8 | 71 | 71 | 0 | 0 | 0 | All passed |
| **Frontend Python (`frontend/**/test_*.py`)** | 46 | 270 | 255 | 0 | 14 | 1 | All 14 errors are `StopIteration` on changed login button label |
| **Frontend JS (`frontend/test_voice_lifecycle.js`)** | 1 | 48 | 48 | 0 | 0 | 0 | Mocked Web Audio / `SpeechRecognition` |
| **Total Executed** | **133** | **1,316** | **1,282** | **17** | **16** | **1** | **33 non-passing tests (2.5%)** |

- **Not Executed / Not Verified:** `android-companion` Kotlin unit/instrumented tests (`ApiContractTest.kt`, `NotificationDedupTest.kt`, `TokenVaultTest.kt` — Android SDK/Gradle not invoked), live Gnani Prisma V3 / Timbre V2.5 integration, live Groq / Gemini LLM calls, and real-browser end-to-end Playwright/Selenium tests.

### Observed Failures & Errors Breakdown

1. **Account Opening & Provisioning (4 failures across 4 modules):**
   - `test_account_opening`, `test_account_correction`, `test_phase3_unified_agent`: `test_17_voice_and_text_continuity_across_account_opening_workflow` failed.
   - `test_account_provisioning`: `test_full_password_authenticated_api_workflow_and_account_listing` failed (`'status': 'ACTIVE'`).
2. **LLM Orchestration & Sub-Assistant Routing (8 failures, 1 error):**
   - `test_llm_integration` (2 failures, 1 error): `get_card_details` called 0 times; `Successful credits: ₹2,000.00` missing in complex overview; `IndexError: list index out of range` on `'Is my debit card active or blocked?'`.
   - `test_loan_phase2a` & `test_loan_phase2b` (2 failures): Multilingual schedule and EMI payment queries fell back to generic `'I can help with account balances, transactions, and spending questions using the available demo data.'`.
   - `test_phase3_refinements` (1 failure): Kannada/English category query routed to `get_monthly_transaction_summary` instead of `get_category_breakdown`.
   - `test_task2_multilingual_intelligence` (5 failures): Kannada spending queries routed to `get_monthly_transaction_summary` instead of `get_spending_summary`; Hindi word `खर्च` leaked into Kannada response (`'3 खर्चದ ವರ್ಗಗಳ ಮಾಹಿತಿ ಕಂಡುಬಂದಿದೆ.'`).
   - `test_task2b_natural_voice_and_reports` (2 failures): `BigBasket` missing from recent transaction summary; `monthly EMI ₹18,598.00` missing from loan details reply.
3. **Financial Data & Support UI Mock (1 failure, 1 error):**
   - `test_post_demo_refinements`: `test_financial_intelligence_and_multi_month_data` (`20500.0 != 24538.0`).
   - `test_task1_support_workflow`: `test_12_frontend_conversation_syncs_voice_or_text_confirmation_outcome` (`TypeError: _DummyStreamlit.container() got an unexpected keyword argument 'key'`).
4. **Frontend `AppTest` UI Regressions (14 errors):**
   - `test_loan_phase1_ui` (3), `test_loan_phase2a_ui` (3), `test_loan_phase2b_ui` (2), `test_loan_phase3a_ui` (1), `test_loan_phase3b_ui` (1), `test_sign_out` (4): all raised `StopIteration` because `frontend/app.py:276` changed the login submit button label from `"Sign In Securely"` to `f"🔒  Sign In as {active_persona['first']}  →"`.

### Key Test Coverage Gaps
- **Real Concurrency & SQLite Locking:** No multi-threaded/multi-process stress tests against SQLite lock contention (`database is locked`).
- **Support Ticket Closure Confirmation Bypass:** No negative test verifying `PATCH /api/v1/me/support/tickets/{ref}` rejects `confirmed=False`.
- **XSS / HTML Escaping:** No tests verifying HTML special characters in uploaded filenames, profile names, or notifications are escaped in Streamlit output.
- **Gemini Egress & Image OCR Privacy:** No tests verifying `GeminiLLMProvider` or `document_processing_service` image OCR enforce `provider_egress.py` redaction.
- **Live Multilingual & Audio Quality:** All STT/TTS tests use stubs/mocks; no automated WER/CER or audio playback integration tests exist.

---

## 12. Performance and Scalability

*Note: All concurrency figures below are architectural engineering estimates based on code inspection, not load-test benchmarks.*

### Identified Bottlenecks
1. **Groq Concurrency Cap (`services/llm_adapters.py:35,1192`):** `_GROQ_CALL_SLOTS = threading.BoundedSemaphore(4)` limits concurrent Groq API calls to 4 per worker process, with a 5-second acquire timeout before raising `LLMRateLimited`.
2. **SQLite Without WAL Mode (`services/database.py:146-151`):** Default rollback journal + 5s timeout serializes writers and blocks readers during write transactions. Write-on-read endpoints (`GET /notifications`, `GET /scam/reports`) amplify lock contention.
3. **Synchronous External Calls in FastAPI (`backend/*`):** All routes are synchronous `def` handlers; 25s LLM calls and 60s Gnani STT/TTS calls occupy Starlette's 40-thread worker pool.
4. **Streamlit Rerun Overhead (`frontend/app.py`):** Every UI interaction re-executes `app.py` top-to-bottom, firing uncached `get_notifications()`, `list_conversations()`, collapsed-expander queries, and eager CSV+PDF statement generation on `Accounts`.
5. **O(N²) Payment Scoring (`services/payment_investigation_service.py:206-285`):** `list_payment_transactions` scores every transaction against all customer snapshots before slicing `[:limit]`.

### Concurrency Estimates

| Concurrency | Expected Behaviour | Primary Limiting Factor |
|---|---|---|
| **1 concurrent user** | Smooth for single turns; noticeable UI lag (1–3s) on `Accounts` and `Loans` pages | Eager CSV+PDF statement generation + uncached expander API calls on Streamlit reruns |
| **10 concurrent users** | Degraded AI & voice latency; occasional `429`/`503` on assistant turns | `_GROQ_CALL_SLOTS = 4` semaphore queuing + SQLite write-on-read lock contention |
| **50 concurrent users** | Frequent `LLMRateLimited` (5s semaphore timeout), `database is locked` errors, and FastAPI threadpool saturation | Single-process SQLite without WAL, 40-thread sync pool, 4-slot LLM semaphore, Streamlit single-process memory |
| **100 concurrent users** | Severe timeouts and failures; multi-worker Uvicorn cannot be used as-is | Process-local `_UPLOADS`/`_ARTIFACTS` (`speech_storage.py`), in-memory rate limiter (`rate_limiter.py`), and SQLite single-writer bottleneck |

---

## 13. Dependencies and Configuration

### `requirements.txt` Gaps
`requirements.txt` lists 13 unpinned packages (`fastapi`, `uvicorn`, `streamlit`, `requests`, `python-dotenv`, `websockets`, `soundfile`, `numpy`, `pandas`, `plotly`, `python-multipart`, `google-genai<3`, `groq`).
- **Missing Required Packages (P1):** `services/document_processing_service.py:22-26` imports `PIL` (`pillow`), `docx` (`python-docx`), `openpyxl`, and `pypdf` at module top level. None of these 4 packages are in `requirements.txt`. A clean install from `requirements.txt` will fail with `ModuleNotFoundError` when `assistant_routes.py` or `assistant_service.py` processes attachments.
- **Unpinned Versions (P3):** Only `google-genai<3` has a version constraint. Unpinned `streamlit`, `fastapi`, `groq`, `pandas`, and `plotly` risk breaking upgrades (especially given `styles.css` reliance on Streamlit internal DOM `data-testid`s).

### Configuration & Secret Management
- **`.env` / `.env.example`:** Secrets are loaded via `python-dotenv` (`load_dotenv(..., override=False)` in `backend/main.py:8` and `frontend/app.py:13`). `.gitignore` excludes `.env`.
- **Defaults:** `VAANISHIELD_DEMO_COOKIE_SECURE` defaults to `"false"`; `VAANISHIELD_ENABLE_DEMO_SESSION` defaults to `"false"`; `VAANISHIELD_LLM_PROVIDER` defaults to `"groq"` (`openai/gpt-oss-20b`); `VAANISHIELD_STT_PROVIDER` defaults to `"prisma"`; `VAANISHIELD_TTS_PROVIDER` defaults to `"gnani"`.
- **Logging:** Uses Python standard `logging` without structured JSON formatting, centralized log aggregation, or correlation-ID middleware across all routers (correlation IDs exist in `assistant_service.py` diagnostics only).

---

## 14. Deployment and Production Readiness

| Environment | Readiness | Assessment |
|---|---|---|
| **1. Local Development** | **Ready (with caveats)** | Functional for local testing once `.env` is configured, though 33 unit/UI tests currently fail in the working tree and `requirements.txt` is missing 4 document-processing packages. |
| **2. Internal Demonstration** | **Conditionally Ready** | Works for guided synthetic demos on localhost, provided `?demo_messages=long` is not left in URLs and `Accounts` statement downloads/UI regressions are avoided. |
| **3. Controlled Pilot** | **Not Ready** | Blocked by support ticket closure bypass (`P0`), XSS risks in `unsafe_allow_html`, `33` failing tests, SQLite without WAL, process-local audio/rate-limit state, and missing `requirements.txt` dependencies. |
| **4. Public Beta** | **Not Ready** | Blocked by fixed 3-customer demo allowlist, single-node SQLite & in-memory state, lack of HTTPS/TLS termination config, no Redis/shared rate limiting, and no observability/alerting. |
| **5. Production Banking** | **Not Ready** | Synthetic demo only: lacks real core-banking integration, KYC/AML external verification, MFA/passkey/biometric auth (UI pills are static), PCI-DSS/RBI compliance controls, DB backups/DR, and external secrets manager. |

---

## 15. Documentation Audit

- **Missing Root `README.md`:** There is no `README.md` at the repository root explaining setup, architecture, environment variables, or how to run the backend/frontend/tests. (Only `android-companion/README.md` exists.)
- **Outdated Audit/Sprint Reports (`reports/`):**
  - `reports/VAANISHIELD_COMPREHENSIVE_TECHNICAL_AUDIT.md` claims 28 DB tables (actual: 49), 39 tools (actual: 64), 5,327 LOC in `assistant_service.py` (actual: 9,444), and unauthenticated `voice_routes.py` (now authenticated).
  - `reports/AUTONOMOUS_ENGINEERING_SPRINT_REPORT.md` claims `471/471` backend tests and `186/187` frontend tests passing; current isolated runs show 17 backend failures, 2 backend errors, and 14 frontend errors.
- **Drifted API Contract (`docs/API_CONTRACT_V1.md`):**
  - Documents `ErrorResponse { error: { code, message, request_id, retryable, field_errors } }` (`lines 42-47`), which is not implemented by FastAPI route handlers.
  - Does not reflect the full 165-route surface (e.g., newer loan health/simulation/eligibility, card workflows, payment intelligence, and account management routes).
- **Accurate Documentation:** `docs/PRISMA_CONFIGURATION.md` and `android-companion/README.md` accurately match their respective implementations.

---

## 16. Findings Register

| ID | Severity | Area | Finding | Evidence | Impact | Recommended Action |
|---|---|---|---|---|---|---|
| **F-01** | **P0** | Security / Support | Support ticket closure endpoint ignores `confirmed=False`, `confirmation_method`, and `status`, closing tickets unconditionally | `backend/customer_support_routes.py:108-124` (`patch_support_ticket_status`) | Bypasses explicit user confirmation requirement for mutating support case state | Enforce `payload.status == "CLOSED"`, `payload.confirmed is True`, and valid `confirmation_method`; return `400`/`409` otherwise |
| **F-02** | **P1** | Frontend / Security | Multiple `unsafe_allow_html=True` calls interpolate unescaped strings (`file_name`, `profile_name`, notifications, account/card/loan fields) | `frontend/pages/assistant.py:828-836`, `frontend/components/conversation.py:876-885`, `frontend/app.py:348-354,400-425,856-2354` | Stored/reflected HTML injection (XSS) via malicious filenames or backend data | Wrap all interpolated values in `html.escape()` or use native Streamlit components |
| **F-03** | **P1** | AI / Privacy | `GeminiLLMProvider.generate()` omits `project_request_messages()`, and `document_processing_service` calls `gemini-2.5-flash` directly for image OCR | `services/llm_adapters.py:607-750`, `services/document_processing_service.py:268-287` | Switching to Gemini or uploading images bypasses `provider_egress.py` PII/secret redaction | Route all Gemini calls through `project_request_messages()` and centralize image OCR in the registry/egress layer |
| **F-04** | **P1** | Testing / Correctness | 17 failures and 2 errors in backend suite; 14 `StopIteration` errors in frontend `AppTest` suite | `backend/test_llm_integration.py`, `test_account_opening.py`, `test_loan_phase2a.py`, `test_task2_multilingual_intelligence.py`, `frontend/app.py:276` | Core routing, multilingual accuracy, account continuity, and UI regression suites are broken | Fix sub-assistant intent arbitration, multilingual routing, and update login button selector/key in `AppTest` |
| **F-05** | **P1** | Dependencies | `pillow`, `python-docx`, `openpyxl`, and `pypdf` are imported at top level but missing from `requirements.txt` | `services/document_processing_service.py:22-26`, `requirements.txt:1-13` | Clean installation crashes with `ModuleNotFoundError` when handling attachments | Add `pillow`, `python-docx`, `openpyxl`, `pypdf` (with pinned versions) to `requirements.txt` |
| **F-06** | **P1** | Frontend / Integrity | Hardcoded fabricated financial numbers and pre-auth demo messages rendered in UI | `frontend/app.py:109-149` (`?demo_messages=long`), `1721-1732` (savings plan), `1767` (`278354.0` fallback) | Misleads users with synthetic hardcoded balances/savings instead of real account data | Remove hardcoded financial fallbacks and gate `?demo_messages=long` behind explicit dev-only auth |
| **F-07** | **P1** | Security / Auth | `_is_session_revoked` fails open (`return False`) on `sqlite3.OperationalError` | `backend/auth.py:275-276` | Revoked session cookies remain accepted if DB read fails | Fail closed (`return True` or raise `503`) on DB errors during revocation check |
| **F-08** | **P1** | Security / API | Legacy `/api/agent/account-balance` leaks unmasked `account_number` and `customer_key`; `/api/customers/{ref}/financial/advisory` leaks `customer_id` | `backend/agent_routes.py:44-54`, `backend/main.py:378` | Exposes raw account numbers and internal SQLite IDs on mounted routes | Apply `_safe_accounts` / `_safe_advisory` projections or retire legacy routes |
| **F-09** | **P2** | Architecture | `assistant_service.py` (9,444 LOC) and `app.py` (2,474 LOC) are monolithic; 8 regex sub-assistants preempt LLM | `services/assistant_service.py:8938-8980`, `frontend/app.py` | High maintenance cost, intent collisions, and regression-prone routing | Decompose `assistant_service.py` into modular handlers and unify intent routing |
| **F-10** | **P2** | Database | SQLite lacks `WAL` mode and `busy_timeout`; 11 customer tables lack foreign keys; `GET` routes perform writes | `services/database.py:146-151`, `services/notification_service.py:28-190`, `backend/scam_report_routes.py:30,44` | Lock contention under concurrent requests and orphaned-row risk | Enable `PRAGMA journal_mode=WAL` + `busy_timeout=5000`; move cleanup/sync out of `GET` handlers |
| **F-11** | **P2** | Database / Loans | Final EMI payment leaves `loans.status = 'ACTIVE'` with `outstanding_amount = 0`, breaking eligibility checks | `services/loan_payment_service.py:769-788`, `services/loan_eligibility_service.py:110` | Paid-off loans remain `ACTIVE` and trigger `INSUFFICIENT_DATA` in eligibility | Set `status = 'CLOSED'` when `remaining_tenure_months == 0` and `outstanding_amount == 0` |
| **F-12** | **P2** | Database / Investigations | Timestamp `.000000` formatting mismatch causes false `409 Conflict`; `closed_at` omitted on status change | `services/investigation_service.py:638-673` | Legitimate investigation confirmations fail sporadically when microseconds are zero | Normalize timestamps with `_ts()` consistently and set `closed_at` when closing |
| **F-13** | **P2** | Voice / STT & TTS | Upload route allows `.webm` (rejected by Prisma) and rejects `.flac/.aac/.m4a`; Groq STT hardcodes `language="en"`; `/api/voice/speak` leaks WAVs | `services/speech_storage.py:25-30`, `services/speech_adapters.py:35,76,115`, `backend/voice_routes.py:91-105` | `.webm` uploads fail STT; Groq STT fails on Hindi/Kannada; disk fills with uncleaned WAVs | Align supported audio formats, remove `language="en"` hardcoding in Groq STT, add `BackgroundTask` cleanup |
| **F-14** | **P2** | Frontend / Perf | Eager CSV+PDF statement downloads, collapsed-expander API calls, and uncached notifications/conversations run on every rerun | `frontend/app.py:357,1051,1067-1094,2081,2261`, `frontend/components/floating_assistant.py:122` | Sluggish UI reruns and unnecessary backend/SQLite load | Cache read queries with `st.cache_data(ttl=...)` and generate statements lazily on click |
| **F-15** | **P2** | Backend / API | `post_assistant_attachment` reads unbounded file into memory before size check, lacks rate limiting and conversation ownership check | `backend/assistant_routes.py:75-91` | Memory DoS risk from large uploads and cross-conversation attachment linking | Enforce streaming/bounded size check, add rate limit, and validate `conversation_id` ownership |
| **F-16** | **P3** | Frontend / CSS | `styles.css` (5,304 LOC, 1,529 `!important`, 5 `:root` blocks) has cascade bug shrinking closed nav and 81 fragile Streamlit selectors | `frontend/assets/styles.css:1128-1133` | Visual regressions across Streamlit upgrades and broken closed-dock layout | Consolidate `styles.css`, remove duplicate `:root`/dock rules, fix closed-nav selector |
| **F-17** | **P3** | Database / Consistency | Timezone basis differs across services (`DATE()`/`strftime` UTC vs. `fromisoformat` vs. IST `+05:30`) | `services/banking_service.py:439-445`, `services/financial_intelligence.py:466-467` | Month-boundary transactions bucketed inconsistently across endpoints | Standardize all period/date bucketing on `Asia/Kolkata` (`+05:30`) |
| **F-18** | **P3** | Frontend / Voice | `captureWake()`/`queueWakeAudio()` dead code; autoplay-blocked wake greeting races with `this.record(true)`; `ScriptProcessorNode` deprecated | `frontend/components/voice_capture/voice.js:170,264-297,401-405` | Unnecessary CPU/memory buffering and potential playback/capture collision | Remove dead wake buffer, resolve autoplay race, plan `AudioWorklet` migration |
| **F-19** | **P3** | Documentation | No root `README.md`; `docs/API_CONTRACT_V1.md` and `reports/*` contradict current implementation | `docs/API_CONTRACT_V1.md`, `reports/VAANISHIELD_COMPREHENSIVE_TECHNICAL_AUDIT.md` | Onboarding friction and misleading status claims | Add root `README.md` and update `API_CONTRACT_V1.md` to match actual routes/errors |
| **F-20** | **P4** | Database / Dead Code | Unused `reminders` table, unmounted `backend/gateway.py`, unreachable `Security Centre` page, unused `fintech_ui.py` helpers | `services/database.py:344`, `backend/gateway.py`, `frontend/app.py:2364-2464` | Dead code clutter | Remove or formally wire/document unused modules |

---

## 17. Feature Completion Matrix

| Feature | Classification | Notes |
|---|---|---|
| **Demo Authentication & Session Management** | **Complete** | Signed HS256 cookies, PBKDF2-SHA256, revocation tables, security activity log (`auth.py:275` fail-open edge case) |
| **Banking Information Assistant** | **Complete** | Accounts, balances, transactions, search, cards, loans; legacy `agent_routes.py` masking gap |
| **Scam Detection & Protection (Text/Voice/SMS)** | **Complete** | Deterministic `en-IN`/`kn-IN`/`hi-IN` engine + Android companion SMS ingestion; minor regex/insert-field bugs |
| **Transaction Risk & Payment Intelligence** | **Complete** | Risk scoring, public `TR-` refs, fingerprint caching, payment anomaly detection; O(N²) scoring bottleneck |
| **Personal Fraud Investigations** | **Complete** | Case creation, evidence linking, notes, confirmation workflow; timestamp `.000000` conflict bug |
| **Financial Intelligence & Advisory** | **Partially complete** | Backend `Decimal` analytics are solid; frontend `Tailored Savings Plan` and `Category` advice use hardcoded text |
| **Loan Management (Schedule, Health, EMI, Sim, Eligibility)** | **Partially complete** | Backend services implemented; final-EMI closure bug and 2 failing AI routing tests (`test_loan_phase2a/2b`) |
| **Card Security & Replacement Workflows** | **Partially complete** | Optimistic `state_version` + `PendingAction` implemented; `test_llm_integration` card routing conflict |
| **Account Security (Freeze/Unfreeze) & Statements** | **Complete** | Challenge/confirm flow, audit logs, CSV/PDF statements with formula-injection protection |
| **KYC Account Opening Assistant** | **Partially complete** | Full backend/UI flow implemented; `test_17_voice_and_text_continuity` and `test_account_provisioning` failing |
| **Customer Support & Ticket Lifecycle** | **Broken** | Drafts & `PendingAction` work, but `PATCH /tickets/{ref}` bypasses `confirmed=False` (`P0`) |
| **Reminders & Audit Logs** | **Partially complete** | Audit logs work; `reminders` table is unused (`0` rows), replaced by `notifications` generated on `GET` |
| **Voice Pipeline (Prisma V3 STT & Timbre V2.5 TTS)** | **Partially complete** | Unit/JS lifecycle verified (`48/48` JS tests); `.webm` format mismatch, Groq `en` hardcode, live API untested |
| **Android Companion App** | **Not verified** | Kotlin source reviewed (Keystore AES-GCM, Room, WorkManager), but Gradle/APK tests not executed |
| **External Account Aggregator (RBI NBFC-AA) & Passkey/Voice Auth** | **Planned** | Static UI placeholders only (`frontend/app.py:263-267,1114-1119`) |

---

## 18. Recommended Remediation Roadmap

### Phase A: Critical Security & Correctness
1. **Fix Support Ticket Closure Bypass (`F-01`):** Validate `confirmed is True` and `status == "CLOSED"` in `backend/customer_support_routes.py:108-124`.
   - *Why it matters:* Closes a `P0` authorization/confirmation bypass. *Dependencies:* None. *Risk:* Low. *Outcome:* Support ticket state changes strictly require explicit confirmation.
2. **Escape All `unsafe_allow_html=True` Interpolations (`F-02`):** Apply `html.escape()` across `assistant.py`, `conversation.py`, `app.py`, and `scam_detection.py`.
   - *Why it matters:* Prevents XSS via filenames or profile/notification text. *Dependencies:* None. *Risk:* Low. *Outcome:* Safe HTML rendering.
3. **Enforce Egress Redaction on Gemini & Image OCR (`F-03`) + Fail-Closed Revocation (`F-07`) + Legacy Masking (`F-08`):**
   - *Why it matters:* Prevents PII/internal-ID leaks and revoked-session bypass. *Dependencies:* None. *Risk:* Low-Medium (verify `provider_egress` tests). *Outcome:* Uniform privacy and auth enforcement.
4. **Add Missing Dependencies to `requirements.txt` (`F-05`) & Remove Hardcoded Financial Fallbacks (`F-06`):**
   - *Why it matters:* Fixes broken clean installs and eliminates fabricated financial figures in UI. *Dependencies:* None. *Risk:* Low.

### Phase B: Reliability & Stability
1. **Fix Failing Backend & Frontend Tests (`F-04`):** Resolve sub-assistant vs. LLM routing collisions, multilingual `get_spending_summary` vs. `get_monthly_transaction_summary` routing, `test_17_voice_and_text_continuity`, `test_account_provisioning`, and update `AppTest` login button selectors (`app.py:276`).
   - *Why it matters:* Restores a green CI/regression baseline (100% pass). *Dependencies:* Phase A. *Risk:* Medium (requires careful intent-routing alignment).
2. **Fix Loan Closure (`F-11`), Investigation Timestamps (`F-12`), and Attachment Upload Limits (`F-15`):**
   - *Why it matters:* Eliminates state-machine deadlocks and memory DoS on uploads. *Dependencies:* None. *Risk:* Low.

### Phase C: AI & Voice Improvements
1. **Decompose `assistant_service.py` & Unify Intent Arbitration (`F-09`):** Extract sub-assistants, prompt builders, and grounding guards into cohesive modules; remove hardcoded `"december 5, 2026"` in `_ensure_loan_emi_in_response`.
2. **Align STT Audio Formats & Fix Groq Multilingual STT (`F-13`):** Support `.webm` or transcode/reject consistently at upload; remove `language="en"` hardcoding in `GroqWhisperTranscriber`; fix WAV leak in `voice_routes.py`; add TTS text sanitization/chunking.
   - *Why it matters:* Ensures reliable multilingual voice and maintainable AI orchestration. *Dependencies:* Phase B. *Risk:* Medium.

### Phase D: Feature Completeness
1. **Wire Real Data or Explicitly Remove Placeholders (`F-06`, `F-20`):** Replace hardcoded `Tailored Savings Plan` / `Category Recommendations` with `financial_advisor` outputs; remove dead `Security Centre` and unused `reminders` table (or implement it).
2. **Standardize Timezone Bucketing (`F-17`):** Normalize all SQLite/Python date filters to `Asia/Kolkata`.

### Phase E: Performance & Scalability
1. **Enable SQLite WAL Mode & Remove Write-on-Read (`F-10`):** Set `PRAGMA journal_mode=WAL` and `busy_timeout=5000`; move notification sync and expired-transcript cleanup to background/explicit write paths.
2. **Optimize Streamlit Reruns (`F-14`) & Payment Scoring:** Use `st.cache_data` for read-only dashboard data, lazy-generate CSV/PDF statements on button click, and optimize `list_payment_transactions`.
3. **Externalize Shared State for Multi-Worker Scaling:** Move rate-limiter buckets and speech upload/artifact metadata from process memory to Redis/SQLite before scaling beyond 1 worker.

### Phase F: Deployment Readiness
1. **Add Root `README.md` & Sync `docs/API_CONTRACT_V1.md` (`F-19`), Consolidate `styles.css` (`F-16`), and Harden Production Config:** Enforce `VAANISHIELD_DEMO_COOKIE_SECURE=true` in non-local envs, configure structured logging, health/readiness probes, DB backups, and live Gnani/browser E2E smoke tests.

---

## 19. Final Engineering Verdict

| Dimension | Assessment | Evidence-Based Rationale |
|---|---|---|
| **Code Quality** | **Moderate** | Strong discipline in `provider_egress.py`, `pending_action_service.py`, and `database_test_isolation.py`, offset by severe file bloat in `assistant_service.py` (9,444 LOC), `app.py` (2,474 LOC), and `styles.css` (5,304 LOC). |
| **Architecture** | **Fair (Needs Refactoring)** | Clean service-layer intent undermined by 8 regex sub-assistants preempting the LLM, frontend importing `services.*` directly, and duplicate legacy routes. |
| **Backend Reliability** | **Moderate** | Good `BEGIN IMMEDIATE` usage on core mutations and `Decimal` financial math, but weakened by write-on-read `GET` endpoints, silent auth/audit exception swallowing, and 19 failing/errored backend tests. |
| **Database Integrity** | **Good (with Gaps)** | `PRAGMA foreign_keys = ON` and idempotency keys are well-designed, but missing `WAL` mode, 11 FK-less `customer_key` tables, final-EMI status bug, and investigation timestamp mismatch need fixes. |
| **Security** | **Moderate-Weak (Pre-Release Blockers)** | Strong HMAC cookie signing, PBKDF2, and `PendingAction` design, but undermined by a `P0` support-ticket confirmation bypass, `unsafe_allow_html` XSS risks, Gemini egress gap, and fail-open revocation check. |
| **AI Orchestration** | **Moderate (Regressed)** | `provider_egress.py` is exemplary, but deterministic sub-assistants conflict with LLM tool routing (causing 9 test failures/errors in `test_llm_integration`, `test_loan_phase2a/2b`, `test_task2`). |
| **Voice Integration** | **Good (Unit-Verified, Live Unverified)** | Solid JS lifecycle (`48/48` tests), echo suppression, and Prisma/Timbre adapters; held back by `.webm` format mismatch, Groq `en` hardcoding, and lack of live API/device verification. |
| **Feature Completeness** | **High Breadth, Uneven Depth** | Most banking, fraud, loan, card, and KYC workflows are genuinely implemented end-to-end, while `reminders`, `Account Aggregator`, `Passkey`, and `Security Centre` are unused/planned stubs. |
| **Frontend Quality** | **Weak-Moderate** | Rich visual design, but suffers from 14 broken `AppTest` UI tests, CSS cascade conflicts (1,529 `!important`), unescaped HTML, eager statement downloads, and hardcoded financial numbers. |
| **Testing Maturity** | **Moderate-High Coverage, Stale Baseline** | Impressive 1,316-test isolated suite (`database_test_isolation.py`), but recent working-tree changes introduced 33 failures/errors that were not yet resolved. |
| **Production Readiness** | **Not Ready (Demo/Prototype Stage)** | Suitable only for local development and controlled internal demos after Phase A/B fixes; not ready for pilot, public beta, or production banking. |
