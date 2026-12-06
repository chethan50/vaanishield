"""Speech provider adapters implementing provider-neutral interfaces."""

import logging
import os
from pathlib import Path
import re
import wave
from uuid import UUID, uuid4

import requests

from backend.api_models import SpeechOutput
from services import gnani_speech
from services.gnani_speech import PrismaTranscriptionError
from services.speech_interfaces import (
    AudioUploadUnavailable,
    InputProcessingUnavailable,
    OutputProcessingUnavailable,
    Transcription,
)
from services.speech_storage import (
    AudioUploadError,
    UnsupportedAudioFormatError,
    consume_audio_upload,
    register_speech_artifact,
)
from services.prisma_config import PrismaConfigurationError, get_prisma_request_settings

logger = logging.getLogger(__name__)


class GroqWhisperTranscriber:
    """English transcription through Groq's official Whisper API."""

    MODEL = "whisper-large-v3"
    LANGUAGE = "en"
    SUPPORTED_SUFFIXES = frozenset({".wav", ".mp3", ".ogg", ".webm"})

    def __init__(self, *, api_key: str | None = None, client=None):
        # Defer SDK import/client construction until a speech request is made.
        self._api_key = api_key if api_key is not None else os.getenv("GROQ_API_KEY", "")
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        if not self._api_key.strip():
            logger.warning("Groq Whisper transcription unavailable (credentials_not_configured)")
            raise InputProcessingUnavailable(
                "Speech recognition is not configured. Ask the administrator to check Groq settings.",
                code="SPEECH_NOT_CONFIGURED",
            )
        try:
            from groq import Groq

            self._client = Groq(api_key=self._api_key)
            return self._client
        except InputProcessingUnavailable:
            raise
        except Exception as exc:
            # Never include SDK exception text, which can carry request details.
            logger.warning("Groq Whisper client initialization failed (%s)", type(exc).__name__)
            raise InputProcessingUnavailable(
                "Speech recognition is unavailable right now.", code="SPEECH_PROVIDER_ERROR"
            ) from None

    def transcribe(self, principal, audio_upload_id: UUID, language_hint: str):
        try:
            with consume_audio_upload(principal, audio_upload_id) as path:
                if Path(path).suffix.lower() not in self.SUPPORTED_SUFFIXES:
                    raise UnsupportedAudioFormatError("Unsupported or invalid audio format.")
                client = self._get_client()
                with Path(path).open("rb") as audio_file:
                    result = client.audio.transcriptions.create(
                        file=(Path(path).name, audio_file.read()),
                        model=self.MODEL,
                        language=self.LANGUAGE,
                        response_format="json",
                    )
            transcript = result.get("text") if isinstance(result, dict) else getattr(result, "text", None)
            if not isinstance(transcript, str) or not transcript.strip():
                raise InputProcessingUnavailable(
                    "Speech transcription returned no transcript.", code="EMPTY_TRANSCRIPT"
                )
            return Transcription(text=transcript.strip(), languages=("en-IN",))
        except AudioUploadError as exc:
            logger.warning("Groq Whisper audio unavailable (%s)", type(exc).__name__)
            raise AudioUploadUnavailable(
                "Audio upload is unavailable, expired, or unsupported.",
                code="AUDIO_UPLOAD_UNAVAILABLE",
            ) from None
        except InputProcessingUnavailable:
            raise
        except Exception as exc:
            # Do not log exception text, audio metadata, or provider response data.
            logger.warning("Groq Whisper transcription failed (%s)", type(exc).__name__)
            raise InputProcessingUnavailable(
                "Speech recognition could not process the recording. Please try again later.",
                code="SPEECH_PROVIDER_ERROR",
            ) from None


