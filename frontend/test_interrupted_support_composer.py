"""Frontend regression tests for interrupted support-ticket resume & composer visibility."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from frontend.browser_test_support import run_edge_probe

from frontend.components.conversation import (
    messages_from_turn_response,
    render_messages,
)
from frontend.pages.assistant import render as render_assistant
from frontend.session_state import DEFAULTS

ROOT = Path(__file__).resolve().parent.parent
CSS_PATH = ROOT / "frontend" / "assets" / "styles.css"
EDGE_PATH = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _StrictKeyStreamlit:
    """Fake Streamlit that mirrors Streamlit's DuplicateElementKey error and tracks rendered widgets."""

    def __init__(self) -> None:
        self.seen_keys: set[str] = set()
        self.button_keys: list[str] = []
        self.text_area_keys: list[str] = []
        self.text_areas: dict[str, dict] = {}
        self.components = self
        self.v1 = self

    def _register_key(self, key: str | None) -> None:
        if key is None:
            return
        if key in self.seen_keys:
            raise RuntimeError(f"StreamlitDuplicateElementKey: duplicate widget key {key!r}")
        self.seen_keys.add(key)

    def container(self, **kwargs):
        return _Ctx()

    def spinner(self, *args, **kwargs):
        return _Ctx()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def expander(self, *args, **kwargs):
        return _Ctx()

    def popover(self, *args, **kwargs):
        self._register_key(kwargs.get("key"))
        return _Ctx()

    def chat_message(self, role):
        return _Ctx()

    def columns(self, spec, **kwargs):
        count = spec if isinstance(spec, int) else len(spec)
        return [self for _ in range(count)]

    def button(self, label, *, key=None, **kwargs):
        self._register_key(key)
        if key:
            self.button_keys.append(key)
        return False

    def text_area(self, label, *, key=None, **kwargs):
        self._register_key(key)
        if key:
            self.text_area_keys.append(key)
            self.text_areas[key] = kwargs
        return ""

    def selectbox(self, *args, **kwargs):
        self._register_key(kwargs.get("key"))
        return args[1][kwargs.get("index", 0)] if len(args) > 1 and args[1] else "Text"

    def file_uploader(self, *args, **kwargs):
        self._register_key(kwargs.get("key"))
        return None

    def markdown(self, *args, **kwargs):
        return None

    def caption(self, *args, **kwargs):
        return None

    def write(self, *args, **kwargs):
        return None

    def info(self, *args, **kwargs):
        return None

    def warning(self, *args, **kwargs):
        return None

    def success(self, *args, **kwargs):
        return None

    def error(self, *args, **kwargs):
        return None

    def divider(self):
        return None

    def subheader(self, *args, **kwargs):
        return None

    def html(self, *args, **kwargs):
        return None

    def rerun(self):
        raise RuntimeError("Unexpected rerun in render test")


def _base_state(conv_id: str = "conv-123") -> dict:
    state = {}
    for k, v in DEFAULTS.items():
        if isinstance(v, dict):
            state[k] = dict(v)
        elif isinstance(v, list):
            state[k] = list(v)
        elif isinstance(v, set):
            state[k] = set(v)
        else:
            state[k] = v
    state["authenticated"] = True
    state["assistant_open"] = True
    state["conversation_id"] = conv_id
    state["loaded_conversation_id"] = conv_id
    state["conversation_list"] = [{"conversation_id": conv_id, "title": "Ticket chat"}]
    state["response_mode"] = "text"
    return state


def _proposal_payload(conv_id: str, conf_id: str, turn_id: str, expires_at: str) -> dict:
    return {
        "confirmation_id": conf_id,
        "conversation_id": conv_id,
        "original_turn_id": turn_id,
        "expires_at": expires_at,
        "action": {
            "action_type": "create_support_ticket",
            "category": "transaction",
            "priority": "HIGH",
            "subject": "UPI transfer failed after debit",
            "description": "Transferred ₹10,000 to friend via UPI.",
            "amount": 10000.0,
        },
    }


