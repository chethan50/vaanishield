"""Decimal-backed loan repayment schedule calculation, persistence, and ledger foundation."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import hashlib
import json
import secrets
import sqlite3
from typing import Any

from services.banking_service import (
    _resolve_customer_loan,
    get_customer_profile_by_reference,
)
from services.database import get_connection


CALCULATION_VERSION = "REDUCING_BALANCE_V1"
ROUNDING_MODE_NAME = "ROUND_HALF_UP"
QUANT_2 = Decimal("0.01")
SUPPORTED_FREQUENCIES = frozenset({"MONTHLY"})
CONTRACTED_EMI_MAX_RATIO = Decimal("1.25")


class LoanScheduleError(Exception):
    """Base error for loan repayment schedule operations."""


class LoanScheduleNotFoundError(LoanScheduleError):
    """Raised when a loan reference is unknown, malformed, or owned by another customer."""


class LoanScheduleValidationError(LoanScheduleError):
    """Raised when loan financial inputs are missing or invalid for schedule calculation."""


class LoanScheduleConflictError(LoanScheduleError):
    """Raised when schedule regeneration is blocked (e.g., recorded repayments exist)."""


def _to_decimal(value: Any, field_name: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise LoanScheduleValidationError(f"{field_name} is required and must be numeric.")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise LoanScheduleValidationError(f"{field_name} must be a valid decimal number.") from None
    if not dec.is_finite():
        raise LoanScheduleValidationError(f"{field_name} must be finite.")
    return dec


def _parse_iso_date(raw_date: Any, field_name: str = "next_emi_date") -> date:
    if raw_date is None or isinstance(raw_date, bool):
        raise LoanScheduleValidationError(f"{field_name} is required in YYYY-MM-DD format.")
    if isinstance(raw_date, date) and not isinstance(raw_date, datetime):
        return raw_date
    text = str(raw_date).strip()
    if len(text) != 10:
        raise LoanScheduleValidationError(f"{field_name} must be in YYYY-MM-DD format.")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise LoanScheduleValidationError(f"{field_name} is not a valid calendar date.") from None


def add_months_preserving_day(anchor_date: date, months_offset: int) -> date:
    """Advance anchor_date by months_offset while clamping to month-end and preserving anchor_date.day."""
    if months_offset < 0:
        raise ValueError("months_offset must be non-negative.")
    total_months = (anchor_date.year * 12 + (anchor_date.month - 1)) + months_offset
    year = total_months // 12
    month = (total_months % 12) + 1
    max_day = calendar.monthrange(year, month)[1]
    day = min(anchor_date.day, max_day)
    return date(year, month, day)


def _format_money_str(value: Decimal) -> str:
    return f"{value.quantize(QUANT_2, rounding=ROUND_HALF_UP):.2f}"


def calculate_repayment_schedule(
    principal: Any,
    annual_interest_rate: Any,
    tenure_months: Any,
    first_due_date: Any,
    *,
    frequency: str = "MONTHLY",
    contracted_emi: Any = None,
) -> dict[str, Any]:
    """Calculate a complete reducing-balance EMI schedule using Decimal arithmetic.

    contracted_emi is the EMI the loan was booked at (what the customer sees). When it
    fits the loan as it stands (at least the re-amortised EMI, at most 25% above it),
    every installment uses it: the loan closes when the balance reaches zero, which
    can be before the tenure ends, and the final installment settles what is left.
    Otherwise the record is treated as stale and the EMI is re-amortised.
    """
    freq = str(frequency or "").strip().upper()
    if freq not in SUPPORTED_FREQUENCIES:
        raise LoanScheduleValidationError(f"Unsupported repayment frequency: {frequency}.")

    principal_dec = _to_decimal(principal, "principal").quantize(QUANT_2, rounding=ROUND_HALF_UP)
    if principal_dec <= Decimal("0.00"):
        raise LoanScheduleValidationError("Principal must be greater than zero.")

    rate_dec = _to_decimal(annual_interest_rate, "annual_interest_rate")
    if rate_dec < Decimal("0"):
        raise LoanScheduleValidationError("Interest rate cannot be negative.")

    if tenure_months is None or isinstance(tenure_months, bool) or not isinstance(tenure_months, int):
        raise LoanScheduleValidationError("tenure_months must be a positive integer.")
    if tenure_months <= 0:
        raise LoanScheduleValidationError("tenure_months must be greater than zero.")

    start_date = _parse_iso_date(first_due_date, "first_due_date")

    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_UP

        if rate_dec == Decimal("0"):
            monthly_rate = Decimal("0")
            base_emi = (principal_dec / Decimal(tenure_months)).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        else:
            monthly_rate = rate_dec / Decimal("1200")
            factor = (Decimal("1") + monthly_rate) ** tenure_months
            raw_emi = (principal_dec * monthly_rate * factor) / (factor - Decimal("1"))
            base_emi = raw_emi.quantize(QUANT_2, rounding=ROUND_HALF_UP)

        use_contracted = False
        if contracted_emi not in (None, "") and not isinstance(contracted_emi, bool):
            try:
                agreed = Decimal(str(contracted_emi).strip()).quantize(QUANT_2, rounding=ROUND_HALF_UP)
            except (InvalidOperation, ValueError):
                agreed = None
            first_interest = (principal_dec * monthly_rate).quantize(QUANT_2, rounding=ROUND_HALF_UP)
            # Honour it only when it fits the loan as it stands: it clears the balance within the
            # remaining tenure and is not wildly above the re-amortised EMI (a stale record).
            if (agreed is not None and agreed.is_finite() and agreed > first_interest
                    and base_emi <= agreed <= base_emi * CONTRACTED_EMI_MAX_RATIO):
                base_emi = agreed
                use_contracted = True

        installments: list[dict[str, Any]] = []
        balance = principal_dec
        total_interest = Decimal("0.00")
        total_payable = Decimal("0.00")

        for idx in range(1, tenure_months + 1):
            if use_contracted and balance <= Decimal("0.00"):
                break  # the contracted EMI has already cleared the loan
            due_date = add_months_preserving_day(start_date, idx - 1)
            opening_principal = balance
            interest_component = (
                (opening_principal * monthly_rate).quantize(QUANT_2, rounding=ROUND_HALF_UP)
                if monthly_rate > Decimal("0")
                else Decimal("0.00")
            )

            if idx == tenure_months:
                principal_component = opening_principal
                emi_amount = (principal_component + interest_component).quantize(QUANT_2, rounding=ROUND_HALF_UP)
                closing_principal = Decimal("0.00")
            else:
                tentative_principal = base_emi - interest_component
                if tentative_principal < Decimal("0.00"):
                    tentative_principal = Decimal("0.00")
                if tentative_principal > opening_principal:
                    principal_component = opening_principal
                    emi_amount = (principal_component + interest_component).quantize(QUANT_2, rounding=ROUND_HALF_UP)
                else:
                    principal_component = tentative_principal.quantize(QUANT_2, rounding=ROUND_HALF_UP)
                    emi_amount = (principal_component + interest_component).quantize(QUANT_2, rounding=ROUND_HALF_UP)
                closing_principal = (opening_principal - principal_component).quantize(QUANT_2, rounding=ROUND_HALF_UP)

            balance = closing_principal
            total_interest += interest_component
            total_payable += emi_amount

            installments.append({
                "installment_number": idx,
                "due_date": due_date.isoformat(),
                "opening_principal": _format_money_str(opening_principal),
                "emi_amount": _format_money_str(emi_amount),
                "interest_component": _format_money_str(interest_component),
                "principal_component": _format_money_str(principal_component),
                "closing_principal": _format_money_str(closing_principal),
                "status": "SCHEDULED",
            })

    return {
        "principal_amount": _format_money_str(principal_dec),
        "interest_rate": str(rate_dec.normalize() if rate_dec != 0 else Decimal("0")),
        "monthly_emi": _format_money_str(base_emi),
        "remaining_tenure_months": len(installments),
        "first_due_date": start_date.isoformat(),
        "frequency": freq,
        "calculation_version": CALCULATION_VERSION,
        "rounding_mode": ROUNDING_MODE_NAME,
        "total_interest_payable": _format_money_str(total_interest),
        "total_amount_payable": _format_money_str(total_payable),
        "installments": installments,
    }


def _inputs_fingerprint(
    principal_str: str,
    interest_rate_str: str,
    tenure_months: int,
    first_due_date: str,
    contracted_emi: str | None = None,
) -> str:
    inputs = {
        "principal": principal_str,
        "interest_rate": interest_rate_str,
        "tenure_months": int(tenure_months),
        "first_due_date": first_due_date,
        "calculation_version": CALCULATION_VERSION,
    }
    if contracted_emi is not None:
        inputs["contracted_emi"] = contracted_emi
    payload = json.dumps(
        inputs,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _contracted_emi(loan: dict[str, Any]) -> str | None:
    """The EMI recorded on the loan (what the customer sees and agreed to), if any."""
    raw = loan.get("monthly_emi")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    return _format_money_str(value) if value.is_finite() and value > 0 else None


def _validate_loan_for_schedule(loan: dict[str, Any]) -> tuple[Decimal, Decimal, int, date]:
    status = str(loan.get("status") or "").strip().upper()
    if status != "ACTIVE":
        raise LoanScheduleValidationError(
            f"Repayment schedule is only available for ACTIVE loans (current status: {status or 'UNKNOWN'})."
        )
    outstanding = _to_decimal(loan.get("outstanding_amount"), "outstanding_amount")
    if outstanding <= Decimal("0.00"):
        raise LoanScheduleValidationError("Outstanding principal must be greater than zero.")
    rate = _to_decimal(loan.get("interest_rate"), "interest_rate")
    if rate < Decimal("0"):
        raise LoanScheduleValidationError("Interest rate cannot be negative.")
    rem_tenure = loan.get("remaining_tenure_months")
    if rem_tenure is None or isinstance(rem_tenure, bool) or not isinstance(rem_tenure, int) or rem_tenure <= 0:
        raise LoanScheduleValidationError(
            "Remaining tenure (remaining_tenure_months) is required to generate a schedule."
        )
    first_due = _parse_iso_date(loan.get("next_emi_date"), "next_emi_date")
    return outstanding, rate, rem_tenure, first_due


def _effective_installment_status(raw_status: str, due_date_str: str, paid_at: str | None, ref_date: date) -> str:
    if raw_status == "PAID" and paid_at is not None:
        return "PAID"
    if raw_status == "SCHEDULED" and due_date_str < ref_date.isoformat() and paid_at is None:
        return "OVERDUE"
    return raw_status


def _serialize_installment(row: sqlite3.Row | dict[str, Any], ref_date: date) -> dict[str, Any]:
    r = dict(row)
    effective_status = _effective_installment_status(
        str(r["status"]),
        str(r["due_date"]),
        r.get("paid_at"),
        ref_date,
    )
    return {
        "repayment_ref": r["repayment_ref"],
        "installment_number": int(r["installment_number"]),
        "due_date": r["due_date"],
        "opening_principal": r["opening_principal"],
        "emi_amount": r["emi_amount"],
        "interest_component": r["interest_component"],
        "principal_component": r["principal_component"],
        "closing_principal": r["closing_principal"],
        "status": effective_status,
        "is_projected": effective_status != "PAID",
        "paid_amount": r.get("paid_amount"),
        "paid_at": r.get("paid_at"),
        "payment_ref": r.get("payment_ref"),
        "payment_transaction_ref": r.get("payment_transaction_ref"),
    }


def _build_schedule_payload(
    conn: sqlite3.Connection,
    loan: dict[str, Any],
    schedule_row: sqlite3.Row,
    *,
    created: bool,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    ref_date = as_of_date or datetime.now(timezone.utc).date()
    repayment_rows = conn.execute(
        """
        SELECT
            r.repayment_ref,
            r.installment_number,
            r.due_date,
            r.opening_principal,
            r.emi_amount,
            r.interest_component,
            r.principal_component,
            r.closing_principal,
            r.status,
            r.paid_amount,
            r.paid_at,
            p.payment_ref AS payment_ref,
            COALESCE(p.transaction_ref, r.payment_transaction_ref) AS payment_transaction_ref
        FROM loan_repayments r
        LEFT JOIN loan_repayment_payments p ON p.repayment_id = r.repayment_id
        WHERE r.schedule_id = ?
        ORDER BY r.installment_number ASC
        """,
        (schedule_row["schedule_id"],),
    ).fetchall()

    installments = [_serialize_installment(r, ref_date) for r in repayment_rows]
    total_interest = sum((Decimal(item["interest_component"]) for item in installments), Decimal("0.00"))
    total_payable = sum((Decimal(item["emi_amount"]) for item in installments), Decimal("0.00"))
    paid_count = sum(1 for item in installments if item["status"] == "PAID")
    overdue_count = sum(1 for item in installments if item["status"] == "OVERDUE")
    scheduled_count = sum(1 for item in installments if item["status"] == "SCHEDULED")

    is_stale = False
    if paid_count == 0:
        try:
            outstanding, rate, rem_tenure, first_due = _validate_loan_for_schedule(loan)
            current_fp = _inputs_fingerprint(
                _format_money_str(outstanding),
                str(rate.normalize() if rate != 0 else Decimal("0")),
                rem_tenure,
                first_due.isoformat(),
                _contracted_emi(loan),
            )
            is_stale = current_fp != schedule_row["inputs_fingerprint"]
        except LoanScheduleValidationError:
            is_stale = True

    return {
        "schedule_ref": schedule_row["schedule_ref"],
        "loan_ref": loan["loan_ref"],
        "loan_type": loan["loan_type"],
        "schedule_version": int(schedule_row["schedule_version"]),
        "schedule_status": schedule_row["schedule_status"],
        "is_stale": is_stale,
        "created": created,
        "is_projection": True,
        "principal_amount": schedule_row["principal_amount"],
        "interest_rate": schedule_row["interest_rate"],
        "monthly_emi": schedule_row["monthly_emi"],
        "remaining_tenure_months": int(schedule_row["remaining_tenure_months"]),
        "first_due_date": schedule_row["first_due_date"],
        "frequency": schedule_row["frequency"],
        "calculation_version": schedule_row["calculation_version"],
        "rounding_mode": schedule_row["rounding_mode"],
        "generated_at": schedule_row["generated_at"],
        "total_interest_payable": _format_money_str(total_interest),
        "total_amount_payable": _format_money_str(total_payable),
        "summary": {
            "total_installments": len(installments),
            "paid_installments": paid_count,
            "scheduled_installments": scheduled_count,
            "overdue_installments": overdue_count,
        },
        "installments": installments,
    }


def _resolve_customer_id(customer_ref: int | str) -> int:
    profile = get_customer_profile_by_reference(customer_ref)
    if profile:
        return int(profile["customer_id"])
    if isinstance(customer_ref, int):
        return customer_ref
    raise LoanScheduleNotFoundError("Loan not found.")


def generate_loan_repayment_schedule(
    customer_ref: int | str,
    loan_ref: str,
    *,
    regenerate: bool = False,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Generate and persist a versioned repayment schedule for an owned active loan."""
    customer_id = _resolve_customer_id(customer_ref)
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            conn.rollback()
            raise LoanScheduleNotFoundError("Loan not found.")

        existing = conn.execute(
            """
            SELECT *
            FROM loan_repayment_schedules
            WHERE loan_id = ? AND schedule_status = 'ACTIVE'
            """,
            (loan["loan_id"],),
        ).fetchone()

        if existing is not None and not regenerate:
            payload = _build_schedule_payload(conn, loan, existing, created=False, as_of_date=as_of_date)
            conn.commit()
            return payload

        outstanding, rate, rem_tenure, first_due = _validate_loan_for_schedule(loan)
        contracted = _contracted_emi(loan)
        calc = calculate_repayment_schedule(
            outstanding,
            rate,
            rem_tenure,
            first_due,
            frequency="MONTHLY",
            contracted_emi=contracted,
        )
        fingerprint = _inputs_fingerprint(
            calc["principal_amount"],
            calc["interest_rate"],
            rem_tenure,
            calc["first_due_date"],
            contracted,
        )

        if existing is not None and regenerate:
            paid_count = conn.execute(
                """
                SELECT COUNT(*)
                FROM loan_repayments
                WHERE schedule_id = ? AND (status = 'PAID' OR paid_at IS NOT NULL)
                """,
                (existing["schedule_id"],),
            ).fetchone()[0]
            if paid_count > 0:
                conn.rollback()
                raise LoanScheduleConflictError(
                    "Cannot regenerate a repayment schedule that already has recorded repayments."
                )
            conn.execute(
                """
                UPDATE loan_repayment_schedules
                SET schedule_status = 'SUPERSEDED'
                WHERE schedule_id = ?
                """,
                (existing["schedule_id"],),
            )

        max_version = conn.execute(
            "SELECT COALESCE(MAX(schedule_version), 0) FROM loan_repayment_schedules WHERE loan_id = ?",
            (loan["loan_id"],),
        ).fetchone()[0]
        next_version = int(max_version) + 1
        now_iso = datetime.now(timezone.utc).isoformat()
        schedule_ref = f"VSS-{secrets.token_hex(12).upper()}"

        cursor = conn.execute(
            """
            INSERT INTO loan_repayment_schedules (
                schedule_ref,
                loan_id,
                schedule_version,
                principal_amount,
                interest_rate,
                monthly_emi,
                remaining_tenure_months,
                first_due_date,
                frequency,
                schedule_status,
                calculation_version,
                rounding_mode,
                inputs_fingerprint,
                generated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)
            """,
            (
                schedule_ref,
                loan["loan_id"],
                next_version,
                calc["principal_amount"],
                calc["interest_rate"],
                calc["monthly_emi"],
                calc["remaining_tenure_months"],
                calc["first_due_date"],
                calc["frequency"],
                calc["calculation_version"],
                calc["rounding_mode"],
                fingerprint,
                now_iso,
            ),
        )
        schedule_id = cursor.lastrowid

        for inst in calc["installments"]:
            repayment_ref = f"VSR-{secrets.token_hex(12).upper()}"
            conn.execute(
                """
                INSERT INTO loan_repayments (
                    repayment_ref,
                    schedule_id,
                    loan_id,
                    installment_number,
                    due_date,
                    opening_principal,
                    emi_amount,
                    interest_component,
                    principal_component,
                    closing_principal,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'SCHEDULED', ?, ?)
                """,
                (
                    repayment_ref,
                    schedule_id,
                    loan["loan_id"],
                    inst["installment_number"],
                    inst["due_date"],
                    inst["opening_principal"],
                    inst["emi_amount"],
                    inst["interest_component"],
                    inst["principal_component"],
                    inst["closing_principal"],
                    now_iso,
                    now_iso,
                ),
            )

        action_name = "LOAN_SCHEDULE_REGENERATED" if existing is not None else "LOAN_SCHEDULE_GENERATED"
        conn.execute(
            """
            INSERT INTO audit_logs (customer_id, action, details)
            VALUES (?, ?, ?)
            """,
            (
                customer_id,
                action_name,
                json.dumps({
                    "loan_ref": loan["loan_ref"],
                    "schedule_ref": schedule_ref,
                    "schedule_version": next_version,
                    "calculation_version": calc["calculation_version"],
                }),
            ),
        )

        created_row = conn.execute(
            "SELECT * FROM loan_repayment_schedules WHERE schedule_id = ?",
            (schedule_id,),
        ).fetchone()
        payload = _build_schedule_payload(conn, loan, created_row, created=True, as_of_date=as_of_date)
        conn.commit()
        return payload
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def get_loan_repayment_schedule(
    customer_ref: int | str,
    loan_ref: str,
    *,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Retrieve the active persisted repayment schedule for an owned loan without mutating balances."""
    customer_id = _resolve_customer_id(customer_ref)
    conn = get_connection()
    try:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            raise LoanScheduleNotFoundError("Loan not found.")

        schedule_row = conn.execute(
            """
            SELECT *
            FROM loan_repayment_schedules
            WHERE loan_id = ? AND schedule_status = 'ACTIVE'
            """,
            (loan["loan_id"],),
        ).fetchone()

        if schedule_row is None:
            can_generate = True
            unavailable_reason = None
            try:
                _validate_loan_for_schedule(loan)
            except LoanScheduleValidationError as exc:
                can_generate = False
                unavailable_reason = str(exc)
            return {
                "has_schedule": False,
                "loan_ref": loan["loan_ref"],
                "can_generate": can_generate,
                "unavailable_reason": unavailable_reason,
                "schedule": None,
            }

        schedule_payload = _build_schedule_payload(conn, loan, schedule_row, created=False, as_of_date=as_of_date)
        return {
            "has_schedule": True,
            "loan_ref": loan["loan_ref"],
            "can_generate": True,
            "unavailable_reason": None,
            "schedule": schedule_payload,
        }
    finally:
        conn.close()


def get_loan_repayments(
    customer_ref: int | str,
    loan_ref: str,
    *,
    limit: int = 24,
    offset: int = 0,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Retrieve paginated installment ledger rows for the active schedule of an owned loan."""
    customer_id = _resolve_customer_id(customer_ref)
    ref_date = as_of_date or datetime.now(timezone.utc).date()
    conn = get_connection()
    try:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            raise LoanScheduleNotFoundError("Loan not found.")

        schedule_row = conn.execute(
            """
            SELECT schedule_id, schedule_ref, schedule_version
            FROM loan_repayment_schedules
            WHERE loan_id = ? AND schedule_status = 'ACTIVE'
            """,
            (loan["loan_id"],),
        ).fetchone()
        if schedule_row is None:
            return {
                "loan_ref": loan["loan_ref"],
                "schedule_ref": None,
                "schedule_version": None,
                "total_items": 0,
                "limit": limit,
                "offset": offset,
                "items": [],
            }

        total_items = conn.execute(
            "SELECT COUNT(*) FROM loan_repayments WHERE schedule_id = ?",
            (schedule_row["schedule_id"],),
        ).fetchone()[0]

        rows = conn.execute(
            """
            SELECT
                r.repayment_ref,
                r.installment_number,
                r.due_date,
                r.opening_principal,
                r.emi_amount,
                r.interest_component,
                r.principal_component,
                r.closing_principal,
                r.status,
                r.paid_amount,
                r.paid_at,
                p.payment_ref AS payment_ref,
                COALESCE(p.transaction_ref, r.payment_transaction_ref) AS payment_transaction_ref
            FROM loan_repayments r
            LEFT JOIN loan_repayment_payments p ON p.repayment_id = r.repayment_id
            WHERE r.schedule_id = ?
            ORDER BY r.installment_number ASC
            LIMIT ? OFFSET ?
            """,
            (schedule_row["schedule_id"], limit, offset),
        ).fetchall()

        return {
            "loan_ref": loan["loan_ref"],
            "schedule_ref": schedule_row["schedule_ref"],
            "schedule_version": int(schedule_row["schedule_version"]),
            "total_items": int(total_items),
            "limit": limit,
            "offset": offset,
            "items": [_serialize_installment(r, ref_date) for r in rows],
        }
    finally:
        conn.close()

