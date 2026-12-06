# Assistant reliability and latency investigation

## Findings and limits of the diagnosis

The supplied live log establishes that Groq intermittently rejects a generated tool call (`400`, `tool_use_failed`, initial stage). It does **not** identify the rejected function, arguments, finish reason, or generated structure. No corresponding live failed-generation payload was available in the repository. The exact offending live generation therefore cannot be established from the available evidence, and this patch is not proof that Groq will never reject another generation.

The actual catalog uses the correct function envelope and object JSON schemas. The model is already called with `parallel_tool_calls=False`. Groq documents sequential local tool use for this model; switching providers or models is not justified by this evidence. References: [Groq tool use](https://console.groq.com/docs/tool-use/overview), [local calling and result association](https://console.groq.com/docs/tool-use/local-tool-calling).

The investigation reproduced these concrete application defects:

1. **Unsafe recovery for optional-argument tools.** `_recover_from_tool_use_failed` treated ?no required parameters? as ?no parameters.? For search/recent-list tools with optional filters it could synthesize `{}`, silently losing the intended constraints. This is a defect in handling the rejection, not proof of what caused Groq's initial rejection. Deterministic recovery is now limited to tools with no declared properties at all. Parameterized requests receive one schema-guided recovery preserving prior reference context. A repeated rejection becomes a typed, safe error.
2. **Overbroad keyword routing.** ?Find my Swiggy transactions? selected unfiltered recent transactions. ?Explain account balance? selected a personal balance lookup. Explicit merchant modifiers now select search and are retained in execution arguments. An informational-intent gate covers definitions/explanations/comparisons without personal records or action clauses. Explicit public record references retain priority. There are no hardcoded FD or UPI answers.
3. **Validation gaps.** Non-finite numbers were accepted, and duplicate JSON keys were silently overwritten by the JSON parser. Missing/malformed/non-object arguments, duplicate keys, non-finite values, incomplete completions, invalid dates, reversed ranges, reused IDs and repeated effective operations now fail safely before execution. Catalog envelopes/names are checked before provider submission; backend schema validation remains authoritative before execution.
4. **History contamination.** Failed assistant response prose was included in future model context. It is now omitted; stored history is retained. Failed user turns remain visible and retryable. Tool exchanges are assembled within the current turn and now require matching call IDs and names before Groq submission. No evidence showed a different voice-specific tool configuration.
5. **Unnecessary final model request.** For successful English ?last N transactions? requests, the server requested a follow-up model answer and subsequently discarded that answer in favor of its existing authoritative formatter. It now uses that same formatter immediately after the validated lookup. Other languages and contextual/compound flows retain their existing paths.
6. **Layered retries.** The installed Groq SDK is 1.7.0 and its default retry count is two. The adapter also had its own retry loop. SDK retries are now disabled so one bounded adapter policy owns retries, rate-limit backoff, and a shared remaining request-timeout budget. See [official SDK retry documentation](https://github.com/groq/groq-python#retries). This removes retry multiplication; it does not impose a hard wall-clock deadline across every HTTP phase and the entire multi-stage voice turn.

## Voice versus text

Both enter the same authenticated `/api/v1/assistant/turns` orchestrator. Speech is transcribed through the existing Prisma adapter, stripped, persisted, and passed as `input_text` to the same tool-selection code. `source_mode` distinguishes scam assessment provenance; it does not select a separate banking/LLM pipeline. Speech output adds the existing Timbre synthesis stage after reasoning. Conversation ownership is checked before writes or tool execution.

?What is FD?? already selected no required banking tool before this patch. The supplied observation alone cannot establish why that particular live voice turn failed or why a later typed attempt succeeded. Possible causes must be resolved from correlated transcript/turn/provider diagnostics, rather than treating the restart as proof. New tests verify a voice FD turn followed by a typed UPI turn in one conversation, and general-knowledge questions after an earlier banking turn, without banking tool exposure.

The recently implemented wake-word controller, UI, and recording lifecycle were not changed in this task. Authentication, customer scoping, confirmation workflows, Prisma/Timbre integrations, configured provider/model, dependencies, `.env`, and database schema were retained.

## Error handling

| Failure | API/result category | Behavior |
| --- | --- | --- |
| Provider rejection after bounded recovery | `PROVIDER_REJECTED`, HTTP 502 | Saved message can be retried; no provider prose exposed |
| Provider timeout | `PROVIDER_TIMEOUT`, HTTP 504 | Bounded retry only while request budget remains |
| Malformed/repeated tool request | `INVALID_TOOL_ARGUMENTS`, HTTP 502 | No execution of the invalid/repeated operation |
| Tool execution failure | `TOOL_EXECUTION_FAILED`, HTTP 503 | Missing banking facts are never replaced by model invention |
| Database failure | `DATABASE_UNAVAILABLE`, HTTP 503 | Safe error; best-effort saved-turn status repair if storage is available again |
| Generic transcription failure / empty transcript | `SPEECH_TRANSCRIPTION_FAILED` / `EMPTY_TRANSCRIPT` | Existing provider-specific speech codes retained; empty speech is HTTP 422 |
| TTS failure | Successful text response with `speech_error_code=SPEECH_SYNTHESIS_FAILED` | Preserve the answer and existing frontend speech-unavailable warning |

`AssistantTurnResponse.speech_error_code` is additive and optional. Existing frontend retry handling and error-code header propagation remain in use. Tool-result failures in compound reads keep per-section failure results; successful sections remain available. Repeated calls are blocked within a turn; deliberate retries may re-read current records. Existing confirmation idempotency remains in place.

## Instrumentation and measurements

Structured `assistant_execution_trace` records correlate on the request's `client_turn_id`. Logs contain stage/operation names, status, counts, durations, and provider/model metadata, without SQL text, SQL parameters, prompts, audio, transcripts, account values, tokens, or credentials.

Available measurements include turn start/completion/failure; setup and persistence; history retrieval; intent classification and tool selection; each Groq request/recovery attempt with initial/follow-up stage; individual tool execution; SQL execution and fetch; result serialization; final-response events/formatting; transcription; and TTS. SQL and stage totals overlap, so do not add every stage together. Turn duration covers backend orchestration after authentication, not browser upload/playback or all HTTP dependency work.

Controlled before/after probe: seven turns, real owner-scoped temporary SQLite containing 100 transaction rows, same question, and a mock model delayed 40 ms per call. The original assistant service was evaluated from Git HEAD in a separate process for the baseline; no source checkout/reset was performed.

| Measurement | Before | After |
| --- | ---: | ---: |
| Median backend turn | 132.22 ms | 86.45 ms |
| Model calls per turn | 2 | 1 |
| Median model-stage total | 80.83 ms | 40.55 ms |
| Median tool/database stage | 6.56 ms | 7.61 ms |

This is about a 35% improvement in this controlled workload, with unchanged authoritative list formatting and the five-record limit. It is **not live Groq, Prisma, Timbre, or browser latency**. Provider time dominates this simulated workload. After-patch SQL execution totals (including history/persistence operations) had a 15.42 ms median; serialization was 0.02 ms. No measured evidence justified a schema/index change. History still has a preliminary language-context read and a post-save model-context read; those were retained because the first read has language-selection semantics and no material bottleneck was demonstrated.

Raw samples and stage totals: [before](assistant_latency_before.json), [after](assistant_latency_after.json). Repeat the current probe with `.venv\Scripts\python.exe -m reports.benchmark_assistant_latency`. The probe uses temporary data and mocked model calls, with no live API credits.

## Files inspected

- `backend/main.py`, `backend/assistant_routes.py`, `backend/assistant_voice_routes.py`, `backend/api_models.py`
- `services/assistant_service.py`, `services/llm_adapters.py`, `services/llm_interfaces.py`, `services/llm_registry.py`
- `services/agent_tools.py`, `services/banking_service.py`, `services/database.py`, `services/conversation_service.py`, `services/speech_adapters.py`, `services/speech_interfaces.py`
- `frontend/pages/assistant.py`, `frontend/api_client.py`, and the existing wake-word lifecycle from the preceding task
- Related backend provider/orchestration, support, transaction-risk, account-opening, speech, and frontend regression tests
- Official Groq function-calling and SDK retry documentation, plus the installed SDK's retry constant

## Files modified in this task

- `services/assistant_service.py`: routing, validation, duplicate protection, history safety, failure categories, measured list optimization and diagnostics
- `services/llm_adapters.py`: Groq envelope/exchange checks, strict JSON parsing, bounded recovery/retries and per-attempt timing
- `services/llm_interfaces.py`: typed rejection, invalid-call and tool-execution errors
- `services/database.py`: timing-only connection/cursor wrappers; no schema or query changes
- `services/assistant_diagnostics.py` (new): content-free request-scoped timings
- `backend/assistant_routes.py`: safe status mapping for new error categories
- `backend/api_models.py`: optional speech-failure metadata
- `backend/test_llm_integration.py`: expectations for preserved recovery context, failed-answer exclusion, stricter tool allowlisting and one-call transaction lists
- `backend/test_assistant_reliability.py` (new): 22 deterministic regression tests
- This report, `reports/benchmark_assistant_latency.py`, and the three JSON result artifacts

All earlier working-tree changes, including `.gitignore` and the hands-free implementation, were preserved.

## Actual validation

Commands used the existing `.venv\Scripts\python.exe` runtime, whose dependencies were already installed. No dependency or environment changes were made.

- `-m unittest backend.test_assistant_reliability`: **22 passed**.
- New reliability tests plus `backend.test_llm_integration` and `backend.test_assistant_service`: **143 run, 142 passed, one pre-existing failure** at that point (21 new tests). The remaining failure is the Kannada balance-language assertion; it also fails when evaluating the original service from Git HEAD.
- Final 22 reliability tests, the repeated-scam-call regression, and `GroqAdapterTests`: **36 passed** after the final duplicate-normalization change.
- Phase 3, phase 4 voice/support, customer support, conversational support, transaction-risk assistant and account-opening modules: **71 run, 63 passed, eight pre-existing failures**. The same eight reproduce against the original service while retaining the existing workspace UI.
- Session, submission, API client, language sync, voice bridge, copilot UX, responsive layout, floating panel and continuous-voice frontend modules: **102 passed**. The continuous-voice module also executes the 46-test Node lifecycle suite.
- `git diff --check`: passed (line-ending notices only).

The nine baseline failures comprise two old UI/wake source assertions, one loan-notification fixture assertion, voice support slot merging, three multilingual support-response expectations, the Hindi transaction-risk response-language assertion, and the Kannada balance-language assertion. Exact test IDs and run counts are in [validation results](assistant_reliability_test_results.json). They remain outstanding; this is not a fully green production-readiness sign-off.

Provider responses are mocked for deterministic tests. No live provider verification is claimed. The broad legacy feature suites contain demo-data-dependent tests; the new reliability tests and benchmark use disposable databases.

## Manual acceptance procedure

1. Restart with the existing configuration. Confirm startup still selects Groq and the same configured model. Keep `.env` unchanged.
2. Sign in and enable the existing external hands-free control. Wake, ask ?What is FD??, then ask another question after another wake. Confirm greeting/capture/answer/standby behavior and that the transcript matches the spoken question. Check the same conversation ID and authenticated customer throughout.
3. Type ?Explain UPI? and an account-type comparison in that conversation. Confirm direct answers and zero banking tool executions for these turns.
4. Ask for balance, last five transactions, grocery spending, merchant transactions, and transactions above a specified amount. Compare against the application's known records; verify filtering, count limits, and one initial model request for a successful English last-N list.
5. Use a second customer and attempt an earlier conversation reference. Confirm ownership denial and no first-customer records.
6. Run the mocked failure suite above. On a real failure, confirm a useful error and saved-message retry, rather than an invented answer. Verify repeated delivery of a completed client-turn ID does not create another assistant turn.
7. Exercise speech plus text with TTS available and unavailable. Confirm the text answer survives TTS failure and the existing UI warning is visible.
8. Match the browser request's `client_turn_id` to backend stage logs. Measure live total, initial/follow-up model time, tools/SQL, STT and TTS separately. Record p50/p95 across repeated live turns before declaring competition readiness.

Remaining limits: exact original rejected generation unavailable; no live service or browser acceptance run; nine reproduced baseline regressions; rule-based intent coverage remains bounded; sustained database outages cannot guarantee an immediate status-repair write; network phase timeouts are not a hard global turn deadline. No provider/model change was made or is recommended without further evidence.
