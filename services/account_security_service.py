"""Principal-scoped synthetic account security & lifecycle management.

IMPORTANT: All account freeze/unfreeze operations in this module are VaaniShield
synthetic/demo account controls. No real bank network or core-banking system is contacted.
Permanent account closure is explicitly out of scope and blocked.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import ValidationError

from backend.api_models import (
    AccountOperationAction,
    ConfirmationResponse,
    PendingAction,
    ToolExecutionResult,
)
from services.banking_service import ensure_account_public_refs
from services.database import get_connection
from services.principal import CustomerPrincipal

ACCOUNT_REF_RE = re.compile(r"^VSA-[A-F0-9]{24}$")
SUPPORTED_STATUSES = frozenset({"ACTIVE", "FROZEN"})
ACCOUNT_OPERATIONS = frozenset({"freeze_account", "unfreeze_account"})
DEFAULT_CONFIRMATION_TTL_SECONDS = 180


class AccountSecurityError(ValueError):
    """Base conflict/validation error for account security operations."""


class AccountSecurityNotFound(LookupError):
    """Raised when an account or confirmation cannot be found for the principal."""


class AccountSecurityConflict(AccountSecurityError):
    """Raised when an account state, confirmation, or concurrency rule is violated."""


class AccountSecurityValidationError(AccountSecurityError):
    """Raised when an account security input (e.g. reason) is invalid."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_timestamp(raw: str) -> datetime:
    parsed = datetime.fromisoformat(str(raw))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _mask_account_number(raw: str | None) -> str:
    text = str(raw or "")
    return f"••••{text[-4:]}" if text else "••••"


@contextmanager
def _transaction():
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _assert_actor(conn, principal: CustomerPrincipal) -> int:
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= _now():
        raise PermissionError("Authentication required.")
    if conn.execute(
        "SELECT 1 FROM revoked_sessions WHERE session_id = ?",
        (str(principal.session_id),),
    ).fetchone():
        raise PermissionError("Authentication required.")
    session = conn.execute(
        "SELECT revoked_at FROM auth_sessions WHERE session_id = ?",
        (str(principal.session_id),),
    ).fetchone()
    if session and session["revoked_at"]:
        raise PermissionError("Authentication required.")
    row = conn.execute(
        "SELECT customer_id FROM customers WHERE customer_key = ?",
        (principal.customer_key,),
    ).fetchone()
    if row is None:
        raise AccountSecurityNotFound("Customer profile not found.")
    return int(row["customer_id"])


def owned_account(conn, principal: CustomerPrincipal, account_ref: str) -> dict:
    """Resolve account_ref strictly for the authenticated customer.

    Unknown and foreign references raise the exact same AccountSecurityNotFound error.
    """
    customer_id = _assert_actor(conn, principal)
    if not isinstance(account_ref, str) or not ACCOUNT_REF_RE.fullmatch(account_ref):
        raise AccountSecurityNotFound("Account not found.")
    ensure_account_public_refs(conn, customer_id)
    row = conn.execute(
        """
        SELECT a.account_id, a.customer_id, a.account_number, a.account_type,
               a.balance, a.status, COALESCE(a.state_version, 0) AS state_version,
               a.status_updated_at, a.status_reason, r.account_ref
        FROM accounts a
        JOIN customers c ON c.customer_id = a.customer_id
        JOIN account_public_refs r ON r.account_id = a.account_id
        WHERE c.customer_key = ? AND r.account_ref = ?
        """,
        (principal.customer_key, account_ref),
    ).fetchone()
    if row is None:
        raise AccountSecurityNotFound("Account not found.")
    return dict(row)


def _validate_reason(reason: str | None) -> str:
    raw = str(reason or "")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise AccountSecurityValidationError("Reason contains invalid control characters.")
    cleaned = re.sub(r"\s+", " ", raw).strip()
    if len(cleaned) < 5:
        raise AccountSecurityValidationError("Please provide a reason of at least 5 characters.")
    if len(cleaned) > 240:
        raise AccountSecurityValidationError("Reason must be at most 240 characters.")
    return cleaned


