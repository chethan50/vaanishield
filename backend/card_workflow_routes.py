"""Authenticated incidents, replacement review and simulated lifecycle APIs."""
from fastapi import APIRouter, Depends, HTTPException

from backend.auth import get_authenticated_principal
from backend.api_models import (CardIncidentRequest, CardReplacementCreate, CardReplacementAddressUpdate,
    CardWorkflowPrepare, CardWorkflowConfirmation, ConfirmationResponse)
from services.principal import CustomerPrincipal
from services import card_workflows as workflows
from services.pending_action_service import (create_card_pending_action, confirm_card_pending_action,
    PendingActionNotFound, PendingActionConflict, PendingActionConfigurationError)

router=APIRouter(prefix="/api/v1/me",tags=["Synthetic Card Incidents and Replacements"])


def _call(function,*args,**kwargs):
    try:
        return function(*args,**kwargs)
    except PermissionError:
        raise HTTPException(401,"Authentication required.") from None
    except PendingActionNotFound as exc:
        raise HTTPException(404,str(exc)) from None
    except PendingActionConflict as exc:
        raise HTTPException(409,str(exc)) from None
    except PendingActionConfigurationError:
        raise HTTPException(503,"Confirmation is temporarily unavailable.") from None


@router.post("/cards/{card_ref}/incidents")
def propose_incident(card_ref: str, payload: CardIncidentRequest,
                     principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(workflows.propose_incident,principal,card_ref,payload.category)


@router.get("/card-incidents")
def incidents(card_ref: str | None=None,principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(workflows.list_incidents,principal,card_ref=card_ref)


@router.post("/cards/{card_ref}/workflow-confirmations",response_model=ConfirmationResponse)
def confirm_workflow(card_ref: str,payload: CardWorkflowConfirmation,
                     principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(confirm_card_pending_action,principal,payload.confirmation_id,card_ref=card_ref,
        operation=payload.operation,confirmed=payload.confirmed,address_confirmed=payload.address_confirmed)


@router.post("/cards/{card_ref}/replacements",status_code=201)
def create_replacement(card_ref: str,payload: CardReplacementCreate,
                       principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(workflows.create_replacement,principal,card_ref,payload.reason,payload.idempotency_key,
        payload.delivery_address.model_dump() if payload.delivery_address else None)


@router.get("/card-replacements")
def replacements(card_ref: str | None=None,principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(workflows.list_replacements,principal,card_ref=card_ref)


@router.get("/card-replacements/{replacement_ref}")
def replacement(replacement_ref: str,principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(workflows.get_replacement,principal,replacement_ref)


@router.patch("/card-replacements/{replacement_ref}/delivery-address")
def address(replacement_ref: str,payload: CardReplacementAddressUpdate,
            principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return _call(workflows.update_address,principal,replacement_ref,payload.delivery_address.model_dump())


@router.post("/card-replacements/{replacement_ref}/prepare")
def prepare(replacement_ref: str,payload: CardWorkflowPrepare,
            principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    row=_call(workflows.get_replacement,principal,replacement_ref,include_address=False)
    return _call(create_card_pending_action,principal,row["card_ref"],payload.operation,replacement_ref=replacement_ref)


@router.post("/card-replacements/{replacement_ref}/cancel-request")
def cancel(replacement_ref: str,principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    return prepare(replacement_ref,CardWorkflowPrepare(operation="cancel_card_replacement"),principal)


@router.post("/card-replacements/{replacement_ref}/confirm",response_model=ConfirmationResponse)
def confirm_replacement(replacement_ref: str,payload: CardWorkflowConfirmation,
                        principal: CustomerPrincipal=Depends(get_authenticated_principal)):
    row=_call(workflows.get_replacement,principal,replacement_ref,include_address=False)
    if payload.operation not in workflows.TRANSITIONS:
        raise HTTPException(409,"A replacement lifecycle operation is required.")
    return _call(confirm_card_pending_action,principal,payload.confirmation_id,card_ref=row["card_ref"],
        operation=payload.operation,confirmed=payload.confirmed,address_confirmed=payload.address_confirmed,
        replacement_ref=replacement_ref)
