"""Production settings for the VaaniShield API: config checks, CORS, headers, limits.

Local development is unchanged: everything here is either off or permissive
unless VAANISHIELD_ENV=production (or ENVIRONMENT / APP_ENV) is set.

Environment variables
---------------------
VAANISHIELD_ENV=production         Turns on the checks and hardening below.
VAANISHIELD_PUBLIC_DEMO=true       The site is a public demo on synthetic data: the
                                   demo personas keep their passwords and the account
                                   opening flow shows its synthetic OTP on screen.
VAANISHIELD_CORS_ORIGINS           Comma-separated browser origins allowed to call the
                                   API (the Streamlit server calls it server-side, so
                                   this is only for other browser clients).
VAANISHIELD_MAX_REQUEST_BYTES      Largest request body accepted (default 12 MB).
"""

from __future__ import annotations

import logging
import os

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger("uvicorn.error")

LOCAL_ORIGINS = (
    "http://localhost:8501",
    "http://127.0.0.1:8501",
    "http://localhost:8502",
    "http://127.0.0.1:8502",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)
DEFAULT_MAX_REQUEST_BYTES = 12 * 1024 * 1024   # largest legitimate upload is a 10 MB document


def environment() -> str:
    for name in ("VAANISHIELD_ENV", "ENVIRONMENT", "APP_ENV"):
        value = os.getenv(name, "").strip().lower()
        if value:
            return value
    return "development"


def is_production() -> bool:
    return environment() in {"production", "prod"}


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def is_public_demo() -> bool:
    return _flag("VAANISHIELD_PUBLIC_DEMO")


def cors_origins() -> list[str]:
    raw = os.getenv("VAANISHIELD_CORS_ORIGINS", "").strip()
    if not raw:
        return [] if is_production() else list(LOCAL_ORIGINS)
    origins = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    # A wildcard together with cookies would let any site act as the customer.
    return [origin for origin in origins if origin != "*"]


def max_request_bytes() -> int:
    try:
        value = int(os.getenv("VAANISHIELD_MAX_REQUEST_BYTES", ""))
    except ValueError:
        return DEFAULT_MAX_REQUEST_BYTES
    return value if value > 0 else DEFAULT_MAX_REQUEST_BYTES


def docs_enabled() -> bool:
    """Interactive API docs list every endpoint; keep them off in production."""
    return not is_production() or _flag("VAANISHIELD_ENABLE_API_DOCS")


def config_problems() -> list[str]:
    """Settings that would make a production deployment unsafe or broken."""
    problems = []
    secret = os.getenv("VAANISHIELD_DEMO_SESSION_SECRET", "")
    if len(secret.encode("utf-8")) < 32 or secret.strip().lower().startswith("replace_with"):
        problems.append("VAANISHIELD_DEMO_SESSION_SECRET must be a random value of at least 32 characters.")
    if not _flag("VAANISHIELD_DEMO_COOKIE_SECURE"):
        problems.append("VAANISHIELD_DEMO_COOKIE_SECURE must be true (the site is served over HTTPS).")
    if _flag("VAANISHIELD_ENABLE_DEMO_SESSION"):
        problems.append("VAANISHIELD_ENABLE_DEMO_SESSION must not be true in production.")
    if "*" in os.getenv("VAANISHIELD_CORS_ORIGINS", ""):
        problems.append("VAANISHIELD_CORS_ORIGINS must list exact origins, not '*'.")
    return problems


def config_warnings() -> list[str]:
    warnings = []
    for name, purpose in (
        ("GNANI_API_KEY", "speech (voice chat, read-aloud)"),
        ("GROQ_API_KEY", "the Vaani assistant"),
        ("VAANISHIELD_ACTION_TOKEN", "confirmed banking actions"),
    ):
        value = os.getenv(name, "").strip()
        if not value or value.lower().startswith("replace_with"):
            warnings.append(f"{name} is not set: {purpose} will be unavailable.")
    if is_public_demo():
        for name in ("VAANISHIELD_DEMO_ARJUN_PASSWORD", "VAANISHIELD_DEMO_PRIYA_PASSWORD",
                     "VAANISHIELD_DEMO_RAHUL_PASSWORD"):
            if not os.getenv(name, "").strip():
                warnings.append(f"{name} is not set: that demo persona cannot sign in.")
    return warnings


def check_startup_config() -> None:
    """Refuse to start an unsafe production server; log what is missing."""
    if not is_production():
        return
    for warning in config_warnings():
        logger.warning("production_config_warning %s", warning)
    problems = config_problems()
    if problems:
        for problem in problems:
            logger.error("production_config_error %s", problem)
        raise RuntimeError("Unsafe production configuration: " + " ".join(problems))


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    # The API serves JSON and audio only, never pages.
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if is_production():
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response


class RequestSizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject oversized bodies before they are read into memory."""

    async def dispatch(self, request: Request, call_next):
        length = request.headers.get("content-length")
        if length is not None:
            try:
                too_big = int(length) > max_request_bytes()
            except ValueError:
                return JSONResponse({"detail": "Invalid Content-Length header."}, status_code=400)
            if too_big:
                return JSONResponse({"detail": "Request body is too large."}, status_code=413)
        return await call_next(request)
