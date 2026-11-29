import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock

from frontend.api_client import APIError, VaaniShieldAPI
from frontend.security_helpers import (
    execute_card_freeze_toggle,
    fetch_kyc_status_summary,
    finalize_card_block,
    load_security_activity_rows,
    start_card_block_request,
)


class Phase2ASecurityUITests(unittest.TestCase):
    def setUp(self):
        self.session = MagicMock()
        self.api = VaaniShieldAPI("http://localhost:8000", session=self.session)

    def _response(self, status_code: int, payload):
        resp = MagicMock()
        resp.status_code = status_code
        resp.headers = {"content-type": "application/json"}
        resp.content = json.dumps(payload).encode("utf-8")
        resp.text = json.dumps(payload)
        resp.json.return_value = payload
        return resp

    def test_api_client_card_freeze_block_and_security_activity_contracts(self):
        card_ref = "VSC-" + "A" * 24
        self.session.request.side_effect = [
            self._response(200, {"card_ref": card_ref, "status": "FROZEN", "success": True}),
            self._response(200, {"confirmation_id": "cbk_1234567890", "card_ref": card_ref}),
            self._response(200, {"card_ref": card_ref, "status": "BLOCKED", "success": True}),
            self._response(200, [{"login_result": "SUCCESS"}]),
        ]

        self.api.toggle_card_freeze(card_ref, freeze=True, confirmed=True, confirmation_id="operation-token")
        self.api.request_card_block(card_ref, reason="Lost Card")
        self.api.confirm_card_block(card_ref, "cbk_1234567890", confirmed=True, reason="Lost Card")
        self.api.get_security_activity(limit=10)

        calls = self.session.request.call_args_list
        self.assertEqual(calls[0].args, ("POST", f"http://localhost:8000/api/v1/me/cards/{card_ref}/freeze"))
        self.assertEqual(calls[0].kwargs["json"], {"freeze": True, "confirmed": True, "confirmation_id":"operation-token"})

        self.assertEqual(calls[1].args, ("POST", f"http://localhost:8000/api/v1/me/cards/{card_ref}/block-request"))
        self.assertEqual(calls[1].kwargs["json"], {"reason": "Lost Card"})

        self.assertEqual(calls[2].args, ("POST", f"http://localhost:8000/api/v1/me/cards/{card_ref}/block"))
        self.assertEqual(
            calls[2].kwargs["json"],
            {"confirmation_id": "cbk_1234567890", "confirmed": True, "reason": "Lost Card"},
        )

        self.assertEqual(calls[3].args, ("GET", "http://localhost:8000/api/v1/auth/demo/security-activity"))
        self.assertEqual(calls[3].kwargs["params"], {"limit": 10})

    def test_card_freeze_helper_requires_ref_and_confirmation(self):
        api = MagicMock()
        ok_missing, msg_missing = execute_card_freeze_toggle(api, None, freeze=True, confirmed=True)
        self.assertFalse(ok_missing)
        self.assertIn("unavailable", msg_missing.lower())
        api.toggle_card_freeze.assert_not_called()

        ok_unconf, msg_unconf = execute_card_freeze_toggle(api, "VSC-" + "1" * 24, freeze=True, confirmed=False)
        self.assertFalse(ok_unconf)
        self.assertIn("confirm", msg_unconf.lower())
        api.toggle_card_freeze.assert_not_called()

        api.toggle_card_freeze.side_effect = APIError(409, "Card is permanently blocked.")
        ok_err, msg_err = execute_card_freeze_toggle(api, "VSC-" + "1" * 24, freeze=False, confirmed=True, confirmation_id="operation-token")
        self.assertFalse(ok_err)
        self.assertEqual(msg_err, "Card is permanently blocked.")

    def test_card_block_helpers_handle_two_step_flow_and_errors(self):
        api = MagicMock()
        card_ref = "VSC-" + "B" * 24
        api.request_card_block.return_value = {"confirmation_id": "cbk_abc123", "card_ref": card_ref}
        api.confirm_card_block.return_value = {"card_ref": card_ref, "status": "BLOCKED", "success": True}

        ok_req, req_data = start_card_block_request(api, card_ref, reason="Stolen Card")
        self.assertTrue(ok_req)
        self.assertEqual(req_data["confirmation_id"], "cbk_abc123")

        ok_conf, conf_data = finalize_card_block(
            api, card_ref, req_data["confirmation_id"], confirmed=True, reason="Stolen Card"
        )
        self.assertTrue(ok_conf)
        self.assertEqual(conf_data["status"], "BLOCKED")

        api.confirm_card_block.side_effect = APIError(409, "Confirmation has expired.")
        ok_exp, msg_exp = finalize_card_block(api, card_ref, "cbk_abc123", confirmed=True)
        self.assertFalse(ok_exp)
        self.assertEqual(msg_exp, "Confirmation has expired.")

    def test_security_activity_helper_distinguishes_success_failed_and_errors(self):
        api = MagicMock()
        api.get_security_activity.return_value = [
            {
                "timestamp_ist": "2026-11-14 14:00:00 IST",
                "login_result": "SUCCESS",
                "email_attempted": "arjun@example.com",
                "device_platform": "Chrome / Windows",
                "ip_address": "127.0.0.1",
            },
            {
                "timestamp_ist": "2026-11-14 13:55:00 IST",
                "login_result": "FAILED",
                "email_attempted": "arjun@example.com",
                "device_platform": "Safari",
                "ip_address": "10.0.0.5",
            },
        ]
        summary = load_security_activity_rows(api, limit=10)
        self.assertIsNone(summary["error"])
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["success_count"], 1)
        self.assertEqual(summary["failed_count"], 1)
        self.assertEqual([row["Outcome"] for row in summary["rows"]], ["SUCCESS", "FAILED"])

        api.get_security_activity.side_effect = APIError(401, "Session expired.")
        err_summary = load_security_activity_rows(api, limit=10)
        self.assertEqual(err_summary["error"], "Session expired.")
        self.assertEqual(err_summary["rows"], [])

    def test_kyc_status_summary_uses_backend_state_without_fabricated_claims(self):
        api = MagicMock()
        api.get_current_account_application.return_value = {"application": None}
        api.list_account_applications.return_value = {"items": []}

        not_started = fetch_kyc_status_summary(api)
        self.assertEqual(not_started["status_code"], "NOT_VERIFIED")
        self.assertNotIn("ABCDE1234F", str(not_started))
        self.assertNotIn("LEVEL 3", str(not_started))

        api.get_current_account_application.return_value = {
            "application": {
                "application_ref": "VSA-1234567890ABCDEF",
                "status": "DRAFT",
                "documents": {
                    "AADHAAR_DEMO": {"uploaded": True},
                    "PAN_DEMO": {"uploaded": True},
                    "ADDRESS_PROOF_DEMO": {"uploaded": False},
                },
            }
        }
        draft_summary = fetch_kyc_status_summary(api)
        self.assertEqual(draft_summary["status_code"], "IN_PROGRESS")
        self.assertEqual(draft_summary["documents_uploaded"], 2)

        api.get_current_account_application.side_effect = APIError(503, "Backend unavailable")
        unavailable = fetch_kyc_status_summary(api)
        self.assertEqual(unavailable["status_code"], "UNAVAILABLE")
        self.assertEqual(unavailable["error"], "Backend unavailable")

    def test_app_py_has_no_direct_card_sql_auth_bypass_or_hardcoded_kyc(self):
        app_text = (Path(__file__).resolve().parent / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("UPDATE cards SET status = 'BLOCKED'", app_text)
        self.assertNotIn('st.query_params.get("demo_user")', app_text)
        self.assertNotIn('"Arjun@" in clean_pwd', app_text)
        self.assertNotIn("VERIFIED · LEVEL 3", app_text)
        self.assertNotIn("ABCDE1234F", app_text)


if __name__ == "__main__":
    unittest.main()

