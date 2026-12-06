# Final demo reliability fix

## Outcome

The reproduced UPI ticket loop is fixed, including Kannada priority confirmation across an intervening wake greeting. The original complaint, amount, category, subject and priority survive later turns. A ticket is created only through the existing authenticated confirmation service; retries return its actual reference/status, and concurrent confirmations create one record.

Prisma now distinguishes local invalid audio, response decoding, unsuccessful provider responses and empty transcripts with safe stage/status/category diagnostics. Groq malformed-call recovery regenerates a validated call once with changed instructions/selection constraints. The copilot's stale-render opacity is overridden locally while the existing loading controls remain.

No live Prisma, Groq or Timbre calls were made. Browser visual verification remains outstanding. This report supersedes the earlier report's support-loop findings; it does not claim every unrelated baseline regression is resolved.

## Root causes and evidence

### 1. Prisma RuntimeError

The original `gnani_speech.transcribe_audio` explicitly raised the same generic RuntimeError for two different conditions: an unsuccessful/nonconforming provider response and an empty transcript. The adapter logged only the exception class, losing the response stage and HTTP status. The supplied old log cannot establish which branch occurred or the provider's private underlying reason; claiming a specific authentication/configuration outage from it would be guessing.

The local upload endpoint verifies a RIFF/WAVE signature, which is insufficient to establish a decodable, non-empty WAV. A truncated header can therefore be accepted for storage, then fail transcription. Tests reproduce this distinction; they do not establish that the original live clip was truncated.

Changes: a content-free `PrismaTranscriptionError` retains stage, upstream HTTP status and an allowlisted category; invalid/truncated/empty WAV recordings fail before a provider call. Invalid JSON, invalid response shapes and empty transcripts are distinct. The adapter maps them to a clear record-again/configuration/provider error. Transcription failure occurs before assistant-answer persistence, so no answer is invented.

The existing endpoint, multipart field, authentication header, MIME handling, model/configuration and timeout were retained. No conversion or replacement speech pipeline was added. The provider's [published REST example](https://www.gnani.ai/speech-to-text-api) confirms the existing endpoint/header and `success`/`transcript` response envelope. This was documentation inspection, not live endpoint verification.

Safe diagnostic example: `Prisma transcription failed stage=response_validation http_status=200 category=provider_unsuccessful`. Audio, transcripts, provider error prose, credentials and customer identifiers are excluded.

### 2. Groq generated tool calls

Groq generates and validates tool calls before the client receives them, so local validation cannot prevent the first upstream `tool_use_failed` response. Existing schemas and current-turn call/result pairing were inspected and retained. A logged rejected attempt can also precede successful recovery; check the final turn result before treating it as a failed user interaction.

The earlier parameterized recovery reused the forced-name tool choice and almost the same generation context. A successful HTTP-200 completion with malformed arguments was parsed only after the retry loop, so it had no regeneration path. These were reproducible recovery gaps. The exact structure of the three original rejected live generations remains unavailable.

Recovery now changes the selection to `required` over the same server-selected tool subset, adds explicit schema guidance, and preserves prior reference context. Malformed HTTP-200 JSON/calls are validated inside the loop and get at most one corrective regeneration. The rejected call is never executed or appended as a valid tool exchange. Repeated rejection/malformed output returns the existing safe retryable error. Recovery-completed logs distinguish a recovered attempt from a failed turn. Existing authorization, argument validation, duplicate protection, timeout budgets and model/provider selection remain.

For the observed UPI slot-only flow, once details are known the orchestrator uses its existing validated proposal tool directly; it does not ask a model to reconstruct stored fields. Other natural-language support requests retain the existing model-assisted path.

### 3. Ticket conversation loop and uncertain confirmation

Reproduced before editing: the complaint stored amount 2500 and no priority; after `ಹೌದು.` the priority was still missing; after category/subject the assistant asked for priority again.

Code-confirmed causes:

- Active-draft continuation and affirmative-priority checks recognized English yes forms but not Kannada `ಹೌದು`.
- A hands-free wake cycle saves a greeting in history. That greeting could hide the prior priority question from a short-answer check.
- Later subject parsing could replace the original complaint description with a generic subject-based description.
- Stored UPI slots were still sent through model-generated proposal selection, allowing provider failure to interrupt an already determined form workflow.
- A repeated confirmation correctly prevented duplicate insertion, but returned a conflict rather than the ticket's already confirmed result, making an uncertain response hard to recover.

The affirmative check now binds Kannada/Hindi/English yes to the prior priority question while skipping paired wake greetings. Short amount/priority continuations retain the active draft. The UPI complaint description is retained unless an explicit description edit is supplied. A priority/subject field edit is not treated as permission to submit, including Kannada instructions containing the word for ?put/set.?

Completed UPI fields pass the existing schema and customer-scoped proposal tool. Unchanged reviews reuse the same pending confirmation; editing a review supersedes older pending buttons. Confirmation and ticket insertion remain one database transaction. A replay retrieves the existing owner's ticket reference and current status without another insertion. No generic fallback ticket ID or unsupported staff-action promise is returned.

The current ticket service requires category, priority and subject; it does not require a transaction reference. No reference is fabricated or bank transaction claimed as verified. The customer's original complaint is recorded as their report. Confirmation remains explicit: review and click Confirm, or give a distinct explicit submit instruction after review. A bare yes to priority does not create a ticket.

