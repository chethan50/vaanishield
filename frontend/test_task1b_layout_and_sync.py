"""Task 1B frontend layout, sticky composer visibility, and ticket-sync regression tests."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from frontend.browser_test_support import run_edge_probe

from frontend.components.conversation import (
    _render_support_action,
    message_from_history_turn,
    submit_support_confirmation,
)

ROOT = Path(__file__).resolve().parent.parent
CSS_PATH = ROOT / "frontend" / "assets" / "styles.css"
EDGE_PATH = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


class Task1BLayoutAndSyncTests(unittest.TestCase):
    def test_styles_constrain_floating_dock_and_keep_composer_unclipped(self) -> None:
        css = CSS_PATH.read_text(encoding="utf-8")
        self.assertIn(
            '.st-key-floating-assistant-dock > div[data-testid="stVerticalBlockBorderWrapper"] > div',
            css,
        )
        self.assertIn("height: 100% !important;", css)
        self.assertIn("height:calc(100dvh - 2rem) !important;", css)
        self.assertIn("not(:has(.st-key-copilot-chat-scroll-area))", css)

    def test_frontend_ticket_confirmation_sync_and_history_reload(self) -> None:
        api = MagicMock()
        api.confirm_assistant_action.return_value = {
            "status": "executed",
            "action_result": {"data": {"ticket_ref": "VS-1234567890ABCDEF1234567890ABCDEF", "status": "OPEN"}},
        }
        state = {
            "conversation_id": "conv-1",
            "support_action_outcomes": {},
        }
        pending = {
            "confirmation_id": "conf-1",
            "conversation_id": "conv-1",
            "original_turn_id": "turn-1",
            "action": {
                "action_type": "create_support_ticket",
                "category": "upi_transfer_failure",
                "priority": "high",
                "subject": "UPI failure",
                "description": "₹10,500 debited",
            },
        }
        res = submit_support_confirmation(api, state, pending, confirmed=True)
        self.assertEqual(res["status"], "executed")
        self.assertEqual(
            state["support_action_outcomes"]["create:conf-1"]["status"],
            "executed",
        )

        # Reloading conversation turns from history must never attach an unsubmitted pending_action.
        reloaded = message_from_history_turn(
            {
                "id": "turn-1",
                "role": "assistant",
                "assistant_text": "Support ticket proposal prepared.",
                "response_language": "en-IN",
                "is_code_mixed": False,
                "created_at": "2026-11-14T09:00:00Z",
            }
        )
        self.assertNotIn("pending_action", reloaded)
        self.assertTrue(reloaded.get("history_only"))

        # Rendering the original in-memory message after submission shows submitted state, not confirm buttons.
        st_mock = MagicMock()
        msg = {"conversation_id": "conv-1", "pending_action": pending}
        _render_support_action(st_mock, msg, api, state)
        # Confirm button must NOT be rendered once confirmation_state == "executed".
        button_labels = [c.args[0] for c in st_mock.button.call_args_list if c.args]
        self.assertNotIn("Confirm & Submit", button_labels)

    @unittest.skipUnless(EDGE_PATH.exists(), "Microsoft Edge not installed")
    def test_edge_viewport_geometry_keeps_sticky_composer_visible_with_long_ticket_card(self) -> None:
        css = CSS_PATH.read_text(encoding="utf-8")
        long_messages = "\n".join(
            f'<div data-testid="stLayoutWrapper"><div data-testid="stChatMessage"><p>Message turn {i}: Kannada-English UPI transfer complaint details.</p></div></div>'
            for i in range(1, 14)
        )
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
          <div data-testid="stLayoutWrapper">
            <div class="st-key-floating-assistant-header">Vaani AI · Banking Copilot</div>
          </div>
          <div data-testid="stLayoutWrapper">
            <div style="height:56px; padding:8px;">Language / Response Mode</div>
          </div>
          <div data-testid="stLayoutWrapper">
            <div data-testid="stExpander" style="height:44px; padding:8px;">Conversation history</div>
          </div>
          <div data-testid="stLayoutWrapper">
            <div class="st-key-copilot-chat-scroll-area">
              {long_messages}
              <div data-testid="stLayoutWrapper">
                <div style="border:1px solid #ddd; border-radius:12px; padding:16px; min-height:280px; background:#fff; color:#111;">
                  <h4>Support ticket proposal</h4>
                  <p>Category: UPI Transfer Failure | Priority: High | Amount: ₹10,500</p>
                  <p>Long description repeating details so the card pushes height beyond the dock.</p>
                </div>
              </div>
            </div>
          </div>
          <div data-testid="stLayoutWrapper">
            <div class="st-key-copilot-sticky-composer">
              <div class="st-key-copilot-composer-pill">
                <div data-testid="stHorizontalBlock">
                  <div data-testid="stColumn"><button>+</button></div>
                  <div data-testid="stColumn"><div data-testid="stTextArea"><div data-testid="stTextAreaRootElement"><textarea placeholder="Ask Vaani AI..."></textarea></div></div></div>
                  <div data-testid="stColumn"><button>Mic</button></div>
                  <div data-testid="stColumn" class="st-key-copilot_send_button"><button>Send</button></div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</div>
<div id="probe-out"></div>
<script>
const dock = document.querySelector('.st-key-floating-assistant-dock').getBoundingClientRect();
const composer = document.querySelector('.st-key-copilot-sticky-composer').getBoundingClientRect();
const textarea = document.querySelector('.st-key-copilot-composer-pill textarea').getBoundingClientRect();
const sendBtn = document.querySelector('.st-key-copilot_send_button button').getBoundingClientRect();
const scrollEl = document.querySelector('.st-key-copilot-chat-scroll-area');
document.getElementById('probe-out').textContent = JSON.stringify({{
  vw: window.innerWidth,
  vh: window.innerHeight,
  dockTop: dock.top,
  dockBottom: dock.bottom,
  composerTop: composer.top,
  composerBottom: composer.bottom,
  composerHeight: composer.height,
  textareaHeight: textarea.height,
  textareaBottom: textarea.bottom,
  sendHeight: sendBtn.height,
  scrollHeight: scrollEl.scrollHeight,
  clientHeight: scrollEl.clientHeight
}});
</script>
</body>
</html>"""
        with tempfile.TemporaryDirectory() as td:
            html_file = Path(td) / "layout_probe.html"
            html_file.write_text(html, encoding="utf-8")
            for vw, vh in [(1440, 900), (1280, 720), (1024, 680), (390, 844)]:
                proc = run_edge_probe(EDGE_PATH, td, vw, vh, html_file)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                marker = '<div id="probe-out">'
                start = proc.stdout.index(marker) + len(marker)
                end = proc.stdout.index("</div>", start)
                metrics = json.loads(proc.stdout[start:end])
                self.assertGreaterEqual(metrics["composerHeight"], 40, msg=metrics)
                self.assertLessEqual(metrics["composerBottom"], vh + 1, msg=metrics)
                self.assertLessEqual(metrics["textareaBottom"], vh + 1, msg=metrics)
                self.assertGreaterEqual(metrics["textareaHeight"], 30, msg=metrics)
                self.assertGreater(metrics["sendHeight"], 20, msg=metrics)
                self.assertGreater(metrics["scrollHeight"], metrics["clientHeight"], msg=metrics)


if __name__ == "__main__":
    unittest.main()
