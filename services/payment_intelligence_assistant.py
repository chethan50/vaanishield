"""Deterministic Vaani AI handler for multichannel payment fraud intelligence & investigation."""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any
from uuid import uuid4

from backend.api_models import ToolExecutionResult
from services.payment_fraud_engine import IST
from services.payment_investigation_service import (
    InvalidPaymentInvestigationRequest,
    PaymentTransactionNotFound,
)

_TX_REF_RE = re.compile(r"\b(TR-[A-F0-9]{48})\b", re.I)

_EXCLUDED_RE = re.compile(
    r"\b(?:scam|phishing|sms|call|otp|loan|emi|card|freeze|block|support|ticket|complaint|account opening|kyc|"
    r"failed|deducted|debited|refund|category|breakdown|spending|account\s+balance|my\s+balance)\b|"
    r"ವಿಫಲ|ಕಡಿತ|विफल|कट",
    re.I,
)

_INVESTIGATION_TRIGGER_RE = re.compile(
    r"(?:"
    r"\b(?:upi|imps|neft)\b.*\b(?:inspect|investigat|suspicious|unusual|fraud|risk|high[- ]risk|anomal)\b"
    r"|\b(?:inspect|investigat|suspicious|unusual|fraud|anomal)\b.*\b(?:upi|imps|neft)\b"
    r"|\b(?:duplicate|charged twice|paid twice)\b"
    r"|\b(?:within\s+(?:\w+\s+)?minute|rapid\s+transfer|transfers\s+made\s+within|velocity)\b"
    r"|\bbeneficiary\b.*\b(?:history|transaction|payment|investigat|suspicious|repeated)\b"
    r"|\b(?:investigat|inspect)\b.*\bbeneficiary\b"
    r"|\bsuspicious\s+payment\s+activity\b"
    r"|\b(?:explain\s+why|why\s+did).*\b(?:high[- ]risk|risk\s+score)\b"
    r"|\b(?:inspect|investigat)\b.*\b(?:TR-[A-F0-9]{48}|this\s+transaction)\b"
    r"|(?:upi|imps|neft|ಯುಪಿಐ|ಐಎಂಪಿಎಸ್|ಎನ್ಇಎಫ್ಟಿ).*(?:ತನಿಖೆ|ಅನುಮಾನಾಸ್ಪದ|ಸಂದೇಹಾಸ್ಪದ|ವಂಚನೆ|ಅಪಾಯ|suspicious|fraud)|ಅನುಮಾನಾಸ್ಪದ\s+ಪಾವತಿ|ನಕಲಿ\s+ಪಾವತಿ"
    r"|(?:upi|imps|neft|यूपीआई|आईएमपीएस|एनईएफटी).*(?:जांच|संदिग्ध|धोखाधड़ी|जोखिम|suspicious|fraud)|संदिग्ध\s+भुगतान|डुप्लीकेट\s+भुगतान"
    r")",
    re.I,
)


def _extract_rail(query: str) -> str | None:
    if re.search(r"\bupi\b|ಯುಪಿಐ|यूपीआई", query, re.I):
        return "UPI"
    if re.search(r"\bimps\b|ಐಎಂಪಿಎಸ್|आईएमपीएस", query, re.I):
        return "IMPS"
    if re.search(r"\bneft\b|ಎನ್ಇಎಫ್ಟಿ|एनईएफटी", query, re.I):
        return "NEFT"
    return None


def _extract_focus(query: str) -> str:
    if re.search(r"duplicate|charged twice|paid twice|ನಕಲಿ|डुप्लीकेट", query, re.I):
        return "DUPLICATES"
    if re.search(r"within\s+(?:\w+\s+)?minute|transfers\s+made\s+within|velocity|rapid\s+transfer", query, re.I):
        return "VELOCITY"
    if re.search(r"beneficiary", query, re.I):
        return "BENEFICIARY"
    return "SUSPICIOUS"


def _extract_beneficiary(text: str) -> str | None:
    match = re.search(r"(?:beneficiary|to)\s+([a-zA-Z0-9._@-]{3,64})", text, re.I)
    if match:
        candidate = match.group(1).strip(".,?!")
        if candidate.casefold() not in {"this", "the", "a", "my", "history", "transaction", "transactions"}:
            return candidate
    return None


