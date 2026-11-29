"""Deterministic reliability checks: mocked providers, disposable customer-scoped SQLite."""
import json
from contextlib import closing
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from backend.api_models import AssistantTurnRequest
from backend import test_llm_integration as fixtures
from backend.test_llm_integration import (make_request, make_principal,
                                         mock_groq_client, groq_response, groq_tool_call)
from services import database
from services.assistant_service import (AssistantOrchestrator, AssistantServiceError,
                                       _llm_tool_catalog, _required_tools_for_question, _validate_llm_arguments)
from services.conversation_service import create_conversation, get_conversation_history
from services.llm_adapters import GroqLLMProvider, MockLLMProvider
from services.llm_interfaces import (LLMInvalidToolCall, LLMMessage, LLMProviderRejected,
                                   LLMResponse, LLMTimeout, LLMTool, LLMToolCall)
from services.speech_interfaces import Transcription


def rejection():
    error = RuntimeError('private provider generation must not be logged')
    error.status_code = 400
    error.body = {'error': {'code': 'tool_use_failed', 'failed_generation':'private customer text'}}
    return error


class AssistantReliabilityTests(unittest.TestCase):
    setUp = fixtures.LLMOrchestrationTests.setUp
    tearDown = fixtures.LLMOrchestrationTests.tearDown

    def seed_transactions(self):
        with closing(database.get_connection()) as conn:
            for key, account in [('demo-arjun','TEST-A'),('demo-priya','TEST-B')]:
                customer = conn.execute('SELECT customer_id FROM customers WHERE customer_key=?',(key,)).fetchone()[0]
                conn.execute('INSERT INTO accounts(customer_id,account_number,account_type,balance) VALUES (?,?,?,?)',
                             (customer,account,'SAVINGS',100))
                account_id = conn.execute('SELECT account_id FROM accounts WHERE account_number=?',(account,)).fetchone()[0]
                for index in range(8):
                    conn.execute('INSERT INTO transactions(account_id,transaction_type,amount,merchant,status,transaction_date) VALUES (?,?,?,?,?,?)',
                                 (account_id,'DEBIT',1000*(index+1),'Swiggy' if index%2 else 'Other','SUCCESS',f'2026-10-{index+1:02d}'))
            conn.commit()

    def test_informational_questions_are_direct_even_after_a_banking_turn(self):
        provider = MockLLMProvider([
            LLMResponse(tool_calls=(LLMToolCall('get_account_balance',{},'balance-1'),)),
            LLMResponse(text='No account records were found.'),
            *[LLMResponse(text='An explanation of the requested banking concept.') for _ in range(6)],
        ])
        orchestrator = AssistantOrchestrator(llm_provider=provider)
        first = orchestrator.process_turn(self.principal,make_request('What is my account balance?'))
        for query in ['What is FD?','What is a fixed deposit?','Explain UPI.',
                      'What is the difference between savings and current accounts?',
                      'What is compound interest?','Explain account balance.']:
            response = orchestrator.process_turn(self.principal,make_request(query,first.conversation_id))
            self.assertEqual(response.conversation_id, first.conversation_id)
            self.assertFalse(response.tool_results)
            self.assertFalse(provider.requests[-1][1])
            self.assertFalse(provider.requests[-1][3])

    def test_last_five_is_limited_owner_scoped_and_uses_one_model_call(self):
        self.seed_transactions()
        provider=MockLLMProvider([LLMResponse(tool_calls=(LLMToolCall('get_recent_transactions',{},'recent-1'),))])
        response=AssistantOrchestrator(llm_provider=provider).process_turn(self.principal,make_request('List my last 5 transactions.'))
        rows=response.tool_results[0].data['result']
        self.assertEqual(len(rows),5)
        self.assertEqual(len(provider.requests),1)
        self.assertTrue(all('transaction_ref' in row for row in rows))

    def test_explicit_merchant_filter_cannot_be_dropped_by_model(self):
        self.seed_transactions()
        self.assertEqual(_required_tools_for_question('Find my Swiggy transactions.'),frozenset({'search_transactions'}))
        provider=MockLLMProvider([LLMResponse(tool_calls=(LLMToolCall('search_transactions',{},'search-1'),)),
                                 LLMResponse(text='Retrieved merchant transactions.')])
        response=AssistantOrchestrator(llm_provider=provider).process_turn(self.principal,make_request('Find my Swiggy transactions.'))
        rows=response.tool_results[0].data['result']
        self.assertEqual(len(rows),4)
        self.assertTrue(all(row['merchant']=='Swiggy' for row in rows))

    def test_informational_gate_does_not_override_explicit_record_references(self):
        ref='VS-'+'A'*32
        self.assertEqual(_required_tools_for_question('What is the status of '+ref+'?'),
                         frozenset({'get_support_ticket'}))
        self.assertEqual(_required_tools_for_question('What is FD?',assessment_id=uuid4()),frozenset())

    def test_argument_validation_rejects_nonfinite_bool_unknown_and_nested_values(self):
        for value in [float('nan'),float('inf'),float('-inf'),True]:
            self.assertFalse(_validate_llm_arguments('search_transactions',{'min_amount':value}))
        self.assertFalse(_validate_llm_arguments('get_recent_transactions',{'customer_id':2}))
        self.assertFalse(_validate_llm_arguments('get_recent_transactions',{'limit':0}))
        self.assertFalse(_validate_llm_arguments('get_recent_transactions',[]))
        self.assertFalse(_validate_llm_arguments('propose_create_investigation',{
            'title':'title','category':'OTHER','summary':'a summary',
            'evidence':[{'evidence_type':'MESSAGE_ASSESSMENT','assessment_id':'invalid'}]}))

    def test_all_catalog_schemas_have_valid_groq_envelopes(self):
        names=set()
        for tool in _llm_tool_catalog():
            declaration=GroqLLMProvider._tool_definition(tool)
            self.assertEqual(declaration['type'],'function')
            self.assertEqual(declaration['function']['parameters']['type'],'object')
            json.dumps(declaration,allow_nan=False)
            self.assertNotIn(tool.name,names)
            names.add(tool.name)
        with self.assertRaises(LLMProviderRejected):
            GroqLLMProvider._tool_definition(LLMTool('bad name','bad',{'type':'object'}))

    def test_rejection_of_optional_filter_tool_retries_schema_without_inventing_empty_arguments(self):
        tool=next(tool for tool in _llm_tool_catalog() if tool.name=='search_transactions')
        client,api=mock_groq_client([rejection(),groq_response(tool_calls=[groq_tool_call('search-1',tool.name,'{"merchant":"Swiggy"}')])])
        adapter=GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client)
        response=adapter.generate([LLMMessage('user','Find my Swiggy transactions.')],[tool],response_language='en-IN',required_tools=frozenset({tool.name}))
        self.assertEqual(response.tool_calls[0].arguments,{'merchant':'Swiggy'})
        self.assertEqual(len(api.requests),2)
        self.assertGreaterEqual(api.requests[0]['timeout'],api.requests[1]['timeout'])

    def test_repeated_provider_rejection_is_bounded_and_safe(self):
        tool=next(tool for tool in _llm_tool_catalog() if tool.name=='search_transactions')
        client,api=mock_groq_client([rejection(),rejection()])
        adapter=GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client)
        with self.assertRaises(LLMProviderRejected):
            adapter.generate([LLMMessage('user','Find my Swiggy transactions.')],[tool],response_language='en-IN',required_tools=frozenset({tool.name}))
        self.assertEqual(len(api.requests),2)

    def test_timeout_retries_once_and_recovers_or_returns_timeout(self):
        for tail in [groq_response('Recovered answer.'),TimeoutError('private')]:
            client,api=mock_groq_client([TimeoutError('private'),tail])
            adapter=GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client)
            with patch.dict('os.environ',{'VAANISHIELD_GROQ_MAX_RETRIES':'1'}):
                if isinstance(tail,Exception):
                    with self.assertRaises(LLMTimeout):
                        adapter.generate([LLMMessage('user','Explain UPI.')],[],response_language='en-IN')
                else:
                    self.assertEqual(adapter.generate([LLMMessage('user','Explain UPI.')],[],response_language='en-IN').text,'Recovered answer.')
            self.assertEqual(len(api.requests),2)

    def test_missing_malformed_duplicate_and_nonfinite_json_arguments_are_safe(self):
        for raw in [None,'','not-json','[]','{"limit":1,"limit":5}','{"limit":NaN}']:
            client,_=mock_groq_client([groq_response(tool_calls=[groq_tool_call('bad-1','get_recent_transactions',raw)])]*2)
            with self.assertRaises(LLMInvalidToolCall):
                GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client).generate(
                    [LLMMessage('user','Show transactions')],[],response_language='en-IN')

    def test_wrong_tool_result_association_fails_before_network(self):
        client,api=mock_groq_client([])
        with self.assertRaises(LLMInvalidToolCall):
            GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client).generate([
                LLMMessage('assistant',tool_calls=(LLMToolCall('get_account_balance',{},'one'),)),
                LLMMessage('tool','{}',tool_call_id='two',tool_name='get_account_balance')],[],response_language='en-IN')
        self.assertFalse(api.requests)

    def test_duplicate_call_id_or_operation_never_executes_twice(self):
        for second_id in ['balance-1','balance-2']:
            provider=MockLLMProvider([LLMResponse(tool_calls=(LLMToolCall('get_account_balance',{},'balance-1'),)),
                                     LLMResponse(tool_calls=(LLMToolCall('get_account_balance',{},second_id),))])
            with patch('services.assistant_service.execute_tool',return_value=[]) as execute:
                with self.assertRaises(AssistantServiceError) as raised:
                    AssistantOrchestrator(llm_provider=provider).process_turn(self.principal,make_request('What is my balance?'))
            self.assertEqual(raised.exception.code,'INVALID_TOOL_ARGUMENTS')
            execute.assert_called_once()

    def test_tool_and_database_failures_are_categorized_without_model_fabrication(self):
        for error,code in [(RuntimeError('private'),'TOOL_EXECUTION_FAILED'),(sqlite3.OperationalError('private'),'DATABASE_UNAVAILABLE')]:
            provider=MockLLMProvider([LLMResponse(tool_calls=(LLMToolCall('get_account_balance',{},'balance-1'),)),
                                     LLMResponse(text='Invented balance 999999.')])
            with patch('services.assistant_service.execute_tool',side_effect=error):
                with self.assertRaises(AssistantServiceError) as raised:
                    AssistantOrchestrator(llm_provider=provider).process_turn(self.principal,make_request('What is my balance?'))
            self.assertEqual(raised.exception.code,code)
            self.assertNotIn('999999',str(raised.exception))
            self.assertEqual(len(provider.requests),1)

    def test_voice_and_text_share_history_tool_selection_and_customer_scope(self):
        conversation=create_conversation(self.principal)
        provider=MockLLMProvider([LLMResponse(text='An FD is a fixed deposit.'),LLMResponse(text='UPI is a payment system.')])
        transcriber=SimpleNamespace(transcribe=lambda *args:Transcription('What is FD?',('en-IN',)))
        orchestrator=AssistantOrchestrator(llm_provider=provider,transcriber=transcriber)
        voice=AssistantTurnRequest(conversation_id=conversation['conversation_id'],client_turn_id=uuid4(),input_mode='speech',
                                   audio_upload_id=uuid4(),output_mode='text')
        spoken=orchestrator.process_turn(self.principal,voice)
        typed=orchestrator.process_turn(self.principal,make_request('Explain UPI.',spoken.conversation_id))
        self.assertEqual(spoken.transcript,'What is FD?')
        self.assertEqual(spoken.conversation_id,typed.conversation_id)
        self.assertTrue(any(message.content=='What is FD?' for message in provider.requests[-1][0]))
        self.assertTrue(all(not request[1] for request in provider.requests))
        from services.conversation_service import ConversationNotFoundError
        with self.assertRaises(ConversationNotFoundError):
            orchestrator.process_turn(make_principal('demo-priya'),make_request('Explain UPI.',spoken.conversation_id))
        self.assertEqual(len(provider.requests),2)

    def test_failed_generation_can_be_retried_without_poisoning_history(self):
        provider=MockLLMProvider([LLMProviderRejected('private failure'),LLMResponse(text='A fixed deposit explanation.')])
        orchestrator=AssistantOrchestrator(llm_provider=provider)
        conversation=create_conversation(self.principal)
        request=make_request('What is FD?',conversation['conversation_id'])
        with self.assertRaises(AssistantServiceError) as raised:
            orchestrator.process_turn(self.principal,request)
        self.assertEqual(raised.exception.code,'PROVIDER_REJECTED')
        response=orchestrator.process_turn(self.principal,request)
        self.assertEqual(response.assistant_text,'A fixed deposit explanation.')
        self.assertFalse(any('provider rejected' in message.content.lower() for message in provider.requests[-1][0]))

    def test_correlated_stages_include_sql_history_provider_serialization_and_total(self):
        client,api=mock_groq_client([groq_response(tool_calls=[groq_tool_call('balance-1','get_account_balance','{}')]),groq_response('No accounts were found.')])
        orchestrator=AssistantOrchestrator(llm_provider=GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client))
        with self.assertLogs('services.assistant_service',level='INFO') as logs:
            orchestrator.process_turn(self.principal,make_request('What is my balance?'))
        events=[json.loads(line.split('assistant_execution_trace ',1)[1]) for line in logs.output if 'assistant_execution_trace ' in line]
        stages={event.get('stage') for event in events}
        self.assertTrue({'database_query','conversation_history','provider_request','tool_result_serialization','llm_generation'}.issubset(stages))
        self.assertEqual(len({event['correlation_id'] for event in events}),1)
        self.assertTrue(any(event['event']=='turn_completed' for event in events))
        self.assertFalse(any('demo-arjun' in line or 'SELECT ' in line or 'offline-key' in line for line in logs.output))

    def test_transcription_failure_and_tts_failure_have_distinct_categories(self):
        transcriber=SimpleNamespace(transcribe=lambda *args: (_ for _ in ()).throw(RuntimeError('private')))
        orchestrator=AssistantOrchestrator(llm_provider=MockLLMProvider([]),transcriber=transcriber)
        voice=AssistantTurnRequest(client_turn_id=uuid4(),input_mode='speech',audio_upload_id=uuid4(),output_mode='text')
        with self.assertRaises(AssistantServiceError) as raised:
            orchestrator.process_turn(self.principal,voice)
        self.assertEqual(raised.exception.code,'SPEECH_TRANSCRIPTION_FAILED')
        synth=SimpleNamespace(synthesize=lambda *args: (_ for _ in ()).throw(RuntimeError('private')))
        orchestrator=AssistantOrchestrator(llm_provider=MockLLMProvider([LLMResponse(text='A fixed deposit explanation.')]),synthesizer=synth)
        request=make_request('What is FD?'); request.output_mode='speech_and_text'
        response=orchestrator.process_turn(self.principal,request)
        self.assertEqual(response.assistant_text,'A fixed deposit explanation.')
        self.assertEqual(response.speech_error_code,'SPEECH_SYNTHESIS_FAILED')
        self.assertIsNone(response.speech_output)

    def test_exhausted_deadline_does_not_launch_a_retry(self):
        client,api=mock_groq_client([TimeoutError('private')])
        adapter=GroqLLMProvider('offline-key','openai/gpt-oss-20b',client=client)
        clock=iter([0,0,0,26])
        with patch('services.llm_adapters.time.monotonic',side_effect=lambda:next(clock)):
            with self.assertRaises(LLMTimeout):
                adapter.generate([LLMMessage('user','Explain UPI.')],[],response_language='en-IN')
        self.assertEqual(len(api.requests),1)

    def test_calendar_and_range_validation_happens_before_execution(self):
        for arguments in [{'start_date':'2026-99-01'}, {'start_date':'2026-11-10','end_date':'2026-01-01'},
                          {'min_amount':5000,'max_amount':1000}, {'min_amount':10**400}]:
            self.assertFalse(_validate_llm_arguments('search_transactions',arguments))

    def test_nonfinite_tool_result_is_a_safe_tool_failure(self):
        provider=MockLLMProvider([LLMResponse(tool_calls=(LLMToolCall('get_account_balance',{},'balance-1'),))])
        with patch('services.assistant_service.execute_tool',return_value=[{'balance':float('nan')}]):
            with self.assertRaises(AssistantServiceError) as raised:
                AssistantOrchestrator(llm_provider=provider).process_turn(self.principal,make_request('What is my balance?'))
        self.assertEqual(raised.exception.code,'TOOL_EXECUTION_FAILED')

    def test_transient_database_failure_marks_saved_request_retryable(self):
        conversation=create_conversation(self.principal)
        request=make_request('What is FD?',conversation['conversation_id'])
        provider=MockLLMProvider([LLMResponse(text='A fixed deposit explanation.')])
        orchestrator=AssistantOrchestrator(llm_provider=provider)
        with patch.object(orchestrator,'_llm_response',side_effect=sqlite3.OperationalError('private')):
            with self.assertRaises(AssistantServiceError) as raised:
                orchestrator.process_turn(self.principal,request)
        self.assertEqual(raised.exception.code,'DATABASE_UNAVAILABLE')
        response=orchestrator.process_turn(self.principal,request)
        self.assertEqual(response.assistant_text,'A fixed deposit explanation.')

    def test_server_normalized_duplicate_search_does_not_execute_twice(self):
        provider=MockLLMProvider([
            LLMResponse(tool_calls=(LLMToolCall('search_transactions',{'merchant':'Other'},'first'),)),
            LLMResponse(tool_calls=(LLMToolCall('search_transactions',{'merchant':'Swiggy'},'second'),))])
        with patch('services.assistant_service.execute_tool',return_value=[]) as execute:
            with self.assertRaises(AssistantServiceError) as raised:
                AssistantOrchestrator(llm_provider=provider).process_turn(self.principal,make_request('Find my Swiggy transactions.'))
        self.assertEqual(raised.exception.code,'INVALID_TOOL_ARGUMENTS')
        execute.assert_called_once_with('search_transactions',self.principal,{'merchant':'Swiggy'})


if __name__=='__main__':
    unittest.main()
