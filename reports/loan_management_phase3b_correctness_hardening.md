# VaaniShield 2.0 — Loan Management Phase 3B Correctness Hardening Report

## 1. Scope & Summary

This report documents the targeted correctness hardening of VaaniShield Loan Management Phase 3B following the independent security and correctness audit in `reports/loan_management_phase3b_security_correctness_audit.md`.

All 1 MEDIUM finding, 4 LOW findings, and missing edge-case test coverage items were resolved without modifying the live database (`data/vaanishield.db`), without changing existing provider configurations (Groq `openai/gpt-oss-20b`, Gnani Prisma V3, Gnani Timbre V2.5, dormant Gemini 2.5 Flash), and without introducing new dependencies or Phase 3C features.

---

## 2. Hardening Fixes Implemented

### 2.1 EMI Cluster Suppression — MEDIUM (`services/repayment_intelligence_service.py`)

- **Function**: `_build_emi_clusters`
- **Issue**: Previously used a span-based `seen_spans` / `window_end` suppression heuristic that could suppress distinct overlapping 7-day clusters or fail to compare actual installment membership.
- **Fix**: Replaced the span heuristic with genuine member-set subset comparison using stable installment keys `(loan_ref, installment_number)` stored as `frozenset[tuple[str, int]]` in `emitted_member_sets`. A candidate cluster is suppressed if and only if `any(member_keys <= prev for prev in emitted_member_sets)`.
- **Regression test**: `test_emi_cluster_suppression_retains_distinct_clusters` in `backend/test_loan_phase3b.py` verifies that `2026-12-01` (`VSL-A`), `2026-12-08` (`VSL-B`), and `2026-12-09` (`VSL-C`) produce two distinct retained clusters (`VSL-A`/`VSL-B` for `2026-12-01..2026-12-08` and `VSL-B`/`VSL-C` for `2026-12-08..2026-12-09`).

### 2.2 Customer-Not-Found Exception Mapping — LOW (`services/repayment_intelligence_service.py`)

- **Functions**: `_resolve_customer_id_safe`, `get_portfolio_repayment_intelligence`, `get_loan_repayment_intelligence`
- **Issue**: Missing customers raised `LoanHealthNotFoundError` from the underlying helper rather than `RepaymentIntelligenceNotFoundError`, which could bypass the Phase 3B API route's 404 handler.
- **Fix**: Imported `LoanHealthNotFoundError` and added `_resolve_customer_id_safe(customer_ref)` which catches `LoanHealthNotFoundError` and raises `RepaymentIntelligenceNotFoundError("Customer not found.")`. Both public entrypoints now call `_resolve_customer_id_safe`.
- **Regression test**: `test_unknown_customer_raises_not_found_and_api_returns_404` in `backend/test_loan_phase3b.py` verifies `RepaymentIntelligenceNotFoundError` is raised by the service and `GET /api/v1/me/loans/repayment-intelligence` returns HTTP `404`.

### 2.3 Multi-Loan Repayment Streak Ordering — LOW (`services/repayment_intelligence_service.py`)

- **Functions**: `_analyze_loan_records`, `_build_intelligence_payload`
- **Issue**: Consecutive on-time repayment streaks were previously computed by concatenating per-loan payment lists in `loan_id` order rather than true chronological payment order across the portfolio.
- **Fix**: `_analyze_loan_records` now records `(paid_dt, due_dt, is_on_time)` tuples in `paid_chronological`, and `_build_intelligence_payload` sorts the combined list across all loans by `(item[0], item[1])` before computing `_compute_streak`.
- **Regression test**: `test_multi_loan_chronological_streak_ordering` in `backend/test_loan_phase3b.py` constructs two loans where Loan 1 (lower `loan_id`) has two October on-time payments and Loan 2 (higher `loan_id`) has an older September late payment, verifying `consecutive_on_time_streak == 2` (which would have been `0` under `loan_id` order).

### 2.4 Hindi and Kannada Assistant Localization — LOW (`services/assistant_service.py`)