def create_speech_transcriber():
    """Select speech recognition independently from the LLM provider."""
    provider = os.getenv("VAANISHIELD_STT_PROVIDER", "prisma").strip().casefold()
    if provider == "groq":
        return GroqWhisperTranscriber()
    if provider == "prisma":
        return GnaniPrismaTranscriber()
    raise ValueError("VAANISHIELD_STT_PROVIDER must be 'prisma' or 'groq'.")


def customer_voice(principal, path) -> bool:
    """True unless the customer's saved voice ID clearly does not match this clip."""
    customer_key = getattr(principal, "customer_key", None)
    if not customer_key:
        return True
    try:
        from services import speaker_verification

        allowed, score = speaker_verification.is_customer(str(customer_key), path)
    except Exception:  # noqa: BLE001 - voice ID must never block the customer
        logger.info("speaker_check_unavailable", exc_info=True)
        return True
    if score is not None:
        logger.info("speaker_check score=%s allowed=%s", score, allowed)
        try:
            from services.vaani_agent import latency as _latency

            _latency.write({"event": "speaker_check", "score": score, "allowed": allowed})
        except Exception:  # noqa: BLE001
            pass
    return allowed


class GnaniPrismaTranscriber:
    """Call the existing Prisma wrapper and retain only safe transcript data."""

    SUPPORTED_SUFFIXES = frozenset({".wav", ".mp3", ".ogg", ".flac", ".aac", ".m4a"})
    checks_customer_voice = True   # accepts hands_free=True (voice ID check)

    def transcribe(self, principal, audio_upload_id: UUID, language_hint: str, *, hands_free: bool = False):
        if not gnani_speech.API_KEY or gnani_speech.API_KEY.casefold().startswith("replace_with"):
            logger.warning("Prisma transcription unavailable (credentials_not_configured)")
            raise InputProcessingUnavailable(
                "Speech recognition is not configured. Ask the administrator to check Gnani settings.",
                code="SPEECH_NOT_CONFIGURED",
            )
        stage = "audio_storage"
        try:
            with consume_audio_upload(principal, audio_upload_id) as path:
                stage = "file_validation"
                if Path(path).suffix.lower() not in self.SUPPORTED_SUFFIXES:
                    raise UnsupportedAudioFormatError("Unsupported or invalid audio format.")
                heard = voiced_ms(path)
                if heard is not None and heard < MIN_VOICED_MS:
                    # Nothing but room noise: never let the recogniser guess words from it.
                    logger.info("prisma_skipped_no_speech voiced_ms=%s", heard)
                    raise InputProcessingUnavailable("No speech was heard.", code="EMPTY_TRANSCRIPT")
                if hands_free and not customer_voice(principal, path):
                    # Someone else is talking near the microphone: keep listening for the customer.
                    raise InputProcessingUnavailable("No speech was heard.", code="EMPTY_TRANSCRIPT")
                stage = "request_configuration"
                settings = get_prisma_request_settings()
                stage = "provider_request"
                result = gnani_speech.transcribe_audio(
                    path,
                    language_code=settings.language_code_for(language_hint),
                    output_mode=settings.output_mode,
                    keyterms=settings.keyterms,
                    topic=settings.topic,
                    speaker_names=settings.speaker_names,
                )
                if language_hint == "auto" and hindi_written_in_kannada(result.get("transcript") or ""):
                    # Hindi speech came back in Kannada letters: transcribe it again as Hindi.
                    try:
                        retry = gnani_speech.transcribe_audio(
                            path,
                            language_code="hi-IN",
                            output_mode=settings.output_mode,
                            keyterms=settings.keyterms,
                            topic=settings.topic,
                            speaker_names=settings.speaker_names,
                        )
                        if str(retry.get("transcript") or "").strip():
                            logger.info("prisma_transcription_retried_as_hindi")
                            result = retry
                    except Exception:  # noqa: BLE001 - keep the first transcript
                        logger.info("prisma_hindi_retry_failed", exc_info=True)
                transcript = result.get("transcript")
                if isinstance(transcript, str) and is_non_speech_transcript(transcript):
                    logger.info("prisma_non_speech_transcript_dropped")
                    raise InputProcessingUnavailable("No speech was heard.", code="EMPTY_TRANSCRIPT")
                if isinstance(transcript, str) and keyterm_only(transcript, settings.keyterms):
                    # "UPI" / "KYC" alone is what keyterm biasing makes of background chatter.
                    # Ask again without the hints: real speech still says it, noise does not.
                    try:
                        plain = gnani_speech.transcribe_audio(
                            path,
                            language_code=settings.language_code_for(language_hint),
                            output_mode=settings.output_mode,
                        )
                        plain_text = str(plain.get("transcript") or "")
                    except Exception:  # noqa: BLE001 - the check must never lose a real answer
                        logger.info("prisma_keyterm_check_failed", exc_info=True)
                        plain_text = transcript
                    if not same_keyterm_heard(transcript, plain_text):
                        logger.info("prisma_keyterm_only_transcript_dropped")
                        raise InputProcessingUnavailable("No speech was heard.", code="EMPTY_TRANSCRIPT")
            stage = "response_projection"
            transcript = result.get("transcript")
            if not isinstance(transcript, str) or not transcript.strip():
                raise InputProcessingUnavailable(
                    "Speech transcription returned no transcript.",
                    code="EMPTY_TRANSCRIPT",
                )
            raw = result.get("raw_response")
            raw = raw if isinstance(raw, dict) else {}
            reported = raw.get(
                "detected_language_code",
                raw.get("detected_languages", raw.get("languages", [])),
            )
            if isinstance(reported, str):
                reported = [reported]
            supported = {"kn-IN", "en-IN", "hi-IN"}
            languages = []
            if isinstance(reported, (list, tuple)):
                for item in reported:
                    code = item.get("language", item.get("code")) if isinstance(item, dict) else item
                    if code in supported and code not in languages:
                        languages.append(code)
            clean_text = transcript.strip()
            kn_chars = sum(1 for c in clean_text if 0x0C80 <= ord(c) <= 0x0CFF)
            hi_chars = sum(1 for c in clean_text if 0x0900 <= ord(c) <= 0x097F)
            en_chars = sum(1 for c in clean_text if c.isascii() and c.isalpha())
            if en_chars >= 4 and hi_chars == 0 and kn_chars == 0:
                words = set(re.findall(r"[a-z]+", clean_text.casefold()))
                hi_words = len(words & {
                    "mera", "meri", "mere", "mein", "maine", "hai", "hain", "kitna", "kya",
                    "dikhao", "batao", "kripya", "mujhe", "ka", "ki", "ke", "ko", "nahi",
                    "mahine", "pichle", "kharch", "kharcha", "paisa", "paise", "bachat",
                })
                kn_words = len(words & {
                    "nanna", "nandu", "nimma", "alli", "ide", "beku", "eshtu", "yenu",
                    "helri", "torisi", "thorisi", "torisu", "helu", "maadi", "madi", "ge",
                    "inda", "madidini", "agide", "aagide", "agilla", "aagilla", "kharchu",
                    "tingalu", "kaleda", "hindina",
                })
                if hi_words < 2 and kn_words < 2:
                    if "en-IN" not in languages:
                        languages.insert(0, "en-IN")
                    if "hi-IN" in languages and len(languages) > 1:
                        languages.remove("hi-IN")
                elif hi_words >= 2 and hi_words > kn_words and "hi-IN" not in languages:
                    languages.insert(0, "hi-IN")
                elif kn_words >= 2 and kn_words > hi_words and "kn-IN" not in languages:
                    languages.insert(0, "kn-IN")
            elif hi_chars >= 4 and "hi-IN" not in languages:
                languages.insert(0, "hi-IN")
            elif kn_chars >= 4 and "kn-IN" not in languages:
                languages.insert(0, "kn-IN")
            if not languages:
                languages = ["en-IN"]
            # Raw provider payloads and diagnostics are intentionally discarded.
            return Transcription(
                text=transcript.strip(),
                languages=tuple(languages),
                is_code_mixed=bool(raw.get("is_code_mixed", False)),
            )
        except PrismaTranscriptionError as exc:
            logger.warning("Prisma transcription failed stage=%s http_status=%s category=%s",
                           exc.stage, exc.http_status or "unknown", exc.category)
            messages = {
                "invalid_audio": ("The recording is invalid or incomplete. Please record your question again.", "SPEECH_INVALID_AUDIO"),
                "audio_unavailable": ("The recording is unavailable. Please record your question again.", "AUDIO_UPLOAD_UNAVAILABLE"),
                "empty_transcript": ("No speech was recognized. Please record your question again.", "EMPTY_TRANSCRIPT"),
                "credentials_rejected": ("Speech recognition credentials were rejected. Ask the administrator to check Gnani settings.", "SPEECH_CREDENTIALS_REJECTED"),
                "rate_limited": ("Speech recognition is temporarily rate limited. Please record again shortly.", "SPEECH_RATE_LIMITED"),
            }
            message, code = messages.get(exc.category, (
                "Speech recognition could not transcribe this recording. Please record again; if this continues, check provider status.",
                "SPEECH_PROVIDER_ERROR"))
            raise InputProcessingUnavailable(message, code=code) from None
        except PrismaConfigurationError:
            logger.warning("Prisma transcription unavailable (configuration_invalid)")
            raise InputProcessingUnavailable(
                "Prisma speech recognition configuration is invalid.",
                code="PRISMA_CONFIGURATION_INVALID",
            ) from None
        except UnsupportedAudioFormatError:
            logger.warning("Prisma transcription unavailable (unsupported_audio_format)")
            raise InputProcessingUnavailable(
                "Prisma does not support this audio format. Use WAV, MP3, OGG, FLAC, AAC, or M4A.",
                code="UNSUPPORTED_AUDIO_FORMAT",
            ) from None
        except AudioUploadError:
            raise AudioUploadUnavailable(
                "Audio upload is unavailable or expired.", code="AUDIO_UPLOAD_UNAVAILABLE"
            ) from None
        except InputProcessingUnavailable:
            raise
        except requests.Timeout:
            logger.warning("Prisma transcription failed (timeout) stage=provider_request category=timeout")
            raise InputProcessingUnavailable(
                "Speech recognition timed out. Please try again.", code="SPEECH_TIMEOUT"
            ) from None
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning("Prisma transcription failed (http_status=%s) stage=provider_request category=http_error", status or "unknown")
            if status in {401, 403}:
                message, code = "Speech recognition credentials were rejected. Ask the administrator to check Gnani settings.", "SPEECH_CREDENTIALS_REJECTED"
            elif status == 429:
                message, code = "Speech recognition is temporarily rate limited. Please try again shortly.", "SPEECH_RATE_LIMITED"
            else:
                message, code = "Speech recognition provider returned an error. Please try again later.", "SPEECH_PROVIDER_ERROR"
            raise InputProcessingUnavailable(message, code=code) from None
        except requests.ConnectionError:
            logger.warning("Prisma transcription failed (connection_error) stage=provider_request category=connection_error")
            raise InputProcessingUnavailable(
                "Speech recognition could not connect to its provider. Please try again later.",
                code="SPEECH_CONNECTION_ERROR",
            ) from None
        except Exception as exc:
            logger.warning("Prisma transcription failed (%s) stage=%s http_status=unknown category=unexpected_exception",
                           type(exc).__name__, stage)
            raise InputProcessingUnavailable(
                "Speech recognition could not process the recording. Check Gnani configuration or try again later.",
                code="SPEECH_PROVIDER_ERROR",
            ) from None


