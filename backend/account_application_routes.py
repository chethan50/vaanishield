"""Authenticated routes for the VaaniShield Account Opening workflow.

All endpoints derive customer identity from ``get_authenticated_principal``
and never accept ``customer_id`` or ``customer_key`` from request paths, query
strings, or bodies.
"""

import logging
import re

from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, Response, UploadFile, status

from backend.api_models import (
    AccountApplicationCancelPrepRequest,
    AccountApplicationCancelRequest,
    AccountApplicationExtendedDocumentType,
    AccountApplicationLifecycleRequest,
    AccountApplicationMobileOtpVerifyRequest,
    AccountApplicationStartRequest,
    AccountApplicationSubmitRequest,
    AccountApplicationType,
    AccountApplicationUpdateRequest,
)
from backend.auth import get_authenticated_principal
from services.account_application_service import (
    ApplicationConflict,
    ApplicationError,
    ApplicationNotFound,
    ApplicationValidationError,
    DocumentRejected,
    MAX_DOCUMENT_BYTES,
    approve_application,
    cancel_application,
    provision_account,
    reuse_customer_documents,
    delete_document,
    get_application,
    get_application_requirements,
    get_application_status,
    get_application_timeline,
    get_current_application,
    get_document_status,
    list_account_options,
    list_applications,
    open_document,
    prepare_cancellation,
    prepare_submission,
    request_mobile_otp,
    return_to_draft,
    start_application,
    store_document,
    submit_application,
    update_application,
    validate_application,
    verify_mobile_otp,
)
from services.principal import CustomerPrincipal
from services.kyc_document_validation import ALL_CATEGORIES

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/me/account-applications", tags=["account-applications"])

_APP_REF_PATH = Path(pattern=r"^VSA-[A-F0-9]{16}$", max_length=20)


def _raise_http(exc: Exception, *, document_type=None, media_type=None):
    if isinstance(exc, PermissionError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        ) from None
    if isinstance(exc, ApplicationNotFound):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc) or "Application not found.",
        ) from None
    if isinstance(exc, ApplicationValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "VALIDATION_FAILED",
                "message": str(exc) or "Invalid application data.",
                "errors": exc.errors,
            },
        ) from None
    if isinstance(exc, DocumentRejected):
        msg = str(exc) or "The uploaded document was rejected."
        reason = exc.reason_code if re.fullmatch(r"[A-Z_]{1,64}", exc.reason_code) else "DOCUMENT_REJECTED"
        structure = exc.pdf_structure if exc.pdf_structure in {
            "/EmbeddedFiles", "/AF", "/EF", "/EmbeddedFile", "/JS", "/JavaScript", "/Launch", "/OpenAction",
            "/AA", "/RichMedia", "/XFA", "/SubmitForm", "/GoToR", "/ImportData",
        } else "NONE"
        # Fixed enums only: no filename, application/customer ID, content, hash,
        # attachment name, exception text or extracted personal field is logged.
        logger.warning("kyc_upload_rejected reason=%s pdf_structure=%s document_type=%s media_type=%s",
                       reason, structure, document_type if document_type in ALL_CATEGORIES else "UNKNOWN",
                       media_type if media_type in {"application/pdf", "image/png", "image/jpeg"} else "UNKNOWN")
        code = (
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
            if "limit" in msg.casefold()
            else status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
            if "only pdf" in msg.casefold() or "file type" in msg.casefold()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(
            status_code=code,
            detail={"code": "DOCUMENT_REJECTED", "reason_code": reason,
                    "pdf_structure": None if structure == "NONE" else structure, "message": msg},
        ) from None
    if isinstance(exc, ApplicationConflict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "APPLICATION_CONFLICT", "message": str(exc)},
        ) from None
    if isinstance(exc, ApplicationError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "APPLICATION_ERROR", "message": str(exc)},
        ) from None
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="The account application request could not be completed.",
    ) from None


