"""Phase 1 tests for Loan Management: opaque references, migration, seed data, isolation, and privacy."""

from datetime import datetime, timedelta, timezone
import os
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth
from backend.main import app
from services import agent_tools, banking_service, database, seed_data
from services.principal import CustomerPrincipal


LOAN_REF_RE = re.compile(r"^VSL-[A-F0-9]{24}$")


def _principal(key: str) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=30))


class TestLoanPhase1(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_loans_phase1.db")
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(seed_data, "DB_PATH", self.db_path, create=True),
        ]
        for p in self.patches:
            p.start()
        seed_data.seed_database(reset=True)
        self.original_overrides = app.dependency_overrides.copy()
        self.current_key = "demo-arjun"
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal(self.current_key)
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def _as_customer(self, customer_key: str) -> None:
        self.current_key = customer_key

    def test_seed_data_consistency_and_idempotency(self):
        arjun = banking_service.get_loan_details("demo-arjun")
        priya = banking_service.get_loan_details("demo-priya")
        rahul = banking_service.get_loan_details("demo-rahul")

        self.assertEqual(len(arjun), 1)
        self.assertEqual(len(priya), 1)
        self.assertEqual(len(rahul), 1)

        self.assertEqual(arjun[0]["loan_type"], "EDUCATION")
        self.assertEqual(arjun[0]["next_emi_date"], "2026-12-05")
        self.assertEqual(arjun[0]["remaining_tenure_months"], 48)
        self.assertAlmostEqual(arjun[0]["monthly_emi"], 10500.93, places=2)

        self.assertEqual(priya[0]["loan_type"], "HOME")
        self.assertEqual(priya[0]["next_emi_date"], "2026-12-10")
        self.assertEqual(priya[0]["remaining_tenure_months"], 197)
        self.assertAlmostEqual(priya[0]["monthly_emi"], 21695.58, places=2)

        self.assertEqual(rahul[0]["loan_type"], "PERSONAL")
        self.assertEqual(rahul[0]["next_emi_date"], "2026-12-15")
        self.assertEqual(rahul[0]["remaining_tenure_months"], 26)
        self.assertAlmostEqual(rahul[0]["monthly_emi"], 6642.86, places=2)

        # Distinct dates and distinct opaque references across customers
        refs = {arjun[0]["loan_ref"], priya[0]["loan_ref"], rahul[0]["loan_ref"]}
        self.assertEqual(len(refs), 3)
        for ref in refs:
            self.assertRegex(ref, LOAN_REF_RE)

        # Repeated non-reset seeding does not duplicate loans or overwrite non-seed loans
        conn = database.get_connection()
        conn.execute(
            """
            INSERT INTO loans (account_id, loan_type, principal_amount, interest_rate, tenure_months, outstanding_amount, status)
            SELECT account_id, 'VEHICLE', 400000, 9.0, 48, 350000, 'ACTIVE'
            FROM accounts WHERE account_number = 'VS10000002'
            """
        )
        conn.commit()
        conn.close()

        seed_data.seed_database(reset=False)
        priya_after = banking_service.get_loan_details("demo-priya")
        self.assertEqual(len(priya_after), 2)
        self.assertEqual({l["loan_type"] for l in priya_after}, {"HOME", "VEHICLE"})

    def test_backward_compatible_migration_on_legacy_database(self):
        legacy_db = os.path.join(self.tmp_dir.name, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute("""
            CREATE TABLE customers (
                customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT,
                phone TEXT,
                monthly_income REAL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE accounts (
                account_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL,
                account_number TEXT NOT NULL,
                account_type TEXT NOT NULL,
                balance REAL DEFAULT 0,
                status TEXT DEFAULT 'ACTIVE'
            )
        """)
        conn.execute("""
            CREATE TABLE cards (
                card_id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                card_type TEXT NOT NULL,
                last_four TEXT NOT NULL,
                status TEXT DEFAULT 'ACTIVE',
                expiry_date TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE loans (
                loan_id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                loan_type TEXT NOT NULL,
                principal_amount REAL NOT NULL,
                interest_rate REAL NOT NULL,
                tenure_months INTEGER NOT NULL,
                outstanding_amount REAL,
                status TEXT DEFAULT 'ACTIVE'
            )
        """)
        conn.execute("INSERT INTO customers (name, email) VALUES ('Legacy User', 'legacy@example.com')")
        conn.execute("INSERT INTO accounts (customer_id, account_number, account_type, balance) VALUES (1, 'VS99999999', 'SAVINGS', 50000)")
        conn.execute("INSERT INTO loans (account_id, loan_type, principal_amount, interest_rate, tenure_months, outstanding_amount, status) VALUES (1, 'HOME', 1000000, 8.0, 120, 900000, 'ACTIVE')")
        conn.commit()
        conn.close()

        with patch.object(database, "DB_PATH", legacy_db):
            database.initialize_database()
            conn2 = database.get_connection()
            refs_first = conn2.execute("SELECT loan_id, loan_ref FROM loan_public_refs").fetchall()
            loan_row = conn2.execute("SELECT principal_amount, outstanding_amount FROM loans WHERE loan_id = 1").fetchone()
            conn2.close()

            self.assertEqual(len(refs_first), 1)
            self.assertRegex(refs_first[0]["loan_ref"], LOAN_REF_RE)
            self.assertEqual(loan_row["principal_amount"], 1000000.0)
            self.assertEqual(loan_row["outstanding_amount"], 900000.0)

            # Repeated initialization preserves the exact same loan_ref
            database.initialize_database()
            conn3 = database.get_connection()
            refs_second = conn3.execute("SELECT loan_id, loan_ref FROM loan_public_refs").fetchall()
            conn3.close()
            self.assertEqual(len(refs_second), 1)
            self.assertEqual(refs_second[0]["loan_ref"], refs_first[0]["loan_ref"])

    def test_api_customer_isolation_opaque_refs_and_404_indistinguishability(self):
        self._as_customer("demo-arjun")
        arjun_resp = self.client.get("/api/v1/me/loans")
        self.assertEqual(arjun_resp.status_code, 200)
        arjun_loans = arjun_resp.json()
        self.assertEqual(len(arjun_loans), 1)
        self.assertEqual(arjun_loans[0]["loan_type"], "EDUCATION")
        self.assertNotIn("loan_id", arjun_loans[0])
        self.assertNotIn("account_id", arjun_loans[0])
        arjun_ref = arjun_loans[0]["loan_ref"]
        self.assertRegex(arjun_ref, LOAN_REF_RE)

        self._as_customer("demo-priya")
        priya_resp = self.client.get("/api/v1/me/loans")
        self.assertEqual(priya_resp.status_code, 200)
        priya_loans = priya_resp.json()
        self.assertEqual(len(priya_loans), 1)
        self.assertEqual(priya_loans[0]["loan_type"], "HOME")
        self.assertNotIn("loan_id", priya_loans[0])
        priya_ref = priya_loans[0]["loan_ref"]
        self.assertNotEqual(priya_ref, arjun_ref)

        # Owner can fetch their own loan by loan_ref
        own_detail = self.client.get(f"/api/v1/me/loans/{priya_ref}")
        self.assertEqual(own_detail.status_code, 200)
        self.assertEqual(own_detail.json()["loan_ref"], priya_ref)
        self.assertNotIn("loan_id", own_detail.json())

        # Foreign loan_ref vs unknown loan_ref vs malformed loan_ref -> indistinguishable 404
        foreign_resp = self.client.get(f"/api/v1/me/loans/{arjun_ref}")
        unknown_resp = self.client.get("/api/v1/me/loans/VSL-000000000000000000000000")
        malformed_resp = self.client.get("/api/v1/me/loans/7")

        self.assertEqual(foreign_resp.status_code, 404)
        self.assertEqual(unknown_resp.status_code, 404)
        self.assertEqual(malformed_resp.status_code, 404)
        self.assertEqual(foreign_resp.json(), unknown_resp.json())
        self.assertEqual(foreign_resp.json(), malformed_resp.json())

    def test_agent_tool_strips_numeric_ids_and_preserves_opaque_ref(self):
        result = agent_tools.execute_tool("get_loan_details", _principal("demo-arjun"), {})
        self.assertEqual(len(result), 1)
        self.assertNotIn("loan_id", result[0])
        self.assertNotIn("account_id", result[0])
        self.assertRegex(result[0]["loan_ref"], LOAN_REF_RE)


if __name__ == "__main__":
    unittest.main()
