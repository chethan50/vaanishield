"""Real Streamlit regressions for the reported review and conversational UI."""

from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from backend.kyc_test_fixtures import document_bytes
from backend.test_account_provisioning import ProvisioningFixture
from frontend.api_client import VaaniShieldAPI, build_text_turn_request
from frontend.components.conversation import messages_from_turn_response
from services import account_application_service as apps
from services.assistant_service import AssistantOrchestrator
from services.llm_adapters import MockLLMProvider


class AccountOpeningEnhancementUITests(ProvisioningFixture, unittest.TestCase):
    def draft(self):
        ref = apps.start_application(self.arjun, "CURRENT")["application_ref"]
        apps.update_application(self.arjun, ref, {
            "date_of_birth": "1996-05-14", "address_line": "42 Synthetic Road", "city": "Bengaluru",
            "state": "Karnataka", "postal_code": "560038", "employment_category": "BUSINESS_OWNER",
            "nominee_name": "Synthetic Nominee",
        })
        return ref

    def app(self, subfeature):
        self.login()
        api = VaaniShieldAPI("http://testserver", session=self.client)
        at = AppTest.from_file(str(Path(__file__).with_name("app.py")))
        initial = {"api_client": api, "authenticated": True,
                   "customer": {"customer_key": "demo-arjun", "display_name": "Arjun"},
                   "session_validated_at": datetime.now(timezone.utc),
                   "main_feature": "Account Opening Assistant", "subfeature_account_opening_assistant": subfeature}
        for key, value in initial.items():
            at.session_state[key] = value
        at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        return at

    def test_upload_three_categories_navigate_review_and_show_precise_nominee_issue(self):
        ref = self.draft()
        at = self.app("KYC Documents")
        for category in apps.DOCUMENT_TYPES:
            at.button(key=f"kyc-sample-btn-{category}").click().run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
        view = apps.get_application(self.arjun, ref)
        self.assertEqual(view["validation"]["missing_documents"], [])
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 3)
        at.button(key="kyc-next-btn").click().run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        captions = " ".join(item.value for item in list(at.caption) + list(at.warning))
        self.assertIn("Nominee relationship is required", captions)
        self.assertFalse(any("upload the required demo KYC" in item.value for item in at.warning))
        sections = " ".join(item.value for item in at.markdown)
        for heading in ("Account information", "Applicant information", "Address information", "Optional nominee", "Document checklist"):
            self.assertIn(heading, sections)
        self.assertFalse(any(button.key == "review-confirm-submit-btn" for button in at.button))
        at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(apps.get_application(self.arjun, ref)["validation"]["missing_documents"], [])

    def test_removal_persists_across_reruns_and_other_documents_remain(self):
        ref = self.draft()
        for category in apps.DOCUMENT_TYPES:
            apps.store_document(self.arjun, ref, category, document_bytes(self.arjun, ref, category), "application/pdf")
        at = self.app("KYC Documents")
        at.button(key="kyc-delete-PAN_DEMO").click().run(timeout=30)
        at.run(timeout=30)
        self.assertFalse(at.exception, str(at.exception))
        self.assertEqual(apps.get_application(self.arjun, ref)["validation"]["missing_documents"], ["PAN_DEMO"])
        self.assertEqual(len(self.rows("SELECT * FROM account_application_documents")), 2)

    def test_savings_choice_and_ready_draft_navigation_stay_in_conversation(self):
        self.check_compact_choice("SAVINGS")

    def test_salary_choice_and_ready_draft_navigation_stay_in_conversation(self):
        self.check_compact_choice("SALARY")

    def test_current_choice_and_ready_draft_navigation_stay_in_conversation(self):
        self.check_compact_choice("CURRENT")

    def check_compact_choice(self, code):
        self.login()
        api = VaaniShieldAPI("http://testserver", session=self.client)
        agent = AssistantOrchestrator(llm_provider=MockLLMProvider([]), transcriber=Mock(), synthesizer=Mock())
        with patch("backend.assistant_routes.process_assistant_turn", side_effect=agent.process_turn):
            conversation = api.create_conversation()["conversation_id"]
            response = api.send_assistant_turn(build_text_turn_request(conversation, "Create an account for me", "text"))
            at = AppTest.from_string("""
import streamlit as st
from frontend.session_state import initialize_session_state
from frontend.pages.assistant import _render_account_workflow_controls
initialize_session_state(st.session_state)
_render_account_workflow_controls(st, st.session_state.api_client, st.session_state)
""")
            for key, value in {"api_client": api, "authenticated": True,
                               "customer": {"customer_key": "demo-arjun"}, "conversation_id": conversation,
                               "conversation_messages": messages_from_turn_response(response, input_text="Create an account for me")}.items():
                at.session_state[key] = value
            at.run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
            ref = apps.get_current_application(self.arjun)["application_ref"]
            self.assertEqual([button.label for button in at.button], ["Savings Account", "Salary Account", "Current Account"])
            at.button(key=f"chat-account-type-{ref}-{code}").click().run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
            self.assertEqual(apps.get_current_application(self.arjun)["account_type"], code)
            self.assertEqual(at.session_state["conversation_id"], conversation)
            apps.update_application(self.arjun, ref, {
                "date_of_birth": "1996-05-14", "address_line": "42 Synthetic Road", "city": "Bengaluru",
                "state": "Karnataka", "postal_code": "560038",
                "employment_category": "BUSINESS_OWNER" if code == "CURRENT" else "SALARIED",
            })
            for category in apps.required_documents(code):
                apps.store_document(self.arjun, ref, category, document_bytes(self.arjun, ref, category), "application/pdf")
            at.run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
            self.assertTrue(any("draft is ready" in item.value for item in at.info))
            next(button for button in at.button if button.label == "Go to Review & Submit").click().run(timeout=30)
            self.assertFalse(at.exception, str(at.exception))
            self.assertEqual(at.session_state["pending_navigation"]["subfeature"], "Review & Submit")
            self.assertEqual(at.session_state["conversation_id"], conversation)
            self.assertEqual(apps.get_application(self.arjun, ref)["status"], "DRAFT")
            self.assertEqual(self.rows("SELECT * FROM account_application_approvals"), [])
            self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)


if __name__ == "__main__":
    unittest.main()
