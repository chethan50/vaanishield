"""Deterministic card selection/proposals; generated tool calls cannot execute them."""
import re
from uuid import uuid4

from backend.api_models import PendingAction, ToolExecutionResult
from services.pending_action_service import PendingActionNotFound, PendingActionConflict
from services.card_privacy import SECRET, redact_card_text, has_card_number

CARD_WORD = re.compile(r"\bcard\b|कार्ड|ಕಾರ್ಡ್", re.I)


def redact_card_history(turns):
    return [{**turn, **{key: redact_card_text(turn[key]) for key in
             ("user_text_or_transcript", "assistant_response_text") if turn.get(key)}} for turn in turns]


def _localized(language, english, hindi, kannada):
    return {"hi-IN": hindi, "kn-IN": kannada}.get(language, english)


def run_card_turn(principal, text, language, execute, *, conversation_id, original_turn_id, history=()):
    from services.card_workflow_assistant import run_card_workflow_turn
    workflow=run_card_workflow_turn(principal,text,language,execute,conversation_id=conversation_id,
        original_turn_id=original_turn_id,history=history)
    if workflow is not None:
        return workflow
    normalized = str(text or "").strip()
    if has_card_number(normalized):
        return ("Please use only the last four digits or the card selector. Do not share full card numbers.", [], None)
    if not CARD_WORD.search(normalized):
        # Continue only an immediately preceding, explicit card-selection question.
        previous = next((t.get("assistant_response_text", "") for t in reversed(history) if t.get("role") == "assistant"), "")
        if (normalized.casefold() in {"yes", "confirm", "confirm block", "हाँ", "ಹೌದು"}
            and "card ending" in previous and "No change has been made" in previous):
            return "Use the card action's Confirm or Cancel button below. A general acknowledgement does not change card state.", [], None
        if "Choose a card to " not in previous or not re.fullmatch(r"(?:VSC-[A-F0-9]{24}|(?:ending\s+)?\d{4}|(?:my\s+)?(?:credit|debit)(?:\s+card)?)\.?", normalized, re.I):
            return None
        operation = next((v for v in ("unfreeze_card", "freeze_card", "block_card") if f"Choose a card to {v}:" in previous), None)
    else:
        if has_card_number(normalized) or SECRET.search(normalized):
            return ("Please use the card selector or only the last four digits. Do not share card numbers, PINs, CVVs, passwords or OTPs.", [], None)
        operation = None
        for name, pattern in (
            ("unfreeze_card", r"\b(?:unfreeze|unblock)\b|अनफ्री[जज़]|ಅನ್.?ಫ್ರೀಜ್|ಅನ್ಫ್ರೀಜ್"),
            ("freeze_card", r"\bfreeze\b|फ्री[जज़]|ಫ್ರೀಜ್"),
            ("block_card", r"\bblock\b|ब्लॉक|ಬ್ಲಾಕ್"),
        ):
            if re.search(pattern, normalized, re.I):
                operation = name
                break
        if operation is None and not re.search(r"\b(?:show|status|active|blocked|frozen|security)\b|स्थिति|ಸ್ಥಿತಿ|सुरक्षा|ಭದ್ರತೆ", normalized, re.I):
            return None
        if operation is None and re.search(r"\b(?:balance|transactions?|loans?|spending|account)\b", normalized, re.I):
            return None
    security_help_requested = operation is None and bool(
        re.search(
            r"\b(?:card\s+security|security\s+operation|card\s+operation|protect\s+my\s+card|secure\s+my\s+card)\b|"
            r"कार्ड\s+सुरक्षा|सुरक्षा\s+कार्रवाई|ಕಾರ್ಡ್\s+ಭದ್ರತೆ|ಭದ್ರತಾ\s+ಕಾರ್ಯ",
            normalized,
            re.I,
        )
    )
    # Preserve the established owner-scoped read pipeline for pure card-status queries.
    if operation is None and not security_help_requested:
        return None
    cards = execute("get_card_details", principal, {})
    safe_cards = [{key: card.get(key) for key in ("card_ref", "card_type", "last_four", "status")} for card in cards]
    results = [ToolExecutionResult(tool_call_id=uuid4(), tool_name="get_card_details", status="succeeded",
        summary="Retrieved the authenticated customer's card status.", data={"cards": safe_cards})]
    if security_help_requested:
        if not cards:
            return "No cards were found for this signed-in customer. No change has been made.", results, None
        choices = "; ".join(f"{c['card_type']} ending {c['last_four']} ({c['status']})" for c in cards)
        msg = _localized(
            language,
            f"Current card status: {choices}. Available protected card security operations are freeze_card, unfreeze_card, or block_card (or report a lost/stolen card for replacement). Reply with the card (type or last four digits) and the security operation you want to prepare; any card change requires your explicit confirmation. No change has been made.",
            f"वर्तमान कार्ड स्थिति: {choices}। उपलब्ध सुरक्षित कार्ड संचालन freeze_card, unfreeze_card या block_card हैं। कृपया कार्ड का प्रकार या अंतिम चार अंक और वांछित सुरक्षा कार्रवाई बताएं; किसी भी बदलाव के लिए आपकी स्पष्ट पुष्टि आवश्यक है। कोई कार्रवाई नहीं हुई है।",
            f"ಪ್ರಸ್ತುತ ಕಾರ್ಡ್ ಸ್ಥಿತಿ: {choices}. ಲಭ್ಯವಿರುವ ಭದ್ರತಾ ಕಾರ್ಯಗಳು freeze_card, unfreeze_card ಅಥವಾ block_card ಆಗಿವೆ. ಕಾರ್ಡ್ ಪ್ರಕಾರ ಅಥವಾ ಕೊನೆಯ ನಾಲ್ಕು ಅಂಕಿಗಳು ಮತ್ತು ಬೇಕಾದ ಭದ್ರತಾ ಕಾರ್ಯವನ್ನು ತಿಳಿಸಿ; ಯಾವುದೇ ಬದಲಾವಣೆಗೆ ನಿಮ್ಮ ಸ್ಪಷ್ಟ ದೃಢೀಕರಣ ಅಗತ್ಯವಿದೆ. ಯಾವುದೇ ಬದಲಾವಣೆ ಆಗಿಲ್ಲ.",
        )
        return msg, results, None
    candidates = list(cards)
    refs = re.findall(r"VSC-[A-F0-9]{24}", normalized, re.I)
    if len(refs) > 1:
        return "Choose one card at a time using Card Management. No change has been made.", results, None
    if refs:
        candidates = [c for c in candidates if c.get("card_ref") == refs[0].upper()]
    digits = re.findall(r"(?<!\d)\d{4}(?!\d)", normalized)
    if len(digits) > 1:
        return "Choose one card at a time using Card Management. No change has been made.", results, None
    if digits:
        candidates = [c for c in candidates if c.get("last_four") == digits[-1]]
    from services.card_workflows import resolve_requested_card_type
    card_type = resolve_requested_card_type(normalized)
    if card_type:
        candidates = [c for c in candidates if c.get("card_type") == card_type]
    if not candidates:
        return "Card not found for this signed-in customer. Choose a card from Card Management.", results, None
    if len(candidates) != 1:
        choices = "; ".join(f"{c['card_type']} ending {c['last_four']} ({c['status']})" for c in candidates)
        return f"Choose a card to {operation}: {choices}. Reply with the card type or last four digits. No change has been made.", results, None
    try:
        data = execute("propose_card_operation", principal,
            {"card_ref": candidates[0]["card_ref"], "operation": operation},
            conversation_id=conversation_id, original_turn_id=original_turn_id)
        pending = PendingAction.model_validate(data)
    except PendingActionNotFound:
        return "Card not found.", results, None
    except PendingActionConflict as exc:
        return str(exc), results, None
    results.append(ToolExecutionResult(tool_call_id=uuid4(), tool_name="propose_card_operation", status="needs_confirmation",
        summary="Prepared a card action; no card state changed.", data={"confirmation_id": str(pending.confirmation_id)}))
    intro = _localized(language, "Review the card action below and explicitly confirm it.",
        "कोई कार्रवाई नहीं हुई है। नीचे कार्ड की कार्रवाई की समीक्षा करें और स्पष्ट पुष्टि करें।",
        "ಯಾವುದೇ ಬದಲಾವಣೆ ಆಗಿಲ್ಲ. ಕೆಳಗಿನ ಕಾರ್ಡ್ ಕಾರ್ಯವನ್ನು ಪರಿಶೀಲಿಸಿ ಮತ್ತು ಸ್ಪಷ್ಟವಾಗಿ ದೃಢೀಕರಿಸಿ.")
    return f"{intro} {pending.summary}", results, pending
