"""Native Streamlit card controls and API contracts using a temporary database."""
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest
from backend.test_card_operations import CardFixture
from frontend.api_client import VaaniShieldAPI, build_text_turn_request
from frontend.components.conversation import messages_from_turn_response
from services.assistant_service import AssistantOrchestrator
from services.llm_adapters import MockLLMProvider


class CardOperationsUITests(CardFixture, unittest.TestCase):
    def app(self, ref):
        at=AppTest.from_string('''
import streamlit as st
from frontend.components.card_operations import render_card_controls
card=next(c for c in st.session_state.api.get_my_cards() if c['card_ref']==st.session_state.ref)
render_card_controls(st,st.session_state.api,st.session_state,card)
''')
        at.session_state["api"]=VaaniShieldAPI("http://testserver",session=self.client)
        at.session_state["ref"]=ref
        at.run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        return at

    def test_freeze_and_unfreeze_wait_for_explicit_confirmation(self):
        ref=self.cards["ACTIVE"]["card_ref"]
        at=self.app(ref)
        for target in ("FROZEN","ACTIVE"):
            before=self.card_status(ref)
            at.button(key=f"card-prepare-freeze-{ref}").click().run(timeout=30)
            self.assertFalse(at.exception,str(at.exception))
            self.assertEqual(self.card_status(ref),before)
            self.assertTrue(at.warning)
            next(button for button in at.button if button.key.startswith("card-confirm-")).click().run(timeout=30)
            self.assertFalse(at.exception,str(at.exception))
            self.assertEqual(self.card_status(ref),target)
            self.assertTrue(any("Card ending" in item.value for item in at.success))

    def test_cancelled_block_leaves_card_active_then_block_disables_controls(self):
        ref=self.cards["ACTIVE"]["card_ref"]
        at=self.app(ref)
        at.button(key=f"card-prepare-block-{ref}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertIn("permanent"," ".join(item.value for item in at.warning).lower())
        next(button for button in at.button if button.key.startswith("card-cancel-")).click().run(timeout=30)
        self.assertEqual(self.card_status(ref),"ACTIVE")
        at.button(key=f"card-prepare-block-{ref}").click().run(timeout=30)
        next(button for button in at.button if button.key.startswith("card-confirm-")).click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.card_status(ref),"BLOCKED")
        self.assertTrue(all(button.disabled for button in at.button))

    def test_full_dashboard_renders_native_controls_and_no_frontend_database_mutation(self):
        at=AppTest.from_file(str(Path(__file__).with_name("app.py")))
        for key,value in {"api_client":VaaniShieldAPI("http://testserver",session=self.client),
            "authenticated":True,"customer":{"customer_key":"demo-arjun","display_name":"Arjun"},
            "session_validated_at":datetime.now(timezone.utc),"main_feature":"Banking Information",
            "subfeature_banking_information":"Cards"}.items(): at.session_state[key]=value
        at.run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertTrue(any(button.key==f"card-prepare-block-{self.cards['ACTIVE']['card_ref']}" for button in at.button))
        source=Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertNotIn("UPDATE cards",source)
        self.assertNotIn("sqlite3",source)

    def test_chat_card_confirmation_uses_exact_pending_card_context(self):
        api=VaaniShieldAPI("http://testserver",session=self.client)
        agent=AssistantOrchestrator(llm_provider=MockLLMProvider([]),transcriber=Mock(),synthesizer=Mock())
        conversation=api.create_conversation()["conversation_id"]
        with patch("backend.assistant_routes.process_assistant_turn",side_effect=agent.process_turn):
            response=api.send_assistant_turn(build_text_turn_request(conversation,"Block my credit card permanently","text"))
        at=AppTest.from_string('''
import streamlit as st
from frontend.components.conversation import render_messages
from frontend.session_state import initialize_session_state
initialize_session_state(st.session_state)
render_messages(st,st.session_state.messages,st.session_state,api=st.session_state.api)
''')
        for key,value in {"api":api,"conversation_id":conversation,"messages":messages_from_turn_response(response,input_text="Block my credit card permanently")}.items():
            at.session_state[key]=value
        at.run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        key=f"chat-card-confirm-{response['pending_action']['confirmation_id']}"
        at.button(key=key).click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"BLOCKED")
        self.assertFalse(any(button.key==key for button in at.button))

    def test_operation_notice_is_rendered_under_its_own_card(self):
        at=AppTest.from_string('''
import streamlit as st
from frontend.components.card_operations import render_card_controls
cards=st.session_state.api.get_my_cards()
for card,tab in zip(cards,st.tabs([c['last_four'] for c in cards])):
    with tab:
        render_card_controls(st,st.session_state.api,st.session_state,card)
''')
        at.session_state["api"]=VaaniShieldAPI("http://testserver",session=self.client)
        at.session_state["card_operation_notice"]={"card_ref":self.cards["FROZEN"]["card_ref"],"message":"Card ending 9002 is now active."}
        at.run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertFalse(at.tabs[0].get("success"))
        self.assertTrue(at.tabs[1].get("success"))

    def test_expired_server_confirmation_displays_safe_backend_reason(self):
        import contextlib
        from services import database
        ref=self.cards["ACTIVE"]["card_ref"]
        at=self.app(ref)
        at.button(key=f"card-prepare-block-{ref}").click().run(timeout=30)
        token=at.session_state["pending_card_actions"][ref]["confirmation_id"]
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE pending_actions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE confirmation_id = ?",(token,))
            conn.commit()
        at.button(key=f"card-confirm-{token}").click().run(timeout=30)
        self.assertFalse(at.exception,str(at.exception))
        self.assertTrue(any("expired" in error.value for error in at.error))
        self.assertEqual(self.card_status(ref),"ACTIVE")
        self.assertFalse(self.security_audits())

    def test_sign_out_clears_card_proposals_receipts_and_notices(self):
        from frontend.session_state import sign_out
        state={"pending_card_actions":{"card":"proposal"},"card_action_outcomes":{"id":"receipt"},
               "card_operation_notice":{"card_ref":"card","message":"private operation"}}
        sign_out(state,api_factory=Mock)
        self.assertEqual(state["pending_card_actions"],{})
        self.assertEqual(state["card_action_outcomes"],{})
        self.assertIsNone(state["card_operation_notice"])


if __name__ == "__main__": unittest.main()
