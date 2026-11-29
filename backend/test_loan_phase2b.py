"""Phase 2B tests for Loan Management: secure EMI payment execution, atomicity, idempotency, security, failure injection, and Vaani AI."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import auth
from backend.api_models import AssistantTurnRequest
from backend.main import app
from services import (
    agent_tools,
    banking_service,
    database,
    loan_payment_service,
    loan_schedule_service,
    seed_data,
)
from services.assistant_service import AssistantOrchestrator, RuleBasedIntentRouter
from services.pending_action_service import PendingActionConflict, PendingActionNotFound
from services.principal import CustomerPrincipal


def _principal(key: str, session_id=None) -> CustomerPrincipal:
    now = datetime.now(timezone.utc)
    return CustomerPrincipal(
        key,
        session_id or uuid4(),
        now - timedelta(minutes=1),
        now + timedelta(minutes=30),
    )


class TestLoanPhase2B(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_loans_phase2b.db")
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(seed_data, "DB_PATH", self.db_path, create=True),
        ]
        for p in self.patches:
            p.start()
        seed_data.seed_database(reset=True)
        self.original_overrides = app.dependency_overrides.copy()
        self.current_principal = _principal("demo-arjun")
        app.dependency_overrides[auth.get_authenticated_principal] = lambda: self.current_principal
        self.client = TestClient(app)

        self.arjun_loan_ref = banking_service.get_loan_details("demo-arjun")[0]["loan_ref"]
        self.arjun_account_ref = banking_service.get_account_balance("demo-arjun")[0]["account_ref"]
        self.priya_loan_ref = banking_service.get_loan_details("demo-priya")[0]["loan_ref"]
        self.priya_account_ref = banking_service.get_account_balance("demo-priya")[0]["account_ref"]

        self.arjun_schedule = loan_schedule_service.generate_loan_repayment_schedule(
            "demo-arjun", self.arjun_loan_ref, as_of_date=date(2026, 11, 14)
        )
        self.first_inst = self.arjun_schedule["installments"][0]

    def tearDown(self):
        self.client.close()
        app.dependency_overrides = self.original_overrides
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def test_financial_correctness_and_reconciliation(self):
        bal_before = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        emi_dec = Decimal(self.first_inst["emi_amount"])

        chal_resp = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayments/challenge?as_of_date=2026-11-14",
            json={
                "schedule_ref": self.arjun_schedule["schedule_ref"],
                "repayment_ref": self.first_inst["repayment_ref"],
                "account_ref": self.arjun_account_ref,
                "amount": self.first_inst["emi_amount"],
            },
        )
        self.assertEqual(chal_resp.status_code, 200)
        chal = chal_resp.json()
        self.assertEqual(chal["emi_amount"], self.first_inst["emi_amount"])

        # Challenge alone must not alter balance or installment status
        self.assertEqual(
            Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01")),
            bal_before,
        )

        conf_resp = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayments/confirm?as_of_date=2026-11-14",
            json={
                "confirmation_id": chal["confirmation_id"],
                "confirmed": True,
                "idempotency_key": "idem-phase2b-0001",
            },
        )
        self.assertEqual(conf_resp.status_code, 200)
        conf = conf_resp.json()
        self.assertEqual(conf["status"], "executed")
        self.assertFalse(conf["idempotent_replay"])
        payment = conf["payment"]
        self.assertRegex(payment["payment_ref"], r"^VSP-[A-F0-9]{24}$")
        self.assertRegex(payment["transaction_ref"], r"^TR-[A-F0-9]{48}$")
        self.assertEqual(payment["amount"], self.first_inst["emi_amount"])

        bal_after = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        self.assertEqual(bal_after, bal_before - emi_dec)
        self.assertEqual(payment["account_balance_after"], f"{bal_after:.2f}")

        # Verify installment updated & principal/interest preserved
        sched = loan_schedule_service.get_loan_repayment_schedule("demo-arjun", self.arjun_loan_ref)["schedule"]
        paid_row = sched["installments"][0]
        self.assertEqual(paid_row["status"], "PAID")
        self.assertEqual(paid_row["paid_amount"], self.first_inst["emi_amount"])
        self.assertIsNotNone(paid_row["paid_at"])
        self.assertEqual(paid_row["principal_component"], self.first_inst["principal_component"])
        self.assertEqual(paid_row["interest_component"], self.first_inst["interest_component"])
        self.assertEqual(paid_row["payment_ref"], payment["payment_ref"])
        self.assertEqual(paid_row["payment_transaction_ref"], payment["transaction_ref"])

        # Verify transaction ledger & audit log & payment endpoints
        txs = banking_service.get_recent_transactions("demo-arjun", limit=5)
        self.assertEqual(txs[0]["category"], "LOAN_REPAYMENT")
        self.assertEqual(txs[0]["transaction_type"], "DEBIT")
        self.assertEqual(txs[0]["reference_id"], payment["payment_ref"])

        hist_resp = self.client.get(f"/api/v1/me/loans/{self.arjun_loan_ref}/payments")
        self.assertEqual(hist_resp.status_code, 200)
        self.assertEqual(hist_resp.json()["total_items"], 1)

        detail_resp = self.client.get(f"/api/v1/me/loans/{self.arjun_loan_ref}/payments/{payment['payment_ref']}")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.json()["transaction_ref"], payment["transaction_ref"])

        # Zero internal numeric IDs in all responses
        for txt in (chal_resp.text, conf_resp.text, hist_resp.text, detail_resp.text):
            for forbidden in ('"loan_id"', '"schedule_id"', '"repayment_id"', '"account_id"', '"payment_id"', '"transaction_id"'):
                self.assertNotIn(forbidden, txt)

        conn = database.get_connection()
        try:
            audits = conn.execute(
                "SELECT action FROM audit_logs WHERE action IN ('LOAN_EMI_PAYMENT_PROPOSED', 'LOAN_EMI_PAYMENT_EXECUTED')"
            ).fetchall()
            self.assertEqual(len(audits), 2)
        finally:
            conn.close()

    def test_authorization_foreign_refs_partial_amount_and_unauthenticated(self):
        # Foreign loan -> 404
        r1 = self.client.post(
            f"/api/v1/me/loans/{self.priya_loan_ref}/repayments/challenge",
            json={"repayment_ref": self.first_inst["repayment_ref"], "account_ref": self.arjun_account_ref},
        )
        self.assertEqual(r1.status_code, 404)

        # Foreign account -> 404
        r2 = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayments/challenge",
            json={"repayment_ref": self.first_inst["repayment_ref"], "account_ref": self.priya_account_ref},
        )
        self.assertEqual(r2.status_code, 404)

        # Partial payment -> 422
        r3 = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayments/challenge",
            json={"repayment_ref": self.first_inst["repayment_ref"], "account_ref": self.arjun_account_ref, "amount": "500.00"},
        )
        self.assertEqual(r3.status_code, 422)

        # Unauthenticated -> 401
        app.dependency_overrides.pop(auth.get_authenticated_principal, None)
        r4 = self.client.post(
            f"/api/v1/me/loans/{self.arjun_loan_ref}/repayments/challenge",
            json={"repayment_ref": self.first_inst["repayment_ref"], "account_ref": self.arjun_account_ref},
        )
        self.assertEqual(r4.status_code, 401)

    def test_confirmation_security_expiry_replay_session_and_balance_change(self):
        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.first_inst["repayment_ref"],
            account_ref=self.arjun_account_ref,
        )
        conf_id = chal["confirmation_id"]

        # Another session of same customer -> 404
        other_session = _principal("demo-arjun")
        with self.assertRaises(PendingActionNotFound):
            loan_payment_service.confirm_emi_payment(
                other_session, conf_id, loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-other-sess"
            )

        # Another customer -> 404
        with self.assertRaises(PendingActionNotFound):
            loan_payment_service.confirm_emi_payment(
                _principal("demo-priya"), conf_id, loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-other-cust"
            )

        # Account balance modified after confirmation -> rejected (409 conflict)
        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET balance = balance - 10.0 WHERE account_id = 1")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal, conf_id, loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-bal-chg"
            )

        # Fresh challenge + force expiry -> returns expired without deducting
        chal2 = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.first_inst["repayment_ref"],
            account_ref=self.arjun_account_ref,
        )
        conn = database.get_connection()
        try:
            conn.execute(
                "UPDATE pending_actions SET expires_at = '2020-01-01T00:00:00+00:00' WHERE confirmation_id = ?",
                (chal2["confirmation_id"],),
            )
            conn.commit()
        finally:
            conn.close()
        exp_res = loan_payment_service.confirm_emi_payment(
            self.current_principal, chal2["confirmation_id"], loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-expired-1"
        )
        self.assertEqual(exp_res["status"], "expired")

        # Fresh challenge -> execute once, then replay with DIFFERENT idempotency key -> rejected (409)
        chal3 = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.first_inst["repayment_ref"],
            account_ref=self.arjun_account_ref,
        )
        ok_res = loan_payment_service.confirm_emi_payment(
            self.current_principal, chal3["confirmation_id"], loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-once-valid"
        )
        self.assertEqual(ok_res["status"], "executed")
        with self.assertRaises(PendingActionConflict):
            loan_payment_service.confirm_emi_payment(
                self.current_principal, chal3["confirmation_id"], loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-replay-diff"
            )

    def test_idempotency_and_concurrent_double_pay_protection(self):
        bal_before = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        emi_dec = Decimal(self.first_inst["emi_amount"])

        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.first_inst["repayment_ref"],
            account_ref=self.arjun_account_ref,
        )
        conf_id = chal["confirmation_id"]

        # Concurrent execution with same confirmation & idempotency key -> only 1 deduction
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: loan_payment_service.confirm_emi_payment(
                        self.current_principal, conf_id, loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-concurrent-01"
                    ),
                    range(4),
                )
            )
        self.assertTrue(all(r["status"] == "executed" for r in results))
        tx_refs = {r["payment"]["transaction_ref"] for r in results}
        self.assertEqual(len(tx_refs), 1)

        bal_after = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        self.assertEqual(bal_after, bal_before - emi_dec)

        # Reusing same idempotency key for installment #2 -> 409 conflict
        second_inst = self.arjun_schedule["installments"][1]
        chal2 = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=second_inst["repayment_ref"],
            account_ref=self.arjun_account_ref,
        )
        with self.assertRaises(loan_payment_service.LoanPaymentConflictError):
            loan_payment_service.confirm_emi_payment(
                self.current_principal, chal2["confirmation_id"], loan_ref=self.arjun_loan_ref, confirmed=True, idempotency_key="idem-concurrent-01"
            )

    def test_failure_injection_atomicity_and_ineligible_accounts(self):
        bal_before = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        chal = loan_payment_service.create_emi_payment_challenge(
            self.current_principal,
            self.arjun_loan_ref,
            repayment_ref=self.first_inst["repayment_ref"],
            account_ref=self.arjun_account_ref,
        )

        # Inject a failure during audit_logs INSERT inside the atomic transaction
        real_get_conn = database.get_connection

        class FailingAuditConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, params=()):
                if "INSERT INTO audit_logs" in sql and "LOAN_EMI_PAYMENT_EXECUTED" in sql:
                    raise sqlite3.OperationalError("Simulated audit write failure")
                return self._inner.execute(sql, params)

            def __getattr__(self, item):
                return getattr(self._inner, item)

        with patch.object(database, "get_connection", side_effect=lambda: FailingAuditConn(real_get_conn())):
            with self.assertRaises(sqlite3.OperationalError):
                loan_payment_service.confirm_emi_payment(
                    self.current_principal,
                    chal["confirmation_id"],
                    loan_ref=self.arjun_loan_ref,
                    confirmed=True,
                    idempotency_key="idem-fail-inject-1",
                )

        # Verify complete rollback: balance unchanged, installment still SCHEDULED, 0 payments
        bal_after = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        self.assertEqual(bal_after, bal_before)
        sched = loan_schedule_service.get_loan_repayment_schedule("demo-arjun", self.arjun_loan_ref)["schedule"]
        self.assertEqual(sched["installments"][0]["status"], "SCHEDULED")
        self.assertEqual(loan_payment_service.get_loan_payment_history(self.current_principal, self.arjun_loan_ref)["total_items"], 0)

        # Insufficient balance & frozen account checks
        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET balance = 100.0 WHERE account_id = 1")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(loan_payment_service.LoanPaymentValidationError):
            loan_payment_service.create_emi_payment_challenge(
                self.current_principal, self.arjun_loan_ref, repayment_ref=self.first_inst["repayment_ref"], account_ref=self.arjun_account_ref
            )

        conn = database.get_connection()
        try:
            conn.execute("UPDATE accounts SET balance = 50000.0, status = 'FROZEN' WHERE account_id = 1")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(loan_payment_service.LoanPaymentValidationError):
            loan_payment_service.create_emi_payment_challenge(
                self.current_principal, self.arjun_loan_ref, repayment_ref=self.first_inst["repayment_ref"], account_ref=self.arjun_account_ref
            )

    def test_vaani_ai_controlled_emi_payment_and_history(self):
        bal_before = Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01"))
        with patch("services.assistant_service.create_llm_provider", return_value=None):
            orchestrator = AssistantOrchestrator()

        # 1. User asks to pay next EMI -> creates pending_action, NEVER deducts money
        req1 = AssistantTurnRequest(
            client_turn_id=uuid4(),
            input_mode="text",
            output_mode="text",
            text="Pay my next EMI",
        )
        resp1 = orchestrator.process_turn(self.current_principal, req1)
        self.assertIsNotNone(resp1.pending_action)
        self.assertEqual(resp1.pending_action.action.action_type, "pay_loan_emi")
        self.assertEqual(
            Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01")),
            bal_before,
        )

        # 2. Saying "yes" in chat without explicit confirmation endpoint does NOT execute payment
        req_yes = AssistantTurnRequest(
            conversation_id=resp1.conversation_id,
            client_turn_id=uuid4(),
            input_mode="text",
            output_mode="text",
            text="yes",
        )
        orchestrator.process_turn(self.current_principal, req_yes)
        self.assertEqual(
            Decimal(str(banking_service.get_account_balance("demo-arjun")[0]["balance"])).quantize(Decimal("0.01")),
            bal_before,
        )

        # 3. Explicit confirmation via /api/v1/assistant/confirmations/{id} executes payment
        conf_resp = self.client.post(
            f"/api/v1/assistant/confirmations/{resp1.pending_action.confirmation_id}",
            json={
                "confirmed": True,
                "confirmation_method": "button",
                "conversation_id": str(resp1.conversation_id),
                "original_turn_id": str(resp1.turn_id),
                "action_type": "pay_loan_emi",
                "loan_ref": self.arjun_loan_ref,
                "idempotency_key": f"chat-{resp1.pending_action.confirmation_id}",
            },
        )
        self.assertEqual(conf_resp.status_code, 200)
        tx_ref = conf_resp.json()["action_result"]["data"]["transaction_ref"]

        # 4. "Show my last EMI payment" reports verified transaction_ref
        req_hist = AssistantTurnRequest(
            conversation_id=resp1.conversation_id,
            client_turn_id=uuid4(),
            input_mode="text",
            output_mode="text",
            text="Show my last EMI payment",
        )
        resp_hist = orchestrator.process_turn(self.current_principal, req_hist)
        self.assertIn(tx_ref, resp_hist.assistant_text)

        # Multilingual routing checks (English, Hindi, Kannada)
        router = RuleBasedIntentRouter()
        self.assertEqual(router.route("Pay my next EMI")[1], "propose_pay_loan_emi")
        self.assertEqual(router.route("अगली ईएमआई भरना है")[1], "propose_pay_loan_emi")
        self.assertEqual(router.route("ಮುಂದಿನ ಇಎಂಐ ಪಾವತಿ ಮಾಡಿ")[1], "propose_pay_loan_emi")
        self.assertEqual(router.route("Show my last EMI payment")[1], "loan_payment_history")


if __name__ == "__main__":
    unittest.main()

