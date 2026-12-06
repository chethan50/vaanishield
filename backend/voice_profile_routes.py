"""Voice ID: the customer's own voice fingerprint, used so voice chat ignores other people.

Recordings are turned into fingerprints and discarded; only fingerprints are stored.
"""

from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.auth import get_authenticated_principal
from services import speaker_verification
from services.principal import CustomerPrincipal

router = APIRouter(tags=["voice-profile"])

MAX_AUDIO_BYTES = 3 * 1024 * 1024      # ~30 s of 48 kHz WAV is more than one sentence needs


class VoiceSampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_base64: str = Field(min_length=16, max_length=MAX_AUDIO_BYTES * 4 // 3 + 8)


class VoiceProfileStatus(BaseModel):
    available: bool
    enrolled: bool
    samples: int
    required: int
    sentences: list[str]


@router.get("/api/v1/me/voice-profile", response_model=VoiceProfileStatus)
def get_voice_profile(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return speaker_verification.status(principal.customer_key)


@router.post("/api/v1/me/voice-profile/samples", response_model=VoiceProfileStatus)
def post_voice_sample(
    payload: VoiceSampleRequest,
    principal: CustomerPrincipal = Depends(get_authenticated_principal),
):
    try:
        audio = base64.b64decode(payload.audio_base64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, detail="The recording could not be read.") from None
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(413, detail="That recording is too long.")
    try:
        return speaker_verification.enroll(principal.customer_key, audio)
    except speaker_verification.EnrollmentError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@router.delete("/api/v1/me/voice-profile", response_model=VoiceProfileStatus)
def delete_voice_profile(principal: CustomerPrincipal = Depends(get_authenticated_principal)):
    return speaker_verification.delete(principal.customer_key)
