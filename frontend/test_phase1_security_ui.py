"""Phase 1 frontend regression tests: HTML escaping, fabricated data removal, and query-param protection."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import MagicMock

from frontend.components.conversation import render_messages
from frontend.components.fintech_ui import (
    format_inr,
    render_balance_hero_html,
    render_compact_assistant_tx_html,
    render_transaction_card_html,
)
from frontend.pages.scam_detection import _risk_badge


class _CapturingSt:
    def __init__(self):
        self.html_calls: list[str] = []

    def markdown(self, body, unsafe_allow_html=False):
        if unsafe_allow_html:
            self.html_calls.append(str(body))

    def chat_message(self, _role):
        st = self
        class _Ctx:
            def __enter__(self):
                return st
            def __exit__(self, *args):
                return False
        return _Ctx()

    def columns(self, spec, **kwargs):
        count = len(spec) if isinstance(spec, (list, tuple)) else int(spec)
        return [self for _ in range(count)]

    def container(self, **kwargs):
        return self.chat_message("container")

    def button(self, *args, **kwargs):
        return False

    def caption(self, *args, **kwargs):
        pass

    def popover(self, *args, **kwargs):
        return self.chat_message("popover")


class Phase1FrontendSecurityTests(unittest.TestCase):
    def test_fintech_ui_escapes_malicious_non_numeric_amounts_and_fields(self):
        payload = '<img src=x onerror=alert(1)>'
        self.assertNotIn("<img", format_inr(payload))
        self.assertIn("&lt;img", format_inr(payload))

        tx_html = render_transaction_card_html(
            merchant=payload,
            amount=payload,
            date_str=payload,
            category=payload,
            status=payload,
            ref_id=payload,
        )
        self.assertNotIn("<img", tx_html)

        compact_html = render_compact_assistant_tx_html(
            merchant=payload,
            amount=payload,
            date_str=payload,
            category=payload,
            status=payload,
        )
        self.assertNotIn("<img", compact_html)

        hero_html = render_balance_hero_html(
            balance=1000,
            account_number=payload,
            account_type=payload,
            customer_name=payload,
        )
        self.assertNotIn("<img", hero_html)
        # Ensure neutral defaults (no hardcoded Arjun Sharma / VS1000001234)
        default_hero = render_balance_hero_html(balance=0)
        self.assertNotIn("Arjun Sharma", default_hero)
        self.assertNotIn("VS1000001234", default_hero)

    def test_conversation_attachment_badge_escapes_filename_xss(self):
        fake_st = _CapturingSt()
        xss_name = '<script>alert("xss")</script>.pdf'
        msg_text = (
            f"[UNTRUSTED CUSTOMER ATTACHMENT START: {xss_name} (PDF)]\n"
            "content\n"
            f"[UNTRUSTED CUSTOMER ATTACHMENT END: {xss_name}]\n\n"
            "Customer Message:\nCheck this"
        )
        render_messages(
            fake_st,
            [{"id": "m1", "role": "user", "text": msg_text}],
            {"conversation_messages": [], "audio_cache": {}},
            api=MagicMock(),
        )
        joined = "\n".join(fake_st.html_calls)
        self.assertNotIn("<script>", joined)
        self.assertIn("&lt;script&gt;", joined)

    def test_scam_risk_badge_escapes_unexpected_risk_string(self):
        fake_st = _CapturingSt()
        _risk_badge(fake_st, "<svg onload=alert(1)>")
        joined = "\n".join(fake_st.html_calls)
        self.assertNotIn("<svg", joined)
        self.assertIn("&lt;SVG", joined)

    def test_app_py_has_no_fabricated_financial_fallbacks_or_pre_auth_demo_injection(self):
        app_source = Path("frontend/app.py").read_text(encoding="utf-8")
        self.assertNotIn("demo_messages", app_source)
        self.assertNotIn("278354.0", app_source)
        self.assertNotIn("₹59,450/month", app_source)
        self.assertNotIn("₹15,500", app_source)
        self.assertNotIn("₹1,24,500.50", app_source)
        self.assertNotIn("Gnani Prisma voice biometric", app_source)
        self.assertNotIn("Swiggy, Flipkart, and Amazon debits peaked in October", app_source)

        # Ensure query_params handling appears only after the auth gate
        auth_gate_idx = app_source.index("if not st.session_state.authenticated:")
        if "st.query_params" in app_source:
            self.assertGreater(app_source.index("st.query_params"), auth_gate_idx)


if __name__ == "__main__":
    unittest.main()
