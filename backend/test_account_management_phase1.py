"""Isolated tests for Account Management Phase 1 (read enhancements)."""

import csv
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pypdf import PdfReader

from backend import auth, main
from services import agent_tools, database
from services.assistant_service import RuleBasedIntentRouter, _required_tools_for_question
from services.principal import CustomerPrincipal


def _principal(customer_key: str) -> CustomerPrincipal:
    return CustomerPrincipal(
        customer_key=customer_key,
        auth_method="demo_cookie",
        session_id=f"sess-{customer_key}",
        issued_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


class AccountManagementPhase1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir = tempfile.TemporaryDirectory()
        cls._db_patch = patch.object(
            database, "DB_PATH", Path(cls._temp_dir.name) / "acct-mgmt-p1.sqlite3"
        )
        cls._db_patch.start()
        database.initialize_database()
        conn = database.get_connection()
        try:

            conn.execute(
                "INSERT INTO customers (customer_id, customer_key, name, email, phone, monthly_income) "
                "VALUES (1, 'demo-arjun', 'Arjun Demo', 'arjun@example.test', '9999990001', 120000)"
            )
            conn.execute(
                "INSERT INTO customers (customer_id, customer_key, name, email, phone, monthly_income) "
                "VALUES (2, 'demo-priya', 'Priya Demo', 'priya@example.test', '9999990002', 85000)"
            )

            # Arjun: 3 accounts (SAVINGS, SALARY, empty CURRENT)
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (10, 1, '1111222233334444', 'SAVINGS', 25000.50, 'ACTIVE', '2025-01-15')"
            )
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (11, 1, '5555666677778888', 'SALARY', 95000.00, 'ACTIVE', '2025-03-10')"
            )
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (12, 1, '9999000011112222', 'CURRENT', 5000.00, 'ACTIVE', '2026-01-01')"
            )
            # Priya: 1 account (SAVINGS)
            conn.execute(
                "INSERT INTO accounts (account_id, customer_id, account_number, account_type, balance, status, opened_at) "
                "VALUES (20, 2, '4444333322221111', 'SAVINGS', 42000.75, 'ACTIVE', '2025-02-20')"
            )

            # Transactions across accounts
            # Account 10 (Arjun SAVINGS)
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (10, 'DEBIT', 1250.75, 'DMart', 'GROCERIES', 'SUCCESS', 'ARJ-SAV-1', '2026-08-10T10:00:00+05:30', 'Groceries')"
            )
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (10, 'DEBIT', 450.25, '=SUM(A1:A2)', 'DINING', 'SUCCESS', 'ARJ-SAV-2', '2026-08-15T18:30:00+00:00', 'Evening snack')"
            )
            # Account 11 (Arjun SALARY)
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (11, 'CREDIT', 95000.00, 'Acme Corp', 'SALARY', 'SUCCESS', 'ARJ-SAL-1', '2026-08-01T09:00:00+05:30', 'Monthly salary')"
            )
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (11, 'DEBIT', 12000.00, 'Landlord', 'RENT', 'FAILED', 'ARJ-SAL-2', '2026-08-05T11:00:00+05:30', 'Failed rent')"
            )
            # Account 20 (Priya SAVINGS)
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                "VALUES (20, 'DEBIT', 3200.00, 'Priya Mart', 'SHOPPING', 'SUCCESS', 'PRI-SAV-1', '2026-08-12T12:00:00+05:30', 'Priya purchase')"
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

    def tearDown(self):
        main.app.dependency_overrides.clear()

    def _get_accounts_for(self, customer_key: str) -> list[dict]:
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal(customer_key)
        resp = self.client.get("/api/v1/me/accounts")
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_single_and_multi_account_details_and_ownership(self):
        priya_accts = self._get_accounts_for("demo-priya")
        self.assertEqual(len(priya_accts), 1)
        priya_ref = priya_accts[0]["account_ref"]

        detail = self.client.get(f"/api/v1/me/accounts/{priya_ref}")
        self.assertEqual(detail.status_code, 200)
        body = detail.json()
        self.assertEqual(body["account_ref"], priya_ref)
        self.assertEqual(body["account_number"], "••••1111")
        self.assertEqual(body["account_type"], "SAVINGS")
        self.assertEqual(body["balance"], 42000.75)
        self.assertEqual(body["status"], "ACTIVE")
        self.assertEqual(body["opened_at"], "2025-02-20")
        self.assertNotIn("account_id", detail.text)
        self.assertNotIn("customer_id", detail.text)
        self.assertNotIn("4444333322221111", detail.text)

        # Arjun (multi-account) cannot access Priya's account_ref
        arjun_accts = self._get_accounts_for("demo-arjun")
        self.assertEqual(len(arjun_accts), 3)
        foreign = self.client.get(f"/api/v1/me/accounts/{priya_ref}")
        self.assertEqual(foreign.status_code, 404)

        # Invalid & nonexistent refs return 404 identically
        self.assertEqual(self.client.get("/api/v1/me/accounts/VSA-INVALID").status_code, 404)
        self.assertEqual(
            self.client.get("/api/v1/me/accounts/VSA-000000000000000000000000").status_code,
            404,
        )

    def test_account_specific_transaction_filtering_and_isolation(self):
        arjun_accts = self._get_accounts_for("demo-arjun")
        by_type = {a["account_type"]: a["account_ref"] for a in arjun_accts}

        # Filter /transactions by SAVINGS
        sav_txs = self.client.get(f"/api/v1/me/transactions?account_ref={by_type['SAVINGS']}")
        self.assertEqual(sav_txs.status_code, 200)
        self.assertEqual({r["reference_id"] for r in sav_txs.json()}, {"ARJ-SAV-1", "ARJ-SAV-2"})

        # Filter /transactions by SALARY
        sal_txs = self.client.get(f"/api/v1/me/transactions?account_ref={by_type['SALARY']}")
        self.assertEqual(sal_txs.status_code, 200)
        self.assertEqual({r["reference_id"] for r in sal_txs.json()}, {"ARJ-SAL-1", "ARJ-SAL-2"})

        # Filter /transactions by empty CURRENT
        cur_txs = self.client.get(f"/api/v1/me/transactions?account_ref={by_type['CURRENT']}")
        self.assertEqual(cur_txs.status_code, 200)
        self.assertEqual(cur_txs.json(), [])

        # Filter /transactions/search by SAVINGS + date range
        search_resp = self.client.get(
            "/api/v1/me/transactions/search",
            params={
                "account_ref": by_type["SAVINGS"],
                "start_date": "2026-08-01",
                "end_date": "2026-08-12",
            },
        )
        self.assertEqual(search_resp.status_code, 200)
        self.assertEqual([r["reference_id"] for r in search_resp.json()], ["ARJ-SAV-1"])

        # Filter /transactions/intelligence by SALARY
        intel_resp = self.client.post(
            "/api/v1/me/transactions/intelligence",
            json={"account_ref": by_type["SALARY"]},
        )
        self.assertEqual(intel_resp.status_code, 200)
        self.assertEqual(intel_resp.json()["summary"]["matching_count"], 2)
        self.assertEqual(intel_resp.json()["summary"]["total_credits"], "95000.00")

        # Foreign account_ref rejected with 404 on all transaction endpoints
        priya_ref = self._get_accounts_for("demo-priya")[0]["account_ref"]
        self._get_accounts_for("demo-arjun")
        self.assertEqual(
            self.client.get(f"/api/v1/me/transactions?account_ref={priya_ref}").status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/me/transactions/search?account_ref={priya_ref}").status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/api/v1/me/transactions/intelligence", json={"account_ref": priya_ref}).status_code,
            404,
        )

    def test_csv_and_pdf_statements_and_empty_and_validation_cases(self):
        arjun_accts = self._get_accounts_for("demo-arjun")
        by_type = {a["account_type"]: a["account_ref"] for a in arjun_accts}
        sav_ref = by_type["SAVINGS"]
        cur_ref = by_type["CURRENT"]

        # 1. CSV statement for SAVINGS (includes IST conversion check: 2026-08-15T18:30Z -> 2026-08-16 IST)
        csv_resp = self.client.get(
            f"/api/v1/me/accounts/{sav_ref}/statement",
            params={"start_date": "2026-08-10", "end_date": "2026-08-16", "format": "csv"},
        )
        self.assertEqual(csv_resp.status_code, 200)
        self.assertTrue(csv_resp.headers["content-type"].startswith("text/csv"))
        self.assertIn("attachment; filename=", csv_resp.headers["content-disposition"])
        rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["reference_id"] for r in rows}, {"ARJ-SAV-1", "ARJ-SAV-2"})
        self.assertEqual(rows[0]["ist_date"], "2026-08-16")
        self.assertEqual(rows[0]["account_number_masked"], "••••4444")
        self.assertEqual(rows[0]["payment_method"], "UNKNOWN")
        # Formula-injection neutralized
        self.assertEqual(rows[0]["merchant"], "'=SUM(A1:A2)")

        # 2. PDF statement for SAVINGS - verify pypdf readability
        pdf_resp = self.client.get(
            f"/api/v1/me/accounts/{sav_ref}/statement",
            params={"start_date": "2026-08-10", "end_date": "2026-08-16", "format": "pdf"},
        )
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp.headers["content-type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))
        reader = PdfReader(io.BytesIO(pdf_resp.content))
        self.assertGreaterEqual(len(reader.pages), 1)
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("VaaniShield Account Statement", extracted)
        self.assertIn(sav_ref, extracted)
        self.assertIn("****4444", extracted)
        self.assertIn("1250.75", extracted)
        self.assertIn("DMart", extracted)
        self.assertIn("UNKNOWN", extracted)

        # 3. Empty statements (CURRENT account with 0 transactions)
        empty_csv = self.client.get(f"/api/v1/me/accounts/{cur_ref}/statement?format=csv")
        self.assertEqual(empty_csv.status_code, 200)
        self.assertEqual(list(csv.DictReader(io.StringIO(empty_csv.text))), [])

        empty_pdf = self.client.get(f"/api/v1/me/accounts/{cur_ref}/statement?format=pdf")
        self.assertEqual(empty_pdf.status_code, 200)
        empty_reader = PdfReader(io.BytesIO(empty_pdf.content))
        empty_text = empty_reader.pages[0].extract_text() or ""
        self.assertIn("No recorded transactions found", empty_text)

        # 4. Invalid date ranges and formats
        self.assertEqual(
            self.client.get(f"/api/v1/me/accounts/{sav_ref}/statement?start_date=2026-08-01").status_code,
            422,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/me/accounts/{sav_ref}/statement?start_date=2026-08-20&end_date=2026-08-01"
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/me/accounts/{sav_ref}/statement?format=xlsx").status_code,
            422,
        )

        # 5. Foreign account statement blocked with 404
        priya_ref = self._get_accounts_for("demo-priya")[0]["account_ref"]
        self._get_accounts_for("demo-arjun")
        self.assertEqual(
            self.client.get(f"/api/v1/me/accounts/{priya_ref}/statement?format=pdf").status_code,
            404,
        )

    def test_unauthenticated_requests_rejected(self):
        main.app.dependency_overrides.clear()
        self.assertEqual(self.client.get("/api/v1/me/accounts/VSA-000000000000000000000000").status_code, 401)
        self.assertEqual(
            self.client.get("/api/v1/me/accounts/VSA-000000000000000000000000/statement").status_code,
            401,
        )
        self.assertEqual(self.client.get("/api/v1/me/transactions?account_ref=VSA-000000000000000000000000").status_code, 401)

    def test_vaani_ai_read_only_account_transaction_routing_and_tools(self):
        router = RuleBasedIntentRouter()
        _, intent1, tool1, args1 = router.route("Show transactions from my savings account.")
        self.assertEqual(intent1, "transaction_history")
        self.assertEqual(tool1, "get_recent_transactions")
        self.assertEqual(args1.get("account_type"), "SAVINGS")

        _, intent2, tool2, args2 = router.route("Show transactions from my salary account.")
        self.assertEqual(intent2, "transaction_history")
        self.assertEqual(tool2, "get_recent_transactions")
        self.assertEqual(args2.get("account_type"), "SALARY")

        _, intent3, tool3, args3 = router.route("What transactions happened in this account last month?")
        self.assertEqual(intent3, "transaction_search")
        self.assertEqual(tool3, "search_transactions")
        self.assertIn("start_date", args3)
        self.assertIn("end_date", args3)

        self.assertIn("get_recent_transactions", _required_tools_for_question("Show transactions from my savings account."))
        self.assertNotIn("search_transactions", _required_tools_for_question("Show transactions from my savings account."))

        # Execute tool with account_type and account_ref scoped to Arjun
        arjun = _principal("demo-arjun")
        sav_rows = agent_tools.execute_tool("get_recent_transactions", arjun, {"account_type": "SAVINGS"})
        self.assertEqual({r["merchant"] for r in sav_rows}, {"DMart", "=SUM(A1:A2)"})

        priya_ref = self._get_accounts_for("demo-priya")[0]["account_ref"]
        with self.assertRaises(ValueError):
            agent_tools.execute_tool("get_recent_transactions", arjun, {"account_ref": priya_ref})

    def test_multipage_pdf_statement_pagination(self):
        # Insert 45 synthetic transactions on Arjun's SALARY account for multi-page PDF check
        conn = database.get_connection()
        try:
            for i in range(1, 46):
                conn.execute(
                    "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) "
                    "VALUES (11, 'DEBIT', 100.00, ?, 'SHOPPING', 'SUCCESS', ?, '2026-07-10T10:00:00+05:30', 'Bulk test')",
                    (f"Vendor {i}", f"ARJ-BULK-{i}"),
                )
            conn.commit()
        finally:
            conn.close()

        sal_ref = {a["account_type"]: a["account_ref"] for a in self._get_accounts_for("demo-arjun")}["SALARY"]
        pdf_resp = self.client.get(
            f"/api/v1/me/accounts/{sal_ref}/statement",
            params={"start_date": "2026-07-01", "end_date": "2026-07-31", "format": "pdf"},
        )
        self.assertEqual(pdf_resp.status_code, 200)
        reader = PdfReader(io.BytesIO(pdf_resp.content))
        self.assertEqual(len(reader.pages), 2)
        p1_text = reader.pages[0].extract_text() or ""
        p2_text = reader.pages[1].extract_text() or ""
        self.assertIn("Page 1 of 2", p1_text)
        self.assertIn("Page 2 of 2", p2_text)


if __name__ == "__main__":
    unittest.main()
