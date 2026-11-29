"""Read-only, deterministic Loan Health Analysis engine (Phase 3A)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from services.banking_service import (
    _ensure_loan_public_ref,
    _resolve_customer_loan,
    get_customer_profile_by_reference,
)
from services.database import get_connection
from services.loan_schedule_service import _effective_installment_status


QUANT_2 = Decimal("0.01")
RELIABILITY_HISTORY_MIN_PAID = 2
HIGH_INTEREST_BURDEN_RATIO = Decimal("0.35")
HIGH_EMI_INCOME_PCT = Decimal("40.00")
CRITICAL_EMI_INCOME_PCT = Decimal("60.00")
UPCOMING_DUE_SOON_DAYS = 7
OUTSTANDING_TOLERANCE = Decimal("0.05")
AFFORDABILITY_DISCLAIMER = (
    "Monthly EMI-to-income ratio is an informational indicator only, not a lender-approved affordability assessment."
)


class LoanHealthError(ValueError):
    """Base error for loan health analysis."""


class LoanHealthNotFoundError(LookupError):
    """Loan or customer not found."""


def _dec(value: Any, default: Decimal | None = None) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return default
    if not parsed.is_finite():
        return default
    return parsed.quantize(QUANT_2, rounding=ROUND_HALF_UP)


def _money_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value.quantize(QUANT_2, rounding=ROUND_HALF_UP):.2f}"


def _parse_iso_date_safe(raw: Any) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        return None


def _resolve_customer_id(customer_ref: int | str) -> tuple[int, dict[str, Any] | None]:
    profile = get_customer_profile_by_reference(customer_ref)
    if profile:
        return int(profile["customer_id"]), profile
    if isinstance(customer_ref, int):
        return customer_ref, None
    raise LoanHealthNotFoundError("Customer not found.")


def _fetch_customer_loans_conn(conn, customer_id: int) -> list[dict[str, Any]]:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(loans)").fetchall()}
    has_refs = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_public_refs'").fetchone()
    )
    ref_select = "r.loan_ref," if has_refs else ""
    ref_join = "LEFT JOIN loan_public_refs r ON l.loan_id = r.loan_id" if has_refs else ""
    extended_cols = (
        "l.monthly_emi, l.remaining_tenure_months, l.next_emi_date, l.completion_date"
        if "monthly_emi" in cols
        else "NULL AS monthly_emi, NULL AS remaining_tenure_months, NULL AS next_emi_date, NULL AS completion_date"
    )
    rows = conn.execute(
        f"""
        SELECT
            l.loan_id,
            {ref_select}
            l.loan_type,
            l.principal_amount,
            l.interest_rate,
            l.tenure_months,
            l.outstanding_amount,
            l.status,
            {extended_cols}
        FROM loans l
        JOIN accounts a ON l.account_id = a.account_id
        {ref_join}
        WHERE a.customer_id = ?
        ORDER BY l.loan_id ASC
        """,
        (customer_id,),
    ).fetchall()
    result = []
    created_ref = False
    for row in rows:
        item = dict(row)
        if has_refs and not item.get("loan_ref"):
            item["loan_ref"] = _ensure_loan_public_ref(conn, item["loan_id"])
            created_ref = True
        result.append(item)
    if created_ref:
        conn.commit()
    return result


def _analyze_single_loan_conn(
    conn,
    loan: dict[str, Any],
    *,
    monthly_income: Decimal | None,
    ref_date: date,
) -> dict[str, Any]:
    loan_id = int(loan["loan_id"])
    loan_ref = str(loan.get("loan_ref") or "")
    loan_type = str(loan.get("loan_type") or "LOAN")
    loan_status = str(loan.get("status") or "UNKNOWN").upper()

    original_principal = _dec(loan.get("principal_amount"))
    current_outstanding = _dec(loan.get("outstanding_amount"))
    annual_rate = _dec(loan.get("interest_rate"))
    original_tenure = int(loan["tenure_months"]) if loan.get("tenure_months") is not None else None
    remaining_tenure = (
        int(loan["remaining_tenure_months"]) if loan.get("remaining_tenure_months") is not None else None
    )
    monthly_emi = _dec(loan.get("monthly_emi"))
    next_emi_date = _parse_iso_date_safe(loan.get("next_emi_date"))
    completion_date = str(loan.get("completion_date")) if loan.get("completion_date") else None

    data_quality_warnings: list[str] = []
    data_limitations: list[str] = ["Loan start date is not recorded in the core loan schema."]

    has_schedule_table = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_repayment_schedules'").fetchone()
    )
    has_repayments_table = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_repayments'").fetchone()
    )
    has_payments_table = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_repayment_payments'").fetchone()
    )

    active_schedule = None
    if has_schedule_table:
        row = conn.execute(
            """
            SELECT *
            FROM loan_repayment_schedules
            WHERE loan_id = ? AND schedule_status = 'ACTIVE'
            ORDER BY schedule_version DESC
            LIMIT 1
            """,
            (loan_id,),
        ).fetchone()
        active_schedule = dict(row) if row else None

    installments: list[dict[str, Any]] = []
    if active_schedule is not None and has_repayments_table:
        rep_rows = conn.execute(
            """
            SELECT *
            FROM loan_repayments
            WHERE schedule_id = ?
            ORDER BY installment_number ASC
            """,
            (int(active_schedule["schedule_id"]),),
        ).fetchall()
        installments = [dict(r) for r in rep_rows]

    verified_payment_by_repayment: dict[int, dict[str, Any]] = {}
    verified_payment_rows: list[dict[str, Any]] = []
    if has_payments_table:
        pay_rows = conn.execute(
            """
            SELECT p.*, r.schedule_id, r.principal_component, r.interest_component, r.emi_amount
            FROM loan_repayment_payments p
            JOIN loan_repayments r ON r.repayment_id = p.repayment_id
            WHERE p.loan_id = ? AND p.status = 'SUCCEEDED'
            ORDER BY p.created_at ASC, p.payment_id ASC
            """,
            (loan_id,),
        ).fetchall()
        for r in pay_rows:
            d = dict(r)
            verified_payment_rows.append(d)
            verified_payment_by_repayment[int(d["repayment_id"])] = d

    paid_count = 0
    scheduled_count = 0
    overdue_count = 0
    waived_count = 0
    principal_repaid = Decimal("0.00")
    interest_paid = Decimal("0.00")
    remaining_projected_interest = Decimal("0.00")
    remaining_scheduled_principal = Decimal("0.00")
    overdue_amount = Decimal("0.00")
    next_30d_obligation = Decimal("0.00")
    next_90d_obligation = Decimal("0.00")
    upcoming_due_dates: list[str] = []
    next_due_installment: dict[str, Any] | None = None

    day_30 = ref_date + timedelta(days=30)
    day_90 = ref_date + timedelta(days=90)

    seen_paid_repayment_ids: set[int] = set()
    for inst in installments:
        raw_status = str(inst.get("status") or "").upper()
        if raw_status == "WAIVED":
            waived_count += 1
            continue

        eff_status = _effective_installment_status(
            raw_status,
            str(inst["due_date"]),
            inst.get("paid_at"),
            ref_date,
        )
        emi_val = _dec(inst.get("emi_amount"), Decimal("0.00")) or Decimal("0.00")
        prin_val = _dec(inst.get("principal_component"), Decimal("0.00")) or Decimal("0.00")
        int_val = _dec(inst.get("interest_component"), Decimal("0.00")) or Decimal("0.00")
        due_dt = _parse_iso_date_safe(inst.get("due_date"))

        if eff_status == "PAID":
            paid_count += 1
            rep_id = int(inst["repayment_id"])
            seen_paid_repayment_ids.add(rep_id)
            principal_repaid += prin_val
            interest_paid += int_val
            if has_payments_table and rep_id not in verified_payment_by_repayment:
                data_quality_warnings.append(
                    f"Installment #{inst['installment_number']} is marked PAID without a corresponding payment reconciliation record."
                )
            if inst.get("paid_amount") is not None:
                paid_amt = _dec(inst.get("paid_amount"))
                if paid_amt is not None and paid_amt != emi_val:
                    data_quality_warnings.append(
                        f"Installment #{inst['installment_number']} paid_amount ({paid_amt}) differs from scheduled EMI ({emi_val})."
                    )
        elif eff_status == "OVERDUE":
            overdue_count += 1
            overdue_amount += emi_val
            remaining_projected_interest += int_val
            remaining_scheduled_principal += prin_val
            if next_due_installment is None:
                next_due_installment = inst
            if len(upcoming_due_dates) < 6:
                upcoming_due_dates.append(str(inst["due_date"]))
        elif eff_status == "SCHEDULED":
            scheduled_count += 1
            remaining_projected_interest += int_val
            remaining_scheduled_principal += prin_val
            if next_due_installment is None:
                next_due_installment = inst
            if len(upcoming_due_dates) < 6:
                upcoming_due_dates.append(str(inst["due_date"]))
            if due_dt is not None:
                if ref_date <= due_dt <= day_30:
                    next_30d_obligation += emi_val
                if ref_date <= due_dt <= day_90:
                    next_90d_obligation += emi_val

    # Include any verified payments on superseded/historical schedules without double-counting
    for pay_row in verified_payment_rows:
        rep_id = int(pay_row["repayment_id"])
        if rep_id not in seen_paid_repayment_ids:
            paid_count += 1
            principal_repaid += _dec(pay_row.get("principal_component"), Decimal("0.00")) or Decimal("0.00")
            interest_paid += _dec(pay_row.get("interest_component"), Decimal("0.00")) or Decimal("0.00")

    principal_repaid = principal_repaid.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    interest_paid = interest_paid.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    remaining_projected_interest = remaining_projected_interest.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    remaining_scheduled_principal = remaining_scheduled_principal.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    overdue_amount = overdue_amount.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    next_30d_obligation = next_30d_obligation.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    next_90d_obligation = next_90d_obligation.quantize(QUANT_2, rounding=ROUND_HALF_UP)

    total_installments = paid_count + scheduled_count + overdue_count
    upcoming_emis_count = scheduled_count + overdue_count

    if monthly_emi is None and active_schedule is not None:
        monthly_emi = _dec(active_schedule.get("monthly_emi"))

    # Consistency checks between loans.outstanding_amount and active schedule
    if active_schedule is not None and current_outstanding is not None:
        if abs(current_outstanding - remaining_scheduled_principal) > OUTSTANDING_TOLERANCE:
            data_quality_warnings.append(
                f"Loan outstanding principal (₹{_money_str(current_outstanding)}) differs from active schedule remaining principal (₹{_money_str(remaining_scheduled_principal)})."
            )
    if current_outstanding is not None and current_outstanding < Decimal("0.00"):
        data_quality_warnings.append("Loan outstanding principal is negative in persisted records.")
    if original_principal is not None and current_outstanding is not None and current_outstanding > original_principal:
        data_quality_warnings.append("Current outstanding principal exceeds original principal.")

    # Repayment completion %
    if total_installments > 0:
        repayment_completion_pct = (
            Decimal(paid_count) / Decimal(total_installments) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
    elif original_principal is not None and original_principal > Decimal("0.00") and current_outstanding is not None:
        if current_outstanding <= original_principal:
            repayment_completion_pct = (
                (original_principal - current_outstanding) / original_principal * Decimal("100")
            ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        else:
            repayment_completion_pct = Decimal("0.00")
    else:
        repayment_completion_pct = Decimal("0.00")

    # Interest burden analysis
    original_estimated_total_interest: Decimal | None = None
    if (
        active_schedule is not None
        and original_tenure is not None
        and int(active_schedule["remaining_tenure_months"]) == original_tenure
        and installments
    ):
        original_estimated_total_interest = sum(
            (_dec(i.get("interest_component"), Decimal("0.00")) or Decimal("0.00") for i in installments if str(i.get("status") or "").upper() != "WAIVED"),
            Decimal("0.00"),
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
    elif active_schedule is None:
        data_limitations.append("No active repayment schedule exists; future interest and installment projections are unavailable.")
    else:
        data_limitations.append("Original full-term schedule is unavailable because the active schedule covers remaining tenure only.")

    total_estimated_remaining_schedule_interest = remaining_projected_interest if active_schedule is not None else None
    interest_to_principal_ratio_pct: Decimal | None = None
    if (
        active_schedule is not None
        and current_outstanding is not None
        and current_outstanding > Decimal("0.00")
    ):
        interest_to_principal_ratio_pct = (
            remaining_projected_interest / current_outstanding * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)

    # Next due date & amount
    effective_next_due_date = str(next_due_installment["due_date"]) if next_due_installment else (
        next_emi_date.isoformat() if next_emi_date else None
    )
    next_emi_amount = (
        _dec(next_due_installment["emi_amount"]) if next_due_installment else monthly_emi
    )
    if loan_status == "CLOSED" or (current_outstanding is not None and current_outstanding == Decimal("0.00") and upcoming_emis_count == 0):
        next_emi_amount = Decimal("0.00")
        effective_next_due_date = None

    # Repayment reliability (descriptive only, no invented credit score)
    if overdue_count > 0:
        reliability_status = "OVERDUE_DETECTED"
        reliability_summary = (
            f"{overdue_count} overdue installment(s) totaling ₹{_money_str(overdue_amount)} detected in verified records."
        )
    elif paid_count >= RELIABILITY_HISTORY_MIN_PAID:
        reliability_status = "CONSISTENT"
        reliability_summary = (
            f"Consistent repayment history across {paid_count} completed installment(s) with no overdue installments."
        )
    elif paid_count == 1:
        reliability_status = "LIMITED_HISTORY"
        reliability_summary = "1 completed installment recorded with no overdue installments; history is still limited."
    elif loan_status == "CLOSED":
        reliability_status = "COMPLETED"
        reliability_summary = "Loan is marked CLOSED with no overdue installments."
    else:
        reliability_status = "INSUFFICIENT_HISTORY"
        reliability_summary = "Insufficient verified repayment history to determine a trend; no overdue installments detected."

    # Deterministic Classification & Precedence:
    # 1. AT_RISK -> 2. INSUFFICIENT_DATA -> 3. ATTENTION_REQUIRED -> 4. HEALTHY
    reasons: list[str] = []
    missing_core = (
        original_principal is None
        or original_principal < Decimal("0.00")
        or current_outstanding is None
        or current_outstanding < Decimal("0.00")
        or annual_rate is None
        or annual_rate < Decimal("0.00")
    )
    missing_active_schedule = (
        loan_status == "ACTIVE"
        and (current_outstanding is None or current_outstanding > Decimal("0.00"))
        and active_schedule is None
    )

    if overdue_count > 0 or loan_status in {"DEFAULTED", "DELINQUENT", "NPA"}:
        classification = "AT_RISK"
        if overdue_count > 0:
            reasons.append(
                f"{overdue_count} overdue installment(s) totaling ₹{_money_str(overdue_amount)} require immediate payment."
            )
        if loan_status in {"DEFAULTED", "DELINQUENT", "NPA"}:
            reasons.append(f"Loan status is {loan_status}.")
        recommended_action = "Review and pay the overdue installment(s) promptly to restore regular repayment standing."
    elif missing_core or missing_active_schedule or bool(data_quality_warnings):
        classification = "INSUFFICIENT_DATA"
        if missing_core:
            reasons.append("Core loan financial fields (principal, outstanding balance, or interest rate) are missing or invalid.")
        if missing_active_schedule:
            reasons.append("No active repayment schedule is persisted for this active loan.")
        for warn in data_quality_warnings:
            reasons.append(warn)
        recommended_action = (
            "Generate a repayment schedule on the Loans page."
            if missing_active_schedule and not data_quality_warnings
            else "Verify loan and schedule records before relying on projected figures."
        )
    else:
        attention_reasons: list[str] = []
        due_dt_obj = _parse_iso_date_safe(effective_next_due_date)
        if loan_status == "ACTIVE" and due_dt_obj is not None:
            days_until = (due_dt_obj - ref_date).days
            if 0 <= days_until <= UPCOMING_DUE_SOON_DAYS:
                attention_reasons.append(
                    f"Next EMI of ₹{_money_str(next_emi_amount)} is due within {days_until} day(s) ({effective_next_due_date})."
                )
        if (
            interest_to_principal_ratio_pct is not None
            and (interest_to_principal_ratio_pct / Decimal("100")) > HIGH_INTEREST_BURDEN_RATIO
        ):
            attention_reasons.append(
                f"Projected remaining interest is {interest_to_principal_ratio_pct}% of current outstanding principal."
            )
        if (
            loan_status == "ACTIVE"
            and monthly_income is not None
            and monthly_income > Decimal("0.00")
            and monthly_emi is not None
        ):
            single_emi_pct = (monthly_emi / monthly_income * Decimal("100")).quantize(QUANT_2, rounding=ROUND_HALF_UP)
            if single_emi_pct > HIGH_EMI_INCOME_PCT:
                attention_reasons.append(
                    f"This loan's monthly EMI represents {single_emi_pct}% of verified monthly income."
                )

        if attention_reasons:
            classification = "ATTENTION_REQUIRED"
            reasons.extend(attention_reasons)
            recommended_action = "Monitor upcoming EMI due dates and ensure sufficient balance in your repayment account."
        else:
            classification = "HEALTHY"
            if loan_status == "CLOSED":
                reasons.append("Loan is closed with zero outstanding principal and no overdue installments.")
                recommended_action = "No action required; retain payment records for your files."
            else:
                reasons.append("No overdue installments detected and repayment schedule is active and consistent.")
                recommended_action = "Continue timely monthly EMI payments."

    return {
        "loan_ref": loan_ref,
        "loan_type": loan_type,
        "loan_status": loan_status,
        "overview": {
            "loan_type": loan_type,
            "loan_ref": loan_ref,
            "original_principal": _money_str(original_principal),
            "current_outstanding_principal": _money_str(current_outstanding),
            "annual_interest_rate": _money_str(annual_rate),
            "original_tenure_months": original_tenure,
            "remaining_tenure_months": remaining_tenure,
            "monthly_emi": _money_str(monthly_emi),
            "loan_status": loan_status,
            "loan_start_date": None,
            "next_emi_due_date": effective_next_due_date,
            "completion_date": completion_date,
            "repayment_schedule_status": active_schedule["schedule_status"] if active_schedule else "NOT_GENERATED",
            "schedule_ref": active_schedule["schedule_ref"] if active_schedule else None,
        },
        "repayment_progress": {
            "total_installments": total_installments,
            "paid_installments": paid_count,
            "remaining_scheduled_installments": scheduled_count,
            "overdue_installments": overdue_count,
            "waived_installments": waived_count,
            "repayment_completion_pct": _money_str(repayment_completion_pct),
            "principal_repaid": _money_str(principal_repaid),
            "principal_repaid_basis": "historical_actual",
            "principal_outstanding": _money_str(current_outstanding),
            "principal_outstanding_basis": "current_outstanding",
            "interest_paid": _money_str(interest_paid),
            "interest_paid_basis": "historical_actual",
            "scheduled_future_interest": _money_str(remaining_projected_interest) if active_schedule else None,
            "scheduled_future_interest_basis": "scheduled_projection",
        },
        "interest_burden": {
            "original_estimated_total_interest": _money_str(original_estimated_total_interest),
            "original_estimated_total_interest_basis": "estimated_scenario" if original_estimated_total_interest is not None else None,
            "interest_paid_to_date": _money_str(interest_paid),
            "interest_paid_to_date_basis": "historical_actual",
            "remaining_projected_interest": _money_str(remaining_projected_interest) if active_schedule else None,
            "remaining_projected_interest_basis": "scheduled_projection",
            "total_estimated_interest_remaining_schedule": _money_str(total_estimated_remaining_schedule_interest),
            "total_estimated_interest_remaining_schedule_basis": "scheduled_projection",
            "interest_to_principal_ratio_pct": _money_str(interest_to_principal_ratio_pct),
        },
        "upcoming_obligations": {
            "next_due_installment_number": int(next_due_installment["installment_number"]) if next_due_installment else None,
            "next_due_date": effective_next_due_date,
            "next_emi_amount": _money_str(next_emi_amount),
            "upcoming_emis_count": upcoming_emis_count,
            "next_30_days_obligation": _money_str(next_30d_obligation),
            "next_90_days_obligation": _money_str(next_90d_obligation),
            "overdue_amount": _money_str(overdue_amount),
            "upcoming_due_dates": upcoming_due_dates,
            "obligations_basis": "scheduled_projection",
        },
        "repayment_reliability": {
            "status": reliability_status,
            "summary": reliability_summary,
            "paid_installments_observed": paid_count,
            "overdue_installments_observed": overdue_count,
        },
        "health": {
            "classification": classification,
            "reasons": reasons,
            "supporting_metrics": {
                "current_outstanding_principal": _money_str(current_outstanding),
                "repayment_completion_pct": _money_str(repayment_completion_pct),
                "principal_repaid": _money_str(principal_repaid),
                "interest_paid": _money_str(interest_paid),
                "remaining_projected_interest": _money_str(remaining_projected_interest) if active_schedule else None,
                "overdue_installments": overdue_count,
                "overdue_amount": _money_str(overdue_amount),
            },
            "data_limitations": data_limitations,
            "data_quality_warnings": data_quality_warnings,
            "recommended_next_action": recommended_action,
        },
    }


def get_loan_health(
    customer_ref: int | str,
    loan_ref: str,
    *,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Compute read-only health analysis for a single owned loan."""
    customer_id, profile = _resolve_customer_id(customer_ref)
    ref_date = as_of_date or datetime.now(timezone.utc).date()
    monthly_income = _dec(profile.get("monthly_income")) if profile else None

    conn = get_connection()
    try:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            raise LoanHealthNotFoundError("Loan not found.")
        if monthly_income is None:
            row = conn.execute(
                "SELECT monthly_income FROM customers WHERE customer_id = ?",
                (customer_id,),
            ).fetchone()
            monthly_income = _dec(row["monthly_income"]) if row else None
        analysis = _analyze_single_loan_conn(conn, loan, monthly_income=monthly_income, ref_date=ref_date)
        return {
            "as_of_date": ref_date.isoformat(),
            "loan": analysis,
        }
    finally:
        conn.close()


