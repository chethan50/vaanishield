
"""
VaaniShield Agent Tool Router

Provides controlled access to banking, financial intelligence, scam, and
customer-support business services.

The LLM cannot directly access or modify the database. Customer scope is
provided by a server-created principal, never by tool arguments.
"""

from datetime import datetime, timezone

from services.banking_service import (
    AccountNotFoundError,
    get_customer_profile,
    get_customer_profile_by_key,
    get_account_balance,
    get_recent_transactions,
    search_transactions,
    get_transaction_by_public_reference,
    get_card_details,
    get_loan_details,
    calculate_emi,
)
from services.database import DEMO_CUSTOMER_KEYS
from services.principal import CustomerPrincipal

from services.financial_intelligence import (
    get_spending_summary,
    get_category_breakdown,
    get_top_merchants,
    find_large_transactions,
    get_monthly_transaction_summary,
)

from services.financial_advisor import (
    compare_monthly_spending,
    calculate_savings_rate,
    detect_unusual_spending,
    generate_budget_recommendations,
    generate_financial_advisory_report,
)

from services.customer_context import (
    get_customer_context,
    get_latest_transaction_period,
)
from services.scam_assessment_service import create_assessment, get_assessment
from services.customer_support_service import (
    CUSTOMER_CLOSE_ELIGIBLE,
    get_support_case,
    get_support_case_events,
    list_support_cases,
)
from services.pending_action_service import create_pending_action, create_card_pending_action
from services.transaction_risk_persistence import (
    create_transaction_assessment,
    ensure_transaction_public_refs,
    get_transaction_assessment,
    list_transaction_assessments,
)
from services.investigation_service import (
    create_pending_investigation_action, get_investigation, list_investigations,
)
from services import account_application_service as account_applications
from services import onboarding_policy


# Account-opening tools. All are owner-scoped and return personal-data-free
# projections; none exposes document contents, and none can submit or cancel directly.
ACCOUNT_APPLICATION_TOOL_NAMES = frozenset({
    "start_account_application", "get_account_application",
    "update_account_application", "validate_account_application",
    "get_required_application_documents", "get_application_document_status",
    "prepare_account_application_submission", "get_account_application_status",
    "get_account_application_timeline",
    "get_account_onboarding_requirements",
    "prepare_cancel_account_application",
})

_ACCOUNT_APPLICATION_ARGUMENTS = {
    "start_account_application": ["account_type"],
    "get_account_application": ["application_ref"],
    "update_account_application": ["application_ref", "account_type", "employment_category"],
    "validate_account_application": ["application_ref"],
    "get_required_application_documents": ["account_type"],
    "get_application_document_status": ["application_ref"],
    "prepare_account_application_submission": ["application_ref"],
    "get_account_application_status": ["application_ref", "account_type"],
    "get_account_application_timeline": ["application_ref"],
    "get_account_onboarding_requirements": ["application_ref", "account_type"],
    "prepare_cancel_account_application": ["application_ref"],
}


def _execute_account_application_tool(tool_name, principal, arguments):
    validate_arguments(arguments, _ACCOUNT_APPLICATION_ARGUMENTS[tool_name])
    for key, value in arguments.items():
        if not isinstance(value, str):
            raise ValueError(f"Invalid {key}.")
    if tool_name == "start_account_application":
        return account_applications.start_application(
            principal, arguments.get("account_type"), include_personal=False,
        )
    if tool_name == "get_account_application":
        return account_applications.get_application(
            principal, arguments.get("application_ref"), include_personal=False,
        )
    if tool_name == "update_account_application":
        changes = {k: v for k, v in arguments.items() if k != "application_ref"}
        if not changes:
            raise ValueError("Provide a value to update.")
        ref = arguments.get("application_ref")
        if not ref:
            current = account_applications.get_current_application(principal, include_personal=False)
            ref = current["application_ref"]
        return account_applications.update_application(
            principal, ref, changes, include_personal=False,
        )
    if tool_name == "validate_account_application":
        return account_applications.validate_application(
            principal, arguments.get("application_ref"), include_personal=False,
        )
    if tool_name == "get_required_application_documents":
        return account_applications.get_required_documents(arguments.get("account_type"))
    if tool_name == "get_application_document_status":
        return account_applications.get_document_status(principal, arguments.get("application_ref"))
    if tool_name == "prepare_account_application_submission":
        prepared = account_applications.prepare_submission(
            principal, arguments.get("application_ref"), include_personal=False,
        )
        # The review digest is a client-only confirmation binding.
        return {key: value for key, value in prepared.items() if key != "review_digest"}
    if tool_name == "get_account_application_timeline":
        ref = arguments.get("application_ref")
        if not ref:
            status = account_applications.get_application_status(principal)
            if not status.get("found"):
                return {
                    "found": False,
                    "events": [],
                    "event_count": 0,
                    "has_events": False,
                    "is_synthetic_demo": True,
                }
            ref = status["application_ref"]
        return account_applications.get_application_timeline(principal, ref)
    if tool_name == "get_account_onboarding_requirements":
        ref = arguments.get("application_ref")
        account_type = arguments.get("account_type")
        if ref:
            return account_applications.get_application_requirements(principal, ref)
        catalog = onboarding_policy.get_policy_catalog()
        if not account_type:
            try:
                current = account_applications.get_current_application(principal, include_personal=False)
                if current.get("application_ref"):
                    req = account_applications.get_application_requirements(principal, current["application_ref"])
                    return {**req, "policy_catalog": catalog}
            except account_applications.ApplicationNotFound:
                pass
        chosen_type = account_type or "SAVINGS"
        if chosen_type not in account_applications.ACCOUNT_TYPES:
            raise ValueError("Choose SAVINGS, SALARY, or CURRENT.")
        req = onboarding_policy.build_onboarding_requirements(
            account_type=chosen_type,
            fields={},
            uploaded_docs={},
            onboarding_state={},
        )
        return {
            "application_ref": None,
            "account_type": account_type,
            "evaluated_account_type": chosen_type,
            **req,
            "policy_catalog": catalog,
        }
    if tool_name == "prepare_cancel_account_application":
        ref = arguments.get("application_ref")
        if not ref:
            status = account_applications.get_application_status(principal)
            if not status.get("found"):
                return {"found": False, "can_cancel": False, "is_synthetic_demo": True}
            ref = status["application_ref"]
        try:
            prepared = account_applications.prepare_cancellation(principal, ref)
        except account_applications.ApplicationConflict as exc:
            return {
                "found": True,
                "application_ref": ref,
                "status": "PROVISIONED",
                "can_cancel": False,
                "requires_account_closure": True,
                "warning_message": str(exc),
                "is_synthetic_demo": True,
            }
        # Never expose the server-bound cancellation digest to LLM context.
        return {key: value for key, value in prepared.items() if key != "cancellation_digest"}
    return account_applications.get_application_status(
        principal, arguments.get("application_ref"), arguments.get("account_type"),
    )


# --------------------------------------------------
# TOOL DEFINITIONS
# --------------------------------------------------

