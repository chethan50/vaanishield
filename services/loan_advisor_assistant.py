"""Deterministic advisory presentation, with no execution tools."""
import re
from uuid import uuid4
from pydantic import ValidationError
from backend.api_models import ToolExecutionResult
from services.loan_eligibility_service import EligibilityNotFound
from services.loan_eligibility_assistant import _format_recorded_loan_breakdown


def advisor_turn(principal, text, language, execute):
    if re.search(r"\b(?:create|raise|file|open)\b.{0,60}\b(?:support|ticket|complaint)\b", text, re.I):
        return None
    # Leave affordability to the native handler and compound banking reads to
    # the existing coordinator; an adjacent additional-EMI phrase is not enough
    # to take over a request for loan details or another banking capability.
    if re.search(
        r"\b(?:afford\w*|eligib\w*|loan\s+details|show\s+(?:me\s+)?my\s+(?:existing\s+)?loans?|"
        r"account\s+balance|check\s+my\s+balance|my\s+balance|spending|top\s+merchants?|"
        r"recent\s+transactions?|card\s+status|emi\s+burden|repayment\s+intelligence)\b",
        text, re.I,
    ):
        return None
    extra = re.search(r"(?:additional|extra)(?: monthly)?(?: principal| contribution| payment| EMI)?\s*(?:of|by)?\s*(?:INR|Rs\.?|₹)?\s*(-?\d[\d,]*(?:\.\d+)?)",text,re.I)
    additional_emi = re.search(r"\badditional\s+(?:monthly\s+)?EMIs?\b", text, re.I)
    monthly_contribution = extra is not None and re.match(r"additional\b", extra.group(0), re.I) and (
        re.search(r"\bmonthly\b", extra.group(0), re.I)
        or re.match(r"\s+(?:every|each|per|a)\s+month\b", text[extra.end():], re.I)
    )
    intent = re.search(r"loan.*(?:advi|review|focus)|(?:focus|review).*loan|EMIs?.*(?:together|cluster)|falling behind.*repay|reduce.*interest|interest.*saving|loan health review|ऋण.*(?:समीक्षा|सलाह)|साथ.*ईएमआई|ಸಾಲ.*(?:ಸಲಹೆ|ಪರಿಶೀಲನೆ)",text,re.I)
    if not (intent or additional_emi or monthly_contribution):
        return None
    intro = {"hi-IN":"यह केवल ऋण सलाह है; कोई भुगतान या बदलाव नहीं किया गया है। ",
             "kn-IN":"ಇದು ಸಾಲ ಸಲಹೆ ಮಾತ್ರ; ಯಾವುದೇ ಪಾವತಿ ಅಥವಾ ಬದಲಾವಣೆ ಮಾಡಿಲ್ಲ. "}.get(language,"Loan advice only; no payment or change has been made. ")
    args = {}
    refs = re.findall(r"VSL-[A-F0-9]{24}",text,re.I)
    if len(set(r.upper() for r in refs))>1:
        return intro+"Choose one owned loan for a hypothetical scenario; advice still covers the portfolio.",[],None
    if refs:
        args['loan_ref']=refs[0].upper()
    income = re.search(r"(?:monthly income|मासिक आय|ಮಾಸಿಕ ಆದಾಯ)\s*(?:is|:|=)?\s*(?:INR|Rs\.?|₹)?\s*(-?\d[\d,]*(?:\.\d+)?)",text,re.I)
    if income and not re.search(r"assum|invent|guess|मान लें|ಊಹಿಸಿ",text,re.I):
        args['monthly_income']=income.group(1).replace(',','')
    if extra:
        args['scenarios']=[{'name':'Requested extra monthly principal','extra_monthly':extra.group(1).replace(',','')}]
    try:
        result = execute('get_loan_advice',principal,args)
    except (EligibilityNotFound,PermissionError):
        return intro+'Loan records are unavailable for this signed-in customer.',[],None
    except ValidationError:
        return intro+'Enter valid explicit income and nonnegative contribution amounts with at most two decimal places.',[],None
    summary = intro + result['overall_situation'] + '. '
    eligibility = result['sources']['eligibility']
    factors = eligibility['recorded_factors']
    loans = []
    for health in result['sources']['health']:
        overview = health['overview']
        loans.append({
            'loan_ref': health['loan_ref'], 'status': overview['loan_status'],
            'principal_amount': overview['original_principal'],
            'outstanding_amount': overview['current_outstanding_principal'],
            'monthly_emi': overview['monthly_emi'],
            'interest_rate': overview['annual_interest_rate'],
            'next_emi_date': overview['next_emi_due_date'],
        })
    breakdown = _format_recorded_loan_breakdown(loans, factors)
    if not loans and factors['loans']:
        breakdown = 'Loan records exist, but no consistent loan overview is available; review the reported record problems.'
    summary += '\n\nRecorded loan breakdown:\n' + breakdown
    summary += '\nAdvisor overview due dates use the active recorded schedule where available, otherwise the recorded loan due date. '
    if factors['total_monthly_emi'] is None:
        summary += 'Schedule-verified EMI, overdue totals and paid-installment history are unavailable for the complete portfolio; missing schedule data is not zero activity. '
    else:
        summary += (f"Schedule-verified monthly EMI: INR {factors['total_monthly_emi']}; "
                    f"recorded overdue: INR {factors['overdue_amount']}; "
                    f"paid installments: {factors['on_time_paid_installments']} on time, {factors['late_paid_installments']} late. ")
    ratio = eligibility['affordability_indicators']['emi_to_stated_income_percent']
    if ratio is not None:
        summary += f"Independently calculated EMI/stated income: {ratio}%. "
    summary += 'Affordability cannot be established without verified income, living expenses and external liabilities.\n\n'
    for recommendation in result['recommendations'][:4]:
        summary += recommendation['priority']+': '+recommendation['explanation']+' Next: '+recommendation['suggested_next_step']+' '
    for simulation in result['sources']['simulations']:
        for row in simulation['scenarios'][1:]:
            summary += (f"Requested hypothetical scenario: estimated interest savings INR {row['interest_savings']}, "
                        f"{row['months_saved']} months saved, estimated closure {row['closure_date']}. ")
        summary += simulation['assumptions']+' '
    summary += ' '.join(result['limitations'])+' '+result['disclaimer']
    return summary,[ToolExecutionResult(tool_call_id=uuid4(),tool_name='get_loan_advice',status='succeeded',
        summary='Read-only evidence-backed loan advice',data=result)],None
