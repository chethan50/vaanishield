"""Read-only, deterministic Repayment Intelligence service (Loan Management Phase 3B)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from services.banking_service import _ensure_loan_public_ref, _resolve_customer_loan
from services.database import get_connection
from services.loan_health_service import (
    CRITICAL_EMI_INCOME_PCT,
    HIGH_EMI_INCOME_PCT,
    LoanHealthNotFoundError,
    OUTSTANDING_TOLERANCE,
    QUANT_2,
    _dec,
    _fetch_customer_loans_conn,
    _money_str,
    _parse_iso_date_safe,
    _resolve_customer_id,
)
from services.loan_schedule_service import _effective_installment_status


MODERATE_EMI_INCOME_PCT = Decimal("25.00")
HIGH_CLUSTER_CONCENTRATION_EMI_PCT = Decimal("35.00")
CLUSTER_WINDOW_DAYS = 7
MAX_DAYS_OVERDUE_CRITICAL = 30
INTELLIGENCE_DISCLAIMER = (
    "Repayment intelligence is a read-only analytical summary based on verified loan and repayment records. "
    "It does not infer income from balances, generate credit scores or default probabilities, or execute payments."
)


class RepaymentIntelligenceError(ValueError):
    """Base error for repayment intelligence analysis."""


class RepaymentIntelligenceNotFoundError(LookupError):
    """Customer or loan not found."""


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _load_active_schedule_and_rows(conn, loan_id: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    has_sched = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_repayment_schedules'"
        ).fetchone()
    )
    has_rep = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='loan_repayments'"
        ).fetchone()
    )
    if not (has_sched and has_rep):
        return None, []

    sched = conn.execute(
        """
        SELECT schedule_id, schedule_ref, schedule_version, schedule_status,
               monthly_emi AS emi_amount, principal_amount, remaining_tenure_months
        FROM loan_repayment_schedules
        WHERE loan_id = ? AND schedule_status = 'ACTIVE'
        ORDER BY schedule_version DESC, schedule_id DESC
        LIMIT 1
        """,
        (loan_id,),
    ).fetchone()
    if not sched:
        return None, []

    rows = conn.execute(
        """
        SELECT repayment_ref, installment_number, due_date, opening_principal,
               emi_amount, interest_component, principal_component, closing_principal,
               status, paid_amount, paid_at, payment_transaction_ref
        FROM loan_repayments
        WHERE schedule_id = ?
        ORDER BY installment_number ASC
        """,
        (sched["schedule_id"],),
    ).fetchall()
    return dict(sched), [dict(r) for r in rows]


def _validate_explicit_income(monthly_income: Any) -> tuple[Decimal | None, str | None]:
    """Validate optional explicit monthly_income; never infer from deposits or balances."""
    if monthly_income is None or (isinstance(monthly_income, str) and not monthly_income.strip()):
        return None, None
    parsed = _dec(monthly_income)
    if parsed is None:
        return None, "Provided monthly_income could not be parsed as a valid number; income-based ratios omitted."
    if parsed <= Decimal("0.00"):
        return None, "Provided monthly_income must be greater than 0.00; income-based ratios omitted."
    return parsed, None


def _analyze_loan_records(
    conn,
    loan: dict[str, Any],
    ref_date: date,
) -> dict[str, Any]:
    loan_id = int(loan["loan_id"])
    loan_ref = loan.get("loan_ref") or _ensure_loan_public_ref(conn, loan_id)
    loan_status = str(loan.get("status") or "ACTIVE").upper()
    is_active = loan_status == "ACTIVE"

    sched, rows = _load_active_schedule_and_rows(conn, loan_id)
    warnings: list[str] = []
    estimates: list[str] = []

    # Determine monthly EMI & source
    monthly_emi = Decimal("0.00")
    emi_source = "none"
    if is_active:
        if sched is not None:
            sched_emi = _dec(sched.get("emi_amount"), Decimal("0.00"))
            monthly_emi = sched_emi if sched_emi is not None else Decimal("0.00")
            emi_source = "active_schedule"
        else:
            fallback_emi = _dec(loan.get("monthly_emi"))
            if fallback_emi is not None and fallback_emi > Decimal("0.00"):
                monthly_emi = fallback_emi
                emi_source = "loan_record_fallback"
                estimates.append(
                    f"Monthly EMI for {loan_ref} (INR {_money_str(monthly_emi)}) is taken from the loan record fallback because no active repayment schedule exists."
                )
            else:
                emi_source = "missing"
            warnings.append(
                f"Active loan {loan_ref} has no active repayment schedule; upcoming obligation and on-time rate calculations are incomplete."
            )

    upcoming_rows: list[dict[str, Any]] = []
    overdue_rows: list[dict[str, Any]] = []
    paid_on_time = 0
    paid_late = 0
    paid_unverified_ts = 0
    paid_total_count = 0
    verified_paid_amount = Decimal("0.00")
    paid_chronological: list[tuple[date, date, bool]] = []  # (paid_dt, due_dt, is_on_time)

    remaining_schedule_principal = Decimal("0.00")

    for row in rows:
        raw_status = str(row.get("status") or "SCHEDULED").upper()
        eff_status = _effective_installment_status(
            raw_status,
            str(row.get("due_date") or ""),
            row.get("paid_at"),
            ref_date,
        )
        due_dt = _parse_iso_date_safe(row.get("due_date"))
        emi_amt = _dec(row.get("emi_amount"), Decimal("0.00")) or Decimal("0.00")
        prin_comp = _dec(row.get("principal_component"), Decimal("0.00")) or Decimal("0.00")

        if raw_status == "PAID":
            paid_total_count += 1
            paid_amt = _dec(row.get("paid_amount"))
            if paid_amt is None or not row.get("payment_transaction_ref"):
                warnings.append(
                    f"Loan {loan_ref} installment #{row['installment_number']} is marked PAID without complete payment_transaction_ref or paid_amount."
                )
            else:
                verified_paid_amount += paid_amt
                if (paid_amt - emi_amt).copy_abs() > OUTSTANDING_TOLERANCE:
                    warnings.append(
                        f"Loan {loan_ref} installment #{row['installment_number']} paid_amount (INR {_money_str(paid_amt)}) differs from scheduled EMI (INR {_money_str(emi_amt)})."
                    )

            paid_dt = _parse_iso_date_safe(row.get("paid_at"))
            if paid_dt is None or due_dt is None:
                paid_unverified_ts += 1
                warnings.append(
                    f"Loan {loan_ref} installment #{row['installment_number']} is marked PAID without a valid paid_at or due_date timestamp."
                )
            elif paid_dt <= due_dt:
                paid_on_time += 1
                paid_chronological.append((paid_dt, due_dt, True))
            else:
                paid_late += 1
                paid_chronological.append((paid_dt, due_dt, False))
        elif raw_status == "WAIVED":
            continue
        else:
            remaining_schedule_principal += prin_comp
            if eff_status == "OVERDUE" and due_dt is not None:
                days_late = max(0, (ref_date - due_dt).days)
                overdue_rows.append(
                    {
                        "loan_ref": loan_ref,
                        "repayment_ref": row.get("repayment_ref"),
                        "installment_number": int(row["installment_number"]),
                        "due_date": due_dt,
                        "emi_amount": emi_amt,
                        "days_overdue": days_late,
                    }
                )
            elif due_dt is not None:
                upcoming_rows.append(
                    {
                        "loan_ref": loan_ref,
                        "repayment_ref": row.get("repayment_ref"),
                        "installment_number": int(row["installment_number"]),
                        "due_date": due_dt,
                        "emi_amount": emi_amt,
                    }
                )

    if sched is not None:
        recorded_out = _dec(loan.get("outstanding_amount"), Decimal("0.00")) or Decimal("0.00")
        if (recorded_out - remaining_schedule_principal).copy_abs() > OUTSTANDING_TOLERANCE:
            warnings.append(
                f"Loan {loan_ref} recorded outstanding_amount (INR {_money_str(recorded_out)}) differs from active schedule remaining principal (INR {_money_str(remaining_schedule_principal)})."
            )

    return {
        "loan_ref": loan_ref,
        "loan_type": str(loan.get("loan_type") or "LOAN"),
        "status": loan_status,
        "is_active": is_active,
        "monthly_emi": monthly_emi,
        "emi_source": emi_source,
        "has_schedule": sched is not None,
        "upcoming_rows": upcoming_rows,
        "overdue_rows": overdue_rows,
        "paid_total_count": paid_total_count,
        "paid_on_time": paid_on_time,
        "paid_late": paid_late,
        "paid_unverified_ts": paid_unverified_ts,
        "verified_paid_amount": verified_paid_amount,
        "paid_chronological": paid_chronological,
        "warnings": warnings,
        "estimates": estimates,
    }


def _build_emi_clusters(upcoming_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Identify 7-day rolling windows within 90 days where >= 2 installments cluster."""
    if len(upcoming_rows) < 2:
        return []
    ordered = sorted(upcoming_rows, key=lambda r: (r["due_date"], r["loan_ref"], r["installment_number"]))
    clusters: list[dict[str, Any]] = []
    emitted_member_sets: list[frozenset[tuple[str, int]]] = []

    for idx, anchor in enumerate(ordered):
        start_dt = anchor["due_date"]
        end_limit = start_dt + timedelta(days=CLUSTER_WINDOW_DAYS)
        members = [r for r in ordered[idx:] if r["due_date"] <= end_limit]
        if len(members) >= 2:
            member_keys = frozenset((str(m["loan_ref"]), int(m["installment_number"])) for m in members)
            if any(member_keys <= prev for prev in emitted_member_sets):
                continue
            emitted_member_sets.append(member_keys)
            actual_end = max(m["due_date"] for m in members)
            total_amt = sum((m["emi_amount"] for m in members), Decimal("0.00"))
            loan_refs = sorted({m["loan_ref"] for m in members})
            clusters.append(
                {
                    "window_start": start_dt.isoformat(),
                    "window_end": actual_end.isoformat(),
                    "installment_count": len(members),
                    "distinct_loan_count": len(loan_refs),
                    "loan_refs": loan_refs,
                    "total_amount": _money_str(total_amt),
                }
            )
    return clusters


