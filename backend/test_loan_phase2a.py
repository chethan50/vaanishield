"""Phase 2A tests for Loan Management: repayment schedule engine, persistence, APIs, and Vaani AI."""

from concurrent.futures import ThreadPoolExecutor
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
from services import agent_tools, banking_service, database, loan_schedule_service, seed_data
from services.assistant_service import AssistantOrchestrator, RuleBasedIntentRouter
from services.llm_adapters import MockLLMProvider
from services.principal import CustomerPrincipal


def _principal(key: str) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=30))


class TestLoanScheduleCalculations(unittest.TestCase):
    def test_standard_reducing_balance_reconciles_to_exact_zero(self):
        result = loan_schedule_service.calculate_repayment_schedule(
            principal=Decimal("420000.00"),
            annual_interest_rate=Decimal("8.95"),
            tenure_months=48,
            first_due_date=date(2026, 12, 5),
        )
        rows = result["installments"]
        self.assertEqual(len(rows), 48)
        self.assertEqual(result["principal_amount"], "420000.00")
        self.assertEqual(rows[-1]["closing_principal"], "0.00")
        self.assertEqual(result["calculation_version"], "REDUCING_BALANCE_V1")
        self.assertEqual(result["rounding_mode"], "ROUND_HALF_UP")

        total_principal = sum((Decimal(r["principal_component"]) for r in rows), Decimal("0.00"))
        total_interest = sum((Decimal(r["interest_component"]) for r in rows), Decimal("0.00"))
        total_due = sum((Decimal(r["emi_amount"]) for r in rows), Decimal("0.00"))
        self.assertEqual(total_principal, Decimal("420000.00"))
        self.assertEqual(total_interest, Decimal(result["total_interest_payable"]))
        self.assertEqual(total_due, Decimal(result["total_amount_payable"]))

        for idx, row in enumerate(rows):
            self.assertEqual(row["installment_number"], idx + 1)
            self.assertEqual(
                Decimal(row["principal_component"]) + Decimal(row["interest_component"]),
                Decimal(row["emi_amount"]),
            )
            self.assertEqual(
                Decimal(row["opening_principal"]) - Decimal(row["principal_component"]),
                Decimal(row["closing_principal"]),
            )
            if idx > 0:
                self.assertEqual(row["opening_principal"], rows[idx - 1]["closing_principal"])

    def test_zero_interest_loan(self):
        result = loan_schedule_service.calculate_repayment_schedule(
            principal=Decimal("10000.00"),
            annual_interest_rate=Decimal("0"),
            tenure_months=3,
            first_due_date=date(2026, 12, 1),
        )
        rows = result["installments"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(result["total_interest_payable"], "0.00")
        self.assertEqual(result["principal_amount"], "10000.00")
        self.assertEqual([r["principal_component"] for r in rows], ["3333.33", "3333.33", "3333.34"])
        self.assertTrue(all(r["interest_component"] == "0.00" for r in rows))
        self.assertEqual(rows[-1]["closing_principal"], "0.00")

    def test_small_large_and_single_month_tenure(self):
        small = loan_schedule_service.calculate_repayment_schedule(
            principal=Decimal("100.00"),
            annual_interest_rate=Decimal("12.00"),
            tenure_months=3,
            first_due_date=date(2026, 12, 10),
        )
        self.assertEqual(
            sum((Decimal(r["principal_component"]) for r in small["installments"]), Decimal("0.00")),
            Decimal("100.00"),
        )
        self.assertEqual(small["installments"][-1]["closing_principal"], "0.00")

        large = loan_schedule_service.calculate_repayment_schedule(
            principal=Decimal("10000000.00"),
            annual_interest_rate=Decimal("8.50"),
            tenure_months=240,
            first_due_date=date(2026, 12, 10),
        )
        self.assertEqual(len(large["installments"]), 240)
        self.assertEqual(
            sum((Decimal(r["principal_component"]) for r in large["installments"]), Decimal("0.00")),
            Decimal("10000000.00"),
        )
        self.assertEqual(large["installments"][-1]["closing_principal"], "0.00")

        single = loan_schedule_service.calculate_repayment_schedule(
            principal=Decimal("25000.00"),
            annual_interest_rate=Decimal("12.00"),
            tenure_months=1,
            first_due_date=date(2026, 12, 15),
        )
        self.assertEqual(len(single["installments"]), 1)
        self.assertEqual(single["installments"][0]["principal_component"], "25000.00")
        self.assertEqual(single["installments"][0]["interest_component"], "250.00")
        self.assertEqual(single["installments"][0]["emi_amount"], "25250.00")
        self.assertEqual(single["installments"][0]["closing_principal"], "0.00")

    def test_month_end_and_leap_year_dates(self):
        non_leap = [loan_schedule_service.add_months_preserving_day(date(2027, 1, 31), i) for i in range(4)]
        self.assertEqual(
            non_leap,
            [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)],
        )

        leap = [loan_schedule_service.add_months_preserving_day(date(2024, 1, 31), i) for i in range(4)]
        self.assertEqual(
            leap,
            [date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 31), date(2024, 4, 30)],
        )

        feb29_anchor = [
            loan_schedule_service.add_months_preserving_day(date(2024, 2, 29), 12),
            loan_schedule_service.add_months_preserving_day(date(2024, 2, 29), 48),
        ]
        self.assertEqual(feb29_anchor, [date(2025, 2, 28), date(2028, 2, 29)])

    def test_invalid_inputs_rejected(self):
        cases = [
            {"principal": 0, "annual_interest_rate": 8.5, "tenure_months": 12, "first_due_date": date(2026, 12, 5)},
            {"principal": -100, "annual_interest_rate": 8.5, "tenure_months": 12, "first_due_date": date(2026, 12, 5)},
            {"principal": True, "annual_interest_rate": 8.5, "tenure_months": 12, "first_due_date": date(2026, 12, 5)},
            {"principal": 1000, "annual_interest_rate": -1, "tenure_months": 12, "first_due_date": date(2026, 12, 5)},
            {"principal": 1000, "annual_interest_rate": 8.5, "tenure_months": 0, "first_due_date": date(2026, 12, 5)},
            {"principal": 1000, "annual_interest_rate": 8.5, "tenure_months": True, "first_due_date": date(2026, 12, 5)},
            {"principal": 1000, "annual_interest_rate": 8.5, "tenure_months": 12, "first_due_date": "not-a-date"},
            {"principal": 1000, "annual_interest_rate": 8.5, "tenure_months": 12, "first_due_date": date(2026, 12, 5), "frequency": "WEEKLY"},
        ]
        for kwargs in cases:
            with self.assertRaises(loan_schedule_service.LoanScheduleValidationError):
                loan_schedule_service.calculate_repayment_schedule(**kwargs)


