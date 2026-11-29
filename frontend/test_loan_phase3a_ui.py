"""Phase 3A UI tests for Loan Health Analysis section on the Loans page."""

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


class LoanPhase3AUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "loans_phase3a_ui.sqlite3"
        db_patch = patch.object(database, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)

        self.arjun_pw = "LoanPhase3A$Arjun#901"
        self.priya_pw = "LoanPhase3A$Priya#902"
        self.rahul_pw = "LoanPhase3A$Rahul#903"
        env_patch = patch.dict(os.environ, {
            "VAANISHIELD_DEMO_SESSION_SECRET": "loan-phase3a-ui-test-secret-32-bytes",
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
        self.at.button(key="signin_submit_button").click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

    def _go_to_loans(self):
        self.at.session_state["main_feature"] = "Banking Information"
        self.at.session_state["subfeature_banking_information"] = "Loans"
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

    def test_loan_health_renders_missing_schedule_generated_schedule_and_warning(self):
        self._sign_in("arjun@example.com", self.arjun_pw)
        self._go_to_loans()

        # Initially no schedule -> INSUFFICIENT_DATA banner + Loan Health Analysis metrics
        markdowns = "\n".join(str(m.value) for m in self.at.markdown)
        self.assertIn("Loan Health Analysis", markdowns)
        info_msgs = "\n".join(str(i.value) for i in self.at.info)
        self.assertIn("INSUFFICIENT_DATA", info_msgs)
        metric_labels = [m.label for m in self.at.metric]
        self.assertIn("Total Outstanding Principal", metric_labels)
        self.assertIn("Principal Repaid (Actual)", metric_labels)
        self.assertIn("Interest Paid (Actual)", metric_labels)
        self.assertIn("Projected Next 90 Days", metric_labels)
        self.assertTrue(any(e.label == "Per-Loan Health Breakdown" for e in self.at.expander))

        # Generate repayment schedule -> Loan Health updates cleanly
        next(b for b in self.at.button if b.label == "Generate Repayment Schedule").click()
        self.at.run(timeout=15)
        self.assertFalse(self.at.exception, str(self.at.exception))

        # Introduce data inconsistency -> Data-quality warning rendered visibly
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE loans SET outstanding_amount = outstanding_amount + 2500.0 WHERE loan_id = 1")
            conn.commit()
        self._go_to_loans()
        warnings = "\n".join(str(w.value) for w in self.at.warning)
        self.assertIn("Data-quality warning:", warnings)


if __name__ == "__main__":
    unittest.main()

