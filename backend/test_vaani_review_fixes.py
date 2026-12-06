"""Fixes from the first voice review: language, figures, confirm prompts, English form values, speech."""

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.test_vaani_agent import _balance, _principal, _ScriptedLLM
from services import gnani_speech
from services.conversation_service import create_conversation, save_user_turn
from services.speech_adapters import hindi_written_in_kannada
from services.vaani_agent import agent as agent_mod
from services.vaani_agent import service_requests as sr
from services.vaani_agent import translit
from services.vaani_agent.llm import ChatResult, ToolCall


class FinanceCalculatorTests(unittest.TestCase):
    def test_deposits_use_the_bank_rate_for_the_tenure(self):
        fd = agent_mod.finance_calculation({"kind": "fd_maturity", "amount": 200000, "months": 24})
        self.assertEqual((fd["rate_pct_pa"], fd["maturity_value"]), (7.0, "₹2,29,776"))
        rd = agent_mod.finance_calculation({"kind": "rd_maturity", "amount": 10000, "months": 12})
        self.assertEqual((rd["rate_pct_pa"], rd["you_invest"], rd["maturity_value"]), (6.8, "₹1,20,000", "₹1,24,487"))

    def test_loan_payoff_and_emi(self):
        payoff = agent_mod.finance_calculation({"kind": "loan_payoff", "amount": 320000, "annual_rate": 11.5,
                                                "monthly_payment": 13080, "extra_monthly": 5000})
        self.assertEqual(payoff["months_to_close_with_extra"], 20)
        self.assertEqual(payoff["months_saved"], payoff["months_to_close"] - 20)
        emi = agent_mod.finance_calculation({"kind": "emi", "amount": 600000, "annual_rate": 9.25, "months": 60})
        self.assertEqual(emi["monthly_emi"], "₹12,528")
        with self.assertRaises(ValueError):
            agent_mod.finance_calculation({"kind": "loan_payoff", "amount": 320000, "annual_rate": 11.5,
                                           "monthly_payment": 1000})


class ReplyCleanupTests(unittest.TestCase):
    def test_confirm_prompt_without_a_form_becomes_an_offer(self):
        reply = "You're not on track. Would you like an RD of ₹12,000 a month? Just say yes or tap Confirm."
        self.assertEqual(agent_mod.drop_confirm_prompt(reply),
                         "You're not on track. Would you like an RD of ₹12,000 a month?")
        self.assertEqual(agent_mod.drop_confirm_prompt("FD rates are 7%. Tap Confirm to open one."),
                         "FD rates are 7%. Shall I set that up for you?")
        self.assertEqual(agent_mod.drop_confirm_prompt("Your balance is ₹5,77,953."), "Your balance is ₹5,77,953.")
        self.assertEqual(agent_mod.drop_confirm_prompt("Want an RD of ₹12,000 a month?\nAll set! Just tap Confirm or say yes."),
                         "Want an RD of ₹12,000 a month?")

    def test_wrong_script_is_detected(self):
        kannada = "ಅರ್ಜುನ್, ನಿಮ್ಮ ಡೆಬಿಟ್ ಕಾರ್ಡ್ ಕುರಿತು ಯಾವುದೇ ತೆರೆದ ದೂರುಗಳಿಲ್ಲ."
        self.assertTrue(agent_mod.wrong_reply_language(kannada, "en-IN", "Any open complaint?"))
        self.assertFalse(agent_mod.wrong_reply_language("No open complaints, Arjun.", "en-IN", "Any open complaint?"))
        self.assertTrue(agent_mod.wrong_reply_language("You have ₹5,77,953 in your savings account right now, Arjun, and no dues.", "kn-IN",
                                                       "ನನ್ನ ಬ್ಯಾಲೆನ್ಸ್ ಎಷ್ಟು?"))
        # A Kannada question typed in English letters may be answered in English letters.
        self.assertFalse(agent_mod.wrong_reply_language("Nimma balance ₹5,77,953 ide, Arjun avare.", "kn-IN",
                                                        "nanna balance eshtu"))


class EnglishFormValueTests(unittest.TestCase):
    def test_names_in_kannada_or_hindi_are_stored_in_english_letters(self):
        self.assertEqual(translit.to_latin("ಉಷಾ", title=True), "Usha")
        self.assertEqual(translit.to_latin("उषा", title=True), "Usha")
        self.assertEqual(translit.to_latin("प्रिया शर्मा", title=True), "Priya Sharma")
        self.assertEqual(translit.to_latin("Usha"), "Usha")
        nominee = next(f for f in sr.SERVICES["add_nominee"].fields if "name" in f.name)
        value, error = sr._normalise(nominee, "ಉಷಾ", {})
        self.assertEqual((value, error), ("Usha", None))


