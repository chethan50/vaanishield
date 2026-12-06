"""Lean multi-provider chat client with tool calling and automatic model fallback.

Messages use the OpenAI chat format internally (system/user/assistant/tool).
Each configured model has its own rate-limit bucket, so when one model is
rate limited or unavailable the next model in the chain is tried immediately.

Configure with ``VAANISHIELD_AGENT_MODELS``, a comma-separated list of
``provider:model`` entries, e.g.
``groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,gemini:gemini-3.8-flash``.

Groq models come first because they answer fastest; when the large Groq model
is out of its per-minute token budget, the smaller Groq model is usually still
free and much quicker than falling back to Gemini. Gemini flash-lite comes
before gemini-3.8-flash: on the free tier 3.8-flash often answers "503 high
demand" only after ~5s, while flash-lite replies in under a second.

Every call is timed into the latency log (see ``latency.py``).

A model that hangs must not hold the customer's reply hostage, so each attempt
has its own time limit: short while another model can still take over, longer
for the last model in the chain (``VAANISHIELD_AGENT_MODEL_TIMEOUT`` and
``VAANISHIELD_AGENT_LAST_MODEL_TIMEOUT``, in seconds).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from services import turn_progress
from services.vaani_agent import latency

logger = logging.getLogger(__name__)

DEFAULT_MODEL_CHAIN = (
    "groq:openai/gpt-oss-120b,"
    "groq:openai/gpt-oss-20b,"
    "gemini:gemini-3.5-flash-lite,"
    "gemini:gemini-3.8-flash,"
    "groq:qwen/qwen3.8-27b"
)

# A model that failed with a rate limit is skipped until this many seconds pass.
_COOLDOWN_SECONDS = 45.0
_cooldowns: dict[str, float] = {}
# A model that keeps answering "unavailable" rests longer each time: 1, 5, then 15 minutes.
_UNAVAILABLE_COOLDOWNS = (60.0, 300.0, 900.0)
_unavailable_streak: dict[str, int] = {}
# Groq reports each model's remaining token budget; models that cannot fit the
# request are skipped instead of being called only to return HTTP 429.
_budgets: dict[str, tuple[int, float]] = {}  # tag -> (remaining tokens, monotonic reset time)


# Seconds one model may take while another model can still take over, and for
# the last model left. Healthy calls finish in about 0.5-2s.
_ATTEMPT_TIMEOUT_SECONDS = 10.0
_LAST_ATTEMPT_TIMEOUT_SECONDS = 20.0


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def attempt_timeout(is_last: bool) -> float:
    """Time limit for one model attempt within a chat call."""
    if is_last:
        return _env_seconds("VAANISHIELD_AGENT_LAST_MODEL_TIMEOUT", _LAST_ATTEMPT_TIMEOUT_SECONDS)
    return _env_seconds("VAANISHIELD_AGENT_MODEL_TIMEOUT", _ATTEMPT_TIMEOUT_SECONDS)


def _seconds(text: str | None) -> float | None:
    """Parse Groq durations such as '7.66s', '1m2.5s' or '450ms'."""
    if not text:
        return None
    total, found = 0.0, False
    for amount, unit in re.findall(r"([0-9.]+)(ms|h|m|s)", str(text)):
        found = True
        total += float(amount) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    if not found:
        try:
            return float(text)
        except ValueError:
            return None
    return total


def _estimate_tokens(messages, tools, max_tokens) -> int:
    chars = sum(len(str(m.get("content") or "")) for m in messages) + len(json.dumps(tools or []))
    return int(chars / 3.3) + max_tokens


def _has_budget(tag: str, needed: int) -> bool:
    remaining, reset_at = _budgets.get(tag, (None, 0.0))
    if remaining is None or time.monotonic() >= reset_at:
        return True
    return remaining >= needed


def nullable_optionals(schema):
    """Let optional tool parameters be null.

    gpt-oss often fills an unused optional field with null ("group_by": null).
    Groq checks tool calls against the schema and rejects that with HTTP 400,
    which costs a fallback to another model, so optional fields accept null and
    null values are then dropped as "not given".
    """
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return schema
    required = set(schema.get("required") or [])
    properties = {}
    for name, prop in schema["properties"].items():
        if name in required or not isinstance(prop, dict) or not isinstance(prop.get("type"), str):
            properties[name] = prop
            continue
        prop = {**prop, "type": [prop["type"], "null"]}
        if isinstance(prop.get("enum"), list):
            prop["enum"] = [*prop["enum"], None]
        properties[name] = prop
    return {**schema, "properties": properties}


class AgentLLMError(RuntimeError):
    """Every configured model failed for this request."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    # Provider-native assistant message, replayed verbatim on the same model.
    raw: Any = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


