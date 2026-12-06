# VaaniShield 🛡️ — Voice-First AI Banking Assistant

**VaaniShield** is a voice-first AI banking assistant. Customers can simply talk to **Vaani** in **English, Hindi or Kannada** (ಕನ್ನಡ · हिन्दी). Vaani uses **Gnani.ai Prisma** to understand speech and **Gnani.ai Timbre** to reply in a natural voice.

`Gnani.ai` `Python` `FastAPI` `Groq` `Gemini` `Streamlit` `SQLite` `Kotlin`

## What customers can do just by talking

- 🏦 Complete **30 banking services**, such as transfers, FDs, cards, loans and support. Vaani fills in the form itself and acts **only after the user says "confirm"**.
- 📈 Check **live IPOs** using real-time public NSE data. This is information only, never investment advice.
- 💡 Get **spending insights**, such as where the money went this month, top categories and budget health.
- 🎫 **Raise a support ticket** and track it, **block or unblock a card**, report a lost card, or **pay a loan EMI**.
- 🚨 Get **real-time scam alerts** for suspicious SMS (via the Android companion) and unusual transactions.

Answers are trustworthy: every amount is **checked against real account data**, personal details are **removed before any AI call**, and a **5-model Groq/Gemini backup chain** keeps Vaani running when one model is busy. Hands-free voice chat supports interruptions, and **voice ID** means Vaani listens only to the account owner.

## Highlights

- 🎙️ **Natural voice with Gnani.ai** in three languages: Gnani.ai Prisma speech-to-text (with banking keyterms) and Gnani.ai Timbre text-to-speech, a "Hey Vaani" wake word, hands-free *voice chat* with barge-in, silence detection and noise gating. Replies get a separate short spoken version.
- 🤖 **Autonomous tool-calling agent** (`services/vaani_agent/`): plans, calls banking tools, fills forms over several turns and executes only after the customer says *confirm*. 16 tools that cover 30 everyday banking services (payees, scheduled transfers, cheque book, FD close/loan-against-FD, PMJJBY/PMSBY/APY/PPF/SSY, SIP, Form 15G/15H, and more).
- 🧾 **Guardrails**: every figure in a reply is checked against tool output (`ungrounded_numbers`), so the agent can't invent amounts. A privacy filter strips account and KYC data before LLM calls, and a safe calculator tool does exact maths.
- 🔁 **Multi-model fallback**: Groq (gpt-oss-120b/20b) → Gemini → Qwen, with per-call time budgets and back-off on 503/429, so it keeps working within free-tier rate limits.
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

Gnani.ai Prisma & Timbre · Python · FastAPI · Streamlit · SQLite · Groq & Gemini APIs · ONNX Runtime · Kotlin (Android) · pytest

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
