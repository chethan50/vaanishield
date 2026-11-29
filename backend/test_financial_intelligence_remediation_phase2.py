import unittest
from decimal import Decimal
from unittest.mock import patch

from services.database import get_connection, initialize_database
from services.financial_advisor import (
    calculate_savings_rate,
    compare_monthly_spending,
    detect_unusual_spending,
    generate_budget_recommendations,
)
from services.financial_intelligence import (
    find_large_transactions,
    get_category_breakdown,
    get_monthly_spending,
    get_monthly_transaction_summary,
    get_spending_summary,
    get_top_merchants,
    quantize_currency,
    to_decimal,
)


def _seed_phase2_customers():
    initialize_database()
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO customers (customer_id, customer_key, name, email, phone, monthly_income) "
            "VALUES (9201, 'p2_alice', 'Alice Phase2', 'p2_alice@example.com', '9999999201', 10000.0)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO customers (customer_id, customer_key, name, email, phone, monthly_income) "
            "VALUES (9202, 'p2_zero_inc', 'Zero Income', 'p2_zero@example.com', '9999999202', 0.0)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO customers (customer_id, customer_key, name, email, phone, monthly_income) "
            "VALUES (9203, 'p2_empty', 'Empty User', 'p2_empty@example.com', '9999999203', 50000.0)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO accounts (account_id, customer_id, account_number, account_type, balance) "
            "VALUES (9201, 9201, 'ACC-9201', 'SAVINGS', 50000.0)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO accounts (account_id, customer_id, account_number, account_type, balance) "
            "VALUES (9202, 9202, 'ACC-9202', 'SAVINGS', 5000.0)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO accounts (account_id, customer_id, account_number, account_type, balance) "
            "VALUES (9203, 9203, 'ACC-9203', 'SAVINGS', 25000.0)"
        )

        txs = [
            # Alice (9201) - 2026-10: fractional amounts + Needs + Wants + Other + Uncategorized + Refund + Reversal + Failed
            (9201, 9201, "DEBIT", 0.1, "FOOD", "Cafe", "Fractional 0.1", "2026-10-02T10:00:00", "SUCCESS"),
            (9202, 9201, "DEBIT", 0.2, "FOOD", "Cafe", "Fractional 0.2", "2026-10-03T10:00:00", "SUCCESS"),
            (9203, 9201, "DEBIT", 10.005, "SHOPPING", "BookStore", "Half-up boundary", "2026-10-04T10:00:00", "SUCCESS"),
            (9204, 9201, "DEBIT", 100.25, "EDUCATION", "CourseCo", "Other category", "2026-10-05T10:00:00", "SUCCESS"),
            (9205, 9201, "DEBIT", 50.00, None, "CornerShop", "Missing category", "2026-10-06T10:00:00", "SUCCESS"),
            (9206, 9201, "DEBIT", 25.00, "", "StreetVendor", "Blank category", "2026-10-07T10:00:00", "SUCCESS"),
            # Excluded non-ordinary entries:
            (9207, 9201, "DEBIT", 999.00, "SHOPPING", "Amazon", "Failed order", "2026-10-08T10:00:00", "FAILED"),
            (9208, 9201, "DEBIT", 500.00, "SHOPPING", "Flipkart", "Pending order", "2026-10-09T10:00:00", "PENDING"),
            (9209, 9201, "DEBIT", 300.00, "SHOPPING", "Myntra", "Reversed debit", "2026-10-10T10:00:00", "REVERSED"),
            (9210, 9201, "DEBIT", 200.00, "REVERSAL", "Myntra", "Reversal of order", "2026-10-11T10:00:00", "SUCCESS"),
            (9211, 9201, "DEBIT", 150.00, "REFUND", "Amazon", "Refund entry marked debit", "2026-10-12T10:00:00", "SUCCESS"),
            # Credits including a refund credit:
            (9212, 9201, "CREDIT", 10000.00, "INCOME", "Employer", "Salary", "2026-10-01T09:00:00", "SUCCESS"),
            (9213, 9201, "CREDIT", 75.50, "REFUND", "Amazon", "Refund from Amazon", "2026-10-13T10:00:00", "SUCCESS"),
            (9214, 9201, "CREDIT", 200.00, "REVERSAL", "Myntra", "Reversal credit", "2026-10-14T10:00:00", "SUCCESS"),
            # Alice 2026-09 baseline for comparison
            (9215, 9201, "DEBIT", 100.00, "FOOD", "Cafe", "Sep food", "2026-09-10T10:00:00", "SUCCESS"),
            # Zero-income customer (9202)
            (9216, 9202, "DEBIT", 400.00, "GROCERIES", "DMart", "Groceries", "2026-10-05T10:00:00", "SUCCESS"),
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO transactions "
            "(transaction_id, account_id, transaction_type, amount, category, merchant, description, transaction_date, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            txs,
        )
        conn.commit()
    finally:
        conn.close()


