# Loan Management Phase 3C: What-if Loan Simulator

Implemented on top of the inspected Phases 1-3B working tree. No eligibility,
proactive advising, payment execution or provider changes were introduced.

## Inspection and implementation approach

Inspected the schedule, health, repayment-intelligence and payment services;
loan routes/contracts; assistant tools/orchestration; the Loans page and existing
loan tests. Captured initial Git status and source snapshots before editing.
The existing schedule is a Decimal reducing-balance schedule, and payment execution
has separate challenges/confirmations. The simulator never imports or calls those
payment services. The implementation plan was to validate a persisted schedule,
calculate comparisons in memory, expose an authenticated read-only endpoint/tool,
and add native Loans controls with isolated correctness/security regressions.

## Calculation methodology

`services/loan_simulation_service.py` uses Decimal with a local precision of 28,
ROUND_HALF_UP, and paise quantization. Monthly interest is opening principal times
annual percentage rate / 1200, rounded to paise. EMI pays that interest first;
only the remainder reduces principal. An extra monthly contribution is explicitly
modeled as an additional principal contribution after the scheduled EMI. Increasing
EMI by amount or percentage also pays accrued monthly interest first. Amount and
percentage are mutually exclusive; extra contribution can be combined with either.

The baseline exactly replays the unpaid portion of the persisted active schedule,
including its dates and final installment adjustment. Before calculating, the engine
checks the outstanding balance, opening/closing principal continuity, interest,
principal components, installment totals, chronological dates and final zero balance.
Paid installments must form a complete prefix with matching paid amounts/timestamps.
Partial/inconsistent payment records, missing schedules and inconsistent balances
are rejected rather than repaired or silently estimated. A positive outstanding loan
must be ACTIVE. Zero-principal loans return zero totals, no future installments and
no estimated future closure; acceleration inputs on them are rejected.

For each simulated month:

1. Accrue rounded monthly interest on opening principal.
2. Apply the scheduled EMI plus any increase, paying interest before principal.
3. Apply the explicitly entered extra monthly principal contribution.
4. Apply dated principal prepayments eligible for that due date.
5. Cap all payments at the amount needed to close; adjust the final installment.

A dated prepayment applies **after EMI on the first existing due date on or after
its requested date**. It does not create daily accrual or an off-cycle bank quote.
Dates must fall within the remaining schedule. Up to 24 prepayments per strategy
can be compared safely. Unused requested prepayments after an early payoff, including
capped amounts, are reported separately. The monthly breakdown reports actual
simulated EMI, EMI principal, interest, extra principal, prepayment principal and
closing balance, so interest is never mislabeled as principal.

Dates come from the validated persisted schedule, preserving its month-end and
leap-year convention. Each result reports regular monthly contribution, total
remaining interest/repayment, closure date, duration in installments, interest savings
and months saved against baseline. Final-month payments may be lower than the regular
contribution. Principal conservation is tested independently against total repayment
minus total interest. No penalties, fees, daily overdue interest or future rate changes
are modeled. Overdue rows retain original schedule dates: the result is a theoretical
schedule comparison, not a current settlement quotation.

## Input bounds

All request objects forbid unknown fields. Decimal inputs must be finite and amounts
have at most two decimal places. Monetary inputs are bounded at INR 1 billion;
loan rates at 0-100% annually; percentage increases at 1000%; schedules at 600 rows;
comparisons at five submitted strategies plus baseline. Negative inputs, decreased
EMI, monthly contribution greater than initial payoff, total requested prepayments
above outstanding principal and out-of-range prepayment dates are rejected. Stored
financial values are independently checked rather than trusted because the client
selected an owned reference.

## API contract

Authenticated `POST /api/v1/me/loans/{loan_ref}/simulations` resolves the loan through
the existing opaque-reference ownership join. Customer identity comes only from the
server principal. Foreign/missing references return the same 404; unauthenticated
requests return 401. Schema violations return 422; unavailable/inconsistent loan
records or conflicting scenario inputs return 409 with a safe explanation.

Example request (monetary values use decimal strings):

```json
{
  "scenarios": [
    {"name": "Extra monthly", "extra_monthly": "1000.00"},
    {"name": "Higher EMI", "increase_percent": "10.00"},
    {"name": "Principal prepayment", "prepayments": [
      {"amount": "10000.00", "date": "2027-01-31"}
    ]}
  ]
}
```

An empty scenario list requests baseline only. An alternative `increased_emi`
sets a total EMI amount instead of an increase percentage. The response contains
`loan_ref`, explicit `assumptions` and baseline-first `scenarios`. Each scenario
contains `monthly_contribution`, `total_interest`, `total_repayment`, `closure_date`,
`duration_months`, `interest_savings`, `months_saved` and `installments`. Nonzero-loan
results also report `unused_requested_prepayment`. Monetary outputs are two-place
strings, not floating-point approximations. No schedule or payment action is created.

## Assistant integration and security boundary

The internal `simulate_loan` tool accepts only `loan_ref` and scenario inputs, with
customer identity supplied by the existing authenticated tool executor. It invokes
the same read-only engine. A deterministic native handler intercepts loan what-if,
EMI-increase, extra-payment and accelerated-comparison requests before model/payment
routing. It does not add a payment-capable tool to the LLM catalog. It asks for a
specific owned loan or missing numeric inputs instead of inventing a strategy.
Explicit amounts/percentages can produce a baseline comparison; dated prepayments
are directed to the structured form. Multi-strategy comparisons are available in
the API. Existing speech providers and orchestration remain unchanged.

