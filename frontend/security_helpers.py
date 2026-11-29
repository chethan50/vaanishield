"""Pure helper functions for card controls, KYC status, and Security Centre UI."""

from __future__ import annotations

from typing import Any

from frontend.api_client import APIError


def _extract_error_message(exc: Exception, fallback: str) -> str:
    if isinstance(exc, APIError):
        return str(exc).strip() or fallback
    return fallback


def execute_card_freeze_toggle(
    api: Any,
    card_ref: str | None,
    *,
    freeze: bool,
    confirmed: bool,
    confirmation_id: str | None = None,
) -> tuple[bool, dict[str, Any] | str]:
    """Call backend freeze/unfreeze endpoint using opaque card_ref with explicit confirmation."""
    if not card_ref:
        return False, "Card reference is unavailable. Refresh the page and try again."
    if not confirmed:
        return False, "Please confirm the card freeze action before proceeding."
    if not confirmation_id:
        return False, "Request a card action confirmation before proceeding."
    try:
        result = api.toggle_card_freeze(
            card_ref,
            freeze=freeze,
            confirmed=confirmed,
            confirmation_id=confirmation_id,
        )
        return True, result
    except APIError as exc:
        return False, str(exc).strip() or "Unable to update card freeze status."
    except Exception:
        return False, "Unable to update card freeze status right now."


def start_card_block_request(
    api: Any,
    card_ref: str | None,
    *,
    reason: str | None = None,
) -> tuple[bool, dict[str, Any] | str]:
    """Request a single-use permanent card-block confirmation from the backend."""
    if not card_ref:
        return False, "Card reference is unavailable. Refresh the page and try again."
    try:
        result = api.request_card_block(card_ref, reason=reason)
        return True, result
    except APIError as exc:
        return False, str(exc).strip() or "Unable to initiate permanent card block."
    except Exception:
        return False, "Unable to initiate permanent card block right now."


def finalize_card_block(
    api: Any,
    card_ref: str | None,
    confirmation_id: str | None,
    *,
    confirmed: bool,
    reason: str | None = None,
) -> tuple[bool, dict[str, Any] | str]:
    """Confirm or cancel a pending single-use permanent card block via API."""
    if not card_ref or not confirmation_id:
        return False, "Pending confirmation details are missing. Please request a new confirmation."
    try:
        result = api.confirm_card_block(
            card_ref,
            confirmation_id,
            confirmed=confirmed,
            reason=reason,
        )
        return True, result
    except APIError as exc:
        return False, str(exc).strip() or "Unable to complete permanent card block."
    except Exception:
        return False, "Unable to complete permanent card block right now."


def load_security_activity_rows(
    api: Any,
    *,
    limit: int = 10,
) -> dict[str, Any]:
    """Fetch customer sign-in audit history and normalize table rows & metrics."""
    try:
        records = api.get_security_activity(limit=limit) or []
    except Exception as exc:
        return {
            "error": _extract_error_message(
                exc, "Unable to load security activity from backend."
            ),
            "rows": [],
            "total": 0,
            "success_count": 0,
            "failed_count": 0,
        }

    rows: list[dict[str, str]] = []
    success_count = 0
    failed_count = 0
    for entry in records:
        status_val = str(entry.get("login_result") or "").upper()
        if status_val == "SUCCESS":
            success_count += 1
            badge = "SUCCESS"
        else:
            failed_count += 1
            badge = "FAILED"
        rows.append(
            {
                "Date & Time (IST)": str(
                    entry.get("timestamp_ist") or entry.get("timestamp_utc") or "—"
                ),
                "Outcome": badge,
                "Email Attempted": str(entry.get("email_attempted") or "Unknown"),
                "Device / Platform": str(entry.get("device_platform") or "Unknown"),
                "IP Address": str(entry.get("ip_address") or "Unknown"),
            }
        )

    return {
        "error": None,
        "rows": rows,
        "total": len(rows),
        "success_count": success_count,
        "failed_count": failed_count,
    }


def fetch_kyc_status_summary(api: Any) -> dict[str, Any]:
    """Read real customer account-opening / KYC status from backend without fabricated claims."""
    try:
        current_payload = api.get_current_account_application() or {}
    except APIError as exc:
        detail = str(exc).strip() or "Unable to fetch KYC status from backend."
        return {
            "status_code": "UNAVAILABLE",
            "badge_label": "UNAVAILABLE",
            "headline": "Verification status unavailable",
            "details": detail,
            "documents_uploaded": 0,
            "documents_required": 3,
            "application_ref": None,
            "error": detail,
        }
    except Exception:
        return {
            "status_code": "UNAVAILABLE",
            "badge_label": "UNAVAILABLE",
            "headline": "Verification status unavailable",
            "details": "Unable to verify KYC status right now.",
            "documents_uploaded": 0,
            "documents_required": 3,
            "application_ref": None,
            "error": "Unable to verify KYC status right now.",
        }

    application = current_payload.get("application")
    if not application:
        # Check if user already has a submitted application on file.
        try:
            history_payload = api.list_account_applications(limit=1) or {}
            items = history_payload.get("items") or []
            application = items[0] if items else None
        except Exception:
            application = None

    if not application:
        return {
            "status_code": "NOT_VERIFIED",
            "badge_label": "NOT VERIFIED",
            "headline": "No KYC / account application on file",
            "details": (
                "Identity documents have not been submitted through the Account Opening Assistant yet."
            ),
            "documents_uploaded": 0,
            "documents_required": 3,
            "application_ref": None,
            "error": None,
        }

    app_status = str(application.get("status") or "DRAFT").upper()
    app_ref = application.get("application_ref")
    docs = application.get("documents") or {}
    uploaded_count = sum(
        1 for doc_info in docs.values()
        if isinstance(doc_info, dict) and doc_info.get("uploaded")
    ) if isinstance(docs, dict) else 0

    if app_status == "SUBMITTED":
        return {
            "status_code": "SUBMITTED",
            "badge_label": "SUBMITTED",
            "headline": f"Application {app_ref} submitted ({uploaded_count}/3 documents uploaded)",
            "details": (
                "Your demo account-opening KYC package was submitted for synthetic verification review."
            ),
            "documents_uploaded": uploaded_count,
            "documents_required": 3,
            "application_ref": app_ref,
            "error": None,
        }

    if app_status == "PENDING_CONFIRMATION":
        return {
            "status_code": "PENDING_CONFIRMATION",
            "badge_label": "PENDING CONFIRMATION",
            "headline": f"Application {app_ref} ready for submission ({uploaded_count}/3 documents)",
            "details": "Review and confirm your application in Account Opening Assistant to submit.",
            "documents_uploaded": uploaded_count,
            "documents_required": 3,
            "application_ref": app_ref,
            "error": None,
        }

    return {
        "status_code": "IN_PROGRESS",
        "badge_label": "IN PROGRESS",
        "headline": f"Draft application {app_ref} ({uploaded_count}/3 documents uploaded)",
        "details": "Complete form details and upload KYC documents in Account Opening Assistant.",
        "documents_uploaded": uploaded_count,
        "documents_required": 3,
        "application_ref": app_ref,
        "error": None,
    }