TOOL_DEFINITIONS = [
    {"name":"transaction_intelligence","description":"Read-only Decimal recorded transaction search and movement, never payment execution.","parameters":{"filters":"validated deterministic transaction filters"}},
    {"name":"investigate_payment_transaction","description":"Read-only deterministic multichannel fraud investigation and timeline for one opaque transaction reference.","parameters":{"transaction_ref":"owned TR- opaque reference"}},
    {"name":"investigate_payment_activity","description":"Read-only deterministic multichannel fraud investigation across payment rails, duplicates, velocity, and beneficiaries.","parameters":{"payment_method":"optional UPI/IMPS/NEFT/CARD/NETBANKING/UNKNOWN","beneficiary":"optional beneficiary filter","focus":"VELOCITY/DUPLICATES/BENEFICIARY/SUSPICIOUS","start_date":"optional ISO date","end_date":"optional ISO date"}},
    {"name":"get_loan_advice","description":"Read-only evidence-backed portfolio loan advice, no execution.","parameters":{"monthly_income":"explicit stated input only","loan_ref":"optional owned reference for simulation","scenarios":"optional customer-requested hypothetical strategies"}},
    {"name":"assess_loan_eligibility","description":"Read-only preliminary affordability; no approval or lender rules.","parameters":{"monthly_income":"optional explicitly user-provided income","loan_ref":"optional owned focus reference; whole portfolio assessed"}},
    {"name":"simulate_loan","description":"Read-only hypothetical repayment comparison. Never pays or changes a loan.","parameters":{"loan_ref":"owned opaque loan reference","scenarios":"list of hypothetical strategies"}},
    {
        "name": "assess_current_scam_message",
        "description": "Run the deterministic scam assessment on the current authenticated user's message or transcript. Takes no arguments.",
        "parameters": {},
    },
    {
        "name": "get_scam_assessment",
        "description": "Retrieve the scam assessment explicitly referenced by the current authenticated assistant request. Takes no arguments.",
        "parameters": {},
    },
    {
        "name": "assess_transaction_risk",
        "description": "Run the deterministic transaction-risk engine for an authenticated customer's transaction using its opaque transaction_ref. Never infer or invent a reference; first retrieve actual transactions if needed.",
        "parameters": {"transaction_ref": "opaque transaction reference"},
    },
    {
        "name": "list_transaction_risk_assessments",
        "description": "List recent transaction-risk assessments belonging to the authenticated customer.",
        "parameters": {"limit": "integer, optional", "cursor": "string, optional"},
    },
    {
        "name": "get_transaction_risk_assessment",
        "description": "Retrieve an authenticated customer's transaction-risk assessment by its public assessment_id.",
        "parameters": {"assessment_id": "UUID public assessment identifier"},
    },
    {
        "name": "get_customer_profile",
        "description": "Retrieve the authenticated customer's profile."
    },
    {
        "name": "get_account_balance",
        "description": "Retrieve accounts, account count, and balances of the authenticated customer, optionally filtered by account_type or status.",
        "parameters": {
            "account_type": "SAVINGS, SALARY, or CURRENT, optional",
            "status": "ACTIVE, FROZEN, or CLOSED, optional",
        },
    },
    {
        "name": "get_ipo_market_data",
        "description": "Retrieve live public Indian IPO listings (listed today, opening today, closing today, open, upcoming, recently listed) with Mainboard/SME and exchange filters. Independent of personal banking records.",
        "parameters": {
            "query_type": "listed_today, opening_today, closing_today, open, upcoming, recently_listed, or all",
            "segment": "MAINBOARD or SME, optional",
            "exchange": "NSE or BSE, optional",
            "company_query": "company name or symbol substring, optional",
            "target_date": "ISO date YYYY-MM-DD (IST), optional",
            "force_refresh": "boolean, optional",
        },
    },
    {
        "name": "get_recent_transactions",
        "description": "Retrieve recent account transactions, optionally filtered to a specific account_ref, account_type, or payment_method (such as UPI).",
        "parameters": {
            "limit": "integer, optional",
            "account_ref": "VSA-... public account reference, optional",
            "account_type": "SAVINGS, SALARY, or CURRENT, optional",
            "payment_method": "UPI, IMPS, NEFT, CARD, or NETBANKING, optional",
        }
    },
    {
        "name": "search_transactions",
        "description": "Search the authenticated customer's transactions by merchant, category, type, amount, date range, or account. Results use opaque transaction references.",
        "parameters": {
            "merchant": "string, optional",
            "category": "string, optional",
            "transaction_type": "DEBIT or CREDIT, optional",
            "min_amount": "number, optional",
            "max_amount": "number, optional",
            "start_date": "YYYY-MM-DD, optional",
            "end_date": "YYYY-MM-DD, optional",
            "account_ref": "VSA-... public account reference, optional",
            "account_type": "SAVINGS, SALARY, or CURRENT, optional",
        }
    },
    {
        "name": "get_transaction_details",
        "description": "Retrieve one transaction by an opaque transaction_ref previously supplied or returned by an owner-scoped transaction list. Never guess a reference.",
        "parameters": {"transaction_ref": "opaque transaction reference"},
    },
    {
        "name": "get_card_details",
        "description": "Retrieve the customer's card details."
    },
    {
        "name": "propose_card_operation",
        "description": "Prepare an owner-scoped card action for explicit confirmation. Never executes a card change.",
        "parameters": {"card_ref": "opaque card reference from the authenticated card list",
                       "operation": "freeze_card, unfreeze_card or block_card"},
    },
    {"name":"propose_card_incident","description":"Prepare an owner-scoped incident for explicit confirmation; never directly blocks a card.",
     "parameters":{"card_ref":"opaque card reference","category":"LOST, STOLEN, DAMAGED or EXPIRED"}},
    {"name":"create_card_replacement_draft","description":"Save an eligible replacement draft without submitting or activating a card.",
     "parameters":{"card_ref":"opaque card reference","reason":"LOST, STOLEN, DAMAGED or EXPIRED","idempotency_key":"UUID"}},
    {"name":"get_card_replacement","description":"Read an owned replacement without its private delivery address.","parameters":{"replacement_ref":"opaque reference"}},
    {"name":"list_card_replacements","description":"List owned replacement statuses without private delivery addresses.","parameters":{"card_ref":"optional opaque card reference"}},
    {"name":"propose_card_replacement","description":"Prepare a replacement review or lifecycle proposal; never executes the action.",
     "parameters":{"replacement_ref":"opaque reference","operation":"replacement operation"}},
    {
        "name": "get_loan_details",
        "description": "Retrieve the customer's loan details, including active/closed loans, monthly EMI, next EMI due date, remaining tenure, and outstanding amount."
    },
    {
        "name": "get_loan_repayment_schedule",
        "description": "Retrieve the customer's persisted loan repayment schedule, upcoming EMIs, monthly principal vs interest breakdown, and remaining principal projection. Read-only; distinguishes projected schedules from confirmed repayments.",
        "parameters": {
            "loan_ref": "optional opaque loan reference",
            "upcoming_count": "optional integer"
        }
    },
    {
        "name": "get_loan_payment_history",
        "description": "Retrieve confirmed EMI payment history for the authenticated customer's loans.",
        "parameters": {
            "loan_ref": "optional opaque loan reference",
            "limit": "optional integer between 1 and 50",
        },
    },
    {
        "name": "propose_pay_loan_emi",
        "description": "Prepare a pending loan EMI payment proposal that requires explicit customer confirmation before execution.",
        "parameters": {
            "loan_ref": "optional opaque loan reference",
            "loan_type": "optional loan type filter",
            "repayment_ref": "optional opaque repayment installment reference",
            "account_ref": "optional opaque source account reference",
        },
    },
    {
        "name": "get_loan_health",
        "description": "Retrieve read-only Loan Health Analysis: overall and per-loan classification, principal repaid vs outstanding, interest paid vs remaining projected interest, 30/90-day upcoming EMI obligations, overdue status, and EMI-to-income affordability indicator.",
        "parameters": {
            "loan_ref": "optional opaque loan reference",
            "loan_type": "optional loan type filter"
        }
    },
    {
        "name": "get_repayment_intelligence",
        "description": "Retrieve read-only Repayment Intelligence: monthly EMI burden, 30/60/90-day upcoming obligations, repayment concentration and EMI clusters, overdue summary, verified on-time repayment rate, historical consistency, financial pressure level, explicit-income ratios (if provided), data-quality warnings, and evidence-based recommendations.",
        "parameters": {
            "loan_ref": "optional opaque loan reference",
            "monthly_income": "optional explicit monthly income amount"
        }
    },
    {
        "name": "calculate_emi",
        "description": "Calculate the EMI for a hypothetical loan.",
        "parameters": {
            "principal": "number",
            "annual_interest_rate": "number",
            "tenure_months": "integer"
        }
    },
    {
        "name": "get_spending_summary",
        "description": "Retrieve totals over recorded successful credits and debits (optionally filtered to a specific year and month); these are synthetic demo records, not live bank data.",
        "parameters": {
            "year": "integer, optional",
            "month": "integer, optional",
        },
    },
    {
        "name": "get_monthly_transaction_summary",
        "description": "Retrieve successful credit/debit totals and transaction counts for one calendar month.",
        "parameters": {"year": "integer", "month": "integer"},
    },
    {
        "name": "get_category_breakdown",
        "description": "Retrieve successful debit spending grouped by category (optionally filtered to a specific year and month), sorted from highest spending category to lowest.",
        "parameters": {
            "year": "integer, optional",
            "month": "integer, optional",
        },
    },
    {
        "name": "get_top_merchants",
        "description": "Retrieve successful debit spending aggregated by merchant (optionally filtered to a specific year and month).",
        "parameters": {
            "limit": "integer, optional",
            "year": "integer, optional",
            "month": "integer, optional",
        }
    },
    {
        "name": "find_large_transactions",
        "description": "Find large successful debit transactions.",
        "parameters": {
            "threshold": "number, optional",
            "limit": "integer, optional; return the highest matching transactions first",
        }
    },
    {
        "name": "compare_monthly_spending",
        "description": "Compare spending with the previous month.",
        "parameters": {
            "year": "integer",
            "month": "integer"
        }
    },
    {
        "name": "calculate_savings_rate",
        "description": "Calculate estimated savings and savings rate.",
        "parameters": {
            "year": "integer",
            "month": "integer"
        }
    },
    {
        "name": "detect_unusual_spending",
        "description": "Identify unusual category-level spending increases.",
        "parameters": {
            "year": "integer",
            "month": "integer"
        }
    },
    {
        "name": "generate_budget_recommendations",
        "description": "Generate illustrative budget recommendations.",
        "parameters": {
            "year": "integer",
            "month": "integer"
        }
    },
    {
        "name": "generate_financial_advisory_report",
        "description": "Generate a complete financial advisory report.",
        "parameters": {
            "year": "integer",
            "month": "integer"
        }
    },
    {
        "name": "get_customer_context",
        "description": "Retrieve consolidated banking and financial context.",
        "parameters": {
            "year": "integer, optional",
            "month": "integer, optional"
        }
    },
    {
        "name": "list_support_tickets",
        "description": "List the authenticated customer's synthetic support tickets. No customer identifier is accepted.",
        "parameters": {
            "limit": "integer between 1 and 50, optional",
            "status": "OPEN, IN_PROGRESS, WAITING_FOR_CUSTOMER, RESOLVED, or CLOSED, optional",
            "category": "account, card, transaction, digital_banking, loan, deposit, or other, optional",
            "priority": "LOW, MEDIUM, HIGH, or URGENT, optional",
        },
    },
    {
        "name": "get_support_ticket",
        "description": "Retrieve one of the authenticated customer's support tickets by its public ticket reference.",
        "parameters": {"ticket_ref": "VS-prefixed public ticket reference"},
    },
    {
        "name": "get_support_ticket_events",
        "description": "Retrieve status history for one of the authenticated customer's support tickets.",
        "parameters": {"ticket_ref": "VS-prefixed public ticket reference"},
    },
    {
        "name": "propose_support_ticket",
        "description": "Prepare, but do not submit, a synthetic support ticket proposal. Use only when the customer asks to raise a complaint. The backend will validate it and require explicit button confirmation before creation.",
        "parameters": {
            "category": "account, card, transaction, digital_banking, loan, deposit, or other",
            "priority": "LOW, MEDIUM, HIGH, or URGENT",
            "subject": "short summary of the complaint",
            "description": "optional detailed complaint description",
        },
    },
    {
        "name": "prepare_support_ticket_close",
        "description": "Prepare a button-confirmation prompt to close the authenticated customer's own eligible ticket. This tool never closes a ticket.",
        "parameters": {"ticket_ref": "VS-prefixed public ticket reference"},
    },
    {"name": "list_investigations", "description": "List the authenticated customer's personal synthetic security investigations.", "parameters": {"limit": "integer, optional", "cursor": "string, optional", "status": "string, optional", "category": "string, optional"}},
    {"name": "get_investigation", "description": "Retrieve an owner-scoped personal security investigation by its public reference.", "parameters": {"investigation_ref": "public investigation reference"}},
    {"name": "propose_create_investigation", "description": "Prepare a customer investigation draft and ask for explicit button confirmation. Never creates a record directly.", "parameters": {"title": "string", "category": "string", "summary": "string", "evidence": "array of owned assessment references, optional"}},
    {"name": "propose_link_investigation_evidence", "description": "Prepare a proposal to link an existing owned scam or transaction-risk assessment.", "parameters": {"investigation_ref": "public investigation reference", "evidence_type": "assessment type", "assessment_id": "public assessment UUID"}},
    {"name": "propose_investigation_note", "description": "Prepare a proposal to add customer-reported information to an owned investigation.", "parameters": {"investigation_ref": "public investigation reference", "note": "customer-provided note"}},
    {"name": "propose_investigation_status", "description": "Prepare a status change proposal for an owned investigation; explicit confirmation is required.", "parameters": {"investigation_ref": "public investigation reference", "status": "UNDER_REVIEW, WAITING_FOR_INFORMATION, or RESOLVED"}},
    {"name": "propose_close_investigation", "description": "Prepare a proposal to close an owned personal investigation; explicit confirmation is required.", "parameters": {"investigation_ref": "public investigation reference"}},
    {
        "name": "start_account_application",
        "description": "Start or resume the authenticated customer's synthetic demo account-opening draft. Never submits anything.",
        "parameters": {"account_type": "SAVINGS, SALARY or CURRENT, optional"},
    },
    {
        "name": "get_account_application",
        "description": "Retrieve the progress of the customer's current synthetic account application (no personal data returned).",
        "parameters": {},
    },
    {
        "name": "update_account_application",
        "description": "Save an enumerated choice on the customer's draft application. Free-text personal details are entered only in the application form.",
        "parameters": {"account_type": "SAVINGS, SALARY or CURRENT, optional", "employment_category": "enumerated employment category, optional"},
    },
    {
        "name": "validate_account_application",
        "description": "Run the deterministic validation service on the customer's draft application and list what is missing.",
        "parameters": {},
    },
    {
        "name": "get_required_application_documents",
        "description": "List the synthetic demo account types or the demo documents one account type requires.",
        "parameters": {"account_type": "SAVINGS, SALARY or CURRENT, optional"},
    },
    {
        "name": "get_application_document_status",
        "description": "Show which demo KYC documents are uploaded or missing. Never returns document contents.",
        "parameters": {},
    },
    {
        "name": "prepare_account_application_submission",
        "description": "Validate the draft and prepare a review. This never submits; submission needs the customer's explicit Confirm button.",
        "parameters": {},
    },
    {
        "name": "get_account_application_status",
        "description": "Retrieve the status of the customer's own account application by optional public reference or account type.",
        "parameters": {"application_ref": "VSA-prefixed public reference, optional", "account_type": "SAVINGS, SALARY or CURRENT, optional"},
    },
    {
        "name": "get_account_application_timeline",
        "description": "Retrieve the chronological, PII-free audit timeline for the customer's own account application.",
        "parameters": {"application_ref": "VSA-prefixed public reference, optional"},
    },
    {
        "name": "get_account_onboarding_requirements",
        "description": "Retrieve configurable onboarding policy requirements (OVD options, PAN vs Form 60, address proof rules, mobile OTP, photograph, employer/business rules, initial deposit thresholds) for an application or account type.",
        "parameters": {"application_ref": "VSA-prefixed public reference, optional", "account_type": "SAVINGS, SALARY or CURRENT, optional"},
    },
    {
        "name": "prepare_cancel_account_application",
        "description": "Prepare a safe cancellation or draft-discard confirmation prompt for the customer's own account application. Never executes cancellation or account closure directly.",
        "parameters": {"application_ref": "VSA-prefixed public reference, optional"},
    },
]


