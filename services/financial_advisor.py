"""Financial advisory heuristics built on Decimal-precision transaction data."""

from collections import defaultdict
from decimal import Decimal

from services.database import get_connection
from services.financial_intelligence import (
    get_monthly_spending,
    get_period_financial_summary,
    is_ordinary_debit,
    normalize_category,
    to_currency_float,
    to_decimal,
)


def _get_customer_income_decimal(customer_id):
    """Retrieve the customer's recorded monthly income as Decimal."""
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT monthly_income
            FROM customers
            WHERE customer_id = ?
            """,
            (customer_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise ValueError("Customer not found.")

    income = to_decimal(row["monthly_income"])
    return income if income > Decimal("0") else Decimal("0")


def get_customer_income(customer_id):
    """Retrieve the customer's recorded monthly income."""
    return to_currency_float(_get_customer_income_decimal(customer_id))


def get_previous_month(year, month):
    """Calculate the previous calendar month."""

    if month == 1:
        return year - 1, 12

    return year, month - 1


def compare_monthly_spending(customer_id, year, month):
    """Compare ordinary debit spending with the previous month using Decimal math."""

    current = get_monthly_spending(customer_id, year, month)
    previous_year, previous_month = get_previous_month(year, month)
    previous = get_monthly_spending(customer_id, previous_year, previous_month)

    current_spending = to_decimal(current["total_spent"])
    previous_spending = to_decimal(previous["total_spent"])
    current_tx_count = int(current.get("transaction_count") or 0)
    previous_tx_count = int(previous.get("transaction_count") or 0)

    difference = current_spending - previous_spending

    note = None
    if current_tx_count == 0:
        percentage_change = None
        trend = "NO_TRANSACTIONS"
        note = f"No recorded transactions for {year}-{month:02d}."
    else:
        if previous_tx_count == 0 or previous_spending <= Decimal("0"):
            percentage_change = None
            if previous_tx_count == 0:
                note = f"No recorded transactions for {previous_year}-{previous_month:02d} to compare against."
        else:
            percentage_change = (difference / previous_spending) * Decimal("100")

        if difference > Decimal("0"):
            trend = "INCREASED"
        elif difference < Decimal("0"):
            trend = "DECREASED"
        else:
            trend = "UNCHANGED"

    result = {
        "current_month": f"{year}-{month:02d}",
        "previous_month": f"{previous_year}-{previous_month:02d}",
        "current_spending": to_currency_float(current_spending),
        "previous_spending": to_currency_float(previous_spending),
        "difference": to_currency_float(difference),
        "percentage_change": (
            to_currency_float(percentage_change)
            if percentage_change is not None
            else None
        ),
        "trend": trend,
        "current_has_transactions": current_tx_count > 0,
        "previous_has_transactions": previous_tx_count > 0,
        "current_transaction_count": current_tx_count,
        "previous_transaction_count": previous_tx_count,
    }
    if note:
        result["note"] = note
    return result


def calculate_savings_rate(customer_id, year, month):
    """Calculate monthly savings using recorded income and Decimal spending."""

    income = _get_customer_income_decimal(customer_id)
    monthly = get_monthly_spending(customer_id, year, month)
    spending = to_decimal(monthly["total_spent"])
    tx_count = int(monthly.get("transaction_count") or 0)

    if tx_count == 0:
        return {
            "period": f"{year}-{month:02d}",
            "monthly_income": to_currency_float(income),
            "monthly_spending": 0.0,
            "estimated_savings": None,
            "savings_rate": None,
            "has_transactions": False,
            "transaction_count": 0,
            "note": f"No recorded transactions for {year}-{month:02d}.",
        }

    savings = income - spending
    savings_rate = (
        (savings / income) * Decimal("100")
        if income > Decimal("0")
        else Decimal("0")
    )

    result = {
        "period": f"{year}-{month:02d}",
        "monthly_income": to_currency_float(income),
        "monthly_spending": to_currency_float(spending),
        "estimated_savings": to_currency_float(savings),
        "savings_rate": to_currency_float(savings_rate) if income > Decimal("0") else None,
        "has_transactions": True,
        "transaction_count": tx_count,
    }
    if income <= Decimal("0"):
        result["note"] = "Recorded monthly income is zero or unavailable; savings rate percentage cannot be benchmarked."
    return result


