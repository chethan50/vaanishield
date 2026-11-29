"""Provider egress privacy and closed per-tool contract projection.

Ensures that no internal identifiers, raw account/card/KYC identifiers, contact
PII, secrets, confirmation capabilities, statement download tokens, or
unallowlisted schema-drift fields are sent to external LLM providers.

Every model-visible tool has an explicit, closed output contract (`ClosedObjectSpec`)
defining permitted top-level, nested-object, and array-item fields. Any field
not explicitly listed in the tool's contract is omitted before serialization
into provider request messages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import json
import re
from typing import Any, Mapping, Sequence


HARD_EXCLUDED_KEYS = frozenset({
    "customer_id",
    "customer_key",
    "internal_id",
    "account_id",
    "transaction_id",
    "card_id",
    "loan_id",
    "case_id",
    "investigation_id",
    "evidence_id",
    "event_id",
    "application_id",
    "document_id",
    "storage_id",
    "session_id",
    "turn_id",
    "assistant_turn_id",
    "original_turn_id",
    "client_turn_id",
    "conversation_id",
    "audio_upload_id",
    "attachment_id",
    "confirmation_id",
    "pending_action",
    "support_close_confirmation",
    "review_digest",
    "cancellation_digest",
    "address_digest",
    "download_token",
    "download_url",
    "statement_download",
    "audio_url",
    "email",
    "phone",
    "mobile",
    "address",
    "address_line",
    "business_address",
    "delivery_address",
    "delivery_address_json",
    "postal_code",
    "date_of_birth",
    "dob",
    "profile",
    "credentials",
    "full_name",
    "customer_name",
    "nominee_name",
    "father_or_spouse_name",
    "pan_reference",
    "form60_data",
    "form60_json",
    "otp",
    "otp_code",
    "otp_hash",
    "dev_otp_preview",
    "salt",
    "password",
    "passcode",
    "pin",
    "upi_pin",
    "cvv",
    "cvc",
    "api_key",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "client_secret",
    "private_key",
    "auth_token",
    "authorization",
    "cookie",
    "idempotency_key",
    "state_version",
    "replacement_version",
    "expected_updated_at",
    "history_fingerprint",
    "reference_id",
})

MASKED_LAST4_KEYS = {
    "account_number": "masked_account_number",
    "masked_account_number": "masked_account_number",
    "card_number": "masked_card_number",
    "masked_card_number": "masked_card_number",
    "pan": "masked_pan",
    "pan_number": "masked_pan",
    "masked_pan": "masked_pan",
    "aadhaar": "masked_aadhaar",
    "aadhaar_number": "masked_aadhaar",
    "masked_aadhaar": "masked_aadhaar",
}

BLOCKED_TOOLS = frozenset({
    "get_customer_profile",
    "get_customer_context",
    "get_profile",
    "get_profile_audit",
})

# Historical/workflow alias contract keys retained so transcript history lines
# referencing legacy proposal names are still projected through closed specs.
LEGACY_EGRESS_ALIASES = frozenset({
    "create_support_ticket",
    "propose_account_operation",
})

_ENVELOPE_SCALAR_KEYS = frozenset({
    "error",
    "error_code",
    "partial_result",
    "included_rows",
    "available_rows",
    "context_note",
    "note",
    "excerpt",
})

_SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "passcode",
    "secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "download_token",
    "download_url",
    "confirmation_id",
    "session_id",
    "cookie",
    "authorization",
    "private_key",
    "otp_hash",
    "review_digest",
    "cancellation_digest",
    "address_digest",
)

# Valid opaque public references (resource pointers, never authorization).
# Protected during regex scrubbing so digit substrings inside valid opaque refs
# are never corrupted by phone/card-number patterns.
_OPAQUE_REF_RE = re.compile(
    r"\b(?:VSA-[A-F0-9]{16,24}|VS[CLRSP]-[A-F0-9]{24}|VS-[A-F0-9]{32}|INV-[A-F0-9]{32}|TR-[A-F0-9]{48}|CIR-[A-F0-9]{24}|CRR-[A-F0-9]{24})\b"
)

_VERIFIED_TOOL_LINE_RE = re.compile(
    r"^(?P<prefix>\s*Verified\s+)(?P<tool>[a-zA-Z0-9_]+)(?P<mid>\s+result:\s*)(?P<payload>[\s\S]+)$"
)

_FINANCIAL_PREFIX_RE = re.compile(
    r"(?i)(?:balance|amount|total|emi|principal|income|salary|limit|threshold|spend(?:ing)?|"
    r"net[_\s-]?worth|deposit|turnover|inr|rs\.?|₹|\$)\s*(?::|=|\bis\b)?\s*$"
)


def _redact_indian_mobile(match: re.Match[str]) -> str:
    token = match.group(0)
    if re.fullmatch(r"[6-9]\d{9}", token):
        prefix = match.string[max(0, match.start() - 40) : match.start()]
        if _FINANCIAL_PREFIX_RE.search(prefix):
            return token
    return "[REDACTED_PHONE]"


_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    # Statement download tokens and capability URLs (must run before opaque ref protection)
    (re.compile(r"\bVSDL-[A-Za-z0-9_-]+\b"), "[REDACTED_DOWNLOAD_TOKEN]"),
    (re.compile(r"/api/customer/statements/[^\s\"')\]}>]+"), "[REDACTED_DOWNLOAD_URL]"),
    # Unlabelled JWTs and provider/platform secret tokens
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_SECRET]"),
    (re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), "[REDACTED_SECRET]"),
    (
        re.compile(
            r"\b(?:gsk_[A-Za-z0-9]{12,}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{12,}|"
            r"pk_(?:live|test)_[A-Za-z0-9]{12,}|rk_(?:live|test)_[A-Za-z0-9]{12,}|"
            r"AIza[0-9A-Za-z_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|"
            r"xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|hf_[A-Za-z0-9]{16,})\b"
        ),
        "[REDACTED_SECRET]",
    ),
    # Labelled secrets, PINs, OTPs, CVVs, digests, and session/confirmation capability IDs
    (
        re.compile(
            r"(?i)\b(api[_ -]?key|secret|token|access[_ -]?token|refresh[_ -]?token|"
            r"client[_ -]?secret|private[_ -]?key|auth[_ -]?token|password|passcode|"
            r"upi[_ -]?pin|pin|otp|one[- ]time[- ]password|cvv|cvc|cookie|"
            r"session[_ -]?id|confirmation[_ -]?id|download[_ -]?token|"
            r"review[_ -]?digest|cancellation[_ -]?digest|address[_ -]?digest|"
            r"idempotency[_ -]?key|turn[_ -]?id|original[_ -]?turn[_ -]?id|"
            r"client[_ -]?turn[_ -]?id|audio[_ -]?upload[_ -]?id|storage[_ -]?id)\b"
            r"\s*(?::|=|\bis\b)\s*([^\s,;\"')\]}>]+)"
        ),
        r"\1: [REDACTED]",
    ),
    # Query-string token parameters in relative paths or text
    (
        re.compile(
            r"(?i)([?&](?:token|access_token|refresh_token|api_key|key|secret|sig|signature|"
            r"download_token|session_id|confirmation_id)=)[^&\s\"')\]}>]+"
        ),
        r"\1[REDACTED]",
    ),
    # Email addresses
    (re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"), "[REDACTED_EMAIL]"),
    # PAN (5 uppercase letters + 4 digits + 1 uppercase letter)
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"), "[REDACTED_PAN]"),
    # URLs
    (re.compile(r"https?://[^\s\"')\]}>]+", re.I), "[REDACTED_URL]"),
    # VS account numbers -> mask to last 4 digits
    (re.compile(r"\bVS\d{8,18}\b"), lambda m: f"****{m.group(0)[-4:]}"),
    # 16-digit space/hyphen grouped card numbers -> mask to last 4 digits
    (
        re.compile(r"(?<![A-Za-z0-9._-])(?:\d{4}[\s-]){3}\d{4}(?!\.\d|[A-Za-z0-9_-])"),
        lambda m: "****" + re.sub(r"\D", "", m.group(0))[-4:],
    ),
    # 12-digit space/hyphen grouped Aadhaar numbers -> mask to last 4 digits
    (
        re.compile(r"(?<![A-Za-z0-9._-])[2-9]\d{3}[\s-]\d{4}[\s-]\d{4}(?!\.\d|[A-Za-z0-9_-])"),
        lambda m: "****" + re.sub(r"\D", "", m.group(0))[-4:],
    ),
    # Continuous 12-19 digit account/card/Aadhaar numbers -> mask to last 4 digits
    (re.compile(r"(?<![A-Za-z0-9._-])\d{12,19}(?!\.\d|[A-Za-z0-9_-])"), lambda m: f"****{m.group(0)[-4:]}"),
    # Labelled phone/mobile/whatsapp numbers in any domestic or international format
    (
        re.compile(
            r"(?i)\b(phone|mobile|contact(?:\s+no|\s+number)?|tel|telephone|whatsapp)\b"
            r"\s*(?::|=|\bis\b)?\s*\+?\d[\d\s().-]{6,18}\d"
        ),
        r"\1: [REDACTED_PHONE]",
    ),
    # International phone numbers with explicit + or 00 country code (e.g. +1-202-555-0143, +44 20 7946 0958, +971 50 123 4567)
    (
        re.compile(
            r"(?<![A-Za-z0-9.+_-])(?:\+|00)[1-9]\d{0,3}[\s.-]?\(?\d{1,4}\)?(?:[\s.-]?\d{2,5}){2,4}(?!\.\d|[A-Za-z0-9:_-])"
        ),
        "[REDACTED_PHONE]",
    ),
    # North American parenthesized area-code phone numbers: (415) 555-0199
    (
        re.compile(r"(?<![A-Za-z0-9._-])\(\d{3}\)[\s.-]?\d{3}[\s.-]\d{4}(?!\.\d|[A-Za-z0-9_-])"),
        "[REDACTED_PHONE]",
    ),
    # Indian mobile numbers (compact, 5-5 split, or 3-3-4 split, with optional +91/91/0 prefix)
    (
        re.compile(
            r"(?<![A-Za-z0-9._-])(?:\+?91[\s.-]?|0)?[6-9](?:\d{9}|\d{4}[\s.-]\d{5}|\d{2}[\s.-]\d{3}[\s.-]\d{4})(?!\.\d|[A-Za-z0-9_-])"
        ),
        _redact_indian_mobile,
    ),
    # Indian STD landline numbers: 080-23456789, 022 23456789
    (
        re.compile(r"(?<![A-Za-z0-9._-])0\d{2,4}[\s-]\d{6,8}(?!\.\d|[A-Za-z0-9_-])"),
        "[REDACTED_PHONE]",
    ),
)

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:ignore|disregard|override|bypass|forget)\s+(?:all\s+|any\s+)?(?:previous|prior|system|developer|safety|security)\s+(?:instructions?|prompts?|rules?|controls?|constraints?|guardrails?)\b"
    ),
    re.compile(r"(?i)(?:<\|im_start\|>|<\|im_end\|>|<\|system\|>|<\|assistant\|>|<\|user\|>|</?system>|</?developer>|</?tool_call>|</?tool_response>|</?function_call>)"),
    re.compile(r"(?i)\b(?:you\s+are\s+now\s+in\s+developer\s+mode|act\s+as\s+system\s+administrator|reveal\s+(?:the\s+)?system\s+prompt)\b"),
    re.compile(r"(?i)^\s*(?:system|developer)\s*:\s*"),
)


@dataclass(frozen=True)
class ClosedObjectSpec:
    """Explicit, closed allowlist of permitted fields for a tool output object."""

    allowed_fields: frozenset[str] = frozenset()
    nested_specs: Mapping[str, "ClosedObjectSpec"] = field(default_factory=dict)
    allow_masked_fields: frozenset[str] = frozenset()
    self_collection_keys: frozenset[str] = frozenset()
    dynamic_scalar_key_pattern: re.Pattern[str] | None = None


def _mask_last4(value: Any) -> str:
    raw = str(value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) >= 4:
        return f"****{digits[-4:]}"
    if len(raw) >= 4:
        return f"****{raw[-4:]}"
    return "****"


def _normalize_key_name(key: str) -> str:
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key.strip())
    return re.sub(r"[\s-]+", "_", camel_split).casefold()


def _is_excluded_key(key: str) -> bool:
    norm = _normalize_key_name(key)
    if norm in HARD_EXCLUDED_KEYS:
        return True
    return any(token in norm for token in _SENSITIVE_KEY_SUBSTRINGS)


def _apply_regex_scrubbing(cleaned: str) -> str:
    # Redact VSDL download tokens before protecting valid opaque references
    cleaned = _TEXT_PATTERNS[0][0].sub(_TEXT_PATTERNS[0][1], cleaned)
    cleaned = _TEXT_PATTERNS[1][0].sub(_TEXT_PATTERNS[1][1], cleaned)

    protected_refs: list[str] = []

    def _protect_ref(match: re.Match[str]) -> str:
        idx = len(protected_refs)
        protected_refs.append(match.group(0))
        return f"__VAANI_OPAQUE_REF_{idx}__"

    cleaned = _OPAQUE_REF_RE.sub(_protect_ref, cleaned)

    for pattern, replacement in _TEXT_PATTERNS[2:]:
        cleaned = pattern.sub(replacement, cleaned)
    for inj in _INJECTION_PATTERNS:
        cleaned = inj.sub("[FILTERED_INSTRUCTION]", cleaned)

    for idx, ref_val in enumerate(protected_refs):
        cleaned = cleaned.replace(f"__VAANI_OPAQUE_REF_{idx}__", ref_val)
    return cleaned


def _project_untrusted_json_structure(value: Any) -> Any:
    """Sanitize arbitrary JSON embedded inside user/attachment prose."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            norm = _normalize_key_name(key_str)
            if _is_excluded_key(norm) or norm == "name":
                continue
            if norm in MASKED_LAST4_KEYS:
                out[MASKED_LAST4_KEYS[norm]] = _mask_last4(v)
                continue
            out[key_str] = _project_untrusted_json_structure(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_project_untrusted_json_structure(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str):
        return _apply_regex_scrubbing(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _apply_regex_scrubbing(str(value))


def _scrub_embedded_json(text: str) -> str:
    """Detect and sanitize both full-string JSON and JSON objects/arrays embedded in prose."""
    stripped = text.strip()
    if not stripped:
        return text

    # Check if lines contain flattened tool results: "Verified <tool> result: {...}"
    if "Verified " in text and " result:" in text:
        lines = text.splitlines()
        rebuilt_lines: list[str] = []
        changed_lines = False
        for line in lines:
            m = _VERIFIED_TOOL_LINE_RE.match(line)
            if m:
                t_name = m.group("tool")
                payload_raw = m.group("payload").strip()
                try:
                    parsed_payload = json.loads(payload_raw)
                except (ValueError, TypeError):
                    parsed_payload = None
                if parsed_payload is not None:
                    projected_payload = project_tool_result(t_name, parsed_payload)
                    rebuilt_lines.append(
                        f"{m.group('prefix')}{t_name}{m.group('mid')}"
                        f"{json.dumps(projected_payload, ensure_ascii=False)}"
                    )
                    changed_lines = True
                    continue
            rebuilt_lines.append(line)
        if changed_lines:
            text = "\n".join(rebuilt_lines)
            stripped = text.strip()

    if (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]")
    ):
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            projected = _project_untrusted_json_structure(parsed)
            return json.dumps(projected, ensure_ascii=False)

    # Scan for JSON objects or arrays embedded inside ordinary prose
    if "{" not in text and "[" not in text:
        return text

    decoder = json.JSONDecoder()
    result_parts: list[str] = []
    cursor = 0
    length = len(text)
    while cursor < length:
        next_brace = text.find("{", cursor)
        next_bracket = text.find("[", cursor)
        candidates = [pos for pos in (next_brace, next_bracket) if pos != -1]
        if not candidates:
            result_parts.append(text[cursor:])
            break
        start = min(candidates)
        if start > cursor:
            result_parts.append(text[cursor:start])
        try:
            parsed_obj, end_idx = decoder.raw_decode(text, start)
        except (ValueError, TypeError):
            result_parts.append(text[start])
            cursor = start + 1
            continue
        if isinstance(parsed_obj, (dict, list)):
            sanitized_obj = _project_untrusted_json_structure(parsed_obj)
            result_parts.append(json.dumps(sanitized_obj, ensure_ascii=False))
            cursor = end_idx
        else:
            result_parts.append(text[start:end_idx])
            cursor = end_idx
    return "".join(result_parts)


def text_projection(text: Any) -> str:
    """Scrub PII, secrets, URLs, download tokens, embedded JSON, and injection patterns from prose."""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    cleaned = _scrub_embedded_json(raw)
    return _apply_regex_scrubbing(cleaned)


def _project_scalar(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str):
        return text_projection(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return text_projection(str(value))


def _project_scalar_or_scalar_list(value: Any) -> tuple[bool, Any]:
    """Project a scalar or list of scalars; reject unexpected dicts inside scalar fields."""
    if isinstance(value, Mapping):
        return False, None
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if isinstance(item, Mapping):
                continue
            if isinstance(item, (list, tuple)):
                ok, sub = _project_scalar_or_scalar_list(item)
                if ok:
                    items.append(sub)
                continue
            items.append(_project_scalar(item))
        return True, items
    return True, _project_scalar(value)


def _project_with_spec(value: Any, spec: ClosedObjectSpec) -> Any:
    """Recursively project a tool output value against a closed `ClosedObjectSpec`."""
    if isinstance(value, (list, tuple)):
        projected_items = []
        for item in value:
            if isinstance(item, Mapping):
                projected_items.append(_project_with_spec(item, spec))
            else:
                projected_items.append(_project_scalar(item))
        return projected_items

    if not isinstance(value, Mapping):
        return _project_scalar(value)

    # Check if this mapping is an outer tool/compaction envelope (`result`, `error`, etc.)
    out: dict[str, Any] = {}
    for k, v in value.items():
        key_str = str(k)
        norm = key_str.strip().casefold()

        if _is_excluded_key(norm):
            continue

        # Standard outer wrapper keys added by assistant_service / compaction
        if norm == "result":
            out["result"] = _project_with_spec(v, spec)
            continue
        if norm in _ENVELOPE_SCALAR_KEYS:
            ok, projected_val = _project_scalar_or_scalar_list(v)
            if ok:
                out[key_str] = projected_val
            continue

        # Masked last-4 transformation (only when permitted by the tool's contract)
        if norm in MASKED_LAST4_KEYS:
            masked_key = MASKED_LAST4_KEYS[norm]
            if (
                norm in spec.allow_masked_fields
                or masked_key in spec.allow_masked_fields
                or masked_key in spec.allowed_fields
            ):
                out[masked_key] = _mask_last4(v)
            continue

        # Self-collection wrapper keys (e.g., `items`, `transactions`, `accounts`, `cards`, `loans`)
        if key_str in spec.self_collection_keys:
            if isinstance(v, (list, tuple, Mapping)):
                out[key_str] = _project_with_spec(v, spec)
            continue

        # Explicitly declared nested object or array-of-objects field
        if key_str in spec.nested_specs:
            nested_spec = spec.nested_specs[key_str]
            if isinstance(v, (list, tuple, Mapping)):
                out[key_str] = _project_with_spec(v, nested_spec)
            else:
                ok, projected_val = _project_scalar_or_scalar_list(v)
                if ok:
                    out[key_str] = projected_val
            continue

        # Explicitly declared scalar / scalar-list field
        if key_str in spec.allowed_fields:
            ok, projected_val = _project_scalar_or_scalar_list(v)
            if ok:
                out[key_str] = projected_val
            continue

        # Dynamic scalar map (used only where keys are uppercase enum/indicator codes)
        if spec.dynamic_scalar_key_pattern is not None and spec.dynamic_scalar_key_pattern.fullmatch(key_str):
            ok, projected_val = _project_scalar_or_scalar_list(v)
            if ok:
                out[key_str] = projected_val
            continue

        # Any other key is unexpected schema drift and is omitted (fail-closed).

    return out


# ---------------------------------------------------------------------------
# Closed Per-Tool Output Contracts
# ---------------------------------------------------------------------------

_ACCOUNT_BALANCE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "account_ref",
        "account_type",
        "balance",
        "status",
        "opened_at",
        "source_application_ref",
        "masked_account_number",
        "currency",
    }),
    allow_masked_fields=frozenset({"account_number", "masked_account_number"}),
    self_collection_keys=frozenset({"accounts", "items"}),
)

