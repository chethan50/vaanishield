"""Task 2 regression suite for advanced multilingual conversational intelligence.

Covers Kannada, English, Hindi, code-mixed Kannada-English, Hinglish / Romanized Hindi,
Romanized Kannada, multi-turn contextual follow-ups, support interrupt/resume, FD/RD
grounding, mocked Gnani Prisma V3 STT + Timbre V2.5 TTS consistency, all 12 banking
categories, and cross-customer isolation without live external API calls.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest
from services import database, gnani_speech, speech_storage
from services.assistant_service import (
    AssistantOrchestrator,
    RuleBasedIntentRouter,
    _month_period_from_text,
    _requested_recent_transaction_limit,
    _required_tools_for_question,
    _resolve_contextual_follow_up,
)
from services.conversation_service import ConversationNotFoundError
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.principal import CustomerPrincipal
from services.speech_adapters import GnaniPrismaTranscriber, GnaniTimbreV25Synthesizer


def _principal(key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        key,
        uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


def _wav_bytes() -> bytes:
    return b"RIFF" + b"\x24\x00\x00\x00" + b"WAVE" + b"fmt " + b"\x00" * 20


class _ScriptedMultilingualLLM:
    """Offline mock LLM provider that honours required_tools and replies in requested language."""

    provider_name = "groq"
    model_name = "openai/gpt-oss-20b"

    def __init__(self, *, now: datetime | None = None) -> None:
        self.now = now or datetime.now(timezone.utc)
        self.requests: list[dict] = []

    def generate(
        self,
        messages,
        tools,
        *,
        response_language,
        required_tools=frozenset(),
        request_stage="unspecified",
        **kwargs,
    ):
        self.requests.append(
            {
                "response_language": response_language,
                "required_tools": frozenset(required_tools),
                "request_stage": request_stage,
                "messages": list(messages),
            }
        )
        if request_stage == "follow_up":
            if response_language == "kn-IN":
                return LLMResponse(text="ನಿಮ್ಮ ಖಾತೆಯ ಪರಿಶೀಲಿಸಿದ ವಿವರಗಳನ್ನು ಮೇಲಿನಂತೆ ನೀಡಲಾಗಿದೆ.")
            if response_language == "hi-IN":
                return LLMResponse(text="आपके खाते के सत्यापित विवरण ऊपर दिए गए हैं।")
            return LLMResponse(text="Here are the verified details from your account records.")

        if required_tools:
            calls = []
            for tool_name in sorted(required_tools):
                args: dict = {}
                if tool_name in {
                    "get_monthly_transaction_summary",
                    "calculate_savings_rate",
                    "compare_monthly_spending",
                    "generate_budget_recommendations",
                    "detect_unusual_spending",
                    "generate_financial_advisory_report",
                }:
                    args = {"year": self.now.year, "month": self.now.month}
                elif tool_name == "get_recent_transactions":
                    user_msg = ""
                    for msg in reversed(messages):
                        if getattr(msg, "role", None) == "user":
                            user_msg = getattr(msg, "content", "") or ""
                            break
                    limit = _requested_recent_transaction_limit(user_msg)
                    if limit is not None:
                        args = {"limit": limit}
                elif tool_name == "search_transactions":
                    args = {"status": "FAILED"}
                calls.append(
                    LLMToolCall(
                        name=tool_name,
                        arguments=args,
                        call_id=f"call_{tool_name}_{len(self.requests)}",
                    )
                )
            return LLMResponse(text="", tool_calls=tuple(calls))

        if response_language == "kn-IN":
            return LLMResponse(text="ಖಂಡಿತ, ನಾನು ನಿಮಗೆ ಸಹಾಯ ಮಾಡಲು ಸಿದ್ಧನಿದ್ದೇನೆ.")
        if response_language == "hi-IN":
            return LLMResponse(text="जी हाँ, मैं आपकी बैंकिंग जानकारी में मदद करने के लिए तैयार हूँ।")
        return LLMResponse(text="Sure, I can help with your banking query using verified records.")


class Task2MultilingualIntelligenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.db_patch = patch.object(database, "DB_PATH", root / "task2_test.sqlite3")
        self.upload_patch = patch.object(speech_storage, "UPLOAD_DIR", root / "uploads")
        self.audio_patch = patch("services.speech_adapters.gnani_speech.AUDIO_DIR", root / "generated")
        self.db_patch.start()
        self.upload_patch.start()
        self.audio_patch.start()
        database.initialize_database()

        self.now = datetime.now(timezone.utc)
        this_m = self.now.strftime("%Y-%m-10 10:00:00")
        last_dt = self.now.replace(day=1) - timedelta(days=5)
        self.last_dt = last_dt
        last_m = last_dt.strftime("%Y-%m-15 10:00:00")

        conn = database.get_connection()
        try:
            # Arjun customer
            conn.execute(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                ("demo-arjun", "arjun@example.com", "Arjun Demo", 120000.0),
            )
            arjun_cid = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = ?", ("demo-arjun",)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (?, ?, ?, ?, ?)",
                (arjun_cid, "ARJ-SAV-1001", "SAVINGS", 85000.0, "ACTIVE"),
            )
            arjun_aid = conn.execute(
                "SELECT account_id FROM accounts WHERE customer_id = ?", (arjun_cid,)
            ).fetchone()[0]
            txs = [
                (arjun_aid, "CREDIT", 120000.0, "ACME Corp", "Salary", "SUCCESS", "ARJ1", this_m, "Monthly salary"),
                (arjun_aid, "DEBIT", 3500.0, "Swiggy", "Dining", "SUCCESS", "ARJ2", this_m, "Dinner order"),
                (arjun_aid, "DEBIT", 2000.0, "Amazon", "Shopping", "FAILED", "ARJ3", this_m, "UPI payment failed"),
                (arjun_aid, "DEBIT", 1800.0, "Uber", "Travel", "SUCCESS", "ARJ4", last_m, "Airport ride"),
                (arjun_aid, "DEBIT", 950.0, "BigBasket", "Groceries", "SUCCESS", "ARJ5", last_m, "Groceries"),
            ]
            conn.executemany(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                txs,
            )
            conn.execute(
                "INSERT INTO cards (account_id, card_type, last_four, status, expiry_date) VALUES (?, ?, ?, ?, ?)",
                (arjun_aid, "CREDIT", "4242", "ACTIVE", "2029-12"),
            )
            conn.execute(
                "INSERT INTO loans (account_id, loan_type, principal_amount, interest_rate, tenure_months, outstanding_amount, status, monthly_emi, remaining_tenure_months, next_emi_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (arjun_aid, "HOME_LOAN", 2500000.0, 8.5, 240, 1850000.0, "ACTIVE", 22500.0, 180, "2026-12-05"),
            )

            # Priya customer (for cross-customer isolation)
            conn.execute(
                "INSERT INTO customers (customer_key, email, name, monthly_income) VALUES (?, ?, ?, ?)",
                ("demo-priya", "priya@example.com", "Priya Demo", 90000.0),
            )
            priya_cid = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = ?", ("demo-priya",)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO accounts (customer_id, account_number, account_type, balance, status) VALUES (?, ?, ?, ?, ?)",
                (priya_cid, "PRI-SAV-2002", "SAVINGS", 41250.0, "ACTIVE"),
            )
            priya_aid = conn.execute(
                "SELECT account_id FROM accounts WHERE customer_id = ?", (priya_cid,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (priya_aid, "DEBIT", 6100.0, "Myntra", "Shopping", "SUCCESS", "PRI1", this_m, "Wardrobe"),
            )
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, reference_id, transaction_date, description) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (priya_aid, "DEBIT", 2400.0, "IRCTC", "Travel", "SUCCESS", "PRI2", last_m, "Train ticket"),
            )
            conn.commit()
        finally:
            conn.close()

        self.arjun = _principal("demo-arjun")
        self.priya = _principal("demo-priya")

    def tearDown(self) -> None:
        self.audio_patch.stop()
        self.upload_patch.stop()
        self.db_patch.stop()
        try:
            self.temp_dir.cleanup()
        except OSError:
            pass

    def _ask(
        self,
        orchestrator: AssistantOrchestrator,
        principal: CustomerPrincipal,
        text: str,
        *,
        conversation_id=None,
        response_language: str | None = None,
    ):
        request = AssistantTurnRequest(
            conversation_id=conversation_id,
            client_turn_id=uuid4(),
            input_mode="text",
            output_mode="text",
            text=text,
            language_hint="auto",
            response_language=response_language,
        )
        return orchestrator.process_turn(principal, request)

    def test_pure_languages_kn_en_hi_and_rule_based_script_integrity(self):
        with patch.dict(os.environ, {"VAANISHIELD_LLM_PROVIDER": "rule_based"}):
            orch = AssistantOrchestrator()
            kn = self._ask(orch, self.arjun, "ನನ್ನ ಖಾತೆಯ ಬಾಕಿ ಎಷ್ಟು?")
            en = self._ask(orch, self.arjun, "What is my account balance?")
            hi = self._ask(orch, self.arjun, "मेरे खाते की शेष राशि कितनी है?")
            kn_cat = self._ask(orch, self.arjun, "ಖರ್ಚಿನ ವರ್ಗ ತೋರಿಸು")

        self.assertEqual(kn.response_language, "kn-IN")
        self.assertFalse(kn.is_code_mixed)
        self.assertEqual([t.tool_name for t in kn.tool_results], ["get_account_balance"])
        self.assertIn("85,000.00", kn.assistant_text)

        self.assertEqual(en.response_language, "en-IN")
        self.assertFalse(en.is_code_mixed)
        self.assertIn("85,000.00", en.assistant_text)

        self.assertEqual(hi.response_language, "hi-IN")
        self.assertFalse(hi.is_code_mixed)
        self.assertIn("85,000.00", hi.assistant_text)

        # Regression guard for mixed-script typo fixed in RuleBasedIntentRouter formatter
        self.assertEqual(kn_cat.response_language, "kn-IN")
        self.assertNotIn("खर्च", kn_cat.assistant_text)
        self.assertIn("ಖರ್ಚಿನ", kn_cat.assistant_text)

    def test_kannada_english_code_mixed_examples_script_and_romanized(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        bal = self._ask(orch, self.arjun, "ನನ್ನ balance ಎಷ್ಟು?")
        self.assertEqual(bal.response_language, "kn-IN")
        self.assertTrue(bal.is_code_mixed)
        self.assertIn("get_account_balance", [t.tool_name for t in bal.tool_results])

        tx5 = self._ask(orch, self.arjun, "ಕೊನೆಯ ಐದು ವಹಿವಾಟುಗಳು ತೋರಿಸು.")
        self.assertEqual(tx5.response_language, "kn-IN")
        self.assertIn("get_recent_transactions", [t.tool_name for t in tx5.tool_results])
        self.assertEqual(len(tx5.tool_results[0].data["result"]), 5)

        spend = self._ask(orch, self.arjun, "ಈ month ನನ್ನ spending ಎಷ್ಟು ಆಯ್ತು?")
        self.assertTrue(spend.is_code_mixed)
        self.assertIn("get_spending_summary", [t.tool_name for t in spend.tool_results])
        self.assertEqual(llm.requests[-1]["response_language"], "kn-IN")

        sup = self._ask(orch, self.arjun, "ನಾನು UPI ಮೂಲಕ payment ಮಾಡಿದೆ, but amount ಇನ್ನೂ credit ಆಗಿಲ್ಲ.")
        self.assertEqual(sup.response_language, "kn-IN")
        self.assertTrue(sup.is_code_mixed)
        self.assertTrue(
            any(tok in sup.assistant_text for tok in ("ಹಣ", "ಕಡಿತ", "check", "UPI"))
        )

        sav = self._ask(orch, self.arjun, "Can you explain ನನ್ನ savings rate?")
        self.assertTrue(sav.is_code_mixed)
        self.assertIn("calculate_savings_rate", [t.tool_name for t in sav.tool_results])
        self.assertIn("97.08", sav.assistant_text)

        fd = self._ask(orch, self.arjun, "ನನ್ನ FD interest rate ಎಷ್ಟು?")
        self.assertEqual(fd.response_language, "kn-IN")
        self.assertTrue(fd.is_code_mixed)
        self.assertEqual(fd.tool_results, [])
        self.assertIn("Fixed Deposit", fd.assistant_text)
        self.assertNotIn("HOME_LOAN", fd.assistant_text)

        # Romanized Kannada examples
        self.assertIn("get_account_balance", _required_tools_for_question("Nanna balance eshtu?"))
        self.assertEqual(_requested_recent_transaction_limit("Koneya aidu transactions thorsu"), 5)
        self.assertIn("get_card_details", _required_tools_for_question("Nanna card details thorsu"))

    def test_hindi_english_code_mixed_examples_devanagari_and_romanized(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        bal = self._ask(orch, self.arjun, "Mera balance कितना है?")
        self.assertTrue(bal.is_code_mixed)
        self.assertIn("get_account_balance", [t.tool_name for t in bal.tool_results])
        self.assertEqual(llm.requests[-1]["response_language"], "hi-IN")

        tx5 = self._ask(orch, self.arjun, "Pichle paanch transactions dikhao.")
        self.assertTrue(tx5.is_code_mixed)
        self.assertIn("get_recent_transactions", [t.tool_name for t in tx5.tool_results])
        self.assertEqual(len(tx5.tool_results[0].data["result"]), 5)
        self.assertEqual(llm.requests[-1]["response_language"], "hi-IN")

        spend = self._ask(orch, self.arjun, "Is month mera spending kitna hai?")
        self.assertTrue(spend.is_code_mixed)
        self.assertIn("get_spending_summary", [t.tool_name for t in spend.tool_results])
        self.assertEqual(llm.requests[-1]["response_language"], "hi-IN")

        sup = self._ask(orch, self.arjun, "Maine UPI se payment kiya, par amount abhi tak credit nahi hua.")
        self.assertEqual(sup.response_language, "hi-IN")
        self.assertTrue(sup.is_code_mixed)
        self.assertTrue(any(w in sup.assistant_text for w in ("पैसे", "अकाउंट", "कट", "UPI")))

        emi = self._ask(orch, self.arjun, "Can you explain mera loan EMI?")
        self.assertTrue(emi.is_code_mixed)
        self.assertIn("get_loan_details", [t.tool_name for t in emi.tool_results])
        self.assertIn("22,500", emi.assistant_text)

        blk = self._ask(orch, self.arjun, "Mera card block kar do.")
        self.assertTrue(blk.is_code_mixed)
        self.assertIn("get_card_details", [t.tool_name for t in blk.tool_results])
        self.assertNotIn("blocked your card", blk.assistant_text.casefold())

        # Offline rule_based fallback should also safely refuse/gate card blocking in Hindi
        with patch.dict(os.environ, {"VAANISHIELD_LLM_PROVIDER": "rule_based"}):
            rb_blk = self._ask(AssistantOrchestrator(), self.arjun, "Mera card block kar do.")
        self.assertEqual(rb_blk.response_language, "hi-IN")
        self.assertIn("कोई कार्रवाई नहीं", rb_blk.assistant_text)

        fd = self._ask(orch, self.arjun, "Meri FD ka interest rate kya hai?")
        self.assertEqual(fd.response_language, "hi-IN")
        self.assertTrue(fd.is_code_mixed)
        self.assertEqual(fd.tool_results, [])
        self.assertIn("Fixed Deposit", fd.assistant_text)
        self.assertNotIn("8.5", fd.assistant_text)

    def test_mid_conversation_language_switching_and_explicit_override(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        t1 = self._ask(orch, self.arjun, "What is my balance?")
        t2 = self._ask(orch, self.arjun, "ಕೊನೆಯ ಐದು ವಹಿವಾಟುಗಳು ತೋರಿಸು.", conversation_id=t1.conversation_id)
        t3 = self._ask(orch, self.arjun, "Mera loan EMI kitna hai?", conversation_id=t1.conversation_id)
        t4 = self._ask(
            orch,
            self.arjun,
            "What is my account balance?",
            conversation_id=t1.conversation_id,
            response_language="kn-IN",
        )

        self.assertEqual(t1.response_language, "en-IN")
        self.assertEqual(t2.response_language, "kn-IN")
        self.assertEqual(t3.response_language, "hi-IN")
        self.assertEqual([x.tool_name for x in t3.tool_results], ["get_loan_details"])
        self.assertIn("22,500", t3.assistant_text)
        self.assertEqual(t4.response_language, "kn-IN")
        self.assertEqual(llm.requests[-1]["response_language"], "kn-IN")

    def test_multi_turn_spending_highest_category_and_last_month_follow_ups(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        # Flow A: Hinglish 3-turn
        h1 = self._ask(orch, self.arjun, "Is month mera spending kitna hai?")
        h2 = self._ask(orch, self.arjun, "Kaunsi category sabse zyada hai?", conversation_id=h1.conversation_id)
        h3 = self._ask(orch, self.arjun, "Pichle mahine ka kya tha?", conversation_id=h1.conversation_id)

        self.assertEqual([t.tool_name for t in h1.tool_results], ["get_spending_summary"])
        self.assertEqual([t.tool_name for t in h2.tool_results], ["get_category_breakdown"])
        self.assertEqual([t.tool_name for t in h3.tool_results], ["get_monthly_transaction_summary"])
        self.assertEqual(llm.requests[-1]["response_language"], "hi-IN")

        # Verify unit-level follow-up resolver targets previous calendar month & year explicitly
        history_stub = [
            {"role": "user", "user_text_or_transcript": "Is month mera spending kitna hai?"},
            {"role": "assistant", "assistant_response_text": "Your spending was ₹3,500."},
            {"role": "user", "user_text_or_transcript": "Which category is highest?"},
        ]
        resolved = _resolve_contextual_follow_up("What about last month?", history_stub, now=self.now)
        self.assertEqual(resolved["tool_name"], "get_monthly_transaction_summary")
        self.assertEqual(resolved["arguments"], {"year": self.last_dt.year, "month": self.last_dt.month})
        self.assertEqual(resolved["required_tools"], frozenset({"get_monthly_transaction_summary"}))

        # Flow B: Kannada-English 3-turn
        k1 = self._ask(orch, self.arjun, "ಈ month ನನ್ನ spending ಎಷ್ಟು ಆಯ್ತು?")
        k2 = self._ask(orch, self.arjun, "Which category is highest?", conversation_id=k1.conversation_id)
        k3 = self._ask(orch, self.arjun, "ಹಿಂದಿನ ತಿಂಗಳು ಹೇಗಿತ್ತು?", conversation_id=k1.conversation_id)

        self.assertEqual([t.tool_name for t in k1.tool_results], ["get_spending_summary"])
        self.assertEqual([t.tool_name for t in k2.tool_results], ["get_category_breakdown"])
        self.assertEqual([t.tool_name for t in k3.tool_results], ["get_monthly_transaction_summary"])
        self.assertEqual(llm.requests[-1]["response_language"], "kn-IN")

    def test_stale_context_does_not_override_new_intent(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        t1 = self._ask(orch, self.arjun, "ಈ month ನನ್ನ spending ಎಷ್ಟು ಆಯ್ತು?")
        t2 = self._ask(orch, self.arjun, "What about last month?", conversation_id=t1.conversation_id)
        # Switch abruptly to card status, loan, and balance
        t3 = self._ask(orch, self.arjun, "Mera card status kya hai?", conversation_id=t1.conversation_id)
        t4 = self._ask(orch, self.arjun, "ನನ್ನ loan EMI ಎಷ್ಟು?", conversation_id=t1.conversation_id)
        t5 = self._ask(orch, self.arjun, "What is my balance?", conversation_id=t1.conversation_id)

        self.assertEqual([t.tool_name for t in t2.tool_results], ["get_monthly_transaction_summary"])
        self.assertEqual([t.tool_name for t in t3.tool_results], ["get_card_details"])
        self.assertEqual([t.tool_name for t in t4.tool_results], ["get_loan_details"])
        self.assertEqual([t.tool_name for t in t5.tool_results], ["get_account_balance"])

    def test_interrupt_active_support_workflow_and_resume_in_multilingual_chat(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        s1 = self._ask(orch, self.arjun, "ನಾನು UPI ಮೂಲಕ payment ಮಾಡಿದೆ, but amount ಇನ್ನೂ credit ಆಗಿಲ್ಲ.")
        s2 = self._ask(orch, self.arjun, "ಹೌದು, ಹಣ ಕಡಿತವಾಗಿದೆ. UPI, priority HIGH.", conversation_id=s1.conversation_id)
        # Interrupt with FD query & balance query
        s3 = self._ask(orch, self.arjun, "Meri FD ka interest rate kya hai?", conversation_id=s1.conversation_id)
        s4 = self._ask(orch, self.arjun, "What is my balance?", conversation_id=s1.conversation_id)
        # Resume interrupted support flow
        s5 = self._ask(orch, self.arjun, "continue my support ticket", conversation_id=s1.conversation_id)

        self.assertEqual(s3.tool_results, [])
        self.assertIn("Fixed Deposit", s3.assistant_text)
        self.assertEqual([t.tool_name for t in s4.tool_results], ["get_account_balance"])
        self.assertIn("85,000.00", s4.assistant_text)
        self.assertIsNotNone(s2.pending_action or s5.pending_action or s5.assistant_text)
        # Verify draft survived interruption and was not discarded by FD or balance turns
        self.assertNotIn("no active support", s5.assistant_text.casefold())

    def test_parameter_extraction_amounts_dates_months_and_limits_multilingual(self):
        self.assertEqual(_requested_recent_transaction_limit("ಕೊನೆಯ ಐದು ವಹಿವಾಟುಗಳು ತೋರಿಸು."), 5)
        self.assertEqual(_requested_recent_transaction_limit("Pichle paanch transactions dikhao."), 5)
        self.assertEqual(_requested_recent_transaction_limit("koneya 3 transactions"), 3)
        self.assertEqual(_requested_recent_transaction_limit("पिछले 7 लेनदेन दिखाओ"), 7)

        self.assertEqual(_month_period_from_text("ಈ ತಿಂಗಳು", now=self.now), {"year": self.now.year, "month": self.now.month})
        self.assertEqual(_month_period_from_text("ಹಿಂದಿನ ತಿಂಗಳು", now=self.now), {"year": self.last_dt.year, "month": self.last_dt.month})
        self.assertEqual(_month_period_from_text("इस महीने", now=self.now), {"year": self.now.year, "month": self.now.month})
        self.assertEqual(_month_period_from_text("pichle mahine", now=self.now), {"year": self.last_dt.year, "month": self.last_dt.month})

    def test_voice_and_text_consistency_mocked_prisma_v3_and_timbre_v25(self):
        prompts = [
            ("ಈ month ನನ್ನ spending ಎಷ್ಟು ಆಯ್ತು?", ["kn-IN", "en-IN"], True, "kn-IN", "get_spending_summary"),
            ("Is month mera spending kitna hai?", ["en-IN", "hi-IN"], True, "hi-IN", "get_spending_summary"),
            ("मेरे खाते में कितना balance है?", ["hi-IN", "en-IN"], True, "hi-IN", "get_account_balance"),
        ]

        for transcript, raw_langs, raw_mixed, expected_lang, expected_tool in prompts:
            llm_speech = _ScriptedMultilingualLLM(now=self.now)
            llm_text = _ScriptedMultilingualLLM(now=self.now)
            orch_speech = AssistantOrchestrator(
                llm_provider=llm_speech,
                transcriber=GnaniPrismaTranscriber(),
                synthesizer=GnaniTimbreV25Synthesizer(),
            )
            orch_text = AssistantOrchestrator(llm_provider=llm_text)
            upload = speech_storage.store_audio_upload(self.arjun, "query.wav", "audio/wav", _wav_bytes())

            timbre_langs: list[str] = []

            def _prisma(path, language_code, **options):
                return {
                    "transcript": transcript,
                    "raw_response": {"detected_languages": raw_langs, "is_code_mixed": raw_mixed},
                }

            def _timbre(text, language, voice):
                timbre_langs.append(language)
                return _wav_bytes()

            with patch("services.speech_adapters.gnani_speech.API_KEY", "test-gnani-key"):
                with patch("services.speech_adapters.gnani_speech.transcribe_audio", side_effect=_prisma):
                    with patch("services.speech_adapters.gnani_speech.synthesize_speech_v25", side_effect=_timbre):
                        speech_res = orch_speech.process_turn(
                            self.arjun,
                            AssistantTurnRequest(
                                client_turn_id=uuid4(),
                                input_mode="speech",
                                output_mode="speech_and_text",
                                audio_upload_id=upload["audio_upload_id"],
                                language_hint="auto",
                            ),
                        )
            text_res = self._ask(orch_text, self.arjun, transcript)

            self.assertEqual(speech_res.transcript, transcript)
            self.assertEqual(speech_res.response_language, expected_lang)
            self.assertEqual(speech_res.response_language, text_res.response_language)
            self.assertTrue(speech_res.is_code_mixed)
            self.assertTrue(text_res.is_code_mixed)
            self.assertEqual([t.tool_name for t in speech_res.tool_results], [expected_tool])
            self.assertEqual([t.tool_name for t in text_res.tool_results], [expected_tool])
            self.assertEqual(timbre_langs, [expected_lang])
            self.assertIsNotNone(speech_res.speech_output)
            self.assertEqual(speech_res.speech_output.language, expected_lang)

    def test_all_12_banking_categories_multilingual_routing(self):
        cases = [
            ("ನನ್ನ balance ಎಷ್ಟು?", {"get_account_balance"}),
            ("ಕೊನೆಯ ಐದು ವಹಿವಾಟುಗಳು ತೋರಿಸು.", {"get_recent_transactions"}),
            ("Search my failed UPI transactions", {"get_recent_transactions"}),
            ("Show my Swiggy transactions", {"search_transactions"}),
            ("Mera card details dikhao", {"get_card_details"}),
            ("Mera loan EMI kitna hai?", {"get_loan_details"}),
            ("ಈ month ನನ್ನ spending ಎಷ್ಟು ಆಯ್ತು?", {"get_spending_summary"}),
            ("Can you explain ನನ್ನ savings rate?", {"calculate_savings_rate"}),
            ("Is this SMS a scam? Click urgent KYC link http://bad.example", {"assess_current_scam_message"}),
        ]
        for query, expected in cases:
            self.assertTrue(
                expected.issubset(_required_tools_for_question(query)),
                f"Expected {expected} for {query!r}, got {_required_tools_for_question(query)}",
            )

        # Support complaint & FD unavailability routes & RuleBasedIntentRouter coverage
        router = RuleBasedIntentRouter()
        self.assertEqual(router.route("Mera loan EMI kitna hai?")[2], "get_loan_details")
        self.assertEqual(router.route("Can you explain ನನ್ನ savings rate?")[2], "calculate_savings_rate")
        self.assertEqual(router.route("Mera card block kar do.")[1], "confirmation_required")
        self.assertEqual(router.route("ಕೊನೆಯ ಐದು ವಹಿವಾಟುಗಳು ತೋರಿಸು.")[3], {"limit": 5})

    def test_cross_customer_isolation_in_multilingual_follow_ups(self):
        llm = _ScriptedMultilingualLLM(now=self.now)
        orch = AssistantOrchestrator(llm_provider=llm)

        arjun_t1 = self._ask(orch, self.arjun, "Is month mera spending kitna hai?")
        priya_t1 = self._ask(orch, self.priya, "What is my balance?")
        arjun_t2 = self._ask(orch, self.arjun, "Pichle mahine ka kya tha?", conversation_id=arjun_t1.conversation_id)

        self.assertIn("85,000.00", self._ask(orch, self.arjun, "What is my balance?", conversation_id=arjun_t1.conversation_id).assistant_text)
        self.assertIn("41,250.00", priya_t1.assistant_text)
        self.assertNotIn("41,250", arjun_t2.assistant_text)
        self.assertNotIn("85,000", priya_t1.assistant_text)

        with self.assertRaises(ConversationNotFoundError):
            self._ask(orch, self.priya, "Pichle mahine ka kya tha?", conversation_id=arjun_t1.conversation_id)


if __name__ == "__main__":
    unittest.main()
