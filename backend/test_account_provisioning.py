"""Isolated lifecycle, transaction, concurrency and real-cookie security tests."""

import contextlib
from concurrent.futures import ThreadPoolExecutor
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend import auth, main
from backend.test_account_opening import make_principal, make_turn_request, VALID_PDF
from backend.kyc_test_fixtures import document_bytes
from services import account_application_service as applications, database
from services.account_application_assistant import run_account_application_turn
from services.agent_tools import execute_tool
from services.rate_limiter import reset_rate_limits


CONFIRMATION = {"confirmed": True, "confirmation_method": "button"}


class ProvisioningFixture:
    """Shared fixture with only temporary data and password-authenticated clients."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        for patcher in (
            patch.object(database, "DB_PATH", self.base / "provisioning.sqlite3"),
            patch.object(applications, "DOCUMENT_ROOT", self.base / "documents"),
            patch.dict(os.environ, {
                "VAANISHIELD_DEMO_SESSION_SECRET": "provisioning-test-secret-at-least-32-bytes",
                "VAANISHIELD_DEMO_COOKIE_SECURE": "false",
            }),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        reset_rate_limits()
        self.addCleanup(reset_rate_limits)
        with contextlib.redirect_stdout(io.StringIO()):
            database.initialize_database()
        self.password = "ProvisioningFixture$Only#901"
        with contextlib.closing(database.get_connection()) as conn:
            conn.executemany(
                "INSERT INTO customers (customer_key, name, email, phone, password_hash) VALUES (?, ?, ?, ?, ?)",
                [(f"demo-{name}", name.title(), f"{name}@example.com", "9876543210", database.hash_password(self.password))
                 for name in ("arjun", "priya")],
            )
            conn.execute("INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (1, 'VS10000001', 'SAVINGS', 700.75, 'ACTIVE')")
            conn.commit()
            self.original_account = dict(conn.execute("SELECT * FROM accounts").fetchone())
        self.arjun = make_principal("demo-arjun")
        self.priya = make_principal("demo-priya")
        overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        self.addCleanup(main.app.dependency_overrides.update, overrides)
        self.addCleanup(main.app.dependency_overrides.clear)
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def login(self, name="arjun", client=None):
        client = client or self.client
        response = client.post("/api/v1/auth/demo/login", json={"email": f"{name}@example.com", "password": self.password})
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def submitted(self, principal=None, account_type="SAVINGS", *, submit=True):
        principal = principal or self.arjun
        ref = applications.start_application(principal, account_type)["application_ref"]
        applications.update_application(principal, ref, {
            "date_of_birth": "1996-05-14", "phone": "9876543210",
            "address_line": "42 Synthetic Road", "city": "Bengaluru",
            "state": "Karnataka", "postal_code": "560038",
            "employment_category": "BUSINESS_OWNER" if account_type == "CURRENT" else "SALARIED",
        })
        for document in applications.required_documents(account_type):
            applications.store_document(principal, ref, document, document_bytes(principal, ref, document), "application/pdf")
        digest = applications.prepare_submission(principal, ref)["review_digest"]
        if submit:
            applications.submit_application(principal, ref, review_digest=digest, **CONFIRMATION)
        return ref, digest

    def approve(self, ref):
        return applications.approve_application(self.arjun, ref, **CONFIRMATION)

    def provision(self, ref):
        return applications.provision_account(self.arjun, ref, **CONFIRMATION)

    def rows(self, sql, parameters=()):
        with contextlib.closing(database.get_connection()) as conn:
            return [dict(row) for row in conn.execute(sql, parameters)]

    def execute_sql(self, sql):
        with contextlib.closing(database.get_connection()) as conn:
            conn.executescript(sql)
            conn.commit()


class AccountProvisioningTests(ProvisioningFixture, unittest.TestCase):
    def test_full_password_authenticated_api_workflow_and_account_listing(self):
        self.login()
        start = self.client.post("/api/v1/me/account-applications", json={"account_type": "SAVINGS"})
        self.assertEqual(start.status_code, 201)
        ref = start.json()["application_ref"]
        path = f"/api/v1/me/account-applications/{ref}"
        self.assertEqual(self.client.patch(path, json={
            "date_of_birth": "1996-05-14", "phone": "9876543210", "address_line": "42 Synthetic Road",
            "city": "Bengaluru", "state": "Karnataka", "postal_code": "560038",
        }).status_code, 200)
        for document in applications.required_documents("SAVINGS"):
            self.assertEqual(self.client.post(path + f"/documents/{document}", files={"file": ("demo.pdf", document_bytes(self.arjun, ref, document), "application/pdf")}).status_code, 200)
        review = self.client.post(path + "/prepare-review").json()
        submitted = self.client.post(path + "/submit", json={**CONFIRMATION, "review_digest": review["review_digest"]})
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.json()["status"], "SUBMITTED")
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        approved = self.client.post(path + "/approve", json=CONFIRMATION)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["status"], "APPROVED")
        self.assertIsNone(approved.json()["account"])
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        provisioned = self.client.post(path + "/provision", json=CONFIRMATION)
        self.assertEqual(provisioned.status_code, 200, provisioned.text)
        payload = provisioned.json()
        self.assertEqual(payload["status"], "PROVISIONED")
        self.assertEqual(payload["account"]["balance"], 0)
        account = self.rows("SELECT * FROM accounts WHERE source_application_id IS NOT NULL")[0]
        self.assertEqual(account["customer_id"], 1)
        self.assertRegex(account["account_number"], r"^VS\d{16}$")
        self.assertEqual(account["account_type"], "SAVINGS")
        self.assertEqual(account["status"], "ACTIVE")
        self.assertTrue(account["opened_at"])
        self.assertNotIn(account["account_number"], provisioned.text)
        self.assertEqual(self.rows("SELECT * FROM accounts WHERE account_id = 1")[0], self.original_account)
        self.assertEqual(self.rows("SELECT * FROM transactions"), [])
        listing = self.client.get("/api/v1/me/accounts").json()
        self.assertEqual(len(listing), 2)
        new_account = next(item for item in listing if item.get("source_application_ref") == ref)
        self.assertEqual(new_account, payload["account"])
        self.assertEqual(self.client.get("/api/v1/me/balance").json()["total_balance"], 700.75)
        status = self.client.get("/api/v1/me/account-applications/status", params={"application_ref": ref}).json()
        self.assertEqual(status["status"], "PROVISIONED")
        self.assertEqual(status["account"], payload["account"])
        self.assertEqual({event["event_type"] for event in status["events"]} & {"APPROVED", "PROVISIONED"}, {"APPROVED", "PROVISIONED"})
        actions = {r["action"] for r in self.rows("SELECT action FROM audit_logs")}
        self.assertTrue({"ACCOUNT_APPLICATION_APPROVED", "ACCOUNT_APPLICATION_PROVISIONED"} <= actions)

    def test_supported_account_types_preserved(self):
        for account_type in ("SAVINGS", "SALARY", "CURRENT"):
            ref, _ = self.submitted(account_type=account_type)
            self.approve(ref)
            self.assertEqual(self.provision(ref)["account"]["account_type"], account_type)

    def test_repeated_submission_approval_and_provisioning_are_idempotent(self):
        ref, digest = self.submitted()
        self.approve(ref)
        self.approve(ref)
        first = self.provision(ref)
        self.assertEqual(self.provision(ref)["account"], first["account"])
        self.assertEqual(self.approve(ref)["status"], "PROVISIONED")
        repeated = applications.submit_application(self.arjun, ref, review_digest=digest, **CONFIRMATION)
        self.assertTrue(repeated["already_submitted"])
        self.assertEqual(repeated["status"], "PROVISIONED")
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 2)
        for event in ("APPROVED", "PROVISIONED", "SUBMITTED"):
            self.assertEqual(len(self.rows("SELECT * FROM account_application_events WHERE event_type = ?", (event,))), 1)

    def test_concurrent_provisioning_creates_one_account(self):
        ref, _ = self.submitted()
        self.approve(ref)
        barrier = threading.Barrier(6)
        def run(_):
            barrier.wait(timeout=10)
            return self.provision(ref)["account"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            accounts = list(pool.map(run, range(6)))
        self.assertTrue(all(account == accounts[0] for account in accounts))
        self.assertEqual(len(self.rows("SELECT * FROM accounts WHERE source_application_id IS NOT NULL")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_events WHERE event_type = 'PROVISIONED'")), 1)

    def test_concurrent_approval_records_one_decision(self):
        ref, _ = self.submitted()
        barrier = threading.Barrier(4)
        def run(_):
            barrier.wait(timeout=10)
            return self.approve(ref)["status"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(run, range(4))), ["APPROVED"] * 4)
        self.assertEqual(len(self.rows("SELECT * FROM account_application_approvals")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

    def test_database_unique_constraint_prevents_second_account_for_application(self):
        ref, _ = self.submitted()
        self.approve(ref)
        self.provision(ref)
        with contextlib.closing(database.get_connection()) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO accounts (customer_id, account_number, account_type, source_application_id) SELECT customer_id, 'VS9999999999999999', account_type, source_application_id FROM accounts WHERE source_application_id IS NOT NULL")
            conn.rollback()

    def test_identifier_collision_retries_without_changing_existing_account(self):
        ref, _ = self.submitted()
        self.approve(ref)
        self.execute_sql("INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (2, 'VS0000000000000001', 'SAVINGS', 0, 'ACTIVE');")
        with patch.object(applications, "uuid4", side_effect=[Mock(int=1), Mock(int=2)]):
            self.provision(ref)
        self.assertEqual(self.rows("SELECT account_number FROM accounts WHERE source_application_id IS NOT NULL")[0]["account_number"], "VS0000000000000002")

    def test_provision_event_failure_rolls_back_account_and_allows_retry(self):
        ref, _ = self.submitted()
        self.approve(ref)
        self.execute_sql("CREATE TRIGGER fail_provision_event BEFORE INSERT ON account_application_events WHEN NEW.event_type = 'PROVISIONED' BEGIN SELECT RAISE(ABORT, 'test event failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            self.provision(ref)
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)
        self.assertEqual(applications.get_application_status(self.arjun, ref)["status"], "APPROVED")
        self.assertEqual(self.rows("SELECT * FROM audit_logs WHERE action = 'ACCOUNT_APPLICATION_PROVISIONED'"), [])
        self.execute_sql("DROP TRIGGER fail_provision_event;")
        self.assertEqual(self.provision(ref)["status"], "PROVISIONED")

    def test_account_insert_failure_has_no_success_state(self):
        self.login()
        ref, _ = self.submitted()
        self.approve(ref)
        self.execute_sql("CREATE TRIGGER fail_account BEFORE INSERT ON accounts BEGIN SELECT RAISE(ABORT, 'test database failure'); END;")
        response = self.client.post(f"/api/v1/me/account-applications/{ref}/provision", json=CONFIRMATION)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("test database failure", response.text)
        self.assertEqual(applications.get_application_status(self.arjun, ref)["status"], "APPROVED")
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

    def test_approval_audit_failure_rolls_back_decision(self):
        ref, _ = self.submitted()
        self.execute_sql("CREATE TRIGGER fail_approval_audit BEFORE INSERT ON audit_logs WHEN NEW.action = 'ACCOUNT_APPLICATION_APPROVED' BEGIN SELECT RAISE(ABORT, 'test audit failure'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            self.approve(ref)
        self.assertEqual(self.rows("SELECT * FROM account_application_approvals"), [])
        self.assertEqual(applications.get_application_status(self.arjun, ref)["status"], "SUBMITTED")

    def test_unauthenticated_and_revoked_session_requests_rejected(self):
        ref, _ = self.submitted()
        path = f"/api/v1/me/account-applications/{ref}"
        for action in ("approve", "provision"):
            self.assertEqual(self.client.post(path + "/" + action, json=CONFIRMATION).status_code, 401)
        self.login()
        cookie = self.client.cookies.get(auth.SESSION_COOKIE_NAME)
        self.assertEqual(self.client.delete("/api/v1/auth/demo/session").status_code, 200)
        self.client.cookies.set(auth.SESSION_COOKIE_NAME, cookie, path=auth.SESSION_COOKIE_PATH, domain="testserver.local")
        for action in ("approve", "provision"):
            self.assertEqual(self.client.post(path + "/" + action, json=CONFIRMATION).status_code, 401)

    def test_cross_customer_access_transitions_and_account_listing_denied(self):
        ref, digest = self.submitted()
        self.approve(ref)
        self.provision(ref)
        self.login("priya")
        path = f"/api/v1/me/account-applications/{ref}"
        self.assertEqual(self.client.get(path).status_code, 404)
        for action in ("approve", "provision", "prepare-review", "return-to-draft"):
            self.assertEqual(self.client.post(path + "/" + action, json=CONFIRMATION if action in ("approve", "provision") else None).status_code, 404)
        self.assertEqual(self.client.post(path + "/submit", json={**CONFIRMATION, "review_digest": digest}).status_code, 404)
        self.assertEqual(self.client.patch(path, json={"city": "Chennai"}).status_code, 404)
        self.assertFalse(self.client.get("/api/v1/me/account-applications/status", params={"application_ref": ref}).json()["found"])
        self.assertEqual(self.client.get("/api/v1/me/account-applications").json()["items"], [])
        self.assertEqual(self.client.get("/api/v1/me/accounts?customer_key=demo-arjun").json(), [])

    def test_invalid_missing_references_and_invalid_states(self):
        self.login()
        draft = applications.start_application(self.arjun, "SAVINGS")["application_ref"]
        for action in ("approve", "provision"):
            path = "/api/v1/me/account-applications/"
            self.assertEqual(self.client.post(path + "invalid/" + action, json=CONFIRMATION).status_code, 422)
            self.assertEqual(self.client.post(path + "VSA-0000000000000000/" + action, json=CONFIRMATION).status_code, 404)
            self.assertEqual(self.client.post(path + draft + "/" + action, json=CONFIRMATION).status_code, 409)
        ref, _ = self.submitted()
        with self.assertRaises(applications.ApplicationConflict):
            self.provision(ref)

    def test_confirmation_and_identity_fields_cannot_be_forged(self):
        self.login()
        ref, _ = self.submitted()
        for action in ("approve", "provision"):
            path = f"/api/v1/me/account-applications/{ref}/{action}"
            for extra in ({"customer_id": 2}, {"customer_key": "demo-priya"}, {"balance": 1000}, {"decision": "APPROVED"}):
                self.assertEqual(self.client.post(path, json={**CONFIRMATION, **extra}).status_code, 422)
            self.assertEqual(self.client.post(path, json={**CONFIRMATION, "confirmed": False}).status_code, 409)
            self.assertEqual(self.client.post(path, json={**CONFIRMATION, "confirmed": 1}).status_code, 422)
            self.assertEqual(self.client.post(path, json={**CONFIRMATION, "confirmation_method": "voice"}).status_code, 422)

    def test_approval_and_provisioning_recheck_document_availability(self):
        ref, _ = self.submitted()
        document = next(applications.DOCUMENT_ROOT.iterdir())
        content = document.read_bytes()
        document.unlink()
        with self.assertRaises(applications.ApplicationValidationError):
            self.approve(ref)
        document.write_bytes(content)
        self.approve(ref)
        document.unlink()
        with self.assertRaises(applications.ApplicationValidationError):
            self.provision(ref)
        self.assertEqual(len(self.rows("SELECT * FROM accounts")), 1)

    def test_post_submission_stages_stay_immutable(self):
        ref, _ = self.submitted()
        for _ in range(2):
            self.approve(ref)
            for mutation in (
                lambda: applications.update_application(self.arjun, ref, {"city": "Chennai"}),
                lambda: applications.return_to_draft(self.arjun, ref),
                lambda: applications.prepare_submission(self.arjun, ref),
                lambda: applications.delete_document(self.arjun, ref, "PAN_DEMO"),
                lambda: applications.store_document(self.arjun, ref, "PAN_DEMO", VALID_PDF, "application/pdf"),
            ):
                with self.assertRaises(applications.ApplicationConflict):
                    mutation()
            self.provision(ref)

    def test_assistant_reports_only_backend_confirmed_stage_in_each_language(self):
        ref, _ = self.submitted()
        for expected, transition in (("SUBMITTED", None), ("APPROVED", self.approve), ("PROVISIONED", self.provision)):
            if transition:
                transition(ref)
            for language in ("en-IN", "hi-IN", "kn-IN"):
                answer, tools = run_account_application_turn(self.arjun, f"What is the status of application {ref}?", language, execute_tool)
                self.assertTrue(answer)
                self.assertEqual(tools[-1].data["result"]["status"], expected)
                if language == "en-IN":
                    self.assertIn({"SUBMITTED": "pending synthetic approval", "APPROVED": "No account has been opened", "PROVISIONED": "backend confirms"}[expected], answer)

    def test_assistant_orchestrator_uses_verified_status_without_llm_claims(self):
        from services.assistant_service import AssistantOrchestrator
        from services.llm_adapters import MockLLMProvider
        agent = AssistantOrchestrator(llm_provider=MockLLMProvider([]), transcriber=Mock(), synthesizer=Mock())
        ref, _ = self.submitted()
        self.approve(ref)
        approved = agent.process_turn(self.arjun, make_turn_request(f"What is the status of application {ref}?", response_language="en-IN"))
        self.assertIn("No account has been opened", approved.assistant_text)
        self.provision(ref)
        opened = agent.process_turn(self.arjun, make_turn_request(f"What is the status of application {ref}?", conversation_id=approved.conversation_id, response_language="en-IN"))
        self.assertIn("backend confirms", opened.assistant_text)

    def test_additive_schema_migration_preserves_legacy_records_and_constraints(self):
        with contextlib.closing(sqlite3.connect(self.base / "legacy.sqlite3")) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript("""
                CREATE TABLE customers (customer_id INTEGER PRIMARY KEY);
                INSERT INTO customers VALUES (1);
                CREATE TABLE account_applications (application_id INTEGER PRIMARY KEY, status TEXT CHECK(status IN ('DRAFT','PENDING_CONFIRMATION','SUBMITTED')));
                INSERT INTO account_applications VALUES (1, 'SUBMITTED');
                CREATE TABLE accounts (account_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id), account_number TEXT UNIQUE NOT NULL, account_type TEXT, balance REAL, status TEXT);
                INSERT INTO accounts VALUES (1, 1, 'VS10000001', 'SAVINGS', 123.45, 'ACTIVE');
            """)
            original = conn.execute("SELECT * FROM accounts").fetchone()
            for _ in range(2):
                database.ensure_account_provisioning_schema(conn)
                conn.commit()
            self.assertEqual(conn.execute("SELECT account_id,customer_id,account_number,account_type,balance,status FROM accounts").fetchone(), original)
            self.assertEqual(conn.execute("SELECT opened_at,source_application_id FROM accounts").fetchone(), (None, None))
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("SELECT status FROM account_applications").fetchone()[0], "SUBMITTED")


if __name__ == "__main__":
    unittest.main()
