"""Voice ID: in voice chat, Vaani only answers the customer's own voice.

The customer reads three short sentences once. Each recording becomes a
256-number voice fingerprint (a speaker embedding from the WeSpeaker ResNet34
model, ``models/speaker/voxceleb_resnet34_LM.onnx``; fetch it with
``python -m scripts.download_speaker_model``). Only fingerprints are stored,
never the recordings. In voice chat every clip is fingerprinted the same way
and compared with the customer's (cosine similarity); a clip from someone else
is dropped before speech recognition, so Vaani keeps listening instead of
answering them.

Everything degrades to "allow": no model, no profile, or audio too short to
judge never blocks the customer.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

MODEL_PATH = Path(os.getenv(
    "VAANISHIELD_SPEAKER_MODEL",
    str(Path(__file__).resolve().parents[1] / "models" / "speaker" / "voxceleb_resnet34_LM.onnx"),
))
MODEL_NAME = "wespeaker-voxceleb-resnet34-LM"
SAMPLE_RATE = 16000
SAMPLES_REQUIRED = 3
MAX_SAMPLES = 6
MIN_ENROLL_SECONDS = 1.5
# Under this much speech a fingerprint is too noisy to judge ("yes", "no"), so
# the clip is allowed and the other noise checks decide.
MIN_CHECK_SECONDS = 0.8
# Measured: same voice 0.66-0.70, different voices 0.20-0.36 (clean audio).
# A real microphone scores a little lower for the same person, hence 0.40.
DEFAULT_THRESHOLD = 0.40
SHORT_CLIP_SECONDS = 1.5
SHORT_CLIP_RELIEF = 0.08          # 0.8-1.5 s clips give noisier fingerprints

ENROLL_SENTENCES = (
    "Hey Vaani, what is my savings account balance today?",
    "ನನ್ನ last five transactions ತೋರಿಸು, ಏನಾದರೂ suspicious ಇದೆಯಾ ನೋಡು.",
    "Please pay my electricity bill and send five hundred rupees to my friend.",
)

_session = None
_session_lock = threading.Lock()


def threshold() -> float:
    try:
        return float(os.getenv("VAANISHIELD_SPEAKER_THRESHOLD", DEFAULT_THRESHOLD))
    except ValueError:
        return DEFAULT_THRESHOLD


def available() -> bool:
    if not MODEL_PATH.is_file():
        return False
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


def _model():
    global _session
    with _session_lock:
        if _session is None:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            _session = ort.InferenceSession(str(MODEL_PATH), options, providers=["CPUExecutionProvider"])
        return _session


# --------------------------------------------------------------------- audio
def read_audio(source) -> tuple[np.ndarray, int]:
    """Mono float samples in [-1, 1] and the sample rate, from a WAV path or bytes."""
    import io

    import soundfile as sf

    data, rate = sf.read(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else str(source),
                         dtype="float32", always_2d=True)
    return data.mean(axis=1), int(rate)


def resample(samples: np.ndarray, rate: int, target: int = SAMPLE_RATE) -> np.ndarray:
    """Low-pass then interpolate (numpy only; plenty for 16 kHz speech features)."""
    if rate == target or samples.size == 0:
        return samples.astype(np.float32)
    if rate > target:
        cutoff = 0.45 * target / rate                      # fraction of the input sample rate
        taps = np.arange(-64, 65)
        kernel = 2 * cutoff * np.sinc(2 * cutoff * taps) * np.hamming(taps.size)
        samples = np.convolve(samples, kernel / kernel.sum(), mode="same")
    duration = samples.size / rate
    positions = np.arange(int(duration * target)) / target * rate
    return np.interp(positions, np.arange(samples.size), samples).astype(np.float32)


def voiced_only(samples: np.ndarray, rate: int = SAMPLE_RATE) -> np.ndarray:
    """Keep the speech, drop the silence around and between words (it carries no voice)."""
    frame = rate * 30 // 1000
    count = samples.size // frame
    if count == 0:
        return samples
    frames = samples[: count * frame].reshape(count, frame)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    floor = np.percentile(rms, 20)
    keep = rms > max(floor * 3.0, rms.max() * 0.05, 1e-4)
    # Pad each voiced stretch by one frame so word edges stay.
    keep = keep | np.roll(keep, 1) | np.roll(keep, -1)
    return frames[keep].reshape(-1) if keep.any() else samples


def _mel_banks(num_bins: int = 80, nfft: int = 512, rate: int = SAMPLE_RATE,
               low: float = 20.0, high: float | None = None) -> np.ndarray:
    """Kaldi-style triangular mel filters (as used to train WeSpeaker models)."""
    high = high or rate / 2
    mel = lambda f: 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)  # noqa: E731
    low_mel, high_mel = mel(low), mel(high)
    delta = (high_mel - low_mel) / (num_bins + 1)
    fft_mel = mel(np.arange(nfft // 2 + 1) * rate / nfft)
    banks = np.zeros((num_bins, nfft // 2 + 1), dtype=np.float64)
    for i in range(num_bins):
        left, center, right = low_mel + i * delta, low_mel + (i + 1) * delta, low_mel + (i + 2) * delta
        up = (fft_mel - left) / (center - left)
        down = (right - fft_mel) / (right - center)
        banks[i] = np.maximum(0.0, np.minimum(up, down))
    return banks


_BANKS = _mel_banks()


def fbank(samples: np.ndarray) -> np.ndarray:
    """80-dim log mel filterbank, 25 ms frames every 10 ms, mean-normalised (Kaldi compatible)."""
    x = samples.astype(np.float64) * 32768.0
    length, shift = 400, 160
    count = 1 + (x.size - length) // shift
    if count <= 0:
        return np.zeros((0, 80), dtype=np.float32)
    index = np.arange(length)[None, :] + shift * np.arange(count)[:, None]
    frames = x[index]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames = np.concatenate([frames[:, :1] * (1 - 0.97), frames[:, 1:] - 0.97 * frames[:, :-1]], axis=1)
    window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(length) / (length - 1))) ** 0.85
    power = np.abs(np.fft.rfft(frames * window, n=512)) ** 2
    feats = np.log(np.maximum(power @ _BANKS.T, np.finfo(np.float32).eps))
    return (feats - feats.mean(axis=0)).astype(np.float32)


def fingerprint(source) -> tuple[np.ndarray | None, float]:
    """(unit-length voice fingerprint, seconds of speech) — fingerprint is None when too short."""
    samples, rate = read_audio(source)
    speech = voiced_only(resample(samples, rate))
    seconds = speech.size / SAMPLE_RATE
    if seconds < MIN_CHECK_SECONDS:
        return None, seconds
    feats = fbank(speech)
    embedding = _model().run(None, {"feats": feats[None, :, :]})[0][0].astype(np.float64)
    norm = np.linalg.norm(embedding)
    return (embedding / norm if norm else None), seconds


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) or 1.0))


# ------------------------------------------------------------------- storage
def _connection():
    from services import database

    conn = database.get_connection()
    conn.execute(
        """CREATE TABLE IF NOT EXISTS voice_profiles (
               customer_key TEXT PRIMARY KEY,
               samples_json TEXT NOT NULL,
               model TEXT NOT NULL,
               created_at TEXT NOT NULL,
               updated_at TEXT NOT NULL)"""
    )
    return conn


def _load(customer_key: str) -> list[np.ndarray]:
    conn = _connection()
    try:
        row = conn.execute("SELECT samples_json, model FROM voice_profiles WHERE customer_key = ?",
                           (customer_key,)).fetchone()
    finally:
        conn.close()
    if not row or row[1] != MODEL_NAME:
        return []
    return [np.asarray(sample, dtype=np.float64) for sample in json.loads(row[0])]


def _save(customer_key: str, samples: list[np.ndarray]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps([[round(float(v), 6) for v in sample] for sample in samples])
    conn = _connection()
    try:
        conn.execute(
            """INSERT INTO voice_profiles (customer_key, samples_json, model, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(customer_key) DO UPDATE SET samples_json = excluded.samples_json,
                   model = excluded.model, updated_at = excluded.updated_at""",
            (customer_key, payload, MODEL_NAME, now, now),
        )
        conn.commit()
    finally:
        conn.close()


def _profile(samples: list[np.ndarray]) -> np.ndarray:
    mean = np.mean(samples, axis=0)
    return mean / (np.linalg.norm(mean) or 1.0)


def status(customer_key: str) -> dict:
    samples = _load(customer_key) if available() else []
    return {"available": available(), "samples": len(samples), "required": SAMPLES_REQUIRED,
            "enrolled": len(samples) >= SAMPLES_REQUIRED, "sentences": list(ENROLL_SENTENCES)}


class EnrollmentError(ValueError):
    pass


def enroll(customer_key: str, audio: bytes) -> dict:
    """Add one recording to the customer's voice ID."""
    if not available():
        raise EnrollmentError("Voice ID is not available on this server.")
    try:
        embedding, seconds = fingerprint(audio)
    except Exception as exc:  # noqa: BLE001 - unreadable audio
        raise EnrollmentError("That recording could not be read. Please record it again.") from exc
    if embedding is None or seconds < MIN_ENROLL_SECONDS:
        raise EnrollmentError("That was too short. Please read the whole sentence.")
    samples = _load(customer_key)
    if len(samples) >= SAMPLES_REQUIRED:
        # A clearly different voice must not quietly join an existing voice ID.
        if similarity(_profile(samples), embedding) < threshold():
            raise EnrollmentError("That doesn't sound like the voice already saved. Remove your voice ID to start over.")
    samples = (samples + [embedding])[-MAX_SAMPLES:]
    _save(customer_key, samples)
    return status(customer_key)


def delete(customer_key: str) -> dict:
    conn = _connection()
    try:
        conn.execute("DELETE FROM voice_profiles WHERE customer_key = ?", (customer_key,))
        conn.commit()
    finally:
        conn.close()
    return status(customer_key)


def is_customer(customer_key: str, path) -> tuple[bool, float | None]:
    """(allowed, score). Allowed unless a saved voice ID clearly does not match."""
    if not available():
        return True, None
    samples = _load(customer_key)
    if len(samples) < SAMPLES_REQUIRED:
        return True, None
    try:
        embedding, seconds = fingerprint(path)
    except Exception:  # noqa: BLE001 - never block the customer on a processing problem
        logger.info("speaker_check_failed", exc_info=True)
        return True, None
    if embedding is None:
        return True, None                     # too little speech to judge; other checks still apply
    score = similarity(_profile(samples), embedding)
    bar = threshold() - (SHORT_CLIP_RELIEF if seconds < SHORT_CLIP_SECONDS else 0.0)
    return score >= bar, round(score, 3)
