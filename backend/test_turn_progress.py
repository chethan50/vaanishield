"""Live progress status for in-flight assistant turns."""

import threading
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth, main
from services import turn_progress
from services.principal import CustomerPrincipal


def _principal(key):
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=30))


class TurnProgressTests(unittest.TestCase):
    def test_reports_follow_the_turn_and_end_as_done(self):
        turn = uuid4()
        with turn_progress.tracking("demo-arjun", turn, "Reading your message…"):
            self.assertEqual(turn_progress.get("demo-arjun", turn)["label"], "Reading your message…")
            turn_progress.report_tool("search_transactions")
            status = turn_progress.get("demo-arjun", turn)
            self.assertEqual(status["label"], "Checking your transactions…")
            self.assertFalse(status["done"])
        self.assertTrue(turn_progress.get("demo-arjun", turn)["done"])

    def test_reports_outside_a_turn_or_on_other_threads_are_ignored(self):
        turn_progress.report("thinking", "Thinking…")  # no tracked turn: no error, no entry
        turn = uuid4()
        with turn_progress.tracking("demo-arjun", turn):
            worker = threading.Thread(target=turn_progress.report, args=("x", "From another thread"))
            worker.start()
            worker.join()
            self.assertEqual(turn_progress.get("demo-arjun", turn)["label"], "Reading your message…")

    def test_unknown_tools_get_a_generic_label(self):
        turn = uuid4()
        with turn_progress.tracking("demo-arjun", turn):
            turn_progress.report_tool("something_new")
            self.assertEqual(turn_progress.get("demo-arjun", turn)["label"], "Working on it…")


class TurnProgressEndpointTests(unittest.TestCase):
    def setUp(self):
        self.original_overrides = main.app.dependency_overrides.copy()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(self.original_overrides)

    def _as(self, key):
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal(key)

    def test_customer_sees_only_their_own_turn_progress(self):
        turn = uuid4()
        with turn_progress.tracking("demo-arjun", turn):
            turn_progress.report("thinking", "Thinking…")
            self._as("demo-arjun")
            response = self.client.get(f"/api/v1/assistant/turns/{turn}/progress")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["label"], "Thinking…")
            self.assertEqual(set(response.json()), {"stage", "label", "done", "elapsed_ms"})
            self._as("demo-priya")
            self.assertEqual(self.client.get(f"/api/v1/assistant/turns/{turn}/progress").status_code, 404)

    def test_unknown_turn_is_404(self):
        self._as("demo-arjun")
        self.assertEqual(self.client.get(f"/api/v1/assistant/turns/{uuid4()}/progress").status_code, 404)


if __name__ == "__main__":
    unittest.main()
