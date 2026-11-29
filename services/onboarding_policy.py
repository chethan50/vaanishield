"""Configurable three-layer banking onboarding requirements policy engine.

Separates:
1. REGULATORY_BASELINE: RBI KYC / PMLA baseline rules modeled honestly for demo use
   (Officially Valid Document choices where Aadhaar is never forced, PAN vs Form 60,
   conditional current address proof when OVD lacks current address, customer consent).
2. PRODUCT_POLICY: Account-type rules for SAVINGS, SALARY, and CURRENT accounts.
3. BANK_DEMO_POLICY: Configurable institution / demo toggles (synthetic mobile OTP
   verification requirement, applicant photograph requirement, minimum initial deposit
   thresholds using Decimal, employer/business proof strictness, nominee prompt).
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
import threading
from typing import Any


OVD_OPTIONS: dict[str, dict[str, Any]] = {
    "AADHAAR_DEMO": {
        "code": "AADHAAR_DEMO",
        "label": "Proof of Possession of Aadhaar (Demo)",
        "layer": "REGULATORY_BASELINE",
        "supports_address_proof": True,
        "notes": "Synthetic demo fixture only; never collect or verify real Aadhaar numbers against UIDAI.",
    },
    "PASSPORT_DEMO": {
        "code": "PASSPORT_DEMO",
        "label": "Passport (Demo)",
        "layer": "REGULATORY_BASELINE",
        "supports_address_proof": True,
        "notes": "Accepted Officially Valid Document (OVD) for identity and address when current address matches.",
    },
    "DRIVING_LICENCE_DEMO": {
        "code": "DRIVING_LICENCE_DEMO",
        "label": "Driving Licence (Demo)",
        "layer": "REGULATORY_BASELINE",
        "supports_address_proof": True,
        "notes": "Accepted Officially Valid Document (OVD) for identity and address when current address matches.",
    },
    "VOTER_ID_DEMO": {
        "code": "VOTER_ID_DEMO",
        "label": "Voter Identity Card (Demo)",
        "layer": "REGULATORY_BASELINE",
        "supports_address_proof": True,
        "notes": "Accepted Officially Valid Document (OVD) issued by Election Commission (synthetic demo fixture).",
    },
    "NREGA_JOB_CARD_DEMO": {
        "code": "NREGA_JOB_CARD_DEMO",
        "label": "NREGA Job Card (Demo)",
        "layer": "REGULATORY_BASELINE",
        "supports_address_proof": True,
        "notes": "Accepted OVD under RBI KYC Master Direction (synthetic demo fixture).",
    },
    "NPR_LETTER_DEMO": {
        "code": "NPR_LETTER_DEMO",
        "label": "NPR Letter (Demo)",
        "layer": "REGULATORY_BASELINE",
        "supports_address_proof": True,
        "notes": "Letter issued by National Population Register (synthetic demo fixture).",
    },
}

OVD_DOCUMENT_TYPES = tuple(OVD_OPTIONS.keys())

TAX_DECLARATION_MODES: dict[str, dict[str, Any]] = {
    "PAN": {
        "code": "PAN",
        "label": "Permanent Account Number (PAN)",
        "layer": "REGULATORY_BASELINE",
        "requires_document": "PAN_DEMO",
        "notes": "Upload synthetic PAN demo card/PDF when applicant holds PAN.",
    },
    "FORM_60": {
        "code": "FORM_60",
        "label": "Form 60 Declaration (No PAN)",
        "layer": "REGULATORY_BASELINE",
        "requires_document": None,
        "notes": "Regulatory alternative when applicant does not hold a PAN under Rule 114B.",
    },
}

SUPPLEMENTARY_ADDRESS_PROOF_TYPES: tuple[str, ...] = (
    "UTILITY_BILL_DEMO",
    "BANK_STATEMENT_DEMO",
    "RENT_AGREEMENT_DEMO",
    "MUNICIPAL_TAX_RECEIPT_DEMO",
    "EMPLOYER_ACCOMMODATION_LETTER_DEMO",
)

PRODUCT_POLICIES: dict[str, dict[str, Any]] = {
    "SAVINGS": {
        "account_type": "SAVINGS",
        "display_name": "Savings Account",
        "eligible_employment": (
            "SALARIED",
            "SELF_EMPLOYED",
            "BUSINESS_OWNER",
            "STUDENT",
            "RETIRED",
            "GOVERNMENT_EMPLOYEE",
            "OTHER",
        ),
        "requires_employer_details": False,
        "requires_business_details": False,
        "always_requires_separate_address_proof": False,
        "notes": "Individual retail banking account with OVD + PAN/Form 60 and optional nominee.",
    },
    "SALARY": {
        "account_type": "SALARY",
        "display_name": "Salary Account",
        "eligible_employment": ("SALARIED", "GOVERNMENT_EMPLOYEE"),
        "requires_employer_details": True,
        "requires_business_details": False,
        "always_requires_separate_address_proof": False,
        "notes": "For salaried or government employees; captures employer/employment verification context.",
    },
    "CURRENT": {
        "account_type": "CURRENT",
        "display_name": "Current Account",
        "eligible_employment": ("SELF_EMPLOYED", "BUSINESS_OWNER"),
        "requires_employer_details": False,
        "requires_business_details": True,
        "always_requires_separate_address_proof": True,
        "notes": "For business owners and self-employed professionals; requires business address/registration context.",
    },
}


DEFAULT_BANK_POLICY: dict[str, Any] = {
    "policy_version": "SYNTHETIC_ONBOARDING_V2",
    "mobile_otp_mode": "OPTIONAL_DEMO",  # OPTIONAL_DEMO | REQUIRED | DISABLED
    "mobile_otp_ttl_seconds": 300,
    "mobile_otp_max_attempts": 3,
    "photograph_mode": "OPTIONAL",  # OPTIONAL | REQUIRED | NOT_REQUIRED
    "form60_document_required": False,
    "salary_employer_mode": "RECOMMENDED",  # REQUIRED | RECOMMENDED | OPTIONAL
    "salary_proof_doc_mode": "OPTIONAL",  # REQUIRED | OPTIONAL | NOT_REQUIRED
    "current_business_mode": "RECOMMENDED",  # REQUIRED | RECOMMENDED | OPTIONAL
    "current_business_doc_mode": "OPTIONAL",  # REQUIRED | OPTIONAL | NOT_REQUIRED
    "nominee_prompt_default": True,
    "address_proof_max_age_days": 60,
    "strict_consent_required": False,
    "min_initial_deposit": {
        "SAVINGS": "0.00",
        "SALARY": "0.00",
        "CURRENT": "0.00",
    },
    "allow_zero_initial_deposit": {
        "SAVINGS": True,
        "SALARY": True,
        "CURRENT": True,
    },
}

_POLICY_LOCK = threading.Lock()
_POLICY_OVERRIDES: dict[str, Any] = {}


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_decimal(value: Any, default: Decimal = Decimal("0.00")) -> Decimal:
    if value is None or value == "":
        return default
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return default
    return dec.quantize(Decimal("0.01"))


def get_bank_policy(override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return effective configurable bank/demo policy merged from defaults, env, and overrides."""
    policy = deepcopy(DEFAULT_BANK_POLICY)
    env_mobile = (os.getenv("VAANISHIELD_ONBOARDING_MOBILE_OTP_MODE") or "").strip().upper()
    if env_mobile in {"OPTIONAL_DEMO", "REQUIRED", "DISABLED"}:
        policy["mobile_otp_mode"] = env_mobile
    env_photo = (os.getenv("VAANISHIELD_ONBOARDING_PHOTOGRAPH_MODE") or "").strip().upper()
    if env_photo in {"OPTIONAL", "REQUIRED", "NOT_REQUIRED"}:
        policy["photograph_mode"] = env_photo
    env_salary_emp = (os.getenv("VAANISHIELD_ONBOARDING_SALARY_EMPLOYER_MODE") or "").strip().upper()
    if env_salary_emp in {"REQUIRED", "RECOMMENDED", "OPTIONAL"}:
        policy["salary_employer_mode"] = env_salary_emp
    env_current_biz = (os.getenv("VAANISHIELD_ONBOARDING_CURRENT_BUSINESS_MODE") or "").strip().upper()
    if env_current_biz in {"REQUIRED", "RECOMMENDED", "OPTIONAL"}:
        policy["current_business_mode"] = env_current_biz
    policy["strict_consent_required"] = _parse_bool_env(
        "VAANISHIELD_ONBOARDING_STRICT_CONSENT", policy["strict_consent_required"]
    )
    policy["form60_document_required"] = _parse_bool_env(
        "VAANISHIELD_ONBOARDING_FORM60_DOC_REQUIRED", policy["form60_document_required"]
    )
    for acct_type in ("SAVINGS", "SALARY", "CURRENT"):
        env_min = os.getenv(f"VAANISHIELD_ONBOARDING_MIN_DEPOSIT_{acct_type}")
        if env_min is not None and env_min.strip():
            dec = _parse_decimal(env_min)
            policy["min_initial_deposit"][acct_type] = str(dec)
            policy["allow_zero_initial_deposit"][acct_type] = dec == Decimal("0.00")

    with _POLICY_LOCK:
        active_overrides = deepcopy(_POLICY_OVERRIDES)
    for source in (active_overrides, override or {}):
        for key, val in source.items():
            if isinstance(val, dict) and isinstance(policy.get(key), dict):
                policy[key].update(val)
            else:
                policy[key] = deepcopy(val)
    return policy