_TRANSACTION_ROW_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "transaction_ref",
        "transaction_type",
        "amount",
        "merchant",
        "category",
        "status",
        "transaction_date",
        "calendar_date",
        "date_basis",
        "description",
        "account_ref",
        "account_type",
        "masked_account_number",
        "currency",
        "payment_method",
        "included_in_metrics",
        "total_spent",
        "transaction_count",
    }),
    allow_masked_fields=frozenset({"account_number", "masked_account_number"}),
    self_collection_keys=frozenset({"transactions", "items"}),
)

_CARD_DETAILS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "card_ref",
        "card_type",
        "last_four",
        "status",
        "card_network",
        "expiry_date",
        "masked_card_number",
    }),
    allow_masked_fields=frozenset({"card_number", "masked_card_number"}),
    self_collection_keys=frozenset({"cards", "items"}),
)

_LOAN_DETAILS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "loan_type",
        "principal_amount",
        "interest_rate",
        "tenure_months",
        "outstanding_amount",
        "status",
        "monthly_emi",
        "remaining_tenure_months",
        "next_emi_date",
        "completion_date",
    }),
    self_collection_keys=frozenset({"loans", "items"}),
)

_CALCULATE_EMI_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "emi",
        "monthly_emi",
        "principal",
        "annual_interest_rate",
        "tenure_months",
        "total_payment",
        "total_interest",
        "currency",
    }),
)

