"""Exercise the real Streamlit login/logout UI against an isolated local API."""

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
from frontend.api_client import APIError
from services import database
from services.rate_limiter import reset_rate_limits
from services.seed_data import seed_database


class SignOutUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        db_patch = patch.object(database, "DB_PATH", Path(temporary.name) / "logout.sqlite3")
        db_patch.start()
        self.addCleanup(db_patch.stop)
        self.password = "LogoutFixture$Arjun#901"
        env_patch = patch.dict(os.environ, {
            "VAANISHIELD_DEMO_SESSION_SECRET": "logout-ui-test-secret-at-least-32-bytes",
            "VAANISHIELD_DEMO_COOKIE_SECURE": "false",
            "VAANISHIELD_DEMO_ARJUN_PASSWORD": self.password,
            "VAANISHIELD_DEMO_PRIYA_PASSWORD": "LogoutFixture$Priya#902",
            "VAANISHIELD_DEMO_RAHUL_PASSWORD": "LogoutFixture$Rahul#903",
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

        # Keep the production HTTP client and API routes; replace only network IO.
        def local_session():
            client = TestClient(main.app)
            self.addCleanup(client.close)
            return client

        session_patch = patch("frontend.api_client.requests.Session", side_effect=local_session)
        session_patch.start()
        self.addCleanup(session_patch.stop)
        self.at = AppTest.from_file(str(Path(__file__).with_name("app.py")))

    def assert_no_exception(self):
        self.assertFalse(self.at.exception, str(self.at.exception))

    def login(self):
        self.at.text_input(key="signin_email_field").set_value("arjun@example.com")
        self.at.text_input(key="signin_password_field").set_value(self.password)
        self.at.button(key="signin_submit_button").click()
        self.at.run(timeout=30)
        self.assert_no_exception()
        self.assertTrue(self.at.session_state["authenticated"])
        self.assertEqual(self.at.session_state["customer"]["customer_key"], "demo-arjun")

    def check_logout_and_relogin(self, wake_enabled):
        self.at.run(timeout=30)
        self.assert_no_exception()
        self.login()
        self.at.toggle(key="wake_word_auto_enabled").set_value(wake_enabled).run(timeout=30)
        self.assert_no_exception()
        self.assertEqual(self.at.session_state["wake_word_auto_enabled"], wake_enabled)
        old_api = self.at.session_state["api_client"]
        old_cookie = old_api.session.cookies.get(auth.SESSION_COOKIE_NAME)
        old_scope = self.at.session_state["voice_session_scope"]
        self.at.session_state["conversation_id"] = "private-conversation"
        self.at.session_state["conversation_messages"] = [{"text": "private message"}]
        self.at.session_state["assistant_conversations"] = [{"title": "private title"}]
        self.at.session_state["pending_card_block"] = {"private-card": "confirmation"}
        self.at.session_state["pending_attachments"] = [{"attachment_id": "private-file"}]

        self.at.button(key="sidebar_sign_out").click().run(timeout=30)
        self.assert_no_exception()
        state = self.at.session_state
        self.assertFalse(state["authenticated"])
        self.assertIsNone(state["customer"])
        self.assertIsNone(state["session_validated_at"])
        self.assertIsNone(state["conversation_id"])
        self.assertEqual(state["conversation_messages"], [])
        self.assertEqual(state["assistant_conversations"], [])
        self.assertEqual(state["pending_card_block"], {})
        self.assertEqual(state["pending_attachments"], [])
        self.assertNotIn("voice_session_scope", state)
        self.assertIsNot(state["api_client"], old_api)
        self.assertFalse(state["api_client"].session.cookies)
        self.assertTrue(state["wake_word_auto_enabled"])
        self.assertEqual(self.at.text_input(key="signin_password_field").value, "")
        self.assertFalse(any(button.key == "sidebar_sign_out" for button in self.at.button))
        self.assertTrue(any("signed out securely" in item.value for item in self.at.success))
        with TestClient(main.app) as replay:
            replay.cookies.set(auth.SESSION_COOKIE_NAME, old_cookie, path=auth.SESSION_COOKIE_PATH)
            self.assertEqual(replay.get("/api/v1/auth/demo/session").status_code, 401)
            self.assertEqual(replay.get("/api/v1/me/cards").status_code, 401)

        self.at.run(timeout=30)
        self.assert_no_exception()
        self.assertFalse(state["authenticated"])
        self.login()
        self.assertNotEqual(self.at.session_state["voice_session_scope"], old_scope)
        self.assertTrue(self.at.toggle(key="wake_word_auto_enabled").value)
        self.at.button(key="sidebar_sign_out").click().run(timeout=30)
        self.assert_no_exception()
        self.assertFalse(self.at.session_state["authenticated"])

    def test_logout_with_wake_enabled_then_password_login(self):
        self.check_logout_and_relogin(True)

    def test_logout_with_wake_disabled_then_password_login(self):
        self.check_logout_and_relogin(False)

    def test_logout_api_failure_is_visible_and_can_be_retried(self):
        self.at.run(timeout=30)
        self.login()
        api = self.at.session_state["api_client"]
        with patch.object(api, "delete_demo_session", side_effect=APIError(503, "Unavailable")):
            self.at.button(key="sidebar_sign_out").click().run(timeout=30)
        self.assert_no_exception()
        self.assertTrue(self.at.session_state["authenticated"])
        self.assertIs(self.at.session_state["api_client"], api)
        self.assertTrue(any("Sign out could not be completed" in item.value for item in self.at.error))
        self.at.button(key="sidebar_sign_out").click().run(timeout=30)
        self.assert_no_exception()
        self.assertFalse(self.at.session_state["authenticated"])

    def test_revoked_session_signs_out_after_wake_widget_has_rendered(self):
        self.at.run(timeout=30)
        self.login()
        self.at.toggle(key="wake_word_auto_enabled").set_value(False).run(timeout=30)
        # Validation is still fresh, so the dashboard detects this 401 after
        # the sidebar toggle has been instantiated in the current run.
        self.at.session_state["api_client"].delete_demo_session()
        self.at.run(timeout=30)
        self.assert_no_exception()
        self.assertFalse(self.at.session_state["authenticated"])
        self.assertIsNone(self.at.session_state["customer"])
        self.assertTrue(self.at.session_state["wake_word_auto_enabled"])
        self.assertEqual(self.at.text_input(key="signin_password_field").value, "")
        self.login()


if __name__ == "__main__":
    unittest.main()
