# Conversational account opening and KYC validation enhancement

## Root cause established before editing

Read-only inspection of the actual database found the active salary-account draft
had all three categories persisted and recognized as uploaded: `AADHAAR_DEMO`,
`PAN_DEMO` and `ADDRESS_PROOF_DEMO`. Its backend `missing_documents` list was empty.
The only validation error was `NOMINEE_INCOMPLETE`: a nominee name was present and
the relationship was absent. Address proof is optional for salary accounts under
the existing demo rules; current accounts require all three categories.

`_render_review_and_submit()` displayed a generic instruction to complete fields
and upload KYC documents whenever any validation failed. That message incorrectly
suggested missing documents in this case. The summary also concatenated labels
and values inside adjacent HTML spans instead of using actual label/value rows.
The original upload/review categories and persisted application links matched;
there was no evidence of an upload-persistence failure in the reported draft.

The fix preserves the nominee-pair validation, names the missing relationship
precisely, and renders document issues separately. It does not suppress the error
or silently clear a supplied nominee name.

## Files inspected and changed

Inspected the account application service/routes, database schema/initializer,
seed data, API contracts, account tools and assistant routing, local/remote paths
in `document_processing_service.py`, frontend API client, app, account-opening
page, chat components and existing provisioning/conversational tests. Inspected
actual document metadata and owner/application/category links without changing
user records. The general document service can use remote image OCR, so KYC
validation explicitly bypasses that path.

Application changes:

- `services/kyc_document_validation.py` — new local content/category validator,
  synthetic fixture schema/generator and authorized-verification adapter interface.
- `services/account_application_service.py` — consistent document assessment,
  integrity and ownership checks, owner-only reuse and missing-field prefill.
- `services/account_application_assistant.py` — precise prompts, nominee-pair
  completion, conflict handling, resume navigation, document reuse feedback and
  identity-identifier history redaction.
- `backend/account_application_routes.py` — authenticated
  `POST /{application_ref}/reuse-documents` action under the existing route prefix.
- `frontend/api_client.py` — validated public-reference reuse request.
- `frontend/components/account_application_chat.py` — refresh cached checklists,
  missing-document inline uploader and upload progress.
- `frontend/pages/account_opening.py` — precise validation, grouped native
  label/value review rows, canonical document status cards and reuse control.
- `frontend/pages/assistant.py` — compact account-type choices, backend-derived
  progress, missing-document uploads and ready-draft review navigation.

Tests/fixtures:

- New `backend/kyc_test_fixtures.py`.
- New `backend/test_account_opening_enhancement.py`.
- New `frontend/test_account_opening_enhancement.py`.
- Updated valid-document fixtures in `backend/test_account_opening.py`,
  `backend/test_account_correction.py`, `backend/test_account_provisioning.py`,
  `backend/test_phase3_unified_agent.py` and `frontend/test_kyc_chat_upload.py`.

Existing positive tests used truncated PDF/image headers accepted by the previous
magic-byte-only check. Positive fixtures now use complete, explicitly synthetic
documents. Invalid-header and other rejection tests remain negative tests.

`services/database.py`, `services/seed_data.py`, `backend/api_models.py`,
`services/assistant_service.py`, `services/agent_tools.py`, `frontend/app.py`, CSS,
authentication implementations and all provider configuration remain unchanged
by this enhancement. No dependency was installed or added; Pillow and pypdf were
already used by the document-processing architecture.

## Document validation and privacy

All uploads retain the existing 2 MB PDF/PNG/JPEG limit and MIME/signature checks.
Local processing additionally validates readable PDF structure, page bounds,
encryption and active-content restrictions, or complete image structure and pixel
bounds. A PDF header alone no longer qualifies.

Synthetic workflow documents use the explicit schema
`vaanishield.synthetic.kyc.v1`, with `synthetic: true`, the exact canonical
`document_type` and `holder_name`. The diagnostic PDF is conspicuously labelled
SYNTHETIC WORKFLOW TEST DATA and NOT AN IDENTITY DOCUMENT. PNG/JPEG test fixtures
carry the same declared schema as local metadata. These are not government-card
replicas and contain no logos or generated government credentials.

- Aadhaar: exact category, safe content, matching test holder and any supplied
  birth-date/identifier format checks. No government or biometric verification.
- PAN: exact category and holder consistency; any supplied PAN identifier must
  match five uppercase letters, four digits and one uppercase letter.
