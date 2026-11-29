"""Native eligibility handling; no LLM income inference or underwriting arithmetic."""
import re
from decimal import Decimal, InvalidOperation
import sqlite3
from uuid import uuid4
from pydantic import ValidationError
from backend.api_models import ToolExecutionResult
from services.loan_eligibility_service import EligibilityNotFound, _number


def _additional_emi_amount(text):
    """Parse only the amount immediately attached to an additional-EMI phrase."""
    markers = list(re.finditer(r"\b(?:additional|extra|another|proposed|new)\s+(?:monthly\s+)?EMIs?\b", text, re.I))
    if not markers:
        return None, None
    if len(markers) != 1:
        return "multiple proposed EMI amounts", None
    marker = markers[0]
    amount_text = text[marker.end():].strip()
    amount_text = re.sub(r"^(?:of|is|for|:|=)\s*", "", amount_text, flags=re.I)
    amount_text = re.sub(r"^(?:INR\b|Rs\.?|₹|rupees\b)\s*", "", amount_text, flags=re.I)
    end = re.search(
        r"\s+(?:per|every|each|a)\s+month\b|[;!?\n]|\.(?!\d)|"
        r"\s+(?:and|but)\s+(?=(?:my|show|tell|monthly|income|expenses|external|other)\b)",
        amount_text, re.I,
    )
    if end:
        amount_text = amount_text[:end.start()]
    amount_text = re.sub(r"\s+rupees$", "", amount_text.strip(), flags=re.I)
    amount = None
    if re.fullmatch(r"[+-]?\d+(?:,\d+)*(?:\.\d{1,2})?", amount_text):
        amount = _number(amount_text.replace(",", ""))
    elif re.fullmatch(r"[\w\s.-]+", amount_text) and not re.search(r"[-−]\s*\d|\b(?:minus|negative|or)\b", amount_text, re.I):
        # Reuse the established spoken/mixed-number conventions without
        # changing the general assistant or parsing unrelated income amounts.
        from services.assistant_service import _parse_word_or_mixed_number
        amount = _number(_parse_word_or_mixed_number(amount_text))
    if amount is not None and (amount <= 0 or amount != amount.quantize(Decimal("0.01"))):
        amount = None
    return amount_text, amount


def _format_additional_emi_assessment(result, amount):
    """Describe proposed commitments, never an underwriting or capacity verdict."""
    lines = ["Additional-EMI affordability: INSUFFICIENT_DATA."]
    if amount is None:
        lines.append("Specify one positive additional monthly EMI amount in rupees, with at most two decimal places; the proposed amount has not been evaluated.")
    else:
        existing = Decimal("0.00")
        complete = True
        for loan in result["recorded_factors"]["loans"]:
            if loan["status"] == "CLOSED":
                continue
            emi = _number(loan.get("loan_record_monthly_emi"))
            if loan["status"] != "ACTIVE" or emi is None or emi <= 0 or emi != emi.quantize(Decimal("0.01")):
                complete = False
            else:
                existing += emi
        lines.append(f"Proposed additional EMI: INR {amount:,.2f}/month (explicitly supplied).")
        if complete:
            combined = existing + amount
            lines.extend([
                f"Existing active monthly EMI: INR {existing:,.2f}/month (recorded loan values).",
                f"Combined monthly EMI commitment: INR {existing:,.2f} + INR {amount:,.2f} = INR {combined:,.2f}/month.",
                f"INR {combined:,.2f} is the combined monthly EMI commitment, not a determination that you can afford it.",
            ])
        else:
            lines.append("Existing active monthly EMI is incomplete or invalid; a full combined monthly EMI commitment cannot be calculated from the available records.")
    income = result["user_provided_inputs"]["monthly_income"]
    if income is None or Decimal(income) <= 0:
        lines.append("Missing: a positive explicitly supplied monthly income. Income is never inferred from account balances, deposits or transaction history.")
    else:
        lines.append(f"Stated monthly income: INR {Decimal(income):,.2f} (unverified). The existing-loan income ratio above does not assess the proposed EMI.")
    lines.append("Complete living expenses and relevant external monthly debt commitments are not captured by this assessment; verified income and lender rules are also unavailable. No affordability approval or rejection can be made from these figures.")
    return "\n".join(lines)


