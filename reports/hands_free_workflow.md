# Hey Vaani hands-free workflow patch

## Established causes

- `assistant_dock_is_visible` returned true for `assistant_open=False` unless a separate close flag was set. This opened the desktop copilot on initial login.
- `wake_word.py` only rendered guidance. The actual component was instantiated inside the copilot composer, so a closed panel could not own a wake listener.
- Preferences enabled permission to offer hands-free; a separate Start hands-free click actually started it. Strict on-device recognition was the default, requiring another selection for browser-default recognition.
- Conversation resets cleared the wake preference, and no browser preference was stored.
- Initial conversation creation also cleared the active component event before the greeting could be delivered.
- Recognition restarted during response playback, exposing the wake recognizer to assistant speech.

## Implementation

One existing component is now mounted outside the panel for authenticated users. Its external switch uses browser-default recognition and explains browser-provider audio use. Preference is stored locally per customer. Each login receives a fresh voice scope; revalidation keeps that scope. Login selects Banking Information with the panel closed.

Existing controller states remain: IDLE (off or suspended), STARTING, STANDBY (wake only), WAKE_DETECTED, PROCESSING, SPEAKING, RECORDING, ERROR/UNAVAILABLE. Generation guards invalidate asynchronous microphone acquisition/playback; pending IDs and processed-ID sets retain duplicate protection. First conversation creation precedes binding the active voice event.

A wake phrase, including existing spelling/language variants, sends one greeting event through the existing assistant path. Wake recognition stops before greeting playback. After playback, the existing recorder captures one question and submits after its existing silence threshold. Hands-free turns request speech plus text without changing the user's manual response-mode preference. Answers return to wake-only standby. Trailing words in the wake utterance no longer bypass the greeting: ask the question after the greeting.

The composer microphone shares this controller. Manual recording interrupts wake recognition. Close cancels recording/playback and stale responses, then returns to wake standby if enabled. Closing does not change stored preference. Stop/mute or switching off clears preference and releases resources. Hidden tabs suspend listening; Resume hands-free is available on return. Logout/unmount disposes resources. Native copilot audio replay also pauses wake listening.

## Files inspected

- frontend/app.py
- frontend/session_state.py
- frontend/components/voice_capture/voice.js and index.html
- frontend/components/voice_composer.py
- frontend/components/wake_word.py
- frontend/components/floating_assistant.py
- frontend/components/conversation_history.py
- frontend/components/conversation.py
- frontend/pages/assistant.py
- frontend/api_client.py
- frontend/assets/styles.css
- backend/assistant_voice_routes.py
- Related lifecycle, bridge, session, submission, layout and copilot tests.

## Modified files

Application: app.py, session_state.py, voice.js, voice_composer.py, wake_word.py, floating_assistant.py, assistant.py, styles.css (all under frontend, at the paths above).
Tests: frontend/test_voice_lifecycle.js, frontend/test_phase3_voice_bridge.py, frontend/test_phase5_copilot_ux.py, frontend/test_session_state.py.
This report: reports/hands_free_workflow.md.

No environment variables, dependencies, backend routes, database schema or speech providers were changed. The pre-existing .gitignore edit was preserved.

## Executed checks

- `node --test --test-reporter=dot frontend/test_voice_lifecycle.js`: 46 passed. Includes mocked browser component lifecycle, permission/error paths, duplicate callbacks, two full greeting/question/answer cycles, silence submission, playback exclusion, customer preference isolation, panel-close cancellation, restoration and cleanup.
- `python -m unittest frontend.test_session_state frontend.test_assistant_submission frontend.test_api_client frontend.test_language_sync frontend.test_phase3_voice_bridge frontend.test_phase5_copilot_ux frontend.test_responsive_copilot_layout frontend.components.test_floating_assistant frontend.test_continuous_voice_and_axis_ui`: 102 passed. The continuous voice suite also invokes the Node lifecycle tests.
- `git diff --check`: passed (existing line-ending notices only).

Tests use mocks/offline services. No live microphone, browser permission dialog, Prisma transcription, Timbre playback, or real authenticated end-to-end interaction was exercised.

## Live browser acceptance procedure (not yet executed)

1. Sign in. Confirm Banking Information fills the workspace and copilot is closed.
2. Enable the main-page Hands-free switch. Allow microphone/recognition permission when asked. Confirm LISTENING. Rerender/navigate without another start click.
3. Say Hey Vaani. Confirm the panel opens and exactly one greeting plays. Speak only after the greeting.
4. Ask a question and pause for at least 1.1 seconds. Confirm a single audio upload, transcript, answer and speech response. Use Network and the privacy-safe `[Vaani voice]` diagnostics to inspect event IDs.
5. After the answer, remain silent or speak without a wake phrase. Confirm no automatic question recording or greeting.
6. Say Hey Vaani again; repeat the complete cycle with the panel already open. Confirm new event IDs and no duplicate upload.
7. Manually open the panel, then say Hey Vaani. Confirm the same greeting/capture cycle.
8. Close with X during recording and during playback. Confirm capture/playback stops, preference stays on, and another wake phrase reopens the panel.
9. Type and send a message. Confirm normal text behavior and response-mode settings are preserved.
10. Use the explicit microphone to record and stop/send. Confirm wake recognition is paused during recording and resumes after the answer when enabled.
11. Switch hands-free off during standby, pending permission, recording and playback. Confirm microphone resources release and no delayed callback restarts listening. Enable again to retry.
12. Sign out and sign back in as the same customer. Confirm closed panel, Banking Information, and restored preference; use Resume if the browser requires a gesture. Sign in as a different customer and confirm preference isolation.

Also deny microphone permission, test an unsupported speech-recognition browser, hide/restore the tab, replay an answer with native audio controls, and simulate repeated recognition endings. Errors must be visible and terminal until retry; normal no-speech endings should restart with backoff. Confirm no recognition while assistant audio plays.

## Browser limits

Saved preference is not microphone or speech-recognition permission. Automatic restoration attempts the existing permission flow, and may be blocked until a user gesture; use Resume hands-free and browser site settings. Playback can also be blocked by autoplay policy; the response audio controls remain available. Unsupported SpeechRecognition exposes an error and preserves explicit recording/text controls. Listening intentionally suspends in hidden tabs. Browser-default recognition can use the browser provider's service and availability depends on that browser/service. Local storage may be unavailable or cleared, in which case preference cannot survive a new page/session.
