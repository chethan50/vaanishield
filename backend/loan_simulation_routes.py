"""Authenticated, read-only loan simulations."""
from fastapi import APIRouter,Depends,HTTPException
from backend.auth import get_authenticated_principal
from backend.customer_routes import _customer_id
from services.loan_simulation_service import SimulationRequest,simulate,SimulationError,SimulationNotFound
from services.loan_schedule_service import LoanScheduleValidationError
router=APIRouter(prefix="/api/v1/me/loans",tags=["Loan Simulator"])
@router.post("/{loan_ref}/simulations")
def simulation(loan_ref:str,payload:SimulationRequest,principal=Depends(get_authenticated_principal)):
    try: return simulate(_customer_id(principal),loan_ref,payload)
    except SimulationNotFound: raise HTTPException(404,"Loan not found.") from None
    except (SimulationError,LoanScheduleValidationError) as exc: raise HTTPException(409,str(exc)) from None