def _is_configured(value: str | None) -> bool:
    return bool(value) and not value.strip().casefold().startswith("replace_with")


def model_chain() -> list[tuple[str, str]]:
    raw = os.getenv("VAANISHIELD_AGENT_MODELS", "").strip() or DEFAULT_MODEL_CHAIN
    chain = []
    for entry in raw.split(","):
        provider, _, model = entry.strip().partition(":")
        provider = provider.strip().casefold()
        model = model.strip()
        if provider not in {"groq", "gemini"} or not model:
            continue
        key = os.getenv("GROQ_API_KEY" if provider == "groq" else "GEMINI_API_KEY")
        if _is_configured(key):
            chain.append((provider, model))
    return chain


def _classify(exc: Exception) -> str:
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    text = f"{type(exc).__name__} {exc}".casefold()
    if status == 429 or "rate" in text and "limit" in text or "resource_exhausted" in text:
        return "rate_limited"
    if status in (500, 502, 503, 504) or "unavailable" in text or "overloaded" in text or "timeout" in text:
        return "unavailable"
    if status == 413 or "too large" in text or "context_length" in text:
        return "too_large"
    if status in (400, 422) or "tool_use_failed" in text or "invalid" in text:
        return "bad_request"
    if status in (401, 403):
        return "auth"
    return "other"


