# Phase 2B.1 — Account application approval and provisioning

14 November 2026

The existing account-opening workflow now supports explicit synthetic approval
and creates exactly one actual SQLite account after separate customer confirmation.
An authenticated Streamlit integration test exercises submission, approval,
provisioning, and navigation to the new account in Accounts.

## Existing workflow and approval behavior

The original state machine was `DRAFT → PENDING_CONFIRMATION → SUBMITTED`.
Preparing review validated the application and bound confirmation to a review
digest. Submission required a customer button, made the application immutable,
and recorded audit events. Submission did not create an account, and there was
no approval stage or staff-review role.

The effective lifecycle is now:

| Effective status | Meaning | Account exists from this application? |
| --- | --- | --- |
| DRAFT | Editable application | No |
| PENDING_CONFIRMATION | Reviewed; customer must confirm submission | No |
| SUBMITTED | Submitted; `approval_status=PENDING_APPROVAL` | No |
| APPROVED | Separate synthetic eligibility check passed | No |
| PROVISIONED | Confirmed provisioning committed successfully | Yes, exactly one |

The owner requests the synthetic approval check explicitly. The backend makes
the decision using the existing deterministic eligibility, required-field and
document-presence rules. Customers cannot supply a decision, owner, balance or
status. This is a synthetic policy decision, not staff/bank approval or identity
verification. Existing document verification remains `NOT_VERIFIED`.

## Files inspected

- `services/account_application_service.py`, `services/database.py`,
  `services/seed_data.py`, `services/banking_service.py`.
- `backend/account_application_routes.py`, `backend/customer_routes.py`,
  `backend/api_models.py`, existing authentication/principal architecture and
  `backend/main.py` startup behavior.
- `services/account_application_assistant.py`, `services/agent_tools.py`, relevant
  account routing and status guards in `services/assistant_service.py`.
- `frontend/api_client.py`, `frontend/app.py`, `frontend/pages/account_opening.py`,
  `frontend/components/account_application_chat.py`, conversation navigation and
  existing session-state cleanup.
- Existing account-opening, account-correction, account-listing, authentication,
  assistant and frontend tests; actual SQLite schema and current account/application
  records, inspected without submitting or provisioning user applications.

## Files modified

- `services/database.py`: idempotent additive provisioning schema migration.
- `services/account_application_service.py`: owner-scoped approval/provisioning,
  derived lifecycle status and linked-account responses.
- `services/banking_service.py`: return recorded opening timestamp/application
  metadata alongside the existing account fields.
- `services/account_application_assistant.py`: truthful lifecycle messages in
  English, Hindi and Kannada; finalized applications cannot offer review again.
- `backend/account_application_routes.py`: authenticated approval/provision routes.
- `backend/api_models.py`: strict lifecycle confirmation contract and optional
  account metadata.
- `backend/customer_routes.py`: retain masking and owner scoping while projecting
  optional account metadata; legacy account response fields remain compatible.
- `frontend/api_client.py`: lifecycle API methods with public-reference validation.
- `frontend/pages/account_opening.py`: explicit approval/provisioning controls,
  progress feedback, backend-derived status/success details and Accounts navigation.
- `frontend/app.py`: recorded account opening/application metadata and useful empty
  state; removed fabricated branch/IFSC/transfer-limit/UPI details from account cards.
- `frontend/components/account_application_chat.py`: finalized application cards
  show the backend status and tracker navigation instead of offering submission.
- `backend/test_account_provisioning.py`: 19 new backend tests and shared isolated
  fixture.
- `frontend/test_account_provisioning.py`: 4 new frontend/client tests.
- This report, `phase2b1_git_status.txt`, `phase2b1_migration_verification.json` and
  `phase2b1_*_tests.txt` validation logs.

Seed data, authentication implementations, credentials, existing password hashes,
LLM provider configuration and speech integrations were not changed by this task.

## Database changes