class TestLoanPhase2APersistenceAPIAndAssistant(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_loans_phase2a.db")
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(seed_data, "DB_PATH", self.db_path, create=True),
        ]
        for p in self.patches:
            p.start()
        seed_data.seed_database(reset=True)
        self.original_overrides = app.dependency_overrides.copy()
        self.current_key = "demo-arjun"
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal(self.current_key)
        self.client = TestClient(app)
        self.arjun_loan_ref = banking_service.get_loan_details("demo-arjun")[0]["loan_ref"]
        self.priya_loan_ref = banking_service.get_loan_details("demo-priya")[0]["loan_ref"]

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def _as_customer(self, customer_key: str) -> None:
        self.current_key = customer_key

    def test_schedule_lifecycle_idempotency_concurrency_and_regeneration(self):
        # Before generation
        initial = loan_schedule_service.get_loan_repayment_schedule("demo-arjun", self.arjun_loan_ref)
        self.assertFalse(initial["has_schedule"])
        self.assertTrue(initial["can_generate"])
        self.assertIsNone(initial["schedule"])

        # Concurrent first generation -> idempotent single active v1 schedule
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: loan_schedule_service.generate_loan_repayment_schedule(
                        "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 14)
                    ),
                    range(4),
                )
            )
        self.assertTrue(all(r["schedule_version"] == 1 for r in results))
        self.assertTrue(all(len(r["installments"]) == 48 for r in results))

        # Unique installment constraint enforced at DB level
        conn = database.get_connection()
        try:
            sched_row = conn.execute(
                "SELECT schedule_id, loan_id FROM loan_repayment_schedules WHERE schedule_status = 'ACTIVE'"
            ).fetchone()
            with self.assertRaises(Exception):
                conn.execute(
                    """
                    INSERT INTO loan_repayments (
                        repayment_ref, schedule_id, loan_id, installment_number, due_date,
                        opening_principal, emi_amount, interest_component,
                        principal_component, closing_principal, status
                    ) VALUES ('VSR-DUP', ?, ?, 1, '2026-12-05', '100.00', '11.00', '1.00', '10.00', '90.00', 'SCHEDULED')
                    """,
                    (sched_row["schedule_id"], sched_row["loan_id"]),
                )
        finally:
            conn.close()

        # Modify loan terms -> stale detection
        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE loans
                SET interest_rate = 9.25
                WHERE account_id IN (
                    SELECT a.account_id
                    FROM accounts a
                    JOIN customers c ON c.customer_id = a.customer_id
                    WHERE c.customer_key = 'demo-arjun'
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

        stale = loan_schedule_service.get_loan_repayment_schedule("demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 14))
        self.assertTrue(stale["has_schedule"])
        self.assertTrue(stale["schedule"]["is_stale"])

        # Regenerate -> creates version 2 and marks version 1 SUPERSEDED
        v2 = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, regenerate=True, as_of_date=date(2026, 11, 14)
        )
        self.assertEqual(v2["schedule_version"], 2)
        self.assertFalse(v2["is_stale"])

        conn = database.get_connection()
        try:
            versions = conn.execute(
                "SELECT schedule_version, schedule_status FROM loan_repayment_schedules ORDER BY schedule_version ASC"
            ).fetchall()
            self.assertEqual(
                [(r["schedule_version"], r["schedule_status"]) for r in versions],
                [(1, "SUPERSEDED"), (2, "ACTIVE")],
            )
            audits = conn.execute(
                "SELECT action FROM audit_logs WHERE action IN ('LOAN_SCHEDULE_GENERATED', 'LOAN_SCHEDULE_REGENERATED')"
            ).fetchall()
            self.assertEqual(len(audits), 2)
        finally:
            conn.close()

    def test_overdue_classification_and_paid_regeneration_conflict(self):
        loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 14)
        )
        # Advance as_of_date past first due date (2026-12-05) -> installment 1 becomes OVERDUE without changing balances
        overdue_view = loan_schedule_service.get_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 12, 10)
        )
        first_inst = overdue_view["schedule"]["installments"][0]
        self.assertEqual(first_inst["status"], "OVERDUE")
        self.assertEqual(first_inst["due_date"], "2026-12-05")
        self.assertEqual(overdue_view["schedule"]["summary"]["overdue_installments"], 1)
        self.assertEqual(overdue_view["schedule"]["summary"]["paid_installments"], 0)

        # Mark installment 1 PAID directly in DB to verify regeneration protection
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE loan_repayments SET status = 'PAID', paid_at = '2026-12-05T10:00:00Z' WHERE installment_number = 1"
            )
            conn.commit()
        finally:
            conn.close()

        with self.assertRaises(loan_schedule_service.LoanScheduleConflictError):
            loan_schedule_service.generate_loan_repayment_schedule(
                "demo-arjun", self.arjun_loan_ref, regenerate=True
            )

        resp = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayment-schedule/generate",
            json={"regenerate": True},
        )
        self.assertEqual(resp.status_code, 409)

    def test_api_security_pagination_and_no_internal_ids(self):
        # Owner generates & fetches schedule + paginated repayments
        gen_resp = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayment-schedule/generate?as_of_date=2026-11-14",
            json={"regenerate": False},
        )
        self.assertEqual(gen_resp.status_code, 200)
        gen_data = gen_resp.json()
        self.assertEqual(gen_data["loan_ref"], self.arjun_loan_ref)
        self.assertEqual(gen_data["schedule_version"], 1)

        get_resp = self.client.get(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayment-schedule?as_of_date=2026-11-14"
        )
        self.assertEqual(get_resp.status_code, 200)
        self.assertTrue(get_resp.json()["has_schedule"])

        page_resp = self.client.get(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayments?limit=5&offset=5&as_of_date=2026-11-14"
        )
        self.assertEqual(page_resp.status_code, 200)
        page_data = page_resp.json()
        self.assertEqual(page_data["total_items"], 48)
        self.assertEqual(len(page_data["items"]), 5)
        self.assertEqual(page_data["items"][0]["installment_number"], 6)

        # Ensure zero internal numeric IDs appear in API payloads
        for payload_text in (gen_resp.text, get_resp.text, page_resp.text):
            for forbidden in ('"loan_id"', '"schedule_id"', '"repayment_id"', '"account_id"'):
                self.assertNotIn(forbidden, payload_text)

        # Foreign, unknown, and malformed loan_ref all return indistinguishable 404
        foreign = self.client.get(f"/api/v1/me/loans/{self.priya_loan_ref}/repayment-schedule")
        unknown = self.client.get("/api/v1/me/loans/VSL-FFFFFFFFFFFFFFFFFFFFFFFF/repayment-schedule")
        malformed = self.client.get("/api/v1/me/loans/12345/repayment-schedule")
        self.assertEqual(foreign.status_code, 404)
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(foreign.json(), unknown.json())
        self.assertEqual(unknown.json(), malformed.json())

        # Unauthenticated rejection
        app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        unauth = self.client.get(f"/api/v1/me/loans/{self.arjun_loan_ref}/repayment-schedule")
        self.assertEqual(unauth.status_code, 401)

    def test_vaani_ai_multilingual_schedule_queries_and_tool_isolation(self):
        # Generate schedule first so persisted projections exist
        loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 14)
        )

        # Direct tool output check: owner-scoped and no internal IDs
        tool_result = agent_tools.execute_tool(
            "get_loan_repayment_schedule",
            _principal("demo-arjun"),
            {"loan_ref": self.arjun_loan_ref, "upcoming_count": 5},
        )
        self.assertIn("loans", tool_result)
        self.assertEqual(len(tool_result["loans"]), 1)
        loan_item = tool_result["loans"][0]
        self.assertEqual(loan_item["loan_ref"], self.arjun_loan_ref)
        self.assertEqual(len(loan_item["upcoming_installments"]), 5)
        self.assertIsNotNone(loan_item["remaining_principal_after_5_installments"])
        for forbidden in ("loan_id", "schedule_id", "repayment_id", "account_id"):
            self.assertNotIn(forbidden, str(tool_result))

        # Foreign loan_ref via tool returns empty loans list (not Priya's data)
        foreign_tool = agent_tools.execute_tool(
            "get_loan_repayment_schedule",
            _principal("demo-arjun"),
            {"loan_ref": self.priya_loan_ref},
        )
        self.assertEqual(foreign_tool["loans"], [])

        # Router & Orchestrator across English, Hindi, Kannada, and code-mixed queries
        router = RuleBasedIntentRouter()
        with patch.dict(os.environ, {"VAANISHIELD_LLM_PROVIDER": "rule_based"}):
            orchestrator = AssistantOrchestrator()

        queries = [
            ("en", "Show my loan repayment schedule and principal remaining after 5 EMIs"),
            ("en", "How many EMIs are left and what is my monthly principal vs interest breakdown?"),
            ("hi", "मेरे लोन की ईएमआई शेड्यूल और मूलधन ब्याज विवरण बताओ"),
            ("kn", "ನನ್ನ ಸಾಲದ ಇಎಂಐ ವೇಳಾಪಟ್ಟಿ ಮತ್ತು ಬಾಕಿ ಕಂತುಗಳು ತೋರಿಸಿ"),
            ("en", "Loan repayment schedule aur remaining EMIs batao"),
        ]
        principal = _principal("demo-arjun")
        for lang, text in queries:
            intent = router.route(text)
            self.assertEqual(intent[1], "loan_repayment_schedule")
            req = AssistantTurnRequest(
                client_turn_id=uuid4(),
                input_mode="text",
                output_mode="text",
                text=text,
            )
            response = orchestrator.process_turn(principal, req)
            reply = response.assistant_text
            self.assertIn("48", reply)
            self.assertTrue(
                any(marker in reply.lower() for marker in ("projected", "अनुमानित", "ಅಂದಾಜು")),
                f"Expected projection disclaimer in reply: {reply}",
            )
            self.assertNotIn("paid_at", reply.lower())
            self.assertNotIn("loan_id", reply.lower())


if __name__ == "__main__":
    unittest.main()
