"""Controlled synthetic multichannel payment-rail scenario generator.

Used exclusively in disposable test databases to simulate normal and suspicious
UPI, IMPS, and NEFT patterns without modifying the workspace database or
inferring payment rails from legacy descriptions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets
import sqlite3
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

SUPPORTED_PAYMENT_METHODS = frozenset({
    "UPI",
    "IMPS",
    "NEFT",
    "CARD",
    "NETBANKING",
    "UNKNOWN",
})

SCENARIO_CATALOG: dict[str, str] = {
    "RAPID_UPI_VELOCITY": "Five rapid UPI debits within 2 minutes.",
    "REPEATED_SUSPICIOUS_BENEFICIARY": "Repeated UPI transfers to one synthetic beneficiary within 25 minutes.",
    "DUPLICATE_PAYMENT_LOOKALIKE": "Two identical-amount debits to the same merchant within 10 minutes.",
    "UNUSUAL_HIGH_AMOUNT": "Single high-value IMPS debit far above historical median.",
    "RAPID_IMPS_BURST": "Three IMPS transfers within 12 minutes.",
    "UNUSUAL_NEFT_BENEFICIARY": "Large NEFT debit to a newly seen synthetic beneficiary.",
    "MULTI_RAIL_COMBINATION": "Combined UPI, IMPS, and NEFT debits within 22 minutes.",
    "LARGE_DEBIT_THEN_SPLITS": "Large debit followed within 18 minutes by three smaller split transfers.",
    "LEGITIMATE_LOOKALIKE_GROCERY": "Normal lookalike: routine BigBasket UPI purchases on separate days and NEFT salary credit.",
    "UNKNOWN_METADATA_RECORD": "Legacy-style record with no payment metadata row (must remain UNKNOWN).",
}


def _insert_synthetic_tx(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    tx_type: str,
    amount: float,
    merchant: str,
    category: str,
    status: str,
    tx_dt: datetime | str,
    description: str,
    payment_method: str | None,
    scenario: str,
    network_ref: str | None,
    beneficiary: str | None,
    create_metadata_row: bool = True,
) -> str:
    ref_id = f"SIM-TXN-{secrets.token_hex(6).upper()}"
    tx_date_str = tx_dt.isoformat() if isinstance(tx_dt, datetime) else str(tx_dt)
    cur = conn.execute(
        """
        INSERT INTO transactions (
            account_id, transaction_type, amount, merchant, category,
            status, reference_id, transaction_date, description
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (account_id, tx_type, amount, merchant, category, status, ref_id, tx_date_str, description),
    )
    tx_id = int(cur.lastrowid)
    tx_ref = f"TR-{secrets.token_hex(24).upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO transaction_public_refs (transaction_ref, transaction_id, created_at)
        VALUES (?, ?, ?)
        """,
        (tx_ref, tx_id, now_iso),
    )
    if create_metadata_row:
        method_val = payment_method if payment_method in SUPPORTED_PAYMENT_METHODS else "UNKNOWN"
        conn.execute(
            """
            INSERT INTO transaction_payment_metadata (
                transaction_id, payment_method, is_synthetic,
                synthetic_scenario, synthetic_network_ref, synthetic_beneficiary,
                metadata_source, created_at
            ) VALUES (?, ?, 1, ?, ?, ?, 'SYNTHETIC_SCENARIO', ?)
            """,
            (tx_id, method_val, scenario, network_ref, beneficiary, now_iso),
        )
    return tx_ref


def seed_synthetic_payment_scenarios(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    base_dt: datetime | None = None,
) -> dict[str, list[str]]:
    """Populate controlled synthetic scenarios on an already-isolated connection."""
    anchor = base_dt or datetime(2026, 11, 14, 14, 0, 0, tzinfo=IST)
    refs_by_scenario: dict[str, list[str]] = {k: [] for k in SCENARIO_CATALOG}

    # 1. Rapid UPI velocity (5 transfers in 2 minutes)
    t1 = anchor - timedelta(days=3)
    for idx, amt in enumerate((1200.0, 1500.0, 1100.0, 1400.0, 1300.0)):
        ref = _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=amt,
            merchant="SimFastPay",
            category="TRANSFER",
            status="SUCCESS",
            tx_dt=t1 + timedelta(seconds=idx * 25),
            description=f"[SYNTHETIC] Rapid UPI transfer #{idx + 1}",
            payment_method="UPI",
            scenario="RAPID_UPI_VELOCITY",
            network_ref=f"SIMULATED-UPI-UTR-V0{idx + 1}",
            beneficiary="sim-fastpay@upi",
        )
        refs_by_scenario["RAPID_UPI_VELOCITY"].append(ref)

    # 2. Repeated suspicious beneficiary (4 UPI debits in 25 minutes)
    t2 = anchor - timedelta(days=2, hours=2)
    for idx, amt in enumerate((2200.0, 2300.0, 2100.0, 2400.0)):
        ref = _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=amt,
            merchant="Alpha Synthetic",
            category="TRANSFER",
            status="SUCCESS",
            tx_dt=t2 + timedelta(minutes=idx * 7),
            description=f"[SYNTHETIC] Repeated transfer to sim-beneficiary-alpha #{idx + 1}",
            payment_method="UPI",
            scenario="REPEATED_SUSPICIOUS_BENEFICIARY",
            network_ref=f"SIMULATED-UPI-UTR-B0{idx + 1}",
            beneficiary="sim-beneficiary-alpha@upi",
        )
        refs_by_scenario["REPEATED_SUSPICIOUS_BENEFICIARY"].append(ref)

    # 3. Duplicate-looking payment (same amount, same merchant, 8 minutes apart)
    t3 = anchor - timedelta(days=1, hours=5)
    for idx in range(2):
        ref = _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=2450.0,
            merchant="Sim Merchant Hub",
            category="SHOPPING",
            status="SUCCESS",
            tx_dt=t3 + timedelta(minutes=idx * 8),
            description=f"[SYNTHETIC] Duplicate-looking payment #{idx + 1}",
            payment_method="UPI",
            scenario="DUPLICATE_PAYMENT_LOOKALIKE",
            network_ref=f"SIMULATED-UPI-UTR-D0{idx + 1}",
            beneficiary="sim-merchant-hub@upi",
        )
        refs_by_scenario["DUPLICATE_PAYMENT_LOOKALIKE"].append(ref)

    # 4. Unusual high amount IMPS
    t4 = anchor - timedelta(days=1, hours=1)
    ref4 = _insert_synthetic_tx(
        conn,
        account_id=account_id,
        tx_type="DEBIT",
        amount=48500.0,
        merchant="Sim HighValue Vendor",
        category="TRANSFER",
        status="SUCCESS",
        tx_dt=t4,
        description="[SYNTHETIC] Unusual high-amount IMPS transfer",
        payment_method="IMPS",
        scenario="UNUSUAL_HIGH_AMOUNT",
        network_ref="SIMULATED-IMPS-RRN-4850",
        beneficiary="SIM-IMPS-BEN-404",
    )
    refs_by_scenario["UNUSUAL_HIGH_AMOUNT"].append(ref4)

    # 5. Rapid IMPS burst (3 IMPS transfers in 12 minutes)
    t5 = anchor - timedelta(hours=18)
    for idx, amt in enumerate((8500.0, 9000.0, 7500.0)):
        ref = _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=amt,
            merchant=f"Sim IMPS Payee {idx + 1}",
            category="TRANSFER",
            status="SUCCESS",
            tx_dt=t5 + timedelta(minutes=idx * 5),
            description=f"[SYNTHETIC] Rapid IMPS burst #{idx + 1}",
            payment_method="IMPS",
            scenario="RAPID_IMPS_BURST",
            network_ref=f"SIMULATED-IMPS-RRN-I0{idx + 1}",
            beneficiary=f"SIM-IMPS-BEN-70{idx + 1}",
        )
        refs_by_scenario["RAPID_IMPS_BURST"].append(ref)

    # 6. Unusual NEFT beneficiary and amount
    t6 = anchor - timedelta(hours=12)
    ref6 = _insert_synthetic_tx(
        conn,
        account_id=account_id,
        tx_type="DEBIT",
        amount=65000.0,
        merchant="Sim NEFT Corp",
        category="TRANSFER",
        status="SUCCESS",
        tx_dt=t6,
        description="[SYNTHETIC] Large NEFT transfer to new beneficiary",
        payment_method="NEFT",
        scenario="UNUSUAL_NEFT_BENEFICIARY",
        network_ref="SIMULATED-NEFT-UTR-901",
        beneficiary="SIM-NEFT-BEN-901",
    )
    refs_by_scenario["UNUSUAL_NEFT_BENEFICIARY"].append(ref6)

    # 7. Suspicious combination of methods (UPI + IMPS + NEFT in 20 minutes)
    t7 = anchor - timedelta(hours=8)
    for idx, (rail, amt, ben) in enumerate((
        ("UPI", 6500.0, "sim-combo-1@upi"),
        ("IMPS", 14000.0, "SIM-IMPS-COMBO-2"),
        ("NEFT", 22000.0, "SIM-NEFT-COMBO-3"),
    )):
        ref = _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=amt,
            merchant=f"Sim Combo Payee {idx + 1}",
            category="TRANSFER",
            status="SUCCESS",
            tx_dt=t7 + timedelta(minutes=idx * 9),
            description=f"[SYNTHETIC] Multi-rail combination ({rail})",
            payment_method=rail,
            scenario="MULTI_RAIL_COMBINATION",
            network_ref=f"SIMULATED-{rail}-COMBO-0{idx + 1}",
            beneficiary=ben,
        )
        refs_by_scenario["MULTI_RAIL_COMBINATION"].append(ref)

    # 8. Large debit followed by smaller split transfers
    t8 = anchor - timedelta(hours=4)
    large_ref = _insert_synthetic_tx(
        conn,
        account_id=account_id,
        tx_type="DEBIT",
        amount=35000.0,
        merchant="Sim Lead Transfer",
        category="TRANSFER",
        status="SUCCESS",
        tx_dt=t8,
        description="[SYNTHETIC] Large lead debit before splits",
        payment_method="IMPS",
        scenario="LARGE_DEBIT_THEN_SPLITS",
        network_ref="SIMULATED-IMPS-LEAD-01",
        beneficiary="SIM-SPLIT-BEN-00",
    )
    refs_by_scenario["LARGE_DEBIT_THEN_SPLITS"].append(large_ref)
    for idx, amt in enumerate((4500.0, 4800.0, 4200.0)):
        ref = _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=amt,
            merchant=f"Sim Split Payee {idx + 1}",
            category="TRANSFER",
            status="SUCCESS",
            tx_dt=t8 + timedelta(minutes=5 + idx * 5),
            description=f"[SYNTHETIC] Split transfer #{idx + 1} after large debit",
            payment_method="UPI",
            scenario="LARGE_DEBIT_THEN_SPLITS",
            network_ref=f"SIMULATED-UPI-SPLIT-0{idx + 1}",
            beneficiary=f"sim-split-{idx + 1}@upi",
        )
        refs_by_scenario["LARGE_DEBIT_THEN_SPLITS"].append(ref)

    # 9. Legitimate lookalike (familiar merchant, different days & amounts, plus NEFT salary credit)
    t9_a = anchor - timedelta(days=10, hours=3)
    t9_b = anchor - timedelta(days=6, hours=1)
    t9_c = anchor - timedelta(days=5, hours=4)
    refs_by_scenario["LEGITIMATE_LOOKALIKE_GROCERY"].append(
        _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=820.0,
            merchant="BigBasket",
            category="GROCERIES",
            status="SUCCESS",
            tx_dt=t9_a,
            description="[SYNTHETIC] Routine grocery UPI payment 1",
            payment_method="UPI",
            scenario="LEGITIMATE_LOOKALIKE_GROCERY",
            network_ref="SIMULATED-UPI-LEGIT-01",
            beneficiary="bigbasket@upi",
        )
    )
    refs_by_scenario["LEGITIMATE_LOOKALIKE_GROCERY"].append(
        _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="DEBIT",
            amount=1140.0,
            merchant="BigBasket",
            category="GROCERIES",
            status="SUCCESS",
            tx_dt=t9_b,
            description="[SYNTHETIC] Routine grocery UPI payment 2",
            payment_method="UPI",
            scenario="LEGITIMATE_LOOKALIKE_GROCERY",
            network_ref="SIMULATED-UPI-LEGIT-02",
            beneficiary="bigbasket@upi",
        )
    )
    refs_by_scenario["LEGITIMATE_LOOKALIKE_GROCERY"].append(
        _insert_synthetic_tx(
            conn,
            account_id=account_id,
            tx_type="CREDIT",
            amount=75000.0,
            merchant="Salary Credit",
            category="INCOME",
            status="SUCCESS",
            tx_dt=t9_c,
            description="[SYNTHETIC] Routine monthly NEFT salary credit",
            payment_method="NEFT",
            scenario="LEGITIMATE_LOOKALIKE_GROCERY",
            network_ref="SIMULATED-NEFT-SAL-01",
            beneficiary="EMPLOYER-PAYROLL",
        )
    )

    # 10. Unknown metadata record (no row in transaction_payment_metadata)
    ref_unknown = _insert_synthetic_tx(
        conn,
        account_id=account_id,
        tx_type="DEBIT",
        amount=950.0,
        merchant="DMart",
        category="GROCERIES",
        status="SUCCESS",
        tx_dt=anchor - timedelta(days=4),
        description="UPI payment at DMart",  # Deliberately mentions UPI in text to verify non-inference!
        payment_method=None,
        scenario="UNKNOWN_METADATA_RECORD",
        network_ref=None,
        beneficiary=None,
        create_metadata_row=False,
    )
    refs_by_scenario["UNKNOWN_METADATA_RECORD"].append(ref_unknown)

    conn.commit()
    return refs_by_scenario

