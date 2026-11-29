"""Principal-scoped synthetic card state transitions. No bank network is contacted."""
import json
import re
from datetime import datetime, timezone

from services import database
from services.customer_support_service import _customer_id
from services.pending_action_service import PendingActionConflict, PendingActionNotFound
from services.notification_service import create_card_security_notification

CARD_OPERATIONS = frozenset({"freeze_card", "unfreeze_card", "block_card"})
CARD_REF = re.compile(r"VSC-[A-F0-9]{24}")


def assert_card_actor(conn, principal):
    _customer_id(principal)
    if conn.execute("SELECT 1 FROM revoked_sessions WHERE session_id = ?", (str(principal.session_id),)).fetchone():
        raise PermissionError("Authentication required.")
    session = conn.execute("SELECT revoked_at FROM auth_sessions WHERE session_id = ?", (str(principal.session_id),)).fetchone()
    if session and session["revoked_at"]:
        raise PermissionError("Authentication required.")


def owned_card(conn, principal, card_ref):
    """Unknown and foreign references have exactly the same safe failure."""
    assert_card_actor(conn, principal)
    if not isinstance(card_ref, str) or not CARD_REF.fullmatch(card_ref):
        raise PendingActionNotFound("Card not found.")
    row = conn.execute("""SELECT c.card_id, c.card_type, c.last_four, c.status,
            c.state_version, c.expiry_date, r.card_ref, a.customer_id
        FROM cards c JOIN accounts a ON a.account_id = c.account_id
        JOIN customers owner ON owner.customer_id = a.customer_id
        JOIN card_public_refs r ON r.card_id = c.card_id
        WHERE owner.customer_key = ? AND r.card_ref = ?""", (principal.customer_key, card_ref)).fetchone()
    if row is None:
        raise PendingActionNotFound("Card not found.")
    return dict(row)


def validate_operation(card, operation, *, allow_expired_incident_block=False):
    if operation not in CARD_OPERATIONS:
        raise PendingActionConflict("Unsupported card operation.")
    if card["status"] == "EXPIRED" and operation == "block_card" and allow_expired_incident_block:
        return
    if card["status"] not in {"ACTIVE", "FROZEN", "BLOCKED"}:
        raise PendingActionConflict("This card's status does not support this operation.")
    if card["status"] == "BLOCKED":
        raise PendingActionConflict("Card is permanently blocked. It cannot be frozen or reactivated.")


def apply_confirmed_operation(conn, principal, action, confirmation_id):
    """Trusted pending-action dispatch only; transition/audit/notification share its transaction."""
    card = owned_card(conn, principal, action.card_ref)
    validate_operation(card, action.action_type,allow_expired_incident_block=action.incident_category in {"LOST","STOLEN"})
    if card["state_version"] != action.state_version or card["status"] != action.expected_status:
        raise PendingActionConflict("Card status changed after this proposal. Review it and request a new confirmation.")
    target = {"freeze_card": "FROZEN", "unfreeze_card": "ACTIVE", "block_card": "BLOCKED"}[action.action_type]
    changed = card["status"] != target
    now = datetime.now(timezone.utc).isoformat()
    if changed:
        updated = conn.execute("""UPDATE cards SET status = ?, state_version = state_version + 1
            WHERE card_id = ? AND state_version = ? AND status = ?""",
            (target, card["card_id"], action.state_version, action.expected_status))
        if updated.rowcount != 1:
            raise PendingActionConflict("Card status changed. Request a new confirmation.")
        event = {"freeze_card": "CARD_FROZEN", "unfreeze_card": "CARD_UNFROZEN", "block_card": "CARD_BLOCK_CONFIRMED"}[action.action_type]
        details = {"card_ref": action.card_ref, "operation": action.action_type,
                   "previous_state": card["status"], "new_state": target, "timestamp": now,
                   "actor": principal.customer_key, "outcome": "succeeded", "confirmation_id": str(confirmation_id)}
        conn.execute("INSERT INTO audit_logs (customer_id, action, details) VALUES (?, ?, ?)",
                     (card["customer_id"], event, json.dumps(details, separators=(",", ":"))))
        notified = create_card_security_notification(principal.customer_key,
            card_ref=action.card_ref, last_four=card["last_four"], card_type=card["card_type"],
            action={"FROZEN": "FROZEN", "ACTIVE": "UNFROZEN", "BLOCKED": "BLOCKED"}[target],
            event_ref=f"card-operation-{confirmation_id}", conn=conn)
        if not notified:
            raise PendingActionConflict("The card notification could not be recorded. No change was made.")
    description = {"FROZEN": "temporarily frozen", "ACTIVE": "active", "BLOCKED": "permanently blocked"}[target]
    return {"card_ref": action.card_ref, "card_type": card["card_type"], "last_four": card["last_four"],
            "status": target, "previous_status": card["status"], "changed": changed,
            "operation": action.action_type, "confirmation_id": str(confirmation_id), "success": True,
            "message": f"Card ending {card['last_four']} is {'now' if changed else 'already'} {description}."}
