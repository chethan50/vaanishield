"""Latency log for Vaani's model calls: timings and token counts only, never message text.

Every model call writes one ``llm_call`` line (which model answered, how long it
took, tokens used, which models failed or were skipped first). Every agent turn
writes one ``turn`` line that adds those up, so a slow reply can be traced to
rate-limit fallbacks, extra tool rounds, the spoken rewrite or the tools.

Lines are JSON, appended to ``logs/vaani_llm_latency.log``. Set
``VAANISHIELD_AGENT_LATENCY_LOG`` to another path, or to ``off`` to stop
writing the file. Nothing is written while the test suite runs. Summarise with
``python -m scripts.vaani_latency_report``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

DEFAULT_LOG_PATH = Path(__file__).resolve().parents[2] / "logs" / "vaani_llm_latency.log"
_write_lock = threading.Lock()
_local = threading.local()


def log_path() -> Path | None:
    raw = os.getenv("VAANISHIELD_AGENT_LATENCY_LOG", "").strip()
    if raw.casefold() in {"off", "0", "false", "disabled", "none"}:
        return None
    if not raw:
        try:
            from services.database_test_isolation import test_execution

            if test_execution():
                return None
        except Exception:  # pragma: no cover - defensive
            pass
    return Path(raw) if raw else DEFAULT_LOG_PATH


def write(record: dict[str, Any]) -> None:
    record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **record}
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    logger.info("vaani_latency %s", line)
    path = log_path()
    if path is None:
        return
    try:
        with _write_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except OSError:  # the log must never break a reply
        logger.debug("vaani_latency_write_failed", exc_info=True)


def current_turn() -> dict[str, Any] | None:
    """The turn record being built on this thread, if any."""
    return getattr(_local, "turn", None)


@contextmanager
def turn(kind: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Time one agent turn and write its summary line when it ends."""
    record: dict[str, Any] = {
        "event": "turn", "kind": kind, **fields,
        "total_ms": 0, "llm_calls": 0, "llm_ms": 0, "speech_ms": 0, "tool_ms": 0, "rounds": 0,
        "fallbacks": 0, "models": [], "prompt_tokens": 0, "completion_tokens": 0, "error": None,
    }
    previous = current_turn()
    _local.turn = record
    started = time.perf_counter()
    try:
        yield record
    except Exception as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        record["total_ms"] = elapsed_ms(started)
        _local.turn = previous
        write(record)


def note_call(call: dict[str, Any]) -> None:
    """Write one model call and add it to the current turn on this thread."""
    write({"event": "llm_call", **call})
    record = current_turn()
    if record is None:
        return
    record["llm_calls"] += 1
    record["llm_ms"] += int(call.get("ms") or 0)
    if call.get("purpose") == "speech":
        record["speech_ms"] += int(call.get("ms") or 0)
    record["fallbacks"] += len(call.get("failed") or [])
    record["prompt_tokens"] += int(call.get("prompt_tokens") or 0)
    record["completion_tokens"] += int(call.get("completion_tokens") or 0)
    if call.get("model") and call["model"] not in record["models"]:
        record["models"].append(call["model"])


def elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
