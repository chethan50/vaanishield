"""Owner-scoped incidents and synthetic replacements; confirmation is shared with card operations."""
import calendar
import hashlib
import json
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import ValidationError
from backend.api_models import DeliveryAddress
from services import database
from services.card_operations import assert_card_actor, owned_card
from services.notification_service import create_card_workflow_notification
from services.pending_action_service import (
    PendingActionConflict, PendingActionNotFound, _transaction, create_card_pending_action,
)

CATEGORIES = frozenset({"LOST", "STOLEN", "DAMAGED", "EXPIRED"})
WORKFLOW_OPERATIONS = frozenset({"report_card_incident", "submit_card_replacement", "cancel_card_replacement",
    "approve_card_replacement", "dispatch_card_replacement", "deliver_card_replacement", "reject_card_replacement"})
TRANSITIONS = {
    "submit_card_replacement": ({"PENDING_CONFIRMATION"}, "REQUESTED"),
    "cancel_card_replacement": ({"DRAFT", "PENDING_CONFIRMATION", "REQUESTED", "APPROVED"}, "CANCELLED"),
    "approve_card_replacement": ({"REQUESTED"}, "APPROVED"),
    "dispatch_card_replacement": ({"APPROVED"}, "DISPATCHED"),
    "deliver_card_replacement": ({"DISPATCHED"}, "DELIVERED"),
    "reject_card_replacement": ({"REQUESTED", "APPROVED"}, "REJECTED"),
}
EVENTS = {"REQUESTED":"REPLACEMENT_REQUESTED", "APPROVED":"REPLACEMENT_APPROVED_SYNTHETIC",
    "DISPATCHED":"REPLACEMENT_DISPATCHED_SIMULATED", "DELIVERED":"REPLACEMENT_DELIVERED_SIMULATED",
    "REJECTED":"REPLACEMENT_REJECTED", "CANCELLED":"REPLACEMENT_CANCELLED"}


_CARD_CREDIT_RE = re.compile(r"\bcredit\b|क्रेडिट|ಕ್ರೆಡಿಟ್", re.I)
_CARD_DEBIT_RE = re.compile(r"\bdebit\b|डेबिट|ಡೆಬಿಟ್", re.I)
_CARD_ACTION_CLAUSE_RE = re.compile(
    r"\b(?:lost|stolen|damaged|broken|expired|replace|replacement|block|freeze|unfreeze|unblock|incident)\b|"
    r"ಕಳೆದು|ಕಳವು|ಹಾಳಾ|ಕ್ಷತಿಗ್ರಸ್ತ|ಬದಲಿ|ಬ್ಲಾಕ್|ಫ್ರೀಜ್|खो(?:या|गया)?|चोरी|क्षतिग्रस्त|प्रतिस्थापन|ब्लॉक|फ्री[जज़]",
    re.I,
)


def resolve_requested_card_type(text: str) -> str | None:
    """Resolve DEBIT vs CREDIT strictly from the action/incident clause without biasing CREDIT over DEBIT."""
    raw = str(text or "").strip()
    if not raw:
        return None
    clauses = [part.strip() for part in re.split(r"[.!?;\n]+", raw) if part.strip()]
    action_clauses = [part for part in clauses if _CARD_ACTION_CLAUSE_RE.search(part)]
    for scope in (action_clauses, [raw]):
        if not scope:
            continue
        joined = " ".join(scope)
        has_credit = bool(_CARD_CREDIT_RE.search(joined))
        has_debit = bool(_CARD_DEBIT_RE.search(joined))
        if has_debit and not has_credit:
            return "DEBIT"
        if has_credit and not has_debit:
            return "CREDIT"
        if has_debit and has_credit and scope is action_clauses:
            # Ambiguous inside the action clause itself; ask the customer to choose explicitly.
            return None
    return None


def _now():
    return datetime.now(timezone.utc).isoformat()


def _ref(prefix):
    return prefix + "-" + secrets.token_hex(12).upper()