### 4. Washed-out/blurred panel

The application has intentional glass blur in headers, but no chat-level `filter: blur()` or voice overlay to remove. The installed Streamlit renderer marks rerun elements `data-stale` and applies stale opacity 0.33. This is a verified source of washed-out conversation text during slow processing.

A CSS rule scoped to the floating copilot and its stale wrappers keeps their opacity at 1. It changes no color, layout, animation, typography, microphone lifecycle, spinner or status control. It adds no state that could remain stuck after success/error/playback/retry. Header glass styling remains intact.

Visual reproduction in a real running app was not obtained. Headless Edge failed during startup with access/GPU errors and another configuration timed out after 40 seconds. The optional computed-style browser test is retained for an environment that permits browser processes; it was skipped in the final regression run. Do not treat this as verified live UI rendering.

## Files changed in this task

Application code:

- `services/gnani_speech.py`: WAV validation and typed Prisma stage/status errors.
- `services/speech_adapters.py`: safe diagnostic mapping; stable exception import also keeps mocked timeout handling valid.
- `services/llm_adapters.py`: bounded corrective parsing/recovery and recovery outcome logs.
- `services/assistant_service.py`: retained priority/complaint state, wake-greeting-aware confirmation, scoped deterministic UPI proposals and truthful confirmation results.
- `services/pending_action_service.py`: proposal reuse/supersession and idempotent confirmation-result retrieval.
- `frontend/assets/styles.css`: copilot-only stale-opacity override.

Tests: new `backend/test_demo_reliability.py` and optional `frontend/test_demo_processing_readability.py`; updated Prisma WAV fixtures, conversational review assertions, confirmation replay/concurrency expectations, and malformed-call retry fixtures in the relevant existing tests.

Earlier uncommitted work was preserved. `.env`, `.env.example`, dependencies, configured providers/models/endpoints, database schema and application data were not edited. Tests used temporary fixtures for ticket creation. The hands-free controller and recording pipeline were not changed.

## Verification actually executed

| Run | Actual result |
| --- | --- |
| First targeted Prisma/support/confirmation/Groq checks | 61 passed after correcting the reproduced failures and updated replay expectations |
| Final focused backend suite, including 11 new demo tests | **101 passed**, no errors |
| Final Prisma stage-diagnostic check | **14 passed** |
| Wider backend suite | **200 run: 198 passed, two pre-existing response-language assertion failures**, no errors |
| Frontend session/submission/API/voice/layout regressions | **103 run: 102 passed, one optional browser test skipped**; continuous-voice checks also run the Node lifecycle suite |
| Headless browser render attempt | Failed startup / timed out; no visual sign-off |
| `git diff --check` | Passed; line-ending notices only |

The remaining backend failures are `test_native_script_banking_intents_are_tool_gated` (Kannada balance language) and `test_speech_input_transcribes_and_persists_transcript_only` (English-versus-Kannada response-language expectation). Both reproduce when evaluating the original assistant service from Git HEAD in a separate process, without replacing workspace files. They remain outside these four targeted fixes.

Tests cover the exact complaint/priority/category/subject sequence, an intervening wake greeting, English and mixed Kannada-English replies, retained amount/description, explicit voice submission, same-turn retry, confirmation concurrency, superseded review buttons, correct ticket ID/status, customer isolation, valid/invalid WAV, unsuccessful/malformed Prisma responses, timeout/error mapping, successful and repeatedly malformed Groq recovery, and existing text banking/voice behavior.

Machine-readable results: [backend](demo_backend_results.json), [frontend](demo_frontend_results.json). All provider responses were mocked. Real speech quality, microphone permissions, audio playback and live provider reliability still require the manual check below.

## Exact manual check before recording

1. Restart the backend with the existing environment. Confirm the same Groq model and active Prisma/Timbre setup. Change no environment values.
2. Sign in, enable the existing external hands-free control, say Hey Vaani, and wait for the greeting to finish.
3. Say: ?I made a UPI payment of ₹2,500, but the merchant says they haven't received it. Help me raise a ticket.? Expect a priority question, with the complaint and amount retained.
4. Start the next normal wake cycle and answer `ಹೌದು.` Expect HIGH priority to be retained. A full review may already appear if the category/subject were clear from the complaint; there must be no repeated priority loop.
5. If editing the review, provide ?Category: Payment Issue. Subject: UPI payment related issues.? Check amount ₹2,500, HIGH priority, Transaction category, the subject, and the original complaint description. Nothing is created yet.
6. Review, then click the confirmation button or say ?Confirm, submit the ticket? in a separate voice turn. Expect a real `VS-...` reference and confirmed status. Retrying an uncertain confirmation must return the same reference and leave one ticket in the support list. An older superseded review must not create another ticket.
7. Type a balance question and ask for the last five transactions by voice. Check the actual records, correct transcript, one response, TTS playback and return to wake standby.
8. During processing, playback, an error and retry, check that the conversation stays sharp/readable and loading feedback remains visible. This visual check is still required.
9. If STT fails, inspect only the new safe `stage`, `http_status` and `category` diagnostics. Record again; do not publish credentials, transcripts or provider bodies. If Groq logs a rejection, check for recovery completion and the final HTTP/turn status.

No live provider success is claimed. The original upstream Prisma rejection detail and exact original Groq failed generation cannot be reconstructed from the old generic logs; the new diagnostics make a fresh failure distinguishable without exposing private content.
