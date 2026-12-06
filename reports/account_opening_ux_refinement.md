# Account opening UX refinement

## Findings and fixes

The blank account choices had real labels and distinct keys. The floating dock's
CSS forced every paragraph/span to white with `!important`, including the text
inside native white secondary buttons. The fix scopes explicit dark purple text
to the choice buttons **and their descendants**, with white backgrounds, focus
outlines and 44px minimum targets. Native wrapping controls replace three cramped
columns. Choices are Savings Account, Salary Account, Current Account, in that
order; each submits its existing account selection through the current conversation.

Readiness previously counted four workflow screens, including review preparation,
rather than applicable policy requirements. Review placed ten large sections before
two overlapping checklists. Backend readiness now projects the existing policy
items and validation errors into required/completed, optional, recommended,
not-applicable and confirmation-stage groups. Its percentage is completed required
checks divided by applicable required checks; validating a supplied optional nominee
pair is conditional. Empty optional nominee details remain optional. Consent that
policy requires only at final confirmation is shown separately. Locally validated
synthetic documents remain distinct from pending external verification.

Review now puts readiness and actionable blockers first. Each issue opens its actual
document category or a focused form for personal details, nominee, consent, funding,
product details, Form 60 or synthetic mobile OTP. Saving returns to review through
the existing authenticated update API. Details remain available in compact expanders;
Edit application and KYC navigation remain available at the end. The existing review
digest, backend validation and explicit Confirm & Submit gate remain in force.

The exact requested nominee explanation is displayed. No relationship is inferred.
Even the existing Fill Demo action now preserves a partially supplied nominee rather
than pairing that name with an invented spouse relationship.

The assistant's readiness check also assumed the default Aadhaar/PAN document list.
It now follows the actual selected OVD/tax policy, including Passport and Form 60,
and explains policy blockers without asking for documents that are already saved.
Existing owner/category checks and reuse behavior remain enforced.

The floating assistant has one conversation scroll owner, improved wrapping and
message spacing, smaller collapsed history allocation and descriptive history tooltips.
The sticky composer, voice controls and multilingual paths remain intact. Changes
retain the purple palette and existing application structure.

## Files inspected and changed

Product changes:

- `frontend/assets/styles.css`: button descendant contrast, wrapping, scroll ownership and message spacing.
- `frontend/pages/assistant.py`: full choice labels, correct order and wrapping controls.
- `frontend/components/floating_assistant.py`: compact history and descriptive tooltips.
- `frontend/pages/account_opening.py`: readiness, targeted correction forms, expandable review, unchanged explicit submission APIs, safe demo nominee handling.
- `services/onboarding_policy.py`: policy-derived readiness projection and exact nominee explanation.
- `services/account_application_service.py`: publish readiness and derive progress percentage from it.
- `services/account_application_assistant.py`: policy-aware review eligibility and blocker navigation/explanations.

Tests and tooling:

- Added `backend/test_account_readiness.py`, `frontend/test_account_ux_refinement.py`, `frontend/test_account_choice_layout.py`.
- Updated `frontend/test_account_opening_enhancement.py` and `frontend/test_account_onboarding_lifecycle.py` for all three choices and the revised review layout.
- Added `frontend/browser_test_support.py`; updated `frontend/test_task1b_layout_and_sync.py`, `frontend/test_interrupted_support_composer.py` and `frontend/test_demo_processing_readability.py` to use isolated temporary Edge profiles and headless GPU flags. These flags apply only to local test HTML, not application runtime.
- Added `scratch/run_account_ux_checks.py` to isolate legacy regression defaults in a disposable database copy and document directory.

Also inspected `frontend/app.py`, session state, navigation, API client, conversation,
account chat, voice/composer components, KYC validation, authenticated account routes
and existing onboarding/provisioning/authentication tests. Provider/authentication
configuration was not changed.

## Verification

| Check | Result |
| --- | --- |
| Focused lifecycle, account enhancement and UX tests | 50 passed |
| Additional policy/OVD, focused correction and explicit-submission tests | 11 passed |
| Edge computed-style, responsive layout and sticky composer tests | 7 passed |
| JavaScript voice lifecycle | 48 passed |
| Full backend regression suite | 593 passed, zero failures/errors/skips |
| Full frontend regression suite | 207 passed, zero failures/errors/skips; optional browser check enabled |
| Optional processing/speaking/error/retry/idle browser check | Passed after moving to the shared isolated Edge launcher |
| Actual Streamlit startup | Health HTTP 200 (`ok`) and root HTTP 200 on 127.0.0.1:8765; spawned server stopped |
| Syntax / diff review | Changed Python parsed; incremental diff reviewed; Git whitespace check passed |

The real Streamlit AppTest flows exercise all three choices, the same conversation,
owner/category reuse and missing-document handling via existing backend regressions,
nominee correction/removal, strict consent, targeted KYC navigation, preserving Current
Account during edits, and prepare-review then explicit submission. No approval or
provisioning occurs as a consequence of these actions. Existing backend and frontend
regressions cover multilingual, speech, wake-word, authentication and authorization.

Edge computed-style checks confirm label text is `rgb(53, 32, 94)` on white, all
choices wrap inside the dock, and only the outer conversation wrapper scrolls.
Existing composer geometry checks pass at desktop and narrow viewport sizes.
These are local HTML probes using the real stylesheet; authenticated application
interactions are exercised with Streamlit AppTest and actual FastAPI test clients.

Commands:

```powershell
.\.venv\Scripts\python.exe scratch/run_account_ux_checks.py backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe scratch/run_account_ux_checks.py frontend
node --test frontend/test_voice_lifecycle.js
.\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.headless=true --server.address=127.0.0.1 --server.port=8765 --browser.gatherUsageStats=false
```

The backend suite excludes `backend/test_prisma.py` and `backend/test_timbre.py`:
these are top-level live-provider diagnostic scripts, not regression test cases.
They would send real external requests and the latter writes an audio artifact.

Logs and evidence are in `reports/account_ux_*`, including startup JSON, computed
styles, incremental diff, full suite logs, preservation findings and final Git status.

## Preservation and remaining limitations

**The initial full backend run exposed a preservation defect in older tests.**
`backend/test_phase4_voice_support.py` initializes and writes through the default
workspace database; `backend/test_post_demo_refinements.py` also writes sign-in audit
data and exercises card controls there. The workspace database hash changed during
that initial run. Tests created support/conversation/draft/notification records and
exercised notification read state and card freeze/unfreeze. No cleanup or rollback of
workspace records was attempted. An exact original row-level comparison is unavailable
because the initial database baseline recorded its hash, not a full database backup.

Subsequent full runs use a disposable database copy and temporary document root.
The workspace database hash remained stable throughout those isolated reruns.
Read-only checks report SQLite `quick_check` as `ok` and zero foreign-key violations.
Existing account applications and their last audit event predate this task; all
existing KYC file hashes match the initial baseline. The final account data contains
three customers, three accounts, five applications and eleven application-document
associations, with no approval records.

All 172 pre-existing modified/untracked files remain present. Only the explicitly
listed source/test files changed relative to their saved task baseline. The final
Git status is captured in `account_ux_git_status.txt`: 61 modified tracked files and
148 untracked files, including the earlier work and this milestone's tests/reports.
The tree remains uncommitted. No commit, push, reset, clean,
revert, deployment, database regeneration or credential/configuration edit was performed.

Live Groq/Prisma/Timbre/Gemini calls and government verification were not exercised.
External verification remains disconnected and clearly labeled synthetic. Streamlit
emits existing component deprecation/bare-mode warnings during tests.

This milestone stops here for review.
