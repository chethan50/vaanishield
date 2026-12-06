"""Tests for the autonomous Vaani agent: forms, confirmation, grounding and the tool loop."""

import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from backend.api_models import ConfirmationRequest, PendingAction
from services import database
from services.conversation_service import create_conversation
from services.principal import CustomerPrincipal
from services.vaani_agent import agent as agent_mod
from services.vaani_agent import insights, products
from services.vaani_agent import service_requests as sr
from services.vaani_agent.llm import ChatResult, ToolCall


def _principal(key="demo-arjun"):
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now, now + timedelta(hours=1))


def _balance(principal):
    conn = database.get_connection()
    try:
        return float(conn.execute(
            """SELECT a.balance FROM accounts a JOIN customers c ON c.customer_id = a.customer_id
               WHERE c.customer_key = ? AND a.status = 'ACTIVE' ORDER BY a.balance DESC LIMIT 1""",
            (principal.customer_key,),
        ).fetchone()[0])
    finally:
        conn.close()


class HelperTests(unittest.TestCase):
    def test_indian_rupee_format(self):
        self.assertEqual(agent_mod.inr(374386.82), "₹3,74,386.82")
        self.assertEqual(agent_mod.inr(300000), "₹3,00,000")
        self.assertEqual(agent_mod.inr(999), "₹999")

    def test_confirmation_phrases_are_strict(self):
        for text in ("yes", "Yes please", "ok go ahead", "haan", "confirm", "yes confirm"):
            self.assertTrue(agent_mod.is_affirmative(text), text)
        for text in ("yes, but change the tenure", "what is my balance", "yes and also pay my bill"):
            self.assertFalse(agent_mod.is_affirmative(text), text)
        for text in ("no", "cancel it", "nahi"):
            self.assertTrue(agent_mod.is_decline(text), text)

    def test_safe_calculate_rejects_code(self):
        self.assertEqual(agent_mod.safe_calculate("(75000-41000)/75000*100"), 45.3333)
        with self.assertRaises(ValueError):
            agent_mod.safe_calculate("__import__('os').system('echo')")

    def test_ungrounded_numbers_flags_invented_figures(self):
        evidence = '{"monthly_emi": 10036, "amount": 300000}'
        self.assertEqual(agent_mod.ungrounded_numbers("EMI ₹10,036 for 3 lakh in 2026", evidence), [])
        self.assertEqual(agent_mod.ungrounded_numbers("You will save ₹5,555", evidence), ["5,555"])

    def test_spoken_text_has_no_brackets_codes_lists_or_repeats(self):
        spoken = agent_mod.speech_from_text(
            "Choose:\n1. **Regular Savings** (Savings)\n2. Savings Max\nReference: **SR-ABCDEF0123456789**\n"
            "- Balance: Rs.5,000 in Savings xx0001 💰", has_confirmation=True)
        self.assertNotIn("(", spoken)
        self.assertNotIn("SR-", spoken)
        self.assertNotIn("**", spoken)
        self.assertNotIn("💰", spoken)
        self.assertIn("ending 0001", spoken)
        self.assertNotRegex(spoken.casefold(), r"\bsavings savings\b")
        self.assertIn("say yes", spoken)

    def test_tool_selection_sends_only_what_a_message_needs(self):
        def names(text, **kw):
            return {tool["name"] for tool in agent_mod.select_tools(text, **kw)}

        all_names = {tool["name"] for tool in agent_mod.TOOLS}
        spending = names("How much did I spend this month?")
        self.assertIn("search_transactions", spending)
        self.assertNotIn("prepare_service_form", spending)
        self.assertIn("show_all_tools", spending)
        self.assertEqual(names("What's my balance?"), {"get_my_overview", "calculate", "show_all_tools"})
        self.assertIn("card_security_action", names("Freeze my debit card"))
        self.assertIn("prepare_service_form", names("Send 2000 to Mom"))
        self.assertIn("get_live_ipos", names("Any IPOs open today?"))
        self.assertIn("raise_support_ticket", names("My transfer failed, raise a complaint"))
        self.assertEqual(names("hi Vaani"), {"get_my_overview", "calculate", "show_all_tools"})
        self.assertIn("prepare_service_form", names("hi", has_open_forms=True))
        # Common Hindi/Kannada banking words route too, so those questions stay small.
        kannada_account = names("ನನ್ನ ಖಾತೆಯಲ್ಲಿ ಎಷ್ಟು ಹಣ ಇದೆ?")
        self.assertIn("get_my_overview", kannada_account)
        self.assertLess(len(kannada_account), len(all_names))
        self.assertIn("pay_loan_emi", names("मेरी पर्सनल लोन की इस महीने की EMI अभी भर दो।"))
        self.assertIn("finance_calculator", names("FD maturity for 2 lakh?"))
        # Unclear messages (short follow-ups, nothing recognisable) keep every tool, exactly as before.
        self.assertEqual(names("ಸರಿ, ಮುಂದುವರಿಸಿ"), all_names)
        self.assertEqual(names("make it 5000"), all_names)

    def test_spoken_line_is_split_from_screen_text(self):
        text, spoken = agent_mod.split_spoken_line("Line one\n- item\nSPOKEN: Say this aloud, please.")
        self.assertEqual(text, "Line one\n- item")
        self.assertEqual(spoken, "Say this aloud, please.")
        self.assertEqual(agent_mod.split_spoken_line("No spoken line here."), ("No spoken line here.", None))

    def test_agent_mode_is_off_under_tests(self):
        self.assertFalse(agent_mod.agent_mode_enabled())

    def test_emi_and_deposit_math(self):
        self.assertAlmostEqual(products.emi(300000, 12.5, 36), 10036.1, delta=1)
        self.assertEqual(products.deposit_rate(24), 7.0)
        self.assertGreater(products.fd_maturity(100000, 6.8, 12), 106900)


