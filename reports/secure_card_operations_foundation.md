# Secure Card Operations Foundation

## Current architecture and rechecked historical findings

Cards are synthetic SQLite records linked to accounts and their customer. Only last
four digits are stored in the card schema; public references already use the
`card_public_refs` mapping (`VSC-` plus 24 random hexadecimal characters).
FastAPI obtains the customer from the authenticated cookie principal. The Streamlit
dashboard reads authenticated self-service APIs. The existing pending-action service
previously supported support-ticket confirmation, while card blocking had a separate
confirmation table and implementation.

| Historical finding | Actual starting state and outcome |
| --- | --- |
| Freeze/unfreeze endpoint existed | Confirmed. Its body was optional and `confirmed` defaulted to true, allowing a body-free request to bypass confirmation. Now a server-issued confirmation and explicit operation/decision are mandatory. |
| Frontend API method was missing | Already fixed before this task. Extended the existing method to require a confirmation ID; added proposal creation. |
| Frontend executed raw card SQL | Already removed before this task. Verified the current dashboard uses APIs; card controls now share a dedicated native component. A regression rejects SQLite imports/direct `UPDATE cards` in the dashboard. |
| Legacy agent used static tokens/hardcoded identity | Already migrated to authenticated principals before this task. Its mutation endpoints are now retired with authenticated HTTP 410 responses, removing the parallel execution route. |
| Confirmation/audit were inconsistent | Confirmed. Card freezing relied on a boolean, blocking used a separate store, and audit details lacked consistent old/new state. Unified with the existing pending-action service and structured audit facts. |
| Agent tools lacked secure card actions | Confirmed. Added a proposal-only tool and card request handling; execution remains outside model-generated tool calls. |

The Groq, Prisma, Timbre and dormant Gemini configuration was preserved. No bank
network, card processor, issuance, replacement, limit-change or international-control
integration was added.

## API and service changes

All active routes require the existing authenticated principal. Client customer IDs
and last-four digits cannot authorize operations. Opaque references resolve through
the authenticated owner's account join. Unknown and foreign references share safe
404 failures.

| Route | Purpose and required body |
| --- | --- |
| `GET /api/v1/me/cards` | Existing owner-scoped card retrieval, including opaque references and masked identifiers. |
| `POST /api/v1/me/cards/{card_ref}/freeze-request` | Prepare freeze/unfreeze: `{"freeze": true}` or `false`. No card state change. |
| `POST /api/v1/me/cards/{card_ref}/freeze` | Confirm or decline: explicit `freeze`, `confirmed` and `confirmation_id`. |
| `POST /api/v1/me/cards/{card_ref}/block-request` | Prepare permanent blocking. No card state change. |
| `POST /api/v1/me/cards/{card_ref}/block` | Confirm or decline: explicit `confirmed` and `confirmation_id`. |
| `POST /api/v1/assistant/confirmations/{confirmation_id}` | Existing confirmation route extended for card actions; requires operation, exact card reference, conversation and originating user turn. |
| `POST /api/agent/request-card-block` and `/confirm-card-block` | Authenticated HTTP 410: retired, with guidance to the supported workflow. |

The legacy numeric/customer-ID mutation functions in `banking_service.py` also fail
closed. There is one card-state update implementation, in `card_operations.py`,
called by trusted pending-action dispatch.

Missing bodies/tokens receive 422; unknown/foreign references receive 404; expired,
used, mismatched or stale confirmations and invalid transitions receive 409. A
permanently blocked card cannot be frozen, unfrozen or reactivated. Active and frozen
cards can be permanently blocked.

Repeated **intents** use fresh confirmations and return `changed: false` when the
target freeze/unfreeze state already holds. These no-ops produce no duplicate audit
or notification. Replaying the **same confirmation** receives 409 and never executes
again. This deliberately preserves strict single-use confirmation semantics.

## Confirmation, concurrency and audit

Card proposals now use the existing `pending_action_service.py` and `pending_actions`
table, including its configured expiry and transaction lifecycle. No independent
card confirmation framework was introduced.

Each proposal binds the authenticated customer and session, opaque card reference,
operation, expected status, state version and expiry. Chat proposals additionally
bind the owner-checked conversation and undeleted originating user turn. Dashboard
proposals use a fixed server-selected dashboard action context. Contexts cannot be
interchanged.

