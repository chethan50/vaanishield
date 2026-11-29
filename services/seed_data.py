
import argparse
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import random
import secrets

from services.database import (
    DEMO_CUSTOMER_KEYS,
    get_configured_demo_password_hash,
    get_connection,
    initialize_database,
)


# Reproducible synthetic data
RANDOM_SEED = 42
RICH_DATASET_SEED = 20261127

# Baseline synthetic history (preserved for backward compatibility): August 1 to October 31, 2026
START_DATE = date(2026, 8, 1)
END_DATE = date(2026, 10, 31)

# Rich synthetic history window: August 1 to November 27, 2026 (Asia/Kolkata banking demo)
RICH_START_DATE = date(2026, 8, 1)
RICH_END_DATE = date(2026, 11, 27)
QUANT_2 = Decimal("0.01")


CUSTOMERS = [
    {
        "name": "Arjun Sharma",
        "email": "arjun@example.com",
        "phone": "9000000001",
        "income": 75000,
        "opening_balance": 100000,
        "account_number": "VS10000001",
    },
    {
        "name": "Priya Nair",
        "email": "priya@example.com",
        "phone": "9000000002",
        "income": 95000,
        "opening_balance": 180000,
        "account_number": "VS10000002",
    },
    {
        "name": "Rahul Verma",
        "email": "rahul@example.com",
        "phone": "9000000003",
        "income": 55000,
        "opening_balance": 50000,
        "account_number": "VS10000003",
    },
]

CUSTOMER_OPENING_BALANCES = {
    "demo-arjun": Decimal("100000.00"),
    "demo-priya": Decimal("180000.00"),
    "demo-rahul": Decimal("50000.00"),
}


MERCHANTS = [
    ("Swiggy", "FOOD", 250, 900),
    ("Zomato", "FOOD", 200, 800),
    ("Amazon", "SHOPPING", 500, 5000),
    ("Flipkart", "SHOPPING", 400, 4500),
    ("Uber", "TRANSPORT", 100, 700),
    ("Ola", "TRANSPORT", 100, 600),
    ("Netflix", "SUBSCRIPTION", 649, 649),
    ("Spotify", "SUBSCRIPTION", 119, 119),
    ("BigBasket", "GROCERIES", 500, 2500),
    ("DMart", "GROCERIES", 700, 3000),
    ("Electricity Board", "UTILITIES", 800, 2500),
    ("Mobile Recharge", "UTILITIES", 299, 999),
    ("Apollo Pharmacy", "HEALTH", 200, 1500),
    ("Hospital", "HEALTH", 500, 4000),
    ("Petrol Pump", "FUEL", 500, 2500),
]

# Deterministic default payment-method mapping for baseline rows missing metadata
_BASELINE_PAYMENT_METHODS = {
    "Salary Credit": "NEFT",
    "Swiggy": "UPI",
    "Zomato": "UPI",
    "Amazon": "CREDIT_CARD",
    "Flipkart": "CREDIT_CARD",
    "Uber": "UPI",
    "Ola": "UPI",
    "Netflix": "CREDIT_CARD",
    "Spotify": "UPI",
    "BigBasket": "DEBIT_CARD",
    "DMart": "DEBIT_CARD",
    "Electricity Board": "UPI",
    "Mobile Recharge": "UPI",
    "Apollo Pharmacy": "DEBIT_CARD",
    "Hospital": "IMPS",
    "Petrol Pump": "DEBIT_CARD",
}

