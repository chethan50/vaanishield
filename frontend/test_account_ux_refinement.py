"""Real Streamlit checks for actionable readiness and explicit submission."""

from datetime import datetime, timezone
from pathlib import Path
import unittest

from streamlit.testing.v1 import AppTest

from backend.test_account_provisioning import ProvisioningFixture
from frontend.api_client import VaaniShieldAPI
from services import account_application_service as apps
from services.onboarding_policy import override_onboarding_policy


class AccountUXRefinementTests(ProvisioningFixture, unittest.TestCase):
    def app(self, subfeature="Review & Submit", **extra):
        self.login()
        at = AppTest.from_file(str(Path(__file__).with_name("app.py")))
        values = {"api_client": VaaniShieldAPI("http://testserver", session=self.client),
                  "authenticated": True, "customer": {"customer_key": "demo-arjun", "display_name": "Arjun"},
                  "session_validated_at": datetime.now(timezone.utc), "main_feature": "Account Opening Assistant",
                  "subfeature_account_opening_assistant": subfeature, **extra}
        for key, value in values.items():
            at.session_state[key] = value
        at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        return at

    def nominee_review(self):
        ref, _ = self.submitted(submit=False)
        apps.update_application(self.arjun, ref, {"nominee_name": "harshith"})
        at = self.app(conversation_id="preserved-conversation", conversation_messages=[])
        warning = " ".join(item.value for item in at.warning)
        self.assertIn("remove the nominee name if you do not wish to register a nominee", warning)
        headings = [item.value for item in at.markdown]
        self.assertLess(headings.index("### Application readiness"), headings.index("#### 1. Account information (Product & Policy)"))
        self.assertGreaterEqual(len(at.expander), 10)
        self.assertFalse(any(item.key == "review-confirm-submit-btn" for item in at.button))
        at.button(key="review-requirement-nominee_details").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(at.session_state["account_application_step"], "nominee")
        self.assertEqual(at.session_state["conversation_id"], "preserved-conversation")
        return at, ref

    def test_correct_relationship_returns_to_ready_review_then_requires_explicit_submission(self):
        at, ref = self.nominee_review()
        at.selectbox(key=f"focused-{ref}-nominee_relationship").set_value("SIBLING")
        next(button for button in at.button if button.label == "Save and return to review").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(at.session_state["subfeature_account_opening_assistant"], "Review & Submit")
        self.assertEqual(at.session_state["conversation_id"], "preserved-conversation")
        app = apps.get_application(self.arjun, ref)
        self.assertEqual(app["requirements"]["readiness"]["percent"], 100)
        self.assertEqual(app["fields"]["nominee_relationship"], "SIBLING")
        self.assertEqual(app["status"], "DRAFT")
        self.assertFalse(any(item.key == "review-confirm-submit-btn" for item in at.button))
        at.button(key="review-prepare-btn").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(apps.get_application(self.arjun, ref)["status"], "PENDING_CONFIRMATION")
        at.button(key="review-confirm-submit-btn").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(apps.get_application(self.arjun, ref)["status"], "SUBMITTED")
        self.assertEqual(self.rows("SELECT * FROM account_application_approvals"), [])
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

    def test_remove_optional_nominee_without_inventing_relationship(self):
        at, ref = self.nominee_review()
        at.text_input(key=f"focused-{ref}-nominee_name").input("")
        next(button for button in at.button if button.label == "Save and return to review").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        app = apps.get_application(self.arjun, ref)
        self.assertFalse(app["fields"]["nominee_name"])
        self.assertFalse(app["fields"]["nominee_relationship"])
        self.assertTrue(app["validation"]["is_valid"])
        self.assertEqual(app["status"], "DRAFT")

    def test_strict_consent_blocker_opens_only_consent_section(self):
        ref, _ = self.submitted(submit=False)
        with override_onboarding_policy(strict_consent_required=True):
            at = self.app()
            at.button(key="review-requirement-applicant_consent").click().run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
            self.assertEqual(at.session_state["account_application_step"], "consent")
            at.checkbox(key=f"focused-{ref}-consent_accepted").check()
            next(button for button in at.button if button.label == "Save and return to review").click().run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
            self.assertTrue(apps.get_application(self.arjun, ref)["validation"]["is_valid"])
            self.assertEqual(apps.get_application(self.arjun, ref)["status"], "DRAFT")

    def test_missing_document_action_opens_correct_category_first(self):
        ref, _ = self.submitted(account_type="CURRENT", submit=False)
        apps.delete_document(self.arjun, ref, "ADDRESS_PROOF_DEMO")
        at = self.app()
        # The key comes from the policy requirement, not a hardcoded UI count.
        readiness = apps.get_application(self.arjun, ref)["requirements"]["readiness"]
        issue = next(item for item in readiness["blockers"] if item.get("document_type") == "ADDRESS_PROOF_DEMO")
        at.button(key=f"review-requirement-{issue['requirement_key']}").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(at.session_state["subfeature_account_opening_assistant"], "KYC Documents")
        self.assertEqual(at.session_state["account_application_step"], "ADDRESS_PROOF_DEMO")
        headings = [item.value for item in at.markdown if "acct-kyc-badge" in item.value]
        self.assertIn("Address", headings[0])

    def test_focused_personal_edit_preserves_current_account_type(self):
        ref, _ = self.submitted(account_type="CURRENT", submit=False)
        at = self.app("Open New Account", account_application_step="personal_details")
        at.text_input(key=f"focused-{ref}-city").input("Mysuru")
        next(button for button in at.button if button.label == "Save and return to review").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        app = apps.get_application(self.arjun, ref)
        self.assertEqual(app["account_type"], "CURRENT")
        self.assertEqual(app["fields"]["city"], "Mysuru")

    def test_demo_fill_does_not_invent_relationship_for_existing_nominee(self):
        ref, _ = self.submitted(submit=False)
        apps.update_application(self.arjun, ref, {"nominee_name": "harshith"})
        at = self.app("Open New Account")
        at.button(key="account-fill-demo-btn").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertIsNone(apps.get_application(self.arjun, ref)["fields"]["nominee_relationship"])


if __name__ == "__main__":
    unittest.main()
