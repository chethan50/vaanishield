"""Secure, atomic, idempotent EMI payment challenge and execution service (Phase 2B)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import logging
import re
import secrets
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError

from backend.api_models import LoanEmiPaymentAction
from services import database
from services.banking_service import (
    _resolve_customer_loan,
    ensure_account_public_refs,
    get_customer_profile_by_key,
    resolve_customer_account_conn,
)
from services.loan_schedule_service import _effective_installment_status
from services.pending_action_service import (
    PendingActionConflict,
    PendingActionError,
    PendingActionNotFound,
    _clear_expired_payloads,
    _now,
    _parse_timestamp,
    _timestamp,
    _transaction,
    _ttl_seconds,
)
from services.principal import CustomerPrincipal


QUANT_2 = Decimal("0.01")
logger = logging.getLogger(__name__)
_SCHEDULE_REF_RE = re.compile(r"^VSS-[A-F0-9]{24}$")
_REPAYMENT_REF_RE = re.compile(r"^VSR-[A-F0-9]{24}$")
_PAYMENT_REF_RE = re.compile(r"^VSP-[A-F0-9]{24}$")
_ACCOUNT_REF_RE = re.compile(r"^VSA-[A-F0-9]{24}$")


class LoanPaymentError(ValueError):
    """Base error for EMI payment workflows."""


class LoanPaymentNotFoundError(LookupError):
    """Loan, schedule, installment, account, or payment not found for this customer."""


class LoanPaymentValidationError(LoanPaymentError):
    """Invalid input, ineligible account, or insufficient balance."""


class LoanPaymentConflictError(LoanPaymentError):
    """Ineligible installment state, stale state, or idempotency conflict."""


def _money_dec(value: Any, field_name: str = "amount") -> Decimal:
    if value is None or isinstance(value, bool):
        raise LoanPaymentValidationError(f"{field_name} is required.")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise LoanPaymentValidationError(f"{field_name} must be a valid decimal amount.") from None
    if not dec.is_finite():
        raise LoanPaymentValidationError(f"{field_name} must be finite.")
    return dec.quantize(QUANT_2, rounding=ROUND_HALF_UP)


def _money_str(value: Decimal) -> str:
    return f"{value.quantize(QUANT_2, rounding=ROUND_HALF_UP):.2f}"


def _mask_account(account_number: str | None) -> str:
    raw = str(account_number or "")
    return f"••••{raw[-4:]}" if raw else "••••"


def _require_customer_id(principal: CustomerPrincipal) -> int:
    if not isinstance(principal, CustomerPrincipal):
        raise LoanPaymentValidationError("Authenticated customer principal is required.")
    if principal.expires_at <= datetime.now(timezone.utc):
        raise LoanPaymentValidationError("Authenticated session has expired.")
    profile = get_customer_profile_by_key(principal.customer_key)
    if profile is None:
        raise LoanPaymentNotFoundError("Customer not found.")
    return int(profile["customer_id"])


def _validate_idempotency_key(idempotency_key: str | None) -> str:
    if not isinstance(idempotency_key, str):
        raise LoanPaymentValidationError("A valid idempotency_key is required.")
    cleaned = idempotency_key.strip()
    if len(cleaned) < 8 or len(cleaned) > 128 or any(ord(c) < 32 for c in cleaned):
        raise LoanPaymentValidationError("idempotency_key must be between 8 and 128 printable characters.")
    return cleaned


def _request_fingerprint(
    customer_key: str,
    loan_ref: str,
    schedule_ref: str,
    repayment_ref: str,
    account_ref: str,
    amount: str,
) -> str:
    payload = json.dumps(
        {
            "customer_key": customer_key,
            "loan_ref": loan_ref,
            "schedule_ref": schedule_ref,
            "repayment_ref": repayment_ref,
            "account_ref": account_ref,
            "amount": amount,
            "operation": "pay_loan_emi",
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolve_active_schedule(conn, loan_id: int, schedule_ref: str | None) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT *
        FROM loan_repayment_schedules
        WHERE loan_id = ? AND schedule_status = 'ACTIVE'
        """,
        (loan_id,),
    ).fetchone()
    if row is None:
        raise LoanPaymentValidationError("No active repayment schedule exists for this loan. Generate a schedule first.")
    sched = dict(row)
    if schedule_ref is not None:
        if not isinstance(schedule_ref, str) or not _SCHEDULE_REF_RE.fullmatch(schedule_ref.strip()):
            raise LoanPaymentNotFoundError("Schedule not found.")
        if sched["schedule_ref"] != schedule_ref.strip():
            raise LoanPaymentNotFoundError("Schedule not found.")
    return sched