def _validate_operation_for_account(account: dict, operation: str) -> None:
    if operation not in ACCOUNT_OPERATIONS:
        raise AccountSecurityConflict("Unsupported account security operation.")
    status = str(account.get("status") or "").upper()
    if status not in SUPPORTED_STATUSES:
        raise AccountSecurityConflict(f"Account status '{status}' does not support this operation.")
    if operation == "freeze_account" and status == "FROZEN":
        raise AccountSecurityConflict("Account is already frozen.")
    if operation == "unfreeze_account" and status == "ACTIVE":
        raise AccountSecurityConflict("Account is already active.")


def _clear_expired_payloads(conn, now_text: str) -> None:
    conn.execute(
        "UPDATE pending_actions SET status = 'expired', action_json = '{}' "
        "WHERE status = 'pending' AND expires_at <= ?",
        (now_text,),
    )


def _record_audit_row(
    conn,
    *,
    customer_id: int,
    customer_key: str,
    account_ref: str,
    operation: str,
    previous_status: str | None,
    new_status: str | None,
    reason: str | None,
    verification_method: str,
    outcome: str,
    error_code: str | None = None,
    created_at: str | None = None,
) -> str:
    audit_id = f"VSAA-{uuid4().hex[:24].upper()}"
    conn.execute(
        """
        INSERT INTO account_security_audit_logs (
            audit_id, customer_id, customer_key, account_ref, operation,
            previous_status, new_status, reason, actor_type, verification_method,
            outcome, error_code, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'customer', ?, ?, ?, ?)
        """,
        (
            audit_id,
            customer_id,
            customer_key,
            account_ref,
            operation,
            previous_status,
            new_status,
            reason,
            verification_method,
            outcome,
            error_code,
            created_at or _timestamp(_now()),
        ),
    )
    return audit_id


def _record_failed_attempt_safe(
    principal: CustomerPrincipal,
    account_ref: str,
    operation: str,
    *,
    verification_method: str,
    outcome: str = "failed",
    error_code: str,
    reason: str | None = None,
) -> None:
    """Persist failed security audit only when principal owns account_ref."""
    try:
        with _transaction() as conn:
            acct = owned_account(conn, principal, account_ref)
            op_label = {"freeze_account": "FREEZE", "unfreeze_account": "UNFREEZE"}.get(operation, "FREEZE")
            _record_audit_row(
                conn,
                customer_id=acct["customer_id"],
                customer_key=principal.customer_key,
                account_ref=acct["account_ref"],
                operation=op_label,
                previous_status=acct["status"],
                new_status=acct["status"],
                reason=reason[:240] if reason else None,
                verification_method=verification_method,
                outcome=outcome,
                error_code=error_code,
            )
    except (PermissionError, AccountSecurityNotFound):
        # Never leak foreign account existence or fail on unauthenticated requests.
        return


def _proposal_summary(account: dict, operation: str, reason: str) -> str:
    masked = _mask_account_number(account.get("account_number"))
    acct_type = str(account.get("account_type") or "Account").title()
    if operation == "freeze_account":
        return (
            f"Freeze synthetic {acct_type} account ({masked}, {account['account_ref']})? "
            f"Reason: {reason}. While frozen, this demo account is marked FROZEN and can be "
            f"unfrozen later with separate confirmation. This is a VaaniShield synthetic/demo "
            f"control and does not affect any real bank account. Confirm to proceed."
        )
    return (
        f"Unfreeze synthetic {acct_type} account ({masked}, {account['account_ref']})? "
        f"Reason: {reason}. This restores the demo account status to ACTIVE. This is a "
        f"VaaniShield synthetic/demo control and does not affect any real bank account. Confirm to proceed."
    )


