"""Comprehensive audit and verification test suite for Financial Intelligence.

Tests services/financial_intelligence.py, services/financial_advisor.py,
backend/customer_routes.py, services/agent_tools.py, and intent routing
under the canonical isolated test runner with disposable SQLite fixtures.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth
from backend.api_models import AssistantTurnRequest, ToolExecutionResult
from backend.main import app
from services import database, financial_intelligence, financial_advisor, agent_tools
from services.assistant_service import RuleBasedIntentRouter, AssistantOrchestrator, prepare_text_for_tts
from services.principal import CustomerPrincipal


def _principal(key: str) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=5), now + timedelta(hours=2))


class FinancialIntelligenceServiceAuditTests(unittest.TestCase):
    def setUp(self):
        self.conn = database.get_connection()
        # Find demo customers
        arjun_row = self.conn.execute("SELECT customer_id FROM customers WHERE customer_key = 'demo-arjun'").fetchone()
        self.arjun_id = arjun_row["customer_id"] if arjun_row else 4
        priya_row = self.conn.execute("SELECT customer_id FROM customers WHERE customer_key = 'demo-priya'").fetchone()
        self.priya_id = priya_row["customer_id"] if priya_row else 5

    def tearDown(self):
        self.conn.close()

    def test_spending_summary_calculates_all_time_totals(self):
        summary = financial_intelligence.get_spending_summary(self.arjun_id)
        self.assertIn("total_spent", summary)
        self.assertIn("total_credited", summary)
        self.assertIn("net_cash_flow", summary)
        self.assertEqual(summary["total_spent"], 46646.0)
        self.assertEqual(summary["total_credited"], 225000.0)
        self.assertEqual(summary["net_cash_flow"], 178354.0)

    def test_category_breakdown_orders_by_spending_desc(self):
        cats = financial_intelligence.get_category_breakdown(self.arjun_id)
        self.assertTrue(len(cats) > 0)
        for i in range(len(cats) - 1):
            self.assertGreaterEqual(cats[i]["total_amount"], cats[i+1]["total_amount"])
        # Top category for Arjun is GROCERIES
        self.assertEqual(cats[0]["category"], "GROCERIES")

    def test_top_merchants_respects_limit(self):
        m3 = financial_intelligence.get_top_merchants(self.arjun_id, limit=3)
        self.assertEqual(len(m3), 3)
        m1 = financial_intelligence.get_top_merchants(self.arjun_id, limit=1)
        self.assertEqual(len(m1), 1)

    def test_monthly_spending_filters_by_calendar_month(self):
        oct_spend = financial_intelligence.get_monthly_spending(self.arjun_id, 2026, 10)
        self.assertEqual(oct_spend["year"], 2026)
        self.assertEqual(oct_spend["month"], 10)
        self.assertEqual(oct_spend["total_spent"], 24538.0)

        # November has 0 transactions in demo dataset
        nov_spend = financial_intelligence.get_monthly_spending(self.arjun_id, 2026, 11)
        self.assertEqual(nov_spend["total_spent"], 0)
        self.assertEqual(nov_spend["transaction_count"], 0)

    def test_monthly_spending_invalid_month_raises_value_error(self):
        with self.assertRaises(ValueError):
            financial_intelligence.get_monthly_spending(self.arjun_id, 2026, 13)
        with self.assertRaises(ValueError):
            financial_intelligence.get_monthly_spending(self.arjun_id, 2026, 0)

    def test_compare_monthly_spending_trend_and_percentage(self):
        comp = financial_advisor.compare_monthly_spending(self.arjun_id, 2026, 10)
        self.assertEqual(comp["current_month"], "2026-10")
        self.assertEqual(comp["previous_month"], "2026-09")
        self.assertEqual(comp["current_spending"], 24538.0)
        self.assertEqual(comp["previous_spending"], 9028.0)
        self.assertEqual(comp["difference"], 15510.0)
        self.assertEqual(comp["percentage_change"], 171.8)
        self.assertEqual(comp["trend"], "INCREASED")

    def test_calculate_savings_rate_uses_monthly_income(self):
        sav = financial_advisor.calculate_savings_rate(self.arjun_id, 2026, 10)
        self.assertEqual(sav["monthly_income"], 75000.0)
        self.assertEqual(sav["monthly_spending"], 24538.0)
        self.assertEqual(sav["estimated_savings"], 50462.0)
        self.assertEqual(sav["savings_rate"], 67.28)

    def test_generate_budget_recommendations_50_30_20_heuristic(self):
        b = financial_advisor.generate_budget_recommendations(self.arjun_id, 2026, 10)
        self.assertEqual(b["monthly_income"], 75000.0)
        self.assertEqual(b["needs_budget"], 37500.0)
        self.assertEqual(b["wants_budget"], 22500.0)
        self.assertEqual(b["savings_target"], 15000.0)
        self.assertEqual(b["needs_spending"], 19559.0)
        self.assertEqual(b["wants_spending"], 4979.0)
        # Needs + Wants = 24538.0 which matches monthly_spending because all Arjun's Oct categories fall into needs/wants
        self.assertEqual(b["needs_spending"] + b["wants_spending"], b["monthly_spending"])

    def test_unusual_spending_detection(self):
        unusual = financial_advisor.detect_unusual_spending(self.arjun_id, 2026, 10)
        # October spending on certain categories exceeded the Aug-Sep average
        self.assertIsInstance(unusual, list)
        for u in unusual:
            self.assertIn("category", u)
            self.assertIn("current_spending", u)
            self.assertIn("historical_average", u)
            self.assertGreater(u["increase"], 0)

    def test_customer_isolation_between_arjun_and_priya(self):
        arjun_summary = financial_intelligence.get_spending_summary(self.arjun_id)
        priya_summary = financial_intelligence.get_spending_summary(self.priya_id)
        self.assertNotEqual(arjun_summary["total_spent"], priya_summary["total_spent"])
        self.assertNotEqual(arjun_summary["total_credited"], priya_summary["total_credited"])


class FinancialIntelligenceApiAuditTests(unittest.TestCase):
    def setUp(self):
        self.original_overrides = app.dependency_overrides.copy()
        self.arjun_p = _principal("demo-arjun")
        self.priya_p = _principal("demo-priya")
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.arjun_p
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides

    def test_authenticated_summary_endpoint(self):
        res = self.client.get("/api/v1/me/financial/summary")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["total_spent"], 46646.0)
        self.assertEqual(data["total_credited"], 225000.0)
        self.assertIn("insights", data)

    def test_authenticated_categories_endpoint(self):
        res = self.client.get("/api/v1/me/financial/categories")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(isinstance(data, list) and len(data) > 0)
        self.assertEqual(data[0]["category"], "GROCERIES")

    def test_authenticated_merchants_endpoint(self):
        res = self.client.get("/api/v1/me/financial/merchants?limit=3")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(data), 3)

    def test_authenticated_monthly_comparison_endpoint(self):
        res = self.client.get("/api/v1/me/financial/monthly-comparison?year=2026&month=10")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["current_month"], "2026-10")
        self.assertEqual(data["trend"], "INCREASED")

    def test_authenticated_advisory_endpoint(self):
        res = self.client.get("/api/v1/me/financial/advisory?year=2026&month=10")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("spending_comparison", data)
        self.assertIn("savings_analysis", data)
        self.assertIn("budget_analysis", data)
        self.assertIn("unusual_spending", data)
        # customer_id must be stripped for privacy
        self.assertNotIn("customer_id", data)

    def test_unauthenticated_request_is_rejected(self):
        app.dependency_overrides.clear()
        res = self.client.get("/api/v1/me/financial/summary")
        self.assertEqual(res.status_code, 401)


class FinancialIntelligenceToolExecutionAuditTests(unittest.TestCase):
    def setUp(self):
        self.arjun_p = _principal("demo-arjun")
        self.priya_p = _principal("demo-priya")

    def test_execute_get_spending_summary_tool(self):
        res = agent_tools.execute_tool("get_spending_summary", self.arjun_p, {})
        self.assertEqual(res["total_spent"], 46646.0)

    def test_execute_get_category_breakdown_tool(self):
        res = agent_tools.execute_tool("get_category_breakdown", self.arjun_p, {})
        self.assertEqual(res[0]["category"], "GROCERIES")

    def test_execute_compare_monthly_spending_tool(self):
        res = agent_tools.execute_tool("compare_monthly_spending", self.arjun_p, {"year": 2026, "month": 10})
        self.assertEqual(res["current_month"], "2026-10")

    def test_execute_calculate_savings_rate_tool(self):
        res = agent_tools.execute_tool("calculate_savings_rate", self.arjun_p, {"year": 2026, "month": 10})
        self.assertEqual(res["monthly_income"], 75000.0)
        self.assertEqual(res["savings_rate"], 67.28)

    def test_execute_generate_budget_recommendations_tool(self):
        res = agent_tools.execute_tool("generate_budget_recommendations", self.arjun_p, {"year": 2026, "month": 10})
        self.assertEqual(res["needs_budget"], 37500.0)

    def test_execute_generate_financial_advisory_report_tool(self):
        res = agent_tools.execute_tool("generate_financial_advisory_report", self.arjun_p, {"year": 2026, "month": 10})
        self.assertIn("spending_comparison", res)
        self.assertIn("savings_analysis", res)

    def test_execute_tool_customer_isolation(self):
        arjun_res = agent_tools.execute_tool("get_spending_summary", self.arjun_p, {})
        priya_res = agent_tools.execute_tool("get_spending_summary", self.priya_p, {})
        self.assertNotEqual(arjun_res["total_spent"], priya_res["total_spent"])


class IntentRoutingAuditTests(unittest.TestCase):
    def setUp(self):
        self.router = RuleBasedIntentRouter()

    def test_intent_routing_task4_queries(self):
        # Q2 Where spending most -> category_spending / get_category_breakdown (remediated)
        f, i, t, a = self.router.route("Where am I spending most of my money?")
        self.assertEqual((f, i, t), ("financial_intelligence", "category_spending", "get_category_breakdown"))

        # Q3 Compare spending -> monthly_comparison / compare_monthly_spending
        f, i, t, a = self.router.route("Compare my spending this month with last month.")
        self.assertEqual((f, i, t), ("financial_intelligence", "monthly_comparison", "compare_monthly_spending"))

        # Q4 Exceeding budget -> budget_recommendations / generate_budget_recommendations
        f, i, t, a = self.router.route("Am I exceeding my budget?")
        self.assertEqual((f, i, t), ("financial_intelligence", "budget_recommendations", "generate_budget_recommendations"))

        # Q9 Category spending
        f, i, t, a = self.router.route("Which category has the highest spending?")
        self.assertEqual((f, i, t), ("financial_intelligence", "category_spending", "get_category_breakdown"))

    def test_multilingual_routing(self):
        # Hindi spending
        f, i, t, a = self.router.route("मेरा खर्च कितना है?")
        self.assertEqual((f, i, t), ("financial_intelligence", "financial_summary", "get_spending_summary"))

        # Kannada spending
        f, i, t, a = self.router.route("ನನ್ನ ಖರ್ಚು ಎಷ್ಟು?")
        self.assertEqual((f, i, t), ("financial_intelligence", "financial_summary", "get_spending_summary"))

        # Hindi budget
        f, i, t, a = self.router.route("मेरा बजट क्या है?")
        self.assertEqual((f, i, t), ("financial_intelligence", "budget_recommendations", "generate_budget_recommendations"))

        # Kannada budget
        f, i, t, a = self.router.route("ನನ್ನ ಬಜೆಟ್ ಎಷ್ಟು?")
        self.assertEqual((f, i, t), ("financial_intelligence", "budget_recommendations", "generate_budget_recommendations"))


class VoiceTextPreparationAuditTests(unittest.TestCase):
    def test_prepare_text_for_tts_formats_currency_and_numbers(self):
        raw = "Your total spending is ₹46,646.00 and savings rate is 67.3%."
        tts = prepare_text_for_tts(raw, language="en-IN")
        self.assertIn("rupees", tts.lower())
        self.assertNotIn("₹", tts)


if __name__ == "__main__":
    unittest.main()