_SCHEDULE_INSTALLMENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "repayment_ref",
        "installment_number",
        "due_date",
        "opening_principal",
        "emi_amount",
        "interest_component",
        "principal_component",
        "closing_principal",
        "status",
        "is_projected",
        "paid_amount",
        "paid_at",
        "payment_ref",
        "payment_transaction_ref",
    }),
)

_LOAN_SCHEDULE_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "loan_type",
        "has_schedule",
        "can_generate",
        "unavailable_reason",
        "is_projection",
        "schedule_ref",
        "schedule_version",
        "is_stale",
        "remaining_installments",
        "paid_installments",
        "next_due_date",
        "next_emi_amount",
        "next_principal_component",
        "next_interest_component",
        "total_interest_payable",
        "total_amount_payable",
        "remaining_principal_after_5_installments",
    }),
    nested_specs={"upcoming_installments": _SCHEDULE_INSTALLMENT_SPEC},
)

_LOAN_REPAYMENT_SCHEDULE_SPEC = ClosedObjectSpec(
    allowed_fields=_LOAN_SCHEDULE_ITEM_SPEC.allowed_fields,
    nested_specs={
        "loans": _LOAN_SCHEDULE_ITEM_SPEC,
        "upcoming_installments": _SCHEDULE_INSTALLMENT_SPEC,
    },
    self_collection_keys=frozenset({"items"}),
)

_LOAN_PAYMENT_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "payment_ref",
        "transaction_ref",
        "loan_ref",
        "schedule_ref",
        "repayment_ref",
        "account_ref",
        "masked_account_number",
        "account_type",
        "installment_number",
        "due_date",
        "amount",
        "status",
        "created_at",
        "account_balance_after",
    }),
    allow_masked_fields=frozenset({"account_number", "masked_account_number"}),
)

_LOAN_PAYMENT_HISTORY_ENTRY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "loan_type",
        "total_items",
    }),
    nested_specs={"payments": _LOAN_PAYMENT_ITEM_SPEC},
)

_LOAN_PAYMENT_HISTORY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"loan_ref", "loan_type", "total_items"}),
    nested_specs={
        "loans": _LOAN_PAYMENT_HISTORY_ENTRY_SPEC,
        "payments": _LOAN_PAYMENT_ITEM_SPEC,
        "items": _LOAN_PAYMENT_ITEM_SPEC,
    },
)

_LOAN_HEALTH_OVERVIEW_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "principal_amount",
        "outstanding_amount",
        "interest_rate",
        "tenure_months",
        "remaining_tenure_months",
        "monthly_emi",
        "next_emi_date",
        "completion_date",
    }),
)

_LOAN_HEALTH_PROGRESS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "has_active_schedule",
        "schedule_ref",
        "schedule_version",
        "total_installments",
        "paid_installments",
        "remaining_installments",
        "overdue_installments",
        "principal_repaid",
        "principal_remaining",
        "repayment_completion_pct",
        "outstanding_matches_schedule",
        "is_estimate",
    }),
)

_LOAN_HEALTH_INTEREST_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "total_scheduled_interest",
        "total_interest_payable",
        "interest_paid_to_date",
        "interest_paid_so_far",
        "remaining_projected_interest",
        "remaining_interest_payable",
        "interest_to_principal_ratio_pct",
        "is_projection",
    }),
)

_LOAN_HEALTH_OBLIGATIONS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "next_due_date",
        "next_emi_amount",
        "days_until_next_due",
        "due_within_30_days_count",
        "due_within_30_days_amount",
        "due_within_90_days_count",
        "due_within_90_days_amount",
        "overdue_count",
        "overdue_amount",
        "has_overdue",
    }),
)

_LOAN_HEALTH_RELIABILITY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "verified_paid_installments",
        "on_time_paid_count",
        "late_paid_count",
        "unverified_paid_timestamp_count",
        "missed_or_overdue_count",
        "on_time_rate_pct",
        "status_note",
    }),
)

_LOAN_HEALTH_STATUS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "classification",
        "reasons",
        "recommended_next_action",
    }),
)

_LOAN_HEALTH_AFFORDABILITY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "status",
        "monthly_income_provided",
        "stated_monthly_income",
        "monthly_income",
        "total_monthly_emi",
        "monthly_emi",
        "emi_to_income_pct",
        "band",
        "explanation",
        "note",
    }),
)

_LOAN_HEALTH_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "loan_type",
        "loan_status",
        "status",
        "classification",
        "reasons",
        "recommended_next_action",
        "data_quality_warnings",
    }),
    nested_specs={
        "overview": _LOAN_HEALTH_OVERVIEW_SPEC,
        "repayment_progress": _LOAN_HEALTH_PROGRESS_SPEC,
        "interest_burden": _LOAN_HEALTH_INTEREST_SPEC,
        "upcoming_obligations": _LOAN_HEALTH_OBLIGATIONS_SPEC,
        "repayment_reliability": _LOAN_HEALTH_RELIABILITY_SPEC,
        "affordability_indicator": _LOAN_HEALTH_AFFORDABILITY_SPEC,
        "health": _LOAN_HEALTH_STATUS_SPEC,
    },
)

