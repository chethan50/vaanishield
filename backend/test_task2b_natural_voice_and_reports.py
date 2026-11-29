"""Offline regression tests for Task 2B natural voice quality and rich banking reports."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest, ToolExecutionResult
from frontend.components.fintech_ui import render_compact_assistant_tx_html
from services import database, seed_data
from services.assistant_service import (
    AssistantOrchestrator,
    _SPEECH_ACRONYMS,
    prepare_text_for_tts,
    speech_friendly_text,
)
from services.principal import CustomerPrincipal
from services.speech_adapters import GnaniTimbreV25Synthesizer


def _make_principal(key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=20))


class SpeechPreparationUnitTests(unittest.TestCase):
    def test_ordinary_uppercase_words_and_enums_are_normalized_while_acronyms_stay(self):
        raw = (
            "Your **SAVINGS** ACCOUNT BALANCE is ₹278,354.00 and your HOME_LOAN "
            "MONTHLY PAYMENT for BENEFICIARY is ACTIVE via UPI with EMI, IFSC, NEFT, "
            "RTGS, IMPS, KYC, OTP, ATM, PAN, FD, RD checks."
        )
        spoken = prepare_text_for_tts(raw, language="en-IN")
        for upper_word in (
            "SAVINGS",
            "ACCOUNT",
            "BALANCE",
            "PAYMENT",
            "BENEFICIARY",
            "MONTHLY",
            "ACTIVE",
            "HOME_LOAN",
        ):
            self.assertNotIn(upper_word, spoken.split())
        self.assertIn("savings account balance", spoken)
        self.assertIn("home loan monthly payment", spoken)
        self.assertIn("two lakh seventy-eight thousand three hundred and fifty-four rupees", spoken)
        for acronym in ("UPI", "EMI", "IFSC", "NEFT", "RTGS", "IMPS", "KYC", "OTP", "ATM", "PAN", "FD", "RD"):
            self.assertIn(acronym, spoken)
            self.assertIn(acronym, _SPEECH_ACRONYMS)

    def test_speech_friendly_text_strips_emojis_markdown_and_db_uppercase_words(self):
        cleaned = speech_friendly_text(
            "1. **BigBasket** — **₹1,000.00** (DEBIT) · **Status:** ✅ SUCCESS · LOAN_DISBURSEMENT"
        )
        self.assertNotIn("**", cleaned)
        self.assertNotIn("✅", cleaned)
        self.assertNotIn("DEBIT", cleaned)
        self.assertNotIn("SUCCESS", cleaned)
        self.assertNotIn("LOAN_DISBURSEMENT", cleaned)
        self.assertIn("loan disbursement", cleaned)

    def test_spoken_inr_conversion_across_en_kn_hi_and_paise(self):
        en_paise = prepare_text_for_tts("Amount paid is ₹42.75 via UPI.", language="en-IN")
        self.assertEqual(en_paise, "Amount paid is forty-two rupees and seventy-five paise via UPI.")

        kn_amt = prepare_text_for_tts("ನಿಮ್ಮ ಬಾಕಿ ₹278,354.00.", language="kn-IN", is_code_mixed=True)
        self.assertIn("2 ಲಕ್ಷ 78 ಸಾವಿರ 354 ರೂಪಾಯಿ", kn_amt)

        hi_amt = prepare_text_for_tts("आपकी शेष राशि ₹278,354.00 है।", language="hi-IN")
        self.assertIn("2 लाख 78 हज़ार 354 रुपये", hi_amt)

    def test_masked_account_numbers_and_internal_codes_are_removed_for_speech(self):
        spoken = prepare_text_for_tts(
            "Account number: ****1234 (ARJ-SAV-1001) has balance Rs. 12,500.",
            language="en-IN",
        )
        self.assertNotIn("****1234", spoken)
        self.assertNotIn("ARJ-SAV-1001", spoken)
        self.assertIn("twelve thousand five hundred rupees", spoken)


class TransactionReportAndUIHelperTests(unittest.TestCase):
    def test_format_transaction_report_supports_status_badges_refs_and_hides_tr_tokens(self):
        rows = [
            {
                "merchant": "DMart",
                "amount": 2500.0,
                "transaction_type": "DEBIT",
                "transaction_date": "2026-10-31T13:13:00",
                "category": "GROCERIES",
                "status": "SUCCESS",
                "reference_id": "UTR987654",
            },
            {
                "merchant": "Flipkart",
                "amount": 1800.0,
                "transaction_type": "DEBIT",
                "transaction_date": "2026-10-30T11:20:00",
                "category": "SHOPPING",
                "status": "FAILED",
                "reference_id": "TR-SECRET-123",
            },
            {
                "merchant": "Salary Refund",
                "amount": 500.0,
                "transaction_type": "CREDIT",
                "transaction_date": "2026-10-29T09:05:00",
                "category": "REFUND",
                "status": "PENDING",
                "reference_id": "REF-555",
            },
        ]
        report = AssistantOrchestrator._format_transaction_report(rows, language="en-IN")
        self.assertIn("**DMart** — **₹2,500.00** (Debit)", report)
        self.assertIn("✅ Success", report)
        self.assertIn("❌ Failed", report)
        self.assertIn("⏳ Pending", report)
        self.assertIn("UTR987654", report)
        self.assertIn("REF-555", report)
        self.assertNotIn("TR-SECRET-123", report)
        self.assertIn("**Summary:** Showing 3 transactions", report)
        self.assertIn("1 failed", report)
        self.assertIn("1 pending", report)

        # Compact UI card helper reflects direction, failed/pending badges, and optional ref.
        failed_html = render_compact_assistant_tx_html(
            "Flipkart", "₹1,800.00", "Oct 30, 2026", "SHOPPING", "FAILED", tx_type="DEBIT"
        )
        self.assertIn("status-failed", failed_html)
        self.assertIn("Debit", failed_html)

        pending_html = render_compact_assistant_tx_html(
            "Salary Refund", "₹500.00", "Oct 29, 2026", "REFUND", "PENDING", tx_type="CREDIT", ref_id="REF-555"
        )
        self.assertIn("status-pending", pending_html)
        self.assertIn("Credit", pending_html)
        self.assertIn("REF-555", pending_html)

    def test_large_transaction_list_caps_spoken_narration_smoothly(self):
        rows = [
            {
                "merchant": f"Merchant{i}",
                "amount": 100.0 * i,
                "transaction_type": "DEBIT",
                "transaction_date": f"2026-10-1{i}T10:00:00",
                "category": "FOOD",
                "status": "SUCCESS",
            }
            for i in range(1, 9)
        ]
        tr = ToolExecutionResult(
            tool_call_id=uuid4(),
            tool_name="get_recent_transactions",
            status="succeeded",
            summary="ok",
            data={"result": rows},
        )
        spoken = AssistantOrchestrator._build_spoken_banking_response(
            [tr], "fallback display", language="en-IN"
        )
        self.assertIn("Merchant1", spoken)
        self.assertIn("Merchant6", spoken)
        self.assertNotIn("Merchant7", spoken)
        self.assertIn("Plus 2 earlier transactions", spoken)

    def test_format_reply_loan_details_does_not_raise_name_error(self):
        text = AssistantOrchestrator._format_reply(
            "banking",
            "loan_details",
            [{
                "loan_type": "HOME_LOAN",
                "principal_amount": 1500000,
                "outstanding_amount": 1200000,
                "interest_rate": 8.5,
                "tenure_months": 120,
                "monthly_emi": 18598.0,
                "status": "ACTIVE",
            }],
            "en-IN",
        )
        self.assertIn("monthly EMI ₹18,598.00", text)


class EndToEndEightScenarioVoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "task2b.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", self.db_path)
        self.seed_db_patch = patch.object(seed_data, "DB_PATH", self.db_path, create=True)
        self.env_patch = patch.dict(os.environ, {"VAANISHIELD_LLM_PROVIDER": "rule_based"})
        self.db_patch.start()
        self.seed_db_patch.start()
        self.env_patch.start()
        database.initialize_database()
        seed_data.seed_database(reset=True)
        self.principal = _make_principal("demo-arjun")
        self.orchestrator = AssistantOrchestrator(synthesizer=GnaniTimbreV25Synthesizer())

    def tearDown(self):
        self.env_patch.stop()
        self.seed_db_patch.stop()
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def _run_turn(self, text: str, *, language: str | None = None, conversation_id=None):
        synthesized = []

        def fake_timbre(tts_text, language="en-IN", voice="Kaveri", **_kwargs):
            synthesized.append({"text": tts_text, "language": language, "voice": voice})
            return b"RIFF\x24\x00\x00\x00WAVEfmt "

        req = AssistantTurnRequest(
            conversation_id=conversation_id,
            client_turn_id=uuid4(),
            input_mode="text",
            output_mode="speech_and_text",
            text=text,
            response_language=language,
        )
        with patch("services.speech_adapters.gnani_speech.synthesize_speech_v25", side_effect=fake_timbre):
            res = self.orchestrator.process_turn(self.principal, req)
        return res, (synthesized[-1] if synthesized else None)

    def test_all_eight_multilingual_banking_voice_and_report_scenarios(self):
        # 1. Kannada-English balance
        r1, tts1 = self._run_turn("ನನ್ನ account balance ಎಷ್ಟು?")
        self.assertEqual(r1.response_language, "kn-IN")
        self.assertIn("278,354.00", r1.assistant_text)
        self.assertIsNotNone(tts1)
        self.assertEqual(tts1["voice"], "Kavin")
        self.assertNotIn("SAVINGS", tts1["text"].split())
        self.assertIn("2 ಲಕ್ಷ 78 ಸಾವಿರ 354 ರೂಪಾಯಿ", tts1["text"])

        # 2. English last 5 transactions
        r2, tts2 = self._run_turn("Tell me my last five transactions.", language="en-IN")
        self.assertEqual(r2.response_language, "en-IN")
        for expected in ("BigBasket", "DMart", "Electricity Board", "Swiggy", "✅ Success", "**Summary:**"):
            self.assertIn(expected, r2.assistant_text)
        self.assertEqual(tts2["voice"], "Kaveri")
        self.assertIn("seven thousand rupees", tts2["text"])
        self.assertNotIn("DEBIT", tts2["text"].split())
        self.assertNotIn("**", tts2["text"])

        # 3. Kannada-English last 5 transactions
        r3, tts3 = self._run_turn("ನನ್ನ last five transactions ತೋರಿಸು.")
        self.assertEqual(r3.response_language, "kn-IN")
        self.assertIn("BigBasket", r3.assistant_text)
        self.assertEqual(tts3["voice"], "Kavin")
        self.assertIn("ಇತ್ತೀಚಿನದು", tts3["text"])
        self.assertIn("ಅದಾದ ಮೇಲೆ", tts3["text"])
        self.assertNotIn("(", tts3["text"])

        # 4. Romanized Hindi balance
        r4, tts4 = self._run_turn("Mera account balance batao.")
        self.assertEqual(r4.response_language, "hi-IN")
        self.assertIn("278,354.00", r4.assistant_text)
        self.assertEqual(tts4["voice"], "Nalini")
        self.assertIn("2 लाख 78 हज़ार 354 रुपये", tts4["text"])

        # 5. Monthly spending
        r5, tts5 = self._run_turn("Show my monthly spending.", language="en-IN")
        self.assertIn("46,646.00", r5.assistant_text)
        self.assertIn("forty-six thousand six hundred and forty-six rupees", tts5["text"])

        # 6. Follow-up highest spending category
        r6, tts6 = self._run_turn("Which category is highest?", language="en-IN", conversation_id=r5.conversation_id)
        self.assertIn("Groceries", r6.assistant_text)
        self.assertIn("12,950.00", r6.assistant_text)
        self.assertIn("groceries", tts6["text"].lower())
        self.assertIn("twelve thousand nine hundred and fifty rupees", tts6["text"])

        # 7. Loan EMI explanation
        r7, tts7 = self._run_turn("Explain my loan EMI.", language="en-IN")
        self.assertIn("10,500.93", r7.assistant_text)
        self.assertIn("education loan has a monthly EMI", tts7["text"])
        self.assertIn("ten thousand five hundred rupees and ninety-three paise", tts7["text"])
        self.assertIn("four lakh twenty thousand rupees", tts7["text"])

        # 8. Fixed deposit honesty (no Pydantic None tool_results crash & no hallucinated rates)
        r8, tts8 = self._run_turn("What is my FD?", language="en-IN")
        self.assertEqual(r8.tool_results, [])
        self.assertIn("Fixed Deposit", r8.assistant_text)
        self.assertIn("not stored", r8.assistant_text)
        self.assertIn("FD or RD interest rates", tts8["text"])
        self.assertNotIn("(FD)", tts8["text"])


if __name__ == "__main__":
    unittest.main()