def _audit(conn, principal, card, event, previous, current, *, reference, outcome="succeeded", confirmation_id=None):
    details = {"reference":reference, "card_ref":card["card_ref"], "actor":principal.customer_key,
        "operation":event, "previous_state":previous, "new_state":current, "outcome":outcome,
        "timestamp":_now(), "confirmation_id":str(confirmation_id) if confirmation_id else None}
    conn.execute("INSERT INTO audit_logs(customer_id,action,details) VALUES(?,?,?)",
        (card["customer_id"],event,json.dumps(details,separators=(",", ":"))))


def _notify(conn, principal, reference, event, message, confirmation_id):
    # Same notification store and security category as existing card controls.
    if not create_card_workflow_notification(principal.customer_key,reference,event,message,confirmation_id,conn=conn):
        raise PendingActionConflict("The workflow notification could not be recorded. No change was made.")


def expired_card(card):
    if card["status"] == "EXPIRED":
        return True
    raw=str(card.get("expiry_date") or "").strip()
    try:
        if re.fullmatch(r"\d{2}/\d{2}",raw):
            month,year=map(int,raw.split("/")); year+=2000
            expiration=date(year,month,calendar.monthrange(year,month)[1])
        elif re.fullmatch(r"\d{4}-\d{2}",raw):
            year,month=map(int,raw.split("-"))
            expiration=date(year,month,calendar.monthrange(year,month)[1])
        else:
            expiration=date.fromisoformat(raw)
    except (ValueError,TypeError):
        return False
    return expiration < datetime.now(timezone.utc).date()


def _category(category):
    if category not in CATEGORIES:
        raise PendingActionConflict("Choose LOST, STOLEN, DAMAGED or EXPIRED.")


def _validate_incident(card, category):
    _category(category)
    if card["status"] not in {"ACTIVE","FROZEN","BLOCKED","EXPIRED"}:
        raise PendingActionConflict("This card is not eligible for incident reporting.")
    if category == "EXPIRED" and not expired_card(card):
        raise PendingActionConflict("The backend card record does not identify an expired card.")


def propose_incident(principal, card_ref, category, *, conversation_id=None, original_turn_id=None):
    with _transaction() as conn:
        card=owned_card(conn,principal,card_ref)
        _validate_incident(card,category)
        operation="block_card" if category in {"LOST","STOLEN"} and card["status"] != "BLOCKED" else "report_card_incident"
        if operation == "block_card" and card["status"] not in {"ACTIVE","FROZEN","EXPIRED"}:
            raise PendingActionConflict("This card cannot be permanently blocked from its current state.")
    return create_card_pending_action(principal,card_ref,operation,incident_category=category,
        conversation_id=conversation_id,original_turn_id=original_turn_id)


def _replacement(conn, principal, reference):
    assert_card_actor(conn,principal)
    if not isinstance(reference,str) or not re.fullmatch(r"CRR-[A-F0-9]{24}",reference):
        raise PendingActionNotFound("Replacement not found.")
    row=conn.execute("SELECT * FROM card_replacement_requests WHERE replacement_ref=? AND customer_key=?",
        (reference,principal.customer_key)).fetchone()
    if not row:
        raise PendingActionNotFound("Replacement not found.")
    return dict(row)


def _eligible(conn, principal, card, reason):
    _validate_incident(card,reason)
    incident=conn.execute("SELECT incident_ref FROM card_incidents WHERE card_ref=? AND customer_key=? AND category=?",
        (card["card_ref"],principal.customer_key,reason)).fetchone()
    if reason in {"LOST","STOLEN"} and (card["status"] != "BLOCKED" or not incident):
        raise PendingActionConflict("Report the lost/stolen card and confirm permanent blocking before requesting its replacement.")
    if reason == "DAMAGED" and card["status"] not in {"ACTIVE","FROZEN"}:
        raise PendingActionConflict("A damaged-card replacement requires an active or frozen card; it does not reactivate blocked cards.")
    return incident["incident_ref"] if incident else None


