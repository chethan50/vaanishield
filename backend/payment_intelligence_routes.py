"""Authenticated API routes for multichannel payment fraud intelligence and investigation."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.auth import get_authenticated_principal
from services.payment_investigation_service import (
    InvalidPaymentInvestigationRequest,
    PaymentTransactionNotFound,
    assess_payment_transaction,
    investigate_payment_transaction,
    investigate_portfolio_activity,
    list_payment_transactions,
)
from services.principal import CustomerPrincipal

router = APIRouter(prefix="/api/v1/me/payments", tags=["Payment Fraud Intelligence"])


def _handle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=401, detail="Authentication required.")
    if isinstance(exc, PaymentTransactionNotFound):
        return HTTPException(status_code=404, detail="Transaction not found.")
    if isinstance(exc, InvalidPaymentInvestigationRequest):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="Payment investigation service unavailable.")


@router.get("/transactions")
def get_payment_transactions(
    payment_method: str | None = Query(default=None, max_length=24),
    include_synthetic: bool = Query(default=True),
    only_suspicious: bool = Query(default=False),
    beneficiary: str | None = Query(default=None, max_length=160),
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return list_payment_transactions(
            principal,
            payment_method=payment_method,
            include_synthetic=include_synthetic,
            only_suspicious=only_suspicious,
            beneficiary=beneficiary,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        )
    except Exception as exc:
        raise _handle_error(exc) from None


@router.post("/transactions/{transaction_ref}/assess")
def post_payment_fraud_assessment(
    transaction_ref: str,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return assess_payment_transaction(principal, transaction_ref)
    except Exception as exc:
        raise _handle_error(exc) from None


@router.get("/transactions/{transaction_ref}/related")
def get_related_payment_transactions(
    transaction_ref: str,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        report = investigate_payment_transaction(principal, transaction_ref)
        return {
            "transaction_ref": transaction_ref,
            "related_transactions": report["related_transactions"],
            "disclosures": report["disclosures"],
        }
    except Exception as exc:
        raise _handle_error(exc) from None


@router.get("/transactions/{transaction_ref}/investigation")
def get_payment_investigation(
    transaction_ref: str,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return investigate_payment_transaction(principal, transaction_ref)
    except Exception as exc:
        raise _handle_error(exc) from None


@router.get("/investigations/portfolio")
def get_portfolio_payment_investigation(
    payment_method: str | None = Query(default=None, max_length=24),
    beneficiary: str | None = Query(default=None, max_length=160),
    focus: str | None = Query(default=None, max_length=32),
    start_date: date | None = None,
    end_date: date | None = None,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return investigate_portfolio_activity(
            principal,
            payment_method=payment_method,
            beneficiary=beneficiary,
            focus=focus,
            start_date=start_date,
            end_date=end_date,
        )
    except Exception as exc:
        raise _handle_error(exc) from None

