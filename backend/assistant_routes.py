"""Authenticated entry point for unified assistant turns."""

from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from backend.api_models import (
    AssistantTurnRequest,
    AssistantTurnResponse,
    ConfirmationRequest,
    ConfirmationResponse,
    InvestigationConfirmationRequest,
)
from backend.auth import get_authenticated_principal
from services.assistant_service import (
    AssistantServiceError,
    process_assistant_turn,
)
from services.conversation_service import ConversationNotFoundError, TurnConflictError
from services.document_processing_service import AttachmentValidationError
from services.pending_action_service import (
    PendingActionConfigurationError,
    PendingActionConflict,
    PendingActionNotFound,
    confirm_pending_action,
)
from services.principal import CustomerPrincipal
from services.rate_limiter import enforce_rate_limit
from services.investigation_service import (
    InvestigationConfirmationConflict,
    InvestigationConfirmationNotFound,
    confirm_investigation_action,
)


router = APIRouter(prefix="/api/v1/assistant", tags=["Assistant"])


@router.get("/turns/{client_turn_id}/progress")
def get_assistant_turn_progress(
    client_turn_id: UUID,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    """What Vaani is doing for this customer's in-flight turn (a short status label only)."""
    from services import turn_progress

    status = turn_progress.get(principal.customer_key, client_turn_id)
    if status is None:
        raise HTTPException(status_code=404, detail="No progress for this turn.")
    return status


@router.post("/turns", response_model=AssistantTurnResponse)
def post_assistant_turn(
    payload: AssistantTurnRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
    request: Request = None,
):
    enforce_rate_limit("assistant", request, subject=principal.customer_key)
    try:
        return process_assistant_turn(principal, payload)
    except ConversationNotFoundError:
        raise HTTPException(status_code=404, detail="Conversation not found.") from None
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except AttachmentValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
            headers={"X-Vaani-Error-Code": exc.code},
        ) from None
    except TurnConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
            headers={"X-Vaani-Error-Code": "TURN_CONFLICT"},
        ) from None
    except AssistantServiceError as exc:
        status_by_code = {
            "PROVIDER_REJECTED": 502,
            "INVALID_TOOL_ARGUMENTS": 502,
            "DATABASE_UNAVAILABLE": 503,
            "TOOL_EXECUTION_FAILED": 503,
            "SPEECH_TRANSCRIPTION_FAILED": 503,
            "AUDIO_UPLOAD_UNAVAILABLE": 410,
            "EMPTY_TRANSCRIPT": 422,
            "PROVIDER_REQUEST_TOO_LARGE": 502,
            "PROVIDER_RATE_LIMITED": 429,
            "PROVIDER_TIMEOUT": 504,
            "PROVIDER_AUTHENTICATION_FAILED": 502,
            "PROVIDER_CONNECTION_FAILED": 503,
            "PROVIDER_UNAVAILABLE": 503,
            "TURN_ALREADY_COMPLETED": 409,
            "TURN_CONFLICT": 409,
            "TURN_IN_PROGRESS": 409,
        }
        raise HTTPException(
            status_code=status_by_code.get(exc.code, 503), detail=str(exc),
            headers={"X-Vaani-Error-Code": exc.code},
        ) from None


@router.post("/attachments")
def post_assistant_attachment(
    file: UploadFile = File(...),
    conversation_id: str | None = Form(default=None),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
    request: Request = None,
):
    from services import conversation_service
    from services.document_processing_service import (
        MAX_FILE_SIZE_BYTES,
        process_uploaded_attachment,
    )

    enforce_rate_limit("voice_upload", request, subject=principal.customer_key)

    if isinstance(conversation_id, str):
        cleaned_conv_id = conversation_id.strip()
        if cleaned_conv_id:
            try:
                UUID(cleaned_conv_id)
                conversation_service.get_conversation(principal, cleaned_conv_id)
            except (ValueError, ConversationNotFoundError):
                raise HTTPException(
                    status_code=404, detail="Conversation not found."
                ) from None
            conversation_id = cleaned_conv_id
        else:
            conversation_id = None
    else:
        conversation_id = None

    if hasattr(file, "file") and file.file is not None:
        content = file.file.read(MAX_FILE_SIZE_BYTES + 1)
    else:
        raw_content = getattr(file, "content", b"")
        content = raw_content[: MAX_FILE_SIZE_BYTES + 1] if isinstance(raw_content, (bytes, bytearray)) else b""

    if len(content) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="File size exceeds the 10 MB limit.",
        )

    result = process_uploaded_attachment(
        file_name=file.filename or "uploaded_document",
        file_bytes=bytes(content),
        customer_key=principal.customer_key,
        conversation_id=conversation_id,
    )
    if not result.is_safe and result.error:
        raise HTTPException(status_code=400, detail=result.error)
    return result.to_dict()


@router.post(
    "/confirmations/{confirmation_id}",
    response_model=ConfirmationResponse,
)
def post_assistant_confirmation(
    confirmation_id: UUID,
    payload: ConfirmationRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return confirm_pending_action(principal, confirmation_id, payload)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except PendingActionNotFound:
        raise HTTPException(status_code=404, detail="Confirmation not found.") from None
    except PendingActionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except PendingActionConfigurationError:
        raise HTTPException(
            status_code=503,
            detail="Pending-action confirmation is temporarily unavailable.",
        ) from None


@router.post(
    "/investigation-confirmations/{confirmation_id}",
    response_model=ConfirmationResponse,
)
def post_investigation_confirmation(
    confirmation_id: UUID,
    payload: InvestigationConfirmationRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        return confirm_investigation_action(principal, confirmation_id, payload)
    except PermissionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None
    except InvestigationConfirmationNotFound:
        raise HTTPException(status_code=404, detail="Confirmation not found.") from None
    except InvestigationConfirmationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