def _compute_streak(chronological_flags: list[bool]) -> int:
    streak = 0
    for flag in reversed(chronological_flags):
        if flag:
            streak += 1
        else:
            break
    return streak


def _build_intelligence_payload(
    *,
    scope: str,
    target_loan_ref: str | None,
    loan_analyses: list[dict[str, Any]],
    ref_date: date,
    monthly_income: Any,
) -> dict[str, Any]:
    valid_income, income_note = _validate_explicit_income(monthly_income)

    warnings: list[str] = []
    estimates: list[str] = []
    for item in loan_analyses:
        warnings.extend(item["warnings"])
        estimates.extend(item["estimates"])
    if income_note:
        warnings.append(income_note)

    active_loans = [a for a in loan_analyses if a["is_active"]]
    closed_loans = [a for a in loan_analyses if not a["is_active"]]

    # 1. Monthly EMI burden
    total_monthly_emi = sum((a["monthly_emi"] for a in active_loans), Decimal("0.00"))
    sched_count = sum(1 for a in active_loans if a["emi_source"] == "active_schedule")
    fallback_count = sum(1 for a in active_loans if a["emi_source"] == "loan_record_fallback")
    missing_emi_count = sum(1 for a in active_loans if a["emi_source"] == "missing")
    per_loan_emi = [
        {
            "loan_ref": a["loan_ref"],
            "loan_type": a["loan_type"],
            "status": a["status"],
            "monthly_emi": _money_str(a["monthly_emi"]),
            "emi_source": a["emi_source"],
        }
        for a in active_loans
    ]

    # 2. Upcoming obligations across 30, 60, 90 days
    all_upcoming: list[dict[str, Any]] = []
    all_overdue: list[dict[str, Any]] = []
    for a in loan_analyses:
        all_upcoming.extend(a["upcoming_rows"])
        all_overdue.extend(a["overdue_rows"])

    all_upcoming.sort(key=lambda r: (r["due_date"], r["loan_ref"], r["installment_number"]))
    all_overdue.sort(key=lambda r: (r["due_date"], r["loan_ref"], r["installment_number"]))

    def _within_days(days: int) -> tuple[int, Decimal]:
        cutoff = ref_date + timedelta(days=days)
        rows = [r for r in all_upcoming if ref_date <= r["due_date"] <= cutoff]
        return len(rows), sum((r["emi_amount"] for r in rows), Decimal("0.00"))

    due_30_cnt, due_30_amt = _within_days(30)
    due_60_cnt, due_60_amt = _within_days(60)
    due_90_cnt, due_90_amt = _within_days(90)
    upcoming_90_rows = [r for r in all_upcoming if ref_date <= r["due_date"] <= ref_date + timedelta(days=90)]

    next_due = all_upcoming[0] if all_upcoming else None

    # 3. Repayment concentration & clusters
    clusters = _build_emi_clusters(upcoming_90_rows)
    monthly_buckets: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "amount": Decimal("0.00")})
    for r in upcoming_90_rows:
        ym = r["due_date"].strftime("%Y-%m")
        monthly_buckets[ym]["count"] += 1
        monthly_buckets[ym]["amount"] += r["emi_amount"]

    monthly_breakdown = []
    for ym in sorted(monthly_buckets.keys()):
        b = monthly_buckets[ym]
        share_pct = (
            ((b["amount"] / due_90_amt) * Decimal("100")).quantize(QUANT_2, rounding=ROUND_HALF_UP)
            if due_90_amt > Decimal("0.00")
            else Decimal("0.00")
        )
        monthly_breakdown.append(
            {
                "month": ym,
                "installment_count": b["count"],
                "total_amount": _money_str(b["amount"]),
                "share_of_90d_pct": _money_str(share_pct),
            }
        )

    largest_loan_ref = None
    largest_loan_share_pct = Decimal("0.00")
    if active_loans and total_monthly_emi > Decimal("0.00"):
        top_loan = max(active_loans, key=lambda a: a["monthly_emi"])
        largest_loan_ref = top_loan["loan_ref"]
        largest_loan_share_pct = (
            (top_loan["monthly_emi"] / total_monthly_emi) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)

    if not upcoming_90_rows and not active_loans:
        concentration_level = "NONE"
    elif clusters or (len(active_loans) > 1 and largest_loan_share_pct >= Decimal("70.00")):
        concentration_level = "HIGH"
    elif monthly_breakdown and max(Decimal(m["share_of_90d_pct"]) for m in monthly_breakdown) >= Decimal("45.00"):
        concentration_level = "MODERATE"
    else:
        concentration_level = "LOW"

    # 4. Overdue installments
    accumulated_overdue = sum((r["emi_amount"] for r in all_overdue), Decimal("0.00"))
    overdue_count = len(all_overdue)
    affected_overdue_refs = sorted({r["loan_ref"] for r in all_overdue})
    oldest_overdue_date = all_overdue[0]["due_date"].isoformat() if all_overdue else None
    max_days_overdue = max((r["days_overdue"] for r in all_overdue), default=0)

    # 5. On-time repayment rate & 6. Historical consistency
    paid_total = sum(a["paid_total_count"] for a in loan_analyses)
    on_time_total = sum(a["paid_on_time"] for a in loan_analyses)
    late_total = sum(a["paid_late"] for a in loan_analyses)
    unverified_ts_total = sum(a["paid_unverified_ts"] for a in loan_analyses)
    verified_paid_total_amt = sum((a["verified_paid_amount"] for a in loan_analyses), Decimal("0.00"))

    rate_denom = on_time_total + late_total + overdue_count
    if rate_denom > 0:
        on_time_rate_pct = (
            (Decimal(on_time_total) / Decimal(rate_denom)) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        rate_status = "VERIFIED"
    else:
        on_time_rate_pct = None
        rate_status = "INSUFFICIENT_DATA"

    combined_chronological = sorted(
        (entry for a in loan_analyses for entry in a["paid_chronological"]),
        key=lambda item: (item[0], item[1]),
    )
    streak = _compute_streak([item[2] for item in combined_chronological])

    if overdue_count > 0:
        consistency_status = "DELINQUENT"
        consistency_summary = (
            f"{overdue_count} installment(s) totaling INR {_money_str(accumulated_overdue)} are currently overdue."
        )
    elif rate_denom == 0:
        consistency_status = "INSUFFICIENT_DATA"
        consistency_summary = "No verified paid or overdue installment records are available yet."
    elif late_total > 0:
        consistency_status = "IRREGULAR"
        consistency_summary = (
            f"{on_time_total} on-time and {late_total} late payment(s) recorded; current on-time streak is {streak}."
        )
    else:
        consistency_status = "CONSISTENT"
        consistency_summary = (
            f"All {on_time_total} verified paid installment(s) were settled on or before their due dates."
        )

    # 8. Explicit-income-based ratios
    if valid_income is not None:
        emi_to_income_pct = (
            (total_monthly_emi / valid_income) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        due_30_to_income_pct = (
            (due_30_amt / valid_income) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        overdue_to_income_pct = (
            (accumulated_overdue / valid_income) * Decimal("100")
        ).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        income_ratios = {
            "status": "AVAILABLE",
            "provided_monthly_income": _money_str(valid_income),
            "emi_to_income_pct": _money_str(emi_to_income_pct),
            "due_30d_to_income_pct": _money_str(due_30_to_income_pct),
            "overdue_to_income_pct": _money_str(overdue_to_income_pct),
            "income_inferred_from_balances": False,
        }
    else:
        emi_to_income_pct = None
        income_ratios = {
            "status": "INSUFFICIENT_DATA",
            "provided_monthly_income": None,
            "emi_to_income_pct": None,
            "due_30d_to_income_pct": None,
            "overdue_to_income_pct": None,
            "income_inferred_from_balances": False,
            "note": income_note or "Valid explicit monthly_income was not provided; income-based ratios are omitted.",
        }

    # 7. Financial pressure assessment
    pressure_reasons: list[str] = []
    if not loan_analyses:
        pressure_level = "LOW"
        pressure_reasons.append("No loans are on record for this customer.")
    elif (overdue_count >= 2) or (accumulated_overdue > Decimal("0.00") and max_days_overdue >= MAX_DAYS_OVERDUE_CRITICAL) or (
        emi_to_income_pct is not None and emi_to_income_pct >= CRITICAL_EMI_INCOME_PCT
    ):
        pressure_level = "CRITICAL"
        if overdue_count > 0:
            pressure_reasons.append(
                f"{overdue_count} overdue installment(s) totaling INR {_money_str(accumulated_overdue)} (oldest {max_days_overdue} day(s) past due)."
            )
        if emi_to_income_pct is not None and emi_to_income_pct >= CRITICAL_EMI_INCOME_PCT:
            pressure_reasons.append(
                f"Monthly EMI burden is {_money_str(emi_to_income_pct)}% of stated monthly income (critical threshold >= {_money_str(CRITICAL_EMI_INCOME_PCT)}%)."
            )
    elif overdue_count >= 1 or (emi_to_income_pct is not None and emi_to_income_pct >= HIGH_EMI_INCOME_PCT) or (
        clusters and emi_to_income_pct is not None and emi_to_income_pct >= HIGH_CLUSTER_CONCENTRATION_EMI_PCT
    ):
        pressure_level = "HIGH"
        if overdue_count >= 1:
            pressure_reasons.append(
                f"{overdue_count} overdue installment(s) totaling INR {_money_str(accumulated_overdue)} require immediate attention."
            )
        if emi_to_income_pct is not None and emi_to_income_pct >= HIGH_EMI_INCOME_PCT:
            pressure_reasons.append(
                f"Monthly EMI burden is {_money_str(emi_to_income_pct)}% of stated monthly income (high threshold >= {_money_str(HIGH_EMI_INCOME_PCT)}%)."
            )
        if clusters:
            pressure_reasons.append(
                f"{len(clusters)} upcoming EMI cluster(s) identified within 90 days."
            )
    elif active_loans and sched_count == 0 and valid_income is None and overdue_count == 0:
        pressure_level = "INSUFFICIENT_DATA"
        pressure_reasons.append(
            "Active loan(s) lack active repayment schedules and no explicit monthly_income was provided."
        )
    elif (emi_to_income_pct is not None and emi_to_income_pct >= MODERATE_EMI_INCOME_PCT) or clusters or late_total > 0:
        pressure_level = "MODERATE"
        if emi_to_income_pct is not None and emi_to_income_pct >= MODERATE_EMI_INCOME_PCT:
            pressure_reasons.append(
                f"Monthly EMI burden is {_money_str(emi_to_income_pct)}% of stated monthly income."
            )
        if clusters:
            pressure_reasons.append(
                f"{len(clusters)} upcoming EMI cluster(s) fall within {CLUSTER_WINDOW_DAYS}-day windows."
            )
        if late_total > 0:
            pressure_reasons.append(f"{late_total} historical installment(s) were paid after their due date.")
    else:
        pressure_level = "LOW"
        pressure_reasons.append("No overdue installments and no elevated repayment pressure indicators detected.")

    # 10. Evidence-based recommendations
    recommendations: list[dict[str, Any]] = []
    if overdue_count > 0:
        recommendations.append(
            {
                "code": "CLEAR_OVERDUE_FIRST",
                "priority": "HIGH",
                "category": "OVERDUE_REMEDIATION",
                "title": "Prioritize overdue EMI settlement",
                "rationale": (
                    f"Settle {overdue_count} overdue installment(s) totaling INR {_money_str(accumulated_overdue)} "
                    f"across {', '.join(affected_overdue_refs)} before upcoming regular dues."
                ),
                "based_on": "VERIFIED_FACTS",
            }
        )
    if clusters:
        first_c = clusters[0]
        recommendations.append(
            {
                "code": "BUFFER_FOR_EMI_CLUSTER",
                "priority": "MEDIUM",
                "category": "LIQUIDITY_PLANNING",
                "title": "Prepare liquidity for clustered EMI due dates",
                "rationale": (
                    f"{first_c['installment_count']} installments totaling INR {first_c['total_amount']} "
                    f"fall due between {first_c['window_start']} and {first_c['window_end']}."
                ),
                "based_on": "VERIFIED_FACTS",
            }
        )
    if emi_to_income_pct is not None and emi_to_income_pct >= HIGH_EMI_INCOME_PCT:
        recommendations.append(
            {
                "code": "MONITOR_DEBT_TO_INCOME",
                "priority": "HIGH",
                "category": "BUDGET_DISCIPLINE",
                "title": "Avoid adding new fixed monthly obligations",
                "rationale": (
                    f"Active monthly EMIs (INR {_money_str(total_monthly_emi)}) consume {_money_str(emi_to_income_pct)}% "
                    f"of stated monthly income (INR {_money_str(valid_income)})."
                ),
                "based_on": "VERIFIED_FACTS_AND_ESTIMATES" if fallback_count > 0 else "VERIFIED_FACTS",
            }
        )
    unscheduled_active = [a["loan_ref"] for a in active_loans if not a["has_schedule"]]
    if unscheduled_active:
        recommendations.append(
            {
                "code": "GENERATE_MISSING_SCHEDULES",
                "priority": "MEDIUM",
                "category": "DATA_COMPLETENESS",
                "title": "Generate repayment schedules for unscheduled active loans",
                "rationale": (
                    f"Generate active repayment schedules for {', '.join(unscheduled_active)} to enable exact due-date and on-time rate tracking."
                ),
                "based_on": "VERIFIED_FACTS",
            }
        )
    if not recommendations:
        recommendations.append(
            {
                "code": "MAINTAIN_SCHEDULED_REPAYMENTS",
                "priority": "LOW",
                "category": "MAINTENANCE",
                "title": "Continue on-schedule repayments" if active_loans else "No active repayment actions required",
                "rationale": (
                    f"Upcoming 30-day obligations total INR {_money_str(due_30_amt)} across {due_30_cnt} installment(s) with zero overdue balances."
                    if active_loans
                    else "No active loans are present in this portfolio."
                ),
                "based_on": "VERIFIED_FACTS",
            }
        )

    # 11. Epistemic separation: verified_facts vs estimates
    verified_facts: list[str] = [
        f"Evaluated {len(loan_analyses)} loan(s) ({len(active_loans)} active, {len(closed_loans)} non-active) as of {ref_date.isoformat()}.",
        f"Upcoming scheduled obligations: INR {_money_str(due_30_amt)} (30d, {due_30_cnt} inst), INR {_money_str(due_60_amt)} (60d, {due_60_cnt} inst), INR {_money_str(due_90_amt)} (90d, {due_90_cnt} inst).",
        f"Overdue obligations: {overdue_count} installment(s) totaling INR {_money_str(accumulated_overdue)}.",
        f"Verified paid installments: {paid_total} total ({on_time_total} on-time, {late_total} late, {unverified_ts_total} missing timestamp), verified paid amount INR {_money_str(verified_paid_total_amt)}.",
    ]

    return {
        "scope": scope,
        "loan_ref": target_loan_ref,
        "as_of_date": ref_date.isoformat(),
        "monthly_emi_burden": {
            "active_loan_count": len(active_loans),
            "closed_loan_count": len(closed_loans),
            "total_loans": len(loan_analyses),
            "total_monthly_emi": _money_str(total_monthly_emi),
            "schedule_backed_loans": sched_count,
            "fallback_estimated_loans": fallback_count,
            "missing_emi_loans": missing_emi_count,
            "is_estimate": fallback_count > 0,
            "per_loan_emi": per_loan_emi,
        },
        "upcoming_obligations": {
            "due_30_days_count": due_30_cnt,
            "due_30_days_amount": _money_str(due_30_amt),
            "due_60_days_count": due_60_cnt,
            "due_60_days_amount": _money_str(due_60_amt),
            "due_90_days_count": due_90_cnt,
            "due_90_days_amount": _money_str(due_90_amt),
            "next_due_date": next_due["due_date"].isoformat() if next_due else None,
            "next_due_amount": _money_str(next_due["emi_amount"]) if next_due else None,
        },
        "repayment_concentration": {
            "concentration_level": concentration_level,
            "cluster_window_days": CLUSTER_WINDOW_DAYS,
            "cluster_count": len(clusters),
            "emi_clusters": clusters,
            "monthly_breakdown": monthly_breakdown,
            "largest_loan_ref": largest_loan_ref,
            "largest_loan_emi_share_pct": _money_str(largest_loan_share_pct),
        },
        "overdue_summary": {
            "overdue_installment_count": overdue_count,
            "accumulated_overdue_amount": _money_str(accumulated_overdue),
            "affected_loan_refs": affected_overdue_refs,
            "oldest_overdue_due_date": oldest_overdue_date,
            "max_days_overdue": max_days_overdue,
        },
        "repayment_reliability": {
            "rate_status": rate_status,
            "on_time_repayment_rate_pct": _money_str(on_time_rate_pct),
            "verified_paid_count": paid_total,
            "on_time_paid_count": on_time_total,
            "late_paid_count": late_total,
            "unverified_paid_timestamp_count": unverified_ts_total,
            "currently_overdue_count": overdue_count,
            "credit_score_generated": False,
            "default_probability_generated": False,
        },
        "historical_consistency": {
            "consistency_status": consistency_status,
            "consecutive_on_time_streak": streak,
            "total_verified_paid_amount": _money_str(verified_paid_total_amt),
            "summary": consistency_summary,
        },
        "financial_pressure": {
            "pressure_level": pressure_level,
            "reasons": pressure_reasons,
        },
        "income_ratios": income_ratios,
        "data_quality_warnings": warnings,
        "verified_facts": verified_facts,
        "estimates": estimates,
        "recommendations": recommendations,
        "disclaimer": INTELLIGENCE_DISCLAIMER,
    }


def _resolve_customer_id_safe(customer_ref: int | str) -> tuple[int, dict[str, Any] | None]:
    try:
        return _resolve_customer_id(customer_ref)
    except LoanHealthNotFoundError:
        raise RepaymentIntelligenceNotFoundError("Customer not found.") from None


def get_portfolio_repayment_intelligence(
    customer_ref: int | str,
    *,
    monthly_income: Decimal | float | int | str | None = None,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Compute read-only portfolio repayment intelligence for an authenticated customer."""
    customer_id, _ = _resolve_customer_id_safe(customer_ref)
    ref_date = as_of_date or _today_utc()
    conn = get_connection()
    try:
        loans = _fetch_customer_loans_conn(conn, customer_id)
        analyses = [_analyze_loan_records(conn, loan, ref_date) for loan in loans]
        return _build_intelligence_payload(
            scope="PORTFOLIO",
            target_loan_ref=None,
            loan_analyses=analyses,
            ref_date=ref_date,
            monthly_income=monthly_income,
        )
    finally:
        conn.close()


def get_loan_repayment_intelligence(
    customer_ref: int | str,
    loan_ref: str,
    *,
    monthly_income: Decimal | float | int | str | None = None,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Compute read-only single-loan repayment intelligence scoped to the owning customer."""
    customer_id, _ = _resolve_customer_id_safe(customer_ref)
    ref_date = as_of_date or _today_utc()
    conn = get_connection()
    try:
        resolved = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not resolved:
            raise RepaymentIntelligenceNotFoundError("Loan not found.")
        loans = [l for l in _fetch_customer_loans_conn(conn, customer_id) if int(l["loan_id"]) == int(resolved["loan_id"])]
        if not loans:
            raise RepaymentIntelligenceNotFoundError("Loan not found.")
        analyses = [_analyze_loan_records(conn, loans[0], ref_date)]
        return _build_intelligence_payload(
            scope="SINGLE_LOAN",
            target_loan_ref=analyses[0]["loan_ref"],
            loan_analyses=analyses,
            ref_date=ref_date,
            monthly_income=monthly_income,
        )
    finally:
        conn.close()
