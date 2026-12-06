# Lost/Stolen Card Reporting and Replacement Workflows

Implemented Card Management Task 2 on the existing uncommitted working tree. No
issuance, limits, international controls or unrelated feature was started.

## 1. Architecture inspected

Read `reports/secure_card_operations_foundation.md` and inspected the actual card,
banking, assistant, pending-action, database, API, notification and frontend code
listed in the request, plus existing card/authentication/support tests and schema.
Cards belong to accounts, which belong to customers. Public card references use
the existing `card_public_refs` mapping. Authentication supplies the customer and
session; client-supplied customer IDs never establish ownership.

The existing `pending_actions` service already provides session/card/context
binding, expiry, single use and atomic confirmation. This implementation extends
that service instead of introducing another confirmation store. The existing
permanent-block implementation, audit table and notifications table are reused.
Groq, Prisma, Timbre and dormant Gemini settings are unchanged.

## 2. Incident design

Supported categories are LOST, STOLEN, DAMAGED and EXPIRED. No unsupported OTHER
category was added. An incident has an opaque `CIR-` reference, owner, opaque card
reference, category, timestamp, REPORTED status and confirmation/operation linkage.

LOST/STOLEN first prepares the existing permanent-block confirmation, with an
explicit permanence warning. Confirmation blocks the card and records the incident,
audits, notifications and consumed token in one transaction. Failures roll back the
whole operation. ACTIVE, FROZEN and EXPIRED cards are handled; the EXPIRED block
exception applies only to a confirmed LOST/STOLEN incident. Generic card operations
retain their existing eligibility rules.

Already BLOCKED cards use an explicit report-only confirmation. No duplicate card
mutation or block-success audit is created. Repeated reports of the same category
return the original incident reference without duplicate incident events or alerts.
When available, an earlier block operation is linked.

DAMAGED reporting does not block the card. The assistant explains that an existing
temporary-freeze action can be used separately. EXPIRED reporting/replacement must
match the backend status or actual expiry date, rather than a user assertion.

## 3. Replacement design

Owner-scoped requests use opaque `CRR-` references and start as DRAFT. LOST/STOLEN
requires a matching confirmed incident and a BLOCKED original card. DAMAGED is
eligible for ACTIVE/FROZEN cards; EXPIRED requires backend expiry evidence. The API
can create an eligible DAMAGED/EXPIRED draft directly; the conversational path first
offers incident confirmation. Neither path submits a replacement automatically.

The inspected customer schema has no address fields. A complete address from the
owner's submitted, noncancelled account application can be offered as
`CUSTOMER_SUBMITTED_APPLICATION`; it is explicitly a customer declaration, not a
government-verified address. Foreign or draft applications are not used. Otherwise
the customer supplies an address through the private native form or structured
assistant input. Address updates do not alter the customer profile or KYC records.

Submission requires both explicit address confirmation and final action
confirmation. The proposal binds request version, address digest, card version and
card status. Address correction invalidates old review details and resets consent.
The backend enforces these checks independently of the UI checkbox.

One active request per card is enforced by a partial unique index and serialized
transactions. Repeating the same owner/idempotency UUID for the same card/reason
returns the same request; using that key for a different card/reason or creating a
second active request with a different key returns 409. Replaying a consumed
confirmation also returns 409.

## 4. State machine and migration status

| Action | Allowed source | Result |
| --- | --- | --- |
| Prepare submission review | DRAFT | PENDING_CONFIRMATION |
| Confirm submission and address | PENDING_CONFIRMATION | REQUESTED |
| Decline submission review | PENDING_CONFIRMATION | DRAFT |
| Synthetic approval | REQUESTED | APPROVED |
| Simulated dispatch | APPROVED | DISPATCHED |
| Simulated delivery | DISPATCHED | DELIVERED |
| Reject | REQUESTED, APPROVED | REJECTED |
| Cancel | DRAFT, PENDING_CONFIRMATION, REQUESTED, APPROVED | CANCELLED |

Lifecycle actions require separate explicit confirmations. DELIVERED, REJECTED and
CANCELLED are terminal. No card is generated, inserted, activated or reactivated.
The original lost/stolen card must remain BLOCKED. Approval/dispatch/delivery are
explicitly labeled synthetic/simulated in API and UI; there is no courier connection
or real postal tracking.

