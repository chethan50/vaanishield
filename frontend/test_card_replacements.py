"""Real Streamlit incident, delivery review and simulated lifecycle controls."""
import unittest
from unittest.mock import Mock,patch

from streamlit.testing.v1 import AppTest
from backend.test_card_replacements import WorkflowFixture
from frontend.api_client import VaaniShieldAPI,build_text_turn_request
from frontend.components.conversation import messages_from_turn_response
from services.assistant_service import AssistantOrchestrator
from services.llm_adapters import MockLLMProvider


class CardReplacementUITests(WorkflowFixture,unittest.TestCase):
    def test_cancellation_has_a_separate_explicit_confirmation(self):
        draft=self.draft();reference=draft['replacement_ref'];ref=draft['card_ref']
        at=self.app()
        at.button(key=f'dashboard-{reference}-cancel_card_replacement').click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.detail(reference)['status'],'DRAFT')
        token=at.session_state['pending_card_workflows'][ref]['confirmation_id']
        at.button(key=f'dashboard-workflow-confirm-{token}').click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.detail(reference)['status'],'CANCELLED')

    def app(self):
        at=AppTest.from_string('''
import streamlit as st
from frontend.components.card_workflows import render_card_workflows
card=next(c for c in st.session_state.api.get_my_cards() if c['card_ref']==st.session_state.ref)
render_card_workflows(st,st.session_state.api,st.session_state,card)
''')
        at.session_state["api"]=VaaniShieldAPI("http://testserver",session=self.client)
        at.session_state["ref"]=self.cards["ACTIVE"]["card_ref"]
        at.run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        return at

    def test_lost_report_waits_for_confirmation_then_shows_blocked_incident_history(self):
        at=self.app();ref=self.cards["ACTIVE"]["card_ref"]
        at.button(key=f"workflow-incident-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.card_status(ref),"ACTIVE")
        self.assertFalse(self.rows("SELECT * FROM card_incidents"))
        token=at.session_state["pending_card_workflows"][ref]["confirmation_id"]
        at.button(key=f"dashboard-workflow-confirm-{token}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.card_status(ref),"BLOCKED")
        text=" ".join(m.value for m in at.markdown)
        self.assertIn("CIR-",text)
        self.assertIn("BLOCKED",text)

    def test_damaged_replacement_missing_address_correction_and_explicit_submission(self):
        at=self.app();ref=self.cards["ACTIVE"]["card_ref"]
        at.selectbox(key=f"workflow-reason-{ref}").set_value("DAMAGED")
        at.button(key=f"workflow-replacement-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertFalse(at.error,str(at.error))
        row=self.rows("SELECT * FROM card_replacement_requests")[0];replacement=row["replacement_ref"]
        prepare_key=f"dashboard-{replacement}-submit_card_replacement"
        self.assertTrue(at.button(key=prepare_key).disabled)
        for key,value in (("address_line","42 Private Synthetic Lane"),("city","Bengaluru"),("state","Karnataka"),("postal_code","560038")):
            at.text_input(key=f"dashboard-{replacement}-{key}").input(value)
        next(b for b in at.button if b.label=="Save delivery address").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        at.button(key=prepare_key).click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        token=at.session_state["pending_card_workflows"][ref]["confirmation_id"]
        confirm=f"dashboard-workflow-confirm-{token}"
        self.assertTrue(at.button(key=confirm).disabled)
        self.assertEqual(self.detail(replacement)["status"],"PENDING_CONFIRMATION")
        at.checkbox(key=f"dashboard-address-confirm-{token}").check().run(timeout=30)
        at.button(key=confirm).click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.detail(replacement)["status"],"REQUESTED")
        self.assertEqual(self.card_status(ref),"ACTIVE")
        self.assertTrue(any("Synthetic demo lifecycle" in e.label for e in at.expander))

    def test_simulated_lifecycle_and_cancellation_buttons_require_confirmation(self):
        draft=self.draft();replacement=draft["replacement_ref"]
        self.transition(replacement,"submit_card_replacement")
        at=self.app();ref=draft["card_ref"]
        for operation,status in (("approve_card_replacement","APPROVED"),("dispatch_card_replacement","DISPATCHED"),("deliver_card_replacement","DELIVERED")):
            before=self.detail(replacement)["status"]
            at.button(key=f"dashboard-{replacement}-{operation}").click().run(timeout=30)
            self.assertFalse(at.exception,str(at.exception))
            self.assertEqual(self.detail(replacement)["status"],before)
            token=at.session_state["pending_card_workflows"][ref]["confirmation_id"]
            at.button(key=f"dashboard-workflow-confirm-{token}").click().run(timeout=30)
            self.assertFalse(at.exception,str(at.exception))
            self.assertEqual(self.detail(replacement)["status"],status)
        self.assertEqual(self.card_status(ref),"ACTIVE")

    def test_chat_incident_confirmation_offers_private_replacement_review(self):
        api=VaaniShieldAPI("http://testserver",session=self.client)
        agent=AssistantOrchestrator(llm_provider=MockLLMProvider([]),transcriber=Mock(),synthesizer=Mock())
        cid=api.create_conversation()["conversation_id"]
        with patch("backend.assistant_routes.process_assistant_turn",side_effect=agent.process_turn):
            response=api.send_assistant_turn(build_text_turn_request(cid,"I lost my credit card","text"))
        at=AppTest.from_string('''
import streamlit as st
from frontend.session_state import initialize_session_state
from frontend.components.conversation import render_messages
initialize_session_state(st.session_state)
render_messages(st,st.session_state.messages,st.session_state,api=st.session_state.api)
''')
        for key,value in {"api":api,"conversation_id":cid,"messages":messages_from_turn_response(response,input_text="I lost my credit card")}.items():
            at.session_state[key]=value
        at.run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        token=response["pending_action"]["confirmation_id"]
        at.button(key=f"chat-card-confirm-{token}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        at.button(key=f"chat-replacement-offer-{token}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(len(self.rows("SELECT * FROM card_replacement_requests")),1)
        self.assertEqual(self.rows("SELECT status FROM card_replacement_requests")[0]["status"],"DRAFT")
        self.assertFalse(at.error,str(at.error))
        self.assertTrue(at.text_input)


if __name__=="__main__":unittest.main()
