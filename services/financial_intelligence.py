"""Customer-scoped financial intelligence calculations using Decimal precision."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from statistics import median
import calendar
import re

from services.database import get_connection

CURRENCY_QUANT = Decimal("0.01")
IST = timezone(timedelta(hours=5, minutes=30))
REVERSAL_DESC_RE = re.compile(r"^\s*(?:reversal|reversed)\b", re.IGNORECASE)
REFUND_DESC_RE = re.compile(r"^\s*refund\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _today_ist(as_of_date=None) -> date:
    if isinstance(as_of_date, datetime):
        if as_of_date.tzinfo is not None:
            return as_of_date.astimezone(IST).date()
        return as_of_date.date()
    if isinstance(as_of_date, date):
        return as_of_date
    if isinstance(as_of_date, str) and as_of_date.strip():
        return date.fromisoformat(as_of_date.strip()[:10])
    return datetime.now(IST).date()


def parse_ist_date(raw_value) -> date | None:
    """Parse a transaction timestamp into an Asia/Kolkata calendar date."""
    if isinstance(raw_value, datetime):
        if raw_value.tzinfo is not None and raw_value.utcoffset() is not None:
            return raw_value.astimezone(IST).date()
        return raw_value.date()
    if isinstance(raw_value, date):
        return raw_value
    if not raw_value:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None and dt.utcoffset() is not None:
            return dt.astimezone(IST).date()
        return dt.date()
    except ValueError:
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":
            try:
                return date.fromisoformat(text[:10])
            except ValueError:
                return None
    return None


def _shift_month(year: int, month: int, delta_months: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta_months
    return divmod(total, 12)[0], (divmod(total, 12)[1] + 1)


def resolve_reporting_period(
    period_key: str | None = None,
    *,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    year: int | None = None,
    month: int | None = None,
    as_of_date: str | date | datetime | None = None,
) -> dict:
    """Resolve Indian banking reporting periods using Asia/Kolkata calendar boundaries.

    Rolling multi-month policy (consistent across all services):
    - `last_three_months`: current IST calendar month + 2 previous calendar months
      (e.g., on 2026-11-27 IST -> 2026-09-01 through 2026-11-27, covering Sep, Oct, Nov 2026).
    - `last_six_months`: current IST calendar month + 5 previous calendar months
      (e.g., on 2026-11-27 IST -> 2026-06-01 through 2026-11-27).
    - `this_financial_year`: Indian FY (April 1 to March 31), capped at `as_of_date`.
    - `previous_financial_year`: preceding completed Indian FY (April 1 to March 31).
    """
    ref = _today_ist(as_of_date)
    key = str(period_key or "").strip().lower().replace("-", "_").replace(" ", "_")

    if start_date is not None or end_date is not None:
        s_dt = parse_ist_date(start_date) if start_date is not None else ref.replace(day=1)
        e_dt = parse_ist_date(end_date) if end_date is not None else ref
        if s_dt is None or e_dt is None or s_dt > e_dt:
            raise ValueError("Invalid custom date range: start_date must be <= end_date.")
        return {
            "period_key": key or "custom_date_range",
            "period_label": f"{s_dt.isoformat()} to {e_dt.isoformat()} (IST)",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "custom_date_range",
        }

    if year is not None and month is not None:
        y, m = int(year), int(month)
        if not 1 <= m <= 12:
            raise ValueError("Month must be between 1 and 12.")
        last_day = calendar.monthrange(y, m)[1]
        s_dt = date(y, m, 1)
        e_dt = date(y, m, last_day)
        return {
            "period_key": "calendar_month",
            "period_label": f"{calendar.month_name[m]} {y}",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "calendar_month",
        }

    if key in {"this_month", "current_month"}:
        s_dt = date(ref.year, ref.month, 1)
        e_dt = ref
        label = f"This Month ({calendar.month_name[ref.month]} {ref.year}, {s_dt.isoformat()} to {e_dt.isoformat()} IST)"
        return {
            "period_key": "this_month",
            "period_label": label,
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "current_calendar_month_to_date",
        }

    if key in {"last_month", "previous_month"}:
        py, pm = _shift_month(ref.year, ref.month, -1)
        s_dt = date(py, pm, 1)
        e_dt = date(py, pm, calendar.monthrange(py, pm)[1])
        return {
            "period_key": "last_month",
            "period_label": f"Last Month ({calendar.month_name[pm]} {py})",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "previous_completed_calendar_month",
        }

    if key in {"last_three_months", "last_3_months", "past_3_months", "past_three_months", "three_months"}:
        sy, sm = _shift_month(ref.year, ref.month, -2)
        s_dt = date(sy, sm, 1)
        e_dt = ref
        return {
            "period_key": "last_three_months",
            "period_label": f"Last 3 Months ({calendar.month_abbr[sm]}–{calendar.month_abbr[ref.month]} {ref.year}, {s_dt.isoformat()} to {e_dt.isoformat()} IST)",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "current_month_plus_two_previous_calendar_months",
        }

    if key in {"last_six_months", "last_6_months", "past_6_months", "past_six_months", "six_months"}:
        sy, sm = _shift_month(ref.year, ref.month, -5)
        s_dt = date(sy, sm, 1)
        e_dt = ref
        return {
            "period_key": "last_six_months",
            "period_label": f"Last 6 Months ({calendar.month_abbr[sm]} {sy}–{calendar.month_abbr[ref.month]} {ref.year}, {s_dt.isoformat()} to {e_dt.isoformat()} IST)",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "current_month_plus_five_previous_calendar_months",
        }

    if key in {"this_financial_year", "current_financial_year", "this_fy", "current_fy"}:
        fy_start_year = ref.year if ref.month >= 4 else ref.year - 1
        s_dt = date(fy_start_year, 4, 1)
        e_dt = ref
        return {
            "period_key": "this_financial_year",
            "period_label": f"FY {fy_start_year}-{str(fy_start_year + 1)[-2:]} ({s_dt.isoformat()} to {e_dt.isoformat()} IST)",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "indian_financial_year_april_to_march",
        }

    if key in {"previous_financial_year", "last_financial_year", "previous_fy", "last_fy"}:
        fy_start_year = (ref.year if ref.month >= 4 else ref.year - 1) - 1
        s_dt = date(fy_start_year, 4, 1)
        e_dt = date(fy_start_year + 1, 3, 31)
        return {
            "period_key": "previous_financial_year",
            "period_label": f"FY {fy_start_year}-{str(fy_start_year + 1)[-2:]} ({s_dt.isoformat()} to {e_dt.isoformat()} IST)",
            "period_start": s_dt.isoformat(),
            "period_end": e_dt.isoformat(),
            "timezone": "Asia/Kolkata",
            "policy": "previous_indian_financial_year_april_to_march",
        }

    raise ValueError(f"Unsupported reporting period: {period_key!r}")


def parse_reporting_period_from_text(text: str, *, as_of_date=None) -> dict | None:
    """Extract a multi-month, financial-year, monthly, or custom date period from English/Hindi/Kannada text."""
    raw = str(text or "").strip()
    if not raw:
        return None
    lowered = raw.casefold()

    iso_dates = _ISO_DATE_RE.findall(raw)
    if len(iso_dates) >= 2:
        d1, d2 = sorted((iso_dates[0], iso_dates[1]))
        return resolve_reporting_period(start_date=d1, end_date=d2, as_of_date=as_of_date)

    if re.search(
        r"\b(?:last|past|over\s+the\s+last|over\s+the\s+past|previous)\s+(?:three|3)\s+months?\b"
        r"|(?:पिछले|गत)\s*(?:तीन|3)\s*(?:महीन[ेों]|माह)"
        r"|(?:ಕಳೆದ|ಹಿಂದಿನ)\s*(?:ಮೂರು|3)\s*(?:ತಿಂಗಳ|ತಿಂಗಳು)",
        raw,
        re.IGNORECASE,
    ):
        return resolve_reporting_period("last_three_months", as_of_date=as_of_date)

    if re.search(
        r"\b(?:last|past|over\s+the\s+last|over\s+the\s+past|previous)\s+(?:six|6)\s+months?\b"
        r"|(?:पिछले|गत)\s*(?:छह|6)\s*(?:महीन[ेों]|माह)"
        r"|(?:ಕಳೆದ|ಹಿಂದಿನ)\s*(?:ಆರು|6)\s*(?:ತಿಂಗಳ|ತಿಂಗಳು)",
        raw,
        re.IGNORECASE,
    ):
        return resolve_reporting_period("last_six_months", as_of_date=as_of_date)

    if re.search(
        r"\b(?:previous|last)\s+(?:financial\s+year|fiscal\s+year|fy)\b"
        r"|(?:पिछले|गत)\s*(?:वित्त|वित्तीय)\s*वर्ष"
        r"|(?:ಕಳೆದ|ಹಿಂದಿನ)\s*ಆರ್ಥಿಕ\s*ವರ್ಷ",
        raw,
        re.IGNORECASE,
    ):
        return resolve_reporting_period("previous_financial_year", as_of_date=as_of_date)

    if re.search(
        r"\b(?:this|current)\s+(?:financial\s+year|fiscal\s+year|fy)\b"
        r"|(?:इस|वर्तमान)\s*(?:वित्त|वित्तीय)\s*वर्ष"
        r"|(?:ಈ|ಪ್ರಸ್ತುತ)\s*ಆರ್ಥಿಕ\s*ವರ್ಷ",
        raw,
        re.IGNORECASE,
    ):
        return resolve_reporting_period("this_financial_year", as_of_date=as_of_date)

    if re.search(
        r"\b(?:last|previous|past)\s+month\b|पिछले\s+महीने|ಕಳೆದ\s+ತಿಂಗಳ",
        lowered,
        re.IGNORECASE,
    ):
        return resolve_reporting_period("last_month", as_of_date=as_of_date)

    if re.search(
        r"\b(?:this|current)\s+month\b|इस\s+महीने|ಈ\s+ತಿಂಗಳ",
        lowered,
        re.IGNORECASE,
    ):
        return resolve_reporting_period("this_month", as_of_date=as_of_date)

    return None


def to_decimal(value, default=Decimal("0")):
    """Safely convert numeric or string values to finite Decimal."""
    if value is None or value == "" or isinstance(value, bool):
        return default
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return default
    if not dec.is_finite():
        return default
    return dec


def quantize_currency(value):
    """Quantize a Decimal to two decimal places using ROUND_HALF_UP."""
    return to_decimal(value).quantize(CURRENCY_QUANT, rounding=ROUND_HALF_UP)


def to_currency_float(value):
    """Convert a Decimal monetary total to a 2-decimal ROUND_HALF_UP float."""
    return float(quantize_currency(value))


def normalize_category(category):
    """Normalize blank or missing categories to UNCATEGORIZED."""
    cleaned = str(category or "").strip()
    return cleaned.upper() if cleaned else "UNCATEGORIZED"


def is_reversal_entry(row):
    """Identify reversed transactions or explicit reversal entries (including linked reversals)."""
    keys = row.keys() if hasattr(row, "keys") else ()
    status = str(row["status"] if "status" in keys else "").strip().upper()
    category = str(row["category"] if "category" in keys else "").strip().upper()
    description = str(row["description"] if "description" in keys else "")
    rev_of = row["reversal_of_transaction_id"] if "reversal_of_transaction_id" in keys else None
    return (
        status in {"REVERSED", "REVERSAL"}
        or category == "REVERSAL"
        or rev_of is not None
        or bool(REVERSAL_DESC_RE.match(description))
    )


def _linked_reversed_original_ids(rows) -> set[int]:
    """Return original transaction_ids whose reversal credit settled successfully."""
    reversed_originals: set[int] = set()
    for row in rows:
        keys = row.keys() if hasattr(row, "keys") else ()
        if "reversal_of_transaction_id" not in keys:
            continue
        rev_of = row["reversal_of_transaction_id"]
        status = str(row["status"] if "status" in keys else "").strip().upper()
        if rev_of is not None and status == "SUCCESS":
            reversed_originals.add(int(rev_of))
    return reversed_originals


def get_period_financial_summary(
    customer_id,
    *,
    period_key: str | None = None,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    year: int | None = None,
    month: int | None = None,
    as_of_date: str | date | datetime | None = None,
) -> dict:
    """Compute a complete, time-aware, IST-bounded financial summary with data completeness indicators.

    - Excludes PENDING and FAILED rows from settled spending and settled credits.
    - Neutralizes reversed debit + reversal credit pairs via `reversal_of_transaction_id` / status='REVERSED'
      so spending and credits are never double-counted.
    - Separates `current_account_balance`, `total_successful_debits` (period spending), and `net_movement`.
    - Reports explicit completeness status (`COMPLETE`, `PARTIAL_HISTORY`, `INSUFFICIENT_DATA`,
      `NO_MATCHING_TRANSACTIONS`) instead of presenting ₹0 as a definitive conclusion when data is missing.
    """
    period = resolve_reporting_period(
        period_key,
        start_date=start_date,
        end_date=end_date,
        year=year,
        month=month,
        as_of_date=as_of_date,
    )
    p_start = date.fromisoformat(period["period_start"])
    p_end = date.fromisoformat(period["period_end"])

    conn = get_connection()
    try:
        all_rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            ORDER BY t.transaction_date ASC, t.transaction_id ASC
            """,
            (customer_id,),
        ).fetchall()
        acct_rows = conn.execute(
            """
            SELECT balance, opening_balance
            FROM accounts
            WHERE customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    current_balance = sum(
        (to_decimal(r["balance"]) for r in acct_rows),
        Decimal("0"),
    )
    has_opening = bool(acct_rows) and all(
        ("opening_balance" in r.keys() and r["opening_balance"] is not None)
        for r in acct_rows
    )
    opening_snapshot = (
        to_currency_float(sum((to_decimal(r["opening_balance"]) for r in acct_rows), Decimal("0")))
        if has_opening
        else None
    )

    all_dates = [d for d in (parse_ist_date(r["transaction_date"]) for r in all_rows) if d is not None]
    avail_start = min(all_dates) if all_dates else None
    avail_end = max(all_dates) if all_dates else None

    reversed_orig_ids = _linked_reversed_original_ids(all_rows)

    in_period_rows = []
    prior_debit_amounts: list[Decimal] = []
    for row in all_rows:
        tx_day = parse_ist_date(row["transaction_date"])
        if tx_day is None:
            continue
        tx_id = int(row["transaction_id"])
        if p_start <= tx_day <= p_end:
            in_period_rows.append((row, tx_day))
        elif tx_day < p_start and tx_id not in reversed_orig_ids and is_ordinary_debit(row):
            amt = to_decimal(row["amount"])
            if amt >= Decimal("0"):
                prior_debit_amounts.append(amt)

    total_debits = Decimal("0")
    total_credits = Decimal("0")
    debit_count = 0
    credit_count = 0
    excluded_pending = 0
    excluded_failed = 0
    reversed_entries = 0
    category_map = defaultdict(lambda: {"amount": Decimal("0"), "count": 0})
    merchant_map = defaultdict(lambda: {"amount": Decimal("0"), "count": 0})
    monthly_map = defaultdict(
        lambda: {"debits": Decimal("0"), "credits": Decimal("0"), "count": 0}
    )
    settled_debit_rows: list[tuple[dict, date, Decimal]] = []

    for row, tx_day in in_period_rows:
        tx_id = int(row["transaction_id"])
        status = str(row["status"] or "").strip().upper()
        amt = to_decimal(row["amount"])
        if amt < Decimal("0"):
            continue
        if status == "PENDING":
            excluded_pending += 1
            continue
        if status in {"FAILED", "DECLINED", "REJECTED", "UNSUCCESSFUL", "ERROR"}:
            excluded_failed += 1
            continue
        if tx_id in reversed_orig_ids or is_reversal_entry(row):
            reversed_entries += 1
            continue
        if is_ordinary_debit(row):
            total_debits += amt
            debit_count += 1
            cat = normalize_category(row["category"])
            merch = str(row["merchant"] or "").strip() or "UNKNOWN"
            category_map[cat]["amount"] += amt
            category_map[cat]["count"] += 1
            merchant_map[merch]["amount"] += amt
            merchant_map[merch]["count"] += 1
            ym = (tx_day.year, tx_day.month)
            monthly_map[ym]["debits"] += amt
            monthly_map[ym]["count"] += 1
            settled_debit_rows.append((dict(row), tx_day, amt))
        elif is_ordinary_credit(row):
            total_credits += amt
            credit_count += 1
            ym = (tx_day.year, tx_day.month)
            monthly_map[ym]["credits"] += amt
            monthly_map[ym]["count"] += 1

    net_movement = total_credits - total_debits
    settled_tx_count = debit_count + credit_count
    avg_debit = (total_debits / Decimal(debit_count)) if debit_count > 0 else Decimal("0")

    category_totals = []
    for cat, info in sorted(category_map.items(), key=lambda kv: kv[1]["amount"], reverse=True):
        share_pct = (
            float(((info["amount"] / total_debits) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            if total_debits > Decimal("0")
            else 0.0
        )
        category_totals.append({
            "category": cat,
            "total_amount": to_currency_float(info["amount"]),
            "total_spent": to_currency_float(info["amount"]),
            "amount": to_currency_float(info["amount"]),
            "share_pct": share_pct,
            "transaction_count": info["count"],
        })

    biggest_category = category_totals[0] if category_totals else None

    top_merchants = [
        {
            "merchant": merch,
            "total_spent": to_currency_float(info["amount"]),
            "transaction_count": info["count"],
        }
        for merch, info in sorted(merchant_map.items(), key=lambda kv: kv[1]["amount"], reverse=True)[:5]
    ]

    # Enumerate every calendar month spanned by [p_start, p_end]
    expected_months: list[tuple[int, int]] = []
    cur_y, cur_m = p_start.year, p_start.month
    while (cur_y, cur_m) <= (p_end.year, p_end.month):
        expected_months.append((cur_y, cur_m))
        cur_y, cur_m = _shift_month(cur_y, cur_m, 1)

    monthly_spending = []
    missing_months: list[str] = []
    for y, m in expected_months:
        bucket = monthly_map.get((y, m))
        debits_m = bucket["debits"] if bucket else Decimal("0")
        credits_m = bucket["credits"] if bucket else Decimal("0")
        cnt_m = bucket["count"] if bucket else 0
        label = f"{calendar.month_name[m]} {y}"
        if cnt_m == 0:
            missing_months.append(label)
        monthly_spending.append({
            "year": y,
            "month": m,
            "period": f"{y:04d}-{m:02d}",
            "month_label": label,
            "total_spent": to_currency_float(debits_m),
            "total_credited": to_currency_float(credits_m),
            "net_movement": to_currency_float(credits_m - debits_m),
            "transaction_count": cnt_m,
        })

    # Detect outlier transactions deterministically within the period
    baseline_pool = prior_debit_amounts + [amt for _, _, amt in settled_debit_rows]
    unusual_transactions = []
    if len(baseline_pool) >= 5:
        med_val = Decimal(str(median(baseline_pool)))
        abs_devs = [abs(x - med_val) for x in baseline_pool]
        mad_val = Decimal(str(median(abs_devs))) if abs_devs else Decimal("0")
        outlier_cutoff = max(med_val * Decimal("3"), med_val + mad_val * Decimal("6"), Decimal("10000"))
        for row_dict, tx_day, amt in settled_debit_rows:
            if amt >= outlier_cutoff:
                ratio = (amt / med_val).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) if med_val > Decimal("0") else None
                unusual_transactions.append({
                    "transaction_id": row_dict.get("transaction_id"),
                    "merchant": row_dict.get("merchant") or "UNKNOWN",
                    "category": normalize_category(row_dict.get("category")),
                    "amount": to_currency_float(amt),
                    "transaction_date": str(row_dict.get("transaction_date") or tx_day.isoformat()),
                    "reason": (
                        f"Amount ₹{to_currency_float(amt):,.2f} is {ratio}x the historical debit median "
                        f"(₹{to_currency_float(med_val):,.2f})."
                        if ratio is not None
                        else f"Amount ₹{to_currency_float(amt):,.2f} exceeds outlier threshold."
                    ),
                })
        unusual_transactions.sort(key=lambda item: item["amount"], reverse=True)

    # Data completeness status
    if not all_rows:
        completeness_status = "INSUFFICIENT_DATA"
        is_complete_period = False
        missing_note = "No transaction history is recorded for this customer."
    elif len(in_period_rows) == 0:
        completeness_status = "NO_MATCHING_TRANSACTIONS"
        is_complete_period = False
        missing_note = (
            f"No transactions were found for {period['period_start']} to {period['period_end']} (IST). "
            f"Available recorded history spans {avail_start.isoformat()} to {avail_end.isoformat()}."
        )
    else:
        starts_after_period = avail_start is not None and avail_start > (p_start + timedelta(days=10))
        ends_before_period = avail_end is not None and avail_end < (p_end - timedelta(days=10))
        if starts_after_period or ends_before_period or (len(expected_months) > 1 and missing_months):
            completeness_status = "PARTIAL_HISTORY"
            is_complete_period = False
            notes = [
                f"Available recorded history spans {avail_start.isoformat()} to {avail_end.isoformat()}, "
                f"which only partially covers the requested period ({period['period_start']} to {period['period_end']})."
            ]
            if missing_months:
                notes.append(f"No settled transactions recorded in: {', '.join(missing_months)}.")
            missing_note = " ".join(notes)
        else:
            completeness_status = "COMPLETE"
            is_complete_period = True
            missing_note = None

    return {
        "period_key": period["period_key"],
        "period_label": period["period_label"],
        "period": f"{period['period_start']}..{period['period_end']}",
        "period_start": period["period_start"],
        "period_end": period["period_end"],
        "timezone": period["timezone"],
        "period_policy": period["policy"],
        "total_successful_debits": to_currency_float(total_debits),
        "total_successful_credits": to_currency_float(total_credits),
        "net_movement": to_currency_float(net_movement),
        "total_spent": to_currency_float(total_debits),
        "total_credited": to_currency_float(total_credits),
        "net_cash_flow": to_currency_float(net_movement),
        "current_account_balance": to_currency_float(current_balance),
        "opening_balance_snapshot": opening_snapshot,
        "transaction_count": settled_tx_count,
        "matching_record_count": len(in_period_rows),
        "successful_debit_count": debit_count,
        "successful_credit_count": credit_count,
        "excluded_pending_count": excluded_pending,
        "excluded_failed_count": excluded_failed,
        "reversed_entry_count": reversed_entries,
        "monthly_spending": monthly_spending,
        "category_totals": category_totals,
        "biggest_spending_category": biggest_category,
        "top_merchants": top_merchants,
        "average_transaction_amount": to_currency_float(avg_debit),
        "unusual_transactions": unusual_transactions,
        "data_completeness_status": completeness_status,
        "is_complete_period": is_complete_period,
        "requested_period_start": period["period_start"],
        "requested_period_end": period["period_end"],
        "available_history_start": avail_start.isoformat() if avail_start else None,
        "available_history_end": avail_end.isoformat() if avail_end else None,
        "missing_history_note": missing_note,
    }


def is_refund_entry(row):
    """Identify explicit refund transactions from category, type, or description."""
    tx_type = str(row["transaction_type"] if "transaction_type" in row.keys() else "").strip().upper()
    category = str(row["category"] if "category" in row.keys() else "").strip().upper()
    description = str(row["description"] if "description" in row.keys() else "")
    return (
        tx_type == "REFUND"
        or category == "REFUND"
        or bool(REFUND_DESC_RE.match(description))
    )


def is_ordinary_debit(row):
    """Return True only for successful, non-reversal, non-refund DEBIT entries."""
    status = str(row["status"] if "status" in row.keys() else "").strip().upper()
    tx_type = str(row["transaction_type"] if "transaction_type" in row.keys() else "").strip().upper()
    return status == "SUCCESS" and tx_type == "DEBIT" and not is_reversal_entry(row) and not is_refund_entry(row)


def is_ordinary_credit(row):
    """Return True for successful, non-reversal CREDIT entries."""
    status = str(row["status"] if "status" in row.keys() else "").strip().upper()
    tx_type = str(row["transaction_type"] if "transaction_type" in row.keys() else "").strip().upper()
    return status == "SUCCESS" and tx_type == "CREDIT" and not is_reversal_entry(row)


def get_spending_summary(
    customer_id,
    year=None,
    month=None,
    *,
    period_key=None,
    start_date=None,
    end_date=None,
    as_of_date=None,
):
    """Calculate total credits, debits and net cash flow using Decimal precision.

    Supports both legacy `(year, month)` / all-time queries and time-aware IST reporting
    periods via `period_key` or `start_date`/`end_date`.
    """
    if period_key is not None or start_date is not None or end_date is not None:
        return get_period_financial_summary(
            customer_id,
            period_key=period_key,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
        )

    if (year is None) != (month is None):
        raise ValueError("Provide both year and month, or neither.")
    if month is not None and not 1 <= int(month) <= 12:
        raise ValueError("Month must be between 1 and 12.")

    conn = get_connection()
    try:
        all_rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    reversed_orig_ids = _linked_reversed_original_ids(all_rows)
    if year is not None and month is not None:
        y_int, m_int = int(year), int(month)
        rows = [
            r for r in all_rows
            if (d := parse_ist_date(r["transaction_date"])) is not None
            and d.year == y_int and d.month == m_int
        ]
    else:
        rows = all_rows

    spent = Decimal("0")
    credited = Decimal("0")
    tx_count = 0
    for row in rows:
        if int(row["transaction_id"]) in reversed_orig_ids:
            continue
        amount = to_decimal(row["amount"])
        if amount < 0:
            continue
        if is_ordinary_debit(row):
            spent += amount
            tx_count += 1
        elif is_ordinary_credit(row):
            credited += amount
            tx_count += 1

    net_cash_flow = credited - spent
    result = {
        "total_spent": to_currency_float(spent),
        "total_credited": to_currency_float(credited),
        "net_cash_flow": to_currency_float(net_cash_flow),
    }
    if year is not None and month is not None:
        result["period"] = f"{int(year):04d}-{int(month):02d}"
        result["transaction_count"] = tx_count
    return result


def get_category_breakdown(
    customer_id,
    year=None,
    month=None,
    *,
    period_key=None,
    start_date=None,
    end_date=None,
    as_of_date=None,
):
    """Calculate successful ordinary debit spending grouped by category."""
    if period_key is not None or start_date is not None or end_date is not None:
        summary = get_period_financial_summary(
            customer_id,
            period_key=period_key,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
        )
        return summary["category_totals"]

    if (year is None) != (month is None):
        raise ValueError("Provide both year and month, or neither.")
    if month is not None and not 1 <= int(month) <= 12:
        raise ValueError("Month must be between 1 and 12.")

    conn = get_connection()
    try:
        all_rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    reversed_orig_ids = _linked_reversed_original_ids(all_rows)
    if year is not None and month is not None:
        y_int, m_int = int(year), int(month)
        rows = [
            r for r in all_rows
            if (d := parse_ist_date(r["transaction_date"])) is not None
            and d.year == y_int and d.month == m_int
        ]
    else:
        rows = all_rows

    totals = defaultdict(lambda: {"amount": Decimal("0"), "count": 0})
    for row in rows:
        if int(row["transaction_id"]) in reversed_orig_ids or not is_ordinary_debit(row):
            continue
        amount = to_decimal(row["amount"])
        if amount < 0:
            continue
        cat = normalize_category(row["category"])
        totals[cat]["amount"] += amount
        totals[cat]["count"] += 1

    ordered = sorted(totals.items(), key=lambda item: item[1]["amount"], reverse=True)
    return [
        {
            "category": cat,
            "total_amount": to_currency_float(data["amount"]),
            "total_spent": to_currency_float(data["amount"]),
            "amount": to_currency_float(data["amount"]),
            "transaction_count": data["count"],
        }
        for cat, data in ordered
    ]


def get_top_merchants(
    customer_id,
    limit=5,
    year=None,
    month=None,
    *,
    period_key=None,
    start_date=None,
    end_date=None,
    as_of_date=None,
):
    """Identify merchants with the highest total ordinary debit spending."""

    limit = max(1, min(int(limit), 50))
    if period_key is not None or start_date is not None or end_date is not None:
        summary = get_period_financial_summary(
            customer_id,
            period_key=period_key,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
        )
        return summary["top_merchants"][:limit]

    if (year is None) != (month is None):
        raise ValueError("Provide both year and month, or neither.")
    if month is not None and not 1 <= int(month) <= 12:
        raise ValueError("Month must be between 1 and 12.")

    conn = get_connection()
    try:
        all_rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    reversed_orig_ids = _linked_reversed_original_ids(all_rows)
    if year is not None and month is not None:
        y_int, m_int = int(year), int(month)
        rows = [
            r for r in all_rows
            if (d := parse_ist_date(r["transaction_date"])) is not None
            and d.year == y_int and d.month == m_int
        ]
    else:
        rows = all_rows

    totals = defaultdict(lambda: {"amount": Decimal("0"), "count": 0})
    for row in rows:
        if int(row["transaction_id"]) in reversed_orig_ids or not is_ordinary_debit(row):
            continue
        amount = to_decimal(row["amount"])
        if amount < 0:
            continue
        merchant = str(row["merchant"] or "").strip() or "UNKNOWN"
        totals[merchant]["amount"] += amount
        totals[merchant]["count"] += 1

    ordered = sorted(totals.items(), key=lambda item: item[1]["amount"], reverse=True)[:limit]
    return [
        {
            "merchant": merchant,
            "total_spent": to_currency_float(data["amount"]),
            "transaction_count": data["count"],
        }
        for merchant, data in ordered
    ]


def get_monthly_spending(customer_id, year, month):
    """Calculate successful ordinary debit spending for a given month."""

    if not 1 <= month <= 12:
        raise ValueError("Month must be between 1 and 12.")

    conn = get_connection()
    try:
        rows = conn.execute(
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

    total_spent = Decimal("0")
    tx_count = 0
    for row in rows:
        if not is_ordinary_debit(row):
            continue
        amount = to_decimal(row["amount"])
        if amount < 0:
            continue
        total_spent += amount
        tx_count += 1

    return {
        "year": year,
        "month": month,
        "total_spent": to_currency_float(total_spent),
        "transaction_count": tx_count,
    }


def get_monthly_transaction_summary(customer_id, year, month):
    """Return scoped monthly credit/debit totals and record counts.

    Only successful non-reversal credits/debits contribute to money totals. Counts
    include all matching records and separately report successful/non-successful rows.
    """
    if not 2000 <= int(year) <= 2100 or not 1 <= int(month) <= 12:
        raise ValueError("A valid calendar month is required.")

    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON a.account_id = t.account_id
            WHERE a.customer_id = ?
              AND strftime('%Y', t.transaction_date) = ?
              AND strftime('%m', t.transaction_date) = ?
            """,
            (customer_id, str(int(year)), f"{int(month):02d}"),
        ).fetchall()
    finally:
        conn.close()

    tx_count = len(rows)
    successful_count = 0
    non_successful_count = 0
    credits = Decimal("0")
    debits = Decimal("0")

    for row in rows:
        status = str(row["status"] or "").strip().upper()
        amount = to_decimal(row["amount"])
        if status == "SUCCESS" and not is_reversal_entry(row):
            successful_count += 1
            if amount >= 0:
                if is_ordinary_credit(row):
                    credits += amount
                elif is_ordinary_debit(row):
                    debits += amount
        else:
            non_successful_count += 1

    return {
        "year": int(year),
        "month": int(month),
        "scope": "calendar_month",
        "transaction_count": tx_count,
        "successful_count": successful_count,
        "non_successful_count": non_successful_count,
        "successful_credits": to_currency_float(credits),
        "successful_debits": to_currency_float(debits),
    }