Confirmation validates these bindings under `BEGIN IMMEDIATE`. The card update,
state-version increment, audit event, notification and single-use consumption commit
together. A notification failure rolls everything back. A version check prevents an
old proposal from executing even after a freeze/unfreeze cycle restores the original
status. Concurrent confirmations execute once.

Successful changes record the opaque card reference, operation, previous/new state,
timestamp, authenticated actor, outcome and confirmation reference in the existing
audit log. Events retain `CARD_FROZEN`, `CARD_UNFROZEN` and `CARD_BLOCK_CONFIRMED` names.
Existing security notifications are written in the same transaction. Failed,
declined, expired and no-op operations do not create success audit events.

Free-text block reasons remain accepted in compatibility payloads but are not
persisted or copied into audit, model or notification data. The new controls do not
collect a reason. This avoids recording unneeded free-text PII in security events.

## Database/schema changes

- Add `cards.state_version INTEGER NOT NULL DEFAULT 0`.
- Extend `pending_actions` to accept freeze, unfreeze and block proposals and add a
  server-owned action context. Dashboard proposals can omit conversation/turn fields;
  live support proposals still require them.
- SQLite requires a table-copy migration to change existing CHECK/NOT NULL
  constraints. A savepoint protects the copy/rename; all existing support rows and
  confirmation IDs are preserved, and standard indexes are recreated. Older unbound
  support rows remain retained and expired, matching existing migration behavior.
- Preserve the old `card_action_confirmations` table as historical data. Its tokens
  are no longer executable through an API or legacy service function.

Migration tests verify row preservation, support confirmation after upgrade,
idempotent reinitialization, retention of older unbound rows and rollback after an
injected schema failure. **The workspace database was not migrated or changed.**
The initializer will apply this migration when the updated backend starts.

## Assistant and frontend

`propose_card_operation` is registered in the existing tool architecture. It creates
only a proposal and requires trusted conversation/turn context. Direct execution
tool names are unavailable. Unsolicited model calls cannot prepare or execute card
actions. Natural card mutation requests take a deterministic path before reasoning
calls, including English, Hindi, Kannada and code-mixed requests. Ambiguous requests
ask for the intended owner's card; last-four/type replies select an opaque reference
from the owner's actual list. They never authorize a mutation themselves.

Card-status questions retain the existing owner-scoped read pipeline. The assistant's
card tool exposes only reference, type, masked digits, status and network; cardholder
details, balances, payment fields and internal IDs are excluded. Numeric card numbers
and labeled credentials are redacted at model-history/result and conversation-display
boundaries. All defined public-reference formats remain intact.

Native dashboard controls show Freeze/Unfreeze, Permanent Block and an explicit
Confirm/Cancel panel. Permanence and expiry are explained. Blocked/unavailable cards
disable operations. Actual backend results appear under the affected card. Chat
confirmation buttons submit the exact bound proposal through the existing endpoint.
General acknowledgements such as “yes” do not execute card operations. Logout clears
card proposals, receipts and notices and retains server-side session revocation.

## Files changed

Existing product files:

- `backend/api_models.py`, `backend/customer_routes.py`, `backend/agent_routes.py`
- `services/database.py`, `services/pending_action_service.py`, `services/banking_service.py`
- `services/agent_tools.py`, `services/assistant_service.py`
- `frontend/api_client.py`, `frontend/app.py`, `frontend/components/conversation.py`
- `frontend/session_state.py`, `frontend/security_helpers.py`

New product files:

- `services/card_operations.py`
- `services/card_assistant.py`
- `services/card_privacy.py`
- `frontend/components/card_operations.py`

Tests and tooling:

- Added `backend/test_card_operations.py`, `backend/test_card_assistant.py`,
  `backend/test_card_migration.py`, `frontend/test_card_operations.py`.
- Updated `backend/test_assistant_service.py`, `backend/test_phase2a_security.py`,
  `backend/test_post_demo_refinements.py`, `frontend/test_phase2a_security_ui.py`.
- Added `scratch/run_card_foundation_checks.py` and task-specific baseline/report
  artifacts. The runner isolates older tests' default database access in a disposable
  copy; all operation-specific fixtures use temporary databases and mocked providers.

## Verification

