"""Deterministic what-if boundary: never routes a simulation to payment tools."""
import re
from uuid import uuid4
from backend.api_models import ToolExecutionResult
from services.agent_tools import execute_tool
from services.loan_simulation_service import SimulationError,SimulationNotFound
from services.loan_schedule_service import LoanScheduleValidationError
from pydantic import ValidationError

def simulation_turn(principal,text):
    if not re.search(r"what.?if|simulat|compare.*(?:accelerat|repayment plan|repayment strateg|loan strateg)|increase.*emi|extra.*(?:emi|payment|contribution)",text,re.I): return None
    if not re.search(r"loan|emi|repayment|extra.*payment|VSL-",text,re.I): return None
    loans=execute_tool("get_loan_details",principal,{})
    refs=re.findall(r"VSL-[A-F0-9]{24}",text,re.I)
    candidates=[l for l in loans if (not refs or l.get("loan_ref")==refs[0].upper())]
    kinds=[l for l in candidates if str(l.get("loan_type","")).lower() in text.lower()]
    if kinds: candidates=kinds
    if len(candidates)!=1:
        return "Choose one of your loans for a hypothetical simulation: "+"; ".join(str(l.get("loan_type"))+" "+str(l.get("loan_ref")) for l in candidates),[],None
    extra=re.search(r"extra(?: monthly)?(?: contribution| payment| emi)?\s*(?:of|by)?\s*(?:INR|Rs\.?|\u20b9)?\s*(\d+(?:\.\d+)?)",text,re.I)
    percentage=re.search(r"(?:increase|raise).{0,30}?(\d+(?:\.\d+)?)\s*%",text,re.I)
    amount=re.search(r"(?:increase|raise).{0,20}?emi\s*to\s*(?:INR|Rs\.?|\u20b9)?\s*(\d+(?:\.\d+)?)",text,re.I)
    strategy={"name":"Hypothetical accelerated plan"}
    if extra: strategy["extra_monthly"]=extra.group(1)
    if percentage: strategy["increase_percent"]=percentage.group(1)
    if amount: strategy["increased_emi"]=amount.group(1)
    if len(strategy)==1 or re.search(r"prepay|one.time|partial|extra\s+(?:monthly\s+)?-\s*\d|emi\s+to\s*-\s*\d",text,re.I):
        return "This is hypothetical only. Specify an extra monthly contribution (for example, extra monthly 1000), or increase EMI to an amount/by a percentage. For dated principal prepayments use the Loan Simulator form. No payment or repayment change will be created.",[],None
    try:
        result=execute_tool("simulate_loan",principal,{"loan_ref":candidates[0]["loan_ref"],"scenarios":[strategy]})
    except (SimulationError,SimulationNotFound,LoanScheduleValidationError,ValidationError):
        return "Simulation unavailable: check the loan schedule and simulation inputs in the Loan Simulator. No payment or change was made.",[],None
    base,sim=result["scenarios"]
    summary=f"Hypothetical only: baseline interest INR {base['total_interest']}; simulated interest INR {sim['total_interest']}; savings INR {sim['interest_savings']}; closure {sim['closure_date']}; {sim['months_saved']} months saved. No payment or schedule change. " + result["assumptions"]
    tool=ToolExecutionResult(tool_call_id=uuid4(),tool_name="simulate_loan",status="succeeded",summary="Read-only simulation",data=result)
    return summary,[tool],None