def _resolve_installment(
    conn,
    schedule_id: int,
    repayment_ref: str | None,
    ref_date: date,
) -> tuple[dict[str, Any], str]:
    if repayment_ref is not None:
        if not isinstance(repayment_ref, str) or not _REPAYMENT_REF_RE.fullmatch(repayment_ref.strip()):
            raise LoanPaymentNotFoundError("Installment not found.")
        row = conn.execute(
            "SELECT * FROM loan_repayments WHERE schedule_id = ? AND repayment_ref = ?",
            (schedule_id, repayment_ref.strip()),
        ).fetchone()
        if row is None:
            raise LoanPaymentNotFoundError("Installment not found.")
        inst = dict(row)
    else:
        rows = conn.execute(
            """
            SELECT *
            FROM loan_repayments
            WHERE schedule_id = ? AND status != 'PAID'
            ORDER BY installment_number ASC
            """,
            (schedule_id,),
        ).fetchall()
        if not rows:
            raise LoanPaymentConflictError("All installments on this schedule are already paid.")
        inst = dict(rows[0])

    effective_status = _effective_installment_status(
        str(inst["status"]),
        str(inst["due_date"]),
        inst.get("paid_at"),
        ref_date,
    )
    return inst, effective_status


def _select_account(conn, customer_id: int, account_ref: str | None, required_amount: Decimal) -> dict[str, Any]:
    if account_ref is not None:
        account = resolve_customer_account_conn(conn, customer_id, account_ref)
        if account is None:
            raise LoanPaymentNotFoundError("Source account not found.")
        return account

    ensure_account_public_refs(conn, customer_id)
    rows = conn.execute(
        """
        SELECT a.account_id, a.customer_id, a.account_number, a.account_type,
               a.balance, a.status, a.opened_at, apr.account_ref
        FROM accounts a
        JOIN account_public_refs apr ON apr.account_id = a.account_id
        WHERE a.customer_id = ? AND a.status = 'ACTIVE'
        ORDER BY a.account_id ASC
        """,
        (customer_id,),
    ).fetchall()
    active_accounts = [dict(r) for r in rows]
    if not active_accounts:
        raise LoanPaymentValidationError("No active source account is available for EMI payment.")
    for acc in active_accounts:
        if _money_dec(acc["balance"], "balance") >= required_amount:
            return acc
    return active_accounts[0]


