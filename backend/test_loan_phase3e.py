"""Disposable database tests for integrated read-only advisory evidence."""
import contextlib,json,unittest
from datetime import date
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import uuid4
from backend import auth,test_loan_phase3d as fixtures
from services import database,banking_service,loan_schedule_service as schedules
from services.loan_advisor_service import get_loan_advice
from services.loan_advisor_assistant import advisor_turn
from services.agent_tools import execute_tool
from services.loan_simulation_service import simulate
from services.loan_eligibility_service import EligibilityNotFound

class AdvisorTests(unittest.TestCase):
    setUp=fixtures.EligibilityTests.setUp
    tearDown=fixtures.EligibilityTests.tearDown
    history=fixtures.EligibilityTests.history
    snapshot=fixtures.EligibilityTests.snapshot
    def advice(self,payload=None,day=date(2025,3,31)):
        return get_loan_advice(self.arjun_principal,payload,as_of_date=day)
    def test_integrated_obligations_provenance_and_no_mutation(self):
        self.history();before=self.snapshot();result=self.advice({'monthly_income':'50000'})
        self.assertEqual(before,self.snapshot());self.assertEqual(result,self.advice({'monthly_income':'50000'}))
        upcoming=result['sources']['upcoming'];self.assertEqual(upcoming['due_7_days_count'],1)
        self.assertGreaterEqual(Decimal(upcoming['due_90_days_amount']),Decimal(upcoming['due_30_days_amount']))
        priorities=[{'HIGH':0,'MEDIUM':1,'LOW':2}[r['priority']] for r in result['recommendations']]
        self.assertEqual(priorities,sorted(priorities))
        for rec in result['recommendations']:
            self.assertTrue(rec['suggested_next_step']);self.assertTrue(rec['limitations'])
            for evidence in rec['supporting_evidence']:
                value=result['sources'][evidence['source']]
                for part in evidence['path'].split('.'):
                    value=value[int(part)] if isinstance(value,list) else value[part]
                self.assertEqual(value,evidence['value'])
        self.assertEqual(result['sources']['burden_trend']['status'],'UNAVAILABLE')
    def test_multiple_loans_and_cluster(self):
        self.history()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO loans(account_id,loan_type,principal_amount,interest_rate,tenure_months,outstanding_amount,status,monthly_emi,remaining_tenure_months,next_emi_date) VALUES(1,'PERSONAL',10000,12,12,10000,'ACTIVE',900,12,'2025-04-02')");conn.commit()
        ref=next(l['loan_ref'] for l in banking_service.get_loan_details('demo-arjun') if l['loan_ref']!=self.arjun_loan_ref)
        schedules.generate_loan_repayment_schedule('demo-arjun',ref)
        result=self.advice();self.assertEqual(result['sources']['coverage']['included_loans'],2)
        cluster=next(r for r in result['recommendations'] if r['code']=='EMI_CLUSTER')
        self.assertEqual(cluster['supporting_evidence'][0]['value'][0]['distinct_loan_count'],2)
    def test_overdue_late_and_priority(self):
        self.history(late=True);r=self.advice(day=date(2025,5,1))
        codes={i['code']:i for i in r['recommendations']}
        self.assertEqual(codes['OVERDUE']['priority'],'HIGH');self.assertEqual(codes['LATE_HISTORY']['priority'],'MEDIUM')
    def test_explicit_missing_nonpositive_income_and_no_profile_inference(self):
        self.history()
        for value in (None,'0','-100'):
            r=self.advice({'monthly_income':value})
            self.assertIsNone(r['sources']['eligibility']['affordability_indicators']['emi_to_stated_income_percent'])
            self.assertTrue(any(i['code']=='INCOME_MISSING' for i in r['recommendations']))
        self.assertFalse(self.advice({'monthly_income':'50000'})['sources']['eligibility']['user_provided_inputs']['income_verified'])
    def test_missing_schedule_keeps_records_but_inconsistent_schedule_is_excluded(self):
        before=self.snapshot();r=self.advice();self.assertEqual(before,self.snapshot())
        self.assertNotEqual(r['overall_situation'],'PARTIAL_RECORDS');self.assertEqual(r['sources']['coverage']['excluded_loans'],0)
        self.assertEqual(len(r['sources']['health']),1)
        self.assertIsNone(r['sources']['eligibility']['recorded_factors']['total_monthly_emi'])
        self.history()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE loans SET outstanding_amount=1 WHERE loan_id=1");conn.commit()
        self.assertEqual(self.advice()['sources']['coverage']['excluded_loans'],1)
    def test_simulator_reuse_and_estimates_are_not_executed(self):
        data=self.history();strategy={'extra_monthly':'1000'}
        before=self.snapshot()
        with patch('services.loan_advisor_service._simulate',wraps=__import__('services.loan_advisor_service',fromlist=['_simulate'])._simulate) as calculation:
            result=self.advice({'loan_ref':self.arjun_loan_ref,'scenarios':[strategy]})
            calculation.assert_called_once();self.assertIsNotNone(calculation.call_args.kwargs['_conn'])
        direct=simulate('demo-arjun',self.arjun_loan_ref,{'scenarios':[strategy]})
        self.assertEqual(result['sources']['simulations'][0],direct)
        self.assertEqual(before,self.snapshot())
        self.assertTrue(any(r['category']=='HYPOTHETICAL_SAVINGS' for r in result['recommendations']))
        date_value=data['installments'][2]['due_date']
        r=self.advice({'loan_ref':self.arjun_loan_ref,'scenarios':[{'prepayments':[{'amount':'1000','date':date_value}]}]})
        self.assertGreater(Decimal(r['sources']['simulations'][0]['scenarios'][1]['interest_savings']),0)
    def test_api_auth_owner_validation_no_ids_and_readonly(self):
        self.history();before=self.snapshot()
        r=self.client.post('/api/v1/me/loan-advisor',json={});self.assertEqual(r.status_code,200)
        for word in ('customer_id','loan_id','account_id','password','account_number'):
            self.assertNotIn(word,json.dumps(r.json()))
        for ref in (self.priya_loan_ref,'VSL-'+'0'*24,'invalid'):
            self.assertEqual(self.client.post(f'/api/v1/me/loans/{ref}/advisor',json={}).status_code,404)
        self.assertEqual(self.client.post('/api/v1/me/loan-advisor',json={'monthly_income':'NaN'}).status_code,422)
        self.assertEqual(before,self.snapshot())
        self.client.app.dependency_overrides.pop(auth.get_authenticated_principal,None)
        self.assertEqual(self.client.post('/api/v1/me/loan-advisor',json={}).status_code,401)
    def test_no_automatic_scenario_or_invented_figures(self):
        self.history();r=self.advice()
        self.assertEqual(r['sources']['simulations'],[])
        self.assertFalse(any(x['category']=='HYPOTHETICAL_SAVINGS' for x in r['recommendations']))
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("DELETE FROM loan_public_refs WHERE loan_ref=?",(self.arjun_loan_ref,));conn.commit()
        before=self.snapshot();self.advice();self.assertEqual(before,self.snapshot())

    def test_unreadable_core_terms_reduce_coverage_and_bad_scenario_is_unavailable(self):
        self.history()
        invalid=self.advice({'loan_ref':self.arjun_loan_ref,'scenarios':[{'increased_emi':'1'}]})
        self.assertEqual(invalid['sources']['simulations'],[])
        self.assertTrue(any('Simulation unavailable' in item for item in invalid['limitations']))
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE loans SET tenure_months='unreadable' WHERE loan_id=1");conn.commit()
        result=self.advice()
        self.assertEqual(result['overall_situation'],'PARTIAL_RECORDS')
        self.assertTrue(any('core terms' in item for item in result['limitations']))
    def test_orchestrator_advice_never_proposes_payment(self):
        from services.assistant_service import AssistantOrchestrator
        from backend.api_models import AssistantTurnRequest
        self.history()
        with patch('services.assistant_service.create_llm_provider',return_value=None):agent=AssistantOrchestrator()
        def snap():
            with contextlib.closing(database.get_connection()) as conn:
                return {t:[tuple(r) for r in conn.execute('SELECT * FROM '+t)] for t in ('loans','accounts','transactions','pending_actions','loan_repayments')}
        before=snap()
        r=agent.process_turn(self.arjun_principal,AssistantTurnRequest(client_turn_id=uuid4(),input_mode='text',output_mode='text',text='Give me a complete loan health review; pay EMI'))
        self.assertIsNone(r.pending_action);self.assertEqual([t.tool_name for t in r.tool_results],['get_loan_advice'])
        self.assertEqual(before,snap())

    def test_english_hindi_kannada_and_hypothetical_requests(self):
        self.history()
        for text, language, marker in (
            ('What should I focus on with my loans this month?', 'en-IN', 'Loan advice only'),
            ('ऋण सलाह और समीक्षा दें', 'hi-IN', 'भुगतान'),
            ('ಸಾಲ ಸಲಹೆ ಮತ್ತು ಪರಿಶೀಲನೆ', 'kn-IN', 'ಪಾವತಿ'),
        ):
            response, tools, pending = advisor_turn(self.arjun_principal,text,language,execute_tool)
            self.assertIn(marker,response);self.assertIsNone(pending)
            self.assertEqual(tools[0].tool_name,'get_loan_advice')
        response, tools, pending = advisor_turn(self.arjun_principal,'What happens if I pay an additional ₹2,000 every month?','en-IN',execute_tool)
        self.assertIsNone(pending)
        self.assertTrue(tools[0].data['sources']['simulations'])
        actual=tools[0].data['sources']['simulations'][0]['scenarios'][1]
        self.assertIn('estimated interest savings INR '+actual['interest_savings'],response)
        self.assertIsNone(advisor_turn(self.arjun_principal,'Create a support ticket about my loan review','en-IN',execute_tool))


