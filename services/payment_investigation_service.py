"""Owner-scoped, read-only payment fraud investigation and timeline service."""

from __future__ import annotations

import contextlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Any

from services.database import get_connection
from services.payment_fraud_engine import (
    IST,
    SUPPORTED_RAILS,
    PaymentSnapshot,
    _comparable_pair,
    _money_dec,
    _money_str,
    _parse_dt,
    analyze_payment_fraud,
)
from services.principal import CustomerPrincipal

_TX_REF_RE = re.compile(r"^TR-[A-F0-9]{48}$")


class PaymentInvestigationError(ValueError):
    pass


class InvalidPaymentInvestigationRequest(PaymentInvestigationError):
    pass


class PaymentTransactionNotFound(LookupError):
    pass


def _load_customer_snapshots(principal: CustomerPrincipal) -> list[tuple[PaymentSnapshot, dict[str, Any]]]:
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= datetime.now(timezone.utc):
        raise PermissionError("Authentication required.")

    with contextlib.closing(get_connection()) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if conn.execute(
            "SELECT 1 FROM revoked_sessions WHERE session_id = ?",
            (str(principal.session_id),),
        ).fetchone():
            raise PermissionError("Authentication required.")
        session = conn.execute(
            "SELECT revoked_at FROM auth_sessions WHERE session_id = ?",
            (str(principal.session_id),),
        ).fetchone()
        if session and session[0]:
            raise PermissionError("Authentication required.")

        has_pm_table = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transaction_payment_metadata'"
            ).fetchone()
        )
        if has_pm_table:
            rows = conn.execute(
                """
                SELECT
                    t.account_id,
                    t.transaction_type,
                    t.amount,
                    t.merchant,
                    t.category,
                    t.status,
                    t.transaction_date,
                    t.description,
                    p.transaction_ref,
                    COALESCE(pm.payment_method, 'UNKNOWN') AS payment_method,
                    COALESCE(pm.is_synthetic, 0) AS is_synthetic,
                    pm.synthetic_scenario,
                    pm.synthetic_network_ref,
                    pm.synthetic_beneficiary,
                    COALESCE(pm.metadata_source, 'UNVERIFIED') AS metadata_source
                FROM transactions t
                JOIN accounts a ON a.account_id = t.account_id
                JOIN customers c ON c.customer_id = a.customer_id
                LEFT JOIN transaction_public_refs p ON p.transaction_id = t.transaction_id
                LEFT JOIN transaction_payment_metadata pm ON pm.transaction_id = t.transaction_id
                WHERE c.customer_key = ?
                ORDER BY t.transaction_date DESC, t.transaction_id DESC
                """,
                (principal.customer_key,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT
                    t.account_id,
                    t.transaction_type,
                    t.amount,
                    t.merchant,
                    t.category,
                    t.status,
                    t.transaction_date,
                    t.description,
                    p.transaction_ref,
                    'UNKNOWN' AS payment_method,
                    0 AS is_synthetic,
                    NULL AS synthetic_scenario,
                    NULL AS synthetic_network_ref,
                    NULL AS synthetic_beneficiary,
                    'UNVERIFIED' AS metadata_source
                FROM transactions t
                JOIN accounts a ON a.account_id = t.account_id
                JOIN customers c ON c.customer_id = a.customer_id
                LEFT JOIN transaction_public_refs p ON p.transaction_id = t.transaction_id
                WHERE c.customer_key = ?
                ORDER BY t.transaction_date DESC, t.transaction_id DESC
                """,
                (principal.customer_key,),
            ).fetchall()

    results: list[tuple[PaymentSnapshot, dict[str, Any]]] = []
    for row in rows:
        item = dict(row)
        item["customer_scope"] = principal.customer_key
        item["account_scope"] = item.pop("account_id")
        snap = PaymentSnapshot.from_mapping(item)
        dt, aware = _parse_dt(snap.transaction_date)
        amt = _money_dec(snap.amount)
        public_row = {
            "transaction_ref": snap.transaction_ref,
            "transaction_type": snap.transaction_type,
            "amount": _money_str(amt) if amt is not None else None,
            "merchant": snap.merchant,
            "category": snap.category,
            "status": snap.status,
            "transaction_date": str(snap.transaction_date) if snap.transaction_date is not None else None,
            "date_basis": (
                "OFFSET_CONVERTED_TO_IST" if aware
                else ("UNZONED_RECORDED_CALENDAR_ASSUMPTION" if dt is not None else "INVALID_TIMESTAMP")
            ),
            "description": item.get("description"),
            "payment_method": snap.payment_method,
            "is_synthetic": snap.is_synthetic,
            "synthetic_scenario": snap.synthetic_scenario,
            "synthetic_network_ref": snap.synthetic_network_ref,
            "beneficiary": snap.beneficiary,
            "metadata_source": snap.metadata_source,
        }
        results.append((snap, public_row))
    return results


def _timeline_sort_key(snap: PaymentSnapshot) -> tuple[int, datetime, str]:
    dt, aware = _parse_dt(snap.transaction_date)
    if dt is None:
        return (2, datetime.max.replace(tzinfo=timezone.utc), snap.transaction_ref or "")
    if aware:
        return (0, dt.astimezone(timezone.utc), snap.transaction_ref or "")
    return (1, dt.replace(tzinfo=IST).astimezone(timezone.utc), snap.transaction_ref or "")


def _timeline_entry(snap: PaymentSnapshot, public_row: dict[str, Any], role: str) -> dict[str, Any]:
    dt, aware = _parse_dt(snap.transaction_date)
    return {
        "transaction_ref": public_row["transaction_ref"],
        "transaction_date": public_row["transaction_date"],
        "timestamp_certainty": (
            "VERIFIED_OFFSET" if aware
            else ("UNZONED_CALENDAR_ASSUMPTION" if dt is not None else "UNKNOWN_TIMESTAMP")
        ),
        "payment_method": public_row["payment_method"],
        "is_synthetic": public_row["is_synthetic"],
        "synthetic_network_ref": public_row["synthetic_network_ref"],
        "transaction_type": public_row["transaction_type"],
        "amount": public_row["amount"],
        "merchant": public_row["merchant"],
        "beneficiary": public_row["beneficiary"],
        "status": public_row["status"],
        "role": role,
    }


def list_payment_transactions(
    principal: CustomerPrincipal,
    *,
    payment_method: str | None = None,
    include_synthetic: bool = True,
    only_suspicious: bool = False,
    beneficiary: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    if payment_method is not None:
        method_norm = payment_method.strip().upper()
        if method_norm not in SUPPORTED_RAILS:
            raise InvalidPaymentInvestigationRequest("Unsupported payment method filter.")
    else:
        method_norm = None

    if (start_date is None) != (end_date is None) or (start_date and start_date > end_date):
        raise InvalidPaymentInvestigationRequest("Supply an ordered start_date and end_date pair.")
    if not 1 <= int(limit) <= 100:
        raise InvalidPaymentInvestigationRequest("Limit must be between 1 and 100.")

    loaded = _load_customer_snapshots(principal)
    all_snaps = [s for s, _ in loaded]
    ben_q = beneficiary.strip().casefold() if beneficiary and beneficiary.strip() else None

    matched_rows: list[dict[str, Any]] = []
    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")
    unknown_count = 0
    synthetic_count = 0

    for snap, pub in loaded:
        if not include_synthetic and snap.is_synthetic:
            continue
        if method_norm is not None and snap.payment_method != method_norm:
            continue
        if ben_q is not None:
            hay = f"{snap.beneficiary or ''} {snap.merchant or ''}".casefold()
            if ben_q not in hay:
                continue
        if start_date is not None:
            dt, aware = _parse_dt(snap.transaction_date)
            if dt is None:
                continue
            cal_day = dt.astimezone(IST).date() if aware else dt.date()
            if not (start_date <= cal_day <= end_date):
                continue

        assessment = analyze_payment_fraud(snap, all_snaps)
        if only_suspicious and assessment.severity not in {"MEDIUM", "HIGH", "CRITICAL"}:
            continue

        row_out = dict(pub)
        row_out["risk_score"] = assessment.risk_score
        row_out["severity"] = assessment.severity
        row_out["indicator_codes"] = [ind.indicator_code for ind in assessment.indicators]
        matched_rows.append(row_out)

        if pub["payment_method"] == "UNKNOWN":
            unknown_count += 1
        if pub["is_synthetic"]:
            synthetic_count += 1
        amt = _money_dec(snap.amount)
        if amt is not None and str(snap.status or "").upper() == "SUCCESS":
            if snap.transaction_type == "DEBIT":
                total_debits += amt
            elif snap.transaction_type == "CREDIT":
                total_credits += amt

    limitations: list[str] = [
        "Payment-rail fraud indicators are deterministic screening signals, not confirmed fraud or verified bank settlement evidence."
    ]
    if unknown_count:
        limitations.append(
            f"{unknown_count} record(s) have UNKNOWN payment method; legacy records without verified rail metadata are never inferred as UPI/IMPS/NEFT."
        )
    if synthetic_count:
        limitations.append(
            f"{synthetic_count} record(s) are explicitly labeled synthetic scenario records with simulated network references."
        )

    return {
        "currency": "INR",
        "filters": {
            "payment_method": method_norm,
            "include_synthetic": include_synthetic,
            "only_suspicious": only_suspicious,
            "beneficiary": beneficiary,
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            "limit": int(limit),
        },
        "summary": {
            "matching_count": len(matched_rows),
            "suspicious_count": sum(1 for r in matched_rows if r["severity"] in {"MEDIUM", "HIGH", "CRITICAL"}),
            "synthetic_count": synthetic_count,
            "unknown_method_count": unknown_count,
            "total_debits": _money_str(total_debits),
            "total_credits": _money_str(total_credits),
        },
        "transactions": matched_rows[: int(limit)],
        "results_truncated": len(matched_rows) > int(limit),
        "limitations": limitations,
    }


def _find_owned_transaction(
    loaded: list[tuple[PaymentSnapshot, dict[str, Any]]],
    transaction_ref: str,
) -> tuple[PaymentSnapshot, dict[str, Any]]:
    if not isinstance(transaction_ref, str) or not _TX_REF_RE.fullmatch(transaction_ref):
        raise InvalidPaymentInvestigationRequest("Invalid transaction reference.")
    for snap, pub in loaded:
        if snap.transaction_ref == transaction_ref:
            return snap, pub
    raise PaymentTransactionNotFound("Transaction not found.")


def assess_payment_transaction(principal: CustomerPrincipal, transaction_ref: str) -> dict[str, Any]:
    loaded = _load_customer_snapshots(principal)
    selected, pub = _find_owned_transaction(loaded, transaction_ref)
    assessment = analyze_payment_fraud(selected, [s for s, _ in loaded])
    return {
        "transaction": pub,
        "assessment": assessment.to_dict(),
    }


def investigate_payment_transaction(principal: CustomerPrincipal, transaction_ref: str) -> dict[str, Any]:
    loaded = _load_customer_snapshots(principal)
    selected, pub = _find_owned_transaction(loaded, transaction_ref)
    all_snaps = [s for s, _ in loaded]
    assessment = analyze_payment_fraud(selected, all_snaps)

    supporting_set = set(assessment.supporting_transaction_refs)
    sel_dt, sel_aware = _parse_dt(selected.transaction_date)
    sel_ben = (selected.beneficiary or selected.merchant or "").strip().casefold()

    related_pairs: list[tuple[PaymentSnapshot, dict[str, Any]]] = []
    for snap, r_pub in loaded:
        if snap.account_scope != selected.account_scope or snap.transaction_ref == selected.transaction_ref:
            continue
        is_supporting = snap.transaction_ref in supporting_set
        r_ben = (snap.beneficiary or snap.merchant or "").strip().casefold()
        same_ben = bool(sel_ben and r_ben == sel_ben)
        r_dt, r_aware = _parse_dt(snap.transaction_date)
        pair = _comparable_pair(sel_dt, sel_aware, r_dt, r_aware)
        near_time = pair is not None and abs((pair[0] - pair[1]).total_seconds()) <= 90 * 60
        if is_supporting or same_ben or near_time:
            related_pairs.append((snap, r_pub))

    timeline_items = [(selected, pub, "SELECTED_TRANSACTION")] + [
        (s, p, "SUPPORTING_INDICATOR" if s.transaction_ref in supporting_set else "CONTEXTUAL_RELATED")
        for s, p in related_pairs
    ]
    timeline_items.sort(key=lambda item: _timeline_sort_key(item[0]))
    timeline = [_timeline_entry(s, p, role) for s, p, role in timeline_items]

    observed_facts = [
        f"Recorded {pub['transaction_type']} of INR {pub['amount']} at '{pub['merchant'] or 'Unknown'}' on {pub['transaction_date']} (status: {pub['status']}).",
        f"Payment method recorded as {pub['payment_method']} (source: {pub['metadata_source']}, synthetic: {pub['is_synthetic']}).",
        f"Identified {len(related_pairs)} related owner-scoped transaction(s) in the same account context.",
    ]
    if pub["synthetic_network_ref"]:
        observed_facts.append(f"Simulated network reference: {pub['synthetic_network_ref']} (not real bank evidence).")

    inferred_patterns = [ind.explanation for ind in assessment.indicators] or [
        "No cross-transaction velocity, duplicate, or amount-deviation patterns triggered."
    ]

    unknown_information = list(assessment.data_quality_limitations)
    unknown_information.extend([
        "Actual bank settlement finality, clearing-house status, and beneficiary KYC cannot be verified from synthetic/local records.",
        "Whether the customer intentionally authorized this transfer cannot be determined automatically.",
    ])

    evidence_available = [
        "Owner-scoped recorded transaction history and amounts (Decimal-normalized).",
        f"Opaque transaction reference {pub['transaction_ref']}.",
    ]
    if assessment.indicators:
        evidence_available.append(
            f"{len(assessment.indicators)} deterministic risk indicator(s) with supporting opaque references."
        )
    evidence_missing = [
        "Confirmed bank/NPCI settlement receipt or reversal confirmation.",
        "Customer authorization confirmation.",
    ]
    if pub["payment_method"] == "UNKNOWN":
        evidence_missing.append("Verified payment-rail metadata (UPI/IMPS/NEFT).")

    return {
        "scope": "SINGLE_TRANSACTION",
        "transaction": pub,
        "assessment": assessment.to_dict(),
        "related_transactions": [p for _, p in related_pairs],
        "timeline": timeline,
        "observed_facts": observed_facts,
        "inferred_patterns": inferred_patterns,
        "unknown_information": unknown_information,
        "evidence_available": evidence_available,
        "evidence_missing": evidence_missing,
        "recommended_actions": list(assessment.recommended_actions),
        "disclosures": [
            "No bank, payment network, or beneficiary has been contacted.",
            "No dispute, reversal, settlement, or money transfer was executed.",
            assessment.disclaimer,
        ],
    }


def investigate_portfolio_activity(
    principal: CustomerPrincipal,
    *,
    payment_method: str | None = None,
    beneficiary: str | None = None,
    focus: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, Any]:
    """Build an owner-scoped multichannel investigation summary across the customer's portfolio."""
    listing = list_payment_transactions(
        principal,
        payment_method=payment_method,
        beneficiary=beneficiary,
        start_date=start_date,
        end_date=end_date,
        only_suspicious=False,
        limit=100,
    )
    loaded = _load_customer_snapshots(principal)
    all_snaps = [s for s, _ in loaded]
    pub_by_ref = {p["transaction_ref"]: (s, p) for s, p in loaded if p["transaction_ref"]}

    focus_norm = (focus or "SUSPICIOUS").strip().upper()
    focus_codes = {
        "VELOCITY": {"RAPID_UPI_VELOCITY", "RAPID_IMPS_VELOCITY", "MULTI_RAIL_COMBINATION", "LARGE_DEBIT_FOLLOWED_BY_SPLITS"},
        "DUPLICATES": {"DUPLICATE_PAYMENT_PATTERN"},
        "BENEFICIARY": {"REPEATED_BENEFICIARY_BURST", "UNUSUAL_NEFT_BENEFICIARY"},
        "SUSPICIOUS": set(),
    }.get(focus_norm, set())

    flagged: list[dict[str, Any]] = []
    timeline_candidates: list[tuple[PaymentSnapshot, dict[str, Any], str]] = []
    indicator_counts: dict[str, int] = {}

    for row in listing["transactions"]:
        codes = set(row.get("indicator_codes") or [])
        is_flagged = row["severity"] in {"MEDIUM", "HIGH", "CRITICAL"}
        include_row = (
            (focus_norm == "BENEFICIARY" and beneficiary is not None)
            or (bool(focus_codes) and bool(codes & focus_codes))
            or (not focus_codes and is_flagged)
        )
        if include_row:
            flagged.append(row)
            for code in codes:
                indicator_counts[code] = indicator_counts.get(code, 0) + 1
            ref = row.get("transaction_ref")
            if ref and ref in pub_by_ref:
                s, p = pub_by_ref[ref]
                timeline_candidates.append((s, p, "FLAGGED_ACTIVITY" if is_flagged else "MATCHING_ACTIVITY"))

    timeline_candidates.sort(key=lambda item: _timeline_sort_key(item[0]))
    timeline = [_timeline_entry(s, p, role) for s, p, role in timeline_candidates]

    flagged_debit_total = sum(
        (_money_dec(r["amount"]) or Decimal("0.00") for r in flagged if r["transaction_type"] == "DEBIT"),
        Decimal("0.00"),
    )

    observed_facts = [
        f"Inspected {listing['summary']['matching_count']} matching transaction(s); {len(flagged)} transaction(s) matched investigation focus '{focus_norm}'.",
        f"Total flagged/matching debit volume: INR {_money_str(flagged_debit_total)}.",
    ]
    inferred_patterns = [
        f"Indicator {code} triggered on {cnt} transaction(s)."
        for code, cnt in sorted(indicator_counts.items())
    ] or ["No suspicious multichannel indicators matched the selected scope."]

    unknown_information = list(listing["limitations"]) + [
        "No bank, payment network, or beneficiary verification has been performed.",
    ]

    return {
        "scope": "PORTFOLIO_INVESTIGATION",
        "focus": focus_norm,
        "filters": listing["filters"],
        "summary": {
            "inspected_count": listing["summary"]["matching_count"],
            "flagged_count": len(flagged),
            "flagged_debit_total": _money_str(flagged_debit_total),
            "indicator_counts": indicator_counts,
        },
        "flagged_transactions": flagged,
        "timeline": timeline,
        "observed_facts": observed_facts,
        "inferred_patterns": inferred_patterns,
        "unknown_information": unknown_information,
        "recommended_actions": [
            "Inspect individual flagged transactions by opaque reference to review supporting transfers and timeline order.",
            "Confirm unrecognized activity directly through official bank support channels without sharing OTP or UPI PIN.",
        ],
        "disclosures": [
            "No bank, payment network, or beneficiary has been contacted.",
            "No dispute, reversal, settlement, or money transfer was executed.",
            "Deterministic risk indicators only; not confirmed fraud or verified bank/network evidence.",
        ],
    }

