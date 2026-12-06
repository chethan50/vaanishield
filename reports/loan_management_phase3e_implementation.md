# Loan Management Phase 3E — Proactive Loan Advisor

Implemented an integrated, deterministic advisory review over Phases 3A–3D. Advice
is generated from internal recorded facts and existing calculations. It does not
execute payments, create payment proposals or change financial records.

## Inspection and architecture

Inspected loan health, repayment intelligence, simulation, preliminary affordability,
repayment schedule/payment history, principal ownership, the tool registry,
deterministic assistant handlers, Loans UI and existing tests. Captured initial Git
status, diff statistics, relevant source snapshots and preservation hashes before
editing. The existing working tree, including all prior loan milestones, was retained.

`services/loan_advisor_service.py` composes these existing implementations:

| Existing phase | Reused calculation |
| --- | --- |
| 3A | `_analyze_single_loan_conn`: loan health, repayment progress and projected interest |
| 3B | `_analyze_loan_records` and `_build_intelligence_payload`: upcoming obligations, clusters, overdue/late behavior and pressure |
| 3C | `_simulate`: baseline/scenario amortization, interest savings and time saved |
| 3D | `_assessment`: record consistency, stated-income arithmetic and missing-data assessment |

Public older analysis wrappers can lazily generate missing opaque references or read
profile income. The advisor deliberately uses their calculation helpers inside one
owner-scoped, query-only SQLite snapshot. It does not call those wrappers. Income
is passed explicitly or omitted, never recovered from balances, deposits, transaction
volume or unverified stored profile income.

The simulator gained an internal optional existing-connection adapter. Its public
API and calculations are unchanged. Advisor comparisons use the same snapshot as
their supporting records, rather than opening a second financial read transaction.
The owning advisor closes that connection; the simulator does not commit/close it.

The only new financial aggregation is the missing seven-day horizon: Decimal sum
of existing 3B upcoming rows in the inclusive `[as_of_date, as_of_date + 7 days]`
window. Thirty/sixty/ninety-day totals, next due dates/amounts, cluster membership,
interest and affordability calculations are reused rather than duplicated. Horizons
are cumulative and must not be added together. Existing monthly/paise conventions
and ROUND_HALF_UP are retained under a local Decimal context.

## Recommendations and evidence provenance

Each recommendation has a stable code, HIGH/MEDIUM/LOW priority, category,
explanation, supporting evidence, suggested next step, limitations and record-coverage
confidence. Evidence includes a `source`, a resolvable dot/index `path` into the
returned `sources` object and the exact supporting `value`. Tests resolve these
paths and compare the copied values, so recommendation claims can be traced without
exposing internal database identifiers.

| Condition | Priority/category | Recommendation behavior |
| --- | --- | --- |
| Missing/inconsistent or unreadable records | HIGH / DATA_QUALITY | Review the listed records; exclude unsupported loans from calculations |
| Recorded overdue installments | HIGH / REPAYMENT_RISK | Review overdue rows and resolve discrepancies; no automatic payment |
| Recorded late payments | MEDIUM / REPAYMENT_PATTERN | Review recurring due-date/payment timing |
| Obligations within seven days | MEDIUM / UPCOMING_OBLIGATIONS | Review dates/amounts and personal cash-flow plans |
| Thirty-day obligations, none in seven days | LOW / UPCOMING_OBLIGATIONS | Review the next scheduled commitments |
| Existing 3B seven-day EMI clusters | MEDIUM / TIMING_CONCENTRATION | Review grouped dates; clustering alone does not prove unaffordability |
| Existing 3B HIGH/CRITICAL pressure with explicit positive income and complete record coverage | HIGH / AFFORDABILITY | Review the existing heuristic and stated-income/overdue factors |
| Missing/nonpositive explicit income | LOW / MISSING_INFORMATION | Optionally supply income; no inferred ratio |
| Positive projected interest, no entered scenario | LOW / INTEREST_REVIEW | Offer a simulator comparison without inventing a contribution amount |
| Entered scenario produces positive simulated savings | LOW / HYPOTHETICAL_SAVINGS | Explain exact simulated interest/time savings and assumptions |

Priorities are sorted deterministically, then by code. Existing 3B pressure heuristics
are labeled project indicators, not lender underwriting rules. The advisor does not
forward unqualified default recommendations merely to fill the page. No overdue,
late-history, cluster or savings recommendation is manufactured without evidence.

Strict 3D checks gate older fallback paths. Inconsistent loans are excluded and
coverage reports included/excluded counts and partial totals explicitly. Malformed
core terms that the older analyzers cannot interpret produce a specific limitation
and exclusion, not a successful full-portfolio assessment. Affordability pressure
recommendations are withheld for partial coverage. Unknown records can represent
additional commitments; partial totals are not presented as complete portfolio totals.

Comparable historical EMI/income snapshots are not available. Accordingly,
`sources.burden_trend.status` is `UNAVAILABLE`: the advisor does not invent an
increasing-burden trend from one current snapshot. Late/irregular patterns use the
existing repayment history/consistency calculations. Missing history, verified income,
external debts and living expenses remain visible limitations.