_HINDI_FUNCTION_WORDS = frozenset({
    "mera", "meri", "mere", "mujhe", "muje", "hai", "hain", "kya", "kyaa", "ki", "ka", "ke", "ko", "se",
    "mein", "abhi", "mahine", "mahina", "is", "yah", "yeh", "karo", "kar", "do", "bhar", "nahi", "nahin",
    "aur", "kitna", "kitni", "batao", "dikhao", "paise", "bhi", "tha", "hum", "aap", "apna", "apni", "chahiye",
})


def hindi_written_in_kannada(text: str) -> bool:
    """True when a transcript in Kannada script is really Hindi speech.

    With automatic language detection the speech provider sometimes writes Hindi
    in Kannada letters ("ಮೇರೆ personal loan ಕಿ ಈಸ್ ಮಹಿನೆ ಕಾ EMI"), which the
    agent then misreads. Kannada words read aloud in English letters rarely
    match Hindi function words, so several matches is a reliable signal.
    """
    from services.vaani_agent.translit import to_latin

    words = [w for w in re.findall(r"[ಀ-೿]+", text or "")]
    if len(words) < 3:
        return False
    hits = sum(1 for w in words if to_latin(w).casefold() in _HINDI_FUNCTION_WORDS)
    return hits >= 3 and hits * 3 >= len(words)