class FinancialIntelligenceRemediationPhase2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _seed_phase2_customers()

    def test_decimal_precision_and_round_half_up(self):
        self.assertEqual(quantize_currency(Decimal("10.005")), Decimal("10.01"))
        self.assertEqual(to_decimal("nan", default=Decimal("0")), Decimal("0"))
        self.assertEqual(to_decimal(None, default=Decimal("0")), Decimal("0"))

        # Alice 2026-10 ordinary debits: 0.1 + 0.2 + 10.005 + 100.25 + 50.00 + 25.00 = 185.555 -> 185.56
        oct_spend = get_monthly_spending(9201, 2026, 10)
        self.assertEqual(oct_spend["total_spent"], 185.56)
        self.assertEqual(oct_spend["transaction_count"], 6)

    def test_refunds_reversals_and_failed_transactions_handling(self):
        summary = get_spending_summary(9201)
        # Total ordinary debits = 100.00 (Sep) + 185.555 (Oct) = 285.555 -> 285.56
        self.assertEqual(summary["total_spent"], 285.56)
        # Ordinary credits = 10000.00 + 75.50 (refund credit) = 10075.50 (reversal credit 200 excluded)
        self.assertEqual(summary["total_credited"], 10075.50)
        self.assertEqual(summary["net_cash_flow"], 9789.95)  # 10075.50 - 285.555 = 9789.945 -> 9789.95

        monthly = get_monthly_transaction_summary(9201, 2026, 10)
        self.assertEqual(monthly["successful_debits"], 185.56)
        self.assertEqual(monthly["successful_credits"], 10075.50)
        # Total rows in 2026-10 = 14 (8 successful non-reversal + 6 failed/pending/reversed/reversal)
        self.assertEqual(monthly["transaction_count"], 14)
        self.assertEqual(monthly["non_successful_count"], 5)

    def test_missing_and_uncategorized_categories_and_top_merchants(self):
        cats = {c["category"]: c for c in get_category_breakdown(9201)}
        self.assertIn("UNCATEGORIZED", cats)
        self.assertEqual(cats["UNCATEGORIZED"]["total_amount"], 75.00)
        self.assertEqual(cats["FOOD"]["total_amount"], 100.30)  # 100.0 + 0.1 + 0.2
        self.assertEqual(cats["SHOPPING"]["total_amount"], 10.01)  # 10.005 -> 10.01 (failed/reversed excluded)

        merchants = {m["merchant"]: m for m in get_top_merchants(9201, limit=10)}
        self.assertEqual(merchants["Cafe"]["total_spent"], 100.30)
        self.assertNotIn("Flipkart", merchants)
        self.assertNotIn("Myntra", merchants)

    def test_50_30_20_reconciliation_and_single_transaction_query(self):
        call_count = 0
        orig_get_conn = get_connection

        def counting_conn():
            nonlocal call_count
            call_count += 1
            return orig_get_conn()

        with patch("services.financial_advisor.get_connection", side_effect=counting_conn):
            budget = generate_budget_recommendations(9201, 2026, 10)

        # Only 2 connections total (1 customer income + 1 monthly transactions; no dead breakdown query)
        self.assertEqual(call_count, 2)
        self.assertEqual(budget["needs_spending"], 0.30)
        self.assertEqual(budget["wants_spending"], 10.01)
        # EDUCATION (100.25) + missing/blank UNCATEGORIZED (50.00 + 25.00) = 175.25
        self.assertEqual(budget["other_spending"], 175.25)
        self.assertEqual(budget["monthly_spending"], 185.56)
        self.assertAlmostEqual(
            budget["needs_spending"] + budget["wants_spending"] + budget["other_spending"],
            budget["monthly_spending"],
            places=2,
        )
        self.assertIn("not a user-configured budget", budget["methodology"])

    def test_zero_income_zero_transactions_and_customer_isolation(self):
        zero_inc_sav = calculate_savings_rate(9202, 2026, 10)
        self.assertIsNone(zero_inc_sav["savings_rate"])
        self.assertEqual(zero_inc_sav["monthly_spending"], 400.0)
        self.assertIn("income is zero", zero_inc_sav["note"])

        zero_inc_budget = generate_budget_recommendations(9202, 2026, 10)
        self.assertIn("zero or unavailable", zero_inc_budget["recommendations"][0])

        empty_comp = compare_monthly_spending(9203, 2026, 10)
        self.assertEqual(empty_comp["trend"], "NO_TRANSACTIONS")
        empty_sav = calculate_savings_rate(9203, 2026, 10)
        self.assertFalse(empty_sav["has_transactions"])
        self.assertIsNone(empty_sav["savings_rate"])

        # Customer isolation: Alice's Amazon/CourseCo never appear in zero-income or empty customer
        self.assertEqual(get_category_breakdown(9203), [])
        self.assertEqual([c["category"] for c in get_category_breakdown(9202)], ["GROCERIES"])
        self.assertEqual(find_large_transactions(9201, threshold=100), [
            item for item in find_large_transactions(9201, threshold=100) if item["category"] == "EDUCATION"
        ])
        self.assertEqual(detect_unusual_spending(9203, 2026, 10), [])


if __name__ == "__main__":
    unittest.main()