- **Function**: `_format_repayment_intelligence`
- **Issue**: `Estimates:`, `Data-quality warning:`, and `Recommendation:` lines were emitted in English even when `language` was `hi-IN` or `kn-IN`.
- **Fix**: Added localized prefixes and summary text for `hi-IN` (`अनुमान:`, `डेटा-गुणवत्ता चेतावनी:`, `सिफारिश:`) and `kn-IN` (`ಅಂದಾಜು:`, `ಡೇಟಾ-ಗುಣಮಟ್ಟದ ಎಚ್ಚರಿಕೆ:`, `ಶಿಫಾರಸು:`), preserving `en-IN` formatting and existing language routing.
- **Regression test**: `test_end_to_end_hindi_and_kannada_process_turn_localized` in `backend/test_loan_phase3b.py` executes `AssistantOrchestrator.process_turn()` end-to-end in Hindi and Kannada and verifies localized labels, absence of English warning/estimate/recommendation labels, absence of internal IDs, and zero account-balance mutation.

---

## 3. Additional Edge-Case Coverage (`backend/test_loan_phase3b.py`)

Added tests covering:
- **Late-paid, irregular consistency, missing metadata, and amount mismatch**: `test_late_paid_irregular_missing_metadata_and_amount_mismatch` verifies `late_paid_count == 1`, `consistency_status == "IRREGULAR"`, `unverified_paid_timestamp_count >= 1`, and data-quality warnings for missing `paid_at`, missing `payment_transaction_ref`, and `paid_amount != emi_amount`.
- **`CLOSED` loan exclusion**: `test_closed_loan_excluded_from_monthly_emi_burden` verifies `active_loan_count == 0` and `total_monthly_emi == "0.00"` when loans are `CLOSED`.
- **Non-positive `monthly_income` HTTP API handling**: `test_http_api_non_positive_monthly_income_returns_insufficient_data` verifies `GET /api/v1/me/loans/repayment-intelligence?monthly_income=0` and `monthly_income=-500` return HTTP `200` with `income_ratios.status == "INSUFFICIENT_DATA"`.

---

## 4. Verification Results

All suites were executed after the final edit using `.venv\Scripts\python.exe`:

| Suite | Command | Result |
| --- | --- | --- |
| Phase 3B backend + UI | `.venv\Scripts\python.exe -m unittest backend.test_loan_phase3b frontend.test_loan_phase3b_ui -v` | **12 tests in 8.280s — OK** |
| All 6 loan backend modules | `.venv\Scripts\python.exe -m unittest backend.test_loan_phase1 backend.test_loan_phase2a backend.test_loan_phase2b backend.test_loan_phase2b_security_verification backend.test_loan_phase3a backend.test_loan_phase3b -v` | **40 tests in 15.574s — OK** |
| Full 11-module backend regression | `.venv\Scripts\python.exe -m unittest backend.test_loan_phase3b backend.test_loan_phase3a backend.test_loan_phase2b_security_verification backend.test_loan_phase2b backend.test_loan_phase2a backend.test_loan_phase1 backend.test_customer_routes backend.test_legacy_customer_routes backend.test_card_operations backend.test_auth backend.test_assistant_service -v` | **95 tests in 31.347s — OK** |
| Full 9-module frontend regression | `.venv\Scripts\python.exe -m unittest frontend.test_loan_phase1_ui frontend.test_loan_phase2a_ui frontend.test_loan_phase2b_ui frontend.test_loan_phase3a_ui frontend.test_loan_phase3b_ui frontend.test_api_client frontend.test_sign_out frontend.test_continuous_voice_and_axis_ui frontend.test_responsive_copilot_layout -v` | **52 tests in 70.788s — OK** |

---

## 5. Live Database Preservation Check

Read-only inspection of `data/vaanishield.db` (`file:data/vaanishield.db?mode=ro`) confirmed:
- `customers`: `3`
- `accounts`: `3`
- `loans`: `4`
- `transactions`: `117`
- `account_balance_sum`: `874395.0`
- `loan_outstanding_sum`: `2770000.0`
- `loan_repayments` and `loan_payment_attempts`: absent (unmodified)