class InterruptedSupportComposerTests(unittest.TestCase):
    def test_resumed_proposal_and_submitted_duplicates_do_not_crash_or_hide_composer(self) -> None:
        conv_id = "conv-repro"
        conf_id = "11111111-2222-3333-4444-555555555555"
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()

        api = MagicMock()
        api.list_conversations.return_value = {"items": [{"conversation_id": conv_id, "title": "UPI issue"}]}
        api.get_account_application_status.return_value = {"found": False}

        # Sequence B: Proposal M5 -> Balance response M6/M7 -> Resumed SAME proposal M8 (same confirmation_id)
        pending = _proposal_payload(conv_id, conf_id, "turn-5", expires)
        state = _base_state(conv_id)
        state["conversation_messages"] = [
            *messages_from_turn_response(
                {
                    "turn_id": "turn-5",
                    "conversation_id": conv_id,
                    "assistant_text": "Support ticket proposal ready.",
                    "pending_action": pending,
                    "response_language": "en-IN",
                },
                input_text="HIGH",
            ),
            *messages_from_turn_response(
                {
                    "turn_id": "turn-6",
                    "conversation_id": conv_id,
                    "assistant_text": "Your Savings account ACC1001 balance is ₹52,000.00.",
                    "response_language": "en-IN",
                },
                input_text="Tell me my account balance.",
            ),
            *messages_from_turn_response(
                {
                    "turn_id": "turn-8",
                    "conversation_id": conv_id,
                    "assistant_text": "Here is your existing support ticket proposal.",
                    "pending_action": _proposal_payload(conv_id, conf_id, "turn-8", expires),
                    "response_language": "en-IN",
                },
                input_text="Continue creating my ticket.",
            ),
        ]

        st_strict = _StrictKeyStreamlit()
        render_assistant(st_strict, api, state, compact=True)

        # Both the composer input and send button must render without DuplicateElementKey!
        self.assertTrue(any(k.startswith("copilot_text_input_") for k in st_strict.text_area_keys))
        self.assertIn("copilot_send_button", st_strict.button_keys)
        input_key = next(k for k in st_strict.text_area_keys if k.startswith("copilot_text_input_"))
        self.assertFalse(st_strict.text_areas[input_key]["disabled"])
        self.assertGreaterEqual(
            sum(1 for k in st_strict.button_keys if k.startswith(f"support-confirm-create:{conf_id}")),
            2,
        )

        # Now transition to Sequence C: confirmation executed -> both cards become submitted -> render again!
        ticket_ref = "VS-ABCDEF0123456789ABCDEF0123456789"
        state["conversation_messages"].extend(
            messages_from_turn_response(
                {
                    "turn_id": "turn-9",
                    "conversation_id": conv_id,
                    "assistant_text": f"Your support ticket {ticket_ref} was already created.",
                    "tool_results": [
                        {
                            "tool_name": "confirm_pending_action",
                            "data": {"ticket_ref": ticket_ref, "confirmation_id": conf_id, "status": "OPEN"},
                        }
                    ],
                    "response_language": "en-IN",
                },
                input_text="Continue creating my ticket.",
            )
        )

        st_submitted = _StrictKeyStreamlit()
        render_assistant(st_submitted, api, state, compact=True)
        self.assertTrue(any(k.startswith("copilot_text_input_") for k in st_submitted.text_area_keys))
        self.assertIn("copilot_send_button", st_submitted.button_keys)
        # No unsubmitted Confirm & Submit button may remain once submitted!
        self.assertFalse(any(k.startswith("support-confirm-") for k in st_submitted.button_keys))

    def test_real_streamlit_apptest_floating_dock_keeps_composer_usable_after_resume(self) -> None:
        from streamlit.testing.v1 import AppTest

        app_script = f"""
import sys
sys.path.insert(0, {repr(str(ROOT))})
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
import streamlit as st
from frontend.components.floating_assistant import render_floating_assistant
from frontend.components.conversation import messages_from_turn_response
from frontend.session_state import DEFAULTS

for k, v in DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = dict(v) if isinstance(v, dict) else (list(v) if isinstance(v, list) else (set(v) if isinstance(v, set) else v))

conv_id = "conv-apptest"
conf_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
st.session_state["authenticated"] = True
st.session_state["assistant_open"] = True
st.session_state["conversation_id"] = conv_id
st.session_state["loaded_conversation_id"] = conv_id
st.session_state["response_mode"] = "text"

pending = {{
    "confirmation_id": conf_id,
    "conversation_id": conv_id,
    "original_turn_id": "turn-5",
    "expires_at": expires,
    "action": {{
        "action_type": "create_support_ticket",
        "category": "transaction",
        "priority": "HIGH",
        "subject": "UPI transfer failed",
        "description": "Transferred ₹10,000 via UPI.",
        "amount": 10000.0,
    }},
}}
st.session_state["conversation_messages"] = [
    *messages_from_turn_response({{"turn_id": "t5", "conversation_id": conv_id, "assistant_text": "Proposal ready.", "pending_action": pending, "response_language": "en-IN"}}, input_text="HIGH"),
    *messages_from_turn_response({{"turn_id": "t6", "conversation_id": conv_id, "assistant_text": "Your Savings account balance is ₹52,000.00.", "response_language": "en-IN"}}, input_text="Tell me my account balance."),
    *messages_from_turn_response({{"turn_id": "t8", "conversation_id": conv_id, "assistant_text": "Resumed existing proposal.", "pending_action": {{**pending, "original_turn_id": "t8"}}, "response_language": "en-IN"}}, input_text="Continue creating my ticket."),
]

api = MagicMock()
api.list_conversations.return_value = {{"items": [{{"conversation_id": conv_id, "title": "Ticket chat"}}]}}
api.get_account_application_status.return_value = {{"found": False}}
render_floating_assistant(st, api, st.session_state, in_dock=True)
"""
        at = AppTest.from_string(app_script)
        at.run(timeout=20)
        self.assertFalse(at.exception, msg=str(at.exception))
        self.assertEqual(len(at.text_area), 1)
        self.assertFalse(at.text_area[0].disabled)
        self.assertTrue(any(btn.key == "copilot_send_button" for btn in at.button))

    @unittest.skipUnless(EDGE_PATH.exists(), "Microsoft Edge not installed")
    def test_edge_desktop_and_mobile_composer_visible_after_interrupted_resume(self) -> None:
        css = CSS_PATH.read_text(encoding="utf-8")
        html = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; font-family: system-ui, sans-serif; }}
{css}
</style>
</head>
<body>
<div class="st-key-assistant-responsive-open" style="width:100vw; height:100vh;">
  <div class="st-key-floating-assistant-dock" style="width:460px; margin-left:auto;">
    <div data-testid="stVerticalBlockBorderWrapper">
      <div>
        <div data-testid="stVerticalBlock">
          <div data-testid="stLayoutWrapper"><div class="st-key-floating-assistant-header">Vaani AI</div></div>
          <div data-testid="stLayoutWrapper">
            <div class="st-key-copilot-chat-scroll-area">
              <div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>User: I transferred ₹10,000...</p></div></div>
              <div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>Support ticket proposal: UPI, HIGH, ₹10,000</p></div></div>
              <div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>User: Tell me my account balance.</p></div></div>
              <div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>Assistant: Your balance is ₹52,000.00.</p></div></div>
              <div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>User: Continue creating my ticket.</p></div></div>
              <div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>Assistant: Resumed support ticket proposal: UPI, HIGH, ₹10,000</p></div></div>
            </div>
          </div>
          <div data-testid="stLayoutWrapper">
            <div class="st-key-copilot-sticky-composer">
              <div class="st-key-copilot-composer-pill">
                <div data-testid="stHorizontalBlock">
                  <div data-testid="stColumn"><button>+</button></div>
                  <div data-testid="stColumn"><div data-testid="stTextArea"><div data-testid="stTextAreaRootElement"><textarea placeholder="Message Vaani..."></textarea></div></div></div>
                  <div data-testid="stColumn"><button>Mic</button></div>
                  <div data-testid="stColumn" class="st-key-copilot_send_button"><button>➤</button></div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</div>