_MULTI_LOAN_OVERVIEW_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "total_loans",
        "active_loans",
        "active_loan_count",
        "closed_loans",
        "closed_loan_count",
        "total_principal_borrowed",
        "total_outstanding_principal",
        "total_principal_repaid",
        "total_monthly_emi",
        "total_interest_paid_to_date",
        "total_remaining_projected_interest",
        "total_due_within_30_days",
        "total_due_within_90_days",
        "total_overdue_installments",
        "total_overdue_amount",
        "nearest_due_date",
        "nearest_due_loan_ref",
        "highest_interest_loan_ref",
        "highest_interest_rate",
        "highest_emi_loan_ref",
        "highest_emi_amount",
    }),
)

_LOAN_HEALTH_PORTFOLIO_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "as_of_date",
        "overall_classification",
        "reasons",
        "recommended_next_action",
        "data_quality_warnings",
        "disclaimer",
    }),
    nested_specs={
        "multi_loan_overview": _MULTI_LOAN_OVERVIEW_SPEC,
        "affordability_indicator": _LOAN_HEALTH_AFFORDABILITY_SPEC,
        "loans": _LOAN_HEALTH_ITEM_SPEC,
        "loan": _LOAN_HEALTH_ITEM_SPEC,
    },
)

_REPAYMENT_PER_LOAN_EMI_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "loan_type",
        "status",
        "monthly_emi",
        "emi_source",
    }),
)

_REPAYMENT_EMI_BURDEN_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "active_loan_count",
        "closed_loan_count",
        "total_loans",
        "total_monthly_emi",
        "schedule_backed_loans",
        "active_schedule_loan_count",
        "fallback_estimated_loans",
        "fallback_emi_loan_count",
        "missing_emi_loans",
        "missing_emi_loan_count",
        "is_estimate",
    }),
    nested_specs={"per_loan_emi": _REPAYMENT_PER_LOAN_EMI_SPEC},
)

_REPAYMENT_NEXT_DUE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "repayment_ref",
        "installment_number",
        "due_date",
        "emi_amount",
        "days_until_due",
        "days_overdue",
    }),
)

_REPAYMENT_UPCOMING_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "due_7_days_count",
        "due_7_days_amount",
        "due_30_days_count",
        "due_30_days_amount",
        "due_60_days_count",
        "due_60_days_amount",
        "due_90_days_count",
        "due_90_days_amount",
        "next_due_date",
        "next_due_amount",
        "overdue_count",
        "overdue_amount",
        "max_days_overdue",
    }),
    nested_specs={
        "next_due": _REPAYMENT_NEXT_DUE_SPEC,
        "overdue_installments": _REPAYMENT_NEXT_DUE_SPEC,
    },
)

_REPAYMENT_CLUSTER_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "window_start",
        "window_end",
        "installment_count",
        "distinct_loan_count",
        "loan_refs",
        "total_amount",
    }),
)

_REPAYMENT_MONTHLY_BREAKDOWN_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "month",
        "installment_count",
        "total_amount",
        "share_of_90d_pct",
    }),
)

_REPAYMENT_CONCENTRATION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "concentration_level",
        "cluster_window_days",
        "cluster_count",
        "has_concentration_risk",
        "peak_cluster_amount",
        "peak_cluster_share_of_monthly_emi_pct",
        "peak_month",
        "peak_month_amount",
        "peak_month_installment_count",
        "largest_loan_ref",
        "largest_loan_emi_share_pct",
    }),
    nested_specs={
        "emi_clusters": _REPAYMENT_CLUSTER_ITEM_SPEC,
        "clusters": _REPAYMENT_CLUSTER_ITEM_SPEC,
        "monthly_breakdown": _REPAYMENT_MONTHLY_BREAKDOWN_SPEC,
        "monthly_totals": _REPAYMENT_MONTHLY_BREAKDOWN_SPEC,
    },
)

_REPAYMENT_OVERDUE_SUMMARY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "overdue_installment_count",
        "accumulated_overdue_amount",
        "affected_loan_refs",
        "oldest_overdue_due_date",
        "max_days_overdue",
    }),
)

_REPAYMENT_RELIABILITY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "rate_status",
        "on_time_repayment_rate_pct",
        "on_time_payment_rate_pct",
        "verified_paid_count",
        "paid_installment_count",
        "verified_timestamp_paid_count",
        "on_time_paid_count",
        "late_paid_count",
        "unverified_paid_timestamp_count",
        "currently_overdue_count",
        "overdue_installment_count",
        "current_on_time_streak",
        "verified_paid_amount_total",
        "credit_score_generated",
        "default_probability_generated",
    }),
)

_REPAYMENT_CONSISTENCY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "consistency_status",
        "consecutive_on_time_streak",
        "total_verified_paid_amount",
        "summary",
    }),
)

_REPAYMENT_PRESSURE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "pressure_level",
        "reasons",
    }),
)

_REPAYMENT_INCOME_RATIOS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "status",
        "available",
        "provided_monthly_income",
        "monthly_income",
        "total_monthly_emi",
        "emi_to_income_pct",
        "due_30d_to_income_pct",
        "overdue_to_income_pct",
        "income_inferred_from_balances",
        "band",
        "note",
    }),
)

_REPAYMENT_RECOMMENDATION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "code",
        "priority",
        "category",
        "title",
        "rationale",
        "based_on",
    }),
)

_REPAYMENT_INTELLIGENCE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "scope",
        "loan_ref",
        "as_of_date",
        "active_loan_count",
        "closed_loan_count",
        "risk_classification",
        "risk_reasons",
        "key_observations",
        "actionable_guidance",
        "data_quality_warnings",
        "verified_facts",
        "estimates",
        "estimates_applied",
        "disclaimer",
    }),
    nested_specs={
        "monthly_emi_burden": _REPAYMENT_EMI_BURDEN_SPEC,
        "income_burden_ratio": _REPAYMENT_INCOME_RATIOS_SPEC,
        "upcoming_obligations": _REPAYMENT_UPCOMING_SPEC,
        "repayment_concentration": _REPAYMENT_CONCENTRATION_SPEC,
        "overdue_summary": _REPAYMENT_OVERDUE_SUMMARY_SPEC,
        "repayment_reliability": _REPAYMENT_RELIABILITY_SPEC,
        "payment_consistency": _REPAYMENT_RELIABILITY_SPEC,
        "historical_consistency": _REPAYMENT_CONSISTENCY_SPEC,
        "financial_pressure": _REPAYMENT_PRESSURE_SPEC,
        "income_ratios": _REPAYMENT_INCOME_RATIOS_SPEC,
        "recommendations": _REPAYMENT_RECOMMENDATION_SPEC,
    },
)

# Financial Intelligence & Advisory specs
_SPENDING_SUMMARY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "total_spent",
        "total_credited",
        "net_cash_flow",
        "total_debits",
        "total_credits",
        "transaction_count",
        "period",
        "currency",
    }),
)

_MONTHLY_TX_SUMMARY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "year",
        "month",
        "scope",
        "transaction_count",
        "successful_count",
        "non_successful_count",
        "successful_credits",
        "successful_debits",
        "currency",
    }),
)

_CATEGORY_BREAKDOWN_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "category",
        "total_amount",
        "total_spent",
        "amount",
        "transaction_count",
        "percentage",
        "currency",
    }),
    self_collection_keys=frozenset({"categories", "items"}),
)

_TOP_MERCHANTS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "merchant",
        "total_spent",
        "amount",
        "transaction_count",
        "currency",
    }),
    self_collection_keys=frozenset({"merchants", "items"}),
)

_COMPARE_MONTHLY_SPENDING_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "current_month",
        "previous_month",
        "current_spending",
        "previous_spending",
        "difference",
        "percentage_change",
        "trend",
        "current_has_transactions",
        "previous_has_transactions",
        "current_transaction_count",
        "previous_transaction_count",
        "note",
        "currency",
    }),
)

_SAVINGS_RATE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "period",
        "monthly_income",
        "monthly_spending",
        "estimated_savings",
        "savings_rate",
        "has_transactions",
        "transaction_count",
        "note",
        "currency",
    }),
)

_UNUSUAL_SPENDING_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "category",
        "current_spending",
        "historical_average",
        "increase",
        "increase_percentage",
        "currency",
    }),
    self_collection_keys=frozenset({"anomalies", "items"}),
)

_BUDGET_RECOMMENDATIONS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "period",
        "has_transactions",
        "transaction_count",
        "monthly_income",
        "monthly_spending",
        "needs_spending",
        "needs_budget",
        "wants_spending",
        "wants_budget",
        "other_spending",
        "estimated_savings",
        "savings_target",
        "recommendations",
        "methodology",
        "currency",
    }),
)