# Customer-specific merchant profiles for realistic behavioral differentiation
_RICH_PROFILES = {
    "demo-arjun": {
        "target_extra_count": 115,
        "monthly_salary": Decimal("75000.00"),
        "merchants": [
            ("DMart", "GROCERIES", "DEBIT_CARD", 650, 2600, 12),
            ("BigBasket", "GROCERIES", "UPI", 500, 2200, 11),
            ("Reliance Fresh", "GROCERIES", "DEBIT_CARD", 400, 1800, 7),
            ("Swiggy", "FOOD", "UPI", 220, 780, 12),
            ("Zomato", "FOOD", "UPI", 200, 720, 10),
            ("Third Wave Coffee", "FOOD", "UPI", 180, 480, 6),
            ("BESCOM Power", "UTILITIES", "UPI", 1200, 2400, 4),
            ("Airtel Fiber", "BILLS", "UPI", 999, 1499, 5),
            ("Jio Postpaid", "BILLS", "UPI", 499, 799, 5),
            ("Amazon India", "SHOPPING", "CREDIT_CARD", 650, 4200, 9),
            ("Flipkart", "SHOPPING", "CREDIT_CARD", 550, 3800, 7),
            ("Myntra", "SHOPPING", "CREDIT_CARD", 800, 3200, 5),
            ("Uber India", "TRAVEL", "UPI", 140, 680, 9),
            ("Ola Cabs", "TRAVEL", "UPI", 120, 560, 6),
            ("RedBus", "TRAVEL", "DEBIT_CARD", 650, 1800, 3),
            ("Apollo Pharmacy", "HEALTHCARE", "DEBIT_CARD", 240, 1450, 7),
            ("1mg Labs", "HEALTHCARE", "UPI", 450, 1900, 4),
            ("BookMyShow", "ENTERTAINMENT", "CREDIT_CARD", 350, 1200, 6),
            ("Netflix India", "ENTERTAINMENT", "CREDIT_CARD", 649, 649, 4),
            ("Rohan Deshmukh", "TRANSFERS", "UPI", 500, 3500, 8),
            ("House Rent Transfer", "TRANSFERS", "IMPS", 12000, 12000, 4),
            ("Savings Sweep", "TRANSFERS", "NEFT", 5000, 10000, 3),
            ("CultFit Membership", "OTHER", "DEBIT_CARD", 1200, 1800, 4),
            ("UrbanClap Home", "OTHER", "UPI", 450, 1400, 5),
        ],
    },
    "demo-priya": {
        "target_extra_count": 62,
        "monthly_salary": Decimal("95000.00"),
        "merchants": [
            ("Nature's Basket", "GROCERIES", "CREDIT_CARD", 1100, 3800, 10),
            ("BigBasket", "GROCERIES", "UPI", 900, 3200, 8),
            ("Starbucks India", "FOOD", "CREDIT_CARD", 350, 1100, 9),
            ("Taj Dining", "FOOD", "CREDIT_CARD", 1500, 4500, 6),
            ("MakeMyTrip", "TRAVEL", "CREDIT_CARD", 3500, 14000, 8),
            ("Air India", "TRAVEL", "CREDIT_CARD", 4500, 16500, 5),
            ("Nykaa Luxe", "SHOPPING", "CREDIT_CARD", 1200, 6000, 9),
            ("Tata Cliq", "SHOPPING", "DEBIT_CARD", 1500, 5500, 6),
            ("Manipal Diagnostics", "HEALTHCARE", "DEBIT_CARD", 1200, 4800, 6),
            ("BESCOM Power", "UTILITIES", "UPI", 1800, 3200, 4),
            ("ACT Fibernet", "BILLS", "UPI", 1499, 1499, 4),
            ("PVR IMAX", "ENTERTAINMENT", "CREDIT_CARD", 600, 1800, 6),
            ("SIP Portfolio Transfer", "TRANSFERS", "NEFT", 10000, 20000, 5),
            ("Family Support IMPS", "TRANSFERS", "IMPS", 5000, 12000, 4),
            ("Club Membership", "OTHER", "DEBIT_CARD", 2000, 3500, 3),
        ],
    },
    "demo-rahul": {
        "target_extra_count": 56,
        "monthly_salary": Decimal("55000.00"),
        "merchants": [
            ("DMart", "GROCERIES", "UPI", 400, 1600, 11),
            ("Local Kirana UPI", "GROCERIES", "UPI", 120, 550, 12),
            ("Zomato", "FOOD", "UPI", 160, 520, 12),
            ("Chai Point", "FOOD", "UPI", 80, 240, 10),
            ("Rapido Bike", "TRAVEL", "UPI", 60, 220, 10),
            ("Namma Metro", "TRAVEL", "DEBIT_CARD", 50, 200, 8),
            ("Flipkart", "SHOPPING", "DEBIT_CARD", 350, 2200, 7),
            ("Decathlon", "SHOPPING", "DEBIT_CARD", 500, 1900, 4),
            ("MedPlus Pharmacy", "HEALTHCARE", "UPI", 150, 850, 5),
            ("Electricity Board", "UTILITIES", "UPI", 650, 1300, 4),
            ("Jio Prepaid", "BILLS", "UPI", 299, 599, 5),
            ("Hotstar", "ENTERTAINMENT", "UPI", 299, 499, 4),
            ("Roommate Split UPI", "TRANSFERS", "UPI", 400, 2500, 9),
            ("Home Remittance IMPS", "TRANSFERS", "IMPS", 4000, 8000, 4),
            ("Stationery & Print", "OTHER", "UPI", 120, 450, 4),
        ],
    },
}


