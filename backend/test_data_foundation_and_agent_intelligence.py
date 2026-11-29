"""Comprehensive tests for VaaniShield Data Foundation and Agent Intelligence Remediation.

Covers:
- Rich synthetic dataset generation, idempotency, customer differentiation, ledger reconciliation,
  reversal linkage, status & payment-method completeness, and isolated fraud ground truth.
- Time-aware IST financial intelligence across all 7 reporting periods, data completeness statuses,
  reversal/failed/pending exclusion, and data-grounded savings recommendations.
- Multi-intent orchestration, transaction+risk association, and fraud scenarios.
- Independent scam detection across English, Hindi, Kannada, and code-mixed fixtures.
- Multi-step UPI investigation (matching, non-matching, empty, multi-match, card safety).
- Support-ticket lifecycle (draft, review, confirm, duplicate prevention, existing ticket retrieval,
  expired confirmation, ambiguous 'yes', and rate-limit recovery).
- Multilingual parity across English, Hindi, Kannada, En-Kn, and Hi-En.

Strictly offline: uses disposable SQLite databases and mocked LLM providers.
Never touches data/vaanishield.db or makes live external API calls.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest
from services import (
    banking_service,
    customer_support_service,
    database,
    financial_advisor,
    financial_intelligence,
    payment_fraud_engine,
    payment_investigation_service,
    scam_risk_engine,
    seed_data,
    support_draft_service,
)
from services.assistant_service import (
    AssistantOrchestrator,
    _is_failed_transaction_list_request,
    _is_multi_tx_risk_query,
    _is_upi_security_investigation_request,
    _required_tools_for_question,
)
from services.llm_interfaces import LLMRateLimited, LLMResponse, LLMToolCall
from services.principal import CustomerPrincipal


def _principal(customer_key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        customer_key=customer_key,
        session_id=uuid4(),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=30),
    )


class ScriptedToolLLM:
    provider_name = "mock-llm"
    model_name = "mock-foundation"

    def __init__(self, final_text: str = "Verified response.", *, raise_rate_limit: bool = False):
        self.final_text = final_text
        self.raise_rate_limit = raise_rate_limit
        self.calls = []

    def generate(self, messages, tools=(), **kwargs):
        self.calls.append({"messages": messages, "tools": [t.name for t in tools], "kwargs": kwargs})
        if self.raise_rate_limit:
            raise LLMRateLimited("Simulated upstream provider 429 rate limit.")
        already_called = {m.tool_name for m in messages if m.role == "tool" and m.tool_name}
        required = set(kwargs.get("required_tools") or ())
        to_call = [t for t in tools if (not required or t.name in required) and t.name not in already_called]
        if to_call and not already_called:
            return LLMResponse(
                text="",
                tool_calls=tuple(
                    LLMToolCall(call_id=f"c_{i}_{t.name}", name=t.name, arguments={})
                    for i, t in enumerate(to_call, start=1)
                ),
            )
        return LLMResponse(text=self.final_text, tool_calls=())


def _turn(
    orch: AssistantOrchestrator,
    principal: CustomerPrincipal,
    text: str,
    conversation_id=None,
    response_language: str | None = None,
):
    req = AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language=response_language,
    )
    return orch.process_turn(principal, req)


class DataFoundationAndAgentIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "data-foundation-test.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.env_patch = patch.dict(
            os.environ,
            {
                "VAANISHIELD_DEMO_SESSION_SECRET": "data-foundation-secret-at-least-32-bytes",
                "VAANISHIELD_DEMO_COOKIE_SECURE": "false",
                "VAANISHIELD_ENABLE_DEMO_SESSION": "true",
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        seed_data.seed_database(reset=False, rich=True)

        self.arjun = _principal("demo-arjun")
        self.priya = _principal("demo-priya")
        self.rahul = _principal("demo-rahul")
        self.arjun_id = banking_service.get_customer_profile_by_key("demo-arjun")["customer_id"]
        self.priya_id = banking_service.get_customer_profile_by_key("demo-priya")["customer_id"]
        self.rahul_id = banking_service.get_customer_profile_by_key("demo-rahul")["customer_id"]
        self.orch = AssistantOrchestrator(llm_provider=ScriptedToolLLM())

    # =========================================================================
    # 1. DATABASE & SYNTHETIC DATASET TESTS
    # =========================================================================

    def test_db_dataset_richness_idempotency_differentiation_reconciliation_and_ground_truth_isolation(self):
        conn = database.get_connection()
        try:
            # 1a. Arjun has 150–200 transactions spanning Aug 1 – Nov 27, 2026
            arjun_stats = conn.execute(
                """
                SELECT COUNT(*) AS cnt, MIN(t.transaction_date) AS min_dt, MAX(t.transaction_date) AS max_dt
                FROM transactions t JOIN accounts a ON a.account_id = t.account_id
                WHERE a.customer_id = ?
                """,
                (self.arjun_id,),
            ).fetchone()
            self.assertGreaterEqual(arjun_stats["cnt"], 150)
            self.assertLessEqual(arjun_stats["cnt"], 200)
            self.assertTrue(str(arjun_stats["min_dt"]).startswith("2026-08-01"))
            self.assertTrue(str(arjun_stats["max_dt"]).startswith("2026-11-27"))

            # 1b. All 5 payment methods, all 4 statuses, all 10 required categories present for Arjun
            methods = {
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT pm.payment_method
                    FROM transaction_payment_metadata pm
                    JOIN transactions t ON t.transaction_id = pm.transaction_id
                    JOIN accounts a ON a.account_id = t.account_id
                    WHERE a.customer_id = ?
                    """,
                    (self.arjun_id,),
                ).fetchall()
            }
            self.assertTrue({"UPI", "IMPS", "NEFT", "DEBIT_CARD", "CREDIT_CARD"}.issubset(methods))

            statuses = {
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT t.status
                    FROM transactions t JOIN accounts a ON a.account_id = t.account_id
                    WHERE a.customer_id = ?
                    """,
                    (self.arjun_id,),
                ).fetchall()
            }
            self.assertTrue({"SUCCESS", "PENDING", "FAILED", "REVERSED"}.issubset(statuses))

            categories = {
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT t.category
                    FROM transactions t JOIN accounts a ON a.account_id = t.account_id
                    WHERE a.customer_id = ?
                    """,
                    (self.arjun_id,),
                ).fetchall()
            }
            expected_cats = {
                "GROCERIES", "FOOD", "UTILITIES", "SHOPPING", "TRAVEL",
                "HEALTHCARE", "BILLS", "TRANSFERS", "ENTERTAINMENT", "OTHER",
            }
            self.assertTrue(expected_cats.issubset(categories))

            # 1c. Reversal linkage exists and points to REVERSED original
            rev_row = conn.execute(
                """
                SELECT r.transaction_id AS rev_id, r.amount AS rev_amt, r.status AS rev_status,
                       o.transaction_id AS orig_id, o.amount AS orig_amt, o.status AS orig_status
                FROM transactions r
                JOIN transactions o ON o.transaction_id = r.reversal_of_transaction_id
                WHERE r.reference_id = 'VS-RICH-ARJUN-SCEN08-REV'
                """
            ).fetchone()
            self.assertIsNotNone(rev_row)
            self.assertEqual(rev_row["orig_status"], "REVERSED")
            self.assertEqual(rev_row["rev_status"], "SUCCESS")
            self.assertEqual(rev_row["rev_amt"], rev_row["orig_amt"])

            # 1d. Customer differentiation & isolation
            counts_by_cust = {
                r["customer_key"]: r["cnt"]
                for r in conn.execute(
                    """
                    SELECT c.customer_key, COUNT(t.transaction_id) AS cnt
                    FROM customers c
                    JOIN accounts a ON a.customer_id = c.customer_id
                    JOIN transactions t ON t.account_id = a.account_id
                    GROUP BY c.customer_key
                    """
                ).fetchall()
            }
            self.assertNotEqual(counts_by_cust["demo-arjun"], counts_by_cust["demo-priya"])
            self.assertNotEqual(counts_by_cust["demo-priya"], counts_by_cust["demo-rahul"])

            # 1e. Ledger reconciliation for every customer
            for r in conn.execute("SELECT account_id, opening_balance, balance FROM accounts").fetchall():
                expected = seed_data.compute_reconciled_balance(
                    conn.cursor(), int(r["account_id"]), Decimal(str(r["opening_balance"]))
                )
                self.assertEqual(Decimal(str(r["balance"])).quantize(Decimal("0.01")), expected)

            # 1f. Ground-truth labels are stored ONLY in synthetic_fraud_ground_truth (not descriptions or metadata)
            gt_count = conn.execute("SELECT COUNT(*) FROM synthetic_fraud_ground_truth").fetchone()[0]
            self.assertGreaterEqual(gt_count, 10)
            leaked_desc = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE description LIKE '%SYNTHETIC%' OR description LIKE '%ground_truth%'"
            ).fetchone()[0]
            self.assertEqual(leaked_desc, 0)
            leaked_meta = conn.execute(
                "SELECT COUNT(*) FROM transaction_payment_metadata WHERE synthetic_scenario IS NOT NULL"
            ).fetchone()[0]
            self.assertEqual(leaked_meta, 0)

            total_before = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        finally:
            conn.close()

        # 1g. Idempotency: re-running enrich_synthetic_dataset creates 0 duplicates and preserves records
        res2 = seed_data.enrich_synthetic_dataset()
        self.assertEqual(res2["transactions_inserted"], 0)
        conn = database.get_connection()
        try:
            total_after = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            self.assertEqual(total_after, total_before)
        finally:
            conn.close()

    # =========================================================================
    # 2. TIME-AWARE FINANCIAL INTELLIGENCE TESTS
    # =========================================================================

    def test_financial_reporting_periods_ist_boundaries_and_completeness(self):
        ref_day = date(2026, 11, 27)

        # Verify all 7 reporting periods resolve accurately in Asia/Kolkata
        p_this = financial_intelligence.resolve_reporting_period("this_month", as_of_date=ref_day)
        self.assertEqual((p_this["period_start"], p_this["period_end"]), ("2026-11-01", "2026-11-27"))

        p_last = financial_intelligence.resolve_reporting_period("last_month", as_of_date=ref_day)
        self.assertEqual((p_last["period_start"], p_last["period_end"]), ("2026-10-01", "2026-10-31"))

        p_3m = financial_intelligence.resolve_reporting_period("last_three_months", as_of_date=ref_day)
        self.assertEqual((p_3m["period_start"], p_3m["period_end"]), ("2026-09-01", "2026-11-27"))

        p_6m = financial_intelligence.resolve_reporting_period("last_six_months", as_of_date=ref_day)
        self.assertEqual((p_6m["period_start"], p_6m["period_end"]), ("2026-06-01", "2026-11-27"))

        p_fy = financial_intelligence.resolve_reporting_period("this_financial_year", as_of_date=ref_day)
        self.assertEqual((p_fy["period_start"], p_fy["period_end"]), ("2026-04-01", "2026-11-27"))

        p_prev_fy = financial_intelligence.resolve_reporting_period("previous_financial_year", as_of_date=ref_day)
        self.assertEqual((p_prev_fy["period_start"], p_prev_fy["period_end"]), ("2025-04-01", "2026-03-31"))

        p_custom = financial_intelligence.resolve_reporting_period(
            start_date="2026-09-10", end_date="2026-10-20", as_of_date=ref_day
        )
        self.assertEqual((p_custom["period_start"], p_custom["period_end"]), ("2026-09-10", "2026-10-20"))

        # Three-month summary covers Sep, Oct, Nov 2026 (NOT November only!)
        s_3m = financial_intelligence.get_period_financial_summary(
            self.arjun_id, period_key="last_three_months", as_of_date=ref_day
        )
        self.assertEqual(s_3m["data_completeness_status"], "COMPLETE")
        self.assertEqual(len(s_3m["monthly_spending"]), 3)
        self.assertGreater(s_3m["total_successful_debits"], 0)
        self.assertGreater(s_3m["total_successful_credits"], 0)
        self.assertIsNotNone(s_3m["biggest_spending_category"])
        self.assertGreater(len(s_3m["category_totals"]), 5)
        self.assertGreater(len(s_3m["top_merchants"]), 0)
        self.assertGreaterEqual(s_3m["excluded_pending_count"], 2)
        self.assertGreaterEqual(s_3m["excluded_failed_count"], 1)
        self.assertGreaterEqual(s_3m["reversed_entry_count"], 2)

        # Six-month summary starts June 1 -> history starts Aug 1 -> PARTIAL_HISTORY disclosed!
        s_6m = financial_intelligence.get_period_financial_summary(
            self.arjun_id, period_key="last_six_months", as_of_date=ref_day
        )
        self.assertEqual(s_6m["data_completeness_status"], "PARTIAL_HISTORY")
        self.assertFalse(s_6m["is_complete_period"])
        self.assertIn("2026-08-01", s_6m["missing_history_note"])

        # Previous FY (Apr 2025 – Mar 2026) -> NO_MATCHING_TRANSACTIONS disclosed!
        s_prev_fy = financial_intelligence.get_period_financial_summary(
            self.arjun_id, period_key="previous_financial_year", as_of_date=ref_day
        )
        self.assertEqual(s_prev_fy["data_completeness_status"], "NO_MATCHING_TRANSACTIONS")
        self.assertEqual(s_prev_fy["matching_record_count"], 0)
        self.assertIn("2026-08-01", s_prev_fy["missing_history_note"])

        # Data-grounded savings recommendations across last 3 months
        budget = financial_advisor.generate_budget_recommendations(
            self.arjun_id, period_key="last_three_months", as_of_date=ref_day
        )
        self.assertEqual(budget["data_completeness_status"], "COMPLETE")
        self.assertGreaterEqual(len(budget["recommendations"]), 3)
        self.assertIn(s_3m["biggest_spending_category"]["category"], " ".join(budget["recommendations"]))

    def test_financial_prompt_three_months_balance_unusual_and_savings(self):
        prompt = (
            "Show my current account balance, summarize my spending over the last three months, "
            "identify unusual transactions, and suggest three ways I can improve my savings."
        )
        res = _turn(self.orch, self.arjun, prompt, response_language="en-IN")
        executed = {r.tool_name for r in res.tool_results}
        self.assertIn("get_account_balance", executed)
        self.assertIn("get_spending_summary", executed)
        self.assertIn("detect_unusual_spending", executed)
        self.assertIn("generate_budget_recommendations", executed)
        self.assertIn("2026-09-01", res.assistant_text)
        self.assertIn("2026-11-27", res.assistant_text)
        self.assertIn("Biggest spending category:", res.assistant_text)
        self.assertIn("Monthly breakdown:", res.assistant_text)
        self.assertIn("September 2026", res.assistant_text)
        self.assertIn("October 2026", res.assistant_text)
        self.assertIn("November 2026", res.assistant_text)
        self.assertIsNone(res.pending_action)

    # =========================================================================
    # 3. FRAUD DETECTION & MULTI-INTENT ORCHESTRATION TESTS
    # =========================================================================

    def test_fraud_scenarios_scoring_and_exact_displayed_to_assessed_correspondence(self):
        # Verify payment fraud engine differentiates benign vs suspicious patterns cleanly
        conn = database.get_connection()
        try:
            ref_map = {
                r["reference_id"]: r["transaction_ref"]
                for r in conn.execute(
                    """
                    SELECT t.reference_id, p.transaction_ref
                    FROM transactions t
                    JOIN transaction_public_refs p ON p.transaction_id = t.transaction_id
                    WHERE t.reference_id LIKE 'VS-RICH-ARJUN-SCEN%'
                    """
                ).fetchall()
            }
        finally:
            conn.close()

        # Benign normal grocery & small new merchant stay LOW
        res_groc = payment_investigation_service.assess_payment_transaction(
            self.arjun, ref_map["VS-RICH-ARJUN-SCEN01-B"]
        )
        self.assertEqual(res_groc["assessment"]["severity"], "LOW")
        self.assertFalse(res_groc["assessment"]["is_confirmed_fraud"])

        res_small_new = payment_investigation_service.assess_payment_transaction(
            self.arjun, ref_map["VS-RICH-ARJUN-SCEN02"]
        )
        self.assertEqual(res_small_new["assessment"]["severity"], "LOW")

        # Rapid UPI burst & suspicious ₹8,000 UPI pattern get elevated HIGH/CRITICAL scores
        res_rapid = payment_investigation_service.assess_payment_transaction(
            self.arjun, ref_map["VS-RICH-ARJUN-SCEN04-C"]
        )
        self.assertIn(res_rapid["assessment"]["severity"], {"HIGH", "CRITICAL"})
        self.assertFalse(res_rapid["assessment"]["is_confirmed_fraud"])

        res_8k = payment_investigation_service.assess_payment_transaction(
            self.arjun, ref_map["VS-RICH-ARJUN-SCEN10-8000"]
        )
        self.assertIn(res_8k["assessment"]["severity"], {"HIGH", "CRITICAL"})
        self.assertGreaterEqual(res_8k["assessment"]["risk_score"], 45)

        # Multi-intent: last 5 transactions + suspicious check returns complete fields & exact refs
        res = _turn(
            self.orch,
            self.arjun,
            "Show my last five transactions and check whether any of them look suspicious. Explain why you flagged them.",
            response_language="en-IN",
        )
        self.assertIn("Recent transactions:", res.assistant_text)
        self.assertIn("Transaction risk assessment:", res.assistant_text)
        self.assertIn("all 5 displayed transaction(s)", res.assistant_text)
        self.assertIsNotNone(res.transaction_risk_assessment)
        self.assertIsNone(res.pending_action)

    # =========================================================================
    # 4. INDEPENDENT SCAM DETECTION TESTS (EN, HI, KN)
    # =========================================================================

    def test_scam_detection_bank_manager_otp_failed_upi_independent_of_tx_lookup(self):
        prompt = (
            "I received a call from someone claiming to be my bank manager. "
            "They are asking for my OTP to reverse a failed UPI payment. "
            "Check whether this is a scam and help me report the incident."
        )
        self.assertFalse(_is_failed_transaction_list_request(prompt))
        self.assertEqual(_required_tools_for_question(prompt), frozenset({"assess_current_scam_message"}))

        res = _turn(self.orch, self.arjun, prompt, response_language="en-IN")
        self.assertIsNotNone(res.scam_assessment)
        self.assertEqual(res.scam_assessment.risk_level, "CRITICAL")
        cats = {i.category for i in res.scam_assessment.indicators}
        self.assertIn("credential_request", cats)
        self.assertIn("authority_impersonation", cats)
        self.assertIn("account_threat", cats)

        text = res.assistant_text
        self.assertIn("CRITICAL", text)
        self.assertIn("caller identity has not been verified", text)
        self.assertIn("Never share your OTP", text)
        self.assertIn("Transaction evidence check (separate from scam analysis):", text)
        self.assertIn("Incident report status: No support ticket or incident report has been created yet", text)
        self.assertIsNone(res.pending_action)

    def test_scam_detection_hindi_kannada_and_remote_access_fixtures(self):
        # Hindi bank impersonation + OTP + failed UPI reversal
        hi_res = scam_risk_engine.analyze_scam_text(
            "मुझे किसी का कॉल आया जो खुद को बैंक मैनेजर बता रहा था। वह विफल यूपीआई भुगतान रिवर्स करने के लिए मेरा ओटीपी मांग रहा है।"
        )
        self.assertIn(hi_res.risk_level.value, {"HIGH", "CRITICAL"})
        self.assertTrue(any(i.category == "authority_impersonation" for i in hi_res.indicators))

        # Kannada bank impersonation + OTP + failed UPI reversal
        kn_res = scam_risk_engine.analyze_scam_text(
            "ಬ್ಯಾಂಕ್ ಮ್ಯಾನೇಜರ್ ಎಂದು ಹೇಳಿಕೊಂಡು ಕರೆ ಮಾಡಿದರು. ವಿಫಲ ಯುಪಿಐ ಪಾವತಿ ರಿವರ್ಸ್ ಮಾಡಲು ನನ್ನ ಒಟಿಪಿ ಕೇಳುತ್ತಿದ್ದಾರೆ."
        )
        self.assertIn(kn_res.risk_level.value, {"HIGH", "CRITICAL"})
        self.assertTrue(any(i.category == "credential_request" for i in kn_res.indicators))

        # Remote access app request
        ra_res = scam_risk_engine.analyze_scam_text(
            "Caller claiming to be customer support told me to install AnyDesk immediately to refund my UPI payment."
        )
        self.assertIn(ra_res.risk_level.value, {"HIGH", "CRITICAL"})
        self.assertTrue(any(i.category == "remote_access_request" for i in ra_res.indicators))

    # =========================================================================
    # 5. MULTI-STEP UPI INVESTIGATION & ACCOUNT/CARD SECURITY TESTS
    # =========================================================================

    def test_upi_investigation_8000_match_nonmatch_empty_and_multimatch(self):
        prompt = (
            "I noticed a suspicious UPI transaction of ₹8,000. Check my recent UPI transactions, "
            "tell me whether my account or card could be at risk, help me secure my card if necessary, "
            "and prepare a complaint."
        )
        self.assertTrue(_is_upi_security_investigation_request(prompt))

        # 5a. Exact ₹8,000 match on Arjun (Metro Digital Collect)
        cards_before = banking_service.get_card_details(self.arjun_id)
        cases_before = len(customer_support_service.list_support_cases(self.arjun)["items"])
        res = _turn(self.orch, self.arjun, prompt, response_language="en-IN")
        executed = [r.tool_name for r in res.tool_results]
        self.assertIn("get_recent_transactions", executed)
        self.assertIn("assess_transaction_risk", executed)
        self.assertIn("get_card_details", executed)
        self.assertIn("propose_support_ticket", executed)
        self.assertIn("Metro Digital Collect", res.assistant_text)
        self.assertIn("₹8,000.00", res.assistant_text)
        self.assertIn("No card has been blocked automatically", res.assistant_text)
        self.assertIn("does **not by itself prove that your debit or credit card details were compromised**", res.assistant_text)
        self.assertIn("no support ticket has been created yet", res.assistant_text.lower())
        # Must NOT auto-block any card or auto-create any support ticket
        self.assertEqual(banking_service.get_card_details(self.arjun_id), cards_before)
        self.assertEqual(len(customer_support_service.list_support_cases(self.arjun)["items"]), cases_before)
        self.assertIsNotNone(res.pending_action)

        # 5b. Non-matching ₹8,000 on Priya (has UPI transactions, 0 matching ₹8,000)
        res_nomatch = _turn(self.orch, self.priya, prompt, response_language="en-IN")
        self.assertIn("0 matching UPI transactions found", res_nomatch.assistant_text)
        self.assertIn("No fraud has been confirmed", res_nomatch.assistant_text)
        self.assertIsNone(res_nomatch.pending_action)

        # 5b2. Empty UPI history -> discloses 0 UPI transactions inspected cleanly
        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE transaction_payment_metadata
                SET payment_method = 'NEFT'
                WHERE transaction_id IN (
                    SELECT t.transaction_id FROM transactions t
                    JOIN accounts a ON a.account_id = t.account_id
                    WHERE a.customer_id = ?
                )
                """,
                (self.priya_id,),
            )
            conn.execute(
                """
                UPDATE transactions
                SET description = 'Bank transfer', merchant = 'Bank Transfer'
                WHERE account_id IN (SELECT account_id FROM accounts WHERE customer_id = ?)
                """,
                (self.priya_id,),
            )
            conn.commit()
        finally:
            conn.close()
        res_empty_upi = _turn(self.orch, self.priya, prompt, response_language="en-IN")
        self.assertIn("0 transaction(s) inspected", res_empty_upi.assistant_text)
        self.assertIn("0 matching UPI transactions found", res_empty_upi.assistant_text)
        self.assertIsNone(res_empty_upi.pending_action)

        # 5c. Multiple ₹8,000 UPI matches -> lists all matches and asks which one (no draft submitted)
        conn = database.get_connection()
        try:
            acct_id = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ? LIMIT 1", (self.arjun_id,)).fetchone()[0]
            conn.execute(
                """
                INSERT INTO transactions(account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description)
                VALUES (?, 'DEBIT', 8000.0, 'Second UPI Collect', 'TRANSFERS', 'SUCCESS', 'VS-TEST-8K-DUP2', '2026-11-26 15:00:00', 'Second UPI transfer')
                """,
                (acct_id,),
            )
            tx2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO transaction_payment_metadata(transaction_id, payment_method, is_synthetic, metadata_source) VALUES (?, 'UPI', 1, 'SYNTHETIC_SEED')",
                (tx2,),
            )
            conn.commit()
        finally:
            conn.close()
        res_multi = _turn(self.orch, self.arjun, prompt, response_language="en-IN")
        self.assertIn("Found **2 matching UPI transactions**", res_multi.assistant_text)
        self.assertIn("Second UPI Collect", res_multi.assistant_text)
        self.assertIsNone(res_multi.pending_action)

    # =========================================================================
    # 6. SUPPORT-TICKET LIFECYCLE, DEDUPLICATION, EXPIRY & RATE-LIMIT TESTS
    # =========================================================================

    def test_support_ticket_lifecycle_confirm_dedupe_ambiguous_yes_expiry_and_rate_limit(self):
        # 6a. Start UPI investigation -> creates proposed draft + pending_action
        prompt = (
            "I noticed a suspicious UPI transaction of ₹8,000. Check my recent UPI transactions, "
            "tell me whether my account or card could be at risk, and prepare a complaint."
        )
        t1 = _turn(self.orch, self.arjun, prompt, response_language="en-IN")
        conv_id = t1.conversation_id
        self.assertIsNotNone(t1.pending_action)
        cases_before = len(customer_support_service.list_support_cases(self.arjun)["items"])

        # 6b. Ambiguous bare "yes" must NOT create a ticket
        t_yes = _turn(self.orch, self.arjun, "yes", conversation_id=conv_id, response_language="en-IN")
        self.assertIn("explicitly", t_yes.assistant_text.lower())
        self.assertEqual(len(customer_support_service.list_support_cases(self.arjun)["items"]), cases_before)

        # 6c. Explicit confirmation creates exactly 1 ticket
        t_conf = _turn(self.orch, self.arjun, "confirm submit ticket", conversation_id=conv_id, response_language="en-IN")
        self.assertIn("VS-", t_conf.assistant_text)
        cases_after = customer_support_service.list_support_cases(self.arjun)["items"]
        self.assertEqual(len(cases_after), cases_before + 1)
        created_ref = cases_after[0]["ticket_ref"]
        created_detail = customer_support_service.get_support_case(self.arjun, created_ref)

        # 6d. Replayed identical create_support_case call deduplicates cleanly
        dup_res = customer_support_service.create_support_case(
            self.arjun,
            category=created_detail["category"],
            priority=created_detail["priority"],
            subject=created_detail["subject"],
            description=created_detail["description"],
            conversation_id=str(conv_id),
        )
        self.assertEqual(dup_res["ticket_ref"], created_ref)
        self.assertTrue(dup_res.get("deduplicated"))
        self.assertEqual(len(customer_support_service.list_support_cases(self.arjun)["items"]), cases_before + 1)

        # 6e. Continuing an issue in a fresh conversation with no active draft surfaces existing open tickets
        t_cont = _turn(self.orch, self.arjun, "Continue my support ticket", response_language="en-IN")
        self.assertIn(created_ref, t_cont.assistant_text)

        # 6f. Expired confirmation rejects cleanly without creating a ticket
        t_exp1 = _turn(self.orch, self.arjun, prompt, response_language="en-IN")
        self.assertIsNotNone(t_exp1.pending_action)
        conn = database.get_connection()
        try:
            past_iso = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
            conn.execute(
                "UPDATE pending_actions SET expires_at = ? WHERE confirmation_id = ?",
                (past_iso, str(t_exp1.pending_action.confirmation_id)),
            )
            conn.commit()
        finally:
            conn.close()
        t_exp2 = _turn(self.orch, self.arjun, "confirm submit ticket", conversation_id=t_exp1.conversation_id, response_language="en-IN")
        self.assertIn("expired", t_exp2.assistant_text.lower())
        self.assertEqual(len(customer_support_service.list_support_cases(self.arjun)["items"]), cases_before + 1)

        # 6g. Rate-limit error preserves active draft safely without creating duplicate tickets
        rl_orch = AssistantOrchestrator(llm_provider=ScriptedToolLLM(raise_rate_limit=True))
        t_rl = _turn(
            rl_orch,
            self.arjun,
            "Please open a support ticket because my card checkout failed twice at a store.",
            response_language="en-IN",
        )
        self.assertIn("draft", t_rl.assistant_text.lower())
        self.assertIn("no duplicate", t_rl.assistant_text.lower())
        saved_draft = support_draft_service.get_active_draft("demo-arjun", str(t_rl.conversation_id))
        self.assertIsNotNone(saved_draft)

    # =========================================================================
    # 7. MULTILINGUAL PARITY TESTS (EN, KN, HI, EN-KN, HI-EN)
    # =========================================================================

    def test_multilingual_parity_across_all_five_prompts(self):
        # 7a. English
        r_en = _turn(self.orch, self.arjun, "Show my last five transactions and identify suspicious activity.")
        self.assertIn("get_recent_transactions", {t.tool_name for t in r_en.tool_results})
        self.assertIn("assess_transaction_risk", {t.tool_name for t in r_en.tool_results})

        # 7b. Kannada code-mixed
        kn_prompt = "ನನ್ನ last 5 transaction show ಮಾಡಿ. suspicious transaction ಏನಾದರೂ ಇದ್ದರೆ identify ಮಾಡು."
        self.assertTrue(_is_multi_tx_risk_query(kn_prompt))
        r_kn = _turn(self.orch, self.arjun, kn_prompt)
        self.assertIn("get_recent_transactions", {t.tool_name for t in r_kn.tool_results})
        self.assertIn("assess_transaction_risk", {t.tool_name for t in r_kn.tool_results})
        self.assertEqual(r_kn.response_language, "kn-IN")

        # 7c. Hindi code-mixed
        hi_prompt = "मेरे पिछले पांच transactions दिखाओ और suspicious activity पहचानो।"
        self.assertTrue(_is_multi_tx_risk_query(hi_prompt))
        r_hi = _turn(self.orch, self.arjun, hi_prompt)
        self.assertIn("get_recent_transactions", {t.tool_name for t in r_hi.tool_results})
        self.assertIn("assess_transaction_risk", {t.tool_name for t in r_hi.tool_results})
        self.assertEqual(r_hi.response_language, "hi-IN")

        # 7d. English-Kannada balance + last 3 months spending
        en_kn_prompt = "ನನ್ನ account balance ಹೇಳಿ ಮತ್ತು last three months spending analyse ಮಾಡಿ."
        r_ek = _turn(self.orch, self.arjun, en_kn_prompt)
        ek_tools = {t.tool_name for t in r_ek.tool_results}
        self.assertIn("get_account_balance", ek_tools)
        self.assertIn("get_spending_summary", ek_tools)
        self.assertIn("2026-09-01", r_ek.assistant_text)
        self.assertIn("2026-11-27", r_ek.assistant_text)
        self.assertEqual(r_ek.response_language, "kn-IN")

        # 7e. Hindi-English UPI suspicious payment check
        hi_en_prompt = "मेरे UPI transactions check करो और कोई suspicious payment है तो explain करो."
        r_he = _turn(self.orch, self.arjun, hi_en_prompt)
        he_tools = {t.tool_name for t in r_he.tool_results}
        self.assertTrue(
            {"get_recent_transactions", "assess_transaction_risk"}.issubset(he_tools)
            or "investigate_payment_activity" in he_tools
        )
        self.assertEqual(r_he.response_language, "hi-IN")
        self.assertIsNone(r_he.pending_action)


if __name__ == "__main__":
    unittest.main()
