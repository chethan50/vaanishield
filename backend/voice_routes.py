"""Legacy voice routes hardened behind session authentication and rate limiting.

Prefer the versioned /api/v1/voice/* endpoints for unified assistant voice flows.
"""

import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.auth import get_authenticated_principal
from services.gnani_speech import (
    transcribe_audio,
    synthesize_speech,
)
from services.principal import CustomerPrincipal
from services.rate_limiter import enforce_rate_limit

router = APIRouter(prefix="/api/voice", tags=["Gnani Voice (Deprecated)"])

MAX_AUDIO_SIZE = 15 * 1024 * 1024


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    language: str = "kn-IN"
    voice: str = "Shivani"


@router.post("/transcribe")
async def voice_transcription(
    request: Request,
    audio: UploadFile = File(...),
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    """Receive authenticated customer audio and transcribe using Gnani Prisma."""
    enforce_rate_limit("voice_legacy", request, subject=principal.customer_key)

    content = await audio.read(MAX_AUDIO_SIZE + 1)

    if not content:
        raise HTTPException(400, "Empty audio file.")

    if len(content) > MAX_AUDIO_SIZE:
        raise HTTPException(413, "Audio file exceeds 15 MB.")

    suffix = Path(audio.filename or "recording.wav").suffix

    if not suffix or len(suffix) > 10:
        suffix = ".wav"

    try:
        with tempfile.NamedTemporaryFile(
            suffix=suffix,
            delete=False,
        ) as temp:
            temp.write(content)
            temp_path = Path(temp.name)

        try:
            result = transcribe_audio(temp_path)
        finally:
            temp_path.unlink(missing_ok=True)

        return {
            "success": True,
            "transcript": result["transcript"],
            "provider": result["provider"],
            "model": result["model"],
        }

    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Prisma transcription failed.",
        ) from None


@router.post("/speak")
def generate_speech(
    speech_request: SpeechRequest,
    request: Request,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    """Generate spoken response for an authenticated customer using Gnani Timbre."""
    enforce_rate_limit("voice_legacy", request, subject=principal.customer_key)

    filename = f"response_{uuid.uuid4().hex}.wav"

    try:
        result = synthesize_speech(
            speech_request.text,
            language=speech_request.language,
            voice=speech_request.voice,
            filename=filename,
        )

        return FileResponse(
            path=result["audio_path"],
            media_type="audio/wav",
            filename="vaanishield_response.wav",
        )

    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Timbre speech generation failed.",
        ) from None
