"""Short-lived, one-time confirmation for trusted assistant action proposals."""

import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import ValidationError

from backend.api_models import (
    ConfirmationRequest,
    ConfirmationResponse,
    CardOperationAction,
    PendingAction,
    SupportTicketCreateAction,
    ToolExecutionResult,
)
from services import database
from services.conversation_service import ConversationNotFoundError, get_conversation
from services.customer_support_service import (
    SupportCaseError,
    SupportCaseNotFoundError,
    _customer_id,
    create_support_case,
)
from services.principal import CustomerPrincipal


DEFAULT_PENDING_ACTION_TTL_SECONDS = 300
MIN_PENDING_ACTION_TTL_SECONDS = 30
MAX_PENDING_ACTION_TTL_SECONDS = 900


class PendingActionError(ValueError):
    """Base class for safe pending-action errors."""


class PendingActionNotFound(LookupError):
    """The action does not exist or is not owned by this principal."""


class PendingActionConflict(PendingActionError):
    """The action is mismatched, already consumed, or otherwise unusable."""


class PendingActionConfigurationError(PendingActionError):
    """The pending-action TTL configuration is invalid."""


@contextmanager
def _transaction():
    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now():
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _ttl_seconds() -> int:
    configured = os.getenv("VAANISHIELD_PENDING_ACTION_TTL_SECONDS")
    try:
        seconds = int(configured) if configured is not None else DEFAULT_PENDING_ACTION_TTL_SECONDS
    except (TypeError, ValueError):
        raise PendingActionConfigurationError("Pending-action expiry configuration is invalid.") from None
    if not MIN_PENDING_ACTION_TTL_SECONDS <= seconds <= MAX_PENDING_ACTION_TTL_SECONDS:
        raise PendingActionConfigurationError("Pending-action expiry configuration is invalid.")
    return seconds


def _clear_expired_payloads(conn, now_text: str):
    conn.execute(
        """UPDATE pending_actions
           SET status = 'expired', action_json = '{}', consumed_at = COALESCE(consumed_at, ?)
           WHERE status = 'pending' AND expires_at <= ?""",
        (now_text, now_text),
    )


def cleanup_expired_pending_actions():
    """Mark expired actions and erase their proposed ticket content."""
    now_text = _timestamp(_now())
    with _transaction() as conn:
        _clear_expired_payloads(conn, now_text)