class GnaniTimbreSynthesizer:
    """Use the existing Timbre wrapper and return an authenticated audio URL."""

    VOICE_ENV = {
        "en-IN": "VAANISHIELD_TIMBRE_VOICE_EN_IN",
        "hi-IN": "VAANISHIELD_TIMBRE_VOICE_HI_IN",
    }

    def _voice_for_language(self, language: str) -> str:
        if language == "kn-IN":
            # Shivani is the voice already used by the legacy speech route.
            voice = os.getenv("VAANISHIELD_TIMBRE_VOICE_KN_IN", "Shivani").strip()
            if not voice or voice.casefold().startswith("replace_with"):
                raise OutputProcessingUnavailable(
                    "Speech output is not configured for the selected language."
                )
            return voice
        env_name = self.VOICE_ENV.get(language)
        if env_name is None:
            raise OutputProcessingUnavailable(
                "Speech output is unavailable for the selected language."
            )
        voice = os.getenv(env_name, "").strip()
        if not voice or voice.casefold().startswith("replace_with"):
            raise OutputProcessingUnavailable(
                "Speech output is not configured for the selected language."
            )
        return voice

    def synthesize(self, principal, text: str, language: str) -> SpeechOutput:
        voice = self._voice_for_language(language)
        filename = f"assistant_{uuid4().hex}.wav"
        result = None
        output_path = None
        artifact_registered = False
        try:
            result = gnani_speech.synthesize_speech(
                text,
                language=language,
                voice=voice,
                filename=filename,
            )
            output_path = Path(result["audio_path"])
            allowed_root = Path(gnani_speech.AUDIO_DIR).resolve()
            if output_path.resolve().parent != allowed_root:
                raise OutputProcessingUnavailable(
                    "Generated speech output is unavailable."
                )
            artifact_id, expires_at = register_speech_artifact(
                principal,
                output_path,
                allowed_root,
                media_type="audio/wav",
                language=language,
            )
            artifact_registered = True
            return SpeechOutput(
                audio_url=f"/api/v1/voice/responses/{artifact_id}",
                media_type="audio/wav",
                language=language,
                expires_at=expires_at,
            )
        except OutputProcessingUnavailable:
            raise
        except Exception:
            raise OutputProcessingUnavailable(
                "Speech output is unavailable right now."
            ) from None
        finally:
            # If artifact registration did not succeed, remove the generated WAV.
            if output_path is not None and result is not None:
                try:
                    if output_path.exists() and output_path.name == filename:
                        if output_path.resolve().parent == Path(gnani_speech.AUDIO_DIR).resolve():
                            if not artifact_registered:
                                output_path.unlink(missing_ok=True)
                except OSError:
                    pass


