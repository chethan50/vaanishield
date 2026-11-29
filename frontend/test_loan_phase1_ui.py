"""Phase 1 UI tests for Loan Management: no hardcoded fallbacks, NULL safety, and customer isolation."""

import contextlib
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


class LoanPhase1UITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "loans_phase1_ui.sqlite3"
        db_patch = patch.object(database, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)

        self.arjun_pw = "LoanPhase1$Arjun#901"
        self.priya_pw = "LoanPhase1$Priya#902"
        self.rahul_pw = "LoanPhase1$Rahul#903"
        env_patch = patch.dict(os.environ, {
            "VAANISHIELD_DEMO_SESSION_SECRET": "loan-phase1-ui-test-secret-32-bytes",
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

    def _rendered_markdown(self) -> str:
        return "\n".join(str(m.value) for m in self.at.markdown)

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

    def test_null_loan_fields_never_render_arjun_hardcoded_fallbacks(self):
        # Null out Priya's extended loan fields in the isolated DB to simulate incomplete data
        conn = database.get_connection()
        conn.execute(
            """
            UPDATE loans
            SET monthly_emi = NULL, remaining_tenure_months = NULL, next_emi_date = NULL
            WHERE account_id = (SELECT account_id FROM accounts WHERE account_number = 'VS10000002')
            """
        )
        conn.commit()
        conn.close()

        # Patch banking_service.get_loan_details to return raw NULL monthly_emi as well,
        # ensuring frontend handles NULL EMI without fabricating ₹13,080.00
        with patch("backend.customer_routes.get_loan_details", return_value=[{
            "loan_ref": "VSL-ABCDEF1234567890ABCDEF12",
            "loan_type": "HOME",
            "principal_amount": 2500000.0,
            "interest_rate": 8.5,
            "tenure_months": 240,
            "outstanding_amount": 2300000.0,
            "status": "ACTIVE",
            "monthly_emi": None,
            "remaining_tenure_months": None,
            "next_emi_date": None,
            "completion_date": None,
        }]):
            self._sign_in("priya@example.com", self.priya_pw)
            self._go_to_loans()
            rendered = self._rendered_markdown()

        self.assertIn("HOME LOAN", rendered)
        self.assertIn("Repayment date not configured", rendered)
        self.assertIn("EMI information unavailable", rendered)
        self.assertNotIn("05 Dec 2026", rendered)
        self.assertNotIn("₹13,080.00", rendered)

    def test_closed_loan_null_fields_never_render_hardcoded_completion_date(self):
        with patch("backend.customer_routes.get_loan_details", return_value=[{
            "loan_ref": "VSL-111122223333444455556666",
            "loan_type": "PERSONAL",
            "principal_amount": 200000.0,
            "interest_rate": 12.0,
            "tenure_months": 36,
            "outstanding_amount": 0.0,
            "status": "CLOSED",
            "monthly_emi": 0.0,
            "remaining_tenure_months": 0,
            "next_emi_date": None,
            "completion_date": None,
        }]):
            self._sign_in("rahul@example.com", self.rahul_pw)
            self._go_to_loans()
            rendered = self._rendered_markdown()

        self.assertIn("PERSONAL LOAN", rendered)
        self.assertIn("Completion date not available", rendered)
        self.assertNotIn("15 Aug 2025", rendered)
        self.assertNotIn("05 Dec 2026", rendered)
        self.assertNotIn("₹13,080.00", rendered)

    def test_customer_switching_and_sign_out_isolate_loan_data(self):
        self._sign_in("arjun@example.com", self.arjun_pw)
        self._go_to_loans()
        arjun_rendered = self._rendered_markdown()
        self.assertIn("EDUCATION LOAN", arjun_rendered)
        self.assertIn("2026-12-05", arjun_rendered)
        self.assertNotIn("HOME LOAN", arjun_rendered)

        # Sign out
        self.at.button(key="sidebar_sign_out").click().run(timeout=30)
        self.assertFalse(self.at.exception, str(self.at.exception))
        self.assertFalse(self.at.session_state["authenticated"])

        # Sign in as Priya Nair
        self._sign_in("priya@example.com", self.priya_pw)
        self._go_to_loans()
        priya_rendered = self._rendered_markdown()
        self.assertIn("HOME LOAN", priya_rendered)
        self.assertIn("2026-12-10", priya_rendered)
        self.assertNotIn("EDUCATION LOAN", priya_rendered)
        self.assertNotIn("2026-12-05", priya_rendered)
        self.assertNotIn("05 Dec 2026", priya_rendered)


if __name__ == "__main__":
    unittest.main()
