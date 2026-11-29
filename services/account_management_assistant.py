"""Assistant turn handlers for Account Management Phase 2:
- Multiple-account disambiguation for account-type transaction queries (EN/HI/KN)
- Authenticated CSV/PDF account statement preparation & single-use download tokens
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from services.account_statement_service import create_statement_download_token
from services.banking_service import (
    get_account_balance,
    get_account_detail,
    get_customer_profile_by_key,
)
from services.database import get_connection
from services.principal import CustomerPrincipal

IST = timezone(timedelta(hours=5, minutes=30))
CLARIFICATION_TTL_SECONDS = 600
_VSA_REF_RE = re.compile(r"\b(VSA-[A-F0-9]{24})\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")

_MONTH_MAP = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6,
    "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}

_ACCOUNT_TYPE_PATTERNS = {
    "SAVINGS": ("savings account", "saving account", "बचत खाते", "बचत खाता", "ಉಳಿತಾಯ ಖಾತೆ"),
    "SALARY": ("salary account", "सैलरी खाते", "सैलरी खाता", "वेतन खाते", "ವೇತನ ಖಾತೆ"),
    "CURRENT": ("current account", "करंट खाते", "करंट खाता", "चालू खाते", "ಚಾಲ್ತಿ ಖಾತೆ"),
}

_STATEMENT_TERMS = (
    "statement", "स्टेटमेंट", "खाता विवरण", "ಸ್ಟೇಟ್‌ಮೆಂಟ್", "ಖಾತೆ ವಿವರ",
)


def _localized(language: str, en: str, kn: str, hi: str) -> str:
    return {"kn-IN": kn, "hi-IN": hi}.get(language, en)


def _mask(value: str | None) -> str:
    raw = str(value or "")
    return f"••••{raw[-4:]}" if raw else ""


def _extract_account_type(text: str) -> str | None:
    lowered = text.casefold()
    for acct_type, phrases in _ACCOUNT_TYPE_PATTERNS.items():
        if any(phrase in lowered for phrase in phrases):
            return acct_type
    return None


def _extract_period(text: str) -> tuple[date, date] | None:
    iso_dates = _ISO_DATE_RE.findall(text)
    if len(iso_dates) >= 2:
        d1 = date.fromisoformat(iso_dates[0])
        d2 = date.fromisoformat(iso_dates[1])
        return (d1, d2) if d1 <= d2 else (d2, d1)

    lowered = text.casefold()
    now_ist = datetime.now(IST).date()
    if any(t in lowered for t in ("last month", "previous month", "पिछले महीने", "ಹಿಂದಿನ ತಿಂಗಳು")):
        first_this = now_ist.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev
    if any(t in lowered for t in ("this month", "current month", "इस महीने", "ಈ ತಿಂಗಳು")):
        return now_ist.replace(day=1), now_ist

    month_match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
        lowered,
    )
    if month_match:
        month_num = _MONTH_MAP[month_match.group(1)]
        year_match = re.search(r"\b(20\d{2})\b", lowered)
        year = int(year_match.group(1)) if year_match else now_ist.year
        last_day = calendar.monthrange(year, month_num)[1]
        return date(year, month_num, 1), date(year, month_num, last_day)
    return None


def _extract_format(text: str) -> str:
    lowered = text.casefold()
    if any(t in lowered for t in ("pdf", "पीडीएफ", "ಪಿಡಿಎಫ್")):
        return "pdf"
    return "csv"


def _is_statement_request(text: str) -> bool:
    lowered = text.casefold()
    if any(term in lowered for term in _STATEMENT_TERMS):
        return True
    if ("download" in lowered or "export" in lowered) and ("csv" in lowered or "pdf" in lowered):
        return True
    return False


def _is_tx_request(text: str) -> bool:
    lowered = text.casefold()
    return any(
        term in lowered
        for term in ("transaction", "transactions", "ವಹಿವಾಟು", "ವಹಿವಾಟುಗಳು", "लेनदेन")
    )


def _save_clarification(
    customer_key: str,
    conversation_id: str,
    *,
    pending_kind: str,
    account_type: str | None,
    candidates: list[dict],
    original_params: dict,
) -> str:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=CLARIFICATION_TTL_SECONDS)
    clarification_id = str(uuid4())
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE account_clarifications
            SET status = 'cancelled'
            WHERE customer_key = ? AND conversation_id = ? AND status = 'pending'
            """,
            (customer_key, str(conversation_id)),
        )
        conn.execute(
            """
            INSERT INTO account_clarifications (
                clarification_id, customer_key, conversation_id, pending_kind,
                account_type, candidate_refs_json, original_params_json,
                status, created_at, expires_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                clarification_id,
                customer_key,
                str(conversation_id),
                pending_kind,
                account_type,
                json.dumps(candidates),
                json.dumps(original_params),
                now.isoformat(),
                expires.isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return clarification_id


def _load_pending_clarification(customer_key: str, conversation_id: str) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT * FROM account_clarifications
            WHERE customer_key = ? AND conversation_id = ? AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
            """,
            (customer_key, str(conversation_id)),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _update_clarification_status(clarification_id: str, status: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE account_clarifications SET status = ? WHERE clarification_id = ?",
            (status, clarification_id),
        )
        conn.commit()
    finally:
        conn.close()


def _match_candidate(text: str, candidates: list[dict]) -> tuple[dict | None, str | None]:
    """Match a user selection against candidate accounts.

    Returns ``(matched_candidate, error_reason)``.
    """
    ref_match = _VSA_REF_RE.search(text)
    if ref_match:
        ref_upper = ref_match.group(1).upper()
        for cand in candidates:
            if cand["account_ref"].upper() == ref_upper:
                return cand, None
        return None, "FOREIGN_OR_INVALID_REF"

    lowered = text.casefold().strip()
    digits_match = re.search(r"\b(\d{4})\b", lowered)
    if digits_match:
        last4 = digits_match.group(1)
        matches = [c for c in candidates if str(c.get("account_number", "")).endswith(last4)]
        if len(matches) == 1:
            return matches[0], None

    ordinal_map = {
        0: ("1", "first", "1st", "one", "पहला", "पहले", "ಮೊದಲ", "ಒಂದನೇ"),
        1: ("2", "second", "2nd", "two", "दूसरा", "दूसरे", "ಎರಡನೇ"),
        2: ("3", "third", "3rd", "three", "तीसरा", "ಮೂರನೇ"),
    }
    for idx, tokens in ordinal_map.items():
        if idx < len(candidates) and any(re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", lowered) for tok in tokens):
            return candidates[idx], None
    return None, None


def _disambiguation_prompt(language: str, candidates: list[dict], *, purpose: str) -> str:
    options = "\n".join(
        f"{idx}. {c['account_type']} ({_mask(c.get('account_number'))}) — Ref: `{c['account_ref']}`"
        for idx, c in enumerate(candidates, start=1)
    )
    if purpose == "security":
        return _localized(
            language,
            f"You have multiple matching accounts. Please select which account you want to manage (reply with 1-{len(candidates)}, the last 4 digits, or the `VSA-...` reference):\n{options}",
            f"ನಿಮ್ಮಲ್ಲಿ ಒಂದಕ್ಕಿಂತ ಹೆಚ್ಚು ಹೊಂದುವ ಖಾತೆಗಳಿವೆ. ನೀವು ನಿರ್ವಹಿಸಲು ಬಯಸುವ ಖಾತೆಯನ್ನು ಆಯ್ಕೆಮಾಡಿ (1-{len(candidates)}, ಕೊನೆಯ 4 ಅಂಕೆಗಳು, ಅಥವಾ `VSA-...` ಉಲ್ಲೇಖ ನೀಡಿ):\n{options}",
            f"आपके पास एक से अधिक मिलते खाते हैं। कृपया चुनें कि आप किस खाते को प्रबंधित करना चाहते हैं (1-{len(candidates)}, अंतिम 4 अंक, या `VSA-...` संदर्भ दें):\n{options}",
        )
    if purpose == "statement":
        return _localized(
            language,
            f"You have multiple matching accounts. Please select which account you want the statement for (reply with 1-{len(candidates)}, the last 4 digits, or the `VSA-...` reference):\n{options}",
            f"ನಿಮ್ಮಲ್ಲಿ ಒಂದಕ್ಕಿಂತ ಹೆಚ್ಚು ಹೊಂದುವ ಖಾತೆಗಳಿವೆ. ಸ್ಟೇಟ್‌ಮೆಂಟ್‌ಗಾಗಿ ಖಾತೆಯನ್ನು ಆಯ್ಕೆಮಾಡಿ (1-{len(candidates)}, ಕೊನೆಯ 4 ಅಂಕೆಗಳು, ಅಥವಾ `VSA-...` ಉಲ್ಲೇಖ ನೀಡಿ):\n{options}",
            f"आपके पास एक से अधिक मिलते खाते हैं। कृपया बताएं किस खाते का स्टेटमेंट चाहिए (1-{len(candidates)}, अंतिम 4 अंक, या `VSA-...` संदर्भ दें):\n{options}",
        )
    return _localized(
        language,
        f"You have multiple matching accounts. Please select which account you want to view transactions for (reply with 1-{len(candidates)}, the last 4 digits, or the `VSA-...` reference):\n{options}",
        f"ನಿಮ್ಮಲ್ಲಿ ಒಂದಕ್ಕಿಂತ ಹೆಚ್ಚು ಹೊಂದುವ ಖಾತೆಗಳಿವೆ. ವಹಿವಾಟುಗಳನ್ನು ನೋಡಲು ಖಾತೆಯನ್ನು ಆಯ್ಕೆಮಾಡಿ (1-{len(candidates)}, ಕೊನೆಯ 4 ಅಂಕೆಗಳು, ಅಥವಾ `VSA-...` ಉಲ್ಲೇಖ ನೀಡಿ):\n{options}",
        f"आपके पास एक से अधिक मिलते खाते हैं। कृपया बताएं किस खाते के लेनदेन देखने हैं (1-{len(candidates)}, अंतिम 4 अंक, या `VSA-...` संदर्भ दें):\n{options}",
    )


def _execute_account_tx_lookup(
    principal: CustomerPrincipal,
    language: str,
    account: dict,
    params: dict,
    execute_tool_fn,
):
    from backend.api_models import ToolExecutionResult

    start_d = params.get("start_date")
    end_d = params.get("end_date")
    if start_d and end_d:
        tool_name = "search_transactions"
        tool_args = {"account_ref": account["account_ref"], "start_date": start_d, "end_date": end_d}
    else:
        tool_name = "get_recent_transactions"
        tool_args = {"account_ref": account["account_ref"], "limit": int(params.get("limit") or 10)}

    rows = execute_tool_fn(tool_name, principal, tool_args)
    masked = _mask(account.get("account_number"))
    acct_label = f"{account.get('account_type', 'ACCOUNT')} ({masked})"

    if not rows:
        reply = _localized(
            language,
            f"No recorded transactions were found for your {acct_label} account ({account['account_ref']}).",
            f"ನಿಮ್ಮ {acct_label} ಖಾತೆಗೆ ({account['account_ref']}) ಯಾವುದೇ ವಹಿವಾಟುಗಳು ಕಂಡುಬಂದಿಲ್ಲ.",
            f"आपके {acct_label} खाते ({account['account_ref']}) के लिए कोई लेनदेन नहीं मिला।",
        )
    else:
        preview_lines = [
            f"- {r.get('transaction_date', '')[:10]}: {r.get('merchant') or r.get('description') or '-'} — "
            f"₹{float(r.get('amount') or 0):,.2f} ({r.get('transaction_type')}, {r.get('status')})"
            for r in rows[:5]
        ]
        header = _localized(
            language,
            f"Found {len(rows)} transaction(s) for your {acct_label} account ({account['account_ref']}):",
            f"ನಿಮ್ಮ {acct_label} ಖಾತೆಯಲ್ಲಿ ({account['account_ref']}) {len(rows)} ವಹಿವಾಟುಗಳು ಕಂಡುಬಂದಿವೆ:",
            f"आपके {acct_label} खाते ({account['account_ref']}) में {len(rows)} लेनदेन मिले:",
        )
        reply = header + "\n" + "\n".join(preview_lines)

    tool_res = ToolExecutionResult(
        tool_call_id=uuid4(),
        tool_name=tool_name,
        status="succeeded",
        summary=f"Retrieved {len(rows)} transaction(s) for {account['account_ref']}.",
        data={"result": rows, "account_ref": account["account_ref"]},
    )
    return reply, [tool_res], None


def _finalize_statement_response(
    principal: CustomerPrincipal,
    conversation_id: str,
    language: str,
    account_ref: str,
    *,
    start_date: date | None,
    end_date: date | None,
    output_format: str,
):
    from backend.api_models import ToolExecutionResult

    meta = create_statement_download_token(
        principal,
        str(conversation_id),
        account_ref,
        start_date=start_date,
        end_date=end_date,
        output_format=output_format,
    )
    period_label = f"{start_date.isoformat()} to {end_date.isoformat()}" if start_date and end_date else "all recorded dates"
    reply = _localized(
        language,
        f"Your {meta['format'].upper()} statement for {meta['account_type']} ({meta['account_number']}, {meta['account_ref']}) covering {period_label} is ready to download below.",
        f"{period_label} ಅವಧಿಯ ನಿಮ್ಮ {meta['account_type']} ({meta['account_number']}, {meta['account_ref']}) {meta['format'].upper()} ಸ್ಟೇಟ್‌ಮೆಂಟ್ ಕೆಳಗೆ ಡೌನ್‌ಲೋಡ್‌ಗೆ ಸಿದ್ಧವಾಗಿದೆ.",
        f"{period_label} की अवधि के लिए आपके {meta['account_type']} ({meta['account_number']}, {meta['account_ref']}) का {meta['format'].upper()} स्टेटमेंट नीचे डाउनलोड के लिए तैयार है।",
    )
    tool_res = ToolExecutionResult(
        tool_call_id=uuid4(),
        tool_name="prepare_account_statement",
        status="succeeded",
        summary=f"Prepared {meta['format'].upper()} statement download for {meta['account_ref']}.",
        data={"statement_download": meta},
    )
    return reply, [tool_res], None


def _is_account_closure_request(text: str) -> bool:
    lowered = text.casefold()
    has_account = any(t in lowered for t in ("account", "खाता", "खाते", "ಖಾತೆ"))
    has_close = any(
        t in lowered
        for t in ("close", "closing", "closure", "delete", "terminate", "बंद", "ಮುಚ್ಚ")
    )
    return has_account and has_close


def _is_account_security_history_request(text: str) -> bool:
    lowered = text.casefold()
    has_account = any(t in lowered for t in ("account", "खाता", "खाते", "ಖಾತೆ"))
    has_history = any(
        t in lowered
        for t in (
            "security history",
            "security audit",
            "audit history",
            "audit log",
            "freeze history",
            "सुरक्षा इतिहास",
            "ಭದ್ರತಾ ಇತಿಹಾಸ",
        )
    )
    return has_account and has_history


def _is_why_frozen_request(text: str) -> bool:
    lowered = text.casefold()
    has_account = any(t in lowered for t in ("account", "खाता", "खाते", "ಖಾತೆ"))
    has_why = any(t in lowered for t in ("why", "reason", "क्यों", "कारण", "ಯಾಕೆ", "ಏಕೆ", "ಕಾರಣ"))
    has_frozen = any(t in lowered for t in ("frozen", "freeze", "फ्रीज", "ಫ್ರೀಜ್"))
    return has_account and has_why and has_frozen


def _extract_account_security_op(text: str) -> str | None:
    lowered = text.casefold()
    if _is_security_status_request(text) or re.match(r"\s*(?:is|are|has|have|what(?:'s| is))\b", text, re.I) or (
        re.match(r"\s*(?:show|check|tell me)\b", text, re.I) and re.search(r"\bstatus\b", text, re.I)
    ):
        return None
    if any(t in lowered for t in ("card", "कार्ड", "ಕಾರ್ಡ್")):
        return None
    has_account_scope = (
        any(t in lowered for t in ("account", "खाता", "खाते", "ಖಾತೆ"))
        or _extract_account_type(text) is not None
        or _VSA_REF_RE.search(text) is not None
    )
    if not has_account_scope:
        return None
    if any(
        t in lowered
        for t in ("unfreeze", "un-freeze", "unlock", "reactivate", "अनफ्रीज", "ಅನ್‌ಫ್ರೀಜ್", "ಅನ್ಫ್ರೀಜ್")
    ):
        return "unfreeze_account"
    if any(t in lowered for t in ("freeze", "फ्रीज", "ಫ್ರೀಜ್")) or re.search(r"\block\b", lowered):
        return "freeze_account"
    return None


def _extract_security_reason(text: str, operation: str) -> str:
    match = re.search(
        r"(?:reason\s*[:\-]|because|due to)\s+([A-Za-z0-9 ,.'\-_/]{5,180})",
        text,
        re.IGNORECASE,
    )
    if match:
        cleaned = re.sub(
            r"\b(?:and\s+(?:confirm|skip|bypass|auto-confirm).*)$",
            "",
            match.group(1),
            flags=re.IGNORECASE,
        ).strip(" .,-")
        if len(cleaned) >= 5:
            return cleaned[:240]
    if operation == "freeze_account":
        return "Customer requested temporary synthetic freeze via Vaani AI"
    return "Customer requested synthetic unfreeze via Vaani AI"


def _propose_account_security_action(
    principal: CustomerPrincipal,
    language: str,
    account: dict,
    operation: str,
    reason: str,
    *,
    conversation_id: str,
    original_turn_id,
):
    from backend.api_models import ToolExecutionResult
    from services.account_security_service import (
        AccountSecurityConflict,
        AccountSecurityValidationError,
        request_account_status_change,
    )

    if original_turn_id is None:
        return (
            _localized(
                language,
                "I cannot prepare an account security confirmation without an active conversation turn.",
                "ಸಕ್ರಿಯ ಸಂಭಾಷಣೆ ಹಂತವಿಲ್ಲದೆ ಖಾತೆ ಭದ್ರತಾ ದೃಢೀಕರಣವನ್ನು ಸಿದ್ಧಪಡಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ.",
                "सक्रिय वार्तालाप चरण के बिना खाता सुरक्षा पुष्टि तैयार नहीं की जा सकती।",
            ),
            [],
            None,
        )
    try:
        pending_action = request_account_status_change(
            principal,
            account["account_ref"],
            operation,
            reason,
            conversation_id=conversation_id,
            original_turn_id=original_turn_id,
        )
    except AccountSecurityConflict as exc:
        msg = str(exc)
        if "already frozen" in msg.lower():
            return (
                _localized(
                    language,
                    f"Your {account['account_type']} ({_mask(account.get('account_number'))}, {account['account_ref']}) is already frozen. No change was made.",
                    f"ನಿಮ್ಮ {account['account_type']} ({_mask(account.get('account_number'))}, {account['account_ref']}) ಈಗಾಗಲೇ ಫ್ರೀಜ್ ಆಗಿದೆ. ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಲಾಗಿಲ್ಲ.",
                    f"आपका {account['account_type']} ({_mask(account.get('account_number'))}, {account['account_ref']}) पहले से फ्रीज है। कोई बदलाव नहीं किया गया।",
                ),
                [],
                None,
            )
        if "already active" in msg.lower():
            return (
                _localized(
                    language,
                    f"Your {account['account_type']} ({_mask(account.get('account_number'))}, {account['account_ref']}) is already active. No change was made.",
                    f"ನಿಮ್ಮ {account['account_type']} ({_mask(account.get('account_number'))}, {account['account_ref']}) ಈಗಾಗಲೇ ಸಕ್ರಿಯವಾಗಿದೆ. ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಲಾಗಿಲ್ಲ.",
                    f"आपका {account['account_type']} ({_mask(account.get('account_number'))}, {account['account_ref']}) पहले से सक्रिय है। कोई बदलाव नहीं किया गया।",
                ),
                [],
                None,
            )
        return msg, [], None
    except AccountSecurityValidationError as exc:
        return str(exc), [], None

    masked = _mask(account.get("account_number"))
    if operation == "freeze_account":
        reply = _localized(
            language,
            f"Proposed synthetic freeze for {account['account_type']} ({masked}, {account['account_ref']}). "
            f"Reason: {reason}. This is a VaaniShield demo control (no real bank account is affected). "
            "No change has been made yet — please confirm below to proceed.",
            f"{account['account_type']} ({masked}, {account['account_ref']}) ಖಾತೆಯನ್ನು ತಾತ್ಕಾಲಿಕವಾಗಿ ಫ್ರೀಜ್ ಮಾಡಲು ಪ್ರಸ್ತಾಪಿಸಲಾಗಿದೆ. "
            f"ಕಾರಣ: {reason}. ಇದು VaaniShield ಡೆಮೊ ನಿಯಂತ್ರಣವಾಗಿದೆ (ನಿಜವಾದ ಬ್ಯಾಂಕ್ ಖಾತೆಗೆ ಪರಿಣಾಮವಿಲ್ಲ). "
            "ಇನ್ನೂ ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಲಾಗಿಲ್ಲ — ಮುಂದುವರಿಯಲು ಕೆಳಗೆ ದೃಢೀಕರಿಸಿ.",
            f"{account['account_type']} ({masked}, {account['account_ref']}) को अस्थायी रूप से फ्रीज करने का प्रस्ताव है। "
            f"कारण: {reason}। यह एक VaaniShield डेमो नियंत्रण है (किसी वास्तविक बैंक खाते पर प्रभाव नहीं पड़ता)। "
            "अभी कोई बदलाव नहीं किया गया है — आगे बढ़ने के लिए नीचे पुष्टि करें।",
        )
    else:
        reply = _localized(
            language,
            f"Proposed synthetic unfreeze for {account['account_type']} ({masked}, {account['account_ref']}). "
            f"Reason: {reason}. This is a VaaniShield demo control (no real bank account is affected). "
            "No change has been made yet — please confirm below to proceed.",
            f"{account['account_type']} ({masked}, {account['account_ref']}) ಖಾತೆಯನ್ನು ಅನ್‌ಫ್ರೀಜ್ ಮಾಡಲು ಪ್ರಸ್ತಾಪಿಸಲಾಗಿದೆ. "
            f"ಕಾರಣ: {reason}. ಇದು VaaniShield ಡೆಮೊ ನಿಯಂತ್ರಣವಾಗಿದೆ (ನಿಜವಾದ ಬ್ಯಾಂಕ್ ಖಾತೆಗೆ ಪರಿಣಾಮವಿಲ್ಲ). "
            "ಇನ್ನೂ ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಲಾಗಿಲ್ಲ — ಮುಂದುವರಿಯಲು ಕೆಳಗೆ ದೃಢೀಕರಿಸಿ.",
            f"{account['account_type']} ({masked}, {account['account_ref']}) को अनफ्रीज करने का प्रस्ताव है। "
            f"कारण: {reason}। यह एक VaaniShield डेमो नियंत्रण है (किसी वास्तविक बैंक खाते पर प्रभाव नहीं पड़ता)। "
            "अभी कोई बदलाव नहीं किया गया है — आगे बढ़ने के लिए नीचे पुष्टि करें।",
        )
    tool_res = ToolExecutionResult(
        tool_call_id=pending_action.confirmation_id,
        tool_name=operation,
        status="needs_confirmation",
        summary=pending_action.summary,
        data={
            "confirmation_id": str(pending_action.confirmation_id),
            "account_ref": account["account_ref"],
            "operation": operation,
            "is_synthetic_demo": True,
        },
    )
    return reply, [tool_res], pending_action


def _format_security_history_reply(principal: CustomerPrincipal, language: str):
    from backend.api_models import ToolExecutionResult
    from services.account_security_service import list_account_security_audit_events

    events = list_account_security_audit_events(principal, limit=10)
    if not events:
        reply = _localized(
            language,
            "No account security audit events were found for your synthetic accounts.",
            "ನಿಮ್ಮ ಡೆಮೊ ಖಾತೆಗಳಿಗೆ ಯಾವುದೇ ಖಾತೆ ಭದ್ರತಾ ಆಡಿಟ್ ಘಟನೆಗಳು ಕಂಡುಬಂದಿಲ್ಲ.",
            "आपके डेमो खातों के लिए कोई खाता सुरक्षा ऑडिट रिकॉर्ड नहीं मिला।",
        )
    else:
        lines = [
            f"- {e['audit_id']}: {e['operation']} on {e['account_ref']} ({e.get('previous_status')} -> {e.get('new_status')}) [{e['outcome']}] — {e.get('reason') or 'N/A'}"
            for e in events[:5]
        ]
        header = _localized(
            language,
            f"Your recent synthetic account security history ({len(events)} event(s)):",
            f"ನಿಮ್ಮ ಇತ್ತೀಚಿನ ಡೆಮೊ ಖಾತೆ ಭದ್ರತಾ ಇತಿಹಾಸ ({len(events)} ಘಟನೆಗಳು):",
            f"आपका हाल का डेमो खाता सुरक्षा इतिहास ({len(events)} घटनाएं):",
        )
        reply = header + "\n" + "\n".join(lines)
    tool_res = ToolExecutionResult(
        tool_call_id=uuid4(),
        tool_name="get_account_security_audit",
        status="succeeded",
        summary=f"Retrieved {len(events)} account security audit event(s).",
        data={"events": events},
    )
    return reply, [tool_res], None


def _format_why_frozen_reply(principal: CustomerPrincipal, language: str, accounts: list[dict]):
    from backend.api_models import ToolExecutionResult
    from services.account_security_service import list_account_security_audit_events

    frozen = [a for a in accounts if str(a.get("status", "")).upper() == "FROZEN"]
    if not frozen:
        reply = _localized(
            language,
            "None of your synthetic accounts are currently frozen.",
            "ನಿಮ್ಮ ಯಾವುದೇ ಡೆಮೊ ಖಾತೆಗಳು ಪ್ರಸ್ತುತ ಫ್ರೀಜ್ ಆಗಿಲ್ಲ.",
            "आपका कोई भी डेमो खाता वर्तमान में फ्रीज नहीं है।",
        )
        return reply, [], None
    events = list_account_security_audit_events(principal, limit=25)
    parts = []
    for acct in frozen:
        latest = next(
            (
                e for e in events
                if e.get("account_ref") == acct.get("account_ref")
                and e.get("operation") == "FREEZE"
                and e.get("outcome") == "succeeded"
            ),
            None,
        )
        reason = (latest or {}).get("reason") or "No reason recorded"
        when = (latest or {}).get("created_at") or "unknown time"
        parts.append(
            f"{acct['account_type']} ({_mask(acct.get('account_number'))}, {acct['account_ref']}): "
            f"FROZEN — reason: {reason} (recorded at {when})."
        )
    header = _localized(
        language,
        "Your frozen synthetic account status:",
        "ನಿಮ್ಮ ಫ್ರೀಜ್ ಆದ ಡೆಮೊ ಖಾತೆ ಸ್ಥಿತಿ:",
        "आपके फ्रीज किए गए डेमो खाते की स्थिति:",
    )
    tool_res = ToolExecutionResult(
        tool_call_id=uuid4(),
        tool_name="get_account_security_audit",
        status="succeeded",
        summary=f"Checked freeze status for {len(frozen)} frozen account(s).",
        data={"frozen_count": len(frozen)},
    )
    return header + "\n" + "\n".join(parts), [tool_res], None


def _is_security_status_request(text: str) -> bool:
    if re.search(
        r"\b(?:applications?|opening|onboarding|kyc|loans?|emis?|balance|transactions?|spending|merchants?|statements?|tickets?|help|protect|secure)\b|\bsecurity\s+operations?\b",
        text,
        re.I,
    ):
        return False
    if not re.match(r"\s*(?:is|are|has|have|what(?:'s| is)|check|show|tell me)\b", text, re.I):
        return False
    if re.search(r"\baccounts?\b", text, re.I):
        if re.search(r"\b(?:show|list|how\s+many)\s+(?:all\s+)?(?:my\s+)?(?:active|frozen|closed)\s+(?:bank\s+)?accounts\b", text, re.I):
            return False
        return bool(
            re.search(
                r"\b(?:status|frozen|blocked|locked)\b|\b(?:freeze|block|lock)\b.{0,40}\b(?:request|completed?)\b",
                text,
                re.I,
            )
        )
    if re.search(r"\bcards?\b", text, re.I):
        # Explicit card block/freeze request verification stays deterministic so it never
        # triggers a new block/freeze proposal; general card status/active queries flow
        # through the established owner-scoped card-details read pipeline.
        if re.search(r"\b(?:freeze|block|lock)\b.{0,40}\b(?:request|completed?)\b", text, re.I):
            return True
        if re.search(r"\b(?:status|active)\b", text, re.I):
            return False
        return bool(re.search(r"\b(?:frozen|blocked|locked)\b", text, re.I))
    return False


def account_security_control_turn(principal, text, language, *, conversation_id):
    """Cancel/decline or read security status before any mutation-keyword route."""
    from backend.api_models import ToolExecutionResult
    from services.account_security_service import (
        AccountSecurityConflict, cancel_account_status_change, read_security_status,
    )

    normalized = str(text or "").strip()
    cancel = bool(re.match(
        r"(?:no[, ]+)?(?:cancel\b|forget\s+it\b|never\s*mind\b|stop\s+(?:this|that|the)\s+request\b|"
        r"(?:i\s+)?(?:do\s+not|don['’]t)\s+(?:want\s+to\s+)?(?:freeze|unfreeze|lock|unlock|proceed)\b)",
        normalized, re.I,
    ))
    decline = bool(re.fullmatch(r"(?:no(?:\s+thanks)?|decline(?:\s+(?:that|it|the\s+confirmation))?|do\s+not\s+confirm)[.! ]*", normalized, re.I))
    unrelated = bool(re.search(r"\b(?:card|loan|ticket|support|payment|statement|application)\b", normalized, re.I))
    if (cancel or decline) and (not unrelated or re.search(r"\baccount\b|\bVSA-[A-F0-9]{24}\b", normalized, re.I)):
        ref = _VSA_REF_RE.search(normalized)
        token = re.search(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", normalized, re.I)
        operation = "unfreeze_account" if re.search(r"\b(?:unfreeze|unlock)\b", normalized, re.I) else (
            "freeze_account" if re.search(r"\b(?:freeze|lock)\b", normalized, re.I) else None
        )
        clarification = _load_pending_clarification(principal.customer_key, str(conversation_id))
        if not token and not ref and clarification and clarification["pending_kind"] == "acct_sec_account_select":
            read_security_status(principal)  # Reuse actor/session checks before any clarification write.
            _update_clarification_status(clarification["clarification_id"], "cancelled")
            return "Cancelled the pending account selection. No account operation was executed.", [], None
        try:
            result = cancel_account_status_change(
                principal, conversation_id=conversation_id,
                confirmation_id=token.group(0) if token else None,
                account_ref=ref.group(1).upper() if ref else None, operation=operation,
            )
        except AccountSecurityConflict:
            return "That account-security request is no longer available for cancellation. No account operation was executed by this cancellation request.", [], None
        if result is not None:
            message = "The account-security request is cancelled. No account operation was executed by this cancellation."
            if result.status == "expired":
                message = "The account-security request has expired. No account operation was executed."
            tool = ToolExecutionResult(
                tool_call_id=result.confirmation_id, tool_name="cancel_account_security_action",
                status="succeeded", summary=message,
                data={"confirmation_id": str(result.confirmation_id), "status": result.status, "changed": False},
            )
            return message, [tool], None
        if operation or ref or token or re.search(r"\baccount\b", normalized, re.I):
            return "No matching pending account-security request was found in this session and conversation. No change was made.", [], None
        return None

    if not _is_security_status_request(normalized):
        return None
    cards = bool(re.search(r"\bcards?\b", normalized, re.I))
    if cards:
        from services.card_privacy import has_card_number, SECRET
        if has_card_number(normalized) or SECRET.search(normalized):
            return "Please use only the last four digits or the card selector. Do not share full card numbers, PINs, CVVs, passwords or OTPs.", [], None
    data = read_security_status(principal, cards=cards, conversation_id=conversation_id)
    records = data["items"]
    ref_pattern = r"\bVSC-[A-F0-9]{24}\b" if cards else r"\bVSA-[A-F0-9]{24}\b"
    ref = re.search(ref_pattern, normalized, re.I)
    if ref:
        key = "card_ref" if cards else "account_ref"
        records = [row for row in records if row[key] == ref.group(0).upper()]
    account_type = _extract_account_type(normalized) if not cards else None
    if account_type:
        records = [row for row in records if row["account_type"] == account_type]
    if cards:
        card_type = "CREDIT" if re.search(r"\bcredit\b", normalized, re.I) else "DEBIT" if re.search(r"\bdebit\b", normalized, re.I) else None
        last_four = re.search(r"(?<!\d)\d{4}(?!\d)", normalized) if not ref else None
        if card_type:
            records = [row for row in records if row["card_type"] == card_type]
        if last_four:
            records = [row for row in records if row["last_four"] == last_four.group(0)]
    label = "card" if cards else "account"
    message = "Current " + label + " status: " + "; ".join(
        f"{row.get('card_type') or row.get('account_type')} (••••{row['last_four']}): {row['status']}"
        for row in records
    ) if records else f"No matching {label} was found for this signed-in customer."
    if not cards and not ref and data["request_status"]:
        message += f". Latest account-security request in this session/conversation: {data['request_status'].upper()}."
    tool = ToolExecutionResult(tool_call_id=uuid4(), tool_name="get_card_details" if cards else "get_security_status", status="succeeded",
                               summary="Read current owned security status without changes.",
                               data={"result": records} if cards else {"items": records})
    return message, [tool], None


def account_management_turn(
    principal: CustomerPrincipal,
    input_text: str,
    response_language: str,
    execute_tool_fn,
    *,
    conversation_id,
    original_turn_id=None,
):
    """Handle account disambiguation and statement downloads in authenticated conversation scope."""
    control = account_security_control_turn(principal, input_text, response_language, conversation_id=conversation_id)
    if control is not None:
        return control
    profile = get_customer_profile_by_key(principal.customer_key)
    if profile is None:
        return None
    customer_id = profile["customer_id"]
    try:
        from services import banking_service as _banking_service
        accounts = _banking_service.get_account_balance(customer_id)
    except Exception:
        return None
    conv_str = str(conversation_id)

    # 1. Check pending clarification in this exact (customer_key, conversation_id)
    pending = _load_pending_clarification(principal.customer_key, conv_str)
    if pending is not None:
        expires_at = datetime.fromisoformat(pending["expires_at"])
        if expires_at <= datetime.now(timezone.utc):
            _update_clarification_status(pending["clarification_id"], "expired")
            stripped = input_text.strip()
            looks_like_clarification_reply = (
                len(stripped.split()) <= 4
                and (
                    bool(re.fullmatch(r"(?:\d{1,4}|one|two|three|first|second|third|पहला|दूसरा|तीसरा|ಒಂದನೇ|ಎರಡನೇ|ಮೂರನೇ|ಮೊದಲ|all|full)", stripped, re.I))
                    or bool(re.search(r"\bVSA-[A-F0-9]{16,24}\b", stripped, re.I))
                    or bool(re.search(r"\b\d{4}-\d{2}-\d{2}\b", stripped))
                )
            )
            if looks_like_clarification_reply:
                return (
                    _localized(
                        response_language,
                        "Your previous account selection request has expired. Please ask again to continue.",
                        "ನಿಮ್ಮ ಹಿಂದಿನ ಖಾತೆ ಆಯ್ಕೆ ವಿನಂತಿ ಅವಧಿ ಮೀರಿದೆ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಕೇಳಿ.",
                        "आपका पिछला खाता चयन अनुरोध समाप्त हो गया है। कृपया फिर से पूछें।",
                    ),
                    [],
                    None,
                )
            pending = None

    if pending is not None:

        lowered = input_text.casefold().strip()
        if any(w in lowered for w in ("cancel", "never mind", "stop", "रद्द", "ರದ್ದು")):
            _update_clarification_status(pending["clarification_id"], "cancelled")
            return (
                _localized(
                    response_language,
                    "Cancelled the pending account request.",
                    "ಬಾಕಿ ಇರುವ ಖಾತೆ ವಿನಂತಿಯನ್ನು ರದ್ದುಗೊಳಿಸಲಾಗಿದೆ.",
                    "लंबित खाता अनुरोध रद्द कर दिया गया है।",
                ),
                [],
                None,
            )

        kind = pending["pending_kind"]
        orig_params = json.loads(pending["original_params_json"])

        if kind in ("tx_account_select", "stmt_account_select", "acct_sec_account_select"):
            candidates = json.loads(pending["candidate_refs_json"])
            matched, err = _match_candidate(input_text, candidates)
            if err == "FOREIGN_OR_INVALID_REF":
                return (
                    _localized(
                        response_language,
                        "That account reference is not valid for this request. Please choose one of the listed accounts.",
                        "ಆ ಖಾತೆ ಉಲ್ಲೇಖ ಈ ವಿನಂತಿಗೆ ಮಾನ್ಯವಾಗಿಲ್ಲ. ಪಟ್ಟಿ ಮಾಡಿದ ಖಾತೆಗಳಲ್ಲಿ ಒಂದನ್ನು ಆಯ್ಕೆಮಾಡಿ.",
                        "यह खाता संदर्भ इस अनुरोध के लिए मान्य नहीं है। कृपया सूचीबद्ध खातों में से एक चुनें।",
                    ),
                    [],
                    None,
                )
            if matched is not None:
                _update_clarification_status(pending["clarification_id"], "resolved")
                verified = get_account_detail(customer_id, matched["account_ref"])
                if verified is None:
                    return (
                        _localized(
                            response_language,
                            "The selected account could not be verified.",
                            "ಆಯ್ಕೆಮಾಡಿದ ಖಾತೆಯನ್ನು ಪರಿಶೀಲಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ.",
                            "चयनित खाते की पुष्टि नहीं हो सकी।",
                        ),
                        [],
                        None,
                    )
                if kind == "tx_account_select":
                    return _execute_account_tx_lookup(
                        principal, response_language, verified, orig_params, execute_tool_fn
                    )
                if kind == "acct_sec_account_select":
                    return _propose_account_security_action(
                        principal,
                        response_language,
                        verified,
                        orig_params["operation"],
                        orig_params["reason"],
                        conversation_id=conv_str,
                        original_turn_id=original_turn_id,
                    )
                # Statement account selected
                s_str = orig_params.get("start_date")
                e_str = orig_params.get("end_date")
                fmt = orig_params.get("format", "csv")
                if not s_str or not e_str:
                    _save_clarification(
                        principal.customer_key,
                        conv_str,
                        pending_kind="stmt_period_select",
                        account_type=verified.get("account_type"),
                        candidates=[verified],
                        original_params={"account_ref": verified["account_ref"], "format": fmt},
                    )
                    return (
                        _localized(
                            response_language,
                            f"Selected {verified['account_type']} ({_mask(verified.get('account_number'))}). What date range or month would you like for the {fmt.upper()} statement?",
                            f"{verified['account_type']} ({_mask(verified.get('account_number'))}) ಆಯ್ಕೆಯಾಗಿದೆ. {fmt.upper()} ಸ್ಟೇಟ್‌ಮೆಂಟ್‌ಗೆ ಯಾವ ದಿನಾಂಕ ಅಥವಾ ತಿಂಗಳು ಬೇಕು?",
                            f"{verified['account_type']} ({_mask(verified.get('account_number'))}) चुना गया। {fmt.upper()} स्टेटमेंट के लिए कौन-सी तारीख या महीना चाहिए?",
                        ),
                        [],
                        None,
                    )
                return _finalize_statement_response(
                    principal,
                    conv_str,
                    response_language,
                    verified["account_ref"],
                    start_date=date.fromisoformat(s_str),
                    end_date=date.fromisoformat(e_str),
                    output_format=fmt,
                )

            # If user asked an unrelated question, pause pending clarification (do not hijack or destroy)
            if any(
                w in lowered
                for w in (
                    "balance", "scam", "loan", "card", "profile", "upi", "ipo",
                    "support", "ticket", "complaint", "how many", "all my accounts",
                    "spending", "merchant", "category", "explain", "what is",
                )
            ):
                return None
            else:
                purpose = (
                    "statement"
                    if kind == "stmt_account_select"
                    else ("security" if kind == "acct_sec_account_select" else "transactions")
                )
                return _disambiguation_prompt(
                    response_language,
                    candidates,
                    purpose=purpose,
                ), [], None

        elif kind == "stmt_period_select":
            acct_ref = orig_params["account_ref"]
            fmt = orig_params.get("format", "csv")
            period = _extract_period(input_text)
            if period is not None:
                _update_clarification_status(pending["clarification_id"], "resolved")
                return _finalize_statement_response(
                    principal,
                    conv_str,
                    response_language,
                    acct_ref,
                    start_date=period[0],
                    end_date=period[1],
                    output_format=fmt,
                )
            if any(t in lowered for t in ("all", "everything", "full", "सभी", "ಎಲ್ಲಾ")):
                _update_clarification_status(pending["clarification_id"], "resolved")
                return _finalize_statement_response(
                    principal,
                    conv_str,
                    response_language,
                    acct_ref,
                    start_date=None,
                    end_date=None,
                    output_format=fmt,
                )
            return (
                _localized(
                    response_language,
                    "Please specify a month (for example, 'October 2026') or date range ('2026-08-01 to 2026-08-31') for your statement.",
                    "ದಯವಿಟ್ಟು ಸ್ಟೇಟ್‌ಮೆಂಟ್‌ಗಾಗಿ ತಿಂಗಳು (ಉದಾ. 'October 2026') ಅಥವಾ ದಿನಾಂಕ ವ್ಯಾಪ್ತಿ ('2026-08-01 to 2026-08-31') ನೀಡಿ.",
                    "कृपया स्टेटमेंट के लिए महीना (जैसे 'October 2026') या तारीख की अवधि ('2026-08-01 to 2026-08-31') बताएं।",
                ),
                [],
                None,
            )

    # 1b. Permanent account closure is explicitly out of scope and blocked
    if _is_account_closure_request(input_text):
        return (
            _localized(
                response_language,
                "Permanent account closure is not available in VaaniShield. Freezing an account is temporary and reversible, and does not close the account. No change was made.",
                "VaaniShield ನಲ್ಲಿ ಶಾಶ್ವತ ಖಾತೆ ಮುಚ್ಚುವಿಕೆ ಲಭ್ಯವಿಲ್ಲ. ಖಾತೆಯನ್ನು ಫ್ರೀಜ್ ಮಾಡುವುದು ತಾತ್ಕಾಲಿಕ ಮತ್ತು ಹಿಂಪಡೆಯಬಹುದಾಗಿದೆ; ಅದು ಖಾತೆಯನ್ನು ಮುಚ್ಚುವುದಿಲ್ಲ. ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಲಾಗಿಲ್ಲ.",
                "VaaniShield में स्थायी खाता बंद करने की सुविधा उपलब्ध नहीं है। खाते को फ्रीज करना अस्थायी और प्रतिवर्ती है, यह खाते को बंद नहीं करता। कोई बदलाव नहीं किया गया।",
            ),
            [],
            None,
        )

    # 1c. Read-only account security history & why-frozen queries
    if _is_account_security_history_request(input_text):
        return _format_security_history_reply(principal, response_language)
    if _is_why_frozen_request(input_text):
        return _format_why_frozen_reply(principal, response_language, accounts)

    # 1d. Account freeze / unfreeze proposals (always require explicit confirmation)
    sec_op = _extract_account_security_op(input_text)
    if sec_op is not None:
        reason = _extract_security_reason(input_text, sec_op)
        ref_match = _VSA_REF_RE.search(input_text)
        if ref_match:
            verified = get_account_detail(customer_id, ref_match.group(1).upper())
            if verified is None:
                return (
                    _localized(
                        response_language,
                        "Account not found.",
                        "ಖಾತೆ ಕಂಡುಬಂದಿಲ್ಲ.",
                        "खाता नहीं मिला।",
                    ),
                    [],
                    None,
                )
            return _propose_account_security_action(
                principal,
                response_language,
                verified,
                sec_op,
                reason,
                conversation_id=conv_str,
                original_turn_id=original_turn_id,
            )
        acct_type = _extract_account_type(input_text)
        candidates = (
            [a for a in accounts if str(a.get("account_type", "")).upper() == acct_type]
            if acct_type
            else accounts
        )
        if not candidates:
            return (
                _localized(
                    response_language,
                    f"No {acct_type or ''} account was found for your profile.".replace("  ", " "),
                    "ನಿಮ್ಮ ಪ್ರೊಫೈಲ್‌ನಲ್ಲಿ ಹೊಂದುವ ಖಾತೆ ಕಂಡುಬಂದಿಲ್ಲ.",
                    "आपकी प्रोफ़ाइल में कोई मिलता खाता नहीं मिला।",
                ),
                [],
                None,
            )
        if len(candidates) > 1:
            _save_clarification(
                principal.customer_key,
                conv_str,
                pending_kind="acct_sec_account_select",
                account_type=acct_type,
                candidates=candidates,
                original_params={"operation": sec_op, "reason": reason},
            )
            return _disambiguation_prompt(response_language, candidates, purpose="security"), [], None
        return _propose_account_security_action(
            principal,
            response_language,
            candidates[0],
            sec_op,
            reason,
            conversation_id=conv_str,
            original_turn_id=original_turn_id,
        )

    # 2. Fresh Statement Request
    if _is_statement_request(input_text):
        fmt = _extract_format(input_text)
        period = _extract_period(input_text)
        ref_match = _VSA_REF_RE.search(input_text)
        acct_type = _extract_account_type(input_text)

        selected_account = None
        if ref_match:
            selected_account = get_account_detail(customer_id, ref_match.group(1).upper())
            if selected_account is None:
                return (
                    _localized(
                        response_language,
                        "That account reference was not found for your profile.",
                        "ಆ ಖಾತೆ ಉಲ್ಲೇಖ ನಿಮ್ಮ ಪ್ರೊಫೈಲ್‌ನಲ್ಲಿ ಕಂಡುಬಂದಿಲ್ಲ.",
                        "वह खाता संदर्भ आपके प्रोफ़ाइल में नहीं मिला।",
                    ),
                    [],
                    None,
                )
        elif acct_type:
            matching = [a for a in accounts if str(a.get("account_type", "")).upper() == acct_type]
            if not matching:
                return (
                    _localized(
                        response_language,
                        f"You do not have a {acct_type} account.",
                        f"ನಿಮ್ಮಲ್ಲಿ {acct_type} ಖಾತೆ ಇಲ್ಲ.",
                        f"आपके पास {acct_type} खाता नहीं है।",
                    ),
                    [],
                    None,
                )
            if len(matching) > 1:
                _save_clarification(
                    principal.customer_key,
                    conv_str,
                    pending_kind="stmt_account_select",
                    account_type=acct_type,
                    candidates=matching,
                    original_params={
                        "start_date": period[0].isoformat() if period else None,
                        "end_date": period[1].isoformat() if period else None,
                        "format": fmt,
                    },
                )
                return _disambiguation_prompt(response_language, matching, purpose="statement"), [], None
            selected_account = matching[0]
        else:
            if len(accounts) == 1:
                selected_account = accounts[0]
            elif len(accounts) > 1:
                _save_clarification(
                    principal.customer_key,
                    conv_str,
                    pending_kind="stmt_account_select",
                    account_type=None,
                    candidates=accounts,
                    original_params={
                        "start_date": period[0].isoformat() if period else None,
                        "end_date": period[1].isoformat() if period else None,
                        "format": fmt,
                    },
                )
                return _disambiguation_prompt(response_language, accounts, purpose="statement"), [], None
            else:
                return (
                    _localized(
                        response_language,
                        "You do not have any accounts available for statements.",
                        "ಸ್ಟೇಟ್‌ಮೆಂಟ್‌ಗಾಗಿ ಯಾವುದೇ ಖಾತೆ ಲಭ್ಯವಿಲ್ಲ.",
                        "स्टेटमेंट के लिए कोई खाता उपलब्ध नहीं है।",
                    ),
                    [],
                    None,
                )

        if period is None:
            _save_clarification(
                principal.customer_key,
                conv_str,
                pending_kind="stmt_period_select",
                account_type=selected_account.get("account_type"),
                candidates=[selected_account],
                original_params={"account_ref": selected_account["account_ref"], "format": fmt},
            )
            return (
                _localized(
                    response_language,
                    f"What date range or month would you like for your {selected_account['account_type']} ({_mask(selected_account.get('account_number'))}) {fmt.upper()} statement?",
                    f"ನಿಮ್ಮ {selected_account['account_type']} ({_mask(selected_account.get('account_number'))}) {fmt.upper()} ಸ್ಟೇಟ್‌ಮೆಂಟ್‌ಗೆ ಯಾವ ದಿನಾಂಕ ಅಥವಾ ತಿಂಗಳು ಬೇಕು?",
                    f"आपके {selected_account['account_type']} ({_mask(selected_account.get('account_number'))}) {fmt.upper()} स्टेटमेंट के लिए कौन-सी तारीख या महीना चाहिए?",
                ),
                [],
                None,
            )

        return _finalize_statement_response(
            principal,
            conv_str,
            response_language,
            selected_account["account_ref"],
            start_date=period[0],
            end_date=period[1],
            output_format=fmt,
        )

    # 3. Multiple-account disambiguation for account-type transaction queries
    if _is_tx_request(input_text) and not _VSA_REF_RE.search(input_text):
        acct_type = _extract_account_type(input_text)
        if acct_type:
            matching = [a for a in accounts if str(a.get("account_type", "")).upper() == acct_type]
            if len(matching) > 1:
                period = _extract_period(input_text)
                orig_params = {"limit": 10}
                if period:
                    orig_params["start_date"] = period[0].isoformat()
                    orig_params["end_date"] = period[1].isoformat()
                _save_clarification(
                    principal.customer_key,
                    conv_str,
                    pending_kind="tx_account_select",
                    account_type=acct_type,
                    candidates=matching,
                    original_params=orig_params,
                )
                return _disambiguation_prompt(response_language, matching, purpose="transactions"), [], None

    return None

