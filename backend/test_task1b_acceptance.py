"""Task 1B production-acceptance regression tests (DB-backed ticket state & language routing)."""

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


def _principal(customer_key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        customer_key,
        uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


def _turn(
    text: str | None,
    conversation_id,
    *,
    language: str | None = None,
    input_mode: str = "text",
) -> AssistantTurnRequest:
    return AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode=input_mode,
        output_mode="text",
        text=text,
        response_language=language,
    )


class _DummySpeechService:
    def __init__(self) -> None:
        self.tts_calls = []

    def synthesize(self, text: str, language: str, **kwargs):
        self.tts_calls.append((text, language))
        return {"audio_base64": "UklGRg==", "mime_type": "audio/wav"}


class Task1BAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "vaanishield_task1b.db"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        database.initialize_database()
        conn = database.get_connection()
        try:
            conn.executemany(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                [
                    ("demo-arjun", "arjun@example.test", "Synthetic Arjun", 75000.0),
                    ("demo-priya", "priya@example.test", "Synthetic Priya", 68000.0),
                ],
            )
            arjun_id = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = 'demo-arjun'"
            ).fetchone()[0]
            priya_id = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = 'demo-priya'"
            ).fetchone()[0]
            conn.executemany(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance) VALUES (?, ?, ?, ?)",
                [
                    (arjun_id, "ACC1001", "SAVINGS", 52000.0),
                    (priya_id, "ACC2001", "SAVINGS", 44000.0),
                ],
            )
            conn.commit()
        finally:
            conn.close()
        self.principal = _principal("demo-arjun")
        self.other_principal = _principal("demo-priya")

    def tearDown(self) -> None:
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def _orchestrator(self, provider=None) -> AssistantOrchestrator:
        class _DefaultMockProvider(MockLLMProvider):
            def __init__(self) -> None:
                super().__init__(responses=[])

            def generate(self, messages, tools, *, response_language, required_tools=frozenset(), request_stage="unspecified"):
                last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
                tool_names = {getattr(t, "name", "") for t in (tools or [])}
                if "propose_support_ticket" in tool_names and "debited" in last_user.lower():
                    return LLMResponse(
                        text="",
                        tool_calls=(
                            LLMToolCall(
                                "propose_support_ticket",
                                {
                                    "category": "transaction",
                                    "priority": "high",
                                    "subject": "UPI transfer failed after debit",
                                    "description": "Sent ₹10,500 to friend via UPI; amount debited but not received.",
                                    "amount": 10500.0,
                                },
                                f"call_{uuid4().hex[:8]}",
                            ),
                        ),
                    )
                if required_tools and messages and messages[-1].role != "tool":
                    return LLMResponse(
                        text="",
                        tool_calls=(
                            LLMToolCall(
                                next(iter(sorted(required_tools))),
                                {},
                                f"call_{uuid4().hex[:8]}",
                            ),
                        ),
                    )
                if response_language == "kn-IN":
                    return LLMResponse(text="ನಿಮ್ಮ ದೂರನ್ನು ದಾಖಲಿಸಲು ವಿವರಗಳನ್ನು ಪರಿಶೀಲಿಸುತ್ತಿದ್ದೇನೆ.", tool_calls=[])
                if response_language == "hi-IN":
                    return LLMResponse(text="आपका बैलेंस ₹45,000 है।", tool_calls=[])
                return LLMResponse(text="Your support request has been noted.", tool_calls=[])

        return AssistantOrchestrator(
            llm_provider=provider or _DefaultMockProvider(),
        )

    def _submit_kannada_upi_ticket(self, orchestrator: AssistantOrchestrator, conv_id):
        res1 = orchestrator.process_turn(
            self.principal,
            _turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 send ಮಾಡಿದೆ, ಆದರೆ ಅವರಿಗೆ receive ಆಗಿಲ್ಲ, "
                "ನನ್ನ bank ನಿಂದ amount cut ಆಗಿದೆ, ಈಗ ಏನ್ ಮಾಡೋದು?",
                conv_id,
            ),
        )
        res2 = orchestrator.process_turn(
            self.principal,
            _turn("UPI, priority high, amount was debited. Please raise a support ticket.", conv_id),
        )
        self.assertIsNotNone(res2.pending_action)
        conf_id = res2.pending_action.confirmation_id
        conf = confirm_pending_action(
            self.principal,
            conf_id,
            ConfirmationRequest(
                conversation_id=conv_id,
                original_turn_id=res2.pending_action.original_turn_id,
                action_type="create_support_ticket",
                confirmation_method="button",
                confirmed=True,
            ),
        )
        self.assertEqual(conf.status, "executed")
        ticket_ref = conf.action_result.data["ticket_ref"]
        return res1, res2, conf_id, ticket_ref

    def test_submitted_ticket_never_resurfaces_on_continue_after_refresh_or_lagged_draft(self) -> None:
        orchestrator = self._orchestrator()
        conv_id = create_conversation(self.principal, "Task 1B Ticket State")["conversation_id"]
        _, _, conf_id, ticket_ref = self._submit_kannada_upi_ticket(orchestrator, conv_id)

        # Verify persisted DB state: draft is submitted and no active draft remains.
        self.assertIsNone(get_active_draft(self.principal.customer_key, str(conv_id)))

        # 1) "Continue my ticket" right after submission must NOT re-propose.
        cont1 = orchestrator.process_turn(self.principal, _turn("Continue my ticket", conv_id))
        self.assertIsNone(cont1.pending_action)
        self.assertIn(ticket_ref, cont1.assistant_text)
        self.assertIn("already created", cont1.assistant_text.lower())

        # 2) Simulate a lagged draft row (status left 'proposed' while pending_actions is 'executed').
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE support_ticket_drafts SET status = 'proposed', result_ticket_ref = NULL "
                "WHERE customer_key = ? AND conversation_id = ? AND confirmation_id = ?",
                (self.principal.customer_key, str(conv_id), str(conf_id)),
            )
            conn.commit()
        finally:
            conn.close()

        # Reconciler in get_active_draft must close the lagged draft against executed pending_actions.
        self.assertIsNone(get_active_draft(self.principal.customer_key, str(conv_id)))

        # 3) Reload history (as on page refresh) and ask "Continue my ticket" again.
        history = get_conversation_history(self.principal, conv_id, limit=25, cursor=None)
        self.assertGreaterEqual(len(history["items"]), 4)
        cont2 = orchestrator.process_turn(self.principal, _turn("Continue my ticket", conv_id))
        self.assertIsNone(cont2.pending_action)
        self.assertIn(ticket_ref, cont2.assistant_text)

        # 4) Repeat confirmation phrase must not create a duplicate ticket.
        before_count = len(list_support_cases(self.principal).get("items", []))
        repeat_conf = orchestrator.process_turn(self.principal, _turn("Confirm", conv_id))
        self.assertIsNone(repeat_conf.pending_action)
        self.assertIn(ticket_ref, repeat_conf.assistant_text)
        self.assertEqual(len(list_support_cases(self.principal).get("items", [])), before_count)

    def test_new_complaint_after_submission_starts_fresh_draft_and_cross_customer_isolated(self) -> None:
        orchestrator = self._orchestrator()
        conv_id = create_conversation(self.principal, "Sequential Complaints")["conversation_id"]
        _, _, _, first_ref = self._submit_kannada_upi_ticket(orchestrator, conv_id)

        # Start a genuinely new complaint in the same conversation after ticket submission.
        new_comp = orchestrator.process_turn(
            self.principal,
            _turn("I want to raise a new complaint: my debit card was declined at a merchant today.", conv_id),
        )
        # Should open a fresh active draft (or propose), never blocking on the old submitted ticket.
        active = get_active_draft(self.principal.customer_key, str(conv_id))
        self.assertIsNotNone(active or new_comp.pending_action)
        if active:
            self.assertNotEqual(active.get("result_ticket_ref"), first_ref)

        # Cross-customer isolation: another customer's active/submitted draft is completely separate.
        other_conv_id = create_conversation(self.other_principal, "Other Customer")["conversation_id"]
        self.assertIsNone(get_active_draft(self.other_principal.customer_key, str(conv_id)))
        other_cont = orchestrator.process_turn(self.other_principal, _turn("Continue my ticket", other_conv_id))
        self.assertIsNone(other_cont.pending_action)
        self.assertNotIn(first_ref, other_cont.assistant_text)

    def test_language_follows_latest_user_message_with_active_slot_preservation(self) -> None:
        class _LangEchoProvider(MockLLMProvider):
            def __init__(self) -> None:
                super().__init__(responses=[])

            def generate(self, messages, tools, *, response_language, required_tools=frozenset(), request_stage="unspecified"):
                last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
                tool_names = {getattr(t, "name", "") for t in (tools or [])}
                if "propose_support_ticket" in tool_names and "debited" in last_user.lower():
                    return LLMResponse(
                        text="",
                        tool_calls=(
                            LLMToolCall(
                                "propose_support_ticket",
                                {
                                    "category": "transaction",
                                    "priority": "high",
                                    "subject": "UPI transfer failed after debit",
                                    "description": "Sent ₹10,500 to friend via UPI; amount debited but not received.",
                                    "amount": 10500.0,
                                },
                                f"call_{uuid4().hex[:8]}",
                            ),
                        ),
                    )
                if required_tools and messages and messages[-1].role != "tool":
                    return LLMResponse(
                        text="",
                        tool_calls=(
                            LLMToolCall(
                                next(iter(sorted(required_tools))),
                                {},
                                f"call_{uuid4().hex[:8]}",
                            ),
                        ),
                    )
                if response_language == "kn-IN":
                    return LLMResponse(text="ನಿಮ್ಮ ಖಾತೆಯ ಬ್ಯಾಲೆನ್ಸ್ ₹45,000 ಇದೆ.", tool_calls=[])
                if response_language == "hi-IN":
                    return LLMResponse(text="आपका बैलेंस ₹45,000 है।", tool_calls=[])
                return LLMResponse(
                    text="A Fixed Deposit (FD) is a term deposit with a fixed interest rate and tenure.",
                    tool_calls=[],
                )

        orchestrator = self._orchestrator(_LangEchoProvider())
        conv_id = create_conversation(self.principal, "Language Switching")["conversation_id"]

        # Turn 1: Kannada-English complaint -> kn-IN · code-mixed
        t1 = orchestrator.process_turn(
            self.principal,
            _turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 send ಮಾಡಿದೆ, ಆದರೆ ಅವರಿಗೆ receive ಆಗಿಲ್ಲ, "
                "ನನ್ನ bank ನಿಂದ amount cut ಆಗಿದೆ, ಈಗ ಏನ್ ಮಾಡೋದು?",
                conv_id,
            ),
        )
        self.assertEqual(t1.response_language, "kn-IN")

        # Turn 2: Active Kannada-English support workflow + short English slot reply -> stays kn-IN · code-mixed
        t2 = orchestrator.process_turn(self.principal, _turn("Priority high", conv_id))
        self.assertEqual(t2.response_language, "kn-IN")
        self.assertTrue(t2.is_code_mixed)

        # Turn 3: Clear English informational question ("What is FD?") -> en-IN, NOT code-mixed
        t3 = orchestrator.process_turn(self.principal, _turn("What is FD?", conv_id))
        self.assertEqual(t3.response_language, "en-IN")
        self.assertFalse(t3.is_code_mixed)
        self.assertIn("Fixed Deposit", t3.assistant_text)

        # Turn 4: Confirm & submit ticket, then "Continue my ticket" -> en-IN, NOT code-mixed
        t4 = orchestrator.process_turn(self.principal, _turn("UPI, amount was debited. Raise a support ticket.", conv_id))
        self.assertIsNotNone(t4.pending_action)
        confirm_pending_action(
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
        t5 = orchestrator.process_turn(self.principal, _turn("Continue my ticket", conv_id))
        self.assertEqual(t5.response_language, "en-IN")
        self.assertFalse(t5.is_code_mixed)

        # Turn 5: Pure Kannada -> kn-IN, NOT code-mixed
        t6 = orchestrator.process_turn(self.principal, _turn("ನನ್ನ ಖಾತೆಯ ಬ್ಯಾಲೆನ್ಸ್ ಎಷ್ಟು?", conv_id))
        self.assertEqual(t6.response_language, "kn-IN")
        self.assertFalse(t6.is_code_mixed)

        # Turn 6: Pure Hindi -> hi-IN, NOT code-mixed
        t7 = orchestrator.process_turn(self.principal, _turn("मेरा बैलेंस कितना है?", conv_id))
        self.assertEqual(t7.response_language, "hi-IN")
        self.assertFalse(t7.is_code_mixed)

        # Turn 7: Genuine code-mixed Kannada-English -> kn-IN, code-mixed
        t8 = orchestrator.process_turn(
            self.principal,
            _turn("Yes, ನನ್ನ friend ಗೆ UPI send ಮಾಡಿದೆ", conv_id),
        )
        self.assertEqual(t8.response_language, "kn-IN")
        self.assertTrue(t8.is_code_mixed)


if __name__ == "__main__":
    unittest.main()
