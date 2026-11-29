import unittest
from unittest.mock import Mock
from streamlit.testing.v1 import AppTest
from frontend.api_client import APIError
class EligibilityUI(unittest.TestCase):
    def app(self):
        at=AppTest.from_string("""import streamlit as st
from frontend.components.loan_eligibility import render_loan_eligibility
render_loan_eligibility(st,st.session_state.api)""")
        api=Mock();at.session_state['api']=api
        return at,api
    def test_validation_and_safe_error(self):
        at,api=self.app();at.run();at.text_input[0].set_value('NaN');at.button[0].click().run()
        api.assess_loan_eligibility.assert_not_called();self.assertTrue(at.error)
        at.text_input[0].set_value('50000');api.assess_loan_eligibility.side_effect=APIError(401,'Authentication required.')
        at.button[0].click().run();self.assertFalse(at.exception);self.assertIn('Authentication required',at.error[0].value)
    def test_missing_income_renders_missing_factors(self):
        at,api=self.app();api.assess_loan_eligibility.return_value={
          'status':'INSUFFICIENT_DATA','disclaimer':'Not loan approval.',
          'recorded_factors':{'loans':[],'total_monthly_emi':None},'user_provided_inputs':{'monthly_income':None},
          'affordability_indicators':{},'missing_information':['Positive income required.'],
          'unavailable_information':['Lender rules'],'assumptions':['Recorded loans only']}
        at.run();at.button[0].click().run();self.assertFalse(at.exception)
        api.assess_loan_eligibility.assert_called_once_with({});self.assertTrue(at.warning)

    def test_stated_income_and_indicators_render_without_application_controls(self):
        at,api=self.app();api.assess_loan_eligibility.return_value={
          'status':'INDICATORS_AVAILABLE','disclaimer':'Not loan approval.',
          'recorded_factors':{'loans':[{'loan_ref':'VSL-'+'A'*24,'records_consistent':True}],'total_monthly_emi':'1000.00'},
          'user_provided_inputs':{'monthly_income':'50000.00','income_verified':False},
          'affordability_indicators':{'emi_to_stated_income_percent':'2.00'},'missing_information':[],
          'unavailable_information':['Lender rules'],'assumptions':['Recorded loans only']}
        at.run();at.text_input[0].set_value('50000.00');at.button[0].click().run()
        self.assertFalse(at.exception);self.assertTrue(at.dataframe)
        api.assess_loan_eligibility.assert_called_once_with({'monthly_income':'50000.00'})
        self.assertEqual([c[0] for c in api.method_calls],['assess_loan_eligibility'])
