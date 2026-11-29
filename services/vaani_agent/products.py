"""VaaniShield product sheet: the bank's own cards, accounts, deposits and loans.

These are the synthetic demo bank's published terms. The agent quotes them
through the ``get_bank_products`` tool so rates and fees are never invented.
"""

from __future__ import annotations

PRODUCT_SHEET_LABEL = "VaaniShield demo bank product sheet (effective 2026-11-01)"

DEBIT_CARDS = {
    "RuPay Classic": {"annual_fee": 0, "daily_atm_limit": 25000, "daily_pos_limit": 100000,
                      "highlights": "Free for life, works on RuPay network and UPI-on-card."},
    "RuPay Platinum": {"annual_fee": 299, "daily_atm_limit": 50000, "daily_pos_limit": 200000,
                       "highlights": "Airport lounge access 2x per quarter, 1% fuel surcharge waiver."},
    "Visa Signature Debit": {"annual_fee": 599, "daily_atm_limit": 100000, "daily_pos_limit": 500000,
                             "highlights": "International usage, 1 reward point per Rs.200, travel insurance."},
}

CREDIT_CARDS = {
    "VaaniShield Millennia": {"joining_fee": 500, "annual_fee": 500, "min_monthly_income": 25000,
                              "typical_limit": "Rs.50,000 - Rs.1,50,000",
                              "highlights": "5% cashback on online shopping, 1% on everything else. Fee waived on Rs.1 lakh annual spend."},
    "VaaniShield Cashback": {"joining_fee": 750, "annual_fee": 750, "min_monthly_income": 35000,
                             "typical_limit": "Rs.75,000 - Rs.2,50,000",
                             "highlights": "5% cashback on groceries & bills, 2% on dining, 1% elsewhere."},
    "VaaniShield Signature Rewards": {"joining_fee": 2500, "annual_fee": 2500, "min_monthly_income": 75000,
                                      "typical_limit": "Rs.2,00,000 - Rs.6,00,000",
                                      "highlights": "4 reward points per Rs.150, 8 lounge visits a year, 2% forex markup."},
}

SAVINGS_ACCOUNTS = {
    "Regular Savings": {"interest_rate": 3.0, "min_balance": 10000, "highlights": "Free RuPay Classic debit card, 5 free ATM withdrawals."},
    "Savings Max": {"interest_rate": 3.5, "min_balance": 25000, "highlights": "Higher interest, free Platinum debit card, unlimited ATM withdrawals."},
    "Zero Balance (BSBDA)": {"interest_rate": 2.75, "min_balance": 0, "highlights": "No minimum balance, 4 free withdrawals a month."},
}

# Fixed and recurring deposit rates by tenure in months (% per annum).
DEPOSIT_RATES = {6: 6.0, 12: 6.8, 24: 7.0, 36: 7.1, 60: 6.75}
SENIOR_CITIZEN_BONUS = 0.5
FD_MIN_AMOUNT = 5000
RD_MIN_MONTHLY = 500

LOANS = {
    "PERSONAL": {"rate": 12.5, "min_amount": 50000, "max_amount": 2500000, "max_tenure": 60, "processing_fee_pct": 1.5},
    "HOME": {"rate": 8.6, "min_amount": 500000, "max_amount": 50000000, "max_tenure": 360, "processing_fee_pct": 0.5},
    "CAR": {"rate": 9.25, "min_amount": 100000, "max_amount": 5000000, "max_tenure": 84, "processing_fee_pct": 1.0},
    "EDUCATION": {"rate": 9.5, "min_amount": 50000, "max_amount": 7500000, "max_tenure": 120, "processing_fee_pct": 0.0},
    "GOLD": {"rate": 9.0, "min_amount": 10000, "max_amount": 2000000, "max_tenure": 36, "processing_fee_pct": 0.5},
}
# Fixed obligations (all EMIs incl. the new one) may use at most this share of income.
MAX_FOIR = 0.50

# Government social-security and small-savings schemes (published scheme rules).
GOVT_SCHEMES = {
    "PMJJBY": {"name": "Pradhan Mantri Jeevan Jyoti Bima Yojana", "cover": 200000, "annual_premium": 436,
               "age_min": 18, "age_max": 50, "highlights": "Life cover of Rs.2 lakh; premium auto-debited every year."},
    "PMSBY": {"name": "Pradhan Mantri Suraksha Bima Yojana", "cover": 200000, "annual_premium": 20,
              "age_min": 18, "age_max": 70, "highlights": "Accident cover of Rs.2 lakh (Rs.1 lakh partial disability)."},
    "APY": {"name": "Atal Pension Yojana", "age_min": 18, "age_max": 40,
            "highlights": "Guaranteed pension of Rs.1,000-5,000 a month from age 60."},
    "PPF": {"name": "Public Provident Fund", "rate": 7.1, "min_yearly": 500, "max_yearly": 150000, "tenure_years": 15,
            "highlights": "Tax-free returns, 15-year lock-in, 80C deduction."},
    "SSY": {"name": "Sukanya Samriddhi Yojana", "rate": 8.2, "min_yearly": 250, "max_yearly": 150000, "girl_max_age": 10,
            "highlights": "For a girl child below 10; matures at 21 years."},
}

