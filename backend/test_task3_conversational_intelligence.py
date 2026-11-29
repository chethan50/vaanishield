"""Regression tests for Task 3: Natural multilingual conversational intelligence."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest
from services import database
from services.assistant_service import (
    AssistantOrchestrator,
    _extract_support_ticket_slots,
    _is_affirmative_priority_reply,
    _is_failed_transaction_list_request,
    _preferred_response_language,
)
from services.conversation_service import create_conversation
from services.llm_adapters import MockLLMProvider
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.principal import CustomerPrincipal
from services.support_draft_service import get_active_draft


def _make_principal(key="demo-arjun"):
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=20)
    )


def _make_turn(text, conversation_id, language=None):
    return AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language=language,
    )


class Task3ConversationalIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(
            database, "DB_PATH", Path(self.temp_dir.name) / "task3.sqlite3"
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
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (?, ?, ?, ?, ?)",
                (cust_id, "XXXX1234", "SAVINGS", 45000.0, "ACTIVE"),
            )
            self.acc_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, reference_id, transaction_date, merchant,
                    category, amount, transaction_type, status, description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.acc_id, "TR-SUCCESS-1", "2026-11-10T10:00:00Z",
                    "Swiggy", "FOOD", 650.0, "DEBIT", "SUCCESS", "UPI order",
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.arjun = _make_principal()
        self.conversation = create_conversation(self.arjun)["conversation_id"]

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_kannada_english_repeated_affirmative_advances_to_proposal(self):
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(text="Mock"),
                LLMResponse(text="Mock"),
                LLMResponse(text="Mock"),
            ])
        )
        r1 = orchestrator.process_turn(
            self.arjun,
            _make_turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 payment ಮಾಡಿದೆ, but ಅವನಿಗೆ amount receive ಆಗಿಲ್ಲ. Help me raise a ticket.",
                self.conversation,
            ),
        )
        self.assertEqual(r1.response_language, "kn-IN")
        self.assertIn("high priority", r1.assistant_text.casefold())

        r2 = orchestrator.process_turn(
            self.arjun,
            _make_turn("ಹೌದು, ಹೌದು.", self.conversation),
        )
        self.assertEqual(r2.response_language, "kn-IN")
        self.assertIsNotNone(r2.pending_action)
        self.assertEqual(r2.pending_action.action.priority, "HIGH")
        self.assertNotIn("ಗುರುತಿಸಬೇಕೇ?", r2.assistant_text)

    def test_latin_script_kannada_english_flow_and_corrections(self):
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 8)
        )
        r1 = orchestrator.process_turn(
            self.arjun,
            _make_turn(
                "Nanna account inda 10,500 UPI payment madidini, but friend ge amount receive agilla.",
                self.conversation,
            ),
        )
        self.assertEqual(r1.response_language, "kn-IN")

        r2 = orchestrator.process_turn(
            self.arjun,
            _make_turn(
                "Amount deduct ಆಗಿದೆ, but beneficiary ಗೆ credit ಆಗಿಲ್ಲ.",
                self.conversation,
            ),
        )
        self.assertEqual(r2.response_language, "kn-IN")

        r3 = orchestrator.process_turn(
            self.arjun,
            _make_turn("Actually, amount 10,500 alla, 2,500.", self.conversation),
        )
        draft = get_active_draft("demo-arjun", str(self.conversation))
        self.assertIsNotNone(draft)
        self.assertEqual(draft["amount"], 2500.0)
        self.assertEqual(r3.response_language, "kn-IN")

        r4 = orchestrator.process_turn(
            self.arjun,
            _make_turn("Actually, make it normal priority.", self.conversation),
        )
        draft = get_active_draft("demo-arjun", str(self.conversation))
        self.assertEqual(draft["priority"], "MEDIUM")
        self.assertIsNotNone(r4.pending_action)
        self.assertEqual(r4.pending_action.action.amount, 2500.0)
        self.assertEqual(r4.pending_action.action.priority, "MEDIUM")

        orchestrator.process_turn(
            self.arjun,
            _make_turn("No, amount was not deducted.", self.conversation),
        )
        draft = get_active_draft("demo-arjun", str(self.conversation))
        self.assertEqual(draft["debit_confirmed"], 0)

    def test_hindi_english_latin_script_flow(self):
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 6)
        )
        r1 = orchestrator.process_turn(
            self.arjun,
            _make_turn(
                "Maine 10,500 UPI payment kiya, lekin mere friend ko amount receive nahi hua.",
                self.conversation,
            ),
        )
        self.assertEqual(r1.response_language, "hi-IN")

        r2 = orchestrator.process_turn(
            self.arjun,
            _make_turn(
                "Amount deduct ho gaya, but beneficiary ko credit nahi hua.",
                self.conversation,
            ),
        )
        self.assertEqual(r2.response_language, "hi-IN")
        self.assertIn("high priority", r2.assistant_text.casefold())

        r3 = orchestrator.process_turn(
            self.arjun,
            _make_turn("Haan, high priority rakho.", self.conversation),
        )
        self.assertEqual(r3.response_language, "hi-IN")
        self.assertIsNotNone(r3.pending_action)
        self.assertEqual(r3.pending_action.action.priority, "HIGH")
        self.assertEqual(r3.pending_action.action.amount, 10500.0)

    def test_generic_affirmative_only_infers_high_priority_after_priority_question(self):
        deduction_history = [
            {"role": "assistant", "sequence_number": 2, "assistant_response_text": "Sure. Is the amount deducted from your account?"},
        ]
        self.assertFalse(_is_affirmative_priority_reply("ಹೌದು, ಹೌದು.", deduction_history, 3))

        priority_history = [
            {"role": "assistant", "sequence_number": 2, "assistant_response_text": "Understood. Would you like to mark it as high priority?"},
        ]
        self.assertTrue(_is_affirmative_priority_reply("ಹೌದು, ಹೌದು.", priority_history, 3))

    def test_failed_transaction_queries_filter_only_failed_and_never_dump_success(self):
        queries = [
            ("recent failed transaction ತೆಗಿಯಂಗ.", "kn-IN"),
            ("Show only failed transactions.", "en-IN"),
            ("Were there any failed UPI transactions?", "en-IN"),
        ]
        for query_text, expected_lang in queries:
            self.assertTrue(_is_failed_transaction_list_request(query_text), query_text)
            conv_id = create_conversation(self.arjun)["conversation_id"]
            orchestrator = AssistantOrchestrator(
                llm_provider=MockLLMProvider([
                    LLMResponse(tool_calls=[
                        LLMToolCall(call_id="c1", name="get_recent_transactions", arguments={"limit": 100}),
                    ]),
                    LLMResponse(text="Should not be used"),
                ])
            )
            res = orchestrator.process_turn(self.arjun, _make_turn(query_text, conv_id))
            self.assertEqual(res.response_language, expected_lang)
            self.assertNotIn("Swiggy", res.assistant_text)
            self.assertIn("failed", res.assistant_text.casefold())

        # Now insert an actual FAILED transaction and verify only FAILED is returned
        conn = database.get_connection()
        try:
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, reference_id, transaction_date, merchant,
                    category, amount, transaction_type, status, description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.acc_id, "TR-FAILED-1", "2026-11-11T10:00:00Z",
                    "Zomato", "FOOD", 420.0, "DEBIT", "FAILED", "UPI timeout",
                ),
            )
            conn.commit()
        finally:
            conn.close()

        conv_id = create_conversation(self.arjun)["conversation_id"]
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(tool_calls=[
                    LLMToolCall(call_id="c2", name="get_recent_transactions", arguments={"limit": 100}),
                ]),
            ])
        )
        res = orchestrator.process_turn(
            self.arjun, _make_turn("recent failed transaction ತೆಗಿಯಂಗ.", conv_id)
        )
        self.assertIn("Zomato", res.assistant_text)
        self.assertNotIn("Swiggy", res.assistant_text)

    def test_language_detection_for_code_mixed_and_slot_extraction(self):
        self.assertEqual(
            _preferred_response_language("Nanna account inda 10,500 UPI payment madidini, but friend ge amount receive agilla."),
            "kn-IN",
        )
        self.assertEqual(
            _preferred_response_language("Maine 10,500 UPI payment kiya, lekin mere friend ko amount receive nahi hua."),
            "hi-IN",
        )
        slots = _extract_support_ticket_slots("Actually, amount 10,500 alla, 2,500.")
        self.assertEqual(slots["amount"], 2500.0)

    def _create_proposed_upi_draft(self):
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 4)
        )
        orchestrator.process_turn(
            self.arjun,
            _make_turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 payment ಮಾಡಿದೆ, but ಅವನಿಗೆ amount receive ಆಗಿಲ್ಲ. Help me raise a UPI ticket.",
                self.conversation,
            ),
        )
        r2 = orchestrator.process_turn(
            self.arjun,
            _make_turn("ಹೌದು, high priority ಮಾಡಿ.", self.conversation),
        )
        self.assertIsNotNone(r2.pending_action)
        draft = get_active_draft("demo-arjun", str(self.conversation))
        self.assertEqual(draft["category"], "transaction")
        self.assertEqual(draft["priority"], "HIGH")
        self.assertEqual(draft["amount"], 10500.0)
        self.assertEqual(draft["status"], "proposed")
        return draft

    def test_active_upi_draft_does_not_intercept_multilingual_banking_queries(self):
        self._create_proposed_upi_draft()
        queries = [
            ("ನನ್ನ account balance ಹೇಳು.", "get_account_balance", "45,000"),
            ("ನಂದು account balance ಹೇಳು.", "get_account_balance", "45,000"),
            ("What is my account balance?", "get_account_balance", "45,000"),
            ("Mera account balance batao.", "get_account_balance", "45,000"),
            ("ನನ್ನ recent transactions ತೋರಿಸು.", "get_recent_transactions", "Swiggy"),
        ]
        for query_text, expected_tool, expected_fragment in queries:
            with self.subTest(query=query_text):
                provider = MockLLMProvider([
                    LLMResponse(tool_calls=[LLMToolCall(call_id="c1", name=expected_tool, arguments={})]),
                    LLMResponse(text=f"Result: {expected_fragment}"),
                ])
                orchestrator = AssistantOrchestrator(llm_provider=provider)
                res = orchestrator.process_turn(self.arjun, _make_turn(query_text, self.conversation))
                self.assertIn(expected_fragment, res.assistant_text)
                self.assertIsNone(res.pending_action)
                draft = get_active_draft("demo-arjun", str(self.conversation))
                self.assertIsNotNone(draft)
                self.assertEqual(draft["category"], "transaction")
                self.assertEqual(draft["priority"], "HIGH")
                self.assertEqual(draft["amount"], 10500.0)
                self.assertEqual(draft["status"], "proposed")

    def test_resume_explicit_category_edit_and_cancel_after_banking_query(self):
        self._create_proposed_upi_draft()
        # Temporary banking query
        bal_orch = AssistantOrchestrator(llm_provider=MockLLMProvider([
            LLMResponse(tool_calls=[LLMToolCall(call_id="b1", name="get_account_balance", arguments={})]),
            LLMResponse(text="Balance is ₹45,000.00"),
        ]))
        bal_res = bal_orch.process_turn(self.arjun, _make_turn("ನನ್ನ account balance ಹೇಳು.", self.conversation))
        self.assertIn("45,000", bal_res.assistant_text)

        # Resume ticket
        resume_orch = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        resumed = resume_orch.process_turn(self.arjun, _make_turn("Continue my ticket.", self.conversation))
        self.assertIsNotNone(resumed.pending_action)
        self.assertEqual(resumed.pending_action.action.category, "transaction")
        self.assertEqual(resumed.pending_action.action.amount, 10500.0)
        self.assertEqual(resumed.pending_action.action.priority, "HIGH")

        # Explicit category correction
        edited = resume_orch.process_turn(self.arjun, _make_turn("Change ticket category to Account.", self.conversation))
        self.assertIsNotNone(edited.pending_action)
        self.assertEqual(edited.pending_action.action.category, "account")
        draft = get_active_draft("demo-arjun", str(self.conversation))
        self.assertEqual(draft["category"], "account")

        # Explicit cancellation
        cancelled = resume_orch.process_turn(self.arjun, _make_turn("Cancel my ticket.", self.conversation))
        self.assertIn("cancel", cancelled.assistant_text.casefold())
        self.assertIsNone(get_active_draft("demo-arjun", str(self.conversation)))

    def test_multilingual_ticket_confirmations_create_once_and_stay_idempotent(self):
        confirmation_phrases = [
            "Yes, confirm.",
            "ಹೌದು, create ಮಾಡು.",
            "ಹಾಂ ಹಾಂ, confirm ಮಾಡಿದ್ದೀನಿ.",
            "Yes, confirm ಮಾಡಿದ್ದೀನಿ. ticket generate ಮಾಡು.",
            "Haan, submit kar do.",
            "ಹೌದು, ticket raise ಮಾಡಿ.",
        ]
        for idx, phrase in enumerate(confirmation_phrases):
            with self.subTest(phrase=phrase):
                conv_id = create_conversation(self.arjun)["conversation_id"]
                orch = AssistantOrchestrator(
                    llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 4)
                )
                orch.process_turn(
                    self.arjun,
                    _make_turn(
                        "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 payment ಮಾಡಿದೆ, but ಅವನಿಗೆ amount receive ಆಗಿಲ್ಲ. Help me raise a UPI ticket.",
                        conv_id,
                    ),
                )
                proposed = orch.process_turn(
                    self.arjun,
                    _make_turn("ಹೌದು, high priority ಮಾಡಿ.", conv_id),
                )
                self.assertIsNotNone(proposed.pending_action)

                confirmed = orch.process_turn(self.arjun, _make_turn(phrase, conv_id))
                self.assertRegex(confirmed.assistant_text, r"VS-[A-F0-9]{32}")
                self.assertIn("OPEN", confirmed.assistant_text)
                self.assertIsNone(get_active_draft("demo-arjun", str(conv_id)))

                # Duplicate confirmation must return the same reference without creating another ticket
                replay = orch.process_turn(self.arjun, _make_turn("Yes, confirm.", conv_id))
                self.assertRegex(replay.assistant_text, r"VS-[A-F0-9]{32}")

                conn = database.get_connection()
                try:
                    total = conn.execute("SELECT COUNT(*) FROM support_cases").fetchone()[0]
                finally:
                    conn.close()
                self.assertEqual(total, idx + 1)

    def test_negated_confirmation_does_not_create_ticket(self):
        self._create_proposed_upi_draft()
        orch = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        res = orch.process_turn(self.arjun, _make_turn("No, cancel my ticket.", self.conversation))
        self.assertTrue("cancel" in res.assistant_text.casefold() or "ರದ್ದು" in res.assistant_text)
        self.assertIsNone(get_active_draft("demo-arjun", str(self.conversation)))
        conn = database.get_connection()
        try:
            total = conn.execute("SELECT COUNT(*) FROM support_cases").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(total, 0)

    def test_balance_decrease_orchestrates_multistep_analysis_and_next_step(self):
        orch = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        res = orch.process_turn(
            self.arjun,
            _make_turn("Why did my account balance decrease?", self.conversation),
        )
        tool_names = {item.tool_name for item in res.tool_results if item.status == "succeeded"}
        self.assertEqual(
            tool_names,
            {
                "get_account_balance",
                "get_recent_transactions",
                "get_category_breakdown",
                "detect_unusual_spending",
            },
        )
        self.assertIn("Balance Change Analysis & Next Steps:", res.assistant_text)
        self.assertIn("Recommended next step:", res.assistant_text)


if __name__ == "__main__":
    unittest.main()
