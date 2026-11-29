"""Owner-only read-only preliminary affordability endpoints."""
from fastapi import APIRouter, Depends, HTTPException
from backend.auth import get_authenticated_principal
from services.loan_eligibility_service import EligibilityInput, EligibilityNotFound, assess_eligibility

router = APIRouter(prefix="/api/v1/me", tags=["Preliminary Loan Affordability"])


def _assess(principal, payload, loan_ref=None):
    try:
        return assess_eligibility(principal, payload, loan_ref=loan_ref)
    except PermissionError:
        raise HTTPException(401, "Authentication required.") from None
    except EligibilityNotFound:
        raise HTTPException(404, "Assessment records not found.") from None


@router.post("/loan-eligibility")
def portfolio(payload: EligibilityInput, principal=Depends(get_authenticated_principal)):
    return _assess(principal, payload)


@router.post("/loans/{loan_ref}/eligibility")
def focused(loan_ref: str, payload: EligibilityInput, principal=Depends(get_authenticated_principal)):
    return _assess(principal, payload, loan_ref)
