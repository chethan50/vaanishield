"""IST-accurate Indian IPO date/status classification and filtering."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from services.market_data.market_data_models import (
    DataFreshness,
    IPOQueryFilters,
    IPORecord,
    IPOStatus,
    IST,
)


def today_ist(now: datetime | None = None) -> date:
    """Return the current calendar date in Asia/Kolkata (IST)."""
    current = now or datetime.now(IST)
    return current.astimezone(IST).date()


def classify_ipo_status(record: IPORecord, as_of: date) -> IPOStatus:
    """Derive accurate Indian IPO status relative to ``as_of`` (IST calendar date).

    Strictly separates opening, closing, listing today, already listed, and upcoming.
    """
    if record.listing_date is not None:
        if record.listing_date == as_of:
            return "LISTING_TODAY"
        if record.listing_date < as_of:
            return "LISTED"

    if record.open_date is not None and record.close_date is not None:
        if as_of < record.open_date:
            return "UPCOMING"
        if as_of == record.close_date:
            return "CLOSING_TODAY"
        if record.open_date <= as_of < record.close_date:
            return "OPEN"
        if as_of > record.close_date:
            return "CLOSED"

    if record.open_date is not None:
        if as_of < record.open_date:
            return "UPCOMING"
        if as_of == record.open_date:
            return "OPEN"

    if record.close_date is not None:
        if as_of == record.close_date:
            return "CLOSING_TODAY"
        if as_of > record.close_date:
            return "CLOSED"

    return record.status


def filter_and_classify_ipos(
    records: list[IPORecord],
    filters: IPOQueryFilters,
    *,
    as_of: date,
    freshness: DataFreshness,
    recent_listing_days: int = 30,
) -> list[IPORecord]:
    """Classify each IPO relative to ``as_of`` (IST) and apply strict user filters."""
    target = filters.target_date or as_of
    matched: list[IPORecord] = []
    company_q = filters.company_query.casefold().strip() if filters.company_query else None

    for raw in records:
        derived_status = classify_ipo_status(raw, target)
        rec = raw.model_copy(update={"status": derived_status, "data_freshness": freshness})

        if filters.segment and rec.segment != filters.segment:
            continue

        if filters.exchange:
            ex = (rec.exchange or "").upper()
            if filters.exchange not in ex:
                continue

        if company_q:
            hay = f"{rec.company_name} {rec.symbol or ''}".casefold()
            if company_q not in hay:
                continue

        qtype = filters.query_type
        if qtype == "listed_today":
            # Strictly filter by listing_date == target, NEVER open_date!
            if rec.listing_date != target:
                continue
        elif qtype == "opening_today":
            if rec.open_date != target:
                continue
        elif qtype == "closing_today":
            if rec.close_date != target:
                continue
        elif qtype == "open":
            if rec.open_date is not None and rec.close_date is not None:
                if not (rec.open_date <= target <= rec.close_date):
                    continue
            elif rec.status not in {"OPEN", "CLOSING_TODAY"}:
                continue
        elif qtype == "upcoming":
            if rec.open_date is not None:
                if not (rec.open_date > target):
                    continue
            elif rec.status != "UPCOMING":
                continue
        elif qtype == "recently_listed":
            if rec.listing_date is not None:
                earliest = target - timedelta(days=recent_listing_days)
                if not (earliest <= rec.listing_date <= target):
                    continue
            elif rec.status != "LISTED":
                continue

        matched.append(rec)

    def _sort_key(item: IPORecord):
        primary_date = (
            item.listing_date
            if filters.query_type in {"listed_today", "recently_listed"}
            else (item.close_date if filters.query_type == "closing_today" else item.open_date)
        )
        return (primary_date is None, primary_date or date.max, item.company_name.casefold())

    matched.sort(key=_sort_key)
    return matched
