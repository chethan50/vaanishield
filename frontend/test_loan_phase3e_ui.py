import unittest
from unittest.mock import Mock
from streamlit.testing.v1 import AppTest
from frontend.api_client import APIError
class AdvisorUI(unittest.TestCase):
    def app(self):
        at=AppTest.from_string("""import streamlit as st
from frontend.components.loan_advisor import render_loan_advisor
render_loan_advisor(st,st.session_state.api,[{'loan_ref':'VSL-'+'A'*24}])""")
        api=Mock();at.session_state['api']=api
        return at,api
    def test_error_validation_and_no_execution(self):
        at,api=self.app();at.run();at.text_input[0].set_value('NaN');at.button[0].click().run()
        api.get_loan_advice.assert_not_called();self.assertTrue(at.error)
        at.text_input[0].set_value('');api.get_loan_advice.side_effect=APIError(401,'Authentication required.')
        at.button[0].click().run();self.assertFalse(at.exception);self.assertIn('Authentication required',at.error[0].value)
    def test_advisory_sections_and_evidence_render(self):
        at,api=self.app();api.get_loan_advice.return_value={
          'overall_situation':'PARTIAL_RECORDS','disclaimer':'Advisory only; no action executed.',
          'recommendations':[{'priority':'HIGH','category':'DATA_QUALITY','code':'RECORD_REVIEW','explanation':'Missing records','suggested_next_step':'Review records','supporting_evidence':[{'source':'coverage','path':'excluded_loans','value':1}],'limitations':['Incomplete'],'confidence':'PARTIAL_RECORDS'}],
          'sources':{'eligibility':{'recorded_factors':{},'affordability_indicators':{}},'upcoming':{},'coverage':{},'repayment':{},'burden_trend':{},'simulations':[]},'limitations':['No verified income']}
        at.run();at.button[0].click().run();self.assertFalse(at.exception);self.assertTrue(at.json)
        self.assertEqual([c[0] for c in api.method_calls],['get_loan_advice'])
