"""Final-demo regressions; no live speech/model calls or application data writes."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from backend import test_conversational_support_assistant as fixtures
from backend.api_models import AssistantTurnRequest, ConfirmationRequest
from backend.test_llm_integration import mock_groq_client, groq_response, groq_tool_call
from backend.test_prisma_speech import valid_wav
from services import database, gnani_speech, speech_storage
from services.assistant_service import AssistantOrchestrator, AssistantServiceError, _llm_tool_catalog
from services.conversation_service import get_conversation_history
from services.llm_adapters import GroqLLMProvider, MockLLMProvider
from services.llm_interfaces import LLMMessage, LLMProviderRejected, LLMInvalidToolCall
from services.pending_action_service import confirm_pending_action, PendingActionConflict
from services.speech_adapters import GnaniPrismaTranscriber
from services.speech_interfaces import InputProcessingUnavailable, Transcription
from services.support_draft_service import get_active_draft


class DemoSupportTests(unittest.TestCase):
    setUp = fixtures.ConversationalSupportAssistantTests.setUp
    tearDown = fixtures.ConversationalSupportAssistantTests.tearDown
    ticket_count = staticmethod(fixtures.ConversationalSupportAssistantTests.ticket_count)
    complaint = 'I made a UPI payment of \u20b92,500, but the merchant says they haven\'t received it. Help me raise a ticket.'

    def turn(self, agent, text, voice=False, request_id=None):
        request=fixtures.make_turn(text,self.conversation)
        if voice:
            request=AssistantTurnRequest(conversation_id=self.conversation,client_turn_id=request_id or uuid4(),
                input_mode='speech',audio_upload_id=uuid4(),output_mode='text',response_language='en-IN')
            agent.transcriber=SimpleNamespace(transcribe=lambda *args:Transcription(text,('kn-IN','en-IN')))
        return agent.process_turn(self.arjun,request)

    def confirm(self, pending):
        return confirm_pending_action(self.arjun,pending.confirmation_id,ConfirmationRequest(
            confirmed=True,conversation_id=pending.conversation_id,original_turn_id=pending.original_turn_id,
            action_type='create_support_ticket'))

    def test_exact_upi_sequence_retains_fields_creates_once_and_recovers_confirmation_replay(self):
        provider=MockLLMProvider([])
        agent=AssistantOrchestrator(llm_provider=provider)
        first=self.turn(agent,self.complaint,voice=True)
        self.assertIn('priority',first.assistant_text.lower())
        self.assertIsNone(first.pending_action)
        self.turn(agent,'Hey Vaani')  # Real hands-free turns include this greeting.
        priority=self.turn(agent,'\u0cb9\u0ccc\u0ca6\u0cc1.',voice=True)
        self.assertEqual(get_active_draft(self.arjun.customer_key,self.conversation)['priority'],'HIGH')
        details=self.turn(agent,'Category: Payment Issue.\nSubject: UPI payment related issues.',voice=True)
        draft=get_active_draft(self.arjun.customer_key,self.conversation)
        self.assertEqual(draft['amount'],2500)
        self.assertEqual(draft['priority'],'HIGH')
        self.assertEqual(draft['category'],'transaction')
        self.assertEqual(draft['subject'],'UPI payment related issues')
        self.assertEqual(draft['description'],self.complaint)
        self.assertEqual(self.ticket_count(),0)
        # Editing the draft invalidates the earlier review button.
        with self.assertRaises(PendingActionConflict):
            self.confirm(priority.pending_action)
        repeat=self.turn(agent,'Category: Payment Issue.\nSubject: UPI payment related issues.')
        self.assertEqual(details.pending_action.confirmation_id,repeat.pending_action.confirmation_id)
        created=self.confirm(details.pending_action)
        replay=self.confirm(details.pending_action)
        self.assertEqual(created.status,'executed')
        self.assertEqual(replay.action_result.data['ticket_ref'],created.action_result.data['ticket_ref'])
        self.assertEqual(replay.action_result.data['status'],'OPEN')
        self.assertEqual(self.ticket_count(),1)
        self.assertFalse(provider.requests)
        with contextlib.closing(database.get_connection()) as conn:
            ticket=conn.execute('SELECT amount, description FROM support_ticket_drafts WHERE confirmation_id=?',
                (str(details.pending_action.confirmation_id),)).fetchone()
            self.assertEqual(ticket['description'],self.complaint)

    def test_english_and_mixed_priority_followups_are_retained_without_model_calls(self):
        for answer in ['Yes.','\u0cb9\u0ccc\u0ca6\u0cc1, high priority \u0cb9\u0cbe\u0c95\u0cc1.']:
            # Each subcase has an independent conversation and proposal.
            from services.conversation_service import create_conversation
            self.conversation=create_conversation(self.arjun)['conversation_id']
            provider=MockLLMProvider([]); agent=AssistantOrchestrator(llm_provider=provider)
            self.turn(agent,self.complaint)
            response=self.turn(agent,answer)
            self.assertEqual(response.pending_action.action.priority,'HIGH')
            self.assertEqual(response.pending_action.action.description,self.complaint)
            self.assertEqual(self.ticket_count(),0)
            self.assertFalse(provider.requests)

    def test_priority_yes_does_not_confirm_ticket_creation(self):
        agent=AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        self.turn(agent,self.complaint)
        pending=self.turn(agent,'Yes.').pending_action
        self.assertIsNotNone(pending)
        self.assertEqual(self.ticket_count(),0)
        self.turn(agent,'Yes.')
        self.assertEqual(self.ticket_count(),0)

    def test_priority_edit_with_kannada_put_word_is_not_ticket_confirmation(self):
        agent=AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        self.turn(agent,self.complaint)
        pending=self.turn(agent,'Yes.').pending_action
        edited=self.turn(agent,'\u0cb9\u0ccc\u0ca6\u0cc1, high priority \u0cb9\u0cbe\u0c95\u0cc1.')
        self.assertEqual(self.ticket_count(),0)
        self.assertEqual(edited.pending_action.confirmation_id,pending.confirmation_id)

    def test_voice_submit_and_same_turn_retry_return_actual_ticket_once(self):
        agent=AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        self.turn(agent,self.complaint,voice=True)
        self.turn(agent,'Yes.',voice=True)
        identity=uuid4()
        created=self.turn(agent,'Confirm, submit the ticket.',voice=True,request_id=identity)
        replay=self.turn(agent,'Confirm, submit the ticket.',voice=True,request_id=identity)
        self.assertEqual(created.assistant_text,replay.assistant_text)
        self.assertRegex(created.assistant_text,r'VS-[A-F0-9]{32}')
        self.assertIn('OPEN',created.assistant_text)
        self.assertEqual(self.ticket_count(),1)

    def test_transcription_rejection_does_not_persist_a_fake_assistant_answer(self):
        agent=AssistantOrchestrator(llm_provider=MockLLMProvider([]),transcriber=GnaniPrismaTranscriber())
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(speech_storage,'UPLOAD_DIR',Path(directory)):
                upload=speech_storage.store_audio_upload(self.arjun,'question.wav','audio/wav',valid_wav())
                response=Mock(status_code=200)
                response.json.return_value={'success':False,'error':{'code':'INVALID_AUDIO','message':'private transcript'}}
                with patch.object(gnani_speech,'API_KEY','offline-key'),patch.object(gnani_speech.requests,'post',return_value=response):
                    request=AssistantTurnRequest(conversation_id=self.conversation,client_turn_id=uuid4(),input_mode='speech',
                        audio_upload_id=upload['audio_upload_id'],output_mode='text')
                    with self.assertLogs('services.speech_adapters',level='WARNING') as logs:
                        with self.assertRaises(InputProcessingUnavailable) as error:
                            agent.process_turn(self.arjun,request)
                self.assertEqual(error.exception.code,'SPEECH_INVALID_AUDIO')
                self.assertFalse(any('private transcript' in line or 'offline-key' in line for line in logs.output))
                self.assertIn('stage=response_validation',' '.join(logs.output))
                self.assertIn('http_status=200',' '.join(logs.output))
                self.assertFalse(get_conversation_history(self.arjun,self.conversation)['items'])


class DemoPrismaTests(unittest.TestCase):
    def test_response_failures_keep_status_and_stage_without_provider_content(self):
        for payload,category in [({'success':False},'provider_unsuccessful'),({'success':True,'transcript':''},'empty_transcript'),([], 'invalid_response')]:
            with tempfile.TemporaryDirectory() as directory:
                path=Path(directory)/'question.wav'; path.write_bytes(valid_wav())
                response=Mock(status_code=200); response.json.return_value=payload
                with patch.object(gnani_speech,'API_KEY','offline'),patch.object(gnani_speech.requests,'post',return_value=response):
                    with self.assertRaises(gnani_speech.PrismaTranscriptionError) as error:
                        gnani_speech.transcribe_audio(path)
                self.assertEqual(error.exception.category,category)
                self.assertEqual(error.exception.stage,'response_validation')
                self.assertEqual(error.exception.http_status,200)

    def test_invalid_json_and_invalid_wav_are_distinguished(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'question.wav'; path.write_bytes(valid_wav())
            response=Mock(status_code=200); response.json.side_effect=ValueError('private provider content')
            with patch.object(gnani_speech,'API_KEY','offline'),patch.object(gnani_speech.requests,'post',return_value=response) as post:
                with self.assertRaises(gnani_speech.PrismaTranscriptionError) as error:
                    gnani_speech.transcribe_audio(path)
                self.assertEqual(error.exception.stage,'response_decode')
                self.assertNotIn('private',str(error.exception))
                path.write_bytes(b'RIFF\x00\x00\x00\x00WAVE')
                with self.assertRaises(gnani_speech.PrismaTranscriptionError) as invalid:
                    gnani_speech.transcribe_audio(path)
                self.assertEqual(invalid.exception.stage,'file_validation')
                self.assertEqual(post.call_count,1)


class DemoGroqTests(unittest.TestCase):
    def test_http_200_malformed_arguments_recover_once_before_execution(self):
        tool=next(tool for tool in _llm_tool_catalog() if tool.name=='search_transactions')
        client,api=mock_groq_client([
            groq_response(tool_calls=[groq_tool_call('bad','search_transactions','{"merchant":')]),
            groq_response(tool_calls=[groq_tool_call('good','search_transactions','{"merchant":"Swiggy"}')])])
        response=GroqLLMProvider('offline','openai/gpt-oss-20b',client=client).generate(
            [LLMMessage('user','Find my Swiggy transactions.')],[tool],response_language='en-IN',required_tools=frozenset({tool.name}))
        self.assertEqual(response.tool_calls[0].arguments,{'merchant':'Swiggy'})
        self.assertEqual(len(api.requests),2)
        self.assertEqual(api.requests[1]['tool_choice'],'required')
        self.assertNotEqual(api.requests[0]['messages'][0]['content'],api.requests[1]['messages'][0]['content'])

    def test_tool_use_failed_recovery_changes_forced_choice_and_preserves_history(self):
        error=RuntimeError('private provider structure')
        error.status_code=400
        error.body={'error':{'code':'tool_use_failed'}}
        tool=next(tool for tool in _llm_tool_catalog() if tool.name=='search_transactions')
        client,api=mock_groq_client([error,groq_response(tool_calls=[groq_tool_call('recovered','search_transactions','{"merchant":"Swiggy"}')])])
        response=GroqLLMProvider('offline','openai/gpt-oss-20b',client=client).generate([
            LLMMessage('user','Earlier merchant details'),LLMMessage('assistant','Earlier context'),
            LLMMessage('user','Find my Swiggy transactions.')],[tool],response_language='en-IN',required_tools=frozenset({tool.name}))
        self.assertEqual(len(api.requests),2)
        self.assertIsInstance(api.requests[0]['tool_choice'],dict)
        self.assertEqual(api.requests[1]['tool_choice'],'required')
        self.assertEqual(len(api.requests[1]['messages']),4)
        self.assertEqual(response.tool_calls[0].arguments,{'merchant':'Swiggy'})

    def test_repeated_malformed_arguments_stop_after_two_attempts(self):
        bad=groq_response(tool_calls=[groq_tool_call('bad','search_transactions','{"merchant":')])
        client,api=mock_groq_client([bad,bad])
        with self.assertRaises(LLMInvalidToolCall):
            GroqLLMProvider('offline','openai/gpt-oss-20b',client=client).generate(
                [LLMMessage('user','Find transactions')],[],response_language='en-IN')
        self.assertEqual(len(api.requests),2)
