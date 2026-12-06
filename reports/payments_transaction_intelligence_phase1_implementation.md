# Payments & Transaction Intelligence Phase 1

Implemented deterministic transaction filtering, Decimal reporting and recorded
balance-movement explanation within the existing authenticated assistant and
Transactions explorer. No payment execution, dispute, transfer, deployment or
Phase 2 functionality was added.

**Preservation constraint failed:** my direct legacy regression invocation wrote
test conversation records to the workspace database. The database was left intact
after detection; no rows were deleted or restored. See the incident details under
Preservation evidence and `transaction1_database_incident.json`. Feature test
success must not be read as a successful database-preservation claim.

## Architecture inspection and decisions

Read the completed `payments_transaction_intelligence_initial_audit.md` and inspected
the actual transaction/account schema, migrations, seed timestamps, banking search,
transaction routes, risk engine/service/persistence, assistant tool registry/routing,
Transactions explorer and relevant tests. Captured initial Git status and relevant
source snapshots before editing. The audit's proposed future payment/enrichment
phases were not treated as authorization to implement them.

Transactions store REAL amounts, statuses, merchant/category/type, legacy reference,
description and date. The existing opaque mapping is `TR-` plus 48 hexadecimal
characters. There are no reliable payment-network method/UPI/IMPS/NEFT/RRN/UTR/VPA
fields, original/reversal linkage or historical opening-balance snapshot. No new
schema or migration is necessary for this read-only phase. Unknown payment method
is explicitly `UNKNOWN`, and no synthetic network credentials are generated.

`transaction_intelligence_parser.py` converts supported natural-language expressions
to a validated `TransactionFilters` contract. `transaction_intelligence_service.py`
uses an owner-scoped, query-only snapshot, exact decimal filtering and complete
matching-set aggregation. Results are projected without internal IDs. Existing
history/search/risk APIs remain compatible; the new aggregate endpoint supplies both
summary and contributing rows without separate, inconsistent financial reads.

## Calendar and timezone policy

The existing frontend explicitly establishes IST using UTC+05:30, consistent with
the customer's Asia/Calcutta context. Seed history uses date/unzoned wall-time
strings, while loan-payment transactions use offset-aware UTC timestamps. Existing
risk code already recognizes that an unknown timezone cannot be treated as a
verified instant.

Relative dates use the current **Asia/Kolkata IST** calendar, independent of the
host timezone. Offset-aware records are converted to IST before date filtering.
Unzoned/date-only records retain their stored calendar date under an explicitly
unverified application-local calendar assumption; they are not silently tagged as
UTC or asserted to represent verified IST instants. Each row includes `date_basis`
(`OFFSET_CONVERTED_TO_IST` or `UNZONED_RECORDED_CALENDAR_ASSUMPTION`), and the report
counts/discloses unzoned records in its limitations. This preserves historical
calendar searches while keeping the legacy timezone uncertainty visible. Invalid
dates are omitted with an incomplete-data warning, never assigned an invented date.

## Parsing rules and clarification

Supported deterministic filters include:

- Today/yesterday as IST calendar dates.
- Last week as the previous Monday–Sunday calendar week; this week as Monday to today.
- Last month as the complete prior calendar month; this month as month-to-date.
- Explicit ISO dates and ordered ISO date ranges.
- Named month/year, and ordered named-month ranges within one explicit year.
- Numeric currency thresholds: above/over/more than and below/under/less than are
  strict; at least/at most are inclusive. Between amounts is inclusive.
- INR/Rs/rupee symbol, two decimal places, Western and Indian comma grouping.
- Category, case-insensitive merchant substring and debit/credit filters, combined
  with supported date/amount constraints.
- Debit outflow language such as spending/expenses/payments; explicit credits.
- Largest-result counts and opaque transaction references.
- This-month versus last-month category/merchant comparisons, with explicit periods.

Calendar examples are exercised at a fixed date for reproducibility. Named months
without a year, invalid/reversed dates, slash-date ambiguity, conflicting periods,
malformed/negative/excess-precision amounts, informal `5k` amounts and unsupported
date expressions ask for clarification instead of inventing a filter. Hindi `कल`
is clarified because it can mean yesterday or tomorrow. A month-to-date comparison
is explicitly not normalized to a complete prior month's length.

