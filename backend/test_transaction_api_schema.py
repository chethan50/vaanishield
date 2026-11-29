"""Regression tests for transaction API response schema (`payment_method`) and related contracts.

Strictly offline: uses disposable SQLite databases via tempfile.
Never modifies data/vaanishield.db or makes live external API calls.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import auth, main
from backend.api_models import SelfServiceTransaction
from services import banking_service, database, seed_data
from services.principal import CustomerPrincipal


def _principal(key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=30))


class TransactionApiSchemaRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "tx-schema-test.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        database.initialize_database()
        self.original_overrides = main.app.dependency_overrides.copy()
        self.addCleanup(self._restore_overrides)
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def _restore_overrides(self):
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(self.original_overrides)

    def _seed_mixed_transactions(self):
        """Seed two customers, two accounts for Arjun, all 5 payment methods, and a legacy row without metadata."""
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                ("demo-arjun", "arjun@example.test", "Arjun Sharma", 75000),
            )
            conn.execute(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                ("demo-priya", "priya@example.test", "Priya Nair", 95000),
            )
            arjun_id = conn.execute("SELECT customer_id FROM customers WHERE customer_key='demo-arjun'").fetchone()[0]
            priya_id = conn.execute("SELECT customer_id FROM customers WHERE customer_key='demo-priya'").fetchone()[0]

            acct_sav = conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (?, ?, 'SAVINGS', 150000, 'ACTIVE')",
                (arjun_id, "VS20000001"),
            ).lastrowid
            acct_sal = conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (?, ?, 'SALARY', 50000, 'ACTIVE')",
                (arjun_id, "VS20000002"),
            ).lastrowid
            acct_priya = conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (?, ?, 'SAVINGS', 250000, 'ACTIVE')",
                (priya_id, "VS20000003"),
            ).lastrowid

            # 5 supported payment methods + 1 legacy row (no payment_method metadata) on Arjun's SAVINGS account
            rows = [
                (acct_sav, "DEBIT", 450.0, "Swiggy", "FOOD", "SUCCESS", "REF-UPI-1", "2026-11-27 10:00:00", "Lunch order", "UPI"),
                (acct_sav, "DEBIT", 2500.0, "Amazon India", "SHOPPING", "SUCCESS", "REF-CC-2", "2026-11-26 14:00:00", "Card order", "CREDIT_CARD"),
                (acct_sav, "DEBIT", 1200.0, "DMart", "GROCERIES", "SUCCESS", "REF-DC-3", "2026-11-25 18:00:00", "Groceries", "DEBIT_CARD"),
                (acct_sav, "DEBIT", 12000.0, "House Rent", "TRANSFERS", "SUCCESS", "REF-IMPS-4", "2026-11-24 09:00:00", "Rent IMPS", "IMPS"),
                (acct_sav, "CREDIT", 75000.0, "Salary Credit", "INCOME", "SUCCESS", "REF-NEFT-5", "2026-11-01 09:00:00", "Monthly salary", "NEFT"),
                (acct_sav, "DEBIT", 300.0, "Legacy Corner Store", "OTHER", "SUCCESS", "REF-LEG-6", "2026-10-15 11:00:00", "Legacy row without metadata", None),
                # Second account (SALARY) for account_ref filtering test
                (acct_sal, "DEBIT", 999.0, "Airtel Fiber", "BILLS", "SUCCESS", "REF-SAL-7", "2026-11-26 11:00:00", "Broadband bill", "UPI"),
                # Priya's isolated transaction
                (acct_priya, "DEBIT", 4500.0, "Taj Dining", "FOOD", "SUCCESS", "REF-PRIYA-8", "2026-11-27 12:00:00", "Priya dining", "CREDIT_CARD"),
            ]
            for acct_id, tx_type, amt, merch, cat, status, ref, dt, desc, pm in rows:
                tx_id = conn.execute(
                    """
                    INSERT INTO transactions(account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (acct_id, tx_type, amt, merch, cat, status, ref, dt, desc),
                ).lastrowid
                if pm is not None:
                    conn.execute(
                        """
                        INSERT INTO transaction_payment_metadata(transaction_id, payment_method, is_synthetic, metadata_source)
                        VALUES (?, ?, 1, 'SYNTHETIC_SEED')
                        """,
                        (tx_id, pm),
                    )
            conn.commit()
        finally:
            conn.close()

    def test_my_transactions_all_five_payment_methods_and_legacy_null_serialization(self):
        self._seed_mixed_transactions()
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-arjun")

        resp = self.client.get("/api/v1/me/transactions?limit=25")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body), 7)

        # Verify descending chronological ordering
        dates = [row["transaction_date"] for row in body]
        self.assertEqual(dates, sorted(dates, reverse=True))

        # Verify all 5 supported payment methods are serialized verbatim in JSON
        by_ref = {row["reference_id"]: row for row in body}
        self.assertEqual(by_ref["REF-UPI-1"]["payment_method"], "UPI")
        self.assertEqual(by_ref["REF-CC-2"]["payment_method"], "CREDIT_CARD")
        self.assertEqual(by_ref["REF-DC-3"]["payment_method"], "DEBIT_CARD")
        self.assertEqual(by_ref["REF-IMPS-4"]["payment_method"], "IMPS")
        self.assertEqual(by_ref["REF-NEFT-5"]["payment_method"], "NEFT")

        # Legacy transaction without metadata must serialize safely with payment_method=None (null)
        self.assertIn("payment_method", by_ref["REF-LEG-6"])
        self.assertIsNone(by_ref["REF-LEG-6"]["payment_method"])

        # Customer isolation: Priya's transaction must never appear
        self.assertNotIn("REF-PRIYA-8", by_ref)
        self.assertTrue(all("transaction_id" not in row for row in body))
        self.assertTrue(all(str(row.get("transaction_ref") or "").startswith("TR-") for row in body))

    def test_account_filtering_pagination_and_strict_extra_forbidden_preserved(self):
        self._seed_mixed_transactions()
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-arjun")

        accounts = self.client.get("/api/v1/me/accounts").json()
        sav_ref = next(a["account_ref"] for a in accounts if a["account_type"] == "SAVINGS")
        sal_ref = next(a["account_ref"] for a in accounts if a["account_type"] == "SALARY")

        # Account filtering returns only selected account's rows
        sav_resp = self.client.get(f"/api/v1/me/transactions?limit=25&account_ref={sav_ref}")
        self.assertEqual(sav_resp.status_code, 200)
        self.assertEqual(len(sav_resp.json()), 6)
        self.assertNotIn("REF-SAL-7", {r["reference_id"] for r in sav_resp.json()})

        sal_resp = self.client.get(f"/api/v1/me/transactions?limit=25&account_ref={sal_ref}")
        self.assertEqual(sal_resp.status_code, 200)
        self.assertEqual([r["reference_id"] for r in sal_resp.json()], ["REF-SAL-7"])
        self.assertEqual(sal_resp.json()[0]["payment_method"], "UPI")

        # Pagination limit respected
        paged = self.client.get(f"/api/v1/me/transactions?limit=3&account_ref={sav_ref}")
        self.assertEqual(paged.status_code, 200)
        self.assertEqual([r["reference_id"] for r in paged.json()], ["REF-UPI-1", "REF-CC-2", "REF-DC-3"])

        # Cross-customer account_ref rejected with 404
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-priya")
        priya_accts = self.client.get("/api/v1/me/accounts").json()
        priya_ref = priya_accts[0]["account_ref"]
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-arjun")
        self.assertEqual(self.client.get(f"/api/v1/me/transactions?account_ref={priya_ref}").status_code, 404)

        # Strict extra="forbid" and invalid payment_method rejection remain enforced!
        with self.assertRaises(ValidationError) as ctx:
            SelfServiceTransaction(
                transaction_type="DEBIT",
                amount=100.0,
                status="SUCCESS",
                transaction_date="2026-11-27 10:00:00",
                payment_method="UPI",
                unexpected_extra="forbidden",
            )
        self.assertIn("extra_forbidden", str(ctx.exception))

        with self.assertRaises(ValidationError):
            SelfServiceTransaction(
                transaction_type="DEBIT",
                amount=100.0,
                status="SUCCESS",
                transaction_date="2026-11-27 10:00:00",
                payment_method="CRYPTO_INVALID",
            )

    def test_enriched_full_dataset_and_all_related_transaction_endpoints_return_200(self):
        seed_data.seed_database(reset=True, rich=True)
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal("demo-arjun")

        accounts = self.client.get("/api/v1/me/accounts").json()
        acct_ref = accounts[0]["account_ref"]

        # 1. GET /api/v1/me/transactions?limit=25&account_ref=<ref> (exact failing dashboard endpoint)
        r_tx = self.client.get(f"/api/v1/me/transactions?limit=25&account_ref={acct_ref}")
        self.assertEqual(r_tx.status_code, 200)
        tx_rows = r_tx.json()
        self.assertEqual(len(tx_rows), 25)
        self.assertTrue(any(r.get("payment_method") == "UPI" for r in tx_rows))

        # Verify all 5 methods exist across Arjun's enriched transactions
        r_tx_100 = self.client.get(f"/api/v1/me/transactions?limit=100&account_ref={acct_ref}")
        self.assertEqual(r_tx_100.status_code, 200)
        methods_seen = {r.get("payment_method") for r in r_tx_100.json() if r.get("payment_method")}
        self.assertTrue({"UPI", "IMPS", "NEFT", "DEBIT_CARD", "CREDIT_CARD"}.issubset(methods_seen))

        # 2. GET /api/v1/me/transactions/search
        r_search = self.client.get(f"/api/v1/me/transactions/search?account_ref={acct_ref}&category=GROCERIES")
        self.assertEqual(r_search.status_code, 200)
        self.assertGreater(len(r_search.json()), 0)
        self.assertTrue(all("payment_method" in row for row in r_search.json()))

        # 3. GET /api/v1/me/context
        r_ctx = self.client.get("/api/v1/me/context")
        self.assertEqual(r_ctx.status_code, 200)
        self.assertGreater(len(r_ctx.json()["banking"]["recent_transactions"]), 0)

        # 4. POST /api/v1/me/transactions/intelligence
        r_intel = self.client.post("/api/v1/me/transactions/intelligence", json={"account_ref": acct_ref, "limit": 25})
        self.assertEqual(r_intel.status_code, 200)
        intel_methods = {r.get("payment_method") for r in r_intel.json()["transactions"]}
        self.assertIn("UPI", intel_methods)

        # 5. GET /api/v1/me/payments/transactions?payment_method=UPI
        r_pay = self.client.get("/api/v1/me/payments/transactions?payment_method=UPI&limit=25")
        self.assertEqual(r_pay.status_code, 200)
        self.assertGreater(len(r_pay.json()["transactions"]), 0)

        # 6. Account statement CSV & PDF
        r_csv = self.client.get(f"/api/v1/me/accounts/{acct_ref}/statement?format=csv")
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("payment_method", r_csv.text.splitlines()[0])

        r_pdf = self.client.get(f"/api/v1/me/accounts/{acct_ref}/statement?format=pdf")
        self.assertEqual(r_pdf.status_code, 200)
        self.assertTrue(r_pdf.content.startswith(b"%PDF-1.4"))

        # 7. Transaction detail lookup by opaque public reference
        arjun_id = banking_service.get_customer_profile_by_key("demo-arjun")["customer_id"]
        sample_ref = tx_rows[0]["transaction_ref"]
        detail = banking_service.get_transaction_by_public_reference(arjun_id, sample_ref)
        self.assertIsNotNone(detail)
        self.assertEqual(detail.get("payment_method"), tx_rows[0]["payment_method"])


if __name__ == "__main__":
    unittest.main()