The original application table has a CHECK restricting submission state to its
original three values. The implementation retains that constraint and all rows.
No table rebuild or destructive migration is used.

- Nullable `accounts.opened_at TEXT` records the UTC opening timestamp for new
  accounts. Existing unknown opening dates remain NULL.
- Nullable `accounts.source_application_id INTEGER` references
  `account_applications(application_id)`.
- Partial unique index `idx_accounts_source_application` enforces one account per
  non-null source application. Legacy accounts retain NULL and remain unchanged.
- `account_application_approvals` stores one decision per application using its
  primary/foreign key, `approved_at` and policy version `SYNTHETIC_V1`.

The migration runs through the existing database initializer. It obtains a SQLite
write transaction and checks existing columns before adding them. Repeated calls
are safe. API `status` is derived from the immutable submission state, approval
record and actual linked account; `submission_status` exposes the stored state.
No separate success flag can outlive a rolled-back account insert.

Final read-only inspection of the local database found the additive schema present,
three existing accounts, four existing applications, zero approval records and
zero provisioned accounts. Existing account IDs/types/balances/statuses and
application references/submission states match the initial inspection. Foreign-key
check: zero violations. No user application was approved or provisioned during
testing. See `phase2b1_migration_verification.json`.

## Provisioning, integrity and security

New authenticated endpoints:

- `POST /api/v1/me/account-applications/{application_ref}/approve`
- `POST /api/v1/me/account-applications/{application_ref}/provision`

Both require `{ "confirmed": true, "confirmation_method": "button" }`. Strict
booleans and forbidden extra fields reject forged owner, balance, status and
decision values. Customer identity comes from the existing signed, revocable
session principal. Owner-scoped lookup precedes state transitions; another
customer's application returns not found. Existing session revocation remains
enforced by the authentication dependency.

Approval and provisioning use `BEGIN IMMEDIATE` transactions. Approval persists
the decision and lifecycle/audit events atomically. Provisioning requires a
submitted, approved application and revalidates eligibility/document availability.
It inserts an `ACTIVE` account for the authenticated customer with the application
type, a unique `VS` plus 16-digit identifier, UTC opening timestamp and zero
balance. No deposit or other financial transaction is invented.

Account creation, `PROVISIONED` event, audit record and application update commit
in one transaction. Errors roll all of them back. Existing account-number
uniqueness and the source-application unique index independently prevent duplicates.
Account-number collisions are retried specifically; other database failures are
not swallowed. Repeated submission, approval and provisioning return the persisted
current result without another account or repeated lifecycle events. Concurrent
approval/provisioning requests serialize and return the same account.

Account/status APIs return masked account numbers and expose no internal owner or
account IDs. The existing Accounts and balance endpoints remain owner-scoped;
adding a zero-balance account preserves the customer's existing total balance.

## UI and assistant

Track Applications clearly separates submitted/pending approval, approved, and
provisioned states. The two new buttons are **Request synthetic approval** and
**Confirm & open synthetic account**. Submission, approval and account creation
show loading feedback. Success cards use actual returned account data and offer
**View in Accounts**. Failed requests show errors and retain a retry action.

Accounts cards and directory show recorded opening dates and source application
references. Existing accounts show “Not recorded” for unknown opening dates.
The empty state links to the existing account-opening wizard.

Assistant status replies distinguish all stages in the three supported languages.
Only persisted provisioning allows an account-opened claim. Approval/provisioning
were not added as LLM tools; sensitive actions remain explicit UI/API confirmations.
Existing chat review cards cannot resubmit approved/provisioned applications.

## Tests executed

Use the project virtual environment (`.venv\Scripts\python.exe`).