class SpeechTests(unittest.TestCase):
    def test_hindi_heard_as_kannada_letters_is_detected(self):
        self.assertTrue(hindi_written_in_kannada("ಮೇರೆ personal loan ಕಿ ಈಸ್ ಮಹಿನೆ ಕಾ EMI ಅಭಿ ಬರ್ದೋಕ್?"))
        self.assertFalse(hindi_written_in_kannada("ನನ್ನ ಖಾತೆಗೆ ನನ್ನ ಅಮ್ಮನನ್ನು nominee ಆಗಿ ಸೇರಿಸಬೇಕು."))
        self.assertFalse(hindi_written_in_kannada("ಈ ತಿಂಗಳು ನಾನು ಯಾವ ವಿಭಾಗಗಳಲ್ಲಿ ಹೆಚ್ಚು ಖರ್ಚು ಮಾಡಿದ್ದೇನೆ?"))

    def test_voice_speed_model_and_rate_are_tunable(self):
        with patch.dict(os.environ, {}, clear=False):
            for key in ("VAANISHIELD_TTS_SPEED_EN_IN", "VAANISHIELD_TIMBRE_MODEL", "VAANISHIELD_TTS_SAMPLE_RATE"):
                os.environ.pop(key, None)
            self.assertEqual(gnani_speech.tts_speed("en-IN"), 1.0)
            self.assertEqual(gnani_speech.tts_speed("kn-IN"), 1.0)
            os.environ["VAANISHIELD_TTS_SPEED_EN_IN"] = "0.9"
            self.assertEqual(gnani_speech.tts_speed("en-IN"), 0.9)
            os.environ["VAANISHIELD_TTS_SPEED_EN_IN"] = "3"
            self.assertEqual(gnani_speech.tts_speed("en-IN"), 1.0, "out-of-range values fall back")
            self.assertEqual((gnani_speech.timbre_model(), gnani_speech.tts_sample_rate()), ("timbre-v3.0", 24000))
            os.environ["VAANISHIELD_TTS_SAMPLE_RATE"] = "7"
            self.assertEqual(gnani_speech.tts_sample_rate(), 24000)


class AgentReviewLoopTests(unittest.TestCase):
    def setUp(self):
        self.principal = _principal()
        self.conversation_id = create_conversation(self.principal)["conversation_id"]

    def test_english_question_answered_in_kannada_is_rewritten_in_english(self):
        llm = _ScriptedLLM([
            ChatResult(text="ಅರ್ಜುನ್, ನಿಮ್ಮ ಡೆಬಿಟ್ ಕಾರ್ಡ್ ಕುರಿತು ಯಾವುದೇ ತೆರೆದ ದೂರುಗಳಿಲ್ಲ.", model="t:m"),
            ChatResult(text="Arjun, there are no open complaints about your debit card.", model="t:m"),
        ])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()),
                                                     "Do I have any open complaint about my debit card?")
        self.assertEqual(out["text"], "Arjun, there are no open complaints about your debit card.")
        user_messages = [m["content"] for m in llm.calls[-1] if m["role"] == "user"]
        self.assertTrue(user_messages[0].endswith("(Reply in English.)"))
        self.assertIn("Rewrite that answer in English", user_messages[-1])
        self.assertEqual(len(llm.calls), 2)

    def test_no_tap_confirm_when_no_form_was_prepared(self):
        llm = _ScriptedLLM([ChatResult(text="FD rates go up to 7.1%. Just say yes or tap Confirm.", model="t:m")])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()),
                                                     "what are FD rates up to?")
        self.assertNotIn("Confirm", out["text"])
        self.assertTrue(out["text"].endswith("Shall I set that up for you?"))

    def test_category_rankings_count_spending_not_salary(self):
        rows = [
            {"transaction_type": "CREDIT", "category": "INCOME", "amount": 75000, "status": "SUCCESS"},
            {"transaction_type": "DEBIT", "category": "TRANSFERS", "amount": 12000, "status": "SUCCESS"},
            {"transaction_type": "DEBIT", "category": "GROCERIES", "amount": 3115, "status": "SUCCESS"},
            {"transaction_type": "DEBIT", "category": "SHOPPING", "amount": 1899, "status": "SUCCESS"},
        ]
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        with patch("services.agent_tools.execute_tool", return_value=rows):
            output, _ = agent._execute("search_transactions", {"group_by": "category", "limit": 3},
                                       {"principal": self.principal, "conversation_id": self.conversation_id,
                                        "turn_id": str(uuid4())})
        self.assertEqual([r["category"] for r in output["ranked_high_to_low"]], ["TRANSFERS", "GROCERIES", "SHOPPING"])
        self.assertEqual(output["transaction_type"], "DEBIT")



