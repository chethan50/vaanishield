"""Legacy agent action routes migrated to authenticated customer-scoped principals."""

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.auth import get_authenticated_principal
from services.banking_service import (
    get_account_balance,
    get_card_details,
    get_customer_profile_by_key,
    get_recent_transactions,
    search_transactions,
)
from services.principal import CustomerPrincipal

router = APIRouter(
    prefix="/api/agent",
    tags=["Gnani Agent Actions (Deprecated)"],
)


def _get_authenticated_profile(principal: CustomerPrincipal) -> dict:
    profile = get_customer_profile_by_key(principal.customer_key)
    if not profile:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired session.",
        )
    return profile


def _mask_account_number(value: str | None) -> str:
    raw = str(value or "")
    return f"••••{raw[-4:]}" if raw else ""


@router.post("/account-balance")
def agent_account_balance(
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    profile = _get_authenticated_profile(principal)
    raw_accounts = get_account_balance(profile["customer_id"])

    if not raw_accounts:
        raise HTTPException(
            status_code=404,
            detail="Account information unavailable.",
        )

    accounts = [
        {
            **{k: v for k, v in account.items() if k not in {"account_id", "customer_id"}},
            "account_number": _mask_account_number(account.get("account_number")),
        }
        for account in raw_accounts
    ]

    return {
        "success": True,
        "tool": "get_account_balance",
        "customer": {
            "customer_key": profile["customer_key"],
            "name": profile["name"],
        },
        "accounts": accounts,
        "currency": "INR",
        "data_type": "synthetic_demo_data",
    }


@router.post("/recent-transactions")
def agent_recent_transactions(
    limit: int = Query(default=5, ge=1, le=10),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    profile = _get_authenticated_profile(principal)
    transactions = get_recent_transactions(
        profile["customer_id"],
        limit=limit,
    )

    formatted_transactions = []

    for index, txn in enumerate(transactions, start=1):
        amount = float(txn.get("amount") or 0)

        formatted_transactions.append(
            f"{index}. "
            f"{txn.get('transaction_date', 'Date unavailable')} | "
            f"{txn.get('merchant') or 'Merchant unavailable'} | "
            f"INR {amount:,.2f} | "
            f"{txn.get('category') or 'Category unavailable'} | "
            f"{txn.get('transaction_type') or 'Type unavailable'} | "
            f"{txn.get('status') or 'Status unavailable'}"
        )

    return {
        "success": True,
        "tool": "get_recent_transactions",
        "customer_name": profile["name"],
        "transaction_count": len(transactions),
        "transaction_data": (
            "\n".join(formatted_transactions)
            if formatted_transactions
            else "No transactions found."
        ),
        "currency": "INR",
        "data_type": "synthetic_demo_data",
    }


@router.post("/search-transactions")
def agent_search_transactions(
    merchant: str | None = None,
    category: str | None = None,
    transaction_type: str | None = None,
    min_amount: float | None = Query(default=None, ge=0),
    max_amount: float | None = Query(default=None, ge=0),
    start_date: str | None = None,
    end_date: str | None = None,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    if (
        min_amount is not None
        and max_amount is not None
        and min_amount > max_amount
    ):
        raise HTTPException(
            status_code=400,
            detail="Minimum amount cannot exceed maximum amount.",
        )

    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be after end date.",
        )

    profile = _get_authenticated_profile(principal)

    transactions = search_transactions(
        customer_id=profile["customer_id"],
        merchant=merchant,
        category=category,
        transaction_type=transaction_type,
        min_amount=min_amount,
        max_amount=max_amount,
        start_date=start_date,
        end_date=end_date,
    )

    formatted = []

    for index, txn in enumerate(transactions, start=1):
        formatted.append(
            f"{index}. "
            f"{txn.get('transaction_date')} | "
            f"{txn.get('merchant')} | "
            f"INR {float(txn.get('amount') or 0):,.2f} | "
            f"{txn.get('category')} | "
            f"{txn.get('transaction_type')} | "
            f"{txn.get('status')}"
        )

    return {
        "success": True,
        "tool": "search_transactions",
        "customer_name": profile["name"],
        "transaction_count": len(transactions),
        "transaction_data": (
            "\n".join(formatted)
            if formatted
            else "No matching transactions found."
        ),
        "filters_applied": {
            "merchant": merchant,
            "category": category,
            "transaction_type": transaction_type,
            "min_amount": min_amount,
            "max_amount": max_amount,
            "start_date": start_date,
            "end_date": end_date,
        },
        "currency": "INR",
        "data_type": "synthetic_demo_data",
    }


# --------------------------------------------------
# CARD MANAGEMENT
# --------------------------------------------------

@router.post("/card-details")
def agent_card_details(
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    profile = _get_authenticated_profile(principal)
    raw_cards = get_card_details(profile["customer_id"])
    cards = [
        {key: value for key, value in card.items() if key != "card_id"}
        for card in raw_cards
    ]

    return {
        "success": True,
        "tool": "get_card_details",
        "customer_name": profile["name"],
        "card_count": len(cards),
        "cards": cards,
        "data_type": "synthetic_demo_data",
    }


@router.post("/request-card-block", deprecated=True)
@router.post("/confirm-card-block", deprecated=True)
def retired_agent_card_mutation(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    raise HTTPException(status_code=410,
        detail="Legacy card mutations are retired. Use the authenticated /api/v1/me/cards confirmation workflow.")
