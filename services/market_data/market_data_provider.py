"""Provider-neutral Indian IPO market-data adapters.

Supported adapters (in priority order when configured):
1. UpstoxIPOProvider — official documented Upstox IPO API (`GET /v2/ipos`),
   activated when `VAANISHIELD_UPSTOX_ACCESS_TOKEN` or `UPSTOX_ACCESS_TOKEN` is set.
2. CustomIPOFeedProvider — configurable JSON market-data feed via
   `VAANISHIELD_MARKET_DATA_API_URL` (and optional `VAANISHIELD_MARKET_DATA_API_KEY`).
3. NSEPublicIPOProvider — official NSE India public primary-market JSON endpoints
   (`ipo-current-issue`, `ipo-upcoming-issue`, `ipo-past-issue`) with polite
   timeouts, strict JSON validation, and zero WAF/CAPTCHA bypasses.

No API keys are hardcoded and no scraping of HTML or protected endpoints is performed.
"""

from __future__ import annotations

import logging
import os
import re
from abc import ABC, abstractmethod
from datetime import date, datetime, timezone
from typing import Any

import requests

from services.market_data.market_data_models import (
    IPORecord,
    IPOSegment,
    IPOStatus,
    MarketDataInvalidResponseError,
    MarketDataUnavailableError,
    ProviderFetchResult,
)

logger = logging.getLogger(__name__)

NSE_BASE_URL = "https://www.nseindia.com"
NSE_IPO_PORTAL_URL = "https://www.nseindia.com/market-data/all-upcoming-issues-ipo"
UPSTOX_IPO_URL = "https://api.upstox.com/v2/ipos"


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    if not text or text.lower() in {"-", "--", "na", "n/a", "tba", "null", "none"}:
        return None
    # Strip trailing time portion for ISO timestamps
    iso_candidate = text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else text
    for fmt in (
        "%Y-%m-%d",
        "%d-%b-%Y",
        "%d %b %Y",
        "%d-%B-%Y",
        "%d %B %Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%b %d, %Y",
        "%B %d, %Y",
    ):
        try:
            return datetime.strptime(iso_candidate if fmt == "%Y-%m-%d" else text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"-", "--", "na", "n/a", "null", "none"}:
        return None
    return text


def _normalize_segment(raw: Any) -> IPOSegment:
    text = str(raw or "").strip().upper()
    if not text:
        return "UNKNOWN"
    if "SME" in text or "EMERGE" in text:
        return "SME"
    if any(tok in text for tok in ("MAINBOARD", "MAIN", "EQ", "REGULAR", "EQUITY")):
        return "MAINBOARD"
    return "UNKNOWN"


def _normalize_status(raw: Any) -> IPOStatus:
    text = str(raw or "").strip().upper()
    if not text:
        return "UNKNOWN"
    if "LISTING_TODAY" in text or "LISTING TODAY" in text:
        return "LISTING_TODAY"
    if "LISTED" in text:
        return "LISTED"
    if "CLOSING" in text:
        return "CLOSING_TODAY"
    if any(tok in text for tok in ("OPEN", "ACTIVE", "LIVE", "CURRENT")):
        return "OPEN"
    if any(tok in text for tok in ("UPCOMING", "FORTHCOMING", "ANNOUNCED")):
        return "UPCOMING"
    if "CLOSED" in text or "PAST" in text:
        return "CLOSED"
    return "UNKNOWN"


def _format_price_band(min_price: Any, max_price: Any, raw_band: Any = None) -> str | None:
    cleaned = _clean_str(raw_band)
    if cleaned:
        return cleaned
    lo = _clean_str(min_price)
    hi = _clean_str(max_price)
    if lo and hi:
        return f"₹{lo}" if lo == hi else f"₹{lo} - ₹{hi}"
    if hi:
        return f"₹{hi}"
    if lo:
        return f"₹{lo}"
    return None