def _format_recorded_loan_breakdown(loans, factors):
    """Render owned records; never label a tool's fallback EMI as recorded."""
    by_ref = {item["loan_ref"]: item for item in factors.get("loans", [])}

    def number(value, *, rate=False):
        try:
            parsed = Decimal(str(value))
            if not parsed.is_finite() or parsed < 0:
                raise ValueError()
            return f"{parsed.normalize():f}%" if rate else f"INR {parsed:,.2f}"
        except (InvalidOperation, ValueError):
            return "unavailable"

    sections = []
    for loan in loans:
        factor = by_ref.get(loan.get("loan_ref"), {})
        # get_loan_details can calculate an EMI when the stored field is null.
        # Eligibility's per-loan factor carries the actual recorded field.
        recorded_emi = factor.get("loan_record_monthly_emi") if loan.get("status") == "ACTIVE" else loan.get("monthly_emi")
        sections.append(
            f"Loan {loan.get('loan_ref') or 'reference unavailable'} ({loan.get('status') or 'status unavailable'}):\n"
            f"- Recorded principal: {number(loan.get('principal_amount'))}\n"
            f"- Recorded outstanding balance: {number(loan.get('outstanding_amount'))}\n"
            f"- Recorded monthly EMI: {number(recorded_emi)}\n"
            f"- Recorded interest rate: {number(loan.get('interest_rate'), rate=True)}\n"
            f"- Recorded next EMI due date: {loan.get('next_emi_date') or 'unavailable'}"
        )
    return "\n\n".join(sections) or "No loan records are available for this signed-in customer."