The existing initializer now creates `card_incidents`, `card_replacement_requests`,
`card_replacement_events` and `card_workflow_contexts`, with constraints/indexes and
entity foreign keys. Owner keys follow the existing service-scoping convention:
the legacy partial customer-key unique index cannot be a SQLite FK parent.

The pending-actions CHECK migration preserves existing rows, JSON and
`action_context`. Migration preservation and repeated initialization were tested in
temporary databases. **The actual workspace database was not migrated or reset.**
The schema upgrade will run when the updated backend starts against the selected
database; manual steps below select a disposable copy.

## 5. APIs

All new routes require the existing authenticated principal. Prefix: `/api/v1/me`.

| Method | Route | Behavior |
| --- | --- | --- |
| POST | `/cards/{card_ref}/incidents` | Prepare incident confirmation; no report success yet |
| GET | `/card-incidents` | Owner incident history; optional card filter |
| POST | `/cards/{card_ref}/workflow-confirmations` | Confirm or decline exact proposal |
| POST | `/cards/{card_ref}/replacements` | Create/idempotently retrieve DRAFT; HTTP 201 |
| GET | `/card-replacements` | Owner requests; optional card filter |
| GET | `/card-replacements/{replacement_ref}` | Current backend status and event timeline |
| PATCH | `/card-replacements/{replacement_ref}/delivery-address` | Update an editable private address |
| POST | `/card-replacements/{replacement_ref}/prepare` | Prepare review or lifecycle confirmation |
| POST | `/card-replacements/{replacement_ref}/cancel-request` | Prepare cancellation; does not cancel immediately |
| POST | `/card-replacements/{replacement_ref}/confirm` | Confirm with exact replacement binding |

The existing assistant confirmation endpoint accepts the additional action types
and explicit address decision. Request models use Pydantic validation. Confirmation
responses reuse the existing response contract; other responses use explicit safe
owner projections. Unknown/foreign references have the same safe 404 behavior.

## 6. Assistant integration

Deterministic handling recognizes incident, replacement and tracking requests in
English, Hindi, Kannada and supported code-mixed phrases. Multiple cards require
selection from the authenticated masked card list. Last four digits select only
within that list and never establish authorization.

Workflow context persists by owner/session/conversation and stores only intent,
stage and opaque references. Interrupted conversations can resume beyond the recent
four-turn window and reopen an unexpired exact pending proposal. Explicit support
ticket requests continue to use the existing support workflow.

New internal tools read safe statuses, save drafts or prepare proposals. They are
outside the reasoning model's existing tool catalog and cannot execute block,
approval, dispatch or delivery. The trusted deterministic path supplies conversation
context. Native UI/API confirmation remains mandatory. A bare spoken yes cannot
execute a card operation. Existing speech adapters and response behavior are reused.

Delivery addresses are omitted from tool results/model context and chat persistence;
the structured address handler stores them privately before redaction. Opaque CIR/CRR
references survive credential redaction. Tracking uses backend states and event
timestamps, with no invented delivery dates.

## 7. Frontend

The existing Cards area now includes incident/replacement controls, reason selection,
incident history, private address entry/correction, final review, confirmation panels,
request summaries and an event timeline. Synthetic lifecycle controls are grouped in
an explicitly labeled demo expander and each requires confirmation. Chat offers a
replacement only after an incident succeeds and embeds the same private review UI.

Loading spinners, safe backend errors and outcome notices support each action.
Workflow drafts/notices in Streamlit state clear on sign-out. The assistant dock's
white text rule previously made white native workflow buttons unreadable; narrowly
scoped button/descendant colors now preserve contrast. Edge computed-style checks
passed at 1440px and 390px widths. No frontend redesign was performed.

## 8. Security, audits and notifications

Ownership checks join the authenticated customer to card/account records. Session
revocation is checked by both APIs and card services. Confirmations retain exact
session/card/operation/origin/expiry binding and add request-version/address-digest
binding. SQL values are parameterized. Concurrent submissions are serialized and
constrained in the database.

