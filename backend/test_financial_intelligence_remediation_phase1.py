import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from services.agent_tools import execute_tool
from services.assistant_service import RuleBasedIntentRouter, _required_tools_for_question
from services.database import DEMO_CUSTOMER_KEYS, get_connection, initialize_database
from services.database_test_isolation import test_execution, validate_database_path
from services.financial_advisor import calculate_savings_rate, compare_monthly_spending
from services.principal import CustomerPrincipal
from services.transaction_intelligence_assistant import transaction_turn


def _seed_two_customers():
    initialize_database()
    conn = get_connection()
    try:
        arjun_key = DEMO_CUSTOMER_KEYS["arjun@example.com"]
        priya_key = DEMO_CUSTOMER_KEYS["priya@example.com"]
        arjun_row = conn.execute(
            "SELECT customer_id FROM customers WHERE customer_key = ? OR email = 'arjun@example.com'",
            (arjun_key,),
        ).fetchone()
        priya_row = conn.execute(
            "SELECT customer_id FROM customers WHERE customer_key = ? OR email = 'priya@example.com'",
            (priya_key,),
        ).fetchone()
        if arjun_row is None:
            conn.execute(
                "INSERT INTO customers (customer_key, name, email, phone, monthly_income) "
                "VALUES (?, 'Arjun Sharma', 'arjun@example.com', '9999999101', 75000.0)",
                (arjun_key,),
            )
            arjun_id = conn.execute("SELECT customer_id FROM customers WHERE customer_key = ?", (arjun_key,)).fetchone()[0]
        else:
            arjun_id = arjun_row[0]
        if priya_row is None:
            conn.execute(
                "INSERT INTO customers (customer_key, name, email, phone, monthly_income) "
                "VALUES (?, 'Priya Nair', 'priya@example.com', '9999999102', 90000.0)",
                (priya_key,),
            )
            priya_id = conn.execute("SELECT customer_id FROM customers WHERE customer_key = ?", (priya_key,)).fetchone()[0]
        else:
            priya_id = priya_row[0]

        arjun_acc = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ?", (arjun_id,)).fetchone()
        if arjun_acc is None:
            conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance) "
                "VALUES (?, 'ACC-ARJUN-REM', 'SAVINGS', 150000.0)",
                (arjun_id,),
            )
            arjun_acc_id = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ?", (arjun_id,)).fetchone()[0]
        else:
            arjun_acc_id = arjun_acc[0]

        priya_acc = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ?", (priya_id,)).fetchone()
        if priya_acc is None:
            conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance) "
                "VALUES (?, 'ACC-PRIYA-REM', 'SAVINGS', 200000.0)",
                (priya_id,),
            )
            priya_acc_id = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ?", (priya_id,)).fetchone()[0]
        else:
            priya_acc_id = priya_acc[0]

        # Ensure clean Nov 2026 (0 txs) and known Oct 2026 / Aug 2026 transactions
        conn.execute("DELETE FROM transactions WHERE account_id IN (?, ?) AND strftime('%Y-%m', transaction_date) = '2026-11'", (arjun_acc_id, priya_acc_id))
        if not conn.execute("SELECT 1 FROM transactions WHERE account_id = ? AND strftime('%Y-%m', transaction_date) = '2026-10'", (arjun_acc_id,)).fetchone():
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, category, merchant, description, transaction_date, status) "
                "VALUES (?, 'DEBIT', 24538.0, 'SHOPPING', 'Amazon', 'Oct shopping', '2026-10-15T10:00:00', 'SUCCESS')",
                (arjun_acc_id,),
            )
        if not conn.execute("SELECT 1 FROM transactions WHERE account_id = ? AND strftime('%Y-%m', transaction_date) = '2026-08'", (priya_acc_id,)).fetchone():
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, category, merchant, description, transaction_date, status) "
                "VALUES (?, 'DEBIT', 12000.0, 'FOOD', 'Swiggy', 'Aug dining', '2026-08-12T12:00:00', 'SUCCESS')",
                (priya_acc_id,),
            )
        conn.commit()
        return arjun_id, priya_id
    finally:
        conn.close()