@contextmanager
def override_onboarding_policy(**overrides: Any):
    """Temporarily override bank/demo onboarding policy settings (mainly for tests)."""
    with _POLICY_LOCK:
        previous = deepcopy(_POLICY_OVERRIDES)
        for key, val in overrides.items():
            if isinstance(val, dict) and isinstance(_POLICY_OVERRIDES.get(key), dict):
                _POLICY_OVERRIDES[key].update(val)
            else:
                _POLICY_OVERRIDES[key] = deepcopy(val)
    try:
        yield get_bank_policy()
    finally:
        with _POLICY_LOCK:
            _POLICY_OVERRIDES.clear()
            _POLICY_OVERRIDES.update(previous)


def get_policy_catalog(policy_override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return full structured policy metadata for REST `/options` and UI/assistant."""
    bank_policy = get_bank_policy(policy_override)
    return {
        "policy_version": bank_policy["policy_version"],
        "regulatory_baseline": {
            "source": "Synthetic Demo Model of RBI KYC Master Direction / PMLA Principles",
            "ovd_options": list(OVD_OPTIONS.values()),
            "aadhaar_mandatory": False,
            "tax_declaration_modes": list(TAX_DECLARATION_MODES.values()),
            "supplementary_address_proof_types": list(SUPPLEMENTARY_ADDRESS_PROOF_TYPES),
            "address_proof_max_age_days": int(bank_policy["address_proof_max_age_days"]),
            "consent_declaration_required": True,
        },
        "product_policies": deepcopy(PRODUCT_POLICIES),
        "bank_demo_policy": bank_policy,
    }


def _uploaded_ovd_type(selected_ovd: str | None, uploaded_docs: dict[str, dict[str, Any]]) -> str:
    chosen = (selected_ovd or "").strip().upper()
    if chosen in OVD_OPTIONS:
        return chosen
    for candidate in OVD_DOCUMENT_TYPES:
        if candidate in uploaded_docs:
            return candidate
    return "AADHAAR_DEMO"


def _parse_form60(raw_form60: Any) -> dict[str, Any]:
    if isinstance(raw_form60, dict):
        return dict(raw_form60)
    if isinstance(raw_form60, str) and raw_form60.strip():
        try:
            loaded = json.loads(raw_form60)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError:
            return {}
    return {}


def _doc_fulfillment_status(
    doc_record: dict[str, Any] | None,
    *,
    max_age_days: int | None = None,
) -> tuple[str, str | None]:
    """Return (fulfillment_status, expiration_note) for an uploaded document."""
    if not doc_record:
        return "MISSING", None
    validation_status = (doc_record.get("validation_status") or "LOCALLY_VALIDATED").upper()
    if validation_status == "REJECTED":
        return "REJECTED", "Uploaded file failed local validation."
    meta_raw = doc_record.get("metadata_json") or doc_record.get("metadata") or {}
    meta: dict[str, Any] = {}
    if isinstance(meta_raw, dict):
        meta = meta_raw
    elif isinstance(meta_raw, str) and meta_raw.strip():
        try:
            parsed = json.loads(meta_raw)
            if isinstance(parsed, dict):
                meta = parsed
        except json.JSONDecodeError:
            meta = {}
    issue_date_str = str(meta.get("issue_date") or "").strip()
    if max_age_days and issue_date_str:
        try:
            issued = date.fromisoformat(issue_date_str[:10])
            age_days = (datetime.now(timezone.utc).date() - issued).days
            if age_days > max_age_days:
                return (
                    "EXPIRED",
                    f"Utility/supplementary address proof is {age_days} days old (limit: {max_age_days} days).",
                )
        except ValueError:
            pass
    verification_status = (doc_record.get("verification_status") or "").upper()
    if verification_status == "VERIFIED":
        return "VERIFIED", None
    if validation_status == "LOCALLY_VALIDATED":
        return "LOCALLY_VALIDATED", None
    return "UPLOADED", None


def build_onboarding_requirements(
    *,
    account_type: str,
    fields: dict[str, Any],
    uploaded_docs: dict[str, dict[str, Any]],
    onboarding_state: dict[str, Any],
    missing_basic_fields: list[str] | None = None,
    field_errors: list[dict[str, str]] | None = None,
    policy_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute itemized banking onboarding requirements across all three policy layers."""
    acct_type = (account_type or "SAVINGS").strip().upper()
    if acct_type not in PRODUCT_POLICIES:
        acct_type = "SAVINGS"
    product_policy = PRODUCT_POLICIES[acct_type]
    bank_policy = get_bank_policy(policy_override)

    selected_ovd = _uploaded_ovd_type(
        onboarding_state.get("selected_ovd_type"), uploaded_docs
    )
    ovd_has_current_address = bool(onboarding_state.get("ovd_has_current_address", True))
    tax_mode = (onboarding_state.get("tax_declaration_type") or "PAN").strip().upper()
    if tax_mode not in TAX_DECLARATION_MODES:
        tax_mode = "PAN"

    items: list[dict[str, Any]] = []
    missing_basic_fields = list(missing_basic_fields or [])
    field_errors = list(field_errors or [])
    error_fields = {err.get("field") for err in field_errors if err.get("field")}

    # 1. Regulatory Baseline: Customer Core Profile
    basic_complete = not missing_basic_fields and not (
        error_fields
        & {
            "full_name",
            "date_of_birth",
            "phone",
            "email",
            "address_line",
            "city",
            "state",
            "postal_code",
            "employment_category",
        }
    )
    items.append(
        {
            "requirement_key": "customer_profile",
            "label": "Personal & Residential Details",
            "layer": "REGULATORY_BASELINE",
            "applicability": "REQUIRED",
            "status": "LOCALLY_VALIDATED" if basic_complete else "MISSING",
            "blocks_submission": not basic_complete,
            "section": "personal_details",
            "explanation": "Full legal name, age >= 18, phone, current residential address, and employment category.",
            "missing_fields": list(missing_basic_fields),
        }
    )

    # 2. Regulatory Baseline: Officially Valid Document (OVD choice; Aadhaar optional)
    ovd_doc = uploaded_docs.get(selected_ovd)
    ovd_status, ovd_note = _doc_fulfillment_status(ovd_doc)
    ovd_meta = OVD_OPTIONS[selected_ovd]
    items.append(
        {
            "requirement_key": "ovd_identity_proof",
            "label": f"Officially Valid Document (OVD): {ovd_meta['label']}",
            "layer": "REGULATORY_BASELINE",
            "applicability": "REQUIRED",
            "status": ovd_status,
            "verification_state": (
                "PENDING_EXTERNAL_VERIFICATION" if ovd_doc else "NOT_SUBMITTED"
            ),
            "blocks_submission": ovd_status not in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"},
            "document_type": selected_ovd,
            "alternatives": list(OVD_DOCUMENT_TYPES),
            "section": "kyc_ovd",
            "explanation": (
                ovd_note
                or "Choose any RBI-accepted OVD (Passport, Driving Licence, Voter ID, NREGA Card, NPR Letter, or Aadhaar Demo). Aadhaar is never mandatory."
            ),
        }
    )

    # 3. Regulatory Baseline: PAN or Form 60
    form60_data = _parse_form60(onboarding_state.get("form60_data") or onboarding_state.get("form60_json"))
    if tax_mode == "PAN":
        pan_doc = uploaded_docs.get("PAN_DEMO")
        pan_status, pan_note = _doc_fulfillment_status(pan_doc)
        items.append(
            {
                "requirement_key": "tax_declaration_pan",
                "label": "PAN Card (Permanent Account Number)",
                "layer": "REGULATORY_BASELINE",
                "applicability": "REQUIRED",
                "status": pan_status,
                "verification_state": (
                    "PENDING_EXTERNAL_VERIFICATION" if pan_doc else "NOT_SUBMITTED"
                ),
                "blocks_submission": pan_status not in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"},
                "document_type": "PAN_DEMO",
                "alternatives": ["PAN", "FORM_60"],
                "section": "tax_declaration",
                "explanation": pan_note
                or "PAN is required unless Form 60 declaration is selected because the applicant does not hold PAN.",
            }
        )
        items.append(
            {
                "requirement_key": "tax_declaration_form60",
                "label": "Form 60 Declaration",
                "layer": "REGULATORY_BASELINE",
                "applicability": "NOT_APPLICABLE",
                "status": "NOT_APPLICABLE",
                "verification_state": "NOT_APPLICABLE",
                "blocks_submission": False,
                "section": "tax_declaration",
                "explanation": "Not required because PAN mode is active.",
            }
        )
    else:
        required_f60 = ("father_or_spouse_name", "declaration_reason")
        missing_f60 = [k for k in required_f60 if not str(form60_data.get(k) or "").strip()]
        f60_doc = uploaded_docs.get("FORM60_DEMO")
        f60_doc_req = bool(bank_policy.get("form60_document_required"))
        f60_doc_status, _ = _doc_fulfillment_status(f60_doc)
        f60_complete = not missing_f60 and "form60_data" not in error_fields and (
            not f60_doc_req or f60_doc_status in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"}
        )
        items.append(
            {
                "requirement_key": "tax_declaration_pan",
                "label": "PAN Card (Permanent Account Number)",
                "layer": "REGULATORY_BASELINE",
                "applicability": "NOT_APPLICABLE",
                "status": "NOT_APPLICABLE",
                "verification_state": "NOT_APPLICABLE",
                "blocks_submission": False,
                "section": "tax_declaration",
                "explanation": "PAN is waived because valid Form 60 declaration mode is selected.",
            }
        )
        items.append(
            {
                "requirement_key": "tax_declaration_form60",
                "label": "Form 60 Declaration (Without PAN)",
                "layer": "REGULATORY_BASELINE",
                "applicability": "REQUIRED",
                "status": "LOCALLY_VALIDATED" if f60_complete else "MISSING",
                "verification_state": "PENDING_EXTERNAL_VERIFICATION" if f60_complete else "NOT_SUBMITTED",
                "blocks_submission": not f60_complete,
                "document_type": "FORM60_DEMO" if f60_doc_req else None,
                "missing_fields": missing_f60,
                "section": "tax_declaration",
                "explanation": "Required under Rule 114B when applicant does not hold a PAN.",
            }
        )

    # 4. Regulatory + Product Policy: Current / Entity Address Proof (Conditional)
    needs_address_doc = bool(product_policy["always_requires_separate_address_proof"]) or (
        not ovd_has_current_address
    )
    addr_doc = uploaded_docs.get("ADDRESS_PROOF_DEMO")
    if needs_address_doc:
        addr_status, addr_note = _doc_fulfillment_status(
            addr_doc, max_age_days=int(bank_policy["address_proof_max_age_days"])
        )
        addr_ok = addr_status in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"}
        items.append(
            {
                "requirement_key": "current_address_proof",
                "label": (
                    "Current Business / Entity Address Proof"
                    if acct_type == "CURRENT"
                    else "Current Residential Address Proof (Supplementary)"
                ),
                "layer": "PRODUCT_POLICY" if acct_type == "CURRENT" else "REGULATORY_BASELINE",
                "applicability": "REQUIRED",
                "status": addr_status,
                "verification_state": (
                    "PENDING_EXTERNAL_VERIFICATION" if addr_doc else "NOT_SUBMITTED"
                ),
                "blocks_submission": not addr_ok,
                "document_type": "ADDRESS_PROOF_DEMO",
                "section": "address_proof",
                "explanation": addr_note
                or (
                    "Current Account requires entity/business address proof."
                    if acct_type == "CURRENT"
                    else f"Required because chosen OVD does not match current residential address (valid within {bank_policy['address_proof_max_age_days']} days)."
                ),
            }
        )
    else:
        items.append(
            {
                "requirement_key": "current_address_proof",
                "label": "Separate Current Address Proof",
                "layer": "REGULATORY_BASELINE",
                "applicability": "NOT_APPLICABLE",
                "status": "NOT_APPLICABLE",
                "verification_state": "NOT_APPLICABLE",
                "blocks_submission": False,
                "document_type": "ADDRESS_PROOF_DEMO",
                "section": "address_proof",
                "explanation": "Not required because chosen OVD carries matching current residential address.",
            }
        )

    # 5. Bank / Demo Policy: Mobile OTP Verification
    mobile_mode = str(bank_policy.get("mobile_otp_mode") or "OPTIONAL_DEMO").upper()
    mobile_verified = bool(onboarding_state.get("mobile_verified", False))
    if mobile_mode == "DISABLED":
        items.append(
            {
                "requirement_key": "mobile_otp_verification",
                "label": "Mobile Number Verification (Synthetic Demo OTP)",
                "layer": "BANK_DEMO_POLICY",
                "applicability": "NOT_APPLICABLE",
                "status": "NOT_APPLICABLE",
                "verification_state": "DISABLED_BY_POLICY",
                "blocks_submission": False,
                "section": "mobile_verification",
                "explanation": "Mobile OTP verification is disabled in current bank/demo policy.",
            }
        )
    else:
        otp_required = mobile_mode == "REQUIRED"
        items.append(
            {
                "requirement_key": "mobile_otp_verification",
                "label": "Mobile Number Verification (Synthetic Demo OTP)",
                "layer": "BANK_DEMO_POLICY",
                "applicability": "REQUIRED" if otp_required else "OPTIONAL",
                "status": "VERIFIED" if mobile_verified else ("MISSING" if otp_required else "OPTIONAL"),
                "verification_state": (
                    "VERIFIED_SYNTHETIC_DEMO" if mobile_verified else "UNVERIFIED"
                ),
                "blocks_submission": otp_required and not mobile_verified,
                "section": "mobile_verification",
                "explanation": (
                    "Synthetic demo OTP verification required by active bank policy (no real SMS sent)."
                    if otp_required
                    else "Optional synthetic demo OTP verification available; no real SMS is dispatched."
                ),
            }
        )

    # 6. Bank / Demo Policy: Applicant Photograph
    override_photo = onboarding_state.get("photograph_required")
    if override_photo is not None:
        photo_mode = "REQUIRED" if bool(override_photo) else "OPTIONAL"
    else:
        photo_mode = str(bank_policy.get("photograph_mode") or "OPTIONAL").upper()
    photo_doc = uploaded_docs.get("PHOTOGRAPH_DEMO")
    if photo_mode == "NOT_REQUIRED":
        items.append(
            {
                "requirement_key": "applicant_photograph",
                "label": "Applicant Photograph",
                "layer": "BANK_DEMO_POLICY",
                "applicability": "NOT_APPLICABLE",
                "status": "NOT_APPLICABLE",
                "verification_state": "NOT_APPLICABLE",
                "blocks_submission": False,
                "document_type": "PHOTOGRAPH_DEMO",
                "section": "photograph",
                "explanation": "Photograph is not required by active bank policy.",
            }
        )
    else:
        photo_req = photo_mode == "REQUIRED"
        photo_status, photo_note = _doc_fulfillment_status(photo_doc)
        if not photo_doc and not photo_req:
            photo_status = "OPTIONAL"
        items.append(
            {
                "requirement_key": "applicant_photograph",
                "label": "Applicant Photograph (PNG/JPEG)",
                "layer": "BANK_DEMO_POLICY",
                "applicability": "REQUIRED" if photo_req else "OPTIONAL",
                "status": photo_status,
                "verification_state": (
                    "PENDING_EXTERNAL_VERIFICATION" if photo_doc else "NOT_SUBMITTED"
                ),
                "blocks_submission": photo_req and photo_status not in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"},
                "document_type": "PHOTOGRAPH_DEMO",
                "section": "photograph",
                "explanation": photo_note
                or "Recent passport-style photograph in PNG/JPEG format (consent required before capture).",
            }
        )

    # 7. Product Policy: Salary Employer Details / Current Business Details
    if acct_type == "SALARY":
        emp_mode = str(bank_policy.get("salary_employer_mode") or "RECOMMENDED").upper()
        emp_name = str(onboarding_state.get("employer_name") or "").strip()
        emp_status = str(onboarding_state.get("employment_status") or "").strip()
        has_any_emp = bool(
            emp_name
            or emp_status
            or str(onboarding_state.get("employee_identifier") or "").strip()
            or str(onboarding_state.get("declared_monthly_income") or "").strip()
        )
        emp_complete = bool(emp_name and emp_status) and not (
            error_fields & {"employer_name", "employment_status", "employee_identifier", "declared_monthly_income"}
        )
        emp_required = emp_mode == "REQUIRED" or has_any_emp
        items.append(
            {
                "requirement_key": "salary_employer_details",
                "label": "Employer & Salary Relationship Details",
                "layer": "PRODUCT_POLICY",
                "applicability": "REQUIRED" if emp_mode == "REQUIRED" else emp_mode,
                "status": "LOCALLY_VALIDATED" if emp_complete else ("MISSING" if emp_required else "OPTIONAL"),
                "verification_state": "PENDING_EXTERNAL_VERIFICATION" if emp_complete else "NOT_SUBMITTED",
                "blocks_submission": emp_required and not emp_complete,
                "section": "product_specific",
                "explanation": "Employer name and employment status for Salary Account corporate/payroll mapping.",
            }
        )
        proof_mode = str(bank_policy.get("salary_proof_doc_mode") or "OPTIONAL").upper()
        emp_doc = uploaded_docs.get("EMPLOYMENT_PROOF_DEMO")
        if proof_mode != "NOT_REQUIRED":
            emp_doc_req = proof_mode == "REQUIRED"
            emp_doc_status, _ = _doc_fulfillment_status(emp_doc)
            if not emp_doc and not emp_doc_req:
                emp_doc_status = "OPTIONAL"
            items.append(
                {
                    "requirement_key": "employment_proof_document",
                    "label": "Employment / Salary Proof Document",
                    "layer": "PRODUCT_POLICY",
                    "applicability": "REQUIRED" if emp_doc_req else "OPTIONAL",
                    "status": emp_doc_status,
                    "verification_state": "PENDING_EXTERNAL_VERIFICATION" if emp_doc else "NOT_SUBMITTED",
                    "blocks_submission": emp_doc_req and emp_doc_status not in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"},
                    "document_type": "EMPLOYMENT_PROOF_DEMO",
                    "section": "product_specific",
                    "explanation": "Salary slip or HR employment letter for Salary Account verification.",
                }
            )
    elif acct_type == "CURRENT":
        biz_mode = str(bank_policy.get("current_business_mode") or "RECOMMENDED").upper()
        biz_name = str(onboarding_state.get("business_name") or "").strip()
        biz_type = str(onboarding_state.get("business_type") or "").strip()
        biz_addr = str(onboarding_state.get("business_address") or "").strip()
        biz_nature = str(onboarding_state.get("nature_of_business") or "").strip()
        has_any_biz = bool(
            biz_name
            or biz_type
            or biz_addr
            or biz_nature
            or str(onboarding_state.get("business_registration_type") or "").strip()
            or str(onboarding_state.get("annual_turnover_band") or "").strip()
        )
        biz_complete = bool(biz_name and biz_type and biz_addr and biz_nature) and not (
            error_fields
            & {
                "business_name",
                "business_type",
                "business_address",
                "nature_of_business",
                "business_registration_type",
                "annual_turnover_band",
            }
        )
        biz_required = biz_mode == "REQUIRED" or has_any_biz
        items.append(
            {
                "requirement_key": "current_business_details",
                "label": "Business / Entity Profile & Turnover",
                "layer": "PRODUCT_POLICY",
                "applicability": "REQUIRED" if biz_mode == "REQUIRED" else biz_mode,
                "status": "LOCALLY_VALIDATED" if biz_complete else ("MISSING" if biz_required else "OPTIONAL"),
                "verification_state": "PENDING_EXTERNAL_VERIFICATION" if biz_complete else "NOT_SUBMITTED",
                "blocks_submission": biz_required and not biz_complete,
                "section": "product_specific",
                "explanation": "Business name, constitution/type, business address, and nature of business for Current Account.",
            }
        )
        biz_doc_mode = str(bank_policy.get("current_business_doc_mode") or "OPTIONAL").upper()
        biz_doc = uploaded_docs.get("BUSINESS_REG_DEMO")
        if biz_doc_mode != "NOT_REQUIRED":
            biz_doc_req = biz_doc_mode == "REQUIRED"
            biz_doc_status, _ = _doc_fulfillment_status(biz_doc)
            if not biz_doc and not biz_doc_req:
                biz_doc_status = "OPTIONAL"
            items.append(
                {
                    "requirement_key": "business_registration_document",
                    "label": "Business Registration / GST / Shop Act Proof",
                    "layer": "PRODUCT_POLICY",
                    "applicability": "REQUIRED" if biz_doc_req else "OPTIONAL",
                    "status": biz_doc_status,
                    "verification_state": "PENDING_EXTERNAL_VERIFICATION" if biz_doc else "NOT_SUBMITTED",
                    "blocks_submission": biz_doc_req and biz_doc_status not in {"LOCALLY_VALIDATED", "UPLOADED", "VERIFIED"},
                    "document_type": "BUSINESS_REG_DEMO",
                    "section": "product_specific",
                    "explanation": "Registration certificate / GST / Udyam / Shop & Establishment proof for Current Account.",
                }
            )

    # 8. Bank / Demo Policy: Initial Deposit Declaration (Decimal-safe, no fake payment)
    min_deposit = _parse_decimal(
        (bank_policy.get("min_initial_deposit") or {}).get(acct_type), Decimal("0.00")
    )
    allow_zero = bool((bank_policy.get("allow_zero_initial_deposit") or {}).get(acct_type, True))
    declared_deposit = _parse_decimal(onboarding_state.get("initial_deposit_amount"), Decimal("0.00"))
    deposit_ok = True
    if declared_deposit < Decimal("0.00"):
        deposit_ok = False
    elif not allow_zero and declared_deposit < min_deposit:
        deposit_ok = False
    elif declared_deposit > Decimal("0.00") and declared_deposit < min_deposit:
        deposit_ok = False
    elif "initial_deposit_amount" in error_fields:
        deposit_ok = False
    items.append(
        {
            "requirement_key": "initial_deposit_declaration",
            "label": "Initial Funding Declaration (INR)",
            "layer": "BANK_DEMO_POLICY",
            "applicability": "REQUIRED" if not allow_zero else "OPTIONAL",
            "status": (
                "MISSING"
                if not deposit_ok
                else ("DECLARED" if declared_deposit > Decimal("0.00") or not allow_zero else "OPTIONAL")
            ),
            "verification_state": (
                "DECLARED_NOT_SETTLED" if declared_deposit > Decimal("0.00") else "ZERO_BALANCE_SELECTED"
            ),
            "blocks_submission": not deposit_ok,
            "minimum_amount_inr": str(min_deposit),
            "declared_amount_inr": str(declared_deposit),
            "section": "initial_deposit",
            "explanation": (
                f"Minimum initial deposit policy is INR {min_deposit} for {acct_type}. Funding is a declaration only; VaaniShield does not execute real payment settlement."
                if min_deposit > Decimal("0.00")
                else f"Zero initial deposit is allowed under demo policy (optional minimum threshold: INR {min_deposit}). No real payment is executed."
            ),
        }
    )

    # 9. Regulatory / Bank Policy: Nominee (Optional but pair-validated)
    nom_name = str(fields.get("nominee_name") or "").strip()
    nom_rel = str(fields.get("nominee_relationship") or "").strip()
    nom_partial = bool(nom_name) != bool(nom_rel)
    nom_complete = bool(nom_name and nom_rel) and "nominee_name" not in error_fields and "nominee_relationship" not in error_fields
    items.append(
        {
            "requirement_key": "nominee_details",
            "label": "Nominee Registration",
            "layer": "BANK_DEMO_POLICY",
            "applicability": "OPTIONAL",
            "status": "REJECTED" if nom_partial else ("DECLARED" if nom_complete else "OPTIONAL"),
            "verification_state": "DECLARED" if nom_complete else "NOT_PROVIDED",
            "blocks_submission": nom_partial,
            "section": "nominee",
            "explanation": (
                "You entered a nominee name. Please provide the nominee's relationship, or remove the nominee name if you do not wish to register a nominee."
                if nom_name and not nom_rel else
                "Optional under default policy; if provided, both nominee full name and relationship must be completed."
            ),
        }
    )

    # 10. Regulatory Baseline: Applicant Consent & Declaration
    consent_accepted = bool(onboarding_state.get("consent_accepted", False))
    strict_consent = bool(bank_policy.get("strict_consent_required", False))
    items.append(
        {
            "requirement_key": "applicant_consent",
            "label": "KYC Consent & Accuracy Declaration",
            "layer": "REGULATORY_BASELINE",
            "applicability": "REQUIRED" if strict_consent else "REQUIRED_AT_CONFIRMATION",
            "status": "VERIFIED" if consent_accepted else ("MISSING" if strict_consent else "PENDING"),
            "verification_state": "ACCEPTED" if consent_accepted else "PENDING_CONFIRMATION",
            "blocks_submission": strict_consent and not consent_accepted,
            "section": "consent",
            "explanation": "Explicit applicant confirmation of KYC terms, synthetic demo status, and information accuracy before submission.",
        }
    )

    blocking_keys = [item["requirement_key"] for item in items if item["blocks_submission"]]
    return {
        "policy_version": bank_policy["policy_version"],
        "account_type": acct_type,
        "selected_ovd_type": selected_ovd,
        "ovd_has_current_address": ovd_has_current_address,
        "tax_declaration_type": tax_mode,
        "items": items,
        "blocking_requirement_keys": blocking_keys,
        "all_mandatory_satisfied": len(blocking_keys) == 0,
        "synthetic_disclaimer": (
            "VaaniShield uses synthetic local validation only. External government/UIDAI/NSDL verification, "
            "real SMS OTP delivery, and payment settlement are not connected."
        ),
    }


def summarize_onboarding_readiness(requirements: dict[str, Any], errors=None) -> dict[str, Any]:
    """Project policy and validation into review UI data; never authorize submission.

    Count policy requirements, not workflow screens. An optional declaration that
    the applicant supplies must be internally valid, but an omitted one stays
    optional. Final confirmation and external verification stay separately visible.
    """
    groups = {key: [] for key in (
        "required", "optional", "recommended", "not_applicable", "awaiting_confirmation",
    )}
    blockers = []
    fields_by_section = {
        "personal_details": {"account_type", "full_name", "email", "date_of_birth", "phone",
                             "address_line", "city", "state", "postal_code", "employment_category"},
        "nominee": {"nominee_name", "nominee_relationship"},
        "tax_declaration": {"form60_data", "tax_declaration_type"},
        "initial_deposit": {"initial_deposit_amount"},
        "consent": {"consent_accepted"},
        "product_specific": {"employer_name", "employment_status", "employee_identifier",
                             "declared_monthly_income", "business_name", "business_type",
                             "business_address", "nature_of_business", "annual_turnover_band"},
    }
    errors = list(errors or [])
    covered = set()
    for item in requirements.get("items") or []:
        section = item.get("section", "personal_details")
        matches = []
        for index, error in enumerate(errors):
            if item.get("applicability") == "NOT_APPLICABLE":
                continue
            field = error.get("field")
            matches_item = (
                field == item.get("document_type") and bool(field)
                or field in fields_by_section.get(section, set())
                or item.get("requirement_key") == "mobile_otp_verification"
                and error.get("code") == "MOBILE_OTP_REQUIRED"
            )
            # Mobile verification is independent of phone number format.
            if error.get("code") == "MOBILE_OTP_REQUIRED":
                matches_item = item.get("requirement_key") == "mobile_otp_verification"
            if matches_item:
                matches.append(error)
                covered.add(index)
        blocked = bool(item.get("blocks_submission") or matches)
        entry = {**item, "complete": not blocked}
        applicability = item.get("applicability")
        if applicability == "NOT_APPLICABLE" or item.get("status") == "NOT_APPLICABLE":
            group = "not_applicable"
        elif applicability == "REQUIRED_AT_CONFIRMATION":
            group = "awaiting_confirmation"
        elif applicability == "REQUIRED" or blocked or (
            item.get("requirement_key") == "nominee_details" and item.get("status") == "DECLARED"
        ):
            group = "required"
        elif applicability == "RECOMMENDED":
            group = "recommended"
        else:
            group = "optional"
        groups[group].append(entry)
        if blocked:
            messages = [error["message"] for error in matches if error.get("message")]
            if item.get("requirement_key") == "nominee_details":
                messages.insert(0, item["explanation"])
            blockers.append({
                "requirement_key": item["requirement_key"], "label": item["label"],
                "section": section, "document_type": item.get("document_type"),
                "message": " ".join(dict.fromkeys(messages)) or item.get("explanation", "Complete this requirement."),
            })
    # Validation can include format/eligibility errors beyond policy completeness.
    for index, error in enumerate(errors):
        if index in covered:
            continue
        field = error.get("field", "application")
        section = next((key for key, fields in fields_by_section.items() if field in fields), "personal_details")
        entry = {"requirement_key": f"validation_{index}", "label": str(field).replace("_", " ").title(),
                 "section": section, "message": error.get("message", "Review this field."), "complete": False}
        blockers.append(entry)
        groups["required"].append(entry)
    total = len(groups["required"])
    completed = sum(item["complete"] for item in groups["required"])
    return {**groups, "blockers": blockers, "required_total": total,
            "required_completed": completed, "percent": int(100 * completed / total) if total else 0}