class AgentLLM:
    """Calls the model chain until one model answers."""

    def __init__(self, chain: list[tuple[str, str]] | None = None):
        self.chain = chain if chain is not None else model_chain()
        self._groq = None
        self._gemini = None

    @property
    def available(self) -> bool:
        return bool(self.chain)

    # ------------------------------------------------------------------ public
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int = 900,
        temperature: float = 0.2,
        prefer: str | None = None,
        purpose: str = "turn",
    ) -> ChatResult:
        order = list(self.chain)
        if prefer:
            order.sort(key=lambda item: f"{item[0]}:{item[1]}" != prefer)
        now = time.monotonic()
        needed = _estimate_tokens(messages, tools, max_tokens)
        ready = [m for m in order if _cooldowns.get(f"{m[0]}:{m[1]}", 0) <= now
                 and _has_budget(f"{m[0]}:{m[1]}", needed)]
        cooling = [m for m in order if m not in ready]
        call: dict[str, Any] = {
            "purpose": purpose, "model": None, "ok": False, "ms": 0, "est_tokens": needed,
            "tools": len(tools or []), "skipped": [f"{p}:{m}" for p, m in cooling], "failed": [],
        }
        started = time.perf_counter()
        last_error: Exception | None = None
        try:
            attempts = ready + cooling
            for index, (provider, model) in enumerate(attempts):
                tag = f"{provider}:{model}"
                timeout = attempt_timeout(is_last=index == len(attempts) - 1)
                attempt_started = time.perf_counter()
                try:
                    if provider == "groq":
                        result = self._groq_chat(model, messages, tools, max_tokens, temperature, timeout)
                    else:
                        result = self._gemini_chat(model, messages, tools, max_tokens, temperature, timeout)
                    result.model = tag
                    _unavailable_streak.pop(tag, None)
                    call.update(
                        model=tag, ok=True, model_ms=latency.elapsed_ms(attempt_started),
                        prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
                        tool_calls=len(result.tool_calls),
                        remaining_tokens=_budgets.get(tag, (None, 0.0))[0] if provider == "groq" else None,
                    )
                    return result
                except Exception as exc:  # noqa: BLE001 - every provider failure falls through
                    kind = _classify(exc)
                    last_error = exc
                    call["failed"].append({
                        "model": tag, "kind": kind, "ms": latency.elapsed_ms(attempt_started), "timeout_s": timeout,
                    })
                    logger.warning("agent_llm_fallback model=%s kind=%s error=%s", tag, kind, type(exc).__name__)
                    self._cool_down(tag, kind, exc)
                    if purpose == "turn":
                        turn_progress.report("fallback", "Busy moment, switching to another model…")
                    continue
            raise AgentLLMError("All assistant models are busy right now.") from last_error
        finally:
            call["ms"] = latency.elapsed_ms(started)
            latency.note_call(call)

    @staticmethod
    def _cool_down(tag: str, kind: str, exc: Exception) -> None:
        """Skip a model that is rate limited or down until it is likely to answer again."""
        if kind == "rate_limited":
            retry_after = None
            response = getattr(exc, "response", None)
            if response is not None:
                headers = getattr(response, "headers", {}) or {}
                retry_after = _seconds(headers.get("retry-after")) or _seconds(headers.get("x-ratelimit-reset-tokens"))
            _cooldowns[tag] = time.monotonic() + min(_COOLDOWN_SECONDS, max(3.0, retry_after or _COOLDOWN_SECONDS))
        elif kind == "unavailable":
            streak = _unavailable_streak.get(tag, 0)
            _unavailable_streak[tag] = streak + 1
            _cooldowns[tag] = time.monotonic() + _UNAVAILABLE_COOLDOWNS[min(streak, len(_UNAVAILABLE_COOLDOWNS) - 1)]

    # -------------------------------------------------------------------- groq
    def _groq_client(self):
        if self._groq is None:
            from groq import Groq

            self._groq = Groq(api_key=os.environ["GROQ_API_KEY"], timeout=_LAST_ATTEMPT_TIMEOUT_SECONDS, max_retries=0)
        return self._groq

    def _groq_chat(self, model, messages, tools, max_tokens, temperature, timeout=None) -> ChatResult:
        payload = []
        for message in messages:
            role = message["role"]
            if role == "assistant":
                item = {"role": "assistant", "content": message.get("content") or ""}
                if message.get("tool_calls"):
                    item["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                        }
                        for call in message["tool_calls"]
                    ]
                payload.append(item)
            elif role == "tool":
                payload.append({
                    "role": "tool",
                    "tool_call_id": message["tool_call_id"],
                    "content": message["content"],
                })
            else:
                payload.append({"role": role, "content": message.get("content") or ""})
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": payload,
            "temperature": temperature,
            "max_completion_tokens": max_tokens,
        }
        if timeout:
            kwargs["timeout"] = timeout
        if tools:
            kwargs["tools"] = [{"type": "function", "function": {**tool, "parameters": nullable_optionals(tool.get("parameters"))}}
                               for tool in tools]
            kwargs["tool_choice"] = "auto"
        if model.startswith("openai/gpt-oss"):
            kwargs["reasoning_effort"] = "low"
        if model.startswith("qwen/"):
            kwargs["reasoning_format"] = "hidden"
        raw = self._groq_client().chat.completions.with_raw_response.create(**kwargs)
        try:
            remaining = int(raw.headers.get("x-ratelimit-remaining-tokens"))
            reset = _seconds(raw.headers.get("x-ratelimit-reset-tokens")) or 60.0
            _budgets[f"groq:{model}"] = (remaining, time.monotonic() + reset)
        except (TypeError, ValueError):
            pass
        response = raw.parse()
        choice = response.choices[0].message
        calls = []
        for call in choice.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
            if isinstance(arguments, dict):
                arguments = {k: v for k, v in arguments.items() if v is not None}  # null = not given
            calls.append(ToolCall(id=call.id or uuid.uuid4().hex, name=call.function.name, arguments=arguments or {}))
        usage = getattr(response, "usage", None)
        return ChatResult(
            text=(choice.content or "").strip(), tool_calls=calls,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
        )

    # ------------------------------------------------------------------ gemini
    def _gemini_client(self):
        if self._gemini is None:
            from google import genai
            from google.genai import types

            self._gemini = genai.Client(
                api_key=os.environ["GEMINI_API_KEY"],
                http_options=types.HttpOptions(timeout=int(_LAST_ATTEMPT_TIMEOUT_SECONDS * 1000)),
            )
        return self._gemini

    def _gemini_chat(self, model, messages, tools, max_tokens, temperature, timeout=None) -> ChatResult:
        from google.genai import types

        system_parts = []
        contents: list[Any] = []
        native_call_ids = {
            call.id
            for m in messages
            if m.get("role") == "assistant" and m.get("raw") is not None
            and str(m.get("model", "")).startswith("gemini:")
            for call in m.get("tool_calls") or []
        }
        for message in messages:
            role = message["role"]
            if role == "system":
                system_parts.append(message["content"])
            elif role == "user":
                contents.append(types.Content(role="user", parts=[types.Part.from_text(text=message["content"])]))
            elif role == "assistant":
                raw = message.get("raw")
                if raw is not None and message.get("model", "").startswith("gemini:"):
                    contents.append(raw)
                    continue
                if message.get("tool_calls"):
                    # A tool exchange from another provider cannot be replayed as
                    # Gemini function calls (they lack Gemini's signatures). Its
                    # results are passed below as plain data; no placeholder text
                    # is written as the model's own words, so it is never echoed.
                    if message.get("content"):
                        contents.append(types.Content(role="model", parts=[types.Part.from_text(text=message["content"])]))
                elif message.get("content"):
                    contents.append(types.Content(role="model", parts=[types.Part.from_text(text=message["content"])]))
            elif role == "tool":
                if message["tool_call_id"] in native_call_ids:
                    contents.append(types.Content(role="user", parts=[types.Part.from_function_response(
                        name=message.get("name") or "tool",
                        response={"result": message["content"]},
                    )]))
                else:
                    contents.append(types.Content(role="user", parts=[types.Part.from_text(
                        text=(f"Data already retrieved for you by the {message.get('name')} tool "
                              f"(use it to answer; do not call it again unless needed): {message['content']}")
                    )]))
        # Gemini requires alternating turns; merge consecutive same-role contents.
        merged: list[Any] = []
        for content in contents:
            if merged and merged[-1].role == content.role:
                merged[-1] = types.Content(role=content.role, parts=list(merged[-1].parts) + list(content.parts))
            else:
                merged.append(content)
        config_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "max_output_tokens": max_tokens + 1024,
            "system_instruction": "\n\n".join(system_parts) or None,
        }
        if tools:
            config_kwargs["tools"] = [types.Tool(function_declarations=[
                types.FunctionDeclaration(
                    name=tool["name"],
                    description=tool.get("description", ""),
                    parameters_json_schema=tool.get("parameters") or {"type": "object", "properties": {}},
                )
                for tool in tools
            ])]
            config_kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
        if timeout:
            config_kwargs["http_options"] = types.HttpOptions(timeout=int(timeout * 1000))
        response = self._gemini_client().models.generate_content(
            model=model, contents=merged, config=types.GenerateContentConfig(**config_kwargs),
        )
        candidate = (response.candidates or [None])[0]
        if candidate is None or candidate.content is None:
            raise RuntimeError("Gemini returned no candidate (unavailable)")
        calls, texts = [], []
        for part in candidate.content.parts or []:
            if getattr(part, "function_call", None):
                fc = part.function_call
                calls.append(ToolCall(id=fc.id or uuid.uuid4().hex, name=fc.name, arguments=dict(fc.args or {})))
            elif getattr(part, "text", None) and not getattr(part, "thought", False):
                texts.append(part.text)
        usage = getattr(response, "usage_metadata", None)
        completion = None
        if usage is not None and getattr(usage, "candidates_token_count", None) is not None:
            completion = int(usage.candidates_token_count) + int(getattr(usage, "thoughts_token_count", 0) or 0)
        return ChatResult(
            text="".join(texts).strip(), tool_calls=calls, raw=candidate.content,
            prompt_tokens=getattr(usage, "prompt_token_count", None), completion_tokens=completion,
        )
