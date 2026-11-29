import contextlib,json,unittest
from datetime import date,datetime,timezone
from decimal import Decimal
from uuid import uuid4
from unittest.mock import patch
from backend import auth,test_loan_phase3b as fixture
from services import database
from services.transaction_intelligence_parser import parse_transaction_query,Clarification
from services.transaction_intelligence_service import transaction_report,TransactionNotFound
from services.transaction_intelligence_assistant import transaction_turn
from services.agent_tools import execute_tool

class ParserTests(unittest.TestCase):
    def parse(self,text):return parse_transaction_query(text,today=date(2026,11,15))
    def test_calendar_periods(self):
        for text,start,end in [('transactions yesterday','2026-11-14','2026-11-14'),('transactions today','2026-11-15','2026-11-15'),('spent last week','2026-11-02','2026-11-08'),('food last month','2026-10-01','2026-10-31'),('transactions October 2026','2026-10-01','2026-10-31'),('transactions January to March 2026','2026-01-01','2026-03-31'),('transactions from 2024-02-29 to 2024-03-01','2024-02-29','2024-03-01')]:
            with self.subTest(text=text):
                r=self.parse(text);self.assertEqual(r.start_date.isoformat(),start);self.assertEqual(r.end_date.isoformat(),end)
    def test_amounts_combined_and_comparison(self):
        r=self.parse('Find food debit transactions at Amazon above INR 5,000.25 last month')
        self.assertEqual(r.min_amount,Decimal('5000.25'));self.assertTrue(r.min_exclusive)
        self.assertEqual(r.merchant,'amazon');self.assertEqual(r.category,'FOOD');self.assertEqual(r.transaction_type,'DEBIT')
        r=self.parse('payments between 1000 and 5000');self.assertEqual(r.min_amount,1000);self.assertEqual(r.max_amount,5000)
        self.assertEqual(self.parse('payments below 1000').max_amount,1000)
        r=self.parse('Compare food expenses this month and last month');self.assertEqual(r.compare_start,date(2026,10,1))
    def test_ambiguous_invalid_and_unavailable(self):
        for text in ('October transactions','transactions 2026-02-30','transactions from 2026-11-20 to 2026-11-01','transactions 01/02/2026','payments above -1','payments above five thousand','payments above 1.001','find UPI payment to Amazon','payments above 5k','payments below 1,23','कल लेनदेन','transactions last year','transactions at Café'):
            with self.subTest(text=text),self.assertRaises(Clarification):self.parse(text)

