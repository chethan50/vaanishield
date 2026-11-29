"""Deterministic, resumable card incident and replacement conversations."""
import re
from uuid import NAMESPACE_URL, uuid5, uuid4

from backend.api_models import PendingAction, ToolExecutionResult
from services import card_workflows as workflows
from services.card_privacy import has_card_number, SECRET
from services.pending_action_service import PendingActionConflict, PendingActionNotFound

REPLACEMENT=re.compile(r"replacement|replace.{0,20}card|new card.{0,40}(?:lost|stolen|damaged|expired)|ಬದಲಿ|ಬದಲಾಯಿಸ|प्रतिस्थापन|रिप्लेस|naya card",re.I)
REASONS={"LOST":r"\blost\b|ಕಳೆದು|खो(?:या|गया)?|kho gaya",
         "STOLEN":r"stolen|ಕಳವು|चोरी|chori", "DAMAGED":r"damaged|broken|ಹಾಳಾ|ಕ್ಷತಿಗ್ರಸ್ತ|क्षतिग्रस्त|kharab",
         "EXPIRED":r"expired|ಅವಧಿ.{0,15}ಮುಗಿ|समाप्त|expire ho"}
SELECT=re.compile(r"(?:my\s+)?(?:credit|debit|क्रेडिट|डेबिट|ಕ್ರೆಡಿಟ್|ಡೆಬಿಟ್)(?:\s+(?:card|कार्ड|ಕಾರ್ಡ್))?[.!]?|(?:ending\s+)?\d{4}|VSC-[A-F0-9]{24}",re.I)
REVIEW=re.compile(r"\b(?:review|submit|prepare|confirm|continue|resume|finish)\b|ಮುಂದುವರಿ|जारी",re.I)
TRACK=re.compile(r"track|status|happening|progress|ಸ್ಥಿತಿ|स्थिति|ಸ್ಟೇಟಸ್",re.I)


def _reply(text,language):
    intro={"hi-IN":"यह एक सिंथेटिक कार्ड कार्यप्रवाह है। स्पष्ट पुष्टि के बिना कोई कार्रवाई नहीं होगी। ",
           "kn-IN":"ಇದು ಸಿಂಥೆಟಿಕ್ ಕಾರ್ಡ್ ಪ್ರಕ್ರಿಯೆ. ಸ್ಪಷ್ಟ ದೃಢೀಕರಣವಿಲ್ಲದೆ ಯಾವುದೇ ಕಾರ್ಯ ನಡೆಯುವುದಿಲ್ಲ. "}.get(language,"")
    return intro+text


