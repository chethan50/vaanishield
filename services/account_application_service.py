"""Owner-scoped synthetic account-opening applications.

Everything here is a SYNTHETIC DEMO workflow. No real bank, government or KYC
system is contacted, and no document is verified. Validation, ownership,
status transitions, document handling and submission are all deterministic
Python; an LLM never decides that an application is complete or submitted.

State machine: DRAFT -> PENDING_CONFIRMATION -> SUBMITTED -> APPROVED -> PROVISIONED.
Submission stays immutable in the original table. Effective approval/provisioning
states are derived from the approval record and the uniquely linked account.
Any edit to a PENDING_CONFIRMATION application returns it to DRAFT, so a
confirmation always refers to exactly the content that was reviewed.
"""

from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from services import database
from services.banking_service import get_customer_profile_by_key
from services.onboarding_policy import (
    OVD_DOCUMENT_TYPES,
    OVD_OPTIONS,
    PRODUCT_POLICIES,
    SUPPLEMENTARY_ADDRESS_PROOF_TYPES,
    TAX_DECLARATION_MODES,
    build_onboarding_requirements,
    get_bank_policy,
    get_policy_catalog,
    summarize_onboarding_readiness,
)
from services.principal import CustomerPrincipal
from services.kyc_document_validation import KYCContentError, validate_document


SYNTHETIC_NOTICE = (
    "Synthetic VaaniShield demo workflow. Account types, rules and documents are "
    "demonstration data only; nothing is verified by a bank or government system."
)

ACTIVE_STATUSES = ("DRAFT", "PENDING_CONFIRMATION")
STATUS_NOTES = {
    "DRAFT": "Draft saved. You can resume it any time.",
    "PENDING_CONFIRMATION": "Review prepared. Nothing has been submitted until you press the Confirm button.",
    "SUBMITTED": (
        "Submitted and pending synthetic approval. No account has been opened. "
        "Request the separate demo approval check in Track Applications."
    ),
    "APPROVED": "Synthetic approval checks passed. Confirm account provisioning in Track Applications; no account has been opened yet.",
    "PROVISIONED": "Your synthetic VaaniShield account has been opened and is available in Accounts. No real bank is connected.",
    "CANCELLED": "This application has been cancelled. Historical audit events remain preserved.",
}

EMPLOYMENT_CATEGORIES = (
    "SALARIED", "GOVERNMENT_EMPLOYEE", "SELF_EMPLOYED", "BUSINESS_OWNER",
    "STUDENT", "RETIRED", "OTHER",
)
EMPLOYMENT_STATUS_CHOICES = ("PERMANENT", "PROBATION", "CONTRACT", "GOVERNMENT", "OTHER")
BUSINESS_TYPES = (
    "SOLE_PROPRIETORSHIP",
    "PARTNERSHIP",
    "LLP",
    "PRIVATE_LIMITED",
    "FREELANCER_PROFESSIONAL",
    "OTHER",
)
BUSINESS_REGISTRATION_TYPES = (
    "GST",
    "UDYAM_MSME",
    "SHOP_AND_ESTABLISHMENT",
    "INCORPORATION_CERT",
    "PROFESSIONAL_PRACTICE",
    "OTHER",
)
TURNOVER_BANDS = ("UP_TO_10L", "10L_TO_50L", "50L_TO_2CR", "ABOVE_2CR")
NOMINEE_RELATIONSHIPS = ("SPOUSE", "PARENT", "CHILD", "SIBLING", "OTHER")

DOCUMENT_TYPES = {
    "AADHAAR_DEMO": "Aadhaar demonstration document",
    "PAN_DEMO": "PAN demonstration document",
    "ADDRESS_PROOF_DEMO": "Address proof demonstration document",
}

ALL_DOCUMENT_TYPES = {
    **DOCUMENT_TYPES,
    "PASSPORT_DEMO": "Passport (Demo)",
    "DRIVING_LICENCE_DEMO": "Driving Licence (Demo)",
    "VOTER_ID_DEMO": "Voter Identity Card (Demo)",
    "NREGA_JOB_CARD_DEMO": "NREGA Job Card (Demo)",
    "NPR_LETTER_DEMO": "NPR Letter (Demo)",
    "FORM60_DEMO": "Form 60 supporting declaration (Demo)",
    "PHOTOGRAPH_DEMO": "Applicant photograph (PNG/JPEG)",
    "EMPLOYMENT_PROOF_DEMO": "Employment / salary proof document",
    "BUSINESS_REG_DEMO": "Business registration proof document",
}

EVENT_LABELS = {
    "CREATED": "Application started",
    "UPDATED": "Details updated",
    "DETAILS_REUSED": "Profile details reused",
    "DOCUMENT_UPLOADED": "Document uploaded & locally validated",
    "DOCUMENT_REMOVED": "Document removed",
    "DOCUMENT_REUSED": "Existing document linked",
    "MOBILE_OTP_REQUESTED": "Synthetic mobile OTP requested",
    "MOBILE_OTP_VERIFIED": "Mobile number verified (Synthetic Demo)",
    "REVIEW_PREPARED": "Review & declaration prepared",
    "REVIEW_INVALIDATED": "Review invalidated after edit",
    "SUBMITTED": "Application submitted",
    "APPROVED": "Synthetic approval checks passed",
    "PROVISIONED": "Synthetic account provisioned",
    "CANCELLATION_REQUESTED": "Cancellation confirmation prepared",
    "CANCELLED": "Application cancelled",
    "ARCHIVED": "Draft archived",
}

# Clearly synthetic business rules. They are NOT real eligibility conditions,
# interest rates, minimum balances or fees, and none are stated here.
ACCOUNT_TYPES = {
    "SAVINGS": {
        "label": "Savings account",
        "description": "Synthetic demo savings account for everyday deposits.",
        "required_documents": ("AADHAAR_DEMO", "PAN_DEMO"),
        "required_employment": None,
        "employment_rule": "Employment category is optional.",
    },
    "SALARY": {
        "label": "Salary account",
        "description": "Synthetic demo salary account for salaried customers.",
        "required_documents": ("AADHAAR_DEMO", "PAN_DEMO"),
        "required_employment": ("SALARIED", "GOVERNMENT_EMPLOYEE"),
        "employment_rule": "Employment category must be Salaried or Government employee.",
    },
    "CURRENT": {
        "label": "Current account",
        "description": "Synthetic demo current account for self-employed customers and businesses.",
        "required_documents": ("AADHAAR_DEMO", "PAN_DEMO", "ADDRESS_PROOF_DEMO"),
        "required_employment": ("SELF_EMPLOYED", "BUSINESS_OWNER"),
        "employment_rule": "Employment category must be Self-employed or Business owner.",
    },
}

FIELD_LABELS = {
    "account_type": "Account type",
    "date_of_birth": "Date of birth",
    "phone": "Phone number",
    "address_line": "Address",
    "city": "City",
    "state": "State",
    "postal_code": "PIN code",
    "employment_category": "Employment category",
    "nominee_name": "Nominee name",
    "nominee_relationship": "Nominee relationship",
    "selected_ovd_type": "Officially Valid Document (OVD)",
    "ovd_has_current_address": "OVD carries current residential address",
    "tax_declaration_type": "Tax declaration mode (PAN or Form 60)",
    "pan_reference": "PAN reference",
    "form60_data": "Form 60 declaration",
    "supplementary_address_proof_type": "Supplementary address proof type",
    "photograph_required": "Applicant photograph requirement",
    "employer_name": "Employer name",
    "employment_status": "Employment status",
    "employee_identifier": "Employee identifier",
    "declared_monthly_income": "Declared monthly income (INR)",
    "business_name": "Business / entity name",
    "business_type": "Business constitution / type",
    "business_address": "Business address",
    "nature_of_business": "Nature of business",
    "business_registration_type": "Business registration type",
    "annual_turnover_band": "Annual turnover band",
    "initial_deposit_amount": "Initial funding declaration (INR)",
    "consent_accepted": "Applicant KYC consent & accuracy confirmation",
}
EDITABLE_FIELDS = tuple(FIELD_LABELS)
_PERSONAL_FIELDS = (
    "full_name",
    "date_of_birth",
    "phone",
    "email",
    "address_line",
    "city",
    "state",
    "postal_code",
    "employment_category",
    "nominee_name",
    "nominee_relationship",
    "selected_ovd_type",
    "ovd_has_current_address",
    "tax_declaration_type",
    "pan_reference",
    "supplementary_address_proof_type",
    "mobile_verified",
    "mobile_verified_at",
    "mobile_verification_mode",
    "photograph_required",
    "employer_name",
    "employment_status",
    "employee_identifier",
    "declared_monthly_income",
    "business_name",
    "business_type",
    "business_address",
    "nature_of_business",
    "business_registration_type",
    "annual_turnover_band",
    "initial_deposit_amount",
    "initial_deposit_status",
    "consent_accepted",
)

