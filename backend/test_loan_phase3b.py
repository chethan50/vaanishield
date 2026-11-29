"""Phase 3B tests for Loan Management: deterministic read-only Repayment Intelligence."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth
from backend.api_models import AssistantTurnRequest
from backend.main import app
from services import (
    agent_tools,
    banking_service,
    database,
    loan_schedule_service,
    repayment_intelligence_service,
    seed_data,
)
from services.assistant_service import (
    LLM_TOOL_NAMES,
    AssistantOrchestrator,
    RuleBasedIntentRouter,
)
from services.principal import CustomerPrincipal


def _principal(key: str, session_id=None) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        key,
        session_id or uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


class TestLoanPhase3B(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_loans_phase3b.db")
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(seed_data, "DB_PATH", self.db_path, create=True),
        ]
        for p in self.patches:
            p.start()
        seed_data.seed_database(reset=True)
        self.original_overrides = app.dependency_overrides.copy()
        self.arjun_principal = _principal("demo-arjun")
        self.priya_principal = _principal("demo-priya")
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.arjun_principal
        self.client = TestClient(app)

        self.arjun_loan_ref = banking_service.get_loan_details("demo-arjun")[0]["loan_ref"]
        self.priya_loan_ref = banking_service.get_loan_details("demo-priya")[0]["loan_ref"]

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def test_missing_history_empty_portfolio_and_income_safety(self):
        # 1. Active loan without schedule -> INSUFFICIENT_DATA, fallback estimate flagged, no fabricated schedule
        intel = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", as_of_date=date(2026, 11, 15)
        )
        self.assertEqual(intel["financial_pressure"]["pressure_level"], "INSUFFICIENT_DATA")
        self.assertEqual(intel["repayment_reliability"]["rate_status"], "INSUFFICIENT_DATA")
        self.assertIsNone(intel["repayment_reliability"]["on_time_repayment_rate_pct"])
        self.assertFalse(intel["repayment_reliability"]["credit_score_generated"])
        self.assertFalse(intel["repayment_reliability"]["default_probability_generated"])
        self.assertTrue(intel["data_quality_warnings"])
        self.assertTrue(intel["estimates"])

        # 2. Missing, zero, negative income NEVER inferred from account balances/deposits
        for bad_income in (None, 0, "0.00", -50000, "-100.50", "invalid"):
            res = repayment_intelligence_service.get_portfolio_repayment_intelligence(
                "demo-arjun", monthly_income=bad_income, as_of_date=date(2026, 11, 15)
            )
            self.assertEqual(res["income_ratios"]["status"], "INSUFFICIENT_DATA")
            self.assertIsNone(res["income_ratios"]["emi_to_income_pct"])
            self.assertIsNone(res["income_ratios"]["due_30d_to_income_pct"])
            self.assertIsNone(res["income_ratios"]["overdue_to_income_pct"])
            self.assertFalse(res["income_ratios"]["income_inferred_from_balances"])

        # 3. Valid explicit income computes exact Decimal ratios
        valid = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", monthly_income="50000.00", as_of_date=date(2026, 11, 15)
        )
        self.assertEqual(valid["income_ratios"]["status"], "AVAILABLE")
        self.assertEqual(valid["income_ratios"]["provided_monthly_income"], "50000.00")
        self.assertIsNotNone(valid["income_ratios"]["emi_to_income_pct"])
        self.assertFalse(valid["income_ratios"]["income_inferred_from_balances"])

        # 4. Empty portfolio
        conn = database.get_connection()
        try:
            conn.execute("DELETE FROM loans WHERE account_id IN (SELECT account_id FROM accounts WHERE customer_id = 1)")
            conn.commit()
        finally:
            conn.close()
        empty = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", as_of_date=date(2026, 11, 15)
        )
        self.assertEqual(empty["monthly_emi_burden"]["total_loans"], 0)
        self.assertEqual(empty["monthly_emi_burden"]["total_monthly_emi"], "0.00")
        self.assertEqual(empty["repayment_concentration"]["concentration_level"], "NONE")
        self.assertEqual(empty["financial_pressure"]["pressure_level"], "LOW")

    def test_multi_loan_clusters_30_60_90_overdue_and_inconsistent_records(self):
        # Generate schedule for Arjun's primary loan
        sched1 = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 15)
        )
        first_due = date.fromisoformat(sched1["installments"][0]["due_date"])

        # Add a second active loan for Arjun whose first EMI falls within 3 days of loan 1 (cluster!)
        conn = database.get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO loans (
                    account_id, loan_type, principal_amount, interest_rate,
                    tenure_months, outstanding_amount, status,
                    monthly_emi, remaining_tenure_months, next_emi_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    "PERSONAL",
                    120000.0,
                    12.0,
                    12,
                    120000.0,
                    "ACTIVE",
                    10661.85,
                    12,
                    (first_due + timedelta(days=2)).isoformat(),
                ),
            )
            loan2_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()

        loan2_list = banking_service.get_loan_details("demo-arjun")
        loan2_ref = next(l["loan_ref"] for l in loan2_list if l["loan_ref"] != self.arjun_loan_ref)
        sched2 = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", loan2_ref, as_of_date=date(2026, 11, 15)
        )

        # Align loan 2's installment #1 due date within 2 days of loan 1's installment #1,
        # and mark loan 1's installment #1 as PAID on-time, installment #2 as OVERDUE (past due),
        # and corrupt installment #3 (if marked PAID) or outstanding_amount for data-quality check.
        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE loan_repayments
                SET status = 'PAID',
                    paid_amount = emi_amount,
                    paid_at = ?,
                    payment_transaction_ref = 'TR-TESTONETIME001'
                WHERE repayment_ref = ?
                """,
                (first_due.isoformat(), sched1["installments"][0]["repayment_ref"]),
            )
            # Make installment #2 overdue by 35 days relative to as_of_date=2026-12-20
            overdue_due = date(2026, 11, 10)
            conn.execute(
                "UPDATE loan_repayments SET due_date = ?, status = 'OVERDUE' WHERE repayment_ref = ?",
                (overdue_due.isoformat(), sched1["installments"][1]["repayment_ref"]),
            )
            # Create a tight EMI cluster in late Dec 2026
            conn.execute(
                "UPDATE loan_repayments SET due_date = ? WHERE repayment_ref = ?",
                ("2026-12-28", sched1["installments"][2]["repayment_ref"]),
            )
            conn.execute(
                "UPDATE loan_repayments SET due_date = ? WHERE repayment_ref = ?",
                ("2026-12-30", sched2["installments"][0]["repayment_ref"]),
            )
            # Deliberately create inconsistent outstanding_amount on loan2
            conn.execute(
                "UPDATE loans SET outstanding_amount = 99999.00 WHERE loan_id = ?",
                (loan2_id,),
            )
            conn.commit()
        finally:
            conn.close()

        intel = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", monthly_income="40000.00", as_of_date=date(2026, 12, 20)
        )
        self.assertEqual(intel["monthly_emi_burden"]["active_loan_count"], 2)
        expected_emi = (Decimal(sched1["monthly_emi"]) + Decimal(sched2["monthly_emi"])).quantize(Decimal("0.01"))
        self.assertEqual(Decimal(intel["monthly_emi_burden"]["total_monthly_emi"]), expected_emi)

        # 30 <= 60 <= 90 days obligations monotonic
        d30 = Decimal(intel["upcoming_obligations"]["due_30_days_amount"])
        d60 = Decimal(intel["upcoming_obligations"]["due_60_days_amount"])
        d90 = Decimal(intel["upcoming_obligations"]["due_90_days_amount"])
        self.assertGreater(d30, Decimal("0.00"))
        self.assertLessEqual(d30, d60)
        self.assertLessEqual(d60, d90)

        # Cluster detected
        self.assertGreaterEqual(intel["repayment_concentration"]["cluster_count"], 1)
        self.assertEqual(intel["repayment_concentration"]["concentration_level"], "HIGH")

        # Overdue & on-time rate (1 on-time paid, 1 overdue => 50.00%)
        self.assertEqual(intel["overdue_summary"]["overdue_installment_count"], 1)
        self.assertGreaterEqual(intel["overdue_summary"]["max_days_overdue"], 35)
        self.assertEqual(intel["repayment_reliability"]["rate_status"], "VERIFIED")
        self.assertEqual(intel["repayment_reliability"]["on_time_repayment_rate_pct"], "50.00")
        self.assertEqual(intel["historical_consistency"]["consistency_status"], "DELINQUENT")

        # Critical financial pressure & evidence-based recommendations & data-quality warning
        self.assertEqual(intel["financial_pressure"]["pressure_level"], "CRITICAL")
        rec_codes = {r["code"] for r in intel["recommendations"]}
        self.assertIn("CLEAR_OVERDUE_FIRST", rec_codes)
        self.assertIn("BUFFER_FOR_EMI_CLUSTER", rec_codes)
        self.assertTrue(any("differs from active schedule remaining principal" in w for w in intel["data_quality_warnings"]))

    def test_api_authentication_customer_isolation_and_no_internal_ids(self):
        loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 15)
        )

        # 1. Authenticated portfolio & single-loan endpoints
        r_port = self.client.get("/api/v1/me/loans/repayment-intelligence?as_of_date=2026-11-15")
        self.assertEqual(r_port.status_code, 200)
        port_json = r_port.json()
        self.assertEqual(port_json["scope"], "PORTFOLIO")
        raw_port = json.dumps(port_json)
        self.assertNotIn('"loan_id"', raw_port)
        self.assertNotIn('"customer_id"', raw_port)

        r_single = self.client.get(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayment-intelligence?monthly_income=80000&as_of_date=2026-11-15"
        )
        self.assertEqual(r_single.status_code, 200)
        self.assertEqual(r_single.json()["scope"], "SINGLE_LOAN")
        self.assertEqual(r_single.json()["loan_ref"], self.arjun_loan_ref)
        self.assertEqual(r_single.json()["income_ratios"]["status"], "AVAILABLE")

        # 2. Cross-customer isolation -> 404
        r_foreign = self.client.get(f"/api/v1/me/loans/{self.priya_loan_ref}/repayment-intelligence")
        self.assertEqual(r_foreign.status_code, 404)

        # 3. Unauthenticated -> 401
        app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        self.assertEqual(self.client.get("/api/v1/me/loans/repayment-intelligence").status_code, 401)
        self.assertEqual(
            self.client.get(f"/api/v1/me/loans/{self.arjun_loan_ref}/repayment-intelligence").status_code, 401
        )

    def test_assistant_read_only_boundaries_and_multilingual_routing(self):
        self.assertIn("get_repayment_intelligence", LLM_TOOL_NAMES)
        loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 15)
        )
        bal_before = banking_service.get_account_balance("demo-arjun")[0]["balance"]

        # Direct tool isolation
        foreign_tool = agent_tools.execute_tool(
            "get_repayment_intelligence", self.arjun_principal, {"loan_ref": self.priya_loan_ref}
        )
        self.assertEqual(foreign_tool, {"error": "Loan not found."})

        # Multilingual routing
        router = RuleBasedIntentRouter()
        self.assertEqual(router.route("Analyze my repayment intelligence and EMI burden")[1], "repayment_intelligence")
        self.assertEqual(router.route("मेरा ईएमआई दबाव और पुनर्भुगतान विश्लेषण दिखाएं")[1], "repayment_intelligence")
        self.assertEqual(router.route("ನನ್ನ ಮರುಪಾವತಿ ವಿಶ್ಲೇಷಣೆ ಮತ್ತು ಇಎಂಐ ಒತ್ತಡ ತೋರಿಸಿ")[1], "repayment_intelligence")

        # End-to-end orchestrator read-only turn
        with patch("services.assistant_service.create_llm_provider", return_value=None):
            orch = AssistantOrchestrator()
        resp = orch.process_turn(
            self.arjun_principal,
            AssistantTurnRequest(
                client_turn_id=uuid4(),
                input_mode="text",
                output_mode="text",
                text="Show my repayment intelligence and EMI burden",
            ),
        )
        self.assertIsNone(resp.pending_action)
        self.assertIn("Repayment Intelligence", resp.assistant_text)
        self.assertNotIn("loan_id", resp.assistant_text)
        self.assertNotIn("customer_id", resp.assistant_text)
        self.assertEqual(banking_service.get_account_balance("demo-arjun")[0]["balance"], bal_before)

    def test_emi_cluster_suppression_retains_distinct_clusters(self):
        upcoming_rows = [
            {
                "loan_ref": "VSL-A",
                "loan_type": "Home Loan",
                "installment_number": 1,
                "due_date": date(2026, 12, 1),
                "emi_amount": Decimal("10000.00"),
            },
            {
                "loan_ref": "VSL-B",
                "loan_type": "Car Loan",
                "installment_number": 1,
                "due_date": date(2026, 12, 8),
                "emi_amount": Decimal("12000.00"),
            },
            {
                "loan_ref": "VSL-C",
                "loan_type": "Personal Loan",
                "installment_number": 1,
                "due_date": date(2026, 12, 9),
                "emi_amount": Decimal("8000.00"),
            },
        ]
        clusters = repayment_intelligence_service._build_emi_clusters(upcoming_rows)
        self.assertEqual(len(clusters), 2)
        self.assertEqual(clusters[0]["window_start"], "2026-12-01")
        self.assertEqual(clusters[0]["window_end"], "2026-12-08")
        self.assertEqual(clusters[0]["loan_refs"], ["VSL-A", "VSL-B"])
        self.assertEqual(clusters[1]["window_start"], "2026-12-08")
        self.assertEqual(clusters[1]["window_end"], "2026-12-09")
        self.assertEqual(clusters[1]["loan_refs"], ["VSL-B", "VSL-C"])

    def test_unknown_customer_raises_not_found_and_api_returns_404(self):
        with self.assertRaises(repayment_intelligence_service.RepaymentIntelligenceNotFoundError):
            repayment_intelligence_service.get_portfolio_repayment_intelligence("nonexistent-customer")

        app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("nonexistent-customer")
        resp = self.client.get("/api/v1/me/loans/repayment-intelligence")
        self.assertEqual(resp.status_code, 404)

    def test_multi_loan_chronological_streak_ordering(self):
        conn = database.get_connection()
        try:
            loan1_row = conn.execute(
                """
                SELECT l.loan_id, l.account_id
                FROM loans l
                JOIN accounts a ON a.account_id = l.account_id
                JOIN customers c ON c.customer_id = a.customer_id
                WHERE c.customer_key = ?
                ORDER BY l.loan_id ASC LIMIT 1
                """,
                ("demo-arjun",),
            ).fetchone()
            loan1_id = loan1_row["loan_id"]
            account_id = loan1_row["account_id"]
            cur = conn.execute(
                """
                INSERT INTO loans (
                    account_id, loan_type, principal_amount, interest_rate,
                    tenure_months, outstanding_amount, status,
                    monthly_emi, remaining_tenure_months, next_emi_date
                ) VALUES (?, 'PERSONAL', 100000.0, 12.0, 24, 80000.0, 'ACTIVE', 5000.0, 18, '2026-11-05')
                """,
                (account_id,),
            )
            loan2_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()

        loan2_list = banking_service.get_loan_details("demo-arjun")
        loan2_ref = next(l["loan_ref"] for l in loan2_list if l["loan_ref"] != self.arjun_loan_ref)
        sched1 = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 9, 5)
        )
        sched2 = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", loan2_ref, as_of_date=date(2026, 9, 5)
        )

        # Loan 1 (lower id): two ON-TIME payments in October
        # Loan 2 (higher id): one LATE payment in September
        # Under loan-ID order, [True, True, False] -> streak 0.
        # Under chronological (paid_dt, due_dt) order, [False, True, True] -> streak 2.
        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE loan_repayments
                SET status = 'PAID', due_date = '2026-10-05', paid_amount = emi_amount,
                    paid_at = '2026-10-01T10:00:00+05:30', payment_transaction_ref = 'TXN-L1-1'
                WHERE repayment_ref = ?
                """,
                (sched1["installments"][0]["repayment_ref"],),
            )
            conn.execute(
                """
                UPDATE loan_repayments
                SET status = 'PAID', due_date = '2026-10-18', paid_amount = emi_amount,
                    paid_at = '2026-10-15T10:00:00+05:30', payment_transaction_ref = 'TXN-L1-2'
                WHERE repayment_ref = ?
                """,
                (sched1["installments"][1]["repayment_ref"],),
            )
            conn.execute(
                """
                UPDATE loan_repayments
                SET status = 'PAID', due_date = '2026-09-05', paid_amount = emi_amount,
                    paid_at = '2026-09-10T10:00:00+05:30', payment_transaction_ref = 'TXN-L2-1'
                WHERE repayment_ref = ?
                """,
                (sched2["installments"][0]["repayment_ref"],),
            )
            conn.commit()
        finally:
            conn.close()

        intel = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", as_of_date=date(2026, 11, 15)
        )
        self.assertEqual(intel["historical_consistency"]["consecutive_on_time_streak"], 2)
        self.assertEqual(intel["repayment_reliability"]["verified_paid_count"], 3)
        self.assertEqual(intel["repayment_reliability"]["on_time_paid_count"], 2)
        self.assertEqual(intel["repayment_reliability"]["late_paid_count"], 1)

    def test_late_paid_irregular_missing_metadata_and_amount_mismatch(self):
        sched = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun",
            self.arjun_loan_ref,
            as_of_date=date(2026, 9, 5),
        )
        insts = sched["installments"]
        conn = database.get_connection()
        try:
            # 1: Late paid -> IRREGULAR consistency
            conn.execute(
                "UPDATE loan_repayments SET status='PAID', due_date='2026-09-05', paid_at='2026-09-10T10:00:00+05:30', paid_amount=emi_amount, payment_transaction_ref='TXN-LATE' WHERE repayment_ref=?",
                (insts[0]["repayment_ref"],),
            )
            # 2: Missing paid_at and payment_transaction_ref
            conn.execute(
                "UPDATE loan_repayments SET status='PAID', paid_at=NULL, paid_amount=emi_amount, payment_transaction_ref=NULL WHERE repayment_ref=?",
                (insts[1]["repayment_ref"],),
            )
            # 3: paid_amount != emi_amount
            conn.execute(
                "UPDATE loan_repayments SET status='PAID', paid_at=?, paid_amount=?, payment_transaction_ref='TXN-MISMATCH' WHERE repayment_ref=?",
                (f"{insts[2]['due_date']}T10:00:00+05:30", float(insts[2]["emi_amount"]) - 500.0, insts[2]["repayment_ref"]),
            )
            conn.commit()
        finally:
            conn.close()

        intel = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", as_of_date=date(2026, 11, 15)
        )
        self.assertEqual(intel["repayment_reliability"]["late_paid_count"], 1)
        self.assertEqual(intel["historical_consistency"]["consistency_status"], "IRREGULAR")
        self.assertGreaterEqual(intel["repayment_reliability"]["unverified_paid_timestamp_count"], 1)
        warnings_text = " ".join(intel["data_quality_warnings"])
        self.assertIn("paid_at", warnings_text)
        self.assertIn("payment_transaction_ref", warnings_text)
        self.assertIn("paid_amount", warnings_text)

    def test_closed_loan_excluded_from_monthly_emi_burden(self):
        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE loans SET status='CLOSED', outstanding_amount=0.0
                WHERE account_id IN (
                    SELECT account_id FROM accounts
                    WHERE customer_id = (SELECT customer_id FROM customers WHERE customer_key = ?)
                )
                """,
                ("demo-arjun",),
            )
            conn.commit()
        finally:
            conn.close()

        intel = repayment_intelligence_service.get_portfolio_repayment_intelligence(
            "demo-arjun", as_of_date=date(2026, 11, 15)
        )
        self.assertEqual(intel["monthly_emi_burden"]["active_loan_count"], 0)
        self.assertEqual(intel["monthly_emi_burden"]["total_monthly_emi"], "0.00")

    def test_http_api_non_positive_monthly_income_returns_insufficient_data(self):
        for income_val in (0, -500):
            resp = self.client.get(f"/api/v1/me/loans/repayment-intelligence?monthly_income={income_val}")
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["income_ratios"]["status"], "INSUFFICIENT_DATA")

    def test_end_to_end_hindi_and_kannada_process_turn_localized(self):
        with patch("services.assistant_service.create_llm_provider", return_value=None):
            orchestrator = AssistantOrchestrator()
        bal_before = banking_service.get_account_balance("demo-arjun")[0]["balance"]

        hi_resp = orchestrator.process_turn(
            self.arjun_principal,
            AssistantTurnRequest(
                client_turn_id=uuid4(),
                input_mode="text",
                output_mode="text",
                text="मेरा ईएमआई दबाव और पुनर्भुगतान विश्लेषण दिखाएं",
            ),
        )
        kn_resp = orchestrator.process_turn(
            self.arjun_principal,
            AssistantTurnRequest(
                client_turn_id=uuid4(),
                input_mode="text",
                output_mode="text",
                text="ನನ್ನ ಮರುಪಾವತಿ ವಿಶ್ಲೇಷಣೆ ಮತ್ತು ಇಎಂಐ ಒತ್ತಡ ತೋರಿಸಿ",
            ),
        )

        self.assertIsNone(hi_resp.pending_action)
        self.assertIn("पुनर्भुगतान विश्लेषण", hi_resp.assistant_text)
        self.assertIn("अनुमान:", hi_resp.assistant_text)
        self.assertIn("डेटा-गुणवत्ता चेतावनी:", hi_resp.assistant_text)
        self.assertIn("सिफारिश:", hi_resp.assistant_text)
        self.assertNotIn("Estimates:", hi_resp.assistant_text)
        self.assertNotIn("Data-quality warning:", hi_resp.assistant_text)
        self.assertNotIn("Recommendation:", hi_resp.assistant_text)
        self.assertNotIn("loan_id", hi_resp.assistant_text)
        self.assertNotIn("customer_id", hi_resp.assistant_text)

        self.assertIsNone(kn_resp.pending_action)
        self.assertIn("ಮರುಪಾವತಿ ವಿಶ್ಲೇಷಣೆ", kn_resp.assistant_text)
        self.assertIn("ಅಂದಾಜು:", kn_resp.assistant_text)
        self.assertIn("ಡೇಟಾ-ಗುಣಮಟ್ಟದ ಎಚ್ಚರಿಕೆ:", kn_resp.assistant_text)
        self.assertIn("ಶಿಫಾರಸು:", kn_resp.assistant_text)
        self.assertNotIn("Estimates:", kn_resp.assistant_text)
        self.assertNotIn("Data-quality warning:", kn_resp.assistant_text)
        self.assertNotIn("Recommendation:", kn_resp.assistant_text)
        self.assertNotIn("loan_id", kn_resp.assistant_text)
        self.assertNotIn("customer_id", kn_resp.assistant_text)

        self.assertEqual(banking_service.get_account_balance("demo-arjun")[0]["balance"], bal_before)


if __name__ == "__main__":
    unittest.main()
