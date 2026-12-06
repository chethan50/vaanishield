"""The live status bubble shown in the Vaani panel while a turn runs."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from frontend.api_client import APIError
from frontend.pages import assistant as page


class _Slot:
    def __init__(self):
        self.shown = []
        self.cleared = False

    def markdown(self, body, unsafe_allow_html=False):
        self.shown.append(body)

    def empty(self):
        self.cleared = True


class _SlowAPI:
    """Turn request that waits until the test has seen a progress poll."""

    def __init__(self, labels, *, error=None):
        self.labels = list(labels)
        self.error = error
        self.polled = threading.Event()
        self.sent = 0

    def send_assistant_turn(self, payload):
        self.sent += 1
        self.polled.wait(5)
        if self.error:
            raise self.error
        return {"ok": True}

    def progress_reader(self):
        return self

    def get_turn_progress(self, client_turn_id):
        label = self.labels.pop(0) if self.labels else "Putting your answer together…"
        if not self.labels:
            self.polled.set()
        return {"label": label, "done": False}


class LiveStatusTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(page, "_LIVE_STATUS_POLL_SECONDS", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_labels_are_shown_then_cleared(self):
        slot, api = _Slot(), _SlowAPI(["Thinking…", "Checking your transactions…"])
        state = {page.LIVE_STATUS_SLOT_KEY: slot}
        result = page._send_with_live_status(api, state, {"client_turn_id": "t-1", "input_mode": "text"})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(api.sent, 1, "the turn is sent exactly once")
        self.assertTrue(any("Checking your transactions…" in body for body in slot.shown))
        self.assertTrue(slot.cleared)

    def test_errors_from_the_turn_request_are_raised_unchanged(self):
        slot, api = _Slot(), _SlowAPI(["Thinking…"], error=APIError(409, "Turn conflict"))
        state = {page.LIVE_STATUS_SLOT_KEY: slot}
        with self.assertRaises(APIError) as caught:
            page._send_with_live_status(api, state, {"client_turn_id": "t-2"})
        self.assertEqual(caught.exception.status_code, 409)
        self.assertTrue(slot.cleared)

    def test_without_a_status_slot_the_turn_is_sent_directly(self):
        api = MagicMock()
        api.send_assistant_turn.return_value = {"ok": True}
        self.assertEqual(page._send_with_live_status(api, {}, {"client_turn_id": "t-3"}), {"ok": True})
        api.progress_reader.assert_not_called()

    def test_bubble_escapes_labels_and_shows_seconds_after_two(self):
        bubble = page.live_status_html("<b>Checking</b>", 1)
        self.assertIn("&lt;b&gt;Checking&lt;/b&gt;", bubble)
        self.assertNotIn("vaani-live-time", bubble)
        self.assertIn(">3s<", page.live_status_html("Thinking…", 3))


if __name__ == "__main__":
    unittest.main()