MIN_VOICED_MS = 250
_VAD_FRAME_MS = 30

# Words speech recognition writes when it hears no words at all.
_NON_SPEECH = frozenset({"silent", "silence", "noise", "background noise", "music", "applause", "inaudible",
                         "no speech", "blank", "laughter", "laughs", "cough", "breathing", "static"})
# Filler words allowed around a keyterm in a keyterm-only transcript ("UPI payment.").
_KEYTERM_FILLER = frozenset({"payment", "payments", "transfer", "the", "a", "my", "and", "uh", "um", "hmm"})


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", (text or "").casefold())


def is_non_speech_transcript(text: str) -> bool:
    """'Silent.', '[noise]', '(music)': the recogniser describing sound, not words someone said."""
    stripped = re.sub(r"[\[\]().!?,*_\-\s]+", " ", (text or "").casefold()).strip()
    return stripped in _NON_SPEECH


def keyterm_only(text: str, keyterms) -> bool:
    """A short transcript made only of biasing keyterms (plus filler), e.g. 'UPI', 'KYC', 'UPI payment.'."""
    words = _words(text)
    if not words or len(words) > 3:
        return False
    # Only one-word keyterms (UPI, KYC, EMI, loan...) get invented from noise; phrases such as
    # "account balance" are real requests and must not cost an extra check.
    vocab = {term.casefold() for term in (keyterms or ()) if len(_words(term)) == 1}
    return any(w in vocab for w in words) and all(w in vocab or w in _KEYTERM_FILLER for w in words)