def find_large_transactions(customer_id, threshold=10000, limit=None):
    """Find successful ordinary debit transactions above a specified amount."""

    threshold_dec = to_decimal(threshold, default=None)
    if threshold_dec is None or threshold_dec < 0:
        raise ValueError("Threshold cannot be negative.")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100):
        raise ValueError("Limit must be between 1 and 100.")

    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            ORDER BY t.amount DESC, t.transaction_date DESC, t.transaction_id DESC
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    matched = []
    for row in rows:
        if not is_ordinary_debit(row):
            continue
        amount = to_decimal(row["amount"])
        if amount > threshold_dec:
            item = {
                "transaction_id": row["transaction_id"],
                "amount": to_currency_float(amount),
                "transaction_type": row["transaction_type"],
                "merchant": row["merchant"],
                "category": normalize_category(row["category"]),
                "transaction_date": row["transaction_date"],
                "reference_id": row["reference_id"] if "reference_id" in row.keys() else None,
            }
            matched.append(item)

    matched.sort(key=lambda r: (to_decimal(r["amount"]), str(r["transaction_date"]), int(r["transaction_id"])), reverse=True)
    if limit is not None:
        matched = matched[:limit]
    return matched


def get_financial_insights(customer_id):
    """Generate simple explainable spending observations."""

    breakdown = get_category_breakdown(customer_id)
    summary = get_spending_summary(customer_id)

    insights = []

    if breakdown:
        highest = breakdown[0]

        insights.append({
            "type": "TOP_SPENDING_CATEGORY",
            "message": (
                f"{highest['category']} is your highest "
                f"spending category at ₹{highest['total_amount']:.2f}."
            )
        })

    if summary["net_cash_flow"] < 0:
        insights.append({
            "type": "NEGATIVE_CASH_FLOW",
            "message": "Your recorded successful credits are lower than your debits."
        })

    if not breakdown:
        insights.append({
            "type": "NO_SPENDING_DATA",
            "message": "There is not enough successful debit data to analyse spending."
        })

    return {
        "summary": summary,
        "insights": insights
    }


