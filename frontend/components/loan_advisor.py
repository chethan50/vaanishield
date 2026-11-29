"""Native advisory review: recorded facts, indicators and simulations stay distinct."""
from decimal import Decimal, InvalidOperation
from frontend.api_client import APIError


def render_loan_advisor(st, api, loans):
    with st.expander("Proactive Loan Advisor"):
        st.caption("Advice only. No payment, prepayment or schedule change is initiated. No guaranteed savings or approval.")
        with st.form('loan-advisor-form'):
            income = st.text_input('Stated monthly income (optional, INR)', value='')
            refs = [l['loan_ref'] for l in loans if l.get('loan_ref')]
            ref = st.selectbox('Loan for hypothetical comparison', ['No scenario']+refs)
            extra = st.text_input('Additional monthly principal (optional, INR)',value='')
            prepay = st.text_input('One-time principal prepayment (optional, INR)',value='')
            when = st.date_input('Requested prepayment date')
            run = st.form_submit_button('Review loan advice')
        if run:
            try:
                payload={}
                def amount(raw):
                    value=Decimal(raw)
                    if not value.is_finite() or abs(value)>Decimal('1000000000') or value.as_tuple().exponent < -2:
                        raise ValueError()
                    return str(value)
                if income.strip():payload['monthly_income']=amount(income.strip())
                if extra.strip() or prepay.strip():
                    if ref=='No scenario':raise ValueError()
                    scenario={'name':'Your hypothetical strategy'}
                    if extra.strip():
                        scenario['extra_monthly']=amount(extra.strip())
                        if Decimal(scenario['extra_monthly'])<0:raise ValueError()
                    if prepay.strip():
                        value=amount(prepay.strip())
                        if Decimal(value)<=0:raise ValueError()
                        scenario['prepayments']=[{'amount':value,'date':when.isoformat()}]
                    payload.update(loan_ref=ref,scenarios=[scenario])
                with st.spinner('Combining recorded loan intelligence...'):
                    result=api.get_loan_advice(payload)
                st.info(result['overall_situation']+': '+result['disclaimer'])
                for row in result['recommendations']:
                    with st.container(border=True):
                        st.markdown('**'+row['priority']+' · '+row['category']+'**')
                        st.write(row['explanation'])
                        st.write('Suggested next step: '+row['suggested_next_step'])
                        if row.get('limitations'):
                            st.caption('Limitations: ' + '; '.join(str(x) for x in row['limitations']) if isinstance(row['limitations'], list) else str(row['limitations']))
                        st.caption('Confidence: ' + str(row['confidence']))
                        with st.popover('Supporting evidence — '+row['code']):
                            st.json(row['supporting_evidence'])
                sources=result['sources']
                with st.popover('View Calculation & Diagnostic Details'):
                    st.json({
                        'recorded_financial_facts': sources['eligibility']['recorded_factors'],
                        'upcoming_scheduled_commitments': sources['upcoming'],
                        'calculated_indicators': sources['eligibility']['affordability_indicators'],
                        'coverage_risks': sources['coverage'],
                        'repayment_risks': sources['repayment'],
                        'emi_burden_trend': sources['burden_trend'],
                        'hypothetical_simulations': sources['simulations'],
                        'limitations': result['limitations'],
                    })
            except (InvalidOperation,ValueError):
                st.error('Enter finite amounts with at most two decimal places and select a loan for any scenario.')
            except APIError as exc:
                st.error(str(exc))