class MarketDataProvider(ABC):
    """Abstract base interface for live public IPO market-data providers."""

    provider_name: str = "base"

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when this provider has the configuration required to run."""

    @abstractmethod
    def fetch_ipos(self, *, timeout_seconds: float = 8.0) -> ProviderFetchResult:
        """Fetch live IPO records from the upstream provider."""


class UpstoxIPOProvider(MarketDataProvider):
    """Adapter for the documented Upstox IPO API (`GET /v2/ipos`)."""

    provider_name = "Upstox IPO API"

    def __init__(self, *, access_token: str | None = None, base_url: str = UPSTOX_IPO_URL, session: Any = None):
        self._explicit_token = access_token
        self.base_url = base_url.rstrip("/")
        self._session = session

    def _token(self) -> str:
        if self._explicit_token is not None:
            return self._explicit_token.strip()
        return (
            os.getenv("VAANISHIELD_UPSTOX_ACCESS_TOKEN", "").strip()
            or os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
        )

    def is_configured(self) -> bool:
        return bool(self._token())

    def fetch_ipos(self, *, timeout_seconds: float = 8.0) -> ProviderFetchResult:
        token = self._token()
        if not token:
            raise MarketDataUnavailableError("Upstox IPO API access token is not configured.")

        http = self._session or requests.Session()
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }
        now_utc = datetime.now(timezone.utc)
        records: list[IPORecord] = []
        seen_keys: set[tuple[str, str]] = set()
        provider_ts: datetime | None = None

        for status_param in ("open", "upcoming", "listed", "closed"):
            for issue_type in ("regular", "sme"):
                try:
                    resp = http.get(
                        self.base_url,
                        params={"status": status_param, "issue_type": issue_type, "page_number": 1, "records": 30},
                        headers=headers,
                        timeout=timeout_seconds,
                    )
                except requests.RequestException as exc:
                    raise MarketDataUnavailableError(f"Upstox IPO API request failed ({type(exc).__name__}).") from None

                if resp.status_code in (401, 403):
                    raise MarketDataUnavailableError("Upstox IPO API rejected credentials.")
                if resp.status_code != 200:
                    raise MarketDataUnavailableError(f"Upstox IPO API returned HTTP {resp.status_code}.")

                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise MarketDataInvalidResponseError("Upstox IPO API returned non-JSON data.") from exc

                if not isinstance(payload, dict):
                    raise MarketDataInvalidResponseError("Upstox IPO API payload was not a JSON object.")
                data = payload.get("data")
                if data is None:
                    continue
                if isinstance(data, dict):
                    items = data.get("ipos") or data.get("items") or []
                    provider_ts = provider_ts or _parse_datetime(data.get("timestamp") or payload.get("timestamp"))
                elif isinstance(data, list):
                    items = data
                    provider_ts = provider_ts or _parse_datetime(payload.get("timestamp"))
                else:
                    raise MarketDataInvalidResponseError("Upstox IPO API data field had an unexpected structure.")

                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    name = _clean_str(raw.get("company_name") or raw.get("name") or raw.get("issue_name"))
                    if not name:
                        continue
                    symbol = _clean_str(raw.get("symbol") or raw.get("scrip_code") or raw.get("id"))
                    dedup_key = (name.casefold(), (symbol or "").casefold())
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    seg: IPOSegment = "SME" if issue_type == "sme" else _normalize_segment(raw.get("issue_type") or raw.get("segment") or "MAINBOARD")
                    records.append(
                        IPORecord(
                            company_name=name,
                            symbol=symbol,
                            exchange=_clean_str(raw.get("exchange")) or "NSE/BSE",
                            segment=seg,
                            status=_normalize_status(raw.get("status") or status_param),
                            open_date=_parse_date(raw.get("open_date") or raw.get("issue_start_date") or raw.get("start_date")),
                            close_date=_parse_date(raw.get("close_date") or raw.get("issue_end_date") or raw.get("end_date")),
                            listing_date=_parse_date(raw.get("listing_date") or raw.get("expected_listing_date")),
                            price_band=_format_price_band(raw.get("min_price"), raw.get("max_price"), raw.get("price_band")),
                            issue_price=_clean_str(raw.get("issue_price") or raw.get("cut_off_price")),
                            issue_size=_clean_str(raw.get("issue_size") or raw.get("total_issue_size")),
                            listing_price=_clean_str(raw.get("listing_price")),
                            official_source_url=_clean_str(raw.get("source_url")) or "https://upstox.com/ipo/",
                            provider_name=self.provider_name,
                            provider_timestamp=provider_ts or _parse_datetime(raw.get("updated_at")),
                            retrieved_at=now_utc,
                            data_freshness="LIVE",
                        )
                    )

        return ProviderFetchResult(
            provider_name=self.provider_name,
            official_source_url="https://upstox.com/ipo/",
            provider_timestamp=provider_ts or now_utc,
            retrieved_at=now_utc,
            records=records,
        )


class CustomIPOFeedProvider(MarketDataProvider):
    """Adapter for an authorized custom/vendor JSON IPO market-data endpoint."""

    provider_name = "Configured Market Data Feed"

    def __init__(self, *, url: str | None = None, api_key: str | None = None, session: Any = None):
        self._explicit_url = url
        self._explicit_key = api_key
        self._session = session

    def _url(self) -> str:
        return (self._explicit_url if self._explicit_url is not None else os.getenv("VAANISHIELD_MARKET_DATA_API_URL", "")).strip()

    def _api_key(self) -> str:
        return (self._explicit_key if self._explicit_key is not None else os.getenv("VAANISHIELD_MARKET_DATA_API_KEY", "")).strip()

    def is_configured(self) -> bool:
        return bool(self._url())

    def fetch_ipos(self, *, timeout_seconds: float = 8.0) -> ProviderFetchResult:
        url = self._url()
        if not url:
            raise MarketDataUnavailableError("Custom market-data API URL is not configured.")
        http = self._session or requests.Session()
        headers = {"Accept": "application/json"}
        api_key = self._api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            resp = http.get(url, headers=headers, timeout=timeout_seconds)
        except requests.RequestException as exc:
            raise MarketDataUnavailableError(f"Configured market-data feed failed ({type(exc).__name__}).") from None
        if resp.status_code != 200:
            raise MarketDataUnavailableError(f"Configured market-data feed returned HTTP {resp.status_code}.")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise MarketDataInvalidResponseError("Configured market-data feed returned invalid JSON.") from exc

        now_utc = datetime.now(timezone.utc)
        if isinstance(payload, list):
            items = payload
            provider_name = self.provider_name
            source_url = url
            provider_ts = None
        elif isinstance(payload, dict):
            items = payload.get("items") or payload.get("ipos") or payload.get("data")
            if not isinstance(items, list):
                raise MarketDataInvalidResponseError("Configured market-data feed payload missing list of IPO items.")
            provider_name = _clean_str(payload.get("provider_name")) or self.provider_name
            source_url = _clean_str(payload.get("official_source_url")) or url
            provider_ts = _parse_datetime(payload.get("provider_timestamp") or payload.get("as_of"))
        else:
            raise MarketDataInvalidResponseError("Configured market-data feed returned unexpected root type.")

        records: list[IPORecord] = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            name = _clean_str(raw.get("company_name") or raw.get("name"))
            if not name:
                continue
            records.append(
                IPORecord(
                    company_name=name,
                    symbol=_clean_str(raw.get("symbol")),
                    exchange=_clean_str(raw.get("exchange")),
                    segment=_normalize_segment(raw.get("segment") or raw.get("issue_type")),
                    status=_normalize_status(raw.get("status")),
                    open_date=_parse_date(raw.get("open_date")),
                    close_date=_parse_date(raw.get("close_date")),
                    listing_date=_parse_date(raw.get("listing_date")),
                    price_band=_format_price_band(raw.get("min_price"), raw.get("max_price"), raw.get("price_band")),
                    issue_price=_clean_str(raw.get("issue_price")),
                    issue_size=_clean_str(raw.get("issue_size")),
                    listing_price=_clean_str(raw.get("listing_price")),
                    official_source_url=_clean_str(raw.get("official_source_url")) or source_url,
                    provider_name=provider_name,
                    provider_timestamp=_parse_datetime(raw.get("provider_timestamp")) or provider_ts,
                    retrieved_at=now_utc,
                    data_freshness="LIVE",
                )
            )

        return ProviderFetchResult(
            provider_name=provider_name,
            official_source_url=source_url,
            provider_timestamp=provider_ts or now_utc,
            retrieved_at=now_utc,
            records=records,
        )


class NSEPublicIPOProvider(MarketDataProvider):
    """Official NSE India public primary-market issue endpoints.

    Uses standard HTTP GET against NSE's public issue JSON endpoints with
    polite timeout and strict JSON validation. Never attempts to solve
    CAPTCHAs or bypass WAF/access controls; fails cleanly if blocked.
    """

    provider_name = "NSE India Official Public Issues"

    def __init__(self, *, base_url: str = NSE_BASE_URL, session: Any = None, enabled: bool | None = None):
        self.base_url = base_url.rstrip("/")
        self._session = session
        self._enabled = enabled

    def is_configured(self) -> bool:
        if self._enabled is not None:
            return self._enabled
        flag = os.getenv("VAANISHIELD_ENABLE_NSE_PUBLIC_IPO", "true").strip().lower()
        return flag not in {"0", "false", "no", "off"}

    def fetch_ipos(self, *, timeout_seconds: float = 8.0) -> ProviderFetchResult:
        if not self.is_configured():
            raise MarketDataUnavailableError("NSE public IPO provider is disabled.")

        http = self._session or requests.Session()
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-IN,en;q=0.9",
            "Referer": NSE_IPO_PORTAL_URL,
        }
        now_utc = datetime.now(timezone.utc)
        try:
            # Initialize standard public session cookies without bypassing controls.
            http.get(NSE_IPO_PORTAL_URL, headers=headers, timeout=timeout_seconds)
        except requests.RequestException:
            # Proceed to endpoint attempt only if injected/mocked session handles it;
            # real network errors surface cleanly below.
            pass

        endpoints = (
            ("/api/ipo-current-issue", "OPEN"),
            ("/api/ipo-upcoming-issue", "UPCOMING"),
            ("/api/ipo-past-issue", "CLOSED"),
        )
        records: list[IPORecord] = []
        seen_keys: set[tuple[str, str]] = set()
        succeeded_endpoints = 0
        last_error: str | None = None

        for path, default_status in endpoints:
            try:
                resp = http.get(f"{self.base_url}{path}", headers=headers, timeout=timeout_seconds)
            except requests.RequestException as exc:
                last_error = f"{path}: {type(exc).__name__}"
                continue
            if resp.status_code != 200:
                last_error = f"{path}: HTTP {resp.status_code}"
                continue
            try:
                payload = resp.json()
            except ValueError:
                last_error = f"{path}: invalid JSON"
                continue
            if isinstance(payload, dict):
                rows = payload.get("data") or payload.get("items") or []
            elif isinstance(payload, list):
                rows = payload
            else:
                last_error = f"{path}: unexpected JSON root"
                continue
            if not isinstance(rows, list):
                last_error = f"{path}: data is not a list"
                continue
            succeeded_endpoints += 1

            for raw in rows:
                if not isinstance(raw, dict):
                    continue
                name = _clean_str(raw.get("companyName") or raw.get("company_name") or raw.get("name"))
                if not name:
                    continue
                symbol = _clean_str(raw.get("symbol"))
                dedup = (name.casefold(), (symbol or "").casefold())
                if dedup in seen_keys:
                    continue
                seen_keys.add(dedup)

                series = raw.get("series") or raw.get("issueType") or raw.get("segment")
                records.append(
                    IPORecord(
                        company_name=name,
                        symbol=symbol,
                        exchange="NSE",
                        segment=_normalize_segment(series),
                        status=_normalize_status(raw.get("status") or default_status),
                        open_date=_parse_date(raw.get("issueStartDate") or raw.get("openDate") or raw.get("issueOpenDate")),
                        close_date=_parse_date(raw.get("issueEndDate") or raw.get("closeDate") or raw.get("issueCloseDate")),
                        listing_date=_parse_date(raw.get("listingDate") or raw.get("expectedListingDate")),
                        price_band=_format_price_band(raw.get("minPrice"), raw.get("maxPrice"), raw.get("issuePrice") or raw.get("priceBand")),
                        issue_price=_clean_str(raw.get("finalIssuePrice") or raw.get("issuePrice")),
                        issue_size=_clean_str(raw.get("issueSize") or raw.get("noOfSharesOffered")),
                        listing_price=_clean_str(raw.get("listingPrice") or raw.get("listingOpenPrice")),
                        official_source_url=NSE_IPO_PORTAL_URL,
                        provider_name=self.provider_name,
                        provider_timestamp=now_utc,
                        retrieved_at=now_utc,
                        data_freshness="LIVE",
                    )
                )

        if succeeded_endpoints == 0:
            raise MarketDataUnavailableError(
                f"NSE public IPO endpoints are temporarily unavailable ({last_error or 'no response'})."
            )

        return ProviderFetchResult(
            provider_name=self.provider_name,
            official_source_url=NSE_IPO_PORTAL_URL,
            provider_timestamp=now_utc,
            retrieved_at=now_utc,
            records=records,
        )


class CompositeMarketDataProvider(MarketDataProvider):
    """Tries configured market-data providers in priority order without fabricating data."""

    provider_name = "Composite Indian IPO Provider"

    def __init__(self, providers: list[MarketDataProvider] | None = None):
        self.providers = providers if providers is not None else [
            UpstoxIPOProvider(),
            CustomIPOFeedProvider(),
            NSEPublicIPOProvider(),
        ]

    def is_configured(self) -> bool:
        return any(p.is_configured() for p in self.providers)

    def fetch_ipos(self, *, timeout_seconds: float = 8.0) -> ProviderFetchResult:
        errors: list[str] = []
        for provider in self.providers:
            if not provider.is_configured():
                continue
            try:
                result = provider.fetch_ipos(timeout_seconds=timeout_seconds)
                if not isinstance(result, ProviderFetchResult):
                    raise MarketDataInvalidResponseError(f"{provider.provider_name} returned an invalid result object.")
                return result
            except (MarketDataUnavailableError, MarketDataInvalidResponseError) as exc:
                logger.warning("Market-data provider %s failed: %s", provider.provider_name, exc)
                errors.append(f"{provider.provider_name}: {exc}")
            except Exception as exc:
                logger.warning("Unexpected market-data provider error in %s: %s", provider.provider_name, type(exc).__name__)
                errors.append(f"{provider.provider_name}: {type(exc).__name__}")

        if not errors:
            raise MarketDataUnavailableError(
                "No live IPO market-data provider is currently configured."
            )
        raise MarketDataUnavailableError(
            "Live IPO market data is temporarily unavailable from configured providers."
        )
