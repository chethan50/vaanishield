"""Dynamic, customer-scoped financial view-model builders for the Streamlit UI."""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any


def _to_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def _round2(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _round1(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _parse_year_month(tx: dict[str, Any]) -> tuple[int, int] | None:
    raw = tx.get("created_at") or tx.get("transaction_date") or tx.get("timestamp")
    if not raw:
        return None
    text = str(raw).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.year, dt.month
    except ValueError:
        pass
    if len(text) >= 7 and text[4] == "-":
        try:
            year = int(text[:4])
            month = int(text[5:7])
            if 1 <= month <= 12:
                return year, month
        except ValueError:
            return None
    return None


def build_monthly_financial_series(transactions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Aggregate recorded SUCCESS transactions into chronological monthly metrics."""
    if not transactions:
        return []

    buckets: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
        lambda: {"income": Decimal("0"), "expenditure": Decimal("0")}
    )

    for tx in transactions:
        if not isinstance(tx, dict):
            continue
        status = str(tx.get("status") or "SUCCESS").strip().upper()
        if status != "SUCCESS":
            continue
        ym = _parse_year_month(tx)
        if ym is None:
            continue
        amount = _to_decimal(tx.get("amount"))
        tx_type = str(tx.get("transaction_type") or "").strip().upper()
        if tx_type == "CREDIT":
            buckets[ym]["income"] += amount
        elif tx_type == "DEBIT":
            buckets[ym]["expenditure"] += amount

    series: list[dict[str, Any]] = []
    prev_exp: Decimal | None = None
    prev_net: Decimal | None = None
    for year, month in sorted(buckets.keys()):
        income = buckets[(year, month)]["income"]
        expenditure = buckets[(year, month)]["expenditure"]
        net_savings = income - expenditure
        if income > 0:
            savings_rate = _round1((net_savings / income) * Decimal("100"))
        else:
            savings_rate = None

        if prev_exp is None:
            mom_change = "Baseline"
            mom_change_pct = None
        elif prev_exp == 0:
            mom_change = "N/A" if expenditure > 0 else "0.0%"
            mom_change_pct = None
        else:
            pct = ((expenditure - prev_exp) / prev_exp) * Decimal("100")
            mom_change_pct = _round1(pct)
            mom_change = f"{mom_change_pct:+.1f}%"

        if prev_net is None or prev_net == 0:
            net_change_pct = None
        else:
            net_change_pct = _round1(((net_savings - prev_net) / abs(prev_net)) * Decimal("100"))

        series.append(
            {
                "year": year,
                "month": month,
                "month_short": f"{calendar.month_abbr[month]} {year}",
                "month_label": f"{calendar.month_name[month]} {year}",
                "income": _round2(income),
                "expenditure": _round2(expenditure),
                "net_savings": _round2(net_savings),
                "savings_rate": savings_rate,
                "mom_change": mom_change,
                "mom_change_pct": mom_change_pct,
                "net_change_pct": net_change_pct,
            }
        )
        prev_exp = expenditure
        prev_net = net_savings

    return series


def build_spending_analysis_view_model(
    summary: dict[str, Any] | None,
    transactions: list[dict[str, Any]] | None = None,
    *,
    monthly_series: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build dynamic metrics and chart rows for the Spending Analysis page."""
    summary = summary or {}
    tot_cred = _to_decimal(summary.get("total_credited"))
    tot_spent = _to_decimal(summary.get("total_spent"))
    if summary.get("net_cash_flow") is not None:
        net_cf = _to_decimal(summary.get("net_cash_flow"))
    else:
        net_cf = tot_cred - tot_spent
    sav_pct = _round1((net_cf / tot_cred) * Decimal("100")) if tot_cred > 0 else 0.0

    series = list(monthly_series) if monthly_series is not None else build_monthly_financial_series(transactions)
    monthly_bar_rows: list[dict[str, Any]] = []
    trend_rows: list[dict[str, Any]] = []
    for row in series:
        monthly_bar_rows.append({"Month": row["month_short"], "Type": "Income", "Amount": row["income"]})
        monthly_bar_rows.append({"Month": row["month_short"], "Type": "Expenditure", "Amount": row["expenditure"]})
        trend_rows.append({"Period": row["month_short"], "Expenditure": row["expenditure"]})

    if series:
        rates = [r["savings_rate"] for r in series if r["savings_rate"] is not None]
        if rates:
            avg_rate = sum(rates) / len(rates)
            fallback_insight = (
                f"Across {len(series)} recorded month(s), your average savings rate is {avg_rate:.1f}%."
            )
        else:
            fallback_insight = (
                f"Recorded expenditure across {len(series)} month(s) totals ₹{_round2(tot_spent):,.2f}, "
                "with no recorded income credits in those periods."
            )
    else:
        fallback_insight = "No recorded monthly transactions are available yet to generate spending insights."

    return {
        "total_credited": _round2(tot_cred),
        "total_spent": _round2(tot_spent),
        "net_cash_flow": _round2(net_cf),
        "savings_ratio": sav_pct,
        "monthly_bar_rows": monthly_bar_rows,
        "trend_rows": trend_rows,
        "trend_title": (
            f"Spending Trajectory ({series[0]['month_short']} - {series[-1]['month_short']})"
            if len(series) > 1
            else (f"Spending Trajectory ({series[0]['month_short']})" if series else "Spending Trajectory")
        ),
        "fallback_insight": fallback_insight,
    }


def build_monthly_comparison_view_model(
    transactions: list[dict[str, Any]] | None = None,
    *,
    monthly_series: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build dynamic metrics, chart data, and ledger rows for Monthly Comparison."""
    series = list(monthly_series) if monthly_series is not None else build_monthly_financial_series(transactions)
    if not series:
        return {
            "has_data": False,
            "heading": "Multi-Month Financial Comparison",
            "caption": "No recorded transactions available yet for this account.",
            "table_rows": [],
        }

    latest = series[-1]
    prev = series[-2] if len(series) >= 2 else None
    count = len(series)
    avg_savings = round(sum(r["net_savings"] for r in series) / count, 2)
    valid_rates = [r["savings_rate"] for r in series if r["savings_rate"] is not None]
    avg_rate_label = f"{(sum(valid_rates) / len(valid_rates)):.1f}% avg rate" if valid_rates else "No income baseline"

    latest_net_delta = (
        f"{latest['net_change_pct']:+.1f}% vs {prev['month_short']}"
        if prev and latest["net_change_pct"] is not None
        else None
    )
    latest_exp_delta = (
        f"{latest['mom_change']} vs {prev['month_short']}"
        if prev and latest["mom_change"] not in {"Baseline", "N/A"}
        else None
    )

    table_rows = [
        {
            "Month": r["month_label"],
            "Income": r["income"],
            "Expenditure": r["expenditure"],
            "Net Savings": r["net_savings"],
            "Savings Rate": f"{r['savings_rate']}%" if r["savings_rate"] is not None else "N/A",
            "MoM Change": r["mom_change"],
        }
        for r in series
    ]

    if prev:
        direction = "rose" if latest["expenditure"] >= prev["expenditure"] else "changed"
        change_note = f" ({latest['mom_change']})" if latest["mom_change"] not in {"Baseline", "N/A"} else ""
        rate_note = f" ({latest['savings_rate']}% savings rate)" if latest["savings_rate"] is not None else ""
        synthesis_text = (
            f"Expenditure {direction} from ₹{prev['expenditure']:,.2f} in {prev['month_label']} "
            f"to ₹{latest['expenditure']:,.2f} in {latest['month_label']}{change_note}. "
            f"Net savings for {latest['month_label']} stood at ₹{latest['net_savings']:,.2f}{rate_note}."
        )
    else:
        rate_note = f" ({latest['savings_rate']}% savings rate)" if latest["savings_rate"] is not None else ""
        synthesis_text = (
            f"Showing {latest['month_label']}: Income ₹{latest['income']:,.2f}, "
            f"Expenditure ₹{latest['expenditure']:,.2f}, and Net Savings ₹{latest['net_savings']:,.2f}{rate_note}."
        )

    period_span = (
        f"{series[0]['month_short']} - {series[-1]['month_short']}"
        if count > 1
        else series[0]["month_short"]
    )
    return {
        "has_data": True,
        "heading": f"Multi-Month Financial Comparison ({period_span})",
        "caption": "Calculated dynamically from your recorded SUCCESS transactions.",
        "latest_short": latest["month_short"],
        "latest_net_savings": latest["net_savings"],
        "latest_net_delta": latest_net_delta,
        "latest_expenditure": latest["expenditure"],
        "latest_exp_delta": latest_exp_delta,
        "avg_label": f"{count}-Month Average Savings" if count > 1 else "Monthly Net Savings",
        "avg_savings": avg_savings,
        "avg_savings_rate_label": avg_rate_label,
        "table_rows": table_rows,
        "synthesis_text": synthesis_text,
    }


def build_budget_allocation_view_model(
    advisory: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build dynamic 50/30/20 budget metrics from advisory payload without hardcoded fallbacks."""
    advisory = advisory or {}
    savings = advisory.get("savings_analysis") or {}
    budget = advisory.get("budget_analysis") or {}

    needs = float(budget.get("needs_spending") or 0.0)
    wants = float(budget.get("wants_spending") or 0.0)
    est_savings = float(
        budget.get("estimated_savings")
        if budget.get("estimated_savings") is not None
        else (savings.get("estimated_savings") or 0.0)
    )
    income = float(
        savings.get("monthly_income")
        or budget.get("monthly_income")
        or 0.0
    )

    if income > 0:
        needs_pct = needs / income * 100.0
        wants_pct = wants / income * 100.0
        sav_pct = est_savings / income * 100.0
        needs_delta = f"{needs_pct:.1f}% of Income ({'Optimal' if needs_pct <= 50 else 'Above 50% Target'})"
        wants_delta = f"{wants_pct:.1f}% of Income ({'Healthy' if wants_pct <= 30 else 'Above 30% Target'})"
        savings_delta = f"{sav_pct:.1f}% of Income ({'On Track' if sav_pct >= 20 else 'Below 20% Target'})"
    else:
        needs_delta = "No income recorded for period"
        wants_delta = "No income recorded for period"
        savings_delta = "No income recorded for period"

    return {
        "needs_spending": needs,
        "wants_spending": wants,
        "estimated_savings": est_savings,
        "needs_delta": needs_delta,
        "wants_delta": wants_delta,
        "savings_delta": savings_delta,
    }

