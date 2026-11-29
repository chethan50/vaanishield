"""Targeted regression suite for Vaani AI Critical Defect Remediation.

Covers:
1. Priority 0 — Scam Detection False-Negative Remediation.
2. Priority 0 — Transaction Date Filtering & Financial Reporting Accuracy.
3. Priority 1 — Loan Repayment & Eligibility Data Consistency.
4. Priority 1 — Assistant Response Routing & Relevance.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest
from services import database, loan_schedule_service, seed_data
from services.agent_tools import execute_tool
from services.assistant_service import (
    AssistantOrchestrator,
    _multi_read_plan,
    _required_tools_for_question,
)
from services.financial_intelligence import (
    get_category_breakdown,
    get_spending_summary,
    get_top_merchants,
)
from services.llm_adapters import MockLLMProvider
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.principal import CustomerPrincipal
from services.scam_risk_engine import RiskLevel, analyze_scam_text


def _make_principal(customer_key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        customer_key,
        uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


def _make_turn(text: str, language: str = "en-IN") -> AssistantTurnRequest:
    return AssistantTurnRequest(
        conversation_id=None,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language=language,
    )


class VaaniCriticalDefectRemediationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_file = Path(self.temp_dir.name) / "vaani-critical-remediation.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", db_file)
        self.seed_patch = patch.object(seed_data, "DB_PATH", db_file, create=True)
        self.db_patch.start()
        self.seed_patch.start()
        seed_data.seed_database(reset=True)
        self.arjun = _make_principal("demo-arjun")

    def tearDown(self):
        self.seed_patch.stop()
        self.db_patch.stop()
        self.temp_dir.cleanup()

    # ------------------------------------------------------------------
    # Priority 0: Scam Detection False-Negative Remediation
    # ------------------------------------------------------------------

    def test_p0_scam_exact_manual_prompt_detected_high_or_critical(self):
        prompt = (
            "Analyse this message: 'URGENT! Your bank account will be blocked today. "
            "Share your OTP immediately to prevent suspension.' Is this a scam? Explain the warning signs."
        )
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(tool_calls=(LLMToolCall("assess_current_scam_message", {}, "scam-1"),)),
                LLMResponse(text="Scam assessment completed."),
            ])
        )
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))

        self.assertIsNotNone(response.scam_assessment)
        self.assertIn(response.scam_assessment.risk_level, {"HIGH", "CRITICAL"})
        self.assertNotEqual(response.scam_assessment.evidence_strength, "NONE")
        categories = {ind.category for ind in response.scam_assessment.indicators}
        self.assertIn("credential_request", categories)
        self.assertIn("account_threat", categories)
        self.assertIn("urgency_or_intimidation", categories)
        self.assertIn("Risk level:", response.assistant_text)
        self.assertNotIn("Risk level: LOW", response.assistant_text)
        self.assertIn("official", response.assistant_text.casefold())

    def test_p0_scam_variants_and_legitimate_vs_educational_boundaries(self):
        link_prompt = (
            "Analyse this message: 'Dear customer, your KYC is expired. "
            "Click http://verify-bank.example immediately or your account will be blocked.' "
            "Is this a scam? Explain the warning signs."
        )
        orchestrator = AssistantOrchestrator(
            llm_provider=MockLLMProvider([
                LLMResponse(tool_calls=(LLMToolCall("assess_current_scam_message", {}, "scam-2"),)),
                LLMResponse(text="Scam assessment completed."),
            ])
        )
        res_link = orchestrator.process_turn(self.arjun, _make_turn(link_prompt))
        self.assertIsNotNone(res_link.scam_assessment)
        self.assertIn(res_link.scam_assessment.risk_level, {"HIGH", "CRITICAL"})
        self.assertNotEqual(res_link.scam_assessment.evidence_strength, "NONE")

        safe_account = analyze_scam_text(
            "Someone called claiming to be from SBI support and asked me to transfer Rs 10000 to a safe account immediately."
        )
        self.assertIn(safe_account.risk_level, {RiskLevel.HIGH, RiskLevel.CRITICAL})

        benign = analyze_scam_text("Your grocery order has been delivered. Thank you for shopping.")
        self.assertEqual(benign.risk_level, RiskLevel.LOW)
        self.assertIn("not proof", benign.explanation.casefold())

        educational = analyze_scam_text(
            "What is a phishing scam? Explain how scammers ask for OTP to steal money."
        )
        self.assertEqual(educational.risk_level, RiskLevel.LOW)

    # ------------------------------------------------------------------
    # Priority 0: Transaction Date Filtering & Financial Reporting Accuracy
    # ------------------------------------------------------------------

    def test_p0_last_5_largest_and_filter_this_month_when_november_empty(self):
        prompt = (
            "Show me my last 5 transactions. Explain the largest transaction "
            "and filter transactions from this month."
        )
        required = _required_tools_for_question(prompt)
        self.assertTrue(
            {
                "get_recent_transactions",
                "find_large_transactions",
                "search_transactions",
            }.issubset(required)
        )

        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))
        by_tool = {item.tool_name: item for item in response.tool_results}

        self.assertIn("get_recent_transactions", by_tool)
        self.assertIn("find_large_transactions", by_tool)
        self.assertIn("search_transactions", by_tool)
        self.assertEqual(len(by_tool["get_recent_transactions"].data["result"]), 5)
        self.assertEqual(by_tool["search_transactions"].data["result"], [])

        now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        month_prefix = f"{now_ist.year:04d}-{now_ist.month:02d}-01"
        self.assertIn("Recent transactions:", response.assistant_text)
        self.assertIn("Largest recorded debit transaction", response.assistant_text)
        self.assertIn("Largest debit among the 5 recent transactions", response.assistant_text)
        self.assertIn(month_prefix, response.assistant_text)
        self.assertIn("not from this filtered period", response.assistant_text)

    def test_p0_this_month_spending_merchants_category_savings_no_silent_substitution(self):
        prompt = (
            "Analyse my spending this month. Show my top 3 merchants, "
            "highest spending category and savings rate."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))
        by_tool = {item.tool_name: item for item in response.tool_results}

        for expected in (
            "get_monthly_transaction_summary",
            "get_spending_summary",
            "get_top_merchants",
            "get_category_breakdown",
            "calculate_savings_rate",
        ):
            self.assertIn(expected, by_tool)

        now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        period_str = f"{now_ist.year:04d}-{now_ist.month:02d}"
        self.assertIn(period_str, response.assistant_text)
        self.assertIn("INSUFFICIENT_DATA", response.assistant_text)
        # Must NOT silently substitute October (24,538) or all-time (46,646) figures
        self.assertNotIn("24,538", response.assistant_text)
        self.assertNotIn("46,646", response.assistant_text)
        self.assertNotIn("67.28", response.assistant_text)

    def test_p0_this_month_with_current_month_transactions_filters_accurately(self):
        now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        yr, mo = now_ist.year, now_ist.month
        tx_date = f"{yr:04d}-{mo:02d}-05 14:30:00"
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, transaction_date, description) "
                "VALUES (1, 'DEBIT', 3200.0, 'CurrentMonthMart', 'Groceries', 'SUCCESS', ?, 'Monthly groceries')",
                (tx_date,),
            )
            conn.commit()

        summary = get_spending_summary(1, year=yr, month=mo)
        self.assertEqual(summary["total_spent"], 3200.0)
        self.assertEqual(summary["period"], f"{yr:04d}-{mo:02d}")
        cats = get_category_breakdown(1, year=yr, month=mo)
        self.assertEqual(cats[0]["category"], "GROCERIES")
        self.assertEqual(cats[0]["total_spent"], 3200.0)
        merchants = get_top_merchants(1, limit=3, year=yr, month=mo)
        self.assertEqual([m["merchant"] for m in merchants], ["CurrentMonthMart"])

        prompt = (
            "Analyse my spending this month. Show my top 3 merchants, "
            "highest spending category and savings rate."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))
        self.assertIn("CurrentMonthMart", response.assistant_text)
        self.assertIn("3,200.00", response.assistant_text)

    # ------------------------------------------------------------------
    # Priority 1: Loan Repayment & Eligibility Data Consistency
    # ------------------------------------------------------------------

    def test_p1_loan_repayment_and_eligibility_consistent_without_schedule(self):
        prompt = (
            "Show my existing loan details, calculate my total EMI burden "
            "and tell me whether I can afford another loan EMI."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))
        by_tool = {item.tool_name: item for item in response.tool_results}

        self.assertIn("get_loan_details", by_tool)
        self.assertIn("get_repayment_intelligence", by_tool)
        self.assertIn("assess_loan_eligibility", by_tool)

        repay_data = by_tool["get_repayment_intelligence"].data["result"]
        expected_fallback_emi = repay_data["monthly_emi_burden"]["total_monthly_emi"]
        elig_data = by_tool["assess_loan_eligibility"].data["result"]
        factors = elig_data["recorded_factors"]
        # Existing Phase 3D contract preserved: schedule-verified EMI is None when no schedule exists
        self.assertIsNone(factors["total_monthly_emi"])
        self.assertEqual(factors["loan_record_monthly_emi"], expected_fallback_emi)
        self.assertEqual(factors["recorded_loan_outstanding"], "420000.00")

        # User-facing response must NEVER print ₹0.00 for recorded monthly EMI or outstanding
        self.assertNotIn("Recorded monthly EMI: ₹0.00", response.assistant_text)
        self.assertNotIn("recorded outstanding: ₹0.00", response.assistant_text)
        formatted_emi = f"{float(expected_fallback_emi):,.2f}"
        self.assertIn(formatted_emi, response.assistant_text)
        self.assertIn("420,000.00", response.assistant_text)

    def test_p1_loan_repayment_and_eligibility_consistent_with_schedule(self):
        loans = execute_tool("get_loan_details", self.arjun, {})
        loan_schedule_service.generate_loan_repayment_schedule("demo-arjun", loans[0]["loan_ref"])

        repay = execute_tool("get_repayment_intelligence", self.arjun, {"monthly_income": 75000})
        elig = execute_tool("assess_loan_eligibility", self.arjun, {"monthly_income": "75000"})
        self.assertEqual(
            elig["recorded_factors"]["total_monthly_emi"],
            repay["monthly_emi_burden"]["total_monthly_emi"],
        )
        self.assertEqual(elig["recorded_factors"]["total_outstanding"], "420000.00")

    # ------------------------------------------------------------------
    # Priority 1: Assistant Response Routing & Relevance
    # ------------------------------------------------------------------

    def test_p1_cards_and_loan_query_does_not_leak_account_balance_or_recent_transactions(self):
        prompt = (
            "Show my active cards and their status. Also tell me my current "
            "loan balance, EMI and next payment date."
        )
        required = _required_tools_for_question(prompt)
        self.assertEqual(required, frozenset({"get_card_details", "get_loan_details"}))

        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))
        executed = [item.tool_name for item in response.tool_results]

        self.assertEqual(set(executed), {"get_card_details", "get_loan_details"})
        self.assertIn("Active cards:", response.assistant_text)
        self.assertIn("Loans:", response.assistant_text)
        self.assertNotIn("Account balance:", response.assistant_text)
        self.assertNotIn("Recent transactions:", response.assistant_text)


class ResponseScopeIsolationTests(unittest.TestCase):
    """Issue A: deterministic scope selection and rendered sections, offline."""

    setUp = VaaniCriticalDefectRemediationTests.setUp
    tearDown = VaaniCriticalDefectRemediationTests.tearDown

    def _respond(self, prompt, responses=()):
        provider = MockLLMProvider(responses)
        response = AssistantOrchestrator(llm_provider=provider).process_turn(
            self.arjun, _make_turn(prompt)
        )
        self.assertTrue(response.tool_results, response.assistant_text)
        for result in response.tool_results:
            self.assertEqual(result.status, "succeeded", result)
        return response, {item.tool_name: item for item in response.tool_results}, provider

    def _add_november_transaction(self):
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, transaction_date, description) "
                "VALUES (1, 'DEBIT', 3200.0, 'NovemberOnlyMart', 'Groceries', 'SUCCESS', '2026-11-05 14:30:00', 'November groceries')"
            )
            conn.commit()

    def test_november_excludes_october_and_all_time(self):
        self._add_november_transaction()
        prompt = (
            "Show my November 2026 transactions only, spending summary, category breakdown, "
            "top 3 merchants and savings rate. Do not include October transactions or all-time figures."
        )
        required = _required_tools_for_question(prompt)
        self.assertEqual(required, frozenset({
            "search_transactions", "get_monthly_transaction_summary", "get_spending_summary",
            "get_category_breakdown", "get_top_merchants", "calculate_savings_rate",
        }))
        plan = _multi_read_plan(required, prompt)
        for step in plan:
            if step["tool_name"] == "search_transactions":
                self.assertEqual(step["arguments"]["start_date"], "2026-11-01")
                self.assertTrue(step["arguments"]["end_date"].startswith("2026-11-"))
            else:
                self.assertEqual(step["arguments"]["year"], 2026)
                self.assertEqual(step["arguments"]["month"], 11)
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertEqual(tools["get_spending_summary"].data["result"]["total_spent"], 3200.0)
        self.assertEqual(tools["get_category_breakdown"].data["result"][0]["total_spent"], 3200.0)
        self.assertEqual([r["merchant"] for r in tools["search_transactions"].data["result"]], ["NovemberOnlyMart"])
        self.assertIn("NovemberOnlyMart", response.assistant_text)
        self.assertIn("3,200.00", response.assistant_text)
        self.assertIn("Top merchants:", response.assistant_text)
        self.assertNotIn("Recent transactions:", response.assistant_text)
        self.assertNotIn("2026-10-", response.assistant_text)
        self.assertNotIn("reflect all-time", response.assistant_text)

    def test_cards_and_loans_only_exclusion_forms(self):
        for cue in ("Do not include", "Don't include", "Don\u2019t include", "Exclude", "Excluding", "Without", "Not", "No"):
            with self.subTest(cue=cue):
                prompt = (
                    "Show my active cards and loan details only. "
                    f"{cue} account balances or unrelated transaction history."
                )
                required = _required_tools_for_question(prompt)
                self.assertEqual(required, frozenset({"get_card_details", "get_loan_details"}))
                response, tools, _ = self._respond(prompt)
                self.assertEqual(set(tools), set(required))
                self.assertIn("Active cards:", response.assistant_text)
                self.assertIn("Loans:", response.assistant_text)
                self.assertNotIn("Account balance:", response.assistant_text)
                self.assertNotIn("Recent transactions:", response.assistant_text)

    def test_transactions_and_top_merchants_both_selected(self):
        prompt = "Show my recent transaction history and top 3 merchants."
        required = _required_tools_for_question(prompt)
        self.assertEqual(required, frozenset({"get_recent_transactions", "get_top_merchants"}))
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertIn("Recent transactions:", response.assistant_text)
        self.assertIn("Top merchants:", response.assistant_text)
        self.assertEqual(len(tools["get_top_merchants"].data["result"]), 3)

    def test_positive_all_time_reporting_preserved(self):
        prompt = "Show my all-time spending summary, category breakdown and top merchants."
        required = _required_tools_for_question(prompt)
        plan = _multi_read_plan(required, prompt)
        for step in plan:
            self.assertNotIn("year", step["arguments"])
            self.assertNotIn("month", step["arguments"])
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        expected = get_spending_summary(1)["total_spent"]
        self.assertEqual(tools["get_spending_summary"].data["result"]["total_spent"], expected)
        self.assertIn("reflect all-time recorded transactions", response.assistant_text)
        self.assertIn(f"{expected:,.2f}", response.assistant_text)

    def test_recent_transactions_preserved_and_original_prompt_retained(self):
        prompt = "Show my recent transactions. Do not include account balances."
        self.assertEqual(_required_tools_for_question(prompt), frozenset({"get_recent_transactions"}))
        response, tools, provider = self._respond(prompt, (
            LLMResponse(tool_calls=(LLMToolCall("get_recent_transactions", {}, "recent-scope"),)),
            LLMResponse(text="Here are your recent transactions."),
        ))
        self.assertEqual(set(tools), {"get_recent_transactions"})
        self.assertTrue(tools["get_recent_transactions"].data["result"])
        self.assertIn("transaction", response.assistant_text.casefold())
        messages = provider.requests[0][0]
        self.assertTrue(any(prompt in str(message.content) for message in messages))

    def test_last_five_and_largest_preserved(self):
        prompt = "Show my last five transactions and explain the largest transaction."
        required = _required_tools_for_question(prompt)
        self.assertEqual(required, frozenset({"get_recent_transactions", "find_large_transactions"}))
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertEqual(len(tools["get_recent_transactions"].data["result"]), 5)
        self.assertIn("Recent transactions:", response.assistant_text)
        self.assertIn("Largest recorded debit transaction", response.assistant_text)
        self.assertIn("Largest debit among the 5 recent transactions", response.assistant_text)

    def test_empty_november_reports_zero_without_substitution(self):
        prompt = (
            "Show my November 2026 transactions only, spending summary, category breakdown, "
            "top merchants and savings rate. No October transactions or all-time figures."
        )
        required = _required_tools_for_question(prompt)
        self.assertNotIn("get_recent_transactions", required)
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertEqual(tools["search_transactions"].data["result"], [])
        self.assertEqual(tools["get_monthly_transaction_summary"].data["result"]["transaction_count"], 0)
        self.assertEqual(tools["get_spending_summary"].data["result"]["total_spent"], 0)
        self.assertEqual(tools["get_category_breakdown"].data["result"], [])
        self.assertEqual(tools["get_top_merchants"].data["result"], [])
        self.assertIn("2026-11", response.assistant_text)
        self.assertIn("Recorded transactions: 0", response.assistant_text)
        self.assertIn("0.00", response.assistant_text)
        self.assertIn("INSUFFICIENT_DATA", response.assistant_text)
        self.assertNotIn("Recent transactions:", response.assistant_text)
        self.assertNotIn("2026-10-", response.assistant_text)

    def test_balance_only_preserved(self):
        prompt = "Show my account balance."
        self.assertEqual(_required_tools_for_question(prompt), frozenset({"get_account_balance"}))
        response, tools, _ = self._respond(prompt, (
            LLMResponse(tool_calls=(LLMToolCall("get_account_balance", {}, "balance-scope"),)),
            LLMResponse(text="Here is your account balance."),
        ))
        self.assertEqual(set(tools), {"get_account_balance"})
        self.assertTrue(tools["get_account_balance"].data["result"])
        self.assertIn("balance", response.assistant_text.casefold())

    def test_exclusions_before_positive_period_do_not_override_it(self):
        prompt = (
            "Exclude October 2026 transactions and all-time figures. "
            "Show my November 2026 spending summary, category breakdown and top merchants."
        )
        required = _required_tools_for_question(prompt)
        self.assertNotIn("get_recent_transactions", required)
        for step in _multi_read_plan(required, prompt):
            self.assertEqual(step["arguments"]["year"], 2026)
            self.assertEqual(step["arguments"]["month"], 11)
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertIn("November 2026", response.assistant_text)
        self.assertNotIn("October 2026", response.assistant_text)

    def test_positive_requests_after_exclusion_survive(self):
        for prompt in (
            "No account balances and show my recent transactions and top merchants.",
            "Exclude account balances, but show my recent transactions and top merchants.",
            "Show my recent transactions and top merchants without account balances.",
            "Show not only my recent transactions but also my top merchants.",
        ):
            with self.subTest(prompt=prompt):
                required = _required_tools_for_question(prompt)
                self.assertEqual(required, frozenset({"get_recent_transactions", "get_top_merchants"}))
                response, tools, _ = self._respond(prompt)
                self.assertEqual(set(tools), set(required))
                self.assertIn("Recent transactions:", response.assistant_text)
                self.assertIn("Top merchants:", response.assistant_text)

    def test_only_november_lists_are_scoped_without_negative_clause(self):
        prompt = "Show only my November 2026 transactions and top merchants."
        self.assertEqual(_required_tools_for_question(prompt), frozenset({"search_transactions", "get_top_merchants"}))
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), {"search_transactions", "get_top_merchants"})
        self.assertEqual(tools["search_transactions"].data["result"], [])
        self.assertIn("2026-11-01", response.assistant_text)
        self.assertNotIn("Recent transactions:", response.assistant_text)

    def test_month_comparison_preserved(self):
        prompt = "Compare my November 2026 spending summary and category breakdown with October."
        required = _required_tools_for_question(prompt)
        self.assertIn("compare_monthly_spending", required)
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertIn("Monthly spending comparison:", response.assistant_text)
        comparison = tools["compare_monthly_spending"].data["result"]
        self.assertEqual(comparison["current_month"], "2026-11")
        self.assertEqual(comparison["previous_month"], "2026-10")
        self.assertNotIn("Recent transactions:", response.assistant_text)

    def test_single_month_transaction_list_respects_excluded_month(self):
        self._add_november_transaction()
        prompt = (
            "Do not include October transactions or all-time figures. "
            "Show my November 2026 transactions only."
        )
        self.assertEqual(_required_tools_for_question(prompt), frozenset({"search_transactions"}))
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), {"transaction_intelligence"})
        rows = tools["transaction_intelligence"].data["transactions"]
        self.assertEqual([row["merchant"] for row in rows], ["NovemberOnlyMart"])
        self.assertIn("2026-11-01", response.assistant_text)
        self.assertNotIn("2026-10-", response.assistant_text)

    def test_positive_all_time_after_exclusion_survives(self):
        for scope in ("all-time", "overall"):
            with self.subTest(scope=scope):
                prompt = (
                    "Exclude October transactions and account balances, but show my "
                    f"{scope} spending summary and top merchants."
                )
                required = _required_tools_for_question(prompt)
                self.assertEqual(required, frozenset({"get_spending_summary", "get_top_merchants"}))
                response, tools, _ = self._respond(prompt)
                self.assertEqual(set(tools), set(required))
                self.assertIn("reflect all-time recorded transactions", response.assistant_text)

    def test_rule_based_balance_does_not_activate_excluded_transactions(self):
        prompt = "Show my account balance. Do not include transaction history."
        self.assertEqual(_required_tools_for_question(prompt), frozenset({"get_account_balance"}))
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        orchestrator.llm_provider = None
        response = orchestrator.process_turn(self.arjun, _make_turn(prompt))
        self.assertEqual({item.tool_name for item in response.tool_results}, {"get_account_balance"})
        self.assertIn("balance", response.assistant_text.casefold())
        self.assertNotIn("recent transaction", response.assistant_text.casefold())

    def test_numbered_exclusions_do_not_activate_history_or_merchants(self):
        prompt = (
            "Show my active cards and loan details only. "
            "Exclude top 3 merchants, last five transactions and account balances."
        )
        required = _required_tools_for_question(prompt)
        self.assertEqual(required, frozenset({"get_card_details", "get_loan_details"}))
        response, tools, _ = self._respond(prompt)
        self.assertEqual(set(tools), set(required))
        self.assertNotIn("Top merchants:", response.assistant_text)
        self.assertNotIn("Recent transactions:", response.assistant_text)
        self.assertNotIn("Account balance:", response.assistant_text)

