"""Agent-filled service forms: draft -> awaiting confirmation -> submitted.

The agent fills a form on the customer's behalf (auto-filling from the
profile on record), asks only for what is missing, and prepares a
confirmation. Nothing changes until the customer confirms that exact
confirmation (button or an explicit spoken/typed "yes").
"""

from __future__ import annotations

import json
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from services import database
from services.principal import CustomerPrincipal
from services.vaani_agent import products as P
from services.vaani_agent import translit


def _inr(value) -> str:
    from services.vaani_agent.agent import inr

    return inr(value)

IST = ZoneInfo("Asia/Kolkata")
CONFIRMATION_TTL_MINUTES = 15


class ServiceRequestError(ValueError):
    """Safe, customer-facing validation or state error."""


# ---------------------------------------------------------------------------
# Form specifications
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"  # text|choice|amount|int|pan|upi_or_account|phone|pincode|account|card|yesno|date
    required: bool = True
    options: tuple[str, ...] = ()
    autofill: str | None = None  # profile key
    default: Any = None
    help: str = ""
    sensitive: bool = False


@dataclass(frozen=True)
class Service:
    key: str
    title: str
    description: str
    fields: tuple[Field, ...]
    effect: str  # shown on the confirmation card
    extra_checks: Callable[[dict, dict], list[str]] | None = None


def _account_field(name="account", label="Account", help="Account to use"):
    return Field(name, label, "account", autofill="primary_account", help=help)


ADDRESS_FIELDS = (
    Field("address_line_1", "Address line 1", autofill="address_line_1", help="House/flat, street"),
    Field("city", "City", autofill="city"),
    Field("state", "State", autofill="state"),
    Field("postal_code", "Pincode (postal)", "pincode", autofill="postal_code"),
)


def _checks_credit_card(values, ctx):
    variant = P.CREDIT_CARDS.get(values.get("card_variant") or "")
    income = _num(values.get("monthly_income"))
    if variant and income is not None and income < variant["min_monthly_income"]:
        return [f"{values['card_variant']} needs a monthly income of at least Rs.{variant['min_monthly_income']:,}. "
                f"Choose another variant."]
    return []


def _checks_debit_from_account(amount_field):
    def check(values, ctx):
        amount = _num(values.get(amount_field))
        account = ctx["accounts_by_label"].get(values.get("account") or "")
        if amount is not None and account is not None:
            if account["status"] != "ACTIVE":
                return [f"The selected account is {account['status'].lower()} and cannot be debited."]
            if amount > float(account["balance"] or 0):
                return [f"Insufficient balance: the account has Rs.{float(account['balance']):,.2f} available."]
        return []
    return check


def _checks_transfer(values, ctx):
    problems = _checks_debit_from_account("amount")(values, ctx)
    amount = _num(values.get("amount"))
    mode = values.get("mode")
    if amount is not None:
        if mode == "UPI" and amount > P.UPI_PER_TRANSACTION_LIMIT:
            problems.append(f"UPI allows up to Rs.{P.UPI_PER_TRANSACTION_LIMIT:,} per transaction; use IMPS or NEFT.")
        if mode == "IMPS" and amount > P.IMPS_PER_TRANSACTION_LIMIT:
            problems.append(f"IMPS allows up to Rs.{P.IMPS_PER_TRANSACTION_LIMIT:,} per transaction; use NEFT.")
    payee = str(values.get("beneficiary_upi_or_account") or "")
    if mode == "UPI" and payee and "@" not in payee:
        problems.append("A UPI transfer needs a UPI ID such as name@bank.")
    if mode in {"IMPS", "NEFT"} and payee and "@" in payee:
        problems.append("IMPS/NEFT needs an account number; for a UPI ID choose UPI mode.")
    if mode in {"IMPS", "NEFT"} and not values.get("ifsc"):
        problems.append("IFSC code is required for IMPS/NEFT.")
    return problems


def _checks_fd(values, ctx):
    problems = _checks_debit_from_account("amount")(values, ctx)
    amount = _num(values.get("amount"))
    if amount is not None and amount < P.FD_MIN_AMOUNT:
        problems.append(f"Minimum fixed deposit is Rs.{P.FD_MIN_AMOUNT:,}.")
    return problems


def _checks_rd(values, ctx):
    problems = _checks_debit_from_account("monthly_amount")(values, ctx)
    amount = _num(values.get("monthly_amount"))
    if amount is not None and amount < P.RD_MIN_MONTHLY:
        problems.append(f"Minimum recurring deposit is Rs.{P.RD_MIN_MONTHLY:,} a month.")
    return problems


def _checks_loan(values, ctx):
    terms = P.LOANS.get(values.get("loan_type") or "")
    amount = _num(values.get("amount"))
    tenure = _num(values.get("tenure_months"))
    problems = []
    if terms and amount is not None and not terms["min_amount"] <= amount <= terms["max_amount"]:
        problems.append(f"{values['loan_type'].title()} loans range from Rs.{terms['min_amount']:,} to Rs.{terms['max_amount']:,}.")
    if terms and tenure is not None and not 6 <= tenure <= terms["max_tenure"]:
        problems.append(f"Tenure must be between 6 and {terms['max_tenure']} months.")
    return problems


def _checks_remove_card(values, ctx):
    card = ctx["cards_by_label"].get(values.get("card") or "")
    if card and card["status"] not in {"BLOCKED", "EXPIRED"}:
        return [f"Only a permanently blocked or expired card can be removed; {values['card']} is {card['status'].lower()}. "
                "Block it first if it is lost or no longer needed."]
    return []


def _checks_card_limit(values, ctx):
    card = ctx["cards_by_label"].get(values.get("card") or "")
    limit = _num(values.get("new_daily_limit"))
    if card and limit is not None:
        cap = 500000 if card["card_type"] == "CREDIT" else max(
            (v["daily_pos_limit"] for k, v in P.DEBIT_CARDS.items() if k.casefold() in str(card.get("card_network") or "").casefold()),
            default=200000,
        )
        if not 1000 <= limit <= cap:
            return [f"The daily limit for this card must be between Rs.1,000 and Rs.{cap:,}."]
    return []


SERVICES: dict[str, Service] = {s.key: s for s in (
    Service(
        "new_debit_card", "New Debit Card", "Issue a new debit card linked to your account.",
        (
            _account_field("account", "Linked account"),
            Field("card_variant", "Card variant", "choice", options=tuple(P.DEBIT_CARDS), help="See get_bank_products for fees"),
            Field("name_on_card", "Name on card", autofill="name", help="Max 21 characters"),
            *ADDRESS_FIELDS,
            Field("international_usage", "International usage", "yesno", default="No"),
        ),
        "A virtual card is issued instantly; the physical card is dispatched within 5-7 working days.",
    ),
    Service(
        "new_credit_card", "Credit Card Application", "Apply for a VaaniShield credit card.",
        (
            Field("card_variant", "Card variant", "choice", options=tuple(P.CREDIT_CARDS)),
            Field("name_on_card", "Name on card", autofill="name"),
            Field("pan_number", "PAN", "pan", sensitive=True, help="Format ABCDE1234F"),
            Field("employment_type", "Employment type", "choice", options=("Salaried", "Self-employed", "Business owner", "Student", "Retired")),
            Field("employer_name", "Employer / business name", required=False),
            Field("monthly_income", "Monthly income (Rs.)", "amount", autofill="monthly_income"),
            *ADDRESS_FIELDS,
        ),
        "The application is pre-screened instantly; the card is dispatched within 7 working days of approval.",
        _checks_credit_card,
    ),
    Service(
        "open_savings_account", "Open Savings Account", "Open an additional savings account using your completed KYC.",
        (
            Field("account_variant", "Account variant", "choice", options=tuple(P.SAVINGS_ACCOUNTS)),
            Field("nominee_name", "Nominee name"),
            Field("nominee_relation", "Nominee relation", "choice", options=("Spouse", "Parent", "Child", "Sibling", "Other")),
            Field("initial_deposit", "Initial deposit (Rs.)", "amount", required=False, default="0",
                  help="Optional transfer from an existing account"),
            _account_field("account", "Fund from account", "Used only if an initial deposit is set"),
        ),
        "The account opens immediately using your existing KYC; the initial deposit (if any) is transferred now.",
        lambda v, c: _checks_debit_from_account("initial_deposit")(v, c) if (_num(v.get("initial_deposit")) or 0) > 0 else [],
    ),
    Service(
        "open_fixed_deposit", "Open Fixed Deposit", "Book a fixed deposit.",
        (
            Field("amount", "Deposit amount (Rs.)", "amount"),
            Field("tenure_months", "Tenure (months)", "choice", options=tuple(str(t) for t in P.DEPOSIT_RATES)),
            Field("payout", "Interest payout", "choice", options=("Cumulative (at maturity)", "Monthly payout", "Quarterly payout"),
                  default="Cumulative (at maturity)"),
            _account_field("account", "Debit from account"),
            Field("auto_renew", "Auto-renew at maturity", "yesno", default="Yes"),
        ),
        "The amount is debited now and the deposit starts today.",
        _checks_fd,
    ),
    Service(
        "open_recurring_deposit", "Open Recurring Deposit", "Start a monthly recurring deposit.",
        (
            Field("monthly_amount", "Monthly instalment (Rs.)", "amount"),
            Field("tenure_months", "Tenure (months)", "choice", options=tuple(str(t) for t in P.DEPOSIT_RATES)),
            _account_field("account", "Debit from account"),
            Field("debit_day", "Monthly debit day", "int", default="5", help="1-28"),
        ),
        "The first instalment is debited now; later instalments auto-debit every month.",
        _checks_rd,
    ),
    Service(
        "loan_application", "Loan Application", "Apply for a personal, home, car, education or gold loan.",
        (
            Field("loan_type", "Loan type", "choice", options=tuple(P.LOANS)),
            Field("amount", "Loan amount (Rs.)", "amount"),
            Field("tenure_months", "Tenure (months)", "int"),
            Field("purpose", "Purpose"),
            Field("employment_type", "Employment type", "choice", options=("Salaried", "Self-employed", "Business owner", "Student", "Retired")),
            Field("monthly_income", "Monthly income (Rs.)", "amount", autofill="monthly_income"),
            _account_field("account", "Disbursal account"),
        ),
        "The application is pre-assessed instantly and sent for underwriting; nothing is disbursed until approval and document verification.",
        _checks_loan,
    ),
    Service(
        "fund_transfer", "Fund Transfer", "Send money by UPI, IMPS or NEFT.",
        (
            Field("beneficiary_name", "Beneficiary name"),
            Field("beneficiary_upi_or_account", "UPI ID or account number", "upi_or_account"),
            Field("mode", "Mode", "choice", options=("UPI", "IMPS", "NEFT"), default="UPI"),
            Field("ifsc", "IFSC (IMPS/NEFT only)", required=False),
            Field("amount", "Amount (Rs.)", "amount"),
            Field("remarks", "Remarks", required=False),
            _account_field("account", "From account"),
        ),
        "The amount is debited from your account immediately.",
        _checks_transfer,
    ),
    Service(
        "bill_payment", "Bill Payment", "Pay a utility, phone, broadband, DTH, gas or credit card bill.",
        (
            Field("biller_category", "Biller category", "choice",
                  options=("Electricity", "Mobile postpaid", "Broadband", "DTH", "Water", "Gas", "Credit card", "Insurance")),
            Field("biller_name", "Biller", help="e.g. BESCOM, Airtel, Tata Play"),
            Field("consumer_number", "Consumer / account number"),
            Field("amount", "Amount (Rs.)", "amount"),
            _account_field("account", "Pay from account"),
        ),
        "The bill amount is debited immediately and paid to the biller.",
        _checks_debit_from_account("amount"),
    ),
    Service(
        "mobile_recharge", "Mobile Recharge", "Recharge a prepaid mobile number.",
        (
            Field("mobile_number", "Mobile number", "phone", autofill="phone"),
            Field("operator", "Operator", "choice", options=("Jio", "Airtel", "Vi", "BSNL")),
            Field("amount", "Recharge amount (Rs.)", "amount"),
            _account_field("account", "Pay from account"),
        ),
        "The recharge amount is debited immediately.",
        _checks_debit_from_account("amount"),
    ),
    Service(
        "cheque_book", "Cheque Book Request", "Order a new cheque book.",
        (
            _account_field("account", "Account"),
            Field("leaves", "Number of leaves", "choice", options=("25", "50", "100"), default="25"),
            *ADDRESS_FIELDS,
        ),
        "The cheque book is dispatched to the address above within 5-7 working days.",
    ),
    Service(
        "card_limit_change", "Change Card Limit", "Change the daily spending limit on a card.",
        (
            Field("card", "Card", "card", autofill="primary_card"),
            Field("new_daily_limit", "New daily limit (Rs.)", "amount"),
        ),
        "The new limit applies immediately.",
        _checks_card_limit,
    ),
    Service(
        "remove_blocked_card", "Remove Blocked Card", "Remove a permanently blocked or expired card from your card list.",
        (Field("card", "Card to remove", "card", help="Must be a blocked or expired card"),),
        "The card is removed from your card list. Its past transactions stay in your statements.",
        _checks_remove_card,
    ),
    Service(
        "update_address", "Update Address", "Update your registered communication address.",
        ADDRESS_FIELDS,
        "Your registered address is updated immediately and used for future deliveries.",
    ),
    Service(
        "add_nominee", "Add / Update Nominee", "Register a nominee on your account.",
        (
            _account_field("account", "Account"),
            Field("nominee_name", "Nominee name"),
            Field("nominee_relation", "Relation", "choice", options=("Spouse", "Parent", "Child", "Sibling", "Other")),
            Field("nominee_age", "Nominee age", "int"),
        ),
        "The nominee is registered on the account immediately.",
    ),
)}


