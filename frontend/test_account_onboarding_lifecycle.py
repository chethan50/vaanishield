"""Real Streamlit AppTest verification for audit timeline, cancellation/discard, and onboarding controls."""

from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from backend.test_account_provisioning import ProvisioningFixture
from frontend.api_client import APIError, VaaniShieldAPI
from services import account_application_service as apps


class AccountOnboardingLifecycleUITests(ProvisioningFixture, unittest.TestCase):
    def app(self, subfeature):
        self.login()
        api = VaaniShieldAPI("http://testserver", session=self.client)
        at = AppTest.from_file(str(Path(__file__).with_name("app.py")))
        initial_state = {
            "api_client": api,
            "authenticated": True,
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

    def test_track_applications_inline_timeline_toggle_and_error_handling(self):
        ref, _ = self.submitted(submit=True)
        at, api = self.app("Track Applications")

        # Expanding timeline loads chronological PII-free events inline
        at.button(key=f"track-detail-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        markdown_text = " ".join(item.value for item in at.markdown)
        self.assertIn(f"Application Audit Timeline · `{ref}`", markdown_text)
        self.assertIn("SUBMITTED", markdown_text)

        # Collapsing timeline closes panel cleanly
        at.button(key=f"track-detail-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        collapsed_text = " ".join(item.value for item in at.markdown)
        self.assertNotIn(f"Application Audit Timeline · `{ref}`", collapsed_text)

        # API error on timeline shows explicit error message (never silent failure)
        at.session_state["account_application_timeline_ref"] = ref
        with patch.object(
            api,
            "get_account_application_timeline",
            side_effect=APIError(500, "Audit store unavailable"),
        ):
            at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(any("Unable to load audit timeline" in item.value for item in at.error))

    def test_track_applications_discard_draft_and_cancel_submitted_flows(self):
        # 1. Draft discard flow
        draft_ref = apps.start_application(self.arjun, "SAVINGS")["application_ref"]
        at, _ = self.app("Track Applications")
        at.button(key=f"track-cancel-open-{draft_ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))

        # Clicking confirm without checkbox warns cleanly
        at.button(key=f"track-cancel-confirm-btn-{draft_ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(any("Tick the confirmation checkbox" in item.value for item in at.warning))

        at.checkbox(key=f"track-cancel-confirm-chk-{draft_ref}").check()
        at.button(key=f"track-cancel-confirm-btn-{draft_ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(apps.get_application(self.arjun, draft_ref)["status"], "CANCELLED")

        # 2. Submitted application cancellation requires reason & removes approve action
        sub_ref, _ = self.submitted(submit=True)
        at2, _ = self.app("Track Applications")
        at2.button(key=f"track-cancel-open-{sub_ref}").click().run(timeout=30)
        self.assertFalse(at2.exception, str(at2.exception))
        at2.checkbox(key=f"track-cancel-confirm-chk-{sub_ref}").check()
        at2.button(key=f"track-cancel-confirm-btn-{sub_ref}").click().run(timeout=30)
        self.assertTrue(any("Provide a cancellation reason" in item.value for item in at2.warning))

        at2.text_input(key=f"track-cancel-reason-{sub_ref}").input("Need Salary account instead")
        at2.checkbox(key=f"track-cancel-confirm-chk-{sub_ref}").check()
        at2.button(key=f"track-cancel-confirm-btn-{sub_ref}").click().run(timeout=30)
        self.assertFalse(at2.exception, str(at2.exception))
        self.assertEqual(apps.get_application(self.arjun, sub_ref)["status"], "CANCELLED")
        self.assertFalse(any(b.key == f"track-approve-{sub_ref}" for b in at2.button))

    def test_open_new_account_otp_buttons_and_review_sections_render_cleanly(self):
        ref, _ = self.submitted(submit=False)
        at, _ = self.app("Open New Account")
        at.button(key=f"otp-request-btn-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        dev_otp = at.session_state["account_application_dev_otp"]
        self.assertIsNotNone(dev_otp)

        at.text_input(key=f"otp-code-input-{ref}").input(dev_otp["dev_otp_preview"])
        at.button(key=f"otp-verify-btn-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertTrue(apps.get_application(self.arjun, ref)["fields"]["mobile_verified"])

        at_review, _ = self.app("Review & Submit")
        headings = " ".join(item.value for item in at_review.markdown)
        for snippet in (
            "1. Account information",
            "2. Applicant information",
            "3. Address information",
            "4. Tax Declaration",
            "5. Officially Valid Document",
            "6. Product-Specific Profile",
            "7. Initial Funding Declaration",
            "8. Optional nominee summary",
            "9. KYC Documents Checklist",
            "10. Consents & Regulatory Disclaimers",
            "Application readiness",
            "Final review actions",
        ):
            self.assertIn(snippet, headings)


if __name__ == "__main__":
    unittest.main()