def create_emi_payment_challenge(
    principal: CustomerPrincipal,
    loan_ref: str,
    *,
    schedule_ref: str | None = None,
    repayment_ref: str | None = None,
    account_ref: str | None = None,
    amount: str | Decimal | float | None = None,
    as_of_date: date | None = None,
    conversation_id: UUID | str | None = None,
    original_turn_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Validate EMI payment eligibility and create a short-lived single-use confirmation challenge."""
    customer_id = _require_customer_id(principal)
    ref_date = as_of_date or datetime.now(timezone.utc).date()

    context = "loan_dashboard"
    conv_str: str | None = None
    turn_str: str | None = None
    if conversation_id is not None or original_turn_id is not None:
        try:
            conv_str = str(UUID(str(conversation_id)))
            turn_str = str(UUID(str(original_turn_id)))
        except (ValueError, TypeError, AttributeError):
            raise PendingActionNotFound("Confirmation context not found.") from None
        context = f"conversation:{conv_str}:{turn_str}"

    now = _now()
    now_text = _timestamp(now)
    expires_at = now + timedelta(seconds=_ttl_seconds())
    confirmation_id = uuid4()

    with _transaction() as conn:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            raise LoanPaymentNotFoundError("Loan not found.")
        if str(loan.get("status") or "").upper() != "ACTIVE":
            raise LoanPaymentConflictError("Only ACTIVE loans can accept EMI payments.")

        if conv_str is not None:
            origin = conn.execute(
                """
                SELECT 1
                FROM conversations c
                JOIN conversation_turns t ON t.conversation_id = c.conversation_id
                WHERE c.customer_key = ? AND c.conversation_id = ? AND t.turn_id = ?
                  AND t.role = 'user' AND t.deleted_at IS NULL
                """,
                (principal.customer_key, conv_str, turn_str),
            ).fetchone()
            if origin is None:
                raise PendingActionNotFound("Confirmation context not found.")

        sched = _resolve_active_schedule(conn, int(loan["loan_id"]), schedule_ref)
        inst, effective_status = _resolve_installment(conn, int(sched["schedule_id"]), repayment_ref, ref_date)

        if effective_status not in {"SCHEDULED", "OVERDUE"} or inst.get("paid_at") is not None:
            raise LoanPaymentConflictError(
                f"Installment #{inst['installment_number']} is not eligible for payment (status: {effective_status})."
            )

        emi_dec = _money_dec(inst["emi_amount"], "emi_amount")
        if emi_dec <= Decimal("0.00"):
            raise LoanPaymentValidationError("Installment EMI amount must be greater than zero.")

        if amount is not None:
            requested_dec = _money_dec(amount, "amount")
            if requested_dec != emi_dec:
                raise LoanPaymentValidationError(
                    f"Only full installment payment of ₹{_money_str(emi_dec)} is supported."
                )

        account = _select_account(conn, customer_id, account_ref, emi_dec)
        if str(account.get("status") or "").upper() != "ACTIVE":
            raise LoanPaymentValidationError("Selected source account is not active for debit.")

        balance_before_dec = _money_dec(account["balance"], "balance")
        if balance_before_dec < emi_dec:
            raise LoanPaymentValidationError("Insufficient balance in the selected source account.")
        projected_after_dec = (balance_before_dec - emi_dec).quantize(QUANT_2, rounding=ROUND_HALF_UP)

        action = LoanEmiPaymentAction(
            action_type="pay_loan_emi",
            loan_ref=loan["loan_ref"],
            schedule_ref=sched["schedule_ref"],
            repayment_ref=inst["repayment_ref"],
            account_ref=account["account_ref"],
            schedule_version=int(sched["schedule_version"]),
            installment_number=int(inst["installment_number"]),
            due_date=str(inst["due_date"]),
            emi_amount=_money_str(emi_dec),
            expected_installment_status=effective_status,
            expected_account_balance=_money_str(balance_before_dec),
            expected_account_status="ACTIVE",
        )
        encoded = action.model_dump_json()

        _clear_expired_payloads(conn, now_text)
        # Invalidate any prior pending EMI payment challenge in this session/context
        # so changing account or installment cleanly supersedes older confirmations.
        conn.execute(
            """
            UPDATE pending_actions
            SET status = 'declined', action_json = '{}', consumed_at = ?
            WHERE customer_key = ? AND session_id = ? AND action_context = ?
              AND action_type = 'pay_loan_emi' AND status = 'pending'
            """,
            (now_text, principal.customer_key, str(principal.session_id), context),
        )

        conn.execute(
            """
            INSERT INTO pending_actions (
                confirmation_id, customer_key, session_id, conversation_id,
                original_turn_id, action_type, action_json, status,
                created_at, expires_at, action_context
            )
            VALUES (?, ?, ?, ?, ?, 'pay_loan_emi', ?, 'pending', ?, ?, ?)
            """,
            (
                str(confirmation_id),
                principal.customer_key,
                str(principal.session_id),
                conv_str,
                turn_str,
                encoded,
                now_text,
                _timestamp(expires_at),
                context,
            ),
        )

        conn.execute(
            """
            INSERT INTO audit_logs (customer_id, action, details)
            VALUES (?, 'LOAN_EMI_PAYMENT_PROPOSED', ?)
            """,
            (
                customer_id,
                json.dumps({
                    "loan_ref": loan["loan_ref"],
                    "schedule_ref": sched["schedule_ref"],
                    "repayment_ref": inst["repayment_ref"],
                    "account_ref": account["account_ref"],
                    "installment_number": int(inst["installment_number"]),
                    "amount": _money_str(emi_dec),
                }),
            ),
        )

        masked_acc = _mask_account(account.get("account_number"))
        summary = (
            f"Confirm paying EMI #{inst['installment_number']} of ₹{_money_str(emi_dec)} "
            f"for your {loan['loan_type']} loan (due {inst['due_date']}) from "
            f"{account['account_type']} account {masked_acc}? No money has been deducted yet."
        )

        return {
            "confirmation_id": str(confirmation_id),
            "loan_ref": loan["loan_ref"],
            "schedule_ref": sched["schedule_ref"],
            "repayment_ref": inst["repayment_ref"],
            "account_ref": account["account_ref"],
            "masked_account_number": masked_acc,
            "account_type": account["account_type"],
            "loan_type": loan["loan_type"],
            "schedule_version": int(sched["schedule_version"]),
            "installment_number": int(inst["installment_number"]),
            "due_date": str(inst["due_date"]),
            "emi_amount": _money_str(emi_dec),
            "account_balance_before": _money_str(balance_before_dec),
            "projected_account_balance_after": _money_str(projected_after_dec),
            "expires_at": _timestamp(expires_at),
            "message": summary,
            "action": action.model_dump(mode="json"),
            "conversation_id": conv_str,
            "original_turn_id": turn_str,
        }


def _serialize_payment_row(row: Any, *, balance_after: str | None = None) -> dict[str, Any]:
    r = dict(row)
    return {
        "payment_ref": r["payment_ref"],
        "transaction_ref": r["transaction_ref"],
        "loan_ref": r["loan_ref"],
        "schedule_ref": r["schedule_ref"],
        "repayment_ref": r["repayment_ref"],
        "account_ref": r["account_ref"],
        "masked_account_number": _mask_account(r.get("account_number")),
        "account_type": r["account_type"],
        "installment_number": int(r["installment_number"]),
        "due_date": r["due_date"],
        "amount": r["amount"],
        "status": r["status"],
        "created_at": r["created_at"],
        "account_balance_after": balance_after if balance_after is not None else (
            _money_str(_money_dec(r["current_balance"], "balance")) if r.get("current_balance") is not None else None
        ),
    }


def _record_payment_failure_audit(
    customer_id: int,
    loan_ref: str,
    confirmation_id: str,
    exc: Exception,
) -> None:
    """Persist a non-sensitive failure audit event on an independent connection after rollback."""
    conn = None
    try:
        conn = database.get_connection()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO audit_logs (customer_id, action, details)
            VALUES (?, 'LOAN_EMI_PAYMENT_FAILED', ?)
            """,
            (
                customer_id,
                json.dumps({
                    "loan_ref": str(loan_ref)[:64],
                    "confirmation_id": str(confirmation_id)[:64],
                    "error_type": type(exc).__name__,
                    "reason": str(exc)[:200],
                }),
            ),
        )
        conn.commit()
    except Exception as audit_exc:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        logger.warning("loan_emi_failure_audit_write_failed error=%s", type(audit_exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def confirm_emi_payment(
    principal: CustomerPrincipal,
    confirmation_id: UUID | str,
    *,
    loan_ref: str,
    confirmed: bool,
    idempotency_key: str | None = None,
    as_of_date: date | None = None,
    conversation_id: UUID | str | None = None,
    original_turn_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Confirm or decline an EMI payment challenge and execute atomically when confirmed."""
    customer_id = _require_customer_id(principal)
    conf_str = str(UUID(str(confirmation_id)))
    ref_date = as_of_date or datetime.now(timezone.utc).date()

    context = "loan_dashboard"
    if conversation_id is not None or original_turn_id is not None:
        try:
            conv_str = str(UUID(str(conversation_id)))
            turn_str = str(UUID(str(original_turn_id)))
        except (ValueError, TypeError, AttributeError):
            raise PendingActionNotFound("Confirmation context not found.") from None
        context = f"conversation:{conv_str}:{turn_str}"

    clean_idem_key = _validate_idempotency_key(idempotency_key) if confirmed else None
    now = _now()
    now_text = _timestamp(now)

    try:
        return _confirm_emi_payment_tx(
            principal=principal,
            customer_id=customer_id,
            conf_str=conf_str,
            loan_ref=loan_ref,
            confirmed=confirmed,
            clean_idem_key=clean_idem_key,
            ref_date=ref_date,
            context=context,
            conversation_id=conversation_id,
            original_turn_id=original_turn_id,
            now_text=now_text,
        )
    except Exception as exc:
        if confirmed:
            _record_payment_failure_audit(customer_id, loan_ref, conf_str, exc)
        raise


def _confirm_emi_payment_tx(
    *,
    principal: CustomerPrincipal,
    customer_id: int,
    conf_str: str,
    loan_ref: str,
    confirmed: bool,
    clean_idem_key: str | None,
    ref_date: date,
    context: str,
    conversation_id: UUID | str | None,
    original_turn_id: UUID | str | None,
    now_text: str,
) -> dict[str, Any]:
    with _transaction() as conn:
        # 1. Idempotency replay check for confirmed executions
        if confirmed and clean_idem_key is not None:
            existing_payment = conn.execute(
                """
                SELECT p.*, lpr.loan_ref, s.schedule_ref, r.repayment_ref,
                       r.installment_number, r.due_date, apr.account_ref,
                       a.account_number, a.account_type, a.balance AS current_balance
                FROM loan_repayment_payments p
                JOIN loan_public_refs lpr ON lpr.loan_id = p.loan_id
                JOIN loan_repayment_schedules s ON s.schedule_id = p.schedule_id
                JOIN loan_repayments r ON r.repayment_id = p.repayment_id
                JOIN account_public_refs apr ON apr.account_id = p.account_id
                JOIN accounts a ON a.account_id = p.account_id
                WHERE p.customer_id = ? AND p.idempotency_key = ?
                """,
                (customer_id, clean_idem_key),
            ).fetchone()
            if existing_payment is not None:
                expected_fp = _request_fingerprint(
                    principal.customer_key,
                    existing_payment["loan_ref"],
                    existing_payment["schedule_ref"],
                    existing_payment["repayment_ref"],
                    existing_payment["account_ref"],
                    existing_payment["amount"],
                )
                if existing_payment["confirmation_id"] != conf_str or existing_payment["loan_ref"] != loan_ref:
                    raise LoanPaymentConflictError(
                        "Idempotency key has already been used for a different payment request."
                    )
                if existing_payment["request_fingerprint"] != expected_fp:
                    raise LoanPaymentConflictError(
                        "Idempotency key has already been used for a different payment request."
                    )
                payment_obj = _serialize_payment_row(existing_payment)
                return {
                    "confirmation_id": UUID(conf_str),
                    "status": "executed",
                    "idempotent_replay": True,
                    "payment": payment_obj,
                    "message": (
                        f"EMI #{payment_obj['installment_number']} payment of ₹{payment_obj['amount']} "
                        f"already completed (Transaction Ref: {payment_obj['transaction_ref']})."
                    ),
                }

        # 2. Validate pending confirmation ownership, session, context, expiry
        _clear_expired_payloads(conn, now_text)
        pending_row = conn.execute(
            "SELECT * FROM pending_actions WHERE confirmation_id = ?",
            (conf_str,),
        ).fetchone()
        if (
            pending_row is None
            or pending_row["customer_key"] != principal.customer_key
            or pending_row["session_id"] != str(principal.session_id)
        ):
            raise PendingActionNotFound("Confirmation not found.")
        if pending_row["action_type"] != "pay_loan_emi" or pending_row["action_context"] != context:
            raise PendingActionConflict("Confirmation context or operation does not match.")
        if pending_row["status"] == "expired":
            return {
                "confirmation_id": UUID(conf_str),
                "status": "expired",
                "idempotent_replay": False,
                "payment": None,
                "message": "This payment confirmation has expired. Please start a new payment confirmation.",
            }
        if pending_row["status"] != "pending":
            raise PendingActionConflict("Confirmation has already been used or cancelled.")

        try:
            action = LoanEmiPaymentAction.model_validate_json(pending_row["action_json"])
        except ValidationError:
            raise PendingActionConflict("Stored payment confirmation payload is invalid.") from None

        if action.loan_ref != loan_ref:
            raise PendingActionConflict("Confirmation loan reference does not match.")

        if conversation_id is not None:
            origin = conn.execute(
                """
                SELECT 1
                FROM conversation_turns t
                JOIN conversations c ON c.conversation_id = t.conversation_id
                WHERE t.turn_id = ? AND c.conversation_id = ?
                  AND c.customer_key = ? AND t.role = 'user' AND t.deleted_at IS NULL
                """,
                (str(original_turn_id), str(conversation_id), principal.customer_key),
            ).fetchone()
            if origin is None:
                raise PendingActionConflict("Originating customer turn is no longer valid.")

        # 3. Handle explicit decline
        if not confirmed:
            conn.execute(
                """
                UPDATE pending_actions
                SET status = 'declined', action_json = '{}', consumed_at = ?
                WHERE confirmation_id = ? AND status = 'pending'
                """,
                (now_text, conf_str),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (customer_id, action, details)
                VALUES (?, 'LOAN_EMI_PAYMENT_DECLINED', ?)
                """,
                (
                    customer_id,
                    json.dumps({
                        "loan_ref": action.loan_ref,
                        "repayment_ref": action.repayment_ref,
                        "account_ref": action.account_ref,
                    }),
                ),
            )
            return {
                "confirmation_id": UUID(conf_str),
                "status": "declined",
                "idempotent_replay": False,
                "payment": None,
                "message": "EMI payment cancelled. No deduction was made.",
            }

        # 4. Revalidate authoritative DB state before atomic execution
        loan = _resolve_customer_loan(conn, customer_id, action.loan_ref)
        if not loan or str(loan.get("status") or "").upper() != "ACTIVE":
            raise LoanPaymentConflictError("Loan is no longer eligible for EMI payment.")

        sched = _resolve_active_schedule(conn, int(loan["loan_id"]), action.schedule_ref)
        if int(sched["schedule_version"]) != action.schedule_version:
            raise LoanPaymentConflictError("Repayment schedule version changed. Please start a new confirmation.")

        inst, effective_status = _resolve_installment(conn, int(sched["schedule_id"]), action.repayment_ref, ref_date)
        if effective_status not in {"SCHEDULED", "OVERDUE"} or inst.get("paid_at") is not None:
            raise LoanPaymentConflictError("Installment is no longer eligible for payment.")
        if effective_status != action.expected_installment_status:
            raise LoanPaymentConflictError(
                "Installment status changed after confirmation was created. Please start a new confirmation."
            )
        if _money_str(_money_dec(inst["emi_amount"], "emi_amount")) != action.emi_amount:
            raise LoanPaymentConflictError("Installment EMI amount changed. Please start a new confirmation.")

        account = resolve_customer_account_conn(conn, customer_id, action.account_ref)
        if account is None:
            raise LoanPaymentNotFoundError("Source account not found.")
        if str(account.get("status") or "").upper() != "ACTIVE":
            raise LoanPaymentConflictError("Source account is no longer active for debit.")

        current_balance_dec = _money_dec(account["balance"], "balance")
        if _money_str(current_balance_dec) != action.expected_account_balance:
            raise LoanPaymentConflictError(
                "Source account balance changed after confirmation was created. Please start a new confirmation."
            )
        emi_dec = _money_dec(action.emi_amount, "emi_amount")
        if current_balance_dec < emi_dec:
            raise LoanPaymentValidationError("Insufficient balance in the selected source account.")

        # Ensure this installment has not been paid already
        existing_repayment_payment = conn.execute(
            "SELECT 1 FROM loan_repayment_payments WHERE repayment_id = ?",
            (int(inst["repayment_id"]),),
        ).fetchone()
        if existing_repayment_payment is not None:
            raise LoanPaymentConflictError("This installment has already been paid.")

        # 5. Atomic execution: consume confirmation -> deduct balance -> insert transaction -> mark PAID -> record payment -> audit
        consumed = conn.execute(
            """
            UPDATE pending_actions
            SET status = 'executed', action_json = '{}', consumed_at = ?
            WHERE confirmation_id = ? AND status = 'pending'
            """,
            (now_text, conf_str),
        )
        if consumed.rowcount != 1:
            raise PendingActionConflict("Confirmation could not be consumed.")

        new_balance_dec = (current_balance_dec - emi_dec).quantize(QUANT_2, rounding=ROUND_HALF_UP)
        debited = conn.execute(
            """
            UPDATE accounts
            SET balance = ?
            WHERE account_id = ? AND customer_id = ? AND status = 'ACTIVE' AND ROUND(balance, 2) >= ?
            """,
            (float(new_balance_dec), int(account["account_id"]), customer_id, float(emi_dec)),
        )
        if debited.rowcount != 1:
            raise LoanPaymentConflictError("Unable to debit the selected source account.")

        payment_ref = f"VSP-{secrets.token_hex(12).upper()}"
        transaction_ref = f"TR-{secrets.token_hex(24).upper()}"
        now_iso = datetime.now(timezone.utc).isoformat()
        tx_desc = (
            f"EMI #{action.installment_number} repayment for {loan['loan_type']} loan "
            f"{action.loan_ref} (Due {action.due_date})"
        )
        tx_cursor = conn.execute(
            """
            INSERT INTO transactions (
                account_id, transaction_type, amount, merchant, category,
                status, reference_id, transaction_date, description
            )
            VALUES (?, 'DEBIT', ?, ?, 'LOAN_REPAYMENT', 'SUCCESS', ?, ?, ?)
            """,
            (
                int(account["account_id"]),
                float(emi_dec),
                f"VaaniShield {loan['loan_type']} Loan EMI",
                payment_ref,
                now_iso,
                tx_desc,
            ),
        )
        tx_id = int(tx_cursor.lastrowid)

        conn.execute(
            """
            INSERT INTO transaction_public_refs (transaction_ref, transaction_id, created_at)
            VALUES (?, ?, ?)
            """,
            (transaction_ref, tx_id, now_iso),
        )

        updated_repayment = conn.execute(
            """
            UPDATE loan_repayments
            SET status = 'PAID',
                paid_amount = ?,
                paid_at = ?,
                payment_transaction_ref = ?,
                updated_at = ?
            WHERE repayment_id = ? AND status IN ('SCHEDULED', 'OVERDUE') AND paid_at IS NULL
            """,
            (action.emi_amount, now_iso, transaction_ref, now_iso, int(inst["repayment_id"])),
        )
        if updated_repayment.rowcount != 1:
            raise LoanPaymentConflictError("Installment could not be marked as paid.")

        principal_dec = _money_dec(inst["principal_component"], "principal_component")
        current_outstanding_dec = _money_dec(loan.get("outstanding_amount") or "0.00", "outstanding_amount")
        new_outstanding_dec = max(
            Decimal("0.00"),
            (current_outstanding_dec - principal_dec).quantize(QUANT_2, rounding=ROUND_HALF_UP),
        )
        next_unpaid_row = conn.execute(
            """
            SELECT COUNT(*) AS rem_cnt, MIN(due_date) AS next_due
            FROM loan_repayments
            WHERE schedule_id = ? AND status != 'PAID'
            """,
            (int(sched["schedule_id"]),),
        ).fetchone()
        rem_tenure = int(next_unpaid_row["rem_cnt"]) if next_unpaid_row is not None else 0
        next_emi_date = next_unpaid_row["next_due"] if next_unpaid_row is not None else None
        is_loan_fully_paid = rem_tenure == 0 and new_outstanding_dec == Decimal("0.00")
        if is_loan_fully_paid:
            conn.execute(
                """
                UPDATE loans
                SET outstanding_amount = ?,
                    remaining_tenure_months = 0,
                    next_emi_date = NULL,
                    status = 'CLOSED',
                    completion_date = COALESCE(completion_date, ?)
                WHERE loan_id = ?
                """,
                (float(new_outstanding_dec), now_iso, int(loan["loan_id"])),
            )
            conn.execute(
                """
                UPDATE loan_repayment_schedules
                SET schedule_status = 'COMPLETED'
                WHERE schedule_id = ? AND schedule_status = 'ACTIVE'
                """,
                (int(sched["schedule_id"]),),
            )
        else:
            conn.execute(
                """
                UPDATE loans
                SET outstanding_amount = ?,
                    remaining_tenure_months = ?,
                    next_emi_date = ?
                WHERE loan_id = ?
                """,
                (float(new_outstanding_dec), rem_tenure, next_emi_date, int(loan["loan_id"])),
            )

        fingerprint = _request_fingerprint(
            principal.customer_key,
            action.loan_ref,
            action.schedule_ref,
            action.repayment_ref,
            action.account_ref,
            action.emi_amount,
        )
        conn.execute(
            """
            INSERT INTO loan_repayment_payments (
                payment_ref, customer_id, loan_id, schedule_id, repayment_id,
                account_id, transaction_id, transaction_ref, confirmation_id,
                idempotency_key, request_fingerprint, amount, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'SUCCEEDED', ?)
            """,
            (
                payment_ref,
                customer_id,
                int(loan["loan_id"]),
                int(sched["schedule_id"]),
                int(inst["repayment_id"]),
                int(account["account_id"]),
                tx_id,
                transaction_ref,
                conf_str,
                clean_idem_key,
                fingerprint,
                action.emi_amount,
                now_iso,
            ),
        )

        conn.execute(
            """
            INSERT INTO audit_logs (customer_id, action, details)
            VALUES (?, 'LOAN_EMI_PAYMENT_EXECUTED', ?)
            """,
            (
                customer_id,
                json.dumps({
                    "payment_ref": payment_ref,
                    "transaction_ref": transaction_ref,
                    "loan_ref": action.loan_ref,
                    "schedule_ref": action.schedule_ref,
                    "repayment_ref": action.repayment_ref,
                    "account_ref": action.account_ref,
                    "installment_number": action.installment_number,
                    "amount": action.emi_amount,
                }),
            ),
        )

        masked_acc = _mask_account(account.get("account_number"))
        payment_record = {
            "payment_ref": payment_ref,
            "transaction_ref": transaction_ref,
            "loan_ref": action.loan_ref,
            "schedule_ref": action.schedule_ref,
            "repayment_ref": action.repayment_ref,
            "account_ref": action.account_ref,
            "masked_account_number": masked_acc,
            "account_type": account["account_type"],
            "installment_number": action.installment_number,
            "due_date": action.due_date,
            "amount": action.emi_amount,
            "status": "SUCCEEDED",
            "created_at": now_iso,
            "account_balance_after": _money_str(new_balance_dec),
        }
        return {
            "confirmation_id": UUID(conf_str),
            "status": "executed",
            "idempotent_replay": False,
            "payment": payment_record,
            "message": (
                f"EMI #{action.installment_number} payment of ₹{action.emi_amount} succeeded "
                f"from {account['account_type']} {masked_acc}. Transaction Ref: {transaction_ref}."
            ),
        }


def get_emi_payment_result(
    principal: CustomerPrincipal,
    loan_ref: str,
    payment_ref: str,
) -> dict[str, Any]:
    """Retrieve a single verified EMI payment record owned by the authenticated customer."""
    customer_id = _require_customer_id(principal)
    if not isinstance(payment_ref, str) or not _PAYMENT_REF_RE.fullmatch(payment_ref.strip()):
        raise LoanPaymentNotFoundError("Payment not found.")
    with _transaction() as conn:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            raise LoanPaymentNotFoundError("Loan not found.")
        row = conn.execute(
            """
            SELECT p.*, lpr.loan_ref, s.schedule_ref, r.repayment_ref,
                   r.installment_number, r.due_date, apr.account_ref,
                   a.account_number, a.account_type, a.balance AS current_balance
            FROM loan_repayment_payments p
            JOIN loan_public_refs lpr ON lpr.loan_id = p.loan_id
            JOIN loan_repayment_schedules s ON s.schedule_id = p.schedule_id
            JOIN loan_repayments r ON r.repayment_id = p.repayment_id
            JOIN account_public_refs apr ON apr.account_id = p.account_id
            JOIN accounts a ON a.account_id = p.account_id
            WHERE p.customer_id = ? AND p.loan_id = ? AND p.payment_ref = ?
            """,
            (customer_id, int(loan["loan_id"]), payment_ref.strip()),
        ).fetchone()
        if row is None:
            raise LoanPaymentNotFoundError("Payment not found.")
        return _serialize_payment_row(row)


def get_loan_payment_history(
    principal: CustomerPrincipal,
    loan_ref: str,
    *,
    limit: int = 24,
    offset: int = 0,
) -> dict[str, Any]:
    """Retrieve paginated verified EMI payment history for an owned loan."""
    customer_id = _require_customer_id(principal)
    with _transaction() as conn:
        loan = _resolve_customer_loan(conn, customer_id, loan_ref)
        if not loan:
            raise LoanPaymentNotFoundError("Loan not found.")
        total_items = int(
            conn.execute(
                "SELECT COUNT(*) FROM loan_repayment_payments WHERE customer_id = ? AND loan_id = ?",
                (customer_id, int(loan["loan_id"])),
            ).fetchone()[0]
        )
        rows = conn.execute(
            """
            SELECT p.*, lpr.loan_ref, s.schedule_ref, r.repayment_ref,
                   r.installment_number, r.due_date, apr.account_ref,
                   a.account_number, a.account_type, a.balance AS current_balance
            FROM loan_repayment_payments p
            JOIN loan_public_refs lpr ON lpr.loan_id = p.loan_id
            JOIN loan_repayment_schedules s ON s.schedule_id = p.schedule_id
            JOIN loan_repayments r ON r.repayment_id = p.repayment_id
            JOIN account_public_refs apr ON apr.account_id = p.account_id
            JOIN accounts a ON a.account_id = p.account_id
            WHERE p.customer_id = ? AND p.loan_id = ?
            ORDER BY p.created_at DESC, p.payment_id DESC
            LIMIT ? OFFSET ?
            """,
            (customer_id, int(loan["loan_id"]), limit, offset),
        ).fetchall()
        return {
            "loan_ref": loan["loan_ref"],
            "total_items": total_items,
            "limit": limit,
            "offset": offset,
            "items": [_serialize_payment_row(r) for r in rows],
        }

