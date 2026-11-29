import unittest

from frontend.components.financial_views import (
    build_budget_allocation_view_model,
    build_monthly_comparison_view_model,
    build_spending_analysis_view_model,
)


class FrontendFinancialViewsTests(unittest.TestCase):
    def test_multi_customer_isolation_and_no_hardcoded_arjun_values(self):
        priya_summary = {
            "total_credited": 120000.0,
            "total_spent": 15000.0,
            "net_cash_flow": 105000.0,
        }
        priya_txs = [
            {
                "transaction_type": "CREDIT",
                "amount": 60000.0,
                "created_at": "2026-05-01T09:00:00",
                "status": "SUCCESS",
            },
            {
                "transaction_type": "DEBIT",
                "amount": 5000.0,
                "created_at": "2026-05-10T10:00:00",
                "status": "SUCCESS",
            },
            {
                "transaction_type": "CREDIT",
                "amount": 60000.0,
                "created_at": "2026-06-01T09:00:00",
                "status": "SUCCESS",
            },
            {
                "transaction_type": "DEBIT",
                "amount": 10000.0,
                "created_at": "2026-06-15T10:00:00",
                "status": "SUCCESS",
            },
            {
                "transaction_type": "DEBIT",
                "amount": 99999.0,
                "created_at": "2026-06-20T10:00:00",
                "status": "FAILED",
            },
        ]

        sa = build_spending_analysis_view_model(priya_summary, priya_txs)
        self.assertEqual(sa["total_credited"], 120000.0)
        self.assertEqual(sa["total_spent"], 15000.0)
        self.assertEqual(sa["net_cash_flow"], 105000.0)
        months = [r["Month"] for r in sa["monthly_bar_rows"]]
        self.assertEqual(months, ["May 2026", "May 2026", "Jun 2026", "Jun 2026"])
        self.assertNotIn("Oct 2026", months)

        mc = build_monthly_comparison_view_model(priya_txs)
        self.assertTrue(mc["has_data"])
        self.assertEqual(mc["latest_short"], "Jun 2026")
        self.assertEqual(mc["latest_expenditure"], 10000.0)
        self.assertEqual(mc["latest_exp_delta"], "+100.0% vs May 2026")
        self.assertNotIn("Amazon", mc["synthesis_text"])
        self.assertNotIn("24,538", mc["synthesis_text"])

    def test_empty_customer_handles_gracefully_without_fabricated_months(self):
        sa = build_spending_analysis_view_model({}, [])
        self.assertEqual(sa["total_credited"], 0.0)
        self.assertEqual(sa["total_spent"], 0.0)
        self.assertEqual(sa["monthly_bar_rows"], [])
        self.assertEqual(sa["trend_rows"], [])

        mc = build_monthly_comparison_view_model([])
        self.assertFalse(mc["has_data"])
        self.assertEqual(mc["table_rows"], [])

        budget = build_budget_allocation_view_model({})
        self.assertEqual(budget["needs_spending"], 0.0)
        self.assertEqual(budget["wants_spending"], 0.0)
        self.assertEqual(budget["estimated_savings"], 0.0)
        self.assertEqual(budget["needs_delta"], "No income recorded for period")


if __name__ == "__main__":
    unittest.main()