def get_portfolio_loan_health(
    customer_ref: int | str,
    *,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Compute read-only aggregated and per-loan health analysis for the authenticated customer."""
    customer_id, profile = _resolve_customer_id(customer_ref)
    ref_date = as_of_date or datetime.now(timezone.utc).date()
    monthly_income = _dec(profile.get("monthly_income")) if profile else None

    conn = get_connection()
    try:
        if monthly_income is None:
            row = conn.execute(
                "SELECT monthly_income FROM customers WHERE customer_id = ?",
                (customer_id,),
            ).fetchone()
            monthly_income = _dec(row["monthly_income"]) if row else None
        loans = _fetch_customer_loans_conn(conn, customer_id)
        loan_analyses = [
            _analyze_single_loan_conn(conn, loan, monthly_income=monthly_income, ref_date=ref_date)
            for loan in loans
        ]
    finally:
        conn.close()

    total_outstanding = Decimal("0.00")
    total_original_principal = Decimal("0.00")
    total_monthly_emi = Decimal("0.00")
    total_overdue = Decimal("0.00")
    total_principal_repaid = Decimal("0.00")
    total_interest_paid = Decimal("0.00")
    total_remaining_projected_interest = Decimal("0.00")
    total_next_30d = Decimal("0.00")
    total_next_90d = Decimal("0.00")
    total_installments = 0
    total_paid_installments = 0
    active_loans_count = 0
    has_any_active_schedule = False
    all_warnings: list[str] = []

    for item in loan_analyses:
        ov = item["overview"]
        prog = item["repayment_progress"]
        ob = item["upcoming_obligations"]
        is_active = ov["loan_status"] == "ACTIVE"
        if is_active:
            active_loans_count += 1
            total_monthly_emi += _dec(ov.get("monthly_emi"), Decimal("0.00")) or Decimal("0.00")
        total_outstanding += _dec(ov.get("current_outstanding_principal"), Decimal("0.00")) or Decimal("0.00")
        total_original_principal += _dec(ov.get("original_principal"), Decimal("0.00")) or Decimal("0.00")
        total_overdue += _dec(ob.get("overdue_amount"), Decimal("0.00")) or Decimal("0.00")
        total_principal_repaid += _dec(prog.get("principal_repaid"), Decimal("0.00")) or Decimal("0.00")
        total_interest_paid += _dec(prog.get("interest_paid"), Decimal("0.00")) or Decimal("0.00")
        if prog.get("scheduled_future_interest") is not None:
            has_any_active_schedule = True
            total_remaining_projected_interest += (
                _dec(prog["scheduled_future_interest"], Decimal("0.00")) or Decimal("0.00")
            )
        total_next_30d += _dec(ob.get("next_30_days_obligation"), Decimal("0.00")) or Decimal("0.00")
        total_next_90d += _dec(ob.get("next_90_days_obligation"), Decimal("0.00")) or Decimal("0.00")
        total_installments += int(prog["total_installments"])
        total_paid_installments += int(prog["paid_installments"])
        for w in item["health"]["data_quality_warnings"]:
            all_warnings.append(f"{ov['loan_type']} ({ov['loan_ref']}): {w}")

    if total_installments > 0:
        combined_completion_pct = (
            Decimal(total_paid_installments) / Decimal(total_installments) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
    elif total_original_principal > Decimal("0.00") and total_outstanding <= total_original_principal:
        combined_completion_pct = (
            (total_original_principal - total_outstanding) / total_original_principal * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
    else:
        combined_completion_pct = Decimal("0.00")

    # Monthly EMI affordability indicator (Section 7)
    if monthly_income is not None and monthly_income > Decimal("0.00"):
        emi_to_income_pct = (
            total_monthly_emi / monthly_income * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        if emi_to_income_pct > CRITICAL_EMI_INCOME_PCT:
            affordability_status = "AT_RISK"
        elif emi_to_income_pct > HIGH_EMI_INCOME_PCT:
            affordability_status = "ATTENTION_REQUIRED"
        else:
            affordability_status = "HEALTHY"
        affordability = {
            "status": affordability_status,
            "verified_monthly_income": _money_str(monthly_income),
            "total_monthly_emi_commitments": _money_str(total_monthly_emi),
            "emi_to_income_ratio_pct": _money_str(emi_to_income_pct),
            "disclaimer": AFFORDABILITY_DISCLAIMER,
        }
    else:
        affordability = {
            "status": "INSUFFICIENT_DATA",
            "verified_monthly_income": None,
            "total_monthly_emi_commitments": _money_str(total_monthly_emi),
            "emi_to_income_ratio_pct": None,
            "disclaimer": (
                "Verified monthly income is unavailable; EMI-to-income ratio cannot be computed. "
                + AFFORDABILITY_DISCLAIMER
            ),
        }

    # Overall portfolio classification using deterministic precedence
    per_classes = [item["health"]["classification"] for item in loan_analyses]
    overall_reasons: list[str] = []
    if not loan_analyses:
        overall_class = "INSUFFICIENT_DATA"
        overall_reasons.append("No loans are recorded for this customer.")
        overall_action = "No loan accounts found."
    elif "AT_RISK" in per_classes:
        overall_class = "AT_RISK"
        overall_reasons.append(
            f"One or more loans have overdue installments totaling ₹{_money_str(total_overdue)}."
        )
        overall_action = "Prioritize clearing overdue loan installments."
    elif "INSUFFICIENT_DATA" in per_classes:
        overall_class = "INSUFFICIENT_DATA"
        overall_reasons.append("One or more loans are missing an active repayment schedule or have data-quality warnings.")
        overall_action = "Generate missing repayment schedules on the Loans page."
    elif "ATTENTION_REQUIRED" in per_classes or affordability["status"] in {"ATTENTION_REQUIRED", "AT_RISK"}:
        overall_class = "ATTENTION_REQUIRED"
        if "ATTENTION_REQUIRED" in per_classes:
            overall_reasons.append("One or more loans have upcoming due dates or elevated interest burden requiring monitoring.")
        if affordability["status"] in {"ATTENTION_REQUIRED", "AT_RISK"}:
            overall_reasons.append(
                f"Combined monthly EMI commitments are {affordability['emi_to_income_ratio_pct']}% of verified monthly income."
            )
        overall_action = "Monitor upcoming EMI due dates and maintain sufficient account balance."
    else:
        overall_class = "HEALTHY"
        overall_reasons.append("All loans have no overdue installments and consistent repayment records.")
        overall_action = "Continue timely monthly EMI payments."

    return {
        "as_of_date": ref_date.isoformat(),
        "overall_classification": overall_class,
        "reasons": overall_reasons,
        "recommended_next_action": overall_action,
        "data_quality_warnings": all_warnings,
        "multi_loan_overview": {
            "total_loans": len(loan_analyses),
            "active_loans": active_loans_count,
            "total_outstanding_principal": _money_str(total_outstanding),
            "total_monthly_emi_commitments": _money_str(total_monthly_emi),
            "total_overdue_amount": _money_str(total_overdue),
            "total_principal_repaid": _money_str(total_principal_repaid),
            "total_interest_paid": _money_str(total_interest_paid),
            "total_remaining_projected_interest": _money_str(total_remaining_projected_interest) if has_any_active_schedule else None,
            "combined_repayment_completion_pct": _money_str(combined_completion_pct),
            "total_projected_next_30_days": _money_str(total_next_30d),
            "total_projected_next_90_days": _money_str(total_next_90d),
        },
        "affordability_indicator": affordability,
        "loans": loan_analyses,
    }