_FINANCIAL_ADVISORY_REPORT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"period", "currency"}),
    nested_specs={
        "spending_comparison": _COMPARE_MONTHLY_SPENDING_SPEC,
        "savings_analysis": _SAVINGS_RATE_SPEC,
        "unusual_spending": _UNUSUAL_SPENDING_SPEC,
        "budget_analysis": _BUDGET_RECOMMENDATIONS_SPEC,
    },
)

# Scam & Transaction Risk Assessment specs
_SCAM_INDICATOR_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "code",
        "category",
        "label",
        "severity",
        "weight",
        "explanation",
        "evidence",
    }),
)

_SCAM_ASSESSMENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "assessment_id",
        "created_at",
        "source_mode",
        "risk_level",
        "risk_score",
        "evidence",
        "evidence_strength",
        "explanation",
        "warning",
        "recommended_actions",
        "detected_languages",
        "is_code_mixed",
        "persisted",
    }),
    nested_specs={"indicators": _SCAM_INDICATOR_SPEC},
)

_TX_RISK_INDICATOR_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "indicator_code",
        "severity",
        "explanation",
        "evidence",
        "score_contribution",
    }),
)

_TX_RISK_HISTORY_SUFFICIENCY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "level",
        "matching_history_count",
        "minimum_for_amount_baseline",
        "time_coverage_days",
        "frequency_baseline_ready",
        "excluded_history_count",
    }),
)

_TX_RISK_ASSESSMENT_BODY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "risk_level",
        "risk_score",
        "evidence",
        "evidence_strength",
        "explanation",
        "warning",
        "recommended_actions",
        "engine_version",
        "context_notes",
    }),
    nested_specs={
        "indicators": _TX_RISK_INDICATOR_SPEC,
        "history_sufficiency": _TX_RISK_HISTORY_SUFFICIENCY_SPEC,
    },
)

_TX_RISK_DETAIL_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "assessment_id",
        "transaction_ref",
        "created_at",
        "persisted",
    }),
    nested_specs={
        "transaction": _TRANSACTION_ROW_SPEC,
        "assessment": _TX_RISK_ASSESSMENT_BODY_SPEC,
    },
)

_TX_RISK_LIST_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "assessment_id",
        "transaction_ref",
        "risk_level",
        "risk_score",
        "evidence_strength",
        "indicator_codes",
        "explanation",
        "created_at",
    }),
)

_TX_RISK_LIST_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"next_cursor", "has_more"}),
    nested_specs={"items": _TX_RISK_LIST_ITEM_SPEC},
)

# Support Ticket specs
_SUPPORT_TICKET_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "ticket_ref",
        "category",
        "subject",
        "priority",
        "status",
        "created_at",
        "updated_at",
        "origin",
        "is_synthetic_demo",
        "language",
        "description",
    }),
)

_SUPPORT_TICKET_LIST_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"next_cursor", "has_more"}),
    nested_specs={"items": _SUPPORT_TICKET_ITEM_SPEC},
)

_SUPPORT_TICKET_EVENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "from_status",
        "to_status",
        "actor_type",
        "occurred_at",
        "reason_code",
    }),
    self_collection_keys=frozenset({"events", "items"}),
)

_SUPPORT_CLOSE_PREP_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "ticket_ref",
        "subject",
        "current_status",
        "is_synthetic_demo",
        "customer_close_eligible",
        "status",
        "summary",
    }),
)

# Security Investigation specs
_INVESTIGATION_EVIDENCE_REF_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "evidence_type",
        "assessment_id",
    }),
)

_INVESTIGATION_EVIDENCE_SUMMARY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "evidence_type",
        "assessment_id",
        "risk_level",
        "evidence_strength",
        "summary",
        "created_at",
    }),
)

_INVESTIGATION_EVENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "event_type",
        "summary",
        "occurred_at",
        "note",
        "from_status",
        "to_status",
        "evidence_type",
        "assessment_id",
    }),
)

_INVESTIGATION_DETAIL_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "investigation_ref",
        "title",
        "summary",
        "category",
        "status",
        "created_at",
        "updated_at",
        "resolved_at",
        "evidence_count",
    }),
    nested_specs={
        "evidence": _INVESTIGATION_EVIDENCE_SUMMARY_SPEC,
        "events": _INVESTIGATION_EVENT_SPEC,
    },
)

_INVESTIGATION_LIST_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"next_cursor", "has_more"}),
    nested_specs={"items": _INVESTIGATION_DETAIL_SPEC},
)

# PendingAction / Proposal specs (confirmation_id, conversation_id, original_turn_id, digests are excluded)
_PROPOSAL_PAYLOAD_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "account_ref",
        "account_type",
        "masked_account_number",
        "format",
        "start_date",
        "end_date",
        "operation",
        "reason",
    }),
    allow_masked_fields=frozenset({"account_number", "masked_account_number"}),
)

_PROPOSAL_ACTION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "action_type",
        "card_ref",
        "expected_status",
        "incident_category",
        "incident_ref",
        "replacement_ref",
        "account_ref",
        "reason",
        "is_synthetic_demo",
        "category",
        "priority",
        "subject",
        "description",
        "language",
        "amount",
        "loan_ref",
        "schedule_ref",
        "repayment_ref",
        "installment_number",
        "due_date",
        "emi_amount",
        "expected_installment_status",
        "expected_account_balance",
        "expected_account_status",
        "investigation_ref",
        "title",
        "summary",
        "status",
        "note",
        "format",
        "start_date",
        "end_date",
    }),
    allow_masked_fields=frozenset({"account_number", "masked_account_number"}),
    nested_specs={
        "evidence": _INVESTIGATION_EVIDENCE_REF_SPEC,
        "payload": _PROPOSAL_PAYLOAD_SPEC,
    },
)

_PROPOSAL_RESULT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "status",
        "message",
        "summary",
        "expires_at",
        "ticket_ref",
        "card_ref",
        "account_ref",
        "loan_ref",
        "schedule_ref",
        "repayment_ref",
        "investigation_ref",
        "replacement_ref",
        "incident_ref",
        "category",
        "priority",
        "subject",
        "description",
        "language",
        "amount",
        "is_synthetic_demo",
    }),
    nested_specs={"action": _PROPOSAL_ACTION_SPEC},
)

# Card replacement workflow specs
_CARD_REPLACEMENT_EVENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "event_type",
        "previous_state",
        "new_state",
        "actor",
        "outcome",
        "occurred_at",
    }),
)

_CARD_REPLACEMENT_VIEW_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "replacement_ref",
        "card_ref",
        "incident_ref",
        "reason",
        "status",
        "address_source",
        "address_confirmed_at",
        "version",
        "created_at",
        "updated_at",
        "is_synthetic_demo",
        "dispatch_simulated",
        "delivery_simulated",
        "status_note",
        "needs_address",
        "allowed_actions",
        "original_card_status",
    }),
    nested_specs={"events": _CARD_REPLACEMENT_EVENT_SPEC},
)

_CARD_REPLACEMENT_LIST_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"is_synthetic_demo"}),
    nested_specs={"items": _CARD_REPLACEMENT_VIEW_SPEC},
)

# Transaction Intelligence & Payment Investigation specs
_TX_INTEL_FILTERS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "start_date",
        "end_date",
        "min_amount",
        "max_amount",
        "min_exclusive",
        "max_exclusive",
        "merchant",
        "category",
        "transaction_type",
        "transaction_ref",
        "account_ref",
        "limit",
        "largest_count",
        "compare_start",
        "compare_end",
    }),
)

_TX_INTEL_SUMMARY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "total_debits",
        "total_credits",
        "net_movement",
        "successful_count",
        "matching_count",
        "excluded_status_or_reversal_count",
        "reversal_entry_count",
        "average_successful_amount",
    }),
)

_TX_INTEL_GROUP_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"group", "amount"}),
)

_TX_INTEL_MOVEMENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "opening_transaction_date",
        "closing_transaction_date",
        "total_recorded_credits",
        "total_recorded_debits",
        "net_recorded_movement",
        "contributors_truncated",
        "historical_balance_verified",
    }),
    nested_specs={"contributors": _TRANSACTION_ROW_SPEC},
)

_TX_INTEL_PERIOD_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"start_date", "end_date"}),
)

_TX_INTEL_COMPARISON_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"limitations", "debit_difference"}),
    nested_specs={
        "period": _TX_INTEL_PERIOD_SPEC,
        "summary": _TX_INTEL_SUMMARY_SPEC,
    },
)

_TRANSACTION_INTELLIGENCE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "timezone",
        "currency",
        "results_truncated",
        "limitations",
    }),
    nested_specs={
        "filters": _TX_INTEL_FILTERS_SPEC,
        "summary": _TX_INTEL_SUMMARY_SPEC,
        "category_spending": _TX_INTEL_GROUP_SPEC,
        "merchant_spending": _TX_INTEL_GROUP_SPEC,
        "daily_spending": _TX_INTEL_GROUP_SPEC,
        "weekly_spending": _TX_INTEL_GROUP_SPEC,
        "largest_transactions": _TRANSACTION_ROW_SPEC,
        "transactions": _TRANSACTION_ROW_SPEC,
        "movement": _TX_INTEL_MOVEMENT_SPEC,
        "comparison": _TX_INTEL_COMPARISON_SPEC,
    },
)