| Check | Result |
| --- | --- |
| Focused card security, assistant, migration, pending-action and native UI tests | 63 passed |
| Updated regression contracts | 2 passed |
| Public-reference privacy regression | Passed for card, application, support, investigation and transaction reference formats |
| Transaction-risk integration after reference fix | 9 passed |
| JavaScript voice lifecycle | 48 passed |
| Full backend suite | 620 passed; zero failures, errors or skips |
| Full frontend suite, including optional browser checks | 214 passed; zero failures, errors or skips |

The full backend runner excludes `test_prisma.py` and `test_timbre.py`, which are
top-level live-provider diagnostic scripts rather than regression test cases. It
does not send their external requests or overwrite their audio artifact.

Full-suite failures found and corrected an offline assistant response-result
variable mismatch and a privacy-filter/public-reference collision. Existing card
status reads were retained, and an old unsupported-card-operation assertion now
verifies the new proposal-without-execution behavior against a real temporary card.

Windows sandbox process creation began failing with execution-account error 1909.
Final checks used the approved execution path with command-local Git ownership
configuration. No global Git configuration or application authentication was changed.

## Preservation and final review

All 209 pre-existing modified/untracked files remain present. The initial database
and all existing KYC file hashes match the baseline. All 36 workspace database-table
fingerprints also match, including row counts and complete row hashes. SQLite
`quick_check` reports `ok`, with zero foreign-key violations.

The incremental diff is recorded in `card_foundation_incremental_diff.txt`; preservation
evidence is in `card_foundation_preservation.json`, and final Git status is in
`card_foundation_git_status.txt`. Prior modified/untracked work remains uncommitted.
Final status: 62 modified tracked files and 197 untracked files, including prior work
and this task's baseline, tests and reports.
Non-card banking functions were compared structurally against the saved baseline;
all 18 were preserved. Changed Python files parse successfully and Git's whitespace
check passes.
No commit, push, reset, clean, revert, deployment, database reset or credential/provider
configuration change was performed.

## Manual verification

To keep manual card operations off the workspace database, start this disposable
backend from the repository root in one PowerShell terminal:

```powershell
@'
import shutil
import tempfile
from pathlib import Path
from services import database
import uvicorn

with tempfile.TemporaryDirectory(prefix="vaanishield-card-demo-") as directory:
    copied_database = Path(directory) / "demo.sqlite3"
    shutil.copy2(database.DB_PATH, copied_database)
    database.DB_PATH = copied_database
    from backend.main import app
    uvicorn.run(app, host="127.0.0.1", port=8001)
'@ | .\.venv\Scripts\python.exe -
```

In a second terminal, point a separate Streamlit instance at that backend:

```powershell
$env:VAANISHIELD_API_BASE='http://127.0.0.1:8001'
.\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.port=8502
```

This changes process-local settings only. Stop both processes after checking the
workflow; the temporary database copy is discarded when the backend stops.

1. Use an isolated demo database copy for manual operations, then start the updated
   backend so its initializer applies the tested schema upgrade.
2. Sign in with an existing password-authenticated demo account. Open Banking
   Information → Cards and inspect the masked identifiers and statuses.
3. Request Freeze for an active card. Verify the status stays ACTIVE until Confirm.
   Cancel once, then prepare again and confirm. Verify FROZEN and the security alert.
4. Request and confirm Unfreeze. Verify ACTIVE. Fresh repeated requests for an already
   satisfied state should report `changed: false` without additional success events.
5. Request Permanent Block. Verify the permanence warning, cancel once, then prepare
   and confirm. Verify BLOCKED and disabled controls. An API unfreeze proposal must
   return 409.
6. Ask Vaani “Freeze my card” or “Block my card permanently.” Choose the intended card
   if asked. Verify the proposal alone changes nothing; use its exact Confirm button.
7. Try a foreign reference, wrong card/operation/context, expired token and reused
   token. Verify rejection and no card-success audit. Log out, sign in again and verify
   that an old-session confirmation is rejected.

Reproducible isolated regression commands:

```powershell
.\.venv\Scripts\python.exe scratch/run_card_foundation_checks.py backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe scratch/run_card_foundation_checks.py frontend
node --test frontend/test_voice_lifecycle.js
```

## Remaining limitations

Operations change synthetic local card state only. Live bank/processor connectivity
is absent. Voice requests are supported; execution uses explicit confirmation UI/API
decisions, and a bare spoken acknowledgement is insufficient. Free-text block reasons
are not persisted. Card issuance, replacement, limits and international controls are
outside this milestone. Existing test/deprecation warnings remain in the logs.

Stop here for review of Secure Card Operations Foundation.