class SecondReviewTests(unittest.TestCase):
    def test_transaction_answers_say_how_each_payment_was_made(self):
        self.assertEqual(agent_mod.payment_label("UPI"), "UPI")
        self.assertEqual(agent_mod.payment_label("credit_card"), "Credit card")
        self.assertIsNone(agent_mod.payment_label("UNKNOWN"))
        rows = [
            {"transaction_date": "2026-12-05 10:00:00", "merchant": "Rohan", "amount": 10000, "transaction_type": "DEBIT",
             "category": "TRANSFERS", "status": "SUCCESS", "payment_method": "UPI"},
            {"transaction_date": "2026-12-04 10:00:00", "merchant": "Myntra", "amount": 1899, "transaction_type": "DEBIT",
             "category": "SHOPPING", "status": "SUCCESS", "payment_method": "CREDIT_CARD"},
        ]
        principal = _principal()
        ctx = {"principal": principal, "conversation_id": create_conversation(principal)["conversation_id"],
               "turn_id": str(uuid4())}
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        with patch("services.agent_tools.execute_tool", return_value=rows):
            output, _ = agent._execute("search_transactions", {}, ctx)
            self.assertEqual([t["paid_via"] for t in output["transactions"]], ["UPI", "Credit card"])
            self.assertEqual(output["transactions"][0]["date"], "5 Dec 2026, 10:00", "no ISO dates for the model to misread")
            cards, _ = agent._execute("search_transactions", {"payment_method": "CARD"}, ctx)
            self.assertEqual([t["merchant"] for t in cards["transactions"]], ["Myntra"])

    def test_tables_become_one_line_per_option(self):
        reply = "\n".join([
            "Here are your options, Arjun!",
            "| Card | Annual fee | Rewards |",
            "|---|:---:|---|",
            "| **Platinum** | ₹999 | 2% |",
            "| Classic | Free | - |",
            "My pick: Platinum.",
        ])
        expected = "\n".join([
            "Here are your options, Arjun!",
            "",
            "- **Platinum** — Annual fee: ₹999 · Rewards: 2%",
            "- **Classic** — Annual fee: Free",
            "",
            "My pick: Platinum.",
        ])
        self.assertEqual(agent_mod.tidy_reply(reply), expected)
        self.assertEqual(agent_mod.tidy_reply("A | B is fine"), "A | B is fine")

    def test_payment_complaints_can_look_up_the_payment(self):
        tools = {t["name"] for t in agent_mod.select_tools(
            "I sent 10000 to my friend by UPI but he hasn't received it yet")}
        self.assertTrue({"search_transactions", "raise_support_ticket"} <= tools)

    def test_optional_tool_fields_accept_null_so_groq_does_not_reject_the_call(self):
        from services.vaani_agent.llm import nullable_optionals

        schema = next(t["parameters"] for t in agent_mod.TOOLS if t["name"] == "search_transactions")
        relaxed = nullable_optionals(schema)
        self.assertEqual(relaxed["properties"]["group_by"]["type"], ["string", "null"])
        self.assertIn(None, relaxed["properties"]["group_by"]["enum"])
        self.assertEqual(schema["properties"]["group_by"]["type"], "string", "the shared schema is not changed")
        required = next(t["parameters"] for t in agent_mod.TOOLS if t["name"] == "calculate")
        self.assertEqual(nullable_optionals(required)["properties"]["expression"]["type"], "string")


def _write_wav(path, samples, rate=16000):
    import wave

    import numpy as np

    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as recording:
        recording.setnchannels(1)
        recording.setsampwidth(2)
        recording.setframerate(rate)
        recording.writeframes(pcm)


