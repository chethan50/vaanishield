"""Authenticated read-only portfolio loan advice."""
from fastapi import APIRouter, Depends, HTTPException
from backend.auth import get_authenticated_principal
from services.loan_advisor_service import AdvisorInput, get_loan_advice
from services.loan_eligibility_service import EligibilityNotFound

router = APIRouter(prefix="/api/v1/me", tags=["Loan Advisor"])


def _advice(principal, payload):
    try:
        return get_loan_advice(principal, payload)
    except PermissionError:
        raise HTTPException(401, "Authentication required.") from None
    except EligibilityNotFound:
        raise HTTPException(404, "Loan records not found.") from None


@router.post("/loan-advisor")
def portfolio(payload: AdvisorInput, principal=Depends(get_authenticated_principal)):
    return _advice(principal, payload)


@router.post("/loans/{loan_ref}/advisor")
def focused(loan_ref: str, payload: AdvisorInput, principal=Depends(get_authenticated_principal)):
    if payload.loan_ref is not None and payload.loan_ref != loan_ref:
        raise HTTPException(422, "Choose one consistent loan reference.")
    return _advice(principal, payload.model_copy(update={"loan_ref":loan_ref}))