A hypothetical request containing payment wording stays hypothetical. The handler
returns no pending action and never calls the card or EMI proposal path. Ordinary
financial-overview queries and unrelated what-if questions retain existing routing.
The end-to-end orchestrator test verifies that loans, accounts, repayments,
transactions and pending-action tables remain identical. Normal conversation turn
storage remains part of assistant behavior; this is not a mutation of loan records.

## Frontend

The existing Loans page contains a native Loan Simulator expander and form for
extra monthly contribution, increased EMI amount or percentage, and a dated one-time
principal prepayment. It displays baseline versus the entered plan, interest savings,
closure dates, time saved and each monthly breakdown. Assumptions and the prohibition
on treating results as bank-approved changes are visible. Validation errors are
shown before sending malformed values; safe backend rejection reasons are displayed.
No payment controls, new visual framework or frontend redesign was added.

## Files

Existing files extended:

- `backend/main.py`: simulation router registration.
- `services/agent_tools.py`: read-only simulation tool.
- `services/assistant_service.py`: deterministic simulation boundary.
- `frontend/api_client.py`: simulation request method.
- `frontend/app.py`: Loans-page integration.

New files:

- `services/loan_simulation_service.py`
- `services/loan_simulation_assistant.py`
- `backend/loan_simulation_routes.py`
- `frontend/components/loan_simulator.py`
- `backend/test_loan_phase3c.py`
- `frontend/test_loan_phase3c_ui.py`
- `scratch/run_loan3c_checks.py`: isolated full regression runner.

## Verification

- Dedicated final backend/frontend tests: **15 passed** (`loan3c_focused_tests.txt`).
- Existing/new loan modules: **53 passed** in the final loan regression run
  (`loan3c_loan_regressions.txt`).
- General financial-overview routing plus simulator backend: **13 passed**
  (`loan3c_final_routing_tests.txt`).
- Full frontend suite with browser checks: **232 passed**, zero failures/errors/skips
  (`loan3c_frontend_tests.txt`).
- JavaScript voice lifecycle: **48 passed**, zero failures (`loan3c_voice_tests.txt`).
- Full backend final rerun: **703 run, 702 passed, 1 failure, 0 errors/skips**
  (`loan3c_backend_tests.txt`). The sole failure is the unrelated account-provisioning
  contract mismatch reproduced with Phase 3C disabled, described below.

Dedicated coverage includes baseline totals, extra contribution, EMI amount and
percentage increases, dated/multiple prepayments, independent principal conservation,
savings, exact zero-rate duration/closure, month-end/leap-year dates, half-up ties,
final installments, zero principal, paid prefixes, inconsistent data, excessive or
malformed inputs, ownership, authentication, API/tool read-only behavior, real
orchestrator payment boundaries, and native form validation/error handling.

An unrelated account-provisioning contract test fails because an account-list
response includes `account_ref` but the provisioning response comparison does not.
It also fails with the new routes removed and simulation handler disabled in the
test process (`loan3c_existing_account_contract_check.txt`). No account-provisioning
code or test was changed to hide it. The initial full run also caught overly broad
simulation intent matching; that Phase 3C regression was fixed and separately
verified against the original financial-overview regression test.

## Database safety and preservation

Tests use disposable SQLite databases. The full-suite runner copies the workspace
database and patches database/seed/KYC roots before initialization and test loading.
The engine itself uses a SQLite query-only connection and a consistent read
transaction; it issues no DML, schedule generation or migration. No schema changes
are required or applied for Phase 3C. Direct service/API/tool tests compare complete
database dumps before/after simulation. Assistant tests separately allow normal
conversation persistence while verifying protected financial/action tables.

The preservation scan checks **1,415 baseline files**, with no missing files and only
the five intended existing source files modified. Workspace database and KYC file
hashes match the baseline; existing credentials/passwords/provider settings remain
unchanged. Python AST validation and `git diff --check` pass. See
`loan3c_preservation.json`, `loan3c_incremental_diff.txt` and
`loan3c_final_git_status.txt`. Existing modified and untracked work remains intact.
No stage, commit, push, reset, clean, revert, deletion, deployment, live database
migration or live payment was performed.

## Reproduction and limitations

```powershell
.\.venv\Scripts\python.exe -m unittest backend.test_loan_phase3c.SimulationTests frontend.test_loan_phase3c_ui
.\.venv\Scripts\python.exe -m unittest backend.test_loan_phase1 backend.test_loan_phase2a backend.test_loan_phase2b backend.test_loan_phase2b_security_verification backend.test_loan_phase3a backend.test_loan_phase3b backend.test_loan_phase3c
.\.venv\Scripts\python.exe scratch/run_loan3c_checks.py backend
$env:VAANISHIELD_RUN_BROWSER_TESTS='1'
.\.venv\Scripts\python.exe scratch/run_loan3c_checks.py frontend
node --test frontend/test_voice_lifecycle.js
```

The loan-only run uses canonical `backend.*` module names, matching the full runner.
An earlier top-level discovery run had a multilingual confirmation failure; the final
canonical 53-test run and full backend run pass that test.

The full runner excludes the existing standalone live Prisma/Timbre probes, not
unit-test suites. No live provider calls are required. To manually exercise the UI,
use the disposable backend-copy launcher described in the existing card report,
point a separate frontend process to that copy, generate a schedule there if absent,
and open Banking Information / Loans / Loan Simulator. Never start manual payment
or schedule-generation tests against the workspace database.

The engine intentionally requires consistent persisted schedules; it does not repair
legacy/missing data or infer undocumented bank terms. Multiple dated prepayments
and up to five strategies are supported through the API, while the UI compares the
baseline with one configurable plan. Native numeric assistant phrases are currently
English; existing language/voice infrastructure is preserved. This milestone does
not implement eligibility, proactive advising, actual payment changes or lender
approval. Stop after Phase 3C.
