# VaaniShield logout session-state fix

Date: 14 November 2026

Logout and subsequent password login pass through the real Streamlit application
and an isolated FastAPI backend, with automatic wake listening enabled or disabled.
No StreamlitWidgetAlreadyInstantiatedError occurs in these tests.

## Root cause and widget audit

The sidebar preferences popover constructs the `wake_word_auto_enabled` toggle
before the profile popover handles its Sign out button. Popover content executes
even when the popover is closed. The original inline button handler called
`sign_out()` after this widget was instantiated, and its assignment of `True`
violated Streamlit's widget-state lifecycle. Even assigning the existing value is
forbidden at this point.

`wake_word_auto_enabled` is the directly widget-backed value assigned by the
original sign-out cleanup. The investigation values reset by its helper use
underscore names; the actual investigation widgets use separate hyphenated keys.
Logout does not assign the language or response-mode selector keys. Conversation
cleanup also deletes dynamically named KYC/chat/voice state.

## Exact fix

- The Sign out button uses `on_click=on_sign_out`, so revocation and local cleanup
  execute before the next script run constructs widgets.
- The callback calls the existing authenticated `DELETE /api/v1/auth/demo/session`
  using the current API client before closing and replacing it. A failed API call
  displays a retry error and retains the client for another revocation attempt;
  it does not report success.
- Local `sign_out()` schedules the automatic wake preference reset with
  `_reset_wake_preference`. Initialization applies its existing `True` default
  before constructing widgets. This also protects existing session-expiry paths
  that call `sign_out()` after sidebar rendering.
- Cleanup clears identity, validation time, conversation/history/audio caches,
  assistant history, pending attachments and card confirmations, voice scope and
  runtime state, and cached login inputs. The login password stays empty after
  logout instead of being repopulated from the demo environment default.
- The automatic rerun reaches the existing login screen and shows a one-time
  successful sign-out message. Subsequent password login obtains a fresh voice
  scope and restores automatic wake listening. Voice and assistant implementations
  and language/response preferences are preserved.

## Files changed for this task

- `frontend/app.py`: callback wiring and logout success/retry feedback.
- `frontend/session_state.py`: callback, deferred widget reset and local cleanup.
- `frontend/test_sign_out.py`: new real-app/isolated-backend integration tests.
- `frontend/test_session_state.py`: repeated local cleanup and deferred reset test.
- `backend/test_phase2a_security.py`: extended existing revocation test with repeated
  logout and subsequent password login while verifying old-cookie rejection.
- This report and four `reports/logout_*_tests.txt` test logs.

## Validation

Commands use `.venv/Scripts/python.exe`; the system Python lacks FastAPI.

- Focused frontend: `python -m unittest frontend.test_session_state frontend.test_sign_out frontend.test_api_client frontend.test_dashboard_imports frontend.test_assistant_submission frontend.test_phase3_voice_bridge frontend.test_language_sync frontend.test_continuous_voice_and_axis_ui frontend.components.test_floating_assistant frontend.components.test_conversation -q`
  — 105 tests passed. See `logout_targeted_tests.txt`.
- Backend: `python -m unittest backend.test_auth backend.test_phase2a_security -q`
  — 18 tests passed. See `logout_backend_auth_tests.txt`.
- Voice: `node --test frontend/test_voice_lifecycle.js`
  — 48 tests passed. See `logout_voice_tests.txt`.
- Full frontend: all `frontend/**/test_*.py` modules passed as dotted module names
  to `python -m unittest ... -q` — 207 tests: 204 passed, 1 skipped, 2 failed.
  See `logout_frontend_tests.txt`.
- Final tracked diff inspected; `git diff --check` passes for the edited tracked
  frontend files. Existing modified and untracked files were preserved. No commit,
  push, reset, clean or revert was performed.

The integration coverage includes password login, both wake preference values,
logout cleanup, login-screen return, repeated logout/login cycles, old-cookie
replay rejection, API failure and retry, and a dashboard 401 after widget creation.
Backend tests confirm revoked cookies fail across protected endpoints even after
a fresh successful password login. Tests use temporary databases and test-only
credentials; existing authentication code, database credentials and password
hashes were not changed by this task.

## Remaining limitations

The full suite's two failures are the existing headless Edge layout checks in
`test_task1b_layout_and_sync.py` and `test_interrupted_support_composer.py`. Edge
exits before assertions can inspect layout, reporting GPU-process startup,
persistent-cache access and permission errors. Those tests were not changed.
Live browser microphone behavior was not manually exercised; the existing voice
lifecycle and Python assistant/voice regression tests passed.
