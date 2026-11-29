import unittest
from unittest.mock import Mock
from streamlit.testing.v1 import AppTest
from frontend.api_client import APIError

class ExplorerTests(unittest.TestCase):
    def app(self):
        at=AppTest.from_string('''import streamlit as st
from frontend.components.transaction_explorer import render_transaction_explorer
render_transaction_explorer(st,st.session_state.api,[{'category':'FOOD'}])''')
        api=Mock();at.session_state['api']=api
        api.get_transaction_intelligence.return_value={'summary':{'matching_count':1,'total_debits':'100.10','total_credits':'0.00'},
            'transactions':[],'category_spending':[],'merchant_spending':[],'largest_transactions':[],
            'daily_spending':[],'weekly_spending':[],'movement':{'historical_balance_verified':False},
            'results_truncated':False,'limitations':['No verified opening balance.']}
        return at,api
    def test_filters_and_summary_render(self):
        at,api=self.app();at.run(timeout=20);self.assertFalse(at.exception)
        at.text_input[0].set_value('Amazon');at.selectbox[0].set_value('FOOD');at.number_input[0].set_value(1000)
        at.button[0].click().run(timeout=20);self.assertFalse(at.exception)
        self.assertEqual(api.get_transaction_intelligence.call_args.args[0],{'merchant':'Amazon','category':'FOOD','min_amount':'1000.0'})
        self.assertTrue(at.dataframe);self.assertEqual(at.metric[1].value,'₹100.10')
    def test_invalid_and_safe_backend_error(self):
        at,api=self.app();at.run(timeout=20);api.reset_mock()
        at.number_input[0].set_value(5000);at.number_input[1].set_value(1000);at.button[0].click().run(timeout=20)
        api.get_transaction_intelligence.assert_not_called();self.assertTrue(at.error)
        at.number_input[0].set_value(0);at.number_input[1].set_value(0)
        api.get_transaction_intelligence.side_effect=APIError(401,'Authentication required.')
        at.button[0].click().run(timeout=20);self.assertFalse(at.exception);self.assertIn('Authentication required.',at.error[0].value)
