"""Frontend tests for Phase 2 Multichannel Fraud Intelligence & Investigation in Transactions explorer."""

import unittest

from frontend.components.transaction_explorer import render_transaction_explorer


class _FakeStreamlit:
    def __init__(self):
        self.rendered = []

    def caption(self, text):
        self.rendered.append(("caption", str(text)))

    def form(self, key):
        return _DummyCtx()

    def columns(self, spec):
        n = len(spec) if isinstance(spec, (list, tuple)) else int(spec)
        return [_FakeWidget(self.rendered) for _ in range(n)]

    def text_input(self, label, **kwargs):
        return ""

    def selectbox(self, label, options, **kwargs):
        return options[0] if options else None

    def checkbox(self, label, value=False, **kwargs):
        return value

    def number_input(self, label, value=0.0, **kwargs):
        return value

    def date_input(self, label, value=None, **kwargs):
        return value

    def form_submit_button(self, label, **kwargs):
        return False

    def error(self, text):
        self.rendered.append(("error", str(text)))

    def info(self, text):
        self.rendered.append(("info", str(text)))

    def markdown(self, text):
        self.rendered.append(("markdown", str(text)))

    def write(self, *args):
        self.rendered.append(("write", args))

    def dataframe(self, data, **kwargs):
        self.rendered.append(("dataframe", data))


class _FakeWidget(_FakeStreamlit):
    def __init__(self, rendered):
        self.rendered = rendered

    def metric(self, label, value):
        self.rendered.append(("metric", label, value))


class _DummyCtx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeAPI:
    def get_transaction_intelligence(self, payload):
        return {
            "summary": {"matching_count": 2, "total_debits": "2200.00", "total_credits": "0.00"},
            "transactions": [],
            "category_spending": [],
            "merchant_spending": [],
            "largest_transactions": [],
            "daily_spending": [],
            "weekly_spending": [],
            "movement": {},
            "results_truncated": False,
            "limitations": ["Recorded transaction movement is not verified bank balance reconciliation."],
        }

    def get_payment_transactions(self, params=None):
        return {
            "summary": {
                "matching_count": 2,
                "suspicious_count": 1,
                "synthetic_count": 1,
                "unknown_method_count": 1,
            },
            "transactions": [
                {
                    "transaction_ref": "TR-" + "A" * 48,
                    "transaction_date": "2026-11-11T14:00:00+05:30",
                    "payment_method": "UPI",
                    "is_synthetic": True,
                    "merchant": "SimFastPay",
                    "beneficiary": "sim-fastpay@upi",
                    "amount": "1200.00",
                    "severity": "HIGH",
                    "risk_score": 54,
                    "indicator_codes": ["RAPID_UPI_VELOCITY", "REPEATED_BENEFICIARY_BURST"],
                },
                {
                    "transaction_ref": "TR-" + "B" * 48,
                    "transaction_date": "2026-10-31 18:44:34",
                    "payment_method": "UNKNOWN",
                    "is_synthetic": False,
                    "merchant": "BigBasket",
                    "beneficiary": None,
                    "amount": "1000.00",
                    "severity": "LOW",
                    "risk_score": 0,
                    "indicator_codes": [],
                },
            ],
            "limitations": ["1 record(s) have UNKNOWN payment method."],
        }

    def get_payment_investigation(self, transaction_ref):
        return {
            "assessment": {
                "severity": "HIGH",
                "risk_score": 54,
                "assessment_nature": "SUSPICIOUS_INDICATORS_ONLY",
                "indicators": [{"indicator_code": "RAPID_UPI_VELOCITY", "explanation": "5 UPI debits in 2 min."}],
                "supporting_transaction_refs": ["TR-" + "C" * 48],
            },
            "timeline": [{"transaction_ref": transaction_ref, "role": "SELECTED_TRANSACTION"}],
            "observed_facts": ["Recorded DEBIT of INR 1200.00."],
            "inferred_patterns": ["5 UPI debits in 2 min."],
            "unknown_information": ["Bank settlement finality cannot be verified."],
            "disclosures": ["No bank, payment network, or beneficiary has been contacted."],
        }


class TestPaymentIntelligencePhase2UI(unittest.TestCase):
    def test_explorer_renders_multichannel_risk_synthetic_badge_and_unknown_distinction(self):
        st = _FakeStreamlit()
        api = _FakeAPI()
        render_transaction_explorer(st, api, [{"category": "TRANSFER"}])

        rendered_str = repr(st.rendered)
        self.assertIn("Multichannel Fraud Intelligence & Investigation", rendered_str)
        self.assertIn("Synthetic Scenario", rendered_str)
        self.assertIn("Recorded (UNKNOWN rail)", rendered_str)
        self.assertIn("RAPID_UPI_VELOCITY", rendered_str)
        self.assertIn("Risk severity: HIGH | Score: 54/100", rendered_str)
        self.assertIn("No bank, payment network, or beneficiary has been contacted.", rendered_str)


if __name__ == "__main__":
    unittest.main()