def reset_synthetic_data(cursor):
    """Delete existing synthetic records in foreign-key-safe order."""

    tables = [
        "synthetic_fraud_ground_truth",
        "transaction_risk_assessments",
        "transaction_payment_metadata",
        "transaction_public_refs",
        "card_replacement_events",
        "card_replacement_requests",
        "card_incidents",
        "card_workflow_contexts",
        "card_action_confirmations",
        "card_public_refs",
        "support_case_events",
        "support_ticket_drafts",
        "pending_actions",
        "signin_audit_logs",
        "profile_change_audit_logs",
        "account_security_audit_logs",
        "audit_logs",
        "reminders",
        "support_cases",
        "transactions",
        "cards",
        "loan_repayment_payments",
        "loan_repayments",
        "loan_repayment_schedules",
        "loan_public_refs",
        "loans",
        "account_public_refs",
        "accounts",
        "customers",
    ]

    existing = {
        row[0]
        for row in cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    for table in tables:
        if table in existing:
            cursor.execute(f"DELETE FROM {table}")


def random_transaction_date(rng):
    """Return a random date within the baseline synthetic history."""

    days = (END_DATE - START_DATE).days
    chosen = START_DATE + timedelta(days=rng.randint(0, days))

    hour = rng.randint(8, 22)
    minute = rng.randint(0, 59)
    second = rng.randint(0, 59)

    return (
        f"{chosen.isoformat()} "
        f"{hour:02d}:{minute:02d}:{second:02d}"
    )


def _deterministic_tx_ref(reference_id: str) -> str:
    digest = hashlib.sha256(f"vaanishield-tx-ref:{reference_id}".encode("utf-8")).hexdigest().upper()
    return f"TR-{digest[:48]}"


def _ensure_tx_public_ref(cursor, transaction_id: int, reference_id: str) -> None:
    row = cursor.execute(
        "SELECT transaction_ref FROM transaction_public_refs WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if row is not None:
        return
    cursor.execute(
        """
        INSERT OR IGNORE INTO transaction_public_refs (transaction_ref, transaction_id, created_at)
        VALUES (?, ?, datetime('now'))
        """,
        (_deterministic_tx_ref(reference_id), transaction_id),
    )


def compute_reconciled_balance(cursor, account_id: int, opening_balance: Decimal) -> Decimal:
    """Deterministic Decimal ledger reconciliation for an account.

    Ledger rule:
      opening_balance
      + SUM(SUCCESS ordinary CREDITS)
      - SUM(SUCCESS ordinary DEBITS)
      + applicable reversals
      = closing_balance

    Specifically:
      - FAILED and PENDING transactions do NOT affect the settled balance.
      - A REVERSED debit paired with its linked SUCCESS reversal credit has net 0 impact
        (the REVERSED debit is excluded from settled debits and its linked reversal credit
        is excluded from settled credits to avoid double-counting).
      - A SUCCESS reversal credit whose linked original debit still has status='SUCCESS'
        credits back the reversed debit amount cleanly.
    """
    rows = cursor.execute(
        """
        SELECT transaction_id, transaction_type, amount, status, category, reversal_of_transaction_id
        FROM transactions
        WHERE account_id = ?
        """,
        (account_id,),
    ).fetchall()

    by_id = {int(r["transaction_id"]): r for r in rows}
    balance = opening_balance.quantize(QUANT_2, rounding=ROUND_HALF_UP)

    for row in rows:
        status = str(row["status"] or "").strip().upper()
        tx_type = str(row["transaction_type"] or "").strip().upper()
        category = str(row["category"] or "").strip().upper()
        amt = Decimal(str(row["amount"])).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        rev_of = row["reversal_of_transaction_id"]

        if status != "SUCCESS":
            # PENDING, FAILED, and REVERSED rows do not settle onto the closing balance.
            continue

        if rev_of is not None or category == "REVERSAL":
            # Only apply a reversal credit if the original debit itself remained SUCCESS.
            if rev_of is not None and int(rev_of) in by_id:
                orig = by_id[int(rev_of)]
                orig_status = str(orig["status"] or "").strip().upper()
                orig_type = str(orig["transaction_type"] or "").strip().upper()
                if orig_status == "SUCCESS" and orig_type == "DEBIT" and tx_type == "CREDIT":
                    balance += amt
            continue

        if tx_type == "CREDIT":
            balance += amt
        elif tx_type == "DEBIT":
            balance -= amt

    return balance.quantize(QUANT_2, rounding=ROUND_HALF_UP)


def insert_transactions(cursor, account_id, monthly_income, rng):
    """Insert baseline salary credits and realistic debit transactions."""

    transactions = []
    serial = 1

    current_month = date(2026, 8, 1)

    # Generate monthly salary credits.
    while current_month <= END_DATE:

        salary_date = f"{current_month.isoformat()} 09:00:00"

        transactions.append({
            "date": salary_date,
            "type": "CREDIT",
            "amount": monthly_income,
            "merchant": "Salary Credit",
            "category": "INCOME",
            "description": "Monthly salary credit",
        })

        # Advance to next month.
        if current_month.month == 12:
            current_month = date(
                current_month.year + 1, 1, 1
            )
        else:
            current_month = date(
                current_month.year,
                current_month.month + 1,
                1
            )

    # Generate 36 debit transactions per account.
    for _ in range(36):

        merchant, category, minimum, maximum = rng.choice(MERCHANTS)

        amount = rng.randrange(
            minimum,
            maximum + 1,
            10
        )

        transactions.append({
            "date": random_transaction_date(rng),
            "type": "DEBIT",
            "amount": amount,
            "merchant": merchant,
            "category": category,
            "description": f"{category} payment at {merchant}",
        })

    # Sort transactions chronologically.
    transactions.sort(key=lambda item: item["date"])

    for item in transactions:

        reference_id = f"VS-TXN-{account_id}-{serial:03}"

        cursor.execute("""
            INSERT INTO transactions (
                account_id,
                transaction_type,
                amount,
                merchant,
                category,
                status,
                reference_id,
                transaction_date,
                description
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            account_id,
            item["type"],
            item["amount"],
            item["merchant"],
            item["category"],
            "SUCCESS",
            reference_id,
            item["date"],
            item["description"],
        ))

        serial += 1


def _build_arjun_curated_scenarios() -> list[dict]:
    """Deterministic fraud, UPI, reversal, pending, failed, and recurring scenarios for demo-arjun.

    Ground-truth labels are carried in `ground_truth` and written ONLY to the isolated
    `synthetic_fraud_ground_truth` table—never into `transactions.description` or
    `transaction_payment_metadata.synthetic_scenario`.
    """
    return [
        # November salary credit
        {
            "ref": "VS-RICH-ARJUN-SAL-202611",
            "date": "2026-11-01 09:00:00",
            "type": "CREDIT",
            "amount": Decimal("75000.00"),
            "merchant": "Salary Credit",
            "category": "INCOME",
            "status": "SUCCESS",
            "payment_method": "NEFT",
            "beneficiary": "Arjun Sharma",
            "description": "Monthly salary credit via NEFT",
        },
        # Recurring monthly bills across August–November 2026
        {
            "ref": "VS-RICH-ARJUN-BILL-AUG-POWER",
            "date": "2026-08-05 10:15:00",
            "type": "DEBIT",
            "amount": Decimal("1850.00"),
            "merchant": "BESCOM Power",
            "category": "UTILITIES",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "BESCOM Power",
            "description": "Monthly electricity bill payment",
        },
        {
            "ref": "VS-RICH-ARJUN-BILL-SEP-POWER",
            "date": "2026-09-05 10:18:00",
            "type": "DEBIT",
            "amount": Decimal("1920.00"),
            "merchant": "BESCOM Power",
            "category": "UTILITIES",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "BESCOM Power",
            "description": "Monthly electricity bill payment",
        },
        {
            "ref": "VS-RICH-ARJUN-BILL-OCT-POWER",
            "date": "2026-10-05 10:20:00",
            "type": "DEBIT",
            "amount": Decimal("2040.00"),
            "merchant": "BESCOM Power",
            "category": "UTILITIES",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "BESCOM Power",
            "description": "Monthly electricity bill payment",
        },
        {
            "ref": "VS-RICH-ARJUN-BILL-NOV-POWER",
            "date": "2026-11-05 10:12:00",
            "type": "DEBIT",
            "amount": Decimal("1980.00"),
            "merchant": "BESCOM Power",
            "category": "UTILITIES",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "BESCOM Power",
            "description": "Monthly electricity bill payment",
        },
        {
            "ref": "VS-RICH-ARJUN-BILL-NOV-FIBER",
            "date": "2026-11-06 11:05:00",
            "type": "DEBIT",
            "amount": Decimal("1199.00"),
            "merchant": "Airtel Fiber",
            "category": "BILLS",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Airtel Fiber",
            "description": "Monthly broadband bill payment",
        },
        # Scenario 1: Normal repeated grocery purchases (LOW / benign)
        {
            "ref": "VS-RICH-ARJUN-SCEN01-A",
            "date": "2026-11-08 18:10:00",
            "type": "DEBIT",
            "amount": Decimal("1240.00"),
            "merchant": "DMart",
            "category": "GROCERIES",
            "status": "SUCCESS",
            "payment_method": "DEBIT_CARD",
            "beneficiary": "DMart",
            "description": "Weekly grocery purchase at DMart",
            "ground_truth": ("normal_repeated_grocery", "LOW_BENIGN", "Routine repeat grocery purchase at established merchant."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN01-B",
            "date": "2026-11-15 17:45:00",
            "type": "DEBIT",
            "amount": Decimal("1380.00"),
            "merchant": "DMart",
            "category": "GROCERIES",
            "status": "SUCCESS",
            "payment_method": "DEBIT_CARD",
            "beneficiary": "DMart",
            "description": "Weekly grocery purchase at DMart",
            "ground_truth": ("normal_repeated_grocery", "LOW_BENIGN", "Routine repeat grocery purchase at established merchant."),
        },
        # Scenario 2: New merchant with a small purchase (LOW / benign, not fraud)
        {
            "ref": "VS-RICH-ARJUN-SCEN02",
            "date": "2026-11-12 16:20:00",
            "type": "DEBIT",
            "amount": Decimal("320.00"),
            "merchant": "Artisan Coffee Roasters",
            "category": "FOOD",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Artisan Coffee Roasters",
            "description": "Cafe order via UPI",
            "ground_truth": ("new_merchant_small_purchase", "LOW_BENIGN", "First-time merchant with small everyday amount; should not be treated as fraud."),
        },
        # Scenario 3: New merchant with a large transaction (elevated risk)
        {
            "ref": "VS-RICH-ARJUN-SCEN03",
            "date": "2026-11-13 20:35:00",
            "type": "DEBIT",
            "amount": Decimal("24500.00"),
            "merchant": "Apex Digital Mart",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "NEFT",
            "beneficiary": "Apex Digital Mart",
            "description": "Electronics purchase via NEFT",
            "ground_truth": ("new_merchant_large_transaction", "ELEVATED_REVIEW", "First-seen merchant with high-value NEFT debit."),
        },
        # Scenario 4: Multiple rapid UPI debits within 10 minutes
        {
            "ref": "VS-RICH-ARJUN-SCEN04-A",
            "date": "2026-11-18 21:02:00",
            "type": "DEBIT",
            "amount": Decimal("3200.00"),
            "merchant": "QuickPay Merchants",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "QuickPay Merchants",
            "description": "UPI payment to QuickPay Merchants",
            "ground_truth": ("rapid_upi_debits", "HIGH_SUSPICIOUS", "Rapid UPI velocity burst 1 of 3 within 7 minutes."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN04-B",
            "date": "2026-11-18 21:05:00",
            "type": "DEBIT",
            "amount": Decimal("3500.00"),
            "merchant": "QuickPay Merchants",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "QuickPay Merchants",
            "description": "UPI payment to QuickPay Merchants",
            "ground_truth": ("rapid_upi_debits", "HIGH_SUSPICIOUS", "Rapid UPI velocity burst 2 of 3 within 7 minutes."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN04-C",
            "date": "2026-11-18 21:09:00",
            "type": "DEBIT",
            "amount": Decimal("3800.00"),
            "merchant": "QuickPay Merchants",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "QuickPay Merchants",
            "description": "UPI payment to QuickPay Merchants",
            "ground_truth": ("rapid_upi_debits", "HIGH_SUSPICIOUS", "Rapid UPI velocity burst 3 of 3 within 7 minutes."),
        },
        # Scenario 5: Unusual transaction amount compared with historical spending
        {
            "ref": "VS-RICH-ARJUN-SCEN05",
            "date": "2026-11-20 01:40:00",
            "type": "DEBIT",
            "amount": Decimal("48000.00"),
            "merchant": "Luxe Electronics Hub",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "IMPS",
            "beneficiary": "Luxe Electronics Hub",
            "description": "IMPS transfer to Luxe Electronics Hub",
            "ground_truth": ("unusual_amount_deviation", "HIGH_SUSPICIOUS", "Outlier debit amount far above historical median at an unseen late-night merchant."),
        },
        # Scenario 6: Multiple transactions across rails in a short time window
        {
            "ref": "VS-RICH-ARJUN-SCEN06-A",
            "date": "2026-11-21 19:10:00",
            "type": "DEBIT",
            "amount": Decimal("4200.00"),
            "merchant": "Metro Bazaar",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Metro Bazaar",
            "description": "UPI checkout at Metro Bazaar",
            "ground_truth": ("short_window_burst", "HIGH_SUSPICIOUS", "Multi-rail short-window burst 1 of 3."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN06-B",
            "date": "2026-11-21 19:16:00",
            "type": "DEBIT",
            "amount": Decimal("4500.00"),
            "merchant": "City Electronics",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "IMPS",
            "beneficiary": "City Electronics",
            "description": "IMPS transfer to City Electronics",
            "ground_truth": ("short_window_burst", "HIGH_SUSPICIOUS", "Multi-rail short-window burst 2 of 3."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN06-C",
            "date": "2026-11-21 19:21:00",
            "type": "DEBIT",
            "amount": Decimal("4800.00"),
            "merchant": "Urban Lifestyle",
            "category": "SHOPPING",
            "status": "SUCCESS",
            "payment_method": "DEBIT_CARD",
            "beneficiary": "Urban Lifestyle",
            "description": "Debit card POS purchase at Urban Lifestyle",
            "ground_truth": ("short_window_burst", "HIGH_SUSPICIOUS", "Multi-rail short-window burst 3 of 3."),
        },
        # Scenario 7: Failed UPI payment (must NOT count in settled spending or balance)
        {
            "ref": "VS-RICH-ARJUN-SCEN07-FAILED",
            "date": "2026-11-22 14:35:00",
            "type": "DEBIT",
            "amount": Decimal("2450.00"),
            "merchant": "UrbanClap Home",
            "category": "BILLS",
            "status": "FAILED",
            "payment_method": "UPI",
            "beneficiary": "UrbanClap Home",
            "description": "UPI payment attempt declined by PSP timeout",
            "ground_truth": ("failed_upi_payment", "NON_SETTLED_FAILED", "Failed UPI debit excluded from settled totals."),
        },
        # Scenario 8: Failed/debited payment followed by linked reversal (net impact 0)
        {
            "ref": "VS-RICH-ARJUN-SCEN08-ORIG",
            "date": "2026-11-19 10:15:00",
            "type": "DEBIT",
            "amount": Decimal("3600.00"),
            "merchant": "IRCTC Rail",
            "category": "TRAVEL",
            "status": "REVERSED",
            "payment_method": "UPI",
            "beneficiary": "IRCTC Rail",
            "description": "UPI ticket booking auto-reversed after gateway failure",
            "ground_truth": ("failed_payment_with_reversal", "REVERSED_PAIR", "Original debited UPI payment subsequently reversed."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN08-REV",
            "date": "2026-11-19 10:22:00",
            "type": "CREDIT",
            "amount": Decimal("3600.00"),
            "merchant": "IRCTC Rail",
            "category": "REVERSAL",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "IRCTC Rail",
            "description": "Auto-reversal credit for IRCTC Rail UPI payment",
            "reversal_of_ref": "VS-RICH-ARJUN-SCEN08-ORIG",
            "ground_truth": ("failed_payment_with_reversal", "REVERSED_PAIR", "Linked reversal credit cancelling original REVERSED debit without double counting."),
        },
        # Pending transactions (must NOT count in settled spending or balance)
        {
            "ref": "VS-RICH-ARJUN-PEND-01",
            "date": "2026-11-26 16:45:00",
            "type": "DEBIT",
            "amount": Decimal("1850.00"),
            "merchant": "Amazon India",
            "category": "SHOPPING",
            "status": "PENDING",
            "payment_method": "CREDIT_CARD",
            "beneficiary": "Amazon India",
            "description": "Pending card authorization at Amazon India",
        },
        {
            "ref": "VS-RICH-ARJUN-PEND-02",
            "date": "2026-11-27 09:15:00",
            "type": "DEBIT",
            "amount": Decimal("950.00"),
            "merchant": "Swiggy",
            "category": "FOOD",
            "status": "PENDING",
            "payment_method": "UPI",
            "beneficiary": "Swiggy",
            "description": "Pending UPI debit awaiting settlement",
        },
        # Scenario 9: Legitimate high-value purchase (daytime established travel purchase, not fraud)
        {
            "ref": "VS-RICH-ARJUN-SCEN09-LEGIT",
            "date": "2026-11-14 14:20:00",
            "type": "DEBIT",
            "amount": Decimal("16500.00"),
            "merchant": "IndiGo Airlines",
            "category": "TRAVEL",
            "status": "SUCCESS",
            "payment_method": "CREDIT_CARD",
            "beneficiary": "IndiGo Airlines",
            "description": "Flight booking via credit card",
            "ground_truth": ("legitimate_high_value_purchase", "LEGITIMATE_HIGH_VALUE", "Legitimate high-value daytime airline booking; must not be assumed fraud solely on amount."),
        },
        # Scenario 10: Suspicious ₹8,000 UPI pattern (higher risk score via rapid UPI burst + repeated beneficiary + duplicate)
        {
            "ref": "VS-RICH-ARJUN-SCEN10-A",
            "date": "2026-11-25 23:10:00",
            "type": "DEBIT",
            "amount": Decimal("7500.00"),
            "merchant": "Metro Digital Collect",
            "category": "TRANSFERS",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Metro Digital Collect",
            "description": "UPI transfer to Metro Digital Collect",
            "ground_truth": ("suspicious_high_risk_pattern", "HIGH_SUSPICIOUS", "Suspicious rapid UPI burst 1 of 3 preceding ₹8,000 debit."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN10-B",
            "date": "2026-11-25 23:14:00",
            "type": "DEBIT",
            "amount": Decimal("7800.00"),
            "merchant": "Metro Digital Collect",
            "category": "TRANSFERS",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Metro Digital Collect",
            "description": "UPI transfer to Metro Digital Collect",
            "ground_truth": ("suspicious_high_risk_pattern", "HIGH_SUSPICIOUS", "Suspicious rapid UPI burst 2 of 3 preceding ₹8,000 debit."),
        },
        {
            "ref": "VS-RICH-ARJUN-SCEN10-8000",
            "date": "2026-11-25 23:18:00",
            "type": "DEBIT",
            "amount": Decimal("8000.00"),
            "merchant": "Metro Digital Collect",
            "category": "TRANSFERS",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Metro Digital Collect",
            "description": "UPI transfer to Metro Digital Collect",
            "ground_truth": ("suspicious_high_risk_pattern", "HIGH_SUSPICIOUS", "Suspicious ₹8,000 UPI debit in rapid same-beneficiary burst."),
        },
        # Recent normal daytime transactions on Nov 26–27 so recent history spans through Nov 27, 2026
        {
            "ref": "VS-RICH-ARJUN-NOV26-GROC",
            "date": "2026-11-26 11:30:00",
            "type": "DEBIT",
            "amount": Decimal("1120.00"),
            "merchant": "BigBasket",
            "category": "GROCERIES",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "BigBasket",
            "description": "Grocery order at BigBasket via UPI",
        },
        {
            "ref": "VS-RICH-ARJUN-NOV27-FOOD",
            "date": "2026-11-27 08:45:00",
            "type": "DEBIT",
            "amount": Decimal("340.00"),
            "merchant": "Third Wave Coffee",
            "category": "FOOD",
            "status": "SUCCESS",
            "payment_method": "UPI",
            "beneficiary": "Third Wave Coffee",
            "description": "Morning coffee via UPI",
        },
    ]


def _build_customer_curated_extras(customer_key: str) -> list[dict]:
    """Distinct November salary & status/reversal rows for Priya and Rahul."""
    if customer_key == "demo-arjun":
        return _build_arjun_curated_scenarios()
    if customer_key == "demo-priya":
        return [
            {
                "ref": "VS-RICH-PRIYA-SAL-202611",
                "date": "2026-11-01 09:05:00",
                "type": "CREDIT",
                "amount": Decimal("95000.00"),
                "merchant": "Salary Credit",
                "category": "INCOME",
                "status": "SUCCESS",
                "payment_method": "NEFT",
                "beneficiary": "Priya Nair",
                "description": "Monthly salary credit via NEFT",
            },
            {
                "ref": "VS-RICH-PRIYA-FAILED-01",
                "date": "2026-11-17 15:20:00",
                "type": "DEBIT",
                "amount": Decimal("6400.00"),
                "merchant": "MakeMyTrip",
                "category": "TRAVEL",
                "status": "FAILED",
                "payment_method": "CREDIT_CARD",
                "beneficiary": "MakeMyTrip",
                "description": "Card payment declined due to gateway timeout",
            },
            {
                "ref": "VS-RICH-PRIYA-PEND-01",
                "date": "2026-11-26 19:10:00",
                "type": "DEBIT",
                "amount": Decimal("2800.00"),
                "merchant": "Nykaa Luxe",
                "category": "SHOPPING",
                "status": "PENDING",
                "payment_method": "CREDIT_CARD",
                "beneficiary": "Nykaa Luxe",
                "description": "Pending authorization at Nykaa Luxe",
            },
        ]
    if customer_key == "demo-rahul":
        return [
            {
                "ref": "VS-RICH-RAHUL-SAL-202611",
                "date": "2026-11-01 09:10:00",
                "type": "CREDIT",
                "amount": Decimal("55000.00"),
                "merchant": "Salary Credit",
                "category": "INCOME",
                "status": "SUCCESS",
                "payment_method": "NEFT",
                "beneficiary": "Rahul Verma",
                "description": "Monthly salary credit via NEFT",
            },
            {
                "ref": "VS-RICH-RAHUL-FAILED-01",
                "date": "2026-11-16 12:40:00",
                "type": "DEBIT",
                "amount": Decimal("850.00"),
                "merchant": "Zomato",
                "category": "FOOD",
                "status": "FAILED",
                "payment_method": "UPI",
                "beneficiary": "Zomato",
                "description": "UPI payment failed at merchant gateway",
            },
            {
                "ref": "VS-RICH-RAHUL-REV-ORIG",
                "date": "2026-11-20 13:10:00",
                "type": "DEBIT",
                "amount": Decimal("1200.00"),
                "merchant": "Flipkart",
                "category": "SHOPPING",
                "status": "REVERSED",
                "payment_method": "UPI",
                "beneficiary": "Flipkart",
                "description": "UPI order payment reversed after cancellation",
            },
            {
                "ref": "VS-RICH-RAHUL-REV-CR",
                "date": "2026-11-20 13:25:00",
                "type": "CREDIT",
                "amount": Decimal("1200.00"),
                "merchant": "Flipkart",
                "category": "REVERSAL",
                "status": "SUCCESS",
                "payment_method": "UPI",
                "beneficiary": "Flipkart",
                "description": "Reversal credit for Flipkart UPI order",
                "reversal_of_ref": "VS-RICH-RAHUL-REV-ORIG",
            },
        ]
    return []


def _generate_profile_transactions(customer_key: str) -> list[dict]:
    """Generate deterministic, customer-differentiated Aug 1 – Nov 27, 2026 transactions."""
    profile = _RICH_PROFILES.get(customer_key)
    if not profile:
        return []
    key_seed = int(hashlib.sha256(f"{RICH_DATASET_SEED}:{customer_key}".encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(key_seed)
    merchants = profile["merchants"]
    weights = [m[5] for m in merchants]
    total_days = (RICH_END_DATE - RICH_START_DATE).days
    prefix = customer_key.replace("demo-", "").upper()
    rows: list[dict] = []

    for idx in range(1, profile["target_extra_count"] + 1):
        # Bias ~40% of generated rows into November so Nov has rich density alongside Aug–Oct.
        if idx % 5 in (0, 1):
            day_offset = rng.randint((date(2026, 11, 1) - RICH_START_DATE).days, total_days)
        else:
            day_offset = rng.randint(0, total_days)
        tx_day = RICH_START_DATE + timedelta(days=day_offset)
        hour = rng.randint(8, 21)
        minute = rng.randint(0, 59)
        second = rng.randint(0, 59)
        merchant, category, payment_method, low, high, _ = rng.choices(merchants, weights=weights, k=1)[0]
        if low == high:
            amt = Decimal(str(low)).quantize(QUANT_2)
        else:
            step = 10 if (high - low) >= 100 else 5
            amt = Decimal(str(rng.randrange(low, high + 1, step))).quantize(QUANT_2)

        rows.append({
            "ref": f"VS-RICH-{prefix}-{idx:04d}",
            "date": f"{tx_day.isoformat()} {hour:02d}:{minute:02d}:{second:02d}",
            "type": "DEBIT",
            "amount": amt,
            "merchant": merchant,
            "category": category,
            "status": "SUCCESS",
            "payment_method": payment_method,
            "beneficiary": merchant,
            "description": f"{category.title()} payment at {merchant}",
        })

    rows.extend(_build_customer_curated_extras(customer_key))
    rows.sort(key=lambda r: (r["date"], r["ref"]))
    return rows


def enrich_synthetic_dataset(conn=None, *, include_ground_truth: bool = True) -> dict:
    """Idempotently enrich existing demo customers with a rich Aug 1 – Nov 27, 2026 dataset.

    Safe, additive, and non-destructive:
    - Preserves all existing customers, accounts, cards, loans, support cases, and audit logs.
    - Backfills missing `transaction_payment_metadata` on existing rows.
    - Inserts rich multi-rail, multi-status, multi-category transactions using stable
      `reference_id`s so re-running never creates duplicate transactions.
    - Stores ground-truth fraud labels ONLY in `synthetic_fraud_ground_truth`.
    - Reconciles `accounts.opening_balance` and `accounts.balance` via exact Decimal math.
    """
    owns_conn = conn is None
    if owns_conn:
        initialize_database()
        conn = get_connection()
    cursor = conn.cursor()
    summary = {
        "customers_processed": 0,
        "transactions_inserted": 0,
        "metadata_backfilled": 0,
        "ground_truth_inserted": 0,
        "per_customer": {},
    }

    try:
        customers = cursor.execute(
            """
            SELECT c.customer_id, c.customer_key, a.account_id, a.opening_balance
            FROM customers c
            JOIN accounts a ON a.customer_id = c.customer_id
            WHERE c.customer_key IN ('demo-arjun', 'demo-priya', 'demo-rahul')
            ORDER BY c.customer_id, a.account_id
            """
        ).fetchall()

        seen_keys: set[str] = set()
        for cust in customers:
            customer_key = str(cust["customer_key"])
            if customer_key in seen_keys:
                continue
            seen_keys.add(customer_key)
            account_id = int(cust["account_id"])
            opening_balance = (
                Decimal(str(cust["opening_balance"])).quantize(QUANT_2)
                if cust["opening_balance"] is not None
                else CUSTOMER_OPENING_BALANCES[customer_key]
            )
            cursor.execute(
                "UPDATE accounts SET opening_balance = ? WHERE account_id = ?",
                (float(opening_balance), account_id),
            )

            # 1. Backfill missing payment metadata & public refs on existing baseline rows
            existing_rows = cursor.execute(
                """
                SELECT t.transaction_id, t.merchant, t.category, t.reference_id
                FROM transactions t
                LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id = t.transaction_id
                WHERE t.account_id = ? AND pm.transaction_id IS NULL
                """,
                (account_id,),
            ).fetchall()
            for row in existing_rows:
                method = _BASELINE_PAYMENT_METHODS.get(str(row["merchant"] or ""), "UPI")
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO transaction_payment_metadata (
                        transaction_id, payment_method, is_synthetic, synthetic_scenario,
                        synthetic_network_ref, synthetic_beneficiary, metadata_source
                    )
                    VALUES (?, ?, 1, NULL, ?, ?, 'SYNTHETIC_SEED')
                    """,
                    (
                        int(row["transaction_id"]),
                        method,
                        f"NET-{row['reference_id'] or row['transaction_id']}",
                        row["merchant"],
                    ),
                )
                summary["metadata_backfilled"] += cursor.rowcount
                _ensure_tx_public_ref(
                    cursor,
                    int(row["transaction_id"]),
                    str(row["reference_id"] or f"TX-{row['transaction_id']}"),
                )

            # 2. Insert rich deterministic Aug–Nov transactions idempotently
            rich_items = _generate_profile_transactions(customer_key)
            ref_to_tx_id: dict[str, int] = {}
            inserted_for_cust = 0

            # First pass: insert rows without reversal_of_ref (so original rows exist first)
            ordered_items = [i for i in rich_items if not i.get("reversal_of_ref")] + [
                i for i in rich_items if i.get("reversal_of_ref")
            ]
            for item in ordered_items:
                ref = item["ref"]
                existing_tx = cursor.execute(
                    "SELECT transaction_id FROM transactions WHERE reference_id = ?",
                    (ref,),
                ).fetchone()
                reversal_of_id = None
                if item.get("reversal_of_ref"):
                    orig_ref = item["reversal_of_ref"]
                    reversal_of_id = ref_to_tx_id.get(orig_ref)
                    if reversal_of_id is None:
                        orig_row = cursor.execute(
                            "SELECT transaction_id FROM transactions WHERE reference_id = ?",
                            (orig_ref,),
                        ).fetchone()
                        if orig_row is not None:
                            reversal_of_id = int(orig_row["transaction_id"])

                if existing_tx is None:
                    cursor.execute(
                        """
                        INSERT INTO transactions (
                            account_id, transaction_type, amount, merchant, category,
                            status, reference_id, transaction_date, description,
                            reversal_of_transaction_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            account_id,
                            item["type"],
                            float(item["amount"]),
                            item["merchant"],
                            item["category"],
                            item["status"],
                            ref,
                            item["date"],
                            item["description"],
                            reversal_of_id,
                        ),
                    )
                    tx_id = int(cursor.lastrowid)
                    inserted_for_cust += 1
                    summary["transactions_inserted"] += 1
                else:
                    tx_id = int(existing_tx["transaction_id"])
                    if reversal_of_id is not None:
                        cursor.execute(
                            "UPDATE transactions SET reversal_of_transaction_id = ? "
                            "WHERE transaction_id = ? AND reversal_of_transaction_id IS NULL",
                            (reversal_of_id, tx_id),
                        )

                ref_to_tx_id[ref] = tx_id
                _ensure_tx_public_ref(cursor, tx_id, ref)

                # Store ONLY runtime payment metadata (NEVER ground-truth labels!)
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO transaction_payment_metadata (
                        transaction_id, payment_method, is_synthetic, synthetic_scenario,
                        synthetic_network_ref, synthetic_beneficiary, metadata_source
                    )
                    VALUES (?, ?, 1, NULL, ?, ?, 'SYNTHETIC_SEED')
                    """,
                    (
                        tx_id,
                        item["payment_method"],
                        f"NET-{ref}",
                        item.get("beneficiary") or item["merchant"],
                    ),
                )

                if include_ground_truth and item.get("ground_truth"):
                    scenario_code, expected_cat, notes = item["ground_truth"]
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO synthetic_fraud_ground_truth (
                            transaction_id, scenario_code, expected_risk_category, notes
                        )
                        VALUES (?, ?, ?, ?)
                        """,
                        (tx_id, scenario_code, expected_cat, notes),
                    )
                    summary["ground_truth_inserted"] += cursor.rowcount

            # 3. Reconcile closing balance deterministically from opening_balance + settled ledger
            closing_balance = compute_reconciled_balance(cursor, account_id, opening_balance)
            cursor.execute(
                "UPDATE accounts SET balance = ? WHERE account_id = ?",
                (float(closing_balance), account_id),
            )
            total_tx = int(
                cursor.execute(
                    "SELECT COUNT(*) FROM transactions WHERE account_id = ?",
                    (account_id,),
                ).fetchone()[0]
            )
            summary["customers_processed"] += 1
            summary["per_customer"][customer_key] = {
                "account_id": account_id,
                "opening_balance": float(opening_balance),
                "closing_balance": float(closing_balance),
                "total_transactions": total_tx,
                "newly_inserted": inserted_for_cust,
            }

        if owns_conn:
            conn.commit()
        return summary
    except Exception:
        if owns_conn:
            conn.rollback()
        raise
    finally:
        if owns_conn:
            conn.close()


def seed_database(reset=False, rich=False):

    initialize_database()

    rng = random.Random(RANDOM_SEED)

    conn = get_connection()
    cursor = conn.cursor()

    try:

        customer_count = cursor.execute(
            "SELECT COUNT(*) FROM customers"
        ).fetchone()[0]

        if customer_count > 0:

            if not reset:
                if rich:
                    summary = enrich_synthetic_dataset(conn)
                    conn.commit()
                    print(f"Synthetic dataset enriched safely: {summary}")
                    return
                print("Existing data found. No changes made.")
                print("Use --enrich to add rich history non-destructively or --reset to replace synthetic data.")
                return

            reset_synthetic_data(cursor)

        # Store dynamically generated account IDs.
        account_ids = []

        # Insert customers and accounts.
        for customer in CUSTOMERS:

            customer_key = DEMO_CUSTOMER_KEYS[customer["email"]]
            password_hash = get_configured_demo_password_hash(customer_key)

            cursor.execute("""
                INSERT INTO customers (
                    customer_key, name, email, phone, monthly_income, password_hash
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                customer_key,
                customer["name"],
                customer["email"],
                customer["phone"],
                customer["income"],
                password_hash,
            ))

            customer_id = cursor.lastrowid

            cursor.execute("""
                INSERT INTO accounts (
                    customer_id,
                    account_number,
                    account_type,
                    balance,
                    opening_balance,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                customer_id,
                customer["account_number"],
                "SAVINGS",
                customer["opening_balance"],
                customer["opening_balance"],
                "ACTIVE",
            ))

            # Get the actual SQLite-generated account ID.
            account_id = cursor.lastrowid
            account_ids.append(account_id)

            # Generate baseline transactions for this account.
            insert_transactions(
                cursor,
                account_id,
                customer["income"],
                rng,
            )

            # Reconcile account balance using exact Decimal ledger logic.
            opening_dec = Decimal(str(customer["opening_balance"])).quantize(QUANT_2)
            closing_balance = compute_reconciled_balance(cursor, account_id, opening_dec)

            cursor.execute("""
                UPDATE accounts
                SET balance = ?
                WHERE account_id = ?
            """, (float(closing_balance), account_id))

        # Insert cards using dynamically generated account IDs.
        cards = [
            (account_ids[0], "DEBIT", "1234", "12/29"),
            (account_ids[0], "CREDIT", "5678", "08/28"),
            (account_ids[1], "DEBIT", "9012", "05/30"),
            (account_ids[2], "DEBIT", "3456", "11/29"),
        ]

        cursor.executemany("""
            INSERT INTO cards (
                account_id,
                card_type,
                last_four,
                expiry_date
            )
            VALUES (?, ?, ?, ?)
        """, cards)

        # Insert loans using dynamically generated account IDs with consistent synthetic schedules.
        loans = [
            (account_ids[0], "EDUCATION", 500000, 9.5, 60, 420000, "ACTIVE", 10500.93, 48, "2026-12-05", None),
            (account_ids[1], "HOME", 2500000, 8.5, 240, 2300000, "ACTIVE", 21695.58, 197, "2026-12-10", None),
            (account_ids[2], "PERSONAL", 200000, 12.0, 36, 150000, "ACTIVE", 6642.86, 26, "2026-12-15", None),
        ]

        for loan_row in loans:
            cursor.execute("""
                INSERT INTO loans (
                    account_id,
                    loan_type,
                    principal_amount,
                    interest_rate,
                    tenure_months,
                    outstanding_amount,
                    status,
                    monthly_emi,
                    remaining_tenure_months,
                    next_emi_date,
                    completion_date
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, loan_row)
            seeded_loan_id = cursor.lastrowid
            cursor.execute(
                """
                INSERT INTO loan_public_refs (loan_ref, loan_id, created_at)
                VALUES (?, ?, datetime('now'))
                """,
                (f"VSL-{secrets.token_hex(12).upper()}", seeded_loan_id),
            )

        if rich:
            enrich_synthetic_dataset(conn)

        conn.commit()

        print("\nSynthetic banking data created successfully!")
        print("--------------------------------------------")
        print("Customers:       3")
        print("Accounts:        3")
        print("Transactions:   ", cursor.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
        print("Cards:           4")
        print("Loans:           3")
        print("History:         August - November 2026" if rich else "History:         August - October 2026")
        print("Balances:        Reconciled")
        print("Account IDs:    ", account_ids)
        print("--------------------------------------------")

    except Exception as e:

        conn.rollback()
        print(f"Database seeding failed: {e}")
        raise

    finally:
        conn.close()


if __name__ == "__main__":

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--reset",
        action="store_true",
        help="Replace existing synthetic banking data"
    )
    parser.add_argument(
        "--enrich",
        action="store_true",
        help="Idempotently enrich existing demo customers with rich Aug–Nov 2026 synthetic data without deleting existing records"
    )
    parser.add_argument(
        "--rich",
        action="store_true",
        help="Include rich Aug–Nov 2026 synthetic history when seeding"
    )

    args = parser.parse_args()

    if args.enrich and not args.reset:
        result = enrich_synthetic_dataset()
        print("Rich synthetic dataset enrichment complete:", result)
    else:
        seed_database(reset=args.reset, rich=(args.rich or args.enrich))
