"""Policy-derived readiness and validation projection with isolated account data."""

import unittest

from backend.test_account_provisioning import ProvisioningFixture
from services import account_application_service as apps
from services.account_application_assistant import _navigation, _next_step_text, _ready_for_review
from services.onboarding_policy import override_onboarding_policy


class AccountReadinessTests(ProvisioningFixture, unittest.TestCase):
    def summary(self, ref):
        app = apps.get_application(self.arjun, ref)
        requirements = app["requirements"]
        summary = requirements["readiness"]
        counted = summary["required"]
        self.assertEqual(summary["required_total"], len(counted))
        self.assertEqual(summary["percent"], int(100 * sum(item["complete"] for item in counted) / len(counted)))
        self.assertEqual(app["progress"]["percent"], summary["percent"])
        self.assertEqual(bool(summary["blockers"]), not app["validation"]["is_valid"])
        return app, summary

    def test_partial_nominee_is_actionable_and_correction_or_removal_updates_readiness(self):
        ref, _ = self.submitted(submit=False)
        apps.update_application(self.arjun, ref, {"nominee_name": "harshith"})
        app, broken = self.summary(ref)
        issue = next(item for item in broken["blockers"] if item["requirement_key"] == "nominee_details")
        self.assertIn("You entered a nominee name. Please provide the nominee's relationship, or remove the nominee name if you do not wish to register a nominee.", issue["message"])
        self.assertEqual(issue["section"], "nominee")
        self.assertIsNone(app["fields"]["nominee_relationship"])
        apps.update_application(self.arjun, ref, {"nominee_relationship": "SIBLING"})
        fixed, complete = self.summary(ref)
        self.assertEqual(complete["required_total"], broken["required_total"])
        self.assertEqual(complete["required_completed"], broken["required_completed"] + 1)
        self.assertEqual(complete["percent"], 100)
        self.assertEqual(fixed["status"], "DRAFT")
        apps.update_application(self.arjun, ref, {"nominee_name": None, "nominee_relationship": None})
        _, removed = self.summary(ref)
        self.assertEqual(removed["required_total"], complete["required_total"] - 1)
        self.assertIn("nominee_details", [item["requirement_key"] for item in removed["optional"]])

    def test_policy_changes_drive_denominator_and_preserve_confirmation(self):
        ref, digest = self.submitted(submit=False)
        _, base = self.summary(ref)
        self.assertEqual(base["percent"], 100)
        self.assertIn("applicant_consent", [item["requirement_key"] for item in base["awaiting_confirmation"]])
        self.assertTrue(base["not_applicable"])
        with override_onboarding_policy(strict_consent_required=True, mobile_otp_mode="REQUIRED", photograph_mode="REQUIRED"):
            app, strict = self.summary(ref)
            self.assertEqual(strict["required_total"], base["required_total"] + 3)
            self.assertLess(strict["percent"], 100)
            self.assertEqual({item["section"] for item in strict["blockers"]}, {"consent", "mobile_verification", "photograph"})
            self.assertEqual(app["status"], "PENDING_CONFIRMATION")
        self.assertEqual(self.summary(ref)[1]["percent"], 100)
        with self.assertRaises(apps.ApplicationError):
            apps.submit_application(self.arjun, ref, confirmed=False, confirmation_method="button", review_digest=digest)
        self.assertEqual(apps.get_application(self.arjun, ref)["status"], "PENDING_CONFIRMATION")
        self.assertEqual(self.rows("SELECT * FROM account_application_approvals"), [])

    def test_form60_alternative_counts_only_active_requirement(self):
        ref, _ = self.submitted(submit=False)
        apps.update_application(self.arjun, ref, {"tax_declaration_type": "FORM_60"})
        _, readiness = self.summary(ref)
        tax_issues = [item for item in readiness["blockers"] if item["section"] == "tax_declaration"]
        self.assertEqual(len(tax_issues), 1)
        self.assertEqual(tax_issues[0]["requirement_key"], "tax_declaration_form60")
        self.assertIn("tax_declaration_pan", [item["requirement_key"] for item in readiness["not_applicable"]])

    def test_assistant_review_uses_selected_ovd_and_tax_policy(self):
        from backend.kyc_test_fixtures import document_bytes
        ref, _ = self.submitted(submit=False)
        apps.update_application(self.arjun, ref, {
            "selected_ovd_type": "PASSPORT_DEMO", "tax_declaration_type": "FORM_60",
            "form60_data": {"father_or_spouse_name": "Synthetic Parent", "declaration_reason": "No PAN allotted"},
        })
        apps.store_document(self.arjun, ref, "PASSPORT_DEMO", document_bytes(self.arjun, ref, "PASSPORT_DEMO"), "application/pdf")
        apps.delete_document(self.arjun, ref, "AADHAAR_DEMO")
        apps.delete_document(self.arjun, ref, "PAN_DEMO")
        view = apps.get_application(self.arjun, ref, include_personal=False)
        self.assertTrue(view["validation"]["is_valid"])
        self.assertTrue(_ready_for_review(view))
        self.assertEqual(_navigation(view)["subfeature"], "Review & Submit")
        self.assertEqual(view["status"], "DRAFT")

    def test_assistant_explains_policy_blocker_instead_of_requesting_saved_documents(self):
        ref, _ = self.submitted(submit=False)
        with override_onboarding_policy(strict_consent_required=True):
            view = apps.get_application(self.arjun, ref, include_personal=False)
            self.assertFalse(_ready_for_review(view))
            reply = _next_step_text(view, "en-IN")
            self.assertIn("consent", reply.lower())
            self.assertNotIn("upload", reply.lower())
            self.assertEqual(_navigation(view)["step"], "consent")


if __name__ == "__main__":
    unittest.main()