class ServiceFormTests(unittest.TestCase):
    def setUp(self):
        self.principal = _principal()
        self.conversation_id = create_conversation(self.principal)["conversation_id"]
        self.turn_id = str(uuid4())

    def test_missing_fields_are_reported_and_profile_autofills(self):
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "fund_transfer", {"amount": "500"})
        self.assertEqual(state["status"], "DRAFT")
        missing = {item["field"] for item in state["missing"]}
        self.assertIn("beneficiary_name", missing)
        filled = {item["field"]: item for item in state["filled"]}
        self.assertEqual(filled["account"]["source"], "profile")
        self.assertEqual(filled["amount"]["value"], "₹500")

    def test_invalid_values_are_rejected_with_reasons(self):
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "new_credit_card",
                                {"pan_number": "12345"})
        self.assertTrue(any("PAN" in error for error in state["errors"]))
        self.assertFalse(state["ready"])

    def test_full_transfer_confirms_once_and_debits_balance(self):
        before = _balance(self.principal)
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "fund_transfer", {
            "beneficiary_name": "Ravi", "beneficiary_upi_or_account": "ravi@okaxis", "amount": "250",
        })
        self.assertEqual(state["status"], "AWAITING_CONFIRMATION")
        pending = PendingAction.model_validate(sr.pending_action_payload(self.principal, state["request_ref"]))
        self.assertEqual(pending.action.action_type, "submit_service_request")

        result = sr.confirm(self.principal, pending.confirmation_id, request_ref=state["request_ref"], confirmed=True)
        self.assertEqual(result["status"], "executed")
        self.assertAlmostEqual(_balance(self.principal), before - 250, places=2)
        with self.assertRaises(LookupError):
            sr.confirm(self.principal, pending.confirmation_id, request_ref=state["request_ref"], confirmed=True)

    def test_other_customer_cannot_confirm(self):
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "mobile_recharge",
                                {"operator": "Jio", "amount": "199", "mobile_number": "9876543210"})
        payload = sr.pending_action_payload(self.principal, state["request_ref"])
        with self.assertRaises(LookupError):
            sr.confirm(_principal("demo-priya"), payload["confirmation_id"], request_ref=state["request_ref"], confirmed=True)

    def test_insufficient_balance_blocks_confirmation(self):
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "fund_transfer", {
            "beneficiary_name": "Ravi", "beneficiary_upi_or_account": "ravi@okaxis", "amount": "99999999",
        })
        self.assertFalse(state["ready"])
        self.assertTrue(any("balance" in error.lower() or "upi allows" in error.lower() for error in state["errors"]))

    def test_decline_cancels_without_side_effects(self):
        before = _balance(self.principal)
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "open_fixed_deposit",
                                {"amount": "5000", "tenure_months": "12"})
        payload = sr.pending_action_payload(self.principal, state["request_ref"])
        result = sr.confirm(self.principal, payload["confirmation_id"], request_ref=state["request_ref"], confirmed=False)
        self.assertEqual(result["status"], "declined")
        self.assertEqual(_balance(self.principal), before)

    def test_confirmation_endpoint_routes_service_requests(self):
        from services.pending_action_service import confirm_pending_action

        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "cheque_book", {
            "leaves": "25", "address_line_1": "42 MG Road", "city": "Bengaluru", "state": "Karnataka", "postal_code": "560038",
        })
        payload = sr.pending_action_payload(self.principal, state["request_ref"])
        response = confirm_pending_action(self.principal, payload["confirmation_id"], ConfirmationRequest(
            confirmed=True, conversation_id=self.conversation_id, original_turn_id=payload["original_turn_id"],
            action_type="submit_service_request", request_ref=state["request_ref"],
        ))
        self.assertEqual(response.status, "executed")
        self.assertIn(state["request_ref"], response.action_result.summary)

    def test_only_blocked_cards_can_be_removed_and_they_leave_the_card_list(self):
        from services.banking_service import get_card_details

        ctx = sr.customer_context(self.principal)
        active = next((l for l, c in ctx["cards_by_label"].items() if c["status"] == "ACTIVE"), None)
        blocked = next((l for l, c in ctx["cards_by_label"].items() if c["status"] == "BLOCKED"), None)
        if active:
            refused = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "remove_blocked_card", {"card": active})
            self.assertFalse(refused["ready"])
        if not blocked:
            self.skipTest("No blocked card in the disposable database")
        last_four = ctx["cards_by_label"][blocked]["last_four"]
        state = sr.prepare_form(self.principal, self.conversation_id, self.turn_id, "remove_blocked_card", {"card": blocked})
        payload = sr.pending_action_payload(self.principal, state["request_ref"])
        sr.confirm(self.principal, payload["confirmation_id"], request_ref=state["request_ref"], confirmed=True)
        remaining = get_card_details(ctx["customer"]["customer_id"])
        self.assertNotIn(last_four, [c["last_four"] for c in remaining])

    def test_loan_preview_uses_income_and_existing_emis(self):
        ctx = sr.customer_context(self.principal)
        assessment = sr.loan_assessment(ctx, "PERSONAL", 300000, 36, None)
        self.assertEqual(assessment["interest_rate_pct"], products.LOANS["PERSONAL"]["rate"])
        self.assertIn(assessment["pre_assessment"], {"PRE_APPROVED", "UNDER_REVIEW", "LIKELY_DECLINED"})
        self.assertGreater(assessment["monthly_emi"], 0)


