"""Isolated simulation correctness/security tests."""
import contextlib,json,unittest
from datetime import date
from decimal import Decimal
from pydantic import ValidationError
from backend import test_loan_phase3b as fixtures
from backend import auth
from services import database,loan_schedule_service as schedules
from services.loan_simulation_service import simulate,SimulationError,SimulationRequest
from services.loan_simulation_assistant import simulation_turn
from services.agent_tools import execute_tool

class SimulationTests(unittest.TestCase):
    setUp=fixtures.TestLoanPhase3B.setUp
    tearDown=fixtures.TestLoanPhase3B.tearDown
    def prepare(self):
        return schedules.generate_loan_repayment_schedule("demo-arjun",self.arjun_loan_ref)
    def run_sim(self,scenarios=[]):return simulate("demo-arjun",self.arjun_loan_ref,{"scenarios":scenarios})
    def snapshot(self):
        with contextlib.closing(database.get_connection()) as conn:
            return list(conn.iterdump())
    def test_baseline_and_savings_conservation(self):
        schedule=self.prepare();before=self.snapshot()
        result=self.run_sim([{"extra_monthly":"1000"},{"increase_percent":"10"},{"increased_emi":str(Decimal(schedule["monthly_emi"])+2000)}])
        base=result["scenarios"][0]
        self.assertEqual(base["total_interest"],format(sum(Decimal(r["interest_component"]) for r in schedule["installments"]),".2f"))
        self.assertEqual(base["closure_date"],schedule["installments"][-1]["due_date"])
        for row in result["scenarios"][1:]:
            self.assertGreater(Decimal(row["interest_savings"]),0)
            self.assertLessEqual(row["duration_months"],base["duration_months"])
            self.assertEqual(Decimal(row["total_repayment"])-Decimal(row["total_interest"]),Decimal(schedule["principal_amount"]))
        self.assertEqual(before,self.snapshot())
    def test_prepayments_timing_and_multiple(self):
        schedule=self.prepare();first=schedule["installments"][0]["due_date"];second=schedule["installments"][1]["due_date"]
        r=self.run_sim([{"prepayments":[{"amount":"5000","date":first},{"amount":"1000","date":second}]}])["scenarios"][1]
        self.assertEqual(r["installments"][0]["prepayment_principal"],"5000.00")
        self.assertEqual(r["installments"][1]["prepayment_principal"],"1000.00")
        self.assertEqual(r["installments"][0]["interest"],schedule["installments"][0]["interest_component"])
    def test_month_end_leap_and_half_up(self):
        with contextlib.closing(database.get_connection()) as c:
            c.execute("UPDATE loans SET outstanding_amount=1000.5,principal_amount=1000.5,interest_rate=12,remaining_tenure_months=3,next_emi_date='2024-01-31' WHERE loan_id=1");c.commit()
        self.prepare();rows=self.run_sim()["scenarios"][0]["installments"]
        self.assertEqual([r["due_date"] for r in rows],["2024-01-31","2024-02-29","2024-03-31"])
        self.assertEqual(rows[0]["interest"],"10.01")
        self.assertEqual(rows[-1]["closing_principal"],"0.00")
    def test_zero_and_invalid_data(self):
        with self.assertRaises(SimulationError):self.run_sim()
        with contextlib.closing(database.get_connection()) as c:
            c.execute("UPDATE loans SET outstanding_amount=0,status='CLOSED' WHERE loan_id=1");c.commit()
        self.assertEqual(self.run_sim()["scenarios"][0]["duration_months"],0)
        with self.assertRaises(SimulationError):self.run_sim([{"extra_monthly":1}])
    def test_invalid_excessive_inputs(self):
        self.prepare()
        for scenario in ({"extra_monthly":-1},{"extra_monthly":"NaN"},{"extra_monthly":"1.001"},{"extra_monthly":1000000001},{"prepayments":[{"amount":-1,"date":"2027-01-01"}]}):
            with self.subTest(scenario=scenario),self.assertRaises(ValidationError):self.run_sim([scenario])
        for scenario in ({"increased_emi":1},{"increased_emi":10000,"increase_percent":10},{"prepayments":[{"amount":100000000,"date":"2027-01-01"}]},{"prepayments":[{"amount":1,"date":"1900-01-01"}]}):
            with self.subTest(scenario=scenario),self.assertRaises(SimulationError):self.run_sim([scenario])
    def test_authentication_isolation_and_readonly_tool(self):
        self.prepare();before=self.snapshot()
        path=f"/api/v1/me/loans/{self.arjun_loan_ref}/simulations"
        self.assertEqual(self.client.post(path,json={}).status_code,200)
        self.assertEqual(self.client.post(path.replace(self.arjun_loan_ref,self.priya_loan_ref),json={}).status_code,404)
        execute_tool("simulate_loan",self.arjun_principal,{"loan_ref":self.arjun_loan_ref,"scenarios":[{"extra_monthly":100}]})
        self.assertEqual(before,self.snapshot())
        self.client.app.dependency_overrides.pop(auth.get_authenticated_principal,None)
        self.assertEqual(self.client.post(path,json={}).status_code,401)
    def test_assistant_never_proposes_payment(self):
        self.prepare();before=self.snapshot()
        for text in ("What if I increase my EMI?","Compare my current repayment plan with an accelerated plan",f"what if {self.arjun_loan_ref} extra monthly 1000"):
            response=simulation_turn(self.arjun_principal,text)
            self.assertIsNotNone(response);self.assertIsNone(response[2])
        self.assertEqual(before,self.snapshot())
    def test_inconsistent_schedule_rejected(self):
        self.prepare()
        with contextlib.closing(database.get_connection()) as c:
            c.execute("UPDATE loans SET outstanding_amount=123 WHERE loan_id=1");c.commit()
        with self.assertRaises(SimulationError):self.run_sim()

    def test_paid_prefix_simulates_only_remaining_principal(self):
        schedule=self.prepare();first=schedule["installments"][0]
        with contextlib.closing(database.get_connection()) as c:
            c.execute("UPDATE loan_repayments SET status='PAID',paid_at='2026-01-01',paid_amount=emi_amount WHERE installment_number=1 AND schedule_id=(SELECT schedule_id FROM loan_repayment_schedules WHERE loan_id=1)")
            c.execute("UPDATE loans SET outstanding_amount=? WHERE loan_id=1",(first["closing_principal"],));c.commit()
        before=self.snapshot();result=self.run_sim()["scenarios"][0]
        self.assertEqual(result["duration_months"],len(schedule["installments"])-1)
        self.assertEqual(result["installments"][0]["opening_principal"],first["closing_principal"])
        self.assertEqual(before,self.snapshot())
    def test_zero_rate_exact_duration_and_between_due_prepayment(self):
        with contextlib.closing(database.get_connection()) as c:
            c.execute("UPDATE loans SET principal_amount=1000,outstanding_amount=1000,interest_rate=0,remaining_tenure_months=10,next_emi_date='2028-01-31' WHERE loan_id=1");c.commit()
        self.prepare()
        base,extra,prepay=self.run_sim([{"extra_monthly":100},{"prepayments":[{"amount":200,"date":"2028-02-01"}]}])["scenarios"]
        self.assertEqual(extra["duration_months"],5);self.assertEqual(extra["closure_date"],"2028-05-31")
        self.assertEqual(extra["total_repayment"],"1000.00");self.assertEqual(extra["total_interest"],"0.00")
        self.assertEqual(prepay["installments"][0]["prepayment_principal"],"0.00")
        self.assertEqual(prepay["installments"][1]["prepayment_principal"],"200.00")
    def test_early_payoff_caps_and_exposes_unused_prepayment(self):
        schedule=self.prepare();last=schedule["installments"][-1]["due_date"]
        result=self.run_sim([{"increase_percent":1000,"prepayments":[{"amount":100,"date":last}]}])["scenarios"][1]
        self.assertEqual(result["unused_requested_prepayment"],"100.00")
        self.assertEqual(result["installments"][-1]["closing_principal"],"0.00")

    def test_orchestrator_intercepts_before_payment_or_model(self):
        from unittest.mock import patch
        from services.assistant_service import AssistantOrchestrator
        from backend.api_models import AssistantTurnRequest
        from uuid import uuid4
        self.prepare()
        with patch("services.assistant_service.create_llm_provider",return_value=None):agent=AssistantOrchestrator()
        with contextlib.closing(database.get_connection()) as c:
            before={table:list(c.execute("SELECT * FROM "+table)) for table in ("loans","accounts","loan_repayments","pending_actions","transactions")}
        response=agent.process_turn(self.arjun_principal,AssistantTurnRequest(client_turn_id=uuid4(),input_mode="text",output_mode="text",text=f"what if {self.arjun_loan_ref} extra monthly 1000; pay EMI"))
        self.assertIsNone(response.pending_action)
        self.assertIn("Hypothetical",response.assistant_text)
        self.assertEqual([t.tool_name for t in response.tool_results],["simulate_loan"])
        with contextlib.closing(database.get_connection()) as c:
            after={table:list(c.execute("SELECT * FROM "+table)) for table in before}
        self.assertEqual(before,after)

    def test_unrelated_financial_queries_are_not_intercepted(self):
        for text in ("What if I change my savings account?", "Give me an overview of estimated savings, cards and loan interest rate", "Compare spending and loan balances"):
            self.assertIsNone(simulation_turn(self.arjun_principal,text))