<div id="probe"></div>
<script>
const c = document.querySelector('.st-key-copilot-sticky-composer').getBoundingClientRect();
const t = document.querySelector('.st-key-copilot-composer-pill textarea').getBoundingClientRect();
const s = document.querySelector('.st-key-copilot_send_button button').getBoundingClientRect();
document.getElementById('probe').textContent = JSON.stringify({{
  vh: window.innerHeight,
  composerTop: c.top,
  composerBottom: c.bottom,
  composerHeight: c.height,
  textareaHeight: t.height,
  sendHeight: s.height
}});
</script>
</body>
</html>"""
        with tempfile.TemporaryDirectory() as td:
            html_file = Path(td) / "repro.html"
            html_file.write_text(html, encoding="utf-8")
            for vw, vh in [(1440, 900), (1280, 720), (390, 844)]:
                proc = run_edge_probe(EDGE_PATH, td, vw, vh, html_file)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                marker = '<div id="probe">'
                start = proc.stdout.index(marker) + len(marker)
                end = proc.stdout.index("</div>", start)
                metrics = json.loads(proc.stdout[start:end])
                self.assertGreaterEqual(metrics["composerHeight"], 40, msg=metrics)
                self.assertLessEqual(metrics["composerBottom"], vh + 1, msg=metrics)
                self.assertGreaterEqual(metrics["textareaHeight"], 30, msg=metrics)
                self.assertGreater(metrics["sendHeight"], 20, msg=metrics)


if __name__ == "__main__":
    unittest.main()
