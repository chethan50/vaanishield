"""Native preliminary affordability overview, without loan application controls."""
from decimal import Decimal, InvalidOperation
from frontend.api_client import APIError


def render_loan_eligibility(st, api):
    with st.expander("Loan Eligibility Intelligence — preliminary affordability"):
        st.caption("Not loan approval. No lender rules or bureau result are available. Income is optional user-provided information; balances are never used as income.")
        with st.form("loan-eligibility-form"):
            income = st.text_input("Explicit monthly income (optional, INR)", value="")
            run = st.form_submit_button("Assess preliminary affordability")
        if run:
            payload = {}
            try:
                if income.strip():
                    value = Decimal(income.strip())
                    if not value.is_finite() or abs(value) > Decimal("1000000000") or value.as_tuple().exponent < -2:
                        raise ValueError()
                    payload["monthly_income"] = str(value)
                with st.spinner("Reading recorded loan factors..."):
                    result = api.assess_loan_eligibility(payload)
                st.info(result["status"] + ": " + result["disclaimer"])
                factors = result["recorded_factors"]
                if factors.get("loans"):
                    st.dataframe(factors["loans"], hide_index=True, width="stretch")
                for item in result["missing_information"]:
                    st.warning(item)
                with st.popover("View Affordability Factors & Diagnostic Details"):
                    st.json({
                        "recorded_financial_factors": {k: v for k, v in factors.items() if k != "loans"},
                        "user_provided_inputs": result["user_provided_inputs"],
                        "affordability_indicators": result["affordability_indicators"],
                        "unavailable_information": result["unavailable_information"],
                        "assumptions": result["assumptions"],
                    })
            except (InvalidOperation, ValueError):
                st.error("Enter a finite monthly income with at most two decimal places, within INR 1 billion.")
            except APIError as exc:
                st.error(str(exc))