def _clean_address(value):
    if value is None:
        return None
    try:
        address=DeliveryAddress.model_validate(value).model_dump()
    except ValidationError:
        raise PendingActionConflict("Provide a valid delivery address, city, state and six-digit PIN without card credentials.") from None
    return {key:text.strip() for key,text in address.items()}


def _saved_address(conn, principal):
    # Submitted customer declarations are a source, not government address verification.
    rows=conn.execute("""SELECT address_line,city,state,postal_code FROM account_applications
        WHERE customer_key=? AND status='SUBMITTED' AND cancelled_at IS NULL ORDER BY updated_at DESC""",
        (principal.customer_key,)).fetchall()
    for row in rows:
        try:
            return _clean_address(dict(row)),"CUSTOMER_SUBMITTED_APPLICATION"
        except PendingActionConflict:
            continue
    return None,"MISSING"


def _digest(row):
    return hashlib.sha256(str(row["delivery_address_json"] or "").encode()).hexdigest()


def _event(conn, principal, card, row, event, previous, current, confirmation_id=None):
    conn.execute("""INSERT INTO card_replacement_events(replacement_ref,customer_key,event_type,previous_state,
        new_state,actor,outcome,occurred_at,confirmation_id) VALUES(?,?,?,?,?,?,'succeeded',?,?)""",
        (row["replacement_ref"],principal.customer_key,event,previous,current,principal.customer_key,_now(),
         str(confirmation_id) if confirmation_id else None))
    _audit(conn,principal,card,event,previous,current,reference=row["replacement_ref"],confirmation_id=confirmation_id)


def _view(conn, principal, row, *, include_address=True):
    data={key:row[key] for key in ("replacement_ref","card_ref","incident_ref","reason","status","address_source",
        "address_confirmed_at","version","created_at","updated_at")}
    data.update(is_synthetic_demo=True,dispatch_simulated=True,delivery_simulated=True,
        status_note="Synthetic local workflow; dispatch/delivery simulated. No real card issuance, postal tracking, courier or activation.",
        needs_address=not bool(row["delivery_address_json"]),
        allowed_actions=[op for op,(sources,_) in TRANSITIONS.items() if row["status"] in sources])
    data["original_card_status"]=owned_card(conn,principal,row["card_ref"])["status"]
    # Preparing review is allowed for an existing DRAFT or pending review.
    if row["status"] in {"DRAFT","PENDING_CONFIRMATION"}:
        data["allowed_actions"]=[op for op in data["allowed_actions"] if op != "submit_card_replacement"]
        data["allowed_actions"].insert(0,"submit_card_replacement")
    if include_address:
        data["delivery_address"]=json.loads(row["delivery_address_json"]) if row["delivery_address_json"] else None
    data["events"]=[{key:event[key] for key in ("event_type","previous_state","new_state","actor","outcome","occurred_at")}
        for event in conn.execute("SELECT * FROM card_replacement_events WHERE replacement_ref=? AND customer_key=? ORDER BY event_id",
            (row["replacement_ref"],principal.customer_key))]
    return data


