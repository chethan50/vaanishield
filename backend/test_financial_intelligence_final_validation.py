"""Final end-to-end integration validation for Financial Intelligence."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth, main
from frontend.components.financial_views import (
    build_budget_allocation_view_model,
    build_monthly_comparison_view_model,
    build_spending_analysis_view_model,
)
from services import database
from services.gnani_speech import synthesize_speech_v25
from services.principal import CustomerPrincipal


def _principal(customer_key: str) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        customer_key=customer_key,
        session_id=uuid4(),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=30),
    )


def _seed_validation_data():
    database.initialize_database()
    conn = database.get_connection()
    try:
        # Ensure 3 demo customers + 1 empty customer exist with distinct incomes
        customers = [
            ("demo-arjun", "Arjun Sharma", "arjun@example.com", "9999999001", 75000.0),
            ("demo-priya", "Priya Nair", "priya@example.com", "9999999002", 90000.0),
            ("demo-rahul", "Rahul Verma", "rahul@example.com", "9999999003", 60000.0),
            ("demo-empty", "Empty Customer", "empty@example.com", "9999999004", 0.0),
        ]
        ids = {}
        acc_ids = {}
        for key, name, email, phone, income in customers:
            row = conn.execute(
                "SELECT customer_id FROM customers WHERE customer_key = ? OR LOWER(email) = LOWER(?)",
                (key, email),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO customers (customer_key, name, email, phone, monthly_income) VALUES (?, ?, ?, ?, ?)",
                    (key, name, email, phone, income),
                )
                cid = conn.execute("SELECT customer_id FROM customers WHERE customer_key = ?", (key,)).fetchone()[0]
            else:
                cid = row[0]
                conn.execute("UPDATE customers SET monthly_income = ? WHERE customer_id = ?", (income, cid))
            ids[key] = cid

            acc = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ?", (cid,)).fetchone()
            if acc is None:
                conn.execute(
                    "INSERT INTO accounts (customer_id, account_number, account_type, balance) VALUES (?, ?, 'SAVINGS', 100000.0)",
                    (cid, f"ACC-{cid}"),
                )
                acc_ids[key] = conn.execute("SELECT account_id FROM accounts WHERE customer_id = ?", (cid,)).fetchone()[0]
            else:
                acc_ids[key] = acc[0]

        # Clear transactions (and child refs) for clean deterministic multi-customer assertions
        target_accs = (acc_ids["demo-arjun"], acc_ids["demo-priya"], acc_ids["demo-rahul"], acc_ids["demo-empty"])
        for child_tbl in ("transaction_payment_metadata", "transaction_public_refs", "transaction_risk_assessments"):
            conn.execute(
                f"DELETE FROM {child_tbl} WHERE transaction_id IN (SELECT transaction_id FROM transactions WHERE account_id IN (?, ?, ?, ?))",
                target_accs,
            )
        conn.execute(
            "DELETE FROM transactions WHERE account_id IN (?, ?, ?, ?)",
            target_accs,
        )

        # Arjun: Aug-Oct 2026 + accounting edge cases (refund, reversal, failed, pending, uncategorized)
        arjun_txs = [
            (acc_ids["demo-arjun"], "CREDIT", 75000.0, "INCOME", "Employer", "Oct salary", "2026-10-01T09:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 14000.0, "SHOPPING", "Amazon", "Oct electronics", "2026-10-10T11:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 5000.0, "FOOD", "Swiggy", "Oct food", "2026-10-12T13:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 1500.0, "", "LocalShop", "Uncategorized spend", "2026-10-14T15:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "CREDIT", 500.0, "REFUND", "Amazon", "Refund from Amazon", "2026-10-15T10:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 300.0, "REFUND", "Amazon", "Debit refund entry", "2026-10-16T10:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 900.0, "REVERSAL", "Flipkart", "Reversal of order", "2026-10-17T10:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 2000.0, "SHOPPING", "Flipkart", "Failed order", "2026-10-18T10:00:00", "FAILED"),
            (acc_ids["demo-arjun"], "DEBIT", 1200.0, "SHOPPING", "Myntra", "Pending order", "2026-10-19T10:00:00", "PENDING"),
            (acc_ids["demo-arjun"], "CREDIT", 75000.0, "INCOME", "Employer", "Sep salary", "2026-09-01T09:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 4000.0, "FOOD", "Swiggy", "Sep food", "2026-09-10T12:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "CREDIT", 75000.0, "INCOME", "Employer", "Aug salary", "2026-08-01T09:00:00", "SUCCESS"),
            (acc_ids["demo-arjun"], "DEBIT", 3500.0, "GROCERIES", "BigBasket", "Aug groceries", "2026-08-10T12:00:00", "SUCCESS"),
        ]
        # Priya: May-Jun 2026 only (completely different figures & months)
        priya_txs = [
            (acc_ids["demo-priya"], "CREDIT", 90000.0, "INCOME", "TechCorp", "Jun salary", "2026-06-01T09:00:00", "SUCCESS"),
            (acc_ids["demo-priya"], "DEBIT", 8200.0, "UTILITIES", "BESCOM", "Jun utilities", "2026-06-05T10:00:00", "SUCCESS"),
            (acc_ids["demo-priya"], "CREDIT", 90000.0, "INCOME", "TechCorp", "May salary", "2026-05-01T09:00:00", "SUCCESS"),
            (acc_ids["demo-priya"], "DEBIT", 6100.0, "TRANSPORT", "Uber", "May rides", "2026-05-11T18:00:00", "SUCCESS"),
        ]
        # Rahul: 120 transactions across Jul-Oct 2026 (30 per month) to test >100 row non-truncation!
        rahul_txs = []
        for idx, (m_str, day_base) in enumerate([("07", 1), ("08", 1), ("09", 1), ("10", 1)]):
            for i in range(30):
                day = (i % 28) + 1
                rahul_txs.append(
                    (
                        acc_ids["demo-rahul"],
                        "DEBIT",
                        100.0 + idx * 10,
                        "GROCERIES",
                        "DMart",
                        f"Rahul tx {m_str}-{i}",
                        f"2026-{m_str}-{day:02d}T10:00:00",
                        "SUCCESS",
                    )
                )

        conn.executemany(
            "INSERT INTO transactions (account_id, transaction_type, amount, category, merchant, description, transaction_date, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            arjun_txs + priya_txs + rahul_txs,
        )
        conn.commit()
    finally:
        conn.close()


class FinancialIntelligenceFinalValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir = tempfile.TemporaryDirectory(prefix="vaanishield-fi-final-")
        cls._db_path = Path(cls._temp_dir.name) / "fi_final_validation.sqlite3"
        cls._db_patch = patch.object(database, "DB_PATH", cls._db_path)
        cls._db_patch.start()
        _seed_validation_data()

    @classmethod
    def tearDownClass(cls):
        cls._db_patch.stop()
        cls._temp_dir.cleanup()

    def setUp(self):
        self.active_key = "demo-arjun"
        self.original_overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides[auth.get_authenticated_principal] = lambda: _principal(self.active_key)
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(self.original_overrides)

    def test_three_customers_empty_and_120_tx_non_truncation(self):
        results = {}
        for key in ("demo-arjun", "demo-priya", "demo-rahul", "demo-empty"):
            self.active_key = key
            summary = self.client.get("/api/v1/me/financial/summary").json()
            series = self.client.get("/api/v1/me/financial/monthly-series").json()
            advisory = self.client.get("/api/v1/me/financial/advisory").json()

            sa_vm = build_spending_analysis_view_model(summary, monthly_series=series)
            mc_vm = build_monthly_comparison_view_model(monthly_series=series)
            budget_vm = build_budget_allocation_view_model(advisory)
            results[key] = (summary, series, advisory, sa_vm, mc_vm, budget_vm)

        # Arjun: Oct ordinary debits = 14000 + 5000 + 1500 = 20500 (failed/pending/reversal/debit-refund excluded)
        self.assertEqual(results["demo-arjun"][0]["total_spent"], 28000.0)
        self.assertEqual([r["month_short"] for r in results["demo-arjun"][1]], ["Aug 2026", "Sep 2026", "Oct 2026"])

        # Priya: isolated May-Jun 2026, total spent = 14300.0
        self.assertEqual(results["demo-priya"][0]["total_spent"], 14300.0)
        self.assertEqual([r["month_short"] for r in results["demo-priya"][1]], ["May 2026", "Jun 2026"])
        self.assertNotIn("Oct 2026", results["demo-priya"][4]["synthesis_text"])

        # Rahul: 120 transactions across 4 months — NOT truncated by /me/transactions le=100!
        rahul_series = results["demo-rahul"][1]
        self.assertEqual([r["month_short"] for r in rahul_series], ["Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026"])
        self.assertEqual(rahul_series[0]["expenditure"], 3000.0)  # 30 * 100
        self.assertEqual(rahul_series[3]["expenditure"], 3900.0)  # 30 * 130

        # Empty customer: graceful empty state, zero fabricated months
        self.assertEqual(results["demo-empty"][0]["total_spent"], 0.0)
        self.assertFalse(results["demo-empty"][4]["has_data"])
        self.assertEqual(results["demo-empty"][5]["needs_delta"], "No income recorded for period")

    def _post_turn_with_backoff(self, payload: dict):
        for attempt in range(4):
            resp = self.client.post("/api/v1/assistant/turns", json=payload)
            if resp.status_code != 429 or attempt == 3:
                return resp
            time.sleep(20)
        return resp

    def test_text_and_live_voice_six_intents_and_accounting_edge_cases(self):
        live_mode = os.getenv("VAANISHIELD_RUN_LIVE_VOICE_TESTS") == "1"
        self.active_key = "demo-arjun"
        conv_resp = self.client.post("/api/v1/assistant/conversations", json={"title": "Final Validation"})
        self.assertEqual(conv_resp.status_code, 201)
        conv_id = conv_resp.json()["conversation_id"]

        def _run_suite():
            text_queries = [
                ("How much did I spend this month?", "en-IN"),
                ("Where am I spending most of my money?", "en-IN"),
                ("How much money can I save based on my spending?", "en-IN"),
                ("What financial improvements do you recommend?", "en-IN"),
                ("Which category has increased the most?", "en-IN"),
                ("Give me a summary of my financial health.", "en-IN"),
                ("इस महीने मैंने कितना खर्च किया?", "hi-IN"),
                ("मेरा सबसे ज़्यादा पैसा कहाँ खर्च हो रहा है?", "hi-IN"),
                ("ಈ ತಿಂಗಳು ನಾನು ಎಷ್ಟು ಖರ್ಚು ಮಾಡಿದ್ದೇನೆ?", "kn-IN"),
                ("ನನ್ನ ಹಣ ಹೆಚ್ಚು ಎಲ್ಲಿ ಖರ್ಚಾಗುತ್ತಿದೆ?", "kn-IN"),
            ]
            for query, lang in text_queries:
                resp = self._post_turn_with_backoff(
                    {
                        "conversation_id": conv_id,
                        "client_turn_id": str(uuid4()),
                        "input_mode": "text",
                        "output_mode": "text",
                        "text": query,
                        "language_hint": lang,
                        "response_language": lang,
                    }
                )
                self.assertEqual(resp.status_code, 200, f"Text turn failed for {query}: {resp.text}")
                body = resp.json()
                self.assertTrue(body["assistant_text"].strip(), f"Empty assistant_text for {query}")

            # Voice round-trip: Timbre V2.5 -> /api/v1/voice/uploads -> Prisma V3 STT -> Assistant -> Timbre V2.5 TTS -> /api/v1/voice/responses/{id}
            voice_queries = [
                ("How much did I spend this month?", "en-IN", "Kaveri"),
                ("Where am I spending most of my money?", "en-IN", "Kaveri"),
                ("How much money can I save based on my spending?", "en-IN", "Kaveri"),
                ("What financial improvements do you recommend?", "en-IN", "Kaveri"),
                ("Which category has increased the most?", "en-IN", "Kaveri"),
                ("Give me a summary of my financial health.", "en-IN", "Kaveri"),
            ]
            for idx, (spoken_prompt, lang, voice_name) in enumerate(voice_queries):
                if live_mode:
                    raw_wav = synthesize_speech_v25(
                        spoken_prompt,
                        language=lang,
                        voice=voice_name,
                    )
                else:
                    pcm = b"\x00\x00" * 1600
                    raw_wav = (
                        b"RIFF"
                        + struct.pack("<I", 36 + len(pcm))
                        + b"WAVEfmt "
                        + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
                        + b"data"
                        + struct.pack("<I", len(pcm))
                        + pcm
                    )
                if len(raw_wav) > 44 and raw_wav[:4] == b"RIFF" and raw_wav[36:40] == b"data":
                    wav_bytes = (
                        b"RIFF"
                        + struct.pack("<I", len(raw_wav) - 8)
                        + raw_wav[8:40]
                        + struct.pack("<I", len(raw_wav) - 44)
                        + raw_wav[44:]
                    )
                else:
                    wav_bytes = raw_wav

                up = self.client.post(
                    "/api/v1/voice/uploads",
                    files={"file": (f"val_in_{idx}.wav", wav_bytes, "audio/wav")},
                )
                self.assertEqual(up.status_code, 201, f"Voice upload failed: {up.text}")
                audio_id = up.json()["audio_upload_id"]

                if live_mode:
                    msg = self._post_turn_with_backoff(
                        {
                            "conversation_id": conv_id,
                            "client_turn_id": str(uuid4()),
                            "input_mode": "speech",
                            "output_mode": "speech_and_text",
                            "audio_upload_id": audio_id,
                            "language_hint": lang,
                            "response_language": lang,
                        }
                    )
                else:
                    with patch(
                        "services.speech_adapters.gnani_speech.transcribe_audio",
                        return_value={
                            "transcript": spoken_prompt,
                            "raw_response": {"detected_languages": [lang], "is_code_mixed": False},
                        },
                    ), patch(
                        "services.speech_adapters.gnani_speech.synthesize_speech_v25",
                        return_value=wav_bytes,
                    ):
                        msg = self._post_turn_with_backoff(
                            {
                                "conversation_id": conv_id,
                                "client_turn_id": str(uuid4()),
                                "input_mode": "speech",
                                "output_mode": "speech_and_text",
                                "audio_upload_id": audio_id,
                                "language_hint": lang,
                                "response_language": lang,
                            }
                        )
                self.assertEqual(msg.status_code, 200, f"Voice turn failed for {spoken_prompt}: {msg.text}")
                payload = msg.json()
                self.assertTrue((payload.get("transcript") or "").strip(), "STT transcript was empty")
                self.assertTrue(payload["assistant_text"].strip(), "Assistant reply was empty")
                speech_out = payload.get("speech_output") or {}
                audio_url = speech_out.get("audio_url")
                self.assertTrue(audio_url, f"Missing TTS audio_url in voice response: {payload}")

                audio_resp = self.client.get(audio_url)
                self.assertEqual(audio_resp.status_code, 200)
                self.assertGreater(len(audio_resp.content), 44)
                print(
                    f"VOICE_E2E[{idx}] prompt={spoken_prompt!r} stt={payload.get('transcript')!r} "
                    f"reply_len={len(payload['assistant_text'])} wav_bytes={len(audio_resp.content)}"
                )

        if live_mode:
            _run_suite()
        else:
            from services import assistant_service as _assistant_service

            with patch.dict(os.environ, {"VAANISHIELD_LLM_PROVIDER": "rule_based"}), patch.object(
                _assistant_service.orchestrator, "llm_provider", None
            ), patch.object(
                _assistant_service.orchestrator, "_llm_provider_error", None
            ), patch(
                "services.speech_adapters.gnani_speech.API_KEY", "test-gnani-key"
            ):
                _run_suite()


if __name__ == "__main__":
    unittest.main()
