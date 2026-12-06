# VaaniShield 🛡️ — Voice-First AI Banking Assistant

**VaaniShield** is a multilingual (English · ಕನ್ನಡ · हिन्दी) voice banking assistant. Customers talk to **Vaani**, an autonomous AI agent, to check balances, analyse spending, fill and submit service requests, and get warned about scams. Nothing happens to money without an explicit confirmation.

## Highlights

- 🤖 **Autonomous tool-calling agent** (`services/vaani_agent/`): plans, calls banking tools, fills forms over several turns and executes only after the customer says *confirm*. 16 tools that cover 30 everyday banking services (payees, scheduled transfers, cheque book, FD close/loan-against-FD, PMJJBY/PMSBY/APY/PPF/SSY, SIP, Form 15G/15H, and more).
- 🧾 **Guardrails**: every figure in a reply is checked against tool output (`ungrounded_numbers`), so the agent can't invent amounts. A privacy filter strips account and KYC data before LLM calls, and a safe calculator tool does exact maths.
- 🔁 **Multi-model fallback**: Groq (gpt-oss-120b/20b) → Gemini → Qwen, with per-call time budgets and back-off on 503/429, so it keeps working within free-tier rate limits.
- 🎙️ **Natural voice** in three languages: Gnani Prisma speech-to-text and Timbre text-to-speech, a "Hey Vaani" wake word, hands-free *voice chat* with barge-in, silence detection and noise gating. Replies get a separate short spoken version.
- 🔐 **Voice ID**: optional speaker verification (WeSpeaker ResNet34 ONNX). Only voice fingerprints are stored, and other people's voices are ignored in hands-free mode.
- 🚨 **Scam & fraud intelligence**:
  - a *deterministic* SMS/transcript scam-risk engine (indicators, evidence strength, no LLM needed)
  - a transaction-risk engine (unusual amount, new merchant, velocity bursts, odd timing → LOW/MEDIUM/HIGH/CRITICAL)
  - investigations and scam reporting
- 📱 **Android companion** (Kotlin): reads incoming bank/UPI SMS notifications and sends them to the backend for scam checks. Pairing uses a token stored in the Android Keystore.
- 💡 **Financial intelligence**: spending insights, budget health, loan eligibility and simulation, product recommendations.
- 🏦 **Account opening & KYC assistant**, card workflows and customer support, each with its own API and tests.

## Architecture

```mermaid
flowchart LR
  subgraph Client
    UI[Streamlit web app<br/>+ voice.js mic/player]
    APP[Android companion<br/>SMS listener]
  end
  subgraph Backend[FastAPI backend]
    GW[Auth & gateway]
    ORCH[Assistant orchestrator]
    AG[Vaani agent<br/>tool loop + confirm/execute]
    RISK[Scam & transaction<br/>risk engines]
    SVC[Banking, cards, loans,<br/>support, KYC services]
  end
  LLM[(Groq / Gemini)]
  SPEECH[(Gnani STT / TTS)]
  DB[(SQLite)]
  UI -->|REST| GW --> ORCH --> AG
  APP -->|paired token| GW --> RISK
  AG --> SVC --> DB
  AG --> RISK
  AG <--> LLM
  ORCH <--> SPEECH
```

## Tech stack

Python · FastAPI · Streamlit · SQLite · Groq & Gemini APIs · Gnani speech APIs · ONNX Runtime · Kotlin (Android) · pytest

## Run locally

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env           # add GROQ_API_KEY / GEMINI_API_KEY / GNANI_API_KEY
uvicorn backend.main:app --port 8000
streamlit run frontend/app.py    # http://localhost:8501
```

The demo customer and data are created by `services/seed_data.py`.

Tests: `python scripts/run_isolated_tests.py`. It runs 130+ test files against an isolated copy of the database.

## Repository layout

| Path | What's inside |
|---|---|
| `backend/` | FastAPI app, routes (assistant, voice, cards, loans, KYC, scams, SMS threats, support) and API tests |
| `services/` | business logic: agent, risk engines, speech adapters, LLM registry, financial intelligence |
| `services/vaani_agent/` | the autonomous agent: loop, tools, LLM fallback, service-request form engine, insights |
| `frontend/` | Streamlit pages and components, voice capture JavaScript |
| `android-companion/` | Kotlin SMS companion app |
| `docs/` | API contract and speech configuration |