class ThirdReviewTests(unittest.TestCase):
    def test_room_noise_is_not_speech_but_a_short_word_is(self):
        import tempfile
        from pathlib import Path

        import numpy as np

        from services.speech_adapters import MIN_VOICED_MS, voiced_ms

        rng = np.random.default_rng(7)
        rate = 16000
        noise = rng.normal(0, 0.03, rate * 3)                       # 3 s of fan/AC noise
        t = np.arange(int(rate * 0.35)) / rate
        word = 0.3 * np.sin(2 * np.pi * 180 * t)                    # a 350 ms "No"
        speech = noise.copy()
        speech[rate: rate + len(word)] += word
        click = noise.copy()
        click[rate: rate + 800] += 0.6                              # a 50 ms bump
        with tempfile.TemporaryDirectory() as folder:
            paths = {name: Path(folder) / f"{name}.wav" for name in ("noise", "speech", "click", "silent")}
            _write_wav(paths["noise"], noise)
            _write_wav(paths["speech"], speech)
            _write_wav(paths["click"], click)
            _write_wav(paths["silent"], np.zeros(rate))
            self.assertLess(voiced_ms(paths["noise"]), MIN_VOICED_MS)
            self.assertLess(voiced_ms(paths["click"]), MIN_VOICED_MS)
            self.assertGreaterEqual(voiced_ms(paths["speech"]), MIN_VOICED_MS)
            self.assertIsNone(voiced_ms(paths["silent"]), "generated digital silence is left to the provider")

    def test_noise_only_recordings_never_reach_speech_recognition(self):
        import tempfile
        from contextlib import contextmanager
        from pathlib import Path

        import numpy as np

        from services import speech_adapters as sa
        from services.speech_interfaces import InputProcessingUnavailable

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "noise.wav"
            _write_wav(path, np.random.default_rng(3).normal(0, 0.03, 16000 * 2))

            @contextmanager
            def upload(*_args):
                yield path

            with patch.object(sa.gnani_speech, "API_KEY", "mock-key"), \
                    patch.object(sa, "consume_audio_upload", upload), \
                    patch.object(sa.gnani_speech, "transcribe_audio") as provider:
                with self.assertRaises(InputProcessingUnavailable) as failure:
                    sa.GnaniPrismaTranscriber().transcribe(_principal(), uuid4(), "auto")
            self.assertEqual(failure.exception.code, "EMPTY_TRANSCRIPT")
            provider.assert_not_called()

    def test_spoken_lists_say_the_intro_and_the_conclusion_only(self):
        reply = "\n".join([
            "Here are your last five transactions:",
            "1. Third Wave Coffee – ₹320 – UPI",
            "2. BigBasket – ₹1,275 – UPI",
            "3. BookMyShow – ₹700 – Credit card",
            "4. Apollo Pharmacy – ₹560 – Debit card",
            "Nothing looks suspicious.",
        ])
        spoken = agent_mod.VaaniAgent(llm=_ScriptedLLM([])).spoken_version(reply, "en-IN")
        self.assertIn("last five transactions", spoken)
        self.assertNotIn("Third Wave Coffee", spoken)
        self.assertIn("Nothing looks suspicious", spoken)
        self.assertNotIn("BigBasket", spoken)
        self.assertTrue(spoken.endswith("I've put the full details on your screen."))
        hindi = agent_mod.VaaniAgent(llm=_ScriptedLLM([])).spoken_version(reply, "hi-IN")
        self.assertTrue(hindi.endswith("पूरी जानकारी आपकी स्क्रीन पर है।"))


class FourthReviewTests(unittest.TestCase):
    def test_kannada_english_mix_asks_for_the_same_mix(self):
        note = agent_mod.reply_language_note("ನನ್ನ savings account balance ಎಷ್ಟು?", "kn-IN")
        self.assertIn("Kannada-English mix", note)
        plain = agent_mod.reply_language_note("ನನ್ನ ಖಾತೆ ಎಷ್ಟು?", "kn-IN")
        self.assertIn("everyday spoken Kannada", plain)
        self.assertEqual(agent_mod.reply_language_note("what is my balance", "en-IN"), "Reply in English.")

    def test_mixed_reply_in_native_script_needs_no_language_retry(self):
        reply = "ನಿಮ್ಮ savings account ನಲ್ಲಿ ₹1,25,000 ಇದೆ. FD ಮಾಡೋಕೆ ಇದು ಒಳ್ಳೆ time."
        self.assertFalse(agent_mod.wrong_reply_language(reply, "kn-IN", "ನನ್ನ savings account balance ಎಷ್ಟು?"))

    def test_prompt_asks_for_everyday_speech_with_english_banking_words(self):
        self.assertIn("everyday spoken Kannada/Hindi", agent_mod.SYSTEM_PROMPT)

    def test_two_item_list_is_not_read_out(self):
        reply = "\n".join([
            "You have two fixed deposits with us, Chethan:",
            "- FD 1 – ₹2,00,000 at 7.1% p.a., matures on 14 Mar 2027",
            "- FD 2 – ₹1,50,000 at 6.8% p.a., matures on 2 Aug 2027",
            "The first one matures soonest.",
        ])
        spoken = agent_mod.VaaniAgent(llm=_ScriptedLLM([])).spoken_version(reply, "en-IN")
        self.assertNotIn("6.8", spoken)
        self.assertIn("matures soonest", spoken)

    def test_long_spoken_hint_is_trimmed(self):
        hint = " ".join(["You have a lot of activity this month and most of it was on groceries and travel."] * 6)
        spoken = agent_mod.VaaniAgent(llm=_ScriptedLLM([])).spoken_version("x", "en-IN", spoken_hint=hint)
        self.assertLessEqual(len(spoken), agent_mod.SPOKEN_SHORT_CHARS + 60)
        self.assertTrue(spoken.endswith("I've put the full details on your screen."))


