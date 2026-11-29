"""Phase 2 tests for Multichannel Payment Fraud Intelligence & Investigation."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth
from backend.api_models import AssistantTurnRequest
from backend.main import app
from services import banking_service, database
from services.assistant_service import AssistantOrchestrator
from services.payment_fraud_engine import (
    PaymentSnapshot,
    analyze_payment_fraud,
)
from services.payment_fraud_scenarios import (
    IST,
    seed_synthetic_payment_scenarios,
)
from services.payment_investigation_service import (
    assess_payment_transaction,
    investigate_payment_transaction,
    investigate_portfolio_activity,
    list_payment_transactions,
)
from services.principal import CustomerPrincipal


def _principal(key: str) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(key, uuid4(), now - timedelta(minutes=1), now + timedelta(minutes=30))


class TestPaymentIntelligencePhase2(unittest.TestCase):
    def setUp(self):
        self.original_overrides = app.dependency_overrides.copy()
        self.arjun_principal = _principal("demo-arjun")
        self.priya_principal = _principal("demo-priya")
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.arjun_principal
        self.client = TestClient(app)

        conn = database.get_connection()
        try:
            row = conn.execute(
                """
                SELECT a.account_id
                FROM accounts a
                JOIN customers c ON c.customer_id = a.customer_id
                WHERE c.customer_key = ?
                LIMIT 1
                """,
                ("demo-arjun",),
            ).fetchone()
            self.arjun_account_id = int(row["account_id"])
            self.scenarios = seed_synthetic_payment_scenarios(conn, self.arjun_account_id)
        finally:
            conn.close()

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        conn = database.get_connection()
        try:
            tx_ids = [
                int(r[0])
                for r in conn.execute(
                    """
                    SELECT transaction_id FROM transactions WHERE reference_id LIKE 'SIM-TXN-%'
                    UNION
                    SELECT transaction_id FROM transaction_payment_metadata WHERE is_synthetic = 1
                    """
                ).fetchall()
            ]
            if tx_ids:
                placeholders = ",".join("?" for _ in tx_ids)
                conn.execute(
                    f"DELETE FROM transaction_payment_metadata WHERE transaction_id IN ({placeholders})",
                    tx_ids,
                )
                conn.execute(
                    f"DELETE FROM transaction_public_refs WHERE transaction_id IN ({placeholders})",
                    tx_ids,
                )
                conn.execute(
                    f"DELETE FROM transactions WHERE transaction_id IN ({placeholders})",
                    tx_ids,
                )
                conn.commit()
        finally:
            conn.close()

    def test_all_synthetic_scenarios_detection_and_legitimate_lookalike_protection(self):
        # 1. Rapid UPI velocity -> HIGH/CRITICAL with RAPID_UPI_VELOCITY
        upi_ref = self.scenarios["RAPID_UPI_VELOCITY"][0]
        res_upi = assess_payment_transaction(self.arjun_principal, upi_ref)["assessment"]
        codes_upi = {i["indicator_code"] for i in res_upi["indicators"]}
        self.assertIn("RAPID_UPI_VELOCITY", codes_upi)
        self.assertIn(res_upi["severity"], {"HIGH", "CRITICAL"})
        self.assertFalse(res_upi["is_confirmed_fraud"])

        # 2. Repeated suspicious beneficiary
        ben_ref = self.scenarios["REPEATED_SUSPICIOUS_BENEFICIARY"][0]
        res_ben = assess_payment_transaction(self.arjun_principal, ben_ref)["assessment"]
        codes_ben = {i["indicator_code"] for i in res_ben["indicators"]}
        self.assertIn("REPEATED_BENEFICIARY_BURST", codes_ben)

        # 3. Duplicate-looking payment
        dup_ref = self.scenarios["DUPLICATE_PAYMENT_LOOKALIKE"][0]
        res_dup = assess_payment_transaction(self.arjun_principal, dup_ref)["assessment"]
        codes_dup = {i["indicator_code"] for i in res_dup["indicators"]}
        self.assertIn("DUPLICATE_PAYMENT_PATTERN", codes_dup)

        # 4. Unusual high amount
        high_ref = self.scenarios["UNUSUAL_HIGH_AMOUNT"][0]
        res_high = assess_payment_transaction(self.arjun_principal, high_ref)["assessment"]
        codes_high = {i["indicator_code"] for i in res_high["indicators"]}
        self.assertIn("HIGH_VALUE_DEBIT_DEVIATION", codes_high)

        # 5. Rapid IMPS burst
        imps_ref = self.scenarios["RAPID_IMPS_BURST"][0]
        res_imps = assess_payment_transaction(self.arjun_principal, imps_ref)["assessment"]
        codes_imps = {i["indicator_code"] for i in res_imps["indicators"]}
        self.assertIn("RAPID_IMPS_VELOCITY", codes_imps)

        # 6. Unusual NEFT beneficiary
        neft_ref = self.scenarios["UNUSUAL_NEFT_BENEFICIARY"][0]
        res_neft = assess_payment_transaction(self.arjun_principal, neft_ref)["assessment"]
        codes_neft = {i["indicator_code"] for i in res_neft["indicators"]}
        self.assertIn("UNUSUAL_NEFT_BENEFICIARY", codes_neft)

        # 7. Multi-rail combination
        combo_ref = self.scenarios["MULTI_RAIL_COMBINATION"][0]
        res_combo = assess_payment_transaction(self.arjun_principal, combo_ref)["assessment"]
        codes_combo = {i["indicator_code"] for i in res_combo["indicators"]}
        self.assertIn("MULTI_RAIL_COMBINATION", codes_combo)

        # 8. Large debit followed by splits
        lead_ref = self.scenarios["LARGE_DEBIT_THEN_SPLITS"][0]
        split_ref = self.scenarios["LARGE_DEBIT_THEN_SPLITS"][1]
        res_lead = assess_payment_transaction(self.arjun_principal, lead_ref)["assessment"]
        res_split = assess_payment_transaction(self.arjun_principal, split_ref)["assessment"]
        self.assertIn("LARGE_DEBIT_FOLLOWED_BY_SPLITS", {i["indicator_code"] for i in res_lead["indicators"]})
        self.assertIn("LARGE_DEBIT_FOLLOWED_BY_SPLITS", {i["indicator_code"] for i in res_split["indicators"]})

        # 9. Legitimate lookalike grocery & salary credit -> LOW, not flagged as fraud
        for legit_ref in self.scenarios["LEGITIMATE_LOOKALIKE_GROCERY"]:
            res_legit = assess_payment_transaction(self.arjun_principal, legit_ref)["assessment"]
            self.assertEqual(res_legit["severity"], "LOW")
            self.assertLess(res_legit["risk_score"], 20)
            self.assertFalse(res_legit["is_confirmed_fraud"])

    def test_unknown_payment_method_not_inferred_and_invalid_metadata_safe(self):
        unknown_ref = self.scenarios["UNKNOWN_METADATA_RECORD"][0]
        detail = assess_payment_transaction(self.arjun_principal, unknown_ref)
        # Description says "UPI payment at DMart", but metadata is absent -> MUST remain UNKNOWN!
        self.assertEqual(detail["transaction"]["payment_method"], "UNKNOWN")
        self.assertFalse(detail["transaction"]["is_synthetic"])
        self.assertTrue(
            any("UNKNOWN payment method" in lim for lim in detail["assessment"]["data_quality_limitations"])
        )

        # Pure engine test for missing/invalid amount & unzoned timestamp uncertainty
        bad_snap = PaymentSnapshot(
            customer_scope="demo-arjun",
            account_scope=1,
            transaction_ref="TR-" + "A" * 48,
            amount="not-a-number",
            transaction_type="DEBIT",
            transaction_date="2026-11-14 02:30:00",  # unzoned 02:30 AM
            payment_method="INVALID_RAIL",
        )
        self.assertEqual(bad_snap.payment_method, "UNKNOWN")
        bad_assess = analyze_payment_fraud(bad_snap, [])
        self.assertEqual(bad_assess.severity, "UNKNOWN")
        self.assertEqual(bad_assess.assessment_nature, "INSUFFICIENT_DATA")
        self.assertTrue(any("timezone offset" in lim for lim in bad_assess.data_quality_limitations))

        # Determinism check
        upi_ref = self.scenarios["RAPID_UPI_VELOCITY"][0]
        a1 = assess_payment_transaction(self.arjun_principal, upi_ref)["assessment"]
        a2 = assess_payment_transaction(self.arjun_principal, upi_ref)["assessment"]
        self.assertEqual(a1["risk_score"], a2["risk_score"])
        self.assertEqual(a1["severity"], a2["severity"])
        self.assertEqual(a1["indicators"], a2["indicators"])

    def test_investigation_timeline_ordering_facts_vs_inferred_and_no_bank_claims(self):
        lead_ref = self.scenarios["LARGE_DEBIT_THEN_SPLITS"][0]
        inv = investigate_payment_transaction(self.arjun_principal, lead_ref)
        self.assertEqual(inv["scope"], "SINGLE_TRANSACTION")
        self.assertTrue(inv["observed_facts"])
        self.assertTrue(inv["inferred_patterns"])
        self.assertTrue(inv["unknown_information"])
        self.assertIn("No bank, payment network, or beneficiary has been contacted.", inv["disclosures"])
        self.assertIn("No dispute, reversal, settlement, or money transfer was executed.", inv["disclosures"])

        # Timeline must be monotonically ordered chronologically
        timeline = inv["timeline"]
        self.assertGreaterEqual(len(timeline), 4)
        parsed_times = [
            datetime.fromisoformat(entry["transaction_date"]).astimezone(timezone.utc)
            for entry in timeline
            if entry["timestamp_certainty"] == "VERIFIED_OFFSET"
        ]
        self.assertEqual(parsed_times, sorted(parsed_times))

        # Supporting refs must all be opaque TR- refs
        for ref in inv["assessment"]["supporting_transaction_refs"]:
            self.assertRegex(ref, r"^TR-[A-F0-9]{48}$")

    def test_decimal_accuracy_in_portfolio_aggregation(self):
        # Insert 0.10 and 0.20 synthetic UPI transactions in disposable DB to verify exact Decimal 0.30
        conn = database.get_connection()
        try:
            t_dt = datetime(2026, 11, 14, 9, 0, 0, tzinfo=IST).isoformat()
            for idx, amt in enumerate((0.10, 0.20)):
                cur = conn.execute(
                    """
                    INSERT INTO transactions (
                        account_id, transaction_type, amount, merchant, category,
                        status, reference_id, transaction_date, description
                    ) VALUES (?, 'DEBIT', ?, 'DecimalTest', 'TRANSFER', 'SUCCESS', ?, ?, 'Decimal check')
                    """,
                    (self.arjun_account_id, amt, f"SIM-DEC-{idx}-{uuid4().hex[:6]}", t_dt),
                )
                tx_id = int(cur.lastrowid)
                tx_ref = f"TR-DEC{idx:02d}" + "0" * 43
                conn.execute(
                    "INSERT INTO transaction_public_refs (transaction_ref, transaction_id, created_at) VALUES (?, ?, ?)",
                    (tx_ref, tx_id, datetime.now(timezone.utc).isoformat()),
                )
                conn.execute(
                    """
                    INSERT INTO transaction_payment_metadata (
                        transaction_id, payment_method, is_synthetic, synthetic_scenario,
                        synthetic_network_ref, synthetic_beneficiary, metadata_source, created_at
                    ) VALUES (?, 'UPI', 1, 'DECIMAL_TEST', ?, 'dec-ben@upi', 'SYNTHETIC_SCENARIO', ?)
                    """,
                    (tx_id, f"SIMULATED-DEC-{idx}", datetime.now(timezone.utc).isoformat()),
                )
            conn.commit()
        finally:
            conn.close()

        res = list_payment_transactions(self.arjun_principal, beneficiary="dec-ben@upi")
        self.assertEqual(res["summary"]["total_debits"], "0.30")

    def test_api_customer_isolation_and_no_internal_ids(self):
        upi_ref = self.scenarios["RAPID_UPI_VELOCITY"][0]

        # Owner can list, assess, get related, get investigation, and query portfolio
        r_list = self.client.get("/api/v1/me/payments/transactions?payment_method=UPI")
        self.assertEqual(r_list.status_code, 200)
        raw_list = json.dumps(r_list.json())
        for forbidden in ('"transaction_id"', '"account_id"', '"customer_id"', '"reference_id"'):
            self.assertNotIn(forbidden, raw_list)

        r_assess = self.client.post(f"/api/v1/me/payments/transactions/{upi_ref}/assess")
        self.assertEqual(r_assess.status_code, 200)
        self.assertIn(r_assess.json()["assessment"]["severity"], {"HIGH", "CRITICAL"})

        r_rel = self.client.get(f"/api/v1/me/payments/transactions/{upi_ref}/related")
        self.assertEqual(r_rel.status_code, 200)
        self.assertGreaterEqual(len(r_rel.json()["related_transactions"]), 4)

        r_inv = self.client.get(f"/api/v1/me/payments/transactions/{upi_ref}/investigation")
        self.assertEqual(r_inv.status_code, 200)
        self.assertEqual(r_inv.json()["scope"], "SINGLE_TRANSACTION")

        r_port = self.client.get("/api/v1/me/payments/investigations/portfolio?focus=DUPLICATES")
        self.assertEqual(r_port.status_code, 200)
        self.assertGreaterEqual(r_port.json()["summary"]["flagged_count"], 2)

        # Cross-customer isolation -> Priya gets 404 on Arjun's transaction_ref
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.priya_principal
        r_cross = self.client.get(f"/api/v1/me/payments/transactions/{upi_ref}/investigation")
        self.assertEqual(r_cross.status_code, 404)

        # Unauthenticated -> 401
        app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        self.assertEqual(self.client.get("/api/v1/me/payments/transactions").status_code, 401)

    def test_vaani_ai_multichannel_investigation_routing_and_read_only_safety(self):
        bal_before = banking_service.get_account_balance("demo-arjun")[0]["balance"]
        upi_ref = self.scenarios["RAPID_UPI_VELOCITY"][0]

        with patch("services.assistant_service.create_llm_provider", return_value=None):
            orch = AssistantOrchestrator()

        prompts = [
            f"Vaani, inspect this UPI transaction {upi_ref}.",
            "Why were five transfers made within two minutes?",
            "Check whether these IMPS payments are suspicious.",
            "Find unusual NEFT transactions this week.",
            "Are there duplicate-looking payments?",
            "Investigate this beneficiary's transaction history.",
            "Show me all suspicious payment activity.",
            f"Explain why this transaction {upi_ref} received a high-risk score.",
        ]
        for text in prompts:
            resp = orch.process_turn(
                self.arjun_principal,
                AssistantTurnRequest(
                    client_turn_id=uuid4(),
                    input_mode="text",
                    output_mode="text",
                    text=text,
                ),
            )
            self.assertIsNone(resp.pending_action)
            self.assertIn("Deterministic payment fraud investigation", resp.assistant_text)
            self.assertIn("No bank, payment network, or beneficiary has been contacted.", resp.assistant_text)
            self.assertNotIn("transaction_id", resp.assistant_text)

        # Preserve unrelated simple transaction query (must NOT trigger fraud investigation)
        simple_resp = orch.process_turn(
            self.arjun_principal,
            AssistantTurnRequest(
                client_turn_id=uuid4(),
                input_mode="text",
                output_mode="text",
                text="Show my latest 5 transactions",
            ),
        )
        self.assertNotIn("Deterministic payment fraud investigation", simple_resp.assistant_text)

        # Balance completely unchanged
        self.assertEqual(banking_service.get_account_balance("demo-arjun")[0]["balance"], bal_before)

    def test_all_ten_scenarios_investigation_timelines_and_non_confirmed_fraud(self):
        expected_scenarios = (
            "RAPID_UPI_VELOCITY",
            "REPEATED_SUSPICIOUS_BENEFICIARY",
            "DUPLICATE_PAYMENT_LOOKALIKE",
            "UNUSUAL_HIGH_AMOUNT",
            "RAPID_IMPS_BURST",
            "UNUSUAL_NEFT_BENEFICIARY",
            "MULTI_RAIL_COMBINATION",
            "LARGE_DEBIT_THEN_SPLITS",
            "LEGITIMATE_LOOKALIKE_GROCERY",
            "UNKNOWN_METADATA_RECORD",
        )
        for key in expected_scenarios:
            refs = self.scenarios[key]
            self.assertTrue(refs, f"Missing refs for {key}")
            inv = investigate_payment_transaction(self.arjun_principal, refs[0])
            self.assertFalse(inv["assessment"]["is_confirmed_fraud"])
            self.assertTrue(inv["observed_facts"])
            self.assertTrue(inv["timeline"])
            self.assertIn("No bank, payment network, or beneficiary has been contacted.", inv["disclosures"])
            if key == "LEGITIMATE_LOOKALIKE_GROCERY":
                self.assertEqual(inv["assessment"]["severity"], "LOW")
            elif key == "UNKNOWN_METADATA_RECORD":
                self.assertEqual(inv["transaction"]["payment_method"], "UNKNOWN")
                self.assertEqual(inv["transaction"]["metadata_source"], "UNVERIFIED")
                self.assertFalse(inv["transaction"]["is_synthetic"])
            else:
                self.assertIn(inv["assessment"]["severity"], {"MEDIUM", "HIGH", "CRITICAL"})
                self.assertTrue(inv["assessment"]["indicators"])

    def test_multilingual_investigation_and_routing_guardrails(self):
        with patch("services.assistant_service.create_llm_provider", return_value=None):
            orch = AssistantOrchestrator()

        # Hindi & Kannada investigation prompts
        multilingual_cases = [
            ("hi-IN", "संदिग्ध भुगतान गतिविधि दिखाओ", "भुगतान धोखाधड़ी जांच"),
            ("hi-IN", "मेरे यूपीआई लेनदेन में कोई संदिग्ध गतिविधि है क्या?", "भुगतान धोखाधड़ी जांच"),
            ("kn-IN", "ಅನುಮಾನಾಸ್ಪದ ಪಾವತಿ ಚಟುವಟಿಕೆ ತೋರಿಸಿ", "ಪಾವತಿ ವಂಚನೆ ವಿಶ್ಲೇಷಣೆ"),
            ("kn-IN", "ನನ್ನ ಯುಪಿಐ ವಹಿವಾಟುಗಳಲ್ಲಿ ಅನುಮಾನಾಸ್ಪದ ಏನಾದರೂ ಇದೆಯೇ?", "ಪಾವತಿ ವಂಚನೆ ವಿಶ್ಲೇಷಣೆ"),
        ]
        for lang, text, expected_prefix in multilingual_cases:
            resp = orch.process_turn(
                self.arjun_principal,
                AssistantTurnRequest(
                    client_turn_id=uuid4(),
                    input_mode="text",
                    output_mode="text",
                    language_hint=lang,
                    response_language=lang,
                    text=text,
                ),
            )
            self.assertIsNone(resp.pending_action)
            self.assertIn(expected_prefix, resp.assistant_text)
            self.assertIn("Observed facts:", resp.assistant_text)
            self.assertIn("Inferred patterns:", resp.assistant_text)
            self.assertIn("No bank, payment network, or beneficiary has been contacted.", resp.assistant_text)

        # Unsupported payment execution & failed-transfer support prompts must NOT route to payment_fraud_turn
        from services.agent_tools import execute_tool
        from services.payment_intelligence_assistant import payment_fraud_turn

        non_fraud_prompts = [
            ("en-IN", "Send INR 5000 via UPI to Ravi"),
            ("en-IN", "Transfer INR 10000 by IMPS now"),
            ("en-IN", "Is this SMS a scam? You won a lottery, share OTP"),
            ("hi-IN", "मेरा यूपीआई ट्रांसफर विफल हो गया और पैसे कट गए"),
            ("kn-IN", "ನನ್ನ ಯುಪಿಐ ವರ್ಗಾವಣೆ ವಿಫಲವಾಗಿದೆ"),
            ("en-IN", "Show my EMI schedule and loan health"),
            ("en-IN", "Freeze my debit card"),
        ]
        for lang, text in non_fraud_prompts:
            self.assertIsNone(
                payment_fraud_turn(self.arjun_principal, text, lang, execute_tool),
                f"payment_fraud_turn unexpectedly matched: {text}",
            )


if __name__ == "__main__":
    unittest.main()