class IssueBLoanRemediationTests(unittest.TestCase):
    """Issue B routing, recorded-value provenance and missing-schedule coverage."""

    setUp = fixtures.EligibilityTests.setUp
    tearDown = fixtures.EligibilityTests.tearDown
    snapshot = fixtures.EligibilityTests.snapshot

    def recorded_loan(self):
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute(
                "UPDATE loans SET principal_amount=500000,outstanding_amount=320000,"
                "monthly_emi=13080,interest_rate=11.5,tenure_months=48,remaining_tenure_months=28,"
                "next_emi_date='2026-12-05' WHERE loan_id=1"
            )
            conn.commit()

    def turn(self, text):
        from backend.api_models import AssistantTurnRequest
        from services.assistant_service import AssistantOrchestrator
        from services.llm_adapters import MockLLMProvider
        return AssistantOrchestrator(llm_provider=MockLLMProvider([])).process_turn(
            self.arjun_principal,
            AssistantTurnRequest(client_turn_id=uuid4(),input_mode='text',output_mode='text',text=text),
        )

    def assert_breakdown(self, text):
        for expected in ('Recorded principal: INR 500,000.00',
                         'Recorded outstanding balance: INR 320,000.00',
                         'Recorded monthly EMI: INR 13,080.00',
                         'Recorded interest rate: 11.5%', '2026-12-05'):
            self.assertIn(expected, text)

    def test_valid_record_without_schedule_retains_advisor_coverage_and_emi(self):
        self.recorded_loan();before=self.snapshot()
        result=get_loan_advice(self.arjun_principal,as_of_date=date(2026,11,15))
        self.assertEqual(before,self.snapshot())
        self.assertNotEqual(result['overall_situation'],'PARTIAL_RECORDS')
        self.assertTrue(result['sources']['coverage']['complete'])
        self.assertTrue(result['sources']['eligibility']['recorded_factors']['loans'][0]['records_consistent'])
        self.assertEqual(result['sources']['repayment']['monthly_emi_burden']['total_monthly_emi'],'13080.00')
        factors=result['sources']['eligibility']['recorded_factors']
        self.assertEqual(factors['loan_record_monthly_emi'],'13080.00')
        self.assertEqual(factors['total_outstanding'],'320000.00')
        for key in ('total_monthly_emi','overdue_amount','on_time_paid_installments','late_paid_installments'):
            self.assertIsNone(factors[key])
        self.assertTrue(any('No active repayment schedule' in item for item in result['limitations']))
        self.assertEqual(result['sources']['simulations'],[])

    def test_valid_schedule_preserves_schedule_indicators_and_recorded_breakdown(self):
        self.recorded_loan()
        data=schedules.generate_loan_repayment_schedule('demo-arjun',self.arjun_loan_ref)
        before=self.snapshot()
        result=get_loan_advice(self.arjun_principal,{'monthly_income':'50000'},as_of_date=date(2026,11,15))
        self.assertTrue(result['sources']['coverage']['complete'])
        self.assertEqual(result['sources']['eligibility']['recorded_factors']['total_monthly_emi'],data['monthly_emi'])
        self.assertEqual(before,self.snapshot())
        text,tools,pending=advisor_turn(self.arjun_principal,'Review my loan and give loan advice.','en-IN',execute_tool)
        self.assertIn('Recorded principal: INR 500,000.00',text)
        self.assertIn('Schedule-verified monthly EMI:',text)
        self.assertEqual([t.tool_name for t in tools],['get_loan_advice'])
        self.assertIsNone(pending)

    def test_present_but_empty_schedule_is_inconsistent_not_merely_missing(self):
        self.recorded_loan()
        schedules.generate_loan_repayment_schedule('demo-arjun',self.arjun_loan_ref)
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('DELETE FROM loan_repayments WHERE schedule_id IN (SELECT schedule_id FROM loan_repayment_schedules WHERE loan_id=1)')
            conn.commit()
        before=self.snapshot()
        result=get_loan_advice(self.arjun_principal,{'monthly_income':'50000'},as_of_date=date(2026,11,15))
        self.assertEqual(result['overall_situation'],'PARTIAL_RECORDS')
        self.assertFalse(result['sources']['eligibility']['recorded_factors']['loans'][0]['records_consistent'])
        self.assertIsNone(result['sources']['eligibility']['affordability_indicators']['emi_to_stated_income_percent'])
        self.assertEqual(before,self.snapshot())

    def test_corrupt_schedule_cannot_fall_back_to_valid_recorded_emi(self):
        self.recorded_loan()
        schedules.generate_loan_repayment_schedule('demo-arjun',self.arjun_loan_ref)
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('UPDATE loan_repayment_schedules SET monthly_emi=1 WHERE loan_id=1')
            conn.commit()
        result=get_loan_advice(self.arjun_principal,{'monthly_income':'50000'},as_of_date=date(2026,11,15))
        self.assertEqual(result['overall_situation'],'PARTIAL_RECORDS')
        self.assertEqual(result['sources']['coverage']['included_loans'],0)
        self.assertIsNone(result['sources']['eligibility']['recorded_factors']['total_monthly_emi'])

    def test_advisor_without_schedule_renders_breakdown_without_invented_history(self):
        self.recorded_loan();before=self.snapshot()
        text,tools,pending=advisor_turn(self.arjun_principal,'Give me loan advice and review my loan.','en-IN',execute_tool)
        self.assert_breakdown(text)
        self.assertNotIn('PARTIAL_RECORDS',text)
        self.assertIn('No active repayment schedule',text)
        self.assertIn('paid-installment history are unavailable',text)
        self.assertIn('external liabilities',text)
        self.assertEqual([t.tool_name for t in tools],['get_loan_advice'])
        self.assertIsNone(pending)
        self.assertEqual(before,self.snapshot())

    def test_native_affordability_has_owned_breakdown_and_missing_income_limits(self):
        from services.loan_eligibility_assistant import eligibility_turn
        self.recorded_loan();before=self.snapshot()
        text,tools,pending=eligibility_turn(self.arjun_principal,'Can I afford another loan EMI?','en-IN',execute_tool)
        self.assert_breakdown(text)
        self.assertEqual([t.tool_name for t in tools],['assess_loan_eligibility','get_loan_details'])
        self.assertEqual(tools[0].data['status'],'INSUFFICIENT_DATA')
        self.assertIsNone(tools[0].data['affordability_indicators']['emi_to_stated_income_percent'])
        self.assertIsNone(tools[0].data['affordability_indicators']['income_less_existing_emi'])
        self.assertIn('External liabilities and living expenses',text)
        self.assertIn('No active repayment schedule',text)
        self.assertIsNone(pending)
        self.assertEqual(before,self.snapshot())

    def test_recorded_emi_ratio_is_arithmetic_not_an_affordability_verdict(self):
        from services.loan_eligibility_assistant import eligibility_turn
        self.recorded_loan()
        text,tools,_=eligibility_turn(self.arjun_principal,'Can I afford an additional EMI? My monthly income is 50000','en-IN',execute_tool)
        indicators=tools[0].data['affordability_indicators']
        self.assertEqual(indicators['emi_to_stated_income_percent'],'26.16')
        self.assertEqual(indicators['income_less_existing_emi'],'36920.00')
        self.assertEqual(tools[0].data['status'],'INSUFFICIENT_DATA')
        self.assertFalse(tools[0].data['user_provided_inputs']['income_verified'])
        self.assertIn('independent arithmetic',text)
        self.assertIn('External liabilities and living expenses',text)
        self.assert_breakdown(text)

    def test_missing_recorded_emi_does_not_display_tool_estimate_as_recorded(self):
        from services.loan_eligibility_assistant import eligibility_turn
        self.recorded_loan()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('UPDATE loans SET monthly_emi=NULL WHERE loan_id=1');conn.commit()
        text,tools,_=eligibility_turn(self.arjun_principal,'Can I afford another loan EMI?','en-IN',execute_tool)
        self.assertIsNotNone(tools[1].data['result'][0]['monthly_emi'])
        self.assertIn('Recorded monthly EMI: unavailable',text)
        self.assertNotIn('Recorded monthly EMI: INR 0.00',text)
        self.assertIsNone(tools[0].data['recorded_factors']['loans'][0]['loan_record_monthly_emi'])

    def test_compound_details_and_additional_emi_falls_through_to_coordinator(self):
        self.recorded_loan()
        for prompt in (
            'Show my loan details and tell me whether I can afford an additional EMI.',
            'Show my existing loan details, assess an additional loan, and calculate my total EMI burden.',
        ):
            with self.subTest(prompt=prompt):
                execute=Mock()
                self.assertIsNone(advisor_turn(self.arjun_principal,prompt,'en-IN',execute))
                execute.assert_not_called()
        response=self.turn('Show my loan details and tell me whether I can afford an additional EMI.')
        self.assertEqual({t.tool_name for t in response.tool_results},{'get_loan_details','assess_loan_eligibility'})
        self.assertTrue(all(t.status=='succeeded' for t in response.tool_results))
        self.assertIn('500,000.00',response.assistant_text)
        self.assertIn('13,080.00',response.assistant_text)
        self.assertIsNone(response.pending_action)

    def test_standalone_additional_emi_and_monthly_contribution_remain_advisory(self):
        self.recorded_loan()
        for prompt in ('Explain an additional EMI.','What happens if I pay an additional INR 2000 every month?'):
            with self.subTest(prompt=prompt):
                response=self.turn(prompt)
                self.assertEqual([t.tool_name for t in response.tool_results],['get_loan_advice'])
                self.assertIn('Loan advice only',response.assistant_text)
                self.assertIsNone(response.pending_action)

    def test_standalone_affordability_keeps_native_eligibility_workflow(self):
        self.recorded_loan()
        for prompt in ('Can I afford another loan EMI?','Can I afford an additional EMI?'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(advisor_turn(self.arjun_principal,prompt,'en-IN',execute_tool))
                response=self.turn(prompt)
                self.assertEqual([t.tool_name for t in response.tool_results],['assess_loan_eligibility','get_loan_details'])
                self.assert_breakdown(response.assistant_text)
                self.assertIsNone(response.pending_action)

    def test_normal_loan_details_do_not_activate_advisor(self):
        from services.llm_interfaces import LLMResponse, LLMToolCall
        from services.llm_adapters import MockLLMProvider
        from services.assistant_service import AssistantOrchestrator
        from backend.api_models import AssistantTurnRequest
        self.recorded_loan()
        self.assertIsNone(advisor_turn(self.arjun_principal,'Show my loan details.','en-IN',execute_tool))
        provider=MockLLMProvider([
            LLMResponse(tool_calls=(LLMToolCall('get_loan_details',{},'loan-details'),)),
            LLMResponse(text='Here are your loan details.'),
        ])
        response=AssistantOrchestrator(llm_provider=provider).process_turn(self.arjun_principal,
            AssistantTurnRequest(client_turn_id=uuid4(),input_mode='text',output_mode='text',text='Show my loan details.'))
        self.assertEqual([t.tool_name for t in response.tool_results],['get_loan_details'])

    def test_breakdown_tool_failure_retains_assessment_and_reports_failure(self):
        from services.loan_eligibility_assistant import eligibility_turn
        self.recorded_loan()
        def execute(name,principal,args):
            if name=='get_loan_details':raise PermissionError('not available')
            return execute_tool(name,principal,args)
        text,tools,pending=eligibility_turn(self.arjun_principal,'Can I afford another loan EMI?','en-IN',execute)
        self.assertEqual([t.status for t in tools],['succeeded','failed'])
        self.assertEqual(tools[1].tool_name,'get_loan_details')
        self.assertIn('breakdown is unavailable',text)
        self.assertIsNone(pending)

    def test_foreign_loan_and_revoked_session_cannot_retrieve_breakdown(self):
        from services.loan_eligibility_assistant import eligibility_turn
        self.recorded_loan()
        execute=Mock(wraps=execute_tool)
        text,tools,_=eligibility_turn(self.arjun_principal,'Can I afford an EMI for '+self.priya_loan_ref+'?','en-IN',execute)
        self.assertEqual(tools,[])
        self.assertEqual([c.args[0] for c in execute.call_args_list],['assess_loan_eligibility'])
        self.assertNotIn(self.priya_loan_ref,text)
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO revoked_sessions(session_id,customer_key,revoked_at,expires_at) VALUES(?,?,?,?)",(str(self.arjun_principal.session_id),'demo-arjun','2026-01-01','2030-01-01'));conn.commit()
        execute.reset_mock()
        text,tools,_=eligibility_turn(self.arjun_principal,'Can I afford another loan EMI?','en-IN',execute)
        self.assertEqual(tools,[])
        self.assertEqual([c.args[0] for c in execute.call_args_list],['assess_loan_eligibility'])

    def test_mixed_schedules_include_recorded_obligations_without_partial_schedule_totals(self):
        self.recorded_loan()
        schedule=schedules.generate_loan_repayment_schedule('demo-arjun',self.arjun_loan_ref)
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute(
                "INSERT INTO loans(account_id,loan_type,principal_amount,interest_rate,tenure_months,"
                "outstanding_amount,status,monthly_emi,remaining_tenure_months,next_emi_date) "
                "VALUES(1,'PERSONAL',10000,12,12,10000,'ACTIVE',900,12,'2026-12-05')"
            )
            conn.commit()
        banking_service.get_loan_details('demo-arjun')
        before=self.snapshot()
        result=get_loan_advice(self.arjun_principal,{'monthly_income':'50000'},as_of_date=date(2026,11,15))
        self.assertTrue(result['sources']['coverage']['complete'])
        factors=result['sources']['eligibility']['recorded_factors']
        expected=Decimal(schedule['monthly_emi'])+Decimal('900')
        self.assertEqual(Decimal(factors['loan_record_monthly_emi']),expected)
        self.assertIsNone(factors['total_monthly_emi'])
        self.assertIsNone(factors['overdue_amount'])
        self.assertIsNone(factors['on_time_paid_installments'])
        self.assertEqual(result['sources']['eligibility']['affordability_indicators']['emi_to_stated_income_percent'],
                         str((expected/Decimal('50000')*100).quantize(Decimal('0.01'))))
        self.assertEqual(before,self.snapshot())


class AdditionalEmiAffordabilityTests(unittest.TestCase):
    """B3: proposed EMI arithmetic and explicit limits, entirely offline."""

    setUp = fixtures.EligibilityTests.setUp
    tearDown = fixtures.EligibilityTests.tearDown
    snapshot = fixtures.EligibilityTests.snapshot

    def prepare_recorded_loan(self):
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute(
                "UPDATE loans SET principal_amount=500000,outstanding_amount=320000,"
                "monthly_emi=13080,interest_rate=11.5,tenure_months=48,remaining_tenure_months=28,"
                "next_emi_date='2026-12-05' WHERE loan_id=1"
            )
            conn.commit()

    def native(self, prompt):
        from services.loan_eligibility_assistant import eligibility_turn
        return eligibility_turn(self.arjun_principal, prompt, 'en-IN', execute_tool)

    def turn(self, prompt):
        from backend.api_models import AssistantTurnRequest
        from services.assistant_service import AssistantOrchestrator
        from services.llm_adapters import MockLLMProvider
        return AssistantOrchestrator(llm_provider=MockLLMProvider([])).process_turn(
            self.arjun_principal,
            AssistantTurnRequest(client_turn_id=uuid4(), input_mode='text', output_mode='text', text=prompt),
        )

    def assert_combined(self, text, *, existing='13,080.00', proposed='5,000.00', combined='18,080.00'):
        self.assertIn(f'Existing active monthly EMI: INR {existing}/month (recorded loan values)', text)
        self.assertIn(f'Proposed additional EMI: INR {proposed}/month (explicitly supplied)', text)
        self.assertIn(f'Combined monthly EMI commitment: INR {existing} + INR {proposed} = INR {combined}/month', text)
        self.assertIn(f'INR {combined} is the combined monthly EMI commitment, not a determination that you can afford it', text)
        self.assertIn('Additional-EMI affordability: INSUFFICIENT_DATA', text)
        self.assertIn('No affordability approval or rejection', text)

    def test_exact_manual_compound_prompt_displays_18080_and_complete_loan_details(self):
        self.prepare_recorded_loan()
        prompt='Show me my current loan details and tell me whether I can afford an additional EMI of \u20b95,000 per month.'
        response=self.turn(prompt)
        self.assert_combined(response.assistant_text)
        self.assertEqual([t.tool_name for t in response.tool_results], ['assess_loan_eligibility', 'get_loan_details'])
        self.assertTrue(all(t.status=='succeeded' for t in response.tool_results))
        for field in ('Recorded principal: INR 500,000.00', 'Recorded outstanding balance: INR 320,000.00',
                      'Recorded monthly EMI: INR 13,080.00', 'Recorded interest rate: 11.5%', '2026-12-05'):
            self.assertIn(field, response.assistant_text)
        self.assertIsNone(response.pending_action)

    def test_missing_income_expenses_and_external_debts_are_explicit(self):
        self.prepare_recorded_loan();before=self.snapshot()
        text,tools,pending=self.native('Can I afford an additional EMI of INR 5000 per month?')
        self.assert_combined(text)
        self.assertIn('Missing: a positive explicitly supplied monthly income', text)
        self.assertIn('Complete living expenses and relevant external monthly debt commitments are not captured', text)
        self.assertIn('Income is never inferred from account balances, deposits or transaction history', text)
        self.assertIsNone(tools[0].data['affordability_indicators']['emi_to_stated_income_percent'])
        self.assertEqual(before,self.snapshot())
        self.assertIsNone(pending)

    def test_explicit_income_does_not_turn_commitment_into_an_affordability_verdict(self):
        self.prepare_recorded_loan()
        text,tools,_=self.native('My monthly income is 50000. Can I afford an additional EMI of 5000 per month?')
        self.assert_combined(text)
        self.assertIn('Stated monthly income: INR 50,000.00 (unverified)',text)
        self.assertIn('existing-loan income ratio above does not assess the proposed EMI',text)
        self.assertIn('living expenses',text)
        self.assertEqual(tools[0].data['user_provided_inputs']['monthly_income'],'50000.00')

    def test_available_existing_loan_indicators_do_not_claim_proposed_emi_is_affordable(self):
        self.prepare_recorded_loan()
        fixtures.EligibilityTests.history(self)
        text,tools,_=self.native('My monthly income is 50000. Can I afford an additional EMI of 5000 per month?')
        self.assertEqual(tools[0].data['status'],'INDICATORS_AVAILABLE')
        self.assertIn('Existing-loan indicators: INDICATORS_AVAILABLE',text)
        self.assertIn('Additional-EMI affordability: INSUFFICIENT_DATA',text)
        self.assertIn('not a determination that you can afford it',text)

    def test_numeric_spoken_and_compact_amount_conventions(self):
        self.prepare_recorded_loan()
        for amount in ('5000','5,000','INR 5,000','Rs. 5000','\u20b95,000',
                       'five thousand','five thousand rupees','5 thousand','5k'):
            with self.subTest(amount=amount):
                text,tools,_=self.native(f'Can I afford an additional EMI of {amount} per month?')
                self.assert_combined(text)
                self.assertEqual([t.tool_name for t in tools],['assess_loan_eligibility','get_loan_details'])

    def test_decimal_additional_emi_uses_exact_currency_arithmetic(self):
        self.prepare_recorded_loan()
        text,_,_=self.native('Can I afford an additional EMI of INR 5000.25 per month?')
        self.assert_combined(text,proposed='5,000.25',combined='18,080.25')

    def test_other_amounts_in_prompt_are_not_treated_as_the_proposed_emi(self):
        self.prepare_recorded_loan()
        text,_,_=self.native('My monthly income is 50000. Show my loan details and tell me if I can afford an additional EMI of five thousand per month.')
        self.assert_combined(text)
        self.assertNotIn('Proposed additional EMI: INR 50,000',text)

    def test_missing_recorded_emi_does_not_use_loan_details_calculated_fallback(self):
        self.prepare_recorded_loan()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('UPDATE loans SET monthly_emi=NULL WHERE loan_id=1');conn.commit()
        text,tools,_=self.native('Can I afford an additional EMI of 5000 per month?')
        self.assertIsNotNone(tools[1].data['result'][0]['monthly_emi'])
        self.assertIn('Proposed additional EMI: INR 5,000.00',text)
        self.assertIn('a full combined monthly EMI commitment cannot be calculated',text)
        self.assertNotIn('Combined monthly EMI commitment:',text)

    def test_all_active_recorded_emis_are_included_and_closed_loan_is_excluded(self):
        self.prepare_recorded_loan()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO loans(account_id,loan_type,principal_amount,interest_rate,tenure_months,outstanding_amount,status,monthly_emi,remaining_tenure_months,next_emi_date) VALUES(1,'PERSONAL',10000,12,12,10000,'ACTIVE',900,12,'2026-12-05')")
            conn.execute("INSERT INTO loans(account_id,loan_type,principal_amount,interest_rate,tenure_months,outstanding_amount,status,monthly_emi,remaining_tenure_months) VALUES(1,'PERSONAL',10000,12,12,0,'CLOSED',1000,0)")
            conn.commit()
        banking_service.get_loan_details('demo-arjun')
        before=self.snapshot()
        text,_,_=self.native('Can I afford an additional EMI of 5000 per month?')
        self.assert_combined(text,existing='13,980.00',combined='18,980.00')
        self.assertEqual(before,self.snapshot())

    def test_invalid_or_ambiguous_proposed_amount_requires_clarification(self):
        self.prepare_recorded_loan()
        for amount in ('-5000','0','NaN','5000.123','5000 or 6000','an unspecified amount'):
            with self.subTest(amount=amount):
                text,_,_=self.native(f'Show my loan details and tell me if I can afford an additional EMI of {amount} per month.')
                self.assertIn('Specify one positive additional monthly EMI amount',text)
                self.assertIn('proposed amount has not been evaluated',text)
                self.assertNotIn('Combined monthly EMI commitment:',text)
        text,_,_=self.native('Can I afford an additional EMI of 5000 per month and another EMI of 6000 per month?')
        self.assertIn('Specify one positive additional monthly EMI amount',text)

    def test_standalone_affordability_without_proposed_amount_keeps_existing_behavior(self):
        self.prepare_recorded_loan()
        text,tools,pending=self.native('Can I afford another loan EMI?')
        self.assertNotIn('Combined monthly EMI commitment:',text)
        self.assertIn('Recorded monthly EMI: INR 13,080.00',text)
        self.assertEqual([t.tool_name for t in tools],['assess_loan_eligibility','get_loan_details'])
        self.assertIsNone(pending)

    def test_foreign_focus_cannot_leak_a_combined_commitment(self):
        from services.loan_eligibility_assistant import eligibility_turn
        self.prepare_recorded_loan()
        execute=Mock(wraps=execute_tool)
        text,tools,_=eligibility_turn(self.arjun_principal,
            f'Can I afford an additional EMI of 5000 per month for {self.priya_loan_ref}?','en-IN',execute)
        self.assertEqual(tools,[])
        self.assertNotIn('Combined monthly EMI commitment:',text)
        self.assertNotIn(self.priya_loan_ref,text)
        self.assertEqual([call.args[0] for call in execute.call_args_list],['assess_loan_eligibility'])