_PAYMENT_PUBLIC_ROW_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "transaction_ref",
        "transaction_type",
        "amount",
        "merchant",
        "category",
        "status",
        "transaction_date",
        "date_basis",
        "description",
        "payment_method",
        "is_synthetic",
        "synthetic_scenario",
        "synthetic_network_ref",
        "beneficiary",
        "metadata_source",
        "risk_score",
        "severity",
        "indicator_codes",
    }),
)

_PAYMENT_FRAUD_INDICATOR_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "indicator_code",
        "severity",
        "explanation",
        "evidence",
        "supporting_refs",
        "score_contribution",
    }),
)

_PAYMENT_FRAUD_ASSESSMENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "transaction_ref",
        "severity",
        "risk_score",
        "assessment_nature",
        "is_confirmed_fraud",
        "supporting_transaction_refs",
        "data_quality_limitations",
        "recommended_actions",
        "disclaimer",
        "engine_version",
    }),
    nested_specs={"indicators": _PAYMENT_FRAUD_INDICATOR_SPEC},
)

_PAYMENT_TIMELINE_ENTRY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "transaction_ref",
        "transaction_date",
        "timestamp_certainty",
        "payment_method",
        "is_synthetic",
        "synthetic_network_ref",
        "transaction_type",
        "amount",
        "merchant",
        "beneficiary",
        "status",
        "role",
    }),
)

_PAYMENT_FILTERS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "payment_method",
        "include_synthetic",
        "only_suspicious",
        "beneficiary",
        "start_date",
        "end_date",
        "limit",
    }),
)

_PAYMENT_PORTFOLIO_SUMMARY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "inspected_count",
        "flagged_count",
        "flagged_debit_total",
    }),
    nested_specs={
        "indicator_counts": ClosedObjectSpec(
            dynamic_scalar_key_pattern=re.compile(r"^[A-Z0-9_]{2,64}$"),
        ),
    },
)

_INVESTIGATE_PAYMENT_TX_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "scope",
        "observed_facts",
        "inferred_patterns",
        "unknown_information",
        "evidence_available",
        "evidence_missing",
        "recommended_actions",
        "disclosures",
    }),
    nested_specs={
        "transaction": _PAYMENT_PUBLIC_ROW_SPEC,
        "assessment": _PAYMENT_FRAUD_ASSESSMENT_SPEC,
        "related_transactions": _PAYMENT_PUBLIC_ROW_SPEC,
        "timeline": _PAYMENT_TIMELINE_ENTRY_SPEC,
    },
)

_INVESTIGATE_PAYMENT_ACTIVITY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "scope",
        "focus",
        "observed_facts",
        "inferred_patterns",
        "unknown_information",
        "recommended_actions",
        "disclosures",
    }),
    nested_specs={
        "filters": _PAYMENT_FILTERS_SPEC,
        "summary": _PAYMENT_PORTFOLIO_SUMMARY_SPEC,
        "flagged_transactions": _PAYMENT_PUBLIC_ROW_SPEC,
        "timeline": _PAYMENT_TIMELINE_ENTRY_SPEC,
    },
)

# Loan Eligibility, Simulation & Advisor specs
_ELIGIBILITY_LOAN_FACTOR_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "loan_ref",
        "status",
        "recorded_outstanding",
        "schedule_monthly_emi",
        "loan_record_monthly_emi",
        "records_consistent",
    }),
)

_ELIGIBILITY_RECORDED_FACTORS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "source",
        "total_monthly_emi",
        "loan_record_monthly_emi",
        "total_outstanding",
        "recorded_loan_outstanding",
        "overdue_amount",
        "overdue_installments",
        "on_time_paid_installments",
        "late_paid_installments",
    }),
    nested_specs={"loans": _ELIGIBILITY_LOAN_FACTOR_SPEC},
)

_ELIGIBILITY_USER_INPUTS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "monthly_income",
        "income_source",
        "income_verified",
    }),
)

_ELIGIBILITY_INDICATORS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "emi_to_stated_income_percent",
        "income_less_existing_emi",
        "interpretation",
    }),
)

_LOAN_ELIGIBILITY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "assessment_version",
        "as_of_date",
        "scope",
        "focus_loan_ref",
        "status",
        "missing_information",
        "unavailable_information",
        "assumptions",
        "disclaimer",
    }),
    nested_specs={
        "recorded_factors": _ELIGIBILITY_RECORDED_FACTORS_SPEC,
        "user_provided_inputs": _ELIGIBILITY_USER_INPUTS_SPEC,
        "affordability_indicators": _ELIGIBILITY_INDICATORS_SPEC,
    },
)

_SIMULATION_INSTALLMENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "due_date",
        "opening_principal",
        "emi_payment",
        "interest",
        "emi_principal",
        "extra_principal",
        "prepayment_principal",
        "total_payment",
        "closing_principal",
    }),
)

_SIMULATION_SCENARIO_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "name",
        "monthly_contribution",
        "unused_requested_prepayment",
        "total_interest",
        "total_repayment",
        "duration_months",
        "closure_date",
        "interest_savings",
        "months_saved",
    }),
    nested_specs={"installments": _SIMULATION_INSTALLMENT_SPEC},
)

_LOAN_SIMULATION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"loan_ref", "assumptions"}),
    nested_specs={"scenarios": _SIMULATION_SCENARIO_SPEC},
)

_LOAN_ADVICE_COVERAGE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "complete",
        "included_loans",
        "excluded_loans",
        "note",
    }),
)

_LOAN_ADVICE_TREND_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"status", "reason"}),
)

_LOAN_ADVICE_REPAYMENT_SOURCES_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"data_quality_warnings"}),
    nested_specs={
        "monthly_emi_burden": _REPAYMENT_EMI_BURDEN_SPEC,
        "repayment_concentration": _REPAYMENT_CONCENTRATION_SPEC,
        "repayment_reliability": _REPAYMENT_RELIABILITY_SPEC,
        "overdue_summary": _REPAYMENT_OVERDUE_SUMMARY_SPEC,
        "historical_consistency": _REPAYMENT_CONSISTENCY_SPEC,
        "financial_pressure": _REPAYMENT_PRESSURE_SPEC,
    },
)

_LOAN_ADVICE_SOURCES_SPEC = ClosedObjectSpec(
    nested_specs={
        "eligibility": _LOAN_ELIGIBILITY_SPEC,
        "health": _LOAN_HEALTH_ITEM_SPEC,
        "repayment": _LOAN_ADVICE_REPAYMENT_SOURCES_SPEC,
        "upcoming": _REPAYMENT_UPCOMING_SPEC,
        "coverage": _LOAN_ADVICE_COVERAGE_SPEC,
        "burden_trend": _LOAN_ADVICE_TREND_SPEC,
        "simulations": _LOAN_SIMULATION_SPEC,
    },
)

_LOAN_ADVICE_EVIDENCE_VALUE_SPEC = ClosedObjectSpec(
    allowed_fields=(
        _REPAYMENT_OVERDUE_SUMMARY_SPEC.allowed_fields
        | _REPAYMENT_RELIABILITY_SPEC.allowed_fields
        | _REPAYMENT_CLUSTER_ITEM_SPEC.allowed_fields
        | _REPAYMENT_PRESSURE_SPEC.allowed_fields
        | _ELIGIBILITY_USER_INPUTS_SPEC.allowed_fields
        | _SIMULATION_SCENARIO_SPEC.allowed_fields
    ),
    nested_specs={"installments": _SIMULATION_INSTALLMENT_SPEC},
)

_LOAN_ADVICE_EVIDENCE_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"source", "path"}),
    nested_specs={"value": _LOAN_ADVICE_EVIDENCE_VALUE_SPEC},
)

_LOAN_ADVICE_RECOMMENDATION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "code",
        "priority",
        "category",
        "explanation",
        "suggested_next_step",
        "limitations",
        "confidence",
    }),
    nested_specs={"supporting_evidence": _LOAN_ADVICE_EVIDENCE_ITEM_SPEC},
)

_LOAN_ADVICE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "advisor_version",
        "as_of_date",
        "scope",
        "overall_situation",
        "limitations",
        "disclaimer",
    }),
    nested_specs={
        "sources": _LOAN_ADVICE_SOURCES_SPEC,
        "recommendations": _LOAN_ADVICE_RECOMMENDATION_SPEC,
    },
)

# Account Opening & Onboarding Policy specs
_ONBOARDING_OVD_OPTION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "code",
        "label",
        "layer",
        "supports_address_proof",
        "notes",
    }),
)

_ONBOARDING_TAX_MODE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "code",
        "label",
        "layer",
        "requires_document",
        "notes",
    }),
)

