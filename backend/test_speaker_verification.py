"""Voice ID: voice chat only answers the customer's own voice. No network calls."""

from contextlib import contextmanager
import io
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
import wave

import numpy as np

from backend.api_models import AssistantTurnRequest
from services import gnani_speech, speaker_verification as sv
from services.speech_adapters import GnaniPrismaTranscriber
from services.speech_interfaces import InputProcessingUnavailable


def tone_wav(seconds=2.0, rate=48000, silence=0.5):
    t = np.arange(int(seconds * rate)) / rate
    voice = 0.3 * np.sin(2 * np.pi * 220 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))
    quiet = np.zeros(int(silence * rate))
    samples = np.concatenate([quiet, voice, quiet])
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(rate)
        out.writeframes((samples * 32767).astype("<i2").tobytes())
    return buffer.getvalue()


def unit(seed):
    vector = np.random.default_rng(seed).normal(size=256)
    return vector / np.linalg.norm(vector)


def near(base, amount, seed):
    vector = base + amount * unit(seed)
    return vector / np.linalg.norm(vector)


class FeatureTests(unittest.TestCase):
    def test_resample_keeps_duration(self):
        samples = np.zeros(48000, dtype=np.float32)
        self.assertEqual(sv.resample(samples, 48000).size, 16000)

    def test_silence_is_trimmed_and_speech_kept(self):
        samples, rate = sv.read_audio(tone_wav(seconds=2.0, silence=1.0))
        speech = sv.voiced_only(sv.resample(samples, rate))
        self.assertAlmostEqual(speech.size / sv.SAMPLE_RATE, 2.0, delta=0.25)

    def test_fbank_is_80_mean_normalised_bins_every_10ms(self):
        feats = sv.fbank(np.random.default_rng(1).normal(size=16000).astype(np.float32) * 0.1)
        self.assertEqual(feats.shape, (98, 80))
        self.assertLess(float(np.abs(feats.mean(axis=0)).max()), 1e-3)

    @unittest.skipUnless(sv.available(), "speaker model not downloaded")
    def test_fingerprint_is_a_unit_vector(self):
        embedding, seconds = sv.fingerprint(tone_wav())
        self.assertEqual(embedding.shape, (256,))
        self.assertAlmostEqual(float(np.linalg.norm(embedding)), 1.0, places=5)
        self.assertGreater(seconds, 1.5)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        db = str(Path(self.tmp.name) / "voice.db")
        self.patches = [
            patch("services.database.get_connection", lambda: sqlite3.connect(db)),
            patch.object(sv, "available", return_value=True),
        ]
        for p in self.patches:
            p.start()
        self.me = unit(1)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _enroll(self, count=3):
        for i in range(count):
            with patch.object(sv, "fingerprint", return_value=(near(self.me, 0.6, 10 + i), 3.0)):
                status = sv.enroll("CUST1", b"wav")
        return status

    def _check(self, embedding, seconds=2.5):
        with patch.object(sv, "fingerprint", return_value=(embedding, seconds)):
            return sv.is_customer("CUST1", "clip.wav")

    def test_no_voice_id_allows_everyone(self):
        self.assertEqual(self._check(unit(99)), (True, None))
        self.assertFalse(sv.status("CUST1")["enrolled"])

    def test_three_sentences_make_a_voice_id(self):
        self.assertFalse(self._enroll(2)["enrolled"])
        status = self._enroll(1)
        self.assertTrue(status["enrolled"])
        self.assertEqual(status["samples"], 3)

    def test_my_voice_is_allowed_and_someone_else_is_not(self):
        self._enroll()
        allowed, score = self._check(near(self.me, 0.7, 50))
        self.assertTrue(allowed, score)
        allowed, score = self._check(unit(77))
        self.assertFalse(allowed, score)

    def test_too_little_speech_is_never_blocked(self):
        self._enroll()
        self.assertEqual(self._check(None, 0.4), (True, None))

    def test_short_clip_gets_a_little_more_room(self):
        self._enroll()
        profile = sv._profile(sv._load("CUST1"))
        # A clip scoring just under the normal bar passes only when it is short.
        other = unit(5) - np.dot(unit(5), profile) * profile
        other /= np.linalg.norm(other)
        score = sv.threshold() - 0.04
        clip = score * profile + np.sqrt(1 - score ** 2) * other
        self.assertFalse(self._check(clip, 2.5)[0])
        self.assertTrue(self._check(clip, 1.0)[0])

    def test_other_voice_cannot_join_a_saved_voice_id(self):
        self._enroll()
        with patch.object(sv, "fingerprint", return_value=(unit(42), 3.0)):
            with self.assertRaises(sv.EnrollmentError):
                sv.enroll("CUST1", b"wav")

    def test_short_enrollment_is_refused(self):
        with patch.object(sv, "fingerprint", return_value=(self.me, 1.0)):
            with self.assertRaises(sv.EnrollmentError):
                sv.enroll("CUST1", b"wav")

    def test_remove_voice_id(self):
        self._enroll()
        self.assertFalse(sv.delete("CUST1")["enrolled"])
        self.assertEqual(self._check(unit(77)), (True, None))

    def test_processing_error_never_blocks(self):
        self._enroll()
        with patch.object(sv, "fingerprint", side_effect=RuntimeError("bad audio")):
            self.assertEqual(sv.is_customer("CUST1", "clip.wav"), (True, None))


class Principal:
    customer_key = "CUST1"


class TranscriberGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "clip.wav"
        self.path.write_bytes(tone_wav())

    def tearDown(self):
        self.tmp.cleanup()

    @contextmanager
    def _upload(self):
        yield self.path

    def _run(self, *, hands_free, allowed):
        result = {"transcript": "show my balance", "raw_response": {}}
        with patch.dict(os.environ, {}, clear=True), patch.object(gnani_speech, "API_KEY", "mock-key"), \
                patch("services.speech_adapters.consume_audio_upload", return_value=self._upload()), \
                patch("services.speaker_verification.is_customer", return_value=(allowed, 0.1)) as check, \
                patch("services.speech_adapters.gnani_speech.transcribe_audio", return_value=result) as stt:
            try:
                out = GnaniPrismaTranscriber().transcribe(Principal(), uuid4(), "auto", hands_free=hands_free)
            except InputProcessingUnavailable as exc:
                out = exc
        return out, check, stt

    def test_voice_chat_ignores_someone_else(self):
        out, check, stt = self._run(hands_free=True, allowed=False)
        self.assertIsInstance(out, InputProcessingUnavailable)
        self.assertEqual(out.code, "EMPTY_TRANSCRIPT")
        stt.assert_not_called()
        check.assert_called_once()

    def test_voice_chat_answers_the_customer(self):
        out, check, stt = self._run(hands_free=True, allowed=True)
        self.assertEqual(out.text, "show my balance")
        stt.assert_called_once()

    def test_push_to_talk_is_not_checked(self):
        out, check, stt = self._run(hands_free=False, allowed=False)
        self.assertEqual(out.text, "show my balance")
        check.assert_not_called()

    def test_turn_request_accepts_hands_free(self):
        request = AssistantTurnRequest(
            client_turn_id=uuid4(), input_mode="speech", output_mode="speech_and_text",
            audio_upload_id=uuid4(), hands_free=True,
        )
        self.assertTrue(request.hands_free)
        self.assertTrue(GnaniPrismaTranscriber.checks_customer_voice)


if __name__ == "__main__":
    unittest.main()