class EverydayServiceTests(unittest.TestCase):
    """The YONO-style services: payees, schedules, cheques, deposits, schemes, SIP, tax, profile."""

    def setUp(self):
        self.principal = _principal()
        self.conversation_id = create_conversation(self.principal)["conversation_id"]

    def _run(self, service, fields):
        state = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), service, fields)
        self.assertEqual(state["status"], "AWAITING_CONFIRMATION", (service, state["missing"], state["errors"]))
        payload = sr.pending_action_payload(self.principal, state["request_ref"])
        PendingAction.model_validate(payload)
        return sr.confirm(self.principal, payload["confirmation_id"], request_ref=state["request_ref"], confirmed=True)

    def test_saved_payee_fills_a_later_transfer(self):
        nickname = f"Mom{uuid4().hex[:4]}"
        self._run("add_beneficiary", {"nickname": nickname, "payee_name": "Lakshmi Sharma",
                                      "beneficiary_upi_or_account": "lakshmi@okicici"})
        state = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "fund_transfer",
                                {"beneficiary_name": nickname, "amount": "100"})
        filled = {f["field"]: f for f in state["filled"]}
        self.assertEqual(filled["beneficiary_upi_or_account"]["value"], "lakshmi@okicici")
        self.assertEqual(filled["beneficiary_upi_or_account"]["source"], "saved payee")
        self.assertEqual(state["status"], "AWAITING_CONFIRMATION")

    def test_fd_loan_marks_lien_and_blocks_premature_closure(self):
        self._run("open_fixed_deposit", {"amount": "20000", "tenure_months": "12"})
        fd_label = next(label for label, fd in sr.customer_context(self.principal)["fds_by_label"].items()
                        if fd["amount"] == 20000 and not fd["lien"])
        before = _balance(self.principal)
        loan = self._run("loan_against_fd", {"fd": fd_label, "amount": "15000", "tenure_months": "6"})
        self.assertEqual(loan["outcome"], "DISBURSED")
        self.assertAlmostEqual(_balance(self.principal), before + 15000, places=2)
        blocked = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "close_fixed_deposit", {"fd": fd_label})
        self.assertTrue(any("loan" in e.lower() for e in blocked["errors"]))
        too_much = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "loan_against_fd",
                                   {"fd": fd_label, "amount": "19000", "tenure_months": "6"})
        self.assertFalse(too_much["ready"])

    def test_premature_fd_closure_credits_principal(self):
        self._run("open_fixed_deposit", {"amount": "10000", "tenure_months": "6"})
        fd_label = next(label for label, fd in sr.customer_context(self.principal)["fds_by_label"].items()
                        if fd["amount"] == 10000 and not fd["lien"])
        before = _balance(self.principal)
        result = self._run("close_fixed_deposit", {"fd": fd_label})
        self.assertEqual(result["outcome"], "CLOSED")
        self.assertGreaterEqual(_balance(self.principal), before + 10000 - 0.01)
        self.assertNotIn(fd_label, sr.customer_context(self.principal)["fds_by_label"])

    def test_cheque_services_and_fees(self):
        before = _balance(self.principal)
        self._run("stop_cheque", {"cheque_from": "100101", "cheque_to": "100103", "reason": "Lost"})
        self.assertAlmostEqual(_balance(self.principal), before - 300, places=2)
        small = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "positive_pay",
                                {"cheque_number": "100104", "cheque_date": "today", "amount": "20000", "payee_name": "X"})
        self.assertFalse(small["ready"])
        self._run("positive_pay", {"cheque_number": "100105", "cheque_date": "today", "amount": "75000", "payee_name": "Ravi"})

    def test_government_schemes_respect_age_and_debit_premiums(self):
        too_old = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "enroll_pmjjby",
                                  {"age": "55", "nominee_name": "Asha", "nominee_relation": "Spouse"})
        self.assertFalse(too_old["ready"])
        before = _balance(self.principal)
        self._run("enroll_pmsby", {"age": "30", "nominee_name": "Asha", "nominee_relation": "Spouse"})
        self.assertAlmostEqual(_balance(self.principal), before - 20, places=2)
        apy = self._run("enroll_apy", {"age": "29", "monthly_pension": "5000", "nominee_name": "Asha", "nominee_relation": "Spouse"})
        self.assertEqual(apy["outcome"], "ENROLLED")
        ssy = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "open_ssy",
                              {"girl_name": "Anu", "girl_age": "12", "guardian_relation": "Father", "initial_deposit": "1000"})
        self.assertFalse(ssy["ready"])
        self._run("open_ppf", {"initial_deposit": "5000", "nominee_name": "Asha", "nominee_relation": "Spouse"})

    def test_card_controls_sip_tax_schedule_and_profile(self):
        ctx = sr.customer_context(self.principal)
        active = next((l for l, c in ctx["cards_by_label"].items() if c["status"] == "ACTIVE"), None)
        if active:
            self._run("card_controls", {"card": active, "international_usage": "Yes", "atm_withdrawals": "No"})
            card_id = sr.customer_context(self.principal)["cards_by_label"][active]["card_id"]
            self.assertEqual(sr.customer_context(self.principal)["card_controls"][card_id]["international"], "Yes")
        self._run("start_sip", {"fund": "VaaniShield Flexi Cap Fund", "monthly_amount": "2000"})
        self._run("submit_form_15g_15h", {"form": "15G", "pan_number": "ABCDE1234F", "estimated_income": "180000"})
        self._run("scheduled_transfer", {"beneficiary_name": "Landlord", "beneficiary_upi_or_account": "owner@okaxis",
                                         "amount": "15000", "start_date": "tomorrow", "installments": "11"})
        self._run("bill_autopay", {"biller_category": "Electricity", "biller_name": "BESCOM",
                                   "consumer_number": "7712345", "max_amount": "3000"})
        self._run("update_mobile", {"new_mobile": "9876501234"})
        self.assertEqual(sr.customer_context(self.principal)["customer"]["phone"], "9876501234")