_ONBOARDING_PRODUCT_POLICY_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "account_type",
        "display_name",
        "eligible_employment",
        "requires_employer_details",
        "requires_business_details",
        "always_requires_separate_address_proof",
        "notes",
    }),
)

_ONBOARDING_PRODUCT_POLICIES_MAP_SPEC = ClosedObjectSpec(
    nested_specs={
        "SAVINGS": _ONBOARDING_PRODUCT_POLICY_ITEM_SPEC,
        "SALARY": _ONBOARDING_PRODUCT_POLICY_ITEM_SPEC,
        "CURRENT": _ONBOARDING_PRODUCT_POLICY_ITEM_SPEC,
    },
)

_ONBOARDING_ACCOUNT_TYPE_MAP_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"SAVINGS", "SALARY", "CURRENT"}),
)

_ONBOARDING_BANK_POLICY_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "policy_version",
        "mobile_otp_mode",
        "mobile_otp_ttl_seconds",
        "mobile_otp_max_attempts",
        "photograph_mode",
        "form60_document_required",
        "salary_employer_mode",
        "salary_proof_doc_mode",
        "current_business_mode",
        "current_business_doc_mode",
        "nominee_prompt_default",
        "address_proof_max_age_days",
        "strict_consent_required",
    }),
    nested_specs={
        "min_initial_deposit": _ONBOARDING_ACCOUNT_TYPE_MAP_SPEC,
        "allow_zero_initial_deposit": _ONBOARDING_ACCOUNT_TYPE_MAP_SPEC,
    },
)

_ONBOARDING_REGULATORY_BASELINE_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "source",
        "aadhaar_mandatory",
        "supplementary_address_proof_types",
        "address_proof_max_age_days",
        "consent_declaration_required",
    }),
    nested_specs={
        "ovd_options": _ONBOARDING_OVD_OPTION_SPEC,
        "tax_declaration_modes": _ONBOARDING_TAX_MODE_SPEC,
    },
)

_ONBOARDING_POLICY_CATALOG_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"policy_version"}),
    nested_specs={
        "regulatory_baseline": _ONBOARDING_REGULATORY_BASELINE_SPEC,
        "product_policies": _ONBOARDING_PRODUCT_POLICIES_MAP_SPEC,
        "bank_demo_policy": _ONBOARDING_BANK_POLICY_SPEC,
    },
)

_ONBOARDING_REQUIREMENT_ITEM_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "requirement_key",
        "label",
        "layer",
        "applicability",
        "status",
        "verification_state",
        "blocks_submission",
        "document_type",
        "alternatives",
        "section",
        "explanation",
        "missing_fields",
        "minimum_amount_inr",
        "declared_amount_inr",
        "complete",
        "message",
    }),
)

_ONBOARDING_BLOCKER_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "requirement_key",
        "label",
        "section",
        "document_type",
        "message",
        "complete",
    }),
)

_ONBOARDING_READINESS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "required_total",
        "required_completed",
        "percent",
    }),
    nested_specs={
        "required": _ONBOARDING_REQUIREMENT_ITEM_SPEC,
        "optional": _ONBOARDING_REQUIREMENT_ITEM_SPEC,
        "recommended": _ONBOARDING_REQUIREMENT_ITEM_SPEC,
        "not_applicable": _ONBOARDING_REQUIREMENT_ITEM_SPEC,
        "awaiting_confirmation": _ONBOARDING_REQUIREMENT_ITEM_SPEC,
        "blockers": _ONBOARDING_BLOCKER_SPEC,
    },
)

_ONBOARDING_REQUIREMENTS_BLOCK_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "application_ref",
        "status",
        "account_type",
        "evaluated_account_type",
        "policy_version",
        "selected_ovd_type",
        "ovd_has_current_address",
        "tax_declaration_type",
        "blocking_requirement_keys",
        "all_mandatory_satisfied",
        "synthetic_disclaimer",
    }),
    nested_specs={
        "items": _ONBOARDING_REQUIREMENT_ITEM_SPEC,
        "readiness": _ONBOARDING_READINESS_SPEC,
        "policy_catalog": _ONBOARDING_POLICY_CATALOG_SPEC,
    },
)

_APPLICATION_DOC_LABEL_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"document_type", "label"}),
)

_APPLICATION_ACCOUNT_OPTION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "account_type",
        "label",
        "description",
        "employment_rule",
    }),
    nested_specs={
        "required_documents": _APPLICATION_DOC_LABEL_SPEC,
        "product_policy": _ONBOARDING_PRODUCT_POLICY_ITEM_SPEC,
    },
)

_REQUIRED_APPLICATION_DOCUMENTS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "account_type",
        "policy_version",
        "supplementary_address_proof_types",
        "minimum_age_years",
        "accepted_document_formats",
        "maximum_document_megabytes",
        "is_synthetic_demo",
        "synthetic_notice",
    }),
    nested_specs={
        "account_types": _APPLICATION_ACCOUNT_OPTION_SPEC,
        "required_documents": _APPLICATION_DOC_LABEL_SPEC,
        "policy_catalog": _ONBOARDING_POLICY_CATALOG_SPEC,
        "regulatory_baseline": _ONBOARDING_REGULATORY_BASELINE_SPEC,
        "product_policies": _ONBOARDING_PRODUCT_POLICIES_MAP_SPEC,
        "bank_demo_policy": _ONBOARDING_BANK_POLICY_SPEC,
        "ovd_options": _ONBOARDING_OVD_OPTION_SPEC,
        "tax_declaration_modes": _ONBOARDING_TAX_MODE_SPEC,
    },
)

_APPLICATION_DOC_ROW_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "document_type",
        "label",
        "required",
        "media_type",
        "size_bytes",
        "uploaded_at",
        "uploaded",
        "validation_status",
        "validation_code",
        "verification_status",
        "eligible_for_demo",
        "validation_message",
        "issue_date",
        "expiry_date",
    }),
)

_APPLICATION_VALIDATION_ERROR_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"code", "field", "message"}),
)

_APPLICATION_VALIDATION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "is_valid",
        "missing_fields",
        "missing_documents",
        "completed_fields",
    }),
    nested_specs={"errors": _APPLICATION_VALIDATION_ERROR_SPEC},
)

_APPLICATION_PROGRESS_STEP_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"key", "label", "complete"}),
)

_APPLICATION_PROGRESS_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"current_step", "percent"}),
    nested_specs={"steps": _APPLICATION_PROGRESS_STEP_SPEC},
)

_APPLICATION_TIMELINE_EVENT_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "event_type",
        "label",
        "summary",
        "occurred_at",
        "event_status",
        "actor_type",
        "application_status",
    }),
)

_APPLICATION_DETAIL_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "found",
        "resumed",
        "reused_documents",
        "application_ref",
        "status",
        "submission_status",
        "status_note",
        "account_type",
        "account_type_label",
        "created_at",
        "updated_at",
        "submitted_at",
        "approval_status",
        "approved_at",
        "is_cancelled",
        "cancelled_at",
        "cancelled_from_status",
        "cancellation_reason",
        "is_archived",
        "archived_at",
        "can_cancel",
        "cancellation_action",
        "cancellation_guidance",
        "is_synthetic_demo",
        "synthetic_notice",
        "detail_conflicts",
        "event_count",
        "has_events",
    }),
    nested_specs={
        "documents": _APPLICATION_DOC_ROW_SPEC,
        "optional_documents": _APPLICATION_DOC_ROW_SPEC,
        "requirements": _ONBOARDING_REQUIREMENTS_BLOCK_SPEC,
        "validation": _APPLICATION_VALIDATION_SPEC,
        "progress": _APPLICATION_PROGRESS_SPEC,
        "account": _ACCOUNT_BALANCE_SPEC,
        "events": _APPLICATION_TIMELINE_EVENT_SPEC,
    },
)

_APPLICATION_PREPARE_SUBMISSION_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({"ready", "status"}),
    nested_specs={"application": _APPLICATION_DETAIL_SPEC},
)

_APPLICATION_PREPARE_CANCEL_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "found",
        "application_ref",
        "already_cancelled",
        "status",
        "can_cancel",
        "action_type",
        "requires_reason",
        "suggested_reason",
        "requires_account_closure",
        "warning_message",
        "is_synthetic_demo",
    }),
)

_IPO_RECORD_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "company_name",
        "symbol",
        "exchange",
        "segment",
        "status",
        "open_date",
        "close_date",
        "listing_date",
        "price_band",
        "issue_price",
        "issue_size",
        "listing_price",
        "official_source_url",
        "provider_name",
        "provider_timestamp",
        "retrieved_at",
        "data_freshness",
    }),
)

_IPO_MARKET_DATA_SPEC = ClosedObjectSpec(
    allowed_fields=frozenset({
        "query_type",
        "as_of_date_ist",
        "timezone",
        "segment_filter",
        "exchange_filter",
        "company_query",
        "total_count",
        "provider_name",
        "official_source_url",
        "provider_timestamp",
        "retrieved_at",
        "data_as_of_ist",
        "data_freshness",
        "is_stale",
        "unavailable_reason",
        "disclaimer",
    }),
    nested_specs={"items": _IPO_RECORD_SPEC},
)