Audit history includes proposed/confirmed incident blocking, successful reports,
draft/review/address-change events, requested/confirmed replacements and every
lifecycle transition. Events include actor, opaque reference, timestamp, previous
and new state, outcome and confirmation reference where applicable. A proposal is
marked proposed, never successful. Failed operations do not leave success events.

Existing security notifications are reused through a transaction-aware helper.
Notification failure rolls back the operation. Audits/alerts contain no private
delivery address or card credentials. Neither new tables nor responses contain full
card numbers, PINs or CVVs.

## 9. Files changed for this task

Existing files extended:

- `backend/api_models.py`, `backend/main.py`
- `services/card_operations.py`, `services/card_assistant.py`, `services/card_privacy.py`
- `services/pending_action_service.py`, `services/database.py`
- `services/agent_tools.py`, `services/notification_service.py`
- `frontend/api_client.py`, `frontend/app.py`, `frontend/session_state.py`
- `frontend/components/card_operations.py`, `frontend/components/conversation.py`
- `frontend/assets/styles.css`

New implementation and tests:

- `services/card_workflows.py`, `services/card_workflow_assistant.py`
- `backend/card_workflow_routes.py`
- `backend/test_card_replacements.py`, `backend/test_card_workflow_assistant.py`
- `backend/test_card_workflow_migration.py`
- `frontend/components/card_workflows.py`
- `frontend/test_card_replacements.py`, `frontend/test_card_workflow_layout.py`

Task-specific isolated runner, startup and preservation scripts are in `scratch/`.
Baseline snapshots and verification artifacts were added without deleting or
replacing preexisting files. The task-only diff is
`reports/card_replacement_incremental_diff.txt`.

## 10. Focused tests

`reports/card_replacement_focused_tests.txt`: **61 passed**, zero failures/errors.
This includes new service, assistant, migration and AppTest cases plus existing
card-operation and support-confirmation regression cases.

Coverage includes all four incident/replacement reasons, ambiguity, owner/foreign/
unknown references, frozen/blocked/expired cards, failed operations and notification
rollback, duplicate incidents, missing/corrected addresses, explicit address and
submission decisions, stale/replayed/retargeted proposals, UUID idempotency,
concurrent same/different keys, audit/alert privacy, revoked sessions, interruption/
resume, multilingual/voice turns and absence of direct model mutation. A literal
8-state by 6-operation matrix exercises every allowed and forbidden lifecycle
combination, including terminal-state rejection. Native UI tests exercise block,
address correction/submission, cancellation, chat replacement and synthetic progress.

## 11. Full regressions

| Check | Final result | Evidence |
| --- | --- | --- |
| Backend | **651 passed**, 0 failed, 0 errors, 0 skipped | `reports/card_replacement_backend_tests.txt` |
| Frontend, including browser checks | **220 passed**, 0 failed, 0 errors, 0 skipped | `reports/card_replacement_frontend_tests.txt` |
| JavaScript voice lifecycle | **48 passed**, 0 failed | `reports/card_replacement_voice_tests.txt` |
| Dock button contrast | Desktop/mobile passed | `reports/card_replacement_button_contrast.json` |

The runner isolates older default-path tests with a disposable database copy and
temporary KYC root before initializing/loading tests. Two standalone live-provider
diagnostics, `backend/test_prisma.py` and `backend/test_timbre.py`, are excluded;
they are not unit-test suites. Existing speech integration suites do run. Live
provider calls were not needed. Existing deprecation/bare-Streamlit-context warnings
remain visible in test logs.

Reproduce from the repository root:

```powershell
.\.venv\Scripts\python.exe scratch/run_card_replacement_checks.py backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe scratch/run_card_replacement_checks.py frontend
node --test frontend/test_voice_lifecycle.js
.\.venv\Scripts\python.exe scratch/check_card_replacement_startup.py
.\.venv\Scripts\python.exe scratch/verify_card_replacement_preservation.py
```

## 12. Actual Streamlit startup

Started the real `frontend/app.py` with Streamlit on local port 18765 in a hidden
child process. `/_stcore/health` returned HTTP 200 with `ok`; `/` returned HTTP 200
and the Streamlit page. The child was then terminated. Evidence:
`reports/card_replacement_streamlit_startup.json` and `.txt`. This is a real startup
smoke check; authenticated interaction is covered by isolated AppTest/FastAPI tests,
not a claim of a manually completed live browser session.

