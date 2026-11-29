"""Phase 2B UI tests for Loan Management: EMI payment challenge, confirmation, history, cancel, and error handling."""

import contextlib
from decimal import Decimal
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend import auth, main
from services import database
from services.rate_limiter import reset_rate_limits
from services.seed_data import seed_database


class LoanPhase2BUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "loans_phase2b_ui.sqlite3"
        db_patch = patch.object(database, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)

        self.arjun_pw = "LoanPhase2B$Arjun#901"
        self.priya_pw = "LoanPhase2B$Priya#902"
        self.rahul_pw = "LoanPhase2B$Rahul#903"
        env_patch = patch.dict(os.environ, {
            "VAANISHIELD_DEMO_SESSION_SECRET": "loan-phase2b-ui-test-secret-32-bytes",
            "VAANISHIELD_DEMO_COOKIE_SECURE": "false",
            "VAANISHIELD_DEMO_ARJUN_PASSWORD": self.arjun_pw,
            "VAANISHIELD_DEMO_PRIYA_PASSWORD": self.priya_pw,
            "VAANISHIELD_DEMO_RAHUL_PASSWORD": self.rahul_pw,
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)
        reset_rate_limits()
        self.addCleanup(reset_rate_limits)

        with contextlib.redirect_stdout(io.StringIO()):
            database.initialize_database()
            seed_database()

        overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        self.addCleanup(main.app.dependency_overrides.update, overrides)
        self.addCleanup(main.app.dependency_overrides.clear)

        def local_session():
            client = TestClient(main.app)
            self.addCleanup(client.close)
            return client

        session_patch = patch("frontend.api_client.requests.Session", side_effect=local_session)
        session_patch.start()
        self.addCleanup(session_patch.stop)
        self.at = AppTest.from_file(str(Path(__file__).with_name("app.py")))

    def _sign_in(self, email: str, password: str):
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))
        email_input = next(t for t in self.at.text_input if t.key == "signin_email_field")
        pw_input = next(t for t in self.at.text_input if t.key == "signin_password_field")
        email_input.set_value(email)
        pw_input.set_value(password)
        sign_in_btn = self.at.button(key="signin_submit_button")
        sign_in_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

    def _go_to_loans(self):
        self.at.session_state["main_feature"] = "Banking Information"
        self.at.session_state["subfeature_banking_information"] = "Loans"
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

    def _arjun_balance(self) -> Decimal:
        with contextlib.closing(database.get_connection()) as conn:
            row = conn.execute(
                "SELECT balance FROM accounts WHERE customer_id = 1 ORDER BY account_id LIMIT 1"
            ).fetchone()
            return Decimal(str(row["balance"]))

    def test_emi_payment_challenge_confirm_history_and_reconciliation(self):
        self._sign_in("arjun@example.com", self.arjun_pw)
        self._go_to_loans()

        gen_btn = next(b for b in self.at.button if b.label == "Generate Repayment Schedule")
        gen_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        initial_balance = self._arjun_balance()
        prep_btn = next(b for b in self.at.button if b.label == "Review & Prepare EMI Payment")
        prep_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        # Balance must remain unchanged before explicit confirmation.
        self.assertEqual(self._arjun_balance(), initial_balance)
        button_labels = [b.label for b in self.at.button]
        self.assertIn("Confirm & Pay EMI", button_labels)
        self.assertIn("Cancel", button_labels)

        confirm_btn = next(b for b in self.at.button if b.label == "Confirm & Pay EMI")
        confirm_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        success_msgs = [str(s.value) for s in self.at.success]
        self.assertTrue(
            any("Transaction Ref" in msg and "Updated Account Balance" in msg for msg in success_msgs),
            f"Expected payment success banner with Transaction Ref & Updated Account Balance, got: {success_msgs}",
        )

        # Balance decreased by exact installment #1 amount.
        with contextlib.closing(database.get_connection()) as conn:
            rep = conn.execute(
                """
                SELECT lr.emi_amount, lr.status, lrp.payment_ref
                FROM loan_repayments lr
                LEFT JOIN loan_repayment_payments lrp ON lrp.repayment_id = lr.repayment_id
                WHERE lr.installment_number = 1
                ORDER BY lr.repayment_id LIMIT 1
                """
            ).fetchone()
            self.assertEqual(rep["status"], "PAID")
            self.assertIsNotNone(rep["payment_ref"])
            expected_balance = initial_balance - Decimal(str(rep["emi_amount"]))
        self.assertEqual(self._arjun_balance(), expected_balance)

        # Verified EMI Payment History dataframe should include the completed payment.
        self.assertGreaterEqual(len(self.at.dataframe), 2)
        history_df = self.at.dataframe[-1].value
        self.assertIn("Payment Ref", list(history_df.columns))
        self.assertIn("Transaction Ref", list(history_df.columns))
        self.assertEqual(len(history_df), 1)

    def test_emi_payment_cancel_and_insufficient_balance_error(self):
        self._sign_in("arjun@example.com", self.arjun_pw)
        self._go_to_loans()

        gen_btn = next(b for b in self.at.button if b.label == "Generate Repayment Schedule")
        gen_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        initial_balance = self._arjun_balance()
        prep_btn = next(b for b in self.at.button if b.label == "Review & Prepare EMI Payment")
        prep_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        cancel_btn = next(b for b in self.at.button if b.label == "Cancel")
        cancel_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))
        self.assertEqual(self._arjun_balance(), initial_balance)
        self.assertNotIn("Confirm & Pay EMI", [b.label for b in self.at.button])

        # Drain balance below EMI amount and try preparing payment -> safe error, no false success.
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE accounts SET balance = 1.0 WHERE customer_id = 1")
            conn.commit()

        prep_btn = next(b for b in self.at.button if b.label == "Review & Prepare EMI Payment")
        prep_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        error_msgs = [str(e.value) for e in self.at.error]
        self.assertTrue(
            any("insufficient" in msg.lower() for msg in error_msgs),
            f"Expected insufficient balance error, got: {error_msgs}",
        )
        self.assertEqual(self._arjun_balance(), Decimal("1.0"))
        self.assertFalse(any("Transaction Ref" in str(s.value) for s in self.at.success))


if __name__ == "__main__":
    unittest.main()