def same_keyterm_heard(biased: str, plain: str) -> bool:
    """The unbiased transcript still contains a keyterm word from the biased one."""
    squashed = re.sub(r"[\W_]+", "", (plain or "").casefold())   # "U.P.I." -> "upi"
    return any(w in squashed for w in _words(biased) if w not in _KEYTERM_FILLER and len(w) >= 2)


def voiced_ms(path) -> int | None:
    """How many milliseconds of a 16-bit WAV sound like someone speaking.

    In voice chat the microphone opens by itself, so a recording can hold only
    room noise. Speech recognition then "hears" one of its banking keyterms
    ("UPI", "No.") in that noise. A frame counts as voiced when it is clearly
    louder than the recording's own noise floor, and a voiced stretch must last
    at least 120 ms (a click or a bump does not). Returns None when the audio
    cannot be measured, or is exact digital silence (generated audio, not a mic).
    """
    try:
        import numpy as np

        with wave.open(str(path), "rb") as recording:
            if recording.getsampwidth() != 2:
                return None
            channels, rate = recording.getnchannels(), recording.getframerate()
            pcm = recording.readframes(recording.getnframes())
    except Exception:  # noqa: BLE001 - unmeasurable audio goes to the provider as before
        return None
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2")[::max(1, channels)].astype(np.float32) / 32768.0
    frame = max(1, rate * _VAD_FRAME_MS // 1000)
    count = len(samples) // frame
    if count == 0 or not np.any(samples):
        return None
    rms = np.sqrt(np.mean(samples[: count * frame].reshape(count, frame) ** 2, axis=1))
    floor = float(np.percentile(rms, 20))
    voiced = rms > max(0.02, floor * 3.0)
    longest = run = 0
    for flag in voiced:
        run = run + 1 if flag else 0
        longest = max(longest, run)
    if longest * _VAD_FRAME_MS < 120:
        return 0
    return int(voiced.sum()) * _VAD_FRAME_MS


class GnaniTimbreV25Synthesizer:
    """Synchronous Timbre WAV synthesis through the official REST wrapper."""

    MODEL = gnani_speech.DEFAULT_TIMBRE_MODEL
    AUDIO_FORMAT = "audio/wav"
    DEFAULT_VOICES = {
        "en-IN": "Kaveri",
        "hi-IN": "Nalini",
        "kn-IN": "Kavin",
    }
    SUPPORTED_VOICES = {
        "en-IN": frozenset({"Kaveri", "Trupti", "Devika", "Pranav", "Shlok", "Girish"}),
        "hi-IN": frozenset({
            "Nalini", "Bhavna", "Yashvi", "Urmila", "Jwala", "Chitra", "Ambuja",
            "Deepak", "Roopesh", "Vikrant", "Hemraj", "Jalaj", "Omkar",
        }),
        "kn-IN": frozenset({"Saanvi", "Kavin"}),
    }
    VOICE_ENV = {
        "en-IN": "VAANISHIELD_TIMBRE_VOICE_EN_IN",
        "hi-IN": "VAANISHIELD_TIMBRE_VOICE_HI_IN",
        "kn-IN": "VAANISHIELD_TIMBRE_VOICE_KN_IN",
    }

    # One voice for every language. Riyaa (timbre-v3.0; shown as "Riya" in the Gnani console) speaks English, Hindi
    # and Kannada, so Vaani sounds like the same person whatever the language.
    # Set VAANISHIELD_TIMBRE_VOICE to another multilingual voice, or to an empty
    # value to go back to the per-language voices below.
    SINGLE_VOICE_ENV = "VAANISHIELD_TIMBRE_VOICE"
    DEFAULT_SINGLE_VOICE = "Riyaa"

    def _voice_for_language(self, language: str) -> str:
        default = self.DEFAULT_VOICES.get(language)
        if default is None:
            raise OutputProcessingUnavailable(
                "Timbre speech output is unavailable for the selected language.",
                code="UNSUPPORTED_TTS_LANGUAGE",
            )
        single = os.getenv(self.SINGLE_VOICE_ENV, self.DEFAULT_SINGLE_VOICE).strip()
        if single and not single.casefold().startswith("replace_with"):
            if not re.fullmatch(r"[A-Za-z][A-Za-z _-]{1,40}", single):
                raise OutputProcessingUnavailable(
                    "Timbre speech output is not configured with a supported voice.",
                    code="UNSUPPORTED_TTS_VOICE",
                )
            return single
        configured = os.getenv(self.VOICE_ENV[language], "").strip()
        voice = default if not configured or configured.casefold().startswith("replace_with") else configured
        if voice not in self.SUPPORTED_VOICES[language]:
            raise OutputProcessingUnavailable(
                "Timbre speech output is not configured with a supported voice.",
                code="UNSUPPORTED_TTS_VOICE",
            )
        return voice

    def synthesize(self, principal, text: str, language: str) -> SpeechOutput:
        # Validate text language to ensure text script matches target TTS language
        kn_chars = sum(1 for c in text if 0x0C80 <= ord(c) <= 0x0CFF)
        hi_chars = sum(1 for c in text if 0x0900 <= ord(c) <= 0x097F)
        en_chars = sum(1 for c in text if c.isascii() and c.isalpha())
        
        target_lang = language
        if hi_chars >= 5 and hi_chars > en_chars:
            target_lang = "hi-IN"
        elif kn_chars >= 5 and kn_chars > en_chars:
            target_lang = "kn-IN"
        elif en_chars >= 5 and hi_chars == 0 and kn_chars == 0 and language in {"hi-IN", "kn-IN"}:
            words = set(re.findall(r"[a-z]+", text.casefold()))
            indic_words = len(words & {
                "hai", "hain", "aap", "mera", "meri", "mere", "kripya", "kijiye", "batao",
                "dikhao", "nahi", "mahine", "kharch", "khata", "paisa", "paise", "bachat",
                "nanna", "nandu", "nimma", "ide", "beku", "eshtu", "maadi", "madidini",
                "aagide", "agide", "agilla", "aagilla", "torisi", "helu", "kharchu", "tingalu",
            })
            if indic_words < 2:
                # English text must not be spoken with a non-English voice
                target_lang = "en-IN"

        voice = self._voice_for_language(target_lang)
        if not gnani_speech.API_KEY or gnani_speech.API_KEY.casefold().startswith("replace_with"):
            logger.warning("Timbre v2.5 synthesis unavailable (credentials_not_configured)")
            raise OutputProcessingUnavailable(
                "Speech output is not configured. Ask the administrator to check Gnani settings.",
                code="TTS_NOT_CONFIGURED",
            )

        filename = f"assistant_{uuid4().hex}.wav"
        audio_path = Path(gnani_speech.AUDIO_DIR) / filename
        artifact_registered = False
        try:
            audio_bytes = gnani_speech.synthesize_speech_v25(text, language=target_lang, voice=voice)
            if (
                not isinstance(audio_bytes, bytes)
                or len(audio_bytes) < 12
                or audio_bytes[:4] != b"RIFF"
                or audio_bytes[8:12] != b"WAVE"
            ):
                raise OutputProcessingUnavailable(
                    "Timbre returned an invalid audio response.", code="TTS_INVALID_AUDIO"
                )
            audio_root = Path(gnani_speech.AUDIO_DIR).resolve()
            audio_root.mkdir(parents=True, exist_ok=True)
            if audio_path.resolve().parent != audio_root:
                raise OutputProcessingUnavailable("Generated speech output is unavailable.")
            audio_path.write_bytes(audio_bytes)
            artifact_id, expires_at = register_speech_artifact(
                principal,
                audio_path,
                audio_root,
                media_type=self.AUDIO_FORMAT,
                language=target_lang,
            )
            artifact_registered = True
            return SpeechOutput(
                audio_url=f"/api/v1/voice/responses/{artifact_id}",
                media_type=self.AUDIO_FORMAT,
                language=target_lang,
                expires_at=expires_at,
            )
        except OutputProcessingUnavailable:
            raise
        except requests.Timeout:
            logger.warning("Timbre v2.5 synthesis failed (timeout)")
            raise OutputProcessingUnavailable(
                "Speech generation timed out. Please try again.", code="TTS_TIMEOUT"
            ) from None
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning("Timbre v2.5 synthesis failed (http_status=%s)", status or "unknown")
            if status in {401, 403}:
                message, code = "Speech output credentials were rejected. Ask the administrator to check Gnani settings.", "TTS_CREDENTIALS_REJECTED"
            elif status == 429:
                message, code = "Speech generation is temporarily rate limited. Please try again shortly.", "TTS_RATE_LIMITED"
            else:
                message, code = "Speech output is unavailable right now.", "TTS_PROVIDER_ERROR"
            raise OutputProcessingUnavailable(message, code=code) from None
        except requests.ConnectionError:
            logger.warning("Timbre v2.5 synthesis failed (connection_error)")
            raise OutputProcessingUnavailable(
                "Speech generation could not connect to its provider. Please try again later.",
                code="TTS_CONNECTION_ERROR",
            ) from None
        except Exception as exc:
            logger.warning("Timbre v2.5 synthesis failed (%s)", type(exc).__name__)
            raise OutputProcessingUnavailable(
                "Speech output is unavailable right now.", code="TTS_PROVIDER_ERROR"
            ) from None
        finally:
            if not artifact_registered:
                try:
                    if audio_path.exists() and audio_path.resolve().parent == Path(gnani_speech.AUDIO_DIR).resolve():
                        audio_path.unlink(missing_ok=True)
                except OSError:
                    pass


def create_speech_synthesizer():
    """Select TTS separately from the STT and LLM providers."""
    provider = os.getenv("VAANISHIELD_TTS_PROVIDER", "gnani").strip().casefold()
    if provider == "gnani":
        return GnaniTimbreV25Synthesizer()
    if provider == "gnani_v3_legacy":
        return GnaniTimbreSynthesizer()
    raise ValueError("VAANISHIELD_TTS_PROVIDER must be 'gnani' or 'gnani_v3_legacy'.")