Backend regression command — **198 passed**:

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_account_provisioning backend.test_account_opening backend.test_account_correction backend.test_auth backend.test_phase2a_security backend.test_customer_routes backend.test_legacy_customer_routes backend.test_phase5_document_intelligence backend.test_assistant_service backend.test_phase3_unified_agent backend.test_phase4_voice_support backend.test_task1b_acceptance backend.test_assistant_reliability backend.test_conversations -q
```

Full frontend command — **211 executed: 208 passed, 1 skipped, 2 failed**:

```powershell
$frontendTestModules = @(rg --files frontend -g 'test_*.py' | ForEach-Object { ($_ -replace '\.py$', '') -replace '[\\/]', '.' })
& .\.venv\Scripts\python.exe -m unittest @frontendTestModules -q
```

Focused regression command — **59 passed**:

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_account_provisioning backend.test_account_correction frontend.test_account_provisioning frontend.test_kyc_chat_upload -q
```

Final frontend workflow check — **4 passed**:

```powershell
.\.venv\Scripts\python.exe -m unittest frontend.test_account_provisioning -q
```

Voice lifecycle — **48 passed**:

```powershell
node --test frontend/test_voice_lifecycle.js
```

The new tests cover the password-authenticated end-to-end workflow, all supported
account types, account/balance listings, repeat submissions/approvals/provisioning,
six concurrent provisioning requests, concurrent approval, the database uniqueness
constraint, identifier collision retry, transaction rollback, insert/audit failure,
unauthenticated/revoked-cookie access, cross-customer access, forged identity and
confirmation values, invalid/missing references, invalid states, document
availability, immutable submitted applications, additive legacy migration,
multilingual assistant status and full orchestrator status replies. Streamlit
tests cover submission through Accounts, failure/retry and stale chat reviews.
All destructive failure scenarios use temporary databases/documents.

Final tracked diff inspected and `git diff --check` passed for the edited files.
The initial working-tree manifest was compared with final hashes: pre-existing
modified/untracked files outside the six intentionally edited existing modified
source files remain identical. No reset, clean, checkout/revert, commit or push
was performed. Full final status is in `phase2b1_git_status.txt`; pre-existing work
and the previous logout fix remain in place.

## Manual testing and remaining limitations

1. Restart the existing FastAPI backend to load the new routes. Its existing
   startup initialization applies the additive migration. Start/reload Streamlit
   using the project's usual launch method. The backend currently listening on
   port 8000 was inspected read-only and still exposes the old route set.
2. Sign in with the configured password for a demo customer.
3. Open **Account Opening Assistant → Open New Account**. Resume the existing draft
   or start one using the existing guided workflow.
4. Complete the required fields and existing synthetic document upload steps.
   Uploaded documents are not identity verification.
5. On **Review & Submit**, prepare review and click **Confirm & Submit Application**.
   Confirm that it is submitted/pending approval and no new account appears yet.
6. Open **Track Applications → Request synthetic approval**. A complete eligible
   application becomes APPROVED; no account exists yet. Missing documents/invalid
   data produce an error.
7. Click **Confirm & open synthetic account**. Confirm PROVISIONED status and
   backend-derived account details.
8. Click **View in Accounts**. Verify the additional account's type, ACTIVE status,
   masked number, opening date and application reference. Existing accounts and
   total balance remain unchanged; the new account starts at zero.
9. Refresh/retry the same application's actions: no duplicate account is created.
   Sign in as another customer and verify the application/account is absent.
10. Ask the assistant for the application status before and after provisioning;
    only the final state confirms that a synthetic account was opened.

The two full-frontend failures are the existing Edge layout tests in
`frontend.test_interrupted_support_composer` and
`frontend.test_task1b_layout_and_sync`. Edge crashes during GPU/cache/permission
startup before layout inspection. This is the same limitation recorded in the
previous logout task; these tests were not changed. Live microphone behavior and
manual browser rendering were not exercised. The real Streamlit/FastAPI test
workflow and voice lifecycle tests passed.

Approval is an explicitly requested synthetic policy check, with no real bank,
government KYC, external staff review, account funding, profile management,
nominee management, freeze or closure implementation. The existing architecture,
primary LLM and speech providers are preserved. Work stops at Phase 2B.1.
