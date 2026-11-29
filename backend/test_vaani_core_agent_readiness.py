"""Comprehensive verification suite for Vaani AI Core Agent Readiness & Demo Reliability.

Covers:
1. Priority 1: Authoritative tool metadata registry governance across all 64 tools.
2. Priority 2: Intelligent compound-request orchestration (concurrent independent reads +
   sequential dependent steps, partial failure resilience).
3. Priority 3: End-to-end banking workflow integration across all domains.
4. Priority 4: Critical reliability fixes (thread-safe public ref init, duplicate prevention).
5. Priority 5: Multi-turn conversation memory and voice pipeline readiness (Prisma V3 STT +
   Timbre V2.5 TTS).
6. Required Demonstration Scenarios A through H.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.api_models import AssistantTurnRequest, ConfirmationRequest, SpeechOutput
from services import database, loan_schedule_service, seed_data
from services.agent_tools import (
    TOOL_DEFINITIONS,
    VALID_AUTH_REQUIREMENTS,
    VALID_EFFECT_CLASSES,
    VALID_EXPOSURE_POLICIES,
    VALID_OWNERSHIP_SCOPES,
    execute_tool,
    get_tool_metadata_registry,
)
from services.assistant_service import (
    LLM_TOOL_NAMES,
    AssistantOrchestrator,
    _TOOL_PARAMETERS,
    _llm_tool_catalog,
    _required_tools_for_question,
    _validate_llm_arguments,
)
from services.conversation_service import create_conversation, get_conversation_history
from services.llm_adapters import GroqLLMProvider, MockLLMProvider
from services.llm_interfaces import LLMResponse, LLMToolCall
from services.pending_action_service import confirm_pending_action
from services.principal import CustomerPrincipal
from services.provider_egress import (
    BLOCKED_TOOLS,
    LEGACY_EGRESS_ALIASES,
    TOOL_OUTPUT_CONTRACTS,
)
from services.speech_interfaces import Transcription
from services.transaction_risk_persistence import ensure_transaction_public_refs


def make_principal(customer_key: str = "demo-arjun") -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        customer_key,
        uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


def make_text_turn(
    text: str,
    conversation_id=None,
    language: str = "en-IN",
) -> AssistantTurnRequest:
    return AssistantTurnRequest(
        conversation_id=conversation_id,
        client_turn_id=uuid4(),
        input_mode="text",
        output_mode="text",
        text=text,
        response_language=language,
    )


class ToolRegistryGovernanceTests(unittest.TestCase):
    """Priority 1: Authoritative tool metadata registry and surface reconciliation."""

    def test_tool_metadata_registry_complete_and_unique(self):
        registry = get_tool_metadata_registry()
        defined_names = [defn["name"] for defn in TOOL_DEFINITIONS]
        self.assertEqual(len(defined_names), len(set(defined_names)))
        self.assertEqual(len(registry), 64)
        self.assertEqual(set(registry.keys()), set(defined_names))

        seen_names = set()
        for name, meta in registry.items():
            self.assertNotIn(name, seen_names)
            seen_names.add(name)
            self.assertEqual(meta["name"], name)
            self.assertTrue(isinstance(meta["description"], str) and meta["description"].strip())
            self.assertTrue(isinstance(meta["handler_name"], str) and meta["handler_name"].strip())
            self.assertIn(meta["exposure_policy"], VALID_EXPOSURE_POLICIES)
            self.assertIn(meta["effect_class"], VALID_EFFECT_CLASSES)
            self.assertIn(meta["auth_requirement"], VALID_AUTH_REQUIREMENTS)
            self.assertIn(meta["ownership_scope"], VALID_OWNERSHIP_SCOPES)

    def test_model_exposed_tools_reconciled_across_all_surfaces(self):
        registry = get_tool_metadata_registry()
        defined_names = {defn["name"] for defn in TOOL_DEFINITIONS}
        exposed_names = {
            name for name, meta in registry.items() if meta["exposure_policy"] == "MODEL_EXPOSED"
        }
        catalog_names = {tool.name for tool in _llm_tool_catalog()}
        egress_contract_names = set(TOOL_OUTPUT_CONTRACTS.keys()) - set(LEGACY_EGRESS_ALIASES)

        self.assertEqual(len(exposed_names), 62)
        self.assertEqual(exposed_names, set(LLM_TOOL_NAMES))
        self.assertEqual(exposed_names, catalog_names)
        self.assertEqual(exposed_names, set(_TOOL_PARAMETERS.keys()))
        self.assertEqual(exposed_names, egress_contract_names)
        self.assertEqual(exposed_names, defined_names - set(BLOCKED_TOOLS))

        for name in exposed_names:
            meta = registry[name]
            self.assertIsNone(meta["exclusion_reason"])
            self.assertEqual(meta["egress_contract_key"], name)
            self.assertIn(name, TOOL_OUTPUT_CONTRACTS)
            self.assertEqual(set(meta["input_parameters"]), set(_TOOL_PARAMETERS[name].keys()))

    def test_blocked_tools_withheld_with_documented_exclusion_reasons(self):
        registry = get_tool_metadata_registry()
        blocked_names = {
            name for name, meta in registry.items() if meta["exposure_policy"] == "BLOCKED"
        }
        self.assertEqual(blocked_names, {"get_customer_profile", "get_customer_context"})
        self.assertTrue(blocked_names.issubset(set(BLOCKED_TOOLS)))
        self.assertFalse(blocked_names & set(LLM_TOOL_NAMES))
        self.assertFalse(blocked_names & {tool.name for tool in _llm_tool_catalog()})
        self.assertFalse(blocked_names & set(TOOL_OUTPUT_CONTRACTS.keys()))

        for name in blocked_names:
            meta = registry[name]
            self.assertEqual(meta["effect_class"], "BLOCKED")
            self.assertTrue(
                isinstance(meta["exclusion_reason"], str) and len(meta["exclusion_reason"]) > 15
            )
            self.assertEqual(meta["egress_contract_key"], "BLOCKED")

    def test_tool_schema_and_argument_validation_consistency(self):
        for tool in _llm_tool_catalog():
            declaration = GroqLLMProvider._tool_definition(tool)
            self.assertEqual(declaration["type"], "function")
            self.assertEqual(declaration["function"]["name"], tool.name)
            self.assertEqual(declaration["function"]["parameters"]["type"], "object")
            json.dumps(declaration, allow_nan=False)
            # Customer ownership identifiers must never be accepted as LLM tool arguments
            self.assertFalse(_validate_llm_arguments(tool.name, {"customer_id": 1}))
            self.assertFalse(_validate_llm_arguments(tool.name, {"customer_key": "demo-priya"}))

    def test_no_unauthorized_direct_mutation_tools_exposed(self):
        registry = get_tool_metadata_registry()
        forbidden_direct_mutations = {
            "freeze_card",
            "unfreeze_card",
            "block_card",
            "freeze_account",
            "unfreeze_account",
            "pay_loan_emi",
            "submit_account_application",
            "delete_account",
            "transfer_funds",
        }
        self.assertFalse(forbidden_direct_mutations & set(registry.keys()))
        self.assertFalse(forbidden_direct_mutations & set(LLM_TOOL_NAMES))

        for name, meta in registry.items():
            if meta["exposure_policy"] == "MODEL_EXPOSED" and (
                name.startswith("propose_")
                or name.startswith("start_")
                or name.startswith("update_")
                or name.startswith("create_")
            ):
                self.assertIn(meta["effect_class"], {"DRAFT_MUTATION", "PROPOSAL"})


class VaaniCoreAgentReadinessTests(unittest.TestCase):
    """Priorities 2–5 and Demonstration Scenarios A through H on an isolated disposable DB."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_file = Path(self.temp_dir.name) / "vaani-core-readiness.sqlite3"
        self.db_patch = patch.object(database, "DB_PATH", db_file)
        self.seed_patch = patch.object(seed_data, "DB_PATH", db_file, create=True)
        self.db_patch.start()
        self.seed_patch.start()
        seed_data.seed_database(reset=True)
        self.arjun = make_principal("demo-arjun")
        self.priya = make_principal("demo-priya")

        # Initialize repayment schedule for Arjun's loan so eligibility & EMI health tools have
        # verified schedule/repayment records.
        loans = execute_tool("get_loan_details", self.arjun, {})
        self.arjun_loan_ref = loans[0]["loan_ref"]
        loan_schedule_service.generate_loan_repayment_schedule("demo-arjun", self.arjun_loan_ref)

        # Insert one high-value unusual late-night transaction in October 2026 so
        # unusual-spending & payment-activity anomaly detectors have deterministic flagged activity.
        with contextlib.closing(database.get_connection()) as conn:
            conn.execute(
                "INSERT INTO transactions (account_id, transaction_type, amount, merchant, category, status, transaction_date) "
                "VALUES (1, 'DEBIT', 48500.0, 'MidnightCryptoDesk', 'Transfer', 'SUCCESS', '2026-10-28 02:15:00')"
            )
            conn.commit()

    def tearDown(self):
        self.seed_patch.stop()
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_canonical_four_domain_compound_request(self):
        """Priority 2 canonical example: balance + spending + unusual transactions + loan EMI affordability."""
        prompt = (
            "Check my balance, analyse this month's spending, identify unusual transactions "
            "and tell me whether I can afford another loan EMI"
        )
        required = _required_tools_for_question(prompt)
        self.assertTrue(
            {
                "get_account_balance",
                "get_monthly_transaction_summary",
                "get_spending_summary",
                "detect_unusual_spending",
                "assess_loan_eligibility",
            }.issubset(required)
        )

        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, make_text_turn(prompt))
        executed_tools = [item.tool_name for item in response.tool_results]

        self.assertIn("get_account_balance", executed_tools)
        self.assertIn("get_monthly_transaction_summary", executed_tools)
        self.assertIn("get_spending_summary", executed_tools)
        self.assertIn("detect_unusual_spending", executed_tools)
        self.assertIn("assess_loan_eligibility", executed_tools)
        self.assertEqual(len(executed_tools), len(set(executed_tools)))
        self.assertTrue(all(item.status == "succeeded" for item in response.tool_results))

        self.assertIn("Account balance:", response.assistant_text)
        self.assertIn("Monthly transactions:", response.assistant_text)
        self.assertIn("Spending summary:", response.assistant_text)
        self.assertIn("Unusual spending:", response.assistant_text)
        self.assertIn("Loan eligibility & affordability:", response.assistant_text)

    def test_scenario_a_simple_banking_balance_and_customer_isolation(self):
        """Scenario A: Simple banking balance query with authenticated customer isolation."""
        prompt = "What is my current account balance?"
        arjun_provider = MockLLMProvider(
            [
                LLMResponse(tool_calls=(LLMToolCall("get_account_balance", {}, "bal-arjun"),)),
                LLMResponse(text="Your savings account balance is available."),
            ]
        )
        priya_provider = MockLLMProvider(
            [
                LLMResponse(tool_calls=(LLMToolCall("get_account_balance", {}, "bal-priya"),)),
                LLMResponse(text="Your savings account balance is available."),
            ]
        )
        arjun_res = AssistantOrchestrator(llm_provider=arjun_provider).process_turn(
            self.arjun, make_text_turn(prompt)
        )
        priya_res = AssistantOrchestrator(llm_provider=priya_provider).process_turn(
            self.priya, make_text_turn(prompt)
        )

        self.assertEqual(len(arjun_res.tool_results), 1)
        self.assertEqual(arjun_res.tool_results[0].tool_name, "get_account_balance")
        self.assertEqual(arjun_res.tool_results[0].status, "succeeded")
        arjun_balance = arjun_res.tool_results[0].data["result"][0]["balance"]
        priya_balance = priya_res.tool_results[0].data["result"][0]["balance"]
        self.assertNotEqual(arjun_balance, priya_balance)
        self.assertIn("278,354.00", arjun_res.assistant_text)

    def test_scenario_b_compound_financial_analysis(self):
        """Scenario B: Balance + this month's spending + top merchants + savings rate."""
        prompt = (
            "Check my balance, show this month's spending, identify my top merchants "
            "and tell me how much I saved."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, make_text_turn(prompt))
        executed_tools = [item.tool_name for item in response.tool_results]

        for expected_tool in (
            "get_account_balance",
            "get_monthly_transaction_summary",
            "get_spending_summary",
            "get_top_merchants",
            "calculate_savings_rate",
        ):
            self.assertIn(expected_tool, executed_tools)

        self.assertTrue(all(item.status == "succeeded" for item in response.tool_results))
        self.assertIn("Account balance:", response.assistant_text)
        self.assertIn("Top merchants:", response.assistant_text)
        self.assertIn("Savings analysis:", response.assistant_text)

    def test_scenario_c_transaction_investigation_with_dependent_risk_assessment(self):
        """Scenario C: Unusual transactions + payment activity investigation + sequential risk assessment."""
        prompt = "Find unusual transactions this month and explain why they are suspicious."
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, make_text_turn(prompt))
        executed_tools = [item.tool_name for item in response.tool_results]

        self.assertIn("detect_unusual_spending", executed_tools)
        self.assertIn("investigate_payment_activity", executed_tools)
        self.assertIn("assess_transaction_risk", executed_tools)
        # Dependent assess_transaction_risk must run after independent reads
        self.assertEqual(executed_tools[-1], "assess_transaction_risk")
        self.assertIsNotNone(response.transaction_risk_assessment)
        self.assertIn("Transaction risk assessment:", response.assistant_text)
        self.assertIn("Suspicious payment activity:", response.assistant_text)

    def test_scenario_d_loan_intelligence_details_emi_burden_and_affordability(self):
        """Scenario D: Loan details + EMI burden + whether another EMI would be affordable."""
        prompt = (
            "Show my loan details, calculate my EMI burden and tell me whether another "
            "EMI would be affordable."
        )
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        response = orchestrator.process_turn(self.arjun, make_text_turn(prompt))
        executed_tools = [item.tool_name for item in response.tool_results]

        self.assertIn("get_loan_details", executed_tools)
        self.assertIn("get_repayment_intelligence", executed_tools)
        self.assertIn("assess_loan_eligibility", executed_tools)
        self.assertTrue(all(item.status == "succeeded" for item in response.tool_results))
        self.assertIn("Loans:", response.assistant_text)
        self.assertIn("Repayment intelligence:", response.assistant_text)
        self.assertIn("Loan eligibility & affordability:", response.assistant_text)

    def test_scenario_e_card_security_inspection_and_confirmation_boundary(self):
        """Scenario E: Card status check + guided card security operation with confirmation boundary."""
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        conv_id = create_conversation(self.arjun)["conversation_id"]

        # Step 1: Check card status and ask for help with a card security operation
        turn1 = orchestrator.process_turn(
            self.arjun,
            make_text_turn("Check my card status and help me with a card security operation.", conv_id),
        )
        self.assertEqual([t.tool_name for t in turn1.tool_results], ["get_card_details"])
        self.assertIsNone(turn1.pending_action)
        self.assertIn("No change has been made", turn1.assistant_text)
        self.assertIn("freeze", turn1.assistant_text.lower())

        # Step 2: Request freezing credit card -> creates PendingAction without mutating status yet
        turn2 = orchestrator.process_turn(
            self.arjun,
            make_text_turn("Freeze my credit card", conv_id),
        )
        self.assertIsNotNone(turn2.pending_action)
        self.assertEqual(turn2.pending_action.action.action_type, "freeze_card")
        cards_before = execute_tool("get_card_details", self.arjun, {})
        credit_card = next(c for c in cards_before if c["card_type"] == "CREDIT")
        self.assertEqual(credit_card["status"], "ACTIVE")

        # Step 3: Explicit confirmation executes the freeze
        confirmed = confirm_pending_action(
            self.arjun,
            turn2.pending_action.confirmation_id,
            ConfirmationRequest(
                confirmed=True,
                conversation_id=conv_id,
                original_turn_id=turn2.pending_action.original_turn_id,
                action_type="freeze_card",
                card_ref=turn2.pending_action.action.card_ref,
            ),
        )
        self.assertEqual(confirmed.status, "executed")
        cards_after = execute_tool("get_card_details", self.arjun, {})
        credit_card_after = next(c for c in cards_after if c["card_type"] == "CREDIT")
        self.assertEqual(credit_card_after["status"], "FROZEN")

    def test_scenario_f_scam_detection(self):
        """Scenario F: Scam message analysis and structured scam_assessment output."""
        scam_prompt = (
            "Analyse this message and tell me whether it is a scam: "
            "URGENT: Your bank account will be suspended today. Click http://bit.ly/kyc-verify-now "
            "and share your OTP 482910 immediately to avoid account block."
        )
        provider = MockLLMProvider(
            [
                LLMResponse(
                    tool_calls=(
                        LLMToolCall(
                            "assess_current_scam_message",
                            {},
                            "scam-1",
                        ),
                    )
                ),
            ]
        )
        orchestrator = AssistantOrchestrator(llm_provider=provider)
        response = orchestrator.process_turn(self.arjun, make_text_turn(scam_prompt))

        self.assertIsNotNone(response.scam_assessment)
        self.assertIn(response.scam_assessment.risk_level, {"MEDIUM", "HIGH", "CRITICAL"})
        self.assertTrue(len(response.scam_assessment.indicators) >= 1)
        self.assertTrue(any(t.tool_name == "assess_current_scam_message" for t in response.tool_results))

    def test_scenario_g_multilingual_interaction_en_hi_kn(self):
        """Scenario G: Multilingual compound banking responses in English, Hindi, and Kannada."""
        prompt = "Check my balance and show my loan details."
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))

        en_res = orchestrator.process_turn(self.arjun, make_text_turn(prompt, language="en-IN"))
        hi_res = orchestrator.process_turn(self.arjun, make_text_turn(prompt, language="hi-IN"))
        kn_res = orchestrator.process_turn(self.arjun, make_text_turn(prompt, language="kn-IN"))

        self.assertEqual(en_res.response_language, "en-IN")
        self.assertEqual(hi_res.response_language, "hi-IN")
        self.assertEqual(kn_res.response_language, "kn-IN")

        self.assertIn("Here are the loan details available in the demo records:", en_res.assistant_text)
        self.assertIn("डेमो रिकॉर्ड में उपलब्ध ऋण विवरण यहाँ हैं:", hi_res.assistant_text)
        self.assertIn("ಡೆಮೊ ದಾಖಲೆಗಳಲ್ಲಿ ಲಭ್ಯವಿರುವ ಸಾಲದ ವಿವರಗಳು ಇಲ್ಲಿವೆ:", kn_res.assistant_text)

    def test_scenario_h_voice_interaction_prisma_v3_and_timbre_v25(self):
        """Scenario H: Speech-in (Prisma V3 STT double) and speech-out (Timbre V2.5 TTS double)."""
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        spoken_query = "Check my balance and show my loan details."
        stt_calls = []
        tts_calls = []

        def fake_transcribe(principal, audio_upload_id, language_hint=None):
            stt_calls.append((principal.customer_key, audio_upload_id, language_hint))
            return Transcription(spoken_query, ("en-IN",))

        def fake_synthesize(principal, text, language):
            tts_calls.append((principal.customer_key, text, language))
            return SpeechOutput(
                audio_url="/api/v1/assistant/speech/synthetic-timbre-v25.wav",
                media_type="audio/wav",
                language=language,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )

        orchestrator.transcriber = SimpleNamespace(
            provider_name="gnani_prisma_v3",
            transcribe=fake_transcribe,
        )
        orchestrator.synthesizer = SimpleNamespace(
            provider_name="gnani_timbre_v2_5",
            synthesize=fake_synthesize,
        )

        voice_req = AssistantTurnRequest(
            client_turn_id=uuid4(),
            input_mode="speech",
            audio_upload_id=uuid4(),
            output_mode="speech_and_text",
            response_language="en-IN",
        )
        response = orchestrator.process_turn(self.arjun, voice_req)

        self.assertEqual(len(stt_calls), 1)
        self.assertEqual(len(tts_calls), 1)
        self.assertEqual(response.transcript, spoken_query)
        self.assertIsNotNone(response.speech_output)
        self.assertEqual(response.speech_output.media_type, "audio/wav")
        self.assertIn("get_account_balance", [t.tool_name for t in response.tool_results])
        self.assertIn("get_loan_details", [t.tool_name for t in response.tool_results])

    def test_compound_request_handles_partial_tool_failure_gracefully(self):
        """Priority 4: Partial tool failure in a compound plan preserves succeeded sections."""
        prompt = "Check my balance and identify unusual transactions this month."
        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))

        real_execute = execute_tool

        def flaky_execute(tool_name, principal, arguments=None, **kwargs):
            if tool_name == "detect_unusual_spending":
                raise RuntimeError("Simulated analytics timeout")
            return real_execute(tool_name, principal, arguments or {}, **kwargs)

        with patch("services.assistant_service.execute_tool", side_effect=flaky_execute):
            response = orchestrator.process_turn(self.arjun, make_text_turn(prompt))

        statuses = {item.tool_name: item.status for item in response.tool_results}
        self.assertEqual(statuses.get("get_account_balance"), "succeeded")
        self.assertEqual(statuses.get("detect_unusual_spending"), "failed")
        self.assertIn("Account balance:", response.assistant_text)
        self.assertIn("Unavailable: I could not retrieve this information right now.", response.assistant_text)

    def test_multi_turn_conversation_memory_and_concurrent_ref_thread_safety(self):
        """Priority 4 & 5: Multi-turn conversation persistence and concurrent public ref initialization."""
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [
                pool.submit(ensure_transaction_public_refs, "demo-arjun", [1, 2, 3])
                for _ in range(16)
            ]
            for fut in futures:
                refs = fut.result()
                self.assertEqual(len(refs), 3)

        orchestrator = AssistantOrchestrator(llm_provider=MockLLMProvider([]))
        conv_id = create_conversation(self.arjun)["conversation_id"]
        r1 = orchestrator.process_turn(
            self.arjun,
            make_text_turn("Check my balance and show my loan details.", conv_id),
        )
        r2 = orchestrator.process_turn(
            self.arjun,
            make_text_turn("Check my card status and help me with a card security operation.", conv_id),
        )
        history = get_conversation_history(self.arjun, conv_id)
        self.assertEqual(str(r1.conversation_id), str(conv_id))
        self.assertEqual(str(r2.conversation_id), str(conv_id))
        self.assertEqual(len(history["items"]), 4)


if __name__ == "__main__":
    unittest.main()
