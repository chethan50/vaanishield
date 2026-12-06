# VaaniShield 2.0 — Loan Management Phase 3B Security & Correctness Audit (Read-Only)

**Audit Date:** `2026-11-15T01:38:58+05:30`  
**Audit Mode:** Independent, read-only code-level audit. No source files or live database state were modified.

---

## 1. Executive Summary & Overall Assessment

Phase 3B (**Repayment Intelligence**) is soundly architected with strong `Decimal` financial arithmetic, strict customer isolation, opaque `loan_ref` addressing, read-only assistant boundaries, and deterministic offline Phase 2B test isolation.

No **CRITICAL** or **HIGH** vulnerabilities were found. Five **MEDIUM** / **LOW** correctness, error-handling, localization, and test-coverage findings were identified and documented below with exact references, reproducible evidence, and recommended fixes.

---

## 2. Audit Focus Area Classifications

| # | Focus Area | Severity | Primary Source References |
|---|---|---|---|
| 1 | Decimal precision & financial calculation correctness | **NO ISSUE** | `services/repayment_intelligence_service.py` (`QUANT_2`, `_dec`, `_money_str`, `_build_intelligence_payload`) |
| 2 | Date-window boundaries for 30/60/90-day obligations | **NO ISSUE** | `services/repayment_intelligence_service.py` (`_within_days`, L335–L343) |
| 3 | Seven-day EMI cluster calculations | **MEDIUM** | `services/repayment_intelligence_service.py` (`_build_emi_clusters`, L242–L275) |
| 4 | On-time repayment & overdue classification | **LOW** | `services/repayment_intelligence_service.py` (`_analyze_loan_records` L149–L212, `_build_intelligence_payload` L397–L435) |
| 5 | Missing schedules & inconsistent repayment records | **NO ISSUE** | `services/repayment_intelligence_service.py` (`_analyze_loan_records`, L119–L220) |
| 6 | Explicit monthly-income handling | **NO ISSUE** | `services/repayment_intelligence_service.py` (`_validate_explicit_income` L90–L99, L437–L465) |
| 7 | Customer isolation & API authentication | **LOW** | `backend/customer_routes.py` (L345–L382), `services/repayment_intelligence_service.py` (L682, L707) |
| 8 | Read-only assistant tool boundaries | **NO ISSUE** | `services/agent_tools.py` (L302–L310, L1026–L1051), `services/assistant_service.py` |
| 9 | English, Hindi & Kannada routing & formatting | **LOW** | `services/assistant_service.py` (`RuleBasedIntentRouter.RULES` L3386, `_format_repayment_intelligence` L6900–L6972) |
| 10 | Test isolation fixes in Phase 2B tests | **NO ISSUE** | `backend/test_loan_phase2b.py` (L366–L367), `backend/test_loan_phase2b_security_verification.py` (L576–L577) |
| 11 | Edge-case test coverage | **LOW** | `backend/test_loan_phase3b.py`, `frontend/test_loan_phase3b_ui.py` |

---

## 3. Detailed Findings

### Finding 1 — [MEDIUM] Overlapping 7-Day EMI Cluster Suppression Drops Distinct Downstream Clusters
- **Location**: `services/repayment_intelligence_service.py` — `_build_emi_clusters` (L260–L261)
- **Code**:
  ```python
  if clusters and start_dt <= date.fromisoformat(clusters[-1]["window_end"]) and len(members) <= clusters[-1]["installment_count"]:
      continue
  ```
- **Issue**: If an earlier cluster ends on `D` with `k` installments and a subsequent distinct cluster starts on `D` (or `<= D`) covering a new installment beyond `D` with `<= k` installments, the condition treats the new cluster as a subset and suppresses it, even though its member set is not a subset of the prior cluster.
- **Reproducible Evidence** (executed read-only):
  - Input installments: `2026-12-01` (`VSL-A`), `2026-12-08` (`VSL-B`), `2026-12-09` (`VSL-C`).
  - Observed output: `[{'window_start': '2026-12-01', 'window_end': '2026-12-08', 'installment_count': 2, 'distinct_loan_count': 2, 'loan_refs': ['VSL-A', 'VSL-B'], 'total_amount': '2000.00'}]` — the `[2026-12-08, 2026-12-09]` cluster containing `VSL-C` is omitted.
- **Recommended Fix**: Track the member key set `(loan_ref, installment_number)` of each emitted cluster and skip a candidate only when `candidate_member_keys <= previous_member_keys` (true subset check).

---

### Finding 2 — [LOW] Customer-Not-Found Exception Type Mismatch Between Service and API Routes
- **Location**:
  - `services/repayment_intelligence_service.py` — `get_portfolio_repayment_intelligence` (L682), `get_loan_repayment_intelligence` (L707)
  - `services/loan_health_service.py` — `_resolve_customer_id` (L71)
  - `backend/customer_routes.py` — `my_portfolio_repayment_intelligence` (L357), `my_single_loan_repayment_intelligence` (L375)
