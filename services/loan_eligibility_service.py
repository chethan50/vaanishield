"""Preliminary affordability indicators, never lender eligibility or underwriting."""
import contextlib
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from pydantic import BaseModel, ConfigDict, Field
from services.database import get_connection
from services.principal import CustomerPrincipal
from services.repayment_intelligence_service import _load_active_schedule_and_rows


class EligibilityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthly_income: Decimal | None = Field(default=None, ge=-1000000000,
                                          le=1000000000, max_digits=14, decimal_places=2)


class EligibilityNotFound(LookupError):
    pass


DISCLAIMER = (
    "Preliminary affordability indicators only; not loan approval or a guarantee. "
    "No lender/product rules, credit bureau information, employment verification or external liabilities are available. "
    "Income is explicitly user-provided and unverified; it is never inferred from balances, deposits or transactions. "
    "Recorded facts are internal synthetic application records, not independent bank verification. "
    "No credit score, maximum eligible loan amount or recommendation is generated."
)


def _number(value):
    try:
        parsed = Decimal(str(value)) if not isinstance(value, bool) else Decimal("NaN")
        return parsed if parsed.is_finite() and 0 <= parsed <= Decimal("1000000000") else None
    except (InvalidOperation, ValueError):
        return None


def _money(value):
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f") if value is not None else None


def assess_eligibility(principal, payload=None, *, loan_ref=None, as_of_date=None):
    """Owner/session validation and one query-only snapshot; no reference creation."""
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= datetime.now(timezone.utc):
        raise PermissionError("Authentication required.")
    inputs = EligibilityInput.model_validate(payload or {})
    ref_date = as_of_date or datetime.now(timezone.utc).date()
    with localcontext() as ctx, contextlib.closing(get_connection()) as conn:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_UP
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if conn.execute("SELECT 1 FROM revoked_sessions WHERE session_id=?", (str(principal.session_id),)).fetchone():
            raise PermissionError("Authentication required.")
        session = conn.execute("SELECT revoked_at FROM auth_sessions WHERE session_id=?", (str(principal.session_id),)).fetchone()
        if session and session[0]:
            raise PermissionError("Authentication required.")
        owner = conn.execute("SELECT customer_id FROM customers WHERE customer_key=?", (principal.customer_key,)).fetchone()
        if not owner:
            raise EligibilityNotFound("Customer not found.")
        loans = conn.execute("""SELECT l.*, r.loan_ref FROM loans l
            JOIN accounts a ON a.account_id=l.account_id
            LEFT JOIN loan_public_refs r ON r.loan_id=l.loan_id
            WHERE a.customer_id=? ORDER BY l.loan_id""", (owner[0],)).fetchall()
        if loan_ref is not None and not any(row["loan_ref"] == loan_ref for row in loans):
            raise EligibilityNotFound("Loan not found.")
        return _assessment(conn, loans, inputs.monthly_income, ref_date, loan_ref)