class FourthRetestTests(unittest.TestCase):
    def _transcribe(self, outputs):
        """Run the transcriber on a clip with real speech; the provider returns `outputs` in order."""
        import tempfile
        from contextlib import contextmanager
        from pathlib import Path

        import numpy as np

        from services import speech_adapters as sa

        rate = 16000
        noise = np.random.default_rng(5).normal(0, 0.02, rate * 2)
        t = np.arange(int(rate * 0.6)) / rate
        noise[rate // 2: rate // 2 + len(t)] += 0.3 * np.sin(2 * np.pi * 200 * t)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "clip.wav"
            _write_wav(path, noise)

            @contextmanager
            def upload(*_args):
                yield path

            with patch.object(sa.gnani_speech, "API_KEY", "mock-key"), \
                    patch.object(sa, "consume_audio_upload", upload), \
                    patch.object(sa.gnani_speech, "transcribe_audio",
                                 side_effect=[{"transcript": o, "raw_response": {}} for o in outputs]) as provider:
                try:
                    result = sa.GnaniPrismaTranscriber().transcribe(_principal(), uuid4(), "auto")
                    return result, provider.call_count, None
                except sa.InputProcessingUnavailable as error:
                    return None, provider.call_count, error.code

    def test_keyterm_only_transcript_from_chatter_is_dropped(self):
        _result, calls, code = self._transcribe(["UPI payment.", "Haan bolo, main baad mein call karta hoon"])
        self.assertEqual(code, "EMPTY_TRANSCRIPT")
        self.assertEqual(calls, 2, "re-checked once without keyterm hints")

    def test_a_real_short_keyterm_answer_is_kept(self):
        _result, calls, code = self._transcribe(["UPI", "U.P.I."])
        self.assertIsNone(code)
        self.assertEqual(calls, 2)

    def test_non_speech_words_are_dropped_and_sentences_are_not_rechecked(self):
        _r, _calls, code = self._transcribe(["Silent."])
        self.assertEqual(code, "EMPTY_TRANSCRIPT")
        _r, calls, code = self._transcribe(["What is my UPI limit?"])
        self.assertIsNone(code)
        self.assertEqual(calls, 1)

    def test_keyterm_only_detection(self):
        from services.speech_adapters import is_non_speech_transcript, keyterm_only
        from services.prisma_config import DEFAULT_KEYTERMS

        for text in ("UPI", "NEFT.", "UPI payment.", "EMI payment"):
            self.assertTrue(keyterm_only(text, DEFAULT_KEYTERMS), text)
        for text in ("No.", "yes", "pay 500 to mom by UPI", "ಹೌದು"):
            self.assertFalse(keyterm_only(text, DEFAULT_KEYTERMS), text)
        self.assertTrue(is_non_speech_transcript("[Silence]"))
        self.assertFalse(is_non_speech_transcript("No"))

    def test_sip_request_never_becomes_a_recurring_deposit(self):
        self.assertTrue(agent_mod.wants_sip_not_rd("ಆಹ್, monthly 3,000 SIP start ಮಾಡಬೇಕು. ಹಾಂ, start ಮಾಡು"))
        self.assertFalse(agent_mod.wants_sip_not_rd("start a 3000 RD for 12 months"))
        self.assertFalse(agent_mod.wants_sip_not_rd("compare SIP and RD for me"))
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        principal = _principal()
        ctx = {"principal": principal, "conversation_id": create_conversation(principal)["conversation_id"],
               "turn_id": uuid4(), "recent_text": "monthly 3,000 SIP start ಮಾಡಬೇಕು"}
        output, pending = agent._execute("prepare_service_form",
                                         {"service": "open_recurring_deposit", "fields": {"monthly_amount": "3000"}}, ctx)
        self.assertIn("start_sip", output["error"])
        self.assertIsNone(pending)

    def test_internal_form_names_never_show(self):
        reply = agent_mod.tidy_reply('SIP ಪ್ರಾರಂಭಿಸಲು, "open_recurring_deposit" ಫಾರ್ಮ್ ಭರ್ತಿ ಮಾಡೋಣ.')
        self.assertNotIn("open_recurring_deposit", reply)
        self.assertIn("Open Recurring Deposit", reply)

    def test_prompt_has_sip_and_allowed_value_rules(self):
        self.assertIn("start_sip", agent_mod.SYSTEM_PROMPT)
        self.assertIn("never pick a different value yourself", agent_mod.SYSTEM_PROMPT)
        self.assertIn("Never state expected returns", agent_mod.SYSTEM_PROMPT)


class NavigationAndRetestTests(unittest.TestCase):
    def test_take_me_to_a_section_in_three_languages(self):
        from services.vaani_agent import app_sections as nav

        for text in ("take me to insights", "ನನ್ನನ್ನ insights ಗೆ ಕರೆದುಕೊಂಡು ಹೋಗು", "मुझे insights पर ले चलो", "open insights"):
            self.assertEqual(nav.find_target(text), ("insights", None), text)
        self.assertEqual(nav.find_target("take me to merchant analysis"), ("insights", "Merchant Analysis"))
        for text in ("open a new account", "open an FD for 1 lakh", "open a home loan",
                     "show me my last 5 transactions", "open an investigation for this fraud", "what is my balance"):
            self.assertIsNone(nav.find_target(text), text)

    def test_sections_match_the_app_navigation(self):
        from frontend.navigation import FEATURE_SUBFEATURES
        from services.vaani_agent import app_sections as nav

        for key, section in nav.SECTIONS.items():
            listed = [name for name, (k, _) in nav.SUBFEATURES.items() if k == key]
            self.assertEqual(listed, list(FEATURE_SUBFEATURES[section["feature"]]), key)

    def test_navigation_reply_lists_every_part_and_asks_for_the_task(self):
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        principal = _principal()
        conversation = create_conversation(principal)["conversation_id"]
        outcome = agent.run_turn(principal, conversation, str(uuid4()), "take me to insights", "en-IN", want_speech=True)
        nav = outcome["tool_results"][0]["data"]["ui_navigation"]
        self.assertEqual(nav, {"feature": "Financial Intelligence", "subfeature": None})
        for part in ("Spending Analysis", "Category Analysis", "Merchant Analysis", "Monthly Comparison",
                     "Budgets & Recommendations"):
            self.assertIn(part, outcome["text"])
            self.assertIn(part, outcome["speech_text"], "every part is said aloud")
        self.assertTrue(outcome["speech_text"].endswith("What would you like to do here?"))
        kannada = agent.run_turn(principal, conversation, str(uuid4()), "fraud shield ಗೆ ಕರೆದುಕೊಂಡು ಹೋಗು",
                                 "kn-IN", want_speech=True)
        self.assertIn("ಏನು ಮಾಡೋಣ", kannada["speech_text"])

    def test_a_voice_message_that_trails_off_gets_go_on(self):
        self.assertTrue(agent_mod.unfinished_speech("So, ನನ್ನ ಈ..."))
        self.assertFalse(agent_mod.unfinished_speech("Show my last five transactions"))
        self.assertFalse(agent_mod.unfinished_speech("Is this a scam...?"))
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        principal = _principal()
        conversation = create_conversation(principal)["conversation_id"]
        outcome = agent.run_turn(principal, conversation, str(uuid4()), "So, ನನ್ನ ಈ...", "kn-IN", want_speech=True)
        self.assertEqual(outcome["text"], "ಹೇಳಿ, ಕೇಳ್ತಾ ಇದೀನಿ.")


class ConductTests(unittest.TestCase):
    """Fifth review: stay on banking; abusive words get a polite request (en/kn/hi)."""

    def test_off_topic_and_abuse_are_recognised_in_three_languages(self):
        from services.vaani_agent.conduct import classify

        for text in ("your voice is nice, how do you look", "tell me a joke", "ನಿನ್ನ voice ತುಂಬಾ ಚೆನ್ನಾಗಿದೆ",
                     "ನೀನು ನೋಡೋಕೆ ಹೇಗಿದ್ದೀಯ", "तुम्हारी आवाज़ बहुत अच्छी है", "tum kaisi dikhti ho"):
            self.assertEqual(classify(text), "off_topic", text)
        for text in ("you idiot show my balance", "what the fuck", "shut up", "ಬೇವರ್ಸಿ", "चुप कर साला", "bhenchod"):
            self.assertEqual(classify(text), "abuse", text)

    def test_banking_words_that_look_similar_are_not_flagged(self):
        from services.vaani_agent.conduct import classify

        for text in ("how do you look up my transactions", "show my salary credit", "मसाला डोसा का पेमेंट",
                     "FD ಮುಚ್ಚು", "nayi FD kholo", "halka sa loan", "ನನ್ನ ಆರ್ಥಿಕ ಸ್ಥಿತಿ ಹೇಗಿದೆ",
                     "ಸಾಂಸ್ಕೃತಿಕ ಕಾರ್ಯಕ್ರಮ ticket ಪೇಮೆಂಟ್", "hi vaani how are you", "thank you", "send 500 to mom"):
            self.assertIsNone(classify(text), text)

    def test_replies_without_a_model_call_in_the_reply_language(self):
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        principal = _principal()
        conversation = create_conversation(principal)["conversation_id"]
        cases = [
            ("your voice is nice, how do you look?", "en-IN", "only help with banking"),
            ("ನಿನ್ನ voice ತುಂಬಾ ಚೆನ್ನಾಗಿದೆ", "kn-IN", "ಮಾತ್ರ ಸಹಾಯ"),
            ("चुप कर", "hi-IN", "शब्दों का इस्तेमाल न करें"),
        ]
        for text, language, expected in cases:
            outcome = agent.run_turn(principal, conversation, str(uuid4()), text, language, want_speech=True)
            self.assertIn(expected, outcome["text"])
            self.assertNotIn("thank", outcome["text"].casefold())

    def test_prompt_keeps_vaani_on_banking(self):
        self.assertIn("Scope: only banking", agent_mod.SYSTEM_PROMPT)


class SteadyToneTests(unittest.TestCase):
    """Sixth review: one calm, professional voice; no excited delivery from '!' or emoji."""

    def test_spoken_text_has_no_exclamations_or_emoji(self):
        from services.assistant_service import prepare_text_for_tts
        cases = {
            "Absolutely, Chethan! Your FD is ready! 🎉": "Absolutely, Chethan. Your FD is ready.",
            "Great choice!! Want me to open it?!": "Great choice. Want me to open it?",
            "Hi Chethan, good morning! 😊 How can I help you today?": "Hi Chethan, good morning. How can I help you today?",
            "Sure... let me check.": "Sure, let me check.",
            "Done ✅ Your ticket is created.": "Done. Your ticket is created.",
            "ज़रूर! हो गया!।": "ज़रूर. हो गया।",
        }
        for raw, spoken in cases.items():
            self.assertEqual(prepare_text_for_tts(raw), spoken)
        self.assertEqual(prepare_text_for_tts("Rate is 7.5% p.a. for 1.5 years."), "Rate is 7.5% p.a. for 1.5 years.")

    def test_account_endings_are_read_digit_by_digit(self):
        from services.assistant_service import prepare_text_for_tts
        spoken = prepare_text_for_tts("- Savings xx0001: **₹5,77,953**\n- Savings xx1582: **₹0**")
        self.assertIn("ending zero zero zero one", spoken)
        self.assertIn("ending one five eight two", spoken)
        self.assertNotIn("thousand five hundred and eighty-two", spoken)
        self.assertIn("ending in four eight two one", prepare_text_for_tts("Your card ending in 4821 is blocked."))
        self.assertIn("ಸೊನ್ನೆ ಸೊನ್ನೆ ಸೊನ್ನೆ ಒಂದು", prepare_text_for_tts("ನಿಮ್ಮ Savings xx0001 ಇದೆ.", language="kn-IN"))
        self.assertIn("एक पाँच आठ दो", prepare_text_for_tts("आपके Savings xx1582 में है।", language="hi-IN"))
        # Ordinary numbers and words with "xx" in them are untouched.
        self.assertEqual(prepare_text_for_tts("You made 12 payments at Exxon."), "You made 12 payments at Exxon.")
        self.assertNotIn("()", prepare_text_for_tts("Account number: ****1234 (ARJ-SAV-1001) has balance Rs. 12,500."))

    def test_prompt_asks_for_one_steady_professional_tone(self):
        prompt = agent_mod.SYSTEM_PROMPT
        self.assertIn("ONE steady tone", prompt)
        self.assertIn("No exclamation marks", prompt)
        self.assertNotIn("upbeat", prompt)
        self.assertNotIn("cheerful energy", prompt)

    def test_fixed_replies_do_not_shout(self):
        from services.vaani_agent import app_sections
        source = Path(agent_mod.__file__).read_text(encoding="utf-8")
        self.assertNotIn('Sure, {first}!', source)
        self.assertFalse(any("{first}!" in v for v in vars(app_sections).values() if isinstance(v, str)))


class FinalDemoDryRunTests(unittest.TestCase):
    """Found while dry-running the final voice demo script."""

    def setUp(self):
        self.principal = _principal()
        self.conversation_id = create_conversation(self.principal)["conversation_id"]

    def test_the_account_the_customer_names_is_found(self):
        cases = {
            "Transfer ten thousand from my account ending 1582 to priya@okicici": "1582",
            "pay it from xx1582": "1582",
            "send 500 from savings account 0001": "0001",
            "ಖಾತೆ 1582 ಇಂದ ಕಳುಹಿಸು": "1582",
            "move 500 to my account 1582 from account 0001": "0001",
            "move 500 into savings account 1582": None,
            "Send two thousand to rahul@okaxis": None,
            "freeze card ending 4321": None,
            "Pay 2000 to account 123456789012": None,
        }
        for text, expected in cases.items():
            self.assertEqual(agent_mod.named_own_account(text), expected, text)

    def test_schedule_charges_the_contracted_emi(self):
        from services.loan_schedule_service import calculate_repayment_schedule

        plan = calculate_repayment_schedule(320000, 11.5, 32, "2026-12-05", contracted_emi="13080.00")
        rows = plan["installments"]
        self.assertEqual(plan["monthly_emi"], "13080.00")
        self.assertTrue(all(r["emi_amount"] == "13080.00" for r in rows[:-1]))
        self.assertEqual((len(rows), rows[-1]["closing_principal"]), (29, "0.00"))
        self.assertEqual(plan["remaining_tenure_months"], 29)
        # A stale record (far above the re-amortised EMI, or too low to finish in time) is not used.
        self.assertEqual(calculate_repayment_schedule(1000, 12, 3, "2026-12-05", contracted_emi="10500.93")["monthly_emi"], "340.02")
        self.assertEqual(calculate_repayment_schedule(420000, 9.5, 48, "2026-12-05", contracted_emi="10500.93")["monthly_emi"], "10551.72")
        self.assertEqual(calculate_repayment_schedule(320000, 11.5, 32, "2026-12-05")["monthly_emi"], "11659.05")

    def test_questions_about_open_items_are_not_page_requests(self):
        from services.vaani_agent import app_sections as nav

        for text in ("Do I have any open support tickets?", "show my open complaints", "is my ticket still open",
                     "which IPOs are open right now", "open support tickets"):
            self.assertIsNone(nav.find_target(text), text)
        self.assertEqual(nav.find_target("open support"), ("support", None))
        self.assertEqual(nav.find_target("open the fraud shield"), ("fraud_shield", None))

    def test_transfer_keeps_the_named_account_instead_of_the_primary_one(self):
        llm = _ScriptedLLM([
            ChatResult(text="", tool_calls=[ToolCall("c1", "prepare_service_form", {
                "service": "fund_transfer",
                "fields": {"beneficiary_name": "Priya Nair", "beneficiary_upi_or_account": "priya@okicici",
                           "mode": "UPI", "amount": "10000"},
            })], model="t:m"),
            ChatResult(text="That account has no balance. Shall I use xx0001 instead?", model="t:m"),
        ])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(
            self.principal, self.conversation_id, str(uuid4()),
            "Transfer ten thousand rupees from my account ending 1582 to Priya Nair at priya@okicici")
        self.assertIsNone(out["pending_action"], "an empty account must never reach a Confirm card")
        form = json.loads(llm.calls[-1][-1]["content"])
        self.assertFalse(form["ready"])
        # The test bank has no account ending 1582: the form must ask, not quietly use the primary account.
        self.assertNotIn("account", [f["field"] for f in form["filled"]])
        self.assertIn("account", [f["field"] for f in form["missing"]])

    def _propose_emi(self, llm_reply="Your EMI is ready. Tap Confirm or say yes."):
        llm = _ScriptedLLM([
            ChatResult(text="", tool_calls=[ToolCall("c1", "pay_loan_emi", {"loan_type": "PERSONAL"})], model="t:m"),
            ChatResult(text=llm_reply, model="t:m"),
        ])
        agent = agent_mod.VaaniAgent(llm=llm)
        turn = save_user_turn(self.principal, self.conversation_id, input_type="text",
                              text_or_transcript="Pay my personal loan EMI", requested_output_mode="text")["turn_id"]
        first = agent.run_turn(self.principal, self.conversation_id, str(turn), "Pay my personal loan EMI")
        self.assertIsNotNone(first["pending_action"], llm.calls[-1][-1]["content"])
        return agent, llm

    def test_spoken_no_cancels_an_emi_payment_without_a_model_call(self):
        agent, llm = self._propose_emi()
        before = _balance(self.principal)
        out = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "No")
        self.assertEqual(out["text"], "Okay, I've cancelled it. Nothing was changed.")
        self.assertEqual(_balance(self.principal), before)
        self.assertEqual(len(llm.calls), 2)

    def test_spoken_yes_pays_the_emi(self):
        agent, llm = self._propose_emi()
        before = _balance(self.principal)
        out = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "yes")
        self.assertTrue(out["text"].startswith("Done"), out["text"])
        self.assertLess(_balance(self.principal), before)
        self.assertEqual(len(llm.calls), 2, "a plain 'yes' must not need another model call")


if __name__ == "__main__":
    unittest.main()