def create_replacement(principal, card_ref, reason, idempotency_key, delivery_address=None, *, include_address=True):
    try:
        key=str(UUID(str(idempotency_key)))
    except (ValueError,TypeError,AttributeError):
        raise PendingActionConflict("A valid idempotency key is required.") from None
    with _transaction() as conn:
        card=owned_card(conn,principal,card_ref)
        existing=conn.execute("SELECT * FROM card_replacement_requests WHERE customer_key=? AND idempotency_key=?",
            (principal.customer_key,key)).fetchone()
        if existing:
            if existing["card_ref"] != card_ref or existing["reason"] != reason:
                raise PendingActionConflict("The idempotency key is already bound to another replacement request.")
            return _view(conn,principal,dict(existing),include_address=include_address)
        incident=_eligible(conn,principal,card,reason)
        active=conn.execute("""SELECT * FROM card_replacement_requests WHERE card_ref=?
            AND status IN ('DRAFT','PENDING_CONFIRMATION','REQUESTED','APPROVED','DISPATCHED')""",(card_ref,)).fetchone()
        if active:
            raise PendingActionConflict("An active replacement already exists for this card. Review it before creating another.")
        if delivery_address is None:
            address,source=_saved_address(conn,principal)
        else:
            address,source=_clean_address(delivery_address),"CUSTOMER_PROVIDED"
        ref=_ref("CRR"); now=_now()
        conn.execute("""INSERT INTO card_replacement_requests(replacement_ref,customer_key,card_ref,incident_ref,reason,status,
            delivery_address_json,address_source,idempotency_key,created_at,updated_at) VALUES(?,?,?,?,?,'DRAFT',?,?,?,?,?)""",
            (ref,principal.customer_key,card_ref,incident,reason,json.dumps(address,sort_keys=True) if address else None,source,key,now,now))
        row=_replacement(conn,principal,ref)
        _event(conn,principal,card,row,"REPLACEMENT_DRAFT_CREATED",None,"DRAFT")
        return _view(conn,principal,row,include_address=include_address)


def update_address(principal, reference, address, *, include_address=True):
    cleaned=_clean_address(address)
    with _transaction() as conn:
        row=_replacement(conn,principal,reference)
        card=owned_card(conn,principal,row["card_ref"])
        if row["status"] not in {"DRAFT","PENDING_CONFIRMATION"}:
            raise PendingActionConflict("A submitted replacement's delivery address cannot be edited. Cancel it first if allowed.")
        conn.execute("""UPDATE card_replacement_requests SET delivery_address_json=?,address_source='CUSTOMER_PROVIDED',
            address_confirmed_at=NULL,status='DRAFT',version=version+1,updated_at=? WHERE replacement_ref=?""",
            (json.dumps(cleaned,sort_keys=True),_now(),reference))
        _event(conn,principal,card,row,"DELIVERY_ADDRESS_UPDATED",row["status"],"DRAFT")
        return _view(conn,principal,_replacement(conn,principal,reference),include_address=include_address)


def get_replacement(principal, reference, *, include_address=True):
    with _transaction() as conn:
        return _view(conn,principal,_replacement(conn,principal,reference),include_address=include_address)


def list_replacements(principal, *, card_ref=None, include_address=True):
    with _transaction() as conn:
        assert_card_actor(conn,principal)
        if card_ref:
            owned_card(conn,principal,card_ref)
        rows=conn.execute("""SELECT * FROM card_replacement_requests WHERE customer_key=?
            AND (? IS NULL OR card_ref=?) ORDER BY created_at DESC,replacement_ref LIMIT 100""",
            (principal.customer_key,card_ref,card_ref)).fetchall()
        return {"items":[_view(conn,principal,dict(row),include_address=include_address) for row in rows],"is_synthetic_demo":True}


def list_incidents(principal, *, card_ref=None):
    with _transaction() as conn:
        assert_card_actor(conn,principal)
        if card_ref:
            owned_card(conn,principal,card_ref)
        rows=conn.execute("""SELECT i.*, c.status AS card_status FROM card_incidents i
            JOIN card_public_refs r ON r.card_ref=i.card_ref JOIN cards c ON c.card_id=r.card_id
            WHERE i.customer_key=? AND (? IS NULL OR i.card_ref=?) ORDER BY i.created_at DESC LIMIT 100""",
            (principal.customer_key,card_ref,card_ref)).fetchall()
        return {"items":[{key:row[key] for key in ("incident_ref","card_ref","category","status","created_at",
                "block_operation_ref","card_status")} for row in rows],"is_synthetic_demo":True}


