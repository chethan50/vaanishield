"""Phase 0.5: Conversation Correctness, Intent Routing & Live Market Data Tests.

Strictly offline: uses disposable SQLite databases, mocked LLM providers, and
mocked market-data providers. Never touches data/vaanishield.db or makes live
external network calls.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from services import (
    agent_tools,
    banking_service,
    card_workflows,
    conversation_service,
    database,
    pending_action_service,
    support_draft_service,
)
from services.assistant_service import (
    AssistantOrchestrator,
    AssistantServiceError,
    _required_tools_for_question,
)
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.market_data.ipo_service import filter_and_classify_ipos, today_ist
from services.market_data.market_data_cache import MarketDataCache
from services.market_data.market_data_models import (
    IPOQueryFilters,
    IPORecord,
    IST,
    MarketDataInvalidResponseError,
    MarketDataUnavailableError,
    ProviderFetchResult,
)
from services.market_data.market_data_provider import MarketDataProvider, NSEPublicIPOProvider
from services.market_data.market_data_service import MarketDataService, format_ipo_response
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


class ScriptedToolLLMProvider:
    """Offline deterministic LLM stub that issues tool calls when tools are offered."""

    provider_name = "mock-llm"
    model_name = "mock-phase05"

    def __init__(self, *, final_text: str = "Here is the information from your verified records.", custom_fn=None):
        self.final_text = final_text
        self.custom_fn = custom_fn
        self.calls = []

    def generate(self, messages, tools=(), **kwargs):
        self.calls.append({"messages": messages, "tools": [t.name for t in tools], "kwargs": kwargs})
        if self.custom_fn is not None:
            return self.custom_fn(messages, tools, **kwargs)
        # If no tool results exist yet and tools are offered, invoke each required tool once.
        already_called = {m.tool_name for m in messages if m.role == "tool" and m.tool_name}
        required = set(kwargs.get("required_tools") or ())
        to_call = [t for t in tools if (not required or t.name in required) and t.name not in already_called]
        if to_call and not already_called:
            tool_calls = tuple(
                LLMToolCall(call_id=f"call_{idx}_{t.name}", name=t.name, arguments={})
                for idx, t in enumerate(to_call, start=1)
            )
            return LLMResponse(text="", tool_calls=tool_calls)
        return LLMResponse(text=self.final_text, tool_calls=())


class FakeMarketDataProvider(MarketDataProvider):
    provider_name = "Mock Exchange Feed"

    def __init__(self, records=None, *, error=None, fetched_at=None):
        self.records = list(records or [])
        self.error = error
        self.fetched_at = fetched_at
        self.call_count = 0

    def is_configured(self) -> bool:
        return True

    def fetch_ipos(self, *, timeout_seconds: float = 8.0) -> ProviderFetchResult:
        self.call_count += 1
        if self.error is not None:
            raise self.error
        ts = self.fetched_at or datetime(2026, 11, 27, 10, 0, tzinfo=IST)
        return ProviderFetchResult(
            provider_name=self.provider_name,
            official_source_url="https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            provider_timestamp=ts,
            retrieved_at=ts,
            records=list(self.records),
        )


def _turn(
    orchestrator: AssistantOrchestrator,
    principal: CustomerPrincipal,
    text: str,
    conversation_id=None,
):
    req = AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language="en-IN",
    )
    return orchestrator.process_turn(principal, req)


def _sample_ipo_records(today: date) -> list[IPORecord]:
    yesterday = today - timedelta(days=1)
    two_days_ago = today - timedelta(days=2)
    five_days_ago = today - timedelta(days=5)
    tomorrow = today + timedelta(days=1)
    next_week = today + timedelta(days=7)
    now_utc = datetime(today.year, today.month, today.day, 4, 30, tzinfo=timezone.utc)
    return [
        IPORecord(
            company_name="NovaGrid Power Ltd",
            symbol="NOVAGRID",
            segment="MAINBOARD",
            exchange="NSE/BSE",
            open_date=five_days_ago,
            close_date=two_days_ago,
            listing_date=today,
            price_band="₹420.00 - ₹445.00",
            issue_price="₹445.00",
            listing_price="₹512.50",
            provider_name="Mock Exchange Feed",
            retrieved_at=now_utc,
        ),
        IPORecord(
            company_name="Deccan Precision SME Ltd",
            symbol="DECCANPREC",
            segment="SME",
            exchange="NSE",
            open_date=five_days_ago,
            close_date=two_days_ago,
            listing_date=today,
            price_band="₹95.00 - ₹100.00",
            issue_price="₹100.00",
            listing_price=None,  # Missing listing price test case
            provider_name="Mock Exchange Feed",
            retrieved_at=now_utc,
        ),
        IPORecord(
            company_name="VayuTech Mobility Ltd",
            symbol="VAYUTECH",
            segment="MAINBOARD",
            exchange="BSE",
            open_date=today,  # Opens today, NOT listed today!
            close_date=today + timedelta(days=2),
            listing_date=next_week,
            price_band="₹210.00 - ₹225.00",
            provider_name="Mock Exchange Feed",
            retrieved_at=now_utc,
        ),
        IPORecord(
            company_name="Kaveri MedTech Ltd",
            symbol="KAVERIMED",
            segment="MAINBOARD",
            exchange="NSE",
            open_date=two_days_ago,
            close_date=today,  # Closes today
            listing_date=today + timedelta(days=4),
            price_band="₹300.00 - ₹320.00",
            provider_name="Mock Exchange Feed",
            retrieved_at=now_utc,
        ),
        IPORecord(
            company_name="Surya Semiconductors Ltd",
            symbol="SURYASEMI",
            segment="MAINBOARD",
            exchange="NSE/BSE",
            open_date=tomorrow,
            close_date=today + timedelta(days=3),
            listing_date=today + timedelta(days=8),
            price_band="₹500.00 - ₹525.00",
            provider_name="Mock Exchange Feed",
            retrieved_at=now_utc,
        ),
        IPORecord(
            company_name="Indus Logistics Ltd",
            symbol="INDUSLOG",
            segment="MAINBOARD",
            exchange="NSE",
            open_date=today - timedelta(days=10),
            close_date=today - timedelta(days=7),
            listing_date=yesterday,  # Recently listed
            price_band="₹150.00 - ₹160.00",
            issue_price="₹160.00",
            listing_price="₹178.00",
            provider_name="Mock Exchange Feed",
            retrieved_at=now_utc,
        ),
    ]


class Phase05CorrectnessAndMarketDataTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "phase05-test.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.env_patch = patch.dict(
            os.environ,
            {
                "VAANISHIELD_DEMO_SESSION_SECRET": "phase05-test-secret-at-least-32-bytes-long",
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

    def _make_orchestrator(self, *, use_llm: bool = True, custom_fn=None) -> AssistantOrchestrator:
        if use_llm:
            return AssistantOrchestrator(llm_provider=ScriptedToolLLMProvider(custom_fn=custom_fn))
        orch = AssistantOrchestrator(llm_provider=ScriptedToolLLMProvider())
        orch.llm_provider = None
        orch._llm_provider_error = None
        return orch

    def _insert_upi_transaction(self, customer_id: int, *, amount: float, merchant: str, tx_date: str, status: str = "SUCCESS"):
        conn = database.get_connection()
        try:
            acct = conn.execute(
                "SELECT account_id FROM accounts WHERE customer_id = ? ORDER BY account_id ASC LIMIT 1",
                (customer_id,),
            ).fetchone()
            cur = conn.execute(
                """
                INSERT INTO transactions(account_id, transaction_type, amount, category, merchant, description, transaction_date, status)
                VALUES (?, 'DEBIT', ?, 'UPI Transfer', ?, ?, ?, ?)
                """,
                (acct["account_id"], amount, merchant, f"UPI payment to {merchant}", tx_date, status),
            )
            tx_id = cur.lastrowid
            conn.execute(
                """
                INSERT INTO transaction_payment_metadata(
                    transaction_id, payment_method, is_synthetic, synthetic_scenario,
                    synthetic_network_ref, synthetic_beneficiary, metadata_source, created_at
                )
                VALUES (?, 'UPI', 1, 'PHASE05_TEST', 'UPI-REF-TEST', ?, 'TEST', ?)
                """,
                (tx_id, merchant, tx_date),
            )
            conn.commit()
            return tx_id
        finally:
            conn.close()

    # =========================================================================
    # 1. ACCOUNT RETRIEVAL TESTS (Issue A)
    # =========================================================================

    def test_account_count_zero_singular_and_multiple_and_filters(self):
        # 1a. Multiple accounts (seeded Arjun has 2: SAVINGS + CURRENT or SALARY)
        arjun_accounts = banking_service.get_account_balance(self.arjun_id)
        self.assertGreaterEqual(len(arjun_accounts), 1)
        conn = database.get_connection()
        try:
            # Seeded Arjun already has 1 ACTIVE SAVINGS account; update its number/balance cleanly
            # and add a 2nd FROZEN CURRENT account so all count & filter paths are verified.
            conn.execute(
                "UPDATE accounts SET account_number = '999900001111', account_type = 'SAVINGS', balance = 85000.0, status = 'ACTIVE' WHERE customer_id = ?",
                (self.arjun_id,),
            )
            conn.execute(
                "INSERT INTO accounts(customer_id, account_number, account_type, balance, status) VALUES (?, '999900002222', 'CURRENT', 40000.0, 'FROZEN')",
                (self.arjun_id,),
            )
            # Seeded Priya has 1 account (singular check); make Rahul have 0 accounts in this disposable DB
            conn.commit()
            rahul_row = conn.execute("SELECT customer_id FROM customers WHERE customer_key = 'demo-rahul'").fetchone()
            if rahul_row:
                rahul_id = rahul_row["customer_id"]
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("DELETE FROM accounts WHERE customer_id = ?", (rahul_id,))
                conn.commit()
                conn.execute("PRAGMA foreign_keys = ON")
        finally:
            conn.close()

        for use_llm in (True, False):
            orch = self._make_orchestrator(use_llm=use_llm)

            # Multiple accounts count
            res_multi = _turn(orch, self.arjun, "How many bank accounts do I have?")
            self.assertIn("2 bank accounts", res_multi.assistant_text)
            self.assertIn("one savings account", res_multi.assistant_text.lower())
            self.assertIn("one current account", res_multi.assistant_text.lower())
            self.assertIn("••••1111", res_multi.assistant_text)
            self.assertIn("••••2222", res_multi.assistant_text)
            self.assertNotIn("999900001111", res_multi.assistant_text)
            self.assertNotIn("don't have that information", res_multi.assistant_text.lower())

            # Show all accounts
            res_all = _turn(orch, self.arjun, "Show all my accounts.")
            self.assertIn("2 bank accounts", res_all.assistant_text)
            self.assertIn("85,000.00", res_all.assistant_text)
            self.assertIn("40,000.00", res_all.assistant_text)

            # Account-type filter
            res_sav = _turn(orch, self.arjun, "How many savings accounts do I have?")
            self.assertIn("1 bank account", res_sav.assistant_text)
            self.assertIn("••••1111", res_sav.assistant_text)
            self.assertNotIn("••••2222", res_sav.assistant_text)

            # Status filter
            res_frozen = _turn(orch, self.arjun, "Show my frozen accounts.")
            self.assertIn("1 frozen bank account", res_frozen.assistant_text.lower())
            self.assertIn("••••2222", res_frozen.assistant_text)
            self.assertNotIn("••••1111", res_frozen.assistant_text)

            # Singular (1 account: seeded Priya)
            res_single = _turn(orch, self.priya, "How many bank accounts do I have?")
            self.assertIn("1 bank account:", res_single.assistant_text)

            # Zero accounts (Rahul in disposable DB)
            rahul_p = _principal("demo-rahul")
            res_zero = _turn(orch, rahul_p, "How many bank accounts do I have?")
            self.assertIn("0 bank accounts", res_zero.assistant_text)

            # Ownership isolation: Arjun does not see Priya's account, Priya does not see Arjun's
            self.assertNotIn("••••1111", res_single.assistant_text)
            self.assertNotIn("••••2222", res_single.assistant_text)

    def test_account_count_reports_honest_db_failure(self):
        orch = self._make_orchestrator(use_llm=True)
        with patch.object(agent_tools, "get_account_balance", side_effect=sqlite3.OperationalError("db locked")), \
             patch.object(banking_service, "get_account_balance", side_effect=sqlite3.OperationalError("db locked")):
            with self.assertRaises(AssistantServiceError) as ctx:
                _turn(orch, self.arjun, "How many bank accounts do I have?")
        self.assertIn("could not be verified", str(ctx.exception).lower())
        self.assertEqual(ctx.exception.code, "DATABASE_UNAVAILABLE")

    # =========================================================================
    # 2. INTENT ROUTING & READ-ONLY UPI RETRIEVAL TESTS (Issue B)
    # =========================================================================

    def test_last_upi_transaction_and_yesterday_upi_never_create_complaint(self):
        now_ist = datetime.now(IST)
        yesterday_str = (now_ist.date() - timedelta(days=1)).isoformat()
        self._insert_upi_transaction(
            self.arjun_id,
            amount=845.50,
            merchant="Swiggy Instamart",
            tx_date=f"{yesterday_str} 14:25:00",
            status="SUCCESS",
        )
        self._insert_upi_transaction(
            self.arjun_id,
            amount=1250.00,
            merchant="Metro Rail UPI",
            tx_date=now_ist.strftime("%Y-%m-%d %H:%M:%S"),
            status="SUCCESS",
        )

        for use_llm in (True, False):
            orch = self._make_orchestrator(use_llm=use_llm)

            # "What was my last UPI transaction?" -> read-only retrieval, NO ticket/deduction question!
            res_last = _turn(orch, self.arjun, "What was my last UPI transaction?")
            self.assertIn("Metro Rail UPI", res_last.assistant_text)
            self.assertIn("1,250.00", res_last.assistant_text)
            self.assertIn("UPI", res_last.assistant_text)
            self.assertNotIn("Is the amount deducted", res_last.assistant_text)
            self.assertIsNone(res_last.pending_action)
            self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(res_last.conversation_id)))

            # "Show my UPI payments yesterday." -> date-filtered UPI retrieval
            res_yest = _turn(orch, self.arjun, "Show my UPI payments yesterday.")
            self.assertIn("Swiggy Instamart", res_yest.assistant_text)
            self.assertIn("845.50", res_yest.assistant_text)
            self.assertNotIn("Metro Rail UPI", res_yest.assistant_text)
            self.assertIsNone(res_yest.pending_action)

        # Customer with NO UPI transactions -> honest empty response, zero ticket
        orch_empty = self._make_orchestrator(use_llm=True)
        res_priya = _turn(orch_empty, self.priya, "What was my last UPI transaction?")
        self.assertIn("No UPI transactions", res_priya.assistant_text)
        self.assertIsNone(res_priya.pending_action)
        self.assertIsNone(support_draft_service.get_active_draft("demo-priya", str(res_priya.conversation_id)))

    def test_bare_upi_failure_clarifies_without_ticket_while_explicit_complaint_starts_workflow(self):
        for use_llm in (True, False):
            orch = self._make_orchestrator(use_llm=use_llm)

            # Bare failure -> clarifies, asks details, creates ZERO draft / pending_action
            res_bare = _turn(orch, self.arjun, "My UPI payment failed.")
            self.assertIn("No support ticket has been created", res_bare.assistant_text)
            self.assertIsNone(res_bare.pending_action)
            self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(res_bare.conversation_id)))

            # New card application -> honest capability message, zero mutation
            res_new_card = _turn(orch, self.arjun, "I want to apply for a new card.")
            self.assertIn("not available", res_new_card.assistant_text.lower())
            self.assertIsNone(res_new_card.pending_action)

        # Explicit complaint intent -> enters support workflow safely (asks missing details, never auto-submits)
        orch_llm = self._make_orchestrator(use_llm=True)
        res_comp = _turn(orch_llm, self.arjun, "I want to raise a complaint about my failed UPI payment.")
        self.assertIsNone(res_comp.pending_action)  # Missing priority/details -> cannot auto-submit
        draft = support_draft_service.get_active_draft("demo-arjun", str(res_comp.conversation_id))
        self.assertIsNotNone(draft)
        self.assertEqual(draft["status"], "collecting")

    # =========================================================================
    # 3. CONVERSATION CONTEXT ISOLATION TESTS (Issue C)
    # =========================================================================

    def test_sequence_a_transactions_loans_cards_without_contamination(self):
        orch = self._make_orchestrator(use_llm=True)
        t1 = _turn(orch, self.arjun, "Show my recent transactions.")
        conv_id = t1.conversation_id
        self.assertIn("Recent transactions", t1.assistant_text)

        t2 = _turn(orch, self.arjun, "Show my loans.", conversation_id=conv_id)
        self.assertTrue("loan" in t2.assistant_text.lower())
        self.assertNotIn("Is the amount deducted", t2.assistant_text)

        t3 = _turn(orch, self.arjun, "Show my card details.", conversation_id=conv_id)
        self.assertIn("Last four digits:", t3.assistant_text)
        self.assertNotIn("loan", t3.assistant_text.lower())

    def test_sequence_b_complaint_pause_for_balance_then_resume(self):
        orch = self._make_orchestrator(use_llm=True)
        t1 = _turn(orch, self.arjun, "I want to raise a complaint about a failed UPI payment of ₹2500 that was deducted.")
        conv_id = t1.conversation_id
        self.assertIsNotNone(support_draft_service.get_active_draft("demo-arjun", str(conv_id)))

        # Unrelated question pauses complaint without destroying it or hijacking balance
        t2 = _turn(orch, self.arjun, "Actually, how many bank accounts do I have?", conversation_id=conv_id)
        self.assertIn("bank account", t2.assistant_text.lower())
        self.assertNotIn("high priority", t2.assistant_text.lower())
        self.assertIsNone(t2.pending_action)
        # Draft is still preserved (paused, not deleted)
        self.assertIsNotNone(support_draft_service.get_active_draft("demo-arjun", str(conv_id)))

        # Resume complaint cleanly
        t3 = _turn(orch, self.arjun, "Resume my support ticket and mark it high priority.", conversation_id=conv_id)
        self.assertIsNotNone(t3.pending_action)
        self.assertEqual(t3.pending_action.action.action_type, "create_support_ticket")

    def test_sequence_c_card_workflow_pause_and_return(self):
        orch = self._make_orchestrator(use_llm=True)
        t1 = _turn(orch, self.arjun, "My card is damaged and needs replacement.")
        conv_id = t1.conversation_id
        # Should ask which card (if multiple cards exist) or prepare workflow
        ctx_before = card_workflows.workflow_context(self.arjun, conv_id)
        self.assertTrue(bool(ctx_before))

        # Unrelated balance question MUST NOT be hijacked by card workflow!
        t2 = _turn(orch, self.arjun, "How many bank accounts do I have?", conversation_id=conv_id)
        self.assertIn("bank account", t2.assistant_text.lower())
        self.assertNotIn("Choose a card", t2.assistant_text)

        # Return to card workflow
        t3 = _turn(orch, self.arjun, "Replace my debit card.", conversation_id=conv_id)
        self.assertTrue(
            t3.pending_action is not None or "card" in t3.assistant_text.lower()
        )

    def test_sequence_d_completed_complaint_never_reactivates_on_upi_query(self):
        now_ist = datetime.now(IST)
        self._insert_upi_transaction(
            self.arjun_id,
            amount=500.0,
            merchant="Blue Tokai",
            tx_date=now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        )
        orch = self._make_orchestrator(use_llm=True)
        t1 = _turn(
            orch,
            self.arjun,
            "I want to raise a high priority complaint about a failed UPI payment of ₹500 that was deducted from my account.",
        )
        conv_id = t1.conversation_id
        self.assertIsNotNone(t1.pending_action)

        # Explicitly confirm and submit ticket
        confirm_req = ConfirmationRequest(
            confirmed=True,
            confirmation_method="button",
            conversation_id=t1.pending_action.conversation_id,
            original_turn_id=t1.pending_action.original_turn_id,
            action_type="create_support_ticket",
        )
        confirm_res = pending_action_service.confirm_pending_action(self.arjun, t1.pending_action.confirmation_id, confirm_req)
        self.assertEqual(confirm_res.status, "executed")
        self.assertRegex(confirm_res.action_result.data["ticket_ref"], r"^VS-[A-F0-9]{32}$")

        # Next turn: ask for last UPI transaction -> must retrieve UPI transaction, NEVER reactivate complaint!
        t2 = _turn(orch, self.arjun, "What was my last UPI transaction?", conversation_id=conv_id)
        self.assertIn("Blue Tokai", t2.assistant_text)
        self.assertIsNone(t2.pending_action)
        self.assertNotIn("Is the amount deducted", t2.assistant_text)

    def test_expired_draft_and_expired_card_context_do_not_hijack_and_isolation(self):
        orch = self._make_orchestrator(use_llm=True)
        # Create draft and age it past TTL (45 minutes ago)
        t1 = _turn(orch, self.arjun, "I want to raise a complaint about a failed UPI payment.")
        conv1 = t1.conversation_id
        old_ts = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE support_ticket_drafts SET updated_at = ? WHERE conversation_id = ?",
                (old_ts, str(conv1)),
            )
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(conv1)))

        # Create card workflow context and age it past 30-min TTL
        cards = banking_service.get_card_details(self.arjun_id)
        card_workflows.workflow_context(
            self.arjun, conv1, value={"intent": "REPLACEMENT", "reason": "DAMAGED", "card_ref": cards[0]["card_ref"], "stage": "CARD_SELECTION"}
        )
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE card_workflow_contexts SET updated_at = ? WHERE conversation_id = ?",
                (old_ts, str(conv1)),
            )
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(card_workflows.workflow_context(self.arjun, conv1), {})

        # Cross-conversation & cross-customer isolation
        t_open = _turn(orch, self.arjun, "I want to raise a complaint about a failed UPI payment.")
        conv_open = t_open.conversation_id
        self.assertIsNotNone(support_draft_service.get_active_draft("demo-arjun", str(conv_open)))

        # Different conversation for same user has no draft
        t_other_conv = _turn(orch, self.arjun, "How many bank accounts do I have?")
        self.assertNotEqual(t_other_conv.conversation_id, conv_open)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(t_other_conv.conversation_id)))

        # Different customer (Priya) is completely isolated
        t_priya = _turn(orch, self.priya, "How many bank accounts do I have?")
        self.assertIn("bank account", t_priya.assistant_text.lower())

        # Concurrent turns across two conversations
        def _run_balance(principal_obj):
            return _turn(orch, principal_obj, "How many bank accounts do I have?")

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_run_balance, self.arjun)
            f2 = pool.submit(_run_balance, self.priya)
            r1, r2 = f1.result(), f2.result()
        self.assertIn("bank account", r1.assistant_text.lower())
        self.assertIn("bank account", r2.assistant_text.lower())

    # =========================================================================
    # 4. SUPPORT TICKET SAFETY TESTS (Issue D)
    # =========================================================================

    def test_support_ticket_safety_unverified_ref_cancel_and_no_duplicate(self):
        orch = self._make_orchestrator(use_llm=True)

        # Unverified / fabricated TR- reference must be rejected cleanly
        fake_ref = "TR-" + ("A" * 48)
        t_fake = _turn(
            orch,
            self.arjun,
            f"Raise a high priority complaint about failed UPI payment {fake_ref} of ₹900 that was deducted.",
        )
        self.assertIsNone(t_fake.pending_action)
        self.assertIn("could not verify transaction reference", t_fake.assistant_text.lower())

        # Foreign customer's real TR- reference must also be rejected for Arjun
        priya_txs = banking_service.get_recent_transactions(self.priya_id, limit=1)
        if priya_txs and priya_txs[0].get("transaction_ref"):
            priya_ref = priya_txs[0]["transaction_ref"]
            t_foreign = _turn(
                orch,
                self.arjun,
                f"Raise a high priority complaint about failed UPI payment {priya_ref} of ₹900 that was deducted.",
            )
            self.assertIsNone(t_foreign.pending_action)
            self.assertIn("could not verify transaction reference", t_foreign.assistant_text.lower())

        # Read-only question must NEVER become a ticket description
        t_ro = _turn(orch, self.arjun, "What was my last UPI transaction?")
        self.assertIsNone(t_ro.pending_action)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(t_ro.conversation_id)))

        # Cancellation flow
        t_start = _turn(
            orch,
            self.arjun,
            "Raise a high priority complaint about a failed UPI payment of ₹1200 that was deducted.",
        )
        conv_cancel = t_start.conversation_id
        self.assertIsNotNone(t_start.pending_action)
        t_cancel = _turn(orch, self.arjun, "Cancel this ticket draft.", conversation_id=conv_cancel)
        self.assertIn("cancelled", t_cancel.assistant_text.lower())
        self.assertIsNone(t_cancel.pending_action)
        self.assertIsNone(support_draft_service.get_active_draft("demo-arjun", str(conv_cancel)))

        # Successful submission + duplicate submission prevention
        t_sub = _turn(
            orch,
            self.arjun,
            "Raise a high priority complaint about a failed UPI payment of ₹1500 that was deducted from my account.",
        )
        conv_sub = t_sub.conversation_id
        self.assertIsNotNone(t_sub.pending_action)
        conf_id = t_sub.pending_action.confirmation_id
        confirm_req = ConfirmationRequest(
            confirmed=True,
            confirmation_method="button",
            conversation_id=t_sub.pending_action.conversation_id,
            original_turn_id=t_sub.pending_action.original_turn_id,
            action_type="create_support_ticket",
        )
        created = pending_action_service.confirm_pending_action(self.arjun, conf_id, confirm_req)
        self.assertEqual(created.status, "executed")
        created_ref = created.action_result.data["ticket_ref"]
        self.assertRegex(created_ref, r"^VS-[A-F0-9]{32}$")

        # Saying "confirm" again in same conversation must NOT create a second ticket
        t_dup = _turn(orch, self.arjun, "confirm", conversation_id=conv_sub)
        self.assertIn(created_ref, t_dup.assistant_text)
        self.assertIn("already created", t_dup.assistant_text.lower())
        self.assertIsNone(t_dup.pending_action)

    # =========================================================================
    # 5. CARD FORMATTING TESTS (Issue E)
    # =========================================================================

    def test_card_details_formatting_groups_attributes_cleanly_in_llm_and_fallback(self):
        fake_cards = [
            {
                "card_ref": "VSC-000000000000000000000001",
                "card_type": "DEBIT",
                "card_network": "Visa",
                "last_four": "5678",
                "expiry_date": "08/28",
                "status": "BLOCKED",
            },
            {
                "card_ref": "VSC-000000000000000000000002",
                "card_type": "CREDIT",
                "card_network": "RuPay",
                "last_four": "1234",
                "expiry_date": "11/29",
                "credit_limit": 150000.0,
                "available_credit_limit": 120000.0,
                "outstanding_amount": 30000.0,
                "status": "ACTIVE",
            },
        ]

        with patch.object(agent_tools, "get_card_details", return_value=fake_cards), \
             patch.object(banking_service, "get_card_details", return_value=fake_cards):
            for use_llm in (True, False):
                orch = self._make_orchestrator(use_llm=use_llm)
                res = _turn(orch, self.arjun, "Show my card details.")
                text = res.assistant_text
                self.assertIn("**Debit card**", text)
                self.assertIn("**Credit card**", text)
                self.assertIn("Last four digits: 5678", text)
                self.assertIn("Last four digits: 1234", text)
                self.assertIn("BLOCKED (permanently blocked)", text)
                self.assertIn("Status: ACTIVE", text)
                # Ensure attributes are NOT mixed across cards
                debit_idx = text.index("**Debit card**")
                credit_idx = text.index("**Credit card**")
                debit_block = text[debit_idx:credit_idx]
                credit_block = text[credit_idx:]
                self.assertIn("Network: Visa", debit_block)
                self.assertIn("5678", debit_block)
                self.assertNotIn("RuPay", debit_block)
                self.assertNotIn("1234", debit_block)
                self.assertIn("Network: RuPay", credit_block)
                self.assertIn("1234", credit_block)
                self.assertNotIn("Visa", credit_block)
                self.assertNotIn("5678", credit_block)
                # Never expose CVV/PIN/full number
                self.assertNotIn("cvv", text.lower())
                self.assertNotIn("pin:", text.lower())

    # =========================================================================
    # 6. LIVE INDIAN IPO MARKET-DATA TESTS
    # =========================================================================

    def test_ipo_ist_timezone_boundary_and_strict_listing_date_classification(self):
        # 2026-11-26 20:00 UTC == 2026-11-27 01:30 IST -> IST date MUST be 2026-11-27!
        utc_night = datetime(2026, 11, 26, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(today_ist(utc_night), date(2026, 11, 27))

        target = date(2026, 11, 27)
        records = _sample_ipo_records(target)

        # listed_today MUST strictly use listing_date == target (NOT open_date == target!)
        listed = filter_and_classify_ipos(records, IPOQueryFilters(query_type="listed_today", target_date=target), as_of=target, freshness="LIVE")
        listed_names = [r.company_name for r in listed]
        self.assertEqual(set(listed_names), {"NovaGrid Power Ltd", "Deccan Precision SME Ltd"})
        self.assertNotIn("VayuTech Mobility Ltd", listed_names)  # open_date == today, NOT listing_date!

        # opening_today
        opening = filter_and_classify_ipos(records, IPOQueryFilters(query_type="opening_today", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual([r.company_name for r in opening], ["VayuTech Mobility Ltd"])

        # closing_today
        closing = filter_and_classify_ipos(records, IPOQueryFilters(query_type="closing_today", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual([r.company_name for r in closing], ["Kaveri MedTech Ltd"])

        # open (open_date <= today <= close_date)
        open_now = filter_and_classify_ipos(records, IPOQueryFilters(query_type="open", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual(
            {r.company_name for r in open_now},
            {"VayuTech Mobility Ltd", "Kaveri MedTech Ltd"},
        )

        # upcoming (open_date > today)
        upcoming = filter_and_classify_ipos(records, IPOQueryFilters(query_type="upcoming", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual([r.company_name for r in upcoming], ["Surya Semiconductors Ltd"])

        # recently_listed (listing_date <= today within recent window; excludes future listings)
        recent = filter_and_classify_ipos(records, IPOQueryFilters(query_type="recently_listed", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual(
            {r.company_name for r in recent},
            {"Indus Logistics Ltd", "NovaGrid Power Ltd", "Deccan Precision SME Ltd"},
        )
        self.assertNotIn("VayuTech Mobility Ltd", {r.company_name for r in recent})
        self.assertNotIn("Surya Semiconductors Ltd", {r.company_name for r in recent})

        # Segment filters: MAINBOARD vs SME
        listed_mb = filter_and_classify_ipos(records, IPOQueryFilters(query_type="listed_today", segment="MAINBOARD", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual([r.company_name for r in listed_mb], ["NovaGrid Power Ltd"])
        listed_sme = filter_and_classify_ipos(records, IPOQueryFilters(query_type="listed_today", segment="SME", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual([r.company_name for r in listed_sme], ["Deccan Precision SME Ltd"])

        # Exchange filters: NSE vs BSE
        open_bse = filter_and_classify_ipos(records, IPOQueryFilters(query_type="open", exchange="BSE", target_date=target), as_of=target, freshness="LIVE")
        self.assertEqual([r.company_name for r in open_bse], ["VayuTech Mobility Ltd"])

    def test_ipo_service_cache_stale_empty_timeout_failure_and_missing_listing_price(self):
        target = date(2026, 11, 27)
        now = datetime(2026, 11, 27, 10, 0, tzinfo=IST)
        records = _sample_ipo_records(target)

        # Live fetch + missing listing price renders "Not available"
        provider = FakeMarketDataProvider(records, fetched_at=now)
        cache = MarketDataCache(live_ttl_seconds=300, max_stale_seconds=3600)
        svc = MarketDataService(provider=provider, cache=cache)
        resp = svc.get_ipos({"query_type": "listed_today", "target_date": target.isoformat()}, now=now)
        self.assertEqual(resp.data_freshness, "LIVE")
        self.assertEqual(len(resp.items), 2)
        formatted = format_ipo_response(resp)
        self.assertIn("NovaGrid Power Ltd", formatted)
        self.assertIn("Listing price: ₹512.50", formatted)
        self.assertIn("Deccan Precision SME Ltd", formatted)
        self.assertIn("Listing price: Not available", formatted)
        self.assertIn("Data as of:", formatted)

        # Cached hit within TTL does not call provider again
        resp_cached = svc.get_ipos({"query_type": "listed_today", "target_date": target.isoformat()}, now=now + timedelta(seconds=60))
        self.assertEqual(resp_cached.data_freshness, "CACHED")
        self.assertEqual(provider.call_count, 1)

        # Stale cache fallback when provider later times out -> explicitly marked STALE, never LIVE!
        provider.error = MarketDataUnavailableError("request timed out")
        resp_stale = svc.get_ipos({"query_type": "listed_today", "target_date": target.isoformat()}, now=now + timedelta(seconds=600))
        self.assertEqual(resp_stale.data_freshness, "STALE")
        self.assertTrue(resp_stale.is_stale)
        self.assertIn("stale", format_ipo_response(resp_stale).lower())

        # Empty response when no IPO matches
        empty_svc = MarketDataService(provider=FakeMarketDataProvider([], fetched_at=now), cache=MarketDataCache())
        resp_empty = empty_svc.get_ipos({"query_type": "listed_today", "target_date": target.isoformat()}, now=now)
        self.assertEqual(resp_empty.data_freshness, "LIVE")
        self.assertEqual(len(resp_empty.items), 0)
        self.assertIn("No IPOs are scheduled to list today", format_ipo_response(resp_empty))

        # Cold provider timeout -> UNAVAILABLE, never fabricated
        timeout_svc = MarketDataService(
            provider=FakeMarketDataProvider(error=MarketDataUnavailableError("timeout")),
            cache=MarketDataCache(),
        )
        resp_to = timeout_svc.get_ipos({"query_type": "listed_today", "target_date": target.isoformat()}, now=now)
        self.assertEqual(resp_to.data_freshness, "UNAVAILABLE")
        self.assertIn("unavailable", format_ipo_response(resp_to).lower())

        # Invalid/malformed provider JSON -> MarketDataInvalidResponseError handled cleanly
        bad_svc = MarketDataService(
            provider=FakeMarketDataProvider(error=MarketDataInvalidResponseError("invalid json")),
            cache=MarketDataCache(),
        )
        resp_bad = bad_svc.get_ipos({"query_type": "listed_today", "target_date": target.isoformat()}, now=now)
        self.assertEqual(resp_bad.data_freshness, "UNAVAILABLE")
        self.assertIn("invalid json", resp_bad.unavailable_reason.lower())

        # NSE adapter rejects non-JSON/malformed HTTP payload cleanly
        class _BadResp:
            status_code = 200
            def json(self):
                raise ValueError("bad json")
        class _BadSession:
            def get(self, *a, **kw):
                return _BadResp()
        nse = NSEPublicIPOProvider(session=_BadSession())
        with self.assertRaises(MarketDataUnavailableError) as ctx:
            nse.fetch_ipos(timeout_seconds=1.0)
        self.assertIn("invalid json", str(ctx.exception).lower())

    def test_ipo_end_to_end_through_orchestrator_live_llm_and_fallback(self):
        today = today_ist()
        records = _sample_ipo_records(today)
        live_svc = MarketDataService(
            provider=FakeMarketDataProvider(records, fetched_at=datetime.now(IST)),
            cache=MarketDataCache(),
        )

        # Tool routing check
        self.assertEqual(_required_tools_for_question("What IPOs are listed today in India?"), frozenset({"get_ipo_market_data"}))

        with patch("services.market_data.market_data_service.market_data_service", live_svc):
            for use_llm in (True, False):
                orch = self._make_orchestrator(use_llm=use_llm)

                # Listed today -> only listing_date == today
                res_listed = _turn(orch, self.arjun, "What IPOs are listed today in India?")
                self.assertIn("NovaGrid Power Ltd", res_listed.assistant_text)
                self.assertIn("Deccan Precision SME Ltd", res_listed.assistant_text)
                self.assertNotIn("VayuTech Mobility Ltd", res_listed.assistant_text)
                self.assertIn("Data as of:", res_listed.assistant_text)

                # Mainboard filter
                res_mb = _turn(orch, self.arjun, "Which Mainboard IPOs are listed today?")
                self.assertIn("NovaGrid Power Ltd", res_mb.assistant_text)
                self.assertNotIn("Deccan Precision SME Ltd", res_mb.assistant_text)

                # Specific company price band
                res_co = _turn(orch, self.arjun, "What is the price band of NovaGrid Power IPO?")
                self.assertIn("NovaGrid Power Ltd", res_co.assistant_text)
                self.assertIn("420.00", res_co.assistant_text)
                self.assertIn("445.00", res_co.assistant_text)

        # Provider down -> LLM MUST NOT fabricate IPO listings!
        down_svc = MarketDataService(
            provider=FakeMarketDataProvider(error=MarketDataUnavailableError("down")),
            cache=MarketDataCache(),
        )
        with patch("services.market_data.market_data_service.market_data_service", down_svc):
            orch_down = self._make_orchestrator(use_llm=True)
            res_down = _turn(orch_down, self.arjun, "What IPOs are listed today in India?")
            self.assertIn("unavailable", res_down.assistant_text.lower())
            self.assertNotIn("NovaGrid", res_down.assistant_text)


if __name__ == "__main__":
    unittest.main()