- Address proof: supported synthetic declaration, utility-bill or bank-statement
  category; street, city, state and PIN presence/format; comparison with populated
  application address fields. Conflicts require customer correction.
- Unicode name normalization preserves Indic vowel/combining marks so distinct
  Hindi/Kannada names are not made equal by stripping meaningful characters.

Document APIs expose sanitized validation status/reasons and masked identifiers.
Raw document content and extracted personal fields never enter a KYC tool/model
prompt. KYC does not invoke Groq, Gemini or remote OCR. Pasted identity identifiers
are handled locally and redacted from later model history.

Uploaded, locally format validated, rejected and pending authorized verification
are distinct states. Synthetic-schema validation is eligible for this demo and
remains `NOT_VERIFIED`. Recognizable real PDF content remains
`PENDING_VERIFICATION` and cannot satisfy submission requirements. Real image OCR
and authorized identity verification are not implemented. The server-only
`AuthorizedVerificationAdapter` is an integration interface, not a configured
verification service. No path introduced here claims government verification.

## Persistence, ownership and reuse

The existing `account_application_documents` records remain canonical. Review,
document listing, submission, approval and provisioning use the same category and
eligibility assessment. File size and SHA-256 integrity are checked. Uploaded
status and validation readiness come from the same assessment, including clear
unavailable status if a stored file cannot be read.

Lookups check both application ID and authenticated customer key. Reuse also
joins the source application owner with the document owner, locally revalidates
the file against the target application, and copies only eligible missing slots.
Existing target slots are not overwritten. Independent random storage IDs ensure
removing one application's copy cannot delete another application's document.

Reuse is transactional; metadata/audit failure rolls back copied records and
removes new files. Such failures propagate instead of being mistaken for a
concurrent application-start retry. Repeated identical uploads preserve the
existing record and review digest. Actual replacement/removal invalidates review
and updates backend state. Failed uploads retain any original valid document and
do not display a new successful upload.

No schema migration or new document table is needed. Status is recomputed locally
from persisted content, owner links and application context, so it survives reruns
and cannot be asserted by frontend state. The existing uniqueness constraints and
Phase 2B.1 account-provisioning transactions remain in force.

Final read-only database inspection still found three customers, three accounts,
four applications, nine document records, zero approval records and zero
foreign-key violations. Original application/category links remain present with
one document per category. Tests use temporary databases and document directories;
the user's database was not reset and no user account was provisioned.

## Conversational flow and confirmation boundary

“Vaani, create an account for me” starts an untyped draft and asks for account type.
Savings, Current and Salary can be selected naturally or through compact chat
buttons. Existing name/email/phone come from the authenticated profile. Consistent
valid fields from the owner's submitted applications fill missing draft fields;
conflicting prior values remain missing and prompt clarification. Existing draft
values and optional nominee choices are not overwritten.

Required documents are checked/reused after the type is known. The assistant asks
only for required categories that still need attention. The inline KYC control
persists through the existing authenticated API, refreshes backend state after
success and recognizes newly uploaded documents. An optional nominee may be
omitted; a supplied name requires a relationship, and the customer may explicitly
complete the pair or say “no nominee” to clear both application fields.

The ready-draft control shows **Go to Review & Submit**. It navigates to the
existing owner-checked review section and does not submit. Pending UI controls
are bound to the current conversation ID and backend application reference.
Interrupted/repeated requests resume the same unfinished application through the
existing consent flow; they do not create another draft or account. Voice and
text share this backend path.

No conversational action introduced here automatically submits, approves or
provisions an account. The customer still prepares review and presses the existing
final submission button, followed by the separate Phase 2B.1 approval/provisioning
controls. Those controls were not added as LLM tools.

## UI improvements

Review uses native two-column rows grouped into Account information, Applicant
information, Address information, Optional nominee and Document checklist. Field
and document errors remain separate; a missing relationship no longer instructs
the customer to re-upload complete KYC documents.

KYC cards show canonical category, application reference, format/verification
state and precise validation feedback. Upload/reuse actions show loading feedback
and saved-state notices only after the API succeeds. Existing remove/replace
controls remain. Chat adds compact account choices, actual completion percentage,
missing-document uploads and ready-draft navigation without redesigning the app.

## Executed tests

Commands use the project virtual environment, not the system Python.

