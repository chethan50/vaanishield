"""Give Chethan's demo account (customer key demo-arjun) realistic activity for the current calendar month.

The Overview's "this month" figures use the latest month that has transactions.
The seeded dataset ends in November 2026 and deliberately packs November with
every scam-scenario purchase, so once the calendar moves on, "Saved this month"
shows a large negative rate. This script adds an ordinary month-to-date
(salary credit plus everyday payments, only on days that have already passed)
so the current month reads like a normal month and November becomes "last month".

It is idempotent: rows use deterministic VS-LIVE-ARJUN-<yyyymm>-NN references and
are skipped when they already exist. The account balance moves by exactly the
net amount of the rows inserted.

Usage:
    .venv\\Scripts\\python.exe -m scripts.add_current_month_activity [--db PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "vaanishield.db"
CUSTOMER_KEY = "demo-arjun"

# (day of month, time, type, amount, merchant, category, payment method)
MONTH_TEMPLATE = [
    (1, "09:00:00", "CREDIT", "75000.00", "Salary Credit", "INCOME", "NEFT"),
    (1, "10:15:00", "DEBIT", "12000.00", "House Rent Transfer", "TRANSFERS", "IMPS"),
    (2, "18:42:00", "DEBIT", "1840.00", "DMart", "GROCERIES", "DEBIT_CARD"),
    (2, "20:31:00", "DEBIT", "386.00", "Swiggy", "FOOD", "UPI"),
    (3, "11:05:00", "DEBIT", "1620.00", "BESCOM Power", "UTILITIES", "UPI"),
    (3, "19:12:00", "DEBIT", "248.00", "Uber India", "TRAVEL", "UPI"),
    (4, "10:20:00", "DEBIT", "1199.00", "Airtel Fiber", "BILLS", "UPI"),
    (4, "17:48:00", "DEBIT", "560.00", "Apollo Pharmacy", "HEALTHCARE", "DEBIT_CARD"),
    (5, "09:36:00", "DEBIT", "1275.00", "BigBasket", "GROCERIES", "UPI"),
    (5, "16:10:00", "DEBIT", "320.00", "Third Wave Coffee", "FOOD", "UPI"),
    (8, "19:25:00", "DEBIT", "649.00", "Netflix India", "ENTERTAINMENT", "CREDIT_CARD"),
    (10, "12:40:00", "DEBIT", "2350.00", "Amazon India", "SHOPPING", "CREDIT_CARD"),
    (12, "18:05:00", "DEBIT", "1480.00", "Reliance Fresh", "GROCERIES", "DEBIT_CARD"),
    (15, "08:50:00", "DEBIT", "7500.00", "Savings Sweep", "TRANSFERS", "NEFT"),
    (18, "20:15:00", "DEBIT", "690.00", "Zomato", "FOOD", "UPI"),
    (21, "13:30:00", "DEBIT", "1200.00", "CultFit Membership", "OTHER", "DEBIT_CARD"),
    (24, "19:55:00", "DEBIT", "980.00", "BookMyShow", "ENTERTAINMENT", "CREDIT_CARD"),
    (27, "11:45:00", "DEBIT", "2150.00", "DMart", "GROCERIES", "DEBIT_CARD"),
    # Append new rows only: a row's reference number is its position in this list.
    (2, "21:10:00", "DEBIT", "1899.00", "Myntra", "SHOPPING", "CREDIT_CARD"),
    (4, "20:30:00", "DEBIT", "700.00", "BookMyShow", "ENTERTAINMENT", "CREDIT_CARD"),
]


def _public_ref(reference_id: str) -> str:
    # Same scheme as services.seed_data._deterministic_tx_ref.
    digest = hashlib.sha256(f"vaanishield-tx-ref:{reference_id}".encode("utf-8")).hexdigest().upper()
    return f"TR-{digest[:48]}"


def add_activity(db_path: Path, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        account = conn.execute(
            """
            SELECT a.account_id, a.balance
            FROM accounts a JOIN customers c ON c.customer_id = a.customer_id
            WHERE c.customer_key = ? AND a.account_number = 'VS10000001'
            """,
            (CUSTOMER_KEY,),
        ).fetchone()
        if account is None:
            raise SystemExit(f"Chethan's primary account was not found in {db_path}")
        account_id = int(account["account_id"])

        inserted, net = 0, Decimal("0")
        with conn:
            for idx, (day, clock, tx_type, amount, merchant, category, method) in enumerate(MONTH_TEMPLATE, 1):
                when = f"{now:%Y-%m}-{day:02d} {clock}"
                if when > now.strftime("%Y-%m-%d %H:%M:%S"):
                    continue
                ref = f"VS-LIVE-ARJUN-{now:%Y%m}-{idx:02d}"
                if conn.execute("SELECT 1 FROM transactions WHERE reference_id = ?", (ref,)).fetchone():
                    continue
                description = (
                    "Monthly salary credit" if category == "INCOME" else f"{category.title()} payment at {merchant}"
                )
                cur = conn.execute(
                    """
                    INSERT INTO transactions (
                        account_id, transaction_type, amount, merchant, category,
                        status, reference_id, transaction_date, description
                    ) VALUES (?, ?, ?, ?, ?, 'SUCCESS', ?, ?, ?)
                    """,
                    (account_id, tx_type, float(amount), merchant, category, ref, when, description),
                )
                tx_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT OR IGNORE INTO transaction_public_refs (transaction_ref, transaction_id, created_at) "
                    "VALUES (?, ?, datetime('now'))",
                    (_public_ref(ref), tx_id),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO transaction_payment_metadata (
                        transaction_id, payment_method, is_synthetic, synthetic_scenario,
                        synthetic_network_ref, synthetic_beneficiary, metadata_source
                    ) VALUES (?, ?, 1, NULL, ?, ?, 'SYNTHETIC_SEED')
                    """,
                    (tx_id, method, f"NET-{ref}", merchant),
                )
                net += Decimal(amount) if tx_type == "CREDIT" else -Decimal(amount)
                inserted += 1

            if inserted:
                conn.execute(
                    "UPDATE accounts SET balance = ROUND(balance + ?, 2), state_version = state_version + 1 "
                    "WHERE account_id = ?",
                    (float(net), account_id),
                )
        balance = conn.execute("SELECT balance FROM accounts WHERE account_id = ?", (account_id,)).fetchone()[0]
        return {"db": str(db_path), "inserted": inserted, "net_change": float(net), "balance": float(balance)}
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database to update")
    args = parser.parse_args()
    print(add_activity(args.db))


if __name__ == "__main__":
    main()