@router.get("/options")
def get_options_endpoint(
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    del principal
    return list_account_options()


@router.get("")
def list_applications_endpoint(
    limit: int = Query(default=20, ge=1, le=50),
    include_archived: bool = Query(default=False),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return {"items": list_applications(principal, limit=limit, include_archived=include_archived)}
    except Exception as exc:
        _raise_http(exc)


@router.post("", status_code=status.HTTP_201_CREATED)
def start_application_endpoint(
    payload: AccountApplicationStartRequest | None = None,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        account_type = payload.account_type if payload is not None else None
        return start_application(principal, account_type)
    except Exception as exc:
        _raise_http(exc)


@router.get("/current")
def get_current_application_endpoint(
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return {"application": get_current_application(principal)}
    except ApplicationNotFound:
        return {"application": None}
    except Exception as exc:
        _raise_http(exc)


@router.get("/status")
def get_application_status_endpoint(
    application_ref: str | None = Query(default=None, pattern=r"^VSA-[A-F0-9]{16}$", max_length=20),
    account_type: AccountApplicationType | None = Query(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_application_status(
            principal, application_ref=application_ref, account_type=account_type,
        )
    except Exception as exc:
        _raise_http(exc)


@router.get("/{application_ref}")
def get_application_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_application(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.patch("/{application_ref}")
def update_application_endpoint(
    payload: AccountApplicationUpdateRequest,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        changes = payload.model_dump(exclude_unset=True)
        return update_application(principal, application_ref, changes)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/validate")
def validate_application_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return validate_application(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.get("/{application_ref}/documents")
def get_documents_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_document_status(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.get("/{application_ref}/documents/{document_type}")
def get_document_content_endpoint(
    document_type: AccountApplicationExtendedDocumentType,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        content, media_type = open_document(principal, application_ref, document_type)
        return Response(
            content=content,
            media_type=media_type,
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/documents/{document_type}")
async def upload_document_endpoint(
    document_type: AccountApplicationExtendedDocumentType,
    file: UploadFile = File(...),
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        content = await file.read(MAX_DOCUMENT_BYTES + 1)
        return store_document(
            principal,
            application_ref,
            document_type,
            content,
            file.content_type,
        )
    except Exception as exc:
        _raise_http(exc, document_type=document_type, media_type=file.content_type)
    finally:
        await file.close()


@router.delete("/{application_ref}/documents/{document_type}")
def delete_document_endpoint(
    document_type: AccountApplicationExtendedDocumentType,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return delete_document(principal, application_ref, document_type)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/prepare-review")
def prepare_review_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return prepare_submission(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/return-to-draft")
def return_to_draft_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return return_to_draft(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/submit")
def submit_application_endpoint(
    payload: AccountApplicationSubmitRequest,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return submit_application(
            principal,
            application_ref,
            confirmed=payload.confirmed,
            confirmation_method=payload.confirmation_method,
            review_digest=payload.review_digest,
        )
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/approve")
def approve_application_endpoint(
    payload: AccountApplicationLifecycleRequest,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return approve_application(
            principal, application_ref, confirmed=payload.confirmed,
            confirmation_method=payload.confirmation_method,
        )
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/reuse-documents")
def reuse_application_documents_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return reuse_customer_documents(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/provision")
def provision_account_endpoint(
    payload: AccountApplicationLifecycleRequest,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return provision_account(
            principal, application_ref, confirmed=payload.confirmed,
            confirmation_method=payload.confirmation_method,
        )
    except Exception as exc:
        _raise_http(exc)


@router.get("/{application_ref}/timeline")
def get_application_timeline_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_application_timeline(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.get("/{application_ref}/requirements")
def get_application_requirements_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return get_application_requirements(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/cancel-request")
def prepare_cancellation_endpoint(
    payload: AccountApplicationCancelPrepRequest | None = None,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return prepare_cancellation(
            principal,
            application_ref,
            reason=payload.reason if payload is not None else None,
        )
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/cancel")
def cancel_application_endpoint(
    payload: AccountApplicationCancelRequest,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return cancel_application(
            principal,
            application_ref,
            confirmed=payload.confirmed,
            confirmation_method=payload.confirmation_method,
            reason=payload.reason,
            cancellation_digest=payload.cancellation_digest,
            archive_draft=payload.archive_draft,
        )
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/mobile-otp/request")
def request_mobile_otp_endpoint(
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return request_mobile_otp(principal, application_ref)
    except Exception as exc:
        _raise_http(exc)


@router.post("/{application_ref}/mobile-otp/verify")
def verify_mobile_otp_endpoint(
    payload: AccountApplicationMobileOtpVerifyRequest,
    application_ref: str = _APP_REF_PATH,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return verify_mobile_otp(principal, application_ref, payload.otp_code)
    except Exception as exc:
        _raise_http(exc)
