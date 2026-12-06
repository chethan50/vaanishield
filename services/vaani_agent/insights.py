"""Deterministic spending analysis and savings recommendations.

Every number the agent quotes about the customer's money comes from here,
computed from their recorded transactions, so the LLM explains rather than
invents figures.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from statistics import mean
from zoneinfo import ZoneInfo

from services.principal import CustomerPrincipal
from services.vaani_agent import products as P
from services.vaani_agent.service_requests import _db, _inr, customer_context

IST = ZoneInfo("Asia/Kolkata")

ESSENTIAL = {"GROCERIES", "BILLS", "UTILITIES", "HEALTH", "HEALTHCARE", "FUEL", "TRANSPORT", "RENT", "EDUCATION", "INSURANCE"}
DISCRETIONARY = {"SHOPPING", "FOOD", "ENTERTAINMENT", "TRAVEL", "SUBSCRIPTION", "OTHER"}
NEUTRAL = {"TRANSFERS", "INVESTMENT"}
EXCLUDED_CREDITS = {"REVERSAL"}

# Realistic share of a discretionary category a household can usually trim.
TRIM_SHARE = {"SHOPPING": 0.30, "FOOD": 0.25, "ENTERTAINMENT": 0.30, "TRAVEL": 0.20, "SUBSCRIPTION": 0.40, "OTHER": 0.20}


def _month_key(value: str) -> str:
    return str(value)[:7]


def _months_back(today: date, count: int) -> list[str]:
    keys = []
    year, month = today.year, today.month
    for _ in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(keys))


def _month_name(key: str) -> str:
    year, month = (int(part) for part in key.split("-"))
    return date(year, month, 1).strftime("%B %Y")


def analyze_spending(principal: CustomerPrincipal, months: int = 3, *, today: date | None = None) -> dict:
    months = max(1, min(int(months or 3), 12))
    today = today or datetime.now(IST).date()
    ctx = customer_context(principal)
    customer_id = ctx["customer"]["customer_id"]
    # Analyse the requested number of complete months plus the current month-to-date.
    window = _months_back(today, months + 1)
    start = f"{window[0]}-01"
    with _db() as conn:
        rows = conn.execute(
            """SELECT t.transaction_type, t.amount, t.merchant, t.category, t.transaction_date
               FROM transactions t JOIN accounts a ON a.account_id = t.account_id
               WHERE a.customer_id = ? AND t.status = 'SUCCESS' AND t.transaction_date >= ?""",
            (customer_id, start),
        ).fetchall()
        loans = conn.execute(
            """SELECT l.loan_type, l.monthly_emi FROM loans l JOIN accounts a ON a.account_id = l.account_id
               WHERE a.customer_id = ? AND l.status = 'ACTIVE'""", (customer_id,),
        ).fetchall()
    if not rows:
        return {"has_data": False, "message": "No recorded transactions in the selected period."}

    current_key = window[-1]
    complete = window[:-1]
    spend = defaultdict(lambda: defaultdict(float))
    income = defaultdict(float)
    merchants = defaultdict(float)
    merchant_months = defaultdict(set)
    for r in rows:
        key = _month_key(r["transaction_date"])
        if key not in window:
            continue
        category = (r["category"] or "OTHER").upper()
        amount = float(r["amount"] or 0)
        if r["transaction_type"] == "CREDIT":
            if category not in EXCLUDED_CREDITS and category in {"INCOME", "SALARY"}:
                income[key] += amount
            continue
        spend[key][category] += amount
        if key in complete:
            merchants[r["merchant"] or "Unknown"] += amount
            merchant_months[(r["merchant"] or "Unknown", category)].add(key)

    basis = [k for k in complete if spend.get(k)] or [current_key]
    categories = sorted({c for k in basis for c in spend[k]})
    avg_by_category = {c: round(mean(spend[k].get(c, 0.0) for k in basis)) for c in categories}
    avg_spend = round(sum(avg_by_category.values()))
    recorded_income = [income[k] for k in basis if income.get(k)]
    profile_income = float(ctx["customer"].get("monthly_income") or 0)
    avg_income = round(mean(recorded_income)) if recorded_income else round(profile_income)
    emi_total = round(sum(float(l["monthly_emi"] or 0) for l in loans))
    surplus = avg_income - avg_spend - emi_total

    essential = sum(v for c, v in avg_by_category.items() if c in ESSENTIAL)
    discretionary = sum(v for c, v in avg_by_category.items() if c in DISCRETIONARY)
    neutral = sum(v for c, v in avg_by_category.items() if c in NEUTRAL or c not in ESSENTIAL | DISCRETIONARY)

    monthly_totals = [
        {"month": k, "spent": round(sum(spend[k].values())), "income": round(income.get(k, 0)),
         **({"note": "month to date"} if k == current_key else {})}
        for k in window
    ]
    top_categories = sorted(avg_by_category.items(), key=lambda kv: -kv[1])[:6]

    # Spikes: latest complete month well above the average of earlier months.
    spikes = []
    if len(basis) >= 2:
        latest, earlier = basis[-1], basis[:-1]
        for c in categories:
            prior = mean(spend[k].get(c, 0.0) for k in earlier)
            now_value = spend[latest].get(c, 0.0)
            if now_value >= 3000 and prior > 0 and now_value >= 1.5 * prior:
                spikes.append({"category": c, "month": latest, "spent": round(now_value),
                               "earlier_monthly_average": round(prior),
                               "increase_pct": round((now_value / prior - 1) * 100)})
        spikes.sort(key=lambda s: -(s["spent"] - s["earlier_monthly_average"]))

    recurring = sorted(
        ({"merchant": m, "category": c, "months_seen": len(ks), "average_monthly": round(merchants[m] / len(basis))}
         for (m, c), ks in merchant_months.items() if len(ks) >= 2 and c in {"SUBSCRIPTION", "ENTERTAINMENT", "BILLS"}),
        key=lambda x: -x["average_monthly"],
    )[:6]

    # Recommendations, each with its own computed saving.
    recommendations = []
    trims = []
    for c, v in sorted(((c, v) for c, v in avg_by_category.items() if c in TRIM_SHARE), key=lambda kv: -kv[1]):
        saving = round(v * TRIM_SHARE[c] / 100) * 100
        if saving >= 300:
            trims.append({"category": c, "current_monthly_average": v, "suggested_cut_pct": int(TRIM_SHARE[c] * 100),
                          "monthly_saving": saving})
    for t in trims[:3]:
        recommendations.append({
            "type": "reduce_spending",
            "title": f"Trim {t['category'].title()} by {t['suggested_cut_pct']}%",
            "detail": f"You average {_inr(t['current_monthly_average'])}/month on {t['category'].lower()}. "
                      f"A {t['suggested_cut_pct']}% cut saves about {_inr(t['monthly_saving'])}/month "
                      f"({_inr(t['monthly_saving'] * 12)}/year).",
            "monthly_saving": t["monthly_saving"],
        })
    potential = sum(t["monthly_saving"] for t in trims[:3])

    for s in spikes[:2]:
        recommendations.append({
            "type": "spike_alert",
            "title": f"{s['category'].title()} spiked in {s['month']}",
            "detail": f"{_inr(s['spent'])} vs your usual {_inr(s['earlier_monthly_average'])} (+{s['increase_pct']}%). "
                      f"Check whether these were one-off purchases.",
        })

    balance = sum(float(a["balance"] or 0) for a in ctx["accounts"] if a["status"] == "ACTIVE")
    emergency_target = round((essential + emi_total) * 6 / 1000) * 1000
    emergency_gap = max(0, emergency_target - round(balance))
    recommendations.append({
        "type": "emergency_fund",
        "title": "Emergency fund",
        "detail": (f"6 months of essentials + EMIs is about {_inr(emergency_target)}. Your balance is {_inr(balance)}"
                   + (f", so you are {_inr(emergency_gap)} short." if emergency_gap else ", so you are covered.")),
    })

    invest_capacity = max(0, surplus) + potential
    if invest_capacity >= P.RD_MIN_MONTHLY:
        monthly_rd = int(invest_capacity * 0.6 // 500 * 500) or P.RD_MIN_MONTHLY
        rate = P.deposit_rate(12)
        recommendations.append({
            "type": "auto_save",
            "title": f"Auto-save {_inr(monthly_rd)}/month in a 12-month RD",
            "detail": f"At {rate}% p.a. this grows to about {_inr(P.rd_maturity(monthly_rd, rate, 12))} in a year. "
                      f"I can set it up for you.",
            "suggested_service": "open_recurring_deposit",
            "monthly_amount": monthly_rd,
        })
    if surplus < 0:
        recommendations.insert(0, {
            "type": "overspending",
            "title": "Spending is above income",
            "detail": f"On average you spend {_inr(avg_spend)} + {_inr(emi_total)} EMIs against {_inr(avg_income)} income, "
                      f"a monthly shortfall of {_inr(-surplus)}.",
        })
    if recurring:
        recommendations.append({
            "type": "subscriptions",
            "title": "Review recurring payments",
            "detail": "Recurring: " + ", ".join(f"{r['merchant']} (~{_inr(r['average_monthly'])}/mo)" for r in recurring[:4]) + ".",
        })
    if avg_income and emi_total / avg_income > 0.4:
        recommendations.append({
            "type": "debt_load",
            "title": "High EMI load",
            "detail": f"EMIs take {emi_total / avg_income * 100:.0f}% of income; lenders prefer under 40%. Prepaying the costliest loan frees cash flow.",
        })

    def pct(v):
        return round(v / avg_income * 100, 1) if avg_income else None

    return {
        "has_data": True,
        "period_analysed": f"{basis[0]} to {basis[-1]}" if len(basis) > 1 else basis[0],
        "current_month_to_date": {"month": current_key, "spent": round(sum(spend[current_key].values()))},
        # Named explicitly so "this month vs last month" is never read off the wrong row.
        "this_month_vs_last_month": {
            "this_month": {"month": _month_name(current_key), "spent_so_far": _inr(sum(spend[current_key].values())),
                           "note": f"month to date, {today.day} days"},
            "last_month": {"month": _month_name(complete[-1]), "spent": _inr(sum(spend[complete[-1]].values()))},
        },
        "average_monthly_income": avg_income,
        "income_source": "recorded salary credits" if recorded_income else "income on profile",
        "average_monthly_spending": avg_spend,
        "monthly_emi_obligations": emi_total,
        "average_monthly_surplus": surplus,
        "savings_rate_pct": pct(surplus),
        "split_vs_50_30_20": {"needs_pct": pct(essential + emi_total), "wants_pct": pct(discretionary),
                              "transfers_and_other_pct": pct(neutral), "saved_pct": pct(surplus),
                              "benchmark": "50% needs / 30% wants / 20% savings"},
        "monthly_totals": monthly_totals,
        "top_categories_monthly_average": [{"category": c, "average": v} for c, v in top_categories],
        "top_merchants": [{"merchant": m, "total": round(v)} for m, v in sorted(merchants.items(), key=lambda kv: -kv[1])[:5]],
        "spending_spikes": spikes[:3],
        "recurring_payments": recurring,
        "total_balance": round(balance, 2),
        "potential_monthly_saving": potential,
        "recommendations": recommendations,
    }