- **Issue**: `_resolve_customer_id(customer_ref)` raises `LoanHealthNotFoundError`, whereas the FastAPI endpoints catch `RepaymentIntelligenceNotFoundError`. If a non-existent `customer_ref` is passed, `LoanHealthNotFoundError` escapes uncaught instead of mapping to HTTP `404`.
- **Reproducible Evidence** (executed read-only):
  - `get_portfolio_repayment_intelligence("nonexistent-customer-ref")` raised `LoanHealthNotFoundError` (`is_LoanHealthNotFoundError: True`), which is not a subclass of `RepaymentIntelligenceNotFoundError`.
- **Recommended Fix**: Catch `LoanHealthNotFoundError` inside `_resolve_customer_id` wrapper or in `get_portfolio_repayment_intelligence` / `get_loan_repayment_intelligence` and re-raise `RepaymentIntelligenceNotFoundError("Customer not found.")`.

---

### Finding 3 — [LOW] Multi-Loan Consecutive On-Time Streak Uses Loan Order Instead of Payment Date Order
- **Location**: `services/repayment_intelligence_service.py` — `_analyze_loan_records` (L145, L181–L186), `_build_intelligence_payload` (L414–L415)
- **Issue**: `combined_chronological = [flag for a in loan_analyses for flag in a["paid_chronological"]]` concatenates per-loan boolean lists in `loan_id` order rather than sorting verified payments across all loans by `(paid_dt, due_dt)`. In a multi-loan portfolio with mixed on-time/late payments, `consecutive_on_time_streak` reflects the last loan in `loan_id` order rather than the most recent chronological payments.
- **Recommended Fix**: Store `(paid_dt, due_dt, is_on_time)` tuples in `paid_chronological`, merge and sort by `(paid_dt, due_dt)` across loans, and pass the sorted boolean flags to `_compute_streak`.

---

### Finding 4 — [LOW] Assistant Detail Lines Remain English in Hindi / Kannada Responses
- **Location**: `services/assistant_service.py` — `_format_repayment_intelligence` (L6965–L6971)
- **Issue**: While the primary 3 summary lines are localized for `en-IN`, `hi-IN`, and `kn-IN`, the appended `Estimates:`, `Data-quality warning:`, and `Recommendation:` prefixes and service-generated English text are emitted verbatim without localized prefixes/templates.
- **Recommended Fix**: Use `AssistantOrchestrator._localized(...)` for the `Estimates:`, `Data-quality warning:`, and `Recommendation:` prefixes (and localized summary templates for `hi-IN` / `kn-IN`).

---

### Finding 5 — [LOW] Edge-Case Test Coverage Gaps in `backend/test_loan_phase3b.py`
- **Location**: `backend/test_loan_phase3b.py`
- **Issue**: Core behaviors are well-tested (`5/5` Phase 3B tests pass; `88/88` backend and `52/52` frontend regression suites pass), but the following implemented branches lack dedicated assertions:
  1. Late-paid installment (`status='PAID'` with `paid_at > due_date`) producing `consistency_status='IRREGULAR'` and fractional `on_time_repayment_rate_pct`.
  2. Data-quality warnings for `PAID` records missing `paid_at` / `payment_transaction_ref` or where `paid_amount != emi_amount`.
  3. End-to-end `AssistantOrchestrator.process_turn(...)` execution in `hi-IN` and `kn-IN` (currently `test_loan_phase3b.py` tests `RuleBasedIntentRouter.route()` for HI/KN and `process_turn()` for EN only).
  4. `CLOSED` loan exclusion from `monthly_emi_burden.total_monthly_emi`.
  5. API query parameter edge cases (`?monthly_income=0` and `?monthly_income=-500` via HTTP).
- **Recommended Fix**: Add unit/integration assertions for these 5 edge cases in `backend/test_loan_phase3b.py`.

---

## 4. Verified Non-Issues (No Defect Found)

1. **Decimal Precision**: All monetary sums, EMI totals, 30/60/90d obligations, and ratios use `Decimal` with `ROUND_HALF_UP` to `0.01`; no float arithmetic is used in financial calculations.
2. **30/60/90-Day Date Windows**: `_within_days` strictly evaluates `ref_date <= due_date <= ref_date + timedelta(days=days)`, cleanly separating `OVERDUE` (`due_date < ref_date`) from upcoming obligations and excluding `PAID` / `WAIVED`.
3. **Explicit Monthly Income**: `_validate_explicit_income` omits income ratios (`INSUFFICIENT_DATA`) for `None`, `""`, non-numeric, `0`, and negative values; `income_inferred_from_balances` is always `False`.
4. **Customer Isolation & Auth**: All endpoints require `get_authenticated_principal`, scope by `_customer_id(principal)` and `_resolve_customer_loan`, return `404` on foreign `loan_ref` and `401` when unauthenticated, register `/loans/repayment-intelligence` before `/loans/{loan_ref}`, and emit zero internal numeric IDs.
5. **Read-Only Assistant Boundaries**: `get_repayment_intelligence` never mutates balances/schedules or creates `PendingAction` challenges.
6. **Phase 2B Test Isolation**: Both `backend/test_loan_phase2b.py` and `backend/test_loan_phase2b_security_verification.py` deterministically patch `services.assistant_service.create_llm_provider` to `None`, eliminating live Groq network flakiness.

