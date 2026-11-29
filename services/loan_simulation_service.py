"""Read-only monthly reducing-balance what-if calculations. No payment imports."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import contextlib
from pydantic import BaseModel, ConfigDict, Field
from services.loan_schedule_service import _to_decimal, _parse_iso_date, _resolve_customer_id
from services.banking_service import _resolve_customer_loan
from services.database import get_connection
from services.repayment_intelligence_service import _load_active_schedule_and_rows

Q=Decimal("0.01")
def money(v): return v.quantize(Q,rounding=ROUND_HALF_UP)
def fmt(v): return format(money(v),".2f")
class SimulationError(ValueError): pass
class SimulationNotFound(LookupError): pass
class Prepayment(BaseModel):
    model_config=ConfigDict(extra="forbid")
    amount: Decimal=Field(gt=0,le=Decimal("1000000000"),max_digits=14,decimal_places=2)
    date: date
class Strategy(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: str=Field(default="Accelerated",min_length=1,max_length=60)
    extra_monthly: Decimal=Field(default=Decimal(0),ge=0,le=Decimal("1000000000"),max_digits=14,decimal_places=2)
    increased_emi: Decimal | None=Field(default=None,gt=0,le=Decimal("1000000000"),max_digits=14,decimal_places=2)
    increase_percent: Decimal | None=Field(default=None,gt=0,le=1000,max_digits=7,decimal_places=2)
    prepayments: list[Prepayment]=Field(default_factory=list,max_length=24)
class SimulationRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    scenarios: list[Strategy]=Field(default_factory=list,max_length=5)

ASSUMPTIONS=("Hypothetical only; not bank-approved. No account debit, payment proposal or schedule change. "
    "Monthly reducing balance, ROUND_HALF_UP to paise. Scheduled EMI pays interest first. "
    "Extra monthly contribution and explicit principal prepayments follow that EMI. "
    "A dated prepayment applies on the first scheduled due date on or after its date, after that EMI; "
    "no daily accrual, fees, penalties or rate changes are modeled. Final installment is adjusted. "
    "Dates follow the existing schedule. Overdue installments are modeled on their original dates, not as a payment quote.")

def simulate(customer_ref,loan_ref,request):
    with localcontext() as ctx:
        ctx.prec=28
        ctx.rounding=ROUND_HALF_UP
        return _simulate(customer_ref,loan_ref,request)


def _simulate(customer_ref,loan_ref,request, *, _conn=None):
    request=SimulationRequest.model_validate(request)
    customer_id=_resolve_customer_id(customer_ref)
    with (contextlib.closing(get_connection()) if _conn is None else contextlib.nullcontext(_conn)) as conn:
        if _conn is None:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
        loan=_resolve_customer_loan(conn,customer_id,loan_ref)
        if not loan: raise SimulationNotFound("Loan not found.")
        principal=_to_decimal(loan["outstanding_amount"],"outstanding principal")
        rate=_to_decimal(loan["interest_rate"],"interest rate")
        if principal<0 or principal>Decimal("1000000000") or rate<0 or rate>100: raise SimulationError("Invalid loan principal or rate.")
        principal=money(principal)
        if principal==0:
            if any(s.extra_monthly or s.increased_emi or s.increase_percent or s.prepayments for s in request.scenarios):
                raise SimulationError("No outstanding principal to accelerate.")
            return {"loan_ref":loan_ref,"assumptions":ASSUMPTIONS,"scenarios":[{"name":s.name,"monthly_contribution":"0.00","total_interest":"0.00","total_repayment":"0.00","closure_date":None,"duration_months":0,"interest_savings":"0.00","months_saved":0,"installments":[]} for s in [Strategy(name="Baseline")]+request.scenarios]}
        if loan["status"]!="ACTIVE": raise SimulationError("Outstanding loan must be ACTIVE.")
        schedule,rows=_load_active_schedule_and_rows(conn,loan["loan_id"])
        if not schedule or not rows or len(rows)>600: raise SimulationError("A complete active schedule of at most 600 months is required.")
        remaining=[]; seen_unpaid=False
        for row in rows:
            if row["status"]=="PAID":
                if seen_unpaid or not row["paid_at"] or money(_to_decimal(row["paid_amount"],"paid amount"))!=money(_to_decimal(row["emi_amount"],"EMI")):
                    raise SimulationError("Inconsistent payment history.")
            else:
                seen_unpaid=True
                if row["status"] not in {"SCHEDULED","OVERDUE"}: raise SimulationError("Unsupported installment status.")
                if row["paid_at"] or row["paid_amount"] not in (None,0,0.0,"0.00"): raise SimulationError("Partial or inconsistent repayment is unsupported.")
                remaining.append(row)
        if not remaining: raise SimulationError("Outstanding principal conflicts with completed schedule.")
        balance=principal; previous=None
        for row in remaining:
            due=_parse_iso_date(row["due_date"])
            opening=money(_to_decimal(row["opening_principal"],"opening"))
            interest=money(opening*rate/1200)
            component=money(_to_decimal(row["principal_component"],"principal component"))
            closing=money(_to_decimal(row["closing_principal"],"closing"))
            emi=money(_to_decimal(row["emi_amount"],"EMI"))
            if opening!=balance or component<0 or component>opening or closing!=opening-component or money(_to_decimal(row["interest_component"],"interest"))!=interest or emi!=component+interest or (previous and due<=previous):
                raise SimulationError("Loan balance, rate or schedule is inconsistent; simulation unavailable.")
            previous=due;balance=closing
        if balance!=0: raise SimulationError("Schedule does not close the outstanding principal.")
        emi=money(_to_decimal(schedule["emi_amount"],"monthly EMI"))
        if emi<=0: raise SimulationError("Invalid scheduled EMI.")
        results=[]
        for strategy in [Strategy(name="Baseline")]+request.scenarios:
            if strategy.increased_emi is not None and strategy.increase_percent is not None: raise SimulationError("Choose an EMI amount or percentage, not both.")
            regular=strategy.increased_emi if strategy.increased_emi is not None else money(emi*(Decimal(1)+(strategy.increase_percent or Decimal(0))/Decimal(100)))
            if regular<emi: raise SimulationError("Increased EMI cannot be lower than the scheduled EMI.")
            if regular+strategy.extra_monthly>principal+money(principal*rate/1200): raise SimulationError("Monthly contribution exceeds the initial payoff amount.")
            if sum((p.amount for p in strategy.prepayments),Decimal(0))>principal: raise SimulationError("Prepayments exceed outstanding principal.")
            first=_parse_iso_date(remaining[0]["due_date"]);last=_parse_iso_date(remaining[-1]["due_date"])
            if any(p.date<first or p.date>last for p in strategy.prepayments): raise SimulationError("Prepayment dates must fall within the remaining schedule.")
            pending=list(strategy.prepayments);balance=principal;interest_total=Decimal(0);total=Decimal(0);items=[]
            for idx,row in enumerate(remaining):
                due=_parse_iso_date(row["due_date"]);opening=balance;interest=money(balance*rate/1200)
                scheduled=money(_to_decimal(row["emi_amount"],"EMI"))
                payment=min(balance+interest,scheduled+(regular-emi))
                if idx==len(remaining)-1: payment=balance+interest
                if payment<=interest: raise SimulationError("EMI does not amortize the loan.")
                principal_paid=payment-interest;balance-=principal_paid
                extra=min(balance,strategy.extra_monthly);balance-=extra
                selected=[p for p in pending if p.date<=due]
                prepay=min(balance,sum((p.amount for p in selected),Decimal(0)));balance-=prepay
                pending=[p for p in pending if p.date>due]
                interest_total+=interest;total+=payment+extra+prepay
                items.append({"due_date":due.isoformat(),"opening_principal":fmt(opening),"emi_payment":fmt(payment),"interest":fmt(interest),"emi_principal":fmt(principal_paid),"extra_principal":fmt(extra),"prepayment_principal":fmt(prepay),"total_payment":fmt(payment+extra+prepay),"closing_principal":fmt(balance)})
                if balance==0: break
            applied=sum((Decimal(r["prepayment_principal"]) for r in items),Decimal(0))
            unused=sum((p.amount for p in strategy.prepayments),Decimal(0))-applied
            result={"name":strategy.name,"monthly_contribution":fmt(regular+strategy.extra_monthly),"unused_requested_prepayment":fmt(unused),"total_interest":fmt(interest_total),"total_repayment":fmt(total),"duration_months":len(items),"closure_date":items[-1]["due_date"],"installments":items}
            base=results[0] if results else result
            result.update(interest_savings=fmt(Decimal(base["total_interest"])-interest_total),months_saved=base["duration_months"]-len(items))
            results.append(result)
        return {"loan_ref":loan_ref,"assumptions":ASSUMPTIONS,"scenarios":results}
