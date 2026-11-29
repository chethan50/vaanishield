"""Deterministic multichannel payment fraud intelligence engine.

Pure Python over caller-supplied owner-scoped snapshots. Uses Decimal for all
financial math and delegates baseline single-transaction screening to
``services.transaction_risk_engine`` without duplicating its calculations.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from statistics import median
from typing import Any, Iterable, Mapping

from services.transaction_risk_engine import (
    TransactionSnapshot,
    analyze_transaction_risk,
)

ENGINE_VERSION = "2.0.0"
QUANT_2 = Decimal("0.01")
IST = timezone(timedelta(hours=5, minutes=30))
SUPPORTED_RAILS = frozenset({"UPI", "IMPS", "NEFT", "CARD", "NETBANKING", "UNKNOWN"})

SEVERITY_BANDS = {
    "LOW": (0, 19),
    "MEDIUM": (20, 44),
    "HIGH": (45, 69),
    "CRITICAL": (70, 100),
}


def _money_dec(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec.quantize(QUANT_2, rounding=ROUND_HALF_UP)


def _money_str(value: Decimal) -> str:
    return format(value.quantize(QUANT_2, rounding=ROUND_HALF_UP), ".2f")


def _parse_dt(value: Any) -> tuple[datetime | None, bool]:
    """Return (parsed_datetime, is_aware)."""
    if isinstance(value, datetime):
        aware = value.tzinfo is not None and value.utcoffset() is not None
        return value, aware
    if not isinstance(value, str) or not value.strip():
        return None, False
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None, False
    aware = dt.tzinfo is not None and dt.utcoffset() is not None
    return dt, aware


def _comparable_pair(
    left_dt: datetime | None,
    left_aware: bool,
    right_dt: datetime | None,
    right_aware: bool,
) -> tuple[datetime, datetime] | None:
    if left_dt is None or right_dt is None or left_aware != right_aware:
        return None
    if left_aware:
        return left_dt.astimezone(timezone.utc), right_dt.astimezone(timezone.utc)
    return left_dt, right_dt


def _normalize_payment_rail(raw: Any) -> str:
    method_raw = str(raw or "UNKNOWN").strip().upper()
    if method_raw in {"DEBIT_CARD", "CREDIT_CARD", "DEBIT CARD", "CREDIT CARD"}:
        return "CARD"
    return method_raw if method_raw in SUPPORTED_RAILS else "UNKNOWN"


@dataclass(frozen=True, slots=True)
class PaymentSnapshot:
    customer_scope: str
    account_scope: str | int
    transaction_ref: str | None
    amount: Any
    transaction_type: str
    transaction_date: datetime | str | None
    merchant: str | None = None
    category: str | None = None
    status: str | None = None
    payment_method: str = "UNKNOWN"
    is_synthetic: bool = False
    synthetic_scenario: str | None = None
    synthetic_network_ref: str | None = None
    beneficiary: str | None = None
    metadata_source: str = "UNVERIFIED"

    def __post_init__(self):
        object.__setattr__(
            self,
            "payment_method",
            _normalize_payment_rail(self.payment_method),
        )

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> "PaymentSnapshot":
        method = _normalize_payment_rail(row.get("payment_method"))
        return cls(
            customer_scope=str(row["customer_scope"]),
            account_scope=row["account_scope"],
            transaction_ref=row.get("transaction_ref"),
            amount=row["amount"],
            transaction_type=str(row["transaction_type"] or "").strip().upper(),
            transaction_date=row.get("transaction_date"),
            merchant=row.get("merchant"),
            category=row.get("category"),
            status=row.get("status"),
            payment_method=method,
            is_synthetic=bool(row.get("is_synthetic")),
            synthetic_scenario=row.get("synthetic_scenario"),
            synthetic_network_ref=row.get("synthetic_network_ref"),
            beneficiary=row.get("beneficiary") or row.get("synthetic_beneficiary"),
            metadata_source=str(row.get("metadata_source") or "UNVERIFIED"),
        )


@dataclass(frozen=True, slots=True)
class FraudIndicator:
    indicator_code: str
    severity: str
    explanation: str
    evidence: tuple[str, ...]
    supporting_refs: tuple[str, ...]
    score_contribution: int


@dataclass(frozen=True, slots=True)
class FraudAssessment:
    transaction_ref: str | None
    severity: str
    risk_score: int
    assessment_nature: str
    is_confirmed_fraud: bool
    indicators: tuple[FraudIndicator, ...]
    supporting_transaction_refs: tuple[str, ...]
    data_quality_limitations: tuple[str, ...]
    recommended_actions: tuple[str, ...]
    disclaimer: str
    engine_version: str = ENGINE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _severity_for_score(score: int) -> str:
    for level, (low, high) in SEVERITY_BANDS.items():
        if low <= score <= high:
            return level
    return "CRITICAL" if score > 100 else "LOW"


def _to_risk_snapshot(snap: PaymentSnapshot) -> TransactionSnapshot:
    amt = _money_dec(snap.amount)
    return TransactionSnapshot(
        customer_scope=snap.customer_scope,
        account_scope=snap.account_scope,
        amount=float(amt) if amt is not None else -1.0,
        transaction_type=snap.transaction_type,
        transaction_date=snap.transaction_date,
        merchant=snap.merchant,
        category=snap.category,
        status=snap.status,
        transaction_ref=snap.transaction_ref,
    )


def _beneficiary_key(snap: PaymentSnapshot) -> str:
    val = (snap.beneficiary or snap.merchant or "").strip().casefold()
    return val


def _collect_refs(snaps: Iterable[PaymentSnapshot], exclude_ref: str | None = None) -> tuple[str, ...]:
    seen: list[str] = []
    for s in snaps:
        if s.transaction_ref and s.transaction_ref != exclude_ref and s.transaction_ref not in seen:
            seen.append(s.transaction_ref)
    return tuple(seen)


def analyze_payment_fraud(
    selected: PaymentSnapshot,
    history: Iterable[PaymentSnapshot],
) -> FraudAssessment:
    """Compute deterministic multichannel fraud indicators for one transaction."""
    sel_amt = _money_dec(selected.amount)
    sel_dt, sel_aware = _parse_dt(selected.transaction_date)
    limitations: list[str] = []

    if selected.payment_method == "UNKNOWN":
        limitations.append("Selected transaction has UNKNOWN payment method; no rail was inferred from text.")
    if selected.is_synthetic:
        limitations.append(
            "Selected transaction is part of a controlled synthetic scenario; simulated network references are not real bank evidence."
        )
    if sel_dt is None:
        limitations.append("Selected transaction timestamp is missing or unparseable; temporal checks are limited.")
    elif not sel_aware:
        limitations.append("Selected transaction timestamp has no timezone offset; time-of-day and cross-timezone velocity checks are restricted.")
    if not selected.transaction_ref:
        limitations.append("Selected transaction lacks an opaque public reference.")

    if sel_amt is None or selected.transaction_type not in {"DEBIT", "CREDIT"} or sel_dt is None:
        return FraudAssessment(
            transaction_ref=selected.transaction_ref,
            severity="UNKNOWN",
            risk_score=0,
            assessment_nature="INSUFFICIENT_DATA",
            is_confirmed_fraud=False,
            indicators=(),
            supporting_transaction_refs=(),
            data_quality_limitations=tuple(limitations),
            recommended_actions=(
                "Verify transaction details manually; incomplete amount or timestamp prevents automated scoring.",
            ),
            disclaimer="Deterministic risk indicators only; not confirmed fraud or verified bank/network evidence.",
        )

    scoped_history = [
        item for item in history
        if item.customer_scope == selected.customer_scope
        and item.account_scope == selected.account_scope
        and (selected.transaction_ref is None or item.transaction_ref != selected.transaction_ref)
        and str(item.status or "SUCCESS").strip().upper() == "SUCCESS"
    ]

    unaware_hist = sum(1 for h in scoped_history if not _parse_dt(h.transaction_date)[1])
    if unaware_hist:
        limitations.append(
            f"{unaware_hist} historical transaction(s) lack timezone offsets; cross-transaction window comparisons exclude incompatible timestamps."
        )
    if any(h.payment_method == "UNKNOWN" for h in scoped_history):
        limitations.append("Some historical transactions have UNKNOWN payment methods.")

    # Credit inflows (e.g., salary NEFT) are not evaluated as debit fraud outflows.
    if selected.transaction_type == "CREDIT":
        return FraudAssessment(
            transaction_ref=selected.transaction_ref,
            severity="LOW",
            risk_score=0,
            assessment_nature="SUSPICIOUS_INDICATORS_ONLY",
            is_confirmed_fraud=False,
            indicators=(),
            supporting_transaction_refs=(),
            data_quality_limitations=tuple(limitations),
            recommended_actions=("No suspicious debit indicators detected on this credit entry.",),
            disclaimer="Deterministic risk indicators only; not confirmed fraud or verified bank/network evidence.",
        )

    indicators: list[FraudIndicator] = []
    all_debits = [selected] + [
        h for h in scoped_history
        if h.transaction_type == "DEBIT" and _money_dec(h.amount) is not None
    ]

    # 1. Baseline single-transaction risk engine reuse (only timestamp-compatible history)
    baseline_history = [
        _to_risk_snapshot(h)
        for h in scoped_history
        if _parse_dt(h.transaction_date)[0] is None or _parse_dt(h.transaction_date)[1] == sel_aware
    ]
    baseline = analyze_transaction_risk(
        _to_risk_snapshot(selected),
        baseline_history,
    )
    baseline_map = {
        "unusual_amount": ("HIGH_VALUE_DEBIT_DEVIATION", "HIGH", 22),
        "first_seen_merchant": ("NEW_MERCHANT_OR_BENEFICIARY", "LOW", 8),
        "unusual_timing": ("UNUSUAL_TIME_WINDOW", "LOW", 5),
    }
    for ind in baseline.indicators:
        if ind.indicator_code in baseline_map:
            code, sev, wt = baseline_map[ind.indicator_code]
            # Avoid flagging small everyday first-seen merchants by themselves
            if code == "NEW_MERCHANT_OR_BENEFICIARY" and sel_amt < Decimal("5000.00"):
                continue
            indicators.append(
                FraudIndicator(
                    indicator_code=code,
                    severity=sev,
                    explanation=ind.explanation,
                    evidence=ind.evidence,
                    supporting_refs=(),
                    score_contribution=wt,
                )
            )

    # 2. Decimal median amount deviation (for >= 4 prior debits)
    prior_debit_amts = [
        _money_dec(h.amount) for h in scoped_history
        if h.transaction_type == "DEBIT" and _money_dec(h.amount) is not None
    ]
    prior_debit_amts = [a for a in prior_debit_amts if a is not None]
    if len(prior_debit_amts) >= 4 and not any(i.indicator_code == "HIGH_VALUE_DEBIT_DEVIATION" for i in indicators):
        med = Decimal(str(median([float(a) for a in prior_debit_amts]))).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        if med > Decimal("0.00") and sel_amt >= med * Decimal("4") and sel_amt >= Decimal("10000.00"):
            ratio = (sel_amt / med).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            indicators.append(
                FraudIndicator(
                    indicator_code="HIGH_VALUE_DEBIT_DEVIATION",
                    severity="HIGH",
                    explanation=f"Debit amount INR {_money_str(sel_amt)} is {ratio}x the historical debit median (INR {_money_str(med)}).",
                    evidence=(f"Selected amount: INR {_money_str(sel_amt)}; Median: INR {_money_str(med)}",),
                    supporting_refs=(),
                    score_contribution=24,
                )
            )

    # Comparable debit peers with valid timestamps
    comparable_debits: list[tuple[PaymentSnapshot, datetime, Decimal]] = []
    for h in scoped_history:
        if h.transaction_type != "DEBIT":
            continue
        h_amt = _money_dec(h.amount)
        h_dt, h_aware = _parse_dt(h.transaction_date)
        pair = _comparable_pair(sel_dt, sel_aware, h_dt, h_aware)
        if h_amt is not None and pair is not None:
            comparable_debits.append((h, pair[1], h_amt))
    sel_utc = sel_dt.astimezone(timezone.utc) if sel_aware else sel_dt

    # 3. Rail-specific velocity: UPI (>= 3 in 15 min) & IMPS (>= 3 in 30 min)
    if selected.payment_method == "UPI":
        upi_burst = [
            (h, dt, amt) for h, dt, amt in comparable_debits
            if h.payment_method == "UPI" and abs((sel_utc - dt).total_seconds()) <= 15 * 60
        ]
        if len(upi_burst) >= 2:  # + selected = >= 3
            total_upi = sel_amt + sum((amt for _, _, amt in upi_burst), Decimal("0.00"))
            refs = _collect_refs([h for h, _, _ in upi_burst], selected.transaction_ref)
            indicators.append(
                FraudIndicator(
                    indicator_code="RAPID_UPI_VELOCITY",
                    severity="HIGH",
                    explanation=f"{len(upi_burst) + 1} UPI debits totaling INR {_money_str(total_upi)} occurred within a 15-minute window.",
                    evidence=(f"Cluster size: {len(upi_burst) + 1} UPI debits; Total: INR {_money_str(total_upi)}",),
                    supporting_refs=refs,
                    score_contribution=28,
                )
            )

    if selected.payment_method == "IMPS":
        imps_burst = [
            (h, dt, amt) for h, dt, amt in comparable_debits
            if h.payment_method == "IMPS" and abs((sel_utc - dt).total_seconds()) <= 30 * 60
        ]
        if len(imps_burst) >= 2:  # + selected = >= 3
            total_imps = sel_amt + sum((amt for _, _, amt in imps_burst), Decimal("0.00"))
            refs = _collect_refs([h for h, _, _ in imps_burst], selected.transaction_ref)
            indicators.append(
                FraudIndicator(
                    indicator_code="RAPID_IMPS_VELOCITY",
                    severity="HIGH",
                    explanation=f"{len(imps_burst) + 1} IMPS debits totaling INR {_money_str(total_imps)} occurred within a 30-minute window.",
                    evidence=(f"Cluster size: {len(imps_burst) + 1} IMPS debits; Total: INR {_money_str(total_imps)}",),
                    supporting_refs=refs,
                    score_contribution=26,
                )
            )

    # 4. Repeated beneficiary burst (>= 3 debits to same beneficiary within 60 min)
    sel_ben = _beneficiary_key(selected)
    if sel_ben:
        ben_burst = [
            (h, dt, amt) for h, dt, amt in comparable_debits
            if _beneficiary_key(h) == sel_ben and abs((sel_utc - dt).total_seconds()) <= 60 * 60
        ]
        if len(ben_burst) >= 2:  # + selected = >= 3
            refs = _collect_refs([h for h, _, _ in ben_burst], selected.transaction_ref)
            indicators.append(
                FraudIndicator(
                    indicator_code="REPEATED_BENEFICIARY_BURST",
                    severity="HIGH",
                    explanation=f"{len(ben_burst) + 1} debits to '{selected.beneficiary or selected.merchant}' occurred within 60 minutes.",
                    evidence=(f"Beneficiary: {selected.beneficiary or selected.merchant}; Count in 60m: {len(ben_burst) + 1}",),
                    supporting_refs=refs,
                    score_contribution=26,
                )
            )

    # 5. Duplicate-looking payment pattern (same exact Decimal amount & merchant/beneficiary within 24h)
    dup_matches = [
        (h, dt, amt) for h, dt, amt in comparable_debits
        if amt == sel_amt
        and _beneficiary_key(h) == sel_ben
        and sel_ben != ""
        and abs((sel_utc - dt).total_seconds()) <= 24 * 3600
    ]
    if dup_matches:
        refs = _collect_refs([h for h, _, _ in dup_matches], selected.transaction_ref)
        min_gap = min(int(abs((sel_utc - dt).total_seconds()) // 60) for _, dt, _ in dup_matches)
        indicators.append(
            FraudIndicator(
                indicator_code="DUPLICATE_PAYMENT_PATTERN",
                severity="MEDIUM",
                explanation=(
                    f"Duplicate-looking debit of INR {_money_str(sel_amt)} to "
                    f"'{selected.merchant or selected.beneficiary}' within {min_gap} minute(s)."
                ),
                evidence=(f"Matching amount INR {_money_str(sel_amt)} repeated {len(dup_matches) + 1} time(s) within 24h",),
                supporting_refs=refs,
                score_contribution=24,
            )
        )

    # 6. Multi-rail combination (>= 2 distinct verified rails within 45 min, >= 3 debits)
    if selected.payment_method != "UNKNOWN":
        window_debits = [
            (h, dt, amt) for h, dt, amt in comparable_debits
            if h.payment_method != "UNKNOWN" and abs((sel_utc - dt).total_seconds()) <= 45 * 60
        ]
        distinct_rails = {selected.payment_method} | {h.payment_method for h, _, _ in window_debits}
        if len(distinct_rails) >= 2 and len(window_debits) + 1 >= 3:
            refs = _collect_refs([h for h, _, _ in window_debits], selected.transaction_ref)
            rails_sorted = ", ".join(sorted(distinct_rails))
            indicators.append(
                FraudIndicator(
                    indicator_code="MULTI_RAIL_COMBINATION",
                    severity="HIGH",
                    explanation=f"Debits across multiple payment rails ({rails_sorted}) occurred within a 45-minute window.",
                    evidence=(f"Rails observed: {rails_sorted}; Transactions in 45m: {len(window_debits) + 1}",),
                    supporting_refs=refs,
                    score_contribution=24,
                )
            )

    # 7. Unusual NEFT beneficiary & high value
    if selected.payment_method == "NEFT" and sel_amt >= Decimal("20000.00"):
        prior_same_ben = sum(
            1 for h, _, _ in comparable_debits
            if _beneficiary_key(h) == sel_ben and sel_ben != ""
        )
        if prior_same_ben == 0:
            indicators.append(
                FraudIndicator(
                    indicator_code="UNUSUAL_NEFT_BENEFICIARY",
                    severity="HIGH",
                    explanation=f"High-value NEFT debit (INR {_money_str(sel_amt)}) to a newly observed beneficiary '{selected.beneficiary or selected.merchant}'.",
                    evidence=(f"NEFT amount: INR {_money_str(sel_amt)}; Prior transfers to beneficiary: 0",),
                    supporting_refs=(),
                    score_contribution=25,
                )
            )

    # 8. Large debit followed by smaller split transfers (within 60 minutes)
    if sel_amt >= Decimal("10000.00"):
        following_splits = [
            (h, dt, amt) for h, dt, amt in comparable_debits
            if 0 < (dt - sel_utc).total_seconds() <= 60 * 60 and amt < sel_amt * Decimal("0.5")
        ]
        if len(following_splits) >= 2:
            refs = _collect_refs([h for h, _, _ in following_splits], selected.transaction_ref)
            indicators.append(
                FraudIndicator(
                    indicator_code="LARGE_DEBIT_FOLLOWED_BY_SPLITS",
                    severity="HIGH",
                    explanation=f"Large debit of INR {_money_str(sel_amt)} was followed within 60 minutes by {len(following_splits)} smaller transfers.",
                    evidence=(f"Lead debit: INR {_money_str(sel_amt)}; Subsequent smaller transfers: {len(following_splits)}",),
                    supporting_refs=refs,
                    score_contribution=26,
                )
            )
    else:
        prior_large = [
            (h, dt, amt) for h, dt, amt in comparable_debits
            if 0 < (sel_utc - dt).total_seconds() <= 60 * 60
            and amt >= Decimal("10000.00")
            and sel_amt < amt * Decimal("0.5")
        ]
        if prior_large:
            lead_h, lead_dt, lead_amt = prior_large[0]
            sibling_splits = [
                (h, dt, amt) for h, dt, amt in comparable_debits
                if 0 < (dt - lead_dt).total_seconds() <= 60 * 60 and amt < lead_amt * Decimal("0.5")
            ]
            if len(sibling_splits) >= 1:  # + selected = >= 2 splits
                refs = _collect_refs([lead_h] + [h for h, _, _ in sibling_splits], selected.transaction_ref)
                indicators.append(
                    FraudIndicator(
                        indicator_code="LARGE_DEBIT_FOLLOWED_BY_SPLITS",
                        severity="HIGH",
                        explanation=f"Smaller transfer of INR {_money_str(sel_amt)} occurred within 60 minutes after a large debit of INR {_money_str(lead_amt)}.",
                        evidence=(f"Prior large debit: INR {_money_str(lead_amt)}; Total split transfers: {len(sibling_splits) + 1}",),
                        supporting_refs=refs,
                        score_contribution=25,
                    )
                )

    raw_score = min(100, sum(ind.score_contribution for ind in indicators))
    severity = _severity_for_score(raw_score)
    all_supporting = _collect_refs(
        [
            h for h in scoped_history
            if h.transaction_ref and any(h.transaction_ref in ind.supporting_refs for ind in indicators)
        ],
        selected.transaction_ref,
    )

    if severity in {"HIGH", "CRITICAL"}:
        actions = (
            "Review the listed related transactions and confirm whether you authorized each transfer.",
            "If any transaction is unrecognized, freeze your card or contact official bank support through verified channels.",
            "Do not share OTP, UPI PIN, or passwords with anyone claiming to reverse a payment.",
        )
    elif severity == "MEDIUM":
        actions = (
            "Verify whether the duplicate-looking or elevated debit was intentional.",
            "Monitor your recent transaction list before taking further action.",
        )
    else:
        actions = ("No anomalous multichannel indicators detected; continue routine monitoring.",)

    return FraudAssessment(
        transaction_ref=selected.transaction_ref,
        severity=severity,
        risk_score=raw_score,
        assessment_nature="SUSPICIOUS_INDICATORS_ONLY",
        is_confirmed_fraud=False,
        indicators=tuple(indicators),
        supporting_transaction_refs=all_supporting,
        data_quality_limitations=tuple(limitations),
        recommended_actions=actions,
        disclaimer="Deterministic risk indicators only; not confirmed fraud or verified bank/network evidence.",
    )

