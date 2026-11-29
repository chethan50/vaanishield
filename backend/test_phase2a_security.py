import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import auth, main
from frontend.api_client import build_text_turn_request
from services import database
from services.rate_limiter import reset_rate_limits
from services.seed_data import seed_database


_TEST_SECRET = "phase2a-security-test-signing-secret-32b"
_ARJUN_CRED = "TestFixture$Arjun#901"
_PRIYA_CRED = "TestFixture$Priya#902"
_RAHUL_CRED = "TestFixture$Rahul#903"


class Phase2ASecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "phase2a_test.db"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.env_patch = patch.dict(
            os.environ,
            {
                "VAANISHIELD_DEMO_SESSION_SECRET": _TEST_SECRET,
                "VAANISHIELD_DEMO_COOKIE_SECURE": "false",
                "VAANISHIELD_ENV": "development",
                "VAANISHIELD_RATE_LIMIT_ENABLED": "true",
                "VAANISHIELD_DEMO_ARJUN_PASSWORD": _ARJUN_CRED,
                "VAANISHIELD_DEMO_PRIYA_PASSWORD": _PRIYA_CRED,
                "VAANISHIELD_DEMO_RAHUL_PASSWORD": _RAHUL_CRED,
            },
        )
        self.db_patch.start()
        self.env_patch.start()
        reset_rate_limits()
        database.initialize_database()
        seed_database()

        self.old_overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(self.old_overrides)
        reset_rate_limits()
        self.env_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def _login(self, email: str, password: str, *, client: TestClient | None = None):
        target = client or self.client
        return target.post(
            "/api/v1/auth/demo/login",
            json={"email": email, "password": password},
        )

    def _get_arjun_active_card(self, client: TestClient | None = None) -> dict:
        target = client or self.client
        res = target.get("/api/v1/me/cards")
        self.assertEqual(res.status_code, 200, res.text)
        cards = res.json()
        self.assertTrue(cards)
        for card in cards:
            if card["status"] == "ACTIVE":
                return card
        self.fail("Expected at least one ACTIVE card for demo-arjun.")

    def test_cards_expose_opaque_card_ref_without_raw_card_id(self):
        self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 200)
        res = self.client.get("/api/v1/me/cards")
        self.assertEqual(res.status_code, 200)
        cards = res.json()
        self.assertTrue(cards)
        for card in cards:
            self.assertNotIn("card_id", card)
            self.assertRegex(card["card_ref"], r"^VSC-[A-F0-9]{24}$")

    def test_card_freeze_requires_card_ref_confirmation_and_audits(self):
        self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 200)
        active_card = self._get_arjun_active_card()
        card_ref = active_card["card_ref"]

        # Unconfirmed request rejected
        unconf = self.client.post(
            f"/api/v1/me/cards/{card_ref}/freeze",
            json={"freeze": True, "confirmed": False},
        )
        self.assertEqual(unconf.status_code, 422)

        # Raw last_four or numeric id rejected on card_ref route
        self.assertEqual(
            self.client.post(f"/api/v1/me/cards/{active_card['last_four']}/freeze-request", json={"freeze":True}).status_code,
            404,
        )
        self.assertEqual(self.client.post("/api/v1/me/cards/1/freeze-request", json={"freeze":True}).status_code, 404)

        # Freeze/unfreeze require server-issued, operation-bound confirmations.
        freeze_token = self.client.post(f"/api/v1/me/cards/{card_ref}/freeze-request", json={"freeze":True}).json()["confirmation_id"]
        frozen = self.client.post(
            f"/api/v1/me/cards/{card_ref}/freeze",
            json={"freeze": True, "confirmed": True, "confirmation_id":freeze_token},
        )
        self.assertEqual(frozen.status_code, 200, frozen.text)
        self.assertEqual(frozen.json()["status"], "FROZEN")
        self.assertNotIn("card_id", frozen.json())

        unfreeze_token = self.client.post(f"/api/v1/me/cards/{card_ref}/freeze-request", json={"freeze":False}).json()["confirmation_id"]
        unfrozen = self.client.post(
            f"/api/v1/me/cards/{card_ref}/freeze",
            json={"freeze": False, "confirmed": True, "confirmation_id":unfreeze_token},
        )
        self.assertEqual(unfrozen.status_code, 200, unfrozen.text)
        self.assertEqual(unfrozen.json()["status"], "ACTIVE")

        conn = database.get_connection()
        try:
            actions = [
                row["action"]
                for row in conn.execute("SELECT action FROM audit_logs ORDER BY log_id").fetchall()
            ]
            notifs = [
                row["category"]
                for row in conn.execute(
                    "SELECT category FROM notifications WHERE customer_key = 'demo-arjun'"
                ).fetchall()
            ]
        finally:
            conn.close()
        self.assertIn("CARD_FROZEN", actions)
        self.assertIn("CARD_UNFROZEN", actions)
        self.assertIn("security_alert", notifs)

    def test_card_permanent_block_two_step_security_lifecycle(self):
        # Unauthenticated blocked cleanly
        self.assertEqual(
            self.client.post("/api/v1/me/cards/VSC-" + "A" * 24 + "/block-request").status_code,
            401,
        )

        self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 200)
        card = self._get_arjun_active_card()
        card_ref = card["card_ref"]

        # Step 1: decline flow leaves card ACTIVE and prevents confirmation reuse
        req1 = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block-request",
            json={"reason": "Lost Card"},
        )
        self.assertEqual(req1.status_code, 200, req1.text)
        conf_id_1 = req1.json()["confirmation_id"]
        self.assertEqual(self._get_arjun_active_card()["card_ref"], card_ref)

        declined = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block",
            json={"confirmation_id": conf_id_1, "confirmed": False, "reason": "Lost Card"},
        )
        self.assertEqual(declined.status_code, 200, declined.text)
        self.assertFalse(declined.json()["success"])
        self.assertEqual(declined.json()["status"], "ACTIVE")

        replay_declined = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block",
            json={"confirmation_id": conf_id_1, "confirmed": True},
        )
        self.assertEqual(replay_declined.status_code, 409)

        # Cross-customer & cross-session checks
        with TestClient(main.app) as priya_client:
            self.assertEqual(
                self._login("priya@example.com", _PRIYA_CRED, client=priya_client).status_code,
                200,
            )
            self.assertEqual(
                priya_client.post(f"/api/v1/me/cards/{card_ref}/block-request").status_code,
                404,
            )
            self.assertEqual(
                priya_client.post(f"/api/v1/me/cards/{card_ref}/freeze-request",json={"freeze":True}).status_code,
                404,
            )

        # Session mismatch check (Arjun's 2nd session tries confirming 1st session's confirmation)
        req2 = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block-request",
            json={"reason": "Stolen Card"},
        )
        self.assertEqual(req2.status_code, 200)
        conf_id_2 = req2.json()["confirmation_id"]
        with TestClient(main.app) as second_session_client:
            self.assertEqual(
                self._login("arjun@example.com", _ARJUN_CRED, client=second_session_client).status_code,
                200,
            )
            mismatch = second_session_client.post(
                f"/api/v1/me/cards/{card_ref}/block",
                json={"confirmation_id": conf_id_2, "confirmed": True},
            )
            self.assertEqual(mismatch.status_code, 404)

        # Expiry enforcement
        past = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE pending_actions SET expires_at = ? WHERE confirmation_id = ?",
                (past, conf_id_2),
            )
            conn.commit()
        finally:
            conn.close()
        expired = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block",
            json={"confirmation_id": conf_id_2, "confirmed": True},
        )
        self.assertEqual(expired.status_code, 409)

        # Happy path: fresh request + confirm + replay protection + audit/notification + freeze blocked 409
        req3 = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block-request",
            json={"reason": "Suspicious / Fraudulent Transaction"},
        )
        self.assertEqual(req3.status_code, 200)
        conf_id_3 = req3.json()["confirmation_id"]

        confirm = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block",
            json={
                "confirmation_id": conf_id_3,
                "confirmed": True,
                "reason": "Suspicious / Fraudulent Transaction",
            },
        )
        self.assertEqual(confirm.status_code, 200, confirm.text)
        self.assertTrue(confirm.json()["success"])
        self.assertEqual(confirm.json()["status"], "BLOCKED")

        # Replay of executed confirmation fails
        replay = self.client.post(
            f"/api/v1/me/cards/{card_ref}/block",
            json={"confirmation_id": conf_id_3, "confirmed": True},
        )
        self.assertEqual(replay.status_code, 409)

        # Blocked card cannot be unfrozen
        self.assertEqual(
            self.client.post(
                f"/api/v1/me/cards/{card_ref}/freeze-request",
                json={"freeze": False},
            ).status_code,
            409,
        )

    def test_auth_bypass_variants_and_demo_session_gating(self):
        # Demo session disabled by default
        disabled = self.client.post(
            "/api/v1/auth/demo/session",
            json={"customer_key": "demo-arjun"},
        )
        self.assertEqual(disabled.status_code, 403)

        # Disabled in production even when opt-in flag is set
        with patch.dict(
            os.environ,
            {
                "VAANISHIELD_ENV": "production",
                "VAANISHIELD_ENABLE_DEMO_SESSION": "true",
            },
        ):
            prod_resp = self.client.post(
                "/api/v1/auth/demo/session",
                json={"customer_key": "demo-arjun"},
            )
            self.assertEqual(prod_resp.status_code, 403)

        # Enabled only in explicit dev opt-in
        with patch.dict(
            os.environ,
            {
                "VAANISHIELD_ENV": "development",
                "VAANISHIELD_ENABLE_DEMO_SESSION": "true",
            },
        ):
            dev_resp = self.client.post(
                "/api/v1/auth/demo/session",
                json={"customer_key": "demo-arjun"},
            )
            self.assertEqual(dev_resp.status_code, 200)

        # Negative password checks
        for email, pwd, expected_codes in (
            ("arjun@example.com", "WrongPassword123", (401,)),
            ("arjun@example.com", "", (401, 422)),
            ("arjun@example.com", "Priya@", (401,)),
            ("priya@example.com", "Rahul@", (401,)),
            ("unknown@example.com", _ARJUN_CRED, (401,)),
        ):
            res = self._login(email, pwd)
            self.assertIn(res.status_code, expected_codes, f"Unexpected status for {email}/{pwd!r}: {res.status_code}")

    def test_logout_revokes_server_side_session_across_protected_endpoints(self):
        login = self._login("arjun@example.com", _ARJUN_CRED)
        self.assertEqual(login.status_code, 200)
        cookie_value = self.client.cookies.get(auth.SESSION_COOKIE_NAME)
        self.assertTrue(cookie_value)

        self.assertEqual(self.client.get("/api/v1/me/cards").status_code, 200)

        # Logout revokes session server-side
        logout = self.client.delete("/api/v1/auth/demo/session")
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.client.delete("/api/v1/auth/demo/session").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/demo/session").status_code, 401)

        # A new password login works, while the previous cookie stays revoked.
        self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 200)
        self.assertNotEqual(self.client.cookies.get(auth.SESSION_COOKIE_NAME), cookie_value)
        self.assertEqual(self.client.get("/api/v1/me/cards").status_code, 200)

        # Replaying old cookie after logout fails across protected endpoints
        with TestClient(main.app) as replay_client:
            replay_client.cookies.set(
                auth.SESSION_COOKIE_NAME, cookie_value, path=auth.SESSION_COOKIE_PATH
            )
            self.assertEqual(replay_client.get("/api/v1/auth/demo/session").status_code, 401)
            self.assertEqual(replay_client.get("/api/v1/me/cards").status_code, 401)
            self.assertEqual(
                replay_client.get("/api/v1/auth/demo/security-activity").status_code, 401
            )

    def test_rate_limiting_auth_assistant_and_voice_uploads(self):
        with patch.dict(
            os.environ,
            {
                "VAANISHIELD_AUTH_RATE_LIMIT": "2",
                "VAANISHIELD_ASSISTANT_RATE_LIMIT": "2",
                "VAANISHIELD_UPLOAD_RATE_LIMIT": "2",
            },
        ):
            reset_rate_limits()
            self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 200)
            self.assertEqual(self._login("arjun@example.com", "wrong").status_code, 401)
            limited_auth = self._login("arjun@example.com", "wrong")
            self.assertEqual(limited_auth.status_code, 429)
            self.assertIn("Retry-After", limited_auth.headers)

            # Voice upload rate limit
            wav_bytes = b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
            for _ in range(2):
                up = self.client.post(
                    "/api/v1/voice/uploads",
                    files={"file": ("sample.wav", io.BytesIO(wav_bytes), "audio/wav")},
                )
                self.assertEqual(up.status_code, 201, up.text)
            up_limited = self.client.post(
                "/api/v1/voice/uploads",
                files={"file": ("sample.wav", io.BytesIO(wav_bytes), "audio/wav")},
            )
            self.assertEqual(up_limited.status_code, 429)
            self.assertIn("Retry-After", up_limited.headers)

            # Assistant turn rate limit (mock assistant engine so no external LLM call runs)
            conv_id = "123e4567-e89b-42d3-a456-426614174000"
            fake_turn_response = {
                "conversation_id": conv_id,
                "turn_id": "123e4567-e89b-42d3-a456-426614174001",
                "assistant_text": "Balance check ok.",
                "input_mode": "text",
                "output_mode": "text",
                "response_language": "en-IN",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            with patch("backend.assistant_routes.process_assistant_turn", return_value=fake_turn_response):
                for _ in range(2):
                    turn_res = self.client.post(
                        "/api/v1/assistant/turns",
                        json=build_text_turn_request(conv_id, "hello", "text"),
                    )
                    self.assertEqual(turn_res.status_code, 200, turn_res.text)
                turn_limited = self.client.post(
                    "/api/v1/assistant/turns",
                    json=build_text_turn_request(conv_id, "hello", "text"),
                )
                self.assertEqual(turn_limited.status_code, 429)
                self.assertIn("Retry-After", turn_limited.headers)

    def test_legacy_voice_and_agent_routes_require_authenticated_customer_scope(self):
        wav_bytes = b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
        # Unauthenticated legacy voice rejected
        self.assertEqual(
            self.client.post(
                "/api/voice/transcribe",
                files={"audio": ("sample.wav", io.BytesIO(wav_bytes), "audio/wav")},
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/voice/speak", json={"text": "hello"}).status_code,
            401,
        )

        # Unauthenticated legacy agent rejected even with forged static action header
        with patch.dict(os.environ, {"VAANISHIELD_ACTION_TOKEN": "legacy-static-secret"}):
            self.assertEqual(
                self.client.post(
                    "/api/agent/account-balance",
                    headers={"x-vaanishield-token": "legacy-static-secret"},
                ).status_code,
                401,
            )

        # Authenticated Priya only sees Priya on /api/agent/*, never hardcoded demo-arjun
        self.assertEqual(self._login("priya@example.com", _PRIYA_CRED).status_code, 200)
        bal = self.client.post("/api/agent/account-balance")
        self.assertEqual(bal.status_code, 200, bal.text)
        self.assertEqual(bal.json()["customer"]["customer_key"], "demo-priya")

        cards = self.client.post("/api/agent/card-details")
        self.assertEqual(cards.status_code, 200, cards.text)
        for card in cards.json()["cards"]:
            self.assertNotIn("card_id", card)

    def test_security_activity_endpoint_respects_limit_and_customer_isolation(self):
        self.assertEqual(self._login("priya@example.com", _PRIYA_CRED).status_code, 200)
        self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 200)
        self._login("arjun@example.com", "wrong")

        res = self.client.get("/api/v1/auth/demo/security-activity", params={"limit": 1})
        self.assertEqual(res.status_code, 200, res.text)
        entries = res.json()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["email_attempted"], "arjun@example.com")

    def test_all_three_demo_customers_login_and_wrong_password_rejected(self):
        for email, expected_key, valid_cred in (
            ("arjun@example.com", "demo-arjun", _ARJUN_CRED),
            ("priya@example.com", "demo-priya", _PRIYA_CRED),
            ("rahul@example.com", "demo-rahul", _RAHUL_CRED),
        ):
            with TestClient(main.app) as cust_client:
                bad_res = self._login(email, valid_cred + "-wrong", client=cust_client)
                self.assertEqual(bad_res.status_code, 401)
                ok_res = self._login(email, valid_cred, client=cust_client)
                self.assertEqual(ok_res.status_code, 200, ok_res.text)
                self.assertEqual(ok_res.json()["customer_key"], expected_key)

    def test_demo_password_hash_repair_and_preservation_in_initialize_database(self):
        # 1. Corrupt demo hashes to malformed 13-char string, empty string, and NULL
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE customers SET password_hash = ? WHERE customer_key = 'demo-arjun'",
                ("pbkdf2_sha256",),
            )
            conn.execute(
                "UPDATE customers SET password_hash = ? WHERE customer_key = 'demo-priya'",
                ("",),
            )
            conn.execute(
                "UPDATE customers SET password_hash = NULL WHERE customer_key = 'demo-rahul'"
            )
            conn.commit()
        finally:
            conn.close()

        self.assertFalse(database.is_valid_password_hash("pbkdf2_sha256"))
        self.assertFalse(database.is_valid_password_hash(""))
        self.assertFalse(database.is_valid_password_hash(None))
        self.assertFalse(database.is_valid_password_hash("pbkdf2_sha256$100000$nothex$nothex"))

        # Repair occurs on initialize_database()
        database.initialize_database()

        conn = database.get_connection()
        try:
            rows = {
                row["customer_key"]: row["password_hash"]
                for row in conn.execute(
                    "SELECT customer_key, password_hash FROM customers"
                ).fetchall()
            }
        finally:
            conn.close()

        for key, cred in (
            ("demo-arjun", _ARJUN_CRED),
            ("demo-priya", _PRIYA_CRED),
            ("demo-rahul", _RAHUL_CRED),
        ):
            self.assertTrue(database.is_valid_password_hash(rows[key]))
            self.assertTrue(database.verify_password(cred, rows[key]))

        # 2. Repeated initialize_database() preserves existing valid hashes (idempotent)
        custom_arjun_hash = database.hash_password("CustomRotated$Arjun#999")
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE customers SET password_hash = ? WHERE customer_key = 'demo-arjun'",
                (custom_arjun_hash,),
            )
            conn.commit()
        finally:
            conn.close()

        database.initialize_database()
        database.initialize_database()

        conn = database.get_connection()
        try:
            after_rows = {
                row["customer_key"]: row["password_hash"]
                for row in conn.execute(
                    "SELECT customer_key, password_hash FROM customers"
                ).fetchall()
            }
        finally:
            conn.close()

        self.assertEqual(after_rows["demo-arjun"], custom_arjun_hash)
        self.assertEqual(after_rows["demo-priya"], rows["demo-priya"])
        self.assertEqual(after_rows["demo-rahul"], rows["demo-rahul"])

    def test_missing_env_credential_and_production_mode_behavior(self):
        # Corrupt arjun's hash and unset VAANISHIELD_DEMO_ARJUN_PASSWORD
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE customers SET password_hash = ? WHERE customer_key = 'demo-arjun'",
                ("pbkdf2_sha256",),
            )
            conn.commit()
        finally:
            conn.close()

        with patch.dict(os.environ, {"VAANISHIELD_DEMO_ARJUN_PASSWORD": ""}):
            with self.assertLogs("services.database", level="WARNING") as captured:
                database.initialize_database()
            joined_logs = "\n".join(captured.output)
            self.assertIn("demo_password_not_configured", joined_logs)
            self.assertNotIn(_ARJUN_CRED, joined_logs)
            self.assertNotIn(_PRIYA_CRED, joined_logs)
            self.assertNotIn(_RAHUL_CRED, joined_logs)

            conn = database.get_connection()
            try:
                arjun_hash = conn.execute(
                    "SELECT password_hash FROM customers WHERE customer_key = 'demo-arjun'"
                ).fetchone()["password_hash"]
            finally:
                conn.close()
            self.assertIsNone(arjun_hash)
            self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 401)
            self.assertEqual(self._login("arjun@example.com", "pbkdf2_sha256").status_code, 401)

        # Production mode skips demo password seeding and repair even when env vars are set
        with patch.dict(os.environ, {"VAANISHIELD_ENV": "production"}):
            seed_database(reset=True)
            database.initialize_database()
            conn = database.get_connection()
            try:
                prod_hashes = [
                    row["password_hash"]
                    for row in conn.execute("SELECT password_hash FROM customers").fetchall()
                ]
            finally:
                conn.close()
            self.assertEqual(prod_hashes, [None, None, None])
            self.assertEqual(self._login("arjun@example.com", _ARJUN_CRED).status_code, 401)


if __name__ == "__main__":
    unittest.main()
