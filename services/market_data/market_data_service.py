"""High-level public market-data facade, caching orchestration, and deterministic formatter."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from services.market_data.ipo_service import filter_and_classify_ipos, today_ist
from services.market_data.market_data_cache import MarketDataCache
from services.market_data.market_data_models import (
    DataFreshness,
    IPOQueryFilters,
    IPOResponse,
    IST,
    MarketDataError,
)
from services.market_data.market_data_provider import (
    CompositeMarketDataProvider,
    MarketDataProvider,
)

_CACHE_KEY = "indian_ipos_all"


def _format_ist_timestamp(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    ist_dt = dt.astimezone(IST)
    return ist_dt.strftime("%Y-%m-%d %H:%M IST")


class MarketDataService:
    """Coordinates live provider fetches, freshness-checked caching, and IST filtering."""

    def __init__(
        self,
        *,
        provider: MarketDataProvider | None = None,
        cache: MarketDataCache | None = None,
    ):
        self.provider = provider or CompositeMarketDataProvider()
        self.cache = cache or MarketDataCache()

    def get_ipos(
        self,
        filters: IPOQueryFilters | dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
        timeout_seconds: float = 8.0,
    ) -> IPOResponse:
        parsed = (
            filters
            if isinstance(filters, IPOQueryFilters)
            else IPOQueryFilters.model_validate(filters or {})
        )
        current_utc = (now.astimezone(timezone.utc) if now else datetime.now(timezone.utc))
        as_of = today_ist(current_utc)

        snapshot = None
        freshness: DataFreshness = "UNAVAILABLE"
        is_stale = False
        unavailable_reason: str | None = None

        cached = None if parsed.force_refresh else self.cache.get(_CACHE_KEY, now=current_utc)
        if cached is not None and cached.is_fresh:
            snapshot = cached.snapshot
            freshness = "CACHED"
        else:
            try:
                snapshot = self.provider.fetch_ipos(timeout_seconds=timeout_seconds)
                self.cache.put(_CACHE_KEY, snapshot, now=current_utc)
                freshness = "LIVE"
            except MarketDataError as exc:
                unavailable_reason = str(exc)
                # Fall back to stale cache ONLY within max_stale_seconds and NEVER label it live!
                stale_candidate = self.cache.get(_CACHE_KEY, now=current_utc)
                if stale_candidate is not None and stale_candidate.is_stale_usable:
                    snapshot = stale_candidate.snapshot
                    freshness = "STALE"
                    is_stale = True

        if snapshot is None:
            return IPOResponse(
                query_type=parsed.query_type,
                as_of_date_ist=parsed.target_date or as_of,
                segment_filter=parsed.segment,
                exchange_filter=parsed.exchange,
                company_query=parsed.company_query,
                items=[],
                total_count=0,
                data_freshness="UNAVAILABLE",
                is_stale=False,
                unavailable_reason=(
                    unavailable_reason
                    or "Live Indian IPO market data is temporarily unavailable. Please check NSE/BSE official portals."
                ),
            )

        filtered = filter_and_classify_ipos(
            snapshot.records,
            parsed,
            as_of=as_of,
            freshness=freshness,
        )
        as_of_ts = _format_ist_timestamp(snapshot.provider_timestamp or snapshot.retrieved_at)
        return IPOResponse(
            query_type=parsed.query_type,
            as_of_date_ist=parsed.target_date or as_of,
            segment_filter=parsed.segment,
            exchange_filter=parsed.exchange,
            company_query=parsed.company_query,
            items=filtered,
            total_count=len(filtered),
            provider_name=snapshot.provider_name,
            official_source_url=snapshot.official_source_url,
            provider_timestamp=snapshot.provider_timestamp.isoformat() if snapshot.provider_timestamp else None,
            retrieved_at=snapshot.retrieved_at.isoformat(),
            data_as_of_ist=as_of_ts,
            data_freshness=freshness,
            is_stale=is_stale,
            unavailable_reason=unavailable_reason if is_stale else None,
        )


def format_ipo_response(response: IPOResponse | dict[str, Any], *, language: str = "en-IN") -> str:
    """Deterministically render IPO market data with attribution, timestamps, and zero guesses."""
    data = response if isinstance(response, IPOResponse) else IPOResponse.model_validate(response)

    if data.data_freshness == "UNAVAILABLE":
        reason = data.unavailable_reason or "Live Indian IPO market data is temporarily unavailable."
        return (
            f"Live Indian IPO market data is currently unavailable ({reason}). "
            "I will not guess or invent IPO listings from memory. "
            "Please check the official NSE India (https://www.nseindia.com/market-data/all-upcoming-issues-ipo) "
            "or BSE India portals, or try again shortly."
        )

    intent_titles = {
        "listed_today": f"IPOs listed today ({data.as_of_date_ist.isoformat()}, IST)",
        "opening_today": f"IPOs opening today ({data.as_of_date_ist.isoformat()}, IST)",
        "closing_today": f"IPOs closing today ({data.as_of_date_ist.isoformat()}, IST)",
        "open": f"Currently open IPOs (as of {data.as_of_date_ist.isoformat()}, IST)",
        "upcoming": f"Upcoming IPOs (after {data.as_of_date_ist.isoformat()}, IST)",
        "recently_listed": f"Recently listed IPOs (through {data.as_of_date_ist.isoformat()}, IST)",
        "all": f"Indian IPO listings (as of {data.as_of_date_ist.isoformat()}, IST)",
    }
    heading = intent_titles.get(data.query_type, "Indian IPO market data")
    filter_bits = []
    if data.segment_filter:
        filter_bits.append(f"Segment: {data.segment_filter}")
    if data.exchange_filter:
        filter_bits.append(f"Exchange: {data.exchange_filter}")
    if data.company_query:
        filter_bits.append(f"Company: {data.company_query}")
    if filter_bits:
        heading += f" [{', '.join(filter_bits)}]"

    freshness_label = {
        "LIVE": "Live",
        "CACHED": "Cached (within freshness window)",
        "STALE": "Stale cached snapshot — live refresh failed; verify before acting",
    }.get(data.data_freshness, data.data_freshness)

    lines = [f"**{heading}**"]
    if data.is_stale:
        lines.append(
            f"**Freshness notice:** Live provider refresh failed; showing a **stale** cached snapshot "
            f"(not live data)."
        )

    if not data.items:
        empty_labels = {
            "listed_today": f"No IPOs are scheduled to list today ({data.as_of_date_ist.isoformat()}, IST)",
            "opening_today": f"No IPOs are opening today ({data.as_of_date_ist.isoformat()}, IST)",
            "closing_today": f"No IPOs are closing today ({data.as_of_date_ist.isoformat()}, IST)",
            "open": f"No IPOs are currently open as of {data.as_of_date_ist.isoformat()} (IST)",
            "upcoming": f"No upcoming IPOs were found after {data.as_of_date_ist.isoformat()} (IST)",
            "recently_listed": f"No recently listed IPOs were found through {data.as_of_date_ist.isoformat()} (IST)",
        }
        empty_msg = empty_labels.get(data.query_type, "No matching IPO records were found")
        if filter_bits:
            empty_msg += f" matching {', '.join(filter_bits)}"
        lines.append(f"{empty_msg} from {data.provider_name or 'the configured market-data provider'}.")
    else:
        for idx, item in enumerate(data.items[:15], start=1):
            sym = f" ({item.symbol})" if item.symbol else ""
            lines.append(f"{idx}. **{item.company_name}{sym}**")
            lines.append(f"   - Exchange / Segment: {item.exchange or 'Not available'} · {item.segment}")
            lines.append(f"   - Status: {item.status.replace('_', ' ').title()}")
            if item.open_date or item.close_date:
                lines.append(
                    f"   - Issue dates: {item.open_date.isoformat() if item.open_date else 'Not available'} "
                    f"to {item.close_date.isoformat() if item.close_date else 'Not available'}"
                )
            lines.append(
                f"   - Listing date: {item.listing_date.isoformat() if item.listing_date else 'Not available'}"
            )
            lines.append(f"   - Price band: {item.price_band or 'Not available'}")
            if item.issue_price:
                lines.append(f"   - Issue price: {item.issue_price}")
            if item.listing_price:
                lines.append(f"   - Listing price: {item.listing_price}")
            elif item.status in {"LISTING_TODAY", "LISTED"}:
                lines.append("   - Listing price: Not available")
            if item.issue_size:
                lines.append(f"   - Issue size: {item.issue_size}")

    source_line = f"Source: {data.provider_name or 'Configured provider'}"
    if data.official_source_url:
        source_line += f" ({data.official_source_url})"
    lines.append(
        f"\nData as of: {data.data_as_of_ist or 'Unavailable'} · Freshness: {freshness_label} · {source_line}."
    )
    lines.append(f"Note: {data.disclaimer}")
    return "\n".join(lines)


market_data_service = MarketDataService()


def get_ipo_market_data(filters: dict[str, Any] | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Tool entrypoint returning a validated JSON-serializable IPOResponse dict."""
    return market_data_service.get_ipos(filters or {}, now=now).model_dump(mode="json")