# --------------------------------------------------
# ARGUMENT VALIDATION
# --------------------------------------------------

def validate_month(year, month):
    if isinstance(year, bool) or not isinstance(year, int) or not 2000 <= year <= 2100:
        raise ValueError("Invalid year.")

    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("Month must be between 1 and 12.")


def validate_arguments(arguments, allowed, required=None):
    required = required or []

    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a dictionary.")

    unknown = set(arguments) - set(allowed)

    if unknown:
        raise ValueError(
            f"Unsupported arguments: {sorted(unknown)}"
        )

    missing = set(required) - set(arguments)

    if missing:
        raise ValueError(
            f"Missing required arguments: {sorted(missing)}"
        )


def _without_customer_identity(value):
    """Keep internal identity fields out of model-visible tool results."""
    if isinstance(value, dict):
        return {
            key: _without_customer_identity(item)
            for key, item in value.items()
            if key not in {
                "customer_id", "customer_key", "case_id", "event_id",
                "investigation_id", "evidence_id", "internal_id",
            }
        }
    if isinstance(value, list):
        return [_without_customer_identity(item) for item in value]
    return value


def _agent_transaction_rows(principal, rows):
    """Replace internal and legacy transaction identifiers with opaque refs."""
    if not isinstance(rows, list):
        return []
    refs = ensure_transaction_public_refs(
        principal.customer_key,
        [row.get("transaction_id") for row in rows if isinstance(row, dict)],
    )
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        transaction_id = row.get("transaction_id")
        safe = {
            key: value for key, value in row.items()
            if key not in {"transaction_id", "account_id", "customer_id", "customer_key", "reference_id"}
        }
        if transaction_id in refs:
            safe["transaction_ref"] = refs[transaction_id]
        result.append(safe)
    return result


# --------------------------------------------------
# TOOL EXECUTION
# --------------------------------------------------

