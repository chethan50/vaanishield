"""Comprehensive Task 1 regression tests for conversational support-ticket workflows."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth, main
from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from frontend.components.conversation import messages_from_turn_response, render_messages
from services import database
from services.assistant_service import (
    AssistantOrchestrator,
    Transcription,
    _extract_amount_from_text,
    _extract_payment_method,
    _extract_support_ticket_slots,
)
from services.conversation_service import create_conversation
from services.customer_support_service import list_support_cases
from services.llm_adapters import MockLLMProvider
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.pending_action_service import PendingActionError, PendingActionNotFound, confirm_pending_action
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
    audio_upload_id=None,
) -> AssistantTurnRequest:
    return AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode=input_mode,
        output_mode="text",
        text=None if input_mode == "speech" and text is None else text,
        response_language=language,
        audio_upload_id=audio_upload_id if input_mode == "speech" else None,
    )


class _DummyCtx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _DummyStreamlit:
    def __init__(self):
        self.successes = []
        self.buttons = []

    def chat_message(self, role):
        return _DummyCtx()

    def container(self, *args, **kwargs):
        return _DummyCtx()

    def columns(self, count):
        return [_DummyStreamlit() for _ in range(count)]

    def markdown(self, *args, **kwargs):
        return None

    def caption(self, *args, **kwargs):
        return None

    def write(self, *args, **kwargs):
        return None

    def info(self, *args, **kwargs):
        return None

    def warning(self, *args, **kwargs):
        return None

    def success(self, text, *args, **kwargs):
        self.successes.append(text)

    def audio(self, *args, **kwargs):
        return None

    def button(self, label, key=None, **kwargs):
        self.buttons.append((label, key))
        return False


class Task1SupportWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(
            database, "DB_PATH", Path(self.temp_dir.name) / "task1-workflow.sqlite3"
        )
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
        self.arjun = _principal("demo-arjun")
        self.priya = _principal("demo-priya")
        self.conversation = create_conversation(self.arjun)["conversation_id"]
        self.priya_conversation = create_conversation(self.priya)["conversation_id"]
        self.initial_arjun_refs = {case["ticket_ref"] for case in list_support_cases(self.arjun).get("items", [])}
        self.initial_priya_refs = {case["ticket_ref"] for case in list_support_cases(self.priya).get("items", [])}

    def _new_tickets(self, principal: CustomerPrincipal | None = None) -> list[dict]:
        principal = principal or self.arjun
        initial = (
            self.initial_arjun_refs
            if principal.customer_key == self.arjun.customer_key
            else self.initial_priya_refs
        )
        return [
            case for case in list_support_cases(principal).get("items", [])
            if case["ticket_ref"] not in initial
        ]

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def _pending_count(customer_key: str, status: str | None = None) -> int:
        conn = database.get_connection()
        try:
            if status:
                row = conn.execute(
                    "SELECT COUNT(*) FROM pending_actions WHERE customer_key = ? AND status = ?",
                    (customer_key, status),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM pending_actions WHERE customer_key = ?",
                    (customer_key,),
                ).fetchone()
            return int(row[0])
        finally:
            conn.close()

    @staticmethod
    def _draft_row(customer_key: str, conversation_id) -> dict | None:
        conn = database.get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM support_ticket_drafts WHERE customer_key = ? AND conversation_id = ?",
                (customer_key, str(conversation_id)),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def test_01_kannada_english_exact_complaint_asks_payment_method_without_assuming_upi(self):
        complaint = (
            "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ, but ಅವ್ನು ಹೇಳ್ತಿದ್ದಾನೆ ಅವ್ನು "
            "receive ಮಾಡಿಲ್ಲ ಅಂತ. So, ನನಗೆ ticket raise ಮಾಡೋಕ್ಕೆ help ಮಾಡು."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")]))
        r1 = orchestrator.process_turn(self.arjun, _turn(complaint, self.conversation))

        self.assertEqual(r1.response_language, "kn-IN")
        self.assertTrue(r1.is_code_mixed)
        self.assertIsNone(r1.pending_action)
        self.assertEqual(len(self._new_tickets()), 0)

        draft = get_active_draft(self.arjun.customer_key, str(self.conversation))
        self.assertIsNotNone(draft)
        self.assertEqual(draft["category"], "transaction")
        self.assertEqual(draft["amount"], 10500.0)
        self.assertIsNone(draft["priority"])
        self.assertIn("beneficiary", draft["subject"].casefold())
        self.assertNotIn("upi", draft["subject"].casefold())
        self.assertNotIn("upi", draft["description"].casefold())
        self.assertIn("ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ", draft["description"])
        self.assertIn("10,500", draft["description"])
        self.assertNotIn(
            "Amount deducted from the customer's account, but merchant has not received payment",
            draft["description"],
        )
        self.assertIn("payment method", r1.assistant_text.casefold())
        self.assertIn("UPI, IMPS, NEFT", r1.assistant_text)

    def test_01b_ungrounded_llm_upi_or_priority_hallucination_is_blocked(self):
        conv2 = create_conversation(self.arjun)["conversation_id"]
        complaint = (
            "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ, but ಅವ್ನು ಹೇಳ್ತಿದ್ದಾನೆ ಅವ್ನು "
            "receive ಮಾಡಿಲ್ಲ ಅಂತ. So, ನನಗೆ ticket raise ಮಾಡೋಕ್ಕೆ help ಮಾಡು."
        )
        provider = MockLLMProvider([
            LLMResponse(tool_calls=(
                LLMToolCall(
                    "propose_support_ticket",
                    {
                        "category": "transaction",
                        "priority": "HIGH",
                        "subject": "UPI payment failed",
                        "description": "Payment deducted from account.",
                        "amount": 10500.0,
                    },
                    "hallucinated-upi",
                ),
            ))
        ])
        r1 = AssistantOrchestrator(llm_provider=provider).process_turn(
            self.arjun, _turn(complaint, conv2)
        )
        self.assertIsNone(r1.pending_action)
        self.assertEqual(len(self._new_tickets()), 0)
        self.assertIn("payment method", r1.assistant_text.casefold())

    def test_02_comma_and_currency_word_amount_extraction(self):
        self.assertEqual(_extract_amount_from_text("Amount 10,500 sent to friend"), 10500.0)
        self.assertEqual(_extract_amount_from_text("ten thousand five hundred rupees debited"), 10500.0)
        self.assertEqual(_extract_amount_from_text("I transferred 10 thousand 500 to my friend"), 10500.0)
        self.assertEqual(_extract_amount_from_text("Sent 10.5k via IMPS"), 10500.0)
        self.assertEqual(_extract_amount_from_text("Transferred 1.5 lakh yesterday"), 150000.0)
        self.assertEqual(
            _extract_amount_from_text("My card ending 1234 via GPay 2 had failed payment of Rs. 4,250.50"),
            4250.5,
        )
        self.assertIsNone(_extract_payment_method("ನಾನು friend ಗೆ 10,500 ಹಾಕ್ದೆ receive ಆಗಿಲ್ಲ"))
        self.assertEqual(_extract_payment_method("UPI issue."), "UPI")
        self.assertEqual(_extract_payment_method("Paid via IMPS transfer"), "IMPS")

    def test_03_description_preservation_and_no_slot_overwrite_across_turns(self):
        complaint = (
            "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ, but ಅವ್ನು ಹೇಳ್ತಿದ್ದಾನೆ ಅವ್ನು "
            "receive ಮಾಡಿಲ್ಲ ಅಂತ. So, ನನಗೆ ticket raise ಮಾಡೋಕ್ಕೆ help ಮಾಡು."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 8))
        orchestrator.process_turn(self.arjun, _turn(complaint, self.conversation))

        r2 = orchestrator.process_turn(self.arjun, _turn("UPI issue.", self.conversation))
        self.assertIsNone(r2.pending_action)
        self.assertEqual(r2.response_language, "kn-IN")
        self.assertTrue(r2.is_code_mixed)
        self.assertNotIn("payment method", r2.assistant_text.casefold())
        self.assertIn("high priority", r2.assistant_text.casefold())

        r3 = orchestrator.process_turn(self.arjun, _turn("High priority ಅಂತ mark ಮಾಡು.", self.conversation))
        self.assertIsNotNone(r3.pending_action)
        action = r3.pending_action.action
        self.assertEqual(action.category, "transaction")
        self.assertEqual(action.priority, "HIGH")
        self.assertEqual(action.amount, 10500.0)
        self.assertEqual(action.subject, "UPI payment debited but not received by beneficiary")
        self.assertIn("ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ", action.description)
        self.assertIn("friend", action.description)
        self.assertIn("Payment method: UPI", action.description)

        r4 = orchestrator.process_turn(self.arjun, _turn("Change ticket category to Account.", self.conversation))
        self.assertIsNotNone(r4.pending_action)
        self.assertEqual(r4.pending_action.action.category, "account")
        self.assertIn("ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ", r4.pending_action.action.description)

        r5 = orchestrator.process_turn(self.arjun, _turn("Transaction category ಇಡು.", self.conversation))
        self.assertIsNotNone(r5.pending_action)
        self.assertEqual(r5.pending_action.action.category, "transaction")
        self.assertEqual(r5.pending_action.action.subject, "UPI payment debited but not received by beneficiary")
        self.assertIn("ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ", r5.pending_action.action.description)

        r6 = orchestrator.process_turn(self.arjun, _turn("ಅದೇ details ಇಟ್ಟುಕೋ.", self.conversation))
        self.assertIsNotNone(r6.pending_action)
        self.assertEqual(r6.pending_action.confirmation_id, r5.pending_action.confirmation_id)
        self.assertIn("ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ", r6.pending_action.action.description)

    def test_04_natural_slot_answers_and_amount_correction(self):
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 6))
        r1 = orchestrator.process_turn(
            self.arjun,
            _turn("My UPI payment failed and amount was deducted, raise high priority ticket.", self.conversation),
        )
        self.assertIsNotNone(r1.pending_action)
        first_conf = r1.pending_action.confirmation_id

        r2 = orchestrator.process_turn(self.arjun, _turn("Amount 10,500.", self.conversation))
        self.assertIsNotNone(r2.pending_action)
        self.assertNotEqual(r2.pending_action.confirmation_id, first_conf)
        self.assertEqual(r2.pending_action.action.amount, 10500.0)
        self.assertEqual(self._pending_count(self.arjun.customer_key, "pending"), 1)
        self.assertEqual(self._pending_count(self.arjun.customer_key, "declined"), 1)

    def test_05_missing_payment_method_with_priority_supplied_does_not_reask_priority(self):
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 4))
        r1 = orchestrator.process_turn(
            self.arjun,
            _turn("I sent 10,500 to my friend and they have not received it, high priority ticket please.", self.conversation),
        )
        self.assertIsNone(r1.pending_action)
        self.assertIn("payment method", r1.assistant_text.casefold())
        self.assertNotIn("high priority", r1.assistant_text.casefold())

        r2 = orchestrator.process_turn(self.arjun, _turn("IMPS", self.conversation))
        self.assertIsNotNone(r2.pending_action)
        self.assertEqual(r2.pending_action.action.category, "transaction")
        self.assertEqual(r2.pending_action.action.priority, "HIGH")
        self.assertEqual(r2.pending_action.action.amount, 10500.0)
        self.assertIn("IMPS", r2.pending_action.action.subject)

    def test_06_repeated_priority_answers_update_cleanly_without_creating_tickets(self):
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 6))
        orchestrator.process_turn(
            self.arjun,
            _turn("My UPI payment of ₹5,000 failed and was deducted.", self.conversation),
        )
        p1 = orchestrator.process_turn(self.arjun, _turn("High priority", self.conversation))
        self.assertIsNotNone(p1.pending_action)
        self.assertEqual(p1.pending_action.action.priority, "HIGH")

        p2 = orchestrator.process_turn(self.arjun, _turn("Actually make it urgent priority.", self.conversation))
        self.assertIsNotNone(p2.pending_action)
        self.assertEqual(p2.pending_action.action.priority, "URGENT")
        self.assertEqual(self._pending_count(self.arjun.customer_key, "pending"), 1)
        self.assertEqual(len(self._new_tickets()), 0)

    def test_07_confirm_state_machine_and_duplicate_confirm_blocked_everywhere(self):
        class _VoiceConfirmTranscriber:
            def transcribe(self, principal, audio_upload_id, language_hint):
                return Transcription("ಹೌದು, ticket raise ಮಾಡಿ.", ("kn-IN", "en-IN"), True)

        orchestrator = AssistantOrchestrator(
            transcriber=_VoiceConfirmTranscriber(),
            llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 8),
        )
        orchestrator.process_turn(
            self.arjun,
            _turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ, but ಅವ್ನು ಹೇಳ್ತಿದ್ದಾನೆ ಅವ್ನು receive ಮಾಡಿಲ್ಲ ಅಂತ. So, ನನಗೆ ticket raise ಮಾಡೋಕ್ಕೆ help ಮಾಡು.",
                self.conversation,
            ),
        )
        orchestrator.process_turn(self.arjun, _turn("UPI issue.", self.conversation))
        proposed = orchestrator.process_turn(self.arjun, _turn("High priority ಅಂತ mark ಮಾಡು.", self.conversation))
        self.assertIsNotNone(proposed.pending_action)
        conf_id = proposed.pending_action.confirmation_id
        orig_turn_id = proposed.pending_action.original_turn_id

        ack = orchestrator.process_turn(self.arjun, _turn("ಅದೇ details ಇಟ್ಟುಕೋ.", self.conversation))
        self.assertIsNotNone(ack.pending_action)
        self.assertEqual(ack.pending_action.confirmation_id, conf_id)

        confirmed = orchestrator.process_turn(self.arjun, _turn("Yes, confirm.", self.conversation))
        self.assertIsNone(confirmed.pending_action)
        tickets = self._new_tickets()
        self.assertEqual(len(tickets), 1)
        ticket_ref = tickets[0]["ticket_ref"]
        self.assertIn(ticket_ref, confirmed.assistant_text)

        draft_row = self._draft_row(self.arjun.customer_key, self.conversation)
        self.assertEqual(draft_row["status"], "submitted")
        self.assertEqual(draft_row["result_ticket_ref"], ticket_ref)

        # Duplicate confirmation via Kannada voice turn must not create a second ticket
        dup_voice = orchestrator.process_turn(
            self.arjun, _turn(None, self.conversation, input_mode="speech", audio_upload_id=uuid4())
        )
        self.assertIsNone(dup_voice.pending_action)
        self.assertIn(ticket_ref, dup_voice.assistant_text)
        self.assertEqual(len(self._new_tickets()), 1)

        # Duplicate button confirmation via FastAPI endpoint returns replay with same ticket_ref, still 1 ticket
        old_overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.arjun
        try:
            with TestClient(main.app) as client:
                api_res = client.post(
                    f"/api/v1/assistant/confirmations/{conf_id}",
                    json={
                        "confirmed": True,
                        "confirmation_method": "button",
                        "conversation_id": str(self.conversation),
                        "original_turn_id": str(orig_turn_id),
                        "action_type": "create_support_ticket",
                    },
                )
        finally:
            main.app.dependency_overrides.clear()
            main.app.dependency_overrides.update(old_overrides)

        self.assertEqual(api_res.status_code, 200)
        self.assertEqual(api_res.json()["action_result"]["data"]["ticket_ref"], ticket_ref)
        self.assertEqual(len(self._new_tickets()), 1)

        # Trying to resume a submitted draft does not reopen it
        after_resume = orchestrator.process_turn(self.arjun, _turn("Continue my ticket.", self.conversation))
        self.assertIsNone(after_resume.pending_action)
        self.assertIn(ticket_ref, after_resume.assistant_text)
        self.assertEqual(len(self._new_tickets()), 1)

    def test_08_cancellation_creates_zero_tickets_and_blocks_button_confirm(self):
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 6))
        orchestrator.process_turn(
            self.arjun,
            _turn("My ₹10,500 UPI payment failed and money got deducted. High priority.", self.conversation),
        )
        draft = get_active_draft(self.arjun.customer_key, str(self.conversation))
        self.assertEqual(draft["status"], "proposed")
        conf_id = draft["confirmation_id"]

        cancel_res = orchestrator.process_turn(self.arjun, _turn("Cancel my ticket.", self.conversation))
        self.assertIsNone(cancel_res.pending_action)
        self.assertIn("cancel", cancel_res.assistant_text.casefold())
        self.assertIsNone(get_active_draft(self.arjun.customer_key, str(self.conversation)))
        self.assertEqual(self._draft_row(self.arjun.customer_key, self.conversation)["status"], "cancelled")
        self.assertEqual(len(self._new_tickets()), 0)

        confirm_after_cancel = orchestrator.process_turn(self.arjun, _turn("Yes, confirm.", self.conversation))
        self.assertIsNone(confirm_after_cancel.pending_action)
        self.assertIn("cancel", confirm_after_cancel.assistant_text.casefold())
        self.assertEqual(len(self._new_tickets()), 0)

        old_overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.arjun
        try:
            with TestClient(main.app) as client:
                read_connection = database.get_connection()
                try:
                    row = read_connection.execute(
                        "SELECT original_turn_id FROM pending_actions WHERE confirmation_id = ?",
                        (conf_id,),
                    ).fetchone()
                finally:
                    read_connection.close()
                api_res = client.post(
                    f"/api/v1/assistant/confirmations/{conf_id}",
                    json={
                        "confirmed": True,
                        "confirmation_method": "button",
                        "conversation_id": str(self.conversation),
                        "original_turn_id": row["original_turn_id"],
                        "action_type": "create_support_ticket",
                    },
                )
        finally:
            main.app.dependency_overrides.clear()
            main.app.dependency_overrides.update(old_overrides)

        self.assertIn(api_res.status_code, (404, 409))
        self.assertEqual(len(self._new_tickets()), 0)

    def test_09_exact_section5_ten_step_topic_switch_resume_and_confirm_flow(self):
        fd_answer = "A Fixed Deposit (FD) is a term deposit offering fixed interest over a chosen tenure."
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(text="Mock"),
                LLMResponse(text=fd_answer),
                LLMResponse(text="Mock"),
            ])
        )
        step1 = orchestrator.process_turn(
            self.arjun,
            _turn(
                "So, ನಾನು ನನ್ನ friend ಗೆ 10,500 amount ಹಾಕ್ದೆ, but ಅವ್ನು ಹೇಳ್ತಿದ್ದಾನೆ ಅವ್ನು receive ಮಾಡಿಲ್ಲ ಅಂತ. So, ನನಗೆ ticket raise ಮಾಡೋಕ್ಕೆ help ಮಾಡು.",
                self.conversation,
            ),
        )
        self.assertEqual(step1.response_language, "kn-IN")
        self.assertNotIn("upi", (get_active_draft(self.arjun.customer_key, str(self.conversation))["subject"]).casefold())

        step2 = orchestrator.process_turn(self.arjun, _turn("UPI issue.", self.conversation))
        self.assertEqual(step2.response_language, "kn-IN")

        step3 = orchestrator.process_turn(self.arjun, _turn("High priority ಅಂತ mark ಮಾಡು.", self.conversation))
        self.assertIsNotNone(step3.pending_action)
        proposed_id = step3.pending_action.confirmation_id

        # Step 4-6: Topic switch ("What is FD?") answers banking question while leaving proposal intact
        fd_res = orchestrator.process_turn(self.arjun, _turn("What is FD?", self.conversation))
        self.assertIsNone(fd_res.pending_action)
        self.assertIn("Fixed Deposit", fd_res.assistant_text)
        intact = get_active_draft(self.arjun.customer_key, str(self.conversation))
        self.assertEqual(intact["status"], "proposed")
        self.assertEqual(intact["confirmation_id"], str(proposed_id))
        self.assertEqual(intact["amount"], 10500.0)

        # Step 7-8: Resume preserves exact proposal
        resumed = orchestrator.process_turn(self.arjun, _turn("Continue my ticket.", self.conversation))
        self.assertIsNotNone(resumed.pending_action)
        self.assertEqual(resumed.pending_action.confirmation_id, proposed_id)
        self.assertEqual(resumed.pending_action.action.category, "transaction")
        self.assertEqual(resumed.pending_action.action.priority, "HIGH")
        self.assertEqual(resumed.pending_action.action.amount, 10500.0)
        self.assertEqual(len(self._new_tickets()), 0)

        # Step 9-10: Confirm once -> 1 ticket submitted; "can't see details" shows ref; duplicate confirm blocked
        conf_res = orchestrator.process_turn(self.arjun, _turn("Yes, confirm.", self.conversation))
        created = self._new_tickets()
        self.assertEqual(len(created), 1)
        ticket_ref = created[0]["ticket_ref"]
        self.assertIn(ticket_ref, conf_res.assistant_text)

        cant_see = orchestrator.process_turn(
            self.arjun, _turn("I confirmed, why can't I see my ticket details?", self.conversation)
        )
        self.assertIn(ticket_ref, cant_see.assistant_text)

        dup = orchestrator.process_turn(self.arjun, _turn("Yes, confirm.", self.conversation))
        self.assertIn(ticket_ref, dup.assistant_text)
        self.assertEqual(len(self._new_tickets()), 1)

    def test_10_cross_customer_isolation_for_drafts_confirmations_and_tickets(self):
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 6))
        proposed = orchestrator.process_turn(
            self.arjun,
            _turn("My ₹10,500 UPI payment failed and money was deducted. High priority.", self.conversation),
        )
        self.assertIsNotNone(proposed.pending_action)
        arjun_conf_id = proposed.pending_action.confirmation_id
        arjun_turn_id = proposed.pending_action.original_turn_id

        with self.assertRaises(PendingActionNotFound):
            confirm_pending_action(
                self.priya,
                arjun_conf_id,
                ConfirmationRequest(
                    confirmed=True,
                    confirmation_method="button",
                    conversation_id=self.priya_conversation,
                    original_turn_id=arjun_turn_id,
                    action_type="create_support_ticket",
                ),
            )
        self.assertEqual(len(self._new_tickets(self.arjun)), 0)
        self.assertEqual(len(self._new_tickets(self.priya)), 0)
        self.assertIsNone(get_active_draft(self.priya.customer_key, str(self.priya_conversation)))

        priya_resume = orchestrator.process_turn(self.priya, _turn("Continue my ticket.", self.priya_conversation))
        self.assertIsNone(priya_resume.pending_action)
        self.assertEqual(len(self._new_tickets(self.arjun)), 0)

    def test_11_english_hindi_and_code_mixed_language_preservation(self):
        # English workflow
        en_conv = create_conversation(self.arjun)["conversation_id"]
        orch = AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text="Mock")] * 10))
        e1 = orch.process_turn(self.arjun, _turn("I sent 10,500 via UPI to a merchant and it deducted without delivery.", en_conv))
        self.assertEqual(e1.response_language, "en-IN")
        e2 = orch.process_turn(self.arjun, _turn("High priority", en_conv))
        self.assertIsNotNone(e2.pending_action)
        e3 = orch.process_turn(self.arjun, _turn("Yes, confirm.", en_conv))
        created_en = self._new_tickets()
        self.assertEqual(len(created_en), 1)
        self.assertIn(created_en[0]["ticket_ref"], e3.assistant_text)

        # Hindi / Hinglish workflow
        hi_conv = create_conversation(self.arjun)["conversation_id"]
        h1 = orch.process_turn(
            self.arjun,
            _turn("मेरा 10,500 friend को भेजा था, पर उसे receive नहीं हुआ। Please ticket raise करो।", hi_conv),
        )
        self.assertEqual(h1.response_language, "hi-IN")
        self.assertTrue(h1.is_code_mixed)
        h2 = orch.process_turn(self.arjun, _turn("UPI issue.", hi_conv))
        self.assertEqual(h2.response_language, "hi-IN")
        h3 = orch.process_turn(self.arjun, _turn("High priority mark कर दो।", hi_conv))
        self.assertIsNotNone(h3.pending_action)
        h4 = orch.process_turn(self.arjun, _turn("Haan, submit kar do.", hi_conv))
        self.assertEqual(len(self._new_tickets()), 2)

        # Code-mixed Kannada-English does not use stiff literary phrasing and preserves language on short English slot replies
        kn_conv = create_conversation(self.arjun)["conversation_id"]
        k1 = orch.process_turn(
            self.arjun,
            _turn("ನಾನು friend ಗೆ 10,500 amount ಹಾಕ್ದೆ, receive ಆಗಿಲ್ಲ. Ticket raise ಮಾಡು.", kn_conv),
        )
        self.assertEqual(k1.response_language, "kn-IN")
        self.assertTrue(k1.is_code_mixed)
        self.assertNotIn("ದೃಢೀಕರಣವಿಲ್ಲದೆ", k1.assistant_text)
        k2 = orch.process_turn(self.arjun, _turn("Amount 10,500.", kn_conv))
        self.assertEqual(k2.response_language, "kn-IN")
        self.assertTrue(k2.is_code_mixed)

    def test_12_frontend_conversation_syncs_voice_or_text_confirmation_outcome(self):
        conf_id = str(uuid4())
        turn_id = str(uuid4())
        conv_id = str(uuid4())
        ticket_ref = "VS-0123456789ABCDEF0123456789ABCDEF"
        proposal_msg = {
            "id": "assistant-prop",
            "role": "assistant",
            "text": "Review details",
            "conversation_id": conv_id,
            "pending_action": {
                "confirmation_id": conf_id,
                "conversation_id": conv_id,
                "original_turn_id": turn_id,
                "summary": "Create ticket",
                "action": {
                    "action_type": "create_support_ticket",
                    "category": "transaction",
                    "priority": "HIGH",
                    "subject": "UPI payment debited",
                    "description": "Original complaint: ...",
                    "language": "kn-IN",
                    "amount": 10500.0,
                },
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            },
        }
        mapped = messages_from_turn_response(
            {
                "turn_id": str(uuid4()),
                "assistant_turn_id": str(uuid4()),
                "conversation_id": conv_id,
                "assistant_text": f"Submitted {ticket_ref}",
                "response_language": "kn-IN",
                "tool_results": [
                    {
                        "tool_name": "confirm_pending_action",
                        "status": "succeeded",
                        "data": {
                            "confirmation_id": conf_id,
                            "ticket_ref": ticket_ref,
                            "ticket_status": "OPEN",
                        },
                    }
                ],
            },
            input_text="Yes, confirm.",
        )
        state = {
            "conversation_id": conv_id,
            "audio_cache": {},
            "audio_playback_visible": {},
            "support_action_outcomes": {},
        }
        st = _DummyStreamlit()
        render_messages(st, [proposal_msg, *mapped], state, api=object())
        self.assertEqual(state["support_action_outcomes"][f"create:{conf_id}"]["status"], "executed")
        confirm_buttons = [lbl for lbl, _ in st.buttons if "Confirm & Submit" in lbl]
        self.assertEqual(confirm_buttons, [])
        self.assertTrue(any(ticket_ref in s for s in st.successes))


if __name__ == "__main__":
    unittest.main()