| Run | Actual result | Log |
| --- | --- | --- |
| Backend regressions | 267 passed | `account_enhancement_backend_tests.txt` |
| Focused new enhancement tests | 28 passed | `account_enhancement_new_tests.txt` |
| Full frontend | 214 executed: 211 passed, 1 skipped, 2 failed | `account_enhancement_frontend_tests.txt` |
| Voice lifecycle | 48 passed | `account_enhancement_voice_tests.txt` |

Backend regression command:

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_account_opening_enhancement backend.test_account_provisioning backend.test_account_opening backend.test_account_correction backend.test_auth backend.test_phase2a_security backend.test_customer_routes backend.test_legacy_customer_routes backend.test_phase5_document_intelligence backend.test_assistant_service backend.test_phase3_unified_agent backend.test_phase4_voice_support backend.test_task1b_acceptance backend.test_assistant_reliability backend.test_conversations backend.test_customer_support_assistant backend.test_pending_action_confirmation backend.test_interrupted_support_workflow -q
```

Focused enhancement command:

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_account_opening_enhancement frontend.test_account_opening_enhancement -q
```

Full frontend command:

```powershell
$frontendTestModules = @(rg --files frontend -g 'test_*.py' | ForEach-Object { ($_ -replace '\.py$', '') -replace '[\\/]', '.' })
& .\.venv\Scripts\python.exe -m unittest @frontendTestModules -q
```

Voice lifecycle command:

```powershell
node --test frontend/test_voice_lifecycle.js
```

The new coverage includes all categories/formats, the all-three-documents plus
partial-nominee scenario, invalid/mismatched/unsafe content, masking, Unicode name
consistency, pending real verification, persistence/read failure, hash tampering,
owner/application association, removal, upload/reuse rollback and retry, reuse and
conflicting details, all account-type selections, nominee completion/omission,
voice resume, no automatic submission, identity-history redaction and real
Streamlit selection/upload/review navigation. Broader tests cover provisioning,
account listing/balance, authentication/revocation and support confirmation flows.

The two full-frontend failures are the existing headless Edge checks in
`frontend.test_task1b_layout_and_sync` and
`frontend.test_interrupted_support_composer`. Edge fails during GPU/cache/permission
startup before layout inspection, as in the preceding tasks. These tests were not
modified. New native Streamlit UI tests pass; live browser rendering/microphone
behavior was not manually exercised.

Final Git status is in `account_enhancement_git_status.txt`. Existing modified and
untracked work was preserved, including the prior logout/provisioning changes.
Final diff/syntax checks and the initial working-tree hash comparison are recorded
in `account_enhancement_preservation.json`. No reset, clean, revert, commit, push
or deployment was performed.

## Manual testing and remaining limitations

1. Reload the local backend and Streamlit using the usual project commands to load
   the changes; no running service was deployed or restarted by this task.
2. Sign in, open Vaani and say/type **“Create an account for me.”** Select Savings,
   Current or Salary. Check that existing details are reused and only missing
   mandatory fields are requested. Resume an existing draft when prompted.
3. Check the specific missing/rejected document prompts. Upload matching clearly
   marked synthetic fixtures through the inline KYC control, or use the existing
   synthetic sample buttons in KYC Documents after completing the application
   fields. Reusable owner documents should not be requested again.
4. Refresh and navigate between KYC Documents and Review & Submit. Confirm saved
   status persists. Remove a document and confirm it stops satisfying review;
   invalid replacements must fail without replacing the original valid upload.
5. Supply a nominee name without a relationship. Review should identify that
   relationship as the issue, with complete document checks still complete. Supply
   the relationship, or explicitly clear both optional fields.
6. When ready, click **Go to Review & Submit**. Confirm readable grouped details
   and a DRAFT application. Prepare review and submit manually. Approval and
   provisioning still require their separate existing confirmations.
7. Sign in as another customer and verify the original draft/documents cannot be
   accessed or reused. Ask to create an account again and verify the unfinished
   draft is resumed rather than duplicated.

Older files remain stored and are rechecked. A legacy header-only sample,
unrecognized category or real identity document is not silently grandfathered as
validated/verified: replace nonconforming draft uploads or use an authorized future
verification integration. Submitted applications remain immutable; remediation of
nonconforming historical submissions is not a new workflow in this task. Existing
expiry tracking was absent and no expiry-verification service was introduced.

No nominee/profile management, freeze/closure, new speech product, provider change
or real government/bank verification was implemented. Work stops at this task.