class FinancialIntelligenceRemediationPhase1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.arjun_id, cls.priya_id = _seed_two_customers()

    def test_explicit_november_2026_zero_transactions_not_fabricated(self):
        comp = compare_monthly_spending(self.arjun_id, 2026, 11)
        self.assertEqual(comp["current_month"], "2026-11")
        self.assertFalse(comp["current_has_transactions"])
        self.assertEqual(comp["trend"], "NO_TRANSACTIONS")
        self.assertIsNone(comp["percentage_change"])
        self.assertIn("No recorded transactions", comp["note"])

        sav = calculate_savings_rate(self.arjun_id, 2026, 11)
        self.assertEqual(sav["period"], "2026-11")
        self.assertFalse(sav["has_transactions"])
        self.assertIsNone(sav["savings_rate"])
        self.assertIsNone(sav["estimated_savings"])
        self.assertIn("No recorded transactions", sav["note"])

    def test_unspecified_period_defaults_to_latest_customer_period(self):
        now = datetime.now(timezone.utc)
        arjun = CustomerPrincipal(
            customer_key=DEMO_CUSTOMER_KEYS["arjun@example.com"],
            session_id=uuid4(),
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )
        priya = CustomerPrincipal(
            customer_key=DEMO_CUSTOMER_KEYS["priya@example.com"],
            session_id=uuid4(),
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )

        arjun_sav = execute_tool("calculate_savings_rate", arjun, {})
        self.assertEqual(arjun_sav["period"], "2026-10")
        self.assertTrue(arjun_sav["has_transactions"])
        self.assertGreater(arjun_sav["monthly_spending"], 0)

        priya_comp = execute_tool("compare_monthly_spending", priya, {})
        self.assertRegex(priya_comp["current_month"], r"^2026-\d{2}$")
        self.assertNotEqual(priya_comp["current_month"], "2026-11")

    def test_six_financial_intents_en_hi_kn_routing(self):
        router = RuleBasedIntentRouter()
        cases = [
            # A: spending this month
            ("How much did I spend this month?", "get_monthly_transaction_summary", "get_monthly_transaction_summary"),
            ("इस महीने मैंने कितना खर्च किया?", "get_monthly_transaction_summary", "get_monthly_transaction_summary"),
            ("ಈ ತಿಂಗಳು ನಾನು ಎಷ್ಟು ಖರ್ಚು ಮಾಡಿದ್ದೇನೆ?", "get_monthly_transaction_summary", "get_monthly_transaction_summary"),
            # B: where spending most
            ("Where am I spending most of my money?", "get_category_breakdown", "get_category_breakdown"),
            ("मेरा सबसे ज़्यादा पैसा कहाँ खर्च हो रहा है?", "get_category_breakdown", "get_category_breakdown"),
            ("ನನ್ನ ಹಣ ಹೆಚ್ಚು ಎಲ್ಲಿ ಖರ್ಚಾಗುತ್ತಿದೆ?", "get_category_breakdown", "get_category_breakdown"),
            # C: how much can I save
            ("How much money can I save based on my spending?", "calculate_savings_rate", "calculate_savings_rate"),
            ("मेरे खर्च के अनुसार मैं कितने पैसे बचा सकता हूँ?", "calculate_savings_rate", "calculate_savings_rate"),
            ("ನನ್ನ ಖರ್ಚಿನ ಆಧಾರದ ಮೇಲೆ ನಾನು ಎಷ್ಟು ಹಣ ಉಳಿಸಬಹುದು?", "calculate_savings_rate", "calculate_savings_rate"),
            # D: financial improvements
            ("What financial improvements do you recommend?", "generate_budget_recommendations", "generate_budget_recommendations"),
            ("आप कौन से वित्तीय सुधार सुझाते हैं?", "generate_budget_recommendations", "generate_budget_recommendations"),
            ("ನೀವು ಯಾವ ಹಣಕಾಸು ಸುಧಾರಣೆಗಳನ್ನು ಶಿಫಾರಸು ಮಾಡುತ್ತೀರಿ?", "generate_budget_recommendations", "generate_budget_recommendations"),
            # E: category increased most
            ("Which category has increased the most?", "detect_unusual_spending", "detect_unusual_spending"),
            ("किस श्रेणी में सबसे ज़्यादा बढ़ोतरी हुई है?", "detect_unusual_spending", "detect_unusual_spending"),
            ("ಯಾವ ವಿಭಾಗದಲ್ಲಿ ಅತಿ ಹೆಚ್ಚು ಹೆಚ್ಚಳವಾಗಿದೆ?", "detect_unusual_spending", "detect_unusual_spending"),
            # F: financial health summary
            ("Give me a summary of my financial health.", "generate_financial_advisory_report", "generate_financial_advisory_report"),
            ("मेरी वित्तीय स्थिति का सारांश दें।", "generate_financial_advisory_report", "generate_financial_advisory_report"),
            ("ನನ್ನ ಹಣಕಾಸು ಸ್ಥಿತಿಯ ಸಾರಾಂಶ ನೀಡಿ.", "generate_financial_advisory_report", "generate_financial_advisory_report"),
        ]
        for query, expected_router_tool, expected_detected_tool in cases:
            _, _, tool_name, args = router.route(query)
            self.assertEqual(tool_name, expected_router_tool, f"Router mismatch for: {query}")
            detected = _required_tools_for_question(query)
            self.assertIn(expected_detected_tool, detected, f"Detected tools mismatch for: {query} -> {detected}")
            if expected_router_tool in {
                "calculate_savings_rate",
                "generate_budget_recommendations",
                "detect_unusual_spending",
                "generate_financial_advisory_report",
            }:
                self.assertEqual(args, {}, f"Expected omitted year/month for {query}, got {args}")

        # Also verify transaction_turn handles A cleanly in EN/HI/KN
        now = datetime.now(timezone.utc)
        arjun = CustomerPrincipal(
            customer_key=DEMO_CUSTOMER_KEYS["arjun@example.com"],
            session_id=uuid4(),
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )
        for q, lang in (
            ("How much did I spend this month?", "en-IN"),
            ("इस महीने मैंने कितना खर्च किया?", "hi-IN"),
            ("ಈ ತಿಂಗಳು ನಾನು ಎಷ್ಟು ಖರ್ಚು ಮಾಡಿದ್ದೇನೆ?", "kn-IN"),
        ):
            res = transaction_turn(arjun, q, lang, execute_tool)
            self.assertIsNotNone(res, f"transaction_turn returned None for {q}")

    def test_no_hijack_of_scam_loan_card_or_payment_workflows(self):
        router = RuleBasedIntentRouter()
        self.assertEqual(router.route("Check if this SMS is a scam: click link for KYC")[2], "assess_current_scam_message" if False else "message_assessment")
        self.assertEqual(router.route("How healthy is my loan?")[2], "get_loan_health")
        self.assertEqual(router.route("What is my debit card status?")[2], "get_card_details")
        self.assertEqual(router.route("Investigate transaction TR-123")[2], "confirmation_required")

    def test_scratch_and_evaluate_scripts_fail_closed_without_isolated_db(self):
        with patch.object(sys, "argv", ["scratch/evaluate_financial_intelligence.py"]), \
             patch.object(sys, "orig_argv", ["python", "scratch/evaluate_financial_intelligence.py"]), \
             patch.dict(os.environ, {}, clear=True):
            import services.database_test_isolation as dti
            prev_active = dti._active
            prev_default = dti._default
            prev_root = dti._root
            try:
                dti._active = False
                dti._default = None
                dti._root = None
                self.assertTrue(test_execution())
                with self.assertRaises(RuntimeError):
                    validate_database_path(Path("data/vaanishield.db").resolve())
            finally:
                dti._active = prev_active
                dti._default = prev_default
                dti._root = prev_root


if __name__ == "__main__":
    unittest.main()
