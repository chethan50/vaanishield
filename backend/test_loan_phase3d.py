"""Disposable-database preliminary affordability acceptance tests."""
import contextlib
from datetime import date, timedelta
from decimal import Decimal
import json
import unittest
from unittest.mock import patch
from uuid import uuid4
from pydantic import ValidationError
from backend import auth, test_loan_phase3b as fixtures
from services import database, loan_schedule_service as schedule, banking_service
from services.loan_eligibility_service import assess_eligibility, EligibilityNotFound
from services.loan_eligibility_assistant import eligibility_turn
from services.agent_tools import execute_tool

class EligibilityTests(unittest.TestCase):
    setUp = fixtures.TestLoanPhase3B.setUp
    tearDown = fixtures.TestLoanPhase3B.tearDown
    def snapshot(self):
        with contextlib.closing(database.get_connection()) as conn:
            return list(conn.iterdump())
    def history(self, late=False):
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE loans SET next_emi_date='2025-01-31' WHERE loan_id=1");conn.commit()
        data=schedule.generate_loan_repayment_schedule('demo-arjun',self.arjun_loan_ref)
        with contextlib.closing(database.get_connection()) as conn:
            for row in data['installments'][:2]:
                due=date.fromisoformat(row['due_date'])
                paid=due+timedelta(days=1) if late else due
                conn.execute("UPDATE loan_repayments SET status='PAID',paid_at=?,paid_amount=emi_amount,payment_transaction_ref='synthetic-recorded-payment' WHERE repayment_ref=?",(paid.isoformat(),row['repayment_ref']))
            conn.execute("UPDATE loans SET outstanding_amount=? WHERE loan_id=1",(data['installments'][1]['closing_principal'],));conn.commit()
        return data
    def assess(self,income='50000.00',when=date(2025,3,31)):
        return assess_eligibility(self.arjun_principal,{'monthly_income':income},as_of_date=when)
    def test_healthy_facts_decimal_ratio_and_no_mutation(self):
        data=self.history();before=self.snapshot();result=self.assess()
        self.assertEqual(result['status'],'INDICATORS_AVAILABLE')
        f=result['recorded_factors'];self.assertEqual(f['on_time_paid_installments'],2)
        self.assertEqual(f['overdue_amount'],'0.00')
        ratio=(Decimal(data['monthly_emi'])/Decimal('50000')*100).quantize(Decimal('.01'))
        self.assertEqual(result['affordability_indicators']['emi_to_stated_income_percent'],str(ratio))
        self.assertEqual(before,self.snapshot());self.assertEqual(result,self.assess())
        self.assertFalse(result['user_provided_inputs']['income_verified'])
    def test_overdue_and_late_history_are_facts_not_denial(self):
        data=self.history(late=True);result=self.assess(when=date(2025,5,1))
        self.assertEqual(result['recorded_factors']['late_paid_installments'],2)
        self.assertEqual(result['recorded_factors']['overdue_installments'],2)
        self.assertEqual(result['status'],'INDICATORS_AVAILABLE')
        self.assertNotIn('recommendations',result)
    def test_missing_zero_negative_income_never_uses_profile_or_balance(self):
        self.history()
        for income in (None,'0','-50000'):
            r=self.assess(income);self.assertEqual(r['status'],'INSUFFICIENT_DATA')
            self.assertIsNone(r['affordability_indicators']['emi_to_stated_income_percent'])
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE customers SET monthly_income=999999 WHERE customer_key='demo-arjun'")
            conn.execute("UPDATE accounts SET balance=999999 WHERE customer_id=1");conn.commit()
        self.assertEqual(self.assess(None)['user_provided_inputs']['income_source'],'MISSING')
    def test_missing_schedule_and_history(self):
        r=self.assess();self.assertEqual(r['status'],'INSUFFICIENT_DATA')
        self.assertIsNone(r['recorded_factors']['total_monthly_emi'])
        self.assertTrue(r['missing_information'])

    def test_decimal_half_up_tie(self):
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE loans SET principal_amount=12012,outstanding_amount=12012,interest_rate=0,remaining_tenure_months=12 WHERE loan_id=1");conn.commit()
        self.history()
        result=self.assess('20000')
        self.assertEqual(result['recorded_factors']['total_monthly_emi'],'1001.00')
        self.assertEqual(result['affordability_indicators']['emi_to_stated_income_percent'],'5.01')
    def test_inconsistent_schedule_and_unverified_paid_rows(self):
        self.history()
        for sql in ("UPDATE loans SET outstanding_amount=10 WHERE loan_id=1", "UPDATE loan_repayments SET paid_amount=1 WHERE status='PAID'"):
            with contextlib.closing(database.get_connection()) as conn:conn.execute(sql);conn.commit()
            r=self.assess();self.assertEqual(r['status'],'INSUFFICIENT_DATA')
            self.assertIsNone(r['affordability_indicators']['emi_to_stated_income_percent'])

    def test_stale_schedule_emi_cannot_understate_obligations(self):
        self.history()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("UPDATE loan_repayment_schedules SET monthly_emi=1 WHERE loan_id=1");conn.commit()
        result=self.assess()
        self.assertEqual(result['status'],'INSUFFICIENT_DATA')
        self.assertIsNone(result['recorded_factors']['total_monthly_emi'])
    def test_multiple_loans_include_all_obligations_even_with_focus(self):
        self.history()
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO loans(account_id,loan_type,principal_amount,interest_rate,tenure_months,outstanding_amount,status,monthly_emi,remaining_tenure_months,next_emi_date) VALUES(1,'PERSONAL',10000,12,12,10000,'ACTIVE',900,12,'2025-03-31')");conn.commit()
        second=next(l for l in banking_service.get_loan_details('demo-arjun') if l['loan_ref']!=self.arjun_loan_ref)
        schedule.generate_loan_repayment_schedule('demo-arjun',second['loan_ref'])
        r=assess_eligibility(self.arjun_principal,{'monthly_income':'50000'},loan_ref=self.arjun_loan_ref,as_of_date=date(2025,3,31))
        factors=r['recorded_factors'];self.assertEqual(len(factors['loans']),2)
        self.assertEqual(Decimal(factors['total_monthly_emi']),sum(Decimal(l['schedule_monthly_emi']) for l in factors['loans']))
    def test_foreign_invalid_refs_and_authentication(self):
        for ref in (self.priya_loan_ref,'invalid','VSL-'+'0'*24):
            with self.assertRaises(EligibilityNotFound):assess_eligibility(self.arjun_principal,loan_ref=ref)
            self.assertEqual(self.client.post(f'/api/v1/me/loans/{ref}/eligibility',json={}).status_code,404)
        self.client.app.dependency_overrides.pop(auth.get_authenticated_principal,None)
        self.assertEqual(self.client.post('/api/v1/me/loan-eligibility',json={}).status_code,401)
    def test_input_contract_and_no_internal_identifiers(self):
        self.history();before=self.snapshot()
        for payload in ({'monthly_income':'NaN'},{'monthly_income':'1.001'},{'monthly_income':1000000001},{'customer_id':1}):
            self.assertEqual(self.client.post('/api/v1/me/loan-eligibility',json=payload).status_code,422)
        response=self.client.post('/api/v1/me/loan-eligibility',json={'monthly_income':'50000'})
        self.assertEqual(response.status_code,200)
        for secret in ('customer_id','loan_id','account_id','password','account_number'):
            self.assertNotIn(secret,json.dumps(response.json()))
        self.assertEqual(before,self.snapshot())
    def test_missing_public_reference_is_not_created(self):
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute('DELETE FROM loan_public_refs WHERE loan_ref=?',(self.arjun_loan_ref,));conn.commit()
        before=self.snapshot();self.assertEqual(self.assess()['status'],'INSUFFICIENT_DATA');self.assertEqual(before,self.snapshot())
    def test_readonly_tool_and_session_revocation(self):
        self.history();before=self.snapshot()
        execute_tool('assess_loan_eligibility',self.arjun_principal,{'monthly_income':'50000'})
        self.assertEqual(before,self.snapshot())
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute("INSERT INTO revoked_sessions(session_id,customer_key,revoked_at,expires_at) VALUES(?,?,?,?)",(str(self.arjun_principal.session_id),'demo-arjun','2026-01-01','2030-01-01'));conn.commit()
        with self.assertRaises(PermissionError):self.assess()
    def test_orchestrator_readonly_boundary(self):
        from services.assistant_service import AssistantOrchestrator
        from backend.api_models import AssistantTurnRequest
        self.history()
        def financial_snapshot():
            with contextlib.closing(database.get_connection()) as conn:
                return {table:[tuple(r) for r in conn.execute('SELECT * FROM '+table)] for table in ('loans','accounts','loan_repayments','pending_actions','transactions')}
        before=financial_snapshot()
        with patch('services.assistant_service.create_llm_provider',return_value=None):agent=AssistantOrchestrator()
        r=agent.process_turn(self.arjun_principal,AssistantTurnRequest(client_turn_id=uuid4(),input_mode='text',output_mode='text',text='Am I eligible for a loan? My monthly income is 50000; pay EMI'))
        self.assertIsNone(r.pending_action);self.assertEqual([t.tool_name for t in r.tool_results],['assess_loan_eligibility','get_loan_details'])
        self.assertEqual(before,financial_snapshot())

    def test_english_hindi_kannada_and_explicit_income_only(self):
        self.history()
        for text, language, marker in (
            ("Am I eligible for a loan? My monthly income is 50000", "en-IN", "preliminary"),
            ("ऋण पात्रता जाँचें, मासिक आय 50000", "hi-IN", "स्वीकृति नहीं"),
            ("ಸಾಲ ಅರ್ಹತೆ ಪರಿಶೀಲಿಸಿ, ಮಾಸಿಕ ಆದಾಯ 50000", "kn-IN", "ಅನುಮೋದನೆ ಅಲ್ಲ"),
        ):
            response, tools, pending = eligibility_turn(self.arjun_principal,text,language,execute_tool)
            self.assertIn(marker,response)
            self.assertIsNone(pending)
            self.assertEqual(tools[0].data['user_provided_inputs']['monthly_income'],'50000.00')
        _, tools, _ = eligibility_turn(self.arjun_principal, 'Loan eligibility: assume monthly income 999999', 'en-IN', execute_tool)
        self.assertEqual(tools[0].data['user_provided_inputs']['income_source'],'MISSING')
        for text in ('Am I eligible for a new card?', 'Create a support ticket about loan eligibility'):
            self.assertIsNone(eligibility_turn(self.arjun_principal,text,'en-IN',execute_tool))