def _intro(language: str) -> str:
    if language == "kn-IN":
        return "ಪಾವತಿ ವಂಚನೆ ವಿಶ್ಲೇಷಣೆ (ನಿರ್ಣಾಯಕ ಪರಿಶೀಲನೆ; ದೃಢೀಕೃತ ವಂಚನೆ ಅಥವಾ ಬ್ಯಾಂಕ್ ದೃಢೀಕರಣವಲ್ಲ): "
    if language == "hi-IN":
        return "भुगतान धोखाधड़ी जांच (नियमित जोखिम संकेत; यह पुष्ट धोखाधड़ी या बैंक सत्यापन नहीं है): "
    return "Deterministic payment fraud investigation (risk indicators only; not confirmed fraud or verified bank evidence): "


def payment_fraud_turn(
    principal: Any,
    text: str,
    language: str,
    execute: Any,
) -> tuple[str, list[ToolExecutionResult], None] | None:
    if not isinstance(text, str) or not text.strip():
        return None
    normalized_text = text.replace("\u200c", "").replace("\u200d", "")
    if _EXCLUDED_RE.search(normalized_text):
        return None
    if not _INVESTIGATION_TRIGGER_RE.search(normalized_text):
        return None

    intro = _intro(language)
    tx_match = _TX_REF_RE.search(text)

    if tx_match:
        tx_ref = tx_match.group(1).upper()
        try:
            report = execute("investigate_payment_transaction", principal, {"transaction_ref": tx_ref})
        except PaymentTransactionNotFound:
            return intro + "Transaction not found for this signed-in customer.", [], None
        except InvalidPaymentInvestigationRequest as exc:
            return intro + str(exc), [], None

        tx = report["transaction"]
        assess = report["assessment"]
        indicators = assess.get("indicators") or []
        ind_text = (
            "; ".join(f"{i['indicator_code']}: {i['explanation']}" for i in indicators)
            if indicators
            else "No cross-transaction or velocity risk indicators triggered."
        )
        observed = "; ".join((report.get("observed_facts") or [])[:3])
        inferred = "; ".join((report.get("inferred_patterns") or [])[:3])
        msg = (
            f"{intro}Transaction {tx['transaction_ref']} ({tx['payment_method']}, "
            f"{'synthetic' if tx['is_synthetic'] else 'recorded'}, INR {tx['amount']} at {tx['merchant'] or 'Unknown'}) "
            f"received severity {assess['severity']} (score {assess['risk_score']}/100). "
            f"Observed facts: {observed}. "
            f"Inferred patterns: {inferred or ind_text}. "
            f"Related transactions: {len(report['related_transactions'])}; timeline entries: {len(report['timeline'])}. "
            + " ".join(report["disclosures"])
        )
        return (
            msg,
            [
                ToolExecutionResult(
                    tool_call_id=uuid4(),
                    tool_name="investigate_payment_transaction",
                    status="succeeded",
                    summary=f"Investigated transaction {tx_ref}",
                    data=report,
                )
            ],
            None,
        )

    rail = _extract_rail(normalized_text)
    focus = _extract_focus(normalized_text)
    beneficiary = _extract_beneficiary(text)
    args: dict[str, Any] = {"focus": focus}
    if rail:
        args["payment_method"] = rail
    if beneficiary:
        args["beneficiary"] = beneficiary
    if re.search(r"\bthis week\b", text, re.I):
        today = datetime.now(IST).date()
        monday = today - timedelta(days=today.weekday())
        args["start_date"] = monday.isoformat()
        args["end_date"] = today.isoformat()

    report = execute("investigate_payment_activity", principal, args)
    summary = report["summary"]
    flagged = report["flagged_transactions"]
    preview = "; ".join(
        f"{r['transaction_ref']} ({r['payment_method']}, INR {r['amount']}, {r['severity']} {r['risk_score']}/100)"
        for r in flagged[:5]
    )
    observed_portfolio = "; ".join((report.get("observed_facts") or [])[:3])
    inferred_portfolio = "; ".join((report.get("inferred_patterns") or [])[:3])
    msg = (
        f"{intro}Focus: {report['focus']}"
        + (f" (rail: {rail})" if rail else "")
        + f". Inspected {summary['inspected_count']} transaction(s); flagged {summary['flagged_count']} "
        + f"(total flagged debits INR {summary['flagged_debit_total']}). "
        + (f"Top findings: {preview}. " if preview else "No suspicious transactions matched. ")
        + (f"Observed facts: {observed_portfolio}. " if observed_portfolio else "")
        + (f"Inferred patterns: {inferred_portfolio}. " if inferred_portfolio else "")
        + " ".join(report["disclosures"])
    )
    return (
        msg,
        [
            ToolExecutionResult(
                tool_call_id=uuid4(),
                tool_name="investigate_payment_activity",
                status="succeeded",
                summary=f"Completed portfolio payment investigation ({report['focus']})",
                data=report,
            )
        ],
        None,
    )