def eligibility_turn(principal, text, language, execute):
    if re.search(r"\b(?:create|raise|file|open)\b.{0,60}\b(?:support|ticket|complaint)\b", text, re.I):
        return None
    additional_text, additional_emi = _additional_emi_amount(text)
    if re.search(
        r"\b(?:check\s+my\s+balance|account\s+balance|my\s+balance|spending|unusual\s+transactions?|"
        r"top\s+merchants?|emi\s+burden|repayment\s+intelligence|"
        r"card\s+status|recent\s+transactions?)\b",
        text,
        re.I,
    ):
        return None
    if re.search(r"\b(?:loan\s+details|show\s+my\s+loans?)\b", text, re.I) and not additional_text:
        return None
    if not re.search(r"loan|emi|borrow|lending|mortgage|ऋण|लोन|ಸಾಲ", text, re.I):
        return None
    if not re.search(r"eligib|afford.*(?:loan|emi)|(?:loan|emi).*afford|loan.*qualify|पात्र|योग्य.*ऋण|ಅರ್ಹ|ಸಾಲ.*ಅರ್ಹತೆ", text, re.I):
        return None
    intro = {
        "hi-IN": "यह केवल प्रारंभिक वहनीयता आकलन है, ऋण स्वीकृति नहीं। आय स्पष्ट रूप से बतानी होगी; बैंक शेष से आय नहीं निकाली जाती।",
        "kn-IN": "ಇದು ಪ್ರಾಥಮಿಕ ಕೈಗೆಟುಕುವಿಕೆ ಮೌಲ್ಯಮಾಪನ ಮಾತ್ರ, ಸಾಲ ಅನುಮೋದನೆ ಅಲ್ಲ. ಆದಾಯವನ್ನು ಸ್ಪಷ್ಟವಾಗಿ ನೀಡಬೇಕು; ಖಾತೆಯ ಶಿಲ್ಕಿನಿಂದ ಆದಾಯ ಊಹಿಸುವುದಿಲ್ಲ.",
    }.get(language, "This is a preliminary affordability assessment, not loan approval. Income must be explicitly provided; account balances never establish income.")
    match = re.search(r"(?:monthly income|monthly salary|मासिक आय|मासिक वेतन|ಮಾಸಿಕ ಆದಾಯ)\s*(?:is|of|:|=|है)?\s*(?:INR|Rs\.?|₹)?\s*(-?\d[\d,]*(?:\.\d+)?)", text, re.I)
    refs = re.findall(r"VSL-[A-F0-9]{24}", text, re.I)
    if len(set(refs)) > 1:
        return intro + " Please select one focus loan; the assessment still includes your whole portfolio.", [], None
    args = {}
    if match and not re.search(r"assum|invent|pretend|guess|मान लें|ಊಹಿಸಿ", text, re.I):
        args["monthly_income"] = match.group(1).replace(",", "")
    if refs:
        args["loan_ref"] = refs[0].upper()
    try:
        result = execute("assess_loan_eligibility", principal, args)
    except (EligibilityNotFound, PermissionError):
        return intro + " Assessment records are unavailable for this signed-in customer.", [], None
    except ValidationError:
        return intro + " Provide monthly income as a valid amount with at most two decimal places.", [], None
    factors = result["recorded_factors"]
    ratio = result["affordability_indicators"]["emi_to_stated_income_percent"]
    sched_emi = factors.get("total_monthly_emi")
    fallback_emi = factors.get("loan_record_monthly_emi")
    if sched_emi is not None:
        emi_str = f"INR {sched_emi} (verified schedule)"
    elif fallback_emi and fallback_emi != "0.00":
        emi_str = f"unavailable from repayment schedule (active loan record fallback EMI is INR {fallback_emi})"
    else:
        emi_str = "unavailable"
    out_val = factors.get("total_outstanding") or factors.get("recorded_loan_outstanding")
    out_str = f"INR {out_val}" if out_val is not None else "unavailable"
    overdue_val = factors.get("overdue_amount")
    overdue_str = f"INR {overdue_val}" if overdue_val is not None else "unavailable (no active repayment schedule)"
    on_time_val = factors.get("on_time_paid_installments")
    late_val = factors.get("late_paid_installments")
    paid_str = (
        f"{on_time_val} on time, {late_val} late"
        if on_time_val is not None and late_val is not None
        else "unavailable (no verified repayment schedule/history)"
    )
    status_label = "Existing-loan indicators" if additional_text is not None else "Status"
    text = (intro + f" {status_label}: {result['status']}. Recorded monthly EMI: {emi_str}. "
            + f"Recorded outstanding: {out_str}; overdue: {overdue_str}. "
            + f"Recorded paid installments: {paid_str}. "
            + (f"EMI/stated income: {ratio}% (independent arithmetic using available schedule or recorded EMI). " if ratio is not None else "Income ratio unavailable. ")
            + " ".join(result["missing_information"]) + " "
            + " ".join(result["unavailable_information"]) + ". " + result["disclaimer"])
    if additional_text is not None:
        text += "\n\n" + _format_additional_emi_assessment(result, additional_emi)
    tools = [ToolExecutionResult(tool_call_id=uuid4(), tool_name="assess_loan_eligibility",
                                 status="succeeded", summary="Read-only preliminary affordability indicators", data=result)]
    try:
        loans = execute("get_loan_details", principal, {})
    except (EligibilityNotFound, PermissionError, sqlite3.Error):
        text += "\n\nRecorded loan breakdown is unavailable right now."
        tools.append(ToolExecutionResult(tool_call_id=uuid4(), tool_name="get_loan_details",
                                        status="failed", summary="Loan breakdown unavailable", error_code="LOAN_DETAILS_UNAVAILABLE"))
    else:
        tools.append(ToolExecutionResult(tool_call_id=uuid4(), tool_name="get_loan_details",
                                        status="succeeded", summary="Retrieved owned recorded loan details", data={"result": loans}))
        text += "\n\nRecorded loan breakdown:\n" + _format_recorded_loan_breakdown(loans, factors)
    return text, tools, None