## Hypothetical savings and affordability

Customers can supply up to five existing Phase 3C strategies, including monthly extra
principal, increased EMI and one/multiple dated principal prepayments. No default
financial amount is invented. A positive projected-interest fact can justify offering
the simulator, but estimated savings appear only after its actual calculation.

An explicit owned simulation reference is used when supplied. With exactly one owned
loan the advisor can select that actual context; multiple loans require selection.
Advice still includes the owner's other loans. Invalid/inconsistent scenarios return
an explicit simulation limitation, with no fabricated result. Invalid input schemas
return validation errors.

All Phase 3C assumptions are attached to simulation results and savings evidence:
monthly reducing balance; scheduled EMI pays interest first; additional principal
follows EMI; a dated prepayment applies after EMI on the first existing due date on
or after the requested date; final installment adjustment; no modeled daily accrual,
fees, penalties or lender approval. Savings/closure dates are estimates, not guarantees.

Income is explicitly stated and unverified. Zero, negative or absent input cannot
produce an affordability ratio. Residual stated income excludes living expenses,
taxes and external debts and is never called disposable income. No eligibility
decision, employer, credit score, bureau result or lender policy is invented.

## API contracts and security

Read-only authenticated POST endpoints:

| Endpoint | Behavior |
| --- | --- |
| `/api/v1/me/loan-advisor` | Whole owned portfolio, optional scenario target |
| `/api/v1/me/loans/{loan_ref}/advisor` | Whole owned portfolio with an owned scenario target |

Example request:

```json
{
  "monthly_income": "50000.00",
  "loan_ref": "VSL-AAAAAAAAAAAAAAAAAAAAAAAA",
  "scenarios": [
    {"name": "Monthly extra", "extra_monthly": "2000.00"},
    {"name": "Principal prepayment", "prepayments": [
      {"amount": "10000.00", "date": "2027-01-31"}
    ]}
  ]
}
```

`{}` requests a review without stated income or hypothetical amounts. The input
model inherits Phase 3D Decimal bounds/provenance and Phase 3C strategy validation;
unknown fields, nonfinite/excessive amounts and negative contributions are rejected.
Conflicting path/body targets return 422. Foreign/unknown targets return the same
safe 404. Missing/expired/revoked authentication returns 401. Input validation uses
422; unavailable financial calculations produce explicit result limitations.

Responses contain `advisor_version`, `as_of_date`, `scope`, `overall_situation`,
`sources`, `recommendations`, `limitations` and `disclaimer`. `sources` separates
eligibility/recorded factors, health, repayment indicators, upcoming commitments,
coverage, unavailable trend data and hypothetical simulations. No internal customer,
account, loan or repayment IDs, account numbers or credentials are exposed.

Identity comes exclusively from the server principal. Principal expiry, session
revocation, customer ownership and optional target ownership are checked against the
same snapshot. SQL values are parameterized. Query-only mode guards against writes.
No reference, assessment, notification or financial-action rows are created by an
API/service/tool advisory request. No migrations or new database tables are needed.

## Assistant integration

The internal `get_loan_advice` tool is read-only and accepts only explicit input,
an optional owned target and customer-requested scenarios. A deterministic native
handler runs before financial execution paths and presents the returned priorities,
explanations, next steps and limitations. It is not another chatbot or another
amortization engine. The tool is outside the existing model-executable catalog;
arithmetic and figure selection remain in Python. No payment/execution tool was added.

Supported requests include monthly loan focus, clustered EMIs, falling behind,
interest reduction, an additional monthly amount and a complete loan health review.
An entered additional monthly amount uses the Phase 3C simulator through the advisor;
existing simulation handling remains available for its established phrases. Multiple
targets prompt selection. Support-ticket creation continues through the existing
workflow rather than being intercepted as advice.

English, Hindi and Kannada advisory intents and non-execution introductions are
supported and tested. Detailed evidence/labels remain English; full localization is
not claimed. Existing speech input/output and Groq/Prisma/Timbre/Gemini settings are
unchanged. A mixed review/payment request produces advice and no pending action.
Normal conversation storage still occurs in the existing assistant, while protected
financial/action tables remain unchanged.

## Loans UI

A native Proactive Loan Advisor expander was added to the existing Loans page. It
accepts optional stated income, a selected owned loan and optional additional monthly
principal or dated one-time prepayment. It displays the overall situation, prioritized
recommendations, suggested next steps, evidence paths/values and confidence/limitations.
Separate sections show recorded factors, 7/30/60/90-day commitments, calculated
indicators, repayment risks/coverage, unavailable burden trends, hypothetical results
and affordability limitations. Loading/validation feedback and safe API errors are
displayed. No application, transfer, payment or schedule-change control was added.
The page's existing design and components were preserved.

## Files changed

Existing files extended:

- `backend/main.py`: advisor router registration.
- `services/agent_tools.py`: internal read-only tool and argument whitelist.
- `services/assistant_service.py`: deterministic advisory boundary.
- `services/loan_simulation_service.py`: optional internal read-snapshot adapter.
- `frontend/api_client.py`: advisor API method.
- `frontend/app.py`: Loans-page integration.