def create_pending_action(
    principal: CustomerPrincipal,
    conversation_id: UUID | str,
    original_turn_id: UUID | str,
    action: SupportTicketCreateAction | dict,
) -> PendingAction:
    """Persist a validated support-ticket proposal without creating a ticket."""
    # Reuse the support service's principal validation and server-side stable-key lookup.
    _customer_id(principal)
    try:
        conversation = get_conversation(principal, conversation_id)
    except (ConversationNotFoundError, ValueError):
        raise PendingActionNotFound("Conversation not found.") from None

    try:
        validated_action = (
            action if isinstance(action, SupportTicketCreateAction)
            else SupportTicketCreateAction.model_validate(action)
        )
    except ValidationError as exc:
        raise PendingActionError("The proposed support action is invalid.") from exc
    if validated_action.action_type != "create_support_ticket":
        raise PendingActionError("Unsupported pending action type.")

    ttl = _ttl_seconds()
    now = _now()
    expires_at = now + timedelta(seconds=ttl)
    confirmation_id = uuid4()
    conversation_id = str(conversation["conversation_id"])
    try:
        original_turn_id = str(UUID(str(original_turn_id)))
    except (TypeError, ValueError, AttributeError):
        raise PendingActionNotFound("Originating customer turn not found.") from None
    action_json = json.dumps(
        validated_action.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    summary = f"Create synthetic support ticket: {validated_action.subject}"
    with _transaction() as conn:
        now_text = _timestamp(now)
        _clear_expired_payloads(conn, now_text)
        # Recheck the conversation within the write transaction so pending
        # creation and its ownership binding cannot race with conversation state.
        owner = conn.execute(
            "SELECT 1 FROM conversations WHERE conversation_id = ? AND customer_key = ?",
            (conversation_id, principal.customer_key),
        ).fetchone()
        if owner is None:
            raise PendingActionNotFound("Conversation not found.")
        user_turn = conn.execute(
            "SELECT 1 FROM conversation_turns "
            "WHERE turn_id = ? AND conversation_id = ? AND role = 'user' AND deleted_at IS NULL",
            (original_turn_id, conversation_id),
        ).fetchone()
        if user_turn is None:
            raise PendingActionNotFound("Originating customer turn not found.")
        # One current proposal per conversation. A rerun of the same originating
        # turn reuses its confirmation; editing a draft invalidates older buttons.
        existing = conn.execute(
            "SELECT * FROM pending_actions WHERE customer_key = ? AND session_id = ? "
            "AND conversation_id = ? AND action_type = 'create_support_ticket' AND status = 'pending'",
            (principal.customer_key, str(principal.session_id), conversation_id),
        ).fetchall()
        for previous in existing:
            if previous["original_turn_id"] == original_turn_id and previous["action_json"] == action_json:
                return PendingAction(confirmation_id=UUID(previous["confirmation_id"]),
                    conversation_id=UUID(conversation_id), original_turn_id=UUID(original_turn_id),
                    summary=summary, action=validated_action, expires_at=_parse_timestamp(previous["expires_at"]))
        conn.execute(
            "UPDATE pending_actions SET status = 'declined', action_json = '{}', consumed_at = ? "
            "WHERE customer_key = ? AND session_id = ? AND conversation_id = ? "
            "AND action_type = 'create_support_ticket' AND status = 'pending'",
            (now_text, principal.customer_key, str(principal.session_id), conversation_id),
        )
        conn.execute(
            """INSERT INTO pending_actions
               (confirmation_id, customer_key, session_id, conversation_id,
                original_turn_id, action_type, action_json, status, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, 'create_support_ticket', ?, 'pending', ?, ?)""",
            (
                str(confirmation_id), principal.customer_key, str(principal.session_id),
                conversation_id, original_turn_id, action_json, now_text, _timestamp(expires_at),
            ),
        )
    return PendingAction(
        confirmation_id=confirmation_id,
        conversation_id=UUID(conversation_id),
        original_turn_id=UUID(original_turn_id),
        summary=summary,
        action=validated_action,
        expires_at=expires_at,
    )


def confirm_pending_action(
    principal: CustomerPrincipal,
    confirmation_id: UUID | str,
    request: ConfirmationRequest,
) -> ConfirmationResponse:
    """Confirm, decline, or expire an action atomically with its side effect."""
    if request.action_type == "submit_service_request":
        from services.vaani_agent import service_requests as agent_forms
        from services.vaani_agent.agent import format_execution

        try:
            res = agent_forms.confirm(
                principal, confirmation_id, request_ref=request.request_ref, confirmed=request.confirmed,
            )
        except LookupError as exc:
            raise PendingActionNotFound(str(exc)) from None
        except agent_forms.ServiceRequestError as exc:
            raise PendingActionConflict(str(exc)) from None
        return ConfirmationResponse(
            confirmation_id=UUID(str(confirmation_id)),
            status=res["status"],
            action_result=ToolExecutionResult(
                tool_call_id=UUID(str(confirmation_id)),
                tool_name="submit_service_request",
                status="succeeded" if res["status"] == "executed" else "failed",
                summary=format_execution(res),
                data=res,
            ),
        )
    if request.action_type == "pay_loan_emi":
        from services.loan_payment_service import (
            LoanPaymentConflictError,
            LoanPaymentNotFoundError,
            LoanPaymentValidationError,
            confirm_emi_payment,
        )

        if not request.loan_ref:
            raise PendingActionConflict("Confirmation loan reference does not match.")
        try:
            res = confirm_emi_payment(
                principal,
                confirmation_id,
                loan_ref=request.loan_ref,
                confirmed=request.confirmed,
                idempotency_key=request.idempotency_key or (str(confirmation_id) if request.confirmed else None),
                conversation_id=request.conversation_id,
                original_turn_id=request.original_turn_id,
            )
        except LoanPaymentNotFoundError as exc:
            raise PendingActionNotFound(str(exc)) from None
        except (LoanPaymentConflictError, LoanPaymentValidationError) as exc:
            raise PendingActionConflict(str(exc)) from None
        return ConfirmationResponse(
            confirmation_id=UUID(str(confirmation_id)),
            status=res["status"],
            action_result=ToolExecutionResult(
                tool_call_id=UUID(str(confirmation_id)),
                tool_name="pay_loan_emi",
                status="succeeded" if res["status"] == "executed" else "failed",
                summary=res["message"],
                data=res.get("payment") or {"status": res["status"]},
            )
            if res.get("payment") or res["status"] == "declined"
            else None,
        )
    if request.action_type in {"freeze_account", "unfreeze_account"}:
        from services.account_security_service import (
            AccountSecurityConflict,
            AccountSecurityNotFound,
            confirm_account_status_change,
        )
        if not request.account_ref:
            raise PendingActionConflict("Confirmation account reference does not match.")
        method = f"assistant_confirmation_{request.confirmation_method}"
        try:
            return confirm_account_status_change(
                principal,
                confirmation_id,
                account_ref=request.account_ref,
                operation=request.action_type,
                confirmed=request.confirmed,
                conversation_id=request.conversation_id,
                original_turn_id=request.original_turn_id,
                verification_method=method,
            )
        except AccountSecurityNotFound as exc:
            raise PendingActionNotFound(str(exc)) from None
        except AccountSecurityConflict as exc:
            raise PendingActionConflict(str(exc)) from None
    if request.action_type != "create_support_ticket":
        if not request.card_ref:
            raise PendingActionConflict("Confirmation card reference does not match.")
        return confirm_card_pending_action(
            principal, confirmation_id, card_ref=request.card_ref,
            operation=request.action_type, confirmed=request.confirmed,
            conversation_id=request.conversation_id, original_turn_id=request.original_turn_id,
            address_confirmed=request.address_confirmed,
        )
    _customer_id(principal)
    confirmation_id = str(confirmation_id)
    conversation_id = str(request.conversation_id)
    now = _now()
    now_text = _timestamp(now)

    with _transaction() as conn:
        _clear_expired_payloads(conn, now_text)
        row = conn.execute(
            "SELECT * FROM pending_actions WHERE confirmation_id = ?",
            (confirmation_id,),
        ).fetchone()
        if (
            row is None
            or row["customer_key"] != principal.customer_key
            or row["session_id"] != str(principal.session_id)
        ):
            raise PendingActionNotFound("Confirmation not found.")
        if row["conversation_id"] != conversation_id:
            raise PendingActionConflict("Confirmation context does not match.")
        if row["original_turn_id"] != str(request.original_turn_id):
            raise PendingActionConflict("Confirmation context does not match.")
        if row["action_type"] != request.action_type or row["action_type"] != "create_support_ticket":
            raise PendingActionConflict("Confirmation action type does not match.")

        original_turn = conn.execute(
            "SELECT 1 FROM conversation_turns "
            "WHERE turn_id = ? AND conversation_id = ? AND role = 'user' AND deleted_at IS NULL",
            (row["original_turn_id"], row["conversation_id"]),
        ).fetchone()
        if original_turn is None:
            raise PendingActionConflict("Originating customer turn is no longer valid.")

        if row["status"] == "expired":
            return ConfirmationResponse(
                confirmation_id=UUID(confirmation_id), status="expired"
            )
        if row["status"] == "executed" and row["result_ticket_ref"]:
            ticket = conn.execute(
                "SELECT status FROM support_cases WHERE ticket_ref = ? AND customer_id = "
                "(SELECT customer_id FROM customers WHERE customer_key = ?)",
                (row["result_ticket_ref"], principal.customer_key),
            ).fetchone()
            if ticket is None:
                raise PendingActionConflict("The confirmed ticket is unavailable.")
            return ConfirmationResponse(
                confirmation_id=UUID(confirmation_id), status="executed",
                action_result=ToolExecutionResult(tool_call_id=UUID(confirmation_id),
                    tool_name="create_support_ticket", status="succeeded",
                    summary="Retrieved the previously confirmed support ticket.",
                    data={"ticket_ref": row["result_ticket_ref"], "status": ticket["status"], "is_synthetic_demo": True}),
            )
        if row["status"] != "pending":
            raise PendingActionConflict("Confirmation has already been consumed.")

        expires_at = _parse_timestamp(row["expires_at"])
        if expires_at <= now:
            conn.execute(
                "UPDATE pending_actions SET status = 'expired', action_json = '{}', "
                "consumed_at = COALESCE(consumed_at, ?) WHERE confirmation_id = ?",
                (now_text, confirmation_id),
            )
            return ConfirmationResponse(
                confirmation_id=UUID(confirmation_id), status="expired"
            )

        if not request.confirmed:
            conn.execute(
                "UPDATE pending_actions SET status = 'declined', action_json = '{}', consumed_at = ? "
                "WHERE confirmation_id = ? AND status = 'pending'",
                (now_text, confirmation_id),
            )
            return ConfirmationResponse(
                confirmation_id=UUID(confirmation_id), status="declined"
            )

        try:
            action_data = json.loads(row["action_json"])
            action = SupportTicketCreateAction.model_validate(action_data)
        except (json.JSONDecodeError, ValidationError, TypeError):
            raise PendingActionConflict("The stored confirmation action is invalid.") from None

        # Existing support service revalidates principal and input. Its
        # trusted-connection path shares this transaction, preventing a
        # consumed action without a ticket or duplicate tickets on replay.
        try:
            created = create_support_case(
                principal,
                category=action.category,
                priority=action.priority,
                subject=action.subject,
                description=action.description or "No additional description provided.",
                conversation_id=row["conversation_id"],
                language=action.language,
                _origin="assistant_confirmed",
                _conn=conn,
            )
        except (SupportCaseError, SupportCaseNotFoundError):
            raise PendingActionConflict("The proposed support ticket can no longer be created.") from None

        conn.execute(
            "UPDATE pending_actions SET status = 'executed', action_json = '{}', "
            "consumed_at = ?, result_ticket_ref = ? "
            "WHERE confirmation_id = ? AND status = 'pending'",
            (now_text, created["ticket_ref"], confirmation_id),
        )
        # Close the exact conversation's matching proposal (or active draft) in the
        # same transaction as ticket creation and confirmation consumption.
        conn.execute(
            "UPDATE support_ticket_drafts "
            "SET status = 'submitted', result_ticket_ref = ?, "
            "confirmation_id = COALESCE(confirmation_id, ?), updated_at = ? "
            "WHERE customer_key = ? AND conversation_id = ? "
            "AND (confirmation_id = ? OR status IN ('collecting', 'proposed'))",
            (created["ticket_ref"], confirmation_id, now_text, principal.customer_key,
             conversation_id, confirmation_id),
        )
        result = ToolExecutionResult(
            tool_call_id=UUID(confirmation_id),
            tool_name="create_support_ticket",
            status="succeeded",
            summary="Created the confirmed synthetic support ticket.",
            data={
                "ticket_ref": created["ticket_ref"],
                "status": created["status"],
                "is_synthetic_demo": True,
            },
        )
        return ConfirmationResponse(
            confirmation_id=UUID(confirmation_id),
            status="executed",
            action_result=result,
        )


def create_card_pending_action(principal, card_ref, operation, *, conversation_id=None, original_turn_id=None,
                               incident_category=None, replacement_ref=None):
    """Use the existing pending-action lifecycle for both dashboard and chat proposals."""
    from services.card_operations import owned_card, validate_operation
    _customer_id(principal)
    now = _now()
    confirmation_id = uuid4()
    context = "card_dashboard"
    if conversation_id is not None or original_turn_id is not None:
        try:
            conversation_id = str(UUID(str(conversation_id)))
            original_turn_id = str(UUID(str(original_turn_id)))
        except (ValueError, TypeError, AttributeError):
            raise PendingActionNotFound("Confirmation context not found.") from None
        context = f"conversation:{conversation_id}:{original_turn_id}"
    with _transaction() as conn:
        card = owned_card(conn, principal, card_ref)
        from services.card_workflows import WORKFLOW_OPERATIONS, prepare_action, record_proposal
        if operation not in WORKFLOW_OPERATIONS:
            validate_operation(card, operation,allow_expired_incident_block=incident_category in {"LOST","STOLEN"})
        extra = prepare_action(conn, principal, card, operation, incident_category, replacement_ref) if (
            incident_category or operation in WORKFLOW_OPERATIONS) else {}
        if conversation_id:
            origin = conn.execute("""SELECT 1 FROM conversations c
                JOIN conversation_turns t ON t.conversation_id = c.conversation_id
                WHERE c.customer_key = ? AND c.conversation_id = ? AND t.turn_id = ?
                AND t.role = 'user' AND t.deleted_at IS NULL""",
                (principal.customer_key, conversation_id, original_turn_id)).fetchone()
            if not origin:
                raise PendingActionNotFound("Confirmation context not found.")
        action = CardOperationAction(action_type=operation, card_ref=card_ref,
                                     expected_status=card["status"], state_version=card["state_version"], **extra)
        encoded = action.model_dump_json()
        now_text = _timestamp(now)
        _clear_expired_payloads(conn, now_text)
        previous = conn.execute("""SELECT confirmation_id, action_json, expires_at FROM pending_actions
            WHERE customer_key = ? AND session_id = ? AND action_context = ? AND status = 'pending'
            AND action_type != 'create_support_ticket'""",
            (principal.customer_key, str(principal.session_id), context)).fetchall()
        for row in previous:
            data = json.loads(row["action_json"])
            if data.get("card_ref") != card_ref:
                continue
            if conversation_id and row["action_json"] == encoded:
                return PendingAction(confirmation_id=UUID(row["confirmation_id"]), conversation_id=UUID(conversation_id),
                    original_turn_id=UUID(original_turn_id), summary=card_proposal_summary(card, operation, action),
                    action=action, expires_at=_parse_timestamp(row["expires_at"]))
            conn.execute("UPDATE pending_actions SET status = 'declined', action_json = '{}', consumed_at = ? WHERE confirmation_id = ?",
                         (now_text, row["confirmation_id"]))
        expires_at = now + timedelta(seconds=_ttl_seconds())
        conn.execute("""INSERT INTO pending_actions (confirmation_id,customer_key,session_id,conversation_id,
            original_turn_id,action_type,action_json,status,created_at,expires_at,action_context)
            VALUES (?,?,?,?,?,?,?,'pending',?,?,?)""",
            (str(confirmation_id),principal.customer_key,str(principal.session_id),conversation_id,
             original_turn_id,operation,encoded,now_text,_timestamp(expires_at),context))
        record_proposal(conn, principal, card, action, confirmation_id)
    if conversation_id:
        return PendingAction(confirmation_id=confirmation_id, conversation_id=UUID(conversation_id),
            original_turn_id=UUID(original_turn_id), summary=card_proposal_summary(card, operation, action),
            action=action, expires_at=expires_at)
    workflow_extra = {"operation": operation, "replacement_ref": action.replacement_ref,
        "incident_ref": action.incident_ref, "requires_address_confirmation": operation == "submit_card_replacement"} if (
            incident_category or operation in WORKFLOW_OPERATIONS) else {}
    return {"confirmation_id": str(confirmation_id), "card_ref": card_ref, "card_type": card["card_type"],
            "last_four": card["last_four"], "status": card["status"], "expires_at": _timestamp(expires_at),
            "message": card_proposal_summary(card, operation, action), **workflow_extra}


def card_proposal_summary(card, operation, action=None):
    from services.card_workflows import WORKFLOW_OPERATIONS, proposal_summary
    if action and (action.incident_category or operation in WORKFLOW_OPERATIONS):
        return proposal_summary(card, action)
    label = {"freeze_card": "Temporarily freeze", "unfreeze_card": "Unfreeze", "block_card": "Permanently block"}[operation]
    notice = " This is permanent and cannot be undone here." if operation == "block_card" else " Temporary freezing can be reversed with a separately confirmed unfreeze."
    return f"{label} {card['card_type'].lower()} card ending {card['last_four']}?{notice} No change has been made. Confirm to proceed."


def confirm_card_pending_action(principal, confirmation_id, *, card_ref, operation, confirmed,
                                conversation_id=None, original_turn_id=None, address_confirmed=False, replacement_ref=None):
    from services.card_operations import owned_card, apply_confirmed_operation
    _customer_id(principal)
    with _transaction() as conn:
        card = owned_card(conn, principal, card_ref)
        now_text = _timestamp(_now())
        _clear_expired_payloads(conn, now_text)
        row = conn.execute("SELECT * FROM pending_actions WHERE confirmation_id = ?", (str(confirmation_id),)).fetchone()
        if row is None or row["customer_key"] != principal.customer_key or row["session_id"] != str(principal.session_id):
            raise PendingActionNotFound("Confirmation not found.")
        context = f"conversation:{conversation_id}:{original_turn_id}" if conversation_id is not None else "card_dashboard"
        if row["action_context"] != context or row["action_type"] != operation:
            raise PendingActionConflict("Confirmation context or operation does not match.")
        if row["status"] == "expired":
            return ConfirmationResponse(confirmation_id=UUID(str(confirmation_id)), status="expired")
        if row["status"] != "pending":
            raise PendingActionConflict("Confirmation has already been used or cancelled.")
        try:
            action = CardOperationAction.model_validate_json(row["action_json"])
        except ValidationError:
            raise PendingActionConflict("The stored card action is invalid.") from None
        if action.card_ref != card_ref or action.action_type != operation:
            raise PendingActionConflict("Confirmation card or operation does not match.")
        if replacement_ref is not None and action.replacement_ref != replacement_ref:
            raise PendingActionConflict("Confirmation replacement does not match.")
        if conversation_id:
            origin = conn.execute("""SELECT 1 FROM conversation_turns t JOIN conversations c
                ON c.conversation_id = t.conversation_id WHERE t.turn_id = ? AND c.conversation_id = ?
                AND c.customer_key = ? AND t.role = 'user' AND t.deleted_at IS NULL""",
                (str(original_turn_id),str(conversation_id),principal.customer_key)).fetchone()
            if not origin:
                raise PendingActionConflict("Originating customer turn is no longer valid.")
        from services.card_workflows import WORKFLOW_OPERATIONS, apply_action, record_incident, decline_action
        result = None
        if confirmed:
            if operation in WORKFLOW_OPERATIONS:
                result = apply_action(conn, principal, card, action, confirmation_id, address_confirmed=address_confirmed)
            else:
                result = apply_confirmed_operation(conn, principal, action, confirmation_id)
                if action.incident_category:
                    result = record_incident(conn, principal, card, action, confirmation_id, result)
        else:
            decline_action(conn, principal, card, action, confirmation_id)
        status = "executed" if confirmed else "declined"
        conn.execute("UPDATE pending_actions SET status = ?, action_json = '{}', consumed_at = ? WHERE confirmation_id = ? AND status = 'pending'",
                     (status,now_text,str(confirmation_id)))
        return ConfirmationResponse(confirmation_id=UUID(str(confirmation_id)), status=status,
            action_result=ToolExecutionResult(tool_call_id=UUID(str(confirmation_id)), tool_name=operation,
                status="succeeded", summary=result["message"], data=result) if result else None)