Payment-network requests such as “Find my UPI payment to Amazon” explain that the
schema cannot substantiate the rail and offer a merchant-only search. They do not
label an Amazon match as a verified UPI payment. Status-specific natural queries
continue through the established history handler; the new query endpoint asks for
clarification rather than silently dropping an unsupported status filter.

English financial/date parsing is the broadest supported grammar. Hindi today/
spending and Kannada yesterday/spending intents, local-language introductions and
their date mappings are tested. Detailed labels and limitations remain English;
complete natural-language localization is not claimed.

## Aggregation and reversal policy

REAL values are read via `Decimal(str(value))`, quantized with ROUND_HALF_UP to
paise before comparison/aggregation, and returned as two-place decimal strings.
This cannot recover precision already lost by historical REAL storage. No SQL REAL
SUM, inferred income or account-balance arithmetic is used for new metrics.

Metrics include only exact `SUCCESS` status, supported DEBIT/CREDIT direction and
non-reversal rows. Pending, failed, reversed, unsupported-direction and explicit
reversal entries are visible in matching results where interpretable, but excluded
from successful spending, credits, counts, averages, groups and largest metrics.
Explicit reversal classification uses reversed/reversal status, REVERSAL category
or an explicit reversal/reversed description prefix. Invalid amounts/dates are
omitted with an uncertainty count/warning.

The service returns successful debit outflows, credits, credits-minus-debits net
movement, matching/successful/excluded counts, average successful transaction amount,
debit category/merchant groups, largest successful transactions and daily/weekly
debit summaries. Weekly groups start on Monday. “Spending” means recorded successful
debit outflows, not a verified consumption-only measure; unknown transfer/refund
semantics cannot be inferred from the schema.

Original/reversal linkage does not exist. Reversal entries are not counted as new
successful spending/credits, preventing that double count, but the engine cannot
identify and undo an otherwise SUCCESS original with an unlinked reversal. It does
not match arbitrary same-amount transactions or invent settlement links. Every
report discloses that limitation: these are recorded movements, not verified final
settlement. Negative/signed or malformed legacy amounts are flagged as unsupported,
not assigned an invented debit/credit meaning.

Totals cover all matching valid owned records, independently of preview limits.
Transaction/contributor previews are bounded at 100, with explicit truncation flags;
largest results are selected from the complete successful set. Duplicate mapping
joins are prevented by the existing unique transaction-public-reference mapping.

## Balance movement explanation

For the selected filters/period, `movement` reports the earliest/latest included
transaction calendar dates, total recorded credits/debits, net recorded movement
and contributing successful transactions. A truncated contributor list is labeled.
The report never computes an opening balance by subtracting movements from the
current REAL account balance. `historical_balance_verified` is always false.

The explanation identifies missing/malformed records, uncertain timestamps,
excluded statuses/reversals, unknown payment methods and unavailable reversal
linkage. No current or historical account balance is modified or represented as
independently reconciled bank evidence.

## API contracts and ownership

Existing authenticated GET history/search endpoints are retained. New read-only
reporting endpoints are:

| Method/path | Contract |
| --- | --- |
| POST `/api/v1/me/transactions/intelligence` | Validated structured filters and aggregate/movement report |
| POST `/api/v1/me/transactions/intelligence/query` | `{ "query": "…" }`; deterministic parsing or `CLARIFICATION_REQUIRED` |

Structured request fields: `start_date`, `end_date`, `min_amount`, `max_amount`,
`min_exclusive`, `max_exclusive`, `merchant`, `category`, `transaction_type`,
`transaction_ref`, `limit`, `largest_count`, `compare_start`, `compare_end`.
Amounts are nonnegative, finite, at most INR 1 billion and two decimal places.
Date pairs must be complete/ordered, bounds ordered and unknown fields are rejected.
Preview limits are 1–100 and largest-count limits 1–20. These are technical request
limits, not payment limits or lender policies.

Example:

```json
{
  "start_date": "2026-10-01",
  "end_date": "2026-10-31",
  "category": "FOOD",
  "transaction_type": "DEBIT",
  "min_amount": "1000.00",
  "min_exclusive": true
}
```

Response sections: `timezone`, `currency`, normalized `filters`, `summary`,
`transactions`, `largest_transactions`, category/merchant/daily/weekly spending,
`movement`, truncation indicators, limitations and an optional comparison summary.
Payment methods are UNKNOWN and opaque references are retained where recorded.
Missing opaque references remain null with a warning; requesting a report does not
create mappings.