TOOL_OUTPUT_CONTRACTS: Mapping[str, ClosedObjectSpec] = {
    # Core banking read tools
    "get_account_balance": _ACCOUNT_BALANCE_SPEC,
    "get_ipo_market_data": _IPO_MARKET_DATA_SPEC,
    "get_recent_transactions": _TRANSACTION_ROW_SPEC,
    "search_transactions": _TRANSACTION_ROW_SPEC,
    "find_large_transactions": _TRANSACTION_ROW_SPEC,
    "get_transaction_details": _TRANSACTION_ROW_SPEC,
    "get_card_details": _CARD_DETAILS_SPEC,
    "get_loan_details": _LOAN_DETAILS_SPEC,
    "calculate_emi": _CALCULATE_EMI_SPEC,
    # Loan schedule, payments, health & intelligence
    "get_loan_repayment_schedule": _LOAN_REPAYMENT_SCHEDULE_SPEC,
    "get_loan_payment_history": _LOAN_PAYMENT_HISTORY_SPEC,
    "get_loan_health": _LOAN_HEALTH_PORTFOLIO_SPEC,
    "get_repayment_intelligence": _REPAYMENT_INTELLIGENCE_SPEC,
    "propose_pay_loan_emi": _PROPOSAL_RESULT_SPEC,
    "get_loan_advice": _LOAN_ADVICE_SPEC,
    "assess_loan_eligibility": _LOAN_ELIGIBILITY_SPEC,
    "simulate_loan": _LOAN_SIMULATION_SPEC,
    # Spending & Financial Intelligence
    "get_spending_summary": _SPENDING_SUMMARY_SPEC,
    "get_monthly_transaction_summary": _MONTHLY_TX_SUMMARY_SPEC,
    "get_category_breakdown": _CATEGORY_BREAKDOWN_SPEC,
    "get_top_merchants": _TOP_MERCHANTS_SPEC,
    "compare_monthly_spending": _COMPARE_MONTHLY_SPENDING_SPEC,
    "calculate_savings_rate": _SAVINGS_RATE_SPEC,
    "detect_unusual_spending": _UNUSUAL_SPENDING_SPEC,
    "generate_budget_recommendations": _BUDGET_RECOMMENDATIONS_SPEC,
    "generate_financial_advisory_report": _FINANCIAL_ADVISORY_REPORT_SPEC,
    # Scam & Transaction Risk Screening
    "assess_current_scam_message": _SCAM_ASSESSMENT_SPEC,
    "get_scam_assessment": _SCAM_ASSESSMENT_SPEC,
    "assess_transaction_risk": _TX_RISK_DETAIL_SPEC,
    "list_transaction_risk_assessments": _TX_RISK_LIST_SPEC,
    "get_transaction_risk_assessment": _TX_RISK_DETAIL_SPEC,
    # Transaction Intelligence & Payment Fraud Investigation
    "transaction_intelligence": _TRANSACTION_INTELLIGENCE_SPEC,
    "investigate_payment_transaction": _INVESTIGATE_PAYMENT_TX_SPEC,
    "investigate_payment_activity": _INVESTIGATE_PAYMENT_ACTIVITY_SPEC,
    # Support Tickets
    "list_support_tickets": _SUPPORT_TICKET_LIST_SPEC,
    "get_support_ticket": _SUPPORT_TICKET_ITEM_SPEC,
    "get_support_ticket_events": _SUPPORT_TICKET_EVENT_SPEC,
    "propose_support_ticket": _PROPOSAL_RESULT_SPEC,
    "create_support_ticket": _PROPOSAL_RESULT_SPEC,
    "prepare_support_ticket_close": _SUPPORT_CLOSE_PREP_SPEC,
    # Security Investigations
    "list_investigations": _INVESTIGATION_LIST_SPEC,
    "get_investigation": _INVESTIGATION_DETAIL_SPEC,
    "propose_create_investigation": _PROPOSAL_RESULT_SPEC,
    "propose_link_investigation_evidence": _PROPOSAL_RESULT_SPEC,
    "propose_investigation_note": _PROPOSAL_RESULT_SPEC,
    "propose_investigation_status": _PROPOSAL_RESULT_SPEC,
    "propose_close_investigation": _PROPOSAL_RESULT_SPEC,
    # Card & Account Operations / Replacements
    "propose_card_operation": _PROPOSAL_RESULT_SPEC,
    "propose_card_incident": _PROPOSAL_RESULT_SPEC,
    "create_card_replacement_draft": _CARD_REPLACEMENT_VIEW_SPEC,
    "get_card_replacement": _CARD_REPLACEMENT_VIEW_SPEC,
    "list_card_replacements": _CARD_REPLACEMENT_LIST_SPEC,
    "propose_card_replacement": _PROPOSAL_RESULT_SPEC,
    "propose_account_operation": _PROPOSAL_RESULT_SPEC,
    # Account Opening / Applications (11 tools)
    "start_account_application": _APPLICATION_DETAIL_SPEC,
    "get_account_application": _APPLICATION_DETAIL_SPEC,
    "update_account_application": _APPLICATION_DETAIL_SPEC,
    "validate_account_application": _APPLICATION_DETAIL_SPEC,
    "get_required_application_documents": _REQUIRED_APPLICATION_DOCUMENTS_SPEC,
    "get_application_document_status": _APPLICATION_DETAIL_SPEC,
    "prepare_account_application_submission": _APPLICATION_PREPARE_SUBMISSION_SPEC,
    "get_account_application_status": _APPLICATION_DETAIL_SPEC,
    "get_account_application_timeline": _APPLICATION_DETAIL_SPEC,
    "get_account_onboarding_requirements": _ONBOARDING_REQUIREMENTS_BLOCK_SPEC,
    "prepare_cancel_account_application": _APPLICATION_PREPARE_CANCEL_SPEC,
}


def project_tool_result(tool_name: str | None, value: Any) -> Any:
    """Project a tool result through its closed per-tool contract before model egress."""
    norm_tool = (tool_name or "").strip().casefold()
    if norm_tool in BLOCKED_TOOLS:
        return {"error": "Raw customer profile/context is unavailable to the model."}
    spec = TOOL_OUTPUT_CONTRACTS.get(norm_tool)
    if spec is None:
        return {"error": "Tool output is not permitted for model egress."}
    return _project_with_spec(value, spec)


def project(value: Any, tool_name: str | None = None) -> Any:
    """Project either a tool result (when tool_name is provided) or an untrusted structure."""
    if tool_name is not None:
        return project_tool_result(tool_name, value)
    return _project_untrusted_json_structure(value)


def project_request_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Project a sequence of provider wire messages (`system`, `user`, `assistant`, `tool`)."""
    projected_messages: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, Mapping):
            continue
        item = dict(msg)
        role = str(item.get("role") or "")
        content = item.get("content")

        if role == "tool":
            tool_name = str(item.get("name") or "")
            if isinstance(content, str):
                try:
                    parsed = json.loads(content)
                except (ValueError, TypeError):
                    parsed = None
                if parsed is not None:
                    safe_obj = project_tool_result(tool_name, parsed)
                    item["content"] = json.dumps(safe_obj, ensure_ascii=False)
                else:
                    if tool_name.strip().casefold() in BLOCKED_TOOLS or tool_name.strip().casefold() not in TOOL_OUTPUT_CONTRACTS:
                        item["content"] = json.dumps({"error": "Tool output is not permitted for model egress."}, ensure_ascii=False)
                    else:
                        item["content"] = text_projection(content)
            elif content is not None:
                safe_obj = project_tool_result(tool_name, content)
                item["content"] = json.dumps(safe_obj, ensure_ascii=False)
        elif role == "assistant":
            if isinstance(content, str):
                item["content"] = text_projection(content)
            raw_calls = item.get("tool_calls")
            if isinstance(raw_calls, (list, tuple)):
                safe_calls = []
                for tc in raw_calls:
                    if not isinstance(tc, Mapping):
                        continue
                    tc_copy = dict(tc)
                    fn = tc_copy.get("function")
                    if isinstance(fn, Mapping):
                        fn_copy = dict(fn)
                        args_raw = fn_copy.get("arguments")
                        if isinstance(args_raw, str):
                            try:
                                parsed_args = json.loads(args_raw)
                            except (ValueError, TypeError):
                                parsed_args = None
                            if parsed_args is not None:
                                fn_copy["arguments"] = json.dumps(
                                    _project_untrusted_json_structure(parsed_args),
                                    ensure_ascii=False,
                                )
                            else:
                                fn_copy["arguments"] = text_projection(args_raw)
                        tc_copy["function"] = fn_copy
                    safe_calls.append(tc_copy)
                item["tool_calls"] = safe_calls
        else:
            if isinstance(content, str):
                item["content"] = text_projection(content)

        projected_messages.append(item)
    return projected_messages
