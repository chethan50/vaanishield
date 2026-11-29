"""Phase 3A tests for Intelligent Loan Health Analysis: calculations, classification, isolation, API, and Vaani AI."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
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
    loan_health_service,
    loan_payment_service,
    loan_schedule_service,
    seed_data,
)
from services.assistant_service import AssistantOrchestrator
from services.principal import CustomerPrincipal


def _principal(key: str) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=30))


class TestLoanPhase3A(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmp_dir.name, "test_loans_phase3a.db")
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(seed_data, "DB_PATH", self.db_path, create=True),
        ]
        for p in self.patches:
            p.start()
        seed_data.seed_database(reset=True)
        self.original_overrides = app.dependency_overrides.copy()
        self.current_principal = _principal("demo-arjun")
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.current_principal
        self.client = TestClient(app)

        self.arjun_loan_ref = banking_service.get_loan_details("demo-arjun")[0]["loan_ref"]
        self.arjun_account_ref = banking_service.get_account_balance("demo-arjun")[0]["account_ref"]
        self.priya_loan_ref = banking_service.get_loan_details("demo-priya")[0]["loan_ref"]

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def test_financial_calculations_actual_vs_projected_and_zero_interest(self):
        # Without schedule -> INSUFFICIENT_DATA for active loan
        pre_health = loan_health_service.get_loan_health("demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 10, 1))
        self.assertEqual(pre_health["loan"]["health"]["classification"], "INSUFFICIENT_DATA")
        self.assertIsNone(pre_health["loan"]["interest_burden"]["remaining_projected_interest"])

        # Generate schedule and pay 1st EMI on its due date
        sched = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 10, 1)
        )
        inst1 = sched["installments"][0]
        pay_date = date.fromisoformat(inst1["due_date"])
        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=inst1["repayment_ref"],
            account_ref=self.arjun_account_ref,
            as_of_date=pay_date,
        )
        loan_payment_service.confirm_emi_payment(
            self.current_principal,
            chal["confirmation_id"],
            loan_ref=self.arjun_loan_ref,
            confirmed=True,
            idempotency_key="phase3a-pay-001",
            as_of_date=pay_date,
        )

        post = loan_health_service.get_loan_health("demo-arjun", self.arjun_loan_ref, as_of_date=pay_date)["loan"]
        prog = post["repayment_progress"]
        intr = post["interest_burden"]
        ob = post["upcoming_obligations"]

        # Principal repaid must equal principal_component ONLY, NOT emi_amount
        self.assertEqual(prog["principal_repaid"], inst1["principal_component"])
        self.assertNotEqual(prog["principal_repaid"], inst1["emi_amount"])
        self.assertEqual(prog["interest_paid"], inst1["interest_component"])
        self.assertEqual(prog["principal_repaid_basis"], "historical_actual")
        self.assertEqual(prog["scheduled_future_interest_basis"], "scheduled_projection")
        self.assertEqual(prog["paid_installments"], 1)
        self.assertEqual(prog["overdue_installments"], 0)
        self.assertEqual(intr["interest_paid_to_date"], inst1["interest_component"])
        self.assertGreater(Decimal(intr["remaining_projected_interest"]), Decimal("0.00"))
        self.assertGreater(Decimal(ob["next_90_days_obligation"]), Decimal("0.00"))
        self.assertEqual(ob["overdue_amount"], "0.00")

        # Zero-interest loan + waived installment handling
        conn = database.get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO loans (account_id, loan_type, principal_amount, interest_rate, tenure_months,
                                   outstanding_amount, status, monthly_emi, remaining_tenure_months, next_emi_date)
                VALUES (1, 'PERSONAL', 12000.0, 0.0, 4, 12000.0, 'ACTIVE', 3000.0, 4, '2026-11-01')
                """
            )
            zero_loan_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        zero_ref = next(l["loan_ref"] for l in banking_service.get_loan_details("demo-arjun") if l["loan_type"] == "PERSONAL")
        loan_schedule_service.generate_loan_repayment_schedule("demo-arjun", zero_ref, as_of_date=date(2026, 10, 1))
        zero_health = loan_health_service.get_loan_health("demo-arjun", zero_ref, as_of_date=date(2026, 10, 1))["loan"]
        self.assertEqual(zero_health["interest_burden"]["remaining_projected_interest"], "0.00")
        self.assertEqual(zero_health["repayment_progress"]["paid_installments"], 0)
        self.assertEqual(zero_health["upcoming_obligations"]["upcoming_emis_count"], 4)

        # Closed loan with 0 outstanding principal -> HEALTHY
        conn = database.get_connection()
        try:
            conn.execute(
                """
                INSERT INTO loans (account_id, loan_type, principal_amount, interest_rate, tenure_months,
                                   outstanding_amount, status, monthly_emi, remaining_tenure_months, next_emi_date)
                VALUES (1, 'CAR', 100000.0, 9.0, 12, 0.0, 'CLOSED', 0.0, 0, NULL)
                """
            )
            conn.commit()
        finally:
            conn.close()
        car_ref = next(l["loan_ref"] for l in banking_service.get_loan_details("demo-arjun") if l["loan_type"] == "CAR")
        car_health = loan_health_service.get_loan_health("demo-arjun", car_ref, as_of_date=date(2026, 10, 1))["loan"]
        self.assertEqual(car_health["health"]["classification"], "HEALTHY")

    def test_classification_rules_precedence_and_data_quality_warnings(self):
        sched = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 10, 1)
        )
        first_due = date.fromisoformat(sched["installments"][0]["due_date"])

        # HEALTHY when far from due date and no overdue
        healthy = loan_health_service.get_loan_health(
            "demo-arjun", self.arjun_loan_ref, as_of_date=first_due - timedelta(days=20)
        )["loan"]
        self.assertEqual(healthy["health"]["classification"], "HEALTHY")

        # ATTENTION_REQUIRED when due within 7 days
        due_soon = loan_health_service.get_loan_health(
            "demo-arjun", self.arjun_loan_ref, as_of_date=first_due - timedelta(days=3)
        )["loan"]
        self.assertEqual(due_soon["health"]["classification"], "ATTENTION_REQUIRED")

        # AT_RISK when past due date (overdue installment)
        at_risk = loan_health_service.get_loan_health(
            "demo-arjun", self.arjun_loan_ref, as_of_date=first_due + timedelta(days=5)
        )["loan"]
        self.assertEqual(at_risk["health"]["classification"], "AT_RISK")
        self.assertGreater(Decimal(at_risk["upcoming_obligations"]["overdue_amount"]), Decimal("0.00"))

        # Conflicting outstanding_amount -> INSUFFICIENT_DATA + data_quality_warnings
        conn = database.get_connection()
        try:
            conn.execute("UPDATE loans SET outstanding_amount = outstanding_amount + 5000.0 WHERE loan_id = 1")
            conn.commit()
        finally:
            conn.close()
        inconsistent = loan_health_service.get_loan_health(
            "demo-arjun", self.arjun_loan_ref, as_of_date=first_due - timedelta(days=20)
        )["loan"]
        self.assertEqual(inconsistent["health"]["classification"], "INSUFFICIENT_DATA")
        self.assertTrue(inconsistent["health"]["data_quality_warnings"])

        # Precedence: AT_RISK beats INSUFFICIENT_DATA when overdue also exists
        at_risk_over_inconsistent = loan_health_service.get_loan_health(
            "demo-arjun", self.arjun_loan_ref, as_of_date=first_due + timedelta(days=5)
        )["loan"]
        self.assertEqual(at_risk_over_inconsistent["health"]["classification"], "AT_RISK")

    def test_multi_loan_aggregation_and_affordability_income_safety(self):
        loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 10, 1)
        )
        portfolio = loan_health_service.get_portfolio_loan_health("demo-arjun", as_of_date=date(2026, 10, 1))
        self.assertEqual(portfolio["multi_loan_overview"]["total_loans"], 1)
        self.assertIsNotNone(portfolio["affordability_indicator"]["emi_to_income_ratio_pct"])

        # When monthly_income is 0/unavailable, affordability must return INSUFFICIENT_DATA (never estimate from balance)
        conn = database.get_connection()
        try:
            conn.execute("UPDATE customers SET monthly_income = 0 WHERE customer_id = 1")
            conn.commit()
        finally:
            conn.close()
        no_inc = loan_health_service.get_portfolio_loan_health("demo-arjun", as_of_date=date(2026, 10, 1))
        self.assertEqual(no_inc["affordability_indicator"]["status"], "INSUFFICIENT_DATA")
        self.assertIsNone(no_inc["affordability_indicator"]["emi_to_income_ratio_pct"])

    def test_api_isolation_no_internal_ids_and_vaani_ai_multilingual(self):
        loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 10, 1)
        )
        # Portfolio & single endpoints
        p_resp = self.client.get("/api/v1/me/loans/health?as_of_date=2026-10-01")
        self.assertEqual(p_resp.status_code, 200)
        s_resp = self.client.get(f"/api/v1/me/loans/{self.arjun_loan_ref}/health?as_of_date=2026-10-01")
        self.assertEqual(s_resp.status_code, 200)

        # Zero internal numeric IDs exposed
        for body in (p_resp.text, s_resp.text):
            for forbidden in ("loan_id", "customer_id", "account_id", "schedule_id", "repayment_id", "payment_id"):
                self.assertNotIn(forbidden, body)

        # Foreign loan_ref -> 404
        foreign = self.client.get(f"/api/v1/me/loans/{self.priya_loan_ref}/health")
        self.assertEqual(foreign.status_code, 404)

        # Unauthenticated -> 401
        app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        unauth = self.client.get("/api/v1/me/loans/health")
        self.assertEqual(unauth.status_code, 401)
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.current_principal

        # Vaani AI multilingual queries (English, Hindi, Kannada) are read-only
        bal_before = banking_service.get_account_balance("demo-arjun")[0]["balance"]
        with patch.dict(os.environ, {"VAANISHIELD_LLM_PROVIDER": "rule_based"}):
            orch = AssistantOrchestrator()

        for text in ("How healthy is my loan?", "मैंने अब तक कितना लोन चुकाया है?", "ನನ್ನ ಸಾಲದ ಸ್ಥಿತಿ ಹೇಗಿದೆ?"):
            resp = orch.process_turn(
                self.current_principal,
                AssistantTurnRequest(
                    client_turn_id=uuid4(),
                    input_mode="text",
                    output_mode="text",
                    text=text,
                ),
            )
            self.assertIsNone(resp.pending_action)
            self.assertTrue(resp.assistant_text)
            raw = resp.model_dump_json()
            for forbidden in ("loan_id", "customer_id", "account_id", "repayment_id"):
                self.assertNotIn(forbidden, raw)
        self.assertEqual(banking_service.get_account_balance("demo-arjun")[0]["balance"], bal_before)


if __name__ == "__main__":
    unittest.main()