def request_account_status_change(
    principal: CustomerPrincipal,
    account_ref: str,
    operation: str,
    reason: str,
    *,
    conversation_id: UUID | str | None = None,
    original_turn_id: UUID | str | None = None,
    ttl_seconds: int = DEFAULT_CONFIRMATION_TTL_SECONDS,
) -> PendingAction | dict:
    """Create a short-lived, customer- and context-bound confirmation proposal."""
    cleaned_reason = _validate_reason(reason)
    now = _now()
    now_text = _timestamp(now)
    expires_at = now + timedelta(seconds=max(30, min(int(ttl_seconds), 600)))
    confirmation_id = uuid4()
    context = "account_dashboard"
    conv_str: str | None = None
    turn_str: str | None = None

    if conversation_id is not None or original_turn_id is not None:
        try:
            conv_str = str(UUID(str(conversation_id)))
            turn_str = str(UUID(str(original_turn_id)))
        except (ValueError, TypeError, AttributeError):
            raise AccountSecurityNotFound("Confirmation context not found.") from None
        context = f"conversation:{conv_str}:{turn_str}"

    with _transaction() as conn:
        account = owned_account(conn, principal, account_ref)
        _validate_operation_for_account(account, operation)

        if conv_str is not None:
            origin = conn.execute(
                """
                SELECT 1 FROM conversations c
                JOIN conversation_turns t ON t.conversation_id = c.conversation_id
                WHERE c.customer_key = ? AND c.conversation_id = ? AND t.turn_id = ?
                  AND t.role = 'user' AND t.deleted_at IS NULL
                """,
                (principal.customer_key, conv_str, turn_str),
            ).fetchone()
            if origin is None:
                raise AccountSecurityNotFound("Confirmation context not found.")

        action = AccountOperationAction(
            action_type=operation,
            account_ref=account_ref,
            expected_status=account["status"],
            state_version=account["state_version"],
            reason=cleaned_reason,
        )
        encoded = action.model_dump_json()
        _clear_expired_payloads(conn, now_text)

        scope_column = "conversation_id" if conv_str is not None else "action_context"
        previous = conn.execute(
            f"""
            SELECT confirmation_id, action_json, expires_at, action_context
            FROM pending_actions
            WHERE customer_key = ? AND session_id = ? AND {scope_column} = ?
              AND status = 'pending' AND action_type IN ('freeze_account', 'unfreeze_account')
            """,
            (principal.customer_key, str(principal.session_id), conv_str if conv_str is not None else context),
        ).fetchall()
        for row in previous:
            data = json.loads(row["action_json"])
            if data.get("account_ref") != account_ref:
                continue
            if conv_str and row["action_context"] == context and row["action_json"] == encoded:
                return PendingAction(
                    confirmation_id=UUID(row["confirmation_id"]),
                    conversation_id=UUID(conv_str),
                    original_turn_id=UUID(turn_str),
                    summary=_proposal_summary(account, operation, cleaned_reason),
                    action=action,
                    expires_at=_parse_timestamp(row["expires_at"]),
                )
            conn.execute(
                "UPDATE pending_actions SET status = 'declined', action_json = '{}', consumed_at = ? "
                "WHERE confirmation_id = ?",
                (now_text, row["confirmation_id"]),
            )

        conn.execute(
            """
            INSERT INTO pending_actions (
                confirmation_id, customer_key, session_id, conversation_id,
                original_turn_id, action_type, action_json, status,
                created_at, expires_at, action_context
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                str(confirmation_id),
                principal.customer_key,
                str(principal.session_id),
                conv_str,
                turn_str,
                operation,
                encoded,
                now_text,
                _timestamp(expires_at),
                context,
            ),
        )

    summary = _proposal_summary(account, operation, cleaned_reason)
    if conv_str is not None:
        return PendingAction(
            confirmation_id=confirmation_id,
            conversation_id=UUID(conv_str),
            original_turn_id=UUID(turn_str),
            summary=summary,
            action=action,
            expires_at=expires_at,
        )
    target_status = "FROZEN" if operation == "freeze_account" else "ACTIVE"
    return {
        "confirmation_id": str(confirmation_id),
        "account_ref": account_ref,
        "account_type": account["account_type"],
        "account_number": _mask_account_number(account["account_number"]),
        "status": account["status"],
        "target_status": target_status,
        "operation": operation,
        "reason": cleaned_reason,
        "expires_at": _timestamp(expires_at),
        "is_synthetic_demo": True,
        "message": summary,
    }


def confirm_account_status_change(
    principal: CustomerPrincipal,
    confirmation_id: UUID | str,
    *,
    account_ref: str,
    operation: str,
    confirmed: bool,
    conversation_id: UUID | str | None = None,
    original_turn_id: UUID | str | None = None,
    verification_method: str = "authenticated_confirmation_token",
) -> ConfirmationResponse:
    """Atomically validate, consume confirmation token, mutate account status, and write audit."""
    conf_id = str(confirmation_id)
    now = _now()
    now_text = _timestamp(now)
    conv_str = str(conversation_id) if conversation_id is not None else None
    turn_str = str(original_turn_id) if original_turn_id is not None else None
    expected_context = f"conversation:{conv_str}:{turn_str}" if conv_str is not None else "account_dashboard"
    op_label = {"freeze_account": "FREEZE", "unfreeze_account": "UNFREEZE"}.get(operation, "FREEZE")

    try:
        with _transaction() as conn:
            account = owned_account(conn, principal, account_ref)

            row = conn.execute(
                "SELECT * FROM pending_actions WHERE confirmation_id = ?",
                (conf_id,),
            ).fetchone()
            if (
                row is None
                or row["customer_key"] != principal.customer_key
                or row["session_id"] != str(principal.session_id)
            ):
                raise AccountSecurityNotFound("Confirmation not found.")

            if row["action_context"] != expected_context or row["action_type"] != operation:
                raise AccountSecurityConflict("Confirmation context or operation does not match.")

            if row["status"] == "expired":
                return ConfirmationResponse(confirmation_id=UUID(conf_id), status="expired")
            if row["status"] != "pending":
                raise AccountSecurityConflict("Confirmation has already been used or cancelled.")

            if _parse_timestamp(row["expires_at"]) <= now:
                conn.execute(
                    "UPDATE pending_actions SET status = 'expired', action_json = '{}', "
                    "consumed_at = COALESCE(consumed_at, ?) WHERE confirmation_id = ?",
                    (now_text, conf_id),
                )
                return ConfirmationResponse(confirmation_id=UUID(conf_id), status="expired")

            try:
                action = AccountOperationAction.model_validate_json(row["action_json"])
            except ValidationError:
                raise AccountSecurityConflict("The stored account action is invalid.") from None

            if action.account_ref != account_ref or action.action_type != operation:
                raise AccountSecurityConflict("Confirmation account or operation does not match.")

            if conv_str is not None:
                origin = conn.execute(
                    """
                    SELECT 1 FROM conversation_turns t
                    JOIN conversations c ON c.conversation_id = t.conversation_id
                    WHERE t.turn_id = ? AND c.conversation_id = ?
                      AND c.customer_key = ? AND t.role = 'user' AND t.deleted_at IS NULL
                    """,
                    (turn_str, conv_str, principal.customer_key),
                ).fetchone()
                if origin is None:
                    raise AccountSecurityConflict("Originating customer turn is no longer valid.")

            if not confirmed:
                consumed = conn.execute(
                    "UPDATE pending_actions SET status = 'declined', action_json = '{}', consumed_at = ? "
                    "WHERE confirmation_id = ? AND status = 'pending'",
                    (now_text, conf_id),
                )
                if consumed.rowcount != 1:
                    raise AccountSecurityConflict("Confirmation has already been used or cancelled.")
                audit_id = _record_audit_row(
                    conn,
                    customer_id=account["customer_id"],
                    customer_key=principal.customer_key,
                    account_ref=account_ref,
                    operation=op_label,
                    previous_status=account["status"],
                    new_status=account["status"],
                    reason=action.reason,
                    verification_method=verification_method,
                    outcome="declined",
                    created_at=now_text,
                )
                return ConfirmationResponse(
                    confirmation_id=UUID(conf_id),
                    status="declined",
                    action_result=ToolExecutionResult(
                        tool_call_id=UUID(conf_id),
                        tool_name=operation,
                        status="succeeded",
                        summary="Account security action cancelled. No change was made.",
                        data={
                            "account_ref": account_ref,
                            "account_type": account["account_type"],
                            "account_number": _mask_account_number(account["account_number"]),
                            "status": account["status"],
                            "previous_status": account["status"],
                            "changed": False,
                            "operation": operation,
                            "confirmation_id": conf_id,
                            "audit_ref": audit_id,
                            "success": False,
                            "is_synthetic_demo": True,
                            "message": "Account operation cancelled. No change was made.",
                        },
                    ),
                )

            _validate_operation_for_account(account, operation)
            if (
                account["state_version"] != action.state_version
                or account["status"] != action.expected_status
            ):
                raise AccountSecurityConflict(
                    "Account status changed after this proposal. Request a new confirmation."
                )

            target_status = "FROZEN" if operation == "freeze_account" else "ACTIVE"
            updated = conn.execute(
                """
                UPDATE accounts
                SET status = ?, state_version = state_version + 1,
                    status_updated_at = ?, status_reason = ?
                WHERE account_id = ? AND state_version = ? AND status = ?
                """,
                (
                    target_status,
                    now_text,
                    action.reason,
                    account["account_id"],
                    action.state_version,
                    action.expected_status,
                ),
            )
            if updated.rowcount != 1:
                raise AccountSecurityConflict(
                    "Account status changed concurrently. Request a new confirmation."
                )

            consumed = conn.execute(
                "UPDATE pending_actions SET status = 'executed', action_json = '{}', consumed_at = ? "
                "WHERE confirmation_id = ? AND status = 'pending'",
                (now_text, conf_id),
            )
            if consumed.rowcount != 1:
                raise AccountSecurityConflict("Confirmation has already been used or cancelled.")

            audit_id = _record_audit_row(
                conn,
                customer_id=account["customer_id"],
                customer_key=principal.customer_key,
                account_ref=account_ref,
                operation=op_label,
                previous_status=account["status"],
                new_status=target_status,
                reason=action.reason,
                verification_method=verification_method,
                outcome="succeeded",
                created_at=now_text,
            )

            masked = _mask_account_number(account["account_number"])
            state_desc = "frozen" if target_status == "FROZEN" else "active"
            msg = (
                f"Synthetic {account['account_type'].title()} account ({masked}, {account_ref}) is now "
                f"{state_desc} (audit ref: {audit_id}). This is a VaaniShield demo control; no real "
                f"bank account was modified."
            )
            return ConfirmationResponse(
                confirmation_id=UUID(conf_id),
                status="executed",
                action_result=ToolExecutionResult(
                    tool_call_id=UUID(conf_id),
                    tool_name=operation,
                    status="succeeded",
                    summary=msg,
                    data={
                        "account_ref": account_ref,
                        "account_type": account["account_type"],
                        "account_number": masked,
                        "status": target_status,
                        "previous_status": account["status"],
                        "changed": True,
                        "operation": operation,
                        "confirmation_id": conf_id,
                        "audit_ref": audit_id,
                        "success": True,
                        "is_synthetic_demo": True,
                        "message": msg,
                    },
                ),
            )
    except AccountSecurityNotFound:
        _record_failed_attempt_safe(
            principal,
            account_ref,
            operation,
            verification_method=verification_method,
            error_code="CONFIRMATION_NOT_FOUND",
        )
        raise
    except AccountSecurityConflict as exc:
        _record_failed_attempt_safe(
            principal,
            account_ref,
            operation,
            verification_method=verification_method,
            error_code="CONFIRMATION_CONFLICT",
            reason=str(exc),
        )
        raise


def cancel_account_status_change(
    principal: CustomerPrincipal,
    *,
    conversation_id: UUID | str,
    confirmation_id: UUID | str | None = None,
    account_ref: str | None = None,
    operation: str | None = None,
) -> ConfirmationResponse | None:
    """Resolve one owned, session/conversation-bound request, then decline it.

    The existing atomic confirmation consumer serializes cancellation with any
    concurrent confirmation. A newer proposal cannot be cancelled by this read.
    """
    conn = get_connection()
    try:
        conn.execute("PRAGMA query_only=ON")
        _assert_actor(conn, principal)
        rows = conn.execute(
            """SELECT p.* FROM pending_actions p JOIN conversations c
               ON c.conversation_id = p.conversation_id
               WHERE p.customer_key = ? AND p.session_id = ? AND p.conversation_id = ?
                 AND c.customer_key = ?
               ORDER BY p.created_at DESC, p.rowid DESC""",
            (principal.customer_key, str(principal.session_id), str(conversation_id), principal.customer_key),
        ).fetchall()
        if confirmation_id is not None:
            rows = [r for r in rows if r["confirmation_id"] == str(confirmation_id)]
        elif account_ref is None:
            # "Cancel that" refers to the latest proposal, never an older
            # account action hidden behind an unrelated card/support proposal.
            rows = rows[:1]
        selected = None
        for row in rows:
            if row["action_type"] not in ACCOUNT_OPERATIONS:
                continue
            if operation is not None and row["action_type"] != operation:
                continue
            if row["status"] == "declined" and account_ref is None:
                return ConfirmationResponse(confirmation_id=UUID(row["confirmation_id"]), status="declined")
            if row["status"] != "pending":
                continue
            try:
                action = AccountOperationAction.model_validate_json(row["action_json"])
            except ValidationError:
                raise AccountSecurityConflict("The stored account action is invalid.") from None
            if account_ref is not None and action.account_ref != account_ref:
                continue
            selected = (row, action)
            break
    finally:
        conn.close()
    if selected is None:
        return None
    row, action = selected
    return confirm_account_status_change(
        principal, row["confirmation_id"], account_ref=action.account_ref,
        operation=action.action_type, confirmed=False,
        conversation_id=row["conversation_id"], original_turn_id=row["original_turn_id"],
        verification_method="assistant_explicit_cancellation",
    )


def read_security_status(principal: CustomerPrincipal, *, cards=False, conversation_id=None):
    """Read current owned security facts without reference creation or cleanup."""
    conn = get_connection()
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        customer_id = _assert_actor(conn, principal)
        if cards:
            records = conn.execute(
                """SELECT r.card_ref, c.card_type, c.last_four, c.status
                   FROM cards c JOIN accounts a ON a.account_id = c.account_id
                   LEFT JOIN card_public_refs r ON r.card_id = c.card_id
                   WHERE a.customer_id = ? ORDER BY c.card_id""", (customer_id,),
            ).fetchall()
        else:
            records = conn.execute(
                """SELECT r.account_ref, a.account_type, substr(a.account_number, -4) AS last_four, a.status
                   FROM accounts a LEFT JOIN account_public_refs r ON r.account_id = a.account_id
                   WHERE a.customer_id = ? ORDER BY a.account_id""", (customer_id,),
            ).fetchall()
        latest = conn.execute(
            """SELECT p.status, p.expires_at FROM pending_actions p JOIN conversations c
               ON c.conversation_id = p.conversation_id
               WHERE p.customer_key = ? AND p.session_id = ? AND p.conversation_id = ?
                 AND c.customer_key = ? AND p.action_type IN ('freeze_account','unfreeze_account')
               ORDER BY p.created_at DESC, p.rowid DESC LIMIT 1""",
            (principal.customer_key, str(principal.session_id), str(conversation_id), principal.customer_key),
        ).fetchone() if conversation_id is not None and not cards else None
        request_status = latest["status"] if latest else None
        if latest and request_status == "pending" and _parse_timestamp(latest["expires_at"]) <= _now():
            request_status = "expired"
        return {"items": [dict(row) for row in records], "request_status": request_status}
    finally:
        conn.close()


def list_account_security_audit_events(
    principal: CustomerPrincipal,
    *,
    account_ref: str | None = None,
    limit: int = 25,
) -> list[dict]:
    """Return read-only account security audit events scoped to the authenticated customer."""
    safe_limit = max(1, min(int(limit), 100))
    conn = get_connection()
    try:
        _assert_actor(conn, principal)
        if account_ref is not None:
            owned_account(conn, principal, account_ref)
            rows = conn.execute(
                """
                SELECT audit_id, account_ref, operation, previous_status, new_status,
                       reason, actor_type, verification_method, outcome, error_code, created_at
                FROM account_security_audit_logs
                WHERE customer_key = ? AND account_ref = ?
                ORDER BY created_at DESC, audit_id DESC
                LIMIT ?
                """,
                (principal.customer_key, account_ref, safe_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT audit_id, account_ref, operation, previous_status, new_status,
                       reason, actor_type, verification_method, outcome, error_code, created_at
                FROM account_security_audit_logs
                WHERE customer_key = ?
                ORDER BY created_at DESC, audit_id DESC
                LIMIT ?
                """,
                (principal.customer_key, safe_limit),
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()
