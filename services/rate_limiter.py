"""Configurable sliding-window in-memory rate limiter for high-risk endpoints.

Limitation:
    State is held in-process and is shared across threads in a single FastAPI worker,
    not across multiple worker processes or distributed instances. Multi-worker
    deployments should enforce shared limits in an external store (such as Redis) or
    at the reverse proxy / API gateway layer in addition to these checks.
"""

from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import math
import os
import threading
import time

from fastapi import HTTPException, Request, status

from services import database

_DEFAULTS: dict[str, tuple[str, int, str, int]] = {
    "auth": (
        "VAANISHIELD_AUTH_RATE_LIMIT",
        20,
        "VAANISHIELD_AUTH_RATE_WINDOW_SECONDS",
        60,
    ),
    "assistant": (
        "VAANISHIELD_ASSISTANT_RATE_LIMIT",
        60,
        "VAANISHIELD_ASSISTANT_RATE_WINDOW_SECONDS",
        60,
    ),
    "voice_upload": (
        "VAANISHIELD_UPLOAD_RATE_LIMIT",
        30,
        "VAANISHIELD_UPLOAD_RATE_WINDOW_SECONDS",
        60,
    ),
    "voice_legacy": (
        "VAANISHIELD_LEGACY_VOICE_RATE_LIMIT",
        15,
        "VAANISHIELD_LEGACY_VOICE_RATE_WINDOW_SECONDS",
        60,
    ),
}

_LOCK = threading.Lock()
_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def is_rate_limiting_enabled() -> bool:
    raw = os.getenv("VAANISHIELD_RATE_LIMIT_ENABLED", "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
        return max(minimum, parsed)
    except ValueError:
        return default


def get_scope_config(scope: str) -> tuple[int, int]:
    limit_env, default_limit, window_env, default_window = _DEFAULTS.get(
        scope, ("VAANISHIELD_RATE_LIMIT_DEFAULT", 30, "VAANISHIELD_RATE_WINDOW_SECONDS", 60)
    )
    return _int_env(limit_env, default_limit), _int_env(window_env, default_window)


def _trusted_forwarded_ip(header: str) -> str:
    """The client address added by our own proxy, never one the client wrote itself.

    Proxies append to X-Forwarded-For, so the left entries are whatever the client
    sent (a fresh fake address per request would dodge every limit). With N proxies
    in front of the app (VAANISHIELD_TRUSTED_PROXY_HOPS, 1 on Render), the real
    client is the Nth entry from the right. With 0 the header is ignored.
    """
    hops = _int_env("VAANISHIELD_TRUSTED_PROXY_HOPS", 0, minimum=0)
    entries = [item.strip() for item in header.split(",") if item.strip()]
    if hops <= 0 or len(entries) < hops:
        return ""
    return entries[-hops]


def extract_client_key(request: Request | None, *, subject: str | None = None) -> str:
    """Derive a compact, non-sensitive rate-limit identity from request IP and optional subject."""
    ip = "unknown"
    if request is not None:
        forwarded_for = _trusted_forwarded_ip(request.headers.get("x-forwarded-for") or "")
        if forwarded_for:
            ip = forwarded_for[:64]
        elif request.client and request.client.host:
            ip = str(request.client.host)[:64]
    if subject:
        digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()[:16]
        return f"{ip}:{digest}"
    return ip


def enforce_rate_limit(
    scope: str,
    request: Request | None = None,
    *,
    subject: str | None = None,
    detail: str | None = None,
) -> None:
    """Enforce sliding-window rate limit; raise HTTP 429 with Retry-After when exceeded."""
    if not is_rate_limiting_enabled():
        return

    limit, window_seconds = get_scope_config(scope)
    client_key = extract_client_key(request, subject=subject)
    bucket_key = f"{database.DB_PATH}:{scope}:{client_key}"
    now = time.monotonic()
    cutoff = now - window_seconds

    with _LOCK:
        bucket = _BUCKETS[bucket_key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, int(math.ceil(window_seconds - (now - bucket[0]))))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=detail or "Too many requests. Please wait before trying again.",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)


def reset_rate_limits(scope: str | None = None) -> None:
    """Clear stored rate-limit buckets (used by automated tests)."""
    with _LOCK:
        if scope is None:
            _BUCKETS.clear()
            return
        prefix = f":{scope}:"
        for key in [candidate for candidate in _BUCKETS if prefix in candidate]:
            _BUCKETS.pop(key, None)