def _assessment(conn, loans, income, ref_date, focus):
    missing, factors = [], []
    total_emi = Decimal(0)
    fallback_total_emi = Decimal(0)
    total_outstanding = Decimal(0)
    overdue = Decimal(0)
    on_time = late = overdue_count = 0
    complete = True
    schedules_complete = True
    for loan in loans:
        outstanding = _number(loan["outstanding_amount"])
        valid = outstanding is not None
        if outstanding is not None:
            total_outstanding += outstanding
        active = loan["status"] == "ACTIVE"
        if loan["status"] not in {"ACTIVE", "CLOSED"} or (not active and outstanding != 0):
            valid = False
        schedule, rows = _load_active_schedule_and_rows(conn, loan["loan_id"])
        emi = _number(schedule["emi_amount"]) if schedule else None
        loan_record_emi = _number(loan["monthly_emi"]) if "monthly_emi" in loan.keys() else None
        balance = None
        unpaid = False
        previous_due = None
        previous_closing = None
        rate = _number(loan["interest_rate"])
        if active and schedule is None:
            schedules_complete = False
            recorded_principal = _number(loan["principal_amount"])
            if (
                recorded_principal is None or recorded_principal <= 0
                or outstanding is None or not 0 < outstanding <= recorded_principal
                or rate is None or loan_record_emi is None or loan_record_emi <= 0
            ):
                valid = False
            missing.append(
                "No active repayment schedule is available"
                + (" for " + loan["loan_ref"] if loan["loan_ref"] else "")
                + "; recorded loan values remain available, but schedule-dependent overdue and repayment-history indicators are unavailable."
            )
        elif active and (not rows or emi is None or emi <= 0 or outstanding == 0):
            valid = False
        if rows:
            for index, row in enumerate(rows):
                try:
                    due = date.fromisoformat(row["due_date"])
                    opening = _number(row["opening_principal"])
                    closing = _number(row["closing_principal"])
                    principal = _number(row["principal_component"])
                    interest = _number(row["interest_component"])
                    amount = _number(row["emi_amount"])
                    if None in (opening, closing, principal, interest, amount, rate):
                        raise ValueError()
                    if amount <= 0 or emi is None or (index < len(rows)-1 and amount != emi):
                        raise ValueError()
                    if (previous_due and due <= previous_due) or closing != opening-principal or amount != principal+interest:
                        raise ValueError()
                    if previous_closing is not None and opening != previous_closing:
                        raise ValueError()
                    previous_closing = closing
                    if interest != (opening*rate/1200).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
                        raise ValueError()
                    previous_due = due
                    if row["status"] == "PAID":
                        if unpaid or not row["payment_transaction_ref"] or _number(row["paid_amount"]) != amount:
                            raise ValueError()
                        paid_date = datetime.fromisoformat(row["paid_at"].replace("Z", "+00:00")).date()
                        if paid_date > ref_date:
                            raise ValueError()
                        if paid_date <= due:
                            on_time += 1
                        else:
                            late += 1
                    elif row["status"] in {"SCHEDULED", "OVERDUE"}:
                        if row["paid_at"] or _number(row["paid_amount"] or 0) != 0:
                            raise ValueError()
                        if not unpaid:
                            balance = opening
                            if opening != outstanding:
                                raise ValueError()
                        if balance != opening:
                            raise ValueError()
                        balance = closing
                        unpaid = True
                        if due < ref_date:
                            overdue += amount
                            overdue_count += 1
                    else:
                        raise ValueError()
                except (ValueError, TypeError, AttributeError):
                    valid = False
            if unpaid and balance != 0:
                valid = False
            if active and not unpaid:
                valid = False
        if not loan["loan_ref"]:
            valid = False
        if not valid:
            complete = False
            missing.append("Missing or inconsistent loan/schedule/payment records" + (" for " + loan["loan_ref"] if loan["loan_ref"] else "."))
        if active and emi is not None:
            total_emi += emi
            fallback_total_emi += emi
        elif active and loan_record_emi is not None and loan_record_emi > 0:
            fallback_total_emi += loan_record_emi
        factors.append({"loan_ref": loan["loan_ref"], "status": loan["status"],
                        "recorded_outstanding": _money(outstanding), "schedule_monthly_emi": _money(emi) if active else "0.00",
                        "loan_record_monthly_emi": _money(loan_record_emi) if active else "0.00",
                        "records_consistent": valid})
    usable_income = income is not None and income > 0
    if not usable_income:
        missing.append("A positive explicitly provided monthly income is required; stored profile income is not independently verified or used.")
    if loans and on_time + late == 0:
        missing.append("No complete paid-installment history is available.")
    schedule_metrics_available = complete and schedules_complete
    ratio = fallback_total_emi / income * 100 if usable_income and complete else None
    return {
        "assessment_version": "PRELIMINARY_AFFORDABILITY_V1", "as_of_date": ref_date.isoformat(),
        "scope": "OWNER_PORTFOLIO", "focus_loan_ref": focus,
        "status": "INSUFFICIENT_DATA" if missing else "INDICATORS_AVAILABLE",
        "recorded_factors": {"source": "INTERNAL_SYNTHETIC_RECORDS", "loans": factors,
                             "total_monthly_emi": _money(total_emi) if schedule_metrics_available else None,
                             "loan_record_monthly_emi": _money(fallback_total_emi),
                             "total_outstanding": _money(total_outstanding) if complete else None,
                             "recorded_loan_outstanding": _money(total_outstanding),
                             "overdue_amount": _money(overdue) if schedule_metrics_available else None,
                             "overdue_installments": overdue_count if schedule_metrics_available else None,
                             "on_time_paid_installments": on_time if schedule_metrics_available else None,
                             "late_paid_installments": late if schedule_metrics_available else None},
        "user_provided_inputs": {"monthly_income": _money(income), "income_source": "EXPLICIT_USER_INPUT" if income is not None else "MISSING",
                                 "income_verified": False},
        "affordability_indicators": {"emi_to_stated_income_percent": _money(ratio),
                                     "income_less_existing_emi": _money(income-fallback_total_emi) if ratio is not None else None,
                                     "interpretation": "Arithmetic only, using schedule EMI where available and recorded loan EMI otherwise; residual income excludes living expenses, taxes and unrecorded debts. No lender cutoff is applied."},
        "missing_information": missing,
        "unavailable_information": ["Verified income/employment", "External liabilities and living expenses", "Credit bureau data", "Lender/product eligibility rules"],
        "assumptions": ["All existing recorded loans are considered, including when a focus reference is supplied.", "Overdue means unpaid with original due date before as_of_date; no penalties are estimated."],
        "disclaimer": DISCLAIMER,
    }
