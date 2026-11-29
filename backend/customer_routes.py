"""Authenticated self-service reads for the synthetic demo dashboard."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from backend.api_models import (
    AccountFreezeConfirmRequest,
    AccountFreezeConfirmResponse,
    AccountFreezeProposalRequest,
    AccountFreezeProposalResponse,
    AccountSecurityAuditEvent,
    CardBlockConfirmPayload,
    CardBlockConfirmResponse,
    CardBlockRequestPayload,
    CardBlockRequestResponse,
    CardFreezeRequest,
    CardFreezeProposalRequest,
    CardFreezeResponse,
    LoanEmiPaymentChallengeRequest,
    LoanEmiPaymentChallengeResponse,
    LoanEmiPaymentConfirmRequest,
    LoanEmiPaymentConfirmResponse,
    LoanEmiPaymentHistoryResponse,
    LoanEmiPaymentRecord,
    LoanRepaymentLedgerResponse,
    LoanRepaymentSchedule,
    LoanRepaymentScheduleStateResponse,
    LoanScheduleGenerateRequest,
    PortfolioLoanHealthResponse,
    ProfileAuditEvent,
    RepaymentIntelligenceResponse,
    SelfServiceAccount,
    SelfServiceBalance,
    SelfServiceCard,
    SelfServiceFinancialSummary,
    SelfServiceLoan,
    SelfServiceProfile,
    SelfServiceProfileUpdateRequest,
    SelfServiceProfileUpdateResponse,
    SelfServiceTransaction,
    SingleLoanHealthResponse,
)
from backend.auth import get_authenticated_principal
from services.account_statement_service import (
    StatementTokenError,
    consume_statement_download_token,
    generate_account_statement,
)
from services.account_security_service import (
    AccountSecurityConflict,
    AccountSecurityNotFound,
    AccountSecurityValidationError,
    confirm_account_status_change,
    list_account_security_audit_events,
    request_account_status_change,
)
from services.profile_service import (
    ProfileAuthError,
    ProfileConflictError,
    ProfileNotFoundError,
    ProfileValidationError,
    get_authenticated_profile,
    list_profile_audit_events,
    update_authenticated_profile,
)
from services.banking_service import (
    AccountNotFoundError,
    get_account_balance,
    get_account_detail,
    get_card_details,
    get_customer_profile_by_key,
    get_loan_details,
    get_recent_transactions,
    resolve_customer_loan,
    search_transactions,
)
from services.loan_schedule_service import (
    LoanScheduleConflictError,
    LoanScheduleNotFoundError,
    LoanScheduleValidationError,
    generate_loan_repayment_schedule,
    get_loan_repayment_schedule,
    get_loan_repayments,
)
from services.customer_context import get_customer_context, get_latest_transaction_period
from services.financial_advisor import (
    compare_monthly_spending,
    generate_financial_advisory_report,
)
from services.financial_intelligence import (
    get_category_breakdown,
    get_financial_insights,
    get_monthly_series,
    get_top_merchants,
)
from services.principal import CustomerPrincipal
from services.pending_action_service import (
    create_card_pending_action, confirm_card_pending_action,
    PendingActionNotFound, PendingActionConflict,
)
from services.loan_health_service import (
    LoanHealthNotFoundError,
    get_loan_health,
    get_portfolio_loan_health,
)
from services.repayment_intelligence_service import (
    RepaymentIntelligenceNotFoundError,
    get_loan_repayment_intelligence,
    get_portfolio_repayment_intelligence,
)
from services.loan_payment_service import (
    LoanPaymentConflictError,
    LoanPaymentNotFoundError,
    LoanPaymentValidationError,
    confirm_emi_payment,
    create_emi_payment_challenge,
    get_emi_payment_result,
    get_loan_payment_history,
)
from services.transaction_risk_persistence import ensure_transaction_public_refs


router = APIRouter(prefix="/api/v1/me", tags=["Authenticated Customer Data"])


def _customer_id(principal: CustomerPrincipal) -> int:
    """Resolve the internal ID only from the authenticated stable customer key."""
    profile = get_customer_profile_by_key(principal.customer_key)
    if profile is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    return profile["customer_id"]


def _mask_account_number(value: str | None) -> str:
    value = str(value or "")
    return f"••••{value[-4:]}" if value else ""


def _project_accounts(accounts: list[dict]) -> list[dict]:
    return [
        {
            "account_type": account.get("account_type", ""),
            "account_number": _mask_account_number(account.get("account_number")),
            "balance": account.get("balance", 0),
            "status": account.get("status", ""),
            **{key: account[key] for key in ("account_ref", "opened_at", "source_application_ref") if account.get(key) is not None},
        }
        for account in accounts
    ]


def _safe_accounts(customer_id: int) -> list[dict]:
    return _project_accounts(get_account_balance(customer_id))


def _safe_transactions(
    rows: list[dict], customer_key: str | None = None
) -> list[dict]:
    refs: dict[int, str] = {}
    if customer_key is not None:
        refs = ensure_transaction_public_refs(
            customer_key,
            [row.get("transaction_id") for row in rows],
        )
    projected = []
    for row in rows:
        transaction_id = row.get("transaction_id")
        item = {key: value for key, value in row.items() if key != "transaction_id"}
        if customer_key is not None:
            item["transaction_ref"] = refs.get(transaction_id)
        projected.append(item)
    return projected


def _safe_advisory(report: dict) -> dict:
    report = dict(report)
    report.pop("customer_id", None)
    return report


def _period(customer_id: int, year: int | None, month: int | None) -> tuple[int, int]:
    if (year is None) != (month is None):
        raise HTTPException(status_code=422, detail="year and month must be provided together.")
    if year is None:
        return get_latest_transaction_period(customer_id)
    return year, month


@router.get("/context")
def my_context(
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    """Safe dashboard aggregate preserving the existing Overview data shape."""
    customer_id = _customer_id(principal)
    year, month = _period(customer_id, year, month)
    try:
        context = get_customer_context(principal.customer_key, year, month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    customer = context.get("customer", {})
    context["customer"] = {
        key: customer[key]
        for key in ("name", "monthly_income")
        if key in customer
    }
    banking = context.get("banking", {})
    banking["account_balance"] = _project_accounts(
        banking.get("account_balance", [])
    )
    banking["recent_transactions"] = _safe_transactions(
        banking.get("recent_transactions", [])
    )
    banking["cards"] = [
        {key: value for key, value in card.items() if key != "card_id"}
        for card in banking.get("cards", [])
    ]
    banking["loans"] = [
        {key: value for key, value in loan.items() if key != "loan_id"}
        for loan in banking.get("loans", [])
    ]
    metadata = context.get("metadata", {})
    metadata.pop("customer_id", None)
    metadata.pop("customer_key", None)
    context.get("financial_advisory", {}).pop("customer_id", None)
    return context


@router.get("/accounts", response_model=list[SelfServiceAccount], response_model_exclude_none=True)
def my_accounts(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return _safe_accounts(_customer_id(principal))


@router.get("/profile", response_model=SelfServiceProfile)
def my_profile(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    try:
        return get_authenticated_profile(principal)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except ProfileNotFoundError:
        raise HTTPException(status_code=404, detail="Customer profile not found.") from None


@router.patch("/profile", response_model=SelfServiceProfileUpdateResponse)
def update_my_profile(
    payload: SelfServiceProfileUpdateRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return update_authenticated_profile(principal, payload.model_dump(exclude_unset=True))
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except ProfileAuthError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ProfileNotFoundError:
        raise HTTPException(status_code=404, detail="Customer profile not found.") from None
    except ProfileConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ProfileValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/profile/audit", response_model=list[ProfileAuditEvent])
def my_profile_audit(
    limit: int = Query(default=20, ge=1, le=50),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return list_profile_audit_events(principal, limit=limit)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None


@router.get("/accounts/statements/downloads/{download_token}")
def download_prepared_account_statement(
    download_token: str,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        content, media_type, filename = consume_statement_download_token(principal, download_token)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except AccountNotFoundError:
        raise HTTPException(status_code=404, detail="Statement download not found.") from None
    except StatementTokenError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/accounts/security-audit", response_model=list[AccountSecurityAuditEvent])
def my_account_security_audit(
    account_ref: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return list_account_security_audit_events(principal, account_ref=account_ref, limit=limit)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except AccountSecurityNotFound:
        raise HTTPException(status_code=404, detail="Account not found.") from None


@router.get("/accounts/{account_ref}", response_model=SelfServiceAccount, response_model_exclude_none=True)
def my_account_detail(account_ref: str, principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    account = get_account_detail(_customer_id(principal), account_ref)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return _project_accounts([account])[0]


@router.get("/accounts/{account_ref}/statement")
def my_account_statement(
    account_ref: str,
    start_date: date | None = None,
    end_date: date | None = None,
    format: Literal["csv", "pdf"] = Query(default="csv"),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    if (start_date is None) != (end_date is None):
        raise HTTPException(status_code=422, detail="start_date and end_date must be provided together.")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date cannot exceed end_date.")
    try:
        content, media_type, filename = generate_account_statement(
            _customer_id(principal),
            account_ref,
            start_date=start_date,
            end_date=end_date,
            output_format=format,
        )
    except AccountNotFoundError:
        raise HTTPException(status_code=404, detail="Account not found.") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def _account_security_proposal(principal, account_ref, operation, reason):
    try:
        return request_account_status_change(principal, account_ref, operation, reason)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except AccountSecurityNotFound:
        raise HTTPException(status_code=404, detail="Account not found.") from None
    except AccountSecurityValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except AccountSecurityConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


def _account_security_confirm(principal, account_ref, operation, payload: AccountFreezeConfirmRequest):
    try:
        res = confirm_account_status_change(
            principal,
            payload.confirmation_id,
            account_ref=account_ref,
            operation=operation,
            confirmed=payload.confirmed,
        )
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except AccountSecurityNotFound:
        raise HTTPException(status_code=404, detail="Account or confirmation not found.") from None
    except AccountSecurityConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if res.status == "expired":
        raise HTTPException(status_code=409, detail="Confirmation has expired. Request a new confirmation.")
    return res.action_result.data


@router.post("/accounts/{account_ref}/freeze-request", response_model=AccountFreezeProposalResponse)
def request_freeze_account(
    account_ref: str,
    payload: AccountFreezeProposalRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    return _account_security_proposal(principal, account_ref, "freeze_account", payload.reason)


@router.post("/accounts/{account_ref}/freeze", response_model=AccountFreezeConfirmResponse)
def confirm_freeze_account(
    account_ref: str,
    payload: AccountFreezeConfirmRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    return _account_security_confirm(principal, account_ref, "freeze_account", payload)


@router.post("/accounts/{account_ref}/unfreeze-request", response_model=AccountFreezeProposalResponse)
def request_unfreeze_account(
    account_ref: str,
    payload: AccountFreezeProposalRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    return _account_security_proposal(principal, account_ref, "unfreeze_account", payload.reason)


@router.post("/accounts/{account_ref}/unfreeze", response_model=AccountFreezeConfirmResponse)
def confirm_unfreeze_account(
    account_ref: str,
    payload: AccountFreezeConfirmRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    return _account_security_confirm(principal, account_ref, "unfreeze_account", payload)


@router.get("/balance", response_model=SelfServiceBalance)
def my_balance(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    accounts = _safe_accounts(_customer_id(principal))
    return {
        "total_balance": round(sum(float(account["balance"]) for account in accounts), 2),
        "currency": "INR",
    }


@router.get("/transactions", response_model=list[SelfServiceTransaction])
def my_transactions(
    limit: int = Query(default=100, ge=1, le=100),
    account_ref: str | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        rows = get_recent_transactions(_customer_id(principal), limit, account_ref=account_ref)
    except AccountNotFoundError:
        raise HTTPException(status_code=404, detail="Account not found.") from None
    return _safe_transactions(rows, principal.customer_key)


@router.get("/transactions/search", response_model=list[SelfServiceTransaction])
def my_transaction_search(
    merchant: str | None = Query(default=None, max_length=160),
    category: str | None = Query(default=None, max_length=80),
    transaction_type: Literal["DEBIT", "CREDIT"] | None = None,
    min_amount: float | None = Query(default=None, ge=0),
    max_amount: float | None = Query(default=None, ge=0),
    start_date: date | None = None,
    end_date: date | None = None,
    account_ref: str | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    if (start_date is None) != (end_date is None):
        raise HTTPException(status_code=422, detail="start_date and end_date must be provided together.")
    if min_amount is not None and max_amount is not None and min_amount > max_amount:
        raise HTTPException(status_code=422, detail="min_amount cannot exceed max_amount.")
    try:
        rows = search_transactions(
            _customer_id(principal),
            merchant=merchant,
            category=category,
            transaction_type=transaction_type,
            min_amount=min_amount,
            max_amount=max_amount,
            start_date=start_date.isoformat() if start_date else None,
            end_date=end_date.isoformat() if end_date else None,
            account_ref=account_ref,
        )
    except AccountNotFoundError:
        raise HTTPException(status_code=404, detail="Account not found.") from None
    return _safe_transactions(rows, principal.customer_key)


@router.get("/cards", response_model=list[SelfServiceCard])
def my_cards(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    rows = get_card_details(_customer_id(principal))
    return [{key: value for key, value in row.items() if key != "card_id"} for row in rows]


def _card_request(principal, card_ref, operation):
    try:
        return create_card_pending_action(principal, card_ref, operation)
    except PendingActionNotFound:
        raise HTTPException(status_code=404, detail="Card not found.") from None
    except PendingActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None


def _confirm_card(principal, card_ref, operation, confirmation_id, confirmed):
    try:
        result = confirm_card_pending_action(principal, confirmation_id, card_ref=card_ref,
            operation=operation, confirmed=confirmed)
    except PendingActionNotFound:
        raise HTTPException(status_code=404, detail="Card or confirmation not found.") from None
    except PendingActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    if result.status == "expired":
        raise HTTPException(status_code=409, detail="Confirmation has expired. Request a new confirmation.")
    if result.action_result:
        return result.action_result.data
    card = next((c for c in get_card_details(_customer_id(principal)) if c["card_ref"] == card_ref), None)
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found.")
    return {"card_ref":card_ref,"card_type":card["card_type"],"last_four":card["last_four"],
            "status":card["status"],"previous_status":card["status"],"changed":False,
            "operation":operation,"confirmation_id":str(confirmation_id),"success":False,
            "message":"Card operation cancelled. No change was made."}


@router.post("/cards/{card_ref}/freeze-request", response_model=CardBlockRequestResponse)
def request_freeze_card(card_ref: str, payload: CardFreezeProposalRequest,
                        principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return _card_request(principal, card_ref, "freeze_card" if payload.freeze else "unfreeze_card")


@router.post("/cards/{card_ref}/freeze", response_model=CardFreezeResponse)
def freeze_card(card_ref: str, payload: CardFreezeRequest,
                principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return _confirm_card(principal, card_ref, "freeze_card" if payload.freeze else "unfreeze_card",
                         payload.confirmation_id, payload.confirmed)


@router.post("/cards/{card_ref}/block-request", response_model=CardBlockRequestResponse)
def request_block_card(card_ref: str, payload: CardBlockRequestPayload | None = None,
                       principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    # A free-text reason is never sent to a model or copied into audit/notification logs.
    return _card_request(principal, card_ref, "block_card")


@router.post("/cards/{card_ref}/block", response_model=CardBlockConfirmResponse)
def confirm_block_card(card_ref: str, payload: CardBlockConfirmPayload,
                       principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return _confirm_card(principal, card_ref, "block_card", payload.confirmation_id, payload.confirmed)


@router.get("/loans", response_model=list[SelfServiceLoan])
def my_loans(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    rows = get_loan_details(_customer_id(principal))
    return [{key: value for key, value in row.items() if key != "loan_id"} for row in rows]


@router.get("/loans/health", response_model=PortfolioLoanHealthResponse)
def my_portfolio_loan_health(
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_portfolio_loan_health(_customer_id(principal), as_of_date=as_of_date)
    except LoanHealthNotFoundError:
        raise HTTPException(status_code=404, detail="Customer not found.") from None


@router.get("/loans/{loan_ref}/health", response_model=SingleLoanHealthResponse)
def my_single_loan_health(
    loan_ref: str,
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_loan_health(_customer_id(principal), loan_ref, as_of_date=as_of_date)
    except LoanHealthNotFoundError:
        raise HTTPException(status_code=404, detail="Loan not found.") from None


@router.get("/loans/repayment-intelligence", response_model=RepaymentIntelligenceResponse)
def my_portfolio_repayment_intelligence(
    monthly_income: str | None = Query(default=None),
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_portfolio_repayment_intelligence(
            _customer_id(principal),
            monthly_income=monthly_income,
            as_of_date=as_of_date,
        )
    except RepaymentIntelligenceNotFoundError:
        raise HTTPException(status_code=404, detail="Customer not found.") from None


@router.get("/loans/{loan_ref}/repayment-intelligence", response_model=RepaymentIntelligenceResponse)
def my_single_loan_repayment_intelligence(
    loan_ref: str,
    monthly_income: str | None = Query(default=None),
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_loan_repayment_intelligence(
            _customer_id(principal),
            loan_ref,
            monthly_income=monthly_income,
            as_of_date=as_of_date,
        )
    except RepaymentIntelligenceNotFoundError:
        raise HTTPException(status_code=404, detail="Loan not found.") from None


@router.get("/loans/{loan_ref}", response_model=SelfServiceLoan)
def my_loan_detail(loan_ref: str, principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    loan = resolve_customer_loan(_customer_id(principal), loan_ref)
    if loan is None:
        raise HTTPException(status_code=404, detail="Loan not found.")
    return loan


@router.get("/loans/{loan_ref}/repayment-schedule", response_model=LoanRepaymentScheduleStateResponse)
def my_loan_repayment_schedule(
    loan_ref: str,
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_loan_repayment_schedule(
            _customer_id(principal),
            loan_ref,
            as_of_date=as_of_date,
        )
    except LoanScheduleNotFoundError:
        raise HTTPException(status_code=404, detail="Loan not found.") from None


@router.post("/loans/{loan_ref}/repayment-schedule/generate", response_model=LoanRepaymentSchedule)
def generate_my_loan_repayment_schedule(
    loan_ref: str,
    payload: LoanScheduleGenerateRequest | None = None,
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    regenerate = bool(payload.regenerate) if payload is not None else False
    try:
        return generate_loan_repayment_schedule(
            _customer_id(principal),
            loan_ref,
            regenerate=regenerate,
            as_of_date=as_of_date,
        )
    except LoanScheduleNotFoundError:
        raise HTTPException(status_code=404, detail="Loan not found.") from None
    except LoanScheduleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except LoanScheduleConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/loans/{loan_ref}/repayments", response_model=LoanRepaymentLedgerResponse)
def my_loan_repayments(
    loan_ref: str,
    limit: int = Query(default=24, ge=1, le=120),
    offset: int = Query(default=0, ge=0),
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_loan_repayments(
            _customer_id(principal),
            loan_ref,
            limit=limit,
            offset=offset,
            as_of_date=as_of_date,
        )
    except LoanScheduleNotFoundError:
        raise HTTPException(status_code=404, detail="Loan not found.") from None


@router.post("/loans/{loan_ref}/repayments/challenge", response_model=LoanEmiPaymentChallengeResponse)
def create_my_loan_emi_payment_challenge(
    loan_ref: str,
    payload: LoanEmiPaymentChallengeRequest,
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        challenge = create_emi_payment_challenge(
            principal,
            loan_ref,
            schedule_ref=payload.schedule_ref,
            repayment_ref=payload.repayment_ref,
            account_ref=payload.account_ref,
            amount=payload.amount,
            as_of_date=as_of_date,
        )
        return {
            key: value
            for key, value in challenge.items()
            if key not in {"action", "conversation_id", "original_turn_id"}
        }
    except (LoanPaymentNotFoundError, PendingActionNotFound):
        raise HTTPException(status_code=404, detail="Loan payment resource not found.") from None
    except LoanPaymentValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except (LoanPaymentConflictError, PendingActionConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/loans/{loan_ref}/repayments/confirm", response_model=LoanEmiPaymentConfirmResponse)
def confirm_my_loan_emi_payment(
    loan_ref: str,
    payload: LoanEmiPaymentConfirmRequest,
    as_of_date: date | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return confirm_emi_payment(
            principal,
            payload.confirmation_id,
            loan_ref=loan_ref,
            confirmed=payload.confirmed,
            idempotency_key=payload.idempotency_key,
            as_of_date=as_of_date,
        )
    except (LoanPaymentNotFoundError, PendingActionNotFound):
        raise HTTPException(status_code=404, detail="Loan payment confirmation not found.") from None
    except LoanPaymentValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except (LoanPaymentConflictError, PendingActionConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/loans/{loan_ref}/payments", response_model=LoanEmiPaymentHistoryResponse)
def my_loan_payment_history(
    loan_ref: str,
    limit: int = Query(default=24, ge=1, le=120),
    offset: int = Query(default=0, ge=0),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_loan_payment_history(principal, loan_ref, limit=limit, offset=offset)
    except LoanPaymentNotFoundError:
        raise HTTPException(status_code=404, detail="Loan not found.") from None


@router.get("/loans/{loan_ref}/payments/{payment_ref}", response_model=LoanEmiPaymentRecord)
def my_loan_payment_detail(
    loan_ref: str,
    payment_ref: str,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_emi_payment_result(principal, loan_ref, payment_ref)
    except LoanPaymentNotFoundError:
        raise HTTPException(status_code=404, detail="Loan payment not found.") from None


@router.get("/financial/summary", response_model=SelfServiceFinancialSummary)
def my_financial_summary(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    result = get_financial_insights(_customer_id(principal))
    return {**result["summary"], "insights": result["insights"]}


@router.get("/financial/categories")
def my_financial_categories(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return get_category_breakdown(_customer_id(principal))


@router.get("/financial/merchants")
def my_financial_merchants(
    limit: int = Query(default=5, ge=1, le=50),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    return get_top_merchants(_customer_id(principal), limit)


@router.get("/financial/monthly-comparison")
def my_monthly_comparison(
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    customer_id = _customer_id(principal)
    year, month = _period(customer_id, year, month)
    return compare_monthly_spending(customer_id, year, month)


@router.get("/financial/monthly-series")
def my_financial_monthly_series(
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    return get_monthly_series(_customer_id(principal))


@router.get("/financial/advisory")
def my_financial_advisory(
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    customer_id = _customer_id(principal)
    year, month = _period(customer_id, year, month)
    try:
        return _safe_advisory(generate_financial_advisory_report(customer_id, year, month))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


# --------------------------------------------------
# NOTIFICATION CENTER
# --------------------------------------------------

@router.get("/notifications")
def my_notifications(
    limit: int = Query(default=25, ge=1, le=100),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    from services.notification_service import get_unread_count, list_notifications
    items = list_notifications(principal.customer_key, limit=limit)
    unread = get_unread_count(principal.customer_key)
    return {"notifications": items, "unread_count": unread}


@router.post("/notifications/{notification_id}/read")
def my_mark_notification_read(
    notification_id: str,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    from services.notification_service import mark_notification_read
    success = mark_notification_read(principal.customer_key, notification_id)
    if not success:
        raise HTTPException(status_code=404, detail="Notification not found.")
    return {"status": "success", "notification_id": notification_id}


@router.post("/notifications/read-all")
def my_mark_all_notifications_read(
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    from services.notification_service import get_unread_count, mark_all_notifications_read
    updated = mark_all_notifications_read(principal.customer_key)
    unread = get_unread_count(principal.customer_key)
    return {"status": "success", "marked_read": updated, "unread_count": unread}

