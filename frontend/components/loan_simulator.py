"""Native hypothetical loan comparison; no payment controls."""
from frontend.api_client import APIError

def render_loan_simulator(st,api,loan_ref):
    with st.expander("Loan Simulator - hypothetical only"):
        st.caption("No payment, bank approval or schedule change. Dated prepayments apply after EMI on the next scheduled due date; no daily interest or fees are modeled.")
        with st.form("loan-simulator-"+loan_ref):
            extra=st.text_input("Extra monthly contribution",value="0")
            increased=st.text_input("Increased EMI amount (optional)",value="")
            percent=st.text_input("EMI increase percentage (optional)",value="")
            prepay=st.text_input("One-time principal prepayment",value="0")
            when=st.date_input("Requested prepayment date")
            run=st.form_submit_button("Compare hypothetical plans")
        if run:
            from services.loan_simulation_service import SimulationRequest
            from pydantic import ValidationError
            from decimal import Decimal,InvalidOperation
            try:
                strategy={"name":"Your hypothetical plan","extra_monthly":extra}
                if increased.strip():strategy["increased_emi"]=increased
                if percent.strip():strategy["increase_percent"]=percent
                amount=Decimal(prepay)
                if not amount.is_finite() or amount<0:raise ValueError()
                if amount:strategy["prepayments"]=[{"amount":prepay,"date":when.isoformat()}]
                request=SimulationRequest(scenarios=[strategy])
                with st.spinner("Calculating hypothetical repayment..."):
                    result=api.simulate_loan(loan_ref,request.model_dump(mode="json"))
                st.info(result["assumptions"])
                st.dataframe([{k:v for k,v in row.items() if k!="installments"} for row in result["scenarios"]],hide_index=True)
                for row in result["scenarios"]:
                    st.markdown("**"+row["name"]+" - monthly breakdown**")
                    st.dataframe(row["installments"],hide_index=True)
            except (ValidationError,InvalidOperation,ValueError):st.error("Enter valid nonnegative amounts and choose an EMI amount or percentage.")
            except APIError as exc:st.error(str(exc))
