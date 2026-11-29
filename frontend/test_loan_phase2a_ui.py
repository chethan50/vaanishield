"""Phase 2A UI tests for Loan Management: View Repayment Schedule expander, generation, stale regeneration, and no Pay EMI."""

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
from services import banking_service, database, loan_schedule_service
from services.rate_limiter import reset_rate_limits
from services.seed_data import seed_database


class LoanPhase2AUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "loans_phase2a_ui.sqlite3"
        db_patch = patch.object(database, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)

        self.arjun_pw = "LoanPhase2A$Arjun#901"
        self.priya_pw = "LoanPhase2A$Priya#902"
        self.rahul_pw = "LoanPhase2A$Rahul#903"
        env_patch = patch.dict(os.environ, {
            "VAANISHIELD_DEMO_SESSION_SECRET": "loan-phase2a-ui-test-secret-32-bytes",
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

    def _all_text(self) -> str:
        parts = [str(m.value) for m in self.at.markdown]
        parts.extend(str(c.value) for c in self.at.caption)
        parts.extend(str(i.value) for i in self.at.info)
        parts.extend(str(w.value) for w in self.at.warning)
        parts.extend(str(e.value) for e in self.at.error)
        return "\n".join(parts)

    def test_generate_and_view_repayment_schedule_and_no_pay_emi(self):
        self._sign_in("arjun@example.com", self.arjun_pw)
        self._go_to_loans()

        expander_labels = [exp.label for exp in self.at.expander]
        self.assertTrue(any(lbl.startswith("View Repayment Schedule") for lbl in expander_labels))

        button_labels = [btn.label for btn in self.at.button]
        self.assertIn("Generate Repayment Schedule", button_labels)
        self.assertFalse(any("pay emi" in lbl.lower() for lbl in button_labels))

        gen_btn = next(b for b in self.at.button if b.label == "Generate Repayment Schedule")
        gen_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        rendered = self._all_text()
        self.assertIn("projected", rendered.lower())
        self.assertGreaterEqual(len(self.at.dataframe), 1)
        self.assertFalse(any("pay emi" in b.label.lower() for b in self.at.button))

    def test_stale_schedule_warning_and_regenerate_button(self):
        arjun_loan_ref = banking_service.get_loan_details("demo-arjun")[0]["loan_ref"]
        loan_schedule_service.generate_loan_repayment_schedule("demo-arjun", arjun_loan_ref)

        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE loans
                SET interest_rate = 9.10
                WHERE account_id = (SELECT account_id FROM accounts WHERE account_number = 'VS10000001')
                """
            )
            conn.commit()
        finally:
            conn.close()

        self._sign_in("arjun@example.com", self.arjun_pw)
        self._go_to_loans()

        rendered = self._all_text()
        self.assertIn("changed", rendered.lower())

        regen_btn = next(b for b in self.at.button if b.label == "Regenerate Schedule")
        regen_btn.click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        updated_state = loan_schedule_service.get_loan_repayment_schedule("demo-arjun", arjun_loan_ref)
        self.assertEqual(updated_state["schedule"]["schedule_version"], 2)
        self.assertFalse(updated_state["schedule"]["is_stale"])

    def test_unavailable_schedule_state_handled_cleanly(self):
        conn = database.get_connection()
        try:
            conn.execute(
                """
                UPDATE loans
                SET remaining_tenure_months = NULL
                WHERE account_id = (SELECT account_id FROM accounts WHERE account_number = 'VS10000002')
                """
            )
            conn.commit()
        finally:
            conn.close()

        self._sign_in("priya@example.com", self.priya_pw)
        self._go_to_loans()

        rendered = self._all_text()
        self.assertIn("remaining_tenure_months", rendered)
        self.assertFalse(any(b.label == "Generate Repayment Schedule" for b in self.at.button))


if __name__ == "__main__":
    unittest.main()