def detect_unusual_spending(
    customer_id,
    year=None,
    month=None,
    *,
    period_key=None,
    start_date=None,
    end_date=None,
    as_of_date=None,
):
    """
    Flag categories whose spending is significantly higher than historical averages,
    or (when a multi-month period_key / date range is provided) return unusual
    transactions and category spikes across that reporting period.

    This is a simple explainable heuristic, not a fraud detector.
    """
    if period_key is not None or start_date is not None or end_date is not None:
        summary = get_period_financial_summary(
            customer_id,
            period_key=period_key,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
        )
        # Also run category-level spike check on the latest month with activity in the period.
        active_months = [m for m in summary["monthly_spending"] if m["transaction_count"] > 0]
        category_spikes = []
        if active_months:
            latest = active_months[-1]
            category_spikes = detect_unusual_spending(customer_id, latest["year"], latest["month"])
        combined = list(category_spikes)
        for tx in summary["unusual_transactions"]:
            combined.append({
                "type": "UNUSUAL_TRANSACTION",
                "category": tx["category"],
                "merchant": tx["merchant"],
                "amount": tx["amount"],
                "transaction_date": tx["transaction_date"],
                "reason": tx["reason"],
                "current_spending": tx["amount"],
                "increase": tx["amount"],
            })
        return combined

    previous_year, previous_month = get_previous_month(year, month)
    second_previous_year, second_previous_month = get_previous_month(previous_year, previous_month)

    periods = [
        (str(year), f"{month:02d}"),
        (str(previous_year), f"{previous_month:02d}"),
        (str(second_previous_year), f"{second_previous_month:02d}"),
    ]

    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT
                t.*,
                strftime('%Y', t.transaction_date) AS year,
                strftime('%m', t.transaction_date) AS month
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    spending = defaultdict(lambda: Decimal("0"))
    categories = set()

    for row in rows:
        if not is_ordinary_debit(row):
            continue
        amount = to_decimal(row["amount"])
        if amount < Decimal("0"):
            continue
        cat = normalize_category(row["category"])
        categories.add(cat)
        spending[(cat, row["year"], row["month"])] += amount

    current_year, current_month = periods[0]
    previous_periods = periods[1:]
    unusual = []

    for category in categories:
        current_amount = spending.get((category, current_year, current_month), Decimal("0"))
        historical_values = [
            spending.get((category, y, m), Decimal("0"))
            for y, m in previous_periods
        ]
        historical_average = sum(historical_values, Decimal("0")) / Decimal(len(historical_values))

        if (
            historical_average > Decimal("0")
            and current_amount > historical_average * Decimal("1.5")
            and current_amount - historical_average >= Decimal("500")
        ):
            increase = current_amount - historical_average
            increase_pct = (increase / historical_average) * Decimal("100")
            unusual.append(
                {
                    "category": category,
                    "current_spending": to_currency_float(current_amount),
                    "historical_average": to_currency_float(historical_average),
                    "increase": to_currency_float(increase),
                    "increase_percentage": to_currency_float(increase_pct),
                }
            )

    return sorted(unusual, key=lambda item: item["increase"], reverse=True)


