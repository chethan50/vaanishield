"""Phase 3B UI tests for Repayment Intelligence section on the Loans page."""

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


class LoanPhase3BUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "loans_phase3b_ui.sqlite3"
        db_patch = patch.object(database, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)

        self.arjun_pw = "LoanPhase3B$Arjun#901"
        self.priya_pw = "LoanPhase3B$Priya#902"
        self.rahul_pw = "LoanPhase3B$Rahul#903"
        env_patch = patch.dict(os.environ, {
            "VAANISHIELD_DEMO_SESSION_SECRET": "loan-phase3b-ui-test-secret-32-bytes",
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

    def _login_as_arjun_loans(self) -> AppTest:
        at = AppTest.from_file(str(Path(__file__).with_name("app.py")))
        at.run(timeout=15)
        self.assertFalse(at.exception, str(at.exception))
        email_input = next(t for t in at.text_input if t.key == "signin_email_field")
        pw_input = next(t for t in at.text_input if t.key == "signin_password_field")
        email_input.set_value("arjun@example.com")
        pw_input.set_value(self.arjun_pw)
        at.button(key="signin_submit_button").click()
        at.run(timeout=15)
        self.assertFalse(at.exception, str(at.exception))
        at.session_state["main_feature"] = "Banking Information"
        at.session_state["subfeature_banking_information"] = "Loans"
        at.run(timeout=15)
        self.assertFalse(at.exception, str(at.exception))
        return at

    def test_repayment_intelligence_renders_on_loans_page(self):
        at = self._login_as_arjun_loans()
        markdown_text = "\n".join(m.value for m in at.markdown)
        self.assertIn("Repayment Intelligence", markdown_text)
        warning_text = "\n".join(w.value for w in at.warning)
        self.assertIn("INSUFFICIENT_DATA", warning_text)
        self.assertIn("Data-quality warning:", warning_text)
        metric_labels = {m.label for m in at.metric}
        self.assertIn("Monthly EMI Burden", metric_labels)
        self.assertIn("Due 30 / 60 / 90 Days", metric_labels)
        self.assertIn("Verified On-Time Rate", metric_labels)
        self.assertIn("Concentration / Clusters", metric_labels)
        expander_labels = {e.label for e in at.expander}
        self.assertIn("Evidence-Based Repayment Recommendations", expander_labels)


if __name__ == "__main__":
    unittest.main()