class InsightTests(unittest.TestCase):
    def test_analysis_produces_numeric_recommendations(self):
        report = insights.analyze_spending(_principal(), 3)
        if not report.get("has_data"):
            self.skipTest("No transactions in the disposable database")
        self.assertIn("recommendations", report)
        self.assertTrue(report["recommendations"])
        self.assertIsInstance(report["average_monthly_spending"], int)


class _ScriptedLLM:
    available = True

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        return self.script.pop(0) if self.script else ChatResult(text="Done.")


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        self.principal = _principal()
        self.conversation_id = create_conversation(self.principal)["conversation_id"]

    def test_agent_fills_form_then_text_yes_executes(self):
        llm = _ScriptedLLM([
            ChatResult(text="", tool_calls=[ToolCall("c1", "prepare_service_form", {
                "service": "mobile_recharge", "fields": {"operator": "Airtel", "amount": "299", "mobile_number": "9876543210"},
            })], model="test:model"),
            ChatResult(text="Your ₹299 Airtel recharge is ready. Tap Confirm or reply yes.", model="test:model"),
        ])
        agent = agent_mod.VaaniAgent(llm=llm)
        first = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "Recharge my Airtel number with 299")
        self.assertIsNotNone(first["pending_action"])
        PendingAction.model_validate(first["pending_action"])
        self.assertEqual(first["tool_results"][0]["status"], "needs_confirmation")

        before = _balance(self.principal)
        second = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "yes")
        self.assertIn("Done", second["text"])
        self.assertAlmostEqual(_balance(self.principal), before - 299, places=2)
        self.assertEqual(len(llm.calls), 2, "a plain 'yes' must not need another model call")

    def test_voice_turns_get_a_natural_spoken_version(self):
        long_reply = ("Here is your plan:\n1. **Trim shopping** (30%) saves ₹3,100 a month\n"
                      "2. **Trim dining** saves ₹900 a month\n3. Start an RD of ₹14,500 a month at 6.8%\n"
                      "4. Keep your emergency fund in the savings account and review subscriptions every month\n"
                      "5. Move salary-day surplus into the RD first, so money you would otherwise spend is saved\n"
                      "6. Check dining apps weekly and set a monthly cap so small orders do not add up unnoticed\n"
                      "7. Review the plan again next month once the December salary and EMI have gone through\n"
                      "Reference: SR-ABCDEF0123456789")
        spoken = ("You could save about ₹4,000 a month by trimming shopping and dining, "
                  "and putting ₹14,500 a month into a recurring deposit at 6.8%.")
        llm = _ScriptedLLM([ChatResult(text=f"{long_reply}\nSPOKEN: {spoken}", model="t:m")])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()),
                                                     "savings plan from 3100, 900, 4000 and 14500 at 6.8",
                                                     want_speech=True)
        self.assertEqual(out["text"], long_reply, "the SPOKEN line never shows on screen")
        self.assertTrue(out["speech_text"].startswith("You could save about"))
        self.assertNotIn("SR-", out["speech_text"])
        self.assertEqual(len(llm.calls), 1, "the spoken version comes from the same model call")

    def test_long_voice_reply_without_spoken_line_is_shortened_without_a_model_call(self):
        long_reply = ("Here are your options:\n" + "\n".join(
            f"{i}. Option {i} pays a fixed monthly amount and suits a different goal, see the card for details"
            for i in range(1, 8)) + "\nReference: SR-ABCDEF0123456789")
        llm = _ScriptedLLM([ChatResult(text=long_reply, model="t:m")])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()),
                                                     "what are my options", want_speech=True)
        self.assertEqual(len(llm.calls), 1)
        self.assertLessEqual(len(out["speech_text"]), 400)
        self.assertTrue(out["speech_text"].endswith("full details on your screen."))
        self.assertNotIn("SR-", out["speech_text"])

    def test_simple_lookups_are_answered_without_a_model_call(self):
        llm = _ScriptedLLM([])
        agent = agent_mod.VaaniAgent(llm=llm)
        balance = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "What's my balance?",
                                 want_speech=True)
        self.assertIn(agent_mod.inr(_balance(self.principal)), balance["text"])
        self.assertEqual(balance["tool_results"][0]["tool_name"], "get_my_overview")
        self.assertIn("account balance is", balance["speech_text"])
        recent = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "show my last 3 transactions")
        self.assertEqual(recent["text"].count("\n- "), 3)
        cards = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "Hey Vaani, show my cards")
        self.assertIn("card", cards["text"])
        self.assertEqual(llm.calls, [], "balance, recent transactions and cards need no model call")

    def test_instant_answers_only_for_short_clear_english_questions(self):
        self.assertEqual(agent_mod.instant_kind("What is my balance"), ("balance", 5))
        self.assertEqual(agent_mod.instant_kind("how much money do I have?"), ("balance", 5))
        self.assertEqual(agent_mod.instant_kind("last ten transactions please"), ("transactions", 10))
        self.assertEqual(agent_mod.instant_kind("what cards do I have"), ("cards", 5))
        for text in ("What will my balance be after paying rent?", "balance after my FD matures",
                     "show my last 3 transactions at Swiggy", "block my cards", "and my balance?"):
            self.assertIsNone(agent_mod.instant_kind(text), text)
        self.assertIsNone(agent_mod.instant_kind("What is my balance", "hi-IN"), "other languages use the model")

    def test_model_can_unlock_all_tools_mid_turn(self):
        seen_tools = []

        class _RecordingLLM(_ScriptedLLM):
            def chat(self, messages, tools=None, **kwargs):
                seen_tools.append([tool["name"] for tool in tools or []])
                return super().chat(messages, tools, **kwargs)

        llm = _RecordingLLM([
            ChatResult(text="", tool_calls=[ToolCall("c1", "show_all_tools", {})], model="t:m"),
            ChatResult(text="Here you go.", model="t:m"),
        ])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()),
                                                     "hello Vaani")
        self.assertEqual(out["text"], "Here you go.")
        self.assertNotIn("prepare_service_form", seen_tools[0], "a greeting starts with the core tools only")
        self.assertEqual(set(seen_tools[1]) - {"show_all_tools"}, {t["name"] for t in agent_mod.TOOLS})
        self.assertEqual(out["tool_results"], [], "unlocking tools is not shown to the customer")

    def test_two_forms_in_one_reply_get_two_cards_and_one_yes_confirms_both(self):
        llm = _ScriptedLLM([
            ChatResult(text="", tool_calls=[
                ToolCall("c1", "prepare_service_form", {"service": "enroll_pmsby", "fields": {
                    "age": "30", "nominee_name": "Asha", "nominee_relation": "Spouse"}}),
                ToolCall("c2", "prepare_service_form", {"service": "enroll_pmjjby", "fields": {
                    "age": "30", "nominee_name": "Asha", "nominee_relation": "Spouse"}}),
            ], model="t:m"),
            ChatResult(text="Both enrolment forms are ready. Tap Confirm or reply yes.", model="t:m"),
        ])
        agent = agent_mod.VaaniAgent(llm=llm)
        turn_id = str(uuid4())
        first = agent.run_turn(self.principal, self.conversation_id, turn_id, "Enrol me in PMSBY and PMJJBY, I'm 30, wife Asha")
        cards = [r["data"]["pending_action"] for r in first["tool_results"] if (r.get("data") or {}).get("pending_action")]
        self.assertEqual(len(cards), 2)
        before = _balance(self.principal)
        second = agent.run_turn(self.principal, self.conversation_id, str(uuid4()), "yes")
        self.assertEqual(second["text"].count("Done"), 2)
        self.assertAlmostEqual(_balance(self.principal), before - 456, places=2)

    def test_typed_yes_submits_a_pending_support_ticket(self):
        from services.agent_tools import execute_tool
        from services.conversation_service import save_user_turn

        turn = save_user_turn(self.principal, self.conversation_id, input_type="text", text_or_transcript="raise ticket",
                              input_language="en-IN", requested_output_mode="text", processing_status="completed",
                              client_turn_id=str(uuid4()))
        execute_tool("propose_support_ticket", self.principal,
                     {"category": "transaction", "priority": "HIGH", "subject": "Transfer not received"},
                     conversation_id=self.conversation_id, original_turn_id=turn["turn_id"])
        llm = _ScriptedLLM([])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()), "yes")
        self.assertIn("Ticket", out["text"])
        self.assertEqual(out["tool_results"][0]["tool_name"], "confirm_pending_action")
        self.assertEqual(llm.calls, [], "a plain yes must not need a model call")

    def test_rankings_are_computed_and_sorted_in_code(self):
        agent = agent_mod.VaaniAgent(llm=_ScriptedLLM([]))
        ctx = {"principal": self.principal, "conversation_id": self.conversation_id, "turn_id": str(uuid4())}
        output, _ = agent._execute("search_transactions", {"transaction_type": "DEBIT", "group_by": "merchant",
                                                           "exclude_savings": True, "limit": 10}, ctx)
        totals = [row["total"] for row in output["ranked_high_to_low"]]
        self.assertEqual(totals, sorted(totals, reverse=True))
        self.assertFalse(any("fixed deposit" in row["merchant"].casefold() for row in output["ranked_high_to_low"]))

    def test_tool_errors_are_returned_to_the_model_not_raised(self):
        llm = _ScriptedLLM([
            ChatResult(text="", tool_calls=[ToolCall("c1", "prepare_service_form", {"service": "teleport"})], model="t:m"),
            ChatResult(text="That service isn't available.", model="t:m"),
        ])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()), "teleport me")
        self.assertEqual(out["tool_results"][0]["status"], "failed")
        tool_messages = [m for m in llm.calls[1] if m["role"] == "tool"]
        self.assertIn("Unknown service", tool_messages[0]["content"])

    def test_completed_actions_are_always_in_the_prompt(self):
        """A confirmed request stays known even after it leaves the recent-message window."""
        state = sr.prepare_form(self.principal, self.conversation_id, str(uuid4()), "open_fixed_deposit",
                                {"amount": "5000", "tenure_months": "12"})
        payload = sr.pending_action_payload(self.principal, state["request_ref"])
        sr.confirm(self.principal, payload["confirmation_id"], request_ref=state["request_ref"], confirmed=True)
        llm = _ScriptedLLM([ChatResult(text="Your FD reference is above.", model="t:m")])
        agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()), "what was my FD reference?")
        system_prompt = llm.calls[0][0]["content"]
        self.assertIn("COMPLETED IN THIS CHAT", system_prompt)
        self.assertIn(state["request_ref"], system_prompt)
        self.assertIn("maturity_amount", system_prompt)

    def test_echoed_tool_placeholder_is_never_returned(self):
        llm = _ScriptedLLM([
            ChatResult(text="[I called tools: search_transactions]", model="t:m"),
            ChatResult(text="You spent more on shopping in November.", model="t:m"),
        ])
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()), "compare months")
        self.assertEqual(out["text"], "You spent more on shopping in November.")

    def test_delivery_address_label_is_not_mangled(self):
        self.assertEqual(agent_mod.tidy_reply("I need your delivery address: line 1"), "I need your delivery address - line 1")

    def test_ungrounded_reply_triggers_one_correction_round(self):
        llm = _ScriptedLLM([
            ChatResult(text="Your balance is ₹9,87,654.", model="t:m"),
            ChatResult(text="I need to check your balance first.", model="t:m"),
        ])
        # A plain "balance?" is answered instantly from data; this question needs the model.
        out = agent_mod.VaaniAgent(llm=llm).run_turn(self.principal, self.conversation_id, str(uuid4()),
                                                     "balance after paying rent?")
        self.assertEqual(out["text"], "I need to check your balance first.")
        self.assertIn("[System check]", llm.calls[1][-1]["content"])


if __name__ == "__main__":
    unittest.main()
