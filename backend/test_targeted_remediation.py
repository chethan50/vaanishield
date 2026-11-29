"""Targeted Remediation Tests: Multi-Intent Orchestration, Card Mapping & Synthetic Demo Card.

Strictly offline: uses disposable SQLite databases and mocked LLM providers.
Never modifies data/vaanishield.db or makes live external API calls.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest
from services import (
    banking_service,
    card_workflows,
    database,
    support_draft_service,
)
from services.assistant_service import (
    AssistantOrchestrator,
    _is_multi_tx_risk_query,
    _required_tools_for_question,
)
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.principal import CustomerPrincipal
from services.seed_data import seed_database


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
    model_name = "mock-remediation"

    def __init__(self, final_text: str = "Verified response."):
        self.final_text = final_text
        self.calls = []

    def generate(self, messages, tools=(), **kwargs):
        self.calls.append({"messages": messages, "tools": [t.name for t in tools], "kwargs": kwargs})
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


def _turn(orch: AssistantOrchestrator, principal: CustomerPrincipal, text: str, conversation_id=None):
    req = AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language="en-IN",
    )
    return orch.process_turn(principal, req)


class TargetedRemediationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "remediation-test.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.env_patch = patch.dict(
            os.environ,
            {
                "VAANISHIELD_DEMO_SESSION_SECRET": "remediation-secret-key-at-least-32-bytes",
                "VAANISHIELD_DEMO_COOKIE_SECURE": "false",
                "VAANISHIELD_ENABLE_DEMO_SESSION": "true",
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        database.initialize_database()
        seed_database()

        self.arjun = _principal("demo-arjun")
        self.priya = _principal("demo-priya")
        self.arjun_id = banking_service.get_customer_profile_by_key("demo-arjun")["customer_id"]
        self.priya_id = banking_service.get_customer_profile_by_key("demo-priya")["customer_id"]
        self.orch = AssistantOrchestrator(llm_provider=ScriptedToolLLM())

    def _support_case_count(self) -> int:
        conn = database.get_connection()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM support_cases").fetchone()[0])
        finally:
            conn.close()

    def _incident_count(self) -> int:
        conn = database.get_connection()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM card_incidents").fetchone()[0])
        finally:
            conn.close()

    # =========================================================================
    # ISSUE 1: MULTI-INTENT ORCHESTRATION & ALL 8 REGRESSION CASES
    # =========================================================================

    def test_case1_last_five_transactions_and_suspicious_check_returns_both_clean_and_flagged(self):
        # 1a. Seeded Arjun history: must return all 5 transactions + risk assessment across all 5
        #     (including the genuine first_seen_merchant indicator on the 5th transaction Swiggy) + disclaimer.
        cases_before = self._support_case_count()
        incidents_before = self._incident_count()
        prompt = "Show my last five transactions and check whether any of them look suspicious. Explain why you flagged them."
        self.assertTrue(_is_multi_tx_risk_query(prompt))

        res = _turn(self.orch, self.arjun, prompt)
        text = res.assistant_text
        txs = banking_service.get_recent_transactions(self.arjun_id, limit=5)
        self.assertEqual(len(txs), 5)

        # Must display all 5 retrieved transactions
        self.assertIn("Recent transactions:", text)
        for tx in txs:
            self.assertIn(tx["merchant"], text)
            self.assertIn(f"₹{float(tx['amount']):,.2f}", text)

        # Must also display the risk assessment across all 5 displayed transactions + disclaimer
        self.assertIn("Transaction risk assessment:", text)
        self.assertIn("all 5 displayed transaction(s)", text)
        self.assertIn("Overall highest risk level:", text)
        self.assertIn("Highest rule score:", text)
        self.assertIn("Flagged transactions (1 of 5):", text)
        self.assertIn("Swiggy", text)
        self.assertIn("Flag `first_seen_merchant`", text)
        self.assertIn("does not prove that a transaction is legitimate", text)

        # Must never create support tickets, incidents, or pending actions
        self.assertIsNone(res.pending_action)
        self.assertEqual(self._support_case_count(), cases_before)
        self.assertEqual(self._incident_count(), incidents_before)

        # 1b. Insert an obviously anomalous high-amount late-night transaction at an unseen merchant
        #     among the last 5 transactions -> MUST flag that exact transaction and explain why!
        conn = database.get_connection()
        try:
            acct_id = conn.execute(
                "SELECT account_id FROM accounts WHERE customer_id = ? LIMIT 1",
                (self.arjun_id,),
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO transactions(account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description)
                VALUES (?, 'DEBIT', 49500.0, 'Unknown Offshore Wire', 'TRANSFER', 'SUCCESS', 'VS-TXN-ANOM-001', '2026-11-01 02:15:00', 'Unusual midnight transfer')
                """,
                (acct_id,),
            )
            conn.commit()
        finally:
            conn.close()

        res_flagged = _turn(self.orch, self.arjun, "Show my last five transactions and check whether any look suspicious.")
        ftext = res_flagged.assistant_text
        self.assertIn("Unknown Offshore Wire", ftext)
        self.assertIn("₹49,500.00", ftext)
        self.assertIn("Flagged transactions (", ftext)
        self.assertIn("Flag `", ftext)
        self.assertIn("does not prove that a transaction is legitimate", ftext)
        self.assertIsNone(res_flagged.pending_action)
        self.assertEqual(self._support_case_count(), cases_before)

        # 1c. Clean 5-transaction window (all repeat normal daytime merchants) ->
        #     must explicitly state no suspicious indicators were flagged + disclaimer.
        conn = database.get_connection()
        try:
            for idx in range(1, 6):
                conn.execute(
                    """
                    INSERT INTO transactions(account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description)
                    VALUES (?, 'DEBIT', 1200.0, 'DMart', 'GROCERIES', 'SUCCESS', ?, ?, 'Routine grocery shopping')
                    """,
                    (acct_id, f"VS-TXN-CLEAN-00{idx}", f"2026-11-0{idx + 1} 11:30:00"),
                )
            conn.commit()
        finally:
            conn.close()

        res_clean = _turn(self.orch, self.arjun, prompt)
        ctext = res_clean.assistant_text
        self.assertIn("Recent transactions:", ctext)
        self.assertIn("DMart", ctext)
        self.assertIn("Transaction risk assessment:", ctext)
        self.assertIn("No suspicious indicators were flagged across any of the 5 displayed transaction(s)", ctext)
        self.assertIn("does not prove that a transaction is legitimate", ctext)
        self.assertIsNone(res_clean.pending_action)
        self.assertEqual(self._support_case_count(), cases_before)

    def test_case2_balance_and_monthly_spending_returns_both(self):
        res = _turn(self.orch, self.arjun, "Show my balance and monthly spending.")
        text = res.assistant_text
        self.assertIn("Account balance:", text)
        self.assertIn("₹", text)
        self.assertTrue("Spending summary:" in text or "Monthly transactions:" in text)
        self.assertIsNone(res.pending_action)

    def test_case3_recent_upi_transactions_suspicious_activity_read_only(self):
        cases_before = self._support_case_count()
        res = _turn(self.orch, self.arjun, "Check my recent UPI transactions for suspicious activity.")
        self.assertIsNone(res.pending_action)
        self.assertEqual(self._support_case_count(), cases_before)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(res.conversation_id)))
        self.assertTrue(
            "UPI" in res.assistant_text or "suspicious" in res.assistant_text.lower()
        )

    def test_case4_suspicious_call_routes_to_scam_not_banking_or_ticket(self):
        cases_before = self._support_case_count()
        res = _turn(self.orch, self.arjun, "I received a suspicious call. Help me assess it.")
        self.assertIsNone(res.pending_action)
        self.assertEqual(self._support_case_count(), cases_before)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(res.conversation_id)))
        self.assertTrue(
            res.scam_assessment is not None
            or "suspicious" in res.assistant_text.lower()
            or "share" in res.assistant_text.lower()
        )

    def test_case5_and_case6_upi_failed_advice_and_last_upi_never_create_tickets(self):
        cases_before = self._support_case_count()

        res_failed = _turn(self.orch, self.arjun, "My UPI payment failed. What should I do?")
        self.assertIn("No support ticket has been created", res_failed.assistant_text)
        self.assertIsNone(res_failed.pending_action)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(res_failed.conversation_id)))

        res_last = _turn(self.orch, self.arjun, "What was my last UPI transaction?")
        self.assertIn("No UPI transactions", res_last.assistant_text)
        self.assertIsNone(res_last.pending_action)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(res_last.conversation_id)))
        self.assertEqual(self._support_case_count(), cases_before)

    def test_case7_last_five_transactions_after_scam_conversation_not_contaminated(self):
        t1 = _turn(
            self.orch,
            self.arjun,
            "Is this a scam: Urgent KYC blocked, share your OTP at http://fake-bank-verify.example immediately.",
        )
        conv_id = t1.conversation_id
        self.assertIsNotNone(t1.scam_assessment)

        t2 = _turn(self.orch, self.arjun, "Show my last five transactions.", conversation_id=conv_id)
        self.assertIsNone(t2.scam_assessment)
        self.assertIsNone(t2.pending_action)
        self.assertIn("Recent transactions", t2.assistant_text)
        txs = banking_service.get_recent_transactions(self.arjun_id, limit=5)
        for tx in txs:
            self.assertIn(tx["merchant"], t2.assistant_text)

    def test_case8_multi_intent_with_one_empty_operation_returns_partial_results_cleanly(self):
        # Arjun has balance (1 SAVINGS account) but 0 UPI transactions -> balance succeeds, UPI & risk explain no data
        res = _turn(
            self.orch,
            self.arjun,
            "Show my balance and check my recent UPI transactions for suspicious activity.",
        )
        text = res.assistant_text
        self.assertIn("Account balance:", text)
        self.assertIn("₹", text)
        self.assertIn("No records were found.", text)
        self.assertIn("No matching transactions were retrieved", text)
        self.assertIsNone(res.pending_action)

    # =========================================================================
    # ISSUE 3: CARD-TYPE MAPPING FIX & CONTROLLED SYNTHETIC ACTIVE DEMO CARD
    # =========================================================================

    def test_card_type_resolution_selects_debit_from_action_clause_not_credit(self):
        # Exact reproduction of manual test prompt that previously targeted CREDIT 5678 instead of DEBIT 1234!
        prompt = "Show my debit and credit card status. My debit card is lost, so help me block it."
        self.assertEqual(card_workflows.resolve_requested_card_type(prompt), "DEBIT")

        # Ambiguous inside action clause must return None (prompt for disambiguation, never silently pick CREDIT)
        self.assertIsNone(card_workflows.resolve_requested_card_type("My debit and credit cards are both lost."))
        self.assertEqual(card_workflows.resolve_requested_card_type("My credit card is lost."), "CREDIT")

        # End-to-end turn: must target DEBIT card ending 1234 (NOT CREDIT 5678!) AND include status summary
        res = _turn(self.orch, self.arjun, prompt)
        self.assertIsNotNone(res.pending_action)
        cards_by_type = {c["card_type"]: c for c in banking_service.get_card_details(self.arjun_id)}
        self.assertEqual(res.pending_action.action.card_ref, cards_by_type["DEBIT"]["card_ref"])
        self.assertIn("1234", res.assistant_text)
        self.assertIn("Current card status:", res.assistant_text)

    def test_ensure_demo_active_card_provisions_once_when_all_blocked_and_is_owner_scoped(self):
        # Simulate user workspace DB state where both Arjun cards (1234 and 5678) are BLOCKED
        conn = database.get_connection()
        try:
            conn.execute("UPDATE cards SET status = 'BLOCKED' WHERE account_id IN (SELECT account_id FROM accounts WHERE customer_id = ?)", (self.arjun_id,))
            conn.commit()
        finally:
            conn.close()

        before_cards = banking_service.get_card_details(self.arjun_id)
        self.assertEqual(len(before_cards), 2)
        self.assertTrue(all(c["status"] == "BLOCKED" for c in before_cards))

        # Run controlled initialization twice -> must add EXACTLY ONE synthetic ACTIVE DEBIT card (4321) idempotently!
        database.initialize_database()
        database.initialize_database()

        after_cards = banking_service.get_card_details(self.arjun_id)
        self.assertEqual(len(after_cards), 3)
        by_last4 = {c["last_four"]: c for c in after_cards}
        self.assertEqual(by_last4["1234"]["status"], "BLOCKED")
        self.assertEqual(by_last4["5678"]["status"], "BLOCKED")
        self.assertEqual(by_last4["4321"]["status"], "ACTIVE")
        self.assertEqual(by_last4["4321"]["card_type"], "DEBIT")
        self.assertEqual(by_last4["4321"]["expiry_date"], "09/30")
        self.assertRegex(by_last4["4321"]["card_ref"], r"^VSC-[A-F0-9]{24}$")

        # Unrelated customer (Priya) cannot see Arjun's new synthetic card
        priya_cards = banking_service.get_card_details(self.priya_id)
        self.assertNotIn("4321", [c["last_four"] for c in priya_cards])
        self.assertNotIn(by_last4["4321"]["card_ref"], [c["card_ref"] for c in priya_cards])

        # Assistant card listing displays the new ACTIVE card cleanly
        res_cards = _turn(self.orch, self.arjun, "Show my card details.")
        self.assertIn("Last four digits: 4321", res_cards.assistant_text)
        self.assertIn("Status: ACTIVE", res_cards.assistant_text)

        # Old blocked-card workflow context does NOT automatically block the new ACTIVE card!
        conv_old = uuid4()
        from services import conversation_service
        conv = conversation_service.create_conversation(self.arjun)
        card_workflows.workflow_context(
            self.arjun,
            conv["conversation_id"],
            value={"intent": "INCIDENT", "reason": "LOST", "card_ref": by_last4["5678"]["card_ref"], "stage": "INCIDENT_CONFIRMATION"},
        )
        _turn(self.orch, self.arjun, "Show my card details.", conversation_id=conv["conversation_id"])
        refreshed = {c["last_four"]: c for c in banking_service.get_card_details(self.arjun_id)}
        self.assertEqual(refreshed["4321"]["status"], "ACTIVE")


if __name__ == "__main__":
    unittest.main()