def execute_tool(
    tool_name, principal, arguments=None, *, current_user_text=None,
    detected_languages=None, is_code_mixed=False, assessment_reference=None,
    source_mode="typed_message", conversation_id=None, original_turn_id=None,
):
    """
    Execute an approved business-service tool. State changes are limited to
    storing a pending support-ticket proposal; tickets are created only by
    the separate authenticated confirmation flow.

    Customer identity is supplied as server-created principal context, never
    as an LLM-generated customer ID or customer key argument.
    """

    if not isinstance(principal, CustomerPrincipal):
        raise ValueError("An authenticated customer principal is required.")

    allowed_customer_keys = frozenset(DEMO_CUSTOMER_KEYS.values())
    if (
        principal.auth_method != "demo_cookie"
        or principal.customer_key not in allowed_customer_keys
        or principal.expires_at <= datetime.now(timezone.utc)
    ):
        raise ValueError("Invalid or expired authenticated customer principal.")

    profile = get_customer_profile_by_key(principal.customer_key)
    if profile is None:
        raise ValueError("Authenticated customer is unavailable.")

    customer_id = profile["customer_id"]

    arguments = arguments or {}

    if not isinstance(arguments, dict):
        raise ValueError("Arguments must be a dictionary.")

    if tool_name == "list_support_tickets":
        validate_arguments(arguments, ["limit", "status", "category", "priority"])
        limit = arguments.get("limit", 10)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
            raise ValueError("Invalid support ticket limit.")
        return _without_customer_identity(list_support_cases(
            principal,
            limit=limit,
            status=arguments.get("status"),
            category=arguments.get("category"),
            priority=arguments.get("priority"),
        ))
    elif tool_name in ACCOUNT_APPLICATION_TOOL_NAMES:
        # Draft/read tools only. There is deliberately no submit tool: final
        # submission is an authenticated button action on the REST API.
        return _execute_account_application_tool(tool_name, principal, arguments)
    elif tool_name == "list_investigations":
        validate_arguments(arguments, ["limit", "cursor", "status", "category"])
        limit = arguments.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("Invalid investigation limit.")
        return _without_customer_identity(list_investigations(
            principal, limit=limit, cursor=arguments.get("cursor"),
            status=arguments.get("status"), category=arguments.get("category"),
        ))
    elif tool_name == "get_investigation":
        validate_arguments(arguments, ["investigation_ref"], required=["investigation_ref"])
        return _without_customer_identity(get_investigation(principal, arguments["investigation_ref"]))
    elif tool_name in {
        "propose_create_investigation", "propose_link_investigation_evidence",
        "propose_investigation_note", "propose_investigation_status",
        "propose_close_investigation",
    }:
        if conversation_id is None or original_turn_id is None:
            raise ValueError("The investigation confirmation context is unavailable.")
        action_types = {
            "propose_create_investigation": "create_investigation",
            "propose_link_investigation_evidence": "link_investigation_evidence",
            "propose_investigation_note": "add_investigation_note",
            "propose_investigation_status": "change_investigation_status",
            "propose_close_investigation": "close_investigation",
        }
        if tool_name == "propose_link_investigation_evidence":
            action = {
                "action_type": action_types[tool_name],
                "investigation_ref": arguments.get("investigation_ref"),
                "evidence": {
                    "evidence_type": arguments.get("evidence_type"),
                    "assessment_id": arguments.get("assessment_id"),
                },
            }
        else:
            action = {"action_type": action_types[tool_name], **arguments}
        pending = create_pending_investigation_action(
            principal, conversation_id, original_turn_id, action,
        )
        return pending.model_dump(mode="json")
    elif tool_name == "get_support_ticket":
        validate_arguments(arguments, ["ticket_ref"], required=["ticket_ref"])
        return _without_customer_identity(
            get_support_case(principal, arguments["ticket_ref"])
        )
    elif tool_name == "get_support_ticket_events":
        validate_arguments(arguments, ["ticket_ref"], required=["ticket_ref"])
        return _without_customer_identity(
            get_support_case_events(principal, arguments["ticket_ref"])
        )
    elif tool_name == "propose_support_ticket":
        validate_arguments(
            arguments,
            ["category", "priority", "subject", "description", "language", "amount"],
            required=["category", "priority", "subject"],
        )
        if conversation_id is None or original_turn_id is None:
            raise ValueError("The support proposal context is unavailable.")
        action = {"action_type": "create_support_ticket", **arguments}
        if action.get("language") is None and detected_languages:
            action["language"] = detected_languages[0]
        pending = create_pending_action(
            principal, conversation_id, original_turn_id, action
        )
        return pending.model_dump(mode="json")
    elif tool_name == "prepare_support_ticket_close":
        validate_arguments(arguments, ["ticket_ref"], required=["ticket_ref"])
        if conversation_id is None or original_turn_id is None:
            raise ValueError("The support confirmation context is unavailable.")
        ticket = get_support_case(principal, arguments["ticket_ref"])
        if ticket["status"] not in CUSTOMER_CLOSE_ELIGIBLE:
            return {
                "ticket_ref": ticket["ticket_ref"],
                "subject": ticket["subject"],
                "current_status": ticket["status"],
                "is_synthetic_demo": True,
                "customer_close_eligible": False,
            }
        return {
            "ticket_ref": ticket["ticket_ref"],
            "subject": ticket["subject"],
            "current_status": ticket["status"],
            "is_synthetic_demo": True,
            "customer_close_eligible": True,
        }

    elif tool_name == "propose_card_operation":
        validate_arguments(arguments, ["card_ref", "operation"], required=["card_ref", "operation"])
        if conversation_id is None or original_turn_id is None:
            raise ValueError("The card proposal context is unavailable.")
        pending = create_card_pending_action(principal, arguments["card_ref"], arguments["operation"],
            conversation_id=conversation_id, original_turn_id=original_turn_id)
        return pending.model_dump(mode="json")
    elif tool_name in {"propose_card_incident","create_card_replacement_draft","get_card_replacement",
                       "list_card_replacements","propose_card_replacement"}:
        from services import card_workflows
        if tool_name == "get_card_replacement":
            validate_arguments(arguments,["replacement_ref"],required=["replacement_ref"])
            return card_workflows.get_replacement(principal,arguments["replacement_ref"],include_address=False)
        if tool_name == "list_card_replacements":
            validate_arguments(arguments,["card_ref"])
            return card_workflows.list_replacements(principal,card_ref=arguments.get("card_ref"),include_address=False)
        if conversation_id is None or original_turn_id is None:
            raise ValueError("The card workflow context is unavailable.")
        if tool_name == "propose_card_incident":
            validate_arguments(arguments,["card_ref","category"],required=["card_ref","category"])
            return card_workflows.propose_incident(principal,arguments["card_ref"],arguments["category"],
                conversation_id=conversation_id,original_turn_id=original_turn_id).model_dump(mode="json")
        if tool_name == "create_card_replacement_draft":
            validate_arguments(arguments,["card_ref","reason","idempotency_key"],required=["card_ref","reason","idempotency_key"])
            return card_workflows.create_replacement(principal,arguments["card_ref"],arguments["reason"],arguments["idempotency_key"],include_address=False)
        validate_arguments(arguments,["replacement_ref","operation"],required=["replacement_ref","operation"])
        row=card_workflows.get_replacement(principal,arguments["replacement_ref"],include_address=False)
        return create_card_pending_action(principal,row["card_ref"],arguments["operation"],
            replacement_ref=row["replacement_ref"],conversation_id=conversation_id,original_turn_id=original_turn_id).model_dump(mode="json")

    # Scam tool context is injected by the trusted orchestration layer. The
    # model schemas intentionally expose no text, customer or assessment IDs.
    if tool_name == "assess_current_scam_message":
        validate_arguments(arguments, [])
        if not isinstance(current_user_text, str) or not current_user_text.strip():
            raise ValueError("Current user message is required for assessment.")
        if source_mode not in {"typed_message", "voice_call"}:
            raise ValueError("Unsupported assessment source.")
        return create_assessment(
            principal,
            current_user_text,
            "auto",
            _source_mode=source_mode,
            _detected_languages=detected_languages,
            _is_code_mixed=is_code_mixed,
        )
    elif tool_name == "get_scam_assessment":
        validate_arguments(arguments, [])
        if assessment_reference is None:
            raise ValueError("A trusted assessment reference is required.")
        return get_assessment(principal, assessment_reference)
    elif tool_name == "assess_transaction_risk":
        validate_arguments(arguments, ["transaction_ref"], required=["transaction_ref"])
        if not isinstance(arguments["transaction_ref"], str):
            raise ValueError("Invalid transaction reference.")
        return create_transaction_assessment(principal, arguments["transaction_ref"])
    elif tool_name == "list_transaction_risk_assessments":
        validate_arguments(arguments, ["limit", "cursor"])
        limit = arguments.get("limit", 10)
        cursor = arguments.get("cursor")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Invalid transaction-risk assessment limit.")
        if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 512):
            raise ValueError("Invalid transaction-risk assessment cursor.")
        return list_transaction_assessments(principal, limit=limit, cursor=cursor)
    elif tool_name == "get_transaction_risk_assessment":
        validate_arguments(arguments, ["assessment_id"], required=["assessment_id"])
        try:
            from uuid import UUID
            public_assessment_id = UUID(arguments["assessment_id"])
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid public assessment identifier.") from None
        return get_transaction_assessment(principal, public_assessment_id)

    # Customer profile
    if tool_name == "get_customer_profile":
        validate_arguments(arguments, [])
        return _without_customer_identity(get_customer_profile(customer_id))

    # Account balance / account listing
    elif tool_name == "get_account_balance":
        validate_arguments(arguments, ["account_type", "status"])
        account_type = arguments.get("account_type")
        status = arguments.get("status")
        if account_type is not None:
            if not isinstance(account_type, str) or account_type.strip().upper() not in {"SAVINGS", "SALARY", "CURRENT"}:
                raise ValueError("Account type must be SAVINGS, SALARY, or CURRENT.")
            account_type = account_type.strip().upper()
        if status is not None:
            if not isinstance(status, str) or status.strip().upper() not in {"ACTIVE", "FROZEN", "CLOSED"}:
                raise ValueError("Account status must be ACTIVE, FROZEN, or CLOSED.")
            status = status.strip().upper()
        return get_account_balance(customer_id, account_type=account_type, status=status)

    # Live Indian IPO public market data (independent of private banking DB)
    elif tool_name == "get_ipo_market_data":
        validate_arguments(
            arguments,
            ["query_type", "segment", "exchange", "company_query", "target_date", "force_refresh"],
        )
        from services.market_data.market_data_service import get_ipo_market_data
        return get_ipo_market_data(arguments)

    # Recent transactions
    elif tool_name == "get_recent_transactions":
        validate_arguments(arguments, ["limit", "account_ref", "account_type", "payment_method"])
        limit = arguments.get("limit", 10)
        account_ref = arguments.get("account_ref")
        account_type = arguments.get("account_type")
        payment_method = arguments.get("payment_method")

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100.")
        if account_ref is not None and not isinstance(account_ref, str):
            raise ValueError("Invalid account reference.")
        if account_type is not None:
            if not isinstance(account_type, str) or account_type.strip().upper() not in {"SAVINGS", "SALARY", "CURRENT"}:
                raise ValueError("Account type must be SAVINGS, SALARY, or CURRENT.")
            account_type = account_type.strip().upper()
        if payment_method is not None:
            if not isinstance(payment_method, str) or payment_method.strip().upper() not in {"UPI", "IMPS", "NEFT", "RTGS", "CARD", "NETBANKING"}:
                raise ValueError("Payment method must be UPI, IMPS, NEFT, RTGS, CARD, or NETBANKING.")
            payment_method = payment_method.strip().upper()

        try:
            rows = get_recent_transactions(
                customer_id,
                limit,
                account_ref=account_ref,
                account_type=account_type,
                payment_method=payment_method,
            )
        except AccountNotFoundError:
            raise ValueError("Account not found.") from None
        return _agent_transaction_rows(principal, rows)

    # Transaction search
    elif tool_name == "search_transactions":
        validate_arguments(
            arguments,
            ["merchant", "category", "transaction_type", "min_amount", "max_amount", "start_date", "end_date", "account_ref", "account_type", "payment_method"]
        )

        merchant = arguments.get("merchant")
        category = arguments.get("category")
        transaction_type = arguments.get("transaction_type")
        min_amount = arguments.get("min_amount", 0)
        max_amount = arguments.get("max_amount")
        start_date = arguments.get("start_date")
        end_date = arguments.get("end_date")
        account_ref = arguments.get("account_ref")
        account_type = arguments.get("account_type")
        payment_method = arguments.get("payment_method")

        if account_ref is not None and not isinstance(account_ref, str):
            raise ValueError("Invalid account reference.")
        if account_type is not None:
            if not isinstance(account_type, str) or account_type.strip().upper() not in {"SAVINGS", "SALARY", "CURRENT"}:
                raise ValueError("Account type must be SAVINGS, SALARY, or CURRENT.")
            account_type = account_type.strip().upper()
        if payment_method is not None:
            if not isinstance(payment_method, str) or payment_method.strip().upper() not in {"UPI", "IMPS", "NEFT", "RTGS", "CARD", "NETBANKING"}:
                raise ValueError("Payment method must be UPI, IMPS, NEFT, RTGS, CARD, or NETBANKING.")
            payment_method = payment_method.strip().upper()

        if merchant is not None and (not isinstance(merchant, str) or len(merchant) > 160):
            raise ValueError("Merchant filter is invalid.")

        if category is not None and not isinstance(category, str):
            raise ValueError("Category must be a string.")

        if transaction_type is not None and transaction_type not in {"DEBIT", "CREDIT"}:
            raise ValueError("Transaction type is invalid.")

        if (
            isinstance(min_amount, bool)
            or not isinstance(min_amount, (int, float))
            or min_amount < 0
        ):
            raise ValueError("Minimum amount must be non-negative.")

        if max_amount is not None and (
            isinstance(max_amount, bool) or not isinstance(max_amount, (int, float))
            or max_amount < 0 or max_amount < min_amount
        ):
            raise ValueError("Maximum amount is invalid.")

        if (start_date is None) != (end_date is None):
            raise ValueError("A complete date range is required.")
        if start_date is not None:
            from datetime import date
            try:
                date.fromisoformat(start_date)
                date.fromisoformat(end_date)
            except (TypeError, ValueError):
                raise ValueError("Date filter is invalid.") from None
            if start_date > end_date:
                raise ValueError("Date range is invalid.")

        try:
            rows = search_transactions(
                customer_id,
                merchant=merchant,
                category=category,
                transaction_type=transaction_type,
                min_amount=min_amount,
                max_amount=max_amount,
                start_date=start_date,
                end_date=end_date,
                account_ref=account_ref,
                account_type=account_type,
                payment_method=payment_method,
            )
        except AccountNotFoundError:
            raise ValueError("Account not found.") from None
        return _agent_transaction_rows(principal, rows)

    elif tool_name == "get_transaction_details":
        validate_arguments(arguments, ["transaction_ref"], required=["transaction_ref"])
        reference = arguments["transaction_ref"]
        if not isinstance(reference, str) or not __import__("re").fullmatch(r"TR-[A-F0-9]{48}", reference):
            raise ValueError("Invalid transaction reference.")
        transaction = get_transaction_by_public_reference(customer_id, reference)
        if transaction is not None:
            transaction["transaction_ref"] = reference
        return transaction

    # Cards
    elif tool_name == "get_card_details":
        validate_arguments(arguments, [])
        # The assistant needs selection/status facts, never cardholder data,
        # payment details, account balances or internal numeric identifiers.
        return [{key: row[key] for key in ("card_ref", "card_type", "last_four", "status", "card_network")
                 if key in row} for row in get_card_details(customer_id)]

    # Loans
    elif tool_name == "get_loan_details":
        validate_arguments(arguments, [])
        # Never expose internal numeric loan_id/account_id to the reasoning model.
        return [
            {key: value for key, value in row.items() if key not in {"loan_id", "account_id"}}
            for row in get_loan_details(customer_id)
        ]

    elif tool_name == "get_loan_repayment_schedule":
        validate_arguments(arguments, ["loan_ref", "upcoming_count"])
        from services.loan_schedule_service import (
            LoanScheduleNotFoundError,
            get_loan_repayment_schedule,
        )

        upcoming_count = arguments.get("upcoming_count", 5)
        if isinstance(upcoming_count, bool) or not isinstance(upcoming_count, int) or upcoming_count < 1:
            upcoming_count = 5
        upcoming_count = min(upcoming_count, 24)

        requested_ref = arguments.get("loan_ref")
        if requested_ref is not None:
            try:
                state = get_loan_repayment_schedule(customer_id, str(requested_ref))
            except LoanScheduleNotFoundError:
                return {"loans": [], "error": "Loan not found."}
            target_loans = [{"loan_ref": state["loan_ref"], "loan_type": (state.get("schedule") or {}).get("loan_type"), "state": state}]
        else:
            loans = get_loan_details(customer_id)
            target_loans = []
            for loan in loans:
                if str(loan.get("status") or "").upper() != "ACTIVE":
                    continue
                lref = loan.get("loan_ref")
                if not lref:
                    continue
                state = get_loan_repayment_schedule(customer_id, lref)
                target_loans.append({"loan_ref": lref, "loan_type": loan.get("loan_type"), "state": state})

        summarized = []
        for entry in target_loans:
            state = entry["state"]
            sched = state.get("schedule")
            if not state.get("has_schedule") or not sched:
                summarized.append({
                    "loan_ref": entry["loan_ref"],
                    "loan_type": entry.get("loan_type") or "LOAN",
                    "has_schedule": False,
                    "can_generate": bool(state.get("can_generate")),
                    "unavailable_reason": state.get("unavailable_reason") or "Repayment schedule has not been generated yet.",
                })
                continue
            installments = sched.get("installments") or []
            unpaid = [inst for inst in installments if inst.get("status") != "PAID"]
            next_inst = unpaid[0] if unpaid else None
            after_5 = unpaid[4]["closing_principal"] if len(unpaid) >= 5 else (unpaid[-1]["closing_principal"] if unpaid else "0.00")
            summarized.append({
                "loan_ref": sched["loan_ref"],
                "loan_type": sched["loan_type"],
                "has_schedule": True,
                "is_projection": True,
                "schedule_ref": sched["schedule_ref"],
                "schedule_version": sched["schedule_version"],
                "is_stale": sched["is_stale"],
                "remaining_installments": len(unpaid),
                "paid_installments": sched["summary"]["paid_installments"],
                "next_due_date": next_inst["due_date"] if next_inst else None,
                "next_emi_amount": next_inst["emi_amount"] if next_inst else None,
                "next_principal_component": next_inst["principal_component"] if next_inst else None,
                "next_interest_component": next_inst["interest_component"] if next_inst else None,
                "total_interest_payable": sched["total_interest_payable"],
                "total_amount_payable": sched["total_amount_payable"],
                "remaining_principal_after_5_installments": after_5,
                "upcoming_installments": unpaid[:upcoming_count],
            })
        return {"loans": summarized}

    elif tool_name == "get_loan_payment_history":
        validate_arguments(arguments, ["loan_ref", "limit"])
        from services.loan_payment_service import (
            LoanPaymentNotFoundError,
            get_loan_payment_history,
        )

        limit = arguments.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            limit = 10
        limit = min(limit, 50)

        requested_ref = arguments.get("loan_ref")
        if requested_ref is not None:
            try:
                history = get_loan_payment_history(principal, str(requested_ref), limit=limit)
                return {"loans": [{"loan_ref": history["loan_ref"], "total_items": history["total_items"], "payments": history["items"]}]}
            except LoanPaymentNotFoundError:
                return {"loans": [], "error": "Loan not found."}

        loans = get_loan_details(customer_id)
        entries = []
        for loan in loans:
            lref = loan.get("loan_ref")
            if not lref:
                continue
            history = get_loan_payment_history(principal, lref, limit=limit)
            entries.append({
                "loan_ref": lref,
                "loan_type": loan.get("loan_type") or "LOAN",
                "total_items": history["total_items"],
                "payments": history["items"],
            })
        return {"loans": entries}

    elif tool_name == "get_loan_health":
        validate_arguments(arguments, ["loan_ref", "loan_type"])
        from services.loan_health_service import (
            LoanHealthNotFoundError,
            get_loan_health,
            get_portfolio_loan_health,
        )

        requested_ref = arguments.get("loan_ref")
        requested_type = str(arguments.get("loan_type") or "").strip().lower()
        if requested_ref is not None:
            try:
                single = get_loan_health(customer_id, str(requested_ref))
                return {"as_of_date": single["as_of_date"], "loans": [single["loan"]]}
            except LoanHealthNotFoundError:
                return {"loans": [], "error": "Loan not found."}

        portfolio = get_portfolio_loan_health(customer_id)
        if requested_type:
            filtered = [
                item for item in portfolio["loans"]
                if requested_type in str(item.get("loan_type") or "").lower()
            ]
            if filtered:
                portfolio["loans"] = filtered
        return portfolio

    elif tool_name == "transaction_intelligence":
        from services.transaction_intelligence_service import transaction_report
        return transaction_report(principal,arguments)

    elif tool_name == "investigate_payment_transaction":
        validate_arguments(arguments, ["transaction_ref"], required=["transaction_ref"])
        from services.payment_investigation_service import investigate_payment_transaction
        return investigate_payment_transaction(principal, arguments["transaction_ref"])

    elif tool_name == "investigate_payment_activity":
        validate_arguments(arguments, ["payment_method", "beneficiary", "focus", "start_date", "end_date"])
        from datetime import date as _date
        from services.payment_investigation_service import investigate_portfolio_activity
        start_d = _date.fromisoformat(arguments["start_date"]) if arguments.get("start_date") else None
        end_d = _date.fromisoformat(arguments["end_date"]) if arguments.get("end_date") else None
        return investigate_portfolio_activity(
            principal,
            payment_method=arguments.get("payment_method"),
            beneficiary=arguments.get("beneficiary"),
            focus=arguments.get("focus"),
            start_date=start_d,
            end_date=end_d,
        )

    elif tool_name == "get_loan_advice":
        validate_arguments(arguments,["monthly_income","loan_ref","scenarios"])
        from services.loan_advisor_service import get_loan_advice
        return get_loan_advice(principal,arguments)

    elif tool_name == "assess_loan_eligibility":
        validate_arguments(arguments,["monthly_income","loan_ref"])
        from services.loan_eligibility_service import assess_eligibility
        return assess_eligibility(principal,{"monthly_income":arguments.get("monthly_income")},loan_ref=arguments.get("loan_ref"))

    elif tool_name == "simulate_loan":
        validate_arguments(arguments,["loan_ref","scenarios"],required=["loan_ref"])
        from services.loan_simulation_service import simulate
        return simulate(customer_id,arguments["loan_ref"],{"scenarios":arguments.get("scenarios",[])})

    elif tool_name == "get_repayment_intelligence":
        validate_arguments(arguments, ["loan_ref", "monthly_income"])
        from services.repayment_intelligence_service import (
            RepaymentIntelligenceNotFoundError,
            get_loan_repayment_intelligence,
            get_portfolio_repayment_intelligence,
        )

        requested_ref = arguments.get("loan_ref")
        monthly_income = arguments.get("monthly_income")
        if requested_ref is not None and str(requested_ref).strip():
            try:
                return get_loan_repayment_intelligence(
                    customer_id,
                    str(requested_ref).strip(),
                    monthly_income=monthly_income,
                )
            except RepaymentIntelligenceNotFoundError:
                return {"error": "Loan not found."}

        return get_portfolio_repayment_intelligence(
            customer_id,
            monthly_income=monthly_income,
        )

    elif tool_name == "propose_pay_loan_emi":
        validate_arguments(arguments, ["loan_ref", "loan_type", "repayment_ref", "account_ref"])
        if conversation_id is None or original_turn_id is None:
            raise ValueError("The EMI payment proposal context is unavailable.")
        from backend.api_models import LoanEmiPaymentAction, PendingAction
        from services.loan_payment_service import (
            LoanPaymentConflictError,
            LoanPaymentNotFoundError,
            LoanPaymentValidationError,
            create_emi_payment_challenge,
        )
        from services.loan_schedule_service import generate_loan_repayment_schedule, get_loan_repayment_schedule

        requested_ref = arguments.get("loan_ref")
        requested_type = str(arguments.get("loan_type") or "").strip().upper()
        if requested_type.endswith(" LOAN"):
            requested_type = requested_type[:-5].strip()
        if not requested_ref:
            loans = [row for row in get_loan_details(customer_id) if str(row.get("status") or "").upper() == "ACTIVE"]
            if requested_type:
                matched = [row for row in loans if str(row.get("loan_type") or "").upper() == requested_type]
                if not matched:
                    return {"error": f"No eligible active {requested_type.title()} loan was found."}
                loans = matched
            if not loans:
                return {"error": "No eligible active loan was found."}
            requested_ref = loans[0]["loan_ref"]

        # Ensure an active schedule exists if the customer has not generated it yet.
        try:
            sched_state = get_loan_repayment_schedule(customer_id, str(requested_ref))
            if not sched_state.get("has_schedule") and sched_state.get("can_generate"):
                generate_loan_repayment_schedule(customer_id, str(requested_ref))
        except Exception:
            pass

        try:
            challenge = create_emi_payment_challenge(
                principal,
                str(requested_ref),
                repayment_ref=arguments.get("repayment_ref"),
                account_ref=arguments.get("account_ref"),
                conversation_id=conversation_id,
                original_turn_id=original_turn_id,
            )
        except (LoanPaymentNotFoundError, LoanPaymentValidationError, LoanPaymentConflictError) as exc:
            return {"error": str(exc)}

        pending = PendingAction(
            confirmation_id=challenge["confirmation_id"],
            conversation_id=conversation_id,
            original_turn_id=original_turn_id,
            summary=challenge["message"],
            action=LoanEmiPaymentAction.model_validate(challenge["action"]),
            expires_at=challenge["expires_at"],
        )
        return pending.model_dump(mode="json")

    # EMI calculation
    elif tool_name == "calculate_emi":
        validate_arguments(
            arguments,
            [
                "principal",
                "annual_interest_rate",
                "tenure_months"
            ],
            required=[
                "principal",
                "annual_interest_rate",
                "tenure_months"
            ]
        )

        return calculate_emi(
            arguments["principal"],
            arguments["annual_interest_rate"],
            arguments["tenure_months"]
        )

    # Spending summary
    elif tool_name == "get_spending_summary":
        validate_arguments(arguments, ["year", "month", "period_key", "start_date", "end_date"])
        year = arguments.get("year")
        month = arguments.get("month")
        period_key = arguments.get("period_key")
        start_date = arguments.get("start_date")
        end_date = arguments.get("end_date")
        if period_key is not None or start_date is not None or end_date is not None:
            return get_spending_summary(
                customer_id,
                period_key=period_key,
                start_date=start_date,
                end_date=end_date,
            )
        if (year is None) != (month is None):
            raise ValueError("Provide both year and month, or neither.")
        if year is not None:
            validate_month(year, month)
        return get_spending_summary(customer_id, year=year, month=month)

    elif tool_name == "get_monthly_transaction_summary":
        validate_arguments(arguments, ["year", "month"], required=["year", "month"])
        validate_month(arguments["year"], arguments["month"])
        return get_monthly_transaction_summary(customer_id, arguments["year"], arguments["month"])

    # Category breakdown
    elif tool_name == "get_category_breakdown":
        validate_arguments(arguments, ["year", "month", "period_key", "start_date", "end_date"])
        year = arguments.get("year")
        month = arguments.get("month")
        period_key = arguments.get("period_key")
        start_date = arguments.get("start_date")
        end_date = arguments.get("end_date")
        if period_key is not None or start_date is not None or end_date is not None:
            return get_category_breakdown(
                customer_id,
                period_key=period_key,
                start_date=start_date,
                end_date=end_date,
            )
        if (year is None) != (month is None):
            raise ValueError("Provide both year and month, or neither.")
        if year is not None:
            validate_month(year, month)
        return get_category_breakdown(customer_id, year=year, month=month)

    # Top merchants
    elif tool_name == "get_top_merchants":
        validate_arguments(arguments, ["limit", "year", "month", "period_key", "start_date", "end_date"])
        limit = arguments.get("limit", 5)
        year = arguments.get("year")
        month = arguments.get("month")
        period_key = arguments.get("period_key")
        start_date = arguments.get("start_date")
        end_date = arguments.get("end_date")

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("Limit must be between 1 and 50.")
        if period_key is not None or start_date is not None or end_date is not None:
            return get_top_merchants(
                customer_id,
                limit,
                period_key=period_key,
                start_date=start_date,
                end_date=end_date,
            )
        if (year is None) != (month is None):
            raise ValueError("Provide both year and month, or neither.")
        if year is not None:
            validate_month(year, month)

        return get_top_merchants(customer_id, limit, year=year, month=month)

    # Large transactions
    elif tool_name == "find_large_transactions":
        validate_arguments(arguments, ["threshold", "limit"])
        threshold = arguments.get("threshold", 10000)
        limit = arguments.get("limit")

        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or threshold < 0
        ):
            raise ValueError("Threshold must be non-negative.")

        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100
        ):
            raise ValueError("Limit must be between 1 and 100.")
        return _agent_transaction_rows(
            principal, find_large_transactions(customer_id, threshold, limit=limit)
        )

    # Monthly / period spending comparison and advisory
    elif tool_name in {
        "compare_monthly_spending",
        "calculate_savings_rate",
        "detect_unusual_spending",
        "generate_budget_recommendations",
        "generate_financial_advisory_report",
    }:
        period_tools = {"detect_unusual_spending", "generate_budget_recommendations"}
        allowed_args = ["year", "month", "period_key", "start_date", "end_date"] if tool_name in period_tools else ["year", "month"]
        validate_arguments(arguments, allowed_args)
        period_key = arguments.get("period_key") if tool_name in period_tools else None
        start_date = arguments.get("start_date") if tool_name in period_tools else None
        end_date = arguments.get("end_date") if tool_name in period_tools else None
        if period_key is not None or start_date is not None or end_date is not None:
            if tool_name == "detect_unusual_spending":
                return detect_unusual_spending(
                    customer_id,
                    period_key=period_key,
                    start_date=start_date,
                    end_date=end_date,
                )
            return generate_budget_recommendations(
                customer_id,
                period_key=period_key,
                start_date=start_date,
                end_date=end_date,
            )

        year = arguments.get("year")
        month = arguments.get("month")
        if (year is None) != (month is None):
            raise ValueError("Provide both year and month, or neither.")
        if year is None:
            year, month = get_latest_transaction_period(customer_id)
        else:
            validate_month(year, month)

        dispatch = {
            "compare_monthly_spending": compare_monthly_spending,
            "calculate_savings_rate": calculate_savings_rate,
            "detect_unusual_spending": detect_unusual_spending,
            "generate_budget_recommendations": generate_budget_recommendations,
            "generate_financial_advisory_report": generate_financial_advisory_report,
        }
        return dispatch[tool_name](customer_id, year, month)

    # Complete customer context
    elif tool_name == "get_customer_context":
        validate_arguments(arguments, ["year", "month"])

        year = arguments.get("year")
        month = arguments.get("month")

        if (year is None) != (month is None):
            raise ValueError(
                "Provide both year and month, or neither."
            )

        if year is not None:
            validate_month(year, month)

        return _without_customer_identity(
            get_customer_context(customer_id, year, month)
        )

    else:
        raise ValueError(
            f"Tool '{tool_name}' is not authorized."
        )


