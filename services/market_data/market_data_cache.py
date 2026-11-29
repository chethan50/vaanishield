"""Freshness-aware in-memory cache for public market-data snapshots."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from services.market_data.market_data_models import ProviderFetchResult


DEFAULT_LIVE_TTL_SECONDS = 300       # 5 minutes considered fresh cache
DEFAULT_MAX_STALE_SECONDS = 3600     # 60 minutes max stale fallback window


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


@dataclass(frozen=True)
class CacheLookup:
    snapshot: ProviderFetchResult
    age_seconds: float
    is_fresh: bool
    is_stale_usable: bool


class MarketDataCache:
    """Thread-safe TTL cache that explicitly tracks freshness and staleness."""

    def __init__(
        self,
        *,
        live_ttl_seconds: int | None = None,
        max_stale_seconds: int | None = None,
    ):
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[datetime, ProviderFetchResult]] = {}
        self.live_ttl_seconds = (
            live_ttl_seconds
            if live_ttl_seconds is not None
            else _env_int("VAANISHIELD_MARKET_DATA_TTL_SECONDS", DEFAULT_LIVE_TTL_SECONDS, minimum=10, maximum=1800)
        )
        self.max_stale_seconds = (
            max_stale_seconds
            if max_stale_seconds is not None
            else _env_int("VAANISHIELD_MARKET_DATA_MAX_STALE_SECONDS", DEFAULT_MAX_STALE_SECONDS, minimum=60, maximum=86400)
        )

    def get(self, key: str, *, now: datetime | None = None) -> CacheLookup | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            entry = self._entries.get(key)
        if entry is None:
            return None
        stored_at, snapshot = entry
        age = max(0.0, (current - stored_at).total_seconds())
        is_fresh = age <= self.live_ttl_seconds
        is_stale_usable = age <= self.max_stale_seconds
        return CacheLookup(
            snapshot=snapshot,
            age_seconds=age,
            is_fresh=is_fresh,
            is_stale_usable=is_stale_usable,
        )

    def put(self, key: str, snapshot: ProviderFetchResult, *, now: datetime | None = None) -> None:
        stored_at = now or datetime.now(timezone.utc)
        with self._lock:
            self._entries[key] = (stored_at, snapshot)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