def prepare_action(conn, principal, card, operation, incident_category=None, replacement_ref=None):
    """Validate and bind workflow facts inside the existing proposal transaction."""
    if incident_category:
        _validate_incident(card,incident_category)
        expected="block_card" if incident_category in {"LOST","STOLEN"} and card["status"] != "BLOCKED" else "report_card_incident"
        if operation != expected:
            raise PendingActionConflict("The incident requires its appropriate card-bound operation.")
        existing=conn.execute("SELECT incident_ref FROM card_incidents WHERE card_ref=? AND customer_key=? AND category=?",
            (card["card_ref"],principal.customer_key,incident_category)).fetchone()
        return {"incident_category":incident_category,"incident_ref":existing[0] if existing else _ref("CIR")}
    if operation == "report_card_incident":
        raise PendingActionConflict("An incident category is required.")
    row=_replacement(conn,principal,replacement_ref)
    if row["card_ref"] != card["card_ref"]:
        raise PendingActionConflict("The replacement belongs to a different card.")
    if operation not in TRANSITIONS:
        raise PendingActionConflict("Unsupported replacement action.")
    if operation == "submit_card_replacement":
        if row["status"] not in {"DRAFT","PENDING_CONFIRMATION"}:
            raise PendingActionConflict("Only a draft replacement can be prepared for submission.")
        _eligible(conn,principal,card,row["reason"])
        if not row["delivery_address_json"]:
            raise PendingActionConflict("Provide a delivery address before preparing review.")
        if row["status"] == "DRAFT":
            conn.execute("UPDATE card_replacement_requests SET status='PENDING_CONFIRMATION',version=version+1,updated_at=? WHERE replacement_ref=?",
                (_now(),row["replacement_ref"]))
            _event(conn,principal,card,row,"REPLACEMENT_REVIEW_PREPARED","DRAFT","PENDING_CONFIRMATION")
            row=_replacement(conn,principal,row["replacement_ref"])
    elif row["status"] not in TRANSITIONS[operation][0]:
        raise PendingActionConflict("This replacement lifecycle transition is not allowed.")
    return {"replacement_ref":row["replacement_ref"],"replacement_version":row["version"],"address_digest":_digest(row)}


def proposal_summary(card, action):
    if action.incident_category:
        notice="Permanent blocking is required and cannot be undone here." if action.action_type == "block_card" else (
            "The original card is already permanently blocked; it will not be blocked again." if card["status"] == "BLOCKED"
            else "Reporting damage/expiry does not permanently block this card. A temporary freeze is available separately if appropriate.")
        return f"Report {action.incident_category} for card ending {card['last_four']}? {notice} No incident has been reported yet. Confirm to proceed."
    label=action.action_type.replace("_card_replacement", " replacement").replace("_", " ").capitalize()
    return f"{label} {action.replacement_ref} for card ending {card['last_four']}? Review the delivery address before submitting. Approval, dispatch and delivery are synthetic/simulated; no card is issued or activated."


def record_proposal(conn, principal, card, action, confirmation_id):
    if action.incident_category in {"LOST","STOLEN"} and action.action_type == "block_card":
        _audit(conn,principal,card,"CARD_INCIDENT_BLOCK_PROPOSED",card["status"],card["status"],
            reference=action.incident_ref,outcome="proposed",confirmation_id=confirmation_id)


