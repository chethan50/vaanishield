"""Real Streamlit account workflow backed by an isolated authenticated API."""

from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from backend.test_account_provisioning import ProvisioningFixture
from frontend.api_client import APIError, VaaniShieldAPI


class AccountProvisioningUITests(ProvisioningFixture, unittest.TestCase):
    def app(self, subfeature):
        self.login()
        api = VaaniShieldAPI("http://testserver", session=self.client)
        at = AppTest.from_file(str(Path(__file__).with_name("app.py")))
        initial_state = {
            "api_client": api, "authenticated": True,
            "customer": {"customer_key": "demo-arjun", "display_name": "Arjun"},
            "session_validated_at": datetime.now(timezone.utc),
            "main_feature": "Account Opening Assistant",
            "subfeature_account_opening_assistant": subfeature,
        }
        for key, value in initial_state.items():
            at.session_state[key] = value
        at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        return at, api

    def test_submit_approve_provision_and_view_real_account_in_accounts(self):
        ref, _ = self.submitted(submit=False)
        at, _ = self.app("Review & Submit")
        at.button(key="review-confirm-submit-btn").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        at.button(key="review-go-track-btn").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        at.button(key=f"track-approve-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        at.button(key=f"track-provision-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(any("opened successfully" in item.value for item in at.success))
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 2)
        at.button(key=f"track-accounts-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(at.session_state["main_feature"], "Banking Information")
        self.assertEqual(at.session_state["subfeature_banking_information"], "Accounts")
        records = at.dataframe[0].value.to_dict("records")
        new_account = next(item for item in records if item["Application"] == ref)
        self.assertEqual(new_account["Status"], "ACTIVE")
        self.assertNotEqual(new_account["Opened"], "Not recorded")
        self.assertEqual(new_account["Account Type"], "SAVINGS")

    def test_provisioning_failure_shows_error_without_success_and_allows_retry(self):
        ref, _ = self.submitted()
        self.approve(ref)
        at, api = self.app("Track Applications")
        with patch.object(api, "provision_account_application", side_effect=APIError(500, "Account creation could not be completed.")):
            at.button(key=f"track-provision-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(any("Account creation could not be completed" in item.value for item in at.error))
        self.assertFalse(at.success)
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        at.button(key=f"track-provision-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(any("opened successfully" in item.value for item in at.success))

    def test_lifecycle_api_client_rejects_invalid_reference_before_network_io(self):
        api = VaaniShieldAPI("http://testserver", session=self.client)
        for call in (api.approve_account_application, api.provision_account_application):
            with self.assertRaises(ValueError):
                call("../../other-customer", confirmed=True)

    def test_old_chat_review_does_not_offer_submission_after_approval_or_provisioning(self):
        from frontend.components.account_application_chat import render_application_review
        from services.account_application_assistant import _ready_for_review
        self.login()
        api = VaaniShieldAPI("http://testserver", session=self.client)
        ref, _ = self.submitted()
        self.approve(ref)
        for provisioned in (False, True):
            if provisioned:
                self.provision(ref)
            st = MagicMock()
            st.button.return_value = False
            render_application_review(st, api, {}, ref, "old-review")
            self.assertFalse(_ready_for_review(api.get_account_application(ref)))
            self.assertFalse(any(call.args[0] == "Go to Review & Submit" for call in st.button.call_args_list))
            self.assertEqual(st.success.called, provisioned)


if __name__ == "__main__":
    unittest.main()
