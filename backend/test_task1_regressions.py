"""Regression tests for Task 1: stateful support workflow, multilingual slots, and Bugs A-E."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from frontend.pages.assistant import assessment_reference_for_text
from services import database
from services.assistant_service import (
    AssistantOrchestrator,
    _extract_explicit_scam_content,
    _extract_support_ticket_slots,
    _multi_read_plan,
    _required_tools_for_question,
)
from services.conversation_service import create_conversation
from services.llm_adapters import MockLLMProvider
from services.llm_interfaces import LLMResponse
from services.pending_action_service import confirm_pending_action
from services.principal import CustomerPrincipal


def _make_principal(key="demo-arjun"):
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=20)
    )


def _make_turn(text, conversation_id, language="en-IN"):
    return AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language=language,
    )


class Task1RegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(
            database, "DB_PATH", Path(self.temp_dir.name) / "task1-reg.sqlite3"
        )
        self.db_patch.start()
        database.initialize_database()
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                ("demo-arjun", "arjun@example.test", "Synthetic Arjun", 75000.0),
            )
            cust_id = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = 'demo-arjun'"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance) VALUES (?, ?, ?, ?)",
                (cust_id, "ACC1001", "SAVINGS", 52000.0),
            )
            acc_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            # Seed 5 recent transactions totaling 7000 in 2026-10 + 1 older transaction of 39646 in 2026-09 = 46646 total
            for idx in range(5):
                conn.execute(
                    """INSERT INTO transactions
                       (account_id, reference_id, amount, transaction_type, category, merchant, status, transaction_date)
                       VALUES (?, ?, ?, 'DEBIT', 'FOOD', ?, 'SUCCESS', ?)""",
                    (acc_id, f"TR-{idx:048d}", 1400.0, f"Merchant{idx}", f"2026-10-1{idx}T10:00:00Z"),
                )
            conn.execute(
                """INSERT INTO transactions
                   (account_id, reference_id, amount, transaction_type, category, merchant, status, transaction_date)
                   VALUES (?, ?, ?, 'DEBIT', 'SHOPPING', 'OldStore', 'SUCCESS', '2026-09-15T10:00:00Z')""",
                (acc_id, f"TR-{'9'*48}", 39646.0),
            )
            conn.commit()
        finally:
            conn.close()
        self.arjun = _make_principal()
        self.conversation = create_conversation(self.arjun)["conversation_id"]

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def _ticket_count():
        conn = database.get_connection()
        try:
            return conn.execute("SELECT COUNT(*) FROM support_cases").fetchone()[0]
        finally:
            conn.close()

    def test_reported_three_turn_upi_support_ticket_never_repeats_deduction_question(self):
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(text="Mock"),
                LLMResponse(text="Mock"),
                LLMResponse(text="Mock"),
            ])
        )
        res1 = orchestrator.process_turn(
            self.arjun,
            _make_turn("I want to raise a support ticket for a failed UPI payment.", self.conversation),
        )
        self.assertIn("deducted", res1.assistant_text.lower())
        self.assertIsNone(res1.pending_action)

        res2 = orchestrator.process_turn(
            self.arjun,
            _make_turn("Yes, the amount was deducted.", self.conversation),
        )
        self.assertNotIn("is the amount deducted", res2.assistant_text.lower())
        self.assertIn("high priority", res2.assistant_text.lower())
        self.assertIsNone(res2.pending_action)

        res3 = orchestrator.process_turn(
            self.arjun,
            _make_turn("Yes, high priority.", self.conversation),
        )
        self.assertIsNotNone(res3.pending_action)
        self.assertEqual(res3.pending_action.action.priority, "HIGH")
        self.assertEqual(res3.pending_action.action.category, "transaction")
        self.assertEqual(self._ticket_count(), 0)

        confirmed = confirm_pending_action(
            self.arjun,
            res3.pending_action.confirmation_id,
            ConfirmationRequest(
                conversation_id=self.conversation,
                original_turn_id=res3.pending_action.original_turn_id,
                confirmed=True,
                action_type="create_support_ticket",
            ),
        )
        self.assertEqual(confirmed.status, "executed")
        self.assertEqual(self._ticket_count(), 1)

    def test_multilingual_and_codemixed_slot_extraction_and_negation(self):
        s_kn_latn = _extract_support_ticket_slots("Nanna UPI payment issue ide.")
        self.assertEqual(s_kn_latn["category"], "transaction")
        self.assertEqual(s_kn_latn["subject"], "Failed UPI payment issue")

        s_deduct_kn = _extract_support_ticket_slots("Amount deduct ಆಗಿದೆ.")
        self.assertTrue(s_deduct_kn["debit_confirmed"])
        self.assertTrue(s_deduct_kn["debit_answered"])

        s_neg_kn = _extract_support_ticket_slots("ಇಲ್ಲ, amount deduct ಆಗಿಲ್ಲ.")
        self.assertFalse(s_neg_kn["debit_confirmed"])
        self.assertTrue(s_neg_kn["debit_answered"])

        s_prio_kn = _extract_support_ticket_slots("ಹೌದು, high priority ಮಾಡಿ.")
        self.assertEqual(s_prio_kn["priority"], "HIGH")

        s_hi_mix = _extract_support_ticket_slots("Mera UPI payment deduct ho gaya, lekin merchant ko receive nahi hua.")
        self.assertEqual(s_hi_mix["category"], "transaction")
        self.assertTrue(s_hi_mix["debit_confirmed"])

        # Multi-turn code-mixed Kannada flow without repeating questions
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(text="Mock"),
                LLMResponse(text="Mock"),
                LLMResponse(text="Mock"),
            ])
        )
        r1 = orchestrator.process_turn(self.arjun, _make_turn("Nanna UPI payment issue ide.", self.conversation, "kn-IN"))
        self.assertIn("ಕಡಿತ", r1.assistant_text)
        r2 = orchestrator.process_turn(self.arjun, _make_turn("ಇಲ್ಲ, amount deduct ಆಗಿಲ್ಲ.", self.conversation, "kn-IN"))
        self.assertTrue("ಆದ್ಯತೆ" in r2.assistant_text or "high priority" in r2.assistant_text.lower())
        r3 = orchestrator.process_turn(self.arjun, _make_turn("ಹೌದು, high priority ಮಾಡಿ.", self.conversation, "kn-IN"))
        self.assertIsNotNone(r3.pending_action)
        self.assertEqual(r3.pending_action.action.priority, "HIGH")

    def test_bug_a_b_c_multi_intent_aggregation_and_latest_period_budget(self):
        # Bug A: multi-intent includes all requested tools
        tools = _required_tools_for_question(
            "Show my account balance, my last 5 transactions, and my total spending."
        )
        self.assertEqual(
            tools,
            frozenset({"get_account_balance", "get_recent_transactions", "get_spending_summary"}),
        )

        # Bug C: _multi_read_plan uses latest active transaction month (2026-10), not empty current month
        conn = database.get_connection()
        cust_id = conn.execute("SELECT customer_id FROM customers WHERE customer_key = 'demo-arjun'").fetchone()[0]
        conn.close()
        plan = _multi_read_plan(
            {"get_account_balance", "generate_budget_recommendations"},
            "Show my account details and budget recommendations",
            customer_id=cust_id,
        )
        budget_step = next(s for s in plan if s["tool_name"] == "generate_budget_recommendations")
        self.assertEqual(budget_step["arguments"], {"year": 2026, "month": 10})

        # Bug B: response clarifies all-time ₹46,646 vs displayed 5 transactions ₹7,000
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        res = orchestrator.process_turn(
            self.arjun,
            _make_turn("Show my account balance, my last 5 transactions, and my total spending.", self.conversation),
        )
        self.assertIn("46,646.00", res.assistant_text)
        self.assertIn("7,000.00", res.assistant_text)
        self.assertIn("all-time", res.assistant_text.lower())

    def test_bug_d_and_e_scam_isolation_and_instruction_stripping(self):
        # Bug E: instruction wrapper stripped even without colon
        stripped = _extract_explicit_scam_content(
            "Analyze this message for scam risk. Congratulations! You won ₹50,00,000 in a lottery. Click http://fake.example"
        )
        self.assertEqual(
            stripped,
            "Congratulations! You won ₹50,00,000 in a lottery. Click http://fake.example",
        )

        # Bug D: frontend & backend do not reuse previous OTP assessment for a new lottery scam
        state = {
            "pending_scam_assessment_id": str(uuid4()),
            "pending_scam_conversation_id": str(self.conversation),
        }
        self.assertIsNone(
            assessment_reference_for_text(
                state,
                self.conversation,
                "Is this lottery message a scam? Congratulations you won ₹50,00,000!",
            )
        )
        backend_tools = _required_tools_for_question(
            "Is this lottery message a scam? Congratulations you won ₹50,00,000!",
            assessment_id=uuid4(),
        )
        self.assertEqual(backend_tools, frozenset({"assess_current_scam_message"}))


if __name__ == "__main__":
    unittest.main()

