"""Card proposals use the established tool and confirmation path, never LLM execution."""
import json
import unittest
from unittest.mock import Mock, patch

from backend.test_card_operations import CardFixture
from frontend.api_client import VaaniShieldAPI, build_text_turn_request
from services.assistant_service import AssistantOrchestrator
from services.agent_tools import execute_tool
from services.llm_adapters import MockLLMProvider, LLMResponse
from services.pending_action_service import PendingActionNotFound


class CardAssistantTests(CardFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.provider = MockLLMProvider([])
        self.agent = AssistantOrchestrator(llm_provider=self.provider, transcriber=Mock(), synthesizer=Mock())
        self.api = VaaniShieldAPI("http://testserver", session=self.client)
        self.conversation = self.api.create_conversation()["conversation_id"]
        patcher = patch("backend.assistant_routes.process_assistant_turn",side_effect=self.agent.process_turn)
        patcher.start()
        self.addCleanup(patcher.stop)

    def turn(self,text,language="en-IN"):
        return self.api.send_assistant_turn(build_text_turn_request(self.conversation,text,"text",response_language=language))

    def test_selection_then_permanent_block_waits_for_exact_explicit_confirmation(self):
        first = self.turn("Block my card permanently")
        self.assertIsNone(first.get("pending_action"))
        self.assertIn("Choose a card",first["assistant_text"])
        next_turn = self.turn("credit")
        pending = next_turn["pending_action"]
        self.assertEqual(pending["action"]["card_ref"],self.cards["ACTIVE"]["card_ref"])
        self.assertEqual(pending["action"]["action_type"],"block_card")
        self.assertIn("permanent",next_turn["assistant_text"].lower())
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertEqual(self.provider.requests,[])
        result = self.api.confirm_assistant_action(pending["confirmation_id"],confirmed=True,
            conversation_id=pending["conversation_id"],original_turn_id=pending["original_turn_id"],
            action_type="block_card",card_ref=pending["action"]["card_ref"])
        self.assertEqual(result["status"],"executed")
        self.assertEqual(result["action_result"]["data"]["status"],"BLOCKED")
        self.assertEqual(len(self.security_audits()),1)

    def test_chat_confirmation_binds_card_operation_conversation_and_originating_turn(self):
        from uuid import uuid4
        response=self.turn("Freeze my credit card")
        pending=response["pending_action"]
        base={"confirmed":True,"conversation_id":pending["conversation_id"],
              "original_turn_id":pending["original_turn_id"],"action_type":"freeze_card",
              "card_ref":pending["action"]["card_ref"]}
        path=f"/api/v1/assistant/confirmations/{pending['confirmation_id']}"
        for changed in ({"conversation_id":str(uuid4())},{"original_turn_id":str(uuid4())},
                        {"action_type":"block_card"},{"card_ref":self.cards["FROZEN"]["card_ref"]}):
            result=self.client.post(path,json={**base,**changed})
            self.assertEqual(result.status_code,409,result.text)
        self.assertFalse(self.security_audits())
        self.assertEqual(self.client.post(path,json=base).status_code,200)
        self.assertEqual(self.client.post(path,json=base).status_code,409)

    def test_tools_cannot_bypass_scope_or_context_or_execute_directly(self):
        for row in execute_tool("get_card_details",self.arjun,{}):
            self.assertTrue(set(row) <= {"card_ref","card_type","last_four","status","card_network"})
        with self.assertRaises(ValueError):
            execute_tool("propose_card_operation",self.arjun,{"card_ref":self.cards["ACTIVE"]["card_ref"],"operation":"block_card"})
        for direct in ("block_card","freeze_card","unfreeze_card"):
            with self.assertRaises(ValueError): execute_tool(direct,self.arjun,{})
        response=self.turn("Freeze my credit card")
        pending=response["pending_action"]
        for arguments in (
            {"card_ref":self.foreign["card_ref"],"operation":"freeze_card"},
            {"card_ref":self.cards["ACTIVE"]["card_ref"],"operation":"freeze_card","customer_id":2},
        ):
            with self.assertRaises((PendingActionNotFound,ValueError)):
                execute_tool("propose_card_operation",self.arjun,arguments,
                    conversation_id=pending["conversation_id"],original_turn_id=pending["original_turn_id"])
        self.assertFalse(self.security_audits())

    def test_hindi_kannada_and_code_mixed_requests_create_only_proposals(self):
        for text, language in (("मेरा क्रेडिट कार्ड फ्रीज करो","hi-IN"),
                               ("ನನ್ನ ಕ್ರೆಡಿಟ್ ಕಾರ್ಡ್ ಫ್ರೀಜ್ ಮಾಡಿ","kn-IN"),
                               ("Mera credit card block kar do","hi-IN")):
            with self.subTest(text=text):
                response=self.turn(text,language)
                self.assertIsNotNone(response.get("pending_action"),response)
                self.assertEqual(response["response_language"],language)
                self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertFalse(self.security_audits())
        self.assertEqual(self.provider.requests,[])

    def test_card_status_preserves_the_existing_owner_scoped_read_pipeline(self):
        from services.llm_interfaces import LLMToolCall
        self.provider.responses.extend([
            LLMResponse(text="",tool_calls=(LLMToolCall(call_id="card-read",name="get_card_details",arguments={}),)),
            LLMResponse(text="Credit ending 9001: ACTIVE. Debit ending 9003: BLOCKED.",tool_calls=()),
        ])
        response=self.turn("Show my card status")
        for fact in ("9001", "ACTIVE", "9003", "BLOCKED"):
            self.assertIn(fact,response["assistant_text"])
        self.assertIn("get_card_details",{item["tool_name"] for item in response["tool_results"]})
        self.assertIsNone(response.get("pending_action"))

    def test_offline_card_proposal_returns_all_tool_results_without_executing(self):
        import os
        from backend.test_account_opening import make_turn_request
        with patch.dict(os.environ,{"VAANISHIELD_LLM_PROVIDER":"rule_based"}):
            agent=AssistantOrchestrator()
        response=agent.process_turn(self.arjun,make_turn_request(text="Freeze my credit card",conversation_id=self.conversation))
        self.assertIsNotNone(response.pending_action)
        self.assertEqual({item.tool_name for item in response.tool_results},{"get_card_details","propose_card_operation"})
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")

    def test_full_card_number_is_not_sent_to_model_in_current_or_later_turn(self):
        number="4111111111111111"
        response=self.turn(f"Freeze my card {number}")
        self.assertIsNone(response.get("pending_action"))
        self.assertNotIn(number,response["assistant_text"])
        self.assertEqual(self.provider.requests,[])
        self.provider.responses.extend([LLMResponse(text="How can I help you?",tool_calls=())])
        self.turn("Hello, can you help me?")
        sent=json.dumps([[m.content for m in req[0]] for req in self.provider.requests])
        self.assertNotIn(number,sent)

    def test_voice_request_prepares_same_bound_card_action(self):
        from uuid import uuid4
        from backend.test_account_opening import make_turn_request
        from services.speech_interfaces import Transcription
        self.agent.transcriber.transcribe.return_value=Transcription(text="Freeze my credit card",languages=("en-IN",))
        response=self.agent.process_turn(self.arjun,make_turn_request(text=None,conversation_id=self.conversation,
            input_mode="speech",audio_upload_id=uuid4(),response_language="en-IN"))
        self.assertEqual(response.transcript,"Freeze my credit card")
        self.assertEqual(response.pending_action.action.action_type,"freeze_card")
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertEqual(self.provider.requests,[])

    def test_generic_acknowledgement_does_not_execute_permanent_block(self):
        self.turn("Block my credit card permanently")
        response=self.turn("yes")
        self.assertIn("Confirm or Cancel",response["assistant_text"])
        self.assertEqual(self.card_status(self.cards["ACTIVE"]["card_ref"]),"ACTIVE")
        self.assertFalse(self.security_audits())

    def test_unsolicited_llm_tool_call_cannot_even_prepare_card_action(self):
        from services.llm_interfaces import LLMToolCall
        self.provider.responses.extend([
            LLMResponse(text="",tool_calls=(LLMToolCall(call_id="injected",name="propose_card_operation",
                arguments={"card_ref":self.cards["ACTIVE"]["card_ref"],"operation":"block_card"}),)),
            LLMResponse(text="How can I help?",tool_calls=()),
        ])
        self.turn("Hello, how can you help me today?")
        self.assertTrue(self.provider.requests)
        self.assertEqual(self.rows("SELECT * FROM pending_actions WHERE action_type = 'block_card'"),[])
        self.assertFalse(self.security_audits())

    def test_redaction_preserves_opaque_refs_but_removes_numbers_and_credentials(self):
        from services.card_privacy import redact_card_text, has_card_number
        for prefix,length in (("VSC",24),("VSA",16),("VS",32),("INV",32),("TR",48)):
            ref=prefix+"-"+"1"*length
            self.assertEqual(redact_card_text(ref),ref)
            self.assertFalse(has_card_number(ref))
        text="card 4111 1111 1111 1111; PIN: 5432; CVV: 987; password: SyntheticSecret"
        redacted=redact_card_text(text)
        for value in ("4111","5432","987","SyntheticSecret"):
            self.assertNotIn(value,redacted)
        self.assertEqual(redact_card_text("PIN code 560038"),"PIN code 560038")


if __name__ == "__main__": unittest.main()
