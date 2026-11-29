import unittest
from unittest.mock import Mock
from streamlit.testing.v1 import AppTest
from frontend.api_client import APIError
class SimulatorUI(unittest.TestCase):
    def app(self):
        at=AppTest.from_string("""import streamlit as st
from frontend.components.loan_simulator import render_loan_simulator
render_loan_simulator(st,st.session_state.api,'VSL-AAAAAAAAAAAAAAAAAAAAAAAA')""")
        api=Mock();at.session_state['api']=api
        return at,api
    def test_comparison_and_no_payment(self):
        at,api=self.app();api.simulate_loan.return_value={"assumptions":"Hypothetical only","scenarios":[{"name":"Baseline","installments":[]},{"name":"Plan","installments":[]}]}
        at.run();at.button[0].click().run()
        self.assertFalse(at.exception);api.simulate_loan.assert_called_once()
        self.assertEqual([c[0] for c in api.method_calls],["simulate_loan"])
        self.assertTrue(at.dataframe)
    def test_invalid_input_and_safe_backend_error(self):
        at,api=self.app();at.run();at.text_input[0].set_value('-1');at.button[0].click().run()
        api.simulate_loan.assert_not_called();self.assertTrue(at.error)
        at.text_input[0].set_value('0');api.simulate_loan.side_effect=APIError(409,'Schedule is inconsistent.')
        at.button[0].click().run();self.assertFalse(at.exception)
        self.assertIn('Schedule is inconsistent.',at.error[0].value)