## 13. Remaining limitations

All operations are synthetic local workflows. Approval controls are explicit demo
actions, not a bank staff authorization system. Dispatch/delivery are simulated;
there is no issuance, activation, courier integration or delivery promise. The
address source is customer-submitted and always requires review. Structured chat
address labels and much explanatory UI text remain English; multilingual intent,
response-language routing and existing voice behavior are preserved. Live provider
end-to-end calls and manual bank/courier operations were not tested. No known failing
automated checks remain.

## 14. Manual verification on an isolated database copy

From the repository root, start this disposable backend in PowerShell. It copies
the database, directs KYC writes to a temporary location, then starts the updated
initializer against that copy only. It does not reset or reseed customer data.

```powershell
@'
import shutil
import tempfile
from pathlib import Path
from services import database, seed_data, account_application_service
import uvicorn

with tempfile.TemporaryDirectory(prefix="vaanishield-replacement-demo-") as directory:
    copied_database = Path(directory) / "demo.sqlite3"
    shutil.copy2(database.DB_PATH, copied_database)
    database.DB_PATH = copied_database
    seed_data.DB_PATH = copied_database
    account_application_service.DOCUMENT_ROOT = Path(directory) / "documents"
    from backend.main import app
    uvicorn.run(app, host="127.0.0.1", port=8001)
'@ | .\.venv\Scripts\python.exe -
```

In a second terminal:

```powershell
$env:VAANISHIELD_API_BASE='http://127.0.0.1:8001'
.\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.port=8502
```

1. Sign in using an existing password-authenticated demo account. Open Banking
   Information / Cards and inspect masked identifiers and statuses.
2. Report LOST/STOLEN on an ACTIVE/FROZEN card. Cancel once and verify no successful
   incident or block. Prepare again and explicitly confirm; verify BLOCKED, CIR
   reference, history and notifications. Repeat and verify no duplicate mutation.
3. Start a replacement draft. Review the offered customer-submitted address or enter
   a synthetic address in the private form. Correct it once. Prepare review; verify
   submission is disabled until the address checkbox is selected. Confirm and verify
   REQUESTED with a CRR reference. The original card remains BLOCKED.
4. Use the labeled synthetic controls to prepare/confirm approval, simulated dispatch
   and delivery, observing the backend timeline. Verify terminal requests cannot
   progress and no card is issued/activated. On another request, prepare/confirm
   cancellation or rejection and verify it cannot subsequently progress.
5. On a separate ACTIVE/FROZEN card, report DAMAGED and confirm; verify the card is
   not automatically blocked. An EXPIRED request against a future-expiry ACTIVE
   card must fail. Use an existing expired test record for the valid expiry case.
6. Ask Vaani to report a lost card, choose a card if asked, interrupt with another
   question, then say "Resume my replacement". Confirm the actual proposal, use the
   private address review, and ask "Track my replacement card". Repeat supported
   Hindi/Kannada/code-mixed or voice input; verify execution still needs confirmation.
7. Sign out and sign in again. Verify old-session confirmations are unusable and
   owner history is retrieved under the new authenticated session. Stop both servers;
   the temporary database is discarded.

## 15. Final diff, Git status and preservation

Reviewed the task-only diff and final Git diff. `git diff --check` and Python AST
checks passed. All **259 preexisting modified/untracked files** remain present;
only the 15 intended existing source files listed above changed, with no unrelated
baseline changes. The actual database and all KYC files (**14 private files**) have
identical hashes. All **36 table counts/content fingerprints** match the baseline;
database quick-check is `ok` and foreign-key violations are zero. Existing password
hashes and provider/credential configuration are unchanged.

Final Git status contains **63 modified tracked files and 249 untracked files**,
including the preexisting work and task verification artifacts.
Full final status: `reports/card_replacement_git_status.txt`. Machine-readable
preservation results: `reports/card_replacement_preservation.json`. Git remains
dirty with the user's prior work and this task's additions; nothing was staged,
committed, pushed, reset, cleaned, reverted, broadly checked out or deployed.

Stopped after Card Management Task 2.
