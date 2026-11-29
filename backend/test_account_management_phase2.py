"""Isolated tests for Account Management Phase 2 + Phase 1 follow-up remediation."""

import csv
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pypdf import PdfReader

from backend import auth, main
from services import assistant_service, conversation_service, database
from services.account_statement_service import create_statement_download_token
from services.assistant_service import AssistantOrchestrator, AssistantTurnRequest
from services.database import hash_password
from services.principal import CustomerPrincipal


def _principal(customer_key: str) -> CustomerPrincipal:
    return CustomerPrincipal(
        customer_key=customer_key,
        auth_method="demo_cookie",
        session_id=f"sess-{customer_key}",
        issued_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


class AccountManagementPhase2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir = tempfile.TemporaryDirectory()
        cls._db_patch = patch.object(
            database, "DB_PATH", Path(cls._temp_dir.name) / "acct-mgmt-p2.sqlite3"
        )
        cls._db_patch.start()
        database.initialize_database()
        conn = database.get_connection()
        try:
            arjun_pw = hash_password("ArjunPass#123")
            conn.execute(
                "INSERT INTO customers (customer_id, customer_key, name, email, phone, monthly_income, password_hash) "
                "VALUES (1, 'demo-arjun', 'Arjun Demo', 'arjun@example.test', '+919999990001', 120000, ?)",
                (arjun_pw,),
            )
            conn.execute(
                "INSERT INTO customers (customer_id, customer_key, name, email, phone, monthly_income) "
                "VALUES (2, 'demo-priya', 'Priya Demo', 'priya@example.test', '+919999990002', 85000)"
            )

            # Arjun has TWO SAVINGS accounts, ONE SALARY account, ONE empty CURRENT account
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (10, 1, '1111222233334444', 'SAVINGS', 25000.00, 'ACTIVE', '2025-01-15')"
            )
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (11, 1, '1111222233335555', 'SAVINGS', 18000.00, 'ACTIVE', '2025-06-01')"
            )
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (12, 1, '5555666677778888', 'SALARY', 95000.00, 'ACTIVE', '2025-03-10')"
            )
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (13, 1, '9999000011112222', 'CURRENT', 5000.00, 'ACTIVE', '2026-01-01')"
            )
            # Priya has ONE SAVINGS account
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (20, 2, '4444333322221111', 'SAVINGS', 42000.00, 'ACTIVE', '2025-02-20')"
            )

            # Distinct transactions per account
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (10, 'DEBIT', 1200.00, 'Sav1 Grocery', 'GROCERIES', 'SUCCESS', 'A-S1-1', '2026-08-10T10:00:00+05:30', 'Sav1')"
            )
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (11, 'DEBIT', 2500.00, 'Sav2 Electronics', 'SHOPPING', 'SUCCESS', 'A-S2-1', '2026-08-11T10:00:00+05:30', 'Sav2')"
            )
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (12, 'CREDIT', 95000.00, 'Acme Payroll', 'SALARY', 'SUCCESS', 'A-SAL-1', '2026-08-01T09:00:00+05:30', 'Salary')"
            )
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (20, 'DEBIT', 3200.00, 'Priya Mart', 'SHOPPING', 'SUCCESS', 'P-S1-1', '2026-08-12T12:00:00+05:30', 'Priya')"
            )
            conn.commit()
        finally:
            conn.close()

    @classmethod
    def tearDownClass(cls):
        cls._db_patch.stop()
        cls._temp_dir.cleanup()

    def setUp(self):
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-arjun")
        self.client = TestClient(main.app)
        self.orchestrator = AssistantOrchestrator(llm_provider=None)

    def tearDown(self):
        main.app.dependency_overrides.clear()

    def _new_conv(self, principal: CustomerPrincipal):
        return uuid4().__class__(conversation_service.create_conversation(principal)["conversation_id"])

    def _turn(self, principal: CustomerPrincipal, conv_id, text: str):
        req = AssistantTurnRequest(
            conversation_id=conv_id,
            client_turn_id=uuid4(),
            input_mode="text",
            output_mode="text",
            text=text,
            language_hint="auto",
        )
        return self.orchestrator.process_turn(principal, req)

    def test_profile_management_crud_validation_isolation_and_audit(self):
        # 1. Read profile
        resp = self.client.get("/api/v1/me/profile")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["name"], "Arjun Demo")
        self.assertEqual(body["email"], "arjun@example.test")
        self.assertNotIn("customer_id", resp.text)
        self.assertNotIn("customer_key", resp.text)
        self.assertNotIn("password_hash", resp.text)

        # 2. Sensitive contact update requires confirmed=True
        no_conf = self.client.patch("/api/v1/me/profile", json={"phone": "9876543210"})
        self.assertEqual(no_conf.status_code, 422)

        # 3. Wrong current_password rejected with 403
        bad_pw = self.client.patch(
            "/api/v1/me/profile",
            json={"phone": "9876543210", "confirmed": True, "current_password": "wrong"},
        )
        self.assertEqual(bad_pw.status_code, 403)

        # 4. Valid phone + email + address update with password step-up
        ok_upd = self.client.patch(
            "/api/v1/me/profile",
            json={
                "phone": "98765 43210",
                "email": "ARJUN.NEW@EXAMPLE.TEST",
                "address_line_1": "12 MG Road",
                "address_line_2": "Indiranagar",
                "city": "Bengaluru",
                "state": "Karnataka",
                "postal_code": "560038",
                "country": "India",
                "confirmed": True,
                "current_password": "ArjunPass#123",
            },
        )
        self.assertEqual(ok_upd.status_code, 200)
        upd_data = ok_upd.json()
        self.assertEqual(upd_data["phone"], "+919876543210")
        self.assertEqual(upd_data["email"], "arjun.new@example.test")
        self.assertEqual(upd_data["postal_code"], "560038")
        self.assertEqual(upd_data["verification_method"], "session_password_reauth")
        self.assertIn("phone", upd_data["changed_fields"])

        # 5. Update address only without changing contact
        addr_upd = self.client.patch(
            "/api/v1/me/profile",
            json={"address_line_1": "44 Church Street", "postal_code": "560001"},
        )
        self.assertEqual(addr_upd.status_code, 200)
        self.assertEqual(addr_upd.json()["address_line_1"], "44 Church Street")

        # 6. Duplicate email rejected with 409
        dup_email = self.client.patch(
            "/api/v1/me/profile",
            json={"email": "priya@example.test", "confirmed": True},
        )
        self.assertEqual(dup_email.status_code, 409)

        # 7. Invalid formats rejected with 422
        self.assertEqual(
            self.client.patch("/api/v1/me/profile", json={"phone": "12345", "confirmed": True}).status_code,
            422,
        )
        self.assertEqual(
            self.client.patch("/api/v1/me/profile", json={"email": "not-an-email", "confirmed": True}).status_code,
            422,
        )
        self.assertEqual(
            self.client.patch("/api/v1/me/profile", json={"postal_code": "ABC", "country": "India"}).status_code,
            422,
        )

        # 8. Audit trail records changes without sensitive secrets
        audit_resp = self.client.get("/api/v1/me/profile/audit")
        self.assertEqual(audit_resp.status_code, 200)
        events = audit_resp.json()
        self.assertGreaterEqual(len(events), 2)
        self.assertNotIn("ArjunPass#123", audit_resp.text)
        self.assertNotIn("password", audit_resp.text.lower().replace("session_password_reauth", ""))

        # 9. Cross-customer isolation: Priya only sees Priya's profile and audit
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-priya")
        priya_prof = self.client.get("/api/v1/me/profile")
        self.assertEqual(priya_prof.status_code, 200)
        self.assertEqual(priya_prof.json()["email"], "priya@example.test")
        self.assertEqual(self.client.get("/api/v1/me/profile/audit").json(), [])

        # 10. Unauthenticated rejected
        main.app.dependency_overrides.clear()
        self.assertEqual(self.client.get("/api/v1/me/profile").status_code, 401)
        self.assertEqual(self.client.patch("/api/v1/me/profile", json={"city": "Pune"}).status_code, 401)

    def test_multiple_account_disambiguation_en_hi_kn_and_isolation(self):
        arjun = _principal("demo-arjun")
        priya = _principal("demo-priya")

        # 1. Priya has ONE savings account -> no disambiguation needed
        p_conv = self._new_conv(priya)
        p_resp = self._turn(priya, p_conv, "Show transactions from my savings account.")
        self.assertIn("Priya Mart", p_resp.assistant_text)

        # 2. Arjun has TWO savings accounts -> triggers disambiguation
        a_conv = self._new_conv(arjun)
        a_turn1 = self._turn(arjun, a_conv, "Show transactions from my savings account.")
        self.assertIn("multiple matching accounts", a_turn1.assistant_text.lower())
        self.assertIn("4444", a_turn1.assistant_text)
        self.assertIn("5555", a_turn1.assistant_text)

        # 3. Conversation isolation: a different conversation for Arjun does NOT share conv1's pending state
        other_conv = self._new_conv(arjun)
        other_resp = self._turn(arjun, other_conv, "2")
        self.assertNotIn("Sav2 Electronics", other_resp.assistant_text)

        # 4. Foreign VSA ref rejected safely in a_conv
        priya_ref = self._turn_accounts("demo-priya")[0]["account_ref"]
        bad_ref_resp = self._turn(arjun, a_conv, priya_ref)
        self.assertIn("not valid", bad_ref_resp.assistant_text.lower())

        # 5. Select second savings account ("5555") -> executes original tx lookup for Sav2
        a_turn2 = self._turn(arjun, a_conv, "5555")
        self.assertIn("Sav2 Electronics", a_turn2.assistant_text)
        self.assertNotIn("Sav1 Grocery", a_turn2.assistant_text)

        # 6. Hindi and Kannada disambiguation routing
        hi_conv = self._new_conv(arjun)
        hi_resp = self._turn(arjun, hi_conv, "मेरे बचत खाते के लेनदेन दिखाएं")
        self.assertIn("4444", hi_resp.assistant_text)
        hi_sel = self._turn(arjun, hi_conv, "पहला")
        self.assertIn("Sav1 Grocery", hi_sel.assistant_text)

        kn_conv = self._new_conv(arjun)
        kn_resp = self._turn(arjun, kn_conv, "ನನ್ನ ಉಳಿತಾಯ ಖಾತೆಯ ವಹಿವಾಟುಗಳನ್ನು ತೋರಿಸಿ")
        self.assertIn("4444", kn_resp.assistant_text)
        kn_sel = self._turn(arjun, kn_conv, "ಎರಡನೇ")
        self.assertIn("Sav2 Electronics", kn_sel.assistant_text)

        # 7. Expired clarification handled safely
        exp_conv = self._new_conv(arjun)
        self._turn(arjun, exp_conv, "Show transactions from my savings account.")
        conn = database.get_connection()
        try:
            past = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            conn.execute(
                "UPDATE account_clarifications SET expires_at = ? WHERE conversation_id = ?",
                (past, str(exp_conv)),
            )
            conn.commit()
        finally:
            conn.close()
        exp_resp = self._turn(arjun, exp_conv, "1")
        self.assertIn("expired", exp_resp.assistant_text.lower())

    def _turn_accounts(self, customer_key: str) -> list[dict]:
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal(customer_key)
        return self.client.get("/api/v1/me/accounts").json()

    def test_vaani_ai_statement_downloads_and_token_security(self):
        arjun = _principal("demo-arjun")
        priya = _principal("demo-priya")

        # 1. Single-account customer asks for August 2026 PDF directly
        p_conv = self._new_conv(priya)
        p_stmt = self._turn(priya, p_conv, "Give me my August 2026 account statement in PDF.")
        self.assertEqual(p_stmt.tool_results[0].tool_name, "prepare_account_statement")
        p_meta = p_stmt.tool_results[0].data["statement_download"]
        self.assertEqual(p_meta["format"], "pdf")
        p_token = p_meta["download_token"]

        # Cross-customer download attempt (Arjun tries Priya's token) -> 404
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: arjun
        self.assertEqual(
            self.client.get(f"/api/v1/me/accounts/statements/downloads/{p_token}").status_code,
            404,
        )

        # Unauthenticated download -> 401
        main.app.dependency_overrides.clear()
        self.assertEqual(
            self.client.get(f"/api/v1/me/accounts/statements/downloads/{p_token}").status_code,
            401,
        )

        # Priya downloads valid PDF, verified readable via pypdf, and single-use enforced (410 on reuse)
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: priya
        dl_pdf = self.client.get(f"/api/v1/me/accounts/statements/downloads/{p_token}")
        self.assertEqual(dl_pdf.status_code, 200)
        self.assertEqual(dl_pdf.headers["content-type"], "application/pdf")
        extracted = "\n".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(dl_pdf.content)).pages)
        self.assertIn("Priya Mart", extracted)
        self.assertEqual(
            self.client.get(f"/api/v1/me/accounts/statements/downloads/{p_token}").status_code,
            410,
        )

        # 2. Multi-step: missing date clarification on salary account -> CSV download
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: arjun
        a_conv = self._new_conv(arjun)
        sal_ask = self._turn(arjun, a_conv, "Generate a CSV statement for my salary account.")
        self.assertIn("date range", sal_ask.assistant_text.lower())
        sal_done = self._turn(arjun, a_conv, "2026-08-01 to 2026-08-31")
        sal_meta = sal_done.tool_results[0].data["statement_download"]
        sal_csv = self.client.get(sal_meta["download_path"])
        self.assertEqual(sal_csv.status_code, 200)
        csv_rows = list(csv.DictReader(io.StringIO(sal_csv.text)))
        self.assertEqual(len(csv_rows), 1)
        self.assertEqual(csv_rows[0]["merchant"], "Acme Payroll")

        # 3. Multi-step: missing account + multiple savings disambiguation -> empty CURRENT statement
        a_conv2 = self._new_conv(arjun)
        cur_ask = self._turn(arjun, a_conv2, "Download my current account statement in PDF.")
        self.assertIn("date range", cur_ask.assistant_text.lower())
        cur_done = self._turn(arjun, a_conv2, "2026-08-01 to 2026-08-31")
        cur_meta = cur_done.tool_results[0].data["statement_download"]
        cur_pdf = self.client.get(cur_meta["download_path"])
        self.assertEqual(cur_pdf.status_code, 200)
        cur_text = PdfReader(io.BytesIO(cur_pdf.content)).pages[0].extract_text() or ""
        self.assertIn("No recorded transactions found", cur_text)

        # 4. Expired token rejected with 410
        arjun_sav_ref = self._turn_accounts("demo-arjun")[0]["account_ref"]
        exp_meta = create_statement_download_token(arjun, str(uuid4()), arjun_sav_ref, output_format="csv")
        conn = database.get_connection()
        try:
            past = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            conn.execute(
                "UPDATE statement_download_tokens SET expires_at = ? WHERE token = ?",
                (past, exp_meta["download_token"]),
            )
            conn.commit()
        finally:
            conn.close()
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: arjun
        self.assertEqual(
            self.client.get(exp_meta["download_path"]).status_code,
            410,
        )


if __name__ == "__main__":
    unittest.main()