New files:

- `services/loan_advisor_service.py`
- `services/loan_advisor_assistant.py`
- `backend/loan_advisor_routes.py`
- `frontend/components/loan_advisor.py`
- `backend/test_loan_phase3e.py`
- `frontend/test_loan_phase3e_ui.py`
- `scratch/run_loan3e_checks.py`: disposable-copy broad regression runner.

## Tests and remaining failures

| Check | Exact result | Evidence |
| --- | --- | --- |
| Final dedicated backend/frontend | 13 passed, 0 failures/errors | `loan3e_focused_tests.txt` |
| All loan-management regressions | 78 passed, 0 failures/errors | `loan3e_loan_regressions.txt` |
| Broader backend | 728 run: 727 passed, 1 unrelated failure, 0 errors/skips | `loan3e_backend_tests.txt` |
| Broader frontend with browser checks | 237 passed, 0 failures/errors/skips | `loan3e_frontend_tests.txt` |
| JavaScript voice lifecycle | 48 passed, 0 failures | `loan3e_voice_tests.txt` |

The final dedicated run includes malformed-core-term/invalid-scenario limitations
and explicit presentation of requested savings alongside higher-priority issues.
Broad-suite counts reflect their checkpoints; final presentation assertions are
additionally covered by the final dedicated/loan runs.

Dedicated coverage verifies multiple schedules/EMI clusters, next/seven-day/cumulative
obligations, overdue/late patterns, explicit/missing/nonpositive income, simulation
reuse and exact equality to standalone Phase 3C results, one-time prepayments,
priority ordering, resolvable evidence provenance, no invented figures/trends,
missing/inconsistent/unreadable records, no reference creation, ownership/authentication,
invalid targets/input, no internal IDs, database-dump equality, normal assistant
conversation versus unchanged financial/action tables, three-language handling,
front-end evidence rendering and safe validation/API errors.

The prior Phase 3C/3D reports document an unrelated account-provisioning response
contract mismatch involving `account_ref`. It is the sole failure in the broader backend run:
`backend.test_account_provisioning.AccountProvisioningTests.test_full_password_authenticated_api_workflow_and_account_listing`.
Account listing includes `account_ref` while the compared provisioning response
omits it. The existing test and account implementation were not edited. All Phase 3E
checks pass; this unrelated failure remains visible in the full log.

## Preservation and reproduction

All verification uses disposable databases. The broad runner copies the workspace
database and patches database/seed/KYC paths before test loading/initialization.
Direct advisor service/API/tool calls are checked with before/after database dumps.
The assistant test permits normal conversation persistence while comparing loans,
accounts, repayments, transactions and pending actions unchanged.

The preservation baseline covers 544 preexisting Git-listed/private files. None are
missing. Only the six intended existing source files changed; database and KYC hashes
match their originals. Credentials, password hashes and provider settings remain
unchanged. Source AST checks and `git diff --check` pass. See:

- `reports/loan3e_preservation.json`
- `reports/loan3e_incremental_diff.txt` (task-only reviewed diff)
- `reports/loan3e_final_git_status.txt`
- `scratch/loan3e_baseline/` (initial snapshots/hashes).

No stage, commit, push, reset, clean, revert, deletion, deployment, live database
initialization/migration/reseed or real financial action was performed.

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_loan_phase3e frontend.test_loan_phase3e_ui
.\.venv\Scripts\python.exe scratch/run_loan3e_checks.py backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe scratch/run_loan3e_checks.py frontend
node --test frontend/test_voice_lifecycle.js
```

Loan-only regression uses canonical `backend.test_loan*` module names, matching the
broad runner. Only existing standalone live Prisma/Timbre diagnostic probes are
excluded from broad discovery; normal speech integration tests run. Live provider
or lender calls are not required. Existing deprecation/Streamlit-context warnings
remain visible in logs.

Manual review should use the disposable-copy backend launcher from the earlier card
report and a separate frontend targeting it. Open Banking Information / Loans /
Proactive Loan Advisor. Review missing data first, then complete synthetic schedules
on that copy, enter income and a scenario, inspect evidence and compare simulator
outputs. Repeat supported typed/voice requests and verify no confirmation/payment
action appears. Never generate schedules or perform payment experiments on the
workspace database.

## Known limitations and stopping point

Source-helper coupling is intentional to reuse the existing financial methodology
and is covered by loan regressions. Data is internal/synthetic, income is unverified,
external liabilities/household expenses are unknown and burden trend snapshots do
not exist. Partial records produce partial advice. Simulation omits daily accrual,
fees and lender-specific terms, so savings are not guaranteed. Detailed localization
and live provider end-to-end calls are not claimed. No automatic background messaging,
payment, prepayment, transfer, lender/bureau integration, application/disbursement,
schedule adjustment, new provider or UI overhaul was implemented.

Stopped after Phase 3E for review. Payments and other modules were not started.