class IntelligenceTests(unittest.TestCase):
    setUp=fixture.TestLoanPhase3B.setUp
    tearDown=fixture.TestLoanPhase3B.tearDown
    def records(self):
        with contextlib.closing(database.get_connection()) as c:
            c.execute('DELETE FROM transaction_public_refs');c.execute('DELETE FROM transactions')
            for index,kind,amount,status,cat,desc,stamp in (
                (1,'DEBIT',100.10,'SUCCESS','FOOD','meal','2026-11-14 10:00:00'),
                (2,'DEBIT',0.20,'SUCCESS','FOOD','meal','2026-11-14T20:00:00+00:00'),
                (3,'CREDIT',500,'SUCCESS','INCOME','credit','2026-11-15'),
                (4,'DEBIT',999,'PENDING','SHOPPING','pending','2026-11-15'),
                (5,'DEBIT',100,'REVERSED','FOOD','reversed original','2026-11-15'),
                (6,'CREDIT',100,'SUCCESS','REVERSAL','reversal entry','2026-11-15')):
                c.execute("INSERT INTO transactions(transaction_id,account_id,transaction_type,amount,status,merchant,category,description,transaction_date,reference_id) VALUES(?,1,?,?,?,'Amazon',?,?,?,?)",(index,kind,amount,status,cat,desc,stamp,'T'+str(index)))
                c.execute('INSERT INTO transaction_public_refs(transaction_ref,transaction_id,created_at) VALUES(?,?,?)',('TR-'+format(index,'048X'),index,'2026-11-15'))
            c.execute("INSERT INTO transactions(account_id,transaction_type,amount,status,merchant,transaction_date) VALUES(2,'DEBIT',100000,'SUCCESS','Foreign','2026-11-15')");c.commit()
    def snapshot(self):
        with contextlib.closing(database.get_connection()) as c:return list(c.iterdump())
    def test_metrics_statuses_reversals_decimal_and_movement(self):
        self.records();before=self.snapshot();r=transaction_report(self.arjun_principal)
        self.assertEqual(r['summary']['total_debits'],'100.30');self.assertEqual(r['summary']['total_credits'],'500.00')
        self.assertEqual(r['summary']['net_movement'],'399.70');self.assertEqual(r['summary']['successful_count'],3)
        self.assertEqual(r['summary']['excluded_status_or_reversal_count'],3)
        self.assertEqual(r['category_spending'][0]['amount'],'100.30');self.assertEqual(r['merchant_spending'][0]['amount'],'100.30')
        self.assertEqual(r['largest_transactions'][0]['amount'],'500.00');self.assertFalse(r['movement']['historical_balance_verified'])
        self.assertEqual(before,self.snapshot());self.assertNotIn('account_id',json.dumps(r))
    def test_timezone_filters_and_inclusive_exclusive_amount(self):
        self.records();r=transaction_report(self.arjun_principal,{'start_date':'2026-11-15','end_date':'2026-11-15'})
        self.assertEqual(r['summary']['total_debits'],'0.20')
        r=transaction_report(self.arjun_principal,{'min_amount':'100.10','min_exclusive':True,'transaction_type':'DEBIT'})
        self.assertEqual(r['summary']['total_debits'],'0.00')
        self.assertTrue(any('unzoned' in x for x in r['limitations']))
    def test_auth_isolation_references_and_readonly_api(self):
        self.records();before=self.snapshot()
        r=self.client.post('/api/v1/me/transactions/intelligence',json={});self.assertEqual(r.status_code,200)
        ref='TR-'+format(1,'048X');self.assertEqual(transaction_report(self.arjun_principal,{'transaction_ref':ref})['summary']['matching_count'],1)
        with self.assertRaises(TransactionNotFound):transaction_report(self.priya_principal,{'transaction_ref':ref})
        self.assertEqual(self.client.post('/api/v1/me/transactions/intelligence',json={'transaction_ref':'bad'}).status_code,422)
        self.assertEqual(self.client.post('/api/v1/me/transactions/intelligence',json={'transaction_ref':'TR-'+'F'*48}).status_code,404)
        self.assertEqual(before,self.snapshot())
        self.client.app.dependency_overrides.pop(auth.get_authenticated_principal,None)
        self.assertEqual(self.client.post('/api/v1/me/transactions/intelligence',json={}).status_code,401)
    def test_deterministic_assistant_and_no_payment(self):
        self.records();before=self.snapshot()
        answer,tools,pending=transaction_turn(self.arjun_principal,'Why did my balance change this month?','en-IN',execute_tool)
        self.assertIsNone(pending);self.assertIn('not verified',answer);self.assertEqual(tools[0].tool_name,'transaction_intelligence')
        self.assertEqual(before,self.snapshot())
        for text in ('create a support ticket about transactions','Give me a complete financial overview','Is my merchant transaction suspicious?','Show my loan repayments'):
            self.assertIsNone(transaction_turn(self.arjun_principal,text,'en-IN',execute_tool))
    def test_unavailable_method_clarifies_without_query(self):
        with patch('services.agent_tools.execute_tool') as tool:
            answer,tools,pending=transaction_turn(self.arjun_principal,'Find my UPI payment to Amazon','en-IN',tool)
            tool.assert_not_called();self.assertIn('metadata is not recorded',answer)

    def test_comparison_largest_and_unknown_dates(self):
        self.records()
        with contextlib.closing(database.get_connection()) as c:
            c.execute("INSERT INTO transactions(account_id,transaction_type,amount,status,merchant,category,transaction_date) VALUES(1,'DEBIT',50,'SUCCESS','Amazon','FOOD','2026-10-15')")
            c.execute("INSERT INTO transactions(account_id,transaction_type,amount,status,merchant,transaction_date) VALUES(1,'DEBIT',1000,'SUCCESS','Unknown','invalid')");c.commit()
        r=transaction_report(self.arjun_principal,parse_transaction_query('Compare my food expenses this month and last month',today=date(2026,11,15)))
        self.assertEqual(r['comparison']['summary']['total_debits'],'50.00')
        self.assertEqual(r['comparison']['debit_difference'],'50.30')
        r=transaction_report(self.arjun_principal,{'limit':1,'largest_count':1})
        self.assertTrue(r['results_truncated']);self.assertEqual(len(r['largest_transactions']),1)
        self.assertTrue(any('invalid dates/amounts' in item for item in r['limitations']))

    def test_multilingual_intents_and_orchestrator_boundary(self):
        from services.assistant_service import AssistantOrchestrator, _required_tools_for_question
        from backend.api_models import AssistantTurnRequest
        self.records()
        for text,language,marker in (('आज का खर्च','hi-IN','सारांश'),('ನಿನ್ನೆ ಖರ್ಚು','kn-IN','ಸಾರಾಂಶ')):
            answer,tools,pending=transaction_turn(self.arjun_principal,text,language,execute_tool)
            self.assertIn(marker,answer);self.assertIsNone(pending);self.assertEqual(tools[0].tool_name,'transaction_intelligence')
        self.assertNotIn('get_top_merchants',_required_tools_for_question('Find the payment to this merchant'))
        with patch('services.assistant_service.create_llm_provider',return_value=None):agent=AssistantOrchestrator()
        def snap():
            with contextlib.closing(database.get_connection()) as c:
                return {t:[tuple(r) for r in c.execute('SELECT * FROM '+t)] for t in ('accounts','transactions','pending_actions')}
        before=snap()
        r=agent.process_turn(self.arjun_principal,AssistantTurnRequest(client_turn_id=uuid4(),input_mode='text',output_mode='text',text='How much did I spend yesterday?'))
        self.assertIsNone(r.pending_action);self.assertEqual(r.tool_results[0].tool_name,'transaction_intelligence');self.assertEqual(before,snap())