def generate_budget_recommendations(
    customer_id,
    year=None,
    month=None,
    *,
    period_key=None,
    start_date=None,
    end_date=None,
    as_of_date=None,
):
    """
    Generate data-grounded budget and savings recommendations using actual category
    spending, recurring merchants, and realistic monthly savings targets.

    Supports both legacy single-month `(year, month)` and multi-month IST periods
    via `period_key` or `start_date`/`end_date`.
    """

    income = _get_customer_income_decimal(customer_id)

    needs_categories = {
        "FOOD",
        "GROCERIES",
        "UTILITIES",
        "HEALTH",
        "HEALTHCARE",
        "TRANSPORT",
        "TRAVEL",
        "FUEL",
        "BILLS",
    }
    wants_categories = {
        "SHOPPING",
        "SUBSCRIPTION",
        "ENTERTAINMENT",
    }

    if period_key is not None or start_date is not None or end_date is not None:
        summary = get_period_financial_summary(
            customer_id,
            period_key=period_key,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
        )
        months_covered = max(1, sum(1 for m in summary["monthly_spending"] if m["transaction_count"] > 0))
        total_period_spend = to_decimal(summary["total_successful_debits"])
        avg_monthly_spend = total_period_spend / Decimal(months_covered)
        period_credits = to_decimal(summary["total_successful_credits"])
        avg_monthly_income = (period_credits / Decimal(months_covered)) if period_credits > Decimal("0") else income

        needs_spending = Decimal("0")
        wants_spending = Decimal("0")
        other_spending = Decimal("0")
        for item in summary["category_totals"]:
            amt = to_decimal(item["total_amount"])
            cat = normalize_category(item["category"])
            if cat in needs_categories:
                needs_spending += amt
            elif cat in wants_categories:
                wants_spending += amt
            else:
                other_spending += amt

        recommendations: list[str] = []
        status = summary["data_completeness_status"]
        if status in {"INSUFFICIENT_DATA", "NO_MATCHING_TRANSACTIONS"}:
            recommendations.append(
                summary["missing_history_note"]
                or f"No settled spending records were found for {summary['period_label']}; savings recommendations require recorded spending history."
            )
        else:
            if status == "PARTIAL_HISTORY" and summary["missing_history_note"]:
                recommendations.append(f"Data coverage note: {summary['missing_history_note']}")
            if summary["biggest_spending_category"]:
                top_cat = summary["biggest_spending_category"]
                monthly_cat_avg = to_decimal(top_cat["total_amount"]) / Decimal(months_covered)
                trim_target = (monthly_cat_avg * Decimal("0.15")).quantize(Decimal("1"))
                recommendations.append(
                    f"Focus on your highest spending category ({top_cat['category']} at ₹{top_cat['total_amount']:,.2f}, "
                    f"{top_cat['share_pct']:.1f}% of spending across {months_covered} active month(s)): trimming it by 15% "
                    f"could save roughly ₹{to_currency_float(trim_target):,.2f}/month."
                )
            discretionary = [
                c for c in summary["category_totals"]
                if normalize_category(c["category"]) in {"SHOPPING", "FOOD", "ENTERTAINMENT", "SUBSCRIPTION", "TRAVEL"}
            ]
            if discretionary:
                disc_top = discretionary[0]
                disc_monthly = to_decimal(disc_top["total_amount"]) / Decimal(months_covered)
                disc_save = (disc_monthly * Decimal("0.20")).quantize(Decimal("1"))
                recommendations.append(
                    f"Cap discretionary {disc_top['category']} outlays (₹{disc_top['total_amount']:,.2f} across "
                    f"{disc_top['transaction_count']} transactions): a 20% monthly cap saves ~₹{to_currency_float(disc_save):,.2f}/month."
                )
            if summary["top_merchants"]:
                tm = summary["top_merchants"][0]
                recommendations.append(
                    f"Review recurring and concentrated merchant spend—your top merchant {tm['merchant']} accounted for "
                    f"₹{tm['total_spent']:,.2f} across {tm['transaction_count']} settled transaction(s)."
                )
            if avg_monthly_income > Decimal("0"):
                target_20 = avg_monthly_income * Decimal("0.20")
                current_monthly_savings = avg_monthly_income - avg_monthly_spend
                realistic_target = max(target_20, current_monthly_savings + (avg_monthly_spend * Decimal("0.10")))
                recommendations.append(
                    f"Realistic monthly savings target: set an automated transfer of ₹{to_currency_float(min(realistic_target, avg_monthly_income * Decimal('0.50'))):,.2f}/month "
                    f"(vs. current average monthly spending of ₹{to_currency_float(avg_monthly_spend):,.2f} on ₹{to_currency_float(avg_monthly_income):,.2f} monthly inflow)."
                )

        needs_budget = avg_monthly_income * Decimal("0.50")
        wants_budget = avg_monthly_income * Decimal("0.30")
        savings_target = avg_monthly_income * Decimal("0.20")
        return {
            "period": summary["period"],
            "period_key": summary["period_key"],
            "period_label": summary["period_label"],
            "period_start": summary["period_start"],
            "period_end": summary["period_end"],
            "data_completeness_status": status,
            "missing_history_note": summary["missing_history_note"],
            "has_transactions": summary["successful_debit_count"] > 0,
            "transaction_count": summary["successful_debit_count"],
            "months_covered": months_covered,
            "monthly_income": to_currency_float(avg_monthly_income),
            "monthly_spending": to_currency_float(avg_monthly_spend),
            "period_total_spending": summary["total_successful_debits"],
            "needs_spending": to_currency_float(needs_spending),
            "needs_budget": to_currency_float(needs_budget),
            "wants_spending": to_currency_float(wants_spending),
            "wants_budget": to_currency_float(wants_budget),
            "other_spending": to_currency_float(other_spending),
            "estimated_savings": to_currency_float(avg_monthly_income - avg_monthly_spend),
            "savings_target": to_currency_float(savings_target),
            "category_totals": summary["category_totals"],
            "top_merchants": summary["top_merchants"],
            "recommendations": recommendations,
            "methodology": "Data-grounded period spending breakdown with illustrative 50/30/20 savings benchmarks",
        }

    conn = get_connection()
    try:
        monthly_rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
              AND strftime('%Y', t.transaction_date) = ?
              AND strftime('%m', t.transaction_date) = ?
            """,
            (customer_id, str(year), f"{month:02d}"),
        ).fetchall()
    finally:
        conn.close()

    needs_spending = Decimal("0")
    wants_spending = Decimal("0")
    other_spending = Decimal("0")
    monthly_spending = Decimal("0")
    tx_count = 0

    for row in monthly_rows:
        if not is_ordinary_debit(row):
            continue
        amount = to_decimal(row["amount"])
        if amount < Decimal("0"):
            continue
        tx_count += 1
        monthly_spending += amount
        cat = normalize_category(row["category"])
        if cat in needs_categories:
            needs_spending += amount
        elif cat in wants_categories:
            wants_spending += amount
        else:
            other_spending += amount

    needs_budget = income * Decimal("0.50")
    wants_budget = income * Decimal("0.30")
    savings_target = income * Decimal("0.20")
    estimated_savings = income - monthly_spending

    recommendations = []
    if income <= Decimal("0"):
        recommendations.append(
            "Recorded monthly income is zero or unavailable; 50/30/20 percentage targets cannot be benchmarked."
        )
    elif tx_count == 0:
        recommendations.append(
            f"No recorded spending transactions for {year}-{month:02d}; allocations reflect zero recorded activity rather than a user-configured budget."
        )
    else:
        if needs_spending > needs_budget:
            recommendations.append(
                "Essential-category spending is above the illustrative 50% budget allocation."
            )
        if wants_spending > wants_budget:
            recommendations.append(
                "Lifestyle-category spending is above the illustrative 30% budget allocation."
            )
        if other_spending > Decimal("0"):
            recommendations.append(
                "Some spending falls outside standard Needs/Wants categories and is grouped under Other/Uncategorized."
            )
        if estimated_savings < savings_target:
            recommendations.append(
                "Recorded savings are below the illustrative 20% savings target."
            )
        if not recommendations:
            recommendations.append(
                "Recorded spending is within the illustrative 50/30/20 budget allocations."
            )

    return {
        "period": f"{year}-{month:02d}",
        "has_transactions": tx_count > 0,
        "transaction_count": tx_count,
        "monthly_income": to_currency_float(income),
        "monthly_spending": to_currency_float(monthly_spending),
        "needs_spending": to_currency_float(needs_spending),
        "needs_budget": to_currency_float(needs_budget),
        "wants_spending": to_currency_float(wants_spending),
        "wants_budget": to_currency_float(wants_budget),
        "other_spending": to_currency_float(other_spending),
        "estimated_savings": to_currency_float(estimated_savings),
        "savings_target": to_currency_float(savings_target),
        "recommendations": recommendations,
        "methodology": "Illustrative 50/30/20 budgeting heuristic (not a user-configured budget)",
    }


def generate_financial_advisory_report(customer_id, year, month):
    """Combine financial analysis into one advisory report."""

    return {
        "customer_id": customer_id,
        "period": f"{year}-{month:02d}",
        "spending_comparison": compare_monthly_spending(customer_id, year, month),
        "savings_analysis": calculate_savings_rate(customer_id, year, month),
        "unusual_spending": detect_unusual_spending(customer_id, year, month),
        "budget_analysis": generate_budget_recommendations(customer_id, year, month),
    }