def get_monthly_series(customer_id):
    """Aggregate all ordinary monthly credits and debits for a customer using Decimal."""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT t.*
            FROM transactions t
            JOIN accounts a ON t.account_id = a.account_id
            WHERE a.customer_id = ?
            """,
            (customer_id,),
        ).fetchall()
    finally:
        conn.close()

    buckets = defaultdict(lambda: {"income": Decimal("0"), "expenditure": Decimal("0")})
    for row in rows:
        raw_date = row["transaction_date"] if "transaction_date" in row.keys() else None
        if not raw_date:
            continue
        text = str(raw_date).strip()
        ym = None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            ym = (dt.year, dt.month)
        except ValueError:
            if len(text) >= 7 and text[4] == "-":
                try:
                    y, m = int(text[:4]), int(text[5:7])
                    if 1 <= m <= 12:
                        ym = (y, m)
                except ValueError:
                    ym = None
        if ym is None:
            continue
        amount = to_decimal(row["amount"])
        if amount < Decimal("0"):
            continue
        if is_ordinary_credit(row):
            buckets[ym]["income"] += amount
        elif is_ordinary_debit(row):
            buckets[ym]["expenditure"] += amount

    series = []
    prev_exp = None
    prev_net = None
    for year, month in sorted(buckets.keys()):
        income = buckets[(year, month)]["income"]
        expenditure = buckets[(year, month)]["expenditure"]
        net_savings = income - expenditure
        savings_rate = (
            float(((net_savings / income) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            if income > Decimal("0")
            else None
        )

        if prev_exp is None:
            mom_change = "Baseline"
            mom_change_pct = None
        elif prev_exp == Decimal("0"):
            mom_change = "N/A" if expenditure > Decimal("0") else "0.0%"
            mom_change_pct = None
        else:
            pct = ((expenditure - prev_exp) / prev_exp) * Decimal("100")
            mom_change_pct = float(pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            mom_change = f"{mom_change_pct:+.1f}%"

        if prev_net is None or prev_net == Decimal("0"):
            net_change_pct = None
        else:
            net_change_pct = float(
                (((net_savings - prev_net) / abs(prev_net)) * Decimal("100")).quantize(
                    Decimal("0.1"), rounding=ROUND_HALF_UP
                )
            )

        series.append(
            {
                "year": year,
                "month": month,
                "month_short": f"{calendar.month_abbr[month]} {year}",
                "month_label": f"{calendar.month_name[month]} {year}",
                "income": to_currency_float(income),
                "expenditure": to_currency_float(expenditure),
                "net_savings": to_currency_float(net_savings),
                "savings_rate": savings_rate,
                "mom_change": mom_change,
                "mom_change_pct": mom_change_pct,
                "net_change_pct": net_change_pct,
            }
        )
        prev_exp = expenditure
        prev_net = net_savings

    return series