The authenticated principal supplies identity; no request customer/account IDs are
accepted. Expiry/revocation and transaction-reference ownership are checked. Foreign
and unknown references return the same safe 404; malformed references/filters return
422; missing authentication returns 401. Owner SQL is parameterized; merchant
matching treats input literally rather than as interpolated SQL/wildcards. No IDs,
account numbers, credentials or fabricated payment metadata reach UI/model output.

## Assistant integration and routing

The internal read-only `transaction_intelligence` tool supplies the report to a native
deterministic handler. It is outside the model-executable catalog, keeping numeric
and calendar extraction in Python. Relative/explicit dates, combined filters,
largest transactions, month comparison and recorded balance-change questions use
the new report. Simple amount queries continue through the existing deterministically
guarded search path, which already has strict/inclusive amount boundary enforcement.
Unfiltered recent history, status-specific history, ranking summaries and contextual
merchant follow-ups retain their established contracts.

Payment-investigation words no longer cause a bare “merchant” match to request
`get_top_merchants`. True top-merchant rankings retain that route. Suspicious,
unrecognized, unauthorized, dispute, support, loan, card and financial-overview turns
are excluded from the new handler. The existing risk/support/confirmation workflows
remain responsible for them; this phase does not implement disputes. Initial broad
tests exposed over-broad interception, which was narrowed without editing existing
tests. In particular, “at least” is not treated as an “at merchant” query.

The assistant distinguishes totals over the full selected set from preview rows,
shows period/IST context and explains reconciliation/data limitations. It returns
no pending payment action. Normal conversation storage remains existing behavior;
financial/action tables remain unchanged. Groq, Prisma V3, Timbre V2.5 and dormant
Gemini settings/adapters were preserved.

## Frontend

The existing Transactions explorer delegates to a native component with the same
search form, merchant/category/type controls, date pair, amount bounds and metrics.
The original three/four-column filter layout is retained. Its summary now uses
server Decimal totals for all matching records, rather than float sums over the
initial limited history. Additional sections show category/merchant groups, largest
transactions, daily/weekly spending, movement contributors and explicit limitations.
Pending/reversal rows remain distinguishable from included metrics. Invalid pairs
are rejected before a request; safe backend errors are shown. No disconnected demo,
payment control, full-page redesign or new dependency was added.

## Changed files

Existing extensions: `backend/main.py`, `services/agent_tools.py`,
`services/assistant_service.py`, `frontend/api_client.py`, `frontend/app.py`.

New files:

- `services/transaction_intelligence_service.py`
- `services/transaction_intelligence_parser.py`
- `services/transaction_intelligence_assistant.py`
- `backend/transaction_intelligence_routes.py`
- `frontend/components/transaction_explorer.py`
- `backend/test_transaction_intelligence_phase1.py`
- `frontend/test_transaction_intelligence_phase1.py`
- `scratch/run_transaction1_checks.py` (isolated full-suite runner).

No database migration, schema/seed edit, provider change or KYC edit was made.
`data/vaanishield.db` additionally changed unintentionally through the test-isolation
incident described below; it is explicitly included in the preservation evidence.

## Tests and remaining failures

| Check | Exact result | Evidence |
| --- | --- | --- |
| Dedicated transaction/frontend | 12 passed | `transaction1_focused_tests.txt` |
| Final focused plus existing amount-boundary test | 13 passed | `transaction1_final_focused_tests.txt` |
| Transaction/risk checks | 60 passed | `transaction1_targeted_regressions.txt` |
| Assistant/LLM routing | 122 passed | `transaction1_routing_regressions.txt` |
| Support/workflow regression | 98 passed | `transaction1_support_regressions.txt` |
| Broader frontend with browser checks | 239 passed, 0 errors/failures/skips | `transaction1_frontend_tests.txt` |
| Voice lifecycle | 48 passed | `transaction1_voice_tests.txt` |
| Final broader backend | 739 run: 737 passed, 2 failures, 0 errors/skips | `transaction1_backend_tests.txt` |
| Isolated loan-payment/dedicated rerun | 13 passed | `transaction1_backend_selected_tests.txt` |