def service_catalog() -> list[dict]:
    return [
        {"service": s.key, "title": s.title, "description": s.description,
         "fields": [f.name for f in s.fields]}
        for s in SERVICES.values()
    ]


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_service_requests (
    request_ref TEXT PRIMARY KEY,
    customer_key TEXT NOT NULL,
    conversation_id TEXT,
    service TEXT NOT NULL,
    fields_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('DRAFT','AWAITING_CONFIRMATION','SUBMITTED','CANCELLED','EXPIRED','FAILED')),
    confirmation_id TEXT UNIQUE,
    confirmation_expires_at TEXT,
    outcome_status TEXT,
    result_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_sr_owner ON agent_service_requests(customer_key, conversation_id, status);
CREATE TABLE IF NOT EXISTS agent_beneficiaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_key TEXT NOT NULL,
    nickname TEXT NOT NULL,
    payee_name TEXT NOT NULL,
    payee TEXT NOT NULL,
    ifsc TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (customer_key, nickname)
);
CREATE TABLE IF NOT EXISTS agent_card_controls (
    card_id INTEGER PRIMARY KEY,
    online TEXT NOT NULL DEFAULT 'Yes',
    international TEXT NOT NULL DEFAULT 'No',
    contactless TEXT NOT NULL DEFAULT 'Yes',
    atm TEXT NOT NULL DEFAULT 'Yes',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_conversation_state (
    conversation_id TEXT PRIMARY KEY,
    customer_key TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    summarized_through INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""
_schema_ready_for: set[str] = set()


def connection():
    conn = database.get_connection()
    key = str(getattr(database, "DB_PATH", ""))
    if key not in _schema_ready_for:
        conn.executescript(_SCHEMA)
        conn.commit()
        _schema_ready_for.add(key)
    return conn


@contextmanager
def _db():
    conn = connection()
    try:
        yield conn
    finally:
        conn.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Customer context used for auto-fill and validation
# ---------------------------------------------------------------------------

def _mask_account(number: str) -> str:
    return f"xx{str(number)[-4:]}"


def account_label(row) -> str:
    return f"{str(row['account_type']).title()} {_mask_account(row['account_number'])}"


def card_label(row) -> str:
    return f"{str(row['card_type']).title()} card xx{row['last_four']}"


def customer_context(principal: CustomerPrincipal, conn=None) -> dict:
    own = conn is None
    conn = conn or connection()
    try:
        customer = conn.execute(
            "SELECT * FROM customers WHERE customer_key = ?", (principal.customer_key,)
        ).fetchone()
        if customer is None:
            raise ServiceRequestError("Customer profile unavailable.")
        accounts = conn.execute(
            "SELECT * FROM accounts WHERE customer_id = ? ORDER BY account_id", (customer["customer_id"],)
        ).fetchall()
        cards = conn.execute(
            """SELECT c.* FROM cards c JOIN accounts a ON a.account_id = c.account_id
               WHERE a.customer_id = ? AND c.status != 'REMOVED' ORDER BY c.card_id""", (customer["customer_id"],)
        ).fetchall()
        active_accounts = [a for a in accounts if a["status"] == "ACTIVE"]
        primary = max(active_accounts, key=lambda a: float(a["balance"] or 0), default=None)
        active_cards = [c for c in cards if c["status"] == "ACTIVE"]
        return {
            "customer": dict(customer),
            "accounts": [dict(a) for a in accounts],
            "accounts_by_label": {account_label(a): dict(a) for a in accounts},
            "cards_by_label": {card_label(c): dict(c) for c in cards},
            **_extra_context(conn, principal, dict(customer), [dict(c) for c in cards]),
            "profile": {
                "name": customer["name"],
                "phone": customer["phone"],
                "email": customer["email"],
                "monthly_income": (f"{float(customer['monthly_income']):.0f}" if customer["monthly_income"] else None),
                "address_line_1": customer["address_line_1"],
                "city": customer["city"],
                "state": customer["state"],
                "postal_code": customer["postal_code"],
                "primary_account": account_label(primary) if primary else None,
                "primary_card": card_label(active_cards[0]) if active_cards else None,
            },
        }
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------------------
# Field normalisation / validation
# ---------------------------------------------------------------------------

def _num(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).casefold().replace(",", "").replace("rs.", "").replace("rs", "").replace("₹", "").replace("inr", "").strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(k|thousand|l|lakh|lakhs|lac|cr|crore|crores)?", text)
    if not match:
        return None
    number = float(match.group(1))
    scale = {"k": 1e3, "thousand": 1e3, "l": 1e5, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5,
             "cr": 1e7, "crore": 1e7, "crores": 1e7}.get(match.group(2) or "", 1)
    return number * scale


def _match_option(value: str, options: tuple[str, ...]) -> str | None:
    text = str(value).strip().casefold()
    for option in options:
        if text == option.casefold():
            return option
    for option in options:
        if text and (text in option.casefold() or option.casefold().split(" (")[0] in text):
            return option
    return None


def _normalise(spec: Field, value, ctx) -> tuple[str | None, str | None]:
    """Return (normalised value, error)."""
    if value is None or str(value).strip() == "":
        return None, None
    raw = str(value).strip()
    if translit.has_indic(raw):
        # Bank records are kept in English letters: "ಉಷಾ" / "उषा" is stored as "Usha".
        raw = translit.to_latin(raw, title="name" in spec.name or spec.name in {"relation", "city", "state"})
    if spec.kind == "choice":
        match = _match_option(raw, spec.options)
        return (match, None) if match else (None, f"{spec.label} must be one of: {', '.join(spec.options)}.")
    if spec.kind == "yesno":
        low = raw.casefold()
        if low in {"yes", "y", "true", "enable", "enabled", "on", "haan", "ha"}:
            return "Yes", None
        if low in {"no", "n", "false", "disable", "disabled", "off", "nahi"}:
            return "No", None
        return None, f"{spec.label} must be Yes or No."
    if spec.kind == "amount":
        number = _num(raw)
        if number is None or number < 0:
            return None, f"{spec.label} must be an amount in rupees."
        return f"{number:.0f}" if number == int(number) else f"{number:.2f}", None
    if spec.kind == "int":
        number = _num(raw)
        if number is None or number != int(number) or number < 0:
            return None, f"{spec.label} must be a whole number."
        if spec.name == "debit_day" and not 1 <= number <= 28:
            return None, "Monthly debit day must be between 1 and 28."
        return str(int(number)), None
    if spec.kind == "pan":
        pan = raw.upper().replace(" ", "")
        if not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", pan):
            return None, "PAN must look like ABCDE1234F."
        return pan, None
    if spec.kind == "phone":
        digits = re.sub(r"\D", "", raw)[-10:]
        if not re.fullmatch(r"[6-9]\d{9}", digits):
            return None, "Mobile number must be a valid 10-digit Indian number."
        return digits, None
    if spec.kind == "pincode":
        if not re.fullmatch(r"[1-9]\d{5}", raw):
            return None, "Pincode must be 6 digits."
        return raw, None
    if spec.kind == "upi_or_account":
        if re.fullmatch(r"[\w.\-]{2,64}@[A-Za-z]{2,32}", raw):
            return raw.lower(), None
        digits = re.sub(r"\s", "", raw)
        if re.fullmatch(r"\d{9,18}", digits):
            return digits, None
        return None, "Enter a UPI ID (name@bank) or a 9-18 digit account number."
    if spec.kind == "account":
        labels = tuple(ctx["accounts_by_label"])
        match = _match_option(raw, labels) or next((l for l in labels if raw[-4:] and l.endswith(raw[-4:])), None)
        return (match, None) if match else (None, f"Choose one of your accounts: {', '.join(labels)}.")
    if spec.kind == "card":
        labels = tuple(ctx["cards_by_label"])
        match = _match_option(raw, labels) or next((l for l in labels if raw[-4:] and l.endswith(raw[-4:])), None)
        return (match, None) if match else (None, f"Choose one of your cards: {', '.join(labels)}.")
    if spec.kind in {"fd", "date"}:
        return _normalise_extra(spec, raw, ctx)
    if spec.name == "ifsc":
        code = raw.upper()
        if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", code):
            return None, "IFSC must look like HDFC0001234."
        return code, None
    if spec.name == "name_on_card" and len(raw) > 21:
        return None, "Name on card can be at most 21 characters."
    return raw[:160], None


def _display(spec: Field, value: str | None) -> str:
    if value is None:
        return ""
    if spec.sensitive and len(value) > 4:
        return f"{value[:2]}{'*' * (len(value) - 4)}{value[-2:]}"
    if spec.kind == "amount":
        from services.vaani_agent.agent import inr

        return inr(value)
    return value


def evaluate_form(service: Service, values: dict, sources: dict, ctx: dict) -> dict:
    filled, missing, errors = [], [], []
    for spec in service.fields:
        value = values.get(spec.name)
        if value is None:
            if spec.required:
                missing.append({"field": spec.name, "label": spec.label,
                                **({"options": list(spec.options)} if spec.options else {}),
                                **({"hint": spec.help} if spec.help else {})})
            continue
        filled.append({"field": spec.name, "label": spec.label, "value": _display(spec, value),
                       "source": sources.get(spec.name, "you")})
    if not missing and service.extra_checks:
        errors.extend(service.extra_checks(values, ctx))
    return {"filled": filled, "missing": missing, "errors": errors, "ready": not missing and not errors}


# ---------------------------------------------------------------------------
# Draft lifecycle
# ---------------------------------------------------------------------------

def _row_for(conn, principal, conversation_id, service_key, statuses=("DRAFT", "AWAITING_CONFIRMATION")):
    marks = ",".join("?" * len(statuses))
    return conn.execute(
        f"""SELECT * FROM agent_service_requests WHERE customer_key = ? AND conversation_id = ?
            AND service = ? AND status IN ({marks}) ORDER BY updated_at DESC LIMIT 1""",
        (principal.customer_key, str(conversation_id), service_key, *statuses),
    ).fetchone()


def active_requests(principal, conversation_id) -> list[dict]:
    with _db() as conn:
        _expire(conn)
        rows = conn.execute(
            """SELECT * FROM agent_service_requests WHERE customer_key = ? AND conversation_id = ?
               AND status IN ('DRAFT','AWAITING_CONFIRMATION') ORDER BY updated_at DESC""",
            (principal.customer_key, str(conversation_id)),
        ).fetchall()
    return [dict(r) for r in rows]


def _expire(conn):
    now = _iso(_now())
    conn.execute(
        """UPDATE agent_service_requests SET status = 'DRAFT', confirmation_id = NULL,
           confirmation_expires_at = NULL, updated_at = ?
           WHERE status = 'AWAITING_CONFIRMATION' AND confirmation_expires_at <= ?""",
        (now, now),
    )
    # Abandoned drafts expire after a day.
    conn.execute(
        "UPDATE agent_service_requests SET status = 'EXPIRED' WHERE status = 'DRAFT' AND updated_at <= ?",
        (_iso(_now() - timedelta(days=1)),),
    )


def prepare_form(principal, conversation_id, original_turn_id, service_key: str, provided: dict | None) -> dict:
    """Merge customer-provided values into the draft, auto-fill, validate, and
    create a confirmation once every required field is valid."""
    service = SERVICES.get(str(service_key or "").strip())
    if service is None:
        raise ServiceRequestError(
            f"Unknown service '{service_key}'. Available: {', '.join(SERVICES)}."
        )
    provided = {k: v for k, v in (provided or {}).items() if v not in (None, "")}
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _expire(conn)
        ctx = customer_context(principal, conn)
        row = _row_for(conn, principal, conversation_id, service.key)
        stored = json.loads(row["fields_json"]) if row else {}
        values: dict[str, str] = dict(stored.get("values", {}))
        sources: dict[str, str] = dict(stored.get("sources", {}))
        input_errors = []
        unknown = [k for k in provided if k not in {f.name for f in service.fields}]
        for spec in service.fields:
            if spec.name in provided:
                value, error = _normalise(spec, provided[spec.name], ctx)
                if error:
                    input_errors.append(error)
                    values.pop(spec.name, None)
                    sources.pop(spec.name, None)
                elif value is not None:
                    values[spec.name] = value
                    sources[spec.name] = "you"
            elif spec.name not in values:
                candidate = ctx["profile"].get(spec.autofill) if spec.autofill else None
                origin = "profile"
                if candidate in (None, "") and spec.default is not None:
                    candidate, origin = spec.default, "default"
                if candidate not in (None, ""):
                    value, error = _normalise(spec, candidate, ctx)
                    if value is not None and not error:
                        values[spec.name] = value
                        sources[spec.name] = origin
        _autofill_extra(service, values, sources, ctx, provided)
        state = evaluate_form(service, values, sources, ctx)
        state["errors"] = input_errors + state["errors"]
        state["ready"] = state["ready"] and not input_errors
        now = _now()
        request_ref = row["request_ref"] if row else f"SR-{secrets.token_hex(8).upper()}"
        confirmation_id = None
        expires_at = None
        status = "DRAFT"
        if state["ready"]:
            status = "AWAITING_CONFIRMATION"
            confirmation_id = str(uuid4())
            expires_at = now + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
        payload = json.dumps({"values": values, "sources": sources,
                              "original_turn_id": str(original_turn_id) if original_turn_id else None})
        if row:
            conn.execute(
                """UPDATE agent_service_requests SET fields_json = ?, status = ?, confirmation_id = ?,
                   confirmation_expires_at = ?, updated_at = ? WHERE request_ref = ?""",
                (payload, status, confirmation_id, _iso(expires_at) if expires_at else None, _iso(now), request_ref),
            )
        else:
            conn.execute(
                """INSERT INTO agent_service_requests (request_ref, customer_key, conversation_id, service,
                   fields_json, status, confirmation_id, confirmation_expires_at, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (request_ref, principal.customer_key, str(conversation_id), service.key, payload, status,
                 confirmation_id, _iso(expires_at) if expires_at else None, _iso(now), _iso(now)),
            )
        conn.commit()
    preview = _preview(service, values, ctx)
    result = {
        "service": service.key,
        "title": service.title,
        "request_ref": request_ref,
        "status": status,
        **state,
        **({"ignored_unknown_fields": unknown} if unknown else {}),
        **({"preview": preview} if preview else {}),
    }
    if confirmation_id:
        result["confirmation"] = {
            "confirmation_id": confirmation_id,
            "conversation_id": str(conversation_id),
            "original_turn_id": str(original_turn_id),
            "expires_at": expires_at.isoformat(),
            "effect": service.effect,
        }
    return result


def cancel_form(principal, conversation_id, service_key: str | None = None) -> dict:
    with _db() as conn:
        params = [principal.customer_key, str(conversation_id)]
        query = """UPDATE agent_service_requests SET status = 'CANCELLED', confirmation_id = NULL, updated_at = ?
                   WHERE customer_key = ? AND conversation_id = ? AND status IN ('DRAFT','AWAITING_CONFIRMATION')"""
        if service_key:
            query += " AND service = ?"
            params.append(service_key)
        count = conn.execute(query, [_iso(_now()), *params]).rowcount
        conn.commit()
    return {"cancelled": count}


_RESULT_KEYS = ("card_last_four", "account_last_four", "deposit_number", "interest_rate_pct", "maturity_amount",
                "maturity_date", "monthly_emi", "transaction_reference", "balance_after", "delivery_eta", "physical_card_eta")


def completed_requests(principal, conversation_id, limit: int = 8) -> list[dict]:
    """Requests this customer submitted in this conversation, with their outcomes (ground truth)."""
    with _db() as conn:
        rows = conn.execute(
            """SELECT request_ref, service, outcome_status, result_json, updated_at FROM agent_service_requests
               WHERE customer_key = ? AND conversation_id = ? AND status = 'SUBMITTED'
               ORDER BY updated_at DESC LIMIT ?""",
            (principal.customer_key, str(conversation_id), limit),
        ).fetchall()
    out = []
    for r in rows:
        result = json.loads(r["result_json"]) if r["result_json"] else {}
        out.append({
            "request_ref": r["request_ref"],
            "service": SERVICES[r["service"]].title if r["service"] in SERVICES else r["service"],
            "outcome": r["outcome_status"],
            "headline": result.get("headline"),
            **{k: result[k] for k in _RESULT_KEYS if result.get(k) not in (None, "")},
        })
    return out


def list_requests(principal, limit: int = 10) -> list[dict]:
    with _db() as conn:
        _expire(conn)
        rows = conn.execute(
            """SELECT request_ref, service, status, outcome_status, result_json, created_at, updated_at
               FROM agent_service_requests WHERE customer_key = ? AND status IN ('SUBMITTED','AWAITING_CONFIRMATION','DRAFT')
               ORDER BY updated_at DESC LIMIT ?""",
            (principal.customer_key, max(1, min(int(limit), 25))),
        ).fetchall()
    out = []
    for r in rows:
        result = json.loads(r["result_json"]) if r["result_json"] else {}
        out.append({"request_ref": r["request_ref"], "service": SERVICES[r["service"]].title if r["service"] in SERVICES else r["service"],
                    "status": r["outcome_status"] or r["status"], "submitted_at": r["updated_at"],
                    **({"details": result.get("headline")} if result.get("headline") else {}),
                    **{k: result[k] for k in _RESULT_KEYS if result.get(k) not in (None, "")}})
    return out


# ---------------------------------------------------------------------------
# Previews (deterministic numbers shown before confirmation)
# ---------------------------------------------------------------------------

def _existing_emi(ctx, conn=None) -> float:
    own = conn is None
    conn = conn or connection()
    try:
        row = conn.execute(
            """SELECT COALESCE(SUM(l.monthly_emi), 0) FROM loans l JOIN accounts a ON a.account_id = l.account_id
               WHERE a.customer_id = ? AND l.status = 'ACTIVE'""",
            (ctx["customer"]["customer_id"],),
        ).fetchone()
        return float(row[0] or 0)
    finally:
        if own:
            conn.close()


def loan_assessment(ctx, loan_type: str, amount: float, tenure: int, income: float | None) -> dict:
    terms = P.LOANS[loan_type]
    monthly = P.emi(amount, terms["rate"], tenure)
    existing = _existing_emi(ctx)
    income = income or float(ctx["customer"].get("monthly_income") or 0)
    foir = (existing + monthly) / income if income else None
    max_new_emi = max(0.0, income * P.MAX_FOIR - existing) if income else 0.0
    r = terms["rate"] / 1200
    max_amount = max_new_emi * ((1 + r) ** tenure - 1) / (r * (1 + r) ** tenure) if max_new_emi and r else 0.0
    decision = ("PRE_APPROVED" if foir is not None and foir <= 0.40
                else "UNDER_REVIEW" if foir is not None and foir <= P.MAX_FOIR else "LIKELY_DECLINED")
    return {
        "interest_rate_pct": terms["rate"],
        "monthly_emi": round(monthly),
        "total_interest": round(monthly * tenure - amount),
        "processing_fee": round(amount * terms["processing_fee_pct"] / 100),
        "existing_monthly_emis": round(existing),
        "monthly_income_used": round(income),
        "obligation_to_income_pct": round(foir * 100, 1) if foir is not None else None,
        "max_eligible_amount_for_tenure": int(min(max_amount, terms["max_amount"]) // 1000 * 1000),
        "pre_assessment": decision,
    }


def _preview(service: Service, values: dict, ctx: dict) -> dict | None:
    extra = _preview_extra(service, values, ctx)
    if extra is not None:
        return extra
    try:
        if service.key == "open_fixed_deposit" and values.get("amount") and values.get("tenure_months"):
            months = int(values["tenure_months"])
            rate = P.deposit_rate(months)
            amount = float(values["amount"])
            return {"interest_rate_pct": rate, "maturity_amount": P.fd_maturity(amount, rate, months),
                    "maturity_date": (date.today() + timedelta(days=round(months * 30.44))).isoformat()}
        if service.key == "open_recurring_deposit" and values.get("monthly_amount") and values.get("tenure_months"):
            months = int(values["tenure_months"])
            rate = P.deposit_rate(months)
            monthly = float(values["monthly_amount"])
            return {"interest_rate_pct": rate, "total_invested": monthly * months,
                    "maturity_amount": P.rd_maturity(monthly, rate, months)}
        if service.key == "loan_application" and values.get("loan_type") and values.get("amount") and values.get("tenure_months"):
            return loan_assessment(ctx, values["loan_type"], float(values["amount"]), int(values["tenure_months"]),
                                   _num(values.get("monthly_income")))
        if service.key == "new_debit_card" and values.get("card_variant"):
            return {"annual_fee": P.DEBIT_CARDS[values["card_variant"]]["annual_fee"]}
        if service.key == "new_credit_card" and values.get("card_variant"):
            v = P.CREDIT_CARDS[values["card_variant"]]
            return {"joining_fee": v["joining_fee"], "annual_fee": v["annual_fee"], "typical_limit": v["typical_limit"]}
    except (KeyError, ValueError, TypeError):
        return None
    return None


def confirmation_fields(service_key: str, values: dict) -> list[dict]:
    service = SERVICES[service_key]
    return [{"label": spec.label, "value": _display(spec, values[spec.name])}
            for spec in service.fields if values.get(spec.name) not in (None, "")]


def pending_action_payload(principal, request_ref: str) -> dict | None:
    """Build the PendingAction dict for an awaiting confirmation."""
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM agent_service_requests WHERE request_ref = ? AND customer_key = ?",
            (request_ref, principal.customer_key),
        ).fetchone()
        if row is None or row["status"] != "AWAITING_CONFIRMATION":
            return None
        ctx = customer_context(principal, conn)
    stored = json.loads(row["fields_json"])
    service = SERVICES[row["service"]]
    preview = _preview(service, stored["values"], ctx) or {}
    notes = [service.effect]
    notes.extend(_preview_notes(service.key, preview))
    return {
        "confirmation_id": row["confirmation_id"],
        "conversation_id": row["conversation_id"],
        "original_turn_id": stored.get("original_turn_id") or row["conversation_id"],
        "summary": f"Please review your {service.title} form and confirm to submit.",
        "expires_at": row["confirmation_expires_at"],
        "action": {
            "action_type": "submit_service_request",
            "request_ref": row["request_ref"],
            "service": service.key,
            "title": service.title,
            "fields": confirmation_fields(service.key, stored["values"]),
            "notes": notes,
            "is_synthetic_demo": True,
        },
    }


def _preview_notes(key, preview) -> list[str]:
    notes = list(_preview_notes_extra(key, preview))
    if key == "open_fixed_deposit" and preview:
        notes.append(f"Interest {preview['interest_rate_pct']}% p.a.; maturity value Rs.{preview['maturity_amount']:,.2f} on {preview['maturity_date']}.")
    if key == "open_recurring_deposit" and preview:
        notes.append(f"Interest {preview['interest_rate_pct']}% p.a.; you invest Rs.{preview['total_invested']:,.0f} and receive Rs.{preview['maturity_amount']:,.2f}.")
    if key == "loan_application" and preview:
        notes.append(f"EMI Rs.{preview['monthly_emi']:,} at {preview['interest_rate_pct']}% p.a.; processing fee Rs.{preview['processing_fee']:,}; "
                     f"pre-assessment: {preview['pre_assessment'].replace('_', ' ').title()}.")
    if key == "new_debit_card" and preview:
        notes.append(f"Annual fee: Rs.{preview['annual_fee']:,}.")
    if key == "new_credit_card" and preview:
        notes.append(f"Joining fee Rs.{preview['joining_fee']:,}, annual fee Rs.{preview['annual_fee']:,}; typical limit {preview['typical_limit']}.")
    return notes


# ---------------------------------------------------------------------------
# Confirmation and execution
# ---------------------------------------------------------------------------

def find_awaiting(principal, conversation_id) -> dict | None:
    with _db() as conn:
        _expire(conn)
        conn.commit()
        row = conn.execute(
            """SELECT * FROM agent_service_requests WHERE customer_key = ? AND conversation_id = ?
               AND status = 'AWAITING_CONFIRMATION' ORDER BY updated_at DESC LIMIT 1""",
            (principal.customer_key, str(conversation_id)),
        ).fetchone()
    return dict(row) if row else None


def confirm(principal: CustomerPrincipal, confirmation_id: UUID | str, *, request_ref: str, confirmed: bool) -> dict:
    """Execute or decline exactly one awaiting confirmation."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _expire(conn)
        row = conn.execute(
            "SELECT * FROM agent_service_requests WHERE confirmation_id = ?", (str(confirmation_id),)
        ).fetchone()
        if row is None or row["customer_key"] != principal.customer_key or row["request_ref"] != request_ref:
            conn.rollback()
            raise LookupError("This confirmation was not found or has expired. Ask me to prepare the form again.")
        if row["status"] != "AWAITING_CONFIRMATION":
            conn.rollback()
            raise ServiceRequestError("This form is no longer awaiting confirmation.")
        now = _now()
        if not confirmed:
            conn.execute(
                "UPDATE agent_service_requests SET status = 'CANCELLED', confirmation_id = NULL, updated_at = ? WHERE request_ref = ?",
                (_iso(now), request_ref),
            )
            conn.commit()
            return {"status": "declined", "request_ref": request_ref, "message": "Cancelled. Nothing was submitted."}
        stored = json.loads(row["fields_json"])
        values = stored["values"]
        ctx = customer_context(principal, conn)
        service = SERVICES[row["service"]]
        state = evaluate_form(service, values, stored.get("sources", {}), ctx)
        if not state["ready"]:
            conn.execute(
                "UPDATE agent_service_requests SET status = 'DRAFT', confirmation_id = NULL, updated_at = ? WHERE request_ref = ?",
                (_iso(now), request_ref),
            )
            conn.commit()
            raise ServiceRequestError("The form is no longer valid: " + " ".join(state["errors"] or ["required details are missing."]))
        try:
            result = EXECUTORS[service.key](conn, ctx, values, request_ref)
        except ServiceRequestError:
            conn.rollback()
            raise
        conn.execute(
            """UPDATE agent_service_requests SET status = 'SUBMITTED', confirmation_id = NULL, outcome_status = ?,
               result_json = ?, updated_at = ? WHERE request_ref = ?""",
            (result.get("outcome", "SUBMITTED"), json.dumps(result), _iso(now), request_ref),
        )
        conn.commit()
    _after_commit(principal, service.key, ctx)
    return {"status": "executed", "request_ref": request_ref, "service": service.title, **result}


def _account_row(ctx, values, key="account"):
    account = ctx["accounts_by_label"].get(values.get(key) or "")
    if account is None:
        raise ServiceRequestError("The selected account was not found.")
    return account


def _ist_now_text():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def _debit(conn, account, amount, merchant, category, description, ref_prefix="AGT"):
    current = conn.execute("SELECT balance, status FROM accounts WHERE account_id = ?", (account["account_id"],)).fetchone()
    if current["status"] != "ACTIVE":
        raise ServiceRequestError("The account is not active.")
    if float(current["balance"] or 0) < amount:
        raise ServiceRequestError(f"Insufficient balance: Rs.{float(current['balance']):,.2f} available.")
    reference = f"VS-{ref_prefix}-{secrets.token_hex(6).upper()}"
    conn.execute("UPDATE accounts SET balance = balance - ? WHERE account_id = ?", (amount, account["account_id"]))
    conn.execute(
        """INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status,
           reference_id, transaction_date, description) VALUES (?, 'DEBIT', ?, ?, ?, 'SUCCESS', ?, ?, ?)""",
        (account["account_id"], amount, merchant, category, reference, _ist_now_text(), description),
    )
    new_balance = conn.execute("SELECT balance FROM accounts WHERE account_id = ?", (account["account_id"],)).fetchone()[0]
    return reference, float(new_balance)


def _exec_debit_card(conn, ctx, v, ref):
    account = _account_row(ctx, v)
    last_four = f"{secrets.randbelow(9000) + 1000}"
    expiry = (date.today().replace(day=1) + timedelta(days=365 * 5)).strftime("%m/%y")
    terms = P.DEBIT_CARDS[v["card_variant"]]
    conn.execute(
        """INSERT INTO cards (account_id, card_type, last_four, status, expiry_date, card_network, cardholder_name,
           daily_limit, monthly_limit) VALUES (?, 'DEBIT', ?, 'ACTIVE', ?, ?, ?, ?, ?)""",
        (account["account_id"], last_four, expiry, v["card_variant"], v["name_on_card"],
         float(terms["daily_pos_limit"]), float(terms["daily_pos_limit"]) * 4),
    )
    return {"outcome": "ISSUED", "headline": f"{v['card_variant']} debit card xx{last_four} issued (virtual card active now)",
            "card_last_four": last_four, "expiry": expiry,
            "physical_card_eta": (date.today() + timedelta(days=7)).isoformat()}


def _exec_credit_card(conn, ctx, v, ref):
    variant = P.CREDIT_CARDS[v["card_variant"]]
    income = float(v["monthly_income"])
    outcome = "PRE_APPROVED" if income >= variant["min_monthly_income"] * 1.5 else "UNDER_REVIEW"
    return {"outcome": outcome, "headline": f"{v['card_variant']} application {outcome.replace('_', ' ').lower()}",
            "next_steps": "Credit bureau check and income verification within 2 working days."}


def _exec_savings(conn, ctx, v, ref):
    number = f"VS{secrets.randbelow(90000000) + 10000000}"
    deposit = float(v.get("initial_deposit") or 0)
    conn.execute(
        """INSERT INTO accounts (customer_id, account_number, account_type, balance, status, opened_at, opening_balance)
           VALUES (?, ?, 'SAVINGS', 0, 'ACTIVE', ?, ?)""",
        (ctx["customer"]["customer_id"], number, _iso(_now()), deposit),
    )
    new_id = conn.execute("SELECT account_id FROM accounts WHERE account_number = ?", (number,)).fetchone()[0]
    if deposit > 0:
        source = _account_row(ctx, v)
        _debit(conn, source, deposit, "Own account transfer", "TRANSFERS", f"Initial deposit to new account xx{number[-4:]}")
        conn.execute("UPDATE accounts SET balance = ? WHERE account_id = ?", (deposit, new_id))
        conn.execute(
            """INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id,
               transaction_date, description) VALUES (?, 'CREDIT', ?, 'Own account transfer', 'TRANSFERS', 'SUCCESS', ?, ?, ?)""",
            (new_id, deposit, f"VS-AGT-{secrets.token_hex(6).upper()}", _ist_now_text(), "Initial deposit"),
        )
    return {"outcome": "OPENED", "headline": f"{v['account_variant']} account xx{number[-4:]} opened",
            "account_last_four": number[-4:], "initial_deposit": deposit,
            "interest_rate_pct": P.SAVINGS_ACCOUNTS[v["account_variant"]]["interest_rate"]}


def _exec_fd(conn, ctx, v, ref):
    amount = float(v["amount"])
    months = int(v["tenure_months"])
    rate = P.deposit_rate(months)
    txn, balance = _debit(conn, _account_row(ctx, v), amount, "VaaniShield Fixed Deposit", "INVESTMENT",
                          f"FD booked for {months} months at {rate}%")
    maturity = P.fd_maturity(amount, rate, months)
    return {"outcome": "BOOKED", "headline": f"FD of {_inr(amount)} for {months} months at {rate}%",
            "deposit_number": f"FD{secrets.randbelow(9000000) + 1000000}", "interest_rate_pct": rate,
            "maturity_amount": maturity, "maturity_date": (date.today() + timedelta(days=round(months * 30.44))).isoformat(),
            "transaction_reference": txn, "balance_after": balance}


def _exec_rd(conn, ctx, v, ref):
    monthly = float(v["monthly_amount"])
    months = int(v["tenure_months"])
    rate = P.deposit_rate(months)
    txn, balance = _debit(conn, _account_row(ctx, v), monthly, "VaaniShield Recurring Deposit", "INVESTMENT",
                          f"RD first instalment ({months} months at {rate}%)")
    return {"outcome": "STARTED", "headline": f"RD of {_inr(monthly)}/month for {months} months at {rate}%",
            "interest_rate_pct": rate, "maturity_amount": P.rd_maturity(monthly, rate, months),
            "next_debit_day": int(v.get("debit_day") or 5), "transaction_reference": txn, "balance_after": balance}


def _exec_loan(conn, ctx, v, ref):
    assessment = loan_assessment(ctx, v["loan_type"], float(v["amount"]), int(v["tenure_months"]), _num(v.get("monthly_income")))
    outcome = {"PRE_APPROVED": "PRE_APPROVED", "UNDER_REVIEW": "UNDER_REVIEW"}.get(assessment["pre_assessment"], "REFERRED")
    return {"outcome": outcome, "headline": f"{v['loan_type'].title()} loan of {_inr(v['amount'])}: {outcome.replace('_', ' ').lower()}",
            **assessment, "next_steps": "Upload income proof from the Loans page; disbursal follows final approval."}


def _exec_transfer(conn, ctx, v, ref):
    amount = float(v["amount"])
    txn, balance = _debit(conn, _account_row(ctx, v), amount, v["beneficiary_name"], "TRANSFERS",
                          f"{v['mode']} to {v['beneficiary_name']} ({v['beneficiary_upi_or_account']})"
                          + (f" - {v['remarks']}" if v.get("remarks") else ""), ref_prefix=v["mode"])
    return {"outcome": "SUCCESS", "headline": f"{_inr(amount)} sent to {v['beneficiary_name']} via {v['mode']}",
            "transaction_reference": txn, "balance_after": balance}


def _exec_bill(conn, ctx, v, ref):
    amount = float(v["amount"])
    category = "UTILITIES" if v["biller_category"] in {"Electricity", "Water", "Gas"} else "BILLS"
    txn, balance = _debit(conn, _account_row(ctx, v), amount, v["biller_name"], category,
                          f"{v['biller_category']} bill, consumer {v['consumer_number']}", ref_prefix="BILL")
    return {"outcome": "PAID", "headline": f"{v['biller_name']} bill of {_inr(amount)} paid",
            "transaction_reference": txn, "balance_after": balance}


def _exec_recharge(conn, ctx, v, ref):
    amount = float(v["amount"])
    txn, balance = _debit(conn, _account_row(ctx, v), amount, f"{v['operator']} Prepaid", "BILLS",
                          f"Mobile recharge {v['mobile_number'][-4:].rjust(10, 'x')}", ref_prefix="RCH")
    return {"outcome": "SUCCESS", "headline": f"{v['operator']} recharge of {_inr(amount)} done",
            "transaction_reference": txn, "balance_after": balance}


def _exec_cheque(conn, ctx, v, ref):
    return {"outcome": "DISPATCH_SCHEDULED", "headline": f"{v['leaves']}-leaf cheque book ordered",
            "delivery_eta": (date.today() + timedelta(days=7)).isoformat()}


def _exec_card_limit(conn, ctx, v, ref):
    card = ctx["cards_by_label"][v["card"]]
    if card["status"] != "ACTIVE":
        raise ServiceRequestError("Limits can only be changed on an active card.")
    conn.execute("UPDATE cards SET daily_limit = ?, state_version = state_version + 1 WHERE card_id = ?",
                 (float(v["new_daily_limit"]), card["card_id"]))
    return {"outcome": "UPDATED", "headline": f"Daily limit on {v['card']} set to {_inr(v['new_daily_limit'])}"}


def _exec_remove_card(conn, ctx, v, ref):
    card = ctx["cards_by_label"][v["card"]]
    current = conn.execute("SELECT status FROM cards WHERE card_id = ?", (card["card_id"],)).fetchone()
    if current is None or current["status"] not in {"BLOCKED", "EXPIRED"}:
        raise ServiceRequestError("Only a blocked or expired card can be removed.")
    conn.execute("UPDATE cards SET status = 'REMOVED', state_version = state_version + 1 WHERE card_id = ?", (card["card_id"],))
    return {"outcome": "REMOVED", "headline": f"{v['card']} removed from your card list"}


def _exec_address(conn, ctx, v, ref):
    conn.execute(
        """UPDATE customers SET address_line_1 = ?, city = ?, state = ?, postal_code = ?, country = COALESCE(country, 'India'),
           profile_updated_at = ? WHERE customer_id = ?""",
        (v["address_line_1"], v["city"], v["state"], v["postal_code"], _iso(_now()), ctx["customer"]["customer_id"]),
    )
    return {"outcome": "UPDATED", "headline": "Registered address updated"}


def _exec_nominee(conn, ctx, v, ref):
    return {"outcome": "REGISTERED", "headline": f"{v['nominee_name']} ({v['nominee_relation']}) registered as nominee on {v['account']}"}


def _exec_with_address_save(executor):
    """Persist a newly supplied address to the profile when the customer had none."""
    def run(conn, ctx, v, ref):
        result = executor(conn, ctx, v, ref)
        if not ctx["customer"].get("address_line_1") and v.get("address_line_1"):
            _exec_address(conn, ctx, v, ref)
            result["profile_address_saved"] = True
        return result
    return run


EXECUTORS: dict[str, Callable] = {
    "new_debit_card": _exec_with_address_save(_exec_debit_card),
    "new_credit_card": _exec_with_address_save(_exec_credit_card),
    "open_savings_account": _exec_savings,
    "open_fixed_deposit": _exec_fd,
    "open_recurring_deposit": _exec_rd,
    "loan_application": _exec_loan,
    "fund_transfer": _exec_transfer,
    "bill_payment": _exec_bill,
    "mobile_recharge": _exec_recharge,
    "cheque_book": _exec_with_address_save(_exec_cheque),
    "card_limit_change": _exec_card_limit,
    "remove_blocked_card": _exec_remove_card,
    "update_address": _exec_address,
    "add_nominee": _exec_nominee,
}


# ===========================================================================
# Everyday-banking services (modelled on what YONO / internet-banking users do)
# ===========================================================================

_RELATIONS = ("Spouse", "Parent", "Child", "Sibling", "Other")
_FREQUENCIES = ("One-time", "Weekly", "Monthly", "Quarterly")


def _date_from_text(raw: str) -> date | None:
    text = raw.strip().casefold()
    today = datetime.now(IST).date()
    if text in {"today", "now"}:
        return today
    if text == "tomorrow":
        return today + timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _extra_context(conn, principal, customer: dict, cards: list[dict]) -> dict:
    """Deposits, saved payees and card controls used by the everyday services."""
    fds = {}
    for row in conn.execute(
        """SELECT request_ref, fields_json, result_json, updated_at FROM agent_service_requests
           WHERE customer_key = ? AND service = 'open_fixed_deposit' AND status = 'SUBMITTED'
           AND outcome_status = 'BOOKED' ORDER BY updated_at""",
        (principal.customer_key,),
    ).fetchall():
        result = json.loads(row["result_json"] or "{}")
        values = json.loads(row["fields_json"] or "{}").get("values", {})
        if not result.get("deposit_number"):
            continue
        amount = float(values.get("amount") or 0)
        label = f"FD {result['deposit_number']} ({_inr(amount)})"
        fds[label] = {
            "request_ref": row["request_ref"], "deposit_number": result["deposit_number"], "amount": amount,
            "rate": float(result.get("interest_rate_pct") or 0), "months": int(values.get("tenure_months") or 12),
            "booked_on": str(row["updated_at"])[:10], "lien": bool(result.get("lien_loan_ref")),
            "maturity_amount": result.get("maturity_amount"), "maturity_date": result.get("maturity_date"),
        }
    payees = {
        r["nickname"].casefold(): dict(r) for r in conn.execute(
            "SELECT * FROM agent_beneficiaries WHERE customer_key = ? ORDER BY id", (principal.customer_key,)
        ).fetchall()
    }
    controls = {}
    for card in cards:
        row = conn.execute("SELECT * FROM agent_card_controls WHERE card_id = ?", (card["card_id"],)).fetchone()
        controls[card["card_id"]] = dict(row) if row else {"online": "Yes", "international": "No", "contactless": "Yes", "atm": "Yes"}
    return {"fds_by_label": fds, "payees": payees, "card_controls": controls}


def _normalise_extra(spec: Field, raw: str, ctx: dict) -> tuple[str | None, str | None]:
    if spec.kind == "date":
        parsed = _date_from_text(raw)
        return (parsed.isoformat(), None) if parsed else (None, f"{spec.label} must be a date like 2026-12-05.")
    labels = tuple(ctx.get("fds_by_label", {}))
    if not labels:
        return None, "You have no active fixed deposits with VaaniShield."
    digits = "".join(ch for ch in raw if ch.isdigit())
    match = _match_option(raw, labels) or next(
        (l for l in labels if digits and digits in ctx["fds_by_label"][l]["deposit_number"]), None)
    return (match, None) if match else (None, f"Choose one of your deposits: {', '.join(labels)}.")


def _autofill_extra(service: Service, values: dict, sources: dict, ctx: dict, provided: dict) -> None:
    """Fill payee details from saved beneficiaries and current card controls."""
    if service.key in {"fund_transfer", "scheduled_transfer"} and values.get("beneficiary_name") \
            and not values.get("beneficiary_upi_or_account"):
        payee = ctx.get("payees", {}).get(str(values["beneficiary_name"]).casefold())
        if payee is None:
            payee = next((p for p in ctx.get("payees", {}).values()
                          if p["payee_name"].casefold() == str(values["beneficiary_name"]).casefold()), None)
        if payee:
            values["beneficiary_upi_or_account"] = payee["payee"]
            sources["beneficiary_upi_or_account"] = "saved payee"
            if payee.get("ifsc") and not values.get("ifsc"):
                values["ifsc"] = payee["ifsc"]
                sources["ifsc"] = "saved payee"
            if service.key == "fund_transfer" and "mode" not in provided:
                values["mode"] = "UPI" if "@" in payee["payee"] else "IMPS"
                sources["mode"] = "saved payee"
    if service.key == "card_controls" and values.get("card"):
        card = ctx["cards_by_label"].get(values["card"])
        if card:
            current = ctx.get("card_controls", {}).get(card["card_id"], {})
            for field_name, key in (("online_transactions", "online"), ("international_usage", "international"),
                                    ("contactless_payments", "contactless"), ("atm_withdrawals", "atm")):
                if field_name not in provided and sources.get(field_name) in (None, "default"):
                    values[field_name] = current.get(key, values.get(field_name))
                    sources[field_name] = "current setting"


def _age_check(scheme_key):
    def check(values, ctx):
        scheme = P.GOVT_SCHEMES[scheme_key]
        age = _num(values.get("age"))
        if age is not None and not scheme["age_min"] <= age <= scheme["age_max"]:
            return [f"{scheme['name']} is open to ages {scheme['age_min']}-{scheme['age_max']}."]
        return []
    return check


def _combine(*checks):
    def run(values, ctx):
        problems = []
        for check in checks:
            problems.extend(check(values, ctx))
        return problems
    return run


def _checks_beneficiary(values, ctx):
    problems = []
    payee = str(values.get("beneficiary_upi_or_account") or "")
    if payee and "@" not in payee and not values.get("ifsc"):
        problems.append("IFSC code is required to save a bank-account payee.")
    if str(values.get("nickname") or "").casefold() in ctx.get("payees", {}):
        problems.append(f"You already have a payee called {values['nickname']}; choose another nickname.")
    return problems


def _checks_schedule(values, ctx):
    problems = []
    start = _date_from_text(str(values.get("start_date") or "")) if values.get("start_date") else None
    if start and start < datetime.now(IST).date():
        problems.append("The start date cannot be in the past.")
    payee = str(values.get("beneficiary_upi_or_account") or "")
    if payee and "@" not in payee and not values.get("ifsc"):
        problems.append("IFSC code is required for a bank-account payee.")
    amount = _num(values.get("amount"))
    if amount is not None and amount > P.IMPS_PER_TRANSACTION_LIMIT:
        problems.append(f"Each scheduled payment can be at most Rs.{P.IMPS_PER_TRANSACTION_LIMIT:,}.")
    return problems


def _checks_stop_cheque(values, ctx):
    first, last = _num(values.get("cheque_from")), _num(values.get("cheque_to") or values.get("cheque_from"))
    if first is not None and last is not None:
        if last < first:
            return ["The last cheque number cannot be lower than the first."]
        if last - first + 1 > 50:
            return ["You can stop at most 50 cheques in one request."]
        leaves = int(last - first + 1)
        return _checks_debit_from_account("fee")({**values, "fee": str(leaves * P.STOP_CHEQUE_FEE_PER_LEAF)}, ctx)
    return []


def _checks_positive_pay(values, ctx):
    amount = _num(values.get("amount"))
    if amount is not None and amount < 50000:
        return ["Positive Pay is for cheques of Rs.50,000 or more."]
    cheque_date = _date_from_text(str(values.get("cheque_date") or "")) if values.get("cheque_date") else None
    if cheque_date and (datetime.now(IST).date() - cheque_date).days > 90:
        return ["The cheque date is more than 3 months old; the cheque is no longer valid."]
    return []


def _fd_state(ctx, label):
    fd = ctx.get("fds_by_label", {}).get(label or "")
    if fd is None:
        return None, None
    booked = _date_from_text(fd["booked_on"]) or datetime.now(IST).date()
    days = max(0, (datetime.now(IST).date() - booked).days)
    return fd, days


def _checks_close_fd(values, ctx):
    fd, _ = _fd_state(ctx, values.get("fd"))
    if fd and fd["lien"]:
        return ["This deposit secures a loan against FD. Repay that loan before closing the deposit."]
    return []


def _checks_loan_fd(values, ctx):
    fd, _ = _fd_state(ctx, values.get("fd"))
    amount = _num(values.get("amount"))
    problems = []
    if fd:
        if fd["lien"]:
            problems.append("This deposit already secures a loan.")
        cap = round(fd["amount"] * P.LOAN_AGAINST_FD["max_ltv"])
        if amount is not None and amount > cap:
            problems.append(f"You can borrow up to 90% of the deposit: {_inr(cap)}.")
        months = _num(values.get("tenure_months"))
        if months is not None and not 1 <= months <= fd["months"]:
            problems.append(f"Tenure must be between 1 and {fd['months']} months (the deposit's term).")
    return problems


def _checks_apy(values, ctx):
    problems = _age_check("APY")(values, ctx)
    return problems


def _checks_scheme_deposit(scheme_key, field="initial_deposit"):
    def check(values, ctx):
        scheme = P.GOVT_SCHEMES[scheme_key]
        amount = _num(values.get(field))
        problems = []
        if amount is not None and not scheme["min_yearly"] <= amount <= scheme["max_yearly"]:
            problems.append(f"{scheme['name']} deposits must be between Rs.{scheme['min_yearly']:,} and Rs.{scheme['max_yearly']:,} a year.")
        problems.extend(_checks_debit_from_account(field)(values, ctx))
        return problems
    return check


def _checks_ssy(values, ctx):
    age = _num(values.get("girl_age"))
    problems = []
    if age is not None and age >= P.GOVT_SCHEMES["SSY"]["girl_max_age"]:
        problems.append("Sukanya Samriddhi accounts can be opened only for a girl below 10 years.")
    problems.extend(_checks_scheme_deposit("SSY")(values, ctx))
    return problems


def _checks_sip(values, ctx):
    fund = P.MUTUAL_FUNDS.get(values.get("fund") or "")
    amount = _num(values.get("monthly_amount"))
    if fund and amount is not None and amount < fund["min_sip"]:
        return [f"The minimum SIP for {values['fund']} is Rs.{fund['min_sip']:,} a month."]
    return _checks_debit_from_account("monthly_amount")(values, ctx)


_PAYEE_FIELDS = (
    Field("beneficiary_name", "Payee (name or saved nickname)"),
    Field("beneficiary_upi_or_account", "UPI ID or account number", "upi_or_account"),
    Field("ifsc", "IFSC (bank accounts only)", required=False),
)

NEW_SERVICES = (
    Service("add_beneficiary", "Add Payee", "Save a payee so future transfers need only their nickname.",
            (Field("nickname", "Nickname", help="e.g. Mom, Landlord"),
             Field("payee_name", "Payee's full name"),
             Field("beneficiary_upi_or_account", "UPI ID or account number", "upi_or_account"),
             Field("ifsc", "IFSC (bank accounts only)", required=False)),
            "The payee is saved now; transfers to new payees are capped at Rs.50,000 for the first 24 hours.",
            _checks_beneficiary),
    Service("scheduled_transfer", "Scheduled Transfer", "Set up a one-time future or recurring transfer (standing instruction).",
            (*_PAYEE_FIELDS,
             Field("amount", "Amount per transfer (Rs.)", "amount"),
             Field("frequency", "Frequency", "choice", options=_FREQUENCIES, default="Monthly"),
             Field("start_date", "First transfer on", "date"),
             Field("installments", "Number of transfers", "int", default="12"),
             _account_field("account", "From account")),
            "Each transfer is debited automatically on schedule; you can cancel any time before a due date.",
            _checks_schedule),
    Service("bill_autopay", "Bill Auto-pay", "Register a biller for automatic monthly payment (e-mandate).",
            (Field("biller_category", "Biller category", "choice",
                   options=("Electricity", "Mobile postpaid", "Broadband", "DTH", "Water", "Gas", "Credit card", "Insurance")),
             Field("biller_name", "Biller"),
             Field("consumer_number", "Consumer / account number"),
             Field("max_amount", "Maximum per bill (Rs.)", "amount"),
             _account_field("account", "Pay from account")),
            "Bills up to the maximum are paid automatically on their due date; larger bills need your approval."),
    Service("card_controls", "Card Controls", "Turn online, international, contactless or ATM use on or off for a card.",
            (Field("card", "Card", "card", autofill="primary_card"),
             Field("online_transactions", "Online / e-commerce", "yesno", default="Yes"),
             Field("international_usage", "International use", "yesno", default="No"),
             Field("contactless_payments", "Contactless (tap & pay)", "yesno", default="Yes"),
             Field("atm_withdrawals", "ATM withdrawals", "yesno", default="Yes")),
            "The new settings apply to the card immediately."),
    Service("stop_cheque", "Stop Cheque Payment", "Stop payment of one cheque or a range of cheques.",
            (_account_field("account", "Account"),
             Field("cheque_from", "Cheque number (first)", "int"),
             Field("cheque_to", "Cheque number (last, if a range)", "int", required=False),
             Field("reason", "Reason", "choice", options=("Lost", "Stolen", "Wrong details", "Payment dispute", "Other"))),
            f"Payment is stopped immediately; a fee of Rs.{P.STOP_CHEQUE_FEE_PER_LEAF} per cheque is debited.",
            _checks_stop_cheque),
    Service("positive_pay", "Positive Pay (Cheque)", "Register details of a high-value cheque you issued so it is verified before payment.",
            (_account_field("account", "Account"),
             Field("cheque_number", "Cheque number", "int"),
             Field("cheque_date", "Cheque date", "date"),
             Field("amount", "Cheque amount (Rs.)", "amount"),
             Field("payee_name", "Payee name")),
            "The cheque will be honoured only if it matches these details.",
            _checks_positive_pay),
    Service("close_fixed_deposit", "Close Fixed Deposit", "Close a fixed deposit before maturity.",
            (Field("fd", "Deposit", "fd"), _account_field("account", "Credit to account"),
             Field("reason", "Reason", required=False)),
            f"Interest is recalculated for the period held at the applicable rate minus {P.FD_PREMATURE_PENALTY_PCT}%; proceeds are credited now.",
            _checks_close_fd),
    Service("loan_against_fd", "Loan Against FD", "Borrow up to 90% of a fixed deposit instantly; the deposit keeps earning interest.",
            (Field("fd", "Deposit", "fd"), Field("amount", "Loan amount (Rs.)", "amount"),
             Field("tenure_months", "Tenure (months)", "int"), _account_field("account", "Credit to account")),
            "The loan is credited immediately; the deposit is marked as security until the loan is repaid.",
            _checks_loan_fd),
    Service("enroll_pmjjby", "Enrol in PMJJBY", "Life cover of Rs.2 lakh for Rs.436 a year.",
            (_account_field("account", "Premium from account"), Field("age", "Your age", "int"),
             Field("nominee_name", "Nominee name"), Field("nominee_relation", "Nominee relation", "choice", options=_RELATIONS)),
            "Cover starts after the first premium of Rs.436 is debited; it renews automatically every June.",
            _combine(_age_check("PMJJBY"), lambda v, c: _checks_debit_from_account("premium")({**v, "premium": "436"}, c))),
    Service("enroll_pmsby", "Enrol in PMSBY", "Accident cover of Rs.2 lakh for Rs.20 a year.",
            (_account_field("account", "Premium from account"), Field("age", "Your age", "int"),
             Field("nominee_name", "Nominee name"), Field("nominee_relation", "Nominee relation", "choice", options=_RELATIONS)),
            "Cover starts after the first premium of Rs.20 is debited; it renews automatically every June.",
            _combine(_age_check("PMSBY"), lambda v, c: _checks_debit_from_account("premium")({**v, "premium": "20"}, c))),
    Service("enroll_apy", "Enrol in Atal Pension Yojana", "A guaranteed monthly pension from age 60.",
            (_account_field("account", "Contribution from account"), Field("age", "Your age", "int"),
             Field("monthly_pension", "Pension you want (Rs./month)", "choice", options=("1000", "2000", "3000", "4000", "5000")),
             Field("nominee_name", "Nominee name"), Field("nominee_relation", "Nominee relation", "choice", options=_RELATIONS)),
            "Your monthly contribution is auto-debited until age 60; the first contribution is debited now.",
            _checks_apy),
    Service("open_ppf", "Open PPF Account", "Open a Public Provident Fund account (15 years, tax-free).",
            (_account_field("account", "Fund from account"), Field("initial_deposit", "First deposit (Rs.)", "amount"),
             Field("nominee_name", "Nominee name"), Field("nominee_relation", "Nominee relation", "choice", options=_RELATIONS)),
            "The PPF account opens now with your first deposit; deposit at least Rs.500 every financial year.",
            _checks_scheme_deposit("PPF")),
    Service("open_ssy", "Open Sukanya Samriddhi Account", "Savings account for a girl child below 10.",
            (Field("girl_name", "Girl's name"), Field("girl_age", "Girl's age (years)", "int"),
             Field("guardian_relation", "Your relation", "choice", options=("Father", "Mother", "Legal guardian")),
             Field("initial_deposit", "First deposit (Rs.)", "amount"), _account_field("account", "Fund from account")),
            "The account opens now; deposit at least Rs.250 every financial year for 15 years.",
            _checks_ssy),
    Service("start_sip", "Start SIP", "Start a monthly mutual-fund SIP from the VaaniShield fund shelf.",
            (Field("fund", "Fund", "choice", options=tuple(P.MUTUAL_FUNDS)),
             Field("monthly_amount", "Monthly amount (Rs.)", "amount"),
             Field("sip_date", "SIP date (1-28)", "int", default="5"),
             _account_field("account", "Debit from account")),
            "The first instalment is invested now; later ones are auto-debited every month. Mutual fund returns are not guaranteed.",
            _checks_sip),
    Service("submit_form_15g_15h", "Submit Form 15G / 15H", "Ask the bank not to deduct TDS on deposit interest this year.",
            (Field("form", "Form", "choice", options=("Form 15G (below 60 years)", "Form 15H (60 years and above)")),
             Field("financial_year", "Financial year", default="2026-27"),
             Field("pan_number", "PAN", "pan", sensitive=True),
             Field("estimated_income", "Estimated total income this year (Rs.)", "amount")),
            "The declaration is filed for all your deposits this financial year. Submit it only if your total income is below the taxable limit."),
    Service("update_mobile", "Update Mobile Number", "Change the mobile number registered with the bank.",
            (Field("new_mobile", "New mobile number", "phone"),),
            "Alerts and OTPs go to the new number from now on. (A real bank would verify both numbers with OTPs.)"),
)
SERVICES.update({s.key: s for s in NEW_SERVICES})


def _preview_extra(service: Service, values: dict, ctx: dict) -> dict | None:
    try:
        if service.key in {"close_fixed_deposit", "loan_against_fd"} and values.get("fd"):
            fd, days = _fd_state(ctx, values["fd"])
            if not fd:
                return None
            if service.key == "close_fixed_deposit":
                held_months = days / 30.44
                rate = max(0.0, P.deposit_rate(max(1, int(held_months))) - P.FD_PREMATURE_PENALTY_PCT) if days >= 7 else 0.0
                interest = round(fd["amount"] * rate / 100 * days / 365, 2)
                return {"days_held": days, "applied_rate_pct": round(rate, 2), "interest": interest,
                        "payout": round(fd["amount"] + interest, 2)}
            rate = fd["rate"] + P.LOAN_AGAINST_FD["rate_over_fd"]
            amount = _num(values.get("amount"))
            months = _num(values.get("tenure_months"))
            out = {"max_loan": round(fd["amount"] * P.LOAN_AGAINST_FD["max_ltv"]), "interest_rate_pct": rate}
            if amount and months:
                out["monthly_emi"] = round(P.emi(amount, rate, int(months)))
            return out
        if service.key == "enroll_apy" and values.get("age") and values.get("monthly_pension"):
            return {"monthly_contribution": P.apy_contribution(int(values["age"]), int(values["monthly_pension"]))}
        if service.key == "stop_cheque" and values.get("cheque_from"):
            leaves = int(_num(values.get("cheque_to") or values["cheque_from"]) - _num(values["cheque_from"]) + 1)
            return {"cheques": leaves, "fee": leaves * P.STOP_CHEQUE_FEE_PER_LEAF}
        if service.key == "scheduled_transfer" and values.get("amount") and values.get("installments"):
            return {"total": float(values["amount"]) * int(values["installments"])}
        if service.key in {"open_ppf", "open_ssy"} and values.get("initial_deposit"):
            scheme = P.GOVT_SCHEMES["PPF" if service.key == "open_ppf" else "SSY"]
            return {"interest_rate_pct": scheme["rate"]}
    except (KeyError, ValueError, TypeError):
        return None
    return None


def _preview_notes_extra(key, preview) -> list[str]:
    if not preview:
        return []
    if key == "close_fixed_deposit":
        return [f"Held {preview['days_held']} days at {preview['applied_rate_pct']}% (after penalty): interest {_inr(preview['interest'])}, payout {_inr(preview['payout'])}."]
    if key == "loan_against_fd":
        note = f"Rate {preview['interest_rate_pct']}% p.a. (FD rate + 1%); you can borrow up to {_inr(preview['max_loan'])}."
        if preview.get("monthly_emi"):
            note += f" EMI {_inr(preview['monthly_emi'])}."
        return [note]
    if key == "enroll_apy":
        return [f"Monthly contribution: {_inr(preview['monthly_contribution'])} until age 60."]
    if key == "stop_cheque":
        return [f"{preview['cheques']} cheque(s); fee {_inr(preview['fee'])}."]
    if key == "scheduled_transfer":
        return [f"Total over the schedule: {_inr(preview['total'])}."]
    if key in {"open_ppf", "open_ssy"}:
        return [f"Current interest rate: {preview['interest_rate_pct']}% p.a. (set quarterly by the Government)."]
    return []


def _credit(conn, account, amount, merchant, category, description, ref_prefix="AGT"):
    reference = f"VS-{ref_prefix}-{secrets.token_hex(6).upper()}"
    conn.execute("UPDATE accounts SET balance = balance + ? WHERE account_id = ?", (amount, account["account_id"]))
    conn.execute(
        """INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status,
           reference_id, transaction_date, description) VALUES (?, 'CREDIT', ?, ?, ?, 'SUCCESS', ?, ?, ?)""",
        (account["account_id"], amount, merchant, category, reference, _ist_now_text(), description),
    )
    balance = conn.execute("SELECT balance FROM accounts WHERE account_id = ?", (account["account_id"],)).fetchone()[0]
    return reference, float(balance)


def _mark_fd(conn, request_ref, **updates):
    row = conn.execute("SELECT result_json FROM agent_service_requests WHERE request_ref = ?", (request_ref,)).fetchone()
    result = json.loads(row["result_json"] or "{}")
    result.update(updates)
    outcome = "CLOSED" if updates.get("closed_on") else None
    conn.execute(
        "UPDATE agent_service_requests SET result_json = ?, outcome_status = COALESCE(?, outcome_status) WHERE request_ref = ?",
        (json.dumps(result), outcome, request_ref),
    )


def _exec_add_beneficiary(conn, ctx, v, ref):
    conn.execute(
        """INSERT INTO agent_beneficiaries (customer_key, nickname, payee_name, payee, ifsc, created_at)
           VALUES ((SELECT customer_key FROM customers WHERE customer_id = ?), ?, ?, ?, ?, ?)""",
        (ctx["customer"]["customer_id"], v["nickname"], v["payee_name"], v["beneficiary_upi_or_account"],
         v.get("ifsc"), _iso(_now())),
    )
    return {"outcome": "SAVED", "headline": f"{v['payee_name']} saved as payee \"{v['nickname']}\""}


def _exec_scheduled_transfer(conn, ctx, v, ref):
    return {"outcome": "SCHEDULED", "headline": f"{v['frequency']} transfer of {_inr(v['amount'])} to {v['beneficiary_name']} set up",
            "first_transfer": v["start_date"], "transfers": int(v.get("installments") or 1)}


def _exec_bill_autopay(conn, ctx, v, ref):
    return {"outcome": "REGISTERED", "headline": f"Auto-pay set for {v['biller_name']} (up to {_inr(v['max_amount'])} per bill)"}


def _exec_card_controls(conn, ctx, v, ref):
    card = ctx["cards_by_label"][v["card"]]
    if card["status"] not in {"ACTIVE", "FROZEN"}:
        raise ServiceRequestError("Controls can only be changed on an active or frozen card.")
    conn.execute(
        """INSERT INTO agent_card_controls (card_id, online, international, contactless, atm, updated_at)
           VALUES (?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET online = excluded.online,
           international = excluded.international, contactless = excluded.contactless, atm = excluded.atm,
           updated_at = excluded.updated_at""",
        (card["card_id"], v["online_transactions"], v["international_usage"], v["contactless_payments"],
         v["atm_withdrawals"], _iso(_now())),
    )
    on = [n for n, k in (("online", "online_transactions"), ("international", "international_usage"),
                         ("contactless", "contactless_payments"), ("ATM", "atm_withdrawals")) if v[k] == "Yes"]
    return {"outcome": "UPDATED", "headline": f"Card controls updated on {v['card']}: {', '.join(on) or 'all usage'} {'on' if on else 'off'}"}


def _exec_stop_cheque(conn, ctx, v, ref):
    first = int(v["cheque_from"])
    last = int(v.get("cheque_to") or first)
    fee = (last - first + 1) * P.STOP_CHEQUE_FEE_PER_LEAF
    txn, balance = _debit(conn, _account_row(ctx, v), fee, "VaaniShield Service Charges", "OTHER",
                          f"Stop payment fee, cheques {first}-{last}", ref_prefix="FEE")
    span = f"{first}" if first == last else f"{first}-{last}"
    return {"outcome": "STOPPED", "headline": f"Payment stopped for cheque {span}", "transaction_reference": txn, "balance_after": balance}


def _exec_positive_pay(conn, ctx, v, ref):
    return {"outcome": "REGISTERED", "headline": f"Cheque {v['cheque_number']} for {_inr(v['amount'])} registered under Positive Pay"}


def _exec_close_fd(conn, ctx, v, ref):
    fd, days = _fd_state(ctx, v["fd"])
    if not fd or fd["lien"]:
        raise ServiceRequestError("This deposit cannot be closed right now.")
    preview = _preview_extra(SERVICES["close_fixed_deposit"], v, ctx)
    txn, balance = _credit(conn, _account_row(ctx, v), preview["payout"], "VaaniShield Fixed Deposit", "INVESTMENT",
                           f"Premature closure of FD {fd['deposit_number']}", ref_prefix="FDCL")
    _mark_fd(conn, fd["request_ref"], closed_on=datetime.now(IST).date().isoformat(), payout=preview["payout"])
    return {"outcome": "CLOSED", "headline": f"FD {fd['deposit_number']} closed; {_inr(preview['payout'])} credited",
            "transaction_reference": txn, "balance_after": balance}


def _exec_loan_fd(conn, ctx, v, ref):
    fd, _ = _fd_state(ctx, v["fd"])
    if not fd or fd["lien"]:
        raise ServiceRequestError("This deposit cannot secure a loan right now.")
    amount, months = float(v["amount"]), int(v["tenure_months"])
    rate = fd["rate"] + P.LOAN_AGAINST_FD["rate_over_fd"]
    monthly = P.emi(amount, rate, months)
    account = _account_row(ctx, v)
    next_emi = (datetime.now(IST).date() + timedelta(days=30)).isoformat()
    conn.execute(
        """INSERT INTO loans (account_id, loan_type, principal_amount, interest_rate, tenure_months, outstanding_amount,
           status, monthly_emi, remaining_tenure_months, next_emi_date) VALUES (?, 'LOAN_AGAINST_FD', ?, ?, ?, ?, 'ACTIVE', ?, ?, ?)""",
        (account["account_id"], amount, rate, months, amount, monthly, months, next_emi),
    )
    txn, balance = _credit(conn, account, amount, "VaaniShield Loan Against FD", "TRANSFERS",
                           f"Loan against FD {fd['deposit_number']} disbursed", ref_prefix="LAFD")
    _mark_fd(conn, fd["request_ref"], lien_loan_ref=ref)
    return {"outcome": "DISBURSED", "headline": f"Loan of {_inr(amount)} against FD {fd['deposit_number']} credited",
            "monthly_emi": monthly, "interest_rate_pct": rate, "transaction_reference": txn, "balance_after": balance}


def _exec_scheme_premium(scheme_key, premium):
    def run(conn, ctx, v, ref):
        scheme = P.GOVT_SCHEMES[scheme_key]
        txn, balance = _debit(conn, _account_row(ctx, v), premium, scheme["name"], "INSURANCE",
                              f"{scheme_key} annual premium", ref_prefix=scheme_key)
        return {"outcome": "ENROLLED", "headline": f"Enrolled in {scheme_key}; cover of {_inr(scheme['cover'])} is active",
                "transaction_reference": txn, "balance_after": balance}
    return run


def _exec_apy(conn, ctx, v, ref):
    contribution = P.apy_contribution(int(v["age"]), int(v["monthly_pension"]))
    txn, balance = _debit(conn, _account_row(ctx, v), contribution, "Atal Pension Yojana", "INVESTMENT",
                          "APY first monthly contribution", ref_prefix="APY")
    return {"outcome": "ENROLLED", "headline": f"Enrolled in APY for a {_inr(v['monthly_pension'])} monthly pension",
            "transaction_reference": txn, "balance_after": balance}


def _exec_scheme_account(scheme_key):
    def run(conn, ctx, v, ref):
        scheme = P.GOVT_SCHEMES[scheme_key]
        amount = float(v["initial_deposit"])
        txn, balance = _debit(conn, _account_row(ctx, v), amount, scheme["name"], "INVESTMENT",
                              f"{scheme_key} account opening deposit", ref_prefix=scheme_key)
        number = f"{scheme_key}{secrets.randbelow(9000000) + 1000000}"
        who = f" for {v['girl_name']}" if v.get("girl_name") else ""
        return {"outcome": "OPENED", "headline": f"{scheme_key} account {number} opened{who} with {_inr(amount)}",
                "interest_rate_pct": scheme["rate"], "transaction_reference": txn, "balance_after": balance}
    return run


def _exec_sip(conn, ctx, v, ref):
    amount = float(v["monthly_amount"])
    txn, balance = _debit(conn, _account_row(ctx, v), amount, v["fund"], "INVESTMENT", "SIP first instalment", ref_prefix="SIP")
    return {"outcome": "STARTED", "headline": f"SIP of {_inr(amount)}/month in {v['fund']} started",
            "transaction_reference": txn, "balance_after": balance}


def _exec_15g(conn, ctx, v, ref):
    return {"outcome": "FILED", "headline": f"{v['form'].split(' (')[0]} filed for FY {v['financial_year']}"}


def _exec_update_mobile(conn, ctx, v, ref):
    conn.execute("UPDATE customers SET phone = ?, profile_updated_at = ? WHERE customer_id = ?",
                 (v["new_mobile"], _iso(_now()), ctx["customer"]["customer_id"]))
    return {"outcome": "UPDATED", "headline": f"Registered mobile changed to xxxxxx{v['new_mobile'][-4:]}"}


EXECUTORS.update({
    "add_beneficiary": _exec_add_beneficiary,
    "scheduled_transfer": _exec_scheduled_transfer,
    "bill_autopay": _exec_bill_autopay,
    "card_controls": _exec_card_controls,
    "stop_cheque": _exec_stop_cheque,
    "positive_pay": _exec_positive_pay,
    "close_fixed_deposit": _exec_close_fd,
    "loan_against_fd": _exec_loan_fd,
    "enroll_pmjjby": _exec_scheme_premium("PMJJBY", 436),
    "enroll_pmsby": _exec_scheme_premium("PMSBY", 20),
    "enroll_apy": _exec_apy,
    "open_ppf": _exec_scheme_account("PPF"),
    "open_ssy": _exec_scheme_account("SSY"),
    "start_sip": _exec_sip,
    "submit_form_15g_15h": _exec_15g,
    "update_mobile": _exec_update_mobile,
})


def _after_commit(principal, service_key: str, ctx: dict) -> None:
    """Follow-up work that needs its own transaction (never fails the confirmed request)."""
    if service_key != "loan_against_fd":
        return
    try:
        from services.banking_service import get_loan_details
        from services.loan_schedule_service import generate_loan_repayment_schedule

        customer_id = ctx["customer"]["customer_id"]
        for loan in get_loan_details(customer_id):
            if loan.get("loan_type") == "LOAN_AGAINST_FD" and loan.get("status") == "ACTIVE" and loan.get("loan_ref"):
                try:
                    generate_loan_repayment_schedule(customer_id, loan["loan_ref"])
                except Exception:
                    continue  # already scheduled or not schedulable
    except Exception:
        pass
