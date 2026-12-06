# KYC PDF upload HTTP 400 investigation and fix

## Finding

The attachment-bearing fixtures are correctly rejected by the strict PDF policy.
The generic error concealed which structure caused rejection. A second, independent
problem is choosing an address-proof fixture in the Aadhaar slot: a clean PDF must
still declare the matching canonical category to qualify.

Read-only inspection of nine stored PDFs found:

- Two readable PDFs identify their producer as ReportLab and contain an
  `/EmbeddedFiles` collection, an `/AF` associated-file reference, an embedded file
  stream and an attachment named **Content Credentials**.
- One readable pypdf-produced PDF contains none of those attachment structures.
- Six older minimal/header-only PDFs fail strict PDF parsing.

Details without document contents or extracted personal fields are in
`kyc_pdf_upload_fixture_inspection.json`. These are structural observations;
metadata alone does not establish which external tool added provenance packaging.
The existing files were not rewritten, sanitized or converted.

## Exact validation behavior

`services/kyc_document_validation.py::_safe_pdf()` uses strict pypdf parsing and
walks the reachable PDF object graph before text extraction. Before this fix it
rejected these dictionary keys:

`/JS`, `/JavaScript`, `/Launch`, `/EmbeddedFiles`, `/OpenAction`, `/AA`,
`/RichMedia`, `/XFA`, `/SubmitForm`, `/GoToR`, `/ImportData`.

Encrypted PDFs, PDFs outside the 1–10 page bound, oversized object graphs and
unreadable PDF structures were also rejected. Attachment names did not grant an
exception. The reported files' `/EmbeddedFiles` structure triggered rejection;
their page could appear normal while the PDF still carried an attached payload.

The fix retains those checks and explicitly closes the associated-file gap:

| Structure | Safe diagnostic reason |
| --- | --- |
| `/EmbeddedFiles` key | `PDF_EMBEDDED_FILES` |
| `/AF` key, including an AF-only file | `PDF_ASSOCIATED_FILES` |
| `/EF` file-spec attachment | `PDF_FILE_SPEC_ATTACHMENT` |
| `/Type /EmbeddedFile` stream | `PDF_EMBEDDED_FILE_STREAM` |
| Existing active-content keys | `PDF_ACTIVE_CONTENT` |
| Encryption / page count / object bound / parsing | Specific `PDF_*` reason |

Content Credentials attachments receive the same rejection as every other
attachment. A harmless text/metadata mention of “Content Credentials” without an
attachment is not rejected by a keyword blacklist. Security checks were not relaxed.

The HTTP response preserves `code: DOCUMENT_REJECTED`, adds `reason_code` and
`pdf_structure`, and supplies an actionable safe message. For example:

> PDF attachments (/EmbeddedFiles) are not accepted, including Content Credentials attachments. Use the built-in synthetic sample or a clean PDF without attachments.

## Synthetic sample and file transformations

**Use Synthetic [DOCUMENT_TYPE] Sample** does not bypass upload or validation:

1. `_synthetic_demo_pdf_bytes()` calls the shared `synthetic_pdf()` generator for
   the selected category and current application fields.
2. The generator builds a new, clearly labelled diagnostic PDF with pypdf. It does
   not add attachments, associated files or Content Credentials.
3. The UI sends those bytes through `VaaniShieldAPI.upload_account_application_document()`.
4. The normal authenticated multipart upload route calls `store_document()` and
   the same format, security, category and field validator used for selected files.
5. Accepted bytes are stored unchanged and SHA-256 is recorded.

There is no upload-time flattening, PDF conversion, attachment stripping or image
re-encoding. Tests compare generated/uploaded/stored bytes and hashes. A test-only
transformation adds an attachment to a clean sample: it changes the bytes, is
rejected with HTTP 400, and cannot replace the clean persisted document. Injecting
those transformed bytes into the built-in sample action is also rejected.

The observed ReportLab/Content Credentials files differ from the current built-in
sample's unmodified output. Removing an attachment would not automatically prove
that the remaining file satisfies the synthetic category/schema requirements;
the application deliberately does not perform that transformation.

## Category mapping and frontend errors

The API contract, service and validator use exactly:

- `AADHAAR_DEMO` — Aadhaar demonstration document.
- `PAN_DEMO` — PAN demonstration document.
- `ADDRESS_PROOF_DEMO` — address-proof demonstration document.

The public route parameter is the existing `VSA-...` application reference, not a
frontend-supplied customer ID or internal numeric application ID.

