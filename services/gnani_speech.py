
import json
import os
import wave
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("GNANI_API_KEY")

PRISMA_URL = "https://api.vachana.ai/stt/v3"
TIMBRE_URL = "https://api.vachana.ai/api/v1/tts/inference"
TIMBRE_V25_URL = "https://api.vachana.ai/api/v1/tts/inference"

AUDIO_DIR = Path(__file__).resolve().parent.parent / "data" / "audio"


class PrismaTranscriptionError(RuntimeError):
    """Content-free details for a specific Prisma failure stage."""

    def __init__(self, stage, category, http_status=None):
        super().__init__("Prisma transcription could not complete (" + category + ").")
        self.stage = stage
        self.category = category
        self.http_status = http_status if type(http_status) is int else None


def _get_headers(json_content=False):
    if not API_KEY:
        raise RuntimeError("GNANI_API_KEY is missing from .env")

    headers = {"X-API-Key-ID": API_KEY}

    if json_content:
        headers["Content-Type"] = "application/json"

    return headers


def transcribe_audio(
    audio_path,
    language_code="indic-auto",
    *,
    output_mode="transcribe",
    keyterms=None,
    topic=None,
    speaker_names=None,
):
    """Transcribe an audio file using Gnani Prisma v3."""

    path = Path(audio_path)

    if not path.is_file():
        raise PrismaTranscriptionError("file_validation", "audio_unavailable")

    # Upload validation checks the container signature, not WAV decodability.
    # Validate the existing PCM recording without converting or replacing it.
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as recording:
                frames = recording.getnframes()
                expected = frames * recording.getnchannels() * recording.getsampwidth()
                if not frames or expected > path.stat().st_size or len(recording.readframes(frames)) != expected:
                    raise ValueError("Empty or truncated WAV")
        except (wave.Error, EOFError, OSError, ValueError):
            raise PrismaTranscriptionError("file_validation", "invalid_audio") from None

    data = {
        "model": "prisma-v3.0",
        "language_code": language_code,
        "format": output_mode,
    }
    if keyterms:
        data["keyterms"] = json.dumps(list(keyterms), ensure_ascii=False)
    if topic:
        data["topic"] = topic
    if speaker_names:
        data["speaker_names"] = json.dumps(list(speaker_names), ensure_ascii=False)

    with path.open("rb") as audio:
        response = requests.post(
            PRISMA_URL,
            headers=_get_headers(),
            data=data,
            files={
                "audio_file": (
                    path.name,
                    audio,
                    "application/octet-stream",
                )
            },
            timeout=60,
        )

    response.raise_for_status()

    try:
        result = response.json()
    except ValueError:
        raise PrismaTranscriptionError("response_decode", "invalid_json", response.status_code) from None

    if not isinstance(result, dict):
        raise PrismaTranscriptionError("response_validation", "invalid_response", response.status_code)
    if result.get("success") is not True:
        error = result.get("error")
        code = error.get("code") if isinstance(error, dict) else result.get("error_code")
        category = {"INVALID_AUDIO": "invalid_audio", "NO_SPEECH": "empty_transcript",
                    "UNAUTHORIZED": "credentials_rejected", "RATE_LIMITED": "rate_limited"}.get(
                        code if isinstance(code, str) else None, "provider_unsuccessful")
        raise PrismaTranscriptionError("response_validation", category, response.status_code)

    transcript = result.get("transcript")

    if not isinstance(transcript, str) or not transcript.strip():
        raise PrismaTranscriptionError("response_validation", "empty_transcript", response.status_code)

    return {
        "transcript": transcript,
        "provider": "Gnani Prisma",
        "model": "prisma-v3.0",
        "raw_response": result,
    }


def synthesize_speech(
    text,
    language="kn-IN",
    voice="Shivani",
    filename="vaanishield_response.wav",
):
    """Generate speech using Gnani Timbre v3."""

    if not text or not text.strip():
        raise ValueError("Speech text cannot be empty.")

    payload = {
        "text": text,
        "voice": voice,
        "model": "timbre-v3.0",
        "language": language,
        "speed": 1.0,
        "audio_config": {
            "sample_rate": 48000,
            "num_channels": 1,
            "sample_width": 2,
            "encoding": "linear_pcm",
            "container": "wav",
        },
    }

    response = requests.post(
        TIMBRE_URL,
        headers=_get_headers(json_content=True),
        json=payload,
        timeout=60,
    )

    response.raise_for_status()

    if not response.content:
        raise RuntimeError("Timbre returned an empty audio response.")

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    output_path = AUDIO_DIR / filename

    if output_path.parent != AUDIO_DIR:
        raise ValueError("Invalid audio filename.")

    output_path.write_bytes(response.content)

    return {
        "audio_path": str(output_path),
        "provider": "Gnani Timbre",
        "model": "timbre-v3.0",
        "language": language,
        "voice": voice,
    }


def synthesize_speech_v25(text, language="en-IN", voice="Kaveri"):
    """Return raw WAV bytes from the documented Timbre v2.5 REST endpoint."""
    if not text or not text.strip():
        raise ValueError("Speech text cannot be empty.")

    payload = {
        "text": text,
        "voice": voice,
        "model": "timbre-v2.5",
        "language": language,
        "language_code": language,
        "lang": language,
        "audio_config": {
            "sample_rate": 48000,
            "num_channels": 1,
            "sample_width": 2,
            "encoding": "linear_pcm",
            "container": "wav",
        },
    }
    response = requests.post(
        TIMBRE_V25_URL,
        headers=_get_headers(json_content=True),
        json=payload,
        timeout=60,
    )
    response.raise_for_status()
    return response.content
