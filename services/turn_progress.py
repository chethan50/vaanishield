"""Live progress of an assistant turn, so the chat can say what Vaani is doing.

The turn request runs in one worker thread; anything on that thread (the agent,
its tools, speech synthesis) calls ``report(stage, label)``. The chat polls
``GET /api/v1/assistant/turns/{client_turn_id}/progress`` while it waits. Entries
are keyed by customer and client turn id, hold only a short label (no banking
data), and expire a few minutes after the turn ends.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator

_TTL_SECONDS = 300.0
_lock = threading.Lock()
_store: dict[tuple[str, str], dict] = {}
_local = threading.local()

# What the customer sees while each tool runs.
TOOL_LABELS = {
    "get_my_overview": "Checking your accounts…",
    "search_transactions": "Checking your transactions…",
    "analyze_spending": "Analysing your spending…",
    "get_loans": "Looking up your loans…",
    "check_loan_eligibility": "Checking your loan eligibility…",
    "get_live_ipos": "Fetching live IPO data from NSE…",
    "get_bank_products": "Looking up our products and rates…",
    "prepare_service_form": "Filling in your form…",
    "cancel_service_form": "Cancelling the form…",
    "list_my_requests": "Checking your requests…",
    "card_security_action": "Preparing your card request…",
    "report_card_lost_or_damaged": "Preparing your card request…",
    "pay_loan_emi": "Preparing your EMI payment…",
    "raise_support_ticket": "Preparing your support ticket…",
    "list_support_tickets": "Checking your support tickets…",
    "calculate": "Doing the maths…",
    "finance_calculator": "Crunching the numbers…",
}


def _key(customer_key: str, client_turn_id) -> tuple[str, str]:
    return str(customer_key), str(client_turn_id).casefold()


def _prune(now: float) -> None:
    for key in [k for k, v in _store.items() if v.get("expires_at", now + 1) < now]:
        _store.pop(key, None)


@contextmanager
def tracking(customer_key: str, client_turn_id, label: str = "Reading your message…") -> Iterator[None]:
    """Record progress for this turn on the current thread until it finishes."""
    key = _key(customer_key, client_turn_id)
    now = time.monotonic()
    with _lock:
        _prune(now)
        _store[key] = {"stage": "started", "label": label, "started_at": now, "updated_at": now, "done": False}
    previous = getattr(_local, "key", None)
    _local.key = key
    try:
        yield
    finally:
        _local.key = previous
        with _lock:
            entry = _store.get(key)
            if entry is not None:
                entry.update(stage="done", label="Done", done=True, updated_at=time.monotonic(),
                             expires_at=time.monotonic() + _TTL_SECONDS)


def report(stage: str, label: str) -> None:
    """Update the current turn's status; does nothing outside a tracked turn."""
    key = getattr(_local, "key", None)
    if key is None:
        return
    with _lock:
        entry = _store.get(key)
        if entry is not None and not entry.get("done"):
            entry.update(stage=stage, label=label, updated_at=time.monotonic())


def report_tool(name: str) -> None:
    report(f"tool:{name}", TOOL_LABELS.get(name, "Working on it…"))


def get(customer_key: str, client_turn_id) -> dict | None:
    """The customer's own turn status, or None when unknown or expired."""
    now = time.monotonic()
    with _lock:
        _prune(now)
        entry = _store.get(_key(customer_key, client_turn_id))
        if entry is None:
            return None
        return {
            "stage": entry["stage"],
            "label": entry["label"],
            "done": bool(entry.get("done")),
            "elapsed_ms": round((now - entry["started_at"]) * 1000),
        }