Built-in samples bind the generation category and upload URL to the same card's
`document_type`. The API client now rejects unknown categories before making a
request. The server validates the declared synthetic document category against
the upload slot; a filename claiming the slot does not override content. A mismatch
identifies both canonical categories without echoing personal fields.

The wizard already scoped file widgets to application/reference and category. Its
file picker now explains the expected slot. Chat file widgets now include the
application reference and selected category in their keys, so switching either
cannot retain the previously selected file. Chat displays the expected category.

The existing frontend error handlers display the safe backend `detail.message`.
Tests verify this through real Streamlit sample actions and the chat uploader,
including the attachment rejection and absence of a false success state.

## Safe diagnostics

The upload boundary emits a warning such as:

```text
kyc_upload_rejected reason=PDF_ASSOCIATED_FILES pdf_structure=/AF document_type=AADHAAR_DEMO media_type=application/pdf
```

Only controlled reason, PDF-structure, document-type and media-type enums are
logged. Unknown/untrusted types are represented as `UNKNOWN`. No filename,
attachment name, document bytes, extracted fields, content hash, application or
customer identifier, parser exception text or PII is logged by this diagnostic.
Read-only document assessment does not repeatedly emit upload-rejection warnings.

## Files changed

- `services/kyc_document_validation.py`: attachment-channel rejection, structured
  reasons and precise category mismatch handling.
- `services/account_application_service.py`: propagate safe rejection metadata
  and distinguish empty/oversized/signature/MIME rejection reasons.
- `backend/account_application_routes.py`: safe diagnostic logging and structured
  HTTP rejection details.
- `frontend/api_client.py`: canonical category validation.
- `frontend/components/account_application_chat.py`: application/category-scoped
  file selection and category caption.
- `frontend/pages/account_opening.py`: expected-category upload help.
- New `backend/test_kyc_pdf_upload.py` and `frontend/test_kyc_pdf_upload.py`.
- This report, the fixture inspection/preservation JSON files, Git-status snapshot
  and `kyc_pdf_upload_*_tests.txt` logs.

## Tests actually executed

Added 18 tests covering clean PDFs, EmbeddedFiles, AF-only and empty AF, Content
Credentials attachments, harmless metadata, file-spec attachments, valid PNG/JPEG,
all wrong-category combinations across PDF/PNG/JPEG, malformed category schema,
sanitized logs, rejected replacement preservation, built-in sample acceptance and
rejection, displayed backend errors and file-picker category/application isolation.

Backend regressions — **147 passed**:

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_kyc_pdf_upload backend.test_account_opening_enhancement backend.test_account_provisioning backend.test_account_opening backend.test_account_correction backend.test_phase3_unified_agent backend.test_auth backend.test_phase2a_security backend.test_customer_routes -q
```

Relevant frontend regressions — **57 passed**:

```powershell
.\.venv\Scripts\python.exe -m unittest frontend.test_kyc_pdf_upload frontend.test_kyc_chat_upload frontend.test_account_opening_enhancement frontend.test_account_provisioning frontend.test_api_client frontend.test_session_state frontend.test_sign_out frontend.test_dashboard_imports -q
```

The earlier focused development run passed 17 tests; the final regression runs
include the additional canonical-enum contract test. Failure scenarios use isolated
test databases and document directories. Final syntax and diff checks pass.

## Preservation and manual check

The initial working-tree manifest covered 150 pre-existing modified/untracked
files. Only the six intended existing application files changed. Hash checks also
confirmed that the actual database and nine stored KYC files remained byte-for-byte
unchanged during verification. See `kyc_pdf_upload_preservation.json` and the full
`kyc_pdf_upload_git_status.txt`. No commit, reset, clean, revert or deployment occurred.

To verify locally after loading the updated code:

1. Sign in and open the draft's KYC Documents section.
2. In the matching category, use its built-in synthetic sample. If an old rejected
   document occupies the slot, remove it first to expose the existing sample action.
3. Confirm the clean sample is saved and passes the synthetic workflow checks.
4. Upload an attachment-bearing fixture: expect HTTP 400 with its safe structural
   reason, no false success and no replacement of an existing clean document.
5. Select an address-proof fixture in Aadhaar: a clean fixture must fail with a
   category mismatch. In chat, changing category must clear the file selection.
6. Check the server diagnostic for the reason/structure enums only.

Attachment-bearing, active, malformed or mismatched documents intentionally remain
rejected. Real identity verification remains outside this fix. No other feature,
provider, state transition or deployment was introduced.