def run_card_workflow_turn(principal,text,language,execute,*,conversation_id,original_turn_id,history=()):
    text=str(text or "").strip()
    if re.search(r"\b(?:create|raise|file|open)\b.{0,60}\b(?:support|ticket|complaint)\b",text,re.I):
        return None
    reason=next((key for key,pattern in REASONS.items() if re.search(pattern,text,re.I)),None)
    replacement=bool(REPLACEMENT.search(text))
    address=bool(re.search(r"delivery\s+address\s*(?::|is\b)",text,re.I))
    selection=bool(SELECT.fullmatch(text))
    ref_match=re.search(r"\bCRR-[A-F0-9]{24}\b",text,re.I)
    context=workflows.workflow_context(principal,conversation_id)
    card_word=bool(re.search(r"\bcard\b|कार्ड|ಕಾರ್ಡ್",text,re.I))
    if reason and not (card_word or replacement or (context.get("stage")=="REASON" and len(text.split())<=5)):
        reason=None
    previous=next((turn.get("assistant_response_text","") for turn in reversed(history) if turn.get("role")=="assistant"),"")
    immediate_card=bool(re.search(r"replacement|incident|which card|card ending",previous,re.I)) and "support ticket" not in previous.lower()
    acknowledgement=text.casefold() in {"yes","हाँ","ಹೌದು"} and immediate_card
    continuation=bool(context and ((REVIEW.search(text) and (replacement or card_word or ref_match or immediate_card))
        or (selection and context.get("stage")=="CARD_SELECTION" and (immediate_card or card_word or bool(re.search(r"\bVSC-[A-F0-9]{24}\b", text, re.I))))
        or acknowledgement))
    if not (reason or replacement or address or ref_match or continuation):
        return None
    if has_card_number(text) or SECRET.search(text):
        return _reply("Use the card selector or only the last four digits; never share card credentials.",language),[],None
    results=[]
    def call(name,args):
        data=execute(name,principal,args,conversation_id=conversation_id,original_turn_id=original_turn_id)
        results.append(ToolExecutionResult(tool_call_id=uuid4(),tool_name=name,status="succeeded",
            summary="Retrieved or prepared owner-scoped synthetic card workflow data.",data={"result":data}))
        return data
    def save():
        workflows.workflow_context(principal,conversation_id,value=context)
    def attach(row):
        results.append(ToolExecutionResult(tool_call_id=uuid4(),tool_name="card_workflow_review",status="succeeded",
            summary="Open the private delivery-address review controls.",data={"card_workflow":{
                "card_ref":row["card_ref"],"replacement_ref":row["replacement_ref"]}}))
    try:
        if (replacement and TRACK.search(text)) or (ref_match and TRACK.search(text)):
            rows=call("list_card_replacements",{})["items"]
            if ref_match:rows=[row for row in rows if row["replacement_ref"]==ref_match.group(0).upper()]
            if not rows:return _reply("No replacement request was found for this signed-in customer.",language),results,None
            message="; ".join(f"{row['replacement_ref']}: {row['status']} (synthetic; dispatch/delivery simulated)" for row in rows)
            attach(rows[0])
            return _reply(message,language),results,None
        if address:
            if not context.get("replacement_ref"):
                return _reply("Start or resume your replacement draft before providing a delivery address. Use the private address form.",language),[],None
            fields={}
            labels={"delivery address":"address_line","city":"city","state":"state","postal code":"postal_code","pin code":"postal_code"}
            for part in re.split(r"[;\n]",text):
                match=re.fullmatch(r"(delivery address|city|state|postal code|pin code)\s*(?::|is\b)\s*(.*)",part.strip(),re.I)
                if not match:
                    return _reply("Use Delivery address: ...; City: ...; State: ...; Postal code: ..., or the private form.",language),[],None
                key,value=match.groups()
                fields[labels[key.strip().lower()]]=value.strip()
            row=workflows.update_address(principal,context["replacement_ref"],fields,include_address=False)
            context.update(stage="ADDRESS_REVIEW",confirmation_id=None);save();attach(row)
            return _reply("Your delivery address is saved privately. Review it below, then explicitly confirm the address and replacement submission.",language),results,None
        if ref_match:
            row=call("get_card_replacement",{"replacement_ref":ref_match.group(0).upper()})
            context={"intent":"REPLACEMENT","reason":row["reason"],"card_ref":row["card_ref"],"replacement_ref":row["replacement_ref"]}
            save()
        if reason:
            if reason != context.get("reason"):
                context={"intent":"REPLACEMENT" if replacement else "INCIDENT","reason":reason}
            else:
                context["intent"]="REPLACEMENT" if replacement else context.get("intent","INCIDENT")
        elif replacement:
            context["intent"]="REPLACEMENT"
        if continuation and context.get("confirmation_id"):
            pending=workflows.pending_for_context(principal,context,conversation_id)
            if pending:
                return _reply("Use the exact Confirm or Cancel button below. "+pending.summary,language),results,pending
        if not context.get("reason"):
            context.update(intent="REPLACEMENT",stage="REASON");save()
            return _reply("Why do you need a replacement: LOST, STOLEN, DAMAGED or EXPIRED?",language),results,None
        cards=call("get_card_details",{})
        status_prefix=""
        if re.search(r"\b(?:show|check|what(?:'s| is))\b.{0,45}\bcard\s+status\b", text, re.I) and cards:
            status_summary="; ".join(
                f"{c.get('card_type', 'CARD')} ending {c.get('last_four', '----')} ({c.get('status', 'UNKNOWN')})"
                for c in cards
            )
            status_prefix=f"Current card status: {status_summary}. "
        candidates=list(cards)
        refs=re.findall(r"VSC-[A-F0-9]{24}",text,re.I)
        digits=re.findall(r"(?<!\d)\d{4}(?!\d)",text)
        kind=workflows.resolve_requested_card_type(text)
        if len(refs)>1 or len(digits)>1:
            return _reply(status_prefix+"Choose one card at a time.",language),results,None
        if refs:candidates=[c for c in candidates if c.get("card_ref")==refs[0].upper()]
        if digits:candidates=[c for c in candidates if c.get("last_four")==digits[0]]
        if kind:candidates=[c for c in candidates if c.get("card_type")==kind]
        if not (refs or digits or kind) and context.get("card_ref"):
            candidates=[c for c in candidates if c.get("card_ref")==context["card_ref"]]
        if not candidates:return _reply(status_prefix+"Card not found for this signed-in customer.",language),results,None
        if len(candidates)!=1:
            context.update(stage="CARD_SELECTION");save()
            options="; ".join(f"{c['card_type']} ending {c['last_four']} ({c['status']})" for c in candidates)
            return _reply(status_prefix+"Which card is affected? "+options+". Reply with its type or last four digits.",language),results,None
        card=candidates[0];context["card_ref"]=card["card_ref"]
        incidents=workflows.list_incidents(principal,card_ref=card["card_ref"])["items"]
        reported=next((i for i in incidents if i["category"]==context["reason"]),None)
        if not reported:
            data=call("propose_card_incident",{"card_ref":card["card_ref"],"category":context["reason"]})
            pending=PendingAction.model_validate(data)
            context.update(stage="INCIDENT_CONFIRMATION",confirmation_id=str(pending.confirmation_id));save()
            results[-1].status="needs_confirmation"
            return _reply(status_prefix+pending.summary,language),results,pending
        if context["intent"]=="INCIDENT" and not replacement and text.casefold() not in {"yes","हाँ","ಹೌದು"}:
            save()
            return _reply(f"Incident {reported['incident_ref']} is REPORTED; original card status: {reported['card_status']}. Would you like a replacement?",language),results,None
        context["intent"]="REPLACEMENT"
        rows=call("list_card_replacements",{"card_ref":card["card_ref"]})["items"]
        row=next((r for r in rows if r["status"] not in {"CANCELLED","REJECTED","DELIVERED"}),None)
        if row is None:
            row=call("create_card_replacement_draft",{"card_ref":card["card_ref"],"reason":context["reason"],
                "idempotency_key":str(uuid5(NAMESPACE_URL,f"card-replacement:{principal.customer_key}:{conversation_id}:{original_turn_id}"))})
        context.update(replacement_ref=row["replacement_ref"],stage="ADDRESS_REVIEW",confirmation_id=None);save();attach(row)
        if row["status"] not in {"DRAFT","PENDING_CONFIRMATION"}:
            return _reply(f"Replacement {row['replacement_ref']}: {row['status']} (synthetic). Tracking below comes from the backend.",language),results,None
        if row["needs_address"]:
            return _reply("Your replacement draft is saved. Provide Delivery address: ...; City: ...; State: ...; Postal code: ..., or complete the private form below.",language),results,None
        if REVIEW.search(text):
            data=call("propose_card_replacement",{"replacement_ref":row["replacement_ref"],"operation":"submit_card_replacement"})
            pending=PendingAction.model_validate(data)
            context["confirmation_id"]=str(pending.confirmation_id);save()
            results[-1].status="needs_confirmation"
            return _reply("Review the actual delivery address below. Submission requires the address checkbox and your explicit Confirm action.",language),results,pending
        return _reply("Your replacement draft is saved. Review or correct the saved customer delivery address below. Nothing is submitted until you explicitly confirm the address and replacement.",language),results,None
    except (PendingActionNotFound,PendingActionConflict) as exc:
        return _reply(str(exc),language),results,None