def record_incident(conn, principal, card, action, confirmation_id, block_result=None):
    existing=conn.execute("SELECT incident_ref FROM card_incidents WHERE card_ref=? AND customer_key=? AND category=?",
        (card["card_ref"],principal.customer_key,action.incident_category)).fetchone()
    if existing:
        reference=existing[0]
    else:
        reference=action.incident_ref
        changed=bool(block_result and block_result["changed"])
        operation_ref=str(confirmation_id) if changed else None
        if not operation_ref and action.incident_category in {"LOST","STOLEN"}:
            for previous in conn.execute("SELECT details FROM audit_logs WHERE customer_id=? AND action='CARD_BLOCK_CONFIRMED' ORDER BY log_id DESC",(card["customer_id"],)):
                try:details=json.loads(previous["details"])
                except (json.JSONDecodeError,TypeError):continue
                if isinstance(details,dict) and details.get("card_ref")==card["card_ref"]:
                    operation_ref=details.get("confirmation_id");break
        conn.execute("""INSERT INTO card_incidents(incident_ref,customer_key,card_ref,category,created_at,confirmation_id,block_operation_ref)
            VALUES(?,?,?,?,?,?,?)""",(reference,principal.customer_key,card["card_ref"],action.incident_category,_now(),str(confirmation_id),operation_ref))
        if changed:
            _audit(conn,principal,card,"CARD_INCIDENT_BLOCK_CONFIRMED",card["status"],"BLOCKED",reference=reference,confirmation_id=confirmation_id)
        _audit(conn,principal,card,"CARD_INCIDENT_REPORTED",None,"REPORTED",reference=reference,confirmation_id=confirmation_id)
        _notify(conn,principal,reference,"INCIDENT_REPORTED",f"Synthetic {action.incident_category} incident {reference} reported. No real bank is connected.",confirmation_id)
    status="BLOCKED" if block_result else card["status"]
    message=f"Incident {reference} reported as {action.incident_category}. Original card status: {status}. You can request a replacement; no replacement has been submitted."
    base=block_result or {"card_ref":card["card_ref"],"card_type":card["card_type"],"last_four":card["last_four"],
        "status":status,"previous_status":status,"changed":False,"operation":action.action_type,
        "confirmation_id":str(confirmation_id),"success":True}
    return {**base,"incident_ref":reference,"message":message}


def apply_action(conn, principal, card, action, confirmation_id, *, address_confirmed=False):
    if card["state_version"] != action.state_version or card["status"] != action.expected_status:
        raise PendingActionConflict("Card status changed after this proposal. Request a new confirmation.")
    if action.action_type == "report_card_incident":
        _validate_incident(card,action.incident_category)
        if action.incident_category in {"LOST","STOLEN"} and card["status"] != "BLOCKED":
            raise PendingActionConflict("The lost/stolen card must be permanently blocked first.")
        return record_incident(conn,principal,card,action,confirmation_id)
    row=_replacement(conn,principal,action.replacement_ref)
    if row["card_ref"] != card["card_ref"] or row["version"] != action.replacement_version or _digest(row) != action.address_digest:
        raise PendingActionConflict("Replacement details changed after review. Prepare a new confirmation.")
    sources,target=TRANSITIONS[action.action_type]
    if row["status"] not in sources:
        raise PendingActionConflict("This replacement lifecycle transition is not allowed.")
    if action.action_type == "submit_card_replacement":
        _eligible(conn,principal,card,row["reason"])
        if not address_confirmed or not row["delivery_address_json"]:
            raise PendingActionConflict("Explicitly review and confirm the delivery address before submission.")
    if row["reason"] in {"LOST","STOLEN"} and card["status"] != "BLOCKED":
        raise PendingActionConflict("The original lost/stolen card must remain permanently blocked.")
    updated=conn.execute("""UPDATE card_replacement_requests SET status=?,version=version+1,updated_at=?,
        address_confirmed_at=CASE WHEN ?='REQUESTED' THEN ? ELSE address_confirmed_at END
        WHERE replacement_ref=? AND version=? AND status=?""",
        (target,_now(),target,_now(),row["replacement_ref"],row["version"],row["status"]))
    if updated.rowcount != 1:
        raise PendingActionConflict("Replacement state changed. Request a new confirmation.")
    _event(conn,principal,card,row,EVENTS[target],row["status"],target,confirmation_id)
    if target == "REQUESTED":
        _event(conn,principal,card,row,"REPLACEMENT_CONFIRMED",target,target,confirmation_id)
    if target in {"CANCELLED", "REJECTED", "DELIVERED"}:
        conn.execute(
            "DELETE FROM card_workflow_contexts WHERE customer_key=? AND session_id=? AND context_json LIKE ?",
            (principal.customer_key, str(principal.session_id), f'%"{row["replacement_ref"]}"%'),
        )
    message=f"Replacement {row['replacement_ref']}: {target}. Approval is synthetic; dispatch/delivery are simulated. No real courier tracking, card issuance or activation."
    _notify(conn,principal,row["replacement_ref"],EVENTS[target],message,confirmation_id)
    return {"replacement_ref":row["replacement_ref"],"card_ref":card["card_ref"] ,"status":target,
        "card_status":card["status"],"previous_status":row["status"],"message":message,"is_synthetic_demo":True}


