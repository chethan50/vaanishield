"""Request-scoped, content-free assistant stage diagnostics."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import time

_correlation = ContextVar("assistant_correlation", default=None)
_tool = ContextVar("assistant_tool", default=None)
logger = logging.getLogger("services.assistant_service")


@contextmanager
def request_scope(correlation_id, tool=None):
    correlation_token = _correlation.set(str(correlation_id))
    tool_token = _tool.set(tool)
    try:
        yield
    finally:
        _tool.reset(tool_token)
        _correlation.reset(correlation_token)


@contextmanager
def stage(name, **metadata):
    started = time.perf_counter()
    status = "succeeded"
    try:
        yield
    except Exception:
        status = "failed"
        raise
    finally:
        correlation = _correlation.get()
        if correlation is not None:
            payload = {"event": "assistant_stage_timing", "correlation_id": correlation,
                       "stage": name, "status": status,
                       "duration_ms": round((time.perf_counter() - started) * 1000, 2)}
            if _tool.get():
                payload["tool"] = _tool.get()
            # Never accept prompt, SQL, arguments, result contents, or provider prose.
            for key in ("request_stage", "attempt", "recovery", "operation"):
                if key in metadata:
                    payload[key] = metadata[key]
            logger.info("assistant_execution_trace %s", json.dumps(payload, sort_keys=True))