These suites overlap; counts must not be added as unique tests. The broad frontend
checkpoint precedes restoration of the original filter-column layout, which is
covered by the final focused run. The final focused run also covers the later
parser/routing refinements. No existing tests were changed.

The direct invocation used for the support/workflow regression was not safe: an
existing default-path module wrote test conversation records to the workspace DB.
Its test pass count is not a database-safety pass. The incident is detailed below.

Dedicated coverage exercises calendar periods/leap dates, explicit/named ranges,
currency and combined filters, strict/inclusive bounds, ambiguity, invalid/unsupported
amount/date/method inputs, debit/credit/net/group/largest metrics, pending/reversal
exclusions, Decimal precision, aware/unzoned boundary behavior, comparison periods,
truncation, malformed records, authenticated ownership, invalid/foreign references,
no internal-ID exposure, database-dump equality, deterministic assistant and protected
financial/action state, Hindi/Kannada introductions and frontend filtering/errors.

Prior milestones document an unrelated account-provisioning response mismatch
involving `account_ref`. It remains one broad-backend failure:
`backend.test_account_provisioning.AccountProvisioningTests.test_full_password_authenticated_api_workflow_and_account_listing`.
The other is `backend.test_loan_phase2b.TestLoanPhase2B.test_vaani_ai_controlled_emi_payment_and_history`
(no pending action in that combined run). It passes when rerun through the disposable
wrapper together with all 12 dedicated tests. Loan code and existing tests were not
edited to force a pass; the combined-run failure remains in the log.

## Preservation evidence and reproduction

The dedicated tests and broad-suite wrapper use disposable databases. The wrapper
copies the workspace database and patches database/seed/KYC paths before loading
tests; it now also accepts explicit selected module/test names. New service/API/tool
tests compare whole database dumps; assistant tests permit normal conversation
records while checking accounts, transactions and pending actions unchanged.

**Database preservation incident:** I directly invoked a legacy support regression
module without the outer disposable wrapper. `backend.test_phase3_refinements`
contains tests without a temporary database fixture and calls the normal conversation
persistence path. The actual workspace database hash changed. A read-only audit
found six conversations and 20 turns in the 2026-11-15 03:34?03:36 UTC window; six
stored text values match literals in that test module. Opaque record identifiers,
matching source lines and before/after database hashes are recorded in
`reports/transaction1_database_incident.json`, without document or conversation text.

This violates the requested live-database preservation constraint. It is not
attributed to the feature's query-only engine or described as a successful safety
check. No complete pre-test database copy was retained for this task, so exact
whole-database rollback/comparison is unavailable. I did not delete test rows,
restore, reset or otherwise write to the database after detecting the incident.
The records remain for review. No financial mutation is intended by those tests;
without a full original snapshot I cannot independently certify every financial
row unchanged. All subsequent test execution uses the disposable wrapper.

The baseline covers 570 preexisting Git-listed/private files; none are missing.
Only the five intended existing source files changed among source files. KYC and
provider/credential file hashes are unchanged. The workspace database is an additional
changed baseline file because of the incident above; its preservation check fails.
No claim of complete database/password-hash preservation is made from the changed
file hash alone. Source AST and `git diff --check` pass.
Evidence: `transaction1_preservation.json`, `transaction1_incremental_diff.txt`,
`transaction1_final_git_status.txt` and `scratch/transaction1_baseline/`.

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_transaction_intelligence_phase1 frontend.test_transaction_intelligence_phase1
.\.venv\Scripts\python.exe scratch/run_transaction1_checks.py backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe scratch/run_transaction1_checks.py frontend
node --test frontend/test_voice_lifecycle.js
```

Only the existing standalone live Prisma/Timbre probes are excluded by the broad
runner; regular speech tests run. No new provider/network calls are needed. Existing
deprecation/bare-Streamlit-context warnings remain visible. Manual inspection should
use the earlier disposable-copy backend launcher and separate frontend, then open
Transactions and compare filters/metrics/contributors. Do not run manual mutation
experiments against the workspace database.

No stage, commit, push, reset, clean, revert, delete, deployment, schema migration,
reseed, KYC modification, dependency installation or payment execution occurred.
The unintended live conversation writes described above did occur.
Stopped after Phase 1 for review; Phase 2, disputes, generic payments and transfers
were not started.
