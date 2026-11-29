"""Normalized Pydantic models and exceptions for public Indian market data."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field


def get_ist_timezone():
    """Return Asia/Kolkata timezone with a deterministic UTC+05:30 fallback."""
    try:
        return ZoneInfo("Asia/Kolkata")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=5, minutes=30))


IST = get_ist_timezone()

IPOSegment = Literal["MAINBOARD", "SME", "UNKNOWN"]
IPOStatus = Literal[
    "UPCOMING",
    "OPEN",
    "CLOSING_TODAY",
    "CLOSED",
    "LISTING_TODAY",
    "LISTED",
    "UNKNOWN",
]
IPOQueryIntent = Literal[
    "listed_today",
    "opening_today",
    "closing_today",
    "open",
    "upcoming",
    "recently_listed",
    "all",
]
DataFreshness = Literal["LIVE", "CACHED", "STALE", "UNAVAILABLE"]


class MarketDataError(RuntimeError):
    """Base error for live public market-data retrieval."""


class MarketDataUnavailableError(MarketDataError):
    """Raised when all configured market-data providers fail or time out."""


class MarketDataInvalidResponseError(MarketDataError):
    """Raised when a market-data provider returns malformed or untrusted data."""


class IPORecord(BaseModel):
    """Normalized public Indian IPO issue record. Unavailable values stay None."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    company_name: str = Field(min_length=1, max_length=200)
    symbol: str | None = Field(default=None, max_length=40)
    exchange: str | None = Field(default=None, max_length=40)
    segment: IPOSegment = "UNKNOWN"
    status: IPOStatus = "UNKNOWN"
    open_date: date | None = None
    close_date: date | None = None
    listing_date: date | None = None
    price_band: str | None = Field(default=None, max_length=80)
    issue_price: str | None = Field(default=None, max_length=40)
    issue_size: str | None = Field(default=None, max_length=80)
    listing_price: str | None = Field(default=None, max_length=40)
    official_source_url: str | None = Field(default=None, max_length=500)
    provider_name: str = Field(default="unknown", max_length=80)
    provider_timestamp: datetime | None = None
    retrieved_at: datetime
    data_freshness: DataFreshness = "LIVE"


class IPOQueryFilters(BaseModel):
    """Validated query filters for Indian IPO market-data retrieval."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query_type: IPOQueryIntent = "all"
    segment: Literal["MAINBOARD", "SME"] | None = None
    exchange: Literal["NSE", "BSE"] | None = None
    company_query: str | None = Field(default=None, max_length=120)
    target_date: date | None = None
    force_refresh: bool = False


class ProviderFetchResult(BaseModel):
    """Raw normalized snapshot returned by a single market-data provider."""

    model_config = ConfigDict(extra="ignore")

    provider_name: str
    official_source_url: str | None = None
    provider_timestamp: datetime | None = None
    retrieved_at: datetime
    records: list[IPORecord] = Field(default_factory=list)


class IPOResponse(BaseModel):
    """Structured response returned by the market-data facade and agent tool."""

    model_config = ConfigDict(extra="forbid")

    query_type: IPOQueryIntent
    as_of_date_ist: date
    timezone: str = "Asia/Kolkata"
    segment_filter: Literal["MAINBOARD", "SME"] | None = None
    exchange_filter: Literal["NSE", "BSE"] | None = None
    company_query: str | None = None
    items: list[IPORecord] = Field(default_factory=list)
    total_count: int = 0
    provider_name: str | None = None
    official_source_url: str | None = None
    provider_timestamp: str | None = None
    retrieved_at: str | None = None
    data_as_of_ist: str | None = None
    data_freshness: DataFreshness = "UNAVAILABLE"
    is_stale: bool = False
    unavailable_reason: str | None = None
    disclaimer: str = (
        "Public market IPO data is informational only and separate from your personal VaaniShield banking records. "
        "Verify final dates and prices with NSE/BSE/SEBI official notices before making any investment decision."
    )