def decline_action(conn, principal, card, action, confirmation_id):
    if action.action_type != "submit_card_replacement":
        return
    row=_replacement(conn,principal,action.replacement_ref)
    if row["version"] == action.replacement_version and row["status"] == "PENDING_CONFIRMATION":
        conn.execute("UPDATE card_replacement_requests SET status='DRAFT',version=version+1,updated_at=? WHERE replacement_ref=?",
            (_now(),row["replacement_ref"]))
        _event(conn,principal,card,row,"REPLACEMENT_REVIEW_DECLINED","PENDING_CONFIRMATION","DRAFT",confirmation_id)


def workflow_context(principal, conversation_id, *, value=None):
    """Persist resumable intent/ref state, never delivery-address or credential data."""
    with _transaction() as conn:
        assert_card_actor(conn,principal)
        owner=conn.execute("SELECT 1 FROM conversations WHERE conversation_id=? AND customer_key=?",
            (str(conversation_id),principal.customer_key)).fetchone()
        if not owner:
            raise PendingActionNotFound("Conversation not found.")
        if value is not None:
            allowed={"intent","reason","card_ref","replacement_ref","confirmation_id","stage"}
            if set(value)-allowed:
                raise PendingActionConflict("Unsupported workflow context.")
            if value.get("card_ref"):
                owned_card(conn,principal,value["card_ref"])
            if value.get("replacement_ref"):
                row=_replacement(conn,principal,value["replacement_ref"])
                if row["card_ref"] != value.get("card_ref"):
                    raise PendingActionConflict("Workflow card does not match.")
            conn.execute("""INSERT INTO card_workflow_contexts(customer_key,session_id,conversation_id,context_json,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(customer_key,session_id,conversation_id) DO UPDATE
                SET context_json=excluded.context_json,updated_at=excluded.updated_at""",
                (principal.customer_key,str(principal.session_id),str(conversation_id),json.dumps(value),_now()))
            return value
        row=conn.execute("SELECT context_json, updated_at FROM card_workflow_contexts WHERE customer_key=? AND session_id=? AND conversation_id=?",
            (principal.customer_key,str(principal.session_id),str(conversation_id))).fetchone()
        if not row:
            return {}
        try:
            updated = datetime.fromisoformat(str(row[1]).replace("Z", "+00:00"))
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - updated) > timedelta(minutes=30):
                conn.execute(
                    "DELETE FROM card_workflow_contexts WHERE customer_key=? AND session_id=? AND conversation_id=?",
                    (principal.customer_key, str(principal.session_id), str(conversation_id)),
                )
                return {}
        except (TypeError, ValueError):
            pass
        return json.loads(row[0]) if row[0] else {}


def pending_for_context(principal, context, conversation_id):
    from backend.api_models import CardOperationAction, PendingAction
    from services.pending_action_service import card_proposal_summary
    if not context.get("confirmation_id"):
        return None
    with _transaction() as conn:
        card=owned_card(conn,principal,context["card_ref"])
        row=conn.execute("""SELECT p.* FROM pending_actions p JOIN conversation_turns t ON t.turn_id=p.original_turn_id
            WHERE p.confirmation_id=? AND p.customer_key=? AND p.session_id=? AND p.conversation_id=?
            AND p.status='pending' AND p.expires_at>? AND t.deleted_at IS NULL""",
            (context["confirmation_id"],principal.customer_key,str(principal.session_id),str(conversation_id),_now())).fetchone()
        if not row:
            return None
        action=CardOperationAction.model_validate_json(row["action_json"])
        return PendingAction(confirmation_id=row["confirmation_id"],conversation_id=row["conversation_id"],
            original_turn_id=row["original_turn_id"],summary=card_proposal_summary(card,action.action_type,action),
            action=action,expires_at=row["expires_at"])