# APY monthly contribution (Rs.) by joining age for each monthly pension option (PFRDA chart).
APY_CONTRIBUTION = {
    18: {1000: 42, 2000: 84, 3000: 126, 4000: 168, 5000: 210},
    20: {1000: 50, 2000: 100, 3000: 150, 4000: 198, 5000: 248},
    25: {1000: 76, 2000: 151, 3000: 226, 4000: 301, 5000: 376},
    30: {1000: 116, 2000: 231, 3000: 347, 4000: 462, 5000: 577},
    35: {1000: 181, 2000: 362, 3000: 543, 4000: 722, 5000: 902},
    40: {1000: 291, 2000: 582, 3000: 873, 4000: 1164, 5000: 1454},
}


def apy_contribution(age: int, pension: int) -> int:
    eligible = [a for a in sorted(APY_CONTRIBUTION) if a <= age]
    band = APY_CONTRIBUTION[eligible[-1] if eligible else 18]
    return band.get(pension, band[1000])


# VaaniShield's own demo mutual-fund shelf (illustrative, not real schemes).
MUTUAL_FUNDS = {
    "VaaniShield Bluechip Equity Fund": {"category": "Large cap equity", "risk": "High", "min_sip": 500},
    "VaaniShield Flexi Cap Fund": {"category": "Flexi cap equity", "risk": "Very high", "min_sip": 500},
    "VaaniShield Balanced Advantage Fund": {"category": "Hybrid", "risk": "Moderate", "min_sip": 1000},
    "VaaniShield Tax Saver (ELSS)": {"category": "ELSS, 3-year lock-in, 80C", "risk": "High", "min_sip": 500},
    "VaaniShield Short Duration Debt Fund": {"category": "Debt", "risk": "Low to moderate", "min_sip": 1000},
}

STOP_CHEQUE_FEE_PER_LEAF = 100
FD_PREMATURE_PENALTY_PCT = 0.5
LOAN_AGAINST_FD = {"max_ltv": 0.90, "rate_over_fd": 1.0}

UPI_PER_TRANSACTION_LIMIT = 100000
IMPS_PER_TRANSACTION_LIMIT = 500000


def emi(principal: float, annual_rate: float, months: int) -> float:
    rate = annual_rate / 12 / 100
    if months <= 0:
        return 0.0
    if rate == 0:
        return round(principal / months, 2)
    factor = (1 + rate) ** months
    return round(principal * rate * factor / (factor - 1), 2)


def deposit_rate(tenure_months: int) -> float:
    eligible = [t for t in sorted(DEPOSIT_RATES) if t <= tenure_months]
    return DEPOSIT_RATES[eligible[-1]] if eligible else DEPOSIT_RATES[min(DEPOSIT_RATES)]


def fd_maturity(amount: float, annual_rate: float, months: int) -> float:
    """Quarterly-compounded cumulative fixed deposit maturity value."""
    quarters = months / 3
    return round(amount * (1 + annual_rate / 400) ** quarters, 2)


def rd_maturity(monthly: float, annual_rate: float, months: int) -> float:
    """Recurring deposit maturity with quarterly compounding per instalment."""
    total = 0.0
    for remaining in range(months, 0, -1):
        total += monthly * (1 + annual_rate / 400) ** (remaining / 3)
    return round(total, 2)


def product_sheet(category: str | None = None) -> dict:
    sheet = {
        "debit_cards": DEBIT_CARDS,
        "credit_cards": CREDIT_CARDS,
        "savings_accounts": SAVINGS_ACCOUNTS,
        "deposits": {
            "fixed_and_recurring_deposit_rates_pct": {f"{k} months": v for k, v in DEPOSIT_RATES.items()},
            "senior_citizen_bonus_pct": SENIOR_CITIZEN_BONUS,
            "fd_min_amount": FD_MIN_AMOUNT,
            "rd_min_monthly": RD_MIN_MONTHLY,
        },
        "loans": {
            name: {**terms, "rate_pct_pa": terms["rate"]} for name, terms in LOANS.items()
        },
        "payment_limits": {"upi_per_transaction": UPI_PER_TRANSACTION_LIMIT, "imps_per_transaction": IMPS_PER_TRANSACTION_LIMIT},
        "government_schemes": GOVT_SCHEMES,
        "mutual_funds": {"note": "VaaniShield demo funds; returns are not guaranteed", **MUTUAL_FUNDS},
        "service_charges": {"stop_cheque_per_leaf": STOP_CHEQUE_FEE_PER_LEAF,
                            "fd_premature_penalty_pct": FD_PREMATURE_PENALTY_PCT,
                            "loan_against_fd": {"max_share_of_fd": "90%", "rate": "FD rate + 1%"}},
    }
    key = (category or "").strip().casefold().replace(" ", "_")
    aliases = {"cards": ("debit_cards", "credit_cards"), "card": ("debit_cards", "credit_cards"),
               "accounts": ("savings_accounts",), "account": ("savings_accounts",),
               "deposit": ("deposits",), "fd": ("deposits",), "rd": ("deposits",),
               "loan": ("loans",), "schemes": ("government_schemes",), "scheme": ("government_schemes",),
               "investments": ("mutual_funds",), "mutual_funds": ("mutual_funds",), "charges": ("service_charges",)}
    keys = aliases.get(key) or ((key,) if key in sheet else tuple(sheet))
    return {"source": PRODUCT_SHEET_LABEL, **{k: sheet[k] for k in keys}}