def get_available_tools():
    """Return the approved tool definitions."""

    return TOOL_DEFINITIONS.copy()


# --------------------------------------------------
# AUTHORITATIVE TOOL METADATA & GOVERNANCE REGISTRY
# --------------------------------------------------

VALID_EXPOSURE_POLICIES = frozenset({"MODEL_EXPOSED", "BLOCKED"})
VALID_EFFECT_CLASSES = frozenset({
    "READ_ONLY",
    "REFERENCE_INIT_READ",
    "ASSESSMENT_READ",
    "DRAFT_MUTATION",
    "PROPOSAL",
    "BLOCKED",
})
VALID_AUTH_REQUIREMENTS = frozenset({
    "AUTHENTICATED_CUSTOMER_PRINCIPAL",
})
VALID_OWNERSHIP_SCOPES = frozenset({
    "OWNER_SCOPED",
    "STATELESS_CALCULATOR",
})

_TOOL_GOVERNANCE_SPECS: dict[str, dict[str, object]] = {
    "transaction_intelligence": {
        "handler_name": "services.transaction_intelligence_service.transaction_report",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (
            "start_date", "end_date", "compare_start_date", "compare_end_date",
            "merchant", "category", "payment_method", "transaction_type", "status",
            "min_amount", "max_amount", "sort_by", "sort_order", "limit",
        ),
    },
    "investigate_payment_transaction": {
        "handler_name": "services.payment_investigation_service.investigate_payment_transaction",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("transaction_ref",),
    },
    "investigate_payment_activity": {
        "handler_name": "services.payment_investigation_service.investigate_portfolio_activity",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("payment_method", "beneficiary", "focus", "start_date", "end_date"),
    },
    "get_loan_advice": {
        "handler_name": "services.loan_advisor_service.get_loan_advice",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("monthly_income", "loan_ref", "scenarios"),
    },
    "assess_loan_eligibility": {
        "handler_name": "services.loan_eligibility_service.assess_eligibility",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("monthly_income", "loan_ref"),
    },
    "simulate_loan": {
        "handler_name": "services.loan_simulation_service.simulate_loan_repayment",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("loan_ref", "scenarios"),
    },
    "assess_current_scam_message": {
        "handler_name": "services.scam_assessment_service.create_assessment",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "ASSESSMENT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (),
    },
    "get_scam_assessment": {
        "handler_name": "services.scam_assessment_service.get_assessment",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (),
    },
    "assess_transaction_risk": {
        "handler_name": "services.transaction_risk_persistence.create_transaction_assessment",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "ASSESSMENT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("transaction_ref",),
    },
    "list_transaction_risk_assessments": {
        "handler_name": "services.transaction_risk_persistence.list_transaction_assessments",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("limit", "cursor"),
    },
    "get_transaction_risk_assessment": {
        "handler_name": "services.transaction_risk_persistence.get_transaction_assessment",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("assessment_id",),
    },
    "get_customer_profile": {
        "handler_name": "services.banking_service.get_customer_profile",
        "exposure_policy": "BLOCKED",
        "effect_class": "BLOCKED",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (),
        "exclusion_reason": "Returns raw customer profile PII (name, email, phone, account numbers); blocked from LLM exposure and provider egress.",
    },
    "get_account_balance": {
        "handler_name": "services.banking_service.get_account_balance",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("account_type", "status"),
    },
    "get_ipo_market_data": {
        "handler_name": "services.market_data.market_data_service.get_ipo_market_data",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "PUBLIC_MARKET_DATA",
        "input_parameters": ("query_type", "segment", "exchange", "company_query", "target_date", "force_refresh"),
    },
    "get_recent_transactions": {
        "handler_name": "services.banking_service.get_recent_transactions",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("limit", "account_ref", "account_type", "payment_method"),
    },
    "search_transactions": {
        "handler_name": "services.banking_service.search_transactions",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (
            "merchant", "category", "transaction_type", "min_amount",
            "max_amount", "start_date", "end_date", "account_ref", "account_type", "payment_method",
        ),
    },
    "get_transaction_details": {
        "handler_name": "services.banking_service.get_transaction_by_public_reference",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("transaction_ref",),
    },
    "get_card_details": {
        "handler_name": "services.banking_service.get_card_details",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (),
    },
    "propose_card_operation": {
        "handler_name": "services.pending_action_service.create_card_pending_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("card_ref", "operation"),
    },
    "propose_card_incident": {
        "handler_name": "services.card_workflows.propose_incident",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("card_ref", "category"),
    },
    "create_card_replacement_draft": {
        "handler_name": "services.card_workflows.create_replacement",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "DRAFT_MUTATION",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("card_ref", "reason", "idempotency_key"),
    },
    "get_card_replacement": {
        "handler_name": "services.card_workflows.get_replacement",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("replacement_ref",),
    },
    "list_card_replacements": {
        "handler_name": "services.card_workflows.list_replacements",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("card_ref",),
    },
    "propose_card_replacement": {
        "handler_name": "services.pending_action_service.create_card_pending_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("replacement_ref", "operation"),
    },
    "get_loan_details": {
        "handler_name": "services.banking_service.get_loan_details",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": (),
    },
    "get_loan_repayment_schedule": {
        "handler_name": "services.loan_schedule_service.get_customer_loan_repayment_schedule",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("loan_ref", "upcoming_count"),
    },
    "get_loan_payment_history": {
        "handler_name": "services.loan_payment_service.get_loan_payment_history",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("loan_ref", "limit"),
    },
    "propose_pay_loan_emi": {
        "handler_name": "services.loan_payment_service.create_emi_payment_challenge",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("loan_ref", "loan_type", "repayment_ref", "account_ref"),
    },
    "get_loan_health": {
        "handler_name": "services.loan_health_service.get_customer_loan_health",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("loan_ref", "loan_type"),
    },
    "get_repayment_intelligence": {
        "handler_name": "services.loan_repayment_intelligence_service.get_customer_repayment_intelligence",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("loan_ref", "monthly_income"),
    },
    "calculate_emi": {
        "handler_name": "services.banking_service.calculate_emi",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "STATELESS_CALCULATOR",
        "input_parameters": ("principal", "annual_interest_rate", "tenure_months"),
    },
    "get_spending_summary": {
        "handler_name": "services.financial_intelligence.get_spending_summary",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "get_monthly_transaction_summary": {
        "handler_name": "services.financial_intelligence.get_monthly_transaction_summary",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "get_category_breakdown": {
        "handler_name": "services.financial_intelligence.get_category_breakdown",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "get_top_merchants": {
        "handler_name": "services.financial_intelligence.get_top_merchants",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("limit", "year", "month"),
    },
    "find_large_transactions": {
        "handler_name": "services.financial_intelligence.find_large_transactions",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "REFERENCE_INIT_READ",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("threshold", "limit"),
    },
    "compare_monthly_spending": {
        "handler_name": "services.financial_advisor.compare_monthly_spending",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "calculate_savings_rate": {
        "handler_name": "services.financial_advisor.calculate_savings_rate",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "detect_unusual_spending": {
        "handler_name": "services.financial_advisor.detect_unusual_spending",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "generate_budget_recommendations": {
        "handler_name": "services.financial_advisor.generate_budget_recommendations",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "generate_financial_advisory_report": {
        "handler_name": "services.financial_advisor.generate_financial_advisory_report",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
    },
    "get_customer_context": {
        "handler_name": "services.customer_context.get_customer_context",
        "exposure_policy": "BLOCKED",
        "effect_class": "BLOCKED",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("year", "month"),
        "exclusion_reason": "Aggregates full customer profile and raw account numbers; blocked from LLM exposure and provider egress.",
    },
    "list_support_tickets": {
        "handler_name": "services.customer_support_service.list_support_cases",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("limit", "status", "category", "priority"),
    },
    "get_support_ticket": {
        "handler_name": "services.customer_support_service.get_support_case",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("ticket_ref",),
    },
    "get_support_ticket_events": {
        "handler_name": "services.customer_support_service.get_support_case_events",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("ticket_ref",),
    },
    "propose_support_ticket": {
        "handler_name": "services.pending_action_service.create_pending_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("category", "priority", "subject", "description", "language", "amount"),
    },
    "prepare_support_ticket_close": {
        "handler_name": "services.customer_support_service.get_support_case",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("ticket_ref",),
    },
    "list_investigations": {
        "handler_name": "services.investigation_service.list_investigations",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("limit", "cursor", "status", "category"),
    },
    "get_investigation": {
        "handler_name": "services.investigation_service.get_investigation",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("investigation_ref",),
    },
    "propose_create_investigation": {
        "handler_name": "services.investigation_service.create_pending_investigation_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("title", "category", "summary", "evidence"),
    },
    "propose_link_investigation_evidence": {
        "handler_name": "services.investigation_service.create_pending_investigation_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("investigation_ref", "evidence_type", "assessment_id"),
    },
    "propose_investigation_note": {
        "handler_name": "services.investigation_service.create_pending_investigation_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("investigation_ref", "note"),
    },
    "propose_investigation_status": {
        "handler_name": "services.investigation_service.create_pending_investigation_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("investigation_ref", "status"),
    },
    "propose_close_investigation": {
        "handler_name": "services.investigation_service.create_pending_investigation_action",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("investigation_ref",),
    },
    "start_account_application": {
        "handler_name": "services.account_application_service.start_application",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "DRAFT_MUTATION",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("account_type",),
    },
    "get_account_application": {
        "handler_name": "services.account_application_service.get_application",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref",),
    },
    "update_account_application": {
        "handler_name": "services.account_application_service.update_application",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "DRAFT_MUTATION",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref", "account_type", "employment_category"),
    },
    "validate_account_application": {
        "handler_name": "services.account_application_service.validate_application",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref",),
    },
    "get_required_application_documents": {
        "handler_name": "services.account_application_service.get_required_documents",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("account_type",),
    },
    "get_application_document_status": {
        "handler_name": "services.account_application_service.get_document_status",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref",),
    },
    "prepare_account_application_submission": {
        "handler_name": "services.account_application_service.prepare_submission",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref",),
    },
    "get_account_application_status": {
        "handler_name": "services.account_application_service.get_application_status",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref", "account_type"),
    },
    "get_account_application_timeline": {
        "handler_name": "services.account_application_service.get_application_timeline",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref",),
    },
    "get_account_onboarding_requirements": {
        "handler_name": "services.account_application_service.get_application_requirements",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "READ_ONLY",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref", "account_type"),
    },
    "prepare_cancel_account_application": {
        "handler_name": "services.account_application_service.prepare_cancellation",
        "exposure_policy": "MODEL_EXPOSED",
        "effect_class": "PROPOSAL",
        "ownership_scope": "OWNER_SCOPED",
        "input_parameters": ("application_ref",),
    },
}


def get_tool_metadata_registry() -> dict[str, dict[str, object]]:
    """Return the authoritative, reconciled tool governance registry."""
    registry: dict[str, dict[str, object]] = {}
    for definition in TOOL_DEFINITIONS:
        name = str(definition["name"])
        spec = _TOOL_GOVERNANCE_SPECS.get(name, {})
        exposure = str(spec.get("exposure_policy", ""))
        registry[name] = {
            "name": name,
            "description": str(definition.get("description") or ""),
            "input_parameters": tuple(spec.get("input_parameters", ())),
            "handler_name": str(spec.get("handler_name") or ""),
            "exposure_policy": exposure,
            "effect_class": str(spec.get("effect_class") or ""),
            "auth_requirement": "AUTHENTICATED_CUSTOMER_PRINCIPAL",
            "ownership_scope": str(spec.get("ownership_scope") or "OWNER_SCOPED"),
            "egress_contract_key": "BLOCKED" if exposure == "BLOCKED" else name,
            "exclusion_reason": spec.get("exclusion_reason"),
        }
    return registry