MINIMUM_AGE_YEARS = 18
MAXIMUM_AGE_YEARS = 120
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
_DOCUMENT_FORMATS = {
    "application/pdf": (".pdf", lambda data: data.startswith(b"%PDF-")),
    "image/png": (".png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/jpeg": (".jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
}
# Resolved lazily so importing this module never touches the filesystem.
# Deployed, VAANISHIELD_DOCUMENT_ROOT points at the persistent disk so uploads survive redeploys.
DOCUMENT_ROOT = Path(os.getenv("VAANISHIELD_DOCUMENT_ROOT", "").strip() or (database.DATA_DIR / "kyc_documents"))

_REF_PATTERN = re.compile(r"^VSA-[A-F0-9]{16}$")
_STORAGE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_PAN_PATTERN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_PII_REDACTION_PATTERNS = (
    (re.compile(r"\b[2-9][0-9]{11}\b"), "[REDACTED-NUM]"),
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"), "[REDACTED-TAX-ID]"),
    (re.compile(r"\b[6-9]\d{9}\b"), "[REDACTED-PHONE]"),
    (re.compile(r"\S+@\S+\.\S+"), "[REDACTED-EMAIL]"),
)


class ApplicationError(ValueError):
    """Safe application error; messages are suitable for API responses."""


class ApplicationNotFound(LookupError):
    """The application or document does not exist for this customer."""


class ApplicationConflict(ApplicationError):
    """The requested transition is not allowed in the current state."""


class ApplicationValidationError(ApplicationError):
    """One or more submitted values failed deterministic validation."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(item["message"] for item in self.errors) or "Invalid application data.")


class DocumentRejected(ApplicationError):
    """The uploaded file failed type, size or content validation."""

    def __init__(self, message, *, reason_code="DOCUMENT_REJECTED", pdf_structure=None):
        self.reason_code = reason_code
        self.pdf_structure = pdf_structure
        super().__init__(message)


# ---------------------------------------------------------------------------
# Infrastructure
# ---------------------------------------------------------------------------

def _row_get(row, key, default=None):
    try:
        keys = row.keys()
    except AttributeError:
        return row.get(key, default) if isinstance(row, dict) else default
    return row[key] if key in keys else default


def _ensure_onboarding_schema(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(account_applications)")}
    if "cancelled_at" not in cols or "selected_ovd_type" not in cols:
        database.ensure_account_onboarding_schema(conn)


@contextmanager
def _transaction():
    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_onboarding_schema(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _readonly_connection():
    conn = database.get_connection()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(account_applications)")}
        if "cancelled_at" not in cols or "selected_ovd_type" not in cols:
            conn.execute("BEGIN IMMEDIATE")
            database.ensure_account_onboarding_schema(conn)
            conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def _now():
    return datetime.now(timezone.utc)


def _ts(value=None):
    return (value or _now()).astimezone(timezone.utc).isoformat(timespec="microseconds")


def _owner(principal):
    """Return (customer_key, customer_id) for a verified demo principal."""
    if (
        not isinstance(principal, CustomerPrincipal)
        or principal.auth_method != "demo_cookie"
        or principal.customer_key not in frozenset(database.DEMO_CUSTOMER_KEYS.values())
        or principal.expires_at <= _now()
    ):
        raise PermissionError("An authenticated demo customer is required.")
    profile = get_customer_profile_by_key(principal.customer_key)
    if profile is None:
        raise PermissionError("The authenticated demo customer is unavailable.")
    return principal.customer_key, profile


def _audit(conn, profile, action, application_ref):
    # Audit details carry only the public reference: never personal data.
    conn.execute(
        "INSERT INTO audit_logs (customer_id, action, details) VALUES (?, ?, ?)",
        (profile["customer_id"], action, f"application_ref={application_ref}"),
    )


def _sanitize_event_summary(summary):
    text = re.sub(r"\s+", " ", str(summary or "")).strip()
    for pattern, token in _PII_REDACTION_PATTERNS:
        text = pattern.sub(token, text)
    return text[:280]


def _event(
    conn,
    row,
    owner,
    event_type,
    summary,
    profile=None,
    *,
    event_status="COMPLETED",
    actor_type="CUSTOMER",
    application_status=None,
    idempotency_key=None,
    metadata=None,
):
    clean_summary = _sanitize_event_summary(summary)
    app_status = application_status or _row_get(row, "status")
    meta_json = json.dumps(metadata, ensure_ascii=True, sort_keys=True) if metadata else None
    verb = "INSERT OR IGNORE INTO" if idempotency_key else "INSERT INTO"
    cursor = conn.execute(
        f"{verb} account_application_events "
        "(application_id, customer_key, event_type, summary, occurred_at, "
        "event_status, actor_type, application_status, idempotency_key, metadata_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row["application_id"],
            owner,
            event_type,
            clean_summary,
            _ts(),
            event_status,
            actor_type,
            app_status,
            idempotency_key,
            meta_json,
        ),
    )
    if profile is not None and cursor.rowcount == 1:
        _audit(conn, profile, "ACCOUNT_APPLICATION_" + event_type, row["application_ref"])


def _find(conn, owner, application_ref=None, *, for_status=None):
    """Owner-scoped lookup. A foreign or unknown reference is simply not found."""
    if application_ref is None:
        row = conn.execute(
            "SELECT * FROM account_applications WHERE customer_key = ? "
            "AND status IN ('DRAFT', 'PENDING_CONFIRMATION') AND cancelled_at IS NULL "
            "ORDER BY application_id DESC LIMIT 1",
            (owner,),
        ).fetchone()
        if row is None and for_status != "active":
            row = conn.execute(
                "SELECT * FROM account_applications WHERE customer_key = ? AND is_archived = 0 "
                "ORDER BY created_at DESC, application_id DESC LIMIT 1",
                (owner,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM account_applications WHERE customer_key = ? "
                    "ORDER BY created_at DESC, application_id DESC LIMIT 1",
                    (owner,),
                ).fetchone()
    else:
        if not isinstance(application_ref, str) or not _REF_PATTERN.fullmatch(application_ref.upper()):
            raise ApplicationNotFound("Application not found.")
        row = conn.execute(
            "SELECT * FROM account_applications WHERE application_ref = ? AND customer_key = ?",
            (application_ref.upper(), owner),
        ).fetchone()
    if row is None:
        raise ApplicationNotFound("Application not found.")
    return row


# ---------------------------------------------------------------------------
# Field normalization and validation (pure Python)
# ---------------------------------------------------------------------------

def _error(code, field, message):
    return {"code": code, "field": field, "message": message}


def _clean(value, *, minimum, maximum, field, pattern=None, label=None):
    if not isinstance(value, str):
        raise ApplicationValidationError([_error("INVALID_TYPE", field, f"{label or field} must be text.")])
    text = re.sub(r"\s+", " ", value).strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in text):
        raise ApplicationValidationError([_error("INVALID_CHARACTERS", field, f"{label or field} contains invalid characters.")])
    if not minimum <= len(text) <= maximum:
        raise ApplicationValidationError([_error(
            "INVALID_LENGTH", field, f"{label or field} must be {minimum} to {maximum} characters.",
        )])
    if pattern is not None and not pattern(text):
        raise ApplicationValidationError([_error("INVALID_FORMAT", field, f"{label or field} has an invalid format.")])
    return text


def _is_name(text):
    return all(character.isalpha() or character in " .'-" or "\u0900" <= character <= "\u0dff" for character in text)


def _is_address(text):
    return all(
        character.isalnum() or character in " ,.-/#'" or "\u0900" <= character <= "\u0dff"
        for character in text
    )


def parse_date_of_birth(value, today=None):
    today = today or date.today()
    try:
        parsed = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise ApplicationValidationError([_error("INVALID_DATE", "date_of_birth", "Date of birth must be a valid date (YYYY-MM-DD).")])
    if parsed >= today:
        raise ApplicationValidationError([_error("INVALID_DATE", "date_of_birth", "Date of birth cannot be in the future.")])
    age = today.year - parsed.year - ((today.month, today.day) < (parsed.month, parsed.day))
    if age < MINIMUM_AGE_YEARS:
        raise ApplicationValidationError([_error(
            "UNDER_MINIMUM_AGE", "date_of_birth",
            f"Applicants must be at least {MINIMUM_AGE_YEARS} years old (synthetic demo rule).",
        )])
    if age > MAXIMUM_AGE_YEARS:
        raise ApplicationValidationError([_error("INVALID_DATE", "date_of_birth", "Date of birth is not plausible.")])
    return parsed.isoformat()


def normalize_phone(value):
    if not isinstance(value, str):
        return None
    digits = re.sub(r"[\s-]", "", value)
    digits = re.sub(r"^(?:\+91|0091|91|0)(?=\d{10}$)", "", digits)
    return digits if re.fullmatch(r"[6-9]\d{9}", digits) else None


def _parse_bool(value, *, field):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in {"true", "1", "yes", "on"}:
            return True
        if norm in {"false", "0", "no", "off"}:
            return False
    raise ApplicationValidationError([_error("INVALID_TYPE", field, f"{FIELD_LABELS[field]} must be a boolean.")])


def _normalize_decimal_str(value, *, field, maximum=Decimal("100000000.00")):
    if isinstance(value, bool):
        raise ApplicationValidationError([_error("INVALID_TYPE", field, f"{FIELD_LABELS[field]} must be numeric.")])
    if isinstance(value, float):
        text = f"{value:.2f}"
    else:
        text = str(value).strip().replace(",", "")
    if not text:
        raise ApplicationValidationError([_error("INVALID_FORMAT", field, f"{FIELD_LABELS[field]} cannot be empty.")])
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ApplicationValidationError([_error("INVALID_FORMAT", field, f"{FIELD_LABELS[field]} must be a valid decimal amount.")]) from None
    if dec.is_nan() or dec.is_infinite() or dec < Decimal("0.00") or dec > maximum:
        raise ApplicationValidationError([_error("OUT_OF_RANGE", field, f"{FIELD_LABELS[field]} must be between 0.00 and {maximum}.")])
    return str(dec.quantize(Decimal("0.01")))


def _normalize_form60(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise ApplicationValidationError([_error("INVALID_TYPE", "form60_data", "Form 60 data must be a JSON object.")]) from None
    if not isinstance(value, dict):
        raise ApplicationValidationError([_error("INVALID_TYPE", "form60_data", "Form 60 data must be an object.")])
    allowed = {"father_or_spouse_name", "agricultural_income_inr", "other_income_inr", "declaration_reason", "declaration_date"}
    unknown = set(value) - allowed
    if unknown:
        raise ApplicationValidationError([_error("UNSUPPORTED_FIELD", "form60_data", "Unsupported Form 60 fields provided.")])
    cleaned = {}
    if value.get("father_or_spouse_name") is not None:
        cleaned["father_or_spouse_name"] = _clean(
            str(value["father_or_spouse_name"]),
            minimum=2,
            maximum=80,
            field="form60_data",
            pattern=_is_name,
            label="Father/Spouse name",
        )
    if value.get("declaration_reason") is not None:
        cleaned["declaration_reason"] = _clean(
            str(value["declaration_reason"]),
            minimum=3,
            maximum=200,
            field="form60_data",
            pattern=_is_address,
            label="Form 60 declaration reason",
        )
    if value.get("agricultural_income_inr") is not None and str(value["agricultural_income_inr"]).strip() != "":
        cleaned["agricultural_income_inr"] = _normalize_decimal_str(
            value["agricultural_income_inr"], field="form60_data"
        )
    if value.get("other_income_inr") is not None and str(value["other_income_inr"]).strip() != "":
        cleaned["other_income_inr"] = _normalize_decimal_str(
            value["other_income_inr"], field="form60_data"
        )
    if value.get("declaration_date") is not None and str(value["declaration_date"]).strip() != "":
        d_str = str(value["declaration_date"]).strip()[:10]
        try:
            parsed = date.fromisoformat(d_str)
        except ValueError:
            raise ApplicationValidationError([_error("INVALID_DATE", "form60_data", "Form 60 declaration_date must be YYYY-MM-DD.")]) from None
        if parsed > _now().date():
            raise ApplicationValidationError([_error("INVALID_DATE", "form60_data", "Form 60 declaration_date cannot be in the future.")])
        cleaned["declaration_date"] = parsed.isoformat()
    else:
        cleaned["declaration_date"] = _now().date().isoformat()
    return cleaned


def _storage_col_and_value(field, normalized):
    if field == "form60_data":
        return "form60_json", (json.dumps(normalized, ensure_ascii=True, sort_keys=True) if normalized is not None else None)
    if field in {"ovd_has_current_address", "consent_accepted"}:
        return field, (1 if normalized else 0)
    if field == "photograph_required":
        return field, (None if normalized is None else (1 if normalized else 0))
    return field, normalized


def _row_field_value(row, field):
    if field == "form60_data":
        raw = _row_get(row, "form60_json")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None
    if field in {"ovd_has_current_address", "consent_accepted", "mobile_verified"}:
        val = _row_get(row, field)
        if val is None:
            return True if field == "ovd_has_current_address" else False
        return bool(val)
    if field == "photograph_required":
        val = _row_get(row, field)
        return None if val is None else bool(val)
    if field == "selected_ovd_type":
        return _row_get(row, field) or "AADHAAR_DEMO"
    if field == "tax_declaration_type":
        return _row_get(row, field) or "PAN"
    if field == "initial_deposit_amount":
        return _row_get(row, field) or "0.00"
    return _row_get(row, field)


def normalize_field(field, value):
    """Validate and normalize one editable value. None clears the field."""
    if value is None:
        if field == "ovd_has_current_address":
            return True
        if field == "consent_accepted":
            return False
        if field == "selected_ovd_type":
            return "AADHAAR_DEMO"
        if field == "tax_declaration_type":
            return "PAN"
        if field == "initial_deposit_amount":
            return "0.00"
        return None
    if field == "account_type":
        if value not in ACCOUNT_TYPES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose Savings, Salary or Current.")])
        return value
    if field == "date_of_birth":
        return parse_date_of_birth(value)
    if field == "phone":
        phone = normalize_phone(value)
        if phone is None:
            raise ApplicationValidationError([_error("INVALID_FORMAT", field, "Enter a valid 10-digit Indian mobile number.")])
        return phone
    if field == "address_line":
        return _clean(value, minimum=5, maximum=120, field=field, pattern=_is_address, label="Address")
    if field in {"city", "state"}:
        return _clean(value, minimum=2, maximum=60, field=field, pattern=_is_name, label=FIELD_LABELS[field])
    if field == "postal_code":
        return _clean(value, minimum=6, maximum=6, field=field, pattern=lambda text: bool(re.fullmatch(r"[1-9]\d{5}", text)), label="PIN code")
    if field == "employment_category":
        if value not in EMPLOYMENT_CATEGORIES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a valid employment category.")])
        return value
    if field == "nominee_name":
        return _clean(value, minimum=2, maximum=80, field=field, pattern=_is_name, label="Nominee name")
    if field == "nominee_relationship":
        if value not in NOMINEE_RELATIONSHIPS:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a valid nominee relationship.")])
        return value
    if field == "selected_ovd_type":
        norm = str(value).strip().upper()
        if norm not in OVD_DOCUMENT_TYPES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a supported Officially Valid Document (OVD).")])
        return norm
    if field in {"ovd_has_current_address", "consent_accepted", "photograph_required"}:
        return _parse_bool(value, field=field)
    if field == "tax_declaration_type":
        norm = str(value).strip().upper()
        if norm not in TAX_DECLARATION_MODES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose PAN or FORM_60.")])
        return norm
    if field == "pan_reference":
        norm = _clean(value, minimum=10, maximum=10, field=field, label="PAN reference").upper()
        if not _PAN_PATTERN.fullmatch(norm):
            raise ApplicationValidationError([_error("INVALID_PAN_FORMAT", field, "PAN must match 5 uppercase letters, 4 digits, 1 uppercase letter.")])
        return norm
    if field == "form60_data":
        return _normalize_form60(value)
    if field == "supplementary_address_proof_type":
        norm = str(value).strip().upper()
        if norm not in SUPPLEMENTARY_ADDRESS_PROOF_TYPES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a supported supplementary address proof type.")])
        return norm
    if field == "employer_name":
        return _clean(value, minimum=2, maximum=100, field=field, pattern=_is_address, label="Employer name")
    if field == "employment_status":
        norm = str(value).strip().upper()
        if norm not in EMPLOYMENT_STATUS_CHOICES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a valid employment status.")])
        return norm
    if field == "employee_identifier":
        return _clean(value, minimum=2, maximum=40, field=field, pattern=lambda t: bool(re.fullmatch(r"[A-Za-z0-9\-_/]+", t)), label="Employee identifier")
    if field == "declared_monthly_income":
        return _normalize_decimal_str(value, field=field)
    if field == "business_name":
        return _clean(value, minimum=2, maximum=120, field=field, pattern=_is_address, label="Business name")
    if field == "business_type":
        norm = str(value).strip().upper()
        if norm not in BUSINESS_TYPES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a supported business type.")])
        return norm
    if field == "business_address":
        return _clean(value, minimum=5, maximum=180, field=field, pattern=_is_address, label="Business address")
    if field == "nature_of_business":
        return _clean(value, minimum=3, maximum=100, field=field, pattern=_is_address, label="Nature of business")
    if field == "business_registration_type":
        norm = str(value).strip().upper()
        if norm not in BUSINESS_REGISTRATION_TYPES:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a supported business registration type.")])
        return norm
    if field == "annual_turnover_band":
        norm = str(value).strip().upper()
        if norm not in TURNOVER_BANDS:
            raise ApplicationValidationError([_error("INVALID_CHOICE", field, "Choose a supported annual turnover band.")])
        return norm
    if field == "initial_deposit_amount":
        return _normalize_decimal_str(value, field=field)
    raise ApplicationValidationError([_error("UNSUPPORTED_FIELD", str(field)[:40], "That field cannot be changed.")])


def required_fields(account_type):
    fields = ["date_of_birth", "phone", "address_line", "city", "state", "postal_code"]
    if account_type and ACCOUNT_TYPES[account_type]["required_employment"]:
        fields.append("employment_category")
    return fields


def required_documents(account_type, row=None):
    if account_type not in ACCOUNT_TYPES:
        return []
    if row is None:
        return list(ACCOUNT_TYPES[account_type]["required_documents"])
    selected_ovd = _row_field_value(row, "selected_ovd_type")
    if selected_ovd not in OVD_OPTIONS:
        selected_ovd = "AADHAAR_DEMO"
    docs = [selected_ovd]
    tax_mode = _row_field_value(row, "tax_declaration_type")
    bank_policy = get_bank_policy()
    if tax_mode == "PAN":
        docs.append("PAN_DEMO")
    elif bank_policy.get("form60_document_required"):
        docs.append("FORM60_DEMO")
    ovd_has_address = _row_field_value(row, "ovd_has_current_address")
    if account_type == "CURRENT" or not ovd_has_address:
        docs.append("ADDRESS_PROOF_DEMO")
    photo_override = _row_field_value(row, "photograph_required")
    photo_mode = ("REQUIRED" if photo_override else "OPTIONAL") if photo_override is not None else bank_policy.get("photograph_mode", "OPTIONAL")
    if photo_mode == "REQUIRED":
        docs.append("PHOTOGRAPH_DEMO")
    if account_type == "SALARY" and bank_policy.get("salary_proof_doc_mode") == "REQUIRED":
        docs.append("EMPLOYMENT_PROOF_DEMO")
    if account_type == "CURRENT" and bank_policy.get("current_business_doc_mode") == "REQUIRED":
        docs.append("BUSINESS_REG_DEMO")
    return docs


def _document_path(storage_id, media_type):
    extension = _DOCUMENT_FORMATS.get(media_type, (None,))[0]
    if extension is None or not _STORAGE_ID_PATTERN.fullmatch(storage_id or ""):
        return None
    root = Path(DOCUMENT_ROOT).resolve()
    path = (root / f"{storage_id}{extension}").resolve()
    return path if path.parent == root else None


def _document_is_intact(doc_row):
    path = _document_path(doc_row["storage_id"], doc_row["media_type"])
    try:
        return (path is not None and path.is_file() and path.stat().st_size == doc_row["size_bytes"]
                and hashlib.sha256(path.read_bytes()).hexdigest() == doc_row["content_sha256"])
    except OSError:
        return False


def _assess_document(doc, row):
    unavailable = {"uploaded": False, "validation_status": "REJECTED", "verification_status": "NOT_VERIFIED", "eligible_for_demo": False,
                   "validation_code": "UNAVAILABLE", "validation_message": "The stored document is unavailable or its integrity check failed. Upload it again."}
    if doc["application_id"] != row["application_id"] or doc["customer_key"] != row["customer_key"]:
        return unavailable
    try:
        path = _document_path(doc["storage_id"], doc["media_type"])
        if path is None or path.stat().st_size != doc["size_bytes"] or doc["size_bytes"] > MAX_DOCUMENT_BYTES:
            return unavailable
        content = path.read_bytes()
        if len(content) != doc["size_bytes"] or hashlib.sha256(content).hexdigest() != doc["content_sha256"]:
            return unavailable
        bank_policy = get_bank_policy()
        result = validate_document(
            content,
            doc["media_type"],
            doc["document_type"],
            dict(row),
            max_address_age_days=int(bank_policy["address_proof_max_age_days"]),
        )
        result["uploaded"] = True
        if not result["eligible_for_demo"]:
            result["validation_code"] = "VERIFICATION_REQUIRED"
        return result
    except KYCContentError as exc:
        return {"uploaded": True, "validation_status": "REJECTED", "verification_status": "NOT_VERIFIED", "eligible_for_demo": False,
                "validation_code": exc.code, "validation_message": str(exc)}
    except OSError:
        return unavailable


def _onboarding_state_from_row(row):
    return {
        "selected_ovd_type": _row_field_value(row, "selected_ovd_type"),
        "ovd_has_current_address": _row_field_value(row, "ovd_has_current_address"),
        "tax_declaration_type": _row_field_value(row, "tax_declaration_type"),
        "pan_reference": _row_field_value(row, "pan_reference"),
        "form60_json": _row_get(row, "form60_json"),
        "supplementary_address_proof_type": _row_field_value(row, "supplementary_address_proof_type"),
        "mobile_verified": _row_field_value(row, "mobile_verified"),
        "mobile_verified_at": _row_get(row, "mobile_verified_at"),
        "mobile_verification_mode": _row_get(row, "mobile_verification_mode") or "UNVERIFIED",
        "photograph_required": _row_field_value(row, "photograph_required"),
        "employer_name": _row_get(row, "employer_name"),
        "employment_status": _row_get(row, "employment_status"),
        "employee_identifier": _row_get(row, "employee_identifier"),
        "declared_monthly_income": _row_get(row, "declared_monthly_income"),
        "business_name": _row_get(row, "business_name"),
        "business_type": _row_get(row, "business_type"),
        "business_address": _row_get(row, "business_address"),
        "nature_of_business": _row_get(row, "nature_of_business"),
        "business_registration_type": _row_get(row, "business_registration_type"),
        "annual_turnover_band": _row_get(row, "annual_turnover_band"),
        "initial_deposit_amount": _row_field_value(row, "initial_deposit_amount"),
        "initial_deposit_status": _row_get(row, "initial_deposit_status") or "NOT_REQUIRED",
        "consent_accepted": _row_field_value(row, "consent_accepted"),
    }


def _validate(row, documents, assessments=None):
    """Pure deterministic validation of one application row and its documents."""
    errors = []
    missing_fields = []
    account_type = row["account_type"]
    if account_type not in ACCOUNT_TYPES:
        errors.append(_error("ACCOUNT_TYPE_REQUIRED", "account_type", "Choose an account type."))
        missing_fields.append("account_type")
    for field in required_fields(account_type if account_type in ACCOUNT_TYPES else None):
        if not row[field]:
            missing_fields.append(field)
            errors.append(_error("FIELD_REQUIRED", field, f"{FIELD_LABELS[field]} is required."))
    if not row["full_name"]:
        errors.append(_error("FIELD_REQUIRED", "full_name", "Full name is missing from the demo profile."))
    # Re-run format validation on stored values as defence in depth.
    for field in EDITABLE_FIELDS:
        if field in {"account_type", "ovd_has_current_address", "consent_accepted", "photograph_required"}:
            continue
        val = _row_field_value(row, field)
        if not val:
            continue
        try:
            normalize_field(field, val)
        except ApplicationValidationError as exc:
            errors.extend(exc.errors)
    if account_type in ACCOUNT_TYPES:
        allowed = ACCOUNT_TYPES[account_type]["required_employment"]
        category = row["employment_category"]
        if allowed and category and category not in allowed:
            errors.append(_error("EMPLOYMENT_NOT_ELIGIBLE", "employment_category", ACCOUNT_TYPES[account_type]["employment_rule"] + " (synthetic demo rule)"))
    if bool(row["nominee_name"]) != bool(row["nominee_relationship"]):
        missing = "nominee_relationship" if row["nominee_name"] else "nominee_name"
        errors.append(_error("NOMINEE_INCOMPLETE", missing,
                             f"{FIELD_LABELS[missing]} is required when the other nominee field is supplied. Complete the pair or clear both optional nominee fields."))

    uploaded = {}
    doc_records = {}
    for doc in documents:
        doc_type = doc["document_type"]
        uploaded[doc_type] = doc
        assess = assessments[doc_type] if assessments is not None else _assess_document(doc, row)
        doc_records[doc_type] = {
            **dict(doc),
            "validation_status": "LOCALLY_VALIDATED" if assess.get("eligible_for_demo") else "REJECTED",
            "verification_status": assess.get("verification_status", "PENDING_EXTERNAL_VERIFICATION"),
            "metadata": {k: v for k, v in assess.items() if k in {"issue_date", "expiry_date"}},
        }

    missing_documents = []
    for document_type in required_documents(account_type, row):
        doc = uploaded.get(document_type)
        if doc is None:
            missing_documents.append(document_type)
            errors.append(_error("DOCUMENT_REQUIRED", document_type, f"{ALL_DOCUMENT_TYPES[document_type]} is required."))
        else:
            assessment = assessments[document_type] if assessments is not None else _assess_document(doc, row)
            if not assessment["eligible_for_demo"]:
                missing_documents.append(document_type)
                errors.append(_error("DOCUMENT_" + assessment["validation_code"], document_type,
                                     f"{ALL_DOCUMENT_TYPES[document_type]}: {assessment['validation_message']}"))

    requirements = build_onboarding_requirements(
        account_type=account_type,
        fields=dict(row),
        uploaded_docs=doc_records,
        onboarding_state=_onboarding_state_from_row(row),
        missing_basic_fields=missing_fields,
        field_errors=errors,
    )
    existing_err_fields = {(e["code"], e["field"]) for e in errors}
    for req in requirements["items"]:
        if not req["blocks_submission"]:
            continue
        rkey = req["requirement_key"]
        if rkey == "tax_declaration_form60" and ("FORM60_INCOMPLETE", "form60_data") not in existing_err_fields:
            missing_sub = ", ".join(req.get("missing_fields") or []) or "declaration fields"
            errors.append(_error("FORM60_INCOMPLETE", "form60_data", f"Complete Form 60 declaration ({missing_sub})."))
        elif rkey == "mobile_otp_verification" and ("MOBILE_OTP_REQUIRED", "phone") not in existing_err_fields:
            errors.append(_error("MOBILE_OTP_REQUIRED", "phone", "Verify mobile number with synthetic demo OTP before submission."))
        elif rkey == "salary_employer_details" and ("EMPLOYER_DETAILS_REQUIRED", "employer_name") not in existing_err_fields:
            errors.append(_error("EMPLOYER_DETAILS_REQUIRED", "employer_name", "Complete employer name and employment status for Salary Account."))
        elif rkey == "current_business_details" and ("BUSINESS_DETAILS_REQUIRED", "business_name") not in existing_err_fields:
            errors.append(_error("BUSINESS_DETAILS_REQUIRED", "business_name", "Complete business name, type, address, and nature of business for Current Account."))
        elif rkey == "initial_deposit_declaration" and ("INITIAL_DEPOSIT_BELOW_MINIMUM", "initial_deposit_amount") not in existing_err_fields:
            errors.append(_error("INITIAL_DEPOSIT_BELOW_MINIMUM", "initial_deposit_amount", f"Initial funding declaration must meet minimum INR {req.get('minimum_amount_inr', '0.00')}."))
        elif rkey == "applicant_consent" and ("CONSENT_REQUIRED", "consent_accepted") not in existing_err_fields:
            errors.append(_error("CONSENT_REQUIRED", "consent_accepted", "Accept the KYC consent & accuracy declaration."))

    requirements["readiness"] = summarize_onboarding_readiness(requirements, errors)
    completed = [
        field for field in required_fields(account_type if account_type in ACCOUNT_TYPES else None)
        if row[field] and field not in missing_fields
    ]
    return {
        "is_valid": not errors,
        "errors": errors,
        "missing_fields": missing_fields,
        "missing_documents": missing_documents,
        "completed_fields": completed,
        "requirements": requirements,
    }


def _progress(row, validation):
    has_type = row["account_type"] in ACCOUNT_TYPES
    details_complete = has_type and not [f for f in validation["missing_fields"] if f != "account_type"] and not any(
        item["field"] in EDITABLE_FIELDS for item in validation["errors"]
    )
    documents_complete = has_type and not validation["missing_documents"] and not any(
        item["code"].startswith("DOCUMENT_") for item in validation["errors"]
    )
    submitted = row["status"] == "SUBMITTED"
    review_complete = submitted or row["status"] == "PENDING_CONFIRMATION"
    steps = [
        {"key": "account_type", "label": "Account type", "complete": has_type},
        {"key": "details", "label": "Your details", "complete": details_complete},
        {"key": "documents", "label": "KYC documents", "complete": documents_complete},
        {"key": "review", "label": "Review and confirm", "complete": review_complete},
    ]
    if submitted:
        current = "submitted"
    else:
        current = next((step["key"] for step in steps if not step["complete"]), "review")
        if current == "review" and not validation["is_valid"]:
            current = "details" if not details_complete else "documents"
    readiness = validation["requirements"]["readiness"]
    return {"current_step": current, "steps": steps, "percent": readiness["percent"]}


def _documents_for(conn, row):
    return conn.execute(
        "SELECT * FROM account_application_documents WHERE application_id = ? AND customer_key = ? ORDER BY document_type",
        (row["application_id"], row["customer_key"]),
    ).fetchall()


def _detail(conn, row, *, include_personal):
    documents = _documents_for(conn, row)
    assessments = {doc["document_type"]: _assess_document(doc, row) for doc in documents}
    validation = _validate(row, documents, assessments)
    uploaded = {doc["document_type"]: doc for doc in documents}
    account_type = row["account_type"]
    required = required_documents(account_type, row)
    document_rows = []
    optional_document_rows = []
    for document_type, label in ALL_DOCUMENT_TYPES.items():
        doc = uploaded.get(document_type)
        is_required = document_type in required
        entry = {
            "document_type": document_type,
            "label": label,
            "required": is_required,
            "media_type": doc["media_type"] if doc else None,
            "size_bytes": doc["size_bytes"] if doc else None,
            "uploaded_at": doc["uploaded_at"] if doc else None,
            **(assessments[document_type] if doc else {
                "uploaded": False,
                "validation_status": "MISSING" if is_required else "OPTIONAL",
                "verification_status": "NOT_UPLOADED",
                "eligible_for_demo": False,
                "validation_message": "No document is saved for this application.",
            }),
        }
        if doc is not None or is_required or (document_type in DOCUMENT_TYPES and document_type not in {"PAN_DEMO"}):
            # Include in `documents` when uploaded, required, or core applicable slot;
            # exclude un-uploaded slots waived by OVD/Form60 choice or optional categories
            if doc is not None or is_required or (document_type in DOCUMENT_TYPES and document_type == "ADDRESS_PROOF_DEMO" and row["account_type"] is None):
                document_rows.append(entry)
            elif document_type in DOCUMENT_TYPES and not is_required and _row_field_value(row, "tax_declaration_type") == "PAN" and _row_field_value(row, "selected_ovd_type") == "AADHAAR_DEMO":
                document_rows.append(entry)
            else:
                optional_document_rows.append(entry)
        else:
            optional_document_rows.append(entry)
    result = {
        "application_ref": row["application_ref"],
        "status": row["status"],
        "status_note": STATUS_NOTES[row["status"]],
        "account_type": account_type,
        "account_type_label": ACCOUNT_TYPES[account_type]["label"] if account_type in ACCOUNT_TYPES else None,
        "documents": document_rows,
        "optional_documents": optional_document_rows,
        "requirements": validation["requirements"],
        "validation": {
            "is_valid": validation["is_valid"],
            "missing_fields": validation["missing_fields"],
            "missing_documents": validation["missing_documents"],
            "completed_fields": validation["completed_fields"],
            "errors": (
                validation["errors"] if include_personal
                else [{"code": item["code"], "field": item["field"]} for item in validation["errors"]]
            ),
        },
        "progress": _progress(row, validation),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "submitted_at": row["submitted_at"],
        "is_synthetic_demo": True,
        "synthetic_notice": SYNTHETIC_NOTICE,
        "detail_conflicts": _existing_field_conflicts(conn, row),
    }
    if include_personal:
        fields_dict = {field: _row_field_value(row, field) for field in _PERSONAL_FIELDS}
        fields_dict["form60_data"] = _row_field_value(row, "form60_data")
        result["fields"] = fields_dict
        result["review_digest"] = row["review_digest"]
    result.update(_fulfillment(conn, row))
    return result


def _fulfillment(conn, row):
    """Derive success and cancellation state from persisted records, never client claims."""
    approval = conn.execute(
        "SELECT approved_at FROM account_application_approvals WHERE application_id = ?",
        (row["application_id"],),
    ).fetchone()
    account = conn.execute(
        "SELECT a.account_id, a.customer_id, a.account_number, a.account_type, a.status, a.balance, a.opened_at, apr.account_ref "
        "FROM accounts a JOIN customers c ON c.customer_id = a.customer_id "
        "LEFT JOIN account_public_refs apr ON apr.account_id = a.account_id "
        "WHERE a.source_application_id = ? AND c.customer_key = ?",
        (row["application_id"], row["customer_key"]),
    ).fetchone()
    account_ref = None
    if account:
        account_ref = _row_get(account, "account_ref")
        if not account_ref:
            from services.banking_service import ensure_account_public_refs
            refs = ensure_account_public_refs(conn, int(account["customer_id"]))
            account_ref = refs.get(int(account["account_id"]))
    cancelled_at = _row_get(row, "cancelled_at")
    cancelled_from = _row_get(row, "cancelled_from_status")
    cancellation_reason = _row_get(row, "cancellation_reason")
    is_archived = bool(_row_get(row, "is_archived", 0))
    status = row["status"]
    if cancelled_at:
        status = "CANCELLED"
    elif status == "SUBMITTED" and approval:
        status = "PROVISIONED" if account else "APPROVED"

    can_cancel = status in {"DRAFT", "PENDING_CONFIRMATION", "SUBMITTED", "APPROVED"}
    cancellation_action = (
        "DISCARD_DRAFT"
        if status in {"DRAFT", "PENDING_CONFIRMATION"}
        else ("CANCEL_APPLICATION" if status in {"SUBMITTED", "APPROVED"} else None)
    )
    approval_status = (
        "CANCELLED_AFTER_APPROVAL"
        if (cancelled_at and approval)
        else ("APPROVED" if approval else "PENDING_APPROVAL" if status == "SUBMITTED" else "NOT_REQUESTED")
    )
    return {
        "submission_status": row["status"],
        "status": status,
        "status_note": STATUS_NOTES[status],
        "approval_status": approval_status,
        "approved_at": approval["approved_at"] if approval else None,
        "is_cancelled": bool(cancelled_at),
        "cancelled_at": cancelled_at,
        "cancelled_from_status": cancelled_from,
        "cancellation_reason": cancellation_reason,
        "is_archived": is_archived,
        "archived_at": _row_get(row, "archived_at"),
        "can_cancel": can_cancel,
        "cancellation_action": cancellation_action,
        "cancellation_guidance": (
            "Provisioned accounts cannot be cancelled through application cancellation. Use the authorized account-closure workflow in Account Management."
            if status == "PROVISIONED"
            else None
        ),
        "account": {
            "account_number": "••••" + account["account_number"][-4:],
            "account_type": account["account_type"],
            "status": account["status"],
            "balance": account["balance"],
            "opened_at": account["opened_at"],
            "source_application_ref": row["application_ref"],
            "account_ref": account_ref,
        } if account and status == "PROVISIONED" else None,
    }


def _review_digest(row, documents):
    payload = {
        "ref": row["application_ref"],
        "account_type": row["account_type"],
        "fields": {field: _row_field_value(row, field) for field in _PERSONAL_FIELDS},
        "form60_data": _row_field_value(row, "form60_data"),
        "documents": sorted((doc["document_type"], doc["content_sha256"]) for doc in documents),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _invalidate_review(conn, row, owner, reason):
    """An edit after review returns the application to DRAFT."""
    if row["status"] == "PENDING_CONFIRMATION":
        conn.execute(
            "UPDATE account_applications SET status = 'DRAFT', review_digest = NULL, "
            "review_prepared_at = NULL WHERE application_id = ?",
            (row["application_id"],),
        )
        _event(conn, row, owner, "REVIEW_INVALIDATED", reason)


# ---------------------------------------------------------------------------
# Public static information
# ---------------------------------------------------------------------------

def list_account_options():
    """Synthetic account options and layered configurable onboarding policy rules."""
    catalog = get_policy_catalog()
    return {
        "account_types": [
            {
                "account_type": key,
                "label": rule["label"],
                "description": rule["description"],
                "required_documents": [
                    {"document_type": doc, "label": ALL_DOCUMENT_TYPES[doc]} for doc in rule["required_documents"]
                ],
                "employment_rule": rule["employment_rule"],
                "product_policy": catalog["product_policies"].get(key, {}),
            }
            for key, rule in ACCOUNT_TYPES.items()
        ],
        "policy_version": catalog["policy_version"],
        "regulatory_baseline": catalog["regulatory_baseline"],
        "product_policies": catalog["product_policies"],
        "bank_demo_policy": catalog["bank_demo_policy"],
        "ovd_options": list(OVD_OPTIONS.values()),
        "tax_declaration_modes": list(TAX_DECLARATION_MODES.values()),
        "supplementary_address_proof_types": list(SUPPLEMENTARY_ADDRESS_PROOF_TYPES),
        "minimum_age_years": MINIMUM_AGE_YEARS,
        "accepted_document_formats": ["PDF", "PNG", "JPEG"],
        "maximum_document_megabytes": MAX_DOCUMENT_BYTES // (1024 * 1024),
        "is_synthetic_demo": True,
        "synthetic_notice": SYNTHETIC_NOTICE,
    }


def get_required_documents(account_type=None):
    if account_type is not None and account_type not in ACCOUNT_TYPES:
        raise ApplicationValidationError([_error("INVALID_CHOICE", "account_type", "Choose Savings, Salary or Current.")])
    if account_type is None:
        return list_account_options()
    return {
        "account_type": account_type,
        "required_documents": [
            {"document_type": doc, "label": ALL_DOCUMENT_TYPES[doc]}
            for doc in required_documents(account_type)
        ],
        "policy_catalog": get_policy_catalog(),
        "accepted_document_formats": ["PDF", "PNG", "JPEG"],
        "maximum_document_megabytes": MAX_DOCUMENT_BYTES // (1024 * 1024),
        "is_synthetic_demo": True,
        "synthetic_notice": SYNTHETIC_NOTICE,
    }


# ---------------------------------------------------------------------------
# Application lifecycle
# ---------------------------------------------------------------------------

def has_active_application(principal):
    owner, _profile = _owner(principal)
    conn = _readonly_connection()
    try:
        return conn.execute(
            "SELECT 1 FROM account_applications WHERE customer_key = ? "
            "AND status IN ('DRAFT', 'PENDING_CONFIRMATION') AND cancelled_at IS NULL",
            (owner,),
        ).fetchone() is not None
    finally:
        conn.close()


def _apply_changes(conn, row, owner, changes):
    """Write already-normalized changes; returns True if anything changed."""
    actual = {}
    for key, value in changes.items():
        col, stored_val = _storage_col_and_value(key, value)
        if _row_get(row, col) != stored_val:
            actual[col] = stored_val
    if not actual:
        return False
    assignments = ", ".join(f"{key} = ?" for key in actual)  # keys are allowlisted
    conn.execute(
        f"UPDATE account_applications SET {assignments}, updated_at = ? WHERE application_id = ?",
        (*actual.values(), _ts(), row["application_id"]),
    )
    return True


def _reuse_customer_details(conn, row, owner, profile):
    """Fill missing fields from consistent prior owner-submitted applications.

    Conflicting values are left missing for customer clarification. Existing
    draft/profile values and optional nominee choices are never overwritten.
    """
    previous = conn.execute(
        "SELECT * FROM account_applications WHERE customer_key = ? AND status = 'SUBMITTED' AND application_id != ?",
        (owner, row["application_id"]),
    ).fetchall()
    changes = {}
    for field in ("date_of_birth", "phone", "address_line", "city", "state", "postal_code", "employment_category"):
        if field == "employment_category" and row["account_type"] is None:
            continue
        if row[field]:
            continue
        values = set()
        for old in previous:
            if old[field]:
                try:
                    values.add(normalize_field(field, old[field]))
                except ApplicationValidationError:
                    continue
        if len(values) == 1:
            value = values.pop()
            rule = ACCOUNT_TYPES.get(row["account_type"], {}).get("required_employment")
            if field != "employment_category" or not rule or value in rule:
                changes[field] = value
    if changes:
        _apply_changes(conn, row, owner, changes)
        _event(conn, row, owner, "DETAILS_REUSED", "Consistent existing customer application fields reused; customer review remains required.", profile)
    return _find(conn, owner, row["application_ref"])


def _existing_field_conflicts(conn, row):
    previous = conn.execute(
        "SELECT * FROM account_applications WHERE customer_key = ? AND status = 'SUBMITTED' AND application_id != ?",
        (row["customer_key"], row["application_id"]),
    ).fetchall()
    return [field for field in required_fields(row["account_type"]) if not row[field]
            and len({old[field].casefold().strip() for old in previous if isinstance(old[field], str) and old[field]}) > 1]


def reuse_customer_documents(principal, application_ref, *, include_personal=True):
    """Associate valid owner documents with missing slots using independent copies.

    The original owner/application links remain intact. Removing a copy cannot
    remove another application's document. Existing slots are never overwritten.
    """
    owner, profile = _owner(principal)
    created_paths = []
    try:
        with _transaction() as conn:
            row = _find(conn, owner, application_ref)
            if _row_get(row, "cancelled_at"):
                raise ApplicationConflict("A cancelled application cannot be modified.")
            if row["status"] not in ACTIVE_STATUSES:
                raise ApplicationConflict("Only an active draft can reuse documents.")
            existing = {doc["document_type"] for doc in _documents_for(conn, row)}
            reused = []
            for category in required_documents(row["account_type"], row):
                if category in existing:
                    continue
                candidates = conn.execute(
                    "SELECT d.* FROM account_application_documents d JOIN account_applications a "
                    "ON a.application_id = d.application_id WHERE d.customer_key = ? AND a.customer_key = ? "
                    "AND d.application_id != ? AND a.cancelled_at IS NULL AND d.document_type = ? ORDER BY d.uploaded_at DESC, d.document_id DESC",
                    (owner, owner, row["application_id"], category),
                ).fetchall()
                for source in candidates:
                    if not _document_is_intact(source):
                        continue
                    try:
                        content = _document_path(source["storage_id"], source["media_type"]).read_bytes()
                        assessment = validate_document(content, source["media_type"], category, dict(row))
                    except (OSError, KYCContentError):
                        continue
                    if not assessment["eligible_for_demo"]:
                        continue
                    storage_id = uuid4().hex
                    path = _document_path(storage_id, source["media_type"])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as handle:
                        created_paths.append(path)
                        handle.write(content)
                    conn.execute(
                        "INSERT INTO account_application_documents (application_id, customer_key, document_type, storage_id, "
                        "media_type, size_bytes, content_sha256, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (row["application_id"], owner, category, storage_id, source["media_type"], len(content),
                         hashlib.sha256(content).hexdigest(), _ts()),
                    )
                    reused.append(category)
                    _event(conn, row, owner, "DOCUMENT_REUSED", f"{category} reused from an existing owner document; not identity verification.", profile)
                    break
            if reused:
                _invalidate_review(conn, row, owner, "Existing owner documents associated after review.")
                conn.execute("UPDATE account_applications SET updated_at = ? WHERE application_id = ?", (_ts(), row["application_id"]))
            detail = _detail(conn, _find(conn, owner, application_ref), include_personal=include_personal)
            detail["reused_documents"] = reused
        return detail
    except Exception:
        for path in created_paths:
            path.unlink(missing_ok=True)
        raise


def start_application(principal, account_type=None, *, include_personal=True):
    """Resume the customer's unfinished application or start a new draft."""
    owner, profile = _owner(principal)
    if account_type is not None:
        account_type = normalize_field("account_type", account_type)
    for _attempt in range(2):
        try:
            with _transaction() as conn:
                row = conn.execute(
                    "SELECT * FROM account_applications WHERE customer_key = ? "
                    "AND status IN ('DRAFT', 'PENDING_CONFIRMATION') AND cancelled_at IS NULL",
                    (owner,),
                ).fetchone()
                resumed = row is not None
                if row is None:
                    now = _ts()
                    ref = "VSA-" + uuid4().hex[:16].upper()
                    conn.execute(
                        "INSERT INTO account_applications (application_ref, customer_key, account_type, status, "
                        "full_name, phone, email, created_at, updated_at) VALUES (?, ?, ?, 'DRAFT', ?, ?, ?, ?, ?)",
                        (
                            ref, owner, account_type, profile["name"],
                            normalize_phone(profile.get("phone") or ""), profile.get("email"), now, now,
                        ),
                    )
                    row = conn.execute("SELECT * FROM account_applications WHERE application_ref = ?", (ref,)).fetchone()
                    _event(
                        conn,
                        row,
                        owner,
                        "CREATED",
                        "Draft application started.",
                        profile,
                        idempotency_key=f"CREATED:{row['application_id']}",
                    )
                    row = _reuse_customer_details(conn, row, owner, profile)
                detail = _detail(conn, row, include_personal=include_personal)
            if not resumed and detail.get("account_type"):
                detail = reuse_customer_documents(principal, detail["application_ref"], include_personal=include_personal)
            detail["resumed"] = resumed
            return detail
        except sqlite3.IntegrityError as exc:
            # Retry only an application identity collision. Reuse/audit failures
            # must propagate instead of being disguised as a resumed draft.
            if not any(message in str(exc) for message in (
                "UNIQUE constraint failed: account_applications.customer_key",
                "UNIQUE constraint failed: account_applications.application_ref",
            )):
                raise
            continue
    raise ApplicationConflict("An application is already in progress.")


def get_application(principal, application_ref=None, *, include_personal=True):
    owner, _profile = _owner(principal)
    conn = _readonly_connection()
    try:
        return _detail(conn, _find(conn, owner, application_ref), include_personal=include_personal)
    finally:
        conn.close()


def get_current_application(principal, *, include_personal=True):
    owner, _profile = _owner(principal)
    conn = _readonly_connection()
    try:
        return _detail(conn, _find(conn, owner, None, for_status="active"), include_personal=include_personal)
    finally:
        conn.close()


def list_applications(principal, limit=10, *, include_archived=False):
    owner, _profile = _owner(principal)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ApplicationError("Invalid application limit.")
    conn = _readonly_connection()
    try:
        where_clause = "customer_key = ?" if include_archived else "customer_key = ? AND is_archived = 0"
        rows = conn.execute(
            f"SELECT * FROM account_applications WHERE {where_clause} "
            "ORDER BY created_at DESC, application_id DESC LIMIT ?",
            (owner, limit),
        ).fetchall()
        items = []
        for row in rows:
            detail = _detail(conn, row, include_personal=False)
            items.append({
                key: detail[key] for key in (
                    "application_ref", "status", "status_note", "account_type",
                    "account_type_label", "created_at", "updated_at", "submitted_at",
                    "is_synthetic_demo",
                    "approval_status", "approved_at", "account",
                    "is_cancelled", "cancelled_at", "cancelled_from_status",
                    "cancellation_reason", "is_archived", "archived_at",
                    "can_cancel", "cancellation_action", "cancellation_guidance",
                )
            } | {"progress": detail["progress"], "validation": detail["validation"]})
        return items
    finally:
        conn.close()


def get_application_requirements(principal, application_ref):
    detail = get_application(principal, application_ref, include_personal=False)
    return {
        "application_ref": detail["application_ref"],
        "status": detail["status"],
        "account_type": detail["account_type"],
        **detail["requirements"],
    }


def update_application(principal, application_ref, changes, *, include_personal=True):
    """Validate and save editable fields. Server-side validation is authoritative."""
    owner, profile = _owner(principal)
    if not isinstance(changes, dict) or not changes:
        raise ApplicationValidationError([_error("NO_CHANGES", "-", "No changes were provided.")])
    unknown = sorted(str(key)[:40] for key in set(changes) - set(EDITABLE_FIELDS))
    if unknown:
        raise ApplicationValidationError([_error("UNSUPPORTED_FIELD", name, "That field cannot be changed.") for name in unknown])
    normalized = {}
    errors = []
    for field, value in changes.items():
        try:
            normalized[field] = normalize_field(field, value)
        except ApplicationValidationError as exc:
            errors.extend(exc.errors)
    if errors:
        raise ApplicationValidationError(errors)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("A cancelled application cannot be changed.")
        newly_typed = row["account_type"] is None and normalized.get("account_type") is not None
        if row["status"] == "SUBMITTED":
            raise ApplicationConflict("A submitted application cannot be changed.")
        merged = dict(row)
        merged.update(normalized)
        # Cross-field rule evaluated before anything is written.
        type_rule = ACCOUNT_TYPES.get(merged["account_type"])
        if type_rule and type_rule["required_employment"] and merged["employment_category"] and (
            merged["employment_category"] not in type_rule["required_employment"]
        ) and ("employment_category" in normalized or "account_type" in normalized):
            raise ApplicationValidationError([_error(
                "EMPLOYMENT_NOT_ELIGIBLE", "employment_category",
                type_rule["employment_rule"] + " (synthetic demo rule)",
            )])
        # Changing the mobile phone resets prior synthetic OTP verification.
        phone_changed = "phone" in normalized and normalized["phone"] != row["phone"]
        if phone_changed:
            conn.execute(
                "UPDATE account_applications SET mobile_verified = 0, mobile_verified_at = NULL, "
                "mobile_verification_mode = 'UNVERIFIED' WHERE application_id = ?",
                (row["application_id"],),
            )
            conn.execute(
                "UPDATE account_application_mobile_otps SET invalidated_at = ? "
                "WHERE application_id = ? AND invalidated_at IS NULL AND verified_at IS NULL",
                (_ts(), row["application_id"]),
            )
        if "consent_accepted" in normalized and normalized["consent_accepted"]:
            conn.execute(
                "UPDATE account_applications SET consent_accepted_at = ? WHERE application_id = ?",
                (_ts(), row["application_id"]),
            )
        if "initial_deposit_amount" in normalized:
            dep_dec = Decimal(normalized["initial_deposit_amount"])
            dep_status = "DECLARED_NOT_SETTLED" if dep_dec > Decimal("0.00") else "NOT_REQUIRED"
            conn.execute(
                "UPDATE account_applications SET initial_deposit_status = ? WHERE application_id = ?",
                (dep_status, row["application_id"]),
            )
        # A partially entered nominee may be saved as a draft; submission
        # validation (not saving) enforces that both nominee fields exist.
        changed = _apply_changes(conn, row, owner, normalized)
        if changed or phone_changed:
            _invalidate_review(conn, row, owner, "Application edited after review.")
            fresh = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
            _event(conn, fresh, owner, "UPDATED", "Application details saved.", profile)
        row = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
        if newly_typed:
            row = _reuse_customer_details(conn, row, owner, profile)
        detail = _detail(conn, row, include_personal=include_personal)
    if newly_typed:
        return reuse_customer_documents(principal, application_ref, include_personal=include_personal)
    return detail


def validate_application(principal, application_ref=None, *, include_personal=True):
    owner, _profile = _owner(principal)
    conn = _readonly_connection()
    try:
        row = _find(conn, owner, application_ref)
        return _detail(conn, row, include_personal=include_personal)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# KYC demo documents
# ---------------------------------------------------------------------------

def _validate_document_bytes(content, declared_media_type):
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise DocumentRejected("The uploaded file is empty.", reason_code="EMPTY_FILE")
    if len(content) > MAX_DOCUMENT_BYTES:
        raise DocumentRejected(f"The file exceeds the {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB demo limit.", reason_code="FILE_TOO_LARGE")
    content = bytes(content)
    sniffed = next((media for media, (_ext, check) in _DOCUMENT_FORMATS.items() if check(content)), None)
    if sniffed is None:
        raise DocumentRejected("Only PDF, PNG or JPEG demo documents are accepted.", reason_code="UNSUPPORTED_FILE_SIGNATURE")
    declared = (declared_media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    if declared == "image/jpg":
        declared = "image/jpeg"
    if declared not in {sniffed, "application/octet-stream", ""}:
        raise DocumentRejected("The file type does not match its content.", reason_code="MIME_SIGNATURE_MISMATCH")
    return content, sniffed


def store_document(principal, application_ref, document_type, content, declared_media_type=None):
    """Store one demo document under a generated identifier.

    The client filename is deliberately not a parameter: it is never used for
    storage, logging or display.
    """
    owner, profile = _owner(principal)
    if document_type not in ALL_DOCUMENT_TYPES:
        raise ApplicationValidationError([_error("INVALID_CHOICE", "document_type", "Unknown document type.")])
    content, media_type = _validate_document_bytes(content, declared_media_type)
    extension = _DOCUMENT_FORMATS[media_type][0]
    storage_id = uuid4().hex
    root = Path(DOCUMENT_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    path = root.resolve() / f"{storage_id}{extension}"
    old_path = None
    try:
        with path.open("xb") as handle:
            handle.write(content)
        with _transaction() as conn:
            row = _find(conn, owner, application_ref)
            if _row_get(row, "cancelled_at"):
                raise ApplicationConflict("A cancelled application cannot be modified.")
            if row["status"] == "SUBMITTED":
                raise ApplicationConflict("A submitted application cannot be changed.")
            if row["account_type"] not in ACCOUNT_TYPES:
                raise ApplicationConflict("Choose an account type before uploading documents.")
            try:
                assessment = validate_document(
                    content,
                    media_type,
                    document_type,
                    dict(row),
                    max_address_age_days=int(get_bank_policy()["address_proof_max_age_days"]),
                )
            except KYCContentError as exc:
                raise DocumentRejected(str(exc), reason_code=exc.reason_code, pdf_structure=exc.pdf_structure) from None
            existing = conn.execute(
                "SELECT * FROM account_application_documents WHERE application_id = ? AND document_type = ?",
                (row["application_id"], document_type),
            ).fetchone()
            if existing is not None and existing["customer_key"] != owner:
                raise ApplicationConflict("The stored document association is inconsistent.")
            if (existing is not None
                    and existing["content_sha256"] == hashlib.sha256(content).hexdigest()
                    and _document_is_intact(existing)):
                # A retry of the same upload must not replace the document or
                # invalidate a review of identical content.
                path.unlink(missing_ok=True)
                return _detail(conn, row, include_personal=True)
            if existing is not None:
                old_path = _document_path(existing["storage_id"], existing["media_type"])
                conn.execute("DELETE FROM account_application_documents WHERE document_id = ?", (existing["document_id"],))
            doc_meta = {k: v for k, v in assessment.items() if k in {"issue_date", "expiry_date"} and v}
            conn.execute(
                "INSERT INTO account_application_documents (application_id, customer_key, document_type, "
                "storage_id, media_type, size_bytes, content_sha256, uploaded_at, validation_status, verification_status, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["application_id"], owner, document_type, storage_id, media_type,
                    len(content), hashlib.sha256(content).hexdigest(), _ts(),
                    "LOCALLY_VALIDATED" if assessment.get("eligible_for_demo") else "FORMAT_VALIDATED",
                    assessment.get("verification_status", "PENDING_EXTERNAL_VERIFICATION"),
                    json.dumps(doc_meta, ensure_ascii=True) if doc_meta else None,
                ),
            )
            _invalidate_review(conn, row, owner, "Documents changed after review.")
            conn.execute("UPDATE account_applications SET updated_at = ? WHERE application_id = ?", (_ts(), row["application_id"]))
            fresh = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
            _event(conn, fresh, owner, "DOCUMENT_UPLOADED", f"{ALL_DOCUMENT_TYPES[document_type]} uploaded.", profile)
            detail = _detail(conn, fresh, include_personal=True)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if old_path is not None and old_path != path:
        try:
            old_path.unlink(missing_ok=True)
        except OSError:
            pass
    return detail


def delete_document(principal, application_ref, document_type):
    owner, profile = _owner(principal)
    if document_type not in ALL_DOCUMENT_TYPES:
        raise ApplicationNotFound("Document not found.")
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("A cancelled application cannot be modified.")
        if row["status"] == "SUBMITTED":
            raise ApplicationConflict("A submitted application cannot be changed.")
        existing = conn.execute(
            "SELECT * FROM account_application_documents WHERE application_id = ? AND document_type = ? AND customer_key = ?",
            (row["application_id"], document_type, owner),
        ).fetchone()
        if existing is None:
            raise ApplicationNotFound("Document not found.")
        stored_path = _document_path(existing["storage_id"], existing["media_type"])
        conn.execute("DELETE FROM account_application_documents WHERE document_id = ?", (existing["document_id"],))
        _invalidate_review(conn, row, owner, "Documents changed after review.")
        conn.execute("UPDATE account_applications SET updated_at = ? WHERE application_id = ?", (_ts(), row["application_id"]))
        fresh = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
        _event(conn, fresh, owner, "DOCUMENT_REMOVED", f"{ALL_DOCUMENT_TYPES[document_type]} removed.", profile)
        detail = _detail(conn, fresh, include_personal=True)
    if stored_path is not None:
        try:
            stored_path.unlink(missing_ok=True)
        except OSError:
            pass
    return detail


def get_document_status(principal, application_ref=None):
    """Document checklist only; never document contents or storage identifiers."""
    detail = get_application(principal, application_ref, include_personal=False)
    return {
        "application_ref": detail["application_ref"],
        "status": detail["status"],
        "account_type": detail["account_type"],
        "documents": detail["documents"],
        "missing_documents": detail["validation"]["missing_documents"],
        "requirements": detail["requirements"],
        "is_synthetic_demo": True,
        "synthetic_notice": SYNTHETIC_NOTICE,
    }


def open_document(principal, application_ref, document_type):
    """Owner-only document read for the customer's own download."""
    owner, _profile = _owner(principal)
    if document_type not in ALL_DOCUMENT_TYPES:
        raise ApplicationNotFound("Document not found.")
    conn = _readonly_connection()
    try:
        row = _find(conn, owner, application_ref)
        doc = conn.execute(
            "SELECT * FROM account_application_documents WHERE application_id = ? AND document_type = ? "
            "AND customer_key = ?",
            (row["application_id"], document_type, owner),
        ).fetchone()
    finally:
        conn.close()
    if doc is None or not _document_is_intact(doc):
        raise ApplicationNotFound("Document not found.")
    path = _document_path(doc["storage_id"], doc["media_type"])
    return path.read_bytes(), doc["media_type"]


# ---------------------------------------------------------------------------
# Review, confirmation and submission
# ---------------------------------------------------------------------------

def prepare_submission(principal, application_ref=None, *, include_personal=True):
    """Validate and move to PENDING_CONFIRMATION. This never submits."""
    owner, profile = _owner(principal)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("A cancelled application cannot be reviewed or submitted.")
        if row["status"] == "SUBMITTED":
            raise ApplicationConflict("This application has already been submitted.")
        documents = _documents_for(conn, row)
        validation = _validate(row, documents)
        if not validation["is_valid"]:
            _invalidate_review(conn, row, owner, "Application is no longer complete.")
            row = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
            return {
                "ready": False,
                "status": row["status"],
                "review_digest": None,
                "application": _detail(conn, row, include_personal=include_personal),
            }
        digest = _review_digest(row, documents)
        was_draft = row["status"] == "DRAFT"
        conn.execute(
            "UPDATE account_applications SET status = 'PENDING_CONFIRMATION', review_digest = ?, "
            "review_prepared_at = ?, updated_at = ? WHERE application_id = ?",
            (digest, _ts(), _ts(), row["application_id"]),
        )
        row = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
        if was_draft:
            _event(
                conn,
                row,
                owner,
                "REVIEW_PREPARED",
                "Application review prepared; confirmation required.",
                profile,
                application_status="PENDING_CONFIRMATION",
            )
        return {
            "ready": True,
            "status": "PENDING_CONFIRMATION",
            "review_digest": digest,
            "application": _detail(conn, row, include_personal=include_personal),
        }


def return_to_draft(principal, application_ref):
    owner, profile = _owner(principal)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("A cancelled application cannot be returned to draft.")
        if row["status"] == "SUBMITTED":
            raise ApplicationConflict("A submitted application cannot be changed.")
        if row["status"] == "PENDING_CONFIRMATION":
            _invalidate_review(conn, row, owner, "Customer returned the application to draft.")
        row = conn.execute("SELECT * FROM account_applications WHERE application_id = ?", (row["application_id"],)).fetchone()
        return _detail(conn, row, include_personal=True)


def submit_application(
    principal, application_ref, *, confirmed, confirmation_method, review_digest,
):
    """Submit after explicit, authenticated button confirmation. Idempotent."""
    if confirmed is not True or confirmation_method != "button":
        raise ApplicationConflict("Explicit button confirmation is required to submit.")
    return _submit_reviewed_application(principal, application_ref, review_digest, "button")


def submit_application_from_conversation(principal, application_ref, *, user_text, input_mode, review_digest):
    """Submission is restricted to the existing Review & Submit page."""
    raise ApplicationConflict("Review and submit the application on the Review & Submit page.")


def _submit_reviewed_application(principal, application_ref, review_digest, confirmation_method):
    owner, profile = _owner(principal)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("This application was cancelled and cannot be submitted.")
        if row["status"] == "SUBMITTED":
            return {
                "application_ref": row["application_ref"],
                **_fulfillment(conn, row),
                "submitted_at": row["submitted_at"],
                "already_submitted": True,
                "is_synthetic_demo": True,
            }
        if row["status"] != "PENDING_CONFIRMATION" or not row["review_digest"]:
            raise ApplicationConflict("Review the application before confirming submission.")
        if not isinstance(review_digest, str) or not hmac.compare_digest(row["review_digest"], review_digest):
            raise ApplicationConflict("The application changed after review. Review it again.")
        documents = _documents_for(conn, row)
        validation = _validate(row, documents)
        if not validation["is_valid"] or not hmac.compare_digest(row["review_digest"], _review_digest(row, documents)):
            _invalidate_review(conn, row, owner, "Application is no longer complete.")
            raise ApplicationConflict("The application changed after review. Review it again.")
        now = _ts()
        cursor = conn.execute(
            "UPDATE account_applications SET status = 'SUBMITTED', submitted_at = ?, updated_at = ?, "
            "review_digest = NULL WHERE application_id = ? AND status = 'PENDING_CONFIRMATION' AND cancelled_at IS NULL",
            (now, now, row["application_id"]),
        )
        if cursor.rowcount != 1:
            raise ApplicationConflict("The application could not be submitted.")
        _event(
            conn,
            row,
            owner,
            "SUBMITTED",
            f"Application submitted after explicit {confirmation_method} confirmation.",
            profile,
            application_status="SUBMITTED",
            idempotency_key=f"SUBMITTED:{row['application_id']}",
        )
        return {
            "application_ref": row["application_ref"],
            "status": "SUBMITTED",
            "submitted_at": now,
            "already_submitted": False,
            "status_note": STATUS_NOTES["SUBMITTED"],
            "is_synthetic_demo": True,
        }


def _format_timeline_events(rows, app_row, fulfillment):
    events = []
    for ev in rows:
        ev_type = ev["event_type"]
        events.append({
            "event_id": ev["event_id"],
            "event_type": ev_type,
            "label": EVENT_LABELS.get(ev_type, ev_type.replace("_", " ").title()),
            "summary": _sanitize_event_summary(ev["summary"]),
            "occurred_at": ev["occurred_at"],
            "event_status": _row_get(ev, "event_status") or "COMPLETED",
            "actor_type": _row_get(ev, "actor_type") or "CUSTOMER",
            "application_status": _row_get(ev, "application_status") or ev_type,
        })
    if not events and app_row is not None:
        events.append({
            "event_id": 0,
            "event_type": "CREATED",
            "label": EVENT_LABELS["CREATED"],
            "summary": "Application record created.",
            "occurred_at": app_row["created_at"],
            "event_status": "COMPLETED",
            "actor_type": "SYSTEM",
            "application_status": "DRAFT",
        })
    return events


def get_application_timeline(principal, application_ref):
    """Owner-scoped chronological audit timeline without PII or secrets."""
    owner, _profile = _owner(principal)
    conn = _readonly_connection()
    try:
        row = _find(conn, owner, application_ref)
        fulfillment = _fulfillment(conn, row)
        raw_events = conn.execute(
            "SELECT * FROM account_application_events "
            "WHERE application_id = ? AND customer_key = ? "
            "ORDER BY occurred_at ASC, event_id ASC",
            (row["application_id"], owner),
        ).fetchall()
    finally:
        conn.close()
    events = _format_timeline_events(raw_events, row, fulfillment)
    acct_type = row["account_type"]
    return {
        "found": True,
        "application_ref": row["application_ref"],
        "account_type": acct_type,
        "account_type_label": ACCOUNT_TYPES[acct_type]["label"] if acct_type in ACCOUNT_TYPES else None,
        "status": fulfillment["status"],
        "submission_status": fulfillment["submission_status"],
        "approval_status": fulfillment["approval_status"],
        "is_cancelled": fulfillment["is_cancelled"],
        "cancelled_at": fulfillment["cancelled_at"],
        "cancelled_from_status": fulfillment["cancelled_from_status"],
        "cancellation_reason": fulfillment["cancellation_reason"],
        "is_archived": fulfillment["is_archived"],
        "events": events,
        "event_count": len(events),
        "has_events": bool(events),
        "is_synthetic_demo": True,
        "synthetic_notice": SYNTHETIC_NOTICE,
    }


def get_application_status(principal, application_ref=None, account_type=None):
    """Owner-scoped status lookup for the tracker and the assistant."""
    owner, _profile = _owner(principal)
    if account_type is not None and account_type not in ACCOUNT_TYPES:
        raise ApplicationValidationError([_error("INVALID_CHOICE", "account_type", "Choose Savings, Salary or Current.")])
    conn = _readonly_connection()
    try:
        if application_ref is not None or account_type is None:
            try:
                row = _find(conn, owner, application_ref)
            except ApplicationNotFound:
                return {"found": False, "is_synthetic_demo": True, "synthetic_notice": SYNTHETIC_NOTICE}
        else:
            row = conn.execute(
                "SELECT * FROM account_applications WHERE customer_key = ? AND account_type = ? "
                "ORDER BY created_at DESC, application_id DESC LIMIT 1",
                (owner, account_type),
            ).fetchone()
            if row is None:
                return {"found": False, "is_synthetic_demo": True, "synthetic_notice": SYNTHETIC_NOTICE}
        detail = _detail(conn, row, include_personal=False)
        events = conn.execute(
            "SELECT * FROM account_application_events "
            "WHERE application_id = ? AND customer_key = ? ORDER BY occurred_at ASC, event_id ASC",
            (row["application_id"], owner),
        ).fetchall()
    finally:
        conn.close()
    return {
        "found": True,
        "application_ref": detail["application_ref"],
        "status": detail["status"],
        "status_note": detail["status_note"],
        "account_type": detail["account_type"],
        "account_type_label": detail["account_type_label"],
        "progress": detail["progress"],
        "created_at": detail["created_at"],
        "submitted_at": detail["submitted_at"],
        "updated_at": detail["updated_at"],
        "events": _format_timeline_events(events, row, detail),
        "submission_status": detail["submission_status"],
        "approval_status": detail["approval_status"],
        "approved_at": detail["approved_at"],
        "is_cancelled": detail["is_cancelled"],
        "cancelled_at": detail["cancelled_at"],
        "cancelled_from_status": detail["cancelled_from_status"],
        "cancellation_reason": detail["cancellation_reason"],
        "is_archived": detail["is_archived"],
        "can_cancel": detail["can_cancel"],
        "cancellation_action": detail["cancellation_action"],
        "cancellation_guidance": detail["cancellation_guidance"],
        "account": detail["account"],
        "is_synthetic_demo": True,
        "synthetic_notice": SYNTHETIC_NOTICE,
    }


# ---------------------------------------------------------------------------
# Lifecycle-aware cancellation & draft soft-deletion/archival
# ---------------------------------------------------------------------------

def _cancellation_digest(row, current_status):
    payload = f"{row['application_ref']}|{current_status}|{row['updated_at']}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def prepare_cancellation(principal, application_ref, *, reason=None):
    """Prepare explicit confirmation payload before discarding draft or cancelling application."""
    owner, profile = _owner(principal)
    clean_reason = None
    if reason is not None and str(reason).strip():
        clean_reason = _clean(
            str(reason), minimum=3, maximum=300, field="reason", pattern=_is_address, label="Cancellation reason"
        )
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        fulfillment = _fulfillment(conn, row)
        status = fulfillment["status"]
        if status == "CANCELLED":
            return {
                "application_ref": row["application_ref"],
                "already_cancelled": True,
                "status": "CANCELLED",
                "can_cancel": False,
                "cancellation_digest": None,
                "action_type": None,
                "requires_reason": False,
                "warning_message": "This application has already been cancelled.",
                "is_synthetic_demo": True,
            }
        if status == "PROVISIONED":
            raise ApplicationConflict(
                "A provisioned account cannot be cancelled through application cancellation. "
                "Please use the authorized account-closure workflow in Account Management."
            )
        digest = _cancellation_digest(row, status)
        is_draft = status in {"DRAFT", "PENDING_CONFIRMATION"}
        requires_reason = status in {"SUBMITTED", "APPROVED"}
        _event(
            conn,
            row,
            owner,
            "CANCELLATION_REQUESTED",
            f"Cancellation confirmation prepared from status {status}.",
            profile,
            event_status="PENDING",
            application_status=status,
            idempotency_key=f"CANCEL_REQ:{row['application_id']}:{digest[:16]}",
        )
        return {
            "application_ref": row["application_ref"],
            "already_cancelled": False,
            "status": status,
            "can_cancel": True,
            "action_type": "DISCARD_DRAFT" if is_draft else "CANCEL_APPLICATION",
            "requires_reason": requires_reason,
            "suggested_reason": clean_reason,
            "cancellation_digest": digest,
            "warning_message": (
                "Discarding this draft archives it and frees you to start a new account application."
                if is_draft
                else (
                    "Cancelling this approved application preserves approval audit history and permanently blocks account provisioning."
                    if status == "APPROVED"
                    else "Cancelling this submitted application stops review and blocks approval or provisioning."
                )
            ),
            "is_synthetic_demo": True,
        }


def cancel_application(
    principal,
    application_ref,
    *,
    confirmed,
    confirmation_method,
    reason=None,
    cancellation_digest=None,
    archive_draft=None,
):
    """Cancel or discard an application inside an atomic transaction.

    - DRAFT / PENDING_CONFIRMATION: discards & archives draft so customer can apply again.
    - SUBMITTED: requires explicit button confirmation + non-empty reason.
    - APPROVED: requires explicit button confirmation + reason, preserves approval record, blocks provisioning.
    - PROVISIONED: rejected cleanly with guidance to authorized account-closure workflow.
    """
    _require_lifecycle_confirmation(confirmed, confirmation_method)
    owner, profile = _owner(principal)
    reason_text = str(reason).strip() if reason is not None else ""
    if reason_text:
        reason_text = _clean(
            reason_text, minimum=3, maximum=300, field="reason", pattern=_is_address, label="Cancellation reason"
        )
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            return {
                **_detail(conn, row, include_personal=False),
                "already_cancelled": True,
            }
        fulfillment = _fulfillment(conn, row)
        status = fulfillment["status"]
        if status == "PROVISIONED":
            raise ApplicationConflict(
                "A provisioned account cannot be cancelled through application cancellation. "
                "Please use the authorized account-closure workflow in Account Management."
            )
        if status in {"SUBMITTED", "APPROVED"} and not reason_text:
            raise ApplicationValidationError([
                _error(
                    "REASON_REQUIRED",
                    "reason",
                    f"Provide a cancellation reason (at least 3 characters) when cancelling a {status.lower()} application.",
                )
            ])
        expected_digest = _cancellation_digest(row, status)
        if (
            not isinstance(cancellation_digest, str)
            or not cancellation_digest
            or not hmac.compare_digest(expected_digest, cancellation_digest)
        ):
            raise ApplicationConflict("Application state changed or cancellation review is missing. Review cancellation again.")

        is_draft = status in {"DRAFT", "PENDING_CONFIRMATION"}
        final_reason = reason_text or ("Draft discarded by applicant" if is_draft else "Cancelled by applicant")
        now = _ts()
        should_archive = 1 if (is_draft if archive_draft is None else bool(archive_draft)) else 0
        archived_at = now if should_archive else None

        cursor = conn.execute(
            "UPDATE account_applications SET cancelled_at = ?, cancelled_from_status = ?, "
            "cancellation_reason = ?, is_archived = ?, archived_at = ?, review_digest = NULL, updated_at = ? "
            "WHERE application_id = ? AND customer_key = ? AND cancelled_at IS NULL",
            (now, status, final_reason, should_archive, archived_at, now, row["application_id"], owner),
        )
        if cursor.rowcount != 1:
            raise ApplicationConflict("The application state changed concurrently. Refresh and retry.")
        conn.execute(
            "INSERT OR IGNORE INTO account_application_cancellations "
            "(application_id, customer_key, cancelled_from_status, cancellation_reason, cancelled_by_actor, cancelled_at, confirmation_method) "
            "VALUES (?, ?, ?, ?, 'CUSTOMER', ?, ?)",
            (row["application_id"], owner, status, final_reason, now, confirmation_method),
        )
        fresh = _find(conn, owner, application_ref)
        summary = (
            f"Draft discarded and archived from {status}."
            if is_draft
            else f"Application cancelled from {status}; downstream provisioning blocked."
        )
        _event(
            conn,
            fresh,
            owner,
            "CANCELLED",
            summary,
            profile,
            event_status="CANCELLED",
            application_status="CANCELLED",
            idempotency_key=f"CANCELLED:{fresh['application_id']}",
            metadata={"cancelled_from_status": status, "archived": bool(should_archive)},
        )
        if should_archive:
            _event(
                conn,
                fresh,
                owner,
                "ARCHIVED",
                "Application draft archived so a new application may be started.",
                profile,
                event_status="COMPLETED",
                application_status="CANCELLED",
                idempotency_key=f"ARCHIVED:{fresh['application_id']}",
            )
        detail = _detail(conn, fresh, include_personal=False)
        detail["already_cancelled"] = False
        return detail


# ---------------------------------------------------------------------------
# Mobile OTP verification (explicit synthetic dev mode; no real SMS)
# ---------------------------------------------------------------------------

def request_mobile_otp(principal, application_ref):
    """Generate a synthetic demo mobile OTP with expiry and salted hash storage."""
    owner, profile = _owner(principal)
    bank_policy = get_bank_policy()
    if str(bank_policy.get("mobile_otp_mode") or "").upper() == "DISABLED":
        raise ApplicationConflict("Mobile OTP verification is disabled by bank policy.")
    ttl = int(bank_policy.get("mobile_otp_ttl_seconds") or 300)
    max_attempts = int(bank_policy.get("mobile_otp_max_attempts") or 3)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("Cannot request OTP for a cancelled application.")
        if row["status"] == "SUBMITTED":
            raise ApplicationConflict("Cannot request OTP for a submitted application.")
        phone = normalize_phone(row["phone"] or "")
        if not phone:
            raise ApplicationValidationError([_error("FIELD_REQUIRED", "phone", "Save a valid 10-digit Indian mobile number before requesting OTP.")])

        one_hour_ago = _ts(_now() - timedelta(hours=1))
        recent_count = conn.execute(
            "SELECT COUNT(*) FROM account_application_mobile_otps WHERE application_id = ? AND created_at >= ?",
            (row["application_id"], one_hour_ago),
        ).fetchone()[0]
        if recent_count >= 5:
            raise ApplicationConflict("Too many synthetic OTP requests in the last hour. Wait before retrying.")

        now_dt = _now()
        now_ts = _ts(now_dt)
        expires_ts = _ts(now_dt + timedelta(seconds=ttl))
        conn.execute(
            "UPDATE account_application_mobile_otps SET invalidated_at = ? "
            "WHERE application_id = ? AND invalidated_at IS NULL AND verified_at IS NULL",
            (now_ts, row["application_id"]),
        )
        otp = f"{secrets.randbelow(900000) + 100000:06d}"
        salt = secrets.token_hex(16)
        otp_hash = hashlib.sha256(f"{salt}:{otp}".encode("utf-8")).hexdigest()
        conn.execute(
            "INSERT INTO account_application_mobile_otps "
            "(application_id, customer_key, phone, otp_hash, salt, mode, attempts, max_attempts, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'SYNTHETIC_DEV_OTP', 0, ?, ?, ?)",
            (row["application_id"], owner, phone, otp_hash, salt, max_attempts, expires_ts, now_ts),
        )
        conn.execute(
            "UPDATE account_applications SET mobile_verified = 0, mobile_verified_at = NULL, "
            "mobile_verification_mode = 'SYNTHETIC_DEV_OTP', updated_at = ? WHERE application_id = ?",
            (now_ts, row["application_id"]),
        )
        fresh = _find(conn, owner, application_ref)
        _event(
            conn,
            fresh,
            owner,
            "MOBILE_OTP_REQUESTED",
            "Synthetic demo OTP generated (no real SMS sent).",
            profile,
            event_status="PENDING",
        )
        is_prod = not database.demo_conveniences_allowed()
        return {
            "application_ref": row["application_ref"],
            "masked_phone": "••••••" + phone[-4:],
            "mode": "SYNTHETIC_DEV_OTP",
            "expires_at": expires_ts,
            "max_attempts": max_attempts,
            "dev_otp_preview": None if is_prod else otp,
            "delivery_notice": (
                "OTP preview is disabled in production mode."
                if is_prod
                else "Synthetic demo OTP mode: shown on screen for testing only. No real SMS was sent."
            ),
            "is_synthetic_demo": True,
        }


def verify_mobile_otp(principal, application_ref, otp_code):
    """Verify the active synthetic demo OTP with expiry, attempt limits, and constant-time check."""
    owner, profile = _owner(principal)
    cleaned_otp = re.sub(r"\s+", "", str(otp_code or ""))
    if not re.fullmatch(r"\d{6}", cleaned_otp):
        raise ApplicationValidationError([_error("INVALID_OTP", "otp_code", "Enter the 6-digit synthetic demo OTP.")])
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("Cannot verify OTP for a cancelled application.")
        if row["status"] == "SUBMITTED":
            raise ApplicationConflict("A submitted application cannot be modified.")
        otp_row = conn.execute(
            "SELECT * FROM account_application_mobile_otps "
            "WHERE application_id = ? AND customer_key = ? AND invalidated_at IS NULL "
            "ORDER BY otp_id DESC LIMIT 1",
            (row["application_id"], owner),
        ).fetchone()
        if otp_row is None:
            raise ApplicationConflict("Request a synthetic demo OTP before verifying.")
        if otp_row["verified_at"] is not None:
            return {
                "application_ref": row["application_ref"],
                "verified": True,
                "mode": otp_row["mode"],
                "verified_at": otp_row["verified_at"],
                "already_verified": True,
            }
        now_dt = _now()
        if datetime.fromisoformat(otp_row["expires_at"]) <= now_dt:
            raise ApplicationConflict("The synthetic demo OTP has expired. Request a new OTP.")
        if otp_row["attempts"] >= otp_row["max_attempts"]:
            raise ApplicationConflict("Maximum OTP attempts exceeded. Request a new synthetic demo OTP.")

        expected_hash = hashlib.sha256(f"{otp_row['salt']}:{cleaned_otp}".encode("utf-8")).hexdigest()
        if not hmac.compare_digest(otp_row["otp_hash"], expected_hash):
            new_attempts = otp_row["attempts"] + 1
            conn.execute(
                "UPDATE account_application_mobile_otps SET attempts = ? WHERE otp_id = ?",
                (new_attempts, otp_row["otp_id"]),
            )
            # Persist failed attempt increment so lockout cannot be rolled back by raising validation error.
            conn.commit()
            remaining = max(0, otp_row["max_attempts"] - new_attempts)
            raise ApplicationValidationError([
                _error(
                    "INVALID_OTP",
                    "otp_code",
                    f"Incorrect synthetic demo OTP. {remaining} attempt(s) remaining."
                    if remaining
                    else "Incorrect OTP and maximum attempts reached. Request a new OTP.",
                )
            ])

        now_ts = _ts(now_dt)
        conn.execute(
            "UPDATE account_application_mobile_otps SET verified_at = ? WHERE otp_id = ?",
            (now_ts, otp_row["otp_id"]),
        )
        conn.execute(
            "UPDATE account_applications SET mobile_verified = 1, mobile_verified_at = ?, "
            "mobile_verification_mode = 'SYNTHETIC_DEV_OTP', updated_at = ? WHERE application_id = ?",
            (now_ts, now_ts, row["application_id"]),
        )
        _invalidate_review(conn, row, owner, "Mobile number verified after review.")
        fresh = _find(conn, owner, application_ref)
        _event(
            conn,
            fresh,
            owner,
            "MOBILE_OTP_VERIFIED",
            "Mobile number verified via synthetic demo OTP.",
            profile,
            event_status="COMPLETED",
        )
        return {
            "application_ref": row["application_ref"],
            "verified": True,
            "mode": "SYNTHETIC_DEV_OTP",
            "verified_at": now_ts,
            "already_verified": False,
            "application": _detail(conn, fresh, include_personal=True),
        }


def _require_lifecycle_confirmation(confirmed, confirmation_method):
    if confirmed is not True or confirmation_method != "button":
        raise ApplicationConflict("Explicit button confirmation is required for this action.")


def _require_eligible_submission(conn, row):
    if _row_get(row, "cancelled_at"):
        raise ApplicationConflict("A cancelled application cannot proceed to approval or provisioning.")
    if row["status"] != "SUBMITTED" or not row["submitted_at"]:
        raise ApplicationConflict("Only a submitted application can proceed to synthetic approval or provisioning.")
    validation = _validate(row, _documents_for(conn, row))
    if not validation["is_valid"]:
        raise ApplicationValidationError(validation["errors"])


def approve_application(principal, application_ref, *, confirmed, confirmation_method):
    """Run an owner-requested synthetic policy check, not bank/staff approval.

    No customer-supplied decision, balance or owner is accepted. Existing
    deterministic eligibility and document-presence rules decide approval.
    Documents remain NOT_VERIFIED: this is not identity/KYC verification.
    """
    _require_lifecycle_confirmation(confirmed, confirmation_method)
    owner, profile = _owner(principal)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("A cancelled application cannot be approved.")
        existing = conn.execute(
            "SELECT 1 FROM account_application_approvals WHERE application_id = ?",
            (row["application_id"],),
        ).fetchone()
        if not existing:
            _require_eligible_submission(conn, row)
            conn.execute(
                "INSERT INTO account_application_approvals (application_id, approved_at, policy_version) "
                "VALUES (?, ?, 'SYNTHETIC_V1')", (row["application_id"], _ts()),
            )
            _event(
                conn,
                row,
                owner,
                "APPROVED",
                "Synthetic policy checks passed after customer confirmation; not bank or KYC approval.",
                profile,
                application_status="APPROVED",
                idempotency_key=f"APPROVED:{row['application_id']}",
            )
            conn.execute("UPDATE account_applications SET updated_at = ? WHERE application_id = ?", (_ts(), row["application_id"]))
            row = _find(conn, owner, application_ref)
        return _detail(conn, row, include_personal=True)


def provision_account(principal, application_ref, *, confirmed, confirmation_method):
    """Create exactly one zero-balance synthetic account after approval, atomically."""
    _require_lifecycle_confirmation(confirmed, confirmation_method)
    owner, profile = _owner(principal)
    with _transaction() as conn:
        row = _find(conn, owner, application_ref)
        if _row_get(row, "cancelled_at"):
            raise ApplicationConflict("A cancelled application cannot be provisioned.")
        approval = conn.execute(
            "SELECT 1 FROM account_application_approvals WHERE application_id = ?",
            (row["application_id"],),
        ).fetchone()
        if not approval or row["status"] != "SUBMITTED":
            raise ApplicationConflict("Synthetic approval is required before account provisioning.")
        existing = conn.execute(
            "SELECT customer_id FROM accounts WHERE source_application_id = ?",
            (row["application_id"],),
        ).fetchone()
        if existing:
            if existing["customer_id"] != profile["customer_id"]:
                raise ApplicationConflict("The provisioned account association is inconsistent.")
            return _detail(conn, row, include_personal=True)
        _require_eligible_submission(conn, row)
        # BEGIN IMMEDIATE serializes competing writers; the unique source index
        # independently enforces one account per application. Retry only an
        # account-number collision, never other integrity/database failures.
        for _ in range(3):
            number = f"VS{uuid4().int % 10**16:016d}"
            cursor = conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status, opened_at, source_application_id) "
                "VALUES (?, ?, ?, 0, 'ACTIVE', ?, ?) ON CONFLICT(account_number) DO NOTHING",
                (profile["customer_id"], number, row["account_type"], _ts(), row["application_id"]),
            )
            if cursor.rowcount == 1:
                break
        else:
            raise ApplicationConflict("An account identifier could not be allocated. Please retry.")
        from services.banking_service import ensure_account_public_refs
        ensure_account_public_refs(conn, int(profile["customer_id"]))
        _event(
            conn,
            row,
            owner,
            "PROVISIONED",
            "Synthetic account created with zero opening balance; no deposit transaction was generated.",
            profile,
            application_status="PROVISIONED",
            idempotency_key=f"PROVISIONED:{row['application_id']}",
        )
        conn.execute("UPDATE account_applications SET updated_at = ? WHERE application_id = ?", (_ts(), row["application_id"]))
        row = _find(conn, owner, application_ref)
        return _detail(conn, row, include_personal=True)
