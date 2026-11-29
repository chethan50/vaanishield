"""Regression tests for interrupted support-ticket workflows, resume state, and language switching."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from services import database
from services.assistant_service import AssistantOrchestrator
from services.conversation_service import create_conversation, get_conversation_history
from services.customer_support_service import list_support_cases
from services.llm_adapters import MockLLMProvider
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.pending_action_service import confirm_pending_action
from services.principal import CustomerPrincipal
from services.support_draft_service import get_active_draft


def _principal(customer_key: str = "demo-arjun", session_id=None) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        customer_key,
        session_id or uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


def _turn(text: str, conversation_id) -> AssistantTurnRequest:
    return AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language=None,
    )


class _WorkflowAwareMockProvider(MockLLMProvider):
    """Mock provider supporting multi-step support collection, proposals, and banking queries."""

    def __init__(self) -> None:
        super().__init__(responses=[])

    def generate(
        self,
        messages,
        tools,
        *,
        response_language,
        required_tools=frozenset(),
        request_stage="unspecified",
    ):
        tool_names = {getattr(t, "name", "") for t in (tools or [])}
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        has_tool_result = bool(messages and messages[-1].role == "tool")

        if required_tools and not has_tool_result:
            req = next(iter(sorted(required_tools)))
            return LLMResponse(
                text="",
                tool_calls=(LLMToolCall(req, {}, f"call_{uuid4().hex[:8]}"),),
            )

        if "propose_support_ticket" in tool_names and not has_tool_result:
            return LLMResponse(
                text="",
                tool_calls=(
                    LLMToolCall(
                        "propose_support_ticket",
                        {
                            "category": "transaction",
                            "priority": "HIGH",
                            "subject": "UPI transfer failed after debit",
                            "description": "Transferred ₹10,000 to friend via UPI, beneficiary did not receive amount.",
                            "amount": 10000.0,
                        },
                        f"call_{uuid4().hex[:8]}",
                    ),
                ),
            )

        lower = last_user.casefold()
        if response_language == "kn-IN":
            return LLMResponse(
                text="ನಿಮ್ಮ ಖಾತೆಯ ಬ್ಯಾಲೆನ್ಸ್ ₹52,000.00 ಇದೆ.",
                tool_calls=[],
            )
        if response_language == "hi-IN":
            return LLMResponse(
                text="आपका खाता बैलेंस ₹52,000.00 है।",
                tool_calls=[],
            )
        if "balance" in lower:
            return LLMResponse(text="Your Savings account ACC1001 balance is ₹52,000.00.", tool_calls=[])
        if "transaction" in lower:
            return LLMResponse(text="Your recent transaction was ₹10,000.00 via UPI.", tool_calls=[])
        if "fd" in lower or "loan" in lower:
            return LLMResponse(text="Fixed Deposits and loans are available in your account.", tool_calls=[])
        return LLMResponse(text="How else can I assist with your banking request?", tool_calls=[])


class InterruptedSupportWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "vaanishield_interrupted.db"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        database.initialize_database()
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                ("demo-arjun", "arjun@example.test", "Synthetic Arjun", 75000.0),
            )
            arjun_id = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = 'demo-arjun'"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance) VALUES (?, ?, ?, ?)",
                (arjun_id, "ACC1001", "SAVINGS", 52000.0),
            )
            conn.commit()
        finally:
            conn.close()
        self.principal = _principal("demo-arjun")
        self.orchestrator = AssistantOrchestrator(llm_provider=_WorkflowAwareMockProvider())

    def tearDown(self) -> None:
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_sequence_a_d_e_collecting_draft_survives_single_and_multiple_banking_queries(self) -> None:
        conv_id = create_conversation(self.principal, "Seq ADE")["conversation_id"]

        # Start complaint (collecting draft: needs payment method / priority)
        r1 = self.orchestrator.process_turn(
            self.principal,
            _turn(
                "I transferred ₹10,000 to my friend, but the beneficiary says the amount was not received. "
                "Help me raise a ticket.",
                conv_id,
            ),
        )
        self.assertIsNone(r1.pending_action)
        draft = get_active_draft(self.principal.customer_key, str(conv_id))
        self.assertIsNotNone(draft)
        self.assertEqual(draft["status"], "collecting")

        # Provide UPI (Sequence A: still collecting priority)
        self.orchestrator.process_turn(self.principal, _turn("UPI", conv_id))
        self.assertEqual(get_active_draft(self.principal.customer_key, str(conv_id))["status"], "collecting")

        # Sequence A + D + E: Ask balance, transactions, and general banking question
        bal = self.orchestrator.process_turn(self.principal, _turn("Tell me my account balance.", conv_id))
        self.assertIn("52,000", bal.assistant_text)
        tx = self.orchestrator.process_turn(self.principal, _turn("Show my recent transactions.", conv_id))
        self.assertIsNotNone(tx.assistant_text)
        fd = self.orchestrator.process_turn(self.principal, _turn("What is FD?", conv_id))
        self.assertIn("Fixed Deposits", fd.assistant_text)

        # Resume draft: must still have active draft (with HIGH priority supplied or clarifying)
        resumed = self.orchestrator.process_turn(self.principal, _turn("Continue creating my ticket.", conv_id))
        self.assertTrue(
            resumed.pending_action is not None
            or get_active_draft(self.principal.customer_key, str(conv_id)) is not None
        )

    def test_sequence_b_c_f_exact_repro_before_and_after_submission_with_history_reload(self) -> None:
        conv_id = create_conversation(self.principal, "Exact Repro BCF")["conversation_id"]

        # Steps 2-5: complaint -> UPI -> HIGH -> proposal
        self.orchestrator.process_turn(
            self.principal,
            _turn(
                "I transferred ₹10,000 to my friend, but the beneficiary says the amount was not received. "
                "Help me raise a ticket.",
                conv_id,
            ),
        )
        self.orchestrator.process_turn(self.principal, _turn("UPI", conv_id))
        prop = self.orchestrator.process_turn(self.principal, _turn("HIGH", conv_id))
        self.assertIsNotNone(prop.pending_action)
        orig_conf_id = prop.pending_action.confirmation_id
        self.assertEqual(get_active_draft(self.principal.customer_key, str(conv_id))["status"], "proposed")

        # Steps 6-8 (Sequence B: before confirming): balance inquiry -> "Continue creating my ticket."
        bal1 = self.orchestrator.process_turn(self.principal, _turn("Tell me my account balance.", conv_id))
        self.assertIn("52,000", bal1.assistant_text)
        resumed = self.orchestrator.process_turn(self.principal, _turn("Continue creating my ticket.", conv_id))
        self.assertIsNotNone(resumed.pending_action)
        self.assertEqual(resumed.pending_action.confirmation_id, orig_conf_id)

        # Sequence C: Confirm & submit ticket -> balance inquiry -> "Continue creating my ticket."
        conf = confirm_pending_action(
            self.principal,
            orig_conf_id,
            ConfirmationRequest(
                conversation_id=conv_id,
                original_turn_id=prop.pending_action.original_turn_id,
                action_type="create_support_ticket",
                confirmation_method="button",
                confirmed=True,
            ),
        )
        self.assertEqual(conf.status, "executed")
        ticket_ref = conf.action_result.data["ticket_ref"]
        before_tickets = len(list_support_cases(self.principal).get("items", []))

        self.orchestrator.process_turn(self.principal, _turn("Tell me my account balance.", conv_id))
        after_sub = self.orchestrator.process_turn(self.principal, _turn("Continue creating my ticket.", conv_id))
        self.assertIsNone(after_sub.pending_action)
        self.assertIn(ticket_ref, after_sub.assistant_text)
        self.assertIn("already created", after_sub.assistant_text.casefold())
        self.assertEqual(len(list_support_cases(self.principal).get("items", [])), before_tickets)

        # Sequence F: Reload conversation history AND switch to a new session_id -> still preserves submitted state
        history = get_conversation_history(self.principal, conv_id, limit=50, cursor=None)
        self.assertGreaterEqual(len(history["items"]), 8)
        new_session_principal = _principal("demo-arjun", session_id=uuid4())
        reloaded_resume = self.orchestrator.process_turn(
            new_session_principal, _turn("Continue creating my ticket.", conv_id)
        )
        self.assertIsNone(reloaded_resume.pending_action)
        self.assertIn(ticket_ref, reloaded_resume.assistant_text)
        self.assertEqual(len(list_support_cases(new_session_principal).get("items", [])), before_tickets)

    def test_sequence_g_multilingual_switching_preserves_ticket_state(self) -> None:
        conv_id = create_conversation(self.principal, "Seq G Multilingual")["conversation_id"]

        # 1) Kannada-English complaint
        t1 = self.orchestrator.process_turn(
            self.principal,
            _turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 send ಮಾಡಿದೆ, ಆದರೆ ಅವರಿಗೆ receive ಆಗಿಲ್ಲ, "
                "ನನ್ನ bank ನಿಂದ amount cut ಆಗಿದೆ, ಈಗ ಏನ್ ಮಾಡೋದು?",
                conv_id,
            ),
        )
        self.assertEqual(t1.response_language, "kn-IN")

        # 2) Pure Hindi balance question in the middle
        t2 = self.orchestrator.process_turn(self.principal, _turn("मेरा बैलेंस कितना है?", conv_id))
        self.assertEqual(t2.response_language, "hi-IN")
        self.assertFalse(t2.is_code_mixed)
        # Active draft must still exist after Hindi banking query
        self.assertIsNotNone(get_active_draft(self.principal.customer_key, str(conv_id)))

        # 3) Resume in English ("Continue creating my ticket.")
        t3 = self.orchestrator.process_turn(self.principal, _turn("Continue creating my ticket.", conv_id))
        self.assertEqual(t3.response_language, "en-IN")
        self.assertFalse(t3.is_code_mixed)

        # 4) Supply remaining slots and submit
        t4 = self.orchestrator.process_turn(self.principal, _turn("UPI, HIGH, debited", conv_id))
        self.assertIsNotNone(t4.pending_action)
        conf = confirm_pending_action(
            self.principal,
            t4.pending_action.confirmation_id,
            ConfirmationRequest(
                conversation_id=conv_id,
                original_turn_id=t4.pending_action.original_turn_id,
                action_type="create_support_ticket",
                confirmation_method="button",
                confirmed=True,
            ),
        )
        ticket_ref = conf.action_result.data["ticket_ref"]

        # 5) Pure Kannada balance question then English resume -> submitted ticket preserved
        t5 = self.orchestrator.process_turn(self.principal, _turn("ನನ್ನ ಖಾತೆಯ ಬ್ಯಾಲೆನ್ಸ್ ಎಷ್ಟು?", conv_id))
        self.assertEqual(t5.response_language, "kn-IN")
        t6 = self.orchestrator.process_turn(self.principal, _turn("Continue creating my ticket.", conv_id))
        self.assertEqual(t6.response_language, "en-IN")
        self.assertIsNone(t6.pending_action)
        self.assertIn(ticket_ref, t6.assistant_text)


if __name__ == "__main__":
    unittest.main()

