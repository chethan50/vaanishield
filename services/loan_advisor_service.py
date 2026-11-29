"""Evidence-backed advisory composition of Phases 3A-3D; no payment operations."""
import contextlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from pydantic import Field

from services.database import get_connection
from services.principal import CustomerPrincipal
from services.loan_eligibility_service import EligibilityInput, EligibilityNotFound, _assessment
from services.loan_health_service import _analyze_single_loan_conn
from services.repayment_intelligence_service import _analyze_loan_records, _build_intelligence_payload
from services.loan_simulation_service import Strategy, _simulate, SimulationError
from services.loan_schedule_service import LoanScheduleValidationError


class AdvisorInput(EligibilityInput):
    loan_ref: str | None = Field(default=None, pattern=r"^VSL-[A-F0-9]{24}$")
    scenarios: list[Strategy] = Field(default_factory=list, max_length=5)


DISCLAIMER = ("Advisory only; nothing has been executed or changed. Internal synthetic records are not independent bank verification. "
              "No lender policy, credit score, approval or guaranteed savings is implied. Income is stated, not verified. "
              "Living expenses and external debts are unknown; residual income is not disposable income.")


def get_loan_advice(principal, payload=None, *, as_of_date=None):
    inputs = AdvisorInput.model_validate(payload or {})
    if not isinstance(principal, CustomerPrincipal) or principal.expires_at <= datetime.now(timezone.utc):
        raise PermissionError("Authentication required.")
    day = as_of_date or datetime.now(timezone.utc).date()
    with localcontext() as ctx, contextlib.closing(get_connection()) as conn:
        ctx.prec, ctx.rounding = 28, ROUND_HALF_UP
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        revoked = conn.execute("SELECT 1 FROM revoked_sessions WHERE session_id=?", (str(principal.session_id),)).fetchone()
        session = conn.execute("SELECT revoked_at FROM auth_sessions WHERE session_id=?", (str(principal.session_id),)).fetchone()
        if revoked or (session and session[0]):
            raise PermissionError("Authentication required.")
        owner = conn.execute("SELECT customer_id FROM customers WHERE customer_key=?", (principal.customer_key,)).fetchone()
        if not owner:
            raise EligibilityNotFound("Customer not found.")
        loans = conn.execute("""SELECT l.*,r.loan_ref FROM loans l JOIN accounts a ON a.account_id=l.account_id
            LEFT JOIN loan_public_refs r ON r.loan_id=l.loan_id WHERE a.customer_id=? ORDER BY l.loan_id""", (owner[0],)).fetchall()
        if inputs.loan_ref is not None and not any(l['loan_ref'] == inputs.loan_ref for l in loans):
            raise EligibilityNotFound("Loan not found.")
        eligibility = _assessment(conn, loans, inputs.monthly_income, day, inputs.loan_ref)
        # Strict 3D record checks gate the older analyzers' fallback/estimate paths.
        valid_refs = {r['loan_ref'] for r in eligibility['recorded_factors']['loans'] if r['records_consistent'] and r['loan_ref']}
        records = [dict(l) for l in loans if l['loan_ref'] in valid_refs]
        income = inputs.monthly_income if inputs.monthly_income is not None and inputs.monthly_income > 0 else None
        health, analyses, usable_records, source_limitations = [], [], [], []
        for record in records:
            try:
                analysis = _analyze_single_loan_conn(conn,record,monthly_income=income,ref_date=day)
                repayment = _analyze_loan_records(conn,record,day)
            except (ValueError, TypeError, InvalidOperation, OverflowError):
                source_limitations.append('Existing analyzers cannot interpret core terms for '+record['loan_ref']+'. That loan is excluded from advisory calculations.')
                continue
            health.append(analysis)
            analyses.append(repayment)
            usable_records.append(record)
        records = usable_records
        valid_refs = {r['loan_ref'] for r in records}
        intelligence = _build_intelligence_payload(scope="PORTFOLIO",target_loan_ref=None,
            loan_analyses=analyses,ref_date=day,monthly_income=income)
        upcoming = intelligence['upcoming_obligations'].copy()
        seven = [r for a in analyses for r in a['upcoming_rows'] if day <= r['due_date'] <= day+timedelta(days=7)]
        upcoming.update(due_7_days_count=len(seven),due_7_days_amount=format(sum((r['emi_amount'] for r in seven),Decimal(0)),'.2f'))
        complete = len(records) == len(loans)
        sources = {
            'eligibility': eligibility,
            'health': health,
            'repayment': {k:intelligence[k] for k in ('monthly_emi_burden','repayment_concentration','repayment_reliability','overdue_summary','historical_consistency','financial_pressure','data_quality_warnings')},
            'upcoming': upcoming,
            'coverage': {'complete':complete,'included_loans':len(records),'excluded_loans':len(loans)-len(records),
                         'note':'Commitments cover consistent records only; excluded loans may add unknown obligations.'},
            'burden_trend': {'status':'UNAVAILABLE','reason':'Comparable historical EMI/income snapshots are not recorded. Increasing burden is not inferred.'},
            'simulations': [],
        }
        limitations = list(eligibility['missing_information']) + list(eligibility['unavailable_information']) + source_limitations
        if inputs.scenarios:
            simulation_ref = inputs.loan_ref or (loans[0]['loan_ref'] if len(loans)==1 else None)
            if not simulation_ref:
                limitations.append('Select an owned loan reference before requesting a hypothetical comparison.')
            elif simulation_ref not in valid_refs:
                limitations.append('Simulation unavailable: selected loan records are inconsistent.')
            else:
                try:
                    result = _simulate(owner[0],simulation_ref,{'scenarios':inputs.scenarios},_conn=conn)
                    sources['simulations'].append(result)
                except (SimulationError, LoanScheduleValidationError) as exc:
                    limitations.append('Simulation unavailable: '+str(exc))
        recommendations = []
        def add(code,priority,category,explanation,next_step,source,path,value,limitation):
            recommendations.append({'code':code,'priority':priority,'category':category,'explanation':explanation,
                'supporting_evidence':[{'source':source,'path':path,'value':value}], 'suggested_next_step':next_step,
                'limitations':[limitation], 'confidence':'RECORD_BACKED' if complete else 'PARTIAL_RECORDS'})
        if not complete:
            add('RECORD_REVIEW','HIGH','DATA_QUALITY','Some loan records are missing or inconsistent; complete portfolio advice is unavailable.',
                'Review the listed records through the existing loan/support screens.','coverage','excluded_loans',len(loans)-len(records),
                'No missing balances or schedules are imputed; other insights cover only consistent records.')
        overdue = intelligence['overdue_summary']
        if overdue['overdue_installment_count']:
            add('OVERDUE','HIGH','REPAYMENT_RISK',f"Recorded overdue installments total INR {overdue['accumulated_overdue_amount']}.",
                'Review overdue installments and resolve discrepancies before deciding on any separately confirmed payment.',
                'repayment','overdue_summary',overdue,'Original schedule amounts exclude penalties and daily interest.')
        late = intelligence['repayment_reliability']['late_paid_count']
        if late:
            add('LATE_HISTORY','MEDIUM','REPAYMENT_PATTERN',f'{late} recorded repayments were late.',
                'Review due dates and payment history for recurring timing problems.', 'repayment','repayment_reliability',intelligence['repayment_reliability'],
                'Historical lateness does not establish future default probability.')
        horizon = 7 if upcoming['due_7_days_count'] else 30
        if upcoming[f'due_{horizon}_days_count']:
            add('UPCOMING','MEDIUM' if horizon==7 else 'LOW','UPCOMING_OBLIGATIONS',f"INR {upcoming[f'due_{horizon}_days_amount']} is scheduled within {horizon} days.",
                'Review the listed dates and amounts against your own cash-flow plan.', 'upcoming',f'due_{horizon}_days_amount',upcoming[f'due_{horizon}_days_amount'],
                'Upcoming windows are cumulative scheduled commitments, not account debits.')
        clusters = intelligence['repayment_concentration']['emi_clusters']
        if clusters:
            add('EMI_CLUSTER','MEDIUM','TIMING_CONCENTRATION','Several installments fall within the existing seven-day clustering window.',
                'Review the clustered dates before planning other spending.', 'repayment','repayment_concentration.emi_clusters',clusters,
                'Clustering alone does not prove unaffordability.')
        pressure = intelligence['financial_pressure']
        if complete and income is not None and pressure['pressure_level'] in {'HIGH','CRITICAL'}:
            add('FINANCIAL_PRESSURE','HIGH','AFFORDABILITY','Existing repayment intelligence flags financial pressure.',
                'Review the stated-income ratio and overdue factors; confirm any missing expenses or liabilities.',
                'repayment','financial_pressure',pressure,'Existing project heuristics are informational, not lender eligibility rules.')
        if income is None:
            add('INCOME_MISSING','LOW','MISSING_INFORMATION','A positive explicitly stated income is unavailable; affordability is limited.',
                'Optionally provide monthly income for arithmetic indicators.', 'eligibility','user_provided_inputs',eligibility['user_provided_inputs'],
                'Income is never inferred from profile balances, deposits or transactions.')
        if not inputs.scenarios:
            for index, analysis in enumerate(health):
                interest = analysis['interest_burden']['remaining_projected_interest']
                if interest is not None and Decimal(interest)>0:
                    add('COMPARE_INTEREST_'+str(index),'LOW','INTEREST_REVIEW',
                        f"Loan {analysis['loan_ref']} has INR {interest} projected remaining interest.",
                        'Optionally enter an additional monthly principal contribution or dated one-time prepayment in the simulator to compare scenarios.',
                        'health',f'{index}.interest_burden.remaining_projected_interest',interest,
                        'No amount is recommended; fees, lender terms and unknown household expenses can change actual benefits.')
        for group_index,group in enumerate(sources['simulations']):
            for index,row in enumerate(group['scenarios'][1:],1):
                if Decimal(row['interest_savings']) > 0:
                    add(f'SAVINGS_{index}','LOW','HYPOTHETICAL_SAVINGS',f"Scenario {row['name']}: estimated interest savings INR {row['interest_savings']}, {row['months_saved']} months saved.",
                        'Review the simulator assumptions and discuss actual terms with your lender; no prepayment has been initiated.',
                        'simulations',f'{group_index}.scenarios.{index}',row,group['assumptions'])
        recommendations.sort(key=lambda r:({'HIGH':0,'MEDIUM':1,'LOW':2}[r['priority']],r['code']))
        return {'advisor_version':'LOAN_ADVISOR_V1','as_of_date':day.isoformat(),'scope':'OWNER_PORTFOLIO',
            'overall_situation':'PARTIAL_RECORDS' if not complete else ('ATTENTION_NEEDED' if any(r['priority']=='HIGH' for r in recommendations) else 'NO_HIGH_PRIORITY_FLAGS'),
            'sources':sources,'recommendations':recommendations,'limitations':limitations,'disclaimer':DISCLAIMER}
