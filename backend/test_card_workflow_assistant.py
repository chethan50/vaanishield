"""Native card incident/replacement conversation and privacy tests with mocked speech/model."""
import json
import unittest
from unittest.mock import Mock,patch

from backend.test_card_replacements import WorkflowFixture,ADDRESS
from frontend.api_client import VaaniShieldAPI,build_text_turn_request
from services.assistant_service import AssistantOrchestrator
from services.llm_adapters import MockLLMProvider,LLMResponse
from services.agent_tools import execute_tool


class CardWorkflowAssistantTests(WorkflowFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.provider=MockLLMProvider([])
        self.agent=AssistantOrchestrator(llm_provider=self.provider,transcriber=Mock(),synthesizer=Mock())
        self.api=VaaniShieldAPI("http://testserver",session=self.client)
        self.cid=self.api.create_conversation()["conversation_id"]
        patcher=patch("backend.assistant_routes.process_assistant_turn",side_effect=self.agent.process_turn)
        patcher.start();self.addCleanup(patcher.stop)

    def turn(self,text,language="en-IN"):
        return self.api.send_assistant_turn(build_text_turn_request(self.cid,text,"text",response_language=language))

    def confirm_chat(self,response,*,address=False):
        pending=response["pending_action"]
        return self.api.confirm_assistant_action(pending["confirmation_id"],confirmed=True,
            conversation_id=pending["conversation_id"],original_turn_id=pending["original_turn_id"],
            action_type=pending["action"]["action_type"],card_ref=pending["action"]["card_ref"],address_confirmed=address)

    def test_lost_then_replacement_address_review_and_actual_tracking(self):
        first=self.turn("I lost my card. I want a replacement card.")
        self.assertIn("Which card",first["assistant_text"])
        proposal=self.turn("credit")
        self.assertEqual(proposal["pending_action"]["action"]["incident_category"],"LOST")
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.confirm_chat(proposal)
        draft=self.turn("Resume my replacement")
        self.assertIn("delivery address",draft["assistant_text"].lower())
        self.assertEqual(len(self.rows("SELECT * FROM card_replacement_requests")),1)
        address_text="Delivery address: 42 Private Synthetic Lane; City: Bengaluru; State: Karnataka; Postal code: 560038"
        saved=self.turn(address_text)
        self.assertIn("saved privately",saved["assistant_text"])
        review=self.turn("Review my replacement")
        self.assertEqual(review["pending_action"]["action"]["action_type"],"submit_card_replacement")
        self.assertNotIn("42 Private",json.dumps(review))
        from frontend.api_client import APIError
        with self.assertRaises(APIError):self.confirm_chat(review,address=False)
        self.confirm_chat(review,address=True)
        tracked=self.turn("What is happening with my replacement?")
        self.assertIn("REQUESTED",tracked["assistant_text"])
        self.assertNotIn("DELIVERED",tracked["assistant_text"])
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"BLOCKED")
        self.assertEqual(self.provider.requests,[])
        self.provider.responses.append(LLMResponse(text="How can I help?",tool_calls=()))
        self.turn("Hello, can you help me?")
        sent=json.dumps([[m.content for m in request[0]] for request in self.provider.requests])
        self.assertNotIn("42 Private Synthetic Lane",sent)
        self.assertNotIn("560038",sent)

    def test_context_survives_interruption_beyond_recent_turn_window(self):
        self.turn("My card is stolen. I need a replacement.")
        for _ in range(4):
            self.provider.responses.append(LLMResponse(text="I can help with your questions.",tool_calls=()))
            self.turn("Hello, can you help me?")
        resumed=self.turn("Resume my replacement")
        self.assertIn("Which card",resumed["assistant_text"])
        selected=self.turn("credit")
        self.assertEqual(selected["pending_action"]["action"]["incident_category"],"STOLEN")
        self.assertEqual(selected["conversation_id"],self.cid)
        self.assertFalse(self.rows("SELECT * FROM card_incidents"))

    def test_damaged_and_expired_require_backend_facts_and_do_not_block(self):
        damaged=self.turn("My credit card is damaged. I want a replacement.")
        self.assertEqual(damaged["pending_action"]["action"]["action_type"],"report_card_incident")
        self.confirm_chat(damaged)
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.turn("Resume my replacement")
        self.assertEqual(self.rows("SELECT status FROM card_replacement_requests")[0]["status"],"DRAFT")
        rejected=self.turn("My credit card has expired")
        self.assertIsNone(rejected.get("pending_action"))
        self.assertIn("does not identify an expired card",rejected["assistant_text"])
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")

    def test_hindi_kannada_and_code_mixed_incidents(self):
        for text,lang,reason in (("मेरा क्रेडिट कार्ड खो गया है","hi-IN","LOST"),
            ("ನನ್ನ ಕ್ರೆಡಿಟ್ ಕಾರ್ಡ್ ಕಳೆದು ಹೋಗಿದೆ","kn-IN","LOST"),
            ("Mera credit card chori ho gaya","hi-IN","STOLEN")):
            with self.subTest(text=text):
                response=self.turn(text,lang)
                self.assertEqual(response["pending_action"]["action"]["incident_category"],reason)
                self.assertEqual(response["response_language"],lang)
                self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertFalse(self.rows("SELECT * FROM card_incidents"))
        self.assertEqual(self.provider.requests,[])

    def test_voice_incident_uses_existing_transcriber_and_no_model_mutation(self):
        from uuid import uuid4
        from backend.test_account_opening import make_turn_request
        from services.speech_interfaces import Transcription
        self.agent.transcriber.transcribe.return_value=Transcription(text="I lost my credit card",languages=("en-IN",))
        response=self.agent.process_turn(self.arjun,make_turn_request(text=None,conversation_id=self.cid,
            input_mode="speech",audio_upload_id=uuid4(),response_language="en-IN"))
        self.assertEqual(response.pending_action.action.incident_category,"LOST")
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertFalse(self.rows("SELECT * FROM card_incidents"))

    def test_direct_tools_cannot_execute_or_override_ownership(self):
        from services.pending_action_service import PendingActionNotFound
        from services.conversation_service import create_conversation,save_user_turn
        cid=create_conversation(self.arjun)["conversation_id"]
        tid=save_user_turn(self.arjun,cid,input_type="text",text_or_transcript="report card",requested_output_mode="text")["turn_id"]
        with self.assertRaises(PendingActionNotFound):
            execute_tool("propose_card_incident",self.arjun,{"card_ref":self.foreign["card_ref"],"category":"LOST"},conversation_id=cid,original_turn_id=tid)
        for name in ("block_card","approve_card_replacement","dispatch_card_replacement","deliver_card_replacement"):
            with self.assertRaises(ValueError):execute_tool(name,self.arjun,{})
        data=execute_tool("propose_card_incident",self.arjun,{"card_ref":self.cards["ACTIVE"]["card_ref"],"category":"LOST"},conversation_id=cid,original_turn_id=tid)
        self.assertEqual(data["action"]["action_type"],"block_card")
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertFalse(self.rows("SELECT * FROM card_incidents"))


if __name__=="__main__":unittest.main()
