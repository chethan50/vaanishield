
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

# One kept-alive HTTPS connection pool for every Gnani call: each voice turn
# makes a transcription and a speech request, and reusing the connection skips
# a fresh TLS handshake (~0.15-0.2 s) on each.
_SESSION = requests.Session()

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
        response = _SESSION.post(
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

    response = _SESSION.post(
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


# Speaking speed per language (1.0 = provider default, which suits the Riyaa
# voice in every language). Override with VAANISHIELD_TTS_SPEED_EN_IN / _HI_IN / _KN_IN.
DEFAULT_TTS_SPEED = {"en-IN": 1.0, "hi-IN": 1.0, "kn-IN": 1.0}

# Timbre model and audio rate. timbre-v3.0 carries the Riyaa voice, which
# speaks English, Hindi and Kannada. 24 kHz is plenty for speech and halves the
# file the browser has to download. Override with VAANISHIELD_TIMBRE_MODEL and
# VAANISHIELD_TTS_SAMPLE_RATE.
DEFAULT_TIMBRE_MODEL = "timbre-v3.0"
DEFAULT_TTS_SAMPLE_RATE = 24000


def timbre_model():
    return os.getenv("VAANISHIELD_TIMBRE_MODEL", "").strip() or DEFAULT_TIMBRE_MODEL


def tts_sample_rate():
    raw = os.getenv("VAANISHIELD_TTS_SAMPLE_RATE", "").strip()
    return int(raw) if raw in {"16000", "22050", "24000", "44100", "48000"} else DEFAULT_TTS_SAMPLE_RATE


def tts_speed(language):
    default = DEFAULT_TTS_SPEED.get(language, 1.0)
    raw = os.getenv("VAANISHIELD_TTS_SPEED_" + str(language).replace("-", "_").upper(), "")
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if 0.5 <= value <= 1.5 else default


def synthesize_speech_v25(text, language="en-IN", voice="Riyaa"):
    """Return raw WAV bytes from the Timbre REST endpoint (model from timbre_model())."""
    if not text or not text.strip():
        raise ValueError("Speech text cannot be empty.")

    payload = {
        "text": text,
        "voice": voice,
        "model": timbre_model(),
        "language": language,
        "language_code": language,
        "lang": language,
        "speed": tts_speed(language),
        "audio_config": {
            "sample_rate": tts_sample_rate(),
            "num_channels": 1,
            "sample_width": 2,
            "encoding": "linear_pcm",
            "container": "wav",
        },
    }
    response = _SESSION.post(
        TIMBRE_V25_URL,
        headers=_get_headers(json_content=True),
        json=payload,
        timeout=60,
    )
    response.raise_for_status()
    return response.content
